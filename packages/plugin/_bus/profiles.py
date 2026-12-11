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
* :func:`profile_spec` — JSON-ready spec for one profile.
* :func:`list_profiles` — specs for the whole ladder.
* :func:`resolve_profile` / :func:`is_valid_profile` / :func:`normalise_profile`.
* :func:`validate_profile_config` — config-key validation (never raises).
* :func:`validate_seats` / :func:`seat_for_role` — advisory spawn validation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

DEFAULT_PROFILE = "P5"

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


def _verification(
    verifiers: int,
    *,
    mode: str,
    per_step: bool = False,
    dual_high_risk: bool = False,
    cross_review: str = "none",
) -> dict[str, Any]:
    return {
        "verifiers": int(verifiers),
        "mode": mode,
        "per_step": bool(per_step),
        "dual_high_risk": bool(dual_high_risk),
        "cross_review": cross_review,
        "independent": True,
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
    if normalise_profile(text):
        return True, ""
    expected = " | ".join(PROFILE_NAMES)
    return False, f"unknown profile {text!r} (expected one of: {expected})"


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


__all__ = [
    "DEFAULT_PROFILE",
    "PROFILES",
    "PROFILE_NAMES",
    "PROFILE_SEATS",
    "SEAT_ROLES",
    "ProfilePreset",
    "Seat",
    "current_profile",
    "is_valid_profile",
    "list_profiles",
    "normalise_profile",
    "profile_for_seats",
    "profile_spec",
    "resolve_profile",
    "seat_for_role",
    "seat_kind_for_role",
    "validate_profile_config",
    "validate_seats",
]
