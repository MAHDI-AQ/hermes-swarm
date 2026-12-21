"""Iteration 8B regression tests for Lane 8B-B (_runner/*.py)."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from unittest.mock import patch

from _kit import load

bus = load("bus")
cancel_steer = load("_runner.cancel_steer")
child_turn = load("_runner.child_turn")
hermes_bridge = load("_runner.hermes_bridge")
outer_loop = load("_runner.outer_loop")
parallel_verify = load("_runner.parallel_verify")
runtime_kv = load("_runner.runtime_kv")
wake_steer = load("_runner.wake_steer")
work_packet = load("_runner.work_packet")


def _fake_ctx(cfg: dict | None = None):
    c = dict(cfg or {})
    return SimpleNamespace(config=c, get_config=lambda k, d=None: c.get(k, d))


# ── [GEN8-01/02] alias-aware monotonic owner_epoch stamp_step_run_generation ──


def test_stamp_step_run_generation_covers_aliases_and_pending_with_owner_epoch(tmp_path):
    conn = bus.connect(str(tmp_path / "gen.db"))
    try:
        sc = bus.scope_open(conn, owner_session="owner-1", root_swarm_id="root-1", vision_anchor="gen test")
        sid = sc["scope_id"]
        bus.roster_upsert(
            conn,
            sid,
            "canon-1",
            tip_session_id="tip-1",
            role_name="core-engine",
            role_profile="coder",
            state="waiting",
        )
        st_id = bus.step_create(conn, sid, name="core", role_profile="coder", work_packet={"objective": "build"})
        conn.execute("UPDATE steps SET child_session='tip-1', status='pending' WHERE scope_id=? AND step_id=?", (sid, st_id))
        conn.commit()

        # First stamp on pending step owned via tip alias succeeds and initializes owner_epoch=1.
        s1 = cancel_steer.stamp_step_run_generation(conn, sid, "canon-1", 5)
        assert s1 == [st_id]
        pkt1 = json.loads(conn.execute("SELECT work_packet_json FROM steps WHERE step_id=?", (st_id,)).fetchone()["work_packet_json"])
        assert pkt1[cancel_steer.RUN_TOKEN_KEY] == 5
        assert pkt1["owner_epoch"] == 1

        # Same owner with higher token advances token without bumping owner_epoch.
        s2 = cancel_steer.stamp_step_run_generation(conn, sid, "canon-1", 8)
        assert s2 == [st_id]
        pkt2 = json.loads(conn.execute("SELECT work_packet_json FROM steps WHERE step_id=?", (st_id,)).fetchone()["work_packet_json"])
        assert pkt2[cancel_steer.RUN_TOKEN_KEY] == 8
        assert pkt2["owner_epoch"] == 1

        # Same owner with lower token MUST NOT regress active token.
        s3 = cancel_steer.stamp_step_run_generation(conn, sid, "canon-1", 3)
        assert s3 == []
        pkt3 = json.loads(conn.execute("SELECT work_packet_json FROM steps WHERE step_id=?", (st_id,)).fetchone()["work_packet_json"])
        assert pkt3[cancel_steer.RUN_TOKEN_KEY] == 8

        # Real ownership change (reclaim to canon-2) bumps owner_epoch to 2.
        bus.roster_upsert(conn, sid, "canon-2", role_name="core-engine-2", role_profile="coder", state="active")
        conn.execute("UPDATE steps SET child_session='canon-2', status='blocked' WHERE scope_id=? AND step_id=?", (sid, st_id))
        conn.commit()
        s4 = cancel_steer.stamp_step_run_generation(conn, sid, "canon-2", 9)
        assert s4 == [st_id]
        pkt4 = json.loads(conn.execute("SELECT work_packet_json FROM steps WHERE step_id=?", (st_id,)).fetchone()["work_packet_json"])
        assert pkt4[cancel_steer.RUN_TOKEN_KEY] == 9
        assert pkt4["owner_epoch"] == 2

        # Legacy step with empty owner_run_session and higher cur_tok MUST still get stamped & bound.
        st_legacy = bus.step_create(conn, sid, name="legacy", role_profile="coder", work_packet={cancel_steer.RUN_TOKEN_KEY: 50})
        conn.execute("UPDATE steps SET child_session='canon-2', status='active' WHERE scope_id=? AND step_id=?", (sid, st_legacy))
        conn.commit()
        s_leg = cancel_steer.stamp_step_run_generation(conn, sid, "canon-2", 4)
        assert s_leg == [st_legacy]
        pkt_leg = json.loads(conn.execute("SELECT work_packet_json FROM steps WHERE step_id=?", (st_legacy,)).fetchone()["work_packet_json"])
        assert pkt_leg["owner_run_session"] == "canon-2"
        assert pkt_leg[cancel_steer.RUN_TOKEN_KEY] == 4
        assert pkt_leg["owner_epoch"] == 1
    finally:
        conn.close()


# ── [WAKE8-01/02] done-step peer info suppression vs directive wake ──


def test_replay_pending_wakes_suppresses_peer_info_on_done_step_but_allows_steer(tmp_path):
    conn = bus.connect(str(tmp_path / "wake8.db"))
    try:
        sc = bus.scope_open(conn, owner_session="owner-1", root_swarm_id="root-1", vision_anchor="wake8")
        sid = sc["scope_id"]
        cs = "core-sess"
        bus.roster_upsert(conn, sid, cs, role_name="core-engine", role_profile="coder", state="waiting")
        st_id = bus.step_create(conn, sid, name="core", role_profile="coder", work_packet={"objective": "core"})
        conn.execute("UPDATE steps SET child_session=?, status='done' WHERE scope_id=? AND step_id=?", (cs, sid, st_id))
        conn.execute("UPDATE roster SET pending_wake=1 WHERE scope_id=? AND child_session=?", (sid, cs))
        conn.commit()
        runtime_kv._persist_pending_wake_payload(
            conn, sid, cs, wakeup_text="Replayed brief", kind="exit_race", step_id=st_id
        )
        # Peer plain info chatter MUST NOT wake a finished builder.
        bus.post_msg(conn, sid, sender_session="ui-sess", sender_name="ui-controls", kind="info", body="@core-engine fyi done", to_session=cs)
        conn.commit()

        calls = []
        with patch.object(wake_steer, "wake_teammate", side_effect=lambda *a, **kw: calls.append(kw) or {"ok": True}):
            res_info = wake_steer.replay_pending_wakes(conn, "root-1")
        assert res_info == []
        assert calls == []

        # A real steer directive MUST still wake the member.
        conn.execute("UPDATE roster SET pending_wake=1 WHERE scope_id=? AND child_session=?", (sid, cs))
        conn.commit()
        runtime_kv._persist_pending_wake_payload(
            conn, sid, cs, wakeup_text="Please adjust export", kind="exit_race", step_id=st_id
        )
        bus.post_msg(conn, sid, sender_session="owner-1", sender_name="primary", kind="steer", body="@core-engine fix export", to_session=cs)
        conn.commit()
        with patch.object(wake_steer, "wake_teammate", side_effect=lambda *a, **kw: calls.append(kw) or {"ok": True}):
            res_steer = wake_steer.replay_pending_wakes(conn, "root-1")
        assert len(res_steer) == 1
        assert len(calls) == 1
    finally:
        conn.close()


# ── [LOOP-02] coordinator / lead / system / "" do NOT erase _PAIR_BOUNCES ──


def test_pair_bounces_not_erased_by_coordinator_or_empty_sender():
    ctx = _fake_ctx({"max_wakes_per_member": 0, "max_pair_bounces": 1})
    with child_turn._PAIR_BOUNCE_LOCK:
        child_turn._PAIR_BOUNCES.clear()
    ok1, _ = child_turn._record_and_check_breaker(
        "sw-l2", "coordinator", "core", {"wake_count": 0}, {"owner_session": "owner-1"}, ctx=ctx
    )
    ok2, msg2 = child_turn._record_and_check_breaker(
        "sw-l2", "coordinator", "core", {"wake_count": 0}, {"owner_session": "owner-1"}, ctx=ctx
    )
    assert ok1 is True and ok2 is False
    assert "max_pair_bounces=0" in msg2

    # Empty sender must also be guarded (never silently return True and erase bounces).
    with child_turn._PAIR_BOUNCE_LOCK:
        child_turn._PAIR_BOUNCES.clear()
    e1, _ = child_turn._record_and_check_breaker(
        "sw-l2e", "", "core", {"wake_count": 0}, {"owner_session": "owner-1"}, ctx=ctx
    )
    e2, _ = child_turn._record_and_check_breaker(
        "sw-l2e", "", "core", {"wake_count": 0}, {"owner_session": "owner-1"}, ctx=ctx
    )
    assert e1 is True and e2 is False


# ── [VER8-01] _has_verifier_for recognizes can_judge roles beyond literal 'verifier' ──


def test_has_verifier_for_recognizes_judge_roles(tmp_path):
    conn = bus.connect(str(tmp_path / "ver8.db"))
    try:
        sc = bus.scope_open(conn, owner_session="owner-1", root_swarm_id="root-1", vision_anchor="ver8")
        sid = sc["scope_id"]
        b_id = bus.step_create(conn, sid, name="b1", role_profile="coder", work_packet={"objective": "build"})
        bus.step_create(
            conn,
            sid,
            name="audit-b1",
            role_profile="auditor",
            work_packet={"verify_of_step": b_id, "verify_of_attempt": 1},
        )
        assert outer_loop._has_verifier_for(conn, sid, b_id, 1) is True
        assert outer_loop._has_verifier_for(conn, sid, b_id, 2) is False
    finally:
        conn.close()


# ── [LOOP-01] verifier blocked NEVER triggers coordinator promotion or clone storm ──


def test_verifier_blocked_never_promotes_and_deterministic_blocker_escalates(tmp_path):
    conn = bus.connect(str(tmp_path / "loop1.db"))
    try:
        sc = bus.scope_open(
            conn,
            owner_session="owner-1",
            root_swarm_id="root-1",
            vision_anchor="loop1",
            loop_spec={"needs_coordinator": False, "launch_mode": "primary_direct"},
        )
        sid = sc["scope_id"]
        b_id = bus.step_create(conn, sid, name="builder", role_profile="coder", work_packet={"objective": "code"})
        v_id = bus.step_create(
            conn,
            sid,
            name="qa-verify",
            role_profile="verifier",
            work_packet={
                "verify_of_step": b_id,
                "verify_of_attempt": 1,
                "blocker": "Verification probe budget reached before browser check",
            },
        )
        conn.execute("UPDATE steps SET status='failed' WHERE scope_id=? AND step_id=?", (sid, v_id))
        conn.commit()
        v_row = dict(conn.execute("SELECT * FROM steps WHERE step_id=?", (v_id,)).fetchone())
        v_pkt = json.loads(v_row["work_packet_json"])

        promo = outer_loop._maybe_promote_on_step_friction(None, conn, sc, v_row, status="blocked", packet=v_pkt)
        assert promo is None

        escalated = []
        with patch.object(outer_loop, "notify_owner_or_wake", side_effect=lambda *a, **kw: escalated.append(a[4])):
            with patch.object(outer_loop, "spawn_step", side_effect=AssertionError("must not clone replacement verifier")):
                out = outer_loop.on_step_completed(None, conn, sid, v_id)
        assert out["action"] == "escalated_deterministic_verifier_blocker"
        assert escalated and "deterministic blocker" in escalated[0]
    finally:
        conn.close()


# ── [CHORE-IDEM] _baton_run_chore writes idempotency artifact on clean repo ──


def test_baton_run_chore_writes_artifact_even_when_clean(tmp_path):
    conn = bus.connect(str(tmp_path / "chore.db"))
    try:
        sc = bus.scope_open(
            conn,
            owner_session="owner-1",
            root_swarm_id="root-1",
            vision_anchor="chore",
            loop_spec={"project_root": str(tmp_path)},
        )
        sid = sc["scope_id"]
        fake_chore = SimpleNamespace(
            run_chore_sweep=lambda proj: {"ok": True, "summary": "clean", "ran": [], "debug_cleanup": {"removed_count": 0}, "parity": {"ok": True}}
        )
        with patch.dict("sys.modules", {"_runner.chore_crew": fake_chore}):
            res = outer_loop._baton_run_chore(None, conn, sc, sid, [])
        assert res is not None and res["ok"] is True
        art = conn.execute("SELECT name FROM artifacts WHERE scope_id=? AND name=?", (sid, f"chore_sweep:{sid}")).fetchone()
        assert art is not None
    finally:
        conn.close()


# ── [VER-REDESIGN-05] canonical project_root + judge Workspace root line ──


def test_canonical_project_root_and_judge_workspace_root_rendered(tmp_path):
    ws = tmp_path / "topic-space"
    ws.mkdir()
    wrong = tmp_path / "wrong-home-guess"
    sc = {
        "scope_id": "sw-vp-1",
        "root_swarm_id": "root-1",
        "loop_spec_json": json.dumps({"space_path": str(ws)}),
        "vision_anchor_json": json.dumps({"goal": "verify app"}),
    }
    assert work_packet.resolve_scope_project_root(sc, {"project_root": str(wrong)}) == str(ws)

    conn = bus.connect(str(tmp_path / "vp.db"))
    try:
        sc_db = bus.scope_open(
            conn,
            owner_session="owner-1",
            root_swarm_id="root-1",
            vision_anchor="verify app",
            loop_spec={"space_path": str(ws), "space_kind": "topic"},
        )
        sid = sc_db["scope_id"]
        v_id = bus.step_create(
            conn,
            sid,
            name="qa-verify",
            role_profile="verifier",
            work_packet={"objective": "verify game", "review_paths": ["orbital-drift/index.html"]},
        )
        v_row = dict(conn.execute("SELECT * FROM steps WHERE step_id=?", (v_id,)).fetchone())
        rendered = work_packet.compile_work_packet(conn, sid, v_row)
        assert f"Workspace root (DELIVERABLE_ROOT, read-only): {ws}" in rendered
        assert "SCRATCH_DIR / QA_OUTPUT:" in rendered
    finally:
        conn.close()


# ── [TURN-CAP] priced/cloud routes keep host >=250; free/local routes still clamp ──


def test_build_child_kwargs_does_not_clamp_cloud_routes_to_60():
    parent = SimpleNamespace(max_iterations=250)
    kw_cloud = hermes_bridge._build_child_kwargs(
        goal="build",
        context="ctx",
        toolsets=["terminal"],
        model="deepseek-v4.1-flash",
        parent_agent=parent,
        override_provider="deepseek",
        max_step_turns=60,
    )
    assert kw_cloud["max_iterations"] == 250

    kw_local = hermes_bridge._build_child_kwargs(
        goal="build",
        context="ctx",
        toolsets=["terminal"],
        model="qwen2.5-coder",
        parent_agent=parent,
        override_provider="ollama",
        max_step_turns=60,
    )
    assert kw_local["max_iterations"] == 60


# ── [VER-REDESIGN-01] parallel_verify probe cap defaults to 0 (unlimited) ──


def test_parallel_verify_probe_cap_defaults_unlimited():
    assert parallel_verify.PROBE_MAX_TOOL_CALLS == 0
    assert parallel_verify.PROBE_MIN_TOOL_CALLS == 0
