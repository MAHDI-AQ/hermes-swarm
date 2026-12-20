"""Shared fail-safe helpers for Wave 28.15 anti-entropy hygiene modules."""

from __future__ import annotations

import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PLUGIN_ID = "hermes-swarm"
_SAFE_SEG_RE = re.compile(r"[^A-Za-z0-9._-]+")


def hermes_home_dir() -> Path:
    """Resolve ``$HERMES_HOME`` (or the platform default) without creating anything."""
    env = str(os.environ.get("HERMES_HOME") or "").strip()
    if env:
        return Path(env).expanduser()
    try:
        pu = __import__("path_utils")
        fn = getattr(pu, "hermes_home", None)
        if callable(fn):
            return Path(fn())
    except Exception:
        pass
    return Path.home() / ".hermes"


def plugin_data_root(*, create: bool = False) -> Path:
    """``plugin_data_dir("hermes-swarm")`` honoring an explicit data-dir override."""
    override = str(os.environ.get("HERMES_SWARM_DATA_DIR") or "").strip()
    if override:
        path = Path(override).expanduser()
    else:
        path = hermes_home_dir() / "plugin-data" / PLUGIN_ID
    if create:
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    return path


def safe_segment(value: Any, *, default: str = "unknown", limit: int = 96) -> str:
    """Turn an arbitrary id into one safe path segment (never ``..``)."""
    raw = str(value or "").strip()
    if not raw:
        return default
    seg = _SAFE_SEG_RE.sub("_", raw).strip("._-")
    if not seg or seg in {".", ".."}:
        return default
    return seg[:limit]


def parse_timestamp(value: Any) -> datetime | None:
    """Parse ISO-8601, date-only, or epoch seconds/milliseconds into aware UTC."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if isinstance(value, (int, float)):
        num = float(value)
        if abs(num) > 1e12:
            num /= 1000.0
        try:
            return datetime.fromtimestamp(num, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            num = float(text)
        except ValueError:
            return None
        return parse_timestamp(num)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def utc_now(now: Any = None) -> datetime:
    """Return *now* (or current UTC time) as an aware UTC datetime."""
    if now is None:
        return datetime.now(timezone.utc)
    parsed = parse_timestamp(now)
    return parsed or datetime.now(timezone.utc)


def utc_stamp(now: Any = None, *, compact: bool = True) -> str:
    """Timestamp suitable for backup directory names (sortable, UTC)."""
    dt = utc_now(now)
    if compact:
        return dt.strftime("%Y%m%dT%H%M%SZ")
    return dt.isoformat().replace("+00:00", "Z")


def utc_iso(now: Any = None) -> str:
    return utc_now(now).isoformat().replace("+00:00", "Z")


def read_text(path: str | os.PathLike[str], default: str = "") -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return default


def atomic_write_text(path: str | os.PathLike[str], text: Any) -> bool:
    """Write UTF-8 text atomically; never raises."""
    target = Path(path)
    tmp_path: str | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            dir=str(target.parent), prefix=".hygiene-", suffix=".tmp"
        )
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(str(text))
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_path, target)
        return True
    except Exception:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        return False


def is_within(path: str | os.PathLike[str], root: str | os.PathLike[str]) -> bool:
    try:
        p = Path(path).resolve()
        r = Path(root).resolve()
        p.relative_to(r)
        return True
    except (OSError, ValueError):
        return False


__all__ = [
    "PLUGIN_ID",
    "atomic_write_text",
    "hermes_home_dir",
    "is_within",
    "parse_timestamp",
    "plugin_data_root",
    "read_text",
    "safe_segment",
    "utc_iso",
    "utc_now",
    "utc_stamp",
]
