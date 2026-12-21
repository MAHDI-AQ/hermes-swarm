"""Iteration 8B-E tests: TP8-01..TP8-11 (pause_summary, telemetry parity, terminal pods, WS patches)."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _mods():
    import board_state
    import bus
    from _board import graph_timeline, steps_overview, telemetry_shared
    from dashboard import auth, routes_read, routes_write, ws_transport

    return {
        "bus": bus,
        "board_state": board_state,
        "graph_timeline": graph_timeline,
        "steps_overview": steps_overview,
        "telemetry_shared": telemetry_shared,
        "auth": auth,
        "routes_read": routes_read,
        "routes_write": routes_write,
        "ws_transport": ws_transport,
    }


def _open(bus, conn, root_id: str, owner: str = "sess_owner", *, budget=None, loop_spec=None, wd_state=None, oracle=None, paused_pods=None):
    bus.scope_open(conn, root_swarm_id=root_id, owner_session=owner, tier="B", vision_anchor="Orbital Drift", scope_id=root_id)
    if budget is not None:
        conn.execute("UPDATE scopes SET budget_json=? WHERE scope_id=?", (json.dumps(budget), root_id))
    if loop_spec is not None:
        conn.execute("UPDATE scopes SET loop_spec_json=? WHERE scope_id=?", (json.dumps(loop_spec), root_id))
    if wd_state is not None:
        conn.execute("UPDATE scopes SET watchdog_state_json=? WHERE scope_id=?", (json.dumps(wd_state), root_id))
    if oracle is not None:
        conn.execute("UPDATE scopes SET oracle_manifest_json=? WHERE scope_id=?", (json.dumps(oracle), root_id))
    if paused_pods is not None:
        conn.execute("UPDATE scopes SET paused_pods_json=? WHERE scope_id=?", (json.dumps(paused_pods), root_id))
    conn.commit()


# ── TP8-01 / TP8-03 / TP8-05: reasoning, cache_write, cost_status parity ─────


def test_tp8_03_05_budget_summary_and_cache_efficiency_parity():
    m = _mods()
    # Zero cost -> canonical "unknown" (never "zero" or "reported")
    cs_zero = m["telemetry_shared"]._build_cache_efficiency_summary(
        {"s1": {"pure": 1000, "cached": 9000, "cache_write": 500, "output": 200, "reasoning": 77}},
        session_tele={"s1": {"calls": 2, "tool_calls": 3, "cost_usd": 0.0}},
    )
    assert cs_zero["cost_status"] == "unknown"
    assert cs_zero["reasoning_tokens"] == 77
    assert cs_zero["cache_write_tokens"] == 500

    bs = m["steps_overview"]._build_budget_summary(
        {"scope_id": "sw-p"},
        token_summary=cs_zero,
        cost_usd=0.0,
    )
    assert bs["cost_status"] == "unknown"
    assert bs["usage"]["reasoning_tokens"] == 77
    assert bs["usage"]["cache_write_tokens"] == 500
    assert bs["usage"]["cache_read_tokens"] == 9000
    # Matches telemetry_shared proc = pure + output + cached + cache_write
    assert bs["usage"]["tokens"] == 1000 + 200 + 9000 + 500

    # Positive cost -> canonical "priced"
    cs_paid = m["telemetry_shared"]._build_cache_efficiency_summary(
        {"s1": {"pure": 100, "cached": 0, "output": 50, "reasoning": 10}},
        session_tele={"s1": {"calls": 1, "tool_calls": 0, "cost_usd": 0.05}},
    )
    assert cs_paid["cost_status"] == "priced"
    bs_paid = m["steps_overview"]._build_budget_summary({"scope_id": "sw-p"}, token_summary=cs_paid, cost_usd=0.05)
    assert bs_paid["cost_status"] == "priced"

    # collect_room_telemetry token_parts preserves reasoning from LIVE_TELEMETRY
    orig_fn = m["telemetry_shared"]._live_telemetry_payloads
    try:
        m["telemetry_shared"]._live_telemetry_payloads = lambda rid="": [
            {
                "sessions": {
                    "s_live": {
                        "input_tokens": 100,
                        "output_tokens": 50,
                        "cache_read_tokens": 900,
                        "cache_write_tokens": 20,
                        "reasoning_tokens": 42,
                        "calls": 1,
                        "tool_calls": 1,
                        "cost_usd": 0.0,
                    }
                }
            }
        ]
        res = m["telemetry_shared"].collect_room_telemetry(
            None,
            None,
            "sw-r",
            ["sw-r"],
            roster_rows=[{"scope_id": "sw-r", "child_session": "s_live", "tip_session_id": ""}],
        )
        assert res["token_parts"]["s_live"]["reasoning"] == 42
    finally:
        m["telemetry_shared"]._live_telemetry_payloads = orig_fn


# ── TP8-02 / TP8-06 / TP8-08 / TP8-09: pause_summary, stop_reason, root_mismatch


def test_tp8_02_06_08_09_pause_summary_stop_reasons_and_root_mismatch(tmp_path: Path):
    m = _mods()
    conn = m["bus"].connect(tmp_path / "swarm_bus.db")
    try:
        t0 = time.time() - 1619.0
        _open(
            m["bus"],
            conn,
            "sw-p8",
            loop_spec={
                "project_root": "/space/orbital-drift",
                "suspended": True,
                "suspend_reason": "qa-verify choked on probe cap",
                "suspended_by": "watchdog",
                "suspended_ts": t0,
                "primary_unlocked": True,
            },
            oracle={"toolchain": {"project_root": "/wrong/home/orbital-drift"}},
        )
        conn.execute(
            "INSERT INTO steps(scope_id, name, role_profile, kind, status, attempt, max_attempts, escalation_json) "
            "VALUES (?, 'qa-verify', 'verifier', 'lane', 'blocked', 1, 1, ?)",
            ("sw-p8", json.dumps({"reason": "verifier_red_max_tool_calls (6/6) exhausted"})),
        )
        conn.commit()

        payload, _ = m["board_state"].payload_for(conn, swarm_ref="sw-p8", viewer="sess_owner")
        assert payload["ok"] is True

        # Canonical pause_summary mirrored on status & active_scope
        ps = payload["status"]["pause_summary"]
        assert payload["active_scope"]["pause_summary"] == ps
        assert ps["paused"] is True
        assert ps["reason"]
        assert "verifier_red_max_tool_calls" in json.dumps(ps["stopped_steps"])
        assert ps["primary_unlocked"] is True
        assert ps["age_s"] >= 1600
        assert payload["status"]["idle_seconds"] >= 0
        assert payload["status"]["last_progress_ts"] is not None

        # Step stop_reason propagated
        qa_step = next(s for s in payload["steps"] if s["name"] == "qa-verify")
        assert "verifier_red_max_tool_calls" in qa_step["stop_reason"]

        # root_mismatch detected side by side
        assert payload["active_scope"]["project_root"] == "/space/orbital-drift"
        assert payload["active_scope"]["oracle_project_root"] == "/wrong/home/orbital-drift"
        assert payload["active_scope"]["root_mismatch"] is True
    finally:
        conn.close()


# ── TP8-04 / TP8-11: workstream is_terminal + paused_pods cleared on cancel ──


def test_tp8_04_11_terminal_workstreams_and_cancel_clears_paused_pods(tmp_path: Path, monkeypatch):
    m = _mods()
    db_path = tmp_path / "swarm_bus.db"
    conn = m["bus"].connect(db_path)
    try:
        _open(m["bus"], conn, "sw-term", paused_pods=["core", "ui"])
        conn.execute(
            "INSERT INTO steps(scope_id, name, role_profile, kind, status, attempt, max_attempts, escalation_json) "
            "VALUES (?, 'qa-verify', 'verifier', 'lane', 'skipped', 1, 1, ?)",
            ("sw-term", json.dumps({"reason": "user cancelled"})),
        )
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setattr(m["auth"], "_host_attested", lambda req: True)
    monkeypatch.setattr(m["auth"], "_resolve_viewer_db", lambda aliases, swarm_ref="": (db_path, "sess_owner", False))
    monkeypatch.setattr(m["auth"], "_resolve_viewer_and_aliases", lambda *a, **kw: ("sess_owner", ("sess_owner",), "", False))
    monkeypatch.setattr(m["auth"], "_resolve_mutation_viewer_or_error", lambda *a, **kw: ("sess_owner", ("sess_owner",), None))
    monkeypatch.setattr(m["auth"], "_rate_limited", lambda *a, **kw: None)
    monkeypatch.setattr(m["auth"], "_signal_board_event", lambda *a, **kw: None)
    monkeypatch.setattr(m["auth"], "_audit", lambda *a, **kw: None)

    req = SimpleNamespace(headers={"origin": "http://127.0.0.1:8787"}, state=SimpleNamespace())
    r_can = m["routes_write"].say({"viewer": "sess_owner", "swarm": "sw-term", "action": "cancel_scope"}, request=req)
    assert r_can["ok"] is True and r_can["state"] == "cancelled"

    conn = m["bus"].connect(db_path)
    try:
        raw_pp = conn.execute("SELECT paused_pods_json FROM scopes WHERE scope_id='sw-term'").fetchone()[0]
        assert json.loads(raw_pp or "[]") == []

        payload, _ = m["board_state"].payload_for(conn, swarm_ref="sw-term", viewer="sess_owner")
        assert payload["paused_pods"] == []
        for ws in payload["overview"]["workstreams"]:
            assert ws["is_terminal"] is True
            assert "stop_reason" in ws
    finally:
        conn.close()


# ── TP8-07: WS patch carries active_scope/status/pause_summary & cost_status ─


def test_tp8_07_ws_patch_propagates_pause_summary_and_active_scope():
    m = _mods()
    ws_t = m["ws_transport"]
    sample_ps = {"paused": True, "kind": "watchdog_pause", "reason": "stale owner"}
    st = {
        "steps": [{"step_id": 1}],
        "active_scope": {"scope_id": "sw-1", "pause_summary": sample_ps},
        "status": {"pause_summary": sample_ps, "waiting_reason": {"code": "scope_suspended"}},
    }
    p_steps = ws_t._extract_patch_data(st, ["steps"])
    assert p_steps["active_scope"]["pause_summary"] == sample_ps

    p_gov = ws_t._extract_patch_data(st, ["governance"])
    assert p_gov["status"]["pause_summary"] == sample_ps
    assert p_gov["active_scope"]["scope_id"] == "sw-1"

    p_wr = ws_t._extract_patch_data(st, ["waiting_reason"])
    assert p_wr["pause_summary"] == sample_ps

    # _budget_sig sensitive to cost_status flip
    b1 = {"unlimited": True, "status": "ok", "budget_frozen": False, "cost_status": "unknown", "limits": {}}
    b2 = {**b1, "cost_status": "priced"}
    assert ws_t._budget_sig(b1) != ws_t._budget_sig(b2)
