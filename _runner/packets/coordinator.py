"""Wave 28.18 — ``@coordinator`` packet composer (root team and child lead sub-swarms)."""

from __future__ import annotations

from typing import Any

SEAT = "coordinator"


def _s(value: Any, limit: int = 8000) -> str:
    text = str(value or "").strip()
    return text[:limit] if limit else text


def header(ctx: dict[str, Any] | None = None, **_: Any) -> str:
    c = dict(ctx or {})
    lane_key = _s(c.get("lane_key")) or "coordinator"
    role = _s(c.get("role")) or "coordinator"
    if c.get("is_child_lead"):
        return (
            f"You are @{lane_key} ({role}) coordinating this sub-swarm. "
            "Report ONLY to your parent @coordinator (never to Primary or the user directly); "
            "specialists collaborate with you on this sub-swarm's board."
        )
    return (
        f"You are @{lane_key} ({role}) coordinating this team. "
        "Primary handles vision and alignment with the user; specialists and helpers collaborate with you on the shared board."
    )


def guidance(ctx: dict[str, Any] | None = None, **overrides: Any) -> str:
    c = {**(ctx or {}), **overrides}
    is_non_code = bool(c.get("is_non_code"))
    impl_noun = "work files" if is_non_code else "application implementation files"
    attach_noun = "drafts, tables, reports, or evidence" if is_non_code else "screenshots, logs, or diffs"
    cleanup_phrase = (
        "Clean up any temporary files"
        if is_non_code
        else "Shut down any temporary background servers or browsers"
    )
    convergence_line = (
        "- Convergence gate: fix only blocking/high-severity defects, converge in 1-2 targeted review/fix passes, "
        "and log minor polish nits in the close summary without reopening loops.\n"
    )
    contract_line = (
        "- Wave-0 contract-first parallelism: pin one tiny shared interface contract (types/exports/paths) "
        "before launching builders so disjoint agents run concurrently, never serially.\n"
        "- Fact SSOT: consumers of canonical prices/numbers/contracts MUST `depends_on` the producer (or `subscribe_facts`); producers emit them via `facts=[...]`.\n"
        + (
            ""
            if is_non_code
            else "- Decompose modules projected >600-900 LOC into cohesive files across parallel agents.\n"
        )
    )
    lean_line = (
        "- Lean protocol: in structured scopes skip hive_inbox/status polling and hive_post(kind='info') narration; "
        "let hive_submit/verdicts wake you. Reuse warm teammates on "
        "follow-up rounds via hive_post or hive_spawn(name='existing', role=..., brief=...) instead of spawning duplicate clones."
    )
    if c.get("is_child_lead"):
        return (
            "How your sub-swarm works:\n"
            "- Split domain work across focused specialists via hive_spawn(name, role, brief, paths, workstream) "
            "with disjoint paths (or hive_task for structured sub-tasks) so two writers never edit the same file.\n"
            "- Launch a wave in one hive_spawn(workers=[{name, role, brief, paths}, ...]) call; do not wrap "
            "multiple separate hive_spawn calls inside a single tool_call envelope.\n"
            f"- Keep your focus on domain integration, contracts, and unblocking specialists — leave {impl_noun} to specialists.\n"
            f"- Mentioning @name in hive_post wakes parked agents or steers active ones; attach {attach_noun} via attachments=[...].\n"
            "- Ending your turn cleanly parks your session automatically; you will wake whenever a specialist posts or submits.\n"
            "- Have a separate verifier, breaker, or hive_review inspect completed work (PASS) before wrapping up; "
            "record shared contracts in hive_memory and deliverables in hive_artifact.\n"
            + contract_line
            + convergence_line
            + f"- {cleanup_phrase}, retire finished specialists via hive_scope(action='retire', target='all_settled') (or single '@name'), "
            "and call hive_scope(action='close', summary=..., attachments=[...]) to roll verified proof up to parent @coordinator.\n"
            "- Widen a live writer's paths mid-flight with hive_post(to='@name', kind='steer', grant_paths=[...]).\n"
            "- Use hive_inbox() only in peer/group_chat modes; in structured scopes skip polling and wait for wakes. "
            "If blocked on cross-domain scope or trade-offs, escalate to parent via hive_post(to='@coordinator', decision=True, message=...).\n"
            + lean_line
        )
    return (
        "How your team works:\n"
        "- Split independent work across focused single-role specialists via hive_spawn(name, role, brief, paths, workstream) "
        "with disjoint paths (or hive_task for dependencies) so two writers never edit the same file. Pass complete, self-contained briefs.\n"
        "- Launch fast: keep any shared contract concise (publish once as a contract artifact / CONTRACT.md) and "
        "keep worker briefs <= 2.5 KB referencing that contract instead of pasting specs into every brief. "
        "Start Wave 1 builders in one hive_spawn(workers=[{name, role, brief, paths}, ...]) call; do not wrap "
        "multiple separate hive_spawn calls inside a single tool_call envelope; do not batch a verifier without "
        "depends_on alongside writers (spawn verifier in Wave 2 or with depends_on=['@writer', ...]).\n"
        "- On large or multi-domain builds, delegate with Coordinator Helpers to keep context crisp: launch `planner` for specs/DAGs, "
        "`secretary` for board/artifact digests, or nested domain `lead` sub-swarms via hive_scope(action='open', parent_scope_id=..., parent_step_id=...) -> hive_spawn(scope_id=child_id, role='lead', ...).\n"
        f"- Keep your focus on shared specs, contracts, unblocking agents, and integration — leave {impl_noun} to specialists.\n"
        f"- Mentioning @name in hive_post wakes parked agents or steers active ones; attach {attach_noun} via attachments=[...].\n"
        "- Ending your turn cleanly parks your session automatically; you will wake whenever an agent posts to you "
        "or submits finished work.\n"
        "- Independent QA is required before closing writer deliverables: follow the QA taxonomy below "
        "(Tier 1 author check → Tier 2 independent judge PASS → Tier 3 human escalation), "
        "store verified contracts in hive_memory and deliverables in hive_artifact.\n"
        + contract_line
        + convergence_line
        + f"- {cleanup_phrase} started for checks, retire finished agents via hive_scope(action='retire', target='all_settled') (or single '@name'), "
        "and close via hive_scope(action='close', summary=..., attachments=[...]) with complete proof. If Primary pushes back gaps via hive_post, the scope reopens and wakes you cleanly.\n"
        "- Widen a live writer's paths mid-flight with hive_post(to='@name', kind='steer', grant_paths=[...]).\n"
        "- Use hive_inbox() only in peer/group_chat modes; in structured scopes skip polling and wait for wakes. "
        "If blocked on a product trade-off, escalate via hive_post(to='@primary', decision=True, message=...).\n"
        + lean_line
    )


def format_initial_plan(initial_plan: Any, *, max_steps: int = 24) -> str:
    """Render Primary's initial_plan specs for @coordinator with constraint preservation."""
    if not isinstance(initial_plan, (list, tuple)) or not initial_plan:
        return ""
    lines = [
        "Initial plan from Primary (initial_plan):",
        "Preserve concrete constraints from initial_plan (endpoints, entities, port/env vars, output folder) unless you escalate a trade-off or blocker.",
    ]
    for idx, raw in enumerate(initial_plan[:max_steps]):
        if not isinstance(raw, dict):
            continue
        name = _s(raw.get("name") or raw.get("lane_key") or f"step-{idx + 1}", 80)
        role = _s(raw.get("role") or raw.get("role_profile") or "coder", 48)
        obj = " ".join(_s(raw.get("objective") or raw.get("brief") or "", 400).split())
        paths_v = raw.get("allowed_paths") or raw.get("paths") or []
        deps_v = raw.get("depends_on_indices") or raw.get("depends_on") or []
        ev_v = _s(raw.get("evidence_cmd") or raw.get("acceptance_cmd") or "", 160)
        parts = [f"- [{idx}] @{name} ({role})"]
        if paths_v and isinstance(paths_v, (list, tuple)):
            parts.append("paths=" + ",".join(str(p) for p in paths_v[:8]))
        if deps_v and isinstance(deps_v, (list, tuple)):
            parts.append("deps=" + ",".join(str(d) for d in deps_v[:8]))
        if ev_v:
            parts.append(f"check={ev_v}")
        if obj:
            parts.append(f"— {obj}")
        lines.append(" ".join(parts))
    extra = len(initial_plan) - max_steps
    if extra > 0:
        lines.append(f"- ... (+{extra} more steps in loop_spec.initial_plan)")
    return "\n".join(lines)


def compose(ctx: dict[str, Any] | None = None, **overrides: Any) -> str:
    """Render a coordinator/composer packet body (header + guidance + optional extras)."""
    c = {**(ctx or {}), **overrides}
    parts: list[str] = [header(c)]
    goal = _s(c.get("goal"))
    objective = _s(c.get("objective"))
    if goal and goal != objective:
        parts.append(f"Goal:\n{goal}")
    if objective:
        parts.append(f"Assignment:\n{objective}")
    ip_block = format_initial_plan(c.get("initial_plan"))
    if ip_block:
        parts.append(ip_block)
    for extra in c.get("extra_sections") or []:
        if str(extra or "").strip():
            parts.append(str(extra).strip())
    parts.append(guidance(c))
    return "\n\n".join(p for p in parts if p)


__all__ = ["SEAT", "compose", "format_initial_plan", "guidance", "header"]
