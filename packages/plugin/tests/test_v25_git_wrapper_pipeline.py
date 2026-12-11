"""v25 GIT-02 P0 residuals: run-time-completed git argv and clustered short options.

Two escapes from the final audit are pinned here:

* a *pipeline/tool wrapper* completes git's argv at run time. ``printf '%s\\n' commit -am x |
  xargs git -C <root>`` was parsed as a git invocation with no subcommand, so the parser
  dropped it: the guard saw nothing mutating, allowed the call, and ``xargs`` built
  ``git -C <root> commit -am x`` which moved project_root's HEAD with no latch armed.
  ``find -exec``/``-execdir`` (``{}`` paths), ``parallel``/``sem`` (``:::` words``), an
  ``awk``/``eval`` program holding a git command, and a shell reading a script from stdin are
  the same family: the executed argv is not the parsed argv.
* clustered short options hide flags from the source-write decision. ``git commit -am x`` is
  getopt for ``git commit -a -m x``, but a check looking for the literal token ``-a`` missed it,
  so a docs-clamped coordinator could commit every modified tracked file (including ``src``)
  while ``git commit -a -m x`` was refused.

Both stay fail-closed for a worktree-isolated lane and a path-clamped coordinator, while
in-worktree git, read-only git on the contract root, and docs-only work keep working.

No LLM calls; fixtures are real throwaway repos + real native worktrees.
"""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from _kit import load

bus = load("bus")
loop_driver = load("loop_driver")
init = load("__init__")
pre_tool = load("_hooks.pre_tool")
tools = load("tools")


# ── helpers ──────────────────────────────────────────────────────────────────

def _git(cwd: pathlib.Path | str, *args: str) -> subprocess.CompletedProcess[str]:
    cmd = ["git"]
    import os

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
        vision_anchor="git wrapper/pipeline isolation",
        loop_spec={"project_root": str(repo), "base_sha": base_sha},
    )


def _coder_lane(conn, scope_id: str, repo: pathlib.Path, bus_root: pathlib.Path, base_sha: str,
                lane: str, session: str):
    wt = loop_driver.provision_worker_worktree(repo, bus_root, scope_id, lane, base_sha)
    assert wt["ok"] is True, wt
    step_id = bus.step_create(
        conn,
        scope_id,
        lane,
        role_profile="coder",
        lane_key=lane,
        work_packet={
            "allowed_paths": ["src/**"],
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
        allowed_paths=["src/**"],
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


def _pre(cmd: str, workdir: pathlib.Path | str, session: str, tcid: str = "") -> dict | None:
    kwargs = {"tool_name": "terminal", "args": {"command": cmd, "workdir": str(workdir)}, "session_id": session}
    if tcid:
        kwargs["tool_call_id"] = tcid
    return init._on_pre_tool_call(**kwargs)


def _assert_block(res, label: str) -> None:
    assert isinstance(res, dict) and res.get("action") == "block", f"not blocked: {label} -> {res}"


# ── GIT-02h: wrappers that complete git's argv at run time ───────────────────

def _wrapper_commands(root: str) -> list[str]:
    """Every wrapper family that hands git an argv the static parser only sees a prefix of."""
    return [
        # the exact final-audit escape: xargs appends stdin words after `git -C <root>`
        f"printf '%s\\n' commit -am x | xargs git -C {root}",
        f"printf '%s\\n' -am x | xargs git -C {root} commit",
        f"printf 'commit\\n-am\\nx\\n' | xargs -0 git -C {root}",
        # find -exec substitutes matched paths and runs the command per match
        f"find . -maxdepth 0 -exec git -C {root} commit -am x \\;",
        f"find . -maxdepth 0 -name '*.py' -exec git -C {root} commit -am x {{}} \\;",
        # parallel/sem append each `:::` (or stdin) item
        f"parallel git -C {root} commit -am x ::: 1",
        f"parallel 'git -C {root} commit -am x' ::: 1",
        # awk/eval execute text the argv parser never sees; sh reads the pipeline on stdin
        f"awk 'BEGIN{{system(\"git -C {root} commit -am x\")}}'",
        f'eval "git -C {root} commit -am x"',
        f"printf 'git -C {root} commit -am x\\n' | sh",
    ]


def test_lane_wrapper_supplied_git_argv_is_blocked(env):
    base, conn, _db = env
    repo = base / "repo-wrap"
    base_sha = _init_repo(repo)
    scope = "sw-wrap"
    _open_scope(conn, scope, repo, base_sha, "owner_wrap")
    _step, wtp, _branch = _coder_lane(conn, scope, repo, base / "bus-wrap", base_sha, "lane-w", "cs_wrap")
    root = str(repo)

    for cmd in _wrapper_commands(root):
        _assert_block(_pre(cmd, wtp, "cs_wrap"), cmd)

    # Nothing ran: the project root still sits at its base commit, untouched.
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == base_sha
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"

    allowed = [
        # the lane's own worktree is the sanctioned place for wrapper-fed git
        f"printf '%s\\n' -am ok | xargs git -C {wtp} commit",
        f"find . -maxdepth 1 -exec git -C {wtp} add {{}} \\;",
        f"git -C {wtp} status",
        # read-only git on the contract root stays allowed
        f"git -C {root} status",
        f"git -C {root} log -1",
        # commands with no embedded mutating git stay cheap and allowed
        "find . -maxdepth 1 -name '*.py'",
        "awk '{print $1}' src/app.py",
        f"git -C {wtp} status && git -C {wtp} log -1",
    ]
    for cmd in allowed:
        assert _pre(cmd, wtp, "cs_wrap") is None, f"lane work blocked: {cmd}"

    # Opaque execution is refused outright even when the hidden payload is harmless.
    for cmd in ('eval "git status"', "printf 'hello\\n' | sh"):
        _assert_block(_pre(cmd, wtp, "cs_wrap"), cmd)


def test_docs_coordinator_wrapper_supplied_git_argv_is_blocked(env):
    base, conn, _db = env
    repo = base / "repo-wrap-coord"
    base_sha = _init_repo(repo)
    scope = "sw-wrap-coord"
    _open_scope(conn, scope, repo, base_sha, "owner_wrap_coord")
    _docs_coordinator(conn, scope, repo, "cs_wrap_coord")
    root = str(repo)
    (repo / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")

    for cmd in _wrapper_commands(root):
        _assert_block(_pre(cmd, repo, "cs_wrap_coord"), cmd)

    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == base_sha
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"

    # Docs-only work inside the clamp keeps working, wrapper-fed or not.
    (repo / "docs" / "readme.md").write_text("# docs wrapper\n", encoding="utf-8")
    for cmd in (
        f"git -C {root} add docs/readme.md",
        f"git -C {root} status --short",
        f"git -C {root} diff -- docs/readme.md",
        "printf 'docs\\n'",
    ):
        assert _pre(cmd, repo, "cs_wrap_coord") is None, f"docs work blocked: {cmd}"


# ── GIT-02h: clustered short options in the source-write decision ────────────

def test_clustered_commit_all_flag_is_judged_like_its_expansion(env):
    """`git commit -am x` is `-a -m x`: both must be refused for a docs-clamped caller."""
    base, conn, _db = env
    repo = base / "repo-cluster"
    base_sha = _init_repo(repo)
    scope = "sw-cluster"
    _open_scope(conn, scope, repo, base_sha, "owner_cluster")
    _docs_coordinator(conn, scope, repo, "cs_cluster")
    root = str(repo)

    # A modified-but-unstaged source file: only `-a`/`--all` would land it.
    (repo / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")

    for cmd in (
        f"git -C {root} commit -am source",
        f"git -C {root} commit -amsource-message",
        f"git -C {root} commit -a -m source",
        f"git -C {root} commit --all -m source",
        f"git -C {root} commit -qam source",
    ):
        _assert_block(_pre(cmd, repo, "cs_cluster"), cmd)

    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == base_sha
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"

    # An index-only commit with nothing staged lands nothing, so it stays allowed (the guard
    # must not be a blanket ban on `git commit`).
    assert _pre(f"git -C {root} commit -m 'nothing staged'", repo, "cs_cluster") is None
    assert _pre(f"git -C {root} status --short", repo, "cs_cluster") is None

    # With only docs modified, the same clustered `-am` is legitimate work.
    assert _git(repo, "checkout", "--", "src/app.py").returncode == 0
    (repo / "docs" / "readme.md").write_text("# docs cluster\n", encoding="utf-8")
    assert _pre(f"git -C {root} commit -am 'docs cluster'", repo, "cs_cluster") is None
    assert _pre(f"git -C {root} commit -m 'docs only' -- docs/readme.md", repo, "cs_cluster") is None


def test_clustered_flag_parsing_unit_matrix():
    """The flag expansion and its consumers agree, including the pathspec fallback."""
    pt = pre_tool

    assert pt._git_normalize_args("commit", ["-am", "x"]) == ["-a", "-m", "x"]
    assert pt._git_normalize_args("commit", ["-amx"]) == ["-a", "-m", "x"]
    assert pt._git_normalize_args("commit", ["-a", "-m", "x"]) == ["-a", "-m", "x"]
    assert pt._git_normalize_args("commit", ["--all", "-m", "x"]) == ["--all", "-m", "x"]
    assert pt._git_normalize_args("commit", ["-m", "x"]) == ["-m", "x"]
    assert pt._git_normalize_args("", ["-am", "x"]) == ["-a", "-m", "x"]

    assert pt._git_args_request_all(["-a"]) is True
    assert pt._git_args_request_all(["-am"]) is True
    assert pt._git_args_request_all(["--all"]) is True
    assert pt._git_args_request_all(["-m", "x"]) is False
    assert pt._git_args_request_all(["--amend", "-m", "x"]) is False
    # A message that merely contains an `a`-ish token is not `--all`.
    assert pt._git_args_request_all(["-m", "add a file"]) is False

    # A clustered message flag does not become a pathspec.
    assert pt._git_pathspecs("commit", ["-am", "x"]) == []
    assert pt._git_pathspecs("commit", ["-qam", "x"]) == []
    assert pt._git_pathspecs("commit", ["-m", "docs/readme.md"]) == []
    assert pt._git_pathspecs("commit", ["-am", "x", "--", "docs/readme.md"]) == ["docs/readme.md"]

    parsed = pt._git_parse_args(["-C", "/r", "commit", "-am", "x"])
    assert parsed is not None
    assert parsed["args"] == ["-a", "-m", "x"]
    assert parsed["raw_args"] == ["-am", "x"]

    # A clustered deletion flag still marks a branch/tag write.
    assert pt._git_sub_is_mutating("branch", ["-Dm", "old"]) is True
    assert pt._git_sub_is_mutating("branch", ["-a"]) is False


def test_wrapper_invocations_are_unverified_and_mutating():
    """Static classifiers treat a run-time-completed git argv as unverified, never as inert."""
    pt = pre_tool
    root = "/r"
    forms = [
        f"printf '%s\\n' commit -am x | xargs git -C {root}",
        f"printf '%s\\n' -am x | xargs git -C {root} commit",
        f"find . -exec git -C {root} commit -am x \\;",
        f"find . -exec git -C {root} add {{}} \\;",
        f"parallel git -C {root} commit -am x ::: 1",
        f"parallel 'git -C {root} commit -am x' ::: 1",
        f"awk 'BEGIN{{system(\"git -C {root} commit -am x\")}}'",
        f'eval "git -C {root} commit -am x"',
        f"printf 'git -C {root} commit -am x\\n' | sh",
    ]
    for cmd in forms:
        assert pt._git_command_is_mutating(cmd) is True, f"wrapper form not mutating: {cmd}"

    # A `find -exec` template with no `{}` still runs a complete, literal argv: it is mutating
    # but verifiable (its pathspecs are exactly what the parser saw).
    argv_completed = [c for c in forms if c != f"find . -exec git -C {root} commit -am x \\;"]
    for cmd in argv_completed:
        assert pt._git_has_unverified_sub(cmd) is True, f"wrapper form verified: {cmd}"
    assert pt._git_has_unverified_sub(f"find . -exec git -C {root} commit -am x \\;") is False

    inert = [
        f"git -C {root} status",
        "find . -maxdepth 1 -name '*.py'",
        "awk '{print $1}' f.txt",
        'eval "git status"',
        "printf 'hello\\n' | sh",
    ]
    for cmd in inert:
        assert pt._git_command_is_mutating(cmd) is False, f"read-only classified mutating: {cmd}"
        assert pt._git_has_unverified_sub(cmd) is False, f"read-only unverified: {cmd}"


# ── GIT-02i: shell-variable indirection ──────────────────────────────────────

def _variable_indirection_commands(root: str) -> list[str]:
    """A git command whose text is assigned to a variable and only expanded at run time."""
    return [
        f"G='git -C {root} commit -am x'; $G",
        f"G='git -C {root} commit -am x'; eval \"$G\"",
        f"G='git -C {root} commit -am x'; bash -c \"$G\"",
        f"G='git -C {root} commit -am x'; sh -c \"$G\"",
        # double-quoted value, chained assignment, and a value that only names the binary
        f"G=\"git -C {root} commit -am x\"; $G",
        f"G='git -C {root} commit -am x'; H=\"$G\"; $H",
        f"G='git'; $G -C {root} commit -am x",
        # an unassigned command word is an argv the parser cannot see (cross-call env)
        "$GIT_SWARM_UNSET",
    ]


def _runtime_completed_commands(root: str) -> list[str]:
    """The P2 family: argv completed by stdin/awk after the static prefix the parser sees."""
    return [
        f"printf 'commit -am x' | xargs -I % sh -c 'git -C {root} %'",
        f"printf 'git -C {root} commit -am x\\n' | sh -",
        f"printf 'git -C {root} commit -am x\\n' | bash -",
        f"SUB='commit -am x'; awk 'BEGIN{{system(\"git -C {root} \" ENVIRON[\"SUB\"])}}'",
    ]


def test_lane_shell_variable_indirection_is_blocked(env):
    base, conn, _db = env
    repo = base / "repo-var"
    base_sha = _init_repo(repo)
    scope = "sw-var"
    _open_scope(conn, scope, repo, base_sha, "owner_var")
    _step, wtp, _branch = _coder_lane(conn, scope, repo, base / "bus-var", base_sha, "lane-v", "cs_var")
    root = str(repo)

    for cmd in _variable_indirection_commands(root) + _runtime_completed_commands(root):
        _assert_block(_pre(cmd, wtp, "cs_var"), cmd)

    # Nothing ran: the project root still sits at its base commit, untouched.
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == base_sha
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"

    # The lane's own worktree and read-only git on the contract root stay allowed.
    allowed = [
        f"G='git -C {wtp} status'; $G",
        f"G='git -C {wtp} commit -am ok'; $G",
        f"G='git -C {root} status'; $G",
        f"G='git -C {root} log -1'; $G",
        f"G='git'; $G --version",
        f"printf 'status\\n' | xargs -I % sh -c 'git -C {wtp} %'",
        "printf 'hello\\n' | xargs -I % sh -c 'echo %'",
    ]
    for cmd in allowed:
        assert _pre(cmd, wtp, "cs_var") is None, f"lane work blocked: {cmd}"

    # A shell reading a script from stdin is opaque even when the script is read-only.
    _assert_block(_pre(f"printf 'git -C {wtp} status\\n' | sh -", wtp, "cs_var"), "stdin shell")


def test_docs_coordinator_shell_variable_indirection_is_blocked(env):
    base, conn, _db = env
    repo = base / "repo-var-coord"
    base_sha = _init_repo(repo)
    scope = "sw-var-coord"
    _open_scope(conn, scope, repo, base_sha, "owner_var_coord")
    _docs_coordinator(conn, scope, repo, "cs_var_coord")
    root = str(repo)
    (repo / "src" / "app.py").write_text("VALUE = 7\n", encoding="utf-8")

    for cmd in _variable_indirection_commands(root) + _runtime_completed_commands(root):
        _assert_block(_pre(cmd, repo, "cs_var_coord"), cmd)

    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == base_sha
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 7\n"

    assert _pre(f"G='git -C {root} status'; $G", repo, "cs_var_coord") is None
    _assert_block(_pre(f"printf 'git -C {root} status\\n' | sh -", repo, "cs_var_coord"), "stdin shell")

    # Docs-only work inside the clamp keeps working through the same indirection.
    assert _git(repo, "checkout", "--", "src/app.py").returncode == 0
    (repo / "docs" / "readme.md").write_text("# docs var\n", encoding="utf-8")
    assert _pre(f"G='git -C {root} commit -am docs'; $G", repo, "cs_var_coord") is None


def test_variable_indirection_resolution_unit_matrix():
    """Assignments resolve through quoting/chaining; xargs -I / sh - / awk ENVIRON are unverified."""
    pt = pre_tool
    root = "/r"

    forms = [
        f"G='git -C {root} commit -am x'; $G",
        f"G=\"git -C {root} commit -am x\"; $G",
        f"G='git -C {root} commit -am x'; H=\"$G\"; $H",
        f"G='git'; $G -C {root} commit -am x",
        f"G='git -C {root} commit -am x'; eval \"$G\"",
        f"G='git -C {root} commit -am x'; bash -lc \"$G\"",
    ]
    for cmd in forms:
        assert pt._git_command_is_mutating(cmd) is True, f"indirection not mutating: {cmd}"
        invs = pt._iter_git_invocations(cmd)
        assert any(i.get("sub") == "commit" and root in list(i.get("dash_c") or []) for i in invs), cmd

    assert pt._git_command_is_mutating("$GIT_SWARM_UNSET") is True
    assert pt._git_has_unverified_sub("$GIT_SWARM_UNSET") is True

    runtime = _runtime_completed_commands(root)
    for cmd in runtime:
        assert pt._git_command_is_mutating(cmd) is True, f"runtime argv not mutating: {cmd}"
        assert pt._git_has_unverified_sub(cmd) is True, f"runtime argv verified: {cmd}"

    inert = [
        f"G='git -C {root} status'; $G",
        f"G='git -C {root} log -1'; $G",
        f"G='git'; $G --version",
        f"printf 'git -C {root} status\\n' | sh -",
        "printf 'hello\\n' | xargs -I % sh -c 'echo %'",
        'eval "git status"',
    ]
    for cmd in inert:
        assert pt._git_command_is_mutating(cmd) is False, f"read-only classified mutating: {cmd}"
        assert pt._git_has_unverified_sub(cmd) is False, f"read-only unverified: {cmd}"
