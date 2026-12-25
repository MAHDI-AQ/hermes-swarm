"""Track M2: Concurrency single source of truth (M), flat vs pyramid scaling, and anti-recursion guards."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

from hermes_swarm import plugin, swarm_config, swarm_scaling


class _StubHostSettings:
    def __init__(self, values: dict[str, Any]) -> None:
        self._values = values

    def get(self, key: str) -> Any:
        if key in self._values:
            return self._values[key]
        raise ValueError(f"Unsupported key: {key}")


class _StubBackends:
    def __init__(self, *, cfg: dict[str, Any] | None = None, sec: dict[str, Any] | None = None) -> None:
        self._cfg = cfg
        self._sec = sec

    def list(self, family: str):
        return ()

    def selected(self, family: str) -> str:
        return "default"

    def config(self, name: str, *, family: str = "delegation"):
        if self._cfg is not None:
            return self._cfg
        raise ValueError("not owned")

    def section(self, family: str):
        return self._sec or {}


def test_concurrency_resolution_single_source_priority(tmp_path: Path) -> None:
    # 1. HostSettings wins when available.
    svc_host = FakeServices(host_settings=_StubHostSettings({"delegation.max_concurrent_children": 18}))
    assert swarm_config.resolve_max_concurrent_children(svc_host.to_services()) == (18, "host_settings")
    svc_host.dispose()

    # 2. Backends config("delegation") fallback when host_settings rejects key.
    svc_bk = FakeServices(
        host_settings=_StubHostSettings({}),
        backends=_StubBackends(cfg={"max_concurrent_children": 24}),
    )
    assert swarm_config.resolve_max_concurrent_children(svc_bk.to_services()) == (
        24,
        "delegation_backend_config",
    )
    svc_bk.dispose()

    # 3. Profile config.yaml delegation.max_concurrent_children scalar fallback.
    profile_home = tmp_path / "profile"
    profile_home.mkdir()
    (profile_home / "config.yaml").write_text(
        "model:\n  default: demo\ndelegation:\n  max_concurrent_children: 16\n",
        encoding="utf-8",
    )
    svc_profile = FakeServices(
        profile_home=profile_home,
        host_settings=_StubHostSettings({}),
        backends=_StubBackends(sec={}),
    )
    assert swarm_config.resolve_max_concurrent_children(svc_profile.to_services()) == (
        16,
        "profile_config",
    )
    svc_profile.dispose()

    # 4. Default falls back to Hermes core default 10.
    svc_default = FakeServices()
    assert swarm_config.resolve_max_concurrent_children(svc_default.to_services()) == (10, "hermes_default")
    svc_default.dispose()


@pytest.mark.parametrize("m_val", [1, 4, 8, 12])
def test_flat_topology_for_m_1_to_12(m_val: int) -> None:
    plan = swarm_scaling.compute_scaling_plan(
        max_concurrent_children=m_val,
        requested_packets=m_val + 4,
        max_swarm_depth=2,
        current_depth=0,
        max_total_packets_per_run=64,
        packet_timeout_s=300,
    )
    assert plan.mode == "flat"
    assert plan.tier_count == 1
    assert plan.lead_count == 0
    assert plan.workers_per_lead == 0
    assert plan.wave_width == m_val
    assert plan.batch_waves >= 2
    assert f"/{m_val} (M)" in plan.coordinator_budget_directive
    assert "packet_timeout=300s" in plan.coordinator_budget_directive


@pytest.mark.parametrize("m_val", [13, 16, 24, 36, 64])
def test_proportional_pyramid_for_m_above_12(m_val: int) -> None:
    plan = swarm_scaling.compute_scaling_plan(
        max_concurrent_children=m_val,
        requested_packets=m_val,
        max_swarm_depth=2,
        current_depth=0,
        max_total_packets_per_run=128,
        packet_timeout_s=600,
    )
    assert plan.mode == "pyramid"
    assert plan.tier_count == 2
    assert plan.lead_count >= 2
    assert plan.workers_per_lead >= 1
    # Slot budget invariant: leads + workers never exceed M.
    assert plan.lead_count + (plan.lead_count * plan.workers_per_lead) <= m_val
    assert "@lead" in plan.coordinator_budget_directive
    assert "@worker" in plan.coordinator_budget_directive


def test_elastic_downscaling_for_small_task_under_high_m() -> None:
    plan = swarm_scaling.compute_scaling_plan(
        max_concurrent_children=32,
        requested_packets=3,
        max_swarm_depth=2,
    )
    assert plan.mode == "elastic"
    assert plan.tier_count == 1
    assert plan.lead_count == 0
    assert plan.wave_width == 3


def test_depth_guard_and_packet_circuit_breaker_in_tool(tmp_path: Path) -> None:
    services = FakeServices(
        session_id="sess-scale",
        cwd=tmp_path,
        settings={"max_swarm_depth": 2, "max_total_packets_per_run": 4, "packet_timeout_s": 120},
    )
    with TestHost(plugin, services=services) as host:
        # Depth == max_swarm_depth is rejected immediately.
        depth_err = host.call_tool(
            "swarm_plan",
            {
                "goal": "Nested sub-swarm",
                "workspace_root": str(tmp_path),
                "current_depth": 2,
                "packets": [{"worker_id": "w1", "goal": "Task 1"}],
            },
        )
        assert isinstance(depth_err, ToolError)
        assert depth_err.details["code"] == "max_swarm_depth_exceeded"

        # Exceeding max_total_packets_per_run trips packet circuit breaker.
        pkt_err = host.call_tool(
            "swarm_plan",
            {
                "goal": "Too many packets",
                "workspace_root": str(tmp_path),
                "packets": [{"worker_id": f"w{i}", "goal": f"Task {i}"} for i in range(5)],
            },
        )
        assert isinstance(pkt_err, ToolError)
        assert pkt_err.details["code"] == "packet_circuit_breaker"

        # Valid plan at depth=1 under M=24 forces flat (cannot spawn tier-2 lead at depth 2).
        plan_at_d1 = swarm_scaling.compute_scaling_plan(
            max_concurrent_children=24,
            requested_packets=16,
            max_swarm_depth=2,
            current_depth=1,
        )
        assert plan_at_d1.mode == "flat"
        assert plan_at_d1.lead_count == 0


def test_packet_timeout_clamping() -> None:
    assert swarm_scaling.compute_packet_timeout(600, None) == 600
    assert swarm_scaling.compute_packet_timeout(600, 9999) == 600
    assert swarm_scaling.compute_packet_timeout(600, 1) == 10
    assert swarm_scaling.compute_packet_timeout(600, 180) == 180


def test_profile_config_yaml_indentation_aware_reader_handles_comments_and_blanks(
    tmp_path: Path,
) -> None:
    profile_home = tmp_path / "profile-complex"
    profile_home.mkdir()
    (profile_home / "config.yaml").write_text(
        (
            "model:\n"
            "  default: demo\n"
            "\n"
            "delegation: # inline section comment\n"
            "# column-zero comment inside delegation block\n"
            "\n"
            "  backend: model_map\n"
            "  model_map:\n"
            "    max_concurrent_children: 99\n"
            "  # indented comment before target key\n"
            "  max_concurrent_children: 18 # custom ceiling\n"
            "other_section:\n"
            "  max_concurrent_children: 42\n"
        ),
        encoding="utf-8",
    )
    svc = FakeServices(
        profile_home=profile_home,
        host_settings=_StubHostSettings({}),
        backends=_StubBackends(sec={}),
    )
    assert swarm_config.resolve_max_concurrent_children(svc.to_services()) == (
        18,
        "profile_config",
    )
    svc.dispose()

    # Does not bleed into subsequent top-level sections when delegation omits the key.
    profile_other = tmp_path / "profile-other"
    profile_other.mkdir()
    (profile_other / "config.yaml").write_text(
        "delegation:\n  backend: default\nother:\n  max_concurrent_children: 33\n",
        encoding="utf-8",
    )
    svc2 = FakeServices(
        profile_home=profile_other,
        host_settings=_StubHostSettings({}),
        backends=_StubBackends(sec={}),
    )
    assert swarm_config.resolve_max_concurrent_children(svc2.to_services()) == (
        10,
        "hermes_default",
    )
    svc2.dispose()

    # Inline flow mapping works as well.
    profile_inline = tmp_path / "profile-inline"
    profile_inline.mkdir()
    (profile_inline / "config.yaml").write_text(
        "delegation: {max_concurrent_children: 14}\n",
        encoding="utf-8",
    )
    svc3 = FakeServices(
        profile_home=profile_inline,
        host_settings=_StubHostSettings({}),
        backends=_StubBackends(sec={}),
    )
    assert swarm_config.resolve_max_concurrent_children(svc3.to_services()) == (
        14,
        "profile_config",
    )
    svc3.dispose()
