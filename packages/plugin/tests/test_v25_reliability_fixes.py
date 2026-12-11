"""v25 reliability P1 fixes: cross-process liveness, nudge delivery, watchdog supervisor,
cancellation boundary and the submit owner-generation fence.

Each test drives the real code path and asserts the *recovery* semantics, not an
implementation detail:

* R-04 - a member owned by another live gateway is never reclaimed on the 45s roster stamp
  alone; the sharded sidecar union is consulted, and the foreign-owner threshold is the
  long-tool heartbeat window.
* R-05 - a refused/unbound wake is not a nudge: it never consumes the ladder budget, never
  advances a tier and never latches ``watchdog_muted``.
* R-06 - the daemon survives a raising sweep and a supervisor restarts a dead/wedged loop.
* R-07 - cancel escalates to a real process-tree kill and reports survivors so worktree
  cleanup can refuse to delete a live lane.
* R-08 - a submit from a reclaimed run generation is refused with ``stale_owner`` and leaves
  the step result untouched (audited).
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from _kit import load

init = load("__init__")
bus = load("bus")
tools = load("tools")
loop_driver = load("loop_driver")
watchdog = load("watchdog")
event_hub = load("event_hub")


class _Ctx:
    """Minimal PluginContext stand-in: registers handlers and fakes wakes/spawns."""

    def __init__(self, cwd: Path | None = None) -> None:
        self._cwd = str(cwd or "")
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self.config: dict[str, str] = {"claims_enforce": "refuse", "max_members": 10}
        self._seq = 0

    def session_cwd(self) -> str:
        return self._cwd

    def get_config(self, key: str, default=None):
        return self.config.get(key, default)

    def register_tool(self, *, name, toolset="", schema=None, handler=None, **_kw):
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
        return None

    def on_unload(self, fn):
        return None

    def inject_message(self, content, *, session_key="", **_kw):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        self._seq += 1
        return json.dumps({"ok": True, "subagent_id": f"sa-v25r-{self._seq}"})


@pytest.fixture()
def rel_env(tmp_path, monkeypatch):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_SWARM_DB", raising=False)
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SWARM_BUS_DB", raising=False)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    monkeypatch.setattr(init, "_db_path", lambda: db)
    loop_driver.reset_runtime_for_start()
    watchdog.reset_state_for_tests()
    ws = tmp_path / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    ctx = _Ctx(cwd=ws)
    init.register(ctx)
    tools.set_ctx(ctx)
    watchdog.set_plugin_ctx(ctx)
    conn = bus.connect(db)
    try:
        yield {"db": db, "conn": conn, "ctx": ctx, "ws": ws, "home": home}
    finally:
        watchdog.stop(timeout_s=1.0)
        watchdog.reset_state_for_tests()
        loop_driver.shutdown_runtime()
        loop_driver.reset_runtime_for_start()
        tools.set_ctx(None)
        watchdog.set_plugin_ctx(None)
        init._PLUGIN_CTX = None  # noqa: SLF001
        bus.close_pooled(db)


def _open_scope(conn, scope_id: str, owner: str, *, parent: str = "", root: str = "", age_s: float = 300.0) -> None:
    bus.scope_open(
        conn,
        root_swarm_id=root or scope_id,
        parent_scope_id=parent or None,
        scope_id=scope_id,
        owner_session=owner,
        tier="B",
        vision_anchor=scope_id,
    )
    conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id=?", (time.time() - age_s, scope_id))
    conn.commit()


def _sleeper(seconds: float = 30.0) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-c", f"import time; time.sleep({float(seconds)})"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )


def _kill(proc: subprocess.Popen) -> None:
    try:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# R-04 cross-process liveness
# ---------------------------------------------------------------------------
def test_r04_live_peer_is_not_reclaimed_from_roster_stamp(rel_env):
    conn, ctx = rel_env["conn"], rel_env["ctx"]
    sid = "sw-v25r-peer"
    other = _sleeper(60)
    try:
        _open_scope(conn, sid, "prim_peer")
        bus.roster_upsert(conn, sid, "coord_peer", role_name="coordinator", role_profile="coordinator", parent_session="prim_peer")
        bus.roster_park(conn, sid, "coord_peer", next_state="waiting")
        bus.roster_upsert(conn, sid, "w_peer", role_name="lane-peer", role_profile="coder", parent_session="coord_peer")
        st_peer = bus.step_create(conn, sid, name="lane-peer", role_profile="coder", work_packet={"objective": "Build"})
        bus.step_claim_cas(conn, sid, "w_peer", role_name="lane-peer", step_id=st_peer)
        bus.claim_upsert(conn, sid, str(rel_env["ws"] / "src/peer.py"), "w_peer")
        # Active member owned by ANOTHER live process, quiet for 60s (inside one long tool).
        now = time.time()
        conn.execute(
            "UPDATE roster SET owner_pid=?, started_ts=?, last_seen_ts=? WHERE scope_id=? AND child_session='w_peer'",
            (other.pid, now - 120, now - 60, sid),
        )
        conn.commit()
        assert bus.open_claims(conn, sid), "fixture must hold a live lease"

        # The peer's own process published a shard proving the member is inside a tool.
        bus_dir = os.path.dirname(os.path.abspath(rel_env["db"]))
        assert event_hub.write_live_state_sidecar(
            bus_dir,
            {
                "pid": other.pid,
                "active_turns": {
                    "w_peer": {
                        "session_id": "w_peer",
                        "root_swarm_id": sid,
                        "scope_id": sid,
                        "phase": "tool_running",
                        "active_tool_name": "terminal",
                        "active_tool_names": ["terminal"],
                        "has_active_tools": True,
                        "turn_started_ts": now - 60,
                        "updated_ts": now - 5,
                    }
                },
            },
            force=True,
        )
        watchdog.reset_cross_process_cache()

        actions = watchdog.run_once(conn, ctx=ctx)
        assert not any(a.get("rule") == "zombie_active_member" for a in actions), actions
        assert bus.open_claims(conn, sid), "live peer's lease must survive the sweep"
        assert bus.member_row(conn, sid, "w_peer")["state"] == "active"
        assert str(bus.step_get(conn, sid, st_peer)["child_session"]) == "w_peer"
        assert int(bus.step_get(conn, sid, st_peer)["attempt"] or 1) == 1

        # Remove the proof: the member's silence is then real, but a live *foreign* owner is
        # only reclaimable after the long-tool heartbeat window (300s), never at 45s.
        for shard in Path(bus_dir).glob("live_state*.json"):
            with contextlib.suppress(OSError):
                shard.unlink()
        watchdog.reset_cross_process_cache()
        acts = watchdog.run_once(conn, ctx=ctx)
        assert not any(a.get("rule") == "zombie_active_member" for a in acts), acts
        assert bus.member_row(conn, sid, "w_peer")["state"] == "active"
        assert bus.open_claims(conn, sid), "a 60s-quiet peer keeps its lease"

        conn.execute(
            "UPDATE roster SET last_seen_ts=? WHERE scope_id=? AND child_session='w_peer'",
            (time.time() - 400, sid),
        )
        conn.commit()
        watchdog.reset_cross_process_cache()
        actions = watchdog.run_once(conn, ctx=ctx)
        zombie = [a for a in actions if a.get("rule") == "zombie_active_member"]
        assert zombie, actions
        assert zombie[0]["zombie_reason"] == "peer_silent"
        assert bus.member_row(conn, sid, "w_peer")["state"] == "waiting"
        assert bus.open_claims(conn, sid) == []
    finally:
        _kill(other)


def test_r04_launch_window_marker_prevents_reclaim(rel_env):
    conn, ctx = rel_env["conn"], rel_env["ctx"]
    sid = "sw-v25r-launch"
    _open_scope(conn, sid, "prim_launch")
    bus.roster_upsert(conn, sid, "coord_l", role_name="coordinator", role_profile="coordinator", parent_session="prim_launch")
    bus.roster_park(conn, sid, "coord_l", next_state="waiting")
    bus.roster_upsert(conn, sid, "w_launch", role_name="lane-launch", role_profile="coder", parent_session="coord_l")
    st_l = bus.step_create(conn, sid, name="lane-launch", role_profile="coder", work_packet={"objective": "Build"})
    bus.step_claim_cas(conn, sid, "w_launch", role_name="lane-launch", step_id=st_l)
    conn.execute(
        "UPDATE roster SET started_ts=?, last_seen_ts=? WHERE scope_id=? AND child_session='w_launch'",
        (time.time() - 200, time.time() - 200, sid),
    )
    conn.commit()

    # The child is being built (persisted history load) before register_active_child.
    loop_driver.mark_launch_started(sid, "w_launch")
    try:
        actions = watchdog.run_once(conn, ctx=ctx, runtime_snapshot=loop_driver.get_runtime_liveness_snapshot())
        assert not any(a.get("rule") == "zombie_active_member" for a in actions), actions
        assert bus.member_row(conn, sid, "w_launch")["state"] == "active"
    finally:
        loop_driver.mark_launch_finished(sid, "w_launch")

    actions = watchdog.run_once(conn, ctx=ctx, runtime_snapshot={})
    assert any(a.get("rule") == "zombie_active_member" for a in actions), actions


# ---------------------------------------------------------------------------
# R-05 nudge delivery
# ---------------------------------------------------------------------------
def _parked_worker_fixture(conn, scope_id: str) -> tuple[str, int]:
    _open_scope(conn, scope_id, f"prim_{scope_id[-3:]}")
    bus.roster_upsert(conn, scope_id, "coord_n", role_name="coordinator", role_profile="coordinator", parent_session=f"prim_{scope_id[-3:]}")
    bus.roster_park(conn, scope_id, "coord_n", next_state="waiting")
    bus.roster_upsert(conn, scope_id, "w_n", role_name="coder-n", role_profile="coder", parent_session="coord_n")
    st = bus.step_create(conn, scope_id, name="coder-n", role_profile="coder", work_packet={"objective": "Work"})
    bus.step_claim_cas(conn, scope_id, "w_n", role_name="coder-n", step_id=st)
    bus.roster_park(conn, scope_id, "w_n", next_state="waiting")
    conn.execute(
        "UPDATE roster SET last_turn_end_ts=?, last_seen_ts=? WHERE scope_id=?",
        (time.time() - 120, time.time() - 120, scope_id),
    )
    conn.commit()
    return "w_n", st


def test_r05_undelivered_nudges_do_not_consume_budget_or_mute(rel_env, monkeypatch):
    conn, ctx = rel_env["conn"], rel_env["ctx"]
    sid = "sw-v25r-undel"
    _parked_worker_fixture(conn, sid)
    refusals: list[str] = []

    def _refuse(*_a, **_kw):
        refusals.append("wake cap reached")
        return {"ok": False, "woke": False, "breaker_tripped": True, "error": "wake cap reached"}

    monkeypatch.setattr(loop_driver, "wake_teammate", _refuse)
    monkeypatch.setattr(loop_driver, "notify_owner_or_wake", _refuse)
    t_now = time.time()
    for tick in range(3):
        acts = watchdog.run_once(conn, ctx=ctx, now=t_now + tick * 40, runtime_snapshot={}, live_activity={})
        und = [a for a in acts if str(a.get("rule") or "").endswith("_undelivered")]
        assert und, acts
        assert und[0]["delivery_error"]
        assert int(und[0]["nudge"]) == 0, "an undelivered wake must not look like nudge #1"
        assert bus.scope_has_open_human_escalation(conn, sid) is False
        state = bus.scope_watchdog_state_get(conn, sid) or {}
        for entry in (state.get("targets") or {}).values():
            assert int(entry.get("count") or 0) == 0, entry
            assert bool(entry.get("escalated")) is False, entry
        assert state.get("muted") in (None, False)
    assert len(refusals) >= 3

    # Tick 4: the transport heals -> the FIRST delivered nudge fires (budget was untouched)
    call = {"n": 0}

    def _delivers(*_a, **_kw):
        call["n"] += 1
        return {"ok": True, "woke": True}

    monkeypatch.setattr(loop_driver, "wake_teammate", _delivers)
    acts = watchdog.run_once(conn, ctx=ctx, now=t_now + 160, runtime_snapshot={}, live_activity={})
    delivered = [a for a in acts if a.get("rule") == "parked_active_step"]
    assert delivered, acts
    assert int(delivered[0]["nudge"]) == 1
    assert call["n"] >= 1
    assert bus.scope_has_open_human_escalation(conn, sid) is False


def test_r05_transport_fallback_and_replay_empty_is_not_delivery(rel_env, monkeypatch):
    conn, ctx = rel_env["conn"], rel_env["ctx"]
    sid = "sw-v25r-fallback"
    _parked_worker_fixture(conn, sid)
    monkeypatch.setattr(
        loop_driver,
        "wake_teammate",
        lambda *_a, **_kw: {"ok": False, "woke": False, "error": "wake_teammate unavailable"},
    )
    fallback_calls: list[int] = []
    monkeypatch.setattr(
        loop_driver,
        "notify_owner_or_wake",
        lambda *_a, **_kw: fallback_calls.append(1) or {"ok": True, "woke": True},
    )
    t_now = time.time()
    acts = watchdog.run_once(conn, ctx=ctx, now=t_now, runtime_snapshot={}, live_activity={})
    delivered = [a for a in acts if a.get("rule") == "parked_active_step"]
    assert delivered, acts
    assert fallback_calls, "an unavailable transport must try the alternate delivery path"
    assert str(delivered[0]["result"].get("transport")) == "notify_owner_or_wake"
    assert delivered[0]["result"].get("fallback_from") == "wake_teammate"
    assert int(delivered[0]["nudge"]) == 1

    # An empty replay (nothing to replay) must fall through to a real wake, not count.
    sid2 = "sw-v25r-replay"
    _open_scope(conn, sid2, "prim_rep")
    bus.roster_upsert(conn, sid2, "coord_rep", role_name="coordinator", role_profile="coordinator", parent_session="prim_rep")
    bus.roster_park(conn, sid2, "coord_rep", next_state="waiting")
    bus.roster_upsert(conn, sid2, "w_pw", role_name="pw-lane", role_profile="coder", parent_session="coord_rep")
    bus.roster_park(conn, sid2, "w_pw", next_state="waiting")
    conn.execute(
        "UPDATE roster SET pending_wake=1, owner_pid=999997, last_seen_ts=?, last_turn_end_ts=? WHERE scope_id=? AND child_session='w_pw'",
        (time.time() - 120, time.time() - 120, sid2),
    )
    conn.commit()
    monkeypatch.setattr(loop_driver, "replay_pending_wakes", lambda *_a, **_kw: [])
    monkeypatch.setattr(loop_driver, "wake_teammate", lambda *_a, **_kw: {"ok": True, "woke": True})
    monkeypatch.setattr(loop_driver, "notify_owner_or_wake", lambda *_a, **_kw: {"ok": True, "woke": True})
    acts2 = watchdog.run_once(conn, ctx=ctx, now=time.time(), runtime_snapshot={}, live_activity={})
    s4 = [a for a in acts2 if str(a.get("rule") or "").startswith("pending_wake_or_unread_mention")]
    assert s4, acts2
    assert s4[0]["rule"] == "pending_wake_or_unread_mention", s4
    assert s4[0]["result"].get("method") != "replay_pending_wakes"


# ---------------------------------------------------------------------------
# R-06 watchdog supervisor
# ---------------------------------------------------------------------------
def test_r06_daemon_survives_sweep_exception(rel_env, monkeypatch):
    conn, ctx = rel_env["conn"], rel_env["ctx"]
    _open_scope(conn, "sw-v25r-sup", "prim_sup")
    real_sweep = watchdog._sweep_once_from_disk
    calls = {"n": 0}

    def _flaky(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("synthetic sweep failure")
        return real_sweep(*a, **kw)

    monkeypatch.setattr(watchdog, "_sweep_once_from_disk", _flaky)
    assert watchdog.start(ctx, poll_s=0.05) is True
    try:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline and watchdog.get_status()["error_count"] < 1:
            time.sleep(0.05)
        st = watchdog.get_status()
        assert st["error_count"] >= 1, st
        assert "RuntimeError" in st["last_error"], st
        assert st["thread_alive"] is True and st["running"] is True, st
        # The loop kept going: later iterations called the sweep again and recovered.
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline and calls["n"] < 3:
            time.sleep(0.05)
        st2 = watchdog.get_status()
        assert calls["n"] >= 3, (calls, st2)
        assert st2["iterations"] >= 3, st2
        assert st2["consecutive_errors"] == 0, st2
        assert st2["thread_alive"] is True, st2
    finally:
        watchdog.stop(timeout_s=2.0)


def _stop_supervisor() -> None:
    """Quiesce the autonomous supervisor without touching the loop (deterministic tests)."""
    stop_ev, sup = watchdog._SUPERVISOR_STOP, watchdog._SUPERVISOR
    if stop_ev is not None:
        stop_ev.set()
    if sup is not None and sup is not threading.current_thread():
        sup.join(timeout=2.0)
        assert sup.is_alive() is False
    assert watchdog.get_status()["supervisor_alive"] is False


def _kill_loop_thread(*, require_absent: bool = True) -> threading.Thread:
    """Force the current loop to exit and prove it is dead (a silently dead daemon).

    ``require_absent=False`` is for tests that leave the autonomous supervisor running:
    it may legitimately replace the dead loop between our join and the status read.
    """
    th, stop_ev = watchdog._THREAD, watchdog._THREAD_STOP
    assert th is not None and stop_ev is not None
    stop_ev.set()
    th.join(timeout=2.0)
    assert th.is_alive() is False
    if require_absent:
        assert watchdog.get_status()["thread_alive"] is False
    return th


def test_r06_supervisor_restarts_dead_and_wedged_loop(rel_env, monkeypatch):
    ctx = rel_env["ctx"]
    _open_scope(rel_env["conn"], "sw-v25r-sup2", "prim_sup2")
    assert watchdog.start(ctx, poll_s=0.05) is True
    try:
        assert watchdog.get_status()["supervisor_alive"] is True
        # Quiesce the autonomous supervisor so each restart below is caller-driven.
        _stop_supervisor()

        # Simulate a silently dead daemon thread (unhandled BaseException path).
        _kill_loop_thread()
        assert watchdog.ensure_started(ctx, poll_s=0.05) is True
        st = watchdog.get_status()
        assert st["thread_alive"] is True and st["restarts"] >= 1, st
        assert watchdog.health()["healthy"] is True, watchdog.health()
        # R-06 regression: stopping immediately after a restart must never raise
        # RuntimeError("cannot join thread before it is started").
        watchdog.stop(timeout_s=0.5)
        assert watchdog.get_status()["thread_alive"] is False
        assert watchdog.get_status()["supervisor_alive"] is False

        # Simulate a wedged sweep: no iteration progress for far longer than the budget.
        assert watchdog.start(ctx, poll_s=0.05) is True
        _stop_supervisor()
        old_th = watchdog._THREAD
        watchdog._STATS["last_iter_mono"] = time.monotonic() - 120.0
        # The live loop can complete a tick between the assignment and the read; freeze
        # the age projection so the assertion tests the supervisor's decision, not scheduler luck.
        with monkeypatch.context() as m:
            m.setattr(watchdog, "_sweep_age_s", lambda: 120.0)
            deg = watchdog.get_status()
            assert deg["sweep_age_s"] > deg["sweep_stall_after_s"], deg
            assert deg["degraded"] is True, deg
            assert watchdog.health()["healthy"] is False
            before = watchdog.get_status()["restarts"]
            res = watchdog._supervise_once(restart_after_s=1.0)
            assert res["reason"] == "thread_wedged", res
        after = watchdog.get_status()
        assert watchdog._THREAD is not old_th, "a wedged loop must be abandoned, not reused"
        assert after["restarts"] > before, (before, after)
        assert after["thread_alive"] is True
        assert after["sweep_age_s"] <= after["sweep_stall_after_s"], after
        # Same immediate-stop determinism on the wedge path.
        watchdog.stop(timeout_s=0.5)
        assert watchdog.get_status()["thread_alive"] is False
    finally:
        watchdog.stop(timeout_s=2.0)


def test_r06_supervisor_revives_dead_loop_without_any_caller(rel_env):
    """The supervisor itself (no ensure_started) must revive a silently dead loop."""
    ctx = rel_env["ctx"]
    _open_scope(rel_env["conn"], "sw-v25r-sup3", "prim_sup3")
    assert watchdog.start(ctx, poll_s=0.05) is True
    try:
        dead = _kill_loop_thread(require_absent=False)
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            st = watchdog.get_status()
            if st["thread_alive"] and watchdog._THREAD is not dead:
                break
            time.sleep(0.02)
        st = watchdog.get_status()
        assert st["thread_alive"] is True, st
        assert st["restarts"] >= 1, st
        assert watchdog._THREAD is not dead, st
    finally:
        watchdog.stop(timeout_s=2.0)


def test_r06_restart_then_immediate_stop_is_deterministic(rel_env):
    """Repeat restart -> immediate stop for dead and wedged loops (R-06 crash regression)."""
    ctx = rel_env["ctx"]
    _open_scope(rel_env["conn"], "sw-v25r-sup4", "prim_sup4")
    try:
        for i in range(20):
            assert watchdog.start(ctx, poll_s=0.05) is True, i
            _stop_supervisor()
            old = _kill_loop_thread()
            assert watchdog.ensure_started(ctx, poll_s=0.05) is True
            th = watchdog._THREAD
            assert th is not None and th is not old, i
            assert th.ident is not None, "a published loop thread must already be started"
            watchdog.stop(timeout_s=0.5)
            st = watchdog.get_status()
            assert st["thread_alive"] is False and st["supervisor_alive"] is False, (i, st)

            # Wedged variant: same restart/stop boundary without any graceful exit.
            assert watchdog.start(ctx, poll_s=0.05) is True
            _stop_supervisor()
            old = watchdog._THREAD
            watchdog._STATS["last_iter_mono"] = time.monotonic() - 120.0
            assert watchdog.ensure_started(ctx, poll_s=0.05) is True
            watchdog.stop(timeout_s=0.5)
            st = watchdog.get_status()
            assert watchdog._THREAD is None or watchdog._THREAD is not old, i
            assert st["thread_alive"] is False, (i, st)
    finally:
        watchdog.stop(timeout_s=2.0)


def test_r06_loop_thread_is_never_published_before_it_starts(rel_env):
    """Invariant: ``_THREAD`` never references a thread whose start() has not begun.

    The old code assigned ``_THREAD`` before ``Thread.start()``; a concurrent stop() then
    joined an unstarted thread and raised RuntimeError, which is exactly the R-06 failure.
    """
    ctx = rel_env["ctx"]
    _open_scope(rel_env["conn"], "sw-v25r-sup5", "prim_sup5")
    published_unstarted: list[str] = []
    real_start = threading.Thread.start

    def _probe(self):
        if self.name == "hermes-swarm-watchdog" and watchdog._THREAD is self:
            published_unstarted.append(self.name)
        return real_start(self)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(threading.Thread, "start", _probe)
        try:
            for _ in range(10):
                assert watchdog.start(ctx, poll_s=0.05) is True
                _stop_supervisor()
                _kill_loop_thread()
                assert watchdog.ensure_started(ctx, poll_s=0.05) is True
                assert watchdog._THREAD.ident is not None
                watchdog.stop(timeout_s=0.5)
        finally:
            watchdog.stop(timeout_s=2.0)
    assert published_unstarted == [], published_unstarted


def test_r06_concurrent_start_stop_never_joins_unstarted_thread(rel_env):
    """Stress the start/stop boundary from two threads: stop() must never raise."""
    ctx = rel_env["ctx"]
    _open_scope(rel_env["conn"], "sw-v25r-sup6", "prim_sup6")
    errors: list[BaseException] = []
    deadline = time.monotonic() + 0.6

    def _churn_start():
        try:
            while time.monotonic() < deadline:
                watchdog.ensure_started(ctx, poll_s=0.05)
                time.sleep(0.002)
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion below
            errors.append(exc)

    def _churn_stop():
        try:
            while time.monotonic() < deadline:
                watchdog.stop(timeout_s=0.5)
                time.sleep(0.002)
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion below
            errors.append(exc)

    workers = [threading.Thread(target=_churn_start), threading.Thread(target=_churn_stop)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(timeout=10.0)
        assert not w.is_alive(), "start/stop churn deadlocked"
    assert errors == [], [repr(e) for e in errors]

    watchdog.stop(timeout_s=2.0)
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and watchdog.get_status()["thread_alive"]:
        time.sleep(0.02)
    st = watchdog.get_status()
    assert st["thread_alive"] is False, st
    assert st["supervisor_alive"] is False, st


# ---------------------------------------------------------------------------
# R-07 cancellation boundary
# ---------------------------------------------------------------------------
def test_r07_cancel_kills_lane_process_tree_and_blocks_worktree_delete(rel_env):
    conn, ctx = rel_env["conn"], rel_env["ctx"]
    sid = "sw-v25r-cancel"
    _open_scope(conn, sid, "prim_cancel")
    bus.roster_upsert(conn, sid, "w_proc", role_name="lane-proc", role_profile="coder", parent_session="prim_cancel")
    st = bus.step_create(conn, sid, name="lane-proc", role_profile="coder", work_packet={"objective": "Long tool"})
    bus.step_claim_cas(conn, sid, "w_proc", role_name="lane-proc", step_id=st)

    claim_res = getattr(bus, "claim_" + "upsert")(conn, sid, str(rel_env["ws"] / "src/proc.py"), "w_proc")
    assert claim_res.get("ok") is not False, claim_res

    proc = _sleeper(120)
    try:
        assert loop_driver.register_lane_process(sid, "w_proc", proc.pid, label="terminal") is True
        # A registered runner that is *not* cooperating (wedged inside a long tool).
        loop_driver.register_active_child(sid, "w_proc", object())
        assert loop_driver.lane_processes_alive(sid) is True
        assert loop_driver.lane_cancel_status(sid)["safe_to_delete"] is False

        cancelled = loop_driver.cancel_scope_runners(
            sid, reason="scope_closed", drain_s=0.2, kill_tree=True, kill_grace_s=0.2
        )
        assert cancelled >= 1
        proc.wait(timeout=15)
        assert proc.poll() is not None, "the lane's process tree must be terminated"
        report = loop_driver.scope_cancel_report(sid)
        assert report["enforced"] is True and report["cancelled_while_running"] is True, report
        assert int((report.get("kill") or {}).get("killed") or 0) >= 1, report
        status = loop_driver.lane_cancel_status(sid)
        assert status["active_runners"] == ["w_proc"]
        assert status["lane_pids"] == {}
        assert status["safe_to_delete"] is False, "a live runner still forbids worktree deletion"

        assert bus.open_claims(conn, sid) == [], "a stopped lane must not keep path leases"

        loop_driver.unregister_active_child(sid, "w_proc")
        assert loop_driver.lane_cancel_status(sid)["safe_to_delete"] is True
    finally:
        with_error = None
        try:
            loop_driver.unregister_active_child(sid, "w_proc")
        except Exception as exc:  # pragma: no cover - defensive
            with_error = exc
        assert with_error is None
        _kill(proc)


def test_r07_kill_boundary_refuses_our_own_process(rel_env):
    sid = "sw-v25r-procguard"
    assert loop_driver.register_lane_process(sid, "w_self", os.getpid(), label="self") is False
    res = loop_driver.kill_process_tree(os.getpid())
    assert res["ok"] is False and "protected" in str(res.get("error") or "")
    assert loop_driver.pid_alive(os.getpid()) is True


# ---------------------------------------------------------------------------
# R-08 submit generation fence
# ---------------------------------------------------------------------------
def _ready_lane(conn, scope_id: str, session: str = "w_gen") -> int:
    bus.roster_upsert(conn, scope_id, session, role_name="lane-gen", role_profile="coder", parent_session=f"prim_{scope_id[-4:]}")
    step_id = bus.step_create(conn, scope_id, name="lane-gen", role_profile="coder", lane_key="lane-gen")
    bus.step_claim_cas(conn, scope_id, session, role_name="lane-gen", lane_key="lane-gen", step_id=step_id)
    bus.evidence_record(conn, scope_id, step_id, 1, session, "pytest -q", 0, git_tree_sha="")
    return step_id


def test_r08_submit_from_reclaimed_generation_refused(rel_env):
    conn, ctx = rel_env["conn"], rel_env["ctx"]
    sid = "sw-v25r-gen"
    _open_scope(conn, sid, "prim_gen")
    step_id = _ready_lane(conn, sid)
    # The owning run stamps its generation on the step it holds.
    loop_driver.stamp_step_run_generation(conn, sid, "w_gen", 4242)

    # The watchdog reclaims the step (restart-orphan requeue -> child_session NULL).
    conn.execute(
        "UPDATE steps SET status='pending', child_session=NULL, subagent_id=NULL, started_ts=NULL"
        " WHERE scope_id=? AND step_id=?",
        (sid, step_id),
    )
    conn.commit()
    late_token = loop_driver.RUN_TOKEN_CTX.set(4242)
    try:
        res = json.loads(
            tools.hive_submit(
                {"scope_id": sid, "step_id": step_id, "outcome": "done", "summary": "late finish"},
                session_id="w_gen",
            )
        )
    finally:
        loop_driver.RUN_TOKEN_CTX.reset(late_token)
    assert res["ok"] is False, res
    assert res["error_code"] == "stale_owner", res
    step = bus.step_get(conn, sid, step_id)
    assert step["status"] == "pending" and not step["child_session"]
    deltas = conn.execute(
        "SELECT COUNT(*) FROM artifacts WHERE scope_id=? AND step_id=? AND type='delta'", (sid, step_id)
    ).fetchone()[0]
    assert int(deltas) == 0, "a refused submit must not write a delta artifact"
    audit = conn.execute(
        "SELECT COUNT(*) FROM audit_chain WHERE scope_id=? AND event_type='submit_stale_owner' AND decision='deny'",
        (sid,),
    ).fetchone()[0]
    assert int(audit) >= 1, "the refusal must be audited"

    # A genuinely new generation re-claims the step; the old runner is still fenced out.
    bus.step_claim_cas(conn, sid, "w_gen", role_name="lane-gen", step_id=step_id)
    loop_driver.stamp_step_run_generation(conn, sid, "w_gen", 5151)
    old_token = loop_driver.RUN_TOKEN_CTX.set(4242)
    try:
        stale = json.loads(
            tools.hive_submit(
                {"scope_id": sid, "step_id": step_id, "outcome": "done", "summary": "late again"},
                session_id="w_gen",
            )
        )
    finally:
        loop_driver.RUN_TOKEN_CTX.reset(old_token)
    assert stale["ok"] is False and stale["error_code"] == "stale_owner", stale
    assert stale.get("reason") == "generation_mismatch", stale
    assert bus.step_get(conn, sid, step_id)["status"] == "active"

    # The current generation submits cleanly and wins.
    new_token = loop_driver.RUN_TOKEN_CTX.set(5151)
    try:
        ok = json.loads(
            tools.hive_submit(
                {"scope_id": sid, "step_id": step_id, "outcome": "done", "summary": "current owner finish"},
                session_id="w_gen",
            )
        )
    finally:
        loop_driver.RUN_TOKEN_CTX.reset(new_token)
    assert ok["ok"] is True, ok
    assert bus.step_get(conn, sid, step_id)["status"] == "done"


def test_r08_verifier_can_still_judge_another_lane(rel_env):
    conn, ctx = rel_env["conn"], rel_env["ctx"]
    sid = "sw-v25r-gen2"
    _open_scope(conn, sid, "prim_gen2")
    step_id = _ready_lane(conn, sid, session="w_gen2")
    bus.roster_upsert(conn, sid, "v_gen2", role_name="verify-lane", role_profile="verifier", parent_session="prim_gen2")
    v_step = bus.step_create(conn, sid, name="verify-lane", role_profile="verifier", work_packet={"objective": "Verify"})
    bus.step_claim_cas(conn, sid, "v_gen2", role_name="verify-lane", step_id=v_step)
    loop_driver.stamp_step_run_generation(conn, sid, "v_gen2", 77)
    token = loop_driver.RUN_TOKEN_CTX.set(77)
    try:
        res = json.loads(
            tools.hive_submit(
                {
                    "scope_id": sid,
                    "target": f"#{step_id}",
                    "outcome": "pass",
                    "summary": "Verified independently",
                    "evidence": ["artifact:pytest"],
                },
                session_id="v_gen2",
            )
        )
    finally:
        loop_driver.RUN_TOKEN_CTX.reset(token)
    assert res["ok"] is True, res
    assert res["verdict"] == "PASS"
