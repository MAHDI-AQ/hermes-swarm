"""Subagent start/stop, post_compaction, session end/reset, and agent_loop_stopped lifecycle hooks."""

from __future__ import annotations

import contextlib
import inspect
import json
import os
import re
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .facade import import_plugin_module as _import_plugin_module

_event_hub = _import_plugin_module(__package__, "event_hub")
_ig = _import_plugin_module(__package__, "intent_guard")
_policies = _import_plugin_module(__package__, "policies")
_rs = _import_plugin_module(__package__, "runtime_state")
from .opt_in import _rearm_put, logger
from .tier3_oracle import _PENDING_APPROVAL_LOCK, _PENDING_INTERACTIVE_APPROVALS
from .telemetry_budget import _clear_failure_streak_for_session
from .post_tool import _flush_pending_evidence, _step_has_open_escalation


_capacity_sentinel = object()
_capacity_cache: Any = _capacity_sentinel


def _capacity_module() -> Any:
    """Import the logical capacity governor (``_bus/capacity.py``) fail-safe."""
    global _capacity_cache
    if _capacity_cache is _capacity_sentinel:
        try:
            _capacity_cache = _import_plugin_module(__package__, "_bus.capacity")
        except Exception:
            _capacity_cache = None
    return _capacity_cache


def _step_packet(step: Any) -> dict[str, Any]:
    if not isinstance(step, Mapping):
        return {}
    raw = step.get("work_packet_json")
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except Exception:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    packet = step.get("work_packet")
    return packet if isinstance(packet, dict) else {}


def _capacity_agent_id(step: Any, scope_id: str, session_id: str) -> str:
    cap = _capacity_module()
    if cap is None:
        return ""
    explicit = str(_step_packet(step).get("capacity_agent_id") or "").strip()
    if explicit:
        return explicit
    # A step can be cleared/marked failed before the stop hook runs; the session
    # binding created on subagent_start is the durable identity.
    bound = cap.REGISTRY.agent_for(session_id) if session_id else None
    if bound and str(bound[0]) == str(scope_id or ""):
        return str(bound[1])
    try:
        step_id = int((step or {}).get("step_id") or 0)
    except Exception:
        step_id = 0
    return str(cap.agent_key(scope_id, step_id, session_id))


def _capacity_on_start(
    *,
    root_swarm_id: str,
    scope_id: str,
    session_id: str,
    step: Any,
    role_profile: str,
) -> None:
    """Heartbeat an admitted lease or re-admit (unpark) a woken teammate."""
    cap = _capacity_module()
    if cap is None or not root_swarm_id or not scope_id:
        return
    try:
        agent_id = _capacity_agent_id(step, scope_id, session_id)
        if not agent_id:
            return
        cap.attach_session(
            root_swarm_id,
            agent_id,
            session_id=session_id,
            role=str(role_profile or ""),
            slot_class=cap.slot_class_for(role_profile),
        )
    except Exception as exc:
        logger.debug("capacity attach skipped: %s", exc)


def _capacity_on_stop(
    *,
    root_swarm_id: str,
    scope_id: str,
    session_id: str,
    step: Any,
    role_profile: str,
    mode: str,
) -> None:
    """Park / retire / expire the logical session when a teammate stops."""
    cap = _capacity_module()
    if cap is None or not root_swarm_id:
        return
    try:
        agent_id = _capacity_agent_id(step, scope_id, session_id)
        if not agent_id:
            return
        cap.release_agent(root_swarm_id, agent_id, mode=mode, session_id=session_id)
    except Exception as exc:
        logger.debug("capacity release skipped: %s", exc)



def _sweep_lane_orphans(
    ld: Any,
    scope_id: str,
    session_ids: Any,
    *,
    reason: str = "lane_retired",
) -> dict[str, Any]:
    """Reap OS processes a departing lane left behind (OS-05b).

    A retired/cancelled lane may have started a headless browser that double-forked or
    ``setsid``-ed away from its launcher, so the PPID/process-group tree kill can no longer
    see it. The lane marker injected into the lane's spawns can, and is the only signal that
    survives the escape. A parked teammate is *not* swept: its background processes are still
    the lane's work.
    """
    fn = getattr(ld, "sweep_lane_processes", None) if ld is not None else None
    sid = str(scope_id or "").strip()
    if not callable(fn) or not sid:
        return {}
    sessions = tuple(
        dict.fromkeys(str(x or "").strip() for x in (session_ids or ()) if str(x or "").strip())
    )
    try:
        res = fn(sid, sessions, reason=reason, grace_s=0.0)
    except Exception as exc:
        logger.debug("lane process sweep skipped (%s): %s", sid, exc)
        return {}
    if isinstance(res, dict) and int(res.get("killed") or 0):
        logger.info("reaped %s detached lane process(es) in %s (%s)", res.get("killed"), sid, reason)
    return res if isinstance(res, dict) else {}


_GOAL_STEP_TAG_RE = re.compile(r"^\[([A-Za-z0-9_.:-]{2,96})#(\d+)\]\s*")
_CRASH_DEPART_STATUSES = frozenset(
    {
        "failed", "fail", "error", "crashed", "crash", "timeout", "timed_out", "interrupted",
        "cancelled", "canceled", "aborted", "killed", "max_iterations", "exhausted", "turn_limit",
    }
)
_LEGACY_ROLE_HINTS: dict[str, str] = {
    "sub-coder": "coder",
    "scout": "researcher",
    "orchestrator": "coordinator",
    "lead": "coordinator",
}


def _infer_role_profile(child_role: str, has_spawner_member: bool) -> str:
    raw = (child_role or "").strip().lower()
    if raw in _LEGACY_ROLE_HINTS:
        return _LEGACY_ROLE_HINTS[raw]
    if raw and raw not in _rs._GENERIC_ROLES:
        return _policies.resolve_role_profile(raw).name
    return "coder" if has_spawner_member else "coordinator"


def _claim_concrete_allowed_paths(
    conn: Any,
    scope_id: str,
    holder_session: str,
    allowed_paths: list[str],
    *,
    role_profile: str,
) -> list[str]:
    rp_low = str(role_profile or "").strip().lower()
    if _policies.is_coordinator_role(rp_low):
        return []
    concrete = [p for p in allowed_paths if p and not any(ch in p for ch in "*?[")]
    if not concrete:
        return []
    upsert_fn = getattr(_rs._bus_mod(), "claim_upsert", None)
    if not callable(upsert_fn):
        return []
    warnings: list[str] = []
    for path in concrete:
        try:
            res = upsert_fn(
                conn,
                scope_id,
                path,
                holder_session,
            )
            if isinstance(res, Mapping) and (res.get("conflict") or res.get("ok") is False):
                warnings.append(path)
        except Exception as exc:
            logger.debug("claim_upsert on subagent_start skipped for %s: %s", path, exc)
    return warnings


def _on_subagent_start(
    *,
    parent_session_id: str = "",
    parent_turn_id: str = "",
    parent_subagent_id: Any = None,
    child_session_id: Any = None,
    child_subagent_id: Any = None,
    child_role: str = "",
    child_goal: Any = None,
    **kwargs: Any,
) -> None:
    if not parent_session_id or not child_session_id:
        return
    parent_sid = str(parent_session_id)
    child_sid = str(child_session_id)
    sub_id_str = str(child_subagent_id or "")
    db_file = _rs._resolve_hook_db_path(parent_sid) or ""
    if _rs._is_default_open() and (not db_file or _rs._db_missing_for_default_open(db_file)):
        _rs._record_live_llm_session(child_sid)
        return
    conn, must_close = _rs._open_hook_conn(parent_sid)
    if conn is None:
        _rs._record_live_llm_session(child_sid)
        return
    try:
        goal = _rs._coerce_text(child_goal, 1000)
        tag_match = _GOAL_STEP_TAG_RE.match(goal)
        tagged_scope = tag_match.group(1) if tag_match else ""
        tagged_step_id = int(tag_match.group(2)) if tag_match else None

        scope_id = str(kwargs.get("scope_id") or "")
        if scope_id and not _rs._is_session_authorized_for_scope(conn, scope_id, parent_sid):
            scope_id = ""
        target_step_id: int | None = tagged_step_id if (scope_id and tagged_scope == scope_id) else None
        sub_registered = False
        if not scope_id and tagged_scope and _rs._is_session_authorized_for_scope(conn, tagged_scope, parent_sid):
            sc_tag = _rs._scope_get(conn, tagged_scope)
            if sc_tag is not None and str(sc_tag.get("state") or "") == "open" and not sc_tag.get("closed_ts"):
                scope_id = tagged_scope
                target_step_id = tagged_step_id
        if not scope_id:
            cand_child_sc = _rs._resolve_scope_for_session(conn, child_sid) or ""
            if cand_child_sc and _rs._is_session_authorized_for_scope(conn, cand_child_sc, parent_sid):
                scope_id = cand_child_sc
        if not scope_id and sub_id_str:
            try:
                rows_sub = conn.execute(
                    "SELECT r.scope_id FROM roster r JOIN scopes s ON r.scope_id=s.scope_id "
                    "WHERE r.subagent_id=? AND r.state!='retired' AND s.state='open' AND s.closed_ts IS NULL "
                    "ORDER BY r.started_ts DESC",
                    (sub_id_str,),
                ).fetchall()
                for r_sub in rows_sub:
                    cand_sc = str(r_sub["scope_id"])
                    if _rs._is_session_authorized_for_scope(conn, cand_sc, parent_sid):
                        scope_id = cand_sc
                        sub_registered = True
                        break
            except Exception:
                pass
        if not scope_id and sub_id_str:
            try:
                rows_st = conn.execute(
                    "SELECT st.scope_id, st.step_id FROM steps st JOIN scopes s ON st.scope_id=s.scope_id "
                    "WHERE st.subagent_id=? AND s.state='open' AND s.closed_ts IS NULL",
                    (sub_id_str,),
                ).fetchall()
                for sub_row in rows_st:
                    cand_sc = str(sub_row["scope_id"])
                    if _rs._is_session_authorized_for_scope(conn, cand_sc, parent_sid):
                        scope_id = cand_sc
                        target_step_id = int(sub_row["step_id"])
                        sub_registered = True
                        break
            except Exception:
                pass
        if not scope_id:
            scope_id = _rs._resolve_scope_for_session(conn, parent_sid, prefer_owned=True) or ""
        if not scope_id:
            _rs._record_live_llm_session(child_sid)
            return

        declared = str(child_role or "").strip()
        existing_member = _rs._roster_row(conn, scope_id, child_sid)
        if existing_member is None and sub_id_str:
            try:
                r_row = conn.execute(
                    "SELECT * FROM roster WHERE scope_id=? AND subagent_id=? AND state!='retired' "
                    "ORDER BY started_ts DESC LIMIT 1",
                    (scope_id, sub_id_str),
                ).fetchone()
                if r_row is not None:
                    existing_member = dict(r_row)
                    sub_registered = True
            except Exception:
                existing_member = None
        if existing_member is None and not sub_registered and sub_id_str:
            try:
                if conn.execute("SELECT 1 FROM steps WHERE scope_id=? AND subagent_id=? LIMIT 1", (scope_id, sub_id_str)).fetchone() is not None:
                    sub_registered = True
            except Exception:
                pass
        pending_placeholder = False
        if existing_member is None and not tagged_scope and not target_step_id and not sub_registered and declared:
            try:
                if (
                    conn.execute(
                        "SELECT 1 FROM roster WHERE scope_id=? AND state='spawning' AND lower(role_name)=lower(?) LIMIT 1",
                        (scope_id, declared),
                    ).fetchone() is not None
                    or conn.execute(
                        "SELECT 1 FROM steps WHERE scope_id=? AND status='pending' "
                        "AND (lower(name)=lower(?) OR lower(COALESCE(lane_key,''))=lower(?)) LIMIT 1",
                        (scope_id, declared, declared),
                    ).fetchone() is not None
                ):
                    pending_placeholder = True
            except Exception:
                pass
        if not (tagged_scope or existing_member is not None or target_step_id or sub_registered or pending_placeholder):
            _rs._record_live_llm_session(child_sid)
            return

        step: dict[str, Any] | None = None
        bus_m = _rs._bus_mod()
        cas_fn = getattr(bus_m, "step_claim_cas", None)
        is_existing_live = bool(existing_member and str(existing_member.get("state") or "") not in ("spawning", "retired"))
        claim_sid = str(existing_member["child_session"]) if is_existing_live else child_sid
        should_try_claim = True
        if is_existing_live and not target_step_id:
            try:
                existing_role = str(existing_member.get("role_name") or "").strip()
                match_row = conn.execute(
                    "SELECT step_id FROM steps WHERE scope_id=? AND status='pending' AND ("
                    "(?!='' AND subagent_id=?) OR child_session=? OR (?!='' AND lower(name)=lower(?))"
                    ") ORDER BY step_id ASC LIMIT 1",
                    (scope_id, sub_id_str, sub_id_str, claim_sid, existing_role, existing_role),
                ).fetchone()
                if match_row is not None:
                    target_step_id = int(match_row["step_id"] if isinstance(match_row, Mapping) or hasattr(match_row, "keys") else match_row[0])
                else:
                    should_try_claim = False
            except Exception:
                should_try_claim = False
        if should_try_claim and callable(cas_fn):
            try:
                step = cas_fn(conn, scope_id, claim_sid, declared, subagent_id=sub_id_str or None, step_id=target_step_id)
            except TypeError:
                try:
                    step = cas_fn(conn, scope_id, claim_sid, declared, subagent_id=sub_id_str or None)
                except TypeError:
                    try:
                        step = cas_fn(conn, scope_id, claim_sid, declared)
                    except Exception:
                        step = None
                except Exception:
                    step = None
            except Exception:
                step = None

        if step is None:
            try:
                if target_step_id:
                    s_row = conn.execute("SELECT * FROM steps WHERE scope_id=? AND step_id=? LIMIT 1", (scope_id, int(target_step_id))).fetchone()
                    if s_row is not None:
                        step = dict(s_row)
                if step is None and sub_id_str:
                    s_row = conn.execute("SELECT * FROM steps WHERE scope_id=? AND subagent_id=? ORDER BY step_id DESC LIMIT 1", (scope_id, sub_id_str)).fetchone()
                    if s_row is not None:
                        step = dict(s_row)
                if step is None:
                    step = _rs._step_for_session(conn, scope_id, claim_sid)
                if step is None and declared:
                    s_row = conn.execute(
                        "SELECT * FROM steps WHERE scope_id=? AND status IN ('active','waiting','pending') "
                        "AND (lower(name)=lower(?) OR lower(COALESCE(lane_key,''))=lower(?)) "
                        "AND (child_session IS NULL OR child_session IN ('', ?, ?) OR child_session LIKE 'pending-%') ORDER BY step_id DESC LIMIT 1",
                        (scope_id, declared, declared, claim_sid, child_sid),
                    ).fetchone()
                    if s_row is not None:
                        step = dict(s_row)
            except Exception:
                pass

        if existing_member is None and step:
            pending_child = str(step.get("child_session") or "").strip()
            if pending_child.startswith("pending-"):
                try:
                    ph_row = conn.execute("SELECT * FROM roster WHERE scope_id=? AND state='spawning' AND child_session=? LIMIT 1", (scope_id, pending_child)).fetchone()
                    if ph_row is not None:
                        existing_member = dict(ph_row)
                except Exception:
                    pass
        if existing_member is None and step and str(step.get("subagent_id") or "").strip():
            try:
                ph_row = conn.execute("SELECT * FROM roster WHERE scope_id=? AND state='spawning' AND subagent_id=? LIMIT 1", (scope_id, str(step["subagent_id"]))).fetchone()
                if ph_row is not None:
                    existing_member = dict(ph_row)
            except Exception:
                pass
        if existing_member is None and step and str(step.get("lane_key") or "").strip():
            try:
                ph_row = conn.execute("SELECT * FROM roster WHERE scope_id=? AND state='spawning' AND lower(role_name)=lower(?) ORDER BY started_ts DESC LIMIT 1", (scope_id, str(step["lane_key"]).strip())).fetchone()
                if ph_row is not None:
                    existing_member = dict(ph_row)
            except Exception:
                pass
        if existing_member is None and step and step.get("name"):
            try:
                ph_row = conn.execute("SELECT * FROM roster WHERE scope_id=? AND state='spawning' AND lower(role_name)=lower(?) ORDER BY started_ts DESC LIMIT 1", (scope_id, str(step["name"]))).fetchone()
                if ph_row is not None:
                    existing_member = dict(ph_row)
            except Exception:
                pass
        if existing_member is None and declared:
            try:
                ph_row = conn.execute("SELECT * FROM roster WHERE scope_id=? AND state='spawning' AND lower(role_name)=lower(?) ORDER BY started_ts DESC LIMIT 1", (scope_id, declared)).fetchone()
                if ph_row is not None:
                    existing_member = dict(ph_row)
            except Exception:
                pass

        is_resume_wake = bool(existing_member and str(existing_member.get("state") or "") not in ("spawning", "retired"))
        canon_sid = str(existing_member["child_session"]) if is_resume_wake else child_sid
        _rs._tip_alias_set(child_sid, canon_sid)
        _rs._turn_mut_clear(canon_sid, child_sid)
        _rs._nudged_turn_clear(canon_sid, child_sid)
        _rs._turn_epoch_pin(canon_sid, (existing_member or {}).get("wake_count") or 0, (existing_member or {}).get("last_turn_end_ts") or 0.0)
        sc_obj = _rs._scope_get(conn, scope_id)
        root_swarm_id = str((sc_obj or {}).get("root_swarm_id") or scope_id)
        _rs._session_coords_set(canon_sid, root_swarm_id, scope_id)
        if child_sid != canon_sid:
            _rs._session_coords_set(child_sid, root_swarm_id, scope_id)
        eff_role = str((step or {}).get("role_profile") or (existing_member or {}).get("role_profile") or child_role or "").strip().lower()
        if eff_role:
            _rs._record_session_role_profile(canon_sid, eff_role)
            if child_sid != canon_sid:
                _rs._record_session_role_profile(child_sid, eff_role)
        _capacity_on_start(
            root_swarm_id=root_swarm_id,
            scope_id=scope_id,
            session_id=canon_sid,
            step=step,
            role_profile=eff_role or str(child_role or ""),
        )

        if step:
            old_holder = f"step:{step['step_id']}"
            transfer_fn = getattr(bus_m, "claim_transfer", None)
            if callable(transfer_fn):
                try:
                    transfer_fn(conn, scope_id, old_holder, canon_sid)
                except Exception:
                    pass
            else:
                try:
                    _rs._run_write(conn, lambda: conn.execute("UPDATE claims SET holder_session=? WHERE scope_id=? AND holder_session=?", (canon_sid, scope_id, old_holder)))
                except Exception:
                    pass

        if step and sub_id_str:
            try:
                _rs._run_write(conn, lambda: conn.execute("UPDATE steps SET subagent_id=? WHERE step_id=? AND (subagent_id IS NULL OR subagent_id='')", (sub_id_str, int(step["step_id"]))))
            except Exception:
                pass

        spawner_row = _rs._roster_row(conn, scope_id, parent_sid)
        role_profile = str((step or {}).get("role_profile") or (existing_member or {}).get("role_profile") or _infer_role_profile(declared, bool(spawner_row)))
        profiles = _policies.ROLE_PROFILES
        profile_obj = _policies.resolve_role_profile(role_profile) if role_profile else profiles.get("coder")
        if existing_member is not None and "ephemeral" in existing_member:
            ephemeral = int(bool(existing_member.get("ephemeral")))
        elif kwargs.get("ephemeral") is not None:
            ephemeral = int(bool(kwargs.get("ephemeral")))
        else:
            ephemeral = int(bool(getattr(profile_obj, "ephemeral", False)))

        if existing_member is not None and existing_member.get("role_name"):
            role_name = str(existing_member["role_name"])
        elif step and step.get("name"):
            role_name = str(step["name"])
        elif declared and declared.lower() not in _rs._GENERIC_ROLES:
            role_name = declared
        else:
            role_name = f"{role_profile}-{_rs._short_id(canon_sid, 4)}"

        allowed_paths = _rs._step_allowed_paths(step) or _rs._roster_allowed_paths(existing_member)
        raw_kw_paths = kwargs.get("allowed_paths")
        if not allowed_paths and isinstance(raw_kw_paths, (list, tuple)):
            allowed_paths = [str(p).strip() for p in raw_kw_paths if str(p).strip()]

        if is_resume_wake:
            if child_sid != canon_sid:
                tip_fn = getattr(bus_m, "roster_update_tip", None)
                if callable(tip_fn):
                    try:
                        tip_fn(conn, canon_sid, child_sid, bump_compaction=False)
                    except Exception:
                        pass
            if str(existing_member.get("state") or "") != "active":
                try:
                    _rs._run_write(conn, lambda: conn.execute("UPDATE roster SET state='active', stopped_ts=NULL, last_seen_ts=? WHERE scope_id=? AND child_session=? AND state!='retired'", (time.time(), scope_id, canon_sid)))
                except Exception:
                    pass
        else:
            ph_sid = str(existing_member["child_session"]) if (existing_member and str(existing_member.get("state") or "") == "spawning") else ""
            promote_fn = getattr(bus_m, "roster_promote_spawn", None)
            if ph_sid and callable(promote_fn):
                promote_fn(
                    conn, scope_id, ph_sid, child_sid,
                    subagent_id=sub_id_str or str((step or {}).get("subagent_id") or ""),
                    goal=goal, context=_rs._coerce_text(kwargs.get("context"), 2000),
                    toolsets=kwargs.get("toolsets"), model=str(kwargs.get("model") or ""),
                    provider=str(kwargs.get("provider") or ""), endpoint=str(kwargs.get("endpoint") or ""),
                    root_parent_session_id=parent_sid, allowed_paths=allowed_paths or None,
                )
            else:
                roster_fn = getattr(bus_m, "roster_upsert", None)
                if callable(roster_fn):
                    upsert_kw: dict[str, Any] = {
                        "subagent_id": sub_id_str or (step or {}).get("subagent_id") or None,
                        "role_name": role_name, "role_profile": role_profile, "parent_session": parent_sid,
                        "model": str(kwargs.get("model") or ""), "provider": str(kwargs.get("provider") or ""),
                        "worktree_path": str(kwargs.get("worktree_path") or ""),
                        "ephemeral": ephemeral, "state": "active", "channels": "*",
                    }
                    try:
                        sig_params = inspect.signature(roster_fn).parameters
                    except Exception:
                        sig_params = {}
                    for opt_k, opt_v in (
                        ("goal", goal), ("context", _rs._coerce_text(kwargs.get("context"), 2000)),
                        ("toolsets", kwargs.get("toolsets")), ("endpoint", str(kwargs.get("endpoint") or "")),
                        ("tip_session_id", child_sid), ("allowed_paths", allowed_paths or None),
                        ("root_parent_session_id", parent_sid),
                    ):
                        if opt_k in sig_params:
                            upsert_kw[opt_k] = opt_v
                    roster_fn(conn, scope_id, child_sid, **upsert_kw)

        if allowed_paths and not _policies.is_coordinator_role(role_profile):
            conflicts = _claim_concrete_allowed_paths(conn, scope_id, canon_sid, allowed_paths, role_profile=role_profile)
            if conflicts:
                _rearm_put(child_sid, f"{_rs.DATA_PREFIX} Claim warning on wake: {', '.join(conflicts)}. Coordinate via hive_post before editing.")
    except Exception as exc:
        _rs._log_hook_warning("hermes-swarm subagent_start failed: %s", exc)
    finally:
        _rs._close_conn(conn, force_close=must_close)


def _suppress_post_tool_call_ctx(value: bool = False):
    try:
        from tools.calls import suppress_post_tool_call_hook

        return suppress_post_tool_call_hook(value)
    except Exception:
        return contextlib.nullcontext()


def _bind_scope_owner_ctx(ld: Any, root_swarm_id: str):
    bind_fn = getattr(ld, "bind_scope_owner", None) if ld is not None else None
    if callable(bind_fn) and root_swarm_id:
        try:
            return bind_fn(root_swarm_id)
        except Exception:
            pass
    return contextlib.nullcontext()


def _refresh_tip_session_id(row: Mapping[str, Any] | None, child_sid: str) -> str:
    tip = str(child_sid or (row or {}).get("tip_session_id") or (row or {}).get("child_session") or "")
    sub_id = str((row or {}).get("subagent_id") or "")
    root_parent = str((row or {}).get("root_parent_session_id") or (row or {}).get("parent_session") or "")
    canon = str((row or {}).get("child_session") or child_sid)
    if not sub_id or not canon:
        return tip
    try:
        from agent.subagents.sessions import stored_child_session
        from persistence_assembly import open_persistence, profile_scope

        store = open_persistence(profile_scope())
        try:
            resolved = stored_child_session(store, sub_id, [root_parent, canon, tip])
            if resolved:
                return str(resolved)
        finally:
            close_fn = getattr(store, "close", None)
            if callable(close_fn):
                close_fn()
    except Exception:
        pass
    return tip


def _on_subagent_stop(
    *,
    parent_session_id: str = "",
    parent_turn_id: str = "",
    child_session_id: Any = None,
    child_role: str = "",
    child_summary: Any = None,
    child_status: Any = None,
    **_: Any,
) -> None:
    if not child_session_id:
        return
    child_sid = str(child_session_id)
    _rs._clear_live_activity(child_sid, reason="subagent_stop")
    db_file = _rs._resolve_hook_db_path(child_sid) or ""
    if _rs._is_default_open() and (not db_file or _rs._db_missing_for_default_open(db_file)):
        return
    conn, must_close = _rs._open_hook_conn(child_sid)
    if conn is None:
        return
    try:
        scope_id = _rs._resolve_scope_for_session(conn, child_sid)
        if not scope_id:
            try:
                r_any = conn.execute(
                    "SELECT r.scope_id FROM roster r JOIN scopes s ON r.scope_id=s.scope_id "
                    "WHERE (r.child_session=? OR (r.tip_session_id!='' AND r.tip_session_id=?)) "
                    "ORDER BY (s.state='open') DESC, (s.state='closing') DESC, r.started_ts DESC LIMIT 1",
                    (child_sid, child_sid),
                ).fetchone()
                scope_id = str(r_any[0]) if r_any else None
            except Exception:
                scope_id = None
        if not scope_id:
            return
        row = _rs._roster_row(conn, scope_id, child_sid)
        canon_sid = str((row or {}).get("child_session") or child_sid)
        if canon_sid != child_sid:
            _rs._clear_live_activity(canon_sid, reason="subagent_stop")
        _clear_failure_streak_for_session(canon_sid, child_sid)
        _rs._turn_mut_clear(canon_sid, child_sid)
        _rs._nudged_turn_clear(canon_sid, child_sid)

        _flush_pending_evidence(conn, canon_sid)
        if canon_sid != child_sid:
            _flush_pending_evidence(conn, child_sid)
        _rs.flush_scope_usage_buffer(scope_id, conn=conn, db_path=db_file, session_id=canon_sid, force=True)

        bus_m = _rs._bus_mod()
        ld = _rs._loop_driver()
        scope = _rs._scope_get(conn, scope_id)
        root_swarm_id = str((scope or {}).get("root_swarm_id") or scope_id)

        with _rs._SEEN_STEER_LOCK:
            seen_ids = [mid for (sid, mid) in _rs._SEEN_STEERS if sid in (canon_sid, child_sid)]
        if seen_ids:
            mark_fn = getattr(bus_m, "messages_mark_steer_delivered", None)
            if callable(mark_fn):
                try:
                    mark_fn(conn, scope_id, canon_sid, seen_ids)
                except Exception:
                    pass
            _rs._clear_seen_steers(canon_sid, child_sid)

        status = str(child_status or "completed")
        depart_low = status.strip().lower()
        summary = _rs._coerce_text(child_summary, 4000)

        consumed_ids: list[int] = []
        missed_ids: list[int] = []
        drain_fn = getattr(ld, "drain_steer_tickets_for_session", None) if ld is not None else None
        if callable(drain_fn):
            try:
                consumed_ids, missed_ids = drain_fn(scope_id, canon_sid)
            except Exception as exc:
                logger.debug("drain_steer_tickets_for_session failed: %s", exc)
        prior_wake_seq = int((row or {}).get("last_wake_seq") or 0)
        min_missed = min(missed_ids) if missed_ids else None
        eligible_consumed = [int(t) for t in consumed_ids if min_missed is None or int(t) < int(min_missed)]
        safe_wake_seq = max([prior_wake_seq, *eligible_consumed])

        consume_cancel_fn = getattr(ld, "consume_intentional_cancel", None) if ld is not None else None
        cancel_kind: str | None = None
        if callable(consume_cancel_fn):
            try:
                cancel_kind = consume_cancel_fn(scope_id, canon_sid)
                if not cancel_kind and child_sid != canon_sid:
                    cancel_kind = consume_cancel_fn(scope_id, child_sid)
            except Exception as exc:
                logger.debug("consume_intentional_cancel failed: %s", exc)
        if cancel_kind not in ("cancel", "retire", "park_close"):
            cancel_kind = None

        scope_state = str((scope or {}).get("state") or "open").strip().lower()
        scope_closed_by = str((scope or {}).get("closed_by") or "").strip().lower()
        scope_closing_or_closed = bool(
            scope is not None and (scope_state in ("closing", "closed") or scope.get("closed_ts"))
        )
        scope_open = not scope_closing_or_closed

        step = _rs._step_for_session(conn, scope_id, canon_sid)
        step_st = str(step.get("status") or "") if step is not None else ""
        role_prof_hint = str((row or {}).get("role_profile") or (step or {}).get("role_profile") or child_role or "").strip().lower()
        is_coord_or_lead_hint = role_prof_hint in ("coordinator", "lead")
        clean_depart = bool(
            depart_low in ("completed", "done", "ok", "")
            and depart_low not in _CRASH_DEPART_STATUSES
            and "max_iterations" not in summary.lower()
        )
        crashed = (
            False
            if (scope_closing_or_closed or cancel_kind or (is_coord_or_lead_hint and clean_depart))
            else bool(
                depart_low in _CRASH_DEPART_STATUSES
                or step_st == "active"
                or (depart_low not in ("completed", "done", "ok", "") and "max_iterations" in summary.lower())
            )
        )

        if step is not None and not scope_closing_or_closed:
            step_id = int(step["step_id"])
            if cancel_kind in ("cancel", "retire"):
                if step_st in ("pending", "active", "waiting"):
                    _rs._run_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE steps SET status='skipped', ended_ts=COALESCE(ended_ts, ?) "
                            "WHERE scope_id=? AND step_id=? AND status IN ('pending', 'active', 'waiting')",
                            (time.time(), scope_id, step_id),
                        ),
                    )
            elif cancel_kind == "park_close":
                pass
            elif is_coord_or_lead_hint and clean_depart:
                pass
            elif step_st == "active" or (crashed and step_st not in ("done", "skipped", "waiting")):
                mark_active_fn = getattr(bus_m, "step_mark_failed_if_active", None)
                mark_done_fn = getattr(bus_m, "step_mark_done", None)
                if step_st == "active" and callable(mark_active_fn):
                    mark_active_fn(conn, scope_id, step_id, reason=f"departed:{depart_low or 'active'}")
                elif callable(mark_done_fn):
                    mark_done_fn(conn, scope_id, step_id, status="failed")
                else:
                    _rs._run_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE steps SET status='failed', ended_ts=COALESCE(ended_ts, ?) "
                            "WHERE scope_id=? AND step_id=? AND status IN ('active', 'waiting')",
                            (time.time(), scope_id, step_id),
                        ),
                    )

        is_ephemeral = bool(row and int(row.get("ephemeral") or 0) == 1)
        is_retired = bool(row and str(row.get("state") or "") == "retired")

        if cancel_kind or scope_closing_or_closed:
            rel_fn = getattr(bus_m, "claim_release_all", None)
            if callable(rel_fn):
                try:
                    rel_fn(conn, scope_id, canon_sid)
                    if child_sid != canon_sid:
                        rel_fn(conn, scope_id, child_sid)
                except Exception as exc:
                    logger.debug("claim_release_all on stop failed: %s", exc)

        tip_sid = _refresh_tip_session_id(row, child_sid) if (row and not is_ephemeral) else child_sid
        if tip_sid and tip_sid != canon_sid:
            _rs._tip_alias_set(tip_sid, canon_sid)
        park_res: dict[str, Any] = {"parked": False, "roster": row, "unread_mentions": []}
        park_fn = getattr(bus_m, "roster_park", None)
        retire_fn = getattr(bus_m, "roster_retire", None)
        if scope_closing_or_closed:
            if row and not is_retired:
                should_retire_on_close = bool(
                    scope_closed_by == "cancelled" or cancel_kind in ("retire", "cancel")
                )
                target_close_state = "retired" if should_retire_on_close else "dormant"
                _now_ts = time.time()
                _rs._run_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE roster SET state=?, pending_wake=0, "
                        "tip_session_id=CASE WHEN ?!='' THEN ? ELSE tip_session_id END, "
                        "stopped_ts=COALESCE(stopped_ts, ?), last_seen_ts=? "
                        "WHERE scope_id=? AND child_session=? AND state!='retired'",
                        (target_close_state, tip_sid or "", tip_sid or "", _now_ts, _now_ts, scope_id, canon_sid),
                    ),
                )
        elif cancel_kind == "retire":
            if row and not is_retired:
                if callable(retire_fn):
                    try:
                        retire_fn(conn, scope_id, canon_sid, summary=summary or "intentionally retired", fail_waiting=False)
                    except TypeError:
                        retire_fn(conn, scope_id, canon_sid, summary=summary or "intentionally retired")
                else:
                    _rs._run_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE roster SET state='retired', pending_wake=0, stopped_ts=?, last_seen_ts=? "
                            "WHERE scope_id=? AND child_session=?",
                            (time.time(), time.time(), scope_id, canon_sid),
                        ),
                    )
        elif row and not is_ephemeral and not is_retired and scope_open and callable(park_fn):
            has_open_step = False
            if not crashed and not cancel_kind:
                try:
                    open_st_ids = tuple(dict.fromkeys(x for x in (canon_sid, child_sid, tip_sid) if x))
                    if open_st_ids:
                        ph_st = ",".join("?" * len(open_st_ids))
                        has_open_step = (
                            conn.execute(
                                f"SELECT 1 FROM steps WHERE scope_id=? AND status IN ('active', 'waiting') "
                                f"AND child_session IN ({ph_st}) LIMIT 1",
                                (scope_id, *open_st_ids),
                            ).fetchone()
                            is not None
                        )
                except Exception:
                    has_open_step = False
            park_res = park_fn(
                conn,
                scope_id,
                canon_sid,
                tip_session_id=tip_sid,
                release_claims=bool((not has_open_step) or crashed or cancel_kind),
                next_state=("error" if crashed else "waiting"),
                last_wake_seq=safe_wake_seq,
                summary=summary,
            )
        else:
            depart_fn = getattr(bus_m, "roster_depart", None)
            if callable(depart_fn):
                depart_fn(conn, scope_id, canon_sid, status=status, summary=summary)

        if not cancel_kind and scope_open and step is not None and not (is_coord_or_lead_hint and clean_depart and step_st == "active"):
            on_done = getattr(ld, "on_step_completed", None) if ld is not None else None
            if callable(on_done):
                with _bind_scope_owner_ctx(ld, root_swarm_id), _suppress_post_tool_call_ctx(False):
                    on_done(_rs.get_plugin_ctx(), conn, scope_id, int(step["step_id"]))
            step = _rs._step_for_session(conn, scope_id, canon_sid)

        row_after = _rs._roster_row(conn, scope_id, canon_sid) or row
        state_after = str((row_after or {}).get("state") or "")

        if scope_closing_or_closed or cancel_kind in ("cancel", "retire") or is_ephemeral:
            capacity_mode = "retire"
        elif depart_low in _CRASH_DEPART_STATUSES:
            # The session itself died (error/timeout/interrupt): the lease is lost.
            capacity_mode = "expire"
        else:
            # Clean turn end: the session is parked, not destroyed — a wake
            # re-admits it through subagent_start.
            capacity_mode = "park"

        # OS-05b: a lane leaving for good (retire / cancel / scope close / ephemeral leaf) must
        # not leave an escaped browser or daemon behind. A parked teammate keeps its processes.
        if capacity_mode == "retire":
            _sweep_lane_orphans(
                ld,
                scope_id,
                (canon_sid, child_sid, tip_sid),
                reason=f"lane_{cancel_kind or 'closed'}",
            )

        _capacity_on_stop(
            root_swarm_id=root_swarm_id,
            scope_id=scope_id,
            session_id=canon_sid,
            step=step,
            role_profile=role_prof_hint,
            mode=capacity_mode,
        )

        if not cancel_kind and row_after and not is_ephemeral and not is_retired and scope_open and state_after != "retired":
            if crashed and state_after == "error" and not _step_has_open_escalation(step):
                role_prof = str((row_after or {}).get("role_profile") or child_role or "").strip().lower()
                is_coord_or_lead = role_prof in ("coordinator", "lead") or (
                    scope is not None and canon_sid == str(scope.get("owner_session") or "")
                )
                esc_aud = "primary" if is_coord_or_lead else "coordinator"
                who = str((row_after or {}).get("role_name") or _rs._short_id(canon_sid))
                question = f"Teammate '{who}' exited with {status}: {_rs._flat(summary, 280) or 'no summary'}"
                esc_fn = getattr(bus_m, "escalation_open", None)
                if callable(esc_fn):
                    try:
                        esc = esc_fn(
                            conn,
                            scope_id,
                            step_id=int(step["step_id"]) if step is not None else 0,
                            asked_by=canon_sid,
                            question=question,
                            tried=summary[:500],
                            audience=esc_aud,
                        )
                        holder = str(esc.get("holder") or "")
                        msg_id = int(esc.get("message_id") or 0)
                        notify_fn = getattr(ld, "notify_owner_or_wake", None) if ld is not None else None
                        if callable(notify_fn) and holder:
                            with _bind_scope_owner_ctx(ld, root_swarm_id), _suppress_post_tool_call_ctx(False):
                                notify_fn(
                                    conn,
                                    root_swarm_id,
                                    scope_id,
                                    holder,
                                    question,
                                    ctx=_rs.get_plugin_ctx(),
                                    audience=esc_aud,
                                    step_id=int(step["step_id"]) if step is not None else 0,
                                    ticket=msg_id,
                                )
                    except Exception as exc:
                        logger.warning("crash escalation notify failed: %s", exc)
            elif not crashed and state_after in ("waiting", "idle", "sleeping"):
                unread = list(park_res.get("unread_mentions") or [])
                if unread:
                    wake_fn = getattr(ld, "wake_teammate", None) if ld is not None else None
                    if callable(wake_fn):
                        latest = unread[-1]
                        lines = [
                            f"- #{m.get('id')} {m.get('sender_name') or _rs._short_id(str(m.get('sender_session') or ''))}: "
                            f"{_rs._flat(m.get('body'), 240)}"
                            for m in unread[:6]
                        ]
                        wake_msg = f"{_rs.DATA_PREFIX} Unread @mentions arrived while finishing turn:\n" + "\n".join(lines)
                        try:
                            with _bind_scope_owner_ctx(ld, root_swarm_id), _suppress_post_tool_call_ctx(False):
                                wake_fn(
                                    root_swarm_id,
                                    scope_id,
                                    canon_sid,
                                    wake_msg,
                                    ctx=_rs.get_plugin_ctx(),
                                    reason="unread_tail_drain",
                                    ticket=int(latest.get("id") or 0),
                                )
                        except Exception as exc:
                            logger.warning("unread tail-drain wake failed: %s", exc)
                elif is_coord_or_lead_hint and clean_depart and step_st == "active":
                    try:
                        non_coord_rows = conn.execute(
                            "SELECT status FROM steps WHERE scope_id=? AND role_profile NOT IN ('coordinator', 'lead')",
                            (scope_id,),
                        ).fetchall()
                        if non_coord_rows and all(
                            str(r["status"] if isinstance(r, Mapping) or hasattr(r, "keys") else r[0]) in ("done", "skipped", "failed")
                            for r in non_coord_rows
                        ):
                            head_row = conn.execute(
                                "SELECT COALESCE(MAX(id), 0) FROM messages WHERE scope_id=?",
                                (scope_id,),
                            ).fetchone()
                            cur_head = int(
                                (
                                    next(iter(head_row.values()), 0)
                                    if isinstance(head_row, Mapping)
                                    else (head_row[0] if head_row is not None else 0)
                                )
                                or 0
                            )
                            nudge_key = (scope_id, cur_head)
                            should_nudge = False
                            with _rs._SEEN_STEER_LOCK:
                                if nudge_key not in _rs._COORD_SETTLE_NUDGED:
                                    _rs._COORD_SETTLE_NUDGED[nudge_key] = time.monotonic()
                                    _rs._COORD_SETTLE_NUDGED.move_to_end(nudge_key)
                                    while len(_rs._COORD_SETTLE_NUDGED) > _rs._SEEN_STEER_CAP:
                                        _rs._COORD_SETTLE_NUDGED.popitem(last=False)
                                    should_nudge = True
                            wake_fn = getattr(ld, "wake_teammate", None) if ld is not None else None
                            if should_nudge and callable(wake_fn):
                                settle_msg = (
                                    f"{_rs.DATA_PREFIX} All {len(non_coord_rows)} teammate lanes have settled "
                                    "while you were paused. Review deliverables, retire finished teammates with "
                                    "hive_scope(action='retire', target='@name'), and report the outcome via "
                                    "hive_submit(outcome='done', ...) and hive_post(to='primary', message='...')."
                                )
                                with _bind_scope_owner_ctx(ld, root_swarm_id), _suppress_post_tool_call_ctx(False):
                                    wake_fn(
                                        root_swarm_id,
                                        scope_id,
                                        canon_sid,
                                        settle_msg,
                                        ctx=_rs.get_plugin_ctx(),
                                        reason="coord_settle_nudge",
                                        ticket=cur_head,
                                    )
                    except Exception as exc:
                        logger.debug("coord settle safety-net check skipped: %s", exc)
            return

        if (is_ephemeral or not scope_open) and not scope_closing_or_closed and row_after and not is_retired:
            rel_fn = getattr(bus_m, "claim_release_all", None)
            if callable(rel_fn):
                try:
                    rel_fn(conn, scope_id, canon_sid)
                except Exception as exc:
                    logger.warning("ephemeral claim release failed: %s", exc)
            else:
                try:
                    _rs._run_write(
                        conn,
                        lambda: conn.execute(
                            "DELETE FROM claims WHERE scope_id=? AND holder_session=?",
                            (scope_id, canon_sid),
                        ),
                    )
                except Exception as exc:
                    logger.warning("ephemeral claim release SQL fallback failed: %s", exc)

            if callable(retire_fn):
                step_waiting = bool(
                    step is not None
                    and (str(step.get("status") or "") == "waiting" or _step_has_open_escalation(step))
                )
                supports_fail_waiting = False
                try:
                    supports_fail_waiting = "fail_waiting" in inspect.signature(retire_fn).parameters
                except Exception:
                    supports_fail_waiting = False
                try:
                    if supports_fail_waiting:
                        retire_fn(
                            conn,
                            scope_id,
                            canon_sid,
                            summary="ephemeral leaf departed",
                            fail_waiting=False,
                        )
                    elif not step_waiting:
                        retire_fn(conn, scope_id, canon_sid, summary="ephemeral leaf departed")
                    else:
                        _rs._run_write(
                            conn,
                            lambda: conn.execute(
                                "UPDATE roster SET state='retired', stopped_ts=COALESCE(stopped_ts, ?), last_seen_ts=? "
                                "WHERE scope_id=? AND child_session=?",
                                (time.time(), time.time(), scope_id, canon_sid),
                            ),
                        )
                except Exception as exc:
                    logger.warning("auto-retire ephemeral leaf failed: %s", exc)
    except Exception as exc:
        _rs._log_hook_warning("hermes-swarm subagent_stop failed: %s", exc)
    finally:
        _rs._close_conn(conn, force_close=must_close)


def _on_session_end(
    *,
    session_id: str = "",
    completed: Any = None,
    failed: Any = None,
    interrupted: Any = None,
    turn_exit_reason: Any = "",
    **_: Any,
) -> None:
    try:
        sid = str(session_id or "").strip()
        if not sid:
            return
        canon = _rs._tip_alias_get(sid) or sid
        coords = _rs._session_coords_get(canon) or _rs._session_coords_get(sid)
        exit_low = str(turn_exit_reason or "").strip().lower()
        is_abort_or_fail = (
            bool(interrupted) or bool(failed) or (completed is False)
            or exit_low in {"interrupted", "aborted", "cancelled", "canceled", "failed", "error"}
        )
        reason = exit_low or ("interrupted" if interrupted else ("failed" if failed else "session_end"))
        _rs._clear_live_activity(canon, sid, reason=reason)
        cap = _capacity_module()
        if cap is not None:
            bound = cap.REGISTRY.agent_for(canon) or cap.REGISTRY.agent_for(sid)
            if bound:
                with contextlib.suppress(Exception):
                    cap.release_agent(
                        bound[0],
                        bound[1],
                        mode="retire" if is_abort_or_fail else "park",
                        session_id=canon,
                    )
        has_stream = canon in _event_hub.LIVE_MEMBER_STREAM or sid in _event_hub.LIVE_MEMBER_STREAM
        if coords or has_stream:
            r_id = coords[0] if coords else ""
            sc_id = coords[1] if coords else ""
            if is_abort_or_fail:
                clear_targets = [canon]
                if sid != canon and sid in _event_hub.LIVE_MEMBER_STREAM:
                    clear_targets.append(sid)
                _rs._clear_member_stream_immediate(*clear_targets, root_swarm_id=r_id, scope_id=sc_id, reason=reason)
            else:
                if canon in _event_hub.LIVE_MEMBER_STREAM:
                    _rs._settle_member_stream(canon, root_swarm_id=r_id, scope_id=sc_id, reason=reason)
                if sid != canon and sid in _event_hub.LIVE_MEMBER_STREAM:
                    _rs._settle_member_stream(sid, root_swarm_id=r_id, scope_id=sc_id, reason=reason)
    except Exception as exc:
        logger.debug("on_session_end live activity clear skipped: %s", exc)


def _on_agent_loop_stopped(*, session_key: str = "", session_id: str = "", reason: str = "", **_: Any) -> None:
    try:
        for sid in _rs._sessions_for_key_or_id(session_key, session_id):
            canon = _rs._tip_alias_get(sid) or sid
            coords = _rs._session_coords_get(canon) or _rs._session_coords_get(sid)
            _rs._clear_live_activity(canon, sid, reason=str(reason or "loop_stopped"))
            if coords or canon in _event_hub.LIVE_MEMBER_STREAM or sid in _event_hub.LIVE_MEMBER_STREAM:
                r_id = coords[0] if coords else ""
                sc_id = coords[1] if coords else ""
                clear_targets = [canon]
                if sid != canon and sid in _event_hub.LIVE_MEMBER_STREAM:
                    clear_targets.append(sid)
                _rs._clear_member_stream_immediate(*clear_targets, root_swarm_id=r_id, scope_id=sc_id, reason=str(reason or "loop_stopped"))
    except Exception as exc:
        logger.debug("agent_loop_stopped live activity clear skipped: %s", exc)


def _on_session_reset(*, session_id: str = "", old_session_id: str = "", session_key: str = "", **_: Any) -> None:
    try:
        for sid in _rs._sessions_for_key_or_id(session_key, session_id, old_session_id):
            canon = _rs._tip_alias_get(sid) or sid
            coords = _rs._session_coords_get(canon) or _rs._session_coords_get(sid)
            _rs._clear_live_activity(canon, sid, reason="session_reset")
            cap = _capacity_module()
            if cap is not None:
                bound = cap.REGISTRY.agent_for(canon) or cap.REGISTRY.agent_for(sid)
                if bound:
                    with contextlib.suppress(Exception):
                        cap.release_agent(bound[0], bound[1], mode="retire", session_id=canon)
            _clear_failure_streak_for_session(canon, sid)
            _rs._turn_mut_clear(canon, sid)
            _rs._nudged_turn_clear(canon, sid)
            _rs._clear_rearm(canon, sid)
            _rs._clear_seen_steers(canon, sid)
            _rs._clear_opt_in(canon, sid)
            _rs._tip_alias_clear(canon, sid)
            with _PENDING_APPROVAL_LOCK:
                _PENDING_INTERACTIVE_APPROVALS.pop(canon, None)
                _PENDING_INTERACTIVE_APPROVALS.pop(sid, None)
            if coords or canon in _event_hub.LIVE_MEMBER_STREAM or sid in _event_hub.LIVE_MEMBER_STREAM:
                r_id = coords[0] if coords else ""
                sc_id = coords[1] if coords else ""
                clear_targets = [canon]
                if sid != canon and sid in _event_hub.LIVE_MEMBER_STREAM:
                    clear_targets.append(sid)
                _rs._clear_member_stream_immediate(*clear_targets, root_swarm_id=r_id, scope_id=sc_id, reason="session_reset")
    except Exception as exc:
        logger.debug("on_session_reset cleanup skipped: %s", exc)


# ── Wave 28.3: deleted chats purge their unpinned ephemeral Topic Spaces ─────
_spaces_resolver_cache: Any = None
_spaces_resolver_probed = False


def _spaces_resolver_mod() -> Any:
    """Import ``_spaces.resolver`` through the package facade, or ``None``."""
    global _spaces_resolver_cache, _spaces_resolver_probed
    if _spaces_resolver_probed:
        return _spaces_resolver_cache
    _spaces_resolver_probed = True
    try:
        _spaces_resolver_cache = _import_plugin_module(__package__, "_spaces.resolver")
    except Exception:
        _spaces_resolver_cache = None
    return _spaces_resolver_cache


def purge_ephemeral_spaces_on_session_delete(
    *, session_id: str = "", conversation_id: str = ""
) -> dict[str, Any]:
    """Purge this chat's unpinned ephemeral Topic Space; Named Spaces stay."""
    try:
        mod = _spaces_resolver_mod()
        fn = getattr(mod, "purge_ephemeral_spaces_for_conversation", None) if mod is not None else None
        if callable(fn):
            res = fn(conversation_id=conversation_id, session_id=session_id)
            return dict(res) if isinstance(res, Mapping) else {"ok": False, "purged": [], "count": 0}
    except Exception as exc:
        logger.debug("on_session_delete space purge skipped: %s", exc)
    return {"ok": False, "purged": [], "count": 0}


def _install_session_delete_space_purge() -> bool:
    """Wrap ``_hooks.session_maps._on_session_delete`` so deletions purge spaces.

    The session-delete hook is owned by ``session_maps``; Wave 28.3 adds the space purge
    without editing that module, wrapping the registered callable once and keeping the
    original tombstone behaviour first. The conversation id is captured before the
    original clears the room bindings.
    """
    try:
        from . import session_maps as _sm  # type: ignore[import-not-found]
    except Exception:
        try:
            _sm = _import_plugin_module(__package__, "_hooks.session_maps")
        except Exception:
            return False
    orig = getattr(_sm, "_on_session_delete", None)
    if not callable(orig) or getattr(orig, "_spaces_purge_wrapped", False):
        return callable(orig)

    def _on_session_delete_wrapped(*, session_id: str = "", conversation_id: str = "", **kwargs: Any) -> Any:
        sid = str(session_id or "").strip()
        conv = str(conversation_id or "").strip()
        if not conv and sid:
            with contextlib.suppress(Exception):
                room_fn = getattr(_rs, "_room_key_for_session", None)
                if callable(room_fn):
                    conv = str(room_fn(sid) or "").strip()
        try:
            return orig(session_id=session_id, conversation_id=conversation_id, **kwargs)
        finally:
            purge_ephemeral_spaces_on_session_delete(session_id=sid, conversation_id=conv)

    _on_session_delete_wrapped._spaces_purge_wrapped = True  # type: ignore[attr-defined]
    _on_session_delete_wrapped._spaces_original = orig  # type: ignore[attr-defined]
    _sm._on_session_delete = _on_session_delete_wrapped
    return True


try:
    _install_session_delete_space_purge()
except Exception as exc:  # pragma: no cover - hooks must never fail plugin load
    logger.debug("session-delete space purge install skipped: %s", exc)
