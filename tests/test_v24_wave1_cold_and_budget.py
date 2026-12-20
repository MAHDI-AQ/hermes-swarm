"""Wave 1.2 verification suite: cold-session purity, coalesced 1.0s budget/span flusher,
pooled hook connections, durable AIMD/bounce/pending_wake control state, event-driven
hive_wake(wait), parked worker RAM hygiene, and modern legacy-tool inference cleanup.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from _kit import load as _kit_load


class _DummyCtx:
    def __init__(self) -> None:
        self.tools: dict[str, Any] = {}
        self.hooks: dict[str, Any] = {}
        self.commands: dict[str, Any] = {}
        self.prompt_sections: dict[str, Any] = {}
        self._cfg: dict[str, Any] = {}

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


@pytest.fixture()
def wave1_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hh = tmp_path / "hermes_home"
    hh.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh))
    monkeypatch.delenv("HERMES_SWARM_BUS_DB", raising=False)
    monkeypatch.delenv("HERMES_SWARM_BUS_ROOT", raising=False)
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)

    init = _kit_load("__init__")
    bus = _kit_load("bus")
    tools = _kit_load("tools")
    hooks = _kit_load("hooks")
    rs = _kit_load("runtime_state")
    ld = _kit_load("loop_driver")
    eh = _kit_load("event_hub")

    ctx = _DummyCtx()
    init.register(ctx)
    rs.clear_scope_usage_buffer()
    with ld._AIMD_LOCK:
        ld._AIMD_STATE.update({"limit": 0, "cooldown_until": 0.0, "consecutive_429": 0, "consecutive_ok": 0})
    ld._AIMD_HYDRATED_DBS.clear()
    with ld._PAIR_BOUNCE_LOCK:
        ld._PAIR_BOUNCES.clear()
        ld._PAIR_BOUNCE_HYDRATED_SCOPES.clear()
    ld.reset_runtime_for_start()

    yield {
        "hh": hh,
        "tmp_path": tmp_path,
        "ctx": ctx,
        "init": init,
        "bus": bus,
        "tools": tools,
        "hooks": hooks,
        "rs": rs,
        "ld": ld,
        "eh": eh,
    }

    rs.clear_scope_usage_buffer()
    with ld._AIMD_LOCK:
        ld._AIMD_STATE.update({"limit": 0, "cooldown_until": 0.0, "consecutive_429": 0, "consecutive_ok": 0})
    ld._AIMD_HYDRATED_DBS.clear()
    bus.close_pooled()


def test_w12_cold_session_20_tools_and_5_api_calls_zero_sqlite_opens(wave1_env, monkeypatch: pytest.MonkeyPatch):
    ctx = wave1_env["ctx"]
    bus = wave1_env["bus"]

    cold_sid = "sess_w12_cold_zero_db"
    # Cold Turn 1 marks known-cold with zero DB created
    assert ctx.hooks["pre_llm_call"](session_id=cold_sid, platform="desktop", user_message="Explain Python generators") is None

    connect_calls: list[tuple[Any, dict[str, Any]]] = []
    orig_connect = bus.connect

    def _spy_connect(*a: Any, **kw: Any):
        connect_calls.append((a, kw))
        return orig_connect(*a, **kw)

    monkeypatch.setattr(bus, "connect", _spy_connect)

    # 20 cold tool calls (pre + post across read_file, patch, search_files, terminal)
    for i in range(5):
        for tool_name, args in (
            ("read_file", {"path": f"src/mod_{i}.py"}),
            ("search_files", {"pattern": "def main"}),
            ("patch", {"path": f"src/mod_{i}.py", "old_string": "x", "new_string": "y"}),
            ("terminal", {"command": "pytest tests/ -q"}),
        ):
            tcid = f"cold_tc_{i}_{tool_name}"
            assert ctx.hooks["pre_tool_call"](tool_name=tool_name, args=args, session_id=cold_sid, tool_call_id=tcid) is None
            ctx.hooks["post_tool_call"](tool_name=tool_name, args=args, result="ok", session_id=cold_sid, tool_call_id=tcid)

    # 5 cold API calls (pre_api_request + post_api_request + api_request_error)
    for i in range(4):
        ctx.hooks["pre_api_request"](session_id=cold_sid)
        ctx.hooks["post_api_request"](
            session_id=cold_sid,
            model="gpt-5",
            usage={"input_tokens": 500, "output_tokens": 120, "cost_usd": 0.02},
        )
    ctx.hooks["pre_api_request"](session_id=cold_sid)
    ctx.hooks["api_request_error"](session_id=cold_sid, model="gpt-5", status_code=429, reason="rate_limit")

    assert connect_calls == [], f"Cold session opened SQLite unexpectedly ({len(connect_calls)} times): {connect_calls}"


def test_w12_coalesced_budget_flusher_pooled_conn_and_freeze_100(wave1_env, monkeypatch: pytest.MonkeyPatch):
    ctx = wave1_env["ctx"]
    bus = wave1_env["bus"]
    tools = wave1_env["tools"]
    rs = wave1_env["rs"]

    owner = "sess_w12_bud_owner"
    worker = "sess_w12_bud_worker"
    sc_id = "sw-w12-budget"

    ctx.hooks["pre_llm_call"](session_id=owner, platform="desktop", user_message="/swarm budget coalescing test")
    opened = json.loads(tools.hive_scope({"action": "open", "scope_id": sc_id, "goal": "Budget test"}, session_id=owner))
    assert opened["ok"] is True

    dbp = bus.db_path_for_owner(owner)
    conn = bus.connect(dbp)
    try:
        bus.roster_upsert(conn, sc_id, worker, role_name="coder", role_profile="coder", parent_session=owner, state="active")
        bus.record_usage_and_check_budget(
            conn,
            sc_id,
            limits={"max_cost_usd": 5.0, "max_uncached_tokens": 20000},
        )
        conn.commit()
    finally:
        pass

    # Verify pooled hook connection returns must_close=False and reuses thread-local conn
    hc1, mc1 = rs._open_hook_conn(worker, scope_id=sc_id)
    hc2, mc2 = rs._open_hook_conn(worker, scope_id=sc_id)
    assert hc1 is not None and mc1 is False
    assert hc2 is hc1 and mc2 is False

    # Seed coords so active swarm path is warm
    rs._session_coords_set(worker, sc_id, sc_id)
    rs._record_session_role_profile(worker, "coder")
    rs.clear_scope_usage_buffer(sc_id)

    # Count every actual BEGIN IMMEDIATE SQL statement on conn (not nested SAVEPOINTs)
    begin_imm_sqls: list[str] = []
    conn.set_trace_callback(lambda sql: begin_imm_sqls.append(sql) if "BEGIN IMMEDIATE" in str(sql).upper() else None)

    try:
        # 1. 10 read_file calls inside active swarm MUST trigger ZERO inline BEGIN IMMEDIATE writes!
        for i in range(10):
            tcid = f"rf_{i}"
            pre_res = ctx.hooks["pre_tool_call"](
                tool_name="read_file",
                args={"path": f"src/app_{i}.py"},
                session_id=worker,
                tool_call_id=tcid,
            )
            assert pre_res is None
            ctx.hooks["post_tool_call"](
                tool_name="read_file",
                args={"path": f"src/app_{i}.py"},
                result="file contents",
                session_id=worker,
                tool_call_id=tcid,
            )

        assert len(begin_imm_sqls) == 0, f"Expected 0 inline BEGIN IMMEDIATE writes on 10 read_file calls, got {len(begin_imm_sqls)}"
        buf_snap = rs._SCOPE_USAGE_BUFFER.snapshot_for(sc_id)
        assert buf_snap is not None
        assert len(buf_snap["spans"]) == 10

        # 2. post_api_request buffers real cost_usd and uncached_tokens without immediate write (<80%, <1.0s)
        ctx.hooks["pre_api_request"](session_id=worker)
        ctx.hooks["post_api_request"](
            session_id=worker,
            model="gpt-5",
            usage={"input_tokens": 1200, "output_tokens": 300, "cache_read_tokens": 200, "cost_usd": 1.25},
        )
        assert len(begin_imm_sqls) == 0, "Sub-threshold API usage within 1.0s window should coalesce in RAM"

        # 3. force=True flushes ALL buffered deltas + 11 spans in ONE batched BEGIN IMMEDIATE transaction!
        flushed = rs.flush_scope_usage_buffer(sc_id, session_id=worker, force=True)
        assert isinstance(flushed, dict) and flushed.get("ok") is True
        assert len(begin_imm_sqls) == 1, f"Expected 1 batched BEGIN IMMEDIATE transaction, got {len(begin_imm_sqls)}"
        assert flushed["usage"]["cost_usd"] == pytest.approx(1.25, rel=1e-4)
        assert flushed["usage"]["uncached_tokens"] == 1300
        span_rows = conn.execute("SELECT event_type FROM events WHERE scope_id=? AND event_type LIKE 'span.%'", (sc_id,)).fetchall()
        assert len(span_rows) == 11  # 10 tool_execution + 1 llm_execution

        # 4. subagent_stop flushes pending post_api_request deltas cleanly
        begin_imm_sqls.clear()
        ctx.hooks["post_api_request"](
            session_id=worker,
            model="gpt-5",
            usage={"input_tokens": 600, "output_tokens": 100, "cache_read_tokens": 100, "cost_usd": 0.75},
        )
        assert len(begin_imm_sqls) == 0
        ctx.hooks["subagent_stop"](parent_session_id=owner, child_session_id=worker, child_role="coder", child_status="completed")
        bud_after_stop = bus.record_usage_and_check_budget(conn, sc_id)
        assert bud_after_stop["usage"]["cost_usd"] == pytest.approx(2.0, rel=1e-4)
        assert bud_after_stop["usage"]["uncached_tokens"] == 1900

        # 5. 1.0s coalescing window auto-flushes once >= 1.0s elapses
        begin_imm_sqls.clear()
        ctx.hooks["post_api_request"](
            session_id=worker,
            model="gpt-5",
            usage={"input_tokens": 400, "output_tokens": 100, "cost_usd": 0.50},
        )
        assert len(begin_imm_sqls) == 0
        with rs._SCOPE_USAGE_BUFFER._lock:
            for b in rs._SCOPE_USAGE_BUFFER._buckets.values():
                b["last_flush_ts"] = time.monotonic() - 1.5
        ctx.hooks["post_api_request"](
            session_id=worker,
            model="gpt-5",
            usage={"input_tokens": 200, "output_tokens": 100, "cost_usd": 0.25},
        )
        assert len(begin_imm_sqls) == 1
        bud_after_win = bus.record_usage_and_check_budget(conn, sc_id)
        assert bud_after_win["usage"]["cost_usd"] == pytest.approx(2.75, rel=1e-4)
        assert bud_after_win["usage"]["uncached_tokens"] == 2700

        # 6. Crossing 100% cap flushes immediately, marks frozen, and blocks subsequent tool calls cleanly
        ctx.hooks["post_api_request"](
            session_id=worker,
            model="gpt-5",
            usage={"input_tokens": 500, "output_tokens": 100, "cost_usd": 2.50},
        )
        assert rs._get_scope_budget_frozen(sc_id) != ""
        blocked = ctx.hooks["pre_tool_call"](
            tool_name="read_file",
            args={"path": "src/blocked.py"},
            session_id=worker,
            tool_call_id="after_freeze",
        )
        assert isinstance(blocked, dict) and blocked.get("action") == "block"
        blocked_msg = str(blocked.get("message") or "")
        assert "Primary tools remain unlocked" in blocked_msg and "unfreeze" in blocked_msg, blocked_msg
        # Escalation via hive_post stays unblocked so agent can report freeze
        esc_ok = ctx.hooks["pre_tool_call"](
            tool_name="hive_post",
            args={"to": "coordinator", "message": "Budget cap reached", "decision": True},
            session_id=worker,
            tool_call_id="esc_after_freeze",
        )
        assert esc_ok is None
        # pre_api_request preserves frozen marker
        ctx.hooks["pre_api_request"](session_id=worker)
        assert rs._get_scope_budget_frozen(sc_id) != ""
    finally:
        conn.set_trace_callback(None)


def test_w12_subagent_start_does_not_call_retention_pass(wave1_env, monkeypatch: pytest.MonkeyPatch):
    ctx = wave1_env["ctx"]
    bus = wave1_env["bus"]
    tools = wave1_env["tools"]

    owner = "sess_w12_noret_owner"
    child = "sess_w12_noret_child"
    sc_id = "sw-w12-noret"

    ctx.hooks["pre_llm_call"](session_id=owner, platform="desktop", user_message="/swarm no retention in hook")
    assert json.loads(tools.hive_scope({"action": "open", "scope_id": sc_id, "goal": "No ret"}, session_id=owner))["ok"] is True

    ret_calls: list[Any] = []
    monkeypatch.setattr(bus, "retention_pass", lambda *a, **kw: ret_calls.append((a, kw)), raising=False)

    ctx.hooks["subagent_start"](
        parent_session_id=owner,
        child_session_id=child,
        child_role="coder",
        goal="Work",
    )
    assert ret_calls == [], "retention_pass must NOT run on subagent_start hot path"


def test_w12_durable_aimd_bounces_and_pending_wake_survive_restart(wave1_env, monkeypatch: pytest.MonkeyPatch):
    ctx = wave1_env["ctx"]
    bus = wave1_env["bus"]
    tools = wave1_env["tools"]
    ld = wave1_env["ld"]

    owner = "sess_w12_dur_owner"
    w_a = "sess_w12_dur_a"
    w_b = "sess_w12_dur_b"
    sc_id = "sw-w12-durable"

    ctx.hooks["pre_llm_call"](session_id=owner, platform="desktop", user_message="/swarm durable control state")
    assert json.loads(tools.hive_scope({"action": "open", "scope_id": sc_id, "goal": "Durable"}, session_id=owner))["ok"] is True
    dbp = bus.db_path_for_owner(owner)
    conn = bus.connect(dbp)

    bus.roster_upsert(conn, sc_id, w_a, role_name="coder_a", role_profile="coder", parent_session=owner, state="waiting")
    bus.roster_upsert(conn, sc_id, w_b, role_name="coder_b", role_profile="coder", parent_session=owner, state="waiting")

    # 1. [R-A8] AIMD 429 cooldown is ephemeral in-RAM (never persists a stale cross-run global:aimd row)
    with ld._AIMD_LOCK:
        ld._AIMD_STATE.update({"limit": 0, "cooldown_until": 0.0, "consecutive_429": 0, "consecutive_ok": 0})
    st429 = ld.note_rate_limit_backoff(ctx, retry_after_s=15.0, conn=conn)
    assert st429["limit"] > 0 and st429["consecutive_429"] == 1

    # Simulate process restart: wipe RAM AIMD state & hydration cache; global:aimd must NOT reload.
    with ld._AIMD_LOCK:
        ld._AIMD_STATE.update({"limit": 0, "cooldown_until": 0.0, "consecutive_429": 0, "consecutive_ok": 0})
    ld._AIMD_HYDRATED_DBS.clear()
    assert ld._aimd_cooldown_remaining_s() == 0.0

    reloaded = ld.hydrate_aimd_state(conn)
    assert reloaded["limit"] == 0
    assert reloaded["consecutive_429"] == 0
    assert ld._aimd_cooldown_remaining_s() == 0.0

    # 2. Pair bounces (>=2) persist per scope and trip breaker after simulated restart
    scope_row = bus.scope_get(conn, sc_id)
    ctx._cfg["max_pair_bounces"] = 2
    with ld._PAIR_BOUNCE_LOCK:
        ld._PAIR_BOUNCES.clear()
        ld._PAIR_BOUNCE_HYDRATED_SCOPES.clear()
    assert ld._record_and_check_breaker(sc_id, w_a, w_b, {"wake_count": 0}, scope_row, conn=conn, ctx=ctx)[0] is True
    assert ld._record_and_check_breaker(sc_id, w_a, w_b, {"wake_count": 0}, scope_row, conn=conn, ctx=ctx)[0] is True

    # Simulate restart: wipe RAM _PAIR_BOUNCES & hydration set
    with ld._PAIR_BOUNCE_LOCK:
        ld._PAIR_BOUNCES.clear()
        ld._PAIR_BOUNCE_HYDRATED_SCOPES.clear()
    ok3, reason3 = ld._record_and_check_breaker(sc_id, w_a, w_b, {"wake_count": 0}, scope_row, conn=conn, ctx=ctx)
    assert ok3 is False and "ping-pong" in reason3

    # 3. Cooldown pending_wake persists actual wakeup_text and replay_pending_wakes replays the exact prompt!
    exact_prompt = "EXACT_COOLDOWN_STEER: fix race in oauth_refresh.py line 42"
    conn.execute(
        "UPDATE roster SET state='waiting', wake_count=3, last_turn_end_ts=?, pending_wake=0 "
        "WHERE scope_id=? AND child_session=?",
        (time.time(), sc_id, w_a),
    )
    conn.commit()
    defer_res = ld.wake_teammate(
        sc_id,
        sc_id,
        w_a,
        exact_prompt,
        ctx=ctx,
        conn=conn,
        by_session=owner,
        reason="mention",
    )
    assert defer_res.get("deferred_cooldown") is True
    # Cancel the volatile timer to simulate crash/restart before timer fires
    ld._cancel_cooldown_timer(sc_id, w_a)
    saved_kv = ld._kv_get(conn, sc_id, f"pending_wake:{w_a}")
    assert isinstance(saved_kv, dict) and saved_kv.get("wakeup_text") == exact_prompt

    # Reset AIMD RAM so we also confirm replay_pending_wakes hydrates AIMD
    with ld._AIMD_LOCK:
        ld._AIMD_STATE.update({"limit": 0, "cooldown_until": 0.0, "consecutive_429": 0, "consecutive_ok": 0})
    ld._AIMD_HYDRATED_DBS.clear()

    replayed_prompts: list[str] = []
    orig_wake = ld.wake_teammate

    def _spy_wake(root_id, scope_id, child_session, wakeup_text, **kw):
        replayed_prompts.append(wakeup_text)
        return {"ok": True, "woke": True, "mode": "spy"}

    monkeypatch.setattr(ld, "wake_teammate", _spy_wake)
    replay_out = ld.replay_pending_wakes(conn, sc_id, ctx=ctx)
    monkeypatch.setattr(ld, "wake_teammate", orig_wake)

    assert len(replay_out) == 1
    assert replayed_prompts == [exact_prompt], f"Expected exact prompt replayed, got {replayed_prompts}"
    assert ld._kv_get(conn, sc_id, f"pending_wake:{w_a}") is None, "pending_wake KV entry must be cleared on dispatch"
    assert ld._aimd_cooldown_remaining_s() == 0.0, "R-A8: replay_pending_wakes must not hydrate stale global:aimd cooldown"


def test_w12_event_driven_wait_idle_queries_and_fast_signal_wake(wave1_env):
    bus = wave1_env["bus"]
    ld = wave1_env["ld"]
    eh = wave1_env["eh"]
    tmp_path = wave1_env["tmp_path"]

    dbp = str(tmp_path / "wait_perf.db")
    conn = bus.connect(dbp)
    sc_id = "sw-w12-wait"
    bus.scope_open(conn, root_swarm_id=sc_id, owner_session="coord_w", tier="A", vision_anchor="Wait perf", scope_id=sc_id)
    bus.roster_upsert(conn, sc_id, "worker_w", role_name="worker_w", role_profile="coder", parent_session="coord_w", state="active")
    st_id = bus.step_create(conn, sc_id, name="build", role_profile="coder")
    bus.step_claim_cas(conn, sc_id, "worker_w", role_name="worker_w", step_id=st_id)

    # 1. Across a 1.0s idle wait, execute <= 3 SQLite queries instead of polling every 350ms
    queries: list[str] = []
    conn.set_trace_callback(lambda sql: queries.append(sql))
    try:
        t0 = time.monotonic()
        idle_res = ld.wake_member(None, conn, sc_id, "*", "wait", timeout_s=1)
        elapsed_idle = time.monotonic() - t0
    finally:
        conn.set_trace_callback(None)

    assert idle_res["ok"] is True
    assert idle_res["timed_out"] is True
    assert elapsed_idle >= 0.85
    assert len(queries) <= 3, f"Expected <= 3 SQLite queries across 1.0s idle wait, got {len(queries)}: {queries}"

    # 2. Wakes immediately (<100ms) on signal_board_event()
    signal_ts = [0.0]

    def _finish_and_signal() -> None:
        time.sleep(0.15)
        c2 = bus.connect(dbp, pooled=False)
        try:
            bus.step_submit(c2, sc_id, st_id, "worker_w", "done", summary="finished fast")
            signal_ts[0] = time.monotonic()
            ld.signal_board_event()
        finally:
            c2.close()

    th = threading.Thread(target=_finish_and_signal, daemon=True)
    th.start()
    fast_res = ld.wake_member(None, conn, sc_id, "*", "wait", timeout_s=5)
    wake_done_ts = time.monotonic()
    th.join(timeout=3)

    assert fast_res["ok"] is True
    assert fast_res["timed_out"] is False
    assert signal_ts[0] > 0.0
    latency_ms = (wake_done_ts - signal_ts[0]) * 1000.0
    assert latency_ms < 100.0, f"Expected <100ms wake latency on signal_board_event(), got {latency_ms:.1f}ms"

    # 3. Also wakes immediately (<100ms) on EVENT_HUB.publish(...)
    st2 = bus.step_create(conn, sc_id, name="verify", role_profile="verifier")
    bus.step_claim_cas(conn, sc_id, "worker_w", role_name="worker_w", step_id=st2)
    pub_ts = [0.0]

    def _post_and_publish() -> None:
        time.sleep(0.15)
        c3 = bus.connect(dbp, pooled=False)
        try:
            bus.post_msg(c3, sc_id, "worker_w", "worker_w", "info", "Update via EventHub")
            pub_ts[0] = time.monotonic()
            eh.EVENT_HUB.publish("message.post", root_swarm_id=sc_id, scope_id=sc_id)
        finally:
            c3.close()

    th2 = threading.Thread(target=_post_and_publish, daemon=True)
    th2.start()
    hub_res = ld.wake_member(None, conn, sc_id, "*", "wait", timeout_s=5)
    hub_done_ts = time.monotonic()
    th2.join(timeout=3)

    assert hub_res["ok"] is True
    assert hub_res["timed_out"] is False
    assert (hub_done_ts - pub_ts[0]) * 1000.0 < 100.0


def test_w12_parked_worker_ram_hygiene_releases_history(wave1_env, monkeypatch: pytest.MonkeyPatch):
    bus = wave1_env["bus"]
    ld = wave1_env["ld"]
    ctx = wave1_env["ctx"]
    tmp_path = wave1_env["tmp_path"]

    dbp = str(tmp_path / "ram_hygiene.db")
    conn = bus.connect(dbp)
    sc_id = "sw-w12-ram"
    cs = "sess_w12_ram_worker"
    bus.scope_open(conn, root_swarm_id=sc_id, owner_session="owner_ram", tier="A", vision_anchor="RAM", scope_id=sc_id)
    bus.roster_upsert(conn, sc_id, cs, role_name="coder", role_profile="coder", parent_session="owner_ram", state="active")

    class _FakeChild:
        def __init__(self) -> None:
            self.session_id = cs
            self._delegate_continue_history = [{"role": "user", "content": "x" * 2048} for _ in range(10)]

    class _FakeParent:
        _delegate_depth = 0
        persistence = object()

    fake_child = _FakeChild()
    fake_parent = _FakeParent()
    done_ev = threading.Event()
    saw_history_during_run = [0]

    def _fake_lifecycle(_idx, _text, ch, _parent):
        saw_history_during_run[0] = len(ch._delegate_continue_history or [])
        done_ev.set()

    monkeypatch.setattr(
        ld,
        "_lazy_hermes_attr",
        lambda mod, attr: _fake_lifecycle if attr == "_run_child_lifecycle" else None,
    )
    monkeypatch.setattr(ld, "_is_real_ai_agent", lambda obj: obj is fake_parent)

    res = ld._submit_persistent_child_turn(
        root_swarm_id=sc_id,
        scope_id=sc_id,
        canon_sid=cs,
        subagent_id="sa-ram-1",
        wakeup_text="Run turn",
        child=fake_child,
        parent_agent=fake_parent,
        allow_stand_in=False,
        ctx=ctx,
        db_path=dbp,
    )
    assert res["ok"] is True
    assert done_ev.wait(timeout=5.0)
    # Wait briefly for finally block cleanup
    deadline = time.monotonic() + 2.0
    while (sc_id, cs) in ld._ACTIVE_RUNNERS and time.monotonic() < deadline:
        time.sleep(0.01)

    assert saw_history_during_run[0] == 10
    assert fake_child._delegate_continue_history is None, "Parked worker must release _delegate_continue_history"
    assert (sc_id, cs) not in ld._ACTIVE_RUNNERS


def test_w12_infer_hive_tool_routes_legacy_shapes_to_modern_tools(wave1_env):
    hooks = wave1_env["hooks"]
    rs = wave1_env["rs"]

    # Claim shapes -> hive_task (never legacy hive_claim)
    assert hooks._infer_hive_tool_from_args({"action": "claim", "items": ["src/a.py"]}) == "hive_task"
    assert hooks._infer_hive_tool_from_args({"items": ["src/a.py"], "ttl_seconds": 120}) == "hive_task"

    # Escalate shapes -> hive_post (never legacy hive_escalate)
    assert hooks._infer_hive_tool_from_args({"question": "Which DB?", "tried": "Checked schema"}) == "hive_post"
    assert hooks._infer_hive_tool_from_args({"action": "resolve", "message_id": 9, "answer": "Use SQLite"}) == "hive_post"

    # Wake shapes -> hive_post (never legacy hive_wake)
    assert hooks._infer_hive_tool_from_args({"action": "wake", "target": "@coder"}) == "hive_post"
    assert hooks._infer_hive_tool_from_args({"action": "steer", "target": "@coder", "message": "Switch plan"}) == "hive_post"
    assert hooks._infer_hive_tool_from_args({"action": "wait", "target": "*"}) == "hive_post"

    # Envelope repair normalizes legacy claim-items to hive_task(action="lease") and escalate to hive_post(decision=True)
    sid = "sess_w12_repair"
    rs._session_coords_set(sid, "sw-w12-rep", "sw-w12-rep")
    rep_claim = hooks._maybe_repair_tool_call_envelope(
        {"calls": [{"arguments": {"action": "claim", "items": ["src/x.py"]}}]},
        session_id=sid,
    )
    assert isinstance(rep_claim, dict)
    assert rep_claim["calls"][0]["name"] == "hive_task"
    assert rep_claim["calls"][0]["arguments"]["action"] == "lease"
    assert rep_claim["calls"][0]["arguments"]["paths"] == ["src/x.py"]

    rep_esc = hooks._maybe_repair_tool_call_envelope(
        {"calls": [{"arguments": {"question": "Deploy now?", "tried": "Ran smoke tests"}}]},
        session_id=sid,
    )
    assert isinstance(rep_esc, dict)
    assert rep_esc["calls"][0]["name"] == "hive_post"
    assert rep_esc["calls"][0]["arguments"]["decision"] is True
    assert "Deploy now?" in rep_esc["calls"][0]["arguments"]["message"]
