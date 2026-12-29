"""Functional tests for Undo/Proof Capsule, Action Outbox, empirical FinOps, remote_scoped, and GET /artifact."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from hermes_sdk.testing import FakeServices, TestHost

from hermes_swarm import plugin, swarm_finops, swarm_store, swarm_workspace

REPO_ROOT = Path(__file__).resolve().parents[1]


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )


def _load_dashboard_module():
    path = REPO_ROOT / "dashboard" / "plugin_api.py"
    spec = importlib.util.spec_from_file_location("swarm_dash_ext_test", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_git_integrate_proof_capsule_and_one_click_undo(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Swarm Test CI")
    (repo / "mod.py").write_text("X = 1\n", encoding="utf-8")
    _git(repo, "add", "mod.py")
    _git(repo, "commit", "-m", "base")
    base_sha = swarm_workspace.get_git_head_sha(repo)

    services = FakeServices(session_id="sess-undo-git", cwd=repo)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Undoable merge",
                "workspace_root": str(repo),
                "packets": [{"worker_id": "w1", "goal": "Bump X", "owned_paths": ["mod.py"]}],
            },
        )
        rid = plan["run_id"]
        disp = host.call_tool("swarm_dispatch", {"run_id": rid})
        wt = Path(disp["workspaces"][0]["workspace_path"])
        (wt / "mod.py").write_text("X = 42\n", encoding="utf-8")
        host.call_tool(
            "swarm_submit",
            {"run_id": rid, "worker_id": "w1", "status": "completed", "summary": "Set X=42", "changed_files": ["mod.py"]},
        )

        integ = host.call_tool("swarm_integrate", {"run_id": rid, "apply": True, "cleanup_workspaces": True})
        assert integ["clean"] is True
        assert "X = 42" in (repo / "mod.py").read_text(encoding="utf-8")
        capsule = repo / integ["proof_capsule_path"]
        assert capsule.is_file()
        cap_data = json.loads(capsule.read_text(encoding="utf-8"))
        assert cap_data["pre_integrate_ref"] == base_sha

        undo = host.call_tool("swarm_control", {"action": "undo", "run_id": rid})
        assert undo["ok"] is True
        assert undo["undo_status"] == "undone"
        assert swarm_workspace.get_git_head_sha(repo) == base_sha
        assert (repo / "mod.py").read_text(encoding="utf-8") == "X = 1\n"


def test_non_git_isolated_copy_backup_and_undo(tmp_path: Path) -> None:
    proj = tmp_path / "docs"
    proj.mkdir()
    (proj / "notes.txt").write_text("original\n", encoding="utf-8")

    services = FakeServices(session_id="sess-undo-ng", cwd=proj)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Non-Git undo",
                "workspace_root": str(proj),
                "workspace_mode": "isolated_copy",
                "packets": [{"worker_id": "w1", "goal": "Edit notes", "owned_paths": ["notes.txt"]}],
            },
        )
        rid = plan["run_id"]
        disp = host.call_tool("swarm_dispatch", {"run_id": rid})
        ws = Path(disp["workspaces"][0]["workspace_path"])
        (ws / "notes.txt").write_text("updated\n", encoding="utf-8")
        host.call_tool(
            "swarm_submit",
            {"run_id": rid, "worker_id": "w1", "status": "completed", "summary": "Updated notes", "changed_files": ["notes.txt"]},
        )

        integ = host.call_tool("swarm_integrate", {"run_id": rid, "apply": True, "cleanup_workspaces": True})
        assert integ["clean"] is True
        assert (proj / "notes.txt").read_text(encoding="utf-8") == "updated\n"

        undo = host.call_tool("swarm_control", {"action": "undo", "run_id": rid})
        assert undo["ok"] is True
        assert (proj / "notes.txt").read_text(encoding="utf-8") == "original\n"


def test_outbox_stage_decide_finops_remote_scoped_and_artifact_rest(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    services = FakeServices(session_id="sess-misc", cwd=proj)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Outbox and finops",
                "workspace_root": str(proj),
                "packets": [{"worker_id": "w1", "goal": "Stage action", "owned_paths": ["out.txt"]}],
            },
        )
        rid = plan["run_id"]
        (proj / "out.txt").write_text("done\n", encoding="utf-8")
        sub = host.call_tool(
            "swarm_submit",
            {
                "run_id": rid,
                "worker_id": "w1",
                "status": "completed",
                "summary": "Staged deploy step",
                "changed_files": ["out.txt"],
                "detailed_report": "Full trace output for inspector.",
                "duration_ms": 2000,
                "outbox_actions": [{"action_type": "deploy", "summary": "Restart service after review"}],
            },
        )
        assert len(sub["staged_outbox_ids"]) == 1

        status = host.call_tool("swarm_status", {"run_id": rid, "include_finops": True})
        assert status["run"]["outbox_pending_count"] == 1
        assert "finops" in status
        assert status["finops"]["speedup_factor"] >= 1.0

        dec = host.call_tool("swarm_control", {"action": "approve_outbox", "run_id": rid})
        assert dec["updated_count"] == 1

        # Remote scoped workspace mode never tries local git worktree calls.
        rplan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Remote scope test",
                "workspace_root": str(tmp_path / "nonexistent_remote_dir"),
                "workspace_mode": "remote_scoped",
                "packets": [{"worker_id": "rw1", "goal": "Edit remote file", "owned_paths": ["srv/app.py"]}],
            },
        )
        assert rplan["workspace"]["effective_mode"] == "remote_scoped"
        rdisp = host.call_tool("swarm_dispatch", {"run_id": rplan["run_id"]})
        assert rdisp["ok"] is True

        # Empirical FinOps parallel speedup calculation.
        fo = swarm_finops.compute_finops_summary(
            [
                {"role": "worker", "duration_ms": 10000, "started_at": 100.0, "finished_at": 110.0, "status": "completed"},
                {"role": "worker", "duration_ms": 10000, "started_at": 100.0, "finished_at": 110.0, "status": "completed"},
            ],
            [
                {"role": "worker", "model": "m1", "prompt_tokens": 1000, "cached_tokens": 800, "completion_tokens": 200, "cost_usd": 0.02}
            ],
        )
        assert fo["speedup_factor"] == 2.0
        assert fo["cache_hit_pct"] == 80.0

        # Standalone dashboard GET /artifact (buffered JSON, path-traversal safe).
        dash = _load_dashboard_module()
        db_path = swarm_store.get_store(services).db_path
        app = FastAPI()
        fake_dash_svc = SimpleNamespace(services=SimpleNamespace(data_dir=db_path.parent))
        app.include_router(dash.SwarmDashboardBackend(db_path=db_path).build_router(fake_dash_svc))
        client = TestClient(app)
        r_ho = client.get(f"/artifact?run_id={rid}&kind=handover")
        assert r_ho.status_code == 200
        assert r_ho.json()["ok"] is True
        assert "Swarm Handover" in r_ho.json()["content"]
        r_rep = client.get(f"/artifact?run_id={rid}&kind=report&worker_id=w1")
        assert r_rep.status_code == 200
        assert "Full trace output" in r_rep.json()["content"]
        r_trav = client.get(f"/artifact?run_id={rid}&kind=report&worker_id=../../etc/passwd")
        assert r_trav.status_code == 404

        # GET /state must expose real wave/timing columns and outbox payload/recent.
        r_state = client.get(f"/state?run_id={rid}")
        assert r_state.status_code == 200
        st_json = r_state.json()
        assert "wave" in st_json["workers"][0]
        assert "started_at" in st_json["workers"][0]
        assert "outbox_recent" in st_json
        assert st_json["outbox_recent"][0]["status"] == "approved"

        # remote_scoped end-to-end (submit spills under data_dir, integrate succeeds, GET /artifact reads it).
        rrid = rplan["run_id"]
        rsub = host.call_tool(
            "swarm_submit",
            {
                "run_id": rrid,
                "worker_id": "rw1",
                "status": "completed",
                "summary": "Remote edit complete",
                "changed_files": ["srv/app.py"],
            },
        )
        assert rsub["ok"] is True
        assert not (tmp_path / "nonexistent_remote_dir").exists()
        rinteg = host.call_tool("swarm_integrate", {"run_id": rrid, "apply": True})
        assert rinteg["clean"] is True and rinteg["status"] == "completed"
        # SQLite fallback for compact yield (no .md file spilled).
        r_rep_remote = client.get(f"/artifact?run_id={rrid}&kind=report&worker_id=rw1")
        assert r_rep_remote.status_code == 200
        assert "Remote edit complete" in r_rep_remote.json()["content"]


def test_non_git_directory_undo_and_rest_undo_control_and_outbox_item_ids(tmp_path: Path) -> None:
    proj = tmp_path / "dir_proj"
    (proj / "reports").mkdir(parents=True)
    (proj / "reports" / "existing.txt").write_text("v1\n", encoding="utf-8")

    services = FakeServices(session_id="sess-dir-undo", cwd=proj)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Directory scope undo",
                "workspace_root": str(proj),
                "workspace_mode": "isolated_copy",
                "packets": [{"worker_id": "w1", "goal": "Update reports dir", "owned_paths": ["reports/"]}],
            },
        )
        rid = plan["run_id"]
        disp = host.call_tool("swarm_dispatch", {"run_id": rid})
        ws = Path(disp["workspaces"][0]["workspace_path"])
        (ws / "reports" / "existing.txt").write_text("v2\n", encoding="utf-8")
        (ws / "reports" / "new_file.txt").write_text("brand new\n", encoding="utf-8")
        host.call_tool(
            "swarm_submit",
            {
                "run_id": rid,
                "worker_id": "w1",
                "status": "completed",
                "summary": "Updated dir",
                "changed_files": ["reports/existing.txt", "reports/new_file.txt"],
                "outbox_actions": [
                    {"item_id": "same-id", "action_type": "notify", "summary": "First action"},
                    {"item_id": "other-id", "action_type": "deploy", "summary": "Second action", "payload": {"k": "v"}},
                ],
            },
        )
        integ = host.call_tool("swarm_integrate", {"run_id": rid, "apply": True, "cleanup_workspaces": True})
        assert integ["clean"] is True
        assert (proj / "reports" / "existing.txt").read_text(encoding="utf-8") == "v2\n"
        assert (proj / "reports" / "new_file.txt").is_file()

        # REST POST /control supports targeted item_ids AND undo!
        dash = _load_dashboard_module()
        db_path = swarm_store.get_store(services).db_path
        app = FastAPI()
        fake_dash_svc = SimpleNamespace(services=SimpleNamespace(data_dir=db_path.parent))
        app.include_router(dash.SwarmDashboardBackend(db_path=db_path).build_router(fake_dash_svc))
        client = TestClient(app)

        st_before = client.get(f"/state?run_id={rid}").json()
        first_ob_id = st_before["outbox_pending"][0]["item_id"]
        r_ap = client.post("/control", json={"action": "approve_outbox", "run_id": rid, "item_ids": [first_ob_id], "note": "ok"})
        assert r_ap.status_code == 200
        st_after = r_ap.json()
        assert st_after["run"]["outbox_pending_count"] == 1
        assert st_after["run"]["outbox_approved_count"] == 1

        r_undo = client.post("/control", json={"action": "undo", "run_id": rid})
        assert r_undo.status_code == 200
        assert r_undo.json()["run"]["undo_status"] == "undone"
        assert (proj / "reports" / "existing.txt").read_text(encoding="utf-8") == "v1\n"
        assert not (proj / "reports" / "new_file.txt").exists()
        # Packet reverted from 'integrated' back to 'completed' so re-integration works.
        assert swarm_store.get_store(services).get_packet(rid, "w1")["status"] == "completed"
        # Double undo refused with HTTP 409.
        r_undo2 = client.post("/control", json={"action": "undo", "run_id": rid})
        assert r_undo2.status_code == 409
