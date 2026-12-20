"""Wave 29.1 — deterministic Python baton engine & live-runner stall fixes.

Proves the full zero-middleman lifecycle:

    2 parallel Builders -> Verifier FAIL -> Direct Builder Retry -> Verifier PASS
    -> integrate + completion receipt -> verified close -> Primary resumed once

with zero intermediate @coordinator LLM turns and <100ms baton handoffs, plus the
four runner P2 fixes: resumption retry queue recovery, persistent-resume route
re-resolution, alias-chain stale_owner resolution, and bounded vision/aux
timeouts with the one-time auto-gateway --idle-exit notice.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest
from _kit import load

bus = load("bus")
tools = load("tools")
init = load("__init__")
loop_driver = load("loop_driver")
outer_loop = load("_runner.outer_loop")
wake_steer = load("_runner.wake_steer")
child_turn = load("_runner.child_turn")
submit_mod = load("_tools.submit")
worktree_handback = load("_runner.worktrees_handback")
runtime_state = load("runtime_state")
watchdog = load("watchdog")


class _FakeCtx:
    def __init__(self) -> None:
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.injected: list[tuple[str, str]] = []
        self.dispatched: list[tuple[str, dict]] = []
        self.fail_inject = False
        self.config: dict[str, object] = {"chore_sweep": False, "claims_enforce": "refuse"}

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
        if self.fail_inject:
            return False
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        args = dict(args or {})
        self.dispatched.append((name, args))
        return json.dumps({"ok": True, "subagent_id": f"sa-{len(self.dispatched)}"})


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
    project = tmp_path / "project"
    (project / ".swarm" / "brain" / "missions" / "sw-v29-01" / "coordinator").mkdir(parents=True, exist_ok=True)
    wake_steer.reset_resumption_retries_for_tests()
    watchdog.reset_state_for_tests()
    watchdog.reset_idle_exit_notice_for_tests()
    yield SimpleNamespace(home=tmp_path, db=db, conn=conn, ctx=ctx, project=project)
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


def _open_baton_scope(env, sid: str = "sw-v29-01", *, owner: str = "primary-owner") -> None:
    bus.scope_open(
        env.conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session=owner,
        tier="B",
        vision_anchor={"goal": "Ship the zero-token baton lifecycle"},
        loop_spec={"project_root": str(env.project), "tier": "B", "needs_coordinator": False, "chore_sweep": False},
    )


def _make_builder(env, sid: str, name: str, session: str) -> int:
    bus.roster_upsert(
        env.conn, sid, session, role_name=name, role_profile="coder", parent_session="primary-owner", state="active"
    )
    step_id = bus.step_create(
        env.conn,
        sid,
        name=name,
        role_profile="coder",
        lane_key=name,
        work_packet={"objective": f"Build {name}"},
    )
    claimed = bus.step_claim_cas(env.conn, sid, session, role_name=name, lane_key=name, step_id=step_id)
    assert claimed is not None and claimed["step_id"] == step_id
    return step_id


def _complete_builder(env, sid: str, step_id: int, session: str, *, summary: str) -> None:
    step = bus.step_get(env.conn, sid, step_id) or {}
    attempt = max(1, int(step.get("attempt") or 1))
    bus.artifact_add(
        env.conn,
        sid,
        session,
        f"builder-{step_id}-a{attempt}.diff",
        type_value="delta",
        body="diff --git a/x b/x",
        step_id=step_id,
        attempt=attempt,
    )
    bus.evidence_record(env.conn, sid, step_id, attempt, session, "pytest -q", 0, git_tree_sha=f"t{attempt}")
    res = bus.step_submit(
        env.conn,
        sid,
        step_id,
        session,
        "done",
        summary=summary,
        files_changed=[f"lane-{step_id}.py"],
        git_tree_sha=f"t{attempt}",
    )
    assert res.get("status") in ("done", "waiting"), res


@pytest.mark.serial
def test_v29_01_two_parallel_builders_zero_coordinator_baton_lifecycle(env, monkeypatch):
    conn, ctx, sid = env.conn, env.ctx, "sw-v29-01"
    _open_baton_scope(env, sid)
    # Required ledger + PLAN items are satisfied -> PASS must close the scope.
    (env.project / ".swarm" / "brain" / "ledger.json").write_text(
        json.dumps([{"id": "M-01", "requirement": "baton lifecycle", "passes": True, "verified_by": "verifier"}]),
        encoding="utf-8",
    )
    (env.project / ".swarm" / "brain" / "missions" / sid / "coordinator" / "PLAN.json").write_text(
        json.dumps({"required_items": [{"id": "W-01", "required": True, "done": True}]}),
        encoding="utf-8",
    )

    b1 = _make_builder(env, sid, "builder-1", "builder-1-sess")
    b2 = _make_builder(env, sid, "builder-2", "builder-2-sess")

    spawn_calls: list[int] = []

    def fake_spawn(ctx_arg, conn_arg, scope_arg, step_id, **overrides):
        spawn_calls.append(int(step_id))
        step = bus.step_get(conn_arg, scope_arg, int(step_id)) or {}
        role = str(step.get("role_profile") or "coder")
        lane = str(step.get("lane_key") or step.get("name") or f"step-{step_id}")
        attempt = max(1, int(step.get("attempt") or 1))
        sess = f"{lane}-sess-{int(step_id)}-a{attempt}"
        bus.roster_upsert(
            conn_arg,
            scope_arg,
            sess,
            role_name=lane,
            role_profile=role,
            parent_session="primary-owner",
            state="active",
        )
        claimed = bus.step_claim_cas(
            conn_arg, scope_arg, sess, role_name=lane, lane_key=lane, step_id=int(step_id)
        )
        assert claimed is not None, f"fake_spawn could not claim step #{step_id}"
        return {"ok": True, "launched": True, "step_id": int(step_id), "child_session": sess}

    monkeypatch.setattr(outer_loop, "spawn_step", fake_spawn)
    # Integration seam spy (real integrate_scope_worktrees includes VER-02 combined-tree verification).
    integrate_calls: list[dict] = []

    def fake_integrate(conn_arg, scope_arg, *, bus_root="", project_root=""):
        integrate_calls.append({"scope_id": scope_arg, "project_root": project_root})
        return {"ok": True, "applied": True, "apply_method": "test_spy", "landed_count": 2}

    monkeypatch.setattr(worktree_handback, "integrate_scope_worktrees", fake_integrate)

    handoff_ms: list[float] = []

    # Step 1: builder-1 done while builder-2 still active -> no verifier yet.
    _complete_builder(env, sid, b1, "builder-1-sess", summary="builder-1 finished")
    t0 = time.perf_counter()
    res1 = outer_loop.on_step_completed(ctx, conn, sid, b1)
    handoff_ms.append((time.perf_counter() - t0) * 1000.0)
    assert res1.get("action") != "baton_spawned_verifier", res1
    assert spawn_calls == []
    assert ctx.injected == [], f"unexpected intermediate coordinator/primary wake: {ctx.injected}"

    # Step 2: builder-2 done -> Python baton runs chore (disabled here) and spawns verifier.
    _complete_builder(env, sid, b2, "builder-2-sess", summary="builder-2 finished")
    t0 = time.perf_counter()
    res2 = outer_loop.on_step_completed(ctx, conn, sid, b2)
    handoff_ms.append((time.perf_counter() - t0) * 1000.0)
    assert res2.get("action") == "baton_spawned_verifier", res2
    assert res2.get("baton_engine") is True
    v1 = int(res2["verifier_step_id"])
    vrow1 = bus.step_get(conn, sid, v1) or {}
    assert vrow1.get("role_profile") == "verifier"
    pkt1 = json.loads(vrow1.get("work_packet_json") or "{}")
    assert pkt1.get("baton_engine") is True
    assert [list(p) for p in pkt1.get("baton_verify_pairs")] == [[b1, 1], [b2, 1]]
    assert spawn_calls == [v1]
    assert ctx.injected == [], f"unexpected intermediate coordinator/primary wake: {ctx.injected}"

    # Step 3: verifier FAIL with structured verdict_data -> direct retry_brief to owning builder-1.
    v1_sess = str(vrow1.get("child_session") or "")
    assert v1_sess
    verdict_fail = bus.verdict_record(
        conn,
        sid,
        b1,
        1,
        v1_sess,
        "FAIL",
        body="missing edge check",
        verdict_data={
            "failed_checks": [{"name": "edge-case", "reason": "not covered"}],
            "falsifier": "counterexample input crashes builder-1",
        },
    )
    assert verdict_fail.get("ok") is not False
    bus.step_submit(conn, sid, v1, v1_sess, "done", summary="FAIL: missing edge check")
    t0 = time.perf_counter()
    res_fail = outer_loop.on_step_completed(ctx, conn, sid, v1)
    handoff_ms.append((time.perf_counter() - t0) * 1000.0)
    assert res_fail.get("action") == "retried_coder", res_fail
    assert res_fail.get("step_id") == b1 and res_fail.get("owned_by_step_id") == b1
    assert res_fail.get("baton_engine") is True
    assert spawn_calls == [v1, b1], spawn_calls
    b1_after = bus.step_get(conn, sid, b1) or {}
    assert int(b1_after.get("attempt") or 0) == 2
    retry_pkt = json.loads(b1_after.get("work_packet_json") or "{}")
    assert "edge-case" in str(retry_pkt.get("retry_brief") or "")
    assert "counterexample input crashes builder-1" in str(retry_pkt.get("falsifier") or "")
    assert retry_pkt.get("failed_checks")
    assert ctx.injected == [], f"direct retry must not wake coordinator/primary: {ctx.injected}"

    # Step 4: builder-1 retry done -> all builders done -> Python spawns verifier round 2.
    retry_sess = str(b1_after.get("child_session") or "")
    assert retry_sess
    _complete_builder(env, sid, b1, retry_sess, summary="builder-1 fixed edge case")
    t0 = time.perf_counter()
    res_v2 = outer_loop.on_step_completed(ctx, conn, sid, b1)
    handoff_ms.append((time.perf_counter() - t0) * 1000.0)
    assert res_v2.get("action") == "baton_spawned_verifier", res_v2
    v2 = int(res_v2["verifier_step_id"])
    assert v2 != v1 and v2 in spawn_calls
    vrow2 = bus.step_get(conn, sid, v2) or {}
    pkt2 = json.loads(vrow2.get("work_packet_json") or "{}")
    assert [list(p) for p in pkt2.get("baton_verify_pairs")] == [[b1, 2], [b2, 1]]
    assert ctx.injected == [], f"unexpected intermediate coordinator/primary wake: {ctx.injected}"

    # Step 5: verifier PASS -> integrate + completion receipt + verified close + Primary resumed once.
    v2_sess = str(vrow2.get("child_session") or "")
    verdict_pass = bus.verdict_record(conn, sid, b1, 2, v2_sess, "PASS", body="all checks green")
    assert verdict_pass.get("ok") is not False
    bus.step_submit(conn, sid, v2, v2_sess, "done", summary="PASS: all checks green")
    t0 = time.perf_counter()
    res_close = outer_loop.on_step_completed(ctx, conn, sid, v2)
    handoff_ms.append((time.perf_counter() - t0) * 1000.0)
    assert res_close.get("action") == "baton_verified_close", res_close
    assert res_close.get("closed") is True and res_close.get("verified") is True
    assert res_close.get("baton_engine") is True
    scope_after = bus.scope_get(conn, sid) or {}
    assert scope_after.get("state") == "closed" and scope_after.get("closed_ts")
    assert len(integrate_calls) == 1 and integrate_calls[0]["scope_id"] == sid
    receipt_art = conn.execute(
        "SELECT body, meta_json FROM artifacts WHERE scope_id=? AND name='completion-receipt.json' ORDER BY id DESC LIMIT 1",
        (sid,),
    ).fetchone()
    assert receipt_art is not None
    receipt_body = json.loads(receipt_art["body"])
    assert receipt_body.get("verified") is True and receipt_body.get("baton_engine") is True
    assert receipt_body.get("integration", {}).get("apply_method") == "test_spy"
    # Primary resumed exactly once; zero intermediate coordinator/owner turns.
    assert len(ctx.injected) == 1, ctx.injected
    assert ctx.injected[0][0] == "primary-owner"
    assert "scope_closed" in ctx.injected[0][1] and "baton" in ctx.injected[0][1].lower()
    # The Python baton must stay far below an LLM turn: the median handoff is sub-100ms, and no
    # single step (the verified close writes receipts/integration records) may stall past 1s on a
    # loaded shared CI runner.
    ordered_ms = sorted(handoff_ms)
    assert ordered_ms[len(ordered_ms) // 2] < 100.0 and max(handoff_ms) < 1000.0, (
        f"baton handoff exceeded the Python-baton budget: {handoff_ms}"
    )


def test_v29_01_baton_plan_items_block_close(env, monkeypatch):
    conn, ctx, sid = env.conn, env.ctx, "sw-v29-plan"
    _open_baton_scope(env, sid)
    (env.project / ".swarm" / "brain" / "ledger.json").write_text(
        json.dumps([{"id": "M-01", "requirement": "must pass", "passes": False}]),
        encoding="utf-8",
    )
    b1 = _make_builder(env, sid, "builder-1", "builder-1-sess")

    def fake_spawn(ctx_arg, conn_arg, scope_arg, step_id, **overrides):
        step = bus.step_get(conn_arg, scope_arg, int(step_id)) or {}
        sess = f"verify-sess-{int(step_id)}"
        bus.roster_upsert(conn_arg, scope_arg, sess, role_name="verifier", role_profile="verifier", state="active")
        bus.step_claim_cas(conn_arg, scope_arg, sess, role_name="verifier", step_id=int(step_id))
        return {"ok": True, "launched": True}

    monkeypatch.setattr(outer_loop, "spawn_step", fake_spawn)
    _complete_builder(env, sid, b1, "builder-1-sess", summary="done")
    sp = outer_loop.on_step_completed(ctx, conn, sid, b1)
    v1 = int(sp["verifier_step_id"])
    v_sess = str((bus.step_get(conn, sid, v1) or {}).get("child_session") or "")
    bus.verdict_record(conn, sid, b1, 1, v_sess, "PASS", body="pass")
    bus.step_submit(conn, sid, v1, v_sess, "done", summary="PASS")
    res = outer_loop.on_step_completed(ctx, conn, sid, v1)
    assert res.get("action") == "baton_plan_items_pending", res
    assert "ledger:M-01" in (res.get("pending_items") or [])
    assert (bus.scope_get(conn, sid) or {}).get("state") == "open"


def test_v29_01_resumption_retry_queue_and_reattach_flush(env):
    conn, ctx = env.conn, env.ctx
    sid = "sw-v29-retry"
    bus.scope_open(
        conn, root_swarm_id=sid, scope_id=sid, owner_session="owner-detached", tier="B", vision_anchor={"goal": "retry"}
    )
    assert wake_steer.resumption_retry_delays_s() == (0.5, 2.0, 5.0, 15.0, 30.0)
    ctx.fail_inject = True
    res = wake_steer.notify_owner_or_wake(
        conn, sid, sid, "owner-detached", "resume primary for final deliverable", ctx=ctx, audience="primary"
    )
    assert res.get("woke") is False
    assert res.get("retry_queued") is True
    assert res.get("retry_attempts") == 5
    assert res.get("retry_next_delay_s") == 0.5
    snap = wake_steer.resumption_retry_snapshot()
    assert len(snap) == 1 and snap[0]["delays_s"] == [0.5, 2.0, 5.0, 15.0, 30.0]
    assert ctx.injected == []

    # Client re-attaches -> flush immediately delivers the queued resumption and clears it.
    ctx.fail_inject = False
    flushed = wake_steer.flush_resumption_retries(conn, sid, ctx=ctx)
    assert len(flushed) == 1 and flushed[0]["delivered"] is True
    assert wake_steer.resumption_retry_snapshot() == []
    assert any(sk == "owner-detached" and "resume primary" in msg for sk, msg in ctx.injected)


def test_v29_01_persistent_resume_route_re_resolution_keeps_saved_backend():
    m_now = {
        "provider": "custom",
        "model": "deepseek-chat",
        "endpoint": json.dumps(["custom", "https://api.example.test/v1"]),
        "subagent_id": "sa-verifier-1",
        "tip_session_id": "tip-verifier-1",
    }
    # A re-resolved profile route that now reports an empty provider must not break the resume.
    plan = child_turn._reconcile_persistent_resume_route(
        {"ok": True, "kind": "profile_route", "profile_route": "work", "provider": "", "model": ""},
        m_now,
        is_resume=True,
    )
    assert plan is not None and plan["route_re_resolved"] is True
    assert plan["provider"] == "custom" and plan["model"] == "deepseek-chat"
    assert plan["endpoint"] == ("custom", "https://api.example.test/v1")

    # A failed route re-resolution falls back to the member's saved route instead of erroring.
    fb = child_turn._reconcile_persistent_resume_route(
        {"ok": False, "kind": "route", "route": "gone", "error": "route 'gone' is not configured"},
        m_now,
        is_resume=True,
    )
    assert fb is not None and fb["route_fallback"] is True
    assert fb["binding"]["ok"] is True and fb["binding"]["kind"] == "none"
    assert fb["provider"] == "custom"

    # An endpoint whose provider disagrees is dropped rather than passed to the host as a mismatch.
    mismatch = child_turn._reconcile_persistent_resume_route(
        {"ok": True, "kind": "route", "route": "r", "provider": "other", "model": "m", "base_url": "https://x.test"},
        m_now,
        is_resume=True,
    )
    assert mismatch is not None and mismatch["provider"] == "custom"
    assert mismatch["endpoint"] == ("custom", "https://api.example.test/v1")


def test_v29_01_submit_alias_chain_eliminates_stale_owner(env):
    conn = env.conn
    sid = "sw-v29-alias"
    bus.scope_open(
        conn, root_swarm_id=sid, scope_id=sid, owner_session="primary-owner", tier="B", vision_anchor={"goal": "alias"}
    )
    bus.roster_upsert(
        conn, sid, "b_child", role_name="builder-1", role_profile="coder", parent_session="primary-owner", state="active"
    )
    bus.roster_update_tip(conn, "b_child", "b_tip_rotated")
    step_id = bus.step_create(conn, sid, name="builder-1", role_profile="coder", lane_key="builder-1")
    bus.step_claim_cas(conn, sid, "b_child", role_name="builder-1", lane_key="builder-1", step_id=step_id)
    bus.evidence_record(conn, sid, step_id, 1, "b_child", "pytest -q", 0, git_tree_sha="t1")

    # End-to-end: a submit from the rotated tip session id is accepted (no stale_owner).
    res_tip = json.loads(
        tools.hive_submit(
            {"scope_id": sid, "outcome": "done", "summary": "rotated tip submitted", "files": ["a.py"]},
            session_id="b_tip_rotated",
        )
    )
    assert res_tip.get("ok") is True, res_tip
    assert res_tip.get("error_code") != "stale_owner"

    # Conversation-root alias (semantic compaction rotated to a third session in the same chat).
    sid2 = "sw-v29-conv"
    bus.scope_open(
        conn, root_swarm_id=sid2, scope_id=sid2, owner_session="primary-owner", tier="B", vision_anchor={"goal": "conv"}
    )
    bus.roster_upsert(conn, sid2, "b_child2", role_name="builder-2", role_profile="coder", state="active")
    step2 = bus.step_create(conn, sid2, name="builder-2", role_profile="coder", lane_key="builder-2")
    bus.step_claim_cas(conn, sid2, "b_child2", role_name="builder-2", lane_key="builder-2", step_id=step2)
    runtime_state._bind_conversation_room("b_child2", "conv-rotated-1")
    runtime_state._bind_conversation_room("b_compact_child2", "conv-rotated-1")
    step_row = bus.step_get(conn, sid2, step2) or {}
    assert submit_mod._submit_caller_owns(
        conn, sid2, step_row, "b_compact_child2", "b_compact_child2", "b_child2"
    ) is True
    submit_mod._assert_owner_generation(
        step_row,
        scope_id=sid2,
        canon_caller="b_compact_child2",
        raw_session="b_compact_child2",
        conn=conn,
    )

    # Genuine owner change from a different conversation still raises stale_owner.
    runtime_state._bind_conversation_room("b_stranger", "conv-stranger-9")
    with pytest.raises(submit_mod._StaleOwner) as exc:
        submit_mod._assert_owner_generation(
            step_row,
            scope_id=sid2,
            canon_caller="b_stranger",
            raw_session="b_stranger",
            conn=conn,
        )
    assert exc.value.details.get("reason") == "owner_changed"


def test_v29_01_bounded_vision_timeout_and_auto_gateway_idle_notice(env, caplog):
    logger = "hermes_swarm"
    caplog.set_level("WARNING")
    # A slow vision endpoint returns a clean fallback far below the 240s stall.
    t0 = time.perf_counter()
    got = watchdog.bounded_tool_call(
        "vision_analyze", lambda: (time.sleep(0.5), "late")[1], timeout_s=0.05, fallback="vision_timeout_fallback"
    )
    elapsed = time.perf_counter() - t0
    assert got == "vision_timeout_fallback"
    assert elapsed < 0.25, elapsed
    assert watchdog.vision_call_timeout_s() <= 60.0

    det = watchdog.detect_idle_exit_gateway(cmdlines=["hermes gateway run --quiet --idle-exit"])
    assert det["detected"] is True
    assert "--idle-exit" in det["persistent_flag"]

    calls: list[dict] = []

    class _KeepaliveCtx:
        def gateway_keepalive(self, **kwargs):
            calls.append(dict(kwargs))
            return True

    ctx = _KeepaliveCtx()
    first = watchdog.emit_auto_gateway_idle_notice(ctx, cmdlines=["hermes gateway run --idle-exit"])
    assert first["emitted"] is True and first["keepalive"]["held"] is True
    assert calls and calls[0].get("active") is True
    second = watchdog.emit_auto_gateway_idle_notice(ctx, cmdlines=["hermes gateway run --idle-exit"])
    assert second["emitted"] is False and second.get("already_emitted") is True
    assert len(calls) == 1
