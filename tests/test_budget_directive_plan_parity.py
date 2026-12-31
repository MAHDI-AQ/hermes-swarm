"""Budget directive must describe the ACTUAL plan shape, never contradict it.

Stress friction #9: at M=30 the directive printed the M-derived capacity shape
("2 @lead(s) x up to 14 @worker(s)") while the real plan was 5 work + 1 verifier.
The directive text must derive from the same packet plan the run actually builds.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from hermes_sdk.testing import FakeServices, TestHost

from hermes_swarm import plugin, swarm_scaling


class _StubBackends:
    def __init__(self, *, sec: dict[str, Any] | None = None) -> None:
        self._sec = sec or {}

    def list(self, family: str):
        return ()

    def selected(self, family: str) -> str:
        return "default"

    def config(self, name: str, *, family: str = "delegation"):
        raise ValueError("not owned")

    def section(self, family: str):
        return self._sec


def test_budget_directive_plan_parity_flat_small_m() -> None:
    # M=8 flat run whose actual plan is 2 work + 1 verifier spanning 2 DAG waves.
    plan = swarm_scaling.compute_scaling_plan(
        max_concurrent_children=8,
        requested_packets=3,
        packet_kinds=["work", "work", "verifier"],
        plan_wave_count=2,
    )
    directive = plan.coordinator_budget_directive
    assert plan.mode == "flat"
    assert "2 work + 1 verifier" in directive
    # Actual DAG wave count must win over the capacity wave estimate (1).
    assert "across 2 wave(s)" in directive


def test_budget_directive_plan_parity_pyramid_above_flat_cap() -> None:
    # M=20 (> FLAT_MAX_M) pyramid run; directive must state the real composition.
    plan = swarm_scaling.compute_scaling_plan(
        max_concurrent_children=20,
        requested_packets=6,
        packet_kinds=["work"] * 5 + ["verifier"],
        plan_wave_count=2,
    )
    assert plan.mode == "pyramid"
    directive = plan.coordinator_budget_directive
    assert "5 work + 1 verifier" in directive
    assert "across 2 wave(s)" in directive


def test_budget_directive_plan_parity_m30_stress_shape() -> None:
    # Exact stress repro: M=30, plan = 5 work + 1 verifier (verifier depends on
    # all builders => 2 waves). The capacity shape must never stand as the plan.
    plan = swarm_scaling.compute_scaling_plan(
        max_concurrent_children=30,
        requested_packets=6,
        packet_kinds=["work"] * 5 + ["verifier"],
        plan_wave_count=2,
    )
    directive = plan.coordinator_budget_directive
    assert "5 work + 1 verifier" in directive
    assert "across 2 wave(s)" in directive
    # Capacity math is demoted to an explicitly labeled envelope, not the plan.
    assert "capacity envelope 2 @lead(s) x up to 14 @worker(s)" in directive


def test_budget_directive_without_plan_shape_keeps_legacy_capacity_text() -> None:
    # Back-compat: direct callers that do not pass a plan keep the old text.
    plan = swarm_scaling.compute_scaling_plan(
        max_concurrent_children=36,
        requested_packets=36,
        max_swarm_depth=2,
        current_depth=0,
        max_total_packets_per_run=64,
    )
    assert "6 @lead(s) x up to 5 @worker(s)" in plan.coordinator_budget_directive


def test_swarm_plan_directive_matches_normalized_packet_plan(tmp_path: Path) -> None:
    # End-to-end wiring: swarm_plan must feed the normalized packet kinds and
    # DAG wave count into the directive so tool output can never contradict the plan.
    services = FakeServices(
        session_id="sess-plan-parity",
        cwd=tmp_path,
        backends=_StubBackends(sec={"max_concurrent_children": 30}),
        settings={"packet_timeout_s": 600},
    )
    packets = [
        {"worker_id": f"w{i}", "role": "worker", "goal": f"Build page {i}", "owned_paths": [f"page{i}.html"]}
        for i in range(1, 6)
    ]
    packets.append(
        {
            "worker_id": "v1",
            "role": "verifier",
            "goal": "Verify all pages",
            "depends_on": [f"w{i}" for i in range(1, 6)],
        }
    )
    with TestHost(plugin, services=services) as host:
        result = host.call_tool(
            "swarm_plan",
            {"goal": "Plan parity check", "workspace_root": str(tmp_path), "packets": packets},
        )
        directive = result["budget_directive"]
        assert "5 work + 1 verifier" in directive
        assert "across 2 wave(s)" in directive
        assert "capacity envelope" in directive
    services.dispose()
