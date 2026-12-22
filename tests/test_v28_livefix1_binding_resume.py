"""Live-lab P1 regressions: seat -> scope/session binding and coordinator resumption.

The live-lab run showed a spawned seat whose roster row kept its ``spawning:...``
placeholder while the host ran a different real subagent session id, so every seat
``hive_*`` call failed with ``no_scope`` and steps stayed pending. The coordinator's
oneshot turn also ended while the seat was still running and nothing resumed it when
the seat later progressed/finished. These tests simulate those exact event shapes.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from _kit import load

bus = load("bus")
tools = load("tools")
init = load("__init__")
loop_driver = load("loop_driver")


class _FakeCtx:
    def __init__(self) -> None:
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self.dispatched: list[tuple[str, dict]] = []
        self.config: dict[str, object] = {"claims_enforce": "refuse"}

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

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
        pass

    def on_unload(self, fn):
        pass

    def inject_message(self, content, *, session_key=""):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        args = dict(args or {})
        self.dispatched.append((name, args))
        if name == "delegate_task":
            return json.dumps({"ok": True, "subagent_id": "sa_resumed_coord"})
        if name in tools.TOOL_HANDLERS:
            return tools.TOOL_HANDLERS[name](args, session_id=session_id)
        return json.dumps({"ok": False, "error": f"unknown tool {name}"})


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    try:
        loop_driver.reset_runtime_for_start()
    except Exception:
        pass
    ctx = _FakeCtx()
    init.register(ctx)
    tools.set_ctx(ctx)
    init._PLUGIN_CTX = ctx
    conn = bus.connect(db, pooled=False)
    resumes = getattr(loop_driver, "_RECENT_SEAT_RESUMES", None)
    if isinstance(resumes, dict):
        resumes.clear()
    yield SimpleNamespace(home=tmp_path, db=db, conn=conn, ctx=ctx)
    try:
        loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
    except Exception:
        pass
    try:
        tools.set_ctx(None)
    except Exception:
        pass
    init._PLUGIN_CTX = None
    try:
        bus.close_pooled(db)
    except Exception:
        pass


def _scope_with_pending_step(env, *, owner="primary_live", lane="builder-1", role="coder"):
    sid = "sw-livefix1"
    bus.scope_open(env.conn, root_swarm_id=sid, owner_session=owner, tier="B", vision_anchor="Live fix", scope_id=sid)
    step_id = bus.step_create(
        env.conn, sid, name=lane, role_profile=role, lane_key=lane, work_packet={"objective": "Build index.html"}
    )
    placeholder = f"spawning:{sid}:{step_id}:16744f49"
    ok, _row, _reason = bus.roster_try_reserve_spawn(
        env.conn, sid, lane, role, placeholder, parent_session=owner
    )
    assert ok is True
    env.conn.execute(
        "UPDATE steps SET child_session=?, lane_key=? WHERE scope_id=? AND step_id=?",
        (placeholder, lane, sid, step_id),
    )
    env.conn.commit()
    return sid, step_id, placeholder


def test_placeholder_roster_is_promoted_on_real_subagent_start(env):
    sid, step_id, placeholder = _scope_with_pending_step(env)
    seat_sid = "real_subagent_session_A"

    init._on_subagent_start(
        parent_session_id="primary_live",
        child_session_id=seat_sid,
        child_subagent_id="sa_live_1",
        child_role="coder",
        child_goal=f"[{sid}#{step_id}] Build the game",
    )

    # Roster row is bound to the real session; the placeholder row is gone.
    rows = [dict(r) for r in env.conn.execute("SELECT * FROM roster WHERE scope_id=?", (sid,)).fetchall()]
    assert [r["child_session"] for r in rows] == [seat_sid], rows
    row = rows[0]
    assert row["state"] == "active"
    assert row["tip_session_id"] == seat_sid
    assert row["subagent_id"] == "sa_live_1"

    # Step left pending/placeholder is activated and bound to the live seat session.
    st = dict(env.conn.execute("SELECT status, child_session, subagent_id FROM steps WHERE scope_id=? AND step_id=?", (sid, step_id)).fetchone())
    assert st["status"] == "active"
    assert st["child_session"] == seat_sid

    # Seat tool calls resolve the scope (regression: previously no_scope).
    status = json.loads(tools.hive_scope({"action": "status"}, session_id=seat_sid))
    assert status["ok"] is True and status["scope_id"] == sid

    # hive_inbox routes messages addressed to the lane to the real seat session.
    posted = json.loads(
        tools.hive_post({"scope_id": sid, "to": "@builder-1", "message": "start with the canvas"}, session_id="primary_live")
    )
    assert posted["ok"] is True
    inbox = json.loads(tools.hive_inbox({"scope_id": sid}, session_id=seat_sid))
    assert inbox["ok"] is True
    bodies = [m.get("body") or m.get("preview") for m in inbox.get("messages", [])]
    assert any("start with the canvas" in str(b) for b in bodies), inbox


def test_rebuilt_child_session_is_aliased_and_routed(env):
    sid = "sw-livefix1-rebuild"
    bus.scope_open(env.conn, root_swarm_id=sid, owner_session="primary_live", tier="B", vision_anchor="Rebuild", scope_id=sid)
    canon = "canon_seat_session"
    bus.roster_upsert(env.conn, sid, canon, role_name="builder-1", role_profile="coder", parent_session="primary_live")
    step_id = bus.step_create(env.conn, sid, name="builder-1", role_profile="coder", lane_key="builder-1")
    bus.step_claim_cas(env.conn, sid, canon, role_name="builder-1", step_id=step_id)

    rebuilt = "rebuilt_child_session_B"
    out = loop_driver.bind_seat_child_session(
        env.conn, sid, canon, rebuilt, root_swarm_id=sid, role_profile="coder", subagent_id="sa_rebuild"
    )
    assert out["ok"] is True and out["canonical"] == canon
    row = dict(env.conn.execute("SELECT * FROM roster WHERE scope_id=? AND child_session=?", (sid, canon)).fetchone())
    assert row["tip_session_id"] == rebuilt
    assert init._tip_alias_get(rebuilt) == canon

    status = json.loads(tools.hive_scope({"action": "status"}, session_id=rebuilt))
    assert status["ok"] is True and status["scope_id"] == sid

    tools.hive_post({"scope_id": sid, "to": "@builder-1", "message": "continue on rebuilt session"}, session_id="primary_live")
    inbox = json.loads(tools.hive_inbox({"scope_id": sid}, session_id=rebuilt))
    bodies = [m.get("body") or m.get("preview") for m in inbox.get("messages", [])]
    assert any("continue on rebuilt session" in str(b) for b in bodies), inbox

    # Placeholder variant: a cold relaunch binds the placeholder to the live session.
    sid2 = "sw-livefix1-cold"
    bus.scope_open(env.conn, root_swarm_id=sid2, owner_session="primary_live", tier="B", vision_anchor="Cold", scope_id=sid2)
    ph = f"spawning:{sid2}:1:abcd1234"
    bus.roster_try_reserve_spawn(env.conn, sid2, "verifier-1", "verifier", ph, parent_session="primary_live")
    st2 = bus.step_create(env.conn, sid2, name="verifier-1", role_profile="verifier", lane_key="verifier-1")
    env.conn.execute("UPDATE steps SET child_session=? WHERE scope_id=? AND step_id=?", (ph, sid2, st2))
    env.conn.commit()
    out2 = loop_driver.bind_seat_child_session(
        env.conn, sid2, ph, "cold_child_session_C", root_swarm_id=sid2, role_profile="verifier", subagent_id="sa_cold"
    )
    assert out2["ok"] is True and out2["canonical"] == "cold_child_session_C"
    assert env.conn.execute("SELECT 1 FROM roster WHERE scope_id=? AND child_session=?", (sid2, ph)).fetchone() is None
    assert dict(env.conn.execute("SELECT child_session, status FROM steps WHERE scope_id=? AND step_id=?", (sid2, st2)).fetchone())["child_session"] == "cold_child_session_C"


def test_coordinator_member_is_resumed_when_seat_finishes(env, monkeypatch):
    sid = "sw-livefix1-resume"
    bus.scope_open(env.conn, root_swarm_id=sid, owner_session="primary_live", tier="B", vision_anchor="Resume", scope_id=sid)
    bus.roster_upsert(
        env.conn, sid, "coord_oneshot", subagent_id="sa_coord", role_name="coordinator",
        role_profile="coordinator", parent_session="primary_live", state="waiting",
    )
    bus.roster_upsert(env.conn, sid, "seat_builder", subagent_id="sa_seat", role_name="builder-1", role_profile="coder", parent_session="coord_oneshot", state="active")
    step_id = bus.step_create(env.conn, sid, name="builder-1", role_profile="coder", lane_key="builder-1")
    bus.step_claim_cas(env.conn, sid, "seat_builder", role_name="builder-1", step_id=step_id)
    # Mark baton as NOT having already dispatched/retried so coordinator wake path fires (v0.36.3).
    monkeypatch.setattr(loop_driver, "on_step_completed", lambda *a, **kw: {"ok": True, "action": "noop"})

    # Simulate the seat finishing after the coordinator's oneshot turn already ended.
    init._on_subagent_stop(
        parent_session_id="coord_oneshot",
        child_session_id="seat_builder",
        child_role="builder-1",
        child_status="completed",
        child_summary="index.html delivered",
    )

    coord_row = dict(env.conn.execute("SELECT state, wake_count FROM roster WHERE scope_id=? AND child_session=?", (sid, "coord_oneshot")).fetchone())
    assert coord_row["state"] == "active" and int(coord_row["wake_count"] or 0) >= 1, coord_row
    resumes = [a for n, a in env.ctx.dispatched if n == "delegate_task" and a.get("action") == "continue"]
    assert any(a.get("subagent_id") == "sa_coord" for a in resumes), env.ctx.dispatched


def test_owner_is_resumed_on_seat_progress_and_stop(env, monkeypatch):
    sid = "sw-livefix1-owner"
    bus.scope_open(env.conn, root_swarm_id=sid, owner_session="primary_owner", tier="B", vision_anchor="Owner", scope_id=sid)
    bus.roster_upsert(env.conn, sid, "seat_progress", role_name="builder-1", role_profile="coder", parent_session="primary_owner", state="active")
    step_id = bus.step_create(env.conn, sid, name="builder-1", role_profile="coder", lane_key="builder-1")
    bus.step_claim_cas(env.conn, sid, "seat_progress", role_name="builder-1", step_id=step_id)
    monkeypatch.setattr(loop_driver, "on_step_completed", lambda *a, **kw: {"ok": True, "action": "noop"})

    res = loop_driver.resume_coordinator_after_seat(
        env.conn,
        sid,
        sid,
        seat_session="seat_progress",
        seat_name="builder-1",
        step_id=step_id,
        status="progress",
        summary="wrote index.html draft",
        reason="seat_progress",
        ctx=env.ctx,
    )
    assert res.get("ok") is True and res.get("coordinator") is True
    assert any(sk == "primary_owner" and "builder-1" in msg and "made progress" in msg for sk, msg in env.ctx.injected), env.ctx.injected

    # Finish transition also ensures the owner is woken even with no unread mention/ticket.
    before = len(env.ctx.injected)
    init._on_subagent_stop(
        parent_session_id="primary_owner",
        child_session_id="seat_progress",
        child_role="builder-1",
        child_status="completed",
        child_summary="index.html ready",
    )
    new_inj = env.ctx.injected[before:]
    assert any(sk == "primary_owner" and "builder-1" in msg for sk, msg in new_inj), new_inj
