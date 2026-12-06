"""5.0.0 — the features that make the board something a human can act on.

- the owner can speak into the room (``/say``), and only the owner;
- closing a wave leaves a handoff digest, so the primary summarises from one
  artifact instead of re-reading the room;
- ``hive_register`` fans out (``n``) and forks a lane (``fork_from``);
- a claim can refuse a write by somebody else (``claims_enforce``), not just
  warn about it.
"""

from __future__ import annotations

import json
import sys
import types

from _kit import PLUGIN_DIR
from _kit import load as _load


# ── helpers ─────────────────────────────────────────────────────────────────


def _wire(tmp_path, monkeypatch):
    tools = _load("tools")
    monkeypatch.setattr(tools, "_db_path", lambda: str(tmp_path / "t.db"))
    init = _load("__init__")
    init._REARM.clear()
    init._CLAIM_WARNINGS.clear()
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
    _spawn(init, "chat-a", "coord-a", "coordinator", "own the wave", "sa-c")
    _spawn(init, "coord-a", "lane-a", "backend", "one lane", "sa-a")
    _spawn(init, "coord-a", "lane-b", "tester", "other lane", "sa-b")
    return tools, init


def _j(out: str) -> dict:
    return json.loads(out)


def _api(tmp_path, monkeypatch):
    if "fastapi" not in sys.modules:
        stub = types.ModuleType("fastapi")

        class APIRouter:
            def get(self, *a, **k):
                return lambda fn: fn

            post = put = delete = get

        stub.APIRouter = APIRouter
        sys.modules["fastapi"] = stub
    key = "swarm_plugin_api_features"
    if key not in sys.modules:
        import importlib.util

        spec = importlib.util.spec_from_file_location(key, PLUGIN_DIR / "dashboard" / "plugin_api.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[key] = module
        spec.loader.exec_module(module)
    api = sys.modules[key]
    monkeypatch.setattr(api, "_bus_db", lambda: tmp_path / "t.db")
    monkeypatch.setattr(api, "_data_dir", lambda: tmp_path)
    api._SAY_SEEN.clear()
    return api


# ── the owner's door ────────────────────────────────────────────────────────


def test_the_owner_can_message_a_lane(tmp_path, monkeypatch):
    tools, _init = _wave(tmp_path, monkeypatch)
    api = _api(tmp_path, monkeypatch)

    out = api.say({"viewer": "chat-a", "to": "backend", "kind": "steer", "body": "stop the schema work"})

    assert out["ok"] is True and out["to"] == "lane-a"
    delivered = _j(tools.hive_inbox({}, session_id="lane-a"))
    assert [m["body"] for m in delivered["messages"]] == ["stop the schema work"]
    assert delivered["messages"][0]["kind"] == "steer"
    assert delivered["messages"][0]["sender"] == "primary"
    # one audit line per owner action
    audit = [json.loads(line) for line in (tmp_path / "audit.log").read_text(encoding="utf-8").splitlines()]
    assert audit[-1]["action"] == "say" and audit[-1]["to"] == "lane-a"


def test_a_member_cannot_speak_as_the_owner(tmp_path, monkeypatch):
    _tools, _init = _wave(tmp_path, monkeypatch)
    api = _api(tmp_path, monkeypatch)
    out = api.say({"viewer": "coord-a", "to": "backend", "kind": "steer", "body": "hi"})
    assert out["ok"] is False and "primary" in out["error"]


def test_say_is_bounded_and_validated(tmp_path, monkeypatch):
    _tools, _init = _wave(tmp_path, monkeypatch)
    api = _api(tmp_path, monkeypatch)
    monkeypatch.setattr(api, "SAY_PER_MINUTE", 3)

    assert api.say({"viewer": "chat-a", "to": "nobody", "body": "x"})["ok"] is False
    assert api.say({"viewer": "chat-a", "to": "backend", "kind": "nonsense", "body": "x"})["ok"] is False
    assert api.say({"viewer": "chat-a", "to": "backend", "body": ""})["ok"] is False
    assert api.say({"viewer": "chat-a", "to": "backend", "body": "x" * 2001})["ok"] is False
    for _ in range(3):
        assert api.say({"viewer": "chat-a", "to": "backend", "body": "ok"})["ok"] is True
    refused = api.say({"viewer": "chat-a", "to": "backend", "body": "one too many"})
    assert refused["ok"] is False and "slow down" in refused["error"]


def test_say_refuses_a_closed_wave(tmp_path, monkeypatch):
    tools, _init = _wave(tmp_path, monkeypatch)
    assert _j(tools.hive_close({}, session_id="chat-a"))["ok"] is True
    api = _api(tmp_path, monkeypatch)
    out = api.say({"viewer": "chat-a", "to": "backend", "body": "anyone there?"})
    assert out["ok"] is False and "closed" in out["error"]


# ── the close digest ────────────────────────────────────────────────────────


def test_close_leaves_a_handoff_digest(tmp_path, monkeypatch):
    tools, _init = _wave(tmp_path, monkeypatch)
    done = _j(tools.hive_post({"kind": "task_done", "subject": "cast fixed", "body": "suite green"}, session_id="lane-a"))
    _j(tools.hive_post({"kind": "verdict", "subject": "PASS", "body": f"of={done['message_id']}"}, session_id="coord-a"))
    _j(tools.hive_claim({"action": "claim", "item": "handler.py"}, session_id="lane-a"))

    closed = _j(tools.hive_close({}, session_id="chat-a"))

    assert closed["ok"] is True and closed["verified"] is True
    assert closed["handoff_key"] == "handoff"
    digest = closed["digest"]
    assert "backend" in digest and "task_done" in digest and "PASS" in digest
    note = _j(tools.hive_board({"action": "get", "key": "handoff"}, session_id="chat-a"))
    assert note["ok"] is True and "cast fixed" in note["value"]


def test_a_failed_verdict_travels_into_the_refusal(tmp_path, monkeypatch):
    tools, _init = _wave(tmp_path, monkeypatch)
    done = _j(tools.hive_post({"kind": "task_done", "subject": "cast fixed", "body": "suite green"}, session_id="lane-a"))
    _j(tools.hive_post({"kind": "verdict", "subject": "FAIL", "body": f"of={done['message_id']} three tests red"}, session_id="coord-a"))

    refused = _j(tools.hive_close({}, session_id="chat-a"))
    assert refused["ok"] is False and "three tests red" in refused["error"]


# ── fan-out and fork ────────────────────────────────────────────────────────


def test_register_fans_out_with_one_context_per_lane(tmp_path, monkeypatch):
    tools, _init = _wave(tmp_path, monkeypatch)
    out = _j(
        tools.hive_register(
            {"role": "worker", "name": "reader", "goal": "read the module", "n": 3},
            session_id="coord-a",
        )
    )
    assert out["ok"] is True and out["count"] == 3
    names = [c["name"] for c in out["contexts"]]
    assert names == ["reader", "reader-2", "reader-3"]
    assert len({c["delegate_context"] for c in out["contexts"]}) == 3
    slots = _j(tools.hive_members({}, session_id="coord-a"))["slots"]
    assert len([s for s in slots if s["status"] == "pending"]) == 3


def test_register_refuses_a_fan_out_the_room_cannot_hold(tmp_path, monkeypatch):
    tools, _init = _wave(tmp_path, monkeypatch)
    out = _j(tools.hive_register({"role": "worker", "goal": "x", "n": 99}, session_id="coord-a"))
    assert out["ok"] is False and "free slot" in out["error"]


def test_register_forks_another_lane(tmp_path, monkeypatch):
    tools, _init = _wave(tmp_path, monkeypatch)
    first = _j(
        tools.hive_register(
            {"role": "worker", "name": "reader", "goal": "read the module",
             "brief": "start with bus.py", "channels": "db"},
            session_id="coord-a",
        )
    )
    fork = _j(
        tools.hive_register({"role": "worker", "name": "reader-2", "fork_from": "reader"}, session_id="coord-a")
    )
    assert fork["ok"] is True
    assert fork["goal"] == first["goal"]
    row = _load("bus").connect(str(tmp_path / "t.db"))
    try:
        stored = row.execute(
            "SELECT brief, channels, goal FROM slots WHERE swarm_id=? AND role='reader-2'",
            ("chat-a",),
        ).fetchone()
    finally:
        row.close()
    assert stored["brief"] == "start with bus.py"
    assert stored["channels"] == "db"
    assert stored["goal"] == "read the module"


# ── enforced claims ─────────────────────────────────────────────────────────


def _claim_from_lane_a(tmp_path, tools):
    assert _j(tools.hive_claim({"action": "claim", "item": "handler.py", "ttl": 600}, session_id="lane-a"))["ok"]


def test_claims_enforce_refuse_blocks_another_lanes_write(tmp_path, monkeypatch):
    tools, init = _wave(tmp_path, monkeypatch)
    _claim_from_lane_a(tmp_path, tools)
    monkeypatch.setattr(_load("bus"), "CLAIM_ENFORCEMENT", "refuse")

    out = init._on_pre_tool_call(
        tool_name="write_file", args={"file_path": "handler.py"}, session_id="lane-b"
    )
    assert out and out["action"] == "block" and "backend" in out["message"]

    # the holder itself is never blocked, and the claim is per item
    assert init._on_pre_tool_call(
        tool_name="write_file", args={"file_path": "handler.py"}, session_id="lane-a"
    ) is None
    assert init._on_pre_tool_call(
        tool_name="write_file", args={"file_path": "other.py"}, session_id="lane-b"
    ) is None


def test_claims_enforce_warn_lets_the_write_through_and_tells_the_writer(tmp_path, monkeypatch):
    tools, init = _wave(tmp_path, monkeypatch)
    _claim_from_lane_a(tmp_path, tools)
    monkeypatch.setattr(_load("bus"), "CLAIM_ENFORCEMENT", "warn")

    assert init._on_pre_tool_call(
        tool_name="edit_file", args={"file_path": "handler.py"}, session_id="lane-b"
    ) is None
    notice = init._on_transform_tool_result(
        tool_name="edit_file", args={"file_path": "handler.py"},
        result="ok", session_id="lane-b", status="ok",
    )
    assert notice and "handler.py is claimed by backend" in notice
    # the warning is one shot: the next result carries no claim line
    again = init._on_transform_tool_result(
        tool_name="read_file", args={"path": "x.py"}, result="ok", session_id="lane-b", status="ok",
    )
    assert again is None


def test_claims_enforce_off_leaves_the_board_advisory(tmp_path, monkeypatch):
    tools, init = _wave(tmp_path, monkeypatch)
    _claim_from_lane_a(tmp_path, tools)
    monkeypatch.setattr(_load("bus"), "CLAIM_ENFORCEMENT", "off")
    assert init._on_pre_tool_call(
        tool_name="write_file", args={"file_path": "handler.py"}, session_id="lane-b"
    ) is None
    assert init._on_transform_tool_result(
        tool_name="write_file", args={"file_path": "handler.py"},
        result="ok", session_id="lane-b", status="ok",
    ) is None


def test_a_bad_mode_falls_back_to_warn():
    bus = _load("bus")
    try:
        assert bus.set_claim_enforcement("nonsense") == "warn"
        assert bus.set_claim_enforcement("refuse") == "refuse"
    finally:
        bus.set_claim_enforcement("warn")


# ── the owner actions' other doors ──────────────────────────────────────────


def test_release_retire_and_close_from_the_panel(tmp_path, monkeypatch):
    tools, _init = _wave(tmp_path, monkeypatch)
    api = _api(tmp_path, monkeypatch)
    _claim_from_lane_a(tmp_path, tools)

    released = api.release_claim({"viewer": "chat-a", "item": "handler.py"})
    assert released["ok"] is True and released["holder"] == "lane-a"
    assert _j(tools.hive_claim({"action": "list"}, session_id="lane-a"))["claims"] == []

    retired = api.retire({"viewer": "chat-a", "member": "tester", "reason": "not needed"})
    assert retired["ok"] is True and retired["member"] == "lane-b"
    assert _j(tools.hive_members({}, session_id="chat-a"))["ok"] is True

    closed = api.close_wave({"viewer": "chat-a"})
    assert closed["ok"] is True and "digest" in closed


def test_the_events_route_degrades_to_polling_without_streaming(tmp_path, monkeypatch):
    """The pane polls when the host cannot stream; it is never left with a dead socket."""
    api = _api(tmp_path, monkeypatch)
    out = api.events(viewer="chat-a")
    assert isinstance(out, dict) and out["ok"] is False
    assert "poll /state" in out["error"]
