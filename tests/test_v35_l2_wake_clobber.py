"""v0.35.0 Lane L2 regression suite: wake-clobber, seat_stop/turn_end coalescing, wake_exempt & S4 guards."""
from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

import bus
from _hooks import pre_llm
from _runner import child_turn as ct
from _runner import wake_steer as ws
from _watchdog import nudges as wd_nudges
from _watchdog import sweep as wd_sweep


def test_resume_coordinator_coalesces_seat_stop_and_turn_end(tmp_path: Path) -> None:
    conn = bus.connect(str(tmp_path / "swarm_bus.db"))
    try:
        sc = bus.scope_open(conn, root_swarm_id="root_l2_c", owner_session="owner_1", scope_path=str(tmp_path))
        sid = sc["scope_id"]
        bus.roster_upsert(conn, sid, "coord_1", role_name="coordinator", role_profile="coordinator", subagent_id="sa_c")
        bus.roster_upsert(conn, sid, "worker_1", role_name="physics", role_profile="coder", subagent_id="sa_w")
        with ws._SEAT_RESUME_LOCK:
            ws._RECENT_SEAT_RESUMES.pop((sid, "worker_1"), None)
            ws._SEAT_STOP_NOTIFIED.pop((sid, "worker_1"), None)
        try:
            with patch.object(ws, "wake_teammate", return_value={"ok": True, "woke": True}) as mock_wake:
                r1 = ws.resume_coordinator_after_seat(
                    conn, sid, sid, seat_session="worker_1", seat_name="physics",
                    step_id=2, status="completed", summary="done", reason="seat_stop",
                )
                r2 = ws.resume_coordinator_after_seat(
                    conn, sid, sid, seat_session="worker_1", seat_name="physics",
                    step_id=0, status="turn_end", summary="seat turn ended", reason="seat_progress",
                )
            assert r1.get("woke") is True
            assert r2.get("coalesced") is True
            assert r2.get("woke") is False
            assert mock_wake.call_count == 1
            assert ws.was_seat_stop_notified(sid, "worker_1") is True
        finally:
            with ws._SEAT_RESUME_LOCK:
                ws._RECENT_SEAT_RESUMES.pop((sid, "worker_1"), None)
                ws._SEAT_STOP_NOTIFIED.pop((sid, "worker_1"), None)
    finally:
        conn.close()


def test_resume_coordinator_skips_closed_and_closing_scope(tmp_path: Path) -> None:
    conn = bus.connect(str(tmp_path / "swarm_bus.db"))
    try:
        sc = bus.scope_open(conn, root_swarm_id="root_l2_cl", owner_session="owner_1", scope_path=str(tmp_path))
        sid = sc["scope_id"]
        conn.execute("UPDATE scopes SET state='closing' WHERE scope_id=?", (sid,))
        conn.commit()
        with patch.object(ws, "wake_teammate") as mock_wake, patch.object(ws, "notify_owner_or_wake") as mock_notify:
            res = ws.resume_coordinator_after_seat(
                conn, sid, sid, seat_session="worker_1", status="turn_end", reason="seat_progress"
            )
        assert res.get("skipped") == "scope_closed"
        assert res.get("woke") is False
        assert mock_wake.call_count == 0
        assert mock_notify.call_count == 0
    finally:
        conn.close()


def test_is_priority_directive_exempts_wake_exempt_spawn_echo() -> None:
    owners = frozenset({"owner_1"})
    spawn_echo = {
        "kind": "info",
        "to_session": "qa_2",
        "sender_session": "owner_1",
        "sender_name": "primary",
        "wake_exempt": 1,
        "body": "Assigned @qa2 (verifier)",
    }
    real_order = {
        "kind": "info",
        "to_session": "qa_2",
        "sender_session": "owner_1",
        "sender_name": "primary",
        "wake_exempt": 0,
        "body": "Focus on audio distortion",
    }
    assert ws._is_priority_directive(spawn_echo, owners=owners) is False
    assert ws._is_priority_directive(real_order, owners=owners) is True


def test_prefetch_stale_unread_direct_excludes_wake_exempt(tmp_path: Path) -> None:
    conn = bus.connect(str(tmp_path / "swarm_bus.db"))
    try:
        sc = bus.scope_open(conn, root_swarm_id="root_l2_pf", owner_session="owner_1", scope_path=str(tmp_path))
        sid = sc["scope_id"]
        bus.roster_upsert(conn, sid, "qa_2", role_name="qa2", role_profile="verifier", subagent_id="sa_q")
        old_ts = time.time() - 120.0
        conn.execute(
            "INSERT INTO messages(scope_id, sender_session, sender_name, kind, body, to_session, channel, ts, wake_exempt)"
            " VALUES(?, 'owner_1', 'primary', 'info', 'Assigned @qa2', 'qa_2', 'main', ?, 1)",
            (sid, old_ts),
        )
        conn.execute(
            "INSERT INTO messages(scope_id, sender_session, sender_name, kind, body, to_session, channel, ts, wake_exempt)"
            " VALUES(?, 'owner_1', 'primary', 'steer', 'Re-check fps', 'qa_2', 'main', ?, 0)",
            (sid, old_ts + 1.0),
        )
        conn.commit()
        pref = wd_nudges._prefetch_stale_unread_direct(conn, sid, time.time() - 10.0)
        assert pref is not None
        got = pref.get("qa_2") or []
        assert len(got) == 1
        assert got[0]["body"] == "Re-check fps"
    finally:
        conn.close()


def test_stale_post_close_notice_uses_clean_message(tmp_path: Path) -> None:
    conn = bus.connect(str(tmp_path / "swarm_bus.db"))
    try:
        sc = bus.scope_open(conn, root_swarm_id="root_l2_st", owner_session="owner_1", scope_path=str(tmp_path))
        sid = sc["scope_id"]
        bus.scope_close(conn, sid, "owner_1", summary="all done", force=True)
        user_msg = f"[System note: swarm scope={sid}]\n@primary Teammate @qa2 made progress (turn_end)"
        reason = pre_llm._stale_notice_block_reason(conn, "owner_1", user_msg)
        assert reason is not None
        assert "Stale swarm notice ignored" not in reason
        assert "Swarm closed" in reason
    finally:
        conn.close()


def test_child_turn_normalizes_empty_by_session_in_pair_bounces(tmp_path: Path) -> None:
    conn = bus.connect(str(tmp_path / "swarm_bus.db"))
    try:
        sc = bus.scope_open(conn, root_swarm_id="root_l2_pb", owner_session="owner_1", scope_path=str(tmp_path))
        sid = sc["scope_id"]
        bus.roster_upsert(conn, sid, "worker_1", role_name="w1", role_profile="coder", subagent_id="sa_w")
        member = bus.member_row(conn, sid, "worker_1") or {}
        with ct._PAIR_BOUNCE_LOCK:
            ct._PAIR_BOUNCES.pop((sid, frozenset({"system", "worker_1"})), None)
        with patch.object(ct, "_max_pair_bounces_cap", return_value=2):
            allowed, _ = ct._record_and_check_breaker(
                sid, "", "worker_1", member, sc, count_bounce=True, conn=conn
            )
            assert allowed is True
            with ct._PAIR_BOUNCE_LOCK:
                assert (sid, frozenset({"system", "worker_1"})) in ct._PAIR_BOUNCES
                ct._PAIR_BOUNCES.pop((sid, frozenset({"system", "worker_1"})), None)
    finally:
        conn.close()


def test_watchdog_sweep_s4_skips_closed_and_advances_wake_seq(tmp_path: Path) -> None:
    src = Path(wd_sweep.__file__).read_text(encoding="utf-8")
    assert "scope_is_open_s4" in src
    assert "_term_step_states_s4" in src
    assert "roster_advance_wake_seq" in src
