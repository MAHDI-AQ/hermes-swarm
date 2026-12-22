"""Wave 28.18 — ``@lead`` packet composer (workstream lead inside a coordinator tree)."""

from __future__ import annotations

from typing import Any

SEAT = "lead"


def _s(value: Any, limit: int = 8000) -> str:
    text = str(value or "").strip()
    return text[:limit] if limit else text


def header(ctx: dict[str, Any] | None = None, **_: Any) -> str:
    c = dict(ctx or {})
    lane_key = _s(c.get("lane_key")) or "lead"
    role = _s(c.get("role")) or "lead"
    workstream = _s(c.get("workstream"))
    ws_part = f" for workstream '{workstream}'" if workstream else ""
    return (
        f"You are @{lane_key} ({role}) coordinating this team's workstream{ws_part} inside this swarm. "
        "Report to @coordinator; your specialists collaborate with you on this sub-swarm's board."
    )


def guidance(ctx: dict[str, Any] | None = None, **overrides: Any) -> str:
    c = {**(ctx or {}), **overrides}
    impl_noun = "work files" if c.get("is_non_code") else "application implementation files"
    lines = [
        "How your workstream runs:",
        "- Own the workstream checklist and interface contracts; split work across focused specialists via "
        "hive_spawn(name, role, brief, paths, workstream) with disjoint paths.",
        "- Launch a wave in one hive_spawn(workers=[{name, role, brief, paths}, ...]) call; never nest separate hive_spawn calls in one envelope.",
        f"- Keep your focus on contracts, agent status, and unblocking — leave {impl_noun} to specialists.",
        "- Request a helper when needed: hive_task(action='request_helper', helper='toolsmith'|'briefer'|'chore', brief=...) "
        "(small scripts, quick briefs, or cleanup; or hive_spawn for 'planner'/'secretary' agents).",
        "- Mentioning @name in hive_post wakes parked agents; attach evidence via attachments=[...].",
        "- Have an independent verifier/breaker inspect completed work (PASS) before wrapping up; store contracts in hive_memory and deliverables in hive_artifact.",
        "- Convergence gate: fix only blocking/high-severity defects, converge in 1-2 targeted review/fix passes, and log minor polish nits in the close summary without reopening loops.",
        "- Close your sub-scope via hive_scope(action='close', summary=..., attachments=[...]) with complete proof to roll up to @coordinator.",
        "- Read recent messages with hive_inbox(). If blocked on cross-domain scope or trade-offs, escalate to parent via hive_post(to='@coordinator', decision=True, message=...).",
    ]
    return "\n".join(lines)


def compose(ctx: dict[str, Any] | None = None, **overrides: Any) -> str:
    """Render a lead packet body (header + assignment + guidance + optional extras)."""
    c = {**(ctx or {}), **overrides}
    parts: list[str] = [header(c)]
    workstream = _s(c.get("workstream"))
    if workstream:
        parts.append(f"Workstream: {workstream}")
    goal = _s(c.get("goal"))
    objective = _s(c.get("objective"))
    if goal and goal != objective:
        parts.append(f"Goal:\n{goal}")
    if objective:
        parts.append(f"Assignment:\n{objective}")
    constraints = _s(c.get("constraints"))
    if constraints:
        parts.append(f"Constraints:\n{constraints}")
    for extra in c.get("extra_sections") or []:
        if str(extra or "").strip():
            parts.append(str(extra).strip())
    parts.append(guidance(c))
    return "\n\n".join(p for p in parts if p)


__all__ = ["SEAT", "compose", "guidance", "header"]
