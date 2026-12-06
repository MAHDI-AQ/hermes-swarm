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
    routes = {r.path for r in plugin_api.router.routes}
    assert routes == {"/telemetry", "/state", "/events", "/say", "/transcript"}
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

    # Worker / sub-manager cannot /say or read /transcript
    assert plugin_api.say({"viewer": "leaf_1", "swarm": root, "body": "spoof"})["ok"] is False
    assert plugin_api.say({"viewer": "mgr_1", "swarm": root, "body": "spoof"})["ok"] is False
    assert plugin_api.transcript(viewer="mgr_1", member="leaf_1")["ok"] is False

    # Root owner succeeds
    said = plugin_api.say({"viewer": "owner_1", "swarm": root, "to": "leaf_1", "body": "Focus on tests"})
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

    say_out = plugin_api.say({"viewer": "owner_1", "swarm": "sw_missing", "to": "leaf_1", "body": "hello"})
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
