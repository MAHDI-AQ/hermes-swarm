"""v0.36.2 Lane C — Telemetry, Cost, History & Metrics SSOT (failing-first suite).

Covers:
1. Shared merge_cost_status() precedence (priced > estimated > unknown) across
   _board/telemetry_shared.py, _bus/campaigns_audit.py, and dashboard/routes_read.py.
2. End-to-end cost flow (NO mocked price_usage_via_host) from real SQLite state.db ->
   collect_room_telemetry -> routes_read & build_budget_summary.
3. EL-26 host_state_db_path directory-depth fix for plugin-data/hermes-swarm/state/...
4. _bus/lineage.py _capsule_totals & _bus/archive.py _live_board_projection / history
   fallback to estimated_api_equiv_usd and scope_metrics.forensics totals.
5. Honest wall_seconds (elapsed wall-clock) vs compute_seconds (summed worker duration).
6. _hooks/post_tool.py deduped files_changed inside project_root + write_calls count.
7. _hooks/post_tool.py _mark_tool_error_counted gating + split command_nonzero,
   policy_blocks, and tool_failures.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

import bus
from _board import telemetry_shared as _ts
from _bus import archive as _archive
from _bus import campaigns_audit as _camp
from _bus import finops_forensics as _finops
from _bus import lineage as _lineage
from _bus import scopes as _scopes
from _hooks import db_conn as _db_conn
from _hooks import post_tool as _post_tool
from _hooks import telemetry_budget as _tb
from _hooks import telemetry_store as _store
import runtime_state as _rs
from dashboard import routes_read as _routes_read


# ── 1. Unified merge_cost_status() ───────────────────────────────────────────


def test_merge_cost_status_precedence_and_normalization() -> None:
    fn = getattr(_ts, "merge_cost_status", None)
    assert callable(fn), "telemetry_shared.merge_cost_status must be exported"
    assert fn("unknown", "unknown") == "unknown"
    assert fn("", None) == "unknown"
    assert fn("unknown", "estimated") == "estimated"
    assert fn("estimated", "unknown") == "estimated"
    assert fn("api_equiv_estimated", "unknown") == "estimated"
    assert fn("estimated", "priced") == "priced"
    assert fn("priced", "estimated") == "priced"
    assert fn("reported", "estimated") == "priced"
    assert fn("unknown", "api_equiv_estimated", "reported") == "priced"
    assert fn("unknown", "api_equiv_estimated", "estimated") == "estimated"


def test_campaigns_audit_budget_preserves_estimated_cost_status(tmp_path: Path) -> None:
    db = tmp_path / "swarm.db"
    conn = bus.connect(db)
    try:
        bus.scope_open(conn, root_swarm_id="sw-est-ca", owner_session="owner-1")
        res = _camp.record_usage_and_check_budget(
            conn,
            "sw-est-ca",
            cost_usd=0.042,
            cost_status="estimated",
            uncached_tokens=1000,
        )
        assert res["ok"] is True
        assert res["usage"]["cost_status"] == "estimated"

        summary = _camp.build_budget_summary(conn, "sw-est-ca")
        assert summary["cost_status"] == "estimated"
        assert summary["usage"]["cost_status"] == "estimated"

        # Passing token_summary with estimated status must also stay estimated
        summary_ts = _camp.build_budget_summary(
            conn,
            "sw-est-ca",
            token_summary={
                "input_tokens": 1000,
                "output_tokens": 200,
                "cost_usd": 0.05,
                "cost_status": "api_equiv_estimated",
            },
        )
        assert summary_ts["cost_status"] == "estimated"
        assert summary_ts["usage"]["cost_status"] == "estimated"

        # Once a real reported/priced cost arrives, merge upgrades to priced
        res2 = _camp.record_usage_and_check_budget(
            conn,
            "sw-est-ca",
            cost_usd=0.01,
            cost_status="reported",
        )
        assert res2["usage"]["cost_status"] == "priced"
        summary_after = _camp.build_budget_summary(conn, "sw-est-ca")
        assert summary_after["cost_status"] == "priced"
    finally:
        conn.close()


def test_routes_read_preserves_estimated_cost_status(tmp_path: Path) -> None:
    bus_db = tmp_path / "bus.db"
    state_db = tmp_path / "state.db"
    bconn = bus.connect(bus_db)
    sconn = sqlite3.connect(state_db)
    sconn.row_factory = sqlite3.Row
    try:
        bus.scope_open(bconn, root_swarm_id="sw-rr-est", owner_session="owner-1")
        bconn.execute(
            "INSERT INTO roster(scope_id, role_name, role_profile, child_session, state, started_ts)"
            " VALUES('sw-rr-est', 'coder', 'coder', 'sess-rr-1', 'active', ?)",
            (time.time() - 5.0,),
        )
        bconn.commit()
        _finops.finops_record_usage(
            bconn,
            "sw-rr-est",
            "sess-rr-1",
            tokens_in=1500,
            tokens_out=300,
            cache_read=400,
            estimated_api_equiv_usd=0.0275,
        )
        sconn.executescript(
            """
            CREATE TABLE sessions (
                id TEXT PRIMARY KEY,
                model TEXT,
                tool_call_count INTEGER DEFAULT 0,
                estimated_cost_usd REAL DEFAULT 0.0,
                input_tokens INTEGER DEFAULT 0,
                cache_read_tokens INTEGER DEFAULT 0,
                cache_write_tokens INTEGER DEFAULT 0,
                output_tokens INTEGER DEFAULT 0,
                reasoning_tokens INTEGER DEFAULT 0,
                api_call_count INTEGER DEFAULT 0
            );
            CREATE TABLE session_model_usage (
                session_id TEXT,
                model TEXT,
                input_tokens INTEGER DEFAULT 0,
                cache_read_tokens INTEGER DEFAULT 0,
                cache_write_tokens INTEGER DEFAULT 0,
                output_tokens INTEGER DEFAULT 0,
                reasoning_tokens INTEGER DEFAULT 0,
                api_call_count INTEGER DEFAULT 0,
                estimated_cost_usd REAL DEFAULT 0.0,
                first_seen REAL,
                last_seen REAL
            );
            INSERT INTO sessions VALUES('sess-rr-1', 'custom-zero-cost', 2, 0.0, 1500, 400, 0, 300, 0, 2);
            INSERT INTO session_model_usage VALUES('sess-rr-1', 'custom-zero-cost', 1500, 400, 0, 300, 0, 2, 0.0, 100.0, 105.0);
            """
        )
        sconn.commit()

        # Verify collect_room_telemetry real keys end-to-end (zero mocks on pricing/telemetry)
        tele = _ts.collect_room_telemetry(bconn, sconn, "sw-rr-est", ["sw-rr-est"])
        assert tele["by_scope"]["sw-rr-est"]["cost_status"] == "estimated"
        assert tele["scope_costs"]["sw-rr-est"] == pytest.approx(0.0275)
        assert tele["scope_cost_statuses"]["sw-rr-est"] == "estimated"

        payload = _routes_read._telemetry_for_conn(
            bconn, sconn, _ts, root_id="sw-rr-est", eff_viewer="owner-1", scope_id="sw-rr-est"
        )
        assert payload["ok"] is True
        assert payload["totals"]["cost_usd"] == pytest.approx(0.0275)
        assert payload["cost_status"] == "estimated"
        assert payload["budget_summary"]["cost_status"] == "estimated"
        assert payload["budget_summary"]["usage"]["cost_status"] == "estimated"
    finally:
        bconn.close()
        sconn.close()


# ── 2. EL-26 host_state_db_path depth bug ────────────────────────────────────


def test_host_state_db_path_resolves_canonical_plugin_data_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "hermes_home"
    state_db = fake_home / "state.db"
    state_db.parent.mkdir(parents=True, exist_ok=True)
    state_db.write_bytes(b"")

    # Canonical EL-13/EL-26 depth: <HERMES_HOME>/plugin-data/hermes-swarm/state/sessions/<owner>/swarm.db
    canon_db = fake_home / "plugin-data" / "hermes-swarm" / "state" / "sessions" / "owner_abc" / "swarm.db"
    canon_db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(canon_db)
    try:
        # Even when HERMES_HOME is unset OR points at a different dir, conn's own home wins
        monkeypatch.delenv("HERMES_HOME", raising=False)
        got_unset = _scopes.host_state_db_path(conn)
        assert got_unset != ""
        assert Path(got_unset).resolve() == state_db.resolve()

        other_home = tmp_path / "other_hermes"
        other_home.mkdir(parents=True, exist_ok=True)
        (other_home / "state.db").write_bytes(b"")
        monkeypatch.setenv("HERMES_HOME", str(other_home))
        got_other = _scopes.host_state_db_path(conn)
        assert Path(got_other).resolve() == state_db.resolve()
    finally:
        conn.close()

    # Legacy depth still works: <HERMES_HOME>/plugin-data/swarm-bus/sessions/<owner>/swarm.db
    legacy_db = fake_home / "plugin-data" / "swarm-bus" / "sessions" / "owner_xyz" / "swarm.db"
    legacy_db.parent.mkdir(parents=True, exist_ok=True)
    lconn = sqlite3.connect(legacy_db)
    try:
        monkeypatch.delenv("HERMES_HOME", raising=False)
        assert Path(_scopes.host_state_db_path(lconn)).resolve() == state_db.resolve()
    finally:
        lconn.close()

    # Flat state layout: <HERMES_HOME>/plugin-data/hermes-swarm/state/swarm_bus.db
    flat_db = fake_home / "plugin-data" / "hermes-swarm" / "state" / "swarm_bus.db"
    fconn = sqlite3.connect(flat_db)
    try:
        monkeypatch.delenv("HERMES_HOME", raising=False)
        assert Path(_scopes.host_state_db_path(fconn)).resolve() == state_db.resolve()
    finally:
        fconn.close()


# ── 3. Capsule & history cost/token honesty fallback ─────────────────────────


def test_capsule_totals_and_archive_history_fall_back_to_estimated_and_forensics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bus_root = tmp_path / "plugin-data" / "swarm-bus"
    sess_dir = bus_root / "sessions" / "owner_hist"
    sess_dir.mkdir(parents=True, exist_ok=True)
    db_path = sess_dir / "swarm.db"
    conn = bus.connect(db_path)
    try:
        bus.scope_open(conn, root_swarm_id="sw-hist-est", owner_session="owner-hist")
        # Close capsule where state.db reported cost_usd=0.0, but forensics recorded estimated USD + tokens
        cap = {
            "v": 2,
            "scope_id": "sw-hist-est",
            "totals": {
                "cost_usd": 0.0,
                "reported_cost_usd": 0.0,
                "estimated_api_equiv_usd": 0.0842,
                "total_tokens": 0,
            },
            "members": [
                {"session": "s1", "input_tokens": 2000, "cached_tokens": 500, "cache_write_tokens": 0, "output_tokens": 300, "total_tokens": 0}
            ],
        }
        conn.execute(
            "UPDATE scopes SET state='closed', closed_ts=?, close_capsule_json=? WHERE scope_id='sw-hist-est'",
            (time.time(), json.dumps(cap)),
        )
        conn.commit()
        _finops.finops_record_usage(
            conn,
            "sw-hist-est",
            "s1",
            tokens_in=2000,
            tokens_out=300,
            cache_read=500,
            estimated_api_equiv_usd=0.0842,
        )

        # lineage._capsule_totals falls back to estimated_api_equiv_usd + member token sum
        cost, tokens = _lineage._capsule_totals(conn, "sw-hist-est")
        assert cost == pytest.approx(0.0842)
        assert tokens == 2800
        cost2, tokens2, status2 = _lineage._capsule_totals_with_status(conn, "sw-hist-est")
        assert cost2 == pytest.approx(0.0842)
        assert tokens2 == 2800
        assert status2 == "estimated"

        # archive._live_board_projection also falls back cleanly when catalog row had 0 / 0
        proj = _archive._live_board_projection(db_path, "sw-hist-est")
        assert proj["cost_usd"] == pytest.approx(0.0842)
        assert proj["cost_status"] == "estimated"
        assert proj["total_tokens"] == 2800

        # Also verify pure forensics fallback (when close_capsule_json is empty)
        conn.execute("UPDATE scopes SET close_capsule_json='' WHERE scope_id='sw-hist-est'")
        conn.commit()
        proj_fx = _archive._live_board_projection(db_path, "sw-hist-est")
        assert proj_fx["cost_usd"] == pytest.approx(0.0842)
        assert proj_fx["cost_status"] == "estimated"
        assert proj_fx["total_tokens"] == 2800

        # _format_history_row applies live overlay onto stale zero catalog snapshot
        monkeypatch.setattr(_archive._b, "lineage_db_for_relpath", lambda _rel: str(db_path))
        row_out = _archive._row_for_history(
            {
                "root_swarm_id": "sw-hist-est",
                "owner_session": "owner-hist",
                "cost_usd": 0.0,
                "total_tokens": 0,
                "state": "closed",
                "db_relpath": "sessions/owner_hist/swarm.db",
            },
            owner_session="owner-hist",
            repo_root="",
        )
        assert row_out["cost_usd"] == pytest.approx(0.0842)
        assert row_out["cost_status"] == "estimated"
        assert row_out["total_tokens"] == 2800
    finally:
        conn.close()


# ── 4. wall_seconds (elapsed) vs compute_seconds (summed worker durations) ───


def test_wall_seconds_is_elapsed_while_compute_seconds_sums_worker_durations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "swarm_wall.db"
    conn = bus.connect(db)
    try:
        t_start = time.time() - 10.0
        bus.scope_open(conn, root_swarm_id="sw-wall", owner_session="owner-1")
        conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id='sw-wall'", (t_start,))
        conn.commit()

        # Two concurrent workers each run for 30s -> compute_seconds = 60s, wall_seconds ~ 10s
        r1 = _camp.record_usage_and_check_budget(conn, "sw-wall", compute_seconds=30.0)
        r2 = _camp.record_usage_and_check_budget(conn, "sw-wall", compute_seconds=30.0)
        assert r1["usage"]["compute_seconds"] == pytest.approx(30.0)
        assert r2["usage"]["compute_seconds"] == pytest.approx(60.0)
        assert 5.0 <= r2["usage"]["wall_seconds"] <= 25.0

        summary = _camp.build_budget_summary(conn, "sw-wall")
        assert summary["usage"]["compute_seconds"] == pytest.approx(60.0)
        assert 5.0 <= summary["usage"]["wall_seconds"] <= 25.0
    finally:
        conn.close()

    # Check _check_budget_and_record_span routes elapsed_s to compute_seconds, NOT wall_seconds
    captured: list[dict[str, Any]] = []
    orig_rd = _db_conn._SCOPE_USAGE_BUFFER.record_delta

    def _spy_rd(*a: Any, **kw: Any) -> Any:
        captured.append(dict(kw))
        return None

    monkeypatch.setattr(_rs._SCOPE_USAGE_BUFFER, "record_delta", _spy_rd)
    try:
        _tb._check_budget_and_record_span(
            "w1",
            ("sw-wall", "sw-wall"),
            hook_point="tool_execution",
            elapsed_s=7.5,
            cost_usd=0.0,
            force_flush=True,
        )
    finally:
        monkeypatch.setattr(_rs._SCOPE_USAGE_BUFFER, "record_delta", orig_rd)

    assert len(captured) == 1
    assert captured[0].get("compute_seconds") == pytest.approx(7.5)
    assert captured[0].get("wall_seconds", 0.0) == pytest.approx(0.0)


# ── 5. Deduped files_changed + write_calls & gated split errors ──────────────


def test_files_changed_deduped_inside_project_root_and_write_calls_counted(
    tmp_path: Path,
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    outside = tmp_path / "outside.txt"
    db = tmp_path / "swarm_files.db"
    conn = bus.connect(db)
    try:
        bus.scope_open(conn, root_swarm_id="sw-files", owner_session="owner-1")
        _camp.record_usage_and_check_budget(
            conn,
            "sw-files",
            files_changed_paths=[str(proj / "a.py")],
            write_calls=1,
        )
        # Same file edited again (different slash/case normalization)
        _camp.record_usage_and_check_budget(
            conn,
            "sw-files",
            files_changed_paths=[str(proj / "sub" / ".." / "a.py")],
            write_calls=1,
        )
        # Second unique file
        r = _camp.record_usage_and_check_budget(
            conn,
            "sw-files",
            files_changed_paths=[str(proj / "b.py")],
            write_calls=1,
        )
        assert r["usage"]["files_changed"] == 2
        assert r["usage"]["write_calls"] == 3

        # Helper filters out paths outside project_root
        extracted = _post_tool._collect_workspace_write_paths(
            [
                {"name": "write_file", "is_write": True, "args": {"path": str(proj / "a.py")}},
                {"name": "write_file", "is_write": True, "args": {"path": str(outside)}},
            ],
            project_root=str(proj),
        )
        assert len(extracted) == 1
        assert extracted[0].endswith("/a.py")
    finally:
        conn.close()


def test_post_tool_error_gating_and_classification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Classifier splits command_nonzero, policy_blocks, tool_failures
    assert _post_tool._classify_tool_error(
        [{"name": "terminal", "term_rc": 2}], {"output": "fail"}, "error"
    ) == (1, 0, 0)
    assert _post_tool._classify_tool_error(
        [{"name": "write_file", "term_rc": None}],
        {"ok": False, "error_code": "policy_blocked", "error": "blocked by policy"},
        "error",
    ) == (0, 1, 0)
    assert _post_tool._classify_tool_error(
        [{"name": "read_file", "term_rc": None}],
        {"ok": False, "error": "FileNotFoundError: nope"},
        "error",
    ) == (0, 0, 1)

    # Duplicate tool_call_id must NOT double-count budget_json tool_errors OR LIVE_TELEMETRY
    span_calls: list[dict[str, Any]] = []
    bump_calls: list[str] = []
    monkeypatch.setattr(_rs, "_resolve_swarm_coords", lambda _s: ("sw-err", "sw-err"))
    monkeypatch.setattr(_rs, "_mark_recent_swarm_session", lambda _s: None)
    monkeypatch.setattr(_rs, "_telemetry_bump_tool_error", lambda s: bump_calls.append(s))
    monkeypatch.setattr(_rs, "touch_live_activity", lambda *_a, **_kw: None)
    monkeypatch.setattr(_post_tool, "_record_finops_after_tool", lambda *_a, **_kw: None)
    monkeypatch.setattr(_post_tool, "_observe_focus_after_tool", lambda *_a, **_kw: None)
    monkeypatch.setattr(_post_tool, "_record_live_tool_call_after_tool", lambda *_a, **_kw: None)
    monkeypatch.setattr(_post_tool, "_project_root_integrity_check", lambda *_a, **_kw: None)
    monkeypatch.setattr(_post_tool, "_failure_streak_update", lambda *_a, **_kw: None)
    monkeypatch.setattr(_post_tool, "_consec_err_update", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        _post_tool,
        "_check_budget_and_record_span",
        lambda *_a, **kw: span_calls.append(dict(kw)),
    )
    # Invoke twice with the EXACT same (session_id, tool_call_id)
    sid = f"sess-dedup-{int(time.time() * 1000)}"
    tcid = "tc-dup-1"
    for _ in range(2):
        _post_tool._on_post_tool_call_inner(
            tool_name="terminal",
            args={"command": "pytest"},
            result={"ok": False, "exit_code": 1},
            session_id=sid,
            tool_call_id=tcid,
            status="error",
        )
    assert len(bump_calls) == 1, f"expected 1 live error bump, got {bump_calls}"
    assert sum(1 for c in span_calls if c.get("had_err")) == 1
    assert sum(int(c.get("command_nonzero") or 0) for c in span_calls) == 1


def test_scope_usage_buffer_flushes_compute_files_and_split_errors(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    db_path = tmp_path / "flush_buf.db"
    conn = bus.connect(db_path)
    try:
        t0 = time.time() - 12.0
        bus.scope_open(conn, root_swarm_id="sw-buf-c", owner_session="owner-buf")
        conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id='sw-buf-c'", (t0,))
        conn.commit()
        buf = _db_conn._ScopeUsageBuffer(flush_interval_s=60.0)
        buf.record_delta(
            "w1",
            "sw-buf-c",
            db_path=str(db_path),
            conn=conn,
            cost_usd=0.05,
            cost_status="estimated",
            compute_seconds=45.0,
            files_changed_paths=[str(proj / "x.py"), str(proj / "x.py")],
            write_calls=2,
            command_nonzero=1,
            policy_blocks=2,
            tool_failures=3,
            force=True,
        )
        # Re-read persisted budget_json straight from SQLite
        row = conn.execute("SELECT budget_json FROM scopes WHERE scope_id='sw-buf-c'").fetchone()
        usage = json.loads(row[0])["usage"]
        assert usage["cost_usd"] == pytest.approx(0.05)
        assert usage["cost_status"] == "estimated"
        assert usage["compute_seconds"] == pytest.approx(45.0)
        assert 5.0 <= usage["wall_seconds"] <= 30.0
        assert usage["files_changed"] == 1
        assert usage["write_calls"] == 2
        assert usage["command_nonzero"] == 1
        assert usage["policy_blocks"] == 2
        assert usage["tool_failures"] == 3
        assert usage["tool_errors"] == 6
    finally:
        conn.close()


def test_scope_inspect_budget_summary_reads_real_telemetry_and_state_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end: _tools.scope._build_scope_budget_summary reads real state.db + collect_room_telemetry."""
    from _tools import scope as _scope_tool

    home = tmp_path / "h_home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    state_db = home / "state.db"
    bus_db = tmp_path / "bus.db"
    bconn = bus.connect(bus_db)
    sconn = sqlite3.connect(state_db)
    try:
        bus.scope_open(bconn, root_swarm_id="sw-insp-e2e", owner_session="owner-e2e")
        bconn.execute(
            "INSERT INTO roster(scope_id, role_name, role_profile, child_session, state, started_ts)"
            " VALUES('sw-insp-e2e', 'coder', 'coder', 'sess-insp-1', 'active', ?)",
            (time.time() - 4.0,),
        )
        bconn.commit()
        _finops.finops_record_usage(
            bconn,
            "sw-insp-e2e",
            "sess-insp-1",
            tokens_in=2000,
            tokens_out=500,
            cache_read=600,
            estimated_api_equiv_usd=0.0315,
        )
        sconn.executescript(
            """
            CREATE TABLE sessions (
                id TEXT PRIMARY KEY,
                model TEXT,
                tool_call_count INTEGER DEFAULT 0,
                estimated_cost_usd REAL DEFAULT 0.0,
                input_tokens INTEGER DEFAULT 0,
                cache_read_tokens INTEGER DEFAULT 0,
                cache_write_tokens INTEGER DEFAULT 0,
                output_tokens INTEGER DEFAULT 0,
                reasoning_tokens INTEGER DEFAULT 0,
                api_call_count INTEGER DEFAULT 0
            );
            CREATE TABLE session_model_usage (
                session_id TEXT,
                model TEXT,
                input_tokens INTEGER DEFAULT 0,
                cache_read_tokens INTEGER DEFAULT 0,
                cache_write_tokens INTEGER DEFAULT 0,
                output_tokens INTEGER DEFAULT 0,
                reasoning_tokens INTEGER DEFAULT 0,
                api_call_count INTEGER DEFAULT 0,
                estimated_cost_usd REAL DEFAULT 0.0,
                first_seen REAL,
                last_seen REAL
            );
            INSERT INTO sessions VALUES('sess-insp-1', 'custom-zero-cost', 3, 0.0, 2000, 600, 100, 500, 50, 2);
            INSERT INTO session_model_usage VALUES('sess-insp-1', 'custom-zero-cost', 2000, 600, 100, 500, 50, 2, 0.0, 10.0, 14.0);
            """
        )
        sconn.commit()
        sconn.close()
        sconn = None

        sc_row = bus.scope_get(bconn, "sw-insp-e2e")
        assert sc_row is not None
        summary = _scope_tool._build_scope_budget_summary(sc_row, conn=bconn)
        assert summary["usage"]["cost_usd"] == pytest.approx(0.0315)
        assert summary["cost_status"] == "estimated"
        assert summary["usage"]["cost_status"] == "estimated"
        assert summary["usage"]["cache_read_tokens"] >= 600
        assert summary["usage"]["cache_write_tokens"] >= 100
        assert summary["usage"]["reasoning_tokens"] >= 50
        assert summary["usage"]["tokens"] >= 3250
    finally:
        if sconn is not None:
            sconn.close()
        bconn.close()

