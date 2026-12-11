"""Watchdog service: daemon thread lifecycle, status reporting, and test reset."""
from __future__ import annotations

import threading
import time
from typing import Any

from . import discovery as _discovery
from . import state as _state
from . import sweep as _sweep


def get_status() -> dict[str, Any]:
    with _state._STATE_LOCK:
        th = _state._THREAD
        alive = bool(th is not None and th.is_alive())
        return {
            "running": alive and not _state._STOP_EVENT.is_set(),
            "thread_alive": alive,
            "poll_s": float(_state._POLL_S),
            "sweeps": int(_state._STATS["sweeps"]),
            "actions": int(_state._STATS["actions"]),
            "last_sweep_ts": float(_state._STATS["last_sweep_ts"]),
            "last_error": str(_state._STATS["last_error"]),
            "last_actions": list(_state._STATS["last_actions"]),
            "budgets_count": len(_state._BUDGETS),
        }


def _watchdog_loop(local_stop: threading.Event) -> None:
    while not local_stop.is_set() and not _state._STOP_EVENT.is_set():
        with _state._STATE_LOCK:
            wait_s = max(0.05, float(_state._POLL_S or _state.POLL_DEFAULT_S))
        with _state._COND:
            _state._COND.wait_for(lambda: local_stop.is_set() or _state._STOP_EVENT.is_set() or _state._WAKE_PENDING, timeout=wait_s)
            _state._WAKE_PENDING = False
        if local_stop.is_set() or _state._STOP_EVENT.is_set():
            break
        _discovery._sweep_once_from_disk(local_stop)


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
        local_stop = threading.Event()
        _state._THREAD_STOP = local_stop
        with _state._COND:
            _state._WAKE_PENDING = False
        th = threading.Thread(target=_watchdog_loop, args=(local_stop,), name="hermes-swarm-watchdog", daemon=True)
        _state._THREAD = th
        th.start()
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
        if _state._THREAD is not None and _state._THREAD.is_alive() and not _state._STOP_EVENT.is_set():
            return True
        return start(ctx, poll_s=poll_s)


def stop(timeout_s: float = 2.0) -> None:
    """Stop the background watchdog daemon thread cleanly."""
    with _state._STATE_LOCK:
        _state._STOP_EVENT.set()
        if _state._THREAD_STOP is not None:
            _state._THREAD_STOP.set()
        th = _state._THREAD
    with _state._COND:
        _state._WAKE_PENDING = True
        _state._COND.notify_all()
    if th is not None and th is not threading.current_thread():
        th.join(timeout=max(0.05, float(timeout_s or 2.0)))
    with _state._STATE_LOCK:
        if _state._THREAD is th and (th is None or not th.is_alive()):
            _state._THREAD = None
            _state._THREAD_STOP = None


def reset_state_for_tests() -> None:
    """Stop worker thread and clear all watchdog budgets/stats between tests."""
    stop(timeout_s=2.0)
    with _state._STATE_LOCK:
        _state._STOP_EVENT.clear()
        _state._THREAD_STOP = None
        _state._BOOT_TS = time.time()
        with _state._COND:
            _state._WAKE_PENDING = False
        _state._CTX = None
        _state._POLL_S = _state.POLL_DEFAULT_S
        _state._BUDGETS.clear()
        _state._FROZEN_NOTIFIED.clear()
        _state._LAST_WAL_CHECK_TS.clear()
        _state._STATS["sweeps"] = 0
        _state._STATS["actions"] = 0
        _state._STATS["last_sweep_ts"] = 0.0
        _state._STATS["last_error"] = ""
        _state._STATS["last_actions"] = []
