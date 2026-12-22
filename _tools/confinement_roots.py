"""Swarm tools submodule: confinement_roots."""
from __future__ import annotations

import contextlib, os, re, stat, tempfile
from pathlib import Path
from typing import Any

from ._ref import tools_ref as _t

_OUTSIDE_PATH_ERR = "Path is outside the allowed workspace and scratch directories."

_WS_ROOT_KEYS = (
    "cwd",
    "project_root",
    "repo_root",
    "workspace_root",
    "workdir",
    "work_dir",
    "workspace",
    "root_dir",
)

_REAL_SCOPE_PATH_RE = re.compile(r"^(?:[A-Za-z]:[/\\]|/(?!sw-|sp-|scope))")

def _hermes_home_path() -> Path:
    """Resolve current HERMES_HOME directory cleanly."""
    if _t._path_utils is not None and callable(getattr(_t._path_utils, "hermes_home", None)):
        with contextlib.suppress(Exception):
            return Path(_t._path_utils.hermes_home()).expanduser()
    fn = getattr(_t._driver, "_hermes_home_root", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            raw = str(fn() or "").strip()
            if raw:
                return Path(raw).expanduser()
    home = os.environ.get("HERMES_HOME", "").strip()
    if not home and os.name == "nt":
        local = os.environ.get("LOCALAPPDATA", "").strip()
        if local:
            candidate = Path(local) / "hermes"
            if candidate.exists():
                return candidate
    if home:
        return Path(home).expanduser()
    return Path.home() / ".hermes"

_SYSTEM_WS_DIRS = (
    "/etc/",
    "/usr/",
    "/bin/",
    "/sbin/",
    "/var/",
    "/proc/",
    "/sys/",
    "/dev/",
    "/boot/",
    "/system/",
)

_PROJECT_MARKERS = (".git", "package.json", "pyproject.toml", "Cargo.toml", "go.mod", "Makefile")

_WS_TEXT_LABELED_RE = re.compile(
    r"(?:project[_ ]root|repo[_ ]root|workspace[_ ]root|workspace|workdir|work_dir|cwd|directory|repo)"
    r"\s*[:=]\s*(?:\"([^\"]+)\"|'([^']+)'|`([^`]+)`|([^\s,;()\"'`<>]+))",
    re.IGNORECASE,
)

_WS_TEXT_QUOTED_RE = re.compile(r"(?:[\"'`])((?:[A-Za-z]:[/\\]|/[^/\s])[^\"'`\r\n]+)(?:[\"'`])")

_WS_TEXT_WIN_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z]:[/\\][^\s\"'`()\[\]{}<>,;!?]+)")

_WS_TEXT_POSIX_RE = re.compile(r"(?<![:/A-Za-z0-9_.])(/[A-Za-z0-9._~+-]+(?:/[A-Za-z0-9._~+-]+)+)")

_READONLY_DEP_DIRS = frozenset({".venv", "venv", "node_modules", "__pycache__"})

def _has_ntfs_ads_or_trailing_junk(raw_path: str) -> bool:
    """Reject NTFS Alternate Data Streams (file:stream) and Windows trailing dot/space evasions."""
    if _t._path_utils is not None and callable(getattr(_t._path_utils, "has_ntfs_ads_or_trailing_junk", None)):
        with contextlib.suppress(Exception):
            return bool(_t._path_utils.has_ntfs_ads_or_trailing_junk(raw_path))
    s = str(raw_path or "")
    if not s:
        return False
    # Drive prefix X: is allowed at index 1; any other ':' indicates ADS or scheme confusion.
    check_colon = s[2:] if (len(s) >= 2 and s[1] == ":" and s[0].isalpha()) else s
    if ":" in check_colon:
        return True
    if os.name == "nt":
        for seg in s.replace("\\", "/").split("/"):
            if seg and seg not in (".", "..") and (seg.endswith(".") or seg.endswith(" ")):
                return True
    return False

def _is_symlink_or_reparse_point(p: Path) -> bool:
    """Return True if *p* is a POSIX symlink OR Windows NTFS reparse point (junction/symlink)."""
    try:
        if p.is_symlink():
            return True
    except Exception:
        return True
    try:
        st = os.lstat(p)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if bool(getattr(st, "st_file_attributes", 0) & reparse_flag):
            return True
    except FileNotFoundError:
        return False
    except Exception:
        return True
    return False

def _strip_verbatim_prefix_local(raw: str) -> str:
    """Strip Win32 extended-length prefix (``\\\\?\\`` / ``\\\\?\\UNC\\``)."""
    text = str(raw or "")
    pu_strip = getattr(_t._path_utils, "strip_win32_verbatim_prefix", None) if _t._path_utils is not None else None
    if callable(pu_strip):
        with contextlib.suppress(Exception):
            return str(pu_strip(text))
    if text.startswith("\\\\?\\UNC\\") or text.startswith("//?/UNC/"):
        return "\\\\" + text[8:]
    if text.startswith("\\\\?\\") or text.startswith("//?/"):
        return text[4:]
    return text


_WIN_SYS_PREFIX_RE = re.compile(
    r"^[a-z]:/(?:windows|program files|program files \(x86\)|programdata)/",
    re.IGNORECASE,
)
_FALLBACK_POSIX_SYS_PREFIXES: tuple[str, ...] = (
    "/etc/",
    "/bin/",
    "/sbin/",
    "/usr/",
    "/proc/",
    "/sys/",
    "/dev/",
    "/boot/",
)


def _is_dangerous_dep_target(resolved: Path) -> bool:
    """Reject dep symlinks/junctions pointing to OS system directories (even via ``\\\\?\\`` or non-C: drives)."""
    norm = _strip_verbatim_prefix_local(str(resolved)).replace("\\", "/").rstrip("/") + "/"
    low = norm.lower()
    pu_danger = getattr(_t._path_utils, "_is_dangerous_symlink_target", None) if _t._path_utils is not None else None
    if callable(pu_danger):
        with contextlib.suppress(Exception):
            if pu_danger(resolved):
                return True
            stripped_path = Path(_strip_verbatim_prefix_local(str(resolved)))
            if pu_danger(stripped_path):
                return True
    if _WIN_SYS_PREFIX_RE.match(low):
        return True
    if any(low.startswith(pref) for pref in _FALLBACK_POSIX_SYS_PREFIXES):
        return True
    return False


def _has_reparse_or_symlink_ancestor(p: Path, *, allow_readonly_deps: bool = False) -> bool:
    """Return True if *p* or any component of *p* is a symlink or NTFS reparse point."""
    raw_stripped = _strip_verbatim_prefix_local(str(p))
    p_norm = Path(raw_stripped) if raw_stripped else p
    if _t._path_utils is not None and callable(getattr(_t._path_utils, "has_reparse_or_symlink_ancestor", None)):
        with contextlib.suppress(Exception):
            if _t._BUS_CAPS.has(_t._path_utils.has_reparse_or_symlink_ancestor, "allow_readonly_deps"):
                if bool(_t._path_utils.has_reparse_or_symlink_ancestor(p_norm, allow_readonly_deps=allow_readonly_deps)):
                    return True
                # Only check symlinked readonly-dep ancestors for dangerous targets (never reject
                # regular non-symlinked files under HERMES_HOME scratch/blob roots).
                if allow_readonly_deps:
                    cur_d = Path(p_norm.anchor) if p_norm.anchor else Path("/")
                    parts_d = p_norm.parts[1:] if p_norm.anchor else p_norm.parts
                    for idx_d, part_d in enumerate(parts_d):
                        cur_d = cur_d / part_d
                        if (
                            str(part_d or "").strip().lower() in _READONLY_DEP_DIRS
                            and idx_d < len(parts_d) - 1
                            and _is_symlink_or_reparse_point(cur_d)
                            and _is_dangerous_dep_target(cur_d.resolve(strict=False))
                        ):
                            return True
                return False
            if not allow_readonly_deps:
                return bool(_t._path_utils.has_reparse_or_symlink_ancestor(p_norm))
    try:
        cur = Path(p_norm.anchor) if p_norm.anchor else Path("/")
        parts = p_norm.parts[1:] if p_norm.anchor else p_norm.parts
        for idx, part in enumerate(parts):
            cur = cur / part
            if os.name != "nt" and idx < 1 and cur.is_symlink():
                continue
            if allow_readonly_deps and str(part or "").strip().lower() in _READONLY_DEP_DIRS and idx < len(parts) - 1:
                if _is_symlink_or_reparse_point(cur):
                    resolved_dep = cur.resolve(strict=False)
                    if _is_dangerous_dep_target(resolved_dep):
                        return True
                continue
            if _is_symlink_or_reparse_point(cur):
                return True
        return False
    except Exception:
        return True

def _is_safe_workspace_dir(p: Path) -> bool:
    """Reject system, symlink/junction, bare-container, home, tempdir root, and Hermes internal runtime dirs."""
    try:
        raw = str(p or "").strip()
        if not raw or raw in ("/", "\\") or len(p.parts) < 2:
            return False
        if any(ch in raw for ch in ("\x00", "\r", "\n", "*", "?", "[", "]")):
            return False
        lex_p = Path(os.path.abspath(os.path.expanduser(raw)))
        if len(lex_p.parts) < 2:
            return False
        if _is_symlink_or_reparse_point(lex_p) or _has_reparse_or_symlink_ancestor(lex_p):
            return False
        res = Path(os.path.realpath(lex_p))
        if len(res.parts) < 2:
            return False
        if _is_symlink_or_reparse_point(res) or _has_reparse_or_symlink_ancestor(res):
            return False

        for cand in (lex_p, res):
            norm = str(cand).replace("\\", "/").lower().rstrip("/") + "/"
            if any(norm.startswith(sp) for sp in _SYSTEM_WS_DIRS):
                return False
            if _WIN_SYS_PREFIX_RE.match(norm):
                return False
            if len(cand.parts) == 2 and cand.parts[1].lower() in ("users", "home", "tmp", "var", "opt", "mnt"):
                return False

        lex_norm = os.path.normcase(str(lex_p))
        res_norm = os.path.normcase(str(res))
        home_lex = Path(os.path.abspath(os.path.expanduser("~")))
        home_res = Path(os.path.realpath(home_lex))
        temp_lex = Path(os.path.abspath(tempfile.gettempdir()))
        temp_res = Path(os.path.realpath(temp_lex))
        hh_lex = Path(os.path.abspath(_hermes_home_path()))
        hh_res = Path(os.path.realpath(hh_lex))

        for forbidden_root in (home_lex, home_res, temp_lex, temp_res, hh_lex, hh_res):
            f_norm = os.path.normcase(str(forbidden_root))
            if lex_norm == f_norm or res_norm == f_norm:
                return False

        # Never allow any ancestor container that encloses HERMES_HOME or Path.home()
        if _is_path_under_root(hh_res, res) or _is_path_under_root(hh_lex, lex_p):
            return False
        if _is_path_under_root(home_res, res) or _is_path_under_root(home_lex, lex_p):
            return False

        for internal_sub in ("plugin-data", "cache", "sessions", "memories", "blobs", "scratch"):
            sub_lex = Path(os.path.abspath(str(hh_lex / internal_sub)))
            sub_res = Path(os.path.realpath(str(hh_res / internal_sub)))
            for sub_p in (sub_lex, sub_res):
                s_norm = os.path.normcase(str(sub_p))
                if (
                    lex_norm == s_norm
                    or res_norm == s_norm
                    or _is_path_under_root(lex_p, sub_p)
                    or _is_path_under_root(res, sub_p)
                ):
                    return False
        return True
    except Exception:
        return False

def _prefer_repo_root(dir_path: Path) -> Path:
    """Climb at most 3 safe parents when a project marker identifies an enclosing repo root."""
    try:
        stop_norms = {
            os.path.normcase(str(x))
            for x in (Path.home(), _hermes_home_path(), Path(tempfile.gettempdir()))
        }
    except Exception:
        stop_norms = set()
    cur = dir_path
    for _ in range(4):
        if len(cur.parts) < 2 or not _is_safe_workspace_dir(cur):
            break
        if os.path.normcase(str(cur)) in stop_norms:
            break
        try:
            if any((cur / marker).exists() for marker in _PROJECT_MARKERS):
                return cur
        except Exception:
            break
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return dir_path

_KNOWN_FILE_EXTS: frozenset[str] = frozenset(
    {
        ".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".json", ".yaml", ".yml",
        ".toml", ".md", ".txt", ".rst", ".csv", ".tsv", ".html", ".htm", ".css", ".scss", ".svg",
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".sql", ".db", ".sqlite", ".sh", ".ps1", ".bat",
        ".cmd", ".go", ".rs", ".c", ".h", ".cpp", ".hpp", ".java", ".kt", ".rb", ".php", ".xml",
        ".ini", ".cfg", ".conf", ".env", ".lock", ".log", ".zip", ".tar", ".gz",
    }
)


def _resolve_ws_dir_token(
    raw: str,
    *,
    allow_file_parent: bool = True,
    prefer_repo_for_file: bool = True,
    allow_existing_dir_only: bool = False,
) -> str:
    """Validate an explicit filesystem path candidate, returning a workspace dir or ''."""
    s = str(raw or "").strip().strip("\"'`").rstrip(".,;:)]}")
    if not s:
        return ""
    s = _strip_verbatim_prefix_local(s)
    s = _normalize_msys_path(s)
    if not s or "://" in s or any(ch in s for ch in ("\x00", "\r", "\n", "*", "?", "[", "]")):
        return ""
    if s.startswith("//") or s.startswith("\\\\") or not re.match(r"^(?:[A-Za-z]:[/\\]|/|~(?:[/\\]|$))", s):
        return ""
    had_trailing_sep = s.endswith(("/", "\\"))
    try:
        abs_p = Path(os.path.abspath(os.path.expanduser(s)))
    except Exception:
        return ""
    if len(abs_p.parts) < 2 or _is_symlink_or_reparse_point(abs_p) or _has_reparse_or_symlink_ancestor(abs_p):
        return ""
    try:
        if abs_p.is_dir():
            if not _is_safe_workspace_dir(abs_p):
                return ""
            out_p = _prefer_repo_root(abs_p) if (prefer_repo_for_file and allow_file_parent) else abs_p
            return str(out_p)
    except Exception:
        return ""
    if allow_existing_dir_only:
        return ""
    looks_like_file = False
    try:
        if abs_p.is_file():
            looks_like_file = True
        elif not had_trailing_sep and not abs_p.exists() and abs_p.suffix:
            sfx = abs_p.suffix.lower()
            looks_like_file = (
                sfx in _KNOWN_FILE_EXTS
                and not any(ch in sfx for ch in ("/", "\\", " "))
            )
    except Exception:
        return ""
    if looks_like_file:
        if not allow_file_parent:
            return ""
        parent = abs_p.parent
        try:
            if parent.is_dir() and _is_safe_workspace_dir(parent):
                return str(_prefer_repo_root(parent) if prefer_repo_for_file else parent)
            if not parent.exists() and not _is_symlink_or_reparse_point(parent) and _is_safe_workspace_dir(parent):
                gp = parent.parent
                if gp != parent and gp.is_dir() and len(gp.parts) >= 3 and _is_safe_workspace_dir(gp):
                    return str(_prefer_repo_root(gp) if prefer_repo_for_file else gp)
        except Exception:
            return ""
        return ""
    parent = abs_p.parent
    try:
        if (
            parent.is_dir()
            and len(parent.parts) >= 2
            and _is_safe_workspace_dir(parent)
            and _is_safe_workspace_dir(abs_p)
        ):
            return str(abs_p)
    except Exception:
        return ""
    return ""

def _iter_text_path_candidates(blob: str) -> list[str]:
    """Yield explicit filesystem path strings mentioned in goal/brief prose cleanly."""
    if not blob:
        return []
    out: list[str] = []
    seen: set[str] = set()

    def _push(tok: str) -> None:
        cleaned = str(tok or "").strip().strip("\"'`").rstrip(".,;:)]}")
        if cleaned and "://" not in cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)

    for m in _WS_TEXT_LABELED_RE.finditer(blob):
        _push(next((g for g in m.groups() if g), ""))
    for m in _WS_TEXT_QUOTED_RE.finditer(blob):
        _push(m.group(1))
    for m in _WS_TEXT_WIN_RE.finditer(blob):
        _push(m.group(1))
    for m in _WS_TEXT_POSIX_RE.finditer(blob):
        start = m.start(1)
        if start >= 2 and blob[start - 2 : start] == "//":
            continue
        _push(m.group(1))
    return out

def _extract_explicit_workspace_root(
    args: dict[str, Any] | None = None,
    *,
    texts: tuple[Any, ...] = (),
    paths: list[str] | tuple[str, ...] = (),
) -> str:
    """Extract an existing project/workspace directory (or dir with existing parent) from args, text, or paths."""
    if isinstance(args, dict):
        for wk in _WS_ROOT_KEYS:
            val = args.get(wk)
            if isinstance(val, str) and val.strip():
                hit = _resolve_ws_dir_token(val, allow_file_parent=False, prefer_repo_for_file=False)
                if hit:
                    return hit
    text_blobs = [str(t or "") for t in texts if t]
    # Prefer the most specific safe candidate (e.g., an explicit greenfield subfolder inside
    # an existing parent workspace) rather than collapsing to the parent directory.
    best_existing = ""
    for blob in text_blobs:
        for cand_tok in _iter_text_path_candidates(blob):
            hit = _resolve_ws_dir_token(
                cand_tok,
                allow_file_parent=False,
                prefer_repo_for_file=False,
                allow_existing_dir_only=True,
            )
            if hit:
                best_existing = hit
                break
        if best_existing:
            break
    best_greenfield = ""
    for blob in text_blobs:
        for cand_tok in _iter_text_path_candidates(blob):
            hit = _resolve_ws_dir_token(
                cand_tok,
                allow_file_parent=False,
                prefer_repo_for_file=False,
                allow_existing_dir_only=False,
            )
            if hit and not Path(hit).exists():
                if not best_existing:
                    best_greenfield = hit
                    break
                try:
                    ex_p = Path(os.path.normcase(os.path.abspath(best_existing)))
                    gf_p = Path(os.path.normcase(os.path.abspath(hit)))
                    if ex_p in gf_p.parents:
                        best_greenfield = hit
                        break
                except Exception:
                    pass
        if best_greenfield:
            break
    if best_greenfield:
        return best_greenfield
    if best_existing:
        return best_existing
    for blob in text_blobs:
        for cand_tok in _iter_text_path_candidates(blob):
            hit = _resolve_ws_dir_token(
                cand_tok,
                allow_file_parent=True,
                prefer_repo_for_file=True,
                allow_existing_dir_only=False,
            )
            if hit:
                return hit
    clean_paths = [str(p or "").strip() for p in (paths or ()) if str(p or "").strip()]
    for existing_only in (True, False):
        for raw_p in clean_paths:
            base_p = re.sub(r"[\\/]+\*+.*$", "", raw_p).strip()
            if not base_p or "*" in base_p or "?" in base_p:
                continue
            hit = _resolve_ws_dir_token(
                base_p,
                allow_file_parent=not existing_only,
                prefer_repo_for_file=True,
                allow_existing_dir_only=existing_only,
            )
            if hit:
                return hit
    return ""

def _facts_workspace_roots(
    conn: Any,
    scope_id: str,
    scope: dict[str, Any] | None = None,
) -> list[str]:
    """Read safe existing workspace directory paths saved in hive_memory facts for this scope."""
    if conn is None or not scope_id:
        return []
    out: list[str] = []
    seen_s: set[str] = set()
    target_scopes: list[str] = [scope_id]
    if isinstance(scope, dict):
        for sid_key in ("parent_scope_id", "root_swarm_id"):
            sid = str(scope.get(sid_key) or "").strip()
            if sid and sid not in target_scopes:
                target_scopes.append(sid)

    def _add_fact_dir(raw_val: str) -> None:
        tok = str(raw_val or "").strip()
        if not tok or tok in ("/", "\\"):
            return
        hit = _resolve_ws_dir_token(
            tok,
            allow_file_parent=False,
            prefer_repo_for_file=False,
            allow_existing_dir_only=True,
        )
        if hit:
            nk = os.path.normcase(hit)
            if nk not in seen_s:
                seen_s.add(nk)
                out.append(hit)

    with contextlib.suppress(Exception):
        for sid in target_scopes:
            rows = conn.execute(
                "SELECT key, value_json FROM facts "
                "WHERE scope_id = ? AND status IN ('active', 'verified') "
                "AND lower(key) IN ('workspace', 'project_root', 'repo_root', 'workspace_root', 'cwd', 'workdir', 'work_dir') "
                "ORDER BY id DESC LIMIT 12",
                (sid,),
            ).fetchall()
            for r in rows:
                raw_vj = r["value_json"]
                val = _t._driver._json_loads(raw_vj, None)
                if val is None and isinstance(raw_vj, str):
                    val = raw_vj.strip().strip('"')
                if isinstance(val, str):
                    _add_fact_dir(val)
                elif isinstance(val, dict):
                    for k in ("path", "root", *_WS_ROOT_KEYS):
                        sub = val.get(k)
                        if isinstance(sub, str) and sub.strip():
                            _add_fact_dir(sub)
            if out:
                break
    return out

def _add_confined_root(
    roots: list[tuple[Path, Path]],
    seen: set[str],
    raw_dir: str,
    *,
    require_workspace_safe: bool = True,
) -> bool:
    """Append (lexical_abs_path, resolved_path) pair for a valid root directory candidate."""
    s = str(raw_dir or "").strip()
    if not s or s in ("/", "\\"):
        return False
    try:
        lex = Path(os.path.abspath(os.path.expanduser(s)))
        if _is_symlink_or_reparse_point(lex) or _has_reparse_or_symlink_ancestor(lex):
            return False
        res = Path(os.path.realpath(lex))
        if _is_symlink_or_reparse_point(res) or _has_reparse_or_symlink_ancestor(res):
            return False
        if require_workspace_safe and not _is_safe_workspace_dir(res):
            return False
    except Exception:
        return False
    key = os.path.normcase(str(res))
    if key not in seen:
        seen.add(key)
        roots.append((lex, res))
    return True

def _is_path_under_root(target: Path, root: Path) -> bool:
    """Case-safe Windows/POSIX containment check for normalized Paths."""
    if _t._path_utils is not None and callable(getattr(_t._path_utils, "is_within_root", None)):
        with contextlib.suppress(Exception):
            return bool(_t._path_utils.is_within_root(target, root))
    try:
        t_norm = os.path.normcase(str(target))
        r_norm = os.path.normcase(str(root))
        return os.path.commonpath([t_norm, r_norm]) == r_norm
    except ValueError:
        return False

def _has_symlink_component(abs_cand: Path, lex_root: Path, *, allow_readonly_deps: bool = False) -> bool:
    """Return True if abs_cand or any path component beneath lex_root is a symlink or NTFS reparse point."""
    try:
        rel = Path(os.path.normcase(str(abs_cand))).relative_to(Path(os.path.normcase(str(lex_root))))
    except ValueError:
        return True
    cur = lex_root
    if _is_symlink_or_reparse_point(cur):
        return True
    for idx, part in enumerate(rel.parts):
        cur = cur / part
        if allow_readonly_deps and str(part or "").strip().lower() in _READONLY_DEP_DIRS and idx < len(rel.parts) - 1:
            if _is_symlink_or_reparse_point(cur) and _is_dangerous_dep_target(cur.resolve(strict=False)):
                return True
            continue
        if _is_symlink_or_reparse_point(cur):
            return True
    return False

def _normalize_msys_path(raw_path: str) -> str:
    """Normalize MSYS/Git-Bash '/c/...' drive paths on Windows before Path confinement checks."""
    if _t._path_utils is not None and callable(getattr(_t._path_utils, "norm_abs_path", None)):
        s_raw = str(raw_path or "").strip()
        if os.name == "nt" and s_raw.startswith("/") and not s_raw.startswith("//") and re.match(r"^/[a-zA-Z](?:/.*)?$", s_raw):
            with contextlib.suppress(Exception):
                return str(_t._path_utils.norm_abs_path(s_raw))
    s = str(raw_path or "").strip()
    if os.name == "nt" and s.startswith("/") and not s.startswith("//"):
        m = re.match(r"^/([a-zA-Z])(?:/(.*))?$", s)
        if m:
            drive = m.group(1).lower()
            rest = m.group(2) or ""
            return f"{drive}:/{rest}"
    return s

def _is_disallowed_attachment_file(p: Path) -> bool:
    """Block internal DB/SQLite runtime files and sensitive secret files from ever being attached or read."""
    low_name = p.name.lower()
    low_suf = p.suffix.lower()
    if low_suf in (".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm", ".pem", ".key", ".p12", ".pfx"):
        return True
    if low_name in (".env", ".netrc", ".npmrc", ".pypirc", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"):
        return True
    if low_name.startswith(".env.") and not low_name.endswith((".example", ".sample", ".template")):
        return True
    if low_name.endswith(("-wal", "-shm", "-journal")) and (".db" in low_name or ".sqlite" in low_name):
        return True
    return False
