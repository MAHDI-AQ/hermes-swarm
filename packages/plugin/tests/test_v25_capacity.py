"""V25.8 capacity/residency governor tests.

Covers the corrected logical model: engine-owned sessions/KV, active sessions vs
decode slots, depth/breadth context routing, reservations, queueing with aging,
park/unpark as logical transitions, profile-switch drain/hysteresis, deadlock
detection, and the 16/32/48/64-active profiles with 200 role definitions.
"""

from __future__ import annotations

import threading

import pytest

from _kit import load

capacity = load("_bus.capacity")


class Clock:
    def __init__(self, start: float = 1_000.0) -> None:
        self.t = float(start)

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += float(seconds)


def make(**kwargs):
    clock = kwargs.pop("clock", None) or Clock()
    cfg = capacity.CapacityConfig(**kwargs)
    return capacity.CapacityGovernor(cfg, clock=clock), clock


def spawn(g, agent, role="engineer", context_budget=0, **kwargs):
    return g.spawn(
        capacity.SpawnRequest(agent_id=agent, role=role, context_budget=context_budget),
        **kwargs,
    )


def fill(g, count, role="engineer", prefix="w", context_budget=0):
    return [spawn(g, f"{prefix}{i}", role, context_budget) for i in range(count)]


# --------------------------------------------------------------------------- #
# Profiles, routing and reserves
# --------------------------------------------------------------------------- #


def test_default_profile_is_depth_32_active_16_decode():
    g, _ = make()
    assert g.profile == "depth"
    assert g.active_sessions == 32
    assert g.decode_slots == 16
    assert g.context_limit == 512_000
    assert g.tps_class == "normal"
    assert g.max_parked == 0
    assert g.reservations == {"control": 5, "verify": 4, "lead": 4, "elastic": 19}

    snap = g.snapshot()
    assert snap["profile"] == "depth"
    assert snap["latency_class"] == "nominal"
    assert snap["queued_by_context"] == {"<=200k": 0, ">200k": 0, "unspecified": 0}
    assert set(capacity.PROFILES) == {"depth", "breadth"}


def test_context_routing_depth_vs_breadth():
    depth, _ = make()
    assert depth.route_profile(400_000) == "depth"
    assert depth.route_profile(600_000) is None
    assert depth.recommended_profile("verifier", 100_000) == "depth"
    assert depth.recommended_profile("engineer", 50_000, "batch") == "breadth"

    breadth, _ = make(
        profile="breadth",
        active_sessions=32,
        decode_slots=32,
        context_limit=200_000,
        tps_class="batch",
    )
    assert breadth.route_profile(150_000) == "breadth"
    assert breadth.route_profile(250_000) == "depth"
    assert breadth.recommended_profile("lead", 10_000) == "depth"
    assert breadth.recommended_profile("helper", 10_000, "batch") == "breadth"


def test_16_active_512k_profile():
    g, _ = make(active_sessions=16, decode_slots=16, context_limit=512_000)
    results = fill(g, 16, context_budget=400_000)
    assert all(r.status == capacity.STATUS_GRANTED for r in results)
    assert g.active_count == 16
    assert g.snapshot()["latency_class"] == capacity.LATENCY_NOMINAL

    queued = spawn(g, "w16")
    assert queued.status == capacity.STATUS_QUEUED
    assert queued.position == 1
    assert g.active_count == 16

    too_large = spawn(g, "huge", context_budget=600_000)
    assert too_large.status == capacity.STATUS_FALLBACK
    assert too_large.reason == "context_exceeds_profiles"
    assert too_large.context_budget == 600_000
    assert "split" in too_large.fallback.lower()


def test_32_active_200k_breadth_and_large_context_queues():
    g, _ = make(
        profile="breadth",
        active_sessions=32,
        decode_slots=32,
        context_limit=200_000,
        tps_class="batch",
    )
    results = fill(g, 32, context_budget=150_000)
    assert all(r.status == capacity.STATUS_GRANTED for r in results)
    assert g.active_count == 32
    assert g.snapshot()["latency_class"] == capacity.LATENCY_NOMINAL

    queued = spawn(g, "w32", context_budget=150_000)
    assert queued.status == capacity.STATUS_QUEUED

    large = spawn(g, "deep", context_budget=250_000)
    assert large.status == capacity.STATUS_QUEUED
    assert large.reason == "profile_context_wait"
    assert large.detail["required_profile"] == "depth"
    assert large.context_budget == 250_000
    assert g.state_of("deep") == capacity.QUEUED
    assert g.active_count == 32

    buckets = g.snapshot()["queued_by_context"]
    assert buckets == {"<=200k": 1, ">200k": 1, "unspecified": 0}


@pytest.mark.parametrize("active", [48, 64])
def test_48_and_64_active_degrade_but_keep_reserved_classes(active):
    g, _ = make(active_sessions=active, decode_slots=16, context_limit=512_000)
    results = fill(g, active, context_budget=50_000)
    assert all(r.status == capacity.STATUS_GRANTED for r in results)
    assert g.active_count == active

    snap = g.snapshot()
    assert snap["latency_class"] == capacity.LATENCY_DEGRADED
    assert snap["degraded_latency_factor"] == 2.0

    # Control/verify still act at saturation by parking a worker (net active flat).
    control = spawn(g, "ctrl", role="coordinator")
    verifier = spawn(g, "ver", role="verifier")
    assert control.status == capacity.STATUS_GRANTED
    assert verifier.status == capacity.STATUS_GRANTED
    assert g.active_count == active

    # Speculative helpers are suppressed while degraded.
    helper = spawn(g, "h", role="helper")
    assert helper.status == capacity.STATUS_FALLBACK
    assert helper.reason == "degraded_latency"
    assert "essential=True" in helper.fallback


def test_control_verify_lead_are_never_starved_by_workers():
    g, _ = make()
    results = fill(g, 32)
    assert all(r.status == capacity.STATUS_GRANTED for r in results)

    control = spawn(g, "coord", role="coordinator")
    lead = spawn(g, "lead1", role="lead")
    verifier = spawn(g, "ver", role="verifier")

    for result in (control, lead, verifier):
        assert result.status == capacity.STATUS_GRANTED
        assert result.position == 0
    assert g.active_count == 32
    assert g.parked_count == 3
    assert g.snapshot()["preemptions"] == 3

    snap = g.snapshot()
    assert snap["used_by_class"]["control"] == 1
    assert snap["used_by_class"]["lead"] == 1
    assert snap["used_by_class"]["verify"] == 1


def test_helpers_fill_slots_then_lead_parks_helper():
    g, _ = make(
        profile="breadth",
        active_sessions=32,
        decode_slots=32,
        context_limit=200_000,
        tps_class="batch",
    )
    helpers = fill(g, 32, role="helper", prefix="h")
    assert all(r.status == capacity.STATUS_GRANTED for r in helpers)
    assert g.active_count == 32

    lead = spawn(g, "lead", role="lead")
    assert lead.status == capacity.STATUS_GRANTED
    assert g.parked_count == 1
    assert g.snapshot()["preemptions"] == 1


def test_helper_fallback_when_no_slot_and_not_degraded():
    g, _ = make(active_sessions=16, decode_slots=32, context_limit=512_000)
    fill(g, 16)
    result = spawn(g, "h", role="helper")
    assert result.status == capacity.STATUS_FALLBACK
    assert result.reason == "no_helper_slot"
    assert result.fallback == capacity.HELPER_FALLBACK
    assert g.state_of("h") == ""
    assert g.queued_count == 0


# --------------------------------------------------------------------------- #
# Queue: no held slot, positions, aging
# --------------------------------------------------------------------------- #


def test_queued_spawn_holds_no_slot_and_reports_position():
    g, _ = make()
    fill(g, 32)
    holders_before = {row["agent_id"] for row in g.holdings()}

    results = [spawn(g, f"q{i}") for i in range(3)]
    assert [r.status for r in results] == [capacity.STATUS_QUEUED] * 3
    assert [r.position for r in results] == [1, 2, 3]
    assert all(r.lease_id == "" and r.slot_index == -1 for r in results)
    assert g.active_count == 32
    assert g.queued_count == 3
    for i in range(3):
        assert g.state_of(f"q{i}") == capacity.QUEUED
        assert f"q{i}" not in holders_before
    assert all(row["agent_id"] not in {"q0", "q1", "q2"} for row in g.holdings())


def test_queue_aging_prefers_the_older_worker():
    g, clock = make()
    fill(g, 32)
    older = spawn(g, "older")
    clock.advance(10)
    newer = spawn(g, "newer", **{"priority": 500})
    assert older.status == newer.status == capacity.STATUS_QUEUED
    assert g.position_of("older") == 1
    assert g.position_of("newer") == 2

    g.retire("w0")
    assert g.state_of("older") == capacity.ACTIVE
    assert g.state_of("newer") == capacity.QUEUED


def test_aging_cannot_cross_class_priority():
    g, clock = make()
    fill(g, 32)
    for i in range(32):
        g.mark_safe_point(f"w{i}", False)

    lead = spawn(g, "lead", role="lead")
    assert lead.status == capacity.STATUS_QUEUED
    clock.advance(200)  # aging cap is 90_000, below the 100_000 class gap
    worker = spawn(g, "worker", **{"priority": 500})
    assert worker.status == capacity.STATUS_QUEUED
    assert g.position_of("lead") == 1
    assert g.position_of("worker") == 2

    g.mark_safe_point("w0", True)
    granted = g.pump()
    assert [r.agent_id for r in granted] == ["lead"]


# --------------------------------------------------------------------------- #
# Reservations, borrowing, safe points
# --------------------------------------------------------------------------- #


def test_worker_borrows_reserved_slot_and_is_reclaimed():
    g, _ = make()
    fill(g, 19, prefix="elastic")
    borrowed = spawn(g, "borrower")
    assert borrowed.status == capacity.STATUS_GRANTED
    row = next(r for r in g.holdings() if r["agent_id"] == "borrower")
    assert row["borrowed"] is True
    assert row["reserved_for"] == "lead"

    fill(g, 12, prefix="rest")
    assert g.active_count == 32

    lead = spawn(g, "lead", role="lead")
    assert lead.status == capacity.STATUS_GRANTED
    assert g.state_of("borrower") == capacity.PARKED
    assert g.snapshot()["preemptions"] == 1


def test_control_reclaims_a_borrowed_control_slot():
    g, _ = make()
    fill(g, 32)
    occupied = {row["agent_id"] for row in g.holdings() if row["reserved_for"] == "control"}

    control = spawn(g, "coord", role="coordinator")
    assert control.status == capacity.STATUS_GRANTED
    row = next(r for r in g.holdings() if r["agent_id"] == "coord")
    assert row["reserved_for"] == "control"
    parked = {agent for agent in occupied if g.state_of(agent) == capacity.PARKED}
    assert len(parked) == 1


def test_safe_point_gates_worker_preemption():
    g, _ = make(active_sessions=16, decode_slots=16, context_limit=512_000)
    fill(g, 16)
    for i in range(16):
        g.mark_safe_point(f"w{i}", False)

    lead = spawn(g, "lead", role="lead")
    assert lead.status == capacity.STATUS_QUEUED
    assert g.snapshot()["preemptions"] == 0

    g.mark_safe_point("w0", True)
    granted = g.pump()
    assert [r.agent_id for r in granted] == ["lead"]
    assert g.snapshot()["preemptions"] == 1


# --------------------------------------------------------------------------- #
# Leases, parking and unparking
# --------------------------------------------------------------------------- #


def test_lease_expiry_and_heartbeat():
    g, clock = make(active_sessions=8, decode_slots=8, lease_ttl_s=10)
    fill(g, 8)
    queued = spawn(g, "next")
    assert queued.status == capacity.STATUS_QUEUED

    clock.advance(5)
    assert g.heartbeat("w0") is True
    clock.advance(6)
    expired = g.expire_leases()

    assert sorted(expired) == sorted(f"w{i}" for i in range(1, 8))
    assert g.state_of("w0") == capacity.ACTIVE
    assert g.state_of("next") == capacity.ACTIVE
    assert g.active_count == 2
    assert g.snapshot()["leases_expired"] == 7


def test_park_unpark_are_logical_transitions():
    g, _ = make()
    spawn(g, "w0")
    parked = g.park("w0")
    assert parked.status == capacity.STATUS_PARKED
    assert parked.state == capacity.PARKED
    assert g.active_count == 0
    assert g.parked_count == 1

    unparked = g.unpark("w0")
    assert unparked.status == capacity.STATUS_GRANTED
    assert g.active_count == 1
    assert g.snapshot()["unparks"] == 1
    assert g.park("missing").status == capacity.STATUS_NOOP


def test_hundreds_can_be_parked_unbounded():
    g, _ = make()
    for wave in range(4):
        results = fill(g, 32, prefix=f"wave{wave}_")
        assert all(r.status == capacity.STATUS_GRANTED for r in results)
        for i in range(32):
            assert g.park(f"wave{wave}_{i}").status == capacity.STATUS_PARKED

    snap = g.snapshot()
    assert snap["parked"] == 128
    assert snap["active"] == 0
    assert snap["total"] == 128
    assert snap["max_parked"] == 0


def test_max_parked_bound_returns_capacity_full():
    g, _ = make(max_parked=2)
    fill(g, 3)
    assert g.park("w0").status == capacity.STATUS_PARKED
    assert g.park("w1").status == capacity.STATUS_PARKED
    blocked = g.park("w2")
    assert blocked.status == capacity.STATUS_CAPACITY_FULL
    assert blocked.reason == "parked_full"
    assert g.retire("w2").status == capacity.STATUS_RETIRED


# --------------------------------------------------------------------------- #
# Profile switching: drain, safe point, hysteresis
# --------------------------------------------------------------------------- #


def test_profile_switch_drains_then_promotes_context_waits():
    g, _ = make(
        profile="breadth",
        active_sessions=32,
        decode_slots=32,
        context_limit=200_000,
        tps_class="batch",
    )
    fill(g, 3, prefix="small")
    large = spawn(g, "deep", context_budget=250_000)
    assert large.status == capacity.STATUS_QUEUED
    extra = spawn(g, "extra")
    assert extra.status == capacity.STATUS_GRANTED

    drain = g.request_profile_switch("depth")
    assert drain.status == capacity.STATUS_DRAINING
    assert drain.detail["remaining"] == 4
    during = spawn(g, "late")
    assert during.status == capacity.STATUS_QUEUED
    assert during.reason == "profile_drain"

    blocked = g.commit_profile_switch()
    assert blocked.status == capacity.STATUS_DRAINING
    assert blocked.reason == "active_sessions_remain"

    for agent in ("small0", "small1", "small2", "extra"):
        assert g.park(agent).status == capacity.STATUS_PARKED
    assert g.active_count == 0

    switched = g.commit_profile_switch()
    assert switched.status == capacity.STATUS_SWITCHED
    assert g.profile == "depth"
    assert g.context_limit == 512_000
    assert g.decode_slots == 16
    assert g.state_of("deep") == capacity.ACTIVE
    assert g.state_of("late") == capacity.ACTIVE
    assert g.active_count == 2


def test_profile_switch_requires_drain_and_honours_hysteresis():
    g, clock = make()
    spawn(g, "w0")
    spawn(g, "w1")
    g.mark_safe_point("w1", False)

    drain = g.request_profile_switch("breadth")
    assert drain.status == capacity.STATUS_DRAINING
    assert drain.detail["unsafe"] == ["w1"]
    assert drain.detail["safe_to_park"] == 1
    assert g.commit_profile_switch().reason == "active_sessions_remain"

    g.park("w0")
    g.mark_safe_point("w1", True)
    g.park("w1")
    assert g.commit_profile_switch().status == capacity.STATUS_SWITCHED

    early = g.request_profile_switch("depth")
    assert early.status == capacity.STATUS_NOOP
    assert early.reason == "hysteresis"
    assert early.detail["retry_after_s"] == pytest.approx(30.0)

    clock.advance(30)
    assert g.request_profile_switch("depth").status == capacity.STATUS_DRAINING
    assert g.commit_profile_switch().status == capacity.STATUS_SWITCHED
    assert g.profile == "depth"


def test_context_is_never_truncated_to_fit_a_profile():
    breadth, _ = make(
        profile="breadth",
        active_sessions=32,
        decode_slots=32,
        context_limit=200_000,
        tps_class="batch",
    )
    result = spawn(breadth, "deep", context_budget=250_000)
    assert result.context_budget == 250_000
    assert result.status == capacity.STATUS_QUEUED
    assert breadth.pending_requests()[0]["context_budget"] == 250_000

    depth, _ = make()
    too_large = spawn(depth, "huge", context_budget=600_000)
    assert too_large.context_budget == 600_000
    assert too_large.status == capacity.STATUS_FALLBACK
    assert too_large.reason == "context_exceeds_profiles"


# --------------------------------------------------------------------------- #
# capacity_full and verification capacity
# --------------------------------------------------------------------------- #


def test_capacity_full_when_not_queueing_or_queue_bounded():
    g, _ = make()
    fill(g, 32)
    blocked = spawn(g, "x", queue=False)
    assert blocked.status == capacity.STATUS_CAPACITY_FULL
    assert blocked.reason == "active_sessions_full"
    assert blocked.fallback

    bounded, _ = make(max_queue=1)
    fill(bounded, 32)
    assert spawn(bounded, "q0").status == capacity.STATUS_QUEUED
    full = spawn(bounded, "q1")
    assert full.status == capacity.STATUS_CAPACITY_FULL
    assert full.reason == "queue_full"


def test_verification_never_returns_false_verified():
    g, _ = make(
        active_sessions=4,
        decode_slots=16,
        context_limit=512_000,
        control_reserve=0,
        verify_reserve=4,
        lead_reserve=0,
    )
    fill(g, 4, role="verifier", prefix="v")
    assert g.active_count == 4
    result = g.request_verification("v5")
    assert result.status == capacity.STATUS_VERIFICATION_WAIT
    assert result.fallback == capacity.VERIFICATION_FALLBACK
    assert result.detail["attempt"]["status"] == capacity.STATUS_CAPACITY_FULL

    draining, _ = make()
    spawn(draining, "w0")
    draining.request_profile_switch("breadth")
    assert draining.verification_available() is False
    assert draining.request_verification("v").status == capacity.STATUS_VERIFICATION_WAIT


# --------------------------------------------------------------------------- #
# Deadlock detection
# --------------------------------------------------------------------------- #


def test_wait_for_cycle_is_resolved_by_parking_helpers():
    g, _ = make()
    fill(g, 2, prefix="w")
    fill(g, 2, role="helper", prefix="h")
    g.add_wait("w0", "h0", kind="helper")
    g.add_wait("h0", "w1")
    g.add_wait("w1", "h1", kind="helper")
    g.add_wait("h1", "w0")

    report = g.detect_deadlock()
    assert report is not None and report["kind"] == "cycle"
    assert set(report["cycle"][:-1]) == {"w0", "w1", "h0", "h1"}

    resolved = g.resolve_deadlock()
    assert resolved.status == capacity.STATUS_RESOLVED
    assert sorted(resolved.detail["parked"]) == ["h0", "h1"]
    assert g.state_of("h0") == capacity.PARKED
    assert g.state_of("h1") == capacity.PARKED


def test_cycle_with_nothing_parkable_returns_typed_deadlock():
    g, _ = make(active_sessions=8, decode_slots=8)
    fill(g, 8)
    for i in range(8):
        g.mark_safe_point(f"w{i}", False)
    g.add_wait("w0", "w1")
    g.add_wait("w1", "w0")

    assert g.detect_deadlock()["kind"] == "cycle"
    result = g.resolve_deadlock()
    assert result.status == capacity.STATUS_DEADLOCK
    assert result.fallback == capacity.DEADLOCK_FALLBACK
    assert g.snapshot()["deadlocks"] == 1


def test_starved_control_wait_is_typed_capacity_deadlock():
    g, clock = make(
        active_sessions=8,
        decode_slots=8,
        control_reserve=2,
        verify_reserve=1,
        lead_reserve=1,
        control_wait_threshold_s=5,
    )
    fill(g, 2, role="coordinator", prefix="c")
    fill(g, 1, role="verifier", prefix="v")
    fill(g, 5, role="lead", prefix="l")
    assert g.active_count == 8
    for i in range(5):
        g.mark_safe_point(f"l{i}", False)
    g.add_wait("c0", "l0")
    g.add_wait("l0", "c0")

    third = spawn(g, "c2", role="chief_of_staff")
    assert third.status == capacity.STATUS_QUEUED
    clock.advance(6)
    report = g.detect_deadlock()
    assert report is not None
    assert report["kind"] in ("control_wait", "cycle")

    result = g.resolve_deadlock()
    # The cycle is unbreakable (controls/leads are not parkable); the typed
    # result must never claim success or a false verified close.
    assert result.status == capacity.STATUS_DEADLOCK
    assert "park" in result.fallback.lower()


# --------------------------------------------------------------------------- #
# No role cap, scale and thread safety
# --------------------------------------------------------------------------- #


def test_200_role_definitions_queue_against_32_active_slots():
    g, _ = make()
    roles = [f"role_{i:03d}" for i in range(200)]
    assert g.define_roles(roles) >= 200
    assert g.role_count >= 200

    results = [
        g.spawn(capacity.SpawnRequest(agent_id=f"a{i}", role=roles[i], context_budget=50_000))
        for i in range(200)
    ]
    granted = [r for r in results if r.status == capacity.STATUS_GRANTED]
    queued = [r for r in results if r.status == capacity.STATUS_QUEUED]
    assert len(granted) == 32
    assert len(queued) == 168
    assert not [r for r in results if r.status in (capacity.STATUS_CAPACITY_FULL, capacity.STATUS_FALLBACK)]
    assert sorted(r.position for r in queued) == list(range(1, 169))
    assert g.snapshot()["queued"] == 168


def test_role_definitions_are_not_capped():
    g, _ = make()
    assert g.define_roles([f"custom_{i}" for i in range(500)]) >= 500
    assert g.role_count >= 500
    assert g.class_for_role("custom_499") == capacity.WORKER


def test_100_active_slots_do_not_let_workers_monopolize():
    g, _ = make(active_sessions=100, decode_slots=16, context_limit=512_000)
    assert all(r.status == capacity.STATUS_GRANTED for r in fill(g, 100))
    assert g.active_count == 100
    assert g.snapshot()["latency_class"] == capacity.LATENCY_DEGRADED

    for agent, role in (("c", "coordinator"), ("l", "lead"), ("v", "verifier")):
        result = spawn(g, agent, role=role)
        assert result.status == capacity.STATUS_GRANTED
        assert result.position == 0
    assert g.active_count == 100


def test_snapshot_contract():
    g, _ = make()
    spawn(g, "w0")
    snap = g.snapshot()
    for key in (
        "profile",
        "active",
        "active_sessions",
        "decode_slots",
        "context_limit",
        "tps_class",
        "parked",
        "queued",
        "retired",
        "used_by_class",
        "queued_by_class",
        "queued_by_context",
        "preemptions",
        "wait_p95",
        "reservations",
        "latency_class",
        "draining",
        "pending_profile",
    ):
        assert key in snap
    assert isinstance(snap["wait_p95"], float)
    assert snap["active"] == 1
    assert snap["total"] == 1
    assert snap["reservations"] == {"control": 5, "verify": 4, "lead": 4, "elastic": 19}


def test_concurrent_spawns_never_exceed_active_sessions():
    g, _ = make()
    results: list[capacity.CapacityResult] = []
    guard = threading.Lock()

    def worker(index: int) -> None:
        local = [spawn(g, f"t{index}_{i}") for i in range(25)]
        with guard:
            results.extend(local)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(results) == 200
    assert sum(1 for r in results if r.status == capacity.STATUS_GRANTED) == 32
    assert sum(1 for r in results if r.status == capacity.STATUS_QUEUED) == 168
    assert g.active_count == 32
    assert g.queued_count == 168
    assert len({p["agent_id"] for p in g.pending_requests()}) == 168
