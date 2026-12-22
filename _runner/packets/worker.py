"""Wave 28.18 — Worker agent packet composer (zero git/pytest jargon in non-code scopes)."""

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
    lines = ["How to finish:"]
    if not can_write:
        lines.append("- Read-only assignment: do NOT write or modify files, redirect shell output, or launch background '&' commands.")
    elif non_code_scope:
        where = f" (use {scratch_dir} for working notes or draft assets)" if scratch_dir else ""
        lines.append(f"- Deliver only the outputs named in your assignment{where}.")
    else:
        lines.append(f"- Own paths only; temp {_temp_noun(c)} in {scratch_dir}.")
    if non_code_scope:
        lines.append(
            "- Craft: batch coherent work in few turns covering explicit requirements/edge cases without padding. "
            "Retries: address only reported blocking defects + affected sections/smoke (no polish churn)."
        )
    else:
        check_phrase = (
            f"run `{_flat(acceptance_cmd, 120)}` in consolidated passes"
            if acceptance_cmd
            else "run checks in consolidated passes"
        )
        lines.append(
            "- Craft: batch whole modules; proportional high-signal tests for requirements/edge cases without padding; "
            f"{check_phrase}. Retries: patch only reported blocking defects + affected checks/smoke (no polish churn)."
        )
    ev_part = ", evidence=[...]" if (acceptance_cmd or requires_evidence) and not non_code_scope else ""
    files_part = "" if non_code_scope else ", files=[...]"
    lines.append(f"- Finish: hive_submit(outcome='done'|'blocked', summary=...{files_part}{ev_part}).")
    lines.append("- Deliverable hygiene: never put internal @handles or (Step N) tokens in user-facing deliverables.")
    if push_only:
        lines.append("- Pushed context: do not poll the board; hive_post only for blockers.")
    else:
        lines.append(
            "- Query facts via hive_memory(action='query'), emit canonical numbers/contracts via facts=[...] (or subscribe_facts / depends_on producer), message via hive_post(to='@name', ...), "
            "and set decision=True if blocked."
        )
    lines.append("- End turn to pause.")
    return "\n".join(lines)

def compose(ctx: dict[str, Any] | None = None, **overrides: Any) -> str:
    """Render a Worker agent packet (header + sections + guidance)."""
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
    root_dir = _s(c.get("worktree_path") or c.get("workspace_root") or c.get("deliverable_root") or c.get("project_root"))
    has_root_extra = any("workspace root" in str(e).lower() for e in (c.get("extra_sections") or ()))
    if root_dir and root_dir != scratch_dir and not has_root_extra:
        can_write = bool(c.get("can_write", True))
        if non_code and not can_write:
            parts.append(f"Workspace root (read-only): {root_dir}")
        elif not can_write:
            parts.append(f"Workspace root (DELIVERABLE_ROOT, read-only): {root_dir}")
        else:
            parts.append(f"Workspace root: {root_dir} (SWARM_WORKSPACE_ROOT)")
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
