"""v7.1 Persistent-Teammates Chaos, Concurrency, Lifecycle, Verification & UI/API Test Suite.

Covers all 12 scenario groups (Scenarios A-L) from the approved Red-Teamed v7.1 RFC:
  A: Persistent lifecycle (spawning -> active -> waiting <-> active -> retired), Find-or-Spawn, concurrent reserve CAS
  B: 5ms concurrent @mention double-wake CAS + @all non-waking rule
  C: Exact-once ticketed child.steer / withdraw_steer + missed-steer atomic tail-drain
  D: Ping-pong loop breaker (MAX_PAIR_BOUNCES=4) -> escalates & wakes @coordinator (needs_you=False)
  E: Cross-scope @coordinator wake via roster_find_in_tree (no silent inject_message drop)
  F: Strict 3-tier escalation + human-only awaiting.needs_you + closed-scope suppression
  G: Compaction tip_session_id canonical aliasing across pre_tool_call/post_tool_call/pre_verify/telemetry
  H: Multi-turn pre_verify gate (Turn 2 mutating terminal vs read-only Q&A; Turn 1 delta cannot satisfy Turn 2)
  I: Anti-self-judge (coder/documenter ban) + retired teammate wake rejection
  J: Claim release on waiting park + re-acquire on wake + crash auto-recovery (error, resumable)
  K: scope_close cascade (open child guard, force bottom-up retire, claim clear, escalation auto-resolve, skip pending)
  L: Boot reconciliation + unmigrated v7.0 ?mode=ro safety + lossless upgrade + POST /say wake/retire + graph
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from _kit import load

bus = load("bus")
store_schema = load("store_schema")
loop_driver = load("loop_driver")
tools = load("tools")
init = load("__init__")
board_state = load("board_state")
plugin_api = load("dashboard.plugin_api")


def _host_req(session_id: str) -> SimpleNamespace:
    """What the Hermes gateway attaches to a dashboard request before the plugin runs."""
    return SimpleNamespace(state=SimpleNamespace(session_id=session_id), headers={})


class _FakeCtx:
    def __init__(self, config: dict | None = None):
        self.config = config or {}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.delegation_providers: list[object] = []
        self.unload_callbacks: list[object] = []
        self.injected: list[tuple[str, str]] = []
        self.dispatched: list[tuple[str, dict]] = []

    def register_tool(self, *, name, toolset, schema, handler):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name, path):
        self.skills[name] = path

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.prompt_sections[name] = fn

    def register_delegation_provider(self, provider):
        self.delegation_providers.append(provider)

    def on_unload(self, fn):
        self.unload_callbacks.append(fn)

    def inject_message(self, content, *, session_key=""):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        self.dispatched.append((name, dict(args or {})))
        return json.dumps({"ok": True})


class _FakeTicketedChild:
    """Mimics Hermes AIAgent ticketed steering (interrupt_control.py:310-432)."""

    def __init__(self, consumed_tickets: set[int] | None = None):
        self.consumed_tickets = set(consumed_tickets or ())
        self.steers: list[tuple[str, int | None]] = []

    def steer(self, text: str, *, ticket: int | None = None) -> bool:
        self.steers.append((text, ticket))
        return True

    def withdraw_steer(self, ticket: int) -> bool:
        # False == consumed by LLM turn; True == unconsumed / missed
        return int(ticket) not in self.consumed_tickets


@pytest.fixture
def v71_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    loop_driver.reset_runtime_for_start()
    ctx = _FakeCtx({"claims_enforce": "refuse", "max_members": 8})
    init.register(ctx)
    tools.set_ctx(ctx)
    init._PLUGIN_CTX = ctx
    conn = bus.connect(db, pooled=False)
    yield tmp_path, db, conn, ctx
    loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    try:
        conn.close()
    except Exception:
        pass
    bus.close_pooled(db)


def test_scenario_a_persistent_lifecycle_find_or_spawn_and_concurrent_reserve(v71_env):
    _, db, conn, _ = v71_env
    sc = bus.scope_open(conn, root_swarm_id="sw_a", owner_session="primary", tier="B", vision_anchor="Scenario A", scope_id="sw_a")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "coord", role_name="coordinator", role_profile="coordinator", parent_session="primary")
    bus.close_pooled(db)

    # 1. Concurrent roster_try_reserve_spawn race for same @cli role -> exactly 1 winner
    b = threading.Barrier(4)

    def _race_reserve(idx: int) -> tuple[bool, str]:
        c = bus.connect(db)
        try:
            b.wait(timeout=10)
            ok, _, reason = bus.roster_try_reserve_spawn(
                c, sid, "cli", "coder", f"pending-cli-{idx}", parent_session="coord", allowed_paths=["src/cli.py"]
            )
            return ok, reason
        finally:
            bus.close_pooled(db)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = [f.result(timeout=10) for f in [pool.submit(_race_reserve, i) for i in range(4)]]
    winners = [r for r in results if r[0]]
    assert len(winners) == 1

    # 2. Promote placeholder -> active with immutable Turn-1 metadata
    c2 = bus.connect(db)
    ph_row = c2.execute("SELECT child_session FROM roster WHERE scope_id=? AND role_name='cli'", (sid,)).fetchone()
    promoted = bus.roster_promote_spawn(
        c2,
        sid,
        ph_row["child_session"],
        "cli_sess",
        subagent_id="sa-cli-1",
        goal="Build CLI v1",
        context="Repo uses argparse",
        toolsets=["swarm-leaf", "swarm-collab", "file", "terminal"],
        model="gemini-flash",
        endpoint="openrouter",
        allowed_paths=["src/cli.py"],
    )
    assert promoted is not None and promoted["state"] == "active"
    assert promoted["goal"] == "Build CLI v1"
    st1 = bus.step_create(c2, sid, name="cli-work", role_profile="coder", work_packet={"allowed_paths": ["src/cli.py"]})
    bus.step_claim_cas(c2, sid, "cli_sess", role_name="cli", step_id=st1)
    bus.step_submit(c2, sid, st1, "cli_sess", "done", summary="CLI v1 done", files_changed=["src/cli.py"])

    # 3. Clean subagent_stop parks persistent teammate in waiting ($0 tokens), NOT retired
    init._on_subagent_stop(parent_session_id="coord", child_session_id="cli_sess", child_role="cli", child_status="completed")
    m_after_stop = bus.member_row(c2, sid, "cli_sess")
    assert m_after_stop["state"] == "waiting"
    assert m_after_stop["goal"] == "Build CLI v1"

    # 4. Find-or-Spawn reuse on second hive_spawn(name='cli') -> reused=True, zero patcher clones, wake_count=1
    sp_reuse = json.loads(
        tools.hive_spawn(
            {"scope_id": sid, "name": "cli", "role_profile": "coder", "goal": "Add --json flag"},
            session_id="coord",
        )
    )
    assert sp_reuse["ok"] is True
    assert sp_reuse["reused"] is True
    assert "child_session" not in sp_reuse
    assert sp_reuse["status"] == "reused"
    roster_cnt = c2.execute("SELECT COUNT(*) FROM roster WHERE scope_id=? AND lower(role_name)='cli'", (sid,)).fetchone()[0]
    assert roster_cnt == 1
    # The reuse must claim the parked teammate for exactly one wake. Two outcomes are both
    # correct and which one happens is a CAS race, not a product difference: the wake either
    # wins the roster CAS (`wake_count + 1`) or loses it and is recorded as a durable
    # `pending_wake` the watchdog/replay path drains. Asserting only `wake_count == 1` was a
    # timing assertion — it failed on the 3.14 CI leg (run 49221541466) while passing on 3.11
    # and 3.13 of the same commit. A silent drop (neither) still fails here.
    reused_row = bus.member_row(c2, sid, "cli_sess")
    claimed = int(reused_row["wake_count"] or 0) + (1 if int(reused_row.get("pending_wake") or 0) else 0)
    assert claimed == 1, reused_row
    assert bus.member_row(c2, sid, "cli_sess")["goal"] == "Build CLI v1"  # Turn-1 KV prefix preserved!

    # 5. Explicit retire transitions permanently to retired
    wk_ret = json.loads(tools.hive_wake({"scope_id": sid, "target": "cli", "action": "retire", "reason": "done"}, session_id="coord"))
    assert wk_ret["ok"] is True
    assert bus.member_row(c2, sid, "cli_sess")["state"] == "retired"


def test_scenario_b_concurrent_mention_double_wake_and_all_broadcast_non_wake(v71_env):
    _, db, conn, _ = v71_env
    sc = bus.scope_open(conn, root_swarm_id="sw_b", owner_session="coord", tier="B", vision_anchor="Scenario B", scope_id="sw_b")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "cli_s", role_name="cli", role_profile="coder", parent_session="coord", subagent_id="sa-b1")
    bus.roster_upsert(conn, sid, "docs_s", role_name="docs", role_profile="documenter", parent_session="coord", subagent_id="sa-b2")
    bus.roster_park(conn, sid, "cli_s", next_state="waiting")
    bus.roster_park(conn, sid, "docs_s", next_state="waiting")
    bus.close_pooled(db)

    # 1. 6-thread concurrent @mention double-wake race -> exactly 1 winner bumps wake_count
    barrier = threading.Barrier(6)

    def _wake_race(idx: int) -> dict:
        c = bus.connect(db)
        try:
            barrier.wait(timeout=10)
            return loop_driver.wake_teammate(
                "sw_b",
                sid,
                "cli_s",
                f"fix bug #{idx}",
                conn=c,
                by_session="coord",
                reason="mention",
                bypass_breaker=True,
            )
        finally:
            bus.close_pooled(db)

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = [f.result(timeout=10) for f in [pool.submit(_wake_race, i) for i in range(6)]]
    woke_winners = [o for o in outcomes if o.get("woke")]
    assert len(woke_winners) == 1
    assert any(o.get("race_loser") or o.get("steered") or o.get("queued") for o in outcomes if not o.get("woke"))

    c_chk = bus.connect(db)
    assert bus.member_row(c_chk, sid, "cli_s")["wake_count"] == 1

    # 2. @all broadcast queues unread in DB WITHOUT waking parked docs_s
    post_res = json.loads(tools.hive_post({"scope_id": sid, "body": "@all release freeze", "kind": "info"}, session_id="coord"))
    assert post_res["ok"] is True
    assert "wake_results" not in post_res and "to_sessions" not in post_res
    assert post_res.get("woke", []) == []
    assert bus.member_row(c_chk, sid, "docs_s")["state"] == "waiting"
    assert bus.unread_mentions_for(c_chk, sid, "docs_s", include_broadcast=False) == []
    assert len(bus.unread_mentions_for(c_chk, sid, "docs_s", include_broadcast=True)) == 1


def test_scenario_c_exact_once_ticketed_steer_and_missed_steer_tail_drain(v71_env, monkeypatch):
    _, _, conn, _ = v71_env
    sc = bus.scope_open(conn, root_swarm_id="sw_c", owner_session="coord", tier="B", vision_anchor="Scenario C", scope_id="sw_c")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "cli_c", role_name="cli", role_profile="coder", parent_session="coord", subagent_id="sa-c")

    # Two concurrent steers arrive while cli_c is active: m1 consumed mid-turn, m2 missed on final 0-tool turn
    m1 = bus.post_msg(conn, sid, "coord", "coordinator", "steer", "@cli fix lint", to_session="cli_c")
    m2 = bus.post_msg(conn, sid, "coord", "coordinator", "steer", "@cli also add test", to_session="cli_c")
    fake_child = _FakeTicketedChild(consumed_tickets={m1})
    loop_driver.register_active_child(sid, "cli_c", fake_child, subagent_id="sa-c")
    assert loop_driver.steer_or_wake_active_runner(sid, "cli_c", "@cli fix lint", ticket=m1) is True
    assert loop_driver.steer_or_wake_active_runner(sid, "cli_c", "@cli also add test", ticket=m2) is True

    woke_calls: list[tuple[str, str]] = []
    seq_before_wake: list[int] = []
    orig_wake = loop_driver.wake_teammate

    def _spy_wake(root_id, scope_id, target_session, wakeup_text, **kwargs):
        seq_before_wake.append(int(bus.member_row(conn, sid, "cli_c")["last_wake_seq"] or 0))
        woke_calls.append((target_session, wakeup_text))
        return orig_wake(root_id, scope_id, target_session, wakeup_text, **kwargs)

    monkeypatch.setattr(loop_driver, "wake_teammate", _spy_wake)

    # _on_subagent_stop withdraws steer tickets -> last_wake_seq advances to m1 (NOT m2!),
    # so roster_park sees m2 unread and triggers ONE follow-up wake containing m2 only;
    # [WAKE8-01] delegate_task.continue then advances last_wake_seq to m2 so m2 never replays.
    init._on_subagent_stop(parent_session_id="coord", child_session_id="cli_c", child_role="cli", child_status="completed")
    m_row = bus.member_row(conn, sid, "cli_c")
    assert seq_before_wake == [m1]
    assert m_row["last_wake_seq"] == m2
    assert len(woke_calls) == 1
    assert f"#{m2}" in woke_calls[0][1]
    assert f"#{m1}" not in woke_calls[0][1]


def test_scenario_d_ping_pong_loop_breaker_escalates_to_coordinator(v71_env):
    _, _, conn, _ = v71_env
    sc = bus.scope_open(conn, root_swarm_id="sw_d", owner_session="coord_d", tier="B", vision_anchor="Scenario D", scope_id="sw_d")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "coord_d", role_name="coordinator", role_profile="coordinator", parent_session="coord_d", subagent_id="sa-coord")
    bus.roster_park(conn, sid, "coord_d", next_state="waiting")
    bus.roster_upsert(conn, sid, "cli_d", role_name="cli", role_profile="coder", parent_session="coord_d", subagent_id="sa-cli")
    bus.roster_upsert(conn, sid, "ver_d", role_name="verifier", role_profile="verifier", parent_session="coord_d", subagent_id="sa-ver")
    bus.roster_park(conn, sid, "cli_d", next_state="waiting")
    bus.roster_park(conn, sid, "ver_d", next_state="waiting")

    # 4 alternating peer bounces succeed; 5th trips MAX_PAIR_BOUNCES and wakes @coordinator
    for i in range(loop_driver.MAX_PAIR_BOUNCES):
        sender, target = ("ver_d", "cli_d") if i % 2 == 0 else ("cli_d", "ver_d")
        res = loop_driver.wake_teammate("sw_d", sid, target, f"bounce {i}", conn=conn, by_session=sender, reason="tail_drain")
        assert res["ok"] is True
        bus.roster_park(conn, sid, target, next_state="waiting")

    tripped = loop_driver.wake_teammate("sw_d", sid, "cli_d", "bounce 5", conn=conn, by_session="ver_d", reason="tail_drain")
    assert tripped["ok"] is False
    assert tripped["breaker_tripped"] is True
    # Coordinator was woken & escalation stayed internal (needs_you == False)
    assert bus.member_row(conn, sid, "coord_d")["state"] == "active"
    bs = board_state.state_payload(conn, "sw_d", viewer="coord_d")
    assert bs["awaiting"]["needs_you"] is False
    assert len(bs["awaiting"]["internal_escalations"]) >= 1
    assert bs["awaiting"]["internal_escalations"][-1]["audience"] == "coordinator"


def test_scenario_e_cross_scope_coordinator_wake_in_tree(v71_env):
    _, _, conn, ctx = v71_env
    root = "sw_e"
    bus.scope_open(conn, root_swarm_id=root, owner_session="primary_e", tier="C", vision_anchor="Tier C", scope_id=root)
    # Coordinator sits in root roster, parked in waiting, and owns child scope sw_e:be
    bus.roster_upsert(conn, root, "coord_e", role_name="coordinator", role_profile="coordinator", parent_session="primary_e", subagent_id="sa-ce")
    bus.roster_park(conn, root, "coord_e", next_state="waiting")
    bus.scope_open(conn, root_swarm_id=root, parent_scope_id=root, owner_session="coord_e", tier="B", vision_anchor="Backend", scope_id="sw_e:be")
    bus.roster_upsert(conn, "sw_e:be", "be_coder", role_name="be-coder", role_profile="coder", parent_session="coord_e", subagent_id="sa-be")
    st_be = bus.step_create(conn, "sw_e:be", name="be-api", role_profile="coder", max_attempts=1)
    bus.step_claim_cas(conn, "sw_e:be", "be_coder", role_name="be-coder", step_id=st_be)
    bus.step_submit(conn, "sw_e:be", st_be, "be_coder", "done", summary="v1")

    # Crash on @mention follow-up wave in child scope MUST park in error & wake coord_e in root roster via roster_find_in_tree (NOT ctx.inject_message!)
    ctx.injected.clear()
    init._on_subagent_stop(parent_session_id="coord_e", child_session_id="be_coder", child_role="be-coder", child_status="error")
    assert bus.member_row(conn, "sw_e:be", "be_coder")["state"] == "error"
    coord_row = bus.member_row(conn, root, "coord_e")
    assert coord_row["state"] == "active"
    assert coord_row["wake_count"] == 1
    assert ctx.injected == []


def test_scenario_f_strict_three_tier_escalation_and_needs_you_separation(v71_env):
    _, _, conn, _ = v71_env
    root = "sw_f"
    bus.scope_open(conn, root_swarm_id=root, owner_session="primary_f", tier="C", vision_anchor="Tiered Escalation", scope_id=root)
    bus.roster_upsert(conn, root, "coord_f", role_name="coordinator", role_profile="coordinator", parent_session="primary_f")
    bus.scope_open(conn, root_swarm_id=root, parent_scope_id=root, owner_session="coord_f", tier="B", vision_anchor="Sub", scope_id="sw_f:sub")
    bus.roster_upsert(conn, "sw_f:sub", "w1", role_name="storage", role_profile="coder", parent_session="coord_f")
    st1 = bus.step_create(conn, "sw_f:sub", name="storage-work", role_profile="coder")
    bus.step_claim_cas(conn, "sw_f:sub", "w1", role_name="storage", step_id=st1)

    # 1. Worker attempting to='human' is downgraded to 'coordinator'; needs_you stays False
    esc_w = json.loads(
        tools.hive_escalate(
            {"action": "open", "scope_id": "sw_f:sub", "step_id": st1, "question": "DB port?", "to": "human"},
            session_id="w1",
        )
    )
    assert esc_w["ok"] is True and esc_w["audience"] == "coordinator"

    # 2. Coordinator asking a '?' message or calling action='up' to='human' downgrades to 'primary'; needs_you stays False
    esc_c = json.loads(
        tools.hive_escalate(
            {"action": "up", "scope_id": "sw_f:sub", "step_id": st1, "question": "Should we split modules?", "to": "human"},
            session_id="coord_f",
        )
    )
    assert esc_c["ok"] is True
    esc_c_msg = conn.execute("SELECT audience FROM messages WHERE id=?", (esc_c["message_id"],)).fetchone()
    assert esc_c_msg is not None and esc_c_msg["audience"] == "primary"
    bus.post_msg(conn, root, "coord_f", "coordinator", "info", "Should storage use WAL mode?")

    bs1 = board_state.state_payload(conn, root, viewer="primary_f", scope_id="all")
    assert bs1["awaiting"]["needs_you"] is False
    assert bs1["awaiting"]["human_escalations"] == []
    assert len(bs1["awaiting"]["internal_escalations"]) == 1
    assert bs1["awaiting"]["internal_escalations"][0]["waiting_on"] == "primary"

    # 3. ONLY @primary with to='human' sets awaiting.needs_you == True
    esc_h = json.loads(
        tools.hive_escalate(
            {"action": "open", "scope_id": root, "question": "Approve breaking v2 schema migration?", "to": "human"},
            session_id="primary_f",
        )
    )
    assert esc_h["ok"] is True and esc_h["audience"] == "human"
    bs2 = board_state.state_payload(conn, root, viewer="primary_f", scope_id="all")
    assert bs2["awaiting"]["needs_you"] is True
    assert len(bs2["awaiting"]["human_escalations"]) == 1

    # 4. Closing the root scope suppresses needs_you and internal_escalations
    bus.scope_close(conn, root, closed_by="primary_f", force=True)
    bs_closed = board_state.state_payload(conn, root, viewer="primary_f", scope_id="all")
    assert bs_closed["awaiting"]["needs_you"] is False
    assert bs_closed["awaiting"]["internal_escalations"] == []
    assert bs_closed["awaiting"]["human_escalations"] == []


def test_scenario_g_compaction_tip_session_aliasing_across_all_hooks(v71_env, tmp_path):
    _, _, conn, ctx = v71_env
    src_dir = tmp_path / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    target_ok = src_dir / "app.py"
    outside = tmp_path / "README.md"
    target_ok.write_text("x = 1\n", encoding="utf-8")
    outside.write_text("hi\n", encoding="utf-8")

    sc = bus.scope_open(conn, root_swarm_id="sw_g", owner_session="coord", tier="B", vision_anchor="Compaction Alias", scope_id="sw_g")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "c1", role_name="cli", role_profile="coder", parent_session="coord", allowed_paths=[str(src_dir / "**")])
    st1 = bus.step_create(conn, sid, name="cli-work", role_profile="coder", work_packet={"allowed_paths": [str(src_dir / "**")]}, evidence_cmd="pytest -q")
    bus.step_claim_cas(conn, sid, "c1", role_name="cli", step_id=st1)

    # Fire post_compaction hook rotating c1 -> tip_seg_2
    ctx.hooks["post_compaction"](session_id="tip_seg_2", old_session_id="c1", kind="auto", reason="context_limit")
    row = bus.roster_find_by_session(conn, sid, "tip_seg_2")
    assert row is not None and row["child_session"] == "c1"
    assert row["tip_session_id"] == "tip_seg_2" and row["compaction_count"] == 1

    # 1. pre_tool_call STILL enforces allowed_paths on compacted tip_seg_2
    blocked = ctx.hooks["pre_tool_call"](tool_name="write_file", args={"file_path": str(outside), "content": "x"}, session_id="tip_seg_2")
    assert isinstance(blocked, dict) and blocked.get("action") == "block"

    # 2. post_tool_call + pre_verify + telemetry still track canonical c1 via tip_seg_2
    ctx.hooks["post_tool_call"](tool_name="write_file", args={"file_path": str(target_ok), "content": "x=2\n"}, result={"ok": True}, session_id="tip_seg_2")
    pv_block = ctx.hooks["pre_verify"](session_id="tip_seg_2", coding=True, changed_paths=[str(target_ok)])
    assert pv_block is not None and pv_block.get("action") == "continue"

    ctx.hooks["post_api_request"](session_id="tip_seg_2", model="gpt-5", usage={"input_tokens": 120, "output_tokens": 30, "cost": 0.02})
    telem = init.get_live_telemetry(sid)
    assert "c1" in telem["by_session"]
    assert telem["by_session"]["c1"]["cost_usd"] >= 0.02


def test_scenario_h_multi_turn_pre_verify_and_read_only_turn2_exit(v71_env, tmp_path, monkeypatch):
    _, _, conn, ctx = v71_env
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t.local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    f_py = repo / "app.py"
    f_py.write_text("v = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    sc = bus.scope_open(conn, root_swarm_id="sw_h", owner_session="coord", tier="B", vision_anchor="Turn2 Gate", scope_id="sw_h")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "c_h", role_name="cli", role_profile="coder", parent_session="coord", allowed_paths=[str(repo / "**")])
    st1 = bus.step_create(conn, sid, name="cli-work", role_profile="coder", work_packet={"allowed_paths": [str(repo / "**")]}, evidence_cmd="pytest -q")
    bus.step_claim_cas(conn, sid, "c_h", role_name="cli", step_id=st1)

    # Turn 1: edit -> test -> submit -> park in waiting
    f_py.write_text("v = 2\n", encoding="utf-8")
    ctx.hooks["post_tool_call"](tool_name="terminal", args={"command": "pytest -q", "workdir": str(repo)}, result={"returncode": 0, "output": "1 passed"}, session_id="c_h")
    tools.hive_submit({"scope_id": sid, "step_id": st1, "status": "done", "summary": "v2", "files_changed": ["app.py"]}, session_id="c_h")
    init._on_subagent_stop(parent_session_id="coord", child_session_id="c_h", child_role="cli", child_status="completed")
    assert bus.member_row(conn, sid, "c_h")["state"] == "waiting"

    # Wake for Turn 2 (@mention wave, no active step)
    loop_driver.wake_teammate("sw_h", sid, "c_h", "@cli quick check or fix", conn=conn, by_session="coord", reason="mention")

    # 1. Read-only Turn 2 Q&A exits with 0 friction
    assert ctx.hooks["pre_verify"](session_id="c_h", coding=True, changed_paths=[]) is None

    # 2. Mutating Turn 2 via terminal edit ONLY (empty changed_paths from Hermes core!)
    f_py.write_text("v = 3\n", encoding="utf-8")
    init._invalidate_git_sha_cache(str(repo))
    ctx.hooks["post_tool_call"](tool_name="terminal", args={"command": "python -c \"open('app.py','w').write('v = 3\\n')\"", "workdir": str(repo)}, result={"returncode": 0, "output": ""}, session_id="c_h")

    # Turn 1 delta must NOT satisfy Turn 2 edits -> pre_verify MUST block even with changed_paths=[]!
    blk = ctx.hooks["pre_verify"](session_id="c_h", coding=True, changed_paths=[])
    assert blk is not None and blk["action"] == "continue"

    # Running fresh exit=0 pytest -q in Turn 2 unblocks pre_verify cleanly
    ctx.hooks["post_tool_call"](tool_name="terminal", args={"command": "pytest -q", "workdir": str(repo)}, result={"returncode": 0, "output": "1 passed"}, session_id="c_h")
    assert ctx.hooks["pre_verify"](session_id="c_h", coding=True, changed_paths=[]) is None


def test_scenario_i_anti_self_judge_and_retired_wake_rejection(v71_env):
    _, db, conn, _ = v71_env
    sc = bus.scope_open(conn, root_swarm_id="sw_i", owner_session="owner_i", tier="B", vision_anchor="Anti Self Judge", scope_id="sw_i")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "coder_i", role_name="cli", role_profile="coder", parent_session="owner_i")
    bus.roster_upsert(conn, sid, "docs_i", role_name="docs", role_profile="documenter", parent_session="owner_i")
    bus.roster_upsert(conn, sid, "ver_i", role_name="verifier", role_profile="verifier", parent_session="owner_i")
    st1 = bus.step_create(conn, sid, name="build", role_profile="coder")
    bus.step_claim_cas(conn, sid, "coder_i", role_name="cli", step_id=st1)

    # Anti-self-judge: coder (even pre-delta!), documenter, and scope owner are rejected
    for bad_judge in ("coder_i", "docs_i", "owner_i"):
        with pytest.raises(ValueError):
            bus.verdict_record(conn, sid, st1, 1, bad_judge, "PASS", "self pass", standalone=True)
    ok_v = bus.verdict_record(conn, sid, st1, 1, "ver_i", "PASS", "verified independently", standalone=True)
    assert ok_v["verdict"] == "PASS"

    # Retired teammate cannot be woken via wake_teammate, hive_post, or POST /say
    bus.roster_retire(conn, sid, "coder_i", summary="done", fail_waiting=False)
    wk_res = loop_driver.wake_teammate("sw_i", sid, "coder_i", "wake up", conn=conn, by_session="owner_i")
    assert wk_res["ok"] is False and wk_res.get("retired") is True

    post_res = json.loads(tools.hive_post({"scope_id": sid, "body": "@cli fix again", "to": "cli"}, session_id="owner_i"))
    assert post_res["ok"] is False and "retired" in post_res["error"].lower()

    say_res = plugin_api.say(
        {"viewer": "owner_i", "swarm": "sw_i", "action": "wake", "to": "cli", "body": "wake up"},
        request=_host_req("owner_i"),
    )
    assert say_res["ok"] is False and ("retired" in say_res["error"].lower() or "no live" in say_res["error"].lower())


def test_scenario_j_claim_release_on_park_reacquire_and_crash_recovery(v71_env, tmp_path):
    _, _, conn, _ = v71_env
    src_a = str(tmp_path / "src" / "a.py")
    sc = bus.scope_open(conn, root_swarm_id="sw_j", owner_session="coord_j", tier="B", vision_anchor="Claims & Crash", scope_id="sw_j")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "coord_j", role_name="coordinator", role_profile="coordinator", parent_session="coord_j", subagent_id="sa-cj")
    bus.roster_park(conn, sid, "coord_j", next_state="waiting")
    bus.roster_upsert(conn, sid, "c1", role_name="c1", role_profile="coder", parent_session="coord_j", subagent_id="sa-c1", allowed_paths=[src_a])
    bus.roster_upsert(conn, sid, "c2", role_name="c2", role_profile="coder", parent_session="coord_j", subagent_id="sa-c2", allowed_paths=[src_a])
    st1 = bus.step_create(conn, sid, name="s1", role_profile="coder", work_packet={"allowed_paths": [src_a]})
    bus.step_claim_cas(conn, sid, "c1", role_name="c1", step_id=st1)
    assert bus.claim_upsert(conn, sid, src_a, "c1")["ok"] is True

    # 1. Clean park releases claim -> sibling c2 acquires immediately without 600s deadlock
    bus.step_submit(conn, sid, st1, "c1", "done", summary="ok")
    init._on_subagent_stop(parent_session_id="coord_j", child_session_id="c1", child_role="c1", child_status="completed")
    assert bus.open_claims(conn, sid) == []
    assert bus.claim_upsert(conn, sid, src_a, "c2")["ok"] is True

    # 2. While c2 holds src_a, waking c1 surfaces claim conflict note; after c2 parks, c1 re-acquires src_a cleanly!
    wk_conflict = loop_driver.wake_teammate("sw_j", sid, "c1", "need src/a.py", conn=conn, by_session="coord_j", reason="reassigned")
    assert wk_conflict["ok"] is True
    bus.roster_park(conn, sid, "c1", next_state="waiting")
    init._on_subagent_stop(parent_session_id="coord_j", child_session_id="c2", child_role="c2", child_status="completed")
    assert bus.open_claims(conn, sid) == []
    wk_clean = loop_driver.wake_teammate("sw_j", sid, "c1", "now free", conn=conn, by_session="coord_j", reason="reassigned")
    assert wk_clean["ok"] is True
    assert any(cl["holder_session"] == "c1" for cl in bus.open_claims(conn, sid))

    # 3. Crash auto-recovery: c1 crashes on @mention follow-up wave -> state='error', claims released, coord_j auto-woken, resumable in-place
    bus.claim_upsert(conn, sid, src_a, "c1")
    init._on_subagent_stop(parent_session_id="coord_j", child_session_id="c1", child_role="c1", child_status="error")
    assert bus.member_row(conn, sid, "c1")["state"] == "error"
    assert bus.open_claims(conn, sid) == []
    assert bus.member_row(conn, sid, "coord_j")["state"] == "active"
    wk_recover = loop_driver.wake_teammate("sw_j", sid, "c1", "retry fix", conn=conn, by_session="coord_j", reason="retry")
    assert wk_recover["ok"] is True and bus.member_row(conn, sid, "c1")["state"] == "active"


def test_scenario_k_scope_close_cascade_guards_and_cleanup(v71_env):
    _, _, conn, _ = v71_env
    root = "sw_k"
    bus.scope_open(conn, root_swarm_id=root, owner_session="primary_k", tier="C", vision_anchor="Root K", scope_id=root)
    bus.scope_open(conn, root_swarm_id=root, parent_scope_id=root, owner_session="coord_k", tier="B", vision_anchor="Child K", scope_id="sw_k:sub")
    bus.roster_upsert(conn, "sw_k:sub", "w1", role_name="worker", role_profile="coder", parent_session="coord_k")
    bus.roster_park(conn, "sw_k:sub", "w1", next_state="waiting")
    bus.claim_upsert(conn, "sw_k:sub", "src/x.py", "w1")
    st_p = bus.step_create(conn, "sw_k:sub", name="pending-step", role_profile="coder")
    esc = bus.escalation_open(conn, "sw_k:sub", asked_by="w1", question="blocked?")

    # 1. force=False refuses while open child scope exists
    refused = bus.scope_close(conn, root, closed_by="primary_k", force=False)
    assert refused["ok"] is False and refused["closed"] is False
    assert "sw_k:sub" in refused.get("open_children", [])

    # 2. force=True closes child bottom-up, retires w1, clears claims, auto-resolves escalation, skips pending step
    res = bus.scope_close(conn, root, closed_by="primary_k", force=True)
    assert res["closed"] is True
    assert bus.scope_get(conn, "sw_k:sub")["state"] == "closed"
    assert bus.scope_get(conn, root)["state"] == "closed"
    assert bus.member_row(conn, "sw_k:sub", "w1")["state"] == "dormant"
    assert bus.open_claims(conn, "sw_k:sub") == []
    st_row = conn.execute("SELECT status FROM steps WHERE step_id=?", (st_p,)).fetchone()
    assert st_row["status"] == "skipped"
    esc_msg = conn.execute("SELECT resolved_by, resolved_ts FROM messages WHERE id=?", (esc["message_id"],)).fetchone()
    assert esc_msg["resolved_by"] == "scope_closed" and esc_msg["resolved_ts"] is not None
    # Waking teammate in closed scope fails cleanly
    assert loop_driver.wake_teammate(root, "sw_k:sub", "w1", "hi", conn=conn)["ok"] is False


def test_scenario_l_boot_reconcile_legacy_ro_migration_and_say_wake_retire_graph(v71_env, tmp_path):
    _, db, conn, _ = v71_env

    # 1. Boot reconciliation flips stale spawning/active rows to waiting and clears stale claims
    bus.scope_open(conn, root_swarm_id="sw_l", owner_session="primary_l", tier="B", vision_anchor="Boot & API", scope_id="sw_l")
    bus.roster_upsert(conn, "sw_l", "stale_a", role_name="cli", role_profile="coder", parent_session="primary_l")
    bus.roster_try_reserve_spawn(conn, "sw_l", "docs", "documenter", "stale_sp", parent_session="primary_l")
    bus.claim_upsert(conn, "sw_l", "src/stale.py", "stale_a")
    old_ts = time.time() - 120.0
    conn.execute("UPDATE roster SET last_seen_ts=?, started_ts=? WHERE scope_id='sw_l'", (old_ts, old_ts))
    conn.commit()
    fixed = bus.reconcile_stale_active_on_boot(conn, time.time())
    assert fixed == 2
    assert bus.member_row(conn, "sw_l", "stale_a")["state"] == "waiting"
    assert bus.open_claims(conn, "sw_l") == []

    # 2. Exact 16-route surface preserved (/artifact & /attachment for v10 media; /brief & /campaign/control for v18; /audit/verify & /approvals/resolve for v19; /replay, /fork, /flamegraph for v20; /swarms for v25.2 history); POST /say handles wake + reply_to_seq resolve + retire
    assert {r.path for r in plugin_api.router.routes} - {"/{unmatched_path:path}"} == {"/telemetry", "/state", "/events", "/ws", "/say", "/transcript", "/artifact", "/attachment", "/brief", "/campaign/control", "/audit/verify", "/approvals/resolve", "/replay", "/fork", "/flamegraph", "/swarms", "/swarms/detail", "/swarms/pin", "/outbox", "/room-settings", "/plugin-config", "/artifact/inline-edit", "/ui"}  # typed 405/404 fallback excluded
    esc = bus.escalation_open(conn, "sw_l", asked_by="stale_a", question="Use JSONL?")
    wake_say = plugin_api.say(
        {
            "viewer": "primary_l",
            "swarm": "sw_l",
            "action": "wake",
            "to": "cli",
            "body": "Yes, use JSONL",
            "reply_to_seq": esc["message_id"],
        },
        request=_host_req("primary_l"),
    )
    assert wake_say["ok"] is True
    assert wake_say["woke"] is True
    assert wake_say["resolved"] is True
    assert bus.member_row(conn, "sw_l", "stale_a")["state"] == "active"
    assert conn.execute("SELECT resolved_ts FROM messages WHERE id=?", (esc["message_id"],)).fetchone()["resolved_ts"] is not None

    retire_say = plugin_api.say(
        {"viewer": "primary_l", "swarm": "sw_l", "action": "retire", "to": "cli"}, request=_host_req("primary_l")
    )
    assert retire_say["ok"] is True and retire_say["retired"] is True
    assert bus.member_row(conn, "sw_l", "stale_a")["state"] == "retired"

    # 3. Graph includes @primary authority node when distinct from coordinator + multi-mention to_ids
    bus.scope_open(conn, root_swarm_id="sw_g2", owner_session="prim_g2", tier="C", vision_anchor="Graph", scope_id="sw_g2")
    bus.roster_upsert(conn, "sw_g2", "coord_g2", role_name="coordinator", role_profile="coordinator", parent_session="prim_g2")
    bus.roster_upsert(conn, "sw_g2", "cli_g2", role_name="cli", role_profile="coder", parent_session="coord_g2")
    bus.roster_upsert(conn, "sw_g2", "docs_g2", role_name="docs", role_profile="documenter", parent_session="coord_g2")
    bus.post_msg(conn, "sw_g2", "prim_g2", "primary", "steer", "@coordinator align team", to_session="coord_g2")
    bus.post_msg(conn, "sw_g2", "coord_g2", "coordinator", "info", "@cli and @docs sync README")
    p_g2 = board_state.state_payload(conn, "sw_g2", viewer="prim_g2")
    assert any(n.get("is_authority") and n.get("id") == "prim_g2" for n in p_g2["graph"]["nodes"])
    multi_ev = [ev for ev in p_g2["graph"]["timeline"]["events"] if "sync README" in ev["summary"]][0]
    assert set(multi_ev["to_ids"]) >= {"cli_g2", "docs_g2"}

    # 4. Unmigrated v7.0 DB opened ?mode=ro works in board_state without OperationalError, then upgrades losslessly on connect()
    legacy_path = tmp_path / "legacy_v7.db"
    lc = sqlite3.connect(str(legacy_path))
    lc.executescript(
        """
        PRAGMA user_version = 7;
        CREATE TABLE scopes (
            scope_id TEXT PRIMARY KEY, root_swarm_id TEXT NOT NULL, parent_scope_id TEXT,
            parent_step_id INTEGER, scope_path TEXT NOT NULL DEFAULT '/', depth INTEGER NOT NULL DEFAULT 0,
            owner_session TEXT NOT NULL DEFAULT '', tier TEXT NOT NULL DEFAULT 'B',
            vision_anchor_json TEXT NOT NULL DEFAULT '{}', plan_json TEXT NOT NULL DEFAULT '{}',
            loop_spec_json TEXT NOT NULL DEFAULT '{}', max_members INTEGER NOT NULL DEFAULT 0,
            state TEXT NOT NULL DEFAULT 'open', created_ts REAL NOT NULL,
            closed_ts REAL, closed_by TEXT, summary TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE steps (
            step_id INTEGER PRIMARY KEY AUTOINCREMENT, scope_id TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '', role_profile TEXT NOT NULL DEFAULT 'coder',
            kind TEXT NOT NULL DEFAULT 'lane', status TEXT NOT NULL DEFAULT 'pending',
            attempt INTEGER NOT NULL DEFAULT 1, max_attempts INTEGER NOT NULL DEFAULT 2,
            depends_on_json TEXT NOT NULL DEFAULT '[]', work_packet_json TEXT NOT NULL DEFAULT '{}',
            requires_verdict INTEGER NOT NULL DEFAULT 0, evidence_cmd TEXT NOT NULL DEFAULT '',
            git_base_sha TEXT NOT NULL DEFAULT '', child_session TEXT, subagent_id TEXT,
            lane_key TEXT, started_ts REAL, ended_ts REAL, escalation_json TEXT
        );
        CREATE TABLE roster (
            scope_id TEXT NOT NULL, child_session TEXT NOT NULL, subagent_id TEXT,
            role_name TEXT NOT NULL DEFAULT '', role_profile TEXT NOT NULL DEFAULT 'coder',
            parent_session TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
            provider TEXT NOT NULL DEFAULT '', worktree_path TEXT NOT NULL DEFAULT '',
            ephemeral INTEGER NOT NULL DEFAULT 1, state TEXT NOT NULL DEFAULT 'active',
            channels TEXT NOT NULL DEFAULT '*', started_ts REAL NOT NULL,
            last_seen_ts REAL, stopped_ts REAL,
            PRIMARY KEY (scope_id, child_session)
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, scope_id TEXT NOT NULL,
            sender_session TEXT NOT NULL DEFAULT '', sender_name TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL DEFAULT 'info', body TEXT NOT NULL, to_session TEXT,
            channel TEXT NOT NULL DEFAULT 'main', verdict_of_step INTEGER NOT NULL DEFAULT 0,
            verdict_of_attempt INTEGER NOT NULL DEFAULT 0, steer_delivered_ts REAL, ts REAL NOT NULL
        );
        CREATE TABLE cursors (scope_id TEXT NOT NULL, child_session TEXT NOT NULL, channel TEXT NOT NULL DEFAULT '*', last_read INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (scope_id, child_session, channel));
        CREATE TABLE claims (scope_id TEXT NOT NULL, item TEXT NOT NULL, holder_session TEXT NOT NULL, lease_gen INTEGER NOT NULL DEFAULT 1, expires_ts REAL NOT NULL, heartbeat_ts REAL, ts REAL NOT NULL, PRIMARY KEY (scope_id, item));
        CREATE TABLE artifacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, scope_id TEXT NOT NULL,
            step_id INTEGER NOT NULL DEFAULT 0, attempt INTEGER NOT NULL DEFAULT 1,
            name TEXT NOT NULL, type TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',
            meta_json TEXT NOT NULL DEFAULT '{}', git_tree_sha TEXT NOT NULL DEFAULT '',
            producer_session TEXT NOT NULL, created_ts REAL NOT NULL,
            UNIQUE (scope_id, producer_session, step_id, name, attempt)
        );
        INSERT INTO scopes VALUES ('sw_leg','sw_leg',NULL,NULL,'/',0,'own_leg','B','{"goal":"Legacy"}','{}','{}',0,'closed',1.0,2.0,'own_leg','');
        INSERT INTO roster VALUES ('sw_leg','w_leg','','legacy-coder','coder','own_leg','','','',1,'idle','*',1.0,2.0,2.0);
        INSERT INTO messages(scope_id,sender_session,sender_name,kind,body,to_session,channel,ts)
            VALUES ('sw_leg','w_leg','legacy-coder','need_decision','Old bug?','own_leg','main',1.5);
        """
    )
    lc.commit()
    lc.close()

    ro_conn = sqlite3.connect(f"file:{legacy_path}?mode=ro", uri=True)
    ro_conn.row_factory = sqlite3.Row
    try:
        seq = board_state.head_seq_for_root(ro_conn, "sw_leg")
        assert seq
        leg_payload = board_state.state_payload(ro_conn, "sw_leg", viewer="own_leg")
        assert leg_payload["awaiting"]["needs_you"] is False
        assert leg_payload["members"][0]["group"] == "retired"
    finally:
        ro_conn.close()

    # Now writable connect upgrades columns losslessly
    bus.close_pooled(str(legacy_path))
    rw_conn = bus.connect(str(legacy_path))
    try:
        cols_r = {r[1] for r in rw_conn.execute("PRAGMA table_info(roster)").fetchall()}
        assert {"tip_session_id", "wake_count", "allowed_paths_json"} <= cols_r
        assert rw_conn.execute("SELECT COUNT(*) FROM messages WHERE scope_id='sw_leg'").fetchone()[0] == 1
    finally:
        bus.close_pooled(str(legacy_path))



def test_orbital_drift_1_hermes_kwarg_binding_and_max_iterations(v71_env):
    import inspect

    parent_stub = SimpleNamespace(max_iterations=300)
    kw = loop_driver._build_child_kwargs(
        goal="Build physics",
        context="Context",
        toolsets=["swarm-leaf", "swarm-collab", "file", "terminal"],
        model="gemini-flash",
        parent_agent=parent_stub,
        subagent_id="sa-od-1",
        session_id="sess-od-1",
    )
    assert kw["task_index"] == 0
    assert kw["max_iterations"] >= 250

    try:
        from agent.subagents.results import _build_child_preserving_parent_tools
        from agent.subagents.spawn import _build_child_agent
    except ImportError:
        return

    sig_wrap = inspect.signature(_build_child_preserving_parent_tools)
    sig_wrap.bind(**kw)
    sig_inner = inspect.signature(_build_child_agent)
    valid_kw = {k: v for k, v in kw.items() if k in sig_inner.parameters}
    sig_inner.bind(**valid_kw)


def test_orbital_drift_2_cross_process_pid_and_active_sessions_boot_reconcile_protection(v71_env):
    import sys as _sys

    _, _, conn, _ = v71_env
    sc = bus.scope_open(conn, root_swarm_id="sw_od2", owner_session="coord", tier="B", vision_anchor="Boot PID", scope_id="sw_od2")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "live_pid", role_name="sim", role_profile="coder", parent_session="coord")
    bus.roster_upsert(conn, sid, "live_mem", role_name="render", role_profile="coder", parent_session="coord")
    bus.roster_upsert(conn, sid, "dead_pid", role_name="wiring", role_profile="coder", parent_session="coord")
    old_ts = time.time() - 300.0
    sibling_proc = subprocess.Popen([_sys.executable, "-c", "import time; time.sleep(10)"])
    try:
        conn.execute(
            "UPDATE roster SET owner_pid=?, started_ts=?, last_seen_ts=? WHERE scope_id=? AND child_session='live_pid'",
            (int(sibling_proc.pid), old_ts, old_ts, sid),
        )
        conn.execute(
            "UPDATE roster SET owner_pid=99999999, started_ts=?, last_seen_ts=? WHERE scope_id=? AND child_session='live_mem'",
            (old_ts, old_ts, sid),
        )
        conn.execute(
            "UPDATE roster SET owner_pid=99999999, started_ts=?, last_seen_ts=? WHERE scope_id=? AND child_session='dead_pid'",
            (old_ts, old_ts, sid),
        )
        conn.commit()

        reconciled = bus.reconcile_stale_active_on_boot(conn, time.time(), active_sessions={"live_mem"})
        assert reconciled == 1
        assert bus.member_row(conn, sid, "live_pid")["state"] == "active"
        assert bus.member_row(conn, sid, "live_mem")["state"] == "active"
        assert bus.member_row(conn, sid, "dead_pid")["state"] == "waiting"
    finally:
        sibling_proc.terminate()
        sibling_proc.wait(timeout=5)


def test_orbital_drift_3_anti_self_mention_in_step_submit_and_post_msg(v71_env):
    _, _, conn, _ = v71_env
    sc = bus.scope_open(conn, root_swarm_id="sw_od3", owner_session="coord_od3", tier="B", vision_anchor="No self wake", scope_id="sw_od3")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "sim_s", role_name="sim", role_profile="coder", parent_session="coord_od3")
    st1 = bus.step_create(conn, sid, name="sim", role_profile="coder")
    bus.step_claim_cas(conn, sid, "sim_s", role_name="sim", step_id=st1)

    sub = bus.step_submit(conn, sid, st1, "sim_s", "done", summary="@sim lane complete and verified")
    assert sub["ok"] is True
    last_msg = conn.execute("SELECT sender_session, to_session, body FROM messages WHERE scope_id=? ORDER BY id DESC LIMIT 1", (sid,)).fetchone()
    assert last_msg["sender_session"] == "sim_s"
    assert last_msg["to_session"] is None

    # Appears in @coordinator's hive_inbox instead of being hidden in sim_s -> sim_s!
    inbox_coord = json.loads(tools.hive_inbox({"scope_id": sid}, session_id="coord_od3"))
    assert inbox_coord["ok"] is True
    assert any("@sim lane complete" in m["body"] for m in inbox_coord["messages"])

    # Direct post_msg with only self-mention also leaves to_session=None
    mid_self = bus.post_msg(conn, sid, "sim_s", "sim", "info", "@sim note to future self")
    row_self = conn.execute("SELECT to_session FROM messages WHERE id=?", (mid_self,)).fetchone()
    assert row_self["to_session"] is None


def test_orbital_drift_4_relative_allowed_paths_on_absolute_project_root_paths(v71_env, tmp_path, monkeypatch):
    _, _, conn, ctx = v71_env
    home_cwd = tmp_path / "home"
    proj_root = tmp_path / "Temp" / "orbital-drift-game"
    (home_cwd).mkdir(parents=True, exist_ok=True)
    (proj_root / "tools").mkdir(parents=True, exist_ok=True)
    (proj_root / "src" / "render").mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(home_cwd)

    sc = bus.scope_open(conn, root_swarm_id="sw_od4", owner_session="coord_od4", tier="B", vision_anchor="Paths", scope_id="sw_od4")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "smoke_s", role_name="smoke", role_profile="coder", parent_session="coord_od4", allowed_paths=["tools/"])
    st1 = bus.step_create(
        conn,
        sid,
        name="smoke",
        role_profile="coder",
        work_packet={"objective": f"Project root: {proj_root} — run browser smoke", "allowed_paths": ["tools/"]},
    )
    bus.step_claim_cas(conn, sid, "smoke_s", role_name="smoke", step_id=st1)

    allowed_target = str(proj_root / "tools" / "browser-smoke.mjs")
    denied_target = str(proj_root / "src" / "render" / "ui.js")
    assert ctx.hooks["pre_tool_call"](tool_name="write_file", args={"file_path": allowed_target, "content": "// ok"}, session_id="smoke_s") is None
    blocked = ctx.hooks["pre_tool_call"](tool_name="write_file", args={"file_path": denied_target, "content": "// bad"}, session_id="smoke_s")
    assert isinstance(blocked, dict) and blocked.get("action") == "block"


def test_orbital_drift_5_primary_iron_wall_and_leaf_delegate_task_ban(v71_env, tmp_path):
    _, _, conn, ctx = v71_env
    sc = bus.scope_open(conn, root_swarm_id="sw_od5", owner_session="prim_od5", tier="B", vision_anchor="Iron Wall", scope_id="sw_od5")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "coord_od5", role_name="coordinator", role_profile="coordinator", parent_session="prim_od5")
    bus.roster_upsert(conn, sid, "render_od5", role_name="render", role_profile="coder", parent_session="coord_od5")

    # Primary blocked from write_file, patch, browser_exec, mutating/QA terminal, and direct leaf hive_spawn
    b_write = ctx.hooks["pre_tool_call"](tool_name="write_file", args={"file_path": str(tmp_path / "CONTRACT.md"), "content": "x"}, session_id="prim_od5")
    b_patch = ctx.hooks["pre_tool_call"](tool_name="patch", args={"path": str(tmp_path / "app.js")}, session_id="prim_od5")
    b_browser = ctx.hooks["pre_tool_call"](tool_name="browser_exec", args={"action": "navigate"}, session_id="prim_od5")
    b_term = ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": "python -m http.server 8123"}, session_id="prim_od5")
    for blk in (b_write, b_patch, b_browser, b_term):
        assert isinstance(blk, dict) and blk.get("action") == "block"

    sp_leaf = json.loads(tools.hive_spawn({"scope_id": sid, "name": "rogue", "role_profile": "coder", "goal": "Bypass"}, session_id="prim_od5"))
    assert sp_leaf["ok"] is False and "coordinator" in sp_leaf["error"].lower()

    # Leaf coder blocked from delegate_task
    b_del = ctx.hooks["pre_tool_call"](tool_name="delegate_task", args={"goal": "sneaky child"}, session_id="render_od5")
    assert isinstance(b_del, dict) and b_del.get("action") == "block"


def test_orbital_drift_6_pinned_active_turn_epoch_prevents_double_submit(v71_env, tmp_path, monkeypatch):
    _, _, conn, ctx = v71_env
    repo = tmp_path / "od_repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t.local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    f_js = repo / "sim.js"
    f_js.write_text("export const x = 1;\n", encoding="utf-8")
    subprocess.run(["git", "add", "sim.js"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    monkeypatch.chdir(repo)

    sc = bus.scope_open(conn, root_swarm_id="sw_od6", owner_session="coord_od6", tier="B", vision_anchor="Pinned Epoch", scope_id="sw_od6")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "sim_od6", role_name="sim", role_profile="coder", parent_session="coord_od6", allowed_paths=[str(repo / "**")])
    st1 = bus.step_create(conn, sid, name="sim", role_profile="coder", work_packet={"allowed_paths": [str(repo / "**")]}, evidence_cmd="node --check sim.js")
    bus.step_claim_cas(conn, sid, "sim_od6", role_name="sim", step_id=st1)
    ctx.hooks["subagent_start"](parent_session_id="coord_od6", child_session_id="sim_od6", child_role="sim")

    # Simulate mid-Turn-1 wake_count bump while Turn 1 is still active
    conn.execute("UPDATE roster SET wake_count=wake_count+2 WHERE scope_id=? AND child_session='sim_od6'", (sid,))
    conn.commit()

    f_js.write_text("export const x = 2;\n", encoding="utf-8")
    init._invalidate_git_sha_cache(str(repo))
    ctx.hooks["post_tool_call"](tool_name="terminal", args={"command": "node --check sim.js", "workdir": str(repo)}, result={"returncode": 0, "output": ""}, session_id="sim_od6")
    tools.hive_submit({"scope_id": sid, "step_id": st1, "status": "done", "summary": "done", "files_changed": ["sim.js"]}, session_id="sim_od6")

    # pre_verify MUST accept Turn-1 evidence + submit despite mid-turn wake_count bump
    assert ctx.hooks["pre_verify"](session_id="sim_od6", coding=True, changed_paths=[str(f_js)]) is None


def test_orbital_drift_7_ui_api_all_scope_workstreams_hex_and_clean_objectives(v71_env, tmp_path):
    _, _, conn, _ = v71_env
    root = "sw_od7"
    bus.scope_open(conn, root_swarm_id=root, owner_session="prim_od7", tier="B", vision_anchor="Orbital Drift", scope_id=root)
    bus.roster_upsert(conn, root, "coord_od7", role_name="coordinator", role_profile="coordinator", parent_session="prim_od7")
    bus.roster_upsert(conn, root, "sim_od7", role_name="sim", role_profile="coder", parent_session="coord_od7")
    bus.roster_upsert(conn, root, "render_od7", role_name="render", role_profile="coder", parent_session="coord_od7")
    bus.roster_upsert(conn, root, "wiring_od7", role_name="wiring", role_profile="coder", parent_session="coord_od7")

    st_c = bus.step_create(conn, root, name="coordinator", role_profile="coordinator", work_packet={"objective": "Coordinate build"})
    bus.step_claim_cas(conn, root, "coord_od7", role_name="coordinator", step_id=st_c)
    shared_prefix = f"Project root: {(tmp_path / 'orbital-drift-game').as_posix()} (vanilla ES modules, no build step). "
    for sess, name, lane_desc in (
        ("sim_od7", "sim", "LANE @sim — physics + state simulation"),
        ("render_od7", "render", "LANE @render — visuals + DOM shell"),
        ("wiring_od7", "wiring", "LANE @wiring — audio + main loop glue"),
    ):
        st = bus.step_create(conn, root, name=name, role_profile="coder", work_packet={"objective": shared_prefix + lane_desc})
        bus.step_claim_cas(conn, root, sess, role_name=name, step_id=st)

    # Create state.db messages for sim_od7 so /transcript?scope_id=all returns real entries
    sdb = sqlite3.connect(str(tmp_path / "state.db"))
    sdb.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, model TEXT)")
    sdb.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, tool_name TEXT, content TEXT, tool_calls TEXT, timestamp REAL)")
    sdb.execute("INSERT INTO sessions VALUES ('sim_od7', 'gpt-5')")
    sdb.execute("INSERT INTO messages(session_id, role, tool_name, content, tool_calls, timestamp) VALUES ('sim_od7', 'assistant', '', 'Built sim', '', 1.0)")
    sdb.commit()
    sdb.close()

    tr = plugin_api.transcript(viewer="prim_od7", member="sim_od7", scope_id="all")
    assert tr["ok"] is True and tr["count"] == 1

    bus.roster_park(conn, root, "sim_od7", next_state="waiting")
    say_all = plugin_api.say(
        {"viewer": "prim_od7", "swarm": root, "scope_id": "all", "action": "wake", "to": "sim", "body": "Check orbit"},
        request=_host_req("prim_od7"),
    )
    assert say_all["ok"] is True and say_all["woke"] is True

    p = board_state.state_payload(conn, root, viewer="prim_od7", scope_id="all")
    ws_titles = [w["title"] for w in p["overview"]["workstreams"]]
    assert "CLI & Interface" not in ws_titles
    assert "Briefing & Architecture" not in ws_titles
    assert "Core & Logic" in ws_titles
    assert "UI & Design" in ws_titles
    assert "Integration & Ops" in ws_titles

    # Empty coordinator cluster excluded from graph.clusters
    cluster_titles = [c["title"] for c in p["graph"]["clusters"]]
    assert "Briefing & Architecture" not in cluster_titles

    # Project root boilerplate stripped from member objectives
    by_name = {m["name"]: m for m in p["members"]}
    assert not by_name["render"]["objective"].startswith("Project root:")
    assert "visuals + DOM shell" in by_name["render"]["objective"]


def test_orbital_drift_8_native_swarm_skill_exists_and_installs():
    import subprocess as _sp
    import sys as _sys

    repo_root = Path(__file__).resolve().parent.parent
    skill_md = repo_root / "skills" / "swarm" / "SKILL.md"
    assert skill_md.is_file()
    txt = skill_md.read_text(encoding="utf-8")
    assert "name: swarm" in txt
    assert "Primary Iron Wall" not in txt
    assert "hive_spawn" in txt and "hive_scope" in txt
    assert "Leave implementation edits" in txt

    proc = _sp.run(
        [_sys.executable, str(repo_root / "scripts" / "dev-link.py"), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "--link" in proc.stdout.lower() and "--verify" in proc.stdout.lower()



def test_wave_d1_bug_b_owner_only_scope_close_and_closed_scope_guards(v71_env):
    _, _, conn, _ = v71_env
    root = "sw_bugb"
    bus.scope_open(conn, root_swarm_id=root, owner_session="prim_b", tier="C", vision_anchor="Root B", scope_id=root)
    bus.roster_upsert(conn, root, "coord_b", role_name="coordinator", role_profile="coordinator", parent_session="prim_b")
    bus.roster_upsert(conn, root, "ver_b", role_name="verifier", role_profile="verifier", parent_session="coord_b")
    bus.scope_open(conn, root_swarm_id=root, parent_scope_id=root, owner_session="coord_b", tier="B", vision_anchor="Child B", scope_id="sw_bugb:sub")
    bus.roster_upsert(conn, "sw_bugb:sub", "w_b", role_name="cli", role_profile="coder", parent_session="coord_b")

    # 1. Non-owner leaf teammate is refused from closing root scope (owner or active coordinator allowed in v10)
    bad_close = json.loads(tools.hive_scope({"action": "close", "scope_id": root, "force": True}, session_id="ver_b"))
    assert bad_close["ok"] is False and "owner" in bad_close["error"].lower()
    assert bus.scope_get(conn, root)["state"] == "open"
    assert bus.member_row(conn, root, "ver_b")["state"] == "active"

    # 2. @coordinator CAN close its own depth=1 child scope
    sub_close = json.loads(tools.hive_scope({"action": "close", "scope_id": "sw_bugb:sub", "force": True}, session_id="coord_b"))
    assert sub_close["ok"] is True and bus.scope_get(conn, "sw_bugb:sub")["state"] == "closed"

    # 3. Ancestor @primary CAN force-close a child scope, and root owner closes root scope cleanly
    bus.scope_open(conn, root_swarm_id=root, parent_scope_id=root, owner_session="coord_b", tier="B", vision_anchor="Child B2", scope_id="sw_bugb:sub2")
    anc_close = json.loads(tools.hive_scope({"action": "close", "scope_id": "sw_bugb:sub2", "force": True}, session_id="prim_b"))
    assert anc_close["ok"] is True and bus.scope_get(conn, "sw_bugb:sub2")["state"] == "closed"

    root_close = json.loads(tools.hive_scope({"action": "close", "scope_id": root, "force": True}, session_id="prim_b"))
    assert root_close["ok"] is True and bus.scope_get(conn, root)["state"] == "closed"

    # 4. Closed-scope guards on hive_post and hive_spawn return closed errors; removed action='plan' rejects cleanly
    p_closed = json.loads(tools.hive_post({"scope_id": root, "body": "@verifier check", "to": "verifier"}, session_id="prim_b"))
    assert p_closed["ok"] is False and "already closed" in p_closed["error"].lower()
    sp_closed = json.loads(tools.hive_spawn({"scope_id": root, "name": "late", "role": "coder", "brief": "Late work"}, session_id="prim_b"))
    assert sp_closed["ok"] is False and "closed" in sp_closed["error"].lower()
    pl_closed = json.loads(tools.hive_scope({"action": "plan", "scope_id": root, "steps": [{"name": "late", "role_profile": "coder"}]}, session_id="prim_b"))
    assert pl_closed["ok"] is False and "action must be one of" in pl_closed["error"].lower()


def test_wave_d1_bug_c_rich_wait_payload_and_fast_error_wakeup(v71_env):
    _, db, conn, _ = v71_env
    sid = "sw_bugc"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_c", tier="B", vision_anchor="Rich Wait", scope_id=sid)
    bus.roster_upsert(conn, sid, "sim_c", role_name="sim", role_profile="coder", parent_session="prim_c")
    # The worker's route upward is its coordinator; it must never wake the root Primary session.
    bus.roster_upsert(conn, sid, "coord_c", role_name="coordinator", role_profile="coordinator", parent_session="prim_c")
    st1 = bus.step_create(conn, sid, name="sim", role_profile="coder")
    bus.step_claim_cas(conn, sid, "sim_c", role_name="sim", step_id=st1)

    # 1. Wildcard wait wakes on new message and returns rich change_reason, head_seq, members, and new_messages with resolved from/to
    def _post_soon() -> None:
        time.sleep(0.15)
        c2 = bus.connect(db)
        try:
            bus.post_msg(c2, sid, "sim_c", "", "info", "@coordinator physics ready", to_session="coord_c")
            loop_driver.signal_board_event()
        finally:
            bus.close_pooled(db)

    t1 = threading.Thread(target=_post_soon, daemon=True)
    t1.start()
    w_res = json.loads(tools.hive_wake({"scope_id": sid, "target": "*", "action": "wait", "timeout_s": 4}, session_id="prim_c"))
    t1.join(timeout=5)
    assert w_res["ok"] is True and w_res["timed_out"] is False
    assert w_res["change_reason"] in ("new_messages", "step_changed")
    assert w_res["head_seq"] > 0
    assert any(m["name"] == "sim" for m in w_res["members"])
    assert any(m["from"] == "sim" and m["to"] == "coordinator" and "physics ready" in m["preview"] for m in w_res["new_messages"])

    # 2. Targeted wait breaks immediately (< 2s) when roster.state flips to 'error' even while steps.status == 'active'
    def _flip_error() -> None:
        time.sleep(0.15)
        c2 = bus.connect(db)
        try:
            bus.roster_park(c2, sid, "sim_c", next_state="error")
            loop_driver.signal_board_event()
        finally:
            bus.close_pooled(db)

    t2 = threading.Thread(target=_flip_error, daemon=True)
    t2.start()
    t0 = time.monotonic()
    err_wait = json.loads(tools.hive_wake({"scope_id": sid, "target": "sim", "action": "wait", "timeout_s": 5}, session_id="prim_c"))
    elapsed = time.monotonic() - t0
    t2.join(timeout=5)
    assert err_wait["ok"] is True and err_wait["timed_out"] is False
    assert err_wait["change_reason"] == "member_error"
    assert elapsed < 2.0


def test_wave_d1_bug_d_resolved_verdict_and_status_names_and_member_counts(v71_env):
    _, _, conn, _ = v71_env
    sid = "sw_bugd"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_d", tier="B", vision_anchor="Resolved Names", scope_id=sid)
    bus.roster_upsert(conn, sid, "sim_d", role_name="sim", role_profile="coder", parent_session="prim_d")
    bus.roster_upsert(conn, sid, "20261207_042720_0_7b3843", role_name="verifier", role_profile="verifier", parent_session="prim_d")
    bus.roster_update_tip(conn, "20261207_042720_0_7b3843", "tip_ver_d")
    st1 = bus.step_create(conn, sid, name="sim", role_profile="coder")
    bus.step_claim_cas(conn, sid, "sim_d", role_name="sim", step_id=st1)

    # 1. verdict_record via tip_session_id records resolved sender_name='verifier' (not raw suffix)
    bus.verdict_record(conn, sid, st1, 1, "tip_ver_d", "PASS", "verified cleanly", standalone=True)
    v_msg = conn.execute("SELECT sender_name FROM messages WHERE scope_id=? AND kind='verdict' ORDER BY id DESC LIMIT 1", (sid,)).fetchone()
    assert v_msg["sender_name"] == "verifier"

    # 2. Legacy raw suffix row '0_7b3843' is resolved via roster in hive_scope(status, include_messages=True) + member_counts present
    bus.post_msg(conn, sid, "20261207_042720_0_7b3843", "0_7b3843", "info", "All checks green", to_session="sim_d")
    st_out = json.loads(tools.hive_scope({"action": "status", "scope_id": sid, "include_messages": True}, session_id="prim_d"))
    assert st_out["ok"] is True
    assert st_out["member_counts"]["active"] == 2
    assert any(m.get("from") == "verifier" and m.get("to") == "sim" for m in st_out["messages"])


def test_wave_d1_bug_e_intentional_cancel_and_retire_skip_crash_retry(v71_env):
    _, _, conn, ctx = v71_env
    sid = "sw_buge"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="coord_e", tier="B", vision_anchor="Intentional Cancel", scope_id=sid)
    bus.roster_upsert(conn, sid, "render_e", role_name="render", role_profile="coder", parent_session="coord_e", subagent_id="sa-re")
    bus.roster_upsert(conn, sid, "smoke_e", role_name="smoke", role_profile="coder", parent_session="coord_e", subagent_id="sa-sm")
    st_r = bus.step_create(conn, sid, name="render", role_profile="coder", max_attempts=2)
    bus.step_claim_cas(conn, sid, "render_e", role_name="render", step_id=st_r)
    st_s = bus.step_create(conn, sid, name="smoke", role_profile="coder", max_attempts=2)
    bus.step_claim_cas(conn, sid, "smoke_e", role_name="smoke", step_id=st_s)

    # 1. wake_member(action='cancel') -> _on_subagent_stop('interrupted') parks waiting, skips step (no attempt=2, no 'failed', no 'error')
    bus.claim_upsert(conn, sid, "src/render/ui.js", "render_e")
    c_out = json.loads(tools.hive_wake({"scope_id": sid, "target": "render", "action": "cancel", "message": "stop turn"}, session_id="coord_e"))
    assert c_out["ok"] is True and c_out["cancelled"] is True
    ctx.hooks["subagent_stop"](
        parent_session_id="coord_e",
        child_session_id="render_e",
        child_role="render",
        child_status="interrupted",
        child_summary="interrupted_by_system(subagent_cancellation_requested)",
    )
    assert bus.member_row(conn, sid, "render_e")["state"] == "waiting"
    r_step = conn.execute("SELECT status, attempt FROM steps WHERE step_id=?", (st_r,)).fetchone()
    assert r_step["status"] == "cancelled" and r_step["attempt"] == 1
    assert bus.open_claims(conn, sid) == []

    # 2. wake_member(action='retire') -> _on_subagent_stop('interrupted') ends in 'retired', step 'skipped', no crash retry
    r_out = json.loads(tools.hive_wake({"scope_id": sid, "target": "smoke", "action": "retire", "reason": "done"}, session_id="coord_e"))
    assert r_out["ok"] is True
    ctx.hooks["subagent_stop"](
        parent_session_id="coord_e",
        child_session_id="smoke_e",
        child_role="smoke",
        child_status="interrupted",
        child_summary="interrupted_by_system(subagent_cancellation_requested)",
    )
    assert bus.member_row(conn, sid, "smoke_e")["state"] == "retired"
    s_step = conn.execute("SELECT status, attempt FROM steps WHERE step_id=?", (st_s,)).fetchone()
    assert s_step["status"] == "skipped" and s_step["attempt"] == 1


def test_wave_d1_bug_f_wake_teammate_advances_wake_seq_no_phantom_tail_wake(v71_env, monkeypatch):
    _, _, conn, ctx = v71_env
    sid = "sw_bugf"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="coord_f", tier="B", vision_anchor="Advance Wake Seq", scope_id=sid)
    bus.roster_upsert(
        conn,
        sid,
        "ver_f",
        role_name="verifier",
        role_profile="verifier",
        parent_session="coord_f",
        subagent_id="sa-vf",
        goal="Verify build",
        endpoint="openrouter",
    )
    bus.roster_park(conn, sid, "ver_f", next_state="waiting")

    m_steer = bus.post_msg(conn, sid, "coord_f", "coordinator", "steer", "@verifier check build", to_session="ver_f")
    monkeypatch.setattr(loop_driver, "_can_persistent_resume", lambda *a, **kw: True)
    monkeypatch.setattr(
        loop_driver,
        "_submit_persistent_child_turn",
        lambda **kw: {"ok": True, "queued": True, "mode": "persistent_runner"},
    )

    wk = loop_driver.wake_teammate(sid, sid, "ver_f", "@verifier check build", ctx=ctx, conn=conn, by_session="coord_f", ticket=m_steer)
    assert wk["ok"] is True and wk["woke"] is True
    assert bus.member_row(conn, sid, "ver_f")["last_wake_seq"] >= m_steer
    assert conn.execute("SELECT steer_delivered_ts FROM messages WHERE id=?", (m_steer,)).fetchone()["steer_delivered_ts"] is not None

    # Subsequent park must see ZERO phantom unread mentions and ZERO spurious follow-up tail wake
    park_res = bus.roster_park(conn, sid, "ver_f", next_state="waiting")
    assert park_res["unread_mentions"] == []


def test_wave_d1_bug_g_dev_null_allow_and_sleep_execute_code_iron_wall(v71_env):
    _, _, conn, ctx = v71_env
    sid = "sw_bugg"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_g", tier="B", vision_anchor="Iron Wall Polish", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_g", role_name="coordinator", role_profile="coordinator", parent_session="prim_g")
    bus.roster_upsert(conn, sid, "ver_g", role_name="verifier", role_profile="verifier", parent_session="coord_g")

    # 1. Read-only /dev/null, $null, NUL redirects are ALLOWED for both Primary (with team) and @verifier
    for caller in ("prim_g", "ver_g"):
        for cmd in ("ls -la src 2>/dev/null", "git status 2> $null", "dir src 2> NUL"):
            assert ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": cmd}, session_id=caller) is None, (caller, cmd)

    # Unsafe redirects stay BLOCKED
    for caller in ("prim_g", "ver_g"):
        for bad_cmd in ("ls > /dev/nullfoo", "echo hi > out.txt"):
            blk = ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": bad_cmd}, session_id=caller)
            assert isinstance(blk, dict) and blk.get("action") == "block", (caller, bad_cmd)

    # 2. Primary Iron Wall blocks sleep, Start-Sleep, and execute_code when team exists
    for blocked_tool, blocked_args in (
        ("terminal", {"command": "sleep 45; ls -la"}),
        ("terminal", {"command": "Start-Sleep 30"}),
        ("execute_code", {"code": "open('hack.txt','w').write('x')"}),
    ):
        blk = ctx.hooks["pre_tool_call"](tool_name=blocked_tool, args=blocked_args, session_id="prim_g")
        assert isinstance(blk, dict) and blk.get("action") == "block", (blocked_tool, blocked_args)
