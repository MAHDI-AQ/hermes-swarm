"""6.0 — the escalation ladder: one hop up, with a holder and a record of attempts.

The ladder is the topology read backwards: a lane asks its parent, the
coordinator asks the primary, the primary asks the owner. The point is not the
message — mail already exists — it is that an escalation has exactly one holder
at a time, is visible while it is open, and carries what each level already
tried so nobody is asked the same question twice.
"""

from __future__ import annotations

import json

from _kit import load as _load


def _wired(tmp_path, monkeypatch):
    tools, bus = _load("tools"), _load("bus")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "t.db"))
    return tools, bus, bus.connect(str(tmp_path / "t.db"))


def _ladder(conn, bus):
    """owner <- chat-a (primary) <- coord <- lane-a (worker)."""
    bus.ensure_swarm(conn, "chat-a")
    bus.register_child(conn, "chat-a", "coord", "sa-0", "coordinator", "run the wave", "coordinator", "chat-a")
    bus.register_child(conn, "chat-a", "lane-a", "sa-1", "backend", "slice", "leaf", "coord")
    bus.register_slot(conn, "chat-a", "backend", goal="do the slice")
    bus.claim_slot(conn, "chat-a", "lane-a", "backend")
    conn.commit()


def test_a_worker_escalates_one_rank_and_its_step_waits(tmp_path, monkeypatch):
    tools, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        _ladder(conn, bus)
        out = json.loads(
            tools.hive_escalate(
                {"action": "open", "question": "two specs conflict, which wins?", "tried": "read both"},
                session_id="lane-a",
            )
        )
        step = bus.step_for_session(conn, "chat-a", "lane-a")
    finally:
        conn.close()
    assert out["ok"] is True
    assert out["escalation"]["holder"] == "coord"  # one rank up, never the primary
    assert step["status"] == "waiting"


def test_the_primary_resolves_and_the_answer_reaches_the_asker(tmp_path, monkeypatch):
    tools, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        _ladder(conn, bus)
        esc = json.loads(
            tools.hive_escalate({"action": "open", "question": "which spec?"}, session_id="lane-a")
        )["escalation"]
        out = json.loads(
            tools.hive_escalate(
                {"action": "resolve", "id": esc["id"], "answer": "the newer one wins"},
                session_id="chat-a",
            )
        )
        step = bus.step_for_session(conn, "chat-a", "lane-a")
        mail = conn.execute(
            "SELECT kind, body, to_child FROM messages WHERE kind='directive' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    assert out["ok"] is True and out["escalation"]["state"] == "resolved"
    assert step["status"] == "active"  # the lane can work again
    assert mail["body"] == "the newer one wins" and mail["to_child"] == "lane-a"


def test_a_stranger_cannot_answer_someone_elses_escalation(tmp_path, monkeypatch):
    tools, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        _ladder(conn, bus)
        bus.register_child(conn, "chat-a", "lane-b", "sa-2", "api", "other", "leaf", "coord")
        esc = json.loads(
            tools.hive_escalate({"action": "open", "question": "which spec?"}, session_id="lane-a")
        )["escalation"]
        out = json.loads(
            tools.hive_escalate(
                {"action": "resolve", "id": esc["id"], "answer": "mine wins"}, session_id="lane-b"
            )
        )
    finally:
        conn.close()
    assert out["ok"] is False and "held by" in out["error"]


def test_a_holder_may_pass_it_up_carrying_what_was_tried(tmp_path, monkeypatch):
    tools, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        _ladder(conn, bus)
        esc = json.loads(
            tools.hive_escalate(
                {"action": "open", "question": "which spec?", "tried": "read both docs"},
                session_id="lane-a",
            )
        )["escalation"]
        up = json.loads(
            tools.hive_escalate(
                {"action": "up", "id": esc["id"], "tried": "asked the author, no answer"},
                session_id="coord",
            )
        )
    finally:
        conn.close()
    assert up["ok"] is True
    assert up["escalation"]["holder"] == "chat-a"
    tried = up["escalation"]["tried"]
    assert "read both docs" in tried and "asked the author" in tried


def test_list_shows_what_is_open_and_who_holds_it(tmp_path, monkeypatch):
    tools, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        _ladder(conn, bus)
        tools.hive_escalate({"action": "open", "question": "which spec?"}, session_id="lane-a")
        out = json.loads(tools.hive_escalate({"action": "list"}, session_id="chat-a"))
        hop = json.loads(tools.hive_escalate({"action": "list"}, session_id="lane-a"))["next_hop"]
    finally:
        conn.close()
    assert out["ok"] is True and len(out["open"]) == 1
    assert out["open"][0]["holder"] == "coord"
    assert hop == "coord"  # a lane always knows who it is waiting on


def test_the_owner_is_the_top_of_the_ladder(tmp_path, monkeypatch):
    bus, conn = _bus = None, None
    tools, bus, conn = _wired(tmp_path, monkeypatch)
    try:
        _ladder(conn, bus)
        assert bus.escalation_target(conn, "chat-a", "chat-a") == bus.OWNER
        assert bus.escalation_target(conn, "chat-a", "coord") == "chat-a"
        assert bus.escalation_target(conn, "chat-a", "lane-a") == "coord"
    finally:
        conn.close()
