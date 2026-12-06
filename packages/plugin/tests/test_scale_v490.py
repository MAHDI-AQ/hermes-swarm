"""4.9.0 — scale and cost: what a swarm costs the machine running it.

Measured, not asserted by vibes:

- the store runs WAL + ``synchronous=NORMAL`` with a capped journal;
- tool events are batched (20 rows or 2 s) instead of one commit per child tool
  call, and every read of the ring flushes first;
- the delegation ceiling is read from config, and ``budget`` says which source
  won;
- retention archives a room to JSONL before trimming it, caps notes per room,
  drops a retired lane's event ring, and compacts a bloated file.
"""

from __future__ import annotations

import json
import sqlite3
import time

from _kit import load as _load


def _bus(tmp_path):
    bus = _load("bus")
    return bus, bus.connect(str(tmp_path / "t.db"))


def _room(conn, bus, name: str = "chat-a", child: str = "lane-a") -> str:
    bus.ensure_swarm(conn, name)
    bus.register_child(conn, name, child, "sa-1", "backend", "goal", "leaf", name)
    return name


# ── the store's pragmas ─────────────────────────────────────────────────────


def test_the_store_is_normal_synchronous_with_a_capped_journal(tmp_path):
    bus, conn = _bus(tmp_path)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        # 1 == NORMAL, 2 == FULL. FULL bought latency, not safety, for a bus.
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1
        assert conn.execute("PRAGMA journal_size_limit").fetchone()[0] == bus.JOURNAL_SIZE_LIMIT
    finally:
        conn.close()


# ── event batching ─────────────────────────────────────────────────────────


def test_tool_events_are_batched_and_a_read_flushes_first(tmp_path):
    bus, conn = _bus(tmp_path)
    try:
        room = _room(conn, bus)
        for i in range(5):
            bus.record_event(conn, room, "lane-a", "read_file", f"f{i}.py", "ok")
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0, "committed per call"

        # a reader must never see a stale window
        assert len(bus.trace_for(conn, room)) == 5
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 5
    finally:
        conn.close()


def test_twenty_events_flush_by_themselves(tmp_path):
    bus, conn = _bus(tmp_path)
    try:
        room = _room(conn, bus)
        for i in range(bus.EVENT_FLUSH_AT):
            bus.record_event(conn, room, "lane-a", "terminal", f"cmd {i}", "ok")
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == bus.EVENT_FLUSH_AT
    finally:
        conn.close()


def test_the_ring_stays_bounded_across_flushes(tmp_path):
    bus, conn = _bus(tmp_path)
    try:
        room = _room(conn, bus)
        for i in range(bus.EVENT_RING * 3):
            bus.record_event(conn, room, "lane-a", "read_file", f"f{i}.py", "ok")
            if i % bus.EVENT_FLUSH_AT == 0:
                bus.flush_events(conn)
        bus.flush_events(conn)
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] <= bus.EVENT_RING
    finally:
        conn.close()


# ── budget truth ───────────────────────────────────────────────────────────


def test_budget_publishes_the_host_ceiling_and_its_source(tmp_path, monkeypatch):
    bus, conn = _bus(tmp_path)
    init = _load("__init__")

    class Ctx:
        def __init__(self, delegation):
            self.delegation = delegation

        def get_config(self, key, default=None):
            return self.delegation if key == "delegation" else default

    try:
        room = _room(conn, bus)
        init._apply_limits(Ctx({"max_concurrent_children": 4, "max_spawn_depth": 3}))
        budget = bus.budget(conn, room)
        assert budget["children_max"] == 4 and budget["workers_max"] == 3
        assert budget["spawn_depth"] == 3 and budget["limits_source"] == "config"
        assert bus.DEPTH_LIMIT == 3

        # an unreadable config falls back to the documented 6 / 2 and says so
        init._apply_limits(Ctx(None))
        assert bus.budget(conn, room)["limits_source"] == "fallback"
        assert bus.budget(conn, room)["children_max"] == 6
    finally:
        bus.set_limits(children_max=6, spawn_depth=2, source="fallback")
        conn.close()


# ── retention ──────────────────────────────────────────────────────────────


def _backdate(conn, room: str, days: int) -> None:
    conn.execute(
        "UPDATE swarms SET created_ts = ? WHERE swarm_id=?",
        (time.time() - days * 86400, room),
    )
    conn.commit()


def test_a_room_past_its_ttl_is_archived_then_trimmed(tmp_path, monkeypatch):
    bus, conn = _bus(tmp_path)
    try:
        room = _room(conn, bus)
        for i in range(4):
            bus.post(conn, room, "backend", "leaf", "finding", f"s{i}", f"body {i}", None,
                     sender_session="lane-a")
        bus.note_set(conn, room, "conclusion", "kept in the archive", "lane-a")
        _backdate(conn, room, bus.DEFAULT_ROOM_TTL_DAYS + 1)

        out = bus.retention_pass(conn, force=True)

        assert out["rooms"] == 1 and out["archived"][0]["messages"] == 4
        archive = tmp_path / bus.ARCHIVE_DIRNAME / f"{room}.jsonl"
        assert archive.is_file()
        rows = [json.loads(line) for line in archive.read_text(encoding="utf-8").splitlines()]
        assert [r["type"] for r in rows].count("message") == 4
        assert any(r["type"] == "note" and r["key"] == "conclusion" for r in rows)
        assert conn.execute("SELECT COUNT(*) FROM messages WHERE swarm_id=?", (room,)).fetchone()[0] == 0
        # the room itself survives: a trimmed room is still a room
        assert conn.execute("SELECT COUNT(*) FROM swarms WHERE swarm_id=?", (room,)).fetchone()[0] == 1
    finally:
        conn.close()


def test_a_room_inside_its_ttl_is_untouched(tmp_path, monkeypatch):
    bus, conn = _bus(tmp_path)
    try:
        room = _room(conn, bus)
        bus.post(conn, room, "backend", "leaf", "finding", "s", "body", None, sender_session="lane-a")
        out = bus.retention_pass(conn, force=True)
        assert out["rooms"] == 0
        assert conn.execute("SELECT COUNT(*) FROM messages WHERE swarm_id=?", (room,)).fetchone()[0] == 1
    finally:
        conn.close()


def test_notes_are_capped_per_room(tmp_path, monkeypatch):
    bus, conn = _bus(tmp_path)
    try:
        room = _room(conn, bus)
        for i in range(bus.NOTE_RETAIN + 15):
            bus.note_set(conn, room, f"k{i:03d}", f"v{i}", "lane-a")
        kept = conn.execute("SELECT COUNT(*) FROM notes WHERE swarm_id=?", (room,)).fetchone()[0]
        assert kept == bus.NOTE_RETAIN
        assert bus.note_get(conn, room, f"k{bus.NOTE_RETAIN + 14:03d}") is not None
        assert bus.note_get(conn, room, "k000") is None  # the oldest went first
    finally:
        conn.close()


def test_retiring_a_lane_drops_its_event_ring(tmp_path, monkeypatch):
    bus, conn = _bus(tmp_path)
    try:
        room = _room(conn, bus)
        for i in range(10):
            bus.record_event(conn, room, "lane-a", "read_file", f"f{i}", "ok")
        bus.flush_events(conn)
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 10
        bus.retire_member(conn, room, "lane-a", summary="done")
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    finally:
        conn.close()


def test_a_bloated_file_is_compacted(tmp_path, monkeypatch):
    bus, conn = _bus(tmp_path)
    try:
        room = _room(conn, bus)
        # enough rows that deleting them leaves a real freelist
        for i in range(400):
            conn.execute(
                "INSERT INTO messages(swarm_id, sender, kind, subject, body, ts)"
                " VALUES(?,?,?,?,?,?)",
                (room, "x", "finding", f"s{i}", "z" * 900, time.time()),
            )
        conn.commit()
        conn.execute("DELETE FROM messages")
        conn.commit()
        free = conn.execute("PRAGMA freelist_count").fetchone()[0]
        total = conn.execute("PRAGMA page_count").fetchone()[0]
        assert free / total > 0.2, (free, total)
        assert bus.vacuum_if_bloated(conn) is True
        assert conn.execute("PRAGMA freelist_count").fetchone()[0] == 0
    finally:
        conn.close()


def test_an_empty_store_is_not_vacuumed(tmp_path):
    bus, conn = _bus(tmp_path)
    try:
        assert bus.vacuum_if_bloated(conn) is False
    finally:
        conn.close()


def test_the_ttl_comes_from_config_and_needs_no_setup(tmp_path, monkeypatch):
    """The default is a behaviour, not a setting: 30 days with nothing configured."""
    bus = _load("bus")
    init = _load("__init__")

    class Ctx:
        def __init__(self, retention):
            self.retention = retention

        def get_config(self, key, default=None):
            if key == "delegation":
                return None
            return self.retention if key == "retention_days" else default

    try:
        assert bus.room_ttl_days() == bus.DEFAULT_ROOM_TTL_DAYS
        init._apply_limits(Ctx(7))
        assert bus.room_ttl_days() == 7
        init._apply_limits(Ctx(None))
        assert bus.room_ttl_days() == bus.DEFAULT_ROOM_TTL_DAYS
    finally:
        bus.set_retention_days(None)


def test_the_ttl_is_configurable_by_environment(tmp_path, monkeypatch):
    bus, _conn = _bus(tmp_path)
    monkeypatch.setenv(bus.ROOM_TTL_DAYS_ENV, "7")
    assert bus.room_ttl_days() == 7
    monkeypatch.setenv(bus.ROOM_TTL_DAYS_ENV, "0")
    assert bus.room_ttl_days() == 0
    monkeypatch.setenv(bus.ROOM_TTL_DAYS_ENV, "not a number")
    assert bus.room_ttl_days() == bus.DEFAULT_ROOM_TTL_DAYS
