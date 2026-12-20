"""Wave 0.3 verification: NC-11 direct non-deferred hive_* tools, worktree/merge hardening, cyclic edges, lifecycle guards, and B-11 unbounded active liveness."""
from __future__ import annotations

import concurrent.futures
import json
import os
import pathlib
import subprocess
import sys
import time
import types
from unittest import mock

import pytest

PLUGIN_DIR = pathlib.Path(__file__).resolve().parents[1]
HERMES_AGENT_DIR = next(
    (
        p
        for p in [
            PLUGIN_DIR.parent / "hermes-agent",
            pathlib.Path.home() / "AppData/Local/hermes/hermes-agent",
        ]
        if (p / "agent").is_dir()
    ),
    None,
)


def _git(cwd: pathlib.Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    cmd = ["git"]
    if os.name == "nt":
        cmd.extend(["-c", "core.longpaths=true"])
    cmd.extend(["-C", str(cwd), *args])
    return subprocess.run(cmd, capture_output=True, text=True, check=False, env=env)


def _init_git_repo(repo_dir: pathlib.Path, *, configure_identity: bool = True) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    assert _git(repo_dir, "init").returncode == 0
    if configure_identity:
        assert _git(repo_dir, "config", "user.email", "test@example.com").returncode == 0
        assert _git(repo_dir, "config", "user.name", "Test User").returncode == 0
    (repo_dir / ".gitignore").write_text("dist/\ncoverage/\n.next/\ntarget/\n", encoding="utf-8")
    (repo_dir / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    assert _git(repo_dir, "add", ".gitignore", "app.py").returncode == 0
    commit_args = ["commit", "-m", "init"]
    if not configure_identity:
        commit_args = ["-c", "user.name=Init", "-c", "user.email=init@local", *commit_args]
    assert _git(repo_dir, *commit_args).returncode == 0
    sha = _git(repo_dir, "rev-parse", "HEAD")
    assert sha.returncode == 0
    return sha.stdout.strip()


@pytest.fixture()
def wave0_env(tmp_path, monkeypatch):
    from _kit import load as _kit_load; bus = _kit_load("bus"); event_hub = _kit_load("event_hub"); loop_driver = _kit_load("loop_driver")

    hh_dir = tmp_path / "hermes-home"
    hh_dir.mkdir(parents=True, exist_ok=True)
    ws_dir = tmp_path / "repo"
    ws_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh_dir))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("HERMES_SESSION_ID", "sess_w03_pri")
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    monkeypatch.delenv("HERMES_SESSION_KEY", raising=False)
    loop_driver.reset_runtime_for_start()
    event_hub.LIVE_MEMBER_STREAM.clear()

    db = bus.db_path_for_owner("sess_w03_pri")
    conn = bus.connect(db)
    yield hh_dir, ws_dir, conn, db
    event_hub.LIVE_MEMBER_STREAM.clear()
    bus.close_pooled(db)


# ── NC-11: Direct Non-Deferred hive_* Tools on ALL Teammates ─────────────────

def test_nc11_promote_direct_hive_tools_coordinator_worker_mcp_and_snapshot_freeze(wave0_env):
    from _kit import load as _kit_load; bus = _kit_load("bus"); loop_driver = _kit_load("loop_driver"); schemas = _kit_load("schemas")

    _hh, ws_dir, conn, _db = wave0_env

    # 1. Coordinator receives all 9 hive_* tools directly, strips bridge when no MCP deferred tools remain,
    #    dedupes existing tools, cleans deferred catalogs, and freezes _tool_snapshot_generation.
    coord_child = types.SimpleNamespace(
        tools=[
            {"type": "function", "function": {"name": "read_file", "description": "Read", "parameters": {"type": "object"}}},
            {
                "type": "function",
                "function": {
                    "name": "tool_search",
                    "description": (
                        "Search 9 additional tools.\n\n"
                        "Deferred tool catalog (call schemas via `tool_describe`, invoke via `tool_call`):\n"
                        "- hive_submit: Report completion.\n"
                        "swarm-collab tools (6):\n"
                        "hive_artifact, hive_inbox, hive_memory, hive_post, hive_review, hive_task\n"
                        "swarm-manage tools (2):\n"
                        "hive_scope, hive_spawn"
                    ),
                    "parameters": {"type": "object"},
                },
            },
            {"type": "function", "function": {"name": "tool_describe", "description": "Desc", "parameters": {"type": "object"}}},
            {"type": "function", "function": {"name": "tool_call", "description": "Call", "parameters": {"type": "object"}}},
        ],
        valid_tool_names={"read_file", "tool_search", "tool_describe", "tool_call"},
        _deferred_tool_names={"hive_submit", "hive_post", "hive_scope", "hive_spawn"},
        _tool_search_catalog=[{"name": "hive_post"}, {"name": "hive_scope"}],
        _tool_snapshot_generation=3,
        enabled_toolsets=["swarm-leaf", "swarm-collab", "swarm-manage", "file", "terminal"],
        disabled_toolsets=[],
    )

    promoted_coord = loop_driver._promote_direct_hive_tools(
        coord_child,
        role_profile="coordinator",
        allowed_toolsets=["swarm-leaf", "swarm-collab", "swarm-manage", "file", "terminal"],
    )
    all_9 = {s["name"] for s in schemas.ALL_SCHEMAS}
    assert set(promoted_coord) == all_9 and len(all_9) == 9
    coord_tool_names = [t["function"]["name"] for t in coord_child.tools]
    assert len(coord_tool_names) == len(set(coord_tool_names))  # deduped
    assert all_9 <= set(coord_tool_names)
    assert all_9 <= coord_child.valid_tool_names
    assert not ({"tool_search", "tool_describe", "tool_call"} & set(coord_tool_names))
    assert not ({"tool_search", "tool_describe", "tool_call"} & coord_child.valid_tool_names)
    assert coord_child._deferred_tool_names == set()
    assert coord_child._tool_search_catalog == []
    assert coord_child._tool_snapshot_generation == 2_147_483_647

    # Calling promote a second time is idempotent and never duplicates schemas
    loop_driver._promote_direct_hive_tools(coord_child, role_profile="coordinator")
    assert len(coord_child.tools) == len(coord_tool_names)

    # 2. Non-managing worker receives exactly the 6 direct leaf tools (not hive_scope/hive_spawn/hive_task)
    worker_child = types.SimpleNamespace(
        tools=[
            {"type": "function", "function": {"name": "read_file", "description": "Read", "parameters": {"type": "object"}}},
            {
                "type": "function",
                "function": {
                    "name": "tool_search",
                    "description": (
                        "Search 7 additional tools.\n\n"
                        "Deferred tool catalog (call schemas via `tool_describe`, invoke via `tool_call`):\n"
                        "- hive_submit\n"
                        "swarm-collab tools (6):\n"
                        "hive_artifact, hive_inbox, hive_memory, hive_post, hive_review, hive_task"
                    ),
                    "parameters": {"type": "object"},
                },
            },
            {"type": "function", "function": {"name": "tool_describe", "description": "Desc", "parameters": {"type": "object"}}},
            {"type": "function", "function": {"name": "tool_call", "description": "Call", "parameters": {"type": "object"}}},
        ],
        valid_tool_names={"read_file", "tool_search", "tool_describe", "tool_call"},
        _deferred_tool_names={"hive_submit", "hive_post", "hive_inbox"},
        _tool_snapshot_generation=1,
    )
    promoted_worker = loop_driver._promote_direct_hive_tools(
        worker_child,
        role_profile="coder",
        allowed_toolsets=["swarm-leaf", "swarm-collab", "file", "terminal"],
    )
    expected_6 = {"hive_submit", "hive_post", "hive_inbox", "hive_memory", "hive_artifact", "hive_review"}
    assert set(promoted_worker) == expected_6
    worker_tool_names = {t["function"]["name"] for t in worker_child.tools}
    assert expected_6 <= worker_tool_names
    assert not ({"hive_scope", "hive_spawn", "hive_task"} & worker_tool_names)
    assert not ({"tool_search", "tool_describe", "tool_call"} & worker_tool_names)
    assert worker_child._tool_snapshot_generation == 2_147_483_647

    # 3. Worker WITH remaining deferred MCP tools keeps bridge tools with hive_* stripped from listing/catalog
    mcp_worker = types.SimpleNamespace(
        tools=[
            {"type": "function", "function": {"name": "read_file", "description": "Read", "parameters": {"type": "object"}}},
            {
                "type": "function",
                "function": {
                    "name": "tool_search",
                    "description": (
                        "Search 10 additional tools.\n\n"
                        "Deferred tool catalog (call schemas via `tool_describe`, invoke via `tool_call`):\n"
                        "github tools (2):\n"
                        "mcp__github__create_issue, mcp__github__list_prs\n"
                        "swarm-collab tools (6):\n"
                        "hive_artifact, hive_inbox, hive_memory, hive_post, hive_review, hive_task"
                    ),
                    "parameters": {"type": "object"},
                },
            },
            {"type": "function", "function": {"name": "tool_describe", "description": "Desc", "parameters": {"type": "object"}}},
            {"type": "function", "function": {"name": "tool_call", "description": "Call", "parameters": {"type": "object"}}},
        ],
        valid_tool_names={"read_file", "tool_search", "tool_describe", "tool_call"},
        _deferred_tool_names={"hive_submit", "hive_post", "mcp__github__create_issue"},
        _tool_search_catalog=[{"name": "hive_post"}, {"name": "mcp__github__create_issue"}],
        _tool_snapshot_generation=2,
    )
    loop_driver._promote_direct_hive_tools(
        mcp_worker,
        role_profile="coder",
        allowed_toolsets=["swarm-leaf", "swarm-collab", "mcp-github", "file"],
    )
    mcp_names = {t["function"]["name"] for t in mcp_worker.tools}
    assert expected_6 <= mcp_names
    assert {"tool_search", "tool_describe", "tool_call"} <= mcp_names
    assert mcp_worker._deferred_tool_names == {"mcp__github__create_issue"}
    assert [e["name"] for e in mcp_worker._tool_search_catalog] == ["mcp__github__create_issue"]
    ts_schema = next(t for t in mcp_worker.tools if t["function"]["name"] == "tool_search")
    assert "mcp__github__create_issue" in ts_schema["function"]["description"]
    assert "hive_post" not in ts_schema["function"]["description"]
    assert "swarm-collab" not in ts_schema["function"]["description"]

    # 4. Frozen generation survives real hermes-agent tool_snapshot._publish_tool_snapshot refresh!
    if HERMES_AGENT_DIR is not None:
        if str(HERMES_AGENT_DIR) not in sys.path:
            sys.path.insert(0, str(HERMES_AGENT_DIR))
        try:
            from agent import tool_snapshot as ts_mod
        except ModuleNotFoundError as exc:
            if "ruamel" in str(exc):
                pytest.skip("hermes-agent tool_snapshot requires optional ruamel.yaml in pytest env")
            raise

        before_tools = list(coord_child.tools)
        before_valid = set(coord_child.valid_tool_names)
        pub_res = ts_mod._publish_tool_snapshot(
            coord_child,
            [{"type": "function", "function": {"name": "tool_search", "description": "re-deferred", "parameters": {"type": "object"}}}],
            {"tool_search"},
            snapshot_generation=999,
            built_generation=999,
            selection=((), ()),
            staged_engine_names=set(),
            content_aware=True,
            prefix_registered=None,
        )
        assert pub_res is None
        assert coord_child.tools == before_tools
        assert coord_child.valid_tool_names == before_valid

    # 5. Prose deferral workaround removed from compile_work_packet
    bus.scope_open(conn, root_swarm_id="sw-nc11", owner_session="sess_w03_pri", vision_anchor="Direct tools", loop_spec={"project_root": str(ws_dir)})
    st_id = bus.step_create(conn, "sw-nc11", "coder-1", role_profile="coder", work_packet={"objective": "Implement X"})
    st_row = bus.step_get(conn, "sw-nc11", st_id)
    assert st_row is not None
    pkt = loop_driver.compile_work_packet(conn, "sw-nc11", st_row)
    assert "Do NOT call tool_search or tool_describe for hive_*" not in pkt


# ── NC-2a: Safe Windows NTFS Junction / Symlink Unlinking ────────────────────

def test_nc2a_unlink_worktree_junctions_preserves_target_deps_intact(wave0_env, tmp_path):
    from _kit import load as _kit_load; loop_driver = _kit_load("loop_driver"); path_utils = _kit_load("path_utils")

    hh_dir, ws_dir, _conn, _db = wave0_env
    base_sha = _init_git_repo(ws_dir)

    # Create real .venv and node_modules with sentinel files in project_root
    real_venv = ws_dir / ".venv"
    (real_venv / "Scripts").mkdir(parents=True, exist_ok=True)
    venv_sentinel = real_venv / "Scripts" / "sentinel.txt"
    venv_sentinel.write_text("KEEP_REAL_VENV", encoding="utf-8")

    real_nm = ws_dir / "node_modules"
    (real_nm / "pkg").mkdir(parents=True, exist_ok=True)
    nm_sentinel = real_nm / "pkg" / "index.js"
    nm_sentinel.write_text("module.exports = 42;\n", encoding="utf-8")

    bus_root = hh_dir / "plugin-data" / "swarm-bus"
    wt = loop_driver.provision_worker_worktree(ws_dir, bus_root, "sw-junc", "lane-1", base_sha)
    assert wt["ok"] is True
    wt_path = pathlib.Path(wt["worktree_path"])

    # Verify hydration created junctions/symlinks inside worktree
    wt_venv = wt_path / ".venv"
    wt_nm = wt_path / "node_modules"
    assert wt_venv.exists() and path_utils.is_symlink_or_reparse(wt_venv)
    assert wt_nm.exists() and path_utils.is_symlink_or_reparse(wt_nm)

    # Also test a nested dep junction (e.g. packages/node_modules)
    extra_target = tmp_path / "external_target_dir"
    extra_target.mkdir()
    extra_sentinel = extra_target / "important.txt"
    extra_sentinel.write_text("DO_NOT_DELETE", encoding="utf-8")
    nested_parent = wt_path / "web"
    nested_parent.mkdir(exist_ok=True)
    nested_link = nested_parent / "node_modules"
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(nested_link), str(extra_target)], capture_output=True, check=True)
    else:
        os.symlink(str(extra_target), str(nested_link))
    assert path_utils.is_symlink_or_reparse(nested_link)

    # Remove worktree via _remove_single_worktree
    loop_driver._remove_single_worktree(str(ws_dir), str(wt_path), wt["branch_name"])

    assert not wt_path.exists()
    # ALL target directories and sentinel files MUST survive 100% intact!
    assert venv_sentinel.is_file() and venv_sentinel.read_text(encoding="utf-8") == "KEEP_REAL_VENV"
    assert nm_sentinel.is_file() and nm_sentinel.read_text(encoding="utf-8") == "module.exports = 42;\n"
    assert extra_sentinel.is_file() and extra_sentinel.read_text(encoding="utf-8") == "DO_NOT_DELETE"


# ── NC-2b/c + NC-12 + NC-13 + NC-14 + NC-15: Worktrees, CAS, Lock, Integrate ─

def test_nc12_nc14_failed_conflicting_worktree_never_clobbers_and_cas_survives_cleanup(wave0_env):
    from _kit import load as _kit_load; bus = _kit_load("bus"); loop_driver = _kit_load("loop_driver")

    hh_dir, ws_dir, conn, db = wave0_env
    base_sha = _init_git_repo(ws_dir)
    bus_root = hh_dir / "plugin-data" / "swarm-bus"

    bus.scope_open(conn, root_swarm_id="sw-noclob", owner_session="sess_w03_pri", vision_anchor="No clobber", loop_spec={"project_root": str(ws_dir), "base_sha": base_sha})
    wt = loop_driver.provision_worker_worktree(ws_dir, bus_root, "sw-noclob", "bad-lane", base_sha)
    assert wt["ok"] is True
    wt_path = pathlib.Path(wt["worktree_path"])

    st_id = bus.step_create(
        conn,
        "sw-noclob",
        "bad-lane",
        role_profile="coder",
        work_packet={"worktree_path": str(wt_path), "branch_name": wt["branch_name"], "base_sha": base_sha},
    )
    bus.roster_upsert(conn, "sw-noclob", "sess_bad", role_name="bad-lane", role_profile="coder", state="active", worktree_path=str(wt_path))
    conn.execute("UPDATE steps SET status='failed', child_session='sess_bad' WHERE scope_id=? AND step_id=?", ("sw-noclob", st_id))
    conn.commit()

    # Worker corrupts app.py, writes report.md, and creates .gitignored dist/bundle.js + coverage/lcov.info
    (wt_path / "app.py").write_text("VALUE = 999  # BROKEN\n", encoding="utf-8")
    (wt_path / "report.md").write_text("# Failure Diagnostic Report\n", encoding="utf-8")
    (wt_path / "dist").mkdir(parents=True, exist_ok=True)
    (wt_path / "dist" / "bundle.js").write_text("console.log('ignored');\n", encoding="utf-8")
    (wt_path / "coverage").mkdir(parents=True, exist_ok=True)
    (wt_path / "coverage" / "lcov.info").write_text("SF:app.py\n", encoding="utf-8")

    # Collect handback files (simulating failed/cancelled lane harvest)
    handed = loop_driver.collect_worktree_handback_files(
        conn, "sw-noclob", st_id, "bad-lane", str(wt_path), time.time() - 5, project_root=str(ws_dir), base_sha=base_sha
    )
    rels = {h["rel_path"] for h in handed}
    assert "report.md" in rels and "app.py" in rels
    # --ignored files MUST be excluded!
    assert not any(r.startswith("dist/") or r.startswith("coverage/") for r in rels)

    # CRITICAL NC-12: project_root MUST NEVER be overwritten by collect_worktree_handback_files!
    assert (ws_dir / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert not (ws_dir / "report.md").exists()
    assert not (ws_dir / "dist" / "bundle.js").exists()

    # Verify CAS blobs were stored and artifact rows record swarm-blob:// URIs
    rep_entry = next(h for h in handed if h["rel_path"] == "report.md")
    assert rep_entry["uri"].startswith("swarm-blob://")
    assert rep_entry["sha256"]
    art_row = bus.artifact_get(conn, "sw-noclob", "report.md", step_id=st_id)
    assert art_row is not None and str(art_row.get("uri") or "").startswith("swarm-blob://")

    # Clean up worktrees (NC-13: clears roster.worktree_path = '')
    cl = loop_driver.cleanup_scope_worktrees(ws_dir, bus_root, "sw-noclob", conn=conn)
    assert cl["ok"] is True and not wt_path.exists()
    m_after = bus.member_row(conn, "sw-noclob", "sess_bad")
    assert m_after is not None and m_after["worktree_path"] == ""

    # Deliverables MUST survive worktree cleanup via CAS!
    resolved_blob = bus.blob_resolve("sw-noclob", rep_entry["sha256"], db_path=db, owner_session="sess_w03_pri")
    assert resolved_blob is not None and resolved_blob.read_text(encoding="utf-8") == "# Failure Diagnostic Report\n"


def test_nc2bc_nc15_concurrent_merges_git_lock_clean_integrate_and_dirty_conflict(wave0_env):
    from _kit import load as _kit_load; bus = _kit_load("bus"); loop_driver = _kit_load("loop_driver")

    hh_dir, ws_dir, conn, db = wave0_env
    base_sha = _init_git_repo(ws_dir)
    bus_root = hh_dir / "plugin-data" / "swarm-bus"
    scope_id = "sw-conc-merge"
    bus.scope_open(conn, root_swarm_id=scope_id, owner_session="sess_w03_pri", vision_anchor="Concurrent merges", loop_spec={"project_root": str(ws_dir), "base_sha": base_sha})

    # Provision 4 concurrent lanes editing disjoint files
    lanes = []
    for i in range(4):
        lane = f"coder-{i}"
        wt = loop_driver.provision_worker_worktree(ws_dir, bus_root, scope_id, lane, base_sha)
        assert wt["ok"] is True
        wt_p = pathlib.Path(wt["worktree_path"])
        (wt_p / f"mod_{i}.py").write_text(f"MOD = {i}\n", encoding="utf-8")
        # Leave dirty uncommitted file in worktree to exercise _stage_and_commit_worktree too!
        st_id = bus.step_create(conn, scope_id, lane, role_profile="coder", work_packet={"worktree_path": str(wt_p), "branch_name": wt["branch_name"], "base_sha": base_sha})
        lanes.append((st_id, lane, wt["branch_name"], str(wt_p)))

    # Merge all 4 concurrently — _git_repo_lock must serialize cleanly with ZERO race aborts!
    def _do_merge(item):
        st_id, lane, br, wt_p = item
        c = bus.connect(db, pooled=False)
        try:
            return loop_driver.enqueue_and_rebase_worktree(
                c, scope_id, st_id, lane, br, wt_p, str(ws_dir), str(bus_root), base_sha
            )
        finally:
            c.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(_do_merge, lanes))

    assert all(r["ok"] is True and r["state"] == "merged" for r in results), results

    # Before integrate, project_root does NOT yet have mod_0..3.py
    assert not (ws_dir / "mod_0.py").exists()

    # Dirty conflict test: create conflicting uncommitted mod_0.py on project_root -> MUST refuse, not clobber!
    (ws_dir / "mod_0.py").write_text("LOCAL_UNCOMMITTED = True\n", encoding="utf-8")
    dirty_res = loop_driver.integrate_scope_worktrees(conn, scope_id, bus_root=str(bus_root), project_root=str(ws_dir))
    assert dirty_res["ok"] is False
    assert dirty_res["applied"] is False
    assert dirty_res.get("apply_error") == "dirty_project_root_conflict"
    assert "mod_0.py" in (dirty_res.get("conflict_files") or [])
    assert (ws_dir / "mod_0.py").read_text(encoding="utf-8") == "LOCAL_UNCOMMITTED = True\n"

    # Remove dirty file -> clean integrate applies verified integrate branch via --ff-only onto project_root!
    (ws_dir / "mod_0.py").unlink()
    clean_res = loop_driver.integrate_scope_worktrees(conn, scope_id, bus_root=str(bus_root), project_root=str(ws_dir))
    assert clean_res["ok"] is True, clean_res
    assert clean_res["applied"] is True
    assert clean_res["apply_method"] == "ff-only"
    assert clean_res["mirrored_handback_count"] == 0
    for i in range(4):
        assert (ws_dir / f"mod_{i}.py").read_text(encoding="utf-8") == f"MOD = {i}\n"


def test_git_repo_lock_reaps_stale_dead_pid_lockfile_and_windows_longpaths(wave0_env):
    from _kit import load as _kit_load; loop_driver = _kit_load("loop_driver")

    _hh, ws_dir, _conn, _db = wave0_env
    _init_git_repo(ws_dir)
    common_dir = loop_driver._resolve_git_common_dir(ws_dir)
    lock_file = common_dir / "hermes-swarm-git.lock"

    # Write a stale lockfile from a dead PID dated 120s ago
    lock_file.write_text(json.dumps({"pid": 99999999, "ts": time.time() - 120.0}), encoding="utf-8")
    with loop_driver._git_repo_lock(ws_dir, timeout_s=3.0) as locked_dir:
        assert locked_dir == common_dir
        assert lock_file.is_file()
        meta = json.loads(lock_file.read_text(encoding="utf-8"))
        assert meta["pid"] == os.getpid()
        # Reentrant acquisition on the same thread must not deadlock
        with loop_driver._git_repo_lock(ws_dir, timeout_s=1.0):
            assert lock_file.is_file()
    assert not lock_file.exists()

    # Check Windows short-hash threshold (>100 chars) and -c core.longpaths=true
    long_bus_root = ws_dir / ("a" * 65)
    wt_dir, is_hashed = loop_driver._worktree_dir_for_lane(long_bus_root, "scope-1234567890", "lane-1234567890")
    if os.name == "nt":
        assert is_hashed is True
        assert f"{os.sep}wt{os.sep}" in wt_dir
        with mock.patch("subprocess.run") as m_run:
            m_run.return_value = subprocess.CompletedProcess(["git"], 0, "", "")
            loop_driver._run_git(ws_dir, ["status"])
            called_cmd = m_run.call_args[0][0]
            assert "-c" in called_cmd and "core.longpaths=true" in called_cmd


def test_stage_and_commit_worktree_fallback_identity_and_checked_failure(wave0_env, tmp_path):
    from _kit import load as _kit_load; loop_driver = _kit_load("loop_driver")

    _hh, ws_dir, _conn, _db = wave0_env
    # Repo without local user.name/user.email; isolate global git config via monkeypatched subprocess env
    repo_noid = tmp_path / "repo_noid"
    _init_git_repo(repo_noid, configure_identity=False)
    (repo_noid / "new_file.py").write_text("ok = True\n", encoding="utf-8")
    (repo_noid / ".env").write_text("API_KEY=secret\n", encoding="utf-8")

    ok, sha_or_err, did_commit = loop_driver._stage_and_commit_worktree(str(repo_noid), "test commit")
    assert ok is True and did_commit is True and len(sha_or_err) >= 7
    # .env secret MUST NOT have been staged/committed
    ls_files = _git(repo_noid, "ls-files").stdout.splitlines()
    assert "new_file.py" in ls_files
    assert ".env" not in ls_files

    # Checked commit failure MUST return ok=False (never silently succeed)
    (repo_noid / "another.py").write_text("x = 2\n", encoding="utf-8")
    real_run_git = loop_driver._run_git

    def _fail_commit(cwd, args, **kw):
        if "commit" in args:
            return subprocess.CompletedProcess(["git", *args], 1, "", "fatal: commit rejected")
        return real_run_git(cwd, args, **kw)

    with mock.patch.object(loop_driver, "_run_git", side_effect=_fail_commit):
        ok2, err2, committed2 = loop_driver._stage_and_commit_worktree(str(repo_noid), "should fail")
    assert ok2 is False and committed2 is False and "rejected" in err2


# ── NC-22 + NC-16 + NC-18 + NC-27 + NC-6 ─────────────────────────────────────

def test_nc22_nc16_nc18_nc27_nc6_loop_driver_hardening(wave0_env, monkeypatch):
    from _kit import load as _kit_load; bus = _kit_load("bus"); loop_driver = _kit_load("loop_driver"); playbooks = _kit_load("playbooks")

    hh_dir, ws_dir, conn, _db = wave0_env
    scope_id = "sw-nc-misc"
    bus.scope_open(conn, root_swarm_id=scope_id, owner_session="sess_w03_pri", vision_anchor="Misc Wave0.3", loop_spec={"project_root": str(ws_dir)})

    # 1. NC-16: cancel_scope_runners preserves mark_intentional="park_close" distinctly
    bus.roster_upsert(conn, scope_id, "sess_c1", role_name="coder-1", role_profile="coder", state="active")
    bus.roster_upsert(conn, scope_id, "sess_c2", role_name="coder-2", role_profile="coder", state="waiting")
    loop_driver.cancel_scope_runners(scope_id, reason="scope_closed", mark_intentional="park_close")
    assert loop_driver.consume_intentional_cancel(scope_id, "sess_c1") == "park_close"
    assert loop_driver.consume_intentional_cancel(scope_id, "sess_c2") == "park_close"

    # 2. NC-18: wake_member rejects waking retired member unless revive=True
    bus.roster_retire(conn, scope_id, "sess_c2", summary="finished")
    res_ret = loop_driver.wake_member(None, conn, scope_id, "coder-2", "wake", "please resume")
    assert res_ret["ok"] is False and res_ret.get("error_code") == "member_retired"
    assert "hive_spawn" in res_ret["error"]

    # 3. NC-22: on_step_completed warm_reassign consumes tr["target"] (NOT falling back to self!)
    st_qa = bus.step_create(
        conn,
        scope_id,
        "qa-1",
        role_profile="verifier",
        edges=[{"when": "failed", "action": "warm_reassign", "target": "@coder-1", "brief": "Fix bug", "max_loops": 2}],
    )
    conn.execute("UPDATE steps SET status='failed', child_session='sess_qa' WHERE scope_id=? AND step_id=?", (scope_id, st_qa))
    conn.commit()
    bus.roster_upsert(conn, scope_id, "sess_qa", role_name="qa-1", role_profile="verifier", state="waiting")
    conn.execute("UPDATE roster SET state='waiting' WHERE scope_id=? AND child_session='sess_c1'", (scope_id,))
    conn.commit()

    woken_calls: list[tuple] = []
    with mock.patch.object(loop_driver, "wake_teammate", side_effect=lambda *a, **kw: woken_calls.append((a, kw)) or {"ok": True, "woke": True}):
        out_wr = loop_driver.on_step_completed(None, conn, scope_id, st_qa)
    assert out_wr["ok"] is True
    assert out_wr["action"] == "cyclic_edge_reassigned"
    assert out_wr["target_member"] == "coder-1"  # Routed to coder-1, NOT qa-1!
    assert len(woken_calls) == 1 and woken_calls[0][0][2] == "sess_c1"

    # NC-22: trigger_step consumes tr["target"] (step ID string) and calls spawn_step
    st_target = bus.step_create(conn, scope_id, "follow-up", role_profile="coder")
    st_src = bus.step_create(
        conn,
        scope_id,
        "src-step",
        role_profile="coder",
        edges=[{"when": "done", "action": "trigger_step", "to_step": str(st_target), "max_loops": 2}],
    )
    conn.execute("UPDATE steps SET status='done', child_session='sess_c1' WHERE scope_id=? AND step_id=?", (scope_id, st_src))
    conn.commit()
    spawned_ids: list[int] = []
    with mock.patch.object(loop_driver, "spawn_step", side_effect=lambda _ctx, _conn, _sc, sid: spawned_ids.append(int(sid)) or {"ok": True, "launched": True}):
        out_ts = loop_driver.on_step_completed(None, conn, scope_id, st_src)
    assert out_ts["ok"] is True and out_ts["action"] == "cyclic_edge_triggered"
    assert out_ts["target_step_id"] == st_target and spawned_ids == [st_target]

    # 4. NC-27: Coordinator lookup selects newest active/standby/waiting coordinator (not stale old one)
    bus.roster_upsert(conn, scope_id, "sess_coord_old", role_name="coordinator-old", role_profile="coordinator", state="waiting")
    conn.execute("UPDATE roster SET started_ts = 100.0 WHERE scope_id=? AND child_session='sess_coord_old'", (scope_id,))
    conn.commit()
    bus.roster_upsert(conn, scope_id, "sess_coord_new", role_name="coordinator-new", role_profile="coordinator", state="active")
    conn.execute("UPDATE roster SET started_ts = 200.0 WHERE scope_id=? AND child_session='sess_coord_new'", (scope_id,))
    conn.commit()
    st_esc = bus.step_create(
        conn,
        scope_id,
        "esc-step",
        role_profile="coder",
        edges=[{"when": "failed", "action": "warm_reassign", "target": "@coder-1", "max_loops": 1}],
        work_packet={"edge_loops": {"0": 1}},
    )
    conn.execute("UPDATE steps SET status='failed', child_session='sess_c1' WHERE scope_id=? AND step_id=?", (scope_id, st_esc))
    conn.commit()
    notified: list[str] = []
    with mock.patch.object(loop_driver, "notify_owner_or_wake", side_effect=lambda _c, _r, _sc, tgt, *a, **kw: notified.append(tgt) or {"ok": True}):
        out_esc = loop_driver.on_step_completed(None, conn, scope_id, st_esc)
    assert out_esc["action"] == "cyclic_edge_escalated"
    assert notified == ["sess_coord_new"]

    # 5. NC-6: playbooks.db resolved under canonical bus_root/playbooks.db & sanitize tuple unpacked cleanly
    pb_path = pathlib.Path(bus.swarm_bus_root()) / "playbooks.db"
    rec = playbooks.record_candidate_rule(
        pb_path, "software", "submit", "Always run targeted pytest before submit."
    )
    assert rec.get("ok") is True and rec.get("rule_id")
    # Promote candidate to active via outcome records or direct promotion
    pb_conn = playbooks._connect_pb(pb_path)
    try:
        pb_conn.execute("UPDATE playbook_rules SET status='active', success_runs=3 WHERE rule_id=?", (int(rec["rule_id"]),))
        pb_conn.commit()
    finally:
        pb_conn.close()
    monkeypatch.setattr(loop_driver, "_runtime_cfg_flag", lambda _ctx, k, default=False: True if k == "playbooks_opt_in" else default)
    st_pb = bus.step_create(conn, scope_id, "pb-worker", role_profile="coder", work_packet={"objective": "Check playbooks"})
    conn.execute("UPDATE scopes SET domain_pack='software' WHERE scope_id=?", (scope_id,))
    conn.commit()
    st_pb_row = bus.step_get(conn, scope_id, st_pb)
    assert st_pb_row is not None
    pkt_pb = loop_driver.compile_work_packet(conn, scope_id, st_pb_row)
    assert "Always run targeted pytest before submit." in pkt_pb
    assert "(True," not in pkt_pb


# ── B-11: Unbounded Active Liveness in LiveMemberStreamStore + Watchdog ──────

def test_b11_live_member_stream_200_active_turns_zero_evictions_and_watchdog(wave0_env):
    from _kit import load as _kit_load; event_hub = _kit_load("event_hub"); watchdog = _kit_load("watchdog")

    _hh, _ws, _conn, _db = wave0_env
    store = event_hub.LIVE_MEMBER_STREAM
    store.clear()

    # Start 200 concurrent active turns (> legacy 128 cap)
    for i in range(200):
        sid = f"sess_agent_{i}"
        if i % 3 == 0:
            store.set_thinking(sid, f"Thinking for agent {i}", root_swarm_id="sw-scale", scope_id="sw-scale")
        elif i % 3 == 1:
            store.set_text(sid, f"Drafting for agent {i}", root_swarm_id="sw-scale", scope_id="sw-scale")
        else:
            store.tool_start(sid, f"tc_{i}", "terminal", label="pytest", root_swarm_id="sw-scale", scope_id="sw-scale")

    assert store.active_turn_count() == 200
    assert len(store) == 200
    for i in (0, 1, 127, 128, 199):
        sid = f"sess_agent_{i}"
        assert store.has_active_turn(sid) is True
        meta = store.active_turn_meta(sid)
        assert meta is not None and meta["session_id"] == sid
        assert store.snapshot(sid) is not None

    # Watchdog detects live activity on BOTH agent #0 and agent #199 (zero false S1 stalls!)
    now_ts = time.time()
    assert watchdog._has_live_stream_activity("sess_agent_0", now_ts) is True
    assert watchdog._has_live_stream_activity("sess_agent_199", now_ts) is True

    # Also test awaiting_tool phase and long-running tool heartbeat via _active_turns
    store.tool_end("sess_agent_2", "tc_2", ok=True)
    assert store.active_turn_meta("sess_agent_2")["phase"] == "awaiting_tool"
    assert watchdog._has_live_stream_activity("sess_agent_2", now_ts) is True
    # Agent #5 is running 'terminal' (long-running tool: 300s heartbeat > 120s default)
    assert watchdog._has_live_stream_activity("sess_agent_5", now_ts + 200.0) is True

    # Settle 100 sessions -> removed from _active_turns; remaining 100 active turns stay untouched
    for i in range(100):
        store.settle_session(f"sess_agent_{i}")
    assert store.active_turn_count() == 100
    assert store.has_active_turn("sess_agent_0") is False
    assert store.has_active_turn("sess_agent_199") is True
    assert watchdog._has_live_stream_activity("sess_agent_0", now_ts) is False
    assert watchdog._has_live_stream_activity("sess_agent_199", now_ts) is True

    # Adding >256 settled sessions evicts ONLY settled entries oldest-first, NEVER active turns!
    isolated = event_hub.LiveMemberStreamStore(max_sessions=32)
    for i in range(20):
        isolated.set_text(f"active_{i}", "live")
    for i in range(300):
        isolated.set_text(f"settled_{i}", "done")
        isolated.settle_session(f"settled_{i}")
    assert isolated.active_turn_count() == 20
    for i in range(20):
        assert isolated.has_active_turn(f"active_{i}") is True
        assert isolated.snapshot(f"active_{i}") is not None
    # Settled entries were evicted oldest-first to stay within cap max(256, active_count * 2)
    assert len(isolated) <= 256
    assert isolated.snapshot("settled_0") is None
    assert isolated.snapshot("settled_299") is not None

    # Exceeding 1024 active sessions trims text buffers to 8192 chars instead of evicting liveness
    big = event_hub.LiveMemberStreamStore()
    for i in range(1026):
        big.set_text(f"big_{i}", "x" * 10000 if i in (0, 1025) else "ok")
    assert big.active_turn_count() == 1026
    assert big.has_active_turn("big_0") is True
    assert big.has_active_turn("big_1025") is True
    assert len(big.snapshot("big_0")["assistant_draft"]) <= 8192
    assert len(big.snapshot("big_1025")["assistant_draft"]) <= 8192
