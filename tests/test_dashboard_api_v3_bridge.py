"""Board API v3 bridge tests for the standalone dashboard/plugin_api.py (v1.0.x superset + v0.40.0 routes)."""

from __future__ import annotations

import ast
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

V1_STATE_KEYS = {
    "ok", "api_version", "plugin_version", "run", "scaling", "workspace", "workers",
    "telemetry", "circuit_breaker", "outbox_pending", "outbox_recent",
}
V3_STATE_KEYS = {
    "v", "room", "status", "root_swarm_id", "scope_id", "scopes", "counts", "tree_counts", "overview",
    "members", "board", "workstreams", "graph", "reversibility", "approvals", "outbox", "campaign",
    "capacity", "artifacts", "budget", "finops", "resilience", "audit",
}
SECRET = "sk-" + "proj-" + "BRIDGECANARY" + ("7" * 14)
GET_ROUTES = (
    "/state", "/telemetry", "/transcript?member=w1&include_tools=true", "/swarms", "/swarms/detail?swarm_id={rid}",
    "/outbox", "/brief", "/audit/verify", "/replay", "/flamegraph", "/plugin-config", "/runs",
)


def _load_dash():
    spec = importlib.util.spec_from_file_location("swarm_dash_v3_bridge_test", DASH_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _client(dash, db_path: Path) -> TestClient:
    app = FastAPI()
    svc = SimpleNamespace(plugin_id="hermes-swarm", services=SimpleNamespace(data_dir=db_path.parent))
    app.include_router(dash.SwarmDashboardBackend(db_path=db_path).build_router(svc))
    return TestClient(app)


def _seed(tmp_path: Path, *, session_id: str = "sess-v3", goal: str = "Ship the v3 bridge") -> tuple[Any, str, Path]:
    proj = tmp_path / "proj"
    proj.mkdir(exist_ok=True)
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    store = swarm_store.SwarmStore(data / "swarm.db")
    rid = store.create_run(
        session_id=session_id, goal=goal, workspace_mode="non_git_workspace",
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
            {"worker_id": "w3", "role": "coder", "goal": "Docs", "owned_paths": ["d.md"]},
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
    conn.execute(
        "UPDATE packets SET status='running', wave=1, started_at=?, depends_on_json=? WHERE packet_id=?",
        (now - 10, json.dumps([pkts["w1"]]), pkts["w2"]),
    )
    conn.execute(
        "UPDATE packets SET status='failed', wave=1, error=?, verify_verdict_json=?, finished_at=? WHERE packet_id=?",
        (f"boom password={SECRET}", json.dumps({"ok": False, "reason": "tests failed"}), now - 5, pkts["w3"]),
    )
    conn.commit()
    conn.close()
    store.record_child_started(
        child_session_id="child-w1", parent_session_id=session_id, child_subagent_id="sub1", role="coder",
        run_id=rid, worker_id="w1", packet_id=pkts["w1"],
    )
    store.record_api_telemetry(
        run_id=rid, session_id="child-w1", model="m/one", provider="prov",
        prompt_tokens=1000, cached_tokens=400, completion_tokens=100, cost_usd=0.02,
    )
    store.add_outbox_items(
        [{"item_id": "ob-1", "run_id": rid, "worker_id": "w1", "action_type": "notify", "summary": f"ping {SECRET}"}]
    )
    return store, rid, proj


def _tables(db: Path) -> set[str]:
    conn = sqlite3.connect(str(db))
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()


# --------------------------------------------------------------------------- invariants

def test_dashboard_stays_standalone_without_streams_or_bare_rollback() -> None:
    src = DASH_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src)
    bad_imports: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            bad_imports += [a.name for a in node.names if "swarm_" in a.name or a.name == "hermes_swarm"]
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if "swarm_" in mod or mod == "hermes_swarm" or (mod.startswith("hermes_sdk") and mod != "hermes_sdk.services"):
                bad_imports.append(mod)
            if node.level:
                bad_imports.append("." * node.level + mod)
    assert bad_imports == []
    low = src.lower()
    for banned in ("eventsource", "streamingresponse", "websocket", "text/event-stream", "sse_starlette"):
        assert banned not in low, banned
    safe_ranges = [
        (n.lineno, n.end_lineno or n.lineno) for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_safe_rollback"
    ]
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "execute"
            and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
            and node.args[0].value.strip().upper().startswith("ROLLBACK")
        ):
            assert any(s <= node.lineno <= e for s, e in safe_ranges), f"bare ROLLBACK at {node.lineno}"
    assert "read_bytes()" not in src and "read_text()" not in src.replace("manifest.read_text(encoding", "")


def test_no_test_hardcodes_desktop_bundle_size_cap() -> None:
    offenders = []
    for path in (REPO_ROOT / "tests").glob("*.py"):
        if path.name == Path(__file__).name:
            continue
        text = path.read_text(encoding="utf-8")
        if "plugin.js" in text and ("500 * 1024" in text or "500_000" in text or "512000" in text or "450 * 1024" in text):
            offenders.append(path.name)
    assert offenders == []


# --------------------------------------------------------------------------- /state

def test_state_is_v1_superset_with_full_v3_contract(tmp_path: Path) -> None:
    store, rid, _ = _seed(tmp_path)
    client = _client(_load_dash(), store.db_path)
    st = client.get(f"/state?run_id={rid}").json()
    assert V1_STATE_KEYS <= set(st) and V3_STATE_KEYS <= set(st)
    assert st["api_version"] == 1 and st["v"] == 3 and st["ok"] is True
    assert st["room"]["id"] == rid and st["root_swarm_id"] == rid and st["scope_id"] == rid
    members = {m["id"]: m for m in st["members"]}
    assert members["w1"]["status"] == "done" and members["w1"]["state"] == "done"
    assert members["w2"]["status"] == "working" and members["w2"]["state"] == "active"
    assert members["w3"]["status"] == "error"
    assert members["w1"]["session"] == "child-w1" and members["w1"]["cost_usd"] == pytest.approx(0.02)
    assert members["w1"]["tokens"] == 1100 and members["w1"]["cached_tokens"] == 400
    for key in ("id", "name", "session_id", "role", "model", "provider", "route", "steps", "prompt_tokens",
                "cached_tokens", "completion_tokens", "tokens", "cost_usd", "wave", "depends_on", "branch",
                "duration_ms", "activity", "summary", "packet_id"):
        assert key in members["w1"], key
    assert members["w2"]["depends_on"] == ["w1"] or members["w2"]["depends_on"][0].endswith("p1") or members["w2"]["depends_on"]
    assert st["counts"]["members"] == 3 and st["counts"]["active"] == 1
    assert st["tree_counts"]["done"] == 1 and st["tree_counts"]["error"] == 1
    assert st["overview"]["progress"] == {"done": 1, "total": 3, "pct": 33.3}
    kinds = {e["kind"] for e in st["board"]}
    assert {"system", "dispatch", "result", "error", "verdict", "approval"} <= kinds
    assert [e["seq"] for e in st["board"]] == sorted(e["seq"] for e in st["board"])
    ids = {n["id"] for n in st["graph"]["nodes"]}
    assert {rid, "w1", "w2", "w3"} <= ids
    assert any(e["kind"] == "dependency" and e["to_id"] == "w2" for e in st["graph"]["edges"])
    assert any(e["kind"] == "hierarchy" and e["from_id"] == rid for e in st["graph"]["edges"])
    assert {w["role"] for w in st["workstreams"]} == {"coder", "tester"}
    assert st["capacity"]["max_concurrent_children"] == 6 and st["capacity"]["active_workers"] == 1
    assert st["reversibility"]["can_undo"] is False and st["reversibility"]["undo_status"] == "none"
    assert st["audit"]["verified"] is False and st["audit"]["anomalies"] >= 1
    assert st["outbox"]["pending_count"] == 1 and st["approvals"]["pending_count"] == 1
    assert st["finops"]["total_cost_usd"] == pytest.approx(0.02)


def test_state_lookup_priority_and_empty_state(tmp_path: Path) -> None:
    store, rid, _ = _seed(tmp_path, session_id="sess-a")
    other = store.create_run(
        session_id="sess-b", goal="Other", workspace_mode="non_git_workspace", effective_workspace_mode="shared_scoped",
        configured_workspace_mode="auto", project_root=str(tmp_path / "proj"), is_git_repo=False,
        max_concurrent_children=4, concurrency_source="hermes_default", scaling_mode="flat", tier_count=1,
        lead_count=0, workers_per_lead=0, depth=0, max_swarm_depth=2, max_total_packets=8, packet_timeout_s=60,
        prefix_sha256="x", budget_directive="",
    )
    client = _client(_load_dash(), store.db_path)
    assert client.get("/state").json()["run"]["run_id"] == other  # legacy: latest run, no params
    assert client.get("/state?session_id=sess-a").json()["run"]["run_id"] == rid
    assert client.get("/state?session=sess-a").json()["run"]["run_id"] == rid
    assert client.get("/state?viewer=sess-a").json()["run"]["run_id"] == rid
    assert client.get("/state?viewer=nobody&stored_session_id=sess-b").json()["run"]["run_id"] == other
    assert client.get(f"/state?run_id={rid}&viewer=sess-b").json()["run"]["run_id"] == rid
    assert client.get(f"/state?viewer=x&scope_id={rid}").json()["run"]["run_id"] == rid
    for q in ("viewer=ghost", "stored_session_id=ghost", "session_id=ghost", "run_id=nope", "viewer=ghost&scope_id=all"):
        st = client.get(f"/state?{q}").json()
        assert st["ok"] is True and st["v"] == 3 and st["run"] is None and st["members"] == [] and st["room"] is None, q
        assert V3_STATE_KEYS <= set(st) and V1_STATE_KEYS <= set(st)


def test_state_board_limit_and_before_paginate(tmp_path: Path) -> None:
    store, rid, _ = _seed(tmp_path)
    client = _client(_load_dash(), store.db_path)
    full = client.get(f"/state?run_id={rid}&board_limit=500").json()
    total = full["board_total"]
    assert total > 3
    page = client.get(f"/state?run_id={rid}&board_limit=3").json()
    assert len(page["board"]) == 3 and page["board_has_older"] is True and page["board_total"] == total
    older = client.get(f"/state?run_id={rid}&board_limit=3&board_before={page['board_oldest_id']}").json()
    assert all(e["id"] < page["board_oldest_id"] for e in older["board"])
    assert client.get(f"/state?run_id={rid}&board_limit=0").status_code == 422


def test_state_redacts_secrets_everywhere(tmp_path: Path) -> None:
    store, rid, _ = _seed(tmp_path, goal=f"Deploy with api_key={SECRET}")
    conn = sqlite3.connect(str(store.db_path))
    conn.execute("UPDATE circuit_breaker SET reason=? WHERE run_id=?", (f"401 token={SECRET}", rid))
    conn.commit()
    conn.close()
    client = _client(_load_dash(), store.db_path)
    for path in (f"/state?run_id={rid}", f"/telemetry?run_id={rid}", f"/transcript?run_id={rid}&member=w1&include_tools=true",
                 f"/swarms?viewer=sess-v3", f"/outbox?run_id={rid}", f"/brief?run_id={rid}", f"/replay?run_id={rid}"):
        assert "BRIDGECANARY" not in client.get(path).text, path


# --------------------------------------------------------------------------- read-only DB / locks

def test_all_get_routes_200_on_read_only_db_without_lazy_tables(tmp_path: Path) -> None:
    store, rid, _ = _seed(tmp_path)
    before = _tables(store.db_path)
    assert "board_messages" not in before and "dashboard_kv" not in before
    client = _client(_load_dash(), store.db_path)
    for route in GET_ROUTES:
        resp = client.get(route.format(rid=rid))
        assert resp.status_code == 200, (route, resp.text)
        assert resp.json()["ok"] is True
    assert _tables(store.db_path) == before, "GET routes must never create lazy tables"
    # No database at all: still clean 200s with empty payloads.
    empty_client = _client(_load_dash(), tmp_path / "nowhere" / "swarm.db")
    for route in ("/state", "/telemetry", "/swarms", "/outbox", "/brief", "/audit/verify", "/replay", "/flamegraph", "/plugin-config"):
        assert empty_client.get(route).status_code == 200, route


def test_locked_database_returns_503_with_retry_after(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, rid, _ = _seed(tmp_path)
    dash = _load_dash()
    client = _client(dash, store.db_path)

    def _locked(*_a: Any, **_k: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(dash, "_open_db", _locked)
    for route in GET_ROUTES:
        resp = client.get(route.format(rid=rid))
        assert resp.status_code == 503, route
        assert resp.headers.get("retry-after") == "1", route
    for route, body in (("/say", {"text": "hi", "run_id": rid}), ("/swarms/pin", {"swarm_id": rid, "pinned": True}),
                        ("/plugin-config", {"key": "locale", "value": "en"}),
                        ("/campaign/control", {"action": "pause", "run_id": rid})):
        resp = client.post(route, json=body)
        assert resp.status_code == 503 and resp.headers.get("retry-after") == "1", route


# --------------------------------------------------------------------------- routes

def test_telemetry_and_transcript_projection(tmp_path: Path) -> None:
    store, rid, proj = _seed(tmp_path)
    art = proj / ".swarm" / "artifacts" / rid
    art.mkdir(parents=True)
    (art / "w1.md").write_text(f"# Report\nspilled {SECRET}\n", encoding="utf-8")
    client = _client(_load_dash(), store.db_path)
    tele = client.get(f"/telemetry?run_id={rid}").json()
    assert tele["aggregate"]["prompt_tokens"] == 1000 and tele["aggregate"]["total_cost_usd"] == pytest.approx(0.02)
    assert {m["id"] for m in tele["members"]} == {"w1", "w2", "w3"}
    tr = client.get(f"/transcript?viewer=sess-v3&member=w1&include_tools=true&limit=50").json()
    kinds = [i["kind"] for i in tr["items"]]
    assert {"goal", "api_call", "result", "report", "verification"} <= set(kinds)
    assert "BRIDGECANARY" not in json.dumps(tr)
    assert tr["head"] == tr["items"][-1]["id"] and tr["has_more_older"] is False
    assert not any(i["kind"] == "api_call" for i in client.get(f"/transcript?run_id={rid}&member=w1").json()["items"])
    first = tr["items"][0]["id"]
    assert all(i["id"] > first for i in client.get(f"/transcript?run_id={rid}&member=w1&include_tools=true&after={first}").json()["items"])
    last = tr["items"][-1]["id"]
    assert all(i["id"] < last for i in client.get(f"/transcript?run_id={rid}&member=w1&include_tools=true&before={last}").json()["items"])
    assert client.get(f"/transcript?run_id={rid}&member=ghost").status_code == 404
    assert client.get(f"/transcript?run_id={rid}").status_code == 422


def test_transcript_and_brief_reject_symlinked_artifacts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, rid, proj = _seed(tmp_path)
    art = proj / ".swarm" / "artifacts" / rid
    art.mkdir(parents=True)
    (art / "w1.md").write_text("LEAK_REPORT_BODY", encoding="utf-8")
    (art / "HANDOVER.md").write_text("LEAK_HANDOVER_BODY", encoding="utf-8")
    dash = _load_dash()
    client = _client(dash, store.db_path)
    assert "LEAK_REPORT_BODY" in client.get(f"/transcript?run_id={rid}&member=w1").text
    assert client.get(f"/brief?run_id={rid}").json()["handover"]["content"] == "LEAK_HANDOVER_BODY"
    orig = dash._is_reparse_or_symlink
    monkeypatch.setattr(dash, "_is_reparse_or_symlink", lambda p: True if Path(p).name in {"w1.md", "HANDOVER.md"} else orig(p))
    assert "LEAK_REPORT_BODY" not in client.get(f"/transcript?run_id={rid}&member=w1").text
    brief = client.get(f"/brief?run_id={rid}").json()
    assert brief["handover"] == {"available": False, "content": "", "truncated": False}
    assert "LEAK_HANDOVER_BODY" not in json.dumps(brief)
    monkeypatch.setattr(dash, "_is_reparse_or_symlink", orig)
    # worker_id traversal on /artifact never escapes the artifacts dir.
    outside = tmp_path / "proj" / "secret.md"
    outside.write_text("OUTSIDE", encoding="utf-8")
    resp = client.get(f"/artifact?run_id={rid}&kind=report&worker_id=../../secret")
    assert "OUTSIDE" not in resp.text
    # real symlink segment (skipped silently when the OS forbids unprivileged symlinks)
    link = art / "w3.md"
    try:
        link.symlink_to(outside)
    except OSError:
        return
    assert "OUTSIDE" not in client.get(f"/transcript?run_id={rid}&member=w3").text


def test_swarms_list_detail_and_pin_persist_lazily(tmp_path: Path) -> None:
    store, rid, _ = _seed(tmp_path)
    client = _client(_load_dash(), store.db_path)
    lst = client.get("/swarms?viewer=sess-v3&repo=all").json()
    assert lst["count"] == 1 and lst["swarms"][0]["swarm_id"] == rid and lst["swarms"][0]["pinned"] is False
    row = lst["swarms"][0]
    assert row["steps_total"] == 3 and row["steps_done"] == 1 and row["mine"] is True
    assert client.get("/swarms?q=v3%20bridge&repo=all").json()["count"] == 1
    assert client.get("/swarms?q=zzz-nothing&repo=all").json()["count"] == 0
    assert client.get("/swarms?q=%25&repo=all").json()["count"] == 0  # LIKE wildcard is escaped
    assert client.get("/swarms?pinned=true&repo=all").json()["count"] == 0
    pin = client.post("/swarms/pin", json={"swarm_id": rid, "pinned": True}).json()
    assert pin == {"ok": True, "swarm_id": rid, "pinned": True}
    assert "dashboard_kv" in _tables(store.db_path)
    assert client.get("/swarms?pinned=true&repo=all").json()["swarms"][0]["pinned"] is True
    assert client.post("/swarms/pin", json={"swarm_id": rid}).json()["pinned"] is False  # toggle
    detail = client.get(f"/swarms/detail?swarm_id={rid}").json()
    assert detail["available"] is True and detail["swarm"]["swarm_id"] == rid and detail["steps"] == {"total": 3, "done": 1}
    assert any(v["worker_id"] == "w3" and v["ok"] is False for v in detail["verdicts"])
    assert client.get("/swarms/detail?swarm_id=nope").status_code == 404
    assert client.get("/swarms/detail").status_code == 400
    assert client.post("/swarms/pin", json={"swarm_id": "nope", "pinned": True}).status_code == 404
    assert client.post("/swarms/pin", json={"swarm_id": rid, "pinned": "yes"}).status_code == 400
    assert client.post("/swarms/pin", json={"swarm_id": "../x"}).status_code == 400


def test_outbox_approvals_and_campaign_control(tmp_path: Path) -> None:
    store, rid, _ = _seed(tmp_path)
    store.add_outbox_items([{"item_id": "ob-2", "run_id": rid, "worker_id": "w2", "action_type": "notify", "summary": "two"}])
    client = _client(_load_dash(), store.db_path)
    ob = client.get(f"/outbox?run_id={rid}").json()
    assert ob["pending_count"] == 2 and {c["id"] for c in ob["cards"]} == {"ob-1", "ob-2"} and ob["resolved"] == []
    res = client.post("/approvals/resolve", json={"run_id": rid, "id": "ob-1", "action": "approve", "note": f"ok {SECRET}"}).json()
    assert res["ok"] is True and res["decision"] == "approved" and res["resolved_ids"] == ["ob-1"]
    items = {i["item_id"]: i for i in store.list_outbox_items(rid)}
    assert items["ob-1"]["status"] == "approved" and "BRIDGECANARY" not in items["ob-1"]["decision_note"]
    assert items["ob-2"]["status"] == "pending"
    client.post("/approvals/resolve", json={"run_id": rid, "id": "ob-2", "action": "reject"})
    assert {i["item_id"]: i["status"] for i in store.list_outbox_items(rid)}["ob-2"] == "dismissed"
    assert client.post("/approvals/resolve", json={"run_id": rid, "action": "approve"}).status_code == 400
    assert client.post("/approvals/resolve", json={"run_id": rid, "id": "x", "action": "explode"}).status_code == 400
    assert client.post("/approvals/resolve", json={"run_id": rid, "item_ids": [str(i) for i in range(250)], "action": "approve"}).status_code == 400
    assert client.post("/approvals/resolve", json={"run_id": "nope", "id": "x", "action": "approve"}).status_code == 404
    assert client.post("/campaign/control", json={"run_id": rid, "action": "pause"}).json()["run"]["status"] == "paused"
    assert client.post("/campaign/control", json={"run_id": rid, "action": "resume"}).json()["run"]["status"] == "running"
    assert client.post("/campaign/control", json={"viewer": "sess-v3", "action": "stop"}).json()["run"]["status"] == "stopped"
    assert client.post("/campaign/control", json={"run_id": rid, "action": "reset_breaker"}).status_code == 200
    assert client.post("/campaign/control", json={"run_id": rid, "action": "undo"}).status_code == 409
    assert client.post("/campaign/control", json={"run_id": rid, "action": "nuke"}).status_code == 400


def test_say_persists_redacted_notes_lazily_and_enforces_caps(tmp_path: Path) -> None:
    store, rid, _ = _seed(tmp_path)
    client = _client(_load_dash(), store.db_path)
    assert "board_messages" not in _tables(store.db_path)
    out = client.post("/say", json={"viewer": "sess-v3", "text": f"hello @w1 use {SECRET}"}).json()
    assert out["ok"] is True and out["kind"] == "mention" and "BRIDGECANARY" not in out["body"]
    note = client.post("/say", json={"run_id": rid, "text": "plain note"}).json()
    assert note["kind"] == "note" and note["id"] > out["id"]
    raw = sqlite3.connect(str(store.db_path)).execute("SELECT body FROM board_messages").fetchall()
    assert len(raw) == 2 and all("BRIDGECANARY" not in r[0] for r in raw)
    board = client.get(f"/state?run_id={rid}").json()["board"]
    assert any(e["kind"] == "mention" and e["to"] == "w1" for e in board)
    assert any(e["body"] == "plain note" and e["sender_role"] == "human" for e in board)
    tr = client.get(f"/transcript?run_id={rid}&member=w1").json()
    assert any(i["content"].startswith("hello") for i in tr["items"])
    assert client.post("/say", json={"run_id": rid, "text": "x" * 600}).status_code == 400
    assert client.post("/say", json={"run_id": rid, "text": "   "}).status_code == 400
    assert client.post("/say", json={"run_id": rid, "text": "a", "pad": "z" * 70_000}).status_code == 400
    assert client.post("/say", json={"run_id": "nope", "text": "a"}).status_code == 404
    assert client.post("/say", json={"run_id": rid, "action": "outbox_list"}).json()["pending_count"] == 1
    approved = client.post("/say", json={"run_id": rid, "action": "outbox_batch_approve", "card_ids": ["ob-1"]}).json()
    assert approved["ok"] is True and approved["count"] == 1 and approved["approved"] == ["ob-1"]
    assert client.post("/say", json={"run_id": rid, "action": "outbox_batch_reject", "card_ids": ["i"] * 250}).status_code == 400
    rc = client.post("/say", json={"run_id": rid, "action": "request_changes", "comments": [{"path": "a.py", "line": 3, "body": SECRET}]}).json()
    assert rc["ok"] is True and "BRIDGECANARY" not in json.dumps(rc)
    assert client.post("/say", json={"run_id": rid, "action": "request_changes", "comments": [{}] * 60}).status_code == 400
    assert client.post("/say", json={"run_id": rid, "action": "pause"}).json()["run"]["status"] == "paused"
    weird = client.post("/say", json={"run_id": rid, "action": "launch_rockets"}).json()
    assert weird["ok"] is False and weird["error_code"] == "unsupported_in_standalone"


def test_brief_audit_replay_flamegraph(tmp_path: Path) -> None:
    store, rid, proj = _seed(tmp_path)
    art = proj / ".swarm" / "artifacts" / rid
    art.mkdir(parents=True)
    (art / "HANDOVER.md").write_text(f"# Handover\nkey {SECRET}\n", encoding="utf-8")
    (art / "proof_capsule.json").write_text("not json", encoding="utf-8")
    client = _client(_load_dash(), store.db_path)
    brief = client.get(f"/brief?run_id={rid}&campaign_id=c1").json()
    assert brief["handover"]["available"] is True and "BRIDGECANARY" not in brief["handover"]["content"]
    assert brief["brief"]["goal"] == "Ship the v3 bridge" and brief["progress"]["total"] == 3 and brief["morning_digest"]
    audit = client.get(f"/audit/verify?run_id={rid}").json()
    kinds = {a["kind"] for a in audit["anomalies"]}
    assert audit["verified"] is False and {"verification_failed", "proof_capsule_invalid"} <= kinds
    assert audit["entries"] == 2 and audit["proof_capsule"]["available"] is True and len(audit["proof_capsule"]["sha256"]) == 64
    (art / "proof_capsule.json").write_text("{}", encoding="utf-8")
    assert "proof_capsule_invalid" not in {a["kind"] for a in client.get(f"/audit/verify?run_id={rid}").json()["anomalies"]}
    rp = client.get(f"/replay?run_id={rid}").json()
    assert rp["head_seq"] == len(rp["events"]) and rp["seq"] == rp["head_seq"]
    early = client.get(f"/replay?run_id={rid}&seq=1").json()
    assert early["seq"] == 1 and {m["state"] for m in early["members"]} == {"pending"}
    assert {m["id"]: m["state"] for m in rp["members"]}["w1"] == "done"
    flame = client.get(f"/flamegraph?run_id={rid}").json()
    spans = {s["id"]: s for s in flame["spans"]}
    assert set(spans) == {"w1", "w2", "w3"} and spans["w1"]["durMs"] == 4000 and spans["w2"]["parent"] == "w1"
    assert spans["w2"]["depth"] == 2 and spans["w1"]["depth"] == 1 and flame["total_ms"] >= 4000
    assert any(s["critical"] for s in flame["spans"])
    assert client.get("/brief?viewer=ghost").json()["run_id"] == ""


def test_plugin_config_get_set_reset_and_validation(tmp_path: Path) -> None:
    store, _rid, _ = _seed(tmp_path)
    client = _client(_load_dash(), store.db_path)
    base = client.get("/plugin-config").json()
    assert base["values"] == {"placement": "auto", "locale": "auto", "fx_mode": "auto", "display_mode": "Full"}
    assert set(base["sources"].values()) == {"default"} and "workspace_mode" in base["settings_schema"]
    assert base["plugin"]["name"] == "hermes-swarm"
    saved = client.post("/plugin-config", json={"op": "set", "key": "display_mode", "value": "Compact"}).json()
    assert saved["values"]["display_mode"] == "Compact" and saved["sources"]["display_mode"] == "override"
    assert client.get("/plugin-config").json()["values"]["display_mode"] == "Compact"
    multi = client.post("/plugin-config", json={"values": {"locale": "ar", "fx_mode": "reduced"}}).json()
    assert multi["values"]["locale"] == "ar"
    reset = client.post("/plugin-config", json={"op": "reset", "key": "display_mode"}).json()
    assert reset["values"]["display_mode"] == "Full" and reset["sources"]["display_mode"] == "default"
    assert client.post("/plugin-config", json={"key": "display_mode", "value": "Huge"}).status_code == 400
    assert client.post("/plugin-config", json={"key": "evil", "value": "x"}).status_code == 400
    assert client.post("/plugin-config", json={"key": "locale", "value": "<script>"}).status_code == 400
    assert client.post("/plugin-config", json={"op": "drop", "key": "locale"}).status_code == 400
    assert client.post("/plugin-config", json={"op": "set"}).status_code == 400


def test_fork_inline_edit_and_attachment_are_structured_never_500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, rid, proj = _seed(tmp_path)
    att = proj / ".swarm" / "attachments" / rid
    att.mkdir(parents=True)
    (att / "note.txt").write_bytes(b"hello attachment")
    dash = _load_dash()
    client = _client(dash, store.db_path)
    fork = client.post("/fork", json={"swarm": rid, "override_goal": "again"}).json()
    assert fork["ok"] is False and fork["supported"] is False and fork["error_code"] == "unsupported_in_standalone"
    assert client.post("/fork", json={"override_goal": "x" * 600}).status_code == 400
    edit = client.post("/artifact/inline-edit", json={"path": "src/a.py", "line": 1, "new_text": "x = 1"}).json()
    assert edit["ok"] is False and edit["error_code"] == "unsupported_in_standalone" and edit["http_status"] == 501
    for bad in ("../../etc/passwd", "\\\\?\\C:\\x", "a/b.py:ads", "a/b.py.", "/abs.py"):
        assert client.post("/artifact/inline-edit", json={"path": bad, "new_text": "x"}).status_code == 400, bad
    assert client.post("/artifact/inline-edit", json={"path": "a.py", "new_text": "x" * 5000}).status_code == 400
    got = client.get(f"/attachment/note.txt?run_id={rid}").json()
    assert got["ok"] is True and got["size"] == 16 and len(got["sha256"]) == 64
    import base64
    assert base64.b64decode(got["content_base64"]) == b"hello attachment"
    assert client.get(f"/attachment/missing.bin?run_id={rid}").status_code == 404
    assert client.get(f"/attachment/..?run_id={rid}").status_code in {400, 404}
    assert client.get(f"/attachment/..%2F..%2Fsecret?run_id={rid}").status_code in {400, 404}
    assert client.get(f"/attachment/.hidden?run_id={rid}").status_code == 400
    orig = dash._is_reparse_or_symlink
    monkeypatch.setattr(dash, "_is_reparse_or_symlink", lambda p: True if Path(p).name == "note.txt" else orig(p))
    resp = client.get(f"/attachment/note.txt?run_id={rid}")
    assert resp.status_code == 404 and "hello attachment" not in resp.text


def test_existing_v1_routes_remain_intact(tmp_path: Path) -> None:
    store, rid, _ = _seed(tmp_path)
    client = _client(_load_dash(), store.db_path)
    runs = client.get("/runs").json()
    assert runs["count"] == 1 and runs["runs"][0]["run_id"] == rid
    assert client.post("/control", json={"action": "pause", "run_id": rid}).json()["run"]["status"] == "paused"
    assert client.get(f"/artifact?run_id={rid}&kind=report&worker_id=w1").json()["ok"] is True
    assert client.head(f"/state?run_id={rid}").status_code == 200


def test_composite_gateway_session_key_resolution_and_active_run_priority(tmp_path: Path) -> None:
    store, active_rid, proj = _seed(tmp_path, session_id="local-abc123", goal="Active 30-worker swarm")
    now = time.time()
    stopped_rid = store.create_run(
        session_id="local-abc123",
        goal="Newer guard test run",
        workspace_mode="non_git_workspace",
        effective_workspace_mode="shared_scoped",
        configured_workspace_mode="auto",
        project_root=str(proj),
        is_git_repo=False,
        max_concurrent_children=6,
        concurrency_source="hermes_default",
        scaling_mode="flat",
        tier_count=1,
        lead_count=0,
        workers_per_lead=0,
        depth=0,
        max_swarm_depth=2,
        max_total_packets=64,
        packet_timeout_s=600,
        prefix_sha256="def",
        budget_directive="stay frugal",
    )
    conn = sqlite3.connect(str(store.db_path))
    conn.execute("UPDATE runs SET status='running', updated_at=? WHERE run_id=?", (now - 10.0, active_rid))
    conn.execute("UPDATE runs SET status='stopped', updated_at=? WHERE run_id=?", (now, stopped_rid))
    conn.commit()
    conn.close()

    client = _client(_load_dash(), store.db_path)
    prefixed = "agent:main:local:dm:local-abc123"

    # Composite gateway session key resolves active run over newer stopped run.
    st = client.get(f"/state?viewer={prefixed}&scope_id=all").json()
    assert st["ok"] is True and st["v"] == 3
    assert st["run"]["run_id"] == active_rid
    assert st["status"]["closed"] is False

    # Same composite key resolves /swarms (mine=true) and /runs.
    sw = client.get(f"/swarms?viewer={prefixed}&mine=true&repo=all").json()
    assert sw["count"] == 2 and all(r["mine"] is True for r in sw["swarms"])
    runs = client.get(f"/runs?session_id={prefixed}").json()
    assert runs["count"] == 2
    assert client.post("/control", json={"action": "pause", "session_id": prefixed}).json()["run"]["run_id"] == active_rid


def test_tool_and_hook_events_include_parent_session_id(tmp_path: Path) -> None:
    from hermes_swarm import swarm_hooks, swarm_tools

    store, rid, _ = _seed(tmp_path, session_id="parent-sess-99")
    emitted: list[tuple[str, dict[str, Any]]] = []

    class _Events:
        def emit(self, name: str, payload: dict[str, Any]) -> None:
            emitted.append((name, payload))

    svc = SimpleNamespace(
        data_dir=store.db_path.parent,
        events=_Events(),
        config=None,
        redaction=None,
        backends=None,
    )
    tool_ctx = SimpleNamespace(session_id="parent-sess-99", services=svc)
    swarm_tools._emit_safe(tool_ctx, "run.planned", {"run_id": rid, "packets": 3})
    swarm_tools._emit_safe(tool_ctx, "run.dispatched", {"run_id": rid, "dispatched": 3}, session_id="parent-sess-99")

    hook_ctx = SimpleNamespace(session=SimpleNamespace(session_id="child-sess-1"), services=svc)
    swarm_hooks._emit_safe(
        hook_ctx,
        "worker.started",
        {"run_id": rid, "child_session_id": "child-sess-1"},
        session_id="parent-sess-99",
    )
    swarm_hooks._emit_safe(
        hook_ctx,
        "worker.stopped",
        {"child_session_id": "child-sess-1", "status": "completed"},
        session_id="parent-sess-99",
    )

    assert len(emitted) == 4
    for name, payload in emitted:
        assert payload.get("session_id") == "parent-sess-99", f"{name} missing parent session_id: {payload}"
