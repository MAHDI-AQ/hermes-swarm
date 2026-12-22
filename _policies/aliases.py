"""Declarative role-alias table and avatar/role normalization.

Split out of the former monolithic ``policies.py``; the thin module facade
re-exports these names unchanged.
"""
from __future__ import annotations

import re


ROLE_ALIASES: dict[str, str] = {
    # Orchestration
    "orchestrator": "coordinator",
    "manager": "coordinator",
    "parent": "coordinator",
    "sub-coordinator": "lead",
    "supervisor": "lead",
    "domain-lead": "lead",
    "sub-lead": "lead",
    "sublead": "lead",
    "domain_lead": "lead",
    "sub_lead": "lead",
    # Research / Strategy / Briefing / Knowledge / Support
    "analyst": "analyst",
    "analytics": "analyst",
    "data": "analyst",
    "metrics": "analyst",
    "planner": "planner",
    "roadmap": "planner",
    "pm": "planner",
    "secretary": "secretary",
    "scribe": "secretary",
    "minutes": "secretary",
    "chore": "chore",
    "janitor": "chore",
    "hygiene": "chore",
    "cleanup": "chore",
    "maintenance": "chore",
    "toolsmith": "chore",
    "steward": "warden",
    "policy-gate": "warden",
    "config-updater": "kaizen",
    "docs-indexer": "cartographer",
    "memory-updater": "coach",
    "rubric-updater": "calibrator",
    "staging-drafter": "alchemist",
    "scout": "researcher",
    "research": "researcher",
    "dossier": "researcher",
    "explorer": "researcher",
    "reader": "researcher",
    "inspector": "researcher",
    "forensics": "researcher",
    "pricing": "analyst",
    "tco": "analyst",
    "curator": "librarian",
    "knowledge": "librarian",
    "vault": "librarian",
    # Implementation & Design
    "engineer": "coder",
    "developer": "coder",
    "builder": "coder",
    "implementer": "coder",
    "specialist": "coder",
    "worker": "coder",
    "leaf": "coder",
    "helper": "researcher",
    "teammate": "coder",
    "peer": "coder",
    "agent": "coder",
    "default": "coder",
    "general": "coder",
    "child": "coder",
    "subagent": "coder",
    "sub-agent": "coder",
    "refactor": "coder",
    "frontend": "coder",
    "backend": "coder",
    "fullstack": "coder",
    "mobile": "coder",
    "systems": "coder",
    "sub-coder": "coder",
    "ui": "designer",
    "ux": "designer",
    "visual": "designer",
    "visual-designer": "designer",
    # Engineering / Ops / Specialized Support
    "debugger": "debugger",
    "debug": "debugger",
    "triage": "debugger",
    "security": "security",
    "sec": "security",
    "appsec": "security",
    "perf": "perf",
    "performance": "perf",
    "benchmark": "perf",
    "profiler": "perf",
    "devops": "devops",
    "release_manager": "devops",
    "release-manager": "devops",
    "ops": "devops",
    "sre": "devops",
    "infra": "devops",
    "synthesizer": "synthesizer",
    "synthesis": "synthesizer",
    "synth": "synthesizer",
    "distiller": "synthesizer",
    # Documentation & Editorial
    "docs": "documenter",
    "writer": "documenter",
    "technical-writer": "documenter",
    "editor": "editor",
    "editorial": "editor",
    "copywriter": "editor",
    "proofreader": "editor",
    "line-editor": "editor",
    "translator": "editor",
    "localizer": "editor",
    "l10n": "editor",
    # Verification, Critique & Audit
    "judge": "verifier",
    "reviewer": "verifier",
    "tester": "verifier",
    "verifier": "verifier",
    "qa": "verifier",
    "fact_checker": "auditor",
    "fact-checker": "auditor",
    "factcheck": "auditor",
    "critic": "critic",
    "ux_critic": "critic",
    "ux-critic": "critic",
    "a11y_auditor": "auditor",
    "a11y-auditor": "auditor",
    "a11y": "critic",
    "accessibility": "critic",
    "breaker": "breaker",
    "fuzzer": "breaker",
    "red-team": "breaker",
    "redteam": "breaker",
    "adversarial": "breaker",
    # Integration
    "integrator": "refinery",
    "merger": "refinery",
}


_ROLE_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Generic/unspecialized slugs that should resolve domain-neutrally on non-code scopes
# while preserving backward-compatible ROLE_ALIASES count and software defaults.
GENERIC_ROLE_SLUGS: frozenset[str] = frozenset(
    {
        "specialist",
        "worker",
        "leaf",
        "helper",
        "teammate",
        "peer",
        "agent",
        "default",
        "general",
        "child",
        "subagent",
        "sub-agent",
    }
)

_NON_CODE_DOMAINS: frozenset[str] = frozenset(
    {
        "research",
        "planning",
        "writing",
        "design",
        "ops",
        "docs",
        "documentation",
        "knowledge",
        "analysis",
        "analytics",
        "business",
        "legal",
        "finance",
        "marketing",
        "strategy",
    }
)


def is_non_code_domain(domain: str = "") -> bool:
    """Return True when *domain* names a non-software knowledge-work domain."""
    return str(domain or "").strip().lower() in _NON_CODE_DOMAINS


def default_role_for_domain(domain: str = "") -> str:
    """Return the domain-appropriate fallback role for generic or unknown slugs."""
    d = str(domain or "").strip().lower()
    if d in ("writing", "docs", "documentation"):
        return "documenter"
    if d in ("planning", "strategy"):
        return "planner"
    if d in ("research", "analysis", "analytics"):
        return "researcher"
    if d == "design":
        return "designer"
    if is_non_code_domain(d):
        return "researcher"
    return "coder"


_PROFILES_MOD = None


def _role_profiles_mod():
    """Lazily resolve the sibling ``profiles`` module (avoids an import cycle)."""
    global _PROFILES_MOD
    if _PROFILES_MOD is None:
        from . import profiles as _mod

        _PROFILES_MOD = _mod
    return _PROFILES_MOD


def normalize_avatar_role(role_name: str = "", role_profile: str = "", *, domain: str = "") -> str:
    """Map role_name / role_profile cleanly to one of the canonical UI/bus roles via declarative lookup."""
    role_profiles = _role_profiles_mod().ROLE_PROFILES
    non_code = is_non_code_domain(domain)
    fallback = default_role_for_domain(domain)
    for candidate in (role_profile, role_name):
        raw = str(candidate or "").strip().lower()
        if not raw:
            continue
        if raw == "primary":
            return "primary"
        if non_code and raw in GENERIC_ROLE_SLUGS:
            return fallback
        if raw in role_profiles:
            return raw
        if raw in ROLE_ALIASES:
            return ROLE_ALIASES[raw]
    tokens = _ROLE_TOKEN_RE.findall(str(role_name or "").strip().lower())
    for tok in reversed(tokens):
        if tok == "primary":
            return "primary"
        if non_code and tok in GENERIC_ROLE_SLUGS:
            continue
        if tok in role_profiles:
            return tok
    for tok in reversed(tokens):
        if non_code and tok in GENERIC_ROLE_SLUGS:
            continue
        if tok in ROLE_ALIASES:
            return ROLE_ALIASES[tok]
    return fallback
