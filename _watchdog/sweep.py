"""Watchdog sweep: S1-S5 stall heuristics and ``run_once`` orchestration."""
from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from . import discovery as _discovery
from . import nudges as _nudges
from . import retention as _retention
from . import state as _state


def _is_superseded_step(step: dict[str, Any], all_steps: list[dict[str, Any]]) -> bool:
    """Return True when a failed, blocked, or frozen waiting step was replaced by a newer step on the same lane/session."""
    pkt = _state._parse_json_obj(step.get("work_packet_json"))
    if pkt.get("superseded_by"):
        return True
    st = str(step.get("status") or "").lower()
    esc = _state._parse_json_obj(step.get("escalation_json"))
    is_frozen_wait = st == "waiting" and (
        bool(esc.get("frozen"))
        or (str(esc.get("state") or "") == "open" and "frozen after" in str(esc.get("question") or "").lower())
    )
    if st not in ("failed", "blocked") and not is_frozen_wait:
        return False
    cur_id = int(step.get("step_id") or 0)
    lane = str(step.get("lane_key") or pkt.get("lane_key") or step.get("name") or "").strip().lower()
    cs = str(step.get("child_session") or "").strip()
    for other in all_steps:
        o_id = int(other.get("step_id") or 0)
        if o_id <= cur_id:
            continue
        o_st = str(other.get("status") or "").lower()
        o_esc = _state._parse_json_obj(other.get("escalation_json"))
        o_frozen_wait = o_st == "waiting" and bool(o_esc.get("frozen"))
        if o_st not in ("pending", "active", "waiting", "done") or o_frozen_wait:
            continue
        o_pkt = _state._parse_json_obj(other.get("work_packet_json"))
        o_lane = str(other.get("lane_key") or o_pkt.get("lane_key") or other.get("name") or "").strip().lower()
        o_cs = str(other.get("child_session") or "").strip()
        if (lane and o_lane and lane == o_lane) or (cs and o_cs and cs == o_cs):
            return True
    return False


def _scope_progress_epoch(conn: sqlite3.Connection, scope_id: str, steps: list[dict[str, Any]]) -> tuple[int, tuple[tuple[int, str, int], ...]]:
    """Compute execution-only progress epoch (never reset by raw chat messages or wake state flips)."""
    row_art = conn.execute(
        "SELECT COALESCE(MAX(id), 0) AS n FROM artifacts "
        "WHERE scope_id=? AND type IN ('delta', 'verdict', 'evidence', 'context_pack', 'scope_digest', 'report')",
        (scope_id,),
    ).fetchone()
    max_art = int(row_art["n"]) if row_art else 0
    step_sig = tuple((int(s["step_id"]), str(s.get("status") or ""), int(s.get("attempt") or 1)) for s in steps)
    return (max_art, step_sig)


def _last_scope_activity_ts(conn: sqlite3.Connection, scope: dict[str, Any]) -> float:
    sid = str(scope["scope_id"])
    vals = [float(scope.get("created_ts") or 0.0)]
    for sql in (
        "SELECT COALESCE(MAX(ts), 0.0) FROM messages WHERE scope_id=?",
        "SELECT COALESCE(MAX(MAX(COALESCE(last_seen_ts, 0.0), COALESCE(last_turn_end_ts, 0.0), COALESCE(stopped_ts, 0.0), COALESCE(started_ts, 0.0))), 0.0) FROM roster WHERE scope_id=?",
        "SELECT COALESCE(MAX(MAX(COALESCE(started_ts, 0.0), COALESCE(ended_ts, 0.0))), 0.0) FROM steps WHERE scope_id=?",
        "SELECT COALESCE(MAX(created_ts), 0.0) FROM artifacts WHERE scope_id=?",
    ):
        try:
            r = conn.execute(sql, (sid,)).fetchone()
            if r and r[0] is not None:
                vals.append(float(r[0]))
        except sqlite3.Error:
            pass
    return max(vals) if vals else 0.0


def _scope_idle_age(conn: sqlite3.Connection, scope: dict[str, Any], now_ts: float, *, mono_ages: bool) -> float:
    """Step-robust seconds since the scope last showed activity (see ``state.stall_age_s``)."""
    sid = str(scope.get("scope_id") or "")
    last = _last_scope_activity_ts(conn, scope)
    return _state.stall_age_s(sid, "scope:activity", now_ts, last, allow_mono=mono_ages, future_is_fresh=True)


def _has_busy_child_scope(
    conn: sqlite3.Connection,
    scope_id: str,
    rt: dict[str, Any],
    act_map: dict[str, dict[str, Any]],
    now_ts: float,
    *,
    mono_ages: bool = True,
) -> bool:
    b = _state._bus()
    for ch in conn.execute(
        "SELECT * FROM scopes WHERE parent_scope_id=? AND state='open' AND closed_ts IS NULL",
        (scope_id,),
    ).fetchall():
        ch_d = dict(ch)
        ch_id = str(ch_d["scope_id"])
        if _scope_idle_age(conn, ch_d, now_ts, mono_ages=mono_ages) <= _state.ALL_PARKED_STALE_S:
            return True
        for rm in b.roster_list(conn, ch_id):
            if str(rm.get("state") or "").lower() != "retired" and (
                _discovery._session_is_live(ch_id, rm, str(rm.get("child_session") or ""), rt, act_map, now_ts, root_swarm_id=str(ch_d.get("root_swarm_id") or scope_id))
                or _discovery._has_queued_or_cooldown(ch_id, rm, str(rm.get("child_session") or ""), rt)
            ):
                return True
    return False


def _step_summary_text(scope: dict[str, Any], steps: list[dict[str, Any]]) -> str:
    done_n = sum(1 for s in steps if s.get("status") == "done")
    parts = [f"{s.get('name') or s.get('role_profile') or 'task'} ({s.get('status')})" for s in steps[:12]]
    if len(steps) > 12:
        parts.append(f"+{len(steps) - 12} more")
    return f"{done_n}/{len(steps)} tasks complete ({', '.join(parts)})"


def _member_anchor_id(member: dict[str, Any]) -> str:
    """Stable per-member identity for monotonic heartbeat anchoring."""
    return str(
        member.get("child_session")
        or member.get("tip_session_id")
        or member.get("subagent_id")
        or member.get("role_name")
        or ""
    )


def _member_age(scope_id: str, member: dict[str, Any], now_ts: float, stamp: Any, *, mono_ages: bool, field: str = "last_seen") -> float:
    """Step-robust age of one member heartbeat column (see ``state.stall_age_s``)."""
    anchor = f"{_member_anchor_id(member)}:{field}"
    return _state.stall_age_s(scope_id, anchor, now_ts, stamp, allow_mono=mono_ages)


def _run_scope(
    conn: sqlite3.Connection,
    scope: dict[str, Any],
    root_scope: dict[str, Any],
    *,
    ctx: Any,
    now_ts: float,
    rt: dict[str, Any],
    act_map: dict[str, dict[str, Any]],
    replayed_roots: set[str] | None = None,
    mono_ages: bool = True,
) -> list[dict[str, Any]]:
    b = _state._bus()
    ld = _state._loop_driver()
    scope_id = str(scope["scope_id"])
    root_id = str(root_scope.get("scope_id") or scope.get("root_swarm_id") or scope_id)
    root_owner = str(root_scope.get("owner_session") or scope.get("owner_session") or "")
    cur_pid = os.getpid()

    # Hard hands-off & opt-in guards.
    if scope.get("state") != "open" or scope.get("closed_ts"):
        return []
    if int(scope.get("watchdog_muted") or 0) == 1 or int(root_scope.get("watchdog_muted") or 0) == 1:
        return []
    # Allow auto-recovery strictly for watchdog-owned paused_workspace_missing scopes.
    if _discovery._is_watchdog_workspace_pause(scope):
        ws_rec = _discovery.enforce_workspace_present(conn, scope, root_scope, scope_id=scope_id, root_id=root_id, now_ts=now_ts)
        return [ws_rec["action"]] if (ws_rec is not None and ws_rec.get("restored") and ws_rec.get("action")) else []
    # TOPO-07 + GBA-02: ONLY user-owned pauses stay completely quiet in Watchdog.
    # System/transient pauses (suspended_by='system' / transient interrupt) must NOT silently die forever.
    user_pause_fn = getattr(b, "is_user_owned_pause", None)
    paused_fn = getattr(b, "scope_is_paused", None)
    if callable(paused_fn):
        with contextlib.suppress(Exception):
            if paused_fn(conn, scope_id) and (not callable(user_pause_fn) or user_pause_fn(scope)):
                return []
            if root_id != scope_id and paused_fn(conn, root_id) and (not callable(user_pause_fn) or user_pause_fn(root_scope)):
                return []
    if _discovery._scope_row_suspended(scope) and (not callable(user_pause_fn) or user_pause_fn(scope)):
        return []
    wd_get = getattr(b, "scope_watchdog_state_get", None)
    if callable(wd_get):
        with contextlib.suppress(Exception):
            if (wd_get(conn, scope_id) or {}).get("muted"):
                return []
            if root_id != scope_id and (wd_get(conn, root_id) or {}).get("muted"):
                return []
    scope_grace_s = _state._stall_threshold("scope_grace_s", "SCOPE_GRACE_S", ctx)
    member_start_grace_s = _state._stall_threshold("member_start_grace_s", "MEMBER_START_GRACE_S", ctx)
    zombie_stale_s = _state._stall_threshold("zombie_active_stale_s", "ZOMBIE_ACTIVE_STALE_S", ctx)
    foreign_zombie_stale_s = max(
        zombie_stale_s,
        _state._stall_threshold("foreign_zombie_stale_s", "FOREIGN_ZOMBIE_STALE_S", ctx),
    )
    all_parked_stale_s = _state._stall_threshold("all_parked_stale_s", "ALL_PARKED_STALE_S", ctx)
    parked_active_step_stale_s = _state._stall_threshold("parked_active_step_stale_s", "PARKED_ACTIVE_STEP_STALE_S", ctx)
    unread_mention_stale_s = _state._stall_threshold("unread_mention_stale_s", "UNREAD_MENTION_STALE_S", ctx)
    pending_wake_stale_s = _state._stall_threshold("pending_wake_stale_s", "PENDING_WAKE_STALE_S", ctx)
    stale_esc_s = _state._stall_threshold("stale_esc_s", "STALE_ESC_S", ctx)
    idle_abandonment_s = _state._stall_threshold("idle_abandonment_s", "IDLE_ABANDONMENT_S", ctx)

    if not b.is_explicit_swarm_scope_row(scope_id, scope.get("loop_spec_json"), root_id):
        return []
    if float(scope.get("created_ts") or 0.0) > now_ts - scope_grace_s:
        return []
    # LIFE2-07: checked AFTER scope_grace_s and only pauses roots previously observed on disk
    # (root_ever_seen_ts > 0), so greenfield subfolders never self-pause at launch.
    ws_guard = _discovery.enforce_workspace_present(conn, scope, root_scope, scope_id=scope_id, root_id=root_id, now_ts=now_ts)
    if ws_guard is not None and ws_guard.get("skip"):
        return [ws_guard["action"]] if ws_guard.get("action") else []
    if b.scope_has_open_human_escalation(conn, scope_id):
        # EL-22 (SD-04): keep workers quiet while awaiting human input, BUT if Primary was never
        # notified about a watchdog pause (primary_notified=False), retry the Primary alert on backoff.
        wd_st = wd_get(conn, scope_id) if callable(wd_get) else {}
        ps_cur = wd_st.get("pause_state") if isinstance(wd_st, dict) and isinstance(wd_st.get("pause_state"), dict) else {}
        if ps_cur and not ps_cur.get("primary_notified") and now_ts >= float(ps_cur.get("next_reminder_ts") or 0.0) and root_owner:
            retry_act, _ = _nudges._dispatch_with_ladder(
                conn, scope, root_scope, (),
                initial_target="", initial_scope_id=root_id, initial_tier="human",
                rule=str(ps_cur.get("triggered_by_rule") or "watchdog_pause").removesuffix("_human_pause"),
                message=str(ps_cur.get("summary") or ""),
                now_ts=now_ts, ctx=ctx,
            )
            return [retry_act] if retry_act is not None else []
        return []
    if root_id != scope_id and (root_scope.get("state") != "open" or root_scope.get("closed_ts") or b.scope_has_open_human_escalation(conn, root_id)):
        return []

    steps = b.step_list(conn, scope_id)
    roster_rows = b.roster_list(conn, scope_id)
    # SILENT-05: paused pods are intentionally idle. One query per scope yields the labels,
    # and the index is rebuilt in memory whenever the step list is re-read.
    paused_labels = _discovery._paused_pod_labels(conn, scope_id)
    paused_step_ids, paused_member_sessions = _discovery._paused_pod_index(steps, paused_labels)
    paused_step_skips: set[int] = set()
    paused_member_skips: set[str] = set()
    has_pw_any = any(int(m.get("pending_wake") or 0) == 1 and str(m.get("state") or "") != "retired" for m in roster_rows)
    has_live_any = any(
        str(m.get("state") or "").lower() != "retired"
        and _discovery._session_is_live(scope_id, m, str(m.get("child_session") or ""), rt, act_map, now_ts, ctx=ctx, root_swarm_id=root_id)
        for m in roster_rows
    )
    if not has_live_any and not has_pw_any and _scope_idle_age(conn, scope, now_ts, mono_ages=mono_ages) > idle_abandonment_s:
        return []
    epoch = _scope_progress_epoch(conn, scope_id, steps)
    actions: list[dict[str, Any]] = []
    deferred_to_specific = False

    by_sid: dict[str, dict[str, Any]] = {}
    for m in roster_rows:
        cs = str(m.get("child_session") or "")
        tip = str(m.get("tip_session_id") or "")
        if cs:
            by_sid[cs] = m
        if tip:
            by_sid[tip] = m

    # S1: Zombie active/spawning member recovery (distinguishing restart_orphan from runtime_crash).
    cur_boot_epoch = str(getattr(b, "BOOT_EPOCH_ID", "") or (getattr(ld, "BOOT_EPOCH_ID", "") if ld is not None else "") or "").strip()
    zombies: list[tuple[dict[str, Any], str, bool, Any]] = []
    for m in roster_rows:
        m_state = str(m.get("state") or "").lower()
        if m_state not in ("active", "spawning"):
            continue
        if _member_age(scope_id, m, now_ts, m.get("started_ts"), mono_ages=mono_ages, field="started") < member_start_grace_s:
            continue
        cs = str(m.get("child_session") or "")
        if _discovery._session_is_live(scope_id, m, cs, rt, act_map, now_ts, ctx=ctx, root_swarm_id=root_id):
            continue
        opid = int(m.get("owner_pid") or 0)
        pid_dead = bool(opid > 0 and opid != cur_pid and not b._pid_is_alive(opid))
        m_boot = str(m.get("boot_epoch_id") or "").strip()
        boot_mismatch = bool(m_boot and cur_boot_epoch and m_boot != cur_boot_epoch)
        pre_boot_started = bool(0.0 < float(m.get("started_ts") or 0.0) < _state._BOOT_TS and (opid != cur_pid or opid == 0))
        is_restart_orphan = pid_dead or boot_mismatch or (pre_boot_started and int(m.get("pending_wake") or 0) == 1)
        seen_stamp = m["last_seen_ts"] if m.get("last_seen_ts") is not None else (m.get("started_ts") or 0.0)
        seen_age = _member_age(scope_id, m, now_ts, seen_stamp, mono_ages=mono_ages)
        # R-04: a member owned by a *different, still-living* process is only reclaimable
        # after the long-tool heartbeat window, and only when the sidecar union showed no
        # live turn for it (checked above). Reclaiming on the 45s roster stamp alone
        # released a live peer's claims while it was inside one long tool.
        peer_alive = bool(opid > 0 and opid != cur_pid and not pid_dead)
        stale_threshold = foreign_zombie_stale_s if peer_alive else zombie_stale_s
        if pid_dead or boot_mismatch or seen_age > stale_threshold:
            z_reason = "restart_orphan" if is_restart_orphan else ("peer_silent" if peer_alive else "stale_active")
            zombies.append((m, z_reason, is_restart_orphan, seen_stamp))

    if zombies:
        zombie_sids = {str(m["child_session"]) for m, *_ in zombies}
        for m, z_reason, is_restart_orphan, observed_seen in zombies:
            cs = str(m["child_session"])
            if cs in paused_member_sessions:
                # SILENT-05: the lane is paused by the operator, so a silent "zombie" here is
                # an intentionally idle pod - reclaiming it would retry/freeze work nobody wants.
                paused_member_skips.add(cs)
                continue
            tip = str(m.get("tip_session_id") or "")
            role_label = str(m.get("role_name") or cs[-8:])
            # CAS on the observation: the pass read roster_rows before this transaction, so a
            # wake or reopen may have committed since. A fenced recovery leaves a live row
            # (fresh last_seen_ts, state active) untouched instead of parking it with a
            # resurrected stopped_ts, and only then do we touch its claims and steps.
            recovered = b.roster_apply_stale_recovery(
                conn,
                scope_id,
                cs,
                observed_last_seen_ts=observed_seen,
                from_states=("active", "spawning"),
                target_state="waiting",
                pending_wake=0,
                stamp_stopped=True,
                now=now_ts,
            )
            if not recovered:
                continue
            b.claim_release_all_for_session(conn, scope_id, cs)
            recovered_steps: list[dict[str, Any]] = []
            all_froze_already_notified = True
            any_froze = False
            retry_fn = getattr(ld, "step_retry_or_freeze", None) if ld is not None else None
            if not callable(retry_fn):
                retry_fn = b.step_retry_or_freeze
            ids_set = {x for x in (cs, tip) if x}
            # Prefetched `steps` (updated only when a zombie actually had an active step) avoids O(N) step_list storms.
            for st in list(steps):
                if st.get("status") == "active" and str(st.get("child_session") or "") in ids_set:
                    sid_i = int(st["step_id"])
                    cur_att = max(1, int(st.get("attempt") or 1))
                    max_att = max(1, int(st.get("max_attempts") or 2))
                    if is_restart_orphan and cur_att >= max_att:
                        # Gateway restart orphan at max_attempts: re-queue cleanly without burning/freezing!
                        def _requeue_orphan_tx(_sid: int = sid_i) -> bool:
                            cur = conn.execute(
                                "UPDATE steps SET status='pending', child_session=NULL, subagent_id=NULL, started_ts=NULL "
                                "WHERE scope_id=? AND step_id=? AND status='active'",
                                (scope_id, _sid),
                            )
                            return bool(cur.rowcount)

                        if b._run_immediate(conn, _requeue_orphan_tx):
                            _discovery._notify_sync_baton(scope_id, reason="watchdog_step_requeued")
                            recovered_steps.append({
                                "step_id": sid_i,
                                "restart_orphan": True,
                                "retry": {"action": "requeued_restart_orphan", "step_id": sid_i, "attempt": cur_att},
                            })
                            all_froze_already_notified = False
                    elif b.step_mark_failed_if_active(conn, scope_id, sid_i, reason="teammate exited unexpectedly"):
                        r_res = retry_fn(conn, scope_id, sid_i, f"@{role_label} exited before submitting")
                        _discovery._notify_sync_baton(scope_id, reason="watchdog_step_failed_or_retried")
                        recovered_steps.append({"step_id": sid_i, "restart_orphan": is_restart_orphan, "retry": r_res})
                        r_act = str((r_res or {}).get("action") or "").lower() if isinstance(r_res, dict) else ""
                        # ``step_retry_or_freeze`` reports ``action="freeze"`` (older buses said
                        # "frozen"); comparing against the wrong token meant the freeze-notify
                        # de-dup was never armed and S5 re-nudged the same frozen ask forever.
                        if r_act in ("freeze", "frozen"):
                            any_froze = True
                            f_att = int((r_res or {}).get("attempt") or cur_att)
                            if not _state._is_freeze_notified(conn, scope_id, sid_i, f_att):
                                all_froze_already_notified = False
                        else:
                            all_froze_already_notified = False

            # Only re-read steps/epoch if this zombie actually modified a step (avoids O(N) reads across 100 zombies).
            if recovered_steps:
                steps = b.step_list(conn, scope_id)
                epoch = _scope_progress_epoch(conn, scope_id, steps)
            if any_froze and all_froze_already_notified:
                continue
            u_target, u_scope, u_tier = _nudges._resolve_unsticker_target(conn, scope, root_scope, exclude=zombie_sids)
            if u_target:
                msg = (
                    f"@{role_label} stopped unexpectedly; active file locks were released "
                    f"and {len(recovered_steps)} active task(s) reset for retry or reassignment."
                    if recovered_steps
                    else f"@{role_label} stopped unexpectedly; active file locks were released."
                )
                act, blocked = _nudges._dispatch_with_ladder(
                    conn, scope, root_scope, epoch,
                    initial_target=u_target, initial_scope_id=u_scope, initial_tier=u_tier,
                    rule="zombie_active_member", message=msg, now_ts=now_ts, ctx=ctx,
                    step_id=recovered_steps[0]["step_id"] if recovered_steps else 0,
                )
                if act is not None:
                    # EL-22 (SD-05): mark freeze notified ONLY after delivery succeeded (not before!).
                    if any_froze and act.get("rule") != "zombie_active_member_undelivered":
                        for rs_i in recovered_steps:
                            rr = rs_i.get("retry") if isinstance(rs_i, dict) else {}
                            if str((rr or {}).get("action") or "").lower() in ("freeze", "frozen"):
                                _state._mark_freeze_notified(conn, scope_id, int(rs_i["step_id"]), int((rr or {}).get("attempt") or 1), now_ts)
                    act["zombie_session"] = cs
                    act["zombie_reason"] = z_reason
                    act["restart_orphan"] = is_restart_orphan
                    act["recovered_steps"] = recovered_steps
                    actions.append(act)
                elif blocked:
                    deferred_to_specific = True
            else:
                # EL-22 (SD-07): never drop silently when no unsticker target was found — escalate to human pause card.
                esc_act, _ = _nudges._dispatch_with_ladder(
                    conn, scope, root_scope, epoch,
                    initial_target="", initial_scope_id=root_id, initial_tier="human",
                    rule="zombie_active_member",
                    message=f"@{role_label} stopped unexpectedly and no active coordinator/owner target was available.",
                    now_ts=now_ts, ctx=ctx,
                    step_id=recovered_steps[0]["step_id"] if recovered_steps else 0,
                )
                z_act = {
                    "rule": "zombie_active_member",
                    "scope_id": scope_id,
                    "zombie_session": cs,
                    "zombie_reason": z_reason,
                    "restart_orphan": is_restart_orphan,
                    "recovered_steps": recovered_steps,
                    "target_session": str((esc_act or {}).get("target_session") or ""),
                }
                _nudges._emit_hub_event(scope_id, root_id, cs, z_act, root_owner_session=root_owner)
                actions.append(z_act)
        # Re-read steps/roster after S1 so subsequent rules see updated state cleanly.
        steps = b.step_list(conn, scope_id)
        roster_rows = b.roster_list(conn, scope_id)
        paused_step_ids, paused_member_sessions = _discovery._paused_pod_index(steps, paused_labels)
        epoch = _scope_progress_epoch(conn, scope_id, steps)
        by_sid = {}
        for m in roster_rows:
            cs_k, tip_k = str(m.get("child_session") or ""), str(m.get("tip_session_id") or "")
            if cs_k:
                by_sid[cs_k] = m
            if tip_k:
                by_sid[tip_k] = m

    # S3: Parked worker holding an active step (no open escalation on that step).
    busy_child_scopes = _has_busy_child_scope(conn, scope_id, rt, act_map, now_ts, mono_ages=mono_ages)
    def _is_real_open_worker_step(s: dict[str, Any]) -> bool:
        if str(s.get("role_profile") or "").lower() in ("coordinator", "lead"):
            return False
        st_l = str(s.get("status") or "").lower()
        if st_l not in ("pending", "active", "waiting"):
            return False
        # EL-22 (SD-06): frozen-waiting steps and untouched auto_placeholder pending steps are NOT live work!
        s_esc = _state._parse_json_obj(s.get("escalation_json"))
        if st_l == "waiting" and bool(s_esc.get("frozen")):
            return False
        s_pkt = _state._parse_json_obj(s.get("work_packet_json"))
        if st_l == "pending" and s_pkt.get("auto_placeholder") and not str(s.get("child_session") or "").strip():
            return False
        return True

    has_open_worker_work = busy_child_scopes or any(
        _is_real_open_worker_step(s)
        for s in steps
    ) or any(
        str(rm.get("state") or "").lower() != "retired"
        and str(rm.get("role_profile") or "").lower() not in ("coordinator", "lead")
        and (
            _discovery._session_is_live(scope_id, rm, str(rm.get("child_session") or ""), rt, act_map, now_ts, root_swarm_id=root_id)
            or _discovery._has_queued_or_cooldown(scope_id, rm, str(rm.get("child_session") or ""), rt)
        )
        for rm in roster_rows
    )
    for st in steps:
        if st.get("status") != "active":
            continue
        if _is_superseded_step(st, steps):
            continue
        esc = _state._parse_json_obj(st.get("escalation_json"))
        if esc.get("state") == "open":
            continue
        owner_sid = str(st.get("child_session") or "")
        m = by_sid.get(owner_sid)
        if m is None or str(m.get("state") or "").lower() not in ("waiting", "idle", "sleeping", "error"):
            continue
        is_mgr_role = str(m.get("role_profile") or st.get("role_profile") or "").lower() in ("coordinator", "lead")
        if is_mgr_role and has_open_worker_work:
            # Coordinator is intentionally parked waiting on active worker steps / child scopes.
            continue
        cs = str(m["child_session"])
        # Parked worker awaiting its own active/waiting child helper is not stalled.
        has_open_helper = any(
            str(rm.get("parent_session") or "") == cs
            and str(rm.get("state") or "").lower() not in ("retired", "done", "error", "cancelled")
            for rm in roster_rows
        )
        if has_open_helper:
            continue
        if _discovery._session_is_live(scope_id, m, cs, rt, act_map, now_ts, ctx=ctx, root_swarm_id=root_id) or _discovery._has_queued_or_cooldown(scope_id, m, cs, rt):
            continue
        turn_end = float(m.get("last_turn_end_ts") or m.get("stopped_ts") or m.get("last_seen_ts") or 0.0)
        if turn_end <= 0.0 or _member_age(scope_id, m, now_ts, turn_end, mono_ages=mono_ages, field="turn_end") < parked_active_step_stale_s:
            continue
        st_id = int(st["step_id"])
        role_label = str(m.get("role_name") or st.get("name") or cs[-8:])
        task_label = str(st.get("name") or role_label)
        tier0 = "coordinator" if is_mgr_role else "worker"
        if st_id in paused_step_ids:
            # SILENT-05: a step in a paused pod is parked on purpose; do not nudge it back.
            paused_step_skips.add(st_id)
            continue
        msg = (
            f"@{role_label}: your task ({task_label}) is still active after your previous turn ended. "
            "Finish remaining work and call hive_submit, or ask for help via hive_post(decision=True)."
        )
        act, blocked = _nudges._dispatch_with_ladder(
            conn, scope, root_scope, epoch,
            initial_target=cs, initial_scope_id=scope_id, initial_tier=tier0,
            rule="parked_active_step",
            message=msg,
            escalated_message_fn=lambda _t, _tr, rl=role_label, tl=task_label: (
                f"@{rl} has not resumed active work ({tl}) after repeated nudges; check in or reassign."
            ),
            now_ts=now_ts, ctx=ctx, step_id=st_id,
        )
        if act is not None:
            actions.append(act)
        elif blocked:
            deferred_to_specific = True

    # S4: Dangling pending_wake=1 or stale unread direct to_session message (O(1) scope prefetch).
    # v0.35 L2: never run S4 nudges against closing/closed/cancelled scopes.
    scope_is_open_s4 = str(scope.get("state") or "open").strip().lower() == "open" and not scope.get("closed_ts")
    unread_by_sid = (
        _nudges._prefetch_stale_unread_direct(conn, scope_id, float(now_ts - unread_mention_stale_s))
        if scope_is_open_s4
        else {}
    )
    _term_step_states_s4 = frozenset({"done", "skipped", "cancelled", "canceled", "archived"})

    woken_by_s4: set[str] = {str(a.get("target_session") or "") for a in actions}
    for m in (roster_rows if scope_is_open_s4 else ()):
        m_state = str(m.get("state") or "").lower()
        if m_state not in ("waiting", "idle", "sleeping", "error"):
            continue
        cs = str(m.get("child_session") or "")
        tip = str(m.get("tip_session_id") or "")
        if not cs or cs in woken_by_s4:
            continue
        if _discovery._session_is_live(scope_id, m, cs, rt, act_map, now_ts, ctx=ctx, root_swarm_id=root_id) or _discovery._has_queued_or_cooldown(scope_id, m, cs, rt):
            continue
        has_pw = int(m.get("pending_wake") or 0) == 1
        seen_stamp = m.get("last_seen_ts") or m.get("stopped_ts") or m.get("started_ts") or 0.0
        m_pid = int(m.get("owner_pid") or 0)
        turn_end_ts = float(m.get("last_turn_end_ts") or 0.0)
        boot_replay = (m_pid > 0 and m_pid != cur_pid) or (0.0 < turn_end_ts < _state._BOOT_TS)
        pw_ready = has_pw and (boot_replay or _member_age(scope_id, m, now_ts, seen_stamp, mono_ages=mono_ages, field="seen") > pending_wake_stale_s)
        direct_unread: list[dict[str, Any]] = []
        if not pw_ready:
            ids_set = {x for x in (cs, tip) if x}
            if unread_by_sid is not None:
                direct_unread = [um for key in ids_set for um in unread_by_sid.get(key, ())]
                if len(direct_unread) > 1:
                    direct_unread.sort(key=lambda um: int(um.get("id") or 0))
            else:
                unread = b.unread_mentions_for(conn, scope_id, cs, include_broadcast=False)
                direct_unread = [
                    um for um in unread
                    if str(um.get("to_session") or "") in ids_set
                    and float(um.get("ts") or 0.0) < now_ts - unread_mention_stale_s
                    and not (str(um.get("kind") or "") == "need_decision" and um.get("resolved_ts") is not None)
                    and not (str(um.get("kind") or "") == "steer" and um.get("steer_delivered_ts") is not None)
                ]
            # v0.35 L2: never nudge a member whose assigned steps are all terminal for info/wake_exempt echoes.
            if direct_unread:
                member_steps = [st for st in steps if str(st.get("child_session") or "") in ids_set]
                if member_steps and all(str(st.get("status") or "").strip().lower() in _term_step_states_s4 for st in member_steps):
                    direct_unread = [
                        um for um in direct_unread
                        if not um.get("wake_exempt")
                        and str(um.get("kind") or "").strip().lower() != "info"
                    ]
        if not pw_ready and not direct_unread:
            continue
        if pw_ready and replayed_roots is not None and root_id in replayed_roots:
            continue
        role_label = str(m.get("role_name") or cs[-8:])
        tier0 = "coordinator" if str(m.get("role_profile") or "").lower() in ("coordinator", "lead") else "worker"
        if cs in paused_member_sessions:
            # SILENT-05: waking a member whose every step sits in a paused pod restarts work
            # the operator froze; the message stays queued for the resume.
            paused_member_skips.add(cs)
            continue
        if pw_ready:
            msg = f"@{role_label}: resuming your interrupted turn."
            tick = 0
        else:
            newest = direct_unread[-1]
            tick = int(newest.get("id") or 0)
            sender_lbl = str(newest.get("sender_name") or "a teammate")
            msg = f"@{role_label}: you have an unread message from {sender_lbl}: {str(newest.get('body') or '')[:1000]}"
        act, blocked = _nudges._dispatch_with_ladder(
            conn, scope, root_scope, epoch,
            initial_target=cs, initial_scope_id=scope_id, initial_tier=tier0,
            rule="pending_wake_or_unread_mention",
            message=msg,
            escalated_message_fn=lambda _t, _tr, rl=role_label: (
                f"@{rl} has not responded to pending updates after repeated nudges; please check in."
            ),
            now_ts=now_ts, ctx=ctx, ticket=tick, use_replay=pw_ready,
        )
        if act is not None:
            actions.append(act)
            woken_by_s4.add(cs)
            # v0.35 L2: advance roster.last_wake_seq atomically on S4 direct_unread delivery so
            # the same stale message cannot re-fire 30s later.
            if not pw_ready and tick > 0:
                adv_fn = getattr(b, "roster_advance_wake_seq", None)
                if callable(adv_fn):
                    with contextlib.suppress(Exception):
                        adv_fn(conn, scope_id, cs, tick)
            if pw_ready and replayed_roots is not None:
                replayed_roots.add(root_id)
        elif blocked:
            deferred_to_specific = True

    # S5: Stale non-human escalation (>60s open on steps.escalation_json or messages.need_decision).
    handled_esc_mids: set[int] = set()
    for st in steps:
        if _is_superseded_step(st, steps):
            continue
        esc = _state._parse_json_obj(st.get("escalation_json"))
        if esc.get("state") != "open" or str(esc.get("audience") or "").lower() == "human":
            continue
        esc_mid = int(esc.get("msg_id") or 0)
        if esc_mid > 0:
            handled_esc_mids.add(esc_mid)
        st_id = int(st["step_id"])
        st_att = max(1, int(st.get("attempt") or 1))
        is_frozen_esc = bool(esc.get("frozen")) or ("frozen after" in str(esc.get("question") or "").lower())
        if is_frozen_esc and _state._is_freeze_notified(conn, scope_id, st_id, st_att):
            continue
        esc_ts = float(esc.get("updated_ts") or esc.get("created_ts") or 0.0)
        if esc_ts <= 0.0 or _state.stall_age_s(scope_id, f"esc:{st_id}", now_ts, esc_ts, allow_mono=mono_ages) < stale_esc_s:
            continue
        if st_id in paused_step_ids:
            # SILENT-05: a paused pod's escalation stays frozen instead of nagging the owner.
            paused_step_skips.add(st_id)
            continue
        asked_by = str(esc.get("asked_by") or st.get("child_session") or "")
        holder = str(esc.get("holder") or "")
        holder_m = (by_sid.get(holder) or b.member_row(conn, scope_id, holder)) if holder else None
        is_known_owner = holder in {x for x in (scope.get("owner_session"), root_owner) if x}
        need_reassign = (
            not holder
            or holder == b.OWNER
            or holder == asked_by
            or (holder_m is not None and str(holder_m.get("state") or "").lower() in ("retired", "spawning", "error"))
            or (holder_m is None and not is_known_owner)
        )
        t_scope = scope_id
        t_tier = "coordinator"
        if need_reassign:
            excl_s = {x for x in (asked_by, holder) if x}
            new_h, t_scope, t_tier = _nudges._resolve_unsticker_target(conn, scope, root_scope, exclude=excl_s)
            if new_h:
                holder = new_h
                esc["holder"] = holder
                esc["updated_ts"] = now_ts

                def _upd_esc_tx(_sid: int = st_id, _esc: dict[str, Any] = dict(esc)) -> None:
                    conn.execute(
                        "UPDATE steps SET escalation_json=? WHERE scope_id=? AND step_id=?",
                        (json.dumps(_esc, ensure_ascii=False), scope_id, _sid),
                    )

                b._run_immediate(conn, _upd_esc_tx)
                holder_m = by_sid.get(holder) or b.member_row(conn, scope_id, holder)
        if not holder:
            continue
        if holder_m is not None:
            if _discovery._session_is_live(scope_id, holder_m, holder, rt, act_map, now_ts, ctx=ctx, root_swarm_id=root_id) or _discovery._has_queued_or_cooldown(scope_id, holder_m, holder, rt):
                continue
            t_tier = "primary" if holder == root_owner else "coordinator"
        else:
            if _discovery._is_fresh_activity(act_map.get(holder), now_ts, ctx=ctx) or _discovery._has_live_stream_activity(holder, now_ts, ctx=ctx) or holder in (rt.get("active_sessions") or ()):
                continue
            t_tier = "primary" if holder == root_owner else "coordinator"
        q_txt = str(esc.get("question") or "")[:1000]
        asker_lbl = str(st.get("name") or "a teammate")
        resolve_hint = f"resolves={esc_mid}" if esc_mid > 0 else "your response"
        msg = f"A question from {asker_lbl} is waiting on a decision: {q_txt}. Reply via hive_post ({resolve_hint})."
        act, blocked = _nudges._dispatch_with_ladder(
            conn, scope, root_scope, epoch,
            initial_target=holder, initial_scope_id=t_scope, initial_tier=t_tier,
            rule="stale_non_human_escalation",
            message=msg,
            now_ts=now_ts, ctx=ctx, step_id=st_id, ticket=esc_mid,
        )
        if act is not None:
            if is_frozen_esc and not str(act.get("rule") or "").endswith("_undelivered"):
                _state._mark_freeze_notified(conn, scope_id, st_id, st_att, now_ts)
            actions.append(act)
        elif blocked:
            deferred_to_specific = True

    stale_msgs = conn.execute(
        "SELECT * FROM messages WHERE scope_id=? AND kind='need_decision' AND resolved_ts IS NULL"
        " AND lower(COALESCE(audience, ''))!='human' AND ts < ? ORDER BY id ASC",
        (scope_id, now_ts - stale_esc_s),
    ).fetchall()
    steps_by_id = {int(s["step_id"]): s for s in steps}
    for r in stale_msgs:
        mid = int(r["id"])
        if mid in handled_esc_mids:
            continue
        body_s = str(r["body"] or "")
        if "frozen after" in body_s.lower():
            import re as _re
            m_f = _re.search(r"step\s*#?\s*(\d+)", body_s, _re.IGNORECASE)
            if m_f:
                f_sid = int(m_f.group(1))
                f_att = max(1, int((steps_by_id.get(f_sid) or {}).get("attempt") or 1))
                if _state._is_freeze_notified(conn, scope_id, f_sid, f_att):
                    continue
        sender = str(r["sender_session"] or "")
        raw_to = str(r["to_session"] or "")
        raw_aud = str(r["audience"] or "").lower()
        holder = raw_to
        if holder and holder in paused_member_sessions:
            # SILENT-05: the holder's pod is paused, so this decision is not an orphan.
            paused_member_skips.add(holder)
            continue
        holder_m = by_sid.get(holder) if holder else None
        is_known_owner = holder in {x for x in (scope.get("owner_session"), root_owner) if x}
        need_pick = (
            not holder
            or holder == b.OWNER
            or holder == sender
            or (holder_m is not None and str(holder_m.get("state") or "").lower() in ("retired", "spawning", "error"))
            or (holder_m is None and not is_known_owner)
        )
        t_scope = scope_id
        t_tier = "primary" if (holder == root_owner or raw_aud == "primary") else "coordinator"
        if need_pick:
            excl_s = {x for x in (sender, raw_to) if x}
            if raw_aud == "primary" and root_owner:
                holder, t_scope, t_tier = root_owner, root_id, "primary"
            else:
                holder, t_scope, t_tier = _nudges._resolve_unsticker_target(conn, scope, root_scope, exclude=excl_s)
            holder_m = by_sid.get(holder) if holder else None
        if not holder:
            continue
        if holder_m is not None:
            if _discovery._session_is_live(scope_id, holder_m, holder, rt, act_map, now_ts, ctx=ctx, root_swarm_id=root_id) or _discovery._has_queued_or_cooldown(scope_id, holder_m, holder, rt):
                continue
        elif _discovery._is_fresh_activity(act_map.get(holder), now_ts, ctx=ctx) or _discovery._has_live_stream_activity(holder, now_ts, ctx=ctx) or holder in (rt.get("active_sessions") or ()):
            continue
        sender_lbl = str(r["sender_name"] or "a teammate")
        msg = f"Unresolved decision from {sender_lbl}: {body_s[:1000]} (reply via hive_post with resolves={mid})."
        act, blocked = _nudges._dispatch_with_ladder(
            conn, scope, root_scope, epoch,
            initial_target=holder, initial_scope_id=t_scope, initial_tier=t_tier,
            rule="stale_non_human_escalation",
            message=msg,
            now_ts=now_ts, ctx=ctx, ticket=mid,
        )
        if act is not None:
            if "frozen after" in body_s.lower() and not str(act.get("rule") or "").endswith("_undelivered"):
                import re as _re
                m_f = _re.search(r"step\s*#?\s*(\d+)", body_s, _re.IGNORECASE)
                if m_f:
                    f_sid = int(m_f.group(1))
                    f_att = max(1, int((steps_by_id.get(f_sid) or {}).get("attempt") or 1))
                    _state._mark_freeze_notified(conn, scope_id, f_sid, f_att, now_ts)
            actions.append(act)
        elif blocked:
            deferred_to_specific = True

    # SILENT-04: an epoch whose every task finished is advanced by the sweep when no caller
    # did it, so multi-round campaigns keep moving without the coordinator LLM choosing to.
    camp_act = _discovery.maybe_advance_campaign_epoch(
        conn, scope, root_scope,
        [s for s in steps if not _is_superseded_step(s, steps)],
        now_ts=now_ts, root_id=root_id,
    )
    if camp_act is not None:
        actions.append(camp_act)

    # S2: All-parked open scope recovery (only if no S1/S3/S4/S5 rule already fired or owns backoff).
    if not actions and not deferred_to_specific and not busy_child_scopes:
        any_worker_busy = any(
            str(m.get("state") or "").lower() != "retired"
            and (
                _discovery._session_is_live(scope_id, m, str(m.get("child_session") or ""), rt, act_map, now_ts, ctx=ctx, root_swarm_id=root_id)
                or _discovery._has_queued_or_cooldown(scope_id, m, str(m.get("child_session") or ""), rt)
            )
            for m in roster_rows
        )
        owner_busy = bool(
            root_owner
            and (
                _discovery._is_fresh_activity(act_map.get(root_owner), now_ts, ctx=ctx)
                or _discovery._has_live_stream_activity(root_owner, now_ts, ctx=ctx)
                or root_owner in {str(x) for x in (rt.get("active_sessions") or ()) if x}
                or root_owner in {str(x) for x in (rt.get("subagent_registry_active") or ()) if x}
            )
        )
        if not any_worker_busy and not owner_busy and _scope_idle_age(conn, scope, now_ts, mono_ages=mono_ages) > all_parked_stale_s:
            active_view = [s for s in steps if not _is_superseded_step(s, steps)]
            non_skipped = [s for s in active_view if s.get("status") != "skipped"]
            all_done = bool(active_view) and all(s.get("status") == "done" for s in non_skipped)
            stranded_all = [s for s in active_view if s.get("status") in ("pending", "active", "waiting", "failed", "blocked")]
            # SILENT-05: unfinished work inside a paused pod is deliberately idle. It is never
            # reported as "stranded", so the all-parked rule cannot nag the owner about it.
            stranded = []
            for s in stranded_all:
                sid_p = int(s.get("step_id") or 0)
                if sid_p in paused_step_ids:
                    paused_step_skips.add(sid_p)
                else:
                    stranded.append(s)
            u_target, u_scope, u_tier = _nudges._resolve_unsticker_target(conn, scope, root_scope)
            if u_target:
                spec_s2 = _state._parse_json_obj(scope.get("loop_spec_json"))
                # EL-22 (SD-02): primary_parked_async=True means Primary EXPECTS an async wake!
                # Only suppress S2 for explicit user_stopped or an actively blocking sync_baton wait thread.
                user_stopped_s2 = u_tier == "primary" and bool(spec_s2.get("user_stopped"))
                if u_tier == "primary" and (
                    user_stopped_s2
                    or _discovery._sync_wait_active(scope_id)
                    or (root_id != scope_id and _discovery._sync_wait_active(root_id))
                ):
                    _discovery._notify_sync_baton(scope_id, reason="watchdog_s2_primary_gated")
                elif all_done:
                    summary = _step_summary_text(scope, active_view)
                    msg = f"The team finished all tasks ({summary}). Review the work, update the user, and close the swarm when ready."
                    act, _ = _nudges._dispatch_with_ladder(
                        conn, scope, root_scope, epoch,
                        initial_target=u_target, initial_scope_id=u_scope, initial_tier=u_tier,
                        rule="all_parked_scope_ready",
                        message=msg,
                        now_ts=now_ts, ctx=ctx,
                    )
                    if act is not None:
                        actions.append(act)
                elif stranded or not steps:
                    if stranded:
                        st_brief = ", ".join(f"{s.get('name') or s.get('role_profile') or 'task'} ({s.get('status')})" for s in stranded[:12])
                        msg = f"No teammates are currently active, and these tasks still need attention: {st_brief}."
                    else:
                        msg = "The team is idle with no active teammates or pending tasks. Assign follow-up work or close the swarm."
                    act, _ = _nudges._dispatch_with_ladder(
                        conn, scope, root_scope, epoch,
                        initial_target=u_target, initial_scope_id=u_scope, initial_tier=u_tier,
                        rule="all_parked_stranded_steps",
                        message=msg,
                        now_ts=now_ts, ctx=ctx,
                    )
                    if act is not None:
                        actions.append(act)

    # SILENT-05 diagnostics: report *only* the paused work a rule would otherwise have
    # acted on, so the board/liveness view can read "intentionally idle", not "orphan".
    if paused_step_skips or paused_member_skips:
        diag = {
            "rule": _discovery.PAUSED_POD_RULE,
            "diagnostic": True,
            "scope_id": scope_id,
            "root_swarm_id": root_id,
            "paused_pods": sorted(paused_labels),
            "step_ids": sorted(paused_step_skips),
            "member_sessions": sorted(paused_member_skips),
            "note": "paused pod(s): these steps are intentionally idle, not orphans",
            "ts": float(now_ts),
        }
        actions.append(diag)
        with _state._STATE_LOCK:
            _state._STATS["paused_pod_scopes"] = int(_state._STATS.get("paused_pod_scopes") or 0) + 1
            _state._STATS["last_paused_pod"] = diag
    return actions


def _wake_due_quota_timers(conn: sqlite3.Connection, *, ctx: Any = None, now: float | None = None) -> list[dict[str, Any]]:
    """Wave 28.2A: fire ``paused_quota_timer`` wakes via ``_host/quota_bridge`` (fail-open)."""
    qb: Any = None
    with contextlib.suppress(Exception):
        from .._host import quota_bridge as qb  # type: ignore[import-not-found]
    if qb is None:
        with contextlib.suppress(Exception):
            import importlib

            qb = importlib.import_module("_host.quota_bridge")
    fn = getattr(qb, "wake_due_quota_pauses", None) if qb is not None else None
    if not callable(fn):
        return []
    try:
        return list(
            fn(conn, ctx=ctx, now=now, bus_mod=_state._bus(), loop_driver=_state._loop_driver()) or []
        )
    except Exception as exc:  # noqa: BLE001 - one alarm must never break the sweep
        _state._log.debug("watchdog quota wake pass skipped: %s", exc)
        return []


def _scope_key(scope: dict[str, Any]) -> tuple[float, float, str]:
    """Deterministic resume-cursor key; matches ``ORDER BY depth, created_ts`` plus scope_id."""
    return (float(scope.get("depth") or 0.0), float(scope.get("created_ts") or 0.0), str(scope.get("scope_id") or ""))


def _sweep_db_key(conn: sqlite3.Connection) -> str:
    """Per-partition cursor key so one partition's resume cursor never skips another's scopes."""
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
        path = str(row[2] or "") if row is not None else ""
    except sqlite3.Error:
        path = ""
    return os.path.normcase(os.path.abspath(path)) if path else ""


#: Reason recorded on every scope the watchdog reopens (never fabricates verification).
CLOSING_RECONCILE_REASON = "watchdog recovered a scope stranded in closing"


def reconcile_closing_conn(conn: sqlite3.Connection, *, reason: str = CLOSING_RECONCILE_REASON) -> list[str]:
    """Reopen scopes stranded in ``state='closing'`` on one already-open connection.

    The bus reconciler only restores ``scopes.state`` (and clears the in-process mark), so
    steps, verdicts, evidence and artifacts are never rewritten: a retried close still has
    to pass every verification gate from scratch. A close that is genuinely in flight in
    this process (live closing mark) is reported as skipped and never stolen. Never raises.
    """
    b = _state._bus()
    fn = getattr(b, "scope_reconcile_stuck_closing", None) if b is not None else None
    if not callable(fn):
        return []
    try:
        res = fn(conn, reason=reason)
    except Exception as exc:  # noqa: BLE001 - recovery must never kill the sweep pass
        _state._log.debug("watchdog stuck-closing reconcile skipped: %s", exc)
        return []
    recovered = [str(x) for x in (res.get("recovered") or []) if x] if isinstance(res, dict) else []
    if recovered:
        for rec_sid in recovered:
            _discovery._notify_sync_baton(rec_sid, reason="watchdog_reopened_closing")
        _state._log.info(
            "watchdog reopened %d scope(s) stranded in closing: %s",
            len(recovered),
            ", ".join(recovered[:8]),
        )
        with _state._STATE_LOCK:
            _state._STATS["closing_recovered"] = int(_state._STATS.get("closing_recovered") or 0) + len(recovered)
    return recovered


_closing_partition_paths = _retention._closing_partition_paths
_db_has_closing_scope = _retention._db_has_closing_scope


def reconcile_stuck_closing_partitions(*, reason: str = CLOSING_RECONCILE_REASON) -> dict[str, Any]:
    """Boot/periodic pass: reopen scopes stranded in 'closing' in every visible partition.

    ``discovery._sweep_once_from_disk`` only selects partitions that hold an **open** scope,
    so a partition whose only work is a two-phase close that died between phase 1 and phase 2
    was never swept and needed an explicit close/reopen. This pass closes that gap: it probes
    each partition read-only, then reopens the orphaned rows through the bus reconciler.
    Bounded by the shared sweep lock, so it can never race a concurrent sweep. Never raises.
    """
    out: dict[str, Any] = {"recovered": [], "partitions": [], "skipped": ""}
    try:
        b = _state._bus()
        if b is None:
            out["skipped"] = "no_bus"
            return out
        if _state._STOP_EVENT.is_set():
            out["skipped"] = "stopping"
            return out
        targets = [p for p in _closing_partition_paths() if _db_has_closing_scope(p)]
        out["partitions"] = list(targets)
        if not targets:
            return out
        token = _state.sweep_lock_acquire(
            stale_after_s=max(30.0, float(_state.sweep_budget_s()) * 6.0)
        )
        if not token:
            # Another sweep owns the bus right now; the next tick retries.
            out["skipped"] = "sweep_lock_held"
            return out
        try:
            for target_db in targets:
                if _state._STOP_EVENT.is_set():
                    break
                conn: sqlite3.Connection | None = None
                dir_token = _state.sidecar_dir_set(os.path.dirname(os.path.abspath(str(target_db))))
                try:
                    conn = b.connect(target_db, pooled=False)
                    out["recovered"].extend(reconcile_closing_conn(conn, reason=reason))
                except Exception as exc:  # noqa: BLE001 - one bad partition never stops the pass
                    _state._log.debug("watchdog closing reconcile failed (%s): %s", target_db, exc)
                finally:
                    _state.sidecar_dir_reset(dir_token)
                    if conn is not None:
                        with contextlib.suppress(Exception):
                            conn.close()
        finally:
            _state.sweep_lock_release(token)
    except Exception as exc:  # noqa: BLE001 - a boot/periodic sweep must never raise
        _state._log.debug("watchdog closing-partition sweep skipped: %s", exc)
        out["skipped"] = f"error:{exc}"
    return out


def run_once(
    conn: sqlite3.Connection,
    *,
    ctx: Any = None,
    now: float | None = None,
    runtime_snapshot: dict[str, Any] | None = None,
    live_activity: dict[str, Any] | None = None,
    budget_s: float | None = None,
    cursor: tuple[float, float, str] | None = None,
    use_cursor: bool = True,
) -> list[dict[str, Any]]:
    """Run one *bounded* self-healing watchdog sweep pass.

    ``budget_s`` caps the pass in monotonic seconds (default ``watchdog_sweep_budget_s`` /
    ``state.SWEEP_BUDGET_S``, chosen to fit inside one ``POLL_DEFAULT_S`` 10s interval) so a
    partition with thousands of open scopes can never exceed the poll window and degrade
    stall detection. The pass stops on the budget and records a resume cursor, so the next
    tick continues after the last visited scope and every scope still gets visited (worst
    case one extra tick of latency instead of an unbounded sweep). One scope always runs per
    pass, so the cursor cannot deadlock progress.
    """
    if _state._STOP_EVENT.is_set():
        return []
    b = _state._bus()
    if b is None:
        return []
    explicit_clock = now is not None
    mono_ages = not explicit_clock
    now_ts = float(now) if explicit_clock else time.time()
    eff_ctx = ctx if ctx is not None else _state._get_ctx()
    rt, shutting_down = _discovery._runtime_snapshot(runtime_snapshot)
    if shutting_down:
        return []
    act_map = _discovery._live_activity_map(live_activity)
    deadline = _state.sweep_deadline(eff_ctx, budget_s)
    db_key = _sweep_db_key(conn)
    cur_cursor = cursor if cursor is not None else (_state.sweep_cursor_get(db_key) if use_cursor else None)

    sweep_fn = getattr(b, "sweep_expired_claims", None)
    if callable(sweep_fn):
        try:
            sweep_fn(conn)
        except Exception as exc:
            _state._log.debug("watchdog sweep_expired_claims skipped: %s", exc)

    try:
        _retention.maybe_passive_wal_checkpoint(conn, now=now_ts)
    except Exception as exc:
        _state._log.debug("watchdog passive WAL maintenance skipped: %s", exc)

    _retention._maybe_retention_pass(conn)

    # A scope stranded in 'closing' by a crashed two-phase close is invisible to the open-scope
    # query below. Reopen it first so this same pass can heal it and it never sits wedged until
    # someone retries a close by hand. Steps/verdicts/evidence are untouched by design.
    reconcile_closing_conn(conn)

    open_scopes = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM scopes WHERE state='open' AND closed_ts IS NULL ORDER BY depth ASC, created_ts ASC"
        ).fetchall()
    ]
    open_scopes.sort(key=_scope_key)
    all_actions: list[dict[str, Any]] = []
    # Wave 28.2A: persisted paused_quota_timer alarms fire at reset_at + 60s even when the
    # scope's watchdog is muted (the pause itself mutes stall rules, not the alarm clock).
    with contextlib.suppress(Exception):
        all_actions.extend(_wake_due_quota_timers(conn, ctx=eff_ctx, now=now_ts))
    replayed_roots: set[str] = set()
    truncated = False
    visited = 0
    for scope in open_scopes:
        if _state._STOP_EVENT.is_set():
            break
        key = _scope_key(scope)
        if use_cursor and cur_cursor is not None and key <= cur_cursor:
            continue
        if visited and _state.sweep_budget_exhausted(deadline):
            truncated = True
            break
        root_id = str(scope.get("root_swarm_id") or scope["scope_id"])
        root_scope = b.scope_get(conn, root_id) or scope
        acts = _run_scope(
            conn,
            scope,
            root_scope,
            ctx=eff_ctx,
            now_ts=now_ts,
            rt=rt,
            act_map=act_map,
            replayed_roots=replayed_roots,
            mono_ages=mono_ages,
        )
        all_actions.extend(acts)
        visited += 1
        cur_cursor = key

    next_cursor = cur_cursor if truncated else None
    if use_cursor and cursor is None:
        _state.sweep_cursor_set(db_key, next_cursor)
    _state.sweep_note(truncated, next_cursor, visited)

    with _state._STATE_LOCK:
        _state._STATS["sweeps"] += 1
        _state._STATS["actions"] += len(all_actions)
        _state._STATS["last_sweep_ts"] = now_ts
        _state._STATS["last_error"] = ""
        if all_actions:
            _state._STATS["last_actions"] = list(all_actions[-25:])
    return all_actions
