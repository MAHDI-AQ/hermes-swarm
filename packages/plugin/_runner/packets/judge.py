"""Wave 28.18 — Judge seat packet composer (candidate cwd, diff + tamper alert, rubric/oracle, blinding)."""

from __future__ import annotations

import re
from typing import Any

SEAT = "judge"

DEFAULT_RUBRIC: tuple[str, ...] = (
    "The change satisfies the stated acceptance criteria (not just the author's summary).",
    "Checks actually ran on the candidate tree and their evidence matches the candidate SHA.",
    "No test weakening, skipped assertions, or hidden regressions were introduced.",
    "Edge cases and failure paths named by the spec were exercised independently.",
)

_MAKER_PROSE_RE = re.compile(
    r"^\s*(?:maker summary|builder claims|author rationale|why it works|rationale|note to reviewer)\s*:",
    re.IGNORECASE,
)
_MAKER_PROSE_INLINE_RE = re.compile(
    r"\b(?:maker summary|builder claims|author rationale|why it works)\b\s*:?",
    re.IGNORECASE,
)


def _s(value: Any, limit: int = 8000) -> str:
    text = str(value or "").strip()
    return text[:limit] if limit else text


def _listify(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (list, tuple, set)):
        return [str(x).strip() for x in value if str(x or "").strip()]
    return [str(value).strip()] if str(value).strip() else []


def blind_maker_rationale(text: Any) -> str:
    """Strip persuasive maker commentary so a judge verifies purely from spec, diff, and checks."""
    kept: list[str] = []
    for raw in str(text or "").splitlines():
        if _MAKER_PROSE_RE.match(raw):
            continue
        cleaned = _MAKER_PROSE_INLINE_RE.sub("", raw)
        if cleaned.strip():
            kept.append(cleaned.rstrip())
    return "\n".join(kept).strip()


def header(ctx: dict[str, Any] | None = None, **_: Any) -> str:
    c = dict(ctx or {})
    lane_key = _s(c.get("lane_key")) or "verifier"
    role = _s(c.get("role")) or "verifier"
    return f"You are @{lane_key} ({role})."


def guidance(ctx: dict[str, Any] | None = None, **overrides: Any) -> str:
    c = {**(ctx or {}), **overrides}
    can_write = bool(c.get("can_write", False))
    is_blinded = bool(c.get("is_blinded", True))
    target_hint = _s(c.get("target_hint")).lstrip("@")
    target_part = f", target='@{target_hint}'" if target_hint else ""
    scratch_dir = _s(c.get("scratch_dir"))
    ro_shell_line = (
        "- Read-only assignment: do NOT write or modify files, redirect shell output, or launch background '&' commands.\n"
        if not can_write
        else ""
    )
    blind_note = (
        "- Blinded review: rely strictly on the specification, deliverables/diff, and live checks (run adversarial edge cases yourself without trusting peer summaries).\n"
        if is_blinded
        else "- Inspect the deliverables independently without editing owned work files and run relevant verification checks.\n"
    )
    scratch_line = (
        ro_shell_line
        if not can_write
        else f"- Use {scratch_dir} for any temporary scripts or screenshots, "
    )
    return (
        "How to finish:\n"
        + blind_note
        + scratch_line
        + ("submit your findings via " if not can_write else "and submit your findings via ")
        + f"hive_submit(outcome='pass'|'fail'|'needs_info'{target_part}, summary=..., evidence=[...], attachments=[...]).\n"
        "- If you hit a blocker or need missing context, ask via hive_post(to='coordinator', decision=True, message=...).\n"
        "- Ending your turn waits for updates until someone addresses you."
    )


def review_sections(ctx: dict[str, Any] | None = None, **overrides: Any) -> list[str]:
    """Render review-brief sections from structured context (cwd, diff, tamper, rubric, oracle)."""
    c = {**(ctx or {}), **overrides}
    sections: list[str] = []
    is_blinded = bool(c.get("is_blinded", True))
    cwd = _s(c.get("cwd") or c.get("judge_cwd") or c.get("worktree_path"))
    base = _s(c.get("base_sha"))
    cand = _s(c.get("candidate_sha"))
    tree_lines: list[str] = []
    if cwd:
        tree_lines.append(f"- Candidate/integrate tree cwd: {cwd}")
    if base or cand:
        tree_lines.append(f"- Range under review: base..candidate ({base or '(unknown)'}..{cand or '(unknown)'})")
    if tree_lines:
        sections.append("Review tree:\n" + "\n".join(tree_lines))

    diff_text = str(c.get("diff") or "")
    if diff_text.strip():
        sections.append("Unified diff (base..candidate):\n```diff\n" + diff_text.strip()[:24000] + "\n```")

    tamper = c.get("test_tamper") or c.get("tamper_findings")
    tamper_list = _listify(tamper)
    if tamper_list:
        banner = ["Test-Tamper Alert — [TEST-TAMPER ALERT] test changes can hide regressions:"]
        banner.extend(f"- {item}" for item in tamper_list[:8])
        banner.append("- Confirm every test edit is legitimate before PASS; deleted assertions or new skips are a FAIL.")
        sections.append("\n".join(banner))
    elif c.get("tamper_checked"):
        sections.append("Test-Tamper Alert: test integrity scan ran — no test weakening detected.")

    rubric = _listify(c.get("rubric") or c.get("rubric_items")) or list(DEFAULT_RUBRIC)
    sections.append(
        "Rubric:\n" + "\n".join(f"{i + 1}. {item}" for i, item in enumerate(rubric[:8]))
    )

    oracle = _listify(c.get("oracle") or c.get("oracle_cmd") or c.get("acceptance_cmd"))
    if oracle:
        sections.append("Oracle:\n" + "\n".join(f"- {item}" for item in oracle[:6]))

    objective = _s(c.get("objective"))
    if objective:
        if is_blinded:
            objective = blind_maker_rationale(objective)
        if objective:
            sections.append(f"Specification:\n{objective}")
    return sections


def compose(ctx: dict[str, Any] | None = None, **overrides: Any) -> str:
    """Render a full Judge packet: header, tree/diff/tamper, rubric/oracle, blinded guidance."""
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
        spec = blind_maker_rationale(objective) if bool(c.get("is_blinded", True)) else objective
        if spec:
            parts.append(f"Assignment:\n{spec}")
    for extra in c.get("extra_sections") or []:
        if str(extra or "").strip():
            parts.append(str(extra).strip())
    parts.extend(review_sections(c))
    parts.append(guidance(c))
    return "\n\n".join(p for p in parts if p)


__all__ = [
    "SEAT",
    "DEFAULT_RUBRIC",
    "blind_maker_rationale",
    "compose",
    "guidance",
    "header",
    "review_sections",
]
