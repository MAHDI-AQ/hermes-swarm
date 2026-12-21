"""Regression tests for v0.35.0 Lane L10a (live tool_calls, Primary double-count, wasted_turn_ratio, team_preview)."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections import OrderedDict
from types import SimpleNamespace
from typing import Any

import pytest

from _board import escalations as _esc
from _board import telemetry_shared as _ts
from _hooks import post_tool as _pt
from _hooks import telemetry_budget as _tb
from dashboard import routes_read as _rr


def test_post_tool_bumps_live_tool_calls_with_dedupe_and_throttle(monkeypatch: pytest.MonkeyPatch) -> None:
    live_map: dict[tuple[str, int, str], dict[str, Any]] = {}
    seen_tcids: OrderedDict[tuple[str, str], float] = OrderedDict()
    published: list[tuple[str, str, int, str, int]] = []
    rev_box = [0]

    def _fake_mark(sid: str, tcid: str) -> bool:
        key = (sid, tcid)
        if key in seen_tcids:
            return False
        seen_tcids[key] = time.monotonic()
        return True

    def _fake_entry(root_id: str, scope_id: str, step_id: int, sid: str) -> dict[str, Any]:
        k = (scope_id, int(step_id or 0), sid)
        ent = live_map.get(k)
        if ent is None:
            ent = {
                "root_swarm_id": root_id,
                "scope_id": scope_id,
                "step_id": int(step_id or 0),
                "session_id": sid,
                "tool_calls": 0,
                "api_calls": 0,
                "calls": 0,
                "last_updated_ts": time.time(),
            }
            live_map[k] = ent
        return ent

    def _fake_bump() -> int:
        rev_box[0] += 1
        return rev_box[0]

    monkeypatch.setattr(_pt._rs, "LIVE_TELEMETRY", live_map)
    monkeypatch.setattr(_pt._rs, "LIVE_TELEMETRY_LOCK", threading.Lock())
    monkeypatch.setattr(_pt._rs, "_tip_alias_get", lambda sid: sid)
    monkeypatch.setattr(_pt._rs, "_mark_tool_call_counted", _fake_mark)
    monkeypatch.setattr(_pt._rs, "_telemetry_entry", _fake_entry)
    monkeypatch.setattr(_pt._rs, "_bump_live_rev", _fake_bump)
    monkeypatch.setattr(_pt._rs, "_publish_telemetry_delta", lambda r, s, st, sid, rv: published.append((r, s, st, sid, rv)))
    _pt._POST_TOOL_DELTA_LAST_MONO.clear()

    # 1. First post-only call bumps tool_calls to 1 and publishes telemetry.delta.
    _pt._record_live_tool_call_after_tool("sess-w1", ("sw-1", "sw-1"), "read_file", "tc-1", saw_pre_tool=False)
    assert live_map[("sw-1", 0, "sess-w1")]["tool_calls"] == 1
    assert len(published) == 1

    # 2. Same tcid replayed (e.g. already counted in pre_tool) MUST NOT double-count.
    _pt._record_live_tool_call_after_tool("sess-w1", ("sw-1", "sw-1"), "read_file", "tc-1", saw_pre_tool=True)
    assert live_map[("sw-1", 0, "sess-w1")]["tool_calls"] == 1
    assert len(published) == 1  # throttled inside 1.5s window

    # 3. Distinct tcid bumps tool_calls to 2; delta stays throttled within 1.5s.
    _pt._record_live_tool_call_after_tool("sess-w1", ("sw-1", "sw-1"), "edit_file", "tc-2", saw_pre_tool=False)
    assert live_map[("sw-1", 0, "sess-w1")]["tool_calls"] == 2
    assert len(published) == 1

    # 4. Once throttle window expires, next call pushes telemetry.delta.
    _pt._POST_TOOL_DELTA_LAST_MONO[("sw-1", "sw-1", "sess-w1")] = time.monotonic() - 2.0
    _pt._record_live_tool_call_after_tool("sess-w1", ("sw-1", "sw-1"), "terminal", "tc-3", saw_pre_tool=False)
    assert live_map[("sw-1", 0, "sess-w1")]["tool_calls"] == 3
    assert len(published) == 2

    # 5. Empty tcid with saw_pre_tool=True must not double-count.
    _pt._record_live_tool_call_after_tool("sess-w1", ("sw-1", "sw-1"), "read_file", "", saw_pre_tool=True)
    assert live_map[("sw-1", 0, "sess-w1")]["tool_calls"] == 3


def test_collect_room_telemetry_no_live_scope_double_count(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeReader:
        def usage_by_session_model(self, s_list: list[str]) -> dict[str, list[dict[str, Any]]]:
            out: dict[str, list[dict[str, Any]]] = {}
            if "w1" in s_list:
                out["w1"] = [{"input_tokens": 1000, "output_tokens": 200, "cache_read_tokens": 5000, "cache_write_tokens": 0, "reasoning_tokens": 50, "api_call_count": 5, "estimated_cost_usd": 0.0}]
            if "prim" in s_list:
                out["prim"] = [{"input_tokens": 300, "output_tokens": 100, "cache_read_tokens": 2000, "cache_write_tokens": 0, "reasoning_tokens": 10, "api_call_count": 2, "estimated_cost_usd": 0.0}]
            return out

        def session_rows(self, s_list: list[str]) -> dict[str, dict[str, Any]]:
            return {s: {"tool_call_count": 1} for s in s_list}

        def close(self) -> None:
            pass

    monkeypatch.setattr(_ts, "_state_reader", lambda sc: (_FakeReader(), True))
    monkeypatch.setattr(
        _ts,
        "_live_telemetry_payloads",
        lambda rid: [
            {
                # Aggregate scope payload includes BOTH w1 + prim!
                "scopes": {
                    "sw-1": {
                        "input_tokens": 1300,
                        "output_tokens": 300,
                        "cache_read_tokens": 7000,
                        "tokens": 8600,
                        "calls": 7,
                    }
                },
                "sessions": {},
            }
        ],
    )
    res = _ts.collect_room_telemetry(
        None,
        None,
        "sw-1",
        ["sw-1"],
        roster_rows=[{"scope_id": "sw-1", "child_session": "w1", "tip_session_id": ""}],
        extra_sessions={"prim"},
    )
    # by_scope["sw-1"] must stay strictly w1's canonical total (6200), NOT absorb live_scopes[sw-1] (8600)!
    assert res["by_scope"]["sw-1"]["proc"] == 6200
    assert res["by_canonical"]["prim"]["proc"] == 2400
    assert res["by_scope"]["sw-1"]["proc"] + res["by_canonical"]["prim"]["proc"] == 8600


def test_routes_read_telemetry_never_double_adds_primary(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE scopes (
            scope_id TEXT PRIMARY KEY,
            root_swarm_id TEXT,
            parent_scope_id TEXT,
            scope_path TEXT DEFAULT '',
            depth INTEGER DEFAULT 0,
            owner_session TEXT DEFAULT 'prim',
            tier TEXT DEFAULT 'primary',
            state TEXT DEFAULT 'closed',
            budget_json TEXT DEFAULT '{}',
            loop_spec_json TEXT DEFAULT '{}',
            created_ts REAL DEFAULT 1.0,
            closed_ts REAL DEFAULT 2.0
        );
        CREATE TABLE roster (
            scope_id TEXT,
            child_session TEXT,
            tip_session_id TEXT,
            role_name TEXT,
            role_profile TEXT,
            state TEXT DEFAULT 'dormant',
            started_ts REAL DEFAULT 1.0
        );
        """
    )
    conn.execute("INSERT INTO scopes (scope_id, root_swarm_id) VALUES ('sw-1', 'sw-1')")
    conn.execute("INSERT INTO roster (scope_id, child_session, tip_session_id, role_name, role_profile, state) VALUES ('sw-1', 'w1', 'w1', 'physics', 'coder', 'retired')")
    conn.execute("INSERT INTO roster (scope_id, child_session, tip_session_id, role_name, role_profile, state) VALUES ('sw-1', 'w2', 'w2', 'render', 'coder', 'retired')")
    conn.commit()

    def _fake_collect(bus: Any, state: Any, root_id: str, subtree: Any, **kw: Any) -> dict[str, Any]:
        w1 = {**_rr._empty_totals(), "pure": 200, "cached": 1000, "out": 50, "proc": 1250, "tokens": 1250, "calls": 10, "tool_calls": 12}
        w2 = {**_rr._empty_totals(), "pure": 300, "cached": 2000, "out": 70, "proc": 2370, "tokens": 2370, "calls": 15, "tool_calls": 18}
        prim = {**_rr._empty_totals(), "pure": 100, "cached": 500, "out": 20, "proc": 620, "tokens": 620, "calls": 4, "tool_calls": 5}
        # Simulate stale aggregate by_scope containing Primary already!
        by_scope_inflated = {**_rr._empty_totals(), "pure": 600, "cached": 3500, "out": 140, "proc": 4240, "tokens": 4240, "calls": 29, "tool_calls": 35}
        return {
            "by_canonical": {"w1": w1, "w2": w2, "prim": prim},
            "by_raw_session": {"w1": w1, "w2": w2, "prim": prim},
            "by_scope": {"sw-1": by_scope_inflated},
        }

    fake_board = SimpleNamespace(collect_room_telemetry=_fake_collect, collect_room_forensics=lambda *a, **kw: {})
    monkeypatch.setattr(_rr, "_capsule_member_telemetry", lambda *a, **kw: {})

    payload = _rr._telemetry_for_conn(
        conn,
        None,
        fake_board,
        root_id="sw-1",
        eff_viewer="prim",
        scope_id="sw-1",
    )
    conn.close()
    # Expected = w1 (1250) + w2 (2370) + prim (620) = 4240 (NOT 4240 + 620 = 4860!).
    assert payload["totals"]["proc"] == 4240
    assert payload["totals"]["tool_calls"] == 35
    assert payload["budget_summary"]["usage"]["tokens"] == 4240


def test_wasted_turn_ratio_uses_actual_llm_calls_not_wake_count(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE roster (scope_id TEXT, child_session TEXT, wake_count INTEGER DEFAULT 0);
        CREATE TABLE member_snapshots (scope_id TEXT, child_session TEXT, calls INTEGER DEFAULT 0);
        """
    )
    conn.execute("INSERT INTO roster VALUES ('sw-1', 'w1', 1)")
    conn.execute("INSERT INTO roster VALUES ('sw-1', 'w2', 2)")
    conn.execute("INSERT INTO member_snapshots VALUES ('sw-1', 'w1', 120)")
    conn.execute("INSERT INTO member_snapshots VALUES ('sw-1', 'w2', 162)")
    conn.commit()

    recorded: dict[str, float] = {}

    class _FakeBus:
        @staticmethod
        def runtime_kv_get(c: Any, sid: str, key: str, default: Any = None) -> dict[str, Any]:
            return {"gate_blocks": 6, "submit_rejections": 2}

        @staticmethod
        def record_scope_metric(c: Any, sid: str, key: str, inc: float = 1.0, value: float | None = None) -> dict[str, Any]:
            recorded[key] = float(value or 0.0)
            return {"ok": True, key: value}

    monkeypatch.setattr(_tb._rs, "_bus_mod", lambda: _FakeBus)
    monkeypatch.setattr(_tb._rs, "LIVE_TELEMETRY", {})
    monkeypatch.setattr(_tb._rs, "LIVE_TELEMETRY_LOCK", threading.Lock())

    _tb.record_wasted_turn_ratio(conn, "sw-1")
    conn.close()
    # 8 / 282 = 0.028 (previously 8 / max(1, 3, 8) = 1.0!)
    assert recorded["wasted_turn_ratio"] == pytest.approx(round(8 / 282, 3))


def test_team_preview_returns_all_members_no_silent_5_cap() -> None:
    members = [
        {
            "session": f"s-{i}",
            "name": f"m-{i}",
            "role_profile": "coder" if i > 0 else "coordinator",
            "friendly_role": "Builder",
            "avatar_role": "coordinator" if i == 0 else "coder",
            "state": "dormant",
            "display_state": "done",
            "live_activity": None,
            "telemetry": {"calls": 10, "tool_calls": 12, "tokens": 1000},
            "last_message_preview": f"msg {i}",
            "objective": f"obj {i}",
            "last_seq": i,
        }
        for i in range(8)
    ]
    preview = _esc._build_team_preview(members)
    assert len(preview) == 8
    assert preview[0]["name"] == "m-0"  # coordinator stays first
    names = {p["name"] for p in preview}
    assert names == {f"m-{i}" for i in range(8)}


def test_trajectory_steps_floor_from_assistant_messages_and_ws_signature() -> None:
    """Every assistant response turn in state.db counts as an agent step even before
    session_model_usage flushes, and ws_transport._tele_signature reacts to steps changes.
    """
    from _board import telemetry_shared as _ts
    from dashboard import ws_transport as _ws

    state_conn = sqlite3.connect(":memory:")
    state_conn.execute(
        "CREATE TABLE sessions (id TEXT PRIMARY KEY, model TEXT, tool_call_count INTEGER, input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER, reasoning_tokens INTEGER, estimated_cost_usd REAL)"
    )
    state_conn.execute(
        "CREATE TABLE session_model_usage (session_id TEXT, model TEXT, input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER, reasoning_tokens INTEGER, api_call_count INTEGER, estimated_cost_usd REAL, first_seen REAL, last_seen REAL)"
    )
    state_conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT)")
    state_conn.execute("INSERT INTO sessions VALUES ('w-steps', 'm1', 19, 100, 50, 200, 0, 0, 0.0)")
    state_conn.execute("INSERT INTO session_model_usage VALUES ('w-steps', 'm1', 100, 50, 200, 0, 0, 7, 0.0, 1.0, 2.0)")
    for _ in range(11):
        state_conn.execute("INSERT INTO messages (session_id, role) VALUES ('w-steps', 'assistant')")
    state_conn.commit()

    bus_conn = sqlite3.connect(":memory:")
    bus_conn.execute("CREATE TABLE scopes (scope_id TEXT PRIMARY KEY, root_swarm_id TEXT)")
    bus_conn.execute("INSERT INTO scopes VALUES ('sw-st', 'sw-st')")
    bus_conn.commit()

    res = _ts.collect_room_telemetry(
        bus_conn,
        state_conn,
        "sw-st",
        ["sw-st"],
        roster_rows=[{"scope_id": "sw-st", "child_session": "w-steps", "tip_session_id": "w-steps"}],
    )
    state_conn.close()
    bus_conn.close()

    ent = res["by_canonical"]["w-steps"]
    assert ent["steps"] == 19  # EL-27: every executed tool call (read/write/patch/terminal) counts as a step
    assert ent["calls"] == 11
    assert ent["tool_calls"] == 19

    sig1 = _ws._tele_signature({"ok": True, "totals": {"calls": 11, "steps": 19, "tool_calls": 19}, "members": [{"session": "w-steps", "telemetry": {"calls": 11, "steps": 19, "tool_calls": 19}}]})
    sig2 = _ws._tele_signature({"ok": True, "totals": {"calls": 11, "steps": 20, "tool_calls": 20}, "members": [{"session": "w-steps", "telemetry": {"calls": 11, "steps": 20, "tool_calls": 20}}]})
    assert sig1 != sig2
