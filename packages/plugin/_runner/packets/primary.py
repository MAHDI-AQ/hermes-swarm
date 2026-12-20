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
        "delivery runs as a lean maker -> verifier graph driven by Python (needs_coordinator=False, zero @coordinator turns)."
    )


def guidance(ctx: dict[str, Any] | None = None, **overrides: Any) -> str:
    c = {**(ctx or {}), **overrides}
    lines = [
        "How your seat works:",
        "- Make ONE hive_* call: hive_scope(action='launch', goal='<the full task, spec included>', wait=True). "
        "Omit steps on standard tasks; Python builds [maker -> verifier] and returns the final verified receipt.",
        "- If it returns status='continue_wait', call hive_scope(action='resume', scope_id=<scope_id>, wait=True) immediately. "
        "Do NOT poll hive_scope(action='status') or close, and send no hive_post/hive_inbox chatter.",
        "- List spec/contract files in pin_sources. Pass steps=[{role, objective, paths, depends_on_indices}] only for a custom DAG.",
        "- If it returns status='awaiting_human' or needs_you=[...], ask the user, then resume with wait=True.",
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
