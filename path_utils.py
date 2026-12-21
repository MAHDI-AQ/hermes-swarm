"""Shared cross-OS path, JSON, numeric-clamp, and sibling-loader utilities for hermes-swarm."""

from __future__ import annotations

import importlib
import importlib.util
import json
import math
import os
import re
import stat
import sys
import tempfile
import threading
import unicodedata
from pathlib import Path
from typing import Any

_MSYS_DRIVE_PATH_RE = re.compile(r"^/([A-Za-z])(?:/(.*))?$")
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:(?:[/\\]|$)")
_WIN_SYSTEM_PREFIXES = (
    "c:/windows/",
    "c:/program files/",
    "c:/program files (x86)/",
)
_POSIX_SYSTEM_PREFIXES = (
    "/etc/",
    "/usr/",
    "/bin/",
    "/sbin/",
    "/proc/",
    "/sys/",
    "/dev/",
    "/boot/",
    "/system/",
)
_READONLY_DEP_DIRS = frozenset({".venv", "node_modules"})

# OS-02: case sensitivity belongs to the volume, not the interpreter. Verdicts are cached per
# directory (two os.stat calls once per volume) and can be forced by tests/CI fixtures.
_CASE_PROBE_CACHE: dict[str, bool] = {}
_CASE_PROBE_CACHE_MAX = 512
_CASE_PROBE_LOCK = threading.Lock()
_CASE_PROBE_OVERRIDE: bool | None = None
# Platform the probe runs for; equal to ``os.name`` in production. Tests patch it to exercise
# the POSIX probe on a Windows dev box without making ``pathlib`` build PosixPath objects.
_CASE_PROBE_PLATFORM = os.name


def hermes_home() -> Path:
    """Resolve HERMES_HOME cleanly across Windows, macOS, and Linux without hardcoded user paths."""
    env = str(os.environ.get("HERMES_HOME") or "").strip()
    if env:
        return Path(env).expanduser()
    if os.name == "nt":
        local_app = str(os.environ.get("LOCALAPPDATA") or "").strip()
        if local_app:
            cand = Path(local_app) / "hermes"
            if cand.exists():
                return cand
            dot_cand = Path.home() / ".hermes"
            if dot_cand.exists():
                return dot_cand
            return cand
    return Path.home() / ".hermes"


def hermes_swarm_state_root(home: Path | None = None) -> Path:
    """Canonical runtime state root: ``<hermes_home>/plugin-data/hermes-swarm/state`` (EL-13)."""
    base = Path(home).expanduser() if home is not None else hermes_home()
    return base / "plugin-data" / "hermes-swarm" / "state"


def hermes_swarm_tmp_root(home: Path | None = None) -> Path:
    """Canonical temp/scratch root under ``hermes_swarm_state_root()/tmp``."""
    return hermes_swarm_state_root(home) / "tmp"


def swarm_bus_root(home: Path | None = None) -> Path:
    """Return legacy bus root ``<hermes_home>/plugin-data/swarm-bus`` (read-fallback preserved)."""
    base = Path(home).expanduser() if home is not None else hermes_home()
    return base / "plugin-data" / "swarm-bus"


def from_msys_drive_path(s: str, *, nt_only: bool = True) -> str:
    """Convert MSYS/Git-Bash ``/c/...`` paths to ``C:/...`` on Windows."""
    raw = str(s or "")
    if nt_only and os.name != "nt":
        return raw
    if not raw.startswith("/") or raw.startswith("//"):
        return raw
    m = _MSYS_DRIVE_PATH_RE.match(raw)
    if not m:
        return raw
    return f"{m.group(1).upper()}:/{m.group(2) or ''}"


def strip_win32_verbatim_prefix(s: str) -> str:
    """Strip Windows verbatim/device prefixes (``\\\\?\\``, ``\\\\.\\``, ``\\\\?\\UNC\\``)."""
    raw = str(s or "").lstrip()
    if len(raw) >= 8 and raw[:8].lower() in ("\\\\?\\unc\\", "//?/unc/"):
        return "\\\\" + raw[8:]
    if len(raw) >= 4 and raw[:4] in ("\\\\?\\", "\\\\.\\", "//?/", "//./"):
        return raw[4:]
    return raw


def has_ntfs_ads_or_trailing_junk(raw: str, *, nt_only: bool = True) -> bool:
    """Detect NTFS Alternate Data Streams (``:stream`` outside ``X:``) and trailing dot/space tricks."""
    raw_s = str(raw or "")
    if not raw_s:
        return False
    if (not nt_only or os.name == "nt") and raw_s != raw_s.rstrip(" \t"):
        return True
    s = strip_win32_verbatim_prefix(raw_s)
    if not s:
        return False
    # Ignore drive prefix X:, flag any ':' elsewhere as NTFS ADS :stream
    rest = s[2:] if (len(s) >= 2 and s[0].isalpha() and s[1] == ":") else s
    if ":" in rest:
        return True
    if not nt_only or os.name == "nt":
        norm_s = s.replace("\\", "/")
        parts = norm_s.split("/")
        for idx, seg in enumerate(parts):
            if not seg or seg in (".", ".."):
                continue
            if idx == 0 and len(seg) == 2 and seg[0].isalpha() and seg[1] == ":":
                continue
            if seg.endswith((".", " ")):
                return True
    return False


def norm_abs_path(p: str | os.PathLike[str], *, resolve_symlinks: bool = False) -> Path:
    """Normalize a string or Path to an absolute Path across MSYS, Win32, and POSIX."""
    raw = str(p or "").strip()
    if not raw:
        return Path(os.path.abspath("."))
    cleaned = from_msys_drive_path(strip_win32_verbatim_prefix(raw))
    expanded = os.path.expanduser(cleaned)
    if resolve_symlinks:
        try:
            return Path(os.path.realpath(expanded))
        except Exception:
            return Path(os.path.abspath(expanded))
    return Path(os.path.abspath(expanded))


def _toggle_ascii_case(name: str) -> str:
    """Return *name* with its ASCII letter case swapped, or ``""`` when nothing can be toggled."""
    if not name:
        return ""
    swapped = "".join(ch.swapcase() if ("a" <= ch <= "z" or "A" <= ch <= "Z") else ch for ch in name)
    return swapped if swapped != name else ""


def _same_inode(a: os.stat_result, b: os.stat_result) -> bool:
    """True when two ``os.stat`` results name the same inode (0/0 inode means "unknown")."""
    try:
        ino_a, ino_b = int(getattr(a, "st_ino", 0) or 0), int(getattr(b, "st_ino", 0) or 0)
    except (TypeError, ValueError):
        return False
    if not ino_a or not ino_b:
        return False
    return int(getattr(a, "st_dev", 0) or 0) == int(getattr(b, "st_dev", 0) or 0) and ino_a == ino_b


def _stat_for_probe(p: str | os.PathLike[str]) -> os.stat_result:
    """Indirection over ``os.stat`` so a test can simulate a volume without touching ``os``."""
    return os.stat(p)


def _probe_case_insensitive(directory: str | os.PathLike[str]) -> bool | None:
    """Decide case sensitivity by stat-ing a case-toggled spelling of an existing ancestor.

    No file is created and nothing is written: the probe compares ``st_dev``/``st_ino`` of
    the real path with the same path whose deepest ASCII-lettered component has its case
    swapped.  Same inode means the volume folds case (APFS/HFS+ default, NTFS, ExFAT);
    ``FileNotFoundError`` for the toggled spelling means it does not (ext4, case-sensitive
    APFS).  ``None`` means the probe could not decide on this host.
    """
    try:
        base = norm_abs_path(directory)
    except Exception:
        return None
    cur = base
    real_stat: os.stat_result | None = None
    while True:
        try:
            real_stat = _stat_for_probe(cur)
            break
        except FileNotFoundError:
            parent = cur.parent
            if parent == cur:
                return None
            cur = parent
        except OSError:
            return None
    if real_stat is None:
        return None
    parts = cur.parts
    for idx in range(len(parts) - 1, 0, -1):
        toggled = _toggle_ascii_case(parts[idx])
        if not toggled:
            continue
        try:
            alt_stat = _stat_for_probe(Path(*parts[:idx] + (toggled,) + parts[idx + 1 :]))
        except FileNotFoundError:
            return False
        except OSError:
            return None
        return _same_inode(real_stat, alt_stat)
    return None


def _probe_cache_key(raw: str) -> str:
    """Return the stable cache key for a probed root without resolving symlinks."""
    cleaned = from_msys_drive_path(strip_win32_verbatim_prefix(str(raw or "").strip()))
    expanded = os.path.expanduser(cleaned) if cleaned else cleaned
    return os.path.normpath(os.path.abspath(expanded)) if expanded else ""


def is_case_insensitive_dir(root: str | os.PathLike[str] | None = None) -> bool:
    """Return True when *root*'s filesystem treats differently-cased spellings as one file.

    Cached per directory: the probe costs a couple of ``os.stat`` calls the first time a
    directory is seen and nothing afterwards.  Windows short-circuits to True to mirror
    ``os.path.normcase``.  An undecidable probe answers False (case-sensitive), which is the
    historical behaviour.
    """
    override = _CASE_PROBE_OVERRIDE
    if override is not None:
        return bool(override)
    if _CASE_PROBE_PLATFORM == "nt":
        return True
    raw = str(root or "").strip()
    if not raw:
        try:
            raw = os.getcwd()
        except OSError:
            return False
    try:
        key = _probe_cache_key(raw)
    except (OSError, ValueError):
        return False
    if not key:
        return False
    with _CASE_PROBE_LOCK:
        cached = _CASE_PROBE_CACHE.get(key)
    if cached is not None:
        return cached
    verdict = _probe_case_insensitive(key)
    result = bool(verdict)
    with _CASE_PROBE_LOCK:
        if len(_CASE_PROBE_CACHE) >= _CASE_PROBE_CACHE_MAX:
            _CASE_PROBE_CACHE.clear()
        _CASE_PROBE_CACHE[key] = result
    return result


def clear_case_insensitivity_cache() -> None:
    """Drop every cached case-sensitivity verdict (tests and volume remounts)."""
    with _CASE_PROBE_LOCK:
        _CASE_PROBE_CACHE.clear()


def set_case_insensitivity_override(value: bool | None) -> None:
    """Force the case-sensitivity verdict (``None`` restores probing); for tests and CI fixtures."""
    global _CASE_PROBE_OVERRIDE
    _CASE_PROBE_LOCK.acquire()
    try:
        _CASE_PROBE_OVERRIDE = None if value is None else bool(value)
    finally:
        _CASE_PROBE_LOCK.release()


def fold_path_case(text: str) -> str:
    """Return *text* in NFC with Unicode case folding applied (APFS/NFC-safe comparison form)."""
    return unicodedata.normalize("NFC", str(text or "")).casefold()


def path_compare_key(
    raw: str | os.PathLike[str],
    *,
    root: str | os.PathLike[str] | None = None,
    fold: bool | None = None,
) -> str:
    """Return a comparison key for *raw*: always NFC, casefolded when the filesystem folds case.

    ``fold=None`` probes *root* (or *raw*'s own directory) through :func:`is_case_insensitive_dir`;
    pass an explicit ``True``/``False`` when the caller already knows.  Display casing is never
    lost because only the key is folded, never the stored string.
    """
    text = unicodedata.normalize("NFC", str(raw or ""))
    if fold is None:
        fold = True if _CASE_PROBE_PLATFORM == "nt" else is_case_insensitive_dir(root if root is not None else text)
    return text.casefold() if fold else text


def norm_case_key(p: str | os.PathLike[str], *, resolve_symlinks: bool = False) -> str:
    """Return a canonical case-normalized forward-slash string key for path comparisons."""
    ap = norm_abs_path(p, resolve_symlinks=resolve_symlinks)
    norm = os.path.normcase(str(ap)).replace("\\", "/")
    if len(norm) > 1 and not (len(norm) == 3 and norm[1:3] == ":/"):
        norm = norm.rstrip("/")
    return fold_path_case(norm) if is_case_insensitive_dir(ap) else norm


def is_within_root(path: str | os.PathLike[str], root: str | os.PathLike[str], *, resolve_symlinks: bool = False) -> bool:
    """Case-safe cross-OS containment check returning True when ``path`` is ``root`` or inside ``root``."""
    raw_p = str(path or "")
    raw_r = str(root or "")
    if not raw_p.strip() or not raw_r.strip() or "\x00" in raw_p or "\x00" in raw_r:
        return False
    try:
        k_path = norm_case_key(path, resolve_symlinks=resolve_symlinks)
        k_root = norm_case_key(root, resolve_symlinks=resolve_symlinks)
    except (ValueError, TypeError, OSError):
        return False
    if not k_path or not k_root:
        return False
    if k_path == k_root:
        return True
    root_prefix = k_root if k_root.endswith("/") else k_root + "/"
    return k_path.startswith(root_prefix)


def is_symlink_or_reparse(p: str | os.PathLike[str]) -> bool:
    """Return True if *p* is a POSIX symlink or Windows NTFS reparse point (junction/symlink)."""
    path_obj = p if isinstance(p, Path) else Path(p)
    try:
        if path_obj.is_symlink():
            return True
    except Exception:
        return True
    try:
        st = os.lstat(path_obj)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if bool(getattr(st, "st_file_attributes", 0) & reparse_flag):
            return True
    except FileNotFoundError:
        return False
    except Exception:
        return True
    return False


def _strip_win_verbatim_prefix(raw: str) -> str:
    """Strip Windows verbatim path prefixes (``\\\\?\\`` / ``\\\\?\\UNC\\``) before prefix matching."""
    if raw.startswith("\\\\?\\UNC\\") or raw.startswith("//?/UNC/"):
        return "\\\\" + raw[8:]
    if raw.startswith("\\\\?\\") or raw.startswith("//?/"):
        return raw[4:]
    return raw


def _is_dangerous_symlink_target(resolved: Path) -> bool:
    """Reject exempted dep junctions that point to system directories or HERMES_HOME internals."""
    try:
        stripped = _strip_win_verbatim_prefix(str(resolved))
        norm = fold_path_case(stripped.replace("\\", "/").rstrip("/")) + "/"
        if any(norm.startswith(sp) for sp in _POSIX_SYSTEM_PREFIXES):
            return True
        if any(norm.startswith(wp) for wp in _WIN_SYSTEM_PREFIXES):
            return True
        hh = hermes_home()
        if is_within_root(Path(stripped), hh, resolve_symlinks=True):
            return True
    except Exception:
        return True
    return False


def has_reparse_or_symlink_ancestor(
    p: str | os.PathLike[str],
    *,
    allow_readonly_deps: bool = False,
    worktree_root: str | os.PathLike[str] | None = None,
) -> bool:
    """Return True if *p* or an ancestor is a symlink/reparse point.

    When ``allow_readonly_deps=True`` and ``worktree_root`` is provided,
    ``.venv`` and ``node_modules`` junctions/symlinks strictly inside
    ``worktree_root`` are exempted provided their resolved target is an
    existing directory outside system roots and ``hermes_home()``.
    Escaping symlinks and any other reparse points are still rejected.
    """
    try:
        lex_p = norm_abs_path(p, resolve_symlinks=False)
        cur = Path(lex_p.anchor) if lex_p.anchor else Path("/")
        parts = lex_p.parts[1:] if lex_p.anchor else lex_p.parts
        wt_norm = norm_case_key(worktree_root) if worktree_root is not None else ""
        for idx, part in enumerate(parts):
            cur = cur / part
            if os.name != "nt" and idx < 1 and cur.is_symlink():
                continue
            if is_symlink_or_reparse(cur):
                if (
                    allow_readonly_deps
                    and worktree_root is not None
                    and cur.name in _READONLY_DEP_DIRS
                    and norm_case_key(cur) != wt_norm
                    and is_within_root(cur, worktree_root, resolve_symlinks=False)
                ):
                    try:
                        resolved = Path(os.path.realpath(cur))
                        if resolved.is_dir() and not _is_dangerous_symlink_target(resolved):
                            continue
                    except Exception:
                        return True
                return True
        return False
    except Exception:
        return True


def safe_temp_roots() -> tuple[Path, ...]:
    """Return deduplicated OS-appropriate temporary roots (never hardcoded ``/tmp/`` alone)."""
    cands: list[Path] = []
    try:
        cands.append(Path(tempfile.gettempdir()))
    except Exception:
        pass
    for env_key in ("TEMP", "TMP", "TMPDIR"):
        raw = str(os.environ.get(env_key) or "").strip()
        if raw:
            cands.append(Path(raw).expanduser())
    if os.name == "nt":
        la = str(os.environ.get("LOCALAPPDATA") or "").strip()
        if la:
            cands.append(Path(la) / "Temp")
    posix_tmp = Path("/tmp")
    try:
        if posix_tmp.exists():
            cands.append(posix_tmp)
    except Exception:
        pass

    out: list[Path] = []
    seen: set[str] = set()
    for c in cands:
        for res_flag in (False, True):
            try:
                norm_p = norm_abs_path(c, resolve_symlinks=res_flag)
                k = norm_case_key(norm_p)
                if k and k not in seen:
                    seen.add(k)
                    out.append(norm_p)
            except Exception:
                continue
    return tuple(out)


def json_loads_safe(val: Any, default: Any = None) -> Any:
    """Safely parse JSON strings/bytes with optional type preservation matching ``default``."""
    if val is None or val == "":
        return default
    if default is not None:
        if isinstance(val, type(default)):
            return val
    elif isinstance(val, (dict, list)):
        return val

    if isinstance(val, (bytes, bytearray)):
        try:
            val = val.decode("utf-8", errors="replace")
        except Exception:
            return default
    if not isinstance(val, str):
        return default
    try:
        parsed = json.loads(val)
    except Exception:
        return default
    if default is not None and not isinstance(parsed, type(default)):
        return default
    return parsed


def load_sibling_module(pkg_name: str, mod_name: str, file_path: Path | str) -> Any:
    """Load and return a single process-wide instance of a sibling plugin module."""
    target = Path(file_path).resolve()
    clean_pkg = str(pkg_name or "").strip()
    clean_mod = str(mod_name or "").strip()
    full_name = f"{clean_pkg}.{clean_mod}" if clean_pkg else clean_mod
    fallback_key = full_name if clean_pkg else f"hermes_swarm_sibling_{clean_mod}"

    cached = sys.modules.get(full_name) or sys.modules.get(fallback_key)
    if cached is not None:
        return cached

    target_name = target.name
    for mod in list(sys.modules.values()):
        if mod is None:
            continue
        mfile = getattr(mod, "__file__", None)
        if not mfile or os.path.basename(str(mfile)) != target_name:
            continue
        try:
            if Path(mfile).resolve() == target:
                sys.modules.setdefault(fallback_key, mod)
                return mod
        except Exception:
            continue

    if clean_pkg and clean_pkg in sys.modules:
        try:
            mod = importlib.import_module(f".{clean_mod}", package=clean_pkg)
            sys.modules.setdefault(fallback_key, mod)
            return mod
        except Exception:
            pass

    spec = importlib.util.spec_from_file_location(fallback_key, target)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load sibling module {target}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[fallback_key] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(fallback_key, None)
        raise
    return module


def clamp_nonneg_int(
    val: Any,
    default: int,
    *,
    allow_zero_unlimited: bool = True,
    max_val: int | None = None,
) -> int:
    """Parse and clamp a non-negative integer; preserves ``0`` when ``allow_zero_unlimited=True``."""
    if val is None or isinstance(val, bool):
        parsed = int(default)
    else:
        try:
            parsed = int(val)
        except (TypeError, ValueError):
            parsed = int(default)
    if parsed < 0:
        parsed = 0 if allow_zero_unlimited else max(1, int(default))
    if parsed == 0:
        return 0 if allow_zero_unlimited else max(1, int(default))
    if max_val is not None:
        parsed = min(parsed, int(max_val))
    return parsed


def clamp_nonneg_float(
    val: Any,
    default: float,
    *,
    allow_zero_unlimited: bool = True,
    max_val: float | None = None,
) -> float:
    """Parse and clamp a finite non-negative float; preserves ``0.0`` when ``allow_zero_unlimited=True``."""
    if val is None or isinstance(val, bool):
        parsed = float(default)
    else:
        try:
            parsed = float(val)
        except (TypeError, ValueError):
            parsed = float(default)
    if not math.isfinite(parsed):
        parsed = float(default)
    if parsed < 0.0:
        parsed = 0.0 if allow_zero_unlimited else max(0.0, float(default))
    if parsed == 0.0:
        if allow_zero_unlimited:
            return 0.0
        return float(default) if float(default) > 0.0 else 0.0
    if max_val is not None:
        parsed = min(parsed, float(max_val))
    return parsed


# ── Lock 2 cross-OS helpers (subprocess, temp, junctions, PID liveness) ─────

_GIT_REDIRECT_ENV_KEYS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_PREFIX",
    "GIT_SUPER_PREFIX",
)


def resolve_hermes_home() -> Path:
    """Canonical HERMES_HOME resolver (alias for :func:`hermes_home`)."""
    return hermes_home()


def subprocess_nt_kwargs() -> dict[str, Any]:
    """Return ``creationflags=CREATE_NO_WINDOW`` kwargs on Windows, else ``{}``."""
    import subprocess as _sp

    if os.name == "nt":
        cf = getattr(_sp, "CREATE_NO_WINDOW", 0)
        if cf:
            return {"creationflags": cf}
    return {}


def subprocess_text_kwargs() -> dict[str, Any]:
    """Return UTF-8 safe text subprocess kwargs plus Windows ``CREATE_NO_WINDOW``."""
    return {
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        **subprocess_nt_kwargs(),
    }


def scrubbed_git_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return a copy of ``os.environ`` with repo-redirecting ``GIT_*`` variables removed."""
    env = {str(k): str(v) for k, v in os.environ.items()}
    for k in _GIT_REDIRECT_ENV_KEYS:
        env.pop(k, None)
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.setdefault("GIT_OPTIONAL_LOCKS", "0")
    if extra:
        for k, v in extra.items():
            env[str(k)] = str(v)
    return env


def git_cmd_prefix() -> list[str]:
    """Canonical ``git`` prefix with ``core.quotepath=false`` and Windows ``core.longpaths=true``."""
    cmd = ["git", "-c", "core.quotepath=false"]
    if os.name == "nt":
        cmd.extend(["-c", "core.longpaths=true"])
    return cmd


def reconfigure_stdio_utf8() -> None:
    """Reconfigure ``sys.stdout`` and ``sys.stderr`` to UTF-8 with replacement (no ASCII/cp1252 crashes)."""
    for stream in (getattr(sys, "stdout", None), getattr(sys, "stderr", None)):
        rec = getattr(stream, "reconfigure", None)
        if callable(rec):
            try:
                rec(encoding="utf-8", errors="replace")
            except Exception:
                pass


def safe_tempdir(prefix: str = "hermes-swarm-") -> Path:
    """Return a temp root strictly outside ``<REPO_ROOT>`` and ``os.getcwd()``."""
    plugin_root = norm_abs_path(Path(__file__).resolve().parent, resolve_symlinks=True)
    try:
        cwd = norm_abs_path(os.getcwd(), resolve_symlinks=True)
    except OSError:
        cwd = plugin_root

    def _is_forbidden(cand: Path) -> bool:
        try:
            res = norm_abs_path(cand, resolve_symlinks=True)
        except Exception:
            return True
        if is_within_root(res, plugin_root, resolve_symlinks=True):
            return True
        if is_within_root(res, cwd, resolve_symlinks=True):
            return True
        return False

    candidates: list[Path] = list(safe_temp_roots())
    candidates.append(hermes_swarm_tmp_root())
    for cand in candidates:
        try:
            if not _is_forbidden(cand) and cand.is_dir():
                return cand
        except OSError:
            continue
    # Last-resort: create a subdir under HERMES_HOME/plugin-data/hermes-swarm/state/tmp (or prefix fallback).
    fallback = hermes_swarm_tmp_root()
    if not _is_forbidden(fallback):
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", str(prefix or "hermes-swarm-")).strip("-") or "hermes-swarm"
    alt = Path.home() / f".{safe_name}-tmp"
    alt.mkdir(parents=True, exist_ok=True)
    return alt


_NT_JUNCTION_META_CHARS = (
    "%", "^", "&", "!", "(", ")", ";", "$", "`", ",", "'", '"',
    "\u2018", "\u2019", "\u201c", "\u201d",
)


def _ps_single_quote_escape(text: str) -> str:
    """Escape ASCII and curly single quotes for PowerShell single-quoted literals."""
    return (
        str(text or "")
        .replace("'", "''")
        .replace("\u2018", "\u2018\u2018")
        .replace("\u2019", "\u2019\u2019")
    )


def mklink_junction(
    link_path: str | os.PathLike[str],
    target_path: str | os.PathLike[str],
    *,
    timeout: float = 15.0,
) -> bool:
    """Create an NTFS directory junction (Windows) or directory symlink (POSIX) safely."""
    import subprocess as _sp

    dst = strip_win32_verbatim_prefix(str(link_path or "")).strip()
    src = strip_win32_verbatim_prefix(str(target_path or "")).strip()
    if not dst or not src:
        return False
    dst_p = Path(dst)
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    eff_timeout = max(1.0, float(timeout))
    if os.name == "nt":
        # Avoid cmd.exe %VAR% / ^ / & / ! / ; / $ / ` / quote expansion on metacharacter paths.
        if any(ch in dst or ch in src for ch in _NT_JUNCTION_META_CHARS):
            ps_dst = _ps_single_quote_escape(dst)
            ps_src = _ps_single_quote_escape(src)
            try:
                proc = _sp.run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-NonInteractive",
                        "-Command",
                        f"New-Item -ItemType Junction -Path '{ps_dst}' -Target '{ps_src}' | Out-Null",
                    ],
                    capture_output=True,
                    check=False,
                    timeout=eff_timeout,
                    **subprocess_text_kwargs(),
                )
            except (_sp.SubprocessError, OSError):
                return False
            return proc.returncode == 0 and dst_p.exists()
        try:
            proc = _sp.run(
                ["cmd", "/c", "mklink", "/J", dst, src],
                capture_output=True,
                check=False,
                timeout=eff_timeout,
                **subprocess_text_kwargs(),
            )
        except (_sp.SubprocessError, OSError):
            return False
        return proc.returncode == 0 and dst_p.exists()
    os.symlink(src, dst, target_is_directory=True)
    return True


def pid_is_alive(pid: int) -> bool:
    """Cross-OS PID liveness probe; never calls ``os.kill(pid, 0)`` on Windows."""
    try:
        p = int(pid)
    except (TypeError, ValueError):
        return False
    if p <= 0:
        return False
    if p == os.getpid():
        return True
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = ctypes.c_void_p
            handle = k32.OpenProcess(0x1000, False, p)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED => alive
            k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
            k32.GetExitCodeProcess.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            k32.CloseHandle.restype = wintypes.BOOL
            try:
                exit_code = wintypes.DWORD(0)
                if k32.GetExitCodeProcess(ctypes.c_void_p(int(handle)), ctypes.byref(exit_code)):
                    return int(exit_code.value) == 259  # STILL_ACTIVE
                return True
            finally:
                k32.CloseHandle(ctypes.c_void_p(int(handle)))
        except Exception:
            return False
    try:
        os.kill(p, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
