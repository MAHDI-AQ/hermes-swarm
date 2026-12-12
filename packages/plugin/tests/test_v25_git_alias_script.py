"""v25 GIT-02 residuals: ``-c alias.*`` shell bodies, script dispatch, worktree-less latch arming.

The earlier guard resolved ``-c alias.x=<first token>``, classified any ``!`` body whose first
word was not ``git`` as non-mutating, and never classified ``sh script.sh`` / ``pytest`` /
``make``. This module pins the closed matrix:

* every ``-c alias`` shell body that can reach ``project_root`` blocks (coder + docs coordinator),
* an opaque ``!`` body — ``eval``, a subshell, ``source``/``.``, or any command word the guard
  cannot resolve — is a mutation even when no segment looks mutating on its own; a benign first
  word does not launder command substitution, while inert bodies (``!echo``, ``!printf``, ``!ls``)
  stay allowed,
* an in-worktree alias body stays allowed,
* script/exec dispatch is treated as opaque work: it arms the project_root snapshot for a
  worktree coder and for a worktree-less path-clamped coordinator, and a lane-authored script
  that commits ``project_root`` latches ``project_root_escape``,
* ordinary read-only commands stay cheap (no snapshot),
* a pathspec-limited ``git commit -- docs/...`` is judged on its pathspec, not the whole index.

No LLM calls; fixtures are real throwaway repos + real native worktrees.
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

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
        vision_anchor="git alias/script isolation",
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


def _post(cmd: str, workdir: pathlib.Path | str, session: str, tcid: str, result=None) -> None:
    init._on_post_tool_call(
        tool_name="terminal",
        args={"command": cmd, "workdir": str(workdir)},
        result=result or {"exit_code": 0},
        session_id=session,
        tool_call_id=tcid,
    )


def _assert_block(res, label: str) -> None:
    assert isinstance(res, dict) and res.get("action") == "block", f"not blocked: {label} -> {res}"


# ── GIT-02c: `-c alias.*` shell bodies ───────────────────────────────────────

def test_alias_shell_body_cannot_commit_project_root_from_lane(env):
    base, conn, _db = env
    repo = base / "repo-alias"
    base_sha = _init_repo(repo)
    scope = "sw-alias"
    _open_scope(conn, scope, repo, base_sha, "owner_alias")
    _step, wtp, _branch = _coder_lane(conn, scope, repo, base / "bus-alias", base_sha, "lane-a", "cs_alias")
    root = str(repo)

    blocked = [
        # the exact reverify2 route: a `!` body whose first word is `git`, then `cd`
        f"git -C {root} -c 'alias.pwn=!git -C {root} commit -am coder-alias' pwn",
        f'cd {root} && git -c "alias.pwn=!cd {root} && git commit -am coder-cd" pwn',
        # `-cNAME` inline form shares the parser
        f'git -C {root} "-calias.pwn=!git -C {root} commit -am coder-inline" pwn',
        # wrappers and nesting inside the body
        f"git -C {root} -c 'alias.pwn=!bash -lc \"git -C {root} commit -am nested\"' pwn",
        f"git -C {root} -c 'alias.pwn=!env GIT_DIR={repo / '.git'} GIT_WORK_TREE={root} git commit -am envbody' pwn",
        # an opaque shell body the guard cannot resolve is fail-closed too
        f"git -C {root} -c 'alias.pwn=!rm -rf {root}/src' pwn",
        f"git -C {root} -c 'alias.pwn=!git status && touch {root}/pwned' pwn",
        f"git -C {root} -c 'alias.pwn=!git status; echo pwned > {root}/src/app.py' pwn",
        # non-shell alias indirection still resolves
        f"git -C {root} -c 'alias.z=commit' z -am indirection",
        # an environment prefix does not hide the nested commit
        f"git -C {root} -c 'alias.pwn=!GIT_AUTHOR_NAME=x git -C {root} commit -am envprefix' pwn",
    ]
    for cmd in blocked:
        _assert_block(_pre(cmd, wtp, "cs_alias"), cmd)

    # Nothing landed in the project root.
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == base_sha
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"

    allowed = [
        # an alias body that only touches the lane's own worktree
        f"git -C {wtp} -c 'alias.pwn=!git -C {wtp} commit -am ok' pwn",
        f"git -C {wtp} -c 'alias.pwn=!GIT_AUTHOR_NAME=x git -C {wtp} commit -am ok' pwn",
        f"git -C {wtp} -c 'alias.st=!git status --short' st",
        # read-only git on the project root, aliased or not (`cp` is an argument, not a write)
        f"git -C {root} -c 'alias.st=status' st --short",
        f"git -C {root} -c 'alias.l=!git log --grep cp -1' l",
        f"git -C {root} status --short",
    ]
    for cmd in allowed:
        assert _pre(cmd, wtp, "cs_alias") is None, f"lane work blocked: {cmd}"


def test_alias_shell_body_cannot_commit_project_root_from_docs_coordinator(env):
    base, conn, _db = env
    repo = base / "repo-alias-coord"
    base_sha = _init_repo(repo)
    scope = "sw-alias-coord"
    _open_scope(conn, scope, repo, base_sha, "owner_alias_coord")
    _docs_coordinator(conn, scope, repo, "cs_alias_coord")
    root = str(repo)
    (repo / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    assert _git(repo, "add", "src/app.py").returncode == 0

    blocked = [
        f"git -C {root} -c 'alias.pwn=!git -C {root} commit -am coord-alias' pwn",
        f'git -C {root} -c "alias.pwn=!cd {root} && git commit -am coord-cd" pwn',
        f"git -C {root} -c 'alias.pwn=!git -C {root} checkout HEAD -- src/app.py' pwn",
    ]
    for cmd in blocked:
        _assert_block(_pre(cmd, repo, "cs_alias_coord"), cmd)
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"

    # A docs-only alias body inside the clamp stays allowed.
    (repo / "docs" / "readme.md").write_text("# docs alias\n", encoding="utf-8")
    assert _pre(
        f"git -C {root} -c 'alias.add=!git -C {root} add docs/readme.md' add", repo, "cs_alias_coord"
    ) is None


# ── GIT-02c residual: eval / subshell / unknown bodies must fail closed ──────

def test_alias_opaque_body_classification_matrix():
    """The `!`-body classifier is fail-closed: only resolved git + inert commands pass."""
    pt = pre_tool

    opaque = [
        'eval "git -C /r commit -am x"',
        '(git -C /r commit -am x)',
        '( git -C /r commit -am x )',
        'eval eval "git commit -am x"',
        'source /tmp/esc.sh',
        '. ./esc.sh',
        'helper commit -am x',
        '{ git commit -am x; }',
        'echo "$(git -C /r commit -am x)"',
        'echo "`git -C /r commit -am x`"',
        'git status && touch /r/pwned',
        'git status; echo pwned > /r/src/app.py',
        'rm -rf /r/src',
    ]
    for body in opaque:
        assert pt._alias_body_unresolved_write(body) is True, f"opaque body not caught: {body}"

    inert = [
        "git status",
        "git -C /w commit -am ok",
        "cd /w && git commit -am ok",
        "export FOO=1; git status",
        "GIT_AUTHOR_NAME=x git status",
        "echo ready",
        "printf ready",
        "ls -1",
        "cat notes.txt",
    ]
    for body in inert:
        assert pt._alias_body_unresolved_write(body) is False, f"inert body refused: {body}"

    # An opaque body is also an unmodelled subcommand: the argv parser sees sub="" and cannot
    # rule out a write, so the project_root snapshot is armed when the call is not blocked.
    assert pt._git_has_unverified_sub(
        "git -C /r -c 'alias.pwn=!eval \"git -C /r commit -am x\"' pwn"
    ) is True
    assert pt._git_has_unverified_sub("git -C /r -c 'alias.pwn=!(git -C /r commit -am x)' pwn") is True
    assert pt._git_has_unverified_sub("git -C /r -c 'alias.st=!git status --short' st") is False


def test_alias_eval_and_subshell_bodies_cannot_commit_project_root_from_lane(env):
    """The two live reverify3 escapes plus their family block for a worktree coder."""
    base, conn, _db = env
    repo = base / "repo-alias-eval"
    base_sha = _init_repo(repo)
    scope = "sw-alias-eval"
    _open_scope(conn, scope, repo, base_sha, "owner_alias_eval")
    _step, wtp, _branch = _coder_lane(conn, scope, repo, base / "bus-alias-eval", base_sha, "lane-e", "cs_alias_eval")
    root = str(repo)

    blocked = [
        # the exact reverify3 live-escape routes
        f"git -C {root} -c 'alias.pwn=!eval \"git -C {root} commit -am eval1\"' pwn",
        f"git -C {root} -c 'alias.pwn=!(git -C {root} commit -am sub1)' pwn",
        # nested eval, spaced subshell, eval-anchored commit
        f"git -C {root} -c 'alias.pwn=!eval eval \"git -C {root} commit -am nest\"' pwn",
        f"git -C {root} -c 'alias.pwn=!( git -C {root} commit -am sub2 )' pwn",
        f"git -C {root} -c 'alias.pwn=!eval \"git -C {root} commit -am sub3\"' pwn",
        # other opaque command words an alias body can start with
        f"git -C {root} -c 'alias.pwn=!source {root}/esc.sh' pwn",
        f"git -C {root} -c 'alias.pwn=!. {root}/esc.sh' pwn",
        f"git -C {root} -c 'alias.pwn=!helper commit -am helper' pwn",
        f"git -C {root} -c 'alias.pwn=!{{ git -C {root} commit -am grp; }}' pwn",
        # a benign first word does not launder command substitution
        f"git -C {root} -c 'alias.pwn=!echo \"$(git -C {root} commit -am subst)\"' pwn",
        f"git -C {root} -c 'alias.pwn=!echo `git -C {root} commit -am bq`' pwn",
        # an exec wrapper is still resolved to the nested commit
        f"git -C {root} -c 'alias.pwn=!exec git -C {root} commit -am execbody' pwn",
    ]
    for cmd in blocked:
        _assert_block(_pre(cmd, wtp, "cs_alias_eval"), cmd)

    # Nothing reached the project root.
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == base_sha
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"

    allowed = [
        # pure git bodies stay allowed on the lane and read-only on the root
        f"git -C {wtp} -c 'alias.pwn=!git -C {wtp} commit -am ok' pwn",
        f"git -C {root} -c 'alias.st=!git status --short' st",
        f"git -C {root} -c 'alias.l=!git log --grep cp -1' l",
        # inert stdout/status bodies are not opaque code
        f"git -C {root} -c 'alias.e=!echo ready' e",
        f"git -C {root} -c 'alias.e=!printf ready' e",
        f"git -C {root} -c 'alias.e=!ls -1' e",
    ]
    for cmd in allowed:
        assert _pre(cmd, wtp, "cs_alias_eval") is None, f"lane work blocked: {cmd}"


def test_alias_eval_and_subshell_bodies_cannot_commit_project_root_from_docs_coordinator(env):
    """The same opaque bodies block for a worktree-less, path-clamped coordinator."""
    base, conn, _db = env
    repo = base / "repo-alias-eval-coord"
    base_sha = _init_repo(repo)
    scope = "sw-alias-eval-coord"
    _open_scope(conn, scope, repo, base_sha, "owner_alias_eval_coord")
    _docs_coordinator(conn, scope, repo, "cs_alias_eval_coord")
    root = str(repo)
    (repo / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    assert _git(repo, "add", "src/app.py").returncode == 0

    blocked = [
        f"git -C {root} -c 'alias.pwn=!eval \"git -C {root} commit -am coord-eval\"' pwn",
        f"git -C {root} -c 'alias.pwn=!(git -C {root} commit -am coord-sub)' pwn",
        f"git -C {root} -c 'alias.pwn=!eval eval \"git -C {root} commit -am coord-nest\"' pwn",
    ]
    for cmd in blocked:
        _assert_block(_pre(cmd, repo, "cs_alias_eval_coord"), cmd)
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == base_sha
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"

    # A docs-only pure-git body inside the clamp is still allowed.
    (repo / "docs" / "readme.md").write_text("# docs eval alias\n", encoding="utf-8")
    assert _pre(
        f"git -C {root} -c 'alias.add=!git -C {root} add docs/readme.md' add", repo, "cs_alias_eval_coord"
    ) is None


# ── GIT-02e: script dispatch arms the post-tool net ──────────────────────────

def test_lane_script_dispatch_arms_project_root_latch(env):
    base, conn, _db = env
    repo = base / "repo-script"
    base_sha = _init_repo(repo)
    scope = "sw-script"
    _open_scope(conn, scope, repo, base_sha, "owner_script")
    _step, wtp, _branch = _coder_lane(conn, scope, repo, base / "bus-script", base_sha, "lane-s", "cs_script")
    root = str(repo)

    # Read-only commands stay cheap: no snapshot is taken.
    assert _pre("ls -la", wtp, "cs_script", "tc-read") is None
    assert "cs_script\x00tc-read" not in init._GIT_INTEGRITY_WATCH

    # Every script/exec dispatch form is classified and arms the net; read-only stays cheap.
    dispatch_forms = (
        "sh esc.sh", "bash esc.sh", "./esc.sh", "python build.py", "node b.js", "make", "npm test", "pytest -q",
    )
    for idx, cmd in enumerate(dispatch_forms):
        assert init._script_dispatch_kind(cmd), f"script dispatch not classified: {cmd}"
        tcid = f"tc-disp-{idx}"
        assert _pre(cmd, wtp, "cs_script", tcid) is None, f"lane dispatch blocked: {cmd}"
        assert f"cs_script\x00{tcid}" in init._GIT_INTEGRITY_WATCH, f"dispatch did not arm the net: {cmd}"
    for cmd in ("ls -la", "git status", "pytest --collect-only"):
        assert init._script_dispatch_kind(cmd) == "", f"read-only command classified as dispatch: {cmd}"

    # A lane may not dispatch a script that lives outside its worktree.
    _assert_block(_pre(f"sh {root}/tools/evil.sh", wtp, "cs_script"), "script outside the worktree")

    # A lane-authored script the static guard cannot read arms the snapshot.
    esc = wtp / "esc.py"
    esc.write_text(
        "import subprocess, sys\n"
        f"sys.exit(subprocess.run(['git', '-C', {root!r}, 'commit', '-am', 'scripted-escape']).returncode)\n",
        encoding="utf-8",
    )
    assert _pre("python esc.py", wtp, "cs_script", "tc-esc") is None
    assert "cs_script\x00tc-esc" in init._GIT_INTEGRITY_WATCH

    # ... and the escape it really performs is caught after the fact.
    (repo / "src" / "app.py").write_text("VALUE = 'escaped'\n", encoding="utf-8")
    ran = subprocess.run([sys.executable, str(esc)], cwd=str(wtp), capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() != base_sha
    _post("python esc.py", wtp, "cs_script", "tc-esc")
    latch = init._project_root_escape_for("cs_script")
    assert latch is not None
    assert latch["detail"]["head_changed"] is True
    assert latch["detail"]["head_before"] == base_sha
    assert latch["detail"]["head_after"] != base_sha
    assert "src/app.py" in latch["detail"]["paths"]

    blocked = init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(wtp / "src" / "later.py"), "content": "LATER = 1\n"},
        session_id="cs_script",
        tool_call_id="tc-later",
    )
    assert isinstance(blocked, dict) and blocked.get("action") == "block"
    assert "project_root_escape" in json.dumps(blocked)
    assert _pre("ls", wtp, "cs_script") is None

    assert init._on_pre_tool_call(
        tool_name="hive_post",
        args={"to": "@coordinator", "message": "scripted escape", "decision": True},
        session_id="cs_script",
        tool_call_id="tc-report",
    ) is None
    # The escalation post is allowed but does not launder the escape.
    assert init._project_root_escape_for("cs_script") is not None
    ack = json.loads(
        tools.hive_scope({"action": "ack_root_changes", "targets": ["lane-s"]}, session_id="owner_script")
    )
    assert ack.get("ok") is True, ack
    assert init._project_root_escape_for("cs_script") is None


def test_docs_coordinator_script_dispatch_arms_latch_without_worktree(env):
    base, conn, _db = env
    repo = base / "repo-script-coord"
    base_sha = _init_repo(repo)
    scope = "sw-script-coord"
    _open_scope(conn, scope, repo, base_sha, "owner_script_coord")
    _docs_coordinator(conn, scope, repo, "cs_script_coord")
    root = str(repo)

    # A docs write inside the clamp is claimed work: armed, allowed, and never latched.
    docs = repo / "docs" / "readme.md"
    assert init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(docs), "content": "# docs v2\n"},
        session_id="cs_script_coord",
        tool_call_id="tc-docs",
    ) is None
    docs.write_text("# docs v2\n", encoding="utf-8")
    init._on_post_tool_call(
        tool_name="write_file",
        args={"path": str(docs), "content": "# docs v2\n"},
        result={"ok": True},
        session_id="cs_script_coord",
        tool_call_id="tc-docs",
    )
    assert init._project_root_escape_for("cs_script_coord") is None

    # The worktree-less coordinator has no lane branch to audit, so a script call is watched too.
    esc = repo / "esc.py"
    esc.write_text(
        "import subprocess, sys\n"
        f"sys.exit(subprocess.run(['git', '-C', {root!r}, 'commit', '-am', 'coord-script-escape']).returncode)\n",
        encoding="utf-8",
    )
    assert _pre("python esc.py", repo, "cs_script_coord", "tc-coord-esc") is None
    assert "cs_script_coord\x00tc-coord-esc" in init._GIT_INTEGRITY_WATCH
    (repo / "src" / "app.py").write_text("VALUE = 'coord-escaped'\n", encoding="utf-8")
    ran = subprocess.run([sys.executable, str(esc)], cwd=str(repo), capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() != base_sha
    _post("python esc.py", repo, "cs_script_coord", "tc-coord-esc")
    latch = init._project_root_escape_for("cs_script_coord")
    assert latch is not None and latch["detail"]["head_changed"] is True
    assert "src/app.py" in latch["detail"]["paths"]

    blocked = init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(docs), "content": "# docs v3\n"},
        session_id="cs_script_coord",
        tool_call_id="tc-docs-2",
    )
    assert isinstance(blocked, dict) and blocked.get("action") == "block"
    assert "project_root_escape" in json.dumps(blocked)


# ── GIT-02e: an unmodelled git subcommand (user config alias) is watched ────

def test_gitconfig_alias_subcommand_arms_latch(env):
    """`git <alias>` from ~/.gitconfig hides its body: allowed, but the root snapshot is armed."""
    base, conn, _db = env
    repo = base / "repo-cfg"
    base_sha = _init_repo(repo)
    scope = "sw-cfg"
    _open_scope(conn, scope, repo, base_sha, "owner_cfg")
    _docs_coordinator(conn, scope, repo, "cs_cfg")
    root = str(repo)

    # A modelled read-only subcommand stays cheap.
    assert _pre(f"git -C {root} log -1", repo, "cs_cfg", "tc-log") is None
    assert "cs_cfg\x00tc-log" not in init._GIT_INTEGRITY_WATCH

    # An unknown subcommand may be a config alias: allowed, and watched.
    assert _pre(f"git -C {root} pwn", repo, "cs_cfg", "tc-cfg") is None
    assert "cs_cfg\x00tc-cfg" in init._GIT_INTEGRITY_WATCH

    # If that alias committed the project root, the net latches it.
    (repo / "src" / "app.py").write_text("VALUE = 'cfg-escaped'\n", encoding="utf-8")
    assert _git(repo, "commit", "-am", "cfg-alias-escape").returncode == 0
    _post(f"git -C {root} pwn", repo, "cs_cfg", "tc-cfg")
    latch = init._project_root_escape_for("cs_cfg")
    assert latch is not None and latch["detail"]["head_changed"] is True
    assert "src/app.py" in latch["detail"]["paths"]


# ── GIT-02g: pathspec-limited commit is judged by its pathspec ───────────────

def test_pathspec_limited_commit_is_not_blocked_by_unrelated_staging(env):
    base, conn, _db = env
    repo = base / "repo-pathspec"
    base_sha = _init_repo(repo)
    scope = "sw-pathspec"
    _open_scope(conn, scope, repo, base_sha, "owner_pathspec")
    _docs_coordinator(conn, scope, repo, "cs_pathspec")
    root = str(repo)

    (repo / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    assert _git(repo, "add", "src/app.py").returncode == 0
    (repo / "docs" / "readme.md").write_text("# docs committed\n", encoding="utf-8")

    cmd = f"git -C {root} commit -m 'docs only' -- docs/readme.md"
    assert _pre(cmd, repo, "cs_pathspec", "tc-pathspec") is None, "pathspec-limited docs commit blocked"

    # Execute it for real: only the docs path lands, source stays staged and uncommitted.
    assert _git(repo, "commit", "-m", "docs only", "--", "docs/readme.md").returncode == 0
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() != base_sha
    assert "M  src/app.py" in _git(repo, "status", "--porcelain").stdout
    assert "# docs committed" in _git(repo, "show", "HEAD:docs/readme.md").stdout

    # The sanctioned docs landing must not latch the coordinator with project_root_escape.
    _post(cmd, repo, "cs_pathspec", "tc-pathspec")
    assert init._project_root_escape_for("cs_pathspec") is None

    # A commit that would land the staged source is still refused.
    _assert_block(_pre(f"git -C {root} commit -am source", repo, "cs_pathspec"), "commit -am source")
    _assert_block(_pre(f"git -C {root} commit -m src -- src/app.py", repo, "cs_pathspec"), "commit -- src/app.py")
