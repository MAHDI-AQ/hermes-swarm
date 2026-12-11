"""Cross-process ``live_state.json`` sidecar: atomic throttled write, read, fencing."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

_SIDECAR_FILENAME = "live_state.json"
_SIDECAR_MIN_INTERVAL_S = 0.50
_SIDECAR_MAX_AGE_S = 15.0
_SIDECAR_PREVIEW_CHARS = 512

_SIDECAR_LOCK = threading.RLock()
_SIDECAR_LAST_WRITE: dict[str, float] = {}
_SIDECAR_DEFAULT_DIR: str = ""
_SIDECAR_BOUND_DIRS: dict[str, str] = {}


def _canonical_dir_key(bus_dir: str | os.PathLike[str] | None) -> str:
    if not bus_dir:
        return ""
    try:
        return str(Path(bus_dir).resolve())
    except Exception:
        return str(bus_dir)


def write_live_state_sidecar(
    bus_dir: str | os.PathLike[str],
    payload: dict[str, Any] | None,
    *,
    min_interval_s: float = _SIDECAR_MIN_INTERVAL_S,
    force: bool = False,
) -> bool:
    """Atomically write ``live_state.json`` (throttled >= 500ms) or remove it when idle."""
    if not bus_dir:
        return False
    d = Path(bus_dir)
    dkey = _canonical_dir_key(d)
    target = d / _SIDECAR_FILENAME
    tmp = d / f"{_SIDECAR_FILENAME}.tmp"

    is_idle = payload is None or (
        not payload.get("active_turns")
        and not payload.get("streams")
        and not payload.get("activity")
    )
    with _SIDECAR_LOCK:
        if is_idle:
            _SIDECAR_LAST_WRITE.pop(dkey, None)
            removed = False
            for p in (target, tmp):
                try:
                    if p.exists():
                        p.unlink()
                        if p == target:
                            removed = True
                except OSError:
                    pass
            return removed

        now_m = time.monotonic()
        if not force and min_interval_s > 0.0:
            last_m = _SIDECAR_LAST_WRITE.get(dkey, 0.0)
            if last_m > 0.0 and (now_m - last_m) < float(min_interval_s):
                return False

        out = dict(payload)
        out.setdefault("pid", os.getpid())
        out.setdefault("updated_ts", time.time())
        try:
            d.mkdir(parents=True, exist_ok=True)
            raw = json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str)
            tmp.write_text(raw, encoding="utf-8")
            os.replace(tmp, target)
            _SIDECAR_LAST_WRITE[dkey] = now_m
            return True
        except OSError:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            return False


def read_live_state_sidecar(
    bus_dir: str | os.PathLike[str],
    *,
    max_age_s: float = _SIDECAR_MAX_AGE_S,
) -> dict[str, Any] | None:
    """Read cross-process ``live_state.json`` if present and fresh (within ``max_age_s``)."""
    if not bus_dir:
        return None
    target = Path(bus_dir) / _SIDECAR_FILENAME
    try:
        st = target.stat()
        raw = target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    now = time.time()
    updated_ts = float(data.get("updated_ts") or st.st_mtime or 0.0)
    if max_age_s > 0.0 and updated_ts > 0.0 and (now - updated_ts) > float(max_age_s):
        return None
    return data
