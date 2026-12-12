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
_PLUGIN_PKG_ROOT = _rs._PLUGIN_PKG_ROOT
_WRITE_ARG_KEYS = _rs._WRITE_ARG_KEYS
WRITE_TOOLS = _rs.WRITE_TOOLS
_READ_INSPECT_TOOLS = _rs._READ_INSPECT_TOOLS
_PROTECTED_SWARM_SKILLS = _rs._PROTECTED_SWARM_SKILLS
_DISCOVERY_TOOL_NAMES = _rs._DISCOVERY_TOOL_NAMES
_HIVE_TOOL_NAMES = _rs._HIVE_TOOL_NAMES
_BUS_WRITE_API_RE = re.compile(
    r"\b(?:evidence_record|evidence_invalidate|verdict_record|step_submit|"
    r"step_mark_done|step_mark_failed_if_active|step_retry_or_freeze|"
    r"artifact_add|claim_upsert|claim_transfer|scope_close|roster_retire)\b"
)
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
        p_norm = _fold(_norm_posix(raw_p, "")).rstrip("/")
        if p_norm and p_norm not in (".", "..") and ".." not in p_norm.split("/"):
            t_norm = _fold(_norm_posix(raw_t, ""))
            if any(ch in p_norm for ch in "*?["):
                if "/" in p_norm and fnmatch.fnmatch(t_norm, f"*/{p_norm}"):
                    return True
                return fnmatch.fnmatch(os.path.basename(t_norm), p_norm)
            return f"/{p_norm}/" in t_norm or t_norm.endswith(f"/{p_norm}")
    return False
