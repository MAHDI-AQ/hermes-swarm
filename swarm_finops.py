"""Empirical per-role, per-model FinOps aggregation and speedup math derived strictly from swarm.db."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any


def compute_finops_summary(
    packets: Sequence[Mapping[str, Any]],
    child_rows: Sequence[Mapping[str, Any]],
    *,
    historical_cost_per_packet: float = 0.0,
    telemetry_rows: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute empirical token, cost, cache-savings, and wall-clock speedup metrics.

    Zero hardcoded provider price tables are used; costs reflect exact values reported
    by Hermes ApiReceived telemetry stored in swarm.db.
    """
    by_role: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"packets": 0, "prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0, "duration_ms": 0}
    )
    by_model: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"calls": 0, "prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0}
    )

    total_pkt_duration_ms = 0
    intervals: list[tuple[float, float]] = []
    for pkt in packets:
        role = str(pkt.get("role") or "worker")
        dur = max(0, int(pkt.get("duration_ms") or 0))
        start = float(pkt.get("started_at") or 0.0)
        end = float(pkt.get("finished_at") or 0.0)
        if dur <= 0 and start > 0 and end >= start:
            dur = int(round((end - start) * 1000.0))
        by_role[role]["packets"] += 1
        by_role[role]["duration_ms"] += dur
        total_pkt_duration_ms += dur
        if start > 0 and end >= start:
            intervals.append((start, end))

    source_rows = telemetry_rows if telemetry_rows is not None else child_rows
    total_prompt = 0
    total_cached = 0
    total_completion = 0
    total_cost = 0.0
    for row in source_rows:
        role = str(row.get("role") or "worker")
        model = str(row.get("model") or "unknown")
        p_tok = max(0, int(row.get("prompt_tokens") or 0))
        c_tok = max(0, int(row.get("cached_tokens") or 0))
        o_tok = max(0, int(row.get("completion_tokens") or 0))
        cost = float(row.get("cost_usd") or 0.0)
        by_role[role]["prompt_tokens"] += p_tok
        by_role[role]["cached_tokens"] += c_tok
        by_role[role]["completion_tokens"] += o_tok
        by_role[role]["cost_usd"] = round(by_role[role]["cost_usd"] + cost, 6)
        by_model[model]["calls"] += 1
        by_model[model]["prompt_tokens"] += p_tok
        by_model[model]["cached_tokens"] += c_tok
        by_model[model]["completion_tokens"] += o_tok
        by_model[model]["cost_usd"] = round(by_model[model]["cost_usd"] + cost, 6)
        total_prompt += p_tok
        total_cached += c_tok
        total_completion += o_tok
        total_cost += cost

    # Union active wall-clock span across overlapping parallel intervals.
    wall_clock_ms = 0
    if intervals:
        intervals.sort()
        cur_s, cur_e = intervals[0]
        total_s = 0.0
        for s, e in intervals[1:]:
            if s <= cur_e:
                cur_e = max(cur_e, e)
            else:
                total_s += cur_e - cur_s
                cur_s, cur_e = s, e
        total_s += cur_e - cur_s
        wall_clock_ms = int(round(total_s * 1000.0))

    speedup = (
        round(total_pkt_duration_ms / wall_clock_ms, 2)
        if wall_clock_ms > 0 and total_pkt_duration_ms > 0
        else 1.0
    )
    cache_hit_pct = round((total_cached / total_prompt) * 100.0, 2) if total_prompt > 0 else 0.0
    est_remaining = sum(1 for p in packets if str(p.get("status") or "") in {"queued", "dispatched", "running"})
    estimated_remaining_cost = round(est_remaining * max(0.0, float(historical_cost_per_packet)), 6)

    return {
        "prompt_tokens": total_prompt,
        "cached_tokens": total_cached,
        "completion_tokens": total_completion,
        "total_cost_usd": round(total_cost, 6),
        "cache_hit_pct": cache_hit_pct,
        "total_packet_duration_ms": total_pkt_duration_ms,
        "wall_clock_ms": wall_clock_ms,
        "speedup_factor": speedup,
        "historical_cost_per_packet_usd": round(max(0.0, float(historical_cost_per_packet)), 6),
        "estimated_remaining_cost_usd": estimated_remaining_cost,
        "by_role": dict(by_role),
        "by_model": dict(by_model),
    }
