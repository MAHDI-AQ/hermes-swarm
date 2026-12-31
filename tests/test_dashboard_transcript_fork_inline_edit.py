"""Wave 1B dashboard REST tests: transcript child-session tool rows, /fork, /artifact/inline-edit, runtime settings sync."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_swarm import swarm_store

REPO_ROOT = Path(__file__).resolve().parents[1]
DASH_PATH = REPO_ROOT / "dashboard" / "plugin_api.py"
SECRET = "sk-" + "proj-" + "WAVE1BCANARY" + ("9" * 14)


def _load_dash():
    spec = importlib.util.spec_from_file_location("swarm_dash_wave1b_test", DASH_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _client(dash, db_path: Path) -> TestClient:
    app = FastAPI()
    svc = SimpleNamespace(plugin_id="hermes-swarm", services=SimpleNamespace(data_dir=db_path.parent))
    app.include_router(dash.SwarmDashboardBackend(db_path=db_path).build_router(svc))
    return TestClient(app)


def _seed(tmp_path: Path) -> tuple[Any, str, Path]:
    proj = tmp_path / "proj"
    proj.mkdir(exist_ok=True)
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    store = swarm_store.SwarmStore(data / "swarm.db")
    rid = store.create_run(
        session_id="sess-wave1b", goal="Ship the wave", workspace_mode="non_git_workspace",
        effective_workspace_mode="shared_scoped", configured_workspace_mode="auto", project_root=str(proj),
        is_git_repo=False, max_concurrent_children=6, concurrency_source="hermes_default", scaling_mode="flat",
        tier_count=1, lead_count=0, workers_per_lead=0, depth=0, max_swarm_depth=2, max_total_packets=64,
        packet_timeout_s=600, prefix_sha256="abc", budget_directive="stay frugal",
    )
    store.add_packets(
        rid,
        [
            {"worker_id": "w1", "role": "coder", "goal": f"Write a.py token={SECRET}", "owned_paths": ["a.py"]},
            {"worker_id": "w2", "role": "tester", "goal": "Test a.py", "owned_paths": ["t.py"]},
        ],
    )
    pkts = {p["worker_id"]: str(p["packet_id"]) for p in store.list_packets(rid)}
    now = time.time()
    conn = sqlite3.connect(str(store.db_path))
    conn.execute(
        "UPDATE packets SET status='completed', wave=0, started_at=?, finished_at=?, duration_ms=4000, "
        "result_json=?, verify_verdict_json=?, model='m/one', provider='prov' WHERE packet_id=?",
        (now - 20, now - 16, json.dumps({"summary": f"done a.py {SECRET}", "changed_files": ["a.py"]}),
         json.dumps({"ok": True}), pkts["w1"]),
    )
    conn.commit()
    conn.close()
    store.record_child_started(
        child_session_id="child-w1", parent_session_id="sess-wave1b", child_subagent_id="sub1", role="coder",
        run_id=rid, worker_id="w1", packet_id=pkts["w1"],
    )
    conn = sqlite3.connect(str(store.db_path))
    conn.execute(
        "UPDATE child_sessions SET recent_fps_json=?, model='m/one' WHERE child_session_id='child-w1'",
        (json.dumps([{"fp": "a" * 16, "tokens": [SECRET, "safe"]}, {"fp": "b" * 16, "tokens": []}]),),
    )
    conn.commit()
    conn.close()
    store.record_api_telemetry(
        run_id=rid, session_id="child-w1", model="m/one", provider="prov",
        prompt_tokens=1000, cached_tokens=400, completion_tokens=100, cost_usd=0.02,
    )
    return store, rid, proj


# --- task 1: transcript enrichment -------------------------------------------------------------


def test_transcript_adds_child_session_tool_stream_rows_and_v040_envelope(tmp_path: Path) -> None:
    store, rid, _ = _seed(tmp_path)
    client = _client(_load_dash(), store.db_path)
    tr = client.get(f"/transcript?run_id={rid}&member=w1&include_tools=true&limit=50").json()
    kinds = {it["kind"] for it in tr["items"]}
    assert "tool_stream" in kinds
    assert {"goal", "api_call", "result"} <= kinds  # existing shape preserved
    rows = [it for it in tr["items"] if it["kind"] == "tool_stream"]
    assert len(rows) == 2 and all(it["role"] == "tool" for it in rows)
    assert all(it.get("source") == "child_session" for it in rows)
    assert SECRET not in json.dumps(tr)  # fps tokens redacted (redact-before-clamp)
    assert tr["include_tools"] is True and tr["live_stream"] is None
    assert tr["total_count"] >= len(tr["items"]) and tr["max_bytes"] > 0
    assert tr["truncated"] is False and tr["truncated_by"] == ""
    assert tr["run_id"] == rid and tr["state"] and "model" in tr and tr["goal"]
    no_tools = client.get(f"/transcript?run_id={rid}&member=w1&limit=50").json()
    assert no_tools["include_tools"] is False
    assert not any(it["kind"] == "tool_stream" for it in no_tools["items"])


def test_transcript_byte_budget_marks_truncation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dash = _load_dash()
    monkeypatch.setattr(dash, "_MAX_TRANSCRIPT_BYTES", 60)
    store, rid, _ = _seed(tmp_path)
    client = _client(dash, store.db_path)
    tr = client.get(f"/transcript?run_id={rid}&member=w1&include_tools=true&limit=50").json()
    assert tr["truncated"] is True and tr["truncated_by"] == "max_bytes"
    assert len(tr["items"]) >= 1 and len(tr["items"]) < tr["total_count"]


# --- task 2: /fork ------------------------------------------------------------------------------


def test_fork_creates_planned_child_run_with_parent_link_and_fork_meta(tmp_path: Path) -> None:
    store, rid, _ = _seed(tmp_path)
    client = _client(_load_dash(), store.db_path)
    res = client.post("/fork", json={"swarm": rid, "override_goal": "fork goal", "at_seq": 5, "steer_note": "go left"}).json()
    assert res["ok"] is True and res["source_run_id"] == rid and res["at_seq"] == 5
    forked = res["forked_scope_id"]
    assert forked and forked != rid and res.get("scope_id") == forked
    conn = sqlite3.connect(str(store.db_path))
    row = conn.execute("SELECT parent_run_id, goal, status, session_id FROM runs WHERE run_id=?", (forked,)).fetchone()
    meta = conn.execute("SELECT v FROM dashboard_kv WHERE k=?", (f"fork_meta:{forked}",)).fetchone()
    conn.close()
    assert row[0] == rid and row[1] == "fork goal" and row[2] == "planned" and row[3] == ""
    assert json.loads(meta[0])["at_seq"] == 5


def test_fork_rejects_unknown_run_and_invalid_at_seq(tmp_path: Path) -> None:
    store, rid, _ = _seed(tmp_path)
    client = _client(_load_dash(), store.db_path)
    assert client.post("/fork", json={"swarm": "ghost-run"}).status_code == 404
    assert client.post("/fork", json={"swarm": rid, "at_seq": "abc"}).status_code == 400
    neg = client.post("/fork", json={"swarm": rid, "at_seq": -3}).json()
    assert neg["ok"] is True and neg["at_seq"] == 0


# --- task 2: /artifact/inline-edit --------------------------------------------------------------


def test_inline_edit_line_replacement_lands_atomically(tmp_path: Path) -> None:
    store, rid, proj = _seed(tmp_path)
    target = proj / "notes.txt"
    target.write_bytes(b"alpha\nbeta\n")
    client = _client(_load_dash(), store.db_path)
    res = client.post("/artifact/inline-edit", json={"scope_id": rid, "path": "notes.txt", "line": 2, "new_text": "BETA"}).json()
    assert res["ok"] is True and res["landed"] is True and res["file_written"] is True
    assert res["path"] == "notes.txt" and res["applied"] == 1 and res["run_id"] == rid
    assert target.read_bytes() == b"alpha\nBETA\n"
    assert len(res["sha256"]) == 64 and res["bytes"] == len(b"alpha\nBETA\n")


def test_inline_edit_old_text_conflict_returns_structured_409(tmp_path: Path) -> None:
    store, rid, proj = _seed(tmp_path)
    target = proj / "notes.txt"
    target.write_bytes(b"alpha\nbeta\n")
    client = _client(_load_dash(), store.db_path)
    res = client.post(
        "/artifact/inline-edit", json={"scope_id": rid, "path": "notes.txt", "old_text": "missing", "new_text": "x"}
    ).json()
    assert res["ok"] is False and res["error_code"] == "edit_conflict" and res["http_status"] == 409
    assert target.read_bytes() == b"alpha\nbeta\n"


def test_inline_edit_rejects_git_and_symlink_paths(tmp_path: Path) -> None:
    store, rid, proj = _seed(tmp_path)
    client = _client(_load_dash(), store.db_path)
    (proj / ".git").mkdir()
    git_res = client.post("/artifact/inline-edit", json={"scope_id": rid, "path": ".git/config", "line": 1, "new_text": "x"}).json()
    assert git_res["ok"] is False and git_res["http_status"] == 403
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"outside")
    try:
        (proj / "link.txt").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this host")
    res = client.post("/artifact/inline-edit", json={"scope_id": rid, "path": "link.txt", "line": 1, "new_text": "x"}).json()
    assert res["ok"] is False and res["http_status"] == 403
    assert outside.read_bytes() == b"outside"


def test_inline_edit_missing_file_and_oversize_target(tmp_path: Path) -> None:
    store, rid, proj = _seed(tmp_path)
    client = _client(_load_dash(), store.db_path)
    miss = client.post("/artifact/inline-edit", json={"scope_id": rid, "path": "missing.txt", "line": 1, "new_text": "x"}).json()
    assert miss["ok"] is False and miss["error_code"] == "not_found" and miss["http_status"] == 404
    big = proj / "big.txt"
    big.write_bytes(b"x" * 70_000)
    res = client.post("/artifact/inline-edit", json={"scope_id": rid, "path": "big.txt", "line": 1, "new_text": "x"}).json()
    assert res["ok"] is False and res["error_code"] == "too_large" and res["http_status"] == 413
    assert big.read_bytes() == b"x" * 70_000


# --- task 3: runtime settings sync + settings.changed signal ------------------------------------


def test_config_change_syncs_runtime_settings_and_bumps_revision(tmp_path: Path) -> None:
    store, rid, _ = _seed(tmp_path)
    client = _client(_load_dash(), store.db_path)
    base = client.get("/plugin-config").json()
    assert base["runtime_settings"]["values"]["packet_timeout_s"] == "600"
    assert set(base["runtime_settings"]["sources"].values()) == {"default"}
    assert base["settings_revision"] == 0
    st0 = client.get(f"/state?run_id={rid}").json()
    assert st0["settings"]["revision"] == 0 and st0["settings"]["values"]["workspace_mode"] == "auto"
    res = client.post("/plugin-config", json={"key": "packet_timeout_s", "value": "900"}).json()
    assert res["runtime_settings"]["values"]["packet_timeout_s"] == "900"
    assert res["runtime_settings"]["sources"]["packet_timeout_s"] == "override"
    assert res["settings_revision"] == 1 and res["settings_changed"] == ["packet_timeout_s"]
    st1 = client.get(f"/state?run_id={rid}").json()
    assert st1["settings"]["revision"] == 1 and st1["settings"]["values"]["packet_timeout_s"] == "900"
    assert client.post("/plugin-config", json={"key": "workspace_mode", "value": "bogus"}).status_code == 400
    assert client.post("/plugin-config", json={"key": "max_swarm_depth", "value": "0"}).status_code == 400
    assert client.post("/plugin-config", json={"key": "fallback_to_default_route", "value": "maybe"}).status_code == 400
    rr = client.post(
        "/plugin-config", json={"values": {"role_routes": json.dumps({"coder": "fast"}), "max_stored_runs": "40"}}
    ).json()
    assert rr["settings_revision"] == 2 and sorted(rr["settings_changed"]) == ["max_stored_runs", "role_routes"]
    assert rr["runtime_settings"]["values"]["role_routes"] == '{"coder": "fast"}'
    reset = client.post("/plugin-config", json={"op": "reset", "key": "packet_timeout_s"}).json()
    assert reset["runtime_settings"]["values"]["packet_timeout_s"] == "600"
    assert reset["runtime_settings"]["sources"]["packet_timeout_s"] == "default"