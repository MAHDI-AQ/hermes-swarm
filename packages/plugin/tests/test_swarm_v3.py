"""swarm-bus v3 contracts: peers under the primary, the leaf rank, lifecycle
(active → idle → sleeping → retired), wake/retire, and the visible 5-slot budget.

Run from the plugin package root:
  python -m pytest tests -q
"""

from __future__ import annotations

import json
import time

import pytest

from _kit import load as _load

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


def _wire(tmp_path, monkeypatch):
    """Point the plugin at a throwaway database."""
    tools = _load("tools")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "t.db"))
    init = _load("__init__")
    init._REARM.clear()
    return tools, init


def _spawn(init, parent: str, child: str, role: str, goal: str = "work", subagent: str = "sa"):
    """Register a child the way the host's subagent_start hook does."""
    init._on_subagent_start(
        parent_session_id=parent,
        parent_turn_id=f"{parent}:t",
        child_session_id=child,
        child_subagent_id=f"{subagent}-{child[-4:]}",
        child_role=role,
        child_goal=goal,
    )


def _room(tmp_path):
    return _load("bus").connect(str(tmp_path / "t.db"))


def _state(tmp_path, session: str) -> str:
    bus = _load("bus")
    conn = _room(tmp_path)
    try:
        row = conn.execute(
            "SELECT state FROM roster WHERE child_session=?", (session,)
        ).fetchone()
        return row["state"] if row else ""
    finally:
        conn.close()


def _wave(tmp_path, monkeypatch):
    """The v3 shape: the PRIMARY spawns one coordinator and two specialist peers.

    Every member's ``parent_session`` is the primary's session, so they are
    siblings; nothing here is owned by the coordinator.
    """
    tools, init = _wire(tmp_path, monkeypatch)
    parent, coord = "sess-primary-v3", "sess-coord-v3"
    backend, tester = "sess-backend-v3", "sess-tester-v3"
    assert json.loads(
        tools.swarm_register(
            {"role": "coordinator", "name": "lead", "goal": "plan and close the wave"},
            session_id=parent,
        )
    )["ok"] is True
    for lane, goal in (("backend", "build the endpoint"), ("tester", "prove it works")):
        assert json.loads(
            tools.swarm_register(
                {"role": "specialist", "name": lane, "goal": goal}, session_id=parent
            )
        )["ok"] is True
    _spawn(init, parent, coord, "lead")
    _spawn(init, parent, backend, "backend")
    _spawn(init, parent, tester, "tester")
    return tools, init, parent, coord, backend, tester


# ── lineage: every peer is a direct child of the primary ────────────────────


def test_roster_records_who_spawned_each_member(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)
    members = json.loads(tools.swarm_members({}, session_id=parent))["members"]
    by_session = {m["session"]: m for m in members}
    for sid in (coord, backend, tester):
        assert by_session[sid]["parent"] == parent, sid
        assert by_session[sid]["depth"] == 1
        assert by_session[sid]["state"] == "active"
        assert by_session[sid]["subagent_id"]  # the host supplied one at start
    # the primary is the room's parent, never a roster row
    assert parent not in by_session
    kinds = {by_session[s]["role_kind"] for s in (coord, backend, tester)}
    assert kinds == {"coordinator", "specialist"}
    assert json.loads(tools.swarm_status({}, session_id=parent))["tree"]["model"] == "peers"


def test_coordinator_is_elected_among_the_primarys_children(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)
    tree = json.loads(tools.swarm_status({}, session_id=parent))["tree"]
    assert tree["coordinator"]["session"] == coord
    assert {p["session"] for p in tree["peers"]} == {coord, backend, tester}
    assert {p["session"] for p in tree["specialists"]} == {backend, tester}
    assert tree["primary"]["children"] == 3 and tree["primary"]["coordinator"] == coord
    # the election is a fact of the room, not of who is talking
    status = json.loads(tools.swarm_status({}, session_id=backend))
    assert status["viewer"]["role"] == "specialist"
    assert status["tree"]["coordinator"]["session"] == coord
    # the primary's session is never a member candidate
    assert json.loads(tools.swarm_status({}, session_id=parent))["viewer"]["is_primary"] is True


# ── peer addressing: any direction, by name ────────────────────────────────


def test_peers_address_each_other_both_ways(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)

    # specialist → specialist, by name
    first = json.loads(
        tools.swarm_post(
            {"kind": "finding", "subject": "route", "body": "POST /x is live", "to": "tester"},
            session_id=backend,
        )
    )
    assert first["ok"] is True and first["to"] == tester and first["to_label"] == "tester"
    # specialist → specialist, the other way
    second = json.loads(
        tools.swarm_post(
            {"kind": "finding", "subject": "fixture", "body": "seed added", "to": "backend"},
            session_id=tester,
        )
    )
    assert second["ok"] is True and second["to"] == backend

    assert [m["subject"] for m in json.loads(tools.swarm_inbox({}, session_id=tester))["messages"]] == ["route"]
    assert [m["subject"] for m in json.loads(tools.swarm_inbox({}, session_id=backend))["messages"]] == ["fixture"]
    # neither peer sees the other's direct mail twice
    assert json.loads(tools.swarm_inbox({}, session_id=backend))["count"] == 0

    # specialist → coordinator, by name and by alias
    to_coord = json.loads(
        tools.swarm_post(
            {"kind": "need_decision", "subject": "ship?", "body": "yes/no", "to": "lead"},
            session_id=backend,
        )
    )
    assert to_coord["to"] == coord
    alias = json.loads(
        tools.swarm_post(
            {"kind": "progress", "subject": "half", "body": "1 of 2", "to": "coordinator"},
            session_id=tester,
        )
    )
    assert alias["to"] == coord and alias["to_label"] == "coordinator"
    # anyone → primary
    up = json.loads(
        tools.swarm_post(
            {"kind": "task_done", "subject": "backend done", "body": "endpoint landed", "to": "primary"},
            session_id=backend,
        )
    )
    assert up["to"] == parent and up["to_label"] == "primary"
    box = json.loads(tools.swarm_inbox({}, session_id=parent))
    assert [m["subject"] for m in box["messages"]] == ["backend done"]

    # to="all" is an explicit broadcast, and a peer cannot eavesdrop on direct mail
    every = json.loads(
        tools.swarm_post({"kind": "directive", "body": "stand by", "to": "all"}, session_id=coord)
    )
    assert every["to"] is None and every["to_label"] == "all"
    for sid in (parent, backend, tester):
        assert json.loads(tools.swarm_inbox({}, session_id=sid))["count"] >= 1


def test_a_leaf_cannot_address_a_sibling_specialist(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)
    leaf = "sess-leaf-v3"
    # backend (a peer) spawns its own helper: one level down, a leaf
    assert json.loads(
        tools.swarm_register(
            {"role": "leaf", "name": "helper", "goal": "grep the fixtures"}, session_id=backend
        )
    )["ok"] is True
    _spawn(init, backend, leaf, "helper")
    members = {m["session"]: m for m in json.loads(tools.swarm_members({}, session_id=parent))["members"]}
    assert members[leaf]["role_kind"] == "leaf" and members[leaf]["parent"] == backend
    assert members[leaf]["depth"] == 2

    # sideways is refused: a leaf does not assign work inside another lane
    sideways = json.loads(
        tools.swarm_post({"kind": "directive", "body": "do this", "to": "tester"}, session_id=leaf)
    )
    assert sideways["ok"] is False and "leaf" in sideways["error"]
    assert json.loads(tools.swarm_inbox({}, session_id=tester))["count"] == 0

    # up is allowed: parent, coordinator, primary
    for target, expected in (("backend", backend), ("coordinator", coord), ("primary", parent)):
        out = json.loads(
            tools.swarm_post({"kind": "finding", "body": "found it", "to": target}, session_id=leaf)
        )
        assert out["ok"] is True and out["to"] == expected, target


# ── lifecycle: active → idle → sleeping → retired ──────────────────────────


def test_lifecycle_moves_active_idle_sleeping_retired(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)
    bus = _load("bus")
    assert _state(tmp_path, backend) == "active"

    # a completion notice makes it idle, not gone: the row and slot stay
    assert json.loads(
        tools.swarm_post(
            {"kind": "task_done", "subject": "done", "body": "endpoint landed", "to": "primary"},
            session_id=backend,
        )
    )["ok"] is True
    assert _state(tmp_path, backend) == "idle"
    members = {m["session"]: m for m in json.loads(tools.swarm_members({}, session_id=parent))["members"]}
    assert members[backend]["state"] == "idle" and members[backend]["wakeable"] is True
    # an idle peer can still post (a wake-up writes nothing yet)
    assert json.loads(
        tools.swarm_post({"kind": "ack", "body": "still here"}, session_id=backend)
    )["ok"] is True

    # quiet for > SLEEP_AFTER_SECONDS and the sweep makes it sleeping
    conn = _room(tmp_path)
    try:
        swarm = bus.swarm_of_child(conn, backend, include_idle=True)
        bus.post(conn, swarm, "x", "", "finding", "drain", "done", None, sender_session=backend)
        bus.sweep_lifecycle(conn, swarm, now=time.time() + bus.SLEEP_AFTER_SECONDS + 5)
    finally:
        conn.close()
    assert _state(tmp_path, backend) == "sleeping"
    # the sweep is room-wide: every member that has been quiet that long naps
    counts = json.loads(tools.swarm_members({}, session_id=parent))["counts"]
    assert counts["sleeping"] == 3 and counts["active"] == 0

    # explicit retirement is the only way out for good
    out = json.loads(tools.swarm_retire({"member": "backend", "reason": "lane dropped"}, session_id=parent))
    assert out["ok"] is True and out["state"] == "retired"
    assert _state(tmp_path, backend) == "retired"
    # the row is kept, only its state changed — the history stays readable
    kept = {
        m["session"]: m for m in json.loads(tools.swarm_members({}, session_id=parent))["members"]
    }
    assert kept[backend]["state"] == "retired" and kept[backend]["wakeable"] is False
    assert json.loads(tools.swarm_members({}, session_id=parent))["counts"]["retired"] == 1
    # a failed session retires too, without being asked
    init._on_subagent_stop(
        parent_session_id=parent, child_session_id=tester, child_status="failed"
    )
    assert _state(tmp_path, tester) == "retired"


# ── wake: the exact call, and the reasons it cannot ────────────────────────


def test_wake_returns_the_exact_continue_call(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)
    tools.swarm_post(
        {"kind": "task_done", "subject": "done", "body": "shipped", "to": "primary"},
        session_id=backend,
    )
    out = json.loads(
        tools.swarm_wake({"member": "backend", "message": "one more file"}, session_id=parent)
    )
    assert out["ok"] is True
    assert out["subagent_id"] == "sa-3-v3" or out["subagent_id"]  # as the hook supplied it
    assert out["call"] == {
        "name": "delegate_task",
        "arguments": {
            "action": "continue",
            "subagent_id": out["subagent_id"],
            "message": "one more file",
        },
    }
    assert "action='continue'" in out["instruction"]
    assert out["state"] == "idle"
    assert "Nothing was resumed here" in out["note"]
    # waking does not change the state by itself: the host re-registers on resume
    assert _state(tmp_path, backend) == "idle"


def test_wake_refuses_retired_primary_and_missing_subagent_id(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)
    # no subagent id on record: the host hook supplied none for this one
    bare = "sess-bare-v3"
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="t", child_session_id=bare,
        child_subagent_id=None, child_role="docs", child_goal="write it",
    )
    refused = json.loads(tools.swarm_wake({"member": "docs"}, session_id=parent))
    assert refused["ok"] is False and "no subagent id" in refused["error"]

    assert json.loads(
        tools.swarm_retire({"member": "tester"}, session_id=parent)
    )["ok"] is True
    gone = json.loads(tools.swarm_wake({"member": "tester"}, session_id=parent))
    assert gone["ok"] is False and "retired" in gone["error"]

    prim = json.loads(tools.swarm_wake({"member": "primary"}, session_id=parent))
    assert prim["ok"] is False and "parent session" in prim["error"]
    assert json.loads(tools.swarm_retire({"member": "primary"}, session_id=parent))["ok"] is False


# ── budget: visible, arithmetic adds up, nothing enforced ──────────────────


def test_budget_numbers_add_up(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)
    bud = json.loads(tools.swarm_status({}, session_id=parent))["budget"]
    assert bud["children_max"] == 5
    assert bud["active"] == 3 and bud["free"] == 2
    assert bud["active"] + bud["free"] == bud["children_max"]
    assert bud["leaves"] == 0

    # a leaf spends a slot like anyone else
    leaf = "sess-leaf-budget"
    assert json.loads(
        tools.swarm_register({"role": "leaf", "name": "grep", "goal": "search"}, session_id=coord)
    )["ok"] is True
    _spawn(init, coord, leaf, "grep")
    bud = json.loads(tools.swarm_status({}, session_id=parent))["budget"]
    assert bud["active"] == 4 and bud["leaves"] == 1 and bud["free"] == 1
    assert bud["active"] + bud["free"] == 5

    # a third peer plus its leaf reach the ceiling: free is 0, and the number
    # is published rather than enforced (the plugin cannot count the host's children)
    extra = "sess-extra-v3"
    _spawn(init, parent, extra, "extra")
    bud = json.loads(tools.swarm_status({}, session_id=parent))["budget"]
    assert bud["active"] == 5 and bud["free"] == 0
    assert bud["active"] + bud["free"] == bud["children_max"]

    # retiring frees the slot back
    assert json.loads(tools.swarm_retire({"member": "tester"}, session_id=parent))["ok"] is True
    bud = json.loads(tools.swarm_status({}, session_id=parent))["budget"]
    assert bud["active"] == 4 and bud["free"] == 1 and bud["retired"] == 1
    members_budget = json.loads(tools.swarm_members({}, session_id=parent))["budget"]
    assert members_budget == bud
