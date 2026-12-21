"""Persistent child turn execution, circuit breaker & failure escalation."""

from __future__ import annotations

import contextlib
import contextvars
import importlib
import inspect
import os
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Any

from .state import (
    RUN_TOKEN_CTX,
    _GLOBAL_CONCURRENCY_SEM,
    _LEAF_CONCURRENCY_SEM,
    _PAIR_BOUNCES,
    _PAIR_BOUNCE_HYDRATED_SCOPES,
    _PAIR_BOUNCE_LOCK,
    _QUEUED_WAKES,
    _QUEUED_WAKE_TEXTS,
    _RECENT_WAKE_DISPATCH,
    _RUNNERS_LOCK,
    _SHUTTING_DOWN,
    _WAKE_TOKEN_SEQ,
    _bus,
    _connect_for_scope,
    _db_for_scope_or_conn,
    _db_write,
    _event_hub,
    _json_loads,
    _max_pair_bounces_cap,
    _max_scope_active_workers_cap,
    _max_tree_active_workers_cap,
    _max_wakes_per_member_cap,
    _publish_lifecycle_event,
    _scope_semaphore,
    _policies,
    disallowed_parent_mcp_toolsets,
    get_role_profile,
    is_coordinator_role,
    logger,
    signal_board_event,
)
from .runtime_kv import (
    _aimd_cooldown_remaining_s,
    _effective_leaf_concurrency_cap,
    _kv_conn_id,
    _kv_delete,
    _kv_get,
    _kv_set,
    _persist_pending_wake_payload,
    note_rate_limit_backoff,
    note_request_success,
)
from .stream_callbacks import _attach_child_stream_callbacks, _release_parked_child_ram
from .hermes_bridge import (
    _ActivityIsolatedParentProxy,
    _build_child_kwargs,
    _build_stand_in_parent,
    _is_quota_or_rate_error,
    _is_real_ai_agent,
    _lazy_hermes_attr,
    _load_plugin_submodule,
    _parse_endpoint_tuple,
    _promote_direct_hive_tools,
    _resolve_live_parent_agent,
    _resolve_model_tier_spec,
    _resolve_reasoning_effort,
    _suppress_post_tool_call_hook,
    _with_parent_disabled_toolsets,
    bind_scope_owner,
    classify_provider_outage,
    context_overflow_recovery,
    verify_host_internals,
)
from .work_packet import _clip, _steps_in_scope, compile_work_packet
from . import proc_tree as _proc_tree
from .cancel_steer import (
    _get_executor,
    claim_leaf_sem_release,
    mark_launch_finished,
    mark_launch_started,
    register_active_child,
    register_compact_timer,
    stamp_step_run_generation,
    unregister_active_child,
)

_QUOTA_RETRIED_SEATS: dict[tuple[str, str], float] = {}
_QUOTA_RETRIED_MAX = 512


def _host_extension_module(name: str) -> Any:
    """Resolve ``_host/<name>.py`` in package/test-kit/bare load modes (``None`` if absent)."""
    pkg = str(__package__ or "")
    if pkg.endswith("._runner"):
        pkg = pkg[: -len("._runner")]
    candidates: list[str] = []
    if pkg:
        candidates.append(f"{pkg}._host.{name}")
    candidates.extend((f"_host.{name}", f"packages.plugin._host.{name}"))
    for modname in candidates:
        mod = sys.modules.get(modname)
        if mod is not None:
            return mod
    for modname in candidates:
        try:
            return importlib.import_module(modname)
        except Exception:
            continue
    for modname, mod in list(sys.modules.items()):
        if modname.endswith(f"._host.{name}") or modname == f"_host.{name}":
            return mod
    return None


def _lane_step_row(conn: Any, scope_id: str, canon_sid: str) -> dict[str, Any]:
    """Current step row for a lane (active first), or ``{}`` when unavailable."""
    if conn is None or not scope_id or not canon_sid:
        return {}
    with contextlib.suppress(Exception):
        row = conn.execute(
            "SELECT * FROM steps WHERE scope_id = ? AND child_session = ? "
            "ORDER BY (status = 'active') DESC, step_id DESC LIMIT 1",
            (scope_id, canon_sid),
        ).fetchone()
        if row is not None:
            return dict(row)
    return {}


def _resolve_turn_seat_binding(
    ctx: Any,
    conn: Any,
    scope_id: str,
    canon_sid: str,
    m_now: dict[str, Any] | None,
    sc_now: dict[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Resolve the lane's route/profile_route/driver binding from its packet & project config."""
    step = _lane_step_row(conn, scope_id, canon_sid)
    packet = _json_loads((step or {}).get("work_packet_json"), {}) if step else {}
    if not isinstance(packet, dict):
        packet = {}
    dc = _host_extension_module("delegation_compat")
    if dc is None or not callable(getattr(dc, "resolve_seat_binding", None)):
        return (
            {
                "ok": True,
                "kind": "none",
                "route": "",
                "profile_route": "",
                "driver": str(packet.get("driver") or "").strip().lower(),
            },
            step,
            packet,
        )
    scope_lp = _json_loads((sc_now or {}).get("loop_spec_json"), {})
    if not isinstance(scope_lp, dict):
        scope_lp = {}
    project_root = str(
        scope_lp.get("project_root")
        or scope_lp.get("cwd")
        or packet.get("project_root")
        or packet.get("cwd")
        or (m_now or {}).get("worktree_path")
        or ""
    ).strip()
    role = str((m_now or {}).get("role_profile") or (step or {}).get("role_profile") or "").strip()
    try:
        binding = dc.resolve_seat_binding(
            role_profile=role,
            route=str(packet.get("route") or ""),
            profile_route=str(packet.get("profile_route") or ""),
            driver=str(packet.get("driver") or ""),
            ctx=ctx,
            project_root=project_root,
            packet=packet,
            member=m_now,
            include_secrets=True,
        )
    except Exception as exc:
        logger.debug("seat route binding failed (%s / %s): %s", scope_id, canon_sid, exc)
        binding = {
            "ok": False,
            "kind": "none",
            "route": str(packet.get("route") or ""),
            "profile_route": str(packet.get("profile_route") or ""),
            "driver": str(packet.get("driver") or "").strip().lower(),
            "error": str(exc),
        }
    return binding if isinstance(binding, dict) else {"ok": True, "kind": "none", "driver": ""}, step, packet


def _leaf_push_only_for_turn(conn: Any, scope_id: str, canon_sid: str, sc_now: Any, m_now: Any, profile: Any) -> bool:
    """Wave 29.2: True when this lane is a leaf maker in a structured (push-only) mode."""
    try:
        sch = _load_plugin_submodule("schemas")
        pkt: dict[str, Any] = {}
        if conn is not None and scope_id and canon_sid:
            st = _lane_step_row(conn, scope_id, canon_sid)
            pkt = _json_loads((st or {}).get("work_packet_json"), {}) or {}
        if not pkt and isinstance(m_now, dict):
            pkt = _json_loads(m_now.get("work_packet_json"), {}) or {}
        return bool(
            sch.is_leaf_push_only(
                sc_now,
                pkt if isinstance(pkt, dict) else {},
                getattr(profile, "name", "") or "",
                can_manage=bool(getattr(profile, "can_manage", False)),
                can_judge=bool(getattr(profile, "can_judge", False)),
            )
        )
    except Exception:
        return False


def _reconcile_persistent_resume_route(
    seat_binding: Any,
    m_now: dict[str, Any] | None,
    *,
    is_resume: bool,
) -> dict[str, Any] | None:
    """Wave 29.1: re-resolve an existing seat's route on persistent resume without erroring.

    A warm verifier/teammate resumed after the parent switched routes used to resolve its
    route to an empty provider/different endpoint, failing the worker and spawning a redundant
    ``verify-builder-1`` step. On resume we keep the member's saved provider/model/endpoint
    unless the newly resolved binding is compatible, and a missing route binding degrades to
    the saved route instead of a hard error.
    """
    if not is_resume:
        return None
    b = dict(seat_binding) if isinstance(seat_binding, dict) else {}
    saved_provider = str((m_now or {}).get("provider") or "").strip()
    saved_model = str((m_now or {}).get("model") or "").strip()
    saved_endpoint = _parse_endpoint_tuple((m_now or {}).get("endpoint"))
    kind = str(b.get("kind") or "").strip()
    requested = bool(b.get("route") or b.get("profile_route") or kind in ("route", "profile_route"))
    out: dict[str, Any] = {
        "provider": saved_provider,
        "model": saved_model,
        "endpoint": saved_endpoint,
        "route_re_resolved": False,
        "route_fallback": False,
        "binding": b,
    }
    if b.get("ok") is False and requested and (saved_provider or saved_model):
        out["binding"] = {
            "ok": True,
            "kind": "none",
            "route": "",
            "profile_route": "",
            "driver": str(b.get("driver") or ""),
            "source": "resume_saved_route_fallback",
            "role_profile": str(b.get("role_profile") or ""),
            "resume_fallback_error": str(b.get("error") or "")[:200],
        }
        out["route_fallback"] = True
        out["route_re_resolved"] = True
        return out
    if b.get("ok"):
        b_provider = str(b.get("provider") or "").strip()
        b_model = str(b.get("model") or "").strip()
        b_url = str(b.get("base_url") or "").strip()
        if kind == "route":
            if saved_provider and b_provider and b_provider != saved_provider:
                # Keep saved provider/endpoint so the existing conversation continues on the
                # same backend; the route still supplies request overrides.
                out["provider"] = saved_provider
                out["model"] = saved_model or b_model
                out["endpoint"] = saved_endpoint or ((saved_provider, b_url) if b_url else None)
            elif b_provider or b_model:
                out["provider"] = b_provider or saved_provider
                out["model"] = b_model or saved_model
                if b_url and out["provider"]:
                    out["endpoint"] = (str(out["provider"]), b_url)
                else:
                    out["endpoint"] = saved_endpoint
            else:
                out["provider"] = saved_provider
                out["model"] = saved_model or b_model
                out["endpoint"] = saved_endpoint
            out["route_re_resolved"] = True
        elif kind == "profile_route":
            out["provider"] = b_provider or saved_provider
            out["model"] = b_model or saved_model
            out["endpoint"] = saved_endpoint
            out["route_re_resolved"] = True
        else:
            out["route_re_resolved"] = bool(saved_provider or saved_model)
    ep = out.get("endpoint")
    if ep and out.get("provider") and str(ep[0] or "") and str(ep[0]) != out.get("provider"):
        out["endpoint"] = None
    return out


def _apply_route_child_kwargs(kwargs: dict[str, Any], build_fn: Any, binding: Any) -> dict[str, Any]:
    """Add advanced-delegation route/profile kwargs the host child builder accepts."""
    if not isinstance(binding, dict) or not binding.get("ok"):
        return kwargs
    kind = str(binding.get("kind") or "")
    extra: dict[str, Any] = {}
    if kind == "route":
        if binding.get("base_url"):
            extra["override_base_url"] = str(binding.get("base_url"))
        if binding.get("api_key"):
            extra["override_api_key"] = str(binding.get("api_key"))
        if binding.get("api_mode"):
            extra["override_api_mode"] = str(binding.get("api_mode"))
        if isinstance(binding.get("request_overrides"), dict):
            extra["override_request_overrides"] = dict(binding["request_overrides"])
        if isinstance(binding.get("fallback_providers"), list):
            extra["routing_cfg"] = {"fallback_providers": list(binding["fallback_providers"])}
        if binding.get("reasoning_effort"):
            extra["override_reasoning_effort"] = str(binding.get("reasoning_effort"))
        if binding.get("service_tier"):
            extra["override_service_tier"] = str(binding.get("service_tier"))
    elif kind == "profile_route":
        home = str(binding.get("profile_home") or "").strip()
        if home and Path(home).is_dir():
            extra["profile_home"] = Path(home)
    if not extra:
        return kwargs
    out = dict(kwargs)
    try:
        params = inspect.signature(build_fn).parameters
        accepts_varkw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):
        params = {}
        accepts_varkw = True
    for key, val in extra.items():
        if accepts_varkw or key in params:
            out[key] = val
    return out


def _lane_conversation_id(*objs: Any) -> str:
    """The host's conversation root for this lane turn (``""`` when the host reports none).

    The lease's room identity must survive semantic compaction, which rotates the session id
    inside one conversation. Hosts report it on the agent (``conversation_id``); older hosts and
    headless workers report nothing, and the caller then falls back to the session id.
    """
    for obj in objs:
        if obj is None:
            continue
        if isinstance(obj, dict):
            val = obj.get("conversation_id") or obj.get("conversation")
            if isinstance(val, str) and val.strip():
                return val.strip()
            continue
        for attr in ("conversation_id", "_conversation_id"):
            try:
                val = getattr(obj, attr, "")
            except Exception:
                continue
            if isinstance(val, str) and val.strip():
                return val.strip()
    try:
        return str(os.environ.get("HERMES_CONVERSATION_ID") or "").strip()
    except Exception:
        return ""


def _lane_process_env(member: dict | None, scope: dict | None, extra: dict[str, str] | None = None) -> dict[str, str]:
    """The lane env this turn binds for its session.

    Seeded from the env the child agent itself was launched with (workspace root, leased dev
    ports, scratch dir — ``_runner/spawn.py`` exports them), then the worktree/project root is
    made explicit so a lane's tools never inherit the gateway daemon's directory.
    """
    env: dict[str, str] = {}
    with contextlib.suppress(Exception):
        env.update(_proc_tree.own_process_lane_env())
    for src in (member or {}, scope or {}):
        if not isinstance(src, dict):
            continue
        root = str(src.get("worktree_path") or src.get("project_root") or "").strip()
        if root:
            env.setdefault("SWARM_WORKSPACE_ROOT", root)
            break
    if isinstance(extra, dict):
        for key, val in extra.items():
            text = str(val or "").strip()
            if text:
                env[str(key)] = text
    return env


def _bind_brain_turn_env(
    conn: Any,
    scope_id: str,
    canon_sid: str,
    m_now: dict[str, Any] | None,
    sc_now: dict[str, Any] | None,
    step: Any,
    packet: Any,
    ctx: Any,
    *,
    conversation_id: str = "",
) -> dict[str, str]:
    """Wave 28.4: ensure this Worker/Judge turn has its lease env (``SWARM_LEASE_DIR``) bound.

    Tier-3 leases are created at spawn; a resumed/ACP wake still re-binds the session env through
    ``proc_tree.register_lane_env`` so every tool child receives the right lease dir. Stateless
    Helpers (and coordinators/leads) get no lease and no env. Never raises.
    """
    env: dict[str, str] = {}
    try:
        from . import spawn as _spawn_mod

        prep = getattr(_spawn_mod, "_brain_prepare_launch", None)
        if not callable(prep):
            return env
        step_row = step if isinstance(step, dict) and step else (_lane_step_row(conn, scope_id, canon_sid) or {})
        if not isinstance(step_row, dict):
            step_row = {}
        pkt = packet if isinstance(packet, dict) and packet else _json_loads(step_row.get("work_packet_json"), {})
        if not isinstance(pkt, dict):
            pkt = {}
        role = str((m_now or {}).get("role_profile") or step_row.get("role_profile") or "coder")
        profile = get_role_profile(role)
        scope_loop = _json_loads((sc_now or {}).get("loop_spec_json"), {}) if isinstance(sc_now, dict) else {}
        if not isinstance(scope_loop, dict):
            scope_loop = {}
        project_root = str(
            scope_loop.get("project_root")
            or scope_loop.get("cwd")
            or pkt.get("project_root")
            or pkt.get("cwd")
            or (m_now or {}).get("worktree_path")
            or ""
        ).strip()
        lane_key = str((m_now or {}).get("role_name") or step_row.get("lane_key") or step_row.get("name") or "")
        workstream = str(pkt.get("workstream") or "")
        attempt = max(1, int(step_row.get("attempt") or 1))
        info = prep(
            conn,
            sc_now or {},
            scope_id,
            step_row,
            profile,
            lane_key=lane_key,
            workstream=workstream,
            project_root=project_root,
            attempt=attempt,
            allowed_paths=list(pkt.get("allowed_paths") or []),
            packet=pkt,
            fold_previous=False,
        )
        if isinstance(info, dict):
            raw_env = info.get("env")
            if isinstance(raw_env, dict):
                env.update({str(k): str(v) for k, v in raw_env.items() if str(v or "").strip()})
            if env:
                _proc_tree.register_lane_env(
                    scope_id,
                    canon_sid,
                    env=dict(env),
                    conversation_id=str(conversation_id or ""),
                )
    except Exception as exc:
        logger.debug("brain lease env bind skipped (%s / %s): %s", scope_id, canon_sid, exc)
    return env


def _escalate_runner_failure(
    conn: Any,
    root_swarm_id: str,
    scope_id: str,
    canon_sid: str,
    member: dict | None,
    scope: dict | None,
    exc: Exception | str,
    tb_tail: str = "",
    *,
    ctx: Any = None,
) -> None:
    """Open an escalation and notify coordinator/primary so PersistentRunner failures never sit silent."""
    if conn is None or not scope_id or not canon_sid:
        return
    m = member or _bus.member_row(conn, scope_id, canon_sid) or {}
    sc = scope or _bus.scope_get(conn, scope_id) or {}
    role_prof = str(m.get("role_profile") or "").strip().lower()
    is_coord_or_lead = role_prof in ("coordinator", "lead") or canon_sid == str(sc.get("owner_session") or "")
    esc_aud = "primary" if is_coord_or_lead else "coordinator"
    who = str(m.get("role_name") or canon_sid)
    err_txt = str(exc or "worker failed")
    question = f"Teammate '@{who}' wake/run failed: {_clip(err_txt, 260)}"
    step_row = None
    with contextlib.suppress(Exception):
        step_row = conn.execute(
            "SELECT step_id FROM steps WHERE scope_id = ? AND child_session = ? "
            "ORDER BY (status = 'active') DESC, step_id DESC LIMIT 1",
            (scope_id, canon_sid),
        ).fetchone()
    sid_int = int(step_row["step_id"]) if step_row is not None else 0
    holder = str(sc.get("owner_session") or "")
    msg_id = 0
    esc_fn = getattr(_bus, "escalation_open", None)
    if callable(esc_fn):
        with contextlib.suppress(Exception):
            esc = esc_fn(
                conn,
                scope_id,
                step_id=sid_int,
                asked_by=canon_sid,
                question=question,
                tried=(tb_tail or err_txt)[-500:],
                audience=esc_aud,
            )
            holder = str((esc or {}).get("holder") or holder)
            msg_id = int((esc or {}).get("message_id") or 0)
    if holder and holder not in ("owner", canon_sid):
        with contextlib.suppress(Exception):
            from . import wake_steer as _ws
            _ws.notify_owner_or_wake(
                conn,
                root_swarm_id,
                scope_id,
                holder,
                question,
                ctx=ctx,
                audience=esc_aud,
                ticket=msg_id,
                by_session=canon_sid,
            )


_PROVIDER_PAUSE_KEY = "provider_pause"
_PROVIDER_PAUSE_REALERT_S = 600.0


def provider_pause_state(conn: Any, scope_id: str) -> dict[str, Any]:
    """Return the scope's ``paused_provider`` record, or ``{}`` when the scope is live."""
    if conn is None or not scope_id:
        return {}
    bus_m = _bus
    getter = getattr(bus_m, "scope_watchdog_state_get", None)
    if not callable(getter):
        return {}
    try:
        st = getter(conn, scope_id) or {}
    except Exception:
        return {}
    rec = st.get(_PROVIDER_PAUSE_KEY) if isinstance(st, dict) else None
    return dict(rec) if isinstance(rec, dict) else {}


def _pause_for_provider_outage(
    conn: Any,
    root_swarm_id: str,
    scope_id: str,
    canon_sid: str,
    member: dict | None,
    scope: dict | None,
    outage: dict[str, Any],
    *,
    ctx: Any = None,
) -> bool:
    """Park one lane in ``paused_provider`` and quiet the watchdog. Returns True when applied.

    A provider outage is infrastructure, not task failure: the lane is parked in
    ``waiting`` with ``pending_wake=1`` so a resume is a pure wake, claims are released
    so peers are not blocked by a lane that cannot run, the scope's watchdog is muted
    (no false stall/escalation storm while the provider is down) and the pause is
    recorded once per outage window. ``step.attempt`` is never touched here.
    """
    if conn is None or not scope_id or not canon_sid:
        return False
    kind = str(outage.get("kind") or "provider_outage")
    status = int(outage.get("status") or 0)
    reason = str(outage.get("reason") or kind)[:240]
    now_wall = time.time()
    prev = provider_pause_state(conn, scope_id)
    bus_m = _bus
    fresh = bool(prev) and (now_wall - float(prev.get("ts") or 0.0)) < _PROVIDER_PAUSE_REALERT_S
    # 1. Park the lane without burning an attempt, keeping "wants a wake" intent.
    park_fn = getattr(bus_m, "roster_park", None)
    if callable(park_fn):
        with contextlib.suppress(Exception):
            park_fn(
                conn,
                scope_id,
                canon_sid,
                release_claims=True,
                next_state="waiting",
                summary=f"{kind}: {reason}"[:300],
            )
    with contextlib.suppress(Exception):
        _db_write(
            conn,
            lambda: conn.execute(
                "UPDATE roster SET pending_wake=1, stopped_ts=NULL "
                "WHERE scope_id=? AND child_session=? AND state!='retired'",
                (scope_id, canon_sid),
            ),
        )
    # 2. Record the pause on the scope and silence the watchdog for its duration.
    st_get = getattr(bus_m, "scope_watchdog_state_get", None)
    st_set = getattr(bus_m, "scope_watchdog_state_set", None)
    if callable(st_get) and callable(st_set):
        with contextlib.suppress(Exception):
            st = dict(st_get(conn, scope_id) or {})
            rec = {
                "kind": kind,
                "status": status,
                "reason": reason,
                "ts": now_wall,
                "asked_by": canon_sid,
                "resume": "swarm_resume",
                "lanes": sorted({*(prev.get("lanes") or []), canon_sid}),
            }
            st[_PROVIDER_PAUSE_KEY] = rec
            st_set(conn, scope_id, st)
    mute_fn = getattr(bus_m, "scope_set_watchdog_muted", None)
    if callable(mute_fn):
        with contextlib.suppress(Exception):
            mute_fn(conn, scope_id, True)
    with contextlib.suppress(Exception):
        _publish_lifecycle_event(
            "lifecycle.provider_paused",
            root_swarm_id,
            scope_id,
            canon_sid,
            {"kind": kind, "status": status, "reason": reason[:200]},
        )
    # 3. One human-readable alert per outage window — never a storm of escalations.
    if not fresh:
        sc = scope or (getattr(bus_m, "scope_get", lambda *_: None)(conn, scope_id) or {})
        question = (
            f"Provider outage ({kind}{f' {status}' if status else ''}): parked this lane in "
            "paused_provider and paused the watchdog. No task attempt was burned. "
            "Fix credentials/credits/endpoint, then `/swarm resume` re-wakes the lanes."
        )
        esc_fn = getattr(bus_m, "escalation_open", None)
        if callable(esc_fn):
            with contextlib.suppress(Exception):
                esc_fn(
                    conn,
                    scope_id,
                    step_id=0,
                    asked_by=canon_sid,
                    question=question,
                    tried=reason,
                    audience="primary",
                )
        else:  # pragma: no cover - older bus
            holder = str((sc or {}).get("owner_session") or "")
            if holder:
                with contextlib.suppress(Exception):
                    from . import wake_steer as _ws
                    _ws.notify_owner_or_wake(
                        conn, root_swarm_id, scope_id, holder, question, ctx=ctx, audience="primary"
                    )
    return True


#: Scope watchdog-state slot that explains a lane paused by a context-window overflow (MOD-05).
_CONTEXT_PAUSE_KEY = "context_pause"


def _lane_step_row_for_overflow(conn: Any, scope_id: str, canon_sid: str) -> dict[str, Any]:
    """The lane's current step (active first) so context recovery reshapes the right one."""
    if conn is None or not scope_id or not canon_sid:
        return {}
    with contextlib.suppress(Exception):
        row = conn.execute(
            "SELECT * FROM steps WHERE scope_id = ? AND child_session = ? "
            "ORDER BY (status = 'active') DESC, step_id DESC LIMIT 1",
            (scope_id, canon_sid),
        ).fetchone()
        return dict(row) if row is not None else {}
    return {}


def _pause_for_context_overflow(
    conn: Any,
    root_swarm_id: str,
    scope_id: str,
    canon_sid: str,
    recovery: dict[str, Any],
    *,
    ctx: Any = None,
    member: dict | None = None,
    scope: dict | None = None,
) -> bool:
    """MOD-05: park a lane whose turn overflowed the model window WITHOUT burning ``step.attempt``.

    A ``ContextWindowExceeded`` is a *shape* problem, not a failed attempt: the host compacts the
    transcript (or ``reshape_step_for_failure`` already split the step), and the lane simply
    re-dispatches. Counting it as an attempt would spend the step's retry budget on a turn that
    never failed on its merits and could escalate a perfectly healthy lane.

    Returns True when the recovery was applied (the generic failure path must then not run).
    """
    if conn is None or not scope_id or not canon_sid:
        return False
    action = str((recovery or {}).get("action") or "compact")
    step_row = _lane_step_row_for_overflow(conn, scope_id, canon_sid)
    step_id = int(step_row.get("step_id") or 0)
    attempt = max(1, int(step_row.get("attempt") or 1))
    # 1. Park as waiting + wants-a-wake and release claims so peers are not blocked by a lane
    #    that is waiting on compaction. Nothing here touches steps.attempt.
    park_fn = getattr(_bus, "roster_park", None)
    if callable(park_fn):
        with contextlib.suppress(Exception):
            park_fn(
                conn,
                scope_id,
                canon_sid,
                release_claims=True,
                next_state="waiting",
                summary=f"context_window_exceeded on attempt {attempt}: {action}"[:300],
            )
    with contextlib.suppress(Exception):
        _db_write(
            conn,
            lambda: conn.execute(
                "UPDATE roster SET pending_wake=1, stopped_ts=NULL "
                "WHERE scope_id=? AND child_session=? AND state!='retired'",
                (scope_id, canon_sid),
            ),
        )
    # 2. Record the recovery on the scope so the Board and the watchdog can explain the pause.
    st_get = getattr(_bus, "scope_watchdog_state_get", None)
    st_set = getattr(_bus, "scope_watchdog_state_set", None)
    if callable(st_get) and callable(st_set):
        with contextlib.suppress(Exception):
            st = dict(st_get(conn, scope_id) or {})
            children = [
                int(c.get("step_id") or 0)
                for c in ((recovery or {}).get("reshape") or {}).get("children") or []
                if isinstance(c, dict) and int(c.get("step_id") or 0) > 0
            ]
            st[_CONTEXT_PAUSE_KEY] = {
                "action": action,
                "step_id": step_id,
                "attempt": attempt,
                "children": children,
                "payload_chars": int((recovery or {}).get("payload_chars") or 0),
                "lane": canon_sid,
                "ts": time.time(),
                "resume": "auto_compact",
            }
            st_set(conn, scope_id, st)
    with contextlib.suppress(Exception):
        _publish_lifecycle_event(
            "lifecycle.context_overflow",
            root_swarm_id,
            scope_id,
            canon_sid,
            {"action": action, "step_id": step_id, "attempt": attempt, "burns_attempt": False},
        )
    # 3. Re-dispatch. A reshape handed the work to new child steps, so the coordinator owns the
    #    next move; a compaction is this lane's own turn, re-woken once the worker has unwound
    #    (never from inside the failing turn: that would re-enter the same runner).
    if action != "reshape":
        _schedule_context_compact_rewake(root_swarm_id, scope_id, canon_sid, ctx=ctx, step_id=step_id)
    return True


def _schedule_context_compact_rewake(
    root_swarm_id: str,
    scope_id: str,
    canon_sid: str,
    *,
    ctx: Any = None,
    step_id: int = 0,
    delay_s: float = 2.5,
) -> None:
    """Re-wake a compacted lane after its worker has fully unwound (MOD-05 auto re-dispatch)."""

    def _fire() -> None:
        if _SHUTTING_DOWN:
            return
        with contextlib.suppress(Exception):
            from . import wake_steer as _ws

            _ws.wake_teammate(
                root_swarm_id,
                scope_id,
                canon_sid,
                "Context window exceeded on the previous turn (step #%d). The host compacts the "
                "transcript, so continue from where you stopped; do not resend the same oversized "
                "payload, and split the work via hive_task if it overflows again." % int(step_id or 0),
                ctx=ctx,
                conn=None,
                by_session="system",
                reason="context_compact",
                step_id=int(step_id or 0),
                bypass_breaker=True,
            )

    with contextlib.suppress(Exception):
        timer = threading.Timer(max(0.5, float(delay_s or 2.5)), _fire)
        timer.daemon = True
        register_compact_timer(scope_id, canon_sid, timer)
        timer.start()


def resume_after_provider_outage(
    conn: Any,
    root_swarm_id: str,
    scope_id: str,
    *,
    ctx: Any = None,
    wake: bool = True,
) -> dict[str, Any]:
    """Clear a ``paused_provider`` pause: unmute the watchdog and re-wake parked lanes.

    This is the ``/swarm resume`` half of the outage contract. It is idempotent: on a
    scope with no pause it reports ``{"ok": True, "resumed": False}`` and changes
    nothing.
    """
    rec = provider_pause_state(conn, scope_id)
    if not rec:
        return {"ok": True, "resumed": False, "reason": "no provider pause"}
    bus_m = _bus
    st_get = getattr(bus_m, "scope_watchdog_state_get", None)
    st_set = getattr(bus_m, "scope_watchdog_state_set", None)
    if callable(st_get) and callable(st_set):
        with contextlib.suppress(Exception):
            st = dict(st_get(conn, scope_id) or {})
            st.pop(_PROVIDER_PAUSE_KEY, None)
            st_set(conn, scope_id, st)
    mute_fn = getattr(bus_m, "scope_set_watchdog_muted", None)
    if callable(mute_fn):
        with contextlib.suppress(Exception):
            mute_fn(conn, scope_id, False)
    lanes = [str(s) for s in (rec.get("lanes") or []) if str(s).strip()]
    woken: list[str] = []
    if wake and lanes:
        from . import wake_steer as _ws
        for lane in lanes:
            with contextlib.suppress(Exception):
                res = _ws.wake_teammate(
                    root_swarm_id,
                    scope_id,
                    lane,
                    "The provider is back; resume your task from where you stopped.",
                    ctx=ctx,
                    conn=conn,
                    by_session="system",
                    reason="provider_resume",
                    bypass_breaker=True,
                )
                if isinstance(res, dict) and res.get("ok", True):
                    woken.append(lane)
    with contextlib.suppress(Exception):
        _publish_lifecycle_event(
            "lifecycle.provider_resumed",
            root_swarm_id,
            scope_id,
            "",
            {"woken": woken, "kind": str(rec.get("kind") or "")},
        )
    return {"ok": True, "resumed": True, "kind": str(rec.get("kind") or ""), "woken": woken}


def host_drift_blocks_persistent(
    build_fn: Any,
    open_pers: Any,
    prof_scope: Any,
    conv_req_cls: Any,
) -> dict[str, Any] | None:
    """Return the host canary report when a *drifted* host hook explains a missing builder.

    The persistent runner is only usable when all four private entry points resolve. When
    one is missing, the question is *why*: a host release that renamed it is a compatibility
    drift (degrade to public subagent delegation and keep the lane alive), while a missing
    builder on an intact host is a plain runtime fault. This distinguishes the two so the
    wake is parked as ``waiting`` with a drift note instead of being marked ``error``.
    """
    ready = (
        callable(build_fn)
        and callable(open_pers)
        and callable(prof_scope)
        and conv_req_cls is not None
    )
    if ready:
        return None
    report = verify_host_internals()
    return report if report.get("missing") else None


def _scope_progress_fingerprint(conn: Any, scope_id: str) -> tuple[int, int, str] | None:
    """Return lightweight (max_artifact_id, done_steps, latest_git_sha) progress signature."""
    if conn is None or not scope_id:
        return None
    try:
        max_art = int(
            conn.execute("SELECT COALESCE(MAX(id), 0) FROM artifacts WHERE scope_id = ?", (scope_id,)).fetchone()[0] or 0
        )
        done_steps = int(
            conn.execute(
                "SELECT COUNT(*) FROM steps WHERE scope_id = ? AND status = 'done'", (scope_id,)
            ).fetchone()[0]
            or 0
        )
        sha_row = conn.execute(
            "SELECT git_tree_sha FROM artifacts WHERE scope_id = ? AND trim(COALESCE(git_tree_sha, '')) != '' "
            "ORDER BY id DESC LIMIT 1",
            (scope_id,),
        ).fetchone()
        latest_sha = str(sha_row["git_tree_sha"] or "") if sha_row is not None else ""
        return (max_art, done_steps, latest_sha)
    except Exception:
        return None


def _record_and_check_breaker(
    scope_id: str,
    by_session: str,
    target_session: str,
    member: dict,
    scope: dict,
    *,
    bypass_breaker: bool = False,
    count_bounce: bool = True,
    conn: Any = None,
    ctx: Any = None,
) -> tuple[bool, str]:
    """Return (allowed, reason) with configurable caps (0=unlimited) and progress-aware loop breaker."""
    def _pair_kv_id(s1: str, s2: str) -> str:
        a, b = sorted((str(s1 or ""), str(s2 or "")))
        return f"{a}|{b}"

    def _persist_scope_pair_bounces(c_kv: Any, sc_kv: str) -> None:
        if c_kv is None or not sc_kv:
            return
        now_m_l = time.monotonic()
        now_w_l = time.time()
        out_map: dict[str, Any] = {}
        with _PAIR_BOUNCE_LOCK:
            for (k_sc, k_pair), rec in _PAIR_BOUNCES.items():
                if k_sc != sc_kv:
                    continue
                ts_list = [float(t) for t in (rec.get("timestamps") or []) if (now_m_l - float(t)) <= 1800.0]
                if len(ts_list) >= 2:
                    members_p = sorted(k_pair)
                    if len(members_p) == 1:
                        members_p = [members_p[0], members_p[0]]
                    if len(members_p) == 2:
                        wall_ts = [now_w_l - max(0.0, now_m_l - t) for t in ts_list]
                        out_map[f"{members_p[0]}|{members_p[1]}"] = {
                            "wall_timestamps": wall_ts,
                            "count": len(wall_ts),
                            "progress": rec.get("progress"),
                        }
        if out_map:
            _kv_set(c_kv, sc_kv, "pair_bounces", out_map)
        else:
            _kv_delete(c_kv, sc_kv, "pair_bounces")

    def _hydrate_scope_pair_bounces(c_kv: Any, sc_kv: str) -> None:
        if c_kv is None or not sc_kv:
            return
        hk = (_kv_conn_id(c_kv), sc_kv)
        with _PAIR_BOUNCE_LOCK:
            if hk in _PAIR_BOUNCE_HYDRATED_SCOPES:
                return
            _PAIR_BOUNCE_HYDRATED_SCOPES.add(hk)
        saved = _kv_get(c_kv, sc_kv, "pair_bounces")
        if not isinstance(saved, dict):
            return
        now_m_l = time.monotonic()
        now_w_l = time.time()
        with _PAIR_BOUNCE_LOCK:
            for p_str, rec in saved.items():
                if not isinstance(rec, dict) or "|" not in str(p_str):
                    continue
                p_a, p_b = str(p_str).split("|", 1)
                pk = (sc_kv, frozenset({p_a, p_b}))
                if pk in _PAIR_BOUNCES:
                    continue
                w_list = [float(wt) for wt in (rec.get("wall_timestamps") or []) if (now_w_l - float(wt)) <= 1800.0]
                if not w_list:
                    continue
                m_list = [now_m_l - max(0.0, now_w_l - wt) for wt in w_list]
                raw_prog = rec.get("progress")
                norm_prog = tuple(raw_prog) if isinstance(raw_prog, list) else raw_prog
                _PAIR_BOUNCES[pk] = {
                    "timestamps": m_list,
                    "count": len(m_list),
                    "last_ts": max(m_list),
                    "progress": norm_prog,
                }

    if bypass_breaker:
        if by_session and target_session:
            removed_any = False
            with _PAIR_BOUNCE_LOCK:
                removed_any = _PAIR_BOUNCES.pop((scope_id, frozenset({by_session, target_session})), None) is not None
            if removed_any and conn is not None:
                _persist_scope_pair_bounces(conn, scope_id)
        return True, ""
    wake_count = int(member.get("wake_count") or 0)
    wake_cap = _max_wakes_per_member_cap(ctx)
    if wake_cap > 0 and wake_count >= wake_cap:
        return (
            False,
            f"wake cap reached ({wake_count}/{wake_cap}); Primary can raise/clear via "
            f"hive_scope(action='set_limits', scope_id='{scope_id}', max_wakes_per_member=0)",
        )
    owner = str(scope.get("owner_session") or "")
    by_session = str(by_session or "").strip() or "system"
    # LOOP-02: Only explicit bypass_breaker=True erases prior pair bounces. Primary/owner/UI bypass
    # the pair-bounce check directly, while empty->"system"/"coordinator"/"lead" remain guarded
    # against wake replay storms.
    if by_session in (owner, "primary", "owner", "ui"):
        return True, ""
    pair_cap = _max_pair_bounces_cap(ctx)
    if pair_cap == 0:
        return True, ""
    pair_key = (scope_id, frozenset({by_session, target_session}))
    if conn is not None:
        _hydrate_scope_pair_bounces(conn, scope_id)
    now = time.monotonic()
    progress_fp = _scope_progress_fingerprint(conn, scope_id)
    window_s = 1800.0
    need_persist = False
    tripped_msg = ""
    with _PAIR_BOUNCE_LOCK:
        st = _PAIR_BOUNCES.get(pair_key)
        prev_count = len(st.get("timestamps") or []) if st is not None else 0
        timestamps = [
            float(t) for t in (st.get("timestamps") or []) if (now - float(t)) <= window_s
        ] if st is not None else []
        prev_fp = st.get("progress") if st is not None else None
        if progress_fp is not None and prev_fp is not None and progress_fp != prev_fp:
            timestamps = []
            if prev_count >= 2:
                need_persist = True
        if not count_bounce:
            if len(timestamps) > pair_cap:
                return (
                    False,
                    f"peer ping-pong breaker tripped ({len(timestamps)}/{pair_cap} bounces); "
                    f"set max_pair_bounces=0 via hive_scope(action='config', op='set', key='max_pair_bounces', value=0) to disable",
                )
            return True, ""
        timestamps.append(now)
        _PAIR_BOUNCES[pair_key] = {
            "timestamps": timestamps,
            "count": len(timestamps),
            "last_ts": now,
            "progress": progress_fp if progress_fp is not None else prev_fp,
        }
        if len(timestamps) >= 2:
            need_persist = True
        if len(timestamps) > pair_cap:
            tripped_msg = (
                f"peer ping-pong breaker tripped ({len(timestamps)}/{pair_cap} bounces); "
                f"set max_pair_bounces=0 via hive_scope(action='config', op='set', key='max_pair_bounces', value=0) to disable"
            )
    if need_persist and conn is not None:
        _persist_scope_pair_bounces(conn, scope_id)
    if tripped_msg:
        return False, tripped_msg
    return True, ""


def bind_seat_child_session(
    conn: Any,
    scope_id: str,
    canon_sid: str,
    child_session: str,
    *,
    root_swarm_id: str = "",
    role_profile: str = "",
    subagent_id: str = "",
) -> dict[str, Any]:
    """Bind the host's live child session id to its roster row and the in-RAM scope maps.

    A persistent seat rebuilt by the host (cold relaunch / compaction) can receive a session id
    that differs from the roster's canonical ``child_session`` (or from a ``spawning:`` launch
    placeholder). Without this binding the seat's ``hive_*`` calls resolve no scope and report
    ``no_scope``. Promotes a placeholder when applicable, otherwise records the live id as the
    row's tip and aliases it back to the canonical id in RAM.
    """
    cs = str(child_session or "").strip()
    canon = str(canon_sid or "").strip()
    sc = str(scope_id or "").strip()
    if not (cs and sc):
        return {"ok": False, "error": "scope_id and child_session are required"}
    canon_eff = canon or cs
    row: dict[str, Any] | None = None
    try:
        is_placeholder = bool(canon_eff.startswith(("spawning:", "pending-")) or not canon)
        if is_placeholder:
            bind_fn = getattr(_bus, "roster_bind_session", None)
            if callable(bind_fn):
                row = bind_fn(
                    conn, sc, cs,
                    placeholder_session=canon_eff,
                    subagent_id=subagent_id,
                    role_profile=role_profile,
                )
            if row is not None:
                canon_eff = str(row.get("child_session") or cs)
        else:
            if cs != canon_eff:
                tip_fn = getattr(_bus, "roster_update_tip", None)
                if callable(tip_fn):
                    try:
                        tip_fn(conn, canon_eff, cs, bump_compaction=False)
                    except Exception:
                        pass
            # Re-activate a parked/spawning row so resolution sees the live seat.
            write_fn = getattr(_bus, "roster_bind_session", None)
            if callable(write_fn):
                row = write_fn(conn, sc, cs, placeholder_session="", subagent_id=subagent_id, role_profile=role_profile)
            if row is None:
                row = getattr(_bus, "member_row", lambda *a, **k: None)(conn, sc, canon_eff)
            if row is not None:
                canon_eff = str(row.get("child_session") or canon_eff)
    except Exception as exc:
        logger.debug("seat child-session bind failed (%s / %s -> %s): %s", sc, canon, cs, exc)
    try:
        rs = _load_plugin_submodule("runtime_state")
        bind_ram = getattr(rs, "_bind_session_to_scope", None) if rs is not None else None
        if callable(bind_ram):
            bind_ram(
                cs,
                root_swarm_id,
                sc,
                canonical=(canon_eff if canon_eff and canon_eff != cs else ""),
                role_profile=role_profile,
            )
            if canon_eff and canon_eff != cs:
                bind_ram(canon_eff, root_swarm_id, sc, role_profile=role_profile)
    except Exception as exc:
        logger.debug("seat RAM scope bind failed (%s / %s): %s", sc, cs, exc)
    return {"ok": row is not None, "child_session": cs, "canonical": canon_eff, "member": row}


def _submit_persistent_child_turn(
    *,
    root_swarm_id: str,
    scope_id: str,
    canon_sid: str,
    subagent_id: str,
    wakeup_text: str,
    child: Any = None,
    parent_agent: Any = None,
    allow_stand_in: bool = True,
    ctx: Any = None,
    db_path: str = "",
    root_owner_session: str = "",
) -> dict[str, Any]:
    """Dispatch initial or resumed child execution onto _PLUGIN_EXECUTOR."""
    executor = _get_executor(ctx)
    if executor is None:
        return {"ok": False, "error": "swarm runtime is shutting down"}
    worker_db = str(
        db_path
        or _db_for_scope_or_conn(scope_id=scope_id, root_swarm_id=root_swarm_id, session_id=canon_sid)
    )
    wake_token = next(_WAKE_TOKEN_SEQ)
    key = (str(scope_id), str(canon_sid))
    with _RUNNERS_LOCK:
        _QUEUED_WAKES[key] = wake_token
        _QUEUED_WAKE_TEXTS.pop(key, None)

    child_box: list[Any] = [child]
    child = None

    def _run_worker() -> None:
        sem_scope = _scope_semaphore(scope_id)
        stand_in_parent = None
        stand_in_store = None
        active_child = child_box[0]
        child_box[0] = None
        run_token = wake_token
        global_acq = False
        leaf_acq = False
        scope_acq = False
        lifecycle_started = False
        run_context_token: Any = None
        m_now: dict[str, Any] | None = None
        sc_now: dict[str, Any] | None = None
        worker_conn: Any = None
        worker_close = False
        effective_wake_text = wakeup_text
        lane_lease = ""
        run_subagent_id = str(subagent_id or "")
        seat_session_for_resume = str(canon_sid or "")
        seat_role_for_resume = ""
        try:
            if _SHUTTING_DOWN:
                with _RUNNERS_LOCK:
                    if _QUEUED_WAKES.get(key) == wake_token:
                        _QUEUED_WAKES.pop(key, None)
                    _QUEUED_WAKE_TEXTS.pop(key, None)
                rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                if callable(rollback_fn):
                    sc_conn = None
                    sc_close = False
                    try:
                        sc_conn, sc_close = _connect_for_scope(worker_db)
                        rollback_fn(sc_conn, scope_id, canon_sid, next_state="waiting", summary="runtime shutting down")
                    except Exception as exc:
                        logger.debug("roster_rollback_wake failed on pre-sem shutdown (%s): %s", canon_sid, exc)
                    finally:
                        if sc_close and sc_conn is not None:
                            with contextlib.suppress(Exception):
                                sc_conn.close()
                return

            worker_conn, worker_close = _connect_for_scope(worker_db)
            conn = worker_conn
            sc_now = _bus.scope_get(conn, scope_id)
            m_now = _bus.member_row(conn, scope_id, canon_sid)
            is_coord_worker = is_coordinator_role(str((m_now or {}).get("role_profile") or ""))
            is_unblocker = False
            if not is_coord_worker:
                with contextlib.suppress(Exception):
                    st_chk = conn.execute(
                        "SELECT work_packet_json, escalation_json FROM steps "
                        "WHERE scope_id = ? AND child_session = ? ORDER BY (status = 'active') DESC, step_id DESC LIMIT 1",
                        (scope_id, canon_sid),
                    ).fetchone()
                    if st_chk is not None:
                        st_pkt = _json_loads(st_chk["work_packet_json"], {})
                        st_esc = _json_loads(st_chk["escalation_json"], {})
                        if (
                            st_pkt.get("unblocker")
                            or str(st_pkt.get("priority") or "").strip().lower() in ("unblocker", "critical", "urgent")
                            or (isinstance(st_esc, dict) and st_esc.get("state") == "open")
                        ):
                            is_unblocker = True
            if not (is_coord_worker or is_unblocker):
                # Never hold an open SQLite connection across blocking semaphore waits (100-worker scaling).
                if worker_close and worker_conn is not None:
                    with contextlib.suppress(Exception):
                        worker_conn.close()
                worker_conn = None
                conn = None
                cd_rem = _aimd_cooldown_remaining_s()
                if cd_rem > 0.0:
                    time.sleep(min(cd_rem, 5.0))
                _GLOBAL_CONCURRENCY_SEM.acquire(_max_tree_active_workers_cap(ctx))
                global_acq = True
                _LEAF_CONCURRENCY_SEM.acquire(_effective_leaf_concurrency_cap(ctx))
                leaf_acq = True
            # Honor 0 = unlimited on scope concurrency cap for unblocker lanes too.
            _scope_cap = _max_scope_active_workers_cap(ctx)
            _eff_scope_cap = 0 if (is_coord_worker or _scope_cap == 0) else (max(4, _scope_cap) if is_unblocker else _scope_cap)
            sem_scope.acquire(_eff_scope_cap)
            scope_acq = True
            if worker_conn is None:
                worker_conn, worker_close = _connect_for_scope(worker_db)
                conn = worker_conn

            extra_queued_texts: list[str] = []
            with _RUNNERS_LOCK:
                if _SHUTTING_DOWN or _QUEUED_WAKES.get(key) != wake_token:
                    should_rollback = _SHUTTING_DOWN or (key not in _QUEUED_WAKES)
                    if _SHUTTING_DOWN and _QUEUED_WAKES.get(key) == wake_token:
                        _QUEUED_WAKES.pop(key, None)
                    if should_rollback:
                        _QUEUED_WAKE_TEXTS.pop(key, None)
                        rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                        if callable(rollback_fn):
                            sc_conn = None
                            sc_close = False
                            try:
                                sc_conn, sc_close = _connect_for_scope(worker_db)
                                rollback_fn(
                                    sc_conn,
                                    scope_id,
                                    canon_sid,
                                    next_state="waiting",
                                    summary="runtime shutting down" if _SHUTTING_DOWN else "queued wake cancelled",
                                )
                            except Exception as exc:
                                logger.debug("roster_rollback_wake failed (%s): %s", canon_sid, exc)
                            finally:
                                if sc_close and sc_conn is not None:
                                    with contextlib.suppress(Exception):
                                        sc_conn.close()
                    return
                _QUEUED_WAKES.pop(key, None)
                extra_queued_texts = _QUEUED_WAKE_TEXTS.pop(key, [])
            # R-04: the child build + persisted history load below can take tens of seconds
            # with no runner registered; mark the launch window so a sweep cannot reclaim
            # (and release the claims of) a member that is actively starting.
            mark_launch_started(scope_id, canon_sid)

            if extra_queued_texts:
                parts = [effective_wake_text] if effective_wake_text else []
                parts.extend(t for t in extra_queued_texts if t and t != effective_wake_text)
                effective_wake_text = "\n\n".join(parts)

            worker_conn = worker_conn if worker_conn is not None else _connect_for_scope(worker_db)[0]
            if conn is None:
                conn = worker_conn
            sc_now = sc_now or _bus.scope_get(conn, scope_id)
            m_now = m_now or _bus.member_row(conn, scope_id, canon_sid)
            if not sc_now or sc_now.get("state") != "open" or sc_now.get("closed_ts"):
                sc_state_low = str((sc_now or {}).get("state") or "").strip().lower()
                rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                if callable(rollback_fn) and m_now and m_now.get("state") == "active":
                    next_st = "cancelled" if sc_state_low in ("cancelled", "canceled", "retired") else "waiting"
                    with contextlib.suppress(Exception):
                        rollback_fn(conn, scope_id, canon_sid, next_state=next_st, summary="scope closed/cancelled before start")
                return
            if not m_now or m_now.get("state") != "active":
                return

            # Wave 28.2B: advanced-delegation route/profile binding and optional ACP seat driver.
            seat_binding, seat_step, seat_packet = _resolve_turn_seat_binding(
                ctx, conn, scope_id, canon_sid, m_now, sc_now
            )
            resume_route_plan = _reconcile_persistent_resume_route(
                seat_binding,
                m_now,
                is_resume=bool(
                    m_now.get("subagent_id")
                    or m_now.get("tip_session_id")
                    or m_now.get("endpoint")
                    or int(m_now.get("wake_count") or 0) > 1
                ),
            )
            if isinstance(resume_route_plan, dict) and isinstance(resume_route_plan.get("binding"), dict):
                seat_binding = resume_route_plan["binding"]
            seat_driver = str(seat_binding.get("driver") or "").strip().lower()
            requested_binding = bool(seat_binding.get("route") or seat_binding.get("profile_route"))
            brain_turn_env = _bind_brain_turn_env(
                conn, scope_id, canon_sid, m_now, sc_now, seat_step, seat_packet, ctx
            )
            if requested_binding and not seat_binding.get("ok"):
                err_msg = str(seat_binding.get("error") or "invalid route/profile binding")
                rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                if callable(rollback_fn):
                    with contextlib.suppress(Exception):
                        rollback_fn(conn, scope_id, canon_sid, next_state="error", summary=err_msg[:300])
                else:
                    with contextlib.suppress(Exception):
                        _bus.roster_park(conn, scope_id, canon_sid, release_claims=True, next_state="error", summary=err_msg[:300])
                _escalate_runner_failure(conn, root_swarm_id, scope_id, canon_sid, m_now, sc_now, err_msg, ctx=ctx)
                return

            if seat_driver == "acp":
                acp_mod = _host_extension_module("acp_worker")
                run_token = register_active_child(
                    scope_id, canon_sid, None, subagent_id=subagent_id, run_token=wake_token, leaf_sem_held=leaf_acq
                )
                run_context_token = RUN_TOKEN_CTX.set(int(run_token or 0))
                with contextlib.suppress(Exception):
                    lane_lease = _proc_tree.begin_lane_run(
                        scope_id,
                        canon_sid,
                        run_token=int(run_token or 0),
                        label="acp-lane",
                        env=_lane_process_env(m_now, sc_now, brain_turn_env),
                        conversation_id=_lane_conversation_id(None, m_now, ctx),
                    )
                with contextlib.suppress(Exception):
                    stamp_step_run_generation(conn, scope_id, canon_sid, run_token)
                seat_cwd = str(
                    (m_now or {}).get("worktree_path")
                    or (seat_packet or {}).get("worktree_path")
                    or (seat_step or {}).get("worktree_path")
                    or ""
                ).strip()
                if acp_mod is None or not callable(getattr(acp_mod, "run_acp_seat", None)):
                    acp_res = {
                        "ok": False,
                        "driver": "acp",
                        "error": "acp worker module unavailable",
                        "error_code": "acp_unavailable",
                    }
                else:
                    acp_res = acp_mod.run_acp_seat(
                        ctx,
                        scope_id=scope_id,
                        child_session=canon_sid,
                        member=m_now,
                        scope=sc_now,
                        step=seat_step or {},
                        packet=seat_packet or {},
                        prompt=effective_wake_text,
                        context=str((m_now or {}).get("context") or ""),
                        cwd=seat_cwd,
                        depth=1,
                        conn=conn,
                    )
                if isinstance(acp_res, dict) and acp_res.get("ok"):
                    verification = acp_res.get("verification") if isinstance(acp_res.get("verification"), dict) else {}
                    with contextlib.suppress(Exception):
                        _publish_lifecycle_event(
                            "lifecycle.acp_turn",
                            root_swarm_id,
                            scope_id,
                            canon_sid,
                            {
                                "driver": "acp",
                                "cwd": str(acp_res.get("cwd") or ""),
                                "verified": bool(verification.get("ok")),
                                "verification_kind": str(verification.get("kind") or ""),
                                "depth": int(acp_res.get("depth") or 1),
                            },
                            root_owner_session=root_owner_session,
                        )
                    with contextlib.suppress(Exception):
                        note_request_success(ctx, conn=conn)
                    park_fn = getattr(_bus, "roster_park", None)
                    if callable(park_fn):
                        with contextlib.suppress(Exception):
                            park_fn(
                                conn,
                                scope_id,
                                canon_sid,
                                release_claims=True,
                                next_state="waiting",
                                summary="acp turn complete and verified",
                            )
                else:
                    acp_dict = acp_res if isinstance(acp_res, dict) else {}
                    err_msg = str(acp_dict.get("error") or "acp seat turn failed")
                    with contextlib.suppress(Exception):
                        _publish_lifecycle_event(
                            "lifecycle.error",
                            root_swarm_id,
                            scope_id,
                            canon_sid,
                            {"error": err_msg[:300], "driver": "acp"},
                            root_owner_session=root_owner_session,
                        )
                    rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                    if callable(rollback_fn):
                        with contextlib.suppress(Exception):
                            rollback_fn(conn, scope_id, canon_sid, next_state="error", summary=err_msg[:300])
                    else:
                        with contextlib.suppress(Exception):
                            _bus.roster_park(conn, scope_id, canon_sid, release_claims=True, next_state="error", summary=err_msg[:300])
                    _escalate_runner_failure(conn, root_swarm_id, scope_id, canon_sid, m_now, sc_now, err_msg, ctx=ctx)
                return

            p_agent = parent_agent if _is_real_ai_agent(parent_agent) else _resolve_live_parent_agent(None, root_swarm_id)
            if p_agent is None and allow_stand_in:
                stand_in_parent, stand_in_store = _build_stand_in_parent(m_now, sc_now)
                p_agent = stand_in_parent
            if p_agent is None:
                rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                if callable(rollback_fn):
                    with contextlib.suppress(Exception):
                        rollback_fn(conn, scope_id, canon_sid, next_state="waiting", summary="no live parent on wake")
                _db_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE roster SET state='waiting', pending_wake=1 WHERE scope_id=? AND child_session=? AND state IN ('active', 'waiting')",
                        (scope_id, canon_sid),
                    ),
                )
                _persist_pending_wake_payload(
                    conn,
                    scope_id,
                    canon_sid,
                    wakeup_text=effective_wake_text,
                    kind="no_live_parent",
                    reason="no_live_parent",
                )
                return

            if active_child is None:
                open_pers = _lazy_hermes_attr("persistence_assembly", "open_persistence")
                prof_scope = _lazy_hermes_attr("persistence_assembly", "profile_scope")
                conv_req_cls = _lazy_hermes_attr("persistence.conversation.messages", "ConversationRequest")
                stored_fn = _lazy_hermes_attr("agent.subagents.sessions", "stored_child_session")
                build_fn = _lazy_hermes_attr("agent.subagents.results", "_build_child_preserving_parent_tools")
                drift = host_drift_blocks_persistent(build_fn, open_pers, prof_scope, conv_req_cls)
                if drift is not None:
                    # Wave 2.3 host canary: a host release that renamed a private hook must
                    # degrade to public subagent delegation, never crash this wake. Park the
                    # lane as waiting-with-pending-wake so the next turn can retry via the
                    # delegation path, and record why (non-fatal compat flag).
                    rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                    if callable(rollback_fn):
                        rollback_fn(conn, scope_id, canon_sid, next_state="waiting", summary="host internals drift")
                    _persist_pending_wake_payload(
                        conn,
                        scope_id,
                        canon_sid,
                        wakeup_text=effective_wake_text,
                        kind="host_internals_drift",
                        reason=str((drift.get("missing") or ["unknown"])[0])[:200],
                    )
                    _escalate_runner_failure(
                        conn,
                        root_swarm_id,
                        scope_id,
                        canon_sid,
                        m_now,
                        sc_now,
                        "host internals drifted (persistent runner disabled; falling back to subagent delegation)",
                        ctx=ctx,
                    )
                    return
                if not (callable(open_pers) and callable(prof_scope) and conv_req_cls is not None and callable(build_fn)):
                    rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                    if callable(rollback_fn):
                        rollback_fn(conn, scope_id, canon_sid, next_state="error", summary="persistent runner unavailable")
                    return
                saved_sid = str(m_now.get("subagent_id") or subagent_id or "")
                root_parent_sid = str(m_now.get("root_parent_session_id") or sc_now.get("owner_session") or "")
                saved_tip = str(m_now.get("tip_session_id") or canon_sid)
                history: list[Any] = []
                with open_pers(prof_scope()) as store:
                    if callable(stored_fn) and saved_sid:
                        tip_sid = stored_fn(store, saved_sid, [root_parent_sid, canon_sid]) or saved_tip
                    else:
                        tip_sid = saved_tip
                    raw_msgs = store.messages.read_conversation(
                        tip_sid, conv_req_cls(repair_alternation=True)
                    )
                    history = [
                        m.as_openai_message() if hasattr(m, "as_openai_message") else m
                        for m in (raw_msgs or [])
                    ]
                    if history:
                        store.sessions.reopen(tip_sid)
                if tip_sid != str(m_now.get("tip_session_id") or ""):
                    _bus.roster_update_tip(conn, canon_sid, tip_sid, bump_compaction=False)
                orig_goal = str(m_now.get("goal") or m_now.get("role_name") or canon_sid)
                orig_ctx = str(m_now.get("context") or "") or None
                cold_relaunch = False
                if not history:
                    cold_relaunch = True
                    st_rec = conn.execute(
                        "SELECT * FROM steps WHERE scope_id = ? AND child_session = ? "
                        "ORDER BY (status IN ('active', 'waiting', 'pending')) DESC, step_id DESC LIMIT 1",
                        (scope_id, canon_sid),
                    ).fetchone()
                    rebuilt_pkt = ""
                    if st_rec is not None:
                        with contextlib.suppress(Exception):
                            rebuilt_pkt = compile_work_packet(conn, scope_id, dict(st_rec))
                            # Wave 2.3: a cold relaunch packet is scaled to the model that
                            # will actually read it, so a small-context local model gets a
                            # trimmed file index instead of a mid-section truncation.
                            rebuilt_pkt = _policies.fit_packet(
                                rebuilt_pkt,
                                _policies.packet_context_budget(str(m_now.get("model") or "")),
                            )
                            # Wave 28.4: carry Attempt-N Ruled-Out Dead Ends into the rebuilt packet.
                            _st_pkt_d = _json_loads(dict(st_rec).get("work_packet_json"), {})
                            _dead_raw = (
                                (_st_pkt_d.get("brain_ruled_out_dead_ends") if isinstance(_st_pkt_d, dict) else None)
                                or (_st_pkt_d.get("ruled_out_dead_ends") if isinstance(_st_pkt_d, dict) else None)
                                or []
                            )
                            if isinstance(_dead_raw, (list, tuple)) and _dead_raw:
                                _dead_lines = [str(x).strip() for x in _dead_raw if str(x).strip()][:12]
                                if _dead_lines:
                                    rebuilt_pkt = (
                                        f"{rebuilt_pkt.rstrip()}\n\nRuled-Out Dead Ends (from previous attempt — do not repeat):\n"
                                        + "\n".join(f"- {d}" for d in _dead_lines)
                                    )
                    scope_dig = ""
                    with contextlib.suppress(Exception):
                        from . import outer_loop as _ol
                        scope_dig = _ol._compile_scope_digest(conn, sc_now, _steps_in_scope(conn, scope_id))
                    recovery_parts = [p for p in (rebuilt_pkt or orig_ctx or "", f"Scope digest:\n{scope_dig}" if scope_dig else "") if p]
                    orig_ctx = "\n\n".join(recovery_parts) or None
                    if not orig_goal and not orig_ctx:
                        rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                        if callable(rollback_fn):
                            rollback_fn(conn, scope_id, canon_sid, next_state="error", summary="empty conversation history on resume")
                        else:
                            _bus.roster_park(conn, scope_id, canon_sid, release_claims=True, next_state="error", summary="empty conversation history on resume")
                        _escalate_runner_failure(conn, root_swarm_id, scope_id, canon_sid, m_now, sc_now, "empty conversation history on resume", ctx=ctx)
                        return
                orig_toolsets = _json_loads(m_now.get("toolsets_json"), []) or None
                orig_model = str(m_now.get("model") or "").strip() or None
                orig_provider = str(m_now.get("provider") or "").strip() or None
                orig_endpoint = _parse_endpoint_tuple(m_now.get("endpoint"))
                orig_prof = get_role_profile(str(m_now.get("role_profile") or "coder"))
                orig_role = orig_prof.hermes_role
                res_tier_spec = _resolve_model_tier_spec(ctx, orig_prof.default_model_tier)
                res_effort = _resolve_reasoning_effort(ctx, orig_prof, res_tier_spec)
                res_svc_tier = str(res_tier_spec.get("service_tier") or "").strip() or None
                # Wave 28.2B: an explicit advanced-delegation route/profile overrides the
                # default tier spec; a profile route leaves route resolution to the host's
                # delegated profile scope (profile_home) instead of overriding its model.
                if isinstance(seat_binding, dict) and seat_binding.get("ok"):
                    kind = str(seat_binding.get("kind") or "")
                    if kind == "route":
                        if seat_binding.get("model"):
                            orig_model = str(seat_binding.get("model") or "").strip() or orig_model
                        if seat_binding.get("provider"):
                            orig_provider = str(seat_binding.get("provider") or "").strip() or orig_provider
                        if seat_binding.get("base_url") and orig_provider:
                            orig_endpoint = (orig_provider, str(seat_binding.get("base_url")))
                        if seat_binding.get("reasoning_effort"):
                            res_effort = str(seat_binding.get("reasoning_effort") or "").strip() or res_effort
                        if seat_binding.get("service_tier"):
                            res_svc_tier = str(seat_binding.get("service_tier") or "").strip() or res_svc_tier
                    elif kind == "profile_route":
                        orig_model = None
                        orig_provider = None
                        orig_endpoint = None
                        res_effort = None
                        res_svc_tier = None
                if isinstance(resume_route_plan, dict):
                    # Wave 29.1: keep the resumed conversation on the saved route/backend; never
                    # pass a provider/endpoint mismatch that makes the host reject the resume.
                    if resume_route_plan.get("model"):
                        orig_model = str(resume_route_plan["model"])
                    if resume_route_plan.get("provider"):
                        orig_provider = str(resume_route_plan["provider"])
                    orig_endpoint = resume_route_plan.get("endpoint")
                p_enabled_res = getattr(p_agent, "enabled_toolsets", None)
                disallowed_res = disallowed_parent_mcp_toolsets(p_enabled_res, orig_prof, explicit_toolsets=orig_toolsets)
                run_subagent_id = f"sa-0-{uuid.uuid4().hex[:8]}"
                seat_child_kwargs = _build_child_kwargs(
                    goal=orig_goal,
                    context=orig_ctx,
                    toolsets=list(orig_toolsets) if orig_toolsets else None,
                    model=orig_model,
                    parent_agent=p_agent,
                    override_provider=orig_provider,
                    override_reasoning_effort=res_effort,
                    override_service_tier=res_svc_tier,
                    disabled_toolsets=disallowed_res or None,
                    role=orig_role,
                    subagent_id=run_subagent_id,
                    session_id=None if cold_relaunch else tip_sid,
                    expect_endpoint=None if cold_relaunch else orig_endpoint,
                )
                seat_child_kwargs = _apply_route_child_kwargs(seat_child_kwargs, build_fn, seat_binding)
                with bind_scope_owner(root_swarm_id), _suppress_post_tool_call_hook(False), _with_parent_disabled_toolsets(p_agent, disallowed_res):
                    active_child = build_fn(**seat_child_kwargs)
                    _promote_direct_hive_tools(
                        active_child,
                        role_profile=orig_prof.name,
                        allowed_toolsets=list(orig_toolsets) if orig_toolsets else None,
                        push_only=_leaf_push_only_for_turn(
                            conn, scope_id, canon_sid, sc_now, m_now, orig_prof
                        ),
                    )
                    if not cold_relaunch:
                        active_child._delegate_continue_history = history
                        active_child._delegate_run_origin = "continue"
                history = []
                _attach_child_stream_callbacks(active_child, root_swarm_id, scope_id, canon_sid)
                run_token = register_active_child(
                    scope_id, canon_sid, active_child, subagent_id=run_subagent_id, run_token=wake_token, leaf_sem_held=leaf_acq
                )
            else:
                _attach_child_stream_callbacks(active_child, root_swarm_id, scope_id, canon_sid)
                run_token = register_active_child(
                    scope_id, canon_sid, active_child, subagent_id=subagent_id, run_token=wake_token, leaf_sem_held=leaf_acq
                )

            # The host may assign a rebuilt/continued child a session id that differs from the
            # roster's canonical child_session (or from a `spawning:` launch placeholder). Bind
            # that live id to the roster row and in-RAM scope maps before the turn runs, so every
            # hive_* call from the seat resolves the scope instead of reporting no_scope.
            if active_child is not None:
                try:
                    active_sid = str(getattr(active_child, "session_id", "") or "").strip()
                    if active_sid:
                        seat_bind = bind_seat_child_session(
                            conn,
                            scope_id,
                            canon_sid,
                            active_sid,
                            root_swarm_id=root_swarm_id,
                            role_profile=str((m_now or {}).get("role_profile") or ""),
                            subagent_id=run_subagent_id or str((m_now or {}).get("subagent_id") or ""),
                        )
                        seat_session_for_resume = str(seat_bind.get("canonical") or active_sid or canon_sid)
                except Exception as exc:
                    logger.debug("seat session bind before turn skipped (%s / %s): %s", scope_id, canon_sid, exc)
            seat_role_for_resume = str((m_now or {}).get("role_profile") or "").strip().lower()

            # R-08: bind this run generation to the steps it now owns and carry the token
            # in a contextvar for the whole turn so hive_submit can fence stale owners.
            run_context_token = RUN_TOKEN_CTX.set(int(run_token or 0))
            # OS-05 / v28 Wave 28.1B: open the lane's OS process lease for the whole turn AND
            # bind the lane env the host injects into every tool child of this session. The lease
            # is attribution; the env is what a cancel/close sweep can actually find.
            with contextlib.suppress(Exception):
                lane_lease = _proc_tree.begin_lane_run(
                    scope_id,
                    canon_sid,
                    run_token=int(run_token or 0),
                    label="persistent-lane",
                    env=_lane_process_env(m_now, sc_now, brain_turn_env),
                    conversation_id=_lane_conversation_id(active_child, p_agent, m_now, ctx),
                )
            try:
                stamp_step_run_generation(
                    conn,
                    scope_id,
                    canon_sid,
                    run_token,
                    tip_session_id=str(seat_session_for_resume or active_sid or ""),
                )
            except Exception as _st_exc:
                logger.warning("stamp_step_run_generation failed (%s / %s): %s", scope_id, canon_sid, _st_exc)

            run_fn = _lazy_hermes_attr("agent.subagents.results", "_run_child_lifecycle")
            if callable(run_fn):
                lifecycle_started = True
                iso_parent = (
                    p_agent
                    if (p_agent is None or isinstance(p_agent, _ActivityIsolatedParentProxy))
                    else _ActivityIsolatedParentProxy(p_agent)
                )
                with bind_scope_owner(root_swarm_id), _suppress_post_tool_call_hook(False):
                    run_fn(0, effective_wake_text, active_child, iso_parent)
                _release_parked_child_ram(active_child)
                iso_parent = None
                note_request_success(ctx, conn=conn)
                # Wave 29.2 (Silent Craftsman): implicit turn-end harvest for a leaf maker that
                # finished verified deliverables without an extra hive_submit/nag turn.
                with contextlib.suppress(Exception):
                    _submit_mod = _load_plugin_submodule("_tools.submit")
                    _ah_fn = getattr(_submit_mod, "auto_harvest_turn_end", None) if _submit_mod is not None else None
                    if callable(_ah_fn):
                        _ah = _ah_fn(conn, scope_id, session_id=canon_sid, canon_sid=canon_sid, ctx=ctx)
                        if isinstance(_ah, dict) and _ah.get("harvested"):
                            _ld = _load_plugin_submodule("loop_driver")
                            _on_done = getattr(_ld, "on_step_completed", None) if _ld is not None else None
                            if callable(_on_done):
                                _on_done(ctx, conn, scope_id, int(_ah.get("step_id") or 0))
            else:
                rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                if callable(rollback_fn):
                    rollback_fn(conn, scope_id, canon_sid, next_state="error", summary="_run_child_lifecycle unavailable")
        except Exception as exc:
            if _is_quota_or_rate_error(exc):
                note_rate_limit_backoff(ctx, conn=worker_conn)
            tb_tail = traceback.format_exc()
            logger.warning("PersistentRunner worker failed (%s / %s): %s\n%s", scope_id, canon_sid, exc, tb_tail[-1200:])
            _publish_lifecycle_event(
                "lifecycle.error",
                root_swarm_id,
                scope_id,
                canon_sid,
                {"error": str(exc)[:300]},
                root_owner_session=root_owner_session,
            )
            err_conn = None
            err_close = False
            try:
                err_conn, err_close = _connect_for_scope(worker_db)
                if _is_quota_or_rate_error(exc) and m_now is not None:
                    cur_mod = str(m_now.get("model") or "").strip()
                    fb_spec = _resolve_model_tier_spec(ctx, "fast")
                    fb_mod = str(fb_spec.get("model") or "").strip() if fb_spec.get("model") != cur_mod else ""
                    fb_prov = str(fb_spec.get("provider") or "").strip() if fb_mod else ""
                    q_key = (scope_id, canon_sid)
                    if cur_mod and fb_mod:
                        with _RUNNERS_LOCK:
                            already_retried = bool(
                                _QUOTA_RETRIED_SEATS.get(q_key)
                                or _RECENT_WAKE_DISPATCH.get(q_key, {}).get("quota_retried")
                            )
                            if not already_retried:
                                if len(_QUOTA_RETRIED_SEATS) >= _QUOTA_RETRIED_MAX:
                                    _QUOTA_RETRIED_SEATS.pop(next(iter(_QUOTA_RETRIED_SEATS)), None)
                                _QUOTA_RETRIED_SEATS[q_key] = time.monotonic()
                                _RECENT_WAKE_DISPATCH[q_key] = {
                                    "ts": time.monotonic(),
                                    "ticket": 0,
                                    "norm": "",
                                    "reason": "quota_fallback",
                                    "quota_retried": True,
                                }
                        if not already_retried:
                            _db_write(
                                err_conn,
                                lambda: err_conn.execute(
                                    "UPDATE roster SET model = ?, provider = ?, state = 'waiting', stopped_ts = NULL "
                                    "WHERE scope_id = ? AND child_session = ? AND state != 'retired'",
                                    (fb_mod, fb_prov, scope_id, canon_sid),
                                ),
                            )
                            from . import wake_steer as _ws
                            _ws.wake_teammate(
                                root_swarm_id,
                                scope_id,
                                canon_sid,
                                "Model hit rate/quota limit; switched to fallback model — continue your task.",
                                ctx=ctx,
                                conn=err_conn,
                                by_session="system",
                                reason="quota_fallback",
                                bypass_breaker=True,
                            )
                            return
                rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                # Wave 2.3 provider freeze: an auth/payment/unreachable/unavailable outage
                # is infrastructure, not the task failing — park in paused_provider, quiet
                # the watchdog and never burn step.attempt. Quota keeps its model-fallback
                # path above; if that path is unavailable the pause catches it here.
                outage = classify_provider_outage(exc)
                if outage is not None and str(outage.get("kind") or "") == "context_window_exceeded":
                    # MOD-05 live caller: a context overflow is a *shape* problem. Decide between
                    # compaction and a step split, park the lane without touching step.attempt,
                    # and never fall through to the generic failure path (which would burn the
                    # attempt and escalate a lane that simply had too much history).
                    cw_step = _lane_step_row_for_overflow(err_conn, scope_id, canon_sid)
                    cw_recovery = context_overflow_recovery(
                        err_conn,
                        scope_id,
                        int(cw_step.get("step_id") or 0),
                        exc,
                        actor_session=canon_sid,
                    )
                    if _pause_for_context_overflow(
                        err_conn, root_swarm_id, scope_id, canon_sid, cw_recovery, ctx=ctx,
                        member=m_now, scope=sc_now,
                    ):
                        return
                if outage is not None:
                    if _pause_for_provider_outage(
                        err_conn, root_swarm_id, scope_id, canon_sid, m_now, sc_now, outage, ctx=ctx
                    ):
                        return
                if not lifecycle_started and callable(rollback_fn):
                    rollback_fn(err_conn, scope_id, canon_sid, next_state="error", summary=str(exc)[:300])
                else:
                    _bus.roster_park(err_conn, scope_id, canon_sid, release_claims=True, next_state="error", summary=str(exc)[:300])
                _escalate_runner_failure(err_conn, root_swarm_id, scope_id, canon_sid, m_now, sc_now, exc, tb_tail, ctx=ctx)
            except Exception as err_exc:
                logger.warning("PersistentRunner error handler failed (%s / %s): %s", scope_id, canon_sid, err_exc)
            finally:
                if err_close and err_conn is not None:
                    with contextlib.suppress(Exception):
                        err_conn.close()
        finally:
            # Coordinator resumption fallback: when a persistent seat turn ends (request
            # finished or aborted), wake the coordinator/owner if they are parked or their turn
            # already ended. The stop hook normally does this; this covers hosts where the stop
            # hook is skipped or arrives under a different session id.
            if seat_session_for_resume and seat_role_for_resume and seat_role_for_resume not in ("coordinator", "lead"):
                try:
                    from . import wake_steer as _ws
                    rc = None
                    rc_close = False
                    rc, rc_close = _connect_for_scope(worker_db)
                    if rc is not None:
                        sc_row = _bus.scope_get(rc, scope_id) or {}
                        owner_sid = str(sc_row.get("owner_session") or "")
                        seat_row_end = _bus.member_row(rc, scope_id, seat_session_for_resume) or {}
                        seat_state_end = str(seat_row_end.get("state") or "").strip().lower()
                        already_notified = False
                        with contextlib.suppress(Exception):
                            already_notified = bool(_ws.was_seat_stop_notified(scope_id, seat_session_for_resume))
                        # v0.35 L2: skip redundant turn_end wakes on closed/closing scopes, retired/dormant
                        # seats, or turns where the stop hook already sent seat_stop.
                        if (
                            str(sc_row.get("state") or "") == "open"
                            and not sc_row.get("closed_ts")
                            and seat_session_for_resume != owner_sid
                            and seat_state_end not in ("retired", "dormant")
                            and not already_notified
                        ):
                            _ws.resume_coordinator_after_seat(
                                rc,
                                root_swarm_id,
                                scope_id,
                                seat_session=seat_session_for_resume,
                                step_id=0,
                                status="turn_end",
                                summary="seat turn ended",
                                reason="seat_progress",
                                ctx=ctx,
                            )
                    if rc_close and rc is not None:
                        with contextlib.suppress(Exception):
                            rc.close()
                except Exception as exc:
                    logger.debug("coordinator resume on worker exit skipped (%s / %s): %s", scope_id, canon_sid, exc)
            if worker_close and worker_conn is not None:
                with contextlib.suppress(Exception):
                    worker_conn.close()
            mark_launch_finished(scope_id, canon_sid)
            with contextlib.suppress(Exception):
                RUN_TOKEN_CTX.reset(run_context_token)
            # OS-05: close the process lease at the turn boundary (live leftover processes stay
            # registered so a later scope close/cancel can still terminate them).
            with contextlib.suppress(Exception):
                _proc_tree.end_lane_run(scope_id, canon_sid, lease=lane_lease)
            should_release_leaf = bool(
                leaf_acq
                and (
                    run_token is None
                    or claim_leaf_sem_release(scope_id, canon_sid, run_token=run_token)
                )
            )
            unregister_active_child(scope_id, canon_sid, run_token=run_token)
            _release_parked_child_ram(active_child)
            active_child = None
            with contextlib.suppress(Exception):
                _event_hub.stream_clear(canon_sid, root_swarm_id=root_swarm_id, scope_id=scope_id, reason="worker_exit")
            if stand_in_parent is not None:
                with contextlib.suppress(Exception):
                    stand_in_parent.release_clients()
            if stand_in_store is not None:
                with contextlib.suppress(Exception):
                    stand_in_store.close()
            if scope_acq:
                sem_scope.release()
            if should_release_leaf:
                _LEAF_CONCURRENCY_SEM.release()
            if global_acq:
                _GLOBAL_CONCURRENCY_SEM.release()
            signal_board_event()

    executor.submit(contextvars.copy_context().run, _run_worker)
    return {"ok": True, "queued": True, "wake_token": wake_token}
