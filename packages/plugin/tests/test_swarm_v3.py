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
    """The v4 shape: the PRIMARY spawns one coordinator, which spawns the workers.

    The coordinator's children are the workers (depth 2); the primary is silent
    and is reached only by the coordinator.
    """
    tools, init = _wire(tmp_path, monkeypatch)
    parent, coord = "sess-primary-v3", "sess-coord-v3"
    backend, tester = "sess-backend-v3", "sess-tester-v3"
    assert init._ensure_room(parent) is True
    assert json.loads(
        tools.hive_register(
            {"role": "coordinator", "name": "lead", "goal": "plan and close the wave"},
            session_id=parent,
        )
    )["ok"] is True
    _spawn(init, parent, coord, "lead")
    for lane, session, goal in (
        ("backend", backend, "build the endpoint"),
        ("tester", tester, "prove it works"),
    ):
        assert json.loads(
            tools.hive_register(
                {"role": "worker", "name": lane, "goal": goal}, session_id=coord
            )
        )["ok"] is True
        _spawn(init, coord, session, lane)
    return tools, init, parent, coord, backend, tester


# ── lineage: the coordinator owns the workers ────────────────────────────────


def test_roster_records_who_spawned_each_member(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)
    members = json.loads(tools.hive_members({}, session_id=parent))["members"]
    by_session = {m["session"]: m for m in members}
    # the coordinator is the primary's only child
    assert by_session[coord]["parent"] == parent
    assert by_session[coord]["depth"] == 1
    assert by_session[coord]["role_kind"] == "coordinator"
    # the workers are the coordinator's children, one rank down
    for sid in (backend, tester):
        assert by_session[sid]["parent"] == coord, sid
        assert by_session[sid]["depth"] == 2
        assert by_session[sid]["state"] == "active"
        assert by_session[sid]["subagent_id"]  # the host supplied one at start
        assert by_session[sid]["role_kind"] == "leaf"
    # the primary is the room's parent, never a roster row
    assert parent not in by_session
    # the tree names who owns the wave; it never names a model
    assert json.loads(tools.hive_status({}, session_id=parent))["tree"]["wave_owner"] == "coordinator"


def test_coordinator_is_elected_among_the_primarys_children(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)
    tree = json.loads(tools.hive_status({}, session_id=parent))["tree"]
    assert tree["coordinator"]["session"] == coord
    assert {p["session"] for p in tree["peers"]} == {coord}
    assert tree["specialists"] == []
    assert {w["session"] for w in tree["leaves"]} == {backend, tester}
    assert tree["primary"]["children"] == 1 and tree["primary"]["coordinator"] == coord
    # the election is a fact of the room, not of who is talking
    status = json.loads(tools.hive_status({}, session_id=backend))
    assert status["viewer"]["role"] == "leaf"
    assert status["tree"]["coordinator"]["session"] == coord
    # the primary's session is never a member candidate
    assert json.loads(tools.hive_status({}, session_id=parent))["viewer"]["is_primary"] is True


# ── worker addressing: siblings by name, up to the coordinator ──────────────


def test_workers_address_each_other_and_the_coordinator(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)

    # worker → worker, by name
    first = json.loads(
        tools.hive_post(
            {"kind": "finding", "subject": "route", "body": "POST /x is live", "to": "tester"},
            session_id=backend,
        )
    )
    assert first["ok"] is True and first["to"] == tester and first["to_label"] == "tester"
    # worker → worker, the other way
    second = json.loads(
        tools.hive_post(
            {"kind": "finding", "subject": "fixture", "body": "seed added", "to": "backend"},
            session_id=tester,
        )
    )
    assert second["ok"] is True and second["to"] == backend

    assert [m["subject"] for m in json.loads(tools.hive_inbox({}, session_id=tester))["messages"]] == ["route"]
    assert [m["subject"] for m in json.loads(tools.hive_inbox({}, session_id=backend))["messages"]] == ["fixture"]
    # neither worker sees the other's direct mail twice
    assert json.loads(tools.hive_inbox({}, session_id=backend))["count"] == 0

    # worker → coordinator, by name and by alias
    to_coord = json.loads(
        tools.hive_post(
            {"kind": "need_decision", "subject": "ship?", "body": "yes/no", "to": "lead"},
            session_id=backend,
        )
    )
    assert to_coord["to"] == coord
    alias = json.loads(
        tools.hive_post(
            {"kind": "progress", "subject": "half", "body": "1 of 2", "to": "coordinator"},
            session_id=tester,
        )
    )
    assert alias["to"] == coord and alias["to_label"] == "coordinator"

    # worker → primary is refused: the chat is not a worker's to address
    up = json.loads(
        tools.hive_post(
            {"kind": "task_done", "subject": "backend done", "body": "endpoint landed", "to": "primary"},
            session_id=backend,
        )
    )
    assert up["ok"] is False and "coordinator" in up["error"]
    assert json.loads(tools.hive_inbox({}, session_id=parent))["count"] == 0

    # the coordinator is the one that reports up
    closed = json.loads(
        tools.hive_post(
            {"kind": "task_done", "subject": "wave closed", "body": "both lanes landed", "to": "primary"},
            session_id=coord,
        )
    )
    assert closed["to"] == parent and closed["to_label"] == "primary"
    box = json.loads(tools.hive_inbox({}, session_id=parent))
    assert [m["subject"] for m in box["messages"]] == ["wave closed"]

    # the coordinator's 'all' is a real broadcast: the chat and every worker
    every = json.loads(
        tools.hive_post({"kind": "directive", "body": "stand by", "to": "all"}, session_id=coord)
    )
    assert every["to"] is None and every["to_label"] == "all"
    for sid in (parent, backend, tester):
        assert json.loads(tools.hive_inbox({}, session_id=sid))["count"] >= 1


def test_a_worker_cannot_address_the_primary_or_spawn(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)
    worker = tester

    # by alias, by raw session id: neither reaches the chat
    for target in ("primary", "parent", parent):
        refused = json.loads(
            tools.hive_post({"kind": "need_decision", "body": "decide", "to": target}, session_id=worker)
        )
        assert refused["ok"] is False, target
        assert "worker does not address the primary" in refused["error"]
        assert "coordinator" in refused["error"]
    assert json.loads(tools.hive_inbox({}, session_id=parent))["count"] == 0

    # a broadcast is fenced too: coordinator + siblings only
    fenced = json.loads(
        tools.hive_post({"kind": "directive", "body": "do this"}, session_id=worker)
    )
    assert fenced["ok"] is True and parent not in fenced["to_sessions"]
    assert set(fenced["to_sessions"]) == {coord, backend}

    # and a worker is the bottom rank: it registers nobody
    refused = json.loads(
        tools.hive_register({"role": "worker", "goal": "nested"}, session_id=worker)
    )
    assert refused["ok"] is False and "delegation depth is 2" in refused["error"]


# ── lifecycle: active → idle → sleeping → retired ──────────────────────────


def test_lifecycle_moves_active_idle_sleeping_retired(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)
    bus = _load("bus")
    assert _state(tmp_path, backend) == "active"

    # a completion notice makes it idle, not gone: the row and slot stay
    assert json.loads(
        tools.hive_post(
            {"kind": "task_done", "subject": "done", "body": "endpoint landed", "to": "coordinator"},
            session_id=backend,
        )
    )["ok"] is True
    assert _state(tmp_path, backend) == "idle"
    members = {m["session"]: m for m in json.loads(tools.hive_members({}, session_id=parent))["members"]}
    assert members[backend]["state"] == "idle" and members[backend]["wakeable"] is True
    # an idle member can still post (a wake-up writes nothing yet)
    assert json.loads(
        tools.hive_post({"kind": "ack", "body": "still here"}, session_id=backend)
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
    # only the idle member naps: the coordinator and the other worker are still
    # executing, and declaring them asleep is how the same lane runs twice
    counts = json.loads(tools.hive_members({}, session_id=parent))["counts"]
    assert counts["sleeping"] == 1 and counts["active"] == 2

    # explicit retirement is the only way out for good
    out = json.loads(tools.hive_retire({"member": "backend", "reason": "lane dropped"}, session_id=parent))
    assert out["ok"] is True and out["state"] == "retired"
    assert _state(tmp_path, backend) == "retired"
    # the row is kept, only its state changed — the history stays readable
    kept = {
        m["session"]: m for m in json.loads(tools.hive_members({}, session_id=parent))["members"]
    }
    assert kept[backend]["state"] == "retired" and kept[backend]["wakeable"] is False
    assert json.loads(tools.hive_members({}, session_id=parent))["counts"]["retired"] == 1
    # a failed session keeps its slot for the grace window (it can be woken)
    init._on_subagent_stop(
        parent_session_id=coord, child_session_id=tester, child_status="failed"
    )
    assert _state(tmp_path, tester) == "idle"
    assert json.loads(tools.hive_members({}, session_id=parent))["counts"]["retired"] == 1


# ── wake: the exact call, and the reasons it cannot ────────────────────────


def test_wake_returns_the_exact_continue_call(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)
    tools.hive_post(
        {"kind": "task_done", "subject": "done", "body": "shipped", "to": "coordinator"},
        session_id=backend,
    )
    out = json.loads(
        tools.hive_wake({"member": "backend", "message": "one more file"}, session_id=coord)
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
    assert out["state"] == "active"
    assert "Nothing was resumed here" in out["note"]
    # waking puts it back to work: the roster agrees with the call handed over
    assert _state(tmp_path, backend) == "active"


def test_wake_refuses_retired_primary_and_missing_subagent_id(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)
    # no subagent id on record: the host hook supplied none for this one
    bare = "sess-bare-v3"
    init._on_subagent_start(
        parent_session_id=parent, parent_turn_id="t", child_session_id=bare,
        child_subagent_id=None, child_role="docs", child_goal="write it",
    )
    refused = json.loads(tools.hive_wake({"member": "docs"}, session_id=parent))
    assert refused["ok"] is False and "no subagent id" in refused["error"]

    assert json.loads(
        tools.hive_retire({"member": "tester"}, session_id=parent)
    )["ok"] is True
    gone = json.loads(tools.hive_wake({"member": "tester"}, session_id=parent))
    assert gone["ok"] is False and "retired" in gone["error"]

    prim = json.loads(tools.hive_wake({"member": "primary"}, session_id=parent))
    assert prim["ok"] is False and "parent session" in prim["error"]
    assert json.loads(tools.hive_retire({"member": "primary"}, session_id=parent))["ok"] is False


# ── budget: visible, arithmetic adds up, pending counts ────────────────────


def test_budget_numbers_add_up(tmp_path, monkeypatch):
    tools, init, parent, coord, backend, tester = _wave(tmp_path, monkeypatch)
    bud = json.loads(tools.hive_status({}, session_id=parent))["budget"]
    assert bud["children_max"] == 6  # 1 coordinator + 5 workers
    assert bud["active"] == 3 and bud["free"] == 3
    assert bud["active"] + bud["pending"] + bud["free"] == bud["children_max"]
    assert bud["leaves"] == 2  # the two workers

    # a planned-but-unspawned lane spends budget before it spends a child
    planned = json.loads(
        tools.hive_register({"role": "worker", "name": "grep", "goal": "search"}, session_id=coord)
    )
    assert planned["ok"] is True
    bud = json.loads(tools.hive_status({}, session_id=parent))["budget"]
    assert bud["pending"] == 1 and bud["free"] == bud["children_max"] - 3 - bud["pending"]

    # once it lands, the same slot is live
    _spawn(init, coord, "sess-grep-budget", "grep")
    bud = json.loads(tools.hive_status({}, session_id=parent))["budget"]
    assert bud["active"] == 4 and bud["pending"] == 0 and bud["free"] == 2
    assert bud["active"] + bud["pending"] + bud["free"] == bud["children_max"]

    # two more workers reach the ceiling exactly
    for lane in ("docs", "infra"):
        assert json.loads(
            tools.hive_register({"role": "worker", "name": lane, "goal": lane}, session_id=coord)
        )["ok"] is True
        _spawn(init, coord, f"sess-{lane}-v3", lane)
    bud = json.loads(tools.hive_status({}, session_id=parent))["budget"]
    assert bud["active"] == 6 and bud["free"] == 0

    # retiring frees the slot back
    assert json.loads(tools.hive_retire({"member": "tester"}, session_id=coord))["ok"] is True
    bud = json.loads(tools.hive_status({}, session_id=parent))["budget"]
    assert bud["active"] == 5 and bud["free"] == 1 and bud["retired"] == 1
    members_budget = json.loads(tools.hive_members({}, session_id=parent))["budget"]
    assert members_budget == bud
