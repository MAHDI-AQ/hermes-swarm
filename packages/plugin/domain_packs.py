"""Pluggable cross-disciplinary DomainPack manifests (software + 10 non-SWE fields) + optional YAML loader.

Each pack also declares *executable* deterministic oracles
(``verification_oracles["executable"]``: citation count, reference format/resolution,
markdown table/numeric consistency, required contract sections, visual QA) that
``_oracles/builtins.py`` executes at submit time, plus an ``oracle_manifest`` naming
the pack which ``_tools/scope.py`` persists on the scope row (PROJ-06).
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

try:
    from . import path_utils as _path_utils
except Exception:  # pragma: no cover
    _path_utils = None  # type: ignore[assignment]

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
            "executable": [
                {"id": "citations", "min_citations": 3},
                {"id": "references", "require_section": True},
                {"id": "sections", "headings": ["Summary", "Method", "Findings", "Limitations", "References"]},
            ],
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
            "executable": [
                {"id": "tables", "check_totals": True},
                {"id": "sections", "headings": ["Summary", "Results", "Risks"]},
            ],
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
            "executable": [
                {"id": "citations", "min_citations": 2},
                {"id": "references", "require_section": True},
                {"id": "sections", "headings": ["Summary", "Findings", "Risks", "Recommendation"]},
            ],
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
            "executable": [
                {"id": "citations", "min_citations": 2},
                {"id": "references", "require_section": True},
                {"id": "sections", "headings": ["Summary", "Recommendation", "Risks"]},
            ],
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
            "executable": [
                {"id": "sections", "headings": ["Summary"]},
                {"id": "visual"},
            ],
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
            "executable": [
                {"id": "sections", "headings": ["Summary", "Root Cause", "Actions"]},
            ],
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
            "executable": [
                {"id": "sections", "headings": ["Objective", "Assessment"]},
                {"id": "tables", "check_totals": True},
            ],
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
            "executable": [
                {"id": "sections", "headings": ["Glossary"]},
            ],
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
            "executable": [
                {"id": "tables", "check_totals": True},
                {"id": "sections", "headings": ["Summary", "Margin", "Risks"]},
            ],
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
            "executable": [
                {"id": "sections", "headings": ["Decision", "Options", "Risks"]},
            ],
            "rubric_axes": ["MECE Option Framing", "Decision Clarity", "Stakeholder Alignment", "Risk Tradeoffs"],
            "adversarial": ["red-team advisor blind-spot & second-order effect check"],
        },
        "epoch_metric": {"name": "action_completeness_ratio", "target": 1.0, "direction": "max"},
        "keywords": ("executive", "memo", "okr", "board", "stakeholder", "briefing", "meeting", "chief of staff", "decision", "quarterly"),
    },
}

#: Machine-readable oracle ids a DomainPack may list under
#: ``verification_oracles["executable"]``. ``_oracles/builtins.py`` owns the executor
#: for each id, so a pack declares *which* deterministic checks its field needs and
#: never contains code (PROJ-06).
ORACLE_CHECK_IDS: frozenset[str] = frozenset({"citations", "references", "tables", "sections", "visual"})

#: A pack's domain oracle travels with the scope: ``_tools/scope.py`` copies
#: ``oracle_manifest`` onto ``scopes.oracle_manifest_json``, so the submit-time oracle
#: can resolve the pack without re-detecting it (and a custom YAML pack works too).
for _pid, _pack in BUILTIN_DOMAIN_PACKS.items():
    _pack.setdefault("oracle_manifest", {"domain_pack": _pid})


def oracle_specs(pack: Any = None, *, override: Any = None) -> list[dict[str, Any]]:
    """Normalized executable oracle specs for a pack (or an explicit override list).

    Unknown ids are dropped (a custom pack cannot invent an executor) and duplicate
    ids collapse to the first declaration, so ``verification_oracles.executable``
    stays declarative data with a single reader.
    """
    raw = override
    if raw is None:
        body = pack if isinstance(pack, dict) else {}
        oracles = body.get("verification_oracles")
        raw = (oracles or {}).get("executable") if isinstance(oracles, dict) else None
    specs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, (list, tuple)) else ():
        spec = {"id": str(item).strip().lower()} if isinstance(item, str) else dict(item) if isinstance(item, dict) else {}
        sid = str(spec.get("id") or "").strip().lower()
        if not sid or sid not in ORACLE_CHECK_IDS or sid in seen:
            continue
        seen.add(sid)
        spec["id"] = sid
        specs.append(spec)
    return specs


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
    if _path_utils is not None and callable(getattr(_path_utils, "hermes_home", None)):
        try:
            base = Path(_path_utils.hermes_home())
            return base / "plugins" / "hermes-swarm" / "packs"
        except Exception:
            pass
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
            # A custom pack's own oracle manifest is honoured, but it always names the
            # pack so the submit-time oracle can resolve its executable checks.
            "oracle_manifest": {
                **(dict(data["oracle_manifest"]) if isinstance(data.get("oracle_manifest"), dict) else {}),
                "domain_pack": pid,
            },
            **({"workstreams": list(data["workstreams"])} if isinstance(data.get("workstreams"), list) else {}),
        }
    return loaded


def _all_packs(packs_dir: str | os.PathLike[str] | None = None) -> dict[str, dict[str, Any]]:
    merged = {k: dict(v) for k, v in BUILTIN_DOMAIN_PACKS.items()}
    merged.update(_load_custom_yaml_packs(packs_dir))
    return merged


_TAB_LABEL_KEYS: frozenset[str] = frozenset({"overview", "board", "members", "files", "graph", "past"})

_SOFTWARE_EXT_RE = re.compile(
    r"(?<=[a-z0-9_])\.(?:py|js|mjs|cjs|ts|tsx|jsx|html|htm|css|scss|go|rs|java|kt|cpp|hpp|cs|rb|php|sql|sh|ps1|json|yaml|yml|toml|vue|svelte)(?![a-z0-9_])",
    re.IGNORECASE,
)
_SOFTWARE_FILE_EXT_RE = re.compile(
    r"\.(?:py|js|mjs|cjs|ts|tsx|jsx|html|htm|css|scss|go|rs|java|kt|c|cc|cpp|h|hpp|cs|rb|php|sql|sh|ps1|json|yaml|yml|toml|vue|svelte)$",
    re.IGNORECASE,
)

_SOFTWARE_SIGNAL_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(rf"(?<![a-z0-9_]){re.escape(term)}(?![a-z0-9_])", re.IGNORECASE)
    for term in (
        "javascript",
        "typescript",
        "html5",
        "html",
        "css",
        "webgl",
        "canvas",
        "browser",
        "nodejs",
        "npm",
        "pytest",
        "ruff",
        "eslint",
        "vite",
        "webpack",
        "nextjs",
        "fastapi",
        "django",
        "flask",
        "express",
        "sqlite",
        "postgres",
        "graphql",
        "endpoint",
        "webapp",
        "web app",
        "website",
        "bugfix",
        "hotfix",
        "pull request",
        "unit test",
        "integration test",
        "git",
        "package.json",
        "pyproject.toml",
        "cargo.toml",
        "go.mod",
        "index.html",
        "sql",
        "json",
        "yaml",
        "toml",
    )
)

_SOFTWARE_PROJECT_FILENAMES: frozenset[str] = frozenset({
    "package.json",
    "pyproject.toml",
    "cargo.toml",
    "go.mod",
    "pom.xml",
    "tsconfig.json",
    "index.html",
    "makefile",
    "dockerfile",
    "requirements.txt",
})

_KW_PATTERN_CACHE: dict[str, re.Pattern[str]] = {}


def _keyword_pattern(kw: str) -> re.Pattern[str]:
    norm = str(kw or "").strip().lower()
    pat = _KW_PATTERN_CACHE.get(norm)
    if pat is None:
        # Allow simple regular plural ("s") only on words >= 4 chars ending in a non-'s' letter
        # so "clauses" matches "clause" and "citations" matches "citation" without widening
        # short tokens like "art", "ml", or "sec".
        plural = "s?" if len(norm) >= 4 and norm[-1].isalpha() and not norm.endswith("s") else ""
        pat = re.compile(rf"(?<![a-z0-9_]){re.escape(norm)}{plural}(?![a-z0-9_])", re.IGNORECASE)
        _KW_PATTERN_CACHE[norm] = pat
    return pat


def _score_keywords(text: str, keywords: Any) -> int:
    if not text or not keywords:
        return 0
    hits = 0
    for kw in keywords:
        k = str(kw or "").strip().lower()
        if not k:
            continue
        if _keyword_pattern(k).search(text):
            hits += 1
    return hits


def _score_software_signals(text: str, project_files: Any = None) -> int:
    score = 0
    if text:
        for pat in _SOFTWARE_SIGNAL_PATTERNS:
            if pat.search(text):
                score += 1
        exts = {m.group(0).lower() for m in _SOFTWARE_EXT_RE.finditer(text)}
        score += min(len(exts), 3)
    if project_files:
        proj_exts: set[str] = set()
        for raw_path in project_files:
            name = str(raw_path or "").strip().lower().replace("\\", "/").rsplit("/", 1)[-1]
            if not name:
                continue
            if name in _SOFTWARE_PROJECT_FILENAMES:
                proj_exts.add(name)
                continue
            m = _SOFTWARE_FILE_EXT_RE.search(name)
            if m:
                proj_exts.add(m.group(0).lower())
        score += min(len(proj_exts), 3)
    return score


def _apply_ui_label_policy(pack: dict[str, Any], *, include_ui_labels: bool = False) -> dict[str, Any]:
    """Preserve full ``domain_vocabulary`` while making tab-label renames opt-in."""
    out = dict(pack)
    raw_vocab = pack.get("domain_vocabulary") if isinstance(pack.get("domain_vocabulary"), dict) else pack.get("ui_vocabulary")
    full_vocab = dict(raw_vocab) if isinstance(raw_vocab, dict) else {}
    out["domain_vocabulary"] = dict(full_vocab)
    if include_ui_labels:
        out["ui_vocabulary"] = dict(full_vocab)
    elif str(out.get("id") or "software") == "software":
        out["ui_vocabulary"] = {}
    else:
        # Keep non-tab domain labels (e.g. checks/deliverables for workstreams) while leaving
        # Desktop tab names (e.g. "Files") stable unless explicitly opted in.
        out["ui_vocabulary"] = {k: v for k, v in full_vocab.items() if str(k).lower() not in _TAB_LABEL_KEYS}
    return out


def list_domain_packs(
    packs_dir: str | os.PathLike[str] | None = None,
    *,
    include_ui_labels: bool = False,
) -> list[dict[str, Any]]:
    """Return all built-in and custom YAML DomainPack manifests."""
    return [_apply_ui_label_policy(p, include_ui_labels=include_ui_labels) for p in _all_packs(packs_dir).values()]


def get_domain_pack(
    pack_id: str,
    *,
    packs_dir: str | os.PathLike[str] | None = None,
    include_ui_labels: bool = False,
) -> dict[str, Any] | None:
    """Resolve a DomainPack by exact id or legacy domain alias."""
    raw = str(pack_id or "").strip().lower()
    if not raw or raw == "auto":
        return None
    packs = _all_packs(packs_dir)
    if raw in packs:
        return _apply_ui_label_policy(packs[raw], include_ui_labels=include_ui_labels)
    mapped = _LEGACY_DOMAIN_MAP.get(raw)
    if mapped and mapped in packs:
        return _apply_ui_label_policy(packs[mapped], include_ui_labels=include_ui_labels)
    return None


def auto_detect_domain_pack(
    goal: str = "",
    domain_hint: str | None = None,
    *,
    packs_dir: str | os.PathLike[str] | None = None,
    project_files: list[str] | tuple[str, ...] | None = None,
    include_ui_labels: bool | None = None,
) -> dict[str, Any]:
    """Detect the best-matching DomainPack from explicit domain_hint, goal intent, and project signals.

    Scores ``software`` alongside every other pack using word-boundary regexes plus
    file-extension / engineering-stack signals; non-software packs must score ``>= 2``
    and strictly beat ``software`` to override the default.
    """
    packs = _all_packs(packs_dir)
    if domain_hint:
        hint_raw = str(domain_hint).strip().lower()
        by_hint = get_domain_pack(
            domain_hint,
            packs_dir=packs_dir,
            include_ui_labels=(
                bool(include_ui_labels)
                if include_ui_labels is not None
                else (hint_raw not in ("", "auto", "software"))
            ),
        )
        if by_hint is not None:
            return by_hint
    text = f" {str(goal or '').lower()} "
    software_pack = packs.get("software") or BUILTIN_DOMAIN_PACKS["software"]
    software_score = _score_keywords(text, software_pack.get("keywords") or ()) + _score_software_signals(
        text, project_files=project_files
    )
    best_id = "software"
    best_score = software_score
    for pid, pack in packs.items():
        if pid == "software":
            continue
        score = _score_keywords(text, pack.get("keywords") or ())
        if score >= 2 and score > software_score and score > best_score:
            best_score = score
            best_id = pid
    chosen = packs.get(best_id) or BUILTIN_DOMAIN_PACKS["software"]
    return _apply_ui_label_policy(chosen, include_ui_labels=bool(include_ui_labels))


_FAMILY_WORKSTREAMS: dict[str, tuple[dict[str, Any], ...]] = {
    "engineering": (
        {
            "id": "verification",
            "label": "Verification & QA",
            "roles": ("verifier", "auditor", "breaker", "security", "critic"),
            "keywords": ("verify", "verifier", "verif", "audit", "auditor", "review", "reviewer", "test", "tests", "testing", "smoke", "qa", "e2e", "conformance", "breaker", "fuzzer", "red-team", "redteam", "adversarial", "security", "critic", "a11y"),
        },
        {
            "id": "docs",
            "label": "Docs & Knowledge",
            "roles": ("documenter", "librarian", "secretary", "editor"),
            "keywords": ("readme", "doc", "docs", "documenter", "changelog", "guide", "documentation", "knowledge", "notes", "scribe", "librarian", "writing", "writer", "secretary", "minutes", "editor", "copywriter"),
        },
        {
            "id": "research",
            "label": "Research & Planning",
            "roles": ("briefer", "architect", "strategist", "researcher", "planner", "analyst", "synthesizer"),
            "keywords": ("brief", "briefer", "architect", "architecture", "strategy", "strategist", "plan", "planning", "planner", "scout", "research", "researcher", "exploration", "discovery", "analysis", "analyst", "analytics", "data", "metrics", "roadmap", "spec", "specs", "synthesizer"),
        },
        {
            "id": "ui",
            "label": "UI & Design",
            "roles": ("designer",),
            "keywords": ("render", "renderer", "canvas", "visual", "visuals", "ui", "ux", "hud", "css", "html", "frontend", "desktop", "view", "component", "designer", "design", "layout", "theme", "graphic", "media", "creative"),
        },
        {
            "id": "integration",
            "label": "Integration & Ops",
            "roles": ("refinery", "chore", "devops", "perf"),
            "keywords": ("wiring", "glue", "api", "hook", "hooks", "integration", "network", "bridge", "cli", "command", "commands", "terminal", "shell", "ops", "operations", "devops", "deploy", "ci", "cd", "mcp", "plugin", "route", "router", "ws", "websocket", "refinery", "release", "delivery", "chore", "chores", "hygiene", "cleanup", "maintenance", "steward", "janitor", "perf"),
        },
        {
            "id": "core",
            "label": "Core & Logic",
            "roles": ("coder", "debugger"),
            "keywords": ("sim", "physics", "engine", "core", "logic", "storage", "store", "db", "sqlite", "schema", "model", "state", "backend", "domain", "service", "worker", "bus", "policy", "policies", "debugger"),
        },
    ),
    "science": (
        {"id": "protocol", "label": "Protocol & Search", "roles": ("planner", "researcher", "librarian"), "keywords": ("protocol", "search", "literature", "pubmed", "arxiv", "corpus", "screening", "query")},
        {"id": "analysis", "label": "Evidence & Analysis", "roles": ("analyst",), "keywords": ("matrix", "analysis", "dataset", "experiment", "hypothesis", "statistics", "meta-analysis")},
        {"id": "verification", "label": "Citation & Audit", "roles": ("auditor", "critic", "verifier"), "keywords": ("citation", "doi", "grounding", "contradiction", "audit", "verify", "peer")},
        {"id": "synthesis", "label": "Synthesis & Brief", "roles": ("synthesizer", "documenter", "editor", "secretary"), "keywords": ("synthesis", "report", "manuscript", "summary", "abstract", "writing")},
    ),
    "quant": (
        {"id": "research", "label": "Factors & Features", "roles": ("analyst", "researcher"), "keywords": ("factor", "feature", "alpha", "signal", "dataset", "hypothesis")},
        {"id": "modeling", "label": "Models & Backtests", "roles": ("coder", "perf"), "keywords": ("model", "train", "backtest", "simulation", "benchmark", "portfolio", "execution")},
        {"id": "verification", "label": "Leakage & Risk Audit", "roles": ("auditor", "verifier", "breaker"), "keywords": ("leakage", "lookahead", "sharpe", "stress", "regime", "risk", "audit", "verify")},
        {"id": "docs", "label": "Experiment Cards", "roles": ("documenter", "synthesizer", "secretary"), "keywords": ("card", "report", "memo", "documentation")},
    ),
    "legal": (
        {"id": "analysis", "label": "Clause & Policy Review", "roles": ("analyst", "researcher", "librarian"), "keywords": ("clause", "contract", "regulation", "gdpr", "hipaa", "statute", "jurisdiction")},
        {"id": "drafting", "label": "Redlines & Drafting", "roles": ("editor", "documenter", "synthesizer"), "keywords": ("redline", "draft", "amendment", "language", "memo")},
        {"id": "verification", "label": "Risk & Compliance Audit", "roles": ("auditor", "security", "critic", "verifier"), "keywords": ("risk", "liability", "compliance", "audit", "loophole", "verify")},
    ),
    "strategy": (
        {"id": "intel", "label": "Market & Intel", "roles": ("briefer", "researcher", "analyst"), "keywords": ("competitor", "market", "intel", "pricing", "customer", "survey")},
        {"id": "strategy", "label": "Strategy & Specs", "roles": ("strategist", "planner", "synthesizer"), "keywords": ("strategy", "prd", "roadmap", "positioning", "gtm", "launch", "assumption")},
        {"id": "verification", "label": "Rebuttal & Review", "roles": ("critic", "auditor", "verifier"), "keywords": ("rebuttal", "steelman", "review", "risk", "verify")},
    ),
    "creative": (
        {"id": "design", "label": "Visuals & Assets", "roles": ("designer",), "keywords": ("sprite", "pixel", "illustration", "art", "palette", "layout", "visual", "asset", "scene")},
        {"id": "narrative", "label": "Narrative & Lore", "roles": ("editor", "documenter", "synthesizer"), "keywords": ("story", "narrative", "script", "dialogue", "character", "worldbuilding", "bible")},
        {"id": "verification", "label": "Continuity & Critique", "roles": ("critic", "auditor", "verifier"), "keywords": ("continuity", "critique", "playtest", "qa", "review")},
    ),
    "ops": (
        {"id": "triage", "label": "Timeline & Triage", "roles": ("debugger", "analyst", "researcher"), "keywords": ("incident", "timeline", "log", "rca", "root-cause", "latency", "outage", "cve")},
        {"id": "remediation", "label": "Infra & Mitigation", "roles": ("devops", "coder", "refinery"), "keywords": ("kubernetes", "docker", "terraform", "deploy", "rollback", "runbook", "mitigation", "patch")},
        {"id": "verification", "label": "Safety & SecOps Audit", "roles": ("security", "auditor", "verifier", "breaker"), "keywords": ("blast-radius", "safety", "secops", "audit", "verify", "alert")},
    ),
    "education": (
        {"id": "curriculum", "label": "Syllabus & Design", "roles": ("planner", "strategist"), "keywords": ("syllabus", "curriculum", "dag", "prerequisite", "outline")},
        {"id": "content", "label": "Lessons & Labs", "roles": ("documenter", "editor", "synthesizer"), "keywords": ("lesson", "module", "tutorial", "workshop", "quiz", "exam")},
        {"id": "verification", "label": "Rubric & Pedagogy QA", "roles": ("auditor", "critic", "verifier"), "keywords": ("rubric", "pedagogy", "assessment", "accessibility", "review")},
    ),
    "localization": (
        {"id": "glossary", "label": "Glossary & Source", "roles": ("librarian", "researcher"), "keywords": ("glossary", "terminology", "source", "context")},
        {"id": "translation", "label": "Translation & Bundles", "roles": ("editor", "documenter"), "keywords": ("translate", "translation", "localize", "localization", "l10n", "i18n", "xliff", "locale")},
        {"id": "verification", "label": "Parity & RTL Audit", "roles": ("auditor", "critic", "verifier"), "keywords": ("icu", "placeholder", "parity", "rtl", "back-translation", "review")},
    ),
    "hardware": (
        {"id": "architecture", "label": "Specs & Interfaces", "roles": ("architect", "analyst"), "keywords": ("schematic", "icd", "pinout", "fpga", "asic", "cad", "bom")},
        {"id": "validation", "label": "Margin & FMEA", "roles": ("auditor", "verifier", "security"), "keywords": ("drc", "thermal", "voltage", "power", "fmea", "tolerance", "audit")},
        {"id": "firmware", "label": "Firmware & Bringup", "roles": ("coder", "debugger", "devops"), "keywords": ("firmware", "driver", "bringup", "hardware")},
    ),
    "executive": (
        {"id": "briefing", "label": "Intel & Options", "roles": ("briefer", "analyst", "strategist"), "keywords": ("executive", "briefing", "okr", "quarterly", "stakeholder", "option")},
        {"id": "coordination", "label": "Memo & Action Ledger", "roles": ("secretary", "synthesizer", "documenter"), "keywords": ("memo", "meeting", "digest", "action", "decision")},
        {"id": "verification", "label": "Red-Team & Audit", "roles": ("auditor", "critic", "verifier"), "keywords": ("red-team", "audit", "blind-spot", "commitment", "verify")},
    ),
}

_WORKSTREAM_PREFIX_MAP: tuple[tuple[tuple[str, ...], str], ...] = (
    (("qa-", "test-", "tests-", "verify-", "verif-", "audit-", "break-", "fuzz-"), "verification"),
    (("visual-", "ui-", "ux-", "design-"), "ui"),
    (("spec-", "plan-", "research-", "analy-"), "research"),
    (("doc-", "docs-", "writ-", "secr-"), "docs"),
    (("ops-", "operation-", "chore-", "integrat-"), "integration"),
)


def _taxonomy_buckets_for_pack(pack: dict[str, Any] | None) -> tuple[dict[str, Any], ...]:
    if isinstance(pack, dict):
        custom_ws = pack.get("workstreams")
        if isinstance(custom_ws, (list, tuple)) and custom_ws:
            out: list[dict[str, Any]] = []
            for item in custom_ws:
                if isinstance(item, dict) and item.get("id"):
                    out.append(
                        {
                            "id": str(item["id"]).strip().lower(),
                            "label": str(item.get("label") or item["id"]).strip(),
                            "roles": tuple(str(r).strip().lower() for r in (item.get("roles") or ()) if str(r).strip()),
                            "keywords": tuple(str(k).strip().lower() for k in (item.get("keywords") or ()) if str(k).strip()),
                        }
                    )
            if out:
                return tuple(out)
        fam = str(pack.get("domain_family") or "engineering").strip().lower()
        if fam in _FAMILY_WORKSTREAMS:
            return _FAMILY_WORKSTREAMS[fam]
    return _FAMILY_WORKSTREAMS["engineering"]


def get_workstream_taxonomy(
    domain_or_pack: str = "software",
    *,
    packs_dir: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Return canonical workstream buckets, role bindings, and aliases for a DomainPack."""
    pack = get_domain_pack(domain_or_pack, packs_dir=packs_dir) if domain_or_pack else None
    if pack is None:
        pack = dict(BUILTIN_DOMAIN_PACKS["software"])
    buckets = _taxonomy_buckets_for_pack(pack)
    aliases: dict[str, tuple[str, str]] = {"general": ("general", "General")}
    for b in buckets:
        bid = str(b["id"])
        lbl = str(b["label"])
        aliases[bid.lower()] = (bid, lbl)
        aliases[lbl.lower()] = (bid, lbl)
        for kw in b.get("keywords") or ():
            aliases.setdefault(str(kw).lower(), (bid, lbl))
    return {
        "pack_id": str(pack.get("id") or "software"),
        "domain_family": str(pack.get("domain_family") or "engineering"),
        "buckets": [dict(b) for b in buckets],
        "aliases": aliases,
        "default_bucket": ("general", "General"),
    }


def normalize_explicit_workstream(
    tag: str,
    *,
    domain_or_pack: str = "software",
    packs_dir: str | os.PathLike[str] | None = None,
) -> tuple[str, str]:
    """Normalize an explicit workstream/domain tag against the active DomainPack taxonomy."""
    raw = str(tag or "").strip()
    if not raw:
        return "", ""
    tax = get_workstream_taxonomy(domain_or_pack, packs_dir=packs_dir)
    aliases = tax["aliases"]
    hit = aliases.get(raw.lower())
    if hit:
        return hit
    slug = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-") or "custom"
    hit_slug = aliases.get(slug)
    if hit_slug:
        return hit_slug
    for prefixes, target_id in _WORKSTREAM_PREFIX_MAP:
        if slug.startswith(prefixes) and target_id in aliases:
            return aliases[target_id]
    return slug, raw


def _match_keywords(blob: str, keywords: tuple[str, ...] | list[str]) -> bool:
    if not blob or not keywords:
        return False
    low = blob.lower()
    for kw in keywords:
        k = str(kw or "").strip().lower()
        if not k:
            continue
        if re.search(rf"\b{re.escape(k)}\b", low):
            return True
    return False


def classify_workstream(
    step: dict[str, Any],
    *,
    domain_or_pack: str = "",
    goal: str = "",
    packs_dir: str | os.PathLike[str] | None = None,
) -> tuple[str, str]:
    """Classify a step into (workstream_id, workstream_label) using active DomainPack taxonomy."""
    raw_wp = step.get("work_packet")
    wp: dict[str, Any] = raw_wp if isinstance(raw_wp, dict) else {}
    eff_domain = domain_or_pack or str(step.get("domain_pack") or wp.get("domain_pack") or "software")
    for raw_tag in (
        step.get("workstream"),
        step.get("domain"),
        step.get("group"),
        wp.get("workstream"),
        wp.get("domain"),
        wp.get("group"),
    ):
        if raw_tag:
            bid, btitle = normalize_explicit_workstream(
                str(raw_tag),
                domain_or_pack=eff_domain,
                packs_dir=packs_dir,
            )
            if bid:
                return bid, btitle

    tax = get_workstream_taxonomy(eff_domain, packs_dir=packs_dir)
    buckets: list[dict[str, Any]] = tax["buckets"]
    prof = str(step.get("role_profile") or "").strip().lower()
    name = str(step.get("name") or "").strip()
    step_goal = str(goal if goal else (step.get("goal") or "")).strip()

    if prof:
        for b in buckets:
            if prof in (b.get("roles") or ()):
                return str(b["id"]), str(b["label"])

    for text in (name, step_goal):
        if text:
            for b in buckets:
                if _match_keywords(text, b.get("keywords") or ()):
                    return str(b["id"]), str(b["label"])

    return tax["default_bucket"]


# ARCH-08: public DomainPack helpers with no in-tree caller, kept for external board/UI
# consumers and behaviour-pinned by tests/test_v25_arch08_dead_code.py.
PUBLIC_COMPAT_API: frozenset[str] = frozenset({"workstream_labels_for_domain", "infer_workstream"})


def workstream_labels_for_domain(
    domain_or_pack: str = "software",
    *,
    packs_dir: str | os.PathLike[str] | None = None,
) -> dict[str, str]:
    """Return {workstream_id: human_label} mapping for the given DomainPack.

    Public API (``domain_packs.PUBLIC_COMPAT_API``): no in-tree caller, kept for external
    board/UI consumers and behaviour-pinned by ``tests/test_v25_arch08_dead_code.py``.
    """
    tax = get_workstream_taxonomy(domain_or_pack, packs_dir=packs_dir)
    out = {str(b["id"]): str(b["label"]) for b in (tax.get("buckets") or ()) if isinstance(b, dict) and b.get("id")}
    def_id, def_lbl = tax.get("default_bucket") or ("general", "General")
    out.setdefault(str(def_id), str(def_lbl))
    return out


def infer_workstream(
    step_or_name: dict[str, Any] | str = "",
    *,
    role_profile: str = "",
    domain_or_pack: str = "",
    goal: str = "",
    explicit_tag: str = "",
    packs_dir: str | os.PathLike[str] | None = None,
) -> tuple[str, str]:
    """Convenience taxonomy lookup for board/UI callers without hardcoded SWE regexes.

    Public API (``domain_packs.PUBLIC_COMPAT_API``): no in-tree caller, kept for external
    board/UI consumers and behaviour-pinned by ``tests/test_v25_arch08_dead_code.py``.
    """
    if isinstance(step_or_name, dict):
        step_dict = dict(step_or_name)
    else:
        step_dict = {"name": str(step_or_name or "")}
    if role_profile and not step_dict.get("role_profile"):
        step_dict["role_profile"] = role_profile
    if explicit_tag and not step_dict.get("workstream"):
        step_dict["workstream"] = explicit_tag
    return classify_workstream(
        step_dict,
        domain_or_pack=domain_or_pack,
        goal=goal,
        packs_dir=packs_dir,
    )
