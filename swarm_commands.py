"""Five slash commands for interactive swarm control (/swarm, /swarm-status, /swarm-pause, /swarm-resume, /swarm-stop)."""

from __future__ import annotations

from hermes_sdk import CommandContext, Plugin

from . import swarm_config, swarm_delegation, swarm_store

commands_group = Plugin()

_GOAL_PREVIEW_LIMIT = 240


def _try_inject_turn(ctx: CommandContext, text: str) -> bool:
    """Queue *text* as the next user turn when the host session supports injection."""
    try:
        sess = ctx.session
    except RuntimeError:
        return False
    inject_fn = getattr(sess, "inject", None)
    if not callable(inject_fn):
        return False
    try:
        return bool(inject_fn(text))
    except Exception:
        return False


def _resolve_command_session_id(ctx: CommandContext) -> str:
    return (ctx.session_id or ctx.session_key or "").strip()


def _format_goal_preview(goal: str) -> str:
    if len(goal) > _GOAL_PREVIEW_LIMIT:
        return goal[:_GOAL_PREVIEW_LIMIT].rstrip() + "..."
    return goal


@commands_group.command(
    "swarm",
    description="Arm a multi-agent swarm run for a goal or show active swarm configuration.",
    args_hint="[goal]",
    argument_mode="text",
)
def cmd_swarm(ctx: CommandContext, raw_args: str) -> str:
    """Arm swarm mode for the current session or inspect configuration when called with no args."""
    cfg = swarm_config.load_config(ctx.services)
    backend = swarm_delegation.inspect_delegation_backend(ctx.services)
    goal = (raw_args or "").strip()

    if not goal:
        return (
            "Hermes Swarm is ready.\n"
            f"- Concurrency ceiling (M): {cfg.max_concurrent_children} (source: {cfg.concurrency_source})\n"
            f"- Workspace mode: {cfg.workspace_mode}\n"
            f"- Delegation backend: {backend.selected} "
            f"(param={backend.param_key or 'default'})\n"
            f"- Limits: max_swarm_depth={cfg.max_swarm_depth}, "
            f"max_total_packets={cfg.max_total_packets_per_run}, "
            f"packet_timeout={cfg.packet_timeout_s}s\n"
            "Usage: /swarm <goal> | /swarm-status | /swarm-pause | /swarm-resume | /swarm-stop"
        )

    store = swarm_store.get_store(ctx.services)
    store.arm_session(_resolve_command_session_id(ctx), goal)
    goal_preview = _format_goal_preview(goal)
    header = (
        f"Swarm armed for goal: {goal_preview}\n"
        f"Concurrency ceiling M={cfg.max_concurrent_children} ({cfg.concurrency_source}), "
        f"workspace_mode={cfg.workspace_mode}, delegation_backend={backend.selected}.\n"
    )
    if _try_inject_turn(ctx, goal):
        return header + "Coordinator turn queued automatically — execution is starting now."
    return (
        header
        + "Reply `go` (or any message) to start execution now. "
        "For one-shot `/swarm <goal>` auto-launch on Desktop/gateway, run: "
        "`hermes config set plugins.entries.hermes-swarm.allow_gateway_injection true` "
        "(or invoke `/hermes-swarm:swarm <goal>`)."
    )


@commands_group.command(
    "swarm-status",
    description="Show status, scaling topology, workspace health, worker routes, and circuit breaker.",
    args_hint="[run_id]",
    argument_mode="text",
)
def cmd_swarm_status(ctx: CommandContext, raw_args: str) -> str:
    """Render a concise text summary of the current or specified swarm run."""
    store = swarm_store.get_store(ctx.services)
    target_run = (raw_args or "").strip() or None
    state = store.build_state_payload(
        run_id=target_run, session_id=_resolve_command_session_id(ctx)
    )
    run = state.get("run")
    if not run:
        return "No swarm runs recorded yet. Start one with `/swarm <goal>`."

    scaling = state["scaling"]
    ws = state["workspace"]
    tele = state["telemetry"]
    cb = state["circuit_breaker"]
    workers = state["workers"]

    lines = [
        f"Swarm Run `{run['run_id']}` — status: **{run['status']}**",
        f"Goal: {run['goal']}",
        f"Scaling: {scaling['mode']} ({scaling['active_workers']}/{scaling['max_concurrent_children']} active workers, "
        f"depth {run['depth']}/{run['max_swarm_depth']})",
        f"Workspace: {ws['mode']} (healthy={ws['scope_healthy']}, conflicts={len(ws['conflicts'])})",
        f"Packets: {run['completed_packets']}/{run['packet_count']} completed (cap {run['max_total_packets']})",
        f"Telemetry: cache_hit={tele['cache_hit_pct']}%, yield_tokens_saved={tele['yield_tokens_saved']}, "
        f"cost=${tele['total_cost_usd']:.4f}",
    ]
    if cb["tripped"]:
        lines.append(
            f"Circuit Breaker: OPEN ({cb['category']}) — {cb['reason']} "
            f"(retry_after={cb['retry_after_s']}s)"
        )
    if workers:
        lines.append("Workers:")
        for w in workers[:12]:
            route_info = f" route={w['route']}" if w.get("route") else ""
            model_info = f" model={w['model']}" if w.get("model") else ""
            lines.append(f"  - {w['id']} [{w['role']}]: {w['status']}{route_info}{model_info}")
    return "\n".join(lines)


@commands_group.command(
    "swarm-pause",
    description="Pause the active swarm run while preserving completed packets.",
    args_hint="[reason]",
    argument_mode="text",
)
def cmd_swarm_pause(ctx: CommandContext, raw_args: str) -> str:
    """Pause the session's active swarm run."""
    store = swarm_store.get_store(ctx.services)
    run = store.get_latest_run(_resolve_command_session_id(ctx))
    if run is None:
        return "No swarm run found for this session."
    rid = str(run["run_id"])
    store.update_run_status(rid, "paused")
    reason = (raw_args or "").strip()
    suffix = f" ({reason})" if reason else ""
    return f"Swarm run `{rid}` paused{suffix}. Completed packets are preserved."


@commands_group.command(
    "swarm-resume",
    description="Resume a paused swarm run.",
    args_hint="[run_id]",
    argument_mode="text",
)
def cmd_swarm_resume(ctx: CommandContext, raw_args: str) -> str:
    """Resume a paused swarm run if not blocked by a terminal billing/auth breaker."""
    store = swarm_store.get_store(ctx.services)
    target = (raw_args or "").strip() or None
    run = store.get_run(target) if target else store.get_latest_run(_resolve_command_session_id(ctx))
    if run is None:
        return "No swarm run found to resume."
    rid = str(run["run_id"])
    if run["status"] == "stopped":
        return f"Swarm run `{rid}` is stopped and cannot be resumed. Start a new run with `/swarm <goal>`."
    cb = store.get_circuit_breaker(rid)
    if cb["tripped"] and cb["category"] == "billing_or_auth":
        return (
            f"Swarm run `{rid}` cannot resume while billing/auth circuit breaker is OPEN "
            f"({cb['reason']}). Reset via `swarm_control(action='reset_breaker')` after fixing credentials."
        )
    store.update_run_status(rid, "running")
    return f"Swarm run `{rid}` resumed."


@commands_group.command(
    "swarm-stop",
    description="Stop the active swarm run without merging unintegrated changes.",
    args_hint="[reason]",
    argument_mode="text",
)
def cmd_swarm_stop(ctx: CommandContext, raw_args: str) -> str:
    """Stop the session's active swarm run cleanly, preserving completed packet artifacts."""
    store = swarm_store.get_store(ctx.services)
    sid = _resolve_command_session_id(ctx)
    run = store.get_latest_run(sid)
    if run is None:
        return "No swarm run found to stop."
    rid = str(run["run_id"])
    store.update_run_status(rid, "stopped")
    store.clear_armed_session(sid)
    completed = sum(
        1 for p in store.list_packets(rid) if p["status"] in {"completed", "integrated"}
    )
    reason = (raw_args or "").strip()
    suffix = f" ({reason})" if reason else ""
    return (
        f"Swarm run `{rid}` stopped{suffix}. "
        f"{completed} completed packet(s) preserved; no unintegrated changes were merged."
    )
