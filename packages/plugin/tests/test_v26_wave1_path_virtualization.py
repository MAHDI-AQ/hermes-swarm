"""v26 Wave 1.1: chroot-style path virtualization for structured file tools.

A worktree-isolated lane works in ``worktree_path`` but keeps naming the absolute ``project_root``
spelling it read in the packet. These tests assert the mapping that replaces those refusal loops:

* ``read_file`` / ``search_files`` / ``glob`` map a project-root spelling into the worktree, so a
  lane can never read a stale pre-edit copy from the project root;
* ``write_file`` / ``patch`` map it too, after the symlink / NTFS-stream / ``allowed_paths`` checks
  the mapped target is subject to;
* shell strings are never rewritten (the explicit refusal stays, and it names the worktree path);
* a read-only judge's project-root write is routed to its scratch and registered as a CAS artifact;
* ``compile_work_packet`` / the spawn spec never teach the absolute project-root spelling.

Everything runs against real throwaway git repos and real ``git worktree`` lanes: no LLM calls,
no network, no installed plugin.
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess

import pytest

from _kit import load

bus = load("bus")
loop_driver = load("loop_driver")
init = load("__init__")
tools = load("tools")
pre_tool = load("_hooks.pre_tool")


# ── helpers ──────────────────────────────────────────────────────────────────

def _git(cwd: pathlib.Path | str, *args: str) -> subprocess.CompletedProcess[str]:
    cmd = ["git"]
    if os.name == "nt":
        cmd.extend(["-c", "core.longpaths=true"])
    cmd.extend(["-C", str(cwd), *args])
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def _init_repo(path: pathlib.Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    assert _git(path, "init").returncode == 0
    assert _git(path, "config", "user.email", "test@example.com").returncode == 0
    assert _git(path, "config", "user.name", "Test User").returncode == 0
    (path / "src").mkdir(exist_ok=True)
    (path / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (path / "docs").mkdir(exist_ok=True)
    (path / "docs" / "readme.md").write_text("# docs\n", encoding="utf-8")
    assert _git(path, "add", ".").returncode == 0
    assert _git(path, "commit", "-m", "init").returncode == 0
    return _git(path, "rev-parse", "HEAD").stdout.strip()


def _open_scope(conn, scope_id: str, repo: pathlib.Path, base_sha: str, owner: str) -> None:
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=owner,
        vision_anchor="virtual paths",
        loop_spec={"project_root": str(repo), "base_sha": base_sha},
    )


def _lane(
    conn,
    scope_id: str,
    repo: pathlib.Path,
    bus_root: pathlib.Path,
    base_sha: str,
    lane: str,
    session: str,
    *,
    allowed: list[str] | None = None,
):
    wt = loop_driver.provision_worker_worktree(repo, bus_root, scope_id, lane, base_sha)
    assert wt["ok"] is True, wt
    paths = allowed or ["src/**"]
    step_id = bus.step_create(
        conn,
        scope_id,
        lane,
        role_profile="coder",
        lane_key=lane,
        work_packet={
            "allowed_paths": paths,
            "project_root": str(repo),
            "worktree_path": wt["worktree_path"],
            "branch_name": wt["branch_name"],
            "base_sha": base_sha,
        },
    )
    bus.roster_upsert(
        conn,
        scope_id,
        session,
        role_name=lane,
        role_profile="coder",
        state="active",
        worktree_path=wt["worktree_path"],
        allowed_paths=paths,
    )
    conn.execute(
        "UPDATE steps SET status='active', child_session=? WHERE scope_id=? AND step_id=?",
        (session, scope_id, step_id),
    )
    conn.commit()
    return step_id, pathlib.Path(wt["worktree_path"]), wt["branch_name"]


def _norm(value) -> str:
    text = str(value or "").replace("\\", "/")
    while "//" in text.replace("://", ""):
        text = text.replace("//", "/")
    return text.rstrip("/").lower()


def _modified(res, key: str = "path") -> str:
    """Assert a ``modify`` verdict and return the rewritten path for *key*."""
    assert isinstance(res, dict), f"expected a modify verdict, got {res!r}"
    assert res.get("action") == "modify", f"expected a modify verdict, got {res!r}"
    args = res.get("args") or {}
    assert key in args, f"rewritten args lost {key!r}: {args!r}"
    return str(args[key])


@pytest.fixture()
def env(tmp_path, monkeypatch):
    hh = tmp_path / "hermes-home"
    la = tmp_path / "localappdata"
    hh.mkdir(parents=True, exist_ok=True)
    la.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(hh))
    monkeypatch.setenv("LOCALAPPDATA", str(la))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    conn = bus.connect(db)
    yield tmp_path, conn, db
    bus.close_pooled(db)


# ── reads: no stale project-root copy ────────────────────────────────────────

def test_read_file_project_root_spelling_reads_the_lane_copy(env):
    base, conn, _db = env
    repo = base / "repo-read"
    base_sha = _init_repo(repo)
    scope = "sw-pv-read"
    _open_scope(conn, scope, repo, base_sha, "owner_read")
    _step, wtp, _branch = _lane(conn, scope, repo, base / "bus", base_sha, "lane-r", "cs_read")

    # The lane already fixed the bug inside its worktree; the project root still holds the old copy.
    (wtp / "src" / "app.py").write_text("VALUE = 2  # fixed here\n", encoding="utf-8")
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"

    res = init._on_pre_tool_call(
        tool_name="read_file",
        args={"path": str(repo / "src" / "app.py")},
        session_id="cs_read",
    )
    mapped = pathlib.Path(_modified(res))
    assert _norm(mapped) == _norm(wtp / "src" / "app.py")
    # A stale read would hand back VALUE = 1 and the lane would report a defect that is gone.
    assert "fixed here" in mapped.read_text(encoding="utf-8")


def test_search_and_glob_map_directories_into_the_worktree(env):
    base, conn, _db = env
    repo = base / "repo-search"
    base_sha = _init_repo(repo)
    scope = "sw-pv-search"
    _open_scope(conn, scope, repo, base_sha, "owner_search")
    _step, wtp, _branch = _lane(conn, scope, repo, base / "bus", base_sha, "lane-s", "cs_search")

    (wtp / "src" / "extra.py").write_text("EXTRA = 1\n", encoding="utf-8")

    res = init._on_pre_tool_call(
        tool_name="search_files",
        args={"pattern": "VALUE", "path": str(repo / "src"), "file_glob": "*.py"},
        session_id="cs_search",
    )
    mapped_dir = pathlib.Path(_modified(res))
    assert _norm(mapped_dir) == _norm(wtp / "src")
    assert (res.get("args") or {}).get("pattern") == "VALUE"  # the pattern is not a path
    assert sorted(p.name for p in mapped_dir.glob("*.py")) == ["app.py", "extra.py"]

    res = init._on_pre_tool_call(
        tool_name="glob",
        args={"pattern": "**/*.py", "path": str(repo)},
        session_id="cs_search",
    )
    assert _norm(pathlib.Path(_modified(res))) == _norm(wtp)


# ── writes and patches ───────────────────────────────────────────────────────

def test_write_and_patch_map_into_the_worktree(env):
    base, conn, _db = env
    repo = base / "repo-write"
    base_sha = _init_repo(repo)
    scope = "sw-pv-write"
    _open_scope(conn, scope, repo, base_sha, "owner_write")
    _step, wtp, _branch = _lane(conn, scope, repo, base / "bus", base_sha, "lane-w", "cs_write")

    res = init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(repo / "src" / "new.py"), "content": "NEW = 1\n"},
        session_id="cs_write",
    )
    assert _norm(pathlib.Path(_modified(res))) == _norm(wtp / "src" / "new.py")
    assert (res.get("args") or {}).get("content") == "NEW = 1\n"  # content untouched

    res = init._on_pre_tool_call(
        tool_name="patch",
        args={
            "path": str(repo / "src" / "app.py"),
            "old_string": "VALUE = 1",
            "new_string": "VALUE = 3",
        },
        session_id="cs_write",
    )
    args = res.get("args") or {}
    assert _norm(pathlib.Path(_modified(res))) == _norm(wtp / "src" / "app.py")
    assert args.get("old_string") == "VALUE = 1" and args.get("new_string") == "VALUE = 3"

    # Nothing above touched the project root.
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert not (repo / "src" / "new.py").exists()


def test_mapped_write_outside_writable_paths_names_the_exact_worktree_path(env):
    base, conn, _db = env
    repo = base / "repo-clamp"
    base_sha = _init_repo(repo)
    scope = "sw-pv-clamp"
    _open_scope(conn, scope, repo, base_sha, "owner_clamp")
    _step, wtp, _branch = _lane(
        conn, scope, repo, base / "bus", base_sha, "lane-c", "cs_clamp", allowed=["src/**"]
    )

    res = init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(repo / "docs" / "notes.md"), "content": "notes\n"},
        session_id="cs_clamp",
    )
    assert isinstance(res, dict) and res.get("action") == "block", res
    message = _norm(json.dumps(res))
    # The refusal names the exact in-lane spelling, not just the raw absolute path.
    assert _norm(wtp / "docs" / "notes.md") in message


# ── shell strings are out of scope for the rewrite ───────────────────────────

def test_shell_strings_are_never_rewritten(env):
    base, conn, _db = env
    repo = base / "repo-shell"
    base_sha = _init_repo(repo)
    scope = "sw-pv-shell"
    _open_scope(conn, scope, repo, base_sha, "owner_shell")
    _step, wtp, _branch = _lane(conn, scope, repo, base / "bus", base_sha, "lane-h", "cs_shell")

    blocked = init._on_pre_tool_call(
        tool_name="terminal",
        args={"command": f"rm -rf {repo / 'src'}", "workdir": str(wtp)},
        session_id="cs_shell",
    )
    assert isinstance(blocked, dict) and blocked.get("action") == "block", blocked
    assert _norm(repo / "src") in _norm(str(blocked.get("message") or ""))
    assert (repo / "src" / "app.py").is_file()

    # A read-only shell command keeps its literal text: allowed, and never handed back as a rewrite.
    assert init._on_pre_tool_call(
        tool_name="terminal",
        args={"command": f"cat {repo / 'src' / 'app.py'}", "workdir": str(wtp)},
        session_id="cs_shell",
    ) is None


# ── in-lane controls ─────────────────────────────────────────────────────────

def test_in_lane_paths_and_unclamped_callers_are_not_rewritten(env):
    base, conn, _db = env
    repo = base / "repo-ctrl"
    base_sha = _init_repo(repo)
    scope = "sw-pv-ctrl"
    _open_scope(conn, scope, repo, base_sha, "owner_ctrl")
    _step, wtp, _branch = _lane(conn, scope, repo, base / "bus", base_sha, "lane-k", "cs_ctrl")

    # Already inside the lane: nothing to map, and the call is untouched.
    assert init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(wtp / "src" / "a.py"), "content": "A = 1\n"},
        session_id="cs_ctrl",
    ) is None
    assert init._on_pre_tool_call(
        tool_name="read_file",
        args={"path": str(wtp / "src" / "app.py")},
        session_id="cs_ctrl",
    ) is None

    # A path outside project_root and outside the lane is not the virtualization's business.
    outside = base / "elsewhere" / "notes.txt"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_text("outside\n", encoding="utf-8")
    assert init._on_pre_tool_call(
        tool_name="read_file",
        args={"path": str(outside)},
        session_id="cs_ctrl",
    ) is None

    # A path-clamped caller without a worktree keeps writing the project root it owns.
    bus.roster_upsert(
        conn, scope, "cs_shared", role_name="shared", role_profile="coder", state="active",
        allowed_paths=["src/**"],
    )
    shared_step = bus.step_create(
        conn, scope, "shared-lane", role_profile="coder", lane_key="shared-lane",
        work_packet={"allowed_paths": ["src/**"], "project_root": str(repo)},
    )
    conn.execute(
        "UPDATE steps SET status='active', child_session='cs_shared' WHERE scope_id=? AND step_id=?",
        (scope, shared_step),
    )
    conn.commit()
    assert init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(repo / "src" / "shared.py"), "content": "S = 1\n"},
        session_id="cs_shared",
    ) is None


# ── read-only judge: scratch routing + CAS artifact ─────────────────────────

def test_read_only_verifier_write_is_routed_to_scratch_and_registered(env):
    base, conn, _db = env
    repo = base / "repo-ver"
    base_sha = _init_repo(repo)
    scope = "sw-pv-ver"
    _open_scope(conn, scope, repo, base_sha, "owner_ver")
    scratch = pathlib.Path(bus.scratch_root_for_owner("owner_ver", scope)) / "qa"
    scratch.mkdir(parents=True, exist_ok=True)
    step_id = bus.step_create(
        conn,
        scope,
        "qa",
        role_profile="verifier",
        lane_key="qa",
        work_packet={"objective": "Verify", "scratch_dir": str(scratch), "project_root": str(repo)},
    )
    bus.roster_upsert(conn, scope, "cs_ver", role_name="qa", role_profile="verifier", state="active")
    conn.execute(
        "UPDATE steps SET status='active', child_session='cs_ver' WHERE scope_id=? AND step_id=?",
        (scope, step_id),
    )
    conn.commit()

    report = "# QA report\n\nPASS\n"
    res = init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(repo / "reports" / "qa.md"), "content": report},
        session_id="cs_ver",
    )
    mapped = pathlib.Path(_modified(res))
    assert _norm(mapped) == _norm(scratch / "reports" / "qa.md")
    assert not (repo / "reports" / "qa.md").exists()

    # The report is a room-scoped CAS artifact, so the verdict can cite it from the cockpit.
    row = bus.artifact_get(conn, scope, "reports/qa.md", step_id=step_id)
    assert row is not None, "routed verifier write was not published as an artifact"
    assert str(row.get("uri") or "").startswith("swarm-blob://")
    assert int(row.get("byte_size") or 0) == len(report.encode("utf-8"))
    stored = bus.blob_resolve(
        scope, str(row.get("sha256") or ""), db_path=_db, owner_session="owner_ver"
    )
    assert stored is not None and stored.read_text(encoding="utf-8") == report


# ── packet sanitization ─────────────────────────────────────────────────────

def test_compile_work_packet_rewrites_project_root_spellings(env):
    base, conn, _db = env
    repo = base / "repo-pkt"
    base_sha = _init_repo(repo)
    scope = "sw-pv-pkt"
    bus.scope_open(
        conn,
        root_swarm_id=scope,
        owner_session="owner_pkt",
        vision_anchor={
            "goal": f"Fix {repo}/src/app.py so the regression test passes.",
            "constraints": f"Only edit files under {repo}/src.",
            "acceptance": f"{repo}/src/app.py reports VALUE = 2.",
        },
        loop_spec={"project_root": str(repo), "base_sha": base_sha},
    )
    step_id = bus.step_create(
        conn,
        scope,
        "coder-pkt",
        role_profile="coder",
        lane_key="coder-pkt",
        work_packet={
            "objective": f"Edit {repo}/src/app.py and report back.",
            "allowed_paths": [f"{repo}/src/**"],
            "project_root": str(repo),
        },
    )
    step = bus.step_get(conn, scope, step_id)
    text = loop_driver.compile_work_packet(conn, scope, step)

    assert str(repo) not in text.replace("\\", "/"), "packet still teaches the absolute project root"
    assert "./src/app.py" in text
    assert "./src/**" in text


def test_spawn_defaults_child_cwd_and_exports_workspace_root(env):
    base, conn, _db = env
    repo = base / "repo-spawn"
    base_sha = _init_repo(repo)
    scope = "sw-pv-spawn"
    _open_scope(conn, scope, repo, base_sha, "owner_spawn")
    step_id, wtp, branch = _lane(conn, scope, repo, base / "bus", base_sha, "lane-p", "cs_spawn")
    conn.execute(
        "UPDATE steps SET status='pending', child_session=NULL WHERE scope_id=? AND step_id=?",
        (scope, step_id),
    )
    conn.commit()

    res = loop_driver.spawn_step(None, conn, scope, step_id)
    assert res.get("ok") is True and res.get("mode") == "spec_only", res
    spec = res["launch_spec"]
    assert _norm(spec.get("cwd")) == _norm(wtp)
    assert _norm((spec.get("env") or {}).get("SWARM_WORKSPACE_ROOT")) == _norm(wtp)
    assert _norm((spec.get("env") or {}).get("SWARM_LANE_SCRATCH")) == _norm(
        str(pathlib.Path(spec["env"]["SWARM_LANE_SCRATCH"]))
    )

    packet = json.loads(bus.step_get(conn, scope, step_id)["work_packet_json"])
    assert _norm(packet.get("cwd")) == _norm(wtp)
    assert _norm(packet.get("workspace_root")) == _norm(wtp)
    assert "SWARM_WORKSPACE_ROOT" in str(spec.get("context") or "")
    assert branch  # the lane really has a branch to hand back


# ── live-lab shape: a whole lane turn, no project-root spelling needed ──────

def test_live_lab_lane_turn_stays_entirely_inside_the_worktree(env):
    base, conn, _db = env
    repo = base / "repo-live"
    base_sha = _init_repo(repo)
    scope = "sw-pv-live"
    _open_scope(conn, scope, repo, base_sha, "owner_live")
    bus_root = base / "bus"
    _step, wtp, _branch = _lane(conn, scope, repo, bus_root, base_sha, "coder-live", "cs_live")

    def _run(tool: str, args: dict) -> dict:
        res = init._on_pre_tool_call(tool_name=tool, args=args, session_id="cs_live")
        assert res is None or res.get("action") == "modify", res
        return dict((res or {}).get("args") or args)

    # 1. Read the file the lane is about to fix, naming it the project-root way.
    read_args = _run("read_file", {"path": str(repo / "src" / "app.py")})
    assert _norm(read_args["path"]) == _norm(wtp / "src" / "app.py")
    assert pathlib.Path(read_args["path"]).read_text(encoding="utf-8") == "VALUE = 1\n"

    # 2. Write the fix through the same project-root spelling.
    write_args = _run("write_file", {"path": str(repo / "src" / "app.py"), "content": "VALUE = 2\n"})
    pathlib.Path(write_args["path"]).write_text(write_args["content"], encoding="utf-8")

    # 3. Patch a second file the same way.
    (wtp / "src" / "util.py").write_text("A = 1\n", encoding="utf-8")
    patch_args = _run(
        "patch",
        {
            "path": str(repo / "src" / "util.py"),
            "old_string": "A = 1",
            "new_string": "A = 2",
        },
    )
    target = pathlib.Path(patch_args["path"])
    target.write_text(target.read_text(encoding="utf-8").replace("A = 1", "A = 2"), encoding="utf-8")

    # 4. Search the tree the project-root way and see the lane's own edits.
    search_args = _run("search_files", {"pattern": "VALUE = 2", "path": str(repo / "src")})
    hits = [p for p in pathlib.Path(search_args["path"]).rglob("*.py") if "VALUE = 2" in p.read_text(encoding="utf-8")]
    assert hits, "mapped search did not see the lane's edit"

    # The project root never moved; every change is where the lane will hand it back from.
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert not (repo / "src" / "util.py").exists()
    assert (wtp / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"
    assert (wtp / "src" / "util.py").read_text(encoding="utf-8") == "A = 2\n"
    diff = _git(wtp, "status", "--porcelain").stdout
    assert "src/app.py" in diff and "src/util.py" in diff


# ── tool_call envelope: batched structured calls are rewritten too ─────────

def test_batched_tool_call_rewrites_every_mapped_call(env):
    base, conn, _db = env
    repo = base / "repo-batch"
    base_sha = _init_repo(repo)
    scope = "sw-pv-batch"
    _open_scope(conn, scope, repo, base_sha, "owner_batch")
    _step, wtp, _branch = _lane(conn, scope, repo, base / "bus", base_sha, "lane-b", "cs_batch")

    res = init._on_pre_tool_call(
        tool_name="tool_call",
        args={
            "calls": [
                {"name": "read_file", "arguments": {"path": str(repo / "src" / "app.py")}},
                {"name": "search_files", "arguments": {"pattern": "VALUE", "path": str(repo / "src")}},
            ]
        },
        session_id="cs_batch",
    )
    assert isinstance(res, dict) and res.get("action") == "modify", res
    calls = (res.get("args") or {}).get("calls") or []
    assert len(calls) == 2
    first = calls[0].get("arguments") or {}
    second = calls[1].get("arguments") or {}
    if isinstance(first, str):
        first = json.loads(first)
    if isinstance(second, str):
        second = json.loads(second)
    assert _norm(first.get("path")) == _norm(wtp / "src" / "app.py")
    assert _norm(second.get("path")) == _norm(wtp / "src")


# ── unit-level: the mapping helper itself ───────────────────────────────────
def test_virtualize_helper_keeps_relative_and_outside_paths_untouched(tmp_path):
    project = tmp_path / "proj"
    lane = tmp_path / "lane"
    project.mkdir()
    lane.mkdir()
    (lane / "src").mkdir()

    entry = {"name": "write_file", "args_dict": {"path": "src/app.py", "content": "x"}}
    assert pre_tool._virtualize_structured_entry(
        entry, project_root=str(project), worktree_root=str(lane), allowed_patterns=("src/**",)
    ) == ""
    assert entry["args_dict"]["path"] == "src/app.py"

    entry = {"name": "read_file", "args_dict": {"path": str(tmp_path / "other" / "x.py")}}
    assert pre_tool._virtualize_structured_entry(
        entry, project_root=str(project), worktree_root=str(lane)
    ) == ""
    assert entry["args_dict"]["path"] == str(tmp_path / "other" / "x.py")

    entry = {"name": "read_file", "args_dict": {"path": str(project / "src" / "app.py")}}
    assert pre_tool._virtualize_structured_entry(
        entry, project_root=str(project), worktree_root=str(lane)
    ) == ""
    assert _norm(entry["args_dict"]["path"]) == _norm(lane / "src" / "app.py")


def test_v4a_patch_headers_are_rewritten_into_the_lane(tmp_path):
    project = tmp_path / "proj2"
    lane = tmp_path / "lane2"
    project.mkdir()
    lane.mkdir()
    header = f"*** Update File: {project / 'src' / 'app.py'}"
    entry = {
        "name": "patch",
        "args_dict": {"patch": f"{header}\n@@\n-VALUE = 1\n+VALUE = 2\n"},
    }
    assert pre_tool._virtualize_structured_entry(
        entry, project_root=str(project), worktree_root=str(lane), allowed_patterns=("src/**",)
    ) == ""
    text = entry["args_dict"]["patch"]
    assert str(project) not in text.replace("\\", "/")
    assert _norm(lane / "src" / "app.py") in _norm(text)
