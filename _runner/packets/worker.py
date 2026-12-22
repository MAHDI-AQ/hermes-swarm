"""Wave 28.18 — Worker agent packet composer (zero git/pytest jargon in non-code scopes)."""

from __future__ import annotations

import json
import re
from pathlib import Path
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


_USER_SPEC_HEADER_RE = re.compile(
    r"^\s*(?:goal|assignment|constraints|acceptance|specification|task)\s*:",
    re.IGNORECASE,
)
_SECTION_HEADER_RE = re.compile(
    r"^(?:#{1,6}\s|\[Stratum\s|<untrusted_repo_content|</untrusted_repo_content|"
    r"(?:workstream|editable paths|outputs|review scope|write permissions|"
    r"scratch directory|workspace root|working directory|out of scope|checks|"
    r"attached images|oracle|upstream|pushed steers|prior feedback|shared notes|"
    r"active hive_memory facts|workspace files|hygiene|proof|compass|brain\b|"
    r"how to finish|how your\b|verification|coordinator scaling|rubric|"
    r"requirement checks|cohesion & operability|contract required fields|"
    r"contract schema fields|submit requirements|cache-affinity|"
    r"read-only helper|helper kind|you are @)\b)",
    re.IGNORECASE,
)


def strip_code_jargon(text: Any) -> str:
    """Drop software-checkout jargon from plugin boilerplate while preserving user spec sections."""
    out: list[str] = []
    in_user_spec = False
    for raw in str(text or "").splitlines():
        line = raw
        stripped = line.strip()
        if not stripped:
            out.append(line)
            continue
        if _USER_SPEC_HEADER_RE.match(stripped):
            in_user_spec = True
            out.append(line)
            continue
        if _SECTION_HEADER_RE.match(stripped):
            in_user_spec = False
        if in_user_spec:
            out.append(line)
            continue
        if has_code_jargon(line):
            # Keep the informational frame for an acceptance/checks line without the jargon.
            if stripped.lower().startswith(("checks:", "acceptance check", "- checks:")):
                out.append("Checks: follow the acceptance criteria above.")
            continue
        out.append(line)
    cleaned = "\n".join(out)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def _format_submit_requirements(ctx: dict[str, Any]) -> str:
    """Build a compact 1-line submit requirements hint only when enforced for this step."""
    req_fields: list[str] = []
    for src in (ctx.get("required_fields"),):
        if isinstance(src, (list, tuple)):
            for item in src:
                s = _flat(item, 48)
                if s and s not in req_fields:
                    req_fields.append(s)
    schema = ctx.get("contract_schema")
    schema_fields: list[str] = []
    if isinstance(schema, dict):
        for item in schema.get("required") or ():
            s = _flat(item, 48)
            if s and s not in req_fields:
                req_fields.append(s)
        props = schema.get("properties")
        if isinstance(props, dict):
            for k in props.keys():
                s = _flat(k, 48)
                if s and s not in req_fields and s not in schema_fields:
                    schema_fields.append(s)
    parts: list[str] = []
    if req_fields:
        parts.append("required_fields=" + ",".join(req_fields[:10]))
    if schema_fields:
        parts.append("contract_schema=" + ",".join(schema_fields[:10]))
    if str(ctx.get("oracle_type") or "").strip().lower() == "citations":
        parts.append("claims=[{text, source}]")
    lease_dir = _s(ctx.get("lease_dir"))
    if lease_dir:
        cl_path = Path(lease_dir) / "CHECKLIST.json"
        try:
            if cl_path.is_file():
                raw_cl = json.loads(cl_path.read_text(encoding="utf-8", errors="replace"))
                if isinstance(raw_cl, dict):
                    raw_cl = raw_cl.get("items") or raw_cl.get("checklist") or []
                pending: list[str] = []
                if isinstance(raw_cl, list):
                    for it in raw_cl:
                        if isinstance(it, dict):
                            if it.get("done") or it.get("completed"):
                                continue
                            lbl = _flat(it.get("item") or it.get("label") or it.get("text") or "", 48)
                        else:
                            lbl = _flat(it, 48)
                        if lbl:
                            pending.append(lbl)
                if pending:
                    parts.append("checklist=" + "; ".join(pending[:5]))
        except Exception:
            pass
    if not parts:
        return ""
    return "Submit requirements: " + " | ".join(parts) + "."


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
    lines.append(
        f"- Finish: hive_submit(outcome='done'|'blocked', summary=...{files_part}{ev_part}, "
        "facts=[{key, value, kind?}]) (key slug: letters/digits/_.:/-)."
    )
    submit_req = _format_submit_requirements(c)
    if submit_req:
        lines.append(submit_req)
    lines.append("- Deliverable hygiene: never put internal @handles or (Step N) tokens in user-facing deliverables.")
    if push_only:
        lines.append("- Pushed context: do not poll the board; hive_post only for blockers.")
    else:
        lines.append(
            "- Facts: hive_memory(action='query'); consume via subscribe_facts/depends_on. "
            "Message via hive_post(to='@name', ...); set decision=True if blocked."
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
