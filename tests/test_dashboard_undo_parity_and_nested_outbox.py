"""Red-Before-Green dashboard parity tests: undo post-status + nested-run outbox projection.

Task 1 mirrors the swarm_control undo semantics (post-undo status 'running',
'stopped' preserved) in standalone REST /control. Task 2 mirrors the store's
nested-run outbox projection (run + descendant runs via parent_run_id) in the
dashboard /state, /outbox, and /control decision surfaces.
"""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_swarm import swarm_store

REPO_ROOT = Path(__file__).resolve().parents[1]
DASH_PATH = REPO_ROOT / "dashboard" / "plugin_api.py"


def _load_dashboard_module():
    spec = importlib.util.spec_from_file_location("swarm_dash_undo_nested_test", DASH_PATH)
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


def _base_run_kwargs(project_root: Path, **overrides) -> dict:
    kwargs = dict(
        session_id="sess-undo-nested",
        goal="Dashboard parity run",
        workspace_mode="non_git_workspace",
        effective_workspace_mode="shared_scoped",
        configured_workspace_mode="auto",
        project_root=str(project_root),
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
    kwargs.update(overrides)
    return kwargs


def _seed_git_undo_run(store: swarm_store.SwarmStore, proj: Path) -> str:
    """Git run with a real pre/post integrate pair so _standalone_undo can apply."""
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(proj), capture_output=True, text=True, check=True).stdout.strip()
    (proj / "a.txt").write_text("merged\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=str(proj), check=True)
    subprocess.run(["git", "commit", "-m", "merge"], cwd=str(proj), check=True, capture_output=True)
    post = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(proj), capture_output=True, text=True, check=True).stdout.strip()
    rid = store.create_run(**_base_run_kwargs(proj, effective_workspace_mode="git_worktree", is_git_repo=True))
    store.update_run_integration(rid, pre_integrate_ref=base, post_integrate_ref=post, undo_status="available")
    store.add_packets(rid, [{"worker_id": "w1", "role": "coder", "goal": "Edit a.txt", "owned_paths": ["a.txt"]}])
    pkt = store.list_packets(rid)[0]
    store.update_packet(str(pkt["packet_id"]), status="integrated", branch_name="swarm/gone-branch")
    return rid


def _git_repo(tmp_path: Path, name: str) -> Path:
    proj = tmp_path / name
    proj.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=str(proj), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=str(proj), check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(proj), check=True)
    (proj / "a.txt").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=str(proj), check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=str(proj), check=True, capture_output=True)
    return proj


# ---------------------------------------------------------------------------
# Task 1: undo post-status parity with the swarm_control path
# ---------------------------------------------------------------------------


def test_dashboard_control_undo_returns_run_to_running_so_coordinator_can_continue(tmp_path: Path) -> None:
    """Red-before-green: dashboard undo must return the run to 'running' (not the
    hardcoded 'paused') so the coordinator can continue without a forced resume."""
    proj = _git_repo(tmp_path, "gitproj_undo_running")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    store = swarm_store.SwarmStore(data_dir / "swarm.db")
    rid = _seed_git_undo_run(store, proj)

    dash = _load_dashboard_module()
    client = _make_client(dash, store.db_path)
    resp = client.post("/control", json={"action": "undo", "run_id": rid})
    assert resp.status_code == 200
    assert store.get_run(rid)["status"] == "running", (
        f"dashboard undo left run status {store.get_run(rid)['status']!r}; control path returns 'running'"
    )
    assert store.get_run(rid)["undo_status"] == "undone"
    assert resp.json()["run"]["status"] == "running"


def test_dashboard_control_undo_preserves_stopped_run_status(tmp_path: Path) -> None:
    """Undo must not resurrect a deliberately stopped run: 'stopped' is terminal."""
    proj = _git_repo(tmp_path, "gitproj_undo_stopped")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    store = swarm_store.SwarmStore(data_dir / "swarm.db")
    rid = _seed_git_undo_run(store, proj)

    dash = _load_dashboard_module()
    client = _make_client(dash, store.db_path)
    stop = client.post("/control", json={"action": "stop", "run_id": rid})
    assert stop.status_code == 200
    assert store.get_run(rid)["status"] == "stopped"
    resp = client.post("/control", json={"action": "undo", "run_id": rid})
    assert resp.status_code == 200
    assert store.get_run(rid)["status"] == "stopped", (
        f"dashboard undo resurrected a stopped run as {store.get_run(rid)['status']!r}"
    )
    assert store.get_run(rid)["undo_status"] == "undone"


# ---------------------------------------------------------------------------
# Task 2: nested-run outbox projection at parent runs (mirror of ae939d6)
# ---------------------------------------------------------------------------


def test_dashboard_state_surfaces_nested_outbox_at_parent_and_approve_is_effective(tmp_path: Path) -> None:
    """Red-before-green: outbox items staged under a nested SUB-run must surface at
    ancestor runs in /state, and /control approve_outbox at the parent must decide them."""
    proj = tmp_path / "proj"
    proj.mkdir()
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    store = swarm_store.SwarmStore(data_dir / "swarm.db")
    pid = store.create_run(**_base_run_kwargs(proj, session_id="sess-nested-p"))
    cid = store.create_run(**_base_run_kwargs(proj, session_id="sess-nested-c", parent_run_id=pid))
    gid = store.create_run(**_base_run_kwargs(proj, session_id="sess-nested-g", parent_run_id=cid))
    store.add_outbox_items(
        [{"item_id": "ob-nested-1", "run_id": gid, "worker_id": "w1", "action_type": "deploy", "summary": "Restart service after review"}]
    )

    dash = _load_dashboard_module()
    client = _make_client(dash, store.db_path)

    # Top-level parent and intermediate coordinator both surface the nested item.
    p_state = client.get(f"/state?run_id={pid}").json()
    assert p_state["run"]["outbox_pending_count"] == 1, (
        f"parent /state shows outbox_pending_count={p_state['run']['outbox_pending_count']}; expected nested item 1"
    )
    assert p_state["outbox_pending"][0]["item_id"] == "ob-nested-1"
    assert p_state["outbox_pending"][0]["run_id"] == gid  # items keep their originating run_id
    c_state = client.get(f"/state?run_id={cid}").json()
    assert c_state["run"]["outbox_pending_count"] == 1

    # The /outbox tray is scope-aware too.
    ob = client.get(f"/outbox?run_id={pid}").json()
    assert ob["pending_count"] == 1
    assert ob["cards"][0]["item_id"] == "ob-nested-1"

    # approve_outbox at the parent is effective over descendant items (no item_ids).
    dec = client.post("/control", json={"action": "approve_outbox", "run_id": pid})
    assert dec.status_code == 200
    assert {i["item_id"]: i["status"] for i in store.list_outbox_items(gid)}["ob-nested-1"] == "approved"
    p_after = client.get(f"/state?run_id={pid}").json()
    assert p_after["run"]["outbox_pending_count"] == 0
    assert p_after["run"]["outbox_approved_count"] == 1
    assert p_after["outbox_recent"][0]["status"] == "approved"

    # Isolation: an unrelated run never sees nested items.
    uid = store.create_run(**_base_run_kwargs(proj, session_id="sess-nested-u"))
    u_state = client.get(f"/state?run_id={uid}").json()
    assert u_state["run"]["outbox_pending_count"] == 0

    # item_ids-scoped approval from the parent targets a descendant item only.
    store.add_outbox_items(
        [{"item_id": "ob-nested-2", "run_id": gid, "worker_id": "w1", "action_type": "notify", "summary": "ping ops"}]
    )
    store.add_outbox_items(
        [{"item_id": "ob-sibling", "run_id": uid, "worker_id": "u1", "action_type": "notify", "summary": "other"}]
    )
    dec2 = client.post("/control", json={"action": "approve_outbox", "run_id": pid, "item_ids": ["ob-nested-2"]})
    assert dec2.status_code == 200
    statuses = {i["item_id"]: i["status"] for i in store.list_outbox_items(gid)}
    assert statuses["ob-nested-2"] == "approved"
    sibling = {i["item_id"]: i["status"] for i in store.list_outbox_items(uid)}
    assert sibling["ob-sibling"] == "pending"

    # dismiss_outbox from the parent works on descendants too.
    store.add_outbox_items(
        [{"item_id": "ob-nested-3", "run_id": gid, "worker_id": "w1", "action_type": "notify", "summary": "ping ops"}]
    )
    dec3 = client.post("/control", json={"action": "dismiss_outbox", "run_id": pid, "item_ids": ["ob-nested-3"]})
    assert dec3.status_code == 200
    assert {i["item_id"]: i["status"] for i in store.list_outbox_items(gid)}["ob-nested-3"] == "dismissed"


def test_dashboard_outbox_scope_is_cycle_safe_and_terminates(tmp_path: Path) -> None:
    """A malformed parent_run_id cycle (not creatable via tools) must not hang scope walks."""
    proj = tmp_path / "proj"
    proj.mkdir()
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    store = swarm_store.SwarmStore(data_dir / "swarm.db")
    store.create_run(**_base_run_kwargs(proj, session_id="sess-cyc-a", run_id="run-cycle-a", parent_run_id="run-cycle-b"))
    store.create_run(**_base_run_kwargs(proj, session_id="sess-cyc-b", run_id="run-cycle-b", parent_run_id="run-cycle-a"))
    store.add_outbox_items(
        [{"item_id": "ob-cycle", "run_id": "run-cycle-b", "worker_id": "w1", "action_type": "notify", "summary": "ping ops"}]
    )

    dash = _load_dashboard_module()
    client = _make_client(dash, store.db_path)
    st = client.get("/state?run_id=run-cycle-a").json()
    assert st["ok"] is True
    assert st["run"]["outbox_pending_count"] == 1
    ob = client.get("/outbox?run_id=run-cycle-a").json()
    assert ob["pending_count"] == 1
    dec = client.post("/control", json={"action": "approve_outbox", "run_id": "run-cycle-a"})
    assert dec.status_code == 200
    assert {i["item_id"]: i["status"] for i in store.list_outbox_items("run-cycle-b")}["ob-cycle"] == "approved"