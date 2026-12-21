"""Iteration 9 / v0.33.1 regression tests for Lane 9-B (_runner/wake_steer.py, commands.py, SKILL.md)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from _kit import load

bus = load("bus")
wake_steer = load("_runner.wake_steer")


def test_direct_wake_teammate_suppresses_post_done_builder_with_step_id_zero(tmp_path):
    conn = bus.connect(str(tmp_path / "w9b.db"))
    try:
        sc = bus.scope_open(conn, owner_session="owner-1", root_swarm_id="root-1", vision_anchor="w9b")
        sid = sc["scope_id"]
        cs = "shell-sess"
        bus.roster_upsert(conn, sid, cs, role_name="shell", role_profile="coder", state="waiting")
        st_id = bus.step_create(conn, sid, name="shell", role_profile="coder", work_packet={"objective": "shell"})
        conn.execute("UPDATE steps SET child_session=?, status='done' WHERE scope_id=? AND step_id=?", (cs, sid, st_id))
        conn.execute("UPDATE roster SET pending_wake=1 WHERE scope_id=? AND child_session=?", (sid, cs))
        conn.commit()

        # Peer plain info chatter with step_id=0 MUST be suppressed directly in _wake_teammate_impl.
        m_info = bus.post_msg(conn, sid, "ui-sess", "ui", "info", "@shell fyi done", to_session=cs)
        conn.commit()
        res_info = wake_steer.wake_teammate(
            "root-1", sid, cs, "Unread @mentions arrived", conn=conn, by_session="ui-sess", ticket=m_info
        )
        assert res_info["ok"] is True
        assert res_info["woke"] is False
        assert res_info.get("suppressed") is True
        assert res_info["reason"] == "terminal_step_no_directive"
        row = conn.execute("SELECT pending_wake FROM roster WHERE scope_id=? AND child_session=?", (sid, cs)).fetchone()
        assert int(row["pending_wake"] or 0) == 0

        # A real steer directive MUST still pass suppression and proceed to wake.
        m_steer = bus.post_msg(conn, sid, "owner-1", "primary", "steer", "@shell tweak title", to_session=cs)
        conn.commit()
        res_steer = wake_steer.wake_teammate(
            "root-1", sid, cs, "Please tweak title", conn=conn, by_session="owner-1", ticket=m_steer
        )
        assert res_steer.get("suppressed") is not True
    finally:
        conn.close()


def test_direct_wake_teammate_allows_reassign_and_never_suppresses_coordinator(tmp_path):
    conn = bus.connect(str(tmp_path / "w9b_c.db"))
    try:
        sc = bus.scope_open(conn, owner_session="owner-1", root_swarm_id="root-1", vision_anchor="w9b_c")
        sid = sc["scope_id"]
        bus.roster_upsert(conn, sid, "coord-1", role_name="coordinator", role_profile="coordinator", state="waiting")
        st_c = bus.step_create(conn, sid, name="coord", role_profile="coordinator", work_packet={"objective": "lead"})
        conn.execute("UPDATE steps SET child_session='coord-1', status='done' WHERE scope_id=? AND step_id=?", (sid, st_c))
        conn.commit()
        res_c = wake_steer.wake_teammate(
            "root-1", sid, "coord-1", "Teammate finished", conn=conn, by_session="sim-1", reason="notify"
        )
        assert res_c.get("suppressed") is not True

        bus.roster_upsert(conn, sid, "b-1", role_name="builder", role_profile="coder", state="waiting")
        st_b = bus.step_create(conn, sid, name="b", role_profile="coder", work_packet={"objective": "build"})
        conn.execute("UPDATE steps SET child_session='b-1', status='done' WHERE scope_id=? AND step_id=?", (sid, st_b))
        conn.commit()
        res_r = wake_steer.wake_teammate(
            "root-1", sid, "b-1", "Reassigned follow-up", conn=conn, by_session="coord-1", reason="reassigned"
        )
        assert res_r.get("suppressed") is not True
    finally:
        conn.close()


def test_coordinator_wake_coalesces_across_senders_and_stale_directives(tmp_path):
    conn = bus.connect(str(tmp_path / "cw9b.db"))
    try:
        sc = bus.scope_open(conn, owner_session="owner-1", root_swarm_id="root-1", vision_anchor="cw9b")
        sid = sc["scope_id"]
        bus.roster_upsert(conn, sid, "coord-1", role_name="coordinator", role_profile="coordinator", state="waiting")
        # Seed an old directive ALREADY covered by last_wake_seq=5.
        m_old = bus.post_msg(conn, sid, "sim-1", "sim", "need_decision", "@coordinator old question", to_session="coord-1")
        conn.execute("UPDATE roster SET last_wake_seq=? WHERE scope_id=? AND child_session='coord-1'", (m_old, sid))
        conn.commit()

        with wake_steer._COORD_WAKE_LOCK:
            wake_steer._RECENT_COORD_WAKES.clear()

        wakes = []
        with patch.object(wake_steer, "wake_teammate", side_effect=lambda *a, **kw: wakes.append(kw) or {"ok": True, "woke": True}):
            # Wake 1 from sim-1
            r1 = wake_steer.notify_owner_or_wake(
                conn, "root-1", sid, "coord-1", "sim update", by_session="sim-1", audience="coordinator"
            )
            assert r1["ok"] is True and r1.get("coalesced") is not True
            # Wake 2 from a DIFFERENT sender (render-1) inside coalesce window MUST coalesce!
            r2 = wake_steer.notify_owner_or_wake(
                conn, "root-1", sid, "coord-1", "render update", by_session="render-1", audience="coordinator"
            )
            assert r2["ok"] is True and r2.get("coalesced") is True
            # Wake 3 with a genuinely NEWER directive (id > last_wake_seq) MUST bypass coalescing!
            m_new = bus.post_msg(conn, sid, "owner-1", "primary", "steer", "@coordinator pivot now", to_session="coord-1")
            conn.commit()
            assert m_new > m_old
            r3 = wake_steer.notify_owner_or_wake(
                conn, "root-1", sid, "coord-1", "pivot now", by_session="owner-1", audience="coordinator", ticket=m_new
            )
            assert r3["ok"] is True and r3.get("coalesced") is not True
            assert len(wakes) == 2
    finally:
        conn.close()


def test_commands_and_skill_do_not_advertise_invalid_mode_coordinator():
    root = Path(__file__).resolve().parents[1]
    cmd_txt = (root / "commands.py").read_text(encoding="utf-8")
    skill_txt = (root / "skills" / "swarm" / "SKILL.md").read_text(encoding="utf-8")
    assert "mode='coordinator'" not in cmd_txt
    assert 'mode="coordinator"' not in cmd_txt
    assert "mode='coordinator'" not in skill_txt
    assert 'mode="coordinator"' not in skill_txt
    assert "coordinator_opt_in=True" in cmd_txt
    assert "coordinator_opt_in=True" in skill_txt
