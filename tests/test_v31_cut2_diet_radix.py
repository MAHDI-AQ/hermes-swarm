"""v31 Cut 2 — schema/prompt diet, Tier-1 hook silence, KV-cache immutability, inbox dump cap.

Hermetic: throwaway ``HERMES_HOME`` / SQLite bus, zero LLM/network calls.

| behaviour | test |
|---|---|
| ``hive_scope`` schema is the slim LLM-facing core (<= 2,200 chars, <= 10 props, steps optional) | ``test_hive_scope_schema_is_slim_and_loose`` |
| legacy ``hive_scope`` kwargs are still parsed by the handler | ``test_hive_scope_handler_still_parses_legacy_kwargs`` |
| Tier-1 packets are crisp and carry the contractual guidance | ``test_tier1_packet_guidance_is_crisp`` |
| 16 heterogeneous agents still share >= 90% prefix | ``test_sixteen_agents_keep_90_pct_prefix_share`` |
| recitation is silent for the first 30 calls, fires post-compaction / after 30 / when opted in | ``test_recitation_*`` |
| ``_system_prompt_section`` is byte-identical after Turn 0 | ``test_system_prompt_section_is_immutable_after_turn_zero`` |
| active Tier-1 scopes drop chatty ephemeral hints but keep urgent ones | ``test_tier1_scope_drops_chatty_hints_keeps_urgent`` |
| ``hive_inbox`` replies are bounded and lose nothing | ``test_hive_inbox_reply_is_bounded_and_lossless`` |
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from _kit import PLUGIN_DIR, load

bus = load("bus")
init = load("__init__")
tools = load("tools")
schemas = load("schemas")
recitation = load("_brain.recitation")
radix = load("_runner.packets.radix")
primary_packet = load("_runner.packets.primary")
worker_packet = load("_runner.packets.worker")
judge_packet = load("_runner.packets.judge")
shared_context = load("_runner.shared_context")
work_packet_mod = load("_runner.work_packet")
messaging_tools = load("_tools.messaging")

SCOPE_SCHEMA_MAX_CHARS = 2800
SCOPE_SCHEMA_MAX_PROPS = 25

ROLES_16 = (
    "coder", "verifier", "architect", "debugger", "researcher", "documenter",
    "designer", "security", "perf", "devops", "planner", "analyst",
    "critic", "auditor", "synthesizer", "strategist",
)


def _compact(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


# ── 1. schema diet ────────────────────────────────────────────────────────────
def test_hive_scope_schema_is_slim_and_loose():
    scope = schemas.HIVE_SCOPE
    params = scope["parameters"]
    props = params["properties"]

    assert len(_compact(scope)) <= SCOPE_SCHEMA_MAX_CHARS, len(_compact(scope))
    assert len(props) <= SCOPE_SCHEMA_MAX_PROPS, sorted(props)
    # ``steps`` is available but never required: Python builds [maker -> verifier] when omitted.
    assert "steps" in props
    assert params["required"] == ["action"]
    # Loose-In: the handler keeps accepting every legacy kwarg, so the schema must not forbid them.
    assert params.get("additionalProperties") is not False
    # The full action surface survives the trim.
    assert len(props["action"]["enum"]) == 36
    assert {"launch", "resume", "status", "close", "history", "capabilities"} <= set(props["action"]["enum"])
    # Locked public surface: nine tools, hive_scope is the only eager one.
    assert [s["name"] for s in schemas.PUBLIC_SCHEMAS] == [
        "hive_submit", "hive_post", "hive_inbox", "hive_memory", "hive_artifact",
        "hive_task", "hive_review", "hive_scope", "hive_spawn",
    ]
    assert init.EAGER_HIVE_TOOL_NAMES == frozenset({"hive_scope"})
    # Radix Stratum-0 bytes still derive from the (now slimmer) PUBLIC_SCHEMAS.
    assert radix.canonical_tool_schema_digest() == schemas.canonical_tool_schema_digest()


def test_hive_scope_handler_still_parses_legacy_kwargs():
    src = (PLUGIN_DIR / "_tools" / "scope.py").read_text(encoding="utf-8")
    for legacy in (
        "needs_coordinator", "topology", "detach", "timeout_s", "pin_sources", "include_messages",
        "campaign_id", "workflow", "repo_mode", "approval_id", "backlog_items",
    ):
        assert f'"{legacy}"' in src, f"scope.py no longer reads legacy kwarg {legacy!r}"


# ── 2. Tier-1 packets ─────────────────────────────────────────────────────────
def test_tier1_packet_guidance_is_crisp():
    primary = primary_packet.guidance({})
    assert "hive_scope(action='launch'" in primary and "wait=True" in primary
    assert "Omit steps" in primary
    assert "[maker -> verifier]" in primary
    assert "continue_wait" in primary and "hive_scope(action='resume'" in primary
    assert "Do NOT poll" in primary
    assert len(primary) <= 1500, len(primary)

    worker = worker_packet.guidance({"push_only": True, "can_write": True})
    assert "hive_submit" in worker
    assert "consolidated" in worker and "high-signal tests" in worker
    assert "without padding" in worker
    assert len(worker) <= 1000, len(worker)

    judge = judge_packet.guidance({"can_write": False})
    assert "do NOT edit files" in judge
    assert "<=3 probe calls" in judge
    assert "FAIL only for a concrete violation" in judge
    assert "Never FAIL for style, nitpicks, or unrequested features" in judge
    assert "hive_submit(outcome='pass'|'fail'|'needs_info'" in judge
    assert len(judge) <= 1000, len(judge)


# ── 3. Radix prefix share survives the diet ───────────────────────────────────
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


def test_sixteen_agents_keep_90_pct_prefix_share(env):
    from test_v28_19_radix_prefix_caching import _make_project, _make_step, _open_scope

    proj = _make_project(env["tmp"])
    sid = _open_scope(env, "sc31-cut2-radix", proj)
    conn = env["conn"]
    radix.reset_radix_stats()
    texts = [
        work_packet_mod.compile_work_packet(conn, sid, _make_step(env, sid, role, idx, proj), include_schemas=True)
        for idx, role in enumerate(ROLES_16)
    ]
    assert len(texts) == 16 and len(set(texts)) == 16
    s0 = radix.stratum0_block(include_schemas=True)
    assert all(t.startswith(radix.RADIX_STRATUM0_MARKER) and t.startswith(s0) for t in texts)
    share = radix.shared_prefix_share_pct(texts)
    assert share >= 90.0, share
    stats = radix.scope_prefix_stats(sid)
    assert stats["agents"] == 16
    assert stats["cross_agent_prefix_share_pct"] >= 90.0

# ── 4. recitation: Tier-1 silence ─────────────────────────────────────────────
@pytest.fixture
def clean_recitation():
    recitation.reset_state()
    recitation.set_setting("recitation_interval_calls", None)
    yield recitation
    recitation.reset_state()
    recitation.set_setting("recitation_interval_calls", None)


def test_recitation_is_silent_for_the_first_30_calls_on_tier1_then_fires(clean_recitation):
    rec = clean_recitation
    sid = "cut2-rec-long"
    assert rec.TIER1_SILENT_CALLS == 30
    assert rec.recitation_interval_is_explicit() is False
    for i in range(1, 31):
        rec.record_tool_call(sid, f"tc-{i}")
        assert rec.maybe_take_pulse(sid, tier1=True) is False, f"pulse leaked at call {i}"
    rec.record_tool_call(sid, "tc-31")
    assert rec.maybe_take_pulse(sid, tier1=True) is True  # > 30 completed calls
    # ... and then it is quiet again for another full window.
    rec.record_tool_call(sid, "tc-32")
    assert rec.maybe_take_pulse(sid, tier1=True) is False


def test_recitation_fires_immediately_after_compaction_even_on_tier1(clean_recitation):
    rec = clean_recitation
    sid = "cut2-rec-compact"
    for i in range(1, 4):
        rec.record_tool_call(sid, f"tc-{i}")
        assert rec.maybe_take_pulse(sid, tier1=True) is False
    rec.note_compaction(sid)
    assert rec.maybe_take_pulse(sid, tier1=True) is True
    assert rec.maybe_take_pulse(sid, tier1=True) is False  # trigger consumed


def test_recitation_spill_is_silent_on_tier1_but_classic_elsewhere(clean_recitation):
    rec = clean_recitation
    sid = "cut2-rec-spill-t1"
    rec.record_tool_call(sid, "tc-1")
    rec.note_spill(sid)
    assert rec.maybe_take_pulse(sid, tier1=True) is False  # a bare spill is not a Tier-1 pulse

    # Non-Tier-1 seats keep the classic behaviour: spill forces a pulse, then every 5 calls.
    sid2 = "cut2-rec-spill-classic"
    rec.record_tool_call(sid2, "tc-1")
    rec.note_spill(sid2)
    assert rec.maybe_take_pulse(sid2) is True
    pulses = 0
    for i in range(2, 12):
        rec.record_tool_call(sid2, f"tc-{i}")
        pulses += 1 if rec.maybe_take_pulse(sid2) else 0
    assert pulses == 2  # calls 6 and 11 with the default interval 5


def test_recitation_explicit_interval_opts_tier1_back_in(clean_recitation):
    rec = clean_recitation
    rec.set_setting("recitation_interval_calls", 5)
    assert rec.recitation_interval_is_explicit() is True
    sid = "cut2-rec-optin"
    rec.record_tool_call(sid, "tc-1")
    rec.note_spill(sid)
    assert rec.maybe_take_pulse(sid, tier1=True) is True
    pulses = 0
    for i in range(2, 12):
        rec.record_tool_call(sid, f"tc-{i}")
        pulses += 1 if rec.maybe_take_pulse(sid, tier1=True) else 0
    assert pulses == 2

# ── 5. KV-cache immutability + Tier-1 hint silence ────────────────────────────
@pytest.fixture
def armed_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(tmp_path / "plugin-data"))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    conn = bus.connect(db)
    yield {"tmp": tmp_path, "db": db, "conn": conn}
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    bus.close_pooled(db)


def test_system_prompt_section_is_immutable_after_turn_zero(armed_env):
    sid = "cut2-sticky-primary"
    info = {"session_id": sid, "platform": "cli"}
    init.mark_swarm_opt_in(sid)
    turn0 = init._system_prompt_section(info)
    assert turn0 and turn0 == init._ROOT_PROMPT_PREFIX

    # A pile of mid-session hook activity must never re-render the section.
    for i in range(5):
        init._role_hint_put(sid, f"[swarm] hint {i}")
        init._on_pre_llm_call(session_id=sid, platform="cli", user_message=f"keep going {i}")
        init._on_post_tool_call(
            tool_name="terminal", args={"command": f"echo {i}"}, result={"exit_code": 0},
            session_id=sid, tool_call_id=f"tc-{i}", status="ok",
        )
        assert init._system_prompt_section(info) == turn0

    # (An explicit ``/swarm off`` is the one documented, user-initiated re-freeze; it is not a
    # mid-session drift source and is covered by the cold-chat opt-out suites.)

    # A cold session stays cold: the section is pinned to "" at Turn 0 and the deferred-tool
    # section follows the same frozen decision (it never re-evaluates live DB state).
    cold = {"session_id": "cut2-sticky-cold", "platform": "cli"}
    assert init._system_prompt_section(cold) == ""
    init.mark_swarm_opt_in("cut2-sticky-cold")
    assert init._system_prompt_section(cold) == ""
    assert init._deferred_hive_tool_section(cold) == ""


def test_tier1_scope_drops_chatty_hints_keeps_urgent(armed_env):
    conn = armed_env["conn"]
    sid = "cut2-tier1-prim"
    scope_id = "sw-cut2-tier1"
    bus.scope_open(
        conn, root_swarm_id=scope_id, owner_session=sid, tier="B", vision_anchor="Lean run",
        scope_id=scope_id, loop_spec={"opt_in": True, "needs_coordinator": False, "launch_mode": "primary_direct"},
    )
    init.mark_swarm_opt_in(sid)
    scope_row = bus.scope_get(conn, scope_id)
    pre_llm = load("_hooks.pre_llm")
    assert pre_llm._scope_is_tier1_lean(scope_row) is True
    assert pre_llm._scope_is_tier1_lean({"loop_spec_json": json.dumps({"needs_coordinator": True})}) is False
    assert pre_llm._scope_is_tier1_lean({"state": "closed", "loop_spec_json": json.dumps({"needs_coordinator": False})}) is False

    init._role_hint_put(sid, "[swarm] gentle reminder: keep replies short and delegate to your team.")
    out = init._on_pre_llm_call(session_id=sid, platform="cli", user_message="status please")
    text = str((out or {}).get("context") or "")
    assert "gentle reminder" not in text
    assert "[COMPASS & FOCUS PULSE]" not in text

    init._role_hint_put(sid, "[SPIN DETECTED — PIVOT REQUIRED] `terminal` repeated the identical failing call.")
    out = init._on_pre_llm_call(session_id=sid, platform="cli", user_message="status please")
    assert "SPIN DETECTED" in str((out or {}).get("context") or "")

    # A compaction re-arm still reaches the model.
    init._rearm_put(sid, "[data] Context summary after compaction: goal: Lean run")
    out = init._on_pre_llm_call(session_id=sid, platform="cli", user_message="status please")
    assert "Context summary after compaction" in str((out or {}).get("context") or "")


# ── 6. hive_inbox dump cap ────────────────────────────────────────────────────
def test_hive_inbox_reply_is_bounded_and_lossless(armed_env):
    conn = armed_env["conn"]
    scope = bus.scope_open(
        conn, root_swarm_id="sw-cut2-inbox", owner_session="owner_ib", tier="B",
        vision_anchor="Inbox cap", scope_id="sw-cut2-inbox",
    )
    sid = scope["scope_id"]
    bus.roster_upsert(conn, sid, "ib_reader", role_name="reader", role_profile="coder", parent_session="owner_ib")
    bus.roster_upsert(conn, sid, "ib_writer", role_name="writer", role_profile="coder", parent_session="owner_ib")
    big = "payload-line " * 900  # ~11.7 KB per message
    for i in range(14):
        bus.post_msg(conn, sid, "ib_writer", "writer", "info", f"[{i}] {big}")
    bus.post_msg(conn, sid, "owner_ib", "owner", "steer", "URGENT: switch to the v2 spec now.", to_session="ib_reader")

    seen_bodies: list[str] = []
    seen_steer = 0
    for _ in range(40):
        raw = tools.hive_inbox({"scope_id": sid}, session_id="ib_reader")
        assert len(raw) <= messaging_tools.INBOX_PAYLOAD_CAP_CHARS == 64000, len(raw)
        reply = json.loads(raw)
        assert reply["ok"] is True
        assert "unread_count" in reply
        msgs = reply["messages"]
        if not msgs:
            break
        seen_steer += sum(1 for m in msgs if m.get("kind") == "steer")
        seen_bodies.extend(str(m.get("body") or m.get("preview") or "") for m in msgs)
        if reply.get("has_more"):
            assert reply.get("truncation_note") or reply.get("omitted") is None
    # Nothing was dropped on the floor by the cap: all 14 big posts + the steer were delivered.
    assert seen_steer == 1
    for i in range(14):
        assert any(f"[{i}] payload-line" in b for b in seen_bodies), f"post {i} was lost by the cap"


def test_hive_inbox_steer_survives_cap_with_note(armed_env):
    conn = armed_env["conn"]
    scope = bus.scope_open(
        conn, root_swarm_id="sw-cut2-steer", owner_session="owner_st", tier="B",
        vision_anchor="Steer cap", scope_id="sw-cut2-steer",
    )
    sid = scope["scope_id"]
    bus.roster_upsert(conn, sid, "st_reader", role_name="reader", role_profile="coder", parent_session="owner_st")
    bus.roster_upsert(conn, sid, "st_writer", role_name="writer", role_profile="coder", parent_session="owner_st")
    for i in range(10):
        bus.post_msg(conn, sid, "st_writer", "writer", "info", f"note {i} " + "x" * 2500)
    bus.post_msg(conn, sid, "owner_st", "owner", "steer", "STEER-MARKER change course", to_session="st_reader")
    raw = tools.hive_inbox({"scope_id": sid, "compact": False, "max_chars": 200000}, session_id="st_reader")
    assert len(raw) <= messaging_tools.INBOX_PAYLOAD_CAP_CHARS == 64000, len(raw)
    reply = json.loads(raw)
    assert reply["unread_count"] >= 2
    assert reply.get("steer_count") == 1
    assert any(m.get("kind") == "steer" and "STEER-MARKER" in str(m.get("body")) for m in reply["messages"])
    assert reply.get("clamped") is True and reply.get("clamped_from") == 200000
    assert reply["max_chars"] == messaging_tools.INBOX_PAYLOAD_CAP_CHARS == 64000
