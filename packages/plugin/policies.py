"""Single source of truth for swarm role profiles, write policies, and marketplace toolset inheritance."""
from __future__ import annotations

import json
import os
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_COORDINATOR_COORD_GLOBS: tuple[str, ...] = (
    "docs/**",
    # Swarm record roots: the coordinator owns the audit trail even while lanes hold the code.
    "Evidence/**",
    "evidence/**",
    "Handoffs/**",
    "handoffs/**",
    "Authority/**",
    "authority/**",
    "Execution/**",
    "execution/**",
    "Plans/**",
    "plans/**",
    "claims/**",
    "Claims/**",
    "notes/**",
    "*CONTRACT*.md",
    "*HANDOFF*.md",
    "*SPEC*.md",
    "*RFC*.md",
    "README.md",
    "outline.md",
    "editorial-plan.md",
    "research-plan.md",
    "glossary.md",
    "rubric.md",
    "brief.md",
    "synthesis.md",
    "report.md",
    "plan.md",
    "spec.md",
)
_LOCALIZATION_GLOBS: tuple[str, ...] = (
    "locales/**",
    "i18n/**",
    "*.po",
    "*.pot",
    "*.xliff",
    "*.ftl",
    "**/*.po",
    "**/*.pot",
    "**/*.xliff",
    "**/*.ftl",
)
_VIRTUAL_FILE_EXT_RE = re.compile(r"\.[a-z][a-z0-9]{0,9}$")


@dataclass(frozen=True)
class RoleProfile:
    """Capability & policy profile for a swarm role."""

    name: str
    hermes_role: str = "researcher"
    can_manage: bool = False
    allow_write_by_default: bool = False
    allow_scoped_write: bool = True
    allow_scratch_write: bool = False
    allow_venv_readonly_exec: bool = False
    allow_mutating_shell_by_default: bool = False
    allow_scoped_shell: bool = False
    can_judge: bool = False
    needs_refinery: bool = False
    requires_evidence_by_default: bool = False
    default_path_globs: tuple[str, ...] = ()
    allowed_toolsets: tuple[str, ...] = ("swarm-leaf", "swarm-collab", "file", "terminal")
    default_model_tier: str = "fast"
    default_reasoning_effort: str = "medium"
    max_attempts: int = 2
    ephemeral: bool = False
    blinded_review: bool = False

    # Backward-compatible attribute aliases for v7 callers
    @property
    def allow_write(self) -> bool:
        return self.allow_write_by_default

    @property
    def allow_mutating_shell(self) -> bool:
        return self.allow_mutating_shell_by_default

    @property
    def allowed_path_globs(self) -> tuple[str, ...]:
        return self.default_path_globs


@dataclass(frozen=True)
class EffectiveWritePolicy:
    """Resolved runtime write and shell posture for a spawned/woken teammate."""

    can_write: bool
    can_mutating_shell: bool
    write_paths: tuple[str, ...]
    review_paths: tuple[str, ...]
    read_only: bool
    profile_name: str
    clamped: bool = False


ROLE_PROFILES: dict[str, RoleProfile] = {
    "coordinator": RoleProfile(
        name="coordinator",
        hermes_role="orchestrator",
        can_manage=True,
        allow_write_by_default=True,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=True,
        can_judge=False,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=_COORDINATOR_COORD_GLOBS,
        allowed_toolsets=("swarm-leaf", "swarm-collab", "swarm-manage", "file", "terminal"),
        default_model_tier="reasoning",
        default_reasoning_effort="high",
        max_attempts=2,
        ephemeral=False,
    ),
    "lead": RoleProfile(
        name="lead",
        hermes_role="orchestrator",
        can_manage=True,
        allow_write_by_default=True,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=True,
        can_judge=False,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=_COORDINATOR_COORD_GLOBS,
        allowed_toolsets=("swarm-leaf", "swarm-collab", "swarm-manage", "file", "terminal"),
        default_model_tier="reasoning",
        default_reasoning_effort="high",
        max_attempts=2,
        ephemeral=False,
    ),
    "briefer": RoleProfile(
        name="briefer",
        hermes_role="researcher",
        can_manage=False,
        allow_write_by_default=False,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=False,
        can_judge=False,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=(),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal", "web", "browser", "vision"),
        default_model_tier="fast",
        default_reasoning_effort="low",
        max_attempts=2,
        ephemeral=False,
    ),
    "architect": RoleProfile(
        name="architect",
        hermes_role="architect",
        can_manage=False,
        allow_write_by_default=True,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=True,
        allow_scoped_shell=True,
        can_judge=False,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=("**",),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal"),
        default_model_tier="reasoning",
        default_reasoning_effort="high",
        max_attempts=3,
        ephemeral=False,
    ),
    "strategist": RoleProfile(
        name="strategist",
        hermes_role="researcher",
        can_manage=False,
        allow_write_by_default=True,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=True,
        can_judge=False,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=_COORDINATOR_COORD_GLOBS,
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal", "web"),
        default_model_tier="reasoning",
        default_reasoning_effort="high",
        max_attempts=2,
        ephemeral=False,
    ),
    "librarian": RoleProfile(
        name="librarian",
        hermes_role="researcher",
        can_manage=False,
        allow_write_by_default=True,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=True,
        can_judge=False,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=("**",),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal", "web"),
        default_model_tier="fast",
        default_reasoning_effort="medium",
        max_attempts=2,
        ephemeral=False,
    ),
    "researcher": RoleProfile(
        name="researcher",
        hermes_role="researcher",
        can_manage=False,
        allow_write_by_default=False,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=False,
        can_judge=False,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=(),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal", "web", "browser", "vision"),
        default_model_tier="fast",
        default_reasoning_effort="medium",
        max_attempts=2,
        ephemeral=False,
    ),
    "coder": RoleProfile(
        name="coder",
        hermes_role="coder",
        can_manage=False,
        allow_write_by_default=True,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=True,
        allow_scoped_shell=True,
        can_judge=False,
        needs_refinery=True,
        requires_evidence_by_default=True,
        default_path_globs=("**",),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal"),
        default_model_tier="coding",
        default_reasoning_effort="high",
        max_attempts=3,
        ephemeral=False,
    ),
    "debugger": RoleProfile(
        name="debugger",
        hermes_role="coder",
        can_manage=False,
        allow_write_by_default=True,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=True,
        allow_scoped_shell=True,
        can_judge=False,
        needs_refinery=True,
        requires_evidence_by_default=True,
        default_path_globs=("**",),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal"),
        default_model_tier="coding",
        default_reasoning_effort="high",
        max_attempts=3,
        ephemeral=False,
    ),
    "security": RoleProfile(
        name="security",
        hermes_role="reviewer",
        can_manage=False,
        allow_write_by_default=False,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=True,
        can_judge=True,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=(),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal", "web", "browser", "vision"),
        default_model_tier="reasoning",
        default_reasoning_effort="high",
        max_attempts=3,
        ephemeral=False,
        blinded_review=True,
    ),
    "perf": RoleProfile(
        name="perf",
        hermes_role="coder",
        can_manage=False,
        allow_write_by_default=True,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=True,
        allow_scoped_shell=True,
        can_judge=False,
        needs_refinery=True,
        requires_evidence_by_default=True,
        default_path_globs=("**",),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal"),
        default_model_tier="coding",
        default_reasoning_effort="high",
        max_attempts=3,
        ephemeral=False,
    ),
    "devops": RoleProfile(
        name="devops",
        hermes_role="coder",
        can_manage=False,
        allow_write_by_default=True,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=True,
        allow_scoped_shell=True,
        can_judge=False,
        needs_refinery=True,
        requires_evidence_by_default=True,
        default_path_globs=("**",),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal", "web"),
        default_model_tier="coding",
        default_reasoning_effort="medium",
        max_attempts=3,
        ephemeral=False,
    ),
    "designer": RoleProfile(
        name="designer",
        hermes_role="coder",
        can_manage=False,
        allow_write_by_default=True,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=True,
        allow_scoped_shell=True,
        can_judge=False,
        needs_refinery=True,
        requires_evidence_by_default=True,
        default_path_globs=("**",),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal", "browser", "vision"),
        default_model_tier="coding",
        default_reasoning_effort="medium",
        max_attempts=3,
        ephemeral=False,
    ),
    "documenter": RoleProfile(
        name="documenter",
        hermes_role="coder",
        can_manage=False,
        allow_write_by_default=True,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=True,
        can_judge=False,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=("docs/**", "*.md", "**/*.md", *_LOCALIZATION_GLOBS),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal"),
        default_model_tier="fast",
        default_reasoning_effort="medium",
        max_attempts=3,
        ephemeral=False,
    ),
    "editor": RoleProfile(
        name="editor",
        hermes_role="coder",
        can_manage=False,
        allow_write_by_default=True,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=True,
        can_judge=False,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=("docs/**", "*.md", "**/*.md", "**/*.txt", *_LOCALIZATION_GLOBS),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal", "web"),
        default_model_tier="reasoning",
        default_reasoning_effort="medium",
        max_attempts=3,
        ephemeral=False,
    ),
    "auditor": RoleProfile(
        name="auditor",
        hermes_role="reviewer",
        can_manage=False,
        allow_write_by_default=False,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_venv_readonly_exec=True,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=False,
        can_judge=True,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=(),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal", "web", "browser", "vision"),
        default_model_tier="reasoning",
        default_reasoning_effort="high",
        max_attempts=3,
        ephemeral=False,
    ),
    "verifier": RoleProfile(
        name="verifier",
        hermes_role="reviewer",
        can_manage=False,
        allow_write_by_default=False,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_venv_readonly_exec=True,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=False,
        can_judge=True,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=(),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal", "browser", "vision"),
        default_model_tier="coding",
        default_reasoning_effort="high",
        max_attempts=3,
        ephemeral=False,
    ),
    "breaker": RoleProfile(
        name="breaker",
        hermes_role="reviewer",
        can_manage=False,
        allow_write_by_default=False,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=True,
        can_judge=True,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=(),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal", "browser", "vision"),
        default_model_tier="coding",
        default_reasoning_effort="high",
        max_attempts=2,
        ephemeral=False,
        blinded_review=True,
    ),
    "critic": RoleProfile(
        name="critic",
        hermes_role="reviewer",
        can_manage=False,
        allow_write_by_default=False,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_venv_readonly_exec=True,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=True,
        can_judge=True,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=(),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal", "browser", "vision"),
        default_model_tier="vision",
        default_reasoning_effort="high",
        max_attempts=2,
        ephemeral=False,
        blinded_review=True,
    ),
    "refinery": RoleProfile(
        name="refinery",
        hermes_role="coder",
        can_manage=False,
        allow_write_by_default=True,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=True,
        allow_scoped_shell=True,
        can_judge=False,
        needs_refinery=False,
        requires_evidence_by_default=True,
        default_path_globs=("**",),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal"),
        default_model_tier="coding",
        default_reasoning_effort="high",
        max_attempts=3,
        ephemeral=False,
    ),
    "secretary": RoleProfile(
        name="secretary",
        hermes_role="researcher",
        can_manage=False,
        allow_write_by_default=True,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=True,
        can_judge=False,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=("docs/**", "*.md", "**/*.md"),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal"),
        default_model_tier="fast",
        default_reasoning_effort="low",
        max_attempts=2,
        ephemeral=False,
    ),
    "chore": RoleProfile(
        name="chore",
        hermes_role="coder",
        can_manage=False,
        allow_write_by_default=True,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=True,
        allow_scoped_shell=True,
        can_judge=False,
        needs_refinery=True,
        requires_evidence_by_default=True,
        default_path_globs=("**",),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal"),
        default_model_tier="fast",
        default_reasoning_effort="low",
        max_attempts=3,
        ephemeral=False,
    ),
    "planner": RoleProfile(
        name="planner",
        hermes_role="researcher",
        can_manage=False,
        allow_write_by_default=True,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=True,
        can_judge=False,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=_COORDINATOR_COORD_GLOBS,
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal", "web"),
        default_model_tier="reasoning",
        default_reasoning_effort="medium",
        max_attempts=2,
        ephemeral=False,
    ),
    "analyst": RoleProfile(
        name="analyst",
        hermes_role="researcher",
        can_manage=False,
        allow_write_by_default=False,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=True,
        can_judge=False,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=(),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal", "web", "browser", "vision"),
        default_model_tier="reasoning",
        default_reasoning_effort="medium",
        max_attempts=2,
        ephemeral=False,
    ),
    "synthesizer": RoleProfile(
        name="synthesizer",
        hermes_role="researcher",
        can_manage=False,
        allow_write_by_default=True,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=True,
        can_judge=False,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=("docs/**", "*.md", "**/*.md"),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal", "web"),
        default_model_tier="reasoning",
        default_reasoning_effort="medium",
        max_attempts=2,
        ephemeral=False,
    ),
}

CANONICAL_ROLES: tuple[str, ...] = tuple(ROLE_PROFILES.keys())
MODEL_TIERS: tuple[str, ...] = ("reasoning", "coding", "fast", "vision")
COORDINATOR_HELPER_ROLES = frozenset({"lead", "planner", "secretary"})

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


def resolve_role_profile(name: str, *, strict: bool = False) -> RoleProfile:
    """Resolve a canonical or aliased role name to its RoleProfile."""
    key = (name or "").strip().lower()
    canonical = ROLE_ALIASES.get(key, key)
    if canonical in ROLE_PROFILES:
        return ROLE_PROFILES[canonical]
    if strict:
        valid = ", ".join(sorted(ROLE_PROFILES))
        raise ValueError(f"unknown role_profile {name!r} (expected one of: {valid})")
    return ROLE_PROFILES["coder"]


get_role_profile = resolve_role_profile


def _coerce_str_tuple(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        txt = raw.strip()
        if not txt:
            return ()
        if txt.startswith("["):
            try:
                parsed = json.loads(txt)
                if isinstance(parsed, list):
                    return tuple(str(x).strip() for x in parsed if str(x).strip())
            except Exception:
                pass
        return tuple(p.strip() for p in txt.split(",") if p.strip())
    if isinstance(raw, (list, tuple, set, frozenset)):
        return tuple(str(x).strip() for x in raw if str(x).strip())
    return ()


def _is_lane_scratch_path(raw_p: str, segs: list[str]) -> bool:
    """Return True strictly for <HERMES_HOME>/cache/scratch/<scope>/<lane> per-lane scratch dirs."""
    if len(segs) < 4:
        return False
    for i in range(len(segs) - 3):
        if segs[i] == "cache" and segs[i + 1] == "scratch":
            tail = segs[i + 2 :]
            return len(tail) >= 2 and all(s and s not in (".", "..") and not any(ch in s for ch in "*?[") for s in tail[:2])
    return False


def _looks_like_file_path(raw_p: str, base_lower: str) -> bool:
    """Distinguish concrete file paths from directory roots without requiring disk presence."""
    if not base_lower:
        return False
    try:
        cand = Path(raw_p)
        if cand.exists():
            return not cand.is_dir()
    except Exception:
        pass
    if base_lower.startswith("."):
        return False
    return bool(_VIRTUAL_FILE_EXT_RE.search(base_lower))


def _is_coord_doc_name(base_lower: str) -> bool:
    if base_lower == "readme.md":
        return True
    return base_lower.endswith(".md") and any(
        tok in base_lower
        for tok in (
            "contract", "handoff", "spec", "rfc", "outline", "editorial-plan",
            "research-plan", "glossary", "rubric", "brief", "synthesis", "report", "plan",
        )
    )


def _normalize_clamp_posix(raw_p: str) -> tuple[str, bool]:
    """Normalize slashes and collapse '..' safely; reject escaping relative traversal."""
    p_fwd = str(raw_p or "").strip().replace("\\", "/")
    if not p_fwd:
        return "", True
    # Reject explicit '..' segments mixed with glob wildcards (e.g. 'docs/../*.py').
    if any(ch in p_fwd for ch in "*?[") and ".." in p_fwd.split("/"):
        return "", True
    if len(p_fwd) >= 2 and p_fwd[1] == ":" and p_fwd[0].isalpha():
        drive, rest = p_fwd[:2], p_fwd[2:] or "/"
        norm_rest = posixpath.normpath(rest)
        if not norm_rest.startswith("/"):
            norm_rest = "/" + norm_rest
        norm = drive + ("/" if norm_rest == "/" else norm_rest.rstrip("/"))
        return norm, False
    norm = posixpath.normpath(p_fwd)
    if norm == ".." or norm.startswith("../"):
        return "", True
    return norm, False


def _clamp_coordinator_paths(paths: tuple[str, ...]) -> tuple[str, ...]:
    """Restrict coordinator/lead allowed_paths to coordination docs inside each root plus lane scratch."""
    out: list[str] = []
    for raw_p in paths:
        norm, rejected = _normalize_clamp_posix(raw_p)
        if rejected or not norm:
            continue
        root_clean = "/" if norm == "/" else norm.rstrip("/")
        segs = [s for s in root_clean.lower().split("/") if s]
        if _is_lane_scratch_path(norm, segs):
            out.append(norm)
            continue
        if norm in (".", "./", "*", "**", "./**") or root_clean == ".":
            out.extend(_COORDINATOR_COORD_GLOBS)
            continue
        base = segs[-1] if segs else ""
        has_wild = any(ch in norm for ch in "*?[")
        if "docs" in segs:
            if has_wild or _looks_like_file_path(norm, base):
                out.append(norm)
            else:
                out.append(f"{root_clean}/**")
            continue
        if _is_coord_doc_name(base):
            out.append(norm)
            continue
        if has_wild or _looks_like_file_path(norm, base):
            continue
        prefix = "/" if root_clean == "/" else (f"{root_clean}/" if root_clean else "")
        out.extend(f"{prefix}{pat}" for pat in _COORDINATOR_COORD_GLOBS)
    return tuple(dict.fromkeys(out))


_DEFAULT_RECORD_GLOBS: tuple[str, ...] = (
    # The swarm's own audit trail. Project-relative and convention-only: any writable lane may keep
    # claims and evidence even when its assigned paths are a narrow slice of the tree. Installers who
    # use different folder names override this with the `record_globs` setting.
    "Evidence/**",
    "evidence/**",
    "claims/**",
    "Claims/**",
    "claim.json",
    "Handoffs/**",
    "handoffs/**",
)

_RECORD_GLOBS_OVERRIDE: tuple[str, ...] | None = None


def set_record_globs(globs: Any) -> None:
    """Replace the record-write globs from plugin config (empty/None restores the defaults)."""
    global _RECORD_GLOBS_OVERRIDE
    items = _coerce_str_tuple(globs)
    _RECORD_GLOBS_OVERRIDE = items or None


def record_globs() -> tuple[str, ...]:
    """Active record-write globs (config override or the shipped defaults)."""
    return _RECORD_GLOBS_OVERRIDE or _DEFAULT_RECORD_GLOBS


def resolve_effective_write_policy(
    profile: RoleProfile | str,
    *,
    allowed_paths: Any = None,
    read_only: bool | None = None,
    allow_code_writes: bool = False,
) -> EffectiveWritePolicy:
    """Compute effective write & mutating-shell rights given role profile + scope overrides."""
    prof = profile if isinstance(profile, RoleProfile) else resolve_role_profile(str(profile or ""))
    paths = _coerce_str_tuple(allowed_paths)
    if read_only is True:
        return EffectiveWritePolicy(
            can_write=False,
            can_mutating_shell=False,
            write_paths=(),
            review_paths=paths,
            read_only=True,
            profile_name=prof.name,
        )
    if is_coordinator_role(prof.name) and not allow_code_writes:
        if paths:
            clamped = _clamp_coordinator_paths(paths)
            if not clamped:
                return EffectiveWritePolicy(
                    can_write=False,
                    can_mutating_shell=False,
                    write_paths=(),
                    review_paths=paths,
                    read_only=True,
                    profile_name=prof.name,
                    clamped=True,
                )
            return EffectiveWritePolicy(
                can_write=True,
                can_mutating_shell=False,
                write_paths=clamped,
                review_paths=(),
                read_only=False,
                profile_name=prof.name,
                clamped=True,
            )
        return EffectiveWritePolicy(
            can_write=True,
            can_mutating_shell=False,
            write_paths=tuple(prof.default_path_globs) or _COORDINATOR_COORD_GLOBS,
            review_paths=(),
            read_only=False,
            profile_name=prof.name,
            clamped=True,
        )
    if paths and (prof.allow_write_by_default or prof.allow_scoped_write or read_only is False):
        return EffectiveWritePolicy(
            can_write=True,
            can_mutating_shell=bool(prof.allow_mutating_shell_by_default or prof.allow_scoped_shell),
            write_paths=tuple(dict.fromkeys((*paths, *record_globs()))),
            review_paths=(),
            read_only=False,
            profile_name=prof.name,
        )
    if prof.allow_write_by_default or read_only is False:
        return EffectiveWritePolicy(
            can_write=True,
            can_mutating_shell=bool(prof.allow_mutating_shell_by_default),
            write_paths=tuple(prof.default_path_globs) or ("**",),
            review_paths=(),
            read_only=False,
            profile_name=prof.name,
        )
    return EffectiveWritePolicy(
        can_write=False,
        can_mutating_shell=False,
        write_paths=(),
        review_paths=paths,
        read_only=True,
        profile_name=prof.name,
    )


def _expand_parent_toolsets(parent_set: set[str]) -> set[str]:
    expanded = set(parent_set)
    try:
        from agent.subagents.toolsets import _expand_parent_toolsets as _hermes_expand

        expanded.update(_hermes_expand(set(parent_set)))
    except Exception:
        pass
    return expanded


def intersect_toolsets(
    requested: tuple[str, ...] | list[str],
    parent_enabled: tuple[str, ...] | list[str] | set[str] | frozenset[str] | None,
) -> tuple[str, ...]:
    """Intersect requested toolsets with parent_enabled (composite-aware when available)."""
    req = tuple(str(t).strip() for t in requested if str(t).strip())
    if parent_enabled is None:
        return req
    parent_set = {str(t).strip() for t in parent_enabled if str(t).strip()}
    if not parent_set:
        return ()
    expanded = _expand_parent_toolsets(parent_set)
    return tuple(t for t in req if t in expanded)


def resolve_child_toolsets(
    profile: RoleProfile | str,
    parent_toolsets: Any = None,
    *,
    explicit_toolsets: Any = None,
) -> tuple[str, ...]:
    """Narrow child toolsets to profile.allowed_toolsets (or explicit_toolsets) + required swarm toolsets."""
    prof = profile if isinstance(profile, RoleProfile) else resolve_role_profile(str(profile or ""))
    req_swarm = ("swarm-leaf", "swarm-collab", "swarm-manage") if prof.can_manage else ("swarm-leaf", "swarm-collab")
    banned = {"delegate_task"} if prof.can_manage else {"delegate_task", "swarm-manage"}

    explicit = _coerce_str_tuple(explicit_toolsets)
    parent = _coerce_str_tuple(parent_toolsets) if parent_toolsets is not None else None

    if explicit:
        picked = [t for t in explicit if t not in banned]
        if parent is not None:
            expanded = _expand_parent_toolsets(set(parent))
            picked = [t for t in picked if t in expanded]
        merged = [t for t in (*picked, *req_swarm) if t not in banned]
        return tuple(dict.fromkeys(merged))

    if parent is not None:
        narrowed = [t for t in intersect_toolsets(prof.allowed_toolsets, parent) if t not in banned]
        merged = [t for t in (*narrowed, *req_swarm) if t not in banned]
        return tuple(dict.fromkeys(merged))

    base = [t for t in (*prof.allowed_toolsets, *req_swarm) if t not in banned]
    return tuple(dict.fromkeys(base))


def disallowed_parent_mcp_toolsets(
    parent_toolsets: Any,
    profile: RoleProfile | str,
    *,
    explicit_toolsets: Any = None,
) -> tuple[str, ...]:
    """Return parent mcp-*/mcp__* toolsets not explicitly requested by role profile or step explicit_toolsets."""
    parent = _coerce_str_tuple(parent_toolsets)
    if not parent:
        return ()
    prof = profile if isinstance(profile, RoleProfile) else resolve_role_profile(str(profile or ""))
    allowed = {t.lower() for t in (*prof.allowed_toolsets, *_coerce_str_tuple(explicit_toolsets))}
    out: list[str] = []
    for raw in parent:
        low = raw.lower()
        if (low.startswith("mcp-") or low.startswith("mcp__")) and low not in allowed:
            out.append(raw)
    return tuple(dict.fromkeys(out))


def is_coordinator_role(role_profile: str) -> bool:
    """Return True if role_profile represents a coordinator/lead orchestrator."""
    key = (role_profile or "").strip().lower()
    if not key:
        return False
    return bool(resolve_role_profile(key).can_manage)


def is_leaf_role(role_profile: str) -> bool:
    """Return True if role_profile represents a non-orchestrator leaf teammate."""
    key = (role_profile or "").strip().lower()
    if not key:
        return False
    return not resolve_role_profile(key).can_manage


def normalize_avatar_role(role_name: str = "", role_profile: str = "") -> str:
    """Map role_name / role_profile cleanly to one of the canonical UI/bus roles."""
    for candidate in (role_profile, role_name):
        raw = str(candidate or "").strip().lower()
        if not raw:
            continue
        if raw == "primary":
            return "primary"
        if raw in ROLE_PROFILES:
            return raw
        if raw in ROLE_ALIASES:
            return ROLE_ALIASES[raw]
    rn = str(role_name or "").strip().lower()
    if "coord" in rn or "orchestr" in rn or "manager" in rn:
        return "coordinator"
    if "lead" in rn or "supervis" in rn:
        return "lead"
    if "arch" in rn:
        return "architect"
    if "strat" in rn:
        return "strategist"
    if "plan" in rn or "roadmap" in rn or re.search(r"\bpm\b", rn):
        return "planner"
    if "analy" in rn or "metric" in rn or re.search(r"\bdata\b", rn):
        return "analyst"
    if "secretar" in rn or "scribe" in rn or "minute" in rn:
        return "secretary"
    if "chore" in rn or "janit" in rn or "hygien" in rn or "clean" in rn or "steward" in rn:
        return "chore"
    if "debug" in rn or "triag" in rn:
        return "debugger"
    if "secur" in rn or "appsec" in rn or re.search(r"\bsec\b", rn):
        return "security"
    if "perf" in rn or "bench" in rn or "profil" in rn:
        return "perf"
    if "devops" in rn or "sre" in rn or "release" in rn or "infra" in rn:
        return "devops"
    if "synth" in rn or "distil" in rn:
        return "synthesizer"
    if "edit" in rn or "copywrit" in rn or "proofread" in rn:
        return "editor"
    if "critic" in rn or "a11y" in rn or "accessib" in rn:
        return "critic"
    if "librar" in rn or "obsidian" in rn or "vault" in rn or "knowledge" in rn:
        return "librarian"
    if "research" in rn or "scout" in rn or "explor" in rn:
        return "researcher"
    if "brief" in rn:
        return "briefer"
    if "design" in rn or "visual" in rn or "ui" in rn or "ux" in rn or "css" in rn:
        return "designer"
    if "break" in rn or "fuzz" in rn or "red-team" in rn or "redteam" in rn or "adversar" in rn:
        return "breaker"
    if "audit" in rn or "fact" in rn:
        return "auditor"
    if "verif" in rn or "review" in rn or "test" in rn or "qa" in rn:
        return "verifier"
    if "doc" in rn or "readme" in rn or "writ" in rn:
        return "documenter"
    if "refin" in rn or "merg" in rn or "integrat" in rn:
        return "refinery"
    return "coder"


def infer_model_family(model_name: str) -> str:
    """Classify a model identifier into a canonical family (claude|gemini|gpt|deepseek|llama|qwen|other)."""
    raw = str(model_name or "").strip().lower()
    if not raw:
        return "other"
    tail = raw.split("/")[-1]
    if any(tok in tail for tok in ("claude", "sonnet", "opus", "haiku")):
        return "claude"
    if "gemini" in tail:
        return "gemini"
    if any(tok in tail for tok in ("gpt", "codex", "chatgpt")) or re.match(r"^o[134](?:-|$)", tail):
        return "gpt"
    if "deepseek" in tail:
        return "deepseek"
    if "llama" in tail:
        return "llama"
    if "qwen" in tail:
        return "qwen"
    return "other"


def select_cross_family_judge_model(
    author_family: str,
    candidate_models: list[str] | tuple[str, ...],
) -> str | None:
    """Pick the first candidate model from a distinct model family when available."""
    cands = [str(m).strip() for m in (candidate_models or []) if str(m or "").strip()]
    if not cands:
        return None
    raw_af = str(author_family or "").strip().lower()
    known = {"claude", "gemini", "gpt", "deepseek", "llama", "qwen", "other"}
    af = raw_af if raw_af in known else infer_model_family(raw_af)
    for m in cands:
        mf = infer_model_family(m)
        if mf != af and mf != "other":
            return m
    for m in cands:
        if infer_model_family(m) != af:
            return m
    return cands[0]
