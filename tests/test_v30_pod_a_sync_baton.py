"""Wave 30.1A — synchronous in-tool baton (``hive_scope(action='launch', wait=True)``).

Hermetic, deterministic in-process tests with a fake host ctx and a monkeypatched
``spawn_step`` that runs each lane on a daemon thread and signals completions through
the real ``outer_loop.on_step_completed`` path. Zero LLM calls, zero WSL, zero network.
"""

from __future__ import annotations

import contextlib
import json
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from _kit import PKG, load

bus = load("bus")
tools = load("tools")
init = load("__init__")
loop_driver = load("loop_driver")
outer_loop = load("_runner.outer_loop")
spawn_mod = load("_runner.spawn")
wake_steer = load("_runner.wake_steer")
worktree_handback = load("_runner.worktrees_handback")
watchdog = load("watchdog")
event_hub = load("event_hub")
sync_baton = load("_runner.sync_baton")
scope_mod = load("_tools.scope")

PRIMARY = "primary-owner"


class _FakeCtx:
    def __init__(self, cwd: str = "") -> None:
        self._cwd = cwd
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self.dispatched: list[tuple[str, dict]] = []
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
        self.dispatched.append((name, payload))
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
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    try:
        loop_driver.reset_runtime_for_start()
    except Exception:
        pass
    sync_baton.reset_for_tests()
    wake_steer.reset_resumption_retries_for_tests()
    watchdog.reset_state_for_tests()
    watchdog.reset_idle_exit_notice_for_tests()
    ctx = _FakeCtx(str(project))
    init.register(ctx)
    tools.set_ctx(ctx)
    init._PLUGIN_CTX = ctx
    init.mark_swarm_opt_in(PRIMARY, slash_or_skill=True, user_armed=True)
    conn = bus.connect(db, pooled=False)
    yield SimpleNamespace(
        home=home, db=db, conn=conn, ctx=ctx, project=project, tmp=tmp_path
    )
    sync_baton.reset_for_tests()
    wake_steer.reset_resumption_retries_for_tests()
    watchdog.reset_state_for_tests()
    watchdog.reset_idle_exit_notice_for_tests()
    try:
        loop_driver.shutdown_runtime()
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


def _tool(handler, args: dict, sid: str = PRIMARY) -> dict:
    out = handler(dict(args), session_id=sid)
    assert isinstance(out, str), out
    return json.loads(out)


def _write_brain(env, sid: str) -> None:
    brain = env.project / ".swarm" / "brain"
    (brain / "missions" / sid / "coordinator").mkdir(parents=True, exist_ok=True)
    (brain / "ledger.json").write_text(
        json.dumps([{"id": "M-01", "requirement": "sync baton", "passes": True, "verified_by": "verifier"}]),
        encoding="utf-8",
    )
    (brain / "missions" / sid / "coordinator" / "PLAN.json").write_text(
        json.dumps({"required_items": [{"id": "W-01", "required": True, "done": True}]}),
        encoding="utf-8",
    )


def _launch_args(env, sid: str, *, wait=None, timeout_s=None, **extra) -> dict:
    args: dict = {
        "action": "launch",
        "goal": "Build the synchronized feature end to end",
        "scope_id": sid,
        "project_root": str(env.project),
        "cwd": str(env.project),
        "needs_coordinator": False,
        "topology": "sequential",
        "steps": [
            {
                "name": "maker-1",
                "role": "coder",
                "objective": "Implement impl.py per the spec",
                "paths": ["impl.py"],
                "evidence_cmd": "python -c \"print('ok')\"",
            },
        ],
    }
    if wait is not None:
        args["wait"] = wait
    if timeout_s is not None:
        args["timeout_s"] = timeout_s
    args.update(extra)
    return args


class _BatonSim:
    """Fake spawn_step harness: claims a lane synchronously, runs the turn on a thread."""

    def __init__(self, env, sid: str, *, behavior: str = "normal", delay: float = 0.01) -> None:
        self.env = env
        self.sid = sid
        self.behavior = behavior
        self.delay = delay
        self.stop = threading.Event()
        self.entered = threading.Event()
        self.spawned: list[dict] = []
        self._lock = threading.Lock()
        self.escalation_ts = 0.0
        self.stream_published = 0
        self.completion_results: list[tuple[int, dict]] = []
        self._threads: list[threading.Thread] = []

    # -- spawn_step signature ------------------------------------------------
    def spawn(self, ctx_arg, conn_arg, scope_arg, step_id, **overrides):
        step = bus.step_get(conn_arg, scope_arg, int(step_id)) or {}
        role = str(step.get("role_profile") or "coder")
        lane = str(step.get("lane_key") or step.get("name") or f"step-{step_id}")
        attempt = max(1, int(step.get("attempt") or 1))
        pkt = json.loads(step.get("work_packet_json") or "{}")
        is_verify = str(role).lower() in ("verifier", "judge", "auditor")
        target_attempt = int(pkt.get("verify_of_attempt") or 0) if is_verify else attempt
        with self._lock:
            idx = len(self.spawned) + 1
            sess = f"{lane}-{role}-s{idx}"
        bus.roster_upsert(
            conn_arg,
            scope_arg,
            sess,
            role_name=lane,
            role_profile=role,
            parent_session=PRIMARY,
            state="active",
        )
        claimed = bus.step_claim_cas(
            conn_arg, scope_arg, sess, role_name=lane, lane_key=lane, step_id=int(step_id)
        )
        if claimed is None:
            return {"ok": False, "error": "claim_failed"}
        with self._lock:
            self.spawned.append(
                {
                    "step_id": int(step_id),
                    "role": role,
                    "attempt": attempt,
                    "target_attempt": target_attempt,
                    "session": sess,
                    "ts": time.monotonic(),
                }
            )
        t = threading.Thread(
            target=self._worker,
            args=(scope_arg, int(step_id), sess, role, attempt),
            name=f"baton-sim-{sess}",
            daemon=True,
        )
        with self._lock:
            self._threads.append(t)
        t.start()
        return {"ok": True, "launched": True, "step_id": int(step_id), "child_session": sess}

    # -- fake agent turn -----------------------------------------------------
    def _emit_stream(self, wconn, scope_id: str, sess: str) -> None:
        try:
            event_hub.EVENT_HUB.publish(
                "stream.delta",
                root_swarm_id=scope_id,
                scope_id=scope_id,
                session_id=sess,
                payload={"text": "working", "seq": self.stream_published + 1},
            )
            self.stream_published += 1
        except Exception:
            pass

    def _park_roster(self, wconn, scope_id: str, sess: str) -> None:
        with contextlib.suppress(Exception):
            wconn.execute(
                "UPDATE roster SET state='waiting' WHERE scope_id=? AND child_session=?",
                (scope_id, sess),
            )
            wconn.commit()

    def _complete_coder(self, wconn, scope_id: str, step_id: int, sess: str, attempt: int) -> None:
        step = bus.step_get(wconn, scope_id, step_id) or {}
        cmd = str(step.get("evidence_cmd") or "pytest -q")
        bus.artifact_add(
            wconn,
            scope_id,
            sess,
            f"builder-{step_id}-a{attempt}.diff",
            type_value="delta",
            body="diff --git a/impl.py b/impl.py",
            step_id=step_id,
            attempt=attempt,
        )
        bus.evidence_record(wconn, scope_id, step_id, attempt, sess, cmd, 0, git_tree_sha=f"t{attempt}")
        res = bus.step_submit(
            wconn,
            scope_id,
            step_id,
            sess,
            "done",
            summary=f"maker implemented attempt {attempt}",
            files_changed=["impl.py"],
            git_tree_sha=f"t{attempt}",
        )
        assert res.get("status") in ("done", "waiting"), res

    def _run_verifier(self, wconn, scope_id: str, step_id: int, sess: str) -> None:
        step = bus.step_get(wconn, scope_id, step_id) or {}
        pkt = json.loads(step.get("work_packet_json") or "{}")
        target = int(pkt.get("verify_of_step") or pkt.get("target_step_id") or 0)
        t_attempt = int(pkt.get("verify_of_attempt") or 1)
        # First verifier round FAILs the first maker attempt -> retry; second PASSes.
        if t_attempt <= 1:
            verdict, body = "FAIL", "missing edge-case handling"
            vd = {
                "failed_checks": [{"name": "edge-case", "reason": "not covered"}],
                "falsifier": "edge input crashes impl.py",
            }
        else:
            verdict, body = "PASS", "all obligations verified"
            vd = {"checks": [{"name": "edge-case", "ok": True}]}
        bus.verdict_record(wconn, scope_id, target, t_attempt, sess, verdict, body=body, verdict_data=vd)
        step_attempt = max(1, int(step.get("attempt") or 1))
        cmd = str(
            step.get("evidence_cmd")
            or json.loads(step.get("work_packet_json") or "{}").get("acceptance_cmd")
            or "pytest -q"
        )
        bus.evidence_record(wconn, scope_id, step_id, step_attempt, sess, cmd, 0, git_tree_sha=f"v{t_attempt}")
        res = bus.step_submit(
            wconn, scope_id, step_id, sess, "done", summary=f"{verdict}: {body}"
        )
        assert res.get("status") in ("done", "waiting"), res

    def _worker(self, scope_id: str, step_id: int, sess: str, role: str, attempt: int) -> None:
        wconn = None
        try:
            wconn = bus.connect(self.env.db, pooled=False)
            if self.behavior == "hold":
                self.entered.set()
                self.stop.wait(10.0)
                return
            if self.behavior == "human_escalation":
                self.entered.set()
                self._park_roster(wconn, scope_id, sess)
                with contextlib.suppress(Exception):
                    bus.post_msg(
                        wconn,
                        scope_id,
                        sender_session=sess,
                        sender_name=role,
                        kind="need_decision",
                        body="Need a human decision: choose option A or B before continuing",
                        audience="human",
                    )
                    wconn.commit()
                self.escalation_ts = time.monotonic()
                wake_steer.notify_owner_or_wake(
                    wconn,
                    scope_id,
                    scope_id,
                    "human",
                    "human decision needed",
                    ctx=self.env.ctx,
                    audience="human",
                )
                return
            # normal simulation
            if self.stop.wait(self.delay):
                return
            self._emit_stream(wconn, scope_id, sess)
            if str(role).lower() in ("verifier", "judge", "auditor"):
                self._run_verifier(wconn, scope_id, step_id, sess)
            else:
                self._complete_coder(wconn, scope_id, step_id, sess, attempt)
            self._emit_stream(wconn, scope_id, sess)
            self._park_roster(wconn, scope_id, sess)
            comp_res = outer_loop.on_step_completed(self.env.ctx, wconn, scope_id, step_id)
            with self._lock:
                self.completion_results.append((int(step_id), comp_res if isinstance(comp_res, dict) else {}))
        except Exception as exc:  # pragma: no cover - surfaced by assertions
            self.worker_error = repr(exc)
        finally:
            if wconn is not None:
                with contextlib.suppress(Exception):
                    wconn.close()

    def install(self, monkeypatch) -> None:
        monkeypatch.setattr(outer_loop, "spawn_step", self.spawn)
        monkeypatch.setattr(spawn_mod, "spawn_step", self.spawn)

    def stop_all(self) -> None:
        self.stop.set()
        for t in list(self._threads):
            t.join(timeout=2.0)


def _fake_integrate_factory():
    calls: list[str] = []

    def fake_integrate(conn_arg, scope_arg, *, bus_root="", project_root=""):
        calls.append(str(scope_arg))
        return {"ok": True, "applied": True, "apply_method": "test_spy", "landed_count": 1}

    return fake_integrate, calls


# --------------------------------------------------------------------------- #
# 1. 3-stage Maker -> Verifier FAIL -> Maker Retry -> Verifier PASS -> Close
#    completes inside ONE hive_scope(launch, wait=True) call, with live streaming.
# --------------------------------------------------------------------------- #


def test_sync_launch_one_call_maker_fail_retry_pass_close_with_live_streaming(env, monkeypatch):
    sid = "sw-v30-sync"
    _write_brain(env, sid)
    fake_integrate, integrate_calls = _fake_integrate_factory()
    monkeypatch.setattr(worktree_handback, "integrate_scope_worktrees", fake_integrate)
    sim = _BatonSim(env, sid, behavior="normal", delay=0.02)
    sim.install(monkeypatch)

    # Live EVENT_HUB subscription: prove token deltas stream while the tool call is blocked.
    sub_id, stream_ev = event_hub.EVENT_HUB.subscribe_sync(sid, event_types={"stream.delta"})
    watcher_seen = {"before_return": False, "ts": 0.0}
    launched = {"done": False}

    def _watch():
        if stream_ev.wait(5.0):
            watcher_seen["ts"] = time.monotonic()
            watcher_seen["before_return"] = not launched["done"]

    watch_thread = threading.Thread(target=_watch, daemon=True)
    watch_thread.start()
    status_calls = {"n": 0, "actions": []}
    orig_body = scope_mod._hive_scope_body

    def _spy_body(tctx, action, **kw):
        status_calls["actions"].append(str(action))
        if str(action) == "status":
            status_calls["n"] += 1
        return orig_body(tctx, action, **kw)

    monkeypatch.setattr(scope_mod, "_hive_scope_body", _spy_body)

    # launch wait omitted -> default wait=True is exercised.
    t0 = time.monotonic()
    result = _tool(tools.hive_scope, _launch_args(env, sid))
    elapsed = time.monotonic() - t0
    launched["done"] = True
    event_hub.EVENT_HUB.unsubscribe_sync(sub_id)
    watch_thread.join(timeout=1.0)

    for _th in list(sim._threads):
        _th.join(timeout=1.0)
    assert result.get("ok") is True, json.dumps(
        {"result": {k: result.get(k) for k in ("ok", "status", "error", "blocked_steps", "verified")},
         "acts": [(a, r.get("action"), r.get("error"), r.get("close")) for a, r in sim.completion_results]},
        default=str,
    )[:4000]
    assert result.get("status") == "closed", result
    assert result.get("scope_id") == sid
    assert result.get("verified") is True
    assert result.get("action") == "launch"
    assert result.get("completion_receipt"), result
    assert result["completion_receipt"].get("verified") is True
    assert "changed_files" in result and "check_summary" in result and "diff_stat" in result
    assert "impl.py" in (result.get("changed_files") or [])
    assert result["check_summary"].get("total", 0) >= 1
    gap = float(result.get("resumption_idle_gap_s", 1.0))
    assert gap < 0.2, result
    assert result.get("sync_wait", {}).get("mode") == "in_tool"
    assert result.get("sync_wait", {}).get("resumption_idle_gap_s") == 0.0

    # Maker, verifier FAIL round, maker retry, verifier PASS round.
    roles = [s["role"] for s in sim.spawned]
    assert roles == ["coder", "verifier", "coder", "verifier"], sim.spawned
    attempts = [
        (s["role"], s["target_attempt"] if s["role"] == "verifier" else s["attempt"])
        for s in sim.spawned
    ]
    assert attempts == [("coder", 1), ("verifier", 1), ("coder", 2), ("verifier", 2)], attempts
    assert integrate_calls == [sid]
    # Scope reached verified close; no duplicate Primary wake turn during an in-tool wait.
    scope_after = bus.scope_get(env.conn, sid) or {}
    assert scope_after.get("state") == "closed" and scope_after.get("closed_ts")
    assert env.ctx.injected == [], f"unexpected duplicate Primary wake: {env.ctx.injected}"

    # Streaming stayed alive while blocked and the tool made zero status polls.
    assert sim.stream_published >= 2 and stream_ev.is_set()
    assert watcher_seen["before_return"] is True, watcher_seen
    assert status_calls["n"] == 0, status_calls
    assert status_calls["actions"] == ["launch"], status_calls
    # Fast deterministic wall time (no LLM turns, no idle sleeps).
    assert elapsed < 5.0, elapsed
    sim.stop_all()


# --------------------------------------------------------------------------- #
# 2. Instant wake on needs_you (human escalation) — no active lanes can progress
# --------------------------------------------------------------------------- #


def test_sync_launch_returns_awaiting_human_instantly_on_needs_you(env, monkeypatch):
    sid = "sw-v30-human"
    _write_brain(env, sid)
    sim = _BatonSim(env, sid, behavior="human_escalation")
    sim.install(monkeypatch)

    t0 = time.monotonic()
    result = _tool(tools.hive_scope, _launch_args(env, sid))
    returned = time.monotonic()
    assert result.get("ok") is True, json.dumps(result, default=str)[:4000]
    assert result.get("status") == "awaiting_human", result
    assert result.get("scope_id") == sid
    assert result.get("needs_you"), result
    assert any(item.get("kind") == "escalation" for item in result["needs_you"])
    assert "resume" in str(result.get("next") or "") and "wait=True" in str(result.get("next") or "")
    assert sim.escalation_ts > 0
    wake_latency = returned - sim.escalation_ts
    assert wake_latency < 0.5, f"needs_you wake took {wake_latency:.3f}s"
    # The scope stays open with the human ask recorded.
    scope_now = bus.scope_get(env.conn, sid) or {}
    assert scope_now.get("state") == "open"
    sim.stop_all()


# --------------------------------------------------------------------------- #
# 3. /swarm pause (scope suspend) and /swarm wrap park cleanly within < 2s
# --------------------------------------------------------------------------- #


def _run_blocked_launch_in_thread(env, sid: str, sim: _BatonSim, box: dict) -> threading.Thread:
    def _runner():
        try:
            box["result"] = _tool(tools.hive_scope, _launch_args(env, sid))
        except Exception as exc:  # pragma: no cover
            box["error"] = repr(exc)
        finally:
            box["returned"] = time.monotonic()

    t = threading.Thread(target=_runner, name="launch-wait-thread", daemon=True)
    t.start()
    assert sim.entered.wait(5.0), "fake worker never started"
    # The blocked sync wait registers right after launch dispatch; wait until it is in flight.
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and not sync_baton.sync_wait_active(sid):
        time.sleep(0.005)
    assert sync_baton.sync_wait_active(sid), "launch did not enter the sync wait"
    box["launch_thread"] = t
    return t


def test_sync_launch_pause_via_scope_suspend_returns_within_2s(env, monkeypatch):
    sid = "sw-v30-pause"
    _write_brain(env, sid)
    sim = _BatonSim(env, sid, behavior="hold")
    sim.install(monkeypatch)
    box: dict = {}
    t = _run_blocked_launch_in_thread(env, sid, sim, box)

    t_signal = time.monotonic()
    paused = _tool(
        tools.hive_scope,
        {"action": "suspend", "scope_id": sid, "reason": "user /swarm pause"},
        sid=PRIMARY,
    )
    assert paused.get("ok") is True, paused
    assert paused.get("suspended") is True
    t.join(timeout=5.0)
    assert not t.is_alive(), "launch(wait=True) did not return after /swarm pause"
    assert box.get("error") is None, box
    result = box.get("result") or {}
    assert result.get("status") == "paused", result
    assert result.get("reason") == "pause"
    assert result.get("suspended") is True
    latency = float(box.get("returned") or 0.0) - t_signal
    assert latency < 2.0, f"pause wake took {latency:.3f}s"
    sim.stop_all()


def test_sync_launch_wrap_signal_returns_within_2s(env, monkeypatch):
    sid = "sw-v30-wrap"
    _write_brain(env, sid)
    sim = _BatonSim(env, sid, behavior="hold")
    sim.install(monkeypatch)
    box: dict = {}
    t = _run_blocked_launch_in_thread(env, sid, sim, box)

    t_signal = time.monotonic()
    # The documented one-line call site for /swarm wrap (messaging.py) is this signal:
    assert sync_baton.notify_scope_state_changed(sid, reason="wrap") >= 1
    t.join(timeout=5.0)
    assert not t.is_alive(), "launch(wait=True) did not return after /swarm wrap signal"
    assert box.get("error") is None, box
    result = box.get("result") or {}
    assert result.get("status") == "paused", result
    assert result.get("reason") == "wrap"
    latency = float(box.get("returned") or 0.0) - t_signal
    assert latency < 2.0, f"wrap wake took {latency:.3f}s"
    sim.stop_all()


def test_sync_wait_keyboard_interrupt_returns_paused_cleanly(env, monkeypatch):
    sid = "sw-v30-interrupt"
    bus.scope_open(
        env.conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session=PRIMARY,
        tier="B",
        vision_anchor={"goal": "interrupt test"},
    )

    def _boom(*_a, **_k):
        raise KeyboardInterrupt

    monkeypatch.setattr(sync_baton, "_evaluate", _boom)
    t0 = time.monotonic()
    result = sync_baton.run_scope_until_settled_or_blocked(
        env.ctx, env.conn, sid, options=sync_baton.SyncLaunchOptions(wait=True)
    )
    assert time.monotonic() - t0 < 1.0
    assert result.get("status") == "paused" and result.get("reason") == "interrupt", result
    assert result.get("ok") is True


# --------------------------------------------------------------------------- #
# 4. timeout_s + wait=False/detach plumbing + watchdog lease immunity
# --------------------------------------------------------------------------- #


def test_sync_launch_timeout_never_hangs(env, monkeypatch):
    sid = "sw-v30-timeout"
    _write_brain(env, sid)
    sim = _BatonSim(env, sid, behavior="hold")
    sim.install(monkeypatch)
    t0 = time.monotonic()
    result = _tool(tools.hive_scope, _launch_args(env, sid, timeout_s=0.2))
    elapsed = time.monotonic() - t0
    assert result.get("ok") is True, json.dumps(result, default=str)[:4000]
    assert result.get("status") == "timeout", result
    assert 0.15 <= elapsed < 1.5, elapsed
    sim.stop_all()


def test_default_wait_returns_resumable_timeout_payload_at_slice(env, monkeypatch):
    """A host-timeout-safe slice returns continue_wait (no alarming 'timeout'), never blocks past the cap."""
    monkeypatch.setattr(sync_baton, "_SYNC_WAIT_SLICE_S", 0.2)
    sid = "sw-v30-slice"
    _write_brain(env, sid)
    sim = _BatonSim(env, sid, behavior="hold")
    sim.install(monkeypatch)
    t0 = time.monotonic()
    result = _tool(tools.hive_scope, _launch_args(env, sid))
    elapsed = time.monotonic() - t0
    assert result.get("ok") is True, json.dumps(result, default=str)[:4000]
    assert result.get("status") == "continue_wait", result
    assert "timeout" not in str(result.get("status") or "").lower(), result
    assert "timeout" not in str(result.get("next") or "").lower(), result
    assert "resume" in str(result.get("next") or "").lower()
    assert 0.15 <= elapsed < 1.5, elapsed
    sim.stop_all()


def test_launch_wait_false_and_detach_return_immediately(env, monkeypatch):
    sid = "sw-v30-detach"
    _write_brain(env, sid)
    sim = _BatonSim(env, sid, behavior="hold")
    sim.install(monkeypatch)
    t0 = time.monotonic()
    result = _tool(tools.hive_scope, _launch_args(env, sid, wait=False))
    elapsed = time.monotonic() - t0
    assert result.get("ok") is True, json.dumps(result, default=str)[:4000]
    assert result.get("wait") is False
    assert result.get("dispatch", {}).get("attempted") is True
    assert elapsed < 1.0, elapsed
    sim.stop_all()


def test_watchdog_lease_stays_active_while_wait_true_is_in_flight(env, monkeypatch):
    sid = "sw-v30-watchdog"
    _write_brain(env, sid)
    sim = _BatonSim(env, sid, behavior="hold")
    sim.install(monkeypatch)
    box: dict = {}
    t = _run_blocked_launch_in_thread(env, sid, sim, box)

    lease = watchdog.renew_gateway_activity_lease(db_paths=[env.db], ctx=env.ctx)
    assert lease.get("active") is True, lease
    assert lease.get("sync_wait_active") is True, lease
    assert sid in (lease.get("sync_wait_scopes") or []), lease
    assert "sync wait=True" in str(lease.get("reason") or "")

    sync_baton.notify_scope_state_changed(sid, reason="wrap")
    t.join(timeout=5.0)
    assert not t.is_alive()
    lease2 = watchdog.renew_gateway_activity_lease(db_paths=[env.db], ctx=env.ctx)
    assert lease2.get("sync_wait_active") is False, lease2
    sim.stop_all()


# --------------------------------------------------------------------------- #
# 5. Pod B seam is optional & fail-safe, and wires precomputed bundles when present
# --------------------------------------------------------------------------- #


def test_pod_b_parallel_verify_seam_is_optional_and_precomputes_bundle(env, monkeypatch):
    sid = "sw-v30-pod-b"
    _write_brain(env, sid)
    fake_integrate, _calls = _fake_integrate_factory()
    monkeypatch.setattr(worktree_handback, "integrate_scope_worktrees", fake_integrate)
    sim = _BatonSim(env, sid, behavior="normal", delay=0.01)
    sim.install(monkeypatch)

    calls = {"plan": 0, "maybe": 0, "precompute": 0}

    class _FakePlan:
        enabled = True
        spec_sources = ("SPEC.md",)
        spec_tester_step_id = None

    class _FakePV:
        @staticmethod
        def plan_parallel_verify(conn, scope, steps):
            calls["plan"] += 1
            return _FakePlan()

        @staticmethod
        def maybe_dispatch_spec_tester(ctx, conn, scope, scope_id, builders, plan=None):
            calls["maybe"] += 1
            return None

        @staticmethod
        def precompute_verify_bundle(conn, scope, scope_id, target_step, *, builders=None, spec_step=None):
            calls["precompute"] += 1
            return SimpleNamespace(
                diff_stat="1 file changed",
                builder_test_cmd="pytest -q",
                builder_test_rc=0,
                builder_test_output="1 passed",
                obligation_script_path="",
                obligation_rc=None,
                obligation_output="",
                tamper_warnings=(),
            )

        @staticmethod
        def bundle_to_packet_fields(bundle):
            return {
                "diff_stat": bundle.diff_stat,
                "builder_test_cmd": bundle.builder_test_cmd,
                "builder_test_rc": bundle.builder_test_rc,
                "builder_test_output": bundle.builder_test_output,
            }

    fake_mod = SimpleNamespace(
        plan_parallel_verify=_FakePV.plan_parallel_verify,
        maybe_dispatch_spec_tester=_FakePV.maybe_dispatch_spec_tester,
        precompute_verify_bundle=_FakePV.precompute_verify_bundle,
        bundle_to_packet_fields=_FakePV.bundle_to_packet_fields,
    )
    monkeypatch.setitem(sys.modules, f"{PKG}._runner.parallel_verify", fake_mod)

    result = _tool(tools.hive_scope, _launch_args(env, sid))
    assert result.get("status") == "closed" and result.get("ok") is True, result
    assert calls["plan"] == 1 and calls["maybe"] == 1, calls
    assert calls["precompute"] >= 1, calls
    # Verifier step carries the precomputed bundle under the frozen seam key.
    vrows = [
        dict(r)
        for r in env.conn.execute(
            "SELECT * FROM steps WHERE scope_id=? AND role_profile='verifier' ORDER BY step_id", (sid,)
        ).fetchall()
    ]
    assert vrows, "no verifier step was created"
    packet = json.loads(vrows[0].get("work_packet_json") or "{}")
    assert packet.get("precomputed_verify_bundle", {}).get("diff_stat") == "1 file changed", packet
    sim.stop_all()


def test_pod_b_seam_routes_failed_builder_tests_back_to_coder_without_waking_judge(env, monkeypatch):
    sid = "sw-v30-pod-b-retry"
    _write_brain(env, sid)
    fake_integrate, _calls = _fake_integrate_factory()
    monkeypatch.setattr(worktree_handback, "integrate_scope_worktrees", fake_integrate)
    sim = _BatonSim(env, sid, behavior="normal", delay=0.01)
    sim.install(monkeypatch)

    rc_plan = {"rc": [1, 0, 0, 0]}
    counts = {"precompute": 0}

    class _Plan:
        enabled = True
        spec_sources = ()
        spec_tester_step_id = None

    fake_mod = SimpleNamespace(
        plan_parallel_verify=lambda conn, scope, steps: _Plan(),
        maybe_dispatch_spec_tester=lambda ctx, conn, scope, scope_id, builders, plan=None: None,
        precompute_verify_bundle=lambda conn, scope, scope_id, target_step, *, builders=None, spec_step=None: (
            counts.__setitem__("precompute", counts["precompute"] + 1)
            or SimpleNamespace(
                diff_stat="",
                builder_test_cmd="pytest -q",
                builder_test_rc=rc_plan["rc"][min(counts["precompute"] - 1, len(rc_plan["rc"]) - 1)],
                builder_test_output="1 failed: edge check" if counts["precompute"] == 1 else "1 passed",
                obligation_script_path="",
                obligation_rc=None,
                obligation_output="",
                tamper_warnings=(),
            )
        ),
        bundle_to_packet_fields=lambda bundle: {
            "builder_test_cmd": bundle.builder_test_cmd,
            "builder_test_rc": bundle.builder_test_rc,
        },
    )
    monkeypatch.setitem(sys.modules, f"{PKG}._runner.parallel_verify", fake_mod)

    result = _tool(tools.hive_scope, _launch_args(env, sid))
    assert result.get("status") == "closed" and result.get("ok") is True, json.dumps(result, default=str)[:3000]
    # Attempt 1 failed the builder's tests -> routed back to @coder before any judge was spawned.
    assert [s["role"] for s in sim.spawned] == ["coder", "coder", "verifier"], sim.spawned
    assert counts["precompute"] >= 2
    vrows = [
        dict(r)
        for r in env.conn.execute(
            "SELECT * FROM steps WHERE scope_id=? AND role_profile='verifier' ORDER BY step_id", (sid,)
        ).fetchall()
    ]
    assert len(vrows) == 1, vrows
    packet = json.loads(vrows[0].get("work_packet_json") or "{}")
    assert packet.get("precomputed_verify_bundle", {}).get("builder_test_rc") == 0, packet
    sim.stop_all()
