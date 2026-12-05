"""4.5.0: the lane transcript — the child's own conversation, read from Hermes.

A board of messages is not a swarm you can inspect. The child's session already
exists in `state.db`; this endpoint hands back a bounded, truncated view of it.
Tests pin the three things that matter: it is read-only and scoped to the room,
it truncates tool results hard, and it never returns another room's lane.
"""

from __future__ import annotations

import json
import sqlite3

from _kit import PLUGIN_DIR
from _kit import load as _load


def _wire(tmp_path, monkeypatch):
    tools = _load("tools")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "bus.db"))
    init = _load("__init__")
    init._REARM.clear()
    return tools, init


def _spawn(init, parent, child, role, goal, subagent="sa"):
    init._on_subagent_start(
        parent_session_id=parent,
        parent_turn_id=f"{parent}:t",
        child_session_id=child,
        child_subagent_id=f"{subagent}-{child[-4:]}",
        child_role=role,
        child_goal=goal,
    )


def _dashboard_api(monkeypatch):
    import importlib.util
    import sys
    import types

    if "fastapi" not in sys.modules:
        try:
            import fastapi  # noqa: F401
        except Exception:
            shim = types.ModuleType("fastapi")

            class _Router:
                def get(self, path):
                    def deco(fn):
                        return fn

                    return deco

                # the decorator surface the module touches: reads and the owner
                # actions (say/release/retire/close)
                post = put = delete = get

            shim.APIRouter = _Router
            monkeypatch.setitem(sys.modules, "fastapi", shim)

    spec = importlib.util.spec_from_file_location(
        "swarm_plugin_api_v45", PLUGIN_DIR / "dashboard" / "plugin_api.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _state_db(path, session_id, model="m-test", rows=None):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, model TEXT)")
    con.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT,"
        " tool_name TEXT, content TEXT, tool_calls TEXT, timestamp REAL)"
    )
    con.execute("INSERT INTO sessions VALUES (?, ?)", (session_id, model))
    for i, (role, tool, content) in enumerate(
        rows or [("user", "", "CONTEXT: do the lane"), ("assistant", "", "on it")], start=1
    ):
        con.execute(
            "INSERT INTO messages VALUES (?,?,?,?,?,?,?)",
            (i, session_id, role, tool, content, None, 1000.0 + i),
        )
    con.commit()
    con.close()


def _room(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = None, None, "sess-p", "sess-c", "sess-w"
    tools, init = _wire(tmp_path, monkeypatch)
    _spawn(init, parent, coord, "coordinator", "own the wave", "sa-c")
    _spawn(init, coord, worker, "backend", "one lane", "sa-w")
    return tools, init, parent, coord, worker


def test_transcript_returns_the_lanes_messages_oldest_first(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _room(tmp_path, monkeypatch)
    state = tmp_path / "state.db"
    _state_db(state, worker, model="deepseek-v4.1-flash")
    api = _dashboard_api(monkeypatch)
    monkeypatch.setattr(api, "_bus_db", lambda: tmp_path / "bus.db")
    monkeypatch.setattr(api, "_state_db", lambda: state)

    out = api.transcript(viewer=parent, member=worker, limit=10)

    assert out["ok"] is True
    assert out["member"] == worker and out["name"] == "backend"
    assert out["model"] == "deepseek-v4.1-flash"
    assert [i["role"] for i in out["items"]] == ["user", "assistant"]
    assert out["items"][1]["text"] == "on it"
    assert out["head"] == 2


def test_transcript_truncates_a_tool_result_hard(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _room(tmp_path, monkeypatch)
    state = tmp_path / "state.db"
    _state_db(
        state,
        worker,
        rows=[
            ("tool", "read_file", "x" * 5000),
            ("assistant", "", "y" * 9000),
        ],
    )
    api = _dashboard_api(monkeypatch)
    monkeypatch.setattr(api, "_bus_db", lambda: tmp_path / "bus.db")
    monkeypatch.setattr(api, "_state_db", lambda: state)

    # 4.9.0: tool rows are opt-in — the default transcript is what the model said.
    out = api.transcript(viewer=parent, member=worker, limit=10, include_tools=True)
    first, second = out["items"]

    assert len(first["text"]) == 600 and first["truncated"] is True
    assert len(second["text"]) == 4000 and second["truncated"] is True


def test_an_assistant_turn_that_only_called_tools_names_the_tools(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _room(tmp_path, monkeypatch)
    state = tmp_path / "state.db"
    _state_db(state, worker)
    con = sqlite3.connect(state)
    con.execute(
        "INSERT INTO messages VALUES (?,?,?,?,?,?,?)",
        (99, worker, "assistant", "", "",
         json.dumps([{"function": {"name": "read_file"}}, {"function": {"name": "terminal"}}]),
         2000.0),
    )
    con.commit()
    con.close()
    api = _dashboard_api(monkeypatch)
    monkeypatch.setattr(api, "_bus_db", lambda: tmp_path / "bus.db")
    monkeypatch.setattr(api, "_state_db", lambda: state)

    out = api.transcript(viewer=parent, member=worker, limit=10)
    last = out["items"][-1]
    assert last["role"] == "assistant" and last["text"] == "read_file → terminal"


def test_transcript_refuses_a_lane_from_another_room(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _room(tmp_path, monkeypatch)
    state = tmp_path / "state.db"
    _state_db(state, "sess-someone-else")
    api = _dashboard_api(monkeypatch)
    monkeypatch.setattr(api, "_bus_db", lambda: tmp_path / "bus.db")
    monkeypatch.setattr(api, "_state_db", lambda: state)

    out = api.transcript(viewer=parent, member="sess-someone-else")

    assert out["ok"] is False and "not in this room" in out["error"]


def test_transcript_never_writes_to_the_state_db(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _room(tmp_path, monkeypatch)
    state = tmp_path / "state.db"
    _state_db(state, worker)
    api = _dashboard_api(monkeypatch)
    monkeypatch.setattr(api, "_bus_db", lambda: tmp_path / "bus.db")
    monkeypatch.setattr(api, "_state_db", lambda: state)

    before = state.stat().st_mtime_ns
    assert api.transcript(viewer=parent, member=worker)["ok"] is True
    assert state.stat().st_mtime_ns == before
