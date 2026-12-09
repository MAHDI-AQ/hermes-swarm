"""Pluggable cross-disciplinary DomainPack manifests (software + 10 non-SWE fields) + optional YAML loader."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

BUILTIN_DOMAIN_PACKS: dict[str, dict[str, Any]] = {
    "software": {
        "id": "software",
        "label": "Software Engineering",
        "domain_family": "engineering",
        "ui_vocabulary": {"files": "Files & Diffs", "checks": "Tests & Oracles", "deliverables": "Patches"},
        "recommended_roles": ["architect", "coder", "debugger", "verifier", "critic", "refinery"],
        "artifact_schemas": ["delta", "diff", "evidence", "verdict", "report"],
        "verification_oracles": {
            "deterministic": ["py_compile / typecheck / build", "unit + integration test exit 0", "AST & lint gates"],
            "rubric_axes": ["Correctness", "Edge Cases", "Architecture & Diff Minimalism", "Security & Hygiene"],
            "adversarial": ["@breaker negative input & regression checks", "mutation / boundary assertions"],
        },
        "epoch_metric": {"name": "test_pass_rate", "target": 1.0, "direction": "max"},
        "keywords": ("code", "bug", "api", "backend", "frontend", "react", "python", "typescript", "test", "cli", "repo", "refactor", "database"),
    },
    "science.lit": {
        "id": "science.lit",
        "label": "Scientific Research & Literature",
        "domain_family": "science",
        "ui_vocabulary": {"files": "Sources & Matrix", "checks": "Citations & Claims", "deliverables": "Synthesis"},
        "recommended_roles": ["planner", "researcher", "analyst", "auditor", "synthesizer", "critic"],
        "artifact_schemas": ["search_protocol.json", "evidence_matrix.csv", "claim_ledger.json", "report"],
        "verification_oracles": {
            "deterministic": ["DOI / URI / metadata schema resolution", "chunk-anchor grounding check", "citation count > 0"],
            "rubric_axes": ["Source Grounding", "Contradiction Coverage", "Methodology Rigor", "Clarity"],
            "adversarial": ["contradiction_critic counter-evidence audit", "hallucinated citation check"],
        },
        "epoch_metric": {"name": "unresolved_contradictions", "target": 0.0, "direction": "min"},
        "keywords": ("paper", "literature", "doi", "pubmed", "arxiv", "citation", "clinical", "study", "hypothesis", "experiment", "scientific", "meta-analysis"),
    },
    "quant.ml": {
        "id": "quant.ml",
        "label": "Quant Finance & ML",
        "domain_family": "quant",
        "ui_vocabulary": {"files": "Features & Models", "checks": "Backtests & Leakage", "deliverables": "Experiment Cards"},
        "recommended_roles": ["analyst", "coder", "perf", "auditor", "verifier"],
        "artifact_schemas": ["factor_spec.json", "experiment_card.md", "backtest_trace.json"],
        "verification_oracles": {
            "deterministic": ["timestamp lookahead-leakage check", "out-of-sample split integrity", "slippage & fee stress"],
            "rubric_axes": ["Out-of-Sample Robustness", "Leakage Hygiene", "Risk-Adjusted Return", "Reproducibility"],
            "adversarial": ["regime-shift stress test", "multiple-testing p-value / deflated Sharpe audit"],
        },
        "epoch_metric": {"name": "out_of_sample_sharpe", "target": 1.5, "direction": "max"},
        "keywords": ("quant", "sharpe", "backtest", "alpha", "portfolio", "trading", "ml", "training", "dataset", "eval", "feature", "benchmark"),
    },
    "legal.compliance": {
        "id": "legal.compliance",
        "label": "Legal & Compliance",
        "domain_family": "legal",
        "ui_vocabulary": {"files": "Clauses & Redlines", "checks": "Policy & Risk Gates", "deliverables": "Risk Matrix"},
        "recommended_roles": ["analyst", "editor", "auditor", "security", "synthesizer"],
        "artifact_schemas": ["clause_risk_matrix.json", "redline_diff.md", "trism_audit_trail.json"],
        "verification_oracles": {
            "deterministic": ["100% verbatim-quote grounding", "hard-stop on unapproved liability caps", "regulation cross-check"],
            "rubric_axes": ["Quote Fidelity", "Regulatory Coverage", "Risk Mitigation", "Draft Precision"],
            "adversarial": ["counsel_auditor loophole & ambiguity probe", "jurisdiction conflict check"],
        },
        "epoch_metric": {"name": "unmitigated_high_risks", "target": 0.0, "direction": "min"},
        "keywords": ("contract", "legal", "compliance", "gdpr", "hipaa", "sec", "clause", "liability", "redline", "policy", "audit", "privacy"),
    },
    "strategy.product": {
        "id": "strategy.product",
        "label": "Product Strategy & Intel",
        "domain_family": "strategy",
        "ui_vocabulary": {"files": "Specs & Intel", "checks": "Assumptions & Rebuttals", "deliverables": "Briefs & PRDs"},
        "recommended_roles": ["briefer", "researcher", "strategist", "analyst", "critic", "synthesizer"],
        "artifact_schemas": ["competitor_battlecard.md", "pricing_model.csv", "assumption_register.json", "prd_spec.md"],
        "verification_oracles": {
            "deterministic": ["source recency (<90d) check", "every claim linked to confidence register"],
            "rubric_axes": ["Market Grounding", "Differentiation", "Unit Economics", "Execution Clarity"],
            "adversarial": ["steelman rebuttal & assumption sensitivity stress-test"],
        },
        "epoch_metric": {"name": "validated_assumptions_ratio", "target": 0.9, "direction": "max"},
        "keywords": ("strategy", "prd", "roadmap", "pricing", "competitor", "market", "positioning", "gtm", "launch", "product"),
    },
    "creative.studio": {
        "id": "creative.studio",
        "label": "Creative & Game Studio",
        "domain_family": "creative",
        "ui_vocabulary": {"files": "Scenes & Assets", "checks": "Continuity & Visual QA", "deliverables": "Storyboards"},
        "recommended_roles": ["designer", "editor", "documenter", "critic", "synthesizer"],
        "artifact_schemas": ["style_bible.md", "scene_script.json", "asset_manifest.json", "visual_critique_sheet.md"],
        "verification_oracles": {
            "deterministic": ["canon entity-state consistency", "asset manifest completeness", "readability / pacing bounds"],
            "rubric_axes": ["Visual Craft", "Narrative Continuity", "Palette & Composition", "Audience Fit"],
            "adversarial": ["playtest_critic / continuity_editor contradiction check", "vision_analyze visual inspection"],
        },
        "epoch_metric": {"name": "continuity_issues", "target": 0.0, "direction": "min"},
        "keywords": ("story", "narrative", "game", "scene", "sprite", "pixel", "illustration", "worldbuilding", "creative", "script", "character", "art"),
    },
    "ops.sre": {
        "id": "ops.sre",
        "label": "Ops, SRE & SecOps",
        "domain_family": "ops",
        "ui_vocabulary": {"files": "Runbooks & Timelines", "checks": "Blast-Radius & Safety", "deliverables": "RCA & Plans"},
        "recommended_roles": ["devops", "debugger", "security", "auditor", "verifier"],
        "artifact_schemas": ["incident_timeline.json", "rca_hypothesis_tree.md", "blast_radius_plan.md", "postmortem_doc.md"],
        "verification_oracles": {
            "deterministic": ["timestamp-to-log cross-check", "pre-remediation blast-radius & rollback check"],
            "rubric_axes": ["Root-Cause Accuracy", "Containment Safety", "Rollback Completeness", "Prevention Actions"],
            "adversarial": ["dual-model RCA consensus & blast-radius failure injection"],
        },
        "epoch_metric": {"name": "mitigation_readiness_score", "target": 0.95, "direction": "max"},
        "keywords": ("incident", "postmortem", "sre", "outage", "kubernetes", "docker", "terraform", "deploy", "alert", "latency", "cve", "secops"),
    },
    "edu.curriculum": {
        "id": "edu.curriculum",
        "label": "Education & Curriculum",
        "domain_family": "education",
        "ui_vocabulary": {"files": "Modules & Quizzes", "checks": "Pedagogy & Rubrics", "deliverables": "Courseware"},
        "recommended_roles": ["planner", "documenter", "editor", "auditor", "critic"],
        "artifact_schemas": ["learning_dag.json", "lesson_module.md", "quiz_bank.json", "grading_rubric.json"],
        "verification_oracles": {
            "deterministic": ["prerequisite DAG acyclicity", "verified answer-key & distractor parity", "reading-level bounds"],
            "rubric_axes": ["Concept Scaffolding", "Clarity & Examples", "Assessment Alignment", "Accessibility"],
            "adversarial": ["novice learner confusion & ambiguity probe"],
        },
        "epoch_metric": {"name": "rubric_alignment_score", "target": 0.95, "direction": "max"},
        "keywords": ("curriculum", "lesson", "course", "syllabus", "quiz", "exam", "tutorial", "pedagogy", "learning", "students", "workshop"),
    },
    "l10n.global": {
        "id": "l10n.global",
        "label": "Global Localization",
        "domain_family": "localization",
        "ui_vocabulary": {"files": "Locales & Glossaries", "checks": "ICU & Parity Gates", "deliverables": "Localized Bundles"},
        "recommended_roles": ["librarian", "editor", "auditor", "critic"],
        "artifact_schemas": ["glossary_lock.json", "xliff_bundle.json", "cultural_notes.md", "back_translation_diff.md"],
        "verification_oracles": {
            "deterministic": ["ICU / placeholder / HTML-tag parity", "100% glossary term lock", "key coverage == 100%"],
            "rubric_axes": ["Semantic Equivalence", "Cultural Fluency", "Glossary Consistency", "RTL/Layout Fit"],
            "adversarial": ["blind back-translation drift check"],
        },
        "epoch_metric": {"name": "locale_parity_ratio", "target": 1.0, "direction": "max"},
        "keywords": ("translate", "translation", "localize", "localization", "l10n", "i18n", "arabic", "spanish", "french", "glossary", "xliff", "gettext"),
    },
    "hw.engineering": {
        "id": "hw.engineering",
        "label": "Hardware & Engineering",
        "domain_family": "hardware",
        "ui_vocabulary": {"files": "Specs & BOMs", "checks": "DRC & Margin Checks", "deliverables": "ICD & FMEA"},
        "recommended_roles": ["architect", "analyst", "auditor", "verifier", "security"],
        "artifact_schemas": ["icd_interface_spec.json", "bom_power_budget.csv", "thermal_margin_sheet.md", "fmea_matrix.json"],
        "verification_oracles": {
            "deterministic": ["dimensional/unit consistency", "pinout & power-budget sum check", "FMEA severity coverage"],
            "rubric_axes": ["Interface Completeness", "Thermal/Power Margin", "Safety & Compliance", "Manufacturability"],
            "adversarial": ["single-point-of-failure & tolerance stackup audit"],
        },
        "epoch_metric": {"name": "drc_violations", "target": 0.0, "direction": "min"},
        "keywords": ("pcb", "schematic", "hardware", "fpga", "asic", "bom", "thermal", "voltage", "pinout", "firmware", "cad", "fmea"),
    },
    "exec.cos": {
        "id": "exec.cos",
        "label": "Executive Chief-of-Staff",
        "domain_family": "executive",
        "ui_vocabulary": {"files": "Memos & OKRs", "checks": "Action & Owner Audit", "deliverables": "Decision Briefs"},
        "recommended_roles": ["briefer", "secretary", "strategist", "auditor", "synthesizer"],
        "artifact_schemas": ["decision_memo.md", "okr_tracker.json", "meeting_digest.md", "action_ledger.json"],
        "verification_oracles": {
            "deterministic": ["explicit (owner, due_date, metric) on all actions", "zero hallucinated commitments"],
            "rubric_axes": ["MECE Option Framing", "Decision Clarity", "Stakeholder Alignment", "Risk Tradeoffs"],
            "adversarial": ["red-team advisor blind-spot & second-order effect check"],
        },
        "epoch_metric": {"name": "action_completeness_ratio", "target": 1.0, "direction": "max"},
        "keywords": ("executive", "memo", "okr", "board", "stakeholder", "briefing", "meeting", "chief of staff", "decision", "quarterly"),
    },
}

_LEGACY_DOMAIN_MAP: dict[str, str] = {
    "research": "science.lit",
    "planning": "strategy.product",
    "design": "creative.studio",
    "writing": "creative.studio",
    "ops": "ops.sre",
    "l10n": "l10n.global",
    "localization": "l10n.global",
    "science": "science.lit",
    "quant": "quant.ml",
    "ml": "quant.ml",
    "legal": "legal.compliance",
    "strategy": "strategy.product",
    "creative": "creative.studio",
    "education": "edu.curriculum",
    "edu": "edu.curriculum",
    "hardware": "hw.engineering",
    "hw": "hw.engineering",
    "executive": "exec.cos",
    "exec": "exec.cos",
}


def _default_packs_dir() -> Path:
    hh = os.environ.get("HERMES_HOME")
    base = Path(hh) if hh else (Path.home() / ".hermes")
    return base / "plugins" / "hermes-swarm" / "packs"


def _load_custom_yaml_packs(packs_dir: str | os.PathLike[str] | None = None) -> dict[str, dict[str, Any]]:
    target = Path(packs_dir) if packs_dir is not None else _default_packs_dir()
    if not target.is_dir():
        return {}
    try:
        import yaml  # type: ignore
    except Exception:
        return {}
    loaded: dict[str, dict[str, Any]] = {}
    for p in sorted(target.glob("*.yaml")):
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        pid = str(data.get("id") or p.stem).strip()
        if not pid:
            continue
        loaded[pid] = {
            "id": pid,
            "label": str(data.get("label") or pid),
            "domain_family": str(data.get("domain_family") or "custom"),
            "ui_vocabulary": dict(data.get("ui_vocabulary") or {}),
            "recommended_roles": list(data.get("recommended_roles") or []),
            "artifact_schemas": list(data.get("artifact_schemas") or []),
            "verification_oracles": dict(data.get("verification_oracles") or {}),
            "epoch_metric": dict(data.get("epoch_metric") or {}),
            "keywords": tuple(str(k).lower() for k in (data.get("keywords") or ())),
        }
    return loaded


def _all_packs(packs_dir: str | os.PathLike[str] | None = None) -> dict[str, dict[str, Any]]:
    merged = {k: dict(v) for k, v in BUILTIN_DOMAIN_PACKS.items()}
    merged.update(_load_custom_yaml_packs(packs_dir))
    return merged


def list_domain_packs(packs_dir: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
    """Return all built-in and custom YAML DomainPack manifests."""
    return list(_all_packs(packs_dir).values())


def get_domain_pack(pack_id: str, *, packs_dir: str | os.PathLike[str] | None = None) -> dict[str, Any] | None:
    """Resolve a DomainPack by exact id or legacy domain alias."""
    raw = str(pack_id or "").strip().lower()
    if not raw or raw == "auto":
        return None
    packs = _all_packs(packs_dir)
    if raw in packs:
        return dict(packs[raw])
    mapped = _LEGACY_DOMAIN_MAP.get(raw)
    if mapped and mapped in packs:
        return dict(packs[mapped])
    return None


def auto_detect_domain_pack(
    goal: str = "",
    domain_hint: str | None = None,
    *,
    packs_dir: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Detect the best-matching DomainPack from explicit domain_hint and goal intent (defaults to software)."""
    packs = _all_packs(packs_dir)
    if domain_hint:
        by_hint = get_domain_pack(domain_hint, packs_dir=packs_dir)
        if by_hint is not None:
            return by_hint
    text = f" {str(goal or '').lower()} "
    best_id = "software"
    best_score = 0
    for pid, pack in packs.items():
        if pid == "software":
            continue
        score = sum(1 for kw in (pack.get("keywords") or ()) if kw and kw in text)
        if score > best_score:
            best_score = score
            best_id = pid
    return dict(packs.get(best_id) or BUILTIN_DOMAIN_PACKS["software"])
