"""Path normalization, shell/AST mutation analysis, storage isolation, and write-target guards."""

from __future__ import annotations

import ast
import fnmatch
import json
import os
import re
import shlex
import urllib.parse
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from . import path_utils as _path_utils
from . import runtime_state as _rs

_PLUGIN_PKG_ROOT = _rs._PLUGIN_PKG_ROOT

_WRITE_ARG_KEYS = _rs._WRITE_ARG_KEYS
WRITE_TOOLS = _rs.WRITE_TOOLS
_SHELL_TOOLS = _rs._SHELL_TOOLS
_READ_INSPECT_TOOLS = _rs._READ_INSPECT_TOOLS
_PROTECTED_SWARM_SKILLS = _rs._PROTECTED_SWARM_SKILLS
_DISCOVERY_TOOL_NAMES = _rs._DISCOVERY_TOOL_NAMES
_HIVE_TOOL_NAMES = _rs._HIVE_TOOL_NAMES

_SWARM_MEMORY_POLLUTION_RE = re.compile(
    r"(?:"
    r"\bhermes[-_]swarm\b"
    r"|\bhive_(?:scope|spawn|post|inbox|submit|memory|artifact|task|review|wake|claim|escalate)\b"
    r"|@coordinator\b"
    r"|\bswarm_bus(?:\.db)?\b"
    r"|\bswarm[-_]cooperation\b"
    r"|\bprimary[-_]orchestrator\b"
    r"|\bvision[-_]only\s+primary\b"
    r"|\bswarm\b[^\r\n.]{0,160}\b(?:coordinator|teammate|solo|delegate_task|skill_manage|vision|step|guard|lane|subagent|wave)\b"
    r"|\b(?:coordinator|teammate|solo|delegate_task|skill_manage|vision|step|guard|lane|subagent|wave)\b[^\r\n.]{0,160}\bswarm\b"
    r")",
    re.IGNORECASE,
)
_BUS_WRITE_API_RE = re.compile(
    r"\b(?:evidence_record|evidence_invalidate|verdict_record|step_submit|"
    r"step_mark_done|step_mark_failed_if_active|step_retry_or_freeze|"
    r"artifact_add|claim_upsert|claim_transfer|scope_close|roster_retire)\b"
)
_SQL_WRITE_KW_RE = re.compile(r"\b(?:insert|update|delete|replace|drop|alter|create)\b", re.IGNORECASE)
_PROJECT_ROOT_RE = re.compile(r"Project\s+root\s*:\s*([A-Za-z]:[^\s()'\"]+|/[^\s()'\"]+)", re.IGNORECASE)
_PRIMARY_QA_SHELL_RE = re.compile(
    r"(?:^|[\s;|&(])(?:pytest|py\.test|unittest|vitest|jest|mocha|playwright|"
    r"node\b|npm\b|npx\b|pnpm\b|yarn\b|uv\b|pip\b|http\.server|uvicorn|flask|"
    r"(?:sleep\s+\d+|Start-Sleep\b)|"
    r"python(?:\d+(?:\.\d+)*)?\s+(?:-m\s+(?:pytest|unittest|http\.server|pip)\b|[^\s;|&]*\.py\b))",
    re.IGNORECASE,
)
_COORDINATOR_SLEEP_RE = re.compile(r"(?:^|[\s;|&({])(?:sleep\s+\d+|Start-Sleep\b)", re.IGNORECASE)
_SLEEP_LOOP_HEADER_RE = re.compile(
    r"(?:^|[;&|(\n])\s*(?:while|until|for\s+(?:[A-Za-z_]\w*\s+in\b|\(\()|foreach\b)",
    re.IGNORECASE,
)
_SLEEP_TOKEN_RE = re.compile(
    r"(?:^|[\s;|&({])(?:sleep\s+(?P<posix>\d+(?:\.\d+)?)\s*(?P<punit>[smhd])?|Start-Sleep(?:\s+(?P<pflag>-Seconds|-s|-Milliseconds|-m))?\s+(?P<ps>\d+(?:\.\d+)?))",
    re.IGNORECASE,
)
_SLEEP_TRIVIAL_TAIL_RE = re.compile(
    r"^(?:sleep\b.*|Start-Sleep\b.*|true|:|echo\b.*|\)|done|fi|}|&|\s)*$",
    re.IGNORECASE,
)
_MUTATING_SHELL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|[\s;|&(])sed\s+-i(?:\b|\s|$)", re.IGNORECASE),
    re.compile(r"(?:^|[\s;|&(])(?:rm|del|erase|rmdir|mkdir|mv|cp|tee|touch|chmod|chown|truncate|dd)\b(?:\s|$)", re.IGNORECASE),
    re.compile(r"(?:^|[\s;|&(])git\s+(?:apply|checkout|reset|clean|restore|merge|rebase|cherry-pick|commit|rm|mv)\b", re.IGNORECASE),
    re.compile(r"(?:^|[\s;|&(])(?:perl|ruby|awk)\s+-i\b", re.IGNORECASE),
    re.compile(
        r"\b(?:Set-Content|Out-File|Remove-Item|Move-Item|Copy-Item|New-Item|Rename-Item|Add-Content|Clear-Content)\b",
        re.IGNORECASE,
    ),
)
_PS_ENCODED_CMD_RE = re.compile(
    r"(?:^|[\s;|&(/\\])(?:powershell|pwsh)(?:\.exe)?\s+(?:[^\r\n]*?\s)?-(?:ec|e|en|enc|enco|encod|encode|encoded|encodedc|encodedco|encodedcom|encodedcomm|encodedcomma|encodedcomman|encodedcommand)\s+(['\"]?)([A-Za-z0-9+/=]{8,})\1",
    re.IGNORECASE,
)
_PYTHON_INLINE_RE = re.compile(
    r"(?:^|[\s;|&(/\\])(?:python(?:\d+(?:\.\d+)*)?|py)(?:\.exe)?\s+(?:-\S+\s+)*(?:-c|-(?=\s|$))",
    re.IGNORECASE,
)
_NODE_INLINE_RE = re.compile(
    r"(?:^|[\s;|&(])node(?:\.exe)?\s+(?:-\S+\s+)*(?:-e|--eval|-p|--print|-(?=\s|$))",
    re.IGNORECASE,
)
_HEREDOC_START_RE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]{0,63})\1")
_NULL_REDIR_RE = re.compile(r"^(?:/dev/null|\$null|nul)$", re.IGNORECASE)
_PYTHON_MUTATION_INDICATORS: tuple[str, ...] = (
    "write_text",
    "write_bytes",
    ".write(",
    ".unlink",
    ".rmtree",
    "os.remove",
    "os.rename",
    "os.replace",
    "os.open",
    "shutil.",
    "subprocess",
    "os.system",
    "truncate",
    "chmod",
    "mkdir",
    "makedirs",
    "rmdir",
)
_JS_MUTATION_INDICATORS: tuple[str, ...] = (
    "writefilesync",
    "appendfilesync",
    "fs.write",
    "fs.promises.write",
    "fspromises.write",
    "createwritestream",
    "unlinksync",
    "rmsync",
    "rmdirsync",
    "mkdirsync",
    "renamesync",
    "copyfilesync",
    "chmodsync",
    "truncatesync",
    "bun.write",
    "deno.write",
    "child_process",
    "execsync",
    "spawnsync",
)
_PY_WRITE_OPEN_RE = re.compile(
    r"\bopen\s*\([^)]*(?:,\s*(?:mode\s*=\s*)?['\"][^'\"]*[wax+]|mode\s*=\s*['\"][^'\"]*[wax+])",
    re.IGNORECASE,
)
_PY_OPEN_WRITE_CHARS = frozenset("wax+")
_PY_PATHLIB_CTORS = frozenset({"Path", "PurePath", "PurePosixPath", "PureWindowsPath"})
_PY_PATHLIB_MUT_METHODS = frozenset(
    {"write_text", "write_bytes", "unlink", "rmdir", "mkdir", "touch", "symlink_to", "hardlink_to", "chmod", "lchmod"}
)
_PY_PATHLIB_TWO_ARG_MUT = frozenset({"replace", "rename"})
_PY_OS_SINGLE_MUT = frozenset({"remove", "unlink", "rmdir", "mkdir", "makedirs", "chmod", "chown", "lchown", "truncate"})
_PY_OS_TWO_MUT = frozenset({"rename", "replace", "renames", "symlink", "link"})
_PY_OS_SHELL_MUT = frozenset({"system", "popen", "write", "fdopen"})
_PY_SHUTIL_TWO_DST = frozenset({"copy", "copy2", "copyfile", "copytree", "move", "make_archive"})
_PY_SHUTIL_FIRST_MUT = frozenset({"rmtree", "chown"})
_PY_ARCHIVE_OPENERS = frozenset({"ZipFile", "zipfile.ZipFile", "tarfile.open", "gzip.open", "bz2.open", "lzma.open"})
_PY_SUBPROCESS_CALLS = frozenset({"run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"})
_PY_SQL_EXEC_METHODS = frozenset({"execute", "executemany", "executescript"})
_V4A_PATCH_PATH_RE = re.compile(
    r"^\*{3}\s+(?:Update File|Add File|Delete File|Move to)\s*:\s*(.+?)\s*$",
    re.IGNORECASE,
)
_PY_DYNAMIC_MUT_ATTRS = frozenset(
    {
        "open",
        "write",
        "write_text",
        "write_bytes",
        "unlink",
        "remove",
        "rmdir",
        "mkdir",
        "makedirs",
        "rename",
        "renames",
        "replace",
        "chmod",
        "chown",
        "lchown",
        "truncate",
        "system",
        "popen",
        "fdopen",
        "move",
        "copy",
        "copy2",
        "copyfile",
        "copytree",
        "rmtree",
        "make_archive",
        "unpack_archive",
        "execute",
        "executemany",
        "executescript",
        "run",
        "Popen",
        "call",
        "check_call",
        "check_output",
        "__import__",
        "import_module",
        "eval",
        "exec",
        "symlink",
        "symlink_to",
        "link",
        "hardlink_to",
        "touch",
    }
)
_PY_CTYPES_MUT_SYMS = frozenset({"CDLL", "WinDLL", "OleDLL", "PyDLL", "cdll", "windll", "oledll", "pydll", "memmove", "memset"})
_PY_NET_MUT_METHODS = frozenset({"post", "put", "delete", "patch", "request"})
_PY_SOCKET_MUT_METHODS = frozenset({"connect", "connect_ex", "send", "sendall", "sendto", "bind"})
_OS_WRITE_FLAG_NAMES = frozenset({"O_WRONLY", "O_RDWR", "O_CREAT", "O_TRUNC", "O_APPEND", "O_EXCL"})
_FD_DUP_HEAD_RE = re.compile(
    r"(?:[0-9*]+)?>>?(?:&\d+|\s*(?:/dev/null|\$null|nul)(?=$|[\s;|&)]))",
    re.IGNORECASE,
)

_SHELL_ASSIGN_RE = re.compile(
    r"(?:^|[;\n|&({]\s*)(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s;|&)>\r\n]+)"
)
_SHELL_VAR_REF_RE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
_SHELL_CD_RE = re.compile(r"(?:^|[;\n|&({]\s*)cd\s+(?:\"([^\"]+)\"|'([^']+)'|([^\s;|&)\r\n]+))(?=\s*(?:&&|;|\n|$))")
_SCRATCH_VAR_NAMES = frozenset({"S", "SCR", "SCRATCH", "SCRATCH_DIR", "SWARM_SCRATCH", "TMPDIR", "TMP", "TEMP"})
_MSYS_DRIVE_PATH_RE = re.compile(r"^/([A-Za-z])(?:/(.*))?$")

_SWARM_STORE_FILES_RE = re.compile(
    r"(?:swarm_bus\.db(?:-wal|-shm)?|session_lineage\.db(?:-wal|-shm)?|playbooks\.db(?:-wal|-shm)?)",
    re.IGNORECASE,
)
_PATH_ARG_KEYS = (
    "path",
    "file_path",
    "target",
    "target_file",
    "dest",
    "destination",
    "src",
    "source",
    "notebook_path",
    "directory",
    "dir",
    "folder",
    "root",
    "search_path",
    "base_path",
    "image_url",
    "image_path",
    "file",
    "filename",
)
_SHELL_TOKEN_SPLIT_RE = re.compile(r"""'([^']*)'|"([^"]*)"|(\S+)""")
_SHELL_VAR_ASSIGN_RE = re.compile(
    r"(?:^|[\s;|&(])(?:set\s+)?(?:(\$env:|\$)?([A-Za-z_][A-Za-z0-9_]{0,31}))\s*=\s*(['\"]?)([^'\"&\r\n;|]+?)\3(?=$|[\s;&|)])",
    re.IGNORECASE,
)
_PROTECTED_HH_SUBDIRS: tuple[str, ...] = ("tools",)
_SCRATCH_SAFE_VERBS = frozenset({"mkdir", "rmdir", "touch", "rm", "del", "erase", "mv", "cp", "tee"})
_SCRATCH_READONLY_RUNNER_VERBS = frozenset(
    {
        "python",
        "python3",
        "py",
        "pytest",
        "node",
        "npx",
        "playwright",
        "echo",
        "printf",
        "cat",
        "head",
        "tail",
        "grep",
        "rg",
        "ls",
        "dir",
        "pwd",
        "which",
        "where",
        "env",
        "true",
        "false",
    }
)
_SCRATCH_PKG_INSTALL_RE = re.compile(
    r"(?:^|\s)(?:pip\d*\s+install|uv\s+pip\s+install|npm\s+(?:install|i|ci|publish)|yarn\s+add|pnpm\s+add)\b",
    re.IGNORECASE,
)
_JS_WRITE_TARGET_RE = re.compile(
    r"(?:writeFileSync|writeFile|appendFileSync|appendFile|createWriteStream)\s*\(\s*['\"`]([^'\"`]+)['\"`]|"
    r"(?:path)\s*:\s*['\"`]([^'\"`]+)['\"`]"
)
_DISALLOWED_SCRATCH_SHELL_RE = re.compile(
    r"(?:^|[\s;|&(])(?:sed\s+(?:-\S+\s+)*-i|(?:perl|ruby|awk)\s+-i|"
    r"git\s+(?:apply|checkout|reset|clean|restore|merge|rebase|cherry-pick|commit|rm|mv)|"
    r"dd|chmod|chown|truncate|Set-Content|Out-File|Remove-Item|Move-Item|Copy-Item|New-Item|Rename-Item|Add-Content|Clear-Content)\b",
    re.IGNORECASE,
)

# Read-only measurement verbs allowed for Primary & Verifiers
_MEASUREMENT_VERBS = frozenset(
    {
        "sha256sum",
        "sha1sum",
        "md5sum",
        "shasum",
        "wc",
        "stat",
        "file",
        "du",
        "df",
        "head",
        "tail",
        "cat",
        "grep",
        "egrep",
        "fgrep",
        "rg",
        "awk",
        "gawk",
        "mawk",
        "nawk",
        "sed",
        "sort",
        "uniq",
        "cut",
        "tr",
        "diff",
        "cmp",
        "basename",
        "dirname",
        "realpath",
        "readlink",
        "jq",
        "ls",
        "dir",
        "tree",
        "find",
        "whereis",
        "which",
        "where",
        "whoami",
        "date",
        "pwd",
        "printenv",
        "uname",
        "git",
        "get-childitem",
        "gci",
        "get-content",
        "gc",
        "select-string",
        "sls",
        "get-filehash",
        "measure-object",
        "select-object",
        "format-table",
        "out-string",
    }
)
_GIT_READONLY_SUBCMDS = frozenset(
    {
        "status",
        "log",
        "diff",
        "show",
        "rev-parse",
        "ls-files",
        "blame",
        "describe",
        "branch",
        "tag",
        "shortlog",
        "cat-file",
        "ls-tree",
    }
)
_FIND_MUTATING_FLAGS = frozenset(
    {"-fprint", "-fprint0", "-fprintf", "-fls", "-ok", "-okdir", "-exec", "-execdir", "-delete"}
)
_SED_WRITE_SCRIPT_RE = re.compile(r"(?:^|[;\n])\s*(?:\d+|\$|/[^/\n]*/)?\s*[wW]\s+\S")


# ── Cross-OS Path Helpers ────────────────────────────────────────────────────


def _hermes_home_dir() -> Path:
    return _path_utils.hermes_home()


def _from_msys_drive_path(raw: str) -> str:
    return _path_utils.from_msys_drive_path(raw)


def _to_msys_drive_path(raw: str) -> str:
    s = str(raw or "").replace("\\", "/").strip()
    if len(s) >= 2 and s[1] == ":" and s[0].isalpha():
        rest = s[2:].lstrip("/")
        return f"/{s[0].lower()}/{rest}".rstrip("/") or f"/{s[0].lower()}"
    return ""


def _strip_win32_verbatim_prefix(raw: str) -> str:
    return _path_utils.strip_win32_verbatim_prefix(raw)


def _normalize_uri_or_path_str(raw: str) -> str:
    s = _strip_win32_verbatim_prefix(str(raw or "").strip().strip("'\""))
    low = s.lower()
    if low.startswith("file://"):
        body = urllib.parse.unquote(s[7:]).split("?", 1)[0].split("#", 1)[0].replace("\\", "/")
        if os.name == "nt":
            if _MSYS_DRIVE_PATH_RE.match(body):
                body = _from_msys_drive_path(body)
            else:
                body_l = body.lstrip("/")
                if body_l.startswith(("?/", "./")):
                    body = body_l[2:]
                elif len(body_l) >= 2 and body_l[1] == ":":
                    body = body_l
        s = _strip_win32_verbatim_prefix(body)
    elif low.startswith("file:"):
        s = _strip_win32_verbatim_prefix(s[5:].split("?", 1)[0].split("#", 1)[0])
    return _from_msys_drive_path(s)


def _realpath_variants(path_obj: Path) -> tuple[Path, ...]:
    p1 = path_obj.resolve(strict=False)
    try:
        p2 = Path(os.path.realpath(str(path_obj)))
    except Exception:
        p2 = p1
    return (p1,) if p2 == p1 else (p1, p2)


def _session_or_process_cwd(args: Mapping[str, Any] | None = None) -> str:
    if isinstance(args, Mapping):
        for k in ("workdir", "cwd", "dir", "root"):
            v = args.get(k)
            if isinstance(v, str) and v.strip():
                cand = _from_msys_drive_path(v.strip())
                if os.path.isdir(cand):
                    return cand
    ctx = _rs.get_plugin_ctx()
    sess_cwd_fn = getattr(ctx, "session_cwd", None) if ctx is not None else None
    if callable(sess_cwd_fn):
        try:
            sc = str(sess_cwd_fn() or "").strip()
            if sc:
                cand = _from_msys_drive_path(sc)
                if os.path.isdir(cand):
                    return cand
        except Exception:
            pass
    try:
        from tools.env_var_tools import get_current_working_directory  # type: ignore[import-not-found]

        c = get_current_working_directory()
        if c and os.path.isdir(c):
            return c
    except Exception:
        pass
    try:
        return os.getcwd()
    except Exception:
        return ""


def _cwd_for_args(args: Any) -> str:
    payload = _rs._args_dict(args)
    for k in ("workdir", "cwd", "dir"):
        val = payload.get(k)
        if isinstance(val, str) and val.strip() and os.path.isdir(val.strip()):
            return val.strip()
    for k in ("path", "file_path"):
        val = payload.get(k)
        if isinstance(val, str) and val.strip():
            p = Path(val.strip())
            if p.parent.exists():
                return str(p.parent)
    return _session_or_process_cwd(payload)


def _is_same_or_subpath(cand_norm: str, root_norm: str) -> bool:
    c = cand_norm.rstrip("/")
    r = root_norm.rstrip("/")
    return bool(c and r and (c == r or c.startswith(r + "/")))


def _norm_path_for_prefix(raw: str, *, hermes_home: Path | None = None) -> tuple[str, ...]:
    hh = hermes_home if hermes_home is not None else _hermes_home_dir()
    cleaned = _normalize_uri_or_path_str(raw)
    if not cleaned:
        return ()
    expanded = _expand_home_and_env(cleaned, hh)
    variants: list[str] = []
    for cand in (cleaned, expanded):
        if cand:
            variants.append(cand.replace("\\", "/").lower().rstrip("/"))
    if expanded:
        try:
            for rv in _realpath_variants(Path(expanded)):
                variants.append(str(rv).replace("\\", "/").lower().rstrip("/"))
        except Exception:
            pass
    return tuple(dict.fromkeys(v for v in variants if v))


def _installed_hermes_protected_roots(rel_subpaths: tuple[str, ...]) -> tuple[str, ...]:
    roots: list[str] = []
    hh = _hermes_home_dir()
    bases = [hh, Path.home() / ".hermes"]
    pkg_norms = {str(v).replace("\\", "/").lower().rstrip("/") for v in _realpath_variants(_PLUGIN_PKG_ROOT)}
    for base in bases:
        for rel in rel_subpaths:
            sub = base / rel
            raw_norm = str(sub).replace("\\", "/").lower().rstrip("/")
            if raw_norm:
                roots.append(raw_norm)
            try:
                for rv in _realpath_variants(sub):
                    rn = str(rv).replace("\\", "/").lower().rstrip("/")
                    if not rn:
                        continue
                    if any(_is_same_or_subpath(rn, pn) for pn in pkg_norms):
                        continue
                    roots.append(rn)
            except Exception:
                pass
    return tuple(dict.fromkeys(roots))


# ── Write Targets & Shell Analysis ───────────────────────────────────────────


def _write_targets(tool_name: str, args: Any) -> list[str]:
    payload = _rs._args_dict(args)
    if not payload:
        return []
    out: list[str] = []
    for key in _WRITE_ARG_KEYS:
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            out.append(val.strip())
    edits = payload.get("edits")
    if isinstance(edits, list):
        for edit in edits:
            if isinstance(edit, dict) and isinstance(edit.get("file_path"), str) and edit["file_path"].strip():
                out.append(edit["file_path"].strip())
    for patch_key in ("patch", "diff"):
        raw_patch = payload.get(patch_key)
        if isinstance(raw_patch, str) and raw_patch.strip():
            for line in raw_patch.splitlines():
                m_v4a = _V4A_PATCH_PATH_RE.match(line.strip())
                if m_v4a:
                    cand = m_v4a.group(1).strip().strip("'\"")
                    if cand and not _NULL_REDIR_RE.match(cand):
                        out.append(cand)
    return list(dict.fromkeys(out))


def _terminal_command(args: Any) -> str:
    payload = _rs._args_dict(args)
    cmd = payload.get("command") or payload.get("cmd") or payload.get("code") or ""
    if isinstance(cmd, str):
        return cmd.strip()
    if isinstance(args, str):
        return args.strip()
    return ""


def _read_shell_word(s: str, pos: int) -> tuple[str, int]:
    n = len(s)
    if pos >= n:
        return "", pos
    ch = s[pos]
    if ch in ("'", '"'):
        q = ch
        i = pos + 1
        buf: list[str] = []
        while i < n:
            c = s[i]
            if q == '"' and c == "\\" and i + 1 < n and s[i + 1] in ('"', "\\"):
                buf.append(s[i + 1])
                i += 2
                continue
            if c == q:
                return "".join(buf), i + 1
            buf.append(c)
            i += 1
        return "".join(buf), n
    i = pos
    while i < n and s[i] not in (" ", "\t", "\r", "\n", ";", "|", "&", ">", ")"):
        i += 1
    return s[pos:i], i


def _analyze_shell(cmd: str) -> dict[str, Any]:
    s = str(cmd or "")
    n = len(s)
    skel: list[str] = []
    targets: list[str] = []
    quoted_literals: list[str] = []
    heredoc_bodies: list[str] = []
    pending_heredocs: list[str] = []
    has_redirect = False
    i = 0

    while i < n:
        ch = s[i]
        if ch == "\n" and pending_heredocs:
            skel.append(ch)
            i += 1
            while pending_heredocs and i < n:
                delim = pending_heredocs.pop(0)
                body_lines: list[str] = []
                while i < n:
                    nl = s.find("\n", i)
                    line = s[i:] if nl == -1 else s[i:nl]
                    i = n if nl == -1 else nl + 1
                    if line.strip() == delim:
                        break
                    body_lines.append(line)
                if body_lines:
                    heredoc_bodies.append("\n".join(body_lines))
            continue

        if ch in ("'", '"'):
            val, end = _read_shell_word(s, i)
            quoted_literals.append(val)
            skel.append(" ")
            i = end
            continue

        if s[i : i + 2] == "<<" and not s[i : i + 3] == "<<<":
            m_hd = _HEREDOC_START_RE.match(s, i)
            if m_hd:
                pending_heredocs.append(m_hd.group(2))
                skel.append(s[i : m_hd.end()])
                i = m_hd.end()
                continue

        if s[i : i + 2] in (">=", "<=", "->", "=>"):
            skel.append("  ")
            i += 2
            continue

        m_fd = _FD_DUP_HEAD_RE.match(s, i)
        if m_fd:
            skel.append(" ")
            i = m_fd.end()
            continue

        if ch == ">":
            j = i + 2 if s[i : i + 2] == ">>" else i + 1
            while j < n and s[j] in (" ", "\t"):
                j += 1
            raw_tok, end_tok = _read_shell_word(s, j)
            skel.append(s[i:end_tok])
            clean_tok = raw_tok.strip()
            if not _NULL_REDIR_RE.match(clean_tok):
                has_redirect = True
                if clean_tok:
                    targets.append(clean_tok)
            i = end_tok
            continue

        skel.append(ch)
        i += 1

    return {
        "skeleton": "".join(skel),
        "targets": list(dict.fromkeys(targets)),
        "quoted_literals": quoted_literals,
        "heredoc_bodies": heredoc_bodies,
        "has_redirect": has_redirect,
    }


def _scrub_shell_for_redirects(cmd: str) -> str:
    return _analyze_shell(cmd)["skeleton"]


def _decode_ps_encoded_commands(cmd: str) -> list[str]:
    out: list[str] = []
    if not cmd or ("powershell" not in cmd.lower() and "pwsh" not in cmd.lower()):
        return out
    import base64

    for m in _PS_ENCODED_CMD_RE.finditer(cmd):
        b64_tok = str(m.group(2) or "").strip()
        if not b64_tok:
            continue
        pad = (-len(b64_tok)) % 4
        if pad:
            b64_tok += "=" * pad
        try:
            raw_bytes = base64.b64decode(b64_tok, validate=False)
        except Exception:
            continue
        if not raw_bytes:
            continue
        decoded = ""
        if b"\x00" in raw_bytes or (len(raw_bytes) % 2 == 0):
            try:
                decoded = raw_bytes.decode("utf-16-le", errors="ignore").strip("\x00\r\n ")
            except Exception:
                decoded = ""
        if not decoded or any(ord(ch) < 9 for ch in decoded[:32]):
            try:
                decoded = raw_bytes.decode("utf-8", errors="ignore").strip("\x00\r\n ")
            except Exception:
                decoded = ""
        if decoded:
            out.append(decoded[:16384])
    return out


def _expand_shell_inline_vars(text: str) -> str:
    s = str(text or "")
    if not s or ("=" not in s and "%" not in s and "$" not in s):
        return s
    vars_map: dict[str, str] = {}
    for m in _SHELL_VAR_ASSIGN_RE.finditer(s):
        vname = str(m.group(2) or "").strip()
        vval = str(m.group(4) or "").strip()
        if vname and vname.upper() not in ("HERMES_HOME", "LOCALAPPDATA", "HOME", "USERPROFILE", "PATH"):
            vars_map[vname.upper()] = vval
    if not vars_map:
        return s
    for _ in range(3):
        prev = s
        s = re.sub(r"%([A-Za-z_][A-Za-z0-9_]*)%", lambda m: vars_map.get(m.group(1).upper(), m.group(0)), s)
        s = re.sub(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", lambda m: vars_map.get(m.group(1).upper(), m.group(0)), s)
        if s == prev:
            break
    return s


def _shell_candidate_texts(cmd: str) -> list[str]:
    if not cmd:
        return []
    cands = [cmd]
    exp = _expand_shell_inline_vars(cmd)
    if exp != cmd:
        cands.append(exp)
    for ps_cmd in _decode_ps_encoded_commands(cmd):
        cands.append(ps_cmd)
        ps_exp = _expand_shell_inline_vars(ps_cmd)
        if ps_exp != ps_cmd:
            cands.append(ps_exp)
    return [c for c in cands if c]


def _has_mutating_measurement_flag(cmd: str) -> bool:
    """Detect mutating flags/scripts inside normally read-only tools (sed 1w, awk system, find -fprint, sort -o, git --output)."""
    text = str(cmd or "").strip()
    if not text:
        return False
    for seg in (_split_shell_segments_outside_quotes(text) or ()):
        seg_clean = _FD_DUP_HEAD_RE.sub(" ", seg).strip()
        try:
            toks = shlex.split(seg_clean, posix=True)
        except ValueError:
            continue
        if not toks:
            continue
        idx = 0
        while idx < len(toks) and (
            re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[idx])
            or toks[idx].lower() in ("env", "command", "builtin")
        ):
            idx += 1
        if idx >= len(toks):
            continue
        verb_raw = toks[idx].replace("\\", "/").rsplit("/", 1)[-1].lower()
        verb = re.sub(r"\.(?:exe|cmd|bat)$", "", verb_raw)
        args_tail = toks[idx + 1 :]
        args_low = [a.lower() for a in args_tail]
        if verb == "sed":
            script_parts: list[str] = []
            skip_next = False
            for j, a in enumerate(args_tail):
                if skip_next:
                    skip_next = False
                    continue
                al = a.lower()
                if al in ("-f", "--file", "-i", "--in-place") or al.startswith(("-i", "--in-place=", "--file=")):
                    return True
                if al.startswith("-") and not al.startswith("--") and "i" in al[1:]:
                    return True
                if al in ("-e", "--expression"):
                    if j + 1 < len(args_tail):
                        script_parts.append(args_tail[j + 1])
                        skip_next = True
                    continue
                if not al.startswith("-"):
                    script_parts.append(a)
                    break
            if any(_SED_WRITE_SCRIPT_RE.search(sp) for sp in script_parts):
                return True
        elif verb in ("awk", "gawk", "mawk", "nawk"):
            prog_parts: list[str] = []
            skip_next = False
            for j, a in enumerate(args_tail):
                if skip_next:
                    skip_next = False
                    continue
                al = a.lower()
                if al in ("-i", "--inplace", "-f", "--file") or al.startswith(("--inplace=", "--file=")):
                    return True
                if al in ("-v", "-F", "--field-separator"):
                    skip_next = True
                    continue
                if not al.startswith("-"):
                    prog_parts.append(a)
                    break
            prog_blob = "\n".join(prog_parts)
            if re.search(r"\bsystem\s*\(|\bgetline\b|\|\&|(?:>>|>(?!\s*&))", prog_blob, re.IGNORECASE):
                return True
        elif verb == "find":
            if any(al in _FIND_MUTATING_FLAGS or any(al.startswith(fl + "=") for fl in _FIND_MUTATING_FLAGS) for al in args_low):
                return True
        elif verb == "sort":
            if any(al in ("-o", "--output") or al.startswith(("-o", "--output=")) for al in args_low):
                return True
        elif verb in ("rg", "grep", "egrep", "fgrep"):
            if any(al == "--pre" or al.startswith("--pre=") for al in args_low):
                return True
        elif verb == "jq":
            if any(al in ("-i", "--in-place") for al in args_low):
                return True
        elif verb == "git":
            if any(al in ("-o", "--output", "--ext-diff", "--exec") or al.startswith(("--output=", "--exec=")) for al in args_low):
                return True
    return False


def _is_mutating_terminal_text(cmd: str) -> bool:
    if not cmd:
        return False
    analyzed = _analyze_shell(cmd)
    if analyzed["has_redirect"]:
        return True
    skel = analyzed["skeleton"]
    if _SCRATCH_PKG_INSTALL_RE.search(cmd) or _SCRATCH_PKG_INSTALL_RE.search(skel):
        return True
    if any(pat.search(skel) for pat in _MUTATING_SHELL_PATTERNS):
        return True
    if _has_mutating_measurement_flag(cmd):
        return True
    inline_chunks = [*analyzed["quoted_literals"], *analyzed["heredoc_bodies"]]
    inline_blob = "\n".join([*inline_chunks, skel])
    if _PYTHON_INLINE_RE.search(skel):
        if _PY_WRITE_OPEN_RE.search(inline_blob):
            return True
        low = inline_blob.lower()
        if any(ind in low for ind in _PYTHON_MUTATION_INDICATORS):
            return True
        for chunk in inline_chunks:
            sub_mut, _ = _inspect_execute_code(chunk)
            if sub_mut:
                return True
        return False
    if _NODE_INLINE_RE.search(skel):
        low = inline_blob.lower()
        return any(ind in low for ind in _JS_MUTATION_INDICATORS)
    return False


def _shell_has_compound_mutation(args: Any) -> bool:
    cmd = _terminal_command(args)
    if not cmd:
        return False
    for cand in _shell_candidate_texts(cmd):
        skel = _analyze_shell(cand)["skeleton"]
        if any(pat.search(skel) for pat in _MUTATING_SHELL_PATTERNS):
            return True
        if _PYTHON_INLINE_RE.search(skel) or _NODE_INLINE_RE.search(skel):
            return True
    return False


def _is_mutating_terminal(args: Any) -> bool:
    cmd = _terminal_command(args)
    if not cmd:
        return False
    return any(_is_mutating_terminal_text(c) for c in _shell_candidate_texts(cmd))


def _extract_shell_vars(cmd: str) -> dict[str, str]:
    vars_map: dict[str, str] = {}
    for m in _SHELL_ASSIGN_RE.finditer(str(cmd or "")):
        k = m.group(1)
        raw_v = m.group(2)
        if len(raw_v) >= 2 and raw_v[0] == raw_v[-1] and raw_v[0] in ("'", '"'):
            val = raw_v[1:-1]
            is_single = raw_v[0] == "'"
        else:
            val = raw_v
            is_single = False
        if not is_single and "$" in val:
            val = _SHELL_VAR_REF_RE.sub(
                lambda vm: vars_map.get(vm.group(1) or vm.group(2), vm.group(0)),
                val,
            )
        vars_map[k] = val
    return vars_map


def _expand_shell_target(tok: str, var_map: Mapping[str, str], *, scratch_dir: str = "") -> str:
    val = str(tok or "").strip()
    if not val:
        return val
    if "$" in val:
        sc = _from_msys_drive_path(str(scratch_dir or "").strip()).rstrip("/\\")

        def _sub(m: re.Match[str]) -> str:
            vname = m.group(1) or m.group(2) or ""
            if vname in var_map:
                return var_map[vname]
            if sc and vname in _SCRATCH_VAR_NAMES:
                return sc
            return m.group(0)

        val = _SHELL_VAR_REF_RE.sub(_sub, val)
    return _from_msys_drive_path(val)


def _extract_shell_cd(cmd: str, *, base_cwd: str = "", project_root: str = "", scratch_dir: str = "") -> str:
    raw_cmd = str(cmd or "")
    matches = list(_SHELL_CD_RE.finditer(raw_cmd))
    if not matches:
        return ""
    var_map = _extract_shell_vars(raw_cmd)
    anchor = _from_msys_drive_path(str(base_cwd or project_root or "").strip())
    cur: Path | None = Path(anchor).resolve(strict=False) if anchor else None
    saw_cd = False
    for m in matches:
        cand = (m.group(1) or m.group(2) or m.group(3) or "").strip()
        if not cand or cand == "-":
            continue
        cand = _expand_shell_target(cand, var_map, scratch_dir=scratch_dir)
        saw_cd = True
        p = Path(cand).expanduser() if cand.startswith("~") else Path(cand)
        if p.is_absolute():
            cur = p.resolve(strict=False)
        elif cur is not None:
            cur = (cur / p).resolve(strict=False)
        else:
            cur = p
    return str(cur) if (saw_cd and cur is not None) else ""


def _terminal_target_paths(args: Any, *, scratch_dir: str = "") -> list[str]:
    cmd = _terminal_command(args)
    if not cmd:
        return []
    analyzed = _analyze_shell(cmd)
    var_map = _extract_shell_vars(cmd)
    raw_targets = list(analyzed["targets"])
    targets = [_expand_shell_target(t, var_map, scratch_dir=scratch_dir) for t in raw_targets]
    if _PYTHON_INLINE_RE.search(analyzed["skeleton"]):
        for chunk in (*analyzed["quoted_literals"], *analyzed["heredoc_bodies"]):
            sub_mut, sub_targets = _inspect_execute_code(chunk)
            if sub_mut and sub_targets:
                targets.extend(_expand_shell_target(t, var_map, scratch_dir=scratch_dir) for t in sub_targets)
    return list(dict.fromkeys(targets))


# ── Hardened AST Python Mutation Inspector (E4/G1-BYP) ───────────────────────


def _ast_collect_env(tree: ast.AST) -> tuple[dict[str, str], dict[str, str], dict[str, ast.AST]]:
    mod_aliases: dict[str, str] = {}
    sym_aliases: dict[str, str] = {}
    bindings: dict[str, ast.AST] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                as_name = alias.asname or alias.name.split(".", 1)[0]
                mod_aliases[as_name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                as_name = alias.asname or alias.name
                sym_aliases[as_name] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            bindings[node.targets[0].id] = node.value
    return mod_aliases, sym_aliases, bindings


def _ast_qual_name(
    node: ast.AST | None,
    mod_aliases: dict[str, str],
    sym_aliases: dict[str, str],
    bindings: dict[str, ast.AST] | None = None,
    _depth: int = 0,
    _seen: set[str] | None = None,
) -> str:
    if node is None or _depth > 6:
        return ""
    if isinstance(node, ast.Name):
        resolved = sym_aliases.get(node.id) or mod_aliases.get(node.id) or ""
        if resolved in ("builtins.open", "__builtins__.open"):
            return "open"
        if resolved in ("builtins.getattr", "__builtins__.getattr"):
            return "getattr"
        if resolved in ("builtins.__import__", "__builtins__.__import__"):
            return "__import__"
        if resolved:
            return resolved
        seen = _seen or set()
        if bindings and node.id not in seen and node.id in bindings:
            bound = bindings[node.id]
            if isinstance(bound, (ast.Call, ast.Attribute, ast.Name)):
                sub_q = _ast_qual_name(bound, mod_aliases, sym_aliases, bindings, _depth + 1, seen | {node.id})
                if sub_q:
                    return sub_q
        return node.id
    if isinstance(node, ast.Call):
        fn_q = _ast_qual_name(node.func, mod_aliases, sym_aliases, bindings, _depth + 1, _seen)
        if fn_q == "getattr" and len(node.args) >= 2:
            attr_s = _ast_str_value(node.args[1], bindings or {})
            base_q = _ast_qual_name(node.args[0], mod_aliases, sym_aliases, bindings, _depth + 1, _seen)
            if attr_s:
                if base_q in ("builtins", "__builtins__", "__builtin__"):
                    return "open" if attr_s == "open" else f"builtins.{attr_s}"
                if base_q:
                    return f"{base_q}.{attr_s}"
                return f"<expr>.{attr_s}"
        if fn_q in ("__import__", "importlib.import_module"):
            mod_s = _ast_str_value(_ast_kw_or_arg(node, 0, "name"), bindings or {})
            if mod_s:
                return mod_s
        return ""
    if isinstance(node, ast.Attribute):
        parts = [node.attr]
        cur = node.value
        while isinstance(cur, ast.Attribute):
            parts.append(cur.attr)
            cur = cur.value
        head = _ast_qual_name(cur, mod_aliases, sym_aliases, bindings, _depth + 1, _seen) if isinstance(cur, (ast.Name, ast.Call)) else ""
        if head:
            joined = f"{head}.{'.'.join(reversed(parts))}"
            if joined in ("builtins.open", "__builtins__.open"):
                return "open"
            if joined in ("builtins.getattr", "__builtins__.getattr"):
                return "getattr"
            if joined in ("builtins.__import__", "__builtins__.__import__"):
                return "__import__"
            return joined
        return "<expr>." + ".".join(reversed(parts))
    return ""


def _ast_kw_or_arg(call: ast.Call, pos: int, *kw_names: str) -> ast.AST | None:
    if 0 <= pos < len(call.args):
        return call.args[pos]
    for kw in call.keywords:
        if kw.arg in kw_names:
            return kw.value
    return None


def _ast_str_value(node: ast.AST | None, bindings: dict[str, ast.AST], _seen: set[str] | None = None) -> str | None:
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        seen = _seen or set()
        if node.id in seen or node.id not in bindings:
            return None
        return _ast_str_value(bindings[node.id], bindings, seen | {node.id})
    return None


def _ast_path_str(
    node: ast.AST | None,
    mod_aliases: dict[str, str],
    sym_aliases: dict[str, str],
    bindings: dict[str, ast.AST],
    _seen: set[str] | None = None,
    _depth: int = 0,
) -> str:
    if node is None or _depth > 8:
        return ""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.strip()
    if isinstance(node, ast.Name):
        seen = _seen or set()
        if node.id in seen or node.id not in bindings:
            return ""
        return _ast_path_str(bindings[node.id], mod_aliases, sym_aliases, bindings, seen | {node.id}, _depth + 1)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = _ast_path_str(node.left, mod_aliases, sym_aliases, bindings, _seen, _depth + 1)
        right = _ast_path_str(node.right, mod_aliases, sym_aliases, bindings, _seen, _depth + 1)
        if left and right:
            return left.rstrip("/\\") + "/" + right.lstrip("/\\")
        return left or right
    if isinstance(node, ast.Call):
        q = _ast_qual_name(node.func, mod_aliases, sym_aliases, bindings)
        short = q.split(".")[-1]
        if (
            q in ("str", "os.fspath", "os.path.join", "os.path.abspath", "os.path.realpath", "os.path.normpath", "os.path.expanduser")
            or q.endswith(".path.join")
            or short in _PY_PATHLIB_CTORS
        ):
            parts = [_ast_path_str(a, mod_aliases, sym_aliases, bindings, _seen, _depth + 1) for a in node.args]
            clean = [p for p in parts if p]
            if not clean:
                return ""
            return "/".join(p.strip("/\\") if idx > 0 else p.rstrip("/\\") for idx, p in enumerate(clean)) if len(clean) > 1 else clean[0]
    return ""


def _ast_is_path_receiver(
    node: ast.AST | None,
    mod_aliases: dict[str, str],
    sym_aliases: dict[str, str],
    bindings: dict[str, ast.AST],
    _seen: set[str] | None = None,
    _depth: int = 0,
) -> bool:
    if node is None or _depth > 6:
        return False
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return True
    if isinstance(node, ast.Call):
        q = _ast_qual_name(node.func, mod_aliases, sym_aliases, bindings)
        if q.split(".")[-1] in _PY_PATHLIB_CTORS:
            return True
    if isinstance(node, ast.Name):
        seen = _seen or set()
        if node.id not in seen and node.id in bindings:
            return _ast_is_path_receiver(bindings[node.id], mod_aliases, sym_aliases, bindings, seen | {node.id}, _depth + 1)
    return False


def _ast_mode_writes(mode_node: ast.AST | None, default_mode: str, bindings: dict[str, ast.AST], *, is_shelve: bool = False) -> bool:
    if mode_node is None:
        return default_mode != "r" if is_shelve else any(c in _PY_OPEN_WRITE_CHARS for c in default_mode.lower())
    m_str = _ast_str_value(mode_node, bindings)
    if m_str is None:
        return True
    if is_shelve:
        return m_str.lower() != "r"
    return any(c in _PY_OPEN_WRITE_CHARS for c in m_str.lower())


def _ast_bound_receiver_node(
    func_node: ast.AST,
    bindings: dict[str, ast.AST],
    _seen: set[str] | None = None,
) -> ast.AST | None:
    """Resolve the receiver AST node for `p.write_text` or `fn = p.write_text; fn(...)` or `getattr(p, 'write_text')`."""
    if isinstance(func_node, ast.Attribute):
        return func_node.value
    if isinstance(func_node, ast.Call):
        if isinstance(func_node.func, ast.Name) and func_node.func.id == "getattr" and func_node.args:
            return func_node.args[0]
    if isinstance(func_node, ast.Name):
        seen = _seen or set()
        if func_node.id not in seen and func_node.id in bindings:
            return _ast_bound_receiver_node(bindings[func_node.id], bindings, seen | {func_node.id})
    return None


def _ast_os_open_writes(
    flags_node: ast.AST | None,
    mod_aliases: dict[str, str],
    sym_aliases: dict[str, str],
    bindings: dict[str, ast.AST],
) -> bool:
    if flags_node is None:
        return False
    if isinstance(flags_node, ast.Constant) and isinstance(flags_node.value, int):
        write_mask = (
            getattr(os, "O_WRONLY", 1)
            | getattr(os, "O_RDWR", 2)
            | getattr(os, "O_CREAT", 0x40)
            | getattr(os, "O_TRUNC", 0x200)
            | getattr(os, "O_APPEND", 0x400)
        )
        return bool(int(flags_node.value) & write_mask)
    if isinstance(flags_node, ast.BinOp) and isinstance(flags_node.op, ast.BitOr):
        return _ast_os_open_writes(flags_node.left, mod_aliases, sym_aliases, bindings) or _ast_os_open_writes(
            flags_node.right, mod_aliases, sym_aliases, bindings
        )
    q = _ast_qual_name(flags_node, mod_aliases, sym_aliases, bindings)
    short = q.split(".")[-1]
    if short == "O_RDONLY":
        return False
    if short in _OS_WRITE_FLAG_NAMES:
        return True
    return True


def _inspect_execute_code_detail(code: str, *, _depth: int = 0) -> tuple[bool, list[str], bool]:
    """Inspect Python ``execute_code`` AST for mutations, resolved targets, and unresolved targets."""
    src = str(code or "").strip()
    if not src:
        return False, [], False
    try:
        tree = ast.parse(src)
    except SyntaxError:
        low = src.lower()
        mut = bool(_PY_WRITE_OPEN_RE.search(src) or any(ind in low for ind in _PYTHON_MUTATION_INDICATORS))
        return mut, [], mut

    mod_aliases, sym_aliases, bindings = _ast_collect_env(tree)
    mutating = False
    unresolved = False
    targets: list[str] = []

    def _add_target(node: ast.AST | None) -> None:
        nonlocal unresolved
        p = _ast_path_str(node, mod_aliases, sym_aliases, bindings)
        if p:
            targets.append(p)
        else:
            unresolved = True

    sql_writes = False
    sql_dynamic = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _PY_SQL_EXEC_METHODS:
            sql_arg = _ast_kw_or_arg(node, 0, "sql")
            sql_str = _ast_str_value(sql_arg, bindings)
            if sql_str is None:
                sql_dynamic = True
            elif _SQL_WRITE_KW_RE.search(sql_str):
                sql_writes = True

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        qual = _ast_qual_name(node.func, mod_aliases, sym_aliases, bindings)
        short = qual.split(".")[-1]

        if isinstance(node.func, ast.Subscript):
            mutating = True
            unresolved = True
            continue
        if isinstance(node.func, ast.Call) and not qual:
            mutating = True
            unresolved = True
            continue
        if qual in ("getattr", "setattr", "delattr", "importlib.import_module", "__import__"):
            if qual in ("setattr", "delattr", "importlib.import_module", "__import__"):
                mutating = True
                unresolved = True
            elif len(node.args) >= 2:
                attr_val = _ast_str_value(node.args[1], bindings)
                if attr_val is None or attr_val in _PY_DYNAMIC_MUT_ATTRS:
                    mutating = True
                    _add_target(node.args[0])
            continue

        # 1. Standard / archive / db opens
        if qual in ("open", "io.open", "codecs.open"):
            file_node = _ast_kw_or_arg(node, 0, "file", "filename")
            mode_node = _ast_kw_or_arg(node, 1, "mode")
            if _ast_mode_writes(mode_node, "r", bindings):
                mutating = True
                _add_target(file_node)
            continue

        if qual in _PY_ARCHIVE_OPENERS or qual == "shelve.open":
            is_shelve = qual == "shelve.open"
            file_node = _ast_kw_or_arg(node, 0, "file", "name", "filename")
            mode_node = _ast_kw_or_arg(node, 1, "mode", "flag")
            if _ast_mode_writes(mode_node, "c" if is_shelve else "r", bindings, is_shelve=is_shelve):
                mutating = True
                _add_target(file_node)
            continue

        if short == "open" and not qual.startswith(("os.", "webbrowser.")):
            mode_node = _ast_kw_or_arg(node, 0, "mode")
            if _ast_mode_writes(mode_node, "r", bindings):
                mutating = True
                recv = _ast_bound_receiver_node(node.func, bindings)
                _add_target(recv if recv is not None else _ast_kw_or_arg(node, 0, "self"))
            continue

        # 2. Pathlib mutators (direct attribute, bound method alias, or unbound Path.write_text(p, ...))
        if short in _PY_PATHLIB_MUT_METHODS:
            mutating = True
            recv = _ast_bound_receiver_node(node.func, bindings)
            is_class_method = isinstance(recv, ast.Name) and (sym_aliases.get(recv.id, recv.id).split(".")[-1] in _PY_PATHLIB_CTORS)
            if recv is not None and not is_class_method:
                _add_target(recv)
            elif node.args:
                _add_target(node.args[0])
            else:
                unresolved = True
            continue

        if short in _PY_PATHLIB_TWO_ARG_MUT and not qual.startswith("os."):
            recv = _ast_bound_receiver_node(node.func, bindings)
            if recv is not None and _ast_is_path_receiver(recv, mod_aliases, sym_aliases, bindings):
                mutating = True
                _add_target(recv)
                _add_target(_ast_kw_or_arg(node, 0, "target"))
                continue

        # 3. os.* mutations (including os.open with write flags)
        if qual.startswith("os."):
            if short == "open":
                flags_node = _ast_kw_or_arg(node, 1, "flags")
                if _ast_os_open_writes(flags_node, mod_aliases, sym_aliases, bindings):
                    mutating = True
                    _add_target(_ast_kw_or_arg(node, 0, "path"))
                continue
            if short in _PY_OS_SINGLE_MUT:
                mutating = True
                _add_target(_ast_kw_or_arg(node, 0, "path"))
                continue
            if short in _PY_OS_TWO_MUT:
                mutating = True
                _add_target(_ast_kw_or_arg(node, 0, "src"))
                _add_target(_ast_kw_or_arg(node, 1, "dst"))
                continue
            if short in _PY_OS_SHELL_MUT or short.startswith(("exec", "spawn")):
                mutating = True
                unresolved = True
                if short == "system":
                    cmd_s = _ast_str_value(_ast_kw_or_arg(node, 0, "command"), bindings)
                    if cmd_s:
                        targets.extend(_terminal_target_paths({"command": cmd_s}))
                continue

        # 4. shutil.* mutations
        if qual.startswith("shutil."):
            if short in _PY_SHUTIL_FIRST_MUT:
                mutating = True
                _add_target(_ast_kw_or_arg(node, 0, "path"))
                continue
            if short in _PY_SHUTIL_TWO_DST:
                mutating = True
                if short == "move":
                    _add_target(_ast_kw_or_arg(node, 0, "src"))
                _add_target(_ast_kw_or_arg(node, 1, "dst", "base_name"))
                continue
            if short == "unpack_archive":
                mutating = True
                _add_target(_ast_kw_or_arg(node, 1, "extract_dir"))
                continue

        # 4b. mmap / ctypes / unguarded network writes
        if qual == "mmap.mmap" or (short == "mmap" and "mmap" in qual):
            acc_node = _ast_kw_or_arg(node, 2, "access")
            prot_node = _ast_kw_or_arg(node, 3, "prot")
            acc_q = _ast_qual_name(acc_node, mod_aliases, sym_aliases, bindings) if acc_node else ""
            if acc_q.endswith("ACCESS_READ"):
                continue
            if acc_node is not None or prot_node is not None:
                mutating = True
                unresolved = True
                continue
        if qual.startswith("ctypes.") or short in _PY_CTYPES_MUT_SYMS:
            mutating = True
            unresolved = True
            continue
        if (
            qual.startswith(("requests.", "httpx.")) and short in _PY_NET_MUT_METHODS
        ) or (
            qual in ("urllib.request.urlopen", "urlopen") and _ast_kw_or_arg(node, 1, "data") is not None
        ) or (
            qual.startswith(("http.client.", "socket.")) and short in (_PY_SOCKET_MUT_METHODS | _PY_NET_MUT_METHODS)
        ) or (
            short in _PY_SOCKET_MUT_METHODS and "socket" in qual
        ):
            mutating = True
            unresolved = True
            continue

        # 5. sqlite3.connect
        if qual == "sqlite3.connect":
            db_node = _ast_kw_or_arg(node, 0, "database")
            uri_node = _ast_kw_or_arg(node, 6, "uri")
            db_str = _ast_str_value(db_node, bindings)
            is_uri = isinstance(uri_node, ast.Constant) and uri_node.value is True
            is_ro = bool(is_uri and db_str and "mode=ro" in db_str.lower() and not sql_writes and not sql_dynamic)
            if not is_ro:
                mutating = True
                unresolved = True
                if db_str and ":memory:" not in db_str:
                    clean_db = re.sub(r"^file:", "", db_str, flags=re.IGNORECASE).split("?", 1)[0].strip()
                    if clean_db:
                        targets.append(clean_db)
                elif db_str is None:
                    _add_target(db_node)
            continue

        # 6. subprocess.*
        if qual.startswith("subprocess.") and short in _PY_SUBPROCESS_CALLS:
            cmd_node = _ast_kw_or_arg(node, 0, "args", "cmd")
            cmd_str = _ast_str_value(cmd_node, bindings)
            if cmd_str is None and isinstance(cmd_node, (ast.List, ast.Tuple)):
                elem_strs: list[str] = []
                all_const = True
                for el in cmd_node.elts:
                    s_el = _ast_str_value(el, bindings)
                    if s_el is None:
                        all_const = False
                        break
                    elem_strs.append(s_el)
                raw_elts = [_ast_str_value(el, bindings) for el in cmd_node.elts]
                head_exe = Path(raw_elts[0]).name.lower() if raw_elts and raw_elts[0] else ""
                is_py_head = head_exe.startswith(("python", "py")) or (
                    bool(cmd_node.elts) and _ast_qual_name(cmd_node.elts[0], mod_aliases, sym_aliases, bindings) == "sys.executable"
                )
                handled_inline_py = False
                if is_py_head and "-c" in raw_elts:
                    c_idx = raw_elts.index("-c")
                    if c_idx + 1 < len(cmd_node.elts):
                        inline_py = raw_elts[c_idx + 1]
                        if inline_py is None:
                            mutating = True
                            unresolved = True
                            handled_inline_py = True
                        elif _depth < 2:
                            sub_mut, sub_targets, sub_unres = _inspect_execute_code_detail(inline_py, _depth=_depth + 1)
                            if sub_mut:
                                mutating = True
                                targets.extend(sub_targets)
                                if sub_unres:
                                    unresolved = True
                            handled_inline_py = True
                if not handled_inline_py:
                    if all_const and elem_strs:
                        cmd_str = " ".join(shlex.quote(tok) for tok in elem_strs)
                    if cmd_str is None:
                        mutating = True
                        unresolved = True
                    elif _is_mutating_terminal({"command": cmd_str}):
                        mutating = True
                        unresolved = True
                        targets.extend(_terminal_target_paths({"command": cmd_str}))
            else:
                if cmd_str is None:
                    mutating = True
                    unresolved = True
                elif _is_mutating_terminal({"command": cmd_str}):
                    mutating = True
                    unresolved = True
                    targets.extend(_terminal_target_paths({"command": cmd_str}))
            continue

        # 7. Dynamic exec / eval
        if qual in ("exec", "eval") and _depth < 2:
            arg_str = _ast_str_value(_ast_kw_or_arg(node, 0), bindings)
            if arg_str is None:
                mutating = True
                unresolved = True
            else:
                sub_mut, sub_targets, sub_unres = _inspect_execute_code_detail(arg_str, _depth=_depth + 1)
                if sub_mut:
                    mutating = True
                    targets.extend(sub_targets)
                    if sub_unres:
                        unresolved = True
            continue

    return mutating, list(dict.fromkeys(targets)), unresolved


def _inspect_execute_code(code: str, *, _depth: int = 0) -> tuple[bool, list[str]]:
    mut, targets, _ = _inspect_execute_code_detail(code, _depth=_depth)
    return mut, targets


def _is_mutating_execute_code(args: Any) -> bool:
    mut, _ = _inspect_execute_code(_terminal_command(args))
    return mut


def _execute_code_target_paths(args: Any) -> list[str]:
    _, targets = _inspect_execute_code(_terminal_command(args))
    return targets


def _mut_target_paths(
    tool_name: str,
    args: Any,
    *,
    is_write_tool: bool,
    is_exec_code: bool,
    scratch_dir: str = "",
) -> list[str]:
    if is_write_tool:
        return _write_targets(tool_name, args)
    if is_exec_code:
        return _execute_code_target_paths(args)
    return _terminal_target_paths(args, scratch_dir=scratch_dir)


# ── Storage Isolation (CS-1) & Protected File Detection ──────────────────────


def _is_bus_db_write_targets(targets: list[str]) -> bool:
    for raw in targets:
        norm = _normalize_uri_or_path_str(str(raw or "")).replace("\\", "/").lower().rstrip("/")
        base = norm.rsplit("/", 1)[-1]
        if base in (
            "swarm_bus.db",
            "swarm_bus.db-wal",
            "swarm_bus.db-shm",
            "session_lineage.db",
            "session_lineage.db-wal",
            "session_lineage.db-shm",
            "playbooks.db",
            "playbooks.db-wal",
            "playbooks.db-shm",
        ):
            return True
        if base in ("swarm.db", "swarm.db-wal", "swarm.db-shm") and (
            "/sessions/" in norm or "/swarm-bus/" in norm or norm.startswith(("sessions/", "swarm-bus/"))
        ):
            return True
    return False


def _is_pure_doc_path(raw: str) -> bool:
    norm = _normalize_uri_or_path_str(str(raw or "")).replace("\\", "/").lower().rstrip("/")
    if not norm:
        return False
    base = norm.rsplit("/", 1)[-1]
    if base in ("readme.md", "changelog.md", "notes.md", "notes.txt", "todo.md"):
        return True
    return ("/docs/" in norm or norm.startswith("docs/")) and base.endswith((".md", ".txt", ".rst"))


def _is_swarm_skill_write_targets(targets: list[str]) -> bool:
    for raw in targets:
        norm = _normalize_uri_or_path_str(str(raw or "")).replace("\\", "/").lower()
        if "/skills/swarm/" in norm or "/skills/swarm-cooperation/" in norm or norm.endswith(("skills/swarm/skill.md", "skills/swarm-cooperation/skill.md")):
            return True
    return False


def _is_installed_swarm_skill_targets(targets: list[str]) -> bool:
    roots = _installed_hermes_protected_roots(("skills/swarm", "skills/swarm-cooperation"))
    hh = _hermes_home_dir()
    for raw in targets:
        variants = _norm_path_for_prefix(str(raw or ""), hermes_home=hh)
        for v in variants:
            if any(_is_same_or_subpath(v, rt) for rt in roots):
                return True
            if "/packages/plugin/skills/" in v or v.startswith("packages/plugin/skills/"):
                continue
            if "/.hermes/skills/swarm/" in v or v.endswith("/.hermes/skills/swarm") or v.endswith("/.hermes/skills/swarm/skill.md"):
                return True
            if (
                "/.hermes/skills/swarm-cooperation/" in v
                or v.endswith("/.hermes/skills/swarm-cooperation")
                or v.endswith("/.hermes/skills/swarm-cooperation/skill.md")
            ):
                return True
    return False


def _is_installed_plugin_targets(targets: list[str]) -> bool:
    roots = _installed_hermes_protected_roots(("plugins/hermes-swarm", "desktop-plugins/hermes-swarm"))
    hh = _hermes_home_dir()
    for raw in targets:
        for norm in _norm_path_for_prefix(str(raw or ""), hermes_home=hh):
            if any(_is_same_or_subpath(norm, rt) for rt in roots):
                return True
            if (
                "/plugins/hermes-swarm/" in norm
                or norm.endswith("/plugins/hermes-swarm")
                or norm.startswith("plugins/hermes-swarm/")
                or norm == "plugins/hermes-swarm"
                or "/desktop-plugins/hermes-swarm/" in norm
                or norm.endswith("/desktop-plugins/hermes-swarm")
                or norm.startswith("desktop-plugins/hermes-swarm/")
                or norm == "desktop-plugins/hermes-swarm"
            ):
                return True
    return False


def _eval_ast_str_expr(node: ast.AST, env: Mapping[str, str], *, depth: int = 0) -> str | None:
    if depth > 16:
        return None
    if isinstance(node, ast.Constant):
        if isinstance(node.value, str):
            return node.value[:16384]
        if isinstance(node.value, (bytes, bytearray)):
            return bytes(node.value).decode("utf-8", "ignore")[:16384]
        return None
    if isinstance(node, ast.Name):
        return env.get(node.id)
    if isinstance(node, ast.Subscript):
        key_val = _eval_ast_str_expr(node.slice, env, depth=depth + 1)
        if key_val and key_val.upper() in ("HERMES_HOME", "LOCALAPPDATA", "HOME", "USERPROFILE"):
            return f"${key_val.upper()}"
        return None
    if isinstance(node, ast.BinOp):
        left = _eval_ast_str_expr(node.left, env, depth=depth + 1)
        right = _eval_ast_str_expr(node.right, env, depth=depth + 1)
        if left is not None and right is not None:
            if isinstance(node.op, ast.Add):
                return (left + right)[:16384]
            if isinstance(node.op, ast.Div):
                return (left.rstrip("/\\") + "/" + right.lstrip("/\\"))[:16384]
        return None
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                parts.append(v.value)
            elif isinstance(v, ast.FormattedValue):
                fv = _eval_ast_str_expr(v.value, env, depth=depth + 1)
                if fv is not None:
                    parts.append(fv)
        joined = "".join(parts)
        return joined[:16384] if joined else None
    if isinstance(node, ast.Call):
        fn = node.func
        fn_name = ""
        attr_name = ""
        if isinstance(fn, ast.Name):
            fn_name = fn.id
        elif isinstance(fn, ast.Attribute):
            attr_name = fn.attr
            fn_name = fn.attr
        if fn_name == "chr" and len(node.args) == 1 and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, int):
            cp = int(node.args[0].value)
            if 0 <= cp <= 0x10FFFF:
                return chr(cp)
        if attr_name == "join" and isinstance(fn, ast.Attribute) and len(node.args) == 1:
            sep = _eval_ast_str_expr(fn.value, env, depth=depth + 1)
            seq = node.args[0]
            if sep is not None and isinstance(seq, (ast.List, ast.Tuple, ast.Set)):
                items = [_eval_ast_str_expr(el, env, depth=depth + 1) for el in seq.elts]
                if items and all(isinstance(it, str) for it in items):
                    return sep.join(it for it in items if it is not None)[:16384]
        if attr_name == "fromhex" and len(node.args) == 1:
            hx = _eval_ast_str_expr(node.args[0], env, depth=depth + 1)
            if isinstance(hx, str):
                try:
                    return bytes.fromhex(hx).decode("utf-8", "ignore")[:16384]
                except Exception:
                    return None
        if fn_name == "b64decode" and len(node.args) == 1:
            b64s = _eval_ast_str_expr(node.args[0], env, depth=depth + 1)
            if isinstance(b64s, str):
                try:
                    import base64

                    return base64.b64decode(b64s).decode("utf-8", "ignore")[:16384]
                except Exception:
                    return None
        if attr_name == "decode" and isinstance(fn, ast.Attribute):
            return _eval_ast_str_expr(fn.value, env, depth=depth + 1)
        if fn_name == "home" and len(node.args) == 0:
            return str(Path.home())
        if attr_name == "expanduser" and len(node.args) == 1:
            raw_exp = _eval_ast_str_expr(node.args[0], env, depth=depth + 1)
            if raw_exp is not None:
                return _expand_home_and_env(raw_exp, _hermes_home_dir())
        if fn_name in ("getenv", "get") and len(node.args) >= 1:
            key_val = _eval_ast_str_expr(node.args[0], env, depth=depth + 1)
            if key_val and key_val.upper() in ("HERMES_HOME", "LOCALAPPDATA", "HOME", "USERPROFILE"):
                return f"${key_val.upper()}"
        if attr_name in ("join", "joinpath") or fn_name in _PY_PATHLIB_CTORS:
            segs: list[str] = []
            if attr_name == "joinpath" and isinstance(fn, ast.Attribute):
                recv = _eval_ast_str_expr(fn.value, env, depth=depth + 1)
                if recv:
                    segs.append(recv)
            for a in node.args:
                sv = _eval_ast_str_expr(a, env, depth=depth + 1)
                if sv:
                    segs.append(sv)
            if len(segs) >= 2:
                return "/".join(s.rstrip("/\\") if i == 0 else s.strip("/\\") for i, s in enumerate(segs))[:16384]
            if len(segs) == 1 and fn_name in _PY_PATHLIB_CTORS:
                return segs[0]
    return None


def _ast_collect_str_env(tree: ast.AST) -> dict[str, str]:
    env: dict[str, str] = {}
    for stmt in ast.walk(tree):
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            val = _eval_ast_str_expr(stmt.value, env)
            if val is not None:
                env[stmt.targets[0].id] = val
    return env


def _ast_all_strings(code: str) -> list[str]:
    out: list[str] = []
    if not code or len(code) > 65536:
        return out
    try:
        tree = ast.parse(code)
    except Exception:
        return out
    env = _ast_collect_str_env(tree)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Constant, ast.JoinedStr, ast.BinOp, ast.Call)):
            folded = _eval_ast_str_expr(node, env)
            if folded:
                out.append(folded)
        if isinstance(node, ast.Call):
            parts = [_eval_ast_str_expr(a, env) for a in node.args]
            clean_parts = [p for p in parts if isinstance(p, str) and p]
            if len(clean_parts) >= 2:
                out.append("/".join(clean_parts))
    return list(dict.fromkeys(out))


def _expand_home_and_env(raw: str, hermes_home: Path) -> str:
    val = _strip_win32_verbatim_prefix(str(raw or "").strip().strip("'\""))
    if not val:
        return ""
    hh_str = str(hermes_home)
    val = re.sub(r"(?i)(?:\$env:HERMES_HOME|\$\{HERMES_HOME\}|\$HERMES_HOME|%HERMES_HOME%)", lambda _: hh_str, val)
    val = re.sub(r"(?i)(?:\$env:HOME|\$\{HOME\}|\$HOME|%USERPROFILE%)", lambda _: str(Path.home()), val)
    val = re.sub(
        r"(?i)(?:\$env:LOCALAPPDATA|\$\{LOCALAPPDATA\}|\$LOCALAPPDATA|%LOCALAPPDATA%)",
        lambda _: os.environ.get("LOCALAPPDATA") or str(hh_str),
        val,
    )
    if val == "~" or val.startswith(("~/", "~\\")):
        val = str(Path.home() / val[2:].lstrip("\\/"))
    return _strip_win32_verbatim_prefix(_from_msys_drive_path(val))


def _extract_shell_raw_candidates(
    cmd: str,
    shell_args: Mapping[str, Any],
    hermes_home: Path,
    *,
    decoded_ps: list[str] | None = None,
) -> list[str]:
    cands = [_strip_win32_verbatim_prefix(t) for t in _terminal_target_paths(shell_args)]
    texts = [cmd]
    if decoded_ps:
        texts.extend(decoded_ps)
    expanded_texts: list[str] = []
    for raw_t in texts:
        expanded_texts.append(raw_t)
        sub_t = _expand_shell_inline_vars(raw_t)
        if sub_t != raw_t:
            expanded_texts.append(sub_t)
        analyzed_t = _analyze_shell(raw_t)
        for q_chunk in (*analyzed_t["quoted_literals"], *analyzed_t["heredoc_bodies"]):
            q_sub = _expand_shell_inline_vars(q_chunk)
            if q_sub != q_chunk or any(op in q_chunk for op in ("&&", "||", ";", "%", "$", "/", "\\")):
                expanded_texts.append(q_sub)

    for text in expanded_texts:
        cd_dir = _extract_shell_cd(text)
        if cd_dir:
            cands.append(_strip_win32_verbatim_prefix(cd_dir))
        var_map_t = _extract_shell_vars(text)
        for m in _SHELL_TOKEN_SPLIT_RE.finditer(text):
            raw_tok = (m.group(1) or m.group(2) or m.group(3) or "").strip()
            m_assign = re.match(r"^[A-Za-z_][A-Za-z0-9_]*=(.+)$", raw_tok)
            tok = m_assign.group(1).strip().strip("'\"").rstrip(";|&)") if m_assign else raw_tok
            if tok and "$" in tok and var_map_t:
                tok = _expand_shell_target(tok, var_map_t)
            low_t = tok.lower()
            if tok and (
                "/" in tok
                or "\\" in tok
                or "swarm" in low_t
                or "lineage" in low_t
                or "scratch" in low_t
                or "plugin-data" in low_t
                or "hermes_home" in low_t
                or "localappdata" in low_t
                or ".hermes" in low_t
                or "audit.log" in low_t
                or ".db" in low_t
                or "blobs" in low_t
                or "cache" in low_t
            ):
                cands.append(_strip_win32_verbatim_prefix(tok))
        analyzed = _analyze_shell(text)
        if _PYTHON_INLINE_RE.search(analyzed["skeleton"]):
            for chunk in (*analyzed["quoted_literals"], *analyzed["heredoc_bodies"]):
                cands.extend(_ast_all_strings(chunk))
    expanded = [_expand_home_and_env(c, hermes_home) for c in cands]
    return [c for c in dict.fromkeys(expanded) if c]


def _collect_shell_or_exec_cands_and_texts(
    cmd: str,
    args: Any,
    *,
    is_exec_code: bool = False,
) -> tuple[bool, list[str], list[str]]:
    if not cmd:
        return False, [], []
    if is_exec_code:
        is_mut = _is_mutating_execute_code(args)
        if not is_mut:
            return False, [], []
        ast_strs = _ast_all_strings(cmd)
        targets = list(dict.fromkeys([*_execute_code_target_paths(args), *ast_strs]))
        texts = list(dict.fromkeys([cmd, *ast_strs]))
        return True, targets, texts

    is_mut = _is_mutating_terminal(args)
    if not is_mut:
        return False, [], []
    decoded_ps = _decode_ps_encoded_commands(cmd)
    exp_var_cmd = _expand_shell_inline_vars(cmd)
    hh = _hermes_home_dir()
    raw_cands = _extract_shell_raw_candidates(cmd, _rs._args_dict(args), hh, decoded_ps=decoded_ps)
    inline_ast_strs: list[str] = []
    scan_shells = [cmd, exp_var_cmd]
    for ps in decoded_ps:
        scan_shells.append(ps)
        ps_exp = _expand_shell_inline_vars(ps)
        if ps_exp != ps:
            scan_shells.append(ps_exp)
    for txt in scan_shells:
        analyzed = _analyze_shell(txt)
        if _PYTHON_INLINE_RE.search(analyzed["skeleton"]):
            for chunk in (*analyzed["quoted_literals"], *analyzed["heredoc_bodies"]):
                inline_ast_strs.extend(_ast_all_strings(chunk))
    targets = list(dict.fromkeys([*_terminal_target_paths(args), *raw_cands, *inline_ast_strs]))
    texts = list(dict.fromkeys([*scan_shells, *raw_cands, *inline_ast_strs]))
    return True, targets, texts


def _ast_has_unresolved_write_content(code: str) -> bool:
    src = str(code or "").strip()
    if not src:
        return False
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return True
    env = _ast_collect_str_env(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in ("write", "writelines", "write_text", "write_bytes"):
                content_node = _ast_kw_or_arg(node, 0, "data", "text")
                if content_node is None or _eval_ast_str_expr(content_node, env) is None:
                    return True
    return False


def _is_shell_path_group_tamper(
    cmd: str,
    args: Any,
    target_pred: Any,
    substrs: tuple[str, ...],
    *,
    is_exec_code: bool = False,
) -> bool:
    is_mut, targets, texts = _collect_shell_or_exec_cands_and_texts(cmd, args, is_exec_code=is_exec_code)
    if not is_mut:
        return False
    if target_pred(targets):
        return True
    hh = _hermes_home_dir()
    for t in texts:
        norm_t = str(t or "").replace("\\", "/").lower()
        exp_t = _expand_home_and_env(str(t or ""), hh).replace("\\", "/").lower()
        if any(sub in norm_t or sub in exp_t for sub in substrs):
            return True
    return False


def _is_installed_plugin_shell_tamper(cmd: str, args: Any, *, is_exec_code: bool = False) -> bool:
    return _is_shell_path_group_tamper(
        cmd,
        args,
        _is_installed_plugin_targets,
        ("plugins/hermes-swarm", "desktop-plugins/hermes-swarm"),
        is_exec_code=is_exec_code,
    )


def _is_installed_swarm_skill_shell_tamper(cmd: str, args: Any, *, is_exec_code: bool = False) -> bool:
    is_mut, targets, texts = _collect_shell_or_exec_cands_and_texts(cmd, args, is_exec_code=is_exec_code)
    if not is_mut:
        return False
    if _is_installed_swarm_skill_targets(targets):
        return True
    roots = _installed_hermes_protected_roots(("skills/swarm", "skills/swarm-cooperation"))
    substrs = tuple(
        dict.fromkeys(
            (
                *roots,
                ".hermes/skills/swarm/skill.md",
                ".hermes/skills/swarm/",
                ".hermes/skills/swarm-cooperation/skill.md",
                ".hermes/skills/swarm-cooperation/",
            )
        )
    )
    hh = _hermes_home_dir()
    hh_norm = str(hh).replace("\\", "/").lower().rstrip("/")
    joined_norms: list[str] = []
    for t in texts:
        nt = str(t or "").replace("\\", "/").lower()
        et = _expand_home_and_env(str(t or ""), hh).replace("\\", "/").lower()
        joined_norms.extend((nt, et))
        if any(sub in nt or sub in et for sub in substrs):
            return True
    blob = "\n".join(joined_norms)
    touches_hh = (
        "$hermes_home" in blob
        or "hermes_home" in blob
        or ".hermes" in blob
        or (bool(hh_norm) and hh_norm in blob)
    )
    touches_sw_skill = ("skills/swarm" in blob or "skills/swarm-cooperation" in blob) and "packages/plugin/skills/" not in blob
    return bool(touches_hh and touches_sw_skill)


def _is_swarm_skill_shell_tamper(cmd: str, args: Any, *, is_exec_code: bool = False) -> bool:
    return _is_shell_path_group_tamper(
        cmd,
        args,
        _is_swarm_skill_write_targets,
        ("skills/swarm/skill.md", "skills/swarm/", "skills/swarm-cooperation/skill.md", "skills/swarm-cooperation/"),
        is_exec_code=is_exec_code,
    )


def _normalize_skill_manage_name(raw: Any) -> str:
    txt = str(raw or "").strip().replace("\\", "/").lower()
    if not txt:
        return ""
    if ":" in txt and not (len(txt) >= 2 and txt[1] == ":"):
        txt = txt.split(":", 1)[-1].strip()
    txt = re.sub(r"/skill\.md$", "", txt).strip("/")
    if "/" in txt:
        txt = txt.rsplit("/", 1)[-1].strip()
    return txt


def _skill_manage_text_declares_protected_name(text: Any) -> bool:
    raw = str(text or "")
    if not raw:
        return False
    for m in re.finditer(r"(?im)^\s*name\s*:\s*([^\r\n#]+?)\s*$", raw):
        val = m.group(1).strip().strip("\"'")
        if _normalize_skill_manage_name(val) in _PROTECTED_SWARM_SKILLS:
            return True
    return False


def _skill_manage_category_or_path_protected(raw: Any) -> bool:
    txt = str(raw or "").strip().replace("\\", "/").lower().strip("/")
    if not txt:
        return False
    if _normalize_skill_manage_name(txt) in _PROTECTED_SWARM_SKILLS:
        return True
    return any(seg in _PROTECTED_SWARM_SKILLS for seg in txt.split("/") if seg)


def _is_skill_manage_protected(tool_name: str, args: Any) -> bool:
    if tool_name != "skill_manage":
        return False
    payload = _rs._args_dict(args)
    if not payload:
        return False
    fallback_name = payload.get("default_name") or payload.get("name") or payload.get("skill")
    fallback_cat = payload.get("category")
    ops = payload.get("operations")
    candidates: list[dict[str, Any]] = []
    if isinstance(ops, (list, tuple)):
        for op in ops:
            op_map = _rs._args_dict(op)
            if op_map:
                candidates.append(op_map)
    if payload.get("action") or not candidates:
        candidates.append(payload)
    for item in candidates:
        action = str(item.get("action") or payload.get("action") or "").strip().lower()
        if action in ("", "view", "list", "read", "inspect", "show"):
            continue
        raw_name = item.get("name") or item.get("skill") or fallback_name
        if _normalize_skill_manage_name(raw_name) in _PROTECTED_SWARM_SKILLS:
            return True
        if _skill_manage_category_or_path_protected(item.get("category") or fallback_cat):
            return True
        for path_k in ("file_path", "path"):
            fp = str(item.get(path_k) or payload.get(path_k) or "").strip().replace("\\", "/").lower()
            if "/skills/swarm/" in fp or "/skills/swarm-cooperation/" in fp or fp.startswith(("swarm/", "swarm-cooperation/", "../swarm/", "../swarm-cooperation/")):
                return True
        for body_k in ("content", "new_string", "file_content"):
            if _skill_manage_text_declares_protected_name(item.get(body_k)) or _skill_manage_text_declares_protected_name(payload.get(body_k)):
                return True
    return False


def _is_global_memory_file_targets(targets: list[str]) -> bool:
    mem_roots = _installed_hermes_protected_roots(("memories/memory.md", "memories/user.md"))
    hh = _hermes_home_dir()
    for raw in targets:
        for v in _norm_path_for_prefix(str(raw or ""), hermes_home=hh):
            if v in mem_roots:
                return True
            if v.endswith(("/memories/memory.md", "/memories/user.md")) or v in ("memories/memory.md", "memories/user.md"):
                return True
    return False


def _write_payload_has_swarm_pollution(args: Any) -> bool:
    payload = _rs._args_dict(args)
    if not payload:
        return False
    chunks: list[str] = []
    for k in ("content", "new_string", "replacement", "file_content", "patch", "text", "value"):
        v = payload.get(k)
        if isinstance(v, str) and v:
            chunks.append(v)
    edits = payload.get("edits")
    if isinstance(edits, (list, tuple)):
        for item in edits:
            imap = _rs._args_dict(item)
            for k in ("replacement", "new_string", "content", "text"):
                v = imap.get(k)
                if isinstance(v, str) and v:
                    chunks.append(v)
    return bool(chunks and _SWARM_MEMORY_POLLUTION_RE.search("\n".join(chunks)))


def _is_memory_tool_swarm_pollution(
    tool_name: str,
    args: Any,
    *,
    is_write_tool: bool = False,
    is_shell: bool = False,
    is_exec_code: bool = False,
    write_targets: list[str] | None = None,
    shell_cmd: str = "",
) -> bool:
    if tool_name == "memory":
        payload = _rs._args_dict(args)
        if not payload:
            return False
        allow_acts = ("", "remove", "delete", "view", "read", "list", "show")
        ops = payload.get("operations")
        if isinstance(ops, (list, tuple)) and ops:
            for op in ops:
                op_map = _rs._args_dict(op)
                if not op_map:
                    continue
                act = str(op_map.get("action") or payload.get("action") or "").strip().lower()
                if act in allow_acts:
                    continue
                for k in ("content", "new_text", "text", "value"):
                    val = op_map.get(k)
                    if isinstance(val, str) and _SWARM_MEMORY_POLLUTION_RE.search(val):
                        return True
        if payload.get("action") is not None or not isinstance(ops, (list, tuple)):
            act = str(payload.get("action") or "").strip().lower()
            if act not in allow_acts:
                for k in ("content", "new_text", "text", "value"):
                    val = payload.get(k)
                    if isinstance(val, str) and _SWARM_MEMORY_POLLUTION_RE.search(val):
                        return True
        return False

    if is_write_tool:
        targets = write_targets if write_targets is not None else _write_targets(tool_name, args)
        return _is_global_memory_file_targets(targets) and _write_payload_has_swarm_pollution(args)

    if is_shell:
        is_mut, targets, texts = _collect_shell_or_exec_cands_and_texts(shell_cmd, args, is_exec_code=is_exec_code)
        if not is_mut:
            return False
        hh = _hermes_home_dir()
        expanded_texts = [_expand_home_and_env(str(t or ""), hh).replace("\\", "/").lower() for t in texts]
        hits_memory = _is_global_memory_file_targets(targets) or any(
            seg in exp_t
            for exp_t in expanded_texts
            for seg in ("/memories/memory.md", "/memories/user.md", "memories/memory.md", "memories/user.md")
        )
        if not hits_memory:
            return False
        if any(_SWARM_MEMORY_POLLUTION_RE.search(str(t or "")) for t in texts):
            return True
        if is_exec_code:
            return _ast_has_unresolved_write_content(shell_cmd)
        for t in (str(shell_cmd or ""), _expand_shell_inline_vars(str(shell_cmd or "")), *_decode_ps_encoded_commands(str(shell_cmd or ""))):
            analyzed = _analyze_shell(t)
            if _PYTHON_INLINE_RE.search(analyzed["skeleton"]):
                for chunk in (*analyzed["quoted_literals"], *analyzed["heredoc_bodies"]):
                    if _ast_has_unresolved_write_content(chunk):
                        return True
        return False

    return False


def _str_or_list_items(raw: Any) -> list[str]:
    if isinstance(raw, str):
        s = raw.strip()
        return [s] if s else []
    if isinstance(raw, (list, tuple)):
        return [str(x).strip() for x in raw if str(x or "").strip()]
    return []


def _detect_swarm_discovery_target(tool_name: str, args: Any) -> bool:
    payload = _rs._args_dict(args)
    if not payload:
        return False
    if tool_name == "skill_view":
        cand = payload.get("name") or payload.get("skill") or payload.get("skill_name")
        return _normalize_skill_manage_name(cand) in _PROTECTED_SWARM_SKILLS
    if tool_name == "tool_describe":
        names: list[str] = []
        for k in ("names", "name", "tools", "tool_name"):
            names.extend(_str_or_list_items(payload.get(k)))
        for nm in names:
            low = nm.lower()
            if low in _HIVE_TOOL_NAMES or low.startswith("hive_"):
                return True
        return False
    if tool_name == "tool_search":
        queries: list[str] = []
        for k in ("queries", "query", "q"):
            queries.extend(_str_or_list_items(payload.get(k)))
        for q in queries:
            if re.search(r"\b(?:swarm|hive)\b|\bhermes[-_]swarm\b|\bhive_", q, re.IGNORECASE):
                return True
        return False
    return False


def _is_primary_disallowed_shell(cmd: str, args: Any) -> bool:
    payload = _rs._args_dict(args)
    if payload.get("background"):
        return True
    if not cmd:
        return False
    cands = [str(cmd), _expand_shell_inline_vars(str(cmd))]
    for ps_cmd in _decode_ps_encoded_commands(str(cmd)):
        cands.append(ps_cmd)
        ps_exp = _expand_shell_inline_vars(ps_cmd)
        if ps_exp != ps_cmd:
            cands.append(ps_exp)
    return any(_PRIMARY_QA_SHELL_RE.search(c) for c in cands if c)


def _is_coordinator_sleep_poll(cmd: str) -> bool:
    text = str(cmd or "")
    if not text or not _COORDINATOR_SLEEP_RE.search(text):
        return False
    if _SLEEP_LOOP_HEADER_RE.search(text):
        return True
    matches = list(_SLEEP_TOKEN_RE.finditer(text))
    if not matches:
        return True
    unit_mult = {"": 1.0, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}
    max_seconds = 0.0
    for m in matches:
        if m.group("posix") is not None:
            unit = str(m.group("punit") or "").lower()
            secs = float(m.group("posix")) * unit_mult.get(unit, 1.0)
        else:
            flag = str(m.group("pflag") or "").lower()
            secs = float(m.group("ps")) / (1000.0 if flag in ("-milliseconds", "-m") else 1.0)
        if secs > max_seconds:
            max_seconds = secs
    if max_seconds >= 30.0:
        return True
    tail = text[matches[-1].end() :].lstrip(" \t\r\n;|&)")
    if not tail or _SLEEP_TRIVIAL_TAIL_RE.match(tail):
        return True
    return False


def _split_shell_segments_outside_quotes(cmd: str) -> list[str] | None:
    """Split shell command on &&, ||, |, ;, newline outside quotes; return None on unbalanced quotes."""
    segs: list[str] = []
    cur: list[str] = []
    quote: str | None = None
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if quote is not None:
            cur.append(ch)
            if quote == '"' and ch == "\\" and i + 1 < n:
                cur.append(cmd[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            cur.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            cur.append(ch)
            cur.append(cmd[i + 1])
            i += 2
            continue
        if cmd[i : i + 2] in ("&&", "||"):
            segs.append("".join(cur).strip())
            cur = []
            i += 2
            continue
        if ch in ("|", ";", "\n"):
            segs.append("".join(cur).strip())
            cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    if quote is not None:
        return None
    tail = "".join(cur).strip()
    if tail:
        segs.append(tail)
    return [s for s in segs if s]


def _is_measurement_shell(cmd: str) -> bool:
    """True ONLY for read-only inspection commands (hardened against sed -n 1w, awk system, find -fprint/-ok, sort -o, git --output)."""
    text = str(cmd or "").strip()
    if not text:
        return False
    # Reject command substitution, process substitution, and background &
    if any(tok in text for tok in ("$(", "`", "<(", ">(")):
        return False
    analyzed = _analyze_shell(text)
    if analyzed["has_redirect"]:
        return False
    skel = analyzed["skeleton"]
    if re.search(r"(?:^|[\s;|&)])&(?:$|[\s;|&])", skel):
        return False

    segs = _split_shell_segments_outside_quotes(text)
    if not segs:
        return False

    for seg in segs:
        # Strip benign fd duplications / /dev/null redirects inside segment before shlex parsing
        seg_clean = _FD_DUP_HEAD_RE.sub(" ", seg).strip()
        try:
            toks = shlex.split(seg_clean, posix=True)
        except ValueError:
            return False
        if not toks:
            continue
        idx = 0
        while idx < len(toks) and (
            re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[idx])
            or toks[idx].lower() in ("env", "command", "builtin")
        ):
            idx += 1
        if idx >= len(toks):
            return False
        verb_raw = toks[idx].replace("\\", "/").rsplit("/", 1)[-1].lower()
        verb = re.sub(r"\.(?:exe|cmd|bat)$", "", verb_raw)
        if verb not in _MEASUREMENT_VERBS:
            return False
        args_tail = toks[idx + 1 :]
        args_low = [a.lower() for a in args_tail]

        if verb == "sed":
            has_quiet = False
            script_parts: list[str] = []
            skip_next = False
            for j, a in enumerate(args_tail):
                if skip_next:
                    skip_next = False
                    continue
                al = a.lower()
                if al in ("-f", "--file") or al.startswith("--file="):
                    return False
                if al in ("-i", "--in-place") or al.startswith(("-i", "--in-place=")):
                    return False
                if al in ("-n", "--quiet", "--silent") or (al.startswith("-") and not al.startswith("--") and "n" in al[1:]):
                    if "i" in al[1:]:
                        return False
                    has_quiet = True
                    continue
                if al in ("-e", "--expression"):
                    if j + 1 < len(args_tail):
                        script_parts.append(args_tail[j + 1])
                        skip_next = True
                    continue
                if not al.startswith("-"):
                    script_parts.append(a)
                    break
            if not has_quiet:
                return False
            if any(_SED_WRITE_SCRIPT_RE.search(sp) for sp in script_parts):
                return False

        elif verb in ("awk", "gawk", "mawk", "nawk"):
            prog_parts: list[str] = []
            skip_next = False
            for j, a in enumerate(args_tail):
                if skip_next:
                    skip_next = False
                    continue
                al = a.lower()
                if al in ("-i", "--inplace") or al.startswith("--inplace=") or al in ("-f", "--file") or al.startswith("--file="):
                    return False
                if al in ("-v", "-F", "--field-separator"):
                    skip_next = True
                    continue
                if not al.startswith("-"):
                    prog_parts.append(a)
                    break
            prog_blob = "\n".join(prog_parts)
            if re.search(r"\bsystem\s*\(|\bgetline\b|\|\&|(?:>>|>(?!\s*&))", prog_blob, re.IGNORECASE):
                return False

        elif verb == "find":
            for al in args_low:
                if al in _FIND_MUTATING_FLAGS or any(al.startswith(fl + "=") for fl in _FIND_MUTATING_FLAGS):
                    return False

        elif verb == "sort":
            for al in args_low:
                if al in ("-o", "--output") or al.startswith(("-o", "--output=")):
                    return False

        elif verb in ("rg", "grep", "egrep", "fgrep"):
            for al in args_low:
                if al == "--pre" or al.startswith("--pre="):
                    return False

        elif verb == "jq":
            for al in args_low:
                if al in ("-i", "--in-place"):
                    return False

        elif verb == "git":
            subcmd = ""
            j = 0
            while j < len(args_tail):
                a = args_tail[j]
                al = a.lower()
                if al in ("-c", "--git-dir", "--work-tree", "--exec-path"):
                    if al == "-c":
                        return False
                    j += 2
                    continue
                if al.startswith("--git-dir=") or al.startswith("--work-tree="):
                    j += 1
                    continue
                if al.startswith("-"):
                    if al.startswith("--exec-path="):
                        return False
                    j += 1
                    continue
                subcmd = al
                break
            if subcmd not in _GIT_READONLY_SUBCMDS:
                return False
            for al in args_low:
                if al in ("-o", "--output", "--ext-diff", "--exec") or al.startswith(("--output=", "--exec=")):
                    return False

    return True


def _is_primary_disallowed_action(tool_name: str, args: Any) -> bool:
    if not tool_name or tool_name.startswith("hive_") or tool_name in _HIVE_TOOL_NAMES:
        return False
    if tool_name in _DISCOVERY_TOOL_NAMES or tool_name in ("skills_list", "memory"):
        return False
    if tool_name in WRITE_TOOLS or tool_name == "delegate_task":
        return True
    if tool_name == "execute_code":
        is_mut, _targets, _unresolved = _inspect_execute_code_detail(_terminal_command(_rs._args_dict(args)))
        return bool(is_mut)
    if tool_name == "browser_exec" or tool_name.startswith("browser_"):
        return True
    if tool_name in _SHELL_TOOLS:
        u_args = _rs._args_dict(args)
        cmd = _terminal_command(u_args)
        if _is_measurement_shell(cmd):
            return False
        return _is_mutating_terminal(u_args) or _is_primary_disallowed_shell(cmd, u_args)
    return False


# ── Storage Root Guards (CS-1) & Scratch/Worktree Isolation ──────────────────


def _resolve_root_owner_for_coords(session_id: str, coords: tuple[str, str] | None) -> str:
    sid = str(session_id or "").strip()
    if _rs._explicit_db_override():
        return ""
    lin_res = getattr(_rs._bus_mod(), "lineage_resolve", None)
    if callable(lin_res):
        try:
            base_db = str(_rs._pkg_attr("_db_path", _rs._db_path)())
        except Exception:
            base_db = None
        for q_sid, q_sc in (
            (sid, coords[1] if coords else ""),
            (sid, ""),
            ("", coords[0] if coords else ""),
        ):
            if not q_sid and not q_sc:
                continue
            try:
                route = lin_res(q_sid, scope_id=q_sc, base_db_path=base_db)
                if route and route.get("root_owner_session"):
                    return str(route["root_owner_session"]).strip()
            except Exception:
                pass
    return ""


def _vault_dirs_for_coords(coords: tuple[str, str] | None, *, session_id: str = "") -> list[Path]:
    if not coords:
        return []
    db_file = _rs._resolve_hook_db_path(session_id, scope_id=coords[1]) or ""
    if not db_file:
        try:
            db_file = str(_rs._pkg_attr("_db_path", _rs._db_path)())
        except Exception:
            db_file = ""
    if not db_file:
        return []
    root_owner = _resolve_root_owner_for_coords(session_id, coords)
    bus_m = _rs._bus_mod()
    blob_owner_fn = getattr(bus_m, "blob_root_for_owner", None)
    vault_fn = getattr(bus_m, "blob_vault_dir", None)
    base = Path(db_file).resolve(strict=False).parent / "blobs"
    dirs: list[Path] = []
    for raw_id in dict.fromkeys((coords[0], coords[1])):
        sid = str(raw_id or "").strip()
        if not sid:
            continue
        if root_owner and callable(blob_owner_fn):
            try:
                d = Path(blob_owner_fn(root_owner, sid, base_db_path=db_file)).resolve(strict=False)
                if d not in dirs:
                    dirs.append(d)
                continue
            except Exception:
                pass
        if callable(vault_fn):
            try:
                d = Path(vault_fn(sid, db_path=db_file)).resolve(strict=False)
                if d not in dirs:
                    dirs.append(d)
                continue
            except Exception:
                pass
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", sid)
        d = (base / safe).resolve(strict=False)
        if d not in dirs:
            dirs.append(d)
    return dirs


def _session_scratch_dirs_for_coords(
    coords: tuple[str, str] | None,
    *,
    session_id: str = "",
) -> list[Path]:
    if not coords:
        return []
    db_file = _rs._resolve_hook_db_path(session_id, scope_id=coords[1]) or ""
    if not db_file:
        try:
            db_file = str(_rs._pkg_attr("_db_path", _rs._db_path)())
        except Exception:
            db_file = ""
    root_owner = _resolve_root_owner_for_coords(session_id, coords)
    scr_fn = getattr(_rs._bus_mod(), "scratch_root_for_owner", None)
    dirs: list[Path] = []

    def _add_dir(raw_dir: str | os.PathLike[str]) -> None:
        norm = _from_msys_drive_path(_strip_win32_verbatim_prefix(str(raw_dir or "")))
        if not norm:
            return
        for rv in _realpath_variants(Path(norm)):
            if rv not in dirs:
                dirs.append(rv)

    for raw_id in dict.fromkeys((coords[1], coords[0])):
        sc = str(raw_id or "").strip()
        if not sc:
            continue
        if root_owner and callable(scr_fn):
            try:
                _add_dir(scr_fn(root_owner, sc, base_db_path=db_file or None))
            except Exception:
                pass
        else:
            try:
                _sbr_fn = _rs._pkg_attr("swarm_bus_root", lambda _p=None: _path_utils.swarm_bus_root(_hermes_home_dir()))
                bus_root = Path(str(_sbr_fn(db_file or None)))
                safe = re.sub(r"[^A-Za-z0-9._-]+", "_", sc)
                _add_dir(bus_root / "sessions" / "owner" / "scratch" / safe)
            except Exception:
                pass

    if session_id:
        try:
            conn, mc = _rs._open_unpooled(session_id, scope_id=coords[1])
            if conn is None and coords[0]:
                conn, mc = _rs._open_unpooled(str(coords[0]), scope_id=coords[1])
            if conn is not None:
                try:
                    member = _rs._roster_row(conn, coords[1], session_id)
                    canon_sid = str((member or {}).get("child_session") or session_id)
                    step = _rs._step_for_session(conn, coords[1], canon_sid)
                    wp = _rs._step_allowed_paths(step) or _rs._roster_allowed_paths(member)
                    sc_dir = _rs._step_scratch_dir(step, wp)
                    if sc_dir:
                        _add_dir(sc_dir)
                    for p_pat in wp:
                        norm_pat = _from_msys_drive_path(str(p_pat or "").strip()).replace("\\", "/")
                        if "/scratch/" in norm_pat.lower() or norm_pat.lower().endswith("/scratch"):
                            _add_dir(norm_pat.rstrip("/*"))
                    hh = _hermes_home_dir()
                    for r_tok in dict.fromkeys(
                        t for t in (
                            str((member or {}).get("role_name") or "").strip(),
                            str((member or {}).get("role_profile") or "").strip(),
                            str((step or {}).get("role_profile") or "").strip(),
                        ) if t
                    ):
                        safe_r = re.sub(r"[^A-Za-z0-9._-]+", "_", r_tok)
                        _add_dir(hh / "cache" / "scratch" / coords[1] / safe_r)
                        if coords[0] and coords[0] != coords[1]:
                            _add_dir(hh / "cache" / "scratch" / coords[0] / safe_r)
                finally:
                    _rs._close_conn(conn, force_close=mc)
        except Exception:
            pass
    return dirs


def _is_active_vault_read(
    tool_name: str,
    args: Any,
    coords: tuple[str, str] | None,
    *,
    session_id: str = "",
) -> bool:
    if not coords or tool_name not in ("read_file", "view_file", "read_media", "vision_analyze"):
        return False
    payload = _rs._args_dict(args)
    raw = str(
        payload.get("path")
        or payload.get("file_path")
        or payload.get("image_url")
        or payload.get("image_path")
        or ""
    ).strip()
    if not raw:
        return False
    low = raw.lower()
    if low.startswith(("http://", "https://", "data:")):
        return False
    vault_dirs = _vault_dirs_for_coords(coords, session_id=session_id)
    if not vault_dirs:
        return False
    if low.startswith("swarm-blob://"):
        rest = raw[len("swarm-blob://") :].strip("/")
        segs = [s for s in rest.split("/") if s]
        if not segs or ".." in segs:
            return False
        allowed_names = {d.name.lower() for d in vault_dirs}
        return segs[0].lower() in allowed_names
    clean = _normalize_uri_or_path_str(raw)
    if ".." in re.split(r"[\\/]+", clean):
        return False
    try:
        db_dir = Path(_rs._resolve_hook_db_path(session_id, scope_id=coords[1]) or _rs._pkg_attr("_db_path", _rs._db_path)()).resolve(strict=False).parent
    except Exception:
        db_dir = None
    candidates: list[Path] = []
    p = Path(clean)
    if p.is_absolute():
        candidates.extend(_realpath_variants(p))
    else:
        for base in dict.fromkeys(
            [
                Path(_session_or_process_cwd(payload)),
                db_dir.parent.parent if db_dir and len(db_dir.parents) >= 2 else None,
                db_dir.parent if db_dir and len(db_dir.parents) >= 1 else None,
            ]
        ):
            if base is not None:
                candidates.extend(_realpath_variants(base / p))
    for cand in candidates:
        for vdir in vault_dirs:
            try:
                if cand.is_relative_to(vdir):
                    return True
            except Exception:
                continue
    return False


def _is_bus_tamper(cmd: str, *, is_exec_code: bool = False) -> bool:
    if not cmd:
        return False
    texts = [cmd]
    if not is_exec_code:
        texts.extend(_decode_ps_encoded_commands(cmd))
    for text in texts:
        if _BUS_WRITE_API_RE.search(text):
            return True
        low = text.replace("\\", "/").lower()
        touches_db = bool(_SWARM_STORE_FILES_RE.search(low)) or (
            "swarm.db" in low and ("sessions/" in low or "swarm-bus" in low or "plugin-data" in low)
        )
        if touches_db:
            if _SQL_WRITE_KW_RE.search(text) or "sqlite" in low:
                return True
            if _is_mutating_execute_code({"code": text}) if is_exec_code else _is_mutating_terminal({"command": text}):
                return True
    return False


def _collect_read_or_write_paths(tool_name: str, args: Mapping[str, Any]) -> list[str]:
    out = list(_write_targets(tool_name, args)) if tool_name in WRITE_TOOLS else []
    for k in _PATH_ARG_KEYS:
        v = args.get(k)
        if isinstance(v, str) and v.strip():
            out.append(_strip_win32_verbatim_prefix(v.strip()))
    if tool_name in ("glob", "glob_files", "find_files"):
        for pk in ("pattern", "glob", "glob_pattern"):
            pv = args.get(pk)
            if isinstance(pv, str) and ("/" in pv or "\\" in pv):
                clean_p = _strip_win32_verbatim_prefix(pv.strip())
                prefix = re.split(r"[*?\[\{]", clean_p, maxsplit=1)[0].rstrip("/\\")
                if prefix:
                    out.append(prefix)
    raw_paths = args.get("paths")
    if isinstance(raw_paths, (list, tuple)):
        for item in raw_paths:
            if isinstance(item, str) and item.strip():
                out.append(_strip_win32_verbatim_prefix(item.strip()))
    return list(dict.fromkeys(out))


def _guarded_storage_roots() -> tuple[tuple[Path, ...], tuple[Path, ...], bool, tuple[Path, ...], tuple[Path, ...]]:
    """Return (hh_variants, bus_root_variants, full_bus_root_guarded, exact_files, guarded_ancestors).

    CS-1: Never place $HERMES_HOME, $HERMES_HOME/cache, $HERMES_HOME/cache/scratch,
    or $HERMES_HOME/plugin-data in guarded_ancestors! Only swarm-bus internals are guarded.
    """
    hh_raw = Path(_strip_win32_verbatim_prefix(str(_hermes_home_dir())))
    hh_vars = _realpath_variants(hh_raw)
    base_db = _strip_win32_verbatim_prefix(_rs._explicit_db_override() or str(_rs._pkg_attr("_db_path", _rs._db_path)()))
    _sbr_fn = _rs._pkg_attr("swarm_bus_root", lambda _p=None: _path_utils.swarm_bus_root(_hermes_home_dir()))
    bus_raw = Path(_strip_win32_verbatim_prefix(str(_sbr_fn(base_db or None))))
    bus_vars = _realpath_variants(bus_raw)
    full_bus = bus_raw.name.lower() == "swarm-bus"
    db_file = Path(base_db)
    db_vars = _realpath_variants(db_file)
    exact_list: list[Path] = []
    for dv in db_vars:
        exact_list.extend([dv, Path(str(dv) + "-wal"), Path(str(dv) + "-shm")])
    for bv in bus_vars:
        for sub in (
            "swarm_bus.db",
            "swarm_bus.db-wal",
            "swarm_bus.db-shm",
            "session_lineage.db",
            "session_lineage.db-wal",
            "session_lineage.db-shm",
            "playbooks.db",
            "playbooks.db-wal",
            "playbooks.db-shm",
            "audit.log",
            "sessions",
            "blobs",
        ):
            exact_list.append(bv / sub)
    anc_list: list[Path] = list(bus_vars) if full_bus else []
    return (
        hh_vars,
        bus_vars,
        full_bus,
        tuple(dict.fromkeys(exact_list)),
        tuple(dict.fromkeys(anc_list)),
    )


def _hermes_tools_roots(hh_vars: tuple[Path, ...]) -> tuple[Path, ...]:
    out: list[Path] = []
    for hv in hh_vars:
        for tv in _realpath_variants(hv / "tools"):
            if tv not in out:
                out.append(tv)
    return tuple(out)


def _strip_hermes_tools_subpaths(text: str, hh_vars: tuple[Path, ...]) -> str:
    norm = str(text or "").replace("\\", "/")
    if not norm:
        return ""
    prefixes: list[str] = [
        "$hermes_home",
        "${hermes_home}",
        "$env:hermes_home",
        "%hermes_home%",
        "~/.hermes",
        "$home/.hermes",
        "${home}/.hermes",
        "%userprofile%/.hermes",
        "appdata/local/hermes",
        "$localappdata/hermes",
        "${localappdata}/hermes",
        "%localappdata%/hermes",
        "$env:localappdata/hermes",
    ]
    for hv in hh_vars:
        win_p = str(hv).replace("\\", "/").lower().rstrip("/")
        if win_p:
            prefixes.append(win_p)
            msys_p = _to_msys_drive_path(win_p)
            if msys_p:
                prefixes.append(msys_p)
    uniq_prefs = sorted({p for p in prefixes if p}, key=len, reverse=True)
    if not uniq_prefs:
        return norm
    pat = re.compile(
        r"(?:" + "|".join(re.escape(p) for p in uniq_prefs) + r")/tools(?:/[^\s'\"`;&|)>]*)?",
        re.IGNORECASE,
    )

    def _rep(m: re.Match[str]) -> str:
        frag = m.group(0)
        if "/.." in frag or "\\.." in frag:
            return frag
        return " <hermes_tools> "

    return pat.sub(_rep, norm)


def _cmd_mentions_own_scratch(combined_norm: str, scratch_dirs: list[Path]) -> bool:
    if not combined_norm or not scratch_dirs:
        return False
    low_blob = combined_norm.replace("\\", "/").lower()
    for d in scratch_dirs:
        if d.name and d.name.lower() in low_blob:
            return True
        win_d = str(d).replace("\\", "/").lower().rstrip("/")
        if win_d and win_d in low_blob:
            return True
        msys_d = _to_msys_drive_path(win_d)
        if msys_d and msys_d in low_blob:
            return True
    return False


def _is_obfuscated_store_probe(
    src_text: str,
    raw_cands: list[str],
    hh_vars: tuple[Path, ...],
    *,
    active_swarm: bool = False,
) -> bool:
    """Detect obfuscated/direct probes targeting swarm-bus internals (never blocking cold $HERMES_HOME/cache/plugin-data)."""
    raw_low_src = str(src_text or "").replace("\\", "/").lower()
    raw_low_cands = [str(rc).replace("\\", "/").lower() for rc in raw_cands]
    low_src = _strip_hermes_tools_subpaths(raw_low_src, hh_vars)
    stripped_cands = [_strip_hermes_tools_subpaths(rc, hh_vars) for rc in raw_low_cands]
    low_all = low_src + "\n" + "\n".join(stripped_cands)

    saw_tools_only_cands = any("<hermes_tools>" in sc for sc in (low_src, *stripped_cands))
    has_non_tools_store_kw = any(
        tok in low_all
        for tok in (
            "swarm-bus",
            "swarm_bus",
            "session_lineage",
            "playbooks.db",
            "audit.log",
            "swarm.db",
            "swarm-blob://",
            "chr(",
            "fromhex",
            "b64decode",
            "codecs.decode",
            "/..",
            "../",
        )
    )
    if saw_tools_only_cands and not has_non_tools_store_kw:
        return False

    touches_swarm_store = any(
        tok in low_all
        for tok in (
            "swarm-bus",
            "swarm_bus",
            "session_lineage",
            "playbooks.db",
            "swarm-bus/audit.log",
            "swarm-bus/sessions",
            "swarm-bus/blobs",
            "swarm-blob://",
        )
    ) or ("swarm.db" in low_all and ("sessions/" in low_all or "swarm-bus" in low_all))

    touches_hh = any(
        tok in low_all
        for tok in ("hermes_home", ".hermes", "appdata/local/hermes", "localappdata/hermes")
    ) or any(str(hv).replace("\\", "/").lower() in low_all for hv in hh_vars)

    uses_obfuscation = any(ind in low_src for ind in ("chr(", "fromhex", "b64decode", "codecs.decode")) or (
        touches_swarm_store
        and not any(
            tok in low_src
            for tok in ("swarm-bus", "swarm_bus", "session_lineage", "playbooks.db", "swarm-blob://")
        )
    )
    if touches_hh and uses_obfuscation:
        return True

    if not active_swarm:
        if not touches_swarm_store:
            return False
        uses_enum = any(
            ind in low_src
            for ind in ("os.walk", ".walk(", "listdir", "scandir", "iterdir", "iglob", "rglob", "glob(", ".glob(", "sqlite3")
        ) or bool(
            re.search(r"(?:^|[\s;|&])(?:rg|grep|find|findstr|select-string|get-childitem|gci|ls|dir|tree|type|cat|more|head|tail|get-content|gc)\b", low_src, re.IGNORECASE)
        )
        return uses_enum or uses_obfuscation

    # Active swarm sessions also cannot enumerate HERMES_HOME/plugin-data/cache outside their own scratch
    touches_env_or_store = touches_swarm_store or any(
        tok in low_all for tok in ("plugin-data", "cache/scratch")
    )
    if not (touches_hh or touches_env_or_store):
        return False
    uses_enum_or_obf = any(
        ind in low_src
        for ind in (
            "os.walk",
            ".walk(",
            "listdir",
            "scandir",
            "iterdir",
            "iglob",
            "rglob",
            "glob(",
            ".glob(",
            "chr(",
            "fromhex",
            "b64decode",
            "codecs.decode",
        )
    ) or bool(re.search(r"\b(?:iterdir|iglob|glob|rglob)\b", low_src))
    if uses_enum_or_obf:
        return True
    if touches_env_or_store and "sqlite3" in low_src:
        return True
    return bool(
        re.search(
            r"(?:^|[\s;|&])(?:rg|grep|find|findstr|select-string|get-childitem|gci|ls|dir|tree)\b",
            low_src,
            re.IGNORECASE,
        )
        or (
            re.search(r"\b(?:type|cat|more|head|tail|get-content|gc|copy|xcopy|robocopy)\b", low_src, re.IGNORECASE)
            and any(k in low_all for k in ("plugin-data", "audit.log", "swarm-bus", "swarm_bus", "session_lineage"))
        )
    )


def _swarm_storage_access_block_reason(
    eff_tool: str,
    eff_args: Mapping[str, Any],
    shell_args: Mapping[str, Any],
    *,
    is_write_tool: bool,
    is_shell: bool,
    is_exec_code: bool,
    session_id: str,
) -> str | None:
    """Enforce strict swarm-bus isolation without blocking cold-session access to $HERMES_HOME/cache/plugin-data."""
    is_read_tool = eff_tool in _READ_INSPECT_TOOLS
    if not (is_read_tool or is_write_tool or is_shell or is_exec_code):
        return None
    hh_vars, bus_vars, full_bus_dir, exact_files, guarded_ancestors = _guarded_storage_roots()
    hh = hh_vars[0]

    raw_cands: list[str] = []
    if is_read_tool or is_write_tool:
        raw_cands.extend(_collect_read_or_write_paths(eff_tool, eff_args))
    if is_exec_code:
        code = _terminal_command(eff_args)
        raw_cands.extend(_ast_all_strings(code))
        norm_cmd = code.replace("\\", "/").lower()
    elif is_shell:
        cmd = _terminal_command(shell_args)
        decoded_ps = _decode_ps_encoded_commands(cmd)
        raw_cands.extend(_extract_shell_raw_candidates(cmd, shell_args, hh, decoded_ps=decoded_ps))
        for jt_m in _JS_WRITE_TARGET_RE.finditer("\n".join([cmd, *decoded_ps])):
            jt = jt_m.group(1) or jt_m.group(2)
            if jt:
                raw_cands.append(jt)
        extra_sub = _expand_shell_inline_vars("\n".join([cmd, *decoded_ps]))
        norm_cmd = (cmd + "\n" + "\n".join(decoded_ps) + "\n" + extra_sub).replace("\\", "/").lower()
    else:
        norm_cmd = ""

    raw_cands = [_expand_home_and_env(rc, hh) for rc in raw_cands if rc]
    folded_blob = "\n".join(raw_cands).replace("\\", "/").lower()
    has_store_hint = False
    for rc in raw_cands:
        low_rc = rc.replace("\\", "/").lower()
        if (
            "swarm_bus.db" in low_rc
            or "session_lineage.db" in low_rc
            or "playbooks.db" in low_rc
            or "swarm-bus" in low_rc
            or "swarm-blob://" in low_rc
            or "audit.log" in low_rc
        ):
            has_store_hint = True
            break
    if not has_store_hint and (norm_cmd or folded_blob):
        combined_norm = (norm_cmd + "\n" + folded_blob).strip()
        has_store_hint = bool(
            _SWARM_STORE_FILES_RE.search(combined_norm)
            or "plugin-data/swarm-bus" in combined_norm
            or "swarm-bus/" in combined_norm
            or "swarm-bus" in combined_norm
            or "swarm-blob://" in combined_norm
            or ("swarm.db" in combined_norm and ("sessions/" in combined_norm or "sqlite" in combined_norm))
        )

    cwd_str = _from_msys_drive_path(_strip_win32_verbatim_prefix(_session_or_process_cwd(eff_args) or os.getcwd()))
    cd_dir = _extract_shell_cd(_terminal_command(shell_args)) if is_shell else ""
    cd_dirs = [cd_dir] if cd_dir else []
    rel_bases_no_hh = [Path(cwd_str)] + [
        Path(_from_msys_drive_path(_strip_win32_verbatim_prefix(d)))
        if os.path.isabs(_from_msys_drive_path(_strip_win32_verbatim_prefix(d)))
        else (Path(cwd_str) / _from_msys_drive_path(_strip_win32_verbatim_prefix(d)))
        for d in cd_dirs
    ]
    rel_bases_with_hh = rel_bases_no_hh + [Path.home(), hh, hh / "plugin-data", hh / "cache"]
    real_bases_with_home = rel_bases_no_hh + [Path.home()]

    resolved_targets: list[tuple[str, Path]] = []
    real_resolved_targets: list[tuple[str, Path]] = []
    for raw in raw_cands:
        low_r = raw.lower()
        if low_r.startswith(("http://", "https://", "data:")):
            continue
        if low_r.startswith("swarm-blob://"):
            resolved_targets.append((raw, Path(raw)))
            continue
        clean = _expand_home_and_env(_normalize_uri_or_path_str(raw), hh)
        if not clean:
            continue
        p = Path(clean)
        if p.is_absolute():
            for rv in _realpath_variants(p):
                resolved_targets.append((raw, rv))
                real_resolved_targets.append((raw, rv))
        else:
            bases = rel_bases_no_hh if clean.strip().replace("\\", "/") in (".", "./", "..", "../") else rel_bases_with_hh
            for base in bases:
                for rv in _realpath_variants(base / p):
                    resolved_targets.append((raw, rv))
                    if base in real_bases_with_home:
                        real_resolved_targets.append((raw, rv))

    def _is_inside_guarded(res_p: Path) -> bool:
        if full_bus_dir and any(res_p == bv or res_p.is_relative_to(bv) for bv in bus_vars):
            return True
        if any(res_p == ef or res_p.is_relative_to(ef) for ef in exact_files):
            return True
        if any(res_p == anc for anc in guarded_ancestors):
            return True
        return False

    tools_roots = _hermes_tools_roots(hh_vars)
    protected_hh_roots = tuple(
        dict.fromkeys(pv for hv in hh_vars for sub in _PROTECTED_HH_SUBDIRS for pv in _realpath_variants(hv / sub))
    )
    touched_guarded = [(raw, rp) for raw, rp in resolved_targets if raw.lower().startswith("swarm-blob://") or _is_inside_guarded(rp)]

    # Quick O(1) check before resolving swarm coords when clearly touching nothing guarded
    is_actual_mut = (
        is_write_tool
        or (is_shell and _is_mutating_terminal(shell_args))
        or (is_exec_code and _is_mutating_execute_code(eff_args))
    )
    touched_protected_hh_mut = bool(
        is_actual_mut
        and any(
            (rp == pr or rp.is_relative_to(pr))
            for _, rp in real_resolved_targets
            for pr in protected_hh_roots
        )
    )
    if not touched_protected_hh_mut and is_actual_mut and tools_roots:
        for _, rp in real_resolved_targets:
            if any(rp == tr or rp.is_relative_to(tr) for tr in tools_roots):
                touched_protected_hh_mut = True
                break

    # Resolve coords lazily only when needed (store hint, guarded path, or HERMES_HOME mention)
    coords = _rs._resolve_swarm_coords(session_id) if session_id else None
    is_armed = _rs._is_user_armed(session_id) if session_id else False
    active_swarm = coords is not None

    obfuscated_probe = (is_shell or is_exec_code) and _is_obfuscated_store_probe(
        norm_cmd,
        raw_cands,
        hh_vars,
        active_swarm=active_swarm,
    )
    if not touched_guarded and not has_store_hint and not obfuscated_probe and not touched_protected_hh_mut:
        # Also block active swarm sessions from reading/writing legacy cache/scratch outside own scratch
        if active_swarm:
            cs_vars = _realpath_variants(hh / "cache" / "scratch")
            own_scratch_dirs = _session_scratch_dirs_for_coords(coords, session_id=session_id)
            for _, rp in resolved_targets:
                if any(rp == cs or rp.is_relative_to(cs) for cs in cs_vars):
                    if not any(rp == sd or rp.is_relative_to(sd) for sd in own_scratch_dirs):
                        return "[swarm] Reading or modifying foreign scratch directories is blocked."
        return None

    is_mut = is_actual_mut or is_exec_code
    own_scratch_dirs = _session_scratch_dirs_for_coords(coords, session_id=session_id) if coords else []
    own_wt_dirs = _session_own_worktree_dirs(coords, session_id=session_id) if coords else []

    mut_rps: list[Path] = []
    mut_unresolved = False
    if is_mut:
        raw_mut_targets: list[str] = []
        if is_write_tool:
            raw_mut_targets = _write_targets(eff_tool, eff_args)
        elif is_exec_code:
            _, raw_mut_targets, mut_unresolved = _inspect_execute_code_detail(_terminal_command(eff_args))
        elif is_shell:
            scratch_hint = str(own_scratch_dirs[0]) if own_scratch_dirs else ""
            raw_mut_targets = _mut_target_paths(
                eff_tool,
                shell_args,
                is_write_tool=False,
                is_exec_code=False,
                scratch_dir=scratch_hint,
            )
            for cand in _shell_candidate_texts(norm_cmd):
                c_ana = _analyze_shell(cand)
                c_skel = c_ana["skeleton"]
                if _PYTHON_INLINE_RE.search(c_skel):
                    for chunk in (*c_ana["quoted_literals"], *c_ana["heredoc_bodies"]):
                        sub_mut, _, sub_unres = _inspect_execute_code_detail(chunk)
                        if sub_mut and sub_unres:
                            mut_unresolved = True
                if _NODE_INLINE_RE.search(c_skel):
                    js_chunks_str = "\n".join((*c_ana["quoted_literals"], *c_ana["heredoc_bodies"]))
                    js_blob = js_chunks_str.lower()
                    js_targets = [
                        m.group(1) or m.group(2)
                        for m in _JS_WRITE_TARGET_RE.finditer(js_chunks_str)
                        if (m.group(1) or m.group(2))
                    ]
                    if js_targets:
                        raw_mut_targets.extend(js_targets)
                    elif any(ind in js_blob for ind in _JS_MUTATION_INDICATORS) and not raw_mut_targets:
                        mut_unresolved = True
        base_cwd = _session_or_process_cwd(eff_args)
        for mt in raw_mut_targets:
            m_clean = _from_msys_drive_path(_expand_home_and_env(_normalize_uri_or_path_str(mt), _hermes_home_dir()))
            if not m_clean:
                continue
            mp = Path(m_clean)
            if mp.is_absolute():
                mut_rps.extend(_realpath_variants(mp))
            elif base_cwd:
                try:
                    mut_rps.extend(_realpath_variants(Path(_from_msys_drive_path(base_cwd)) / mp))
                except Exception:
                    pass

    if touched_protected_hh_mut:
        non_scratch_hh_mut = False
        for _, rp in real_resolved_targets:
            if any(rp == pr or rp.is_relative_to(pr) for pr in protected_hh_roots):
                if not any(rp == sd or rp.is_relative_to(sd) for sd in own_scratch_dirs):
                    non_scratch_hh_mut = True
                    break
        if non_scratch_hh_mut:
            return "[swarm] Modifying protected HERMES_HOME tool directories is blocked for all sessions."

    if obfuscated_probe and not _cmd_mentions_own_scratch(norm_cmd + "\n" + folded_blob, own_scratch_dirs):
        return (
            "[swarm] Direct enumeration or inspection of internal swarm-bus storage is "
            "blocked for all sessions. Use `hive_*` tools instead."
        )

    combined_check = norm_cmd + "\n" + folded_blob
    if combined_check and (
        _SWARM_STORE_FILES_RE.search(combined_check)
        or "swarm-bus/audit.log" in combined_check
        or ("swarm.db" in combined_check and ("sessions/" in combined_check or "swarm-bus" in combined_check))
    ):
        return (
            "[swarm] Direct access to swarm_bus.db, session_lineage.db, playbooks.db, or swarm session stores is "
            "blocked for all sessions. Use `hive_*` tools instead."
        )

    # Cold / non-swarm sessions (coords is None and not is_armed): only block swarm-bus internals
    if coords is None and not is_armed:
        for raw, rp in touched_guarded:
            if raw.lower().startswith("swarm-blob://"):
                return "[swarm] Access to swarm blob URIs outside an active session is blocked."
            name_low = rp.name.lower()
            if name_low.endswith((".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3")) or name_low == "audit.log":
                return (
                    "[swarm] Direct access to swarm_bus.db, session_lineage.db, or internal store files is "
                    "blocked for all sessions. Use `hive_*` tools instead."
                )
            if full_bus_dir and any(rp == bv or rp.is_relative_to(bv) for bv in bus_vars):
                return "[swarm] Direct access to internal swarm-bus storage is blocked outside an active swarm."
            if any(rp == ef or rp.is_relative_to(ef) for ef in exact_files):
                return "[swarm] Direct access to internal swarm-bus storage is blocked outside an active swarm."
        if has_store_hint and combined_check:
            has_explicit_bus_store = any(
                tok in combined_check
                for tok in (
                    "swarm-bus/sessions",
                    "swarm-bus/blobs",
                    "swarm-bus/audit.log",
                    "swarm_bus.db",
                    "session_lineage.db",
                    "playbooks.db",
                    "plugin-data/swarm-bus",
                )
            )
            if has_explicit_bus_store:
                return "[swarm] Direct access to internal swarm-bus storage is blocked for all sessions."
        return None

    for raw, rp in touched_guarded:
        if raw.lower().startswith("swarm-blob://"):
            if is_mut or not coords or not _is_active_vault_read(eff_tool, {"path": raw}, coords, session_id=session_id):
                return "[swarm] Access to swarm blob URIs outside your own active session is blocked."
            continue
        name_low = rp.name.lower()
        if name_low.endswith((".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3")) or name_low == "audit.log":
            return (
                "[swarm] Direct access to swarm_bus.db, session_lineage.db, or internal store files is "
                "blocked for all sessions. Use `hive_*` tools instead."
            )
        if any(rp == anc for anc in guarded_ancestors):
            return (
                "[swarm] Listing or searching internal `swarm-bus` root is "
                "blocked. Use `hive_*` tools or your assigned workspace/scratch instead."
            )
        if not coords:
            return "[swarm] Access to internal swarm-bus or session scratch storage is blocked outside an active owned swarm."
        allowed_blobs = _vault_dirs_for_coords(coords, session_id=session_id)
        in_own_blob = any(rp == d or rp.is_relative_to(d) for d in allowed_blobs)
        in_own_scratch = any(rp == d or rp.is_relative_to(d) for d in own_scratch_dirs)
        in_own_worktree = any(rp == d or rp.is_relative_to(d) for d in own_wt_dirs)
        is_rp_mut = is_mut and (
            mut_unresolved
            or not mut_rps
            or any(rp == mrp or rp.is_relative_to(mrp) or mrp.is_relative_to(rp) for mrp in mut_rps)
        )
        if is_rp_mut:
            if not (in_own_scratch or in_own_worktree):
                return "[swarm] Modifying internal swarm-bus, blob, or other sessions' scratch paths is blocked."
        else:
            if (eff_tool in ("execute_code",) and mut_unresolved) or not (in_own_blob or in_own_scratch or in_own_worktree):
                return "[swarm] Reading internal swarm-bus, other sessions' blobs, or other sessions' scratch directories is blocked."

    if has_store_hint and not touched_guarded and combined_check:
        raw_lows = {rc.replace("\\", "/").lower() for rc in raw_cands}
        owns_scratch_ref = bool((own_scratch_dirs or own_wt_dirs) and _cmd_mentions_own_scratch(combined_check, [*own_scratch_dirs, *own_wt_dirs]))
        has_explicit_bus_store = any(
            tok in combined_check
            for tok in ("swarm-bus/sessions", "swarm-bus/blobs", "swarm-bus/audit.log", "swarm_bus.db", "session_lineage.db", "playbooks.db")
        )
        if (has_explicit_bus_store and not owns_scratch_ref) or ("plugin-data/swarm-bus" in combined_check and not owns_scratch_ref):
            return "[swarm] Direct access to internal swarm-bus storage is blocked for all sessions."
        if ("swarm-bus" in raw_lows or "swarm_bus" in raw_lows or "session_lineage" in raw_lows) and not owns_scratch_ref and any(
            ind in combined_check for ind in ("plugin-data", "sessions", "blobs", "sqlite", "listdir", "iterdir", "glob", "iglob", "rglob", "walk", "open(", "joinpath", "join-path", "scandir", "swarm")
        ):
            return "[swarm] Direct access to internal swarm-bus storage is blocked for all sessions."
    return None


def _session_own_worktree_dirs(coords: tuple[str, str] | None, session_id: str = "") -> list[Path]:
    if not coords or not session_id:
        return []
    scope_id = str(coords[1] or "")
    if not scope_id:
        return []
    try:
        conn, mc = _rs._open_unpooled(session_id, scope_id=scope_id)
        if conn is None and coords[0]:
            conn, mc = _rs._open_unpooled(str(coords[0]), scope_id=scope_id)
        if conn is None:
            return []
        try:
            row = conn.execute(
                "SELECT worktree_path FROM roster WHERE scope_id=? AND (child_session=? OR (tip_session_id!='' AND tip_session_id=?)) LIMIT 1",
                (scope_id, session_id, session_id),
            ).fetchone()
            wt_raw = str((row["worktree_path"] if isinstance(row, Mapping) or hasattr(row, "keys") else row[0]) if row else "" or "").strip()
            if not wt_raw:
                return []
            return list(_realpath_variants(Path(_from_msys_drive_path(wt_raw))))
        finally:
            _rs._close_conn(conn, force_close=mc)
    except Exception:
        return []


def _caller_own_scratch_dirs(
    session_id: str,
    coords: tuple[str, str] | None,
    step: Mapping[str, Any] | None,
    member: Mapping[str, Any] | None,
    *,
    write_paths: tuple[str, ...] | list[str] = (),
) -> list[Path]:
    dirs: list[Path] = []
    wp = list(write_paths) if write_paths else list(_rs._step_allowed_paths(step) or _rs._roster_allowed_paths(member))
    raw_sc = _rs._step_scratch_dir(step, wp)
    if raw_sc:
        clean = _from_msys_drive_path(_expand_home_and_env(_normalize_uri_or_path_str(raw_sc), _hermes_home_dir()))
        if clean:
            for rv in _realpath_variants(Path(clean)):
                if rv not in dirs:
                    dirs.append(rv)
    if not dirs and coords:
        dirs.extend(_session_scratch_dirs_for_coords(coords, session_id=session_id))
    return dirs


def _is_safe_tmp_target(clean_path: str) -> bool:
    norm = str(clean_path or "").replace("\\", "/").strip()
    if not norm or _path_utils.has_ntfs_ads_or_trailing_junk(norm):
        return False
    low = norm.lower()
    if ".." in low or any(tok in low for tok in ("hermes", "swarm_bus", "swarm-bus", "session_lineage", "playbooks.db")):
        return False
    if low.endswith((".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3")):
        return False
    if low.startswith("/tmp/"):
        return True
    try:
        cand = _path_utils.norm_abs_path(norm, resolve_symlinks=False)
        for tr in _path_utils.safe_temp_roots():
            if _path_utils.is_within_root(cand, tr, resolve_symlinks=False):
                return not _path_utils.has_reparse_or_symlink_ancestor(cand, allow_readonly_deps=False)
    except Exception:
        return False
    return False


def _has_unsafe_target_path(target: str, *, worktree_root: str = "") -> str | None:
    """Return block reason if target has NTFS ADS/trailing junk or escaping symlink/reparse point."""
    raw = str(target or "").strip()
    if not raw:
        return None
    clean = _from_msys_drive_path(_expand_home_and_env(_normalize_uri_or_path_str(raw), _hermes_home_dir()))
    if not clean:
        return None
    if _path_utils.has_ntfs_ads_or_trailing_junk(clean) or _path_utils.has_ntfs_ads_or_trailing_junk(raw):
        return f"[swarm] Rejected path with NTFS ADS stream or trailing dot/space: {target!r}."
    try:
        p = Path(clean)
        if p.is_absolute():
            if _path_utils.has_reparse_or_symlink_ancestor(
                p,
                allow_readonly_deps=bool(worktree_root),
                worktree_root=worktree_root or None,
            ):
                # Allow if symlink is strictly within safe_temp_roots when POSIX /var/folders -> /private/var/folders
                is_safe_tmp = any(_path_utils.is_within_root(p, tr, resolve_symlinks=True) for tr in _path_utils.safe_temp_roots())
                if not is_safe_tmp:
                    return f"[swarm] Rejected path traversing a symlink or junction: {target!r}."
    except Exception:
        pass
    return None


def _is_target_in_dirs(
    target: str,
    dirs: list[Path] | tuple[Path, ...],
    *,
    base_cwd: str = "",
    project_root: str = "",
    target_cwd: str = "",
    allow_safe_tmp: bool = False,
    worktree_root: str = "",
) -> bool:
    if not dirs:
        return False
    if _path_utils.has_ntfs_ads_or_trailing_junk(target):
        return False
    clean = _from_msys_drive_path(_expand_home_and_env(_normalize_uri_or_path_str(target), _hermes_home_dir()))
    if not clean or any(ch in clean for ch in "*?[") or _is_bus_db_write_targets([clean]):
        return False
    if _path_utils.has_ntfs_ads_or_trailing_junk(clean):
        return False
    if allow_safe_tmp and _is_safe_tmp_target(clean):
        try:
            cand_p = _path_utils.norm_abs_path(clean, resolve_symlinks=False)
            tmp_roots = tuple(_path_utils.safe_temp_roots())
            ws_roots = [
                _path_utils.norm_abs_path(_from_msys_drive_path(str(anc).strip()), resolve_symlinks=False)
                for anc in (project_root, base_cwd, target_cwd)
                if str(anc or "").strip()
            ]
            in_workspace = any(
                _path_utils.is_within_root(cand_p, wr, resolve_symlinks=False)
                for wr in ws_roots
                if wr not in tmp_roots
            )
            if not in_workspace:
                return True
        except Exception:
            pass
    p = Path(clean)
    variants: list[Path] = []
    if p.is_absolute():
        if _path_utils.has_reparse_or_symlink_ancestor(
            p,
            allow_readonly_deps=bool(worktree_root),
            worktree_root=worktree_root or None,
        ):
            return False
        variants.extend(_realpath_variants(p))
    else:
        try:
            proc_cwd = os.getcwd()
        except Exception:
            proc_cwd = ""
        for anchor in dict.fromkeys(a for a in (target_cwd, base_cwd, project_root, proc_cwd) if str(a or "").strip()):
            anc = _from_msys_drive_path(str(anchor).strip())
            try:
                cand_p = Path(anc) / p
                if _path_utils.has_reparse_or_symlink_ancestor(
                    cand_p,
                    allow_readonly_deps=bool(worktree_root),
                    worktree_root=worktree_root or None,
                ):
                    continue
                variants.extend(_realpath_variants(cand_p))
            except Exception:
                continue
    return any(rv == d or rv.is_relative_to(d) for rv in variants for d in dirs)


def _entry_is_scratch_confined(
    tool_name: str,
    args_obj: Any,
    own_dirs: list[Path],
    *,
    is_write: bool,
    is_shell: bool,
    is_exec: bool,
    scratch_dir: str = "",
    base_cwd: str = "",
    target_cwd: str = "",
    project_root: str = "",
    target_list: list[str] | None = None,
    allow_safe_tmp: bool = True,
) -> bool:
    if not own_dirs:
        return False
    if is_write:
        targets = list(target_list) if target_list is not None else _write_targets(tool_name, args_obj)
        return bool(targets) and all(
            _is_target_in_dirs(t, own_dirs, base_cwd=base_cwd, project_root=project_root, target_cwd=target_cwd)
            for t in targets
        )
    if is_exec:
        mut, targets, unres = _inspect_execute_code_detail(_terminal_command(args_obj))
        return bool(
            mut
            and not unres
            and targets
            and all(
                _is_target_in_dirs(t, own_dirs, base_cwd=base_cwd, project_root=project_root, target_cwd=target_cwd)
                for t in targets
            )
        )
    if not is_shell:
        return False
    cmd = _terminal_command(args_obj)
    if not cmd:
        return False
    saw_target = False
    for cand in _shell_candidate_texts(cmd):
        var_map = _extract_shell_vars(cand)
        analyzed = _analyze_shell(cand)
        skel = analyzed["skeleton"]
        if _DISALLOWED_SCRATCH_SHELL_RE.search(skel) or _SCRATCH_PKG_INSTALL_RE.search(cand):
            return False
        redir_targets = [_expand_shell_target(t, var_map, scratch_dir=scratch_dir) for t in analyzed["targets"]]
        for rt in redir_targets:
            if not _is_target_in_dirs(rt, own_dirs, base_cwd=base_cwd, project_root=project_root, target_cwd=target_cwd, allow_safe_tmp=allow_safe_tmp):
                return False
            saw_target = True
        for cd_m in re.finditer(r"(?:^|\s)(?:-o\s+)?cache_dir=([^\s'\"`;&|)>]+|'[^']+'|\"[^\"]+\")", cand, re.IGNORECASE):
            cdir_raw = cd_m.group(1).strip("'\"")
            cdir = _expand_shell_target(cdir_raw, var_map, scratch_dir=scratch_dir)
            if not _is_target_in_dirs(cdir, own_dirs, base_cwd=base_cwd, project_root=project_root, target_cwd=target_cwd, allow_safe_tmp=allow_safe_tmp):
                return False
            saw_target = True
        if _NODE_INLINE_RE.search(skel):
            js_chunks = (*analyzed["quoted_literals"], *analyzed["heredoc_bodies"])
            js_blob = "\n".join(js_chunks)
            if any(ind in js_blob.lower() for ind in _JS_MUTATION_INDICATORS):
                js_targets = [m.group(1) or m.group(2) for m in _JS_WRITE_TARGET_RE.finditer(js_blob) if (m.group(1) or m.group(2))]
                if not js_targets:
                    return False
                for jt in js_targets:
                    exp_jt = _expand_shell_target(jt, var_map, scratch_dir=scratch_dir)
                    if not _is_target_in_dirs(exp_jt, own_dirs, base_cwd=base_cwd, project_root=project_root, target_cwd=target_cwd, allow_safe_tmp=allow_safe_tmp):
                        return False
                    saw_target = True
            else:
                saw_target = True
        if _PYTHON_INLINE_RE.search(skel):
            py_mutated = False
            for chunk in (*analyzed["quoted_literals"], *analyzed["heredoc_bodies"]):
                sub_mut, sub_targets, sub_unres = _inspect_execute_code_detail(chunk)
                if sub_mut:
                    py_mutated = True
                    if sub_unres or not sub_targets:
                        return False
                    for st in sub_targets:
                        exp_st = _expand_shell_target(st, var_map, scratch_dir=scratch_dir)
                        if not _is_target_in_dirs(exp_st, own_dirs, base_cwd=base_cwd, project_root=project_root, target_cwd=target_cwd, allow_safe_tmp=allow_safe_tmp):
                            return False
                        saw_target = True
            if not py_mutated and (*analyzed["quoted_literals"], *analyzed["heredoc_bodies"]):
                saw_target = True
        for seg in re.split(r"(?:&&|\|\||[;|\r\n]+)", cand):
            seg_clean = seg.strip()
            if not seg_clean:
                continue
            seg_skel = _analyze_shell(seg_clean)["skeleton"]
            if not any(pat.search(seg_skel) for pat in _MUTATING_SHELL_PATTERNS):
                continue
            seg_no_redir = re.sub(r">>?.*", "", seg_clean).strip()
            toks = [m.group(1) or m.group(2) or m.group(3) or "" for m in _SHELL_TOKEN_SPLIT_RE.finditer(seg_no_redir)]
            toks = [t for t in toks if t]
            idx = 0
            while idx < len(toks) and ("=" in toks[idx] or toks[idx].lower() in ("env", "command", "builtin", "nohup")):
                idx += 1
            if idx >= len(toks):
                return False
            verb_raw = toks[idx].replace("\\", "/").rsplit("/", 1)[-1].lower()
            verb = re.sub(r"\.(?:exe|cmd|bat)$", "", verb_raw)
            if verb in _SCRATCH_READONLY_RUNNER_VERBS:
                continue
            if verb not in _SCRATCH_SAFE_VERBS:
                return False
            path_args = [
                _expand_shell_target(t, var_map, scratch_dir=scratch_dir)
                for t in toks[idx + 1 :]
                if not t.startswith("-")
            ]
            if not path_args:
                return False
            for pa in path_args:
                if not _is_target_in_dirs(pa, own_dirs, base_cwd=base_cwd, project_root=project_root, target_cwd=target_cwd, allow_safe_tmp=allow_safe_tmp):
                    return False
                saw_target = True
    return saw_target


def _is_spoof_command(command: str) -> bool:
    cmd = (command or "").strip()
    if not cmd:
        return True
    if re.match(r"^\s*(?:echo|printf|write-output|true|:)(?:\s|$)", cmd, re.IGNORECASE):
        return True
    if re.search(
        r"(?:--help|--collect-only|--version|\|\|\s*true\b|\|\|\s*:\b|\|\s*true\b|;\s*true\b|(?:;\s*|\|\|\s*)exit\s+0\b)",
        cmd,
        re.IGNORECASE,
    ):
        return True
    return False


def _norm_posix(path: str, cwd: str = "") -> str:
    raw = _from_msys_drive_path((path or "").strip())
    if not raw:
        return ""
    p = Path(raw)
    if cwd and p.is_absolute():
        try:
            p = p.relative_to(Path(_from_msys_drive_path(cwd)))
        except Exception:
            pass
    norm = os.path.normpath(str(p)).replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _matches_pattern(target: str, pattern: str, cwd: str = "") -> bool:
    t = _norm_posix(target, cwd).lower()
    p = _norm_posix(pattern, cwd).lower()
    if not t or not p:
        return False
    if any(ch in p for ch in "*?["):
        if fnmatch.fnmatch(t, p):
            return True
        try:
            if PurePosixPath(t).match(p):
                return True
        except Exception:
            pass
        return fnmatch.fnmatch(os.path.basename(t), p)
    p_clean = p.rstrip("/")
    return t == p_clean or t.startswith(p_clean + "/")


def _extract_project_root_from_obj(obj: Any) -> str:
    if isinstance(obj, str) and obj.strip():
        try:
            obj = json.loads(obj)
        except Exception:
            m = _PROJECT_ROOT_RE.search(obj)
            return m.group(1).strip().rstrip(".,;") if m else ""
    if not isinstance(obj, Mapping):
        return ""
    for key in ("project_root", "repo_root", "workdir", "workspace", "root_dir"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    for key in ("goal", "objective"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            m = _PROJECT_ROOT_RE.search(val)
            if m:
                return m.group(1).strip().rstrip(".,;")
    return ""


def _project_root_for_step(scope: Mapping[str, Any] | None, step: Mapping[str, Any] | None) -> str:
    if step:
        root = _extract_project_root_from_obj(step.get("work_packet_json"))
        if root:
            return root
    if scope:
        root = _extract_project_root_from_obj(scope.get("vision_anchor_json"))
        if root:
            return root
    return ""


def _matches_allowed_target(
    target: str,
    pattern: str,
    base_cwd: str = "",
    project_root: str = "",
    *,
    target_cwd: str = "",
) -> bool:
    raw_t = _from_msys_drive_path(str(target or "").strip())
    raw_p = _from_msys_drive_path(str(pattern or "").strip())
    if not raw_t or not raw_p:
        return False
    try:
        is_abs_target = Path(raw_t).is_absolute()
        is_abs_pat = Path(raw_p).is_absolute()
    except Exception:
        is_abs_target = False
        is_abs_pat = False

    t_cwd = str(target_cwd or "").strip()
    if not is_abs_target and (t_cwd or project_root or base_cwd):
        t_anchors = (t_cwd,) if t_cwd else tuple(dict.fromkeys(a for a in (project_root, base_cwd) if str(a or "").strip()))
        p_anchors = tuple(dict.fromkeys(a for a in (project_root, base_cwd) if str(a or "").strip()))
        for ta in t_anchors:
            try:
                abs_t = str((Path(ta) / raw_t).resolve(strict=False))
            except Exception:
                continue
            if is_abs_pat:
                if _matches_pattern(abs_t, raw_p, ""):
                    return True
            else:
                for pa in p_anchors:
                    try:
                        abs_p = str((Path(pa) / raw_p).resolve(strict=False))
                    except Exception:
                        continue
                    if _matches_pattern(abs_t, abs_p, ""):
                        return True
        return False

    if project_root and _matches_pattern(raw_t, raw_p, project_root):
        return True
    if not t_cwd and _matches_pattern(raw_t, raw_p, base_cwd):
        return True
    if is_abs_target and not is_abs_pat:
        for anchor in (project_root, base_cwd):
            a_clean = str(anchor or "").strip()
            if not a_clean:
                continue
            try:
                abs_p = str((Path(a_clean) / raw_p).resolve(strict=False))
            except Exception:
                continue
            if _matches_pattern(raw_t, abs_p, ""):
                return True
    if not project_root and not t_cwd and is_abs_target and not is_abs_pat:
        p_norm = _norm_posix(raw_p, "").lower().rstrip("/")
        if p_norm and p_norm not in (".", "..") and ".." not in p_norm.split("/"):
            t_norm = _norm_posix(raw_t, "").lower()
            if any(ch in p_norm for ch in "*?["):
                if "/" in p_norm and fnmatch.fnmatch(t_norm, f"*/{p_norm}"):
                    return True
                return fnmatch.fnmatch(os.path.basename(t_norm), p_norm)
            return f"/{p_norm}/" in t_norm or t_norm.endswith(f"/{p_norm}")
    return False
