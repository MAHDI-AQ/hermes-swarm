"""Swarm bus storage: one SQLite file (WAL), no daemon, no network, no threads.

Pure stdlib. Every function takes an explicit ``sqlite3`` connection; the
plugin layer owns connection lifetime (open per call, short-lived). All
writers are concurrent delegate children, so every mutation is one small
transaction and every read uses an indexed query.

Topology: ONE room per parent session (``swarm_id == parent_session``). Every
descendant of that session joins the same room, so the whole wave cooperates
in one place and two different sessions never share one. Rows are only ever
addressed by ``swarm_id``; a session's rows are invisible to every other
session.

One chat session is ONE wave: the ``primary`` (the chat) spawns exactly one
``coordinator``, and the coordinator spawns the ``worker`` lanes itself — so
workers are depth 2, siblings of each other, children of the coordinator
(``DEPTH_LIMIT`` 2). The primary is silent: it is woken by its coordinator
only, and no worker may address it; escalation goes up through the
coordinator. A worker never spawns. If the primary deliberately skips a
coordinator it registers ``specialist`` peers directly (depth 1); they may
address the primary, and they do not spawn.

Lifecycle (``roster.state``): ``active`` → ``idle`` (any host departure,
``task_done`` and failures alike) → ``sleeping`` (quiet for
``SLEEP_AFTER_SECONDS``) → ``retired`` (explicit ``hive_retire``, or a failed
member past ``FAILED_GRACE_SECONDS``). An idle member keeps its slot and can
be woken with ``delegate_task(action='continue', subagent_id=…)``; ``status``
still carries the host's raw departure word for older readers.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

# ── roles: primary (chat) → coordinator → workers ──────────────────────────
ROLE_PRIMARY = "primary"
ROLE_COORDINATOR = "coordinator"
ROLE_SPECIALIST = "specialist"  # a peer the primary spawns only by skipping a coordinator
ROLE_LEAF = "leaf"  # a WORKER: spawned by the coordinator, one level down, never spawns
ROLE_ENGINEER = "engineer"  # alias of specialist
ROLES = (ROLE_PRIMARY, ROLE_COORDINATOR, ROLE_SPECIALIST, ROLE_LEAF, ROLE_ENGINEER)
DEPTH_LIMIT = 2
# Hermes' hard ceiling on concurrent children: one coordinator plus the five
# workers it spawns. The plugin cannot count the host's children; it publishes
# the number so the primary can see how many slots a wave would spend.
CHILDREN_MAX = 6
WORKERS_MAX = 5
LIMITS_SOURCE = "fallback"  # "config" once register() has read the host's delegation block
# claims_enforce: "off" (advisory only), "warn" (the writer is told), "refuse"
# (the write does not happen). Advisory by default: a claim is a coordination
# device, and refusing work over a stale one would be worse than a collision.
CLAIM_ENFORCEMENT = "warn"
CLAIM_MODES = ("off", "warn", "refuse")

# ── lifecycle: a member is never silently gone ──────────────────────────────
STATE_ACTIVE = "active"
STATE_IDLE = "idle"
STATE_SLEEPING = "sleeping"
STATE_RETIRED = "retired"
STATES = (STATE_ACTIVE, STATE_IDLE, STATE_SLEEPING, STATE_RETIRED)
# States that still hold a slot and can be woken with delegate_task(continue).
LIVE_STATES = frozenset({STATE_ACTIVE, STATE_IDLE, STATE_SLEEPING})
# Quiet for this long and the member is asleep, not merely idle.
SLEEP_AFTER_SECONDS = 600
# A failed member keeps its slot this long before the sweep retires it: long
# enough to be woken with a corrected brief, short enough not to brick a room.
FAILED_GRACE_SECONDS = 3600
# A pending slot nobody claimed is a plan mistake, not a promise: after this
# long the sweep closes it so the room is not held hostage by a stale plan.
PENDING_SLOT_TTL = 1800
# Pending-slot and note caps for one status payload: 306 planned slots used to
# come back as 1.26 MB of tool result, which is worse than a summary.
SLOT_CAP = 20
NOTE_CAP = 20

# Enum value (or familiar alias) -> canonical role. Anything else is a lane
# label (`java-1`, `tester`) and belongs to a specialist.
ROLE_ALIASES = {
    "primary": ROLE_PRIMARY,
    "parent": ROLE_PRIMARY,
    "coordinator": ROLE_COORDINATOR,
    "lead": ROLE_COORDINATOR,
    "orchestrator": ROLE_COORDINATOR,
    "specialist": ROLE_SPECIALIST,
    "engineer": ROLE_SPECIALIST,
    "leaf": ROLE_LEAF,
    "worker": ROLE_LEAF,  # the coordinator's lane is the leaf rank
    "helper": ROLE_LEAF,
}

DEFAULT_CHANNEL = "main"  # where a post lands when nobody names one
CHANNEL_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
EVENT_RING = 50  # tool events kept per member: enough for "what is it doing now"
JOURNAL_SIZE_LIMIT = 8 * 1024 * 1024  # WAL beyond this is truncated at checkpoint
# Tool events are the hottest write in the plugin (one per child tool call), so
# they are batched in process instead of committed one at a time.
EVENT_FLUSH_AT = 20
EVENT_FLUSH_AFTER_S = 2.0
_EVENT_BUF: list[tuple] = []
_EVENT_BUF_LOCK = threading.Lock()
_EVENT_BUF_SINCE = 0.0

# Retention: a room's history is archived, then trimmed. Notes are a working
# set, not an archive, so the newest fifty survive and the rest go.
ROOM_TTL_DAYS_ENV = "SWARM_ROOM_TTL_DAYS"
DEFAULT_ROOM_TTL_DAYS = 30
NOTE_RETAIN = 50
ARCHIVE_DIRNAME = "archive"
_FREELIST_VACUUM_RATIO = 0.20
_RETAIN_EVERY_S = 3600.0
_RETAIN_LAST = 0.0
_RETENTION_DAYS: int | None = None  # set from the plugin's config; None = default/env
# Stalls are the one alarm a coordination layer can compute honestly: a lane
# that is claimed as running, has been silent past the grace window, and has
# produced no tool call in that time. The 7-minute original fired on lanes that
# were merely inside a long model turn — the production lesson is a 15-minute
# grace, with a second, louder tier at 30.
STALL_AFTER_SECONDS = 900
STALL_CRITICAL_SECONDS = 1800
STALL_COOLDOWN_SECONDS = 1200  # an alerter must not repeat itself inside this
THREAD_STATES = ("pending", "active", "blocked", "done")

KINDS = (
    "directive",
    "question",
    "finding",
    "progress",
    "need_decision",
    "task_done",
    "verdict",
    "steer",
    "ack",
)

MAX_SUBJECT = 140
MAX_BODY = 2000
MAX_NOTE_VALUE = 4000
MAX_SLOT_BRIEF = 4000
MAX_CLAIM_TTL = 3600
DEFAULT_CLAIM_TTL = 600
RETAIN_MESSAGES = 500
DEPART_SUMMARY_CHARS = 500
# Wake-up previews: how much of a message body travels in a one-line notice.
PREVIEW_SAMPLE = 3
PREVIEW_BODY_CHARS = 90

SLOT_STATUSES = ("pending", "active", "done", "departed")
# Statuses a finished child may report; anything else that is not active is a
# departure the coordinator did not get to read as success.
DONE_STATUSES = frozenset({"done", "completed", "complete", "ok", "success", "passed"})

SCHEMA = """
CREATE TABLE IF NOT EXISTS swarms (
    swarm_id TEXT PRIMARY KEY,
    parent_session TEXT NOT NULL,
    parent_turn TEXT NOT NULL,
    created_ts REAL NOT NULL,
    closed_ts REAL,
    closed_by TEXT,
    template TEXT NOT NULL DEFAULT 'auto',
    goal TEXT NOT NULL DEFAULT '',
    acceptance TEXT NOT NULL DEFAULT '',
    max_members INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_swarms_parent ON swarms(parent_session, created_ts);
CREATE TABLE IF NOT EXISTS roster (
    swarm_id TEXT NOT NULL,
    child_session TEXT NOT NULL,
    child_subagent TEXT,
    role TEXT,
    role_kind TEXT,
    parent_session TEXT,
    goal TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    state TEXT NOT NULL DEFAULT 'active',
    summary TEXT,
    started_ts REAL NOT NULL,
    stopped_ts REAL,
    last_seen_ts REAL,
    PRIMARY KEY (swarm_id, child_session)
);
CREATE INDEX IF NOT EXISTS idx_roster_child ON roster(child_session);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    swarm_id TEXT NOT NULL,
    sender TEXT NOT NULL,
    sender_session TEXT NOT NULL DEFAULT '',
    sender_role TEXT,
    kind TEXT NOT NULL,
    subject TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL,
    to_child TEXT,
    ts REAL NOT NULL,
    trail_seq INTEGER
);
CREATE INDEX IF NOT EXISTS idx_messages_swarm ON messages(swarm_id, id);
CREATE TABLE IF NOT EXISTS cursors (
    swarm_id TEXT NOT NULL,
    child_session TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT '*',
    last_read INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (swarm_id, child_session, channel)
);
CREATE TABLE IF NOT EXISTS acked (
    swarm_id TEXT NOT NULL,
    child_session TEXT NOT NULL,
    seq INTEGER NOT NULL,
    ts REAL NOT NULL,
    PRIMARY KEY (swarm_id, child_session, seq)
);
CREATE TABLE IF NOT EXISTS notes (
    swarm_id TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL,
    PRIMARY KEY (swarm_id, key)
);
CREATE TABLE IF NOT EXISTS claims (
    swarm_id TEXT NOT NULL,
    item TEXT NOT NULL,
    holder TEXT NOT NULL,
    expires_ts REAL NOT NULL,
    ts REAL NOT NULL,
    trail_seq INTEGER,
    lease_gen INTEGER NOT NULL DEFAULT 1,
    heartbeat_ts REAL,
    PRIMARY KEY (swarm_id, item)
);
CREATE TABLE IF NOT EXISTS wakes (
    swarm_id TEXT NOT NULL,
    child_session TEXT NOT NULL,
    seq INTEGER NOT NULL,
    first_ts REAL NOT NULL,
    last_ts REAL NOT NULL,
    times INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (swarm_id, child_session, seq)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    swarm_id TEXT NOT NULL,
    child_session TEXT NOT NULL,
    tool TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL,
    trail_seq INTEGER
);
CREATE INDEX IF NOT EXISTS idx_events_member ON events(swarm_id, child_session, id DESC);
CREATE TABLE IF NOT EXISTS threads (
    swarm_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    owner TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT '',
    updated_ts REAL NOT NULL,
    PRIMARY KEY (swarm_id, thread_id)
);
CREATE TABLE IF NOT EXISTS slots (
    swarm_id TEXT NOT NULL,
    slot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    role TEXT NOT NULL DEFAULT '',
    role_kind TEXT,
    goal TEXT NOT NULL DEFAULT '',
    brief TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    child_session TEXT,
    created_ts REAL NOT NULL,
    claimed_ts REAL,
    channels TEXT NOT NULL DEFAULT '*',
    kind TEXT NOT NULL DEFAULT 'lane',
    outputs TEXT NOT NULL DEFAULT '',
    gate TEXT NOT NULL DEFAULT '',
    attempt INTEGER NOT NULL DEFAULT 1,
    lane_key TEXT,
    started_ts REAL,
    ended_ts REAL
);
CREATE INDEX IF NOT EXISTS idx_slots_swarm ON slots(swarm_id, status, slot_id);
-- One counter, one total order. ``trail_seq`` is assigned by trigger on insert
-- so a new write path cannot forget it; the rows keep their own rowids and the
-- ``trail`` view unions them into a single timeline.
CREATE TABLE IF NOT EXISTS counters (
    id INTEGER PRIMARY KEY CHECK(id=1),
    n INTEGER NOT NULL
);
INSERT OR IGNORE INTO counters(id, n) VALUES(1, 0);
-- A typed output. ``step_id`` is 0 for a wave-level artifact; the unique key is
-- what makes a retried result replace itself instead of doubling.
CREATE TABLE IF NOT EXISTS artifacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    swarm_id TEXT NOT NULL,
    step_id INTEGER NOT NULL DEFAULT 0,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    meta TEXT NOT NULL DEFAULT '',
    producer TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 1,
    created_ts REAL NOT NULL,
    trail_seq INTEGER
);
-- An escalation is a baton, not a broadcast: it has exactly one holder at a
-- time, moves up one rank when that holder cannot answer, and carries what each
-- level already tried so the next one is not asked the same question twice.
CREATE TABLE IF NOT EXISTS escalations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    swarm_id TEXT NOT NULL,
    step_id INTEGER NOT NULL DEFAULT 0,
    asked_by TEXT NOT NULL,
    holder TEXT NOT NULL,
    question TEXT NOT NULL,
    tried TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'open',
    answer TEXT NOT NULL DEFAULT '',
    created_ts REAL NOT NULL,
    updated_ts REAL NOT NULL,
    resolved_ts REAL
);
CREATE INDEX IF NOT EXISTS idx_escalations_room ON escalations(swarm_id, state, id DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_artifacts_once
    ON artifacts(swarm_id, producer, step_id, name, attempt);
CREATE INDEX IF NOT EXISTS idx_artifacts_step ON artifacts(swarm_id, step_id, id DESC);
"""


# The WAL switch, the schema and the migration are a ONE-TIME, per-process job
# per database file: running ``PRAGMA journal_mode=WAL`` + ``executescript`` on
# every connect makes concurrent children race the same write lock, and the
# losers get "database is locked" at exactly the moment a child is starting.
_INIT_LOCK = threading.Lock()
_INITIALIZED: set[str] = set()
_INIT_ATTEMPTS = 6


def _ephemeral(path: str) -> bool:
    """An in-memory database has no shared file: every connection is its own."""
    return not path or path in (":memory:", "file::memory:") or ":memory:" in path


def _init_key(path: str) -> str:
    try:
        return str(Path(path).resolve())
    except Exception:
        return path


def _initialize(conn: sqlite3.Connection) -> None:
    """WAL + schema + migration, retried while another writer holds the lock."""
    last: Exception | None = None
    for attempt in range(_INIT_ATTEMPTS):
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)
            _ensure_role_columns(conn)
            _ensure_trail(conn)
            return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) and "busy" not in str(exc):
                raise
            last = exc
            time.sleep(0.02 * (attempt + 1))
    raise last if last else sqlite3.OperationalError("bus initialization failed")


def connect(path: str) -> sqlite3.Connection:
    """Open the bus database; the first open of a file also prepares it.

    ``connect`` itself only sets the per-connection pragmas. WAL switching,
    schema creation and the column migration happen once per process per
    resolved path, under a lock, so a spawn burst cannot contend for the write
    lock (see ``_INIT_LOCK``).
    """
    conn = sqlite3.connect(path, check_same_thread=False, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    # Durability for a message bus, not for a ledger: WAL + NORMAL survives an
    # application crash (the failure that actually happens here — a killed turn)
    # and costs one fsync per checkpoint instead of one per commit. The write
    # rate is a child tool call every few hundred milliseconds, so FULL bought
    # latency, not safety. The WAL is capped so it does not grow without bound.
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute(f"PRAGMA journal_size_limit={JOURNAL_SIZE_LIMIT}")
    if _ephemeral(path):
        _initialize(conn)
        return conn
    key = _init_key(path)
    if key not in _INITIALIZED:
        with _INIT_LOCK:
            if key not in _INITIALIZED:
                _initialize(conn)
                _INITIALIZED.add(key)
                return conn
    # A cached path still has to be a usable bus: if the file was deleted or
    # replaced behind the cache, repair it once instead of trusting the cache.
    try:
        conn.execute("SELECT 1 FROM swarms LIMIT 1").fetchone()
    except sqlite3.OperationalError:
        with _INIT_LOCK:
            _initialize(conn)
            _INITIALIZED.add(key)
    return conn


def _ensure_role_columns(conn: sqlite3.Connection) -> None:
    """Widen rooms created before this version — the migration rides connect.

    ``CREATE TABLE IF NOT EXISTS`` never widens an old table, and an installed
    plugin keeps its database, so every add is inspected first. Lifecycle
    states are backfilled once, when the ``state`` column first appears: a
    legacy ``done`` was "finished, still wakable" (``idle``) and a legacy
    ``departed`` was a session that never came back (``retired``).
    """
    for table in ("roster", "slots"):
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if "role_kind" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN role_kind TEXT")
    slot_cols = {r["name"] for r in conn.execute("PRAGMA table_info(slots)")}
    if "channels" not in slot_cols:
        conn.execute("ALTER TABLE slots ADD COLUMN channels TEXT NOT NULL DEFAULT '*'")
    msg_cols = {r["name"] for r in conn.execute("PRAGMA table_info(messages)")}
    if "channel" not in msg_cols:
        conn.execute("ALTER TABLE messages ADD COLUMN channel TEXT NOT NULL DEFAULT 'main'")
    roster_cols2 = {r["name"] for r in conn.execute("PRAGMA table_info(roster)")}
    if "channels" not in roster_cols2:
        conn.execute("ALTER TABLE roster ADD COLUMN channels TEXT NOT NULL DEFAULT '*'")
    close_cols = {r["name"] for r in conn.execute("PRAGMA table_info(swarms)")}
    if "closed_ts" not in close_cols:
        conn.execute("ALTER TABLE swarms ADD COLUMN closed_ts REAL")
    if "closed_by" not in close_cols:
        conn.execute("ALTER TABLE swarms ADD COLUMN closed_by TEXT")
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(roster)")}
    if "parent_session" not in cols:
        conn.execute("ALTER TABLE roster ADD COLUMN parent_session TEXT")
    if "last_seen_ts" not in cols:
        conn.execute("ALTER TABLE roster ADD COLUMN last_seen_ts REAL")
    if "state" not in cols:
        conn.execute("ALTER TABLE roster ADD COLUMN state TEXT NOT NULL DEFAULT 'active'")
        done = ",".join("?" * len(DONE_STATUSES))
        conn.execute(
            f"UPDATE roster SET state='idle' WHERE lower(status) IN ({done})",
            tuple(DONE_STATUSES),
        )
        conn.execute("UPDATE roster SET state='retired' WHERE lower(status)='departed'")
    _ensure_cursor_channels(conn)
    _ensure_message_columns(conn)
    _migrate_claim_holders(conn)
    conn.commit()


# The timeline as one readable relation: what happened, in what order, by whom.
_TRAIL_VIEW = """
CREATE VIEW IF NOT EXISTS trail AS
  SELECT trail_seq AS seq, swarm_id, 'message' AS kind, id AS ref_id, ts,
         sender_session AS actor, kind AS detail FROM messages WHERE trail_seq IS NOT NULL
  UNION ALL
  SELECT trail_seq, swarm_id, 'tool', id, ts, child_session, tool FROM events WHERE trail_seq IS NOT NULL
  UNION ALL
  SELECT trail_seq, swarm_id, 'claim', 0, ts, holder, item FROM claims WHERE trail_seq IS NOT NULL
  UNION ALL
  SELECT trail_seq, swarm_id, 'artifact', id, created_ts, producer, type
    FROM artifacts WHERE trail_seq IS NOT NULL
"""

# One cursor per (member, channel); the ``*`` row is the unfiltered cursor.
# Legacy rooms had a single row per member, which is exactly the ``*`` row, so
# the rebuild is a copy with ``'*'`` stamped on — no read state is lost.
_CURSORS_V2 = """
CREATE TABLE IF NOT EXISTS cursors (
    swarm_id TEXT NOT NULL,
    child_session TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT '*',
    last_read INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (swarm_id, child_session, channel)
)
"""


def _ensure_cursor_channels(conn: sqlite3.Connection) -> None:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(cursors)")}
    if not cols or "channel" in cols:
        return
    conn.execute("ALTER TABLE cursors RENAME TO cursors_legacy")
    conn.execute(_CURSORS_V2)
    conn.execute(
        "INSERT INTO cursors(swarm_id, child_session, channel, last_read)"
        " SELECT swarm_id, child_session, '*', last_read FROM cursors_legacy"
    )
    conn.execute("DROP TABLE cursors_legacy")


def _ensure_message_columns(conn: sqlite3.Connection) -> None:
    """``verdict`` carries what a sign-off decided, ``verdict_of`` what about."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(messages)")}
    if "verdict" not in cols:
        conn.execute("ALTER TABLE messages ADD COLUMN verdict TEXT")
    if "verdict_of" not in cols:
        conn.execute("ALTER TABLE messages ADD COLUMN verdict_of INTEGER")


# ── the trail: one total order across every table that records an event ──────
#
# Each table keeps its own rowid, so nothing establishes that a message came
# before a tool call. ``trail_seq`` closes that gap: one counter, stamped on
# insert. Messages and events are stamped by trigger so a new write path cannot
# forget; claims and artifacts are stamped in code because their write paths
# upsert, and an upsert does not fire an insert trigger.
_TRAIL_AUTO = ("messages", "events")


def _next_trail(conn: sqlite3.Connection) -> int:
    """The next position on the room's timeline. Two statements, no RETURNING."""
    conn.execute("UPDATE counters SET n=n+1 WHERE id=1")
    row = conn.execute("SELECT n FROM counters WHERE id=1").fetchone()
    return int(row["n"]) if row else 0


def _ensure_trail(conn: sqlite3.Connection) -> None:
    """Widen an older room with the timeline columns, then build the view."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS counters (id INTEGER PRIMARY KEY CHECK(id=1), n INTEGER NOT NULL)"
    )
    conn.execute("INSERT OR IGNORE INTO counters(id, n) VALUES(1, 0)")
    for table in ("messages", "events", "claims", "artifacts"):
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if not cols or "trail_seq" in cols:
            continue
        conn.execute(f"ALTER TABLE {table} ADD COLUMN trail_seq INTEGER")
    for table in _TRAIL_AUTO:
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS trg_{table}_trail AFTER INSERT ON {table}"
            " WHEN NEW.trail_seq IS NULL"
            f" BEGIN UPDATE {table} SET trail_seq=(SELECT n+1 FROM counters WHERE id=1)"
            "  WHERE id=NEW.id; UPDATE counters SET n=n+1 WHERE id=1; END"
        )
    _add_columns(
        conn,
        "swarms",
        (
            ("template", "TEXT NOT NULL DEFAULT 'auto'"),
            ("goal", "TEXT NOT NULL DEFAULT ''"),
            ("acceptance", "TEXT NOT NULL DEFAULT ''"),
            ("max_members", "INTEGER NOT NULL DEFAULT 0"),
        ),
    )
    _add_columns(
        conn,
        "slots",
        (
            ("kind", "TEXT NOT NULL DEFAULT 'lane'"),
            ("outputs", "TEXT NOT NULL DEFAULT ''"),
            ("gate", "TEXT NOT NULL DEFAULT ''"),
            ("attempt", "INTEGER NOT NULL DEFAULT 1"),
            ("lane_key", "TEXT"),
            ("started_ts", "REAL"),
            ("ended_ts", "REAL"),
            ("depends_on", "INTEGER NOT NULL DEFAULT 0"),
            ("wake_mode", "TEXT NOT NULL DEFAULT ''"),
        ),
    )
    _add_columns(conn, "claims", (("lease_gen", "INTEGER NOT NULL DEFAULT 1"), ("heartbeat_ts", "REAL")))
    conn.execute(_TRAIL_VIEW)


def _add_columns(conn: sqlite3.Connection, table: str, wanted: tuple[tuple[str, str], ...]) -> None:
    """Add each missing column once; ``IF NOT EXISTS`` does not exist for columns."""
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
    for column, decl in wanted:
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def _migrate_claim_holders(conn: sqlite3.Connection) -> None:
    """Claims moved from ``"<lane> <last8>"`` labels to the holder's session id.

    A rename used to orphan a claim because the label *was* the key. Rows
    written by an older version are matched by their trailing short id, once.
    """
    rows = conn.execute(
        "SELECT swarm_id, item, holder FROM claims"
        " WHERE holder NOT IN (SELECT child_session FROM roster WHERE swarm_id=claims.swarm_id)"
    ).fetchall()
    for row in rows:
        tail = str(row["holder"] or "").strip().split(" ")[-1]
        if len(tail) < 4:
            continue
        match = conn.execute(
            "SELECT child_session FROM roster WHERE swarm_id=? AND child_session LIKE ?",
            (row["swarm_id"], f"%{tail}"),
        ).fetchone()
        if match:
            conn.execute(
                "UPDATE claims SET holder=? WHERE swarm_id=? AND item=?",
                (match["child_session"], row["swarm_id"], row["item"]),
            )


def role_kind(raw: str) -> str:
    """Canonical role for an enum value or alias, else ``''``.

    An empty answer means ``raw`` is a lane label (``java-1``, ``tester``),
    which is a specialist's name rather than a role of its own.
    """
    return ROLE_ALIASES.get((raw or "").strip().lower(), "")


def kind_of_member(role: str, stored: str | None = None) -> str:
    """Topology role of a member row: stored kind, else the label's alias."""
    return role_kind(stored or "") or role_kind(role) or ROLE_SPECIALIST


def _now() -> float:
    return time.time()


def ensure_swarm(conn: sqlite3.Connection, parent_session: str, parent_turn: str = "") -> str:
    """Return the room id for one parent session, creating it on first use.

    The room IS the session: ``swarm_id == parent_session``. Nested spawns
    must NOT call this for a parent that is itself a registered member — they
    join the parent's existing room instead (see the plugin layer)."""
    if not parent_session:
        raise ValueError("parent_session is required")
    swarm_id = parent_session
    conn.execute(
        "INSERT OR IGNORE INTO swarms(swarm_id, parent_session, parent_turn, created_ts)"
        " VALUES(?, ?, ?, ?)",
        (swarm_id, parent_session, parent_turn or "", _now()),
    )
    # The coordinator reads mail too (broadcasts and anything addressed to it),
    # so it owns a cursor from the moment the room is created. Starting at 0 is
    # exact here: the room has no messages yet.
    conn.execute(
        "INSERT OR IGNORE INTO cursors(swarm_id, child_session, last_read) VALUES(?, ?, 0)",
        (swarm_id, parent_session),
    )
    conn.commit()
    return swarm_id


def parent_session_of(conn: sqlite3.Connection, swarm_id: str) -> str:
    """The owning (coordinator) session of a room; the room id falls back."""
    row = conn.execute(
        "SELECT parent_session FROM swarms WHERE swarm_id=?", (swarm_id,)
    ).fetchone()
    return row["parent_session"] if row else swarm_id


def close_room(conn: sqlite3.Connection, swarm_id: str, closed_by: str = "") -> dict:
    """Stamp a room closed: the wave is over and a reader can say so truthfully.

    Closing is a statement, not a lock: messages may still arrive (a post-mortem
    note is useful), but a closed room refuses new registrations and stops
    waking anyone. It is idempotent — the first stamp wins so the close has one
    author and one time.
    """
    row = conn.execute(
        "SELECT closed_ts, closed_by FROM swarms WHERE swarm_id=?", (swarm_id,)
    ).fetchone()
    if row is None:
        raise ValueError("no such swarm room")
    if row["closed_ts"]:
        return {
            "already": True,
            "closed_ts": float(row["closed_ts"]),
            "closed_by": row["closed_by"] or "",
        }
    now = _now()
    conn.execute(
        "UPDATE swarms SET closed_ts=?, closed_by=? WHERE swarm_id=?",
        (now, closed_by or "", swarm_id),
    )
    conn.commit()
    return {"already": False, "closed_ts": now, "closed_by": closed_by or ""}


def room_closed(conn: sqlite3.Connection, swarm_id: str) -> dict | None:
    """The close stamp for a room, or None while the wave is still open."""
    row = conn.execute(
        "SELECT closed_ts, closed_by FROM swarms WHERE swarm_id=?", (swarm_id,)
    ).fetchone()
    if row is None or not row["closed_ts"]:
        return None
    return {"closed_ts": float(row["closed_ts"]), "closed_by": row["closed_by"] or ""}


def latest_swarm_for_parent(conn: sqlite3.Connection, parent_session: str) -> str | None:
    """The room recorded for this session (one per session; newest wins when
    legacy per-turn rooms exist from before the one-room topology)."""
    row = conn.execute(
        "SELECT swarm_id FROM swarms WHERE parent_session=? ORDER BY created_ts DESC LIMIT 1",
        (parent_session,),
    ).fetchone()
    return row["swarm_id"] if row else None


def resolve_swarm_ref(conn: sqlite3.Connection, ref: str) -> str | None:
    """Resolve a human-provided swarm reference: exact swarm id, exact parent
    session, or a unique suffix of a parent session (last-8 style).

    A suffix that matches ONE session resolves to that session's newest room —
    legacy turn-keyed rooms for the same session are not ambiguity. Only two
    different sessions matching the same suffix refuses."""
    ref = (ref or "").strip()
    if not ref:
        return None
    row = conn.execute("SELECT swarm_id FROM swarms WHERE swarm_id=?", (ref,)).fetchone()
    if row:
        return row["swarm_id"]
    row = conn.execute(
        "SELECT swarm_id FROM swarms WHERE parent_session=? AND swarm_id=?",
        (ref, ref),
    ).fetchone()
    if row:
        return row["swarm_id"]
    count = conn.execute(
        "SELECT COUNT(DISTINCT parent_session) AS n FROM swarms WHERE parent_session LIKE ?",
        (f"%{ref}",),
    ).fetchone()
    if count["n"] == 1:
        newest = conn.execute(
            "SELECT swarm_id FROM swarms WHERE parent_session LIKE ?"
            " ORDER BY created_ts DESC LIMIT 1",
            (f"%{ref}",),
        ).fetchone()
        return newest["swarm_id"] if newest else None
    return None


def active_members(conn: sqlite3.Connection, swarm_id: str) -> int:
    """Members that are executing right now (not idle, asleep or retired)."""
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM roster WHERE swarm_id=? AND state='active'",
        (swarm_id,),
    ).fetchone()
    return int(row["n"])


def swarm_of_child(
    conn: sqlite3.Connection, child_session: str, include_idle: bool = False
) -> str | None:
    """The room a child belongs to (a child joins exactly one).

    ``include_idle`` widens the lookup to every member that still holds a slot
    — the tool layer needs that, because an idle or sleeping peer is still a
    teammate and may post again the moment it is woken. The default is the
    strict reading (an executing member), which is what "does this session own
    a room right now" means to a caller.
    """
    states = tuple(LIVE_STATES) if include_idle else (STATE_ACTIVE,)
    marks = ",".join("?" * len(states))
    row = conn.execute(
        f"SELECT swarm_id FROM roster WHERE child_session=? AND state IN ({marks})"
        " ORDER BY started_ts DESC LIMIT 1",
        (child_session, *states),
    ).fetchone()
    return row["swarm_id"] if row else None


def member_row(
    conn: sqlite3.Connection, swarm_id: str, session_id: str
) -> dict | None:
    """One roster row, whatever its state (retired included)."""
    row = conn.execute(
        "SELECT child_session, child_subagent, role, role_kind, parent_session,"
        " goal, status, state, summary, started_ts, stopped_ts, last_seen_ts"
        " FROM roster WHERE swarm_id=? AND child_session=?",
        (swarm_id, session_id),
    ).fetchone()
    return dict(row) if row else None


def role_of(conn: sqlite3.Connection, swarm_id: str, session_id: str) -> str:
    """Topology role of one session in a room: primary / coordinator / specialist / leaf.

    The room's parent session is ALWAYS ``primary`` — that is the one rule no
    roster row can override. A live member is whatever its stored kind says; a
    retired member has no role (``''``), it is no longer part of the wave.
    """
    if not session_id:
        return ""
    if session_id == parent_session_of(conn, swarm_id):
        return ROLE_PRIMARY
    row = member_row(conn, swarm_id, session_id)
    if row is None or row["state"] == STATE_RETIRED:
        return ""
    return kind_of_member(row["role"] or "", row["role_kind"])


def member_depth(conn: sqlite3.Connection, swarm_id: str, session_id: str) -> int:
    """Distance from the primary: 0 primary, 1 a peer, 2 a leaf, -1 not a member.

    Recorded lineage wins; a legacy row (pre-``parent_session``) is read as a
    direct child of the primary, which is what it was.
    """
    parent = parent_session_of(conn, swarm_id)
    if session_id and session_id == parent:
        return 0
    row = member_row(conn, swarm_id, session_id)
    if row is None:
        return -1
    spawner = row["parent_session"] or ""
    if not spawner or spawner == parent:
        return 1
    return 2


def coordinator_session(conn: sqlite3.Connection, swarm_id: str) -> str | None:
    """The room's coordinator: elected among the primary's direct children.

    At most one is meant to exist. Candidates are members the primary spawned
    itself whose kind is ``coordinator``; the oldest still-live one wins so a
    wave that ends and resumes keeps answering to the same session. A legacy
    room (no recorded lineage) falls back to any live coordinator row.
    """
    parent = parent_session_of(conn, swarm_id)
    rows = conn.execute(
        "SELECT child_session, role, role_kind, parent_session, state"
        " FROM roster WHERE swarm_id=? AND state!='retired' ORDER BY started_ts ASC",
        (swarm_id,),
    ).fetchall()
    direct: list[str] = []
    legacy: list[str] = []
    for row in rows:
        if kind_of_member(row["role"] or "", row["role_kind"]) != ROLE_COORDINATOR:
            continue
        spawner = row["parent_session"] or ""
        if spawner and spawner != parent:
            continue  # a coordinator inside a subtree is not the room's
        (direct if spawner == parent else legacy).append(row["child_session"])
    if direct:
        return direct[0]
    return legacy[0] if legacy else None


def coordinator_pending(conn: sqlite3.Connection, swarm_id: str) -> bool:
    """True while a coordinator slot is held but no child has claimed it yet."""
    rows = conn.execute(
        "SELECT role, role_kind FROM slots WHERE swarm_id=? AND status IN ('pending','active')",
        (swarm_id,),
    ).fetchall()
    for row in rows:
        if kind_of_member(row["role"] or "", row["role_kind"]) == ROLE_COORDINATOR:
            return True
    return False


def register_child(
    conn: sqlite3.Connection,
    swarm_id: str,
    child_session: str,
    child_subagent: str | None,
    role: str,
    goal: str | None,
    role_kind_value: str = "",
    parent_session: str = "",
) -> None:
    """Record a starting child (or re-record a woken one) as an active member.

    ``parent_session`` is the session that spawned it: the lineage that makes
    the topology real rather than inferred from roles.
    """
    if not child_session:
        raise ValueError("child_session is required")
    kind = kind_of_member(role or "", role_kind_value)
    now = _now()
    conn.execute(
        "INSERT INTO roster(swarm_id, child_session, child_subagent, role, role_kind,"
        " parent_session, goal, status, state, started_ts, last_seen_ts)"
        " VALUES(?, ?, ?, ?, ?, ?, ?, 'active', 'active', ?, ?)"
        " ON CONFLICT(swarm_id, child_session) DO UPDATE SET"
        " child_subagent=excluded.child_subagent, role=excluded.role,"
        " role_kind=excluded.role_kind, parent_session=excluded.parent_session,"
        " goal=excluded.goal, status='active', state='active', summary=NULL,"
        " stopped_ts=NULL, started_ts=excluded.started_ts,"
        " last_seen_ts=excluded.last_seen_ts",
        (
            swarm_id,
            child_session,
            child_subagent,
            role or "",
            kind,
            parent_session or "",
            (goal or "")[:1000],
            now,
            now,
        ),
    )
    # A member only ever receives mail sent AFTER it joined: start its cursor at
    # the room's newest message. INSERT OR IGNORE keeps a re-registered member's
    # existing progress. Without this, a fresh member of a long-running room
    # would be handed the whole backlog as "unread" (and nagged about it).
    conn.execute(
        "INSERT OR IGNORE INTO cursors(swarm_id, child_session, last_read)"
        " VALUES(?, ?, COALESCE((SELECT MAX(id) FROM messages WHERE swarm_id=?), 0))",
        (swarm_id, child_session, swarm_id),
    )
    conn.commit()


def set_state(
    conn: sqlite3.Connection,
    swarm_id: str,
    child_session: str,
    state: str,
    *,
    status: str | None = None,
    stopped: bool = False,
) -> bool:
    """Move one member to a lifecycle state; ``retired`` also stops it."""
    if state not in STATES:
        raise ValueError(f"state must be one of {', '.join(STATES)}")
    sets = ["state=?", "last_seen_ts=?"]
    params: list = [state, _now()]
    if status is not None:
        sets.insert(0, "status=?")
        params.insert(0, status)
    if stopped:
        sets.append("stopped_ts=?")
        params.append(_now())
    cur = conn.execute(
        f"UPDATE roster SET {', '.join(sets)} WHERE swarm_id=? AND child_session=?",
        (*params, swarm_id, child_session),
    )
    conn.commit()
    return bool(cur.rowcount)


def touch_member(conn: sqlite3.Connection, swarm_id: str, child_session: str) -> None:
    """Mark a member as seen just now (a post, a read, a wake)."""
    conn.execute(
        "UPDATE roster SET last_seen_ts=? WHERE swarm_id=? AND child_session=?",
        (_now(), swarm_id, child_session),
    )
    conn.commit()


def effective_state(state: str, last_seen_ts: float | None, now: float | None = None) -> str:
    """The state a reader should see: a QUIET IDLE member counts as sleeping.

    Derived, not stored, so a read-only surface (the board) can show a nap
    without opening a write transaction. ``sweep_lifecycle`` persists it. An
    ``active`` member is never reported asleep: it is executing.
    """
    if state == STATE_IDLE and last_seen_ts:
        if (now or _now()) - float(last_seen_ts) > SLEEP_AFTER_SECONDS:
            return STATE_SLEEPING
    return state


def sweep_lifecycle(
    conn: sqlite3.Connection, swarm_id: str, now: float | None = None
) -> int:
    """Persist the three lifecycle transitions a clock can make.

    1. ``idle`` → ``sleeping`` after ``SLEEP_AFTER_SECONDS`` of quiet. Never
       ``active``: a lane that is working is not asleep, and calling it asleep
       is how the same lane gets run twice.
    2. A failed/interrupted departure → ``retired`` after
       ``FAILED_GRACE_SECONDS``: the slot is kept for a while (a corrected
       brief can wake it), then released.
    3. A pending slot nobody claimed → ``departed`` after ``PENDING_SLOT_TTL``,
       so a plan mistake cannot hold a child slot or the coordinator election.
    """
    now = now or _now()
    quiet = (
        " AND COALESCE(last_seen_ts, started_ts) IS NOT NULL"
        " AND ? - COALESCE(last_seen_ts, started_ts) > ?"
    )
    moved = conn.execute(
        "UPDATE roster SET state='sleeping' WHERE swarm_id=? AND state='idle'" + quiet,
        (swarm_id, now, SLEEP_AFTER_SECONDS),
    ).rowcount or 0
    failed = ",".join("?" * len(FAILED_STATUSES))
    moved += conn.execute(
        "UPDATE roster SET state='retired', status='departed', stopped_ts=?"
        " WHERE swarm_id=? AND state IN ('idle','sleeping')"
        f" AND lower(status) IN ({failed})" + quiet,
        (now, swarm_id, *tuple(FAILED_STATUSES), now, FAILED_GRACE_SECONDS),
    ).rowcount or 0
    moved += conn.execute(
        "UPDATE slots SET status='departed' WHERE swarm_id=? AND status='pending'"
        " AND ? - created_ts > ?",
        (swarm_id, now, PENDING_SLOT_TTL),
    ).rowcount or 0
    conn.commit()
    return int(moved)


def retire_member(
    conn: sqlite3.Connection,
    swarm_id: str,
    child_session: str,
    summary: str | None = None,
    holders: tuple[str, ...] | list[str] = (),
) -> bool:
    """Retire one member explicitly: its slot, its claims and its session are gone.

    ``holders`` are the sender labels this session may have claimed under
    (``"backend ab12cd34"``); deleting them in the same transaction means a
    retired lane never leaves an hour-long lock behind on the files it held.
    """
    row = member_row(conn, swarm_id, child_session)
    if row is None:
        return False
    cur = conn.execute(
        "UPDATE roster SET state='retired', status='departed', stopped_ts=?,"
        " last_seen_ts=?, summary=COALESCE(?, summary)"
        " WHERE swarm_id=? AND child_session=?",
        (_now(), _now(), (summary or "")[:1000] or None, swarm_id, child_session),
    )
    names = tuple(h for h in holders if h)
    # Claims are keyed by the holder's session since 4.8, so the legacy label list
    # alone left an orphan lock behind on every modern retirement.
    clauses = ["holder=?"]
    params: list = [swarm_id, child_session]
    if names:
        clauses.append(f"holder IN ({','.join('?' * len(names))})")
        params.extend(names)
    conn.execute(
        f"DELETE FROM claims WHERE swarm_id=? AND ({' OR '.join(clauses)})", params
    )
    # Its step must not hold the wave open for ever: a retired lane is a failed
    # step, and `hive_close` only refuses steps that are still running.
    conn.execute(
        "UPDATE slots SET status='failed', ended_ts=? WHERE swarm_id=? AND child_session=?"
        " AND status IN ('active','waiting','pending')",
        (_now(), swarm_id, child_session),
    )
    # An escalation it held goes one rank up rather than into limbo.
    conn.execute(
        "UPDATE escalations SET holder=?, updated_ts=? WHERE swarm_id=? AND holder=?"
        " AND state='open'",
        (parent_session_of(conn, swarm_id) or "", _now(), swarm_id, child_session),
    )
    # A retired member's tool-event ring is dead weight: the lane cannot run
    # again, and its ring would sit on disk holding the room's payload size up.
    conn.execute(
        "DELETE FROM events WHERE swarm_id=? AND child_session=?",
        (swarm_id, child_session),
    )
    conn.commit()
    return bool(cur.rowcount)


def cancel_slot(conn: sqlite3.Connection, swarm_id: str, slot_id: int) -> dict | None:
    """Close a pending slot that will never be spawned.

    Only ``pending`` slots can be cancelled: an ``active`` one already has a
    child session, and that is retired by session, not by slot.
    """
    row = conn.execute(
        "SELECT slot_id, role, role_kind, status FROM slots WHERE swarm_id=? AND slot_id=?",
        (swarm_id, int(slot_id)),
    ).fetchone()
    if row is None:
        return None
    if row["status"] != "pending":
        return {"slot_id": row["slot_id"], "role": row["role"], "status": row["status"],
                "cancelled": False}
    conn.execute(
        "UPDATE slots SET status='departed' WHERE swarm_id=? AND slot_id=? AND status='pending'",
        (swarm_id, row["slot_id"]),
    )
    conn.commit()
    return {"slot_id": row["slot_id"], "role": row["role"],
            "role_kind": row["role_kind"], "status": "departed", "cancelled": True}


# The tree-wide ceiling.
#
# Hermes caps children *per parent* (``max_concurrent_children``), so depth 3
# could put 1 + 6 + 36 agents in one room. This cap counts every live member of
# the room whatever its depth, and is the only reason depth 3 is safe to allow.
# The primary chat session is not a member: it is the room's parent, not a child.
SWARM_MAX_MEMBERS = 8
MEMBER_CAP_FLOOR = 2
MEMBER_CAP_CEILING = 24


def set_member_cap(value: Any) -> int:
    """Set the process-wide default; a room's own ``max_members`` still wins."""
    global SWARM_MAX_MEMBERS
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = SWARM_MAX_MEMBERS
    SWARM_MAX_MEMBERS = max(MEMBER_CAP_FLOOR, min(MEMBER_CAP_CEILING, n))
    return SWARM_MAX_MEMBERS


def member_cap(conn: sqlite3.Connection, swarm_id: str) -> int:
    """The ceiling in force for one room: its own column, else the default."""
    row = conn.execute("SELECT max_members FROM swarms WHERE swarm_id=?", (swarm_id,)).fetchone()
    if row is not None and int(row["max_members"] or 0) > 0:
        return int(row["max_members"])
    return SWARM_MAX_MEMBERS


def live_member_count(conn: sqlite3.Connection, swarm_id: str) -> int:
    """Members that still hold a slot (running, idle or asleep) — not the primary."""
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM roster WHERE swarm_id=? AND state!='retired'", (swarm_id,)
    ).fetchone()
    return int(row["n"] or 0) if row else 0


def set_limits(
    children_max: int | None = None,
    spawn_depth: int | None = None,
    workers_max: int | None = None,
    source: str = "config",
) -> dict:
    """Publish the host's delegation ceiling instead of assuming 6 / 2.

    The plugin cannot count Hermes' children, so it repeats the ceiling the host
    enforces. Repeating a hardcoded 6 is right only until the owner edits
    ``delegation.max_concurrent_children``; this is called from ``register()``
    with whatever the config says, and ``budget`` reports which source won.
    """
    global CHILDREN_MAX, WORKERS_MAX, DEPTH_LIMIT, LIMITS_SOURCE
    # No usable value in the config block means the documented default, not
    # "whatever the last call left behind" — a budget that says fallback while
    # quoting a stale number is worse than either.
    CHILDREN_MAX = max(1, int(children_max)) if children_max and int(children_max) > 0 else 6
    if workers_max and int(workers_max) > 0:
        WORKERS_MAX = max(0, int(workers_max))
    else:
        WORKERS_MAX = max(0, CHILDREN_MAX - 1)
    DEPTH_LIMIT = max(1, int(spawn_depth)) if spawn_depth and int(spawn_depth) > 0 else 2
    LIMITS_SOURCE = source or "config"
    return limits()


def set_claim_enforcement(mode: Any) -> str:
    """Configure what a claim does to a write by somebody else (off|warn|refuse)."""
    global CLAIM_ENFORCEMENT
    text = str(mode or "").strip().lower()
    CLAIM_ENFORCEMENT = text if text in CLAIM_MODES else "warn"
    return CLAIM_ENFORCEMENT


def limits() -> dict:
    """The ceiling in force, and whether it came from config or the fallback."""
    return {
        "children_max": CHILDREN_MAX,
        "workers_max": WORKERS_MAX,
        "spawn_depth": DEPTH_LIMIT,
        "source": LIMITS_SOURCE,
    }


def budget(conn: sqlite3.Connection, swarm_id: str) -> dict:
    """How many of Hermes' concurrent-child slots this room is spending.

    ``active`` counts every member that still holds a slot (running, idle or
    asleep) — the ceiling is about children the tree has, and an idle peer is
    exactly the slot the owner's rule says not to waste. ``pending`` is the
    planned-but-not-spawned slots: they are not spent yet, but they are
    accounted for, so ``free`` is what is left after BOTH.
    """
    rows = conn.execute(
        "SELECT role, role_kind, state FROM roster WHERE swarm_id=?", (swarm_id,)
    ).fetchall()
    live = [r for r in rows if r["state"] != STATE_RETIRED]
    leaves = sum(
        1
        for r in live
        if kind_of_member(r["role"] or "", r["role_kind"]) == ROLE_LEAF
    )
    running = sum(1 for r in live if r["state"] == STATE_ACTIVE)
    pending = int(
        conn.execute(
            "SELECT COUNT(*) AS n FROM slots WHERE swarm_id=? AND status='pending'",
            (swarm_id,),
        ).fetchone()["n"]
    )
    return {
        "children_max": CHILDREN_MAX,
        "workers_max": WORKERS_MAX,
        "spawn_depth": DEPTH_LIMIT,
        "limits_source": LIMITS_SOURCE,
        "active": len(live),
        "pending": pending,
        "leaves": leaves,
        "free": max(0, CHILDREN_MAX - len(live) - pending),
        "running": running,
        "idle": sum(1 for r in live if r["state"] == STATE_IDLE),
        "sleeping": sum(1 for r in live if r["state"] == STATE_SLEEPING),
        "retired": len(rows) - len(live),
    }


# Departure is a lifecycle event, not a deletion: every departure — finished,
# failed, interrupted, cancelled — lands in `idle`, which keeps the slot and
# can be woken with delegate_task(continue). `retired` is reached by an
# explicit hive_retire or by the grace window in sweep_lifecycle, never because
# a host word looked terminal.
FAILED_STATUSES = frozenset(
    {
        "failed",
        "error",
        "errored",
        "timeout",
        "timed_out",
        "cancelled",
        "canceled",
        "killed",
        "interrupted",
    }
)


def departure_state(status: str) -> str:
    """Lifecycle state a host departure word maps to: always ``idle``.

    The host's word rides in ``roster.status`` (the board and ``hive_members``
    still show it); the slot is kept either way, so a failed child can be
    corrected and resumed instead of leaving a hole in a 5-slot wave.
    """
    return STATE_IDLE


def depart_child(
    conn: sqlite3.Connection,
    swarm_id: str,
    child_session: str,
    status: str,
    summary: str | None,
) -> None:
    now = _now()
    cur = conn.execute(
        "UPDATE roster SET status=?, state=?, summary=?, stopped_ts=?, last_seen_ts=?"
        " WHERE swarm_id=? AND child_session=?",
        (
            status or "done",
            departure_state(status or "done"),
            (summary or "")[:1000],
            now,
            now,
            swarm_id,
            child_session,
        ),
    )
    if cur.rowcount == 0:
        # Never registered in this room: no ghost departure note.
        conn.commit()
        return
    trimmed = (summary or "").strip()[:DEPART_SUMMARY_CHARS]
    if trimmed:
        role_row = conn.execute(
            "SELECT role FROM roster WHERE swarm_id=? AND child_session=?",
            (swarm_id, child_session),
        ).fetchone()
        role = (role_row["role"] if role_row else "") or "child"
        conn.execute(
            "INSERT INTO notes(swarm_id, key, value, updated_by, ts) VALUES(?, ?, ?, ?, ?)"
            " ON CONFLICT(swarm_id, key) DO UPDATE SET"
            " value=excluded.value, updated_by=excluded.updated_by, ts=excluded.ts",
            (
                swarm_id,
                f"departed:{child_session[-8:]}",
                f"[{role}] {status or 'done'}: {trimmed}",
                child_session,
                now,
            ),
        )
    conn.commit()


def _roster_names(conn: sqlite3.Connection, swarm_id: str) -> dict[str, str]:
    """Lower-cased lane name -> session id, including numbered copies."""
    return {
        str(r["role"] or "").strip().lower(): r["child_session"]
        for r in conn.execute(
            "SELECT role, child_session FROM roster WHERE swarm_id=? AND state!='retired'",
            (swarm_id,),
        )
        if (r["role"] or "").strip()
    }


_NAME_EDGE = "_-"


def parse_mentions(text: str, names: dict[str, str]) -> tuple[list[str], bool, str]:
    """Who a message addresses, from the text itself.

    Agents already write "@backend can you check" — routing that costs nothing to
    honour is worth more than an addressing API nobody calls. Rules follow the
    reference implementation: an ``@`` at a word boundary, a name, then a
    non-name character; a numbered group (``parser`` for ``parser-1..k``) rings
    every copy; ``@all`` is a broadcast; ``@#channel`` sets the channel.

    Returns ``(sessions, broadcast, channel)``.
    """
    found: list[str] = []
    broadcast = False
    channel = ""
    body = text or ""
    for i, ch in enumerate(body):
        if ch != "@":
            continue
        if i and (body[i - 1].isalnum() or body[i - 1] in _NAME_EDGE):
            continue  # an email, not a mention
        token = ""
        rest = body[i + 1:]
        if rest.startswith("#"):
            token, rest = "#", rest[1:]
        for nxt in rest:
            if nxt.isalnum() or nxt in _NAME_EDGE:
                token += nxt
            else:
                break
        token = token.lower()
        if not token:
            continue
        if token.startswith("#"):
            candidate = token[1:]
            if candidate and candidate not in channel:
                channel = candidate
            continue
        if token == "all":
            broadcast = True
            continue
        hit = names.get(token)
        if hit is None:
            # A group: @parser rings parser-1..parser-k, and only if nothing is
            # named exactly "parser".
            group = [sid for name, sid in names.items() if name.startswith(token + "-") and name[len(token) + 1:].isdigit()]
            found.extend(group)
            continue
        found.append(hit)
    return list(dict.fromkeys(found)), broadcast, channel


def post(
    conn: sqlite3.Connection,
    swarm_id: str,
    sender: str,
    sender_role: str,
    kind: str,
    subject: str,
    body: str,
    to_child: str | None = None,
    sender_session: str = "",
    channel: str = DEFAULT_CHANNEL,
) -> int:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    subject = (subject or "").strip()[:MAX_SUBJECT]
    body = (body or "").strip()
    if not body:
        raise ValueError("body is required")
    if len(body) > MAX_BODY:
        raise ValueError(f"body exceeds {MAX_BODY} chars ({len(body)})")
    if (
        to_child
        and to_child != parent_session_of(conn, swarm_id)
        and not _roster_has(conn, swarm_id, to_child)
    ):
        raise ValueError(f"addressee {to_child!r} is not a live member of this swarm")
    channel = normalise_channel(channel)
    # Routing lives in the text: a body that names a lane addresses it, one that
    # names a channel posts there. `@all` stays a broadcast, as in the reference.
    try:
        named, _broadcast, named_channel = parse_mentions(body, _roster_names(conn, swarm_id))
    except Exception:
        named, named_channel = [], ""
    if named_channel and channel == DEFAULT_CHANNEL:
        channel = normalise_channel(named_channel)
    if named and not to_child:
        to_child = named[0]
    verdict, verdict_of = "", None
    if kind == "verdict":
        # A verdict is a decision about one report, or it is noise. Binding it
        # at post time (rather than at close time) is what stops a stale PASS
        # from certifying whatever was finished last.
        verdict, verdict_of = parse_verdict(subject, body)
        if verdict not in ("PASS", "FAIL"):
            raise ValueError(
                "a verdict says what it decided: subject PASS or FAIL (for example "
                "subject='PASS', body='of=12 re-ran the suite')"
            )
        done = {int(r["seq"]) for r in task_done_seqs(conn, swarm_id)}
        if verdict_of is None:
            verdict_of = max(done) if done else None
        if verdict_of is None:
            raise ValueError("a verdict answers a task_done, and nothing here was reported done")
        if int(verdict_of) not in done:
            raise ValueError(
                f"verdict of={verdict_of} names no task_done in this room "
                f"(reported: {', '.join(f'#{s}' for s in sorted(done)) or 'none'})"
            )
    cur = conn.execute(
        "INSERT INTO messages(swarm_id, sender, sender_session, sender_role, kind, subject, body,"
        " to_child, ts, channel, verdict, verdict_of)"
        " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            swarm_id, sender, sender_session or "", sender_role or "", kind, subject, body,
            to_child, _now(), channel, verdict or None, verdict_of,
        ),
    )
    msg_id = cur.lastrowid
    conn.execute(
        "DELETE FROM messages WHERE swarm_id=? AND id NOT IN"
        " (SELECT id FROM messages WHERE swarm_id=? ORDER BY id DESC LIMIT ?)",
        (swarm_id, swarm_id, RETAIN_MESSAGES),
    )
    if sender_session:
        conn.execute(
            "UPDATE roster SET last_seen_ts=? WHERE swarm_id=? AND child_session=?",
            (_now(), swarm_id, sender_session),
        )
        # A completion notice is the member going quiet, not leaving: the row
        # stays, the slot is kept, and `hive_wake` can put it back to work.
        if kind == "task_done":
            conn.execute(
                "UPDATE roster SET state='idle' WHERE swarm_id=? AND child_session=?"
                " AND state='active'",
                (swarm_id, sender_session),
            )
    conn.commit()
    return msg_id


def _roster_has(conn: sqlite3.Connection, swarm_id: str, child_session: str) -> bool:
    """True for a member that still holds a slot (idle and sleeping included)."""
    row = conn.execute(
        "SELECT 1 FROM roster WHERE swarm_id=? AND child_session=? AND state!='retired'",
        (swarm_id, child_session),
    ).fetchone()
    return row is not None


CURSOR_ALL = "*"  # the unfiltered cursor row: "I have read everything through seq N"


def _cursor_value(
    conn: sqlite3.Connection, swarm_id: str, child_session: str, channel: str = CURSOR_ALL
) -> int:
    cursor = conn.execute(
        "SELECT last_read FROM cursors WHERE swarm_id=? AND child_session=? AND channel=?",
        (swarm_id, child_session, channel),
    ).fetchone()
    return int(cursor["last_read"]) if cursor else 0


# One visibility rule for every reader: broadcasts, plus mail addressed to me,
# never my own posts. ``to_child`` may be a member session or the coordinator's.
_VISIBLE = (
    "m.swarm_id=? AND m.sender_session!=? AND (m.to_child IS NULL OR m.to_child=?)"
)

# Unread is three conditions, not one number: past the channel's own cursor,
# past the unfiltered cursor, and not individually acknowledged (a steered
# message is acked on its own, never by moving a cursor over its neighbours).
_UNREAD = _VISIBLE + """
  AND m.id > COALESCE((SELECT MAX(c.last_read) FROM cursors c
        WHERE c.swarm_id=m.swarm_id AND c.child_session=?
          AND (c.channel='*' OR c.channel=m.channel)), 0)
  AND NOT EXISTS (SELECT 1 FROM acked a
        WHERE a.swarm_id=m.swarm_id AND a.child_session=? AND a.seq=m.id)
"""


def _advance(
    conn: sqlite3.Connection,
    swarm_id: str,
    child_session: str,
    channel: str,
    seq: int,
) -> None:
    """Move one cursor forward and drop the per-message acks it now covers."""
    if not (swarm_id and child_session and seq):
        return
    channel = channel or CURSOR_ALL
    conn.execute(
        "INSERT INTO cursors(swarm_id, child_session, channel, last_read) VALUES(?,?,?,?)"
        " ON CONFLICT(swarm_id, child_session, channel) DO UPDATE SET"
        "  last_read=MAX(cursors.last_read, excluded.last_read)",
        (swarm_id, child_session, channel, int(seq)),
    )
    floor = _cursor_value(conn, swarm_id, child_session, CURSOR_ALL)
    chan_floor = _cursor_value(conn, swarm_id, child_session, channel)
    conn.execute(
        "DELETE FROM acked WHERE swarm_id=? AND child_session=? AND seq<=?",
        (swarm_id, child_session, max(floor, chan_floor)),
    )


def unread_count(
    conn: sqlite3.Connection,
    swarm_id: str,
    child_session: str,
    kinds: tuple[str, ...] | None = None,
    sender_session: str | None = None,
) -> int:
    sql = "SELECT COUNT(*) AS n FROM messages m WHERE " + _UNREAD
    params: list = [swarm_id, child_session, child_session, child_session, child_session]
    if kinds:
        sql += f" AND m.kind IN ({','.join('?' * len(kinds))})"
        params.extend(kinds)
    if sender_session:
        sql += " AND m.sender_session=?"
        params.append(sender_session)
    row = conn.execute(sql, params).fetchone()
    return int(row["n"])


def unread_map(conn: sqlite3.Connection, swarm_id: str) -> dict[str, int]:
    """Unread counts for every session with a cursor in this room.

    One query for the whole roster: the bus is read on every hook and on every
    status call, so a per-member round trip would be the wrong shape. The
    floor is ``MAX`` of the member's ``*`` cursor and its channel cursor —
    which is why a channel read no longer hides the other channels.
    """
    rows = conn.execute(
        "SELECT s.child_session AS session,"
        " (SELECT COUNT(*) FROM messages m WHERE m.swarm_id=s.swarm_id"
        "  AND m.sender_session!=s.child_session"
        "  AND (m.to_child IS NULL OR m.to_child=s.child_session)"
        "  AND m.id > COALESCE((SELECT MAX(c.last_read) FROM cursors c"
        "        WHERE c.swarm_id=m.swarm_id AND c.child_session=s.child_session"
        "          AND (c.channel='*' OR c.channel=m.channel)), 0)"
        "  AND NOT EXISTS (SELECT 1 FROM acked a WHERE a.swarm_id=m.swarm_id"
        "        AND a.child_session=s.child_session AND a.seq=m.id)) AS n"
        " FROM (SELECT DISTINCT swarm_id, child_session FROM cursors WHERE swarm_id=?) s",
        (swarm_id,),
    ).fetchall()
    return {r["session"]: int(r["n"]) for r in rows}


def unread_preview(
    conn: sqlite3.Connection,
    swarm_id: str,
    child_session: str,
    sample: int = PREVIEW_SAMPLE,
    kinds: tuple[str, ...] | None = None,
    sender_session: str | None = None,
) -> dict:
    """What a wake-up line needs: total, decisions pending, and a few messages.

    Read-only by contract — it never advances the caller's cursor, so the
    notice can repeat until the agent actually calls ``hive_inbox``. ``kinds``
    and ``sender_session`` narrow the count to what is allowed to wake this
    session (the primary hears its coordinator, not every specialist).
    """
    cols = "m.id, m.sender, m.sender_role, m.kind, m.subject, m.body, m.to_child, m.ts"
    total = unread_count(conn, swarm_id, child_session, kinds=kinds, sender_session=sender_session)
    decisions = unread_count(
        conn, swarm_id, child_session, kinds=("need_decision",), sender_session=sender_session
    ) if not kinds or "need_decision" in kinds else 0

    def _trim(row: sqlite3.Row) -> dict:
        msg = {k: row[k] for k in row.keys()}
        body = " ".join((msg.get("body") or "").split())
        msg["body"] = body[:PREVIEW_BODY_CHARS]
        return msg

    scope = ""
    scope_params: list = []
    if kinds:
        scope += f" AND m.kind IN ({','.join('?' * len(kinds))})"
        scope_params.extend(kinds)
    if sender_session:
        scope += " AND m.sender_session=?"
        scope_params.append(sender_session)

    base_params = [swarm_id, child_session, child_session, child_session, child_session]
    oldest_decision = None
    if decisions:
        row = conn.execute(
            "SELECT " + cols + " FROM messages m WHERE " + _UNREAD
            + " AND m.kind='need_decision'" + scope + " ORDER BY m.id ASC LIMIT 1",
            (*base_params, *scope_params),
        ).fetchone()
        oldest_decision = _trim(row) if row else None
    rows = conn.execute(
        "SELECT " + cols + " FROM messages m WHERE " + _UNREAD
        + scope + " ORDER BY m.id ASC LIMIT ?",
        (*base_params, *scope_params, max(1, min(int(sample), 10))),
    ).fetchall()
    msgs = [_trim(r) for r in rows]
    return {
        "unread": total,
        "needs_decision": decisions,
        "oldest_decision": oldest_decision,
        "oldest_unread": msgs[0] if msgs else None,
        "sample": msgs,
    }


def inbox(
    conn: sqlite3.Connection,
    swarm_id: str,
    child_session: str,
    limit: int = 20,
    channel: str = "",
) -> dict:
    limit = max(1, min(int(limit), 50))
    chan = normalise_channel(channel) if channel else ""
    sql = (
        "SELECT m.id, m.sender, m.sender_role, m.kind, m.subject, m.body, m.to_child,"
        " m.ts, m.channel FROM messages m WHERE " + _UNREAD
    )
    params: list = [swarm_id, child_session, child_session, child_session, child_session]
    if chan:
        sql += " AND m.channel=?"
        params.append(chan)
    sql += " ORDER BY m.id ASC LIMIT ?"
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    msgs = [dict(r) for r in rows]
    if msgs:
        # Only this channel's cursor moves. The ``*`` row is the unfiltered
        # read: a filtered read that moved it would eat the other channels.
        _advance(conn, swarm_id, child_session, chan or CURSOR_ALL, msgs[-1]["id"])
        conn.commit()
    return {"messages": msgs, "count": len(msgs)}


def read_window(
    conn: sqlite3.Connection,
    swarm_id: str,
    *,
    since: int = 0,
    limit: int = 50,
    query: str = "",
    before: int | None = None,
    channel: str = "",
    scope_session: str = "",
) -> dict:
    """A cursor-free view of the room: read the board without eating mail.

    ``inbox`` is the mailbox — it advances the caller's cursor and is scoped to
    broadcasts plus mail addressed to that member. This is the board: ordered
    by ``seq`` and it never writes, so a reading agent can page it with
    ``next_since`` / ``before`` or search it with ``query`` as often as it
    likes.

    ``scope_session`` narrows the window to what that session may see — the
    same rule the mailbox uses. An empty scope is the room-wide view, which the
    two ranks that own the wave may ask for and a worker may not.

    One extra row is fetched to answer "is there more?" without a second query.
    """
    limit = max(1, min(int(limit or 50), 200))
    since = max(0, int(since or 0))
    sql = (
        'SELECT id AS seq, sender, sender_session, sender_role, kind, subject, body,'
        ' to_child AS "to", ts, channel FROM messages WHERE swarm_id=? AND id>?'
    )
    params: list = [swarm_id, since]
    if scope_session:
        sql += " AND (to_child IS NULL OR to_child=? OR sender_session=?)"
        params.extend((scope_session, scope_session))
    if channel:
        sql += " AND channel=?"
        params.append(normalise_channel(channel))
    if before:
        sql += " AND id<?"
        params.append(int(before))
    if query:
        sql += " AND (subject LIKE ? OR body LIKE ? OR sender LIKE ?)"
        like = f"%{query}%"
        params.extend((like, like, like))
    sql += " ORDER BY id ASC LIMIT ?"
    params.append(limit + 1)
    rows = conn.execute(sql, params).fetchall()
    more = len(rows) > limit
    msgs = [dict(r) for r in rows[:limit]]
    return {
        "messages": msgs,
        "count": len(msgs),
        "more": more,
        "next_since": msgs[-1]["seq"] if msgs else since,
        "head_seq": head_seq(conn, swarm_id),
        "message_count": message_count(conn, swarm_id),
    }


def member_status(raw: str) -> str:
    """Collapse a roster status onto the board's closed set (active/done/departed)."""
    low = (raw or "").strip().lower()
    if low in {"active", "pending"}:
        return low
    return "done" if low in DONE_STATUSES else "departed"


def roster(conn: sqlite3.Connection, swarm_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT child_session, child_subagent, role, role_kind, parent_session,"
        " goal, status, state, summary, started_ts, stopped_ts, last_seen_ts, channels"
        " FROM roster WHERE swarm_id=? ORDER BY started_ts ASC",
        (swarm_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def recent(conn: sqlite3.Connection, swarm_id: str, limit: int = 10) -> list[dict]:
    rows = conn.execute(
        "SELECT id, sender, sender_role, kind, subject, to_child, ts FROM messages"
        " WHERE swarm_id=? ORDER BY id DESC LIMIT ?",
        (swarm_id, max(1, min(int(limit), 50))),
    ).fetchall()
    return [dict(r) for r in reversed(rows)]


def messages_window(
    conn: sqlite3.Connection, swarm_id: str, limit: int = 200
) -> list[dict]:
    """Newest ``limit`` messages in ascending order — the board's feed window.

    Read-only and cursor-free: rendering the room must never mark anything read.
    """
    rows = conn.execute(
        'SELECT id AS seq, sender, sender_session, sender_role, kind, subject, body,'
        ' to_child AS "to", ts, channel FROM messages WHERE swarm_id=?'
        ' ORDER BY id DESC LIMIT ?',
        (swarm_id, max(1, min(int(limit), 500))),
    ).fetchall()
    return [dict(r) for r in reversed(rows)]


def head_seq(conn: sqlite3.Connection, swarm_id: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(id), 0) AS n FROM messages WHERE swarm_id=?", (swarm_id,)
    ).fetchone()
    return int(row["n"])


def message_count(conn: sqlite3.Connection, swarm_id: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM messages WHERE swarm_id=?", (swarm_id,)
    ).fetchone()
    return int(row["n"])


def last_seen_map(conn: sqlite3.Connection, swarm_id: str) -> dict[str, float]:
    """Last activity per session: its newest post, else its roster timestamps."""
    rows = conn.execute(
        "SELECT sender_session AS session, MAX(ts) AS ts FROM messages"
        " WHERE swarm_id=? AND sender_session!='' GROUP BY sender_session",
        (swarm_id,),
    ).fetchall()
    return {r["session"]: float(r["ts"]) for r in rows}


def cursor_map(conn: sqlite3.Connection, swarm_id: str) -> dict[str, int]:
    """The furthest seq each member has read, across its channel cursors."""
    rows = conn.execute(
        "SELECT child_session, MAX(last_read) AS last_read FROM cursors"
        " WHERE swarm_id=? GROUP BY child_session",
        (swarm_id,),
    ).fetchall()
    return {r["child_session"]: int(r["last_read"]) for r in rows}


def _sweep_claims(conn: sqlite3.Connection, swarm_id: str) -> None:
    """Drop expired claims and commit — see the note inside."""
    # Committed even when nothing matched: an empty DELETE still opens a write
    # transaction, which would stay open on a long-lived reader (the board's
    # SSE connection) and block every other writer in the room.
    conn.execute(
        "DELETE FROM claims WHERE swarm_id=? AND expires_ts<=?", (swarm_id, _now())
    )
    conn.commit()


def claim(
    conn: sqlite3.Connection, swarm_id: str, item: str, holder: str, ttl: int = DEFAULT_CLAIM_TTL
) -> dict:
    item = (item or "").strip()
    if not item:
        raise ValueError("item is required")
    ttl = max(1, min(int(ttl), MAX_CLAIM_TTL))
    _sweep_claims(conn, swarm_id)
    now = _now()
    expires = now + ttl
    # Atomic take/renew: the conflict branch fires only when the SAME holder
    # re-claims (renewal) or the existing claim already expired. Two siblings
    # racing for a free item cannot both win — SQLite serializes the writes and
    # the loser's WHERE is false, so its rowcount is 0.
    cur = conn.execute(
        "INSERT INTO claims(swarm_id, item, holder, expires_ts, ts) VALUES(?, ?, ?, ?, ?)"
        " ON CONFLICT(swarm_id, item) DO UPDATE SET holder=excluded.holder,"
        " expires_ts=excluded.expires_ts, ts=excluded.ts"
        " WHERE claims.holder = excluded.holder OR claims.expires_ts <= ?",
        (swarm_id, item, holder, expires, now, now),
    )
    taken = cur.rowcount > 0
    if taken:
        conn.commit()
        return {"ok": True, "item": item, "holder": holder, "expires_in": ttl}
    row = conn.execute(
        "SELECT holder, expires_ts FROM claims WHERE swarm_id=? AND item=?",
        (swarm_id, item),
    ).fetchone()
    conn.commit()
    if row is None:  # swept between our insert and read: someone else won, retry once
        return claim(conn, swarm_id, item, holder, ttl)
    return {
        "ok": False,
        "held_by": row["holder"],
        "expires_in": max(0, int(row["expires_ts"] - now)),
    }


def release(conn: sqlite3.Connection, swarm_id: str, item: str, holder: str) -> dict:
    cur = conn.execute(
        "DELETE FROM claims WHERE swarm_id=? AND item=? AND holder=?",
        (swarm_id, (item or "").strip(), holder),
    )
    conn.commit()
    if cur.rowcount == 0:
        return {"ok": False, "error": f"{item!r} is not held by you"}
    return {"ok": True, "item": item}


def claim_conflicts(
    conn: sqlite3.Connection, swarm_id: str, child_session: str, items: list[str]
) -> list[dict]:
    """Claims on ``items`` held by somebody else (a live team, not a lock table)."""
    wanted = [i.strip() for i in items if i and i.strip()]
    if not wanted or not child_session:
        return []
    marks = ",".join("?" * len(wanted))
    rows = conn.execute(
        f"SELECT item, holder, expires_ts FROM claims WHERE swarm_id=? AND item IN ({marks})"
        " AND expires_ts>? AND holder!=?",
        (swarm_id, *wanted, _now(), child_session),
    ).fetchall()
    labels = {
        m["child_session"]: (m.get("role") or m["child_session"][-8:])
        for m in roster(conn, swarm_id)
    }
    return [
        {
            "item": r["item"],
            "holder": r["holder"],
            "holder_label": labels.get(r["holder"], ""),
            "expires_in": max(0, int(r["expires_ts"] - _now())),
        }
        for r in rows
    ]


def open_claims(conn: sqlite3.Connection, swarm_id: str, *, sweep: bool = True) -> list[dict]:
    """Claims that have not expired, oldest first.

    ``sweep=False`` is the reader's door: it filters expired rows in the query
    instead of deleting them, so a read-only surface (the board's /state) never
    opens a write transaction.

    The key is the holder's session id — a rename cannot orphan a claim. The
    lane label is rendered alongside it, from the roster, for humans.
    """
    if sweep:
        _sweep_claims(conn, swarm_id)
    rows = conn.execute(
        "SELECT item, holder, expires_ts FROM claims WHERE swarm_id=? AND expires_ts>? ORDER BY ts ASC",
        (swarm_id, _now()),
    ).fetchall()
    labels = {
        m["child_session"]: (m.get("role") or m["child_session"][-8:])
        for m in roster(conn, swarm_id)
    }
    now = _now()
    return [
        {
            "item": r["item"],
            "holder": r["holder"],
            "holder_label": labels.get(r["holder"], str(r["holder"]).split(" ")[0]),
            "expires_in": max(0, int(r["expires_ts"] - now)),
        }
        for r in rows
    ]


# ── spawn slots: the board's plan, claimed by the child that lands in it ─────


def register_slot(
    conn: sqlite3.Connection,
    swarm_id: str,
    role: str,
    goal: str = "",
    brief: str = "",
    role_kind_value: str = "",
    channels: Any = None,
) -> dict:
    """Record a pending member slot. Spawning is the coordinator's job, not ours."""
    role = (role or "").strip()[:80]
    if not role:
        raise ValueError("role is required")
    kind = kind_of_member(role, role_kind_value)
    goal = (goal or "").strip()
    if len(goal) > 1000:
        raise ValueError("goal exceeds 1000 chars")
    brief = (brief or "").strip()
    if len(brief) > MAX_SLOT_BRIEF:
        raise ValueError(f"brief exceeds {MAX_SLOT_BRIEF} chars ({len(brief)})")
    raw_channels = channels
    if isinstance(raw_channels, str):
        raw_channels = [c for c in re.split(r"[,\s]+", raw_channels) if c]
    values = [normalise_channel(c) for c in (raw_channels or [])]
    stored = "*" if not values or "*" in values else ",".join(dict.fromkeys(values))
    cur = conn.execute(
        "INSERT INTO slots(swarm_id, role, role_kind, goal, brief, status, created_ts, channels)"
        " VALUES(?, ?, ?, ?, ?, 'pending', ?, ?)",
        (swarm_id, role, kind, goal, brief, _now(), stored),
    )
    conn.commit()
    return {
        "slot_id": cur.lastrowid,
        "role": role,
        "role_kind": kind,
        "goal": goal,
        "brief": brief,
        "status": "pending",
        "channels": stored,
    }


def claim_slot(
    conn: sqlite3.Connection, swarm_id: str, child_session: str, role: str = ""
) -> dict | None:
    """Bind a newly started child to a pending slot: role match first, else oldest.

    A child that matches no slot simply runs unregistered-as-planned — the bus
    never blocks a spawn because the plan was silent about it.
    """
    if not child_session:
        raise ValueError("child_session is required")
    row = None
    role = (role or "").strip()
    if role:
        row = conn.execute(
            "SELECT * FROM slots WHERE swarm_id=? AND status='pending'"
            " AND lower(role)=lower(?) ORDER BY slot_id ASC LIMIT 1",
            (swarm_id, role),
        ).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT * FROM slots WHERE swarm_id=? AND status='pending'"
            " ORDER BY slot_id ASC LIMIT 1",
            (swarm_id,),
        ).fetchone()
    if row is None:
        return None
    cur = conn.execute(
        "UPDATE slots SET status='active', child_session=?, claimed_ts=?"
        " WHERE slot_id=? AND status='pending'",
        (child_session, _now(), row["slot_id"]),
    )
    if cur.rowcount == 0:  # lost the race to another child: do not fight for it
        conn.commit()
        return None
    conn.commit()
    slot = dict(row)
    slot.update(status="active", child_session=child_session)
    return slot


def finish_slot(
    conn: sqlite3.Connection, swarm_id: str, child_session: str, status: str = "done"
) -> int:
    """Close the slot a departing child holds; returns rows touched."""
    status = status if status in ("done", "departed") else "done"
    cur = conn.execute(
        "UPDATE slots SET status=? WHERE swarm_id=? AND child_session=? AND status='active'",
        (status, swarm_id, child_session),
    )
    conn.commit()
    return int(cur.rowcount or 0)


def slots(
    conn: sqlite3.Connection,
    swarm_id: str,
    *,
    status: str | None = None,
    limit: int | None = None,
) -> list[dict]:
    """The room's spawn plan, oldest first; ``status``/``limit`` narrow it."""
    sql = (
        "SELECT slot_id, role, role_kind, goal, brief, status, child_session, created_ts, claimed_ts,"
        " kind, gate, outputs, attempt, depends_on, started_ts, ended_ts"
        " FROM slots WHERE swarm_id=?"
    )
    params: list = [swarm_id]
    if status:
        sql += " AND status=?"
        params.append(status)
    sql += " ORDER BY slot_id ASC"
    if limit:
        sql += " LIMIT ?"
        params.append(int(limit))
    rows = conn.execute(sql, params).fetchall()
    now = _now()
    out = []
    for r in rows:
        slot = dict(r)
        slot["age_s"] = max(0, int(now - (r["created_ts"] or now)))
        out.append(slot)
    return out


# ── artifacts: what a step produced, as a typed object ───────────────────────
#
# A message is talk; an artifact is evidence. It is addressed to a step, typed,
# and unique per (producer, step, name, attempt) so a retried result replaces
# itself instead of doubling — the failure both OpenAI and Anthropic document
# when a run is resumed mid-tool-call.

MAX_ARTIFACT_BODY = 8000
ARTIFACT_TYPES = frozenset(
    {"plan", "result", "patch", "report", "verdict", "evidence", "handoff", "review", "note"}
)


def artifact_add(
    conn: sqlite3.Connection,
    swarm_id: str,
    producer: str,
    name: str,
    type_value: str = "result",
    body: str = "",
    meta: str = "",
    step_id: int = 0,
    attempt: int = 1,
) -> dict:
    """Write an artifact; the same (producer, step, name, attempt) is replaced."""
    producer = (producer or "").strip()
    if not producer:
        raise ValueError("producer is required")
    name = (name or "").strip()[:80]
    if not name:
        raise ValueError("name is required")
    type_value = (type_value or "result").strip().lower()
    if type_value not in ARTIFACT_TYPES:
        raise ValueError(f"unknown artifact type {type_value!r} — use {', '.join(sorted(ARTIFACT_TYPES))}")
    body = body or ""
    if len(body) > MAX_ARTIFACT_BODY:
        raise ValueError(f"body exceeds {MAX_ARTIFACT_BODY} chars ({len(body)}) — write it to a file and name it")
    attempt = max(1, int(attempt or 1))
    step_id = int(step_id or 0)
    now = _now()
    seq = _next_trail(conn)
    row = conn.execute(
        "SELECT id FROM artifacts WHERE swarm_id=? AND producer=? AND step_id=? AND name=? AND attempt=?",
        (swarm_id, producer, step_id, name, attempt),
    ).fetchone()
    replaced = bool(row)
    if row:
        conn.execute(
            "UPDATE artifacts SET type=?, body=?, meta=?, created_ts=?, trail_seq=? WHERE id=?",
            (type_value, body, meta or "", now, seq, row["id"]),
        )
        artifact_id = int(row["id"])
    else:
        cur = conn.execute(
            "INSERT INTO artifacts(swarm_id, step_id, name, type, body, meta, producer, attempt, created_ts, trail_seq)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (swarm_id, step_id, name, type_value, body, meta or "", producer, attempt, now, seq),
        )
        artifact_id = int(cur.lastrowid or 0)
    conn.commit()
    return {
        "id": artifact_id,
        "name": name,
        "type": type_value,
        "step_id": step_id,
        "attempt": attempt,
        "replaced": replaced,
        "trail_seq": seq,
    }


def artifact_list(
    conn: sqlite3.Connection,
    swarm_id: str,
    *,
    step_id: int | None = None,
    type_value: str | None = None,
    limit: int = 50,
) -> list[dict]:
    sql = "SELECT * FROM artifacts WHERE swarm_id=?"
    params: list = [swarm_id]
    if step_id is not None:
        sql += " AND step_id=?"
        params.append(int(step_id))
    if type_value:
        sql += " AND type=?"
        params.append(type_value)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, int(limit)))
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def artifact_get(conn: sqlite3.Connection, swarm_id: str, name: str, step_id: int = 0) -> dict | None:
    row = conn.execute(
        "SELECT * FROM artifacts WHERE swarm_id=? AND step_id=? AND name=? ORDER BY id DESC LIMIT 1",
        (swarm_id, int(step_id or 0), (name or "").strip()),
    ).fetchone()
    return dict(row) if row else None


def trail_window(conn: sqlite3.Connection, swarm_id: str, *, after: int = 0, limit: int = 200) -> list[dict]:
    """The room's timeline in order, optionally only what happened after a point."""
    rows = conn.execute(
        "SELECT * FROM trail WHERE swarm_id=? AND seq>? ORDER BY seq ASC LIMIT ?",
        (swarm_id, int(after or 0), max(1, int(limit))),
    ).fetchall()
    return [dict(r) for r in rows]


def trail_head(conn: sqlite3.Connection, swarm_id: str) -> int:
    row = conn.execute("SELECT MAX(seq) AS s FROM trail WHERE swarm_id=?", (swarm_id,)).fetchone()
    return int(row["s"] or 0) if row else 0


# ── steps: the unit of work a wave is made of ────────────────────────────────
#
# The table is still named ``slots`` for history; a row is a step. A step is a
# ``lane`` (an agent does the work) or a ``gate`` (the bus checks a condition),
# and its ``gate`` column is a closed-set JSON spec — never an expression, so
# the plugin cannot drift into being a scheduler with an evaluator.
STEP_OPEN = ("pending", "active", "waiting")
STEP_STATES = ("pending", "active", "waiting", "done", "failed", "skipped")
STEP_LEGAL = {
    "pending": {"active", "skipped", "failed"},
    "active": {"waiting", "done", "failed", "skipped"},
    "waiting": {"active", "failed"},
    "done": set(),
    "failed": {"pending"},
    "skipped": set(),
}

# What an agent may *do* from a state. The bus speaks states; a lane speaks
# actions, so the brief and the step responses translate rather than make the
# model invert this table in its head.
STEP_ACTIONS = {
    "pending": ["start", "skip"],
    "active": ["complete", "fail", "skip", "waiting"],
    "waiting": ["start", "fail"],
    "failed": ["retry"],
    "done": [],
    "skipped": [],
}


def step_actions(state: str) -> list[str]:
    """The moves an agent can make from a step's current state."""
    return list(STEP_ACTIONS.get(state or "pending", []))


def step_get(conn: sqlite3.Connection, swarm_id: str, slot_id: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM slots WHERE swarm_id=? AND slot_id=?", (swarm_id, int(slot_id))
    ).fetchone()
    return dict(row) if row else None


def step_for_session(conn: sqlite3.Connection, swarm_id: str, child_session: str) -> dict | None:
    """The step a lane is holding — newest first, so a retry outranks its predecessor."""
    row = conn.execute(
        "SELECT * FROM slots WHERE swarm_id=? AND child_session=? ORDER BY slot_id DESC LIMIT 1",
        (swarm_id, child_session),
    ).fetchone()
    return dict(row) if row else None


def step_set_status(
    conn: sqlite3.Connection, swarm_id: str, slot_id: int, status: str, reason: str = ""
) -> dict:
    """Move a step, or refuse with the moves that are legal from where it is."""
    step = step_get(conn, swarm_id, slot_id)
    if not step:
        raise ValueError(f"no step {slot_id} in this room")
    current = step["status"] or "pending"
    status = (status or "").strip().lower()
    if status not in STEP_STATES:
        raise ValueError(f"unknown step state {status!r} — use {', '.join(STEP_STATES)}")
    if status == current and status in ("active", "done", "skipped", "waiting"):
        # Repeating a move is not an error: a lane that says "start" twice is
        # telling the truth about its own state, and a refusal there teaches it
        # the wrong lesson.
        return {"id": int(slot_id), "from": current, "to": status, "reason": reason, "noop": True}
    allowed = STEP_LEGAL.get(current, set())
    if status not in allowed:
        legal = ", ".join(sorted(allowed)) or "nothing (it is terminal)"
        raise ValueError(f"step {slot_id} is {current}; from {current} you may go to {legal}")
    now = _now()
    if status == "active":
        conn.execute(
            "UPDATE slots SET status='active', claimed_ts=?, started_ts=COALESCE(started_ts, ?)"
            " WHERE slot_id=?",
            (now, now, int(slot_id)),
        )
    elif status in ("done", "failed", "skipped"):
        conn.execute(
            "UPDATE slots SET status=?, ended_ts=? WHERE slot_id=?", (status, now, int(slot_id))
        )
    elif status == "pending":
        conn.execute(
            "UPDATE slots SET status='pending', attempt=attempt+1, ended_ts=NULL WHERE slot_id=?",
            (int(slot_id),),
        )
    else:
        conn.execute("UPDATE slots SET status=? WHERE slot_id=?", (status, int(slot_id)))
    conn.commit()
    return {"id": int(slot_id), "from": current, "to": status, "reason": reason}


def step_evidence(conn: sqlite3.Connection, swarm_id: str, step: dict) -> dict:
    """What a finished step can actually show: artifacts, and real tool calls."""
    slot_id = int(step["slot_id"])
    arts = conn.execute(
        "SELECT COUNT(*) AS n FROM artifacts WHERE swarm_id=? AND step_id=?", (swarm_id, slot_id)
    ).fetchone()
    who = step.get("child_session") or ""
    since = step.get("started_ts") or step.get("created_ts") or 0
    calls = 0
    if who:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM events WHERE swarm_id=? AND child_session=? AND ts>=?",
            (swarm_id, who, since),
        ).fetchone()
        calls = int(row["n"] or 0) if row else 0
    return {"artifacts": int(arts["n"] or 0) if arts else 0, "tool_calls": calls}


def gate_check(conn: sqlite3.Connection, swarm_id: str, step: dict) -> dict:
    """Evaluate a step's gate. Closed set, read-only, and never a guess."""
    raw = step.get("gate") or ""
    if not raw:
        return {"ok": True, "kind": "none"}
    try:
        spec = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except Exception:
        return {"ok": False, "kind": "unreadable", "need": "gate must be a JSON object"}
    kind = str(spec.get("kind") or "")
    if kind == "artifact":
        name = str(spec.get("name") or "result")
        hit = conn.execute(
            "SELECT 1 FROM artifacts WHERE swarm_id=? AND step_id=? AND name=?",
            (swarm_id, int(step["slot_id"]), name),
        ).fetchone()
        return {"ok": bool(hit), "kind": kind, "need": f"hive_result(name={name!r})"}
    if kind == "all":
        ids = [int(x) for x in (spec.get("of") or [])]
        if not ids:
            return {"ok": False, "kind": kind, "need": "the 'of' list is empty"}
        marks = ",".join("?" * len(ids))
        rows = conn.execute(
            f"SELECT slot_id, status FROM slots WHERE swarm_id=? AND slot_id IN ({marks})",
            [swarm_id, *ids],
        ).fetchall()
        waiting = [int(r["slot_id"]) for r in rows if r["status"] not in ("done", "skipped")]
        missing = [i for i in ids if i not in {int(r["slot_id"]) for r in rows}]
        ok = not waiting and not missing
        return {"ok": ok, "kind": kind, "need": f"waiting on steps {sorted(waiting + missing)}"}
    if kind == "evidence":
        # A command that actually ran, with the exit status it produced. This is
        # the difference between "tests pass" as a sentence and as a fact: the
        # event is written by the tool call, not by the lane's summary of it.
        needle = str(spec.get("match") or spec.get("command") or "").strip()
        want_ok = bool(spec.get("ok", True))
        who = step.get("child_session") or ""
        since = step.get("started_ts") or step.get("created_ts") or 0
        sql = "SELECT target, status, ts FROM events WHERE swarm_id=? AND child_session=? AND ts>=?"
        params: list = [swarm_id, who, since]
        if needle:
            sql += " AND (target LIKE ? OR tool LIKE ?)"
            params += [f"%{needle}%", f"%{needle}%"]
        if want_ok:
            sql += " AND lower(status) IN ('ok','success','0','passed','done')"
        row = conn.execute(sql + " ORDER BY id DESC LIMIT 1", params).fetchone()
        need = (
            f"run {needle!r} and let the tool call be recorded"
            if needle
            else "run the command this step is about"
        )
        if want_ok:
            need += " — it must exit clean; a failure is not evidence of success"
        return {"ok": bool(row), "kind": kind, "need": need}
    if kind == "verdict":
        row = conn.execute(
            "SELECT 1 FROM messages WHERE swarm_id=? AND kind='verdict' AND upper(verdict)='PASS'"
            " AND sender_session!='' AND sender_session!=? ORDER BY id DESC LIMIT 1",
            (swarm_id, step.get("child_session") or ""),
        ).fetchone()
        return {
            "ok": bool(row),
            "kind": kind,
            "need": "a verdict PASS from a member that did not do the work "
            "(hive_post(kind='verdict', subject='PASS', body='of=<seq> …'))",
        }
    return {"ok": False, "kind": kind or "unknown", "need": f"unknown gate kind {kind!r}"}


def wave_blockers(conn: sqlite3.Connection, swarm_id: str) -> dict:
    """What stops a wave from closing: running steps, and claims with nothing behind them.

    A legacy plan left a few ``pending`` slots behind and closed anyway, so a
    pending step only blocks when it carries a gate — that is, when the wave
    declared it. A step that is ``active`` or ``waiting`` always blocks.
    """
    flush_events(conn)
    rows = conn.execute("SELECT * FROM slots WHERE swarm_id=?", (swarm_id,)).fetchall()
    open_steps: list[dict] = []
    unsupported: list[dict] = []
    for row in rows:
        step = dict(row)
        status = step["status"] or "pending"
        declared = bool((step["gate"] or "").strip())
        if status in ("active", "waiting") or (status == "pending" and declared):
            open_steps.append({"id": int(step["slot_id"]), "role": step["role"], "status": status})
        elif status == "done" and declared:
            # A done step must be able to show the thing it promised, whatever
            # kind of gate it declared. "Any tool call" was too generous: a lane
            # could read a file and call that evidence that it ran the tests.
            gate = gate_check(conn, swarm_id, step)
            if not gate["ok"]:
                unsupported.append(
                    {
                        "id": int(step["slot_id"]),
                        "role": step["role"],
                        "gate": gate.get("kind"),
                        "need": gate.get("need", ""),
                    }
                )
    return {"open": open_steps, "unsupported": unsupported, "ok": not open_steps and not unsupported}


def metrics(conn: sqlite3.Connection, swarm_id: str) -> dict:
    """Counters and ratios a bus can honestly produce — and no quality claim.

    Every number here is about coordination: who spoke, what was repeated, what
    finished without evidence. None of it says the work was correct, so each
    ratio is paired with the denominator that keeps it from flattering the
    system. Read-only.
    """
    flush_events(conn)
    steps = [dict(r) for r in conn.execute("SELECT * FROM slots WHERE swarm_id=?", (swarm_id,))]
    done = [s for s in steps if (s["status"] or "") == "done"]
    verified = 0
    for step in done:
        n = conn.execute(
            "SELECT COUNT(*) AS n FROM artifacts WHERE swarm_id=? AND step_id=?",
            (swarm_id, int(step["slot_id"])),
        ).fetchone()
        if int(n["n"] or 0):
            verified += 1
    events = conn.execute(
        "SELECT child_session, tool, target FROM events WHERE swarm_id=?", (swarm_id,)
    ).fetchall()
    seen: dict[tuple[str, str, str], int] = {}
    for e in events:
        key = (e["child_session"], e["tool"], (e["target"] or "").lower())
        seen[key] = seen.get(key, 0) + 1
    repeats = sum(v - 1 for v in seen.values() if v > 1)
    verdicts = conn.execute(
        "SELECT upper(verdict) AS v, COUNT(*) AS n FROM messages"
        " WHERE swarm_id=? AND kind='verdict' AND verdict IS NOT NULL AND verdict!=''"
        " GROUP BY upper(verdict)",
        (swarm_id,),
    ).fetchall()
    tally = {str(r["v"]): int(r["n"]) for r in verdicts}
    passed, failed = tally.get("PASS", 0), tally.get("FAIL", 0)
    messages = conn.execute(
        "SELECT COUNT(*) AS n FROM messages WHERE swarm_id=?", (swarm_id,)
    ).fetchone()
    total_events = len(events)
    return {
        "steps": {
            "total": len(steps),
            "done": len(done),
            "open": sum(1 for s in steps if (s["status"] or "") in ("active", "waiting", "pending")),
            "failed": sum(1 for s in steps if (s["status"] or "") == "failed"),
        },
        # done without a result: the closest honest proxy for "claimed, not shown".
        "unverified_completion_rate": round((len(done) - verified) / len(done), 3) if done else None,
        "redundant_work_rate": round(repeats / total_events, 3) if total_events else None,
        "verdict_fail_rate": round(failed / (passed + failed), 3) if (passed + failed) else None,
        "messages_per_done_step": round(int(messages["n"]) / len(done), 1) if done else None,
        "counts": {
            "messages": int(messages["n"] or 0),
            "tool_calls": total_events,
            "artifacts": sum(
                1 for _ in conn.execute("SELECT 1 FROM artifacts WHERE swarm_id=?", (swarm_id,))
            ),
            "verdicts_pass": passed,
            "verdicts_fail": failed,
        },
        "note": (
            "Coordination only: these prove how a wave ran, never whether the work was right. "
            "done is self-reported, so read the unverified rate beside it."
        ),
    }


def set_wave(
    conn: sqlite3.Connection,
    swarm_id: str,
    *,
    template: str = "",
    goal: str = "",
    acceptance: str = "",
    max_members: int | None = None,
) -> dict:
    """Record what this room is for: the shape, the goal, and what done means."""
    sets: list[str] = []
    params: list = []
    for column, value in (("template", template), ("goal", goal), ("acceptance", acceptance)):
        if value:
            sets.append(f"{column}=?")
            params.append(value.strip()[:2000])
    if max_members is not None:
        sets.append("max_members=?")
        params.append(max(0, int(max_members)))
    if sets:
        conn.execute(f"UPDATE swarms SET {', '.join(sets)} WHERE swarm_id=?", [*params, swarm_id])
        conn.commit()
    row = conn.execute("SELECT * FROM swarms WHERE swarm_id=?", (swarm_id,)).fetchone()
    out = dict(row) if row else {}
    return {
        "template": out.get("template", ""),
        "goal": out.get("goal", ""),
        "acceptance": out.get("acceptance", ""),
        "max_members": int(out.get("max_members") or 0),
    }


# ── escalations: one hop up, with a holder and a record of what was tried ────
#
# The ladder is the topology read backwards: a lane escalates to its parent, the
# coordinator to the primary, the primary to the owner. Nobody skips a rank, and
# the answer travels back down the same road.

OWNER = "owner"


def escalation_target(conn: sqlite3.Connection, swarm_id: str, session_id: str) -> str:
    """One rank up: the parent lane, or the primary, or the owner."""
    root = parent_session_of(conn, swarm_id)
    if not session_id or session_id == root:
        return OWNER
    row = conn.execute(
        "SELECT parent_session FROM roster WHERE swarm_id=? AND child_session=?",
        (swarm_id, session_id),
    ).fetchone()
    parent = (row["parent_session"] if row else "") or ""
    if not parent or parent == root:
        return root or OWNER
    return parent


def escalate(
    conn: sqlite3.Connection,
    swarm_id: str,
    *,
    asked_by: str,
    question: str,
    tried: str = "",
    step_id: int = 0,
    to: str = "",
) -> dict:
    """Open an escalation and mark the asking step blocked on it."""
    question = (question or "").strip()
    if not question:
        raise ValueError("question is required — say what you cannot decide")
    holder = (to or "").strip() or escalation_target(conn, swarm_id, asked_by)
    now = _now()
    cur = conn.execute(
        "INSERT INTO escalations(swarm_id, step_id, asked_by, holder, question, tried, state,"
        " created_ts, updated_ts) VALUES(?,?,?,?,?,?,'open',?,?)",
        (swarm_id, int(step_id or 0), asked_by, holder, question[:1000], (tried or "")[:1000], now, now),
    )
    conn.commit()
    if step_id:
        step = step_get(conn, swarm_id, step_id)
        if step and step["status"] == "active":
            step_set_status(conn, swarm_id, step_id, "waiting", question[:200])
    return {
        "id": int(cur.lastrowid or 0),
        "holder": holder,
        "asked_by": asked_by,
        "state": "open",
        "step_id": int(step_id or 0),
    }


def escalation_get(conn: sqlite3.Connection, swarm_id: str, escalation_id: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM escalations WHERE swarm_id=? AND id=?", (swarm_id, int(escalation_id))
    ).fetchone()
    return dict(row) if row else None


def escalation_list(conn: sqlite3.Connection, swarm_id: str, state: str = "") -> list[dict]:
    sql = "SELECT * FROM escalations WHERE swarm_id=?"
    params: list = [swarm_id]
    if state:
        sql += " AND state=?"
        params.append(state)
    sql += " ORDER BY id DESC LIMIT 50"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def resolve_escalation(
    conn: sqlite3.Connection, swarm_id: str, escalation_id: int, *, by: str, answer: str
) -> dict:
    """Answer an escalation: only its holder, or the room's parent, may."""
    esc = escalation_get(conn, swarm_id, escalation_id)
    if not esc:
        raise ValueError(f"no escalation {escalation_id} in this room")
    if esc["state"] != "open":
        raise ValueError(f"escalation {escalation_id} is already {esc['state']}")
    root = parent_session_of(conn, swarm_id)
    if by not in (esc["holder"], root) and esc["holder"] != OWNER:
        raise ValueError(
            f"escalation {escalation_id} is held by {esc['holder']}: only the holder, the primary, "
            "or the owner answers it"
        )
    answer = (answer or "").strip()
    if not answer:
        raise ValueError("answer is required")
    now = _now()
    conn.execute(
        "UPDATE escalations SET state='resolved', answer=?, resolved_ts=?, updated_ts=? WHERE id=?",
        (answer[:2000], now, now, int(escalation_id)),
    )
    conn.commit()
    if esc["step_id"]:
        step = step_get(conn, swarm_id, int(esc["step_id"]))
        if step and step["status"] == "waiting":
            step_set_status(conn, swarm_id, int(esc["step_id"]), "active", "escalation resolved")
    asker = esc["asked_by"]
    try:
        post(
            conn,
            swarm_id,
            by,
            ROLE_COORDINATOR if by != root else ROLE_PRIMARY,
            "directive",
            "escalation resolved",
            answer[:MAX_BODY],
            asker if asker != root else None,
            sender_session=by,
        )
    except Exception:
        pass  # the escalation is answered even if the notification cannot land
    return {"id": int(escalation_id), "state": "resolved", "answer": answer[:2000], "answered_by": by}


def escalate_up(
    conn: sqlite3.Connection, swarm_id: str, escalation_id: int, *, by: str, tried: str = ""
) -> dict:
    """Pass an escalation one rank up, keeping everything attempted so far."""
    esc = escalation_get(conn, swarm_id, escalation_id)
    if not esc:
        raise ValueError(f"no escalation {escalation_id} in this room")
    if esc["state"] != "open":
        raise ValueError(f"escalation {escalation_id} is already {esc['state']}")
    if by != esc["holder"]:
        raise ValueError(f"escalation {escalation_id} is held by {esc['holder']}, not by {by}")
    nxt = escalation_target(conn, swarm_id, esc["holder"])
    if nxt == esc["holder"]:
        raise ValueError("this escalation is already at the top of the ladder")
    record = (esc["tried"] or "").strip()
    note = (tried or "").strip()
    if note:
        record = (record + "\n" if record else "") + f"[{by}] {note}"[:800]
    conn.execute(
        "UPDATE escalations SET holder=?, tried=?, updated_ts=? WHERE id=?",
        (nxt, record, _now(), int(escalation_id)),
    )
    conn.commit()
    return {"id": int(escalation_id), "holder": nxt, "tried": record, "state": "open"}


TEMPLATES = ("chain", "fanout", "review-loop")


def template_steps(
    conn: sqlite3.Connection, swarm_id: str, template: str, lanes: list[str] | None = None
) -> list[dict]:
    """Lay out a wave as steps that already carry their output and their gate.

    The three shapes are the ones whose value survives when we are not the
    executor: a pipeline, a fan-out with a join, and a producer judged by a
    lane that did not do the work. Anything more general would be a graph
    language, and this plugin's promise is that there is nothing to author.
    """
    template = (template or "").strip().lower()
    if template not in TEMPLATES:
        raise ValueError(f"unknown template {template!r} — use {', '.join(TEMPLATES)}")
    names = [str(n).strip() for n in (lanes or []) if str(n).strip()]
    created: list[dict] = []

    def _add(role: str, goal: str, *, kind: str = "lane", gate: dict | None = None,
             outputs: str = "") -> int:
        row = register_slot(conn, swarm_id, role, goal=goal, role_kind_value=kind)
        conn.execute(
            "UPDATE slots SET kind=?, gate=?, outputs=? WHERE slot_id=?",
            (kind, json.dumps(gate) if gate else "", outputs, int(row["slot_id"])),
        )
        conn.commit()
        created.append(
            {"id": int(row["slot_id"]), "role": role, "kind": kind, "gate": gate, "outputs": outputs}
        )
        return int(row["slot_id"])

    if template == "chain":
        names = names or ["step-a", "step-b", "step-c"]
        prev = 0
        for i, name in enumerate(names, 1):
            sid = _add(name, f"step {i} of {len(names)}: produce 'result' for {name}",
                       gate={"kind": "artifact", "name": "result"}, outputs="result")
            if prev:
                conn.execute("UPDATE slots SET depends_on=? WHERE slot_id=?", (prev, sid))
            prev = sid
        conn.commit()
    elif template == "fanout":
        names = names or ["lane-a", "lane-b", "lane-c"]
        ids = [
            _add(name, f"independent slice: produce 'result' for {name}",
                 gate={"kind": "artifact", "name": "result"}, outputs="result")
            for name in names
        ]
        _add("join", f"wait for {len(ids)} slices, then report", kind="gate",
             gate={"kind": "all", "of": ids}, outputs="report")
    else:  # review-loop
        produce = _add(names[0] if names else "author", "produce the work and its evidence",
                       gate={"kind": "artifact", "name": "result"}, outputs="result")
        review = _add("judge", "review the work and post a verdict",
                      kind="gate", gate={"kind": "verdict"}, outputs="verdict")
        conn.execute("UPDATE slots SET depends_on=? WHERE slot_id=?", (produce, review))
        revise = _add(names[1] if len(names) > 1 else "author",
                      f"revise in response to the review; attempt bound by the step's max try",
                      gate={"kind": "artifact", "name": "result"}, outputs="result")
        conn.execute("UPDATE slots SET depends_on=? WHERE slot_id=?", (review, revise))
        conn.commit()
    return created


def note_set(conn: sqlite3.Connection, swarm_id: str, key: str, value: str, updated_by: str) -> None:
    key = (key or "").strip()
    if not key:
        raise ValueError("key is required")
    if len(value) > MAX_NOTE_VALUE:
        raise ValueError(f"value exceeds {MAX_NOTE_VALUE} chars ({len(value)})")
    conn.execute(
        "INSERT INTO notes(swarm_id, key, value, updated_by, ts) VALUES(?, ?, ?, ?, ?)"
        " ON CONFLICT(swarm_id, key) DO UPDATE SET"
        " value=excluded.value, updated_by=excluded.updated_by, ts=excluded.ts",
        (swarm_id, key, value, updated_by or "", _now()),
    )
    # Notes are a working set, not an archive: an unbounded key space is how a
    # 3.9 MB bus became 3.9 MB in the first place. Newest NOTE_RETAIN survive.
    prune_notes(conn, swarm_id)
    conn.commit()


def note_get(conn: sqlite3.Connection, swarm_id: str, key: str) -> dict | None:
    row = conn.execute(
        "SELECT key, value, updated_by, ts FROM notes WHERE swarm_id=? AND key=?",
        (swarm_id, (key or "").strip()),
    ).fetchone()
    return dict(row) if row else None


def note_list(conn: sqlite3.Connection, swarm_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT key, substr(value, 1, 120) AS preview, updated_by, ts FROM notes"
        " WHERE swarm_id=? ORDER BY ts ASC",
        (swarm_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def note_count(conn: sqlite3.Connection, swarm_id: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM notes WHERE swarm_id=?", (swarm_id,)
    ).fetchone()
    return int(row["n"])


def status(conn: sqlite3.Connection, swarm_id: str, *, sweep_claims: bool = False) -> dict:
    # Reads are reads: sweeping deletes expired claims and moves lifecycle
    # states, so it belongs to the write paths (claim, register, retire) and to
    # an explicit ``sweep_claims=True``. Defaulting to False is what stops
    # hive_status/hive_members from deleting rows a caller only asked to see.
    if sweep_claims:
        sweep_lifecycle(conn, swarm_id)
    members = roster(conn, swarm_id)
    unread = unread_map(conn, swarm_id)
    seen = last_seen_map(conn, swarm_id)
    cursors = cursor_map(conn, swarm_id)
    ev_map = latest_events(conn, swarm_id)
    now = _now()
    parent = parent_session_of(conn, swarm_id)
    for m in members:
        sid = m["child_session"]
        m["role_kind"] = kind_of_member(m.get("role") or "", m.get("role_kind"))
        last = max(
            seen.get(sid, 0.0),
            m.get("last_seen_ts") or 0.0,
            m["started_ts"] or 0.0,
            m["stopped_ts"] or 0.0,
        )
        m["last_seen_ts"] = last or None
        m["last_seen_s"] = max(0, int(now - last)) if last else None
        m["state"] = effective_state(m.get("state") or STATE_ACTIVE, last, now)
        m["unread"] = int(unread.get(sid, 0))
        m["last_read"] = int(cursors.get(sid, 0))
        m["depth"] = 1 if not m.get("parent_session") or m["parent_session"] == parent else 2
        m["subagent_id"] = m.get("child_subagent") or ""
        # Activity is evidence, not a guess: the child's own tool calls pass
        # through the hook, so "quiet" means nothing ran and nothing was said.
        ev = ev_map.get(sid) or {}
        m["channels"] = (m.get("channels") or "*")
        m["name"] = m.get("role") or sid[-8:]
        m["kind"] = m.get("role_kind") or kind_of_member(m.get("role") or "", "")
        m["last_tool"] = ev.get("tool") or ""
        quiet = now - last
        if ev.get("ts"):
            quiet = min(quiet, now - float(ev["ts"]))
        m["quiet_s"] = max(0, int(quiet)) if (last or ev) else None
        # A lane waiting on an answer is parked, not stalled: in the reference
        # system a parked agent is free and healthy, and alarming on it is the
        # classic false positive that teaches everyone to ignore the alarm.
        step = conn.execute(
            "SELECT status, kind, wake_mode FROM slots WHERE swarm_id=? AND child_session=?"
            " ORDER BY slot_id DESC LIMIT 1",
            (swarm_id, sid),
        ).fetchone()
        m["parked"] = bool(step is not None and (step["status"] or "") == "waiting")
        m["step_state"] = (step["status"] or "") if step is not None else ""
        m["wake_mode"] = (
            (step["wake_mode"] or "")
            if step is not None and "wake_mode" in step.keys()
            else ""
        ) or ("anything" if (step is not None and (step["kind"] or "") == "gate") else "mentions")
        m["stalled"] = bool(
            m["state"] == STATE_ACTIVE
            and not m["parked"]
            and m["quiet_s"] is not None
            and m["quiet_s"] > STALL_AFTER_SECONDS
        )
        m["stall_level"] = (
            "critical" if m["stalled"] and int(m["quiet_s"] or 0) > STALL_CRITICAL_SECONDS
            else "warn" if m["stalled"] else ""
        )
        # How long the alarm has been true: an alerter dedupes on this, so the
        # same stall is not repeated every poll.
        m["stall_age_s"] = (
            max(0, int(int(m["quiet_s"] or 0) - STALL_AFTER_SECONDS)) if m["stalled"] else 0
        )
    # Running first (newest join first), then the ones asleep or idle, then
    # whoever was retired: a reader at a glance sees who is working now.
    order = {STATE_ACTIVE: 0, STATE_SLEEPING: 1, STATE_IDLE: 2, STATE_RETIRED: 3}
    members.sort(key=lambda m: (order.get(m["state"], 2), -(m["started_ts"] or 0)))
    active = [m for m in members if m["state"] == STATE_ACTIVE]
    live = [m for m in members if m["state"] != STATE_RETIRED]
    pending_plan = slots(conn, swarm_id, status="pending", limit=SLOT_CAP)
    pending_total = int(
        conn.execute(
            "SELECT COUNT(*) AS n FROM slots WHERE swarm_id=? AND status='pending'",
            (swarm_id,),
        ).fetchone()["n"]
    )

    def _node(m: dict | None, role: str) -> dict | None:
        if m is None:
            return None
        return {
            "session": m["child_session"],
            "role": role,
            "name": m.get("role") or role,
            "kind": m.get("role_kind") or role,
            "label": m.get("role") or role,
            "status": m["status"],
            "state": m.get("state") or STATE_ACTIVE,
            "goal": m.get("goal") or "",
            "unread": int(m.get("unread") or 0),
            "last_seen_s": m.get("last_seen_s"),
            "parent": m.get("parent_session") or None,
            "subagent_id": m.get("subagent_id") or "",
            "depth": m.get("depth", 1),
        }

    # The tree belongs to the primary: its direct children are peers (one of
    # them the elected coordinator), and each peer may have leaves of its own.
    peers = [m for m in members if m.get("depth") == 1 and m["state"] != STATE_RETIRED]
    leaves = [m for m in members if m.get("depth") == 2 and m["state"] != STATE_RETIRED]
    # ONE election rule for the whole payload: the room's coordinator is
    # ``coordinator_session`` (oldest live direct child of the primary), not
    # "any active coordinator row" — otherwise the tree and the wake scope can
    # name two different sessions.
    coord_id = coordinator_session(conn, swarm_id)
    coord_member = next((m for m in peers if m["child_session"] == coord_id), None)
    specialists = [
        m
        for m in peers
        if m["child_session"] != coord_id and m["role_kind"] == ROLE_SPECIALIST
    ]
    tree = {
        "primary": {
            "session": parent,
            "role": ROLE_PRIMARY,
            "status": "active",
            "state": STATE_ACTIVE,
            "unread": int(unread.get(parent, 0)),
            "coordinator": coord_member["child_session"] if coord_member else None,
            "children": len(peers),
            "peers": len(peers),
            "specialists": len(specialists),
            "leaves": len(leaves),
        },
        "coordinator": _node(coord_member, ROLE_COORDINATOR),
        "peers": [_node(m, m["role_kind"]) for m in peers],
        "specialists": [_node(m, ROLE_SPECIALIST) for m in specialists],
        "leaves": [_node(m, ROLE_LEAF) for m in leaves],
        "depth": DEPTH_LIMIT,
        "wave_owner": ROLE_COORDINATOR,  # who owns the wave — never a model choice
    }

    notes = note_list(conn, swarm_id)
    closed = room_closed(conn, swarm_id)
    pending_total_int = pending_total
    if closed:
        run_status = "closed"
    elif not members:
        run_status = "empty"
    elif active:
        run_status = "running"
    else:
        run_status = "done"
    return {
        "swarm_id": swarm_id,
        "run_status": run_status,
        "closed": bool(closed),
        "closed_at": (closed or {}).get("closed_ts"),
        "closed_by": (closed or {}).get("closed_by"),
        "threads": threads_summary(conn, swarm_id),
        "stalled": [m["child_session"] for m in members if m.get("stalled")],
        "parent_session": parent,
        "members_total": len(members),
        "members_active": len(active),
        "members_live": len(live),
        "members_pending": pending_total,
        "budget": budget(conn, swarm_id),
        "roster": members,
        # Bounded: a status payload is read by a model, so a 306-slot plan must
        # not become 1.26 MB. Pending slots only, capped, with the true total.
        "slots": pending_plan,
        "slots_total": pending_total,
        "slots_truncated": max(0, pending_total - len(pending_plan)),
        "recent": recent(conn, swarm_id),
        "claims": open_claims(conn, swarm_id, sweep=sweep_claims),
        "notes": notes[:NOTE_CAP],
        "notes_total": len(notes),
        "unread": unread,
        "cursors": cursors,
        "tree": tree,
        "primary": tree["primary"],
        "coordinator": tree["coordinator"],
        "head_seq": head_seq(conn, swarm_id),
        "message_count": message_count(conn, swarm_id),
    }


# ── retention: a room's history is archived before it is trimmed ───────────


def _db_file(conn: sqlite3.Connection) -> Path | None:
    """The file this connection is writing, from SQLite itself (no extra state)."""
    try:
        for row in conn.execute("PRAGMA database_list"):
            if row["name"] == "main" and row["file"]:
                return Path(row["file"])
    except sqlite3.Error:
        return None
    return None


def room_ttl_days() -> int:
    """The room TTL in days: config first, then env, then 30. 0 disables it.

    ``set_retention_days`` is what the plugin calls with the owner's
    ``retention_days`` config value; the environment variable remains for a
    one-off override. With neither, a room keeps 30 days of history — the
    default is the behaviour, not a setting anyone has to find.
    """
    if _RETENTION_DAYS is not None:
        return max(0, int(_RETENTION_DAYS))
    raw = os.environ.get(ROOM_TTL_DAYS_ENV, "").strip()
    if not raw:
        return DEFAULT_ROOM_TTL_DAYS
    try:
        return max(0, int(float(raw)))
    except ValueError:
        return DEFAULT_ROOM_TTL_DAYS


def set_retention_days(days: Any) -> int:
    """Publish the owner's retention window (``retention_days`` in config)."""
    global _RETENTION_DAYS
    try:
        _RETENTION_DAYS = max(0, int(days))
    except (TypeError, ValueError):
        _RETENTION_DAYS = None
    return room_ttl_days()


def archive_room(conn: sqlite3.Connection, swarm_id: str) -> Path | None:
    """Append a room's messages and notes to ``<data>/archive/<room>.jsonl``.

    Written before anything is deleted, with fsync, so a retention pass can be
    answered with "it is in the archive" instead of "it is gone". One JSON
    object per line: appendable, greppable, and readable without this plugin.
    """
    db = _db_file(conn)
    if db is None:
        return None
    folder = db.parent / ARCHIVE_DIRNAME
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{swarm_id}.jsonl"
    rows: list[dict] = []
    for row in conn.execute(
        "SELECT id AS seq, sender, sender_session, sender_role, kind, subject, body,"
        " to_child, ts, channel FROM messages WHERE swarm_id=? ORDER BY id",
        (swarm_id,),
    ):
        rows.append({"type": "message", **dict(row)})
    for row in conn.execute(
        "SELECT key, value, updated_by, ts FROM notes WHERE swarm_id=? ORDER BY ts",
        (swarm_id,),
    ):
        rows.append({"type": "note", **dict(row)})
    for row in conn.execute(
        "SELECT child_session, role, role_kind, goal, status, state, started_ts, stopped_ts"
        " FROM roster WHERE swarm_id=?",
        (swarm_id,),
    ):
        rows.append({"type": "member", **dict(row)})
    if not rows:
        return target if target.exists() else None
    with open(target, "a", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return target


def prune_notes(conn: sqlite3.Connection, swarm_id: str, keep: int = NOTE_RETAIN) -> int:
    """Keep the newest ``keep`` notes per room — a working set, not an archive."""
    keep = max(1, int(keep))
    # ``rowid`` is the tiebreak, not decoration: notes written in the same
    # millisecond share a ``ts``, and without it "the newest 50" is whatever
    # SQLite happens to walk first — which silently dropped the note just set.
    cur = conn.execute(
        "DELETE FROM notes WHERE swarm_id=? AND key NOT IN ("
        " SELECT key FROM notes WHERE swarm_id=? ORDER BY ts DESC, rowid DESC LIMIT ?)",
        (swarm_id, swarm_id, keep),
    )
    return cur.rowcount or 0


def vacuum_if_bloated(conn: sqlite3.Connection) -> bool:
    """VACUUM when more than a fifth of the file is free pages.

    Called from the retention pass only, never from a read: VACUUM rewrites the
    whole file and needs an exclusive lock, which a live SSE reader would block.
    """
    try:
        free = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
        total = int(conn.execute("PRAGMA page_count").fetchone()[0])
    except sqlite3.Error:
        return False
    if not total or free / total <= _FREELIST_VACUUM_RATIO:
        return False
    try:
        conn.execute("VACUUM")
        conn.commit()
        return True
    except sqlite3.Error:
        return False


def retention_pass(conn: sqlite3.Connection, *, force: bool = False) -> dict:
    """Archive and trim rooms past their TTL, cap notes, compact if bloated.

    At most once an hour per process unless ``force``: this runs on the write
    paths a wave already takes (spawn, close, retire), so it must be cheap when
    there is nothing to do.
    """
    global _RETAIN_LAST
    now = time.monotonic()
    if not force and _RETAIN_LAST and now - _RETAIN_LAST < _RETAIN_EVERY_S:
        return {"ok": True, "skipped": "recently run", "archived": [], "rooms": 0}
    _RETAIN_LAST = now
    ttl_days = room_ttl_days()
    done: list[dict] = []
    notes_trimmed = 0
    if ttl_days > 0:
        cutoff = _now() - ttl_days * 86400
        rows = conn.execute(
            "SELECT swarm_id, created_ts FROM swarms WHERE created_ts < ?", (cutoff,)
        ).fetchall()
        for row in rows:
            swarm_id = row["swarm_id"]
            messages = conn.execute(
                "SELECT COUNT(*) AS n FROM messages WHERE swarm_id=?", (swarm_id,)
            ).fetchone()["n"]
            if not messages:
                continue
            path = archive_room(conn, swarm_id)
            conn.execute("DELETE FROM messages WHERE swarm_id=?", (swarm_id,))
            conn.execute("DELETE FROM notes WHERE swarm_id=?", (swarm_id,))
            conn.execute("DELETE FROM events WHERE swarm_id=?", (swarm_id,))
            conn.execute("DELETE FROM wakes WHERE swarm_id=?", (swarm_id,))
            conn.execute("DELETE FROM acked WHERE swarm_id=?", (swarm_id,))
            conn.execute("DELETE FROM cursors WHERE swarm_id=?", (swarm_id,))
            done.append(
                {
                    "room": swarm_id,
                    "messages": int(messages),
                    "archive": str(path) if path else None,
                }
            )
        if done:
            conn.commit()
    for row in conn.execute("SELECT swarm_id FROM swarms").fetchall():
        notes_trimmed += prune_notes(conn, row["swarm_id"])
    if notes_trimmed:
        conn.commit()
    vacuumed = vacuum_if_bloated(conn)
    return {
        "ok": True,
        "ttl_days": ttl_days,
        "rooms": len(done),
        "archived": done,
        "notes_trimmed": int(notes_trimmed),
        "vacuumed": vacuumed,
        "ran_at": now,
    }


# ── tool events: what each lane is doing, without tailing a transcript ──────


def record_event(
    conn: sqlite3.Connection,
    swarm_id: str,
    child_session: str,
    tool: str,
    target: str = "",
    status: str = "",
) -> None:
    """One tool call, observed from inside the child that made it.

    This is the whole reason the hook exists: the console has to tail an
    Antigravity transcript and regex conversation ids to guess what a worker is
    doing; here the child's own tool result passes through the process, so the
    board learns the truth at the moment it happens. The ring is bounded per
    member — history that matters belongs in messages, not here.

    Buffered, not committed per call: a child tool call is the hottest path in
    the plugin (every ``read_file``, every ``terminal``), and a write+commit per
    event cost 7-14 ms of the child's turn. Events collect in process and land
    in one transaction at ``EVENT_FLUSH_AT`` rows or ``EVENT_FLUSH_AFTER_S``
    seconds, whichever comes first; every read of the ring flushes first, so a
    reader never sees a stale window.
    """
    if not (swarm_id and child_session and tool):
        return
    global _EVENT_BUF_SINCE
    with _EVENT_BUF_LOCK:
        if not _EVENT_BUF:
            _EVENT_BUF_SINCE = time.monotonic()
        _EVENT_BUF.append(
            (
                swarm_id,
                child_session,
                str(tool)[:60],
                str(target or "")[:200],
                str(status or "")[:20],
                _now(),
            )
        )
        due = len(_EVENT_BUF) >= EVENT_FLUSH_AT or (
            time.monotonic() - _EVENT_BUF_SINCE
        ) >= EVENT_FLUSH_AFTER_S
    if due:
        flush_events(conn)


def flush_events(conn: sqlite3.Connection) -> int:
    """Write every buffered tool event in one transaction; returns how many."""
    global _EVENT_BUF_SINCE
    with _EVENT_BUF_LOCK:
        rows = _EVENT_BUF[:]
        _EVENT_BUF.clear()
        _EVENT_BUF_SINCE = 0.0
    if not rows:
        return 0
    try:
        conn.executemany(
            "INSERT INTO events(swarm_id, child_session, tool, target, status, ts)"
            " VALUES(?,?,?,?,?,?)",
            rows,
        )
        # One ring trim per (swarm, member) touched, not per row.
        for swarm_id, child_session in {(r[0], r[1]) for r in rows}:
            conn.execute(
                "DELETE FROM events WHERE swarm_id=? AND child_session=? AND id <= ("
                " SELECT id FROM events WHERE swarm_id=? AND child_session=?"
                " ORDER BY id DESC LIMIT 1 OFFSET ?)",
                (swarm_id, child_session, swarm_id, child_session, EVENT_RING),
            )
        conn.commit()
    except sqlite3.Error:
        # A failed flush must not lose the events silently or raise into the
        # hook: put them back (bounded) and let the next flush try again.
        with _EVENT_BUF_LOCK:
            _EVENT_BUF[:0] = rows[: EVENT_FLUSH_AT * 2]
        return 0
    return len(rows)


def trace_for(
    conn: sqlite3.Connection, swarm_id: str, child_session: str = "", limit: int = 20
) -> list[dict]:
    """The newest tool calls, for one member or the whole room."""
    flush_events(conn)  # a reader never sees only what was committed
    limit = max(1, min(int(limit or 20), EVENT_RING))
    sql = "SELECT id, child_session, tool, target, status, ts FROM events WHERE swarm_id=?"
    params: list = [swarm_id]
    if child_session:
        sql += " AND child_session=?"
        params.append(child_session)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    now = _now()
    rows = [dict(r) for r in conn.execute(sql, params)]
    for row in rows:
        row["age_s"] = max(0, int(now - row["ts"]))
    return rows


def latest_events(conn: sqlite3.Connection, swarm_id: str) -> dict[str, dict]:
    """``{session: {tool, ts, n}}`` — the newest event per member, in one query."""
    flush_events(conn)
    rows = conn.execute(
        "SELECT e.child_session AS session, e.tool AS tool, e.ts AS ts,"
        " (SELECT COUNT(*) FROM events x WHERE x.swarm_id=e.swarm_id"
        "  AND x.child_session=e.child_session) AS n"
        " FROM events e JOIN (SELECT MAX(id) AS id FROM events WHERE swarm_id=?"
        "  GROUP BY child_session) m ON e.id = m.id",
        (swarm_id,),
    ).fetchall()
    return {r["session"]: {"tool": r["tool"], "ts": float(r["ts"]), "n": int(r["n"])} for r in rows}


def latest_kind_by_session(
    conn: sqlite3.Connection, swarm_id: str, child_session: str
) -> tuple[str, float]:
    """The newest message kind a member posted — the one fact a plan derives from."""
    row = conn.execute(
        "SELECT kind, ts FROM messages WHERE swarm_id=? AND sender_session=?"
        " ORDER BY id DESC LIMIT 1",
        (swarm_id, child_session),
    ).fetchone()
    return (row["kind"], float(row["ts"])) if row else ("", 0.0)


def _member_state(conn: sqlite3.Connection, swarm_id: str, child_session: str) -> str:
    row = conn.execute(
        "SELECT state FROM roster WHERE swarm_id=? AND child_session=?",
        (swarm_id, child_session),
    ).fetchone()
    return row["state"] if row else ""


# ── threads: the plan, derived instead of hand-maintained ──────────────────


def threads_set(conn: sqlite3.Connection, swarm_id: str, threads: list[dict]) -> list[dict]:
    """Upsert the room's thread list. ``id`` is the key; nothing else is required."""
    now = _now()
    for raw in threads or []:
        thread = raw if isinstance(raw, dict) else {"id": raw}
        tid = str(thread.get("id") or thread.get("thread_id") or "").strip()[:40]
        if not tid:
            continue
        conn.execute(
            "INSERT INTO threads(swarm_id, thread_id, title, owner, state, updated_ts)"
            " VALUES(?,?,?,?,?,?)"
            " ON CONFLICT(swarm_id, thread_id) DO UPDATE SET"
            "  title=excluded.title, owner=excluded.owner, state=excluded.state,"
            "  updated_ts=excluded.updated_ts",
            (
                swarm_id,
                tid,
                str(thread.get("title") or "")[:120],
                str(thread.get("owner") or "")[:64],
                str(thread.get("state") or "")[:16],
                now,
            ),
        )
    conn.commit()
    return threads_list(conn, swarm_id)


def threads_clear(conn: sqlite3.Connection, swarm_id: str) -> int:
    cur = conn.execute("DELETE FROM threads WHERE swarm_id=?", (swarm_id,))
    conn.commit()
    return int(cur.rowcount or 0)


def _thread_state(conn: sqlite3.Connection, swarm_id: str, thread: dict) -> str:
    """Derive a thread's state from its owner instead of trusting a field.

    A hand-maintained plan drifts the moment somebody forgets. This one cannot:
    ``done`` when the owner's newest post is a ``task_done``, ``blocked`` when it
    is a ``need_decision``, ``active`` while the owner is working and has posted,
    ``pending`` before that. An explicit ``state="done"`` sticks — closing a
    thread early is a decision, and decisions are allowed to be recorded.
    """
    explicit = (thread.get("state") or "").strip()
    if explicit == "done":
        return "done"
    owner = (thread.get("owner") or "").strip()
    if not owner:
        return explicit if explicit in THREAD_STATES else "pending"
    kind, _ts = latest_kind_by_session(conn, swarm_id, owner)
    if kind == "task_done":
        return "done"
    if kind == "need_decision":
        return "blocked"
    state = _member_state(conn, swarm_id, owner)
    if state == STATE_RETIRED:
        return "done" if kind else "pending"
    if state == STATE_ACTIVE and kind:
        return "active"
    return explicit if explicit in THREAD_STATES else ("active" if kind else "pending")


def threads_list(conn: sqlite3.Connection, swarm_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT thread_id, title, owner, state, updated_ts FROM threads"
        " WHERE swarm_id=? ORDER BY rowid",
        (swarm_id,),
    ).fetchall()
    out = []
    for row in rows:
        thread = dict(row)
        thread["derived"] = _thread_state(conn, swarm_id, thread)
        out.append(thread)
    return out


def threads_summary(conn: sqlite3.Connection, swarm_id: str) -> dict:
    items = threads_list(conn, swarm_id)
    counts = {state: 0 for state in THREAD_STATES}
    for item in items:
        counts[item["derived"]] = counts.get(item["derived"], 0) + 1
    return {
        "total": len(items),
        **counts,
        "items": [
            {
                "id": t["thread_id"],
                "title": t["title"],
                "owner": t["owner"],
                "state": t["derived"],
            }
            for t in items[:SLOT_CAP]
        ],
    }


# ── the verdict gate: "done" needs a second pair of eyes ──────────────────

_VERDICT_WORD = re.compile(r"\b(PASS|FAIL)\b", re.IGNORECASE)
_VERDICT_OF = re.compile(r"\b(?:of|re|about)\s*[:=#]?\s*#?(\d+)", re.IGNORECASE)


def parse_verdict(subject: Any, body: Any) -> tuple[str, int | None]:
    """``("PASS", 42)`` from a verdict message — the word and what it is about.

    The word is read from the subject first (that is where a poster puts it) and
    then the body; ``of=<seq>`` / ``re #<seq>`` binds it to one ``task_done``.
    An unparseable verdict is no verdict, which is why the gate can no longer be
    satisfied by the mere existence of a message of that kind.
    """
    head = str(subject or "")
    word = _VERDICT_WORD.search(head) or _VERDICT_WORD.search(str(body or ""))
    of = _VERDICT_OF.search(head) or _VERDICT_OF.search(str(body or ""))
    return (
        word.group(1).upper() if word else "",
        int(of.group(1)) if of else None,
    )


def task_done_seqs(conn: sqlite3.Connection, swarm_id: str) -> list[dict]:
    """Every reported completion, in order: ``{seq, sender_session, subject}``."""
    rows = conn.execute(
        "SELECT id AS seq, sender_session, subject, body FROM messages"
        " WHERE swarm_id=? AND kind='task_done' ORDER BY id ASC",
        (swarm_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def latest_task_done(conn: sqlite3.Connection, swarm_id: str) -> int | None:
    rows = task_done_seqs(conn, swarm_id)
    return int(rows[-1]["seq"]) if rows else None


def verdict_gate(conn: sqlite3.Connection, swarm_id: str) -> dict:
    """Has somebody who did not do the work signed off on THAT report, in words?

    A verdict is only worth anything if it says what it decided and what it is
    about: ``PASS``/``FAIL`` plus the ``task_done`` seq it answers. A PASS about
    an older report does not unlock a newer one — that was the hole where a
    stale sign-off certified work nobody had looked at. A FAIL blocks the close
    and its text travels with the refusal, because "it is broken" is the useful
    part.
    """
    done = task_done_seqs(conn, swarm_id)
    if not done:
        return {
            "ok": True,
            "reason": "nothing was reported done",
            "authors": [],
            "verifiers": [],
            "failed": [],
            "unverified": [],
        }
    rows = conn.execute(
        "SELECT id, sender_session, subject, body, verdict, verdict_of"
        " FROM messages WHERE swarm_id=? AND kind='verdict' ORDER BY id ASC",
        (swarm_id,),
    ).fetchall()
    parsed = []
    for r in rows:
        word, of = r["verdict"], r["verdict_of"]
        if not word:
            word, of_from_text = parse_verdict(r["subject"], r["body"])
            of = of if of is not None else of_from_text
        if word in ("PASS", "FAIL") and of:
            parsed.append(
                {
                    "seq": int(r["id"]),
                    "of": int(of),
                    "verdict": word,
                    "sender": r["sender_session"] or "",
                    "subject": r["subject"] or "",
                    "body": (r["body"] or "").strip(),
                }
            )
    by_seq = {int(d["seq"]): d for d in done}
    # A report is (author, subject, body), not one row: a worker's ``task_done``
    # is fanned out to its coordinator and siblings, so one report can be two
    # rows. Verifying one row of it verifies the report; a duplicate row with no
    # verdict of its own is not a second, unverified piece of work.
    groups: dict[tuple, list[int]] = {}
    for d in done:
        key = (d["sender_session"], d["subject"] or "", d["body"] or "")
        groups.setdefault(key, []).append(int(d["seq"]))
    seq_group = {seq: key for key, seqs in groups.items() for seq in seqs}
    # The latest verdict from somebody who did not do the work is the state of
    # that report: a verifier that said FAIL and then PASS (after the fix) has
    # changed its mind; a FAIL that is never superseded still blocks.
    latest: dict[tuple, dict] = {}
    for v in parsed:
        target = by_seq.get(v["of"])
        if target is None:
            continue  # a verdict about nothing in this room proves nothing
        if v["sender"] and v["sender"] == target["sender_session"]:
            continue  # an author verifying itself is not a second pair of eyes
        latest[seq_group[v["of"]]] = v
    passed = {key: v for key, v in latest.items() if v["verdict"] == "PASS"}
    failed = {key: v for key, v in latest.items() if v["verdict"] == "FAIL"}
    unverified = [key for key in groups if key not in passed or key in failed]
    fails = list(failed.values())
    authors = sorted({d["sender_session"] for d in done if d["sender_session"]})
    if fails:
        first = fails[0]
        where = by_seq.get(first["of"], {}).get("subject") or f"#{first['of']}"
        reason = (
            f"a verifier posted FAIL about {where!r}: "
            f"{(first['subject'] + ' — ' if first['subject'] else '')}{first['body']}"
        )
    elif unverified:
        reason = "no PASS verdict yet for " + ", ".join(
            f"#{groups[key][0]} ({key[1] or key[0][-8:]})" for key in unverified[:3]
        )
    else:
        reason = "verified"
    return {
        "ok": not fails and not unverified,
        "reason": reason,
        "authors": authors,
        "verifiers": sorted({v["sender"] for v in passed.values()}),
        "failed": fails,
        "unverified": [
            {"seq": groups[key][0], "subject": key[1], "author": key[0]} for key in unverified
        ],
        "pending": [],
    }


def closure_digest(conn: sqlite3.Connection, swarm_id: str, closed_by: str = "") -> dict:
    """The wave, in one artifact: who did what, what was verified, what is claimed.

    Written into the ``handoff`` note at close so the primary summarises from one
    read instead of re-reading the room. Bounded on purpose (``DIGEST_MAX``): a
    digest that needs paging is not a digest.
    """
    gate = verdict_gate(conn, swarm_id)
    members = roster(conn, swarm_id)
    claims = open_claims(conn, swarm_id, sweep=False)
    done = task_done_seqs(conn, swarm_id)
    verdict_rows = conn.execute(
        "SELECT verdict, verdict_of, sender_session FROM messages"
        " WHERE swarm_id=? AND kind='verdict' ORDER BY id",
        (swarm_id,),
    ).fetchall()
    by_lane: dict[str, dict] = {}
    for d in done:
        lane = d["sender_session"] or ""
        by_lane.setdefault(lane, {}).update(
            {"task_done": int(d["seq"]), "subject": d["subject"] or ""}
        )
    for v in verdict_rows:
        if not v["verdict_of"]:
            continue
        author = next((d["sender_session"] for d in done if int(d["seq"]) == int(v["verdict_of"])), "")
        entry = by_lane.setdefault(author, {})
        entry["verdict"] = v["verdict"]
        entry["verifier"] = v["sender_session"] or ""
    lines = [
        f"Wave {swarm_id} closed by {closed_by or 'the primary'}"
        + (" — verified." if gate["ok"] else " — NOT fully verified."),
        f"Lanes: {len(members)} ({sum(1 for m in members if kind_of_member(m.get('role') or '', m.get('role_kind')) == ROLE_LEAF)} workers); "
        f"reports: {len(done)}; open claims: {len(claims)}.",
    ]
    for m in members:
        sid = m["child_session"]
        info = by_lane.get(sid) or {}
        held = [c["item"] for c in claims if c["holder"] == sid]
        bits = [f"- {m.get('role') or sid[-8:]} [{m.get('state')}]"]
        if info.get("task_done"):
            bits.append(f"task_done #{info['task_done']} ({info.get('subject') or 'no subject'})")
        if info.get("verdict"):
            bits.append(f"{info['verdict']} by {info.get('verifier', '')[-8:]}")
        if held:
            bits.append("claims: " + ", ".join(held[:5]))
        if m.get("goal"):
            bits.append(f"goal: {m['goal'][:120]}")
        lines.append(" · ".join(bits))
    if not gate["ok"]:
        lines.append("Unverified: " + gate["reason"])
    text = "\n".join(lines)[:4000]
    conn.execute(
        "INSERT INTO notes(swarm_id, key, value, updated_by, ts) VALUES(?,?,?,?,?)"
        " ON CONFLICT(swarm_id, key) DO UPDATE SET"
        " value=excluded.value, updated_by=excluded.updated_by, ts=excluded.ts",
        (swarm_id, "handoff", text, closed_by or "", _now()),
    )
    conn.commit()
    return {
        "text": text,
        "lanes": len(members),
        "reports": len(done),
        "verified": bool(gate["ok"]),
        "open_claims": len(claims),
    }


# ── names, channels, and the wake ledger ───────────────────────────────────


def normalise_channel(raw: Any) -> str:
    """A channel name, or ``main`` — a post never fails over a stray topic."""
    text = str(raw or "").strip().lower().lstrip("#")
    return text if CHANNEL_RE.match(text) else DEFAULT_CHANNEL


def _slug(text: str, limit: int = 22) -> str:
    """``"Deep-read the MCP server"`` -> ``"deep-read"``: a name a human can read."""
    words = re.findall(r"[a-z0-9]+", str(text or "").lower())
    stop = {"the", "a", "an", "and", "of", "to", "for", "in", "on", "with", "own",
            "one", "its", "your", "this", "that", "then", "from", "into"}
    picked = [w for w in words if w not in stop and len(w) > 1][:3] or [
        w for w in words if len(w) > 1
    ][:2]
    slug = "-".join(picked)[:limit].strip("-")
    return slug or ""


def name_taken(conn: sqlite3.Connection, swarm_id: str, name: str, *, exclude: str = "") -> bool:
    row = conn.execute(
        "SELECT 1 FROM roster WHERE swarm_id=? AND lower(role)=lower(?) AND child_session!=? LIMIT 1",
        (swarm_id, name, exclude or ""),
    ).fetchone()
    return row is not None


def unique_name(conn: sqlite3.Connection, swarm_id: str, wanted: str, *, exclude: str = "") -> str:
    base = _slug(wanted) or "lane"
    name, n = base, 2
    while name_taken(conn, swarm_id, name, exclude=exclude):
        name = f"{base}-{n}"
        n += 1
    return name


def rename_member(conn: sqlite3.Connection, swarm_id: str, child_session: str, name: str) -> str:
    """Rename a lane. The rank lives in ``role_kind``, so a name can be anything."""
    final = unique_name(conn, swarm_id, name, exclude=child_session)
    conn.execute(
        "UPDATE roster SET role=? WHERE swarm_id=? AND child_session=?",
        (final, swarm_id, child_session),
    )
    conn.commit()
    return final


def set_channels(
    conn: sqlite3.Connection, swarm_id: str, child_session: str, channels: Any
) -> str:
    """Store a member's subscription as ``a,b`` (``*`` = everything)."""
    raw = channels
    if isinstance(raw, str):
        raw = [c for c in re.split(r"[,\s]+", raw) if c]
    values = [normalise_channel(c) for c in (raw or [])]
    stored = "*" if not values or "*" in values else ",".join(dict.fromkeys(values))
    conn.execute(
        "UPDATE roster SET channels=? WHERE swarm_id=? AND child_session=?",
        (stored, swarm_id, child_session),
    )
    conn.commit()
    return stored


def member_channels(conn: sqlite3.Connection, swarm_id: str, child_session: str) -> list[str]:
    row = conn.execute(
        "SELECT channels FROM roster WHERE swarm_id=? AND child_session=?",
        (swarm_id, child_session),
    ).fetchone()
    raw = (row["channels"] if row else "") or "*"
    return ["*"] if "*" in raw else [c for c in raw.split(",") if c]


def mark_woken(conn: sqlite3.Connection, swarm_id: str, child_session: str, seq: int) -> int:
    """Count how many times a member has been woken about one message.

    This is the at-least-once ledger: the cursor is the acknowledgement, so a
    message stays unread (and keeps waking) until the member reads it. The count
    is what lets a wake line say "still unread" instead of repeating silently.
    """
    now = _now()
    conn.execute(
        "INSERT INTO wakes(swarm_id, child_session, seq, first_ts, last_ts, times)"
        " VALUES(?,?,?,?,?,1)"
        " ON CONFLICT(swarm_id, child_session, seq) DO UPDATE SET"
        "  last_ts=excluded.last_ts, times=wakes.times+1",
        (swarm_id, child_session, int(seq), now, now),
    )
    row = conn.execute(
        "SELECT times FROM wakes WHERE swarm_id=? AND child_session=? AND seq=?",
        (swarm_id, child_session, int(seq)),
    ).fetchone()
    conn.execute(
        "DELETE FROM wakes WHERE swarm_id=? AND child_session=? AND seq NOT IN"
        " (SELECT seq FROM wakes WHERE swarm_id=? AND child_session=? ORDER BY last_ts DESC LIMIT 50)",
        (swarm_id, child_session, swarm_id, child_session),
    )
    conn.commit()
    return int(row["times"]) if row else 1


def ack_message(conn: sqlite3.Connection, swarm_id: str, child_session: str, seq: int) -> None:
    """Acknowledge exactly one message — "this is in my context, do not repeat it".

    Used for a steer and only for a steer: its text was injected into the
    child's context, so a later ``hive_inbox`` re-delivering it would be a
    double instruction. A cursor cannot express that without also claiming that
    every earlier message was read — which is exactly the bug this replaces.
    """
    if not (swarm_id and child_session and seq):
        return
    conn.execute(
        "INSERT INTO acked(swarm_id, child_session, seq, ts) VALUES(?,?,?,?)"
        " ON CONFLICT(swarm_id, child_session, seq) DO NOTHING",
        (swarm_id, child_session, int(seq), _now()),
    )
    conn.commit()


def ack_through(conn: sqlite3.Connection, swarm_id: str, child_session: str, seq: int) -> None:
    """Advance a member's unfiltered cursor to ``seq`` — "everything up to here".

    The bulk door, used when a read really did consume everything (an inbox
    paging through the room). A single injected message uses ``ack_message``.
    """
    if not (swarm_id and child_session and seq):
        return
    _advance(conn, swarm_id, child_session, CURSOR_ALL, int(seq))
    conn.commit()
