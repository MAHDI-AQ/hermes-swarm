"""v25 residual fixes: monotonic WAL throttle (SCALE-04-WAL) and atomic re-arm (COLD-03-R1).

SCALE-04-WAL: ``maybe_passive_wal_checkpoint`` used to throttle on the caller's wall value
alone, so a backward clock step of N seconds suppressed the passive checkpoint for N seconds.
The throttle is now anchored on monotonic elapsed time plus a bounded projection of the wall
value: a backward step can only un-throttle, a forward step credits at most one interval, and
clock-jump-triggered checkpoints are budgeted per monotonic interval so repeated jumps cannot
cause a checkpoint storm. SQLite's 1000-page autocheckpoint still bounds the WAL.

COLD-03-R1: ``/swarm <goal>`` after ``/swarm off`` reused the still-suspended scope, leaving
the Primary prompt empty, the gates open, and an armed hint queued. The explicit re-arm now
restores prompt + gates + scope binding atomically, or refuses with a typed message.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from _kit import load as _kit_load

bus = _kit_load("bus")
watchdog = _kit_load("watchdog")


# --------------------------------------------------------------------------------------
# SCALE-04-WAL: monotonic throttle
# --------------------------------------------------------------------------------------


def _wal_db(tmp_path: Path) -> Any:
    db_path = tmp_path / "wal_residual.db"
    conn = bus.connect(db_path, pooled=False)
    bus.scope_open(conn, root_swarm_id="sw-wal-residual", owner_session="owner-wal")
    _wal_burst(conn, 0)
    wal_file = Path(str(db_path) + "-wal")
    assert wal_file.is_file() and wal_file.stat().st_size > 0
    return conn


def _wal_burst(conn: Any, tag: int) -> None:
    for i in range(40):
        bus.post_msg(
            conn,
            "sw-wal-residual",
            "owner-wal",
            "owner",
            "info",
            f"residual-{tag}-{i}-" + ("x" * 1024),
            parse_mentions=False,
        )


@pytest.fixture()
def wal_env(tmp_path: Path):
    watchdog._reset_wal_throttle_state()
    conn = _wal_db(tmp_path)
    try:
        yield conn
    finally:
        conn.close()
        bus.close_all()
        watchdog._reset_wal_throttle_state()


def test_wal_backward_clock_step_never_reads_as_checked_recently(wal_env: Any):
    """A decreasing `now` must not be reported as 'throttled' (the audited SCALE-04 failure)."""
    conn = wal_env
    first = watchdog.maybe_passive_wal_checkpoint(
        conn, now=1000.0, threshold_bytes=1, interval_s=60.0, force=True, mono_now=500.0
    )
    assert first["checkpointed"] is True and first["mode"] == "PASSIVE"

    _wal_burst(conn, 1)
    back = watchdog.maybe_passive_wal_checkpoint(
        conn, now=900.0, threshold_bytes=1, interval_s=60.0, mono_now=500.0
    )
    assert back.get("reason") != "throttled", back
    assert back["throttle_kind"] == "clock_backward"
    assert back["checkpointed"] is True, back
    assert back["clock_jump"] is True

    _wal_burst(conn, 2)
    forward = watchdog.maybe_passive_wal_checkpoint(
        conn, now=1061.0, threshold_bytes=1, interval_s=60.0, mono_now=500.0
    )
    assert forward.get("reason") != "throttled", forward
    assert forward["throttle_kind"] == "clock_forward"
    assert forward["checkpointed"] is True, forward


def test_wal_forward_clock_steps_are_budgeted_no_storm(wal_env: Any):
    """Repeated forward jumps inside one monotonic window cannot force a checkpoint storm."""
    conn = wal_env
    watchdog.maybe_passive_wal_checkpoint(
        conn, now=1000.0, threshold_bytes=10**9, interval_s=60.0, force=True, mono_now=10.0
    )
    kinds: list[str] = []
    for step in range(1, 11):
        _wal_burst(conn, step)
        res = watchdog.maybe_passive_wal_checkpoint(
            conn,
            now=1000.0 + step * 3600.0,
            threshold_bytes=1,
            interval_s=60.0,
            mono_now=10.0,
        )
        kinds.append(str(res.get("throttle_kind") or ""))
    assert kinds.count("clock_forward") == watchdog.WAL_CLOCK_JUMP_BUDGET, kinds
    assert kinds[-1] == "throttled", kinds
    assert kinds.count("throttled") == len(kinds) - watchdog.WAL_CLOCK_JUMP_BUDGET


def test_wal_backward_clock_steps_are_budgeted_no_storm(wal_env: Any):
    """A clock that keeps stepping backwards is bounded too, while never suppressing the first."""
    conn = wal_env
    watchdog.maybe_passive_wal_checkpoint(
        conn, now=10_000.0, threshold_bytes=10**9, interval_s=60.0, force=True, mono_now=10.0
    )
    kinds: list[str] = []
    for step in range(1, 11):
        _wal_burst(conn, 100 + step)
        res = watchdog.maybe_passive_wal_checkpoint(
            conn,
            now=10_000.0 - step * 3600.0,
            threshold_bytes=1,
            interval_s=60.0,
            mono_now=10.0,
        )
        kinds.append(str(res.get("throttle_kind") or ""))
    assert kinds.count("clock_backward") == watchdog.WAL_CLOCK_JUMP_BUDGET, kinds
    assert kinds[-1] == "throttled", kinds


def test_wal_throttle_still_uses_true_elapsed_time(wal_env: Any):
    """The v24 contract holds: a short wall-only window throttles, real elapsed time un-throttles."""
    conn = wal_env
    below = watchdog.maybe_passive_wal_checkpoint(
        conn, now=1_700_000_000.0, threshold_bytes=10**9, interval_s=60.0, mono_now=100.0
    )
    assert below["reason"] == "below_threshold"

    throttled = watchdog.maybe_passive_wal_checkpoint(
        conn, now=1_700_000_010.0, threshold_bytes=1, interval_s=60.0, mono_now=100.0
    )
    assert throttled["reason"] == "throttled", throttled
    assert throttled["checkpointed"] is False

    _wal_burst(conn, 7)
    elapsed = watchdog.maybe_passive_wal_checkpoint(
        conn, now=1_700_000_010.0, threshold_bytes=1, interval_s=60.0, mono_now=161.0
    )
    assert elapsed.get("reason") != "throttled", elapsed
    assert elapsed["throttle_kind"] == "elapsed"
    assert elapsed["checkpointed"] is True


# --------------------------------------------------------------------------------------
# COLD-03-R1: `/swarm <goal>` after `/swarm off` over a live suspended scope
# --------------------------------------------------------------------------------------


class _DummyCtx:
    def __init__(self) -> None:
        self.tools: dict[str, Any] = {}
        self.hooks: dict[str, Any] = {}
        self.commands: dict[str, Any] = {}
        self.prompt_sections: dict[str, Any] = {}
        self._cfg: dict[str, Any] = {}
        self.dispatch_tool: Any = None

    def register_tool(self, name: str, toolset: str, schema: Any, handler: Any, **_: Any) -> None:
        self.tools[name] = handler

    def register_hook(self, name: str, handler: Any) -> None:
        self.hooks[name] = handler

    def register_command(self, name: str, handler: Any, **_: Any) -> None:
        self.commands[name] = handler

    def register_system_prompt_section(self, name: str, fn: Any, **_: Any) -> None:
        self.prompt_sections[name] = fn

    def register_middleware(self, *_: Any, **__: Any) -> None:
        pass

    def register_gateway_router(self, *_: Any, **__: Any) -> None:
        pass

    def register_skill(self, *_: Any, **__: Any) -> None:
        pass

    def register_cli_command(self, *_: Any, **__: Any) -> None:
        pass

    def get_config(self, key: str, default: Any = None) -> Any:
        return self._cfg.get(key, default)


def _reset_session_maps(rs: Any) -> None:
    with rs._OPT_IN_LOCK:
        for attr in (
            "_SWARM_OPT_IN_SESSIONS",
            "_SLASH_OPT_IN_SESSIONS",
            "_SWARM_DISCOVERY_SESSIONS",
            "_OPT_OUT_SESSIONS",
            "_OPT_OUT_HYDRATED",
            "_STICKY_PROMPT_MODE",
            "_TURN_STATUS_ONLY_SESSIONS",
            "_DYN_REMINDER_SENT",
        ):
            cache = getattr(rs, attr, None)
            if cache is not None:
                cache.clear()
        rs._SUSPENDED_SCOPES.clear()
    with rs._ROLE_HINT_LOCK:
        rs._ROLE_HINT_QUEUE.clear()
    with rs._REARM_LOCK:
        rs._REARM.clear()


@pytest.fixture()
def cold_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hh = tmp_path / "hermes_home"
    hh.mkdir(parents=True, exist_ok=True)
    workspace = tmp_path / "ws"
    workspace.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh))
    for var in ("HERMES_SWARM_BUS_DB", "HERMES_SWARM_BUS_ROOT", "HERMES_SWARM_DB_PATH"):
        monkeypatch.delenv(var, raising=False)

    init = _kit_load("__init__")
    tools = _kit_load("tools")
    rs = _kit_load("runtime_state")
    _reset_session_maps(rs)

    ctx = _DummyCtx()

    def _dispatch_tool(name: str, args: dict[str, Any], session_id: str = "", **kw: Any) -> str:
        fn = getattr(tools, name, None)
        if not callable(fn):
            raise RuntimeError(f"no tool {name}")
        return fn(args, session_id=session_id, **kw)

    ctx.dispatch_tool = _dispatch_tool
    init.register(ctx)
    yield {"ctx": ctx, "rs": rs, "tools": tools, "ws": workspace}
    _reset_session_maps(rs)


def _section(ctx: _DummyCtx, sid: str) -> str:
    return ctx.prompt_sections["hermes-swarm"]({"session_id": sid, "platform": "desktop"})


def _open_scope(env: dict[str, Any], sid: str, scope_id: str) -> None:
    out = env["tools"].hive_scope(
        {"action": "open", "scope_id": scope_id, "goal": "Build the pricing page"},
        session_id=sid,
    )
    data = json.loads(out) if isinstance(out, str) else out
    assert data.get("ok") is True, data


def _scope_spec(env: dict[str, Any], sid: str, scope_id: str) -> dict[str, Any]:
    conn = bus.connect(bus.db_path_for_owner(sid))
    try:
        row = conn.execute(
            "SELECT loop_spec_json FROM scopes WHERE scope_id=?", (scope_id,)
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    return json.loads(row[0] or "{}")


def _armed_then_off(env: dict[str, Any], sid: str, scope_id: str) -> _DummyCtx:
    ctx: _DummyCtx = env["ctx"]
    ctx.hooks["pre_llm_call"](
        session_id=sid, platform="desktop", user_message=f"/swarm {scope_id} goal"
    )
    _open_scope(env, sid, scope_id)
    ctx.hooks["pre_llm_call"](
        session_id=sid,
        platform="desktop",
        user_message="The user has invoked the 'swarm' skill\nDelegate this.",
    )
    assert _section(ctx, sid).startswith("You are Primary (orchestrator)")
    msg = ctx.commands["swarm"]("off", session_id=sid)
    assert "disarmed" in msg
    return ctx


def test_cold03_r1_slash_rearm_restores_suspended_scope_atomically(cold_env):
    """`/swarm <goal>` after `/swarm off` re-arms prompt + gates + scope binding together."""
    ctx: _DummyCtx = cold_env["ctx"]
    rs = cold_env["rs"]
    sid = "sess_r1_slash"
    scope_id = "sw-r1-slash"
    _armed_then_off(cold_env, sid, scope_id)

    assert rs._is_opted_out_ram(sid) is True
    assert _scope_spec(cold_env, sid, scope_id).get("suspended") is True
    assert _section(ctx, sid) == ""
    write_args = {"path": str(cold_env["ws"] / "leak.py"), "content": "x=1\n"}
    assert ctx.hooks["pre_tool_call"](tool_name="write_file", args=write_args, session_id=sid) is None

    out = ctx.hooks["pre_llm_call"](
        session_id=sid, platform="desktop", user_message="/swarm ship the pricing page"
    )
    assert out is None  # the command layer answers the slash turn

    assert rs._is_opted_out_ram(sid) is False
    assert rs._is_user_armed(sid) is True
    spec = _scope_spec(cold_env, sid, scope_id)
    assert spec.get("suspended") is False, spec
    assert spec.get("primary_unlocked") is False, spec
    assert spec.get("resumed_ts"), spec
    assert spec.get("opt_in") is True, spec
    assert not rs._SUSPENDED_SCOPES.get(scope_id)

    # Prompt restored: the section renders the Primary prefix again.
    assert _section(ctx, sid).startswith("You are Primary (orchestrator)")
    queued = str(rs._ROLE_HINT_QUEUE.get(sid) or "")
    assert _SWARM_HINT(rs) in queued  # one-shot armed hint still delivered
    assert "You are Primary (orchestrator)" in queued  # plus the prompt for frozen-section hosts

    # Gates restored: writes are Vision-Only Primary blocks again.
    blocked = ctx.hooks["pre_tool_call"](tool_name="write_file", args=write_args, session_id=sid)
    assert isinstance(blocked, dict) and blocked.get("action") == "block", blocked
    assert "Primary (orchestrator)" in blocked["message"]

    # A following plain turn keeps the re-armed scope (no oscillation back to suspended).
    ctx.hooks["pre_llm_call"](session_id=sid, platform="desktop", user_message="Continue.")
    assert _scope_spec(cold_env, sid, scope_id).get("suspended") is False
    assert ctx.hooks["pre_tool_call"](tool_name="write_file", args=write_args, session_id=sid) is not None


def _SWARM_HINT(rs: Any) -> str:
    return str(rs._SWARM_ARMED_HINT)


def test_cold03_r1_injected_launch_rearms_suspended_scope(cold_env):
    """The turn-injection host shape: the launch message carries the same atomic re-arm."""
    ctx: _DummyCtx = cold_env["ctx"]
    rs = cold_env["rs"]
    sid = "sess_r1_inject"
    scope_id = "sw-r1-inject"
    _armed_then_off(cold_env, sid, scope_id)

    out = ctx.hooks["pre_llm_call"](
        session_id=sid,
        platform="desktop",
        user_message=(
            "The user has invoked the 'swarm' skill\n"
            "Ship the pricing page (see the `hermes-swarm:swarm` skill)."
        ),
    )
    assert isinstance(out, dict), out
    assert "Primary (orchestrator)" in str(out.get("context") or "")
    assert _scope_spec(cold_env, sid, scope_id).get("suspended") is False
    assert _section(ctx, sid).startswith("You are Primary (orchestrator)")
    blocked = ctx.hooks["pre_tool_call"](
        tool_name="write_file",
        args={"path": str(cold_env["ws"] / "leak2.py"), "content": "x=1\n"},
        session_id=sid,
    )
    assert isinstance(blocked, dict) and blocked.get("action") == "block"


def test_cold03_r1_plain_turn_with_opt_in_history_never_un_suspends(cold_env):
    """A historical launch phrase must not resurrect a scope that `/swarm off` suspended."""
    ctx: _DummyCtx = cold_env["ctx"]
    rs = cold_env["rs"]
    sid = "sess_r1_history"
    scope_id = "sw-r1-history"
    _armed_then_off(cold_env, sid, scope_id)

    hist = [
        {"role": "user", "content": "/swarm build the settings page"},
        {"role": "assistant", "content": "queued"},
        {"role": "user", "content": "Use a swarm and delegate this."},
        {"role": "assistant", "content": "coordinator spawned"},
    ]
    ctx.hooks["pre_llm_call"](
        session_id=sid, platform="desktop", user_message="Continue.", conversation_history=hist
    )
    assert _scope_spec(cold_env, sid, scope_id).get("suspended") is True
    assert rs._is_opted_out_ram(sid) is True
    assert _section(ctx, sid) == ""
    assert (
        ctx.hooks["pre_tool_call"](
            tool_name="write_file",
            args={"path": str(cold_env["ws"] / "leak4.py"), "content": "x=1\n"},
            session_id=sid,
        )
        is None
    )


def test_cold03_r1_rearm_then_off_round_trip(cold_env):
    """The restored scope can be disarmed again; the re-arm did not wedge the suspension state."""
    ctx: _DummyCtx = cold_env["ctx"]
    rs = cold_env["rs"]
    sid = "sess_r1_roundtrip"
    scope_id = "sw-r1-roundtrip"
    _armed_then_off(cold_env, sid, scope_id)

    assert ctx.hooks["pre_llm_call"](
        session_id=sid, platform="desktop", user_message="/swarm retry the pricing page"
    ) is None
    assert _scope_spec(cold_env, sid, scope_id).get("suspended") is False
    assert _section(ctx, sid).startswith("You are Primary (orchestrator)")

    again = ctx.commands["swarm"]("off", session_id=sid)
    assert "disarmed" in again
    assert _scope_spec(cold_env, sid, scope_id).get("suspended") is True
    assert rs._is_user_armed(sid) is False
    assert _section(ctx, sid) == ""


def test_cold03_r1_refuses_instead_of_half_arming_when_update_does_not_persist(cold_env, monkeypatch):
    """A re-arm whose scope write does not persist is refused and leaves nothing armed."""
    ctx: _DummyCtx = cold_env["ctx"]
    rs = cold_env["rs"]
    sid = "sess_r1_refuse"
    scope_id = "sw-r1-refuse"
    _armed_then_off(cold_env, sid, scope_id)
    stale_spec = json.dumps(_scope_spec(cold_env, sid, scope_id))

    real_get = rs._scope_get
    calls = {"n": 0}

    def _stale_readback(conn: Any, target: str):
        row = real_get(conn, target)
        calls["n"] += 1
        if calls["n"] >= 2 and row is not None:
            row = dict(row)
            row["loop_spec_json"] = stale_spec
        return row

    monkeypatch.setattr(rs, "_scope_get", _stale_readback)

    out = ctx.hooks["pre_llm_call"](
        session_id=sid, platform="desktop", user_message="/swarm a brand new goal"
    )
    assert isinstance(out, dict) and out.get("action") == "block", out
    assert "scope_suspended" in str(out.get("message") or "")
    assert "/swarm resume" in str(out.get("message") or "")

    # No half-armed state: disarmed, prompt frozen/empty, gates still open (scope suspended).
    assert rs._is_user_armed(sid) is False
    assert rs._is_opted_out_ram(sid) is True
    assert _section(ctx, sid) == ""
    write_args = {"path": str(cold_env["ws"] / "leak3.py"), "content": "x=1\n"}
    assert ctx.hooks["pre_tool_call"](tool_name="write_file", args=write_args, session_id=sid) is None
