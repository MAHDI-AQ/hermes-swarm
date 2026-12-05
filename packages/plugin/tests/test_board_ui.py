"""The board UI contract: /canvas serves the real page, /state matches the
documented API, /events streams a state signal.

Run from the repo root:
  uv run --no-project --with pytest python -m pytest packages/plugin/tests -q
"""

from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.request

import pytest

from _kit import load as _load


@pytest.fixture()
def room(tmp_path, monkeypatch):
    """A throwaway bus with one room, two members, posts, a claim and a note."""
    tools = _load("tools")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "t.db"))
    bus = _load("bus")
    conn = bus.connect(str(tmp_path / "t.db"))
    try:
        parent = "sess-parent-board"
        swarm = bus.ensure_swarm(conn, parent, "t")
        bus.register_child(conn, swarm, "sess-child-board-aaaa1111", "sa", "agent-java", "fix")
        bus.post(
            conn,
            swarm,
            "agent-java aaaa1111",
            "agent-java",
            "finding",
            "Collation cast needed",
            "The zone DB is utf8mb3.",
            None,
            sender_session="sess-child-board-aaaa1111",
        )
        bus.post(
            conn,
            swarm,
            "parent",
            "parent",
            "directive",
            "Re-run the gate",
            "After the cast.",
            "sess-child-board-aaaa1111",
            sender_session=parent,
        )
        bus.claim(conn, swarm, "Handler.java", "agent-java aaaa1111", ttl=600)
        bus.note_set(conn, swarm, "route", "cast then re-run", parent)
    finally:
        conn.close()
    return {"db": str(tmp_path / "t.db"), "parent": "sess-parent-board", "swarm": "sess-parent-board"}


@pytest.fixture()
def server(room):
    board = _load("board_server")
    started = board.start()
    assert started["ok"] is True
    try:
        yield board, started
    finally:
        board.stop()


def _token() -> str:
    """The running server's per-start token (the fixture starts it in-process)."""
    return str(_load("board_server").info().get("token") or "")


def _get(port: int, path: str, headers: dict | None = None, token: str | None = None):
    """One authenticated GET; ``token=None`` means "the running server's"."""
    key = _token() if token is None else token
    sep = "&" if "?" in path else "?"
    url = f"http://127.0.0.1:{port}{path}"
    if key:
        url += f"{sep}k={key}"
    req = urllib.request.Request(url, headers=headers or {})  # noqa: S310 — loopback only
    with urllib.request.urlopen(req, timeout=6) as resp:
        return resp.status, resp.headers, resp.read().decode("utf-8")


# ── /canvas ──────────────────────────────────────────────────────────────────


def test_canvas_serves_the_real_board_page(server):
    board, started = server
    status, headers, html = _get(started["port"], "/canvas")

    assert status == 200
    assert "text/html" in headers.get("Content-Type", "")
    assert headers.get("Cache-Control") == "no-store"

    # the page the desktop frame mounts, not a placeholder
    assert 'data-board="swarm"' in html
    assert 'id="feed"' in html and 'id="rail"' in html and 'id="hdr"' in html
    assert "TODO(board)" not in html
    # it reads the two same-origin routes the spec allows, and nothing else
    assert "/state" in html and "/events" in html
    assert "prefers-reduced-motion" in html          # reduced motion is honoured
    assert "var(--foreground" in html                # host CSS vars, not hardcoded chrome
    assert "color-mix(in srgb" in html
    assert "newdiv" in html                # the single New divider
    assert '"#"' in html or "#'" in html   # #seq jump parsing is present

    # served from the repo copy, not an inlined stub
    assert board.board_html_path().name == "index.html"
    assert board.board_html_path().parent.name == "board"


def test_canvas_sends_no_store_and_survives_head(server):
    _, started = server
    conn = http.client.HTTPConnection("127.0.0.1", started["port"], timeout=5)
    try:
        conn.request("HEAD", f"/canvas?k={_token()}")
        resp = conn.getresponse()
        assert resp.status == 200
        assert resp.getheader("Cache-Control") == "no-store"
        assert resp.read() == b""
    finally:
        conn.close()


# ── /state contract ──────────────────────────────────────────────────────────


DOC_STATE = {"ok", "v", "generated_at", "swarm", "viewer", "status", "counts",
             "members", "messages", "claims", "notes", "pending", "slots",
             "unread", "head_seq"}
DOC_SWARM = {"id", "short", "parent", "parent_short"}
DOC_VIEWER = {"session", "child", "role", "is_primary", "is_coordinator", "unread", "last_read"}
DOC_STATUS = {"members_active", "members_total", "members_pending", "head_seq", "message_count"}
DOC_COUNTS = {"messages", "members", "active", "pending", "claims", "notes"}
DOC_MEMBER = {"session", "child", "role", "status", "status_raw", "state", "parent_session",
              "goal", "unread", "last_read", "last_seen_s", "last_seen_ts", "started_ts",
              "stopped_ts", "summary"}
DOC_MESSAGE = {"seq", "sender", "sender_session", "sender_role", "kind", "subject",
               "body", "to", "ts"}
DOC_CLAIM = {"item", "holder", "expires_in"}
DOC_NOTE = {"key", "preview", "updated_by", "ts"}


def test_state_keys_match_the_documented_contract(server):
    _, started = server
    status, headers, body = _get(started["port"], "/state")
    assert status == 200 and "application/json" in headers.get("Content-Type", "")
    payload = json.loads(body)

    assert DOC_STATE <= set(payload)
    assert DOC_SWARM <= set(payload["swarm"])
    assert DOC_VIEWER <= set(payload["viewer"])
    assert DOC_STATUS <= set(payload["status"])
    assert DOC_COUNTS <= set(payload["counts"])
    assert payload["counts"]["messages"] == payload["status"]["message_count"]
    assert payload["viewer"]["session"] == "sess-parent-board"
    assert payload["viewer"]["is_primary"] is True
    assert payload["viewer"]["is_coordinator"] is False

    assert payload["members"] and DOC_MEMBER <= set(payload["members"][0])
    assert payload["members"][0]["role"] == "agent-java"
    assert len(payload["messages"]) == 2
    assert DOC_MESSAGE <= set(payload["messages"][0])
    assert [m["seq"] for m in payload["messages"]] == sorted(m["seq"] for m in payload["messages"])
    assert payload["messages"][0]["sender_role"] == "agent-java"
    assert payload["claims"] and DOC_CLAIM <= set(payload["claims"][0])
    assert payload["notes"] and DOC_NOTE <= set(payload["notes"][0])
    assert payload["head_seq"] == payload["messages"][-1]["seq"]
    assert payload["viewer"]["unread"] == 1  # the child's finding, not the parent's own directive


def test_state_refuses_a_non_loopback_host(server):
    _, started = server
    with pytest.raises(urllib.error.HTTPError) as denied:
        _get(started["port"], "/state", headers={"Host": "evil.example"})
    assert denied.value.code == 403


def test_no_cors_grant_for_any_origin(server):
    """Loopback is reachable by any web page, so CORS never grants a read.

    ``Origin: null`` (what a sandboxed frame on another site sends) used to be
    echoed; it is not any more. The token, not the browser's origin, is the
    authorisation.
    """
    _, started = server
    status, headers, _ = _get(started["port"], "/state", headers={"Origin": "null"})
    assert status == 200
    assert headers.get("Access-Control-Allow-Origin") is None
    assert headers.get("Access-Control-Allow-Credentials") is None
    _, plain, _ = _get(started["port"], "/state", headers={"Origin": "https://evil.example"})
    assert plain.get("Access-Control-Allow-Origin") is None


def test_canvas_refuses_to_be_framed(server):
    _, started = server
    _, headers, _ = _get(started["port"], "/canvas")

    assert headers.get("X-Frame-Options") == "SAMEORIGIN"
    assert "frame-ancestors 'self'" in (headers.get("Content-Security-Policy") or "")


# ── token gate ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("path", ["/state", "/canvas", "/health", "/events"])
def test_every_route_requires_the_token(server, path):
    """A page that scans loopback finds the port and still gets nothing."""
    _, started = server
    for supplied in ("", "not-the-token"):
        with pytest.raises(urllib.error.HTTPError) as denied:
            _get(started["port"], path, token=supplied)
        assert denied.value.code == 403
        body = json.loads(denied.value.read().decode("utf-8"))
        assert body["ok"] is False and "token" in body["error"]


def test_token_is_accepted_as_a_header(server):
    _, started = server
    status, _, body = _get(
        started["port"], "/state", headers={"X-Swarm-Token": _token()}, token=""
    )
    assert status == 200
    assert json.loads(body)["ok"] is True


def test_host_header_cannot_smuggle_a_second_name(server):
    """``127.0.0.1:PORT, evil.example`` used to rsplit down to a loopback name."""
    _, started = server
    port = started["port"]
    for hostile in (
        f"127.0.0.1:{port}, evil.example",
        f"127.0.0.1:{port} evil.example",
        f"127.0.0.1:{port}:80",
        f"[::1]:{port}]evil",
        "evil.example",
    ):
        with pytest.raises(urllib.error.HTTPError) as denied:
            _get(port, "/state", headers={"Host": hostile})
        assert denied.value.code == 403


def test_health_carries_pid_port_started_at_version(server):
    _, started = server
    status, _, body = _get(started["port"], "/health")
    payload = json.loads(body)

    assert status == 200
    assert set(payload) == {"ok", "pid", "port", "started_at", "version"}
    assert payload["ok"] is True
    assert payload["port"] == started["port"]
    assert payload["pid"] == started["pid"]
    assert payload["started_at"] == started["started_at"]
    assert payload["version"] == _load("board_server").API_VERSION


def test_port_file_is_published_with_the_token_and_removed_on_stop(room):
    board = _load("board_server")
    started = board.start()
    try:
        published = json.loads(board.state_path().read_text(encoding="utf-8"))
        assert published["pid"] == started["pid"]
        assert published["port"] == started["port"]
        # 4.9.0: one copy of the token, inside the URLs a consumer forwards anyway.
        assert "token" not in published
        assert board._token_from_urls(published) == started["token"]
        assert published["started_at"] == started["started_at"]
        for key in ("canvas_url", "state_url", "events_url"):
            assert f"k={started['token']}" in published[key]
    finally:
        board.stop()
    assert not board.state_path().exists()


# ── /events ──────────────────────────────────────────────────────────────────


def _frames(resp, limit: int, timeout: float = 8.0):
    """Read SSE frames off an open response: [(event, data), …]."""
    out: list[tuple[str, dict]] = []
    event, data = None, None
    deadline = time.time() + timeout
    while len(out) < limit and time.time() < deadline:
        raw = resp.fp.readline()
        if not raw:
            break
        line = raw.decode("utf-8").rstrip("\r\n")
        if line.startswith("event:"):
            event = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data = json.loads(line.split(":", 1)[1].strip())
        elif line == "" and data is not None:
            out.append((event, data))
            event, data = None, None
    return out


def test_events_streams_a_state_frame_when_head_moves(server):
    board, started = server
    conn = http.client.HTTPConnection("127.0.0.1", started["port"], timeout=6)
    try:
        conn.request("GET", f"/events?k={_token()}")
        resp = conn.getresponse()
        assert resp.status == 200
        assert "text/event-stream" in resp.getheader("Content-Type", "")

        # `retry:` is the first thing on the wire
        assert resp.fp.readline().decode().strip() == f"retry: {board.SSE_RETRY_MS}"

        first = _frames(resp, 1)
        assert len(first) == 1 and first[0][0] == "state"
        assert first[0][1]["ok"] is True and first[0][1]["head"] == 2
        assert first[0][1]["counts"]["messages"] == 2
        assert first[0][1]["swarm"]["id"] == "sess-parent-board"

        bus = _load("bus")
        write = bus.connect(server[0]._tools._db_path())
        try:
            bus.post(write, "sess-parent-board", "agent-java aaaa1111", "agent-java",
                     "task_done", "Done", "gate green", None,
                     sender_session="sess-child-board-aaaa1111")
        finally:
            write.close()

        second = _frames(resp, 1)
        assert len(second) == 1 and second[0][0] == "state"
        assert second[0][1]["head"] > first[0][1]["head"]
        assert second[0][1]["counts"]["messages"] == 3
    finally:
        conn.close()


def test_events_head_does_not_stream_rows(server):
    """The signal carries counts, never the feed: rows are read from /state."""
    _, started = server
    conn = http.client.HTTPConnection("127.0.0.1", started["port"], timeout=6)
    try:
        conn.request("GET", f"/events?k={_token()}")
        resp = conn.getresponse()
        frame = _frames(resp, 1)[0][1]
        assert "messages" not in frame
        assert set(frame) == {"ok", "v", "generated_at", "swarm", "head", "active", "members", "counts"}
    finally:
        conn.close()


def test_events_route_is_listed_but_health_and_404_stay(server):
    _, started = server
    status, _, body = _get(started["port"], "/health")
    assert status == 200 and json.loads(body)["ok"] is True
    with pytest.raises(urllib.error.HTTPError) as missing:
        _get(started["port"], "/nope")
    assert missing.value.code == 404
    listed = json.loads(missing.value.read().decode())["error"]
    assert "/events" in listed


# ── dashboard proxy ──────────────────────────────────────────────────────────


def _dashboard_api(monkeypatch):
    """Load packages/plugin/dashboard/plugin_api.py without its HTTP host.

    The dashboard loader only requires ``fastapi.APIRouter``; this suite runs
    with pytest alone, so a two-line shim stands in when fastapi is absent.
    """
    import importlib.util
    import sys
    import types

    from _kit import PLUGIN_DIR

    if "fastapi" not in sys.modules:
        try:
            import fastapi  # noqa: F401
        except ModuleNotFoundError:
            shim = types.ModuleType("fastapi")

            class APIRouter:
                def get(self, *_args, **_kwargs):
                    return lambda fn: fn

                # the owner actions are POSTs; the stub needs the same surface
                post = put = delete = get

            shim.APIRouter = APIRouter  # type: ignore[attr-defined]
            monkeypatch.setitem(sys.modules, "fastapi", shim)

    path = PLUGIN_DIR / "dashboard" / "plugin_api.py"
    spec = importlib.util.spec_from_file_location("swarm_plugin_api_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_plugin_api_state_proxies_a_live_board_server(server, monkeypatch):
    """The desktop half's door (/state) still answers ok for a running board."""
    board, started = server
    api = _dashboard_api(monkeypatch)
    monkeypatch.setattr(api, "_data_dir", lambda: board.state_path().parent)

    payload = api.state()

    assert payload["ok"] is True
    assert payload["swarm"]["id"] == "sess-parent-board"
    assert payload["head_seq"] == 2
    assert payload["counts"]["messages"] == 2
    assert int(api._published()["port"]) == started["port"]
