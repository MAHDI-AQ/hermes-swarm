"""Frontend-contract rich event emission + board /say injection at turn.before_start."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from hermes_sdk.hooks import subagent, tool, turn
from hermes_sdk.testing import FakeServices, TestHost

from hermes_swarm import plugin, swarm_hooks, swarm_store


def _emitted(svc: FakeServices, name: str) -> list[tuple[str, dict]]:
    return [(n, p) for n, p in svc.events.emitted if n == name]


def test_tool_hooks_emit_frontend_contract_tool_events(tmp_path: Path) -> None:
    svc = FakeServices(session_id="sess-parent", cwd=tmp_path)
    with TestHost(plugin, services=svc) as host:
        host.fire_hook(
            tool.before_call,
            {"tool_name": "read_file", "args": {"path": "a.py"}, "session_id": "sess-parent"},
        )
        names = [n for n, _ in svc.events.emitted]
        assert "tool.generating" in names, "tool.before_call must emit tool.generating"
        assert "tool.start" in names, "tool.before_call must emit tool.start"
        start_payload = dict(_emitted(svc, "tool.start")[-1][1])
        assert start_payload["tool_name"] == "read_file"

        host.fire_hook(
            tool.finished,
            {
                "tool_name": "read_file",
                "args": {"path": "a.py"},
                "result": {"ok": True},
                "session_id": "sess-parent",
            },
        )
        names = [n for n, _ in svc.events.emitted]
        assert "tool.complete" in names, "tool.finished must emit tool.complete"
        comp = dict(_emitted(svc, "tool.complete")[-1][1])
        assert comp["tool_name"] == "read_file"
        assert comp["ok"] is True


def test_subagent_hooks_emit_scope_opened_and_closed(tmp_path: Path) -> None:
    svc = FakeServices(session_id="sess-parent", cwd=tmp_path)
    with TestHost(plugin, services=svc) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Scope events",
                "workspace_root": str(tmp_path),
                "packets": [{"worker_id": "w1", "goal": "Do it", "owned_paths": ["a.py"]}],
            },
        )
        rid = plan["run_id"]
        disp = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": False})
        pid1 = disp["dispatched_packet_ids"][0]
        host.fire_hook(
            subagent.started,
            {
                "parent_session_id": "sess-parent",
                "child_session_id": "child-1",
                "child_subagent_id": "sa-1",
                "child_role": "worker",
                "child_goal": f"[pkt:{pid1}] Do it",
            },
        )
        opened = _emitted(svc, "scope.opened")
        assert opened, "subagent.started must emit scope.opened"
        payload = dict(opened[-1][1])
        assert payload["run_id"] == rid
        assert payload["worker_id"] == "w1"
        assert payload["scope_id"] == "child-1"

        host.fire_hook(
            subagent.stopped,
            {
                "parent_session_id": "sess-parent",
                "child_session_id": "child-1",
                "child_subagent_id": "sa-1",
                "child_role": "worker",
                "child_status": "completed",
                "tool_call_history": [],
                "duration_ms": 10,
            },
        )
        closed = _emitted(svc, "scope.closed")
        assert closed, "subagent.stopped must emit scope.closed"
        cpayload = dict(closed[-1][1])
        assert cpayload["run_id"] == rid
        assert cpayload["scope_id"] == "child-1"


def test_board_say_messages_reach_worker_turn_context(tmp_path: Path) -> None:
    svc = FakeServices(session_id="sess-parent", cwd=tmp_path)
    with TestHost(plugin, services=svc) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Board reach",
                "workspace_root": str(tmp_path),
                "packets": [{"worker_id": "w1", "goal": "Do it", "owned_paths": ["a.py"]}],
            },
        )
        rid = plan["run_id"]
        disp = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": False})
        pid1 = disp["dispatched_packet_ids"][0]
        store = swarm_store.get_store(svc)
        store.record_child_started(
            child_session_id="child-1",
            parent_session_id="sess-parent",
            child_subagent_id="sa-1",
            role="worker",
            run_id=rid,
            worker_id="w1",
            packet_id=pid1,
        )
        child_row = store.get_child_session("child-1")
        started_at = float(child_row["started_at"])
        # Mirror the dashboard's lazy board_messages DDL + _persist_say INSERT.
        conn = sqlite3.connect(store.db_path)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS board_messages ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL DEFAULT '', "
            "sender TEXT NOT NULL DEFAULT 'user', kind TEXT NOT NULL DEFAULT 'note', "
            "to_member TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '', "
            "meta_json TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL)"
        )
        conn.execute(
            "INSERT INTO board_messages(run_id, sender, kind, to_member, body, meta_json, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (rid, "user", "say", "", "focus on redaction first", "{}", started_at + 1.0),
        )
        conn.commit()
        conn.close()

        results = host.fire_hook(
            turn.before_start,
            {
                "session_id": "child-1",
                "user_message": "continue",
                "conversation_history": [],
                "is_first_turn": False,
            },
        )
        assert results, "turn.before_start must produce context for a worker with board messages"
        text = getattr(results[-1], "text", "") or str(results[-1])
        assert "focus on redaction first" in text


def test_failed_event_emit_never_breaks_the_hook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    svc = FakeServices(session_id="sess-parent", cwd=tmp_path)

    def _boom(event: str, payload=None) -> bool:
        raise RuntimeError("events offline")

    monkeypatch.setattr(svc.events, "emit", _boom)
    with TestHost(plugin, services=svc) as host:
        results = host.fire_hook(
            tool.before_call,
            {"tool_name": "read_file", "args": {"path": "a.py"}, "session_id": "sess-parent"},
        )
        assert results == [None]


def test_reasoning_and_thinking_deltas_are_never_emitted(tmp_path: Path) -> None:
    svc = FakeServices(session_id="sess-parent", cwd=tmp_path)
    with TestHost(plugin, services=svc) as host:
        host.fire_hook(
            tool.before_call,
            {"tool_name": "read_file", "args": {"path": "a.py"}, "session_id": "sess-parent"},
        )
        host.fire_hook(
            tool.finished,
            {
                "tool_name": "read_file",
                "args": {"path": "a.py"},
                "result": {"ok": True},
                "session_id": "sess-parent",
            },
        )
        names = [n for n, _ in svc.events.emitted]
        assert not any(
            n.startswith(("reasoning.", "thinking.", "stream.")) for n in names
        ), "reasoning/stream internals must never cross the host boundary"


def test_run_interruption_updates_activity_lane(tmp_path: Path) -> None:
    svc = FakeServices(session_id="sess-parent", cwd=tmp_path)
    with TestHost(plugin, services=svc) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Interrupt",
                "workspace_root": str(tmp_path),
                "packets": [{"worker_id": "w1", "goal": "g", "owned_paths": ["a.py"]}],
            },
        )
        rid = plan["run_id"]
        host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": False})
        store = swarm_store.get_store(svc)
        store.update_run_status(rid, "running")
        ctx = SimpleNamespace(
            session=SimpleNamespace(session_id="sess-parent"), services=svc
        )
        event = SimpleNamespace(session_id="sess-parent", session_key="sess-parent", reason="user")
        swarm_hooks.on_turn_interrupted(ctx, event)
        upd = _emitted(svc, "activity.update")
        assert upd, "activity.update must fire when a running swarm pauses on interruption"
        assert dict(upd[-1][1])["state"] == "paused"
