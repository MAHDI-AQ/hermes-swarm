"""6.0 — the substrate: one timeline, artifacts that replace, steps that carry state.

Nothing user-visible happens in this release. What it buys is that the things
above it become *checkable*: a wave can be told apart from a bag of messages,
and a retried result cannot become two results.
"""

from __future__ import annotations

import sqlite3

from _kit import load as _load


def _bus(tmp_path, name: str = "t.db"):
    bus = _load("bus")
    return bus, bus.connect(str(tmp_path / name))


def _room(conn, bus, name: str = "chat-a", child: str = "lane-a") -> str:
    bus.ensure_swarm(conn, name)
    bus.register_child(conn, name, child, "sa-1", "backend", "goal", "leaf", name)
    return name


# ── one order across tables ─────────────────────────────────────────────────


def test_the_timeline_orders_talk_and_work_on_one_sequence(tmp_path):
    """A message, a tool call and an artifact must be comparable.

    Each table has its own rowid, so without a shared counter there is no way to
    say that the tool call happened *after* the message that asked for it — and
    a trajectory that cannot be ordered cannot be graded or replayed.
    """
    bus, conn = _bus(tmp_path)
    try:
        room = _room(conn, bus)
        bus.post(conn, room, "backend", "leaf", "progress", "start", "working", sender_session="lane-a")
        bus.record_event(conn, room, "lane-a", "terminal", "pytest -q", "ok")
        bus.flush_events(conn)
        bus.artifact_add(conn, room, "lane-a", "patch", "patch", "diff --git a b", step_id=1)
        bus.post(conn, room, "backend", "leaf", "task_done", "done", "shipped", sender_session="lane-a")

        rows = bus.trail_window(conn, room)
        assert [r["kind"] for r in rows] == ["message", "tool", "artifact", "message"]
        seqs = [r["seq"] for r in rows]
        assert seqs == sorted(seqs)
        assert len(set(seqs)) == len(seqs)
        assert {r["actor"] for r in rows} == {"lane-a"}
        assert bus.trail_head(conn, room) == seqs[-1]
    finally:
        conn.close()


def test_the_timeline_survives_a_reconnect(tmp_path):
    bus, conn = _bus(tmp_path)
    room = _room(conn, bus)
    bus.post(conn, room, "backend", "leaf", "progress", "a", "one", sender_session="lane-a")
    head = bus.trail_head(conn, room)
    conn.close()

    bus2, conn2 = _bus(tmp_path)
    try:
        assert bus2.trail_head(conn2, room) == head
        bus2.post(conn2, room, "backend", "leaf", "progress", "b", "two", sender_session="lane-a")
        later = bus2.trail_window(conn2, room, after=head)
        assert [r["detail"] for r in later] == ["progress"]
        assert later[0]["seq"] > head
    finally:
        conn2.close()


def test_the_counter_is_a_single_row(tmp_path):
    """A per-row counter would drift the moment two writers interleave."""
    bus, conn = _bus(tmp_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM counters").fetchone()[0] == 1
        room = _room(conn, bus)
        for i in range(3):
            bus.post(conn, room, "backend", "leaf", "progress", str(i), "x", sender_session="lane-a")
        assert conn.execute("SELECT n FROM counters").fetchone()[0] >= 3
    finally:
        conn.close()


# ── artifacts: typed output, replace on retry ───────────────────────────────


def test_a_retried_result_replaces_instead_of_doubling(tmp_path):
    """Resume-after-crash is the documented way to get two of one artifact."""
    bus, conn = _bus(tmp_path)
    try:
        room = _room(conn, bus)
        first = bus.artifact_add(conn, room, "lane-a", "report", "report", "v1", step_id=1)
        second = bus.artifact_add(conn, room, "lane-a", "report", "report", "v2", step_id=1)
        assert second["replaced"] is True
        assert second["id"] == first["id"]
        assert conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == 1
        assert bus.artifact_get(conn, room, "report", 1)["body"] == "v2"

        # A different attempt is a different fact, and must not overwrite.
        third = bus.artifact_add(conn, room, "lane-a", "report", "report", "v3", step_id=1, attempt=2)
        assert third["id"] != first["id"]
        assert conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == 2
    finally:
        conn.close()


def test_artifacts_are_typed_and_bounded(tmp_path):
    bus, conn = _bus(tmp_path)
    try:
        room = _room(conn, bus)
        try:
            bus.artifact_add(conn, room, "lane-a", "x", "not-a-type", "body")
        except ValueError as exc:
            assert "artifact type" in str(exc)
        else:  # pragma: no cover
            raise AssertionError("an unknown artifact type must be refused")
        try:
            bus.artifact_add(conn, room, "lane-a", "x", "result", "y" * (bus.MAX_ARTIFACT_BODY + 1))
        except ValueError as exc:
            assert "write it to a file" in str(exc)
        else:  # pragma: no cover
            raise AssertionError("an oversized body must be refused")
    finally:
        conn.close()


# ── an older database is widened, not replaced ──────────────────────────────


def test_an_older_room_is_widened_in_place(tmp_path):
    """The installed plugin keeps its database; a migration must be in-place.

    This builds the pre-6.0 shape of the three tables that gain columns and
    asserts the room still opens, keeps its rows, and gains the new ones.
    """
    path = tmp_path / "old.db"
    raw = sqlite3.connect(str(path))
    raw.executescript(
        """
        CREATE TABLE swarms (
            swarm_id TEXT PRIMARY KEY, parent_session TEXT NOT NULL,
            parent_turn TEXT NOT NULL, created_ts REAL NOT NULL
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, swarm_id TEXT NOT NULL,
            sender TEXT NOT NULL, sender_session TEXT NOT NULL DEFAULT '',
            sender_role TEXT, kind TEXT NOT NULL, subject TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL, to_child TEXT, ts REAL NOT NULL
        );
        CREATE TABLE slots (
            swarm_id TEXT NOT NULL, slot_id INTEGER PRIMARY KEY AUTOINCREMENT,
            role TEXT NOT NULL DEFAULT '', goal TEXT NOT NULL DEFAULT '',
            brief TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending',
            child_session TEXT, created_ts REAL NOT NULL, claimed_ts REAL
        );
        INSERT INTO swarms VALUES('old', 'chat-old', 'turn-1', 1.0);
        INSERT INTO slots(swarm_id, role, created_ts) VALUES('old', 'backend', 1.0);
        INSERT INTO messages(swarm_id, sender, kind, body, ts)
            VALUES('old', 'backend', 'progress', 'legacy mail', 1.0);
        """
    )
    raw.commit()
    raw.close()

    bus, conn = _bus(tmp_path, "old.db")
    try:
        slot_cols = {r["name"] for r in conn.execute("PRAGMA table_info(slots)")}
        assert {"kind", "outputs", "gate", "attempt", "lane_key", "started_ts", "ended_ts"} <= slot_cols
        msg_cols = {r["name"] for r in conn.execute("PRAGMA table_info(messages)")}
        assert "trail_seq" in msg_cols
        swarm_cols = {r["name"] for r in conn.execute("PRAGMA table_info(swarms)")}
        assert {"template", "goal", "acceptance", "max_members"} <= swarm_cols
        claim_cols = {r["name"] for r in conn.execute("PRAGMA table_info(claims)")}
        assert {"lease_gen", "heartbeat_ts", "trail_seq"} <= claim_cols

        # The old rows are still there and still readable.
        row = conn.execute("SELECT kind, attempt FROM slots WHERE swarm_id='old'").fetchone()
        assert (row["kind"], row["attempt"]) == ("lane", 1)
        assert conn.execute("SELECT COUNT(*) FROM messages WHERE swarm_id='old'").fetchone()[0] == 1

        # New writes get a timeline position; the legacy row simply has none.
        bus.post(conn, "old", "backend", "leaf", "progress", "new", "after the migration")
        assert bus.trail_head(conn, "old") >= 1
    finally:
        conn.close()
