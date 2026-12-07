"""v8.2.0 Google-Swarm Anti-Stall Watchdog, Step-Hijack Guard, Grant-Paths, AST Inspector & Verifier Fallback Suite."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from _kit import load

bus = load("bus")
event_hub = load("event_hub")
loop_driver = load("loop_driver")
tools = load("tools")
init = load("__init__")
watchdog = load("watchdog")


class _FakeCtx:
    def __init__(self, config: dict | None = None):
        self.config = config or {}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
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

    def on_unload(self, fn):
        self.unload_callbacks.append(fn)

    def inject_message(self, content, *, session_key=""):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        self.dispatched.append((name, dict(args or {})))
        return json.dumps({"ok": True, "subagent_id": f"sub_{len(self.dispatched)}"})


@pytest.fixture
def v82_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    watchdog.reset_state_for_tests()
    loop_driver.reset_runtime_for_start()
    ctx = _FakeCtx({"claims_enforce": "refuse", "max_members": 10})
    init.register(ctx)
    tools.set_ctx(ctx)
    conn = bus.connect(db)
    yield tmp_path, db, conn, ctx
    watchdog.reset_state_for_tests()
    bus.close_pooled(db)
    event_hub.EVENT_HUB.shutdown()
    loop_driver.shutdown_runtime()


def test_v82_step_hijack_lane_alignment_and_coord_root_claim(v82_env):
    tmp_path, _, conn, ctx = v82_env
    sid = "sw-v82hijack"
    proj_dir = (tmp_path / "volt-proj").resolve()
    proj_dir.mkdir(parents=True, exist_ok=True)

    bus.scope_open(
        conn,
        root_swarm_id=sid,
        owner_session="prim_h",
        tier="C",
        vision_anchor="Volt Cascade",
        scope_id=sid,
        scope_path=str(proj_dir),
    )

    # 1. Spawning @coordinator with allowed_paths=[project_root] MUST NOT bind directory claims blocking child spawns.
    sp_coord = json.loads(
        tools.hive_spawn(
            {
                "scope_id": sid,
                "name": "coordinator",
                "role_profile": "coordinator",
                "goal": "Coordinate project cleanly",
                "allowed_paths": [str(proj_dir)],
            },
            session_id="prim_h",
        )
    )
    assert sp_coord["ok"] is True
    coord_step = int(sp_coord["step_id"])
    assert conn.execute("SELECT COUNT(*) FROM claims WHERE scope_id=? AND holder_session!=''", (sid,)).fetchone()[0] == 0

    coord_sid = "coord_h"
    bus.roster_upsert(conn, sid, coord_sid, role_name="coordinator", role_profile="coordinator", parent_session="prim_h")
    conn.execute("UPDATE steps SET child_session=?, status='active' WHERE scope_id=? AND step_id=?", (coord_sid, sid, coord_step))
    conn.commit()

    # 2. Coordinator MUST NOT reuse its own active step_id or terminal/mismatched step_ids for worker spawns.
    bad_active = json.loads(
        tools.hive_spawn(
            {"scope_id": sid, "step_id": coord_step, "name": "engine", "role_profile": "coder", "goal": "Physics"},
            session_id=coord_sid,
        )
    )
    assert bad_active["ok"] is False

    bad_role = loop_driver.spawn_step(ctx, conn, sid, coord_step, caller_session=coord_sid, role_profile="coder", lane_key="engine")
    assert bad_role["ok"] is False

    # Completed or skipped step MUST be rejected unconditionally even AFTER assignee retires.
    st_done = bus.step_create(conn, sid, name="old-worker", role_profile="coder", work_packet={"objective": "Old"})
    bus.roster_upsert(conn, sid, "old_w", role_name="old-worker", role_profile="coder", parent_session=coord_sid)
    bus.step_claim_cas(conn, sid, "old_w", role_name="old-worker", step_id=st_done)
    bus.step_submit(conn, sid, st_done, "old_w", status="done", summary="Done", files_changed=[])
    bus.roster_retire(conn, sid, "old_w", fail_waiting=False)
    bad_done_tool = json.loads(
        tools.hive_spawn({"scope_id": sid, "step_id": st_done, "name": "hijack", "role_profile": "coder", "goal": "No"}, session_id=coord_sid)
    )
    assert bad_done_tool["ok"] is False
    bad_done_drv = loop_driver.spawn_step(ctx, conn, sid, st_done, caller_session=coord_sid, role_profile="coder", lane_key="hijack")
    assert bad_done_drv["ok"] is False

    st_skip = bus.step_create(conn, sid, name="skip-worker", role_profile="coder", work_packet={"objective": "Skip"})
    conn.execute("UPDATE steps SET status='skipped' WHERE scope_id=? AND step_id=?", (sid, st_skip))
    conn.commit()
    assert json.loads(tools.hive_spawn({"scope_id": sid, "step_id": st_skip, "name": "x", "role_profile": "coder", "goal": "No"}, session_id=coord_sid))["ok"] is False

    # Waiting step with live assignee rejects mismatched lane/role hijack.
    st_wait = bus.step_create(conn, sid, name="lane-w", role_profile="coder", work_packet={"objective": "Wait"})
    bus.roster_upsert(conn, sid, "w_wait", role_name="lane-w", role_profile="coder", parent_session=coord_sid)
    bus.step_claim_cas(conn, sid, "w_wait", role_name="lane-w", step_id=st_wait)
    conn.execute("UPDATE steps SET status='waiting' WHERE scope_id=? AND step_id=?", (sid, st_wait))
    bus.roster_park(conn, sid, "w_wait", next_state="waiting")
    conn.commit()
    assert json.loads(tools.hive_spawn({"scope_id": sid, "step_id": st_wait, "name": "other-name", "role_profile": "designer", "goal": "No"}, session_id=coord_sid))["ok"] is False

    # 3. Omitting step_id creates distinct worker steps inside project_root without root claim deadlock and non-shifted lane=.
    sp_eng = json.loads(
        tools.hive_spawn(
            {
                "scope_id": sid,
                "name": "engine",
                "role_profile": "coder",
                "goal": "Build engine",
                "allowed_paths": [str(proj_dir / "src/engine.py")],
            },
            session_id=coord_sid,
        )
    )
    sp_shn = json.loads(
        tools.hive_spawn(
            {
                "scope_id": sid,
                "name": "shine",
                "role_profile": "designer",
                "goal": "Build UI",
                "allowed_paths": [str(proj_dir / "src/shine.py")],
            },
            session_id=coord_sid,
        )
    )
    assert sp_eng["ok"] is True and sp_shn["ok"] is True
    assert sp_eng["step_id"] != coord_step and sp_shn["step_id"] not in (coord_step, sp_eng["step_id"])
    pkt_eng = loop_driver.compile_work_packet(conn, sid, sp_eng["step_id"])
    pkt_shn = loop_driver.compile_work_packet(conn, sid, sp_shn["step_id"])
    assert "lane=engine" in pkt_eng and "lane=shine" in pkt_shn
    assert "lane=engine" in str(ctx.dispatched[-2][1]["tasks"][0]["context"])
    assert "lane=shine" in str(ctx.dispatched[-1][1]["tasks"][0]["context"])
    assert sp_eng["role_profile"] == "coder" and sp_shn["role_profile"] == "designer"


def test_v82_verifier_gate_retired_coord_fallback_m3_and_m9(v82_env, monkeypatch):
    tmp_path, _, conn, ctx = v82_env
    sid = "sw-v82ver"
    proj_dir = (tmp_path / "volt-cascade").resolve()
    (proj_dir / "_verify").mkdir(parents=True, exist_ok=True)
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_v", tier="C", vision_anchor="Verify", scope_id=sid, scope_path=str(proj_dir))

    # Retired coordinator scenario (Volt Cascade): standalone verifier MUST pass gate_eval and wake @primary!
    bus.roster_upsert(conn, sid, "coord_v", role_name="coordinator", role_profile="coordinator", parent_session="prim_v")
    bus.roster_retire(conn, sid, "coord_v", fail_waiting=False)
    bus.roster_upsert(conn, sid, "ver_v", role_name="verifier", role_profile="verifier", parent_session="prim_v")

    cmd_expected = f"ls '{proj_dir}/_verify' | wc -l"
    st_ver = bus.step_create(
        conn,
        sid,
        name="verifier",
        role_profile="verifier",
        requires_verdict=1,
        evidence_cmd=cmd_expected,
        work_packet={"objective": "Verify app", "acceptance_cmd": cmd_expected, "cwd": str(proj_dir)},
    )
    bus.step_claim_cas(conn, sid, "ver_v", role_name="verifier", step_id=st_ver)
    conn.execute(
        "INSERT INTO artifacts (scope_id, step_id, attempt, name, type, body, meta_json, producer_session, created_ts) VALUES (?, ?, 1, 'ev_ver', 'evidence', '4', ?, 'ver_v', ?)",
        (sid, st_ver, json.dumps({"command": f"cd '{proj_dir}' && ls _verify | wc -l", "returncode": 0}), time.time()),
    )
    conn.commit()

    sub = json.loads(
        tools.hive_submit(
            {"scope_id": sid, "step_id": st_ver, "status": "done", "summary": "All checks verified PASS", "verdict": "PASS"},
            session_id="ver_v",
        )
    )
    assert sub["ok"] is True
    ge = bus.gate_eval(conn, sid, st_ver)
    assert ge["ok"] is True and ge["evidence_ok"] is True and ge["verdict_ok"] is True
    assert any(sk == "prim_v" for sk, _ in ctx.injected), "Expected retired-coordinator fallback wake to @primary"

    # M3: non-writer researcher crash triggers retry instead of silent failed strand
    sid_m3 = "sw-v82m3"
    bus.scope_open(conn, root_swarm_id=sid_m3, owner_session="prim_m3", tier="B", vision_anchor="M3", scope_id=sid_m3)
    bus.roster_upsert(conn, sid_m3, "res_m3", role_name="scout", role_profile="researcher", parent_session="prim_m3")
    st_res = bus.step_create(conn, sid_m3, name="scout", role_profile="researcher", work_packet={"objective": "Investigate"})
    bus.step_claim_cas(conn, sid_m3, "res_m3", role_name="scout", step_id=st_res)
    bus.step_submit(conn, sid_m3, st_res, "res_m3", status="failed", summary="Timeout")
    m3_res = loop_driver.on_step_completed(ctx, conn, sid_m3, st_res)
    assert m3_res["ok"] is True and m3_res["action"] != "noop"
    assert bus.step_get(conn, sid_m3, st_res)["attempt"] >= 2

    # Standalone judge spawn forces requires_verdict=0 even if caller passes True
    sp_judge = json.loads(
        tools.hive_spawn(
            {"scope_id": sid_m3, "name": "ver-auto", "role_profile": "verifier", "goal": "Verify standalone", "requires_verdict": True},
            session_id="prim_m3",
        )
    )
    assert sp_judge["ok"] is True
    assert int(bus.step_get(conn, sid_m3, sp_judge["step_id"])["requires_verdict"] or 0) == 0

    # M9: cooldown-deferred wake persists pending_wake=1 BEFORE timer start
    bus.roster_upsert(conn, sid, "w_cd", role_name="coder-cd", role_profile="coder", parent_session="prim_v")
    conn.execute("UPDATE roster SET wake_count=2, state='waiting', last_turn_end_ts=?, last_seen_ts=? WHERE scope_id=? AND child_session='w_cd'", (time.time(), time.time(), sid))
    conn.commit()
    try:
        cd_res = loop_driver.wake_teammate(sid, sid, "w_cd", "Keep going", ctx=ctx, conn=conn, reason="followup")
        assert cd_res["ok"] is True and cd_res.get("deferred_cooldown") is True
        assert int(bus.member_row(conn, sid, "w_cd")["pending_wake"] or 0) == 1
    finally:
        loop_driver._cancel_cooldown_timer(sid, "w_cd")


def test_v82_stale_notice_preservation_and_inbox_privacy(v82_env):
    _, _, conn, ctx = v82_env
    sid = "sw-v82esc"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_e", tier="B", vision_anchor="Esc", scope_id=sid)
    bus.roster_upsert(conn, sid, "w_shine", role_name="shine", role_profile="designer", parent_session="prim_e")
    bus.roster_upsert(conn, sid, "w_other", role_name="engine", role_profile="coder", parent_session="prim_e")
    bus.roster_upsert(conn, sid, "w_late", role_name="scribe", role_profile="documenter", parent_session="prim_e")
    st_s = bus.step_create(conn, sid, name="shine", role_profile="designer", work_packet={"objective": "UI"})
    bus.step_claim_cas(conn, sid, "w_shine", role_name="shine", step_id=st_s)

    # 1. Worker opens escalation AND posts distinct unread need_decision report (msg 1141 scenario).
    esc = bus.escalation_open(conn, sid, step_id=st_s, asked_by="w_shine", question="Allow README?", audience="primary")
    rep = bus.post_msg(conn, sid, "w_shine", "shine", "need_decision", "[SHINE LANE DONE + 2 BLOCKERS] Balance report")
    # Authority reply resolves the escalation, NOT unread rep!
    bus.escalation_resolve_for_session(conn, sid, "w_shine", "prim_e")
    rep_row = conn.execute("SELECT resolved_ts FROM messages WHERE id=?", (rep.id,)).fetchone()
    assert rep_row["resolved_ts"] is None

    # Pre-LLM stale check allows unread need_decision report while blocking resolved [Escalation ...] wrapper.
    unread_notice = f"[swarm-notice scope={sid} bseq={rep.board_seq} msg_id={rep.id} step={st_s}] [SHINE LANE DONE]"
    assert ctx.hooks["pre_llm_call"](session_id="prim_e", platform="cli", user_message=unread_notice) is None
    esc_notice = f"[swarm-notice scope={sid} bseq={esc['board_seq']} msg_id={esc['message_id']} step={st_s}] [Escalation #1] Q"
    blk = ctx.hooks["pre_llm_call"](session_id="prim_e", platform="cli", user_message=esc_notice)
    assert isinstance(blk, dict) and blk.get("action") == "block"

    # Explicit self-resolved report IS blocked as stale on replay.
    bus.escalation_resolve_msg(conn, sid, rep.id, "prim_e")
    blk_self = ctx.hooks["pre_llm_call"](session_id="prim_e", platform="cli", user_message=unread_notice)
    assert isinstance(blk_self, dict) and blk_self.get("action") == "block"

    # 2. Late-joiner hive_inbox(since_seq=0) returns prior broadcast, NEVER private direct DMs to another teammate.
    bus.post_msg(conn, sid, "w_shine", "shine", "info", "Public architecture summary")
    bus.post_msg(conn, sid, "prim_e", "primary", "info", "Private DM for engine only", to_session="w_other")
    inbox_res = json.loads(tools.hive_inbox({"scope_id": sid, "since_seq": 0}, session_id="w_late"))
    assert inbox_res["ok"] is True
    bodies = [m["body"] for m in inbox_res["messages"]]
    assert "Public architecture summary" in bodies
    assert "Private DM for engine only" not in bodies


def test_v82_grant_paths_auth_validation_and_windows_primary_guard(v82_env):
    tmp_path, _, conn, ctx = v82_env
    sid = "sw-v82gp"
    ws = (tmp_path / "app").resolve()
    (ws / "src" / "sub").mkdir(parents=True, exist_ok=True)
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_gp", tier="B", vision_anchor="Grants", scope_id=sid, scope_path=str(ws))
    bus.roster_upsert(conn, sid, "coord_gp", role_name="coordinator", role_profile="coordinator", parent_session="prim_gp")
    bus.roster_upsert(conn, sid, "c1_gp", role_name="coder1", role_profile="coder", parent_session="coord_gp", allowed_paths=["src/a.py"])
    bus.roster_upsert(conn, sid, "c2_gp", role_name="coder2", role_profile="coder", parent_session="coord_gp", allowed_paths=["src/b.py"])
    bus.roster_upsert(conn, sid, "ver_gp", role_name="verifier", role_profile="verifier", parent_session="coord_gp")
    bus.roster_upsert(conn, sid, "c_ro", role_name="coder-ro", role_profile="coder", parent_session="coord_gp", allowed_paths=["src/c.py"])
    st_ro = bus.step_create(conn, sid, name="coder-ro", role_profile="coder", work_packet={"objective": "RO", "read_only": True})
    bus.step_claim_cas(conn, sid, "c_ro", role_name="coder-ro", step_id=st_ro)
    bus.claim_upsert(conn, sid, str(ws / "src/b.py"), "c2_gp")

    # 1. Valid authority grant_paths via hive_post(kind='steer') & hive_wake(action='steer') widens write gate
    gp_post = json.loads(
        tools.hive_post(
            {"scope_id": sid, "to": "coder1", "kind": "steer", "body": "Also update extra.py", "grant_paths": ["src/extra.py"]},
            session_id="coord_gp",
        )
    )
    assert gp_post["ok"] is True
    assert "src/extra.py" in json.loads(bus.member_row(conn, sid, "c1_gp")["allowed_paths_json"])
    assert ctx.hooks["pre_tool_call"](tool_name="write_file", args={"path": str(ws / "src/extra.py"), "content": "x"}, session_id="c1_gp") is None

    bus.roster_park(conn, sid, "c1_gp", next_state="waiting")
    gp_wake = json.loads(
        tools.hive_wake(
            {"scope_id": sid, "target": "coder1", "action": "steer", "message": "Also update more.py", "grant_paths": ["src/more.py"]},
            session_id="coord_gp",
        )
    )
    assert gp_wake["ok"] is True
    assert "src/more.py" in json.loads(bus.member_row(conn, sid, "c1_gp")["allowed_paths_json"])

    # 2. All illegal grant_paths attempts fail cleanly
    assert json.loads(tools.hive_post({"scope_id": sid, "to": "coder1", "kind": "steer", "body": "x", "grant_paths": ["src/z.py"]}, session_id="c2_gp"))["ok"] is False
    assert loop_driver.wake_member(ctx, conn, sid, "coder1", "steer", message="x", by_session="", grant_paths=["src/z.py"])["ok"] is False
    assert json.loads(tools.hive_post({"scope_id": sid, "to": "coder1", "kind": "info", "body": "x", "grant_paths": ["src/z.py"]}, session_id="coord_gp"))["ok"] is False
    assert json.loads(tools.hive_post({"scope_id": sid, "kind": "steer", "body": "@coder1 @coder2 update", "grant_paths": ["src/z.py"]}, session_id="coord_gp"))["ok"] is False

    for bad_path in (
        "src/**",
        "../outside.py",
        "C:/",
        "C:/Windows/System32/evil.dll",
        str((tmp_path / "other_repo" / "a.py").resolve()),
        str(ws / "src/b.py"),
    ):
        r_bad = bus.grant_member_paths(conn, sid, "c1_gp", [bad_path])
        assert r_bad["ok"] is False, f"Expected grant_member_paths rejection for {bad_path!r}"

    assert bus.grant_member_paths(conn, sid, "ver_gp", ["src/z.py"])["ok"] is False
    assert bus.grant_member_paths(conn, sid, "c_ro", ["src/z.py"])["ok"] is False

    # 3. Primary guard catches mixed Windows backslash/case overlap while permitting disjoint specialist
    bus.roster_upsert(conn, sid, "c_src", role_name="src-coder", role_profile="coder", parent_session="coord_gp", allowed_paths=[str(ws / "src")])
    bad_prim = json.loads(
        tools.hive_spawn(
            {"scope_id": sid, "name": "doc1", "role_profile": "documenter", "goal": "Docs", "allowed_paths": [str(ws / "src") + "\\sub\\README.md"]},
            session_id="prim_gp",
        )
    )
    assert bad_prim["ok"] is False
    ok_prim = json.loads(
        tools.hive_spawn(
            {"scope_id": sid, "name": "doc-top", "role_profile": "documenter", "goal": "Docs", "allowed_paths": [str(ws / "docs/README.md")]},
            session_id="prim_gp",
        )
    )
    assert ok_prim["ok"] is True


def test_v82_ast_execute_code_inspector(v82_env):
    tmp_path, _, conn, ctx = v82_env
    sid = "sw-v82ast"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_ast", tier="B", vision_anchor="AST", scope_id=sid)
    bus.roster_upsert(conn, sid, "ver_ast", role_name="verifier", role_profile="verifier", parent_session="prim_ast")
    st_v = bus.step_create(conn, sid, name="verifier", role_profile="verifier", work_packet={"objective": "Verify", "read_only": True})
    bus.step_claim_cas(conn, sid, "ver_ast", role_name="verifier", step_id=st_v)

    bus.roster_upsert(conn, sid, "coder_ast", role_name="coder", role_profile="coder", parent_session="prim_ast", allowed_paths=[str(tmp_path / "src/**")])

    # Safe read-only verifier Python snippets MUST pass!
    for safe_code in (
        "y = 10; recty = 2; recth = 4\nif y > recty+recth-46:\n    pass\n",
        "dx = 200\nif dx > 160:\n    ok = True\n",
        "assert not truncated\n",
        "import sys\nsys.stdout.write('PASS\\n')\n",
        "import subprocess\nsubprocess.run(['node', '--check', 'a.js'], check=True)\n",
    ):
        assert ctx.hooks["pre_tool_call"](tool_name="execute_code", args={"code": safe_code}, session_id="ver_ast") is None

    # Sneaky mutations MUST be blocked for read_only verifier AND out-of-scope writer!
    for evil_code in (
        "with open(str('pwn.py'), 'w') as f:\n    print('pwn', file=f)\n",
        "from pathlib import Path\n(Path('other') / 'outside.py').write_text('x')\n",
        "import sqlite3\nc = sqlite3.connect('other.db')\nc.execute('DELETE FROM items')\n",
        "import zipfile\nzipfile.ZipFile('out.zip', 'w').writestr('a.txt', 'hi')\n",
    ):
        v_res = ctx.hooks["pre_tool_call"](tool_name="execute_code", args={"code": evil_code}, session_id="ver_ast")
        c_res = ctx.hooks["pre_tool_call"](tool_name="execute_code", args={"code": evil_code}, session_id="coder_ast")
        assert isinstance(v_res, dict) and v_res.get("action") == "block", f"Expected read-only block for {evil_code!r}"
        assert isinstance(c_res, dict) and c_res.get("action") == "block", f"Expected scope block for {evil_code!r}"


def test_v82_watchdog_rules_escalation_ladder_and_immunity(v82_env, monkeypatch):
    tmp_path, _, conn, ctx = v82_env
    t_now = time.time()

    # Track real wake calls without launching real threads
    wake_calls: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        loop_driver,
        "wake_teammate",
        lambda *args, **kwargs: wake_calls.append((args, kwargs)) or {"ok": True, "woke": True},
    )

    # --- S1: zombie dead-PID active -> release claims, park roster, retry non-writer step, wake single unsticker
    sid_s1 = "sw-v82s1"
    bus.scope_open(conn, root_swarm_id=sid_s1, owner_session="prim_s1", tier="B", vision_anchor="S1", scope_id=sid_s1)
    conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id=?", (t_now - 200, sid_s1))
    bus.roster_upsert(conn, sid_s1, "coord_s1", role_name="coordinator", role_profile="coordinator", parent_session="prim_s1")
    bus.roster_park(conn, sid_s1, "coord_s1", next_state="waiting")
    bus.roster_upsert(conn, sid_s1, "z_1", role_name="scout-z", role_profile="researcher", parent_session="coord_s1")
    st_z = bus.step_create(conn, sid_s1, name="scout-z", role_profile="researcher", work_packet={"objective": "Scan"})
    bus.step_claim_cas(conn, sid_s1, "z_1", role_name="scout-z", step_id=st_z)
    bus.claim_upsert(conn, sid_s1, str(tmp_path / "src/z.py"), "z_1")
    conn.execute("UPDATE roster SET owner_pid=999998, started_ts=?, last_seen_ts=? WHERE scope_id=? AND child_session='z_1'", (t_now - 100, t_now - 100, sid_s1))
    conn.commit()
    monkeypatch.setattr(loop_driver, "spawn_step", lambda *_a, **_kw: {"ok": True, "launched": True})

    acts_s1 = watchdog.run_once(conn, ctx=ctx, now=t_now, runtime_snapshot={}, live_activity={})
    assert any(a["rule"] == "zombie_active_member" and a["target_session"] == "coord_s1" for a in acts_s1)
    assert bus.member_row(conn, sid_s1, "z_1")["state"] == "waiting"
    assert bus.open_claims(conn, sid_s1) == []
    assert bus.step_get(conn, sid_s1, st_z)["attempt"] >= 2
    bus.scope_close(conn, sid_s1, closed_by="prim_s1", force=True)

    # --- S2a: Volt Cascade replay (all steps done, coord retired, Primary idle) -> [Watchdog: Scope Ready]
    sid_s2a = "sw-v82s2a"
    bus.scope_open(conn, root_swarm_id=sid_s2a, owner_session="prim_2a", tier="C", vision_anchor="Ready", scope_id=sid_s2a)
    conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id=?", (t_now - 200, sid_s2a))
    bus.roster_upsert(conn, sid_s2a, "coord_2a", role_name="coordinator", role_profile="coordinator", parent_session="prim_2a")
    bus.roster_retire(conn, sid_s2a, "coord_2a", fail_waiting=False)
    bus.roster_upsert(conn, sid_s2a, "ver_2a", role_name="verifier", role_profile="verifier", parent_session="prim_2a")
    st_2a = bus.step_create(conn, sid_s2a, name="verifier", role_profile="verifier", work_packet={"objective": "Check"})
    bus.step_claim_cas(conn, sid_s2a, "ver_2a", role_name="verifier", step_id=st_2a)
    bus.verdict_record(conn, sid_s2a, st_2a, 1, "ver_2a", "PASS", "OK", standalone=True)
    bus.roster_park(conn, sid_s2a, "ver_2a", next_state="waiting")
    conn.execute("UPDATE messages SET ts=? WHERE scope_id=?", (t_now - 100, sid_s2a))
    conn.execute("UPDATE roster SET last_turn_end_ts=?, last_seen_ts=? WHERE scope_id=?", (t_now - 100, t_now - 100, sid_s2a))
    conn.commit()
    acts_s2a = watchdog.run_once(conn, ctx=ctx, now=t_now + 60, runtime_snapshot={}, live_activity={})
    assert any(a["rule"] == "all_parked_scope_ready" and a["target_session"] == "prim_2a" for a in acts_s2a)
    assert any("[Watchdog: Scope Ready]" in txt for _, txt in ctx.injected)
    bus.scope_close(conn, sid_s2a, closed_by="prim_2a", force=True)

    # --- S2b: stranded pending step skips spawning/error coords and wakes healthy coordinator (never @all)
    sid_s2b = "sw-v82s2b"
    bus.scope_open(conn, root_swarm_id=sid_s2b, owner_session="prim_2b", tier="B", vision_anchor="Stranded", scope_id=sid_s2b)
    conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id=?", (t_now - 200, sid_s2b))
    bus.roster_upsert(conn, sid_s2b, "coord_bad", role_name="coord-err", role_profile="coordinator", parent_session="prim_2b", state="error")
    bus.roster_upsert(conn, sid_s2b, "coord_good", role_name="coordinator", role_profile="coordinator", parent_session="prim_2b", state="waiting")
    bus.step_create(conn, sid_s2b, name="lane-1", role_profile="coder", work_packet={"objective": "Pending"})
    acts_s2b = watchdog.run_once(conn, ctx=ctx, now=t_now + 60, runtime_snapshot={}, live_activity={})
    assert any(a["rule"] == "all_parked_stranded_steps" and a["target_session"] == "coord_good" for a in acts_s2b)
    assert all(a.get("target_session") != "@all" for a in acts_s2b)
    bus.scope_close(conn, sid_s2b, closed_by="prim_2b", force=True)

    # --- S3 + escalation ladder (worker -> coordinator -> primary -> human_pause) + steer unpause
    sid_s3 = "sw-v82s3"
    bus.scope_open(conn, root_swarm_id=sid_s3, owner_session="prim_s3", tier="B", vision_anchor="Ladder", scope_id=sid_s3)
    conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id=?", (t_now - 300, sid_s3))
    bus.roster_upsert(conn, sid_s3, "coord_s3", role_name="coordinator", role_profile="coordinator", parent_session="prim_s3")
    bus.roster_park(conn, sid_s3, "coord_s3", next_state="waiting")
    bus.roster_upsert(conn, sid_s3, "w_s3", role_name="coder-3", role_profile="coder", parent_session="coord_s3")
    st_s3 = bus.step_create(conn, sid_s3, name="coder-3", role_profile="coder", work_packet={"objective": "Work"})
    bus.step_claim_cas(conn, sid_s3, "w_s3", role_name="coder-3", step_id=st_s3)
    bus.roster_park(conn, sid_s3, "w_s3", next_state="waiting")
    conn.execute("UPDATE roster SET last_turn_end_ts=?, last_seen_ts=? WHERE scope_id=?", (t_now - 120, t_now - 120, sid_s3))
    conn.commit()

    # Worker nudge 1 & 2 -> Coordinator nudge 1 & 2 -> Primary nudge 1 & 2 -> Human Pause!
    a1 = watchdog.run_once(conn, ctx=ctx, now=t_now, runtime_snapshot={}, live_activity={})
    a2 = watchdog.run_once(conn, ctx=ctx, now=t_now + 35, runtime_snapshot={}, live_activity={})
    a3 = watchdog.run_once(conn, ctx=ctx, now=t_now + 100, runtime_snapshot={}, live_activity={})
    a4 = watchdog.run_once(conn, ctx=ctx, now=t_now + 135, runtime_snapshot={}, live_activity={})
    a5 = watchdog.run_once(conn, ctx=ctx, now=t_now + 200, runtime_snapshot={}, live_activity={})
    a6 = watchdog.run_once(conn, ctx=ctx, now=t_now + 235, runtime_snapshot={}, live_activity={})
    a7 = watchdog.run_once(conn, ctx=ctx, now=t_now + 300, runtime_snapshot={}, live_activity={})
    assert a1[0]["target_session"] == "w_s3" and a2[0]["target_session"] == "w_s3"
    assert a3[0]["target_session"] == "coord_s3" and a4[0]["target_session"] == "coord_s3"
    assert a5[0]["target_session"] == "prim_s3" and a6[0]["target_session"] == "prim_s3"
    assert a7[0]["tier"] == "human" and bus.scope_has_open_human_escalation(conn, sid_s3) is True
    # Subsequent sweep with open human escalation MUST stay hands-off (0 actions)
    assert watchdog.run_once(conn, ctx=ctx, now=t_now + 400, runtime_snapshot={}, live_activity={}) == []
    # Primary steer auto-resolves [Watchdog Pause]!
    tools.hive_post({"scope_id": sid_s3, "to": "coder-3", "kind": "steer", "body": "Resume with plan B"}, session_id="prim_s3")
    assert bus.scope_has_open_human_escalation(conn, sid_s3) is False
    bus.scope_close(conn, sid_s3, closed_by="prim_s3", force=True)

    # --- S4 (boot pending_wake waiver + once-per-root replay dedup + unread DM) & S5 (retired holder reassign)
    sid_s4 = "sw-v82s4"
    bus.scope_open(conn, root_swarm_id=sid_s4, owner_session="prim_s4", tier="B", vision_anchor="S4S5", scope_id=sid_s4)
    conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id=?", (t_now - 200, sid_s4))
    bus.roster_upsert(conn, sid_s4, "coord_s4", role_name="coordinator", role_profile="coordinator", parent_session="prim_s4")
    bus.roster_park(conn, sid_s4, "coord_s4", next_state="waiting")
    bus.roster_upsert(conn, sid_s4, "w_pw1", role_name="pw-1", role_profile="coder", parent_session="coord_s4")
    bus.roster_upsert(conn, sid_s4, "w_pw2", role_name="pw-2", role_profile="coder", parent_session="coord_s4")
    bus.roster_upsert(conn, sid_s4, "w_dm", role_name="dm-w", role_profile="coder", parent_session="coord_s4")
    bus.roster_park(conn, sid_s4, "w_pw1", next_state="waiting")
    bus.roster_park(conn, sid_s4, "w_pw2", next_state="waiting")
    bus.roster_park(conn, sid_s4, "w_dm", next_state="waiting")
    conn.execute("UPDATE roster SET pending_wake=1, owner_pid=999997, last_seen_ts=? WHERE scope_id=? AND child_session IN ('w_pw1', 'w_pw2')", (t_now, sid_s4))
    dm_ref = bus.post_msg(conn, sid_s4, "coord_s4", "coordinator", "info", "Direct unread task", to_session="w_dm")
    conn.execute("UPDATE messages SET ts=? WHERE id=?", (t_now - 60, dm_ref.id))
    # Retired or error holder on stale step/message escalation (S5)
    bus.roster_upsert(conn, sid_s4, "bad_holder", role_name="lead-old", role_profile="lead", parent_session="prim_s4")
    bus.roster_retire(conn, sid_s4, "bad_holder", fail_waiting=False)
    bus.roster_upsert(conn, sid_s4, "err_holder", role_name="lead-err", role_profile="lead", parent_session="prim_s4", state="error")
    st_esc = bus.step_create(conn, sid_s4, name="esc-step", role_profile="coder", work_packet={"objective": "Esc"})
    conn.execute(
        "UPDATE steps SET escalation_json=? WHERE scope_id=? AND step_id=?",
        (json.dumps({"state": "open", "holder": "bad_holder", "asked_by": "w_dm", "question": "Need API key", "updated_ts": t_now - 120, "audience": "coordinator"}), sid_s4, st_esc),
    )
    st_esc2 = bus.step_create(conn, sid_s4, name="esc-err", role_profile="coder", work_packet={"objective": "Esc2"})
    conn.execute(
        "UPDATE steps SET escalation_json=? WHERE scope_id=? AND step_id=?",
        (json.dumps({"state": "open", "holder": "err_holder", "asked_by": "w_dm", "question": "Need port", "updated_ts": t_now - 120, "audience": "coordinator"}), sid_s4, st_esc2),
    )
    conn.commit()

    replay_roots: list[str] = []
    monkeypatch.setattr(loop_driver, "replay_pending_wakes", lambda _c, r, **_kw: replay_roots.append(r) or [])
    acts_s45 = watchdog.run_once(conn, ctx=ctx, now=t_now, runtime_snapshot={}, live_activity={})
    assert replay_roots == [sid_s4], "Expected replay_pending_wakes deduplicated once per root_id"
    assert any(a["rule"] == "pending_wake_or_unread_mention" and a["target_session"] == "w_dm" for a in acts_s45)
    assert any(a["rule"] == "stale_non_human_escalation" and a["target_session"] == "coord_s4" for a in acts_s45)
    assert json.loads(bus.step_get(conn, sid_s4, st_esc2)["escalation_json"])["holder"] == "coord_s4"
    bus.scope_close(conn, sid_s4, closed_by="prim_s4", force=True)

    # --- Immunity: closed scope, fresh heartbeat, $0 coordinator with busy worker, legacy non-opt-in, >24h abandoned
    sid_imm = "sw-v82imm"
    bus.scope_open(conn, root_swarm_id=sid_imm, owner_session="prim_im", tier="B", vision_anchor="Immune", scope_id=sid_imm)
    conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id=?", (t_now - 300, sid_imm))
    bus.roster_upsert(conn, sid_imm, "coord_im", role_name="coordinator", role_profile="coordinator", parent_session="prim_im")
    st_c_im = bus.step_create(conn, sid_imm, name="coordinator", role_profile="coordinator", work_packet={"objective": "Lead"})
    bus.step_claim_cas(conn, sid_imm, "coord_im", role_name="coordinator", step_id=st_c_im)
    bus.roster_park(conn, sid_imm, "coord_im", next_state="waiting")
    bus.roster_upsert(conn, sid_imm, "w_busy", role_name="busy-w", role_profile="coder", parent_session="coord_im")
    st_b_im = bus.step_create(conn, sid_imm, name="busy-w", role_profile="coder", work_packet={"objective": "Run"})
    bus.step_claim_cas(conn, sid_imm, "w_busy", role_name="busy-w", step_id=st_b_im)
    conn.execute("UPDATE roster SET last_turn_end_ts=?, last_seen_ts=? WHERE scope_id=?", (t_now - 200, t_now - 200, sid_imm))
    conn.commit()
    assert watchdog.run_once(
        conn,
        ctx=ctx,
        now=t_now,
        runtime_snapshot={"active_sessions": {"w_busy"}},
        live_activity={"w_busy": {"tool": "terminal", "since_ts": t_now - 10, "updated_ts": t_now - 5}},
    ) == []
    bus.scope_close(conn, sid_imm, closed_by="prim_im", force=True)
    assert watchdog.run_once(conn, ctx=ctx, now=t_now, runtime_snapshot={}, live_activity={}) == []

    # Legacy non-opt-in rows & >24h abandoned sw-* row MUST trigger 0 actions!
    bus.scope_open(conn, root_swarm_id="psess-1:pturn-1", owner_session="cli-1", tier="B", vision_anchor="Legacy", scope_id="psess-1:pturn-1")
    bus.scope_open(conn, root_swarm_id="20260930_001", owner_session="cli-2", tier="B", vision_anchor="Legacy", scope_id="20260930_001")
    bus.scope_open(conn, root_swarm_id="sw-abandoned", owner_session="cli-3", tier="B", vision_anchor="Old", scope_id="sw-abandoned")
    conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id IN ('psess-1:pturn-1', '20260930_001')", (t_now - 500,))
    conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id='sw-abandoned'", (t_now - 100000,))
    conn.commit()
    assert watchdog.run_once(conn, ctx=ctx, now=t_now, runtime_snapshot={}, live_activity={}) == []


def test_v82_watchdog_lifecycle_shutdown_and_cold_non_swarm_zero_db(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    watchdog.reset_state_for_tests()
    loop_driver.reset_runtime_for_start()
    ctx = _FakeCtx()

    try:
        # 1. Cold HERMES_HOME: register + prompt section + plain pre_llm_call create 0 DBs and 0 threads
        init.register(ctx)
        assert os.path.exists(db) is False
        for fn in ctx.prompt_sections.values():
            assert fn({"session_id": "cold_plain_cli", "platform": "cli"}) == ""
        assert ctx.hooks["pre_llm_call"](session_id="cold_plain_cli", platform="cli", user_message="hello") is None
        assert os.path.exists(db) is False
        assert watchdog.get_status()["running"] is False

        # 2. DB with ONLY legacy non-opt-in scopes stays dormant (has_open_scopes=False, 0 threads on register)
        conn = bus.connect(db)
        bus.scope_open(conn, root_swarm_id="psess-1:pturn-1", owner_session="cli_leg", tier="B", vision_anchor="Legacy", scope_id="psess-1:pturn-1")
        bus.close_pooled(db)
        assert bus.has_open_scopes(db) is False
        init.register(ctx)
        assert watchdog.get_status()["running"] is False

        # 3. Real sw-* open scope starts daemon thread; stop() joins cleanly; _SHUTTING_DOWN blocks respawn!
        conn = bus.connect(db)
        bus.scope_open(conn, root_swarm_id="sw-v82life", owner_session="prim_l", tier="B", vision_anchor="Live", scope_id="sw-v82life")
        bus.close_pooled(db)
        assert bus.has_open_scopes(db) is True
        assert watchdog.ensure_started(ctx, poll_s=0.15) is True
        assert watchdog.get_status()["running"] is True

        init._shutdown_runtime()
        assert watchdog.get_status()["running"] is False
        assert watchdog.start(ctx, poll_s=0.15) is False
        assert watchdog.ensure_started(ctx, poll_s=0.15) is False
        assert ctx.hooks["pre_llm_call"](session_id="prim_l", platform="cli", user_message="hi") is None
        assert watchdog.get_status()["running"] is False
    finally:
        watchdog.reset_state_for_tests()
        bus.close_pooled(db)
        event_hub.EVENT_HUB.shutdown()
        loop_driver.shutdown_runtime()
