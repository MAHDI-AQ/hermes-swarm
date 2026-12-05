"""MCP stdio contract tests: spawn server.py and speak JSON-RPC to it.

Run from the repository root:
    uv run --no-project --with pytest python -m pytest packages/mcp -q

The tests use only stdlib. Each test gets its own temp database. The shared-file
proof reads back the MCP-written row through the plugin's own ``bus.py`` loaded
by path, so a copied or shadow board would fail.
"""

from __future__ import annotations

import importlib.util
import json
import os
import queue
import sqlite3
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

MCP_DIR = Path(__file__).resolve().parents[1]
SERVER = MCP_DIR / "server.py"
PLUGIN_BUS = MCP_DIR.parent / "plugin" / "bus.py"
ROOMS_FILE = "mcp_rooms.json"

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


def _grant(db: Path, room: str, token: str | None = None) -> str:
    """Write the owner's allowlist beside the board; return the room's token."""
    token = token or f"tok-{room}-0123456789abcdef"
    path = db.parent / ROOMS_FILE
    path.write_text(
        json.dumps(
            {
                "rooms": [
                    {
                        "room": room,
                        "token": token,
                        "created_ts": 1.0,
                        "note": "pytest grant",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return token


def _prepare(db: Path, room: str) -> str:
    """The two preconditions for a join: the room exists and it is granted."""
    _open_room(db, room)
    return _grant(db, room)


class MpcClient:
    """One server process, one JSON-RPC request at a time."""

    def __init__(
        self,
        db: Path,
        room: str,
        name: str,
        read_only: bool = False,
        token: str | None = None,
        env: dict | None = None,
    ):
        argv = [
            sys.executable,
            str(SERVER),
            "--db",
            str(db),
            "--room",
            room,
            "--name",
            name,
        ]
        if token is not None:
            argv += ["--room-token", token]
        if read_only:
            argv.append("--read-only")
        child_env = os.environ.copy()
        for key in (
            "HERMES_SWARM_ROOM",
            "HERMES_SWARM_AGENT",
            "HERMES_SWARM_DB",
            "HERMES_SWARM_ROOM_TOKEN",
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
        room: str,
        name: str,
        read_only: bool = False,
        token: str | None = None,
        env: dict | None = None,
    ) -> MpcClient:
        c = MpcClient(db, room, name, read_only, token, env)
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
    token = _prepare(db, room)
    alpha = client_factory(db, room, "alpha", token=token)
    beta = client_factory(db, room, "beta", token=token)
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
    token = _prepare(db, room)
    c = client_factory(db, room, "lifecycle", token=token)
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
    token = _prepare(db, room)
    c = client_factory(db, room, "mcp-peer", token=token)
    c.initialize()
    # Registering this MCP member gives the room a live peer to inspect.
    assert not c.call("hive_post", {"kind": "progress", "body": "online"})["isError"]

    plugin_bus = _plugin_bus()
    conn = plugin_bus.connect(str(db))
    try:
        plugin_bus.register_child(
            conn,
            room,
            "worker-session-9",
            "sa-123",
            "worker-9",
            "test lane",
            role_kind_value="specialist",
        )
    finally:
        conn.close()

    wake = c.call(
        "hive_wake", {"member": "worker-9", "message": "pick up the review"}
    )
    assert not wake["isError"], wake
    assert wake["payload"]["mode"] == "resume"
    assert wake["payload"]["subagent_id"] == "sa-123"
    assert wake["payload"]["call"]["arguments"] == {
        "action": "continue",
        "subagent_id": "sa-123",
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
    token = _prepare(db, room)

    c = client_factory(db, room, "reader", read_only=True, token=token)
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


# ── the door: a granted room plus its token, or nothing ─────────────────────


def test_join_without_token_is_refused(tmp_path, client_factory):
    """A granted room still needs its token; the room id alone is not access."""
    db = tmp_path / "swarm_bus.db"
    room = "room-door-no-token"
    _prepare(db, room)

    c = client_factory(db, room, "no-token")  # no --room-token, no env token
    c.initialize()

    refused = c.call("hive_status")
    assert refused["isError"] is True, refused
    error = refused["payload"]["error"]
    assert "requires its token" in error
    assert room in error
    assert "--room-token" in error

    # Refused before the board: no member, no message, and the loop survives.
    assert c.request("ping").get("result") == {}
    raw = sqlite3.connect(str(db))
    try:
        messages = raw.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        roster = raw.execute("SELECT COUNT(*) FROM roster").fetchone()[0]
    finally:
        raw.close()
    assert messages == 0
    assert roster == 0


def test_join_with_wrong_token_is_refused(tmp_path, client_factory):
    """A wrong token is a refusal, never a silent fallback to another room."""
    db = tmp_path / "swarm_bus.db"
    room = "room-door-wrong-token"
    token = _prepare(db, room)

    c = client_factory(db, room, "impostor", token="not-the-granted-token")
    c.initialize()
    refused = c.call("hive_status")
    assert refused["isError"] is True, refused
    assert "is wrong" in refused["payload"]["error"]

    # A token supplied per call is checked the same way.
    inline = c.call("hive_inbox", {"room_token": token[:-1] + "X"})
    assert inline["isError"] is True, inline
    assert "is wrong" in inline["payload"]["error"]
    assert c.request("ping").get("result") == {}


def test_join_room_not_in_allowlist_is_refused(tmp_path, client_factory):
    """A room that exists but was never granted cannot be joined by naming it."""
    db = tmp_path / "swarm_bus.db"
    room = "room-door-ungranted"
    _open_room(db, room)
    other = _grant(db, "room-door-someone-else")

    c = client_factory(db, room, "stranger", token=other)
    c.initialize()
    refused = c.call("hive_status")
    assert refused["isError"] is True, refused
    error = refused["payload"]["error"]
    assert "allowlist" in error
    assert room in error
    assert "--grant-room" in error


def test_join_room_that_does_not_exist_is_refused(tmp_path, client_factory):
    """A granted id that names no room is refused, and no room is created."""
    db = tmp_path / "swarm_bus.db"
    room = "room-door-ghost"
    token = _grant(db, room)  # granted, but no chat ever opened it
    _open_room(db, "room-door-real")  # a real room exists on the same board

    c = client_factory(db, room, "ghost", token=token)
    c.initialize()
    refused = c.call("hive_status")
    assert refused["isError"] is True, refused
    error = refused["payload"]["error"]
    assert "does not exist" in error
    assert "hive_register" in error

    # The server did not open it: the board still holds only the real room.
    raw = sqlite3.connect(str(db))
    try:
        rooms = [r[0] for r in raw.execute("SELECT swarm_id FROM swarms")]
    finally:
        raw.close()
    assert rooms == ["room-door-real"]


def test_join_with_valid_token_succeeds(tmp_path, client_factory):
    """The granted token opens the door: flag, env var and tool-call field."""
    db = tmp_path / "swarm_bus.db"
    room = "room-door-open"
    token = _prepare(db, room)

    c = client_factory(db, room, "granted", token=token)
    c.initialize()
    status = c.call("hive_status")
    assert not status["isError"], status
    assert status["payload"]["swarm_id"] == room

    post = c.call("hive_post", {"kind": "finding", "body": "through the door"})
    assert not post["isError"], post
    assert post["payload"]["ok"] is True

    # HERMES_SWARM_ROOM_TOKEN is the same grant, without the flag.
    env_client = client_factory(
        db, room, "from-env", env={"HERMES_SWARM_ROOM_TOKEN": token}
    )
    env_client.initialize()
    assert not env_client.call("hive_inbox", {"limit": 5})["isError"]

    # room_token on the tool call is the third accepted carrier.
    inline = client_factory(db, room, "inline")
    inline.initialize()
    carried = inline.call(
        "hive_post",
        {"kind": "progress", "body": "token in the call", "room_token": token},
    )
    assert not carried["isError"], carried

    raw = sqlite3.connect(str(db))
    try:
        bodies = sorted(r[0] for r in raw.execute("SELECT body FROM messages"))
    finally:
        raw.close()
    assert bodies == ["through the door", "token in the call"]


def test_missing_allowlist_refuses_room_and_keeps_serving(tmp_path, client_factory):
    """No mcp_rooms.json: every join is refused, the protocol still answers."""
    db = tmp_path / "swarm_bus.db"
    room = "room-door-no-file"
    _open_room(db, room)
    assert not (db.parent / ROOMS_FILE).exists()

    c = client_factory(db, room, "no-allowlist", token="any-token-at-all")
    init = c.initialize()
    assert init["serverInfo"]["name"] == "hermes-swarm"

    for tool, args in (
        ("hive_status", {}),
        ("hive_inbox", {"limit": 5}),
        ("hive_members", {}),
        ("hive_post", {"kind": "progress", "body": "must not land"}),
    ):
        refused = c.call(tool, args)
        assert refused["isError"] is True, (tool, refused)
        assert "allowlist" in refused["payload"]["error"], (tool, refused)

    # The catalogue and ping still answer; nothing was written.
    assert len(c.request("tools/list")["result"]["tools"]) == len(EXPECTED_TOOLS)
    assert c.request("ping").get("result") == {}
    raw = sqlite3.connect(str(db))
    try:
        assert raw.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
    finally:
        raw.close()


def test_grant_and_list_rooms_cli(tmp_path):
    """--grant-room mints a stanza; --list-rooms prints ids and never tokens."""
    db = tmp_path / "swarm_bus.db"
    rooms_path = tmp_path / ROOMS_FILE

    granted = subprocess.run(
        [sys.executable, str(SERVER), "--grant-room", "room-cli", "--db", str(db)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert granted.returncode == 0, granted.stderr
    stanza = json.loads(granted.stdout)
    assert stanza["room"] == "room-cli"
    assert len(stanza["token"]) >= 32
    assert stanza["created_ts"] > 0
    assert stanza["note"]

    on_disk = json.loads(rooms_path.read_text(encoding="utf-8"))
    assert [e["room"] for e in on_disk["rooms"]] == ["room-cli"]
    assert on_disk["rooms"][0]["token"] == stanza["token"]
    if os.name == "posix":
        assert stat.S_IMODE(rooms_path.stat().st_mode) == 0o600

    listed = subprocess.run(
        [sys.executable, str(SERVER), "--list-rooms", "--db", str(db)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert listed.returncode == 0, listed.stderr
    assert listed.stdout.splitlines() == ["room-cli"]
    assert stanza["token"] not in listed.stdout
    assert stanza["token"] not in listed.stderr

    # Re-granting replaces the entry in place and mints a fresh token.
    again = subprocess.run(
        [sys.executable, str(SERVER), "--grant-room", "room-cli", "--db", str(db)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert again.returncode == 0, again.stderr
    second = json.loads(again.stdout)
    assert second["token"] != stanza["token"]
    on_disk = json.loads(rooms_path.read_text(encoding="utf-8"))
    assert len(on_disk["rooms"]) == 1
    assert on_disk["rooms"][0]["token"] == second["token"]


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
        "OK tools/list",
        "OK post",
        "OK inbox",
        "OK status",
        "OK claim",
        "OK retire",
    ):
        assert marker in proc.stdout, proc.stdout
