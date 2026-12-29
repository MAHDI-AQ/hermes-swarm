"""Functional tests for import coupling, verification rubrics, oracles, blinded verifier, refinery, and retrospective."""

from __future__ import annotations

import subprocess
import zipfile
from pathlib import Path

from hermes_sdk.testing import FakeServices, TestHost

from hermes_swarm import (
    plugin,
    swarm_coupling,
    swarm_oracles,
    swarm_retro,
    swarm_store,
    swarm_verify,
)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )


def test_multi_language_import_coupling_and_plan_warnings(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir(parents=True)
    (tmp_path / "src" / "shared.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "src" / "a.py").write_text("from src import shared\n", encoding="utf-8")
    (tmp_path / "src" / "b.py").write_text("from src import shared\n", encoding="utf-8")
    (tmp_path / "src" / "c.py").write_text("from src import shared\n", encoding="utf-8")
    (tmp_path / "src" / "mod.ts").write_text("import './helper'\n", encoding="utf-8")
    (tmp_path / "src" / "helper.ts").write_text("export const v = 1;\n", encoding="utf-8")

    graph = swarm_coupling.analyze_import_coupling(tmp_path)
    assert graph["files_scanned"] >= 6
    assert ("src/a.py", "src/shared.py") in graph["edges"]
    assert ("src/mod.ts", "src/helper.ts") in graph["edges"]
    assert any(h["path"] == "src/shared.py" and h["importers"] >= 3 for h in graph["hub_files"])

    services = FakeServices(session_id="sess-coupling", cwd=tmp_path)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Coupling advisory test",
                "workspace_root": str(tmp_path),
                "packets": [
                    {"worker_id": "w1", "goal": "Edit a", "owned_paths": ["src/a.py"]},
                    {"worker_id": "w2", "goal": "Edit shared", "owned_paths": ["src/shared.py"]},
                ],
            },
        )
        assert isinstance(plan, dict) and plan["ok"] is True
        assert plan["coupling_warnings"]
        assert plan["coupling_warnings"][0]["source_file"] == "src/a.py"
        assert plan["coupling_warnings"][0]["imported_file"] == "src/shared.py"


def test_preflight_turn0_rubric_phantom_edit_and_blinded_verifier(tmp_path: Path) -> None:
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("def run():\n    return 1\n", encoding="utf-8")

    checks = swarm_verify.preflight_toolchain(tmp_path)
    assert isinstance(checks, list)

    services = FakeServices(session_id="sess-verify", cwd=tmp_path)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Generator critic test",
                "workspace_root": str(tmp_path),
                "posture": "strict",
                "pattern": "generator_critic",
                "packets": [
                    {
                        "worker_id": "builder",
                        "goal": "Implement app feature",
                        "owned_paths": ["src/app.py"],
                        "acceptance_criteria": ["run() returns 2"],
                        "verify_cmd": "pytest -q",
                    }
                ],
            },
        )
        assert isinstance(plan, dict) and plan["ok"] is True
        rid = plan["run_id"]
        assert plan["posture"] == "strict"

        d0 = host.call_tool("swarm_dispatch", {"run_id": rid})
        assert isinstance(d0, dict)

        # Phantom edit (completed with zero changes on disk) must be flagged by oracle_report.
        sub_phantom = host.call_tool(
            "swarm_submit",
            {
                "run_id": rid,
                "worker_id": "builder",
                "status": "completed",
                "summary": "SECRET BUILDER NARRATIVE: all 99 tests totally passed!",
                "changed_files": [],
                "verification": {"passed": True, "commands": []},
            },
        )
        assert isinstance(sub_phantom, dict)
        gate = sub_phantom["oracle_report"]["verification_gate"]
        assert gate["passed"] is False
        assert gate["reason"] == "phantom_edit"

        # Blinded verifier dispatch must strip builder narrative completely.
        d1 = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": False})
        assert isinstance(d1, dict)
        verifier_ctx = d1["delegate_task_payload"]["tasks"][0]["context"]
        assert "Blinded Verification Contract" in verifier_ctx
        assert "run() returns 2" in verifier_ctx
        assert "SECRET BUILDER NARRATIVE" not in verifier_ctx


def test_deterministic_oracles_integrity_office_numeric_visual_and_landmines(tmp_path: Path) -> None:
    good_json = tmp_path / "ok.json"
    good_json.write_text('{"status": "ok"}', encoding="utf-8")
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{broken", encoding="utf-8")
    conflict_txt = tmp_path / "c.txt"
    conflict_txt.write_text("<<<<<<< HEAD\nfoo\n", encoding="utf-8")
    empty_txt = tmp_path / "empty.txt"
    empty_txt.write_text("", encoding="utf-8")

    docx = tmp_path / "report.docx"
    with zipfile.ZipFile(docx, "w") as zf:
        zf.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>',
        )

    res = swarm_oracles.check_artifact_integrity(
        tmp_path, ["ok.json", "bad.json", "c.txt", "empty.txt", "report.docx", "missing.txt"]
    )
    assert res["ok"] is False
    codes = {f["code"] for f in res["findings"]}
    assert {"invalid_json", "conflict_marker", "empty", "missing"} <= codes

    office_ok = swarm_oracles.check_office_documents(tmp_path, ["report.docx"])
    assert office_ok["ok"] is True

    num_bad = swarm_oracles.check_numeric_consistency(
        [{"pct": 60}, {"pct": 50}], percentage_key="pct"
    )
    assert num_bad["ok"] is False
    assert num_bad["total"] == 110.0

    num_ok = swarm_oracles.check_numeric_consistency(
        [{"pct": 60}, {"pct": 40}], percentage_key="pct"
    )
    assert num_ok["ok"] is True

    claim = swarm_oracles.check_claim_vs_diff(["a.py", "ghost.py"], ["a.py", "extra.py"])
    assert claim["ok"] is False
    assert claim["phantom_claims"] == ["ghost.py"]
    assert claim["unreported_changes"] == ["extra.py"]

    vis_bad = swarm_oracles.evaluate_visual_checks({"console_errors": 2, "failed_requests": 1, "screenshots": []})
    assert vis_bad["ok"] is False
    assert len(vis_bad["findings"]) == 3

    vis_ok = swarm_oracles.evaluate_visual_checks({"console_errors": 0, "failed_requests": 0, "screenshots": ["shot.png"]})
    assert vis_ok["ok"] is True

    lm_dir = tmp_path / ".swarm"
    lm_dir.mkdir(exist_ok=True)
    (lm_dir / "LANDMINES.md").write_text("Avoid editing generated bundles directly.\n", encoding="utf-8")
    lm_ctx = swarm_retro.read_landmines_context(tmp_path)
    assert "Avoid editing generated bundles directly." in lm_ctx


def test_conflict_refinery_emits_single_shot_packet_on_git_conflict(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Swarm Test CI")
    (repo / "app.py").write_text("VAL = 1\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "initial")

    services = FakeServices(session_id="sess-refinery", cwd=repo)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Trigger conflict refinery",
                "workspace_root": str(repo),
                "packets": [{"worker_id": "w1", "goal": "Update val", "owned_paths": ["app.py"]}],
            },
        )
        assert isinstance(plan, dict)
        rid = plan["run_id"]
        disp = host.call_tool("swarm_dispatch", {"run_id": rid})
        assert isinstance(disp, dict)
        wt = Path(disp["workspaces"][0]["workspace_path"])

        # Advance main concurrently to force conflict.
        (repo / "app.py").write_text("VAL = 100\n# main\n", encoding="utf-8")
        _git(repo, "add", "app.py")
        _git(repo, "commit", "-m", "main edit")

        (wt / "app.py").write_text("VAL = 200\n# worker\n", encoding="utf-8")
        host.call_tool(
            "swarm_submit",
            {"run_id": rid, "worker_id": "w1", "status": "completed", "summary": "Updated val", "changed_files": ["app.py"]},
        )

        integ = host.call_tool("swarm_integrate", {"run_id": rid, "apply": True, "emit_refinery": True})
        assert isinstance(integ, dict)
        assert integ["clean"] is False
        assert len(integ["refinery_packet_ids"]) == 1
        patch_rel = integ["conflicts"][0]["conflict_patch"]
        assert (repo / patch_rel).is_file()

        store = swarm_store.get_store(services)
        ref_pkt = store.get_packet(rid, integ["refinery_packet_ids"][0], include_manifests=False)
        assert ref_pkt is not None
        assert ref_pkt["packet_kind"] == "refinery"
        assert ref_pkt["retry_count"] == 1
        assert ref_pkt["owned_paths"] == ["app.py"]

        # Main remained uncorrupted.
        assert "<<<<<<<" not in (repo / "app.py").read_text(encoding="utf-8")

        # Conflict patch must include BOTH sides (## BASE and ## BRANCH).
        patch_text = (repo / patch_rel).read_text(encoding="utf-8")
        assert "## BASE" in patch_text
        assert "## BRANCH" in patch_text

        # Calling swarm_integrate a second time MUST NOT crash with IntegrityError.
        integ2 = host.call_tool("swarm_integrate", {"run_id": rid, "apply": True, "emit_refinery": True})
        assert isinstance(integ2, dict)
        assert integ2["refinery_packet_ids"] == []

        # Full Wave-2 refinery resolution -> merge -> run completes cleanly!
        d_ref = host.call_tool("swarm_dispatch", {"run_id": rid})
        assert isinstance(d_ref, dict)
        ref_wt = Path(d_ref["workspaces"][0]["workspace_path"])
        assert (ref_wt / patch_rel).is_file()
        (ref_wt / "app.py").write_text("VAL = 200\n# resolved main+worker\n", encoding="utf-8")
        sub_ref = host.call_tool(
            "swarm_submit",
            {
                "run_id": rid,
                "worker_id": "refine-w1",
                "status": "completed",
                "summary": "Resolved conflict cleanly",
                "changed_files": ["app.py"],
            },
        )
        assert isinstance(sub_ref, dict) and sub_ref["ok"] is True
        integ_final = host.call_tool("swarm_integrate", {"run_id": rid, "apply": True, "cleanup_workspaces": True})
        assert isinstance(integ_final, dict)
        assert integ_final["clean"] is True
        assert integ_final["status"] == "completed"
        assert "# resolved main+worker" in (repo / "app.py").read_text(encoding="utf-8")


def test_enforced_oracle_gate_blocks_phantom_and_corrupt_merge_and_numeric_checks(tmp_path: Path) -> None:
    repo = tmp_path / "gate_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Swarm Test CI")
    (repo / "data.json").write_text('{"ok": true}\n', encoding="utf-8")
    (repo / "obsolete.txt").write_text("remove me\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")

    # LANDMINES.md must be injected into non-verifier swarm_dispatch context.
    (repo / ".swarm").mkdir(parents=True, exist_ok=True)
    (repo / ".swarm" / "LANDMINES.md").write_text("Do not touch legacy schema.\n", encoding="utf-8")

    services = FakeServices(session_id="sess-gate-enforce", cwd=repo)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Strict gate enforcement",
                "workspace_root": str(repo),
                "posture": "strict",
                "packets": [
                    {
                        "worker_id": "w_bad",
                        "goal": "Update data.json",
                        "owned_paths": ["data.json"],
                        "acceptance_criteria": ["valid json"],
                    },
                    {
                        "worker_id": "w_del",
                        "goal": "Delete obsolete.txt",
                        "owned_paths": ["obsolete.txt"],
                    },
                ],
            },
        )
        rid = plan["run_id"]
        disp = host.call_tool("swarm_dispatch", {"run_id": rid})
        assert "Do not touch legacy schema." in disp["delegate_task_payload"]["tasks"][0]["context"]
        wt_bad = Path(disp["workspaces"][0]["workspace_path"])
        wt_del = Path(disp["workspaces"][1]["workspace_path"])

        # Corrupt JSON + opt-in numeric check failure -> swarm_integrate MUST refuse merge.
        (wt_bad / "data.json").write_text("{corrupt", encoding="utf-8")
        sub_bad = host.call_tool(
            "swarm_submit",
            {
                "run_id": rid,
                "worker_id": "w_bad",
                "status": "completed",
                "summary": "Edited json",
                "changed_files": ["data.json"],
                "verification": {
                    "passed": True,
                    "commands": ["pytest -q"],
                    "numeric_checks": {"rows": [{"pct": 70}, {"pct": 50}], "percentage_key": "pct"},
                },
            },
        )
        assert sub_bad["gate_passed"] is False
        assert sub_bad["oracle_report"]["artifact_integrity"]["ok"] is False
        assert sub_bad["oracle_report"]["numeric_checks"]["ok"] is False

        # Legitimate deletion in changed_files MUST NOT fail artifact_integrity as "missing".
        (wt_del / "obsolete.txt").unlink()
        sub_del = host.call_tool(
            "swarm_submit",
            {
                "run_id": rid,
                "worker_id": "w_del",
                "status": "completed",
                "summary": "Deleted obsolete file",
                "changed_files": ["obsolete.txt"],
                "verification": {"passed": True, "commands": ["pytest -q"]},
            },
        )
        assert sub_del["gate_passed"] is True
        assert sub_del["oracle_report"]["artifact_integrity"]["ok"] is True

        integ = host.call_tool("swarm_integrate", {"run_id": rid, "apply": True})
        assert integ["clean"] is False
        assert any(c.get("worker_id") == "w_bad" and c.get("verification_failed") for c in integ["conflicts"])
        # Corrupt JSON was NEVER merged onto main.
        assert (repo / "data.json").read_text(encoding="utf-8") == '{"ok": true}\n'
        # Valid deletion packet DID merge cleanly.
        assert not (repo / "obsolete.txt").exists()


def test_auto_worker_ids_in_patterns_and_upstream_not_integrated_guard(tmp_path: Path) -> None:
    repo = tmp_path / "pat_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Swarm Test CI")
    (repo / "mod.py").write_text("V = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")

    services = FakeServices(session_id="sess-pat-auto", cwd=repo)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Omitted worker_id pipeline",
                "workspace_root": str(repo),
                "pattern": "pipeline",
                "packets": [
                    {"goal": "Step 1", "owned_paths": ["mod.py"]},
                    {"goal": "Step 2", "owned_paths": ["mod.py"]},
                ],
            },
        )
        assert isinstance(plan, dict) and plan["ok"] is True
        assert plan["waves"] == 2
        rid = plan["run_id"]
        d0 = host.call_tool("swarm_dispatch", {"run_id": rid})
        wt0 = Path(d0["workspaces"][0]["workspace_path"])
        (wt0 / "mod.py").write_text("V = 2\n", encoding="utf-8")
        host.call_tool(
            "swarm_submit",
            {"run_id": rid, "worker_id": "w1", "status": "completed", "summary": "Step 1 done", "changed_files": ["mod.py"]},
        )
        # Dispatching Wave 1 work packet BEFORE Wave 0 is integrated must fail cleanly.
        blocked_w1 = host.call_tool("swarm_dispatch", {"run_id": rid})
        assert hasattr(blocked_w1, "details") and blocked_w1.details["code"] == "upstream_not_integrated"

        # After integrating Wave 0, Wave 1 branches from updated HEAD containing V = 2.
        host.call_tool("swarm_integrate", {"run_id": rid, "apply": True})
        d1 = host.call_tool("swarm_dispatch", {"run_id": rid})
        assert isinstance(d1, dict) and d1["ok"] is True
        wt1 = Path(d1["workspaces"][0]["workspace_path"])
        assert (wt1 / "mod.py").read_text(encoding="utf-8") == "V = 2\n"
