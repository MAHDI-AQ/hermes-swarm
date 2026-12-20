"""v27 Wave 2B — ground-truth verification, commit truth and satisfiable contracts.

Covers the three Wave 2B findings end to end:

* **VER-03 (anti-gaming evidence):** ``--version`` / ``--help`` / ``--collect-only`` /
  ``--dry-run`` probes and trivial inline prints never become evidence, and ``gate_eval``
  only accepts a writer step's undeclared evidence when a recognized test/build/typecheck/
  lint runner (or a passing auto-oracle artifact) actually ran.
* **PROJ-08 (commit truth):** a worktree commit failure or timeout is never swallowed —
  ``hive_submit(done)`` returns a typed ``_fail`` with exact remediation and the step is not
  recorded done; ``_stage_and_commit_worktree`` catches git status/add/diff timeouts and
  refuses oversized files / strips oversized notebook outputs.
* **MOD-10 (satisfiable contracts):** ``required_fields: ["verdict_data"]`` (and
  ``["structured_output"]``) validate, because the container key survives flattening.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest
from _kit import load

bus = load("bus")
tools = load("tools")
loop_driver = load("loop_driver")
wg = load("_runner.worktrees_git")
init = load("__init__")

PLUGIN_DIR = Path(__file__).resolve().parents[1]


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    conn = bus.connect(db)
    yield tmp_path, db, conn
    bus.close_pooled(db)


class _FakeCtx:
    def __init__(self, config: dict | None = None):
        self.config = config or {}
        self.tools: list[dict] = []
        self.hooks: dict[str, object] = {}
        self.commands: dict[str, dict] = {}
        self.skills: dict[str, object] = {}
        self.prompt_sections: dict[str, object] = {}
        self.delegation_providers: list[object] = []
        self.unload_callbacks: list[object] = []
        self.injected: list[tuple[str, str]] = []
        self.dispatched: list[tuple[str, dict]] = []

    def register_tool(self, *, name, toolset, schema, handler):
        self.tools.append({"name": name, "toolset": toolset, "schema": schema, "handler": handler})

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = {"fn": fn, **kwargs}

    def register_skill(self, name, path):
        self.skills[name] = path

    def register_system_prompt_section(self, name, fn, **kwargs):
        self.prompt_sections[name] = fn

    def register_delegation_provider(self, provider):
        self.delegation_providers.append(provider)

    def on_unload(self, fn):
        self.unload_callbacks.append(fn)

    def inject_message(self, content, *, session_key=""):
        self.injected.append((session_key, content))
        return True

    def dispatch_tool(self, name, args=None, *, session_id=""):
        self.dispatched.append((name, dict(args or {})))
        return json.dumps({"ok": True, "subagent_id": "sub_v27b"})


@pytest.fixture
def tool_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    loop_driver.reset_runtime_for_start()
    ctx = _FakeCtx({"claims_enforce": "refuse", "max_members": 8})
    init.register(ctx)
    tools.set_ctx(ctx)
    conn = bus.connect(db)
    yield tmp_path, db, conn, ctx
    loop_driver.shutdown_runtime()
    loop_driver.reset_runtime_for_start()
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    bus.close_pooled(db)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False)


def _init_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    assert _git(repo, "init", "-q").returncode == 0
    assert _git(repo, "config", "user.email", "test@example.com").returncode == 0
    assert _git(repo, "config", "user.name", "Test User").returncode == 0
    (repo / ".gitignore").write_text("dist/\ncoverage/\n", encoding="utf-8")
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    assert _git(repo, "add", ".gitignore", "app.py").returncode == 0
    assert _git(repo, "commit", "-q", "-m", "init").returncode == 0
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


# --------------------------------------------------------------------------- #
# VER-03 — anti-gaming command classification
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "cmd",
    [
        "pytest --collect-only",
        "pytest -q --collect-only",
        "pytest --co -q",
        "pytest --dry-run",
        "pytest -q --version",
        "python -V",
        "python --version",
        "python --help",
        "node -v",
        "git --version",
        "ls -la",
        "git status",
        "git diff --stat",
        "echo done",
        'python -c "print(1)"',
        'python3 -c "print(\'ok\')"',
        "node -e \"console.log('ok')\"",
        'python -c "print(1); print(2)"',
    ],
)
def test_ver03_probes_are_never_evidence(cmd: str) -> None:
    assert bus.is_non_evidence_cmd(cmd) is True, cmd
    assert bus.is_verification_evidence_cmd(cmd) is False, cmd


@pytest.mark.parametrize(
    "cmd",
    [
        "pytest -q",
        "pytest -q packages/plugin/tests",
        "python -m pytest -q",
        "python -m unittest discover -p 'test_*.py'",
        "npm test",
        "npm run build",
        "node --test",
        "cargo test",
        "go test ./...",
        "tsc --noEmit",
        "npx jest",
        "cd packages/plugin && pytest -q",
        "set -o pipefail; pytest -q | tail -n 5",
        'python -c "assert 2 >= 1"',
    ],
)
def test_ver03_recognized_runners_are_evidence(cmd: str) -> None:
    assert bus.is_non_evidence_cmd(cmd) is False, cmd
    assert bus.is_verification_runner_cmd(cmd) is True, cmd
    assert bus.is_verification_evidence_cmd(cmd) is True, cmd


def test_ver03_non_runner_commands_are_not_verification_evidence() -> None:
    # Real executions that prove nothing about the tree: recorded, but never "verified".
    for cmd in ("git commit -m wip", "npm ci"):
        assert bus.is_verification_runner_cmd(cmd) is False, cmd


def test_ver03_post_tool_delegates_to_the_bus_classifier() -> None:
    for cmd in ("pytest --collect-only", "python -V", 'node -e "console.log(1)"', "ls -la"):
        assert init._is_non_evidence_shell_cmd(cmd) is True, cmd
    for cmd in ("pytest -q", "npm test", "cd pkg && pytest -q"):
        assert init._is_non_evidence_shell_cmd(cmd) is False, cmd


@pytest.mark.parametrize("cmd", ["pytest --collect-only", "python -V", "ls -la", 'python -c "print(1)"'])
def test_ver03_hook_never_records_probe_evidence(env, cmd: str) -> None:
    _root, _db, conn = env
    scope = "sw_v27b_hook"
    bus.scope_open(conn, root_swarm_id=scope, owner_session="coord", tier="B", vision_anchor="VER-03", scope_id=scope)
    bus.roster_upsert(conn, scope, "coder_h", role_name="coder-h", role_profile="coder", parent_session="coord")
    st = bus.step_create(conn, scope, name="lane", role_profile="coder")
    bus.step_claim_cas(conn, scope, "coder_h", role_name="coder-h")

    init._TERMINAL_OUTPUTS.clear()
    init._on_transform_terminal_output(command=cmd, output="ok", returncode=0, tool_call_id="tc_probe")
    init._on_post_tool_call(
        tool_name="terminal",
        args={"command": cmd},
        result='{"output": "ok"}',
        session_id="coder_h",
        tool_call_id="tc_probe",
        status="ok",
    )
    rows = conn.execute(
        "SELECT COUNT(*) FROM artifacts WHERE scope_id=? AND step_id=? AND type='evidence'", (scope, st)
    ).fetchone()[0]
    assert rows == 0, f"probe {cmd!r} was recorded as evidence"
    assert bus.gate_eval(conn, scope, st)["evidence_ok"] is True  # nothing claimed, nothing proven


def test_ver03_gate_rejects_probe_evidence_and_accepts_a_runner(env) -> None:
    _root, _db, conn = env
    scope = "sw_v27b_gate"
    bus.scope_open(conn, root_swarm_id=scope, owner_session="coord", tier="B", vision_anchor="gate", scope_id=scope)
    bus.roster_upsert(conn, scope, "coder_g", role_name="coder-g", role_profile="coder", parent_session="coord")
    st = bus.step_create(conn, scope, name="lane", role_profile="coder")  # no evidence_cmd declared
    bus.step_claim_cas(conn, scope, "coder_g", role_name="coder-g")
    bus.step_submit(conn, scope, st, "coder_g", "done", summary="done", files_changed=["app.py"])

    # A forged probe row (recorded before VER-03, or by a direct bus caller) is not proof.
    bus.evidence_record(conn, scope, st, 1, "coder_g", "pytest --collect-only", 0, git_tree_sha="")
    gate = bus.gate_eval(conn, scope, st)
    assert gate["runner_evidence_required"] is True
    assert gate["evidence_ok"] is False
    assert "recognized test/build/typecheck/lint runner" in gate["reason"]

    # A recognized runner against the same tree satisfies the gate.
    bus.evidence_record(conn, scope, st, 1, "coder_g", "pytest -q", 0, git_tree_sha="")
    gate_ok = bus.gate_eval(conn, scope, st)
    assert gate_ok["evidence_ok"] is True, gate_ok


def test_ver03_passing_oracle_artifact_satisfies_the_runner_requirement(env) -> None:
    _root, _db, conn = env
    scope = "sw_v27b_oracle"
    bus.scope_open(conn, root_swarm_id=scope, owner_session="coord", tier="B", vision_anchor="oracle", scope_id=scope)
    bus.roster_upsert(conn, scope, "coder_o", role_name="coder-o", role_profile="coder", parent_session="coord")
    st = bus.step_create(conn, scope, name="lane", role_profile="coder")
    bus.step_claim_cas(conn, scope, "coder_o", role_name="coder-o")
    bus.step_submit(conn, scope, st, "coder_o", "done", summary="done", files_changed=["index.html"])

    # Exactly what ``_oracles/glue.py`` records for a built-in oracle run.
    bus.artifact_add(
        conn,
        scope,
        "oracle",
        "evidence:oracle-builtin",
        type_value="evidence",
        body="$ oracle:builtin\nexit=0",
        meta={
            "command": "oracle:builtin",
            "returncode": 0,
            "valid": True,
            "auto_run": True,
            "oracle_type": "builtin",
        },
        step_id=st,
        attempt=1,
        git_tree_sha="",
    )
    gate = bus.gate_eval(conn, scope, st)
    assert gate["runner_evidence_required"] is True
    assert gate["evidence_ok"] is True, gate


# --------------------------------------------------------------------------- #
# MOD-10 — satisfiable verdict_data / structured_output contracts
# --------------------------------------------------------------------------- #


def test_mod10_container_keys_satisfy_required_fields() -> None:
    verdict_args = {"verdict_data": json.dumps({"runs": 4, "summary": "green"})}
    assert tools._validate_contract_requirements(verdict_args, {"required_fields": ["verdict_data"]}) == []
    assert tools._validate_contract_requirements(verdict_args, {"required_fields": ["runs"]}) == []

    structured_args = {"structured_output": json.dumps({"report": "ok", "checks": ["a"]})}
    assert tools._validate_contract_requirements(structured_args, {"required_fields": ["structured_output"]}) == []
    assert tools._validate_contract_requirements(structured_args, {"required_fields": ["report"]}) == []

    # contract_schema.required gets the same treatment.
    schema = {"required": ["verdict_data", "runs"]}
    assert tools._validate_contract_requirements(verdict_args, {"contract_schema": json.dumps(schema)}) == []


def test_mod10_missing_container_still_fails() -> None:
    errs = tools._validate_contract_requirements({}, {"required_fields": ["verdict_data"]})
    assert errs and "verdict_data" in errs[0]


# --------------------------------------------------------------------------- #
# PROJ-08 — worktree commit failures are never swallowed
# --------------------------------------------------------------------------- #


def _submit_scope(conn, tmp_path: Path, *, scope: str = "sw_v27b_commit") -> int:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    bus.scope_open(
        conn,
        root_swarm_id=scope,
        owner_session="prim_commit",
        tier="B",
        vision_anchor="PROJ-08",
        scope_id=scope,
        loop_spec={"project_root": str(repo)},
    )
    bus.roster_upsert(conn, scope, "coder_c", role_name="coder-c", role_profile="coder", parent_session="prim_commit")
    st = bus.step_create(
        conn,
        scope,
        name="lane",
        role_profile="coder",
        work_packet={
            "objective": "commit lane work",
            "acceptance_cmd": "pytest -q",
            "worktree_path": str(tmp_path / "wt"),
            "branch_name": "swarm/lane-c",
            "base_sha": "0" * 40,
            "project_root": str(repo),
        },
    )
    bus.step_claim_cas(conn, scope, "coder_c", role_name="coder-c")
    bus.evidence_record(conn, scope, st, 1, "coder_c", "pytest -q", 0, git_tree_sha="")
    return st


def _submit(scope: str, st: int) -> dict:
    return json.loads(
        tools.hive_submit(
            {"scope_id": scope, "step_id": st, "status": "done", "summary": "lane ready"},
            session_id="coder_c",
        )
    )


@pytest.mark.parametrize(
    "result,expect_next",
    [
        ({"ok": False, "state": "commit_failed", "error": "pre-commit hook rejected: secret detected"}, "git -C"),
        ({"ok": False, "state": "repo_lock_stale", "error": "repo lock held"}, "index.lock"),
        ({"ok": False, "state": "error", "error": "git merge failed"}, "git -C"),
    ],
)
def test_proj08_commit_failure_fails_submit_typed(tool_env, result, expect_next, tmp_path) -> None:
    _tmp, _db, conn, _ctx = tool_env
    scope = "sw_v27b_commit"
    st = _submit_scope(conn, tmp_path)

    with mock.patch.object(loop_driver, "enqueue_and_rebase_worktree", return_value=result):
        payload = _submit(scope, st)

    assert payload["ok"] is False, payload
    assert payload["error_code"] == "worktree_commit_failed", payload
    assert expect_next in payload["next"], payload
    assert payload["hint"], payload
    # The step is NOT recorded done: the commit is attempted before step_submit.
    assert bus.step_get(conn, scope, st)["status"] not in ("done", "waiting"), bus.step_get(conn, scope, st)


def test_proj08_commit_timeout_fails_submit_typed(tool_env, tmp_path) -> None:
    _tmp, _db, conn, _ctx = tool_env
    scope = "sw_v27b_commit"
    st = _submit_scope(conn, tmp_path)

    def _boom(*_a: object, **_kw: object) -> dict:
        raise subprocess.TimeoutExpired("git", 20)

    with mock.patch.object(loop_driver, "enqueue_and_rebase_worktree", side_effect=_boom):
        payload = _submit(scope, st)

    assert payload["ok"] is False, payload
    assert payload["error_code"] == "worktree_commit_failed", payload
    assert "timed out" in payload["error"].lower(), payload
    assert "timed out" in payload["next"].lower(), payload
    assert bus.step_get(conn, scope, st)["status"] not in ("done", "waiting")


def test_proj08_successful_commit_still_returns_ok(tool_env, tmp_path) -> None:
    _tmp, _db, conn, _ctx = tool_env
    scope = "sw_v27b_commit"
    st = _submit_scope(conn, tmp_path)

    merged = {"ok": True, "state": "merged", "queue_id": 7, "integrate_branch": f"swarm/{scope}/integrate"}
    with mock.patch.object(loop_driver, "enqueue_and_rebase_worktree", return_value=merged):
        payload = _submit(scope, st)

    assert payload["ok"] is True, payload
    assert payload["merge_queue"]["state"] == "merged"
    assert bus.step_get(conn, scope, st)["status"] in ("done", "waiting")


# --------------------------------------------------------------------------- #
# PROJ-08 — staging guards (timeouts, oversized files, notebooks)
# --------------------------------------------------------------------------- #


def test_proj08_git_status_timeout_is_a_checked_failure(tmp_path, monkeypatch) -> None:
    repo = tmp_path / "repo-timeout"
    _init_repo(repo)
    (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")

    def _timeout(*_a: object, **_kw: object) -> subprocess.CompletedProcess:
        raise subprocess.TimeoutExpired("git", 20)

    monkeypatch.setattr(wg, "_run_git", _timeout)
    ok, info, committed = wg._stage_and_commit_worktree(str(repo), "v27: timeout")
    assert ok is False and committed is False
    assert "timed out" in info.lower()
    assert _git(repo, "status", "--porcelain").stdout.strip() != ""  # work is untouched, not lost


def test_proj08_git_diff_timeout_is_a_checked_failure(tmp_path, monkeypatch) -> None:
    repo = tmp_path / "repo-diff-timeout"
    _init_repo(repo)
    (repo / "app.py").write_text("VALUE = 3\n", encoding="utf-8")

    def _fake(cwd, args, **_kw):
        sub = args[0]
        if sub == "status":
            return subprocess.CompletedProcess(["git"], 0, b" M app.py\x00", b"")
        if sub == "add":
            return subprocess.CompletedProcess(["git"], 0, b"", b"")
        if sub == "diff":
            raise subprocess.TimeoutExpired("git", 30)
        raise AssertionError(f"unexpected git call: {args}")

    monkeypatch.setattr(wg, "_run_git", _fake)
    ok, info, committed = wg._stage_and_commit_worktree(str(repo), "v27: diff timeout")
    assert ok is False and committed is False
    assert "diff --cached timed out" in info


def test_proj08_refuses_single_oversized_file(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(wg, "MAX_SINGLE_FILE_COMMIT_BYTES", 1024 * 1024)
    repo = tmp_path / "repo-big"
    _init_repo(repo)
    big = repo / "dataset.bin"
    with open(big, "wb") as fh:
        fh.truncate(wg.MAX_SINGLE_FILE_COMMIT_BYTES + 1024)

    ok, info, committed = wg._stage_and_commit_worktree(str(repo), "v27: big file")
    assert ok is False and committed is False
    assert "oversized" in info and "dataset.bin" in info
    assert "hive_artifact" in info and ".gitignore" in info
    assert _git(repo, "log", "--oneline").stdout.strip().count("\n") == 0  # no new commit


def test_proj08_strips_oversized_notebook_outputs_before_commit(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(wg, "NOTEBOOK_OUTPUT_STRIP_BYTES", 512 * 1024)
    repo = tmp_path / "repo-nb"
    _init_repo(repo)
    blob = "A" * (1536 * 1024)  # ~1.5 MiB base64 image output
    nb = {
        "cells": [
            {"cell_type": "markdown", "metadata": {}, "source": ["# report\n"]},
            {
                "cell_type": "code",
                "execution_count": 3,
                "metadata": {},
                "source": ["print('hi')\n"],
                "outputs": [
                    {"output_type": "stream", "name": "stdout", "text": [blob]},
                    {"output_type": "display_data", "data": {"image/png": blob}, "metadata": {}},
                ],
            },
        ],
        "metadata": {},
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    note_path = repo / "analysis.ipynb"
    note_path.write_text(json.dumps(nb), encoding="utf-8")
    assert note_path.stat().st_size > wg.NOTEBOOK_OUTPUT_STRIP_BYTES

    ok, info, committed = wg._stage_and_commit_worktree(str(repo), "v27: notebook")
    assert ok is True and committed is True, info
    after = json.loads(note_path.read_text(encoding="utf-8"))
    assert after["cells"][1]["outputs"] == []
    assert after["cells"][1]["execution_count"] is None
    assert after["cells"][1]["source"] == ["print('hi')\n"]  # the code the worker wrote survives
    assert note_path.stat().st_size < wg.NOTEBOOK_OUTPUT_STRIP_BYTES
