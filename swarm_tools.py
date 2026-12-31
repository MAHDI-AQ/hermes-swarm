"""Six immutable hermes_sdk tools for planning, dispatching, submitting, integrating, and controlling swarms."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from hermes_sdk import Plugin, ToolCall, ToolError

from . import (
    swarm_config,
    swarm_coupling,
    swarm_dag,
    swarm_delegation,
    swarm_oracles,
    swarm_outbox,
    swarm_prefix,
    swarm_resilience,
    swarm_retro,
    swarm_scaling,
    swarm_store,
    swarm_verify,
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


def _emit_safe(
    ctx: ToolCall,
    event_name: str,
    payload: dict[str, Any],
    *,
    session_id: str | None = None,
) -> None:
    try:
        out = dict(payload)
        if not out.get("session_id"):
            sid = str(session_id or "").strip()
            if not sid:
                try:
                    sid = str(getattr(ctx, "session_id", "") or "").strip()
                except (RuntimeError, AttributeError):
                    sid = ""
            if sid:
                out["session_id"] = sid
        ctx.services.events.emit(event_name, out)
    except (RuntimeError, ValueError, AttributeError):
        pass


def _tool_schemas_for_prefix() -> list[dict[str, Any]]:
    return [
        {"name": item.name, "schema": item.schema}
        for item in tools_group.tools
    ]


def _atomic_write_text(path: Path, content: str) -> None:
    """Atomically write UTF-8 text via sibling temp file + fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _breaker_from_row(
    max_concurrency: int, cb_row: Mapping[str, Any]
) -> swarm_resilience.CircuitBreakerState:
    raw_adaptive = cb_row.get("adaptive_concurrency")
    return swarm_resilience.CircuitBreakerState(
        max_concurrency=max_concurrency,
        adaptive_concurrency=int(max_concurrency if raw_adaptive is None else raw_adaptive),
        tripped=bool(cb_row.get("tripped")),
        category=cb_row.get("category") or "none",  # type: ignore[arg-type]
        reason=str(cb_row.get("reason") or ""),
        retry_after_s=float(cb_row.get("retry_after_s") or 0.0),
        retry_after_until=float(cb_row.get("retry_after_until") or 0.0),
        consecutive_failures=int(cb_row.get("consecutive_failures") or 0),
        consecutive_successes=int(cb_row.get("consecutive_successes") or 0),
        preserved_completed_packets=int(cb_row.get("preserved_completed_packets") or 0),
        updated_at=float(cb_row.get("updated_at") or 0.0),
    )


def _git_branch_exists(repo_root: Path, branch_name: str) -> bool | None:
    """Return True if refs/heads/<branch> exists, False if confirmed deleted, None on error."""
    if not branch_name:
        return None
    try:
        safe_branch = swarm_workspace._validate_git_ref(branch_name, label="branch_name")
        kwargs: dict[str, Any] = {
            "cwd": str(repo_root),
            "env": swarm_workspace._clean_git_env(),
            "stdin": subprocess.DEVNULL,
            "capture_output": True,
            "timeout": 10,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["git", "show-ref", "--verify", "--quiet", f"refs/heads/{safe_branch}"],
            **kwargs,
        )
        if proc.returncode == 0:
            return True
        if proc.returncode == 1:
            return False
        return None
    except (swarm_workspace.WorkspaceError, OSError, subprocess.SubprocessError):
        return None


def _cleanup_remote_artifacts(
    store: swarm_store.SwarmStore,
    run_id: str,
    *,
    max_stored_runs: int,
    active_run_ids: tuple[str, ...],
) -> dict[str, list[str]]:
    """Remove remote_artifacts for run_id (if not active) and prune stale remote artifact dirs."""
    removed: dict[str, list[str]] = {"artifacts": [], "workspaces": [], "backups": []}
    remote_base = store.db_path.parent / "remote_artifacts"
    if not remote_base.exists():
        return removed
    if run_id not in active_run_ids:
        safe_run = swarm_prefix._safe_slug(run_id, "run")
        run_art_dir = remote_base / ".swarm" / "artifacts" / safe_run
        if run_art_dir.exists() and not run_art_dir.is_symlink():
            if swarm_resilience.safe_remove_tree(
                run_art_dir, boundary=remote_base / ".swarm" / "artifacts"
            ):
                removed["artifacts"].append(safe_run)
    pruned = swarm_resilience.cleanup_stale_run_directories(
        remote_base,
        max_stored_runs=max_stored_runs,
        active_run_ids=active_run_ids,
    )
    for bucket in ("artifacts", "workspaces", "backups"):
        removed[bucket].extend(pruned.get(bucket, ()))
    return removed


def _rollback_provisioned_workspaces(
    project_root: Path,
    effective_ws: str,
    provisioned: list[swarm_workspace.WorkspaceLease],
) -> None:
    """Best-effort rollback of newly created wave workspaces on partial provision failure."""
    for lease in reversed(provisioned):
        try:
            if effective_ws == "git_worktree":
                swarm_workspace.cleanup_git_worktree(
                    project_root, lease.workspace_path, branch_name=lease.branch_name
                )
            elif effective_ws == "isolated_copy" and lease.workspace_path.exists():
                swarm_resilience.safe_remove_tree(
                    lease.workspace_path, boundary=project_root / ".swarm" / "workspaces"
                )
        except OSError:
            pass


_REDISPATCHABLE_STATUSES: frozenset[str] = frozenset({"queued", "failed", "refused"})
_SATISFIED_DEP_STATUSES: frozenset[str] = frozenset({"completed", "integrated"})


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
    pattern: str = "custom",
    parent_run_id: str | None = None,
    requirements: list[str] | None = None,
    posture: str | None = None,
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

    try:
        expanded_packets = swarm_dag.expand_pattern(raw_packets, pattern=pattern)
    except swarm_dag.DagError as exc:
        return ToolError(str(exc), details={"code": "invalid_dag"})

    budget_ok, _rem, budget_msg = swarm_scaling.check_packet_budget(
        0, len(expanded_packets), cfg.max_total_packets_per_run
    )
    if not budget_ok:
        return ToolError(
            budget_msg,
            details={
                "code": "packet_circuit_breaker",
                "requested": len(expanded_packets),
                "max_total_packets_per_run": cfg.max_total_packets_per_run,
            },
        )

    root_path = _resolve_workspace_root(ctx, workspace_root)
    chosen_ws_mode = (workspace_mode or cfg.workspace_mode).strip().lower()
    try:
        chosen_posture = swarm_verify.normalize_posture(posture)
    except ValueError as exc:
        return ToolError(str(exc), details={"code": "invalid_posture"})
    try:
        ws_res = swarm_workspace.resolve_workspace_mode(
            root_path, chosen_ws_mode, terminal_backend=cfg.terminal_backend
        )
    except swarm_workspace.WorkspaceError as exc:
        return ToolError(str(exc), details={"code": "workspace_resolution_failed"})

    detected_checks = (
        swarm_verify.preflight_toolchain(ws_res.project_root)
        if ws_res.effective_mode != "remote_scoped"
        else []
    )

    # Check duplicate worker_ids and normalize packet descriptors.
    seen_worker_ids: set[str] = set()
    normalized_packets: list[dict[str, Any]] = []
    for idx, item in enumerate(expanded_packets):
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
        depends_on = [str(d).strip() for d in (item.get("depends_on") or []) if str(d).strip()]
        raw_kind = str(item.get("packet_kind") or "").strip().lower()
        if not raw_kind:
            raw_kind = "verifier" if role in {"verifier", "critic"} else "work"
        if raw_kind not in {"work", "verifier", "refinery"}:
            return ToolError(
                f"Invalid packet_kind {raw_kind!r} at packets[{idx}]; expected work, verifier, or refinery.",
                details={"code": "invalid_packet_kind"},
            )
        pkt_entry: dict[str, Any] = {
            "packet_id": str(item.get("packet_id") or "").strip() or None,
            "worker_id": wid,
            "role": role,
            "goal": pkt_goal,
            "owned_paths": owned,
            "read_only_paths": read_only,
            "depends_on": depends_on,
            "packet_kind": raw_kind,
            "acceptance_criteria": item.get("acceptance_criteria"),
            "verify_cmd": item.get("verify_cmd"),
        }
        pkt_entry["rubric"] = swarm_verify.freeze_packet_rubric(pkt_entry, detected_checks)
        normalized_packets.append(pkt_entry)

    try:
        waves_by_wid, ancestors_by_wid = swarm_dag.validate_and_compute_waves(normalized_packets)
    except swarm_dag.DagError as exc:
        return ToolError(str(exc), details={"code": "invalid_dag"})

    for pkt in normalized_packets:
        pkt["wave"] = waves_by_wid[pkt["worker_id"]]
    wave_count = (max(waves_by_wid.values()) + 1) if waves_by_wid else 1

    try:
        conflicts = swarm_dag.detect_concurrent_scope_conflicts(
            normalized_packets, ancestors_by_wid, project_root=ws_res.project_root
        )
    except swarm_workspace.WorkspaceError as exc:
        return ToolError(str(exc), details={"code": "invalid_owned_path"})

    coupling_warnings: list[dict[str, Any]] = []
    if ws_res.effective_mode != "remote_scoped" and len(normalized_packets) > 1:
        coupling = swarm_coupling.analyze_import_coupling(ws_res.project_root)
        coupling_warnings = swarm_coupling.cross_worker_warnings(
            normalized_packets, coupling["edges"], ancestors=ancestors_by_wid
        )

    scaling = swarm_scaling.compute_scaling_plan(
        max_concurrent_children=cfg.max_concurrent_children,
        requested_packets=len(normalized_packets),
        max_swarm_depth=cfg.max_swarm_depth,
        current_depth=current_depth,
        max_total_packets_per_run=cfg.max_total_packets_per_run,
        packet_timeout_s=cfg.packet_timeout_s,
        force_pyramid=force_pyramid,
        packet_kinds=[str(p.get("packet_kind") or "work") for p in normalized_packets],
        plan_wave_count=wave_count,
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
        parent_run_id=str(parent_run_id or ""),
        requirements=requirements,
        services=ctx.services,
        posture=chosen_posture,
        detected_checks=detected_checks,
    )
    packet_ids = store.add_packets(run_id, normalized_packets)
    store.clear_armed_session(ctx.session_id)
    try:
        sess_key = str(getattr(ctx.session, "key", "") or "").strip()
    except RuntimeError:
        sess_key = ""
    if sess_key and sess_key != ctx.session_id:
        store.clear_armed_session(sess_key)
    store.prune_old_runs(cfg.max_stored_runs)
    _emit_safe(
        ctx,
        "run.planned",
        {"run_id": run_id, "packets": len(packet_ids)},
        session_id=str(ctx.session_id or ""),
    )

    backend_state = swarm_delegation.inspect_delegation_backend(ctx.services)
    return {
        "ok": True,
        "run_id": run_id,
        "packet_ids": packet_ids,
        "waves": wave_count,
        "posture": chosen_posture,
        "detected_checks": detected_checks,
        "coupling_warnings": coupling_warnings,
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
    breaker = _breaker_from_row(int(run["max_concurrent_children"]), cb)
    blocked, remaining_s = breaker.is_blocking()
    if blocked:
        if breaker.category == "billing_or_auth":
            return ToolError(
                f"Circuit breaker is OPEN ({breaker.category}): {breaker.reason}. "
                "Completed packets are preserved; resolve the issue or call swarm_control(action='reset_breaker').",
                details={
                    "code": "circuit_breaker_open",
                    "category": breaker.category,
                    "retry_after_s": breaker.retry_after_s,
                },
            )
        return ToolError(
            f"Circuit breaker is OPEN ({breaker.category}): {breaker.reason}. "
            f"Retry after {remaining_s}s or call swarm_control(action='reset_breaker').",
            details={
                "code": "circuit_breaker_open",
                "category": breaker.category,
                "retry_after_s": remaining_s,
                "retry_after_until": breaker.retry_after_until,
            },
        )
    if cb["tripped"] and cb["category"] != "billing_or_auth":
        def _clear_expired_transient(cur_cb: dict[str, Any]) -> dict[str, Any]:
            # Re-check under BEGIN IMMEDIATE so an interleaved 402/billing trip is never overwritten.
            if cur_cb.get("category") == "billing_or_auth":
                return cur_cb
            cur_breaker = _breaker_from_row(int(run["max_concurrent_children"]), cur_cb)
            still_blocked, _ = cur_breaker.is_blocking()
            if cur_cb.get("tripped") and not still_blocked:
                cur_cb["tripped"] = False
                cur_cb["retry_after_s"] = 0.0
                cur_cb["retry_after_until"] = 0.0
            return cur_cb

        cb = store.mutate_circuit_breaker(run_id, _clear_expired_transient, services=ctx.services)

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

    # Reclaim stale 'running' packets past cfg.packet_timeout_s so restarts never deadlock slots.
    store.reclaim_stale_running_packets(run_id, timeout_s=cfg.packet_timeout_s)

    all_packets = store.list_packets(run_id, include_manifests=False)
    by_key: dict[str, dict[str, Any]] = {}
    for item in all_packets:
        by_key[str(item["packet_id"])] = item
        by_key[str(item["worker_id"])] = item

    selected_filter = set(packet_ids or [])
    if selected_filter:
        unknown_ids = sorted(k for k in selected_filter if k not in by_key)
        if unknown_ids:
            return ToolError(
                f"Unknown packet_id(s) for run {run_id}: {', '.join(unknown_ids)}",
                details={"code": "packet_not_found", "unknown_ids": unknown_ids},
            )
        targets = [
            pkt
            for pkt in all_packets
            if (pkt["packet_id"] in selected_filter or pkt["worker_id"] in selected_filter)
        ]
        if not targets:
            return ToolError("No queued or matching packets available to dispatch", details={"code": "no_packets"})
        invalid_status = [
            f"{pkt['worker_id']}={pkt['status']}"
            for pkt in targets
            if str(pkt.get("status") or "") not in _REDISPATCHABLE_STATUSES
        ]
        if invalid_status:
            return ToolError(
                f"Cannot dispatch packet(s) in disallowed status ({', '.join(invalid_status)}); "
                f"allowed statuses are {sorted(_REDISPATCHABLE_STATUSES)}.",
                details={"code": "invalid_packet_status", "packets": invalid_status},
            )
        for pkt in targets:
            deps = [str(d) for d in (pkt.get("depends_on") or ()) if str(d).strip()]
            unsatisfied = [
                d
                for d in deps
                if d not in by_key or str(by_key[d].get("status") or "") not in _SATISFIED_DEP_STATUSES
            ]
            if unsatisfied:
                return ToolError(
                    f"Cannot dispatch '{pkt['worker_id']}': upstream DAG dependencies not satisfied ({', '.join(unsatisfied)}).",
                    details={"code": "dag_blocked", "worker_id": pkt["worker_id"], "unsatisfied": unsatisfied},
                )
    else:
        targets, blocked_dag = swarm_dag.select_ready_frontier(all_packets)
        if not targets:
            if blocked_dag:
                waiting = ", ".join(str(p["worker_id"]) for p in blocked_dag[:8])
                return ToolError(
                    f"No ready packets in frontier; {len(blocked_dag)} packet(s) are waiting on upstream DAG dependencies ({waiting}).",
                    details={"code": "dag_blocked", "blocked_count": len(blocked_dag)},
                )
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
                services=ctx.services,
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

    # Phase A: Validate and provision ALL wave workspaces BEFORE committing any status='dispatched'.
    built_tasks: list[dict[str, Any]] = []
    leases_out: list[dict[str, Any]] = []
    provisioned_leases: list[swarm_workspace.WorkspaceLease] = []
    pending_commits: list[dict[str, Any]] = []
    all_packets_with_results = (
        store.list_packets(run_id, include_manifests=True)
        if any(pkt.get("depends_on") for pkt in batch)
        else ()
    )

    try:
        for pkt in batch:
            ws_path = project_root
            branch_name = ""
            pre_manifest: dict[str, str] = {}
            pkt_kind = str(pkt.get("packet_kind") or "work").strip().lower()
            upstream_pkts: list[dict[str, Any]] = []
            if pkt.get("depends_on"):
                dep_source = all_packets_with_results or all_packets
                dep_keys = {str(d) for d in pkt["depends_on"]}
                upstream_pkts = [
                    item
                    for item in dep_source
                    if item["packet_id"] in dep_keys or item["worker_id"] in dep_keys
                ]

            if (
                provision_workspaces
                and effective_ws in {"git_worktree", "isolated_copy"}
                and pkt_kind == "work"
            ):
                unintegrated = [
                    str(u["worker_id"])
                    for u in upstream_pkts
                    if str(u.get("packet_kind") or "work") != "verifier"
                    and u.get("status") == "completed"
                ]
                if unintegrated:
                    _rollback_provisioned_workspaces(project_root, effective_ws, provisioned_leases)
                    return ToolError(
                        f"Cannot dispatch '{pkt['worker_id']}' yet: upstream packet(s) "
                        f"({', '.join(unintegrated)}) are 'completed' but not yet 'integrated'. "
                        "Call swarm_integrate(apply=True) before provisioning the next wave's isolated workspaces.",
                        details={"code": "upstream_not_integrated", "upstream_workers": unintegrated},
                    )

            if provision_workspaces:
                if effective_ws == "git_worktree":
                    wt_base_ref = "HEAD"
                    if pkt_kind == "verifier" and upstream_pkts:
                        up_branches = [
                            str(up["branch_name"])
                            for up in upstream_pkts
                            if up.get("branch_name")
                        ]
                        if len(up_branches) > 1:
                            # A multi-builder verifier is dispatchable once EVERY upstream
                            # builder is 'integrated': swarm_integrate then lands all branches
                            # in the project tree, so provision the verifier against the merged
                            # tree at HEAD instead of refusing it forever.
                            up_integrated = all(
                                str(u.get("status") or "") == "integrated"
                                for u in upstream_pkts
                            )
                            if not up_integrated:
                                _rollback_provisioned_workspaces(project_root, effective_ws, provisioned_leases)
                                return ToolError(
                                    f"Verifier packet '{pkt['worker_id']}' depends on {len(up_branches)} builder branches "
                                    f"({', '.join(up_branches)}). In git_worktree mode a verifier inspects a single branch; "
                                    "integrate upstream branches first or split into one verifier per builder packet.",
                                    details={
                                        "code": "multi_builder_verifier_unsupported",
                                        "upstream_branches": up_branches,
                                    },
                                )
                            # wt_base_ref stays "HEAD": verify the merged project tree.
                        else:
                            for up in upstream_pkts:
                                up_ws = str(up.get("workspace_path") or "")
                                if up_ws and Path(up_ws).is_dir():
                                    swarm_workspace.ensure_worktree_committed(
                                        Path(up_ws), worker_id=str(up["worker_id"])
                                    )
                            if up_branches:
                                wt_base_ref = up_branches[0]
                    lease = swarm_workspace.provision_git_worktree(
                        project_root,
                        run_id,
                        pkt["worker_id"],
                        base_ref=wt_base_ref,
                        owned_paths=pkt["owned_paths"],
                        read_only_paths=pkt["read_only_paths"],
                    )
                    if pkt_kind == "refinery":
                        safe_run = swarm_prefix._safe_slug(run_id, "run")
                        src_art_dir = project_root / ".swarm" / "artifacts" / safe_run
                        if src_art_dir.is_dir():
                            dst_art_dir = lease.workspace_path / ".swarm" / "artifacts" / safe_run
                            for patch_file in src_art_dir.glob("conflict-*.patch"):
                                dst_art_dir.mkdir(parents=True, exist_ok=True)
                                shutil.copy2(patch_file, dst_art_dir / patch_file.name)
                elif effective_ws == "remote_scoped":
                    lease = swarm_workspace.provision_remote_scoped_workspace(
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
                    if non_git_mode == "shared_scoped" and pkt.get("owned_paths"):
                        swarm_workspace.backup_non_git_files(
                            project_root, run_id, pkt["owned_paths"]
                        )
                    lease = swarm_workspace.provision_non_git_workspace(
                        project_root,
                        run_id,
                        pkt["worker_id"],
                        mode=non_git_mode,
                        owned_paths=pkt["owned_paths"],
                        read_only_paths=pkt["read_only_paths"],
                    )
                provisioned_leases.append(lease)
                ws_path = lease.workspace_path
                branch_name = lease.branch_name
                pre_manifest = lease.pre_manifest
                leases_out.append(lease.to_dict())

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
            if effective_ws in {"git_worktree", "isolated_copy"} and ws_path:
                context_lines.append(
                    f"Write Policy: Always pass absolute paths inside {ws_path} to file-write/patch "
                    "tools (relative write paths are blocked in isolated workspaces)."
                )
            landmines = (
                swarm_retro.read_landmines_context(project_root, services=ctx.services)
                if effective_ws != "remote_scoped"
                else ""
            )
            if landmines and pkt_kind != "verifier":
                context_lines.append(landmines)

            if pkt_kind == "verifier" and upstream_pkts:
                diff_parts: list[str] = []
                if effective_ws == "git_worktree":
                    for up in upstream_pkts:
                        if up.get("branch_name"):
                            stat = swarm_workspace.get_git_branch_diff_summary(
                                project_root, "HEAD", str(up["branch_name"])
                            )
                            if stat:
                                diff_parts.append(f"[{up['worker_id']}]\n{stat}")
                context_lines.append(
                    swarm_verify.build_blinded_verifier_context(
                        pkt, upstream_pkts, diff_summary="\n".join(diff_parts)
                    )
                )
            else:
                upstream_digest = (
                    swarm_dag.build_upstream_digests(pkt, all_packets_with_results)
                    if pkt.get("depends_on") and all_packets_with_results
                    else ""
                )
                if upstream_digest:
                    context_lines.append(upstream_digest)
            context_lines.append(
                "When finished, call swarm_submit with status, summary, changed_files, "
                "produced_artifacts, verification, and risks_or_blockers. "
                "If swarm_submit is deferred by tool_search, call tool_describe(['swarm_submit']) "
                "and invoke it via tool_call."
            )
            raw_task = {
                "role": pkt["role"],
                "goal": f"[pkt:{pkt['packet_id']}] {pkt['goal']}",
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
            is_redispatch = str(pkt.get("status") or "") in {"failed", "refused"}
            commit_fields: dict[str, Any] = {
                "status": "dispatched",
                "workspace_path": str(ws_path),
                "branch_name": branch_name,
                "route_backend": "default" if use_default_fallback else backend_state.selected,
                "route_label": route_target if backend_state.advanced_delegation_active else "",
                "pre_manifest": pre_manifest,
                "started_at": time.time() if is_redispatch else (float(pkt.get("started_at") or 0.0) or time.time()),
            }
            if is_redispatch:
                commit_fields["refused"] = False
                commit_fields["error"] = ""
                commit_fields["finished_at"] = 0.0
                commit_fields["verify_verdict"] = None
                if use_default_fallback:
                    commit_fields["fallback_activated"] = True
            pending_commits.append({"packet_id": pkt["packet_id"], "fields": commit_fields})
    except (swarm_workspace.WorkspaceError, ValueError, OSError) as exc:
        _rollback_provisioned_workspaces(project_root, effective_ws, provisioned_leases)
        return ToolError(str(exc), details={"code": "workspace_provision_failed"})

    # Phase B: Commit all validated/provisioned packets together.
    for item in pending_commits:
        store.update_packet(item["packet_id"], **item["fields"])

    delegate_payload = {
        "tasks": built_tasks,
        "backend": backend_state.selected,
        "param_key": backend_state.param_key,
    }
    store.update_run_status(run_id, "running", prefix_invariant=prefix_ok)
    store.save_refusal_resolution(run_id, None)
    _emit_safe(
        ctx,
        "run.dispatched",
        {"run_id": run_id, "dispatched": len(batch)},
        session_id=str(run.get("session_id") or ""),
    )

    return {
        "ok": True,
        "run_id": run_id,
        "dispatched_packet_ids": [p["packet_id"] for p in batch],
        "deferred_packet_ids": deferred,
        "effective_concurrency": effective_concurrency,
        "packet_timeout_s": timeout_s,
        "requested_timeout_s": requested_timeout_s,
        "timeout_clamped": (
            requested_timeout_s is not None and timeout_s != int(requested_timeout_s)
        ),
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
    fulfilled_criteria: list[str] | None = None,
    failed_criteria: list[str] | None = None,
    visual_checks: dict[str, Any] | None = None,
    outbox_actions: list[dict[str, Any]] | None = None,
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
    effective_ws = str(run["effective_workspace_mode"])
    artifact_root = (
        store.db_path.parent / "remote_artifacts"
        if effective_ws == "remote_scoped"
        else project_root
    )
    compact_result, tokens_saved = swarm_prefix.compact_and_spill_yield(
        validated,
        workspace_root=artifact_root,
        run_id=run_id,
        worker_id=pkt["worker_id"],
        detailed_report=detailed_report,
        max_parent_tokens=swarm_prefix.TARGET_PARENT_YIELD_MAX_TOKENS,
        max_stored_runs=cfg.max_stored_runs,
        keep_run_ids=(run_id,),
        services=ctx.services,
    )

    ws_path = Path(pkt["workspace_path"]) if pkt.get("workspace_path") else project_root
    workspace_provisioned = bool(pkt.get("workspace_path")) and effective_ws != "remote_scoped"
    post_manifest: dict[str, str] = {}
    out_of_scope: list[str] = []
    deleted_files: list[str] = []
    actual_changed: list[str] = list(validated.changed_files)
    if workspace_provisioned and ws_path.is_dir():
        pre_m = pkt.get("pre_manifest") or {}
        if effective_ws == "git_worktree" and isinstance(pre_m, dict) and pre_m.get("__git_base_sha__"):
            try:
                actual_changed, deleted_files, out_of_scope = swarm_workspace.inspect_git_worktree_changes(
                    ws_path,
                    str(pre_m["__git_base_sha__"]),
                    owned_paths=pkt["owned_paths"],
                    read_only_paths=pkt["read_only_paths"],
                )
            except (swarm_workspace.WorkspaceError, RuntimeError, OSError) as exc:
                return ToolError(
                    f"Failed to inspect git worktree changes: {swarm_resilience.redact_secrets(str(exc), services=ctx.services)}",
                    details={"code": "git_inspect_failed"},
                )
            post_manifest = {"__git_base_sha__": str(pre_m["__git_base_sha__"])}
        else:
            post_manifest = swarm_workspace.capture_manifest(ws_path)
            sibling_owned: list[str] = []
            if effective_ws == "shared_scoped":
                for other in store.list_packets(run_id, include_manifests=False):
                    if other["packet_id"] != pkt["packet_id"] and other["status"] in {
                        "dispatched",
                        "running",
                        "completed",
                        "integrated",
                    }:
                        sibling_owned.extend(other["owned_paths"])
            diff = swarm_workspace.diff_manifests(
                pre_m,
                post_manifest,
                owned_paths=pkt["owned_paths"],
                read_only_paths=pkt["read_only_paths"],
                sibling_owned_paths=sibling_owned,
            )
            out_of_scope = list(diff.out_of_scope)
            deleted_files = list(diff.deleted)
            if effective_ws == "shared_scoped" and sibling_owned:
                actual_changed = [
                    rel
                    for rel in diff.changed_files
                    if (
                        any(swarm_workspace._path_matches_rule(rel, ow) for ow in pkt["owned_paths"])
                        or not any(swarm_workspace._path_matches_rule(rel, sb) for sb in sibling_owned)
                    )
                ]
            else:
                actual_changed = list(diff.changed_files)

    try:
        detected_checks = json.loads(str(run.get("detected_checks_json") or "[]"))
    except (json.JSONDecodeError, TypeError):
        detected_checks = []
    gate = swarm_verify.evaluate_submission_gate(
        pkt,
        validated.to_dict(),
        actual_changed_files=actual_changed,
        posture=str(run.get("posture") or "standard"),
        detected_checks=detected_checks if isinstance(detected_checks, list) else [],
        workspace_provisioned=workspace_provisioned,
        failed_criteria=failed_criteria or (),
    )
    # Check un-clamped validated lists (never compact_result which may contain "...+N more").
    artifact_integrity = (
        swarm_oracles.check_artifact_integrity(
            ws_path,
            validated.changed_files,
            deleted_paths=deleted_files,
            services=ctx.services,
        )
        if workspace_provisioned and ws_path.is_dir()
        else {"ok": True, "checked": 0, "findings": []}
    )
    if workspace_provisioned and ws_path.is_dir() and validated.produced_artifacts:
        prod_check = swarm_oracles.check_artifact_integrity(
            ws_path, validated.produced_artifacts, deleted_paths=(), services=ctx.services
        )
        if not prod_check["ok"]:
            artifact_integrity = {
                "ok": False,
                "checked": artifact_integrity["checked"] + prod_check["checked"],
                "findings": [*artifact_integrity["findings"], *prod_check["findings"]],
            }
    claim_diff = (
        swarm_oracles.check_claim_vs_diff(
            validated.changed_files, actual_changed, services=ctx.services
        )
        if workspace_provisioned
        else {"ok": True, "phantom_claims": [], "unreported_changes": []}
    )
    visual_report = swarm_oracles.evaluate_visual_checks(visual_checks, services=ctx.services)
    numeric_spec = (
        verification.get("numeric_checks")
        if isinstance(verification, dict) and isinstance(verification.get("numeric_checks"), dict)
        else None
    )
    numeric_report = (
        swarm_oracles.evaluate_numeric_checks(ws_path, numeric_spec, services=ctx.services)
        if numeric_spec and ws_path.is_dir() and effective_ws != "remote_scoped"
        else {"ok": True, "checked": 0, "total": 0.0, "findings": []}
    )
    oracle_report = swarm_resilience.redact_value(
        {
            "ok": bool(gate["passed"] and artifact_integrity["ok"] and visual_report["ok"] and numeric_report["ok"]),
            "verification_gate": gate,
            "artifact_integrity": artifact_integrity,
            "claim_vs_diff": claim_diff,
            "visual_qa": visual_report,
            "numeric_checks": numeric_report,
        },
        services=ctx.services,
    )

    staged_outbox_ids: list[str] = []
    if outbox_actions:
        try:
            normalized_outbox = swarm_outbox.normalize_outbox_actions(
                outbox_actions, run_id=run_id, worker_id=pkt["worker_id"], services=ctx.services
            )
            staged_outbox_ids = store.add_outbox_items(normalized_outbox, services=ctx.services)
        except ValueError as exc:
            return ToolError(str(exc), details={"code": "invalid_outbox_action"})

    now_ts = time.time()
    eff_duration_ms = max(0, int(duration_ms))
    if eff_duration_ms <= 0 and float(pkt.get("started_at") or 0.0) > 0:
        eff_duration_ms = max(0, int(round((now_ts - float(pkt["started_at"])) * 1000.0)))
    raw_err_text = (
        "; ".join(compact_result.risks_or_blockers) or compact_result.summary
        if compact_result.status in {"blocked", "failed"}
        else ""
    )
    err_text = swarm_resilience.redact_secrets(raw_err_text, services=ctx.services) if raw_err_text else ""
    store.update_packet(
        pkt["packet_id"],
        services=ctx.services,
        status=compact_result.status,
        result=compact_result.to_dict(),
        post_manifest=post_manifest,
        tokens_saved=tokens_saved,
        duration_ms=eff_duration_ms,
        finished_at=now_ts,
        verify_verdict=oracle_report,
        error=err_text,
    )
    if fulfilled_criteria or failed_criteria:
        store.update_requirements(
            run_id,
            fulfilled=fulfilled_criteria or (),
            failed=failed_criteria or (),
            worker_id=pkt["worker_id"],
        )
    if compact_result.status in {"blocked", "failed"}:
        store.record_dead_end(run_id, pkt["worker_id"], pkt["goal"], err_text, services=ctx.services)
    store.write_handover_markdown(run_id, services=ctx.services)
    _emit_safe(
        ctx,
        "packet.submitted",
        {
            "run_id": run_id,
            "worker_id": pkt["worker_id"],
            "status": compact_result.status,
            "tokens_saved": tokens_saved,
        },
        session_id=str(run.get("session_id") or ""),
    )

    return {
        "ok": True,
        "gate_passed": oracle_report["ok"],
        "run_id": run_id,
        "packet_id": pkt["packet_id"],
        "worker_id": pkt["worker_id"],
        "result": compact_result.to_dict(),
        "parent_yield_tokens": compact_result.serialized_tokens(),
        "tokens_saved": tokens_saved,
        "out_of_scope_files": out_of_scope,
        "oracle_report": oracle_report,
        "staged_outbox_ids": staged_outbox_ids,
    }


@tools_group.tool(
    summary="Inspect live swarm run state, scaling topology, workspace health, telemetry, and circuit breaker.",
    emoji="📊",
)
def swarm_status(
    ctx: ToolCall,
    run_id: str | None = None,
    include_finops: bool = False,
) -> dict[str, Any]:
    """Return the structured state snapshot for a swarm run or the current session's latest run.

    Worker entries include `refused` (delegation backend refused the task) and
    `fallback_activated` (retried on the host default delegation route) admission flags.
    Cost telemetry is host-sourced (`UsageCost.amount_usd`); `cost_usd` stays 0.0 when the
    host reports no price — never fabricated.
    """
    store = swarm_store.get_store(ctx.services)
    state = store.build_state_payload(run_id=run_id, session_id=ctx.session_id)
    if include_finops and isinstance(state.get("run"), dict) and state["run"].get("run_id"):
        state["finops"] = store.build_finops_payload(str(state["run"]["run_id"]))
    return state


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
    emit_refinery: bool = True,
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

    packets = store.list_packets(
        run_id, include_manifests=(effective_ws not in {"git_worktree", "remote_scoped"})
    )
    # Process ONLY newly completed packets (never re-process already-integrated packets on Wave 2+).
    completed = [p for p in packets if p["status"] == "completed"]
    existing_packet_ids = {str(p["packet_id"]) for p in packets}
    by_wid = {str(p["worker_id"]): p for p in packets}
    verifiers_by_target: dict[str, list[dict[str, Any]]] = {}
    for p in packets:
        if str(p.get("packet_kind") or "work") == "verifier":
            for dep in p.get("depends_on") or ():
                verifiers_by_target.setdefault(str(dep), []).append(p)

    pre_integrate_ref = (
        swarm_workspace.get_git_head_sha(project_root)
        if apply and effective_ws == "git_worktree" and completed
        else ""
    )
    reports: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    refinery_packet_ids: list[str] = []
    integrated_files: list[str] = []
    cleanup_warnings: list[str] = []
    skipped_verifiers: list[str] = []
    blocked_by: list[str] = []
    any_integrated = False
    non_git_backup_written = False
    keep_pre = ""
    post_ref = ""

    def _safe_cleanup_worktree(ws_path: Path, branch_name: str, label: str) -> None:
        try:
            swarm_workspace.cleanup_git_worktree(
                project_root, ws_path, branch_name=branch_name
            )
        except OSError as exc:
            cleanup_warnings.append(
                swarm_resilience.redact_secrets(
                    f"cleanup_git_worktree failed for {label}: {exc}", services=ctx.services
                )
            )

    def _is_unprovisionable_multi_builder_verifier(vpkt: dict[str, Any]) -> bool:
        """A git_worktree verifier depending on >1 builder branch is only dispatchable once
        every upstream builder is 'integrated' (then swarm_dispatch provisions it against the
        merged tree at HEAD). While its builders are still mid-merge it is DAG-blocked on the
        very packets being merged and must not block their merge."""
        if str(vpkt.get("status") or "") != "queued" or effective_ws != "git_worktree":
            return False
        dep_keys = {str(d) for d in (vpkt.get("depends_on") or ())}
        if not dep_keys:
            return False
        branch_count = sum(
            1
            for item in packets
            if (item["packet_id"] in dep_keys or item["worker_id"] in dep_keys)
            and item.get("branch_name")
        )
        return branch_count > 1

    def _gate_allows_merge(pkt_obj: dict[str, Any]) -> tuple[bool, str]:
        verdict = pkt_obj.get("verify_verdict")
        if isinstance(verdict, dict) and verdict.get("ok") is False:
            gate = verdict.get("verification_gate") if isinstance(verdict.get("verification_gate"), dict) else {}
            reason = str(gate.get("reason") or "oracle_failed")
            return False, f"Verification/oracle gate failed ({reason})"
        linked_verifiers = [
            *verifiers_by_target.get(str(pkt_obj["packet_id"]), []),
            *verifiers_by_target.get(str(pkt_obj["worker_id"]), []),
        ]
        for vpkt in linked_verifiers:
            vst = str(vpkt.get("status") or "")
            if vst in {"failed", "blocked", "partial"}:
                return False, f"Verifier '{vpkt['worker_id']}' rejected packet (status={vst})"
            if apply and vst in {"queued", "dispatched", "running"}:
                if _is_unprovisionable_multi_builder_verifier(vpkt):
                    wid = str(vpkt["worker_id"])
                    if wid not in skipped_verifiers:
                        skipped_verifiers.append(wid)
                    continue
                return False, f"Verifier '{vpkt['worker_id']}' has not completed yet (status={vst})"
        return True, ""

    # Surface blocked/failed Conflict Refinery outcomes cleanly.
    for p in packets:
        if str(p.get("packet_kind") or "work") == "refinery" and p["status"] in {"failed", "blocked"}:
            conflicts.append(
                {
                    "worker_id": p["worker_id"],
                    "packet_kind": "refinery",
                    "status": p["status"],
                    "summary": str(p.get("error") or f"Conflict Refinery packet '{p['worker_id']}' {p['status']}"),
                }
            )

    try:
        for pkt in completed:
            packet_integrated = False
            pkt_kind = str(pkt.get("packet_kind") or "work").strip().lower()

            if pkt_kind == "verifier":
                ws_str = str(pkt.get("workspace_path") or "")
                if apply:
                    store.update_packet(pkt["packet_id"], status="integrated")
                    packet_integrated = True
                    any_integrated = True
                    if cleanup_workspaces and effective_ws == "git_worktree" and ws_str:
                        _safe_cleanup_worktree(
                            Path(ws_str), str(pkt.get("branch_name") or ""), str(pkt["worker_id"])
                        )
                reports.append(
                    {
                        "packet_id": pkt["packet_id"],
                        "worker_id": pkt["worker_id"],
                        "mode": effective_ws,
                        "packet_kind": "verifier",
                        "clean": True,
                        "merged": False,
                    }
                )
                continue

            if effective_ws == "remote_scoped":
                gate_ok, gate_msg = _gate_allows_merge(pkt)
                if not gate_ok:
                    blocked_by.append(gate_msg)
                    conflicts.append(
                        {"worker_id": pkt["worker_id"], "verification_failed": True, "summary": gate_msg}
                    )
                    reports.append(
                        {"packet_id": pkt["packet_id"], "worker_id": pkt["worker_id"], "mode": "remote_scoped", "clean": False, "summary": gate_msg}
                    )
                    continue
                if apply:
                    store.update_packet(pkt["packet_id"], status="integrated")
                    any_integrated = True
                    integrated_files.extend(pkt.get("owned_paths") or ())
                reports.append(
                    {"packet_id": pkt["packet_id"], "worker_id": pkt["worker_id"], "mode": "remote_scoped", "clean": True, "applied": apply}
                )
                continue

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

                gate_ok, gate_msg = _gate_allows_merge(pkt)
                if not gate_ok:
                    blocked_by.append(gate_msg)
                    conflicts.append(
                        {
                            "worker_id": pkt["worker_id"],
                            "branch": pkt["branch_name"],
                            "verification_failed": True,
                            "summary": gate_msg,
                        }
                    )
                    reports.append(
                        {
                            "packet_id": pkt["packet_id"],
                            "worker_id": pkt["worker_id"],
                            "mode": "git_worktree",
                            "branch": pkt["branch_name"],
                            "clean": False,
                            "verification_failed": True,
                            "summary": gate_msg,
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
                    conflict_entry: dict[str, Any] = {
                        "worker_id": pkt["worker_id"],
                        "branch": pkt["branch_name"],
                        "files": list(check.conflicting_files),
                        "summary": check.summary or "Merge check failed cleanly without conflicting file list.",
                    }
                    if not check.conflicting_files:
                        # Fail closed when merge check reports unclean with empty conflicting_files.
                        conflict_entry["blocked"] = True
                        conflicts.append(conflict_entry)
                        reports.append(entry)
                        continue
                    refine_wid = f"refine-{pkt['worker_id']}"
                    refine_pid = f"{run_id}-refine-{pkt['worker_id']}"
                    if (
                        apply
                        and emit_refinery
                        and pkt_kind != "refinery"
                        and int(pkt.get("retry_count") or 0) < 1
                        and refine_pid not in existing_packet_ids
                        and len(packets) + len(refinery_packet_ids) < int(run["max_total_packets"])
                    ):
                        patch_rel = swarm_workspace.write_conflict_patch(
                            project_root,
                            run_id,
                            str(pkt["worker_id"]),
                            base_ref,
                            str(pkt["branch_name"]),
                            list(check.conflicting_files),
                            services=ctx.services,
                        )
                        inherited_owned = list(pkt.get("owned_paths") or check.conflicting_files)
                        created_ref = store.add_packets(
                            run_id,
                            [
                                {
                                    "packet_id": refine_pid,
                                    "worker_id": refine_wid,
                                    "role": "refinery",
                                    "packet_kind": "refinery",
                                    "goal": (
                                        f"Resolve merge conflicts from {pkt['worker_id']} "
                                        f"(branch={pkt['branch_name']}) using {patch_rel}"
                                    ),
                                    "owned_paths": inherited_owned,
                                    "read_only_paths": list(pkt.get("read_only_paths") or ()),
                                    "wave": int(pkt.get("wave") or 0) + 1,
                                    "retry_count": 1,
                                }
                            ],
                        )
                        existing_packet_ids.add(refine_pid)
                        store.update_packet(pkt["packet_id"], status="blocked", retry_count=1)
                        refinery_packet_ids.extend(created_ref)
                        conflict_entry["refinery_packet_id"] = created_ref[0]
                        conflict_entry["conflict_patch"] = patch_rel
                    conflicts.append(conflict_entry)
                elif apply:
                    merged_ok, merge_msg = swarm_workspace.merge_worktree_branch(
                        project_root, str(pkt["branch_name"])
                    )
                    entry["merged"] = merged_ok
                    if not merged_ok:
                        entry["merge_error"] = swarm_resilience.redact_secrets(
                            merge_msg, services=ctx.services
                        )
                        conflicts.append(
                            {
                                "worker_id": pkt["worker_id"],
                                "branch": pkt["branch_name"],
                                "summary": entry["merge_error"],
                            }
                        )
                    else:
                        store.update_packet(pkt["packet_id"], status="integrated")
                        packet_integrated = True
                        any_integrated = True
                        integrated_files.extend(pkt.get("owned_paths") or ())
                        # If this is a Conflict Refinery packet, retire its superseded source packet cleanly.
                        if pkt_kind == "refinery" and str(pkt["worker_id"]).startswith("refine-"):
                            src_wid = str(pkt["worker_id"])[len("refine-"):]
                            src_pkt = by_wid.get(src_wid)
                            if src_pkt is not None and src_pkt["status"] != "integrated":
                                store.update_packet(src_pkt["packet_id"], status="integrated")
                                entry["refinery_resolved_worker"] = src_wid
                                if cleanup_workspaces and src_pkt.get("workspace_path"):
                                    _safe_cleanup_worktree(
                                        Path(str(src_pkt["workspace_path"])),
                                        str(src_pkt.get("branch_name") or ""),
                                        str(src_pkt["worker_id"]),
                                    )
                if cleanup_workspaces and apply and packet_integrated and ws_str:
                    _safe_cleanup_worktree(
                        Path(ws_str), str(pkt["branch_name"]), str(pkt["worker_id"])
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
                res_dry = swarm_workspace.integrate_non_git_copy(
                    project_root,
                    lease,
                    apply=False,
                    sibling_owned_paths=sibling_owned,
                )
                gate_ok, gate_msg = _gate_allows_merge(pkt)
                if not res_dry["clean"]:
                    res = res_dry
                    conflicts.append(
                        {
                            "worker_id": pkt["worker_id"],
                            "drift_conflicts": res["drift_conflicts"],
                            "out_of_scope": res["out_of_scope"],
                        }
                    )
                elif not gate_ok:
                    res = {**res_dry, "clean": False, "applied": [], "verification_failed": True, "summary": gate_msg}
                    blocked_by.append(gate_msg)
                    conflicts.append(
                        {"worker_id": pkt["worker_id"], "verification_failed": True, "summary": gate_msg}
                    )
                elif apply:
                    diff_info = res_dry["diff"]
                    if lease.mode == "isolated_copy":
                        swarm_workspace.backup_non_git_files(
                            project_root,
                            run_id,
                            [*diff_info.get("modified", []), *diff_info.get("deleted", [])],
                            added_paths=diff_info.get("added", []),
                        )
                        non_git_backup_written = True
                    elif lease.mode == "shared_scoped":
                        if diff_info.get("added"):
                            swarm_workspace.backup_non_git_files(
                                project_root, run_id, (), added_paths=diff_info.get("added", [])
                            )
                        non_git_backup_written = True
                    res = swarm_workspace.integrate_non_git_copy(
                        project_root,
                        lease,
                        apply=True,
                        sibling_owned_paths=sibling_owned,
                    )
                    store.update_packet(pkt["packet_id"], status="integrated")
                    packet_integrated = True
                    any_integrated = True
                    integrated_files.extend(diff_info.get("changed_files", []))
                else:
                    res = res_dry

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
                if (
                    cleanup_workspaces
                    and apply
                    and packet_integrated
                    and lease.mode == "isolated_copy"
                    and ws_path.exists()
                ):
                    try:
                        swarm_resilience.safe_remove_tree(
                            ws_path, boundary=project_root / ".swarm" / "workspaces"
                        )
                        parent = ws_path.parent
                        if parent.is_dir() and not any(parent.iterdir()):
                            parent.rmdir()
                    except OSError as exc:
                        cleanup_warnings.append(
                            swarm_resilience.redact_secrets(
                                f"safe_remove_tree failed for {pkt['worker_id']}: {exc}",
                                services=ctx.services,
                            )
                        )
                reports.append(entry)
    finally:
        # ALWAYS persist pre_integrate_ref and undo_status='available' even if cleanup raises OSError.
        if apply and any_integrated and (pre_integrate_ref or non_git_backup_written or effective_ws == "remote_scoped"):
            post_ref = (
                swarm_workspace.get_git_head_sha(project_root)
                if effective_ws == "git_worktree"
                else ""
            )
            prior_pre = str(run.get("pre_integrate_ref") or "")
            keep_pre = (
                prior_pre
                if (prior_pre and str(run.get("undo_status") or "") == "available")
                else pre_integrate_ref
            )
            undo_state = "available" if (keep_pre or non_git_backup_written) else "none"
            store.update_run_integration(
                run_id,
                pre_integrate_ref=keep_pre,
                post_integrate_ref=post_ref,
                undo_status=undo_state,
            )

    redacted_conflicts = swarm_resilience.redact_value(conflicts, services=ctx.services)
    all_clean = not bool(redacted_conflicts)
    updated_packets = store.list_packets(run_id, include_manifests=False)
    all_integrated = bool(updated_packets) and all(
        p["status"] == "integrated" for p in updated_packets
    )
    next_status = "completed" if (apply and all_clean and all_integrated) else str(run["status"])
    store.update_run_status(
        run_id,
        next_status,
        conflicts=redacted_conflicts,
        scope_healthy=all_clean,
        services=ctx.services,
    )
    proof_capsule_path = ""
    if apply and any_integrated and (keep_pre or non_git_backup_written or effective_ws == "remote_scoped"):
        safe_run = swarm_prefix._safe_slug(run_id, "run")
        capsule_rel = f".swarm/artifacts/{safe_run}/proof_capsule.json"
        capsule_base = (
            store.db_path.parent / "remote_artifacts"
            if effective_ws == "remote_scoped"
            else project_root
        )
        capsule_abs = capsule_base / capsule_rel
        retro = swarm_retro.distill_run_retrospective(
            {**run, "status": next_status},
            updated_packets,
            store.get_run_ledger(run_id),
            services=ctx.services,
        )
        capsule_payload = swarm_resilience.redact_value(
            {
                "run_id": run_id,
                "pre_integrate_ref": keep_pre,
                "post_integrate_ref": post_ref,
                "effective_workspace_mode": effective_ws,
                "integrated_files": sorted(set(integrated_files)),
                "clean": all_clean,
                "retrospective": retro,
                "timestamp": time.time(),
            },
            services=ctx.services,
        )
        _atomic_write_text(capsule_abs, json.dumps(capsule_payload, indent=2))
        proof_capsule_path = capsule_rel
    store.write_handover_markdown(run_id, services=ctx.services)
    _emit_safe(
        ctx,
        "run.integrated",
        {"run_id": run_id, "clean": all_clean, "applied": apply},
        session_id=str(run.get("session_id") or ""),
    )

    out_payload: dict[str, Any] = {
        "ok": True,
        "run_id": run_id,
        "applied": apply,
        "clean": all_clean,
        "status": next_status,
        "conflicts": redacted_conflicts,
        "refinery_packet_ids": refinery_packet_ids,
        "proof_capsule_path": proof_capsule_path,
        "reports": reports,
    }
    if skipped_verifiers:
        out_payload["skipped_verifiers"] = skipped_verifiers
    if blocked_by:
        # Literal machine-readable block reasons (redacted, same strings as
        # conflicts[].summary) so consumers need not parse prose. Strictly
        # additive: absent on clean responses.
        out_payload["blocked_by"] = swarm_resilience.redact_value(blocked_by, services=ctx.services)
    if cleanup_warnings:
        out_payload["cleanup_warnings"] = cleanup_warnings
    return out_payload


@tools_group.tool(
    summary="Pause, resume, stop, reset circuit breaker, clean up workspaces, undo integration, or decide outbox actions.",
    emoji="🎛️",
)
def swarm_control(
    ctx: ToolCall,
    action: Literal["pause", "resume", "stop", "reset_breaker", "cleanup", "undo", "approve_outbox", "dismiss_outbox"],
    run_id: str | None = None,
    reason: str = "",
    item_ids: list[str] | None = None,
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
        store.write_handover_markdown(rid, services=ctx.services)
        _emit_safe(
            ctx,
            "control.paused",
            {"run_id": rid, "reason": reason},
            session_id=str(run.get("session_id") or ""),
        )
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
        _emit_safe(
            ctx,
            "control.resumed",
            {"run_id": rid},
            session_id=str(run.get("session_id") or ""),
        )
        return {"ok": True, "run_id": rid, "action": action, "status": "running"}

    if action == "stop":
        store.update_run_status(rid, "stopped")
        store.write_handover_markdown(rid, services=ctx.services)
        completed_count = sum(
            1
            for p in store.list_packets(rid, include_manifests=False)
            if p["status"] in {"completed", "integrated"}
        )
        _emit_safe(
            ctx,
            "control.stopped",
            {"run_id": rid, "preserved_completed": completed_count},
            session_id=str(run.get("session_id") or ""),
        )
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
        store.save_circuit_breaker(rid, reset_state, services=ctx.services)
        _emit_safe(
            ctx,
            "circuit_breaker.reset",
            {"run_id": rid},
            session_id=str(run.get("session_id") or ""),
        )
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
        remote_gc_removed = _cleanup_remote_artifacts(
            store,
            rid,
            max_stored_runs=cfg.max_stored_runs,
            active_run_ids=(rid,) if run["status"] == "running" else (),
        )
        return {
            "ok": True,
            "run_id": rid,
            "action": action,
            "cleaned_workspaces": cleaned_wt,
            "gc_removed": gc_removed,
            "remote_gc_removed": remote_gc_removed,
            "timestamp": time.time(),
        }

    if action == "undo":
        project_root = Path(run["project_root"])
        claimed, claim_info = store.claim_undo(rid)
        if not claimed:
            return ToolError(
                str(claim_info or f"Undo is not available for run {rid}."),
                details={"code": "undo_unavailable"},
            )
        claim_run = claim_info if isinstance(claim_info, Mapping) else run
        effective_ws = str(claim_run.get("effective_workspace_mode") or run["effective_workspace_mode"])
        try:
            if effective_ws == "git_worktree":
                ok, msg = swarm_workspace.reset_git_to_ref(
                    project_root,
                    str(claim_run.get("pre_integrate_ref") or ""),
                    expected_head=str(claim_run.get("post_integrate_ref") or ""),
                )
            else:
                ok, msg = swarm_workspace.restore_non_git_backup(project_root, rid)
        except Exception as exc:
            store.update_run_integration(rid, undo_status="available")
            return ToolError(
                swarm_resilience.redact_secrets(str(exc), services=ctx.services),
                details={"code": "undo_failed"},
            )
        if not ok:
            store.update_run_integration(rid, undo_status="available")
            return ToolError(msg, details={"code": "undo_failed"})
        reverted_deleted_ids: list[str] = []
        if effective_ws == "git_worktree":
            for pkt in store.list_packets(rid, include_manifests=False):
                if pkt["status"] == "integrated" and pkt.get("branch_name"):
                    if _git_branch_exists(project_root, str(pkt["branch_name"])) is False:
                        reverted_deleted_ids.append(str(pkt["packet_id"]))
        store.revert_integrated_packets(rid)
        for pid in reverted_deleted_ids:
            store.update_packet(pid, status="reverted")
        store.update_run_integration(rid, undo_status="undone")
        # Undo rolls back the integration, so the run is no longer 'completed'.
        # Return it to 'running' so the coordinator can continue (re-dispatch /
        # re-integrate) without a forced extra resume. 'paused' is reserved for
        # deliberate operator pauses and breaker trips. A deliberately 'stopped'
        # run is terminal (resume refuses it), so preserve it rather than resurrect.
        post_undo_status = "stopped" if str(run.get("status") or "") == "stopped" else "running"
        store.update_run_status(rid, post_undo_status)
        store.write_handover_markdown(rid, services=ctx.services)
        _emit_safe(
            ctx,
            "control.undone",
            {"run_id": rid, "message": msg},
            session_id=str(run.get("session_id") or ""),
        )
        return {
            "ok": True,
            "run_id": rid,
            "action": action,
            "undo_status": "undone",
            "reverted_deleted_branches": reverted_deleted_ids,
            "message": msg,
        }

    if action in {"approve_outbox", "dismiss_outbox"}:
        decision = "approved" if action == "approve_outbox" else "dismissed"
        updated = store.decide_outbox_items(
            rid, decision, item_ids=item_ids, note=reason, services=ctx.services
        )
        return {
            "ok": True,
            "run_id": rid,
            "action": action,
            "decision": decision,
            "updated_count": updated,
        }

    return ToolError(f"Unsupported control action: {action}")
