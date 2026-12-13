"""Swarm role capability profiles and canonical role resolution.

Split out of the former monolithic ``policies.py``; the thin module facade
re-exports these names unchanged.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import aliases as _aliases


_COORDINATOR_COORD_GLOBS: tuple[str, ...] = (
    "docs/**",
    "*.md",
    "**/*.md",
    ".swarm/**",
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


_REQUIRED_SKILLS_TOOLSET = "skills"
"""TOOL-01: `skills` is part of every role's default toolset.

Teammates must be able to call `skills_list` / `skill_view` on the user's own domain
skills; without it a spawned lane is blind to the workspace's real procedures. The
bundled `swarm` / `swarm-cooperation` skills stay *read-only* regardless — writing them
is refused by the skill_manage gate, not by withholding the toolset.
"""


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
    allowed_toolsets: tuple[str, ...] = ("swarm-leaf", "swarm-collab", "skills", "file", "terminal")
    default_model_tier: str = "fast"
    default_reasoning_effort: str = "medium"
    max_attempts: int = 2
    ephemeral: bool = False
    blinded_review: bool = False

    @property
    def read_only_by_default(self) -> bool:
        return bool(self.can_judge or not self.allow_write_by_default)

    @property
    def subject_to_oracle_guard(self) -> bool:
        return bool(self.allow_write_by_default and not self.can_manage and not self.can_judge)

    @property
    def can_write_scratch(self) -> bool:
        return bool((not self.can_manage) and (self.allow_scratch_write or self.can_judge or self.allow_write_by_default))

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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "swarm-manage", "file", "terminal"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "swarm-manage", "file", "terminal"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "web", "browser", "vision"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "web"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "web"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "web", "browser", "vision"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "web", "browser", "vision"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "web"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "browser", "vision"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "web"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "web", "browser", "vision"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "browser", "vision"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "browser", "vision"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "browser", "vision"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "web"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "web", "browser", "vision"),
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "web"),
        default_model_tier="reasoning",
        default_reasoning_effort="medium",
        max_attempts=2,
        ephemeral=False,
    ),
}


CANONICAL_ROLES: tuple[str, ...] = tuple(ROLE_PROFILES.keys())
MODEL_TIERS: tuple[str, ...] = ("reasoning", "coding", "fast", "vision")
COORDINATOR_HELPER_ROLES = frozenset({"lead", "planner", "secretary"})


def resolve_role_profile(name: str, *, strict: bool = False) -> RoleProfile:
    """Resolve a canonical or aliased role name to its RoleProfile."""
    key = (name or "").strip().lower()
    canonical = _aliases.ROLE_ALIASES.get(key, key)
    if canonical in ROLE_PROFILES:
        return ROLE_PROFILES[canonical]
    if strict:
        valid = ", ".join(sorted(ROLE_PROFILES))
        raise ValueError(f"unknown role_profile {name!r} (expected one of: {valid})")
    return ROLE_PROFILES["coder"]


get_role_profile = resolve_role_profile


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
