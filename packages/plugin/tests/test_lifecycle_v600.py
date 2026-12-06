"""6.0 — retire and wake, checked against what the close gate now demands.

Retirement used to mean "the roster says departed". Under 6.0 that is not enough:
a lane also holds claims, a step and possibly an escalation, and each of those
can wedge a wave or lock a file after the lane is gone.
"""

from __future__ import annotations

import json

from _kit import load as _load


def _wired(tmp_path, monkeypatch):
    tools, bus = _load("tools"), _load("bus")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "t.db"))
    return tools, bus, bus.connect(str(tmp_path / "t.db"))


def _room(conn, bus):
    """chat-a (primary) <- coord <- lane-a, with one step bound to lane-a."""
    bus.ensure_swarm(conn, "chat-a")
    bus.register_child(conn, "chat-a", "coord", "sa-0", "coordinator", "run it", "coordinator", "chat-a")
    bus.register_child(conn, "chat-a", "lane-a", "sa-1", "backend", "slice", "leaf", "coord")
    bus.register_slot(conn, "chat-a", "backend", goal="do the slice")
    conn.execute("UPDATE slots SET gate=? WHERE slot_id=1", ('{"kind":"artifact"}',))
    bus.claim_slot(conn, "chat-a", "lane-a", "backend")
    conn.commit()


def test_retiring_a_lane_releases_the_claim_it_held(tmp_path, monkeypatch):
    """Claims are keyed by session since 4.8; the legacy label list missed them."""
    _, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        _room(conn, bus)
        bus.claim(conn, "chat-a", "src/game.js", "lane-a", 600)
        assert bus.claim_conflicts(conn, "chat-a", "coord", ["src/game.js"])
        bus.retire_member(conn, "chat-a", "lane-a", "done")
        left = conn.execute("SELECT COUNT(*) FROM claims").fetchone()[0]
    finally:
        conn.close()
    assert left == 0


def test_retiring_a_lane_fails_its_open_step_so_the_wave_can_close(tmp_path, monkeypatch):
    tools, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        _room(conn, bus)
        refused = json.loads(tools.hive_close({}, session_id="chat-a"))
        bus.retire_member(conn, "chat-a", "lane-a", "gave up")
        step = bus.step_for_session(conn, "chat-a", "lane-a")
    finally:
        conn.close()
    assert refused["ok"] is False and "unfinished" in refused["error"]
    assert step["status"] == "failed"  # terminal, so it no longer holds the wave


def test_a_retired_lane_hands_its_escalation_one_rank_up(tmp_path, monkeypatch):
    _, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        _room(conn, bus)
        esc = bus.escalate(conn, "chat-a", asked_by="lane-a", question="which spec?", step_id=1)
        bus.retire_member(conn, "chat-a", "lane-a", "gave up")
        after = bus.escalation_get(conn, "chat-a", esc["id"])
    finally:
        conn.close()
    assert after["state"] == "open"
    assert after["holder"] == "coord"  # the next rank, not limbo


def test_a_stall_needs_fifteen_minutes_and_has_two_tiers(tmp_path, monkeypatch):
    """Alarming on a long model turn is how an alarm gets ignored."""
    _, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        _room(conn, bus)
        now = bus._now()
        def quiet(seconds):
            conn.execute(
                "UPDATE roster SET last_seen_ts=?, started_ts=? WHERE child_session='lane-a'",
                (now - seconds, now - seconds),
            )
            conn.commit()
            return next(m for m in bus.status(conn, "chat-a")["roster"] if m["child_session"] == "lane-a")
        warm = quiet(600)
        warn = quiet(1000)
        critical = quiet(2000)
    finally:
        conn.close()
    assert warm["stalled"] is False
    assert warn["stalled"] is True and warn["stall_level"] == "warn"
    assert critical["stall_level"] == "critical" and critical["stall_age_s"] >= 1000


def test_a_retired_name_is_reserved_for_good(tmp_path, monkeypatch):
    """A replacement is lane-2, never a reused lane name with a different history."""
    _, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        _room(conn, bus)
        bus.retire_member(conn, "chat-a", "lane-a", "done")
        again = bus.unique_name(conn, "chat-a", "backend")
    finally:
        conn.close()
    assert again == "backend-2"


def test_a_judgement_step_cannot_edit_what_it_judges(tmp_path, monkeypatch):
    tools, mod, bus = _load("tools"), _load("__init__"), _load("bus")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "t.db"))
    conn = bus.connect(str(tmp_path / "t.db"))
    try:
        bus.ensure_swarm(conn, "chat-a")
        bus.register_child(conn, "chat-a", "judge-1", "sa-9", "judge", "review", "leaf", "chat-a")
        bus.register_slot(conn, "chat-a", "judge", goal="review")
        conn.execute("UPDATE slots SET role_kind='gate' WHERE slot_id=1")
        bus.claim_slot(conn, "chat-a", "judge-1", "judge")
        blocked = mod._on_pre_tool_call(tool_name="write_file", args={"file_path": "src/x.js"}, session_id="judge-1")
        read_ok = mod._on_pre_tool_call(tool_name="read_file", args={"file_path": "src/x.js"}, session_id="judge-1")
    finally:
        conn.close()
    assert blocked and blocked["action"] == "block" and "does not edit" in blocked["message"]
    assert read_ok is None


def test_waking_a_failed_lane_reopens_its_step(tmp_path, monkeypatch):
    """A wake is putting the lane back to work, so its step comes back with it."""
    tools, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        _room(conn, bus)
        bus.step_set_status(conn, "chat-a", 1, "failed", "crashed")
        bus.set_state(conn, "chat-a", "lane-a", "idle", status="done")
        out = json.loads(tools.hive_wake({"member": "backend"}, session_id="coord"))
        step = bus.step_get(conn, "chat-a", 1)
    finally:
        conn.close()
    assert out["ok"] is True, out
    assert step["status"] == "active"
    assert step["attempt"] == 2  # the retry is counted, not hidden
