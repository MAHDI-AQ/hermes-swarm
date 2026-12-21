"""v0.31 Phase A correctness regressions:
- V1: @spec_test_author scratch allowed_paths writes allowed; repo source writes blocked.
- V2: Read-only judge report scratch redirection reachable; repo source writes/patches hard-blocked.
- V3: verdict_data passed into verdict_record on PASS and FAIL (obligation_falsification_gate fires on PASS).
- V5: step_submit never commits steps.status='done' when VER-03 / evidence_not_verification fails.
- V6: submit.py hashes lane worktree_path and validates evidence BEFORE _land_worktree_commit.
- V7: sycophancy_guard covers all can_judge roles, drops dead evidence_runs, rejects bare LLM filler strings,
      routes all_targets[1:] through verdict_record, and checks stale_owner_res AFTER _run_immediate.
- outer_loop._has_verifier_for selects depends_on_json; _scope_is_primary_direct respects needs_coordinator=True.
- child_turn dead `and False` tautology removed.
- sync_baton._is_tier1_scope checks loop_spec['admission']['tier'] before scopes.tier='B'.
- scope_lifecycle.resume_paused_scope unpauses paused steps, invokes rebase_drifted_worktrees, notifies sync_baton.
- Windows os.kill(..., 0) regression across all 6 PID liveness modules (normal + exception paths).
"""

from __future__ import annotations

import ctypes
import inspect
import json
import os
import pathlib
import subprocess
from types import SimpleNamespace

import pytest

from _gitkit import FILES_DOCS, git as _git, init_repo as _init_repo_kit
from _kit import load

bus = load("bus")
tools = load("tools")
init = load("__init__")
rs = load("runtime_state")
pre_tool = load("_hooks.pre_tool")
submit_mod = load("_tools.submit")
lifecycle = load("_tools.scope_lifecycle")
outer_loop = load("_runner.outer_loop")
child_turn = load("_runner.child_turn")
sync_baton = load("_runner.sync_baton")
lineage_mod = load("_bus.lineage")
pool_mod = load("_bus.pool")
members_liveness_mod = load("_board.members_liveness")
worktrees_git_mod = load("_runner.worktrees_git")
sidecar_mod = load("_hub.sidecar")
proc_tree_mod = load("_runner.proc_tree")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    db = bus.db_path()
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", db)
    conn = bus.connect(db)
    pre_tool.reset_seat_budgets_for_tests()
    sync_baton.reset_for_tests()
    bus.reset_finops_state_for_tests()
    yield SimpleNamespace(tmp=tmp_path, home=home, db=db, conn=conn)
    pre_tool.reset_seat_budgets_for_tests()
    sync_baton.reset_for_tests()
    bus.reset_finops_state_for_tests()
    try:
        bus.close_lineage_writer()
        bus.close_pooled(db)
    except Exception:
        pass


def _open_scope(
    conn,
    sid: str,
    owner: str = "sess-owner",
    *,
    tier: str = "B",
    loop_spec: dict | None = None,
) -> str:
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session=owner,
        tier=tier,
        vision_anchor={"goal": "phase a verification"},
        loop_spec=loop_spec or {},
    )
    rs._session_coords_set(owner, sid, sid)
    return sid


def _bind_seat(
    conn,
    sid: str,
    session_id: str,
    *,
    role_name: str,
    role_profile: str,
    lane_key: str | None = None,
    packet: dict | None = None,
    worktree_path: str = "",
    status: str = "active",
    evidence_cmd: str = "",
    requires_verdict: int = 0,
) -> int:
    bus.roster_upsert(
        conn,
        sid,
        session_id,
        role_name=role_name,
        role_profile=role_profile,
        parent_session="sess-owner",
        state="active" if status == "active" else status,
        worktree_path=worktree_path,
    )
    step_id = int(
        bus.step_create(
            conn,
            sid,
            lane_key or role_name,
            role_profile=role_profile,
            lane_key=lane_key or role_name,
            work_packet=packet or {},
            evidence_cmd=evidence_cmd,
            requires_verdict=requires_verdict,
        )
    )
    conn.execute(
        "UPDATE steps SET child_session = ?, status = ? WHERE scope_id = ? AND step_id = ?",
        (session_id, status, sid, step_id),
    )
    conn.commit()
    rs._session_coords_set(session_id, sid, sid)
    rs._record_session_role_profile(session_id, role_profile)
    return step_id


def _submit(args: dict, *, session_id: str) -> dict:
    return json.loads(tools.hive_submit(args, session_id=session_id))


# ── V1: @spec_test_author scratch allowed_paths vs repo writes ───────────────


def test_v1_spec_test_author_allows_scratch_probe_and_blocks_repo_writes(env):
    repo = env.tmp / "repo-v1"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    scratch = pathlib.Path(bus.scratch_root_for_owner("sess-owner", "sw-v1")) / "spec_test_author"
    scratch.mkdir(parents=True, exist_ok=True)
    probe_path = str(scratch / "obligation_probe.py")

    sid = _open_scope(env.conn, "sw-v1", loop_spec={"project_root": str(repo)})
    _bind_seat(
        env.conn,
        sid,
        "sess-spec-v1",
        role_name="spec_test_author",
        role_profile="researcher",
        lane_key="spec_test_author",
        packet={
            "role": "spec_test_author",
            "spec_test_author": True,
            "max_tool_calls": 6,
            "scratch_dir": str(scratch),
            "workspace_root": str(scratch),
            "worktree_path": str(scratch),
            "cwd": str(scratch),
            "read_only": False,
            "allowed_paths": [str(scratch), str(scratch / "*"), probe_path],
            "project_root": str(repo),
            "project_source_read_only": True,
            "obligation_probe_path": probe_path,
        },
    )

    # Scratch probe write is permitted (no deadlock).
    ok_res = pre_tool._on_pre_tool_call(
        tool_name="write_file",
        args={"path": probe_path, "content": "assert True\n"},
        session_id="sess-spec-v1",
        tool_call_id="tc-v1-probe",
    )
    assert ok_res is None, ok_res

    # Repo source writes and patches stay hard-blocked.
    blk_repo = pre_tool._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(repo / "src" / "app.py"), "content": "VALUE = 2\n"},
        session_id="sess-spec-v1",
        tool_call_id="tc-v1-repo",
    )
    assert isinstance(blk_repo, dict) and blk_repo.get("action") == "block", blk_repo
    assert "spec_test_author" in str(blk_repo.get("message") or "")

    blk_patch = pre_tool._on_pre_tool_call(
        tool_name="patch",
        args={"path": str(repo / "src" / "app.py"), "old_string": "1", "new_string": "2"},
        session_id="sess-spec-v1",
        tool_call_id="tc-v1-patch",
    )
    assert isinstance(blk_patch, dict) and blk_patch.get("action") == "block", blk_patch

    # Traversal out of scratch is hard-blocked.
    blk_escape = pre_tool._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(scratch / ".." / "escape.py"), "content": "x = 1\n"},
        session_id="sess-spec-v1",
        tool_call_id="tc-v1-esc",
    )
    assert isinstance(blk_escape, dict) and blk_escape.get("action") == "block", blk_escape


# ── V2: Judge report scratch routing vs repo source hard-block ───────────────


def test_v2_judge_report_routes_to_scratch_while_source_writes_stay_blocked(env):
    repo = env.tmp / "repo-v2"
    _init_repo_kit(repo, files=FILES_DOCS, gitignore=None)
    scratch = pathlib.Path(bus.scratch_root_for_owner("sess-owner", "sw-v2")) / "qa"
    scratch.mkdir(parents=True, exist_ok=True)

    sid = _open_scope(env.conn, "sw-v2", loop_spec={"project_root": str(repo)})
    step_id = _bind_seat(
        env.conn,
        sid,
        "sess-ver-v2",
        role_name="verifier-1",
        role_profile="verifier",
        lane_key="qa",
        packet={"scratch_dir": str(scratch), "project_root": str(repo)},
    )

    # Whole-file report write into project_root reaches :4318-4444 scratch routing & CAS registration.
    report_body = "# QA Report\n\nAll checks passed.\n"
    routed = pre_tool._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(repo / "reports" / "qa-report.md"), "content": report_body},
        session_id="sess-ver-v2",
        tool_call_id="tc-v2-report",
    )
    assert isinstance(routed, dict) and routed.get("action") == "modify", routed
    mapped_path = pathlib.Path(str((routed.get("args") or {}).get("path") or ""))
    assert mapped_path.resolve().is_relative_to(scratch.resolve()), mapped_path
    assert not (repo / "reports" / "qa-report.md").exists()
    art = bus.artifact_get(env.conn, sid, "reports/qa-report.md", step_id=step_id)
    assert art is not None and str(art.get("uri") or "").startswith("swarm-blob://")

    # Source file writes, patches, and manifest overwrites remain hard-blocked.
    for tool_name, target in (
        ("write_file", str(repo / "src" / "app.py")),
        ("patch", str(repo / "src" / "app.py")),
        ("edit_file", str(repo / "reports" / "qa-report.md")),
        ("delete_file", str(repo / "reports" / "qa-report.md")),
        ("write_file", str(repo / "package.json")),
    ):
        blk = pre_tool._on_pre_tool_call(
            tool_name=tool_name,
            args={"path": target, "content": "mutated"},
            session_id="sess-ver-v2",
            tool_call_id=f"tc-v2-blk-{tool_name}-{pathlib.Path(target).name}",
        )
        assert isinstance(blk, dict) and blk.get("action") == "block", (tool_name, target, blk)


# ── V3: verdict_data passed on PASS & FAIL -> obligation_falsification_gate ──


def test_v3_verdict_data_enforces_obligation_falsification_gate_on_pass_and_formats_fail(env):
    sid = _open_scope(env.conn, "sw-v3")
    st_build = _bind_seat(
        env.conn, sid, "sess-coder-v3", role_name="coder-1", role_profile="coder", status="done"
    )
    _bind_seat(env.conn, sid, "sess-ver-v3", role_name="verifier-1", role_profile="verifier")

    # PASS with unresolved obligation finding must be rejected by obligation_falsification_gate.
    bad_pass = _submit(
        {
            "outcome": "pass",
            "target": str(st_build),
            "summary": "Looks okay except one finding",
            "evidence_refs": ["pytest -q"],
            "verdict_data": {
                "obligation_findings": [
                    {"obligation": "auth-check", "status": "fail", "falsifier": "401 not returned"}
                ]
            },
        },
        session_id="sess-ver-v3",
    )
    assert bad_pass["ok"] is False, bad_pass
    assert bad_pass.get("error_code") == "obligation_falsification_gate", bad_pass

    # PASS with failed_checks must also be rejected.
    bad_pass_checks = _submit(
        {
            "outcome": "pass",
            "target": str(st_build),
            "summary": "Almost green",
            "evidence_refs": ["pytest -q"],
            "verdict_data": {"failed_checks": ["test_auth_rejects_expired_token"]},
        },
        session_id="sess-ver-v3",
    )
    assert bad_pass_checks["ok"] is False, bad_pass_checks
    assert bad_pass_checks.get("error_code") == "obligation_falsification_gate", bad_pass_checks

    # FAIL carries structured verdict_data into retry_brief / artifact meta.
    fail_res = _submit(
        {
            "outcome": "fail",
            "target": str(st_build),
            "summary": "Auth token check failed",
            "evidence_refs": ["pytest -q"],
            "verdict_data": {
                "failed_checks": ["test_auth_rejects_expired_token"],
                "falsifier": "POST /token returned 200 for expired JWT",
            },
        },
        session_id="sess-ver-v3",
    )
    assert fail_res["ok"] is True, fail_res
    art_row = env.conn.execute(
        "SELECT body, meta_json FROM artifacts WHERE scope_id = ? AND step_id = ? AND type = 'verdict' ORDER BY id DESC LIMIT 1",
        (sid, st_build),
    ).fetchone()
    assert art_row is not None
    meta = json.loads(art_row["meta_json"])
    assert meta.get("failed_checks") == ["test_auth_rejects_expired_token"]
    assert "expired JWT" in str(meta.get("falsifier") or "")

    # Clean PASS with passing checks succeeds.
    env.conn.execute(
        "UPDATE steps SET status = 'done', attempt = 2 WHERE scope_id = ? AND step_id = ?",
        (sid, st_build),
    )
    env.conn.commit()
    ok_pass = _submit(
        {
            "outcome": "pass",
            "target": str(st_build),
            "summary": "All obligations verified",
            "evidence_refs": ["pytest -q"],
            "verdict_data": {"checks": [{"name": "test_auth", "status": "pass", "ok": True}]},
        },
        session_id="sess-ver-v3",
    )
    assert ok_pass["ok"] is True, ok_pass


# ── V5: step_submit never commits status='done' on VER-03 failure ────────────


def test_v5_ver03_evidence_not_verification_never_commits_step_done(env):
    repo = env.tmp / "repo-v5"
    _init_repo_kit(repo, files=FILES_DOCS, gitignore=None)
    sid = _open_scope(env.conn, "sw-v5", loop_spec={"project_root": str(repo)})
    st_id = _bind_seat(
        env.conn,
        sid,
        "sess-coder-v5",
        role_name="coder-1",
        role_profile="coder",
        packet={"project_root": str(repo)},
    )
    tree_sha = bus.compute_git_tree_sha(str(repo))
    # Record ONLY a non-verification probe command (python --version, rc=0).
    bus.evidence_record(
        env.conn, sid, st_id, 1, "sess-coder-v5", "python --version", 0, git_tree_sha=tree_sha
    )

    # 1. Direct bus.step_submit(..., enforce_evidence_gate=True) fails closed without committing done.
    direct = bus.step_submit(
        env.conn,
        sid,
        st_id,
        "sess-coder-v5",
        status="done",
        summary="done with probe only",
        git_tree_sha=tree_sha,
        enforce_evidence_gate=True,
    )
    assert direct["ok"] is False and direct.get("error_code") == "evidence_not_verification", direct
    assert bus.step_get(env.conn, sid, st_id)["status"] == "active"
    delta_cnt = env.conn.execute(
        "SELECT COUNT(*) FROM artifacts WHERE scope_id = ? AND step_id = ? AND type = 'delta'",
        (sid, st_id),
    ).fetchone()[0]
    assert int(delta_cnt) == 0

    # 2. Through hive_submit(outcome='done', auto_verify=False): same fail-closed result, still active.
    res = _submit(
        {"outcome": "done", "summary": "probe-only finish", "auto_verify": False},
        session_id="sess-coder-v5",
    )
    assert res["ok"] is False and res.get("error_code") == "evidence_not_verification", res
    assert bus.step_get(env.conn, sid, st_id)["status"] == "active"
    delta_cnt2 = env.conn.execute(
        "SELECT COUNT(*) FROM artifacts WHERE scope_id = ? AND step_id = ? AND type = 'delta'",
        (sid, st_id),
    ).fetchone()[0]
    assert int(delta_cnt2) == 0


# ── V6: worktree_path hashing & evidence gate BEFORE _land_worktree_commit ───


def test_v6_submit_hashes_worktree_and_validates_before_landing_commit(env, monkeypatch):
    repo = env.tmp / "repo-v6"
    _init_repo_kit(repo, files=FILES_DOCS, gitignore=None)
    wt_dir = env.tmp / "wt-v6-lane"
    assert _git(repo, "worktree", "add", "-b", "swarm/sw-v6/coder-1", str(wt_dir)).returncode == 0

    # Edit file ONLY inside the worktree so repo SHA != worktree SHA.
    (wt_dir / "src" / "app.py").write_text("VALUE = 42\n", encoding="utf-8")
    repo_sha = bus.compute_git_tree_sha(str(repo))
    wt_sha = bus.compute_git_tree_sha(str(wt_dir))
    assert repo_sha and wt_sha and repo_sha != wt_sha

    sid = _open_scope(env.conn, "sw-v6", loop_spec={"project_root": str(repo)})
    st_id = _bind_seat(
        env.conn,
        sid,
        "sess-coder-v6",
        role_name="coder-1",
        role_profile="coder",
        worktree_path=str(wt_dir),
        packet={"project_root": str(repo), "worktree_path": str(wt_dir)},
    )

    events: list[str] = []
    orig_gate_eval = bus.gate_eval
    orig_land = submit_mod._land_worktree_commit

    def _spy_gate_eval(*a, **kw):
        events.append("gate_eval")
        return orig_gate_eval(*a, **kw)

    def _spy_land(*a, **kw):
        events.append("land_commit")
        return orig_land(*a, **kw)

    monkeypatch.setattr(bus, "gate_eval", _spy_gate_eval)
    monkeypatch.setattr(submit_mod, "_land_worktree_commit", _spy_land)

    # Case A: probe-only evidence on wt_sha -> VER-03 rejects BEFORE _land_worktree_commit runs.
    bus.evidence_record(
        env.conn, sid, st_id, 1, "sess-coder-v6", "python --version", 0, git_tree_sha=wt_sha
    )
    wt_head_before = _git(wt_dir, "rev-parse", "HEAD").stdout.strip()
    rej = _submit(
        {"outcome": "done", "summary": "probe only in wt", "auto_verify": False},
        session_id="sess-coder-v6",
    )
    assert rej["ok"] is False and rej.get("error_code") == "evidence_not_verification", rej
    assert "land_commit" not in events, f"_land_worktree_commit ran despite failing gate: {events}"
    assert _git(wt_dir, "rev-parse", "HEAD").stdout.strip() == wt_head_before
    assert bus.step_get(env.conn, sid, st_id)["status"] == "active"

    # Case B: recognized exit-0 runner evidence recorded on wt_sha -> gate_eval runs BEFORE land_commit.
    events.clear()
    bus.evidence_record(
        env.conn, sid, st_id, 1, "sess-coder-v6", "pytest -q", 0, git_tree_sha=wt_sha
    )
    ok = _submit(
        {"outcome": "done", "summary": "verified in worktree", "files": ["src/app.py"]},
        session_id="sess-coder-v6",
    )
    assert ok["ok"] is True, ok
    assert "gate_eval" in events and "land_commit" in events, events
    assert events.index("gate_eval") < events.index("land_commit"), events
    assert bus.step_get(env.conn, sid, st_id)["status"] == "done"

    # Clean up the git worktree before tmp_path teardown.
    _git(repo, "worktree", "remove", "--force", str(wt_dir))


# ── V7: sycophancy_guard, multi-target verdict_record, stale_owner_res ───────


@pytest.mark.parametrize("judge_role", ["security", "auditor", "verifier"])
def test_v7_sycophancy_guard_covers_all_judge_roles_and_rejects_bare_strings(env, judge_role):
    sid = _open_scope(env.conn, f"sw-v7-syc-{judge_role}")
    st_build = _bind_seat(
        env.conn, sid, f"sess-c-{judge_role}", role_name="coder-1", role_profile="coder", status="done"
    )
    _bind_seat(
        env.conn, sid, f"sess-j-{judge_role}", role_name=f"{judge_role}-1", role_profile=judge_role
    )

    # Confirm dead `evidence_runs` SQL table query is gone from submit.py.
    assert "evidence_runs" not in inspect.getsource(submit_mod)

    # Bare unverified LLM strings are rejected when no DB evidence/probe/bundle exists.
    for filler in ([], ["ok"], ["lgtm"], ["verified"], ["looks good"]):
        res = _submit(
            {
                "outcome": "pass",
                "target": str(st_build),
                "summary": "LGTM",
                "evidence_refs": filler,
            },
            session_id=f"sess-j-{judge_role}",
        )
        assert res["ok"] is False and res.get("error_code") == "sycophancy_guard", (judge_role, filler, res)

    # Substantive evidence ref passes sycophancy_guard.
    ok_res = _submit(
        {
            "outcome": "pass",
            "target": str(st_build),
            "summary": "Verified with pytest",
            "evidence_refs": ["pytest -q"],
        },
        session_id=f"sess-j-{judge_role}",
    )
    assert ok_res["ok"] is True, ok_res


def test_v7_multi_target_verdict_routes_secondary_targets_through_verdict_record(env):
    sid = _open_scope(env.conn, "sw-v7-multi")
    st_a = _bind_seat(env.conn, sid, "sess-coder-a", role_name="coder-a", role_profile="coder", status="done")
    # Secondary target authored by the judge session itself -> anti-self-judge MUST fire via verdict_record!
    st_b = _bind_seat(env.conn, sid, "sess-judge-m", role_name="coder-b", role_profile="coder", status="done")
    bus.roster_upsert(
        env.conn, sid, "sess-judge-m", role_name="verifier-m", role_profile="verifier", parent_session="sess-owner"
    )
    rs._session_coords_set("sess-judge-m", sid, sid)
    rs._record_session_role_profile("sess-judge-m", "verifier")

    res = _submit(
        {
            "outcome": "pass",
            "targets": [str(st_a), str(st_b)],
            "summary": "Coalesced pass",
            "evidence_refs": ["pytest -q"],
        },
        session_id="sess-judge-m",
    )
    assert res["ok"] is False, res
    # Atomically rolled back: neither target received a verdict artifact.
    v_cnt = env.conn.execute(
        "SELECT COUNT(*) FROM artifacts WHERE scope_id = ? AND type = 'verdict'",
        (sid,),
    ).fetchone()[0]
    assert int(v_cnt) == 0

    # Valid independent judge coalescing 2 distinct coder targets records both through verdict_record.
    st_c = _bind_seat(env.conn, sid, "sess-coder-c", role_name="coder-c", role_profile="coder", status="done")
    _bind_seat(env.conn, sid, "sess-judge-ok", role_name="verifier-ok", role_profile="verifier")
    ok_res = _submit(
        {
            "outcome": "pass",
            "targets": [str(st_a), str(st_c)],
            "summary": "Both lanes verified",
            "evidence_refs": ["pytest -q"],
        },
        session_id="sess-judge-ok",
    )
    assert ok_res["ok"] is True, ok_res
    arts = env.conn.execute(
        "SELECT step_id, meta_json FROM artifacts WHERE scope_id = ? AND type = 'verdict' ORDER BY step_id",
        (sid,),
    ).fetchall()
    assert [int(r["step_id"]) for r in arts] == sorted([st_a, st_c])
    for r in arts:
        meta = json.loads(r["meta_json"])
        assert meta.get("coalesced_targets") == [st_a, st_c]
        assert meta.get("verifies") is True


def test_v7_stale_owner_res_audited_after_fenced_submit_transaction(env, monkeypatch):
    sid = _open_scope(env.conn, "sw-v7-stale")
    st_id = _bind_seat(env.conn, sid, "sess-old-owner", role_name="coder-1", role_profile="coder")

    audited: list[tuple[str, int, str]] = []
    orig_audit = submit_mod._audit_stale_owner

    def _spy_audit(conn, scope_id, step_id, canon_caller, exc, **_kw):
        audited.append((scope_id, int(step_id), str(canon_caller)))
        return orig_audit(conn, scope_id, step_id, canon_caller, exc)

    # Simulate a race where ownership changes between the optimistic check and _fenced_step_submit.
    orig_assert = submit_mod._assert_owner_generation
    call_n = {"n": 0}

    def _racy_assert(*a, **kw):
        call_n["n"] += 1
        if call_n["n"] == 2:
            raise submit_mod._StaleOwner("reclaimed mid-submit", details={"current_owner": "sess-new-owner"})
        return orig_assert(*a, **kw)

    monkeypatch.setattr(submit_mod, "_audit_stale_owner", _spy_audit)
    monkeypatch.setattr(submit_mod, "_assert_owner_generation", _racy_assert)

    res = _submit({"outcome": "done", "summary": "late submit"}, session_id="sess-old-owner")
    assert res["ok"] is False and res.get("error_code") == "stale_owner", res
    assert audited == [(sid, st_id, "sess-old-owner")], f"stale_owner_res was not audited after tx: {audited}"


# ── outer_loop.py & child_turn.py fixes ──────────────────────────────────────


def test_outer_loop_has_verifier_for_selects_depends_on_json(env):
    sid = _open_scope(env.conn, "sw-ol-ver")
    st_builder = bus.step_create(env.conn, sid, "coder-1", role_profile="coder")
    st_other = bus.step_create(env.conn, sid, "coder-2", role_profile="coder")
    # Planner-created verifier with NO verify_of_step in work_packet_json, linked only via depends_on_json.
    bus.step_create(
        env.conn,
        sid,
        "verifier-1",
        role_profile="verifier",
        depends_on=[int(st_builder)],
        work_packet={"objective": "Verify coder-1"},
    )
    assert outer_loop._has_verifier_for(env.conn, sid, int(st_builder), 1) is True
    assert outer_loop._has_verifier_for(env.conn, sid, int(st_other), 1) is False


def test_outer_loop_scope_is_primary_direct_respects_promoted_coordinator():
    assert outer_loop._scope_is_primary_direct({"loop_spec_json": json.dumps({"needs_coordinator": False})}) is True
    assert outer_loop._scope_is_primary_direct({"loop_spec_json": json.dumps({"launch_mode": "primary_direct"})}) is True
    # Promoted scope: launch_mode stays primary_direct, needs_coordinator flipped to True -> MUST be False.
    assert (
        outer_loop._scope_is_primary_direct(
            {"loop_spec_json": json.dumps({"launch_mode": "primary_direct", "needs_coordinator": True})}
        )
        is False
    )
    assert outer_loop._scope_is_primary_direct({"loop_spec_json": json.dumps({"needs_coordinator": True})}) is False


def test_child_turn_dead_and_false_tautology_removed():
    src = inspect.getsource(child_turn)
    assert "allowed_paths_json\"), None) and False" not in src


# ── sync_baton._is_tier1_scope admission tier precedence ─────────────────────


def test_sync_baton_is_tier1_scope_checks_admission_tier_before_default_tier_b():
    # Tier-2 scope with default scopes.tier='B' and a flat topology must NOT be misclassified as Tier-1.
    sc_t2 = {
        "tier": "B",
        "loop_spec_json": json.dumps({"admission": {"tier": "tier_2"}, "topology": "builder-verifier"}),
    }
    assert sync_baton._is_tier1_scope(sc_t2, []) is False

    sc_t3 = {
        "tier": "B",
        "loop_spec_json": json.dumps({"admission": {"tier": "tier_3"}}),
    }
    assert sync_baton._is_tier1_scope(sc_t3, []) is False

    sc_t1 = {
        "tier": "C",
        "loop_spec_json": json.dumps({"admission": {"tier": "tier_1"}}),
    }
    assert sync_baton._is_tier1_scope(sc_t1, []) is True
    # Active coordinator overrides Tier-1 to False.
    assert sync_baton._is_tier1_scope(sc_t1, [{"role_profile": "coordinator", "state": "active"}]) is False


# ── scope_lifecycle.resume_paused_scope ──────────────────────────────────────


def test_scope_lifecycle_resume_paused_scope_unpauses_steps_rebases_and_notifies(env, monkeypatch):
    repo = env.tmp / "repo-resume"
    _init_repo_kit(repo, files=FILES_DOCS, gitignore=None)
    sid = _open_scope(env.conn, "sw-resume-a", loop_spec={"project_root": str(repo)})
    st_id = _bind_seat(env.conn, sid, "sess-coder-r", role_name="coder-1", role_profile="coder")

    # Scope-wide pause parks the step as status='paused'.
    p_res = bus.scope_pause(env.conn, sid, reason="cockpit pause", actor_session="sess-owner")
    assert p_res.get("ok") is True
    assert bus.step_get(env.conn, sid, st_id)["status"] == "paused"

    rebase_calls: list[str] = []
    notify_calls: list[tuple[str, str]] = []

    def _spy_rebase(conn, scope_id, **kw):
        rebase_calls.append(scope_id)
        return {"rebased": [], "skipped": []}

    def _spy_notify(scope_id="", *, reason=""):
        notify_calls.append((scope_id, reason))
        return 1

    monkeypatch.setattr(bus, "rebase_drifted_worktrees", _spy_rebase)
    monkeypatch.setattr(sync_baton, "notify_scope_state_changed", _spy_notify)

    res = lifecycle.resume_paused_scope(
        env.conn, sid, actor_session="sess-owner", reason="cockpit resume", wake_coordinator=False
    )
    assert res["ok"] is True and res["suspended"] is False, res
    # Step is unpaused (no longer 'paused') and recorded in resumed_steps.
    assert bus.step_get(env.conn, sid, st_id)["status"] != "paused"
    assert any(int(item.get("step_id") or 0) == st_id for item in (res.get("resumed_steps") or []))
    assert rebase_calls == [sid]
    assert any(s == sid for s, _ in notify_calls), notify_calls


# ── Windows os.kill(..., 0) regression across all 6 PID modules ──────────────


_PID_MODULES = [
    ("lineage", lineage_mod, "_pid_alive"),
    ("members_liveness", members_liveness_mod, "_pid_is_alive"),
    ("worktrees_git", worktrees_git_mod, "_pid_is_alive"),
    ("sidecar", sidecar_mod, "_pid_is_alive"),
    ("pool", pool_mod, "_pid_is_alive"),
    ("proc_tree", proc_tree_mod, "pid_alive"),
]


@pytest.mark.parametrize("label,mod,fn_name", _PID_MODULES, ids=[x[0] for x in _PID_MODULES])
def test_windows_pid_liveness_never_calls_os_kill(monkeypatch, label, mod, fn_name):
    fn = getattr(mod, fn_name)
    probe_pid = os.getpid() + 99999

    def _forbid_kill(*args, **kwargs):
        raise AssertionError(f"os.kill must NEVER be called on Windows ({label}.{fn_name}): {args!r}")

    monkeypatch.setattr(os, "name", "nt", raising=False)
    monkeypatch.setattr(os, "kill", _forbid_kill)
    if label == "proc_tree":
        # Exercise proc_tree's own Windows branch directly (not just delegating to bus._pid_is_alive).
        runner_state = load("_runner.state")

        monkeypatch.setattr(runner_state._bus, "_pid_is_alive", None, raising=False)
        monkeypatch.setattr(mod, "is_zombie", lambda _p: False)

    # 1. Normal path: OpenProcess returns a live handle with STILL_ACTIVE (259).
    class _FakeKernel32Alive:
        class _Fn:
            restype = None

            def __init__(self, impl):
                self._impl = impl

            def __call__(self, *a, **kw):
                return self._impl(*a, **kw)

        def __init__(self):
            self.OpenProcess = self._Fn(lambda access, inherit, pid: 0x1234)
            self.GetExitCodeProcess = self._Fn(self._get_exit)
            self.CloseHandle = self._Fn(lambda h: 1)

        @staticmethod
        def _get_exit(handle, out_ptr):
            out_ptr._obj.value = 259  # STILL_ACTIVE
            return 1

    _pu_mod = load("path_utils")
    monkeypatch.setattr(_pu_mod, "_WIN_KERNEL32", None, raising=False)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: _FakeKernel32Alive(), raising=False)
    assert fn(probe_pid) is True

    # 2. Normal path: OpenProcess returns 0 with ERROR_ACCESS_DENIED (5) => alive, no os.kill.
    class _FakeKernel32NoHandle:
        class _Fn:
            restype = None

            def __init__(self, impl):
                self._impl = impl

            def __call__(self, *a, **kw):
                return self._impl(*a, **kw)

        def __init__(self):
            self.OpenProcess = self._Fn(lambda access, inherit, pid: 0)

    monkeypatch.setattr(_pu_mod, "_WIN_KERNEL32", None, raising=False)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: _FakeKernel32NoHandle(), raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    assert fn(probe_pid) is True

    monkeypatch.setattr(ctypes, "get_last_error", lambda: 87, raising=False)
    assert fn(probe_pid) is False

    # 3. Exception path: ctypes.WinDLL raises => returns False, NEVER falls through to os.kill.
    def _boom_windll(*a, **kw):
        raise OSError("kernel32 unavailable")

    monkeypatch.setattr(_pu_mod, "_WIN_KERNEL32", None, raising=False)
    monkeypatch.setattr(ctypes, "WinDLL", _boom_windll, raising=False)
    assert fn(probe_pid) is False

    # 4. Exception path: OpenProcess itself raises => returns False, NEVER falls through to os.kill.
    class _FakeKernel32OpenBoom:
        class _Fn:
            restype = None

            def __call__(self, *a, **kw):
                raise RuntimeError("OpenProcess failed")

        def __init__(self):
            self.OpenProcess = self._Fn()

    monkeypatch.setattr(_pu_mod, "_WIN_KERNEL32", None, raising=False)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: _FakeKernel32OpenBoom())
    assert fn(probe_pid) is False
