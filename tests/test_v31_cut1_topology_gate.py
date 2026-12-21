"""v0.31.0 Cut 1 — Topology admission gate, bundle wiring, hygiene & payload caps."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from _kit import load

bus = load("bus")
schemas = load("schemas")
tools = load("tools")
topology_gate = load("_runner.topology_gate")
pv = load("_runner.parallel_verify")
work_packet = load("_runner.work_packet")
outer_loop = load("_runner.outer_loop")
scope_mod = load("_tools.scope")


def _make_scope_env(tmp_path: Path, monkeypatch, sid: str = "sw-v31-cut1"):
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True, exist_ok=True)
    proj = tmp_path / "proj"
    proj.mkdir(parents=True, exist_ok=True)
    (proj / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(home / "plugin-data"))
    db = bus.db_path()
    conn = bus.connect(db, pooled=False)
    return {"home": home, "proj": proj, "conn": conn, "sid": sid, "db": db}


def _open_scope(conn, sid: str, proj: Path, *, loop_spec: dict | None = None) -> dict:
    spec = {"project_root": str(proj)}
    if loop_spec:
        spec.update(loop_spec)
    return bus.scope_open(
        conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session="owner-1",
        tier="B",
        vision_anchor={"goal": "Build app"},
        loop_spec=spec,
    )


def _git_init(repo: Path) -> str:
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)
    res = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo), check=True, capture_output=True, text=True)
    return res.stdout.strip()


# ── 1. topology_gate classification & speed ─────────────────────────────────


def test_workspace_sizer_skips_noise_and_is_fast(tmp_path):
    proj = tmp_path / "repo"
    proj.mkdir()
    (proj / "main.py").write_bytes(b"x = 1\n" * 50)
    for skip in (".git", "node_modules", ".venv", "__pycache__", ".swarm"):
        d = proj / skip
        d.mkdir()
        (d / "big.txt").write_text("A" * 500_000, encoding="utf-8")
    (proj / "blob.bin").write_bytes(b"\x00\x01\x02" * 50_000)
    (proj / "huge.txt").write_text("Z" * (2 * 1024 * 1024 + 100), encoding="utf-8")

    t0 = time.perf_counter()
    rep = topology_gate.measure_workspace_workload(proj)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert rep.file_count == 1
    assert rep.est_tokens == (len("x = 1\n" * 50) // 4)
    assert elapsed_ms < 50.0  # generous CI ceiling; local target <10ms


def test_admit_topology_tier1_forces_no_coordinator_and_collapses(tmp_path):
    proj = tmp_path / "small"
    proj.mkdir()
    (proj / "svc.py").write_text("print('hi')\n", encoding="utf-8")
    steps = [
        {"role": "coordinator", "objective": "manage"},
        {"role": "coder", "paths": ["svc.py"], "objective": "part 1"},
        {"role": "coder", "paths": ["svc.py"], "objective": "part 2"},
        {"role": "verifier", "paths": [], "objective": "verify"},
    ]
    adm = topology_gate.admit_topology(
        project_root=proj,
        args={"needs_coordinator": True, "goal": "Build cohesive CLI"},
        steps=steps,
    )
    assert adm.tier == "tier_3"
    assert adm.needs_coordinator is True
    assert adm.allow_spec_tester is False
    assert adm.collapse_to_pair is False


def test_admit_topology_tier2_requires_disjoint_roots_and_blocks_overlap(tmp_path):
    proj = tmp_path / "multi"
    proj.mkdir()
    (proj / "a.txt").write_text("ok\n", encoding="utf-8")
    disjoint_steps = [
        {"role": "coder", "paths": ["svc_a/"], "objective": "a"},
        {"role": "coder", "paths": ["svc_b/"], "objective": "b"},
        {"role": "coder", "paths": ["svc_c/"], "objective": "c"},
    ]
    adm_t2 = topology_gate.admit_topology(project_root=proj, steps=disjoint_steps)
    assert adm_t2.tier == "tier_2"
    assert adm_t2.needs_coordinator is False
    assert adm_t2.max_workers == 3
    assert set(adm_t2.disjoint_roots) == {"svc_a", "svc_b", "svc_c"}

    overlap_steps = [
        {"role": "coder", "paths": ["svc_a/shared.py"], "objective": "a"},
        {"role": "coder", "paths": ["svc_a/shared.py"], "objective": "b"},
        {"role": "coder", "paths": ["svc_c/"], "objective": "c"},
    ]
    adm_t1 = topology_gate.admit_topology(project_root=proj, steps=overlap_steps)
    assert adm_t1.tier == "tier_1"
    assert adm_t1.collapse_to_pair is True


def test_admit_topology_tier2_by_token_cap_and_tier3_opt_in(tmp_path):
    proj = tmp_path / "big"
    proj.mkdir()
    big_report = topology_gate.WorkspaceSizeReport(
        project_root=str(proj), total_bytes=800_000, est_tokens=200_000, file_count=40
    )
    steps_2 = [
        {"role": "coder", "paths": ["pkg_a/"], "objective": "a"},
        {"role": "coder", "paths": ["pkg_b/"], "objective": "b"},
    ]
    adm_t2 = topology_gate.admit_topology(
        project_root=proj, steps=steps_2, size_report=big_report, tier1_token_cap=120_000
    )
    assert adm_t2.tier == "tier_2"
    assert adm_t2.needs_coordinator is False

    # EL-27: 2 genuinely disjoint specialists (pkg_a/, pkg_b/) MUST stay tier_2 parallel swarm
    # even when tier1_token_cap=0 (unlimited) — never silently collapse multi-specialist teams.
    adm_unlim = topology_gate.admit_topology(
        project_root=proj,
        steps=steps_2,
        size_report=big_report,
        prefs={"tier1_token_cap": 0},
    )
    assert adm_unlim.tier == "tier_2"
    assert adm_unlim.collapse_to_pair is False

    # A single-builder launch (1 coder, no disjoint peers) still stays lean tier_1.
    adm_solo = topology_gate.admit_topology(
        project_root=proj,
        steps=[{"role": "coder", "paths": ["pkg_a/"], "objective": "single fix"}],
        size_report=big_report,
        prefs={"tier1_token_cap": 0},
    )
    assert adm_solo.tier == "tier_1"

    adm_t3 = topology_gate.admit_topology(
        project_root=proj,
        args={"coordinator_opt_in": True},
        steps=steps_2,
    )
    assert adm_t3.tier == "tier_3"
    assert adm_t3.needs_coordinator is True
    assert adm_t3.max_workers == 0  # 0 = unlimited


def test_collapse_and_auto_steps_preserve_verbatim_goal():
    long_goal = "Implement strict precedence:\n- Rule 1: validate X before Y.\n- Rule 2: never emit Z.\n" + ("CLAUSE " * 200)
    pair = topology_gate.collapse_to_tier1_pair(
        [
            {"role": "coder", "paths": ["a.py"], "evidence_cmd": "pytest -q tests/test_a.py"},
            {"role": "coder", "paths": ["b.py"], "evidence_cmd": "pytest -q tests/test_b.py"},
            {"role": "verifier", "paths": [], "evidence_cmd": "pytest -q tests/test_a.py"},
        ],
        goal=long_goal,
    )
    assert len(pair) == 2
    assert pair[0]["name"] == "maker" and pair[0]["role"] == "coder"
    assert pair[1]["name"] == "verifier" and pair[1]["role"] == "verifier"
    assert pair[1]["depends_on_indices"] == [0]
    assert pair[0]["objective"] == long_goal.strip()
    assert long_goal.strip() in pair[1]["objective"]
    assert "a.py" in pair[0]["paths"] and "b.py" in pair[0]["paths"]
    assert "pytest -q tests/test_a.py" in pair[0]["evidence_cmd"]
    assert "pytest -q tests/test_b.py" in pair[0]["evidence_cmd"]


# ── 2. scope.py integration & close/resume payload cap ──────────────────────


def test_resolve_launch_contract_auto_generates_pair_and_keeps_legacy_kwargs(tmp_path):
    proj = tmp_path / "app"
    proj.mkdir()
    (proj / "main.py").write_text("x = 1\n", encoding="utf-8")
    goal = "Build exact calculator with verbatim error precedence rules"
    contract = scope_mod._resolve_launch_contract(
        {
            "goal": goal,
            "needs_coordinator": True,
            "pinned_paths": ["SPEC.md"],
            "verify_cmd": "pytest -q",
            "profile": "P4",
            "pin_budget_chars": 4000,
            "converging": True,
            "include_claim_history": True,
        },
        str(proj),
    )
    assert contract["needs_coordinator"] is True
    assert contract["pin_sources"] == ["SPEC.md"]
    assert contract["verify_cmd"] == "pytest -q"
    assert contract["allow_spec_tester"] is False
    assert contract["steps"] == []
    assert contract["admission"]["tier"] == "tier_3"

    # Without explicit needs_coordinator, a small repo still auto-generates the tier_1 pair.
    pair_contract = scope_mod._resolve_launch_contract(
        {
            "goal": goal,
            "pinned_paths": ["SPEC.md"],
            "verify_cmd": "pytest -q",
        },
        str(proj),
    )
    assert pair_contract["needs_coordinator"] is False
    assert len(pair_contract["steps"]) == 2
    assert pair_contract["steps"][0]["name"] == "maker"
    assert pair_contract["steps"][0]["objective"] == goal
    assert pair_contract["steps"][1]["name"] == "verifier"
    assert pair_contract["admission"]["tier"] == "tier_1"


def test_cap_scope_response_json_bounds_huge_close_and_resume_payloads():
    huge_payload = json.dumps({
        "ok": True,
        "action": "close",
        "scope_id": "sw-big",
        "state": "closed",
        "verified": True,
        "closed_by": "verifier",
        "summary": "Done " * 1000,
        "raw_dump": "X" * 147_000,
        "completion_receipt": {"notes": "Y" * 50_000, "transcript": "Z" * 40_000},
        "changed_files": [f"file_{i}.py" for i in range(60)],
        "next": "Present result.",
    })
    assert len(huge_payload) > 140_000
    capped = scope_mod._cap_scope_response_json(huge_payload, action="close", scope_id="sw-big")
    assert len(capped) <= 8_000
    data = json.loads(capped)
    assert data["ok"] is True
    assert data["action"] == "close"
    assert data["scope_id"] == "sw-big"
    assert data["verified"] is True
    assert data["truncated"] is True
    assert data["original_chars"] == len(huge_payload)
    assert "raw_dump" not in data


# ── 3. parallel_verify.py defaults, stdout trim, workspace hygiene ──────────


def test_plan_parallel_verify_disabled_by_default_and_enabled_on_adversarial(tmp_path, monkeypatch):
    env = _make_scope_env(tmp_path, monkeypatch)
    conn, proj, sid = env["conn"], env["proj"], env["sid"]
    spec = proj / "SPEC.md"
    spec.write_text("# Contract\nCLI must exit 0.\n", encoding="utf-8")

    # Default scope without adversarial posture -> disabled even with pinned spec.
    scope = _open_scope(conn, sid, proj, loop_spec={"pin_sources": [str(spec)]})
    bus.step_create(conn, sid, name="maker", role_profile="coder", lane_key="maker", work_packet={"objective": "build", "pin_sources": [str(spec)]})
    plan_default = pv.plan_parallel_verify(conn, scope, bus.step_list(conn, sid))
    assert plan_default.enabled is False

    # Explicit adversarial posture -> enabled.
    sid2 = "sw-v31-adv"
    scope2 = _open_scope(conn, sid2, proj, loop_spec={"pin_sources": [str(spec)], "posture": "adversarial"})
    bus.step_create(conn, sid2, name="maker", role_profile="coder", lane_key="maker", work_packet={"objective": "build", "pin_sources": [str(spec)], "posture": "adversarial"})
    plan_adv = pv.plan_parallel_verify(conn, scope2, bus.step_list(conn, sid2))
    assert plan_adv.enabled is True
    bus.close_pooled(env["db"])


def test_passing_stdout_trimmed_while_failure_traceback_preserved(tmp_path):
    noisy_pass = "\n".join(f"test_{i} ... PASSED" for i in range(120)) + "\n120 passed in 1.23s"
    b_pass = pv.PrecomputedVerifyBundle(
        builder_test_cmd="pytest -q",
        builder_test_rc=0,
        builder_test_output=noisy_pass,
    )
    rendered_pass = pv.render_verify_bundle(b_pass)
    assert "120 passed in 1.23s" in rendered_pass
    assert "passing output trimmed" in rendered_pass
    assert len(rendered_pass) < len(noisy_pass)

    fail_tb = "Traceback (most recent call last):\n  File 'a.py', line 9\nAssertionError: expected 1 got 2\n" + ("ctx\n" * 40)
    b_fail = pv.PrecomputedVerifyBundle(
        builder_test_cmd="pytest -q",
        builder_test_rc=1,
        builder_test_output=fail_tb,
    )
    rendered_fail = pv.render_verify_bundle(b_fail)
    assert "AssertionError: expected 1 got 2" in rendered_fail
    assert "passing output trimmed" not in rendered_fail


def test_workspace_hygiene_warns_on_untracked_swarm_dir(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git_init(repo)
    assert pv._workspace_hygiene_warnings(str(repo)) == ()
    (repo / ".swarm" / "wiki").mkdir(parents=True)
    (repo / ".swarm" / "wiki" / "INDEX.md").write_text("hi\n", encoding="utf-8")
    warns = pv._workspace_hygiene_warnings(str(repo))
    assert len(warns) == 1 and ".swarm/" in warns[0]


# ── 4. work_packet.py passes PrecomputedVerifyBundle into judge prompt ──────


def test_precomputed_verify_bundle_survives_work_packet_composition(tmp_path, monkeypatch):
    env = _make_scope_env(tmp_path, monkeypatch, sid="sw-v31-bundle-wp")
    conn, proj, sid = env["conn"], env["proj"], env["sid"]
    _open_scope(conn, sid, proj)
    bundle = pv.PrecomputedVerifyBundle(
        diff_stat=" app.py | 2 +-",
        unified_diff="--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-def add(a,b): return a-b\n+def add(a,b): return a+b\n",
        builder_test_cmd="pytest -q",
        builder_test_rc=0,
        builder_test_output="12 passed in 0.10s",
    )
    fields = pv.bundle_to_packet_fields(bundle)
    v_step_id = bus.step_create(
        conn,
        sid,
        name="verifier",
        role_profile="verifier",
        lane_key="verifier",
        work_packet={
            "objective": "Independently verify app.py",
            "project_root": str(proj),
            "precomputed_verify_bundle": fields,
        },
    )
    step = bus.step_get(conn, sid, v_step_id)
    compiled = work_packet.compile_work_packet(conn, sid, step)
    assert "Precomputed Verify Bundle" in compiled
    assert "ALREADY EXECUTED IN PYTHON" in compiled
    assert "12 passed in 0.10s" in compiled
    assert "app.py | 2 +-" in compiled
    bus.close_pooled(env["db"])


# ── 5. outer_loop blocks silent Tier-1 mid-flight coordinator promotion ─────


def test_outer_loop_suppresses_silent_tier1_promotion(tmp_path, monkeypatch):
    env = _make_scope_env(tmp_path, monkeypatch, sid="sw-v31-nopromo")
    conn, proj, sid = env["conn"], env["proj"], env["sid"]
    _open_scope(conn, sid, proj)
    lp = {"needs_coordinator": False, "launch_mode": "primary_direct", "admission": {"tier": "tier_1"}}
    conn.execute("UPDATE scopes SET loop_spec_json=? WHERE scope_id=?", (json.dumps(lp), sid))
    conn.commit()
    scope = bus.scope_get(conn, sid)

    res = outer_loop.promote_primary_led_scope(
        None, conn, scope, trigger="verifier_failed_twice", reason="failed twice", step_id=1
    )
    assert res is None
    after = json.loads(bus.scope_get(conn, sid)["loop_spec_json"])
    assert after["needs_coordinator"] is False
    bus.close_pooled(env["db"])
