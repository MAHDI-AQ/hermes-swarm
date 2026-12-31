"""Track M5: Dual Project Engine — Git Worktrees, merge-tree conflict checks, and Non-Git isolation."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from hermes_sdk import ToolError
from hermes_sdk.hooks import subagent, tool
from hermes_sdk.testing import FakeServices, TestHost

from hermes_swarm import plugin, swarm_resilience, swarm_workspace


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
        **swarm_resilience.win32_subprocess_kwargs(),
    )


def _init_temp_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Swarm Test")
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "docs.md").write_text("# Docs\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial commit")


def test_git_worktree_auto_detection_merge_clean_and_conflict_dry_run(tmp_path: Path) -> None:
    repo = tmp_path / "git-proj"
    _init_temp_git_repo(repo)

    # Rejects $HOME and filesystem root.
    with pytest.raises(swarm_workspace.WorkspaceError):
        swarm_workspace.resolve_workspace_mode(Path.home(), "auto")

    res = swarm_workspace.resolve_workspace_mode(repo, "auto")
    assert res.effective_mode == "git_worktree"
    assert res.ui_mode == "git_worktree"
    assert res.is_git_repo is True

    # Provision two worktrees and verify clean merge-tree vs conflicting merge-tree.
    lease_clean = swarm_workspace.provision_git_worktree(repo, "run-git", "w1", owned_paths=["docs.md"])
    assert lease_clean.workspace_path == repo / ".swarm" / "worktrees" / "run-git" / "w1"
    (lease_clean.workspace_path / "docs.md").write_text("# Updated Docs\n", encoding="utf-8")
    _git(lease_clean.workspace_path, "add", "docs.md")
    _git(lease_clean.workspace_path, "commit", "-m", "w1 update docs")

    clean_check = swarm_workspace.check_merge_conflicts_dry_run(repo, "HEAD", lease_clean.branch_name)
    assert clean_check.clean is True

    # Create conflicting edit on app.py in both HEAD and w2 worktree.
    lease_conflict = swarm_workspace.provision_git_worktree(repo, "run-git", "w2", owned_paths=["app.py"])
    (repo / "app.py").write_text("VALUE = 100\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "main changes app.py")

    (lease_conflict.workspace_path / "app.py").write_text("VALUE = 200\n", encoding="utf-8")
    _git(lease_conflict.workspace_path, "add", "app.py")
    _git(lease_conflict.workspace_path, "commit", "-m", "w2 conflicting change")

    conflict_check = swarm_workspace.check_merge_conflicts_dry_run(repo, "HEAD", lease_conflict.branch_name)
    assert conflict_check.clean is False
    # Main repo working tree stayed clean and untouched by dry-run merge-tree.
    assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 100\n"

    # Cleanup worktrees cleanly on Windows/POSIX.
    assert swarm_workspace.cleanup_git_worktree(repo, lease_clean.workspace_path, branch_name=lease_clean.branch_name)
    assert swarm_workspace.cleanup_git_worktree(
        repo, lease_conflict.workspace_path, branch_name=lease_conflict.branch_name
    )
    assert not lease_clean.workspace_path.exists()
    assert not lease_conflict.workspace_path.exists()


def test_git_worktree_end_to_end_plan_dispatch_submit_and_integrate(tmp_path: Path) -> None:
    repo = tmp_path / "git-e2e"
    _init_temp_git_repo(repo)
    services = FakeServices(session_id="sess-git-e2e", cwd=repo)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Update docs in isolated worktree",
                "workspace_root": str(repo),
                "packets": [
                    {"worker_id": "w1", "role": "writer", "goal": "Edit docs.md", "owned_paths": ["docs.md"]}
                ],
            },
        )
        assert plan["workspace"]["mode"] == "git_worktree"
        rid = plan["run_id"]
        disp = host.call_tool("swarm_dispatch", {"run_id": rid})
        wt_path = Path(disp["workspaces"][0]["workspace_path"])
        assert wt_path.is_dir()

        (wt_path / "docs.md").write_text("# Docs v2\n", encoding="utf-8")
        _git(wt_path, "add", "docs.md")
        _git(wt_path, "commit", "-m", "update docs via worker")

        sub = host.call_tool(
            "swarm_submit",
            {
                "run_id": rid,
                "worker_id": "w1",
                "status": "completed",
                "summary": "Updated docs.md cleanly",
                "changed_files": ["docs.md"],
            },
        )
        assert sub["ok"] is True

        integ = host.call_tool(
            "swarm_integrate",
            {"run_id": rid, "apply": True, "cleanup_workspaces": True},
        )
        assert integ["clean"] is True
        assert integ["status"] == "completed"
        assert (repo / "docs.md").read_text(encoding="utf-8") == "# Docs v2\n"
        assert not wt_path.exists()


def test_non_git_workspace_requires_zero_git_init_and_enforces_scope_locks(tmp_path: Path) -> None:
    proj = tmp_path / "research-notes"
    proj.mkdir()
    (proj / "chapter1.md").write_text("Draft 1\n", encoding="utf-8")
    (proj / "chapter2.md").write_text("Draft 2\n", encoding="utf-8")
    (proj / "locked.md").write_text("Do not modify\n", encoding="utf-8")

    # Auto mode selects non-git workspace without creating .git.
    res = swarm_workspace.resolve_workspace_mode(proj, "auto")
    assert res.effective_mode == "shared_scoped"
    assert res.ui_mode == "non_git_workspace"
    assert res.is_git_repo is False
    assert not (proj / ".git").exists()

    # Disjoint sibling files pass; overlapping paths trigger conflicts.
    assert swarm_workspace.detect_scope_conflicts(
        {"w1": ["chapter1.md"], "w2": ["chapter2.md"]}, project_root=proj
    ) == []
    conflicts = swarm_workspace.detect_scope_conflicts(
        {"w1": ["docs/spec.md"], "w2": ["docs/"]}, project_root=proj
    )
    assert len(conflicts) == 1

    # Tool-level hook enforces owned_paths and read_only_paths inside a delegated worker.
    services = FakeServices(session_id="sess-nongit", cwd=proj)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Draft research chapters",
                "workspace_root": str(proj),
                "packets": [
                    {
                        "worker_id": "w1",
                        "role": "researcher",
                        "goal": "Edit chapter 1",
                        "owned_paths": ["chapter1.md"],
                        "read_only_paths": ["locked.md"],
                    },
                    {
                        "worker_id": "w2",
                        "role": "researcher",
                        "goal": "Edit chapter 2",
                        "owned_paths": ["chapter2.md"],
                    },
                ],
            },
        )
        rid = plan["run_id"]
        host.call_tool("swarm_dispatch", {"run_id": rid})
        host.fire_hook(
            subagent.started,
            {
                "parent_session_id": "sess-nongit",
                "child_session_id": "child-ng-1",
                "child_subagent_id": "sub-ng-1",
                "child_role": "researcher",
                "child_goal": "Edit chapter 1",
            },
        )
        # Writing outside owned_paths or into read_only_paths is blocked by pre_tool_call hook.
        blocked_ro = host.fire_hook(
            tool.before_call,
            {"session_id": "child-ng-1", "tool_name": "write_file", "args": {"path": "locked.md"}},
        )
        assert blocked_ro[0]["action"] == "block"
        blocked_other = host.fire_hook(
            tool.before_call,
            {"session_id": "child-ng-1", "tool_name": "write_file", "args": {"path": "chapter2.md"}},
        )
        assert blocked_other[0]["action"] == "block"
        allowed_own = host.fire_hook(
            tool.before_call,
            {"session_id": "child-ng-1", "tool_name": "write_file", "args": {"path": "chapter1.md"}},
        )
        assert allowed_own == [None]
        assert not (proj / ".git").exists()


def test_isolated_copy_sha256_provenance_and_drift_detection(tmp_path: Path) -> None:
    proj = tmp_path / "copy-proj"
    proj.mkdir()
    (proj / "data.txt").write_text("v1\n", encoding="utf-8")

    services = FakeServices(
        session_id="sess-copy",
        cwd=proj,
        settings={"workspace_mode": "isolated_copy"},
    )
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Isolated copy transform",
                "workspace_root": str(proj),
                "packets": [{"worker_id": "w1", "role": "analyst", "goal": "Update data", "owned_paths": ["data.txt"]}],
            },
        )
        rid = plan["run_id"]
        disp = host.call_tool("swarm_dispatch", {"run_id": rid})
        ws_dir = Path(disp["workspaces"][0]["workspace_path"])
        assert ws_dir == proj / ".swarm" / "workspaces" / rid / "w1"
        (ws_dir / "data.txt").write_text("v2-processed\n", encoding="utf-8")

        host.call_tool(
            "swarm_submit",
            {
                "run_id": rid,
                "worker_id": "w1",
                "status": "completed",
                "summary": "Processed data.txt",
                "changed_files": ["data.txt"],
            },
        )
        # Dry-run integrate passes cleanly, then apply=True promotes atomically to project root.
        integ = host.call_tool(
            "swarm_integrate",
            {"run_id": rid, "apply": True, "cleanup_workspaces": True},
        )
        assert integ["clean"] is True
        assert integ["status"] == "completed"
        assert (proj / "data.txt").read_text(encoding="utf-8") == "v2-processed\n"
        assert not ws_dir.exists()

    # Verify drift conflict detection when base file changed underneath isolated copy.
    lease = swarm_workspace.provision_non_git_workspace(
        proj, "run-drift", "w1", mode="isolated_copy", owned_paths=["data.txt"]
    )
    (lease.workspace_path / "data.txt").write_text("worker-edit\n", encoding="utf-8")
    (proj / "data.txt").write_text("external-base-edit\n", encoding="utf-8")
    drift_res = swarm_workspace.integrate_non_git_copy(proj, lease, apply=True)
    assert drift_res["clean"] is False
    assert "data.txt" in drift_res["drift_conflicts"]
    assert (proj / "data.txt").read_text(encoding="utf-8") == "external-base-edit\n"


def test_path_traversal_dotfile_and_symlink_junction_confinement(tmp_path: Path) -> None:
    import os

    proj = tmp_path / "confined-proj"
    proj.mkdir()
    (proj / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (proj / "notes").mkdir()
    outside = tmp_path / "outside-secret"
    outside.mkdir()
    (outside / "secret.txt").write_text("top-secret\n", encoding="utf-8")

    # Rejects traversal, rooted paths, and Windows drive-relative paths.
    for bad in (
        "../../etc/passwd",
        "../secret.txt",
        "../notes/pwn.txt",
        "./../secret.txt",
        "/etc/passwd",
        "\\Windows\\System32\\cmd.exe",
        "C:escape.txt",
        ".//etc/passwd",
    ):
        with pytest.raises(swarm_workspace.WorkspaceError):
            swarm_workspace.canonicalize_rel_path(bad, proj)
        allowed, _reason = swarm_workspace.check_write_scope(bad, project_root=proj, owned_paths=["notes/"])
        assert allowed is False, f"expected {bad!r} to be blocked"

    # Dotfiles preserve leading dot identically for relative and absolute paths.
    assert swarm_workspace.canonicalize_rel_path(".env", proj) == ".env"
    assert swarm_workspace.canonicalize_rel_path("./.env", proj) == ".env"
    assert swarm_workspace.canonicalize_rel_path(str(proj / ".env"), proj) == ".env"
    assert swarm_workspace.check_write_scope(".env", project_root=proj, read_only_paths=[".env"])[0] is False
    assert swarm_workspace.check_write_scope(str(proj / ".env"), project_root=proj, read_only_paths=[".env"])[0] is False

    # allow_swarm_artifacts works identically for relative and absolute paths.
    assert swarm_workspace.check_write_scope(
        ".swarm/artifacts/r1/w1.md", project_root=proj, owned_paths=["notes/"]
    )[0] is True
    assert swarm_workspace.check_write_scope(
        str(proj / ".swarm/artifacts/r1/w1.md"), project_root=proj, owned_paths=["notes/"]
    )[0] is True

    # Symlink / NTFS junction escape outside project_root is strictly blocked.
    link_path = proj / "notes" / "junc_out"
    created_link = False
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(outside)],
            capture_output=True,
            text=True,
            **swarm_resilience.win32_subprocess_kwargs(),
        )
        created_link = proc.returncode == 0
    else:
        os.symlink(outside, link_path, target_is_directory=True)
        created_link = True

    assert created_link is True
    with pytest.raises(swarm_workspace.WorkspaceError):
        swarm_workspace.canonicalize_rel_path("notes/junc_out/secret.txt", proj)
    assert swarm_workspace.check_write_scope(
        "notes/junc_out/secret.txt", project_root=proj, owned_paths=["notes/"]
    )[0] is False
    assert swarm_workspace.check_write_scope(
        "notes/junc_out/new_file.txt", project_root=proj, owned_paths=["notes/"]
    )[0] is False
    # Clean up junction/symlink safely before tmp_path teardown.
    swarm_resilience.safe_remove_tree(link_path, boundary=proj)


def test_default_non_git_shared_scoped_integrates_cleanly_and_catches_tampering(
    tmp_path: Path,
) -> None:
    proj = tmp_path / "shared-nongit"
    proj.mkdir()
    (proj / "chapter1.md").write_text("v1\n", encoding="utf-8")
    (proj / "chapter2.md").write_text("v1\n", encoding="utf-8")
    (proj / "locked.md").write_text("LOCKED\n", encoding="utf-8")
    (proj / "unowned.md").write_text("UNOWNED\n", encoding="utf-8")

    services = FakeServices(session_id="sess-shared-ok", cwd=proj)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Default auto non-Git shared_scoped run",
                "workspace_root": str(proj),
                "packets": [
                    {
                        "worker_id": "w1",
                        "role": "writer",
                        "goal": "Edit chapter1",
                        "owned_paths": ["chapter1.md"],
                        "read_only_paths": ["locked.md"],
                    },
                    {
                        "worker_id": "w2",
                        "role": "writer",
                        "goal": "Edit chapter2",
                        "owned_paths": ["chapter2.md"],
                        "read_only_paths": ["locked.md"],
                    },
                ],
            },
        )
        rid = plan["run_id"]
        assert plan["workspace"]["effective_mode"] == "shared_scoped"
        host.call_tool("swarm_dispatch", {"run_id": rid})
        # shared_scoped MUST NOT create unused .swarm/workspaces/<run_id>/<worker_id> dirs.
        assert not (proj / ".swarm" / "workspaces").exists()

        # Both workers edit their disjoint owned files cleanly.
        (proj / "chapter1.md").write_text("v2-w1\n", encoding="utf-8")
        (proj / "chapter2.md").write_text("v2-w2\n", encoding="utf-8")
        sub1 = host.call_tool(
            "swarm_submit",
            {"run_id": rid, "worker_id": "w1", "status": "completed", "summary": "Edited chapter1"},
        )
        sub2 = host.call_tool(
            "swarm_submit",
            {"run_id": rid, "worker_id": "w2", "status": "completed", "summary": "Edited chapter2"},
        )
        assert sub1["out_of_scope_files"] == []
        assert sub2["out_of_scope_files"] == []

        integ = host.call_tool("swarm_integrate", {"run_id": rid, "apply": True})
        assert integ["clean"] is True
        assert integ["conflicts"] == []
        assert integ["status"] == "completed"

    # Tampering with read_only_paths or unowned files MUST be caught by full SHA-256 manifests.
    lease = swarm_workspace.provision_non_git_workspace(
        proj, "run-tamper", "w1", mode="shared_scoped", owned_paths=["chapter1.md"], read_only_paths=["locked.md"]
    )
    assert not (proj / ".swarm" / "workspaces" / "run-tamper").exists()
    (proj / "locked.md").write_text("TAMPERED\n", encoding="utf-8")
    (proj / "unowned.md").write_text("TAMPERED\n", encoding="utf-8")
    tamper_res = swarm_workspace.integrate_non_git_copy(proj, lease, apply=False)
    assert tamper_res["clean"] is False
    assert "locked.md" in tamper_res["out_of_scope"]
    assert "unowned.md" in tamper_res["out_of_scope"]
    assert tamper_res["drift_conflicts"] == []

    # Re-dispatching isolated_copy clears stale files in worker_dir.
    iso1 = swarm_workspace.provision_non_git_workspace(
        proj, "run-stale", "w1", mode="isolated_copy", owned_paths=["chapter1.md"]
    )
    (iso1.workspace_path / "stale_leftover.txt").write_text("old\n", encoding="utf-8")
    iso2 = swarm_workspace.provision_non_git_workspace(
        proj, "run-stale", "w1", mode="isolated_copy", owned_paths=["chapter1.md"]
    )
    assert not (iso2.workspace_path / "stale_leftover.txt").exists()


def test_git_incremental_waves_uncommitted_autocommit_and_flag_injection(tmp_path: Path) -> None:
    repo = tmp_path / "git-waves"
    _init_temp_git_repo(repo)
    (repo / "my doc file.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "my doc file.md")
    _git(repo, "commit", "-m", "add spaced filename")

    # Rejects git flag injection on base_ref / branch_ref.
    with pytest.raises(swarm_workspace.WorkspaceError):
        swarm_workspace.check_merge_conflicts_dry_run(repo, "--help", "HEAD")
    with pytest.raises(swarm_workspace.WorkspaceError):
        swarm_workspace.check_merge_conflicts_dry_run(repo, "HEAD", "--stdin")
    with pytest.raises(swarm_workspace.WorkspaceError):
        swarm_workspace.provision_git_worktree(repo, "run-bad", "w1", base_ref="--orphan")

    # Filenames with spaces are preserved in merge-tree conflict reporting.
    sp_lease = swarm_workspace.provision_git_worktree(repo, "run-space", "w1")
    (repo / "my doc file.md").write_text("main version\n", encoding="utf-8")
    _git(repo, "add", "my doc file.md")
    _git(repo, "commit", "-m", "main edit spaced")
    (sp_lease.workspace_path / "my doc file.md").write_text("worker version\n", encoding="utf-8")
    _git(sp_lease.workspace_path, "add", "my doc file.md")
    _git(sp_lease.workspace_path, "commit", "-m", "worker edit spaced")
    sp_check = swarm_workspace.check_merge_conflicts_dry_run(repo, "HEAD", sp_lease.branch_name)
    assert sp_check.clean is False
    assert "my doc file.md" in sp_check.conflicting_files
    swarm_workspace.cleanup_git_worktree(repo, sp_lease.workspace_path, branch_name=sp_lease.branch_name)
    # Empty .swarm/worktrees/<run_id> parent dir is pruned automatically.
    assert not (repo / ".swarm" / "worktrees" / "run-space").exists()

    # End-to-end 2-wave incremental integration + uncommitted worktree auto-commit + apply=False safety.
    services = FakeServices(session_id="sess-waves", cwd=repo)
    with TestHost(plugin, services=services) as host:
        # Duplicate worker_id is rejected in swarm_plan.
        dup_err = host.call_tool(
            "swarm_plan",
            {
                "goal": "Dup worker test",
                "workspace_root": str(repo),
                "packets": [
                    {"worker_id": "w1", "goal": "One"},
                    {"worker_id": "w1", "goal": "Two"},
                ],
            },
        )
        assert isinstance(dup_err, ToolError)
        assert dup_err.details["code"] == "duplicate_worker_id"

        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Two-wave Git integration",
                "workspace_root": str(repo),
                "packets": [
                    {"worker_id": "w1", "role": "coder", "goal": "Wave 1 docs", "owned_paths": ["docs.md"]},
                    {"worker_id": "w2", "role": "coder", "goal": "Wave 2 app", "owned_paths": ["app.py"]},
                ],
            },
        )
        rid = plan["run_id"]

        # Wave 1: dispatch w1; verify dispatch context instructs workers to commit.
        disp1 = host.call_tool("swarm_dispatch", {"run_id": rid, "packet_ids": ["w1"]})
        assert "commit" in disp1["delegate_task_payload"]["tasks"][0]["context"].lower()
        wt1 = Path(disp1["workspaces"][0]["workspace_path"])
        # Worker modifies docs.md WITHOUT committing!
        (wt1 / "docs.md").write_text("# Uncommitted wave 1 edit\n", encoding="utf-8")
        host.call_tool(
            "swarm_submit",
            {"run_id": rid, "worker_id": "w1", "status": "completed", "summary": "Edited docs without commit"},
        )

        # Invalid base_ref returns ToolError.
        bad_ref = host.call_tool("swarm_integrate", {"run_id": rid, "base_ref": "--help"})
        assert isinstance(bad_ref, ToolError)
        assert bad_ref.details["code"] == "invalid_git_ref"

        # Dry-run apply=False with cleanup_workspaces=True MUST NOT delete worktree!
        dry = host.call_tool(
            "swarm_integrate", {"run_id": rid, "apply": False, "cleanup_workspaces": True}
        )
        assert dry["clean"] is True
        assert wt1.exists()

        # Apply Wave 1: auto-commits edits, merges cleanly, removes w1 worktree, keeps run running.
        integ1 = host.call_tool(
            "swarm_integrate", {"run_id": rid, "apply": True, "cleanup_workspaces": True}
        )
        assert integ1["clean"] is True
        assert integ1["status"] == "running"
        assert (repo / "docs.md").read_text(encoding="utf-8") == "# Uncommitted wave 1 edit\n"
        assert not wt1.exists()

        # Wave 2: dispatch w2, edit app.py, integrate -> does NOT re-process integrated w1!
        disp2 = host.call_tool("swarm_dispatch", {"run_id": rid, "packet_ids": ["w2"]})
        wt2 = Path(disp2["workspaces"][0]["workspace_path"])
        (wt2 / "app.py").write_text("VALUE = 42\n", encoding="utf-8")
        host.call_tool(
            "swarm_submit",
            {"run_id": rid, "worker_id": "w2", "status": "completed", "summary": "Updated app"},
        )
        integ2 = host.call_tool(
            "swarm_integrate", {"run_id": rid, "apply": True, "cleanup_workspaces": True}
        )
        assert integ2["clean"] is True
        assert integ2["status"] == "completed"
        assert len(integ2["reports"]) == 1
        assert integ2["reports"][0]["worker_id"] == "w2"
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 42\n"
        assert not wt2.exists()
        assert not (repo / ".swarm" / "worktrees" / rid).exists()

        # Partial conflict cleanup safety: clean w_ok is removed, conflicting w_bad is preserved.
        plan_mix = host.call_tool(
            "swarm_plan",
            {
                "goal": "Mixed clean and conflict cleanup safety",
                "workspace_root": str(repo),
                "packets": [
                    {"worker_id": "w_ok", "goal": "Edit docs", "owned_paths": ["docs.md"]},
                    {"worker_id": "w_bad", "goal": "Conflict app", "owned_paths": ["app.py"]},
                ],
            },
        )
        rid_mix = plan_mix["run_id"]
        disp_mix = host.call_tool("swarm_dispatch", {"run_id": rid_mix})
        wt_map = {w["worker_id"]: Path(w["workspace_path"]) for w in disp_mix["workspaces"]}
        (wt_map["w_ok"] / "docs.md").write_text("# Clean merge\n", encoding="utf-8")
        (wt_map["w_bad"] / "app.py").write_text("VALUE = 999\n", encoding="utf-8")
        (repo / "app.py").write_text("VALUE = 777\n", encoding="utf-8")
        _git(repo, "add", "app.py")
        _git(repo, "commit", "-m", "main conflicts app.py")
        host.call_tool(
            "swarm_submit",
            {"run_id": rid_mix, "worker_id": "w_ok", "status": "completed", "summary": "Clean"},
        )
        host.call_tool(
            "swarm_submit",
            {"run_id": rid_mix, "worker_id": "w_bad", "status": "completed", "summary": "Conflict"},
        )
        integ_mix = host.call_tool(
            "swarm_integrate", {"run_id": rid_mix, "apply": True, "cleanup_workspaces": True}
        )
        assert integ_mix["clean"] is False
        assert not wt_map["w_ok"].exists()
        assert wt_map["w_bad"].exists()

        # Duplicate worker_id directly in swarm_dispatch batch is also rejected.
        from hermes_swarm import swarm_store

        store = swarm_store.get_store(services.to_services())
        plan_dup = host.call_tool(
            "swarm_plan",
            {
                "goal": "Duplicate worker_id in dispatch",
                "workspace_root": str(repo),
                "packets": [{"worker_id": "w1", "goal": "First"}],
            },
        )
        rid_dup = plan_dup["run_id"]
        store.add_packets(rid_dup, [{"packet_id": f"{rid_dup}-dup", "worker_id": "w1", "goal": "Second"}])
        dup_disp = host.call_tool("swarm_dispatch", {"run_id": rid_dup, "provision_workspaces": False})
        assert isinstance(dup_disp, ToolError)
        assert dup_disp.details["code"] == "duplicate_worker_id"


def test_glob_overlap_and_v4a_patch_scope_enforcement(tmp_path: Path) -> None:
    proj = tmp_path / "glob-v4a"
    proj.mkdir()
    (proj / "src").mkdir()
    (proj / "docs").mkdir()
    (proj / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (proj / "locked.md").write_text("locked\n", encoding="utf-8")

    # Glob vs parent directory overlaps MUST be detected.
    for rule_a, rule_b in (
        ("src/*.py", "src"),
        ("src", "src/*.py"),
        ("src/**/*.py", "src"),
        ("*.py", "src"),
        ("src", "*.py"),
    ):
        conflicts = swarm_workspace.detect_scope_conflicts(
            {"w1": [rule_a], "w2": [rule_b]}, project_root=proj
        )
        assert len(conflicts) == 1, f"expected overlap between {rule_a!r} and {rule_b!r}"

    # Disjoint globs/paths stay clean.
    assert swarm_workspace.detect_scope_conflicts(
        {"w1": ["src/*.py"], "w2": ["docs"]}, project_root=proj
    ) == []
    assert swarm_workspace.detect_scope_conflicts(
        {"w1": ["src/*.py"], "w2": ["src/readme.md"]}, project_root=proj
    ) == []

    # V4A multi-file patch scope enforcement in on_tool_before_call.
    services = FakeServices(session_id="sess-v4a", cwd=proj)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "V4A patch enforcement",
                "workspace_root": str(proj),
                "packets": [
                    {
                        "worker_id": "w1",
                        "role": "coder",
                        "goal": "Edit src only",
                        "owned_paths": ["src/"],
                        "read_only_paths": ["locked.md"],
                    }
                ],
            },
        )
        rid = plan["run_id"]
        host.call_tool("swarm_dispatch", {"run_id": rid})
        host.fire_hook(
            subagent.started,
            {
                "parent_session_id": "sess-v4a",
                "child_session_id": "child-v4a-1",
                "child_subagent_id": "sub-v4a-1",
                "child_role": "coder",
                "child_goal": "Edit src only",
            },
        )

        # Allowed V4A patch inside src/
        ok_patch = "*** Begin Patch\n*** Update File: src/a.py\n@@\n-x = 1\n+x = 2\n*** End Patch\n"
        assert host.fire_hook(
            tool.before_call,
            {"session_id": "child-v4a-1", "tool_name": "patch", "args": {"patch": ok_patch}},
        ) == [None]

        # Blocked V4A patch touching read_only_paths, out-of-scope Add/Delete/Move to, or traversal.
        for bad_patch in (
            "*** Begin Patch\n*** Update File: src/a.py\n*** Update File: locked.md\n*** End Patch\n",
            "*** Begin Patch\n*** Add File: docs/evil.md\n+hi\n*** End Patch\n",
            "*** Begin Patch\n*** Delete File: locked.md\n*** End Patch\n",
            "*** Begin Patch\n*** Update File: src/a.py\n*** Move to: docs/moved.py\n*** End Patch\n",
            "*** Begin Patch\n*** Update File: src/a.py\n*** Move to File: ../escape.py\n*** End Patch\n",
        ):
            blocked = host.fire_hook(
                tool.before_call,
                {"session_id": "child-v4a-1", "tool_name": "patch", "args": {"patch": bad_patch}},
            )
            assert blocked[0]["action"] == "block", f"expected V4A patch blocked: {bad_patch!r}"


def test_untagged_child_in_swarm_run_is_fail_closed_blocked_from_writing(tmp_path: Path) -> None:
    """Security regression (#6): a child session correlated to a swarm run but NOT to a work
    packet (no [pkt:<id>] tag and no unique goal match) must not escape the write-time scope
    guard. Fail closed: block its file writes and tell the coordinator to tag it."""
    proj = tmp_path / "untagged-proj"
    proj.mkdir()
    services = FakeServices(session_id="sess-untag", cwd=proj)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Untagged child guard",
                "workspace_root": str(proj),
                "packets": [
                    {"worker_id": "w1", "goal": "Edit src", "owned_paths": ["src/"]},
                ],
            },
        )
        rid = plan["run_id"]
        host.call_tool("swarm_dispatch", {"run_id": rid})
        # Untagged child: goal carries no [pkt:] tag and matches no dispatched packet goal.
        host.fire_hook(
            subagent.started,
            {
                "parent_session_id": "sess-untag",
                "child_session_id": "child-untag-1",
                "child_subagent_id": "sub-untag-1",
                "child_role": "coder",
                "child_goal": "completely unrelated goal with no packet match",
            },
        )
        # Fail-closed: any file write from the untagged child is blocked.
        blocked = host.fire_hook(
            tool.before_call,
            {
                "session_id": "child-untag-1",
                "tool_name": "write_file",
                "args": {"path": str(proj / "src" / "a.py"), "content": "x = 1\n"},
            },
        )
        assert blocked[0] is not None and blocked[0]["action"] == "block"
        assert "pkt" in blocked[0].get("message", "").lower()
