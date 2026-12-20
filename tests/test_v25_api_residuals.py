"""V25 API residuals: typed 404s, WS scope parity, approval disclosure, read auth.

Each case closes one residual recorded in ``docs/v25/findings/reverify-api.json``
(API-02/API-06) or one approval/read-auth finding from ``docs/v25/reviews/05``:

| id | boundary |
|---|---|
| API-06a | ``/artifact`` and ``/attachment`` answer a typed 404 for an unknown id, never HTTP 200 ``{ok:false}`` |
| API-06b | an oversized ``seq``/``after`` is a 400 ``invalid_query_parameter``, not a 500-in-a-200 |
| API-06c | a malformed viewer is a 400 ``invalid_viewer`` exactly as the status table says |
| API-02w | a WebSocket asked for an unknown/foreign ``scope_id`` gets a typed 404 frame and closes, never the root board |
| F5 | a pending Tier-3 approval carries ``args_json`` + a readable, secret-scrubbed preview |
| F6 | reads do not accept a viewer token from the query string, and a claimed session header is not host identity |
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from _kit import load as _kit_load

PREFIX = "/api/plugins/hermes-swarm"
_LEAK_MARKERS = ("Traceback", "sqlite3.", "SELECT ", "INSERT ", "OperationalError", "C:\\Users\\")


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
        peer: str = "127.0.0.1",
    ) -> None:
        self.headers = dict(headers or {})
        self.query_params = dict(query or {})
        self._body = dict(body or {})
        self.client = SimpleNamespace(host=peer)
        state = SimpleNamespace()
        if session_id:
            state.session_id = session_id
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


def _client(env: dict[str, Any]):
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    app = FastAPI()
    app.include_router(env["plugin_api"].router, prefix=PREFIX)
    return TestClient(_GatewaySeam(app), raise_server_exceptions=False)


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """One bus DB with room A (root + sub) and room B, plus one pending Tier-3 approval."""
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
    attachments = _kit_load("dashboard.attachments")

    ctx = _DummyCtx()
    init.register(ctx)
    auth._rate_reset()

    tag = uuid.uuid4().hex[:8]
    owner_a, owner_b = f"sess_owner_a_{tag}", f"sess_owner_b_{tag}"
    worker_a = f"sess_worker_a_{tag}"
    room_a, room_b = f"sw-res-a-{tag}", f"sw-res-b-{tag}"
    sub_a, sub_b = f"{room_a}:sub", f"{room_b}:sub"

    ctx.hooks["pre_llm_call"](session_id=owner_a, platform="desktop", user_message="/swarm v25 api residuals")
    opened = json.loads(tools.hive_scope({"action": "open", "scope_id": room_a, "goal": f"res {room_a}"}, session_id=owner_a))
    assert opened.get("ok") is True, opened

    _make_state_db(hh / "state.db", owner_a)

    db = bus.db_path_for_owner(owner_a)
    conn = bus.connect(db)
    approval_args = {"command": "git push origin feat/api-residuals", "files": ["packages/plugin/dashboard/auth.py"]}
    try:
        bus.scope_open(conn, root_swarm_id=room_b, owner_session=owner_b, tier="B", vision_anchor="beta room", scope_id=room_b)
        bus.scope_open(conn, root_swarm_id=room_a, parent_scope_id=room_a, owner_session=owner_a, tier="B", vision_anchor="sub", scope_id=sub_a)
        bus.scope_open(conn, root_swarm_id=room_b, parent_scope_id=room_b, owner_session=owner_b, tier="B", vision_anchor="beta sub", scope_id=sub_b)
        bus.roster_upsert(conn, room_a, worker_a, role_name="coder", role_profile="coder", parent_session=owner_a)
        bus.post_msg(conn, room_b, owner_b, "owner", "info", f"BETA-SENTINEL-{tag} must never cross")
        pending = bus.pending_action_enqueue(
            conn,
            room_a,
            actor_session=owner_a,
            tool_name="terminal",
            args_json=json.dumps(approval_args),
            args_sha256=hooks._args_sha256(approval_args),
            reason="Tier-3 git push",
        )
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
        "att": attachments,
        "plugin_api": plugin_api,
        "ctx": ctx,
        "owner_a": owner_a,
        "owner_b": owner_b,
        "worker_a": worker_a,
        "room_a": room_a,
        "room_b": room_b,
        "sub_a": sub_a,
        "sub_b": sub_b,
        "db": db,
        "sentinel": f"BETA-SENTINEL-{tag}",
        "approval_id": int(pending["id"]),
    }
    yield data
    auth._rate_reset()
    bus.close_pooled(db)
    bus.close_pooled(bus.db_path())


def _assert_typed(body: dict[str, Any], code: str, status: int) -> None:
    assert body.get("ok") is False, body
    assert body.get("error_code") == code, body
    assert body.get("http_status") == status, body
    assert isinstance(body.get("error"), str) and body["error"], body
    for marker in _LEAK_MARKERS:
        assert marker not in json.dumps(body), (marker, body)


# ── API-06a: /artifact and /attachment type their not-found failures ─────────


def test_api06_artifact_and_attachment_unknown_ids_are_typed_404(env):
    client = _client(env)
    owner_a, room_a, sentinel = env["owner_a"], env["room_a"], env["sentinel"]

    art = client.get(f"{PREFIX}/artifact", params={"viewer": owner_a, "swarm": room_a, "id": 999999})
    assert art.status_code == 404, art.text
    _assert_typed(art.json(), "not_found", 404)
    assert sentinel not in art.text

    att = client.get(
        f"{PREFIX}/attachment",
        params={"viewer": owner_a, "swarm": room_a, "sha256": "0" * 64},
    )
    assert att.status_code == 404, att.text
    _assert_typed(att.json(), "not_found", 404)

    # Bad input is a 400, not a 200 and not a 422 detail array.
    no_id = client.get(f"{PREFIX}/artifact", params={"viewer": owner_a, "swarm": room_a})
    assert no_id.status_code == 400, no_id.text
    _assert_typed(no_id.json(), "invalid_request", 400)

    bad_sha = client.get(f"{PREFIX}/attachment", params={"viewer": owner_a, "swarm": room_a, "sha256": "not-a-sha"})
    assert bad_sha.status_code == 400, bad_sha.text
    _assert_typed(bad_sha.json(), "invalid_request", 400)

    # A scope that is not in the room answers the same 404 the projectors use.
    foreign_scope = client.get(
        f"{PREFIX}/attachment",
        params={"viewer": owner_a, "swarm": room_a, "sha256": "0" * 64, "scope_id": env["sub_b"]},
    )
    assert foreign_scope.status_code == 404, foreign_scope.text
    _assert_typed(foreign_scope.json(), "scope_not_found", 404)

    # Caller-supplied path text is redacted, never echoed verbatim.
    leak = client.get(
        f"{PREFIX}/attachment",
        params={"viewer": owner_a, "swarm": room_a, "sha256": "0" * 64, "scope_id": "C:\\Users\\v25probe\\secret"},
    )
    assert leak.status_code == 404
    body = leak.json()
    assert "Users" not in body["error"] and "C:" not in body["error"], body["error"]


# ── API-06b: oversized numeric query parameters are typed 400s ──────────────


def test_api06_oversized_seq_and_after_are_400_not_500_in_a_200(env):
    client = _client(env)
    owner_a, room_a = env["owner_a"], env["room_a"]
    huge = str(10**30)

    replay = client.get(f"{PREFIX}/replay", params={"viewer": owner_a, "swarm": room_a, "seq": huge})
    assert replay.status_code == 400, replay.text
    _assert_typed(replay.json(), "invalid_query_parameter", 400)

    # A board-sized seq is still accepted (the guard is an integer bound, not a policy).
    ok = client.get(f"{PREFIX}/replay", params={"viewer": owner_a, "swarm": room_a, "seq": 1_000_000_000})
    assert ok.status_code == 200 and ok.json().get("ok") is True, ok.text

    after = client.get(
        f"{PREFIX}/transcript",
        params={"viewer": owner_a, "member": env["worker_a"], "after": huge},
    )
    assert after.status_code == 400, after.text
    _assert_typed(after.json(), "invalid_query_parameter", 400)

    before = client.get(
        f"{PREFIX}/transcript",
        params={"viewer": owner_a, "member": env["worker_a"], "before": huge},
    )
    assert before.status_code == 400, before.text
    _assert_typed(before.json(), "invalid_query_parameter", 400)


# ── API-06c: malformed viewers are 400 (table), refusals stay 403 ───────────


def test_api06_invalid_viewer_status_matches_the_table(env):
    client = _client(env)
    owner_a, owner_b, room_a = env["owner_a"], env["owner_b"], env["room_a"]

    generic = client.get(f"{PREFIX}/state", params={"viewer": "owner", "swarm": room_a})
    assert generic.status_code == 400, generic.text
    _assert_typed(generic.json(), "invalid_viewer", 400)

    long_viewer = client.get(f"{PREFIX}/state", params={"viewer": "v" * 400, "swarm": room_a})
    assert long_viewer.status_code == 400, long_viewer.text
    _assert_typed(long_viewer.json(), "invalid_viewer", 400)

    missing = client.get(f"{PREFIX}/state", params={"swarm": room_a})
    assert missing.status_code == 400, missing.text
    _assert_typed(missing.json(), "viewer_required", 400)

    # A genuine identity conflict is still a refusal (403, code maps to 403).
    foreign_stored = client.get(
        f"{PREFIX}/state", params={"viewer": owner_a, "swarm": room_a, "stored_session": owner_b}
    )
    assert foreign_stored.status_code == 403, foreign_stored.text
    body = foreign_stored.json()
    assert body.get("ok") is False and body.get("error_code") in ("forbidden", "viewer_mismatch"), body


# ── API-02 residual: the WebSocket never silently renders the root board ────


def _ws_drain_error(ws) -> dict[str, Any]:
    from starlette.websockets import WebSocketDisconnect

    frame = ws.receive_json()
    assert frame.get("type") == "error", frame
    assert frame.get("error_code") == "scope_not_found", frame
    assert frame.get("http_status") == 404, frame
    with pytest.raises(WebSocketDisconnect) as excinfo:
        ws.receive_json()
    assert excinfo.value.code == 1008, excinfo.value
    return frame


def test_api02_ws_unknown_and_foreign_scope_answers_typed_404(env):
    client = _client(env)
    owner_a, room_a = env["owner_a"], env["room_a"]
    headers = {"origin": "http://localhost:8787"}

    for scope in ("sw-does-not-exist", env["sub_b"]):
        path = f"{PREFIX}/ws?viewer={owner_a}&swarm={room_a}&scope_id={scope}"
        with client.websocket_connect(path, headers=headers) as ws:
            frame = _ws_drain_error(ws)
            assert env["sentinel"] not in json.dumps(frame)
            assert room_a not in json.dumps(frame.get("state") or {})

    # A valid sub-scope still streams that scope (positive control).
    with client.websocket_connect(
        f"{PREFIX}/ws?viewer={owner_a}&swarm={room_a}&scope_id={env['sub_a']}", headers=headers
    ) as ws:
        hello = ws.receive_json()
        assert hello.get("type") == "hello", hello
        active = hello["state"].get("active_scope") or {}
        assert active.get("scope_id") == env["sub_a"], active


def test_api02_ws_subscribe_to_unknown_scope_closes_instead_of_root_fallback(env):
    client = _client(env)
    owner_a, room_a = env["owner_a"], env["room_a"]

    with client.websocket_connect(f"{PREFIX}/ws?viewer={owner_a}&swarm={room_a}", headers={"origin": "http://localhost:8787"}) as ws:
        assert ws.receive_json().get("type") == "hello"
        ws.send_json({"type": "subscribe", "scope_id": "sw-nope"})
        _ws_drain_error(ws)


# ── F5: the approval card payload discloses the action, not just a hash ─────


def test_approval_payload_carries_args_json_and_a_readable_preview(env):
    rr, owner_a, room_a = env["rr"], env["owner_a"], env["room_a"]

    out = rr.state(viewer=owner_a, swarm=room_a, request=_Req())
    assert out.get("ok") is True, out
    rows = [a for a in (out.get("pending_approvals") or []) if int(a.get("id") or 0) == env["approval_id"]]
    assert rows, out.get("pending_approvals")
    row = rows[0]

    # The binding hash is preserved …
    assert row.get("args_sha256"), row
    # … and the human can now see what is being approved.
    assert "git push origin feat/api-residuals" in str(row.get("args_json") or ""), row
    preview = row.get("args_preview") or {}
    assert "git push origin feat/api-residuals" in str(preview.get("command") or ""), preview
    assert preview.get("branch") == "feat/api-residuals", preview
    assert any("auth.py" in f for f in (preview.get("files") or [])), preview
    assert "terminal" in str(preview.get("summary") or "") and "git push" in str(preview.get("summary") or ""), preview


def test_approval_preview_scrubs_credentials_and_home_paths(env):
    bus, owner_a, room_a = env["bus"], env["owner_a"], env["room_a"]
    conn = bus.connect(env["db"])
    args = {
        "command": "curl -H 'Authorization: Bearer sk-live-abcdefgh12345678' C:\\Users\\v25probe\\secret.txt",
        "password": "hunter2",
    }
    try:
        bus.pending_action_enqueue(
            conn,
            room_a,
            actor_session=owner_a,
            tool_name="terminal",
            args_json=json.dumps(args),
            args_sha256="a" * 64,
            reason="Tier-3 curl",
        )
        conn.commit()
    finally:
        conn.close()

    out = env["rr"].state(viewer=owner_a, swarm=room_a, request=_Req())
    blob = json.dumps([a for a in (out.get("pending_approvals") or []) if a.get("args_sha256") == "a" * 64])
    assert "sk-live-abcdefgh12345678" not in blob, blob
    assert "hunter2" not in blob, blob
    assert "v25probe" not in blob, blob
    assert "<redacted>" in blob or "<home>" in blob, blob


# ── F6: read auth — no query token, no header identity ──────────────────────


def test_reads_ignore_the_viewer_token_query_string(env, monkeypatch):
    client = _client(env)
    owner_a, room_a = env["owner_a"], env["room_a"]
    monkeypatch.setenv("HERMES_SWARM_VIEWER_TOKEN", "v25-read-token")

    # The credential in the URL is not accepted (it belongs in a header).
    via_query = client.get(
        f"{PREFIX}/state",
        params={"viewer": owner_a, "swarm": room_a, "viewer_token": "v25-read-token"},
    )
    assert via_query.status_code == 403, via_query.text
    body = via_query.json()
    assert body.get("ok") is False and body.get("error_code") in ("viewer_mismatch", "forbidden"), body

    # The same credential in the header still works.
    via_header = client.get(
        f"{PREFIX}/state",
        params={"viewer": owner_a, "swarm": room_a},
        headers={"x-swarm-viewer-token": "v25-read-token"},
    )
    assert via_header.status_code == 200 and via_header.json().get("ok") is True, via_header.text


def test_claimed_session_header_is_not_host_identity_for_reads(env):
    client = _client(env)
    owner_a, owner_b, room_b = env["owner_a"], env["owner_b"], env["room_b"]

    # A bare claimed header cannot mint an identity: with no ?viewer= the read fails closed.
    header_only = client.get(f"{PREFIX}/state", params={"swarm": room_b}, headers={"x-hermes-session-id": owner_b})
    assert header_only.status_code == 400, header_only.text
    _assert_typed(header_only.json(), "viewer_required", 400)

    # The claimed viewer binds; a contradictory forged header no longer triggers a
    # "mismatch with authenticated session" refusal (the header is not an identity).
    claimed = client.get(
        f"{PREFIX}/state",
        params={"viewer": owner_b, "swarm": room_b},
        headers={"x-hermes-session-id": owner_a, "x-session-id": owner_a},
    )
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["root_swarm"]["id"] == room_b

    # The host-attested session still outranks the claim (local cockpit read model intact).
    host_view = client.get(
        f"{PREFIX}/state",
        params={"viewer": owner_b, "swarm": room_b},
        headers={"x-test-host-session": owner_a},
    )
    assert host_view.status_code == 403, host_view.text
    assert "mismatch" in str(host_view.json().get("error") or "").lower()


def test_read_model_still_serves_the_local_cockpit(env):
    """Positive control: an unauthenticated loopback read of your own room still works."""
    client = _client(env)
    owner_a, room_a = env["owner_a"], env["room_a"]
    ok = client.get(f"{PREFIX}/state", params={"viewer": owner_a, "swarm": room_a})
    assert ok.status_code == 200 and ok.json().get("ok") is True, ok.text
    assert ok.json()["root_swarm"]["id"] == room_a

    tel = env["rr"].telemetry(viewer=owner_a, scope_id="", request=_Req())
    assert tel.get("ok") is True, tel


# ── API-06d: /events is an authenticated, typed read route ──────────────────
# The SSE handler used to take ``request: Any = None``, so FastAPI never injected
# the Request: with HERMES_SWARM_VIEWER_TOKEN set even the correct header was refused,
# a host/viewer mismatch was ignored, and refusals left as untyped 200/403 bodies.


def _first_sse_frame(client, params: dict[str, Any], headers: dict[str, str] | None = None):
    """Open /events, read only the first line (``retry:``), and close the stream."""
    with client.stream(
        "GET", f"{PREFIX}/events", params=dict(params), headers=dict(headers or {})
    ) as resp:
        ctype = str(resp.headers.get("content-type") or "")
        if resp.status_code != 200:
            return resp.status_code, ctype, b"".join(resp.iter_bytes())
        first = next(resp.iter_lines())
        return resp.status_code, ctype, first


def test_api06_events_requires_a_viewer_and_refuses_a_host_mismatch(env):
    client = _client(env)
    owner_a, owner_b, room_a, room_b = env["owner_a"], env["owner_b"], env["room_a"], env["room_b"]

    # No viewer, no host attestation: a typed 400, not a 200 that a client reads as success.
    missing = client.get(f"{PREFIX}/events", params={"swarm": room_a})
    assert missing.status_code == 400, missing.text
    _assert_typed(missing.json(), "viewer_required", 400)
    assert "text/event-stream" not in str(missing.headers.get("content-type") or "")

    # The host-attested session outranks the claim here exactly as it does on /state:
    # a mismatch is a typed 403 and must never open room A's stream.
    mismatch = client.get(
        f"{PREFIX}/events",
        params={"viewer": owner_a, "swarm": room_a},
        headers={"x-test-host-session": owner_b},
    )
    assert mismatch.status_code == 403, mismatch.text
    body = mismatch.json()
    assert body.get("ok") is False, body
    assert body.get("error_code") in ("viewer_mismatch", "forbidden"), body
    assert body.get("http_status") == 403, body
    assert "mismatch" in str(body.get("error") or "").lower(), body
    assert "text/event-stream" not in str(mismatch.headers.get("content-type") or "")
    assert env["sentinel"] not in mismatch.text

    # Room auth matches the JSON read routes: a foreign/unknown ?swarm= is 403 forbidden,
    # never a retry-only stream that silently serves the viewer's own room.
    foreign = client.get(f"{PREFIX}/events", params={"viewer": owner_a, "swarm": room_b})
    assert foreign.status_code == 403, foreign.text
    _assert_typed(foreign.json(), "forbidden", 403)

    unknown = client.get(f"{PREFIX}/events", params={"viewer": owner_a, "swarm": "sw-does-not-exist"})
    assert unknown.status_code == 403, unknown.text
    _assert_typed(unknown.json(), "forbidden", 403)

    # Positive control: the host-attested viewer needs no ?viewer= at all. This only
    # passes when FastAPI actually injects the Request into the handler.
    status, ctype, first = _first_sse_frame(client, {"swarm": room_a}, {"x-test-host-session": owner_a})
    assert status == 200, first
    assert "text/event-stream" in ctype, ctype
    assert str(first).startswith("retry:"), first


def test_api06_events_honors_the_viewer_token_header(env, monkeypatch):
    client = _client(env)
    owner_a, room_a = env["owner_a"], env["room_a"]
    token = "v25-sse-token"
    monkeypatch.setenv("HERMES_SWARM_VIEWER_TOKEN", token)

    # /state and /events must agree on the same credential.
    state_ok = client.get(
        f"{PREFIX}/state",
        params={"viewer": owner_a, "swarm": room_a},
        headers={"x-swarm-viewer-token": token},
    )
    assert state_ok.status_code == 200 and state_ok.json().get("ok") is True, state_ok.text

    status, ctype, first = _first_sse_frame(
        client, {"viewer": owner_a, "swarm": room_a}, {"x-swarm-viewer-token": token}
    )
    assert status == 200, first
    assert "text/event-stream" in ctype, ctype
    assert str(first).startswith("retry:"), first

    # A missing token and a wrong token are both typed 403s (previously both were a
    # bare 200/403 body without error_code, indistinguishable from a connection).
    for headers in ({}, {"x-swarm-viewer-token": "not-the-token"}):
        refused = client.get(
            f"{PREFIX}/events", params={"viewer": owner_a, "swarm": room_a}, headers=headers
        )
        assert refused.status_code == 403, refused.text
        body = refused.json()
        assert body.get("ok") is False, body
        assert body.get("error_code") in ("viewer_mismatch", "forbidden"), body
        assert body.get("http_status") == 403, body
        assert "text/event-stream" not in str(refused.headers.get("content-type") or "")


def _hub_subscriber_count(env) -> int:
    hub, _ = env["auth"]._event_hub(env["auth"]._board_state())
    if hub is None:
        return 0
    lock = getattr(hub, "_lock", None)
    if lock is None:
        return len(getattr(hub, "_subs", {}) or {})
    with lock:
        return len(getattr(hub, "_subs", {}) or {})


def test_api06d_closed_events_stream_releases_its_hub_subscription(env):
    """A closed ``/events`` stream must unsubscribe — the invariant behind the SSE hang.

    Two ``?viewer=`` SSE cases hung on Windows CPython 3.14 because the response
    generator never finished, so closing the stream waited on a task that never
    returned. The deterministic statement of that defect is "the hub subscription is
    still registered after the client hung up": no timeout, no platform branch, no
    deselect. Three open/close cycles prove the generator's ``finally`` runs every time.
    """
    client = _client(env)
    owner_a, room_a = env["owner_a"], env["room_a"]
    before = _hub_subscriber_count(env)

    for _ in range(3):
        status, ctype, first = _first_sse_frame(
            client,
            {"viewer": owner_a, "swarm": room_a},
            {"x-test-host-session": owner_a},
        )
        assert status == 200, first
        assert "text/event-stream" in ctype, ctype
        assert str(first).startswith("retry:"), first

    assert _hub_subscriber_count(env) == before


# ── API-06e: every approval failure is self-describing ──────────────────────


def test_api06_approval_failures_carry_http_status(env):
    client = _client(env)
    bus, owner_a, room_a, worker_a = env["bus"], env["owner_a"], env["room_a"], env["worker_a"]
    host = {"x-test-host-session": owner_a}

    self_approval = client.post(
        f"{PREFIX}/approvals/resolve",
        json={"viewer": owner_a, "swarm": room_a, "id": env["approval_id"], "action": "approve"},
        headers=host,
    )
    assert self_approval.status_code == 403, self_approval.text
    body = self_approval.json()
    assert body.get("error_code") == "self_approval", body
    assert body.get("http_status") == 403, body

    # A pending action filed by a worker is resolved once by the owner, then replay is a
    # self-describing 409 instead of an error_code with no transport status.
    conn = bus.connect(env["db"])
    try:
        pending = bus.pending_action_enqueue(
            conn,
            room_a,
            actor_session=worker_a,
            tool_name="terminal",
            args_json=json.dumps({"command": "git push origin feat/api-06"}),
            args_sha256="b" * 64,
            reason="Tier-3 git push",
        )
        conn.commit()
    finally:
        conn.close()

    payload = {"viewer": owner_a, "swarm": room_a, "id": int(pending["id"]), "action": "approve"}
    first = client.post(f"{PREFIX}/approvals/resolve", json=payload, headers=host)
    assert first.status_code == 200 and first.json().get("ok") is True, first.text

    replay = client.post(f"{PREFIX}/approvals/resolve", json=payload, headers=host)
    assert replay.status_code == 409, replay.text
    body = replay.json()
    assert body.get("error_code") == "already_resolved", body
    assert body.get("http_status") == 409, body
