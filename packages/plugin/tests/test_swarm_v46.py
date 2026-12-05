"""4.6.0: agents steer each other while they run.

A child's turn is not opaque: `pre_llm_call` fires before every LLM step, so a
`steer` posted at a running member is injected into the *same turn*, between its
tool calls. That is what steering means here — not a process interrupt, an
instruction in the context the model is about to read.

What the tests hold down: the steer is inline (not "go read your mail"), it is
acknowledged on injection so it never double-delivers, it needs exactly one
addressee, `hive_wake` turns into a steer when the target is still running, and
the worker fence still stops a worker steering the chat.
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


def _spawn(init, parent, child, role, goal, subagent="sa"):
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


def test_a_steer_is_injected_inline_and_acknowledged_on_injection(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    posted = json.loads(
        tools.hive_post(
            {"kind": "steer", "body": "stop on the collation, do the zone table first", "to": "backend"},
            session_id=coord,
        )
    )
    assert posted["ok"] is True

    line = init._on_pre_llm_call(session_id=worker)["context"]
    assert line.startswith(init.DATA_PREFIX)
    assert "STEER #1 from coordinator" in line
    assert "do the zone table first" in line
    assert "go and read" not in line.lower()

    # injecting it WAS receiving it: no second delivery
    assert init._on_pre_llm_call(session_id=worker) is None


def test_a_steer_needs_exactly_one_addressee(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)

    broadcast = json.loads(
        tools.hive_post({"kind": "steer", "body": "everyone stop"}, session_id=coord)
    )
    assert broadcast["ok"] is False and "one member" in broadcast["error"]

    to_room = json.loads(
        tools.hive_post({"kind": "steer", "body": "all stop", "to": "all"}, session_id=coord)
    )
    assert to_room["ok"] is False


def test_waking_a_running_member_steers_it_instead_of_resuming_it(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)

    out = json.loads(tools.hive_wake({"member": "backend", "message": "skip the cast"}, session_id=coord))

    assert out["ok"] is True
    assert out["delivered"] == "steer"
    assert "call" not in out  # nothing was resumed: it is mid-turn
    line = init._on_pre_llm_call(session_id=worker)["context"]
    assert "STEER" in line and "skip the cast" in line


def test_waking_an_idle_member_still_returns_the_continue_call(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    bus = _load("bus")
    conn = bus.connect(str(tmp_path / "t.db"))
    try:
        bus.set_state(conn, "sess-parent", worker, bus.STATE_IDLE, status="idle")
    finally:
        conn.close()

    out = json.loads(tools.hive_wake({"member": "backend", "message": "again"}, session_id=coord))

    assert out["ok"] is True
    assert out.get("delivered") != "steer"
    assert out["call"]["arguments"]["action"] == "continue"


def test_the_chat_can_steer_its_coordinator(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)

    posted = json.loads(
        tools.hive_post({"kind": "steer", "body": "cover the migration too", "to": "coordinator"}, session_id=parent)
    )
    assert posted["ok"] is True
    line = init._on_pre_llm_call(session_id=coord)["context"]
    assert "STEER" in line and "cover the migration too" in line


def test_a_worker_still_cannot_steer_the_chat(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    out = json.loads(
        tools.hive_post({"kind": "steer", "body": "do it my way", "to": "primary"}, session_id=worker)
    )
    assert out["ok"] is False and "does not address the primary" in out["error"]


def test_a_steer_to_a_sibling_is_allowed_between_workers(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    _spawn(init, coord, "sess-tester", "tester", "verify it", "sa-t")

    posted = json.loads(
        tools.hive_post({"kind": "steer", "body": "re-run the gate first", "to": "tester"}, session_id=worker)
    )
    assert posted["ok"] is True
    line = init._on_pre_llm_call(session_id="sess-tester")["context"]
    assert "STEER" in line and "re-run the gate" in line
