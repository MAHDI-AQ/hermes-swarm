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
        "a swarm runs behind @coordinator once launched."
    )


def guidance(ctx: dict[str, Any] | None = None, **overrides: Any) -> str:
    c = {**(ctx or {}), **overrides}
    lines = [
        "How your seat works:",
        "- Stay Vision & Planning: set the goal, constraints, and acceptance; steer @coordinator instead of doing delivery work solo.",
        "- Launch or steer the team: hive_spawn(name='coordinator', role='coordinator', brief=...) opens coordination; "
        "hive_post(to='coordinator', message=..., decision=True) steers an active team.",
        "- Answer escalations with a clear decision (accept, amend constraints, or stop); do not micromanage lanes.",
        "- Track progress from board digests and close the loop with the user when proof lands.",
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
