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


def swarm_bus_root(home: Path | None = None) -> Path:
    """Return ``<hermes_home>/plugin-data/swarm-bus``."""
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


def norm_case_key(p: str | os.PathLike[str], *, resolve_symlinks: bool = False) -> str:
    """Return a canonical case-normalized forward-slash string key for path comparisons."""
    ap = norm_abs_path(p, resolve_symlinks=resolve_symlinks)
    norm = os.path.normcase(str(ap)).replace("\\", "/")
    if len(norm) > 1 and not (len(norm) == 3 and norm[1:3] == ":/"):
        norm = norm.rstrip("/")
    return norm


def is_within_root(path: str | os.PathLike[str], root: str | os.PathLike[str], *, resolve_symlinks: bool = False) -> bool:
    """Case-safe cross-OS containment check returning True when ``path`` is ``root`` or inside ``root``."""
    raw_p = str(path or "")
    raw_r = str(root or "")
    if not raw_p.strip() or not raw_r.strip() or "\x00" in raw_p or "\x00" in raw_r:
        return False
    try:
        t_norm = os.path.normcase(str(norm_abs_path(path, resolve_symlinks=resolve_symlinks)))
        r_norm = os.path.normcase(str(norm_abs_path(root, resolve_symlinks=resolve_symlinks)))
        return os.path.commonpath([t_norm, r_norm]) == r_norm
    except (ValueError, TypeError, OSError):
        return False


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


def _is_dangerous_symlink_target(resolved: Path) -> bool:
    """Reject exempted dep junctions that point to system directories or HERMES_HOME internals."""
    try:
        norm = str(resolved).replace("\\", "/").lower().rstrip("/") + "/"
        if any(norm.startswith(sp) for sp in _POSIX_SYSTEM_PREFIXES):
            return True
        if any(norm.startswith(wp) for wp in _WIN_SYSTEM_PREFIXES):
            return True
        hh = hermes_home()
        if is_within_root(resolved, hh, resolve_symlinks=True):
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
