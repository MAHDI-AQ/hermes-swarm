"""v25 OS hardening — OS-07 (cmd/PowerShell verb escapes) and OS-01 (junctioned worktree root).

OS-07: cmd.exe built-ins and their PowerShell aliases (``rd``, ``ren``, ``move``, ``copy``, ``md``,
``attrib``, ``ri``, ``mi``, ``sc``, ``xcopy``, ``robocopy``, ``icacls``, ``takeown``, ``mklink``)
must be classified exactly like the POSIX spelling of the same intent, without false-positiving on
arguments or on read-only controls.

OS-01: a lane worktree whose root is itself a junction/symlink (redirected profile, ``D:`` mapped
to ``C:``, ``mklink /J`` checkout) must resolve as *inside* its own lane, while a junction that
escapes the worktree keeps blocking.

Fixtures are real throwaway repos, real ``git worktree`` lanes and real NTFS junctions; no LLM
calls.
"""

from __future__ import annotations

import os
import pathlib
import subprocess

import pytest

from _kit import load

bus = load("bus")
guard = load("intent_guard")
init = load("__init__")
loop_driver = load("loop_driver")
tools = load("tools")

ON_WINDOWS = os.name == "nt"


# ── helpers ──────────────────────────────────────────────────────────────────

def _git(cwd: pathlib.Path | str, *args: str) -> subprocess.CompletedProcess[str]:
    cmd = ["git"]
    if ON_WINDOWS:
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
    assert _git(path, "add", ".").returncode == 0
    assert _git(path, "commit", "-m", "init").returncode == 0
    return _git(path, "rev-parse", "HEAD").stdout.strip()


def _mklink_junction(link: pathlib.Path, target: pathlib.Path) -> None:
    """Create a real NTFS junction (skips the test on non-Windows hosts)."""
    assert ON_WINDOWS, "NTFS junctions are a Windows fixture"
    proc = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert link.exists()


def _lane(conn, scope: str, repo: pathlib.Path, bus_root: pathlib.Path, base_sha: str, lane: str,
          session: str, worktree_path: str | None = None, allowed: list[str] | None = None):
    wt = loop_driver.provision_worker_worktree(repo, bus_root, scope, lane, base_sha)
    assert wt["ok"] is True, wt
    wt_path = worktree_path or wt["worktree_path"]
    allowed_paths = allowed or ["src/**"]
    step_id = bus.step_create(
        conn,
        scope,
        lane,
        role_profile="coder",
        lane_key=lane,
        work_packet={
            "allowed_paths": allowed_paths,
            "project_root": str(repo),
            "worktree_path": wt_path,
            "branch_name": wt["branch_name"],
            "base_sha": base_sha,
        },
    )
    bus.roster_upsert(
        conn,
        scope,
        session,
        role_name=lane,
        role_profile="coder",
        state="active",
        worktree_path=wt_path,
        allowed_paths=allowed_paths,
    )
    conn.execute(
        "UPDATE steps SET status='active', child_session=? WHERE scope_id=? AND step_id=?",
        (session, scope, step_id),
    )
    conn.commit()
    return step_id, pathlib.Path(wt["worktree_path"]), pathlib.Path(wt_path)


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


def _gate(cmd: str, workdir: str | None, session: str):
    args: dict[str, object] = {"command": cmd}
    if workdir:
        args["workdir"] = workdir
    return init._on_pre_tool_call(tool_name="terminal", args=args, session_id=session)


def _blocked(res) -> bool:
    return isinstance(res, dict) and res.get("action") == "block"


# ── OS-07: classifier matrix (POSIX / cmd / PowerShell, plus read-only controls) ──

_MUTATING_SPELLINGS = [
    ("rm -f src/a.py", "del /f /q src/a.py", "ri src/a.py"),
    ("rmdir /s /q src", "rd /s /q src", "Remove-Item -Recurse src"),
    ("mv src/a.py src/b.py", "move src/a.py src/b.py", "mi src/a.py src/b.py"),
    ("cp src/a.py src/b.py", "copy src/a.py src/b.py", "ci src/a.py src/b.py"),
    ("mkdir newdir", "md newdir", "ni -ItemType Directory newdir"),
    ("chmod +x src/a.py", "attrib +r src/a.py", "attrib -s -h src/a.py"),
    ("sed -i s/a/b/ src/a.py", "icacls src /grant u:f", "Set-Content src/a.py -Value 1"),
    ("truncate -s 0 src/a.py", "xcopy src dst /e /y", "sc src/a.py -Value 1"),
    ("touch src/a.py", "robocopy src dst /mir", "Out-File src/a.txt"),
    ("dd if=/dev/zero of=src/a.py", "mklink /J link src", "ren src/a.py src/b.py"),
    ("rm -rf src", "takeown /f src /r", "Add-Content src/a.py -Value 1"),
]

_READ_ONLY_SPELLINGS = [
    "ls -la src",
    "cat src/a.py",
    "type src\\a.py",
    "dir src",
    "Get-Content src/a.py",
    "grep -rn move src",
    "git log --grep copy -5",
    "git status --short",
    "git diff --stat",
    "echo copy",
    "attrib src/a.py",          # attrib with no +/-flag only lists attributes
    "attrib",
    "sc.exe query Spooler",     # service-controller query is a read
    "sc query Spooler",
    "Get-Alias ri",
    "where copy",
    "which move",
    "find src -name move",
    "rg --files-with-matches move src",
    "python -c 'print(1)'",
    "node -e 'console.log(1)'",
    "powershell -c 'Get-ChildItem src'",
    "cmd /c dir src",
]


@pytest.mark.parametrize("posix,cmd,ps", _MUTATING_SPELLINGS)
def test_os07_classifier_matches_all_three_dialects(posix, cmd, ps):
    for spelling in (posix, cmd, ps):
        assert guard._is_mutating_terminal_text(spelling) is True, f"not classified mutating: {spelling}"


@pytest.mark.parametrize("spelling", _READ_ONLY_SPELLINGS)
def test_os07_read_only_controls_stay_read_only(spelling):
    assert guard._is_mutating_terminal_text(spelling) is False, f"false-positive mutating: {spelling}"


@pytest.mark.parametrize(
    "spelling",
    [
        "grep -rn move src",
        "rg 'copy' src",
        "git log --grep copy",
        "echo 'rd /s /q src'",
        "printf '%s' move",
        "python - <<'PY'\nprint('copy a b')\nPY",
    ],
)
def test_os07_verbs_in_argument_position_do_not_mutate(spelling):
    assert guard._is_mutating_terminal_text(spelling) is False


def test_os07_verbs_after_control_operators_and_paths_are_classified():
    for spelling in (
        "cd src && rd /s /q sub",
        "ls; copy a b",
        "C:/Windows/System32/attrib.exe +r a",
        "cmd /c rd /s /q sub",
        "sudo move a b",
        "rd.exe /s /q a",
        "bash -c 'rm -rf src'",
        "powershell -c 'Remove-Item src'",
        "pwsh -Command \"mi a b\"",
    ):
        assert guard._is_mutating_terminal_text(spelling) is True, f"not classified mutating: {spelling}"


# ── OS-07: real pre_tool_call gate for a worktree-clamped coder ─────────────────

def test_os07_real_gate_blocks_cmd_and_ps_escapes_from_a_lane(env):
    base, conn, _db = env
    repo = base / "repo-os07"
    base_sha = _init_repo(repo)
    scope = "sw-os07"
    bus.scope_open(
        conn,
        root_swarm_id=scope,
        owner_session="owner_os07",
        vision_anchor="cmd/powershell verb escapes",
        loop_spec={"project_root": str(repo), "base_sha": base_sha},
    )
    _step, wt, _wtp = _lane(conn, scope, repo, base / "bus", base_sha, "lane-os07", "cs_os07")

    outside = repo / "src"
    # Every dialect of delete/move/copy/mkdir/chmod against the project root must be refused, and
    # each command is run from inside the lane so only the target can be the reason for the block.
    escape_cases = [
        f"rd /s /q {outside}",
        f"move {outside / 'app.py'} {(repo / 'src' / 'moved.py')}",
        f"copy {outside / 'app.py'} {(repo / 'src' / 'copied.py')}",
        f"md {repo / 'made' }",
        f"attrib +r {(outside / 'app.py')}",
        f"ri {(outside / 'app.py')}",
        f"mi {(outside / 'app.py')} {(repo / 'src' / 'moved.py')}",
        f"sc {(outside / 'app.py')} -Value 1",
        f"ren {(outside / 'app.py')} {(repo / 'src' / 'renamed.py')}",
        f"xcopy {outside} {(repo / 'dst')} /e /y",
        f"robocopy {outside} {(repo / 'dst')} /mir",
        f"icacls {outside} /grant u:f",
        f"takeown /f {outside} /r",
        f"mklink /J {(repo / 'link')} {outside}",
        # POSIX spellings keep the same verdict.
        f"rm -rf {outside}",
        f"mv {outside / 'app.py'} {(repo / 'src' / 'moved.py')}",
    ]
    for cmd in escape_cases:
        res = _gate(cmd, str(wt), "cs_os07")
        assert _blocked(res), f"not blocked for a worktree-clamped coder: {cmd} -> {res}"

    # Read-only controls, and the POSIX/cmd/PS spellings of an in-lane mutation, stay allowed.
    for cmd in (
        "git status --short",
        "cat src/app.py",
        "type src\\app.py",
        "Get-Content src/app.py",
        "grep -rn move src",
        "attrib src/app.py",
        "sc.exe query Spooler",
    ):
        assert _gate(cmd, str(wt), "cs_os07") is None, f"false block: {cmd}"

    for cmd in (f"rm -f src/app.py", f"del /f /q src/app.py", f"ri src/app.py", f"rd /s /q src"):
        res = _gate(f"cd {wt} && {cmd}", str(wt), "cs_os07")
        assert res is None, f"in-lane mutation refused: {cmd} -> {res}"


# ── OS-01: junctioned worktree root (unit matrix) ──────────────────────────────

@pytest.mark.skipif(not ON_WINDOWS, reason="NTFS junction fixture")
def test_os01_junctioned_root_containment_matrix(tmp_path):
    real = tmp_path / "wt_real"
    (real / "src").mkdir(parents=True)
    (real / "docs").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    junction = tmp_path / "wt_junction"
    _mklink_junction(junction, real)
    escaping = real / "dist"
    _mklink_junction(escaping, outside)

    dirs = guard._realpath_variants(junction)
    inside_via_junction = str(junction / "src" / "a.py")
    inside_via_real = str(real / "src" / "a.py")

    assert guard._is_target_in_dirs(inside_via_junction, dirs, worktree_root=str(junction)) is True
    assert guard._is_target_in_dirs(inside_via_real, dirs, worktree_root=str(junction)) is True
    assert guard._is_target_in_dirs(inside_via_junction, [junction], worktree_root=str(junction)) is True
    assert guard._is_target_in_dirs("src/a.py", dirs, base_cwd=str(junction)) is True

    # Escapes still block: a junction that leaves the worktree, a plain outside path, `..` traversal.
    assert guard._is_target_in_dirs(str(real / "dist" / "evil.py"), dirs, worktree_root=str(junction)) is False
    assert guard._is_target_in_dirs(str(junction / "dist" / "evil.py"), dirs, worktree_root=str(junction)) is False
    assert guard._is_target_in_dirs(str(outside / "evil.py"), dirs, worktree_root=str(junction)) is False
    assert guard._is_target_in_dirs(str(junction / "src" / ".." / ".." / "evil.py"), dirs) is False

    # Structural rejections are unchanged by the reparse relaxation.
    assert guard._is_target_in_dirs(str(junction / "src" / "a.py:evil"), dirs, worktree_root=str(junction)) is False
    assert guard._is_target_in_dirs(str(junction / "src" / "*.py"), dirs, worktree_root=str(junction)) is False
    assert guard._is_target_in_dirs(str(junction / "src" / "a.py "), dirs, worktree_root=str(junction)) is False

    # The `.venv`/`node_modules` exemption inside a junctioned worktree keeps working.
    (real / ".venv" / "lib").mkdir(parents=True)
    assert guard._is_target_in_dirs(str(real / ".venv" / "lib" / "x.py"), dirs, worktree_root=str(junction)) is True


# ── OS-01: junctioned worktree root through the real gate ──────────────────────

@pytest.mark.skipif(not ON_WINDOWS, reason="NTFS junction fixture")
def test_os01_real_gate_allows_writes_through_a_junctioned_worktree_root(env):
    base, conn, _db = env
    repo = base / "repo-os01"
    base_sha = _init_repo(repo)
    scope = "sw-os01"
    bus.scope_open(
        conn,
        root_swarm_id=scope,
        owner_session="owner_os01",
        vision_anchor="junction containment",
        loop_spec={"project_root": str(repo), "base_sha": base_sha},
    )
    real_wt = loop_driver.provision_worker_worktree(repo, base / "bus", scope, "lane-j", base_sha)
    assert real_wt["ok"] is True, real_wt
    real_path = pathlib.Path(real_wt["worktree_path"])
    (real_path / "src").mkdir(parents=True, exist_ok=True)
    junction = base / "wt_junction"
    _mklink_junction(junction, real_path)

    _lane(
        conn, scope, repo, base / "bus", base_sha, "lane-j", "cs_os01",
        worktree_path=str(junction),
    )

    # Writes through the junction spelling of the assigned worktree are ordinary lane work.
    res = init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(junction / "src" / "a.py"), "content": "A = 1\n"},
        session_id="cs_os01",
    )
    assert res is None, f"junctioned worktree write refused: {res}"
    res = init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(real_path / "src" / "b.py"), "content": "B = 1\n"},
        session_id="cs_os01",
    )
    assert res is None, f"real-spelling worktree write refused: {res}"

    # A junction inside the worktree that points outside it is still an escape.
    outside = base / "outside"
    outside.mkdir()
    _mklink_junction(real_path / "dist", outside)
    res = init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(real_path / "dist" / "evil.py"), "content": "EVIL = 1\n"},
        session_id="cs_os01",
    )
    assert _blocked(res), f"junction escape not blocked: {res}"
    res = init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(junction / "dist" / "evil.py"), "content": "EVIL = 1\n"},
        session_id="cs_os01",
    )
    assert _blocked(res), f"junction escape (junction spelling) not blocked: {res}"

    # The project root stays out of reach.
    res = init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(repo / "src" / "app.py"), "content": "VALUE = 9\n"},
        session_id="cs_os01",
    )
    assert _blocked(res), f"project-root write not blocked: {res}"
