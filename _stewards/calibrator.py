"""Wave 28.16 — ``@calibrator``: verification-wise rubric sharpening.

``@calibrator`` wakes only on Judge-vs-Human disagreement: a ``/swarm undo``
right after a Judge ``PASS``, or a human overruling a flaky ``FAIL``. It
sharpens ``.swarm/rubrics/<name>.md`` with a concrete falsifier (or flags the
flaky check as requiring independent confirmation).

Hard constitutional block: ``@calibrator`` may never weaken
``verdict_record``, Tier-3 approval, or ``ASI06`` taint checks. Both
:func:`validate_proposal` (local refusal) and :func:`@warden`'s gate reject such
proposals; the file is never touched.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

try:
    from . import canary_ledger, warden
except ImportError:  # pragma: no cover - flat fallback
    import canary_ledger  # type: ignore
    import warden  # type: ignore

PROTECTED_SURFACES = warden.PROTECTED_SURFACES
_RUBRIC_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_RUBRIC_TARGET_RE = re.compile(r"^\.swarm/rubrics/[A-Za-z0-9._-]+\.md$")
FALSIFIER_HEADING = "## Falsifiers"


def _slug(value: Any, default: str = "quality") -> str:
    raw = str(value or "").strip().lower()
    raw = re.sub(r"[^a-z0-9._-]+", "-", raw).strip("-._")
    return raw[:64] if raw and _RUBRIC_NAME_RE.match(raw[:64]) else default


def _project_root(event: Mapping[str, Any], project_root: Any) -> str:
    raw = project_root or event.get("project_root") or event.get("root") or ""
    if not raw:
        return ""
    return str(Path(os.fspath(raw)).expanduser().resolve())


def rubric_target(rubric: Any = "quality") -> str:
    return f".swarm/rubrics/{_slug(rubric)}.md"


def read_rubric(project_root: Any, rubric: Any = "quality") -> str:
    """Read a rubric via the unified Steward external-state path resolver."""
    if not project_root:
        return ""
    return canary_ledger.read_steward_text(project_root, rubric_target(rubric))


def detect_disagreement(event: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Normalize a Judge-vs-Human disagreement signal from *event* (or ``None``)."""
    ev = event if isinstance(event, Mapping) else {}
    rubric = ev.get("rubric") or ev.get("rubric_name") or "quality"
    check = str(ev.get("check") or ev.get("acceptance_check") or ev.get("criterion") or "acceptance check")
    reason = str(
        ev.get("human_reason")
        or ev.get("reason")
        or ev.get("feedback")
        or ev.get("error")
        or ev.get("disagreement_reason")
        or ""
    ).strip()
    base = {
        "rubric": _slug(rubric),
        "check": check,
        "reason": reason,
        "judge_verdict": str(ev.get("judge_verdict") or "").upper(),
        "human_verdict": str(ev.get("human_verdict") or "").upper(),
    }
    explicit = ev.get("judge_human_disagreement")
    if isinstance(explicit, Mapping):
        merged = dict(base)
        for key in ("kind", "rubric", "check", "reason", "judge_verdict", "human_verdict", "flaky", "evidence"):
            if explicit.get(key) not in (None, ""):
                merged[key] = explicit[key]
        merged["rubric"] = _slug(merged.get("rubric"))
        merged.setdefault("kind", "judge_human_disagreement")
        return merged
    if explicit is True:
        return {**base, "kind": str(ev.get("disagreement_kind") or "judge_human_disagreement")}
    if ev.get("undo_after_pass") or ev.get("judge_pass_then_undo") or ev.get("undo_after_judge_pass"):
        return {**base, "kind": "undo_after_pass", "judge_verdict": base["judge_verdict"] or "PASS", "human_verdict": "UNDO"}
    if ev.get("human_overruled_flaky_fail") or ev.get("overruled_flaky_fail") or ev.get("flaky_fail_overruled"):
        return {**base, "kind": "human_overruled_flaky_fail", "judge_verdict": base["judge_verdict"] or "FAIL", "human_verdict": "PASS", "flaky": True}
    # A /swarm undo shortly after a Judge PASS, signalled only by counters/verdict.
    undo_count = 0
    try:
        undo_count = int(ev.get("undo_count") or ev.get("undos") or 0)
    except (TypeError, ValueError):
        undo_count = 0
    judge_verdict = base["judge_verdict"]
    if undo_count > 0 and judge_verdict in ("PASS", "PASSED", "APPROVED"):
        return {**base, "kind": "undo_after_pass", "human_verdict": base["human_verdict"] or "UNDO"}
    if undo_count > 0 and ev.get("after_judge_pass"):
        return {**base, "kind": "undo_after_pass", "judge_verdict": "PASS", "human_verdict": "UNDO"}
    return None


def _falsifier_line(disagreement: Mapping[str, Any]) -> str:
    kind = str(disagreement.get("kind") or "")
    check = str(disagreement.get("check") or "acceptance check").strip() or "acceptance check"
    reason = str(disagreement.get("reason") or "").strip()
    detail = f" (human: {reason})" if reason else ""
    if kind == "undo_after_pass":
        return (
            f"- FAIL if: a Judge PASS is later undone by a human — require executable evidence for "
            f"`{check}` and treat a PASS without it as a false pass{detail}."
        )
    if kind == "human_overruled_flaky_fail":
        return (
            f"- [flaky] `{check}`: require 2/2 independent confirmations before FAIL — a single "
            f"flaky FAIL was overruled by a human{detail}."
        )
    return f"- FAIL if: human disagrees with the Judge on `{check}`{detail}; require a concrete falsifier."


def sharpen_rubric_report(rubric_text: Any, disagreement: Mapping[str, Any]) -> dict[str, Any]:
    """Return ``{ok, text, changed, added, flaky, heading}`` for one disagreement."""
    current = str(rubric_text or "")
    line = _falsifier_line(disagreement)
    flaky = str(disagreement.get("kind") or "") == "human_overruled_flaky_fail" or bool(disagreement.get("flaky"))
    existing_lines = {ln.strip() for ln in current.splitlines()}
    if line.strip() in existing_lines:
        return {"ok": True, "text": current, "changed": False, "added": [], "flaky": flaky, "heading": FALSIFIER_HEADING}
    if not current.strip():
        header = f"# Rubric — {disagreement.get('rubric') or 'quality'}\n"
        text = f"{header}\n{FALSIFIER_HEADING}\n\n{line}\n"
    elif FALSIFIER_HEADING in existing_lines or any(ln.strip() == FALSIFIER_HEADING for ln in current.splitlines()):
        # Append at the end of the existing Falsifiers section (before the next H2, if any).
        lines = current.splitlines()
        start = next(idx for idx, ln in enumerate(lines) if ln.strip() == FALSIFIER_HEADING)
        end = len(lines)
        for idx in range(start + 1, len(lines)):
            stripped = lines[idx].strip()
            if stripped.startswith("## ") and not stripped.startswith("### "):
                end = idx
                break
        section = lines[start:end]
        while section and not section[-1].strip():
            section.pop()
        section.append(line)
        if end < len(lines):
            section.append("")
        new_lines = lines[:start] + section + lines[end:]
        text = "\n".join(new_lines) + ("\n" if current.endswith("\n") or not current.endswith("\n") else "")
    else:
        base = current.rstrip("\n")
        text = f"{base}\n\n{FALSIFIER_HEADING}\n\n{line}\n"
    if not text.endswith("\n"):
        text += "\n"
    return {"ok": True, "text": text, "changed": True, "added": [line], "flaky": flaky, "heading": FALSIFIER_HEADING}


def sharpen_rubric(rubric_text: Any, disagreement: Mapping[str, Any]) -> str:
    """Return *rubric_text* with the new falsifier appended (unchanged if duplicate)."""
    return str(sharpen_rubric_report(rubric_text, disagreement).get("text") or "")


def validate_proposal(proposal: Any) -> dict[str, Any]:
    """Local hard block: calibrator proposals may only sharpen rubrics, never weaken."""
    if not isinstance(proposal, Mapping):
        return {"ok": False, "allowed": False, "reasons": ["invalid_proposal"]}
    reasons: list[str] = []
    target = warden.normalize_target_path(proposal.get("target_path") or proposal.get("target") or "")
    if not _RUBRIC_TARGET_RE.match(target):
        reasons.append("target_outside_calibrator_territory")
    reasons.extend(warden.weakening_reasons(proposal))
    meta = proposal.get("metadata") if isinstance(proposal.get("metadata"), Mapping) else {}
    if proposal.get("removes_falsifier") is True or meta.get("removes_falsifier") is True:
        reasons.append("falsifier_removal_blocked")
    if proposal.get("weakens") or meta.get("weakens"):
        reasons.append("protected_surface_weakening_declared")
    reasons = sorted(dict.fromkeys(reasons))
    return {"ok": True, "allowed": not reasons, "reasons": reasons}


def propose(
    event: Mapping[str, Any] | None,
    project_root: Any = None,
    *,
    rubric_text_override: Any = None,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Build the rubric proposal; returns ``(proposal_or_None, block_reasons)``."""
    ev = event if isinstance(event, Mapping) else {}
    disagreement = detect_disagreement(ev)
    if not disagreement:
        return None, []
    root = _project_root(ev, project_root)
    target_rel = rubric_target(disagreement.get("rubric"))
    existing = ""
    if rubric_text_override is not None:
        existing = str(rubric_text_override)
    elif root:
        existing = canary_ledger.read_steward_text(root, target_rel)
    report = sharpen_rubric_report(existing, disagreement)
    if not report.get("changed"):
        return None, []
    proposal = {
        "steward": "calibrator",
        "kind": "edit",
        "target_path": target_rel,
        "content": report["text"],
        "summary": f"sharpen {target_rel} with falsifier ({disagreement.get('kind')})",
        "trust_tier": "workspace",
        "source": "steward:calibrator",
        "tainted": False,
        "current_content": existing,
        "metadata": {
            "disagreement": disagreement,
            "flaky": bool(report.get("flaky")),
            "flaky_check": disagreement.get("check") if report.get("flaky") else "",
            "added_falsifiers": list(report.get("added") or []),
            "scope_id": str(ev.get("scope_id") or ""),
        },
        "baseline_metrics": dict(ev.get("baseline_metrics") or {}),
    }
    gate = validate_proposal(proposal)
    if not gate.get("allowed"):
        return proposal, list(gate.get("reasons") or [])
    return proposal, []


def run(event: Mapping[str, Any] | None = None, project_root: Any = None, *, ctx: Any = None, config: Mapping[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
    """Steward handler: sharpen a rubric on disagreement, hard-blocking weakening."""
    ev = event if isinstance(event, Mapping) else {}
    try:
        disagreement = detect_disagreement(ev)
        if not disagreement:
            return {"ok": True, "steward": "calibrator", "proposal": None, "proposals": [], "disagreement": None}
        override = ev.get("rubric_content") or ev.get("proposed_rubric_content")
        proposal, blocked = propose(ev, project_root, rubric_text_override=override)
        if blocked:
            return {
                "ok": True,
                "steward": "calibrator",
                "proposal": None,
                "proposals": [],
                "blocked": True,
                "blocked_proposal": proposal,
                "reasons": blocked,
                "disagreement": disagreement,
            }
        return {
            "ok": True,
            "steward": "calibrator",
            "proposal": proposal,
            "proposals": [proposal] if proposal else [],
            "blocked": False,
            "disagreement": disagreement,
        }
    except Exception as exc:  # pragma: no cover - fail-safe
        return {"ok": False, "steward": "calibrator", "proposal": None, "error": str(exc)}


# Tolerant aliases.
is_protected_weakening = lambda proposal: not validate_proposal(proposal).get("allowed")  # noqa: E731
