"""v0.35.2 Lane F3 — Steward SQL contract parity, inline shadow RSI & non-destructive warden check."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import bus  # noqa: E402
from _hooks import live_wiring  # noqa: E402
from _stewards import canary_ledger, dispatcher, warden  # noqa: E402


def _fresh_scope(tmp_path: Path, scope_id: str, *, owner: str = "own-f3") -> tuple[Any, Path, Path]:
    proj = tmp_path / "repo"
    proj.mkdir(exist_ok=True)
    db_file = tmp_path / f"{scope_id}.db"
    conn = bus.connect(db_file)
    bus.scope_open(conn, root_swarm_id=scope_id, owner_session=owner, tier="B", vision_anchor="Ship feature", scope_id=scope_id)
    conn.execute("UPDATE scopes SET loop_spec_json=? WHERE scope_id=?", (json.dumps({"project_root": str(proj)}), scope_id))
    conn.commit()
    return conn, db_file, proj


def test_f3_alchemist_queries_real_span_and_middleware_tool_events(tmp_path):
    owner = "own-alch"
    db_file = tmp_path / "alch.db"
    conn = bus.connect(db_file)
    proj = tmp_path / "proj"
    proj.mkdir()
    try:
        for i in range(1, 6):
            sid = f"sw-alch-{i}"
            bus.scope_open(conn, root_swarm_id=sid, owner_session=owner, tier="B", vision_anchor="Run", scope_id=sid)
            conn.execute(
                "UPDATE scopes SET state='closed', closed_ts=?, closed_by='primary' WHERE scope_id=?",
                (1000.0 + i, sid),
            )
            conn.execute(
                "INSERT INTO events(ts, scope_id, epoch_num, event_type, actor, payload_json) VALUES(?, ?, 0, ?, ?, ?)",
                (1000.0 + i, sid, "span.tool_execution", "w1", json.dumps({"tool": "read_file", "duration_ms": 12})),
            )
            conn.execute(
                "INSERT INTO events(ts, scope_id, epoch_num, event_type, actor, payload_json) VALUES(?, ?, 0, ?, ?, ?)",
                (1000.1 + i, sid, "middleware.tool_execution", "w1", json.dumps({"tool_name": "terminal", "duration_ms": 40})),
            )
            conn.commit()
        ev = dispatcher.hydrate_steward_event(conn, {"owner_session": owner}, "sw-alch-5", str(proj), verified=True)
        assert ev["closed_runs"] == 5
        hist = ev.get("closed_run_history") or []
        assert len(hist) == 5
        assert hist[0]["tool_calls"] == ["read_file", "terminal"]
        # Trigger fires for alchemist on closed_runs % 5 == 0.
        assert any(t["steward"] == "alchemist" for t in dispatcher.evaluate_triggers(ev))
    finally:
        bus.close_pooled(db_file)


def test_f3_calibrator_matches_canonical_verdict_pass_and_scope_undo(tmp_path):
    conn, db_file, proj = _fresh_scope(tmp_path, "sw-cal-1")
    try:
        # Insert real production message kind='verdict' (NOT legacy 'verdict_pass')
        conn.execute(
            "INSERT INTO messages(scope_id, sender_session, kind, body, ts) VALUES(?, 'qa-1', 'verdict', ?, ?)",
            ("sw-cal-1", "PASS — all smoke checks green", 100.0),
        )
        # Insert real emitted undo event 'scope.undo'
        conn.execute(
            "INSERT INTO events(ts, scope_id, epoch_num, event_type, actor, payload_json) VALUES(?, ?, 0, 'scope.undo', 'own-f3', ?)",
            (120.0, "sw-cal-1", json.dumps({"reason": "regressed in prod"})),
        )
        conn.commit()
        ev = dispatcher.hydrate_steward_event(conn, {"owner_session": "own-f3"}, "sw-cal-1", str(proj), verified=True)
        assert ev.get("undo_after_pass") is True
        assert ev.get("judge_verdict") == "PASS"
        assert ev.get("human_reason") == "regressed in prod"
        assert any(t["steward"] == "calibrator" for t in dispatcher.evaluate_triggers(ev))

        # EL-12 negative check: kind='verdict' starting with FAIL must NOT trigger undo_after_pass.
        conn2, db2, proj2 = _fresh_scope(tmp_path, "sw-cal-fail")
        try:
            conn2.execute(
                "INSERT INTO messages(scope_id, sender_session, kind, body, ts) VALUES(?, 'qa-1', 'verdict', ?, ?)",
                ("sw-cal-fail", "FAIL — test suite had PASS 1 of 3", 100.0),
            )
            conn2.execute(
                "INSERT INTO events(ts, scope_id, epoch_num, event_type, actor, payload_json) VALUES(?, ?, 0, 'scope.undo', 'own-f3', '{}')",
                (120.0, "sw-cal-fail"),
            )
            conn2.commit()
            ev2 = dispatcher.hydrate_steward_event(conn2, {"owner_session": "own-f3"}, "sw-cal-fail", str(proj2))
            assert not ev2.get("undo_after_pass")
        finally:
            bus.close_pooled(db2)
    finally:
        bus.close_pooled(db_file)


def test_f3_coach_distills_real_verdict_and_evidence_failure_artifacts(tmp_path):
    conn, db_file, proj = _fresh_scope(tmp_path, "sw-coach-1")
    try:
        st_id = bus.step_create(conn, "sw-coach-1", name="api", role_profile="coder", work_packet={"objective": "Build API"})
        conn.execute("UPDATE steps SET status='done', attempt=2 WHERE scope_id=? AND step_id=?", ("sw-coach-1", int(st_id)))
        conn.execute(
            "INSERT INTO messages(scope_id, sender_session, kind, body, verdict_of_step, verdict_of_attempt, ts) "
            "VALUES(?, 'qa-1', 'verdict', ?, ?, 1, 10.0)",
            ("sw-coach-1", "FAIL: missing Content-Type header on /health", int(st_id)),
        )
        conn.execute(
            "INSERT INTO messages(scope_id, sender_session, kind, body, verdict_of_step, verdict_of_attempt, ts) "
            "VALUES(?, 'qa-1', 'verdict', ?, ?, 2, 20.0)",
            ("sw-coach-1", "PASS: Content-Type header verified", int(st_id)),
        )
        conn.commit()
        ev = dispatcher.hydrate_steward_event(conn, {"owner_session": "own-f3"}, "sw-coach-1", str(proj), verified=True)
        deltas = ev.get("fail_fix_deltas") or []
        assert len(deltas) == 1
        assert "missing Content-Type header" in deltas[0]["delta"]["fail"]
        assert "Content-Type header verified" in deltas[0]["delta"]["fix"]
        assert "failed on attempt 1" not in deltas[0]["delta"]["fail"]
        # Also verify fallback to artifacts.type='evidence' with rc != 0.
        conn2, db2, proj2 = _fresh_scope(tmp_path, "sw-coach-art")
        try:
            st2 = bus.step_create(conn2, "sw-coach-art", name="cli", role_profile="coder", work_packet={"objective": "Build CLI"})
            conn2.execute("UPDATE steps SET status='done', attempt=2 WHERE scope_id=? AND step_id=?", ("sw-coach-art", int(st2)))
            conn2.execute(
                "INSERT INTO artifacts(scope_id, type, name, body, meta_json, producer_session, step_id, attempt, created_ts) "
                "VALUES(?, 'evidence', 'pytest', ?, ?, 'w1', ?, 1, 5.0)",
                ("sw-coach-art", "AssertionError: exit code mismatch", json.dumps({"rc": 1, "valid": False}), int(st2)),
            )
            conn2.commit()
            ev2 = dispatcher.hydrate_steward_event(conn2, {"owner_session": "own-f3"}, "sw-coach-art", str(proj2), verified=True)
            assert "AssertionError: exit code mismatch" in ev2["fail_fix_deltas"][0]["delta"]["fail"]
        finally:
            bus.close_pooled(db2)
    finally:
        bus.close_pooled(db_file)


def test_f3_live_wiring_persists_shadow_rsi_mutations_inline_even_with_idle_hook(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hh"))
    monkeypatch.delenv("HERMES_SWARM_RSI_MODE", raising=False)
    monkeypatch.setattr(live_wiring, "_runtime_cfg", lambda: {})
    conn, db_file, proj = _fresh_scope(tmp_path, "sw-shadow-inline")
    idle_registered = []

    class _HostCtx:
        def register_idle_task(self, name, fn, interval_hours=1.0):
            idle_registered.append((name, interval_hours))

    try:
        st_id = bus.step_create(conn, "sw-shadow-inline", name="core", role_profile="coder", work_packet={"objective": "Build core"})
        conn.execute("UPDATE steps SET status='done', attempt=2 WHERE scope_id=? AND step_id=?", ("sw-shadow-inline", int(st_id)))
        conn.execute(
            "INSERT INTO messages(scope_id, sender_session, kind, body, verdict_of_step, verdict_of_attempt, ts) "
            "VALUES(?, 'qa-1', 'verdict', 'FAIL: null pointer on empty input', ?, 1, 10.0)",
            ("sw-shadow-inline", int(st_id)),
        )
        conn.execute(
            "INSERT INTO messages(scope_id, sender_session, kind, body, verdict_of_step, verdict_of_attempt, ts) "
            "VALUES(?, 'qa-1', 'verdict', 'PASS: guarded empty input', ?, 2, 20.0)",
            ("sw-shadow-inline", int(st_id)),
        )
        conn.commit()
        res = live_wiring.steward_post_close_dispatch(
            conn,
            {"owner_session": "own-f3"},
            "sw-shadow-inline",
            str(proj),
            ctx=_HostCtx(),
            verified=True,
        )
        assert res["ok"] is True
        assert res["scheduled"] in ("inline", "idle_task")
        # Deterministic shadow extraction persists rsi_mutations immediately without waiting 1h!
        rows = canary_ledger.list_mutations(conn, scope_id="sw-shadow-inline", limit=20)
        assert len(rows) >= 1
        assert all(r["status"] == "proposed" for r in rows)
    finally:
        bus.close_pooled(db_file)


def test_f3_warden_runs_non_destructive_canonicalizer_check(tmp_path):
    original = "# Role memory — coder\n\n- [Fail vs. Fix] baord profuct route => keep verbatim!\n"
    res = warden.review(
        {
            "steward": "coach",
            "target_path": ".swarm/roles/coder.memory.md",
            "content": original,
            "summary": "baord summary",
        },
        project_root=str(tmp_path),
        mode="active",
    )
    assert res["ok"] is True and res["allowed"] is True
    # Content and legacy fields stay strictly non-destructive:
    assert res["canonicalized"] is False
    assert res["canonical_replacements"] == []
    assert res["proposal"]["content"] == original
    assert res["proposal"]["summary"] == "baord summary"
    # Advisory canonicalizer check IS wired and reports typo suggestions:
    assert res["canonical_check_ran"] is True
    assert isinstance(res["canonical_suggestions"], list)
    suggested_from = {s["from"].lower() for s in res["canonical_suggestions"]}
    assert "baord" in suggested_from or "profuct" in suggested_from


def test_f3_sql_contract_constants_match_real_emitted_literals():
    assert "span.tool_execution" in dispatcher._TOOL_EVENT_TYPES  # noqa: SLF001
    assert "middleware.tool_execution" in dispatcher._TOOL_EVENT_TYPES  # noqa: SLF001
    assert "scope.undo" in dispatcher._UNDO_EVENT_TYPES  # noqa: SLF001
    assert "verdict" in dispatcher._VERDICT_MSG_KINDS  # noqa: SLF001
    assert "verdict" in dispatcher._COACH_FAIL_ART_TYPES  # noqa: SLF001
    assert "evidence" in dispatcher._COACH_FAIL_ART_TYPES  # noqa: SLF001
