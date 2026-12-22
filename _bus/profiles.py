"""Swarm profile presets — the P3…P128 ladder.

A *profile* is a **preset**, not a role cap. It supplies a default seat
composition, reporting lines, mail topology, escalation ladder, verification
depth, worktree/campaign defaults and the default UI surface. The owner may run
any roles inside a profile and add as many as the task needs; nothing here caps
role count, members, or concurrency.

This module is deliberately free of host/engine values. Profiles describe plugin
design only: they never claim a model, a decode-slot count, a context window or a
host capacity. The inference engine owns those numbers and reports them through
``_bus/capacity.py``; a profile only says how many *logical seats* its default
composition implies and how the room behaves when the host reports less.

Public API (stable for commands, the desktop cockpit and tests):

* :data:`PROFILE_NAMES` — canonical order of the ladder.
* :data:`DEFAULT_PROFILE` — ``"P5"`` (Squad).
* :data:`AUTO_PROFILE` — ``"auto"``: size the team from the goal at launch (v26.0).
* :func:`profile_spec` — JSON-ready spec for one profile.
* :func:`list_profiles` — specs for the whole ladder.
* :func:`resolve_profile` / :func:`is_valid_profile` / :func:`normalise_profile`.
* :func:`validate_profile_config` — config-key validation (never raises).
* :func:`validate_seats` / :func:`seat_for_role` — advisory spawn validation.

Elastic auto-sizing (v26.0 Wave 3.1), all deterministic and host-free:

* :func:`is_auto_profile` — is this value "unset or auto"?
* :func:`estimate_profile` — turn-0 blast-radius estimate over the goal and a repo index.
* :func:`auto_team_plan` — the initial lane plan a fused launch materialises.
* :func:`promotion_decision` — may the profile climb one rung on the ``P3→P5→P7→P12`` chain?
* :func:`retrench_decision` — which surplus lanes park or retire as waves converge.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

DEFAULT_PROFILE = "P5"

#: ``profile: auto`` — the team size is estimated from the goal at launch (v26.0).
AUTO_PROFILE = "auto"

#: Canonical order of the ladder (ascending logical seats).
PROFILE_NAMES: tuple[str, ...] = (
    "P3",
    "P5",
    "P7",
    "P9",
    "P12",
    "P16",
    "P24",
    "P32",
    "P48",
    "P64",
    "P128",
)

#: Seat kinds used by the composition table. They line up with the logical slot
#: classes in ``_bus/capacity.py`` (control / verify / lead / worker / helper).
SEAT_ROLES: tuple[str, ...] = (
    "primary",
    "coordinator",
    "chief_of_staff",
    "division_coordinator",
    "program_office",
    "lead",
    "worker",
    "builder",
    "verifier",
)

#: Map a concrete swarm role name onto the preset seat kind it occupies.
#: Only used for advisory validation — an unmapped role is a custom role and is
#: always allowed (the profile is a preset, never a whitelist).
_SEAT_FOR_ROLE: dict[str, str] = {
    # control plane
    "primary": "primary",
    "owner": "primary",
    "root": "primary",
    "coordinator": "coordinator",
    "orchestrator": "coordinator",
    "coord": "coordinator",
    "chief_of_staff": "chief_of_staff",
    "chief": "chief_of_staff",
    "cos": "chief_of_staff",
    "secretary": "chief_of_staff",
    "division_coordinator": "division_coordinator",
    "div_coord": "division_coordinator",
    "division": "division_coordinator",
    "program_office": "program_office",
    "program": "program_office",
    "program_chief": "program_office",
    # leads
    "lead": "lead",
    "workstream_lead": "lead",
    "team_lead": "lead",
    # verifiers (independent judges)
    "verifier": "verifier",
    "auditor": "verifier",
    "breaker": "verifier",
    "critic": "verifier",
    "security": "verifier",
    "qa_verifier": "verifier",
    "independent_verifier": "verifier",
    # workers
    "worker": "worker",
    "builder": "builder",
    "coder": "worker",
    "debugger": "worker",
    "engineer": "worker",
    "developer": "worker",
    "designer": "worker",
    "documenter": "worker",
    "editor": "worker",
    "writer": "worker",
    "researcher": "worker",
    "analyst": "worker",
    "briefer": "worker",
    "planner": "worker",
    "strategist": "worker",
    "librarian": "worker",
    "synthesizer": "worker",
    "architect": "worker",
    "devops": "worker",
    "perf": "worker",
    "chore": "worker",
    "helper": "worker",
    "tester": "worker",
    "qa": "worker",
}

#: Fallback chain when a profile has no seat of the mapped kind (e.g. P3 has a
#: "builder" seat instead of generic "worker" and no coordinator/lead layer).
_SEAT_FALLBACK: dict[str, tuple[str, ...]] = {
    "worker": ("builder",),
    "builder": ("worker",),
    "chief_of_staff": ("coordinator",),
    "division_coordinator": ("coordinator",),
    "program_office": ("chief_of_staff", "coordinator"),
    "lead": ("coordinator",),
}

_SLOT_CLASS_FOR_SEAT: dict[str, str] = {
    "primary": "control",
    "coordinator": "control",
    "chief_of_staff": "control",
    "division_coordinator": "control",
    "program_office": "control",
    "lead": "lead",
    "worker": "worker",
    "builder": "worker",
    "verifier": "verify",
}


@dataclass(frozen=True)
class Seat:
    """One block of identical seats inside a profile composition."""

    role: str
    count: int
    reports_to: str = ""
    label: str = ""

    @property
    def slot_class(self) -> str:
        return _SLOT_CLASS_FOR_SEAT.get(self.role, "worker")

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "count": int(self.count),
            "slot_class": self.slot_class,
            "reports_to": self.reports_to,
            "label": self.label or self.role,
        }


@dataclass(frozen=True)
class ProfilePreset:
    """A profile preset: default composition and governance dials."""

    name: str
    slug: str
    display_name: str
    topology: str
    composition: tuple[Seat, ...]
    mail: Mapping[str, Any]
    escalation: tuple[Mapping[str, Any], ...]
    verification: Mapping[str, Any]
    worktrees: str
    campaigns: str
    ui: Mapping[str, Any]
    best_for: str = ""
    overflow_behavior: str = "degraded"
    notes: str = ""

    # -- derived ---------------------------------------------------------- #

    @property
    def seats(self) -> int:
        """Logical active seats implied by the default composition."""
        return sum(int(seat.count) for seat in self.composition)

    @property
    def seat_count(self) -> int:
        return self.seats

    @property
    def roles(self) -> tuple[str, ...]:
        return tuple(seat.role for seat in self.composition)

    @property
    def reporting_lines(self) -> dict[str, str]:
        """child seat -> parent seat (the first block that names the role)."""
        lines: dict[str, str] = {}
        for seat in self.composition:
            if seat.reports_to and seat.role not in lines:
                lines[seat.role] = seat.reports_to
        return lines

    @property
    def seats_by_class(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for seat in self.composition:
            key = seat.slot_class
            counts[key] = counts.get(key, 0) + int(seat.count)
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "slug": self.slug,
            "display_name": self.display_name,
            "seats": self.seats,
            "required_active_sessions": self.seats,
            "topology": self.topology,
            "composition": [seat.to_dict() for seat in self.composition],
            "seats_by_class": self.seats_by_class,
            "reporting_lines": self.reporting_lines,
            "mail": dict(self.mail),
            "escalation": [dict(step) for step in self.escalation],
            "verification": dict(self.verification),
            "worktrees": self.worktrees,
            "campaigns": self.campaigns,
            "ui": dict(self.ui),
            "overflow_behavior": self.overflow_behavior,
            "best_for": self.best_for,
            "notes": self.notes,
            "is_preset": True,
            "caps_roles": False,
        }


def _escalation(*steps: tuple[int, str], human: bool = True) -> tuple[dict[str, Any], ...]:
    """Build an escalation ladder: (authority level, seat) pairs; human on top.

    Only the Primary row may open a human ``needs_you``; workers, leads,
    coordinators and the program office escalate internally and never wake the
    owner directly.
    """
    ladder = [
        {"level": int(level), "seat": seat, "wake_human": seat == "primary"}
        for level, seat in steps
    ]
    if human:
        top = max((int(level) for level, _ in steps), default=0) + 1
        ladder.append({"level": top, "seat": "human", "wake_human": False})
    return tuple(ladder)


def _mail(
    topology: str,
    *,
    channels: bool = False,
    digest: str = "",
    peer_dm: bool = True,
    description: str = "",
) -> dict[str, Any]:
    return {
        "topology": topology,
        "channels": bool(channels),
        "digest": digest,
        "peer_dm": bool(peer_dm),
        "owner_wake": "primary_only",
        "description": description,
    }


#: Verification modes whose contract is "two distinct, independent judges agree".
DUAL_JUDGE_MODES = frozenset({"dual_high_risk", "per_step_dual", "cross_review", "cross_division"})

#: Verification modes whose second judge must come from another reporting line.
CROSS_JUDGE_MODES = frozenset({"cross_review", "cross_division", "per_step_cross_lead"})

#: Single-judge modes (explicit so a bare mode token is never mistaken for a preset name).
_SINGLE_MODES = frozenset({"single", "per_step_lead_review", "per_step_cross_lead", "lead", "none"})


def is_dual_judge_mode(mode: Any) -> bool:
    """True when *mode* demands a second independent judge before a step is verified."""
    token = str(mode or "").strip().lower()
    return bool(token) and (token in DUAL_JUDGE_MODES or token.startswith(("dual", "cross")))


def _verification(
    verifiers: int,
    *,
    mode: str,
    per_step: bool = False,
    dual_high_risk: bool = False,
    cross_review: str = "none",
) -> dict[str, Any]:
    need = 2 if (is_dual_judge_mode(mode) or dual_high_risk) else 1
    return {
        "verifiers": int(verifiers),
        "mode": mode,
        "per_step": bool(per_step),
        "dual_high_risk": bool(dual_high_risk),
        "cross_review": cross_review,
        "independent": True,
        "self_approval": "forbidden",
        # VER-07: the number of DISTINCT independent judge PASSes a mutating/high-risk
        # step needs before a close may call it verified. ``single`` and the lead-review
        # modes stay at 1; every ``dual_*``/``cross_*`` mode is 2.
        "required_judges": need,
        "cross_division": bool(cross_review == "cross_division"),
    }


def verification_contract(value: Any = None) -> dict[str, Any]:
    """Normalised verification dials for a preset, a spec/``loop_spec`` dict, or a mode token.

    Accepts a :class:`ProfilePreset`, any dict carrying ``verification``/``mode``, a preset
    name (``"P8"``, ``"studio"``) or a bare mode string (``"dual_high_risk"``). Unknown input
    degrades to the default profile's dials — the contract is never a reason to raise inside
    a close gate.
    """
    dials: dict[str, Any] = {}
    if isinstance(value, ProfilePreset):
        dials = dict(value.verification or {})
    elif isinstance(value, dict):
        inner = value.get("verification")
        dials = dict(inner if isinstance(inner, dict) else value or {})
    else:
        token = str(value or "").strip()
        preset = PROFILES.get(normalise_profile(token)) if token else None
        if preset is not None:
            dials = dict(preset.verification or {})
        elif token and (is_dual_judge_mode(token) or token.lower() in _SINGLE_MODES):
            # A bare verification-mode token ("dual_high_risk", "single", …), not a preset name.
            dials = {"mode": token.lower()}
    if not dials:
        dials = dict(PROFILES[DEFAULT_PROFILE].verification or {})
    mode = str(dials.get("mode") or "single").strip().lower()
    dual = is_dual_judge_mode(mode) or bool(dials.get("dual_high_risk"))
    try:
        required = int(dials.get("required_judges") or (2 if dual else 1))
    except (TypeError, ValueError):
        required = 2 if dual else 1
    return {
        "mode": mode,
        "dual": dual,
        "cross": mode in CROSS_JUDGE_MODES,
        "per_step": bool(dials.get("per_step")),
        "required_judges": max(1, min(8, required)),
        "verifiers": max(1, int(dials.get("verifiers") or required or 1)),
        "cross_review": str(dials.get("cross_review") or "none"),
        "self_approval": "forbidden",
    }


def _ui(surface: str, *panels: str) -> dict[str, Any]:
    return {"surface": surface, "panels": list(panels)}


def _build() -> dict[str, ProfilePreset]:
    """The canonical ladder. Every count here is plugin design, not host capacity."""
    presets: tuple[ProfilePreset, ...] = (
        ProfilePreset(
            name="P3",
            slug="pocket",
            display_name="Pocket",
            topology="flat",
            composition=(
                Seat("primary", 1, "", "Primary (vision + close)"),
                Seat("builder", 1, "primary", "Builder / specialist"),
                Seat("verifier", 1, "primary", "Independent verifier"),
            ),
            mail=_mail(
                "direct",
                peer_dm=True,
                description="worker <-> Primary; verifier <-> worker/Primary; direct messages only.",
            ),
            escalation=_escalation((3, "primary")),
            verification=_verification(1, mode="single"),
            worktrees="optional",
            campaigns="off",
            ui=_ui("status", "status_line", "inbox", "needs_you"),
            best_for="one focused task: a bug, a page, a brief, a research question",
            overflow_behavior="none",
            notes="No coordinator, no lead, no campaign, no workstream board.",
        ),
        ProfilePreset(
            name="P5",
            slug="squad",
            display_name="Squad",
            topology="coordinator_hub",
            composition=(
                Seat("primary", 1, "", "Primary (vision)"),
                Seat("coordinator", 1, "primary", "Coordinator"),
                Seat("worker", 2, "coordinator", "Workers"),
                Seat("verifier", 1, "primary", "Independent verifier"),
            ),
            mail=_mail(
                "hub",
                description="workers -> coordinator; coordinator -> Primary; peers may mail each other.",
            ),
            escalation=_escalation((2, "coordinator"), (3, "primary")),
            verification=_verification(1, mode="single"),
            worktrees="optional",
            campaigns="off",
            ui=_ui("inbox_board", "status_line", "inbox", "board", "needs_you"),
            best_for="a small feature, report, docs set, or one workstream",
            overflow_behavior="none",
            notes="Shared repo + claims is the default; a native worktree stays optional.",
        ),
        ProfilePreset(
            name="P7",
            slug="team",
            display_name="Team",
            topology="single_lead",
            composition=(
                Seat("primary", 1, "", "Primary (vision)"),
                Seat("coordinator", 1, "primary", "Coordinator"),
                Seat("lead", 1, "coordinator", "Lead"),
                Seat("worker", 3, "lead", "Workers"),
                Seat("verifier", 1, "primary", "Independent verifier"),
            ),
            mail=_mail("lead_hub", description="workers -> lead; lead -> coordinator; coordinator -> Primary."),
            escalation=_escalation((1, "lead"), (2, "coordinator"), (3, "primary")),
            verification=_verification(1, mode="per_step_lead_review", per_step=True, cross_review="lead"),
            worktrees="required_code",
            campaigns="optional",
            ui=_ui("board", "board", "workstream_progress", "claims", "needs_you"),
            best_for="a real feature, a multi-file change, a small product slice",
            overflow_behavior="degraded",
            notes="Native git worktree required for code lanes; integration by git.",
        ),
        ProfilePreset(
            name="P9",
            slug="program",
            display_name="Program",
            topology="two_leads",
            composition=(
                Seat("primary", 1, "", "Primary (vision)"),
                Seat("coordinator", 1, "primary", "Coordinator"),
                Seat("lead", 2, "coordinator", "Leads"),
                Seat("worker", 4, "lead", "Workers"),
                Seat("verifier", 1, "primary", "Independent verifier"),
            ),
            mail=_mail(
                "channels",
                channels=True,
                description="workstream channels; leads -> coordinator; cross-lead only through coordinator.",
            ),
            escalation=_escalation((1, "lead"), (2, "coordinator"), (3, "primary")),
            verification=_verification(
                1, mode="per_step_cross_lead", per_step=True, cross_review="cross_lead"
            ),
            worktrees="required",
            campaigns="on",
            ui=_ui("workstreams", "workstream_board", "claims", "dependencies", "needs_you"),
            best_for="two parallel workstreams with cross-team dependencies",
            overflow_behavior="degraded",
        ),
        ProfilePreset(
            name="P12",
            slug="studio",
            display_name="Studio",
            topology="three_leads_chief",
            composition=(
                Seat("primary", 1, "", "Primary (vision)"),
                Seat("coordinator", 1, "primary", "Coordinator"),
                Seat("chief_of_staff", 1, "coordinator", "Chief of Staff / Secretary"),
                Seat("lead", 3, "coordinator", "Domain leads"),
                Seat("worker", 4, "lead", "Workers"),
                Seat("verifier", 2, "primary", "Verifiers (QA + Security)"),
            ),
            mail=_mail(
                "channels_digest",
                channels=True,
                digest="secretary",
                description="workstream channels + secretary digest; leads -> coordinator; verifiers independent.",
            ),
            escalation=_escalation((1, "lead"), (2, "coordinator"), (3, "primary")),
            verification=_verification(
                2, mode="dual_high_risk", per_step=True, dual_high_risk=True, cross_review="cross_lead"
            ),
            worktrees="required",
            campaigns="on",
            ui=_ui(
                "cockpit",
                "cockpit",
                "capacity",
                "health",
                "needs_you",
                "workstreams",
                "digest",
            ),
            best_for="a release-sized product slice or company-style build",
            overflow_behavior="degraded",
            notes="Quality and security are separate, independent verifiers; integration is a gate.",
        ),
        ProfilePreset(
            name="P16",
            slug="crew",
            display_name="Crew",
            topology="coordinator_three_leads",
            composition=(
                Seat("primary", 1, "", "Primary"),
                Seat("coordinator", 1, "primary", "Coordinator"),
                Seat("chief_of_staff", 1, "coordinator", "Chief of Staff"),
                Seat("lead", 3, "coordinator", "Leads (Engineering, Product/Design, Quality/Security)"),
                Seat("worker", 8, "lead", "Workers"),
                Seat("verifier", 2, "primary", "Verifiers (QA, Security)"),
            ),
            mail=_mail("channels_digest", channels=True, digest="chief_of_staff"),
            escalation=_escalation((1, "lead"), (2, "coordinator"), (3, "primary")),
            verification=_verification(
                2, mode="per_step_dual", per_step=True, dual_high_risk=True, cross_review="cross_lead"
            ),
            worktrees="required",
            campaigns="on",
            ui=_ui("cockpit", "cockpit", "capacity", "health", "needs_you", "workstreams", "digest"),
            best_for="one release team with two independent verifiers",
            overflow_behavior="degraded",
        ),
        ProfilePreset(
            name="P24",
            slug="division",
            display_name="Division",
            topology="two_divisions_program",
            composition=(
                Seat("primary", 1, "", "Primary"),
                Seat("division_coordinator", 2, "primary", "Division coordinators"),
                Seat("program_office", 1, "primary", "Program / Chief"),
                Seat("lead", 4, "division_coordinator", "Leads"),
                Seat("worker", 12, "lead", "Workers"),
                Seat("verifier", 4, "primary", "Verifiers"),
            ),
            mail=_mail(
                "division_channels",
                channels=True,
                digest="program_office",
                description="division channels; the program office handles cross-division dependencies.",
            ),
            escalation=_escalation(
                (1, "lead"), (2, "division_coordinator"), (3, "program_office"), (4, "primary")
            ),
            verification=_verification(
                4, mode="cross_review", per_step=True, dual_high_risk=True, cross_review="cross_division"
            ),
            worktrees="required",
            campaigns="on",
            ui=_ui("divisions", "cockpit", "divisions", "capacity", "health", "dependencies", "needs_you"),
            best_for="two divisions with a cross-division program office",
            overflow_behavior="degraded",
            notes="Seats above the host's reported decode width run degraded; control/verify/lead stay reserved.",
        ),
        ProfilePreset(
            name="P32",
            slug="enterprise",
            display_name="Enterprise",
            topology="three_divisions_program",
            composition=(
                Seat("primary", 1, "", "Primary"),
                Seat("division_coordinator", 3, "primary", "Division coordinators"),
                Seat("program_office", 2, "primary", "Program / Chief"),
                Seat("lead", 6, "division_coordinator", "Leads"),
                Seat("worker", 16, "lead", "Workers"),
                Seat("verifier", 4, "primary", "Verifiers"),
            ),
            mail=_mail("division_program", channels=True, digest="program_office"),
            escalation=_escalation(
                (1, "lead"), (2, "division_coordinator"), (3, "program_office"), (4, "primary")
            ),
            verification=_verification(
                4, mode="cross_review", per_step=True, dual_high_risk=True, cross_review="cross_division"
            ),
            worktrees="required",
            campaigns="on",
            ui=_ui("enterprise", "cockpit", "divisions", "capacity", "health", "dependencies", "needs_you"),
            best_for="an enterprise program with six leads",
            overflow_behavior="degraded",
        ),
        ProfilePreset(
            name="P48",
            slug="federation",
            display_name="Federation",
            topology="four_divisions_program",
            composition=(
                Seat("primary", 1, "", "Primary"),
                Seat("division_coordinator", 4, "primary", "Division coordinators"),
                Seat("program_office", 3, "primary", "Program office"),
                Seat("lead", 8, "division_coordinator", "Leads"),
                Seat("worker", 24, "lead", "Workers"),
                Seat("verifier", 8, "primary", "Verifiers"),
            ),
            mail=_mail("federated_channels", channels=True, digest="program_office"),
            escalation=_escalation(
                (1, "lead"), (2, "division_coordinator"), (3, "program_office"), (4, "primary")
            ),
            verification=_verification(
                8, mode="dual_high_risk", per_step=True, dual_high_risk=True, cross_review="cross_division"
            ),
            worktrees="required",
            campaigns="on",
            ui=_ui("federated", "cockpit", "federation", "capacity", "health", "needs_you"),
            best_for="multi-division work, or batch work where waiting is acceptable",
            overflow_behavior="queue_park",
            notes="The profile is a requested composition, not a promise of 48 simultaneous sessions.",
        ),
        ProfilePreset(
            name="P64",
            slug="corporation",
            display_name="Corporation",
            topology="six_divisions_program",
            composition=(
                Seat("primary", 1, "", "Primary"),
                Seat("division_coordinator", 6, "primary", "Division coordinators"),
                Seat("program_office", 3, "primary", "Program office"),
                Seat("lead", 12, "division_coordinator", "Leads"),
                Seat("worker", 30, "lead", "Workers"),
                Seat("verifier", 12, "primary", "Verifiers"),
            ),
            mail=_mail("federated_digest", channels=True, digest="program_office"),
            escalation=_escalation(
                (1, "lead"), (2, "division_coordinator"), (3, "program_office"), (4, "primary")
            ),
            verification=_verification(
                12, mode="cross_division", per_step=True, dual_high_risk=True, cross_review="cross_division"
            ),
            worktrees="required",
            campaigns="on",
            ui=_ui("corporation", "cockpit", "federation", "portfolio_digest", "capacity", "needs_you"),
            best_for="a large program; parked/queued above host capacity",
            overflow_behavior="queue_park",
        ),
        ProfilePreset(
            name="P128",
            slug="portfolio",
            display_name="Portfolio",
            topology="eight_divisions_program",
            composition=(
                Seat("primary", 1, "", "Primary"),
                Seat("division_coordinator", 8, "primary", "Division coordinators"),
                Seat("program_office", 4, "primary", "Program office"),
                Seat("lead", 20, "division_coordinator", "Leads"),
                Seat("worker", 72, "lead", "Workers"),
                Seat("verifier", 23, "primary", "Verifiers"),
            ),
            mail=_mail("federated_portfolio", channels=True, digest="portfolio"),
            escalation=_escalation(
                (1, "lead"), (2, "division_coordinator"), (3, "program_office"), (4, "primary")
            ),
            verification=_verification(
                23, mode="dual_high_risk", per_step=True, dual_high_risk=True, cross_review="cross_division"
            ),
            worktrees="required",
            campaigns="on",
            ui=_ui("portfolio", "cockpit", "federation", "portfolio_digest", "capacity", "needs_you"),
            best_for="a portfolio: hundreds of agents across federated swarms (batch, not interactive)",
            overflow_behavior="queue_park",
            notes="Surplus seats are queued/parked on a smaller host; control/verification never deadlocks.",
        ),
    )
    return {preset.name: preset for preset in presets}


PROFILES: dict[str, ProfilePreset] = _build()

#: Number of logical seats per profile, in ladder order.
PROFILE_SEATS: dict[str, int] = {name: PROFILES[name].seats for name in PROFILE_NAMES}


# --------------------------------------------------------------------------- #
# Resolution / validation
# --------------------------------------------------------------------------- #


def normalise_profile(value: Any) -> str:
    """Return the canonical ``P<N>`` token for *value* (``""`` when unknown).

    Accepts ``"P5"``, ``"p5"``, ``" 5 "``, ``5`` or the profile slug (``"squad"``).
    """
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        text = f"P{int(value)}"
    else:
        text = str(value).strip().upper().replace("_", "").replace("-", "").replace(" ", "")
        if text.startswith("PROFILE"):
            text = text[len("PROFILE"):]
        if text and text[0].isdigit():
            text = f"P{text}"
    if text in PROFILES:
        return text
    lowered = str(value).strip().lower()
    for preset in PROFILES.values():
        if preset.slug == lowered or preset.display_name.lower() == lowered:
            return preset.name
    return ""


def resolve_profile(value: Any = DEFAULT_PROFILE) -> ProfilePreset:
    """Resolve *value* to a preset; unknown/empty names fall back to the default."""
    return PROFILES.get(normalise_profile(value)) or PROFILES[DEFAULT_PROFILE]


def is_valid_profile(value: Any) -> bool:
    """True when *value* names a preset on the ladder."""
    return bool(normalise_profile(value))


def validate_profile_config(value: Any) -> tuple[bool, str]:
    """Validate the ``profile`` config key. Returns ``(ok, reason)``; never raises."""
    if value is None:
        return True, "empty value uses the default profile"
    if isinstance(value, bool):
        return False, "profile must be a preset name such as 'P5'"
    text = str(value).strip()
    if not text:
        return True, "empty value uses the default profile"
    if is_auto_profile(text):
        return True, f"{AUTO_PROFILE} sizes the team from the goal at launch"
    if normalise_profile(text):
        return True, ""
    expected = " | ".join(PROFILE_NAMES)
    return False, f"unknown profile {text!r} (expected one of: {AUTO_PROFILE} | {expected})"


def seat_for_role(preset: ProfilePreset | str, role: Any) -> Seat | None:
    """Return the preset seat a concrete role occupies, or ``None`` if custom."""
    prof = preset if isinstance(preset, ProfilePreset) else resolve_profile(preset)
    key = str(role or "").strip().lower().replace("-", "_").replace(" ", "_")
    if not key:
        return None
    kind = _SEAT_FOR_ROLE.get(key, key)
    by_role = {seat.role: seat for seat in prof.composition}
    if kind in by_role:
        return by_role[kind]
    for fallback in _SEAT_FALLBACK.get(kind, ()):
        if fallback in by_role:
            return by_role[fallback]
    return None


def seat_kind_for_role(role: Any) -> str:
    """Map a concrete role name onto its seat kind (``""`` when unmapped)."""
    key = str(role or "").strip().lower().replace("-", "_").replace(" ", "_")
    if not key:
        return ""
    return _SEAT_FOR_ROLE.get(key, key if key in SEAT_ROLES else "")


def validate_seats(preset: ProfilePreset | str, roles: Iterable[Any]) -> dict[str, Any]:
    """Advisory check of requested roles against a preset's seat composition.

    Never rejects anything: a role that is not a preset seat is reported as a
    *custom* role (allowed), and a request larger than the preset composition is
    reported as an overage (also allowed — the profile is a preset, not a cap).
    """
    prof = preset if isinstance(preset, ProfilePreset) else resolve_profile(preset)
    requested = [str(role or "").strip().lower() for role in roles if str(role or "").strip()]
    known: list[str] = []
    custom: list[str] = []
    by_kind: dict[str, int] = {}
    for role in requested:
        seat = seat_for_role(prof, role)
        if seat is None:
            custom.append(role)
            continue
        known.append(role)
        by_kind[seat.role] = by_kind.get(seat.role, 0) + 1
    overage: dict[str, dict[str, int]] = {}
    for kind, count in by_kind.items():
        capacity = sum(int(seat.count) for seat in prof.composition if seat.role == kind)
        if capacity and count > capacity:
            overage[kind] = {"requested": count, "preset": capacity}
    return {
        "profile": prof.name,
        "preset_seats": prof.seats,
        "requested": len(requested),
        "known_roles": known,
        "custom_roles": custom,
        "overage": overage,
        "within_preset": not custom and not overage,
        "caps_roles": False,
        "note": (
            f"{prof.name} is a preset composition, not a cap: custom roles and extra lanes are allowed."
            if custom or overage
            else f"All requested roles match {prof.name} seat composition."
        ),
    }


def profile_spec(name: Any = DEFAULT_PROFILE, *, strict: bool = False) -> dict[str, Any]:
    """Return the JSON-ready spec for a profile preset.

    Unknown names fall back to :data:`DEFAULT_PROFILE` and record ``requested`` /
    ``fallback`` so a host can surface the correction. ``strict=True`` raises
    ``ValueError`` instead — for a config-loading path that must not guess.
    """
    canonical = normalise_profile(name)
    if not canonical:
        if strict:
            raise ValueError(validate_profile_config(name)[1])
        spec = dict(PROFILES[DEFAULT_PROFILE].to_dict())
        spec["requested"] = str(name or "")
        spec["fallback"] = True
        spec["valid"] = False
        return spec
    spec = dict(PROFILES[canonical].to_dict())
    spec["requested"] = canonical
    spec["fallback"] = False
    spec["valid"] = True
    return spec


def list_profiles() -> list[dict[str, Any]]:
    """Specs for the whole ladder, ascending."""
    return [profile_spec(name) for name in PROFILE_NAMES]


def profile_for_seats(seats: int) -> ProfilePreset:
    """Smallest preset whose composition covers *seats* logical seats."""
    try:
        want = max(1, int(seats))
    except (TypeError, ValueError):
        want = 1
    for name in PROFILE_NAMES:
        preset = PROFILES[name]
        if preset.seats >= want:
            return preset
    return PROFILES[PROFILE_NAMES[-1]]


def current_profile(config: Mapping[str, Any] | None = None) -> ProfilePreset:
    """Resolve the ``profile`` plugin setting (invalid/empty -> default)."""
    value = (config or {}).get("profile") if isinstance(config, Mapping) else None
    return resolve_profile(value)


# --------------------------------------------------------------------------- #
# Elastic auto-sizing (v26.0 Wave 3.1)
# --------------------------------------------------------------------------- #

#: Tokens that mean "size the team from the goal at launch".
_AUTO_TOKENS: frozenset[str] = frozenset({"auto", "autoteam", "adaptive", "elastic", "sizeauto"})

# ── Wave 28.8: Coupling-Aware Topology Law ───────────────────────────────────
# Score Turn-0 tasks on Parallel Fanout Width vs. Sequential State Coupling:
#   * trivial -> Solo-Turbo (1 builder, zero handoff)
#   * tightly-coupled sequential state chain -> P4-Ring (1 continuous builder + 3 read-only scouts/critics)
#   * wide decomposable -> multi-workstream P7-P16
_COUPLING_SEQUENTIAL_TOKENS: tuple[str, ...] = (
    "sequential",
    "sequentially",
    "state machine",
    "state-chain",
    "state chain",
    "stateful pipeline",
    "tightly coupled",
    "tightly-coupled",
    "coupled state",
    "shared mutable state",
    "one after another",
    "step by step",
    "step-by-step",
    "serial pipeline",
    "sequential pipeline",
    "handoff chain",
    "rides on the previous",
    "each step depends",
    "depends on the previous",
    "same file",
    "single file state",
    "lexer parser ast",
    "compiler pipeline",
)
_COUPLING_TRANSITION_TOKENS: tuple[str, ...] = (
    " then ",
    " after that",
    " followed by",
    " before moving on",
    " in order",
    " pass the result",
    " feeds into",
)
_COUPLING_FANOUT_TOKENS: tuple[str, ...] = (
    "parallel",
    "in parallel",
    "independent",
    "independently",
    "workstreams",
    "workstream",
    "parallel pods",
    "fan out",
    "fanout",
    "fan-out",
    "across modules",
    "across packages",
    "across services",
    "every module",
    "each module",
    "every surface",
    "all surfaces",
    "multi-surface",
    "full-stack",
    "full stack",
    "end-to-end",
    "multiple components",
    "multiple subsystems",
    "several features",
    "per component",
    "each component",
)
_TRIVIAL_COUPLING_TOKENS: tuple[str, ...] = (
    "typo",
    "one-line",
    "one line",
    "single file",
    "quick fix",
    "small bug",
    "direct question",
    "explain",
    "rename",
    "trivial",
)
_P4_RING_COMPOSITION: tuple[dict[str, Any], ...] = (
    {
        "role": "builder",
        "seat": "builder",
        "slot_class": "worker",
        "count": 1,
        "read_only": False,
        "continuous": True,
        "label": "1 Continuous Builder (sole writer)",
    },
    {
        "role": "scout",
        "seat": "scout",
        "slot_class": "worker",
        "count": 1,
        "read_only": True,
        "continuous": False,
        "label": "Read-Only Scout (fan-out reconnaissance)",
    },
    {
        "role": "critic",
        "seat": "critic",
        "slot_class": "verify",
        "count": 1,
        "read_only": True,
        "continuous": False,
        "label": "Read-Only Critic (assumption falsifier)",
    },
    {
        "role": "verifier",
        "seat": "verifier",
        "slot_class": "verify",
        "count": 1,
        "read_only": True,
        "continuous": False,
        "label": "Read-Only Verifier (independent evidence scout)",
    },
)


def score_coupling(
    goal: Any = "",
    *,
    constraints: Any = "",
    acceptance: Any = "",
    paths: Any = None,
    project_root: str = "",
    file_index: Mapping[str, Any] | None = None,
    fanout_units: int | None = None,
) -> dict[str, Any]:
    """Deterministic Turn-0 score of Parallel Fanout Width vs. Sequential State Coupling.

    Pure function of its inputs (no clock, no randomness, sorted traversal). Returns the raw
    signals and the chosen coupling-aware topology law (:func:`coupling_topology`).
    """
    text = " ".join(str(part or "").strip() for part in (goal, constraints, acceptance)).strip()
    lowered = f" {text.lower()} "
    est = estimate_profile(
        goal,
        constraints=constraints,
        acceptance=acceptance,
        paths=paths,
        project_root=project_root,
        file_index=file_index,
    )
    explicit = _loose_paths(paths)
    referenced = sorted({m.group(1) for m in _FILE_REF_RE.finditer(text)})
    files = sorted({p.lower() for p in (*explicit, *referenced)})
    file_count = int(est.get("estimated_files") or len(files) or 0)
    surfaces = list(est.get("surfaces") or [])

    seq_hits = [tok.strip() for tok in _COUPLING_SEQUENTIAL_TOKENS if tok in lowered]
    trans_hits = [tok.strip() for tok in _COUPLING_TRANSITION_TOKENS if tok in lowered]
    fan_hits = [tok.strip() for tok in _COUPLING_FANOUT_TOKENS if tok in lowered]
    trivial_hits = [tok.strip() for tok in _TRIVIAL_COUPLING_TOKENS if tok in lowered]

    # Structural fanout: disjoint top-level path buckets named by the task.
    buckets: set[str] = set()
    for p in files:
        parts = [seg for seg in p.replace("\\", "/").split("/") if seg]
        if not parts:
            continue
        key = "/".join(parts[:2]) if len(parts) > 2 and parts[0] in ("packages", "apps", "src") else parts[0]
        buckets.add(key)
    if fanout_units is not None:
        try:
            structural_fanout = max(0, int(fanout_units))
        except (TypeError, ValueError):
            structural_fanout = len(buckets)
    else:
        structural_fanout = max(len(buckets), 1 if files else 0)

    seq_raw = len(seq_hits) + 0.5 * len(trans_hits)
    sequential_coupling = round(min(1.0, seq_raw * 0.35), 3)
    fanout_width = max(0, structural_fanout, min(16, len(fan_hits) + len(surfaces)))

    signals: list[str] = []
    if seq_hits:
        signals.append(f"sequential:{seq_hits[0]}")
    if trans_hits:
        signals.append(f"transitions:{len(trans_hits)}")
    if fan_hits:
        signals.append(f"fanout:{fan_hits[0]}")
    if trivial_hits:
        signals.append(f"trivial:{trivial_hits[0]}")
    if files:
        signals.append(f"files:{file_count}")
    if surfaces:
        signals.append(f"surfaces:{len(surfaces)}")
    signals.append(f"fanout_width:{fanout_width}")

    band = str(est.get("band") or "")
    strong_sequential = sequential_coupling >= 0.6 or len(seq_hits) >= 2 or any(
        tok in seq_hits for tok in ("state machine", "state chain", "state-chain", "tightly coupled", "tightly-coupled", "sequential")
    )
    strong_fanout = len(fan_hits) >= 2 or (len(surfaces) >= 2 and bool(fan_hits)) or len(buckets) >= 3
    words = len(text.split())

    if trivial_hits and not seq_raw and not fan_hits or (band == "single" and not seq_raw and fanout_width <= 1 and file_count <= 1 and (words <= 14 or bool(trivial_hits))):
        law = "solo_turbo"
        profile, seats, workstreams = "P3", 1, 1
        topology = "Solo-Turbo"
        composition = (
            {
                "role": "builder",
                "seat": "builder",
                "slot_class": "worker",
                "count": 1,
                "read_only": False,
                "continuous": True,
                "label": "Solo Builder (full tools, zero handoff)",
            },
        )
        reason = "one contained change with no sequential chain or parallel width -> Solo-Turbo"
    elif strong_sequential and not (strong_fanout and sequential_coupling < 0.6 and len(seq_hits) <= 1):
        law = "p4_ring"
        profile, seats, workstreams = "P5", 4, 1
        topology = "P4-Ring"
        composition = _P4_RING_COMPOSITION
        reason = (
            "tightly-coupled sequential state chain -> P4-Ring: 1 continuous builder + 3 parallel "
            "read-only scouts/critics (no multi-writer telephone loss)"
        )
    elif strong_fanout or band == "multi_surface" or fanout_width >= 2:
        units = max(2, min(16, fanout_width or (len(surfaces) or 2)))
        if units <= 2:
            profile, workstreams = "P7", 2
        elif units <= 3:
            profile, workstreams = "P9", 3
        elif units <= 5:
            profile, workstreams = "P12", 4
        else:
            profile, workstreams = "P16", max(4, min(12, units))
        seats = int(PROFILES[profile].seats)
        law = "wide"
        topology = f"Wide {profile} ({workstreams} workstreams)"
        composition = (
            {
                "role": "coordinator",
                "seat": "coordinator",
                "slot_class": "control",
                "count": 1,
                "read_only": False,
                "continuous": True,
                "label": "Coordinator (multi-workstream fanout/gather)",
            },
            {
                "role": "worker",
                "seat": "worker",
                "slot_class": "worker",
                "count": max(1, seats - 3),
                "read_only": False,
                "continuous": False,
                "label": f"{max(1, seats - 3)} parallel workstream builders",
            },
            {
                "role": "verifier",
                "seat": "verifier",
                "slot_class": "verify",
                "count": 1,
                "read_only": True,
                "continuous": False,
                "label": "Independent verifier",
            },
        )
        reason = f"wide decomposable task (fanout width {fanout_width}) -> multi-workstream {profile} ({workstreams} workstreams)"
    else:
        # Multi-file, one surface, no sequential state chain -> small coordinated team.
        law = "wide" if fanout_width >= 2 or file_count >= 5 else "solo_turbo" if file_count <= 1 else "wide"
        if law == "solo_turbo":
            profile, seats, workstreams = "P3", 1, 1
            topology = "Solo-Turbo"
            composition = (
                {
                    "role": "builder",
                    "seat": "builder",
                    "slot_class": "worker",
                    "count": 1,
                    "read_only": False,
                    "continuous": True,
                    "label": "Solo Builder (full tools, zero handoff)",
                },
            )
            reason = "single-file change with no coupling or fanout -> Solo-Turbo"
        else:
            profile, workstreams, seats = "P7", 2, int(PROFILES["P7"].seats)
            topology = "Wide P7 (2 workstreams)"
            composition = (
                {
                    "role": "coordinator",
                    "seat": "coordinator",
                    "slot_class": "control",
                    "count": 1,
                    "read_only": False,
                    "continuous": True,
                    "label": "Coordinator (multi-workstream fanout/gather)",
                },
                {
                    "role": "worker",
                    "seat": "worker",
                    "slot_class": "worker",
                    "count": max(1, seats - 3),
                    "read_only": False,
                    "continuous": False,
                    "label": f"{max(1, seats - 3)} parallel workstream builders",
                },
                {
                    "role": "verifier",
                    "seat": "verifier",
                    "slot_class": "verify",
                    "count": 1,
                    "read_only": True,
                    "continuous": False,
                    "label": "Independent verifier",
                },
            )
            reason = f"{file_count or 'a few'} files with parallel width {fanout_width} -> multi-workstream {profile}"

    return {
        "ok": True,
        "law": law,
        "topology": topology,
        "profile": profile,
        "seats": int(seats),
        "workstreams": int(workstreams),
        "fanout_width": int(fanout_width),
        "sequential_coupling": float(sequential_coupling),
        "coupling_score": float(sequential_coupling),
        "composition": [dict(c) for c in composition],
        "read_only_scouts": sum(int(c.get("count") or 0) for c in composition if c.get("read_only")),
        "single_writer": law == "p4_ring" or (law == "solo_turbo"),
        "signals": signals,
        "band": band,
        "estimated_files": file_count,
        "surfaces": surfaces,
        "reason": reason,
        "deterministic": True,
    }


def coupling_topology(
    goal: Any = "",
    *,
    constraints: Any = "",
    acceptance: Any = "",
    paths: Any = None,
    project_root: str = "",
    file_index: Mapping[str, Any] | None = None,
    fanout_units: int | None = None,
) -> dict[str, Any]:
    """The Wave 28.8 Coupling-Aware Topology Law (alias of :func:`score_coupling`)."""
    return score_coupling(
        goal,
        constraints=constraints,
        acceptance=acceptance,
        paths=paths,
        project_root=project_root,
        file_index=file_index,
        fanout_units=fanout_units,
    )


#: Convenience aliases.
topology_for_goal = coupling_topology
coupling_law = coupling_topology

#: Stable alias for callers that ask \"which topology should this Turn-0 task use?\".
select_topology = coupling_topology

#: The only ladder the live elastic promotion may climb (plan 3.1: P3 → P5 → P7 → P12).
PROMOTION_CHAIN: tuple[str, ...] = ("P3", "P5", "P7", "P12")

#: Directory names a repo index never descends into.
_INDEX_IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "vendor",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
        "target",
        ".next",
        ".turbo",
        "coverage",
        ".idea",
        ".vscode",
    }
)

#: File extensions that count as work surface in a repo index.
_INDEX_SOURCE_EXTS: frozenset[str] = frozenset(
    {
        ".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".svelte",
        ".go", ".rs", ".java", ".kt", ".swift", ".rb", ".php", ".cs", ".c", ".h", ".cpp",
        ".css", ".scss", ".html", ".sql", ".sh", ".ps1", ".md", ".mdx", ".rst",
    }
)

#: A path-like token in the goal that names an editable file.
_FILE_REF_RE = re.compile(
    r"(?<![\w./-])((?:[\w.-]+/)*[\w.-]+\.(?:py|pyi|js|mjs|cjs|ts|tsx|jsx|md|mdx|ya?ml|json|toml|css|scss|html|sql|sh|go|rs|java|kt|swift|rb|php|cs|c|h|cpp))(?![A-Za-z0-9_])",
    re.IGNORECASE,
)

#: Path segment -> canonical surface bucket (so a path and a goal keyword agree).
_SURFACE_ALIASES: dict[str, str] = {
    "plugin": "plugin",
    "plugins": "plugin",
    "server": "gateway",
    "gateway": "gateway",
    "dashboard": "gateway",
    "api": "gateway",
    "desktop": "desktop",
    "ui": "desktop",
    "app": "desktop",
    "docs": "docs",
    "doc": "docs",
    "documentation": "docs",
    "scripts": "cli",
    "script": "cli",
    "bin": "cli",
    "cli": "cli",
    "skills": "skills",
    "tests": "tests",
    "test": "tests",
}

#: Surface buckets: (surface label, keyword list). Matched via word-boundary regexes.
_SURFACE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "plugin",
        (
            "plugin", "hive_", "bus.py", "board_state", "tool handler", "_tools", "_bus",
            "_runner", "_hooks", "_guard", "_oracles", "_board", "pytest", "tool schema",
        ),
    ),
    (
        "desktop",
        (
            "desktop", "cockpit", "composer", "panel", "plugin.js", "five-tab",
            "tabs", "ssr", "react", "mascot", "status pill",
        ),
    ),
    (
        "gateway",
        ("gateway", "dashboard", "fastapi", "endpoint", "api route", "http route", "backend route", "sse", "websocket"),
    ),
    ("docs", ("docs/", "readme", "changelog", "documentation", "adr", "guide")),
    ("cli", ("cli", "/swarm", "installer", "scripts/install", "uninstall")),
    ("skills", ("skill", "playbook")),
)


def _compile_surface_pattern(token: str) -> re.Pattern[str]:
    """Compile a collision-safe word-boundary regex for one surface keyword."""
    if token.endswith("_"):
        return re.compile(rf"\b{re.escape(token)}\w*", re.IGNORECASE)
    if token.startswith("/"):
        return re.compile(rf"(?:^|[\s`'\"(\[,]){re.escape(token)}\b", re.IGNORECASE)
    if "/" in token:
        if token.endswith("/"):
            return re.compile(rf"(?:^|[\s`'\"(\[,]){re.escape(token)}", re.IGNORECASE)
        return re.compile(rf"(?:^|[\s`'\"(\[,]){re.escape(token)}\b", re.IGNORECASE)
    if token.startswith("_"):
        return re.compile(rf"(?<![A-Za-z0-9]){re.escape(token)}\b", re.IGNORECASE)
    return re.compile(rf"\b{re.escape(token)}\b", re.IGNORECASE)


_SURFACE_KEYWORD_RES: tuple[tuple[str, tuple[re.Pattern[str], ...]], ...] = tuple(
    (label, tuple(_compile_surface_pattern(word) for word in words))
    for label, words in _SURFACE_KEYWORDS
)

#: Words that mean "one small, contained change".
_SINGLE_SIGNALS: tuple[str, ...] = (
    "typo", "one file", "single file", "small bug", "one-line", "one line", "quick fix",
    "direct question", "explain", "why does", "docstring", "rename", "pocket", "just ", "trivial",
)

#: Words that mean "a feature spanning a handful of files on one surface".
_MULTI_FILE_SIGNALS: tuple[str, ...] = (
    "feature", "implement", "add ", "refactor", "extend", "wire up", "several files",
    "multi-file", "multi file", "endpoint", "migrate", "paginate", "tests for",
)

#: Words that mean "work that spans more than one surface".
_MULTI_SURFACE_SIGNALS: tuple[str, ...] = (
    "wave", "across", "every surface", "all surfaces", "multi-surface", "multi surface",
    "end-to-end", "end to end", "full stack", "full-stack", "release", "rewrite",
    "program", "campaign", "benchmark suite", "portfolio", "company-wide",
)

#: The subset of the above that alone justifies a multi-surface band (the rest only corroborate).
_STRONG_SCOPE_SIGNALS: tuple[str, ...] = (
    "every surface", "all surfaces", "multi-surface", "multi surface", "end-to-end",
    "end to end", "full stack", "full-stack", "portfolio", "company-wide",
)


def is_auto_profile(value: Any) -> bool:
    """True when *value* asks for elastic sizing (unset, empty, or an ``auto`` spelling)."""
    if value is None or isinstance(value, bool):
        return True
    text = str(value).strip().lower().replace("-", "_").replace(" ", "_").replace(".", "")
    if not text:
        return True
    if text in _AUTO_TOKENS:
        return True
    if text.startswith("profile"):
        text = text[len("profile"):].strip("_:. -/")
        return text in _AUTO_TOKENS
    return False


def _loose_paths(paths: Any) -> list[str]:
    if paths is None:
        return []
    raw = [paths] if isinstance(paths, str) else list(paths) if isinstance(paths, (list, tuple, set)) else []
    out: list[str] = []
    for item in raw:
        text = str(item or "").strip().replace("\\", "/").lstrip("./")
        if text and text not in out:
            out.append(text)
    return out


def _surface_of_path(path: str) -> str:
    """Deterministic surface label for one repo-relative path (``plugin``, ``desktop``, ``docs``...).

    Path labels collapse onto the same buckets the goal keywords use, so ``packages/plugin``
    and the word "plugin" count as **one** surface instead of two.
    """
    parts = [p for p in str(path or "").replace("\\", "/").split("/") if p and p != "."]
    if not parts:
        return ""
    lowered = [p.lower() for p in parts]
    if "tests" in lowered or any(p.startswith("test_") for p in lowered):
        return "tests"
    if "packages" in lowered:
        idx = lowered.index("packages")
        if idx + 1 < len(lowered):
            return _SURFACE_ALIASES.get(lowered[idx + 1], lowered[idx + 1])
    head = lowered[0]
    return _SURFACE_ALIASES.get(head, head)


def index_repo(project_root: str, *, max_depth: int = 2, max_entries: int = 400) -> dict[str, Any]:
    """Bounded, deterministic index of a repo root (top-level surfaces + file counts).

    Walks at most ``max_depth`` levels and ``max_entries`` directory entries, sorted,
    skipping dependency/build/VCS trees. Never raises: an unreadable or missing root
    returns an empty index with ``ok`` false, so the estimate degrades to goal text only.
    """
    root = str(project_root or "").strip()
    out: dict[str, Any] = {
        "ok": False,
        "root": root,
        "surfaces": [],
        "source_files": 0,
        "truncated": False,
        "capped": False,
    }
    if not root or not os.path.isdir(root):
        return out
    surfaces: dict[str, int] = {}
    source_files = 0
    seen = 0
    stack: list[tuple[str, str, int]] = [(root, "", 0)]
    try:
        while stack:
            abs_dir, rel_dir, depth = stack.pop()
            if seen >= max_entries:
                out["capped"] = True
                break
            try:
                entries = sorted(os.scandir(abs_dir), key=lambda e: e.name.lower())
            except OSError:
                continue
            for entry in entries:
                seen += 1
                if seen >= max_entries:
                    out["capped"] = True
                    break
                name = entry.name
                rel = f"{rel_dir}/{name}" if rel_dir else name
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if name.lower() in _INDEX_IGNORED_DIRS or name.startswith("."):
                            continue
                        if depth < max_depth:
                            stack.append((entry.path, rel, depth + 1))
                        continue
                    ext = os.path.splitext(name)[1].lower()
                except OSError:
                    continue
                if ext not in _INDEX_SOURCE_EXTS:
                    continue
                source_files += 1
                label = _surface_of_path(rel)
                if label:
                    surfaces[label] = surfaces.get(label, 0) + 1
    except Exception:  # pragma: no cover - a hostile FS must never break sizing
        out["truncated"] = True
    out["ok"] = True
    out["surfaces"] = sorted(surfaces)
    out["surface_files"] = {key: surfaces[key] for key in sorted(surfaces)}
    out["source_files"] = int(source_files)
    out["entries_scanned"] = int(seen)
    return out


def estimate_profile(
    goal: Any = "",
    *,
    constraints: Any = "",
    acceptance: Any = "",
    paths: Any = None,
    project_root: str = "",
    file_index: Mapping[str, Any] | None = None,
    default: str = DEFAULT_PROFILE,
) -> dict[str, Any]:
    """Deterministic turn-0 blast-radius estimate: goal + explicit paths + repo index -> preset.

    The ladder mapping is fixed by plan 3.1:

    * single file / small bug / direct question -> ``P3``;
    * multi-file work (2–8 files, one surface) -> ``P5`` / ``P7``;
    * multi-surface work -> ``P9`` / ``P12``.

    Pure function of its inputs (no clock, no randomness, sorted traversal), so the same
    goal and repo always pick the same preset.
    """
    text = " ".join(
        str(part or "").strip()
        for part in (goal, constraints, acceptance)
    ).strip()
    lowered = text.lower()
    explicit = _loose_paths(paths)
    referenced = sorted({m.group(1) for m in _FILE_REF_RE.finditer(text)})

    path_surfaces = sorted({s for s in (_surface_of_path(p) for p in explicit) if s})
    ref_surfaces = sorted({s for s in (_surface_of_path(p) for p in referenced) if s})
    keyword_surfaces: list[str] = []
    for label, patterns in _SURFACE_KEYWORD_RES:
        if any(pat.search(text) for pat in patterns):
            keyword_surfaces.append(label)
    surfaces = sorted(set(path_surfaces) | set(ref_surfaces) | set(keyword_surfaces))

    files = {p.lower() for p in explicit} | {p.lower() for p in referenced}
    file_count = len(files)

    idx: Mapping[str, Any] = file_index if isinstance(file_index, Mapping) else {}
    if not idx and project_root:
        idx = index_repo(project_root)

    signals: list[str] = []
    single_hit = [w for w in _SINGLE_SIGNALS if w in lowered]
    multi_file_hit = [w for w in _MULTI_FILE_SIGNALS if w in lowered]
    multi_scope_hit = [w for w in _MULTI_SURFACE_SIGNALS if w in lowered]
    # A scope word ("across", "wave") only *corroborates* a multi-surface read; the band needs
    # real evidence (two or more distinct surfaces) unless the goal says "every surface".
    strong_scope = [w for w in multi_scope_hit if w in _STRONG_SCOPE_SIGNALS]
    if single_hit:
        signals.append(f"single:{single_hit[0].strip()}")
    if multi_file_hit:
        signals.append(f"multi_file:{multi_file_hit[0].strip()}")
    if multi_scope_hit:
        signals.append(f"scope:{multi_scope_hit[0].strip()}")
    if path_surfaces:
        signals.append(f"paths:{len(path_surfaces)}_surfaces")
    if ref_surfaces:
        signals.append(f"refs:{len(ref_surfaces)}_surfaces")
    if referenced:
        signals.append(f"refs:{len(referenced)}_files")

    code_surfaces = sorted(set(path_surfaces) | set(ref_surfaces))
    if (
        strong_scope
        or len(surfaces) >= 3
        or len(code_surfaces) >= 2
        or (len(keyword_surfaces) >= 2 and not code_surfaces)
    ):
        band = "multi_surface"
    elif single_hit and not multi_file_hit and file_count <= 1:
        band = "single"
    elif file_count >= 2 or multi_file_hit:
        band = "multi_file"
    elif file_count == 1:
        band = "single"
    elif len(text.split()) <= 8:
        band = "single"
        signals.append("short_goal")
    else:
        band = "multi_file"
        signals.append("unclassified_goal")

    if band == "single":
        name = "P3" if file_count <= 1 else "P5"
        why = "one contained change" if file_count <= 1 else f"{file_count} files in one lane"
    elif band == "multi_file":
        if file_count <= 4:
            name, why = "P5", f"{file_count or 'a few'} files on one surface"
        elif file_count <= 8:
            name, why = "P7", f"{file_count} files on one surface"
        elif file_count <= 12:
            name, why = "P7", f"{file_count} files on one surface (wide team)"
        else:
            name, why = "P9", f"{file_count} files, more than one lead can hold"
    else:
        if len(surfaces) >= 3 or any(w in lowered for w in ("portfolio", "company-wide", "every surface", "all surfaces")):
            name, why = "P12", f"{len(surfaces) or 'several'} surfaces"
        else:
            name, why = "P9", f"{len(surfaces) or 2} surfaces"
    canonical = normalise_profile(name) or normalise_profile(default) or DEFAULT_PROFILE
    preset = PROFILES[canonical]
    reason = f"{why} -> {canonical} ({preset.slug})"
    return {
        "ok": True,
        "requested": AUTO_PROFILE,
        "profile": canonical,
        "slug": preset.slug,
        "display_name": preset.display_name,
        "seats": preset.seats,
        "band": band,
        "estimated_files": int(file_count),
        "surfaces": surfaces,
        "signals": signals,
        "evidence": {
            "explicit_paths": explicit,
            "referenced_paths": referenced,
            "path_surfaces": path_surfaces,
            "keyword_surfaces": keyword_surfaces,
            "repo": {
                "ok": bool(idx.get("ok")),
                "root": str(idx.get("root") or project_root or ""),
                "surfaces": list(idx.get("surfaces") or []),
                "source_files": int(idx.get("source_files") or 0),
                "capped": bool(idx.get("capped")),
            },
        },
        "reason": reason,
        "deterministic": True,
    }


_DOMAIN_WORKER_ROLES: dict[str, tuple[str, str]] = {
    "research": ("researcher", "researcher"),
    "analysis": ("analyst", "analyst"),
    "analytics": ("analyst", "analyst"),
    "planning": ("planner", "planner"),
    "strategy": ("planner", "planner"),
    "design": ("designer", "designer"),
    "writing": ("documenter", "writer"),
    "docs": ("documenter", "writer"),
    "ops": ("devops", "ops"),
}


def auto_team_plan(preset: ProfilePreset | str = DEFAULT_PROFILE, *, domain: str = "") -> dict[str, Any]:
    """The initial lane plan a fused launch materialises from a preset composition.

    Workers/builders become writer lanes; verifiers become judge lanes; the first turn is
    the coordinator when the preset has one (``P5`` and above) and the builder for the flat
    ``P3`` pocket. This is a *plan*, not a cap: extra lanes stay allowed.
    """
    prof = preset if isinstance(preset, ProfilePreset) else resolve_profile(preset)
    dom = str(domain or "").strip().lower()
    worker_role, worker_prefix_default = _DOMAIN_WORKER_ROLES.get(dom, ("coder", "builder"))
    lanes: list[dict[str, Any]] = []
    judges: list[dict[str, Any]] = []
    w_idx = 0
    v_idx = 0
    for seat in prof.composition:
        kind = seat.slot_class
        if kind == "worker":
            for _ in range(int(seat.count)):
                w_idx += 1
                if worker_role != "coder":
                    prefix = worker_prefix_default
                else:
                    prefix = "builder" if seat.role == "builder" else "coder"
                lanes.append(
                    {
                        "name": f"{prefix}-{w_idx}",
                        "role": worker_role,
                        "seat": seat.role,
                        "slot_class": "worker",
                    }
                )
        elif kind == "verify":
            for _ in range(int(seat.count)):
                v_idx += 1
                judges.append(
                    {
                        "name": f"verifier-{v_idx}",
                        "role": "verifier",
                        "seat": seat.role,
                        "slot_class": "verify",
                    }
                )
    has_coordinator = any(seat.slot_class == "control" and seat.role in ("coordinator", "chief_of_staff") for seat in prof.composition)
    plan: dict[str, Any] = {
        "profile": prof.name,
        "topology": prof.topology,
        "seats": prof.seats,
        "lanes": lanes,
        "judges": judges,
        "first_turn": {
            "role": "coordinator" if has_coordinator else worker_role,
            "name": "coordinator" if has_coordinator else (lanes[0]["name"] if lanes else f"{worker_prefix_default}-1"),
            "reason": (
                "preset has a coordinator seat; dispatch @coordinator first"
                if has_coordinator
                else "flat pocket preset; dispatch the builder lane first"
            ),
        },
        "requires_coordinator_first": has_coordinator,
    }
    if dom:
        plan["domain"] = dom
    return plan


def promotion_decision(
    current: Any,
    *,
    ready_fanout: int = 0,
    active_seats: int = 0,
    chain: Iterable[str] = PROMOTION_CHAIN,
) -> dict[str, Any]:
    """May the profile climb one rung because ready-step fanout outgrew the active seats?

    Promotion is deliberately conservative (plan 3.1): only along ``P3 → P5 → P7 → P12``,
    only when *disjoint* ready fanout strictly exceeds the seats actually active, and only
    one rung per call. Capacity still comes from the host, so a preset above the host's
    decode width simply degrades instead of over-spawning.
    """
    ladder = tuple(normalise_profile(name) or "" for name in chain)
    ladder = tuple(name for name in ladder if name)
    cur = normalise_profile(current)
    fanout = max(0, int(ready_fanout or 0))
    seats = max(0, int(active_seats or 0)) or (PROFILES[cur].seats if cur else 0)
    out: dict[str, Any] = {
        "promote": False,
        "from": cur,
        "to": cur,
        "fanout": fanout,
        "seats": seats,
        "chain": list(ladder),
    }
    if not cur:
        out["reason"] = "current profile is unknown; no elastic promotion"
        return out
    if cur not in ladder:
        out["reason"] = f"{cur} is outside the elastic chain {' -> '.join(ladder)}"
        return out
    pos = ladder.index(cur)
    if pos + 1 >= len(ladder):
        out["reason"] = f"{cur} is the top of the elastic chain"
        return out
    target = ladder[pos + 1]
    if fanout <= seats:
        out["reason"] = f"ready fanout {fanout} fits {seats} active seats"
        return out
    if PROFILES[target].seats <= PROFILES[cur].seats:
        out["reason"] = f"{target} would not add seats over {cur}"
        return out
    out.update(
        {
            "promote": True,
            "to": target,
            "seats_to": PROFILES[target].seats,
            "reason": f"ready fanout {fanout} exceeds {seats} active seats -> {target}",
        }
    )
    return out


def retrench_decision(
    lanes: Iterable[Mapping[str, Any]],
    *,
    profile: Any = DEFAULT_PROFILE,
    ready_fanout: int = 0,
    converging: bool = False,
    retire_idle: bool = True,
) -> dict[str, Any]:
    """Which surplus lanes park (or retire) as waves converge.

    Control and verification seats are never parked — a converging swarm still has to land
    and be judged. Busy lanes are never touched mid-step; only idle lanes beyond the
    profile's worker seats are parked, most recently named first, and only lanes that are
    already idle at convergence are retired.
    """
    prof = profile if isinstance(profile, ProfilePreset) else resolve_profile(profile)
    worker_seats = int(prof.seats_by_class.get("worker", 0) or 0)
    fanout = max(0, int(ready_fanout or 0))
    at_convergence = bool(converging) or fanout == 0
    rows: list[dict[str, Any]] = []
    for raw in lanes or ():
        if not isinstance(raw, Mapping):
            continue
        name = str(raw.get("name") or raw.get("lane") or raw.get("role_name") or "").strip()
        if not name:
            continue
        role = str(raw.get("role") or raw.get("role_profile") or raw.get("seat") or "").strip().lower()
        kind = seat_kind_for_role(role) or str(raw.get("slot_class") or "").strip().lower()
        state = str(raw.get("state") or "").strip().lower()
        busy = bool(raw.get("busy")) or state in ("active", "spawning", "waiting", "running")
        rows.append({"name": name, "role": role, "kind": kind, "state": state, "busy": busy})
    rows.sort(key=lambda r: r["name"].lower())
    keep: list[dict[str, Any]] = []
    workers: list[dict[str, Any]] = []
    for row in rows:
        if row["kind"] in (
            "primary",
            "coordinator",
            "chief_of_staff",
            "division_coordinator",
            "program_office",
            "lead",
            "verifier",
        ):
            keep.append(row)  # control + verification never park: the swarm must still land and be judged
        elif row["kind"] in ("worker", "builder", ""):
            workers.append(row)
        else:
            keep.append(row)  # a custom seat kind is never retrenched silently
    keep_workers = max(0, worker_seats) or len(workers)
    surplus = max(0, len(workers) - keep_workers)
    if not at_convergence:
        return {
            "profile": prof.name,
            "converging": False,
            "fanout": fanout,
            "keep": keep + workers,
            "park": [],
            "retire": [],
            "surplus": surplus,
            "reason": f"ready fanout {fanout} still needs {len(workers)} lanes; nothing parked",
        }
    # Busy lanes first, then earliest names: the first `keep_workers` survive; the rest park/retire.
    ordered = sorted(workers, key=lambda r: (not r["busy"], r["name"].lower()))
    park: list[dict[str, Any]] = []
    retire: list[dict[str, Any]] = []
    for idx, row in enumerate(ordered):
        if idx < keep_workers or row["busy"]:
            keep.append(row)
            continue
        if retire_idle and row["state"] in ("done", "idle", "retired"):
            retire.append(row)
        else:
            park.append(row)
    return {
        "profile": prof.name,
        "converging": True,
        "fanout": fanout,
        "keep": keep,
        "park": park,
        "retire": retire,
        "surplus": surplus,
        "reason": (
            f"converged: {len(park)} lane(s) park, {len(retire)} retire, {len(keep)} stay"
            if (park or retire)
            else f"converged inside {keep_workers} worker seat(s); nothing to park"
        ),
    }


def elastic_resize(
    current: Any,
    *,
    ready_fanout: int = 0,
    active_seats: int = 0,
    lanes: Iterable[Mapping[str, Any]] = (),
    converging: bool = False,
) -> dict[str, Any]:
    """One combined elastic evaluation: promote first, then retrench the resulting profile.

    ``@coordinator``/the outer loop calls this on a tick; it is idempotent for the same
    inputs, so re-evaluating never oscillates between rungs.
    """
    promo = promotion_decision(current, ready_fanout=ready_fanout, active_seats=active_seats)
    effective = promo["to"] if promo.get("promote") else (normalise_profile(current) or DEFAULT_PROFILE)
    retrench = retrench_decision(
        lanes,
        profile=effective,
        ready_fanout=ready_fanout,
        converging=converging,
    )
    return {
        "profile": effective,
        "from": normalise_profile(current) or DEFAULT_PROFILE,
        "promotion": promo,
        "retrenchment": retrench,
        "changed": bool(promo.get("promote")) or bool(retrench.get("park") or retrench.get("retire")),
    }


__all__ = [
    "AUTO_PROFILE",
    "CROSS_JUDGE_MODES",
    "DEFAULT_PROFILE",
    "DUAL_JUDGE_MODES",
    "PROFILES",
    "PROFILE_NAMES",
    "PROFILE_SEATS",
    "PROMOTION_CHAIN",
    "SEAT_ROLES",
    "ProfilePreset",
    "Seat",
    "auto_team_plan",
    "coupling_topology",
    "coupling_law",
    "current_profile",
    "elastic_resize",
    "estimate_profile",
    "score_coupling",
    "select_topology",
    "topology_for_goal",
    "index_repo",
    "is_auto_profile",
    "is_dual_judge_mode",
    "is_valid_profile",
    "list_profiles",
    "normalise_profile",
    "profile_for_seats",
    "profile_spec",
    "promotion_decision",
    "resolve_profile",
    "retrench_decision",
    "seat_for_role",
    "seat_kind_for_role",
    "validate_profile_config",
    "validate_seats",
    "verification_contract",
]
