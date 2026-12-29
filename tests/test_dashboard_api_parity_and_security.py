"""Red-Before-Green parity, security, and concurrency tests for standalone dashboard/plugin_api.py."""

from __future__ import annotations

import ast
import concurrent.futures
import importlib.util
import json
import sqlite3
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_swarm import swarm_store, swarm_workspace

REPO_ROOT = Path(__file__).resolve().parents[1]
DASH_PATH = REPO_ROOT / "dashboard" / "plugin_api.py"


def _load_dashboard_module():
    spec = importlib.util.spec_from_file_location("swarm_dash_v105_test", DASH_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_client(dash_mod, db_path: Path) -> TestClient:
    app = FastAPI()
    fake_svc = SimpleNamespace(
        plugin_id="hermes-swarm",
        services=SimpleNamespace(data_dir=db_path.parent),
    )
    app.include_router(dash_mod.SwarmDashboardBackend(db_path=db_path).build_router(fake_svc))
    return TestClient(app)


def _seed_run(
    store: swarm_store.SwarmStore,
    project_root: Path,
    *,
    session_id: str = "sess-parity",
    effective_mode: str = "shared_scoped",
    workspace_mode: str = "non_git_workspace",
    is_git_repo: bool = False,
) -> tuple[str, str]:
    rid = store.create_run(
        session_id=session_id,
        goal="Parity check run",
        workspace_mode=workspace_mode,
        effective_workspace_mode=effective_mode,
        configured_workspace_mode="auto",
        project_root=str(project_root),
        is_git_repo=is_git_repo,
        max_concurrent_children=10,
        concurrency_source="hermes_default",
        scaling_mode="flat",
        tier_count=1,
        lead_count=0,
        workers_per_lead=0,
        depth=0,
        max_swarm_depth=2,
        max_total_packets=64,
        packet_timeout_s=600,
        prefix_sha256="deadbeef",
        budget_directive="keep prefix stable",
    )
    store.add_packets(rid, [{"worker_id": "w1", "role": "coder", "goal": "Edit a.txt", "owned_paths": ["a.txt"]}])
    pkts = store.list_packets(rid)
    return rid, str(pkts[0]["packet_id"])


def test_dashboard_api_has_zero_bare_rollbacks_and_busy_timeout_10000() -> None:
    src = DASH_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(DASH_PATH))

    bare_rollbacks: list[int] = []
    safe_rollback_ranges: list[tuple[int, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_safe_rollback":
            safe_rollback_ranges.append((node.lineno, node.end_lineno or node.lineno))

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "execute"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
                and node.args[0].value.strip().upper().startswith("ROLLBACK")
            ):
                in_safe = any(start <= node.lineno <= end for start, end in safe_rollback_ranges)
                if not in_safe:
                    bare_rollbacks.append(node.lineno)

    assert bare_rollbacks == [], f"Found bare ROLLBACK execute() calls at lines: {bare_rollbacks}"
    dash = _load_dashboard_module()
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "t.db"
        sqlite3.connect(str(db)).close()
        for ro in (True, False):
            conn = dash._open_db(db, read_only=ro)
            assert conn is not None
            try:
                val = int(conn.execute("PRAGMA busy_timeout").fetchone()[0])
                assert val >= 10000, f"Expected PRAGMA busy_timeout >= 10000 (read_only={ro}), got {val}"
            finally:
                conn.close()
    assert "busy_timeout=5000" not in src, "dashboard/plugin_api.py must not downgrade busy_timeout to 5000"


def test_dashboard_api_remains_standalone_without_swarm_imports() -> None:
    src = DASH_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(DASH_PATH))
    forbidden: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if "swarm_" in alias.name or alias.name == "hermes_swarm":
                    forbidden.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if "swarm_" in mod or mod == "hermes_swarm":
                forbidden.append(mod)
    assert forbidden == []


def test_artifact_rejects_symlink_and_streams_bounded_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("TOP_SECRET_VALUE", encoding="utf-8")

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    store = swarm_store.SwarmStore(data_dir / "swarm.db")
    rid, _ = _seed_run(store, proj)

    art_dir = proj / ".swarm" / "artifacts" / rid
    art_dir.mkdir(parents=True)

    # Oversized artifact must still be bounded via stream read(MAX+1), not unbounded read_bytes().
    src = DASH_PATH.read_text(encoding="utf-8")
    assert "read_bytes()" not in src, "/artifact must use bounded stream read(MAX + 1), never read_bytes()"

    oversized = art_dir / "HANDOVER.md"
    oversized.write_bytes(b"A" * 80_000)

    dash = _load_dashboard_module()
    client = _make_client(dash, store.db_path)

    r_big = client.get(f"/artifact?run_id={rid}&kind=handover")
    assert r_big.status_code == 200
    assert r_big.json()["truncated"] is True
    assert len(r_big.json()["content"]) == 65_536

    # Symlink target inside artifacts dir must be rejected (404), never followed.
    sym_target = art_dir / "proof_capsule.json"
    try:
        sym_target.symlink_to(outside)
    except OSError:
        # Unprivileged Windows fallback: verify symlink guard rejects via monkeypatched is_symlink()
        # and still blocks parent-segment symlinks without leaking file contents.
        sym_target.write_text("TOP_SECRET_VALUE", encoding="utf-8")
        orig_is_sym = dash._is_reparse_or_symlink
        monkeypatch.setattr(
            dash,
            "_is_reparse_or_symlink",
            lambda p: True if Path(p).name == "proof_capsule.json" else orig_is_sym(p),
        )
        r_sym = client.get(f"/artifact?run_id={rid}&kind=proof")
        assert r_sym.status_code == 404
        assert "TOP_SECRET_VALUE" not in r_sym.text
        monkeypatch.setattr(
            dash,
            "_is_reparse_or_symlink",
            lambda p: True if Path(p).name == rid else orig_is_sym(p),
        )
        r_parent = client.get(f"/artifact?run_id={rid}&kind=handover")
        assert r_parent.status_code == 404
        assert "AAAA" not in r_parent.text
        return
    r_sym = client.get(f"/artifact?run_id={rid}&kind=proof")
    assert r_sym.status_code == 404
    assert "TOP_SECRET_VALUE" not in r_sym.text

    # Symlink parent directory (.swarm/artifacts/<rid>) must also be rejected.
    proj2 = tmp_path / "proj2"
    proj2.mkdir()
    rid2, _ = _seed_run(store, proj2, session_id="sess-sym-parent")
    outside_dir = tmp_path / "outside_art"
    outside_dir.mkdir()
    (outside_dir / "HANDOVER.md").write_text("LEAKED_PARENT", encoding="utf-8")
    parent_link = proj2 / ".swarm" / "artifacts" / rid2
    parent_link.parent.mkdir(parents=True)
    parent_link.symlink_to(outside_dir, target_is_directory=True)
    r_parent = client.get(f"/artifact?run_id={rid2}&kind=handover")
    assert r_parent.status_code == 404
    assert "LEAKED_PARENT" not in r_parent.text


def test_state_returns_http_503_on_sqlite_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    store = swarm_store.SwarmStore(data_dir / "swarm.db")
    rid, _ = _seed_run(store, proj)

    dash = _load_dashboard_module()

    def _raise_locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(dash, "_open_db", _raise_locked)
    client = _make_client(dash, store.db_path)

    resp = client.get(f"/state?run_id={rid}")
    assert resp.status_code == 503, f"Expected HTTP 503 on locked DB, got {resp.status_code}: {resp.text}"


def test_state_returns_http_503_on_locked_query_not_200_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    store = swarm_store.SwarmStore(data_dir / "swarm.db")
    rid, _ = _seed_run(store, proj)

    dash = _load_dashboard_module()

    class _LockedQueryConn:
        in_transaction = False
        row_factory = None

        def execute(self, *_args, **_kwargs):
            raise sqlite3.OperationalError("database is locked")

        def close(self):
            pass

    monkeypatch.setattr(dash, "_open_db", lambda *_a, **_kw: _LockedQueryConn())
    client = _make_client(dash, store.db_path)

    resp = client.get(f"/state?run_id={rid}")
    assert resp.status_code == 503, f"Expected HTTP 503 on locked query, got {resp.status_code}: {resp.text}"


def test_state_schema_parity_with_store_build_state_payload(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    store = swarm_store.SwarmStore(data_dir / "swarm.db")
    rid, pid = _seed_run(store, proj)
    store.update_packet(
        pid,
        route_label="fast",
        route_backend="model_map",
        model="demo/model",
        provider="openrouter",
    )
    store.save_refusal_resolution(
        rid,
        {"action": "retry_default_route", "reason": "route unavailable"},
    )
    store.save_circuit_breaker(
        rid,
        {
            "tripped": True,
            "category": "transient_capacity",
            "reason": "HTTP 429 cooldown",
            "retry_after_s": 60.0,
            "retry_after_until": 0.0,
            "adaptive_concurrency": 4,
            "consecutive_failures": 1,
            "consecutive_successes": 0,
        },
    )

    store_payload = store.build_state_payload(run_id=rid)
    dash = _load_dashboard_module()
    client = _make_client(dash, store.db_path)
    api_resp = client.get(f"/state?run_id={rid}")
    assert api_resp.status_code == 200
    api_payload = api_resp.json()

    assert set(store_payload.keys()) <= set(api_payload.keys()), (
        f"Missing top-level keys in /state: {set(store_payload.keys()) - set(api_payload.keys())}"
    )
    assert set(store_payload["run"].keys()) == set(api_payload["run"].keys())
    assert set(store_payload["scaling"].keys()) == set(api_payload["scaling"].keys())
    assert set(store_payload["workspace"].keys()) == set(api_payload["workspace"].keys())
    assert set(store_payload["telemetry"].keys()) == set(api_payload["telemetry"].keys())
    assert set(store_payload["circuit_breaker"].keys()) == set(api_payload["circuit_breaker"].keys())
    assert set(store_payload["workers"][0].keys()) <= set(api_payload["workers"][0].keys())
    assert api_payload["refusal_resolution"]["action"] == "retry_default_route"
    # Cooldown expiry fallback when retry_after_until == 0.
    conn = sqlite3.connect(str(store.db_path))
    conn.execute("UPDATE circuit_breaker SET updated_at=? WHERE run_id=?", (time.time() - 120.0, rid))
    conn.commit()
    conn.close()
    expired = client.get(f"/state?run_id={rid}").json()
    assert expired["circuit_breaker"]["tripped"] is False
    assert expired["circuit_breaker"]["retry_after_s"] == 0.0


def test_control_payload_caps_and_redacted_500_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    store = swarm_store.SwarmStore(data_dir / "swarm.db")
    rid, _ = _seed_run(store, proj)

    dash = _load_dashboard_module()
    client = _make_client(dash, store.db_path)

    r_ids = client.post(
        "/control",
        json={"action": "approve_outbox", "run_id": rid, "item_ids": [f"id-{i}" for i in range(250)]},
    )
    assert r_ids.status_code in {400, 422}

    r_note = client.post(
        "/control",
        json={"action": "approve_outbox", "run_id": rid, "note": "x" * 600},
    )
    assert r_note.status_code in {400, 422}

    secret_canary = "sk-" + "proj-" + "CANARYSECRET" + ("9" * 12)

    class _BoomConn:
        in_transaction = False
        row_factory = None

        def execute(self, *_args, **_kwargs):
            raise sqlite3.DatabaseError(f"corrupt page near token={secret_canary}")

        def close(self):
            pass

    monkeypatch.setattr(dash, "_open_db", lambda *_a, **_kw: _BoomConn())
    r_500 = client.post("/control", json={"action": "pause", "run_id": rid})
    assert r_500.status_code == 500
    assert secret_canary not in r_500.text


def test_control_concurrent_double_undo_race_allows_only_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    store = swarm_store.SwarmStore(data_dir / "swarm.db")
    rid, _ = _seed_run(store, proj, effective_mode="isolated_copy")
    store.update_run_integration(rid, undo_status="available")

    dash = _load_dashboard_module()
    undo_calls = 0
    undo_lock = threading.Lock()
    entered = threading.Event()
    release = threading.Event()

    def _slow_undo(_row, _rid, **_kwargs):
        nonlocal undo_calls
        with undo_lock:
            undo_calls += 1
        entered.set()
        release.wait(timeout=2.0)
        return True, "ok"

    monkeypatch.setattr(dash, "_standalone_undo", _slow_undo)
    client = _make_client(dash, store.db_path)

    def _call_undo():
        return client.post("/control", json={"action": "undo", "run_id": rid}).status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_call_undo)
        assert entered.wait(timeout=2.0)
        f2 = pool.submit(_call_undo)
        time.sleep(0.15)
        release.set()
        statuses = sorted([f1.result(timeout=5), f2.result(timeout=5)])

    assert statuses == [200, 409], f"Expected exactly one undo to succeed, got {statuses}"
    assert undo_calls == 1, f"Expected _standalone_undo invoked once, got {undo_calls}"


def test_standalone_undo_rejects_traversal_ads_device_prefix_and_drift(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    store = swarm_store.SwarmStore(data_dir / "swarm.db")
    rid, pid = _seed_run(store, proj, effective_mode="isolated_copy")
    store.update_run_integration(rid, undo_status="available")

    outside = tmp_path / "victim.txt"
    outside.write_text("KEEP_ME", encoding="utf-8")

    backup_dir = proj / ".swarm" / "backups" / rid
    backup_dir.mkdir(parents=True)
    manifest = backup_dir / "_backup_manifest.json"

    dash = _load_dashboard_module()
    client = _make_client(dash, store.db_path)

    bad_paths = [
        "../victim.txt",
        r"\\?\C:\Windows\System32\drivers\etc\hosts",
        r"\\.\pipe\evil",
        r"\\?\UNC\server\share\file.txt",
        "notes/file.txt:hidden",
        "notes/trailing.",
        "notes/trailing ",
    ]
    for bad in bad_paths:
        manifest.write_text(json.dumps({"saved": [bad], "created": []}), encoding="utf-8")
        resp = client.post("/control", json={"action": "undo", "run_id": rid})
        assert resp.status_code == 409, f"Expected 409 for tampered manifest path {bad!r}, got {resp.status_code}"
        assert outside.read_text(encoding="utf-8") == "KEEP_ME"

    # SHA-256 post-integrate drift blocks destructive restore.
    target = proj / "a.txt"
    target.write_text("integrated-v2\n", encoding="utf-8")
    integrated_hash = swarm_workspace._sha256_file(target)
    (backup_dir / "a.txt").write_text("baseline-v1\n", encoding="utf-8")
    manifest.write_text(
        json.dumps({"saved": ["a.txt"], "created": [], "post_hashes": {"a.txt": integrated_hash}}),
        encoding="utf-8",
    )
    # Simulate user editing the file AFTER integration.
    target.write_text("user-edit-after-integrate\n", encoding="utf-8")
    resp_drift = client.post("/control", json={"action": "undo", "run_id": rid})
    assert resp_drift.status_code == 409, f"Expected 409 on SHA-256 drift, got {resp_drift.status_code}"
    assert target.read_text(encoding="utf-8") == "user-edit-after-integrate\n"

    # Also verify Git undo accepts 64-char SHA-256 hex refs and uses clean env.
    repo = tmp_path / "gitrepo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
    src = DASH_PATH.read_text(encoding="utf-8")
    assert "{7,64}" in src, "_standalone_undo must accept 64-char SHA-256 Git refs"
    assert "_clean_git_env" in src, "_standalone_undo must use _clean_git_env"
    assert "CREATE_NO_WINDOW" in src, "_standalone_undo must pass CREATE_NO_WINDOW on Windows"


def test_control_stop_clears_armed_session(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    store = swarm_store.SwarmStore(data_dir / "swarm.db")
    rid, _ = _seed_run(store, proj, session_id="sess-armed")
    store.arm_session("sess-armed", "Do something big")
    assert store.get_armed_goal("sess-armed") == "Do something big"

    dash = _load_dashboard_module()
    client = _make_client(dash, store.db_path)
    resp = client.post("/control", json={"action": "stop", "run_id": rid})
    assert resp.status_code == 200
    assert resp.json()["run"]["status"] == "stopped"
    assert store.get_armed_goal("sess-armed") is None


def test_control_outbox_note_redacted_and_undo_branch_parity_and_state_child_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = tmp_path / "gitproj"
    proj.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=str(proj), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=str(proj), check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(proj), check=True)
    (proj / "a.txt").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=str(proj), check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=str(proj), check=True, capture_output=True)
    base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(proj), text=True).strip()
    (proj / "a.txt").write_text("merged\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=str(proj), check=True)
    subprocess.run(["git", "commit", "-m", "merge"], cwd=str(proj), check=True, capture_output=True)
    post_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(proj), text=True).strip()

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    store = swarm_store.SwarmStore(data_dir / "swarm.db")
    rid, pid = _seed_run(store, proj, effective_mode="git_worktree", is_git_repo=True)
    store.update_run_integration(rid, pre_integrate_ref=base_sha, post_integrate_ref=post_sha, undo_status="available")
    store.update_packet(pid, status="integrated", branch_name="swarm/deleted-branch")
    store.add_outbox_items(
        [{"item_id": "ob-ver-1", "run_id": rid, "worker_id": "w1", "action_type": "notify", "summary": "Send ping"}]
    )

    dash = _load_dashboard_module()
    client = _make_client(dash, store.db_path)

    # Defect 6: outbox decision_note is redacted (including _-prefixed token & npm_ token).
    sk_canary = "prefix_" + "sk-" + "ant-" + ("Z" * 24)
    npm_canary = "npm" + "_" + ("Q" * 24)
    resp_ob = client.post(
        "/control",
        json={"action": "approve_outbox", "run_id": rid, "note": f"ok {sk_canary} {npm_canary}"},
    )
    assert resp_ob.status_code == 200
    items = store.list_outbox_items(rid)
    assert items[0]["decision_note"]
    assert ("Z" * 24) not in items[0]["decision_note"]
    assert ("Q" * 24) not in items[0]["decision_note"]
    assert "<redacted>" in items[0]["decision_note"]

    # Defect 5b: sqlite3.Error before undo applies resets undo_status back to 'available'.
    def _boom_undo(*args: Any, **kwargs: Any) -> tuple[bool, str]:
        raise sqlite3.DatabaseError("synthetic db failure")

    orig_undo = dash._standalone_undo
    monkeypatch.setattr(dash, "_standalone_undo", _boom_undo)
    resp_fail = client.post("/control", json={"action": "undo", "run_id": rid})
    assert resp_fail.status_code == 409
    assert store.get_run(rid)["undo_status"] == "available"

    # Defect 5a: Git undo marks integrated packet with deleted branch as 'reverted'.
    monkeypatch.setattr(dash, "_standalone_undo", orig_undo)
    resp_undo = client.post("/control", json={"action": "undo", "run_id": rid})
    assert resp_undo.status_code == 200
    assert store.get_run(rid)["undo_status"] == "undone"
    assert store.get_packet(rid, "w1")["status"] == "reverted"

    # Defect 8b: /state child_rows fallback includes parity telemetry/timing keys.
    rid2 = store.create_run(
        session_id="sess-child-fallback",
        goal="Child fallback parity",
        workspace_mode="non_git",
        effective_workspace_mode="shared_scoped",
        configured_workspace_mode="auto",
        project_root=str(proj),
        is_git_repo=False,
        max_concurrent_children=4,
        concurrency_source="hermes_default",
        scaling_mode="flat",
        tier_count=1,
        lead_count=0,
        workers_per_lead=0,
        depth=0,
        max_swarm_depth=2,
        max_total_packets=16,
        packet_timeout_s=300,
        prefix_sha256="abc",
        budget_directive="flat",
    )
    store.record_child_started(
        child_session_id="c-fb-1",
        parent_session_id="sess-child-fallback",
        child_subagent_id="sub-fb-1",
        role="worker",
        run_id=rid2,
        worker_id="cw1",
        packet_id="cp1",
    )
    st = client.get(f"/state?run_id={rid2}").json()
    assert len(st["workers"]) == 1
    w = st["workers"][0]
    for k in (
        "packet_id",
        "steps",
        "prompt_tokens",
        "cached_tokens",
        "completion_tokens",
        "cache_hit_pct",
        "wave",
        "depends_on",
        "packet_kind",
        "started_at",
        "finished_at",
    ):
        assert k in w, f"Missing parity key {k!r} in child_rows fallback worker"
    assert w["packet_id"] == "cp1"
