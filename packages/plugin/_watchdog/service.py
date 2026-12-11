"""Watchdog service: daemon thread lifecycle, supervisor, status reporting, and test reset."""
from __future__ import annotations

import contextlib
import threading
import time
from typing import Any

from . import discovery as _discovery
from . import state as _state
from . import sweep as _sweep

#: Health thresholds, in multiples of one poll interval (defaults: 3x / 6x poll).
STALL_POLL_MULTIPLE = 3.0
WEDGE_RESTART_POLL_MULTIPLE = 6.0


def _sweep_age_s() -> float:
    """Seconds since the loop last completed an iteration (0.0 before the first one)."""
    with _state._STATE_LOCK:
        last = float(_state._STATS.get("last_iter_mono") or 0.0)
    if last <= 0.0:
        return 0.0
    return max(0.0, time.monotonic() - last)


def get_status() -> dict[str, Any]:
    with _state._STATE_LOCK:
        th = _state._THREAD
        sup = _state._SUPERVISOR
        alive = bool(th is not None and th.is_alive())
        poll_s = float(_state._POLL_S)
        stats = dict(_state._STATS)
        budgets = len(_state._BUDGETS)
    sweep_age = _sweep_age_s()
    stall_after = max(0.5, poll_s * STALL_POLL_MULTIPLE)
    degraded = bool(
        alive
        and not _state._STOP_EVENT.is_set()
        and sweep_age > stall_after
        and int(stats.get("iterations") or 0) > 0
    )
    return {
        "running": alive and not _state._STOP_EVENT.is_set(),
        "thread_alive": alive,
        "supervisor_alive": bool(sup is not None and sup.is_alive()),
        "poll_s": poll_s,
        "sweeps": int(stats.get("sweeps") or 0),
        "actions": int(stats.get("actions") or 0),
        "last_sweep_ts": float(stats.get("last_sweep_ts") or 0.0),
        "last_error": str(stats.get("last_error") or ""),
        "last_actions": list(stats.get("last_actions") or []),
        "budgets_count": budgets,
        # R-06 health surface: a wedged or dead watchdog is visible, not silent.
        "sweep_age_s": round(sweep_age, 3),
        "sweep_stall_after_s": round(stall_after, 3),
        "degraded": degraded,
        "iterations": int(stats.get("iterations") or 0),
        "error_count": int(stats.get("error_count") or 0),
        "consecutive_errors": int(stats.get("consecutive_errors") or 0),
        "restarts": int(stats.get("restarts") or 0),
        "stale_lock_reclaims": int(stats.get("stale_lock_reclaims") or 0),
        "undelivered_nudges": int(stats.get("undelivered_nudges") or 0),
        "sweep_truncated": bool(stats.get("sweep_truncated")),
        "sweep_scopes": int(stats.get("sweep_scopes") or 0),
        # OPS-06: recovery evidence for a two-phase close that died mid-flight.
        "closing_recovered": int(stats.get("closing_recovered") or 0),
    }


def health() -> dict[str, Any]:
    """One-call health verdict for the cockpit / status consumers."""
    st = get_status()
    healthy = bool(st["running"] and not st["degraded"])
    if healthy:
        reason = ""
    elif not st["thread_alive"]:
        reason = "thread_dead"
    elif not st["running"]:
        reason = "stopping"
    else:
        reason = "sweep_stalled"
    return {**st, "healthy": healthy, "reason": reason}


def _watchdog_loop(local_stop: threading.Event) -> None:
    boot_reconcile_pending = True
    while not local_stop.is_set() and not _state._STOP_EVENT.is_set():
        with _state._STATE_LOCK:
            wait_s = max(0.05, float(_state._POLL_S or _state.POLL_DEFAULT_S))
        _state.loop_note_iteration()
        # R-06: an unexpected exception (or BaseException) must never kill the daemon
        # silently. Record it, back off, and keep self-healing on the next tick.
        try:
            if boot_reconcile_pending:
                boot_reconcile_pending = False
                # Boot: a partition whose only work is a two-phase close that died between
                # phase 1 and phase 2 has no open scope, so the normal open-scope discovery
                # never selects it. Sweep those rows before the first wait so recovery is
                # immediate at startup instead of waiting for a close retry by hand.
                _sweep.reconcile_stuck_closing_partitions(reason="watchdog boot reconcile")
            with _state._COND:
                _state._COND.wait_for(
                    lambda: local_stop.is_set() or _state._STOP_EVENT.is_set() or _state._WAKE_PENDING,
                    timeout=wait_s,
                )
                _state._WAKE_PENDING = False
            if local_stop.is_set() or _state._STOP_EVENT.is_set():
                break
            _discovery._sweep_once_from_disk(local_stop)
            # Periodic: the same closing-only partitions are still invisible to the open-scope
            # sweep above, so reconcile them on every tick as well.
            _sweep.reconcile_stuck_closing_partitions(reason="watchdog periodic reconcile")
            _state.loop_note_recovered()
        except BaseException as exc:  # noqa: BLE001 - the daemon must survive anything
            if local_stop.is_set() or _state._STOP_EVENT.is_set():
                break
            n = _state.loop_note_error(exc)
            _state._log.warning("watchdog sweep iteration failed (%d consecutive): %r", n, exc)
            backoff = min(wait_s, 0.25 * (2 ** min(n, 4)))
            with _state._COND:
                _state._COND.wait_for(
                    lambda: local_stop.is_set() or _state._STOP_EVENT.is_set(),
                    timeout=max(0.05, backoff),
                )
            # Progress is recorded so the supervisor does not mistake a backoff for a wedge.
            _state.loop_note_iteration()


#: Sentinel: the caller has no expectation about which loop thread is current.
_ANY_THREAD = object()


def _spawn_loop_thread(
    *, restart: bool = False, expected: Any = _ANY_THREAD
) -> tuple[threading.Thread | None, bool]:
    """Start a fresh loop thread and publish it only once it is actually running.

    Returns ``(loop_thread, spawned)``. ``spawned`` is False when the spawn was skipped
    (shutdown in progress) or when a peer already replaced ``expected``.

    R-06: ``_THREAD`` used to be assigned *before* ``Thread.start()``, so a concurrent
    ``stop()``/supervisor could join a thread whose ``ident`` was still ``None`` and raise
    ``RuntimeError: cannot join thread before it is started``. Build, start and publish now
    happen atomically under the state lock, and the caller's observed thread is re-checked
    under that same lock so two racing supervisors can never spawn duplicate loops.
    """
    if _is_loop_shutting_down():
        return None, False
    with _state._STATE_LOCK:
        if _state._STOP_EVENT.is_set():
            return None, False
        if expected is not _ANY_THREAD and _state._THREAD is not expected:
            # A peer already replaced the loop we decided to restart: never duplicate it.
            return _state._THREAD, False
        prev_stop = _state._THREAD_STOP
        local_stop = threading.Event()
        th = threading.Thread(
            target=_watchdog_loop,
            args=(local_stop,),
            name="hermes-swarm-watchdog",
            daemon=True,
        )
        with _state._COND:
            _state._WAKE_PENDING = False
        _state._STATS["last_iter_mono"] = time.monotonic()
        if restart:
            _state._STATS["restarts"] = int(_state._STATS.get("restarts") or 0) + 1
        # Start first, publish second: `_THREAD` never references an unstarted thread.
        th.start()
        _state._THREAD = th
        _state._THREAD_STOP = local_stop
    if prev_stop is not None and prev_stop is not local_stop:
        # Ask an abandoned (dead or wedged) loop to exit if it ever wakes up.
        prev_stop.set()
    return th, True


def _supervise_once(*, restart_after_s: float | None = None) -> dict[str, Any]:
    """Watchdog-of-the-watchdog: restart a dead loop, report/restart a wedged one."""
    if _is_loop_shutting_down() or _state._STOP_EVENT.is_set():
        return {"action": "none", "reason": "shutting_down"}
    with _state._STATE_LOCK:
        poll_s = float(_state._POLL_S or _state.POLL_DEFAULT_S)
        th = _state._THREAD
    alive = bool(th is not None and th.is_alive())
    age = _sweep_age_s()
    stall_after = max(0.5, poll_s * STALL_POLL_MULTIPLE)
    limit = float(
        restart_after_s
        if restart_after_s is not None
        else max(1.0, poll_s * WEDGE_RESTART_POLL_MULTIPLE)
    )
    if th is None or not alive:
        new_th, spawned = _spawn_loop_thread(restart=True, expected=th)
        if new_th is None:
            return {"action": "none", "reason": "shutting_down"}
        if not spawned:
            # Another supervisor already replaced the loop we observed as dead.
            return {"action": "none", "reason": "peer_restarted"}
        _state._log.warning("watchdog supervisor restarted a dead loop thread")
        return {"action": "restarted", "reason": "thread_dead"}
    if age > limit:
        # The loop is provably wedged past its own sweep budget; abandon it (its sweep-lock
        # release is token-fenced) and start a fresh loop so self-healing resumes.
        new_th, spawned = _spawn_loop_thread(restart=True, expected=th)
        if new_th is None:
            return {"action": "none", "reason": "shutting_down"}
        if not spawned:
            return {"action": "none", "reason": "peer_restarted"}
        _state._log.warning(
            "watchdog supervisor replaced a wedged loop thread (no progress %.1fs)", age
        )
        return {"action": "restarted", "reason": "thread_wedged", "sweep_age_s": round(age, 3)}
    return {
        "action": "none",
        "reason": "degraded" if age > stall_after else "ok",
        "sweep_age_s": round(age, 3),
    }


def _supervisor_loop(local_stop: threading.Event) -> None:
    while not local_stop.is_set() and not _state._STOP_EVENT.is_set():
        with _state._STATE_LOCK:
            wait_s = max(0.05, float(_state._POLL_S or _state.POLL_DEFAULT_S))
        if local_stop.wait(wait_s):
            break
        if _state._STOP_EVENT.is_set() or _is_loop_shutting_down():
            break
        try:
            _supervise_once()
        except BaseException as exc:  # noqa: BLE001 - the supervisor itself must survive
            _state._log.warning("watchdog supervisor iteration failed: %r", exc)


def _start_supervisor() -> None:
    if _is_loop_shutting_down():
        return
    with _state._STATE_LOCK:
        if _state._STOP_EVENT.is_set():
            return
        cur = _state._SUPERVISOR
        if cur is not None and cur.is_alive():
            return
        local_stop = threading.Event()
        sup = threading.Thread(
            target=_supervisor_loop,
            args=(local_stop,),
            name="hermes-swarm-watchdog-supervisor",
            daemon=True,
        )
        # R-06: start before publishing, so a concurrent stop() can never join (or a
        # racing ensure_started() can never mistake) a not-yet-started supervisor.
        sup.start()
        _state._SUPERVISOR = sup
        _state._SUPERVISOR_STOP = local_stop


def _is_loop_shutting_down() -> bool:
    ld = _state._loop_driver()
    return bool(ld is not None and getattr(ld, "_SHUTTING_DOWN", False))


def start(ctx: Any = None, *, poll_s: float = _state.POLL_DEFAULT_S) -> bool:
    """Start the single background daemon watchdog thread (idempotent if already running)."""
    if _is_loop_shutting_down():
        return False
    with _state._STATE_LOCK:
        if _is_loop_shutting_down():
            return False
        if ctx is not None:
            _state.set_plugin_ctx(ctx)
        _state._POLL_S = max(0.05, float(poll_s or _state.POLL_DEFAULT_S))
        if _state._THREAD is not None and _state._THREAD.is_alive() and not _state._STOP_EVENT.is_set():
            return False
        if _state._STOP_EVENT.is_set():
            _state._STOP_EVENT.clear()
        _state._BOOT_TS = time.time()
        _state._STATS["last_iter_mono"] = time.monotonic()
        observed = _state._THREAD
        respawn = bool(observed is not None and not observed.is_alive())
    th, _spawned = _spawn_loop_thread(restart=respawn, expected=observed)
    if th is None:
        # A concurrent stop() won the race; do not claim a running daemon.
        return False
    _start_supervisor()
    return True


def ensure_started(ctx: Any = None, *, poll_s: float = _state.POLL_DEFAULT_S) -> bool:
    """Ensure the background watchdog daemon thread is running; returns True while active."""
    if _is_loop_shutting_down():
        return False
    with _state._STATE_LOCK:
        if _is_loop_shutting_down():
            return False
        if ctx is not None:
            _state.set_plugin_ctx(ctx)
        running = bool(
            _state._THREAD is not None
            and _state._THREAD.is_alive()
            and not _state._STOP_EVENT.is_set()
        )
    if running:
        # A live-but-wedged loop is not self-healing: let the supervisor replace it.
        with contextlib.suppress(Exception):
            _supervise_once()
        _start_supervisor()
        return True
    return start(ctx, poll_s=poll_s)


def stop(timeout_s: float = 2.0) -> None:
    """Stop the background watchdog daemon thread cleanly."""
    with _state._STATE_LOCK:
        _state._STOP_EVENT.set()
        if _state._THREAD_STOP is not None:
            _state._THREAD_STOP.set()
        if _state._SUPERVISOR_STOP is not None:
            _state._SUPERVISOR_STOP.set()
        th = _state._THREAD
        sup = _state._SUPERVISOR
    with _state._COND:
        _state._WAKE_PENDING = True
        _state._COND.notify_all()
    for t in (th, sup):
        # R-06: `ident is None` means the thread was never started; joining it raises
        # RuntimeError("cannot join thread before it is started"). Publishing is
        # start-then-publish now, so this guard is belt and braces for any future path.
        if (
            t is not None
            and t is not threading.current_thread()
            and t.ident is not None
        ):
            t.join(timeout=max(0.05, float(timeout_s or 2.0)))
    with _state._STATE_LOCK:
        if _state._THREAD is th and (th is None or not th.is_alive()):
            _state._THREAD = None
            _state._THREAD_STOP = None
        if _state._SUPERVISOR is sup and (sup is None or not sup.is_alive()):
            _state._SUPERVISOR = None
            _state._SUPERVISOR_STOP = None


def reset_state_for_tests() -> None:
    """Stop worker thread and clear all watchdog budgets/stats between tests."""
    stop(timeout_s=2.0)
    with _state._STATE_LOCK:
        _state._STOP_EVENT.clear()
        _state._THREAD_STOP = None
        _state._SUPERVISOR = None
        _state._SUPERVISOR_STOP = None
        _state._BOOT_TS = time.time()
        with _state._COND:
            _state._WAKE_PENDING = False
        _state._CTX = None
        _state._POLL_S = _state.POLL_DEFAULT_S
        _state._BUDGETS.clear()
        _state._FROZEN_NOTIFIED.clear()
        _state._LAST_WAL_CHECK_TS.clear()
        for key in (
            "sweeps", "actions", "iterations", "error_count", "consecutive_errors",
            "restarts", "stale_lock_reclaims", "undelivered_nudges", "sweep_scopes",
            "closing_recovered",
        ):
            _state._STATS[key] = 0
        for key in ("last_sweep_ts", "last_iter_mono"):
            _state._STATS[key] = 0.0
        _state._STATS["last_error"] = ""
        _state._STATS["last_actions"] = []
        _state._STATS["degraded"] = False
        _state._STATS["sweep_truncated"] = False
        _state._STATS["sweep_cursor"] = None
        _state._SWEEP_LOCK_OWNER = ""
        _state._SWEEP_LOCK_TS = 0.0
    _state.reset_cross_process_cache()
    _state.reset_heartbeat_anchors()
