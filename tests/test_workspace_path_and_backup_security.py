"""Security, containment, redaction, and concurrency oracle tests for swarm_workspace."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from hermes_swarm import swarm_resilience, swarm_workspace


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


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Swarm Test")
    (repo / "app.py").write_text("X = 1\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "initial")


def _make_dir_link(link_path: Path, target_dir: Path) -> None:
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            capture_output=True,
            text=True,
            **swarm_resilience.win32_subprocess_kwargs(),
        )
        assert proc.returncode == 0, f"mklink /J failed: {proc.stderr or proc.stdout}"
    else:
        os.symlink(target_dir, link_path, target_is_directory=True)


# ---------------------------------------------------------------------------
# 1. Extended / device prefixes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        r"\\?\C:\Windows\System32\cmd.exe",
        r"\\?\UNC\server\share\secret.txt",
        r"\\?\unc\server\share\secret.txt",
        r"\\.\pipe\docker_engine",
        r"\\.\C:\secret.txt",
        "//?/C:/Windows/System32/cmd.exe",
        "//?/UNC/server/share/secret.txt",
        "//./pipe/docker_engine",
        r"\??\C:\secret.txt",
        "/??/C:/secret.txt",
    ],
)
def test_device_and_extended_prefixes_rejected_before_resolve(tmp_path: Path, bad: str) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()

    with pytest.raises(swarm_workspace.WorkspaceError):
        swarm_workspace._normalize_rel_rule(bad)

    with pytest.raises(swarm_workspace.WorkspaceError):
        swarm_workspace.canonicalize_rel_path(bad, proj)

    allowed, _reason = swarm_workspace.check_write_scope(bad, project_root=proj)
    assert allowed is False


# ---------------------------------------------------------------------------
# 2. NTFS Alternate Data Streams (:) on every segment
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        "C:escape.txt",
        "file.txt:stream",
        "src/locked.py:hidden",
        "src:ads/app.py",
        "a/b/c:zone.identifier",
        "a/b:d/c.py",
    ],
)
def test_ntfs_ads_colon_rejected_on_every_segment(tmp_path: Path, bad: str) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()

    with pytest.raises(swarm_workspace.WorkspaceError):
        swarm_workspace._normalize_rel_rule(bad)

    with pytest.raises(swarm_workspace.WorkspaceError):
        swarm_workspace.canonicalize_rel_path(bad, proj)

    allowed, _reason = swarm_workspace.check_write_scope(bad, project_root=proj, owned_paths=["src/"])
    assert allowed is False


def test_ntfs_ads_rejected_on_absolute_path_inside_root(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    abs_ads = f"{proj / 'notes.txt'}:secret"
    with pytest.raises(swarm_workspace.WorkspaceError):
        swarm_workspace.canonicalize_rel_path(abs_ads, proj)
    assert swarm_workspace.check_write_scope(abs_ads, project_root=proj)[0] is False


# ---------------------------------------------------------------------------
# 3. Windows trailing dots and spaces on every segment
# ---------------------------------------------------------------------------


def test_nt_trailing_dots_and_spaces_normalized_before_scope_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "src").mkdir()
    class _FakeNtOs:
        name = "nt"

        def __getattr__(self, attr: str) -> Any:
            return getattr(os, attr)

    monkeypatch.setattr(swarm_workspace, "os", _FakeNtOs())

    assert swarm_workspace._normalize_rel_rule("src/locked.py.") == "src/locked.py"
    assert swarm_workspace._normalize_rel_rule("src/locked.py ") == "src/locked.py"
    assert swarm_workspace._normalize_rel_rule("src/locked.py. .") == "src/locked.py"
    assert swarm_workspace._normalize_rel_rule("src./locked.py") == "src/locked.py"
    assert swarm_workspace._normalize_rel_rule("src /locked.py") == "src/locked.py"
    assert swarm_workspace._normalize_rel_rule(".env") == ".env"
    assert swarm_workspace._normalize_rel_rule(".env.") == ".env"

    for alias in ("src/locked.py.", "src/locked.py ", "src./locked.py", "src /locked.py."):
        allowed, _reason = swarm_workspace.check_write_scope(
            alias,
            project_root=proj,
            owned_paths=["src/"],
            read_only_paths=["src/locked.py"],
        )
        assert allowed is False, f"expected NT alias {alias!r} to be denied by read_only_paths"

    for bad in ("src/.. /locked.py", "src/.../locked.py", "src/.. ./a.py"):
        with pytest.raises(swarm_workspace.WorkspaceError):
            swarm_workspace._normalize_rel_rule(bad)


# ---------------------------------------------------------------------------
# 4. Exact glob semantics: single * = [^/]*, only ** crosses /
# ---------------------------------------------------------------------------


def test_single_star_does_not_cross_slash_only_double_star_does(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()

    # Single * stays within a single directory segment.
    assert swarm_workspace._path_matches_rule("src/a.py", "src/*") is True
    assert swarm_workspace._path_matches_rule("src/sub/a.py", "src/*") is False
    assert swarm_workspace._path_matches_rule("src/a.py", "src/*.py") is True
    assert swarm_workspace._path_matches_rule("src/sub/a.py", "src/*.py") is False
    assert swarm_workspace._path_matches_rule("app.py", "*.py") is True
    assert swarm_workspace._path_matches_rule("src/app.py", "*.py") is False
    assert swarm_workspace._path_matches_rule("src/axb.py", "src/a?b.py") is True
    assert swarm_workspace._path_matches_rule("src/a/b.py", "src/a?b.py") is False

    # Double ** crosses /.
    assert swarm_workspace._path_matches_rule("src/a.py", "src/**/*.py") is True
    assert swarm_workspace._path_matches_rule("src/sub/a.py", "src/**/*.py") is True
    assert swarm_workspace._path_matches_rule("src/a/b/c.py", "src/**/*.py") is True
    assert swarm_workspace._path_matches_rule("src", "src/**") is True
    assert swarm_workspace._path_matches_rule("src/sub/a.py", "src/**") is True

    # check_write_scope enforces single * boundary.
    assert swarm_workspace.check_write_scope("src/a.py", project_root=proj, owned_paths=["src/*"])[0] is True
    assert swarm_workspace.check_write_scope("src/sub/a.py", project_root=proj, owned_paths=["src/*"])[0] is False


# ---------------------------------------------------------------------------
# 5. read_only_paths first & zero .swarm/ bypass when allow_swarm_artifacts=False
# ---------------------------------------------------------------------------


def test_read_only_paths_evaluated_before_allow_and_no_swarm_bypass(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()

    # read_only_paths beats allow_swarm_artifacts=True.
    allowed, reason = swarm_workspace.check_write_scope(
        ".swarm/artifacts/r1/proof_capsule.json",
        project_root=proj,
        owned_paths=["src/"],
        read_only_paths=[".swarm/artifacts/r1/proof_capsule.json"],
        allow_swarm_artifacts=True,
    )
    assert allowed is False
    assert "read_only_paths" in reason

    allowed_dir_ro, _ = swarm_workspace.check_write_scope(
        ".swarm/artifacts/r1/HANDOVER.md",
        project_root=proj,
        read_only_paths=[".swarm/"],
        allow_swarm_artifacts=True,
    )
    assert allowed_dir_ro is False

    # allow_swarm_artifacts=False blocks .swarm/artifacts/, .swarm/workspaces/, .swarm/backups/
    # even when owned_paths is empty OR explicitly lists .swarm/artifacts/.
    for protected in (
        ".swarm/artifacts/r1/HANDOVER.md",
        ".swarm/artifacts/r1/proof_capsule.json",
        ".swarm/workspaces/r1/w2/app.py",
        ".swarm/backups/r1/_backup_manifest.json",
    ):
        ok_empty, _ = swarm_workspace.check_write_scope(
            protected,
            project_root=proj,
            owned_paths=(),
            allow_swarm_artifacts=False,
        )
        assert ok_empty is False, f"expected {protected} blocked with allow_swarm_artifacts=False"
        ok_owned, _ = swarm_workspace.check_write_scope(
            protected,
            project_root=proj,
            owned_paths=[".swarm/"],
            allow_swarm_artifacts=False,
        )
        assert ok_owned is False, f"expected {protected} blocked even if owned_paths lists .swarm/"


# ---------------------------------------------------------------------------
# 6. Hardened restore_non_git_backup & integrate_non_git_copy
# ---------------------------------------------------------------------------


def test_restore_non_git_backup_rejects_tampered_manifest_traversal(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("DO_NOT_TOUCH\n", encoding="utf-8")
    (proj / "ok.txt").write_text("current\n", encoding="utf-8")

    bdir = proj / ".swarm" / "backups" / "r-trav"
    bdir.mkdir(parents=True)
    (bdir / "ok.txt").write_text("backup\n", encoding="utf-8")
    (bdir / "_backup_manifest.json").write_text(
        json.dumps({"saved": ["ok.txt", "../../../outside.txt"], "created": []}),
        encoding="utf-8",
    )

    ok, msg = swarm_workspace.restore_non_git_backup(proj, "r-trav")
    assert ok is False
    assert outside.read_text(encoding="utf-8") == "DO_NOT_TOUCH\n"
    # Must validate ALL entries before restoring any file.
    assert (proj / "ok.txt").read_text(encoding="utf-8") == "current\n"
    assert msg

    # Tampered created entry must never delete outside file.
    (bdir / "_backup_manifest.json").write_text(
        json.dumps({"saved": [], "created": ["../../../outside.txt"]}),
        encoding="utf-8",
    )
    ok_del, _ = swarm_workspace.restore_non_git_backup(proj, "r-trav")
    assert ok_del is False
    assert outside.exists()


def test_restore_non_git_backup_rejects_symlink_junction_escape(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    victim = outside_dir / "victim.txt"
    victim.write_text("SAFE\n", encoding="utf-8")

    bdir = proj / ".swarm" / "backups" / "r-sym"
    bdir.mkdir(parents=True)
    (bdir / "sub").mkdir()
    (bdir / "sub" / "victim.txt").write_text("EVIL\n", encoding="utf-8")
    (bdir / "_backup_manifest.json").write_text(
        json.dumps({"saved": ["sub/victim.txt"], "created": []}),
        encoding="utf-8",
    )
    link = proj / "sub"
    _make_dir_link(link, outside_dir)
    try:
        ok, _msg = swarm_workspace.restore_non_git_backup(proj, "r-sym")
        assert ok is False
        assert victim.read_text(encoding="utf-8") == "SAFE\n"
    finally:
        swarm_resilience.safe_remove_tree(link, boundary=proj)


def test_restore_non_git_backup_blocks_on_post_integrate_sha256_drift(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "data.txt").write_text("v1\n", encoding="utf-8")

    lease = swarm_workspace.provision_non_git_workspace(
        proj, "r-drift", "w1", mode="isolated_copy", owned_paths=["data.txt", "new.txt"]
    )
    (lease.workspace_path / "data.txt").write_text("v2-worker\n", encoding="utf-8")
    (lease.workspace_path / "new.txt").write_text("created-by-worker\n", encoding="utf-8")

    swarm_workspace.backup_non_git_files(proj, "r-drift", ["data.txt"], added_paths=["new.txt"])
    integ = swarm_workspace.integrate_non_git_copy(proj, lease, apply=True)
    assert integ["clean"] is True
    assert (proj / "data.txt").read_text(encoding="utf-8") == "v2-worker\n"

    # Simulate user editing data.txt after integration -> undo MUST refuse!
    (proj / "data.txt").write_text("v3-user-edit\n", encoding="utf-8")
    ok, msg = swarm_workspace.restore_non_git_backup(proj, "r-drift")
    assert ok is False
    assert "drift" in msg.lower()
    assert (proj / "data.txt").read_text(encoding="utf-8") == "v3-user-edit\n"
    assert (proj / "new.txt").read_text(encoding="utf-8") == "created-by-worker\n"

    # Restore post-integrated hash -> undo succeeds cleanly!
    (proj / "data.txt").write_text("v2-worker\n", encoding="utf-8")
    ok2, _msg2 = swarm_workspace.restore_non_git_backup(proj, "r-drift")
    assert ok2 is True
    assert (proj / "data.txt").read_text(encoding="utf-8") == "v1\n"
    assert not (proj / "new.txt").exists()


def test_restore_non_git_backup_blocks_when_created_file_edited_by_user(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()

    lease = swarm_workspace.provision_non_git_workspace(
        proj, "r-created-drift", "w1", mode="isolated_copy", owned_paths=["new.txt"]
    )
    (lease.workspace_path / "new.txt").write_text("worker-new\n", encoding="utf-8")
    swarm_workspace.backup_non_git_files(proj, "r-created-drift", (), added_paths=["new.txt"])
    swarm_workspace.integrate_non_git_copy(proj, lease, apply=True)

    # User edits newly created file -> undo MUST refuse to delete it!
    (proj / "new.txt").write_text("user-kept-content\n", encoding="utf-8")
    ok, msg = swarm_workspace.restore_non_git_backup(proj, "r-created-drift")
    assert ok is False
    assert "drift" in msg.lower()
    assert (proj / "new.txt").read_text(encoding="utf-8") == "user-kept-content\n"


def test_integrate_non_git_copy_rejects_symlink_destination(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "target.txt"
    victim.write_text("SAFE\n", encoding="utf-8")

    lease = swarm_workspace.provision_non_git_workspace(
        proj, "r-int-sym", "w1", mode="isolated_copy", owned_paths=["escape/target.txt"]
    )
    ws_file = lease.workspace_path / "escape" / "target.txt"
    ws_file.parent.mkdir(parents=True, exist_ok=True)
    ws_file.write_text("PWNED\n", encoding="utf-8")

    link = proj / "escape"
    _make_dir_link(link, outside)
    try:
        with pytest.raises(swarm_workspace.WorkspaceError):
            swarm_workspace.integrate_non_git_copy(proj, lease, apply=True)
        assert victim.read_text(encoding="utf-8") == "SAFE\n"
    finally:
        swarm_resilience.safe_remove_tree(link, boundary=proj)


def test_isolated_copy_ignored_dirs_aligned(tmp_path: Path) -> None:
    assert ".worktrees" in swarm_workspace._IGNORED_DIRS
    assert ".venv" in swarm_workspace._IGNORED_DIRS
    assert "venv" in swarm_workspace._IGNORED_DIRS

    proj = tmp_path / "proj"
    (proj / ".venv" / "lib").mkdir(parents=True)
    (proj / ".venv" / "lib" / "site.py").write_text("x = 1\n", encoding="utf-8")
    (proj / ".worktrees" / "wt1").mkdir(parents=True)
    (proj / ".worktrees" / "wt1" / "stale.py").write_text("x = 1\n", encoding="utf-8")
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "app.py").write_text("ok = True\n", encoding="utf-8")

    lease = swarm_workspace.provision_non_git_workspace(proj, "r-ign", "w1", mode="isolated_copy")
    assert (lease.workspace_path / "src" / "app.py").is_file()
    assert not (lease.workspace_path / ".venv").exists()
    assert not (lease.workspace_path / ".worktrees").exists()


# ---------------------------------------------------------------------------
# 7. Atomic writes & redacted write_conflict_patch(services=...)
# ---------------------------------------------------------------------------


def test_write_conflict_patch_atomic_and_redacted_with_services(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    secret_val = "HOST_ONLY_CANARY_9876543210"
    api_canary = "sk" + "-proj-" + "1234567890abcdef1234"

    def _fake_diff_git(args, cwd, *, timeout_s=30.0):
        diff_body = f"+TOKEN = '{secret_val}'\n+API_KEY='{api_canary}'\n"
        return subprocess.CompletedProcess(["git", *args], 0, diff_body, "")

    monkeypatch.setattr(swarm_workspace, "_run_git", _fake_diff_git)

    replace_calls: list[Path] = []
    real_replace = os.replace

    def _spy_replace(src: os.PathLike[str] | str, dst: os.PathLike[str] | str) -> None:
        replace_calls.append(Path(dst))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _spy_replace)
    fake_services = SimpleNamespace(
        redaction=SimpleNamespace(redact=lambda txt: txt.replace(secret_val, "[REDACTED]"))
    )

    rel_patch = swarm_workspace.write_conflict_patch(
        repo,
        "r-patch",
        "w1",
        "HEAD",
        "swarm/r-patch/w1",
        ["app.py"],
        services=fake_services,
    )
    patch_path = repo / rel_patch
    assert patch_path.is_file()
    content = patch_path.read_text(encoding="utf-8")
    assert secret_val not in content
    assert api_canary not in content
    assert "<redacted>" in content
    assert any(p.name == "conflict-w1.patch" for p in replace_calls)
    assert list(patch_path.parent.glob("*.tmp")) == []


def test_backup_non_git_files_writes_manifest_atomically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "a.txt").write_text("hello\n", encoding="utf-8")

    replace_calls: list[Path] = []
    real_replace = os.replace

    def _spy_replace(src: os.PathLike[str] | str, dst: os.PathLike[str] | str) -> None:
        replace_calls.append(Path(dst))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _spy_replace)
    swarm_workspace.backup_non_git_files(proj, "r-atomic", ["a.txt"])
    assert any(p.name == "_backup_manifest.json" for p in replace_calls)
    manifest_dir = proj / ".swarm" / "backups" / "r-atomic"
    assert list(manifest_dir.glob("*.tmp")) == []


# ---------------------------------------------------------------------------
# 8. remote_scoped POSIX-only normalization (never Path.resolve() on nt)
# ---------------------------------------------------------------------------


def test_remote_scoped_posix_normalization_on_nt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _FakeNtOs:
        name = "nt"

        def __getattr__(self, attr: str) -> Any:
            return getattr(os, attr)

    monkeypatch.setattr(swarm_workspace, "os", _FakeNtOs())

    def _forbid_resolve(self: Path, strict: bool = False) -> Path:
        raise AssertionError("Path.resolve() must not be called in remote_scoped mode")

    monkeypatch.setattr(Path, "resolve", _forbid_resolve)

    res = swarm_workspace.resolve_workspace_mode(Path("/workspace/app"), "remote_scoped")
    assert res.effective_mode == "remote_scoped"

    assert (
        swarm_workspace.normalize_remote_path("/workspace/app/src/a.py", remote_root="/workspace/app")
        == "/workspace/app/src/a.py"
    )
    assert swarm_workspace.normalize_remote_path("src\\sub\\a.py") == "src/sub/a.py"
    assert swarm_workspace.normalize_remote_path("./src/a.py") == "src/a.py"

    for bad in (
        "../etc/passwd",
        "/workspace/app/../secret",
        r"\\?\UNC\host\share\x",
        "src/file.py:ads",
    ):
        with pytest.raises(swarm_workspace.WorkspaceError):
            swarm_workspace.normalize_remote_path(bad, remote_root="/workspace/app")

    with pytest.raises(swarm_workspace.WorkspaceError):
        swarm_workspace.normalize_remote_path("/etc/passwd", remote_root="/workspace/app")

    lease = swarm_workspace.provision_remote_scoped_workspace(
        Path("/workspace/app"),
        "r-rem",
        "w1",
        owned_paths=["/workspace/app/src/a.py", "docs\\readme.md"],
        read_only_paths=["/workspace/app/secrets/"],
    )
    assert lease.owned_paths == ("/workspace/app/src/a.py", "docs/readme.md")
    assert lease.read_only_paths == ("/workspace/app/secrets",)
    assert isinstance(PurePosixPath(lease.owned_paths[0]), PurePosixPath)


# ---------------------------------------------------------------------------
# 9. ensure_worktree_committed repo lock & cleanup_git_worktree OSError safety
# ---------------------------------------------------------------------------


def test_ensure_worktree_committed_acquires_repo_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    lease = swarm_workspace.provision_git_worktree(repo, "r-lock", "w1", owned_paths=["app.py"])
    (lease.workspace_path / "app.py").write_text("X = 9\n", encoding="utf-8")

    locked_roots: list[Path] = []
    real_get_lock = swarm_workspace._get_repo_lock

    def _spy_lock(root: Path):
        locked_roots.append(root.resolve())
        return real_get_lock(root)

    monkeypatch.setattr(swarm_workspace, "_get_repo_lock", _spy_lock)
    ok, committed, _msg = swarm_workspace.ensure_worktree_committed(
        lease.workspace_path, worker_id="w1"
    )
    assert ok is True
    assert committed is True
    assert repo.resolve() in locked_roots


def test_cleanup_git_worktree_handles_oserror_safely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    lease = swarm_workspace.provision_git_worktree(repo, "r-oserr", "w1")

    def _boom(*args, **kwargs):
        raise OSError("simulated Windows sharing violation")

    monkeypatch.setattr(swarm_resilience, "safe_remove_tree", _boom)

    def _fail_git(args, cwd, *, timeout_s=30.0):
        if args and args[0] == "worktree" and len(args) > 1 and args[1] == "remove":
            raise OSError("simulated git worktree remove lock")
        return subprocess.CompletedProcess(["git", *args], 0, "", "")

    monkeypatch.setattr(swarm_workspace, "_run_git", _fail_git)
    result = swarm_workspace.cleanup_git_worktree(repo, lease.workspace_path, branch_name=lease.branch_name)
    assert result is False


# ---------------------------------------------------------------------------
# 10. inspect_git_worktree_changes propagates git failures
# ---------------------------------------------------------------------------


def test_inspect_git_worktree_changes_raises_on_git_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    base_sha = swarm_workspace.get_git_head_sha(repo)

    # Non-zero returncode from git diff must raise WorkspaceError.
    def _fail_diff(args, cwd, *, timeout_s=30.0):
        if "diff" in args:
            return subprocess.CompletedProcess(["git", *args], 128, "", "fatal: bad revision")
        return subprocess.CompletedProcess(["git", *args], 0, "", "")

    monkeypatch.setattr(swarm_workspace, "_run_git", _fail_diff)
    with pytest.raises(swarm_workspace.WorkspaceError, match="diff"):
        swarm_workspace.inspect_git_worktree_changes(repo, base_sha)

    # Non-zero returncode from git ls-files must raise WorkspaceError.
    def _fail_ls(args, cwd, *, timeout_s=30.0):
        if "ls-files" in args:
            return subprocess.CompletedProcess(["git", *args], 128, "", "fatal: index corrupt")
        return subprocess.CompletedProcess(["git", *args], 0, "", "")

    monkeypatch.setattr(swarm_workspace, "_run_git", _fail_ls)
    with pytest.raises(swarm_workspace.WorkspaceError, match="ls-files"):
        swarm_workspace.inspect_git_worktree_changes(repo, base_sha)

    # SubprocessError must raise WorkspaceError.
    def _timeout_git(args, cwd, *, timeout_s=30.0):
        raise subprocess.TimeoutExpired(["git", *args], timeout_s)

    monkeypatch.setattr(swarm_workspace, "_run_git", _timeout_git)
    with pytest.raises(swarm_workspace.WorkspaceError):
        swarm_workspace.inspect_git_worktree_changes(repo, base_sha)
