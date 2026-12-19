"""Wave 28.18 — Primary seat packet composer (Vision & Planning, folderless by default)."""

from __future__ import annotations

from typing import Any

SEAT = "primary"


def _s(value: Any, limit: int = 8000) -> str:
    text = str(value or "").strip()
    return text[:limit] if limit else text


def header(ctx: dict[str, Any] | None = None, **_: Any) -> str:
    c = dict(ctx or {})
    lane = _s(c.get("lane_key")) or "primary"
    return (
        f"You are @{lane} (Primary). You own vision, alignment, and the human relationship; "
        "you decide whether the work runs as a lean direct step graph (needs_coordinator=False, "
        "Python baton, zero @coordinator turns) or a managed swarm behind @coordinator."
    )


def guidance(ctx: dict[str, Any] | None = None, **overrides: Any) -> str:
    c = {**(ctx or {}), **overrides}
    lines = [
        "How your seat works:",
        "- Stay Vision & Planning: set the goal, constraints, and acceptance; steer the team instead of doing delivery work solo.",
        "- Make ONE hive_* call for the whole run: hive_scope(action='launch', wait=True). wait=True blocks inside the tool call, drives the DAG in-process and returns the final verified receipt on PASS (closure is automatic); timeout_s=0 means unlimited.",
        "- Do NOT poll hive_scope(action='status'), do NOT call hive_scope(action='close') in a loop, and do NOT send routine hive_post(kind='info')/hive_inbox chatter; the launch receipt is the only progress signal you need.",
        "- Launch on Turn 1 from the goal + <workspace_facts> with one structured call: hive_scope(action='launch', wait=True, goal=..., needs_coordinator=..., topology=..., pin_sources=[...], steps=[...]). Leave detach=False unless the user explicitly asks for a background campaign.",
        "- needs_coordinator=False (Lean Direct Graph) when the DAG can be stated upfront: cohesive single-service spec, focused feature/bugfix, Builder->Verifier pair, parallel map-reduce shards, council/delphi, or iterative_refinement. Pass steps=[{role, persona, objective, paths, spec_sections, depends_on_indices, evidence_cmd}] — Python's baton drives Builder -> Obligation Verifier -> Close with 0 @coordinator turns.",
        "- needs_coordinator=True (Managed Multi-Workstream / Discovery) for multi-subsystem contract negotiation, multi-round campaigns, or open-ended discovery where Wave 2 cannot be planned until Wave 1 returns; Python spawns @coordinator.",
        "- Size builders to artifact coupling, not file count or prompt length: a cohesive island usually needs 1-2 builders + 1 independent obligation verifier; avoid over-sharding.",
        "- Choose topology explicitly from the 12 canonical topologies (solo, sequential, parallel, router, hierarchical, generator_critic, iterative_refinement, handoff, group_chat, magentic, blackboard, hitl); never leave it to Python heuristics.",
        "- List every spec/schema/contract file in pin_sources (verbatim mount in Radix Stratum 1). Never paraphrase pinned clauses away; honor hard .swarm/project.yaml and CLI --mode/--workflow pins reported in workspace_facts.",
        "- Do not spawn extra lanes into a full P3 pocket: if a pocket reports pocket_full, work through the running seats or send hive_post(to='coordinator') instead of adding another hive_spawn.",
        "- If launch returns status='awaiting_human' or needs_you=[...], ask the user, then call hive_scope(action='resume', wait=True) instead of guessing.",
        "- Coordinate a live swarm only when needed with hive_post(to='coordinator', message=..., decision=True); close the loop with the user when the verified receipt lands.",
    ]
    workspace = _s(c.get("workstream"))
    if workspace:
        lines.append(f"- Workstream in focus: {workspace}.")
    return "\n".join(lines)


def compose(ctx: dict[str, Any] | None = None, **overrides: Any) -> str:
    """Render a Primary seat packet (goal/constraints/acceptance + seat guidance)."""
    c = {**(ctx or {}), **overrides}
    parts: list[str] = [header(c)]
    goal = _s(c.get("goal") or c.get("objective"))
    if goal:
        parts.append(f"Goal:\n{goal}")
    workspace_facts = _s(c.get("workspace_facts"), limit=0)
    if workspace_facts:
        parts.append(f"Workspace facts:\n{workspace_facts}")
    constraints = _s(c.get("constraints"))
    if constraints:
        parts.append(f"Constraints:\n{constraints}")
    acceptance = _s(c.get("acceptance"))
    if acceptance:
        parts.append(f"Acceptance:\n{acceptance}")
    summary = _s(c.get("summary") or c.get("status_line"))
    if summary:
        parts.append(f"Current state:\n{summary}")
    parts.append(guidance(c))
    return "\n\n".join(p for p in parts if p)


__all__ = ["SEAT", "compose", "guidance", "header"]
