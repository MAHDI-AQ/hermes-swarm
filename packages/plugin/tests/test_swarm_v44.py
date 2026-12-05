"""4.4.0: names instead of taxonomies, channels, and a wake ledger.

Three things the board needed to be readable and honest: a lane has a *name*
(the host's "leaf" is a rank), a post can belong to a topic, and a wake that was
ignored shows up again as a repeat rather than disappearing.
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


# ── 1. names, not taxonomies ───────────────────────────────────────────────


def test_a_child_with_a_generic_host_role_is_named_from_its_goal(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)

    init._on_subagent_start(
        parent_session_id="p1",
        parent_turn_id="t",
        child_session_id="sess-deepread",
        child_subagent_id="sa-0",
        child_role="leaf",
        child_goal="Deep-read the MCP server and map it",
    )

    st = json.loads(tools.hive_status({}, session_id="p1"))
    names = [m["name"] for m in st["members"]] if "members" in st else []
    labels = [m.get("name") for m in (st.get("roster") or [])]
    assert any(n.startswith("deep-read") for n in (names or labels))
    # the rank is still the rank
    node = next(m for m in (st.get("roster") or []) if str(m.get("name", "")).startswith("deep-read"))
    assert node["role_kind"] == "leaf"  # the host said 'leaf': that was the rank, all along


def test_two_children_with_the_same_goal_get_distinct_names(tmp_path, monkeypatch):
    tools, init = _wire(tmp_path, monkeypatch)
    _spawn(init, "p2", "sess-a", "leaf", "verify the lane")
    _spawn(init, "p2", "sess-b", "leaf", "verify the lane")

    roster = json.loads(tools.hive_status({}, session_id="p2")).get("roster") or []
    names = sorted(m["name"] for m in roster)
    assert names == ["verify-lane", "verify-lane-2"]


def test_rename_changes_the_name_and_not_the_rank(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)

    out = json.loads(tools.hive_rename({"member": "backend", "new_name": "api-cast"}, session_id=coord))

    assert out["ok"] is True and out["name"] == "api-cast" and out["was"] == "backend"
    roster = json.loads(tools.hive_status({}, session_id=parent))["roster"]
    row = next(m for m in roster if m["child_session"] == worker)
    assert row["role_kind"] == "leaf" and row["name"] == "api-cast"


def test_a_worker_cannot_rename_itself(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    out = json.loads(tools.hive_rename({"member": "backend", "new_name": "boss"}, session_id=worker))
    assert out["ok"] is False


# ── 2. channels ────────────────────────────────────────────────────────────


def test_a_post_carries_a_channel_and_reads_filter_by_it(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    json.loads(tools.hive_post({"kind": "finding", "subject": "schema", "body": "db note", "channel": "db"}, session_id=coord))
    json.loads(tools.hive_post({"kind": "finding", "subject": "css", "body": "ui note", "channel": "ui"}, session_id=coord))

    everything = json.loads(tools.hive_read({}, session_id=worker))
    assert [m["subject"] for m in everything["messages"]] == ["schema", "css"]
    assert everything["messages"][0]["channel"] == "db"

    only_db = json.loads(tools.hive_read({"channel": "db"}, session_id=worker))
    assert [m["subject"] for m in only_db["messages"]] == ["schema"]

    inbox_db = json.loads(tools.hive_inbox({"channel": "db"}, session_id=worker))
    assert [m["subject"] for m in inbox_db["messages"]] == ["schema"]


def test_a_bad_channel_name_lands_in_main_instead_of_failing(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    out = json.loads(
        tools.hive_post({"kind": "finding", "subject": "x", "body": "y", "channel": "Not A Channel!"}, session_id=coord)
    )
    assert out["ok"] is True
    assert json.loads(tools.hive_read({}, session_id=worker))["messages"][0]["channel"] == "main"


def test_a_planned_lane_carries_its_subscription_to_the_child(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    reg = json.loads(
        tools.hive_register({"role": "worker", "name": "db-lane", "goal": "own db", "channels": ["db"]}, session_id=coord)
    )
    assert reg["channels"] == "db"

    _spawn(init, coord, "sess-db", "db-lane", "own db", "sa-db")
    roster = json.loads(tools.hive_status({}, session_id=parent))["roster"]
    row = next(m for m in roster if m["child_session"] == "sess-db")
    assert row["channels"] == "db"


# ── 3. the wake ledger: at-least-once ──────────────────────────────────────


def test_a_wake_that_was_ignored_repeats_as_a_repeat(tmp_path, monkeypatch):
    tools, init, parent, coord, worker = _wave(tmp_path, monkeypatch)
    json.loads(
        tools.hive_post({"kind": "need_decision", "subject": "ship?", "body": "blocked on you", "to": "coordinator"}, session_id=worker)
    )

    first = init._on_pre_llm_call(session_id=coord)
    assert first is not None and "still unread" not in first["context"]

    init._REARM.clear()
    second = init._on_pre_llm_call(session_id=coord)
    assert "still unread (wake 2)" in second["context"]

    # reading it is the acknowledgement: the line goes away
    json.loads(tools.hive_inbox({}, session_id=coord))
    init._REARM.clear()
    assert init._on_pre_llm_call(session_id=coord) is None
