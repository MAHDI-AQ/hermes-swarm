"""MCP stdio contract tests: spawn server.py and speak JSON-RPC to it.

Run from the repository root:
    uv run --no-project --with pytest python -m pytest packages/mcp -q

The tests use only stdlib. Each test gets its own temp database. The shared-file
proof reads back the MCP-written row through the plugin's own ``bus.py`` loaded
by path, so a copied or shadow board would fail.

Access is the session's own membership of the room — there is no token and no
allowlist file anywhere in this suite, on purpose. A room is joined by naming it
with the id of a session that is its parent or a member of its roster.
"""

from __future__ import annotations

import importlib.util
import json
import os
import queue
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

MCP_DIR = Path(__file__).resolve().parents[1]
SERVER = MCP_DIR / "server.py"
PLUGIN_BUS = MCP_DIR.parent / "plugin" / "bus.py"

# "use the room id as the identity" — a sentinel, so passing None can mean the
# opposite: start the server with no session identity at all.
_ROOM = object()

EXPECTED_TOOLS = {
    "hive_status",
    "hive_inbox",
    "hive_post",
    "hive_claim",
    "hive_board",
    "hive_members",
    "hive_retire",
    "hive_wake",
}


def _plugin_bus():
    spec = importlib.util.spec_from_file_location("mcp_test_plugin_bus", PLUGIN_BUS)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["mcp_test_plugin_bus"] = module
    spec.loader.exec_module(module)
    return module


def _open_room(db: Path, room: str) -> None:
    """Open a room the way its owning chat does — the MCP server never does."""
    plugin_bus = _plugin_bus()
    conn = plugin_bus.connect(str(db))
    try:
        plugin_bus.ensure_swarm(conn, room, "pytest")
    finally:
        conn.close()


def _join_member(db: Path, room: str, session: str, label: str) -> None:
    """Put a session on the room's roster, as a spawned child would be."""
    plugin_bus = _plugin_bus()
    conn = plugin_bus.connect(str(db))
    try:
        plugin_bus.register_child(
            conn,
            room,
            session,
            "sa-test",
            label,
            f"pytest lane {label}",
            role_kind_value=plugin_bus.ROLE_SPECIALIST,
        )
    finally:
        conn.close()


def _prepare(db: Path, room: str) -> None:
    """The one precondition for a join: the room exists on the board."""
    _open_room(db, room)


def _counts(db: Path) -> tuple[int, int]:
    raw = sqlite3.connect(str(db))
    try:
        messages = raw.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        roster = raw.execute("SELECT COUNT(*) FROM roster").fetchone()[0]
    finally:
        raw.close()
    return messages, roster


class MpcClient:
    """One server process, one JSON-RPC request at a time."""

    def __init__(
        self,
        db: Path,
        room: str | None,
        name: str,
        read_only: bool = False,
        session: object = _ROOM,
        env: dict | None = None,
    ):
        argv = [sys.executable, str(SERVER), "--db", str(db)]
        if room is not None:
            argv += ["--room", room]
        identity = room if session is _ROOM else session
        if identity is not None:
            argv += ["--session", str(identity)]
        argv += ["--name", name]
        if read_only:
            argv.append("--read-only")
        child_env = os.environ.copy()
        for key in (
            "HERMES_SWARM_ROOM",
            "HERMES_SWARM_AGENT",
            "HERMES_SWARM_DB",
            "HERMES_SESSION_ID",
            "HERMES_SESSION_KEY",
        ):
            child_env.pop(key, None)
        child_env.update(env or {})
        self.proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=child_env,
        )
        self._lines: queue.Queue = queue.Queue()
        self.stderr: list[str] = []
        threading.Thread(target=self._pump_out, daemon=True).start()
        threading.Thread(target=self._pump_err, daemon=True).start()
        self._next_id = 1

    def _pump_out(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self._lines.put(line)
        self._lines.put(None)

    def _pump_err(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self.stderr.append(line)

    def _read(self, timeout: float = 15.0) -> dict:
        try:
            line = self._lines.get(timeout=timeout)
        except queue.Empty:
            raise AssertionError(
                "server timed out; stderr:\n" + "".join(self.stderr[-10:])
            )
        if line is None:
            raise AssertionError(
                "server exited; stderr:\n" + "".join(self.stderr[-10:])
            )
        return json.loads(line)

    def send_line(self, line: str) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict | None = None):
        mid = self._next_id
        self._next_id += 1
        msg: dict[str, object] = {"jsonrpc": "2.0", "id": mid, "method": method}
        if params is not None:
            msg["params"] = params
        self.send_line(json.dumps(msg))
        while True:
            reply = self._read()
            if reply.get("id") == mid:
                return reply
            # Skip notifications / unrelated frames.

    def notify(self, method: str, params: dict | None = None) -> None:
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self.send_line(json.dumps(msg))

    def initialize(self) -> dict:
        reply = self.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "0"},
            },
        )
        assert "error" not in reply, reply
        self.notify("notifications/initialized")
        return reply["result"]

    def call(self, tool: str, args: dict | None = None) -> dict:
        reply = self.request(
            "tools/call", {"name": tool, "arguments": args or {}}
        )
        assert "error" not in reply, reply
        result = reply["result"]
        text = (result.get("content") or [{}])[0].get("text", "{}")
        return {
            "payload": json.loads(text),
            "isError": bool(result.get("isError")),
            "raw": result,
        }

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()
            try:
                self.proc.wait(timeout=3)
            except Exception:
                pass


@pytest.fixture()
def client_factory():
    created: list[MpcClient] = []

    def make(
        db: Path,
        room: str | None,
        name: str,
        read_only: bool = False,
        session: object = _ROOM,
        env: dict | None = None,
    ) -> MpcClient:
        c = MpcClient(db, room, name, read_only, session, env)
        created.append(c)
        return c

    yield make
    for c in created:
        c.close()


# ── handshake and capability surface ────────────────────────────────────────


def test_handshake_and_tool_list(tmp_path, client_factory):
    db = tmp_path / "swarm_bus.db"
    c = client_factory(db, "room-handshake", "tester")

    init = c.initialize()
    assert init["protocolVersion"] == "2024-11-05"
    assert init["serverInfo"]["name"] == "hermes-swarm"
    assert "tools" in init["capabilities"]
    assert init["capabilities"]["tools"]["listChanged"] is False

    ping = c.request("ping")
    assert ping.get("result") == {}, ping

    listing = c.request("tools/list")["result"]["tools"]
    names = {t["name"] for t in listing}
    assert names == EXPECTED_TOOLS
    assert len(listing) == 8
    for tool in listing:
        assert tool["inputSchema"]["type"] == "object"
        assert tool["description"]


def test_unknown_method_is_32601(tmp_path, client_factory):
    c = client_factory(tmp_path / "bus.db", "room-errors", "tester")
    c.initialize()
    reply = c.request("does/not/exist")
    assert reply["error"]["code"] == -32601

    # Malformed JSON gets a parse error, and the loop keeps serving.
    c.send_line("{not json")
    parse = c._read()
    assert parse["error"]["code"] == -32700
    assert c.request("ping").get("result") == {}


# ── post -> inbox round trip on the same file the plugin uses ───────────────


def test_post_inbox_roundtrip_uses_plugin_bus_file(tmp_path, client_factory):
    db = tmp_path / "swarm_bus.db"
    room = "room-roundtrip"
    _prepare(db, room)
    alpha = client_factory(db, room, "alpha")
    beta = client_factory(db, room, "beta")
    alpha.initialize()
    beta.initialize()

    post = alpha.call(
        "hive_post",
        {
            "kind": "finding",
            "subject": "MCP round trip",
            "body": "written by the mcp server",
        },
    )
    assert not post["isError"], post
    assert post["payload"]["ok"] is True
    assert post["payload"]["sender_session"] == "mcp:alpha"

    # The plugin's own bus, loaded by path, reads the row the MCP server wrote.
    plugin_bus = _plugin_bus()
    conn = plugin_bus.connect(str(db))
    try:
        probe = plugin_bus.inbox(conn, room, "plugin-probe", 10)
    finally:
        conn.close()
    assert probe["count"] == 1, probe
    assert probe["messages"][0]["body"] == "written by the mcp server"

    # Raw SQLite agrees: there is exactly one messages row and it is the post.
    raw = sqlite3.connect(str(db))
    try:
        rows = raw.execute(
            "SELECT sender, sender_session, kind, body FROM messages"
        ).fetchall()
    finally:
        raw.close()
    assert rows == [("alpha", "mcp:alpha", "finding", "written by the mcp server")]

    # A second MCP member sees the broadcast through its own inbox.
    inbox = beta.call("hive_inbox", {"limit": 10})
    assert not inbox["isError"], inbox
    assert inbox["payload"]["count"] == 1
    assert inbox["payload"]["messages"][0]["body"] == "written by the mcp server"
    assert inbox["payload"]["swarm_id"] == room


def test_status_claim_retire_against_temp_db(tmp_path, client_factory):
    db = tmp_path / "swarm_bus.db"
    room = "room-lifecycle"
    _prepare(db, room)
    c = client_factory(db, room, "lifecycle")
    c.initialize()

    post = c.call(
        "hive_post", {"kind": "progress", "body": "starting lifecycle check"}
    )
    assert not post["isError"], post

    status = c.call("hive_status")
    assert not status["isError"], status
    assert status["payload"]["swarm_id"] == room
    assert status["payload"]["message_count"] == 1

    claim = c.call(
        "hive_claim", {"action": "claim", "item": "pkg/file.py", "ttl": 30}
    )
    assert not claim["isError"], claim
    assert claim["payload"]["ok"] is True
    assert claim["payload"]["holder"] == "lifecycle"

    board = c.call(
        "hive_board", {"action": "set", "key": "decision", "value": "ship"}
    )
    assert not board["isError"], board
    fetched = c.call("hive_board", {"action": "get", "key": "decision"})
    assert fetched["payload"]["value"] == "ship"

    members = c.call("hive_members")
    assert members["payload"]["counts"]["active"] == 1

    retire = c.call("hive_retire", {"status": "done", "summary": "all clear"})
    assert not retire["isError"], retire
    assert retire["payload"]["ok"] is True
    assert retire["payload"]["was_member"] is True
    assert retire["payload"]["state"] in {"retired", "done"}

    after = c.call("hive_members")
    assert after["payload"]["counts"]["active"] == 0
    assert (
        after["payload"]["counts"]["done"]
        + after["payload"]["counts"]["departed"]
        == 1
    )

    wake = c.call("hive_wake", {"goal": "check the wake output"})
    assert wake["payload"]["can_spawn"] is False
    assert wake["payload"]["mode"] == "spawn_text"
    assert "delegate_task(" in wake["payload"]["delegate_task_call"]
    assert "cannot spawn" in wake["payload"]["note"]


def test_wake_resume_call_and_retire_targets_member(tmp_path, client_factory):
    db = tmp_path / "swarm_bus.db"
    room = "room-wake"
    _prepare(db, room)
    c = client_factory(db, room, "mcp-peer")
    c.initialize()
    # Registering this MCP member gives the room a live peer to inspect.
    assert not c.call("hive_post", {"kind": "progress", "body": "online"})["isError"]

    _join_member(db, room, "worker-session-9", "worker-9")

    wake = c.call(
        "hive_wake", {"member": "worker-9", "message": "pick up the review"}
    )
    assert not wake["isError"], wake
    assert wake["payload"]["mode"] == "resume"
    assert wake["payload"]["subagent_id"] == "sa-test"
    assert wake["payload"]["call"]["arguments"] == {
        "action": "continue",
        "subagent_id": "sa-test",
        "message": "pick up the review",
    }
    assert "delegate_task(action='continue'" in wake["payload"]["delegate_task_call"]
    assert wake["payload"]["can_spawn"] is False

    refused = c.call("hive_retire", {"member": "primary"})
    assert refused["isError"] is True
    assert "primary" in refused["payload"]["error"]

    retired = c.call("hive_retire", {"member": "worker-9", "reason": "done"})
    assert not retired["isError"], retired
    assert retired["payload"]["member"] == "worker-session-9"
    assert retired["payload"]["state"] in {"retired", "departed"}

    again = c.call("hive_retire", {"member": "worker-9"})
    assert again["payload"]["already"] is True

    dead = c.call("hive_wake", {"member": "worker-9"})
    assert dead["isError"] is True
    assert "retired" in dead["payload"]["error"]


# ── read-only is a refusal, not a crash ─────────────────────────────────────


def test_read_only_refuses_post(tmp_path, client_factory):
    db = tmp_path / "swarm_bus.db"
    room = "room-readonly"
    _prepare(db, room)

    c = client_factory(db, room, "reader", read_only=True)
    c.initialize()

    refused = c.call(
        "hive_post", {"kind": "finding", "body": "must not land"}
    )
    assert refused["isError"] is True
    error = refused["payload"]["error"]
    assert "read-only" in error
    assert "hive_post" in error

    claim = c.call("hive_claim", {"action": "claim", "item": "x"})
    assert claim["isError"] is True
    assert "read-only" in claim["payload"]["error"]

    retire = c.call("hive_retire", {})
    assert retire["isError"] is True

    # The loop is still alive after refusals, and nothing was written.
    assert c.request("ping").get("result") == {}
    read = c.call("hive_status")
    assert not read["isError"], read
    assert read["payload"]["message_count"] == 0

    raw = sqlite3.connect(str(db))
    try:
        n = raw.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    finally:
        raw.close()
    assert n == 0


# ── the door: the session's own membership, and nothing else ────────────────


def test_join_room_that_does_not_exist_is_refused(tmp_path, client_factory):
    """A room id that names nothing is refused, and no room is created."""
    db = tmp_path / "swarm_bus.db"
    room = "room-door-ghost"
    _prepare(db, "room-door-real")  # a real room exists on the same board

    c = client_factory(db, room, "ghost")
    c.initialize()
    refused = c.call("hive_status")
    assert refused["isError"] is True, refused
    error = refused["payload"]["error"]
    assert "does not exist" in error
    assert "hive_register" in error
    assert "--room" in error

    # The server did not open it: the board still holds only the real room.
    raw = sqlite3.connect(str(db))
    try:
        rooms = [r[0] for r in raw.execute("SELECT swarm_id FROM swarms")]
    finally:
        raw.close()
    assert rooms == ["room-door-real"]

    # Still serving after the refusal.
    assert c.request("ping").get("result") == {}

    # A --db path with no board on it is refused too, and not created: a wrong
    # path must not leave a second, empty board behind.
    absent_db = tmp_path / "absent" / "swarm_bus.db"
    fresh = client_factory(absent_db, "room-door-real", "fresh")
    fresh.initialize()
    no_board = fresh.call("hive_status")
    assert no_board["isError"] is True, no_board
    assert "no board" in no_board["payload"]["error"], no_board
    assert not absent_db.exists()
    assert not absent_db.parent.exists()


def test_join_a_room_the_session_is_not_in_is_refused(tmp_path, client_factory):
    """A real room refuses a session that neither owns it nor joined it."""
    db = tmp_path / "swarm_bus.db"
    room = "room-door-theirs"
    _prepare(db, room)
    _open_room(db, "room-door-mine")
    _join_member(db, room, "room-door-insider", "insider")

    # A stranger with an id of its own.
    stranger = client_factory(db, room, "stranger", session="not-a-session-here")
    stranger.initialize()
    refused = stranger.call("hive_status")
    assert refused["isError"] is True, refused
    error = refused["payload"]["error"]
    assert "not part of" in error
    assert room in error
    assert "not-a-session-here" in error

    # The parent of a *different* room is a stranger here too: naming a room
    # must never fall back to "a room this session does have".
    neighbour = client_factory(db, room, "neighbour", session="room-door-mine")
    neighbour.initialize()
    cross = neighbour.call("hive_members")
    assert cross["isError"] is True, cross
    assert "not part of" in cross["payload"]["error"]

    # Nothing was written by either refused join.
    messages, roster = _counts(db)
    assert messages == 0
    assert roster == 1  # only the insider seeded above

    assert stranger.request("ping").get("result") == {}


def test_join_a_room_the_session_belongs_to_succeeds(tmp_path, client_factory):
    """The parent session and a roster member both answer; flags or env carry it."""
    db = tmp_path / "swarm_bus.db"
    room = "room-door-open"
    parent = room  # a room's id IS its parent session id
    _open_room(db, room)
    _join_member(db, room, "room-door-member", "member")

    # 1. The room's parent session, named by --room and --session.
    owner = client_factory(db, room, "owner", session=parent)
    owner.initialize()
    status = owner.call("hive_status")
    assert not status["isError"], status
    assert status["payload"]["swarm_id"] == room
    post = owner.call("hive_post", {"kind": "finding", "body": "through the door"})
    assert not post["isError"], post
    assert post["payload"]["ok"] is True

    # 2. A member on the roster, which is not the parent.
    member = client_factory(db, room, "member", session="room-door-member")
    member.initialize()
    inbox = member.call("hive_inbox", {"limit": 5})
    assert not inbox["isError"], inbox
    bodies = [m["body"] for m in inbox["payload"]["messages"]]
    assert "through the door" in bodies

    # 3. The same join carried entirely by the environment the host sets.
    from_env = client_factory(
        db,
        None,
        "from-env",
        session=None,
        env={"HERMES_SWARM_ROOM": room, "HERMES_SESSION_ID": parent},
    )
    from_env.initialize()
    env_status = from_env.call("hive_status")
    assert not env_status["isError"], env_status
    assert env_status["payload"]["swarm_id"] == room

    raw = sqlite3.connect(str(db))
    try:
        bodies = sorted(r[0] for r in raw.execute("SELECT body FROM messages"))
    finally:
        raw.close()
    assert bodies == ["through the door"]


def test_no_identity_refuses_room_bound_tools(tmp_path, client_factory):
    """With no session identity, every room-bound tool is refused — no guessing."""
    db = tmp_path / "swarm_bus.db"
    room = "room-door-anonymous"
    _prepare(db, room)
    _join_member(db, room, "room-door-known", "known")

    c = client_factory(db, room, "anonymous", session=None)
    init = c.initialize()
    assert init["serverInfo"]["name"] == "hermes-swarm"
    assert "HERMES_SESSION_ID" in init["instructions"]
    assert "NO SESSION IDENTITY" in init["instructions"]

    for tool, args in (
        ("hive_status", {}),
        ("hive_inbox", {"limit": 5}),
        ("hive_members", {}),
        ("hive_post", {"kind": "progress", "body": "must not land"}),
    ):
        refused = c.call(tool, args)
        assert refused["isError"] is True, (tool, refused)
        error = refused["payload"]["error"]
        assert "no session identity" in error, (tool, refused)
        assert "HERMES_SESSION_ID" in error, (tool, refused)
        assert "--session" in error, (tool, refused)

    # The catalogue and ping still answer, and nothing was written.
    assert len(c.request("tools/list")["result"]["tools"]) == len(EXPECTED_TOOLS)
    assert c.request("ping").get("result") == {}
    messages, roster = _counts(db)
    assert messages == 0
    assert roster == 1

    # Refused before the board: a --db path that does not exist is not created,
    # so a misconfigured client cannot leave a second empty board behind.
    ghost_db = tmp_path / "elsewhere" / "swarm_bus.db"
    ghost = client_factory(ghost_db, "room-door-nowhere", "ghost", session=None)
    ghost.initialize()
    assert ghost.call("hive_status")["isError"] is True
    assert not ghost_db.exists()
    assert not ghost_db.parent.exists()


def test_list_rooms_shows_no_secrets(tmp_path):
    """--list-rooms prints room ids and open/closed status, and nothing secret."""
    db = tmp_path / "swarm_bus.db"
    plugin_bus = _plugin_bus()
    conn = plugin_bus.connect(str(db))
    try:
        plugin_bus.ensure_swarm(conn, "room-listed-open", "pytest")
        plugin_bus.ensure_swarm(conn, "room-listed-done", "pytest")
        plugin_bus.close_room(conn, "room-listed-done", "pytest")
    finally:
        conn.close()

    listed = subprocess.run(
        [sys.executable, str(SERVER), "--list-rooms", "--db", str(db)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert listed.returncode == 0, listed.stderr
    lines = listed.stdout.splitlines()
    assert sorted(lines) == [
        "room-listed-done\tclosed",
        "room-listed-open\topen",
    ]
    combined = listed.stdout + listed.stderr
    assert "token" not in combined.lower()
    assert "mcp_rooms" not in combined.lower()

    # No allowlist file was written, and no room was invented.
    assert not (db.parent / "mcp_rooms.json").exists()
    raw = sqlite3.connect(str(db))
    try:
        rooms = sorted(r[0] for r in raw.execute("SELECT swarm_id FROM swarms"))
    finally:
        raw.close()
    assert rooms == ["room-listed-done", "room-listed-open"]

    # A missing board is reported, never created.
    missing = tmp_path / "nowhere" / "swarm_bus.db"
    absent = subprocess.run(
        [sys.executable, str(SERVER), "--list-rooms", "--db", str(missing)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert absent.returncode == 0, absent.stderr
    assert absent.stdout == ""
    assert "no board" in absent.stderr
    assert not missing.exists()
    assert not missing.parent.exists()


# ── the required one-command selftest ───────────────────────────────────────


def test_selftest_exits_zero():
    proc = subprocess.run(
        [sys.executable, str(SERVER), "--selftest"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert "SELFTEST PASSED" in proc.stdout
    for marker in (
        "OK initialize",
        "OK refused: room that does not exist",
        "OK refused: session is not part of the room",
        "OK refused: no session identity",
        "OK tools/list",
        "OK post",
        "OK inbox",
        "OK status",
        "OK claim",
        "OK retire",
    ):
        assert marker in proc.stdout, proc.stdout
    assert "token" not in proc.stdout.lower()
