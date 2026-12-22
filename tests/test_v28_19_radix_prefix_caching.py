"""Wave 28.19 — Radix 3-strata cross-agent prefix caching.

Hermetic tests: throwaway ``HERMES_HOME`` / SQLite bus, zero LLM/network calls.

| behaviour | test |
|---|---|
| Stratum 0 canonical schema + base system is byte-identical for every seat | ``test_stratum0_canonical_schema_and_base_are_byte_identical`` |
| Stratum 1 PINNED/NORTH_STAR/Turn-0 pack identical and free of timestamps/UUIDs | ``test_stratum1_shared_pack_identical_and_volatile_free`` |
| Stratum 2 seat/objective/COMPASS sits at the tail after shared strata | ``test_stratum2_agent_tail_after_shared_strata`` |
| 16 heterogeneous agents share >= 90% prefix chars | ``test_sixteen_heterogeneous_agents_share_90_pct_prefix`` |
| sticky scope-level cache-affinity hint only where provider accepts | ``test_sticky_scope_cache_affinity_hint_provider_gated`` |
| wake_steer prefers warm teammates inside the cache TTL | ``test_wake_steer_prefers_warm_teammates_before_cache_ttl`` |
| telemetry reports cross_agent_prefix_share_pct and prefill_tokens_saved | ``test_telemetry_reports_cross_agent_prefix_share_and_prefill_saved`` |
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from _kit import load

bus = load("bus")
loop_driver = load("loop_driver")
schemas = load("schemas")
radix = load("_runner.packets.radix")
shared_context = load("_runner.shared_context")
work_packet_mod = load("_runner.work_packet")
hermes_bridge = load("_runner.hermes_bridge")
wake_steer = load("_runner.wake_steer")
telemetry_shared = load("_board.telemetry_shared")

ROLES_16 = (
    "coder", "verifier", "architect", "debugger", "researcher", "documenter",
    "designer", "security", "perf", "devops", "planner", "analyst",
    "critic", "auditor", "synthesizer", "strategist",
)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(tmp_path / "plugin-data"))
    db = bus.db_path()
    conn = bus.connect(db)
    radix.reset_radix_stats()
    shared_context.clear_cache()
    yield {"tmp": tmp_path, "db": db, "conn": conn}
    radix.reset_radix_stats()
    shared_context.clear_cache()
    bus.close_pooled(db)


def _make_project(tmp: Path, name: str = "proj") -> Path:
    proj = tmp / name
    (proj / "src").mkdir(parents=True, exist_ok=True)
    (proj / ".swarm" / "brain").mkdir(parents=True, exist_ok=True)
    for i in range(12):
        (proj / "src" / f"mod{i}.py").write_text(
            f"def handler_{i}(x):\n    return x + {i}\n", encoding="utf-8"
        )
    (proj / "README.md").write_text("# Demo\n\nCall handler_0.\n", encoding="utf-8")
    (proj / ".swarm" / "PINNED.md").write_text(
        "# PINNED\n- never break the public API\n", encoding="utf-8"
    )
    (proj / ".swarm" / "brain" / "NORTH_STAR.md").write_text(
        "# North Star\n- ship safe token rotation with tests\n", encoding="utf-8"
    )
    return proj


def _open_scope(env, scope_id: str, proj: Path | None = None, *, domain_profile: str = "software") -> str:
    conn = env["conn"]
    loop_spec: dict = {"domain_profile": domain_profile}
    if proj is not None:
        loop_spec["project_root"] = str(proj)
        loop_spec["cwd"] = str(proj)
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
        loop_spec=loop_spec,
    )
    return scope_id


def _make_step(env, scope_id: str, role: str, idx: int, proj: Path | None = None) -> int:
    pkt: dict = {
        "objective": f"Own lane {idx}: implement slice {idx} for {role} with evidence",
        "allowed_paths": [f"src/mod{idx % 12}.py"],
    }
    if proj is not None:
        pkt["project_root"] = str(proj)
    return bus.step_create(
        env["conn"],
        scope_id,
        name=f"{role}-{idx}",
        role_profile=role,
        lane_key=f"{role}-{idx}",
        work_packet=pkt,
    )


def _slice_between(text: str, start_marker: str, end_marker: str) -> str:
    a = text.find(start_marker)
    if a < 0:
        return ""
    b = text.find(end_marker, a + len(start_marker))
    return text[a:] if b < 0 else text[a:b]


# ── 1. Stratum 0 ─────────────────────────────────────────────────────────────
def test_stratum0_canonical_schema_and_base_are_byte_identical(env):
    proj = _make_project(env["tmp"])
    sid = _open_scope(env, "sc2819-s0", proj)
    conn = env["conn"]

    schema_json = radix.canonical_tool_schema_json()
    names = {s["name"] for s in json.loads(schema_json)}
    assert names == {s["name"] for s in schemas.PUBLIC_SCHEMAS}
    assert len(names) == 9
    # Sorted-key compact JSON is deterministic and matches the schemas module digest.
    assert schema_json == json.dumps(
        list(schemas.PUBLIC_SCHEMAS), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    assert radix.canonical_tool_schema_digest() == schemas.canonical_tool_schema_digest()
    assert radix.canonical_tool_schema_json() == radix.canonical_tool_schema_json()

    st_coder = _make_step(env, sid, "coder", 0, proj)
    st_coord = _make_step(env, sid, "coordinator", 1, proj)
    st_judge = _make_step(env, sid, "verifier", 2, proj)
    pkts = [work_packet_mod.compile_work_packet(conn, sid, st, include_schemas=True) for st in (st_coder, st_coord, st_judge)]
    default_pkt = work_packet_mod.compile_work_packet(conn, sid, st_coder)
    assert "Canonical hive_* tool schemas" not in default_pkt
    s0 = radix.stratum0_block(include_schemas=True)
    for pkt in pkts:
        assert pkt.startswith(radix.RADIX_STRATUM0_MARKER)
        assert pkt.startswith(s0)
        assert "Canonical hive_* tool schemas" in pkt
    # The Stratum-0 bytes do not depend on seat, objective or lane.
    assert len({pkt[: len(s0)] for pkt in pkts}) == 1
    assert radix.base_system_block() == radix.BASE_SYSTEM_BLOCK


# ── 2. Stratum 1 ─────────────────────────────────────────────────────────────
def test_stratum1_shared_pack_identical_and_volatile_free(env):
    proj = _make_project(env["tmp"])
    # Volatile tokens planted in shared docs must be scrubbed out of Stratum 1.
    volatile_uuid = "123e4567-e89b-12d3-a456-426614174000"
    volatile_ts = "2026-12-16T23:59:59Z"
    (proj / ".swarm" / "PINNED.md").write_text(
        f"# PINNED\n- owner {volatile_uuid} updated {volatile_ts}\n- never break the public API\n",
        encoding="utf-8",
    )
    sid = _open_scope(env, "sc2819-s1", proj)
    conn = env["conn"]

    st_a = _make_step(env, sid, "coder", 0, proj)
    st_b = _make_step(env, sid, "documenter", 1, proj)
    pkt_a = work_packet_mod.compile_work_packet(conn, sid, st_a)
    pkt_b = work_packet_mod.compile_work_packet(conn, sid, st_b)

    s1_a = _slice_between(pkt_a, radix.RADIX_STRATUM1_MARKER, radix.RADIX_STRATUM2_MARKER)
    s1_b = _slice_between(pkt_b, radix.RADIX_STRATUM1_MARKER, radix.RADIX_STRATUM2_MARKER)
    assert s1_a and s1_a == s1_b
    assert "PINNED — Project Constitution" in s1_a
    assert "NORTH_STAR — Shared Vision Anchor" in s1_a
    assert shared_context.PACK_HEADING in s1_a
    assert volatile_uuid not in s1_a and "[uuid-redacted]" in s1_a
    assert volatile_ts not in s1_a and "[timestamp-redacted]" in s1_a

    # Blinded judges never receive the shared workspace context pack (security invariant), but
    # still share Stratum 0.
    st_blind = bus.step_create(
        conn,
        sid,
        name="blind-breaker",
        role_profile="breaker",
        lane_key="blind-breaker",
        work_packet={
            "objective": "Adversarial audit",
            "project_root": str(proj),
            "is_blinded": True,
        },
    )
    blind_pkt = work_packet_mod.compile_work_packet(conn, sid, st_blind)
    assert blind_pkt.startswith(radix.RADIX_STRATUM0_MARKER)
    assert shared_context.PACK_HEADING not in blind_pkt
    assert "Workspace Tree" not in blind_pkt
    assert "Shared workspace context pack withheld for blinded review." in blind_pkt


# ── 3. Stratum 2 ─────────────────────────────────────────────────────────────
def test_stratum2_agent_tail_after_shared_strata(env):
    proj = _make_project(env["tmp"])
    sid = _open_scope(env, "sc2819-s2", proj)
    conn = env["conn"]
    st_a = _make_step(env, sid, "coder", 0, proj)
    st_b = _make_step(env, sid, "verifier", 1, proj)
    pkt_a = work_packet_mod.compile_work_packet(conn, sid, st_a)
    pkt_b = work_packet_mod.compile_work_packet(conn, sid, st_b)

    idx0 = pkt_a.find(radix.RADIX_STRATUM0_MARKER)
    idx1 = pkt_a.find(radix.RADIX_STRATUM1_MARKER)
    idx2 = pkt_a.find(radix.RADIX_STRATUM2_MARKER)
    assert 0 <= idx0 < idx1 < idx2
    tail_a = pkt_a[idx2:]
    tail_b = pkt_b[pkt_b.find(radix.RADIX_STRATUM2_MARKER):]
    assert tail_a != tail_b
    assert "You are @coder-0 (coder)." in tail_a
    assert "Assignment:\nOwn lane 0: implement slice 0 for coder with evidence" in tail_a
    assert "COMPASS" in tail_a
    assert "Cache-Affinity:" in tail_a
    assert "You are @verifier-1 (verifier)." in tail_b
    assert "Assignment:\nOwn lane 1: implement slice 1 for verifier with evidence" in tail_b
    # Objective/seat never appear in the shared prefix strata.
    prefix_a = pkt_a[:idx2]
    assert "Own lane 0:" not in prefix_a
    assert "You are @coder-0" not in prefix_a
    # Sticky scope affinity key is identical across agents of the scope.
    key_a = radix.extract_cache_affinity(pkt_a)
    key_b = radix.extract_cache_affinity(pkt_b)
    assert key_a and key_a == key_b
    assert key_a == radix.cache_affinity_key(sid, sid)


# ── 4. 16 heterogeneous simultaneous agents >= 90% shared prefix ─────────────
def test_sixteen_heterogeneous_agents_share_90_pct_prefix(env):
    proj = _make_project(env["tmp"])
    sid = _open_scope(env, "sc2819-16", proj)
    conn = env["conn"]
    radix.reset_radix_stats()

    texts = []
    for idx, role in enumerate(ROLES_16):
        st = _make_step(env, sid, role, idx, proj)
        texts.append(work_packet_mod.compile_work_packet(conn, sid, st, include_schemas=True))

    assert len(texts) == 16 and len(set(texts)) == 16
    share = radix.shared_prefix_share_pct(texts)
    assert share >= 90.0, f"16-agent prefix share {share}% < 90%"
    lcp = radix.longest_common_prefix_len(texts)
    assert lcp >= int(0.90 * min(len(t) for t in texts))

    stats = radix.scope_prefix_stats(sid)
    assert stats["agents"] == 16
    assert stats["cross_agent_prefix_share_pct"] >= 90.0
    assert stats["prefill_tokens_saved"] > 0
    # Every agent shares Stratum 0 and Stratum 1 byte-identically.
    s0 = radix.stratum0_block(include_schemas=True)
    assert all(t.startswith(s0) for t in texts)


# ── 5. Sticky scope-level cache-affinity hint (provider gated) ───────────────
def test_sticky_scope_cache_affinity_hint_provider_gated():
    k1 = radix.cache_affinity_key("scope-a")
    k2 = radix.cache_affinity_key("scope-a")
    k3 = radix.cache_affinity_key("scope-b")
    assert k1 and k1 == k2 and k1 != k3
    # Sticky across calls and root-first: every child scope of one root shares the same key.
    assert radix.cache_affinity_key("child-scope", "scope-a") == k1
    assert radix.cache_affinity_key("another-scope", "scope-a") == k1

    assert radix.provider_accepts_cache_affinity("openai") is True
    assert radix.provider_accepts_cache_affinity("anthropic") is True
    assert radix.provider_accepts_cache_affinity("deepseek") is True
    assert radix.provider_accepts_cache_affinity("unknown-local-route") is False

    openai_hint = radix.cache_affinity_hint("scope-a", "openai", "gpt-x")
    assert openai_hint["sticky"] is True and openai_hint["scope_level"] is True
    assert openai_hint["prompt_cache_key"] == k1
    assert openai_hint["ttl_s"] == radix.RADIX_CACHE_TTL_S
    anth_hint = radix.cache_affinity_hint("scope-a", "anthropic", "claude-x")
    assert anth_hint["field"] == "cache_control"
    assert anth_hint["cache_control"]["type"] == "ephemeral"
    assert radix.cache_affinity_hint("scope-a", "unknown-local-route") == {}

    # Bridge only forwards the provider-accepted parameter when the child builder declares it.
    ctx = f"{radix.RADIX_STRATUM0_MARKER}\n\nbody\nCache-Affinity: {k1} (sticky scope-level; TTL 300s)"

    def builder_with_param(goal=None, context=None, prompt_cache_key=None):
        return None

    def builder_without_param(goal=None, context=None):
        return None

    kw_ok = hermes_bridge._radix_launch_kwargs(
        context=ctx, provider="openai", builder_impl=builder_with_param
    )
    assert kw_ok.get("prompt_cache_key") == k1
    kw_unsupported = hermes_bridge._radix_launch_kwargs(
        context=ctx, provider="unknown-local-route", builder_impl=builder_with_param
    )
    assert kw_unsupported == {}
    kw_not_declared = hermes_bridge._radix_launch_kwargs(
        context=ctx, provider="openai", builder_impl=builder_without_param
    )
    assert "prompt_cache_key" not in kw_not_declared
    # Context prefixing is idempotent and begins with Stratum 0.
    pref = hermes_bridge._radix_context_prefix("hello")
    assert pref.startswith(radix.RADIX_STRATUM0_MARKER) and pref.endswith("hello")
    assert hermes_bridge._radix_context_prefix(pref) == pref


# ── 6. wake_steer warm teammates before prefix-cache TTL ─────────────────────
def test_wake_steer_prefers_warm_teammates_before_cache_ttl(env):
    conn = env["conn"]
    sid = _open_scope(env, "sc2819-warm")
    now = time.time()
    bus.roster_upsert(
        conn, sid, "warm-coder", role_name="coder-warm", role_profile="coder", parent_session="primary"
    )
    bus.roster_upsert(
        conn, sid, "cold-coder", role_name="coder-cold", role_profile="coder", parent_session="primary"
    )
    bus.roster_upsert(
        conn, sid, "warm-ver", role_name="verifier-warm", role_profile="verifier", parent_session="primary"
    )
    conn.execute(
        "UPDATE roster SET state='waiting', last_seen_ts=? WHERE scope_id=? AND child_session=?",
        (now - 30.0, sid, "warm-coder"),
    )
    conn.execute(
        "UPDATE roster SET state='waiting', last_seen_ts=? WHERE scope_id=? AND child_session=?",
        (now - 1000.0, sid, "cold-coder"),
    )
    conn.execute(
        "UPDATE roster SET state='waiting', last_seen_ts=? WHERE scope_id=? AND child_session=?",
        (now - 20.0, sid, "warm-ver"),
    )
    conn.commit()

    warm_m = bus.member_row(conn, sid, "warm-coder") or {}
    cold_m = bus.member_row(conn, sid, "cold-coder") or {}
    assert wake_steer.is_warm_within_cache_ttl(warm_m, now=now, ttl_s=300.0) is True
    assert wake_steer.is_warm_within_cache_ttl(cold_m, now=now, ttl_s=300.0) is False

    cands = wake_steer.warm_wake_candidates(conn, sid, required_paths=["src/mod0.py"], now=now)
    sessions = [c["child_session"] for c in cands]
    assert "warm-coder" in sessions and "warm-ver" in sessions
    assert "cold-coder" not in sessions

    picked = wake_steer.pick_warm_wake_target(conn, sid, target="coder", now=now)
    assert picked is not None and picked["child_session"] == "warm-coder"
    assert picked["warm"] is True
    # A role/name reference to a cold-only handle is not picked from the warm pool.
    assert wake_steer.pick_warm_wake_target(conn, sid, target="coder-cold", now=now) is None
    # After TTL expiry even the formerly-warm teammate is no longer preferred.
    future = now + wake_steer.RADIX_WARM_CACHE_TTL_S + 10.0
    assert wake_steer.pick_warm_wake_target(conn, sid, target="coder", now=future) is None


# ── 7. Telemetry fields ──────────────────────────────────────────────────────
def test_telemetry_reports_cross_agent_prefix_share_and_prefill_saved(env):
    proj = _make_project(env["tmp"])
    sid = _open_scope(env, "sc2819-tel", proj)
    conn = env["conn"]
    radix.reset_radix_stats()
    for idx, role in enumerate(ROLES_16):
        st = _make_step(env, sid, role, idx, proj)
        work_packet_mod.compile_work_packet(conn, sid, st, include_schemas=True)

    summary = telemetry_shared._build_cache_efficiency_summary(
        {"s1": {"pure": 1000, "cached": 500, "cache_write": 0, "output": 200}},
        session_tele={"s1": {"calls": 2, "tool_calls": 1, "cost_usd": 0.1}},
        scope_ids=[sid],
    )
    assert summary["cross_agent_prefix_share_pct"] >= 90.0
    assert summary["prefill_tokens_saved"] > 0
    assert summary["radix_agents"] == 16
    assert summary["cache_hit_pct"] == 33.3

    room = telemetry_shared.collect_room_telemetry(conn, None, sid, [sid], roster_rows=[])
    scope_tot = room["by_scope"][sid]
    assert scope_tot["cross_agent_prefix_share_pct"] >= 90.0
    assert scope_tot["prefill_tokens_saved"] > 0
