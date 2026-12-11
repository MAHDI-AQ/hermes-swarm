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
    "steward": "chore",
    "scout": "researcher",
    "explorer": "researcher",
    "reader": "researcher",
    "inspector": "researcher",
    "forensics": "researcher",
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
    "helper": "coder",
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
    "synth": "synthesizer",
    "distiller": "synthesizer",
    # Documentation & Editorial
    "docs": "documenter",
    "writer": "documenter",
    "technical-writer": "documenter",
    "editor": "editor",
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
    "a11y_auditor": "critic",
    "a11y-auditor": "critic",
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


_PROFILES_MOD = None


def _role_profiles_mod():
    """Lazily resolve the sibling ``profiles`` module (avoids an import cycle)."""
    global _PROFILES_MOD
    if _PROFILES_MOD is None:
        from . import profiles as _mod

        _PROFILES_MOD = _mod
    return _PROFILES_MOD


def normalize_avatar_role(role_name: str = "", role_profile: str = "") -> str:
    """Map role_name / role_profile cleanly to one of the canonical UI/bus roles via declarative lookup."""
    role_profiles = _role_profiles_mod().ROLE_PROFILES
    for candidate in (role_profile, role_name):
        raw = str(candidate or "").strip().lower()
        if not raw:
            continue
        if raw == "primary":
            return "primary"
        if raw in role_profiles:
            return raw
        if raw in ROLE_ALIASES:
            return ROLE_ALIASES[raw]
    tokens = _ROLE_TOKEN_RE.findall(str(role_name or "").strip().lower())
    for tok in reversed(tokens):
        if tok == "primary":
            return "primary"
        if tok in role_profiles:
            return tok
    for tok in reversed(tokens):
        if tok in ROLE_ALIASES:
            return ROLE_ALIASES[tok]
    return "coder"
