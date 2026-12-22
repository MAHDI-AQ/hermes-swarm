"""Watchdog nudges: bounded nudge ladder, human-mute ceiling, and escalation routing/text."""
from __future__ import annotations

import contextlib
import inspect
import os
import sqlite3
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from . import state as _state


def _emit_hub_event(
    scope_id: str,
    root_swarm_id: str,
    session_id: str,
    action: dict[str, Any],
    *,
    root_owner_session: str = "",
) -> None:
    try:
        eh = _state._event_hub()
        hub = getattr(eh, "EVENT_HUB", None) if eh is not None else None
        if hub is not None and callable(getattr(hub, "publish", None)):
            pub_kw: dict[str, Any] = {
                "root_swarm_id": str(root_swarm_id or scope_id),
                "scope_id": str(scope_id),
                "session_id": str(session_id or ""),
                "payload": dict(action),
            }
            if root_owner_session:
                with contextlib.suppress(Exception):
                    if "root_owner_session" in inspect.signature(hub.publish).parameters:
                        pub_kw["root_owner_session"] = str(root_owner_session)
            hub.publish("watchdog.action", **pub_kw)
    except Exception as exc:
        _state._log.debug("watchdog event publish skipped: %s", exc)


def _active_coordinator(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    exclude: set[str] | tuple[str, ...] = (),
    rt: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    excl = {str(x) for x in exclude if x}
    for r in conn.execute(
        "SELECT * FROM roster WHERE scope_id=? AND state NOT IN ('retired', 'spawning', 'error')"
        " AND lower(role_profile) IN ('coordinator', 'lead') ORDER BY started_ts ASC",
        (scope_id,),
    ).fetchall():
        d = dict(r)
        cs = str(d.get("child_session") or "")
        if cs and cs not in excl:
            return d
    return None


def _parent_coordinator_or_owner(
    conn: sqlite3.Connection,
    scope: dict[str, Any],
    *,
    exclude: set[str] | tuple[str, ...] = (),
) -> tuple[str, str, str]:
    """Walk ancestor scopes returning (session_id, target_scope_id, level_label) for the first non-retired coordinator or owner."""
    b = _state._bus()
    excl = {str(x) for x in exclude if x}
    seen = {str(scope["scope_id"])}
    pid = scope.get("parent_scope_id")
    while pid and str(pid) not in seen:
        seen.add(str(pid))
        psc = b.scope_get(conn, str(pid))
        if psc is None:
            break
        if int(psc.get("depth") or 0) <= 0:
            p_own = str(psc.get("owner_session") or "")
            if p_own and p_own not in excl:
                return p_own, str(psc["scope_id"]), "primary"
            break
        p_coord = _active_coordinator(conn, str(psc["scope_id"]), exclude=excl)
        if p_coord is not None:
            return str(p_coord["child_session"]), str(psc["scope_id"]), "parent_coordinator"
        p_own = str(psc.get("owner_session") or "")
        if p_own and p_own not in excl:
            pm = b.member_row(conn, str(psc["scope_id"]), p_own)
            if pm is None or pm.get("state") != "retired":
                return p_own, str(psc["scope_id"]), "parent_coordinator"
        pid = psc.get("parent_scope_id")
    return "", "", ""


def _resolve_unsticker_target(
    conn: sqlite3.Connection,
    scope: dict[str, Any],
    root_scope: dict[str, Any],
    *,
    exclude: set[str] | tuple[str, ...] = (),
) -> tuple[str, str, str]:
    """Pick the ONE highest-leverage non-retired unsticker: active coordinator -> parent coord -> primary owner."""
    sid = str(scope["scope_id"])
    excl = {str(x) for x in exclude if x}
    coord = _active_coordinator(conn, sid, exclude=excl)
    if coord is not None:
        return str(coord["child_session"]), sid, "coordinator"
    p_sid, p_scope, p_tier = _parent_coordinator_or_owner(conn, scope, exclude=excl)
    if p_sid:
        return p_sid, p_scope, p_tier
    if int(scope.get("depth") or 0) > 0:
        s_own = str(scope.get("owner_session") or "")
        if s_own and s_own not in excl:
            sm = _state._bus().member_row(conn, sid, s_own)
            if sm is None or sm.get("state") != "retired":
                return s_own, sid, "coordinator"
    root_owner = str(root_scope.get("owner_session") or scope.get("owner_session") or "")
    if root_owner and root_owner not in excl:
        return root_owner, str(root_scope.get("scope_id") or sid), "primary"
    return "", "", ""


def _next_escalated_target(
    conn: sqlite3.Connection,
    scope: dict[str, Any],
    root_scope: dict[str, Any],
    cur_session: str,
    cur_tier: str,
    *,
    visited: set[str],
) -> tuple[str, str, str]:
    sid = str(scope["scope_id"])
    root_id = str(root_scope.get("scope_id") or sid)
    root_owner = str(root_scope.get("owner_session") or scope.get("owner_session") or "")
    excl = visited | {cur_session}
    if cur_tier in ("worker", ""):
        coord = _active_coordinator(conn, sid, exclude=excl)
        if coord is not None:
            return str(coord["child_session"]), sid, "coordinator"
    if cur_tier in ("worker", "coordinator", ""):
        p_sid, p_scope, p_tier = _parent_coordinator_or_owner(conn, scope, exclude=excl)
        if p_sid:
            return p_sid, p_scope, p_tier
    if root_owner and root_owner not in excl:
        return root_owner, root_id, "primary"
    return "", "", "human"


def _prefetch_stale_unread_direct(
    conn: sqlite3.Connection, scope_id: str, cutoff_ts: float
) -> dict[str, list[dict[str, Any]]] | None:
    """Prefetch all stale unread direct ``to_session`` messages for *scope_id* in one query."""
    try:
        rows = conn.execute(
            "SELECT m.id, m.to_session, m.ts, m.kind, m.sender_name, m.body, m.resolved_ts, m.steer_delivered_ts "
            "FROM messages m WHERE m.scope_id=? AND m.to_session IS NOT NULL AND m.to_session!='' AND m.ts<? "
            "AND COALESCE(m.wake_exempt, 0)=0 "
            "AND m.id > MAX("
            "COALESCE((SELECT MAX(c.last_read) FROM cursors c WHERE c.scope_id=m.scope_id AND c.child_session=m.to_session "
            "AND c.channel IN (COALESCE(NULLIF(m.channel,''),'main'),'*')), 0), "
            "COALESCE((SELECT MAX(r.last_wake_seq) FROM roster r WHERE r.scope_id=m.scope_id "
            "AND (r.child_session=m.to_session OR r.tip_session_id=m.to_session)), 0)) "
            "AND NOT (COALESCE(m.kind,'')='need_decision' AND m.resolved_ts IS NOT NULL) "
            "AND NOT (COALESCE(m.kind,'')='steer' AND m.steer_delivered_ts IS NOT NULL) ORDER BY m.id ASC",
            (scope_id, float(cutoff_ts)),
        ).fetchall()
    except Exception:
        return None
    keys = ("id", "to_session", "ts", "kind", "sender_name", "body", "resolved_ts", "steer_delivered_ts")
    out: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        d = dict(r) if hasattr(r, "keys") else dict(zip(keys, r))
        out.setdefault(str(d.get("to_session") or ""), []).append(d)
    return out


def _delivery_ok(res: Any) -> tuple[bool, str]:
    """Classify a nudge transport result as delivered or undelivered (R-05).

    A refused/unavailable transport is *not* a nudge: it must never consume a ladder
    budget or advance a tier, because two such "nudges" used to latch ``watchdog_muted``
    and turn a transient runtime gap into a permanent human-required pause.
    """
    if not isinstance(res, dict):
        return False, "no delivery result"
    if res.get("ok") is False:
        return False, str(res.get("error") or "refused")
    skipped = str(res.get("skipped") or "").strip()
    if skipped:
        return False, f"skipped:{skipped}"
    if (res.get("deferred_cooldown") or res.get("deduped") or res.get("queued")) and not (
        res.get("woke") is True or res.get("steered") or res.get("injected")
    ):
        # Suppressed/deferred wakes never ran; do NOT burn nudge budget or latch human mute.
        sup_reason = (
            "deferred_cooldown"
            if res.get("deferred_cooldown")
            else ("deduped" if res.get("deduped") else "queued")
        )
        return False, f"suppressed:{sup_reason}"
    if res.get("woke") is False and not (
        res.get("steered")
        or res.get("injected")
        or res.get("audience")
        or res.get("method")
    ):
        return False, str(res.get("error") or "not delivered")
    return True, ""


def _send_nudge_action(
    conn: sqlite3.Connection,
    scope: dict[str, Any],
    root_scope: dict[str, Any],
    *,
    target_session: str,
    target_scope_id: str,
    tier: str,
    rule: str,
    message: str,
    ctx: Any = None,
    step_id: int = 0,
    ticket: int = 0,
    use_replay: bool = False,
    bypass_dedup: bool = False,
) -> dict[str, Any]:
    ld = _state._loop_driver()
    b = _state._bus()
    root_id = str(root_scope.get("scope_id") or scope.get("root_swarm_id") or scope["scope_id"])
    scope_id = str(scope["scope_id"])
    root_owner = str(root_scope.get("owner_session") or scope.get("owner_session") or "")
    if ld is None:
        return {"ok": False, "error": "loop_driver unavailable", "transport": "loop_driver"}

    # Replay is the cheapest delivery for a parked member with a persisted wake; an empty
    # replay is not a delivery, so fall through to a direct wake instead of counting it.
    if use_replay and callable(getattr(ld, "replay_pending_wakes", None)):
        res = ld.replay_pending_wakes(conn, root_id, ctx=ctx)
        if isinstance(res, list) and res:
            return {"ok": True, "method": "replay_pending_wakes", "results": res}

    t_member = b.member_row(conn, target_scope_id or scope_id, target_session) or b.roster_find_in_tree(conn, root_id, target_session)
    is_owner_or_primary = (tier == "primary" or target_session == root_owner or t_member is None)

    def _notify_owner() -> dict[str, Any]:
        fn = getattr(ld, "notify_owner_or_wake", None)
        if not callable(fn):
            return {"ok": False, "error": "notify_owner_or_wake unavailable", "transport": "notify_owner_or_wake"}
        aud = "primary" if (target_session == root_owner or tier == "primary") else "coordinator"
        kw: dict[str, Any] = {
            "ctx": ctx,
            "audience": aud,
            "ticket": int(ticket or 0),
            "step_id": int(step_id or 0),
        }
        try:
            if "bypass_dedup" in inspect.signature(fn).parameters:
                kw["bypass_dedup"] = bool(bypass_dedup)
        except Exception:
            pass
        res = fn(conn, root_id, target_scope_id or scope_id, target_session, message, **kw)
        if isinstance(res, dict):
            res = dict(res)
            res.setdefault("transport", "notify_owner_or_wake")
        return res if isinstance(res, dict) else {"ok": False, "error": "notify_owner_or_wake returned no result", "transport": "notify_owner_or_wake"}

    def _wake_member() -> dict[str, Any]:
        fn = getattr(ld, "wake_teammate", None)
        if not callable(fn) or t_member is None:
            return {"ok": False, "error": "wake_teammate unavailable", "transport": "wake_teammate"}
        res = fn(
            root_id,
            str(t_member["scope_id"]),
            str(t_member["child_session"]),
            message,
            ctx=ctx,
            conn=conn,
            reason=f"watchdog_{rule}",
            step_id=int(step_id or 0),
            ticket=int(ticket or 0),
            allow_stand_in=True,
        )
        if isinstance(res, dict):
            res = dict(res)
            res.setdefault("transport", "wake_teammate")
        return res if isinstance(res, dict) else {"ok": False, "error": "wake_teammate returned no result", "transport": "wake_teammate"}

    primary = _notify_owner if is_owner_or_primary else _wake_member
    alternate = _wake_member if is_owner_or_primary else _notify_owner
    attempts: list[dict[str, Any]] = []
    res = primary()
    ok, why = _delivery_ok(res)
    if ok:
        return res
    attempts.append({"transport": str(res.get("transport") or ""), "error": why})
    # Transport fallback only: a *refusal of the work* (breaker cap, cooldown) is retried on
    # the next tick, but an unbound/unavailable transport must try the other delivery path.
    if "unavailable" in why.lower() or "shutting down" in why.lower() or not res.get("transport"):
        alt = alternate()
        alt_ok, alt_why = _delivery_ok(alt)
        if alt_ok:
            alt["fallback_from"] = attempts[0]["transport"]
            return alt
        attempts.append({"transport": str(alt.get("transport") or ""), "error": alt_why})
        return {"ok": False, "error": alt_why or why or "nudge transport unavailable", "attempts": attempts}
    out = dict(res)
    out["attempts"] = attempts
    out["ok"] = False
    out.setdefault("error", why)
    return out


def _dispatch_with_ladder(
    conn: sqlite3.Connection,
    scope: dict[str, Any],
    root_scope: dict[str, Any],
    progress_epoch: tuple[Any, ...],
    *,
    initial_target: str,
    initial_scope_id: str,
    initial_tier: str,
    rule: str,
    message: str,
    escalated_message_fn: Any = None,
    now_ts: float,
    ctx: Any = None,
    step_id: int = 0,
    ticket: int = 0,
    use_replay: bool = False,
) -> tuple[dict[str, Any] | None, bool]:
    """Execute bounded single-unsticker nudge (max 2 w/ 30s->60s backoff) and escalate one tier on exhaustion."""
    scope_id = str(scope["scope_id"])
    root_id = str(root_scope.get("scope_id") or scope.get("root_swarm_id") or scope_id)
    root_owner = str(root_scope.get("owner_session") or scope.get("owner_session") or "")
    cur_target = initial_target
    cur_scope = initial_scope_id or scope_id
    cur_tier = initial_tier or "worker"
    visited: set[str] = set()
    was_escalated = False

    while True:
        if not cur_target or cur_tier == "human":
            # EL-22 Zero Silent Death: NEVER silently mute without building structured pause_state
            # and attempting one concrete wake to Primary listing exact stopped steps & errors.
            b = _state._bus()
            stop_fn = getattr(b, "compute_scope_stop_summary", None)
            stop_sum: dict[str, Any] = {}
            if callable(stop_fn):
                with contextlib.suppress(Exception):
                    stop_sum = dict(stop_fn(conn, scope_id, now=now_ts) or {})
            stopped = list(stop_sum.get("stopped_steps") or [])
            if stopped:
                top_txt = ", ".join(
                    f"@{s.get('name') or 'step'} ({s.get('status')}: {str(s.get('reason') or '')[:80]})"
                    for s in stopped[:4]
                )
                more_txt = f" (+{len(stopped) - 4} more)" if len(stopped) > 4 else ""
                summary_txt = f"{len(stopped)} stopped step(s): {top_txt}{more_txt}"
            else:
                summary_txt = str(stop_sum.get("reason") or "The team stopped making progress after automated nudges across all levels.")
            q = (
                f"[Watchdog Pause] {summary_txt} "
                f"(rule={rule}). Primary tools remain unlocked. "
                f"Inspect: hive_scope(action='inspect', scope_id='{scope_id}') or cancel/resume."
            )

            wd_get = getattr(b, "scope_watchdog_state_get", None)
            wd_set = getattr(b, "scope_watchdog_state_set", None)
            st_wd = dict(wd_get(conn, scope_id) or {}) if callable(wd_get) else {}
            prev_ps = dict(st_wd.get("pause_state") or {}) if isinstance(st_wd.get("pause_state"), dict) else {}
            attempts_n = int(prev_ps.get("primary_notify_attempts") or 0)
            next_rem = float(prev_ps.get("next_reminder_ts") or 0.0)
            already_notified = bool(prev_ps.get("primary_notified"))

            esc_mid = int(st_wd.get("paused_msg_id") or 0)
            if not b.scope_has_open_human_escalation(conn, scope_id):
                esc = b.escalation_open(conn, scope_id, asked_by=root_owner, question=q, audience="human")
                esc_mid = int(esc.get("msg_id") or esc.get("message_id") or 0)

            primary_notified = already_notified
            if not already_notified and root_owner and (attempts_n == 0 or now_ts >= next_rem):
                attempts_n += 1
                wake_res = _send_nudge_action(
                    conn, scope, root_scope,
                    target_session=root_owner, target_scope_id=root_id, tier="primary",
                    rule=f"{rule}_human_pause", message=q, ctx=ctx, step_id=step_id, ticket=esc_mid,
                )
                primary_notified, _ = _delivery_ok(wake_res)
                backoff_s = 30.0 if attempts_n == 1 else (60.0 if attempts_n == 2 else 300.0)
                next_rem = now_ts + backoff_s

            pause_state = {
                "state": "paused_stalled",
                "reason_code": "nudge_exhausted",
                "summary": summary_txt[:400],
                "stopped_steps": stopped[:12],
                "triggered_by_rule": f"{rule}_human_pause",
                "actor": "watchdog",
                "paused_ts": float(prev_ps.get("paused_ts") or now_ts),
                "primary_notified": primary_notified,
                "primary_notify_attempts": attempts_n,
                "next_reminder_ts": next_rem if not primary_notified else 0.0,
                "user_owned": False,
            }
            if callable(wd_set):
                with contextlib.suppress(Exception):
                    st_wd["pause_state"] = pause_state
                    st_wd["paused_msg_id"] = esc_mid
                    # Only mute after Primary was actually notified; otherwise keep retrying on backoff.
                    st_wd["muted"] = bool(primary_notified)
                    wd_set(conn, scope_id, st_wd)
            act = {
                "rule": f"{rule}_human_pause",
                "scope_id": scope_id,
                "target_session": root_owner if primary_notified else "human",
                "tier": "human",
                "message_id": esc_mid,
                "primary_notified": primary_notified,
                "pause_state": pause_state,
            }
            _emit_hub_event(scope_id, root_id, root_owner, act, root_owner_session=root_owner)
            return act, False

        visited.add(cur_target)
        entry = _state._budget_load(conn, scope_id, progress_epoch, cur_target)
        count = int(entry.get("count") or 0) if entry else 0
        last_ts = float(entry.get("last_nudge_ts") or 0.0) if entry else 0.0
        already_esc = bool(entry.get("escalated")) if entry else False
        undelivered_n = int(entry.get("undelivered") or 0) if entry else 0

        def _deliver() -> dict[str, Any]:
            msg = escalated_message_fn(cur_target, cur_tier) if (was_escalated and callable(escalated_message_fn)) else message
            return _send_nudge_action(
                conn, scope, root_scope,
                target_session=cur_target, target_scope_id=cur_scope, tier=cur_tier,
                rule=rule, message=msg, ctx=ctx, step_id=step_id, ticket=ticket,
                use_replay=use_replay and not was_escalated,
                bypass_dedup=bool(was_escalated),
            )

        def _record_undelivered(res: dict[str, Any], why: str) -> tuple[dict[str, Any], bool]:
            """R-05: a refused/unavailable wake is NOT a nudge. Keep the budget intact."""
            nonlocal undelivered_n
            undelivered_n += 1
            _state._budget_save(
                conn, scope_id, progress_epoch, cur_target,
                {
                    "count": count,
                    "last_nudge_ts": last_ts,
                    "escalated": already_esc,
                    "undelivered": undelivered_n,
                    "last_undelivered_ts": now_ts,
                    "last_delivery_error": str(why or "")[:300],
                },
            )
            with _state._STATE_LOCK:
                _state._STATS["undelivered_nudges"] = int(_state._STATS.get("undelivered_nudges") or 0) + 1
            degraded = undelivered_n >= _state.UNDELIVERED_TRANSPORT_ALERT_N
            act = {
                "rule": f"{rule}_undelivered",
                "scope_id": scope_id,
                "target_session": cur_target,
                "tier": cur_tier,
                "nudge": count,
                "step_id": int(step_id or 0),
                "result": dict(res or {}),
                "delivery_error": str(why or "")[:300],
                "undelivered_streak": undelivered_n,
                "retry": True,
                "transport_degraded": bool(degraded),
            }
            _emit_hub_event(scope_id, root_id, cur_target, act, root_owner_session=root_owner)
            return act, False

        if not already_esc:
            if count == 0:
                res = _deliver()
                ok, why = _delivery_ok(res)
                if not ok:
                    return _record_undelivered(res if isinstance(res, dict) else {}, why)
                _state._budget_save(conn, scope_id, progress_epoch, cur_target, {"count": 1, "last_nudge_ts": now_ts, "escalated": False, "undelivered": undelivered_n})
                act = {
                    "rule": rule if not was_escalated else f"{rule}_escalated",
                    "scope_id": scope_id,
                    "target_session": cur_target,
                    "tier": cur_tier,
                    "nudge": 1,
                    "step_id": int(step_id or 0),
                    "result": res,
                }
                _emit_hub_event(scope_id, root_id, cur_target, act, root_owner_session=root_owner)
                return act, False

            if count < _state.MAX_NUDGES_PER_TARGET:
                backoff_1_2 = _state._stall_threshold("nudge_backoff_1_to_2_s", "NUDGE_BACKOFF_1_TO_2_S", ctx)
                if (now_ts - last_ts) < backoff_1_2:
                    return None, True
                res = _deliver()
                ok, why = _delivery_ok(res)
                if not ok:
                    return _record_undelivered(res if isinstance(res, dict) else {}, why)
                _state._budget_save(conn, scope_id, progress_epoch, cur_target, {"count": count + 1, "last_nudge_ts": now_ts, "escalated": False, "undelivered": undelivered_n})
                act = {
                    "rule": rule if not was_escalated else f"{rule}_escalated",
                    "scope_id": scope_id,
                    "target_session": cur_target,
                    "tier": cur_tier,
                    "nudge": count + 1,
                    "step_id": int(step_id or 0),
                    "result": res,
                }
                _emit_hub_event(scope_id, root_id, cur_target, act, root_owner_session=root_owner)
                return act, False

            backoff_2_esc = _state._stall_threshold("nudge_backoff_2_to_esc_s", "NUDGE_BACKOFF_2_TO_ESC_S", ctx)
            if (now_ts - last_ts) < backoff_2_esc:
                return None, True

            # Budget exhausted without epoch progress -> mark exhausted and advance ONE tier up.
            _state._budget_save(conn, scope_id, progress_epoch, cur_target, {"count": count, "last_nudge_ts": last_ts, "escalated": True, "undelivered": undelivered_n})

        nxt_target, nxt_scope, nxt_tier = _next_escalated_target(conn, scope, root_scope, cur_target, cur_tier, visited=visited)
        cur_target, cur_scope, cur_tier = nxt_target, nxt_scope, nxt_tier
        was_escalated = True


def host_active_work_api(ctx: Any = None) -> dict[str, Any]:
    """Probe the public plugin context for an active-work/keepalive surface (none exists today)."""
    ctx_obj = ctx if ctx is not None else _state._get_ctx()
    candidates = (
        "register_active_work",
        "acquire_gateway_lease",
        "hold_gateway_activity",
        "declare_active_work",
        "gateway_keepalive",
        "plugin_keepalive",
        "hold_activity",
    )
    found = [name for name in candidates if ctx_obj is not None and callable(getattr(ctx_obj, name, None))]
    return {
        "available": bool(found),
        "method": found[0] if found else "",
        "checked": list(candidates),
    }


def _hold_public_keepalive(ctx: Any = None, *, active: bool = True, ttl_s: float = 0.0) -> dict[str, Any]:
    """Hold any available public PluginContext active-work/keepalive seam (no core edits)."""
    ctx_obj = ctx if ctx is not None else _state._get_ctx()
    api = host_active_work_api(ctx_obj)
    if not api.get("available") or not api.get("method"):
        return {"held": False, "method": "", "reason": "no_public_keepalive_api"}
    fn = getattr(ctx_obj, str(api["method"]), None)
    if not callable(fn):
        return {"held": False, "method": str(api["method"]), "reason": "not_callable"}
    attempts = (
        {"active": bool(active), "ttl_s": float(ttl_s or 0.0)},
        {"active": bool(active)},
        {},
    )
    for kwargs_try in attempts:
        try:
            res = fn(**kwargs_try)
            return {"held": True, "method": str(api["method"]), "result": res if isinstance(res, (str, int, float, bool, type(None))) else "ok"}
        except TypeError:
            continue
        except Exception as exc:
            return {"held": False, "method": str(api["method"]), "error": str(exc)[:200]}
    return {"held": False, "method": str(api["method"]), "reason": "signature_unsupported"}


# ── Wave 29.1: bounded vision/auxiliary timeouts ─────────────────────────────
AUX_CALL_TIMEOUT_S = 20.0
VISION_CALL_TIMEOUT_S = 20.0
_AUX_TIMEOUT_LOCK = threading.Lock()


def _env_timeout(name: str, default: float) -> float:
    raw = str(os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default
    if val <= 0:
        return default
    return max(1.0, min(60.0, val))


def vision_call_timeout_s() -> float:
    """Bounded timeout for vision_analyze calls (configurable via env, clamped 1..60s)."""
    return _env_timeout("HERMES_SWARM_VISION_TIMEOUT_S", VISION_CALL_TIMEOUT_S)


def aux_call_timeout_s() -> float:
    """Bounded timeout for auxiliary plugin calls (configurable via env, clamped 1..60s)."""
    return _env_timeout("HERMES_SWARM_AUX_TIMEOUT_S", AUX_CALL_TIMEOUT_S)


def bounded_aux_call(
    fn: Any,
    *args: Any,
    timeout_s: float | None = None,
    fallback: Any = None,
    label: str = "",
    tool_name: str = "",
    **kwargs: Any,
) -> Any:
    """Run a slow vision/auxiliary call behind a bounded fallback timeout.

    A slow vision endpoint must never stall a lane for 240+ seconds. The call runs on a
    daemon thread; on timeout or exception the clean ``fallback`` value is returned and
    the timeout is counted in watchdog stats.
    """
    if not callable(fn):
        return fallback
    tmo = timeout_s
    if tmo is None:
        tmo = vision_call_timeout_s() if "vision" in str(tool_name or label or "").lower() else aux_call_timeout_s()
    try:
        tmo = max(0.01, float(tmo))
    except (TypeError, ValueError):
        tmo = AUX_CALL_TIMEOUT_S
    box: dict[str, Any] = {}
    ev = threading.Event()

    def _runner() -> None:
        try:
            box["result"] = fn(*args, **kwargs)
        except BaseException as exc:  # noqa: BLE001 - bounded fallback must never raise
            box["error"] = str(exc)
        finally:
            ev.set()

    th = threading.Thread(target=_runner, name=f"hermes-swarm-aux-{(label or tool_name or 'call')[:24]}", daemon=True)
    th.start()
    if not ev.wait(tmo):
        with _AUX_TIMEOUT_LOCK:
            with contextlib.suppress(Exception):
                _state._STATS["aux_timeouts"] = int(_state._STATS.get("aux_timeouts") or 0) + 1
        _state._log.warning(
            "bounded auxiliary call timed out after %.1fs (%s); using fallback",
            tmo,
            label or tool_name or getattr(fn, "__name__", "call"),
        )
        return fallback
    if "error" in box:
        _state._log.debug("bounded auxiliary call failed (%s): %s", label or tool_name, box["error"])
        return fallback
    return box.get("result")


def bounded_tool_call(tool_name: str, fn: Any, *args: Any, timeout_s: float | None = None, fallback: Any = None, **kwargs: Any) -> Any:
    """Guard a host/tool call (e.g. vision_analyze) with the matching bounded timeout."""
    return bounded_aux_call(
        fn,
        *args,
        timeout_s=timeout_s,
        fallback=fallback,
        label=tool_name,
        tool_name=tool_name,
        **kwargs,
    )


# ── Wave 29.1: auto-started gateway --idle-exit detection & one-time notice ──
IDLE_EXIT_FLAG = "--idle-exit"
PERSISTENT_GATEWAY_FLAG = "hermes gateway run --listen 127.0.0.1:<port> --accept-hooks  # omit --idle-exit"
_IDLE_EXIT_NOTICE_LOCK = threading.Lock()
_IDLE_EXIT_NOTICE_EMITTED = False


def _scan_process_cmdlines(*, timeout_s: float = 2.0) -> list[str]:
    """Best-effort bounded process command-line scan (no network, never raises)."""
    def _scan() -> list[str]:
        cmds: list[str] = []
        if os.path.isdir("/proc"):
            for entry in os.listdir("/proc"):
                if not entry.isdigit():
                    continue
                try:
                    raw = Path(f"/proc/{entry}/cmdline").read_bytes()
                except OSError:
                    continue
                txt = raw.replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
                if txt:
                    cmds.append(txt)
            return cmds
        if os.name == "nt":
            try:
                proc = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Select-Object -ExpandProperty CommandLine"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=timeout_s, check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                return [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
            except Exception:
                return []
        try:
            proc = subprocess.run(
                ["ps", "-axo", "command"], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout_s, check=False,
            )
            return [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
        except Exception:
            return []

    res = bounded_aux_call(_scan, timeout_s=timeout_s, fallback=[], label="process_scan")
    return res if isinstance(res, list) else []


def detect_idle_exit_gateway(*, cmdlines: list[str] | None = None, timeout_s: float = 2.0) -> dict[str, Any]:
    """Detect an auto-started Hermes gateway running with ``--idle-exit``."""
    lines = list(cmdlines) if cmdlines is not None else _scan_process_cmdlines(timeout_s=timeout_s)
    matches: list[str] = []
    for line in lines:
        low = str(line or "").lower()
        if "gateway" in low and "run" in low and IDLE_EXIT_FLAG in low:
            if "negative" in low:  # ignore grep/meta invocations mentioning the flag
                continue
            matches.append(str(line).strip())
    return {
        "detected": bool(matches),
        "matches": matches[:5],
        "persistent_flag": PERSISTENT_GATEWAY_FLAG,
    }


def emit_auto_gateway_idle_notice(
    ctx: Any = None,
    *,
    cmdlines: list[str] | None = None,
) -> dict[str, Any]:
    """Warn once at launch when an auto-started gateway uses ``--idle-exit``."""
    global _IDLE_EXIT_NOTICE_EMITTED
    det = detect_idle_exit_gateway(cmdlines=cmdlines)
    with _IDLE_EXIT_NOTICE_LOCK:
        if _IDLE_EXIT_NOTICE_EMITTED:
            return {"detected": bool(det.get("detected")), "emitted": False, "already_emitted": True}
        if not det.get("detected"):
            return {"detected": False, "emitted": False}
        _IDLE_EXIT_NOTICE_EMITTED = True
    keepalive = _hold_public_keepalive(ctx, active=True)
    _state._log.warning(
        "auto-started Hermes gateway is running with %s; its idle timer cannot see plugin-side "
        "swarm work. For long runs start a persistent gateway: %s",
        IDLE_EXIT_FLAG,
        PERSISTENT_GATEWAY_FLAG,
    )
    with _state._STATE_LOCK:
        _state._STATS["idle_exit_notice"] = {
            "ts": time.time(),
            "detected": True,
            "matches": int(len(det.get("matches") or [])),
            "keepalive": keepalive,
            "persistent_flag": PERSISTENT_GATEWAY_FLAG,
        }
    return {
        "detected": True,
        "emitted": True,
        "matches": det.get("matches") or [],
        "keepalive": keepalive,
        "persistent_flag": PERSISTENT_GATEWAY_FLAG,
    }


def schedule_auto_gateway_idle_notice(ctx: Any = None) -> None:
    """Run the one-time idle-exit gateway notice off the caller's thread (never blocks)."""
    with contextlib.suppress(Exception):
        threading.Thread(
            target=emit_auto_gateway_idle_notice,
            args=(ctx,),
            name="hermes-swarm-idle-notice",
            daemon=True,
        ).start()


def reset_idle_exit_notice_for_tests() -> None:
    global _IDLE_EXIT_NOTICE_EMITTED
    with _IDLE_EXIT_NOTICE_LOCK:
        _IDLE_EXIT_NOTICE_EMITTED = False
    with _state._STATE_LOCK:
        _state._STATS.pop("idle_exit_notice", None)
