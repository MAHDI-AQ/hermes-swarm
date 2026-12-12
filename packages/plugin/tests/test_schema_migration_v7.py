"""Schema v7.0 and lossless v6 -> v7 migration + Windows path resolution tests."""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

import pytest
from _kit import load

store_schema = load("store_schema")
bus = load("bus")


V6_DDL = """
PRAGMA user_version = 6;
CREATE TABLE swarms (
    swarm_id TEXT PRIMARY KEY,
    owner_session TEXT DEFAULT '',
    goal TEXT DEFAULT '',
    created_ts REAL DEFAULT 0,
    closed_ts REAL,
    summary TEXT DEFAULT '',
    root_swarm_id TEXT DEFAULT '',
    parent_swarm_id TEXT DEFAULT '',
    tier TEXT DEFAULT 'B'
);
CREATE TABLE members (
    session_id TEXT PRIMARY KEY,
    swarm_id TEXT NOT NULL,
    name TEXT NOT NULL,
    role TEXT DEFAULT 'leaf',
    goal TEXT DEFAULT '',
    status TEXT DEFAULT 'active',
    parent_session TEXT DEFAULT '',
    cursor_seq INTEGER DEFAULT 0,
    last_steer_seq INTEGER DEFAULT 0,
    last_seen_ts REAL DEFAULT 0,
    subagent_id TEXT DEFAULT '',
    retired_ts REAL
);
CREATE TABLE messages (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    swarm_id TEXT NOT NULL,
    ts REAL DEFAULT 0,
    sender_session TEXT DEFAULT '',
    sender_name TEXT DEFAULT '',
    kind TEXT DEFAULT 'note',
    subject TEXT DEFAULT '',
    body TEXT DEFAULT '',
    to_session TEXT,
    channel TEXT DEFAULT 'main',
    acked_by_json TEXT DEFAULT '{}'
);
CREATE TABLE claims (
    swarm_id TEXT NOT NULL,
    item TEXT NOT NULL,
    holder_session TEXT NOT NULL,
    claimed_ts REAL DEFAULT 0,
    ttl_seconds INTEGER DEFAULT 600,
    PRIMARY KEY (swarm_id, item)
);
CREATE TABLE steps (
    step_id INTEGER PRIMARY KEY AUTOINCREMENT,
    swarm_id TEXT NOT NULL,
    name TEXT DEFAULT '',
    role TEXT DEFAULT 'coder',
    status TEXT DEFAULT 'ready',
    assigned_session TEXT DEFAULT '',
    depends_on_json TEXT DEFAULT '[]',
    created_ts REAL DEFAULT 0,
    ended_ts REAL,
    lane_key TEXT DEFAULT '',
    subagent_id TEXT DEFAULT ''
);
CREATE TABLE artifacts (
    artifact_id INTEGER PRIMARY KEY AUTOINCREMENT,
    swarm_id TEXT NOT NULL,
    step_id INTEGER DEFAULT 0,
    type TEXT DEFAULT 'note',
    path TEXT DEFAULT '',
    body TEXT DEFAULT '',
    created_ts REAL DEFAULT 0,
    author_session TEXT DEFAULT ''
);
CREATE TABLE wakes (
    wake_id INTEGER PRIMARY KEY AUTOINCREMENT,
    swarm_id TEXT NOT NULL,
    target_session TEXT NOT NULL,
    reason TEXT DEFAULT '',
    ts REAL DEFAULT 0
);
CREATE TABLE acked (
    seq INTEGER NOT NULL,
    session_id TEXT NOT NULL,
    ts REAL DEFAULT 0,
    PRIMARY KEY (seq, session_id)
);
CREATE TABLE events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    swarm_id TEXT NOT NULL,
    kind TEXT DEFAULT '',
    payload TEXT DEFAULT '{}',
    ts REAL DEFAULT 0
);
CREATE TABLE threads (
    thread_id TEXT PRIMARY KEY,
    swarm_id TEXT NOT NULL,
    title TEXT DEFAULT ''
);
CREATE TABLE notes (
    note_id INTEGER PRIMARY KEY AUTOINCREMENT,
    swarm_id TEXT NOT NULL,
    body TEXT DEFAULT ''
);
CREATE TABLE escalations (
    esc_id INTEGER PRIMARY KEY AUTOINCREMENT,
    swarm_id TEXT NOT NULL,
    question TEXT DEFAULT '',
    answer TEXT DEFAULT ''
);
CREATE TABLE slots (
    slot_id TEXT PRIMARY KEY,
    swarm_id TEXT NOT NULL
);
CREATE TABLE counters (
    key TEXT PRIMARY KEY,
    val INTEGER DEFAULT 0
);
CREATE VIEW v_open_members AS SELECT * FROM members WHERE retired_ts IS NULL;
CREATE TRIGGER trg_v6_msg AFTER INSERT ON messages BEGIN
    INSERT INTO counters(key, val) VALUES ('msg_count', 1)
    ON CONFLICT(key) DO UPDATE SET val = val + 1;
END;
"""


def test_v7_schema_has_exactly_seven_tables_and_no_triggers_or_views(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    conn = bus.connect(db)
    try:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'facts_fts%'"
            ).fetchall()
        }
        triggers = conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()
        views = conn.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall()
        assert tables == set(store_schema.ALL_TABLES)
        assert set(store_schema.V18_TABLES) <= tables
        assert set(store_schema.V19_TABLES) <= tables
        assert {"claim_history", "worktrees", "scope_counters", "runtime_kv", "member_snapshots"} <= tables
        assert len(tables) == len(store_schema.ALL_TABLES) == 22
        assert triggers == []
        assert views == []
        assert conn.execute("PRAGMA user_version").fetchone()[0] == store_schema.SCHEMA_VERSION
    finally:
        bus.close_pooled(db)


def test_v6_to_v7_migration_is_lossless_and_idempotent(tmp_path):
    db = str(tmp_path / "legacy_v6.db")
    raw = sqlite3.connect(db)
    raw.executescript(V6_DDL)
    raw.execute(
        "INSERT INTO swarms(swarm_id, owner_session, goal, created_ts, tier) VALUES (?, ?, ?, ?, ?)",
        ("sw_v6", "owner_1", "Ship feature X", 100.0, "B"),
    )
    raw.execute(
        "INSERT INTO members(session_id, swarm_id, name, role, goal, status, parent_session, cursor_seq, last_seen_ts) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("sess_c1", "sw_v6", "coder-1", "coder", "Edit foo.py", "active", "owner_1", 2, 105.0),
    )
    raw.execute(
        "INSERT INTO messages(swarm_id, ts, sender_session, sender_name, kind, subject, body, channel) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("sw_v6", 106.0, "sess_c1", "coder-1", "finding", "API", "Checked foo.py", "main"),
    )
    raw.execute(
        "INSERT INTO claims(swarm_id, item, holder_session, claimed_ts, ttl_seconds) VALUES (?, ?, ?, ?, ?)",
        ("sw_v6", "C:\\Repo\\Foo.py", "sess_c1", time.time(), 600),
    )
    raw.execute(
        "INSERT INTO steps(swarm_id, name, role, status, assigned_session, created_ts, lane_key) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("sw_v6", "implement-foo", "coder", "active", "sess_c1", 104.0, "lane-foo"),
    )
    raw.execute(
        "INSERT INTO artifacts(swarm_id, step_id, type, path, body, created_ts, author_session) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("sw_v6", 1, "delta", "foo.py", "+hello", 108.0, "sess_c1"),
    )
    raw.execute("INSERT INTO wakes(swarm_id, target_session, reason, ts) VALUES (?, ?, ?, ?)", ("sw_v6", "owner_1", "ping", 109.0))
    raw.execute("INSERT INTO acked(seq, session_id, ts) VALUES (?, ?, ?)", (1, "owner_1", 109.0))
    raw.commit()
    raw.close()

    conn = bus.connect(db)
    try:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'facts_fts%'"
            ).fetchall()
        }
        assert tables == set(store_schema.ALL_TABLES)
        assert conn.execute("SELECT name FROM sqlite_master WHERE type IN ('trigger','view')").fetchall() == []
        assert conn.execute("PRAGMA user_version").fetchone()[0] == store_schema.SCHEMA_VERSION

        # Scopes preserved
        sc = bus.scope_get(conn, "sw_v6")
        assert sc is not None
        assert sc["owner_session"] == "owner_1"
        assert "Ship feature X" in str(sc["vision_anchor_json"])
        assert sc["tier"] == "B"

        # Roster preserved
        roster = bus.roster_list(conn, "sw_v6")
        assert len(roster) == 1
        assert roster[0]["child_session"] == "sess_c1"
        assert roster[0]["role_name"] in ("coder", "coder-1")

        # Messages preserved
        msgs = conn.execute("SELECT sender_name, kind, body FROM messages WHERE scope_id='sw_v6'").fetchall()
        assert len(msgs) == 1
        assert "Checked foo.py" in msgs[0]["body"]

        # Claims normalized on migration
        claims = bus.open_claims(conn, "sw_v6")
        assert len(claims) == 1
        assert claims[0]["item"] == store_schema.normalize_claim_item("C:\\Repo\\Foo.py")

        # Steps & artifacts preserved
        steps = conn.execute("SELECT name, status, child_session FROM steps WHERE scope_id='sw_v6'").fetchall()
        assert len(steps) == 1 and steps[0]["name"] == "implement-foo" and steps[0]["child_session"] == "sess_c1"
        arts = bus.artifact_list(conn, "sw_v6")
        assert len(arts) == 1 and arts[0]["name"] == "foo.py"

        # Idempotent re-run
        store_schema.migrate_v6_to_v7(conn)
        assert conn.execute("SELECT COUNT(*) FROM scopes WHERE scope_id='sw_v6'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM messages WHERE scope_id='sw_v6'").fetchone()[0] == 1
    finally:
        bus.close_pooled(db)


def test_hybrid_v7_tables_plus_recreated_v6_swarms_migrates_cleanly(tmp_path):
    """Regression test for #64: hybrid DB containing v7 scope_id tables + recreated v6 swarms table."""
    db = str(tmp_path / "hybrid_v7_v6.db")
    conn = bus.connect(db)
    try:
        bus.scope_open(conn, root_swarm_id="sw_live", owner_session="owner_1", tier="B", vision_anchor="Live Goal", scope_id="sw_live")
        bus.roster_upsert(conn, "sw_live", "c_live", role_name="coder-1", role_profile="coder", parent_session="owner_1")
        st = bus.step_create(conn, "sw_live", name="lane-1", role_profile="coder")
        bus.post_msg(conn, "sw_live", "c_live", "coder-1", "info", "existing v7 note")
        bus.claim_upsert(conn, "sw_live", "src/live.py", "c_live", ttl=600)
        bus.artifact_add(conn, "sw_live", "c_live", "src/live.py", type_value="delta", body="diff", step_id=st)
    finally:
        bus.close_pooled(db)

    # Simulate an older v6 session recreating `swarms` (empty + non-empty case) and clearing user_version
    raw = sqlite3.connect(db)
    raw.executescript(
        """
        PRAGMA user_version = 0;
        CREATE TABLE swarms (
            swarm_id TEXT PRIMARY KEY,
            owner_session TEXT DEFAULT '',
            goal TEXT DEFAULT '',
            created_ts REAL DEFAULT 0,
            closed_ts REAL,
            summary TEXT DEFAULT '',
            root_swarm_id TEXT DEFAULT '',
            parent_swarm_id TEXT DEFAULT '',
            tier TEXT DEFAULT 'B'
        );
        INSERT INTO swarms(swarm_id, owner_session, goal, created_ts, tier)
        VALUES ('sw_recreated', 'owner_2', 'Recreated v6 goal', 200.0, 'A');
        """
    )
    raw.commit()
    raw.close()

    conn2 = bus.connect(db)
    try:
        tables = {
            r[0]
            for r in conn2.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'facts_fts%'"
            ).fetchall()
        }
        assert tables == set(store_schema.ALL_TABLES)
        assert "swarms" not in tables
        assert conn2.execute("PRAGMA user_version").fetchone()[0] == store_schema.SCHEMA_VERSION
        assert conn2.execute("PRAGMA quick_check").fetchone()[0] == "ok"

        # Existing v7 rows intact
        assert bus.scope_get(conn2, "sw_live") is not None
        assert len(bus.roster_list(conn2, "sw_live")) == 1
        assert conn2.execute("SELECT COUNT(*) FROM messages WHERE scope_id='sw_live'").fetchone()[0] == 1
        assert len(bus.open_claims(conn2, "sw_live")) == 1
        assert len(bus.artifact_list(conn2, "sw_live")) == 1

        # Recreated v6 swarms row migrated cleanly too
        assert bus.scope_get(conn2, "sw_recreated") is not None

        # Also test hybrid with EMPTY v6 `swarms` table (exact #64 WAL reproduction)
        conn2.execute("CREATE TABLE swarms (swarm_id TEXT PRIMARY KEY, owner_session TEXT DEFAULT '', goal TEXT DEFAULT '')")
        conn2.execute("PRAGMA user_version = 0")
        conn2.commit()
        store_schema.migrate_v6_to_v7(conn2)
        assert conn2.execute("PRAGMA user_version").fetchone()[0] == store_schema.SCHEMA_VERSION
        assert conn2.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='swarms'").fetchone() is None
        assert conn2.execute("SELECT COUNT(*) FROM messages WHERE scope_id='sw_live'").fetchone()[0] == 1
    finally:
        bus.close_pooled(db)


def test_windows_db_path_resolution(tmp_path, monkeypatch):
    # 1. HERMES_HOME wins
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "custom_home"))
    p1 = Path(bus.db_path())
    assert p1 == tmp_path / "custom_home" / "plugin-data" / "swarm-bus" / "swarm_bus.db"

    # 2. %LOCALAPPDATA%\hermes when HERMES_HOME unset and directory exists (on Windows)
    monkeypatch.delenv("HERMES_HOME", raising=False)
    la_dir = tmp_path / "localappdata"
    (la_dir / "hermes").mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(la_dir))
    if os.name == "nt":
        assert Path(bus.db_path()) == la_dir / "hermes" / "plugin-data" / "swarm-bus" / "swarm_bus.db"
        # 3. Falls back to ~/.hermes if %LOCALAPPDATA%\hermes does not exist
        empty_la = tmp_path / "empty_la"
        empty_la.mkdir()
        monkeypatch.setenv("LOCALAPPDATA", str(empty_la))
        assert Path(bus.db_path()) == Path.home() / ".hermes" / "plugin-data" / "swarm-bus" / "swarm_bus.db"
    else:
        assert Path(bus.db_path()) == Path.home() / ".hermes" / "plugin-data" / "swarm-bus" / "swarm_bus.db"
