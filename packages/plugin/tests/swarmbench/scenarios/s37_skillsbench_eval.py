"""Row 37 — Wave 28.17 SkillsBench discipline, L3 linter, crystallize and /swarm eval.

Every path runs through the real plugin modules and the real ``/swarm`` command handler
registered on the room's host context:

* surgical top-2 skill routing via the public ``tools.skills_tool`` seam (or the
  ``$HERMES_HOME/skills`` fallback), with ``max_auto_skills=0`` meaning unlimited;
* the L3 executable-example linter rejecting an example-free prose essay while accepting a
  concrete, runnable skill;
* ``/swarm crystallize`` exporting an agentskills.io-ready directory that round-trips the L3
  linter, and refusing to write a prose-only body;
* ``/swarm eval`` paired ``with-skill vs no-skill`` and ``model A vs mode B`` receipts, plus a
  real ``evidence_cmd`` ablation whose arm environment is observed by a subprocess.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from _kit import load

from ..harness import git, write_text
from .base import Case, Scenario, as_json

router = load("_spaces.skill_router")
crystallizer = load("_spaces.crystallizer")
paired_eval = load("_oracles.paired_eval")
commands = load("commands")

PROSE_SKILL = """---
name: prose-only
description: A skill made only of prose essays.
---
# Prose Only

This skill explains concepts in long paragraphs. It never shows a concrete command.

## Concepts

Some abstract text about architecture and design philosophy.

## Guidance

More abstract text with no input or output shapes.

## More Guidance

Still more prose, and no anti-patterns anywhere.

## Yet More Guidance

An essay that keeps going without a single runnable example.
"""

GOOD_RUNNABLE_SKILL = """---
name: quick-check
description: Run a quick test check.
---
## Run It

$ python -m pytest -q

Input: repository checkout path

Output: pytest exit status and failure summary

## Anti-patterns

- **Anti-pattern**: editing tests to make them pass
"""


def _settle(room, case: Case) -> None:
    with room.conn:
        for step in room.step_rows():
            role = str(step.get("role_profile") or "").lower()
            if role in ("coordinator", "verifier"):
                continue
            if str(step.get("status") or "") != "done":
                room.conn.execute(
                    "UPDATE steps SET status='done' WHERE scope_id=? AND step_id=?",
                    (room.scope_id, step["step_id"]),
                )
    room.conn.commit()
    verifier = next(
        (
            s
            for s in room.step_rows()
            if str(s.get("role_profile") or "").lower() == "verifier"
            and str(s.get("status") or "") != "done"
        ),
        None,
    )
    if verifier:
        room.lane(str(verifier["name"]), role="verifier")
        passed = room.submit(
            str(verifier["name"]),
            verdict="PASS",
            target="coder-1",
            summary="SkillsBench eval receipts and crystallized skill verified",
            evidence=["README.md"],
        )
        case.check("verifier_verdict_recorded", bool(passed.get("ok")), as_json(passed)[:300])


def run(room, case: Case) -> None:
    write_text(room.project, "README.md", "# checkout\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")
    room.launch("Ship the skills benchmark surface", paths=["README.md"], profile="P5")

    # ── surgical top-2 routing over the $HERMES_HOME/skills fallback catalog ──
    seeds = {
        "pytest-runner": "Run pytest test suites and triage failing tests",
        "git-pr": "Open GitHub pull requests and review diffs",
        "docs-writer": "Write release notes and markdown documentation",
        "sql-tuning": "Optimize Postgres SQL queries and indexes",
    }
    for name, desc in seeds.items():
        write_text(room.home, f"skills/{name}/SKILL.md", f"---\nname: {name}\ndescription: {desc}\n---\n# {name}\n")
    old_skills_tool = router._skills_tool
    router._skills_tool = lambda: None  # exercise the documented $HERMES_HOME scan
    try:
        task = "fix failing pytest tests and open a github pull request with release notes"
        routed = router.route_task(task)
        case.extras["route"] = {
            "names": routed.get("names"),
            "omitted": routed.get("omitted"),
            "candidates_matched": routed.get("candidates_matched"),
            "source": routed.get("source"),
        }
        case.check("router_ok", bool(routed.get("ok")), as_json(routed)[:300])
        case.check("router_uses_hermes_home_fallback", routed.get("source") == "fallback", str(routed.get("source")))
        case.check("router_returns_top_two", len(routed.get("names") or []) == 2, as_json(routed.get("names")))
        case.check("router_top_is_pytest_runner", (routed.get("names") or [""])[0] == "pytest-runner", as_json(routed.get("names")))
        case.check("router_omits_third_candidate", routed.get("omitted") == ["docs-writer"], as_json(routed.get("omitted")))
        case.check("router_counted_three_matches", int(routed.get("candidates_matched") or 0) == 3, str(routed.get("candidates_matched")))
        unlimited = router.route_task(task, max_auto_skills=0)
        case.check("router_zero_is_unlimited", bool(unlimited.get("unlimited")) and len(unlimited.get("names") or []) == 3, as_json(unlimited.get("names")))
        case.check("router_zero_omits_nothing", unlimited.get("omitted") == [], as_json(unlimited.get("omitted")))
        case.check("router_resolve_zero_preserved", router.resolve_max_auto_skills(0) == 0 and router.resolve_max_auto_skills("0") == 0, "0 preserved")
        unsafe = router.resolve_skill_path("../etc/passwd")
        case.check("router_refuses_traversal", unsafe.get("ok") is False and unsafe.get("code") == "unsafe_skill_name", as_json(unsafe)[:300])
        resolved = router.resolve_skill_path("pytest-runner")
        case.check("router_resolves_fallback_path", bool(resolved.get("ok")) and Path(str(resolved.get("path"))).is_file(), as_json(resolved)[:300])
    finally:
        router._skills_tool = old_skills_tool

    # ── L3 executable-example linter ─────────────────────────────────────────
    bad_lint = crystallizer.lint_skill_markdown(PROSE_SKILL)
    case.extras["lint"] = {"bad": bad_lint.get("error_codes"), "level": bad_lint.get("level")}
    case.check("l3_rejects_prose_skill", bad_lint.get("ok") is False and "missing_executable_example" in (bad_lint.get("error_codes") or []), as_json(bad_lint.get("error_codes")))
    case.check("l3_prose_has_io_and_antipattern_errors", {"missing_io_shape", "missing_anti_patterns"} <= set(bad_lint.get("error_codes") or []), as_json(bad_lint.get("error_codes")))
    case.check("l3_prose_is_l2", bad_lint.get("level") == "L2", str(bad_lint.get("level")))
    good_lint = crystallizer.lint_skill_markdown(GOOD_RUNNABLE_SKILL)
    case.check("l3_accepts_runnable_skill", good_lint.get("ok") is True and good_lint.get("level") == "L3", as_json(good_lint)[:400])
    case.check("l3_accepts_prompt_example_io_and_antipattern", bool(good_lint.get("has_executable_example")) and bool(good_lint.get("has_io_shape")) and bool(good_lint.get("has_anti_patterns")), as_json(good_lint)[:300])
    rendered = crystallizer.render_skill_md(
        name="deploy-helper",
        description="Deploy the service with kubectl and verify the rollout.",
        example="kubectl apply -f deploy.yaml && kubectl rollout status deploy/app",
        input_shape="service name and manifest path",
        output_shape="rollout status JSON plus evidence log",
        anti_patterns=["Do not skip the rollout status check"],
        steps=["Apply the manifest"],
    )
    rendered_lint = crystallizer.lint_skill_markdown(rendered)
    case.check("l3_accepts_rendered_skill", rendered_lint.get("ok") is True and rendered_lint.get("level") == "L3", as_json(rendered_lint.get("error_codes")))

    # ── /swarm crystallize through the real command handler ──────────────────
    handler = room.ctx.commands["swarm"]["fn"]
    crystallized = handler(
        'crystallize deploy-helper --out skills --description "Deploy the service with kubectl and verify the rollout." '
        '--example "kubectl apply -f deploy.yaml && kubectl rollout status deploy/app" '
        '--input-shape "manifest path" --output-shape "rollout status" '
        '--anti-pattern "Do not skip the rollout status check"',
        session_id=room.owner,
    )
    case.extras["crystallize"] = crystallized[:300]
    case.check("crystallize_command_acknowledged", crystallized.startswith("Crystallized skill · deploy-helper"), crystallized[:300])
    dest = room.project / "skills" / "deploy-helper"
    case.check("crystallize_exported_skill_md", (dest / "SKILL.md").is_file(), str(dest))
    lint_dir = crystallizer.lint_skill_dir(dest)
    case.check("crystallized_directory_passes_l3", lint_dir.get("ok") is True and lint_dir.get("level") == "L3", as_json(lint_dir)[:300])
    prose_out = room.tmp / "prose-skills"
    rejected = crystallizer.crystallize("prose-only", description="A skill made only of prose essays.", body=PROSE_SKILL, out_root=prose_out)
    case.check("crystallize_rejects_prose_and_writes_nothing", rejected.get("ok") is False and not (prose_out / "prose-only").exists(), as_json(rejected)[:300])

    # ── /swarm eval: paired with-skill vs no-skill and solo vs parallel ──────
    receipts = room.tmp / "eval-receipts"

    def _runner(spec: dict) -> dict:
        if spec.get("mode") == "parallel":
            return {"passed": True, "turns": 2, "tokens": 600, "seconds": 0.5, "critical_steps": 2}
        if spec.get("mode") == "solo":
            return {"passed": True, "turns": 4, "tokens": 1000, "seconds": 1.0, "critical_steps": 4}
        if spec.get("arm") == "with_skill":
            return {"passed": True, "turns": 3, "tokens": 800, "seconds": 1.2, "critical_steps": 2}
        return {"passed": False, "turns": 5, "tokens": 1200, "seconds": 2.0, "critical_steps": 4}

    old_runner = commands._eval_runner
    commands._eval_runner = lambda: _runner
    try:
        skill_out = handler(f"eval --compare-skill deploy-helper --receipts-dir {receipts}", session_id=room.owner)
        case.check("eval_skill_receipt_paired", "Without Skill" in skill_out and "With Skill" in skill_out, skill_out[:400])
        case.check("eval_skill_promotes", "verdict=promote" in skill_out, skill_out[-300:])
        modes_out = handler(
            f"eval --compare-modes solo,parallel --receipts-dir {receipts} --json",
            session_id=room.owner,
        )
        try:
            modes_payload = json.loads(modes_out)
        except Exception:
            modes_payload = {}
        case.extras["eval_modes"] = {
            "ok": modes_payload.get("ok"),
            "winner": modes_payload.get("winner"),
            "kind": modes_payload.get("kind"),
        }
        case.check("eval_modes_receipt_ok", modes_payload.get("ok") is True and modes_payload.get("kind") == "modes", modes_out[:300])
        case.check("eval_modes_arms_solo_and_parallel", set((modes_payload.get("arms") or {}).keys()) == {"solo", "parallel"}, as_json(list((modes_payload.get("arms") or {}).keys())))
        case.check("eval_modes_winner_parallel", modes_payload.get("winner") == "parallel", str(modes_payload.get("winner")))
        listed = handler(f"eval --list --receipts-dir {receipts}", session_id=room.owner)
        case.check("eval_receipts_persisted_and_listed", "Eval receipts · 2" in listed and len(list(receipts.glob("*.json"))) == 2, listed[:300])
    finally:
        commands._eval_runner = old_runner

    # Real evidence_cmd: the subprocess sees the active-skill arm environment.
    py = str(sys.executable).replace("\\", "/")
    probe_cmd = (
        f'"{py}" -c "import os,sys; '
        "sys.exit(0 if os.environ.get('HERMES_SWARM_ACTIVE_SKILL') == 'demo-skill' "
        "and os.environ.get('HERMES_SWARM_SKILL_COUNT') == '1' else 1)\""
    )
    real = paired_eval.compare_skill("demo-skill", evidence_cmd=probe_cmd, cwd=str(room.project), runs=1)
    case.extras["evidence_cmd"] = {
        "ok": real.get("ok"),
        "without": (real.get("arms") or {}).get("without_skill", {}).get("pass_rate"),
        "with": (real.get("arms") or {}).get("with_skill", {}).get("pass_rate"),
        "verdict": real.get("verdict"),
    }
    case.check("paired_eval_real_evidence_cmd_ok", real.get("ok") is True, as_json(real)[:300])
    case.check("paired_eval_arms_differ_by_skill_env", (real.get("arms") or {}).get("without_skill", {}).get("pass_rate") == 0.0 and (real.get("arms") or {}).get("with_skill", {}).get("pass_rate") == 1.0, as_json(real.get("arms"))[:400])
    case.check("paired_eval_promotes_winning_skill", real.get("verdict") == "promote" and real.get("promote") is True, str(real.get("verdict")))

    _settle(room, case)


SCENARIO = Scenario(
    number=37,
    title="SkillsBench discipline: top-2 routing, L3 executable linter, crystallize export and paired /swarm eval receipts",
    row="Wave 28.17 SkillsBench discipline & /swarm eval (surgical top-2 routing, L3 executable-example linter, crystallize agentskills.io export, paired with-skill vs no-skill & mode A vs mode B receipts)",
    kind="git",
    run=run,
    profile="P5",
    strict_close=True,
)
