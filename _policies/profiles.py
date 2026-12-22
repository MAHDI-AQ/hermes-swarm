"""Swarm role capability profiles and canonical role resolution.

Split out of the former monolithic ``policies.py``; the thin module facade
re-exports these names unchanged.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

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

_DOC_EXT_GLOBS: tuple[str, ...] = (
    "*.docx",
    "**/*.docx",
    "*.pptx",
    "**/*.pptx",
    "*.csv",
    "**/*.csv",
    "*.rst",
    "**/*.rst",
    "*.tex",
    "**/*.tex",
)

# Canonical role-name SSOTs (ZS-W1 Lock 5 / SB-04) — imported by schemas.py,
# _runner/packets/__init__.py, and _runner/parallel_verify.py.
MANAGER_ROLE_NAMES: frozenset[str] = frozenset({"coordinator", "lead"})
_MANAGER_ROLE_NAMES = MANAGER_ROLE_NAMES
COORDINATOR_ROLE_NAMES: frozenset[str] = frozenset({"coordinator", "orchestrator", "manager"})
_COORDINATOR_ROLE_NAMES = COORDINATOR_ROLE_NAMES
# JUDGE_ROLE_NAMES is derived from ROLE_PROFILES below so capability flags stay single-SSOT.
HELPER_ROLE_NAMES: frozenset[str] = frozenset(
    {"briefer", "chore", "toolsmith", "secretary", "steward", "stewards", "helper"}
)
_HELPER_ROLE_NAMES = HELPER_ROLE_NAMES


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
    description: str = ""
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
    # Wave 28.16 — the six Steward Guild RSI roles run off the critical path under
    # ``@warden``. ``steward_domain`` names each role's distinct territory.
    steward: bool = False
    steward_domain: str = ""
    off_critical_path: bool = False

    @property
    def is_steward(self) -> bool:
        return bool(self.steward)

    @property
    def family(self) -> str:
        return "steward" if self.steward else "core"

    @property
    def read_only_by_default(self) -> bool:
        return bool(self.can_judge or not self.allow_write_by_default)

    @property
    def subject_to_oracle_guard(self) -> bool:
        return bool(self.allow_write_by_default and not self.can_manage and not self.can_judge)

    @property
    def can_write_scratch(self) -> bool:
        if self.can_manage or not self.allow_scratch_write:
            return False
        return bool(self.allow_scratch_write or self.can_judge or self.allow_write_by_default)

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
        description="Root team manager: splits work into parallel tasks, unblocks agents, and closes verified scopes.",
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
        description="Workstream manager inside a larger team: owns one domain's checklist, contracts, and agents.",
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
        description="Read-only helper: gathers context and summarizes status, docs, or web findings.",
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
        description="Design specialist: defines system structure, interfaces, schemas, and cross-file contracts.",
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
        description="Planning advisor: frames trade-offs, options, risks, and decision memos in docs.",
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
        description="Knowledge curator: organizes project notes, reference docs, and vault indexes.",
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
        description="Read-only investigator: gathers facts, sources, and evidence without editing deliverables.",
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
        description="Implementation builder: writes, refactors, and tests source code inside owned paths.",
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
        description="Root-cause fixer: reproduces bugs, isolates failures, and applies minimal targeted patches.",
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
        description="Read-only security reviewer: audits code and configs for vulnerabilities and auth flaws.",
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
        description="Performance builder: profiles bottlenecks, runs benchmarks, and implements optimizations.",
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
        description="Infrastructure and CI builder: maintains builds, scripts, packaging, and deployment configs.",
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
        description="UI/UX builder: crafts layouts, styles, components, and visual assets with browser checks.",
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
        description="Documentation writer: authors guides, READMEs, specs, office docs, and release notes.",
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
        default_path_globs=("docs/**", "*.md", "**/*.md", *_DOC_EXT_GLOBS, *_LOCALIZATION_GLOBS),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal"),
        default_model_tier="fast",
        default_reasoning_effort="medium",
        max_attempts=3,
        ephemeral=False,
    ),
    "editor": RoleProfile(
        name="editor",
        description="Editorial writer: tightens copy, tone, clarity, grammar, and translations across docs.",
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
        default_path_globs=("docs/**", "*.md", "**/*.md", "**/*.txt", *_DOC_EXT_GLOBS, *_LOCALIZATION_GLOBS),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "web"),
        default_model_tier="reasoning",
        default_reasoning_effort="medium",
        max_attempts=3,
        ephemeral=False,
    ),
    "auditor": RoleProfile(
        name="auditor",
        description="Read-only fact and compliance reviewer: verifies claims, citations, numbers, and rules.",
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
        description="Read-only quality verifier: checks completed work against specs and tests before pass.",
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
        default_model_tier="coding",
        default_reasoning_effort="high",
        max_attempts=3,
        ephemeral=False,
    ),
    "breaker": RoleProfile(
        name="breaker",
        description="Read-only adversarial tester: probes edge cases, failure paths, and negative constraints.",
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
        default_model_tier="coding",
        default_reasoning_effort="high",
        max_attempts=2,
        ephemeral=False,
        blinded_review=True,
    ),
    "critic": RoleProfile(
        name="critic",
        description="Read-only design and UX reviewer: critiques usability, clarity, accessibility, and craft.",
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
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "web", "browser", "vision"),
        default_model_tier="reasoning",
        default_reasoning_effort="high",
        max_attempts=2,
        ephemeral=False,
        blinded_review=True,
    ),
    "refinery": RoleProfile(
        name="refinery",
        description="Integration coder: merges parallel branches, resolves conflicts, and runs combined checks.",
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
        description="Notes helper: writes meeting digests, board summaries, and concise status logs in docs.",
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
        description="Maintenance builder: performs small cleanup, formatting, dependency, and hygiene fixes.",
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
        description="Task planner: breaks goals into milestones, DAG steps, and acceptance checklists in docs.",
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
        description="Read-only analyst: inspects data, metrics, pricing, and trade-offs without modifying deliverables.",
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
        description="Synthesis writer: merges multiple sources or drafts into one coherent report or brief.",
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
        default_path_globs=("docs/**", "*.md", "**/*.md", *_DOC_EXT_GLOBS),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal", "web"),
        default_model_tier="reasoning",
        default_reasoning_effort="medium",
        max_attempts=2,
        ephemeral=False,
    ),
    # ── Wave 28.16: Steward Guild — 6 specialized RSI roles, off the critical path ──
    # Every Steward is a stateless, read-mostly, single-shot helper whose only durable
    # writes go to its own ``.swarm/**`` territory and must pass ``@warden`` + the
    # 3-run canary ledger before promotion.
    "kaizen": RoleProfile(
        name="kaizen",
        description="Off-path config updater: proposes safe .swarm/project.yaml adjustments from run patterns.",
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
        default_path_globs=(".swarm/project.yaml", ".swarm/project.yml"),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal"),
        default_model_tier="fast",
        default_reasoning_effort="low",
        max_attempts=1,
        ephemeral=True,
        steward=True,
        steward_domain="swarm",
        off_critical_path=True,
    ),
    "cartographer": RoleProfile(
        name="cartographer",
        description="Off-path docs indexer: updates .swarm/wiki and domain maps after completed runs.",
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
        default_path_globs=(".swarm/wiki/**", ".swarm/brain/domains/**"),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal"),
        default_model_tier="fast",
        default_reasoning_effort="low",
        max_attempts=1,
        ephemeral=True,
        steward=True,
        steward_domain="project",
        off_critical_path=True,
    ),
    "coach": RoleProfile(
        name="coach",
        description="Off-path memory updater: records role lessons in .swarm/roles/*.memory.md after retries.",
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
        default_path_globs=(".swarm/roles/*.memory.md",),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal"),
        default_model_tier="fast",
        default_reasoning_effort="low",
        max_attempts=1,
        ephemeral=True,
        steward=True,
        steward_domain="agents",
        off_critical_path=True,
    ),
    "calibrator": RoleProfile(
        name="calibrator",
        description="Off-path rubric updater: refines .swarm/rubrics/*.md from missed-defect findings.",
        hermes_role="reviewer",
        can_manage=False,
        allow_write_by_default=False,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=False,
        can_judge=False,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=(".swarm/rubrics/*.md",),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal"),
        default_model_tier="reasoning",
        default_reasoning_effort="medium",
        max_attempts=1,
        ephemeral=True,
        steward=True,
        steward_domain="verification",
        off_critical_path=True,
    ),
    "alchemist": RoleProfile(
        name="alchemist",
        description="Off-path staging drafter: prepares candidate workflow drafts under .swarm/staging.",
        hermes_role="coder",
        can_manage=False,
        allow_write_by_default=False,
        allow_scoped_write=True,
        allow_scratch_write=True,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=False,
        can_judge=False,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=(".swarm/staging/**",),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal"),
        default_model_tier="fast",
        default_reasoning_effort="low",
        max_attempts=1,
        ephemeral=True,
        steward=True,
        steward_domain="workflow",
        off_critical_path=True,
    ),
    "warden": RoleProfile(
        name="warden",
        description="Off-path read-only policy gate: reviews steward proposals before promotion.",
        hermes_role="reviewer",
        can_manage=False,
        allow_write_by_default=False,
        allow_scoped_write=True,
        allow_scratch_write=False,
        allow_mutating_shell_by_default=False,
        allow_scoped_shell=False,
        can_judge=True,
        needs_refinery=False,
        requires_evidence_by_default=False,
        default_path_globs=(),
        allowed_toolsets=("swarm-leaf", "swarm-collab", "skills", "file", "terminal"),
        default_model_tier="reasoning",
        default_reasoning_effort="high",
        max_attempts=1,
        ephemeral=True,
        blinded_review=True,
        steward=True,
        steward_domain="constitution",
        off_critical_path=True,
    ),
}


#: Canonical judge role names derived strictly from ``ROLE_PROFILES`` (``can_judge=True``)
#: plus pure judge aliases (``judge``, ``reviewer``). Never includes writable builders like ``perf``.
JUDGE_ROLE_NAMES: frozenset[str] = frozenset(
    {name for name, prof in ROLE_PROFILES.items() if prof.can_judge}
    | {
        alias
        for alias in ("judge", "reviewer")
        if ROLE_PROFILES.get(_aliases.ROLE_ALIASES.get(alias, ""), RoleProfile(name="")).can_judge
    }
)
_JUDGE_ROLE_NAMES = JUDGE_ROLE_NAMES

#: Wave 28.16 — canonical Steward Guild role names (all six share ``steward=True``).
STEWARD_ROLE_NAMES: tuple[str, ...] = (
    "kaizen",
    "cartographer",
    "coach",
    "calibrator",
    "alchemist",
    "warden",
)
STEWARD_ROLES: tuple[str, ...] = STEWARD_ROLE_NAMES
STEWARD_PROFILES: dict[str, RoleProfile] = {name: ROLE_PROFILES[name] for name in STEWARD_ROLE_NAMES}
STEWARD_DOMAINS: dict[str, str] = {name: ROLE_PROFILES[name].steward_domain for name in STEWARD_ROLE_NAMES}
#: ``@warden`` is the constitutional gate over the other five RSI Stewards.
RSI_PROPOSER_STEWARDS: tuple[str, ...] = ("kaizen", "cartographer", "coach", "calibrator", "alchemist")


def is_steward_role(name: str) -> bool:
    """True when *name* (canonical, alias or ``@``-prefixed) is a Steward Guild role."""
    try:
        return bool(resolve_role_profile(name, strict=True).steward)
    except ValueError:
        return False


CANONICAL_ROLES: tuple[str, ...] = tuple(ROLE_PROFILES.keys())
MODEL_TIERS: tuple[str, ...] = ("reasoning", "coding", "fast", "vision")
COORDINATOR_HELPER_ROLES = frozenset({"lead", "planner", "secretary"})


def resolve_role_profile(name: str, *, strict: bool = False) -> RoleProfile:
    """Resolve a canonical or aliased role name to its RoleProfile.

    A leading ``@`` (how the board and plan address roles, e.g. ``@warden``) is
    accepted for the Steward Guild and every other canonical role alike.
    """
    key = (name or "").strip().lower().lstrip("@")
    canonical = _aliases.ROLE_ALIASES.get(key, key)
    if canonical in ROLE_PROFILES:
        return ROLE_PROFILES[canonical]
    if strict:
        valid = ", ".join(sorted(ROLE_PROFILES))
        raise ValueError(f"unknown role_profile {name!r} (expected one of: {valid})")
    # Fail closed to read-only researcher profile on unknown role typos instead of full-write coder.
    return ROLE_PROFILES["researcher"]


get_role_profile = resolve_role_profile


def is_judge_role(role: str) -> bool:
    """Return True iff *role* resolves to a profile with ``can_judge=True``."""
    key = str(role or "").strip().lower().lstrip("@")
    if not key:
        return False
    return bool(resolve_role_profile(key).can_judge)


def is_manager_role(role: str) -> bool:
    """Return True iff *role* resolves to a profile with ``can_manage=True``."""
    key = str(role or "").strip().lower().lstrip("@")
    if not key:
        return False
    return bool(resolve_role_profile(key).can_manage)


def is_maker_role(role: str) -> bool:
    """Return True iff *role* resolves to a writable non-judge, non-manager profile."""
    key = str(role or "").strip().lower().lstrip("@")
    if not key:
        return False
    prof = resolve_role_profile(key)
    return bool(prof.allow_write_by_default and not prof.can_judge and not prof.can_manage)


def is_readonly_role(role: str) -> bool:
    """Return True iff *role* resolves to a profile with ``allow_write_by_default=False``."""
    key = str(role or "").strip().lower().lstrip("@")
    if not key:
        return False
    return not bool(resolve_role_profile(key).allow_write_by_default)


def is_coordinator_role(role_profile: str) -> bool:
    """Return True if role_profile represents a coordinator/lead orchestrator."""
    return is_manager_role(role_profile)


def is_leaf_role(role_profile: str) -> bool:
    """Return True if role_profile represents a non-orchestrator leaf teammate."""
    key = str(role_profile or "").strip().lower().lstrip("@")
    if not key:
        return False
    return not is_manager_role(key)


# ── MOD-06: runaway protection for $0.00 local/custom endpoints ───────────────
#
# A local/OpenAI-compatible endpoint bills nothing, so a looping lane costs no money and can
# burn hours (and the host's single GPU) unchecked. Two ceilings bound one child turn:
# ``max_tokens_default`` caps a single response (``max_tokens`` handed to the host builder) and
# ``max_step_turns`` caps the child's tool/turn loop (``max_iterations``). ``0`` means
# unlimited, so an operator who wants the old uncapped behaviour sets it explicitly.
RUNAWAY_LIMIT_DEFAULTS: dict[str, int] = {
    "child_response_max_tokens": 8192,
    "max_tokens_default": 8192,  # deprecated alias for child_response_max_tokens
    "max_step_turns": 0,
}

#: Environment overrides let an isolated test profile (or a one-off run) tune the ceiling
#: without editing ``config.yaml``; the config key always wins over the environment.
#: ``HERMES_SWARM_MAX_RESPONSE_TOKENS`` is the canonical per-response completion limit
#: (split from whole-scope ``HERMES_SWARM_MAX_SCOPE_TOKENS`` per Iter 7 A-07).
RUNAWAY_LIMIT_ENV: dict[str, str] = {
    "child_response_max_tokens": "HERMES_SWARM_MAX_RESPONSE_TOKENS",
    "max_tokens_default": "HERMES_SWARM_MAX_RESPONSE_TOKENS",
    "max_step_turns": "HERMES_SWARM_MAX_STEP_TURNS",
}

_UNLIMITED_LIMIT_TOKENS = frozenset({"", "0", "off", "none", "unlimited", "false", "no", "disable", "disabled"})


def _coerce_limit(raw: Any, default: int) -> int:
    """Coerce one runaway limit; ``0``/``off`` = unlimited, garbage keeps the shipped default."""
    if raw is None or isinstance(raw, bool):
        return int(default)
    if isinstance(raw, (int, float)):
        try:
            return max(0, int(raw))
        except (TypeError, ValueError, OverflowError):
            return int(default)
    text = str(raw).strip().lower().replace(",", "").replace("_", "")
    if text in _UNLIMITED_LIMIT_TOKENS:
        return 0
    mult = 1
    for suffix, factor in (("k", 1_000), ("m", 1_000_000)):
        if text.endswith(suffix) and text[:-1].strip():
            mult = factor
            text = text[:-1].strip()
            break
    try:
        return max(0, int(float(text) * mult))
    except (TypeError, ValueError, OverflowError):
        return int(default)


def resolve_runaway_limits(
    cfg: Mapping[str, Any] | None = None,
    *,
    ctx: Any = None,
) -> dict[str, int]:
    """Resolve ``max_tokens_default`` / ``max_step_turns`` for one child launch.

    Precedence: explicit ``cfg`` mapping → ``ctx.get_config`` → environment → shipped default.
    Never raises and never returns a negative ceiling; ``0`` means unlimited.
    """
    explicit = dict(cfg) if isinstance(cfg, Mapping) else {}
    out: dict[str, int] = {}
    for key, default in RUNAWAY_LIMIT_DEFAULTS.items():
        raw: Any = explicit.get(key) if key in explicit else None
        if raw is None and ctx is not None and hasattr(ctx, "get_config"):
            for cfg_key in (key, f"swarm_{key}"):
                try:
                    cand = ctx.get_config(cfg_key)
                except Exception:
                    cand = None
                if cand is not None:
                    raw = cand
                    break
        if raw is None:
            raw = os.environ.get(RUNAWAY_LIMIT_ENV.get(key, "")) or None
        out[key] = _coerce_limit(raw, default)
    return out


#: Provider/model markers for a free (local or OpenAI-compatible custom) endpoint. A lane on one
#: of these has no USD cost signal, so the per-response cap is what stops a runaway loop.
_FREE_ENDPOINT_MARKERS: tuple[str, ...] = (
    "local", "ollama", "llama.cpp", "llamacpp", "lmstudio", "lm-studio", "vllm",
    "custom", "localhost", "127.0.0.1", "text-generation-webui", "koboldcpp",
)


def is_free_endpoint(provider: Any = "", model: Any = "") -> bool:
    """True when *provider*/*model* names a local or custom ($0.00) endpoint."""
    blob = f"{provider or ''} {model or ''}".strip().lower()
    if not blob:
        return False
    return any(marker in blob for marker in _FREE_ENDPOINT_MARKERS)


def effective_max_tokens(
    provider: Any,
    model: Any,
    limits: Mapping[str, Any] | None = None,
    *,
    explicit: bool = False,
) -> int:
    """Per-response token cap to hand the host for this route (0 = let the host decide).

    A priced cloud model keeps the host/provider default: silently clipping a 16k reasoning
    answer would be a regression. A free local/custom route (or an operator who set the key
    explicitly) gets ``max_tokens_default`` so a looping lane cannot run forever at $0.00.
    """
    raw_cap = (limits or {}).get("child_response_max_tokens")
    if raw_cap is None:
        raw_cap = (limits or {}).get("max_tokens_default")
    cap = _coerce_limit(raw_cap, RUNAWAY_LIMIT_DEFAULTS["child_response_max_tokens"])
    if cap <= 0:
        return 0
    if explicit or is_free_endpoint(provider, model):
        return cap
    return 0


def apply_turn_budget(max_iterations: int, limits: Mapping[str, Any] | None = None) -> int:
    """Return ``max_iterations`` clamped down to ``max_step_turns`` (never raised)."""
    try:
        base = max(1, int(max_iterations or 1))
    except (TypeError, ValueError):
        base = 1
    cap = _coerce_limit((limits or {}).get("max_step_turns"), RUNAWAY_LIMIT_DEFAULTS["max_step_turns"])
    return min(base, cap) if cap > 0 else base
