"""Wave 28.18 — Worker seat packet composer (zero git/pytest jargon in non-code scopes)."""

from __future__ import annotations

import re
from typing import Any

SEAT = "worker"

NON_CODE_ROLES = frozenset(
    {
        "briefer", "researcher", "librarian", "analyst", "synthesizer", "strategist",
        "planner", "documenter", "editor", "designer", "secretary",
    }
)

#: Words that belong to a software checkout, never to a folderless / non-code worker packet.
CODE_JARGON_RE = re.compile(
    r"\b(?:git|pytest|worktree|worktrees|commit|commits|branch|branches|diff|diffs|"
    r"repo|repos|repository|repositories|merge|rebase|stash|checkout|clone|"
    r"pull\s+request|PRs?|CI|npm|yarn|tsc|unittest|pre-commit|submodule|submodules)\b",
    re.IGNORECASE,
)


def _s(value: Any, limit: int = 8000) -> str:
    text = str(value or "").strip()
    return text[:limit] if limit else text


def _flat(value: Any, limit: int = 160) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def has_code_jargon(text: Any) -> bool:
    """True when *text* contains git/pytest/worktree vocabulary."""
    return bool(CODE_JARGON_RE.search(str(text or "")))


def strip_code_jargon(text: Any) -> str:
    """Drop lines that carry software checkout jargon from a non-code worker packet."""
    out: list[str] = []
    for raw in str(text or "").splitlines():
        line = raw
        if not line.strip():
            out.append(line)
            continue
        if has_code_jargon(line):
            stripped = line.strip()
            # Keep the informational frame for an acceptance/checks line without the jargon.
            if stripped.lower().startswith(("checks:", "acceptance check", "- checks:")):
                out.append("Checks: follow the acceptance criteria above.")
            continue
        out.append(line)
    cleaned = "\n".join(out)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def _temp_noun(ctx: dict[str, Any]) -> str:
    return "notes or assets" if ctx.get("is_non_code") else "logs or test scripts"


def header(ctx: dict[str, Any] | None = None, **_: Any) -> str:
    c = dict(ctx or {})
    lane_key = _s(c.get("lane_key")) or "worker"
    role = _s(c.get("role")) or "worker"
    return f"You are @{lane_key} ({role})."


def guidance(ctx: dict[str, Any] | None = None, **overrides: Any) -> str:
    c = {**(ctx or {}), **overrides}
    can_write = bool(c.get("can_write", True))
    is_non_code = bool(c.get("is_non_code"))
    push_only = bool(c.get("push_only"))
    scratch_dir = _s(c.get("scratch_dir"))
    acceptance_cmd = _s(c.get("acceptance_cmd"))
    requires_evidence = bool(c.get("requires_evidence_by_default"))
    non_code_scope = is_non_code or bool(c.get("folderless"))
    ro_shell_line = (
        "- Read-only assignment: do NOT write or modify files, redirect shell output, or launch background '&' commands.\n"
        if not can_write
        else ""
    )
    one_call = (
        "hive_submit(outcome='done'|'fail'|'blocked', summary=..., artifacts=[...], facts=[...], "
        "checklist_completed=[...], handoff={'to': '@coordinator', 'summary': ...})"
    )
    craft_line = (
        "- Proportional craft: batch coherent edits cleanly (create a complete module in 1 write rather than "
        "10 micro-patches). Write a focused, high-signal test suite covering every spec requirement, error code "
        "and boundary edge case (25-45 tests for small CLIs — not 100+ redundant micro-tests), and run pytest in "
        "consolidated passes rather than after every trivial edit."
    )
    if non_code_scope:
        lines = ["How to finish:"]
        if can_write:
            where = f" (use {scratch_dir} for working notes or draft assets)" if scratch_dir else ""
            lines.append(f"- Deliver only the outputs named in your assignment{where}.")
        else:
            lines.append(ro_shell_line.rstrip("\n"))
        if push_only:
            lines.append(
                "- Push-only lane: steers, contract, upstream results and checks are already here. "
                "Among hive_* tools you only need hive_submit; do NOT poll the board or manage tasks. "
                "hive_post is strictly for a real blocker when stuck — never routine hive_post(kind='info') progress narration."
            )
            lines.append(f"- One-call finish: {one_call}.")
        else:
            lines.append(
                "- Record verified findings with hive_memory(action='put', key=..., value=...), "
                "answer or ask questions with hive_post(to='@name', message=...), and finish in one call: "
                f"{one_call}."
            )
            lines.append("- One-call finish: attach artifacts, record facts, tick checklist items and hand off in that same call.")
        lines.append(craft_line)
        lines.append("- Ending your turn pauses your session until someone addresses you.")
        return "\n".join(line for line in lines if line)

    files_part = ", files=[...]"
    ev_part = ", evidence=[...]" if (acceptance_cmd or requires_evidence) else ""
    check_step = "run verification checks after your edits, " if (acceptance_cmd or requires_evidence) else ""
    if push_only:
        patch_tip = "- Prefer patch for targeted edits to existing files. " if can_write else ""
        comm_tip = (
            patch_tip
            + "- Push-only lane: steers, contract, upstream results and checks are already in this prompt; "
            "do not poll the board or manage tasks. Your only required hive_* call is hive_submit; "
            "hive_post is strictly for a real blocker when stuck — never routine hive_post(kind='info') progress narration, "
            "and verified work auto-harvests on clean turn end."
        )
    else:
        comm_tip = (
            "- Prefer patch for targeted edits to existing files; post blockers via hive_post if anything stalls."
            if can_write
            else "- Post blockers via hive_post if anything stalls."
        )
    lines = ["How to finish:"]
    lines.append(
        (
            f"- Stay inside your owned paths (use {scratch_dir} for any temporary {_temp_noun(c)}), "
            if can_write
            else ro_shell_line.rstrip("\n")
        )
        + f"{check_step}and call hive_submit(outcome='done'|'fail'|'blocked', summary=...{files_part}{ev_part})."
    )
    lines.append(
        f"- One-call finish: {one_call}."
    )
    lines.append(comm_tip)
    lines.append(craft_line)
    if not push_only:
        lines.append(
            "- Read shared commands/contracts with hive_memory(action='query'), message teammates with "
            "hive_post(to='@name', message=...), or set decision=True if blocked."
        )
    lines.append("- Ending your turn pauses your session until someone addresses you.")
    return "\n".join(line for line in lines if line)


def compose(ctx: dict[str, Any] | None = None, **overrides: Any) -> str:
    """Render a Worker seat packet (header + sections + guidance)."""
    c = {**(ctx or {}), **overrides}
    non_code = bool(c.get("is_non_code")) or bool(c.get("folderless"))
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
    acceptance = _s(c.get("acceptance"))
    if acceptance:
        parts.append(f"Acceptance:\n{acceptance}")
    allowed_paths = [str(p) for p in (c.get("allowed_paths") or []) if str(p).strip()]
    if allowed_paths:
        label = "Outputs" if non_code else "Editable paths"
        parts.append(f"{label}: {', '.join(allowed_paths[:16])}")
    scratch_dir = _s(c.get("scratch_dir"))
    if scratch_dir:
        parts.append(f"Working directory: {scratch_dir}")
    out_of_scope = _s(c.get("out_of_scope"))
    if out_of_scope:
        parts.append(f"Out of scope: {out_of_scope}")
    checks = _s(c.get("acceptance_cmd"))
    if checks and not non_code:
        parts.append(f"Checks: {checks}")
    for extra in c.get("extra_sections") or []:
        if str(extra or "").strip():
            parts.append(str(extra).strip())
    parts.append(guidance(c))
    text = "\n\n".join(p for p in parts if p)
    if non_code:
        text = strip_code_jargon(text)
    return text


__all__ = [
    "SEAT",
    "CODE_JARGON_RE",
    "NON_CODE_ROLES",
    "compose",
    "guidance",
    "has_code_jargon",
    "header",
    "strip_code_jargon",
]
