"""v7.0 Board API v3, auth hardening (no empty-viewer leak, ?viewer= mismatch refusal),
overview/needs_you/sub_progress, multi-table head_seq_for_root, recursive per-scope telemetry,
root-owner-only /say + /transcript, and removal of legacy /canvas & mutation routes.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from _kit import load

bus = load("bus")
board_state = load("board_state")
plugin_api = load("dashboard.plugin_api")


def _make_state_db(path: Path, session_id: str, model: str = "gpt-5") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, model TEXT)")
    conn.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, tool_name TEXT, content TEXT, tool_calls TEXT, timestamp REAL)"
    )
    conn.execute("INSERT INTO sessions(id, model) VALUES (?, ?)", (session_id, model))
    conn.execute(
        "INSERT INTO messages(session_id, role, tool_name, content, tool_calls, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
        (session_id, "user", "", "Please implement foo", "", 1.0),
    )
    conn.execute(
        "INSERT INTO messages(session_id, role, tool_name, content, tool_calls, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
        (session_id, "assistant", "", "Implemented foo and verified.", "", 2.0),
    )
    conn.commit()
    conn.close()


@pytest.fixture
def board_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    conn = bus.connect(db)
    root = "sw_board_01"
    bus.scope_open(conn, root_swarm_id=root, owner_session="owner_1", tier="B", vision_anchor="Ship Board v3", scope_id=root)
    bus.scope_open(
        conn,
        root_swarm_id=root,
        parent_scope_id=root,
        owner_session="mgr_1",
        tier="B",
        vision_anchor="Sub-scope API",
        scope_id="sc_child",
    )
    bus.roster_upsert(conn, root, "owner_1", role_name="coordinator", role_profile="coordinator", parent_session="owner_1")
    bus.roster_upsert(conn, root, "mgr_1", role_name="lead-1", role_profile="lead", parent_session="owner_1")
    bus.roster_upsert(conn, "sc_child", "leaf_1", role_name="leaf-1", role_profile="coder", parent_session="mgr_1")
    st_child = bus.step_create(conn, "sc_child", name="implement-api", role_profile="coder", requires_verdict=1)
    bus.step_claim_cas(conn, "sc_child", "leaf_1", role_name="leaf-1")
    bus.escalation_open(conn, "sc_child", step_id=st_child, asked_by="leaf_1", question="Need API key?", to=bus.OWNER)
    bus.post_msg(conn, root, "owner_1", "coordinator", "need_decision", "Should we roll out v7?")
    _make_state_db(tmp_path / "state.db", "leaf_1")
    yield tmp_path, db, conn, root, st_child
    bus.close_pooled(db)


def test_removed_legacy_routes_and_api_version(board_env):
    _, _, conn, root, _ = board_env
    assert board_state.API_VERSION == 3
    routes = {r.path for r in plugin_api.router.routes} - {"/{unmatched_path:path}"}  # typed 405/404 fallback
    assert routes == {"/telemetry", "/state", "/events", "/ws", "/say", "/transcript", "/artifact", "/attachment", "/brief", "/campaign/control", "/audit/verify", "/approvals/resolve", "/replay", "/fork", "/flamegraph", "/swarms", "/swarms/detail", "/swarms/pin", "/outbox", "/room-settings", "/plugin-config", "/artifact/inline-edit", "/ui"}
    assert "/canvas" not in routes
    for legacy in ("/resolve", "/release", "/retire", "/close"):
        assert legacy not in routes
    assert not hasattr(plugin_api, "canvas_html")

    payload = board_state.state_payload(conn, root, viewer="owner_1")
    assert payload["v"] == 3
    assert payload["overview"]["needs_you"]


def test_auth_hardening_no_empty_viewer_leak_and_mismatch_refused(board_env):
    _, _, _, root, _ = board_env

    # Empty viewer must NEVER leak room state
    out_empty = plugin_api.state(viewer="", swarm=root)
    assert out_empty["ok"] is False
    assert "error" in out_empty
    assert "steps" not in out_empty

    out_telem_empty = plugin_api.telemetry(viewer="")
    assert out_telem_empty["ok"] is False

    # Authenticated session mismatch on ?viewer= must be refused
    req = SimpleNamespace(
        state=SimpleNamespace(session_id="owner_1"),
        headers={},
    )
    out_mismatch = plugin_api.state(viewer="attacker_session", swarm=root, request=req)
    assert out_mismatch["ok"] is False
    assert "mismatch" in out_mismatch["error"].lower()

    # Matching authenticated session header succeeds
    req_hdr = SimpleNamespace(state=SimpleNamespace(), headers={"x-hermes-session-id": "owner_1"})
    out_ok = plugin_api.state(viewer="owner_1", swarm=root, request=req_hdr)
    assert out_ok["ok"] is True
    assert out_ok["v"] == 3


def test_root_owner_only_say_and_transcript(board_env):
    _, _, _, root, _ = board_env

    def _host(session_id: str):
        # The real Hermes gateway attaches request.state.session before the plugin runs.
        return SimpleNamespace(state=SimpleNamespace(session_id=session_id), headers={})

    # Worker / sub-manager cannot /say or read /transcript, even when host-authenticated.
    worker_say = plugin_api.say({"viewer": "leaf_1", "swarm": root, "body": "spoof"}, request=_host("leaf_1"))
    assert worker_say["ok"] is False and "primary owner" in worker_say["error"]
    mgr_say = plugin_api.say({"viewer": "mgr_1", "swarm": root, "body": "spoof"}, request=_host("mgr_1"))
    assert mgr_say["ok"] is False and "primary owner" in mgr_say["error"]
    assert plugin_api.transcript(viewer="mgr_1", member="leaf_1")["ok"] is False

    # A claimed viewer with no host authentication is never authorization (SEC-01).
    unauthenticated = plugin_api.say({"viewer": "owner_1", "swarm": root, "body": "forged"})
    assert unauthenticated["ok"] is False and "authentication required" in unauthenticated["error"]

    # Root owner succeeds when the host authenticated the session
    said = plugin_api.say(
        {"viewer": "owner_1", "swarm": root, "to": "leaf_1", "body": "Focus on tests"}, request=_host("owner_1")
    )
    assert said["ok"] is True
    tr = plugin_api.transcript(viewer="owner_1", member="leaf_1")
    assert tr["ok"] is True
    assert tr["model"] == "gpt-5"
    assert len(tr["items"]) == 2


def test_multi_table_head_seq_for_root_and_deterministic_sub_progress(board_env):
    _, _, conn, root, st_child = board_env
    h1 = board_state.head_seq_for_root(conn, root)

    # Mutating steps / artifacts / verdicts / claims advances head_seq_for_root even without new messages
    bus.evidence_record(conn, "sc_child", st_child, 1, "leaf_1", "pytest", 0, git_tree_sha="sha_a")
    h2 = board_state.head_seq_for_root(conn, root)
    assert h2 != h1

    st_parent = bus.step_create(conn, root, name="parent-lead-step", role_profile="lead")
    conn.execute("UPDATE scopes SET parent_step_id=? WHERE scope_id=?", (st_parent, "sc_child"))
    conn.commit()

    payload = board_state.state_payload(conn, root, viewer="owner_1")
    assert payload["active_scope"]["breadcrumbs"]
    assert payload["active_scope"]["breadcrumbs"][0]["label"] == "Primary"
    assert payload["viewer"]["role"] in ("primary", "coordinator")
    parent_steps = [s for s in payload["steps"] if s["step_id"] == st_parent]
    assert parent_steps and parent_steps[0]["child_scope_id"] == "sc_child"
    assert parent_steps[0]["sub_progress"]["total"] >= 1

    # /telemetry returns recursive scope rollups
    tel = plugin_api.telemetry(viewer="owner_1", scope_id=root)
    assert tel["ok"] is True
    assert "scopes" in tel


def test_missing_bus_db_returns_no_room_without_creating_empty_db(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    missing_db = tmp_path / "plugin-data" / "swarm-bus" / "swarm_bus.db"
    assert not missing_db.exists()

    s_out = plugin_api.state(viewer="owner_1", swarm="sw_missing")
    assert s_out["ok"] is False and s_out["error"] == "no_room"

    say_out = plugin_api.say(
        {"viewer": "owner_1", "swarm": "sw_missing", "to": "leaf_1", "body": "hello"},
        request=SimpleNamespace(state=SimpleNamespace(session_id="owner_1"), headers={}),
    )
    assert say_out["ok"] is False and say_out["error"] == "no_room"
    assert not missing_db.exists(), "POST /say on missing DB must not create an empty 0-table DB"


def test_all_scopes_mode_tree_counts_and_closed_sub_progress_frozen_false(board_env):
    _, _, conn, root, st_child = board_env
    bus.post_msg(conn, root, "owner_1", "coordinator", "info", "root msg")
    bus.post_msg(conn, "sc_child", "mgr_1", "lead-1", "info", "child msg")

    st_parent = bus.step_create(conn, root, name="lead-step", role_profile="lead")
    conn.execute("UPDATE scopes SET parent_step_id=? WHERE scope_id=?", (st_parent, "sc_child"))
    conn.commit()

    # scope_id="" remains root-scoped for backward compatibility
    p_root = board_state.state_payload(conn, root, viewer="owner_1", scope_id="")
    assert len(p_root["members"]) == 2
    assert p_root["tree_counts"]["scopes"] == 2
    assert p_root["tree_counts"]["members"] == 3
    assert p_root["tree_counts"]["steps"] == 2
    assert p_root["tree_counts"]["messages"] >= 2

    # scope_id="all" merges root + child rows with scope_id/scope_label + enriched scopes_tree
    p_all = board_state.state_payload(conn, root, viewer="owner_1", scope_id="all")
    assert p_all["active_scope"]["scope_id"] == "all"
    assert p_all["active_scope"]["label"] == "All Scopes"
    assert len(p_all["members"]) == 3
    assert len(p_all["steps"]) == 2
    assert all("scope_id" in m and "scope_label" in m for m in p_all["members"])
    assert all("scope_id" in s and "scope_label" in s for s in p_all["steps"])
    assert all("scope_id" in msg and "scope_label" in msg for msg in p_all["messages"])
    by_sid = {n["scope_id"]: n for n in p_all["scopes_tree"]}
    assert by_sid[root]["member_count"] == 2
    assert by_sid["sc_child"]["member_count"] == 1
    assert by_sid["sc_child"]["step_count"] == 1
    assert by_sid["sc_child"]["message_count"] >= 1

    # When parent step is done or scope is closed, sub_progress.frozen is False even if a child step waited/failed
    conn.execute("UPDATE steps SET status='waiting' WHERE step_id=?", (st_child,))
    bus.step_mark_done(conn, root, st_parent, status="done")
    p_after = board_state.state_payload(conn, root, viewer="owner_1", scope_id="")
    parent_row = next(s for s in p_after["steps"] if s["step_id"] == st_parent)
    assert parent_row["sub_progress"]["frozen"] is False


def test_antigravity_human_name_resolution_no_hex_leaks(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    conn = bus.connect(db)
    try:
        root = "sw_hex_fix"
        owner_sess = "local-owner-1111"
        coord_sess = "20261207_004422_a1f09254"
        eng_sess = "20261207_004455_7_539ce9"
        cli_sess = "20261207_005500_6_508617"

        bus.scope_open(conn, root_swarm_id=root, owner_session=owner_sess, tier="C", vision_anchor={"goal": "Fix names"}, scope_id=root)
        bus.scope_open(conn, root_swarm_id=root, parent_scope_id=root, owner_session=coord_sess, tier="C", vision_anchor="Coord", scope_id=f"{root}:c1")
        bus.roster_upsert(conn, root, coord_sess, role_name="coordinator", role_profile="coordinator", parent_session=owner_sess)
        bus.roster_upsert(conn, f"{root}:c1", eng_sess, role_name="storage-engineer", role_profile="coder", parent_session=coord_sess)
        bus.roster_upsert(conn, f"{root}:c1", cli_sess, role_name="cli-developer", role_profile="coder", parent_session=coord_sess)

        # Post messages with raw hex sender_name and legacy 'lead' sender_name
        bus.post_msg(conn, f"{root}:c1", eng_sess, "7_539ce9", "need_decision", "Need schema call", to_session=coord_sess)
        bus.post_msg(conn, f"{root}:c1", cli_sess, "6_508617", "info", "CLI wired", to_session=eng_sess)
        bus.post_msg(conn, f"{root}:c1", coord_sess, "lead", "steer", "Proceed", to_session=eng_sess)

        p = board_state.state_payload(conn, root, viewer=owner_sess, scope_id="all")
        bad_hexes = ("7_539ce9", "a1f09254", "6_508617")

        for msg in p["messages"]:
            assert msg["sender_label"] not in bad_hexes
            assert msg["to_label"] not in bad_hexes
            assert msg["sender_label"] != "lead"
        assert any(m["sender_label"] == "storage-engineer" and m["to_label"] == "coordinator" for m in p["messages"])
        assert any(m["sender_label"] == "cli-developer" and m["to_label"] == "storage-engineer" for m in p["messages"])
        assert any(m["sender_label"] == "coordinator" and m["to_label"] == "storage-engineer" for m in p["messages"])

        esc_res = p["awaiting"]["escalations_resolved"]
        assert esc_res
        assert esc_res[0]["sender_label"] == "storage-engineer"
        assert esc_res[0]["to_label"] == "coordinator"

        for ev in p["graph"]["timeline"]["events"]:
            assert ev["from_label"] not in bad_hexes
            assert ev["to_label"] not in bad_hexes
    finally:
        bus.close_pooled(db)


def test_antigravity_overview_workstreams_team_preview_and_claims_summary(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    conn = bus.connect(db)
    try:
        # Case A: Single-wrapper coordinator scope -> domain workstream clusters (is_child_scope=False)
        root_a = "sw_ws_flat"
        anchor = {"goal": "Build a clean local tracker CLI. Split into storage and CLI.", "constraints": "stdlib only"}
        bus.scope_open(conn, root_swarm_id=root_a, owner_session="primary_a", tier="C", vision_anchor=anchor, scope_id=root_a)
        child_a = f"{root_a}:main"
        bus.scope_open(conn, root_swarm_id=root_a, parent_scope_id=root_a, owner_session="coord_a", tier="C", vision_anchor="Main", scope_id=child_a)
        bus.roster_upsert(conn, root_a, "coord_a", role_name="coordinator", role_profile="coordinator", parent_session="primary_a")

        for sess, name, prof in (
            ("br_a", "project-briefer", "briefer"),
            ("st_a", "storage-engineer", "coder"),
            ("cl_a", "cli-developer", "coder"),
            ("dc_a", "readme-documenter", "documenter"),
            ("vr_a", "final-verifier", "verifier"),
        ):
            bus.roster_upsert(conn, child_a, sess, role_name=name, role_profile=prof, parent_session="coord_a")
            sid_step = bus.step_create(conn, child_a, name=name, role_profile=prof, work_packet={"objective": f"Own {name}"})
            bus.step_claim_cas(conn, child_a, sess, role_name=name, step_id=sid_step)
            bus.step_submit(conn, child_a, sid_step, sess, "done", summary=f"{name} complete")

        # Add raw evidence hashes vs high-signal deliverable + active claim
        bus.evidence_record(conn, child_a, 2, 1, "st_a", "pytest -q", 0, git_tree_sha="deadbeef")
        bus.evidence_record(conn, child_a, 3, 1, "cl_a", "pytest -q", 0, git_tree_sha="cafebabe")
        bus.claim_upsert(conn, child_a, "src/storage.py", "st_a", ttl=600)
        bus.post_msg(conn, root_a, "coord_a", "coordinator", "info", "Coordinating pulse build")

        p_a = board_state.state_payload(conn, root_a, viewer="primary_a", scope_id="all")
        ov_a = p_a["overview"]
        assert ov_a["goal_title"]
        assert ov_a["summary_progress"]["done"] >= 5
        assert len(ov_a["workstreams"]) >= 3
        assert all(ws["is_child_scope"] is False for ws in ov_a["workstreams"])
        assert ov_a["team_preview"] and ov_a["team_preview"][0]["name"] == "coordinator"
        assert ov_a["team_preview"][0]["last_message_preview"]
        assert ov_a["claims_summary"]["raw_evidence_count"] == 2
        assert len(ov_a["claims_summary"]["active"]) == 1
        assert all(d["type"] != "evidence" for d in ov_a["claims_summary"]["deliverables"])

        # Case B: >= 2 sibling child scopes -> workstreams grouped by sibling child scopes (is_child_scope=True)
        root_b = "sw_ws_multi"
        bus.scope_open(conn, root_swarm_id=root_b, owner_session="primary_b", tier="C", vision_anchor="Multi", scope_id=root_b)
        for sub_id, lead_sess, sub_name in ((f"{root_b}:s1", "lead_1", "backend-team"), (f"{root_b}:s2", "lead_2", "frontend-team")):
            bus.scope_open(conn, root_swarm_id=root_b, parent_scope_id=root_b, owner_session=lead_sess, tier="B", vision_anchor=sub_name, scope_id=sub_id)
            bus.step_create(conn, sub_id, name=f"{sub_name}-step", role_profile="coder")

        p_b = board_state.state_payload(conn, root_b, viewer="primary_b", scope_id="all")
        ws_b = p_b["overview"]["workstreams"]
        assert len(ws_b) == 2
        assert all(ws["is_child_scope"] is True for ws in ws_b)
    finally:
        bus.close_pooled(db)


def test_antigravity_members_and_graph_payload(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    conn = bus.connect(db)
    try:
        root = "sw_graph_v1"
        bus.scope_open(conn, root_swarm_id=root, owner_session="primary_g", tier="B", vision_anchor="Graph", scope_id=root)
        bus.roster_upsert(conn, root, "c1", role_name="storage-engineer", role_profile="coder", parent_session="primary_g")
        bus.roster_upsert(conn, root, "v1", role_name="final-verifier", role_profile="verifier", parent_session="primary_g", ephemeral=1)
        st1 = bus.step_create(conn, root, name="storage-engineer", role_profile="coder", work_packet={"objective": "Build SQLite storage layer"})
        bus.step_claim_cas(conn, root, "c1", role_name="storage-engineer", step_id=st1)
        bus.claim_upsert(conn, root, "pulse/storage.py", "c1", ttl=600)

        st2 = bus.step_create(conn, root, name="final-verifier", role_profile="verifier", work_packet={"verify_of_step": st1, "verify_of_attempt": 1})
        bus.step_claim_cas(conn, root, "v1", role_name="final-verifier", step_id=st2)
        bus.roster_retire(conn, root, "v1", summary="done", fail_waiting=False)

        # Cover all 5 graph edge kinds: info, steer, need_decision, verdict_fail, verdict_pass
        bus.post_msg(conn, root, "c1", "storage-engineer", "info", "Schema landed", to_session="primary_g")
        bus.post_msg(conn, root, "primary_g", "primary", "steer", "Add index", to_session="c1")
        bus.post_msg(conn, root, "c1", "storage-engineer", "need_decision", "Index unique?", to_session="primary_g")
        bus.post_msg(conn, root, "v1", "final-verifier", "verdict", "FAIL: missing index", to_session="primary_g", verdict_of_step=st1, verdict_of_attempt=1)
        bus.post_msg(conn, root, "v1", "final-verifier", "verdict", "PASS: verified", to_session="primary_g", verdict_of_step=st1, verdict_of_attempt=1)

        p = board_state.state_payload(conn, root, viewer="primary_g", scope_id="all")

        # Members enrichments
        by_name = {m["name"]: m for m in p["members"]}
        c1_m = by_name["storage-engineer"]
        v1_m = by_name["final-verifier"]
        assert c1_m["group"] == "team"
        assert v1_m["group"] == "retired"
        assert c1_m["avatar_role"] == "coder"
        assert v1_m["avatar_role"] == "verifier"
        assert "SQLite storage" in c1_m["objective"]
        assert c1_m["last_seq"] is not None
        assert c1_m["last_message_preview"]
        assert any("pulse/storage.py" in cl.replace("\\", "/") for cl in c1_m["active_claims"])

        # Graph payload
        g = p["graph"]
        assert g["center"]["label"]
        assert len(g["clusters"]) == len(p["overview"]["workstreams"])
        assert len(g["nodes"]) >= 2
        edge_kinds = {e["kind"] for e in g["edges"]}
        assert {"info", "steer", "need_decision", "verdict_fail", "verdict_pass"} <= edge_kinds
        tl = g["timeline"]
        assert tl["total_posts"] == len(tl["events"]) == 5
        assert tl["span_seconds"] >= 0
        seqs = [ev["seq"] for ev in tl["events"]]
        assert seqs == sorted(seqs)
    finally:
        bus.close_pooled(db)
