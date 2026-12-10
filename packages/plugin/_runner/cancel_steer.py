"""Executor lifecycle, active child registry, steer/redelivery, cancellation & shutdown."""

from __future__ import annotations

import contextlib
import os
import sys
import threading
import time
from typing import Any

from .state import (
    MISSED_STEER_REDELIVERY_DELAY_S,
    _ACTIVE_RUNNERS,
    _AIMD_HYDRATED_DBS,
    _COOLDOWN_LOCK,
    _COOLDOWN_TIMERS,
    _EXECUTOR_LOCK,
    _INTENTIONAL_CANCELS,
    _IN_FLIGHT_STEERS,
    _IN_FLIGHT_STEER_TEXTS,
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
from .runtime_kv import _persist_pending_wake_payload
from .hermes_bridge import _get_pool_cls, _lazy_hermes_attr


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
            pool_cls = _get_pool_cls()
            set_scalar("_PLUGIN_EXECUTOR_CAP", want_workers)
            try:
                _pool = pool_cls(max_workers=want_workers, thread_name_prefix="hermes-swarm")
            except TypeError:
                _pool = pool_cls(max_workers=want_workers)
            set_scalar("_PLUGIN_EXECUTOR", _pool)
        else:
            cur_max = int(getattr(_PLUGIN_EXECUTOR, "_max_workers", _PLUGIN_EXECUTOR_CAP) or 0)
            if want_workers > cur_max:
                with contextlib.suppress(Exception):
                    _PLUGIN_EXECUTOR._max_workers = want_workers
                    set_scalar("_PLUGIN_EXECUTOR_CAP", want_workers)
        return _PLUGIN_EXECUTOR


def reset_runtime_for_start() -> None:
    """Clear teardown flag when plugin registers or reloads."""
    with _EXECUTOR_LOCK:
        set_scalar("_SHUTTING_DOWN", False)
    with _SCOPE_DB_PATHS_LOCK:
        _SCOPE_DB_PATHS.clear()
    _AIMD_HYDRATED_DBS.clear()
    with _PAIR_BOUNCE_LOCK:
        _PAIR_BOUNCE_HYDRATED_SCOPES.clear()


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
) -> int:
    """Register a live running child AIAgent for ticketed steer and hard interrupt."""
    tok = int(run_token) if run_token is not None else next(_WAKE_TOKEN_SEQ)
    key = (str(scope_id), str(child_session))
    with _RUNNERS_LOCK:
        _INTENTIONAL_CANCELS.pop(key, None)
        _ACTIVE_RUNNERS[key] = {
            "agent": child_agent,
            "subagent_id": str(subagent_id or ""),
            "cancel_event": threading.Event(),
            "run_token": tok,
            "exiting": False,
        }
        _IN_FLIGHT_STEERS.setdefault(key, set())
    return tok


def unregister_active_child(
    scope_id: str,
    child_session: str,
    *,
    run_token: int | None = None,
) -> None:
    """Remove active child entry only if run_token matches (prevents ABA overwrite)."""
    key = (str(scope_id), str(child_session))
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
        active_map = _lazy_hermes_attr("agent.subagents.registry", "_active_subagents")
        active_lock = _lazy_hermes_attr("agent.subagents.registry", "_active_subagents_lock")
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
        steer_fn = _lazy_hermes_attr("agent.subagents.registry", "steer_subagent")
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
        active_map = _lazy_hermes_attr("agent.subagents.registry", "_active_subagents")
        active_lock = _lazy_hermes_attr("agent.subagents.registry", "_active_subagents_lock")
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


def _interrupt_live_runner(rec: dict[str, Any], reason: str) -> None:
    ev = rec.get("cancel_event")
    if ev is not None:
        ev.set()
    agent = rec.get("agent")
    sub_id = str(rec.get("subagent_id") or "")
    if agent is not None:
        hard_int = _lazy_hermes_attr("agent.interrupt_control", "request_hard_interrupt")
        if callable(hard_int):
            with contextlib.suppress(Exception):
                hard_int(agent, reason, tool_reason=reason)
    if sub_id:
        int_sub = _lazy_hermes_attr("agent.subagents.registry", "interrupt_subagent")
        if callable(int_sub):
            with contextlib.suppress(Exception):
                int_sub(sub_id)


def cancel_active_runner(
    scope_id: str,
    child_session: str,
    reason: str = "cancelled",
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
        _interrupt_live_runner(rec, reason)
    return signalled


def cancel_scope_runners(
    scope_id: str,
    reason: str = "scope_closed",
    *,
    mark_intentional: str = "",
    drain_s: float = 0.0,
    exclude_session: str = "",
    exclude_sessions: list[str] | tuple[str, ...] | set[str] = (),
) -> int:
    """Cancel all queued/cooldown/active runners belonging to scope_id, excluding optional caller sessions."""
    _cancel_scope_cooldown_timers(scope_id)
    _cancel_scope_retire_timers(scope_id)
    excluded: set[str] = {str(x).strip() for x in (exclude_session, *exclude_sessions) if str(x or "").strip()}
    with _RUNNERS_LOCK:
        for rk in [k for k in _RECENT_WAKE_DISPATCH if k[0] == scope_id]:
            _RECENT_WAKE_DISPATCH.pop(rk, None)
        raw_keys = {k for k in _ACTIVE_RUNNERS if k[0] == scope_id} | {k for k in _QUEUED_WAKES if k[0] == scope_id}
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
        deadline = time.monotonic() + min(float(drain_s), 2.0)
        while time.monotonic() < deadline:
            with _RUNNERS_LOCK:
                still_running = any(k in _ACTIVE_RUNNERS for k in keys)
            if not still_running:
                break
            time.sleep(0.05)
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
        )
        _cancel_scope_cooldown_timers(sc_i)
        _cancel_scope_retire_timers(sc_i)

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

    subagent_registry_active: set[str] = set()
    active_map = _lazy_hermes_attr("agent.subagents.registry", "_active_subagents")
    active_lock = _lazy_hermes_attr("agent.subagents.registry", "_active_subagents_lock")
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
        _interrupt_live_runner(rec, "shutdown")
    if executor is not None:
        with contextlib.suppress(Exception):
            executor.shutdown(wait=False, cancel_futures=True)
    _AIMD_HYDRATED_DBS.clear()
    with _PAIR_BOUNCE_LOCK:
        _PAIR_BOUNCE_HYDRATED_SCOPES.clear()
    signal_board_event()
