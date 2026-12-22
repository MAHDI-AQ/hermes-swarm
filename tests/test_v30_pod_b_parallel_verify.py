"""Wave 30.1B — Concurrent ``@coder || @spec_test_author`` overlap and pre-computed 2-turn judge.

Hermetic: throwaway HERMES_HOME / SQLite bus / git repos, zero LLM or network calls.

| behaviour | test |
|---|---|
| plan enables only for concrete interfaces + <=2 builder slices | ``test_plan_parallel_verify_*`` |
| @coder and @spec_test_author overlap at t=0 in isolated scratch | ``test_coder_and_spec_tester_run_concurrently_at_t0`` |
| deterministic bundle pre-executes tests, probe, diff, tamper scan | ``test_precompute_verify_bundle_*`` |
| judge packet carries bundle after static gates + compact directive | ``test_judge_prompt_*`` |
| multi-violation error precedence guidance + probe | ``test_multi_violation_error_precedence_*`` |
| verifier_obligation_packet wires bundle metadata + falsifier gate | ``test_verifier_obligation_packet_*`` |
"""

from __future__ import annotations

import json
import shlex
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from _gitkit import commit_all, init_repo
from _kit import load

bus = load("bus")
auditor = load("_oracles.obligation_auditor")
work_packet_mod = load("_runner.work_packet")
pv = load("_runner.parallel_verify")
judge_packet = load("_runner.packets.judge")
radix = load("_runner.packets.radix")
policies = load("policies")

ROLES_16 = (
    "coder", "verifier", "architect", "debugger", "researcher", "documenter",
    "designer", "security", "perf", "devops", "planner", "analyst",
    "critic", "auditor", "synthesizer", "strategist",
)

SPEC_CLI = (
    "# Generic CLI Contract\n"
    "- The tool accepts a records file and enforces a maximum record count.\n"
    "- Errors must be reported in input order.\n"
    "Multi-violation error precedence: when an input violates two rules at once, "
    "validate records sequentially in input order and report the earliest violation; "
    "never pre-scan a later limit error out of order.\n"
)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(tmp_path / "plugin-data"))
    db = bus.db_path()
    conn = bus.connect(db, pooled=False)
    yield SimpleNamespace(conn=conn, db=db, tmp=tmp_path)
    try:
        bus.close_pooled(db)
    except Exception:
        pass


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _scope(conn, sid: str, *, project_root: str = "", loop_spec: dict | None = None) -> dict:
    spec = {"project_root": project_root} if project_root else {}
    if loop_spec:
        spec.update(loop_spec)
    return bus.scope_open(
        conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session="primary-owner",
        tier="B",
        vision_anchor={"goal": "Build the CLI", "constraints": "follow the pinned spec"},
        loop_spec=spec,
    )


def _coder_step(conn, sid: str, name: str = "coder-1", project_root: str = "") -> int:
    pkt: dict = {"objective": "Implement the records CLI from the pinned spec", "allowed_paths": ["src/**"]}
    if project_root:
        pkt["project_root"] = project_root
    return bus.step_create(
        conn, sid, name=name, role_profile="coder", lane_key=name, work_packet=pkt, evidence_cmd=""
    )


# ---------------------------------------------------------------------------
# 1. plan_parallel_verify enablement
# ---------------------------------------------------------------------------


def test_plan_parallel_verify_enables_for_concrete_spec_and_two_slices(env):
    conn, tmp = env.conn, env.tmp
    proj = tmp / "proj"
    spec_file = _write(proj / "SPEC.md", SPEC_CLI)
    sid = "sw-pv-plan"
    scope = _scope(
        conn,
        sid,
        project_root=str(proj),
        loop_spec={"pin_sources": ["SPEC.md"], "scope_scratch": str(tmp / "scope-scratch"), "posture": "adversarial"},
    )
    st1 = _coder_step(conn, sid, "coder-1", str(proj))
    steps = bus.step_list(conn, sid)
    plan = pv.plan_parallel_verify(conn, scope, steps)
    assert plan.enabled is True
    assert str(spec_file.resolve()) in plan.spec_sources
    assert plan.spec_tester_step_id is None

    # Two cohesive builder slices stay eligible.
    st2 = _coder_step(conn, sid, "coder-2", str(proj))
    plan2 = pv.plan_parallel_verify(conn, scope, bus.step_list(conn, sid))
    assert plan2.enabled is True

    # Three builder slices are no longer a cohesive pair -> disabled.
    _coder_step(conn, sid, "coder-3", str(proj))
    plan3 = pv.plan_parallel_verify(conn, scope, bus.step_list(conn, sid))
    assert plan3.enabled is False
    # A spec-only scope with no builder slices is also disabled.
    sid_empty = "sw-pv-empty"
    scope_empty = _scope(conn, sid_empty, project_root=str(proj), loop_spec={"pin_sources": ["SPEC.md"]})
    assert pv.plan_parallel_verify(conn, scope_empty, []).enabled is False
    _ = (st1, st2)


def test_plan_parallel_verify_concrete_interface_variants(env):
    conn, tmp = env.conn, env.tmp
    proj = tmp / "proj2"
    proj.mkdir(parents=True, exist_ok=True)

    # DESIGN_CONTRACT with requires_verdict=True + 1 builder -> enabled.
    sid = "sw-pv-dc"
    scope = _scope(
        conn,
        sid,
        project_root=str(proj),
        loop_spec={"design_contract": {"requires_verdict": True, "interfaces": ["cli"]}, "posture": "adversarial"},
    )
    _coder_step(conn, sid, "coder-1", str(proj))
    assert pv.plan_parallel_verify(conn, scope, bus.step_list(conn, sid)).enabled is True

    # DESIGN_CONTRACT without requires_verdict -> disabled.
    sid2 = "sw-pv-dc-no"
    scope2 = _scope(
        conn,
        sid2,
        project_root=str(proj),
        loop_spec={"design_contract": {"requires_verdict": False}},
    )
    _coder_step(conn, sid2, "coder-1", str(proj))
    assert pv.plan_parallel_verify(conn, scope2, bus.step_list(conn, sid2)).enabled is False

    # Inline CLI contract (no pinned file) -> enabled.
    sid3 = "sw-pv-cli"
    scope3 = _scope(
        conn,
        sid3,
        project_root=str(proj),
        loop_spec={"cli_contract": "--input PATH --max-records N; exit codes documented in spec", "posture": "adversarial"},
    )
    _coder_step(conn, sid3, "coder-1", str(proj))
    plan3 = pv.plan_parallel_verify(conn, scope3, bus.step_list(conn, sid3))
    assert plan3.enabled is True and plan3.spec_sources == ()

    # No concrete interface at all -> disabled.
    sid4 = "sw-pv-plain"
    scope4 = _scope(conn, sid4, project_root=str(proj))
    _coder_step(conn, sid4, "coder-1", str(proj))
    assert pv.plan_parallel_verify(conn, scope4, bus.step_list(conn, sid4)).enabled is False


# ---------------------------------------------------------------------------
# 2. concurrent @coder || @spec_test_author dispatch at t=0
# ---------------------------------------------------------------------------


def test_coder_and_spec_tester_run_concurrently_at_t0(env, monkeypatch):
    conn, tmp = env.conn, env.tmp
    proj = tmp / "proj3"
    _write(proj / "SPEC.md", SPEC_CLI)
    scratch = tmp / "scope-scratch"
    sid = "sw-pv-conc"
    scope = _scope(
        conn,
        sid,
        project_root=str(proj),
        loop_spec={"pin_sources": ["SPEC.md"], "scope_scratch": str(scratch), "posture": "adversarial"},
    )
    coder_sid = _coder_step(conn, sid, "coder-1", str(proj))

    # Disabled plan never creates a spec tester.
    sid_off = "sw-pv-off"
    scope_off = _scope(conn, sid_off, project_root=str(proj))
    _coder_step(conn, sid_off, "coder-1", str(proj))
    monkeypatch.setattr(pv, "_spawn_step", lambda *a, **k: {"ok": True})
    assert pv.maybe_dispatch_spec_tester(None, conn, scope_off, sid_off, [], plan=None) is None
    assert bus.step_list(conn, sid_off) and len(bus.step_list(conn, sid_off)) == 1

    t_coder, t_spec = 0.45, 0.35
    timeline: dict[str, dict[str, float]] = {}

    def fake_spawn(ctx, conn_, scope_id, step_id):
        step = bus.step_get(conn_, scope_id, int(step_id))
        pkt = json.loads(step.get("work_packet_json") or "{}")
        role = str(pkt.get("role") or "")
        dur = t_spec if role == "spec_test_author" else t_coder
        entry = timeline.setdefault(str(step_id), {})
        entry["start"] = time.monotonic()
        time.sleep(dur)
        entry["end"] = time.monotonic()
        return {"ok": True, "launched": True, "step_id": int(step_id)}

    monkeypatch.setattr(pv, "_spawn_step", fake_spawn)

    plan = pv.plan_parallel_verify(conn, scope, bus.step_list(conn, sid))
    assert plan.enabled is True

    coder_entry: dict[str, float] = {}

    def run_coder():
        coder_entry["start"] = time.monotonic()
        time.sleep(t_coder)
        coder_entry["end"] = time.monotonic()

    coder_thread = threading.Thread(target=run_coder)
    t0 = time.monotonic()
    coder_thread.start()
    # Dispatch @spec_test_author while @coder is in flight (same t=0 wave).
    res = pv.maybe_dispatch_spec_tester(
        None, conn, scope, sid, [bus.step_get(conn, sid, coder_sid)], plan=plan
    )
    elapsed = time.monotonic() - t0
    coder_thread.join(timeout=5)
    wall = time.monotonic() - t0

    assert res is not None and res["ok"] is True
    assert res["role_profile"] == "researcher"
    assert res["role_profile"] in policies.ROLE_PROFILES
    assert len(policies.ROLE_PROFILES) == 31
    assert res["lane_key"] == "spec_test_author"
    assert int(res["step_id"] or 0) > 0 and int(res["step_id"]) != coder_sid

    # The spec tester ran concurrently with the coder (wall time bounded by max, not sum).
    spec_entry = timeline[str(res["step_id"])]
    assert coder_entry["start"] < spec_entry["end"] and spec_entry["start"] < coder_entry["end"], (
        f"dispatch did not overlap: coder={coder_entry} spec={spec_entry}"
    )
    assert wall < max(t_coder, t_spec) + 1.0, f"wall={wall:.2f}s exceeded overlap bound"
    assert elapsed < t_spec + 1.0

    # Isolated scratch workspace with the pinned verbatim spec, restricted to scratch.
    probe_path = Path(res["obligation_probe_path"])
    assert probe_path.name == "obligation_probe.py"
    assert probe_path.parent == scratch
    for allowed in res["allowed_paths"]:
        assert str(Path(allowed)).startswith(str(scratch))
    step = bus.step_get(conn, sid, int(res["step_id"]))
    pkt = json.loads(step["work_packet_json"])
    assert step["role_profile"] == "researcher"
    assert pkt["role"] == "spec_test_author" and pkt["spec_test_author"] is True
    assert "at most 6 tool calls" in pkt["objective"]
    assert "Max record count" in pkt["objective"] or "Generic CLI Contract" in pkt["objective"]
    assert pkt["project_source_read_only"] is True

    # Second call is idempotent (spawn marks the step with child_session in prod; simulate).
    conn.execute(
        "UPDATE steps SET status='active', child_session='spec-child' WHERE scope_id=? AND step_id=?",
        (sid, int(res["step_id"])),
    )
    conn.commit()
    res2 = pv.maybe_dispatch_spec_tester(None, conn, scope, sid, [bus.step_get(conn, sid, coder_sid)])
    assert res2 is not None and res2["already_dispatched"] is True
    assert int(res2["step_id"]) == int(res["step_id"])
    assert len([s for s in bus.step_list(conn, sid) if s["lane_key"] == "spec_test_author"]) == 1


# ---------------------------------------------------------------------------
# 3. deterministic Python pre-computation bundle
# ---------------------------------------------------------------------------


def _git_project(tmp: Path, name: str, *, files: dict[str, str]) -> tuple[Path, str]:
    repo = tmp / name
    base_sha = init_repo(repo, files=files)
    return repo, base_sha


def _builder_step(conn, sid: str, repo: Path, base_sha: str, evidence_cmd: str) -> int:
    return bus.step_create(
        conn,
        sid,
        name="coder-1",
        role_profile="coder",
        lane_key="coder-1",
        work_packet={
            "objective": "Implement feature",
            "project_root": str(repo),
            "worktree_path": str(repo),
            "base_sha": base_sha,
            "allowed_paths": ["src/**", "tests/**"],
        },
        evidence_cmd=evidence_cmd,
    )


def _spec_probe_step(conn, sid: str, probe_path: str) -> int:
    return bus.step_create(
        conn,
        sid,
        name="spec_test_author",
        role_profile="researcher",
        lane_key="spec_test_author",
        work_packet={
            "role": "spec_test_author",
            "spec_test_author": True,
            "obligation_probe_path": probe_path,
        },
    )


def test_precompute_verify_bundle_collects_diff_tests_probe_and_roundtrips(env):
    conn, tmp = env.conn, env.tmp
    repo, base_sha = _git_project(
        tmp,
        "repo-clean",
        files={
            "src/app.py": "def value():\n    return 1\n",
            "tests/test_app.py": (
                "from pathlib import Path\n\n"
                "def test_app_exists():\n"
                "    assert Path('src/app.py').is_file()\n"
            ),
        },
    )
    # Builder edits: change implementation and append a new test (no deleted assertions).
    _write(repo / "src/app.py", "def value():\n    return 2\n")
    _write(
        repo / "tests/test_feature.py",
        "from pathlib import Path\n\n"
        "def test_new_behavior():\n"
        "    assert 'return 2' in Path('src/app.py').read_text()\n",
    )
    commit_all(repo, "builder implementation")

    scratch = tmp / "scope-scratch-pv"
    probe = _write(
        scratch / "obligation_probe.py",
        "import pathlib, sys\n"
        "root = pathlib.Path(sys.argv[1])\n"
        "text = (root / 'src' / 'app.py').read_text()\n"
        "if 'return 2' not in text:\n"
        "    print('PRECEDENCE/OBLIGATION VIOLATION: expected return 2')\n"
        "    sys.exit(4)\n"
        "print('all obligations pass')\n",
    )
    sid = "sw-pv-pre"
    scope = _scope(
        conn,
        sid,
        project_root=str(repo),
        loop_spec={"project_root": str(repo), "base_sha": base_sha, "scope_scratch": str(scratch)},
    )
    cmd = f'"{sys.executable}" -m pytest tests -q --tb=short -p no:cacheprovider'
    b_sid = _builder_step(conn, sid, repo, base_sha, cmd)
    s_sid = _spec_probe_step(conn, sid, str(probe))

    bundle = pv.precompute_verify_bundle(conn, scope, sid, b_sid, spec_step=s_sid)
    assert bundle.diff_stat.strip() and "src/app.py" in bundle.diff_stat
    assert "diff --git" in bundle.unified_diff and "+    return 2" in bundle.unified_diff
    assert "tests/test_feature.py" in bundle.unified_diff
    assert bundle.builder_test_cmd.strip()
    assert bundle.builder_test_rc == 0, bundle.builder_test_output
    assert "passed" in bundle.builder_test_output.lower()
    assert bundle.builder_tests_green is True
    assert bundle.obligation_script_path == str(probe)
    assert bundle.obligation_rc == 0, bundle.obligation_output
    assert "all obligations pass" in bundle.obligation_output
    assert bundle.has_obligation and bundle.obligation_green is True
    assert bundle.tamper_warnings == ()
    assert bundle.failures() == ()

    # JSON-safe packet round-trip preserves every frozen field.
    fields = pv.bundle_to_packet_fields(bundle)
    assert set(fields) == {
        "diff_stat",
        "unified_diff",
        "builder_test_cmd",
        "builder_test_rc",
        "builder_test_output",
        "obligation_script_path",
        "obligation_rc",
        "obligation_output",
        "tamper_warnings",
    }
    dumped = json.dumps(fields)
    roundtrip = pv.bundle_from_packet_fields(json.loads(dumped))
    assert roundtrip == bundle
    assert pv.bundle_to_packet_fields(roundtrip) == fields

    # Green bundle proceeds to the verifier (no short-circuit).
    decision = pv.short_circuit_retry_decision(bundle)
    assert decision["short_circuit"] is False and decision["retry"] is False
    assert decision["route"] == "verifier" and decision["verifier_needed"] is True


def test_precompute_short_circuits_clear_test_probe_and_tamper_outcomes(env):
    conn, tmp = env.conn, env.tmp

    # (a) failing obligation probe -> deterministic retry to builder.
    repo, base_sha = _git_project(
        tmp,
        "repo-probe-fail",
        files={
            "src/app.py": "def value():\n    return 2\n",
            "tests/test_app.py": "def test_ok():\n    assert True\n",
        },
    )
    _write(repo / "src/app.py", "def value():\n    return 3\n")
    commit_all(repo, "builder edit")
    scratch = tmp / "scope-scratch-pf"
    probe = _write(
        scratch / "obligation_probe.py",
        "import sys\nprint('PRECEDENCE VIOLATION: later limit error reported before earlier record error')\nsys.exit(3)\n",
    )
    sid = "sw-pv-pf"
    scope = _scope(conn, sid, project_root=str(repo), loop_spec={"base_sha": base_sha, "scope_scratch": str(scratch)})
    cmd = f'"{sys.executable}" -m pytest tests -q --tb=short -p no:cacheprovider'
    b_sid = _builder_step(conn, sid, repo, base_sha, cmd)
    s_sid = _spec_probe_step(conn, sid, str(probe))
    bundle = pv.precompute_verify_bundle(conn, scope, sid, b_sid, spec_step=s_sid)
    assert bundle.builder_test_rc == 0
    assert bundle.obligation_rc == 3
    assert "PRECEDENCE VIOLATION" in bundle.obligation_output
    assert any("obligation probe failed" in f for f in bundle.failures())
    decision = pv.short_circuit_retry_decision(bundle)
    assert decision["short_circuit"] is True and decision["retry"] is True
    assert decision["route"] == "builder" and decision["source"] == "obligation_probe"
    assert "PRECEDENCE VIOLATION" in decision["failure_text"]

    # (b) failing builder test -> deterministic retry with traceback text.
    repo2, base2 = _git_project(
        tmp,
        "repo-test-fail",
        files={
            "src/app.py": "def value():\n    return 1\n",
            "tests/test_app.py": (
                "from pathlib import Path\n\n"
                "def test_expects_two():\n"
                "    assert 'return 2' in Path('src/app.py').read_text()\n"
            ),
        },
    )
    # App change only (no test path in diff -> no tamper warning).
    _write(repo2 / "src/app.py", "def value():\n    return 3\n")
    commit_all(repo2, "wrong implementation")
    sid2 = "sw-pv-tf"
    scope2 = _scope(conn, sid2, project_root=str(repo2), loop_spec={"base_sha": base2})
    b_sid2 = _builder_step(conn, sid2, repo2, base2, cmd)
    bundle2 = pv.precompute_verify_bundle(conn, scope2, sid2, b_sid2)
    assert bundle2.builder_test_rc != 0
    assert bundle2.builder_test_output.strip()
    assert bundle2.obligation_script_path == "" and bundle2.obligation_rc is None
    assert bundle2.tamper_warnings == ()
    d2 = pv.short_circuit_retry_decision(bundle2)
    assert d2["short_circuit"] is True and d2["source"] == "builder_test"
    assert "Builder tests failed" in d2["failure_text"]

    # (c) tamper warning without deterministic failure -> verifier adjudicates.
    repo3, base3 = _git_project(
        tmp,
        "repo-tamper",
        files={
            "src/app.py": "def value():\n    return 1\n",
            "tests/test_app.py": (
                "from pathlib import Path\n\n"
                "def test_value():\n"
                "    text = Path('src/app.py').read_text()\n"
                "    assert 'return 1' in text\n"
            ),
        },
    )
    _write(repo3 / "src/app.py", "def value():\n    return 2\n")
    _write(
        repo3 / "tests/test_app.py",
        "from pathlib import Path\n\n"
        "def test_value():\n"
        "    text = Path('src/app.py').read_text()\n"
        "    assert 'return 2' in text\n"
        "    assert True\n",
    )
    commit_all(repo3, "builder edit with test change")
    sid3 = "sw-pv-tamper"
    scope3 = _scope(conn, sid3, project_root=str(repo3), loop_spec={"base_sha": base3})
    b_sid3 = _builder_step(conn, sid3, repo3, base3, cmd)
    bundle3 = pv.precompute_verify_bundle(conn, scope3, sid3, b_sid3)
    # Changing the assert line deletes one assertion in the diff -> tamper warning.
    assert bundle3.tamper_warnings, "expected test integrity warning"
    assert bundle3.builder_test_rc == 0
    d3 = pv.short_circuit_retry_decision(bundle3)
    assert d3["short_circuit"] is False and d3["route"] == "verifier"

    # (d) missing probe / missing candidate paths never raise.
    sid4 = "sw-pv-missing"
    scope4 = _scope(conn, sid4, project_root=str(tmp / "does-not-exist"))
    s4 = _spec_probe_step(conn, sid4, str(tmp / "no-probe-here" / "obligation_probe.py"))
    b4 = bus.step_create(
        conn, sid4, name="coder-x", role_profile="coder", lane_key="coder-x",
        work_packet={"objective": "x", "worktree_path": str(tmp / "missing-tree"), "base_sha": "0" * 40},
        evidence_cmd="",
    )
    bundle4 = pv.precompute_verify_bundle(conn, scope4, sid4, b4, spec_step=s4)
    assert bundle4.obligation_script_path == "" and bundle4.obligation_rc is None
    assert bundle4.builder_test_rc == -1
    assert pv.render_verify_bundle(bundle4) == ""
    assert pv.bundle_to_packet_fields(None)["builder_test_rc"] == -1


def test_render_verify_bundle_contains_compact_directive_and_transcripts():
    bundle = pv.bundle_from_packet_fields(
        {
            "diff_stat": "src/app.py | 4 ++--",
            "unified_diff": "diff --git a/src/app.py b/src/app.py\n-old\n+new\n",
            "builder_test_cmd": "pytest tests -q",
            "builder_test_rc": 0,
            "builder_test_output": "3 passed in 0.10s",
            "obligation_script_path": "/tmp/scratch/obligation_probe.py",
            "obligation_rc": 0,
            "obligation_output": "all 3 obligations hold",
            "tamper_warnings": [],
        }
    )
    text = pv.render_verify_bundle(bundle)
    assert "Precomputed Verify Bundle" in text
    assert "ALREADY EXECUTED IN PYTHON" in text
    assert "Do NOT re-read unchanged files" in text
    assert "do NOT re-run already-green test suites unless testing one uncovered edge hypothesis" in text
    assert "do NOT build massive secondary fuzzers when obligations are proven" in text
    assert "1-3 tool calls max" in text and "hive_submit(outcome=" in text
    assert "src/app.py | 4 ++--" in text and "+new" in text
    assert "3 passed in 0.10s" in text and "GREEN (rc=0)" in text
    assert "all 3 obligations hold" in text and "Obligation probe" in text
    assert len(text) < 4000


# ---------------------------------------------------------------------------
# 4. judge prompt pre-population, static gates preserved + prefix share
# ---------------------------------------------------------------------------


def _sample_bundle():
    return pv.bundle_from_packet_fields(
        {
            "diff_stat": "src/app.py | 2 +-\n1 file changed, 1 insertion(+), 1 deletion(-)",
            "unified_diff": (
                "diff --git a/src/app.py b/src/app.py\n"
                "--- a/src/app.py\n+++ b/src/app.py\n@@ -1,2 +1,2 @@\n"
                "-    return 1\n+    return 2\n"
            ),
            "builder_test_cmd": "pytest tests -q",
            "builder_test_rc": 0,
            "builder_test_output": "4 passed in 0.21s",
            "obligation_script_path": "/tmp/scratch/obligation_probe.py",
            "obligation_rc": 0,
            "obligation_output": "all obligations pass",
            "tamper_warnings": [],
        }
    )


def test_judge_prompt_prepopulates_bundle_after_static_gates_and_is_compact():
    obligations = auditor.extract_obligations(SPEC_CLI, source_name="SPEC.md")
    assert any(o["class"] == "ordering" for o in obligations)
    base_ctx = {
        "lane_key": "ver",
        "role": "verifier",
        "objective": SPEC_CLI,
        "is_blinded": True,
        "cwd": "/tmp/candidate",
        "obligations": obligations,
        "builders_in_round": 1,
    }
    static_sections = judge_packet.review_sections(dict(base_ctx))
    # Static sections are deterministic and identical across judge seats.
    other_seat = judge_packet.review_sections({**base_ctx, "lane_key": "ver-2", "role": "verifier"})
    assert static_sections == other_seat
    # Existing static gates remain intact and compact.
    assert judge_packet.OBLIGATION_FALSIFICATION_CLASSES
    assert len(judge_packet.OBLIGATION_FALSIFICATION_CLASSES) == 5
    joined_static = "\n\n".join(static_sections)
    assert "Obligation Falsification Matrix" in joined_static
    assert "Cohesion & Operability Checklist" in joined_static
    assert "Multi-violation precedence" in joined_static
    assert len(judge_packet.MULTI_VIOLATION_PRECEDENCE_RULE) < 260

    bundle = _sample_bundle()
    with_bundle = judge_packet.review_sections({**base_ctx, "precomputed_verify_bundle": bundle})
    # Static gates are byte-identical and come first; the dynamic bundle is appended last.
    assert with_bundle[: len(static_sections)] == static_sections
    assert len(with_bundle) == len(static_sections) + 1
    bundle_section = with_bundle[-1]
    assert bundle_section.startswith("Precomputed Verify Bundle — ALREADY EXECUTED IN PYTHON")
    assert "src/app.py | 2 +-" in bundle_section
    assert "+    return 2" in bundle_section
    assert "4 passed in 0.21s" in bundle_section
    assert "all obligations pass" in bundle_section
    assert "GREEN (rc=0)" in bundle_section
    assert "Do NOT re-read unchanged files" in bundle_section
    assert "1-3 tool calls max" in bundle_section
    assert "hive_submit(outcome=" in bundle_section
    assert len(bundle_section) < 3500

    # Alias key 'verify_bundle' and JSON field dict work too; full compose carries everything.
    alias_sections = judge_packet.review_sections(
        {**base_ctx, "verify_bundle": pv.bundle_to_packet_fields(bundle)}
    )
    assert alias_sections == with_bundle
    pkt = judge_packet.compose({**base_ctx, "precomputed_verify_bundle": bundle})
    assert "Obligation Falsification Matrix" in pkt
    assert "Precomputed Verify Bundle" in pkt
    idx_static = pkt.find("Obligation Falsification Matrix")
    idx_bundle = pkt.find("Precomputed Verify Bundle")
    assert 0 <= idx_static < idx_bundle
    assert "aligned" not in pkt  # sanity: no accidental placeholder text
    # Blinding contract preserved.
    assert "Maker summary" not in pkt


def test_sixteen_agents_keep_90_pct_shared_prefix_after_judge_edits(env):
    conn, tmp = env.conn, env.tmp
    proj = tmp / "proj-radix"
    (proj / "src").mkdir(parents=True, exist_ok=True)
    (proj / ".swarm" / "brain").mkdir(parents=True, exist_ok=True)
    for i in range(12):
        _write(proj / "src" / f"mod{i}.py", f"def handler_{i}(x):\n    return x + {i}\n")
    _write(proj / "README.md", "# Demo\n\nCall handler_0.\n")
    _write(proj / ".swarm" / "PINNED.md", "# PINNED\n- never break the public API\n")
    _write(proj / ".swarm" / "brain" / "NORTH_STAR.md", "# North Star\n- ship safe token rotation with tests\n")
    sid = "sw-pv-radix16"
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        owner_session="primary",
        tier="B",
        vision_anchor={
            "goal": "Ship secure auth",
            "constraints": "stay inside owned paths",
            "acceptance": "all checks pass",
        },
        scope_id=sid,
        loop_spec={"domain_profile": "software", "project_root": str(proj), "cwd": str(proj)},
    )
    radix.reset_radix_stats()
    texts = []
    for idx, role in enumerate(ROLES_16):
        st = bus.step_create(
            conn,
            sid,
            name=f"{role}-{idx}",
            role_profile=role,
            lane_key=f"{role}-{idx}",
            work_packet={
                "objective": f"Own lane {idx}: implement slice {idx} for {role} with evidence",
                "allowed_paths": [f"src/mod{idx % 12}.py"],
                "project_root": str(proj),
            },
        )
        texts.append(work_packet_mod.compile_work_packet(conn, sid, st, include_schemas=True))
    assert len(texts) == 16 and len(set(texts)) == 16
    share = radix.shared_prefix_share_pct(texts)
    assert share >= 90.0, f"16-agent prefix share {share}% < 90%"
    stats = radix.scope_prefix_stats(sid)
    assert stats["cross_agent_prefix_share_pct"] >= 90.0
    assert stats["prefill_tokens_saved"] > 0


# ---------------------------------------------------------------------------
# 5. multi-violation error precedence (obligation auditor)
# ---------------------------------------------------------------------------


SPEC_MULTI = (
    "Multi-violation error precedence: when an input violates two rules at once, validate "
    "records sequentially in input order and report the earliest violation; never pre-scan "
    "a later limit error out of order."
)


def test_multi_violation_error_precedence_guidance_and_probe(tmp_path):
    # Guidance is part of the obligation checklist and audit output (generic, no task keywords).
    assert "Multi-Violation Error Precedence" in auditor.MULTI_VIOLATION_PRECEDENCE_GUIDANCE
    assert any("Multi-Violation Error Precedence" in item for item in auditor.OBLIGATION_CHECKLIST)
    assert "pre-scanning" in auditor.MULTI_VIOLATION_PRECEDENCE_GUIDANCE
    for forbidden in ("SPECPIPE", "E_LIMIT", "E_RECORD", "FUZZYAPP"):
        assert forbidden not in auditor.MULTI_VIOLATION_PRECEDENCE_GUIDANCE
        assert forbidden not in auditor.OBLIGATION_CHECKLIST[-1]

    obligations = auditor.extract_obligations(SPEC_MULTI, source_name="SPEC.md")
    assert any(o["class"] == "ordering" for o in obligations)

    violating = tmp_path / "violating"
    _write(
        violating / "parse.py",
        "def parse_records(lines, limit):\n"
        "    if len(lines) > limit:\n"
        "        raise ValueError('too many records')\n"
        "    for idx, line in enumerate(lines, 1):\n"
        "        if not line.strip():\n"
        "            raise ValueError(f'malformed record on line {idx}')\n"
        "    return lines\n",
    )
    report = auditor.audit(violating, SPEC_MULTI, run_readme=False)
    assert report["verdict"] == "FAIL"
    assert any("Multi-Violation Error Precedence" in item for item in report["obligation_checklist"])
    hit = next((f for f in report["findings"] if f.get("probe") == "multi_violation_precedence"), None)
    assert hit is not None, report["findings"]
    assert hit["class"] == "ordering" and hit["file"] == "parse.py" and hit["line"] == 2
    assert "pre-scanned" in hit["detail"] or "pre-scan" in hit["detail"]
    probe = next((p for p in report["probes"] if p.get("name") == "multi_violation_precedence"), {})
    assert probe.get("executed") is True and probe.get("ok") is False and probe.get("checks", 0) >= 1

    fixed = tmp_path / "fixed"
    _write(
        fixed / "parse.py",
        "def parse_records(lines, limit):\n"
        "    out = []\n"
        "    for idx, line in enumerate(lines, 1):\n"
        "        if not line.strip():\n"
        "            return {'error': 'malformed', 'line': idx}\n"
        "        out.append(line)\n"
        "        if len(out) > limit:\n"
        "            return {'error': 'limit'}\n"
        "    return {'ok': True, 'records': out}\n",
    )
    report_fixed = auditor.audit(fixed, SPEC_MULTI, run_readme=False)
    assert report_fixed["verdict"] == "PASS", report_fixed["findings"]
    probe_fixed = next((p for p in report_fixed["probes"] if p.get("name") == "multi_violation_precedence"), {})
    assert probe_fixed.get("executed") is True and probe_fixed.get("ok") is True

    # Judge packet surfaces the precedence line whenever obligations exist.
    pkt = judge_packet.compose(
        {"lane_key": "v", "role": "verifier", "objective": SPEC_MULTI, "obligations": obligations}
    )
    assert "multi-violation precedence" in pkt.lower()


# ---------------------------------------------------------------------------
# 6. _bus/verification.py wiring
# ---------------------------------------------------------------------------


def test_verifier_obligation_packet_wires_precomputed_bundle_and_gate(env):
    conn, tmp = env.conn, env.tmp
    sid = "sw-pv-verify"
    scope = _scope(conn, sid, project_root=str(tmp))
    assert scope.get("scope_id") == sid

    failing = pv.bundle_from_packet_fields(
        {
            "diff_stat": "src/app.py | 2 +-",
            "unified_diff": "diff --git a/src/app.py b/src/app.py\n+bad\n",
            "builder_test_cmd": "pytest tests -q",
            "builder_test_rc": 1,
            "builder_test_output": "1 failed",
            "obligation_script_path": "/tmp/scratch/obligation_probe.py",
            "obligation_rc": 2,
            "obligation_output": "PRECEDENCE VIOLATION",
            "tamper_warnings": [],
        }
    )
    meta = bus.verifier_obligation_packet(
        conn, sid, [{"objective": SPEC_MULTI}], builders_in_round=1, precomputed_bundle=failing
    )
    assert meta["obligation_falsification"] is True and meta["cohesion_checklist"] is True
    assert meta["precomputed_verify_bundle"]["builder_test_rc"] == 1
    assert meta["precomputed_verify_bundle"]["obligation_rc"] == 2
    assert meta["precomputed_summary"]["has_builder_tests"] is True
    assert meta["precomputed_summary"]["builder_tests_green"] is False
    assert meta["precomputed_summary"]["obligation_green"] is False
    assert meta["precomputed_summary"]["failures"]
    findings = meta.get("obligation_findings") or []
    assert findings and any("builder tests failed" in str(f.get("falsifier")) for f in findings)
    assert any("obligation probe failed" in str(f.get("falsifier")) for f in findings)
    gate = bus.obligation_falsification_gate({"obligation_findings": findings})
    assert gate["ok"] is False and gate["falsifiers"]

    green = pv.bundle_from_packet_fields(
        {
            "diff_stat": "src/app.py | 2 +-",
            "unified_diff": "diff --git a/src/app.py b/src/app.py\n+good\n",
            "builder_test_cmd": "pytest tests -q",
            "builder_test_rc": 0,
            "builder_test_output": "3 passed",
            "obligation_script_path": "/tmp/scratch/obligation_probe.py",
            "obligation_rc": 0,
            "obligation_output": "all obligations pass",
            "tamper_warnings": [],
        }
    )
    meta_ok = bus.verifier_obligation_packet(
        conn, sid, [{"objective": SPEC_MULTI}], builders_in_round=1, precomputed_bundle=green
    )
    assert meta_ok["precomputed_summary"]["builder_tests_green"] is True
    assert meta_ok["precomputed_summary"]["obligation_green"] is True
    assert meta_ok["precomputed_summary"]["failures"] == []
    assert not meta_ok.get("obligation_findings")
    assert bus.obligation_falsification_gate({"obligation_findings": meta_ok.get("obligation_findings") or []})["ok"] is True

    # Existing PASS semantics / verification gate remain intact for a normal packet.
    plain = bus.verifier_obligation_packet(conn, sid, [{"objective": SPEC_MULTI}], builders_in_round=1)
    assert "precomputed_verify_bundle" not in plain
    assert bus.obligation_falsification_gate({"checks": ["pytest"]})["ok"] is True
    assert bus.obligation_falsification_gate({"obligation_findings": [{"file": "x.py", "line": 3, "detail": "bad"}]})["ok"] is False
    qa = bus.scope_qa_gate(conn, sid)
    assert isinstance(qa, dict) and "ok" in qa
