"""Wave 2.2 (v24) board performance, O(1) audit_verify, WS slices, telemetry, /flamegraph & sidecar tests."""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient


def _seed_room_db(db_path: Path, *, root_id: str = "sw-w24", pri: str = "sess_pri_w24") -> tuple[sqlite3.Connection, int, int]:
    from _kit import load as _kit_load; bus = _kit_load("bus")

    conn = bus.connect(db_path)
    bus.scope_open(conn, root_swarm_id=root_id, owner_session=pri, vision_anchor="Wave 2.2 Perf Room")
    bus.roster_upsert(conn, root_id, "sess_coord_w24", role_name="coordinator", role_profile="coordinator", state="dormant")
    bus.roster_upsert(conn, root_id, "sess_coder_w24", role_name="coder", role_profile="coder", state="dormant")
    s1 = bus.step_create(conn, root_id, "step-alpha", role_profile="coder", work_packet={"goal": "Alpha"})
    s2 = bus.step_create(conn, root_id, "step-beta", role_profile="coder", depends_on=[s1], work_packet={"goal": "Beta"})
    bus.post_msg(conn, root_id, pri, "primary", "info", "Kickoff message")
    bus.claim_upsert(conn, root_id, "src/core.py", "sess_coder_w24", ttl=3600)
    bus.artifact_add(conn, root_id, "sess_coord_w24", "plan-doc", "report", "Plan v1")
    bus.fact_put(conn, root_id, "stack.db", "sqlite-wal", author_session="sess_coord_w24", author_name="coordinator")
    bus.audit_append(conn, root_id, actor_session=pri, event_type="scope.open", reason="Wave 2.2")
    conn.commit()
    return conn, s1, s2


def _open_ro(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _create_state_db(state_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(state_path))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY,
            model TEXT,
            tool_call_count INTEGER DEFAULT 0,
            estimated_cost_usd REAL DEFAULT 0.0,
            input_tokens INTEGER DEFAULT 0,
            cache_read_tokens INTEGER DEFAULT 0,
            cache_write_tokens INTEGER DEFAULT 0,
            output_tokens INTEGER DEFAULT 0,
            reasoning_tokens INTEGER DEFAULT 0
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS session_model_usage (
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
        )
        """
    )
    conn.commit()
    return conn


def test_v24_watermark_slice_cache_hit_and_selective_invalidation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from _kit import load as _kit_load; board_state = _kit_load("board_state"); bus = _kit_load("bus")

    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hh"))
    db_path = tmp_path / "swarm_bus.db"
    pri = "sess_pri_cache"
    root_id = "sw-cache-w24"
    rw_conn, s1, _s2 = _seed_room_db(db_path, root_id=root_id, pri=pri)
    ro_conn = _open_ro(db_path)

    try:
        board_state.clear_slice_cache()
        board_state.clear_audit_cache()

        # 1. Cold build populates _SLICE_CACHE
        p1 = board_state.state_payload(ro_conn, root_id, viewer=pri, scope_id=root_id)
        assert p1["ok"] is True and p1["v"] == 3
        assert len(p1["steps"]) == 2
        assert len(p1["messages"]) >= 1

        # 2. Unchanged DB -> full cache hit with ZERO rebuild SQL queries
        sql_unchanged: list[str] = []
        ro_conn.set_trace_callback(sql_unchanged.append)
        p2 = board_state.state_payload(ro_conn, root_id, viewer=pri, scope_id=root_id)
        ro_conn.set_trace_callback(None)

        assert p2["rev"] == p1["rev"]
        assert p2["slice_revs"] == p1["slice_revs"]
        # Only lightweight PRAGMAs + the single-roundtrip watermark SELECT should run
        non_pragma_unchanged = [q for q in sql_unchanged if not q.strip().upper().startswith("PRAGMA")]
        assert len(non_pragma_unchanged) == 1, f"Expected 1 watermark query on unchanged hit, got: {non_pragma_unchanged}"

        # 3. Append ONLY a message -> ONLY message-related queries rebuild; steps/claims/artifacts/facts/audit are skipped!
        bus.post_msg(rw_conn, root_id, pri, "primary", "info", "Second message only")
        rw_conn.commit()

        sql_msg: list[str] = []
        ro_conn.set_trace_callback(sql_msg.append)
        p3 = board_state.state_payload(ro_conn, root_id, viewer=pri, scope_id=root_id)
        ro_conn.set_trace_callback(None)

        assert p3["slice_revs"]["board"] != p1["slice_revs"]["board"]
        assert p3["slice_revs"]["steps"] == p1["slice_revs"]["steps"]
        assert p3["slice_revs"]["claims"] == p1["slice_revs"]["claims"]
        assert p3["slice_revs"]["artifacts"] == p1["slice_revs"]["artifacts"]
        assert p3["slice_revs"]["governance"] == p1["slice_revs"]["governance"]

        # Skip the first watermark SELECT when asserting zero rebuilds on untouched tables
        rebuild_msg_sql = [q for q in sql_msg if not q.strip().upper().startswith("PRAGMA")][1:]
        assert any("FROM messages" in q for q in rebuild_msg_sql)
        for forbidden in ("FROM steps", "FROM claims", "FROM artifacts", "FROM facts", "FROM reviews", "FROM audit_chain", "FROM roster"):
            assert not any(forbidden in q for q in rebuild_msg_sql), f"Unexpected rebuild query {forbidden} on message-only edit: {rebuild_msg_sql}"

        # 4. Mutate ONLY a step -> steps rebuilds, while messages/claims/artifacts/facts/audit do NOT rebuild!
        rw_conn.execute("UPDATE steps SET status='done' WHERE scope_id=? AND step_id=?", (root_id, s1))
        rw_conn.commit()

        sql_step: list[str] = []
        ro_conn.set_trace_callback(sql_step.append)
        p4 = board_state.state_payload(ro_conn, root_id, viewer=pri, scope_id=root_id)
        ro_conn.set_trace_callback(None)

        assert p4["slice_revs"]["steps"] != p3["slice_revs"]["steps"]
        assert p4["slice_revs"]["board"] == p3["slice_revs"]["board"]
        assert p4["slice_revs"]["claims"] == p3["slice_revs"]["claims"]
        assert p4["slice_revs"]["artifacts"] == p3["slice_revs"]["artifacts"]
        assert p4["slice_revs"]["governance"] == p3["slice_revs"]["governance"]

        rebuild_step_sql = [q for q in sql_step if not q.strip().upper().startswith("PRAGMA")][1:]
        assert any("FROM steps" in q for q in rebuild_step_sql)
        # Untouched slices (messages, claims, facts, audit_chain) must NOT rebuild on a step-only edit!
        for forbidden in ("FROM messages", "FROM claims", "FROM facts", "FROM audit_chain"):
            assert not any(forbidden in q for q in rebuild_step_sql), f"Unexpected rebuild query {forbidden} on step-only edit: {rebuild_step_sql}"

        # 5. :memory: DB bypasses _SLICE_CACHE cleanly
        mem1 = bus.connect(":memory:", pooled=False)
        bus.scope_open(mem1, root_swarm_id="sw-mem", owner_session="pri-mem", vision_anchor="Mem A")
        pm1 = board_state.state_payload(mem1, "sw-mem", viewer="pri-mem", scope_id="sw-mem")
        assert pm1["ok"] is True
        mem2 = bus.connect(":memory:", pooled=False)
        bus.scope_open(mem2, root_swarm_id="sw-mem", owner_session="pri-mem", vision_anchor="Mem B")
        bus.post_msg(mem2, "sw-mem", "pri-mem", "primary", "info", "Mem B msg")
        pm2 = board_state.state_payload(mem2, "sw-mem", viewer="pri-mem", scope_id="sw-mem")
        assert pm2["ok"] is True and pm2["counts"]["messages"] == 1 and pm1["counts"]["messages"] == 0
        mem1.close()
        mem2.close()
    finally:
        ro_conn.close()
        bus.close_pooled(db_path)


def test_v24_incremental_audit_verify_o1_and_full_tamper_detection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from _kit import load as _kit_load; board_state = _kit_load("board_state"); bus = _kit_load("bus")
    from _kit import load as _kit_load; plugin_api = _kit_load("dashboard.plugin_api")

    hh = tmp_path / "hh"
    monkeypatch.setenv("HERMES_HOME", str(hh))
    pri = "sess_pri_audit"
    root_id = "sw-audit-w24"
    db_path = bus.db_path_for_owner(pri)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    rw_conn = bus.connect(db_path)
    try:
        bus.scope_open(rw_conn, root_swarm_id=root_id, owner_session=pri, vision_anchor="Audit O(1)")
        for idx in range(1, 9):
            bus.audit_append(rw_conn, root_id, actor_session=pri, event_type=f"op.{idx}", reason=f"step-{idx}")
        rw_conn.commit()

        ro_conn = _open_ro(db_path)
        try:
            board_state.clear_audit_cache()
            board_state.clear_slice_cache()
            db_key, db_ino = board_state._conn_db_identity(ro_conn)

            # 1. Cold verify -> full genesis scan (8 entries)
            st0 = board_state._audit_verify_incremental(ro_conn, db_key=db_key, db_ino=db_ino)
            assert st0["verified"] is True and st0["entries"] == 8 and st0["anomalies"] == []

            # 2. Unchanged chain -> O(1): ONLY COUNT(*)/MAX(seq) query, ZERO row scans!
            q_hit: list[str] = []
            ro_conn.set_trace_callback(q_hit.append)
            st1 = board_state._audit_verify_incremental(ro_conn, db_key=db_key, db_ino=db_ino)
            ro_conn.set_trace_callback(None)
            assert st1["verified"] is True and st1["entries"] == 8
            assert len(q_hit) == 1 and "COUNT(*)" in q_hit[0]

            # 3. Append 2 more rows -> verifies ONLY seq > 8 (2 delta rows, skipping 1..8!)
            bus.audit_append(rw_conn, root_id, actor_session=pri, event_type="op.9", reason="step-9")
            bus.audit_append(rw_conn, root_id, actor_session=pri, event_type="op.10", reason="step-10")
            rw_conn.commit()

            q_delta: list[str] = []
            ro_conn.set_trace_callback(q_delta.append)
            st2 = board_state._audit_verify_incremental(ro_conn, db_key=db_key, db_ino=db_ino)
            ro_conn.set_trace_callback(None)
            assert st2["verified"] is True and st2["entries"] == 10
            assert any("WHERE seq > 8" in q for q in q_delta), f"Expected incremental WHERE seq > 8, got: {q_delta}"
            assert not any("ORDER BY seq ASC" in q and "WHERE seq >" not in q for q in q_delta)

            # 4. Tamper with row 3 directly -> GET /audit/verify runs FULL uncached genesis check and catches it!
            rw_conn.execute("UPDATE audit_chain SET reason=? WHERE seq=3", ("tampered-reason",))
            rw_conn.commit()

            app = FastAPI()
            app.include_router(plugin_api.router)
            client = TestClient(app)
            resp = client.get("/audit/verify", params={"viewer": pri, "swarm": root_id})
            assert resp.status_code == 200
            body = resp.json()
            assert body["ok"] is True
            assert body["verified"] is False
            assert body["anomalies"], "Full /audit/verify must detect tampered row 3!"

            # 5. Shrink/truncate audit_chain -> incremental verifier automatically falls back to full genesis verify!
            rw_conn.execute("DELETE FROM audit_chain WHERE seq > 6")
            rw_conn.commit()

            st_shrunk = board_state._audit_verify_incremental(ro_conn, db_key=db_key, db_ino=db_ino)
            assert st_shrunk["verified"] is False
            assert st_shrunk["entries"] == 6
            assert st_shrunk["anomalies"], "Shrink fallback must re-verify from genesis and catch tampered row 3!"
        finally:
            ro_conn.close()
    finally:
        bus.close_pooled(db_path)


def test_v24_ws_telemetry_tick_decoupled_from_members_and_overview(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from _kit import load as _kit_load; swarm_plugin = _kit_load("__init__")
    from _kit import load as _kit_load; board_state = _kit_load("board_state"); bus = _kit_load("bus")
    from _kit import load as _kit_load; plugin_api = _kit_load("dashboard.plugin_api")

    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hh"))
    db_path = tmp_path / "swarm_bus.db"
    pri = "sess_pri_ws"
    root_id = "sw-ws-w24"
    rw_conn, _s1, _s2 = _seed_room_db(db_path, root_id=root_id, pri=pri)
    ro_conn = _open_ro(db_path)
    try:
        swarm_plugin.LIVE_TELEMETRY.clear()
        board_state.clear_slice_cache()
        st1 = board_state.state_payload(ro_conn, root_id, viewer=pri, scope_id=root_id)

        # Record a pure token/cost telemetry tick (no step/msg/activity/badge change)
        with swarm_plugin.LIVE_TELEMETRY_LOCK:
            swarm_plugin.LIVE_TELEMETRY[(root_id, 0, "sess_coder_w24")] = {
                "root_swarm_id": root_id,
                "scope_id": root_id,
                "step_id": 0,
                "session_id": "sess_coder_w24",
                "input_tokens": 1200,
                "cache_read_tokens": 4800,
                "cache_write_tokens": 0,
                "output_tokens": 300,
                "reasoning_tokens": 0,
                "calls": 2,
                "tool_calls": 0,
                "rate_limit_errors": 0,
                "cost_usd": 0.042,
                "tools_by_kind": {},
            }
        st2 = board_state.state_payload(ro_conn, root_id, viewer=pri, scope_id=root_id)

        changed_slices = [k for k, v in st2["slice_revs"].items() if st1["slice_revs"].get(k) != v]
        assert changed_slices == ["telemetry"], f"Pure telemetry tick should dirty ONLY 'telemetry', got: {changed_slices}"

        patch_data = plugin_api._extract_patch_data(st2, changed_slices)
        assert "telemetry_summary" in patch_data
        assert "cache_hit_pct" in patch_data
        assert "counts" in patch_data
        assert "metrics" in patch_data
        assert "members" not in patch_data
        assert "overview" not in patch_data
        assert "steps" not in patch_data
        assert "claims" not in patch_data
        assert "artifacts" not in patch_data
        assert "messages" not in patch_data

        # Verify fine-grained sub-slice patch extractions stay narrow
        assert set(plugin_api._extract_patch_data(st2, ["claims"]).keys()) == {"claims", "claim_history", "counts"}
        assert set(plugin_api._extract_patch_data(st2, ["artifacts"]).keys()) == {"artifacts", "verdicts", "counts"}
        assert "steps" in plugin_api._extract_patch_data(st2, ["steps"])
        assert "members" not in plugin_api._extract_patch_data(st2, ["steps"])
        assert "audit_chain_status" in plugin_api._extract_patch_data(st2, ["governance"])
        assert "members" not in plugin_api._extract_patch_data(st2, ["governance"])
        assert "scopes_tree" in plugin_api._extract_patch_data(st2, ["scopes"])
        assert "members" not in plugin_api._extract_patch_data(st2, ["scopes"])
    finally:
        swarm_plugin.LIVE_TELEMETRY.clear()
        ro_conn.close()
        bus.close_pooled(db_path)


def test_v24_flamegraph_kahn_topo_tip_telemetry_and_subspans(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from _kit import load as _kit_load; board_state = _kit_load("board_state"); bus = _kit_load("bus")
    from _kit import load as _kit_load; plugin_api = _kit_load("dashboard.plugin_api")

    hh = tmp_path / "hh"
    hh.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh))
    pri = "sess_pri_fg"
    root_id = "sw-fg-w24"

    # Seed state.db with tip_session_id telemetry + a huge foreign session that MUST be ignored!
    state_conn = _create_state_db(hh / "state.db")
    try:
        state_conn.execute(
            "INSERT INTO session_model_usage VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("sess_w5_tip", "claude-sonnet", 1000, 4000, 200, 500, 0, 3, 0.05, 100.0, 105.0),
        )
        state_conn.execute(
            "INSERT INTO session_model_usage VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("sess_w2", "claude-sonnet", 600, 1400, 0, 250, 0, 2, 0.02, 105.0, 109.0),
        )
        # Foreign session NOT belonging to this swarm room
        state_conn.execute(
            "INSERT INTO session_model_usage VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("sess_foreign_999", "gpt-5", 5_000_000, 4_000_000, 0, 999_999, 0, 99, 99.99, 1.0, 50.0),
        )
        state_conn.commit()
    finally:
        state_conn.close()

    db_path = bus.db_path_for_owner(pri)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = bus.connect(db_path)
    try:
        t0 = time.time() - 20.0
        bus.scope_open(conn, root_swarm_id=root_id, owner_session=pri, vision_anchor="Flamegraph Reparented DAG")
        conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id=?", (t0, root_id))
        conn.commit()

        # Roster: worker 5 has tip_session_id != child_session
        bus.roster_upsert(conn, root_id, "sess_w5", role_name="w5", role_profile="coder", state="dormant")
        conn.execute("UPDATE roster SET tip_session_id=? WHERE scope_id=? AND child_session=?", ("sess_w5_tip", root_id, "sess_w5"))
        conn.commit()
        bus.roster_upsert(conn, root_id, "sess_w2", role_name="w2", role_profile="coder", state="dormant")
        bus.roster_upsert(conn, root_id, "sess_w1", role_name="w1", role_profile="coder", state="dormant")
        bus.roster_upsert(conn, root_id, "sess_w3", role_name="w3", role_profile="coder", state="dormant")

        # Insert reparented DAG:
        #   step 5 (5000ms) -> step 2 (4000ms, depends_on=[{"step_id": 5}])  => critical path 9000ms!
        #   step 1 (1000ms) -> step 3 (1000ms, depends_on=[1])               => shorter path 2000ms!
        rows = [
            (root_id, 1, "short-a", "task", "done", "sess_w1", t0 + 0.0, t0 + 1.0, "[]"),
            (root_id, 2, "crit-end", "task", "done", "sess_w2", t0 + 5.0, t0 + 9.0, json.dumps([{"step_id": 5}])),
            (root_id, 3, "short-b", "task", "done", "sess_w3", t0 + 1.0, t0 + 2.0, "[1]"),
            (root_id, 5, "crit-root", "task", "done", "sess_w5", t0 + 0.0, t0 + 5.0, "[]"),
        ]
        for sc_id, sid, name, kind, st, cs, st_ts, en_ts, deps in rows:
            conn.execute(
                "INSERT INTO steps (scope_id, step_id, name, kind, status, child_session, started_ts, ended_ts, depends_on_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (sc_id, sid, name, kind, st, cs, st_ts, en_ts, deps),
            )

        # Insert span.* child events (one with explicit step_id=5, one matched by actor+time window to step 2)
        conn.execute(
            "INSERT INTO events (ts, scope_id, event_type, actor, payload_json) VALUES (?, ?, ?, ?, ?)",
            (t0 + 2.5, root_id, "span.tool", "sess_w5_tip", json.dumps({"step_id": 5, "tool_name": "pytest", "duration_ms": 420})),
        )
        conn.execute(
            "INSERT INTO events (ts, scope_id, event_type, actor, payload_json) VALUES (?, ?, ?, ?, ?)",
            (t0 + 6.5, root_id, "span.tool", "sess_w2", json.dumps({"tool_name": "patch", "duration_ms": 180})),
        )
        conn.commit()
    finally:
        bus.close_pooled(db_path)

    board_state.clear_slice_cache()
    app = FastAPI()
    app.include_router(plugin_api.router)
    client = TestClient(app)

    fg_resp = client.get("/flamegraph", params={"swarm": root_id, "scope_id": root_id, "viewer": pri})
    assert fg_resp.status_code == 200
    fg = fg_resp.json()
    assert fg["ok"] is True

    # The cockpit's default scope selector is "all": /flamegraph must normalize it to the root
    # room exactly like /state and /telemetry instead of treating it as a literal scope id.
    fg_all_resp = client.get("/flamegraph", params={"swarm": root_id, "scope_id": "all", "viewer": pri})
    assert fg_all_resp.status_code == 200, fg_all_resp.text
    assert fg_all_resp.json()["ok"] is True
    assert fg_all_resp.json()["scope_id"] == root_id

    by_span = {sp["span_id"]: sp for sp in fg["spans"]}
    # Kahn topological sort on reparented DAG: step 5 -> step 2 is critical path!
    assert by_span["step:5"]["is_critical_path"] is True
    assert by_span["step:2"]["is_critical_path"] is True
    assert by_span["step:2"]["parent_id"] == "step:5"
    assert by_span["step:1"]["is_critical_path"] is False
    assert by_span["step:3"]["is_critical_path"] is False

    # tip_session_id telemetry included (1000 + 4000 + 200 + 500 = 5700), foreign session excluded!
    assert by_span["step:5"]["tokens"] == 5700
    assert by_span["step:5"]["cache_read_tokens"] == 4000
    assert by_span["step:2"]["tokens"] == 2250
    assert fg["total_tokens"] == 5700 + 2250
    assert fg["total_tokens"] < 100_000, "Foreign session tokens leaked into /flamegraph!"

    # Child span.* sub-spans attached to parent step spans
    sub_spans = [sp for sp in fg["spans"] if str(sp["span_id"]).startswith("span:")]
    assert len(sub_spans) == 2
    sub_by_title = {sp["title"]: sp for sp in sub_spans}
    assert sub_by_title["pytest"]["parent_id"] == "step:5"
    assert sub_by_title["patch"]["parent_id"] == "step:2"

    # GET /telemetry uses the exact same canonical collect_room_telemetry and matches totals!
    tele_resp = client.get("/telemetry", params={"swarm": root_id, "scope_id": root_id, "viewer": pri})
    assert tele_resp.status_code == 200
    tele = tele_resp.json()
    assert tele["ok"] is True
    assert tele["totals"]["proc"] == 5700 + 2250
    assert tele["totals"]["cached"] == 5400


def test_v24_cross_process_sidecar_roundtrip_and_idle_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from _kit import load as _kit_load; swarm_plugin = _kit_load("__init__")
    from _kit import load as _kit_load; board_state = _kit_load("board_state"); bus = _kit_load("bus"); event_hub = _kit_load("event_hub")
    from _kit import load as _kit_load; plugin_api = _kit_load("dashboard.plugin_api")

    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hh"))
    sc_dir = tmp_path / "sidecar_test"
    sc_dir.mkdir(parents=True, exist_ok=True)
    sidecar_file = sc_dir / "live_state.json"

    # 1. Atomic write, throttle, read, stale expiry, and idle cleanup
    wrote1 = event_hub.write_live_state_sidecar(
        sc_dir,
        {"active_turns": {"s1": {"phase": "thinking"}}, "activity": {"s1": {"phase": "thinking"}}},
        min_interval_s=0.5,
    )
    assert wrote1 is True and sidecar_file.exists()

    # Immediate second write within 500ms is throttled (unless force=True)
    wrote2 = event_hub.write_live_state_sidecar(
        sc_dir,
        {"active_turns": {"s1": {"phase": "streaming"}}},
        min_interval_s=0.5,
    )
    assert wrote2 is False

    # Stale sidecar returns None
    stale_payload = {"pid": 99999, "updated_ts": time.time() - 60.0, "active_turns": {"s1": {"phase": "thinking"}}}
    sidecar_file.write_text(json.dumps(stale_payload), encoding="utf-8")
    assert event_hub.read_live_state_sidecar(sc_dir, max_age_s=15.0) is None

    # Idle payload deletes live_state.json
    event_hub.write_live_state_sidecar(sc_dir, None)
    assert not sidecar_file.exists()

    # 2. LIVE_MEMBER_STREAM mirror + idle deletion on settle_session
    event_hub.LIVE_MEMBER_STREAM.clear()
    event_hub.LIVE_MEMBER_STREAM.bind_bus_dir(sc_dir, root_swarm_id="sw-sc")
    try:
        event_hub.LIVE_MEMBER_STREAM.set_text("s_live_1", "Drafting patch...", root_swarm_id="sw-sc", scope_id="sw-sc")
        assert sidecar_file.exists()
        snap = event_hub.read_live_state_sidecar(sc_dir)
        assert snap is not None and "s_live_1" in (snap.get("streams") or {})

        event_hub.LIVE_MEMBER_STREAM.settle_session("s_live_1")
        assert not sidecar_file.exists(), "live_state.json must be removed once active turns drop to 0"
    finally:
        event_hub.LIVE_MEMBER_STREAM.bind_bus_dir(None, root_swarm_id="sw-sc")
        event_hub.LIVE_MEMBER_STREAM.clear()

    # 3. Cross-process read in board_state.state_payload when owner_pid != os.getpid()
    bus_dir = tmp_path / "cross_proc_bus"
    bus_dir.mkdir(parents=True, exist_ok=True)
    db_path = bus_dir / "swarm_bus.db"
    pri = "sess_pri_xproc"
    root_id = "sw-xproc-w24"
    # DATA-06: the legacy mirror is fenced on writer-PID liveness, so the "foreign writer"
    # must be a real live process (a fabricated pid is now correctly ignored).
    foreign_pid = int(os.getppid() or 0)
    assert foreign_pid > 0 and foreign_pid != os.getpid()
    rw_conn = bus.connect(db_path)
    try:
        bus.scope_open(rw_conn, root_swarm_id=root_id, owner_session=pri, vision_anchor="Cross Process CLI+Desktop")
        bus.roster_upsert(rw_conn, root_id, "sess_cli_worker", role_name="cli-coder", role_profile="coder", state="active")
        rw_conn.execute("UPDATE roster SET owner_pid=? WHERE scope_id=? AND child_session=?", (foreign_pid, root_id, "sess_cli_worker"))
        rw_conn.commit()
    finally:
        bus.close_pooled(db_path)

    # Clear all in-process ephemeral stores so ONLY live_state.json can supply live state
    swarm_plugin.LIVE_TELEMETRY.clear()
    event_hub.LIVE_MEMBER_STREAM.clear()
    board_state.clear_slice_cache()

    foreign_sidecar = {
        "pid": foreign_pid,
        "updated_ts": time.time(),
        "live_rev": 42,
        "active_turns": {
            "sess_cli_worker": {"session_id": "sess_cli_worker", "root_swarm_id": root_id, "phase": "tool", "active_tool_name": "pytest"},
        },
        "streams": {
            "sess_cli_worker": {
                "session_id": "sess_cli_worker",
                "root_swarm_id": root_id,
                "scope_id": root_id,
                "phase": "tool",
                "thinking_text": "Running tests",
                "assistant_draft": "Checking assertions...",
                "active_tools": {"t1": {"tool_name": "pytest", "tool_kind": "terminal"}},
                "active_tool_name": "pytest",
                "active_tool_kind": "terminal",
                "activity_kind": "tool",
                "activity_detail": "pytest",
                "updated_ts": time.time(),
                "stream_gen": 1,
                "seq": 3,
                "iter_seq": 1,
            }
        },
        "activity": {
            "sess_cli_worker": {
                "phase": "tool",
                "tool": "pytest",
                "detail": "Running pytest",
                "updated_ts": time.time(),
            }
        },
        "telemetry": {
            "scopes": {
                root_id: {"input_tokens": 900, "cache_read_tokens": 2100, "output_tokens": 150, "cost_usd": 0.031, "calls": 2},
            },
            "sessions": {
                "sess_cli_worker": {"input_tokens": 900, "cache_read_tokens": 2100, "output_tokens": 150, "cost_usd": 0.031, "calls": 2},
            },
        },
    }
    sig_before = plugin_api._lightweight_rev_sig(db_path, board_state, root_id)
    assert event_hub.write_live_state_sidecar(bus_dir, foreign_sidecar, force=True) is True
    sig_after = plugin_api._lightweight_rev_sig(db_path, board_state, root_id)
    assert sig_after != sig_before, "_lightweight_rev_sig must detect live_state.json updates"

    ro_conn = _open_ro(db_path)
    try:
        pay = board_state.state_payload(ro_conn, root_id, viewer=pri, scope_id=root_id)
        assert pay["ok"] is True and pay["v"] == 3
        assert pay["live_rev"] >= 42
        worker = next(m for m in pay["members"] if m["session"] == "sess_cli_worker")
        assert worker["live_activity"] is not None
        assert worker["live_activity"].get("tool") == "pytest"
        assert worker["live_stream"] is not None
        assert worker["live_stream"].get("active_tool_name") == "pytest"
        assert worker["telemetry"]["tokens"] == 900 + 2100 + 150
        assert worker["telemetry"]["cost_usd"] == pytest.approx(0.031, abs=1e-4)
    finally:
        ro_conn.close()


def test_v24_readonly_get_and_15_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from _kit import load as _kit_load; board_state = _kit_load("board_state"); bus = _kit_load("bus")
    from _kit import load as _kit_load; plugin_api = _kit_load("dashboard.plugin_api")

    assert board_state.API_VERSION == 3
    routes = {getattr(r, "path", "") for r in plugin_api.router.routes} - {"/{unmatched_path:path}"}  # typed 405/404 fallback
    expected = {
        "/telemetry",
        "/state",
        "/events",
        "/ws",
        "/say",
        "/transcript",
        "/artifact",
        "/attachment",
        "/brief",
        "/campaign/control",
        "/audit/verify",
        "/approvals/resolve",
        "/replay",
        "/fork",
        "/flamegraph",
        "/swarms",
        "/swarms/detail",
        "/swarms/pin",
        "/outbox",
        "/room-settings",
        "/plugin-config",
        "/artifact/inline-edit",
        "/ui",
    }
    assert routes == expected

    hh = tmp_path / "hh"
    monkeypatch.setenv("HERMES_HOME", str(hh))
    pri = "sess_pri_ro"
    root_id = "sw-ro-w24"
    db_path = bus.db_path_for_owner(pri)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    rw_conn, _, _ = _seed_room_db(db_path, root_id=root_id, pri=pri)
    bus.close_pooled(db_path)

    # Record data_version before GETs and verify ZERO writes on all GET endpoints!
    check_conn = sqlite3.connect(str(db_path))
    try:
        dv_before = check_conn.execute("PRAGMA data_version").fetchone()[0]
        app = FastAPI()
        app.include_router(plugin_api.router)
        client = TestClient(app)
        for ep in ("/state", "/telemetry", "/flamegraph", "/audit/verify"):
            r = client.get(ep, params={"swarm": root_id, "scope_id": root_id, "viewer": pri})
            assert r.status_code == 200 and r.json().get("ok") is True, f"GET {ep} failed: {r.text}"
        dv_after = check_conn.execute("PRAGMA data_version").fetchone()[0]
        assert dv_after == dv_before, "GET endpoints must never write to swarm_bus.db!"
    finally:
        check_conn.close()
