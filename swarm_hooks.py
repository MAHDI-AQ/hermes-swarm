"""Typed hermes_sdk lifecycle hooks for user-tail context, delegation telemetry, and resilience."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from hermes_sdk import HookContext, Plugin
from hermes_sdk.hooks import (
    AddContext,
    ApiFailed,
    ApiReceived,
    ChildFinished,
    ChildRequested,
    LoopStopped,
    SessionReset,
    SessionsDeleted,
    ToolBlock,
    ToolFinished,
    ToolProposed,
    TurnInput,
    model,
    session,
    subagent,
    tool,
    turn,
)

from . import (
    swarm_config,
    swarm_delegation,
    swarm_prefix,
    swarm_resilience,
    swarm_store,
    swarm_workspace,
)

hooks_group = Plugin()

_FILE_WRITE_TOOLS: frozenset[str] = frozenset(
    {"write_file", "patch", "edit_file", "delete_file", "create_file", "apply_patch"}
)

_V4A_TARGET_RE = re.compile(
    r"^\*{3}\s+(?:(?:Update|Add|Delete)\s+File|Move\s+to(?:\s+File)?)\s*:\s*(.+?)\s*$",
    re.MULTILINE,
)


def _emit_safe(ctx: HookContext, event_name: str, payload: dict[str, Any]) -> None:
    try:
        ctx.services.events.emit(event_name, payload)
    except (RuntimeError, ValueError, AttributeError):
        pass


def _extract_target_paths(args: Mapping[str, Any]) -> list[str]:
    targets: list[str] = []
    seen: set[str] = set()
    for key in ("path", "file_path", "target_path", "filename", "old_path", "new_path", "destination"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            cleaned = val.strip()
            if cleaned not in seen:
                seen.add(cleaned)
                targets.append(cleaned)
    for patch_key in ("patch", "patch_text", "diff", "input"):
        patch_val = args.get(patch_key)
        if isinstance(patch_val, str) and patch_val.strip():
            for match in _V4A_TARGET_RE.finditer(patch_val):
                target = match.group(1).strip()
                if target and target not in seen:
                    seen.add(target)
                    targets.append(target)
    return targets


@hooks_group.on(turn.before_start)
def on_turn_before_start(ctx: HookContext, event: TurnInput) -> AddContext | None:
    """Inject compact dynamic swarm state ONLY at user-message tail, never mutating system prompt."""
    store = swarm_store.get_store(ctx.services)
    sid = str(event.session_id or ctx.session.session_id or "")

    # 1. Check armed /swarm session goal
    armed_goal = store.get_armed_goal(sid)
    if armed_goal:
        cfg = swarm_config.load_config(ctx.services)
        backend = swarm_delegation.inspect_delegation_backend(ctx.services)
        note = (
            "[Swarm Mode Armed]\n"
            f"goal={armed_goal}\n"
            f"concurrency_ceiling_M={cfg.max_concurrent_children} "
            f"max_swarm_depth={cfg.max_swarm_depth} "
            f"max_total_packets={cfg.max_total_packets_per_run} "
            f"delegation_backend={backend.selected}\n"
            "Call swarm_plan first to size the topology and isolate workspaces, "
            "then swarm_dispatch and delegate_task."
        )
        return AddContext(text=note)

    # 2. Check active run for this session
    run = store.get_latest_run(sid) if sid else None
    if run is None or run["status"] not in {"planned", "running", "paused"}:
        return None

    rid = str(run["run_id"])
    packets = store.list_packets(rid, include_manifests=False)
    active = sum(1 for p in packets if p["status"] in {"running", "dispatched"})
    completed = sum(1 for p in packets if p["status"] in {"completed", "integrated"})
    cb = store.get_circuit_breaker(rid)

    tail = swarm_prefix.build_user_tail_context(
        run_id=rid,
        status=str(run["status"]),
        goal=str(run["goal"]),
        scaling_mode=str(run["scaling_mode"]),
        active_workers=active,
        max_concurrent_children=int(run["max_concurrent_children"]),
        workspace_mode=str(run["workspace_mode"]),
        completed_packets=completed,
        total_packets=len(packets),
        max_total_packets=int(run["max_total_packets"]),
        budget_directive=str(run.get("budget_directive") or ""),
        circuit_breaker_tripped=bool(cb["tripped"]),
        circuit_breaker_reason=str(cb["reason"]),
    )
    refusal = store.get_refusal_resolution(rid)
    if refusal.get("action") in {"retry_default_route", "error"}:
        msg = " ".join(str(refusal.get("message") or "").split())[:260]
        tail = f"{tail}\nDELEGATION_REFUSAL action={refusal['action']} {msg}".rstrip()
    return AddContext(text=tail)


@hooks_group.on(tool.before_call)
def on_tool_before_call(ctx: HookContext, event: ToolProposed) -> ToolBlock | None:
    """Guard delegate_task against open circuit breakers and guard worker file writes against scope escape."""
    store = swarm_store.get_store(ctx.services)
    sid = str(event.session_id or ctx.session.session_id or "")

    # Guard 1: Prevent launching more children when terminal circuit breaker is open.
    if event.tool_name == "delegate_task":
        run = store.get_latest_run(sid) if sid else None
        if run is not None and run["status"] in {"planned", "running", "paused"}:
            cb = store.get_circuit_breaker(str(run["run_id"]))
            if cb["tripped"] and cb["category"] == "billing_or_auth":
                return ToolBlock(
                    message=(
                        f"Swarm circuit breaker is OPEN ({cb['category']}): {cb['reason']}. "
                        "Partial completed packets are preserved; resolve credentials/billing "
                        "and reset via swarm_control(action='reset_breaker') before delegating again."
                    )
                )

    # Guard 2: Enforce owned_paths / read_only_paths confinement inside delegated child workers.
    if event.tool_name in _FILE_WRITE_TOOLS:
        child = store.get_child_session(sid) if sid else None
        if child is not None and child.get("run_id"):
            run = store.get_run(str(child["run_id"]))
            pkt = (
                store.get_packet(
                    str(child["run_id"]),
                    str(child.get("worker_id") or ""),
                    include_manifests=False,
                )
                if child.get("worker_id")
                else None
            )
            if run is not None and pkt is not None:
                targets = _extract_target_paths(
                    event.args if isinstance(event.args, Mapping) else {}
                )
                base_root = Path(pkt["workspace_path"] or run["project_root"])
                for target in targets:
                    allowed, reason = swarm_workspace.check_write_scope(
                        target,
                        project_root=base_root,
                        owned_paths=pkt["owned_paths"],
                        read_only_paths=pkt["read_only_paths"],
                    )
                    if not allowed:
                        return ToolBlock(message=reason)

    return None


@hooks_group.on(tool.finished)
def on_tool_finished(ctx: HookContext, event: ToolFinished) -> None:
    """Capture resolved route/model/provider and refusal resolution from delegate_task results."""
    if event.tool_name != "delegate_task":
        return
    store = swarm_store.get_store(ctx.services)
    sid = str(event.session_id or ctx.session.session_id or "")
    run = store.get_latest_run(sid) if sid else None
    if run is None:
        return

    rid = str(run["run_id"])
    outcome = swarm_delegation.parse_delegate_tool_result(event.result)
    packets = store.list_packets(rid, include_manifests=False)
    packets_by_id = {p["packet_id"]: p for p in packets}
    active_wave_packets = [p for p in packets if p["status"] in {"dispatched", "running"}]

    # Resolve refusal policy using cfg.fallback_to_default_route whenever refusals occur.
    resolution: swarm_delegation.RefusalResolution | None = None
    if outcome.has_refusals:
        cfg = swarm_config.load_config(ctx.services)
        raw_arg_tasks = (
            event.args.get("tasks")
            if isinstance(event.args, Mapping) and isinstance(event.args.get("tasks"), list)
            else None
        )
        if raw_arg_tasks and all(isinstance(t, Mapping) for t in raw_arg_tasks):
            original_tasks = list(raw_arg_tasks)
        else:
            original_tasks = [
                {"key": p["packet_id"], "goal": p["goal"], "role": p["role"]}
                for p in active_wave_packets
            ]
        resolution = swarm_delegation.handle_partial_batch_refusals(
            original_tasks,
            outcome,
            fallback_to_default_route=cfg.fallback_to_default_route,
        )
        store.save_refusal_resolution(rid, resolution.to_dict())
    else:
        store.save_refusal_resolution(rid, None)

    seen_entries: set[tuple[int, str, bool]] = set()
    ordered_entries: list[swarm_delegation.DelegatedEntryTelemetry] = []
    for entry in (*outcome.entries, *outcome.refused):
        sig = (entry.task_index, entry.key, entry.refused)
        if sig not in seen_entries:
            seen_entries.add(sig)
            ordered_entries.append(entry)

    refused_packets_updated = 0
    for entry in ordered_entries:
        pkt = packets_by_id.get(entry.key) if entry.key else None
        if pkt is None and 0 <= entry.task_index < len(active_wave_packets):
            pkt = active_wave_packets[entry.task_index]
        if pkt is None:
            continue
        updates: dict[str, Any] = {}
        if entry.route_backend:
            updates["route_backend"] = entry.route_backend
        if entry.route_label:
            updates["route_label"] = entry.route_label
        if entry.model:
            updates["model"] = entry.model
        if entry.provider:
            updates["provider"] = entry.provider
        if entry.fallback_activated:
            updates["fallback_activated"] = True
        if entry.refused:
            updates["refused"] = True
            updates["status"] = "refused"
            if resolution is not None and resolution.action == "retry_default_route":
                updates["fallback_activated"] = True
                updates["error"] = entry.error or resolution.message
            elif resolution is not None:
                updates["error"] = resolution.message
            else:
                updates["error"] = entry.error
            refused_packets_updated += 1
        elif entry.status in {"completed", "error", "failed"} and pkt["status"] not in {
            "completed",
            "integrated",
        }:
            updates["status"] = "failed" if entry.status == "error" else entry.status
        if entry.duration_ms > 0:
            updates["duration_ms"] = entry.duration_ms
        if updates:
            store.update_packet(pkt["packet_id"], **updates)

    # Shape 4 (all_refused) has no per-entry list; mark all active-wave packets refused cleanly.
    if outcome.has_refusals and not ordered_entries and active_wave_packets:
        for pkt in active_wave_packets:
            store.update_packet(
                pkt["packet_id"],
                refused=True,
                status="refused",
                fallback_activated=bool(
                    resolution is not None and resolution.action == "retry_default_route"
                ),
                error=(
                    resolution.message
                    if resolution is not None and resolution.message
                    else outcome.error
                ),
            )
            refused_packets_updated += 1

    event_payload: dict[str, Any] = {
        "run_id": rid,
        "mode": outcome.mode,
        "refused_count": len(outcome.refused) or refused_packets_updated,
    }
    if resolution is not None:
        event_payload["refusal_action"] = resolution.action
        event_payload["retry_task_count"] = len(resolution.retry_tasks)
        event_payload["refusal_message"] = resolution.message
    _emit_safe(ctx, "delegation.observed", event_payload)


@hooks_group.on(subagent.started)
def on_subagent_started(ctx: HookContext, event: ChildRequested) -> None:
    """Track delegated child session start in swarm.db."""
    store = swarm_store.get_store(ctx.services)
    parent_sid = str(event.parent_session_id or ctx.session.session_id or "")
    child_sid = str(event.child_session_id or "")
    if not child_sid:
        return
    run = store.get_latest_run(parent_sid) if parent_sid else None
    rid = str(run["run_id"]) if run is not None else ""
    worker_id = ""
    if rid:
        packets = store.list_packets(rid, include_manifests=False)
        child_goal = str(event.child_goal or "").strip()
        chosen = next(
            (p for p in packets if p["status"] == "dispatched" and child_goal and p["goal"].strip() == child_goal),
            None,
        ) or next((p for p in packets if p["status"] == "dispatched"), None)
        if chosen is not None:
            worker_id = str(chosen["worker_id"])
            store.update_packet(chosen["packet_id"], status="running")
    store.record_child_started(
        child_session_id=child_sid,
        parent_session_id=parent_sid,
        child_subagent_id=str(event.child_subagent_id or ""),
        role=str(event.child_role or "worker"),
        run_id=rid,
        worker_id=worker_id,
    )
    _emit_safe(ctx, "worker.started", {"run_id": rid, "child_session_id": child_sid})


@hooks_group.on(subagent.stopped)
def on_subagent_stopped(ctx: HookContext, event: ChildFinished) -> None:
    """Track delegated child completion and duration in swarm.db."""
    store = swarm_store.get_store(ctx.services)
    child_sid = str(event.child_session_id or "")
    if not child_sid:
        return
    duration_ms = int(round(float(event.duration_ms or 0)))
    child_status = str(event.child_status or "completed")
    store.record_child_stopped(
        child_session_id=child_sid,
        status=child_status,
        duration_ms=duration_ms,
    )
    child = store.get_child_session(child_sid)
    if child and child.get("run_id") and child.get("worker_id"):
        pkt = store.get_packet(
            str(child["run_id"]), str(child["worker_id"]), include_manifests=False
        )
        if pkt is not None and pkt["status"] in {"running", "dispatched"}:
            mapped = "completed" if child_status == "completed" else "failed"
            store.update_packet(pkt["packet_id"], status=mapped, duration_ms=duration_ms)
    _emit_safe(ctx, "worker.stopped", {"child_session_id": child_sid, "status": child_status})


@hooks_group.on(model.request.finished)
def on_model_request_finished(ctx: HookContext, event: ApiReceived) -> None:
    """Record prompt/cached/completion tokens, model, provider, and cost from ApiReceived."""
    store = swarm_store.get_store(ctx.services)
    sid = str(event.session_id or ctx.session.session_id or "")
    child = store.get_child_session(sid) if sid else None
    run = (
        store.get_run(str(child["run_id"]))
        if child is not None and child.get("run_id")
        else (store.get_latest_run(sid) if sid else None)
    )
    if run is None:
        return

    rid = str(run["run_id"])
    merged = swarm_delegation.merge_api_received_telemetry({}, event)
    store.record_api_telemetry(
        run_id=rid,
        session_id=sid,
        model=str(merged.get("model") or ""),
        provider=str(merged.get("provider") or ""),
        prompt_tokens=int(merged.get("prompt_tokens") or 0),
        cached_tokens=int(merged.get("cached_tokens") or 0),
        completion_tokens=int(merged.get("completion_tokens") or 0),
        cost_usd=float(merged.get("cost_usd") or 0.0),
    )

    if child is not None and child.get("worker_id"):
        pkt = store.get_packet(rid, str(child["worker_id"]), include_manifests=False)
        if pkt is not None:
            updates: dict[str, Any] = {}
            if merged.get("model"):
                updates["model"] = str(merged["model"])
            if merged.get("provider"):
                updates["provider"] = str(merged["provider"])
            if updates:
                store.update_packet(pkt["packet_id"], **updates)

    # Healthy API call feeds adaptive concurrency recovery.
    cb_row = store.get_circuit_breaker(rid)
    breaker = swarm_resilience.CircuitBreakerState(
        max_concurrency=int(run["max_concurrent_children"]),
        adaptive_concurrency=int(cb_row["adaptive_concurrency"]),
        tripped=bool(cb_row["tripped"]),
        category=cb_row["category"] or "none",  # type: ignore[arg-type]
        reason=str(cb_row["reason"]),
        retry_after_s=float(cb_row["retry_after_s"]),
        retry_after_until=float(cb_row.get("retry_after_until") or 0.0),
        consecutive_failures=int(cb_row["consecutive_failures"]),
        consecutive_successes=int(cb_row["consecutive_successes"]),
    )
    updated_cb = breaker.record_success()
    store.save_circuit_breaker(rid, updated_cb)


@hooks_group.on(model.request.failed)
def on_model_request_failed(ctx: HookContext, event: ApiFailed) -> None:
    """Classify provider failures and update per-run circuit breaker preserving completed packets."""
    store = swarm_store.get_store(ctx.services)
    sid = str(event.session_id or ctx.session.session_id or "")
    child = store.get_child_session(sid) if sid else None
    run = (
        store.get_run(str(child["run_id"]))
        if child is not None and child.get("run_id")
        else (store.get_latest_run(sid) if sid else None)
    )
    if run is None:
        return

    rid = str(run["run_id"])
    err_map = event.error if isinstance(event.error, Mapping) else {}
    headers = err_map.get("headers") if isinstance(err_map.get("headers"), Mapping) else None
    classification = swarm_resilience.classify_provider_error(
        status_code=event.status_code,
        error_code=str(err_map.get("code") or err_map.get("type") or ""),
        message=str(err_map.get("message") or ""),
        reason=str(event.reason or ""),
        headers=headers,
    )

    completed_count = sum(
        1
        for p in store.list_packets(rid, include_manifests=False)
        if p["status"] in {"completed", "integrated"}
    )
    cb_row = store.get_circuit_breaker(rid)
    breaker = swarm_resilience.CircuitBreakerState(
        max_concurrency=int(run["max_concurrent_children"]),
        adaptive_concurrency=int(cb_row["adaptive_concurrency"]),
        tripped=bool(cb_row["tripped"]),
        category=cb_row["category"] or "none",  # type: ignore[arg-type]
        reason=str(cb_row["reason"]),
        retry_after_s=float(cb_row["retry_after_s"]),
        retry_after_until=float(cb_row.get("retry_after_until") or 0.0),
        consecutive_failures=int(cb_row["consecutive_failures"]),
        consecutive_successes=int(cb_row["consecutive_successes"]),
    )
    updated_cb = breaker.record_failure(classification, completed_packets=completed_count)
    store.save_circuit_breaker(rid, updated_cb)

    if classification.terminal:
        store.update_run_status(rid, "paused")

    _emit_safe(
        ctx,
        "circuit_breaker.updated",
        {"run_id": rid, "tripped": updated_cb["tripped"], "category": updated_cb["category"]},
    )


@hooks_group.on(session.reset)
def on_session_reset(ctx: HookContext, event: SessionReset) -> None:
    """Clear armed state when a session resets via /new without destroying completed run history."""
    store = swarm_store.get_store(ctx.services)
    for sid in (event.old_session_id, event.session_id):
        if sid:
            store.clear_armed_session(str(sid))


@hooks_group.on(session.deleted)
def on_session_deleted(ctx: HookContext, event: SessionsDeleted) -> None:
    """Handle session deletion including deleted_ids to clean up orphaned active runs."""
    store = swarm_store.get_store(ctx.services)
    ids: list[str] = []
    if event.session_id:
        ids.append(str(event.session_id))
    if event.deleted_ids:
        ids.extend(str(item) for item in event.deleted_ids if item)
    store.mark_sessions_deleted(ids)


@hooks_group.on(turn.interrupted)
def on_turn_interrupted(ctx: HookContext, event: LoopStopped) -> None:
    """Pause running swarms cleanly on user interruption while preserving completed packets."""
    store = swarm_store.get_store(ctx.services)
    sid = str(ctx.session.session_id or event.session_key or "")
    if not sid:
        return
    run = store.get_latest_run(sid)
    if run is not None and run["status"] == "running":
        store.update_run_status(str(run["run_id"]), "paused")
        _emit_safe(ctx, "run.interrupted", {"run_id": str(run["run_id"]), "reason": event.reason})
