"""Low-level path normalization, matching, and protected root helpers for intent_guard."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import urllib.parse
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from ._compat import import_plugin_module as _import_plugin_module

_path_utils = _import_plugin_module(__package__, "path_utils")
_rs = _import_plugin_module(__package__, "runtime_state")
_capability = _import_plugin_module(__package__, "_policies.capability")
_PLUGIN_PKG_ROOT = _rs._PLUGIN_PKG_ROOT
_WRITE_ARG_KEYS = _rs._WRITE_ARG_KEYS
WRITE_TOOLS = _rs.WRITE_TOOLS
_READ_INSPECT_TOOLS = _rs._READ_INSPECT_TOOLS
_PROTECTED_SWARM_SKILLS = _rs._PROTECTED_SWARM_SKILLS
_DISCOVERY_TOOL_NAMES = _rs._DISCOVERY_TOOL_NAMES
_HIVE_TOOL_NAMES = _rs._HIVE_TOOL_NAMES
_BUS_STORE_REF_RE = re.compile(
    r"(?:swarm-bus|swarm_bus\.db|session_lineage|playbooks\.db|plugin-data|audit\.log|sqlite3"
    r"|hermes_home(?![}%]?[\\/]swarm-spaces[\\/][A-Za-z0-9][A-Za-z0-9._-]*"
    r"(?:[\\/](?!\.\.(?:[\\/]|$|[\s'\"`;&|)>]))[^\s'\"`;&|)>\\/]+)*[\\/]?(?:$|[\s'\"`;&|)>])))",
    re.IGNORECASE,
)
# Read-only search heads: their operands are patterns and paths, so a bus-writer *name* among them
# is data being searched for, never a call. `git grep` is handled separately (the subcommand is
# behind `git`'s own options).
_READONLY_SEARCH_VERBS = frozenset(
    {"grep", "egrep", "fgrep", "rg", "ag", "ack", "pt", "sift", "findstr", "select-string", "sls"}
)
_GIT_VALUE_OPTS = frozenset(
    {"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--config-env", "--exec-path", "--super-prefix"}
)
# Pure stdout filters a search may pipe into (`rg … | head -20`). They read stdin and print; the
# write-capable variants (`sort -o`, `sed -i`, `awk system(…)`) are caught by the mutation-flag scan.
_STDOUT_FILTER_VERBS = frozenset(
    {
        "head", "tail", "wc", "sort", "uniq", "cut", "tr", "cat", "less", "more", "nl", "column",
        "sed", "awk", "gawk", "mawk", "nawk", "grep", "egrep", "fgrep", "rg",
    }
)
_BUS_WRITE_API_NAME_RE = re.compile(
    r"\b(?:evidence_record|evidence_invalidate|verdict_record|step_submit|"
    r"step_mark_done|step_mark_failed_if_active|step_retry_or_freeze|"
    r"artifact_add|claim_upsert|claim_transfer|scope_close|roster_retire)\b"
)


def _shell_lex_module() -> Any:
    """Import the sibling ``shell_lex`` module lazily: it imports this module while it loads."""
    pkg = str(__package__ or "").strip()
    if pkg:
        import importlib

        return importlib.import_module(".shell_lex", package=pkg)
    return _import_plugin_module(__package__, "shell_lex")


def _git_subcommand(sl: Any, toks: list[str], idx: int) -> str:
    """Git subcommand word after *idx*, skipping git's own options (and their values)."""
    i = idx + 1
    n = len(toks)
    while i < n and str(toks[i]).startswith("-"):
        opt = str(toks[i]).lower()
        i += 2 if (opt in _GIT_VALUE_OPTS and i + 1 < n) else 1
    return sl._shell_base_name(str(toks[i])) if i < n else ""


def _segment_is_readonly_search(sl: Any, toks: list[str], idx: int, verb: str) -> bool:
    """True when one command segment only searches/reads (`rg …`, `grep …`, `git grep …`)."""
    if verb in _READONLY_SEARCH_VERBS:
        return True
    return verb == "git" and _git_subcommand(sl, toks, idx) == "grep"


def _is_readonly_bus_name_search(text: str) -> bool:
    """True when *text* is nothing but read-only searches over paths.

    A worker running `rg step_submit packages/` is reading the tree, not calling the bus: the
    writer name is a pattern operand. The allowance is deliberately narrow — every segment must
    be a plain search or a pure stdout filter those results are piped into (`rg … | head -20`),
    no command substitution may run code, no redirection or ``--pre`` hook may write, and the
    text may not name the store at all (``$HERMES_HOME``, ``swarm-bus``, ``plugin-data``,
    ``swarm_bus.db``, ``sqlite3``), because reaching the store *is* the tamper.
    """
    src = str(text or "").strip()
    if not src or "$(" in src or "`" in src:
        return False
    if _BUS_STORE_REF_RE.search(src):
        return False
    if "swarm-spaces" in src.lower() and re.search(r"(?:^|[\\/\s'\"`])\.{2}(?:[\\/\s'\"`]|$)", src):
        return False
    try:
        sl = _shell_lex_module()
        if sl._analyze_shell(src).get("has_redirect"):
            return False
        segs = sl._split_shell_ops_outside_quotes(src)
        if not segs:
            return False
        for pos, (prev_op, seg) in enumerate(segs):
            toks = sl._tokenize_shell_segment(sl._FD_DUP_HEAD_RE.sub(" ", seg).strip())
            if not toks:
                return False
            idx, verb = sl._shell_head_verb(toks)
            if not verb:
                return False
            # `rg …` itself, or a pure stdout filter the search is piped into (`rg … | head -20`).
            piped_filter = prev_op in ("|", "|&") and pos > 0 and verb in _STDOUT_FILTER_VERBS
            if not piped_filter and not _segment_is_readonly_search(sl, toks, idx, verb):
                return False
            if sl._has_mutating_measurement_flag(seg):
                return False
        return True
    except Exception:
        return False


class _BusWriterApiSearch:
    """Bus-writer call pattern whose ``search`` ignores read-only searches for the same names.

    The guard blocks *calling* an internal bus writer (`bus.scope_close(…)`). A read-only search
    that spells the writer name — `rg scope_close packages/`, `grep -rn "step_submit(" src`,
    `git grep artifact_add` — is reading source, so it is not a hit. Kept duck-typed to
    ``re.Pattern.search`` so the single gate call site is unchanged.
    """

    __slots__ = ("pattern",)

    def __init__(self, pattern: re.Pattern[str]) -> None:
        self.pattern = pattern

    def search(self, text: Any, *args: Any, **kwargs: Any) -> re.Match[str] | None:
        src = str(text or "")
        if not src:
            return None
        match = self.pattern.search(src, *args, **kwargs)
        if match is None or _is_readonly_bus_name_search(src):
            return None
        return match

    def findall(self, text: Any, *args: Any, **kwargs: Any) -> list[Any]:
        src = str(text or "")
        if _is_readonly_bus_name_search(src):
            return []
        return self.pattern.findall(src, *args, **kwargs)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"_BusWriterApiSearch({self.pattern.pattern!r})"


_BUS_WRITE_API_RE = _BusWriterApiSearch(_BUS_WRITE_API_NAME_RE)
_SQL_WRITE_KW_RE = re.compile(r"\b(?:insert|update|delete|replace|drop|alter|create)\b", re.IGNORECASE)
_PROJECT_ROOT_RE = re.compile(r"Project\s+root\s*:\s*([A-Za-z]:[^\s()'\"]+|/[^\s()'\"]+)", re.IGNORECASE)
_NULL_REDIR_RE = re.compile(r"^(?:/dev/null|\$null|nul)$", re.IGNORECASE)
_V4A_PATCH_PATH_RE = re.compile(
    r"^\*{3}\s+(?:Update File|Add File|Delete File|Move to)\s*:\s*(.+?)\s*$",
    re.IGNORECASE,
)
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
_DISALLOWED_SCRATCH_SHELL_RE = re.compile(
    r"(?:^|[\s;|&(])(?:sed\s+(?:-\S+\s+)*-i|(?:perl|ruby|awk)\s+-i|"
    r"git\s+(?:apply|checkout|reset|clean|restore|merge|rebase|cherry-pick|commit|rm|mv)|"
    r"dd|chmod|chown|truncate|Set-Content|Out-File|Remove-Item|Move-Item|Copy-Item|New-Item|Rename-Item|Add-Content|Clear-Content)\b",
    re.IGNORECASE,
)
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
_HYDRATED_DEP_DIR_NAMES: tuple[str, ...] = ("node_modules", ".venv", "venv")
_HYDRATED_PY_PKG_INSTALL_RE = re.compile(
    r"(?:^|[\s;|&(/\\])(?:"
    r"(?:python(?:\d+(?:\.\d+)*)?|py)(?:\.exe)?\s+-m\s+pip\s+install"
    r"|pip\d*(?:\.\d+)*(?:\.exe)?\s+install"
    r"|uv(?:\.exe)?\s+(?:pip\s+install|sync|add)"
    r")\b",
    re.IGNORECASE,
)
_HYDRATED_NODE_PKG_INSTALL_RE = re.compile(
    r"(?:^|[\s;|&(/\\])(?:"
    r"npm(?:\.(?:cmd|exe))?\s+(?:install|i|ci|update|uninstall|remove|rm|add)"
    r"|pnpm(?:\.(?:cmd|exe))?\s+(?:install|i|add|update|remove|rm)"
    r"|yarn(?:\.(?:cmd|exe))?\s+(?:install|add|upgrade|remove)"
    r")\b",
    re.IGNORECASE,
)


def _fold(raw: str) -> str:
    """NFC + casefold a path string for comparison (APFS/NFC-safe, Windows-equivalent)."""
    fn = getattr(_path_utils, "fold_path_case", None)
    if callable(fn):
        try:
            return str(fn(raw))
        except Exception:
            pass
    return str(raw or "").casefold()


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
        sdk = _import_plugin_module(__package__, "_host.sdk_compat")
        cwd_fn = getattr(sdk, "runtime_cwd", None) if sdk is not None else None
        if callable(cwd_fn):
            c = str(cwd_fn() or "").strip()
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
            variants.append(_fold(cand.replace("\\", "/")).rstrip("/"))
    if expanded:
        try:
            for rv in _realpath_variants(Path(expanded)):
                variants.append(_fold(str(rv).replace("\\", "/")).rstrip("/"))
        except Exception:
            pass
    return tuple(dict.fromkeys(v for v in variants if v))


def _installed_hermes_protected_roots(rel_subpaths: tuple[str, ...]) -> tuple[str, ...]:
    roots: list[str] = []
    hh = _hermes_home_dir()
    bases = [hh, Path.home() / ".hermes"]
    pkg_norms = {_fold(str(v).replace("\\", "/")).rstrip("/") for v in _realpath_variants(_PLUGIN_PKG_ROOT)}
    for base in bases:
        for rel in rel_subpaths:
            sub = base / rel
            raw_norm = _fold(str(sub).replace("\\", "/")).rstrip("/")
            if raw_norm:
                roots.append(raw_norm)
            try:
                for rv in _realpath_variants(sub):
                    rn = _fold(str(rv).replace("\\", "/")).rstrip("/")
                    if not rn:
                        continue
                    if any(_is_same_or_subpath(rn, pn) for pn in pkg_norms):
                        continue
                    roots.append(rn)
            except Exception:
                pass
    return tuple(dict.fromkeys(roots))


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
    t = _fold(_norm_posix(target, cwd))
    p = _fold(_norm_posix(pattern, cwd))
    if not t or not p:
        return False
    if any(ch in p for ch in "*?["):
        match_glob = getattr(_capability, "match_path_glob", None)
        if callable(match_glob):
            # Segment-aware glob matching: '*' stays inside one segment, '**' crosses directories.
            # ``_fold`` already applies OS-appropriate case folding and Unicode NFC normalization.
            return bool(match_glob(t, p, case_insensitive=False))
        return fnmatch.fnmatchcase(t, p)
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
        p_norm = _fold(_norm_posix(raw_p, "")).rstrip("/")
        if p_norm and p_norm not in (".", "..") and ".." not in p_norm.split("/"):
            t_norm = _fold(_norm_posix(raw_t, ""))
            if any(ch in p_norm for ch in "*?["):
                match_glob = getattr(_capability, "match_path_glob", None)
                if callable(match_glob):
                    if "/" in p_norm:
                        return bool(match_glob(t_norm, f"**/{p_norm}", case_insensitive=False))
                    return fnmatch.fnmatchcase(os.path.basename(t_norm), p_norm)
                if "/" in p_norm and fnmatch.fnmatch(t_norm, f"*/{p_norm}"):
                    return True
                return fnmatch.fnmatch(os.path.basename(t_norm), p_norm)
            return f"/{p_norm}/" in t_norm or t_norm.endswith(f"/{p_norm}")
    return False

# --------------------------------------------------------------------------- #
# PROJ-09 — nested sub-repositories under an umbrella folder
# --------------------------------------------------------------------------- #
#
# ``~/work/acme-app`` is often *not* a repository: it holds ``frontend/.git`` and
# ``backend/.git``. Provisioning, claims and commits then have to be attributed to the
# sub-repository a path actually belongs to, instead of to the umbrella folder (which has no
# HEAD, no index and no worktree). These helpers are the single source of that topology: the
# worktree provisioner provisions from a sub-repo, packets can name them, and a path's owner
# is decided here — never by a second, subtly different scan.

#: Directories never descended into while looking for nested repositories (dependency and build
#: trees, plus the ``.git`` directory itself).
_NESTED_REPO_SKIP_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "dist",
        "build",
        ".next",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        "target",
        ".gradle",
        ".cargo",
    }
)

#: A nested ``.git`` deeper than this is almost always a dependency cache, not a project of the
#: umbrella folder; the scan is bounded so a big tree cannot stall a spawn.
NESTED_REPO_MAX_DEPTH = 2

#: Hard cap on repositories reported for one umbrella folder.
NESTED_REPO_MAX_COUNT = 32


def _has_dot_git(path: str) -> bool:
    """True when *path* looks like a repository root (``.git`` directory *or* worktree file)."""
    dot = os.path.join(path, ".git")
    try:
        return os.path.isdir(dot) or os.path.isfile(dot)
    except OSError:
        return False


def detect_nested_repo_roots(
    root: str,
    *,
    max_depth: int = NESTED_REPO_MAX_DEPTH,
    max_repos: int = NESTED_REPO_MAX_COUNT,
) -> list[dict[str, Any]]:
    """Nested repositories under *root*, breadth-first and depth-bounded (PROJ-09).

    Returns ``[{"path": <abs>, "rel": "frontend", "git_dir": <abs>}]`` and never raises: an
    unreadable directory is skipped, a symlink/reparse point is never followed, and the scan
    stops at ``max_depth``/``max_repos`` so a huge umbrella folder costs nothing.
    """
    base = os.path.abspath(str(root or "").strip()) if str(root or "").strip() else ""
    out: list[dict[str, Any]] = []
    if not base or not os.path.isdir(base):
        return out
    frontier: list[tuple[str, int]] = [(base, 0)]
    seen: set[str] = set()
    while frontier and len(out) < max_repos:
        current, depth = frontier.pop(0)
        key = os.path.normcase(current)
        if key in seen:
            continue
        seen.add(key)
        try:
            entries = sorted(os.listdir(current))
        except OSError:
            continue
        for name in entries:
            child = os.path.join(current, name)
            if name in _NESTED_REPO_SKIP_DIRS:
                continue
            try:
                if _path_utils.is_symlink_or_reparse(child) or not os.path.isdir(child):
                    continue
            except Exception:
                continue
            if _has_dot_git(child):
                if os.path.normcase(child) == key:
                    continue
                out.append(
                    {
                        "path": child,
                        "rel": os.path.relpath(child, base).replace("\\", "/"),
                        "git_dir": os.path.join(child, ".git"),
                    }
                )
                if len(out) >= max_repos:
                    break
                continue  # never look *inside* a repository for more of them
            if depth + 1 < max(0, int(max_depth)):
                frontier.append((child, depth + 1))
    return out


def nested_repo_root_for_path(path: str, repo_roots: Any) -> str:
    """The nested repository root that *path* belongs to, or ``""`` (PROJ-09).

    Longest match wins, so ``frontend/packages/ui/x.ts`` is attributed to the deepest repository
    that contains it rather than to a parent repository's umbrella.
    """
    target = _fold(_norm_posix(str(path or "")))
    if not target:
        return ""
    best = ""
    for root in repo_roots or []:
        cand = root.get("path") if isinstance(root, dict) else str(root or "")
        cand_norm = _fold(_norm_posix(str(cand or "")))
        if not cand_norm:
            continue
        if target == cand_norm or target.startswith(cand_norm + "/"):
            if len(cand_norm) > len(_fold(_norm_posix(best))):
                best = str(cand)
    return best


def umbrella_repo_target(
    root: str,
    lane_paths: Any = (),
    *,
    repo_roots: Any = None,
    max_depth: int = NESTED_REPO_MAX_DEPTH,
) -> dict[str, Any]:
    """Decide which repository a lane rooted at *root* must be provisioned from (PROJ-09).

    * ``root`` is a repository -> ``{"repo": root, "mode": "repo"}``;
    * ``root`` is an umbrella folder with nested repositories -> the nested repo that contains
      every declared lane path (or the only one there is), ``mode="nested"``, and the whole list
      is returned so a packet can name them;
    * more than one candidate and no path to disambiguate -> ``mode="ambiguous"`` with no repo,
      because guessing would provision a worktree of the wrong project.
    """
    base = os.path.abspath(str(root or "").strip()) if str(root or "").strip() else ""
    if not base or not os.path.isdir(base):
        return {"repo": "", "mode": "missing", "repos": [], "reason": "project root missing"}
    if _has_dot_git(base):
        return {"repo": base, "mode": "repo", "repos": [], "reason": "project root is a repository"}
    roots = list(repo_roots) if repo_roots is not None else detect_nested_repo_roots(base, max_depth=max_depth)
    if not roots:
        return {"repo": "", "mode": "no_repo", "repos": [], "reason": "not a repository and no nested repositories"}
    wanted = [str(p or "").strip() for p in (lane_paths or []) if str(p or "").strip()]
    if wanted:
        owners = {nested_repo_root_for_path(p if os.path.isabs(p) else os.path.join(base, p), roots) for p in wanted}
        owners.discard("")
        if len(owners) == 1:
            return {
                "repo": owners.pop(),
                "mode": "nested",
                "repos": roots,
                "reason": "umbrella folder: every declared path belongs to one nested repository",
            }
        if len(owners) > 1:
            return {
                "repo": "",
                "mode": "ambiguous",
                "repos": roots,
                "reason": "umbrella folder: declared paths span several nested repositories; split the lane",
            }
    if len(roots) == 1:
        return {
            "repo": str(roots[0]["path"]),
            "mode": "nested",
            "repos": roots,
            "reason": "umbrella folder with a single nested repository",
        }
    return {
        "repo": "",
        "mode": "ambiguous",
        "repos": roots,
        "reason": "umbrella folder with several nested repositories; pass project_root=<subrepo> or declare paths",
    }

