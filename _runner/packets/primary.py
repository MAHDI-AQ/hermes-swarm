"""Primary agent packet composer (orchestrator, folderless by default)."""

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
        "delivery runs via parallel specialist teams (Wave-0 contract + concurrent disjoint specialists + "
        "read-only verifier, `@coordinator` when `needs_coordinator=True`, or `[maker -> verifier]` for tiny 1-2 file fixes)."
    )


def primary_turn1_launch_instructions(*, composer_paste: bool = False, pref_line: str = "") -> str:
    """Single source of truth for Primary Turn-1 launch instructions across `/swarm` and composer-paste."""
    preamble = f"{pref_line}" if pref_line else ""
    extra = (
        "- Skip redundant `skill_view`/`tool_describe`/repo recon; `hive_scope` is ready. End your turn after launching; do not poll."
        if composer_paste
        else "Do not read repo files before launching; on completion present the verified summary directly without re-reading files or re-running tests. Do not ask the human to re-run /swarm."
    )
    return (
        f"{preamble}"
        "You are Primary. Launch on Turn 1 with ONE call:\n"
        "- Interactive (`wait=False`): `hive_scope(action='launch', goal=<1-3 sentence goal>, pin_sources=[...], steps=[...])` "
        "(post a 1-line status and wait; `wait=True` one-shot only).\n"
        "- `pin_sources`-first: keep `goal` <=1 KB; pass attached spec file paths in `pin_sources=[...]` instead of copying them into `goal` or `steps[].objective` (<=2 KB each).\n"
        "- Parallel specialists by default (software or knowledge-work: research, analysis, audit, docs): `steps=[{name, role, objective, paths, review_paths, depends_on_indices}]` "
        "(Wave-0 contract -> Wave-1 disjoint specialists -> integration/synthesis -> read-only verifier with `review_paths`) or `needs_coordinator=True`. "
        "Non-judge read-only roles (`researcher`/`analyst`/`briefer`) need `read_only: false` to own deliverable `paths` (judges stay read-only via `review_paths`). "
        "Omit `steps` only for tiny 1-2 file/single-unit tasks.\n"
        "- Fact SSOT: Producers emit `facts=[{key,value,kind}]` in `hive_submit`; consumers set `depends_on` or `subscribe_facts` on `steps[]`.\n"
        f"{extra}"
    )


def guidance(ctx: dict[str, Any] | None = None, **overrides: Any) -> str:
    c = {**(ctx or {}), **overrides}
    lines = [
        "How your role works:",
        "- Make ONE hive_* call on interactive sessions (async; end your turn immediately with 1-line status; wake automatically when done or blocked; wait=True only in one-shot): "
        "decompose multi-part work (software or research/analysis/audit/docs) via "
        "hive_scope(action='launch', goal='<1-3 sentence goal>', pin_sources=[...], steps=[{name, role, objective, paths, review_paths, depends_on_indices}]) "
        "(Wave-0 contract -> disjoint specialists -> synthesis -> read-only verifier with review_paths) or needs_coordinator=True (coordinator_opt_in=True). "
        "Keep `goal` <=1 KB, step objectives <=2 KB; list spec files in `pin_sources`. "
        "Non-judge read-only roles (`researcher`/`analyst`/`briefer`) need `read_only: false` to own `paths`. "
        "Producers emit `facts=[{key,value,kind}]` in `hive_submit`; consumers set `depends_on` or `subscribe_facts`. "
        "Omit steps ONLY for 1-2 file fixes ([maker -> verifier]).",
        "- On status='continue_wait', call hive_scope(action='resume', scope_id=<scope_id>, wait=True). "
        "Turn 1: call ONLY hive_scope(action='launch', ...) — never batch hive_scope(action='status'). "
        "Do NOT poll status/close or send hive_post/hive_inbox chatter.",
        "- On status='awaiting_human' or needs_you=[...], ask the user, then resume.",
    ]
    workspace = _s(c.get("workstream"))
    if workspace:
        lines.append(f"- Workstream in focus: {workspace}.")
    return "\n".join(lines)


def compose(ctx: dict[str, Any] | None = None, **overrides: Any) -> str:
    """Render a Primary agent packet (goal/constraints/acceptance + guidance)."""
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


__all__ = ["SEAT", "compose", "guidance", "header", "primary_turn1_launch_instructions"]
