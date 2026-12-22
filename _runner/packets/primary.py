"""Primary seat packet composer (Vision & Planning, folderless by default)."""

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
        "(Wave-0 contract -> Wave-1 disjoint specialists -> integration/synthesis -> read-only verifier with `review_paths`) or `needs_coordinator=True` (`coordinator_opt_in=True`). "
        "Omit `steps` only for tiny 1-2 file/single-unit tasks.\n"
        "- Fact SSOT: consumers of canonical prices/numbers/contracts MUST `depends_on` the producer (or `subscribe_facts`); producers emit them via `facts=[...]`.\n"
        f"{extra}"
    )


def guidance(ctx: dict[str, Any] | None = None, **overrides: Any) -> str:
    c = {**(ctx or {}), **overrides}
    lines = [
        "How your seat works:",
        "- Make ONE hive_* call on interactive sessions (async; end your turn immediately with a concise 1-line "
        "status — you wake automatically when the team finishes or needs you; use wait=True only in one-shot mode): "
        "for any multi-part software engineering or knowledge-work mission (research, analysis, audit, docs), ALWAYS decompose into parallel specialists via "
        "hive_scope(action='launch', goal='<concise 1-3 sentence goal>', pin_sources=[...], steps=[{name, role, objective, paths, review_paths, depends_on_indices}]) "
        "(Wave-0 contract/outline -> Wave-1 parallel disjoint specialists -> integration/synthesis -> read-only verifier with review_paths) "
        "or needs_coordinator=True (with coordinator_opt_in=True). "
        "Keep `goal` <=1 KB and each step objective <=2 KB (scope + acceptance; pass referenced file paths in `pin_sources` or a Wave-0 contract instead of duplicating essays). "
        "Omit steps ONLY for trivial 1-2 file fixes ([maker -> verifier]).",
        "- If a blocking launch returns status='continue_wait', call hive_scope(action='resume', scope_id=<scope_id>, wait=True) immediately. "
        "Call ONLY hive_scope(action='launch', ...) on Turn 1 — never batch hive_scope(action='status') in the same turn. "
        "Do NOT poll status or close, and send no hive_post/hive_inbox chatter.",
        "- List attached spec/contract files in pin_sources.",
        "- If it returns status='awaiting_human' or needs_you=[...], ask the user, then resume.",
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


__all__ = ["SEAT", "compose", "guidance", "header", "primary_turn1_launch_instructions"]
