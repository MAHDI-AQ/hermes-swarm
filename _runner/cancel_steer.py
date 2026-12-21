"""Executor lifecycle, active child registry, steer/redelivery, cancellation & shutdown."""

from __future__ import annotations

from collections import OrderedDict
import contextlib
import importlib
import json
import os
import sys
import threading
import time
from typing import Any

from .state import (
    MISSED_STEER_REDELIVERY_DELAY_S,
    RUN_TOKEN_CTX,
    _ACTIVE_RUNNERS,
    _AIMD_HYDRATED_DBS,
    _CANCEL_REPORTS,
    _COOLDOWN_LOCK,
    _COOLDOWN_TIMERS,
    _EXECUTOR_LOCK,
    _INTENTIONAL_CANCELS,
    _IN_FLIGHT_STEERS,
    _IN_FLIGHT_STEER_TEXTS,
    _LAUNCHING,
    _LEAF_CONCURRENCY_SEM,
    _OWNER_NOTICE_LOCK,
    _PAIR_BOUNCE_HYDRATED_SCOPES,
    _PAIR_BOUNCE_LOCK,
    _PLUGIN_EXECUTOR,
    _PLUGIN_EXECUTOR_CAP,
    _PLUGIN_PKG,
    _QUEUED_WAKES,
    _QUEUED_WAKE_TEXTS,
    _RECENT_OWNER_NOTICES,
    _RECENT_WAKE_DISPATCH,
    _REDELIVERY_TIMERS,
    _RETIRE_TIMERS,
    _RETIRE_TIMERS_LOCK,
    _RUNNERS_LOCK,
    _SCOPE_DB_PATHS,
    _SCOPE_DB_PATHS_LOCK,
    _SHUTTING_DOWN,
    _STEER_REDELIVERY_CTX,
    _SYN_TICKET_SEQ,
    RUN_TOKEN_KEY,
    _WAKE_TOKEN_SEQ,
    _bus,
    _cancel_all_cooldown_timers,
    _cancel_all_retire_timers,
    _cancel_cooldown_timer,
    _cancel_retire_timer,
    _cancel_scope_cooldown_timers,
    _cancel_scope_retire_timers,
    _connect_for_scope,
    _db_for_scope_or_conn,
    _db_write,
    _event_hub,
    _load_plugin_sibling,
    _max_concurrent_children_cap,
    _normalize_intentional_action,
    logger,
    mark_intentional_cancel,
    set_scalar,
    signal_board_event,
)
from . import proc_tree as _proc_tree
from . import host_adapter as _host_adapter
from .runtime_kv import _persist_pending_wake_payload
from .hermes_bridge import _get_pool_cls


def _notify_sync_wait(scope_id: str = "", *, reason: str = "cancel") -> None:
    """Wake any synchronous wait=True launch waiter blocked on *scope_id* (fail-safe)."""
    try:
        from . import sync_baton as _sb  # type: ignore[attr-defined]
    except Exception:
        try:
            from _runner import sync_baton as _sb  # type: ignore[no-redef]
        except Exception:
            return
    fn = getattr(_sb, "notify_scope_state_changed", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            fn(str(scope_id or ""), reason=str(reason or ""))


def _host_seams() -> Any:
    """TOOL-10: the host adapter's interfaces (never a direct host import)."""
    return _host_adapter.host_adapter()


# ── TOOL-09: hung-thread detachment ───────────────────────────────────────────
#
# A cancelled worker thread can be wedged inside synchronous C/HTTP I/O (a blocking socket
# read, a `subprocess.communicate()` on a child that ignores SIGTERM, a DNS lookup). No amount
# of cooperative signalling unwedges it: the thread stays registered as a live runner, holds
# its leaf admission slot and its roster row, and because `_ACTIVE_RUNNERS` still has the key
# the scope can never close and a retry can never be admitted — the swarm "hangs" on a lane
# that is provably doing nothing. After the grace window the honest move is to detach: mark
# the thread abandoned, free its slot and roster row, and let retry/close proceed. The thread
# may still be running; it is no longer *ours to wait for*.
HUNG_THREAD_DETACH_S = 10.0

#: (scope_id, child_session, run_token) -> abandonment record for threads we stopped waiting on.
_ABANDONED_THREADS: OrderedDict[tuple[str, str, int], dict[str, Any]] = OrderedDict()
_ABANDONED_THREADS_MAX = 512
#: (scope_id, child_session, run_token) -> monotonic ts of leaf sem release (prevents double-release
#: even after a retry re-registers the same session or _ABANDONED_THREADS evicts old records, CI5-01).
_RELEASED_LEAF_TOKENS: OrderedDict[tuple[str, str, int], float] = OrderedDict()
_RELEASED_LEAF_TOKENS_MAX = 4096
_AUX_TIMERS_LOCK = threading.Lock()
_DETACH_TIMERS: dict[tuple[str, str], tuple[int, threading.Timer]] = {}
_COMPACT_TIMERS: dict[tuple[str, str], threading.Timer] = {}


def _mark_leaf_token_released_locked(scope_id: str, child_session: str, run_token: int) -> None:
    tok_key = (str(scope_id), str(child_session), int(run_token or 0))
    _RELEASED_LEAF_TOKENS[tok_key] = time.monotonic()
    _RELEASED_LEAF_TOKENS.move_to_end(tok_key)
    while len(_RELEASED_LEAF_TOKENS) > _RELEASED_LEAF_TOKENS_MAX:
        _RELEASED_LEAF_TOKENS.popitem(last=False)


def _alive_thread_idents() -> set[int]:
    out: set[int] = set()
    with contextlib.suppress(Exception):
        for th in threading.enumerate():
            ident = getattr(th, "ident", None)
            if ident is not None:
                out.add(int(ident))
    return out


def abandoned_threads() -> dict[str, dict[str, Any]]:
    """Abandonment records keyed ``"scope/session"`` (runtime health surface)."""
    with _RUNNERS_LOCK:
        return {f"{k[0]}/{k[1]}": dict(rec) for k, rec in _ABANDONED_THREADS.items()}


def clear_abandoned_threads(scope_id: str = "") -> int:
    """Drop abandonment records (a scope close, or test teardown)."""
    sid = str(scope_id or "")
    with _RUNNERS_LOCK:
        keys = [k for k in _ABANDONED_THREADS if not sid or k[0] == sid]
        for k in keys:
            _ABANDONED_THREADS.pop(k, None)
        if not sid:
            _RELEASED_LEAF_TOKENS.clear()
        else:
            for tk in [tk for tk in _RELEASED_LEAF_TOKENS if tk[0] == sid]:
                _RELEASED_LEAF_TOKENS.pop(tk, None)
    return len(keys)


def detach_stuck_runner_threads(
    scope_id: str = "",
    *,
    child_session: str = "",
    stuck_s: float = HUNG_THREAD_DETACH_S,
    release_slot: bool = True,
    now: Any = None,
) -> dict[str, Any]:
    """Detach cancelled runner threads that never came back, freeing slot + roster row.

    Only a thread that (a) was actually cancelled, (b) is still alive, (c) is not the caller and
    (d) has been stuck for at least *stuck_s* is detached. An uncancelled lane that is merely
    slow is never touched — this is a *stuck after cancel* boundary, not a turn timeout.
    """
    sid = str(scope_id or "")
    cs_filter = str(child_session or "")
    ts_now = float(now if now is not None else time.time())
    me = threading.get_ident()
    alive = _alive_thread_idents()
    detached: list[dict[str, Any]] = []
    with _RUNNERS_LOCK:
        candidates = [
            (key, rec)
            for key, rec in list(_ACTIVE_RUNNERS.items())
            if (not sid or key[0] == sid) and (not cs_filter or key[1] == cs_filter)
        ]
    for key, rec in candidates:
        started = float(rec.get("cancel_requested_ts") or 0.0)
        if not started or rec.get("cancel_event") is None:
            continue
        if (ts_now - started) < max(0.0, float(stuck_s)):
            continue
        ident = rec.get("thread_ident")
        if ident is None:
            continue  # never observed the run thread: nothing we can prove is stuck
        if int(ident) == int(me) or int(ident) not in alive:
            continue
        should_release_leaf = False
        tok_int = int(rec.get("run_token") or 0)
        ab_key = (key[0], key[1], tok_int)
        with _RUNNERS_LOCK:
            cur = _ACTIVE_RUNNERS.get(key)
            if cur is not rec:
                continue  # overtaken by a retry/other turn
            _ACTIVE_RUNNERS.pop(key, None)
            cur["agent"] = None
            cur["exiting"] = True
            record = {
                "scope_id": key[0],
                "child_session": key[1],
                "thread_ident": int(ident),
                "thread_name": str(rec.get("thread_name") or ""),
                "run_token": tok_int,
                "cancel_requested_ts": started,
                "detached_ts": ts_now,
                "stuck_s": round(max(0.0, ts_now - started), 3),
                "slot_released": False,
                "roster_released": False,
            }
            if release_slot and rec.get("leaf_sem_held") is True and ab_key not in _RELEASED_LEAF_TOKENS:
                rec["leaf_sem_held"] = False
                _mark_leaf_token_released_locked(key[0], key[1], tok_int)
                should_release_leaf = True
                record["slot_released"] = True
            _ABANDONED_THREADS[ab_key] = record
            _ABANDONED_THREADS.move_to_end(ab_key)
            while len(_ABANDONED_THREADS) > _ABANDONED_THREADS_MAX:
                _ABANDONED_THREADS.popitem(last=False)
        if should_release_leaf:
            with contextlib.suppress(Exception):
                _LEAF_CONCURRENCY_SEM.release()
        record["roster_released"] = _release_abandoned_roster(key[0], key[1])
        detached.append(record)
        logger.warning(
            "detached stuck runner thread %s (%s) after %.1fs stuck post-cancel",
            record["thread_ident"], f"{key[0]}/{key[1]}", record["stuck_s"],
        )
    return {"detached": detached, "count": len(detached)}


def _release_abandoned_roster(scope_id: str, child_session: str) -> bool:
    """Park an abandoned lane's roster row so retry/close is admitted immediately.

    The answer is the *outcome*, not the attempt: a park can raise on a transient lock, and the
    cancel path may already have parked the row before it was detached. Reporting "not released"
    because this call was not the one that parked it made the abandonment record lie (and made
    the v27 Wave-3 case fail on a loaded Windows runner while every assertion about the row
    itself passed). A row that is not ``active``/``spawning`` IS released.
    """
    if not (scope_id and child_session):
        return False
    conn = None
    must_close = False
    try:
        conn, must_close = _connect_for_scope(_db_for_scope_or_conn(scope_id=scope_id))
        park_fn = getattr(_bus, "roster_park", None)
        if not callable(park_fn):
            return False
        with contextlib.suppress(Exception):
            park_fn(
                conn,
                scope_id,
                child_session,
                release_claims=True,
                next_state=str(getattr(_bus, "STATE_CANCELLED", "cancelled")),
                summary="runner thread detached after cancel (stuck in blocking I/O)",
            )
        row_fn = getattr(_bus, "member_row", None)
        row = row_fn(conn, scope_id, child_session) if callable(row_fn) else None
        if not isinstance(row, dict):
            return False
        state = str(row.get("state") or "").strip().lower()
        return state not in ("active", "spawning")
    except Exception as exc:
        logger.debug("abandoned roster release skipped for %s/%s: %s", scope_id, child_session, exc)
        return False
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                _bus.claim_release_all_for_session(conn, scope_id, child_session)
        if must_close and conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def register_compact_timer(scope_id: str, child_session: str, timer: threading.Timer) -> None:
    """Track a context-compaction re-wake timer so turn exit / scope cancel can stop it."""
    key = (str(scope_id or ""), str(child_session or ""))
    if not (key[0] and key[1]):
        return
    with _AUX_TIMERS_LOCK:
        old = _COMPACT_TIMERS.pop(key, None)
        _COMPACT_TIMERS[key] = timer
    if old is not None and old is not timer:
        with contextlib.suppress(Exception):
            old.cancel()


def _cancel_aux_timer(scope_id: str, child_session: str, *, run_token: int | None = None) -> None:
    key = (str(scope_id or ""), str(child_session or ""))
    to_cancel: list[threading.Timer] = []
    with _AUX_TIMERS_LOCK:
        dt = _DETACH_TIMERS.get(key)
        if dt is not None and (run_token is None or int(dt[0]) == int(run_token)):
            _DETACH_TIMERS.pop(key, None)
            to_cancel.append(dt[1])
        ct = _COMPACT_TIMERS.pop(key, None)
        if ct is not None:
            to_cancel.append(ct)
    for tm in to_cancel:
        with contextlib.suppress(Exception):
            tm.cancel()


def _cancel_scope_aux_timers(scope_id: str) -> int:
    sid = str(scope_id or "")
    to_cancel: list[threading.Timer] = []
    with _AUX_TIMERS_LOCK:
        for k in [k for k in _DETACH_TIMERS if not sid or k[0] == sid]:
            _, tm = _DETACH_TIMERS.pop(k)
            to_cancel.append(tm)
        for k in [k for k in _COMPACT_TIMERS if not sid or k[0] == sid]:
            to_cancel.append(_COMPACT_TIMERS.pop(k))
    for tm in to_cancel:
        with contextlib.suppress(Exception):
            tm.cancel()
    return len(to_cancel)


def _schedule_stuck_thread_detach(
    scope_id: str,
    child_session: str,
    *,
    run_token: int = 0,
    delay_s: float = HUNG_THREAD_DETACH_S,
) -> None:
    """Timer that detaches this turn's thread if it is still stuck *delay_s* after cancel."""
    scope_id, child_session = str(scope_id or ""), str(child_session or "")
    if not (scope_id and child_session):
        return
    key = (scope_id, child_session)

    def _fire() -> None:
        with _AUX_TIMERS_LOCK:
            cur = _DETACH_TIMERS.get(key)
            if cur is not None and int(cur[0]) == int(run_token or 0):
                _DETACH_TIMERS.pop(key, None)
        if _SHUTTING_DOWN:
            return
        with _RUNNERS_LOCK:
            rec = _ACTIVE_RUNNERS.get(key)
            same_turn = bool(rec is not None and int(rec.get("run_token") or 0) == int(run_token or 0))
        if same_turn:
            detach_stuck_runner_threads(scope_id, child_session=child_session, stuck_s=0.0)

    tm = threading.Timer(max(0.05, float(delay_s)), _fire)
    tm.daemon = True
    with _AUX_TIMERS_LOCK:
        old = _DETACH_TIMERS.pop(key, None)
        _DETACH_TIMERS[key] = (int(run_token or 0), tm)
    if old is not None:
        with contextlib.suppress(Exception):
            old[1].cancel()
    tm.start()


def _get_executor(ctx: Any = None) -> Any:
    # Mutates _PLUGIN_EXECUTOR / _PLUGIN_EXECUTOR_CAP via state.set_scalar
    cap = _max_concurrent_children_cap(ctx)
    with _RUNNERS_LOCK:
        queued_n = len(_QUEUED_WAKES) + len(_ACTIVE_RUNNERS)
    if cap == 0:
        want_workers = min(512, max(64, _LEAF_CONCURRENCY_SEM.active_count() + queued_n + 24))
    else:
        want_workers = max(32, cap + 16, min(512, queued_n + 16))
    with _EXECUTOR_LOCK:
        if _SHUTTING_DOWN:
            return None
        if _PLUGIN_EXECUTOR is None:
            pool_cls = _host_seams().daemon_executor.pool_class(fallback=_get_pool_cls)
            set_scalar("_PLUGIN_EXECUTOR_CAP", want_workers)
            try:
                _pool = pool_cls(max_workers=want_workers, thread_name_prefix="hermes-swarm")
            except TypeError:
                _pool = pool_cls(max_workers=want_workers)
            set_scalar("_PLUGIN_EXECUTOR", _pool)
        else:
            # Never mutate private _PLUGIN_EXECUTOR._max_workers on a live ThreadPoolExecutor;
            # dynamic concurrency throttling is enforced cleanly by _LEAF_CONCURRENCY_SEM / _GLOBAL_CONCURRENCY_SEM.
            pass
        return _PLUGIN_EXECUTOR


# ── TOOL-06 (second half): dev-server daemon reaping on the runner side ───────
#
# A lane's dev server is usually detached from the turn that started it, so closing/cancelling
# the runner does not stop it and the leased port stays bound. These thin wrappers reach the
# reaper that owns the port leases (`_tools/common.py`) without the runner importing the tools
# package at load time, and are called on retire and on scope close — always *before* the
# leases are handed back.
def _tools_common_module() -> Any:
    pkg = (__package__ or "").rpartition(".")[0]
    names = [f"{pkg}._tools.common"] if pkg else []
    names += ["hermes_swarm._tools.common", "plugin._tools.common", "_tools.common"]
    for name in names:
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
    if not pkg:
        return None
    with contextlib.suppress(Exception):
        return importlib.import_module(".._tools.common", package=pkg)
    return None


def reap_lane_dev_servers(scope_id: str, lane_key: str = "", *, sessions: Any = ()) -> dict[str, Any]:
    """Terminate one lane's dev server(s) before its port lease is released (TOOL-06)."""
    mod = _tools_common_module()
    fn = getattr(mod, "reap_lane_dev_servers", None) if mod is not None else None
    if not callable(fn):
        return {"ok": True, "skipped": "reaper_unavailable", "reaped": [], "pids": []}
    with contextlib.suppress(Exception):
        return dict(fn(scope_id, lane_key, sessions=sessions) or {})
    return {"ok": False, "error": "reap_failed", "reaped": [], "pids": []}


def reap_scope_dev_servers(scope_id: str, *, lane_keys: Any = (), sessions: Any = ()) -> dict[str, Any]:
    """Terminate every known lane dev server of a scope (scope close/cancel path, TOOL-06)."""
    mod = _tools_common_module()
    fn = getattr(mod, "reap_scope_dev_servers", None) if mod is not None else None
    if not callable(fn):
        return {"ok": True, "skipped": "reaper_unavailable", "reaped": [], "pids": []}
    with contextlib.suppress(Exception):
        return dict(fn(scope_id, lane_keys=lane_keys, sessions=sessions) or {})
    return {"ok": False, "error": "reap_failed", "reaped": [], "pids": []}


def reset_runtime_for_start() -> None:
    """Clear teardown flag when plugin registers or reloads."""
    with _EXECUTOR_LOCK:
        set_scalar("_SHUTTING_DOWN", False)
    with _SCOPE_DB_PATHS_LOCK:
        _SCOPE_DB_PATHS.clear()
    _AIMD_HYDRATED_DBS.clear()
    with _PAIR_BOUNCE_LOCK:
        _PAIR_BOUNCE_HYDRATED_SCOPES.clear()
    with _RUNNERS_LOCK:
        _LAUNCHING.clear()
        _CANCEL_REPORTS.clear()
        _ABANDONED_THREADS.clear()
    _proc_tree.reset_process_registry_for_tests()


def _schedule_retire_grace_cancel(scope_id: str, child_session: str, reason: str = "retired", delay_s: float = 3.0) -> None:
    """Allow a post-submit closing turn to drain cleanly before falling back to hard interrupt."""
    key = (str(scope_id or ""), str(child_session or ""))
    with _RUNNERS_LOCK:
        rec = _ACTIVE_RUNNERS.get(key)
        tok = int(rec.get("run_token") or 0) if rec else 0
    if not tok:
        return
    _cancel_retire_timer(scope_id, child_session)

    def _fire() -> None:
        with _RETIRE_TIMERS_LOCK:
            cur_pair = _RETIRE_TIMERS.get(key)
            if cur_pair and cur_pair[0] == tok:
                _RETIRE_TIMERS.pop(key, None)
        if _SHUTTING_DOWN:
            return
        with _RUNNERS_LOCK:
            cur_rec = _ACTIVE_RUNNERS.get(key)
            still_same = bool(cur_rec and cur_rec.get("run_token") == tok and not cur_rec.get("exiting"))
        if still_same:
            cancel_active_runner(scope_id, child_session, reason=reason)
        # TOOL-06: a retired lane's detached dev server is reaped before its port lease is
        # handed back, keyed on the session marker the lane's children carry.
        with contextlib.suppress(Exception):
            reap_lane_dev_servers(scope_id, sessions=(child_session,))

    tm = threading.Timer(max(0.1, float(delay_s or 3.0)), _fire)
    tm.daemon = True
    with _RETIRE_TIMERS_LOCK:
        _RETIRE_TIMERS[key] = (tok, tm)
    tm.start()


def register_active_child(
    scope_id: str,
    child_session: str,
    child_agent: Any,
    subagent_id: str = "",
    run_token: int | None = None,
    *,
    leaf_sem_held: bool = False,
) -> int:
    """Register a live running child AIAgent for ticketed steer and hard interrupt."""
    tok = int(run_token) if run_token is not None else next(_WAKE_TOKEN_SEQ)
    key = (str(scope_id), str(child_session))
    with _RUNNERS_LOCK:
        # Preserve _INTENTIONAL_CANCELS while a scope is user-stopped so cancel races never reclassify as crashes.
        _stopped_ram = False
        with contextlib.suppress(Exception):
            from . import wake_steer as _ws_chk

            _stopped_ram = bool(_ws_chk._is_scope_user_stopped_ram(str(scope_id)))
        if not _stopped_ram:
            _INTENTIONAL_CANCELS.pop(key, None)
        _ACTIVE_RUNNERS[key] = {
            "agent": child_agent,
            "subagent_id": str(subagent_id or ""),
            "cancel_event": threading.Event(),
            "run_token": tok,
            "exiting": False,
            "leaf_sem_held": bool(leaf_sem_held),
            # TOOL-09: the thread that owns this turn, so a cancel can tell "slow" from "wedged".
            "thread_ident": threading.get_ident(),
            "thread_name": str(getattr(threading.current_thread(), "name", "") or ""),
            "cancel_requested_ts": 0.0,
        }
        _IN_FLIGHT_STEERS.setdefault(key, set())
    return tok


def claim_leaf_sem_release(
    scope_id: str,
    child_session: str,
    *,
    run_token: int | None = None,
) -> bool:
    """Return True iff the caller still owns the leaf semaphore slot for this turn.

    Keyed by ``(scope_id, child_session, run_token)`` with a bounded released-token ledger so
    retries re-registering the same session or LRU eviction of ``_ABANDONED_THREADS`` can never
    cause a double-release (CI5-01).
    """
    sc, cs = str(scope_id), str(child_session)
    key = (sc, cs)
    with _RUNNERS_LOCK:
        cur = _ACTIVE_RUNNERS.get(key)
        tok = int(run_token) if run_token is not None else int((cur or {}).get("run_token") or 0)
        tok_key = (sc, cs, tok)
        if tok_key in _RELEASED_LEAF_TOKENS:
            return False
        if cur is not None and (run_token is None or int(cur.get("run_token") or 0) == tok):
            if cur.get("leaf_sem_held") is True:
                cur["leaf_sem_held"] = False
                _mark_leaf_token_released_locked(sc, cs, tok)
                return True
            return False
        ab = _ABANDONED_THREADS.get(tok_key)
        if ab is not None and ab.get("slot_released") is True:
            _mark_leaf_token_released_locked(sc, cs, tok)
            return False
    return False


def unregister_active_child(
    scope_id: str,
    child_session: str,
    *,
    run_token: int | None = None,
) -> None:
    """Remove active child entry only if run_token matches (prevents ABA overwrite)."""
    key = (str(scope_id), str(child_session))
    _cancel_aux_timer(key[0], key[1], run_token=run_token)
    with _RUNNERS_LOCK:
        cur = _ACTIVE_RUNNERS.get(key)
        if cur is None:
            return
        if run_token is not None and cur.get("run_token") != run_token:
            return
        _ACTIVE_RUNNERS.pop(key, None)
        cur["agent"] = None


def allocate_wake_ticket() -> int:
    """Return a fresh synthetic (negative) steer ticket for wakes not backed by a board message id.

    Negative tickets let ``child.steer``/``withdraw_steer`` settle a wake exactly while never
    advancing message-id based ``last_wake_seq`` cursors.
    """
    return -int(next(_SYN_TICKET_SEQ))


def steer_or_wake_active_runner(
    scope_id: str,
    child_session: str,
    text: str,
    *,
    ticket: int = 0,
    subagent_id: str = "",
) -> bool:
    """Deliver an in-turn steer to a live runner using ticketed child.steer when available.

    Every steer is ticketed (a synthetic negative ticket when the caller has no message id) so a
    steer accepted right as the turn ends is withdrawn on drain and redelivered instead of lost.
    """
    key = (str(scope_id), str(child_session))
    with _RUNNERS_LOCK:
        rec = _ACTIVE_RUNNERS.get(key)
        if rec is not None and rec.get("exiting"):
            return False
    child = rec.get("agent") if rec else None
    sid_ref = str((rec or {}).get("subagent_id") or subagent_id or "")
    if child is None and sid_ref:
        active_map = _host_seams().child_runner.active_subagents()
        active_lock = _host_seams().child_runner.active_subagents_lock()
        if isinstance(active_map, dict):
            if active_lock is not None:
                with active_lock:
                    reg_rec = active_map.get(sid_ref)
                    child = reg_rec.get("agent") if isinstance(reg_rec, dict) else None
            else:
                reg_rec = active_map.get(sid_ref)
                child = reg_rec.get("agent") if isinstance(reg_rec, dict) else None
    tkt = int(ticket or 0)
    if child is not None and hasattr(child, "steer"):
        if tkt == 0:
            tkt = allocate_wake_ticket()
        ok = False
        ticketed = False
        try:
            ok = bool(child.steer(text, ticket=tkt))
            ticketed = True
        except TypeError:
            with contextlib.suppress(Exception):
                ok = bool(child.steer(text))
        except Exception:
            ok = False
        if ok and ticketed:
            with _RUNNERS_LOCK:
                _IN_FLIGHT_STEERS.setdefault(key, set()).add(tkt)
                txt_map = _IN_FLIGHT_STEER_TEXTS.setdefault(key, {})
                txt_map[tkt] = str(text or "")
                while len(txt_map) > 64:
                    txt_map.pop(next(iter(txt_map)), None)
        return ok
    if sid_ref:
        steer_fn = _host_seams().child_runner.steer_subagent()
        if callable(steer_fn):
            with contextlib.suppress(Exception):
                return bool(steer_fn(sid_ref, text, owner_session_id=None))
    return False


def _is_runner_exiting(scope_id: str, canon_sid: str) -> bool:
    key = (str(scope_id), str(canon_sid))
    with _RUNNERS_LOCK:
        rec = _ACTIVE_RUNNERS.get(key)
        return bool(rec is not None and rec.get("exiting"))


def _is_live_in_runtime(
    scope_id: str,
    canon_sid: str,
    subagent_id: str = "",
) -> tuple[bool, Any]:
    """Check _ACTIVE_RUNNERS, _QUEUED_WAKES, and Hermes _active_subagents before spawning/waking."""
    key = (str(scope_id), str(canon_sid))
    with _RUNNERS_LOCK:
        rec = _ACTIVE_RUNNERS.get(key)
        if rec is not None:
            if rec.get("exiting"):
                return False, None
            return True, rec.get("agent")
        if key in _QUEUED_WAKES:
            return True, None
    if subagent_id:
        active_map = _host_seams().child_runner.active_subagents()
        active_lock = _host_seams().child_runner.active_subagents_lock()
        if isinstance(active_map, dict):
            if active_lock is not None:
                with active_lock:
                    reg_rec = active_map.get(subagent_id)
                    if isinstance(reg_rec, dict):
                        return True, reg_rec.get("agent")
            else:
                reg_rec = active_map.get(subagent_id)
                if isinstance(reg_rec, dict):
                    return True, reg_rec.get("agent")
    return False, None


def drain_steer_tickets_for_session(
    scope_id: str,
    child_session: str,
) -> tuple[list[int], list[int]]:
    """Withdraw pending steer tickets on turn end and mark runner exiting -> (consumed_ids, missed_ids).

    Only positive (board message id) tickets are returned so callers can advance message cursors
    safely. Missed synthetic tickets are redelivered here via a short-delay wake after park.
    """
    key = (str(scope_id), str(child_session))
    _cancel_retire_timer(scope_id, child_session)
    with _RUNNERS_LOCK:
        tickets = sorted(_IN_FLIGHT_STEERS.pop(key, set()))
        steer_texts = _IN_FLIGHT_STEER_TEXTS.pop(key, {})
        redeliver_ctx = _STEER_REDELIVERY_CTX.get(key)
        rec = _ACTIVE_RUNNERS.get(key)
        if rec is not None:
            rec["exiting"] = True
    if not tickets:
        return [], []
    child = rec.get("agent") if rec else None
    consumed: list[int] = []
    missed: list[int] = []
    for t in tickets:
        if child is not None and hasattr(child, "withdraw_steer"):
            try:
                was_missed = bool(child.withdraw_steer(t))
            except Exception:
                was_missed = True
            (missed if was_missed else consumed).append(t)
        else:
            missed.append(t)
    missed_syn_texts = [steer_texts[t] for t in missed if t < 0 and str(steer_texts.get(t) or "").strip()]
    if missed_syn_texts:
        _schedule_missed_steer_redelivery(scope_id, child_session, missed_syn_texts, redeliver_ctx)
    return [t for t in consumed if t > 0], [t for t in missed if t > 0]


def _schedule_missed_steer_redelivery(
    scope_id: str,
    child_session: str,
    texts: list[str],
    redeliver_ctx: tuple[str, Any] | None,
) -> None:
    """Redeliver synthetic-ticket steers that the runner never consumed before its turn ended."""
    key = (str(scope_id), str(child_session))
    root_hint, ctx_ref = redeliver_ctx if redeliver_ctx else ("", None)
    merged: list[str] = []
    for t_txt in texts:
        clean_t = str(t_txt or "").strip()
        if clean_t and clean_t not in merged:
            merged.append(clean_t)
    if not merged:
        return
    body = "\n\n".join(merged[-8:])

    # Persist pending_wake=1 + actual steer body in runtime_kv before arming the short timer
    # so a crash within MISSED_STEER_REDELIVERY_DELAY_S replays the exact steer prompt on restart.
    p_conn = None
    p_close = False
    try:
        db_p = _db_for_scope_or_conn(None, scope_id=scope_id, root_swarm_id=root_hint, session_id=child_session)
        if db_p and os.path.exists(db_p):
            p_conn, p_close = _connect_for_scope(db_p)
            _db_write(
                p_conn,
                lambda: p_conn.execute(
                    "UPDATE roster SET pending_wake = 1 WHERE scope_id = ? AND child_session = ? AND state != 'retired'",
                    (scope_id, child_session),
                ),
            )
            _persist_pending_wake_payload(
                p_conn,
                scope_id,
                child_session,
                wakeup_text=body,
                kind="missed_steer",
                reason="missed_steer_redelivery",
            )
    except Exception as exc:
        logger.debug("missed steer durable persist skipped (%s / %s): %s", scope_id, child_session, exc)
    finally:
        if p_close and p_conn is not None:
            with contextlib.suppress(Exception):
                p_conn.close()

    def _redeliver() -> None:
        with _RUNNERS_LOCK:
            _REDELIVERY_TIMERS.pop(key, None)
        if _SHUTTING_DOWN:
            return
        r_conn = None
        r_close = False
        try:
            db_r = _db_for_scope_or_conn(None, scope_id=scope_id, root_swarm_id=root_hint, session_id=child_session)
            r_conn, r_close = _connect_for_scope(db_r)
            sc_r = _bus.scope_get(r_conn, scope_id) or {}
            if sc_r.get("state") != "open" or sc_r.get("closed_ts"):
                return
            root_r = str(root_hint or sc_r.get("root_swarm_id") or scope_id)
            from . import wake_steer as _ws
            _ws.wake_teammate(
                root_r,
                scope_id,
                child_session,
                body,
                ctx=ctx_ref,
                conn=r_conn,
                reason="missed_steer_redelivery",
                bypass_breaker=True,
                reassign_step=False,
                _exit_race_retry=True,
            )
        except Exception as exc:
            logger.debug("missed steer redelivery failed (%s / %s): %s", scope_id, child_session, exc)
        finally:
            if r_close and r_conn is not None:
                with contextlib.suppress(Exception):
                    r_conn.close()

    tm = threading.Timer(MISSED_STEER_REDELIVERY_DELAY_S, _redeliver)
    tm.daemon = True
    with _RUNNERS_LOCK:
        if _SHUTTING_DOWN:
            return
        prev = _REDELIVERY_TIMERS.pop(key, None)
        _REDELIVERY_TIMERS[key] = tm
    if prev is not None:
        with contextlib.suppress(Exception):
            prev.cancel()
    tm.start()


def mark_launch_started(scope_id: str, child_session: str) -> None:
    """Mark the worker build/launch window so a sweep cannot reclaim a starting member."""
    with _RUNNERS_LOCK:
        _LAUNCHING[(str(scope_id), str(child_session))] = time.monotonic()


def mark_launch_finished(scope_id: str, child_session: str) -> None:
    with _RUNNERS_LOCK:
        _LAUNCHING.pop((str(scope_id), str(child_session)), None)


def launching_sessions(*, max_age_s: float = 600.0) -> set[str]:
    """Sessions currently inside the launch window (bounded so a lost marker expires)."""
    now_m = time.monotonic()
    limit = max(1.0, float(max_age_s or 600.0))
    out: set[str] = set()
    with _RUNNERS_LOCK:
        for (sc, cs), ts in list(_LAUNCHING.items()):
            if (now_m - float(ts or 0.0)) > limit:
                _LAUNCHING.pop((sc, cs), None)
                continue
            if cs:
                out.add(str(cs))
    return out


def current_run_token() -> int:
    """Run generation of the child turn executing in this thread (0 outside a turn)."""
    try:
        return int(RUN_TOKEN_CTX.get() or 0)
    except Exception:
        return 0


def get_active_run_token(scope_id: str, child_session: str) -> int:
    """Run generation currently registered for (scope, session); 0 when not not running."""
    with _RUNNERS_LOCK:
        rec = _ACTIVE_RUNNERS.get((str(scope_id), str(child_session)))
        return int((rec or {}).get("run_token") or 0)


def stamp_step_run_generation(
    conn: Any,
    scope_id: str,
    child_session: str,
    run_token: int,
    *,
    tip_session_id: str = "",
    force: bool = False,
) -> list[int]:
    """Bind the steps a run now owns to that run generation (R-08 / GEN8-01 submit fence).

    Alias-aware (covers both ``child_session`` and ``tip_session_id``), stamps all non-terminal
    step statuses (``pending``, ``active``, ``waiting``, ``blocked``, ``failed``), and maintains
    a monotonic per-step ``owner_epoch`` incremented only on real ownership changes.
    """
    sid = str(scope_id or "")
    cs = str(child_session or "")
    tip = str(tip_session_id or "")
    tok = int(run_token or 0)
    if not (sid and (cs or tip) and tok > 0):
        return []
    try:
        boot = str(getattr(_bus, "BOOT_EPOCH_ID", "") or "")
    except Exception:
        boot = ""

    def _op() -> list[int]:
        alias_ids: set[str] = {x for x in (cs, tip) if x}
        with contextlib.suppress(Exception):
            m_row = conn.execute(
                "SELECT child_session, tip_session_id FROM roster WHERE scope_id=? AND (child_session=? OR tip_session_id=?) LIMIT 1",
                (sid, cs or tip, cs or tip),
            ).fetchone()
            if m_row is not None:
                for col in ("child_session", "tip_session_id"):
                    val = str(m_row[col] or "").strip()
                    if val:
                        alias_ids.add(val)
        ordered_aliases = sorted(alias_ids)
        ph = ",".join("?" for _ in ordered_aliases)
        rows = conn.execute(
            f"SELECT step_id, child_session, work_packet_json FROM steps WHERE scope_id=? AND child_session IN ({ph})"
            " AND status IN ('pending', 'active', 'waiting', 'blocked', 'failed')",
            (sid, *ordered_aliases),
        ).fetchall()
        stamped: list[int] = []
        now_ts = time.time()
        for row in rows:
            try:
                pkt = _bus._parse_meta(row["work_packet_json"])
            except Exception:
                pkt = {}
            if not isinstance(pkt, dict):
                pkt = {}
            prev_owner = str(pkt.get("owner_run_session") or "")
            cur_tok = int(pkt.get(RUN_TOKEN_KEY) or 0)
            prev_epoch = int(pkt.get("owner_epoch") or 0)
            new_owner = cs or str(row["child_session"] or "")
            same_owner = bool(prev_owner and (prev_owner in alias_ids))
            if not force and same_owner and cur_tok > tok:
                # Never regress an active same-owner token to an older value.
                continue
            if not same_owner or prev_epoch <= 0:
                pkt["owner_epoch"] = prev_epoch + 1
            pkt["owner_run_session"] = new_owner
            pkt[RUN_TOKEN_KEY] = tok
            pkt["owner_run_pid"] = os.getpid()
            pkt["owner_run_boot"] = boot
            pkt["owner_run_ts"] = now_ts
            conn.execute(
                "UPDATE steps SET work_packet_json=? WHERE scope_id=? AND step_id=?",
                (json.dumps(pkt, ensure_ascii=False), sid, int(row["step_id"])),
            )
            stamped.append(int(row["step_id"]))
        return stamped

    return list(_bus._run_immediate(conn, _op) or [])


def scope_cancel_report(scope_id: str) -> dict[str, Any]:
    """Last enforcement outcome for a scope cancel/close (see ``cancel_scope_runners``)."""
    with _RUNNERS_LOCK:
        return dict(_CANCEL_REPORTS.get(str(scope_id or "")) or {})


def clear_scope_cancel_report(scope_id: str) -> None:
    with _RUNNERS_LOCK:
        _CANCEL_REPORTS.pop(str(scope_id or ""), None)


def lane_cancel_status(scope_id: str) -> dict[str, Any]:
    """Whether any lane process or runner is still alive for ``scope_id``.

    Callers that delete worktrees must treat ``safe_to_delete=False`` as "retain the
    worktree": an external process is still writing files for that lane.
    """
    report = scope_cancel_report(scope_id)
    with _RUNNERS_LOCK:
        runners = sorted(
            {cs for (sc, cs) in _ACTIVE_RUNNERS if sc == str(scope_id or "")}
        )
    procs = _proc_tree.lane_process_pids(scope_id)
    # A lane process that escaped the PID tree (setsid/double-fork) is invisible to the registry
    # but still writes into the lane's worktree: deleting it under that process is the race this
    # reports. The scan is bounded (/proc, own uid, marker match only).
    orphans = _proc_tree.lane_orphan_pids(scope_id) if scope_id else []
    survivors = [
        int(d.get("pid") or 0)
        for d in (report.get("kill") or {}).get("details") or []
        if d.get("survivors")
    ]
    return {
        "scope_id": str(scope_id or ""),
        "active_runners": runners,
        "lane_pids": {f"{k[0]}/{k[1]}": v for k, v in procs.items()},
        "orphan_pids": orphans,
        "kill_survivors": survivors,
        # TOOL-09: lanes whose cancelled thread was detached. Reported (not enforced): the thread
        # is blocked in I/O and no longer owned by the swarm, and close must not wait on it.
        "abandoned_threads": sorted(k for k in abandoned_threads() if k.startswith(f"{scope_id}/")),
        "safe_to_delete": not runners and not procs and not survivors and not orphans,
        "report": report,
    }


def _interrupt_live_runner(
    rec: dict[str, Any],
    reason: str,
    *,
    kill_tree: bool = False,
    grace_s: float = 0.0,
) -> dict[str, Any]:
    ev = rec.get("cancel_event")
    if ev is not None:
        ev.set()
    if not float(rec.get("cancel_requested_ts") or 0.0):
        rec["cancel_requested_ts"] = time.time()
    agent = rec.get("agent")
    sub_id = str(rec.get("subagent_id") or "")
    if agent is not None:
        hard_int = _host_seams().child_runner.request_hard_interrupt()
        if callable(hard_int):
            with contextlib.suppress(Exception):
                hard_int(agent, reason, tool_reason=reason)
    if sub_id:
        int_sub = _host_seams().child_runner.interrupt_subagent()
        if callable(int_sub):
            with contextlib.suppress(Exception):
                int_sub(sub_id)
    out: dict[str, Any] = {"cooperative": True, "reason": str(reason or "")[:120]}
    # R-07: the enforced half. Cooperative flags cannot stop a child inside a long tool,
    # so once the run is still registered after the grace period the lane's OS processes
    # are terminated as a tree (taskkill /T on Windows, process group + SIGKILL on POSIX).
    if kill_tree:
        taskkill_res: dict[str, Any] = {}
        unregistered = bool(rec.get("unregistered"))
        if not unregistered and float(grace_s or 0.0) > 0.0:
            deadline = time.monotonic() + min(float(grace_s), 30.0)
            while time.monotonic() < deadline:
                if _SHUTTING_DOWN or bool(rec.get("exiting")):
                    break
                time.sleep(0.05)
        scope_id = str(rec.get("scope_id") or "")
        session_id = str(rec.get("child_session") or "")
        if scope_id:
            taskkill_res = _proc_tree.kill_lane_processes(
                scope_id,
                (session_id,) if session_id else (),
                grace_s=0.0,
                reason=reason,
            )
        rec["kill_requested"] = True
        rec["killed"] = int(taskkill_res.get("killed") or 0)
        out["kill"] = taskkill_res
    return out


def _flush_partial_stream_estimates(rec: dict[str, Any], child_session: str, *, reason: str = "cancelled") -> None:
    """OBS-04: flush the partial token estimate of a cancelled/rotated streamed turn.

    The live stream store keys text by the *tip* session (the running agent's session), while the
    runner record still names the lane's child session, so both are flushed. Bookkeeping only:
    never raises, never blocks the cancel.
    """
    flush = getattr(_event_hub, "stream_flush_partial_estimates", None)
    if not callable(flush):
        return
    ag = rec.get("agent") if isinstance(rec, dict) else None
    tip = str(getattr(ag, "session_id", "") or "").strip() if ag is not None else ""
    for sid in dict.fromkeys(x for x in (str(child_session or "").strip(), tip, str((rec or {}).get("child_session") or "").strip()) if x):
        with contextlib.suppress(Exception):
            flush(sid, reason=reason)


def cancel_active_runner(
    scope_id: str,
    child_session: str,
    reason: str = "cancelled",
    *,
    kill_tree: bool = False,
    grace_s: float = 0.0,
    detach_stuck_s: float = HUNG_THREAD_DETACH_S,
) -> bool:
    """Cancel any queued wake, cooldown timer, or running child agent for (scope_id, child_session)."""
    key = (str(scope_id), str(child_session))
    signalled = False
    _cancel_cooldown_timer(scope_id, child_session)
    with _RUNNERS_LOCK:
        if key in _QUEUED_WAKES:
            _QUEUED_WAKES.pop(key, None)
            _QUEUED_WAKE_TEXTS.pop(key, None)
            signalled = True
        rec = _ACTIVE_RUNNERS.get(key)
    if rec:
        signalled = True
        rec.setdefault("scope_id", str(scope_id))
        rec.setdefault("child_session", str(child_session))
        tok = int(rec.get("run_token") or 0)
        # OBS-04: whatever the cancelled turn had streamed so far is still real spend; flush the
        # partial estimate now so the board/telemetry do not show a turn that cost nothing.
        _flush_partial_stream_estimates(rec, child_session, reason="cancelled")
        _interrupt_live_runner(rec, reason, kill_tree=kill_tree, grace_s=grace_s)
        # TOOL-09: a cooperative cancel cannot unwedge a thread blocked in C/HTTP I/O. If this
        # turn's thread is still registered after the grace window it is detached, so the slot
        # and roster row come back and close/retry is not held hostage by a dead turn.
        if detach_stuck_s is not None and float(detach_stuck_s) >= 0.0:
            _schedule_stuck_thread_detach(
                scope_id, child_session, run_token=tok, delay_s=float(detach_stuck_s)
            )
    _notify_sync_wait(str(scope_id or ""), reason="cancel")
    return signalled


def cancel_scope_runners(
    scope_id: str,
    reason: str = "scope_closed",
    *,
    mark_intentional: str = "",
    drain_s: float = 0.0,
    exclude_session: str = "",
    exclude_sessions: list[str] | tuple[str, ...] | set[str] = (),
    kill_tree: bool = True,
    kill_grace_s: float = 1.5,
    release_claims: bool = True,
) -> int:
    """Cancel all queued/cooldown/active runners belonging to scope_id, excluding optional caller sessions."""
    _cancel_scope_cooldown_timers(scope_id)
    _cancel_scope_retire_timers(scope_id)
    excluded: set[str] = {str(x).strip() for x in (exclude_session, *exclude_sessions) if str(x or "").strip()}
    with _RUNNERS_LOCK:
        for rk in [k for k in _RECENT_WAKE_DISPATCH if k[0] == scope_id]:
            _RECENT_WAKE_DISPATCH.pop(rk, None)
        for tk in [k for k in _REDELIVERY_TIMERS if k[0] == scope_id and k[1] not in excluded]:
            tm_r = _REDELIVERY_TIMERS.pop(tk, None)
            if tm_r is not None:
                with contextlib.suppress(Exception):
                    tm_r.cancel()
        launching_keys = {k for k in _LAUNCHING if k[0] == scope_id and k[1] not in excluded}
        raw_keys = (
            {k for k in _ACTIVE_RUNNERS if k[0] == scope_id}
            | {k for k in _QUEUED_WAKES if k[0] == scope_id}
            | launching_keys
        )
        keys: set[tuple[str, str]] = set()
        for sc, cs in raw_keys:
            rec = _ACTIVE_RUNNERS.get((sc, cs)) or {}
            ag = rec.get("agent")
            tip = str(getattr(ag, "session_id", "") or "") if ag is not None else ""
            if cs in excluded or (tip and tip in excluded):
                continue
            keys.add((sc, cs))
            if mark_intentional:
                norm_intent = _normalize_intentional_action(mark_intentional)
                _INTENTIONAL_CANCELS[(str(sc), str(cs))] = norm_intent
                if tip and tip != cs:
                    _INTENTIONAL_CANCELS[(str(sc), tip)] = norm_intent
    if mark_intentional:
        sc_conn = None
        sc_close = False
        try:
            sc_conn, sc_close = _connect_for_scope(_db_for_scope_or_conn(scope_id=scope_id))
            for r in _bus.roster_list(sc_conn, scope_id):
                rcs = str(r.get("child_session") or "")
                rtip = str(r.get("tip_session_id") or "")
                if rcs in excluded or (rtip and rtip in excluded):
                    continue
                if str(r.get("state") or "") != "retired":
                    mark_intentional_cancel(
                        scope_id,
                        rcs,
                        mark_intentional,
                        tip_session_id=rtip,
                    )
        except Exception as exc:
            logger.debug("mark_intentional_cancel failed for scope %s: %s", scope_id, exc)
        finally:
            if sc_close and sc_conn is not None:
                with contextlib.suppress(Exception):
                    sc_conn.close()
    count = 0
    for sc, cs in keys:
        if cancel_active_runner(sc, cs, reason=reason):
            count += 1
    if drain_s > 0 and keys:
        deadline = time.monotonic() + min(float(drain_s), 10.0)
        while time.monotonic() < deadline:
            with _RUNNERS_LOCK:
                still_running = any(k in _ACTIVE_RUNNERS for k in keys)
            if not still_running:
                break
            time.sleep(0.05)
    # R-07: the cooperative drain is advisory. When a runner is still registered past the
    # drain (a child inside a long tool), enforce the boundary: kill the lane's process
    # tree and record a durable report so close/cancel never deletes a live worktree.
    kill_report: dict[str, Any] = {}
    with _RUNNERS_LOCK:
        still_registered = sorted({cs for (sc, cs) in _ACTIVE_RUNNERS if sc == str(scope_id)})
    # TOOL-09: any *previously* cancelled turn whose thread is provably still wedged is detached
    # here, so this close/cancel is not blocked by a thread we already stopped waiting for.
    stuck_report = detach_stuck_runner_threads(scope_id, stuck_s=HUNG_THREAD_DETACH_S)
    if kill_tree:
        kill_report = _proc_tree.kill_lane_processes(
            scope_id,
            tuple({cs for (_sc, cs) in keys}),
            grace_s=max(0.0, float(kill_grace_s)),
            reason=reason,
        )
    # TOOL-06: reaping runs before the ports are handed back, and is independent of the process-tree
    # kill above because a dev server is often detached from the turn that started it (or from a
    # previous turn whose tree is already gone).
    dev_report: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        dev_report = reap_scope_dev_servers(
            scope_id, lane_keys=sorted({cs for (_sc, cs) in keys} | set(still_registered))
        )
    with _RUNNERS_LOCK:
        _CANCEL_REPORTS[str(scope_id)] = {
            "ts": time.time(),
            "reason": str(reason or "")[:120],
            "cancelled": int(count),
            "still_registered": still_registered,
            "cancelled_while_running": bool(still_registered),
            "kill": kill_report,
            "dev_servers": dev_report,
            "enforced": bool(kill_tree),
            "abandoned": list(stuck_report.get("detached") or []),
        }
    if still_registered:
        if float(drain_s or 0.0) > 0.0:
            logger.warning(
                "cancel_scope_runners: %d runner(s) still registered in %s after %.1fs drain (%s)",
                len(still_registered), scope_id, float(drain_s or 0.0), reason,
            )
        else:
            logger.debug(
                "cancel_scope_runners: %d runner(s) still exiting in %s after immediate signal (%s)",
                len(still_registered), scope_id, reason,
            )
    # A stopped lane must not keep holding path leases: even when active/queued `keys` is empty,
    # sweep all non-excluded scope sessions so parked members never keep stale claims locked.
    if release_claims:
        rc_conn = None
        rc_close = False
        try:
            rc_conn, rc_close = _connect_for_scope(_db_for_scope_or_conn(scope_id=scope_id))
            target_sessions = {(sc, cs) for sc, cs in keys}
            with contextlib.suppress(Exception):
                for m in _bus.roster_list(rc_conn, scope_id):
                    mcs = str(m.get("child_session") or "").strip()
                    mtip = str(m.get("tip_session_id") or "").strip()
                    if not mcs or mcs in excluded or (mtip and mtip in excluded):
                        continue
                    target_sessions.add((str(scope_id), mcs))
            for sc, cs in target_sessions:
                with contextlib.suppress(Exception):
                    _bus.claim_release_all_for_session(rc_conn, sc, cs)
        except Exception as exc:
            logger.debug("cancel claim release skipped for %s: %s", scope_id, exc)
        finally:
            if rc_close and rc_conn is not None:
                with contextlib.suppress(Exception):
                    rc_conn.close()
    _notify_sync_wait(str(scope_id or ""), reason="cancel")
    return count


def _silence_scope_runtime(
    scope_id: str,
    *,
    conn: Any = None,
    session_ids: list[str] | tuple[str, ...] = (),
    scope_ids: list[str] | tuple[str, ...] = (),
    exclude_session: str = "",
    exclude_sessions: list[str] | tuple[str, ...] | set[str] = (),
) -> dict[str, int]:
    """Silence all runtime runners, timers, deferred wakes, and RAM budgets for a closed/cancelled scope."""
    sid = str(scope_id or "").strip()
    if not sid:
        return {"runners_cancelled": 0, "timers_cancelled": 0, "budgets_purged": 0}
    excluded: set[str] = {str(x).strip() for x in (exclude_session, *exclude_sessions) if str(x or "").strip()}
    target_scopes: list[str] = list(dict.fromkeys([sid, *(str(s).strip() for s in scope_ids if str(s or "").strip())]))
    all_sids: set[str] = {str(s).strip() for s in session_ids if str(s or "").strip()} - excluded
    c = conn
    close_local_c = False
    if c is None:
        with contextlib.suppress(Exception):
            c, close_local_c = _connect_for_scope(_db_for_scope_or_conn(scope_id=sid))
    try:
        if c is not None:
            with contextlib.suppress(Exception):
                desc = c.execute(
                    "SELECT scope_id FROM scopes WHERE parent_scope_id = ? OR root_swarm_id = ?",
                    (sid, sid),
                ).fetchall()
                for row in desc:
                    dsid = str(row["scope_id"] or "").strip()
                    if dsid and dsid not in target_scopes:
                        target_scopes.append(dsid)
            for sc_i in target_scopes:
                with contextlib.suppress(Exception):
                    for m in _bus.roster_list(c, sc_i):
                        m_ids = {str(m.get(k) or "").strip() for k in ("child_session", "tip_session_id") if str(m.get(k) or "").strip()}
                        if m_ids & excluded:
                            continue
                        all_sids.update(m_ids)
    finally:
        if close_local_c and c is not None:
            with contextlib.suppress(Exception):
                c.close()
    runners_cancelled = 0
    for sc_i in target_scopes:
        runners_cancelled += cancel_scope_runners(
            sc_i,
            reason="scope_silenced",
            mark_intentional="cancel",
            exclude_session=exclude_session,
            exclude_sessions=excluded,
            kill_tree=True,
        )
        _cancel_scope_cooldown_timers(sc_i)
        _cancel_scope_retire_timers(sc_i)
        _cancel_scope_aux_timers(sc_i)
        clear_abandoned_threads(sc_i)
        with contextlib.suppress(Exception):
            from .state import evict_scope_semaphore

            evict_scope_semaphore(sc_i)
        with contextlib.suppress(Exception):
            from .shared_context import reset_scout_cache

            reset_scout_cache(sc_i)
        with contextlib.suppress(Exception):
            _proc_tree.forget_scope_scratch(sc_i)
        with contextlib.suppress(Exception):
            from .spawn import cancel_prewarm_for_scope

            cancel_prewarm_for_scope(sc_i)

    with _RUNNERS_LOCK:
        for sc_i in target_scopes:
            for k in [k for k in _QUEUED_WAKES if k[0] == sc_i and k[1] not in excluded]:
                _QUEUED_WAKES.pop(k, None)
                _QUEUED_WAKE_TEXTS.pop(k, None)
            for k in [k for k in _IN_FLIGHT_STEERS if k[0] == sc_i and k[1] not in excluded]:
                _IN_FLIGHT_STEERS.pop(k, None)
            for k in [k for k in _IN_FLIGHT_STEER_TEXTS if k[0] == sc_i and k[1] not in excluded]:
                _IN_FLIGHT_STEER_TEXTS.pop(k, None)
                _STEER_REDELIVERY_CTX.pop(k, None)
            for k in [k for k in _REDELIVERY_TIMERS if k[0] == sc_i and k[1] not in excluded]:
                tm_r = _REDELIVERY_TIMERS.pop(k, None)
                if tm_r is not None:
                    with contextlib.suppress(Exception):
                        tm_r.cancel()
    with _OWNER_NOTICE_LOCK:
        for sc_i in target_scopes:
            for k in [k for k in _RECENT_OWNER_NOTICES if k[0] == sc_i]:
                _RECENT_OWNER_NOTICES.pop(k, None)

    timers_cancelled = 0
    if all_sids:
        for mod_name in (_PLUGIN_PKG or "", "hermes_swarm", "packages.plugin", "plugin"):
            if not mod_name:
                continue
            pkg = sys.modules.get(mod_name)
            fn = getattr(pkg, "cancel_settled_timers_for_sessions", None) if pkg is not None else None
            if callable(fn):
                with contextlib.suppress(Exception):
                    timers_cancelled = int(fn(all_sids) or 0)
                break
        for mem_sid in all_sids:
            with contextlib.suppress(Exception):
                _event_hub.stream_settle(mem_sid, reason="scope_silenced")

    budgets_purged = 0
    for sc_i in target_scopes:
        for mod_name in (f"{_PLUGIN_PKG}.watchdog" if _PLUGIN_PKG else "", "watchdog", "packages.plugin.watchdog", "plugin.watchdog"):
            if not mod_name:
                continue
            wd_mod = sys.modules.get(mod_name)
            p_fn = getattr(wd_mod, "purge_scope_budgets", None) if wd_mod is not None else None
            if callable(p_fn):
                with contextlib.suppress(Exception):
                    budgets_purged += int(p_fn(sc_i) or 0)
                break
    return {
        "runners_cancelled": runners_cancelled,
        "timers_cancelled": timers_cancelled,
        "budgets_purged": budgets_purged,
    }


def _ensure_watchdog_started(ctx: Any) -> None:
    if ctx is None or _SHUTTING_DOWN:
        return
    try:
        _watchdog = _load_plugin_sibling("watchdog", required=False)
        fn = getattr(_watchdog, "ensure_started", None)
        if callable(fn):
            fn(ctx)
    except Exception as exc:
        logger.debug("watchdog.ensure_started skipped: %s", exc)


def _stop_watchdog(timeout_s: float = 2.0) -> None:
    try:
        _watchdog = _load_plugin_sibling("watchdog", required=False)
        fn = getattr(_watchdog, "stop", None)
        if callable(fn):
            fn(timeout_s=timeout_s)
    except Exception as exc:
        logger.debug("watchdog.stop skipped: %s", exc)


def get_runtime_liveness_snapshot() -> dict[str, set[Any]]:
    """Return thread-safe copies of live runner/wake/cooldown/registry sets for watchdog."""
    with _RUNNERS_LOCK:
        active_runners = set(_ACTIVE_RUNNERS.keys())
        queued_wakes = set(_QUEUED_WAKES.keys())
        active_sessions: set[str] = set()
        for (_sc, cs), rec in _ACTIVE_RUNNERS.items():
            if cs:
                active_sessions.add(str(cs))
            ag = rec.get("agent") if isinstance(rec, dict) else None
            ag_sid = str(getattr(ag, "session_id", "") or "") if ag is not None else ""
            if ag_sid:
                active_sessions.add(ag_sid)
    with _COOLDOWN_LOCK:
        cooldown_timers = set(_COOLDOWN_TIMERS.keys())
    # R-04 sub-case: the child build/persisted-history load happens after the queued wake is
    # popped and before register_active_child, leaving tens of seconds with no liveness mark.
    launching = launching_sessions()

    subagent_registry_active: set[str] = set()
    active_map = _host_seams().child_runner.active_subagents()
    active_lock = _host_seams().child_runner.active_subagents_lock()
    if isinstance(active_map, dict):
        try:
            if active_lock is not None:
                with active_lock:
                    subagent_registry_active = {str(k) for k in active_map.keys() if k}
            else:
                subagent_registry_active = {str(k) for k in active_map.keys() if k}
        except Exception:
            subagent_registry_active = set()

    return {
        "active_runners": active_runners,
        "active_sessions": active_sessions,
        "queued_wakes": queued_wakes,
        "cooldown_timers": cooldown_timers,
        "subagent_registry_active": subagent_registry_active,
        "launching": launching,
        # TOOL-09 runtime health: lanes whose cancelled thread we stopped waiting for. They are
        # *not* live, so a board/watchdog sweep must not treat them as running work.
        "abandoned_threads": set(abandoned_threads().keys()),
    }


def shutdown_runtime() -> None:
    """Idempotent teardown: stop watchdog, cancel timers, abort wakes, interrupt runners, shutdown pool."""
    # Mutates _SHUTTING_DOWN / _PLUGIN_EXECUTOR via state.set_scalar
    _stop_watchdog(timeout_s=2.0)
    _cancel_all_cooldown_timers()
    _cancel_all_retire_timers()
    with contextlib.suppress(Exception):
        _event_hub.EVENT_HUB.shutdown()
    with _EXECUTOR_LOCK:
        set_scalar("_SHUTTING_DOWN", True)
        executor = _PLUGIN_EXECUTOR
        set_scalar("_PLUGIN_EXECUTOR", None)
    with _RUNNERS_LOCK:
        _QUEUED_WAKES.clear()
        _QUEUED_WAKE_TEXTS.clear()
        _IN_FLIGHT_STEER_TEXTS.clear()
        _STEER_REDELIVERY_CTX.clear()
        redelivery_timers = list(_REDELIVERY_TIMERS.values())
        _REDELIVERY_TIMERS.clear()
        active_items = list(_ACTIVE_RUNNERS.items())
    for tm_rd in redelivery_timers:
        with contextlib.suppress(Exception):
            tm_rd.cancel()
    for (_sc, _cs), rec in active_items:
        rec.setdefault("scope_id", str(_sc))
        rec.setdefault("child_session", str(_cs))
        _interrupt_live_runner(rec, "shutdown", kill_tree=True, grace_s=0.0)
    # R-07: terminate every lane process tree still registered (nothing may outlive the
    # gateway and keep writing files into a worktree nobody owns any more).
    with contextlib.suppress(Exception):
        shutdown_kill = _proc_tree.kill_lane_processes("", (), grace_s=1.0, reason="shutdown")
        if int(shutdown_kill.get("killed") or 0):
            logger.info("shutdown killed %s lane process tree(s)", shutdown_kill.get("killed"))
    # OS-05b: the tree kill cannot see a lane child that escaped its launcher (setsid/double-fork).
    # Shutdown sweeps every scope that still has lane state so nothing outlives the gateway.
    for sc_shutdown in _proc_tree.lane_known_scopes():
        with contextlib.suppress(Exception):
            swept = _proc_tree.sweep_lane_processes(sc_shutdown, (), reason="shutdown", grace_s=0.0)
            if int(swept.get("killed") or 0):
                logger.info("shutdown swept %s detached lane process(es) in %s", swept.get("killed"), sc_shutdown)
    if executor is not None:
        with contextlib.suppress(Exception):
            executor.shutdown(wait=False, cancel_futures=True)
    _AIMD_HYDRATED_DBS.clear()
    with _PAIR_BOUNCE_LOCK:
        _PAIR_BOUNCE_HYDRATED_SCOPES.clear()
    signal_board_event()
