"""Row 40 — Wave 28.19 Radix 3-strata cross-agent prefix sharing.

Sixteen heterogeneous lanes (coder, verifier, architect, documenter, ...) compile their real work
packets against one live project scope. The scenario asserts:

* Stratum 0 (canonical 9 hive_* tool schemas + base system) is byte-identical for every seat and
  matches the shared schema digest;
* Stratum 1 (PINNED, NORTH_STAR, shared workspace context pack) is identical across agents and
  volatile-free: UUIDs and timestamps planted in PINNED are scrubbed, while blinded judges still
  withhold the shared pack;
* Stratum 2 (seat/objective/COMPASS/Cache-Affinity) sits at the tail, differs per agent, and keeps
  objectives out of the shared prefix;
* 16 agents share >= 90% byte-identical prefix chars and report ``cross_agent_prefix_share_pct``
  plus positive ``prefill_tokens_saved`` in both radix stats and room telemetry;
* the sticky scope-level cache-affinity hint is forwarded only to providers that accept it and only
  when the child builder declares the parameter.
"""

from __future__ import annotations

import json

from _kit import load

from ..harness import bus, git, write_text
from .base import Case, Scenario, as_json

loop_driver = load("loop_driver")
radix = load("_runner.packets.radix")
shared_context = load("_runner.shared_context")
schemas = load("schemas")
telemetry_shared = load("_board.telemetry_shared")
hermes_bridge = load("_runner.hermes_bridge")

#: 16 heterogeneous seats that share the work packet prefix. Blinded review seats
#: (breaker/critic/security/warden) deliberately withhold the shared workspace pack, so
#: they are proven separately below and do not dilute the 16-agent prefix measurement.
ROLES_16 = (
    "coder", "verifier", "architect", "debugger", "researcher", "documenter",
    "designer", "perf", "devops", "planner", "analyst", "editor",
    "auditor", "synthesizer", "strategist", "librarian",
)
VOLATILE_UUID = "123e4567-e89b-12d3-a456-426614174000"
VOLATILE_TS = "2026-12-16T23:59:59Z"


def _settle(room, case: Case) -> None:
    with room.conn:
        for step in room.step_rows():
            role = str(step.get("role_profile") or "").lower()
            if role in ("coordinator", "verifier"):
                continue
            if str(step.get("status") or "") != "done":
                room.conn.execute(
                    "UPDATE steps SET status='done' WHERE scope_id=? AND step_id=?",
                    (room.scope_id, step["step_id"]),
                )
    room.conn.commit()
    verifier = next(
        (
            s
            for s in room.step_rows()
            if str(s.get("role_profile") or "").lower() == "verifier"
            and str(s.get("status") or "") != "done"
        ),
        None,
    )
    if verifier:
        room.lane(str(verifier["name"]), role="verifier")
        passed = room.submit(
            str(verifier["name"]),
            verdict="PASS",
            target="coder-1",
            summary="Radix 3-strata prefix sharing verified across 16 heterogeneous agents",
            evidence=["README.md"],
        )
        case.check("verifier_verdict_recorded", bool(passed.get("ok")), as_json(passed)[:300])


def _slice_between(text: str, start_marker: str, end_marker: str) -> str:
    a = text.find(start_marker)
    if a < 0:
        return ""
    b = text.find(end_marker, a + len(start_marker))
    return text[a:] if b < 0 else text[a:b]


def _make_project(room) -> None:
    for i in range(12):
        write_text(room.project, f"src/mod{i}.py", f"def handler_{i}(x):\n    return x + {i}\n")
    write_text(room.project, "README.md", "# Demo\n\nCall handler_0.\n")
    write_text(room.project, ".swarm/PINNED.md", "# PINNED\n- never break the public API\n")
    write_text(room.project, ".swarm/brain/NORTH_STAR.md", "# North Star\n- ship safe token rotation with tests\n")


def run(room, case: Case) -> None:
    _make_project(room)
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")
    room.launch("Ship secure auth over 16 lanes", paths=["README.md"], profile="P5")
    conn = room.conn

    # Plant volatile tokens in the shared docs: Stratum 1 must scrub them.
    write_text(
        room.project,
        ".swarm/PINNED.md",
        f"# PINNED\n- owner {VOLATILE_UUID} updated {VOLATILE_TS}\n- never break the public API\n",
    )

    scope_id = "sc2819-40"
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session="primary",
        tier="B",
        vision_anchor={
            "goal": "Ship secure auth",
            "constraints": "stay inside owned paths",
            "acceptance": "all checks pass",
        },
        scope_id=scope_id,
        loop_spec={
            "domain_profile": "software",
            "project_root": str(room.project),
            "cwd": str(room.project),
        },
    )
    radix.reset_radix_stats()
    shared_context.clear_cache()

    step_ids: list[int] = []
    for idx, role in enumerate(ROLES_16):
        step_ids.append(
            bus.step_create(
                conn,
                scope_id,
                name=f"{role}-{idx}",
                role_profile=role,
                lane_key=f"{role}-{idx}",
                work_packet={
                    "objective": f"Own lane {idx}: implement slice {idx} for {role} with evidence",
                    "allowed_paths": [f"src/mod{idx % 12}.py"],
                    "project_root": str(room.project),
                },
            )
        )
    # All 16 teammates exist (concurrent) before any packet compiles, so every agent sees the
    # same scope-level target-path union and the shared pack stays byte-identical.
    texts = [loop_driver.compile_work_packet(conn, scope_id, step_id) for step_id in step_ids]

    # ── Stratum 0: canonical schema + base system byte-identical ─────────────
    schema_json = radix.canonical_tool_schema_json()
    expected_schema = json.dumps(
        list(schemas.PUBLIC_SCHEMAS), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    tools_named = {s["name"] for s in json.loads(schema_json)}
    case.check("canonical_schema_has_nine_hive_tools", len(tools_named) == 9 and tools_named == {s["name"] for s in schemas.PUBLIC_SCHEMAS}, as_json(sorted(tools_named)))
    case.check("canonical_schema_is_deterministic", schema_json == expected_schema and radix.canonical_tool_schema_digest() == schemas.canonical_tool_schema_digest(), "sorted compact json digest")
    s0 = radix.stratum0_block(include_schemas=True)
    case.extras["stratum0_chars"] = len(s0)
    case.check("stratum0_shared_by_all_16_agents", len({t[: len(s0)] for t in texts}) == 1 and all(t.startswith(s0) for t in texts), f"{len(s0)} chars")
    case.check("stratum0_has_marker_and_schema_block", all(t.startswith(radix.RADIX_STRATUM0_MARKER) and "Canonical hive_* tool schemas" in t for t in texts), radix.RADIX_STRATUM0_MARKER)
    case.check("base_system_block_is_stable", radix.base_system_block() == radix.BASE_SYSTEM_BLOCK, "base system constant")

    # ── Stratum 1: shared pack identical and volatile-free ───────────────────
    s1_a = _slice_between(texts[0], radix.RADIX_STRATUM1_MARKER, radix.RADIX_STRATUM2_MARKER)
    s1_b = _slice_between(texts[5], radix.RADIX_STRATUM1_MARKER, radix.RADIX_STRATUM2_MARKER)
    case.check("stratum1_identical_across_agents", bool(s1_a) and s1_a == s1_b, f"{len(s1_a)} chars vs {len(s1_b)}")
    case.check("stratum1_contains_pinned_northstar_and_pack", "PINNED — Project Constitution" in s1_a and "NORTH_STAR — Shared Vision Anchor" in s1_a and shared_context.PACK_HEADING in s1_a, "shared docs present")
    case.check("stratum1_scrubs_volatile_uuid", VOLATILE_UUID not in s1_a and "[uuid-redacted]" in s1_a, "uuid scrubbed")
    case.check("stratum1_scrubs_volatile_timestamp", VOLATILE_TS not in s1_a and "[timestamp-redacted]" in s1_a, "timestamp scrubbed")

    blind_scope = "sc2819-40-blind"
    bus.scope_open(
        conn,
        root_swarm_id=blind_scope,
        owner_session="primary",
        tier="B",
        vision_anchor={"goal": "Ship secure auth", "constraints": "stay inside owned paths"},
        scope_id=blind_scope,
        loop_spec={"domain_profile": "software", "project_root": str(room.project), "cwd": str(room.project)},
    )
    blind_step = bus.step_create(
        conn,
        blind_scope,
        name="blind-breaker",
        role_profile="breaker",
        lane_key="blind-breaker",
        work_packet={
            "objective": "Adversarial audit",
            "project_root": str(room.project),
            "is_blinded": True,
        },
    )
    blind_pkt = loop_driver.compile_work_packet(conn, blind_scope, blind_step)
    case.check("blinded_judge_keeps_stratum0", blind_pkt.startswith(radix.RADIX_STRATUM0_MARKER), blind_pkt[:80])
    case.check("blinded_judge_withholds_shared_pack", shared_context.PACK_HEADING not in blind_pkt and "Workspace Tree" not in blind_pkt and "Shared workspace context pack withheld for blinded review." in blind_pkt, "pack withheld")
    # The extra blinded packet shares Stratum 0 and does not disturb the 16-agent agent tail proof.
    texts = texts[:16]

    # ── Stratum 2: seat/objective/COMPASS tail after shared strata ───────────
    pkt_a, pkt_b = texts[0], texts[1]
    idx0, idx1, idx2 = (
        pkt_a.find(radix.RADIX_STRATUM0_MARKER),
        pkt_a.find(radix.RADIX_STRATUM1_MARKER),
        pkt_a.find(radix.RADIX_STRATUM2_MARKER),
    )
    case.check("strata_are_ordered_markers", 0 <= idx0 < idx1 < idx2, f"{idx0} < {idx1} < {idx2}")
    tail_a = pkt_a[idx2:]
    tail_b = pkt_b[pkt_b.find(radix.RADIX_STRATUM2_MARKER):]
    case.check("agent_tails_differ", tail_a != tail_b, "distinct tails")
    case.check("tail_names_seat_objective_compass_affinity", "You are @coder-0 (coder)." in tail_a and "Assignment:\nOwn lane 0: implement slice 0 for coder with evidence" in tail_a and "COMPASS" in tail_a and "Cache-Affinity:" in tail_a, tail_a[:300])
    prefix_a = pkt_a[:idx2]
    case.check("objective_and_seat_absent_from_shared_prefix", "Own lane 0:" not in prefix_a and "You are @coder-0" not in prefix_a, "prefix clean")
    key_a = radix.extract_cache_affinity(pkt_a)
    key_b = radix.extract_cache_affinity(pkt_b)
    case.check("sticky_affinity_key_shared_across_agents", bool(key_a) and key_a == key_b and key_a == radix.cache_affinity_key(scope_id, scope_id), str(key_a))

    # ── 16 heterogeneous agents share >= 90% byte-identical prefix ───────────
    case.check("sixteen_distinct_agent_packets", len(texts) == 16 and len(set(texts)) == 16, f"{len(set(texts))} distinct")
    share = radix.shared_prefix_share_pct(texts)
    lcp = radix.longest_common_prefix_len(texts)
    stats = radix.scope_prefix_stats(scope_id)
    case.extras["radix"] = {
        "share_pct": round(float(share), 2),
        "lcp_chars": lcp,
        "stats": stats,
    }
    case.check("prefix_share_at_least_90_pct", share >= 90.0, f"{share:.2f}%")
    case.check("longest_common_prefix_at_least_90_pct", lcp >= int(0.90 * min(len(t) for t in texts)), f"{lcp} chars")
    case.check("scope_stats_report_16_agents", int(stats.get("agents") or 0) == 16, as_json(stats)[:300])
    case.check("scope_stats_prefix_share_and_tokens_saved", float(stats.get("cross_agent_prefix_share_pct") or 0.0) >= 90.0 and float(stats.get("prefill_tokens_saved") or 0.0) > 0.0, as_json(stats)[:300])

    # ── telemetry reports cross_agent_prefix_share_pct + prefill_tokens_saved ─
    summary = telemetry_shared._build_cache_efficiency_summary(
        {"s1": {"pure": 1000, "cached": 500, "cache_write": 0, "output": 200}},
        session_tele={"s1": {"calls": 2, "tool_calls": 1, "cost_usd": 0.1}},
        scope_ids=[scope_id],
    )
    room_tel = telemetry_shared.collect_room_telemetry(conn, None, scope_id, [scope_id], roster_rows=[])
    scope_tot = room_tel["by_scope"][scope_id]
    case.extras["telemetry"] = {
        "share": summary.get("cross_agent_prefix_share_pct"),
        "saved": summary.get("prefill_tokens_saved"),
        "radix_agents": summary.get("radix_agents"),
    }
    case.check("telemetry_prefix_share_and_saved_tokens", float(summary.get("cross_agent_prefix_share_pct") or 0.0) >= 90.0 and float(summary.get("prefill_tokens_saved") or 0.0) > 0.0, as_json(summary)[:300])
    case.check("telemetry_reports_16_radix_agents", int(summary.get("radix_agents") or 0) == 16, str(summary.get("radix_agents")))
    case.check("telemetry_cache_hit_pct_preserved", summary.get("cache_hit_pct") == 33.3, str(summary.get("cache_hit_pct")))
    case.check("room_telemetry_scope_carries_prefix_metrics", float(scope_tot.get("cross_agent_prefix_share_pct") or 0.0) >= 90.0 and float(scope_tot.get("prefill_tokens_saved") or 0.0) > 0.0, as_json(scope_tot)[:300])

    # ── sticky scope-level cache-affinity hint (provider gated) ───────────────
    case.check("affinity_key_is_sticky_and_scope_scoped", radix.cache_affinity_key("scope-a") == radix.cache_affinity_key("scope-a") and radix.cache_affinity_key("scope-a") != radix.cache_affinity_key("scope-b") and radix.cache_affinity_key("child", "scope-a") == radix.cache_affinity_key("scope-a"), "sticky key")
    case.check("provider_cache_affinity_gated", radix.provider_accepts_cache_affinity("openai") is True and radix.provider_accepts_cache_affinity("anthropic") is True and radix.provider_accepts_cache_affinity("unknown-local-route") is False, "provider gate")
    openai_hint = radix.cache_affinity_hint("scope-a", "openai", "model-x")
    anth_hint = radix.cache_affinity_hint("scope-a", "anthropic", "model-y")
    case.check("affinity_hint_shapes", openai_hint.get("prompt_cache_key") == radix.cache_affinity_key("scope-a") and openai_hint.get("sticky") is True and anth_hint.get("field") == "cache_control" and anth_hint.get("cache_control", {}).get("type") == "ephemeral" and radix.cache_affinity_hint("scope-a", "unknown-local-route") == {}, as_json(openai_hint)[:250])

    def builder_with_param(goal=None, context=None, prompt_cache_key=None):
        return None

    def builder_without_param(goal=None, context=None):
        return None

    ctx_text = f"{radix.RADIX_STRATUM0_MARKER}\n\nbody\nCache-Affinity: {key_a} (sticky scope-level; TTL 300s)"
    kw_ok = hermes_bridge._radix_launch_kwargs(context=ctx_text, provider="openai", builder_impl=builder_with_param)
    kw_unsupported = hermes_bridge._radix_launch_kwargs(context=ctx_text, provider="unknown-local-route", builder_impl=builder_with_param)
    kw_not_declared = hermes_bridge._radix_launch_kwargs(context=ctx_text, provider="openai", builder_impl=builder_without_param)
    case.check("bridge_forwards_prompt_cache_key_only_when_accepted", kw_ok.get("prompt_cache_key") == key_a and kw_unsupported == {} and "prompt_cache_key" not in kw_not_declared, as_json({"ok": kw_ok, "unknown": kw_unsupported, "undeclared": kw_not_declared})[:300])
    pref = hermes_bridge._radix_context_prefix("hello")
    case.check("radix_context_prefix_idempotent", pref.startswith(radix.RADIX_STRATUM0_MARKER) and pref.endswith("hello") and hermes_bridge._radix_context_prefix(pref) == pref, pref[:120])

    shared_context.clear_cache()
    radix.reset_radix_stats()
    _settle(room, case)


SCENARIO = Scenario(
    number=40,
    title="Radix 3-strata prefix sharing: 16 heterogeneous agents share >= 90% byte-identical prefix with zero volatile tokens",
    row="Wave 28.19 Radix 3-Strata Prefix Sharing (16 concurrent heterogeneous teammates sharing >= 90% prefix tokens, no volatile timestamps/UUIDs in Strata 0-1, cross_agent_prefix_share_pct & prefill_tokens_saved telemetry)",
    kind="git",
    run=run,
    profile="P5",
    strict_close=True,
)
