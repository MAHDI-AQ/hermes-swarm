"""Proportional swarm scaling topologies, anti-recursion guards, and packet budgets."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

FLAT_MAX_M = 12
ELASTIC_MIN_PYRAMID_PACKETS = 5
MIN_PACKET_TIMEOUT_S = 10

TopologyMode = Literal["flat", "pyramid", "elastic"]


@dataclass(frozen=True, slots=True)
class ScalingPlan:
    """Computed scaling topology and execution envelope for a swarm run."""

    mode: TopologyMode
    max_concurrent_children: int
    effective_concurrency: int
    requested_packets: int
    effective_packets: int
    tier_count: int
    lead_count: int
    workers_per_lead: int
    wave_width: int
    batch_waves: int
    current_depth: int
    max_swarm_depth: int
    max_total_packets_per_run: int
    packet_timeout_s: int
    clipped_by_circuit_breaker: bool
    coordinator_budget_directive: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "max_concurrent_children": self.max_concurrent_children,
            "effective_concurrency": self.effective_concurrency,
            "requested_packets": self.requested_packets,
            "effective_packets": self.effective_packets,
            "tier_count": self.tier_count,
            "lead_count": self.lead_count,
            "workers_per_lead": self.workers_per_lead,
            "wave_width": self.wave_width,
            "batch_waves": self.batch_waves,
            "current_depth": self.current_depth,
            "max_swarm_depth": self.max_swarm_depth,
            "max_total_packets_per_run": self.max_total_packets_per_run,
            "packet_timeout_s": self.packet_timeout_s,
            "clipped_by_circuit_breaker": self.clipped_by_circuit_breaker,
            "coordinator_budget_directive": self.coordinator_budget_directive,
        }


def check_depth_guard(current_depth: int, max_swarm_depth: int) -> tuple[bool, str]:
    """Prevent recursive sub-swarm explosions beyond max_swarm_depth."""
    depth = max(0, int(current_depth))
    limit = max(1, int(max_swarm_depth))
    if depth >= limit:
        return (
            False,
            f"Swarm depth limit reached (depth={depth} >= max_swarm_depth={limit}); "
            "execute the task directly instead of spawning nested sub-swarms.",
        )
    return True, f"depth {depth}/{limit} permitted"


def check_packet_budget(
    existing_packets: int,
    new_packets: int,
    max_total_packets_per_run: int,
) -> tuple[bool, int, str]:
    """Enforce the per-run packet circuit breaker."""
    existing = max(0, int(existing_packets))
    incoming = max(0, int(new_packets))
    ceiling = max(1, int(max_total_packets_per_run))
    remaining = max(0, ceiling - existing)
    if existing + incoming > ceiling:
        return (
            False,
            remaining,
            f"Packet circuit breaker triggered: requested {incoming} additional packet(s) with "
            f"{existing} already recorded exceeds max_total_packets_per_run={ceiling} "
            f"(remaining={remaining}).",
        )
    return True, remaining - incoming, f"within budget ({existing + incoming}/{ceiling})"


def compute_packet_timeout(packet_timeout_s: int, requested_timeout_s: int | None = None) -> int:
    """Compute a bounded per-packet timeout budget in seconds."""
    ceiling = max(MIN_PACKET_TIMEOUT_S, int(packet_timeout_s))
    if requested_timeout_s is None:
        return ceiling
    requested = int(requested_timeout_s)
    if requested < MIN_PACKET_TIMEOUT_S:
        return MIN_PACKET_TIMEOUT_S
    return min(requested, ceiling)


def _plan_shape_text(packet_kinds: Sequence[str]) -> str:
    """Render the actual plan composition (e.g. '5 work + 1 verifier') deterministically."""
    counts: dict[str, int] = {}
    for kind in packet_kinds:
        normalized = str(kind or "").strip().lower() or "work"
        counts[normalized] = counts.get(normalized, 0) + 1
    known_order = ["work", "verifier", "refinery"]
    parts = [f"{counts[k]} {k}" for k in known_order if counts.get(k)]
    parts += [
        f"{counts[k]} {k}"
        for k in sorted(counts)
        if k not in known_order and counts.get(k)
    ]
    return " + ".join(parts) if parts else "0 packet(s)"


def build_coordinator_budget_directive(
    *,
    mode: TopologyMode,
    max_concurrent_children: int,
    effective_concurrency: int,
    effective_packets: int,
    tier_count: int,
    lead_count: int,
    workers_per_lead: int,
    wave_width: int,
    batch_waves: int,
    current_depth: int,
    max_swarm_depth: int,
    max_total_packets_per_run: int,
    packet_timeout_s: int,
    packet_kinds: Sequence[str] | None = None,
    plan_wave_count: int | None = None,
) -> str:
    """Generate an explicit, compact coordinator budget directive for user-tail context.

    When ``packet_kinds`` is provided, the topology text is derived from the ACTUAL
    normalized plan (composition + DAG wave count) and the M-derived shape is only
    reported as a labeled capacity envelope, so the directive can never contradict
    the plan the run actually builds.
    """
    envelope = ""
    if packet_kinds is not None:
        shape = f"{mode} plan: {_plan_shape_text(packet_kinds)}"
        waves = max(1, int(plan_wave_count)) if plan_wave_count is not None else batch_waves
        if mode == "pyramid":
            envelope = (
                f"; capacity envelope {lead_count} @lead(s) x up to "
                f"{workers_per_lead} @worker(s)"
            )
    elif mode == "pyramid":
        shape = (
            f"pyramid (2-tier: @coordinator -> {lead_count} @lead(s) x up to "
            f"{workers_per_lead} @worker(s))"
        )
        waves = batch_waves
    elif mode == "elastic":
        shape = f"elastic (1-tier direct dispatch scaled for {effective_packets} packet(s))"
        waves = batch_waves
    else:
        shape = f"flat (1-tier parallel dispatch, wave_width={wave_width})"
        waves = batch_waves
    return (
        f"Swarm budget directive: topology={shape}{envelope}; concurrency={effective_concurrency}/"
        f"{max_concurrent_children} (M); packets={effective_packets}/{max_total_packets_per_run} "
        f"across {waves} wave(s); depth={current_depth}/{max_swarm_depth}; "
        f"packet_timeout={packet_timeout_s}s. Do not exceed M active children or max_swarm_depth."
    )


def compute_scaling_plan(
    *,
    max_concurrent_children: int,
    requested_packets: int,
    max_swarm_depth: int = 2,
    current_depth: int = 0,
    max_total_packets_per_run: int = 64,
    packet_timeout_s: int = 600,
    adaptive_concurrency: int | None = None,
    force_pyramid: bool = False,
    packet_kinds: Sequence[str] | None = None,
    plan_wave_count: int | None = None,
) -> ScalingPlan:
    """Compute flat (M <= 12) vs proportional pyramid (M > 12) topology for a run."""
    m = max(1, int(max_concurrent_children))
    eff_conc = m if adaptive_concurrency is None else max(1, min(m, int(adaptive_concurrency)))
    ceiling = max(1, int(max_total_packets_per_run))
    req = max(1, int(requested_packets))
    clipped = req > ceiling
    eff_packets = min(req, ceiling)
    depth = max(0, int(current_depth))
    max_depth = max(1, int(max_swarm_depth))
    timeout_s = compute_packet_timeout(packet_timeout_s)

    # Anti-recursion: if we are one level below max_swarm_depth (cannot add a lead tier),
    # force 1-tier flat dispatch so leads never violate max_swarm_depth.
    can_add_lead_tier = (depth + 1) < max_depth

    use_pyramid = (
        can_add_lead_tier
        and eff_conc > FLAT_MAX_M
        and (force_pyramid or eff_packets >= ELASTIC_MIN_PYRAMID_PACKETS)
    )

    if use_pyramid:
        mode: TopologyMode = "pyramid"
        tier_count = 2
        target_span = max(4, min(6, int(round(math.sqrt(eff_conc)))))
        max_leads = max(2, eff_conc // 4)
        desired_leads = math.ceil(min(eff_packets, eff_conc) / (target_span + 1))
        lead_count = max(2, min(max_leads, desired_leads))
        worker_slots = max(lead_count, eff_conc - lead_count)
        workers_per_lead = max(1, worker_slots // lead_count)
        wave_width = max(1, min(eff_packets, lead_count * workers_per_lead))
    elif eff_conc > FLAT_MAX_M and eff_packets < ELASTIC_MIN_PYRAMID_PACKETS:
        mode = "elastic"
        tier_count = 1
        lead_count = 0
        workers_per_lead = 0
        wave_width = max(1, min(eff_packets, eff_conc))
    elif adaptive_concurrency is not None and eff_conc < m:
        mode = "elastic"
        tier_count = 1
        lead_count = 0
        workers_per_lead = 0
        wave_width = max(1, min(eff_packets, eff_conc))
    else:
        mode = "flat"
        tier_count = 1
        lead_count = 0
        workers_per_lead = 0
        wave_width = max(1, min(eff_packets, eff_conc))

    batch_waves = max(1, math.ceil(eff_packets / wave_width))
    directive = build_coordinator_budget_directive(
        mode=mode,
        max_concurrent_children=m,
        effective_concurrency=eff_conc,
        effective_packets=eff_packets,
        tier_count=tier_count,
        lead_count=lead_count,
        workers_per_lead=workers_per_lead,
        wave_width=wave_width,
        batch_waves=batch_waves,
        current_depth=depth,
        max_swarm_depth=max_depth,
        max_total_packets_per_run=ceiling,
        packet_timeout_s=timeout_s,
        packet_kinds=packet_kinds,
        plan_wave_count=plan_wave_count,
    )
    return ScalingPlan(
        mode=mode,
        max_concurrent_children=m,
        effective_concurrency=eff_conc,
        requested_packets=req,
        effective_packets=eff_packets,
        tier_count=tier_count,
        lead_count=lead_count,
        workers_per_lead=workers_per_lead,
        wave_width=wave_width,
        batch_waves=batch_waves,
        current_depth=depth,
        max_swarm_depth=max_depth,
        max_total_packets_per_run=ceiling,
        packet_timeout_s=timeout_s,
        clipped_by_circuit_breaker=clipped,
        coordinator_budget_directive=directive,
    )
