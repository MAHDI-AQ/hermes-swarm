"""v0.31 Wave 1A — Async Turn-Parking, Clean STOP Fence, and Interruptible sync_baton.

Hermetic, deterministic in-process tests (zero LLM calls, zero network, zero WSL).
"""

from __future__ import annotations

import json
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
init = load("__init__")
loop_driver = load("loop_driver")
outer_loop = load("_runner.outer_loop")
spawn_mod = load("_runner.spawn")
wake_steer = load("_runner.wake_steer")
sync_baton = load("_runner.sync_baton")
scope_mod = load("_tools.scope")
lifecycle = load("_hooks.lifecycle")
hooks_state = load("_hooks.state")
hooks_activity = load("_hooks.activity")
runner_state = load("_runner.state")

PRIMARY = "primary-wave1a"


class _FakeCtx:
    def __init__(self, cwd: str = "", *, platform: str = "", is_interactive: bool | None = None) -> None:
        self._cwd = cwd
        self.platform = platform
        self.is_interactive = is_interactive
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self.config: dict[str, object] = {"chore_sweep": False, "claims_enforce": "refuse"}

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

    def session_cwd(self) -> str:
        return self._cwd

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

    def inject_message(self, content, *, session_key="", **_kw):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id="", **_kw):
        payload = dict(args or {})
        if name in getattr(tools, "TOOL_HANDLERS", {}):
            return tools.TOOL_HANDLERS[name](payload, session_id=session_id)
        return json.dumps({"ok": True, "subagent_id": "sa-fake"})


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(home / "plugin-data"))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    for k in (
        "HERMES_SESSION_KEY",
        "HERMES_PLATFORM",
        "HERMES_ONESHOT",
        "HERMES_NONINTERACTIVE",
        "HERMES_BATCH",
        "HERMES_CRON",
        "HERMES_KANBAN",
        "HERMES_DESKTOP",
        "HERMES_GATEWAY",
        "HERMES_INTERACTIVE",
        "HERMES_SWARM_SYNC_LAUNCH",
    ):
        monkeypatch.delenv(k, raising=False)

    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db, raising=False)
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)

    try:
        loop_driver.reset_runtime_for_start()
    except Exception:
        pass
    sync_baton.reset_for_tests()
    wake_steer.reset_resumption_retries_for_tests()
    with lifecycle._USER_STOPPED_LOCK:
        lifecycle._USER_STOPPED_SCOPES.clear()

    ctx = _FakeCtx(str(project))
    init.register(ctx)
    tools.set_ctx(ctx)
    init._PLUGIN_CTX = ctx
    init.mark_swarm_opt_in(PRIMARY, slash_or_skill=True, user_armed=True)
    conn = bus.connect(db, pooled=False)

    yield SimpleNamespace(home=home, db=db, conn=conn, ctx=ctx, project=project, tmp=tmp_path)

    with lifecycle._USER_STOPPED_LOCK:
        lifecycle._USER_STOPPED_SCOPES.clear()
    sync_baton.reset_for_tests()
    wake_steer.reset_resumption_retries_for_tests()
    try:
        loop_driver.shutdown_runtime()
    except Exception:
        pass
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    try:
        conn.close()
    except Exception:
        pass
    try:
        bus.close_pooled(db)
    except Exception:
        pass


def _tool(handler, args: dict, sid: str = PRIMARY, ctx=None) -> dict:
    kw = {"session_id": sid}
    if ctx is not None:
        kw["ctx"] = ctx
    out = handler(dict(args), **kw)
    assert isinstance(out, str), out
    return json.loads(out)


def _launch_args(env, sid: str, **extra) -> dict:
    args = {
        "action": "launch",
        "goal": "Build the feature cleanly",
        "scope_id": sid,
        "project_root": str(env.project),
        "cwd": str(env.project),
        "needs_coordinator": False,
        "topology": "sequential",
        "steps": [
            {
                "name": "maker-1",
                "role": "coder",
                "objective": "Implement mod.py",
                "paths": ["mod.py"],
            }
        ],
    }
    args.update(extra)
    return args


def _install_fake_spawn(monkeypatch, *, hold_event: threading.Event | None = None):
    spawned: list[dict] = []

    def _fake_spawn(ctx_arg, conn_arg, scope_arg, step_id, **overrides):
        sess = f"maker-s{len(spawned) + 1}"
        bus.roster_upsert(
            conn_arg,
            scope_arg,
            sess,
            role_name="maker-1",
            role_profile="coder",
            parent_session=PRIMARY,
            state="active",
        )
        bus.step_claim_cas(conn_arg, scope_arg, sess, role_name="maker-1", lane_key="maker-1", step_id=int(step_id))
        spawned.append({"scope_id": scope_arg, "step_id": int(step_id), "session": sess})
        if hold_event is not None:
            hold_event.set()
        return {"ok": True, "launched": True, "step_id": int(step_id), "child_session": sess}

    monkeypatch.setattr(outer_loop, "spawn_step", _fake_spawn)
    monkeypatch.setattr(spawn_mod, "spawn_step", _fake_spawn)
    return spawned


# ── 1. Native Async Turn-Parking Default on Interactive / Desktop / Gateway ───


def test_interactive_launch_without_wait_returns_async_immediately(env, monkeypatch):
    sid = "sw-w1a-async"
    monkeypatch.setenv("HERMES_SESSION_KEY", "desktop:conv-42")
    _install_fake_spawn(monkeypatch)

    called_sync = {"n": 0}
    orig_sync = scope_mod._run_sync_wait

    def _spy_sync(*a, **kw):
        called_sync["n"] += 1
        return orig_sync(*a, **kw)

    monkeypatch.setattr(scope_mod, "_run_sync_wait", _spy_sync)

    t0 = time.monotonic()
    res = _tool(tools.hive_scope, _launch_args(env, sid))
    elapsed = time.monotonic() - t0

    assert res.get("ok") is True, res
    assert res.get("status") == "launched", res
    assert res.get("mode") == "async", res
    assert res.get("scope_id") == sid
    assert res.get("wait") is False
    assert "end your turn cleanly" in str(res.get("next") or "").lower()
    assert "automatically wake" in str(res.get("next") or "").lower()
    assert called_sync["n"] == 0
    assert elapsed < 1.0


def test_interactive_launch_with_explicit_wait_true_enters_sync_baton(env, monkeypatch):
    sid = "sw-w1a-explicit-wait"
    monkeypatch.setenv("HERMES_SESSION_KEY", "desktop:conv-99")
    _install_fake_spawn(monkeypatch)

    called_sync: list[tuple[str, float]] = []

    def _stub_sync(ctx_arg, conn_arg, scope_id_arg, *, timeout_s=0.0):
        called_sync.append((scope_id_arg, float(timeout_s)))
        return {"ok": True, "status": "paused", "scope_id": scope_id_arg, "reason": "stub"}

    monkeypatch.setattr(scope_mod, "_run_sync_wait", _stub_sync)

    res = _tool(tools.hive_scope, _launch_args(env, sid, wait=True))
    assert res.get("ok") is True, res
    assert called_sync == [(sid, 0.0)]
    assert res.get("status") == "paused"


def test_is_interactive_async_session_respects_oneshot_and_finite_flags(env, monkeypatch):
    # Desktop / gateway / interactive ctx -> True
    monkeypatch.setenv("HERMES_SESSION_KEY", "desktop:tab-1")
    assert scope_mod._is_interactive_async_session(env.ctx) is True

    # HERMES_ONESHOT overrides desktop session key -> False
    monkeypatch.setenv("HERMES_ONESHOT", "1")
    assert scope_mod._is_interactive_async_session(env.ctx) is False
    monkeypatch.delenv("HERMES_ONESHOT")

    # HERMES_NONINTERACTIVE overrides -> False
    monkeypatch.setenv("HERMES_NONINTERACTIVE", "true")
    assert scope_mod._is_interactive_async_session(env.ctx) is False
    monkeypatch.delenv("HERMES_NONINTERACTIVE")

    # Finite session-key prefix (cron/kanban/http) -> False
    monkeypatch.setenv("HERMES_SESSION_KEY", "cron:nightly-sync")
    assert scope_mod._is_interactive_async_session(env.ctx) is False
    monkeypatch.delenv("HERMES_SESSION_KEY")

    # Platform on ctx
    desktop_ctx = _FakeCtx(str(env.project), platform="desktop")
    kanban_ctx = _FakeCtx(str(env.project), platform="kanban")
    assert scope_mod._is_interactive_async_session(desktop_ctx) is True
    assert scope_mod._is_interactive_async_session(kanban_ctx) is False


# ── 2. Clean STOP Fence: _on_session_end(interrupted=True) & Guards ─────────


def test_session_end_interrupted_halts_swarm_and_blocks_crash_and_wake(env, monkeypatch):
    sid = "sw-w1a-stop"
    bus.scope_open(
        env.conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session=PRIMARY,
        tier="B",
        vision_anchor={"goal": "Test clean STOP fence"},
        loop_spec={"project_root": str(env.project), "cwd": str(env.project)},
    )
    step_id = bus.step_create(
        env.conn,
        sid,
        name="maker-1",
        role_profile="coder",
        lane_key="maker-1",
        work_packet={"objective": "edit app.py"},
    )
    child_sid = "child-maker-stop"
    bus.roster_upsert(
        env.conn,
        sid,
        child_sid,
        role_name="maker-1",
        role_profile="coder",
        parent_session=PRIMARY,
        state="active",
    )
    bus.step_claim_cas(env.conn, sid, child_sid, role_name="maker-1", lane_key="maker-1", step_id=step_id)

    cancel_calls: list[str] = []
    retry_cancel_calls: list[str] = []
    monkeypatch.setattr(
        loop_driver,
        "cancel_scope_runners",
        lambda sc, **_kw: (cancel_calls.append(str(sc)) or 1),
    )
    monkeypatch.setattr(
        loop_driver,
        "cancel_resumption_retries",
        lambda *, scope_id="", root_swarm_id="": (retry_cancel_calls.append(str(scope_id)) or 1),
    )

    # Simulate user clicking STOP -> Primary's session ends with interrupted=True
    lifecycle._on_session_end(session_id=PRIMARY, interrupted=True, turn_exit_reason="interrupted")

    assert lifecycle.is_scope_user_stopped(sid) is True
    assert sid in cancel_calls
    assert sid in retry_cancel_calls
    sc_after = bus.scope_get(env.conn, sid) or {}
    lp_after = json.loads(sc_after.get("loop_spec_json") or "{}")
    assert lp_after.get("suspended") is True
    assert lp_after.get("user_stopped") is True

    # Intentional cancel was recorded for the active worker BEFORE runner cancellation
    assert (sid, child_sid) in runner_state._INTENTIONAL_CANCELS
    assert runner_state._INTENTIONAL_CANCELS[(sid, child_sid)] == "cancel"

    # Worker now departs with status="interrupted": must NOT mark failed, must NOT wake Primary
    lifecycle._on_subagent_stop(
        parent_session_id=PRIMARY,
        child_session_id=child_sid,
        child_role="coder",
        child_status="interrupted",
        child_summary="Interrupted by user",
    )
    step_after = bus.step_get(env.conn, sid, step_id) or {}
    assert str(step_after.get("status") or "").lower() != "failed", step_after
    member_after = bus.member_row(env.conn, sid, child_sid) or {}
    assert str(member_after.get("state") or "").lower() != "error", member_after
    assert env.ctx.injected == [], f"STOP fence leaked wake to Primary: {env.ctx.injected}"

    # notify_owner_or_wake MUST refuse to inject_message while user-stopped
    wres = wake_steer.notify_owner_or_wake(
        env.conn,
        sid,
        sid,
        PRIMARY,
        "late worker update",
        ctx=env.ctx,
        audience="primary",
    )
    assert wres.get("ok") is True and wres.get("woke") is False
    assert wres.get("skipped") == "scope_stopped_by_user"
    assert env.ctx.injected == []

    # outer_loop guards MUST refuse to retry, freeze-escalate, or advance a user-stopped scope
    sc_now = bus.scope_get(env.conn, sid) or {}
    oc = outer_loop.on_step_completed(env.ctx, env.conn, sid, step_id)
    assert oc.get("action") == "noop" and oc.get("reason") == "scope_stopped_by_user"
    rc = outer_loop._retry_or_freeze_coder(
        env.ctx, env.conn, sc_now, step_id, "worker_crashed", failure_delta="interrupted"
    )
    assert rc.get("action") == "noop" and rc.get("reason") == "scope_stopped_by_user"
    fc = outer_loop._escalate_freeze(env.ctx, env.conn, sc_now, step_id, 2, 2, "frozen", {})
    assert fc.get("action") == "noop" and fc.get("reason") == "scope_stopped_by_user"
    assert env.ctx.injected == []

    # Explicit user resume clears the STOP fence cleanly
    resumed = _tool(tools.hive_scope, {"action": "resume", "scope_id": sid}, sid=PRIMARY)
    assert resumed.get("ok") is True and resumed.get("suspended") is False
    assert lifecycle.is_scope_user_stopped(sid) is False
    lp_resumed = json.loads((bus.scope_get(env.conn, sid) or {}).get("loop_spec_json") or "{}")
    assert lp_resumed.get("user_stopped") is False
    assert lp_resumed.get("suspended") is False


def test_agent_loop_stopped_also_halts_owner_scopes(env, monkeypatch):
    sid = "sw-w1a-loopstop"
    bus.scope_open(
        env.conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session=PRIMARY,
        tier="B",
        vision_anchor={"goal": "Test /stop messaging hook"},
        loop_spec={"owner_route_key": "telegram:chat-77"},
    )
    lifecycle._on_agent_loop_stopped(session_key="telegram:chat-77", session_id="", reason="/stop")
    assert lifecycle.is_scope_user_stopped(sid) is True
    lp = json.loads((bus.scope_get(env.conn, sid) or {}).get("loop_spec_json") or "{}")
    assert lp.get("user_stopped") is True and lp.get("suspended") is True


# ── 3. sync_baton Exits Promptly on tools.context.is_interrupted() ──────────


def test_sync_baton_exits_promptly_when_host_is_interrupted(env, monkeypatch):
    sid = "sw-w1a-baton-int"
    bus.scope_open(
        env.conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session=PRIMARY,
        tier="B",
        vision_anchor={"goal": "Interruptible sync_baton wait"},
        loop_spec={"project_root": str(env.project)},
    )
    step_id = bus.step_create(env.conn, sid, name="maker-1", role_profile="coder", lane_key="maker-1")
    bus.roster_upsert(
        env.conn, sid, "maker-int-s1", role_name="maker-1", role_profile="coder", parent_session=PRIMARY, state="active"
    )
    bus.step_claim_cas(env.conn, sid, "maker-int-s1", role_name="maker-1", lane_key="maker-1", step_id=step_id)

    flag = {"interrupted": False}
    fake_tc = SimpleNamespace(is_interrupted=lambda: flag["interrupted"])
    monkeypatch.setitem(sys.modules, "tools.context", fake_tc)
    monkeypatch.setattr(sync_baton, "_INTERRUPT_POLL_S", 0.05)

    def _trigger_stop():
        time.sleep(0.08)
        flag["interrupted"] = True

    t = threading.Thread(target=_trigger_stop, daemon=True)
    t.start()

    t0 = time.monotonic()
    res = sync_baton.run_scope_until_settled_or_blocked(
        env.ctx,
        env.conn,
        sid,
        options=sync_baton.SyncLaunchOptions(wait=True, timeout_s=0.0),
    )
    elapsed = time.monotonic() - t0
    t.join(timeout=1.0)

    assert res.get("ok") is True, res
    assert res.get("status") == "stopped", res
    assert res.get("stopped_by_user") is True, res
    assert lifecycle.is_scope_user_stopped(sid) is True
    assert elapsed < 1.0, f"sync_baton took too long to notice interrupt: {elapsed:.3f}s"


def test_sync_baton_continue_wait_includes_live_progress_telemetry(env, monkeypatch):
    sid = "sw-w1a-telemetry"
    bus.scope_open(
        env.conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session=PRIMARY,
        tier="B",
        vision_anchor={"goal": "Live progress telemetry"},
        loop_spec={"project_root": str(env.project)},
    )
    step_id = bus.step_create(
        env.conn,
        sid,
        name="maker-1",
        role_profile="coder",
        lane_key="maker-1",
        work_packet={"files_changed": ["src/app.py"]},
    )
    child_sid = "maker-tel-s1"
    bus.roster_upsert(
        env.conn, sid, child_sid, role_name="maker-1", role_profile="coder", parent_session=PRIMARY, state="active"
    )
    bus.step_claim_cas(env.conn, sid, child_sid, role_name="maker-1", lane_key="maker-1", step_id=step_id)

    with hooks_state.LIVE_TELEMETRY_LOCK:
        hooks_state.LIVE_TELEMETRY[(sid, step_id, child_sid)] = {"tool_calls": 7}
    hooks_activity.touch_live_activity(
        child_sid,
        activity_kind="writing",
        kind="write",
        label="editing src/app.py",
        tool="patch",
        root_swarm_id=sid,
        scope_id=sid,
    )
    monkeypatch.setattr(sync_baton, "_SYNC_WAIT_SLICE_S", 0.08)
    monkeypatch.setattr(sync_baton, "_INTERRUPT_POLL_S", 0.04)

    res = sync_baton.run_scope_until_settled_or_blocked(
        env.ctx,
        env.conn,
        sid,
        options=sync_baton.SyncLaunchOptions(wait=True, timeout_s=0.0),
    )
    assert res.get("ok") is True and res.get("status") == "continue_wait", res
    assert isinstance(res.get("active_step"), dict) and res["active_step"]["name"] == "maker-1"
    assert int(res.get("tool_calls") or 0) >= 7
    assert "src/app.py" in (res.get("files_changed") or [])
    assert res.get("last_tool") == "patch"


# ── 4. Tier-1 Promotion Unlocked for Multi-Subsystem Friction/Expansion ─────


def test_promote_primary_led_scope_allows_tier1_multi_subsystem_friction(env, monkeypatch):
    sid = "sw-w1a-promote"
    bus.scope_open(
        env.conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session=PRIMARY,
        tier="B",
        vision_anchor={"goal": "Expand into multi-subsystem feature"},
        loop_spec={
            "project_root": str(env.project),
            "needs_coordinator": False,
            "launch_mode": "primary_direct",
            "admission": {"tier": "tier_1"},
        },
    )
    scope = bus.scope_get(env.conn, sid)

    # Routine verifier failure still suppressed on tier_1 without operator opt-in
    suppressed = outer_loop.promote_primary_led_scope(
        env.ctx, env.conn, scope, trigger="verifier_failed_twice", reason="failed twice", step_id=1
    )
    assert suppressed is None

    # Multi-subsystem friction/expansion unlocks promotion from tier_1
    monkeypatch.setattr(outer_loop, "spawn_step", lambda *a, **kw: {"ok": True, "launched": True})
    promoted = outer_loop.promote_primary_led_scope(
        env.ctx,
        env.conn,
        scope,
        trigger="multi_subsystem_friction",
        reason="Work expanded across auth, billing, and frontend",
        step_id=1,
    )
    assert isinstance(promoted, dict) and promoted.get("ok") is True
    assert promoted.get("action") == "promoted_to_coordinator"
    after = json.loads((bus.scope_get(env.conn, sid) or {}).get("loop_spec_json") or "{}")
    assert after.get("needs_coordinator") is True
