"""V25 API hardening regressions (API-02/03/06/07/08).

Each test attacks the shipped dashboard surface and keeps a positive control:

| id | boundary |
|---|---|
| API-03 | a WebSocket admits no opaque/null origin without host attestation, and its identity is the host session - never a claimed viewer or a forged header |
| API-08 | ``/replay`` has one room-scoped clock; messages never appear without their events, and another room's writes never move the cut |
| API-02 | ``/state`` and ``/telemetry`` answer a typed 404 for an unknown/foreign scope instead of silently rendering the root |
| API-06 | every failure carries ``error_code`` and a status a monitor can see; error text leaks no path |
| API-07 | mutations and expensive reads are rate-limited by authenticated identity / peer address, so viewer rotation does not reset the bucket |
"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from _kit import load as _kit_load

PREFIX = "/api/plugins/hermes-swarm"


class _DummyCtx:
    def __init__(self) -> None:
        self.tools: dict[str, Any] = {}
        self.hooks: dict[str, Any] = {}
        self.commands: dict[str, Any] = {}
        self.prompt_sections: dict[str, Any] = {}
        self._cfg: dict[str, Any] = {}

    def register_tool(self, name: str = "", toolset: str = "", schema: Any = None, handler: Any = None, **_: Any) -> None:
        self.tools[name] = handler

    def register_hook(self, name: str = "", handler: Any = None, **_: Any) -> None:
        self.hooks[name] = handler

    def register_command(self, name: str = "", handler: Any = None, **_: Any) -> None:
        self.commands[name] = handler

    def register_system_prompt_section(self, name: str = "", fn: Any = None, **_: Any) -> None:
        self.prompt_sections[name] = fn

    def register_middleware(self, *_: Any, **__: Any) -> None:
        pass

    def register_gateway_router(self, *_: Any, **__: Any) -> None:
        pass

    def register_skill(self, *_: Any, **__: Any) -> None:
        pass

    def register_cli_command(self, *_: Any, **__: Any) -> None:
        pass

    def get_config(self, key: str, default: Any = None) -> Any:
        return self._cfg.get(key, default)


class _Req:
    """Duck-typed request: optional host-attested state, headers, query, body, peer."""

    def __init__(
        self,
        *,
        body: dict[str, Any] | None = None,
        query: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        session_id: str = "",
        hosted: bool = False,
        peer: str = "127.0.0.1",
    ) -> None:
        self.headers = dict(headers or {})
        self.query_params = dict(query or {})
        self._body = dict(body or {})
        self.client = SimpleNamespace(host=peer)
        state = SimpleNamespace()
        if session_id:
            state.session_id = session_id
        if hosted:
            state.hosted_http_authenticated = True
        self.state = state

    async def json(self) -> dict[str, Any]:
        return dict(self._body)


class _Resp:
    def __init__(self) -> None:
        self.status_code = 200
        self.headers: dict[str, str] = {}


class _GatewaySeam:
    """Play the Hermes gateway: stamp ``scope.state.session_id`` only from its private header."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") in ("http", "websocket"):
            headers = {
                k.decode("latin-1").lower(): v.decode("latin-1")
                for k, v in (scope.get("headers") or [])
            }
            session_id = (headers.get("x-test-host-session") or "").strip()
            if session_id:
                scope = {**scope, "state": {**scope.get("state", {}), "session_id": session_id}}
        await self.app(scope, receive, send)


def _make_state_db(path: Path, session_id: str) -> None:
    """Minimal Hermes ``state.db`` so transcript/telemetry paths have real rows."""
    import sqlite3

    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, model TEXT)")
        conn.execute(
            "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, "
            "tool_name TEXT, content TEXT, tool_calls TEXT, timestamp REAL)"
        )
        conn.execute("INSERT INTO sessions(id, model) VALUES (?, ?)", (session_id, "test-model"))
        conn.execute(
            "INSERT INTO messages(session_id, role, tool_name, content, tool_calls, timestamp) "
            "VALUES (?, 'assistant', '', 'ack', '[]', 2.0)",
            (session_id,),
        )
        conn.commit()
    finally:
        conn.close()


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _client(env: dict[str, Any]):
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    app = FastAPI()
    app.include_router(env["plugin_api"].router, prefix=PREFIX)
    return TestClient(_GatewaySeam(app), raise_server_exceptions=False)


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """One bus DB holding room A (with an open and a closed sub-scope) and room B."""
    hh = tmp_path / "hermes_home"
    hh.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh))
    for key in (
        "HERMES_SWARM_DB_PATH",
        "HERMES_SWARM_VIEWER_TOKEN",
        "HERMES_SWARM_VIEWER_SECRET",
        "HERMES_SWARM_ALLOWED_ORIGINS",
        "HERMES_DASHBOARD_SESSION_TOKEN",
    ):
        monkeypatch.delenv(key, raising=False)

    init = _kit_load("__init__")
    bus = _kit_load("bus")
    tools = _kit_load("tools")
    hooks = _kit_load("hooks")
    auth = _kit_load("dashboard.auth")
    routes_read = _kit_load("dashboard.routes_read")
    routes_write = _kit_load("dashboard.routes_write")
    ws_transport = _kit_load("dashboard.ws_transport")
    sse_shim = _kit_load("dashboard.sse_shim")
    plugin_api = _kit_load("dashboard.plugin_api")

    ctx = _DummyCtx()
    init.register(ctx)
    auth._rate_reset()

    tag = _tag()
    owner_a, owner_b = f"sess_owner_a_{tag}", f"sess_owner_b_{tag}"
    worker_a = f"sess_worker_a_{tag}"
    room_a, room_b = f"sw-alpha-{tag}", f"sw-beta-{tag}"
    sub_a, sub_b = f"{room_a}:sub", f"{room_b}:sub"
    sub_closed = f"{room_a}:closed"

    ctx.hooks["pre_llm_call"](session_id=owner_a, platform="desktop", user_message="/swarm v25 api hardening")
    opened = json.loads(tools.hive_scope({"action": "open", "scope_id": room_a, "goal": f"api {room_a}"}, session_id=owner_a))
    assert opened.get("ok") is True, opened

    _make_state_db(hh / "state.db", owner_a)

    db = bus.db_path_for_owner(owner_a)
    conn = bus.connect(db)
    try:
        bus.scope_open(conn, root_swarm_id=room_b, owner_session=owner_b, tier="B", vision_anchor="beta room", scope_id=room_b)
        bus.scope_open(conn, root_swarm_id=room_a, parent_scope_id=room_a, owner_session=owner_a, tier="B", vision_anchor="sub", scope_id=sub_a)
        bus.scope_open(conn, root_swarm_id=room_b, parent_scope_id=room_b, owner_session=owner_b, tier="B", vision_anchor="beta sub", scope_id=sub_b)
        bus.scope_open(conn, root_swarm_id=room_a, parent_scope_id=room_a, owner_session=owner_a, tier="B", vision_anchor="closed sub", scope_id=sub_closed)
        conn.execute("UPDATE scopes SET state='closed', closed_ts=? WHERE scope_id=?", (1_700_000_000.0, sub_closed))
        bus.roster_upsert(conn, room_a, worker_a, role_name="coder", role_profile="coder", parent_session=owner_a)
        bus.post_msg(conn, room_b, owner_b, "owner", "info", f"BETA-SENTINEL-{tag} must never cross")
        conn.commit()
    finally:
        conn.close()

    data: dict[str, Any] = {
        "hh": hh,
        "init": init,
        "bus": bus,
        "tools": tools,
        "hooks": hooks,
        "auth": auth,
        "rr": routes_read,
        "rw": routes_write,
        "ws": ws_transport,
        "sse": sse_shim,
        "plugin_api": plugin_api,
        "ctx": ctx,
        "owner_a": owner_a,
        "owner_b": owner_b,
        "worker_a": worker_a,
        "room_a": room_a,
        "room_b": room_b,
        "sub_a": sub_a,
        "sub_b": sub_b,
        "sub_closed": sub_closed,
        "db": db,
        "sentinel": f"BETA-SENTINEL-{tag}",
    }
    yield data
    auth._rate_reset()
    bus.close_pooled(db)
    bus.close_pooled(bus.db_path())


# ── API-03: WebSocket origin gate + host-bound identity ─────────────────────


def _ws_refused(client, path: str, origin: str | None, headers: dict[str, str] | None = None) -> None:
    from starlette.websockets import WebSocketDisconnect

    hdrs = dict(headers or {})
    if origin is not None:
        hdrs["origin"] = origin
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with client.websocket_connect(path, headers=hdrs):
            pass
    assert excinfo.value.code == 1008, excinfo.value


def test_api03_ws_rejects_null_and_foreign_origins_without_host_attestation(env):
    client = _client(env)
    owner_a, room_a = env["owner_a"], env["room_a"]
    path = f"{PREFIX}/ws?viewer={owner_a}&swarm={room_a}"

    # A sandboxed iframe on any site presents Origin: null; with no host attestation it is refused.
    _ws_refused(client, path, "null")
    _ws_refused(client, path, "file://")
    _ws_refused(client, path, "https://evil.example")
    _ws_refused(client, path, "https://localhost.evil.example")
    _ws_refused(client, f"{PREFIX}/ws?viewer={env['owner_b']}&swarm={env['room_b']}", "null")

    # A forged identity header is not host attestation either.
    _ws_refused(client, path, "null", {"x-hermes-session-id": owner_a})
    _ws_refused(client, path, "null", {"x-hermes-session-id": env["owner_b"]})


def test_api03_ws_admits_host_attested_socket_and_binds_host_session(env):
    client = _client(env)
    owner_a, room_a = env["owner_a"], env["room_a"]

    # Opaque origin is allowed when the host authenticated the socket, and identity == host session.
    with client.websocket_connect(
        f"{PREFIX}/ws?swarm={room_a}",
        headers={"origin": "null", "x-test-host-session": owner_a},
    ) as ws:
        hello = ws.receive_json()
        assert hello.get("type") == "hello", hello
        assert hello["state"]["root_swarm"]["id"] == room_a

    # Same host session through a loopback origin, with no ?viewer= at all.
    with client.websocket_connect(
        f"{PREFIX}/ws?swarm={room_a}",
        headers={"origin": "http://localhost:8787", "x-test-host-session": owner_a},
    ) as ws:
        hello = ws.receive_json()
        assert hello.get("type") == "hello" and hello["state"]["root_swarm"]["id"] == room_a

    # A claimed viewer that disagrees with the host session is refused (accept, error, close 1008).
    from starlette.websockets import WebSocketDisconnect

    with client.websocket_connect(
        f"{PREFIX}/ws?viewer={env['owner_b']}&swarm={env['room_b']}",
        headers={"origin": "http://localhost:8787", "x-test-host-session": owner_a},
    ) as ws:
        frame = ws.receive_json()
        assert frame.get("type") == "error" and "mismatch" in str(frame.get("error") or "")
        with pytest.raises(WebSocketDisconnect) as excinfo:
            ws.receive_json()
        assert excinfo.value.code == 1008


def test_api03_ws_ignores_forged_session_header_on_loopback_and_keeps_mid_socket_guard(env):
    client = _client(env)
    owner_a, owner_b = env["owner_a"], env["owner_b"]
    room_a, room_b = env["room_a"], env["room_b"]

    # Loopback cockpit without host attestation: the claimed viewer binds; a forged
    # x-hermes-session-id for room B must not move the socket.
    with client.websocket_connect(
        f"{PREFIX}/ws?viewer={owner_a}&swarm={room_a}",
        headers={"origin": "http://127.0.0.1:8787", "x-hermes-session-id": owner_b},
    ) as ws:
        hello = ws.receive_json()
        assert hello.get("type") == "hello", hello
        assert hello["state"]["root_swarm"]["id"] == room_a
        assert env["sentinel"] not in json.dumps(hello)

        ws.send_json({"type": "subscribe", "viewer": owner_b})
        guard = ws.receive_json()
        assert guard.get("type") == "error" and "cannot switch viewer" in str(guard.get("error") or "")

        ws.send_json({"type": "subscribe", "root": room_b})
        switched = ws.receive_json()
        assert switched.get("type") == "error" and switched.get("error_code") == "forbidden", switched
        assert env["sentinel"] not in json.dumps(switched)


def test_api03_ws_null_origin_only_with_operator_allowlist(env, monkeypatch):
    """The ``null`` ban is a default, not a hard wall: an operator can name it explicitly."""
    client = _client(env)
    path = f"{PREFIX}/ws?viewer={env['owner_a']}&swarm={env['room_a']}"

    monkeypatch.setenv("HERMES_SWARM_ALLOWED_ORIGINS", "https://desk.internal")
    _ws_refused(client, path, "null")

    monkeypatch.setenv("HERMES_SWARM_ALLOWED_ORIGINS", "null")
    with client.websocket_connect(path, headers={"origin": "null"}) as ws:
        hello = ws.receive_json()
        assert hello.get("type") == "hello", hello


# ── API-08: one room-scoped replay clock ────────────────────────────────────


def _append_event(conn, scope: str, event_type: str, ts: float, payload: dict[str, Any] | None = None) -> None:
    conn.execute(
        "INSERT INTO events (ts, scope_id, event_type, actor, payload_json) VALUES (?,?,?,?,?)",
        (ts, scope, event_type, "agent", json.dumps(payload or {})),
    )


def _seed_replay_room(env: dict[str, Any]) -> dict[str, Any]:
    """Room R with noise in room B first, then R's spans, 3 messages, 3 facts, one git artifact."""
    bus = env["bus"]
    room = f"{env['room_a']}:replay"
    t0 = 1_700_100_000.0
    conn = bus.connect(env["db"])
    try:
        bus.scope_open(conn, root_swarm_id=env["room_a"], parent_scope_id=env["room_a"], owner_session=env["owner_a"], tier="B", vision_anchor="replay", scope_id=room)
        # Another room writes first: DB-global event seq 1..5 belongs to room B.
        for i in range(5):
            _append_event(conn, env["room_b"], "noise.tick", t0 + 1 + i, {"i": i})
        # Room R's own spans come next (global seq 6, 7) and precede every message.
        _append_event(conn, room, "span.tool", t0 + 2, {"tool_name": "search", "step_id": 1})
        _append_event(conn, room, "span.tool", t0 + 3, {"tool_name": "patch", "step_id": 1})
        conn.commit()

        mids = [int(bus.post_msg(conn, room, env["owner_a"], "owner", "info", f"m{i}")) for i in (1, 2, 3)]
        for i, mid in enumerate(mids, start=1):
            conn.execute("UPDATE messages SET ts=? WHERE id=?", (t0 + 10 * i, mid))
        conn.commit()

        for i, ts in enumerate((t0 + 5, t0 + 15, t0 + 25), start=1):
            bus.fact_put(conn, room, f"fact{i}", f"value{i}")
            conn.execute("UPDATE facts SET created_ts=? WHERE scope_id=? AND key=?", (ts, room, f"fact{i}"))
            conn.commit()

        added = bus.artifact_add(conn, room, env["owner_a"], "tree.md", "report", body="tree", git_tree_sha="deadbeefcafe")
        conn.execute(
            "UPDATE artifacts SET created_ts=? WHERE scope_id=? AND name=?",
            (t0 + 6, room, "tree.md"),
        )
        conn.commit()
        assert added.get("ok", True) is not False, added
    finally:
        conn.close()
    return {
        "room": room,
        "t0": t0,
        "message_ids": mids,
        "message_ts": [t0 + 10, t0 + 20, t0 + 30],
        "room_event_count": 2,
    }


def test_api08_replay_uses_one_room_clock_and_events_never_lag_messages(env):
    seeded = _seed_replay_room(env)
    rr, room = env["rr"], seeded["room"]

    frames = {}
    for seq in (0, 1, 2, 3, 99):
        out = rr.replay_endpoint(viewer=env["owner_a"], swarm=env["room_a"], scope_id=room, seq=seq, request=_Req())
        assert out.get("ok") is True, out
        assert out.get("seq_clock") == "board_seq", out
        frames[seq] = out

    assert frames[0]["messages"] == [] and frames[0]["events"] == []
    assert [int(m["board_seq"]) for m in frames[3]["messages"]] == [1, 2, 3]
    for seq in (1, 2, 3):
        assert len(frames[seq]["messages"]) == seq
        assert {int(m["board_seq"]) for m in frames[seq]["messages"]} == set(range(1, seq + 1))

    # The defect: at seq 1..3 the room's own events were invisible while its messages were not.
    assert len(frames[1]["events"]) >= 1
    assert {e["scope_id"] for e in frames[1]["events"]} == {room}
    assert frames[99]["events"] and len(frames[99]["messages"]) == 3

    # Another room's five noise events never appear, and the boundary is a room seq, not a global one.
    for seq in (1, 2, 3, 99):
        assert env["room_b"] not in {e["scope_id"] for e in frames[seq]["events"]}
        assert int(frames[seq]["event_boundary_seq"]) >= 0
    assert len(frames[3]["events"]) == seeded["room_event_count"]


def test_api08_replay_cut_is_stable_when_another_room_writes_between_snapshots(env):
    seeded = _seed_replay_room(env)
    rr, conn = env["rr"], env["bus"].connect(env["db"])
    try:
        first = rr.replay_endpoint(viewer=env["owner_a"], swarm=env["room_a"], scope_id=seeded["room"], seq=2, request=_Req())
        assert first.get("ok") is True, first

        for i in range(6):
            _append_event(conn, env["room_b"], "noise.late", seeded["t0"] + 40 + i, {"late": i})
        conn.commit()

        second = rr.replay_endpoint(viewer=env["owner_a"], swarm=env["room_a"], scope_id=seeded["room"], seq=2, request=_Req())
        assert second.get("ok") is True, second
        assert [int(m["id"]) for m in second["messages"]] == [int(m["id"]) for m in first["messages"]]
        assert [int(e["seq"]) for e in second["events"]] == [int(e["seq"]) for e in first["events"]]
        assert float(second["cutoff_ts"]) == float(first["cutoff_ts"])

        # No cross-room event ever leaks into this room's cut.
        assert all(e["scope_id"] == seeded["room"] for e in second["events"])
    finally:
        conn.close()


def test_api08_fork_at_seq_copies_facts_up_to_that_instant(env):
    seeded = _seed_replay_room(env)
    bus, conn = env["bus"], env["bus"].connect(env["db"])
    try:
        for seq, expected in ((1, 1), (2, 2), (3, 3)):
            out = env["rr"].replay_endpoint(
                viewer=env["owner_a"], swarm=env["room_a"], scope_id=seeded["room"], seq=seq, request=_Req()
            )
            assert out.get("ok") is True, out
            cutoff = float(out["cutoff_ts"])
            expected_facts = int(
                conn.execute(
                    "SELECT COUNT(*) FROM facts WHERE scope_id=? AND created_ts<=? AND status IN ('active','verified','superseded')",
                    (seeded["room"], cutoff + 1e-6),
                ).fetchone()[0]
            )
            assert expected_facts == expected, (seq, cutoff, expected_facts)

            fork = bus.fork_scope_from_seq(conn, seeded["room"], seq, new_scope_id=f"{seeded['room']}:fork{seq}")
            assert fork.get("ok") is True, fork
            assert int(fork["copied_facts"]) == expected, fork
    finally:
        conn.close()


# ── API-02: typed scope resolution on /state and /telemetry ─────────────────


def test_api02_state_and_telemetry_answer_typed_404_for_unknown_and_foreign_scopes(env):
    rr, owner_a, room_a = env["rr"], env["owner_a"], env["room_a"]
    sentinel = env["sentinel"]

    # Valid scopes still resolve.
    for scope, expected in (("", room_a), ("all", None), (env["sub_a"], env["sub_a"]), (env["sub_closed"], env["sub_closed"])):
        resp = _Resp()
        out = rr.state(viewer=owner_a, swarm=room_a, scope_id=scope, request=_Req(), response=resp)
        assert out.get("ok") is True, (scope, out)
        assert resp.status_code == 200
        if expected is not None:
            assert (out.get("active_scope") or {}).get("scope_id") == expected, out.get("active_scope")

    # Unknown, foreign root, and foreign sub-scope are 404 on both projectors.
    for scope in ("sw-does-not-exist", env["room_b"], env["sub_b"]):
        resp = _Resp()
        out = rr.state(viewer=owner_a, swarm=room_a, scope_id=scope, request=_Req(), response=resp)
        assert out.get("ok") is False and out.get("error_code") == "scope_not_found", (scope, out)
        assert resp.status_code == 404
        assert "active_scope" not in out and "steps" not in out
        assert sentinel not in json.dumps(out)

        resp = _Resp()
        tel = rr.telemetry(viewer=owner_a, scope_id=scope, request=_Req(), response=resp)
        assert tel.get("ok") is False and tel.get("error_code") == "scope_not_found", (scope, tel)
        assert resp.status_code == 404
        assert sentinel not in json.dumps(tel)

    # A valid sub-scope is honored by telemetry, not root-fallback.
    tel_sub = rr.telemetry(viewer=owner_a, scope_id=env["sub_a"], request=_Req())
    assert tel_sub.get("ok") is True and tel_sub.get("scope_id") == env["sub_a"], tel_sub

    # A foreign room reference is a refusal, not a root fallback.
    resp = _Resp()
    foreign = rr.state(viewer=owner_a, swarm=env["room_b"], request=_Req(), response=resp)
    assert foreign.get("ok") is False and foreign.get("refused") is True and resp.status_code == 403, foreign
    assert sentinel not in json.dumps(foreign)


# ── API-06: typed error envelope ────────────────────────────────────────────


_LEAK_MARKERS = ("Traceback", "sqlite3.", "SELECT ", "INSERT ", "OperationalError", "C:\\Users\\")


def _assert_typed_failure(body: dict[str, Any], expected_code: str) -> None:
    assert body.get("ok") is False, body
    assert body.get("error_code") == expected_code, body
    assert isinstance(body.get("error"), str) and body["error"], body
    for marker in _LEAK_MARKERS:
        assert marker not in json.dumps(body), (marker, body)


def test_api06_error_envelope_is_typed_and_statused(env):
    client = _client(env)
    owner_a, room_a = env["owner_a"], env["room_a"]

    cases = [
        (client.get(f"{PREFIX}/state"), 400, "viewer_required"),
        (client.get(f"{PREFIX}/state", params={"viewer": owner_a, "swarm": room_a, "scope_id": "sw-nope"}), 404, "scope_not_found"),
        (client.get(f"{PREFIX}/state", params={"viewer": owner_a, "swarm": room_a, "board_limit": "abc"}), 400, "invalid_query_parameter"),
        (client.get(f"{PREFIX}/state", params={"viewer": owner_a, "swarm": room_a, "board_before": str(2**70)}), 400, "invalid_query_parameter"),
        (client.get(f"{PREFIX}/transcript", params={"viewer": owner_a, "member": "sess-ghost"}), 404, "member_not_found"),
        (client.get(f"{PREFIX}/replay", params={"viewer": owner_a, "swarm": room_a, "scope_id": "sw-nope"}), 404, "scope_not_found"),
        (client.get(f"{PREFIX}/flamegraph", params={"viewer": owner_a, "swarm": room_a, "scope_id": "sw-nope"}), 404, "scope_not_found"),
        (client.post(f"{PREFIX}/say", json={"viewer": owner_a, "swarm": room_a, "body": "x"}), 403, "unauthenticated"),
        (client.post(f"{PREFIX}/campaign/control", json={"viewer": owner_a, "swarm": room_a, "action": "pause"}), 403, "unauthenticated"),
        (client.post(f"{PREFIX}/fork", json={"viewer": owner_a, "swarm": room_a, "at_seq": 0}), 403, "unauthenticated"),
    ]
    for response, status, code in cases:
        assert response.status_code == status, (response.request.url, response.status_code, response.text)
        _assert_typed_failure(response.json(), code)

    # Authenticated but invalid input is a typed 400, not a silent 200 or a 422.
    bad_action = client.post(
        f"{PREFIX}/say",
        json={"viewer": owner_a, "swarm": room_a, "action": "nope", "to": env["worker_a"], "body": "x"},
        headers={"x-test-host-session": owner_a},
    )
    assert bad_action.status_code == 400, bad_action.text
    _assert_typed_failure(bad_action.json(), "invalid_request")

    # Caller-supplied paths are redacted from the message (no drive-letter echo).
    leak = client.get(
        f"{PREFIX}/state",
        params={"viewer": owner_a, "swarm": room_a, "scope_id": "C:\\Users\\v25probe\\secret"},
    )
    assert leak.status_code == 404
    body = leak.json()
    _assert_typed_failure(body, "scope_not_found")
    assert "Users" not in body["error"] and "C:" not in body["error"], body["error"]


# ── API-07: rate limiting by identity/peer, not by claimed viewer ───────────


def _host(session_id: str, peer: str = "127.0.0.1") -> _Req:
    return _Req(session_id=session_id, peer=peer)


def test_api07_mutations_return_429_and_rotating_viewer_does_not_reset(env):
    rw, owner_a, room_a = env["rw"], env["owner_a"], env["room_a"]

    statuses = []
    for i in range(61):
        resp = _Resp()
        out = rw.say(
            {"viewer": owner_a, "swarm": room_a, "to": env["worker_a"], "body": f"m{i}"},
            request=_host(owner_a),
            response=resp,
        )
        statuses.append((resp.status_code, out.get("error_code")))
        assert out.get("ok") is True or resp.status_code == 429, (i, out)
    assert statuses[60][0] == 429 and statuses[60][1] == "rate_limited", statuses[58:]

    # /campaign/control shares the mutation budget and the same 429 contract.
    resp = _Resp()
    camp = rw.campaign_control(
        {"viewer": owner_a, "swarm": room_a, "action": "pause"}, request=_host(owner_a), response=resp
    )
    assert resp.status_code == 429 and camp.get("error_code") == "rate_limited", (resp.status_code, camp)


def test_api07_replay_bucket_is_keyed_by_peer_not_claimed_viewer(env):
    rr, owner_a, room_a = env["rr"], env["owner_a"], env["room_a"]

    for _ in range(60):
        resp = _Resp()
        out = rr.replay_endpoint(viewer=owner_a, swarm=room_a, seq=0, request=_Req(peer="10.1.2.3"), response=resp)
        assert resp.status_code == 200, out

    resp = _Resp()
    spent = rr.replay_endpoint(viewer=owner_a, swarm=room_a, seq=0, request=_Req(peer="10.1.2.3"), response=resp)
    assert resp.status_code == 429 and spent.get("error_code") == "rate_limited", spent

    # Rotating to another member id from the same peer must not mint a fresh bucket.
    resp = _Resp()
    rotated = rr.replay_endpoint(
        viewer=f"sess_rotated_{env['room_a']}", swarm=room_a, seq=0, request=_Req(peer="10.1.2.3"), response=resp
    )
    assert resp.status_code == 429 and rotated.get("error_code") == "rate_limited", rotated

    # A different peer still gets service (the bound is the caller, not the endpoint).
    resp = _Resp()
    other = rr.replay_endpoint(viewer=owner_a, swarm=room_a, seq=0, request=_Req(peer="10.9.9.9"), response=resp)
    assert resp.status_code == 200 and other.get("ok") is True, other


def test_api07_expensive_reads_are_bounded_but_ws_and_sse_still_connect(env):
    rr, owner_a, room_a = env["rr"], env["owner_a"], env["room_a"]

    statuses = []
    for _ in range(130):
        resp = _Resp()
        decreased = rr.state(viewer=owner_a, swarm=room_a, request=_Req(peer="10.5.5.5"), response=resp)
        statuses.append((resp.status_code, decreased.get("error_code")))
    assert statuses[0][0] == 200
    assert any(code == "rate_limited" for _, code in statuses), "a 130-request /state burst was never bounded"
    first_429 = next(i for i, (st, _) in enumerate(statuses) if st == 429)
    assert first_429 <= _auth_read_budget(env)

    # The cockpit's push transports are exempt from the HTTP read budget.
    client = _client(env)
    with client.websocket_connect(
        f"{PREFIX}/ws?viewer={owner_a}&swarm={room_a}", headers={"origin": "http://localhost:8787"}
    ) as ws:
        assert ws.receive_json().get("type") == "hello"

    sse_resp = asyncio.run(env["sse"].events(viewer=owner_a, swarm=room_a, request=_Req()))
    assert getattr(sse_resp, "status_code", 200) == 200
    assert "text/event-stream" in str(getattr(sse_resp, "media_type", ""))


def _auth_read_budget(env: dict[str, Any]) -> int:
    return int(env["auth"].READ_PER_MINUTE)
