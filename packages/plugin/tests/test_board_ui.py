"""The board's contract: the page, the payload, and the fact that it has no server of its own.

The board used to be a second HTTP listener on a random loopback port with a
per-start token, a port file, a lock and an idle timer. It is not: the gateway
already speaks HTTP, already authenticated the caller and already owns the
store, so ``plugin_api`` answers ``/state`` in-process and serves the page from
its own origin. These tests hold that shape — and hold the door shut against a
daemon coming back.
"""

from __future__ import annotations

import json

import pytest

from _kit import PLUGIN_DIR
from _kit import load as _load


@pytest.fixture()
def room(tmp_path, monkeypatch):
    """A throwaway bus with one room, two members, posts, a claim and a note."""
    return _seed(tmp_path, monkeypatch)


def _seed(tmp_path, monkeypatch):
    tools = _load("tools")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "t.db"))
    bus = _load("bus")
    conn = bus.connect(str(tmp_path / "t.db"))
    try:
        parent = "sess-parent-board"
        swarm = bus.ensure_swarm(conn, parent, "t")
        bus.register_child(conn, swarm, "sess-child-board-aaaa1111", "sa", "agent-java", "fix")
        bus.post(
            conn, swarm, "agent-java aaaa1111", "agent-java", "finding",
            "Collation cast needed", "The zone DB is utf8mb3.", None,
            sender_session="sess-child-board-aaaa1111",
        )
        bus.post(
            conn, swarm, "parent", "parent", "directive", "Re-run the gate",
            "After the cast.", "sess-child-board-aaaa1111", sender_session=parent,
        )
        bus.claim(conn, swarm, "Handler.java", "sess-child-board-aaaa1111", ttl=600)
        bus.note_set(conn, swarm, "route", "cast then re-run", parent)
    finally:
        conn.close()
    return {"db": str(tmp_path / "t.db"), "parent": "sess-parent-board", "swarm": "sess-parent-board"}


def _api(tmp_path, monkeypatch, name: str = "swarm_plugin_api_board_ui"):
    import importlib.util
    import sys
    import types

    if "fastapi" not in sys.modules:
        shim = types.ModuleType("fastapi")

        class APIRouter:
            def get(self, *_a, **_k):
                return lambda fn: fn

            # the owner actions are POSTs; the stub needs the same surface
            post = put = delete = get

        shim.APIRouter = APIRouter
        sys.modules["fastapi"] = shim
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, PLUGIN_DIR / "dashboard" / "plugin_api.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    api = sys.modules[name]
    monkeypatch.setattr(api, "_data_dir", lambda: tmp_path)
    monkeypatch.setattr(api, "_bus_db", lambda: tmp_path / "t.db")
    return api


def _payload(tmp_path, viewer: str = "", swarm: str = "", owner: bool = False):
    board = _load("board_state")
    conn = _load("bus").connect(str(tmp_path / "t.db"))
    try:
        return board.payload_for(conn, swarm_ref=swarm, viewer=viewer, owner=owner)
    finally:
        conn.close()


def test_the_board_carries_steps_and_what_waits_on_the_human(tmp_path):
    """The panel cannot show a wave it was never told about.

    Steps, their gates, the open escalations and one `awaiting` count are part of
    the payload, so the band can say "1 waiting on you" without a second query and
    the panel can render a state machine instead of a message feed.
    """
    bus, board = _load("bus"), _load("board_state")
    conn = bus.connect(str(tmp_path / "t.db"))
    try:
        bus.ensure_swarm(conn, "chat-a")
        bus.set_wave(conn, "chat-a", template="review-loop", goal="ship it", acceptance="green")
        bus.register_slot(conn, "chat-a", "judge", goal="review the work")
        conn.execute("UPDATE slots SET gate=? WHERE slot_id=1", (json.dumps({"kind": "verdict"}),))
        conn.commit()
        bus.register_child(conn, "chat-a", "lane-a", "sa-1", "judge", "goal", "leaf", "chat-a")
        bus.claim_slot(conn, "chat-a", "lane-a", "judge")
        bus.escalate(conn, "chat-a", asked_by="lane-a", question="which spec wins?", step_id=1)
        payload, refused = board.payload_for(conn, viewer="chat-a")
    finally:
        conn.close()

    assert refused is False
    assert payload["wave"]["template"] == "review-loop"
    step = payload["steps"][0]
    assert (step["role"], step["gate"], step["state"]) == ("judge", "verdict", "waiting")
    assert payload["escalations"][0]["question"] == "which spec wins?"
    assert payload["awaiting"]["steps"] == 1
    assert payload["awaiting"]["escalations"] == 1
    assert payload["awaiting"]["mine"] == 1
    assert payload["awaiting"]["total"] == 2


def test_the_resolve_door_is_owner_only(tmp_path, monkeypatch):
    """The human answers an escalation from the panel; nobody else may."""
    api = _api(tmp_path, monkeypatch)
    _load("bus").connect(str(tmp_path / "t.db")).close()  # a real, empty bus
    out = api._write_room("resolve", {"viewer": "a-stranger", "id": 1, "answer": "yes"})
    assert out["ok"] is False
    assert "no swarm room" in out["error"]


# ── the page ────────────────────────────────────────────────────────────────


def test_canvas_page_is_the_real_board_page(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    html = api.canvas_html()

    assert 'data-board="swarm"' in html
    assert 'id="feed"' in html and 'id="rail"' in html and 'id="hdr"' in html
    assert "TODO(board)" not in html
    # it reads the two routes on its own origin, and derives that origin itself
    assert "location.pathname.replace" in html
    assert "'/state'" in html and "'/events'" in html
    assert "prefers-reduced-motion" in html          # reduced motion is honoured
    assert "var(--foreground" in html                # host CSS vars, not hardcoded chrome
    assert "color-mix(in srgb" in html
    assert "newdiv" in html                          # the single New divider
    assert '"#"' in html or "#'" in html             # #seq jump parsing is present


def test_canvas_page_is_served_from_the_shipped_file(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)
    shipped = PLUGIN_DIR.parent / "board" / "index.html"
    assert shipped.is_file()
    assert api.canvas_html() == shipped.read_text(encoding="utf-8")


def test_canvas_url_is_same_origin_and_needs_no_configuration(tmp_path, monkeypatch):
    api = _api(tmp_path, monkeypatch)

    class Request:  # the one attribute the handler reads
        base_url = "http://127.0.0.1:8123/api/plugins/hermes-swarm/"

    out = api.canvas(request=Request())
    assert out["ok"] is True
    assert out["url"] == "http://127.0.0.1:8123/api/plugins/hermes-swarm/canvas.html"
    assert out["state_url"].endswith("/state")
    assert out["version"] == _load("board_state").API_VERSION


# ── the payload ─────────────────────────────────────────────────────────────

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
DOC_CLAIM = {"item", "holder", "holder_label", "expires_in"}
DOC_NOTE = {"key", "preview", "updated_by", "ts"}


def test_state_keys_match_the_documented_contract(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    payload, refused = _payload(tmp_path)

    assert refused is False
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
    assert payload["claims"][0]["holder_label"] == "agent-java"
    assert payload["notes"] and DOC_NOTE <= set(payload["notes"][0])
    assert payload["head_seq"] == payload["messages"][-1]["seq"]
    assert payload["viewer"]["unread"] == 1  # the child's finding, not the parent's own directive


def test_state_is_scoped_to_the_viewer(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    child, _ = _payload(tmp_path, viewer="sess-child-board-aaaa1111")
    assert child["viewer"]["session"] == "sess-child-board-aaaa1111"
    assert child["viewer"]["role"] == "agent-java" and child["viewer"]["is_primary"] is False

    missing, refused = _payload(tmp_path, viewer="sess-no-room-at-all")
    assert missing["ok"] is False and refused is False
    assert "no swarm room" in missing["error"]


def test_naming_another_room_is_refused_without_ownership(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    # a member of the room names its own room: answered
    own, refused = _payload(tmp_path, viewer="sess-child-board-aaaa1111", swarm="sess-parent-board")
    assert refused is False and own["swarm"]["id"] == "sess-parent-board"

    # a session that takes no part in it, naming it: refused
    other, refused_other = _payload(tmp_path, viewer="sess-somebody-else", swarm="sess-parent-board")
    assert refused_other is True and other["ok"] is False


def test_the_event_frame_carries_counts_not_rows(tmp_path, monkeypatch):
    """The stream says "something changed"; rows are read from /state."""
    _seed(tmp_path, monkeypatch)
    board = _load("board_state")
    conn = _load("bus").connect(str(tmp_path / "t.db"))
    try:
        frame = board.stream_payload(conn, "sess-parent-board", 2)
    finally:
        conn.close()
    assert set(frame) == {"ok", "v", "generated_at", "swarm", "head", "active",
                          "members", "counts"}
    assert "messages" not in frame
    assert frame["head"] == 2 and frame["counts"]["messages"] == 2


def test_state_reads_and_never_writes(tmp_path, monkeypatch):
    """A board on screen must never consume the owner's mail."""
    _seed(tmp_path, monkeypatch)
    bus = _load("bus")
    conn = bus.connect(str(tmp_path / "t.db"))
    try:
        before = conn.total_changes
    finally:
        conn.close()
    _payload(tmp_path, viewer="sess-parent-board")
    conn = bus.connect(str(tmp_path / "t.db"))
    try:
        assert conn.total_changes == before
    finally:
        conn.close()


def test_the_plugin_api_serves_state_without_a_second_process(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    api = _api(tmp_path, monkeypatch)
    payload = api.state(viewer="sess-parent-board")
    assert payload["ok"] is True
    assert payload["swarm"]["id"] == "sess-parent-board"
    assert payload["head_seq"] == 2 and payload["counts"]["messages"] == 2


def test_events_degrades_to_polling_when_streaming_is_unavailable(tmp_path, monkeypatch):
    """A host without ``fastapi.responses`` gets a sentence, not a broken stream."""
    api = _api(tmp_path, monkeypatch)
    out = api.events(viewer="sess-parent-board")
    assert isinstance(out, dict) and out["ok"] is False
    assert "poll /state" in out["error"]


# ── no second listener ─────────────────────────────────────────────────────


def test_the_plugin_ships_no_http_server_of_its_own():
    """The regression guard: the board is a payload, not a daemon.

    The second loopback listener carried a token, a port file, a lockfile, an
    idle timer and a stop route; every part of that was another thing to
    secure, reap and explain, and none of it did anything the gateway does not
    already do. If a change adds one back, this fails and says why.
    """
    assert not (PLUGIN_DIR / "board_server.py").exists()
    api_source = (PLUGIN_DIR / "dashboard" / "plugin_api.py").read_text(encoding="utf-8")
    for marker in ("board_server.json", "subprocess.Popen", "token_urlsafe", "HTTPServer"):
        assert marker not in api_source, f"the board API grew a {marker!r} path again"
    tools_source = (PLUGIN_DIR / "tools.py").read_text(encoding="utf-8")
    assert "hive_board_server" not in tools_source
    schemas = _load("schemas")
    names = {getattr(schemas, n)["name"] for n in dir(schemas) if n.startswith("SWARM_")}
    assert "hive_board_server" not in names
