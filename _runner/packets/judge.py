"""Wave 28.18 — Judge agent packet composer (candidate cwd, diff + tamper alert, rubric/oracle, blinding)."""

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
    "Acceptance criteria met (not just author summary).",
    "Checks ran on candidate tree; evidence matches SHA.",
    "No weakened tests, skipped assertions, or regressions.",
    "Edge cases and failure paths verified independently.",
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

NON_CODE_RUBRIC: tuple[str, ...] = (
    "Acceptance criteria and required sections met (not just author summary).",
    "Sources, citations, numbers, and calculations verified independently.",
    "No unsupported claims, omitted constraints, or internal contradictions.",
    "Edge cases, counterarguments, and scope boundaries checked independently.",
)

NON_CODE_OBLIGATION_CLASSES: tuple[str, ...] = (
    "Precedence & Scope Rules (required priorities and constraints)",
    "Factual Grounding & Source Verification (citations, dates, quotes)",
    "Negative Constraints & Exclusions (never fabricate or omit X)",
    "Internal Consistency & Cross-Section Parity (no contradictions)",
    "Quantitative, Arithmetic & Completeness Rules (totals, tables, required sections)",
)

NON_CODE_COHESION_CHECKLIST: tuple[str, ...] = (
    "Consistent terminology, structure, voice, and formatting across sections.",
    "Clean synthesis; zero duplicated or conflicting claims across contributors.",
    "Tables, figures, links, and cited references verified against deliverables.",
    ">=2 contributors with seams: run a fast 1-pass editorial cohesion check before PASS.",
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
            "Audit the diff against the spec in 1-3 tool calls max and call hive_submit(outcome='pass'|'fail'|'needs_info'|'blocked', ...).",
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
    target_hint = _s(c.get("target_hint")).lstrip("@")
    target_part = f", target='@{target_hint}'" if target_hint else ""
    scratch_dir = _s(c.get("scratch_dir"))
    _role_low = _s(c.get("role")).strip().lower().lstrip("@")
    allow_scratch = bool(c.get("allow_scratch_write", _role_low != "warden")) and bool(scratch_dir)
    lines = ["How to finish:"]
    if allow_scratch:
        lines.append(
            f"- Read-only project: deliverables strictly read-only; probes/reports/logs/shots ONLY in {scratch_dir} or hive_artifact."
        )
    else:
        lines.append("- Read-only: do NOT edit files, redirect shell output, or launch background jobs (reports via hive_artifact).")
    lines.append(
        "- Bundle: <=3 probe calls (skip green re-runs/fuzzers), else one targeted evidence set."
    )
    lines.append(
        "- Severity gate: FAIL only for a concrete violation (spec bug, crash, precedence bug, "
        "broken flow, failing test, factual/math error). Never FAIL for style, nitpicks, or unrequested features — "
        "put minor nits in verdict_data.advisories=[...] on pass; re-verify only fixed defect + smoke."
    )
    lines.append(
        f"- PASS evidence: real cmd/path/exit=0 or tool output (filler \"ok\"/\"verified\" fails). "
        f"Submit once: hive_submit(outcome='pass'|'fail'|'needs_info'|'blocked'{target_part}, summary=..., evidence=[...], resolved_falsifiers=[...]). "
        "Omit verdict_data.falsifier on PASS — never put 'none' or summary prose inside falsifier."
    )
    return "\n".join(lines)

def _bundle_has_unified_diff(raw: Any) -> bool:
    """True when a precomputed verify bundle already carries a non-empty unified_diff."""
    if raw is None:
        return False
    try:
        fields = raw
        if isinstance(raw, dict) and isinstance(raw.get("precomputed_verify_bundle"), dict):
            fields = raw.get("precomputed_verify_bundle")
        if isinstance(fields, dict):
            return bool(str(fields.get("unified_diff") or "").strip())
        return bool(str(getattr(fields, "unified_diff", "") or "").strip())
    except Exception:
        return False


_WEB_UI_EXTS = frozenset({".html", ".htm", ".jsx", ".tsx", ".vue", ".svelte", ".css"})


def _has_web_ui_deliverable(ctx: dict[str, Any], raw_bundle: Any, diff_text: str) -> bool:
    """True when a code scope carries web/HTML UI deliverables requiring a headless render check."""
    if bool(ctx.get("has_web_ui")):
        return True
    vqa = ctx.get("visual_qa")
    if isinstance(vqa, dict) and vqa.get("has_ui_files"):
        return True
    if isinstance(raw_bundle, dict) and isinstance(raw_bundle.get("visual_qa"), dict) and raw_bundle["visual_qa"].get("has_ui_files"):
        return True
    if isinstance(getattr(raw_bundle, "visual_qa", None), dict) and raw_bundle.visual_qa.get("has_ui_files"):
        return True
    for key in ("review_paths", "allowed_paths", "files_changed"):
        for item in _listify(ctx.get(key)):
            low = item.strip().lower()
            if any(low.endswith(ext) for ext in _WEB_UI_EXTS):
                return True
    if diff_text:
        for line in diff_text.splitlines():
            if line.startswith("diff --git "):
                low = line.lower()
                if any(f"{ext}" in low for ext in _WEB_UI_EXTS):
                    return True
    return False


def review_sections(ctx: dict[str, Any] | None = None, **overrides: Any) -> list[str]:
    """Render review-brief sections from structured context (cwd, diff, tamper, rubric, oracle)."""
    c = {**(ctx or {}), **overrides}
    omit_specification = bool(c.pop("_omit_specification", False))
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

    raw_bundle = c.get("precomputed_verify_bundle")
    if raw_bundle is None:
        raw_bundle = c.get("verify_bundle")
    bundle_section = _render_precomputed_bundle(raw_bundle) if raw_bundle is not None else ""
    bundle_carries_diff = bool(bundle_section and _bundle_has_unified_diff(raw_bundle))

    diff_text = str(c.get("diff") or "")
    if diff_text.strip() and not bundle_carries_diff:
        sections.append("Unified diff (base..candidate):\n```diff\n" + diff_text.strip()[:24000] + "\n```")

    non_code = bool(c.get("is_non_code") or c.get("folderless"))
    default_rubric = NON_CODE_RUBRIC if non_code else DEFAULT_RUBRIC
    obligation_classes = NON_CODE_OBLIGATION_CLASSES if non_code else OBLIGATION_FALSIFICATION_CLASSES
    cohesion_checklist = NON_CODE_COHESION_CHECKLIST if non_code else COHESION_CHECKLIST

    tamper = c.get("test_tamper") or c.get("tamper_findings")
    tamper_list = _listify(tamper)
    if tamper_list:
        banner = ["[TEST-TAMPER ALERT] test changes can hide regressions:"]
        banner.extend(f"- {item}" for item in tamper_list[:8])
        banner.append("- Confirm every test edit is legitimate before PASS; deleted assertions or new skips are a FAIL.")
        sections.append("\n".join(banner))
    elif c.get("tamper_checked") and not non_code:
        sections.append("Test-Tamper Alert: test integrity scan ran — no test weakening detected.")

    rubric = _listify(c.get("rubric") or c.get("rubric_items")) or list(default_rubric)
    sections.append(
        "Rubric:\n" + "\n".join(f"{i + 1}. {item}" for i, item in enumerate(rubric[:8]))
    )

    # Wave 29.4 — Source-Obligation Falsification Matrix.
    obligations = c.get("obligations") or c.get("source_obligations") or c.get("obligation_matrix")
    obligation_lines: list[str] = [
        "Requirement Checks — verify the explicit spec clauses: " + "; ".join(item.split(" (")[0] for item in obligation_classes) + ".",
        "- On a violated clause submit FAIL with verdict_data={failed_checks, falsifier:'<file>:<line> — failing case / repro vs clause', source_clause}.",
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
    unresolved_raw = c.get("unresolved_falsifiers")
    cleared_ids: list[str] = []
    if isinstance(unresolved_raw, (list, tuple)):
        for item in unresolved_raw[:12]:
            fid = (
                str(item.get("id") or item.get("falsifier_id") or "").strip()
                if isinstance(item, dict)
                else str(item or "").strip()
            )
            if fid and fid not in cleared_ids:
                cleared_ids.append(fid[:80])
    if isinstance(findings, (list, tuple)) and findings:
        obligation_lines.append("Previously reported failing cases / repros (do not ignore):")
        for item in findings[:8]:
            if isinstance(item, dict):
                fid = str(item.get("id") or item.get("falsifier_id") or "").strip()
                if fid and fid not in cleared_ids:
                    cleared_ids.append(fid[:80])
                prefix = f"[{fid}] " if fid else ""
                obligation_lines.append(
                    f"- {prefix}{item.get('file') or '?'}:{item.get('line') or '?'} — {item.get('detail') or item.get('falsifier') or item}"
                )
            else:
                txt = str(item)[:400]
                m_id = re.match(r"^\s*\[?([A-Za-z][A-Za-z0-9_.:-]{0,31})\]?\s*[:\-]\s", txt)
                if m_id and m_id.group(1) not in cleared_ids:
                    cleared_ids.append(m_id.group(1))
                obligation_lines.append(f"- {txt}")
    if cleared_ids:
        obligation_lines.append(
            "Unresolved falsifiers to verify and pass in resolved_falsifiers=[...]: " + ", ".join(cleared_ids)
        )
    sections.append("\n".join(obligation_lines))

    # Wave 29.4 — Cohesion & Operability Checklist.
    cohesion_lines: list[str] = ["Cohesion & Operability Checklist: " + " ".join(cohesion_checklist[:3])]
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

    if not omit_specification:
        objective = _s(c.get("objective"))
        if objective:
            if is_blinded:
                objective = blind_maker_rationale(objective)
            if objective:
                sections.append(f"Specification:\n{objective}")

    # Wave 30.1B — dynamic pre-computed verify bundle, appended AFTER the static gates.
    if bundle_section:
        sections.append(bundle_section)
    if not non_code and _has_web_ui_deliverable(c, raw_bundle, diff_text):
        sections.append(
            "Web UI Visual Check: run 1 headless browser render check (DOM state + console errors + screenshot artifact saved in scratch_dir / hive_artifact) before PASS."
        )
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
    emitted_assignment = False
    if objective:
        spec = blind_maker_rationale(objective) if bool(c.get("is_blinded", True)) else objective
        if spec:
            parts.append(f"Assignment:\n{spec}")
            emitted_assignment = True
    for extra in c.get("extra_sections") or []:
        if str(extra or "").strip():
            parts.append(str(extra).strip())
    parts.extend(review_sections(c, _omit_specification=emitted_assignment))
    parts.append(guidance(c))
    return "\n\n".join(p for p in parts if p)


__all__ = [
    "SEAT",
    "DEFAULT_RUBRIC",
    "OBLIGATION_FALSIFICATION_CLASSES",
    "COHESION_CHECKLIST",
    "NON_CODE_RUBRIC",
    "NON_CODE_OBLIGATION_CLASSES",
    "NON_CODE_COHESION_CHECKLIST",
    "MULTI_VIOLATION_PRECEDENCE_RULE",
    "blind_maker_rationale",
    "compose",
    "guidance",
    "header",
    "review_sections",
]
