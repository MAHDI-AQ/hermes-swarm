"""4.7.0 — a board read is answered for the room it names, or not at all.

The defect: ``resolve_room`` fell through to "the newest room in the profile"
whenever the viewer owned no room. A fresh chat that never started a swarm
therefore rendered somebody else's finished room — nine departed agents and
their notes — as if it were live. The same fall-through lived in the dashboard
API's ``_room_for``.

Rule under test: naming a viewer (or a swarm ref) scopes the answer to that
session. No room of its own means "no room", never the newest one. The
newest-room default survives only for a read that names no session at all
(the bare ``/canvas`` page).
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

from _kit import load as _load

PLUGIN_DIR = Path(__file__).resolve().parent.parent


def _wire(tmp_path, monkeypatch):
    tools = _load("tools")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "t.db"))
    init = _load("__init__")
    init._REARM.clear()
    return tools, init


def _spawn(init, parent: str, child: str, role: str):
    init._on_subagent_start(
        parent_session_id=parent,
        parent_turn_id=f"{parent}:t",
        child_session_id=child,
        child_subagent_id=f"sa-{child[-4:]}",
        child_role=role,
        child_goal="work",
    )


def _conn(tmp_path):
    return _load("bus").connect(str(tmp_path / "t.db"))


def _plugin_api():
    """Load the dashboard API module with a stand-in ``fastapi``."""
    if "fastapi" not in sys.modules:
        stub = types.ModuleType("fastapi")

        class APIRouter:  # only the decorator surface the module touches
            def get(self, *a, **k):
                return lambda fn: fn

            post = put = delete = get

        stub.APIRouter = APIRouter
        sys.modules["fastapi"] = stub
    key = "swarm_plugin_api_under_test"
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, PLUGIN_DIR / "dashboard" / "plugin_api.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module


# ── the board server ────────────────────────────────────────────────────────


def test_a_viewer_with_no_room_is_answered_none_not_the_newest_room(tmp_path, monkeypatch):
    """The reported bug: a fresh chat rendered a retired room as its own."""
    _, init = _wire(tmp_path, monkeypatch)
    parent = "sess-old-room-v47"
    init._ensure_room(parent)
    _spawn(init, parent, "sess-old-child-v47", "leaf")

    board = _load("board_server")
    conn = _conn(tmp_path)
    try:
        # sanity: the profile does hold a room, so the fall-through had material
        assert board.resolve_room(conn) == parent
        assert board.resolve_room(conn, viewer="sess-fresh-chat-v47") is None
    finally:
        conn.close()


def test_the_newest_room_still_serves_a_read_that_names_no_session(tmp_path, monkeypatch):
    """``/canvas`` has no session of its own; it keeps the newest-room default."""
    _, init = _wire(tmp_path, monkeypatch)
    init._ensure_room("sess-first-v47")
    newest = "sess-second-v47"
    init._ensure_room(newest)

    board = _load("board_server")
    conn = _conn(tmp_path)
    try:
        assert board.resolve_room(conn) == newest
        assert board.resolve_room(conn, viewer="") == newest
    finally:
        conn.close()


def test_a_member_and_the_primary_still_resolve_to_their_own_room(tmp_path, monkeypatch):
    """Scoping must not break the sessions that do own a room."""
    _, init = _wire(tmp_path, monkeypatch)
    parent, child = "sess-parent-v47", "sess-child-v47"
    init._ensure_room(parent)
    _spawn(init, parent, child, "leaf")

    board = _load("board_server")
    conn = _conn(tmp_path)
    try:
        assert board.resolve_room(conn, viewer=parent) == parent
        assert board.resolve_room(conn, viewer=child) == parent
        assert board.resolve_room(conn, swarm_ref=parent[-8:]) == parent
    finally:
        conn.close()


def test_an_explicit_unknown_ref_stays_none(tmp_path, monkeypatch):
    _, init = _wire(tmp_path, monkeypatch)
    init._ensure_room("sess-any-v47")
    board = _load("board_server")
    conn = _conn(tmp_path)
    try:
        assert board.resolve_room(conn, swarm_ref="8_00000000") is None
    finally:
        conn.close()


# ── the dashboard API's own room lookup ─────────────────────────────────────


def test_dashboard_room_for_does_not_fall_through_either(tmp_path, monkeypatch):
    _, init = _wire(tmp_path, monkeypatch)
    parent = "sess-dash-v47"
    init._ensure_room(parent)

    api = _plugin_api()
    conn = _conn(tmp_path)
    try:
        assert api._room_for(conn, parent) == parent
        assert api._room_for(conn, "sess-fresh-dash-v47") == ""
        # a read with no viewer is the profile overview, not a session's board
        assert api._room_for(conn, "") == parent
    finally:
        conn.close()
