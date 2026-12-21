"""Regression tests for Wave ZS-W2 Lane W2-A (git_exec SSOT, worktree caps, S4B bounds)."""

from __future__ import annotations

import ast
import inspect
import json
import os
import subprocess
import threading
from pathlib import Path
from unittest import mock

import pytest


def _git_init_repo(repo: Path, files: dict[str, str]) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Repo User",
        "GIT_AUTHOR_EMAIL": "repo@example.com",
        "GIT_COMMITTER_NAME": "Repo User",
        "GIT_COMMITTER_EMAIL": "repo@example.com",
        "GIT_TERMINAL_PROMPT": "0",
    }
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True, env=env)
    subprocess.run(["git", "config", "user.name", "Repo User"], cwd=str(repo), check=True, capture_output=True, env=env)
    subprocess.run(["git", "config", "user.email", "repo@example.com"], cwd=str(repo), check=True, capture_output=True, env=env)
    for rel, content in files.items():
        fp = repo / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(repo), check=True, capture_output=True, env=env)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True, env=env)
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo), check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


def test_git_exec_scrubs_all_redirect_vars_and_ignores_decoy_repo(tmp_path: Path) -> None:
    from _runner import git_exec

    target = tmp_path / "target"
    decoy = tmp_path / "decoy"
    t_sha = _git_init_repo(target, {"t.txt": "target\n"})
    d_sha = _git_init_repo(decoy, {"d.txt": "decoy\n"})
    assert t_sha != d_sha

    dirty_env = {
        "GIT_DIR": str(decoy / ".git"),
        "GIT_WORK_TREE": str(decoy),
        "GIT_INDEX_FILE": str(decoy / ".git" / "index"),
        "GIT_OBJECT_DIRECTORY": str(decoy / ".git" / "objects"),
        "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(decoy / ".git" / "objects"),
        "GIT_COMMON_DIR": str(decoy / ".git"),
        "GIT_PREFIX": "sub/",
        "GIT_SUPER_PREFIX": "sup/",
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "GIT_CONFIG": str(decoy / ".git" / "config"),
        "GIT_EXEC_PATH": str(tmp_path),
        "GIT_NAMESPACE": "ns",
    }
    with mock.patch.dict(os.environ, dirty_env):
        cleaned = git_exec.scrubbed_git_env()
        for key in dirty_env:
            assert key not in cleaned
        assert cleaned.get("GIT_TERMINAL_PROMPT") == "0"
        res = git_exec.run_git(["rev-parse", "HEAD"], cwd=target, readonly=True)
        assert res.returncode == 0
        assert res.stdout.strip() == t_sha

    cmd = git_exec.build_git_cmd(["status"], cwd=target, readonly=True)
    assert "--no-optional-locks" in cmd
    assert "core.quotepath=false" in cmd
    if os.name == "nt":
        assert "core.longpaths=true" in cmd


def test_git_exec_identity_fallback_preserves_configured_user(tmp_path: Path) -> None:
    from _runner import git_exec

    repo = tmp_path / "id_repo"
    _git_init_repo(repo, {"a.txt": "1\n"})
    assert git_exec.identity_fallback_args(repo) == []


def test_worktrees_git_config_byte_limits_honor_zero_and_env(tmp_path: Path) -> None:
    from _runner import worktrees_git as wg

    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("HERMES_SWARM_MAX_SINGLE_FILE_COMMIT_BYTES", None)
        with mock.patch.object(wg, "_read_config_value", return_value=0):
            assert wg._resolve_commit_byte_limit(0, "max_single_file_commit_bytes", "HERMES_SWARM_MAX_SINGLE_FILE_COMMIT_BYTES") == 0
        with mock.patch.object(wg, "_read_config_value", return_value=4096):
            assert wg._resolve_commit_byte_limit(0, "max_single_file_commit_bytes", "HERMES_SWARM_MAX_SINGLE_FILE_COMMIT_BYTES") == 4096
        assert wg._resolve_commit_byte_limit(2048, "max_single_file_commit_bytes", "HERMES_SWARM_MAX_SINGLE_FILE_COMMIT_BYTES") == 2048

    with mock.patch.dict(os.environ, {"HERMES_SWARM_NOTEBOOK_OUTPUT_STRIP_BYTES": "1024"}):
        assert wg._resolve_commit_byte_limit(0, "notebook_output_strip_bytes", "HERMES_SWARM_NOTEBOOK_OUTPUT_STRIP_BYTES") == 1024

    # Default 0 preserves oversized notebook outputs; env override rejects oversized files cleanly.
    repo = tmp_path / "nb_repo"
    _git_init_repo(repo, {"README.md": "hi\n"})
    nb_path = repo / "demo.ipynb"
    nb_doc = {
        "cells": [
            {
                "cell_type": "code",
                "source": ["print(1)"],
                "outputs": [{"output_type": "stream", "text": ["x" * 4096]}],
                "execution_count": 1,
            }
        ],
        "metadata": {},
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    nb_path.write_text(json.dumps(nb_doc), encoding="utf-8")
    with mock.patch.dict(os.environ, {"HERMES_SWARM_MAX_SINGLE_FILE_COMMIT_BYTES": "100"}):
        ok, err, did = wg._stage_and_commit_worktree(str(repo), "too big")
        assert ok is False and did is False
        assert "oversized" in err.lower()
    with mock.patch.dict(os.environ, {"HERMES_SWARM_MAX_SINGLE_FILE_COMMIT_BYTES": "0", "HERMES_SWARM_NOTEBOOK_OUTPUT_STRIP_BYTES": "0"}):
        ok, err, did = wg._stage_and_commit_worktree(str(repo), "keep outputs")
        assert ok is True and did is True, err
        saved = json.loads(nb_path.read_text(encoding="utf-8"))
        assert len(saved["cells"][0]["outputs"]) == 1


def test_workstream_land_blocks_ignored_clobber_and_preserves_user_identity(tmp_path: Path) -> None:
    import bus as bus_mod
    from _bus import workstreams as ws_mod
    from _runner import worktrees_git as wg

    repo = tmp_path / "ws_repo"
    _git_init_repo(repo, {"README.md": "hi\n", ".gitignore": "local.dat\n"})
    bus_dir = tmp_path / "bus"
    bus_dir.mkdir()
    conn = bus_mod.connect(str(bus_dir / "swarm_bus.db"))
    try:
        bus_mod.scope_open(
            conn,
            root_swarm_id="sc-ws",
            scope_id="sc-ws",
            owner_session="sess-owner",
            vision_anchor="ws test",
            loop_spec={"project_root": str(repo)},
        )
        ws_mod.workstream_create(conn, "sc-ws", "api", title="API")
        lane = wg.provision_worker_worktree(str(repo), str(bus_dir), "sc-ws", "l1", conn=conn)
        wt = Path(lane["worktree_path"])
        (wt / "local.dat").write_text("SWARM\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(wt), "add", "-f", "local.dat"], check=True, capture_output=True)
        ok, err, did = wg._stage_and_commit_worktree(str(wt), "force add ignored")
        assert ok is True, err
        (repo / "local.dat").write_text("USER_IGNORED\n", encoding="utf-8")

        res = ws_mod.workstream_land(conn, "sc-ws", "api", project_root=str(repo), branch=lane["branch_name"])
        assert res.get("ok") is False
        assert res.get("conflicts")
        assert res["conflicts"][0]["reason"] == "dirty_overlap"
        assert (repo / "local.dat").read_text(encoding="utf-8") == "USER_IGNORED\n"
        # Also verify configured identity returns empty fallback args.
        assert ws_mod._git_identity_args(str(repo)) == []
    finally:
        conn.close()


def test_workstream_land_rename_overlap_checks_both_paths() -> None:
    from _bus import workstreams as ws_mod

    src = inspect.getsource(ws_mod.workstream_land)
    assert "old_p = entries[i]" in src
    assert 'dirty_paths.add(os.path.normcase(raw_p.replace("\\\\", "/").lstrip("./")))' in src
    assert "commit.gpgsign=false" not in src


def test_topology_gate_has_no_dead_git_helper_and_git_exec_ignores_decoy(tmp_path: Path) -> None:
    from _runner import git_exec, topology_gate as tg

    assert not hasattr(tg, "_fast_git_tracked_count")
    target = tmp_path / "target"
    decoy = tmp_path / "decoy"
    _git_init_repo(target, {"a.py": "1\n", "b.py": "2\n"})
    _git_init_repo(decoy, {"x.py": "1\n"})
    with mock.patch.dict(os.environ, {"GIT_DIR": str(decoy / ".git"), "GIT_WORK_TREE": str(decoy)}):
        res = git_exec.run_git(["ls-files"], cwd=target, readonly=True)
    assert res.returncode == 0
    assert sorted(ln for ln in res.stdout.splitlines() if ln.strip()) == ["a.py", "b.py"]


def test_radix_obs_and_prewarm_and_retention_are_bounded() -> None:
    from _bus import blobs
    from _runner import spawn
    from _runner.packets import radix

    radix.reset_radix_stats()
    try:
        for i in range(radix._RADIX_OBS_CAP + 25):
            radix.record_compiled(f"sc-{i}", "a1", shared_prefix_chars=10, total_chars=20)
        assert len(radix._RADIX_OBS) <= radix._RADIX_OBS_CAP
        assert len(radix._RADIX_LATEST_SCOPE) <= radix._RADIX_OBS_CAP
        assert "sc-0" not in radix._RADIX_OBS
        assert f"sc-{radix._RADIX_OBS_CAP + 24}" in radix._RADIX_OBS
    finally:
        radix.reset_radix_stats()

    with spawn._PREWARM_LOCK:
        saved_t = dict(spawn._PREWARM_THREADS)
        saved_c = dict(spawn._PREWARM_CANCEL)
        spawn._PREWARM_THREADS.clear()
        spawn._PREWARM_CANCEL.clear()
        try:
            done_thread = threading.Thread(target=lambda: None)
            done_thread.start()
            done_thread.join(timeout=2.0)
            spawn._PREWARM_THREADS["dead-1"] = done_thread
            spawn._PREWARM_CANCEL["dead-1"] = threading.Event()
            spawn._PREWARM_CANCEL["orphan-1"] = threading.Event()
            spawn._prune_prewarm_locked()
            assert "dead-1" not in spawn._PREWARM_THREADS
            assert "orphan-1" not in spawn._PREWARM_CANCEL
        finally:
            spawn._PREWARM_THREADS.clear()
            spawn._PREWARM_CANCEL.clear()
            spawn._PREWARM_THREADS.update(saved_t)
            spawn._PREWARM_CANCEL.update(saved_c)

    assert blobs._LAST_RETENTION_TS_CAP >= 32


def test_proc_tree_restype_and_atomic_lane_drop() -> None:
    from _runner import proc_tree

    src = Path(proc_tree.__file__).read_text(encoding="utf-8")
    assert "k32.GetExitCodeProcess.restype = ctypes.c_int" in src
    assert "k32.CloseHandle.restype = ctypes.c_int" in src

    lid = "test-lid-w2a"
    with proc_tree._LOCK:
        proc_tree._LANE_PROCESSES[("sc-w2a", "cs-w2a")] = {999999: {}}
    with proc_tree._SWEEP_LOCK:
        proc_tree._WIN_LANE_PIDS[lid] = {999999}
        proc_tree._WIN_JOBS[lid] = 12345
    job_h = proc_tree._drop_lane_state_locked(lid, "sc-w2a", "cs-w2a")
    assert job_h == 12345
    assert ("sc-w2a", "cs-w2a") not in proc_tree._LANE_PROCESSES
    assert lid not in proc_tree._WIN_LANE_PIDS
    assert lid not in proc_tree._WIN_JOBS
