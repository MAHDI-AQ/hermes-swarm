"""Six immutable hermes_sdk tools for planning, dispatching, submitting, integrating, and controlling swarms."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Literal

from hermes_sdk import Plugin, ToolCall, ToolError

from . import (
    swarm_config,
    swarm_delegation,
    swarm_prefix,
    swarm_resilience,
    swarm_scaling,
    swarm_store,
    swarm_workspace,
)

tools_group = Plugin()


def _resolve_workspace_root(ctx: ToolCall, explicit_root: str | None) -> Path:
    if explicit_root and explicit_root.strip():
        return Path(explicit_root.strip()).expanduser().resolve()
    try:
        cwd = ctx.session.cwd
        if cwd:
            return Path(cwd).expanduser().resolve()
    except (RuntimeError, AttributeError):
        pass
    return Path.cwd().resolve()


def _emit_safe(ctx: ToolCall, event_name: str, payload: dict[str, Any]) -> None:
    try:
        ctx.services.events.emit(event_name, payload)
    except (RuntimeError, ValueError, AttributeError):
        pass


def _tool_schemas_for_prefix() -> list[dict[str, Any]]:
    return [
        {"name": item.name, "schema": item.schema}
        for item in tools_group.tools
    ]


@tools_group.tool(
    summary="Plan a multi-agent swarm run with proportional scaling and workspace isolation.",
    emoji="🗺️",
)
def swarm_plan(
    ctx: ToolCall,
    goal: str,
    packets: list[dict[str, Any]] | None = None,
    workspace_root: str | None = None,
    workspace_mode: str | None = None,
    current_depth: int = 0,
    force_pyramid: bool = False,
) -> dict[str, Any] | ToolError:
    """Create a validated swarm execution plan, topology, workspace strategy, and work packets."""
    clean_goal = (goal or "").strip()
    if not clean_goal:
        return ToolError("goal must be a non-empty description of the mission")

    cfg = swarm_config.load_config(ctx.services)
    depth_ok, depth_msg = swarm_scaling.check_depth_guard(current_depth, cfg.max_swarm_depth)
    if not depth_ok:
        return ToolError(depth_msg, details={"code": "max_swarm_depth_exceeded", "depth": current_depth})

    raw_packets = list(packets or [])
    if not raw_packets:
        raw_packets = [{"worker_id": "w1", "role": "worker", "goal": clean_goal, "owned_paths": []}]

    budget_ok, _rem, budget_msg = swarm_scaling.check_packet_budget(
        0, len(raw_packets), cfg.max_total_packets_per_run
    )
    if not budget_ok:
        return ToolError(
            budget_msg,
            details={
                "code": "packet_circuit_breaker",
                "requested": len(raw_packets),
                "max_total_packets_per_run": cfg.max_total_packets_per_run,
            },
        )

    root_path = _resolve_workspace_root(ctx, workspace_root)
    chosen_ws_mode = (workspace_mode or cfg.workspace_mode).strip().lower()
    try:
        ws_res = swarm_workspace.resolve_workspace_mode(root_path, chosen_ws_mode)
    except swarm_workspace.WorkspaceError as exc:
        return ToolError(str(exc), details={"code": "workspace_resolution_failed"})

    # Check duplicate worker_ids and concurrent owned_paths conflicts across planned packets.
    assignments: dict[str, list[str]] = {}
    seen_worker_ids: set[str] = set()
    normalized_packets: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_packets):
        if not isinstance(item, dict):
            return ToolError(f"packets[{idx}] must be an object")
        pkt_goal = str(item.get("goal") or "").strip()
        if not pkt_goal:
            return ToolError(f"packets[{idx}].goal must be non-empty")
        wid = str(item.get("worker_id") or f"w{idx + 1}").strip()
        if wid in seen_worker_ids:
            return ToolError(
                f"Duplicate worker_id '{wid}' at packets[{idx}]; every worker in a run must have a unique worker_id.",
                details={"code": "duplicate_worker_id", "worker_id": wid},
            )
        seen_worker_ids.add(wid)
        role = str(item.get("role") or "worker").strip().lower()
        owned = [str(p) for p in (item.get("owned_paths") or []) if str(p).strip()]
        read_only = [str(p) for p in (item.get("read_only_paths") or []) if str(p).strip()]
        if owned:
            assignments[wid] = owned
        normalized_packets.append(
            {
                "worker_id": wid,
                "role": role,
                "goal": pkt_goal,
                "owned_paths": owned,
                "read_only_paths": read_only,
            }
        )

    try:
        conflicts = swarm_workspace.detect_scope_conflicts(assignments, project_root=ws_res.project_root)
    except swarm_workspace.WorkspaceError as exc:
        return ToolError(str(exc), details={"code": "invalid_owned_path"})

    scaling = swarm_scaling.compute_scaling_plan(
        max_concurrent_children=cfg.max_concurrent_children,
        requested_packets=len(normalized_packets),
        max_swarm_depth=cfg.max_swarm_depth,
        current_depth=current_depth,
        max_total_packets_per_run=cfg.max_total_packets_per_run,
        packet_timeout_s=cfg.packet_timeout_s,
        force_pyramid=force_pyramid,
    )

    prefix = swarm_prefix.assemble_static_prefix(
        swarm_prefix.STATIC_SWARM_SYSTEM_SECTION, _tool_schemas_for_prefix()
    )

    store = swarm_store.get_store(ctx.services)
    run_id = store.create_run(
        session_id=ctx.session_id,
        goal=clean_goal,
        workspace_mode=ws_res.ui_mode,
        effective_workspace_mode=ws_res.effective_mode,
        configured_workspace_mode=ws_res.configured_mode,
        project_root=str(ws_res.project_root),
        is_git_repo=ws_res.is_git_repo,
        max_concurrent_children=cfg.max_concurrent_children,
        concurrency_source=cfg.concurrency_source,
        scaling_mode=scaling.mode,
        tier_count=scaling.tier_count,
        lead_count=scaling.lead_count,
        workers_per_lead=scaling.workers_per_lead,
        depth=current_depth,
        max_swarm_depth=cfg.max_swarm_depth,
        max_total_packets=cfg.max_total_packets_per_run,
        packet_timeout_s=cfg.packet_timeout_s,
        prefix_sha256=prefix.sha256,
        budget_directive=scaling.coordinator_budget_directive,
        conflicts=[c.to_dict() for c in conflicts],
    )
    packet_ids = store.add_packets(run_id, normalized_packets)
    store.clear_armed_session(ctx.session_id)
    store.prune_old_runs(cfg.max_stored_runs)
    _emit_safe(ctx, "run.planned", {"run_id": run_id, "packets": len(packet_ids)})

    backend_state = swarm_delegation.inspect_delegation_backend(ctx.services)
    return {
        "ok": True,
        "run_id": run_id,
        "packet_ids": packet_ids,
        "scaling": scaling.to_dict(),
        "workspace": ws_res.to_dict(),
        "conflicts": [c.to_dict() for c in conflicts],
        "scope_healthy": not bool(conflicts),
        "delegation_backend": backend_state.to_dict(),
        "prefix_sha256": prefix.sha256,
        "budget_directive": scaling.coordinator_budget_directive,
    }


@tools_group.tool(
    summary="Provision isolated workspaces and build advanced-delegation-ready delegate_task payloads.",
    emoji="🚀",
)
def swarm_dispatch(
    ctx: ToolCall,
    run_id: str,
    packet_ids: list[str] | None = None,
    provision_workspaces: bool = True,
    requested_timeout_s: int | None = None,
    allow_conflicts: bool = False,
) -> dict[str, Any] | ToolError:
    """Validate budgets and circuit breaker, provision workspaces, and emit native delegate_task payloads."""
    store = swarm_store.get_store(ctx.services)
    run = store.get_run(run_id)
    if run is None:
        return ToolError(f"Unknown swarm run_id: {run_id}", details={"code": "run_not_found"})

    if run["status"] in {"stopped", "completed", "archived"}:
        return ToolError(
            f"Run {run_id} is in terminal state '{run['status']}' and cannot dispatch new packets.",
            details={"code": "run_terminal", "status": run["status"]},
        )

    cb = store.get_circuit_breaker(run_id)
    if cb["tripped"]:
        if cb["category"] == "billing_or_auth":
            return ToolError(
                f"Circuit breaker is OPEN ({cb['category']}): {cb['reason']}. "
                "Completed packets are preserved; resolve the issue or call swarm_control(action='reset_breaker').",
                details={
                    "code": "circuit_breaker_open",
                    "category": cb["category"],
                    "retry_after_s": cb["retry_after_s"],
                },
            )
        retry_until = float(cb.get("retry_after_until") or 0.0)
        now_ts = time.time()
        if retry_until > 0 and now_ts >= retry_until:
            cb["tripped"] = False
            cb["retry_after_s"] = 0.0
            cb["retry_after_until"] = 0.0
            store.save_circuit_breaker(run_id, cb)
        else:
            remaining_s = (
                round(max(0.0, retry_until - now_ts), 3)
                if retry_until > 0
                else float(cb.get("retry_after_s") or 0.0)
            )
            return ToolError(
                f"Circuit breaker is OPEN ({cb['category']}): {cb['reason']}. "
                f"Retry after {remaining_s}s or call swarm_control(action='reset_breaker').",
                details={
                    "code": "circuit_breaker_open",
                    "category": cb["category"],
                    "retry_after_s": remaining_s,
                    "retry_after_until": retry_until,
                },
            )

    if run["status"] == "paused":
        return ToolError(
            f"Run {run_id} is paused and cannot dispatch new packets. "
            "Resume via swarm_control(action='resume') or /swarm-resume first.",
            details={"code": "run_paused", "status": "paused"},
        )

    cfg = swarm_config.load_config(ctx.services)
    depth_ok, depth_msg = swarm_scaling.check_depth_guard(
        int(run["depth"]), int(run["max_swarm_depth"])
    )
    if not depth_ok:
        return ToolError(depth_msg, details={"code": "max_swarm_depth_exceeded"})

    all_packets = store.list_packets(run_id, include_manifests=False)
    selected_filter = set(packet_ids or [])
    targets = [
        pkt
        for pkt in all_packets
        if (pkt["packet_id"] in selected_filter or pkt["worker_id"] in selected_filter)
        if selected_filter
    ] if selected_filter else [pkt for pkt in all_packets if pkt["status"] == "queued"]

    if not targets:
        return ToolError("No queued or matching packets available to dispatch", details={"code": "no_packets"})

    seen_batch_wids: set[str] = set()
    for pkt in targets:
        wid = str(pkt["worker_id"])
        if wid in seen_batch_wids:
            return ToolError(
                f"Duplicate worker_id '{wid}' in dispatch batch; assign unique worker_ids per packet.",
                details={"code": "duplicate_worker_id", "worker_id": wid},
            )
        seen_batch_wids.add(wid)

    if not allow_conflicts:
        assignments = {
            pkt["worker_id"]: pkt["owned_paths"] for pkt in targets if pkt["owned_paths"]
        }
        conflicts = swarm_workspace.detect_scope_conflicts(
            assignments, project_root=Path(run["project_root"])
        )
        if conflicts:
            store.update_run_status(
                run_id,
                str(run["status"]),
                conflicts=[c.to_dict() for c in conflicts],
                scope_healthy=False,
            )
            return ToolError(
                f"Write-scope conflicts detected across {len(conflicts)} pair(s) of concurrent workers. "
                "Assign disjoint owned_paths or dispatch conflicting packets in separate waves.",
                details={"code": "scope_conflict", "conflict_count": len(conflicts)},
            )

    effective_concurrency = max(1, min(int(run["max_concurrent_children"]), int(cb["adaptive_concurrency"])))
    target_ids = {pkt["packet_id"] for pkt in targets}
    other_in_flight = sum(
        1
        for pkt in all_packets
        if pkt["status"] in {"dispatched", "running"} and pkt["packet_id"] not in target_ids
    )
    available_slots = max(0, effective_concurrency - other_in_flight)
    if available_slots == 0:
        return ToolError(
            f"Concurrency ceiling reached ({other_in_flight}/{effective_concurrency} active workers in flight); "
            "wait for active workers to submit before dispatching the next wave.",
            details={
                "code": "concurrency_ceiling_reached",
                "active_workers": other_in_flight,
                "effective_concurrency": effective_concurrency,
            },
        )
    batch = targets[:available_slots]
    deferred = [pkt["packet_id"] for pkt in targets[available_slots:]]
    timeout_s = swarm_scaling.compute_packet_timeout(
        int(run["packet_timeout_s"]), requested_timeout_s
    )

    project_root = Path(run["project_root"])
    effective_ws = str(run["effective_workspace_mode"])
    backend_state = swarm_delegation.inspect_delegation_backend(ctx.services)

    # Verify byte-level static prefix invariance on every dispatch.
    current_prefix = swarm_prefix.assemble_static_prefix(
        swarm_prefix.STATIC_SWARM_SYSTEM_SECTION, _tool_schemas_for_prefix()
    )
    prefix_ok, prefix_msg = swarm_prefix.verify_prefix_invariance(
        str(run.get("prefix_sha256") or ""), current_prefix
    )

    built_tasks: list[dict[str, Any]] = []
    leases_out: list[dict[str, Any]] = []

    for pkt in batch:
        ws_path = project_root
        branch_name = ""
        pre_manifest: dict[str, str] = {}
        if provision_workspaces:
            try:
                if effective_ws == "git_worktree":
                    lease = swarm_workspace.provision_git_worktree(
                        project_root,
                        run_id,
                        pkt["worker_id"],
                        owned_paths=pkt["owned_paths"],
                        read_only_paths=pkt["read_only_paths"],
                    )
                else:
                    non_git_mode: Literal["shared_scoped", "isolated_copy"] = (
                        "isolated_copy" if effective_ws == "isolated_copy" else "shared_scoped"
                    )
                    lease = swarm_workspace.provision_non_git_workspace(
                        project_root,
                        run_id,
                        pkt["worker_id"],
                        mode=non_git_mode,
                        owned_paths=pkt["owned_paths"],
                        read_only_paths=pkt["read_only_paths"],
                    )
                ws_path = lease.workspace_path
                branch_name = lease.branch_name
                pre_manifest = lease.pre_manifest
                leases_out.append(lease.to_dict())
            except swarm_workspace.WorkspaceError as exc:
                return ToolError(str(exc), details={"code": "workspace_provision_failed"})

        context_lines = [
            f"Run ID: {run_id}",
            f"Packet ID: {pkt['packet_id']} (worker={pkt['worker_id']}, role={pkt['role']})",
            f"Workspace Path: {ws_path}",
            f"Workspace Mode: {effective_ws}",
            f"Owned Paths: {', '.join(pkt['owned_paths']) or '(project scoped)'}",
            f"Read-Only Paths: {', '.join(pkt['read_only_paths']) or '(none)'}",
            f"Timeout Budget: {timeout_s}s",
        ]
        if effective_ws == "git_worktree":
            context_lines.append(
                f"Git Worktree Branch: {branch_name or '(isolated branch)'}. "
                f"Stage and commit your edits inside {ws_path} before calling swarm_submit "
                "so swarm_integrate can merge them cleanly."
            )
        context_lines.append(
            "When finished, call swarm_submit with status, summary, changed_files, "
            "produced_artifacts, verification, and risks_or_blockers."
        )
        raw_task = {
            "key": pkt["packet_id"],
            "role": pkt["role"],
            "goal": pkt["goal"],
            "context": "\n".join(context_lines),
        }
        use_default_fallback = bool(
            cfg.fallback_to_default_route and pkt.get("refused") and pkt.get("fallback_activated")
        )
        single_payload = swarm_delegation.build_delegate_task_payload(
            [raw_task],
            role_routes=cfg.role_routes,
            backend_state=backend_state,
            strip_routing=use_default_fallback,
        )
        built_tasks.extend(single_payload["tasks"])
        route_target = (
            ""
            if use_default_fallback
            else (swarm_delegation.resolve_role_route(pkt["role"], cfg.role_routes) or "")
        )
        store.update_packet(
            pkt["packet_id"],
            status="dispatched",
            workspace_path=str(ws_path),
            branch_name=branch_name,
            route_backend="default" if use_default_fallback else backend_state.selected,
            route_label=route_target if backend_state.advanced_delegation_active else "",
            pre_manifest=pre_manifest,
        )

    delegate_payload = {
        "tasks": built_tasks,
        "backend": backend_state.selected,
        "param_key": backend_state.param_key,
    }
    store.update_run_status(run_id, "running", prefix_invariant=prefix_ok)
    store.save_refusal_resolution(run_id, None)
    _emit_safe(ctx, "run.dispatched", {"run_id": run_id, "dispatched": len(batch)})

    return {
        "ok": True,
        "run_id": run_id,
        "dispatched_packet_ids": [p["packet_id"] for p in batch],
        "deferred_packet_ids": deferred,
        "effective_concurrency": effective_concurrency,
        "packet_timeout_s": timeout_s,
        "prefix_invariant": prefix_ok,
        "prefix_check": prefix_msg,
        "delegation_backend": backend_state.to_dict(),
        "delegate_task_payload": delegate_payload,
        "workspaces": leases_out,
    }


@tools_group.tool(
    summary="Submit a schema-validated WorkPacketResult with <=600-token parent yield compaction.",
    emoji="📦",
)
def swarm_submit(
    ctx: ToolCall,
    run_id: str,
    worker_id: str,
    status: Literal["completed", "partial", "blocked", "failed"],
    summary: str,
    changed_files: list[str] | None = None,
    produced_artifacts: list[str] | None = None,
    verification: dict[str, Any] | None = None,
    risks_or_blockers: list[str] | None = None,
    detailed_report: str = "",
    duration_ms: int = 0,
) -> dict[str, Any] | ToolError:
    """Validate and record a worker's structured WorkPacketResult and spill verbose logs to disk."""
    store = swarm_store.get_store(ctx.services)
    run = store.get_run(run_id)
    if run is None:
        return ToolError(f"Unknown swarm run_id: {run_id}", details={"code": "run_not_found"})

    pkt = store.get_packet(run_id, worker_id)
    if pkt is None:
        return ToolError(
            f"Unknown worker/packet '{worker_id}' in run '{run_id}'",
            details={"code": "packet_not_found"},
        )

    try:
        validated = swarm_prefix.validate_work_packet_result(
            {
                "status": status,
                "summary": summary,
                "changed_files": list(changed_files or []),
                "produced_artifacts": list(produced_artifacts or []),
                "verification": verification,
                "risks_or_blockers": list(risks_or_blockers or []),
            }
        )
    except ValueError as exc:
        return ToolError(str(exc), details={"code": "invalid_work_packet_result"})

    cfg = swarm_config.load_config(ctx.services)
    project_root = Path(run["project_root"])
    compact_result, tokens_saved = swarm_prefix.compact_and_spill_yield(
        validated,
        workspace_root=project_root,
        run_id=run_id,
        worker_id=pkt["worker_id"],
        detailed_report=detailed_report,
        max_parent_tokens=swarm_prefix.TARGET_PARENT_YIELD_MAX_TOKENS,
        max_stored_runs=cfg.max_stored_runs,
        keep_run_ids=(run_id,),
    )

    ws_path = Path(pkt["workspace_path"]) if pkt.get("workspace_path") else project_root
    post_manifest: dict[str, str] = {}
    out_of_scope: list[str] = []
    if ws_path.is_dir():
        post_manifest = swarm_workspace.capture_manifest(ws_path)
        if pkt.get("pre_manifest"):
            sibling_owned: list[str] = []
            if str(run["effective_workspace_mode"]) == "shared_scoped":
                for other in store.list_packets(run_id, include_manifests=False):
                    if other["packet_id"] != pkt["packet_id"] and other["status"] in {
                        "dispatched",
                        "running",
                        "completed",
                        "integrated",
                    }:
                        sibling_owned.extend(other["owned_paths"])
            diff = swarm_workspace.diff_manifests(
                pkt["pre_manifest"],
                post_manifest,
                owned_paths=pkt["owned_paths"],
                read_only_paths=pkt["read_only_paths"],
                sibling_owned_paths=sibling_owned,
            )
            out_of_scope = list(diff.out_of_scope)

    store.update_packet(
        pkt["packet_id"],
        status=compact_result.status,
        result=compact_result.to_dict(),
        post_manifest=post_manifest,
        tokens_saved=tokens_saved,
        duration_ms=max(0, int(duration_ms)),
    )
    _emit_safe(
        ctx,
        "packet.submitted",
        {
            "run_id": run_id,
            "worker_id": pkt["worker_id"],
            "status": compact_result.status,
            "tokens_saved": tokens_saved,
        },
    )

    return {
        "ok": True,
        "run_id": run_id,
        "packet_id": pkt["packet_id"],
        "worker_id": pkt["worker_id"],
        "result": compact_result.to_dict(),
        "parent_yield_tokens": compact_result.serialized_tokens(),
        "tokens_saved": tokens_saved,
        "out_of_scope_files": out_of_scope,
    }


@tools_group.tool(
    summary="Inspect live swarm run state, scaling topology, workspace health, telemetry, and circuit breaker.",
    emoji="📊",
)
def swarm_status(
    ctx: ToolCall,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Return the structured state snapshot for a swarm run or the current session's latest run."""
    store = swarm_store.get_store(ctx.services)
    return store.build_state_payload(run_id=run_id, session_id=ctx.session_id)


@tools_group.tool(
    summary="Check merge or manifest conflicts and integrate completed worker outputs cleanly.",
    emoji="🔀",
)
def swarm_integrate(
    ctx: ToolCall,
    run_id: str,
    apply: bool = False,
    cleanup_workspaces: bool = False,
    base_ref: str = "HEAD",
) -> dict[str, Any] | ToolError:
    """Run dry-run conflict checks (git merge-tree or SHA-256 manifest diff) and optionally integrate."""
    store = swarm_store.get_store(ctx.services)
    run = store.get_run(run_id)
    if run is None:
        return ToolError(f"Unknown swarm run_id: {run_id}", details={"code": "run_not_found"})

    project_root = Path(run["project_root"])
    effective_ws = str(run["effective_workspace_mode"])
    if effective_ws == "git_worktree":
        try:
            swarm_workspace._validate_git_ref(base_ref, label="base_ref")
        except swarm_workspace.WorkspaceError as exc:
            return ToolError(str(exc), details={"code": "invalid_git_ref"})

    packets = store.list_packets(run_id, include_manifests=(effective_ws != "git_worktree"))
    # Process ONLY newly completed packets (never re-process already-integrated packets on Wave 2+).
    completed = [p for p in packets if p["status"] == "completed"]

    reports: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []

    for pkt in completed:
        packet_integrated = False
        if effective_ws == "git_worktree" and pkt.get("branch_name"):
            ws_str = str(pkt.get("workspace_path") or "")
            auto_committed = False
            if ws_str and Path(ws_str).is_dir():
                committed_ok, auto_committed, commit_msg = swarm_workspace.ensure_worktree_committed(
                    Path(ws_str), worker_id=str(pkt["worker_id"])
                )
                if not committed_ok:
                    conflicts.append(
                        {
                            "worker_id": pkt["worker_id"],
                            "branch": pkt["branch_name"],
                            "summary": f"Failed to auto-commit worktree: {commit_msg}",
                        }
                    )
                    reports.append(
                        {
                            "packet_id": pkt["packet_id"],
                            "worker_id": pkt["worker_id"],
                            "mode": "git_worktree",
                            "branch": pkt["branch_name"],
                            "clean": False,
                            "summary": f"Failed to auto-commit worktree: {commit_msg}",
                        }
                    )
                    continue

            try:
                scope_ok, scope_violations, scope_msg = swarm_workspace.check_git_branch_scope(
                    project_root,
                    base_ref,
                    str(pkt["branch_name"]),
                    owned_paths=pkt["owned_paths"],
                    read_only_paths=pkt["read_only_paths"],
                )
            except swarm_workspace.WorkspaceError as exc:
                return ToolError(str(exc), details={"code": "invalid_git_ref"})

            if not scope_ok:
                conflicts.append(
                    {
                        "worker_id": pkt["worker_id"],
                        "branch": pkt["branch_name"],
                        "out_of_scope": scope_violations,
                        "summary": scope_msg,
                    }
                )
                reports.append(
                    {
                        "packet_id": pkt["packet_id"],
                        "worker_id": pkt["worker_id"],
                        "mode": "git_worktree",
                        "branch": pkt["branch_name"],
                        "auto_committed": auto_committed,
                        "clean": False,
                        "out_of_scope": scope_violations,
                        "summary": scope_msg,
                    }
                )
                continue

            try:
                check = swarm_workspace.check_merge_conflicts_dry_run(
                    project_root, base_ref, str(pkt["branch_name"])
                )
            except swarm_workspace.WorkspaceError as exc:
                return ToolError(str(exc), details={"code": "invalid_git_ref"})

            entry: dict[str, Any] = {
                "packet_id": pkt["packet_id"],
                "worker_id": pkt["worker_id"],
                "mode": "git_worktree",
                "branch": pkt["branch_name"],
                "auto_committed": auto_committed,
                "out_of_scope": [],
                **check.to_dict(),
            }
            if not check.clean:
                conflicts.append(
                    {
                        "worker_id": pkt["worker_id"],
                        "branch": pkt["branch_name"],
                        "files": list(check.conflicting_files),
                        "summary": check.summary,
                    }
                )
            elif apply:
                merged_ok, merge_msg = swarm_workspace.merge_worktree_branch(
                    project_root, str(pkt["branch_name"])
                )
                entry["merged"] = merged_ok
                if not merged_ok:
                    entry["merge_error"] = merge_msg
                    conflicts.append(
                        {"worker_id": pkt["worker_id"], "branch": pkt["branch_name"], "summary": merge_msg}
                    )
                else:
                    store.update_packet(pkt["packet_id"], status="integrated")
                    packet_integrated = True
            if cleanup_workspaces and apply and packet_integrated and ws_str:
                swarm_workspace.cleanup_git_worktree(
                    project_root,
                    Path(ws_str),
                    branch_name=str(pkt["branch_name"]),
                )
            reports.append(entry)
        else:
            ws_path = Path(pkt["workspace_path"]) if pkt.get("workspace_path") else project_root
            lease = swarm_workspace.WorkspaceLease(
                mode="isolated_copy" if effective_ws == "isolated_copy" else "shared_scoped",
                run_id=run_id,
                worker_id=pkt["worker_id"],
                workspace_path=ws_path,
                owned_paths=tuple(pkt["owned_paths"]),
                read_only_paths=tuple(pkt["read_only_paths"]),
                pre_manifest=dict(pkt.get("pre_manifest") or {}),
            )
            sibling_owned: list[str] = []
            if lease.mode == "shared_scoped":
                for other in packets:
                    if other["packet_id"] != pkt["packet_id"] and other["status"] in {
                        "dispatched",
                        "running",
                        "completed",
                        "integrated",
                    }:
                        sibling_owned.extend(other["owned_paths"])
            res = swarm_workspace.integrate_non_git_copy(
                project_root,
                lease,
                apply=apply,
                sibling_owned_paths=sibling_owned,
            )
            entry = {
                "packet_id": pkt["packet_id"],
                "worker_id": pkt["worker_id"],
                "mode": lease.mode,
                "clean": res["clean"],
                "applied": res["applied"],
                "drift_conflicts": res["drift_conflicts"],
                "out_of_scope": res["out_of_scope"],
                "diff": res["diff"],
            }
            if not res["clean"]:
                conflicts.append(
                    {
                        "worker_id": pkt["worker_id"],
                        "drift_conflicts": res["drift_conflicts"],
                        "out_of_scope": res["out_of_scope"],
                    }
                )
            elif apply:
                store.update_packet(pkt["packet_id"], status="integrated")
                packet_integrated = True
            if (
                cleanup_workspaces
                and apply
                and packet_integrated
                and lease.mode == "isolated_copy"
                and ws_path.exists()
            ):
                swarm_resilience.safe_remove_tree(
                    ws_path, boundary=project_root / ".swarm" / "workspaces"
                )
                try:
                    parent = ws_path.parent
                    if parent.is_dir() and not any(parent.iterdir()):
                        parent.rmdir()
                except OSError:
                    pass
            reports.append(entry)

    all_clean = not bool(conflicts)
    updated_packets = store.list_packets(run_id, include_manifests=False)
    all_integrated = bool(updated_packets) and all(
        p["status"] == "integrated" for p in updated_packets
    )
    next_status = "completed" if (apply and all_clean and all_integrated) else str(run["status"])
    store.update_run_status(
        run_id,
        next_status,
        conflicts=conflicts,
        scope_healthy=all_clean,
    )
    _emit_safe(ctx, "run.integrated", {"run_id": run_id, "clean": all_clean, "applied": apply})

    return {
        "ok": True,
        "run_id": run_id,
        "applied": apply,
        "clean": all_clean,
        "status": next_status,
        "conflicts": conflicts,
        "reports": reports,
    }


@tools_group.tool(
    summary="Pause, resume, stop, reset circuit breaker, or clean up workspaces for a swarm run.",
    emoji="🎛️",
)
def swarm_control(
    ctx: ToolCall,
    action: Literal["pause", "resume", "stop", "reset_breaker", "cleanup"],
    run_id: str | None = None,
    reason: str = "",
) -> dict[str, Any] | ToolError:
    """Control lifecycle transitions for a swarm run while preserving completed worker packets."""
    store = swarm_store.get_store(ctx.services)
    run = store.get_run(run_id) if run_id else store.get_latest_run(ctx.session_id)
    if run is None:
        return ToolError("No swarm run found to control", details={"code": "run_not_found"})

    rid = str(run["run_id"])
    cb = store.get_circuit_breaker(rid)
    cfg = swarm_config.load_config(ctx.services)

    if action == "pause":
        store.update_run_status(rid, "paused")
        _emit_safe(ctx, "control.paused", {"run_id": rid, "reason": reason})
        return {"ok": True, "run_id": rid, "action": action, "status": "paused", "reason": reason}

    if action == "resume":
        if cb["tripped"] and cb["category"] == "billing_or_auth":
            return ToolError(
                "Cannot resume while billing/auth circuit breaker is OPEN. "
                "Resolve credentials/credits and run swarm_control(action='reset_breaker') first.",
                details={"code": "circuit_breaker_open"},
            )
        if run["status"] == "stopped":
            return ToolError(
                f"Run {rid} was stopped and cannot be resumed; start a new run via swarm_plan.",
                details={"code": "run_stopped"},
            )
        store.update_run_status(rid, "running")
        _emit_safe(ctx, "control.resumed", {"run_id": rid})
        return {"ok": True, "run_id": rid, "action": action, "status": "running"}

    if action == "stop":
        store.update_run_status(rid, "stopped")
        completed_count = sum(
            1
            for p in store.list_packets(rid, include_manifests=False)
            if p["status"] in {"completed", "integrated"}
        )
        _emit_safe(ctx, "control.stopped", {"run_id": rid, "preserved_completed": completed_count})
        return {
            "ok": True,
            "run_id": rid,
            "action": action,
            "status": "stopped",
            "preserved_completed_packets": completed_count,
            "reason": reason,
        }

    if action == "reset_breaker":
        breaker = swarm_resilience.CircuitBreakerState(
            max_concurrency=int(run["max_concurrent_children"]),
            adaptive_concurrency=int(run["max_concurrent_children"]),
        )
        reset_state = breaker.reset()
        store.save_circuit_breaker(rid, reset_state)
        _emit_safe(ctx, "circuit_breaker.reset", {"run_id": rid})
        return {"ok": True, "run_id": rid, "action": action, "circuit_breaker": reset_state}

    if action == "cleanup":
        project_root = Path(run["project_root"])
        cleaned_wt = 0
        for pkt in store.list_packets(rid, include_manifests=False):
            ws_str = str(pkt.get("workspace_path") or "")
            branch_str = str(pkt.get("branch_name") or "")
            if not ws_str and not branch_str:
                continue
            ws_path = Path(ws_str) if ws_str else (project_root / ".swarm" / "worktrees" / rid / pkt["worker_id"])
            if run["effective_workspace_mode"] == "git_worktree" and (ws_path.exists() or branch_str):
                if swarm_workspace.cleanup_git_worktree(
                    project_root, ws_path, branch_name=branch_str
                ):
                    cleaned_wt += 1
            elif run["effective_workspace_mode"] == "isolated_copy" and ws_path.exists():
                if swarm_resilience.safe_remove_tree(
                    ws_path, boundary=project_root / ".swarm" / "workspaces"
                ):
                    cleaned_wt += 1
        gc_removed = swarm_resilience.cleanup_stale_run_directories(
            project_root,
            max_stored_runs=cfg.max_stored_runs,
            active_run_ids=(rid,) if run["status"] == "running" else (),
        )
        return {
            "ok": True,
            "run_id": rid,
            "action": action,
            "cleaned_workspaces": cleaned_wt,
            "gc_removed": gc_removed,
            "timestamp": time.time(),
        }

    return ToolError(f"Unsupported control action: {action}")
