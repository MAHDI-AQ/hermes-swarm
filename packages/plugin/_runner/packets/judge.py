"""Wave 28.18 — Judge seat packet composer (candidate cwd, diff + tamper alert, rubric/oracle, blinding)."""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

SEAT = "judge"

DEFAULT_RUBRIC: tuple[str, ...] = (
    "The change satisfies the stated acceptance criteria (not just the author's summary).",
    "Checks actually ran on the candidate tree and their evidence matches the candidate SHA.",
    "No test weakening, skipped assertions, or hidden regressions were introduced.",
    "Edge cases and failure paths named by the spec were exercised independently.",
)

#: Wave 29.4 — source clauses the verifier must falsify, not merely re-test.
OBLIGATION_FALSIFICATION_CLASSES: tuple[str, ...] = (
    "Precedence & Ordering Rules (check A before B)",
    "Init, Runtime & Storage Invariants (pragmas, env, SIGTERM)",
    "Negative Constraints & Output Escaping (never emit X)",
    "Concurrency & Idempotency Under Contention (parallel writes, dup keys)",
    "Quantitative, Citation & Completeness Rules (math, sections, CLI flags)",
)

#: Wave 29.4 — mandatory cohesion & operability gate for single- and multi-builder deliverables.
COHESION_CHECKLIST: tuple[str, ...] = (
    "Consistent architecture, module boundaries and naming across files.",
    "Clean error envelopes; zero dead or duplicated helpers between modules.",
    "README / CLI operability commands verified by actual execution.",
    ">=2 builders with seams: run the fast 1-turn Cohesion Finisher before PASS.",
)

#: Wave 30.1B — compact static precedence line (kept short to preserve shared prefix share).
MULTI_VIOLATION_PRECEDENCE_RULE = (
    "- Multi-violation precedence: when one input breaks two rules at once, verify the checks run in "
    "the spec's exact sequential order (first violated rule wins), not a pre-scan for a later rule."
)


def _parallel_verify_module() -> Any:
    """Lazy-load ``_runner/parallel_verify.py`` (fail-safe in partial installs)."""
    try:
        from .. import parallel_verify as mod  # type: ignore

        return mod
    except Exception:
        pass
    try:
        with contextlib.suppress(Exception):
            return importlib.import_module("parallel_verify")
    except Exception:
        pass
    try:
        path = Path(__file__).resolve().parent.parent / "parallel_verify.py"
        if path.is_file():
            spec = importlib.util.spec_from_file_location("_parallel_verify_judge_mod", path)
            if spec is not None and spec.loader is not None:
                mod = importlib.util.module_from_spec(spec)
                sys.modules["_parallel_verify_judge_mod"] = mod
                spec.loader.exec_module(mod)
                return mod
    except Exception:
        pass
    return None


def _render_precomputed_bundle(raw: Any) -> str:
    """Render the dynamic pre-computed verify bundle section (appended AFTER static gates)."""
    if raw is None:
        return ""
    try:
        mod = _parallel_verify_module()
        if mod is not None:
            text = str(mod.render_verify_bundle(raw) or "")
            if text:
                return text
    except Exception:
        pass
    try:
        fields = raw
        if isinstance(raw, dict) and isinstance(raw.get("precomputed_verify_bundle"), dict):
            fields = raw.get("precomputed_verify_bundle")
        if hasattr(raw, "builder_test_cmd"):
            fields = {
                "diff_stat": getattr(raw, "diff_stat", ""),
                "unified_diff": getattr(raw, "unified_diff", ""),
                "builder_test_cmd": getattr(raw, "builder_test_cmd", ""),
                "builder_test_rc": getattr(raw, "builder_test_rc", -1),
                "builder_test_output": getattr(raw, "builder_test_output", ""),
                "obligation_script_path": getattr(raw, "obligation_script_path", ""),
                "obligation_rc": getattr(raw, "obligation_rc", None),
                "obligation_output": getattr(raw, "obligation_output", ""),
                "tamper_warnings": list(getattr(raw, "tamper_warnings", ()) or ()),
            }
        if not isinstance(fields, dict) or not fields:
            return ""
        lines = [
            "Precomputed Verify Bundle — ALREADY EXECUTED IN PYTHON (0 LLM tokens):",
            "Directive: unit tests, obligation probe and unified diff are ALREADY executed below. "
            "Do NOT re-read unchanged files, do NOT re-run already-green test suites unless testing one "
            "uncovered edge hypothesis, and do NOT build massive secondary fuzzers when obligations are proven. "
            "Audit the diff against the spec in 1-3 tool calls max and call hive_submit(verdict=...).",
        ]
        if str(fields.get("diff_stat") or "").strip():
            lines.append("Diff stat (ALREADY EXECUTED IN PYTHON):\n" + str(fields.get("diff_stat"))[:4000])
        if str(fields.get("unified_diff") or "").strip():
            lines.append(
                "Unified diff base..candidate (ALREADY EXECUTED IN PYTHON):\n```diff\n"
                + str(fields.get("unified_diff"))[:20000]
                + "\n```"
            )
        if str(fields.get("builder_test_cmd") or "").strip():
            rc = fields.get("builder_test_rc", -1)
            status = "GREEN (rc=0)" if rc == 0 else f"FAILED (rc={rc})"
            lines.append(
                f"Builder tests (ALREADY EXECUTED IN PYTHON): {status}\n$ {fields.get('builder_test_cmd')}"
                + (f"\n{str(fields.get('builder_test_output') or '')[:6000]}" if fields.get("builder_test_output") else "")
            )
        if str(fields.get("obligation_script_path") or "").strip():
            rc = fields.get("obligation_rc")
            status = "GREEN (rc=0)" if rc == 0 else f"FAILED (rc={rc})"
            lines.append(
                f"Obligation probe (ALREADY EXECUTED IN PYTHON): {status}\n$ python obligation_probe.py <candidate_dir>"
                + (f"\n{str(fields.get('obligation_output') or '')[:6000]}" if fields.get("obligation_output") else "")
            )
        warnings = fields.get("tamper_warnings") or []
        if isinstance(warnings, str):
            warnings = [warnings] if warnings.strip() else []
        warning_list = [str(w) for w in warnings if str(w or "").strip()] if isinstance(warnings, (list, tuple)) else []
        if warning_list:
            lines.append(
                "[TEST-TAMPER ALERT] test integrity scan findings (ALREADY EXECUTED IN PYTHON):\n"
                + "\n".join(f"- {w}" for w in warning_list[:8])
            )
        return "\n\n".join(lines)
    except Exception:
        return ""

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

    # Wave 29.4 — Source-Obligation Falsification Matrix.
    obligations = c.get("obligations") or c.get("source_obligations") or c.get("obligation_matrix")
    obligation_lines: list[str] = [
        "Obligation Falsification Matrix — falsify pinned clauses, not just happy paths:",
        "Classes: " + "; ".join(OBLIGATION_FALSIFICATION_CLASSES) + ".",
        "- Map every high-risk clause of the pinned verbatim source spec to a concrete adversarial probe; for shared state/DB/files include a real concurrent contention probe (parallel writers, duplicate keys, idempotency).",
        "- On any violated clause submit FAIL with verdict_data={failed_checks, falsifier:'<file>:<line> — observed vs clause', source_clause}; never PASS without a direct falsifying check.",
    ]
    if isinstance(obligations, (list, tuple)) and obligations:
        obligation_lines.append("Extracted source obligations:")
        obligation_lines.append(MULTI_VIOLATION_PRECEDENCE_RULE)
        for ob in obligations[:12]:
            if isinstance(ob, dict):
                loc = f"{ob.get('source') or 'spec'}:{ob.get('line') or '?'}"
                obligation_lines.append(
                    f"- [{ob.get('id') or 'OB'}] ({ob.get('class') or 'obligation'}) {ob.get('clause') or ''} ({loc})".strip()
                )
            elif str(ob or "").strip():
                obligation_lines.append(f"- {str(ob).strip()[:400]}")
    gaps = c.get("untested_obligations") or c.get("obligation_gaps")
    if isinstance(gaps, (list, tuple)) and gaps:
        obligation_lines.append("Obligations with no direct assertion in builder tests (probe these first):")
        for gap in gaps[:8]:
            if isinstance(gap, dict):
                obligation_lines.append(
                    f"- [{gap.get('id') or 'OB'}] {gap.get('clause') or str(gap)[:240]}"
                )
            else:
                obligation_lines.append(f"- {str(gap)[:240]}")
    findings = c.get("obligation_findings") or c.get("falsifiers") or c.get("obligation_falsifiers")
    if isinstance(findings, (list, tuple)) and findings:
        obligation_lines.append("Existing falsifiers / failed obligations (do not ignore):")
        for item in findings[:8]:
            if isinstance(item, dict):
                obligation_lines.append(
                    f"- {item.get('file') or '?'}:{item.get('line') or '?'} — {item.get('detail') or item.get('falsifier') or item}"
                )
            else:
                obligation_lines.append(f"- {str(item)[:400]}")
    sections.append("\n".join(obligation_lines))

    # Wave 29.4 — Cohesion & Operability Checklist.
    cohesion_lines: list[str] = ["Cohesion & Operability Checklist:"]
    cohesion_lines.extend(f"- {item}" for item in COHESION_CHECKLIST)
    builders_n = int(c.get("builders_in_round") or c.get("builders_count") or c.get("builder_count") or 0)
    if builders_n >= 2:
        cohesion_lines.append(
            f"- Multi-builder deliverable: {builders_n} builders contributed this round — inspect cross-module seams before PASS."
        )
    finisher = c.get("cohesion_finisher")
    if isinstance(finisher, dict) and finisher.get("needed"):
        brief = str(finisher.get("brief") or "Fix only the identified style/doc/dead/duplicated seams in one fast turn.")[:1200]
        cohesion_lines.append("Fast 1-turn Cohesion Finisher (required before PASS):\n" + brief)
    elif bool(c.get("cohesion_finisher_needed")):
        cohesion_lines.append(
            "Fast 1-turn Cohesion Finisher (required before PASS): fix the reported seams, then re-verify with no behavior change."
        )
    cohesion_report = c.get("cohesion")
    if isinstance(cohesion_report, dict):
        issues = cohesion_report.get("issues") or []
        if issues:
            cohesion_lines.append("Cohesion / operability findings:")
            for item in issues[:8]:
                if isinstance(item, dict):
                    cohesion_lines.append(
                        f"- {item.get('file') or '?'}:{item.get('line') or '?'} — {item.get('detail') or item.get('type')}"
                    )
                else:
                    cohesion_lines.append(f"- {str(item)[:300]}")
        readme_cmds = cohesion_report.get("readme_commands")
        if isinstance(readme_cmds, dict) and readme_cmds.get("failed"):
            cohesion_lines.append("README commands that failed execution:")
            for rec in (readme_cmds.get("failed") or [])[:4]:
                if isinstance(rec, dict):
                    cohesion_lines.append(f"- `{rec.get('command')}` (exit {rec.get('returncode')})")
    sections.append("\n".join(cohesion_lines))

    oracle = _listify(c.get("oracle") or c.get("oracle_cmd") or c.get("acceptance_cmd"))
    if oracle:
        sections.append("Oracle:\n" + "\n".join(f"- {item}" for item in oracle[:6]))

    objective = _s(c.get("objective"))
    if objective:
        if is_blinded:
            objective = blind_maker_rationale(objective)
        if objective:
            sections.append(f"Specification:\n{objective}")

    # Wave 30.1B — dynamic pre-computed verify bundle, appended AFTER the static gates.
    raw_bundle = c.get("precomputed_verify_bundle")
    if raw_bundle is None:
        raw_bundle = c.get("verify_bundle")
    if raw_bundle is not None:
        bundle_section = _render_precomputed_bundle(raw_bundle)
        if bundle_section:
            sections.append(bundle_section)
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
    "OBLIGATION_FALSIFICATION_CLASSES",
    "COHESION_CHECKLIST",
    "MULTI_VIOLATION_PRECEDENCE_RULE",
    "blind_maker_rationale",
    "compose",
    "guidance",
    "header",
    "review_sections",
]
