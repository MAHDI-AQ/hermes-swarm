"""Subagent start/stop, post_compaction, session end/reset, and agent_loop_stopped lifecycle hooks."""

from __future__ import annotations

import contextlib
import functools
import importlib
import inspect
import json
import os
import re
import shutil
import sys
import threading
import time
from collections import OrderedDict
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

# ── v0.31 Wave 1A: thread-safe bounded user-STOP fence (END5-04) ────────────
_USER_STOPPED_LOCK = threading.Lock()
_USER_STOPPED_CAP = 512
_USER_STOPPED_SCOPES: "OrderedDict[str, float]" = OrderedDict()
# INT-SKIP: keep transient/budget "interrupted_during_api_call" out of _USER_STOP_EXIT_REASONS
# so interrupted steps park recoverably instead of permanently flipping to skipped.
_USER_STOP_EXIT_REASONS = frozenset(
    {"interrupted", "aborted", "cancelled", "canceled"}
)
# GBA-03: explicit allowlist for loop-stop / user-stop events that may stamp USER_PAUSE.
# Lifecycle/infra reasons (gateway_shutdown, restart, oom, idle_timeout, loop_stopped, error, "")
# MUST NEVER be misclassified as an intentional user pause.
_EXPLICIT_USER_STOP_REASONS = frozenset(
    {
        "user_stop",
        "user_cancel",
        "interrupted_by_user",
        "ctrl_c",
        "stop",
        "/stop",
        "cancel",
        "/cancel",
        "cancelled",
        "canceled",
        "aborted",
        "interrupted",
    }
)
_TRANSIENT_INTERRUPT_REASONS = frozenset(
    {
        "interrupted_during_api_call",
        "api_error",
        "timeout",
        "timed_out",
        "rate_limit",
        "connection_error",
        "stream_drop",
        "network_error",
        "overloaded",
    }
)


def is_transient_interrupt_reason(reason: Any) -> bool:
    """True for recoverable API/network/timeout interrupts that must never trigger USER_PAUSE."""
    low = str(reason or "").strip().lower()
    if not low:
        return False
    return low in _TRANSIENT_INTERRUPT_REASONS or low.startswith("interrupted_during_")


def mark_scope_user_stopped(scope_id: str) -> None:
    """Mark *scope_id* stopped by an explicit user STOP / interrupt action (bounded LRU)."""
    sid = str(scope_id or "").strip()
    if not sid:
        return
    with _USER_STOPPED_LOCK:
        _USER_STOPPED_SCOPES[sid] = time.monotonic()
        _USER_STOPPED_SCOPES.move_to_end(sid)
        while len(_USER_STOPPED_SCOPES) > _USER_STOPPED_CAP:
            _USER_STOPPED_SCOPES.popitem(last=False)


def clear_scope_user_stopped(scope_id: str) -> None:
    """Clear the in-RAM user-STOP fence on explicit user resume/reopen."""
    sid = str(scope_id or "").strip()
    if not sid:
        return
    with _USER_STOPPED_LOCK:
        _USER_STOPPED_SCOPES.pop(sid, None)


def is_scope_user_stopped(scope_id: str) -> bool:
    """True while *scope_id* is fenced by an explicit user STOP."""
    sid = str(scope_id or "").strip()
    if not sid:
        return False
    with _USER_STOPPED_LOCK:
        return sid in _USER_STOPPED_SCOPES


def _scope_is_user_stopped_row(scope: Any) -> bool:
    """True when the persisted scope row records ``user_stopped=True``."""
    if not isinstance(scope, Mapping):
        return False
    raw = scope.get("loop_spec_json")
    spec: Any = raw
    if isinstance(raw, str) and raw.strip():
        try:
            spec = json.loads(raw)
        except Exception:
            spec = {}
    return bool(isinstance(spec, Mapping) and spec.get("user_stopped"))


def _sync_baton_mod() -> Any:
    """Import ``_runner.sync_baton`` fail-safe (package / test-kit / flat)."""
    try:
        mod = _import_plugin_module(__package__, "_runner.sync_baton")
        if mod is not None:
            return mod
    except Exception:
        pass
    for name, loaded in list(sys.modules.items()):
        if name.endswith("._runner.sync_baton") and loaded is not None:
            return loaded
    return None


def halt_owner_scopes_on_user_stop(owner_session_id: str, reason: str = "user_stop", *, actor: str = "user") -> list[str]:
    """Halt every open scope owned by *owner_session_id* cleanly without crash escalation.

    1. Guards child seats (present in ``roster`` and not a scope's direct ``owner_session``) so
       a worker interrupt can NEVER expand ``lineage_resolve`` and kill its parent swarm.
    2. Finds all open root/active scopes owned by *owner_session_id* (and their open descendants).
    3. Marks each scope suspended (and ``user_stopped=True`` ONLY for non-transient user stops).
    4. Marks every non-retired member ``intentional_cancel(..., "cancel")`` BEFORE cancelling runners
       so ``_on_subagent_stop`` sees ``cancel_kind="cancel"`` (never ``crashed=True`` / ``worker_crashed``).
    5. Cancels active runners, cancels pending resumption retries, and parks any ``sync_baton`` waiter.
    """
    owner_sid = str(owner_session_id or "").strip()
    if not owner_sid:
        return []
    why = str(reason or "user_stop").strip() or "user_stop"
    is_transient = is_transient_interrupt_reason(why)
    canon_owner = _rs._tip_alias_get(owner_sid) or owner_sid
    owner_candidates = tuple(dict.fromkeys(x for x in (owner_sid, canon_owner) if x))

    db_file = _rs._resolve_hook_db_path(owner_sid) or _rs._resolve_hook_db_path(canon_owner) or ""
    if _rs._is_default_open() and (not db_file or _rs._db_missing_for_default_open(db_file)):
        return []
    conn, must_close = _rs._open_hook_conn(owner_sid)
    if conn is None:
        return []

    halted: list[str] = []
    try:
        # 9-A child-seat isolation: NEVER let a child worker (in roster, not a direct scope owner)
        # expand lineage_resolve into its parent's root_owner_session and kill the whole swarm!
        # Rotated Primary sessions (CI5-03: A2 -> A1) are NOT in roster, so they still resolve cleanly.
        ph0 = ",".join("?" * len(owner_candidates))
        direct_owner_hit = conn.execute(
            f"SELECT 1 FROM scopes WHERE owner_session IN ({ph0})"
            f" AND COALESCE(state, 'open') NOT IN ('closed', 'cancelled', 'canceled', 'retired')"
            f" AND closed_ts IS NULL LIMIT 1",
            owner_candidates,
        ).fetchone()
        if not direct_owner_hit:
            try:
                child_hit = conn.execute(
                    f"SELECT 1 FROM roster r JOIN scopes s ON s.scope_id = r.scope_id"
                    f" WHERE (r.child_session IN ({ph0}) OR r.tip_session_id IN ({ph0}))"
                    f" AND COALESCE(s.state, 'open') NOT IN ('closed', 'cancelled', 'canceled', 'retired')"
                    f" AND s.closed_ts IS NULL LIMIT 1",
                    (*owner_candidates, *owner_candidates),
                ).fetchone()
            except Exception as exc:
                # GBA-05: fail CLOSED on roster lookup error — never risk halting a parent swarm
                # because the child-seat isolation check could not read the roster table.
                logger.warning(
                    "halt_owner_scopes_on_user_stop fail-closed on roster check (%s): %s",
                    owner_sid,
                    exc,
                )
                return []
            if child_hit:
                logger.debug(
                    "halt_owner_scopes_on_user_stop ignored for child seat=%s reason=%s",
                    owner_sid,
                    why,
                )
                return []

        # CI5-03: expand rotated Primary sessions via lineage_resolve so deleting A2 halts A1's scope.
        bus_m_lin = _rs._bus_mod()
        lin_res_fn = getattr(bus_m_lin, "lineage_resolve", None)
        cand_list: list[str] = list(owner_candidates)
        lineage_roots: set[str] = set()
        if callable(lin_res_fn):
            base_db = db_file or str(_rs._db_path())
            for cand in list(owner_candidates):
                with contextlib.suppress(Exception):
                    route = lin_res_fn(cand, base_db_path=base_db)
                    if isinstance(route, Mapping):
                        ro = str(route.get("root_owner_session") or "").strip()
                        if ro and ro not in cand_list:
                            cand_list.append(ro)
                        for rk in (route.get("root_swarm_id"), route.get("scope_id")):
                            rv = str(rk or "").strip()
                            if rv:
                                lineage_roots.add(rv)
        owner_candidates = tuple(cand_list)

        ph = ",".join("?" * len(owner_candidates))
        rows = conn.execute(
            f"SELECT scope_id, root_swarm_id, loop_spec_json FROM scopes "
            f"WHERE owner_session IN ({ph}) "
            f"  AND COALESCE(state, 'open') NOT IN ('closed', 'cancelled', 'canceled', 'retired') "
            f"  AND closed_ts IS NULL "
            f"ORDER BY created_ts DESC",
            owner_candidates,
        ).fetchall()
        matched: list[tuple[str, str]] = []
        seen_sids: set[str] = set()
        seen_roots: set[str] = set()
        for r in rows or []:
            sc_id = str(r["scope_id"] or "").strip()
            rt_id = str(r["root_swarm_id"] or sc_id).strip()
            if sc_id and sc_id not in seen_sids:
                seen_sids.add(sc_id)
                matched.append((sc_id, rt_id))
            # GBA-01: only add root_swarm_id to seen_roots when this caller actually owns the root.
            # A sub-scope owner MUST NOT cascade-halt its parent root swarm or sibling sub-scopes!
            if rt_id and sc_id == rt_id:
                seen_roots.add(rt_id)
        if lineage_roots:
            ph_lr = ",".join("?" * len(lineage_roots))
            with contextlib.suppress(Exception):
                lr_rows = conn.execute(
                    f"SELECT scope_id, root_swarm_id FROM scopes "
                    f"WHERE (scope_id IN ({ph_lr}) OR root_swarm_id IN ({ph_lr})) "
                    f"  AND COALESCE(state, 'open') NOT IN ('closed', 'cancelled', 'canceled', 'retired') "
                    f"  AND closed_ts IS NULL",
                    (*lineage_roots, *lineage_roots),
                ).fetchall()
                for r in lr_rows or []:
                    sc_id = str(r["scope_id"] or "").strip()
                    rt_id = str(r["root_swarm_id"] or sc_id).strip()
                    if sc_id and sc_id not in seen_sids:
                        seen_sids.add(sc_id)
                        matched.append((sc_id, rt_id))
                    if rt_id and sc_id == rt_id:
                        seen_roots.add(rt_id)

        # Fallback for messaging /stop or /new where only owner_route_key (session_key) is known.
        if not matched:
            with contextlib.suppress(Exception):
                open_rows = conn.execute(
                    "SELECT scope_id, root_swarm_id, loop_spec_json FROM scopes "
                    "WHERE COALESCE(state, 'open') NOT IN ('closed', 'cancelled', 'canceled', 'retired') "
                    "  AND closed_ts IS NULL ORDER BY created_ts DESC LIMIT 256"
                ).fetchall()
                for r in open_rows or []:
                    raw_lp = r["loop_spec_json"]
                    lp = json.loads(raw_lp) if isinstance(raw_lp, str) and raw_lp.strip() else {}
                    if isinstance(lp, Mapping) and str(lp.get("owner_route_key") or "").strip() in owner_candidates:
                        sc_id = str(r["scope_id"] or "").strip()
                        rt_id = str(r["root_swarm_id"] or sc_id).strip()
                        if sc_id and sc_id not in seen_sids:
                            seen_sids.add(sc_id)
                            matched.append((sc_id, rt_id))
                        if rt_id and sc_id == rt_id:
                            seen_roots.add(rt_id)

        # GBA-01: BFS downward along parent_scope_id from every matched scope so sub-scope halts
        # stay strictly scoped to their own subtree (never climbing to parent or siblings).
        bfs_queue = [sc_id for sc_id, _ in matched]
        while bfs_queue:
            cur_parent = bfs_queue.pop(0)
            with contextlib.suppress(Exception):
                kid_rows = conn.execute(
                    "SELECT scope_id, root_swarm_id FROM scopes "
                    "WHERE parent_scope_id = ? "
                    "  AND COALESCE(state, 'open') NOT IN ('closed', 'cancelled', 'canceled', 'retired') "
                    "  AND closed_ts IS NULL",
                    (cur_parent,),
                ).fetchall()
                for kr in kid_rows or []:
                    k_sid = str(kr["scope_id"] or "").strip()
                    k_rt = str(kr["root_swarm_id"] or k_sid).strip()
                    if k_sid and k_sid not in seen_sids:
                        seen_sids.add(k_sid)
                        matched.append((k_sid, k_rt))
                        bfs_queue.append(k_sid)

        # Also include open descendant scopes for owned root_swarm_id trees.
        for rt_id in list(seen_roots):
            with contextlib.suppress(Exception):
                desc_rows = conn.execute(
                    "SELECT scope_id, root_swarm_id FROM scopes "
                    "WHERE root_swarm_id = ? "
                    "  AND COALESCE(state, 'open') NOT IN ('closed', 'cancelled', 'canceled', 'retired') "
                    "  AND closed_ts IS NULL",
                    (rt_id,),
                ).fetchall()
                for dr in desc_rows or []:
                    d_sid = str(dr["scope_id"] or "").strip()
                    d_rt = str(dr["root_swarm_id"] or rt_id).strip()
                    if d_sid and d_sid not in seen_sids:
                        seen_sids.add(d_sid)
                        matched.append((d_sid, d_rt))

        if not matched:
            return []

        bus_m = _rs._bus_mod()
        ld = _rs._loop_driver()
        sb = _sync_baton_mod()
        patch_fn = getattr(bus_m, "scope_patch_loop_spec", None)
        set_susp_fn = getattr(_rs, "set_scope_suspended", None)
        mark_cancel_fn = getattr(ld, "mark_intentional_cancel", None) if ld is not None else None
        cancel_runners_fn = getattr(ld, "cancel_scope_runners", None) if ld is not None else None
        cancel_retries_fn = getattr(ld, "cancel_resumption_retries", None) if ld is not None else None
        park_fn = getattr(sb, "notify_scope_park", None) if sb is not None else None
        sig_board_fn = getattr(ld, "signal_board_event", None) if ld is not None else None
        now_ts = time.time()

        eff_actor = "system" if is_transient else (str(actor or "user").strip() or "user")
        for sc_id, rt_id in matched:
            if not is_transient:
                mark_scope_user_stopped(sc_id)
            with contextlib.suppress(Exception):
                from . import db_conn as _dbc_lc  # type: ignore[import-not-found]
                _dbc_lc.clear_scope_budget_freeze_ram(sc_id)
            if callable(set_susp_fn):
                with contextlib.suppress(Exception):
                    set_susp_fn(sc_id, True)
            if is_transient:
                patch = {
                    "suspended": True,
                    "user_stopped": False,
                    "suspend_reason": why,
                    "suspended_by": "system",
                    "suspended_ts": now_ts,
                    "primary_unlocked": True,
                }
            else:
                patch = {
                    "suspended": True,
                    "user_stopped": True,
                    "user_stopped_reason": why,
                    "user_stopped_ts": now_ts,
                    "suspend_reason": why,
                    "suspended_by": eff_actor,
                    "suspended_ts": now_ts,
                    "primary_unlocked": True,
                }
            try:
                if callable(patch_fn):
                    patch_fn(conn, sc_id, patch)
                else:
                    sc_row = _rs._scope_get(conn, sc_id) or {}
                    raw_lp = sc_row.get("loop_spec_json")
                    lp_cur = json.loads(raw_lp) if isinstance(raw_lp, str) and raw_lp.strip() else {}
                    if not isinstance(lp_cur, dict):
                        lp_cur = {}
                    lp_cur.update(patch)
                    _rs._run_write(
                        conn,
                        lambda _lp=dict(lp_cur), _sid=sc_id: conn.execute(
                            "UPDATE scopes SET loop_spec_json = ? WHERE scope_id = ?",
                            (json.dumps(_lp, ensure_ascii=False), _sid),
                        ),
                    )
            except Exception as exc:
                logger.debug("halt_owner_scopes_on_user_stop loop_spec patch skipped (%s): %s", sc_id, exc)

            # Mark every non-retired member intentional_cancel BEFORE cancelling runners so
            # subagent_stop always observes cancel_kind='cancel' (never worker_crashed).
            member_sids: list[str] = []
            with contextlib.suppress(Exception):
                m_rows = conn.execute(
                    "SELECT child_session, tip_session_id, state FROM roster "
                    "WHERE scope_id = ? AND state != 'retired'",
                    (sc_id,),
                ).fetchall()
                for mr in m_rows or []:
                    cs = str(mr["child_session"] or "").strip()
                    tip = str(mr["tip_session_id"] or "").strip()
                    if cs:
                        member_sids.append(cs)
                        if tip and tip != cs:
                            member_sids.append(tip)
                        if callable(mark_cancel_fn):
                            try:
                                mark_cancel_fn(sc_id, cs, "cancel", tip_session_id=tip)
                            except TypeError:
                                mark_cancel_fn(sc_id, cs, "cancel")

            if callable(cancel_runners_fn):
                with contextlib.suppress(Exception):
                    # Signal every active runner immediately without blocking STOP behind a
                    # multi-second OS process-tree scan; reap detached subprocesses async below.
                    try:
                        cancel_runners_fn(sc_id, reason=why, mark_intentional="cancel", kill_tree=False)
                    except TypeError:
                        cancel_runners_fn(sc_id, reason=why, mark_intentional="cancel")
            if member_sids and ld is not None and callable(getattr(ld, "sweep_lane_processes", None)):
                threading.Thread(
                    target=_sweep_lane_orphans,
                    args=(ld, sc_id, tuple(member_sids)),
                    kwargs={"reason": why},
                    name=f"swarm-stop-sweep-{sc_id}"[:48],
                    daemon=True,
                ).start()
            if callable(cancel_retries_fn):
                with contextlib.suppress(Exception):
                    cancel_retries_fn(scope_id=sc_id, root_swarm_id=rt_id)
            if callable(park_fn):
                with contextlib.suppress(Exception):
                    park_fn(sc_id, reason="stop")
            # CI5-03 / END5-02: evict live streams + settled timers for halted scope and members.
            stream_store = getattr(_event_hub, "LIVE_MEMBER_STREAM", None)
            if stream_store is not None:
                clear_scope_fn = getattr(stream_store, "clear_scope", None)
                clear_sess_fn = getattr(stream_store, "clear_session", None)
                if callable(clear_scope_fn):
                    with contextlib.suppress(Exception):
                        clear_scope_fn(sc_id)
                elif callable(clear_sess_fn):
                    for msid in (*member_sids, *owner_candidates):
                        with contextlib.suppress(Exception):
                            clear_sess_fn(msid)
            with contextlib.suppress(Exception):
                from . import activity as _act_lc  # type: ignore[import-not-found]
                cancel_timer_fn = getattr(_act_lc, "_cancel_settle_timer", None)
                if callable(cancel_timer_fn):
                    for msid in (*member_sids, *owner_candidates):
                        with contextlib.suppress(Exception):
                            cancel_timer_fn(msid)
            halted.append(sc_id)

        if callable(sig_board_fn):
            with contextlib.suppress(Exception):
                sig_board_fn()
        return halted
    except Exception as exc:
        logger.debug("halt_owner_scopes_on_user_stop failed (%s): %s", owner_sid, exc)
        return halted
    finally:
        _rs._close_conn(conn, force_close=must_close)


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
            if pending_child.startswith(("pending-", "spawning:")):
                try:
                    ph_row = conn.execute(
                        "SELECT * FROM roster WHERE scope_id=? AND state!='retired' AND child_session=? LIMIT 1",
                        (scope_id, pending_child),
                    ).fetchone()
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
        # Seat binding hardening: the step may still carry a spawn placeholder (or be pending)
        # even though the live child session has started. Bind the live session id and activate
        # the lane here so progress/submit calls are never stuck behind a stale placeholder.
        if step is not None:
            try:
                step_row_now = dict(step)
                step_st_now = str(step_row_now.get("status") or "").strip().lower()
                step_cs_now = str(step_row_now.get("child_session") or "").strip()
                bind_sid = canon_sid if is_resume_wake else child_sid
                if step_st_now == "pending" or not step_cs_now or step_cs_now.startswith(("spawning:", "pending-")):
                    _rs._run_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE steps SET child_session=?, subagent_id=COALESCE(NULLIF(?, ''), subagent_id), "
                            "status=CASE WHEN status='pending' THEN 'active' ELSE status END, "
                            "started_ts=COALESCE(started_ts, ?) WHERE scope_id=? AND step_id=?",
                            (bind_sid, sub_id_str, time.time(), scope_id, int(step_row_now["step_id"])),
                        ),
                    )
                    refreshed = conn.execute(
                        "SELECT * FROM steps WHERE scope_id=? AND step_id=?",
                        (scope_id, int(step_row_now["step_id"])),
                    ).fetchone()
                    if refreshed is not None:
                        step = dict(refreshed)
            except Exception:
                pass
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
        _brain_on_subagent_start(conn, scope_id, sc_obj, eff_role or str(child_role or ""), step)

        if step:
            old_holder = f"step:{step['step_id']}"
            transfer_fn = getattr(bus_m, "claim_transfer", None)
            if callable(transfer_fn):
                try:
                    transfer_fn(conn, scope_id, old_holder, canon_sid)
                except Exception as exc:
                    logger.warning("claim_transfer failed (%s / %s -> %s): %s", scope_id, old_holder, canon_sid, exc)
            else:
                try:
                    _rs._run_write(conn, lambda: conn.execute("UPDATE claims SET holder_session=? WHERE scope_id=? AND holder_session=?", (canon_sid, scope_id, old_holder)))
                except Exception as exc:
                    logger.warning("claim holder update failed (%s / %s -> %s): %s", scope_id, old_holder, canon_sid, exc)

        if step and sub_id_str:
            try:
                _rs._run_write(conn, lambda: conn.execute("UPDATE steps SET subagent_id=? WHERE step_id=? AND (subagent_id IS NULL OR subagent_id='')", (sub_id_str, int(step["step_id"]))))
            except Exception as exc:
                logger.warning("step subagent_id backfill failed (step=%s): %s", step.get("step_id"), exc)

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
                    except Exception as exc:
                        logger.warning("roster_update_tip failed (%s -> %s): %s", canon_sid, child_sid, exc)
            if str(existing_member.get("state") or "") != "active":
                try:
                    _rs._run_write(conn, lambda: conn.execute("UPDATE roster SET state='active', stopped_ts=NULL, last_seen_ts=? WHERE scope_id=? AND child_session=? AND state!='retired'", (time.time(), scope_id, canon_sid)))
                except Exception as exc:
                    logger.warning("roster active state update failed (%s / %s): %s", scope_id, canon_sid, exc)
        else:
            ph_raw = str(existing_member["child_session"]) if existing_member else ""
            ph_sid = ph_raw if (ph_raw and (str((existing_member or {}).get("state") or "") == "spawning" or ph_raw.startswith(("spawning:", "pending-")))) else ""
            bind_fn = getattr(bus_m, "roster_bind_session", None)
            promote_fn = getattr(bus_m, "roster_promote_spawn", None)
            if (ph_sid or (existing_member and str(existing_member.get("child_session") or "") == child_sid)) and callable(bind_fn):
                bind_fn(
                    conn, scope_id, child_sid,
                    placeholder_session=ph_sid,
                    subagent_id=sub_id_str or str((step or {}).get("subagent_id") or "") or str((existing_member or {}).get("subagent_id") or ""),
                    goal=goal, context=_rs._coerce_text(kwargs.get("context"), 2000),
                    toolsets=kwargs.get("toolsets"), model=str(kwargs.get("model") or ""),
                    provider=str(kwargs.get("provider") or ""), endpoint=str(kwargs.get("endpoint") or ""),
                    root_parent_session_id=parent_sid, allowed_paths=allowed_paths or None,
                    role_name=role_name, role_profile=role_profile,
                )
            elif ph_sid and callable(promote_fn):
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

        # Propagate the seat -> scope/session binding into the in-RAM maps used by tool
        # handlers and wake routing. A live session id that differs from the canonical
        # roster row is aliased, and any cached negative non-swarm entry is cleared.
        bind_ram = getattr(_rs, "_bind_session_to_scope", None)
        if callable(bind_ram):
            try:
                bind_ram(
                    child_sid,
                    root_swarm_id,
                    scope_id,
                    canonical=(canon_sid if canon_sid != child_sid else ""),
                    role_profile=role_profile,
                )
                if canon_sid != child_sid:
                    bind_ram(canon_sid, root_swarm_id, scope_id, role_profile=role_profile)
            except Exception:
                pass
        _schedule_subagent_session_title(child_sid, role_name=role_name or role_profile, goal=goal, step=step)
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
        ha_mod = _import_plugin_module(__package__, "_runner.host_adapter")
        sp = ha_mod.host_adapter().session_persistence if ha_mod is not None else None
        open_persistence = sp.open_persistence() if sp is not None else None
        profile_scope = sp.profile_scope() if sp is not None else None
        stored_child_session = (
            sp.symbol("agent.subagents.sessions", "stored_child_session") if sp is not None else None
        )
        if not (callable(open_persistence) and callable(profile_scope) and callable(stored_child_session)):
            return tip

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


_BATON_HANDLED_ACTIONS = frozenset({
    "baton_dispatched_downstream",
    "baton_spawned_verifier",
    "baton_verified_close",
    "baton_integration_blocked",
    "p3_spawned_verifier",
    "p3_verified_close",
    "spawned_verifier",
    "spawned_refinery",
    "spawned_conflict_refinery",
    "replaced_crashed_verifier",
    "cyclic_edge_reassigned",
    "cyclic_edge_triggered",
    "cyclic_edge_escalated",
    "escalated_deterministic_verifier_blocker",
    "retried_coder",
    "reshaped_step",
    "frozen_escalated",
    "promoted_to_coordinator",
    "promotion_replan_wake",
    "scope_digest_ready",
    "campaign_round_advanced",
    "campaign_round_stopped",
})


def _is_warm_judge_role(role_prof_hint: str) -> bool:
    """True for judge/critic/verifier seats that should stay warm in ``waiting``."""
    raw = str(role_prof_hint or "").strip().lower()
    if not raw:
        return False
    resolve_fn = getattr(_policies, "resolve_role_profile", None)
    if callable(resolve_fn):
        with contextlib.suppress(Exception):
            prof = resolve_fn(raw)
            return bool(getattr(prof, "can_judge", False))
    return raw in ("verifier", "auditor", "breaker", "critic", "security", "judge", "reviewer")


def _seat_is_settled_for_dormant(conn: Any, scope_id: str, session_ids: tuple[str, ...]) -> bool:
    """True iff the seat has no open step, no open escalation, and no unresolved decision/blocker mail."""
    if conn is None or not scope_id or not session_ids:
        return False
    ph = ",".join("?" * len(session_ids))
    try:
        has_open = (
            conn.execute(
                f"SELECT 1 FROM steps WHERE scope_id=? AND status IN ('active', 'waiting') "
                f"AND child_session IN ({ph}) LIMIT 1",
                (scope_id, *session_ids),
            ).fetchone()
            is not None
        )
        if has_open:
            return False
        for erow in conn.execute(
            f"SELECT escalation_json FROM steps WHERE scope_id=? AND child_session IN ({ph}) "
            "AND escalation_json IS NOT NULL AND escalation_json != ''",
            (scope_id, *session_ids),
        ).fetchall():
            raw_esc = erow[0] if erow is not None else ""
            if not raw_esc:
                continue
            try:
                esc = json.loads(raw_esc) if isinstance(raw_esc, str) else raw_esc
            except Exception:
                esc = {}
            if isinstance(esc, Mapping) and (str(esc.get("state") or "").strip().lower() == "open" or bool(esc.get("frozen"))):
                return False
        has_msg = (
            conn.execute(
                f"SELECT 1 FROM messages WHERE scope_id=? AND resolved_ts IS NULL "
                f"AND kind IN ('need_decision', 'blocker') "
                f"AND (sender_session IN ({ph}) OR to_session IN ({ph})) LIMIT 1",
                (scope_id, *session_ids, *session_ids),
            ).fetchone()
            is not None
        )
        if has_msg:
            return False
    except Exception:
        return False
    return True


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
        scope_stopped_or_suspended = bool(
            is_scope_user_stopped(scope_id)
            or _scope_is_user_stopped_row(scope)
            or _rs.is_scope_suspended(scope)
        )

        step = _rs._step_for_session(conn, scope_id, canon_sid)
        step_st = str(step.get("status") or "") if step is not None else ""
        role_prof_hint = str((row or {}).get("role_profile") or (step or {}).get("role_profile") or child_role or "").strip().lower()
        is_coord_or_lead_hint = role_prof_hint in ("coordinator", "lead")
        clean_depart = bool(
            depart_low in ("completed", "done", "ok", "")
            and depart_low not in _CRASH_DEPART_STATUSES
            and "max_iterations" not in summary.lower()
        )
        is_transient_depart = is_transient_interrupt_reason(depart_low)
        crashed = (
            False
            if (
                scope_closing_or_closed
                or cancel_kind
                or scope_stopped_or_suspended
                or is_transient_depart
                or (is_coord_or_lead_hint and clean_depart)
            )
            else bool(
                depart_low in _CRASH_DEPART_STATUSES
                or step_st == "active"
                or (depart_low not in ("completed", "done", "ok", "") and "max_iterations" in summary.lower())
            )
        )

        if step is not None and not scope_closing_or_closed:
            step_id = int(step["step_id"])
            # Wave 29.2 (Silent Craftsman): before failing an unsubmitted active step, try an
            # implicit turn-end harvest when the leaf modified deliverables with valid current-tree
            # evidence (or a passing auto-oracle) — never burn an extra nag turn, never lose work.
            if (
                step_st == "active"
                and clean_depart
                and not cancel_kind
                and not scope_stopped_or_suspended
                and not is_coord_or_lead_hint
            ):
                try:
                    submit_mod = _import_plugin_module(__package__, "_tools.submit")
                    ah_fn = getattr(submit_mod, "auto_harvest_turn_end", None)
                    if callable(ah_fn):
                        ah = ah_fn(
                            conn,
                            scope_id,
                            session_id=child_sid,
                            canon_sid=canon_sid,
                            summary=summary,
                            ctx=_rs.get_plugin_ctx(),
                        )
                        if isinstance(ah, dict) and ah.get("harvested"):
                            step = _rs._step_for_session(conn, scope_id, canon_sid) or step
                            step_st = str(step.get("status") or "") if step is not None else ""
                            crashed = False
                except Exception as exc:
                    logger.debug("auto-harvest on subagent_stop skipped (%s): %s", scope_id, exc)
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
            elif cancel_kind == "park_close" or scope_stopped_or_suspended:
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

        _brain_fold_member_on_stop(
            conn,
            scope,
            scope_id,
            canon_sid,
            step,
            role_prof_hint,
            cancel_kind,
            scope_closing_or_closed,
            crashed,
            summary,
            status,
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

        # Run the deterministic outer loop / baton engine BEFORE deciding whether to wake
        # the coordinator or Primary, so baton promotions, retries, downstream dispatches,
        # and verified closes settle cleanly without emitting stale "dispatch next" or
        # phantom post-close wakes.
        on_done_res: dict[str, Any] | None = None
        if (
            not cancel_kind
            and not scope_stopped_or_suspended
            and scope_open
            and step is not None
            and not (is_coord_or_lead_hint and clean_depart and step_st == "active")
        ):
            on_done = getattr(ld, "on_step_completed", None) if ld is not None else None
            if callable(on_done):
                with _bind_scope_owner_ctx(ld, root_swarm_id), _suppress_post_tool_call_ctx(False):
                    raw_res = on_done(_rs.get_plugin_ctx(), conn, scope_id, int(step["step_id"]))
                    if isinstance(raw_res, Mapping):
                        on_done_res = dict(raw_res)
            step = _rs._step_for_session(conn, scope_id, canon_sid)

        scope_after = _rs._scope_get(conn, scope_id) or scope
        scope_still_open = bool(
            scope_after
            and str(scope_after.get("state") or "") == "open"
            and not scope_after.get("closed_ts")
        )
        _on_done_action = str((on_done_res or {}).get("action") or "").strip().lower()
        _on_done_wake = (on_done_res or {}).get("wake") if isinstance(on_done_res, Mapping) else None
        _on_done_spawn = (on_done_res or {}).get("spawn") if isinstance(on_done_res, Mapping) else None
        _retry_actually_dispatched = bool(
            (on_done_res or {}).get("baton_engine")
            or (isinstance(_on_done_wake, Mapping) and (_on_done_wake.get("woke") or _on_done_wake.get("steered")))
            or (isinstance(_on_done_spawn, Mapping) and _on_done_spawn.get("ok") is True)
        )
        _on_done_handled = bool(
            on_done_res is not None
            and (
                on_done_res.get("closed")
                or (
                    _on_done_action in _BATON_HANDLED_ACTIONS
                    and (_on_done_action != "retried_coder" or _retry_actually_dispatched)
                )
            )
        )

        # Auto-retire settled non-coordinator, non-warm-judge seats to ``dormant`` so 50+ task
        # campaigns do not leak ``waiting`` seats in tree_live/UI while keeping ``roster_try_wake``
        # revival intact.
        open_st_ids = tuple(dict.fromkeys(x for x in (canon_sid, child_sid, tip_sid) if x))
        seat_row_now = _rs._roster_row(conn, scope_id, canon_sid) or row
        seat_state_now = str((seat_row_now or {}).get("state") or "")
        if (
            scope_still_open
            and not crashed
            and not cancel_kind
            and not scope_stopped_or_suspended
            and not is_ephemeral
            and not is_retired
            and seat_row_now
            and seat_state_now in ("waiting", "idle", "sleeping")
            and not is_coord_or_lead_hint
            and canon_sid != str((scope or {}).get("owner_session") or "")
            and not _is_warm_judge_role(role_prof_hint)
            and not (park_res.get("unread_mentions") or [])
            and _seat_is_settled_for_dormant(conn, scope_id, open_st_ids)
        ):
            _dorm_now = time.time()
            _rs._run_write(
                conn,
                lambda: conn.execute(
                    "UPDATE roster SET state='dormant', pending_wake=0, "
                    "stopped_ts=COALESCE(stopped_ts, ?), last_seen_ts=? "
                    "WHERE scope_id=? AND child_session=? AND state IN ('waiting', 'idle', 'sleeping')",
                    (_dorm_now, _dorm_now, scope_id, canon_sid),
                ),
            )
            seat_row_now = _rs._roster_row(conn, scope_id, canon_sid) or seat_row_now
            seat_state_now = str((seat_row_now or {}).get("state") or "")

        # Coordinator resumption: only wake when the scope is still open and the deterministic
        # outer loop / baton engine has not already dispatched, retried, escalated, or closed.
        if (
            scope_still_open
            and not _on_done_handled
            and not cancel_kind
            and not scope_stopped_or_suspended
            and not is_ephemeral
            and not is_retired
            and seat_row_now
            and seat_state_now != "retired"
            and not is_coord_or_lead_hint
            and canon_sid != str((scope or {}).get("owner_session") or "")
        ):
            resume_fn = getattr(ld, "resume_coordinator_after_seat", None) if ld is not None else None
            if callable(resume_fn):
                try:
                    resume_fn(
                        conn,
                        root_swarm_id,
                        scope_id,
                        seat_session=canon_sid,
                        seat_name=str((seat_row_now or {}).get("role_name") or ""),
                        step_id=int(step["step_id"]) if step is not None else 0,
                        status=status,
                        summary=summary,
                        reason="seat_stop",
                        ctx=_rs.get_plugin_ctx(),
                    )
                    mark_fn = getattr(ld, "mark_seat_stop_notified", None)
                    if callable(mark_fn):
                        mark_fn(scope_id, canon_sid)
                except Exception as exc:
                    logger.debug("coordinator resume after seat stop skipped: %s", exc)

        row_after = _rs._roster_row(conn, scope_id, canon_sid) or row
        state_after = str((row_after or {}).get("state") or "")

        if scope_closing_or_closed or cancel_kind in ("cancel", "retire") or is_ephemeral:
            capacity_mode = "retire"
        elif scope_stopped_or_suspended:
            capacity_mode = "park"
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

        if (
            not cancel_kind
            and not scope_stopped_or_suspended
            and row_after
            and not is_ephemeral
            and not is_retired
            and scope_open
            and state_after != "retired"
        ):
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
                                    "hive_scope(action='retire', target='@name'), and close the scope via "
                                    "hive_scope(action='close', summary=..., attachments=[...]) with complete verified proof."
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
        is_transient_int = is_transient_interrupt_reason(exit_low)
        # GBA-03 / INT-SKIP: require an explicit user-stop reason in _EXPLICIT_USER_STOP_REASONS —
        # NEVER stamp USER_PAUSE on transient interrupts OR ambiguous (interrupted=True, reason="").
        is_user_stop = bool(exit_low) and (exit_low in _EXPLICIT_USER_STOP_REASONS) and not is_transient_int
        if is_user_stop:
            with contextlib.suppress(Exception):
                halt_owner_scopes_on_user_stop(sid, reason=exit_low or "interrupted", actor="user")
        is_abort_or_fail = (
            bool(interrupted) or bool(failed) or (completed is False)
            or exit_low in {"interrupted", "interrupted_during_api_call", "aborted", "cancelled", "canceled", "failed", "error"}
        )
        reason = exit_low or ("interrupted" if interrupted else ("failed" if failed else "session_end"))
        _rs._clear_live_activity(canon, sid, reason=reason)
        cap = _capacity_module()
        if cap is not None:
            bound = cap.REGISTRY.agent_for(canon) or cap.REGISTRY.agent_for(sid)
            if bound:
                with contextlib.suppress(Exception):
                    # Keep transient API interrupts parked (recoverable) rather than retired.
                    cap.release_agent(
                        bound[0],
                        bound[1],
                        mode="park" if is_transient_int else ("retire" if is_abort_or_fail else "park"),
                        session_id=canon,
                    )
        has_stream = canon in _event_hub.LIVE_MEMBER_STREAM or sid in _event_hub.LIVE_MEMBER_STREAM
        if coords or has_stream:
            r_id = coords[0] if coords else ""
            sc_id = coords[1] if coords else ""
            if is_abort_or_fail and not is_transient_int:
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
        why = str(reason or "").strip()
        why_low = why.lower()
        is_transient_int = is_transient_interrupt_reason(why_low)
        # GBA-03: explicit allowlist — NEVER stamp USER_PAUSE on gateway_shutdown, restart,
        # oom, idle_timeout, loop_stopped, error, or empty reason!
        is_explicit_user_stop = bool(why_low) and (why_low in _EXPLICIT_USER_STOP_REASONS) and not is_transient_int
        eff_reason = why or "loop_stopped"
        sids = _rs._sessions_for_key_or_id(session_key, session_id)
        for sid in sids:
            if is_explicit_user_stop:
                with contextlib.suppress(Exception):
                    halt_owner_scopes_on_user_stop(sid, reason=eff_reason, actor="user")
            else:
                logger.debug("agent_loop_stopped non-user reason kept recoverable: sid=%s reason=%s", sid, eff_reason)
            canon = _rs._tip_alias_get(sid) or sid
            coords = _rs._session_coords_get(canon) or _rs._session_coords_get(sid)
            _rs._clear_live_activity(canon, sid, reason=eff_reason)
            if coords or canon in _event_hub.LIVE_MEMBER_STREAM or sid in _event_hub.LIVE_MEMBER_STREAM:
                r_id = coords[0] if coords else ""
                sc_id = coords[1] if coords else ""
                if is_explicit_user_stop:
                    clear_targets = [canon]
                    if sid != canon and sid in _event_hub.LIVE_MEMBER_STREAM:
                        clear_targets.append(sid)
                    _rs._clear_member_stream_immediate(*clear_targets, root_swarm_id=r_id, scope_id=sc_id, reason=eff_reason)
                else:
                    if canon in _event_hub.LIVE_MEMBER_STREAM:
                        _rs._settle_member_stream(canon, root_swarm_id=r_id, scope_id=sc_id, reason=eff_reason)
                    if sid != canon and sid in _event_hub.LIVE_MEMBER_STREAM:
                        _rs._settle_member_stream(sid, root_swarm_id=r_id, scope_id=sc_id, reason=eff_reason)
        skey = str(session_key or "").strip()
        if skey and skey not in sids and is_explicit_user_stop:
            with contextlib.suppress(Exception):
                halt_owner_scopes_on_user_stop(skey, reason=eff_reason, actor="user")
    except Exception as exc:
        logger.debug("agent_loop_stopped live activity clear skipped: %s", exc)


def _on_session_reset(*, session_id: str = "", old_session_id: str = "", session_key: str = "", **_: Any) -> None:
    try:
        for sid in _rs._sessions_for_key_or_id(session_key, session_id, old_session_id):
            canon = _rs._tip_alias_get(sid) or sid
            coords = _rs._session_coords_get(canon) or _rs._session_coords_get(sid)
            _rs._clear_live_activity(canon, sid, reason="session_reset")
            with contextlib.suppress(Exception):
                _rs._session_coords_pop(canon)
                if sid != canon:
                    _rs._session_coords_pop(sid)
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


# ── Wave 28.4: 3-Tier File Brain lifecycle wiring ──────────────────────────
# The brain package (``packages/plugin/_brain/**``) is imported lazily and every call is
# fail-safe: an absent or partial brain never breaks a scope open/close or a hook. The
# hooks here own the durable project brain at scope open, fold every departing worker /
# judge lease, and on scope_close fold verified workstreams into HANDOVER, flip the
# ledger, invoke the cartographer hook when present, and garbage-collect the mission tree.

_HELPER_ROLE_NAMES = frozenset(
    {"briefer", "chore", "toolsmith", "secretary", "refinery", "steward", "stewards", "helper"}
)
_BRAIN_SUBMODULES = ("", "layout", "lease_desk", "fold_up", "ledger", "recitation", "shift_ritual")
_BRAIN_MODS_CACHE: dict[str, tuple[tuple[str, ...], list[Any]]] = {}


def _brain_reset_cache() -> None:
    """Test/lifecycle seam: forget cached ``_brain`` module resolution."""
    _BRAIN_MODS_CACHE.clear()


def _brain_pkg_roots() -> list[str]:
    roots: list[str] = []
    pkg = str(__package__ or "")
    if pkg:
        root = pkg.rsplit(".", 1)[0] if "." in pkg else pkg
        roots.append(root)
    # Keep this plugin's own package root first: a ``plugin._brain`` imported by
    # another test/host must never shadow the sibling brain fixture mounted on the
    # package that owns this lifecycle module.
    for name in list(sys.modules.keys()):
        if "._brain" in name:
            root = name.split("._brain", 1)[0]
            if root and root not in roots:
                roots.append(root)
    for cand in ("hermes_swarm", "plugin", "packages.plugin", ""):
        if cand not in roots:
            roots.append(cand)
    return roots


def _brain_modules() -> list[Any]:
    """Resolved ``_brain`` modules (root + layout/lease_desk/fold_up/ledger), or ``[]``."""
    for root in _brain_pkg_roots():
        base = f"{root}._brain" if root else "_brain"
        loaded_key = tuple(
            sorted(
                n for n in sys.modules if n == base or n.startswith(f"{base}.")
            )
        )
        cached = _BRAIN_MODS_CACHE.get(root)
        if cached is not None and cached[0] == loaded_key:
            if cached[1]:
                return list(cached[1])
            continue
        found: list[Any] = []
        seen: set[int] = set()
        for sub in _BRAIN_SUBMODULES:
            mname = base + (f".{sub}" if sub else "")
            mod = sys.modules.get(mname)
            if mod is None:
                try:
                    mod = importlib.import_module(mname)
                except Exception:
                    mod = None
            if mod is not None and id(mod) not in seen:
                seen.add(id(mod))
                found.append(mod)
        _BRAIN_MODS_CACHE[root] = (loaded_key, found)
        if found:
            return found
    return []


def _brain_fn(*names: str) -> Any:
    for mod in _brain_modules():
        for name in names:
            fn = getattr(mod, name, None)
            if callable(fn):
                return fn
    return None


def _brain_result_path(result: Any, keys: tuple[str, ...]) -> str:
    if isinstance(result, Mapping):
        for key in keys:
            val = result.get(key)
            if val:
                return str(val)
        path_val = result.get("path")
        if path_val:
            return str(path_val)
    elif isinstance(result, (str, os.PathLike)):
        return str(result)
    return ""


def _brain_role_tier(role_profile: Any = "", profile_obj: Any = None) -> str:
    """Classify a seat via canonical ``_policies`` predicates: helper / coordinator / judge / worker."""
    low = str(role_profile or "").strip().lower().lstrip("@")
    if profile_obj is None and low:
        with contextlib.suppress(Exception):
            profile_obj = _policies.resolve_role_profile(low)
    name = str(getattr(profile_obj, "name", low) or low).strip().lower()
    is_steward = False
    with contextlib.suppress(Exception):
        is_steward = bool(getattr(profile_obj, "steward", False) or _policies.is_steward_role(low))
    if (
        name in _HELPER_ROLE_NAMES
        or low in _HELPER_ROLE_NAMES
        or is_steward
        or name.startswith("steward")
        or low.startswith("steward")
    ):
        return "helper"
    if profile_obj is not None:
        if bool(getattr(profile_obj, "can_manage", False)):
            return "coordinator"
        if bool(getattr(profile_obj, "can_judge", False)):
            return "judge"
        return "worker"
    if _policies.is_manager_role(low):
        return "coordinator"
    if _policies.is_judge_role(low):
        return "judge"
    return "worker"


def _brain_scope_project_root(conn: Any, scope_id: str, scope: Any = None) -> str:
    """Best-effort project root for a scope row (loop_spec -> step packet)."""
    sc: Mapping[str, Any] | None = scope if isinstance(scope, Mapping) else None
    if sc is None and conn is not None and scope_id:
        with contextlib.suppress(Exception):
            sc = _rs._scope_get(conn, scope_id) or _rs._bus_mod().scope_get(conn, scope_id)
    if isinstance(sc, Mapping):
        raw_ls = sc.get("loop_spec_json")
        ls: Any = raw_ls
        if isinstance(raw_ls, str):
            try:
                ls = json.loads(raw_ls or "{}")
            except Exception:
                ls = {}
        if isinstance(ls, Mapping):
            for key in ("project_root", "cwd", "space_path"):
                val = str(ls.get(key) or "").strip()
                if val:
                    return val
        for key in ("project_root", "cwd", "space_path"):
            val = str(sc.get(key) or "").strip()
            if val:
                return val
    if conn is not None and scope_id:
        with contextlib.suppress(Exception):
            row = conn.execute(
                "SELECT work_packet_json FROM steps WHERE scope_id = ? ORDER BY step_id ASC LIMIT 1",
                (scope_id,),
            ).fetchone()
            if row is not None:
                pkt = json.loads((row["work_packet_json"] if isinstance(row, Mapping) else row[0]) or "{}")
                if isinstance(pkt, Mapping):
                    for key in ("project_root", "cwd"):
                        val = str(pkt.get(key) or "").strip()
                        if val:
                            return val
    return ""


def _brain_vision_anchor(scope: Any) -> Any:
    if not isinstance(scope, Mapping):
        return None
    raw = scope.get("vision_anchor_json")
    if isinstance(raw, str) and raw.strip():
        try:
            return json.loads(raw)
        except Exception:
            return raw
    raw2 = scope.get("vision_anchor")
    return raw2 if raw2 not in (None, "") else None


def _brain_add_git_exclude(project_root: str) -> None:
    """Keep brain durability files out of the user's git diff (local info/exclude, never a tracked file)."""
    root = str(project_root or "").strip()
    if not root or not os.path.isdir(root):
        return
    with contextlib.suppress(Exception):
        git_marker = os.path.join(root, ".git")
        if not os.path.exists(git_marker):
            return
        git_dir = git_marker
        if os.path.isfile(git_marker):
            with open(git_marker, "r", encoding="utf-8", errors="replace") as fh:
                line = fh.read().strip()
            if line.lower().startswith("gitdir:"):
                raw = line.split(":", 1)[1].strip()
                git_dir = raw if os.path.isabs(raw) else os.path.join(root, raw)
        exclude_dir = os.path.join(git_dir, "info")
        if not os.path.isdir(exclude_dir):
            return
        exclude_path = os.path.join(exclude_dir, "exclude")
        existing = ""
        if os.path.isfile(exclude_path):
            with open(exclude_path, "r", encoding="utf-8", errors="replace") as fh:
                existing = fh.read()
        wanted = [".swarm/brain/"]
        missing = [line for line in wanted if line not in existing.splitlines()]
        if missing:
            prefix = "" if (not existing or existing.endswith("\n")) else "\n"
            with open(exclude_path, "a", encoding="utf-8") as fh:
                fh.write(prefix + "\n".join(missing) + "\n")


def _vision_anchor_text(value: Any, scope: Any = None) -> str:
    """Extract a clean single-line vision string from a vision_anchor payload or scope row."""
    raw = value if value not in (None, "") else _brain_vision_anchor(scope)
    if isinstance(raw, Mapping):
        for key in ("goal", "vision", "objective", "text"):
            v = raw.get(key)
            if isinstance(v, str) and v.strip():
                return " ".join(v.split()).strip()
        return ""
    if isinstance(raw, str) and raw.strip():
        s = raw.strip()
        if s.startswith("{"):
            with contextlib.suppress(Exception):
                parsed = json.loads(s)
                if isinstance(parsed, Mapping):
                    return _vision_anchor_text(parsed)
        return " ".join(s.split()).strip()
    if isinstance(scope, Mapping):
        raw_ls = scope.get("loop_spec_json")
        if isinstance(raw_ls, str) and raw_ls.strip():
            with contextlib.suppress(Exception):
                ls = json.loads(raw_ls)
                if isinstance(ls, Mapping) and str(ls.get("goal") or "").strip():
                    return " ".join(str(ls["goal"]).split()).strip()
    return ""


def _brain_scope_deliverable_root(
    conn: Any,
    scope_id: str,
    scope: Any,
    project_root: str,
    *,
    vision_anchor: Any = None,
) -> str:
    """Resolve the deliverable_root subfolder for a scope (never escapes *project_root*)."""
    root = str(project_root or "").strip()
    if not root:
        return ""
    if isinstance(scope, Mapping):
        raw_ls = scope.get("loop_spec_json")
        if isinstance(raw_ls, str) and raw_ls.strip():
            with contextlib.suppress(Exception):
                ls = json.loads(raw_ls)
                if isinstance(ls, Mapping) and str(ls.get("deliverable_root") or "").strip():
                    return str(ls["deliverable_root"]).strip()
        elif isinstance(scope.get("deliverable_root"), str) and scope["deliverable_root"].strip():
            return scope["deliverable_root"].strip()
    fn = _brain_fn("resolve_deliverable_root")
    if callable(fn):
        goal_txt = _vision_anchor_text(vision_anchor, scope)
        steps_list: list[Any] = []
        if conn is not None and scope_id:
            with contextlib.suppress(Exception):
                rows = conn.execute(
                    "SELECT work_packet_json FROM steps WHERE scope_id = ?",
                    (scope_id,),
                ).fetchall()
                steps_list = [dict(r) if isinstance(r, Mapping) else {"work_packet_json": r[0]} for r in rows]
        with contextlib.suppress(Exception):
            resolved = fn(root, goal=goal_txt, steps=steps_list or None, allow_missing=True)
            if resolved:
                return str(resolved)
    return root


def _brain_ensure_project(
    project_root: str,
    *,
    conn: Any = None,
    scope_id: str = "",
    scope: Any = None,
    vision_anchor: Any = None,
    deliverable_root: str = "",
) -> dict[str, Any]:
    """Ensure the Tier-1 project brain exists (no-op when ``_brain`` is absent)."""
    root = str(project_root or "").strip()
    if not root and conn is not None and scope_id:
        root = _brain_scope_project_root(conn, scope_id, scope)
    if not root or not os.path.isdir(root):
        # Never materialize (or create) a project brain for a missing/unwritable root.
        return {"available": False, "project_dir": "", "deliverable_root": "", "result": None}
    fn = _brain_fn("ensure_project_brain")
    if scope is None and conn is not None and scope_id:
        with contextlib.suppress(Exception):
            scope = _rs._scope_get(conn, scope_id) or _rs._bus_mod().scope_get(conn, scope_id)
    primary_session = str((scope or {}).get("owner_session") or "") if isinstance(scope, Mapping) else ""
    droot = str(deliverable_root or "").strip() or _brain_scope_deliverable_root(
        conn, scope_id, scope, root, vision_anchor=vision_anchor
    )
    vision_txt = _vision_anchor_text(vision_anchor, scope)
    result: Any = None
    if callable(fn):
        with contextlib.suppress(Exception):
            # Project-durable Tier-1 brain resolves without scope_id anchored to deliverable_root.
            result = fn(
                root,
                primary_session=primary_session,
                deliverable_root=droot if droot != root else None,
                goal=vision_txt,
            )
    path = _brain_result_path(
        result,
        ("project_dir", "brain_dir", "project_brain", "project_brain_dir", "path", "root"),
    )
    if not path:
        bd_fn = _brain_fn("brain_dir")
        if callable(bd_fn):
            with contextlib.suppress(Exception):
                path = str(bd_fn(droot if droot and os.path.isdir(droot) else root))
    if not path:
        path = os.path.join(root, ".swarm", "brain")
    if vision_txt and path:
        seed_fn = _brain_fn("seed_north_star_if_placeholder")
        if callable(seed_fn):
            with contextlib.suppress(Exception):
                seed_fn(
                    path,
                    primary_session=primary_session,
                    vision_anchor=vision_txt,
                    deliverable_root=droot if droot != root else "",
                    scope_id=scope_id,
                )
    if fn is not None:
        exclude_root = droot if (droot and os.path.isdir(droot)) else root
        try:
            in_repo_swarm = os.path.normcase(os.path.abspath(path)).startswith(
                os.path.normcase(os.path.abspath(os.path.join(exclude_root, ".swarm")))
            )
        except Exception:
            in_repo_swarm = False
        if in_repo_swarm:
            _brain_add_git_exclude(exclude_root)
    return {
        "available": fn is not None,
        "project_dir": path,
        "deliverable_root": droot,
        "result": result if isinstance(result, Mapping) else {},
    }


def _brain_mission_root(scope_id: str) -> str:
    sid = str(scope_id or "").strip()
    if not sid:
        return ""
    fn = _brain_fn("mission_root")
    if fn is None:
        return ""
    result: Any = None
    with contextlib.suppress(Exception):
        result = fn(None, sid)
    return _brain_result_path(result, ("mission_root", "mission_dir", "path", "dir"))


def _brain_lease_dir(scope_id: str, step_id: int, role_profile: str, *, workstream: str = "") -> str:
    del workstream
    fn = _brain_fn("lease_dir")
    if fn is None:
        return ""
    result: Any = None
    with contextlib.suppress(Exception):
        result = fn(None, str(scope_id or ""), int(step_id or 0), str(role_profile or "worker"))
    return _brain_result_path(result, ("lease_dir", "lease_path", "path", "dir"))


def _brain_persist_dead_ends(conn: Any, scope_id: str, step_id: int, dead_ends: Any) -> None:
    """Persist Attempt-N's Ruled-Out Dead Ends on the step packet for the next attempt."""
    if conn is None or not scope_id or not step_id or not dead_ends:
        return
    items = [str(x).strip() for x in (dead_ends if isinstance(dead_ends, (list, tuple)) else [dead_ends]) if str(x).strip()]
    if not items:
        return
    with contextlib.suppress(Exception):
        row = conn.execute(
            "SELECT work_packet_json FROM steps WHERE scope_id = ? AND step_id = ?",
            (scope_id, int(step_id)),
        ).fetchone()
        if row is None:
            return
        raw = row["work_packet_json"] if isinstance(row, Mapping) else row[0]
        pkt = json.loads(raw or "{}")
        if not isinstance(pkt, dict):
            pkt = {}
        existing = pkt.get("brain_ruled_out_dead_ends")
        merged = [str(x).strip() for x in (existing if isinstance(existing, list) else []) if str(x).strip()]
        for item in items:
            if item not in merged:
                merged.append(item)
        pkt["brain_ruled_out_dead_ends"] = merged
        _rs._run_write(
            conn,
            lambda: conn.execute(
                "UPDATE steps SET work_packet_json = ? WHERE scope_id = ? AND step_id = ?",
                (json.dumps(pkt), scope_id, int(step_id)),
            ),
        )


def _brain_fold_member_lease(
    conn: Any,
    scope_id: str,
    step: Any,
    *,
    role_profile: str = "",
    reason: str = "done",
    outcome: str = "",
    summary: str = "",
    profile_obj: Any = None,
) -> dict[str, Any]:
    """Fold one worker/judge lease up (and GC it); helpers/coordinators are skipped."""
    tier = _brain_role_tier(role_profile, profile_obj=profile_obj)
    if tier not in ("worker", "judge"):
        return {}
    if not isinstance(step, Mapping) and not step:
        return {}
    step_row = step if isinstance(step, Mapping) else {}
    step_id = int(step_row.get("step_id") or 0)
    lp = str(step_row.get("lane_key") or step_row.get("name") or "").strip()
    raw_pkt = step_row.get("work_packet_json")
    pkt: dict[str, Any] = {}
    if isinstance(raw_pkt, str) and raw_pkt.strip():
        with contextlib.suppress(Exception):
            parsed = json.loads(raw_pkt)
            if isinstance(parsed, dict):
                pkt = parsed
    elif isinstance(step_row.get("work_packet"), dict):
        pkt = dict(step_row["work_packet"])
    if str(pkt.get("brain_seat_tier") or "").strip().lower() in ("helper", "coordinator"):
        return {}
    workstream = str(pkt.get("workstream") or "").strip()
    project_root = _brain_scope_project_root(conn, scope_id)
    lease_path = str(pkt.get("brain_lease_dir") or pkt.get("lease_dir") or "").strip()
    if not lease_path and step_id:
        lease_path = _brain_lease_dir(scope_id, step_id, role_profile, workstream=workstream)
    fn = _brain_fn("fold_up_lease")
    if fn is None:
        return {}
    result: Any = None
    with contextlib.suppress(Exception):
        result = fn(
            None,
            str(scope_id or ""),
            step_id,
            role_profile,
            ws_slug=workstream,
            lease_path=lease_path or None,
            outcome=outcome or reason,
            attempt=int(step_row.get("attempt") or 0) or None,
            remove=True,
        )
    dead = []
    if isinstance(result, Mapping):
        raw_dead = (
            result.get("ruled_out_dead_ends")
            or result.get("dead_ends")
            or result.get("negative_knowledge")
            or pkt.get("brain_ruled_out_dead_ends")
        )
        if isinstance(raw_dead, (list, tuple)):
            dead = [str(x).strip() for x in raw_dead if str(x).strip()]
        elif isinstance(raw_dead, str) and raw_dead.strip():
            dead = [raw_dead.strip()]
    if dead and step_id:
        _brain_persist_dead_ends(conn, scope_id, step_id, dead)
    # The lease is dispensable: even if the brain's fold-up failed to unlink, GC it now.
    if lease_path and os.path.isdir(lease_path) and "leases" in os.path.normpath(lease_path):
        with contextlib.suppress(Exception):
            shutil.rmtree(lease_path, ignore_errors=True)
    return dict(result) if isinstance(result, Mapping) else {"ok": bool(result)}


def _brain_read_ledger(project_root: str) -> list[Any]:
    fn = _brain_fn("read_ledger")
    if fn is None:
        return []
    result: Any = None
    with contextlib.suppress(Exception):
        result = fn(project_root)
    if isinstance(result, Mapping):
        for key in ("items", "entries", "ledger", "requirements"):
            if isinstance(result.get(key), list):
                return list(result[key])
        return []
    return list(result) if isinstance(result, (list, tuple)) else []


def _brain_flip_ledger(project_root: str, ids: list[str], *, verified_by: str = "", evidence_ref: str = "") -> Any:
    fn = _brain_fn("flip_ledger_items")
    if fn is None or not ids:
        return None
    with contextlib.suppress(Exception):
        return fn(
            project_root,
            list(ids),
            verified_by=verified_by,
            evidence_ref=evidence_ref,
            passes=True,
        )
    return None


def _brain_scope_descendants(conn: Any, scope_id: str) -> list[str]:
    """``scope_id`` plus its descendant scope ids (root tree when root scope is closed)."""
    ids = [scope_id]
    if conn is None or not scope_id:
        return ids
    with contextlib.suppress(Exception):
        row = conn.execute("SELECT root_swarm_id FROM scopes WHERE scope_id = ?", (scope_id,)).fetchone()
        root_id = str((row["root_swarm_id"] if isinstance(row, Mapping) else row[0]) or scope_id) if row else scope_id
        rows = conn.execute(
            "SELECT scope_id, parent_scope_id FROM scopes WHERE root_swarm_id = ? OR scope_id = ?",
            (root_id, scope_id),
        ).fetchall()
        children: dict[str, list[str]] = {}
        all_ids: set[str] = {scope_id}
        for r in rows:
            sid = str(r["scope_id"] if isinstance(r, Mapping) else r[0] or "").strip()
            pid = str(r["parent_scope_id"] if isinstance(r, Mapping) else r[1] or "").strip()
            if not sid:
                continue
            all_ids.add(sid)
            if pid:
                children.setdefault(pid, []).append(sid)
        stack = [scope_id]
        seen: set[str] = set()
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            if cur != scope_id:
                ids.append(cur)
            stack.extend(children.get(cur, []))
        if root_id == scope_id and len(all_ids) > len(seen):
            # Closing the root scope closes the whole room tree.
            ids.extend(sorted(all_ids - seen))
    return ids


def _brain_close_scope_one(
    conn: Any,
    scope_id: str,
    *,
    verified: bool = False,
    summary: str = "",
    closed_by: str = "",
    cancelled: bool = False,
    close_result: Any = None,
    include_descendants: bool = False,
) -> dict[str, Any]:
    """Fold verified workstreams -> HANDOVER, flip ledger, cartographer hook, GC mission tree."""
    sid = str(scope_id or "").strip()
    if not sid:
        return {"ok": False}
    scope = None
    with contextlib.suppress(Exception):
        scope = _rs._scope_get(conn, sid) or _rs._bus_mod().scope_get(conn, sid)
    project_root = _brain_scope_project_root(conn, sid, scope)
    # EL-03: cancelled scopes NEVER fold handovers, domain briefs, or flip ledger items.
    scope_state_low = str((scope or {}).get("state") or "").strip().lower() if isinstance(scope, Mapping) else ""
    scope_closed_by_low = str((scope or {}).get("closed_by") or "").strip().lower() if isinstance(scope, Mapping) else ""
    is_cancelled = (
        bool(cancelled)
        or scope_state_low in ("cancelled", "canceled")
        or scope_closed_by_low in ("user_stop", "user_cancel", "cancelled", "canceled", "cancel", "force_stop")
    )
    if is_cancelled:
        mission = _brain_mission_root(sid)
        removed_mission = False
        if mission and os.path.isdir(mission):
            norm = os.path.normcase(os.path.abspath(mission))
            root_norm = os.path.normcase(os.path.abspath(project_root)) if project_root else ""
            if not root_norm or norm != root_norm:
                with contextlib.suppress(Exception):
                    shutil.rmtree(mission, ignore_errors=True)
                    removed_mission = not os.path.isdir(mission)
        clear_fn = _brain_fn("clear_ram_brain")
        if callable(clear_fn):
            with contextlib.suppress(Exception):
                clear_fn(sid)
        return {
            "ok": True,
            "scope_id": sid,
            "project_root": project_root,
            "cancelled": True,
            "fold": {},
            "mission_dir": mission,
            "mission_removed": removed_mission,
        }
    ensure_info = _brain_ensure_project(project_root, conn=conn, scope_id=sid, scope=scope)
    droot = str(ensure_info.get("deliverable_root") or project_root or "")
    anchored_bd = str(ensure_info.get("project_dir") or "")

    verified_domains: set[str] = set()
    fold_result: Any = None
    # Fold any still-live Worker/Judge leases (skipped/abandoned on close) before mission GC.
    if conn is not None:
        with contextlib.suppress(Exception):
            for sid_tree in _brain_scope_descendants(conn, sid):
                rows = conn.execute(
                    "SELECT * FROM steps WHERE scope_id = ? AND COALESCE(work_packet_json, '') LIKE '%brain_lease_dir%'",
                    (sid_tree,),
                ).fetchall()
                for r in rows:
                    step_d = dict(r) if isinstance(r, Mapping) else dict(r)
                    raw_pkt = step_d.get("work_packet_json")
                    pkt = json.loads(raw_pkt or "{}") if isinstance(raw_pkt, str) and raw_pkt.strip() else {}
                    if not isinstance(pkt, Mapping):
                        pkt = {}
                    lp = str(pkt.get("brain_lease_dir") or pkt.get("lease_dir") or "").strip()
                    if not lp or not os.path.isdir(lp):
                        continue
                    st_low = str(step_d.get("status") or "").strip().lower()
                    reason = "skipped" if st_low in ("pending", "active", "waiting", "skipped", "blocked") else (st_low or "retired")
                    _brain_fold_member_lease(
                        conn,
                        sid_tree,
                        step_d,
                        role_profile=str(pkt.get("brain_requested_role") or step_d.get("role_profile") or "worker"),
                        reason=reason,
                        outcome=reason,
                        summary=summary,
                    )
    ledger_entries_pre: list[Any] = _brain_read_ledger(anchored_bd or droot or project_root) if project_root else []
    pre_domains: set[str] = set()
    if verified and conn is not None:
        with contextlib.suppress(Exception):
            for sid_tree in _brain_scope_descendants(conn, sid):
                for r in conn.execute(
                    "SELECT work_packet_json FROM steps WHERE scope_id = ? AND status = 'done'",
                    (sid_tree,),
                ).fetchall():
                    raw_pkt = r["work_packet_json"] if isinstance(r, Mapping) else r[0]
                    pkt = json.loads(raw_pkt or "{}")
                    if isinstance(pkt, Mapping):
                        dom = pkt.get("workstream") or pkt.get("domain")
                        if dom and str(dom).strip():
                            pre_domains.add(str(dom).strip())
    if verified and not pre_domains:
        with contextlib.suppress(Exception):
            _mission_pre = _brain_mission_root(sid)
            _ws_pre = os.path.join(_mission_pre, "workstreams") if _mission_pre else ""
            if _ws_pre and os.path.isdir(_ws_pre):
                for _name in os.listdir(_ws_pre):
                    if os.path.isdir(os.path.join(_ws_pre, _name)):
                        pre_domains.add(_name)
    pre_verified_ids: list[str] = []
    if verified:
        for e in ledger_entries_pre:
            if not isinstance(e, Mapping) or e.get("passes"):
                continue
            eid = str(e.get("id") or "").strip()
            if not eid:
                continue
            dom = str(e.get("domain") or "").strip()
            if not pre_domains or not dom or dom in pre_domains:
                pre_verified_ids.append(eid)
    verified_domains.update(pre_domains)
    close_fn = _brain_fn("close_scope_fold")
    if close_fn is not None and project_root:
        with contextlib.suppress(Exception):
            fold_result = close_fn(
                None,
                sid,
                project_root,
                brain_dir=anchored_bd or None,
                deliverable_root=droot,
                goal=_vision_anchor_text(None, scope),
                verified_ids=list(pre_verified_ids),
                verified_items=[{"id": i, "verified_by": str(closed_by or "scope_close")} for i in pre_verified_ids],
                domains=sorted(pre_domains),
                summary=str(summary or ""),
                verified_by=str(closed_by or "scope_close"),
            )
        if isinstance(fold_result, Mapping):
            for key in ("verified_workstreams", "verified_domains", "domains", "domains_updated", "workstreams"):
                val = fold_result.get(key)
                if isinstance(val, Mapping):
                    verified_domains.update(str(k) for k, v in val.items() if v)
                elif isinstance(val, (list, tuple, set)):
                    for item in val:
                        if isinstance(item, Mapping):
                            name = item.get("domain") or item.get("workstream") or item.get("name") or item.get("id")
                            if name:
                                verified_domains.add(str(name))
                        elif str(item or "").strip():
                            verified_domains.add(str(item).strip())
            for key in ("verified_ids", "flipped_ids", "ledger_ids", "flipped"):
                val = fold_result.get(key)
                if isinstance(val, (list, tuple)):
                    for item in val:
                        if isinstance(item, Mapping):
                            item = item.get("id")
                        if str(item or "").strip():
                            verified_domains.add(f"__id__:{item}")

    # Explicit ledger flip (idempotent if close_scope_fold already flipped them).
    if project_root:
        entries = _brain_read_ledger(anchored_bd or droot or project_root)
        explicit_ids = sorted(d.split(":", 1)[1] for d in verified_domains if d.startswith("__id__:"))
        domains = {d for d in verified_domains if not d.startswith("__id__:")}
        if not domains and conn is not None and verified:
            with contextlib.suppress(Exception):
                for sid_tree in _brain_scope_descendants(conn, sid):
                    for r in conn.execute(
                        "SELECT work_packet_json FROM steps WHERE scope_id = ? AND status = 'done'",
                        (sid_tree,),
                    ).fetchall():
                        raw_pkt = r["work_packet_json"] if isinstance(r, Mapping) else r[0]
                        pkt = json.loads(raw_pkt or "{}")
                        if isinstance(pkt, Mapping):
                            dom = pkt.get("workstream") or pkt.get("domain")
                            if dom:
                                domains.add(str(dom).strip())
        ids = list(explicit_ids)
        if not ids and entries and verified:
            for e in entries:
                if not isinstance(e, Mapping):
                    continue
                if e.get("passes"):
                    continue
                eid = str(e.get("id") or "").strip()
                if not eid:
                    continue
                dom = str(e.get("domain") or "").strip()
                if not domains or not dom or dom in domains:
                    ids.append(eid)
        if ids:
            _brain_flip_ledger(
                project_root,
                ids,
                verified_by=str(closed_by or ""),
                evidence_ref=str((fold_result or {}).get("handover_path") if isinstance(fold_result, Mapping) else ""),
            )

    # Stewards (including @cartographer) dispatch asynchronously via live_wiring.py when enabled;
    # no duplicate synchronous cartographer invocation here.

    # Garbage-collect the dispensable mission tree (leases + desks).
    mission = _brain_mission_root(sid)
    removed_mission = False
    if mission and os.path.isdir(mission):
        norm = os.path.normcase(os.path.abspath(mission))
        root_norm = os.path.normcase(os.path.abspath(project_root)) if project_root else ""
        brain_norm = (
            os.path.normcase(os.path.abspath(ensure_info.get("project_dir") or ""))
            if ensure_info.get("project_dir")
            else ""
        )
        if (not root_norm or norm != root_norm) and (not brain_norm or norm != brain_norm):
            with contextlib.suppress(Exception):
                shutil.rmtree(mission, ignore_errors=True)
                removed_mission = not os.path.isdir(mission)

    return {
        "ok": True,
        "scope_id": sid,
        "project_root": project_root,
        "fold": fold_result if isinstance(fold_result, Mapping) else {},
        "mission_dir": mission,
        "mission_removed": removed_mission,
    }


def brain_on_scope_open(conn: Any, scope: Any, **_: Any) -> dict[str, Any]:
    """Scope-open hook: create/refresh the Tier-1 project brain for this scope."""
    try:
        if not isinstance(scope, Mapping):
            return {}
        scope_id = str(scope.get("scope_id") or "").strip()
        project_root = _brain_scope_project_root(conn, scope_id, scope)
        return _brain_ensure_project(project_root, conn=conn, scope_id=scope_id, scope=scope)
    except Exception as exc:
        logger.debug("brain_on_scope_open skipped: %s", exc)
        return {}


def brain_on_scope_close(
    conn: Any,
    scope_id: str,
    *,
    result: Any = None,
    detached: bool = False,
    **kwargs: Any,
) -> dict[str, Any]:
    """Scope-close hook: fold every (closed) scope in the tree, flip ledger, GC missions."""
    out: dict[str, Any] = {}
    try:
        sid = str(scope_id or "").strip()
        if not sid:
            return out
        res_d = result if isinstance(result, Mapping) else {}
        verified = bool(res_d.get("verified", kwargs.get("verified", False)))
        closed_by = str(res_d.get("closed_by") or kwargs.get("closed_by") or kwargs.get("closed_by_session") or "")
        summary = str(res_d.get("summary") or kwargs.get("summary") or "")
        cancelled = bool(kwargs.get("cancelled")) or closed_by.strip().lower() == "cancelled"
        if kwargs.get("force") and not verified:
            verified = bool(res_d.get("verified", False))
        targets = _brain_scope_descendants(conn, sid) if conn is not None else [sid]
        if sid not in targets:
            targets.insert(0, sid)
        if detached:
            def _run() -> None:
                try:
                    for target in targets:
                        _brain_close_scope_one(
                            conn,
                            target,
                            verified=verified,
                            summary=summary,
                            closed_by=closed_by,
                            cancelled=cancelled,
                            close_result=result,
                            include_descendants=(target == sid),
                        )
                except Exception as exc:
                    logger.debug("detached brain scope close skipped (%s): %s", sid, exc)

            threading.Thread(target=_run, name=f"brain-close-{sid}"[:48], daemon=True).start()
            return {"ok": True, "scope_id": sid, "detached": True}
        for target in targets:
            try:
                out[target] = _brain_close_scope_one(
                    conn,
                    target,
                    verified=verified,
                    summary=summary,
                    closed_by=closed_by,
                    cancelled=cancelled,
                    close_result=result,
                    include_descendants=(target == sid),
                )
            except Exception as exc:
                logger.debug("brain scope close skipped (%s): %s", target, exc)
        return {"ok": True, "scope_id": sid, "scopes": out}
    except Exception as exc:
        logger.debug("brain_on_scope_close skipped: %s", exc)
        return out


def _brain_fold_member_on_stop(
    conn: Any,
    scope: Any,
    scope_id: str,
    canon_sid: str,
    step: Any,
    role_profile: str,
    cancel_kind: str | None,
    scope_closing_or_closed: bool,
    crashed: bool,
    summary: str,
    child_status: str,
) -> None:
    """Lifecycle stop hook: fold a departing worker/judge lease and close-fold a closed scope."""
    try:
        if not isinstance(step, Mapping) or not step:
            return
        reason = ""
        step_st = str(step.get("status") or "").strip().lower()
        if cancel_kind == "retire":
            reason = "retired"
        elif cancel_kind == "cancel":
            reason = "skipped" if step_st in ("pending", "active", "waiting", "skipped") else "retired"
        elif step_st == "skipped":
            reason = "skipped"
        elif step_st == "done":
            reason = "done"
        elif crashed:
            reason = "failed"
        elif scope_closing_or_closed:
            reason = "skipped" if step_st != "done" else "done"
        if reason:
            _brain_fold_member_lease(
                conn,
                scope_id,
                step,
                role_profile=role_profile,
                reason=reason,
                outcome=str(child_status or reason),
                summary=summary,
            )
        scope_state = str((scope or {}).get("state") or "").strip().lower() if isinstance(scope, Mapping) else ""
        closed_by = str((scope or {}).get("closed_by") or "").strip().lower() if isinstance(scope, Mapping) else ""
        is_cancelled_scope = scope_state == "cancelled" or closed_by in ("user_stop", "cancelled", "cancel", "force_stop")
        if (
            scope_closing_or_closed
            and not is_cancelled_scope
            and (scope_state == "closed" or (isinstance(scope, Mapping) and scope.get("closed_ts")))
        ):
            # EL-03: never default missing `verified` column to True; cancelled scopes never fold verified=True.
            brain_on_scope_close(
                conn,
                scope_id,
                result={"verified": bool((scope or {}).get("verified") is True), "summary": summary} if isinstance(scope, Mapping) else {"verified": False},
                summary=summary,
            )
    except Exception as exc:
        logger.debug("brain stop fold skipped (%s): %s", scope_id, exc)


def _brain_on_subagent_start(conn: Any, scope_id: str, scope: Any, role_profile: str, step: Any) -> None:
    """Start hook: make sure the project brain exists and record the seat in it (no-op safe)."""
    try:
        project_root = _brain_scope_project_root(conn, scope_id, scope)
        if project_root:
            _brain_ensure_project(project_root, conn=conn, scope_id=scope_id, scope=scope)
    except Exception as exc:
        logger.debug("brain on_subagent_start skipped (%s): %s", scope_id, exc)


def _install_brain_scope_lifecycle_hooks() -> bool:
    """Register Brain lifecycle callbacks on the explicit ``bus.register_scope_hook`` registry.

    Idempotent by name and zero ``setattr`` monkey-patching of ``bus.scope_*``.
    """
    try:
        bus_mod = _rs._bus_mod()
    except Exception:
        return False
    reg = getattr(bus_mod, "register_scope_hook", None) if bus_mod is not None else None
    if not callable(reg):
        return False

    def _on_brain_open(conn: Any, *, scope_id: str = "", result: Any = None, kwargs: Any = None, **_: Any) -> None:
        scope_obj = result if isinstance(result, Mapping) else (kwargs if isinstance(kwargs, Mapping) else {})
        if not scope_obj and scope_id:
            scope_obj = {"scope_id": scope_id}
        brain_on_scope_open(conn, scope_obj)

    def _on_brain_close(conn: Any, *, scope_id: str = "", result: Any = None, kwargs: Any = None, **_: Any) -> None:
        sid = str(scope_id or "").strip()
        if sid and not (isinstance(result, Mapping) and result.get("ok") is False):
            kw = dict(kwargs) if isinstance(kwargs, Mapping) else {}
            brain_on_scope_close(conn, sid, result=result, **kw)

    def _on_brain_cancel(conn: Any, *, scope_id: str = "", result: Any = None, kwargs: Any = None, **_: Any) -> None:
        sid = str(scope_id or "").strip()
        if sid:
            kw = dict(kwargs) if isinstance(kwargs, Mapping) else {}
            brain_on_scope_close(conn, sid, result=result, cancelled=True, **kw)

    try:
        reg("post_open", _on_brain_open, name="brain_scope_open")
        reg("post_close", _on_brain_close, name="brain_scope_close")
        reg("post_cancel", _on_brain_cancel, name="brain_scope_cancel")
        return True
    except Exception as exc:
        logger.warning("brain scope hook registration failed: %s", exc)
        return False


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

    def _on_session_delete_wrapped(
        *,
        session_id: str = "",
        conversation_id: str = "",
        deleted_ids: Any = None,
        **kwargs: Any,
    ) -> Any:
        sid = str(session_id or "").strip()
        conv = str(conversation_id or "").strip()
        all_ids: list[str] = [sid] if sid else []
        if isinstance(deleted_ids, (list, tuple, set)):
            for item in deleted_ids:
                item_s = str(item or "").strip()
                if item_s and item_s not in all_ids:
                    all_ids.append(item_s)
        conv_map: dict[str, str] = {}
        with contextlib.suppress(Exception):
            room_fn = getattr(_rs, "_room_key_for_session", None)
            if callable(room_fn):
                for target_sid in all_ids:
                    mapped = str(room_fn(target_sid) or "").strip()
                    if mapped and mapped != target_sid:
                        conv_map[target_sid] = mapped
        if not conv and sid:
            conv = conv_map.get(sid, "")
        try:
            return orig(
                session_id=session_id,
                conversation_id=conversation_id,
                deleted_ids=deleted_ids,
                **kwargs,
            )
        finally:
            if all_ids:
                for target_sid in all_ids:
                    purge_ephemeral_spaces_on_session_delete(
                        session_id=target_sid,
                        conversation_id=conv_map.get(target_sid) or (conv if target_sid == sid else ""),
                    )
            elif conv:
                purge_ephemeral_spaces_on_session_delete(session_id="", conversation_id=conv)

    _on_session_delete_wrapped._spaces_purge_wrapped = True  # type: ignore[attr-defined]
    _on_session_delete_wrapped._spaces_original = orig  # type: ignore[attr-defined]
    _sm._on_session_delete = _on_session_delete_wrapped
    return True


try:
    _install_session_delete_space_purge()
except Exception as exc:  # pragma: no cover - hooks must never fail plugin load
    logger.debug("session-delete space purge install skipped: %s", exc)

try:
    _install_brain_scope_lifecycle_hooks()
except Exception as exc:  # pragma: no cover - hooks must never fail plugin load
    logger.debug("brain scope hook install skipped: %s", exc)


# ── Wave 29.5: live close-time hooks + launch envelope application ────────────
def _live_wiring_module() -> Any:
    """Import ``_hooks.live_wiring`` fail-safe (package / test-kit / flat)."""
    try:
        return _import_plugin_module(__package__, "_hooks.live_wiring")
    except Exception:
        return None


def _install_live_v295_scope_hooks() -> bool:
    """Register Wave 29.5 lifecycle hooks via ``bus.register_scope_hook`` (no monkey-patching).

    * ``post_open``: consume the pending launch envelope (token ceiling -> ``budget_json.limits``);
    * ``post_close`` / ``post_cancel``: run close-time hooks (repo_janitor sweep, ``.swarm/wiki``
      INDEX update, TDD tamper check, SSH devbox report, async post-close @steward dispatch).

    Idempotent by hook name so re-registration replaces callbacks in place without double-firing.
    """
    try:
        bus_mod = _rs._bus_mod()
    except Exception:
        return False
    reg = getattr(bus_mod, "register_scope_hook", None) if bus_mod is not None else None
    if not callable(reg):
        return False

    def _on_post_open_hook(conn: Any, *, scope: Any = None, result: Any = None, **_kw: Any) -> None:
        try:
            lw = _live_wiring_module()
            if lw is not None:
                target_scope = scope if scope is not None else (result[0] if isinstance(result, tuple) and result else result)
                lw.apply_launch_envelope_to_scope(conn, target_scope)
        except Exception as exc:
            logger.warning("live v29.5 post_open hook failed: %s", exc)

    def _on_post_close_hook(conn: Any, *, scope_id: str = "", result: Any = None, **_kw: Any) -> Any:
        try:
            sid = str(scope_id or "").strip()
            if sid and not (isinstance(result, Mapping) and result.get("ok") is False):
                lw = _live_wiring_module()
                if lw is not None:
                    report = lw.run_close_time_hooks(conn, sid, result=result)
                    if isinstance(result, dict):
                        result["live_hooks"] = report
                    return report
        except Exception as exc:
            logger.warning("live v29.5 post_close hook failed (%s): %s", scope_id, exc)
        return None

    def _on_post_cancel_hook(conn: Any, *, scope_id: str = "", result: Any = None, **_kw: Any) -> Any:
        try:
            sid = str(scope_id or "").strip()
            if sid:
                lw = _live_wiring_module()
                if lw is not None:
                    report = lw.run_close_time_hooks(conn, sid, result=result, cancelled=True)
                    if isinstance(result, dict):
                        result["live_hooks"] = report
                    return report
        except Exception as exc:
            logger.warning("live v29.5 post_cancel hook failed (%s): %s", scope_id, exc)
        return None

    try:
        reg("post_open", _on_post_open_hook, name="live_v295_launch_envelope")
        reg("post_close", _on_post_close_hook, name="live_v295_close_hooks")
        reg("post_cancel", _on_post_cancel_hook, name="live_v295_cancel_hooks")
        return True
    except Exception as exc:
        logger.warning("live v29.5 scope hook install failed: %s", exc)
        return False


try:
    _install_live_v295_scope_hooks()
except Exception as exc:  # pragma: no cover - hooks must never fail plugin load
    logger.debug("live v29.5 scope hook install skipped: %s", exc)


def _install_user_stop_clear_hooks() -> bool:
    """Register user-stop fence clearing on explicit ``bus.register_scope_hook`` events."""
    try:
        bus_mod = _rs._bus_mod()
    except Exception:
        return False
    reg = getattr(bus_mod, "register_scope_hook", None) if bus_mod is not None else None
    if not callable(reg):
        return False

    def _on_resume_or_reopen(conn: Any, *, scope_id: str = "", result: Any = None, **_: Any) -> None:
        sid = str(scope_id or "").strip()
        if not sid or (isinstance(result, Mapping) and result.get("ok") is False):
            return
        clear_scope_user_stopped(sid)
        patch_fn = getattr(bus_mod, "scope_patch_loop_spec", None)
        if callable(patch_fn) and conn is not None:
            sc_row = _rs._scope_get(conn, sid)
            if _scope_is_user_stopped_row(sc_row):
                patch_fn(conn, sid, {"user_stopped": False, "suspended": False})

    try:
        reg("post_resume", _on_resume_or_reopen, name="user_stop_clear_resume")
        reg("post_reopen", _on_resume_or_reopen, name="user_stop_clear_reopen")
        return True
    except Exception as exc:
        logger.warning("user-stop clear hook registration failed: %s", exc)
        return False


try:
    _install_user_stop_clear_hooks()
except Exception as exc:  # pragma: no cover - hooks must never fail plugin load
    logger.debug("user-stop clear hook install skipped: %s", exc)


def _schedule_subagent_session_title(
    child_sid: str,
    *,
    role_name: str = "",
    goal: str = "",
    step: Any = None,
) -> None:
    """Best-effort native Hermes title upgrade for a spawned swarm child (EL-08 safe)."""
    if not child_sid:
        return
    try:
        objective = ""
        if isinstance(step, Mapping):
            raw_wp = step.get("work_packet_json") or step.get("work_packet")
            if isinstance(raw_wp, str) and raw_wp.strip():
                with contextlib.suppress(Exception):
                    parsed = json.loads(raw_wp)
                    if isinstance(parsed, Mapping):
                        objective = str(parsed.get("objective") or "").strip()
            elif isinstance(raw_wp, Mapping):
                objective = str(raw_wp.get("objective") or "").strip()
            if not objective:
                objective = str(step.get("name") or "").strip()
        from . import opt_in as _opt_in

        _opt_in._maybe_title_subagent_session(
            child_sid,
            role_name=role_name,
            goal=goal,
            objective=objective,
        )
    except Exception as exc:
        logger.debug("subagent session title scheduling skipped for %s: %s", child_sid, exc)
