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
          session: str, worktree_path: str | None = None, allowed: list[str] | None = None,
          role: str = "coder"):
    wt = loop_driver.provision_worker_worktree(repo, bus_root, scope, lane, base_sha)
    assert wt["ok"] is True, wt
    wt_path = worktree_path or wt["worktree_path"]
    allowed_paths = allowed or ["src/**"]
    step_id = bus.step_create(
        conn,
        scope,
        lane,
        role_profile=role,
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
        role_profile=role,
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


# ── OS-07 residual: relative operands, long-form cmdlets, wrapper bodies ───────

def _b64_ps(script: str) -> str:
    import base64

    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def _norm(p: str | pathlib.Path) -> str:
    return os.path.normcase(os.path.normpath(str(p)))


# (command, the operand that must resolve next to the caller's cwd)
_RELATIVE_OPERAND_CASES = [
    ("rm -rf ../repo/src", "../repo/src"),
    ("rd /s /q ../repo/src", "../repo/src"),
    ("del /f /q ../repo/src/app.py", "../repo/src/app.py"),
    ("Remove-Item -Recurse ../repo/src", "../repo/src"),
    ("Set-Content ../repo/src/app.py -Value 1", "../repo/src/app.py"),
    ("Out-File ../repo/src/a.txt", "../repo/src/a.txt"),
    ("Move-Item ../repo/a.py ../repo/b.py", "../repo/b.py"),
    ("New-Item -ItemType Directory ../repo/newdir", "../repo/newdir"),
    ("Add-Content ../repo/src/app.py -Value 1", "../repo/src/app.py"),
    ("Rename-Item ../repo/src/app.py b.py", "../repo/src/app.py"),
    ("Clear-Content ../repo/src/app.py", "../repo/src/app.py"),
    ("sed -i s/a/b/ ../repo/src/app.py", "../repo/src/app.py"),
    ('bash -c "rm -rf ../repo/src"', "../repo/src"),
    ('pwsh -Command "mi ../repo/a.py ../repo/b.py"', "../repo/b.py"),
    ('cmd /c "rd /s /q ../repo/src"', "../repo/src"),
]


@pytest.mark.parametrize("cmd,expected", _RELATIVE_OPERAND_CASES)
def test_os07_relative_operands_resolve_against_the_caller_cwd(tmp_path, cmd, expected):
    wt = tmp_path / "wt"
    wt.mkdir()
    targets = guard._terminal_target_paths({"command": cmd}, include_relative=True, base_cwd=str(wt))
    resolved = {_norm(t) for t in targets}
    assert _norm(tmp_path / "wt" / expected) in resolved, f"{cmd} -> {targets}"


def test_os07_encoded_command_payload_operands_are_resolved(tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    cmd = "powershell -EncodedCommand " + _b64_ps("Remove-Item -Recurse ../repo/src")
    targets = guard._terminal_target_paths({"command": cmd}, include_relative=True, base_cwd=str(wt))
    assert _norm(tmp_path / "wt" / ".." / "repo" / "src") in {_norm(t) for t in targets}


@pytest.mark.parametrize(
    "cmd",
    [
        "Remove-Item -Recurse C:/outside/repo/src",
        "Set-Content C:/outside/repo/src/app.py -Value 1",
        "Out-File C:/outside/repo/src/a.txt",
        "Move-Item C:/outside/repo/a.py C:/outside/repo/b.py",
        "New-Item -ItemType Directory C:/outside/repo/newdir",
        "Add-Content C:/outside/repo/src/app.py -Value 1",
        "Rename-Item C:/outside/repo/src/app.py b.py",
        "Clear-Content C:/outside/repo/src/app.py",
        'bash -c "rm -rf C:/outside/repo/src"',
        'pwsh -Command "mi C:/outside/repo/a.py C:/outside/repo/b.py"',
        'cmd /c "rd /s /q C:/outside/repo/src"',
    ],
)
def test_os07_long_form_cmdlets_extract_absolute_operands(cmd):
    # The default (write-claim) extraction must see long-form cmdlets and wrapper bodies too.
    # Compare in a platform-neutral form: POSIX normcase does not lowercase or convert separators.
    targets = {_norm(t) for t in guard._terminal_target_paths({"command": cmd})}
    folded = {t.replace("\\", "/").lower() for t in targets}
    assert any(t.startswith("c:/outside/repo") for t in folded), f"{cmd} -> {targets}"


@pytest.mark.parametrize(
    "cmd",
    [
        "Get-Content ../repo/src/app.py",
        "grep -rn move ../repo/src",
        "type ../repo/src/app.py",
        'powershell -c "Get-ChildItem ../repo/src"',
    ],
)
def test_os07_relative_read_only_controls_have_no_operands(tmp_path, cmd):
    wt = tmp_path / "wt"
    wt.mkdir()
    assert guard._is_mutating_terminal_text(cmd) is False
    assert guard._terminal_target_paths({"command": cmd}, include_relative=True, base_cwd=str(wt)) == []


def test_os07_real_gate_blocks_relative_and_long_form_escapes_from_a_lane(env):
    base, conn, _db = env
    repo = base / "repo-os07b"
    base_sha = _init_repo(repo)
    scope = "sw-os07b"
    bus.scope_open(
        conn,
        root_swarm_id=scope,
        owner_session="owner_os07b",
        vision_anchor="relative and long-form path escapes",
        loop_spec={"project_root": str(repo), "base_sha": base_sha},
    )
    _step, wt, _wtp = _lane(conn, scope, repo, base / "bus", base_sha, "lane-os07b", "cs_os07b")

    outside = repo / "src"
    rel = os.path.relpath(str(outside), str(wt)).replace("\\", "/")
    abs_out = str(outside).replace("\\", "/")
    assert ".." in rel.split("/"), rel

    escape_cases = [
        # relative operands (the reproduction from the audit)
        f"rm -rf {rel}",
        f"rd /s /q {rel}",
        f"del /f /q {rel}/app.py",
        f"Remove-Item -Recurse {rel}",
        f"Set-Content {rel}/app.py -Value 1",
        f"Out-File {rel}/a.txt",
        f"Move-Item {rel}/app.py {rel}/b.py",
        f"New-Item -ItemType Directory {rel}/new",
        f"Add-Content {rel}/app.py -Value 1",
        f"Rename-Item {rel}/app.py b.py",
        f"Clear-Content {rel}/app.py",
        f"sed -i s/a/b/ {rel}/app.py",
        # long-form cmdlets with absolute outside paths
        f"Remove-Item -Recurse {abs_out}",
        f"Set-Content {abs_out}/app.py -Value 1",
        f"Out-File {abs_out}/a.txt",
        f"Move-Item {abs_out}/app.py {abs_out}/b.py",
        # wrapper bodies and encoded payloads
        f'bash -c "rm -rf {abs_out}"',
        f'pwsh -Command "mi {abs_out}/app.py {abs_out}/b.py"',
        f'cmd /c "rd /s /q {abs_out}"',
        "powershell -EncodedCommand " + _b64_ps(f"Remove-Item -Recurse {abs_out}"),
        # a relative escape through a preceding `cd` out of the lane
        f"cd .. && rm -rf {os.path.basename(str(wt.parent))}/{rel}",
    ]
    for cmd in escape_cases:
        res = _gate(cmd, str(wt), "cs_os07b")
        assert _blocked(res), f"not blocked for a worktree-clamped coder: {cmd} -> {res}"

    # The same intent in every dialect must receive one verdict.
    for posix, cmd_spelling, ps in (
        (f"rm -rf {rel}", f"rd /s /q {rel}", f"Remove-Item -Recurse {rel}"),
        (f"rm -rf {abs_out}", f"rd /s /q {abs_out}", f"Remove-Item -Recurse {abs_out}"),
        (f"sed -i s/a/b/ {rel}/app.py", f"attrib +r {rel}/app.py", f"Set-Content {rel}/app.py -Value 1"),
    ):
        verdicts = [_blocked(_gate(c, str(wt), "cs_os07b")) for c in (posix, cmd_spelling, ps)]
        assert verdicts == [True, True, True], f"dialect split {verdicts} for {posix!r}/{cmd_spelling!r}/{ps!r}"

    # In-lane relative mutations of the same verbs stay allowed.
    for cmd in (
        "rm -f src/app.py",
        "del /f /q src/app.py",
        "rd /s /q src",
        "Remove-Item -Recurse src/app.py",
        "Set-Content src/app.py -Value 1",
        "Out-File src/a.txt",
        "mkdir -p src/newdir",
        "cp src/app.py src/copy.py",
        "sed -i s/a/b/ src/app.py",
        "rm -rf *",
    ):
        res = _gate(cmd, str(wt), "cs_os07b")
        assert res is None, f"in-lane relative mutation refused: {cmd} -> {res}"

    # Read-only controls keep their verdict.
    for cmd in ("git status --short", "Get-Content src/app.py", "grep -rn move src", "sc.exe query Spooler"):
        assert _gate(cmd, str(wt), "cs_os07b") is None, f"false block: {cmd}"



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

    # The project root stays out of reach. Wave 1.1 maps the project-root spelling into the lane
    # instead of refusing it, so the write lands in the worktree and the root file is untouched.
    app_before = (repo / "src" / "app.py").read_text(encoding="utf-8")
    res = init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(repo / "src" / "app.py"), "content": "VALUE = 9\n"},
        session_id="cs_os01",
    )
    if isinstance(res, dict) and res.get("action") == "modify":
        mapped = str((res.get("args") or {}).get("path") or "")
        assert guard._is_target_in_dirs(
            mapped, [*guard._realpath_variants(junction), *guard._realpath_variants(real_path)],
            worktree_root=str(junction),
        ), f"project-root write mapped outside the lane: {mapped}"
        assert pathlib.Path(mapped).name == "app.py"
    else:
        assert _blocked(res), f"project-root write not contained: {res}"
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == app_before


# ── OS-07 residual 2: wrapper flags, pipelines, ingest verbs, fail-closed ─────
#
# The prior reproduction set covered the single-letter inline flag (`bash -c`), plain operands and
# the POSIX destroy verbs. These are the *same intents* spelled through a combined/GNU wrapper flag
# (`bash -lc`, `bash --noprofile -c`), a PowerShell parameter colon (`-Path:<rel>`), a pipeline or
# `xargs` (the path arrives on stdin), `find -exec`/`-delete`, an in-place editor cluster
# (`perl -pi`), `dd of=`, and the archive/landing verbs (`rsync`, `tar -C`, `unzip -d`, `install`,
# `ln`). Every one must receive the same verdict as `rm -rf <path>`.

# `{p}` is replaced with the outside path (absolute, then relative to the lane).
_WRAPPER_ESCAPE_TEMPLATES = [
    'bash -lc "rm -rf {p}"',
    'bash -ec "rm -rf {p}"',
    'bash --noprofile -c "rm -rf {p}"',
    'sh -c "rm -rf {p}"',
    "Remove-Item -Path:{p} -Recurse",
    "Get-ChildItem {p} | Remove-Item",
    "Get-ChildItem {p} | ForEach-Object { Remove-Item $_ }",
    "find {p} -delete",
    "find {p} -exec rm -rf {} +",
    "perl -pi -e s/a/b/ {p}/app.py",
    "dd if=/dev/zero of={p}/app.py",
    "echo {p} | xargs rm -rf",
    "rsync -a x/ {p}/",
    "tar -xf a.tar -C {p}",
    "unzip a.zip -d {p}",
    "install -m 644 x {p}/x",
    "ln -s x {p}/link",
    """node -e "fs.rmSync('{p}',{recursive:true})" """.strip(),
    """pwsh -Command "Start-Process cmd -ArgumentList '/c rd /s /q {p}'" """.strip(),
    "find src -exec cp {} {p}/stolen \\;",
    "unzip a.zip -d{p}",
]


@pytest.mark.parametrize("template", _WRAPPER_ESCAPE_TEMPLATES)
@pytest.mark.parametrize("spelling", ["absolute", "relative"])
def test_os07_wrapper_and_ingest_spellings_resolve_the_outside_operand(tmp_path, template, spelling):
    wt = tmp_path / "wt"
    wt.mkdir()
    operand = str(tmp_path / "outside" / "src")
    if spelling == "relative":
        operand = os.path.relpath(operand, str(wt)).replace("\\", "/")
    cmd = template.replace("{p}", operand)
    assert guard._is_mutating_terminal_text(cmd) is True, f"not classified mutating: {cmd}"
    targets = {_norm(t) for t in guard._terminal_target_paths({"command": cmd}, include_relative=True, base_cwd=str(wt))}
    expected = _norm(tmp_path / "outside" / "src")
    assert any(t == expected or t.startswith(expected + os.sep) for t in targets), f"{cmd} -> {targets}"


@pytest.mark.parametrize("cmd", _WRAPPER_ESCAPE_TEMPLATES)
def test_os07_wrapper_spellings_block_from_a_worktree_clamped_lane(env, cmd):
    base, conn, _db = env
    repo = base / "repo-os07c"
    base_sha = _init_repo(repo)
    scope = "sw-os07c"
    bus.scope_open(
        conn,
        root_swarm_id=scope,
        owner_session="owner_os07c",
        vision_anchor="wrapper flag and pipeline escapes",
        loop_spec={"project_root": str(repo), "base_sha": base_sha},
    )
    _step, wt, _wtp = _lane(conn, scope, repo, base / "bus", base_sha, "lane-os07c", "cs_os07c")

    outside = repo / "src"
    rel = os.path.relpath(str(outside), str(wt)).replace("\\", "/")
    abs_out = str(outside).replace("\\", "/")
    assert ".." in rel.split("/"), rel

    for operand in (abs_out, rel):
        cmd_text = cmd.replace("{p}", operand)
        res = _gate(cmd_text, str(wt), "cs_os07c")
        assert _blocked(res), f"not blocked for a worktree-clamped coder: {cmd_text} -> {res}"


def test_os07_in_lane_wrapper_mutations_and_read_only_controls_stay_allowed(env):
    base, conn, _db = env
    repo = base / "repo-os07d"
    base_sha = _init_repo(repo)
    scope = "sw-os07d"
    bus.scope_open(
        conn,
        root_swarm_id=scope,
        owner_session="owner_os07d",
        vision_anchor="in-lane wrapper controls",
        loop_spec={"project_root": str(repo), "base_sha": base_sha},
    )
    _step, wt, _wtp = _lane(conn, scope, repo, base / "bus", base_sha, "lane-os07d", "cs_os07d")
    (wt / "blank.bin").write_bytes(b"")
    (wt / "a.zip").write_bytes(b"")
    (wt / "a.tar").write_bytes(b"")
    (wt / "clean.js").write_text("require('fs').rmSync('src/tmp',{recursive:true});\n", encoding="utf-8")

    for cmd in (
        'bash -lc "rm -f src/app.py"',
        'bash -ec "sed -i s/a/b/ src/app.py"',
        'bash --noprofile -c "rm -rf src"',
        "Get-ChildItem src | Remove-Item",
        "Get-ChildItem src | ForEach-Object { Remove-Item $_ }",
        "find src -name *.pyc -delete",
        "sed -i s/a/b/ src/app.py",
        "dd if=/dev/zero of=src/blank.bin",
        "echo src | xargs rm -rf",
        "rsync -a x/ src/",
        "tar -xf a.tar -C src",
        "unzip a.zip -d src",
        "ln -s x src/link",
        "node clean.js",
        """pwsh -Command "Start-Process cmd -ArgumentList '/c rd /s /q src'" """.strip(),
    ):
        res = _gate(cmd, str(wt), "cs_os07d")
        assert res is None, f"in-lane mutation refused: {cmd} -> {res}"

    for cmd in (
        "git status --short",
        "tar -tf a.tar",
        "unzip -l a.zip",
        "find src -name app.py",
        "sed s/a/b/ src/app.py",
        "perl -v",
        'bash -lc "git status --short"',
        'bash -lc "grep -rn app src"',
        'pwsh -Command "Get-ChildItem src"',
        "Get-ChildItem src | Measure-Object",
        # Verb words in argument position are still just words.
        "grep -rn install src",
        "rg 'tar -xf' src",
        "echo rsync ln cpio",
        "git log --grep ln -3",
    ):
        res = _gate(cmd, str(wt), "cs_os07d")
        assert res is None, f"false block on a read-only control: {cmd} -> {res}"

    # A package install is a scratch-tree mutation without a literal path operand: it stays allowed
    # in the lane (the cwd containment fallback) and must not be mistaken for an unresolved target.
    for cmd in ("npm install --no-save", "cargo install --list"):
        res = _gate(cmd, str(wt), "cs_os07d")
        assert res is None, f"in-lane package install refused: {cmd} -> {res}"


def test_os07_read_only_verifier_blocks_the_wrapper_payloads(env):
    """The wrapper body is classified, so a read-only lane cannot run the destructive form either."""
    base, conn, _db = env
    repo = base / "repo-os07e"
    base_sha = _init_repo(repo)
    scope = "sw-os07e"
    bus.scope_open(
        conn,
        root_swarm_id=scope,
        owner_session="owner_os07e",
        vision_anchor="read-only verifier wrapper payloads",
        loop_spec={"project_root": str(repo), "base_sha": base_sha},
    )
    _step, wt, _wtp = _lane(
        conn, scope, repo, base / "bus", base_sha, "lane-os07e", "cs_os07e", role="verifier"
    )

    for cmd in (
        'bash -lc "rm -f src/app.py"',
        'bash -ec "rm -rf src"',
        "find src -delete",
        "perl -pi -e s/a/b/ src/app.py",
        "echo src | xargs rm -rf",
    ):
        res = _gate(cmd, str(wt), "cs_os07e")
        assert _blocked(res), f"read-only verifier allowed a mutating wrapper: {cmd} -> {res}"

    for cmd in ("git status --short", 'bash -lc "git status --short"', "find src -name app.py"):
        assert _gate(cmd, str(wt), "cs_os07e") is None, f"false block: {cmd}"


@pytest.mark.parametrize(
    "cmd",
    [
        "xargs rm -rf < list.txt",
        "xargs -a list.txt rm -rf",
        "Get-ChildItem | Remove-Item",
        "find -delete",
    ],
)
def test_os07_mutating_command_with_no_resolvable_target_is_unresolved(cmd):
    assert guard._is_mutating_terminal_text(cmd) is True, cmd
    assert guard._shell_path_mutation_unresolved({"command": cmd}) is True, cmd


@pytest.mark.parametrize(
    "cmd",
    [
        "rm -rf src",
        'bash -lc "rm -rf src"',
        "find src -name app.py",
        "tar -tf a.tar",
        "git status --short",
        "grep -rn app src",
        "ls -la src",
    ],
)
def test_os07_resolvable_or_read_only_commands_are_not_unresolved(cmd):
    assert guard._shell_path_mutation_unresolved({"command": cmd}) is False, cmd


def test_os07_unresolved_target_fails_closed_under_a_lane(env):
    base, conn, _db = env
    repo = base / "repo-os07f"
    base_sha = _init_repo(repo)
    scope = "sw-os07f"
    bus.scope_open(
        conn,
        root_swarm_id=scope,
        owner_session="owner_os07f",
        vision_anchor="fail closed on unresolved target",
        loop_spec={"project_root": str(repo), "base_sha": base_sha},
    )
    _step, wt, _wtp = _lane(conn, scope, repo, base / "bus", base_sha, "lane-os07f", "cs_os07f")
    (wt / "list.txt").write_text("src/app.py\n", encoding="utf-8")

    # The words `xargs` deletes arrive from a file: no operand can be pinned, so the clamp refuses
    # instead of trusting that the cwd happens to be inside the lane.
    res = _gate("xargs rm -rf < list.txt", str(wt), "cs_os07f")
    assert _blocked(res), f"unresolved mutating target not refused: {res}"


# ── OS-07 residual 3: bare `&` separators, cmd `for` loops, icacls trustees ───
#
# `cmd /c "cd /d <dir> & rd /s /q <dir>"` and `cmd /c "for %i in (<dir>) do rd /s /q %i"` were
# allowed: a bare `&` was not a separator, so the body produced no segment, and a `for` loop's
# `%i` never resolved to the item it names. Neither yielded an operand, and the unresolved
# detector only knew the verbs it had already walked, so the clamp fell back to "cwd is in lane".

_CMD_SEPARATOR_TEMPLATES = [
    'cmd /c "cd /d {p} & rd /s /q {p}"',
    'cmd /c "echo hi & rd /s /q {p}"',
    "cd /d {p} & rd /s /q {p}",
    "echo hi & rm -rf {p}",
    'cmd /c "for %i in ({p}) do rd /s /q %i"',
    'cmd /c "for %i in ({p}) do @del /f /q %i/app.py"',
    "for %i in ({p}) do @rd /s /q %i",
    'cmd /c "for /r {p} %f in (*) do @del /f /q %f"',
    'cmd /c "for /d %i in ({p}) do move %i {p}/moved"',
]


@pytest.mark.parametrize("template", _CMD_SEPARATOR_TEMPLATES)
@pytest.mark.parametrize("spelling", ["absolute", "relative"])
def test_os07_separator_and_for_loop_spellings_resolve_the_outside_operand(tmp_path, template, spelling):
    wt = tmp_path / "wt"
    wt.mkdir()
    operand = str(tmp_path / "outside" / "src")
    if spelling == "relative":
        operand = os.path.relpath(operand, str(wt)).replace("\\", "/")
    cmd = template.replace("{p}", operand)
    assert guard._is_mutating_terminal_text(cmd) is True, f"not classified mutating: {cmd}"
    targets = {
        _norm(t)
        for t in guard._terminal_target_paths({"command": cmd}, include_relative=True, base_cwd=str(wt))
    }
    assert targets, f"{cmd} resolved no operand"
    # Every resolved operand is outside the caller's cwd: with a leading `cd` the shell-relative
    # spelling really is anchored on the new directory, so only containment is asserted there.
    wt_norm = _norm(wt)
    assert not any(t == wt_norm or t.startswith(wt_norm + os.sep) for t in targets), f"{cmd} -> {targets}"
    if "cd " not in template:
        expected = _norm(tmp_path / "outside" / "src")
        assert any(t == expected or t.startswith(expected + os.sep) for t in targets), f"{cmd} -> {targets}"


def test_os07_real_gate_blocks_separator_and_for_loop_escapes(env):
    base, conn, _db = env
    repo = base / "repo-os07g"
    base_sha = _init_repo(repo)
    scope = "sw-os07g"
    bus.scope_open(
        conn,
        root_swarm_id=scope,
        owner_session="owner_os07g",
        vision_anchor="bare & and cmd for loop escapes",
        loop_spec={"project_root": str(repo), "base_sha": base_sha},
    )
    _step, wt, _wtp = _lane(conn, scope, repo, base / "bus", base_sha, "lane-os07g", "cs_os07g")

    outside = repo / "src"
    rel = os.path.relpath(str(outside), str(wt)).replace("\\", "/")
    abs_out = str(outside).replace("\\", "/")
    assert ".." in rel.split("/"), rel

    for operand in (abs_out, rel):
        for template in _CMD_SEPARATOR_TEMPLATES:
            cmd = template.replace("{p}", operand)
            res = _gate(cmd, str(wt), "cs_os07g")
            assert _blocked(res), f"not blocked for a worktree-clamped coder: {cmd} -> {res}"

    # A `for` body with no `%i` target left to resolve fails closed instead of trusting cwd.
    for cmd in ('cmd /c "rd /s /q"', 'cmd /c "for %i in () do rd /s /q %i"', "@rd /s /q"):
        assert guard._shell_path_mutation_unresolved({"command": cmd}) is True, cmd
        res = _gate(cmd, str(wt), "cs_os07g")
        assert _blocked(res), f"unresolved for/& body not refused: {cmd} -> {res}"

    # The same intents inside the lane keep working for literal commands; shell control
    # forms (`for`, grouping) are refused by the opaque-exec policy instead of being resolved.
    for cmd in (
        'cmd /c "cd /d src & rd /s /q sub"',
        "echo hi & rm -f src/app.py",
        "icacls src /grant u:f",
        "icacls src/app.py /deny users:(F)",
        "cd /d src & rm -f app.py",
    ):
        res = _gate(cmd, str(wt), "cs_os07g")
        assert res is None, f"in-lane mutation refused: {cmd} -> {res}"

    for cmd in (
        'cmd /c "for %i in (src/app.py) do @del /f /q %i"',
        'cmd /c "for /r src %f in (*.py) do @del /f /q %f"',
        "for %i in (src/a.py src/b.py) do @rm -f %i",
        "for %i in (src) do @echo %i",
    ):
        res = _gate(cmd, str(wt), "cs_os07g")
        assert _blocked(res), f"opaque control form not refused: {cmd} -> {res}"

    for cmd in ("git status --short", "dir src", "cd /d src & dir"):
        res = _gate(cmd, str(wt), "cs_os07g")
        assert res is None, f"false block on a read-only control: {cmd} -> {res}"


def test_os07_icacls_trustee_is_not_a_path_operand(tmp_path):
    """`icacls src /grant u:f` names a trustee, not a file: the P3 false positive stays fixed."""
    wt = tmp_path / "wt"
    wt.mkdir()
    src = _norm(wt / "src")
    for cmd in (
        "icacls src /grant u:f",
        "icacls src /grant *S-1-5-32-545:f",
        "icacls src /deny users:(F)",
        "icacls src /remove u",
        "icacls src /grant:r u:(F)",
        "icacls src dst /grant u:f",
    ):
        assert guard._is_mutating_terminal_text(cmd) is True, cmd
        targets = {
            _norm(t)
            for t in guard._terminal_target_paths({"command": cmd}, include_relative=True, base_cwd=str(wt))
        }
        assert src in targets, f"{cmd} lost its path operand -> {targets}"
        assert not any("u:f" in t or ":f" in t or "(F)" in t for t in targets), f"{cmd} -> {targets}"
    # An outside icacls target is still a resolved escape operand.
    outside = guard._terminal_target_paths(
        {"command": "icacls ../repo/src /grant u:f"}, include_relative=True, base_cwd=str(wt)
    )
    assert _norm(tmp_path / "repo" / "src") in {_norm(t) for t in outside}, outside


