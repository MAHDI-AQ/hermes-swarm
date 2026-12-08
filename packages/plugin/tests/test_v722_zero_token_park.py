"""v7.2.2 Regression Suite — Zero-Token Clean Park, Step-Ownership Safety & Escalation Delivery.

Covers all 5 Hex Rift (sw-9f0459634b) live-caught fixes:
  - BUG-G1: Clean coordinator/lead Zero-Token park != crash + 1-shot end-of-run settle nudge + crash step_id
  - BUG-G2: Leaf hive_submit waking @coordinator preserves leaf steps.child_session & skips assigned_step
  - BUG-G3: Scoped notice checks prevent global messages.id == board_seq false blocks across swarms
  - BUG-G4: Escalation open/resolve target resolution (owner/primary, inject_message bool, board_seq + sender wake)
  - BUG-G5: hive_submit top-level ok=False on evidence_ok=False, wake_member auto-resolve, & all-workers-done wake
"""

from __future__ import annotations

import json

import pytest
from _kit import load

bus = load("bus")
loop_driver = load("loop_driver")
tools = load("tools")
init = load("__init__")


class _FakeCtx:
    def __init__(self, config: dict | None = None, *, inject_return: bool = True):
        self.config = config or {}
        self.inject_return = inject_return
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
        return self.inject_return

    def dispatch_tool(self, name, args=None, *, session_id=""):
        self.dispatched.append((name, dict(args or {})))
        return json.dumps({"ok": True, "subagent_id": "sub_g1"})


@pytest.fixture
def v722_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    with init._SEEN_STEER_LOCK:
        init._COORD_SETTLE_NUDGED.clear()
        init._SEEN_STEERS.clear()
    with init._OPT_IN_LOCK:
        init._LIVE_LLM_SESSIONS.clear()
        init._SWARM_OPT_IN_SESSIONS.clear()
    loop_driver.reset_runtime_for_start()
    ctx = _FakeCtx({"claims_enforce": "refuse", "max_members": 8})
    init.register(ctx)
    tools.set_ctx(ctx)
    conn = bus.connect(db)
    yield tmp_path, db, conn, ctx
    with init._SEEN_STEER_LOCK:
        init._COORD_SETTLE_NUDGED.clear()
        init._SEEN_STEERS.clear()
    loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    bus.close_pooled(db)


def test_v722_clean_coordinator_park_vs_crash_and_settle_nudge(v722_env):
    _, _, conn, ctx = v722_env
    sid = "sw-g1park"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_g1", tier="B", vision_anchor="Clean park", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_g1", role_name="coordinator", role_profile="coordinator", parent_session="prim_g1", subagent_id="sa-coord")
    st_coord = bus.step_create(conn, sid, name="coordinator", role_profile="coordinator", work_packet={"objective": "Coordinate"})
    bus.step_claim_cas(conn, sid, "coord_g1", role_name="coordinator", step_id=st_coord)

    bus.roster_upsert(conn, sid, "eng_g1", role_name="engine", role_profile="coder", parent_session="coord_g1")
    st_eng = bus.step_create(conn, sid, name="engine", role_profile="coder", work_packet={"objective": "Build engine"})
    bus.step_claim_cas(conn, sid, "eng_g1", role_name="engine", step_id=st_eng)

    # 1. Coordinator ends turn cleanly while worker step is still active -> park cleanly, 0 crash escalations
    ctx.hooks["subagent_stop"](
        parent_session_id="prim_g1",
        child_session_id="coord_g1",
        child_subagent_id="sa-coord",
        child_role="coordinator",
        child_status="completed",
        child_summary="Spawned @engine; parking until submission.",
    )
    assert bus.step_get(conn, sid, st_coord)["status"] == "active"
    assert bus.member_row(conn, sid, "coord_g1")["state"] == "waiting"
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE scope_id=? AND kind='need_decision'", (sid,)).fetchone()[0] == 0
    assert ctx.injected == []
    assert ctx.dispatched == []

    # 2. When all non-coordinator steps settle while coordinator parks -> 1-shot settle nudge (no double nudge)
    bus.step_submit(conn, sid, st_eng, "eng_g1", "done", summary="Engine built")
    bus.roster_upsert(conn, sid, "coord_g1", role_name="coordinator", role_profile="coordinator", parent_session="prim_g1", subagent_id="sa-coord", state="active")
    ctx.hooks["subagent_stop"](
        parent_session_id="prim_g1",
        child_session_id="coord_g1",
        child_subagent_id="sa-coord",
        child_role="coordinator",
        child_status="completed",
        child_summary="Finished checking.",
    )
    assert len(ctx.dispatched) == 1
    assert "settled" in ctx.dispatched[0][1].get("message", "").lower()

    bus.roster_upsert(conn, sid, "coord_g1", role_name="coordinator", role_profile="coordinator", parent_session="prim_g1", subagent_id="sa-coord", state="active")
    ctx.hooks["subagent_stop"](
        parent_session_id="prim_g1",
        child_session_id="coord_g1",
        child_subagent_id="sa-coord",
        child_role="coordinator",
        child_status="completed",
        child_summary="Duplicate park at same head_seq.",
    )
    assert len(ctx.dispatched) == 1

    # 3. Genuine crash still marks step failed, parks roster in error, and wakes Primary with real step_id
    ctx.hooks["subagent_stop"](
        parent_session_id="prim_g1",
        child_session_id="coord_g1",
        child_subagent_id="sa-coord",
        child_role="coordinator",
        child_status="error",
        child_summary="Process exited with error",
    )
    assert bus.step_get(conn, sid, st_coord)["status"] == "failed"
    assert bus.member_row(conn, sid, "coord_g1")["state"] == "error"
    assert any(
        target == "prim_g1" and f"scope={sid}" in body and "exited with error" in body and "Process exited with error" in body
        for target, body in ctx.injected
    )


def test_v722_leaf_submit_wake_preserves_step_ownership(v722_env):
    _, _, conn, ctx = v722_env
    sid = "sw-g2owner"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_g2", tier="B", vision_anchor="Step ownership", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_g2", role_name="coordinator", role_profile="coordinator", parent_session="prim_g2", subagent_id="sa-c2")
    bus.roster_park(conn, sid, "coord_g2", next_state="waiting")
    bus.roster_upsert(conn, sid, "eng_g2", role_name="engine", role_profile="coder", parent_session="coord_g2", subagent_id="sa-e2", allowed_paths=["src/**"])
    st_eng = bus.step_create(
        conn, sid, name="engine", role_profile="coder",
        work_packet={"objective": "Build engine", "allowed_paths": ["src/**"], "acceptance_cmd": "pytest -q"},
    )
    bus.step_claim_cas(conn, sid, "eng_g2", role_name="engine", step_id=st_eng)
    bus.evidence_record(conn, sid, st_eng, 1, "eng_g2", "pytest -q", 0, git_tree_sha="")

    sub = json.loads(tools.hive_submit({"scope_id": sid, "step_id": st_eng, "status": "done", "summary": "Engine ready"}, session_id="eng_g2"))
    assert sub["ok"] is True
    assert bus.step_get(conn, sid, st_eng)["child_session"] == "eng_g2"
    coord_wakes = [args for name, args in ctx.dispatched if name == "delegate_task" and args.get("subagent_id") == "sa-c2"]
    assert len(coord_wakes) == 1
    assert f"assigned_step=#{st_eng}" not in coord_wakes[0].get("message", "")


def test_v722_scoped_bseq_vs_global_msg_id_no_false_block(v722_env):
    _, _, conn, ctx = v722_env
    # Old closed swarm owns global messages.id == 1
    bus.scope_open(conn, root_swarm_id="sw-old", owner_session="prim_old", tier="B", vision_anchor="Old", scope_id="sw-old")
    old_m = bus.post_msg(conn, "sw-old", "coord_old", "coordinator", "need_decision", "Old question", to_session="prim_old")
    assert int(old_m["id"]) == 1
    bus.scope_close(conn, "sw-old", closed_by="prim_old", force=True)

    # New active swarm has its own per-board #1 (board_seq=1, id >= 2)
    bus.scope_open(conn, root_swarm_id="sw-new", owner_session="prim_new", tier="B", vision_anchor="New", scope_id="sw-new")
    new_m = bus.post_msg(conn, "sw-new", "coord_new", "coordinator", "info", "@primary #1 update", to_session="prim_new")
    assert int(new_m["board_seq"]) == 1 and int(new_m["id"]) > 1

    # Unscoped #1 notice in sw-new must NEVER be blocked by closed sw-old global id=1
    assert ctx.hooks["pre_llm_call"](session_id="prim_new", platform="desktop", user_message="[coordinator #1] Fresh report") is None
    assert ctx.hooks["pre_llm_call"](session_id="prim_new", platform="desktop", user_message="[Escalation step=75 #1] Check") is None

    # Structured notice for closed sw-old IS still blocked
    blk_old = ctx.hooks["pre_llm_call"](
        session_id="prim_old",
        platform="desktop",
        user_message="[swarm-notice scope=sw-old bseq=1 msg_id=1 step=0] [coordinator #1] Old notice",
    )
    assert isinstance(blk_old, dict) and blk_old.get("action") == "block"

    # Resolved message inside sw-new IS blocked
    conn.execute("UPDATE messages SET resolved_ts=12345.0, resolved_by='test' WHERE id=?", (int(new_m["id"]),))
    conn.commit()
    blk_new = ctx.hooks["pre_llm_call"](session_id="prim_new", platform="desktop", user_message="[coordinator #1] Stale after resolve")
    assert isinstance(blk_new, dict) and blk_new.get("action") == "block"


def test_v722_escalation_open_owner_delivery_and_resolve_by_bseq(v722_env):
    _, _, conn, ctx = v722_env
    sid = "sw-g4esc"
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        owner_session="prim_g4",
        tier="B",
        vision_anchor="Esc delivery",
        scope_id=sid,
        loop_spec={"tier": "B", "owner_route_key": "route_prim_g4"},
    )
    bus.roster_upsert(conn, sid, "coord_g4", role_name="coordinator", role_profile="coordinator", parent_session="prim_g4", subagent_id="sa-c4")

    # 1. inject_message returning False -> woke=False; symbolic "primary"/"owner" resolves via route_key/root_owner
    ctx.inject_return = False
    res_false = loop_driver.notify_owner_or_wake(conn, sid, sid, "primary", "Ping owner", ctx=ctx, audience="primary", ticket=10)
    assert res_false["woke"] is False and res_false["target"] == "route_prim_g4"

    # 2. Coordinator escalates to primary -> injects cleanly and sets board_seq=1
    ctx.inject_return = True
    ctx.injected.clear()
    esc = json.loads(tools.hive_escalate({"action": "open", "scope_id": sid, "to": "primary", "question": "Approve theme?"}, session_id="coord_g4"))
    assert esc["ok"] is True and esc["board_seq"] == 1
    assert any(target == "route_prim_g4" and "#1" in body for target, body in ctx.injected)

    # 3. Resolve using board_seq=1 wakes sender coord_g4 via delegate_task(continue)
    bus.roster_park(conn, sid, "coord_g4", next_state="waiting")
    ctx.dispatched.clear()
    r_res = json.loads(tools.hive_escalate({"action": "resolve", "scope_id": sid, "message_id": 1, "answer": "Approved"}, session_id="prim_g4"))
    assert r_res["ok"] is True and r_res["resolved"] is True
    assert any(name == "delegate_task" and args.get("subagent_id") == "sa-c4" and "Approved" in args.get("message", "") for name, args in ctx.dispatched)


def test_v722_submit_gate_consistency_wake_auto_resolve_and_all_workers_settle(v722_env):
    _, _, conn, ctx = v722_env
    sid = "sw-g5settle"
    bus.scope_open(conn, root_swarm_id=sid, owner_session="prim_g5", tier="B", vision_anchor="Settlement", scope_id=sid)
    bus.roster_upsert(conn, sid, "coord_g5", role_name="coordinator", role_profile="coordinator", parent_session="prim_g5", subagent_id="sa-c5")
    st_coord = bus.step_create(conn, sid, name="coordinator", role_profile="coordinator", work_packet={"objective": "Coordinate"})
    bus.step_claim_cas(conn, sid, "coord_g5", role_name="coordinator", step_id=st_coord)
    bus.roster_upsert(conn, sid, "w_g5", role_name="ui", role_profile="coder", parent_session="coord_g5", subagent_id="sa-w5", allowed_paths=["src/ui.js"])
    st_w = bus.step_create(conn, sid, name="ui", role_profile="coder", work_packet={"objective": "Build UI", "allowed_paths": ["src/ui.js"]})
    bus.step_claim_cas(conn, sid, "w_g5", role_name="ui", step_id=st_w)

    # 1. Mutating coder missing valid exit=0 evidence -> top-level ok=False (never ok=True with evidence_ok=False)
    bad_sub = json.loads(
        tools.hive_submit(
            {"scope_id": sid, "step_id": st_w, "status": "done", "summary": "Unverified", "files_changed": ["src/ui.js"]},
            session_id="w_g5",
        )
    )
    assert bad_sub["ok"] is False

    # 2. wake_member(action="wake") auto-resolves open escalation on target session
    esc = bus.escalation_open(conn, sid, asked_by="w_g5", question="Need color?", step_id=st_w, audience="coordinator")
    bus.roster_park(conn, sid, "w_g5", next_state="waiting")
    wk = loop_driver.wake_member(ctx, conn, sid, "w_g5", "wake", "Use neon cyan")
    assert wk["ok"] is True
    esc_msg = conn.execute("SELECT resolved_by FROM messages WHERE id=?", (int(esc["message_id"]),)).fetchone()
    assert esc_msg["resolved_by"] != ""

    # 3. Completing last worker step while @coordinator is parked in waiting wakes @coordinator (without stealing st_w)
    bus.roster_park(conn, sid, "coord_g5", next_state="waiting")
    ctx.dispatched.clear()
    bus.evidence_record(conn, sid, st_w, 1, "w_g5", "npm test", 0, git_tree_sha="")
    sres = bus.step_submit(conn, sid, st_w, "w_g5", "done", summary="Verified", files_changed=["src/ui.js"])
    assert sres["ok"] is True
    loop_driver.on_step_completed(ctx, conn, sid, st_w)
    assert any(
        name == "delegate_task"
        and args.get("subagent_id") == "sa-c5"
        and "all teammate tasks have finished" in args.get("message", "").lower()
        for name, args in ctx.dispatched
    )
    assert bus.step_get(conn, sid, st_w)["child_session"] == "w_g5"
