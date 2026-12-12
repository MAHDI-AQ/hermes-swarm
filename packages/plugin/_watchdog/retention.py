"""Watchdog retention: hourly retention pass and passive WAL checkpoint policy."""
from __future__ import annotations

import collections
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from . import state as _state

# ---------------------------------------------------------------------------
# Passive WAL checkpoint throttle (SCALE-04-WAL)
# ---------------------------------------------------------------------------
# The throttle is anchored on BOTH clocks:
#   * ``time.monotonic()`` elapsed time (never steps backwards), and
#   * the caller's wall value (``now``), which may be an injected/projected clock.
#
# The decision uses ``max(monotonic_elapsed, bounded_wall_elapsed)``:
#   * a *backward* wall step is never read as "checked recently" - it can only
#     un-throttle, so a stepped-back clock cannot suppress maintenance for the
#     duration of the step;
#   * a *forward* wall step credits at most one interval, so a single jump yields
#     at most one checkpoint instead of being amplified;
#   * clock-jump-triggered checkpoints are budgeted (``WAL_CLOCK_JUMP_BUDGET`` per
#     monotonic interval window), so a clock that keeps jumping (either direction)
#     cannot force a checkpoint storm.
#
# Suppressing a checkpoint never lets the WAL grow without bound: SQLite's own
# 1000-page autocheckpoint still caps it, and this helper only runs a non-blocking
# ``PRAGMA wal_checkpoint(PASSIVE)`` when the companion ``-wal`` exceeds 16 MiB.
WAL_CLOCK_JUMP_BUDGET = 4
_WAL_ANCHOR_CAP = 256
# db_key -> (monotonic_ts, wall_ts) of the last non-throttled evaluation.
_WAL_ANCHORS: collections.OrderedDict[str, tuple[float, float]] = collections.OrderedDict()
# db_key -> (monotonic_window_start, jump_checkpoints_used_in_window).
_WAL_JUMP_WINDOW: collections.OrderedDict[str, tuple[float, int]] = collections.OrderedDict()


def _wal_anchor_set(db_key: str, mono_now: float, wall_now: float) -> None:
    with _state._STATE_LOCK:
        _WAL_ANCHORS[db_key] = (float(mono_now), float(wall_now))
        _WAL_ANCHORS.move_to_end(db_key)
        while len(_WAL_ANCHORS) > _WAL_ANCHOR_CAP:
            _WAL_ANCHORS.popitem(last=False)


def _wal_anchor_get(db_key: str) -> tuple[float, float] | None:
    with _state._STATE_LOCK:
        # An external clear of the wall anchor (watchdog stop, test reset) invalidates the
        # monotonic anchor too, so a restarted service takes a fresh decision immediately.
        if db_key not in _state._LAST_WAL_CHECK_TS:
            _WAL_ANCHORS.pop(db_key, None)
            return None
        return _WAL_ANCHORS.get(db_key)


def _wal_jump_window(db_key: str, mono_now: float, interval: float) -> tuple[float, int]:
    """Return (window_start, used) for the current monotonic interval window."""
    with _state._STATE_LOCK:
        win = _WAL_JUMP_WINDOW.get(db_key)
    if win is not None and (mono_now - float(win[0])) < interval:
        return float(win[0]), int(win[1])
    return float(mono_now), 0


def _wal_jump_window_set(db_key: str, start: float, used: int) -> None:
    with _state._STATE_LOCK:
        _WAL_JUMP_WINDOW[db_key] = (float(start), int(used))
        _WAL_JUMP_WINDOW.move_to_end(db_key)
        while len(_WAL_JUMP_WINDOW) > _WAL_ANCHOR_CAP:
            _WAL_JUMP_WINDOW.popitem(last=False)


def _reset_wal_throttle_state() -> None:
    """Clear the monotonic anchors/clock-jump budgets (test isolation, watchdog stop)."""
    with _state._STATE_LOCK:
        _WAL_ANCHORS.clear()
        _WAL_JUMP_WINDOW.clear()
        _state._LAST_WAL_CHECK_TS.clear()


def _wal_throttle_decision(
    db_key: str,
    *,
    wall_now: float,
    monotonic_now: float,
    interval: float,
    force: bool,
) -> tuple[bool, str, float]:
    """Decide whether this DB may run a passive checkpoint now.

    Returns ``(allow, kind, elapsed_s)`` where ``kind`` is one of ``forced``,
    ``first``, ``elapsed``, ``clock_backward``, ``clock_forward``, or ``throttled``.
    ``interval`` must be non-negative.
    """
    if force:
        _wal_anchor_set(db_key, monotonic_now, wall_now)
        return True, "forced", float(interval)
    anchor = _wal_anchor_get(db_key)
    if anchor is None:
        _wal_anchor_set(db_key, monotonic_now, wall_now)
        return True, "first", float(interval)
    last_mono, last_wall = anchor
    mono_elapsed = max(0.0, monotonic_now - last_mono)
    wall_elapsed = wall_now - last_wall
    if interval <= 0.0 or mono_elapsed >= interval:
        # True elapsed time dominates: the caller's clock cannot delay maintenance.
        _wal_anchor_set(db_key, monotonic_now, wall_now)
        return True, "elapsed", mono_elapsed
    if wall_elapsed < 0.0:
        kind = "clock_backward"
    elif wall_elapsed >= interval:
        kind = "clock_forward"
    else:
        return False, "throttled", max(mono_elapsed, max(0.0, wall_elapsed))
    # A clock jump (either direction) may un-throttle, but only within a bounded
    # budget per monotonic interval so repeated jumps cannot cause a checkpoint storm.
    win_start, used = _wal_jump_window(db_key, monotonic_now, interval)
    if used >= WAL_CLOCK_JUMP_BUDGET:
        return False, "throttled", max(mono_elapsed, float(interval))
    _wal_jump_window_set(db_key, win_start, used + 1)
    _wal_anchor_set(db_key, monotonic_now, wall_now)
    return True, kind, max(mono_elapsed, float(interval))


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
    mono_now: float | None = None,
) -> dict[str, Any]:
    """Every 60s per DB, run non-blocking PRAGMA wal_checkpoint(PASSIVE) if companion -wal exceeds 16 MiB.

    The 60s throttle is anchored on monotonic elapsed time plus a bounded projection of the
    caller's wall value, so a backward clock step cannot suppress checkpoints and a forward
    step cannot force a checkpoint storm (see the module-level notes). ``mono_now`` is a test
    seam for the monotonic clock; production callers never pass it.
    """
    eff_now = float(now) if now is not None else time.time()
    mono_now = time.monotonic() if mono_now is None else float(mono_now)
    eff_thresh = _state.WAL_PASSIVE_THRESHOLD_BYTES if threshold_bytes is None else max(0, int(threshold_bytes))
    eff_interval = _state.WAL_MAINT_INTERVAL_S if interval_s is None else max(0.0, float(interval_s))
    db_file = _conn_main_db_file(conn)
    if not db_file or db_file in (":memory:", "file::memory:") or db_file.startswith("file:"):
        return {"ok": True, "checkpointed": False, "reason": "in_memory"}
    db_key = os.path.normcase(os.path.abspath(db_file))
    allow, decision, elapsed_s = _wal_throttle_decision(
        db_key,
        wall_now=eff_now,
        monotonic_now=mono_now,
        interval=eff_interval,
        force=force,
    )
    if not allow:
        return {
            "ok": True,
            "checkpointed": False,
            "reason": "throttled",
            "throttle_kind": decision,
            "elapsed_s": round(float(elapsed_s), 3),
            "db_path": db_file,
        }
    with _state._STATE_LOCK:
        # Wall timestamp kept for observability/compat; the decision above is the throttle.
        _state._LAST_WAL_CHECK_TS[db_key] = eff_now
    clock_jump = decision in ("clock_backward", "clock_forward")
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
            "throttle_kind": decision,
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
            "throttle_kind": decision,
            "clock_jump": clock_jump,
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
    eff_root = None
    try:
        root_fn = getattr(b, "swarm_bus_root", None)
        eff_root = root_fn(db_file) if callable(root_fn) else None
        ret_fn(conn, max_budget_ms=50.0, bus_root=eff_root)
    except Exception as exc:
        _state._log.debug("watchdog retention_pass skipped: %s", exc)
        return
    # v9 self-healing: an external cleaner that removed <bus_root>/wt/<hash> must not strand an
    # open swarm. Re-materialize missing checkouts from swarm/<scope>/<lane> on the same hourly tick
    # as retention (bounded, best-effort, confined to <bus_root>/wt/).
    repair_fn = getattr(b, "repair_open_worktrees", None)
    if callable(repair_fn):
        try:
            repair_fn(conn, bus_root=eff_root, limit=8)
        except Exception as exc:
            _state._log.debug("watchdog worktree repair skipped: %s", exc)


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
