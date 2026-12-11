"""v25 final hardening: fail-closed opaque-shell policy for clamped callers.

A worktree-isolated lane and a path-clamped caller are judged by the argv the guard can
parse. Shell grouping/subshells, control forms, ``eval``/``source``/``.``/``exec``,
stdin interpreters (``| sh -``), PowerShell scriptblocks and inline ``-c``/``-e`` code
hand text to a later evaluator, so no path clamp can be proven. They are refused outright
instead of being classified as inert and allowed.

Simple, fully parsed commands keep working: an in-worktree commit, read-only git on the
contract root, docs-only commits, and ordinary ``&&`` / ``;`` pipelines.

No LLM calls; fixtures are real throwaway repos and real native worktrees.
"""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from _kit import load

bus = load("bus")
loop_driver = load("loop_driver")
init = load("__init__")
guard = load("intent_guard")
pre_tool = load("_hooks.pre_tool")
tools = load("tools")


def _git(cwd: pathlib.Path | str, *args: str) -> subprocess.CompletedProcess[str]:
    cmd = ["git", "-C", str(cwd), *args]
    if __import__("os").name == "nt":
        cmd[1:1] = ["-c", "core.longpaths=true"]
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
    (path / ".gitignore").write_text("dist/\ncoverage/\n__pycache__/\n.pytest_cache/\n", encoding="utf-8")
    assert _git(path, "add", ".").returncode == 0
    assert _git(path, "commit", "-m", "init").returncode == 0
    return _git(path, "rev-parse", "HEAD").stdout.strip()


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
        vision_anchor="opaque shell policy",
        loop_spec={"project_root": str(repo), "base_sha": base_sha},
    )


def _coder_lane(conn, scope_id: str, repo: pathlib.Path, bus_root: pathlib.Path, base_sha: str,
                lane: str, session: str):
    wt = loop_driver.provision_worker_worktree(repo, bus_root, scope_id, lane, base_sha)
    assert wt["ok"] is True, wt
    step_id = bus.step_create(
        conn, scope_id, lane, role_profile="coder", lane_key=lane,
        work_packet={
            "allowed_paths": ["src/**"],
            "project_root": str(repo),
            "worktree_path": wt["worktree_path"],
            "branch_name": wt["branch_name"],
            "base_sha": base_sha,
        },
    )
    bus.roster_upsert(
        conn, scope_id, session, role_name=lane, role_profile="coder", state="active",
        worktree_path=wt["worktree_path"], allowed_paths=["src/**"],
    )
    conn.execute(
        "UPDATE steps SET status='active', child_session=? WHERE scope_id=? AND step_id=?",
        (session, scope_id, step_id),
    )
    conn.commit()
    return step_id, pathlib.Path(wt["worktree_path"]), wt["branch_name"]


def _docs_coordinator(conn, scope_id: str, repo: pathlib.Path, session: str) -> None:
    bus.roster_upsert(
        conn, scope_id, session, role_name="coord", role_profile="coordinator", state="active",
        allowed_paths=["docs/**"],
    )
    st = bus.step_create(
        conn, scope_id, "coord-lane", role_profile="coordinator", lane_key="coord-lane",
        work_packet={"allowed_paths": ["docs/**"], "project_root": str(repo)},
    )
    conn.execute(
        "UPDATE steps SET status='active', child_session=? WHERE scope_id=? AND step_id=?",
        (session, scope_id, st),
    )
    conn.commit()


def _pre(cmd: str, workdir: pathlib.Path | str, session: str) -> dict | None:
    return init._on_pre_tool_call(
        tool_name="terminal", args={"command": cmd, "workdir": str(workdir)}, session_id=session,
    )


def _assert_block(res, label: str) -> None:
    assert isinstance(res, dict) and res.get("action") == "block", f"not blocked: {label} -> {res}"
    assert "Opaque shell execution" in str(res.get("message") or ""), f"wrong block reason: {res}"


def _git_forms(root: str, wt_root: str) -> list[str]:
    return [
        f"(git -C {root} commit -am grouped)",
        f"{{ git -C {root} commit -am grouped; }}",
        f"! git -C {root} commit -am negated",
        f"if true; then git -C {root} commit -am conditional; fi",
        f"for i in 1 2; do git -C {root} commit -am looped; done",
        f"f() {{ git -C {root} commit -am defined; }}; f",
        f"printf 'git -C \"{root}\" commit -am stdin\\n' | sh -",
        f"printf 'git -C {wt_root} status\\n' | bash -",
        f"bash <<< 'git -C {root} status'",
        "printf 'git status\\n' | sh -e",
    ]


def _os_forms(outside: pathlib.Path) -> list[str]:
    # These strings are only handed to the guard classifier; none of them is executed.
    out = str(outside)
    return [
        f'eval "rm -rf {out}"',
        f"""perl -e 'system("rm -rf {out}")'""",
        f"echo `rm -rf {out}`",
        f"& {{ Remove-Item -Recurse -Force {out} }}",
        f". {{ Remove-Item -Recurse -Force {out} }}",
        f'iex "Remove-Item -Recurse -Force {out}"',
        f'Invoke-Expression "Remove-Item -Recurse -Force {out}"',
        f"exec rm -rf {out}",
        f"sudo exec rm -rf {out}",
        f"source {out}/esc.sh",
        f"command source {out}/esc.sh",
        f". {out}/esc.sh",
        f"""node -e "require('fs').rmSync('{out}',{{recursive:true}})" """.strip(),
        f"""python -c "import shutil; shutil.rmtree(r'{out}')" """.strip(),
        f"""env X=1 python -c "import os; os.system('rm -rf {out}')" """.strip(),
    ]


def test_opaque_classifier_unit_matrix():
    """Every listed spelling is labelled; parsed commands and quoted text are not."""
    out = "C:/outside"
    blocked = _git_forms("/r", "/w") + _os_forms(pathlib.Path(out))
    blocked += [
        'source /tmp/esc.sh',
        ". /tmp/esc.sh",
        'bash <<\'EOF\'\ngit status\nEOF',
        'sh -c "git status" && eval "true"',
        "! (git status)",
    ]
    for cmd in blocked:
        assert guard._opaque_shell_reason(cmd), f"opaque form not labelled: {cmd}"

    allowed = [
        "git -C /r status",
        "git -C /w commit -am ok",
        "git -C /w status && git -C /w log -1",
        "git -C /w status; git -C /w log -1",
        "printf x | grep x",
        'echo "if (x) { y }"',
        'echo "eval source exec"',
        "git log --grep 'for|while' -1",
        "echo $((1 + 2))",
        'echo "$(git -C /r status --short)"',
        "python script.py",
        "node build.js",
        'bash -c "git status"',
        "powershell -c 'Get-ChildItem src'",
    ]
    for cmd in allowed:
        assert guard._opaque_shell_reason(cmd) == "", f"false opaque: {cmd}"


def test_lane_blocks_every_opaque_form_without_executing(env):
    base, conn, _db = env
    repo = base / "repo-opaque"
    base_sha = _init_repo(repo)
    scope = "sw-opaque"
    _open_scope(conn, scope, repo, base_sha, "owner_opaque")
    _step, wtp, _branch = _coder_lane(conn, scope, repo, base / "bus-opaque", base_sha, "lane-o", "cs_opaque")

    outside = base / "outside"
    outside.mkdir()
    sentinel = outside / "keep.txt"
    sentinel.write_text("keep\n", encoding="utf-8")

    for cmd in _git_forms(str(repo), str(wtp)) + _os_forms(outside):
        _assert_block(_pre(cmd, wtp, "cs_opaque"), cmd)

    # Nothing ran: the root HEAD, its source file and the outside sentinel are untouched.
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == base_sha
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert sentinel.read_text(encoding="utf-8") == "keep\n"


def test_lane_keeps_simple_in_lane_and_read_only_commands(env):
    base, conn, _db = env
    repo = base / "repo-opaque-ok"
    base_sha = _init_repo(repo)
    scope = "sw-opaque-ok"
    _open_scope(conn, scope, repo, base_sha, "owner_opaque_ok")
    _step, wtp, _branch = _coder_lane(conn, scope, repo, base / "bus-opaque-ok", base_sha, "lane-ok", "cs_opaque_ok")
    root = str(repo)

    (wtp / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    allowed = [
        f"git -C {wtp} status",
        f"git -C {wtp} commit -am 'lane work'",
        f"git -C {wtp} commit -m 'lane docs note' -- src/app.py",
        f"git -C {root} status",
        f"git -C {root} log -1",
        f"git -C {root} rev-parse HEAD",
        f"git -C {wtp} status && git -C {wtp} log -1",
        f"git -C {wtp} status; git -C {wtp} log -1",
        "ls src",
        "cat src/app.py",
        "printf 'x\\n' | grep x",
        'echo "if (x) { y }"',
        'git log --grep "eval|source" -1',
    ]
    for cmd in allowed:
        assert _pre(cmd, wtp, "cs_opaque_ok") is None, f"lane work blocked: {cmd}"

    # The project root is still untouched; only the lane copy changed.
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == base_sha
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_docs_coordinator_blocks_opaque_and_keeps_docs_commits(env):
    base, conn, _db = env
    repo = base / "repo-opaque-coord"
    base_sha = _init_repo(repo)
    scope = "sw-opaque-coord"
    _open_scope(conn, scope, repo, base_sha, "owner_opaque_coord")
    _docs_coordinator(conn, scope, repo, "cs_opaque_coord")
    outside = base / "outside-coord"
    outside.mkdir()
    sentinel = outside / "keep.txt"
    sentinel.write_text("keep\n", encoding="utf-8")

    for cmd in _git_forms(str(repo), str(repo)) + _os_forms(outside):
        _assert_block(_pre(cmd, repo, "cs_opaque_coord"), cmd)

    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == base_sha
    assert sentinel.read_text(encoding="utf-8") == "keep\n"

    (repo / "docs" / "readme.md").write_text("# docs opaque\n", encoding="utf-8")
    allowed = [
        f"git -C {repo} status --short",
        f"git -C {repo} commit -am 'docs opaque'",
        f"git -C {repo} commit -m 'docs pathspec' -- docs/readme.md",
        "printf 'docs\\n'",
    ]
    for cmd in allowed:
        assert _pre(cmd, repo, "cs_opaque_coord") is None, f"docs work blocked: {cmd}"


def test_unclamped_coder_keeps_inline_inspection(env):
    """The policy is scoped to worktree/path-clamped callers, not every swarm member."""
    base, conn, _db = env
    repo = base / "repo-opaque-free"
    base_sha = _init_repo(repo)
    scope = "sw-opaque-free"
    _open_scope(conn, scope, repo, base_sha, "owner_opaque_free")
    bus.roster_upsert(conn, scope, "cs_opaque_free", role_name="coder-free", role_profile="coder", state="active")
    conn.commit()

    assert _pre('python -c "print(1)"', repo, "cs_opaque_free") is None
