"""6.0 — routing from the text, and a parked lane that is not a stalled lane.

Both come from reading the reference implementation rather than from taste:

- there, address is written in the message (@name / @all / @#channel) and parsed
  by one pure function, so an agent never needs a separate addressing API;
- there, a waiting agent is *free* — a park is healthy. Ours alarmed on it, which
  is the false positive that teaches everyone to ignore the alarm.
"""

from __future__ import annotations

import json

from _kit import load as _load


def _wired(tmp_path, monkeypatch):
    tools, bus = _load("tools"), _load("bus")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "t.db"))
    return tools, bus, bus.connect(str(tmp_path / "t.db"))


def _bare(tmp_path):
    bus = _load("bus")
    return bus, bus.connect(str(tmp_path / "t.db"))


def _room(conn, bus):
    bus.ensure_swarm(conn, "chat-a")
    bus.register_child(conn, "chat-a", "coord", "sa-0", "coordinator", "run it", "coordinator", "chat-a")
    bus.register_child(conn, "chat-a", "lane-a", "sa-1", "backend", "slice", "leaf", "coord")
    bus.register_child(conn, "chat-a", "lane-b", "sa-2", "api", "other", "leaf", "coord")
    conn.commit()


# ── routing lives in the text ───────────────────────────────────────────────


def test_a_named_lane_is_the_addressee(tmp_path):
    bus, conn = _bare(tmp_path)
    try:
        _room(conn, bus)
        bus.post(conn, "chat-a", "coord", "coordinator", "directive", "", "@backend please check the loader")
        row = conn.execute("SELECT to_child, channel FROM messages ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    assert row["to_child"] == "lane-a"


def test_a_named_channel_routes_the_post(tmp_path):
    bus, conn = _bare(tmp_path)
    try:
        _room(conn, bus)
        bus.post(conn, "chat-a", "coord", "coordinator", "progress", "", "@#db the index is rebuilt")
        row = conn.execute("SELECT channel FROM messages ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    assert row["channel"] == "db"


def test_at_all_stays_a_broadcast(tmp_path):
    bus, conn = _bare(tmp_path)
    try:
        _room(conn, bus)
        bus.post(conn, "chat-a", "coord", "coordinator", "directive", "", "@all stand down after this")
        row = conn.execute("SELECT to_child FROM messages ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    assert row["to_child"] is None  # not addressed to one lane


def test_an_email_is_not_a_mention_and_a_group_rings_every_copy(tmp_path):
    bus = _load("bus")
    names = {"parser": "s-parser", "parser-1": "s-p1", "parser-2": "s-p2", "backend": "s-b"}
    assert bus.parse_mentions("write to me@example.com", names)[0] == []
    named, broadcast, channel = bus.parse_mentions("@parser-1 and @parser-2 go", names)
    assert sorted(named) == ["s-p1", "s-p2"] and broadcast is False and channel == ""
    group, _, _ = bus.parse_mentions("@parser go", {"parser-1": "s-p1", "parser-2": "s-p2"})
    assert sorted(group) == ["s-p1", "s-p2"]


# ── a waiting lane is parked, not stalled ───────────────────────────────────


def test_a_lane_waiting_on_an_answer_is_not_a_stall(tmp_path, monkeypatch):
    """The reference system parks for free; alarming on that is the false alarm."""
    _, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        _room(conn, bus)
        bus.register_slot(conn, "chat-a", "backend", goal="slice")
        bus.claim_slot(conn, "chat-a", "lane-a", "backend")
        bus.escalate(conn, "chat-a", asked_by="lane-a", question="which spec?", step_id=1)
        now = bus._now()
        conn.execute(
            "UPDATE roster SET last_seen_ts=?, started_ts=? WHERE child_session IN ('lane-a','lane-b')",
            (now - 2000, now - 2000),
        )
        conn.commit()
        members = {m["child_session"]: m for m in bus.status(conn, "chat-a")["roster"]}
    finally:
        conn.close()
    parked = members["lane-a"]
    assert parked["parked"] is True
    assert parked["stalled"] is False and parked["stall_level"] == ""
    # A quiet lane that is *not* waiting is still a stall.
    assert members["lane-b"]["stalled"] is True


def test_wake_mode_defaults_from_the_step_kind(tmp_path, monkeypatch):
    _, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        _room(conn, bus)
        bus.register_slot(conn, "chat-a", "backend", goal="slice")
        bus.claim_slot(conn, "chat-a", "lane-a", "backend")
        bus.register_slot(conn, "chat-a", "judge", goal="review")
        conn.execute("UPDATE slots SET kind='gate' WHERE slot_id=2")
        conn.commit()
        members = {m["child_session"]: m for m in bus.status(conn, "chat-a")["roster"]}
    finally:
        conn.close()
    assert members["lane-a"]["wake_mode"] == "mentions"  # a lane wants to be named
    assert members["coord"]["wake_mode"] == "mentions"


# ── finishing with unread mail says so ─────────────────────────────────────


def test_completing_a_step_with_unread_mail_warns(tmp_path, monkeypatch):
    tools, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        _room(conn, bus)
        bus.register_slot(conn, "chat-a", "backend", goal="slice")
        conn.execute("UPDATE slots SET gate=? WHERE slot_id=1", ('{"kind":"artifact"}',))
        bus.claim_slot(conn, "chat-a", "lane-a", "backend")
        bus.artifact_add(conn, "chat-a", "lane-a", "result", "result", "done", step_id=1)
        bus.post(
            conn, "chat-a", "coord", "coordinator", "question", "spec?", "@backend which spec wins?"
        )
        out = json.loads(tools.hive_step({"action": "complete"}, session_id="lane-a"))
    finally:
        conn.close()
    assert out["ok"] is True
    assert out["warning"] and "unread" in out["warning"]
