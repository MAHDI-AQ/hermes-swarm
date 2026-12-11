"""Watchdog retention: hourly retention pass and passive WAL checkpoint policy."""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from . import state as _state


def _conn_main_db_file(conn: sqlite3.Connection) -> str:
    try:
        for _seq, name, filename in conn.execute("PRAGMA database_list").fetchall():
            if str(name) == "main":
                return str(filename or "").strip()
    except Exception:
        pass
    return ""


def maybe_passive_wal_checkpoint(
    conn: sqlite3.Connection,
    *,
    now: float | None = None,
    threshold_bytes: int | None = None,
    interval_s: float | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Every 60s per DB, run non-blocking PRAGMA wal_checkpoint(PASSIVE) if companion -wal exceeds 16 MiB."""
    eff_now = float(now) if now is not None else time.time()
    eff_thresh = _state.WAL_PASSIVE_THRESHOLD_BYTES if threshold_bytes is None else max(0, int(threshold_bytes))
    eff_interval = _state.WAL_MAINT_INTERVAL_S if interval_s is None else max(0.0, float(interval_s))
    db_file = _conn_main_db_file(conn)
    if not db_file or db_file in (":memory:", "file::memory:") or db_file.startswith("file:"):
        return {"ok": True, "checkpointed": False, "reason": "in_memory"}
    db_key = os.path.normcase(os.path.abspath(db_file))
    with _state._STATE_LOCK:
        if not force:
            last_ts = _state._LAST_WAL_CHECK_TS.get(db_key, 0.0)
            if last_ts > 0.0 and (eff_now - last_ts) < eff_interval:
                return {"ok": True, "checkpointed": False, "reason": "throttled", "db_path": db_file}
        _state._LAST_WAL_CHECK_TS[db_key] = eff_now
    wal_path = db_file + "-wal"
    try:
        wal_size = os.path.getsize(wal_path) if os.path.isfile(wal_path) else 0
    except OSError:
        wal_size = 0
    if wal_size <= eff_thresh:
        return {
            "ok": True,
            "checkpointed": False,
            "reason": "below_threshold",
            "wal_bytes": wal_size,
            "threshold_bytes": eff_thresh,
            "db_path": db_file,
        }
    try:
        row = conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        busy, log_frames, ckpt_frames = (int(row[0]), int(row[1]), int(row[2])) if row is not None else (0, 0, 0)
        return {
            "ok": True,
            "checkpointed": True,
            "mode": "PASSIVE",
            "wal_bytes": wal_size,
            "busy": busy,
            "log_frames": log_frames,
            "checkpointed_frames": ckpt_frames,
            "db_path": db_file,
        }
    except Exception as exc:
        _state._log.debug("watchdog passive WAL checkpoint failed (%s): %s", db_file, exc)
        return {"ok": False, "checkpointed": False, "error": str(exc), "db_path": db_file}


def _maybe_retention_pass(conn: sqlite3.Connection) -> None:
    """Run the bus hourly retention pass against ``conn``'s main DB (skips in-memory DBs)."""
    b = _state._bus()
    if b is None:
        return
    ret_fn = getattr(b, "retention_pass", None)
    if not callable(ret_fn):
        return
    db_file = _conn_main_db_file(conn)
    if not db_file or db_file in (":memory:", "file::memory:") or db_file.startswith("file:"):
        return
    try:
        root_fn = getattr(b, "swarm_bus_root", None)
        eff_root = root_fn(db_file) if callable(root_fn) else None
        ret_fn(conn, max_budget_ms=50.0, bus_root=eff_root)
    except Exception as exc:
        _state._log.debug("watchdog retention_pass skipped: %s", exc)


def _maybe_idle_retention_pass(db_path: str | os.PathLike[str] | None = None) -> None:
    """Run an idle retention pass (no live target DB) rooted at the bus root directory."""
    b = _state._bus()
    if b is None:
        return
    ret_fn = getattr(b, "retention_pass", None)
    root_fn = getattr(b, "swarm_bus_root", None)
    if not (callable(ret_fn) and callable(root_fn)):
        return
    try:
        eff_root = Path(root_fn(db_path if db_path is not None else None))
        if eff_root.is_dir():
            ret_fn(None, max_budget_ms=50.0, bus_root=eff_root)
    except Exception as exc:
        _state._log.debug("watchdog idle retention_pass skipped: %s", exc)
