"""Iteration 1D (v0.31.1) Lane 5 invariant tests: bus, board, WS, auth, badges, overhead, scale."""

from __future__ import annotations

import asyncio
import ctypes
import inspect
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _mods():
    import board_state
    import bus
    from _board import base_slices, blackboard, escalations, members_liveness, projection, watermarks
    from _bus import finops_forensics, pool, replay, verification
    from dashboard import auth, plugin_api, routes_read, routes_write, ws_transport

    return {
        "bus": bus,
        "board_state": board_state,
        "base_slices": base_slices,
        "blackboard": blackboard,
        "escalations": escalations,
        "members_liveness": members_liveness,
        "projection": projection,
        "watermarks": watermarks,
        "finops": finops_forensics,
        "pool": pool,
        "replay": replay,
        "verification": verification,
        "auth": auth,
        "plugin_api": plugin_api,
        "routes_read": routes_read,
        "routes_write": routes_write,
        "ws_transport": ws_transport,
    }


def _seed_room(bus: Any, db_path: Path, *, scope_id: str, owner: str, goal: str = "test goal") -> None:
    conn = bus.connect(db_path)
    try:
        bus.scope_open(conn, root_swarm_id=scope_id, owner_session=owner, tier="B", vision_anchor=goal, scope_id=scope_id)
        conn.commit()
    finally:
        conn.close()


# ── INV-B1 / INV-B2: Fresh chat 200 no_room vs foreign swarm= 403 ────────────


@pytest.mark.parametrize(
    "endpoint",
    ["/state", "/telemetry", "/brief", "/transcript", "/audit/verify", "/replay", "/flamegraph"],
)
def test_inv_b1_b2_fresh_chat_200_no_room_and_foreign_403(tmp_path: Path, monkeypatch, endpoint: str):
    fastapi = pytest.importorskip("fastapi")
    testclient = pytest.importorskip("fastapi.testclient")
    m = _mods()
    db_path = tmp_path / "plugin-data" / "swarm-bus" / "swarm_bus.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    _seed_room(m["bus"], db_path, scope_id="sw-chat-a", owner="sess_chat_a")

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_SWARM_BUS_DB", str(db_path))
    monkeypatch.setattr(m["plugin_api"]._auth, "_bus_db", lambda: db_path)
    monkeypatch.setattr(m["plugin_api"]._auth, "_bus_module", lambda: m["bus"])
    monkeypatch.setattr(m["plugin_api"]._auth, "_board_state", lambda: m["board_state"])
    monkeypatch.setattr(m["plugin_api"]._auth, "_host_attested", lambda req: True)
    monkeypatch.setattr(m["plugin_api"]._auth, "_authenticated_session", lambda req: "sess_fresh_b")
    m["auth"]._rate_reset()

    app = fastapi.FastAPI()
    app.include_router(m["plugin_api"].router, prefix="/api/plugins/hermes-swarm")
    client = testclient.TestClient(app)

    # Fresh chat B with no swarm= ref MUST receive HTTP 200 no_room
    base_params = {"viewer": "sess_fresh_b"}
    if endpoint == "/transcript":
        base_params["member"] = "sess_any"
    r_empty = client.get(f"/api/plugins/hermes-swarm{endpoint}", params=base_params)
    assert r_empty.status_code == 200, (endpoint, r_empty.text)
    body_empty = r_empty.json()
    assert body_empty["ok"] is False
    assert body_empty["error_code"] == "no_room", (endpoint, body_empty)

    # Explicit foreign swarm=sw-chat-a MUST receive HTTP 403 forbidden
    foreign_params = {**base_params, "swarm": "sw-chat-a"}
    r_foreign = client.get(
        f"/api/plugins/hermes-swarm{endpoint}",
        params=foreign_params,
    )
    assert r_foreign.status_code == 403, (endpoint, r_foreign.text)
    body_foreign = r_foreign.json()
    assert body_foreign["ok"] is False
    assert body_foreign["error_code"] == "forbidden", (endpoint, body_foreign)


def test_inv_b2_ws_foreign_swarm_closes_with_403(tmp_path: Path, monkeypatch):
    m = _mods()
    db_path = tmp_path / "plugin-data" / "swarm-bus" / "swarm_bus.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    _seed_room(m["bus"], db_path, scope_id="sw-ws-a", owner="sess_ws_a")

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_SWARM_BUS_DB", str(db_path))
    monkeypatch.setattr(m["ws_transport"]._auth, "_bus_db", lambda: db_path)
    monkeypatch.setattr(m["ws_transport"]._auth, "_resolve_viewer_db", lambda aliases, swarm_ref="": (db_path, "", False))

    st, _, _, _ = m["ws_transport"]._ws_compute_bundle(
        m["board_state"],
        eff_viewer="sess_ws_b",
        root_ref="sw-ws-a",
        req_scope_id="",
        watched_session="",
        last_tx_head=0,
        include_tools=False,
        viewer_aliases=("sess_ws_b",),
    )
    assert st["ok"] is False
    assert st["error_code"] == "forbidden"
    assert st["http_status"] == 403


# ── INV-D2 / INV-C5: Cancelled Attention Zones & self_verdict guard ──────────


def test_inv_d2_c5_attention_zones_cancelled_and_self_verdict():
    m = _mods()
    az = m["verification"].attention_zone_receipt(
        {
            "state": "cancelled",
            "closed_by": "cancelled",
            "steps": [
                {"name": "build", "status": "cancelled"},
                {"name": "structured-output-12", "status": "pending"},
                {"name": "verify", "status": "done", "command": 'cd "/tmp/proj" && npm test'},
                {"name": "self-check", "verdict": "fail", "self_verdict": True, "verifies": False},
            ],
        },
        scope_id="sw-cancel-az",
        verified=True,
    )
    assert az["read_only"] is True
    assert az["verified"] is False
    assert az["momentum_chips"] == []
    all_titles = [it["title"] for z in ("red", "yellow", "green") for it in az[z]]
    assert "build" not in all_titles
    assert not any(t.startswith("structured-output-") for t in all_titles)
    assert not any('cd "/tmp/proj"' in t for t in all_titles)
    # self_verdict fail MUST land in red, never green
    red_titles = [it["title"] for it in az["red"]]
    assert "self-check" in red_titles
    assert "self-check" not in [it["title"] for it in az["green"]]


# ── INV-D3 / INV-E1: Cancelled activity_kind & completion-gated badges ───────


def test_inv_d3_e1_cancelled_activity_kind_and_badges(tmp_path: Path):
    m = _mods()
    assert m["members_liveness"]._RAW_ACTIVITY_KIND_MAP["cancelled"] == "cancelled"
    assert "cancelled" in m["members_liveness"]._CANONICAL_ACTIVITY_KINDS

    db_path = tmp_path / "swarm_bus.db"
    conn = m["bus"].connect(db_path)
    try:
        m["bus"].scope_open(conn, root_swarm_id="sw-badge", owner_session="sess_b_own", tier="B", vision_anchor="g", scope_id="sw-badge")
        now = time.time()
        for i in range(7):
            conn.execute(
                "INSERT INTO steps (scope_id, name, kind, status, child_session, started_ts) VALUES (?,?,?,?,?,?)",
                ("sw-badge", f"s{i}", "lane", "pending", "sess_b_coord", now),
            )
        conn.execute(
            "INSERT INTO roster (scope_id, child_session, role_name, role_profile, state, started_ts, last_seen_ts) "
            "VALUES (?,?,?,?,?,?,?)",
            ("sw-badge", "sess_b_coord", "coordinator", "coordinator", "active", now, now),
        )
        conn.commit()
        st = m["projection"].state_payload(conn, "sw-badge", viewer="sess_b_own")
    finally:
        conn.close()

    # 0 of 7 steps done -> NO zero_error / architect / deep_researcher badges
    swarm_badge_ids = {b["id"] for b in st["overview"]["swarm_badges"]}
    assert "zero_error" not in swarm_badge_ids
    assert "architect" not in swarm_badge_ids
    assert "deep_researcher" not in swarm_badge_ids
    for mem in st["members"]:
        mids = {b["id"] for b in (mem.get("badges") or [])}
        assert "zero_error" not in mids
        assert "architect" not in mids
        assert "deep_researcher" not in mids


# ── INV-E2 / INV-E5: Overhead guarded when domain_tool_calls == 0 ────────────


def test_inv_e2_overhead_guarded_on_zero_domain_calls():
    m = _mods()
    assert m["finops"]._ff_overhead_ratio({"tokens_in": 1000, "orchestrator_seat_tokens": 1000, "domain_tool_calls": 0}) is None
    assert m["finops"]._ff_overhead_ratio({"tokens_in": 1000, "orchestrator_seat_tokens": 250, "domain_tool_calls": 3}) == 0.25


# ── INV-E3 / INV-E4: Suspended hoisting, watermark invalidation, leases ──────


def test_inv_e4_suspended_hoisted_and_watermark_busts(tmp_path: Path):
    m = _mods()
    db_path = tmp_path / "swarm_bus.db"
    conn = m["bus"].connect(db_path)
    try:
        m["bus"].scope_open(conn, root_swarm_id="sw-susp", owner_session="sess_s", tier="B", vision_anchor="g", scope_id="sw-susp")
        st1 = m["projection"].state_payload(conn, "sw-susp", viewer="sess_s")
        assert st1["active_scope"]["suspended"] is False
        wm1 = m["watermarks"]._fetch_room_watermarks(conn, "sw-susp", None)

        conn.execute(
            "UPDATE scopes SET loop_spec_json=? WHERE scope_id=?",
            (json.dumps({"suspended": True, "suspend_reason": "user pause", "suspended_by": "user"}), "sw-susp"),
        )
        conn.commit()
        wm2 = m["watermarks"]._fetch_room_watermarks(conn, "sw-susp", None)
        assert wm2["scopes"] != wm1["scopes"]

        st2 = m["projection"].state_payload(conn, "sw-susp", viewer="sess_s")
        assert st2["active_scope"]["suspended"] is True
        assert st2["active_scope"]["suspend_reason"] == "user pause"
        assert st2["active_scope"]["suspended_by"] == "user"
    finally:
        conn.close()


# ── INV-F5: >64 sidecar shards & URI escaping & OpenProcess.restype ──────────


def test_inv_f5_shard_75_detected_and_s10_s13(tmp_path: Path):
    m = _mods()
    bus_dir = tmp_path / "proj#1%202%3"
    bus_dir.mkdir(parents=True, exist_ok=True)
    db_path = bus_dir / "swarm_bus.db"
    _seed_room(m["bus"], db_path, scope_id="sw-uri", owner="sess_u")

    # INV-S10: URI escaping opens directory containing #, ?, %
    ro = m["auth"]._open_ro(db_path)
    try:
        assert ro.execute("SELECT COUNT(*) FROM scopes").fetchone()[0] == 1
    finally:
        ro.close()

    # INV-F5: Shard #75 beyond old [:64] slice must invalidate WS signature
    for i in range(80):
        (bus_dir / f"live_state.{1000 + i}.ep.json").write_text(json.dumps({"i": i}), encoding="utf-8")
    sig_before = m["ws_transport"]._sidecar_dir_stat_sig(bus_dir)
    (bus_dir / "live_state.1075.ep.json").write_text(json.dumps({"i": 75, "updated": True}), encoding="utf-8")
    sig_after = m["ws_transport"]._sidecar_dir_stat_sig(bus_dir)
    assert sig_after != sig_before

    # INV-S10: pool._pid_is_alive handles live self PID safely on Windows/POSIX
    import os
    assert m["pool"]._pid_is_alive(os.getpid()) is True
    assert m["pool"]._pid_is_alive(-1) is False

    # INV-S13: replay_state_at_seq strips internal room_seq key (not _room_seq)
    conn_r = m["bus"].connect(tmp_path / "replay_check.db")
    try:
        m["bus"].scope_open(conn_r, root_swarm_id="sw-rpl", owner_session="s-rpl", tier="B", vision_anchor="rpl", scope_id="sw-rpl")
        m["bus"].post_msg(conn_r, "sw-rpl", "s-rpl", "primary", "info", "hi")
        conn_r.commit()
        rpl = m["replay"].replay_state_at_seq(conn_r, "sw-rpl", 100)
        assert isinstance(rpl, dict)
        for ev in (rpl.get("events") or rpl.get("messages") or []):
            if isinstance(ev, dict):
                assert "room_seq" not in ev
    finally:
        conn_r.close()


# ── INV-S3 / INV-S4: Tenant-isolated watermarks & valid SQL columns ──────────


def test_inv_s3_s4_tenant_watermarks_and_sql_columns(tmp_path: Path):
    m = _mods()
    db_path = tmp_path / "swarm_bus.db"
    conn = m["bus"].connect(db_path)
    try:
        m["bus"].scope_open(conn, root_swarm_id="sw-a", owner_session="sess_a", tier="B", vision_anchor="a", scope_id="sw-a")
        m["bus"].scope_open(conn, root_swarm_id="sw-b", owner_session="sess_b", tier="B", vision_anchor="b", scope_id="sw-b")
        wm_a1 = m["watermarks"]._fetch_room_watermarks(conn, "sw-a", None)

        # Write audit_chain row strictly in Swarm B -> MUST NOT invalidate Swarm A watermark
        conn.execute(
            "INSERT INTO audit_chain (ts, scope_id, epoch_num, actor_session, role, event_type, tool_name, "
            "args_sha256, decision, reason, cost_usd, prev_hash, entry_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (time.time(), "sw-b", 0, "sess_b", "coder", "tool", "read", "0" * 64, "allow", "", 0.0, "0" * 64, "1" * 64),
        )
        conn.commit()
        wm_a2 = m["watermarks"]._fetch_room_watermarks(conn, "sw-a", None)
        assert wm_a2["governance"] == wm_a1["governance"]

        # Verify steps.ended_ts in finops_forensics (no completed_ts)
        src_fx = inspect.getsource(m["finops"])
        assert "COALESCE(completed_ts" not in src_fx
        assert "COALESCE(ended_ts" in src_fx

        # Verify routes_read uses facts.value_json and events.seq/actor
        src_rr = inspect.getsource(m["routes_read"].replay_endpoint)
        assert "value_json" in src_rr
        assert "actor_session" not in src_rr
    finally:
        conn.close()


# ── INV-S13: Blind-round R2 unseals in blackboard.py ─────────────────────────


def test_inv_s13_blind_round_r2_unseals_in_blackboard(tmp_path: Path):
    m = _mods()
    conn = m["bus"].connect(tmp_path / "blind_r2.db")
    try:
        m["bus"].scope_open(conn, root_swarm_id="sw-br", owner_session="sess_owner_br", tier="B", vision_anchor="br", scope_id="sw-br")
        conn.execute(
            "INSERT INTO reviews (scope_id, artifact_ref, author_session, author_name, rubric_json, "
            "reviewers_json, quorum_json, blind, round, max_rounds, state, votes_json, crs_json, "
            "blind_round, protected_dissent, commitments_json, dissents_json, created_ts, updated_ts) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "sw-br",
                "art-1",
                "author",
                "coder",
                "[]",
                json.dumps(["rev-a", "rev-b"]),
                json.dumps({"approve": 2, "of": 2}),
                1,
                1,
                2,
                "open",
                json.dumps([{"reviewer": "rev-a", "decision": "request_changes", "rationale": "SECRET_R1_RATIONALE"}]),
                "[]",
                1,
                1,
                "[]",
                "[]",
                time.time(),
                time.time(),
            ),
        )
        conn.commit()
        p_r1 = m["board_state"].state_payload(conn, "sw-br", viewer="rev-b", scope_id="sw-br")
        revs_r1 = (p_r1.get("blackboard") or {}).get("reviews") or []
        assert revs_r1, "expected seeded review inside blackboard.reviews"
        assert "SECRET_R1_RATIONALE" not in json.dumps(revs_r1), "R1 blind_round leaked rationale before round 2"

        conn.execute("UPDATE reviews SET round = 2 WHERE scope_id = 'sw-br'")
        conn.commit()
        m["board_state"].clear_slice_cache()
        p_r2 = m["board_state"].state_payload(conn, "sw-br", viewer="rev-b", scope_id="sw-br")
        revs_r2 = (p_r2.get("blackboard") or {}).get("reviews") or []
        assert revs_r2 and "SECRET_R1_RATIONALE" in json.dumps(revs_r2), "R2 blind_round failed to unseal in blackboard"
    finally:
        conn.close()


# ── Rate limiter thread safety ───────────────────────────────────────────────


def test_rate_limiter_thread_safe():
    m = _mods()
    m["auth"]._rate_reset()
    results: list[bool] = []
    lock = threading.Lock()

    def _hit():
        ok = m["auth"]._rate_ok("concurrent-key", limit=10)
        with lock:
            results.append(ok)

    threads = [threading.Thread(target=_hit) for _ in range(25)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(True) == 10
    assert results.count(False) == 15
