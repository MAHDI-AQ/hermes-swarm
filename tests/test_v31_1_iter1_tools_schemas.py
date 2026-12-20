"""Iteration 1D Lane 4 — tools.py, _tools/*.py & schemas.py regression suite.

Hermetic tests using ``tmp_path`` and synthetic identifiers only (zero LLM/network calls).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
schemas = load("schemas")
common = load("_tools.common")
confinement_roots = load("_tools.confinement_roots")
scope_mod = load("_tools.scope")
scope_lc = load("_tools.scope_lifecycle")
submit_mod = load("_tools.submit")
tasks_mod = load("_tools.tasks")
collab_mod = load("_tools.collab")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes_home"))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(tmp_path / "plugin-data"))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    tools.set_ctx(None)
    conn = bus.connect(db)
    yield {"tmp": tmp_path, "db": db, "conn": conn}
    tools.set_ctx(None)
    bus.close_pooled(db)


def _open_test_scope(conn, tmp_path, *, scope_id="sc-l4", owner="owner-l4"):
    proj = tmp_path / f"proj-{scope_id}"
    proj.mkdir(parents=True, exist_ok=True)
    sc = bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=owner,
        tier="B",
        vision_anchor="Test Lane 4 invariants",
        scope_id=scope_id,
        loop_spec={"project_root": str(proj), "cwd": str(proj), "opt_in": True},
    )
    return sc, proj


# ── 1. _tools/common.py: error precedence, hints, fix_example, cmd compat, ports ─
def test_error_code_rules_and_role_aware_fix_example():
    code, retryable = common._classify_error("independent verification required before closing")
    assert code == "verification_required"
    assert retryable is False

    assert "hive_scope(action='launch'" in common._NEXT_HINTS["no_scope"]
    assert "hive_scope(action='launch'" in common._NEXT_HINTS["coordinator_required"]

    judge_fail = json.loads(common._fail("invalid verdict", role="verifier"))
    assert json.loads(judge_fail["fix_example"])["outcome"] == "pass"

    no_scope_fail = json.loads(common._fail("no active scope"))
    assert json.loads(no_scope_fail["fix_example"])["action"] == "launch"

    # Unmatched error from non-submit tool does NOT emit hive_submit outcome='done'.
    generic_fail = json.loads(common._fail("something unexpected happened"))
    assert "outcome" not in json.loads(generic_fail["fix_example"])


def test_cmd_satisfies_compat_no_probe_wildcard():
    # Previously _PROBE_CMD_RE returned True unconditionally regardless of need_cmd!
    assert common._cmd_satisfies_compat("pytest tests/auth -q", "wc -l README.md") is False
    assert common._cmd_satisfies_compat("pytest tests/auth -q", "git diff --stat") is False
    assert common._cmd_satisfies_compat("pytest tests/auth -q", "pytest tests/auth -q") is True
    assert common._cmd_satisfies_compat("", "wc -l README.md") is True


def test_allocate_lane_port_checks_cand_plus_one(monkeypatch):
    with common._PORT_LEASE_LOCK:
        common._LANE_PORT_LEASES.clear()
    try:
        monkeypatch.setattr(common, "_port_is_free", lambda p, host="127.0.0.1": True)
        common._LANE_PORT_LEASES[("sc-p", "lane-a")] = {
            "port": 47001,
            "extra": 47002,
            "scope_id": "sc-p",
            "lane_key": "lane-a",
            "leased_ts": 9999999999.0,
        }
        assert common._port_in_use_by_lease(47001) is True
        # cand=47000 has cand+1=47001 already leased, so 47000 must be skipped!
        monkeypatch.setenv("SWARM_PORT", "47000")
        lease_b = common.allocate_lane_port("sc-p", "lane-b")
        assert lease_b
        assert lease_b["port"] != 47000
        assert lease_b["extra"] != 47001
    finally:
        with common._PORT_LEASE_LOCK:
            common._LANE_PORT_LEASES.clear()


def test_tracked_dev_server_pid_reap(monkeypatch):
    killed: list[int] = []
    monkeypatch.setattr(common, "_DEV_SERVER_KILL", lambda pid, grace_s=0.0: (killed.append(pid) or {"pid": pid, "ok": True}))
    common.register_scope_dev_server_pid("sc-reap", 999999)
    res = common.reap_scope_dev_servers("sc-reap")
    assert res["ok"] is True
    assert 999999 in res["pids"]
    assert killed == [999999]


# ── 2. _tools/confinement_roots.py: dotted greenfield folder & specificity ───
def test_confinement_roots_preserves_dotted_greenfield_folder(tmp_path):
    parent = tmp_path / "workspace"
    parent.mkdir()
    dotted = parent / "app.v2"
    got = confinement_roots._resolve_ws_dir_token(str(dotted), allow_file_parent=False, prefer_repo_for_file=False)
    assert got == str(dotted)

    # Prose mentioning both existing parent and explicit greenfield subfolder prefers subfolder.
    gf = parent / "ricochet-core"
    picked = confinement_roots._extract_explicit_workspace_root(
        texts=(f"Inside {parent}, build the game in {gf}",)
    )
    assert picked == str(gf)


# ── 3. _tools/tasks.py: auth holes, claim cleanup, requeue terminal, glob ────
def test_tasks_auth_and_terminal_guards(env):
    conn = env["conn"]
    tmp = env["tmp"]
    sc, proj = _open_test_scope(conn, tmp, scope_id="sc-tasks", owner="owner-t")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "w-a", role_name="worker-a", role_profile="coder", parent_session="owner-t")
    bus.roster_upsert(conn, sid, "w-b", role_name="worker-b", role_profile="coder", parent_session="owner-t")
    bus.roster_upsert(conn, sid, "j-1", role_name="judge-1", role_profile="verifier", parent_session="owner-t")
    step_a = bus.step_create(conn, sid, name="task-a", role_profile="coder", lane_key="task-a", work_packet={"project_root": str(proj)})
    bus.step_claim_cas(conn, sid, "w-a", role_name="worker-a", lane_key="task-a")

    # Judge cannot spawn helper via request_helper.
    rh_judge = json.loads(tools.hive_task({"action": "request_helper", "helper": "toolsmith", "brief": "x", "scope_id": sid}, session_id="j-1"))
    assert rh_judge["ok"] is False and rh_judge["error_code"] == "unauthorized"

    # Worker B cannot release Worker A's lease.
    rel = json.loads(tools.hive_task({"action": "lease", "op": "release", "task": f"#{step_a}", "scope_id": sid}, session_id="w-b"))
    assert rel["ok"] is False and rel["error_code"] == "unauthorized"

    # Empty session_id fails closed on privileged actions.
    for act in ("plan_steps", "adopt_winner", "pause_step", "resume_step", "cancel", "skip", "reparent", "requeue"):
        r = json.loads(tools.hive_task({"action": act, "scope_id": sid, "task": f"#{step_a}", "steps": [{"name": "x", "objective": "y"}]}, session_id=""))
        assert r["ok"] is False and r["error_code"] == "unauthorized", (act, r)

    # Cancel releases child_session claims too.
    bus.claim_acquire(conn, sid, "src/foo.py", "w-a", ttl=600)
    c_res = json.loads(tools.hive_task({"action": "cancel", "task": f"#{step_a}", "scope_id": sid}, session_id="owner-t"))
    assert c_res["ok"] is True
    rem = conn.execute("SELECT COUNT(*) FROM claims WHERE scope_id = ? AND holder_session = 'w-a'", (sid,)).fetchone()[0]
    assert rem == 0

    # Requeue refuses terminal step without force=true.
    rq = json.loads(tools.hive_task({"action": "requeue", "task": f"#{step_a}", "scope_id": sid}, session_id="owner-t"))
    assert rq["ok"] is False and rq["error_code"] == "conflict"

    # Segment-aware glob: src/*.py must NOT match src/sub/app.py.
    assert tasks_mod._task_paths_within_globs(["src/sub/app.py"], ["src/*.py"]) is False
    assert tasks_mod._task_paths_within_globs(["src/app.py"], ["src/*.py"]) is True
    assert tasks_mod._task_paths_within_globs(["src/sub/app.py"], ["src/**"]) is True


# ── 4. _tools/collab.py: memory dispute, missing IDs, review validation ──────
def test_collab_memory_dispute_and_review_validation(env):
    conn = env["conn"]
    tmp = env["tmp"]
    sc, _ = _open_test_scope(conn, tmp, scope_id="sc-collab", owner="owner-c")
    sid = sc["scope_id"]

    put = json.loads(tools.hive_memory({"action": "put", "key": "api_url", "value": "http://example.invalid", "kind": "env", "scope_id": sid}, session_id="owner-c"))
    assert put["ok"] is True
    fid = put["fact_id"]

    # action='dispute' must dispute, NOT confirm!
    disp = json.loads(tools.hive_memory({"action": "dispute", "fact_id": fid, "scope_id": sid}, session_id="owner-c"))
    assert disp["ok"] is True
    assert disp["status"] == "disputed"

    # Missing fact_id returns not_found instead of KeyError/internal_error.
    miss = json.loads(tools.hive_memory({"action": "verify", "fact_id": 999999, "scope_id": sid}, session_id="owner-c"))
    assert miss["ok"] is False
    assert miss["error_code"] == "not_found"

    # Invalid quorum_mode rejected.
    bad_q = json.loads(tools.hive_review({"action": "open", "artifact_ref": "a1", "quorum_mode": "bogus", "scope_id": sid}, session_id="owner-c"))
    assert bad_q["ok"] is False and bad_q["error_code"] == "invalid_param"

    # min_votes > len(reviewers) rejected cleanly (no deadlock).
    bad_mv = json.loads(tools.hive_review({"action": "open", "artifact_ref": "a1", "reviewers": ["r1"], "min_votes": 3, "scope_id": sid}, session_id="owner-c"))
    assert bad_mv["ok"] is False and bad_mv["error_code"] == "invalid_param"

    # ab_swap reverses reviewer order deterministically.
    sw = json.loads(tools.hive_review({"action": "open", "artifact_ref": "a1", "reviewers": ["r1", "r2"], "ab_swap": True, "scope_id": sid}, session_id="owner-c"))
    assert sw["ok"] is True and sw["ab_swap"] is True
    assert sw["reviewers"] == ["r2", "r1"]


# ── 5. _tools/submit.py: judge blocked, contract merge, bundle_is_green ──────
def test_submit_contract_merge_and_bundle_is_green():
    errs = submit_mod._validate_contract_requirements(
        {"contract_schema": {"required": ["extra_field"]}, "summary": "done"},
        {"contract_schema": {"required": ["base_field"]}},
    )
    joined = " ".join(errs)
    assert "base_field" in joined and "extra_field" in joined

    # Empty builder_test_cmd must NOT pass when need_cmd is set!
    assert submit_mod._bundle_is_green({"builder_test_rc": 0, "builder_test_cmd": ""}, "pytest -q") is False
    assert submit_mod._bundle_is_green({"builder_test_rc": 0, "builder_test_cmd": "pytest -q"}, "pytest -q") is True


def test_judge_can_submit_outcome_blocked(env):
    conn = env["conn"]
    tmp = env["tmp"]
    sc, proj = _open_test_scope(conn, tmp, scope_id="sc-jblk", owner="owner-j")
    sid = sc["scope_id"]
    bus.roster_upsert(conn, sid, "j-blk", role_name="verifier-1", role_profile="verifier", parent_session="owner-j")
    st_id = bus.step_create(conn, sid, name="verify-1", role_profile="verifier", lane_key="verify-1", work_packet={"project_root": str(proj)})
    bus.step_claim_cas(conn, sid, "j-blk", role_name="verifier-1", lane_key="verify-1")

    res = json.loads(
        tools.hive_submit(
            {
                "scope_id": sid,
                "step_id": st_id,
                "outcome": "blocked",
                "summary": "Blocked: required test server port is unavailable",
                "blocker": "test server unreachable",
            },
            session_id="j-blk",
        )
    )
    assert res["ok"] is True, res
    assert res["status"] == "blocked"
    assert res.get("blocker") == "test server unreachable"


# ── 6. _tools/scope.py & scope_lifecycle.py: post_card, launch pre-validate, auth, capsule ─
def test_scope_launch_validates_before_open_and_post_card_honest(env):
    conn = env["conn"]
    tmp = env["tmp"]

    # Bad workflow fails BEFORE creating a scope.
    before = conn.execute("SELECT COUNT(*) FROM scopes").fetchone()[0]
    bad_wf = json.loads(
        tools.hive_scope(
            {"action": "launch", "goal": "Build demo", "workflow": "nonexistent_wf_xyz", "opt_in": True, "cwd": str(tmp)},
            session_id="owner-wf",
        )
    )
    assert bad_wf["ok"] is False and bad_wf["error_code"] == "unknown_workflow"
    after = conn.execute("SELECT COUNT(*) FROM scopes").fetchone()[0]
    assert after == before

    # Missing steps when needs_coordinator=False fails BEFORE creating a scope.
    bad_st = json.loads(
        tools.hive_scope(
            {"action": "launch", "goal": "Build demo", "needs_coordinator": False, "opt_in": True, "cwd": str(tmp)},
            session_id="owner-st",
        )
    )
    assert bad_st["ok"] is False and bad_st["error_code"] == "missing_steps"
    assert conn.execute("SELECT COUNT(*) FROM scopes").fetchone()[0] == before

    # ctx.post_card uses v1.0.8 dict signature and reports card_posted honestly.
    sc, _ = _open_test_scope(conn, tmp, scope_id="sc-card", owner="owner-card")
    camp = bus.campaign_open(conn, scope_id=sc["scope_id"], root_swarm_id=sc["scope_id"], owner_session="owner-card", goal="Demo campaign")
    seen_cards: list[dict] = []
    ctx_denied = SimpleNamespace(
        post_card=lambda card: (seen_cards.append(card) or {"ok": False, "error": "consent_required"})
    )
    dig = scope_mod.generate_morning_digest(conn, camp["campaign_id"], ctx=ctx_denied)
    assert dig["ok"] is True
    assert dig["card_posted"] is False
    assert seen_cards and "text" in seen_cards[0]

    ctx_ok = SimpleNamespace(post_card=lambda card: {"ok": True})
    dig2 = scope_mod.generate_morning_digest(conn, camp["campaign_id"], ctx=ctx_ok)
    assert dig2["card_posted"] is True


def test_scope_auth_empty_session_and_proof_capsule_exact_pass(env):
    conn = env["conn"]
    tmp = env["tmp"]
    sc, proj = _open_test_scope(conn, tmp, scope_id="sc-auth", owner="owner-a")
    sid = sc["scope_id"]

    for act in ("suspend", "resume", "fork", "integrate", "reopen", "cancel"):
        r = json.loads(tools.hive_scope({"action": act, "scope_id": sid}, session_id=""))
        assert r["ok"] is False and r["error_code"] == "unauthorized", (act, r)

    # build_proof_capsule must NOT mark a closed scope with only FAIL/self_verdict as verified.
    st_id = bus.step_create(conn, sid, name="maker", role_profile="coder", lane_key="maker", work_packet={"project_root": str(proj)})
    bus.step_mark_done(conn, sid, st_id, status="done")
    bus.roster_upsert(conn, sid, "j-fail", role_name="verifier-fail", role_profile="verifier", parent_session="owner-a")
    bus.verdict_record(conn, sid, st_id, 1, "j-fail", "FAIL", "failed checks")
    bus.scope_close(conn, sid, "owner-a", summary="forced close", force=True)
    cap = scope_lc.build_proof_capsule(conn, sid, project_root=str(proj))
    assert cap["ok"] is True
    assert cap["data"]["verified"] is False


def test_schemas_parity_lane4():
    assert "dispute" in schemas.HIVE_MEMORY["parameters"]["properties"]["action"]["enum"]
    assert "request_helper" in schemas.HIVE_TASK["parameters"]["properties"]["action"]["enum"]
    assert "commit" in schemas.MICRO_REVIEW["parameters"]["properties"]["action"]["enum"]
    assert schemas.HIVE_SCOPE["parameters"]["properties"]["wait"]["default"] is False
    # judge_projected parameter accepted cleanly.
    j_tools = schemas.seat_schemas("verifier", radix_shared_prefix=False, judge_projected=True)
    assert any(t["name"] == "hive_submit" for t in j_tools)
