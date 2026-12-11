"""Swarm bus submodule: capacity.

Logical capacity governor for plan V25.8 — active sessions, engine decode
profiles, reservations, queueing and deadlock freedom.

The inference engine owns sessions, KV caches, decode slots and residency. The
plugin does **not** manage the engine's memory, evict caches, truncate context or
switch the engine. What it sees is a capacity profile reported by the host:

* ``profile``         — engine profile label being served (opaque to the plugin).
* ``active_sessions`` — logical admission ceiling (``0`` = unconfigured/unbounded).
* ``decode_slots``    — sessions decoding in parallel (``0`` = not reported).
* ``context_limit``   — per-agent context of the current profile (``0`` = not set).
* ``tps_class``       — throughput class label (host vocabulary, opaque here).
* ``max_parked``      — parked sessions the host accepts (0 = unbounded).
* ``restore_latency_s`` — host restore time for a parked session (informational).

No engine numbers live in this module. Every ceiling, slot count and context
limit comes from the host/config profile, and :class:`CapacityConfig` defaults to
**unconfigured** (``active_sessions=0``), which admits every request.

Logical states: ``active`` (holds an admission slot), ``queued`` (waiting, holds
nothing), ``parked`` (session the host may restore later, costs no active slot),
``retired``. ``park()``/``unpark()`` are logical transitions; the host owns the
real residency action. Profile switches are host/engine requests with drain,
safe-point and hysteresis — the plugin never switches mid-flight.

Context routing: a spawn carries ``context_budget``. A request above the current
``context_limit`` can only run on a profile whose ``context_limit`` holds it, and
only profiles supplied by the host/config are considered. If the current profile
cannot hold the context the request is queued (never truncated); if no profile
can hold it the result is a typed ``fallback`` asking the caller to split the
task.

Design rules (plan §V25.8):

* Slot classes are ``control`` / ``verify`` / ``lead`` / ``worker`` / ``helper``.
  Control, verify and lead hold active-slot reservations and cannot be starved.
* Workers and helpers may borrow an idle reserved slot. The reserving class
  reclaims it by parking the borrower (never by killing it) when it has demand.
* A spawn request never holds a slot while it waits; it is a queue entry with a
  1-based position, promoted by class priority plus aging.
* Helpers are never a dependency: with no slot, or while latency is degraded, the
  result is a typed ``fallback`` telling the caller to do the work itself.
* Wait-for cycles and control waits past a threshold are reported as
  ``capacity_deadlock`` with a fallback instruction. No role, task, member or
  parked-session count is capped here.

The governor is in-memory and thread-safe. Persisting leases across processes and
calling the host's session/profile API is the integration wave's job.
"""

from __future__ import annotations

import collections
import importlib
import json
import math
import os
import threading
import time
import uuid
from dataclasses import dataclass, field, fields as dataclass_fields
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

# --------------------------------------------------------------------------- #
# Slot classes
# --------------------------------------------------------------------------- #

CONTROL = "control"
VERIFY = "verify"
LEAD = "lead"
WORKER = "worker"
HELPER = "helper"

SLOT_CLASSES: tuple[str, ...] = (CONTROL, VERIFY, LEAD, WORKER, HELPER)

CLASS_RANK: dict[str, int] = {HELPER: 0, WORKER: 10, LEAD: 20, VERIFY: 30, CONTROL: 40}

#: Queue floors. Aging adds at most ``aging_cap`` (90_000), so a worker can never
#: overtake a lead, a lead a verifier, or a verifier control.
_CLASS_PRIORITY_STEP = 100_000

CLASS_BASE_PRIORITY: dict[str, int] = {
    HELPER: 0,
    WORKER: _CLASS_PRIORITY_STEP,
    LEAD: 2 * _CLASS_PRIORITY_STEP,
    VERIFY: 3 * _CLASS_PRIORITY_STEP,
    CONTROL: 4 * _CLASS_PRIORITY_STEP,
}

CAN_SPAWN: dict[str, bool] = {
    CONTROL: True,
    VERIFY: False,
    LEAD: True,
    WORKER: True,
    HELPER: False,
}

#: Which classes may reclaim an active slot by parking the holder, and how.
#: ``immediate`` needs no safe point; ``safe_point`` only parks an agent between
#: turns. Control is sovereign over workers, helpers and idle leads; verification
#: and control leases are never parked by anyone else.
_PREEMPT_MATRIX: dict[str, dict[str, str]] = {
    CONTROL: {HELPER: "immediate", WORKER: "safe_point", LEAD: "safe_point"},
    VERIFY: {HELPER: "immediate", WORKER: "safe_point"},
    LEAD: {HELPER: "immediate", WORKER: "safe_point"},
    WORKER: {HELPER: "immediate"},
    HELPER: {},
}

SLOT_CLASS_SPECS: dict[str, dict[str, Any]] = {
    CONTROL: {
        "reserve": "2 active slots or 15-20% of active",
        "preemptible": "never",
        "can_spawn": True,
        "rank": CLASS_RANK[CONTROL],
    },
    VERIFY: {
        "reserve": "1 active slot or 10% of active",
        "preemptible": "never",
        "can_spawn": False,
        "rank": CLASS_RANK[VERIFY],
    },
    LEAD: {
        "reserve": "1 active slot per active lead (reserve floor = 12.5% of active)",
        "preemptible": "only parked by control, at a safe point",
        "can_spawn": True,
        "rank": CLASS_RANK[LEAD],
    },
    WORKER: {
        "reserve": "elastic (may borrow idle reserved slots)",
        "preemptible": "at a safe point",
        "can_spawn": True,
        "rank": CLASS_RANK[WORKER],
    },
    HELPER: {
        "reserve": "elastic, lowest priority",
        "preemptible": "immediately",
        "can_spawn": False,
        "rank": CLASS_RANK[HELPER],
    },
}

# --------------------------------------------------------------------------- #
# Engine decode profiles (labels only; values come from the host/config)
# --------------------------------------------------------------------------- #

#: Label strings used in prompts and docs. They carry **no** engine numbers: every
#: decode-slot count and context limit is supplied by the host/config profile.
DEPTH = "depth"
BREADTH = "breadth"


@dataclass(frozen=True)
class DecodeProfile:
    """One engine profile as reported by the host. The plugin never switches it."""

    name: str
    decode_slots: int = 0
    context_limit: int = 0
    tps_class: str = ""
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.name,
            "decode_slots": int(self.decode_slots),
            "context_limit": int(self.context_limit),
            "tps_class": self.tps_class,
            "description": self.description,
        }


def decode_profile(name: Any, spec: Mapping[str, Any] | DecodeProfile | None = None) -> DecodeProfile:
    """Build a :class:`DecodeProfile` from host/config data (a label plus values)."""
    if isinstance(spec, DecodeProfile):
        label = normalise_role(spec.name or name)
        if not label:
            raise CapacityError("profile name must be non-empty")
        return DecodeProfile(
            name=label,
            decode_slots=int(spec.decode_slots or 0),
            context_limit=int(spec.context_limit or 0),
            tps_class=str(spec.tps_class or ""),
            description=str(spec.description or ""),
        )
    data = dict(spec) if isinstance(spec, Mapping) else {}
    label = normalise_role(data.get("name") or data.get("profile") or name)
    if not label:
        raise CapacityError("profile name must be non-empty")
    return DecodeProfile(
        name=label,
        decode_slots=int(data.get("decode_slots") or 0),
        context_limit=int(data.get("context_limit") or 0),
        tps_class=str(data.get("tps_class") or ""),
        description=str(data.get("description") or ""),
    )


def decode_profiles(raw: Any) -> dict[str, DecodeProfile]:
    """Normalise a host-supplied ``label -> profile`` catalog.

    There are no built-in profiles: an empty catalog means "the host has not told
    the plugin about any engine profile", and nothing is routed or switched.
    """
    if not raw:
        return {}
    if isinstance(raw, str):
        raise CapacityError("profiles must be a mapping or a list of profile objects")
    if isinstance(raw, Mapping):
        items: Iterable[tuple[Any, Any]] = raw.items()
    else:
        items = [(getattr(item, "name", ""), item) for item in raw]
    catalog: dict[str, DecodeProfile] = {}
    for key, value in items:
        profile = decode_profile(key, value)
        catalog[profile.name] = profile
    return catalog

# --------------------------------------------------------------------------- #
# Logical session states and latency classes
# --------------------------------------------------------------------------- #

ACTIVE = "active"
QUEUED = "queued"
PARKED = "parked"
RETIRED = "retired"

SESSION_STATES: tuple[str, ...] = (ACTIVE, QUEUED, PARKED, RETIRED)

LATENCY_NOMINAL = "nominal"
LATENCY_DEGRADED = "degraded"

# --------------------------------------------------------------------------- #
# Result statuses
# --------------------------------------------------------------------------- #

STATUS_GRANTED = "granted"
STATUS_QUEUED = "queued"
STATUS_CAPACITY_FULL = "capacity_full"
STATUS_DEADLOCK = "capacity_deadlock"
STATUS_FALLBACK = "fallback"
STATUS_VERIFICATION_WAIT = "verification_capacity_wait"
STATUS_PARKED = "parked"
STATUS_RELEASED = "released"
STATUS_RETIRED = "retired"
STATUS_RESOLVED = "resolved"
STATUS_DRAINING = "draining"
STATUS_SWITCHED = "switched"
STATUS_NOOP = "noop"

RESULT_STATUSES: tuple[str, ...] = (
    STATUS_GRANTED,
    STATUS_QUEUED,
    STATUS_CAPACITY_FULL,
    STATUS_DEADLOCK,
    STATUS_FALLBACK,
    STATUS_VERIFICATION_WAIT,
    STATUS_PARKED,
    STATUS_RELEASED,
    STATUS_RETIRED,
    STATUS_RESOLVED,
    STATUS_DRAINING,
    STATUS_SWITCHED,
    STATUS_NOOP,
)

DEADLOCK_FALLBACK = (
    "No safely parkable holder. Finish or park an idle turn, then retry once; "
    "do not poll in a loop."
)
CAPACITY_FULL_FALLBACK = (
    "All active session slots are taken. Complete or park a session, then retry; "
    "or queue the request and continue with work that needs no new member."
)
HELPER_FALLBACK = "No helper slot is available; the caller should do the subtask itself."
HELPER_DEGRADED_FALLBACK = (
    "Latency is degraded (active sessions exceed parallel decode slots); a helper "
    "would make it worse. Do the subtask yourself, or re-request with essential=True."
)
VERIFICATION_FALLBACK = (
    "Verification capacity is unavailable; do not report the work as verified. "
    "Queue the close and retry after a verifier slot frees."
)
PARKED_FULL_FALLBACK = (
    "The host will not accept more parked sessions. Retire this session or complete it."
)
CONTEXT_TOO_LARGE_FALLBACK = (
    "This task needs more context than any engine profile provides. Split it into "
    "sub-tasks; context is never truncated to fit."
)

#: Unconfigured defaults: no profile label, no ceiling, no decode/context values.
DEFAULT_PROFILE = ""

_PRIORITY_HINT_CLAMP = 500

# --------------------------------------------------------------------------- #
# Errors / dataclasses
# --------------------------------------------------------------------------- #


class CapacityError(ValueError):
    """Raised for an impossible configuration or an unknown slot class/profile."""


@dataclass(frozen=True)
class CapacityConfig:
    """Logical capacity profile, normally read from the host/config.

    The defaults are **unconfigured**: ``active_sessions=0`` means "no admission
    ceiling — admit every request", ``decode_slots=0`` means "the host did not
    report a decode width" (so no latency class is asserted) and
    ``context_limit=0`` means "no context routing limit". ``max_parked`` bounds
    parked sessions (0 = unbounded).

    No engine values live here. ``profiles`` is a host/config-supplied
    ``label -> :class:`DecodeProfile``` catalog; a profile label with no catalog
    entry is just a label. Reservation overrides are exact slot counts; when
    omitted the class reserves are derived from the fractions below and always fit
    inside ``active_sessions``.
    """

    profile: str = DEFAULT_PROFILE
    active_sessions: int = 0

    decode_slots: int = 0
    context_limit: int = 0
    tps_class: str = ""

    profiles: Mapping[str, DecodeProfile] | Iterable[Any] = field(default_factory=dict)

    max_parked: int = 0  # 0 = unbounded
    restore_latency_s: float = 2.0
    profile_switch_min_interval_s: float = 30.0

    degraded_latency_factor: float = 2.0

    control_reserve: int | None = None
    verify_reserve: int | None = None
    lead_reserve: int | None = None

    control_reserve_fraction: float = 0.15
    verify_reserve_fraction: float = 0.10
    lead_reserve_fraction: float = 0.125

    lease_ttl_s: float = 120.0
    control_wait_threshold_s: float = 30.0

    aging_per_s: float = 1_000.0
    aging_cap: float = 90_000.0

    max_queue: int | None = None
    helper_on_full: str = "fallback"  # "fallback" | "queue"

    #: The engine's own park/retire hot paths must not hand a slot to a request
    #: whose launcher has already returned (a queued hive_spawn is re-evaluated
    #: when the caller retries). Integration sets this to ``False``.
    auto_pump: bool = True

    clock: Callable[[], float] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "profile", normalise_role(self.profile))
        catalog = decode_profiles(self.profiles)
        object.__setattr__(self, "profiles", catalog)

        object.__setattr__(self, "active_sessions", int(self.active_sessions or 0))
        object.__setattr__(self, "decode_slots", int(self.decode_slots or 0))
        object.__setattr__(self, "context_limit", int(self.context_limit or 0))
        object.__setattr__(self, "tps_class", str(self.tps_class or ""))
        object.__setattr__(self, "max_parked", int(self.max_parked or 0))

        # A configured profile object fills any value the caller left blank.
        known = catalog.get(self.profile)
        if known is not None:
            if int(self.decode_slots) <= 0:
                object.__setattr__(self, "decode_slots", int(known.decode_slots))
            if int(self.context_limit) <= 0:
                object.__setattr__(self, "context_limit", int(known.context_limit))
            if not self.tps_class:
                object.__setattr__(self, "tps_class", known.tps_class)

        if int(self.active_sessions) < 0:
            raise CapacityError("active_sessions must be >= 0 (0 = unconfigured)")
        if int(self.decode_slots) < 0:
            raise CapacityError("decode_slots must be >= 0 (0 = not reported)")
        if int(self.context_limit) < 0:
            raise CapacityError("context_limit must be >= 0 (0 = not set)")
        if int(self.max_parked) < 0:
            raise CapacityError("max_parked must be >= 0 (0 = unbounded)")
        if self.max_queue is not None and int(self.max_queue) < 0:
            raise CapacityError("max_queue must be >= 0 or None")
        if self.helper_on_full not in ("fallback", "queue"):
            raise CapacityError("helper_on_full must be 'fallback' or 'queue'")
        if float(self.degraded_latency_factor) < 1.0:
            raise CapacityError("degraded_latency_factor must be >= 1.0")

    @property
    def configured(self) -> bool:
        """True when the host/config supplied at least one real capacity value."""
        return bool(
            int(self.active_sessions) > 0
            or int(self.decode_slots) > 0
            or int(self.context_limit) > 0
            or self.profiles
        )

    def reserves(self) -> dict[str, int]:
        return derive_reserves(self)


def derive_reserves(config: CapacityConfig) -> dict[str, int]:
    """Derive per-class active-slot reservations that always sum to the profile.

    An unconfigured ceiling (``active_sessions=0``) reserves nothing: admission is
    unbounded and every class may run.
    """
    total = int(config.active_sessions)
    if total <= 0:
        return {"control": 0, "verify": 0, "lead": 0, "elastic": 0}

    def _pick(override: int | None, fraction: float, minimum: int) -> int:
        if override is not None:
            return max(0, min(int(override), total))
        return min(total, max(int(minimum), int(math.ceil(float(fraction) * total))))

    control = _pick(config.control_reserve, config.control_reserve_fraction, 2)
    verify = _pick(config.verify_reserve, config.verify_reserve_fraction, 1)
    lead = _pick(config.lead_reserve, config.lead_reserve_fraction, 1)

    while control + verify + lead > total:
        if lead > 0:
            lead -= 1
        elif verify > 0:
            verify -= 1
        elif control > 0:
            control -= 1
        else:  # pragma: no cover
            break
    elastic = total - control - verify - lead
    return {"control": control, "verify": verify, "lead": lead, "elastic": elastic}


@dataclass(frozen=True)
class RoleDefinition:
    """A named role bound to a slot class. Definitions are unlimited in count."""

    name: str
    slot_class: str
    can_spawn: bool = True
    aliases: tuple[str, ...] = ()
    priority: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "slot_class": self.slot_class,
            "can_spawn": self.can_spawn,
            "aliases": list(self.aliases),
            "priority": self.priority,
        }


@dataclass
class SpawnRequest:
    """A request to admit a member to the active set (spawn or unpark).

    The request owns no slot and reserves nothing. ``priority`` is a small caller
    hint clamped to +/-500. ``context_budget`` is the tokens the task needs
    (0 = unspecified) and is never truncated. ``workload`` is ``batch`` /
    ``interactive`` (advisory routing). ``essential`` lets a helper be admitted
    under degraded latency when a lead or worker genuinely needs it.
    """

    agent_id: str
    role: str = ""
    slot_class: str | None = None
    parent_id: str = ""
    priority: int = 0
    context_budget: int = 0
    workload: str = ""
    essential: bool = False
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class CapacityResult:
    """Typed outcome of an admission, park, release, switch or deadlock operation."""

    status: str
    agent_id: str = ""
    request_id: str = ""
    slot_class: str = ""
    state: str = ""
    profile: str = ""
    context_budget: int = 0
    position: int = 0
    slot_index: int = -1
    lease_id: str = ""
    waited_s: float = 0.0
    latency_class: str = ""
    latency_factor: float = 1.0
    reason: str = ""
    fallback: str = ""
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status in (
            STATUS_GRANTED,
            STATUS_QUEUED,
            STATUS_FALLBACK,
            STATUS_PARKED,
            STATUS_RELEASED,
            STATUS_RETIRED,
            STATUS_RESOLVED,
            STATUS_DRAINING,
            STATUS_SWITCHED,
            STATUS_NOOP,
        )

    @property
    def admitted(self) -> bool:
        return self.status == STATUS_GRANTED

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "ok": self.ok,
            "agent_id": self.agent_id,
            "request_id": self.request_id,
            "slot_class": self.slot_class,
            "state": self.state,
            "profile": self.profile,
            "context_budget": self.context_budget,
            "position": self.position,
            "slot_index": self.slot_index,
            "lease_id": self.lease_id,
            "waited_s": round(float(self.waited_s), 3),
            "latency_class": self.latency_class,
            "latency_factor": self.latency_factor,
            "reason": self.reason,
            "fallback": self.fallback,
            "detail": dict(self.detail),
        }


@dataclass
class Lease:
    """Ownership of one logical active slot, expiring unless heartbeated."""

    lease_id: str
    agent_id: str
    slot_index: int
    slot_class: str
    granted_at: float
    heartbeat_at: float
    ttl_s: float
    at_safe_point: bool = True

    def age_s(self, now: float) -> float:
        return max(0.0, float(now) - self.granted_at)

    def expires_at(self) -> float:
        return self.heartbeat_at + self.ttl_s


@dataclass
class _Slot:
    index: int
    reserved_for: str | None = None
    holder: str | None = None


@dataclass
class _AgentState:
    agent_id: str
    role: str
    slot_class: str
    context_budget: int = 0
    workload: str = ""


@dataclass
class _Pending:
    seq: int
    request: SpawnRequest
    slot_class: str
    enqueued_at: float


@dataclass
class _WaitEdge:
    waiter: str
    blocker: str
    kind: str
    since: float


# --------------------------------------------------------------------------- #
# Name normalisation
# --------------------------------------------------------------------------- #

_CLASS_SYNONYMS: dict[str, str] = {
    "control": CONTROL,
    "control_plane": CONTROL,
    "coordinator": CONTROL,
    "orchestrator": CONTROL,
    "chief": CONTROL,
    "primary": CONTROL,
    "program": CONTROL,
    "verify": VERIFY,
    "verifier": VERIFY,
    "verification": VERIFY,
    "auditor": VERIFY,
    "audit": VERIFY,
    "lead": LEAD,
    "workstream_lead": LEAD,
    "team_lead": LEAD,
    "worker": WORKER,
    "engineer": WORKER,
    "developer": WORKER,
    "researcher": WORKER,
    "designer": WORKER,
    "writer": WORKER,
    "tester": WORKER,
    "helper": HELPER,
    "assistant": HELPER,
}

_ROLE_HINTS: tuple[tuple[str, str], ...] = (
    ("verif", VERIFY),
    ("audit", VERIFY),
    ("helper", HELPER),
    ("coord", CONTROL),
    ("chief", CONTROL),
    ("primary", CONTROL),
    ("program", CONTROL),
    ("orchestr", CONTROL),
    ("lead", LEAD),
)


def normalise_role(raw: Any) -> str:
    text = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    while "__" in text:
        text = text.replace("__", "_")
    return text.strip("_")


def normalise_slot_class(raw: Any) -> str:
    cls = _CLASS_SYNONYMS.get(normalise_role(raw))
    if cls is None:
        raise CapacityError(f"unknown slot class: {raw!r}")
    return cls


def context_bucket(budget: int, limit: int = 0) -> str:
    """Generic context bucket used by the board's ``queued_by_context`` field.

    Labels are relative to the configured ``context_limit`` (``0`` = no limit set),
    so the plugin never publishes an engine-specific token count.
    """
    value = int(budget or 0)
    if value <= 0:
        return "unspecified"
    bound = int(limit or 0)
    if bound > 0 and value > bound:
        return ">limit"
    return "<=limit"


def context_buckets(limit: int = 0) -> dict[str, int]:
    """Zeroed ``queued_by_context`` counters (labels only, no engine numbers)."""
    return {"<=limit": 0, ">limit": 0, "unspecified": 0}


# --------------------------------------------------------------------------- #
# Governor
# --------------------------------------------------------------------------- #

_DEFAULT_ROLE_SPECS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("primary", CONTROL, ("root", "main")),
    ("coordinator", CONTROL, ("orchestrator", "coord")),
    ("chief_of_staff", CONTROL, ("chief", "cos")),
    ("program_office", CONTROL, ("program",)),
    ("verifier", VERIFY, ("auditor", "independent_verifier", "qa_verifier")),
    ("lead", LEAD, ("workstream_lead", "team_lead")),
    ("engineer", WORKER, ("developer", "coder")),
    ("researcher", WORKER, ()),
    ("designer", WORKER, ()),
    ("writer", WORKER, ()),
    ("tester", WORKER, ("qa", "test_engineer")),
    ("helper", HELPER, ("research_helper", "test_helper", "triage_helper")),
)


class CapacityGovernor:
    """Logical active-session admission, profile routing and deadlock governor.

    All public methods acquire an internal re-entrant lock and return typed
    :class:`CapacityResult` values (never raise except for configuration errors).
    """

    def __init__(
        self,
        config: CapacityConfig | None = None,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._cfg = config or CapacityConfig()
        self._clock = clock or self._cfg.clock or time.monotonic
        self._lock = threading.RLock()

        self._profile = str(self._cfg.profile)
        self._decode_slots = int(self._cfg.decode_slots or 0)
        self._context_limit = int(self._cfg.context_limit or 0)
        self._tps_class = str(self._cfg.tps_class)
        self._profiles: dict[str, DecodeProfile] = dict(self._cfg.profiles)
        self._configured = bool(self._cfg.configured)
        #: ``active_sessions=0`` means "the host configured no ceiling".
        self._unbounded = int(self._cfg.active_sessions) <= 0

        self._draining = False
        self._switch_target: str | None = None
        self._last_switch_at: float | None = None

        reserves = self._cfg.reserves()
        labels: list[str | None] = []
        labels += [CONTROL] * int(reserves["control"])
        labels += [VERIFY] * int(reserves["verify"])
        labels += [LEAD] * int(reserves["lead"])
        labels += [None] * int(reserves["elastic"])
        self._slots = [_Slot(index=i, reserved_for=label) for i, label in enumerate(labels)]

        self._roles: dict[str, RoleDefinition] = {}
        self._aliases: dict[str, str] = {}
        self._agents: dict[str, _AgentState] = {}
        self._parked: set[str] = set()
        self._leases: dict[str, Lease] = {}
        self._pending: dict[str, _Pending] = {}
        self._pending_agent: dict[str, str] = {}
        self._waits: dict[str, _WaitEdge] = {}
        self._seq = 0
        self._retired = 0

        self._preemptions = 0
        self._unparks = 0
        self._leases_expired = 0
        self._deadlocks = 0
        self._wait_samples: collections.deque[float] = collections.deque(maxlen=512)
        self._events: collections.deque[dict[str, Any]] = collections.deque(maxlen=256)

        self._bootstrap_roles()

    # -- configuration / profile -------------------------------------------- #

    @property
    def config(self) -> CapacityConfig:
        return self._cfg

    @property
    def profile(self) -> str:
        return self._profile

    @property
    def decode_slots(self) -> int:
        return self._decode_slots

    @property
    def context_limit(self) -> int:
        return self._context_limit

    @property
    def tps_class(self) -> str:
        return self._tps_class

    @property
    def restore_latency_s(self) -> float:
        return float(self._cfg.restore_latency_s)

    @property
    def active_sessions(self) -> int:
        return int(self._cfg.active_sessions)

    @property
    def max_parked(self) -> int:
        return int(self._cfg.max_parked)

    @property
    def reservations(self) -> dict[str, int]:
        return self._cfg.reserves()

    @property
    def configured(self) -> bool:
        """True when the host/config supplied a real capacity value."""
        return self._configured

    @property
    def profiles(self) -> dict[str, DecodeProfile]:
        return dict(self._profiles)

    @property
    def active_count(self) -> int:
        with self._lock:
            return sum(1 for slot in self._slots if slot.holder is not None)

    @property
    def parked_count(self) -> int:
        with self._lock:
            return len(self._parked)

    @property
    def queued_count(self) -> int:
        with self._lock:
            return len(self._pending)

    @property
    def draining(self) -> bool:
        return self._draining

    @property
    def pending_profile(self) -> str | None:
        return self._switch_target

    def profile_info(self, name: str | None = None) -> dict[str, Any]:
        with self._lock:
            target = name or self._profile
            known = self._profiles.get(target)
            if known is not None:
                return known.to_dict()
            return {
                "profile": target,
                "decode_slots": self._decode_slots,
                "context_limit": self._context_limit,
                "tps_class": self._tps_class,
                "configured": self._configured,
            }

    # -- latency class ------------------------------------------------------- #

    def latency_class(self) -> str:
        with self._lock:
            return self._latency_class_locked()

    def latency_factor(self) -> float:
        with self._lock:
            return self._latency_factor_locked()

    def _latency_class_locked(self) -> str:
        if self._decode_slots <= 0:
            return LATENCY_NOMINAL
        return LATENCY_DEGRADED if len(self._leases) > self._decode_slots else LATENCY_NOMINAL

    def _latency_factor_locked(self) -> float:
        if self._decode_slots > 0 and len(self._leases) > self._decode_slots:
            return float(self._cfg.degraded_latency_factor)
        return 1.0

    # -- context / profile routing ------------------------------------------- #

    def route_profile(self, context_budget: int) -> str | None:
        """Profile that can hold ``context_budget`` (current first), or None.

        ``0`` means unspecified and fits the current profile. Only profiles the
        host/config supplied are considered; with no catalog (or no configured
        context limit) everything fits the current label. Context is never
        modified; the caller runs here, queues, or splits the task.
        """
        budget = int(context_budget or 0)
        if budget <= 0:
            return self._profile
        if self._context_limit <= 0 or budget <= self._context_limit:
            return self._profile
        best: str | None = None
        for name, profile in self._profiles.items():
            limit = int(profile.context_limit)
            if limit > 0 and budget <= limit:
                best_limit = int(self._profiles[best].context_limit) if best else 0
                if best is None or limit > best_limit:
                    best = name
        return best

    def recommended_profile(
        self,
        slot_class: str,
        context_budget: int = 0,
        workload: str = "",
    ) -> str:
        """Advisory routing over the host-supplied profiles (never a hardcoded one).

        Control/verification/lead work prefers the profile with the most context
        headroom; ``batch`` work prefers the widest decode profile; everything else
        keeps the current profile when it fits. Advisory only — a granted spawn is
        never refused for a preference.
        """
        budget = int(context_budget or 0)
        if not self._profiles:
            return self._profile
        fits = [
            (name, profile)
            for name, profile in self._profiles.items()
            if int(profile.context_limit) <= 0 or budget <= int(profile.context_limit)
        ]
        if not fits:
            return self._profile

        def by_context(item: tuple[str, DecodeProfile]) -> tuple[float, int]:
            limit = int(item[1].context_limit)
            return (float(limit) if limit > 0 else math.inf, -int(item[1].decode_slots))

        def by_slots(item: tuple[str, DecodeProfile]) -> tuple[int, float]:
            limit = int(item[1].context_limit)
            return (int(item[1].decode_slots), float(limit) if limit > 0 else math.inf)

        cls = _CLASS_SYNONYMS.get(normalise_role(slot_class), str(slot_class))
        if cls in (CONTROL, VERIFY, LEAD):
            return max(fits, key=by_context)[0]
        if str(workload or "").strip().lower() == "batch":
            return max(fits, key=by_slots)[0]
        for name, _profile in fits:
            if name == self._profile:
                return name
        return max(fits, key=by_slots)[0]

    # -- profile switching (host/engine request) ----------------------------- #

    def request_profile_switch(self, profile: str, *, reason: str = "") -> CapacityResult:
        """Ask the host to switch profiles: drain, no mid-flight switch, hysteresis."""
        name = normalise_role(profile)
        if name not in self._profiles:
            raise CapacityError(f"unknown profile: {profile!r}")
        with self._lock:
            now = self._clock()
            if name == self._profile and not self._draining:
                return CapacityResult(
                    STATUS_NOOP, profile=self._profile, reason="already_active", detail={"profile": name}
                )
            if self._draining:
                return CapacityResult(
                    STATUS_DRAINING,
                    profile=self._profile,
                    reason="already_draining",
                    detail={"target": self._switch_target, "remaining": len(self._leases)},
                )
            if self._last_switch_at is not None:
                elapsed = max(0.0, now - self._last_switch_at)
                interval = float(self._cfg.profile_switch_min_interval_s)
                if elapsed < interval:
                    return CapacityResult(
                        STATUS_NOOP,
                        profile=self._profile,
                        reason="hysteresis",
                        detail={"retry_after_s": round(interval - elapsed, 3), "target": name},
                    )
            self._draining = True
            self._switch_target = name
            unsafe = [agent for agent, lease in self._leases.items() if not lease.at_safe_point]
            self._events.append(
                {
                    "event": "profile_switch_requested",
                    "target": name,
                    "from": self._profile,
                    "active": len(self._leases),
                    "reason": reason,
                    "at": now,
                }
            )
            return CapacityResult(
                STATUS_DRAINING,
                profile=self._profile,
                reason="drain_started",
                detail={
                    "target": name,
                    "from": self._profile,
                    "remaining": len(self._leases),
                    "unsafe": unsafe,
                    "safe_to_park": len(self._leases) - len(unsafe),
                },
            )

    def drain_progress(self) -> dict[str, Any]:
        with self._lock:
            unsafe = [agent for agent, lease in self._leases.items() if not lease.at_safe_point]
            return {
                "draining": self._draining,
                "target": self._switch_target,
                "remaining": len(self._leases),
                "unsafe": unsafe,
                "safe_to_park": len(self._leases) - len(unsafe),
            }

    def commit_profile_switch(self) -> CapacityResult:
        """Apply the pending profile once every active session is drained."""
        with self._lock:
            if not self._draining:
                return CapacityResult(STATUS_NOOP, profile=self._profile, reason="no_switch_pending")
            remaining = len(self._leases)
            if remaining:
                return CapacityResult(
                    STATUS_DRAINING,
                    profile=self._profile,
                    reason="active_sessions_remain",
                    detail={
                        "target": self._switch_target,
                        "remaining": remaining,
                        "unsafe": [
                            agent for agent, lease in self._leases.items() if not lease.at_safe_point
                        ],
                    },
                )
            target = self._switch_target or self._profile
            applied = self._profiles.get(target)
            if applied is None:  # pragma: no cover
                self._draining = False
                self._switch_target = None
                return CapacityResult(STATUS_NOOP, profile=self._profile, reason="unknown_profile")
            previous = self._profile
            self._profile = target
            self._decode_slots = int(applied.decode_slots)
            self._context_limit = int(applied.context_limit)
            self._tps_class = applied.tps_class
            self._draining = False
            self._switch_target = None
            self._last_switch_at = self._clock()
            self._events.append(
                {"event": "profile_switched", "from": previous, "to": target, "at": self._last_switch_at}
            )
            granted = self.pump()
            return CapacityResult(
                STATUS_SWITCHED,
                profile=target,
                reason="profile_switched",
                detail={
                    "from": previous,
                    "profile": target,
                    "decode_slots": self._decode_slots,
                    "context_limit": self._context_limit,
                    "tps_class": self._tps_class,
                    "granted": [result.agent_id for result in granted],
                },
            )

    def cancel_profile_switch(self) -> CapacityResult:
        with self._lock:
            if not self._draining:
                return CapacityResult(STATUS_NOOP, profile=self._profile, reason="no_switch_pending")
            target = self._switch_target
            self._draining = False
            self._switch_target = None
            granted = self.pump()
            return CapacityResult(
                STATUS_NOOP,
                profile=self._profile,
                reason="switch_cancelled",
                detail={"cancelled": target, "granted": [r.agent_id for r in granted]},
            )

    # -- roles --------------------------------------------------------------- #

    def define_role(
        self,
        name: str,
        slot_class: str | Mapping[str, Any] | RoleDefinition | None = None,
        *,
        can_spawn: bool | None = None,
        aliases: Iterable[str] = (),
        priority: int = 0,
    ) -> RoleDefinition:
        """Register (or replace) a role definition; role count is unlimited."""
        if isinstance(slot_class, RoleDefinition):
            definition = slot_class
            name = definition.name
        else:
            if isinstance(slot_class, Mapping):
                spec = dict(slot_class)
                name = str(spec.get("name") or spec.get("role") or name)
                cls = str(spec.get("slot_class") or spec.get("class") or WORKER)
                can_spawn = spec.get("can_spawn", can_spawn)
                aliases = spec.get("aliases", aliases)
                priority = int(spec.get("priority", priority) or 0)
            else:
                cls = str(slot_class or WORKER)
            role_name = normalise_role(name)
            if not role_name:
                raise CapacityError("role name must be non-empty")
            cls = normalise_slot_class(cls)
            definition = RoleDefinition(
                name=role_name,
                slot_class=cls,
                can_spawn=CAN_SPAWN[cls] if can_spawn is None else bool(can_spawn),
                aliases=tuple(normalise_role(a) for a in aliases if normalise_role(a)),
                priority=int(priority or 0),
            )
        with self._lock:
            self._roles[definition.name] = definition
            for alias in definition.aliases:
                self._aliases[alias] = definition.name
        return definition

    def define_roles(self, roles: Iterable[Any]) -> int:
        """Bulk-register roles; returns how many are now defined."""
        with self._lock:
            for item in roles:
                if isinstance(item, RoleDefinition):
                    self._roles[item.name] = item
                    for alias in item.aliases:
                        self._aliases[alias] = item.name
                elif isinstance(item, Mapping):
                    self.define_role(str(item.get("role") or item.get("name") or ""), item)
                elif isinstance(item, (tuple, list)):
                    pair = list(item)
                    name = str(pair[0]) if pair else ""
                    cls = pair[1] if len(pair) > 1 else WORKER
                    self.define_role(name, str(cls))
                else:
                    self.define_role(str(item), WORKER)
            return len(self._roles)

    def role_definitions(self) -> dict[str, RoleDefinition]:
        with self._lock:
            return dict(self._roles)

    @property
    def role_count(self) -> int:
        with self._lock:
            return len(self._roles)

    def class_for_role(self, role: str) -> str:
        """Resolve a role name to a slot class; unknown names default to worker."""
        name = normalise_role(role)
        with self._lock:
            definition = self._roles.get(name)
            if definition is not None:
                return definition.slot_class
            target = self._aliases.get(name)
            if target is not None:
                return self._roles[target].slot_class
            if name in _CLASS_SYNONYMS:
                return _CLASS_SYNONYMS[name]
        for token, cls in _ROLE_HINTS:
            if token in name:
                return cls
        return WORKER

    def can_spawn(self, role_or_class: str) -> bool:
        name = normalise_role(role_or_class)
        with self._lock:
            definition = self._roles.get(name) or self._roles.get(self._aliases.get(name, ""))
            if definition is not None:
                return definition.can_spawn
        cls = _CLASS_SYNONYMS.get(name)
        return CAN_SPAWN.get(cls, True) if cls else True

    def _bootstrap_roles(self) -> None:
        for name, cls, aliases in _DEFAULT_ROLE_SPECS:
            self.define_role(name, cls, aliases=aliases)

    # -- admission ----------------------------------------------------------- #

    def spawn(
        self,
        request: SpawnRequest | str | None = None,
        *,
        agent_id: str | None = None,
        role: str | None = None,
        slot_class: str | None = None,
        parent_id: str | None = None,
        priority: int | None = None,
        context_budget: int | None = None,
        workload: str | None = None,
        essential: bool | None = None,
        queue: bool = True,
    ) -> CapacityResult:
        """Request a logical active slot for a new member (or an unpark).

        Returns ``granted`` (slot held), ``queued`` (position set, no slot held),
        ``capacity_full`` (``queue=False`` or a bound reached), ``fallback``
        (helper with no slot / degraded latency / context too large) or, via
        :meth:`check_deadlock`/:meth:`resolve_deadlock`, ``capacity_deadlock``.
        """
        if isinstance(request, SpawnRequest):
            req = request
        elif request is None and agent_id:
            req = SpawnRequest(
                agent_id=str(agent_id),
                role=role or "",
                slot_class=slot_class,
                parent_id=parent_id or "",
                priority=int(priority or 0),
                context_budget=int(context_budget or 0),
                workload=workload or "",
                essential=bool(essential),
            )
        elif request is not None:
            req = SpawnRequest(
                agent_id=str(request),
                role=role or "",
                slot_class=slot_class,
                parent_id=parent_id or "",
                priority=int(priority or 0),
                context_budget=int(context_budget or 0),
                workload=workload or "",
                essential=bool(essential),
            )
        else:
            raise CapacityError("spawn requires a SpawnRequest or an agent id")
        if context_budget is not None:
            req.context_budget = int(context_budget)
        if workload is not None:
            req.workload = workload
        if essential is not None:
            req.essential = bool(essential)
        if priority is not None:
            req.priority = int(priority)

        with self._lock:
            now = self._clock()
            agent = str(req.agent_id or "").strip()
            if not agent:
                raise CapacityError("agent_id must be non-empty")
            state = self._agents.get(agent)
            effective_role = req.role or (state.role if state else "")
            cls = (
                normalise_slot_class(req.slot_class)
                if req.slot_class
                else self.class_for_role(effective_role)
            )
            req.slot_class = cls

            lease = self._leases.get(agent)
            if lease is not None:
                return CapacityResult(
                    STATUS_GRANTED,
                    agent_id=agent,
                    request_id=req.request_id,
                    slot_class=cls,
                    state=ACTIVE,
                    profile=self._profile,
                    context_budget=int(req.context_budget or 0),
                    slot_index=lease.slot_index,
                    lease_id=lease.lease_id,
                    latency_class=self._latency_class_locked(),
                    latency_factor=self._latency_factor_locked(),
                    reason="already_active",
                )
            pending_id = self._pending_agent.get(agent)
            if pending_id is not None:
                pending = self._pending[pending_id]
                return CapacityResult(
                    STATUS_QUEUED,
                    agent_id=agent,
                    request_id=pending_id,
                    slot_class=pending.slot_class,
                    state=QUEUED,
                    profile=self._profile,
                    context_budget=int(pending.request.context_budget or 0),
                    position=self.queue_position(pending_id),
                    latency_class=self._latency_class_locked(),
                    latency_factor=self._latency_factor_locked(),
                    reason="already_queued",
                )

            if state is None:
                state = _AgentState(
                    agent_id=agent,
                    role=effective_role,
                    slot_class=cls,
                    context_budget=int(req.context_budget or 0),
                    workload=req.workload or "",
                )
                self._agents[agent] = state
            else:
                state.role = effective_role or state.role
                state.slot_class = cls
                state.context_budget = int(req.context_budget or state.context_budget)
                state.workload = req.workload or state.workload

            budget = int(req.context_budget or 0)

            # Never truncate: a budget no profile can hold is a typed fallback.
            route = self.route_profile(budget)
            if route is None:
                return CapacityResult(
                    STATUS_FALLBACK,
                    agent_id=agent,
                    request_id=req.request_id,
                    slot_class=cls,
                    profile=self._profile,
                    context_budget=budget,
                    reason="context_exceeds_profiles",
                    fallback=CONTEXT_TOO_LARGE_FALLBACK,
                    detail={
                        "context_budget": budget,
                        "profiles": {
                            name: int(profile.context_limit)
                            for name, profile in self._profiles.items()
                        },
                    },
                )

            # Current engine cannot hold this context: queue for a switch; the
            # plugin never switches the engine by itself.
            if route != self._profile:
                return self._enqueue_or_reject(
                    req,
                    agent,
                    cls,
                    now,
                    queue=queue,
                    reason="profile_context_wait",
                    detail={
                        "required_profile": route,
                        "current_profile": self._profile,
                        "context_budget": budget,
                    },
                )

            if self._draining:
                return self._enqueue_or_reject(
                    req,
                    agent,
                    cls,
                    now,
                    queue=queue,
                    reason="profile_drain",
                    detail={"target": self._switch_target, "remaining": len(self._leases)},
                )

            # Degraded latency: do not add a speculative helper.
            if (
                cls == HELPER
                and not req.essential
                and self._decode_slots > 0
                and len(self._leases) >= self._decode_slots
            ):
                return CapacityResult(
                    STATUS_FALLBACK,
                    agent_id=agent,
                    request_id=req.request_id,
                    slot_class=cls,
                    profile=self._profile,
                    context_budget=budget,
                    latency_class=LATENCY_DEGRADED,
                    latency_factor=float(self._cfg.degraded_latency_factor),
                    reason="degraded_latency",
                    fallback=HELPER_DEGRADED_FALLBACK,
                )

            # At the active cap a free slot does not exist, but a higher class may
            # still reclaim one by parking a borrower: net active count is unchanged.
            slot_index = self._place_or_park(cls, now)
            if slot_index is not None:
                return self._grant(slot_index, req, state, now, enqueued_at=None)

            return self._enqueue_or_reject(
                req, agent, cls, now, queue=queue, reason="active_sessions_full"
            )

    def _enqueue_or_reject(
        self,
        req: SpawnRequest,
        agent: str,
        cls: str,
        now: float,
        *,
        queue: bool,
        reason: str,
        detail: dict[str, Any] | None = None,
    ) -> CapacityResult:
        if not queue:
            return CapacityResult(
                STATUS_CAPACITY_FULL,
                agent_id=agent,
                request_id=req.request_id,
                slot_class=cls,
                profile=self._profile,
                context_budget=int(req.context_budget or 0),
                latency_class=self._latency_class_locked(),
                latency_factor=self._latency_factor_locked(),
                reason=reason,
                fallback=CAPACITY_FULL_FALLBACK,
                detail=dict(detail or {}),
            )
        bound = self._cfg.max_queue
        if bound is not None and len(self._pending) >= int(bound):
            return CapacityResult(
                STATUS_CAPACITY_FULL,
                agent_id=agent,
                request_id=req.request_id,
                slot_class=cls,
                profile=self._profile,
                context_budget=int(req.context_budget or 0),
                latency_class=self._latency_class_locked(),
                latency_factor=self._latency_factor_locked(),
                reason="queue_full",
                fallback=CAPACITY_FULL_FALLBACK,
                detail={**dict(detail or {}), "max_queue": int(bound)},
            )
        if (
            cls == HELPER
            and self._cfg.helper_on_full == "fallback"
            and reason in ("no_active_slot", "active_sessions_full")
        ):
            return CapacityResult(
                STATUS_FALLBACK,
                agent_id=agent,
                request_id=req.request_id,
                slot_class=cls,
                profile=self._profile,
                context_budget=int(req.context_budget or 0),
                reason="no_helper_slot",
                fallback=HELPER_FALLBACK,
            )
        seq = self._seq
        self._seq += 1
        self._pending[req.request_id] = _Pending(
            seq=seq, request=req, slot_class=cls, enqueued_at=now
        )
        self._pending_agent[agent] = req.request_id
        return CapacityResult(
            STATUS_QUEUED,
            agent_id=agent,
            request_id=req.request_id,
            slot_class=cls,
            state=QUEUED,
            profile=self._profile,
            context_budget=int(req.context_budget or 0),
            position=self.queue_position(req.request_id),
            latency_class=self._latency_class_locked(),
            latency_factor=self._latency_factor_locked(),
            reason=reason,
            detail=dict(detail or {}),
        )

    # -- slot placement ------------------------------------------------------ #

    def _outstanding(self, cls: str) -> int:
        count = sum(1 for lease in self._leases.values() if lease.slot_class == cls)
        count += sum(1 for pending in self._pending.values() if pending.slot_class == cls)
        return count

    def _free_slot_index(self, requester_cls: str) -> int | None:
        for slot in self._slots:
            if slot.holder is None and slot.reserved_for == requester_cls:
                return slot.index
        for slot in self._slots:
            if slot.holder is None and slot.reserved_for is None:
                return slot.index
        if requester_cls in (WORKER, HELPER):
            candidates = [
                slot
                for slot in self._slots
                if slot.holder is None
                and slot.reserved_for is not None
                and self._outstanding(slot.reserved_for) == 0
            ]
            if candidates:
                candidates.sort(
                    key=lambda slot: (CLASS_RANK.get(slot.reserved_for or "", 0), slot.index)
                )
                return candidates[0].index
        return None

    def _find_preemption_slot(self, requester_cls: str, now: float) -> int | None:
        """Pure lookup: the best slot a requester could take by parking a holder."""
        policy = _PREEMPT_MATRIX.get(requester_cls) or {}
        best_index: int | None = None
        best_key: tuple[Any, ...] | None = None
        for slot in self._slots:
            if slot.holder is None:
                continue
            state = self._agents.get(slot.holder)
            if state is None:
                continue
            mode = policy.get(state.slot_class)
            if mode is None:
                continue
            lease = self._leases.get(slot.holder)
            if mode == "safe_point" and not (lease is not None and lease.at_safe_point):
                continue
            key = (
                0 if (slot.reserved_for == requester_cls and state.slot_class != requester_cls) else 1,
                0 if state.slot_class == HELPER else 1,
                0 if slot.reserved_for is not None else 1,
                lease.granted_at if lease is not None else 0.0,
                slot.index,
            )
            if best_key is None or key < best_key:
                best_key, best_index = key, slot.index
        return best_index

    def _place_or_park(self, cls: str, now: float) -> int | None:
        index = self._free_slot_index(cls)
        if index is not None:
            return index
        if self._unbounded:
            # No host ceiling: grow the slot table instead of queueing.
            index = len(self._slots)
            self._slots.append(_Slot(index=index, reserved_for=None))
            return index
        index = self._find_preemption_slot(cls, now)
        if index is not None:
            self._park_holder(index, reason=f"reclaim_for_{cls}")
            return index
        return None

    def _grant(
        self,
        slot_index: int,
        req: SpawnRequest,
        state: _AgentState,
        now: float,
        *,
        enqueued_at: float | None,
    ) -> CapacityResult:
        slot = self._slots[slot_index]
        if slot.holder is not None:  # pragma: no cover
            self._park_holder(slot_index, reason="grant_override")
        slot.holder = state.agent_id
        lease = Lease(
            lease_id=uuid.uuid4().hex,
            agent_id=state.agent_id,
            slot_index=slot_index,
            slot_class=state.slot_class,
            granted_at=now,
            heartbeat_at=now,
            ttl_s=float(self._cfg.lease_ttl_s),
            at_safe_point=True,
        )
        self._leases[state.agent_id] = lease
        was_parked = state.agent_id in self._parked
        self._parked.discard(state.agent_id)
        if was_parked:
            self._unparks += 1
        self._remove_pending(state.agent_id)
        waited = 0.0 if enqueued_at is None else max(0.0, float(now) - float(enqueued_at))
        if enqueued_at is not None:
            self._wait_samples.append(waited)
        budget = int(req.context_budget or state.context_budget or 0)
        preferred = self.recommended_profile(state.slot_class, budget, req.workload or state.workload)
        return CapacityResult(
            STATUS_GRANTED,
            agent_id=state.agent_id,
            request_id=req.request_id,
            slot_class=state.slot_class,
            state=ACTIVE,
            profile=self._profile,
            context_budget=budget,
            slot_index=slot_index,
            lease_id=lease.lease_id,
            waited_s=waited,
            latency_class=self._latency_class_locked(),
            latency_factor=self._latency_factor_locked(),
            reason="active_slot",
            detail={
                "borrowed": bool(slot.reserved_for and slot.reserved_for != state.slot_class),
                "unparked": was_parked,
                "preferred_profile": preferred,
                "profile_match": preferred == self._profile,
            },
        )

    def _park_holder(self, slot_index: int, *, reason: str) -> str | None:
        """Reclaim a slot by parking its holder (logical transition only)."""
        slot = self._slots[slot_index]
        agent = slot.holder
        if agent is None:
            return None
        slot.holder = None
        self._leases.pop(agent, None)
        if agent in self._agents:
            self._parked.add(agent)
        self._preemptions += 1
        self._events.append(
            {
                "event": "park",
                "agent_id": agent,
                "slot_index": slot_index,
                "reason": reason,
                "at": self._clock(),
            }
        )
        for waiter, edge in list(self._waits.items()):
            if edge.blocker == agent:
                self._waits.pop(waiter, None)
        return agent

    # -- queue --------------------------------------------------------------- #

    def _effective_priority(self, pending: _Pending, now: float) -> float:
        waited = max(0.0, float(now) - pending.enqueued_at)
        aging = min(float(self._cfg.aging_cap), float(self._cfg.aging_per_s) * waited)
        hint = max(-_PRIORITY_HINT_CLAMP, min(_PRIORITY_HINT_CLAMP, int(pending.request.priority or 0)))
        return float(CLASS_BASE_PRIORITY[pending.slot_class]) + hint + aging

    def _ordered_pending(self, now: float) -> list[_Pending]:
        return sorted(
            self._pending.values(),
            key=lambda pending: (-self._effective_priority(pending, now), pending.seq),
        )

    def queue_position(self, request_id: str) -> int:
        """1-based position in the live priority order, or 0 if not queued."""
        with self._lock:
            if request_id not in self._pending:
                return 0
            for position, pending in enumerate(self._ordered_pending(self._clock()), start=1):
                if pending.request.request_id == request_id:
                    return position
            return 0

    def position_of(self, agent_id: str) -> int:
        with self._lock:
            request_id = self._pending_agent.get(agent_id)
            return self.queue_position(request_id) if request_id else 0

    def cancel_pending(self, agent_id: str) -> bool:
        """Drop a waiting request (a retry re-evaluates admission from scratch)."""
        with self._lock:
            return self._remove_pending(str(agent_id)) is not None

    def is_pending(self, agent_id: str) -> bool:
        with self._lock:
            return str(agent_id) in self._pending_agent

    def pending_requests(self) -> list[dict[str, Any]]:
        with self._lock:
            now = self._clock()
            return [
                {
                    "request_id": pending.request.request_id,
                    "agent_id": pending.request.agent_id,
                    "role": pending.request.role,
                    "slot_class": pending.slot_class,
                    "parent_id": pending.request.parent_id,
                    "context_budget": int(pending.request.context_budget or 0),
                    "required_profile": self.route_profile(pending.request.context_budget),
                    "position": position,
                    "waited_s": round(max(0.0, now - pending.enqueued_at), 3),
                }
                for position, pending in enumerate(self._ordered_pending(now), start=1)
            ]

    def _remove_pending(self, agent: str) -> str | None:
        request_id = self._pending_agent.pop(agent, None)
        if request_id is not None:
            self._pending.pop(request_id, None)
        return request_id

    def _can_promote(self, pending: _Pending) -> bool:
        if self._draining:
            return False
        return self.route_profile(pending.request.context_budget) == self._profile

    def pump(self) -> list[CapacityResult]:
        """Promote as many queued requests as the current capacity/profile allows."""
        with self._lock:
            now = self._clock()
            granted: list[CapacityResult] = []
            while True:
                progressed = False
                for pending in self._ordered_pending(now):
                    if not self._can_promote(pending):
                        continue
                    slot_index = self._place_or_park(pending.slot_class, now)
                    if slot_index is None:
                        continue
                    state = self._agents.get(pending.request.agent_id)
                    if state is None:  # pragma: no cover
                        self._remove_pending(pending.request.agent_id)
                        continue
                    granted.append(
                        self._grant(
                            slot_index,
                            pending.request,
                            state,
                            now,
                            enqueued_at=pending.enqueued_at,
                        )
                    )
                    progressed = True
                    break
                if not progressed:
                    return granted

    # -- logical park / unpark / release ------------------------------------- #

    def state_of(self, agent_id: str) -> str:
        """Logical state: ``active``, ``queued``, ``parked``, ``retired`` or ''."""
        agent = str(agent_id)
        with self._lock:
            if agent in self._leases:
                return ACTIVE
            if agent in self._pending_agent:
                return QUEUED
            if agent in self._parked:
                return PARKED
            return ""

    def park(self, agent_id: str) -> CapacityResult:
        """Logical transition active -> parked. The host owns any real restore."""
        with self._lock:
            agent = str(agent_id)
            lease = self._leases.get(agent)
            if lease is None:
                state = self.state_of(agent)
                return CapacityResult(
                    STATUS_NOOP,
                    agent_id=agent,
                    state=state,
                    profile=self._profile,
                    reason="already_parked" if state == PARKED else "not_active",
                )
            if self._cfg.max_parked and len(self._parked) >= int(self._cfg.max_parked):
                return CapacityResult(
                    STATUS_CAPACITY_FULL,
                    agent_id=agent,
                    slot_class=lease.slot_class,
                    state=ACTIVE,
                    profile=self._profile,
                    reason="parked_full",
                    fallback=PARKED_FULL_FALLBACK,
                    detail={"max_parked": int(self._cfg.max_parked)},
                )
            self._slots[lease.slot_index].holder = None
            self._leases.pop(agent, None)
            self._parked.add(agent)
            if self._cfg.auto_pump:
                self.pump()
            return CapacityResult(
                STATUS_PARKED,
                agent_id=agent,
                slot_class=lease.slot_class,
                state=PARKED,
                profile=self._profile,
                reason="parked",
                detail={
                    "parked": len(self._parked),
                    "max_parked": int(self._cfg.max_parked),
                    "restore_latency_s": self.restore_latency_s,
                },
            )

    def unpark(self, agent_id: str) -> CapacityResult:
        """Logical transition parked -> active (queues if no slot/profile yet)."""
        with self._lock:
            agent = str(agent_id)
            if agent not in self._parked:
                return CapacityResult(
                    STATUS_NOOP,
                    agent_id=agent,
                    state=self.state_of(agent),
                    profile=self._profile,
                    reason="not_parked",
                )
            state = self._agents.get(agent)
            if state is None:  # pragma: no cover
                self._parked.discard(agent)
                return CapacityResult(STATUS_NOOP, agent_id=agent, reason="unknown_session")
            self._parked.discard(agent)
            self._unparks += 1
            return self.spawn(
                SpawnRequest(
                    agent_id=agent,
                    role=state.role,
                    slot_class=state.slot_class,
                    context_budget=state.context_budget,
                    workload=state.workload,
                ),
                queue=True,
            )

    def release(self, agent_id: str, *, retire: bool = False) -> CapacityResult:
        """Release an active slot. ``retire=True`` ends the logical session."""
        with self._lock:
            agent = str(agent_id)
            if retire:
                return self.retire(agent)
            if agent not in self._leases:
                return CapacityResult(
                    STATUS_NOOP,
                    agent_id=agent,
                    state=self.state_of(agent),
                    profile=self._profile,
                    reason="not_active",
                )
            return self.park(agent)

    def retire(self, agent_id: str) -> CapacityResult:
        """Retire a session in any state; its slot (if any) is released."""
        with self._lock:
            agent = str(agent_id)
            self._remove_pending(agent)
            self._waits.pop(agent, None)
            self._parked.discard(agent)
            lease = self._leases.pop(agent, None)
            if lease is not None:
                self._slots[lease.slot_index].holder = None
            state = self._agents.pop(agent, None)
            if state is None and lease is None:
                return CapacityResult(
                    STATUS_NOOP,
                    agent_id=agent,
                    state=RETIRED,
                    profile=self._profile,
                    reason="unknown_session",
                )
            self._retired += 1
            if self._cfg.auto_pump:
                self.pump()
            return CapacityResult(
                STATUS_RETIRED,
                agent_id=agent,
                slot_class=state.slot_class if state else "",
                state=RETIRED,
                profile=self._profile,
                reason="retired",
            )

    def cancel(self, agent_id: str) -> CapacityResult:
        return self.retire(agent_id)

    # -- leases -------------------------------------------------------------- #

    def heartbeat(self, agent_id: str, ttl_s: float | None = None) -> bool:
        with self._lock:
            lease = self._leases.get(str(agent_id))
            if lease is None:
                return False
            now = self._clock()
            lease.heartbeat_at = now
            if ttl_s is not None:
                lease.ttl_s = max(0.0, float(ttl_s))
            return True

    def expire_leases(self, now: float | None = None) -> list[str]:
        """Expire leases past their TTL (crash recovery) and promote the queue."""
        with self._lock:
            current = self._clock() if now is None else float(now)
            expired: list[str] = []
            for agent, lease in list(self._leases.items()):
                if current - lease.heartbeat_at < lease.ttl_s:
                    continue
                self._slots[lease.slot_index].holder = None
                self._leases.pop(agent, None)
                if agent in self._agents:
                    self._parked.add(agent)
                self._leases_expired += 1
                self._events.append({"event": "lease_expired", "agent_id": agent, "at": current})
                expired.append(agent)
            if expired and self._cfg.auto_pump:
                self.pump()
            return expired

    def mark_safe_point(self, agent_id: str, value: bool = True) -> bool:
        with self._lock:
            lease = self._leases.get(str(agent_id))
            if lease is None:
                return False
            lease.at_safe_point = bool(value)
            return True

    # -- wait-for graph / deadlock ------------------------------------------- #

    def add_wait(self, waiter: str, blocker: str, *, kind: str = "resource") -> None:
        with self._lock:
            self._waits[str(waiter)] = _WaitEdge(
                waiter=str(waiter),
                blocker=str(blocker),
                kind=str(kind or "resource"),
                since=self._clock(),
            )

    def clear_wait(self, waiter: str) -> None:
        with self._lock:
            self._waits.pop(str(waiter), None)

    def wait_edges(self) -> list[dict[str, Any]]:
        with self._lock:
            now = self._clock()
            return [
                {
                    "waiter": edge.waiter,
                    "blocker": edge.blocker,
                    "kind": edge.kind,
                    "waited_s": round(max(0.0, now - edge.since), 3),
                }
                for edge in self._waits.values()
            ]

    def detect_deadlock(self) -> dict[str, Any] | None:
        """Return a typed deadlock report for a wait-for cycle or starved control wait."""
        with self._lock:
            now = self._clock()

            for start in list(self._waits):
                path: list[str] = []
                seen: dict[str, int] = {}
                node = start
                while node in self._waits:
                    if node in seen:
                        cycle = path[seen[node]:] + [node]
                        waits = [
                            max(0.0, now - self._waits[member].since)
                            for member in cycle[:-1]
                            if member in self._waits
                        ]
                        return {
                            "deadlocked": True,
                            "kind": "cycle",
                            "cycle": cycle,
                            "waiters": list(dict.fromkeys(cycle)),
                            "waited_s": round(max(waits) if waits else 0.0, 3),
                        }
                    seen[node] = len(path)
                    path.append(node)
                    node = self._waits[node].blocker

            for position, pending in enumerate(self._ordered_pending(now), start=1):
                if pending.slot_class not in (CONTROL, VERIFY, LEAD):
                    continue
                waited = max(0.0, now - pending.enqueued_at)
                if waited < float(self._cfg.control_wait_threshold_s):
                    continue
                if self._find_preemption_slot(pending.slot_class, now) is not None:
                    continue
                return {
                    "deadlocked": True,
                    "kind": "control_wait",
                    "agent_id": pending.request.agent_id,
                    "slot_class": pending.slot_class,
                    "waited_s": round(waited, 3),
                    "position": position,
                    "active": len(self._leases),
                }
            return None

    def resolve_deadlock(self) -> CapacityResult:
        """Break a detected deadlock by parking helpers, then safe-point workers."""
        with self._lock:
            report = self.detect_deadlock()
            if report is None:
                return CapacityResult(STATUS_NOOP, profile=self._profile, reason="no_deadlock")

            parked: list[str] = []
            if report.get("kind") == "cycle":
                members = [m for m in report.get("cycle", [])[:-1] if m in self._leases]
                ordered = sorted(
                    members,
                    key=lambda agent: (
                        0 if self._agents[agent].slot_class == HELPER else 1,
                        self._leases[agent].granted_at,
                    ),
                )
                # Break the cycle with the least disruptive move: helpers first
                # (immediate), otherwise idle workers (safe point). Parking a
                # helper removes the edges it blocks, so workers need not be lost.
                helpers = [a for a in ordered if self._agents[a].slot_class == HELPER]
                workers = [
                    a
                    for a in ordered
                    if self._agents[a].slot_class == WORKER and self._leases[a].at_safe_point
                ]
                for agent in helpers if helpers else workers:
                    lease = self._leases.get(agent)
                    if lease is None:
                        continue
                    self._park_holder(lease.slot_index, reason="deadlock_break")
                    parked.append(agent)
            else:
                cls = report.get("slot_class", CONTROL)
                index = self._find_preemption_slot(cls, self._clock())
                if index is not None:
                    agent = self._park_holder(index, reason="deadlock_control_wait")
                    if agent is not None:
                        parked.append(agent)

            if parked:
                for agent in parked:
                    self._waits.pop(agent, None)
                granted = self.pump()
                return CapacityResult(
                    STATUS_RESOLVED,
                    agent_id=report.get("agent_id", ""),
                    slot_class=report.get("slot_class", ""),
                    profile=self._profile,
                    reason=report.get("kind", "deadlock"),
                    detail={
                        "parked": parked,
                        "granted": [result.agent_id for result in granted],
                        "report": report,
                    },
                )

            self._deadlocks += 1
            return CapacityResult(
                STATUS_DEADLOCK,
                agent_id=report.get("agent_id", ""),
                slot_class=report.get("slot_class", ""),
                profile=self._profile,
                reason=report.get("kind", "deadlock"),
                fallback=DEADLOCK_FALLBACK,
                detail={"report": report},
            )

    def check_deadlock(self) -> CapacityResult:
        with self._lock:
            report = self.detect_deadlock()
            if report is None:
                return CapacityResult(STATUS_NOOP, profile=self._profile, reason="no_deadlock")
            return CapacityResult(
                STATUS_DEADLOCK,
                agent_id=report.get("agent_id", ""),
                slot_class=report.get("slot_class", ""),
                profile=self._profile,
                reason=report.get("kind", "deadlock"),
                fallback=DEADLOCK_FALLBACK,
                detail={"report": report},
            )

    # -- verification capacity ----------------------------------------------- #

    def request_verification(self, agent_id: str = "verifier", role: str = "verifier") -> CapacityResult:
        """Acquire a verifier slot or return a typed ``verification_capacity_wait``.

        Never returns ``granted`` unless a real verifier slot (or a parkable
        worker/helper slot) was obtained, so a close can never claim a false
        ``verified: true``.
        """
        result = self.spawn(
            SpawnRequest(agent_id=agent_id, role=role, slot_class=VERIFY, workload="interactive"),
            queue=False,
        )
        if result.status == STATUS_GRANTED:
            return result
        return CapacityResult(
            STATUS_VERIFICATION_WAIT,
            agent_id=agent_id,
            slot_class=VERIFY,
            profile=self._profile,
            reason="verification_capacity_unavailable",
            fallback=VERIFICATION_FALLBACK,
            detail={"attempt": result.to_dict()},
        )

    def verification_available(self) -> bool:
        with self._lock:
            if self._draining:
                return False
            if self._unbounded:
                return True
            if self._free_slot_index(VERIFY) is not None:
                return True
            return self._find_preemption_slot(VERIFY, self._clock()) is not None

    # -- introspection -------------------------------------------------------- #

    def holdings(self) -> list[dict[str, Any]]:
        with self._lock:
            now = self._clock()
            rows: list[dict[str, Any]] = []
            for slot in self._slots:
                if slot.holder is None:
                    continue
                state = self._agents.get(slot.holder)
                lease = self._leases.get(slot.holder)
                rows.append(
                    {
                        "agent_id": slot.holder,
                        "slot_index": slot.index,
                        "slot_class": state.slot_class if state else "",
                        "reserved_for": slot.reserved_for,
                        "borrowed": bool(
                            slot.reserved_for and state and slot.reserved_for != state.slot_class
                        ),
                        "lease_id": lease.lease_id if lease else "",
                        "at_safe_point": lease.at_safe_point if lease else True,
                        "age_s": round(lease.age_s(now), 3) if lease else 0.0,
                    }
                )
            return rows

    def events(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._events)

    def snapshot(self) -> dict[str, Any]:
        """Board-ready capacity object (plan V25.8 plus profile/context fields)."""
        with self._lock:
            used_by_class = {cls: 0 for cls in SLOT_CLASSES}
            for lease in self._leases.values():
                used_by_class[lease.slot_class] = used_by_class.get(lease.slot_class, 0) + 1
            queued_by_class = {cls: 0 for cls in SLOT_CLASSES}
            queued_by_context = context_buckets(self._context_limit)
            for pending in self._pending.values():
                queued_by_class[pending.slot_class] = queued_by_class.get(pending.slot_class, 0) + 1
                bucket = context_bucket(pending.request.context_budget, self._context_limit)
                queued_by_context[bucket] = queued_by_context.get(bucket, 0) + 1
            active = sum(1 for slot in self._slots if slot.holder is not None)
            samples = list(self._wait_samples)
            return {
                "profile": self._profile,
                "configured": self._configured,
                "decode_slots": self._decode_slots,
                "context_limit": self._context_limit,
                "tps_class": self._tps_class,
                "restore_latency_s": self.restore_latency_s,
                "active": active,
                "active_sessions": int(self._cfg.active_sessions),
                "parked": len(self._parked),
                "queued": len(self._pending),
                "retired": self._retired,
                "total": active + len(self._parked),
                "max_parked": int(self._cfg.max_parked),
                "latency_class": self._latency_class_locked(),
                "degraded_latency_factor": float(self._cfg.degraded_latency_factor),
                "used_by_class": used_by_class,
                "queued_by_class": queued_by_class,
                "queued_by_context": queued_by_context,
                "preemptions": self._preemptions,
                "unparks": self._unparks,
                "leases_expired": self._leases_expired,
                "deadlocks": self._deadlocks,
                "leases": len(self._leases),
                "reservations": self._cfg.reserves(),
                "draining": self._draining,
                "pending_profile": self._switch_target,
                "wait_p95": _p95(samples),
                "wait_samples": len(samples),
            }


def _p95(samples: Iterable[float]) -> float:
    values = sorted(float(sample) for sample in samples)
    if not values:
        return 0.0
    rank = max(1, int(math.ceil(0.95 * len(values))))
    return round(values[min(rank, len(values)) - 1], 3)


# --------------------------------------------------------------------------- #
# Integration: host/config profile, per-room registry, session binding
# --------------------------------------------------------------------------- #
#
# The governor above is the engine. This section is the plugin integration: it
# reads the capacity profile the host reports, keeps one governor per root
# swarm (session/scope isolation), admits/releases logical sessions on behalf of
# ``hive_spawn`` and the lifecycle hooks, and renders the Board object. Profile
# switch requests still belong to the host: nothing here pages, evicts, parks
# memory or switches the engine.

#: JSON object merged over the config-file profile (highest precedence).
CAPACITY_ENV_JSON = "HERMES_SWARM_CAPACITY_JSON"

#: Unconfigured defaults: nothing here encodes a particular engine. The host or
#: config supplies ``profile``, ``active_sessions``, ``decode_slots``,
#: ``context_limit``, ``tps_class`` and the ``profiles`` catalog; until it does,
#: admission is unbounded and no profile is assumed.
DEFAULT_CAPACITY_PROFILE: dict[str, Any] = {
    "profile": "",
    "active_sessions": 0,
    "decode_slots": 0,
    "context_limit": 0,
    "tps_class": "",
    "profiles": {},
    "max_parked": 0,
    "restore_latency_s": 2.0,
    # A logical lease survives a long turn; only a crashed/never-stopped
    # session reaches the TTL and is reclaimed by the next sweep.
    "lease_ttl_s": 900.0,
    "helper_on_full": "fallback",
    # A queued hive_spawn is re-evaluated by the caller's retry, never handed a
    # slot by another session's park/retire (that would lease a sleeping lane).
    "auto_pump": False,
}

_PLUGIN_ROLE_CLASS: dict[str, str] = {
    "primary": CONTROL,
    "coordinator": CONTROL,
    "chief_of_staff": CONTROL,
    "program_office": CONTROL,
    "orchestrator": CONTROL,
    "control": CONTROL,
    "lead": LEAD,
    "workstream_lead": LEAD,
    "team_lead": LEAD,
    "verifier": VERIFY,
    "auditor": VERIFY,
    "breaker": VERIFY,
    "critic": VERIFY,
    "security": VERIFY,
    "verify": VERIFY,
    "helper": HELPER,
    "assistant": HELPER,
    "research_helper": HELPER,
    "triage_helper": HELPER,
    "test_helper": HELPER,
    "format_helper": HELPER,
    "worker": WORKER,
    "engineer": WORKER,
    "coder": WORKER,
    "developer": WORKER,
}

_CONFIG_KEYS: frozenset[str] = frozenset(
    f.name for f in dataclass_fields(CapacityConfig) if f.name != "clock"
)
_INT_KEYS = frozenset(
    {
        "active_sessions",
        "decode_slots",
        "context_limit",
        "max_parked",
        "control_reserve",
        "verify_reserve",
        "lead_reserve",
        "max_queue",
    }
)
_FLOAT_KEYS = frozenset(
    {
        "restore_latency_s",
        "profile_switch_min_interval_s",
        "degraded_latency_factor",
        "control_reserve_fraction",
        "verify_reserve_fraction",
        "lead_reserve_fraction",
        "lease_ttl_s",
        "control_wait_threshold_s",
        "aging_per_s",
        "aging_cap",
    }
)
_SKIP = object()


def _plugin_top_module(name: str) -> Any:
    """Import a top-level plugin module from either package or bare mode."""
    try:
        if __package__:
            parent = __package__.rsplit(".", 1)[0]
            return importlib.import_module(f"{parent}.{name}")
        return importlib.import_module(name)
    except Exception:
        return None


def _coerce_profile_value(key: str, value: Any) -> Any:
    if value is _SKIP:
        return _SKIP
    try:
        if key in _INT_KEYS:
            return None if value is None else int(value)
        if key in _FLOAT_KEYS:
            return None if value is None else float(value)
        if key == "auto_pump":
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "yes", "on")
            return bool(value)
        if key in ("helper_on_full", "profile", "tps_class"):
            return str(value)
    except (TypeError, ValueError):
        return _SKIP
    return value


_PROFILE_CACHE_LOCK = threading.Lock()
_PROFILE_CACHE: tuple[tuple[Any, ...], float, dict[str, Any]] | None = None
_PROFILE_CACHE_TTL = 2.0


def _hermes_home_dir() -> Path | None:
    pu = _plugin_top_module("path_utils")
    if pu is not None:
        try:
            return Path(pu.hermes_home())
        except Exception:
            pass
    env = (os.environ.get("HERMES_HOME") or "").strip()
    return Path(env).expanduser() if env else None


def _read_yaml_capacity(path: Path) -> dict[str, Any]:
    """Read ``plugins.hermes-swarm.config.capacity`` from the host config.yaml."""
    try:
        import yaml  # type: ignore

        data = yaml.safe_load(path.read_text(encoding="utf-8", errors="replace")) or {}
    except Exception:
        return {}
    if not isinstance(data, Mapping):
        return {}
    plugins = data.get("plugins")
    if not isinstance(plugins, Mapping):
        return {}
    entry = plugins.get("hermes-swarm")
    if not isinstance(entry, Mapping):
        return {}
    sub = entry.get("config")
    source = sub if isinstance(sub, Mapping) else entry
    raw = source.get("capacity")
    if raw is None:
        raw = source.get("capacity_profile")
    return dict(raw) if isinstance(raw, Mapping) else {}


def _host_profile_layer() -> dict[str, Any]:
    global _PROFILE_CACHE
    env_sig = os.environ.get(CAPACITY_ENV_JSON) or ""
    home = _hermes_home_dir()
    path = (home / "config.yaml") if home is not None else None
    mtime: float | None = None
    if path is not None:
        try:
            mtime = path.stat().st_mtime if path.is_file() else None
        except Exception:
            mtime = None
    sig = (str(path or ""), mtime, env_sig)
    now = time.monotonic()
    with _PROFILE_CACHE_LOCK:
        cached = _PROFILE_CACHE
        if cached is not None and cached[0] == sig and (now - cached[1]) < _PROFILE_CACHE_TTL:
            return dict(cached[2])
    layer: dict[str, Any] = {}
    if path is not None and mtime is not None:
        layer.update(_read_yaml_capacity(path))
    if env_sig.strip():
        try:
            parsed = json.loads(env_sig)
        except Exception:
            parsed = None
        if isinstance(parsed, Mapping):
            layer.update({str(k): v for k, v in parsed.items()})
    with _PROFILE_CACHE_LOCK:
        _PROFILE_CACHE = (sig, now, dict(layer))
    return layer


def capacity_profile(overrides: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Host/config capacity profile merged over the unconfigured defaults."""
    merged = dict(DEFAULT_CAPACITY_PROFILE)
    try:
        merged.update(_host_profile_layer())
    except Exception:
        pass
    if isinstance(overrides, Mapping):
        merged.update({str(k): v for k, v in overrides.items() if v is not None})
    return merged


def capacity_config(overrides: Mapping[str, Any] | None = None) -> CapacityConfig:
    """Build a :class:`CapacityConfig`; a bad host value degrades to unconfigured."""
    merged = capacity_profile(overrides)
    kwargs: dict[str, Any] = {}
    for key, value in merged.items():
        if key not in _CONFIG_KEYS:
            continue
        if key == "profiles" and not isinstance(value, (Mapping, list, tuple)):
            continue
        coerced = _coerce_profile_value(key, value)
        if coerced is _SKIP:
            continue
        kwargs[key] = coerced
    try:
        return CapacityConfig(**kwargs)
    except (CapacityError, TypeError, ValueError):
        base = {k: v for k, v in DEFAULT_CAPACITY_PROFILE.items() if k in _CONFIG_KEYS}
        try:
            return CapacityConfig(**base)
        except (CapacityError, TypeError, ValueError):  # pragma: no cover
            return CapacityConfig()


def slot_class_for(
    role: Any,
    *,
    depth: int = 0,
    can_judge: bool = False,
    is_coordinator: bool = False,
    helper_depth: int = 4,
) -> str:
    """Map a plugin role profile onto one of the five logical slot classes."""
    name = normalise_role(role)
    cls = _PLUGIN_ROLE_CLASS.get(name)
    if cls is not None:
        return cls
    if can_judge:
        return VERIFY
    if is_coordinator:
        return LEAD if "lead" in name else CONTROL
    if "verif" in name or "audit" in name:
        return VERIFY
    if "coord" in name or name.endswith("_lead"):
        return LEAD if "lead" in name else CONTROL
    try:
        level = int(depth or 0)
    except (TypeError, ValueError):
        level = 0
    if level >= max(1, int(helper_depth or 4)):
        return HELPER
    return WORKER


def agent_key(scope_id: Any, step_id: Any = None, session_id: Any = "") -> str:
    """Stable logical-session key: ``<scope>#<step>`` or ``<scope>@<session>``."""
    scope = str(scope_id or "").strip() or "scope"
    try:
        sid = int(step_id or 0)
    except (TypeError, ValueError):
        sid = 0
    if sid > 0:
        return f"{scope}#{sid}"
    return f"{scope}@{str(session_id or '').strip() or 'session'}"


class CapacityRegistry:
    """One governor per root swarm; bounded, thread-safe, never leaks rooms."""

    def __init__(self, max_rooms: int = 64) -> None:
        self._lock = threading.RLock()
        self._rooms: collections.OrderedDict[str, CapacityGovernor] = collections.OrderedDict()
        self._sessions: dict[str, tuple[str, str]] = {}
        self._max_rooms = max(8, int(max_rooms))

    def governor(self, room: Any = "", profile: Mapping[str, Any] | None = None) -> CapacityGovernor:
        key = str(room or "")
        with self._lock:
            g = self._rooms.get(key)
            if g is None:
                g = CapacityGovernor(capacity_config(profile))
                self._rooms[key] = g
            else:
                self._rooms.move_to_end(key)
            self._evict_locked()
            return g

    def peek(self, room: Any) -> CapacityGovernor | None:
        with self._lock:
            return self._rooms.get(str(room or ""))

    def reset_room(self, room: Any, profile: Mapping[str, Any] | None = None) -> CapacityGovernor:
        key = str(room or "")
        with self._lock:
            self._rooms.pop(key, None)
            for sess, (rm, _agent) in list(self._sessions.items()):
                if rm == key:
                    self._sessions.pop(sess, None)
        return self.governor(key, profile)

    def reset(self) -> None:
        with self._lock:
            self._rooms.clear()
            self._sessions.clear()

    def rooms(self) -> list[str]:
        with self._lock:
            return list(self._rooms)

    def bind(self, room: Any, agent_id: str, session_id: str) -> None:
        sess = str(session_id or "").strip()
        if not sess:
            return
        with self._lock:
            self._sessions[sess] = (str(room or ""), str(agent_id))

    def agent_for(self, session_id: str) -> tuple[str, str] | None:
        with self._lock:
            return self._sessions.get(str(session_id or "").strip())

    def forget_session(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(str(session_id or "").strip(), None)

    def forget_agent(self, room: Any, agent_id: str) -> None:
        key = str(room or "")
        with self._lock:
            for sess, (rm, agent) in list(self._sessions.items()):
                if rm == key and agent == str(agent_id):
                    self._sessions.pop(sess, None)

    def _evict_locked(self) -> None:
        if len(self._rooms) <= self._max_rooms:
            return
        for room in list(self._rooms):
            if len(self._rooms) <= self._max_rooms:
                break
            g = self._rooms.get(room)
            if g is None:
                continue
            if g.active_count == 0 and g.queued_count == 0 and g.parked_count == 0:
                self._rooms.pop(room, None)


REGISTRY = CapacityRegistry()


def governor_for(room: Any = "", profile: Mapping[str, Any] | None = None) -> CapacityGovernor:
    return REGISTRY.governor(room, profile)


def configure_room(room: Any, profile: Mapping[str, Any] | None = None) -> CapacityGovernor:
    """Host request: (re)build the governor for one root swarm with a profile."""
    return REGISTRY.reset_room(room, profile)


def reset_capacity() -> None:
    """Clear every room governor and the cached host profile (tests/restart)."""
    global _PROFILE_CACHE
    with _PROFILE_CACHE_LOCK:
        _PROFILE_CACHE = None
    REGISTRY.reset()


def admit(
    room: Any,
    agent_id: str,
    *,
    role: str = "",
    slot_class: str | None = None,
    context_budget: int = 0,
    workload: str = "",
    essential: bool = False,
    priority: int = 0,
    parent_id: str = "",
    session_id: str = "",
) -> CapacityResult:
    """Acquire one logical active session, queueing instead of rejecting.

    When the host/config reports no capacity (``configured`` is False) admission is
    skipped entirely: the caller proceeds exactly as if the governor were absent.
    """
    g = governor_for(room)
    if not g.configured:
        return CapacityResult(
            STATUS_NOOP,
            agent_id=str(agent_id),
            profile=g.profile,
            context_budget=int(context_budget or 0),
            reason="capacity_unconfigured",
            detail={"configured": False},
        )
    g.expire_leases()
    g.cancel_pending(agent_id)
    request = SpawnRequest(
        agent_id=str(agent_id),
        role=str(role or ""),
        slot_class=slot_class or None,
        parent_id=str(parent_id or ""),
        priority=int(priority or 0),
        context_budget=int(context_budget or 0),
        workload=str(workload or ""),
        essential=bool(essential),
    )
    result = g.spawn(request)
    if result.status == STATUS_QUEUED and result.slot_class in (CONTROL, VERIFY, LEAD):
        report = g.detect_deadlock()
        if report is not None:
            repaired = g.resolve_deadlock()
            if repaired.status == STATUS_RESOLVED:
                g.cancel_pending(agent_id)
                retried = g.spawn(request)
                if retried.status == STATUS_GRANTED:
                    result = retried
            if result.status != STATUS_GRANTED:
                return CapacityResult(
                    STATUS_DEADLOCK,
                    agent_id=str(agent_id),
                    request_id=result.request_id,
                    slot_class=result.slot_class,
                    profile=g.profile,
                    context_budget=int(context_budget or 0),
                    latency_class=result.latency_class,
                    latency_factor=result.latency_factor,
                    reason=str(report.get("kind") or "deadlock"),
                    fallback=DEADLOCK_FALLBACK,
                    detail={"report": report, "queued": result.to_dict()},
                )
    if session_id:
        REGISTRY.bind(room, agent_id, session_id)
    return result


def attach_session(
    room: Any,
    agent_id: str,
    *,
    session_id: str = "",
    role: str = "",
    slot_class: str | None = None,
    context_budget: int = 0,
) -> CapacityResult:
    """Bind a host session to its logical slot; awake/nightly park handling."""
    g = governor_for(room)
    if session_id:
        REGISTRY.bind(room, agent_id, session_id)
    state = g.state_of(agent_id)
    if state == ACTIVE:
        g.heartbeat(agent_id)
        return CapacityResult(
            STATUS_GRANTED,
            agent_id=str(agent_id),
            slot_class=slot_class or "",
            state=ACTIVE,
            profile=g.profile,
            latency_class=g.latency_class(),
            latency_factor=g.latency_factor(),
            reason="already_active",
        )
    if state == PARKED:
        return g.unpark(agent_id)
    return admit(
        room,
        agent_id,
        role=role,
        slot_class=slot_class or slot_class_for(role),
        context_budget=context_budget,
        session_id=session_id,
    )


def release_agent(
    room: Any,
    agent_id: str,
    *,
    mode: str = "park",
    session_id: str = "",
) -> CapacityResult:
    """Release a slot on lifecycle stop/cancel/retire/crash.

    ``mode="park"`` keeps the logical session for a later wake;
    ``mode="retire"`` ends it; ``mode="expire"`` treats a crash as lease loss.
    """
    g = governor_for(room)
    how = str(mode or "park").strip().lower()
    if how in ("retire", "expire", "cancel"):
        result = g.retire(agent_id)
    else:
        result = g.park(agent_id)
        if result.status == STATUS_CAPACITY_FULL:
            result = g.retire(agent_id)
    if how in ("retire", "expire", "cancel") or result.status == STATUS_RETIRED:
        REGISTRY.forget_agent(room, agent_id)
    if session_id:
        REGISTRY.forget_session(session_id)
    return result


def expire_room_leases(room: Any, now: float | None = None) -> list[str]:
    g = REGISTRY.peek(room)
    return g.expire_leases(now) if g is not None else []


_CAPACITY_BOARD_KEYS: tuple[str, ...] = (
    "profile",
    "configured",
    "active",
    "active_sessions",
    "decode_slots",
    "context_limit",
    "tps_class",
    "parked",
    "queued",
    "queued_by_context",
    "queued_by_class",
    "latency_class",
    "degraded_latency_factor",
    "used_by_class",
    "preemptions",
    "wait_p95",
    "reservations",
    "restore_latency_s",
    "total",
    "retired",
    "leases",
    "deadlocks",
    "leases_expired",
    "unparks",
    "draining",
    "pending_profile",
)


def board_capacity(room: Any) -> dict[str, Any]:
    """Board ``capacity`` object; a room with no live governor renders defaults."""
    g = REGISTRY.peek(room)
    if g is None:
        cfg = capacity_config()
        return {
            "profile": cfg.profile,
            "configured": cfg.configured,
            "active": 0,
            "active_sessions": int(cfg.active_sessions),
            "decode_slots": int(cfg.decode_slots or 0),
            "context_limit": int(cfg.context_limit or 0),
            "tps_class": cfg.tps_class,
            "parked": 0,
            "queued": 0,
            "queued_by_context": context_buckets(int(cfg.context_limit or 0)),
            "queued_by_class": {cls: 0 for cls in SLOT_CLASSES},
            "latency_class": LATENCY_NOMINAL,
            "degraded_latency_factor": float(cfg.degraded_latency_factor),
            "used_by_class": {cls: 0 for cls in SLOT_CLASSES},
            "preemptions": 0,
            "wait_p95": 0.0,
            "reservations": cfg.reserves(),
            "restore_latency_s": float(cfg.restore_latency_s),
            "total": 0,
            "retired": 0,
            "leases": 0,
            "deadlocks": 0,
            "leases_expired": 0,
            "unparks": 0,
            "draining": False,
            "pending_profile": None,
        }
    snapshot = g.snapshot()
    capacity = {key: snapshot[key] for key in _CAPACITY_BOARD_KEYS if key in snapshot}
    capacity["queued_by_context"] = dict(
        snapshot.get("queued_by_context") or context_buckets(g.context_limit)
    )
    capacity["used_by_class"] = {
        cls: int((snapshot.get("used_by_class") or {}).get(cls, 0)) for cls in SLOT_CLASSES
    }
    return capacity


def capacity_snapshot(room: Any) -> dict[str, Any]:
    """Full governor snapshot for a room (Board uses the trimmed object)."""
    g = REGISTRY.peek(room)
    return g.snapshot() if g is not None else board_capacity(room)



__all__ = [
    "CONTROL",
    "VERIFY",
    "LEAD",
    "WORKER",
    "HELPER",
    "SLOT_CLASSES",
    "CLASS_RANK",
    "CLASS_BASE_PRIORITY",
    "CAN_SPAWN",
    "SLOT_CLASS_SPECS",
    "DEPTH",
    "BREADTH",
    "DecodeProfile",
    "decode_profile",
    "decode_profiles",
    "ACTIVE",
    "QUEUED",
    "PARKED",
    "RETIRED",
    "SESSION_STATES",
    "LATENCY_NOMINAL",
    "LATENCY_DEGRADED",
    "STATUS_GRANTED",
    "STATUS_QUEUED",
    "STATUS_CAPACITY_FULL",
    "STATUS_DEADLOCK",
    "STATUS_FALLBACK",
    "STATUS_VERIFICATION_WAIT",
    "STATUS_PARKED",
    "STATUS_RELEASED",
    "STATUS_RETIRED",
    "STATUS_RESOLVED",
    "STATUS_DRAINING",
    "STATUS_SWITCHED",
    "STATUS_NOOP",
    "RESULT_STATUSES",
    "DEADLOCK_FALLBACK",
    "CAPACITY_FULL_FALLBACK",
    "HELPER_FALLBACK",
    "HELPER_DEGRADED_FALLBACK",
    "VERIFICATION_FALLBACK",
    "PARKED_FULL_FALLBACK",
    "CONTEXT_TOO_LARGE_FALLBACK",
    "DEFAULT_PROFILE",
    "CapacityConfig",
    "CapacityError",
    "RoleDefinition",
    "SpawnRequest",
    "CapacityResult",
    "Lease",
    "CapacityGovernor",
    "derive_reserves",
    "normalise_role",
    "normalise_slot_class",
    "context_bucket",
    "context_buckets",
    # Integration surface
    "CAPACITY_ENV_JSON",
    "DEFAULT_CAPACITY_PROFILE",
    "CapacityRegistry",
    "REGISTRY",
    "capacity_profile",
    "capacity_config",
    "capacity_snapshot",
    "slot_class_for",
    "agent_key",
    "governor_for",
    "configure_room",
    "reset_capacity",
    "admit",
    "attach_session",
    "release_agent",
    "expire_room_leases",
    "board_capacity",
]
