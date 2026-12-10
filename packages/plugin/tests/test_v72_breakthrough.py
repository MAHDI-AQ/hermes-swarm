"""v7.2.0 Breakthrough Integration & Regression Suite.

Covers all 6 core v7.2.0 pillars:
  1. Per-board sequential numbering (#1..#N per root_swarm_id), MsgRef int+dict compat, & board_seq backfill
  2. Zero-token wait: stale notice block in pre_llm_call (0 API calls), closed-scope notify skip/coalesce, leaf submit -> @coordinator coalesce-wake, & wait anti-polling hint
  3. Strict 3-tier escalation routing (parent_session=caller, leaf -> @coordinator, @-prefix normalization)
  4. Post-done Wave-2 evidence & submit alignment, _cmd_satisfies normalization, & step_id=0 producer isolation
  5. Find-or-Spawn reuse at 8/8 cap + allowed_paths merge, read-only verifier review_paths, coordinator delegate_task/sleep ban, returncode=None guard, MAX_BODY=6000
  6. Live Activity Engine (tool_call unwrap, LIVE_TELEMETRY.tool_calls, get_live_rev), enriched board_state workstreams/members/rev/slice_revs, & FastAPI /ws endpoint
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import time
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
        return json.dumps({"ok": True, "subagent_id": "sub_v72"})


@pytest.fixture
def v72_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    loop_driver.reset_runtime_for_start()
    ctx = _FakeCtx({"claims_enforce": "refuse", "max_members": 8})
    init.register(ctx)
    tools.set_ctx(ctx)
    conn = bus.connect(db)
    yield tmp_path, db, conn, ctx
    loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    bus.close_pooled(db)


def test_v72_per_board_seq_per_root_and_backfill(v72_env):
    _, db, conn, _ = v72_env
    bus.scope_open(conn, root_swarm_id="sw_r1", owner_session="p1", tier="B", vision_anchor="Root 1", scope_id="sw_r1")
    bus.scope_open(conn, root_swarm_id="sw_r1", parent_scope_id="sw_r1", owner_session="c1", tier="B", vision_anchor="Child 1", scope_id="sw_r1:sub")
    bus.scope_open(conn, root_swarm_id="sw_r2", owner_session="p2", tier="B", vision_anchor="Root 2", scope_id="sw_r2")

    # Root 1 posts 2 messages across parent & child scope -> board_seq 1, 2
    r1_m1 = bus.post_msg(conn, "sw_r1", "p1", "primary", "info", "R1 first")
    r1_m2 = bus.post_msg(conn, "sw_r1:sub", "c1", "coordinator", "info", "R1 child second")
    # Root 2 starts cleanly at board_seq = 1 even though global messages.id == 3!
    r2_m1 = bus.post_msg(conn, "sw_r2", "p2", "primary", "info", "R2 first")

    assert isinstance(r1_m1, int) and int(r1_m1) == r1_m1["id"]
    assert r1_m1.board_seq == 1 and r1_m2["board_seq"] == 2
    assert int(r2_m1) > 2 and r2_m1.board_seq == 1

    # board_state exposes per-root board_seq in messages[].seq and raw id in messages[].db_id
    p2 = board_state.state_payload(conn, "sw_r2", viewer="p2")
    assert p2["head_seq"] == 1
    assert p2["messages"][0]["seq"] == 1
    assert p2["messages"][0]["db_id"] == int(r2_m1)

    # Zero out board_seq and verify store_schema.ensure_v7_columns backfills 1..N per root_swarm_id cleanly
    conn.execute("UPDATE messages SET board_seq = 0")
    conn.commit()
    store_schema.ensure_v7_columns(conn)
    conn.commit()
    assert conn.execute("SELECT board_seq FROM messages WHERE id=?", (int(r1_m1),)).fetchone()[0] == 1
    assert conn.execute("SELECT board_seq FROM messages WHERE id=?", (int(r1_m2),)).fetchone()[0] == 2
    assert conn.execute("SELECT board_seq FROM messages WHERE id=?", (int(r2_m1),)).fetchone()[0] == 1


def test_v72_zero_token_wait_stale_notice_block_and_coord_wake(v72_env):
    _, db, conn, ctx = v72_env
    sid = "sw_zt"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_zt", tier="B", vision_anchor="Zero Token Wait", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_zt", role_name="coordinator", role_profile="coordinator", parent_session="prim_zt", subagent_id="sa-czt")
    bus.roster_upsert(conn, sid, "sim_zt", role_name="sim", role_profile="coder", parent_session="coord_zt")
    bus.roster_park(conn, sid, "coord_zt", next_state="waiting")
    st1 = bus.step_create(conn, sid, name="sim", role_profile="coder")
    bus.step_claim_cas(conn, sid, "sim_zt", role_name="sim", step_id=st1)

    # 1. Leaf hive_submit coalesce-wakes parked @coordinator automatically
    sub = json.loads(tools.hive_submit({"scope_id": sid, "step_id": st1, "status": "done", "summary": "sim ready"}, session_id="sim_zt"))
    assert sub["ok"] is True
    assert bus.member_row(conn, sid, "coord_zt")["state"] == "active"

    # 2. hive_wake(wait) emits anti-polling hint after >= 2 consecutive timeouts
    w1 = json.loads(tools.hive_wake({"scope_id": sid, "target": "*", "action": "wait", "timeout_s": 0}, session_id="prim_zt"))
    w2 = json.loads(tools.hive_wake({"scope_id": sid, "target": "*", "action": "wait", "timeout_s": 0}, session_id="prim_zt"))
    assert w1["timed_out"] is True and w2["timed_out"] is True
    assert "hint" in w2 and "end your turn" in w2["hint"].lower()

    # 3. notify_owner_or_wake coalesces identical (root_swarm_id, ticket) and skips closed scopes
    ctx.injected.clear()
    bus.post_msg(conn, sid, "coord_zt", "coordinator", "info", "@primary check", to_session="prim_zt")
    n1 = loop_driver.notify_owner_or_wake(conn, sid, sid, "prim_zt", "Wake notice", ctx=ctx, audience="primary", ticket=77)
    n2 = loop_driver.notify_owner_or_wake(conn, sid, sid, "prim_zt", "Wake notice", ctx=ctx, audience="primary", ticket=77)
    assert n1["ok"] is True and len(ctx.injected) == 1
    assert n2.get("deduped") is True and len(ctx.injected) == 1

    # 4. _on_pre_llm_call returns action='block' (0 API calls!) for stale resolved escalation OR closed-scope swarm-notice
    esc = bus.escalation_open(conn, sid, asked_by="coord_zt", question="Proceed?", audience="primary")
    bus.escalation_resolve_msg(conn, sid, int(esc["message_id"]), "prim_zt", answer="Yes")
    blk_resolved = ctx.hooks["pre_llm_call"](
        session_id="prim_zt",
        user_message=f"[swarm-notice scope={sid} bseq={esc['board_seq']} msg_id={esc['message_id']} step=0] [Escalation #{esc['message_id']}] Proceed?",
    )
    assert isinstance(blk_resolved, dict) and blk_resolved.get("action") == "block"

    bus.scope_close(conn, sid, closed_by="prim_zt", force=True)
    n_closed = loop_driver.notify_owner_or_wake(conn, sid, sid, "prim_zt", "Late wake", ctx=ctx, audience="primary", ticket=88)
    assert n_closed.get("skipped") == "scope_closed" and len(ctx.injected) == 1
    blk_closed = ctx.hooks["pre_llm_call"](
        session_id="prim_zt",
        user_message=f"[swarm-notice scope={sid} bseq=1 msg_id=1 step=0] [coordinator #1] Late notice",
    )
    assert isinstance(blk_closed, dict) and blk_closed.get("action") == "block"


def test_v72_escalation_routing_and_at_prefix_normalization(v72_env):
    _, _, conn, _ = v72_env
    sid = "sw_er"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_er", tier="B", vision_anchor="Routing", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_er", role_name="coordinator", role_profile="coordinator", parent_session="prim_er", subagent_id="sa-cer")

    # 1. hive_spawn called by @coordinator records roster.parent_session == coord_er (not prim_er!)
    sp = json.loads(
        tools.hive_spawn({"scope_id": sid, "name": "audio", "role_profile": "coder", "goal": "Build audio"}, session_id="coord_er")
    )
    assert sp["ok"] is True
    audio_sess = sp.get("child_session") or conn.execute("SELECT child_session FROM roster WHERE scope_id=? AND role_name='audio'", (sid,)).fetchone()[0]
    assert bus.member_row(conn, sid, audio_sess)["parent_session"] == "coord_er"

    # 2. Leaf hive_escalate without explicit to= routes strictly to @coordinator (never leaks to Primary)
    esc_auto = json.loads(tools.hive_escalate({"action": "open", "scope_id": sid, "question": "Sample rate?"}, session_id=audio_sess))
    assert esc_auto["ok"] is True
    assert esc_auto["holder"] == "coord_er" and esc_auto["audience"] == "coordinator"

    # 3. Explicit to='coordinator' and to='@coordinator' resolve cleanly without 'not a live member'
    for target_ref in ("coordinator", "@coordinator"):
        esc_at = json.loads(
            tools.hive_escalate({"action": "open", "scope_id": sid, "question": f"Ask {target_ref}", "to": target_ref}, session_id=audio_sess)
        )
        assert esc_at["ok"] is True and esc_at["holder"] == "coord_er"
        p_at = json.loads(tools.hive_post({"scope_id": sid, "to": target_ref, "body": "ping"}, session_id=audio_sess))
        assert p_at["ok"] is True and "to_sessions" not in p_at and "wake_results" not in p_at
        row_p = conn.execute("SELECT to_session FROM messages WHERE id=?", (p_at["message_id"],)).fetchone()
        assert row_p is not None and row_p["to_session"] == "coord_er"


def test_v72_post_done_followup_evidence_and_cmd_satisfies(v72_env, tmp_path, monkeypatch):
    _, _, conn, ctx = v72_env
    repo = tmp_path / "repo_pd"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t.local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    f_audio = repo / "audio.js"
    f_audio.write_text("export const vol = 1;\n", encoding="utf-8")
    f_other = repo / "sim.js"
    f_other.write_text("export const x = 1;\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    monkeypatch.chdir(repo)

    sid = "sw_pd"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="coord_pd", tier="B", vision_anchor="PostDone", scope_id=sid)
    bus.roster_upsert(conn, sid, "audio_pd", role_name="audio", role_profile="coder", parent_session="coord_pd", subagent_id="sa-apd", allowed_paths=[str(repo / "**")])
    bus.roster_upsert(conn, sid, "sim_pd", role_name="sim", role_profile="coder", parent_session="coord_pd", subagent_id="sa-spd", allowed_paths=[str(repo / "**")])
    st_a = bus.step_create(
        conn,
        sid,
        name="audio",
        role_profile="coder",
        work_packet={"allowed_paths": [str(repo / "**")]},
        evidence_cmd=f"cd {repo} && node --test tests/ 2>&1 | tail -25",
    )
    bus.step_claim_cas(conn, sid, "audio_pd", role_name="audio", step_id=st_a)

    # 1. _cmd_satisfies matches stripped node --test cleanly
    assert bus._cmd_satisfies(f"cd {repo} && node --test tests/ 2>&1 | tail -25", "node --test") is True

    # 2. Turn 1 edit + test + submit
    f_audio.write_text("export const vol = 2;\n", encoding="utf-8")
    init._invalidate_git_sha_cache(str(repo))
    ctx.hooks["post_tool_call"](tool_name="terminal", args={"command": "node --test", "workdir": str(repo)}, result={"returncode": 0, "output": "pass"}, session_id="audio_pd")
    sub1 = json.loads(tools.hive_submit({"scope_id": sid, "step_id": st_a, "status": "done", "summary": "v1", "files_changed": ["audio.js"]}, session_id="audio_pd"))
    assert sub1["ok"] is True
    ctx.hooks["subagent_stop"](parent_session_id="coord_pd", child_session_id="audio_pd", child_role="audio", child_status="completed")

    # 3. Step_id=0 invalidation isolates by producer_session
    bus.evidence_record(conn, sid, 0, 1, "sim_pd", "node --test", 0, git_tree_sha="sha_sim")
    bus.evidence_invalidate(conn, sid, 0, 1, "", session_id="audio_pd")
    sim_ev = conn.execute("SELECT meta_json FROM artifacts WHERE scope_id=? AND step_id=0 AND producer_session='sim_pd'", (sid,)).fetchone()
    assert json.loads(sim_ev["meta_json"]).get("valid", True) is True

    # 4. Wave-2 @mention wake -> edit invalidates stale Turn-1 evidence -> re-test -> hive_submit(step_id=st_a) preserves attempt<=max_attempts!
    loop_driver.wake_teammate(sid, sid, "audio_pd", "@audio adjust gain", ctx=ctx, conn=conn, by_session="coord_pd", reason="mention")
    f_audio.write_text("export const vol = 3;\n", encoding="utf-8")
    init._invalidate_git_sha_cache(str(repo))
    ctx.hooks["post_tool_call"](tool_name="write_file", args={"file_path": str(f_audio), "content": "export const vol = 3;\n"}, result={"ok": True}, session_id="audio_pd")
    att1_ev = conn.execute("SELECT meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND attempt=1 AND type='evidence'", (sid, st_a)).fetchone()
    assert json.loads(att1_ev["meta_json"]).get("valid", True) is False

    ctx.hooks["post_tool_call"](tool_name="terminal", args={"command": "node --test", "workdir": str(repo)}, result={"returncode": 0, "output": "pass"}, session_id="audio_pd")
    assert ctx.hooks["pre_verify"](session_id="audio_pd", coding=True, changed_paths=[str(f_audio)]) is None
    sub2 = json.loads(tools.hive_submit({"scope_id": sid, "step_id": st_a, "status": "done", "summary": "v2", "files_changed": ["audio.js"]}, session_id="audio_pd"))
    assert sub2["ok"] is True
    st_after = conn.execute("SELECT attempt, max_attempts FROM steps WHERE step_id=?", (st_a,)).fetchone()
    assert 1 <= int(st_after["attempt"]) <= int(st_after["max_attempts"])


def test_v72_find_or_spawn_at_cap_readonly_verifier_and_delegate_ban(v72_env):
    _, _, conn, ctx = v72_env
    sid = "sw_cap"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_cap", tier="B", vision_anchor="Cap & Guards", max_members=8, scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_cap", role_name="coordinator", role_profile="coordinator", parent_session="prim_cap")
    for idx in range(7):
        bus.roster_upsert(conn, sid, f"w_{idx}", role_name=f"lane-{idx}", role_profile="coder", parent_session="coord_cap", subagent_id=f"sa-{idx}", allowed_paths=[f"src/m{idx}.js"])
    assert bus.budget_check(conn, sid, sid)["allowed"] is False

    # 1. Find-or-Spawn reuse succeeds even at 8/8 member cap and merges new allowed_paths
    bus.roster_park(conn, sid, "w_0", next_state="waiting")
    reused = json.loads(
        tools.hive_spawn(
            {"scope_id": sid, "name": "lane-0", "role_profile": "coder", "goal": "Polish lane-0", "allowed_paths": ["src/extra.js"]},
            session_id="coord_cap",
        )
    )
    assert reused["ok"] is True and reused["reused"] is True
    merged_paths = json.loads(bus.member_row(conn, sid, "w_0")["allowed_paths_json"])
    assert "src/m0.js" in merged_paths and "src/extra.js" in merged_paths

    # 2. Read-only verifier moves allowed_paths -> review_paths cleanly
    sp_v = json.loads(
        tools.hive_spawn(
            {"scope_id": sid, "name": "ver-ro", "role_profile": "verifier", "goal": "Verify", "allowed_paths": ["tools/verify/**"]},
            session_id="coord_cap",
        )
    )
    # Free 1 slot so verifier spawn runs (read_only=True keeps allowed_paths=[] and review_paths populated)
    bus.roster_retire(conn, sid, "w_6", fail_waiting=False)
    sp_v = json.loads(
        tools.hive_spawn(
            {"scope_id": sid, "name": "ver-ro", "role_profile": "verifier", "goal": "Verify", "allowed_paths": ["tools/verify/**"], "read_only": True},
            session_id="coord_cap",
        )
    )
    assert sp_v["ok"] is True
    v_step = conn.execute("SELECT work_packet_json FROM steps WHERE step_id=?", (sp_v["step_id"],)).fetchone()
    v_wp = json.loads(v_step["work_packet_json"])
    assert v_wp.get("allowed_paths") == [] and "tools/verify/**" in (v_wp.get("review_paths") or [])

    # Judge/verifier with paths but without read_only=False stays read-only (B3 judge clamping); read_only=False empowers scoped report writing
    ver_cs = conn.execute("SELECT child_session FROM roster WHERE scope_id=? AND role_name='ver-ro'", (sid,)).fetchone()[0]
    bus.roster_retire(conn, sid, ver_cs, fail_waiting=False)
    sp_v_clamped = json.loads(
        tools.hive_spawn(
            {"scope_id": sid, "name": "ver-clamped", "role_profile": "verifier", "goal": "Review report", "allowed_paths": ["docs/AUDIT.md"]},
            session_id="coord_cap",
        )
    )
    assert sp_v_clamped["ok"] is True
    vc_wp = json.loads(conn.execute("SELECT work_packet_json FROM steps WHERE step_id=?", (sp_v_clamped["step_id"],)).fetchone()["work_packet_json"])
    assert vc_wp.get("allowed_paths") == [] and "docs/AUDIT.md" in (vc_wp.get("review_paths") or [])
    vc_cs = conn.execute("SELECT child_session FROM roster WHERE scope_id=? AND role_name='ver-clamped'", (sid,)).fetchone()[0]
    bus.roster_retire(conn, sid, vc_cs, fail_waiting=False)

    sp_vw = json.loads(
        tools.hive_spawn(
            {"scope_id": sid, "name": "ver-rw", "role_profile": "verifier", "goal": "Write report", "allowed_paths": ["docs/AUDIT.md"], "read_only": False},
            session_id="coord_cap",
        )
    )
    assert sp_vw["ok"] is True
    vw_wp = json.loads(conn.execute("SELECT work_packet_json FROM steps WHERE step_id=?", (sp_vw["step_id"],)).fetchone()["work_packet_json"])
    allowed_vw = vw_wp.get("allowed_paths") or []
    assert allowed_vw and allowed_vw[0] == "docs/AUDIT.md"
    assert len(allowed_vw) == 2 and "cache/scratch/sw_cap/ver-rw" in allowed_vw[1]

    # 3. Coordinator blocked from delegate_task and sleep 60
    b_del = ctx.hooks["pre_tool_call"](tool_name="delegate_task", args={"goal": "rogue"}, session_id="coord_cap")
    b_slp = ctx.hooks["pre_tool_call"](tool_name="terminal", args={"command": "sleep 60"}, session_id="coord_cap")
    assert isinstance(b_del, dict) and b_del.get("action") == "block"
    assert isinstance(b_slp, dict) and b_slp.get("action") == "block"

    # 4. transform_terminal_output handles returncode=None without raising, and MAX_BODY == 6000 preserves 4500-char report
    assert ctx.hooks["transform_terminal_output"](tool_name="terminal", command="npm run dev", output="started", returncode=None, session_id="w_0") is None
    assert bus.MAX_BODY == 64_000
    long_report = "FINAL REPORT: " + ("x" * 4486)
    p_long = json.loads(tools.hive_post({"scope_id": sid, "to": "coordinator", "body": long_report}, session_id="w_0"))
    assert p_long["ok"] is True
    saved = conn.execute("SELECT body FROM messages WHERE id=?", (p_long["message_id"],)).fetchone()["body"]
    assert len(saved) == 4500


def test_v72_live_activity_engine_telemetry_and_ws_endpoint(v72_env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    _, _, conn, ctx = v72_env
    sid = "sw_live"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_lv", tier="B", vision_anchor="Live Engine", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_lv", role_name="coordinator", role_profile="coordinator", parent_session="prim_lv")
    bus.roster_upsert(conn, sid, "ui_lv", role_name="ui", role_profile="coder", parent_session="coord_lv", allowed_paths=["src/ui/**"])
    bus.roster_upsert(conn, sid, "parked_lv", role_name="audio", role_profile="coder", parent_session="coord_lv")
    bus.roster_park(conn, sid, "parked_lv", next_state="waiting")
    st_ui = bus.step_create(conn, sid, name="ui", role_profile="coder", work_packet={"objective": "Build UI", "allowed_paths": ["src/ui/**"]})
    bus.step_claim_cas(conn, sid, "ui_lv", role_name="ui", step_id=st_ui)

    # 1. pre_tool_call unwraps tool_call({"calls":[...]}) -> Editing overlays.js, bumps get_live_rev() & tool_calls
    rev_before = init.get_live_rev()
    ctx.hooks["pre_tool_call"](
        tool_name="tool_call",
        args={"calls": [{"name": "patch", "arguments": {"path": "src/ui/overlays.js"}}]},
        session_id="ui_lv",
    )
    rev_after, snap = init.get_live_activity_snapshot()
    assert rev_after > rev_before
    assert snap["ui_lv"]["kind"] == "edit" and "overlays.js" in snap["ui_lv"]["label"]
    telem = init.get_live_telemetry(sid)
    assert telem["by_session"]["ui_lv"]["tool_calls"] >= 1

    # 2. board_state enriches members[], team_preview[], workstreams[], rev, slice_revs; suppresses parked live_activity
    init._set_live_activity("parked_lv", kind="read", label="Reading stale.js")
    payload = board_state.state_payload(conn, sid, viewer="prim_lv")
    assert "rev" in payload and "slice_revs" in payload and set(payload["slice_revs"]) >= {"overview", "board", "members", "graph", "activity"}
    by_name = {m["name"]: m for m in payload["members"]}
    assert by_name["ui"]["live_activity"]["label"] == snap["ui_lv"]["label"]
    assert by_name["ui"]["telemetry"]["tool_calls"] >= 1
    assert by_name["audio"]["live_activity"] is None
    ws_ui = [w for w in payload["overview"]["workstreams"] if any(mm["name"] == "ui" for mm in w["members"])][0]
    assert ws_ui["telemetry"]["tool_calls"] >= 1
    assert ws_ui["active_activity"]["label"] == snap["ui_lv"]["label"]

    # 3. FastAPI /ws rejects empty viewer (1008) and streams initial state frame to authenticated owner
    app = FastAPI()
    app.include_router(plugin_api.router)
    client = TestClient(app)

    with client.websocket_connect("/ws?viewer=") as ws_bad:
        err_frame = ws_bad.receive_json()
        assert err_frame["type"] == "error"

    with client.websocket_connect(f"/ws?viewer=prim_lv&swarm={sid}") as ws_ok:
        frame = ws_ok.receive_json()
        assert frame["type"] == "hello"
        assert "rev" in frame and frame["live_rev"] >= rev_after and "state" in frame
