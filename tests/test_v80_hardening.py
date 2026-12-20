"""v8.0.0 Comprehensive Hardening, Policies, Escalation, Realtime Hub & API Suite."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from _kit import load

policies = load("policies")
event_hub = load("event_hub")
bus = load("bus")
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
        return json.dumps({"ok": True, "subagent_id": "sub_v80"})


@pytest.fixture
def v80_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    with init.LIVE_TELEMETRY_LOCK:
        init.LIVE_TELEMETRY.clear()
    with init.LIVE_ACTIVITY_LOCK:
        init.LIVE_ACTIVITY.clear()
        init._LIVE_REV = 0
    with init._NON_SWARM_LOCK:
        init._NON_SWARM_SEEN.clear()
    with init._OPT_IN_LOCK:
        init._LIVE_LLM_SESSIONS.clear()
        init._SWARM_OPT_IN_SESSIONS.clear()
    with init._REPLAY_LOCK:
        init._REPLAY_COOLDOWN.clear()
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


def test_v80_policies_roles_aliases_write_policies_and_toolset_inheritance():
    expected_31 = {
        "coordinator", "lead", "briefer", "architect", "strategist", "planner", "librarian",
        "researcher", "coder", "designer", "documenter", "secretary", "auditor", "verifier",
        "breaker", "chore", "analyst", "refinery",
        "debugger", "security", "perf", "devops", "editor", "critic", "synthesizer",
        # Wave 28.16 Steward Guild RSI roles
        "kaizen", "cartographer", "coach", "calibrator", "alchemist", "warden",
    }
    assert set(policies.ROLE_PROFILES) == expected_31
    assert policies.resolve_role_profile("scribe", strict=True).name == "secretary"
    assert policies.resolve_role_profile("janitor", strict=True).name == "chore"
    assert policies.resolve_role_profile("roadmap", strict=True).name == "planner"
    assert policies.resolve_role_profile("analytics", strict=True).name == "analyst"
    brkr = policies.resolve_role_profile("breaker", strict=True)
    assert brkr.name == "breaker" and getattr(brkr, "blinded_review", False) is True
    assert {"browser", "vision"} <= set(brkr.allowed_toolsets)
    assert policies.resolve_role_profile("inspector", strict=True).name == "researcher"
    assert policies.resolve_role_profile("forensics", strict=True).name == "researcher"
    assert policies.resolve_role_profile("curator", strict=True).name == "librarian"
    assert policies.resolve_role_profile("leaf", strict=True).name == "coder"
    with pytest.raises(ValueError):
        policies.resolve_role_profile("cto", strict=True)

    # Conditional scoped writes vs B3 read_only clamping
    br = policies.resolve_role_profile("briefer", strict=True)
    assert policies.resolve_effective_write_policy(br, allowed_paths=[]).can_write is False
    eff_br = policies.resolve_effective_write_policy(br, allowed_paths=["docs/brief.md"])
    assert eff_br.can_write is False and eff_br.review_paths == ("docs/brief.md",)
    eff_br_rw = policies.resolve_effective_write_policy(br, allowed_paths=["docs/brief.md"], read_only=False)
    assert eff_br_rw.can_write is True and eff_br_rw.write_paths[0] == "docs/brief.md"
    assert ".swarm/**" in eff_br_rw.write_paths
    assert policies.resolve_effective_write_policy(br, allowed_paths=["docs/brief.md"], read_only=True).can_write is False

    # Documenter explicit allowed_paths overrides default_path_globs
    doc = policies.resolve_role_profile("documenter", strict=True)
    eff_doc = policies.resolve_effective_write_policy(doc, allowed_paths=["notes/canvas.json"])
    assert eff_doc.write_paths[0] == "notes/canvas.json"

    # Coordinator defaults allow contract docs
    coord = policies.resolve_role_profile("coordinator", strict=True)
    assert policies.resolve_effective_write_policy(coord).can_write is True

    # Toolset inheritance narrows to RoleProfile.allowed_toolsets; TOOL-01 (v27) makes parent MCP
    # servers INHERITED by default, and only an explicit toolsets=[...] restriction drops them.
    parent_ts = ["file", "terminal", "vision", "notes", "mcp__kb", "mcp-playwright", "delegate_task", "swarm-manage"]
    leaf_ts = policies.resolve_child_toolsets("librarian", parent_toolsets=parent_ts)
    assert {"file", "terminal", "swarm-leaf", "swarm-collab", "skills"} <= set(leaf_ts)
    assert "notes" not in leaf_ts
    assert "notes" not in policies.resolve_child_toolsets("secretary", parent_toolsets=parent_ts)
    for blocked_ts in ("vision", "delegate_task", "swarm-manage"):
        assert blocked_ts not in leaf_ts
    assert {"mcp__kb", "mcp-playwright"} <= set(leaf_ts), "parent MCP servers must be inherited (TOOL-01)"
    assert policies.disallowed_parent_mcp_toolsets(parent_ts, "librarian") == ()
    opt_in_ts = policies.resolve_child_toolsets("librarian", parent_toolsets=parent_ts, explicit_toolsets=["vision", "mcp__kb"])
    assert {"vision", "mcp__kb", "swarm-leaf", "swarm-collab"} <= set(opt_in_ts)
    assert "mcp-playwright" not in opt_in_ts
    assert policies.disallowed_parent_mcp_toolsets(
        parent_ts, "librarian", explicit_toolsets=["vision", "mcp__kb"]
    ) == ("mcp-playwright",)


def test_v80_true_zero_cost_non_swarm_isolation_and_tool_call_repair(v80_env):
    tmp_path, db, conn, ctx = v80_env
    plain_sid = "plain_cli_session_0"
    rev_before = init.get_live_rev()

    assert ctx.hooks["pre_llm_call"](session_id=plain_sid, platform="cli", user_message="Explain SQLite WAL") is None
    ctx.hooks["pre_api_request"](session_id=plain_sid)
    # Generic tool_call keys (channel/goal/steps) on non-swarm session MUST NEVER be guessed into hive_*!
    tc_res = ctx.hooks["pre_tool_call"](
        tool_name="tool_call",
        args={"calls": [{"arguments": {"channel": "#ops", "goal": "Research", "steps": ["one"]}}]},
        session_id=plain_sid,
    )
    assert tc_res is None
    ctx.hooks["post_tool_call"](tool_name="read_file", args={"path": "README.md"}, session_id=plain_sid)
    ctx.hooks["post_api_request"](session_id=plain_sid, usage={"input_tokens": 500, "output_tokens": 50})
    ctx.hooks["api_request_error"](session_id=plain_sid, status_code=429)
    ctx.hooks["post_llm_call"](session_id=plain_sid)

    assert init.get_live_rev() == rev_before
    assert init.LIVE_TELEMETRY == {}
    assert init.LIVE_ACTIVITY == {}
    assert not (tmp_path / "state.db").exists()

    # Active swarm malformed tool_call envelope repair + post_tool_call unwrapped evidence recording
    sid = "sw-repair"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_rep", tier="B", vision_anchor="Repair", scope_id=sid)
    bus.roster_upsert(conn, sid, "w_rep", role_name="coder-1", role_profile="coder", parent_session="prim_rep", allowed_paths=["app.py"])
    st_rep = bus.step_create(conn, sid, name="coder-1", role_profile="coder", work_packet={"objective": "Fix app", "allowed_paths": ["app.py"]})
    bus.step_claim_cas(conn, sid, "w_rep", role_name="coder-1", step_id=st_rep)

    mod = ctx.hooks["pre_tool_call"](
        tool_name="tool_call",
        args={"calls": [{"arguments": {"step_id": st_rep, "status": "done", "files_changed": ["app.py"]}}]},
        session_id="w_rep",
    )
    assert isinstance(mod, dict) and mod.get("action") == "modify"
    assert mod["args"]["calls"][0]["name"] == "hive_submit"

    # Bridged tool_call wrapping terminal records exit=0 evidence once inner args unwrap in post_tool_call
    wrapped_term = {"calls": [{"name": "terminal", "arguments": {"command": "pytest -q", "workdir": str(tmp_path)}}]}
    ctx.hooks["pre_tool_call"](tool_name="tool_call", args=wrapped_term, session_id="w_rep", tool_call_id="tc_wrap_1")
    ctx.hooks["post_tool_call"](
        tool_name="tool_call",
        args=wrapped_term,
        result=json.dumps({"returncode": 0, "output": "4 passed"}),
        session_id="w_rep",
        tool_call_id="tc_wrap_1",
    )
    ev = conn.execute("SELECT meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND type='evidence'", (sid, st_rep)).fetchall()
    assert any(json.loads(r["meta_json"]).get("command") == "pytest -q" and json.loads(r["meta_json"]).get("returncode") == 0 for r in ev)


def test_v80_lifecycle_reload_respawn_reconcile_verdicts_and_wal_concurrency(v80_env, monkeypatch):
    _, db, conn, ctx = v80_env

    # 1. Unload -> register(ctx) resets _SHUTTING_DOWN=False cleanly
    init._shutdown_runtime()
    assert loop_driver._SHUTTING_DOWN is True
    init.register(ctx)
    assert loop_driver._SHUTTING_DOWN is False
    conn = bus.connect(db)

    # 2. step_clear_assignee + Two-Phase scope_mark_closing/scope_close + scope_reopen_from_closing
    sid = "sw-v8life"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_l", tier="B", vision_anchor="Life", scope_id=sid)
    bus.roster_upsert(conn, sid, "c_old", role_name="coder-1", role_profile="coder", parent_session="prim_l", allowed_paths=["src/a.py"])
    st1 = bus.step_create(conn, sid, name="coder-1", role_profile="coder", requires_verdict=1, work_packet={"objective": "Code"})
    bus.step_claim_cas(conn, sid, "c_old", role_name="coder-1", step_id=st1)
    assert bus.step_get(conn, sid, st1)["child_session"] == "c_old"
    bus.step_clear_assignee(conn, sid, st1)
    assert bus.step_get(conn, sid, st1)["child_session"] is None

    blocked_close = bus.scope_mark_closing(conn, sid, force=False)
    assert blocked_close["ok"] is False and bus.scope_get(conn, sid)["state"] == "open"
    marked_close = bus.scope_mark_closing(conn, sid, force=True)
    assert marked_close["ok"] is True and bus.scope_get(conn, sid)["state"] == "closing"
    bus.scope_reopen_from_closing(conn, sid)
    assert bus.scope_get(conn, sid)["state"] == "open"

    # 3. Dead-PID spawning placeholder retires (pending_wake=0), active dead row gets pending_wake=1 + F7 replay
    st_wake = bus.step_create(conn, sid, name="coder-1", role_profile="coder", work_packet={"objective": "Resume me"})
    assert bus.step_claim_cas(conn, sid, "c_old", role_name="coder-1", step_id=st_wake) is not None
    conn.execute("UPDATE roster SET owner_pid=999999 WHERE scope_id=? AND child_session='c_old'", (sid,))
    conn.commit()
    bus.roster_try_reserve_spawn(conn, sid, "ghost", "coder", "spawning:dead", parent_session="prim_l")
    st_ghost = bus.step_create(conn, sid, name="ghost", role_profile="coder", work_packet={"objective": "Ghost"})
    bus.step_claim_cas(conn, sid, "spawning:dead", role_name="ghost", step_id=st_ghost)
    conn.execute("UPDATE roster SET owner_pid=999999 WHERE scope_id=? AND child_session='spawning:dead'", (sid,))
    conn.commit()
    bus.reconcile_stale_active_on_boot(conn, time.time())
    assert bus.member_row(conn, sid, "spawning:dead")["state"] == "retired"
    assert int(bus.member_row(conn, sid, "spawning:dead")["pending_wake"] or 0) == 0
    assert bus.step_get(conn, sid, st_ghost)["status"] == "pending"
    assert int(bus.member_row(conn, sid, "c_old")["pending_wake"] or 0) == 1

    replays: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(loop_driver, "wake_teammate", lambda *a, **kw: replays.append((a, kw)) or {"ok": True})
    ctx.hooks["pre_llm_call"](session_id="prim_l", platform="cli", user_message="Resume swarm")
    assert any(a[2] == "c_old" and kw.get("reason") == "gateway_restart_replay" for a, kw in replays)

    # 4. verdict_record allows auditor + reverts waiting/done -> failed on FAIL; non-evidence documenter + rearmed/steer merge
    bus.roster_upsert(conn, sid, "aud_1", role_name="auditor", role_profile="auditor", parent_session="prim_l")
    bus.roster_upsert(conn, sid, "doc_1", role_name="docs", role_profile="documenter", parent_session="prim_l", allowed_paths=["docs/README.md"])
    st_doc = bus.step_create(conn, sid, name="docs", role_profile="documenter", work_packet={"objective": "Write docs", "allowed_paths": ["docs/README.md"]})
    bus.step_claim_cas(conn, sid, "doc_1", role_name="docs", step_id=st_doc)
    doc_sub = json.loads(tools.hive_submit({"scope_id": sid, "step_id": st_doc, "status": "done", "summary": "Docs done", "files_changed": ["docs/README.md"]}, session_id="doc_1"))
    assert doc_sub["ok"] is True

    init._rearm_put("doc_1", "COMPACT_SNAPSHOT")
    bus.post_msg(conn, sid, "prim_l", "primary", "steer", "Check typos", to_session="doc_1")
    merged = ctx.hooks["pre_llm_call"](session_id="doc_1", platform="subagent", user_message="")
    assert merged and "COMPACT_SNAPSHOT" in merged["context"] and "Check typos" in merged["context"]

    st_aud = bus.step_create(conn, sid, name="auditor", role_profile="auditor", work_packet={"objective": "Audit"})
    bus.step_claim_cas(conn, sid, "aud_1", role_name="auditor", step_id=st_aud)
    bad_aud = json.loads(tools.hive_submit({"scope_id": sid, "step_id": st_aud, "status": "done", "summary": "Missing verdict"}, session_id="aud_1"))
    assert bad_aud["ok"] is False

    conn.execute("UPDATE steps SET status='waiting' WHERE scope_id=? AND step_id=?", (sid, st1))
    conn.commit()
    vrd = bus.verdict_record(conn, sid, st1, int(bus.step_get(conn, sid, st1)["attempt"] or 1), "aud_1", "FAIL", "Found edge bug")
    assert vrd["verdict"] == "FAIL" and bus.step_get(conn, sid, st1)["status"] == "failed"

    # 5. Windows slash claim overlap + Two-Phase close with force=True skips active/pending steps cleanly
    assert bus._paths_overlap("src\\ui\\app.js", "src/ui/") is True
    assert bus.claim_upsert(conn, sid, "src/ui/", "doc_1")["ok"] is True
    assert bus.claim_upsert(conn, sid, "src\\ui\\app.js", "aud_1")["ok"] is False
    bus.scope_mark_closing(conn, sid, force=True)
    ctx.hooks["subagent_stop"](parent_session_id="prim_l", child_session_id="aud_1", child_role="auditor", child_status="interrupted")
    assert bus.step_get(conn, sid, st_aud)["status"] != "failed"
    closed = bus.scope_close(conn, sid, closed_by="prim_l", force=True)
    assert closed["ok"] is True and closed["closed"] is True
    assert bus.scope_get(conn, sid)["state"] == "closed"

    # 6. 16-thread concurrent SQLite WAL stress test (zero OperationalError)
    bus.scope_open(conn, root_swarm_id="sw-wal", owner_session="prim_wal", tier="B", vision_anchor="WAL", scope_id="sw-wal")
    def _worker(idx: int) -> None:
        wconn = bus.connect(db, pooled=False)
        try:
            bus.post_msg(wconn, "sw-wal", f"s_{idx}", f"w-{idx}", "info", f"msg {idx}")
            bus.claim_upsert(wconn, "sw-wal", f"src/f_{idx}.py", f"s_{idx}")
            bus.open_claims(wconn, "sw-wal", sweep=True)
        finally:
            wconn.close()

    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(_worker, range(16)))
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE scope_id='sw-wal'").fetchone()[0] == 16


def test_v80_escalation_auto_resolution_retention_and_board_safety(v80_env):
    _, _, conn, ctx = v80_env
    sid = "sw-esc8"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_e", tier="B", vision_anchor="Esc", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_e", role_name="coordinator", role_profile="coordinator", parent_session="prim_e")
    bus.roster_upsert(conn, sid, "ui_e", role_name="ui", role_profile="designer", parent_session="coord_e")
    bus.roster_upsert(conn, sid, "api_e", role_name="api", role_profile="coder", parent_session="coord_e")
    st_ui = bus.step_create(conn, sid, name="ui", role_profile="designer", work_packet={"objective": "UI"})
    bus.step_claim_cas(conn, sid, "ui_e", role_name="ui", step_id=st_ui)

    # 1. Worker opens escalation -> spawned @coordinator replies via hive_post(steer) -> resolves BOTH message & step!
    e1 = json.loads(tools.hive_escalate({"action": "open", "scope_id": sid, "step_id": st_ui, "question": "Font size?"}, session_id="ui_e"))
    assert e1["ok"] is True
    tools.hive_post({"scope_id": sid, "to": "ui", "kind": "steer", "body": "Use 12px"}, session_id="coord_e")
    m1 = conn.execute("SELECT resolved_by FROM messages WHERE id=?", (e1["message_id"],)).fetchone()
    assert m1["resolved_by"] != ""
    assert json.loads(bus.step_get(conn, sid, st_ui)["escalation_json"])["state"] == "resolved"
    bs = board_state.state_payload(conn, sid, viewer="prim_e")
    assert bs["awaiting"]["internal_escalations"] == []

    # 2. step_submit(done) and roster_retire also resolve dangling non-human need_decision rows
    e2_sub = bus.escalation_open(conn, sid, asked_by="ui_e", question="Margin?", audience="coordinator")
    sub_ui = json.loads(tools.hive_submit({"scope_id": sid, "step_id": st_ui, "status": "done", "summary": "UI done", "files_changed": []}, session_id="ui_e"))
    assert sub_ui["ok"] is True
    assert conn.execute("SELECT resolved_by FROM messages WHERE id=?", (int(e2_sub["message_id"]),)).fetchone()["resolved_by"] != ""
    e2 = bus.escalation_open(conn, sid, asked_by="api_e", question="Retry?", audience="coordinator")
    bus.roster_retire(conn, sid, "api_e", fail_waiting=False)
    assert conn.execute("SELECT resolved_by FROM messages WHERE id=?", (int(e2["message_id"]),)).fetchone()["resolved_by"] == "retired"

    # 3. RETAIN_MESSAGES=500 preserves unresolved need_decision across noisy floods
    e3 = bus.escalation_open(conn, sid, asked_by="coord_e", question="Keep me?", audience="primary")
    for idx in range(bus.RETAIN_MESSAGES + 15):
        conn.execute(
            "INSERT INTO messages (scope_id, sender_session, sender_name, kind, body, ts, board_seq) VALUES (?, 'ui_e', 'ui', 'info', ?, ?, ?)",
            (sid, f"chatter {idx}", time.time(), idx + 10),
        )
    conn.commit()
    bus.post_msg(conn, sid, "ui_e", "ui", "info", "Trigger retention")
    assert conn.execute("SELECT 1 FROM messages WHERE id=?", (int(e3["message_id"]),)).fetchone() is not None


def test_v80_realtime_event_hub_ws_ready_telemetry_transcript_and_clean_stop(v80_env, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    tmp_path, _, conn, ctx = v80_env

    # 1. EventHub: stream.clear gen-gating drops stale delta; priority queue retains scope.closed over deltas
    sent: list[tuple[str, dict]] = []
    monkeypatch.setattr(event_hub, "_broadcast_desktop", lambda evt, payload: sent.append((evt, dict(payload))))
    event_hub.EVENT_HUB.publish("stream.delta", root_swarm_id="sw-rt", session_id="s_gen", payload={"delta": "stale"})
    event_hub.EVENT_HUB.publish("stream.clear", root_swarm_id="sw-rt", session_id="s_gen", payload={})
    time.sleep(0.12)
    assert [e for e, _ in sent if e == "stream.delta"] == []

    q: asyncio.Queue = asyncio.Queue(maxsize=4)
    for i in range(4):
        event_hub._enqueue_coalesced(q, {"type": "stream.delta", "seq": i})
    event_hub._enqueue_coalesced(q, {"type": "scope.closed", "seq": 99})
    types_in_q = [q.get_nowait()["type"] for _ in range(4)]
    assert "scope.closed" in types_in_q

    # 2. FastAPI /ws sends immediate {type:'ready', ok:False} for unknown viewer; hello for active swarm
    app = FastAPI()
    app.include_router(plugin_api.router)
    client = TestClient(app)
    with client.websocket_connect("/ws?viewer=nobody_yet") as ws_ready:
        r_frame = ws_ready.receive_json()
        assert r_frame["type"] == "ready" and r_frame["ok"] is False

    sid = "sw-api8"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_a8", tier="B", vision_anchor="API v8", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_a8", role_name="coordinator", role_profile="coordinator", parent_session="prim_a8")
    bus.roster_upsert(conn, sid, "ui_a8", role_name="ui", role_profile="designer", parent_session="coord_a8")
    st_ui = bus.step_create(conn, sid, name="ui", role_profile="designer", work_packet={"objective": "UI"})
    bus.step_claim_cas(conn, sid, "ui_a8", role_name="ui", step_id=st_ui)

    sdb = sqlite3.connect(tmp_path / "state.db")
    sdb.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, model TEXT, tool_call_count INTEGER DEFAULT 0, estimated_cost_usd REAL DEFAULT 0.0)")
    sdb.execute("CREATE TABLE session_model_usage (session_id TEXT, api_call_count INTEGER, input_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER, output_tokens INTEGER, estimated_cost_usd REAL)")
    sdb.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, tool_name TEXT, tool_call_id TEXT, content TEXT, tool_calls TEXT, tool_call_labels TEXT, finish_reason TEXT, reasoning TEXT, reasoning_content TEXT, display_kind TEXT, display_metadata TEXT, timestamp REAL)")
    sdb.execute("INSERT INTO sessions VALUES ('ui_a8', 'gpt-5', 7, 0.25)")
    sdb.execute("INSERT INTO session_model_usage VALUES ('ui_a8', 3, 100, 200, 0, 50, 0.25)")
    sdb.execute("INSERT INTO messages (session_id, role, tool_name, content, tool_calls, tool_call_labels, reasoning, timestamp) VALUES ('ui_a8', 'assistant', '', 'Editing', '[{\"id\":\"t1\",\"name\":\"read_file\",\"arguments\":{\"path\":\"a.js\"}}]', '{\"t1\":[{\"text\":\"Read a.js\"}]}', 'Checking layout', 10.0)")
    sdb.execute("INSERT INTO messages (session_id, role, tool_name, tool_call_id, content, timestamp) VALUES ('ui_a8', 'tool', 'read_file', 't1', 'ok', 11.0)")
    sdb.commit()
    sdb.close()

    tele = plugin_api.telemetry(viewer="prim_a8", scope_id=sid)
    assert tele["ok"] is True and tele["totals"]["tool_calls"] >= 7 and tele["totals"]["cost_usd"] >= 0.25

    event_hub.stream_set_thinking("ui_a8", "Streaming thought", root_swarm_id=sid, scope_id=sid)
    tr = plugin_api.transcript(viewer="prim_a8", member="ui_a8", scope_id=sid, after=0, include_tools=True)
    assert tr["ok"] is True and len(tr["items"]) == 2
    assert tr["items"][0]["reasoning"] == "Checking layout"
    assert tr["items"][0]["tool_call_labels"]["t1"][0]["text"] == "Read a.js"
    assert tr["items"][1]["role"] == "tool" and tr["live_stream"]["thinking_text"] == "Streaming thought"

    # 3. on_session_end clears LIVE_ACTIVITY + LIVE_MEMBER_STREAM even on interrupted/non-post_llm_call exit
    init._set_live_activity("ui_a8", kind="thinking", label="Thinking…", root_swarm_id=sid, scope_id=sid)
    ctx.hooks["on_session_end"](session_id="ui_a8", completed=False, interrupted=True, turn_exit_reason="interrupted")
    assert "ui_a8" not in init.get_live_activity_snapshot()[1]
    assert event_hub.stream_snapshot("ui_a8") is None
