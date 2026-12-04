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

EXPECTED_TOOLS = {
    "swarm_status",
    "swarm_inbox",
    "swarm_post",
    "swarm_claim",
    "swarm_board",
    "swarm_members",
    "swarm_retire",
    "swarm_wake",
}


def _plugin_bus():
    spec = importlib.util.spec_from_file_location("mcp_test_plugin_bus", PLUGIN_BUS)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["mcp_test_plugin_bus"] = module
    spec.loader.exec_module(module)
    return module


class MpcClient:
    """One server process, one JSON-RPC request at a time."""

    def __init__(self, db: Path, room: str, name: str, read_only: bool = False):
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
        if read_only:
            argv.append("--read-only")
        self.proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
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

    def make(db: Path, room: str, name: str, read_only: bool = False) -> MpcClient:
        c = MpcClient(db, room, name, read_only)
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
    alpha = client_factory(db, room, "alpha")
    beta = client_factory(db, room, "beta")
    alpha.initialize()
    beta.initialize()

    post = alpha.call(
        "swarm_post",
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
    inbox = beta.call("swarm_inbox", {"limit": 10})
    assert not inbox["isError"], inbox
    assert inbox["payload"]["count"] == 1
    assert inbox["payload"]["messages"][0]["body"] == "written by the mcp server"
    assert inbox["payload"]["swarm_id"] == room


def test_status_claim_retire_against_temp_db(tmp_path, client_factory):
    db = tmp_path / "swarm_bus.db"
    room = "room-lifecycle"
    c = client_factory(db, room, "lifecycle")
    c.initialize()

    post = c.call(
        "swarm_post", {"kind": "progress", "body": "starting lifecycle check"}
    )
    assert not post["isError"], post

    status = c.call("swarm_status")
    assert not status["isError"], status
    assert status["payload"]["swarm_id"] == room
    assert status["payload"]["message_count"] == 1

    claim = c.call(
        "swarm_claim", {"action": "claim", "item": "pkg/file.py", "ttl": 30}
    )
    assert not claim["isError"], claim
    assert claim["payload"]["ok"] is True
    assert claim["payload"]["holder"] == "lifecycle"

    board = c.call(
        "swarm_board", {"action": "set", "key": "decision", "value": "ship"}
    )
    assert not board["isError"], board
    fetched = c.call("swarm_board", {"action": "get", "key": "decision"})
    assert fetched["payload"]["value"] == "ship"

    members = c.call("swarm_members")
    assert members["payload"]["counts"]["active"] == 1

    retire = c.call("swarm_retire", {"status": "done", "summary": "all clear"})
    assert not retire["isError"], retire
    assert retire["payload"]["ok"] is True
    assert retire["payload"]["was_member"] is True
    assert retire["payload"]["state"] in {"retired", "done"}

    after = c.call("swarm_members")
    assert after["payload"]["counts"]["active"] == 0
    assert (
        after["payload"]["counts"]["done"]
        + after["payload"]["counts"]["departed"]
        == 1
    )

    wake = c.call("swarm_wake", {"goal": "check the wake output"})
    assert wake["payload"]["can_spawn"] is False
    assert wake["payload"]["mode"] == "spawn_text"
    assert "delegate_task(" in wake["payload"]["delegate_task_call"]
    assert "cannot spawn" in wake["payload"]["note"]


def test_wake_resume_call_and_retire_targets_member(tmp_path, client_factory):
    db = tmp_path / "swarm_bus.db"
    room = "room-wake"
    c = client_factory(db, room, "mcp-peer")
    c.initialize()
    # Registering this MCP member gives the room a live peer to inspect.
    assert not c.call("swarm_post", {"kind": "progress", "body": "online"})["isError"]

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
        "swarm_wake", {"member": "worker-9", "message": "pick up the review"}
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

    refused = c.call("swarm_retire", {"member": "primary"})
    assert refused["isError"] is True
    assert "primary" in refused["payload"]["error"]

    retired = c.call("swarm_retire", {"member": "worker-9", "reason": "done"})
    assert not retired["isError"], retired
    assert retired["payload"]["member"] == "worker-session-9"
    assert retired["payload"]["state"] in {"retired", "departed"}

    again = c.call("swarm_retire", {"member": "worker-9"})
    assert again["payload"]["already"] is True

    dead = c.call("swarm_wake", {"member": "worker-9"})
    assert dead["isError"] is True
    assert "retired" in dead["payload"]["error"]


# ── read-only is a refusal, not a crash ─────────────────────────────────────


def test_read_only_refuses_post(tmp_path, client_factory):
    db = tmp_path / "swarm_bus.db"
    room = "room-readonly"
    plugin_bus = _plugin_bus()
    conn = plugin_bus.connect(str(db))
    try:
        plugin_bus.ensure_swarm(conn, room, "t")
    finally:
        conn.close()

    c = client_factory(db, room, "reader", read_only=True)
    c.initialize()

    refused = c.call(
        "swarm_post", {"kind": "finding", "body": "must not land"}
    )
    assert refused["isError"] is True
    error = refused["payload"]["error"]
    assert "read-only" in error
    assert "swarm_post" in error

    claim = c.call("swarm_claim", {"action": "claim", "item": "x"})
    assert claim["isError"] is True
    assert "read-only" in claim["payload"]["error"]

    retire = c.call("swarm_retire", {})
    assert retire["isError"] is True

    # The loop is still alive after refusals, and nothing was written.
    assert c.request("ping").get("result") == {}
    read = c.call("swarm_status")
    assert not read["isError"], read
    assert read["payload"]["message_count"] == 0

    raw = sqlite3.connect(str(db))
    try:
        n = raw.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    finally:
        raw.close()
    assert n == 0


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
