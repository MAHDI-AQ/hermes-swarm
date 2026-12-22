"""Shift-Left architectural invariants for v0.35.4.

Covers:
1. Single-SSOT Primary Turn-1 launch instructions across commands.py and _hooks/pre_llm.py,
   plus pin_sources-first anti-bloat guidance (preventing oversized 48 KB launch calls).
2. Atomic bus-layer retirement via wake_member -> bus.roster_retire (preserving verdict-waiting
   steps, resolving linked escalations, releasing step claims) and single bus.is_scope_manager SSOT.
3. Durable catalog.verified SSOT in _bus/lineage.py (reading close_capsule_json["verified"] and
   enforcing EL-03 verified=False on cancelled scopes).
4. Structural convergence protocol: non-blocking verdict_data.advisories preserved on PASS
   without tripping obligation_falsification_gate, plus non-blocking advisory convergence signals
   on review pass >= 2 (honoring EL-21 0=unlimited).
"""
from __future__ import annotations

import json
import pathlib
import sys

from _kit import load

bus = load("bus")
tools = load("tools")
schemas = load("schemas")
commands = load("commands")
loop_driver = load("loop_driver")
pre_llm = load("_hooks.pre_llm")
primary = load("_runner.packets.primary")
lineage = load("_bus.lineage")
verification = load("_bus.verification")


def test_single_ssot_primary_turn1_launch_and_pin_sources_anti_bloat() -> None:

    shared_direct = primary.primary_turn1_launch_instructions(composer_paste=False)
    shared_paste = primary.primary_turn1_launch_instructions(composer_paste=True)
    cmd_out = commands._primary_dispatch_content("Build an API service", "")
    paste_out = pre_llm._COMPOSER_PASTE_LAUNCH_ORIENTATION

    assert shared_direct in cmd_out
    assert shared_paste in paste_out
    for text in (cmd_out, paste_out, primary.guidance()):
        assert "pin_sources" in text
        assert "<=1 KB" in text
        assert "<=2 KB" in text
    # tool_call raw-array note belongs strictly inside the deferred-host hint, not eager prompts.
    assert "raw JSON array" not in shared_direct
    assert "raw JSON array" not in shared_paste
    assert "raw JSON array" in pre_llm._HOST_DEFERRED_HIVE_HINT


def test_atomic_wake_member_retire_preserves_verdict_waiting_and_resolves_frozen(tmp_path: pathlib.Path) -> None:

    conn = bus.connect(tmp_path / "swarm.db")
    try:
        sid = "sw-sl-retire"
        bus.scope_open(conn, root_swarm_id=sid, owner_session="owner-1", tier="B", vision_anchor={"goal": "Test atomic retire"})
        bus.roster_upsert(conn, sid, "coord-1", role_name="coordinator", role_profile="coordinator")
        bus.roster_upsert(conn, sid, "builder-1", role_name="builder", role_profile="coder")
        bus.roster_upsert(conn, sid, "critic-1", role_name="critic", role_profile="critic")

        # Authority SSOT at bus layer
        assert bus.is_scope_manager(conn, sid, "owner-1") is True
        assert bus.is_scope_manager(conn, sid, "coord-1") is True
        assert bus.is_scope_manager(conn, sid, "builder-1") is False
        assert bus.is_scope_manager(conn, sid, "critic-1") is False

        # Step 1: builder submitted delta and is solely waiting for verdict -> must NOT be clobbered on retire
        s1 = bus.step_create(conn, sid, "build-api", role_profile="coder", requires_verdict=True)
        conn.execute("UPDATE steps SET child_session='builder-1', status='waiting' WHERE scope_id=? AND step_id=?", (sid, s1))
        conn.commit()
        bus.artifact_add(conn, sid, "builder-1", "delta", type_value="delta", body="done", step_id=s1, attempt=1)

        # Step 2: critic has a frozen waiting step with an open escalation -> MUST be skipped & escalation resolved atomically
        s2 = bus.step_create(conn, sid, "audit-ui", role_profile="critic", requires_verdict=False)
        conn.execute("UPDATE steps SET child_session='critic-1', status='active' WHERE scope_id=? AND step_id=?", (sid, s2))
        conn.commit()
        esc = bus.escalation_open(conn, sid, step_id=s2, asked_by="critic-1", question="frozen after 2 turns")
        conn.execute(
            "UPDATE steps SET status='waiting', escalation_json=? WHERE scope_id=? AND step_id=?",
            (json.dumps({"state": "open", "frozen": True, "audience": "coordinator", "msg_id": esc["message_id"]}), sid, s2),
        )
        conn.commit()

        res_b = loop_driver.wake_member(None, conn, sid, "@builder", "retire", message="done", by_session="coord-1")
        assert res_b.get("ok") is True
        st1 = conn.execute("SELECT status FROM steps WHERE scope_id=? AND step_id=?", (sid, s1)).fetchone()
        assert st1["status"] == "waiting", "wake_member(retire) must preserve verdict-waiting step via bus.roster_retire"

        res_c = loop_driver.wake_member(None, conn, sid, "@critic", "retire", message="superseded", by_session="coord-1")
        assert res_c.get("ok") is True
        st2 = conn.execute("SELECT status, escalation_json FROM steps WHERE scope_id=? AND step_id=?", (sid, s2)).fetchone()
        assert st2["status"] == "skipped"
        assert json.loads(st2["escalation_json"]).get("state") == "resolved"
        mrow = conn.execute("SELECT resolved_ts FROM messages WHERE id=?", (esc["message_id"],)).fetchone()
        assert mrow["resolved_ts"] is not None
    finally:
        conn.close()


def test_lineage_catalog_verified_ssot_and_el03_cancelled_invariant(tmp_path: pathlib.Path, monkeypatch) -> None:

    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(tmp_path / "swarm.db"))
    conn = bus.connect(tmp_path / "swarm.db")
    try:
        # 1. Cancelled scope with a prior PASS verdict MUST still record catalog.verified=False (EL-03)
        sid_c = "sw-sl-canc"
        bus.scope_open(conn, root_swarm_id=sid_c, owner_session="owner-c", tier="B", vision_anchor={"goal": "Cancelled run"})
        bus.roster_upsert(conn, sid_c, "coder-c", role_name="coder", role_profile="coder")
        bus.roster_upsert(conn, sid_c, "ver-c", role_name="verifier", role_profile="verifier")
        st = bus.step_create(conn, sid_c, "task-1", role_profile="coder", requires_verdict=True)
        conn.execute("UPDATE steps SET child_session='coder-c', status='waiting' WHERE scope_id=? AND step_id=?", (sid_c, st))
        conn.commit()
        bus.artifact_add(conn, sid_c, "coder-c", "delta", type_value="delta", body="x", step_id=st, attempt=1)
        bus.verdict_record(conn, sid_c, st, 1, "ver-c", "PASS", body="ok")
        bus.scope_cancel(conn, sid_c, reason="user cancelled")
        lineage.catalog_sync_scope(conn, sid_c, state="cancelled")
        row_c = lineage.catalog_get(sid_c, base_db_path=str(tmp_path / "swarm.db"))
        assert row_c is not None
        assert bool(row_c["verified"]) is False, "EL-03: cancelled scope must never be marked verified in catalog"

        # 2. Forced close with one failed deliverable MUST record catalog.verified=False even if another step PASSed
        sid_f = "sw-sl-fail"
        bus.scope_open(conn, root_swarm_id=sid_f, owner_session="owner-f", tier="B", vision_anchor={"goal": "Partial fail"})
        bus.roster_upsert(conn, sid_f, "coder-f", role_name="coder", role_profile="coder")
        bus.roster_upsert(conn, sid_f, "ver-f", role_name="verifier", role_profile="verifier")
        s_ok = bus.step_create(conn, sid_f, "ok-step", role_profile="coder", requires_verdict=True)
        s_bad = bus.step_create(conn, sid_f, "bad-step", role_profile="coder", requires_verdict=True)
        conn.execute("UPDATE steps SET child_session='coder-f', status='waiting' WHERE scope_id=? AND step_id=?", (sid_f, s_ok))
        conn.commit()
        bus.artifact_add(conn, sid_f, "coder-f", "delta", type_value="delta", body="ok", step_id=s_ok, attempt=1)
        bus.verdict_record(conn, sid_f, s_ok, 1, "ver-f", "PASS", body="ok")
        conn.execute("UPDATE steps SET child_session='coder-f', status='failed' WHERE scope_id=? AND step_id=?", (sid_f, s_bad))
        conn.commit()
        cres = bus.scope_close(conn, sid_f, closed_by="owner-f", force=True)
        assert cres["verified"] is False
        lineage.catalog_sync_scope(conn, sid_f, state="closed")
        row_f = lineage.catalog_get(sid_f, base_db_path=str(tmp_path / "swarm.db"))
        assert row_f is not None
        assert bool(row_f["verified"]) is False, "catalog.verified must honor close_capsule_json.verified=False"
    finally:
        conn.close()


def test_verdict_advisories_non_blocking_on_pass_and_convergence_signal_on_pass2(tmp_path: pathlib.Path, monkeypatch) -> None:

    assert "advisories" in schemas._REVIEW_VERDICT_PROPS["verdict_data"]["description"]
    assert len(json.dumps(schemas.ALL_SCHEMAS)) <= 14000

    # Advisories / minor_nits must NEVER trip obligation_falsification_gate
    gate = verification.obligation_falsification_gate(
        {"target": "step-1", "status": "PASS", "advisories": ["Consider tighter button padding", "Typo in comment"]}
    )
    assert gate["ok"] is True

    monkeypatch.setenv("HERMES_SWARM_DB_PATH", str(tmp_path / "swarm.db"))
    conn = bus.connect(tmp_path / "swarm.db")
    try:
        sid = "sw-sl-conv"
        bus.scope_open(conn, root_swarm_id=sid, owner_session="owner-1", tier="B", vision_anchor={"goal": "Convergence test"})
        bus.roster_upsert(conn, sid, "builder-1", role_name="builder", role_profile="coder")
        bus.roster_upsert(conn, sid, "judge-1", role_name="verifier", role_profile="verifier")
        s1 = bus.step_create(conn, sid, "deliverable", role_profile="coder", requires_verdict=True)
        conn.execute("UPDATE steps SET child_session='builder-1', status='waiting' WHERE scope_id=? AND step_id=?", (sid, s1))
        conn.commit()
        bus.artifact_add(conn, sid, "builder-1", "delta", type_value="delta", body="v1", step_id=s1, attempt=1)

        # PASS with advisories preserves them without blocking PASS
        vres = bus.verdict_record(
            conn,
            sid,
            s1,
            1,
            "judge-1",
            "PASS",
            body="All acceptance criteria met",
            verdict_data={"advisories": ["Optional polish: align table headers"]},
        )
        assert vres["ok"] is True
        assert vres["verdict"] == "PASS"
        assert vres.get("advisories") == ["Optional polish: align table headers"]

        # Repeated FAILs (>=2) emit non-blocking convergence_advisory in hive_submit return
        s2 = bus.step_create(conn, sid, "retry-target", role_profile="coder", requires_verdict=True)
        conn.execute("UPDATE steps SET child_session='builder-1', status='waiting' WHERE scope_id=? AND step_id=?", (sid, s2))
        conn.commit()
        bus.artifact_add(conn, sid, "builder-1", "delta", type_value="delta", body="a1", step_id=s2, attempt=1)
        bus.verdict_record(conn, sid, s2, 1, "judge-1", "FAIL", body="blocking bug 1", verdict_data={"falsifier": "test_x failed"})
        bus.step_retry_or_freeze(conn, sid, s2, reason="fix bug 1")
        conn.execute("UPDATE steps SET child_session='builder-1', status='waiting' WHERE scope_id=? AND step_id=?", (sid, s2))
        conn.commit()
        bus.artifact_add(conn, sid, "builder-1", "delta", type_value="delta", body="a2", step_id=s2, attempt=2)

        sj = bus.step_create(conn, sid, "verify-target", role_profile="verifier", requires_verdict=False)
        conn.execute("UPDATE steps SET child_session='judge-1', status='active' WHERE scope_id=? AND step_id=?", (sid, sj))
        conn.commit()
        out = json.loads(
            tools.hive_submit(
                {
                    "scope_id": sid,
                    "step_id": sj,
                    "target_step_id": s2,
                    "outcome": "fail",
                    "summary": "blocking bug 2 still present",
                    "verdict_data": {"falsifier": "test_y failed"},
                },
                session_id="judge-1",
            )
        )
        assert out["ok"] is True
        assert out["verdict"] == "FAIL"
        assert out.get("convergence_advisory") is True
        assert int(out.get("review_pass") or 0) >= 2
    finally:
        conn.close()


def test_completed_scope_with_cancel_word_in_summary_and_skipped_step_is_not_cancelled(tmp_path: pathlib.Path) -> None:
    board_state = load("board_state")
    steps_overview = load("_board.steps_overview")

    # Deliverable summary containing words like "cancel", "killed", "aborted" must NEVER flip a closed scope to cancelled.
    assert steps_overview._is_scope_cancelled({
        "state": "closed",
        "closed_by": "coord-session-1",
        "closed_ts": 1700000000.0,
        "summary": "Delivered order API with build queues + cancel button and aborted-request retry handling.",
    }) is False
    # Canonical cancelled state / closed_by still returns True.
    assert steps_overview._is_scope_cancelled({"state": "cancelled", "closed_by": "user_stop", "summary": "ok"}) is True
    assert steps_overview._is_scope_cancelled({"state": "closed", "closed_by": "user_stop", "summary": "ok"}) is True

    conn = bus.connect(tmp_path / "swarm.db")
    try:
        sid = "sw-sl-notcanc"
        bus.scope_open(conn, root_swarm_id=sid, owner_session="owner-1", tier="B", vision_anchor={"goal": "Build order manager"})
        bus.roster_upsert(conn, sid, "coord-1", role_name="coordinator", role_profile="coordinator")
        bus.roster_upsert(conn, sid, "dev-1", role_name="dev", role_profile="coder")
        bus.roster_upsert(conn, sid, "ver-1", role_name="verifier", role_profile="verifier")
        s1 = bus.step_create(conn, sid, "order-api", role_profile="coder", requires_verdict=True)
        s2 = bus.step_create(conn, sid, "old-critic", role_profile="critic", requires_verdict=False)
        s3 = bus.step_create(conn, sid, "final-verify", role_profile="verifier", requires_verdict=False)
        conn.execute("UPDATE steps SET child_session='dev-1', status='waiting' WHERE scope_id=? AND step_id=?", (sid, s1))
        conn.execute("UPDATE steps SET child_session='ver-1', status='skipped' WHERE scope_id=? AND step_id=?", (sid, s2))
        conn.execute("UPDATE steps SET child_session='ver-1', status='done' WHERE scope_id=? AND step_id=?", (sid, s3))
        conn.commit()
        bus.artifact_add(conn, sid, "dev-1", "delta", type_value="delta", body="done", step_id=s1, attempt=1)
        bus.verdict_record(conn, sid, s1, 1, "ver-1", "PASS", body="all checks pass")
        bus.scope_close(
            conn,
            sid,
            closed_by="coord-1",
            summary="Shipped order manager with create/update/cancel endpoints.",
        )
        st = board_state.state_payload(conn, sid)
        assert st["status"]["run_status"] == "closed"
        assert st["status"]["scope_cancelled"] is False
        assert st["overview"]["scope_cancelled"] is False
        assert st["overview"]["mission_phase"]["current"] == "shipped"
        assert all(w["state"] == "done" and w["scope_cancelled"] is False for w in st["overview"]["workstreams"])
    finally:
        conn.close()
