"""v25 git isolation: native ``git worktree`` lifecycle, GIT-02 escape guard, GIT-04 hooks/submodules,
GIT-07 close/integration truth, and GIT-08 stale-lock recovery.

All fixtures are real throwaway repos + real worktrees (Windows and POSIX); no LLM calls.
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import time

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
    (path / ".gitignore").write_text("dist/\ncoverage/\n", encoding="utf-8")
    assert _git(path, "add", ".").returncode == 0
    assert _git(path, "commit", "-m", "init").returncode == 0
    return _git(path, "rev-parse", "HEAD").stdout.strip()


def _write_hook(repo: pathlib.Path, name: str, body: str) -> pathlib.Path:
    hook = repo / ".git" / "hooks" / name
    hook.parent.mkdir(parents=True, exist_ok=True)
    if not body.startswith("#!"):
        body = "#!/bin/sh\n" + body
    hook.write_text(body, encoding="utf-8", newline="\n")
    if os.name != "nt":
        # git silently ignores a hook without the executable bit; POSIX CI failed on this.
        os.chmod(hook, 0o755)
    return hook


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


def _open_scope(conn, scope_id: str, repo: pathlib.Path, base_sha: str, owner: str) -> None:
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=owner,
        vision_anchor="git isolation",
        loop_spec={"project_root": str(repo), "base_sha": base_sha},
    )


def _lane(conn, scope_id: str, repo: pathlib.Path, bus_root: pathlib.Path, base_sha: str, lane: str, session: str,
          allowed: list[str] | None = None):
    wt = loop_driver.provision_worker_worktree(repo, bus_root, scope_id, lane, base_sha)
    assert wt["ok"] is True, wt
    step_id = bus.step_create(
        conn,
        scope_id,
        lane,
        role_profile="coder",
        lane_key=lane,
        work_packet={
            "allowed_paths": allowed or ["src/**"],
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
        allowed_paths=allowed or ["src/**"],
    )
    conn.execute(
        "UPDATE steps SET status='active', child_session=? WHERE scope_id=? AND step_id=?",
        (session, scope_id, step_id),
    )
    conn.commit()
    return step_id, pathlib.Path(wt["worktree_path"]), wt["branch_name"]


# ── GIT-02: git global options cannot escape the lane ────────────────────────

def test_git02_worktree_coder_cannot_target_project_root(env):
    base, conn, _db = env
    repo = base / "repo-g02"
    base_sha = _init_repo(repo)
    scope = "sw-g02"
    _open_scope(conn, scope, repo, base_sha, "owner_g02")
    bus_root = base / "bus"
    step_id, wtp, branch = _lane(conn, scope, repo, bus_root, base_sha, "lane-w", "cs_w")

    head_before = _git(repo, "rev-parse", "HEAD").stdout.strip()
    project_root = str(repo)
    escape_cases = [
        (f"cd {wtp} && git -C {project_root} checkout {branch} -- src/app.py", str(wtp)),
        (f"cd {wtp} && git -C {project_root} commit -am x", str(wtp)),
        (f"git -C {project_root} commit -am x", str(wtp)),
        (f"git --git-dir={repo / '.git'} --work-tree={project_root} commit -am x", str(wtp)),
        (f"git -C {project_root} clean -fd", str(wtp)),
        (f"git -C {project_root} checkout {branch} -- src/app.py", str(wtp)),
        (f"git -C {project_root} worktree add {base / 'evil-wt'}", str(wtp)),
        (f"git -C {wtp} worktree add {base / 'evil-wt2'}", str(wtp)),
        (f"sudo git -C {project_root} commit -am x", str(wtp)),
        ("git -c user.name=x commit -am y", str(repo)),
        ("git commit -am direct-into-root", str(repo)),
    ]
    for cmd, workdir in escape_cases:
        res = init._on_pre_tool_call(tool_name="terminal", args={"command": cmd, "workdir": workdir}, session_id="cs_w")
        assert isinstance(res, dict) and res.get("action") == "block", f"not blocked: {cmd} -> {res}"

    # Nothing was materialised and no commit landed on the project root.
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == head_before
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert not (base / "evil-wt").exists()

    # Normal lane work stays allowed: git inside the worktree and read-only git on the root.
    assert init._on_pre_tool_call(
        tool_name="terminal", args={"command": f"git -C {wtp} commit -am wip", "workdir": str(wtp)}, session_id="cs_w"
    ) is None
    assert init._on_pre_tool_call(
        tool_name="terminal", args={"command": f"git -C {project_root} status", "workdir": str(wtp)}, session_id="cs_w"
    ) is None
    assert init._on_pre_tool_call(
        tool_name="terminal", args={"command": "git status --short", "workdir": str(wtp)}, session_id="cs_w"
    ) is None


def test_git02_coordinator_docs_clamp_blocks_source_materialisation(env):
    base, conn, _db = env
    repo = base / "repo-g02c"
    base_sha = _init_repo(repo)
    scope = "sw-g02c"
    _open_scope(conn, scope, repo, base_sha, "owner_g02c")
    bus.roster_upsert(
        conn, scope, "cs_coord", role_name="coord", role_profile="coordinator", state="active",
        allowed_paths=["docs/**"],
    )
    st = bus.step_create(
        conn, scope, "coord-lane", role_profile="coordinator", lane_key="coord-lane",
        work_packet={"allowed_paths": ["docs/**"], "project_root": str(repo)},
    )
    conn.execute("UPDATE steps SET status='active', child_session='cs_coord' WHERE scope_id=? AND step_id=?", (scope, st))
    conn.commit()

    (repo / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    assert _git(repo, "add", "src/app.py").returncode == 0

    for cmd in (
        f"git -C {repo} checkout HEAD -- src/app.py",
        f"git -C {repo} commit -am source",
        f"git -C {repo} add src/app.py",
        f"git -C {repo} stash",
    ):
        res = init._on_pre_tool_call(tool_name="terminal", args={"command": cmd, "workdir": str(repo)}, session_id="cs_coord")
        assert isinstance(res, dict) and res.get("action") == "block", f"not blocked: {cmd} -> {res}"

    # A docs-only add/commit inside the clamp is permitted (guard must not be a blanket ban).
    (repo / "docs" / "readme.md").write_text("# docs v2\n", encoding="utf-8")
    assert init._on_pre_tool_call(
        tool_name="terminal", args={"command": f"git -C {repo} add docs/readme.md", "workdir": str(repo)}, session_id="cs_coord"
    ) is None


def test_git02_claims_gate_covers_git_pathspecs(env):
    base, conn, _db = env
    repo = base / "repo-claims"
    base_sha = _init_repo(repo)
    scope = "sw-g02claim"
    _open_scope(conn, scope, repo, base_sha, "owner_claim")
    bus.roster_upsert(conn, scope, "cs_claim", role_name="lane-c", role_profile="coder", state="active", allowed_paths=["src/**"])
    bus.roster_upsert(conn, scope, "cs_other", role_name="lane-o", role_profile="coder", state="active", allowed_paths=["src/**"])
    st = bus.step_create(
        conn, scope, "lane-c", role_profile="coder", lane_key="lane-c",
        work_packet={"allowed_paths": ["src/**"], "project_root": str(repo)},
    )
    conn.execute("UPDATE steps SET status='active', child_session='cs_claim' WHERE scope_id=? AND step_id=?", (scope, st))
    conn.commit()
    bus.claim_upsert(conn, scope, str(repo / "src" / "app.py"), "cs_other", ttl=600)

    res = init._on_pre_tool_call(
        tool_name="terminal",
        args={"command": f"git -C {repo} add src/app.py", "workdir": str(repo)},
        session_id="cs_claim",
    )
    assert isinstance(res, dict) and res.get("action") == "block"
    assert "claim" in json.dumps(res).lower()



def test_git02_env_and_shell_wrappers_cannot_target_project_root(env):
    """GIT-02: GIT_DIR/GIT_WORK_TREE/GIT_* and bash/sh/env/sudo/xargs wrappers are resolved."""
    base, conn, _db = env
    repo = base / "repo-g02env"
    base_sha = _init_repo(repo)
    scope = "sw-g02env"
    _open_scope(conn, scope, repo, base_sha, "owner_g02env")
    bus_root = base / "bus-g02env"
    _step_id, wtp, branch = _lane(conn, scope, repo, bus_root, base_sha, "lane-w", "cs_env")

    head_before = _git(repo, "rev-parse", "HEAD").stdout.strip()
    project_root = str(repo)
    gd = repo / ".git"
    escape_cases = [
        # git's own repository environment
        f"GIT_DIR={gd} GIT_WORK_TREE={project_root} git checkout {branch} -- src/app.py",
        f"GIT_DIR={gd} GIT_WORK_TREE={project_root} git commit -am x",
        f"GIT_DIR={gd} git commit -am x",
        f"GIT_WORK_TREE={project_root} git commit -am x",
        f"export GIT_DIR={gd} GIT_WORK_TREE={project_root}\ngit commit -am x",
        f"export GIT_DIR={gd}; GIT_WORK_TREE={project_root} git commit -am x",
        f"GIT_INDEX_FILE={gd / 'index'} git add src/app.py",
        f"GIT_COMMON_DIR={gd} git commit -am x",
        # shell / launcher wrappers around the same argv
        f'bash -lc "git -C {project_root} commit -am x"',
        f"sh -c 'git -C {project_root} checkout {branch} -- src/app.py'",
        f'bash -lc "cd {project_root} && git commit -am x"',
        f"env FOO=1 git -C {project_root} commit -am x",
        f"env -i GIT_DIR={gd} GIT_WORK_TREE={project_root} git commit -am x",
        f"sudo -u root git -C {project_root} commit -am x",
        f"xargs -0 git -C {project_root} commit -am x",
        f"timeout 5 git -C {project_root} commit -am x",
        f"nice -n 5 git -C {project_root} commit -am x",
        f"env -C {project_root} git commit -am x",
        f'timeout 5 bash -c "git -C {project_root} commit -am x"',
        f'bash -c "GIT_DIR={gd} GIT_WORK_TREE={project_root} git commit -am x"',
        # A value only known at runtime cannot be checked; a lane must use a literal path.
        "printf x | xargs -I{} git -C {} commit -am x",
    ]
    for cmd in escape_cases:
        res = init._on_pre_tool_call(
            tool_name="terminal", args={"command": cmd, "workdir": str(wtp)}, session_id="cs_env"
        )
        assert isinstance(res, dict) and res.get("action") == "block", f"not blocked: {cmd} -> {res}"

    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == head_before
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"

    # The same env vars pointing at the lane's own worktree are legitimate.
    lane_forms = [
        f"git -C {wtp} add -A && git -C {wtp} commit -m wip",
        f'GIT_DIR={wtp / ".git"} GIT_WORK_TREE={wtp} git add src/app.py',
        f"env FOO=1 git -C {wtp} status",
        f'bash -lc "git -C {wtp} status"',
        f"git -C {project_root} status",
    ]
    for cmd in lane_forms:
        res = init._on_pre_tool_call(
            tool_name="terminal", args={"command": cmd, "workdir": str(wtp)}, session_id="cs_env"
        )
        assert res is None, f"lane work blocked: {cmd} -> {res}"


def test_git02_command_substitution_cannot_target_project_root(env):
    """GIT-02 P0: `G=`git …`; $G`, `echo `…``, `X="$(…)"` run git the argv parser never saw.

    A command substitution body executes in a subshell with the caller's cwd and environment,
    so the git call it holds is a real invocation. Backticks are ordinary characters to the
    tokenizer and a quoted `$(…)` collapses into a single literal, which left
    ``_iter_git_invocations`` empty and the command classified as read-only.
    """
    base, conn, _db = env
    repo = base / "repo-g02sub"
    base_sha = _init_repo(repo)
    scope = "sw-g02sub"
    _open_scope(conn, scope, repo, base_sha, "owner_g02sub")
    bus_root = base / "bus-g02sub"
    _step_id, wtp, branch = _lane(conn, scope, repo, bus_root, base_sha, "lane-w", "cs_sub")

    head_before = _git(repo, "rev-parse", "HEAD").stdout.strip()
    project_root = str(repo)
    escape_cases = [
        f"G=`git -C {project_root} commit -am x`; $G",
        f"`git -C {project_root} commit -am x`",
        f"echo `git -C {project_root} commit -am x`",
        f'X="$(git -C {project_root} commit -am x)"',
        f"Y=$(git -C {project_root} checkout {branch} -- src/app.py)",
        f'X="$(echo "$(git -C {project_root} commit -am x)")"',
        f'G=$(git -C {project_root} commit -am x); eval "$G"',
        f"cd {wtp} && G=`git -C {project_root} commit -am x`; $G",
    ]
    for cmd in escape_cases:
        res = init._on_pre_tool_call(
            tool_name="terminal",
            args={"command": cmd, "workdir": str(wtp)},
            session_id="cs_sub",
            tool_call_id="tc-sub",
        )
        assert isinstance(res, dict) and res.get("action") == "block", f"not blocked: {cmd} -> {res}"

    # Nothing landed: the project root's HEAD and tracked file are untouched.
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == head_before
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"

    # The body is parsed, not dropped: the substitution is a resolved `commit` invocation.
    invs = pre_tool._iter_git_invocations(f"G=`git -C {project_root} commit -am x`; $G", str(wtp))
    assert any(inv.get("sub") == "commit" and inv.get("dash_c") == [project_root] for inv in invs), invs

    # Lane-local substitutions and read-only root reads keep working.
    lane_forms = [
        f'X="$(git -C {wtp} rev-parse HEAD)"',
        f"VER=$(git -C {wtp} rev-parse --short HEAD); echo $VER",
        f'echo "$(git -C {project_root} status --short)"',
        f'echo "$(date)"',
        f"git -C {wtp} commit -am wip",
    ]
    for cmd in lane_forms:
        res = init._on_pre_tool_call(
            tool_name="terminal",
            args={"command": cmd, "workdir": str(wtp)},
            session_id="cs_sub",
            tool_call_id="tc-lane",
        )
        assert res is None, f"lane work blocked: {cmd} -> {res}"


def test_git02_coordinator_cannot_materialise_source_via_env_or_wrappers(env):
    """A docs-clamped coordinator stays clamped when git is redirected through env/wrappers."""
    base, conn, _db = env
    repo = base / "repo-g02cenv"
    base_sha = _init_repo(repo)
    scope = "sw-g02cenv"
    _open_scope(conn, scope, repo, base_sha, "owner_g02cenv")
    bus.roster_upsert(
        conn, scope, "cs_coordenv", role_name="coord", role_profile="coordinator", state="active",
        allowed_paths=["docs/**"],
    )
    st = bus.step_create(
        conn, scope, "coord-lane", role_profile="coordinator", lane_key="coord-lane",
        work_packet={"allowed_paths": ["docs/**"], "project_root": str(repo)},
    )
    conn.execute(
        "UPDATE steps SET status='active', child_session='cs_coordenv' WHERE scope_id=? AND step_id=?",
        (scope, st),
    )
    conn.commit()

    (repo / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    assert _git(repo, "add", "src/app.py").returncode == 0
    gd = repo / ".git"
    blocked = [
        f"GIT_DIR={gd} GIT_WORK_TREE={repo} git checkout HEAD -- src/app.py",
        f"GIT_DIR={gd} GIT_WORK_TREE={repo} git commit -am source",
        f'bash -lc "git -C {repo} checkout HEAD -- src/app.py"',
        f'bash -lc "git -C {repo} commit -am source"',
        f"GIT_INDEX_FILE={gd / 'index'} git add src/app.py",
        "git -c alias.z=commit z -am source",
        # Command substitution runs in a subshell the argv parser never tokenizes.
        f"G=`git -C {repo} commit -am source`; $G",
        f'X="$(git -C {repo} commit -am source)"',
    ]
    for cmd in blocked:
        res = init._on_pre_tool_call(
            tool_name="terminal", args={"command": cmd, "workdir": str(repo)}, session_id="cs_coordenv"
        )
        assert isinstance(res, dict) and res.get("action") == "block", f"not blocked: {cmd} -> {res}"

    # Docs work inside the clamp is still permitted, wrappers included.
    (repo / "docs" / "readme.md").write_text("# docs v3\n", encoding="utf-8")
    for cmd in (
        f"git -C {repo} add docs/readme.md",
        f'bash -lc "git -C {repo} add docs/readme.md"',
        f"GIT_DIR={gd} GIT_WORK_TREE={repo} git add docs/readme.md",
    ):
        res = init._on_pre_tool_call(
            tool_name="terminal", args={"command": cmd, "workdir": str(repo)}, session_id="cs_coordenv"
        )
        assert res is None, f"docs work blocked: {cmd} -> {res}"


def test_git02_post_tool_assertion_blocks_project_root_escape(env):
    """The post-tool net catches changes the static guard cannot attribute to the lane."""
    base, conn, _db = env
    repo = base / "repo-g02post"
    base_sha = _init_repo(repo)
    scope = "sw-g02post"
    _open_scope(conn, scope, repo, base_sha, "owner_g02post")
    bus_root = base / "bus-g02post"
    _step_id, wtp, _branch = _lane(conn, scope, repo, bus_root, base_sha, "lane-w", "cs_post")

    allowed_cmd = f"git -C {wtp} add -A"
    assert init._on_pre_tool_call(
        tool_name="terminal",
        args={"command": allowed_cmd, "workdir": str(wtp)},
        session_id="cs_post",
        tool_call_id="tc-esc",
    ) is None

    # A route the argv/env resolver cannot see (a wrapper script, an alias, `python -c`) still
    # cannot commit into the project root unnoticed.
    (repo / "src" / "app.py").write_text("VALUE = 'escaped'\n", encoding="utf-8")
    assert _git(repo, "commit", "-am", "escape").returncode == 0
    init._on_post_tool_call(
        tool_name="terminal",
        args={"command": allowed_cmd, "workdir": str(wtp)},
        result={"exit_code": 0},
        session_id="cs_post",
        tool_call_id="tc-esc",
    )
    latch = init._project_root_escape_for("cs_post")
    assert latch is not None and latch["detail"]["head_changed"] is True
    assert latch["detail"]["head_before"] == base_sha
    assert latch["detail"]["head_after"] != base_sha

    blocked = init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(wtp / "src" / "later.py"), "content": "LATER = 1\n"},
        session_id="cs_post",
        tool_call_id="tc-later",
    )
    assert isinstance(blocked, dict) and blocked.get("action") == "block"
    assert "project_root_escape" in json.dumps(blocked)

    # Escalating stays callable, but a swarm call never clears the latch by itself: that was the
    # laundering hole (one hive_inbox and the lane could mutate again).
    assert init._on_pre_tool_call(
        tool_name="hive_post",
        args={"to": "@coordinator", "message": "saw a project_root change from my lane", "decision": True},
        session_id="cs_post",
        tool_call_id="tc-report",
    ) is None
    assert init._project_root_escape_for("cs_post") is not None

    # The owner clears exactly this lane's latch, by name.
    ack = json.loads(
        tools.hive_scope({"action": "ack_root_changes", "targets": ["lane-w"]}, session_id="owner_g02post")
    )
    assert ack.get("ok") is True, ack
    assert ack.get("count") == 1
    assert init._project_root_escape_for("cs_post") is None

    # An uncommitted write into the project root is attributed to the offending paths.
    assert init._on_pre_tool_call(
        tool_name="terminal",
        args={"command": f"git -C {wtp} add -A", "workdir": str(wtp)},
        session_id="cs_post",
        tool_call_id="tc-dirty",
    ) is None
    (repo / "docs" / "readme.md").write_text("# defeated\n", encoding="utf-8")
    init._on_post_tool_call(
        tool_name="terminal",
        args={"command": f"git -C {wtp} add -A", "workdir": str(wtp)},
        result={"exit_code": 0},
        session_id="cs_post",
        tool_call_id="tc-dirty",
    )
    dirty = init._project_root_escape_for("cs_post")
    assert dirty is not None and dirty["detail"]["head_changed"] is False
    assert "docs/readme.md" in dirty["detail"]["paths"]
    assert init._on_pre_tool_call(
        tool_name="hive_post",
        args={"to": "@coordinator", "message": "reported the uncommitted root write", "decision": True},
        session_id="cs_post",
        tool_call_id="tc-report2",
    ) is None
    # Still latched: reporting is not acknowledging.
    assert init._project_root_escape_for("cs_post") is not None
    ack2 = json.loads(
        tools.hive_scope({"action": "ack_root_changes", "targets": ["cs_post"]}, session_id="owner_g02post")
    )
    assert ack2.get("ok") is True, ack2
    assert init._project_root_escape_for("cs_post") is None

    # A worktree-only change is normal lane work and must never latch.
    ok_path = wtp / "src" / "ok.py"
    assert init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(ok_path), "content": "OK = 1\n"},
        session_id="cs_post",
        tool_call_id="tc-ok",
    ) is None
    ok_path.write_text("OK = 1\n", encoding="utf-8")
    init._on_post_tool_call(
        tool_name="write_file",
        args={"path": str(ok_path), "content": "OK = 1\n"},
        result={"ok": True},
        session_id="cs_post",
        tool_call_id="tc-ok",
    )
    assert init._project_root_escape_for("cs_post") is None


# ── GIT-04: hooks run; submodules initialise ─────────────────────────────────

def test_git04_lane_commit_runs_hooks_and_surfaces_failure(env):
    base, _conn, _db = env
    repo = base / "repo-hooks"
    base_sha = _init_repo(repo)
    marker = repo / "HOOK_RAN"
    hook = _write_hook(
        repo,
        "pre-commit",
        f"#!/bin/sh\necho ran > '{marker.as_posix()}'\necho 'repo policy denied this commit' >&2\nexit 1\n",
    )
    if os.name != "nt":
        # git ignores a non-executable hook, which made this test pass for the wrong reason.
        assert os.access(hook, os.X_OK)
    wt = loop_driver.provision_worker_worktree(repo, base / "bus", "sw-g04-hook", "lane-h", base_sha)
    assert wt["ok"] is True, wt
    wtp = pathlib.Path(wt["worktree_path"])
    (wtp / "src" / "app.py").write_text("VALUE = 3\n", encoding="utf-8")

    ok, info, did_commit = loop_driver._stage_and_commit_worktree(str(wtp), "swarm(lane-h): submit")
    assert ok is False and did_commit is False
    assert marker.is_file(), "pre-commit hook did not run (--no-verify regression)"
    assert _git(wtp, "rev-parse", "HEAD").stdout.strip() == base_sha

    # A passing hook lets the lane commit through.
    _write_hook(repo, "pre-commit", "#!/bin/sh\nexit 0\n")
    ok2, sha2, did2 = loop_driver._stage_and_commit_worktree(str(wtp), "swarm(lane-h): submit")
    assert ok2 is True and did2 is True and len(sha2) >= 7


def test_git04_worker_worktree_initialises_submodules(env, tmp_path):
    _base, _conn, _db = env
    sub_src = tmp_path / "subsrc"
    sub_src.mkdir()
    assert _git(sub_src, "init").returncode == 0
    _git(sub_src, "config", "user.email", "sub@example.com")
    _git(sub_src, "config", "user.name", "Sub")
    (sub_src / "lib.txt").write_text("vendored\n", encoding="utf-8")
    assert _git(sub_src, "add", "lib.txt").returncode == 0
    assert _git(sub_src, "commit", "-m", "sub init").returncode == 0

    repo = tmp_path / "repo-sub"
    _init_repo(repo)
    add = _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", str(sub_src), "vendor/sub")
    assert add.returncode == 0, add.stderr
    assert _git(repo, "commit", "-m", "add submodule").returncode == 0
    base_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()

    wt = loop_driver.provision_worker_worktree(repo, tmp_path / "bus-sub", "sw-g04-sub", "lane-s", base_sha)
    assert wt["ok"] is True, wt
    wtp = pathlib.Path(wt["worktree_path"])
    assert (wtp / "vendor" / "sub" / "lib.txt").read_text(encoding="utf-8") == "vendored\n"


# ── GIT-07: integration truth; close refuses unlanded work ───────────────────

def _conflict_fixture(conn, base: pathlib.Path, scope: str):
    repo = base / "repo-g07"
    base_sha = _init_repo(repo)
    _open_scope(conn, scope, repo, base_sha, "owner_g07")
    bus_root = base / "bus-g07"

    lanes = {}
    for lane, body in (("lane-ok", None), ("lane-a", "VALUE = 'A'\n"), ("lane-b", "VALUE = 'B'\n")):
        step_id, wtp, branch = _lane(conn, scope, repo, bus_root, base_sha, lane, f"cs_{lane}")
        if body is None:
            (wtp / "src" / "ok.py").write_text("OK = True\n", encoding="utf-8")
        else:
            (wtp / "src" / "app.py").write_text(body, encoding="utf-8")
        lanes[lane] = (step_id, wtp, branch)

    results = {}
    for lane, (step_id, wtp, branch) in lanes.items():
        results[lane] = loop_driver.enqueue_and_rebase_worktree(
            conn, scope, step_id, lane, branch, str(wtp), str(repo), str(bus_root), base_sha
        )
    return repo, bus_root, base_sha, lanes, results


def test_git07_conflict_never_reports_landed_and_close_fails(env):
    base, conn, _db = env
    scope = "sw-g07"
    repo, bus_root, base_sha, lanes, results = _conflict_fixture(conn, base, scope)
    assert results["lane-ok"]["state"] == "merged"
    assert results["lane-a"]["state"] == "merged"
    assert results["lane-b"]["state"] == "conflict"
    assert results["lane-b"]["conflict_files"] == ["src/app.py"]

    int_res = loop_driver.integrate_scope_worktrees(conn, scope, bus_root=str(bus_root), project_root=str(repo))
    assert int_res["ok"] is False
    assert int_res["applied"] is False
    assert int_res["needs_refinery"] is True
    assert "src/app.py" in (int_res.get("conflict_files") or [])
    assert int_res["landed_count"] < int_res["candidate_count"]
    # All-or-nothing: the non-conflicting lane did not silently land either.
    assert not (repo / "src" / "ok.py").exists()
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    rows = bus.merge_queue_list(conn, scope)
    assert rows and all(str(r["state"]) != "applied" for r in rows)

    # Close must refuse and keep the scope open — never "verified" with zero files landed.
    for _, (step_id, _wtp, _br) in lanes.items():
        conn.execute("UPDATE steps SET status='skipped' WHERE scope_id=? AND step_id=?", (scope, step_id))
    conn.commit()
    closed = json.loads(tools.hive_scope({"action": "close", "scope_id": scope, "summary": "verified close"}, session_id="owner_g07"))
    assert closed["ok"] is False and closed["verified"] is False and closed["closed"] is False
    assert closed["error_code"] in ("integration_conflict", "integration_unlanded")
    assert "src/app.py" in (closed.get("conflict_files") or [])
    assert str(bus.scope_get(conn, scope)["state"]) not in ("closed", "retired")
    assert not (repo / "src" / "ok.py").exists()
    # Worktrees/branches are preserved so the work is not lost.
    assert all(wtp.is_dir() for _sid, wtp, _br in lanes.values())

    # A forced close still proceeds but can never be reported verified.
    forced = json.loads(tools.hive_scope({"action": "close", "scope_id": scope, "force": True, "summary": "force"}, session_id="owner_g07"))
    assert forced["ok"] is True and forced["closed"] is True
    assert forced["verified"] is False and forced["integration_failed"] is True
    assert "src/app.py" in (forced.get("conflict_files") or [])
    assert str(bus.scope_get(conn, scope)["state"]) == "closed"
    for _step_id, _wtp, branch in lanes.values():
        assert _git(repo, "rev-parse", "--verify", f"refs/heads/{branch}").returncode == 0


def test_git07_clean_integration_lands_and_marks_applied(env):
    base, conn, _db = env
    scope = "sw-g07ok"
    repo = base / "repo-g07ok"
    base_sha = _init_repo(repo)
    _open_scope(conn, scope, repo, base_sha, "owner_g07ok")
    bus_root = base / "bus-g07ok"
    step_id, wtp, branch = _lane(conn, scope, repo, bus_root, base_sha, "lane-1", "cs_1")
    (wtp / "src" / "feature.py").write_text("FEATURE = True\n", encoding="utf-8")
    enq = loop_driver.enqueue_and_rebase_worktree(conn, scope, step_id, "lane-1", branch, str(wtp), str(repo), str(bus_root), base_sha)
    assert enq["state"] == "merged"

    res = loop_driver.integrate_scope_worktrees(conn, scope, bus_root=str(bus_root), project_root=str(repo))
    assert res["ok"] is True, res
    assert res["applied"] is True
    assert res["landed_count"] == res["candidate_count"] == 1
    assert (repo / "src" / "feature.py").read_text(encoding="utf-8") == "FEATURE = True\n"
    assert [r["state"] for r in bus.merge_queue_list(conn, scope)] == ["applied"]


# ── GIT-08: stale locks repaired; cleanup reports orphans ────────────────────

def test_git08_stale_index_lock_repaired_and_orphan_branch_reported(env):
    base, conn, _db = env
    scope = "sw-g08"
    repo = base / "repo-g08"
    base_sha = _init_repo(repo)
    _open_scope(conn, scope, repo, base_sha, "owner_g08")
    bus_root = base / "bus-g08"
    step_id, wtp, branch = _lane(conn, scope, repo, bus_root, base_sha, "lane-1", "cs_1")
    (wtp / "src" / "new.py").write_text("NEW = 1\n", encoding="utf-8")
    assert loop_driver.enqueue_and_rebase_worktree(conn, scope, step_id, "lane-1", branch, str(wtp), str(repo), str(bus_root), base_sha)["state"] == "merged"

    # A crashed git leaves an empty .git/index.lock; a FRESH lock must not be reaped.
    lock = repo / ".git" / "index.lock"
    lock.write_text("", encoding="utf-8")
    assert loop_driver._reap_stale_index_lock(repo)["reaped"] is False
    old = time.time() - 600
    os.utime(lock, (old, old))

    res = loop_driver.integrate_scope_worktrees(conn, scope, bus_root=str(bus_root), project_root=str(repo))
    assert res["ok"] is True, res
    assert res["applied"] is True
    assert (repo / "src" / "new.py").is_file()
    assert not lock.exists()
    assert res.get("stale_index_lock_reaped") is True

    # A lane branch that never landed survives cleanup and is reported, never deleted.
    orphan_step, orphan_wt, orphan_branch = _lane(conn, scope, repo, bus_root, base_sha, "lane-orphan", "cs_orphan")
    (orphan_wt / "src" / "orphan.py").write_text("ORPHAN = 1\n", encoding="utf-8")
    ok_o, _sha_o, did_o = loop_driver._stage_and_commit_worktree(str(orphan_wt), "orphan lane work")
    assert ok_o is True and did_o is True
    clean = loop_driver.cleanup_scope_worktrees(repo, bus_root, scope, conn=conn)
    assert clean["ok"] is True
    assert not orphan_wt.exists()
    assert orphan_branch in [b["branch_name"] for b in clean["orphan_branches"]]
    assert _git(repo, "rev-parse", "--verify", f"refs/heads/{orphan_branch}").returncode == 0
    # Native git owns the admin entries: no stale worktree registration remains for this scope.
    listing = _git(repo, "worktree", "list", "--porcelain").stdout
    assert str(orphan_wt) not in listing


def test_git08_dead_pid_git_lock_reaped_without_full_timeout(env):
    base, _conn, _db = env
    repo = base / "repo-lock"
    _init_repo(repo)
    common = loop_driver._resolve_git_common_dir(repo)
    lock = common / "hermes-swarm-git.lock"
    lock.write_text(json.dumps({"pid": 99999999, "ts": time.time() - 2.0}), encoding="utf-8")

    started = time.monotonic()
    with loop_driver._git_repo_lock(repo, timeout_s=5.0) as locked_dir:
        assert locked_dir == common
    assert time.monotonic() - started < 2.0
    assert not lock.exists()

    # A lock whose owner is provably alive is honoured (short timeout raises instead of stealing).
    lock.write_text(json.dumps({"pid": os.getpid(), "ts": time.time()}), encoding="utf-8")
    with pytest.raises(TimeoutError):
        with loop_driver._git_repo_lock(repo, timeout_s=0.3):
            pass
    lock.unlink()


def test_native_worktree_lifecycle_provision_reuse_remove(env):
    base, conn, _db = env
    repo = base / "repo-life"
    base_sha = _init_repo(repo)
    scope = "sw-life"
    _open_scope(conn, scope, repo, base_sha, "owner_life")
    bus_root = base / "bus-life"

    _step, wtp, branch = _lane(conn, scope, repo, bus_root, base_sha, "lane-1", "cs_life")
    assert _git(wtp, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() == branch
    again = loop_driver.provision_worker_worktree(repo, bus_root, scope, "lane-1", base_sha)
    assert again["ok"] is True and again["reused"] is True

    (wtp / "src" / "work.py").write_text("WORK = 1\n", encoding="utf-8")
    ok, sha, did = loop_driver._stage_and_commit_worktree(str(wtp), "lane work")
    assert ok is True and did is True

    res = loop_driver._remove_single_worktree(str(repo), str(wtp), branch)
    assert res["ok"] is True and res["removed"] is True and res["pruned"] is True
    assert not wtp.exists()
    assert str(wtp) not in _git(repo, "worktree", "list", "--porcelain").stdout
