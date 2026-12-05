"""4.2.0: the stop primitive.

The Antigravity console kills workers because it owns their processes. Here the
host owns them, and Hermes exposes the one call that interrupts a child —
``delegate_task(action="stop", subagent_id=...)``. ``hive_kill`` returns that
call instead of pretending to be a process supervisor, and the tests below pin
the four things that must be true: rank, reversibility, the primary's exception,
and that a stopped lane is not a dead one.
"""

from __future__ import annotations

import json

from _kit import load as _load


def _wire(tmp_path, monkeypatch):
    tools = _load("tools")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "t.db"))
    init = _load("__init__")
    init._REARM.clear()
    return tools, init


def _spawn(init, parent: str, child: str, role: str, goal: str = "work", subagent: str = "sa"):
    init._on_subagent_start(
        parent_session_id=parent,
        parent_turn_id=f"{parent}:t",
        child_session_id=child,
        child_subagent_id=f"{subagent}-{child[-4:]}",
        child_role=role,
        child_goal=goal,
    )


def _wave(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    parent, coord, worker = "sess-parent", "sess-coord", "sess-worker"
    _spawn(init, parent, coord, "coordinator", "own the wave", "sa-c")
    _spawn(init, coord, worker, "backend", "one lane", "sa-w")
    return tools, init, parent, coord, worker


def test_the_coordinator_stops_a_worker_by_handing_back_the_stop_call(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)

    out = json.loads(tools.hive_kill({"member": "backend", "reason": "loop"}, session_id=coord))

    assert out["ok"] is True
    assert out["member"] == worker
    assert out["call"]["name"] == "delegate_task"
    assert out["call"]["arguments"]["action"] == "stop"
    assert out["call"]["arguments"]["subagent_id"] == out["subagent_id"]
    assert out["call"]["arguments"]["subagent_id"].endswith("ker")
    assert out["instruction"].startswith("delegate_task(action='stop'")
    # honest about what it did not do
    assert "Nothing was stopped here" in out["note"]
    assert "retire" in out["note"]  # the escape hatch is named, not implied

    # the request is on the board, and the roster is untouched: stopping is reversible
    board = json.loads(tools.hive_read({}, session_id=coord))
    assert board["messages"][0]["subject"] == "stop requested: backend"
    st = json.loads(tools.hive_status({}, session_id=parent))
    assert st["budget"]["active"] == 2


def test_a_stopped_lane_stays_wakeable(tmp_path, monkeypatch):
    """stop is reversible: the host lands it idle, so wake still has a subagent id.

    ``hive_kill`` only *asks* the host to stop, so the roster stays `active`
    until ``subagent_stop`` fires — and while it is active, ``hive_wake`` steers
    instead of resuming. This test is the moment after the host has landed it.
    """
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    json.loads(tools.hive_kill({"member": "backend"}, session_id=coord))
    bus = _load("bus")
    conn = bus.connect(str(tmp_path / "t.db"))
    try:
        bus.set_state(conn, "sess-parent", worker, bus.STATE_IDLE, status="idle")
    finally:
        conn.close()

    woken = json.loads(tools.hive_wake({"member": "backend", "message": "back on it"}, session_id=coord))
    assert woken["ok"] is True
    assert woken["call"]["arguments"]["action"] == "continue"


def test_a_worker_cannot_stop_anyone(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)

    out = json.loads(tools.hive_kill({"member": "coordinator"}, session_id=worker))

    assert out["ok"] is False
    assert "a worker cannot stop anyone" in out["error"]
    assert "call" not in out


def test_the_primary_is_not_a_child_and_cannot_be_stopped(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)

    out = json.loads(tools.hive_kill({"member": parent}, session_id=coord))

    assert out["ok"] is False
    assert "not a child" in out["error"] and "stopped" in out["error"]


def test_the_primary_may_stop_its_coordinator(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)

    out = json.loads(tools.hive_kill({"member": "coordinator"}, session_id=parent))

    assert out["ok"] is True
    assert out["call"]["arguments"]["action"] == "stop"


def test_a_retired_member_has_nothing_to_stop(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    assert json.loads(tools.hive_retire({"member": "backend"}, session_id=coord))["ok"] is True

    out = json.loads(tools.hive_kill({"member": "backend"}, session_id=coord))

    assert out["ok"] is False and "already retired" in out["error"]
