"""Wave 28.17 — ``SkillsBench`` skill engineering, L3 linter, crystallize & ``/swarm eval``.

Hermetic tests: temp ``HERMES_HOME``/dirs, fake public ``tools.skills_tool``, injected
arm runners and deterministic shell evidence commands. Zero LLM/network calls.

| behaviour | test |
|---|---|
| surgical top-2 routing via public ``tools.skills_tool.find_all_skills`` | ``test_router_uses_public_skills_tool_and_returns_top_two`` |
| ``max_auto_skills=0`` is unlimited/manual; config/env parsing and clamping | ``test_max_auto_skills_zero_is_unlimited_and_config_parsing`` |
| traversal refusal via ``skill_lookup_path_error`` + ``locate_skill`` resolution | ``test_router_refuses_traversal_and_resolves_via_locate_skill`` |
| discovery falls back to ``$HERMES_HOME/skills`` scan when the host API is absent | ``test_router_falls_back_to_hermes_home_scan`` |
| L3 linter rejects example-free prose essays and accepts executable skills | ``test_l3_linter_rejects_prose_essay_and_accepts_executable_skill`` |
| prompt-line examples, label I/O shapes and anti-pattern labels pass L3 | ``test_l3_linter_accepts_prompt_command_and_labeled_io`` |
| section overflow / long descriptions are warnings, not errors | ``test_l3_linter_warns_on_section_overflow_and_long_description`` |
| ``/swarm crystallize`` exports an agentskills.io-ready directory with support files | ``test_crystallize_exports_agentskills_ready_directory`` |
| crystallize promotion gate blocks regressions and requires baseline evidence | ``test_crystallize_promotion_gate_blocks_regressions`` |
| crystallize rejects a prose-only body and writes nothing | ``test_crystallize_rejects_prose_body_without_writing`` |
| export of an existing skill copies references/scripts/templates | ``test_export_skill_dir_copies_support_files`` |
| paired eval produces a without-skill vs with-skill receipt | ``test_paired_eval_skill_receipt_with_injected_runner`` |
| paired eval produces a solo vs parallel receipt with critical-steps speedup | ``test_paired_eval_modes_receipt_solo_vs_parallel`` |
| default executor runs a deterministic ``evidence_cmd`` against arm env | ``test_paired_eval_real_evidence_cmd_distinguishes_arm_env`` |
| receipts persist under ``receipts_dir`` and list newest-first | ``test_paired_eval_saves_and_lists_receipts`` |
| invalid inputs and raising runners fail safe | ``test_paired_eval_and_gate_fail_safe`` |
"""

from __future__ import annotations

import json
import re
import sys
import types
from pathlib import Path

import pytest

from _kit import load

router = load("_spaces.skill_router")
crystallizer = load("_spaces.crystallizer")
paired_eval = load("_oracles.paired_eval")


# ── fixtures / helpers ────────────────────────────────────────────────────────
SKILLS = [
    {"name": "pytest-runner", "description": "Run pytest test suites and triage failing tests", "category": "testing"},
    {"name": "git-pr", "description": "Open GitHub pull requests and review diffs", "category": "git"},
    {"name": "docs-writer", "description": "Write release notes and markdown documentation", "category": "docs"},
    {"name": "sql-tuning", "description": "Optimize Postgres SQL queries and indexes", "category": "data"},
]
TASK = "fix failing pytest tests and open a github pull request with release notes"


def _install_fake_skills_tool(monkeypatch, skills, locate_paths=None):
    """Install a fake public ``tools.skills_tool`` module (host API seam)."""
    pkg = types.ModuleType("tools")
    pkg.__path__ = []
    mod = types.ModuleType("tools.skills_tool")

    def find_all_skills(*, skip_disabled=False):
        return [dict(s) for s in skills]

    def skill_lookup_path_error(name):
        if not isinstance(name, str):
            return "Skill name must be a string."
        if ".." in name or name.startswith("/") or re.match(r"^[A-Za-z]:", name):
            return "Skill name cannot contain '..' path traversal components."
        return None

    def locate_skill(name, local_category_name, roots):
        target = (locate_paths or {}).get(name)
        if not target:
            return (json.dumps({"ok": False, "error": f"Skill '{name}' not found."}), None, None)
        path = Path(target)
        return (None, path.parent, path)

    def skill_search_dirs():
        root = Path("/tmp/hermes-skills")
        return ([(0, root)], root)

    mod.find_all_skills = find_all_skills
    mod.skill_lookup_path_error = skill_lookup_path_error
    mod.locate_skill = locate_skill
    mod.skill_search_dirs = skill_search_dirs
    monkeypatch.setitem(sys.modules, "tools", pkg)
    monkeypatch.setitem(sys.modules, "tools.skills_tool", mod)
    return mod


def _good_skill_md(**overrides):
    kwargs = dict(
        name="deploy-helper",
        description="Deploy the service with kubectl and verify the rollout.",
        example="kubectl apply -f deploy.yaml && kubectl rollout status deploy/app",
        input_shape="service name and manifest path",
        output_shape="rollout status JSON plus evidence log",
        anti_patterns=["Do not skip the rollout status check", "Never deploy without a health check"],
        steps=["Apply the manifest", "Wait for the rollout to finish"],
        tags=["deploy"],
    )
    kwargs.update(overrides)
    return crystallizer.render_skill_md(**kwargs)


# ── surgical skill router ─────────────────────────────────────────────────────
def test_router_uses_public_skills_tool_and_returns_top_two(monkeypatch):
    _install_fake_skills_tool(monkeypatch, SKILLS)
    result = router.route_task(TASK)
    assert result["ok"] is True
    assert result["source"] == "skills_tool"
    assert result["max_auto_skills"] == 2
    assert result["unlimited"] is False
    assert result["names"] == ["pytest-runner", "git-pr"]
    assert result["candidates_matched"] == 3
    assert result["omitted"] == ["docs-writer"]
    assert result["catalog_size"] == 4
    scores = [s["score"] for s in result["skills"]]
    assert scores == sorted(scores, reverse=True)
    assert all(s["score"] > 0 and s["reason"] for s in result["skills"])
    hint = router.format_route_hint(result)
    assert "top 2 of 3" in hint and "pytest-runner" in hint
    # Meta skills are never recommended to workers even if the host lists them.
    _install_fake_skills_tool(monkeypatch, SKILLS + [{"name": "swarm", "description": "swarm orchestration"}])
    assert "swarm" not in router.route_task(TASK)["names"]


def test_max_auto_skills_zero_is_unlimited_and_config_parsing(monkeypatch):
    _install_fake_skills_tool(monkeypatch, SKILLS)
    unlocked = router.route_task(TASK, max_auto_skills=0)
    assert unlocked["names"] == ["pytest-runner", "git-pr", "docs-writer"]
    assert unlocked["unlimited"] is True
    assert unlocked["omitted"] == []

    assert router.resolve_max_auto_skills(3) == 3
    assert router.resolve_max_auto_skills(0) == 0
    assert router.resolve_max_auto_skills("0") == 0
    assert router.resolve_max_auto_skills(99) == router.MAX_AUTO_SKILLS_CAP
    assert router.resolve_max_auto_skills(-4) == router.DEFAULT_MAX_AUTO_SKILLS
    assert router.resolve_max_auto_skills("nonsense") == router.DEFAULT_MAX_AUTO_SKILLS
    assert router.resolve_max_auto_skills(True) == router.DEFAULT_MAX_AUTO_SKILLS
    assert router.resolve_max_auto_skills(config={"skills": {"max_auto_skills": 5}}) == 5
    assert router.resolve_max_auto_skills(config={"max_auto_skills": 1}) == 1
    monkeypatch.setenv("HERMES_SWARM_MAX_AUTO_SKILLS", "0")
    assert router.resolve_max_auto_skills() == 0
    assert router.resolve_max_auto_skills(config={"max_auto_skills": 4}) == 4
    # Explicit argument wins over config and env.
    assert router.resolve_max_auto_skills(2, config={"max_auto_skills": 4}) == 2


def test_router_refuses_traversal_and_resolves_via_locate_skill(monkeypatch, tmp_path):
    skill_dir = tmp_path / "pytest-runner"
    skill_dir.mkdir()
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text(_good_skill_md(name="pytest-runner"), encoding="utf-8")
    _install_fake_skills_tool(monkeypatch, SKILLS, locate_paths={"pytest-runner": skill_md})

    bad = router.resolve_skill_path("../etc/passwd")
    assert bad["ok"] is False and bad["code"] == "unsafe_skill_name"
    bad_abs = router.resolve_skill_path("/etc/passwd")
    assert bad_abs["ok"] is False and bad_abs["code"] == "unsafe_skill_name"
    missing = router.resolve_skill_path("does-not-exist")
    assert missing["ok"] is False and missing["code"] == "skill_not_found"
    ok = router.resolve_skill_path("pytest-runner")
    assert ok["ok"] is True
    assert ok["source"] == "skills_tool"
    assert Path(ok["path"]) == skill_md


def test_router_falls_back_to_hermes_home_scan(monkeypatch, tmp_path):
    monkeypatch.setattr(router, "_skills_tool", lambda: None)
    home = tmp_path / "hermes_home"
    skill_dir = home / "skills" / "deploy-helper"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: deploy-helper\ndescription: Deploy services to staging with kubectl\n---\n# Deploy\n",
        encoding="utf-8",
    )
    nested = home / "skills" / "data" / "db-migrate"
    nested.mkdir(parents=True)
    (nested / "SKILL.md").write_text(
        "---\nname: db-migrate\ndescription: Run database migrations safely\n---\n# Migrate\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_HOME", str(home))
    result = router.route_task("deploy the service to staging with kubectl")
    assert result["ok"] is True
    assert result["source"] == "fallback"
    assert result["names"] == ["deploy-helper"]
    resolved = router.resolve_skill_path("deploy-helper")
    assert resolved["ok"] is True and resolved["source"] == "fallback"
    assert Path(resolved["path"]) == skill_dir / "SKILL.md"
    unsafe = router.resolve_skill_path("../../escape")
    assert unsafe["ok"] is False and unsafe["code"] == "unsafe_skill_name"
    # Empty task routes nothing (no dilution) and still succeeds.
    empty = router.route_task("")
    assert empty["ok"] is True and empty["skills"] == []


# ── L3 executable linter ──────────────────────────────────────────────────────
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


def test_l3_linter_rejects_prose_essay_and_accepts_executable_skill():
    bad = crystallizer.lint_skill_markdown(PROSE_SKILL)
    assert bad["ok"] is False
    assert "missing_executable_example" in bad["error_codes"]
    assert "missing_io_shape" in bad["error_codes"]
    assert "missing_anti_patterns" in bad["error_codes"]
    assert "too_many_sections" in bad["warning_codes"]
    assert bad["level"] == "L2"

    good = crystallizer.lint_skill_markdown(_good_skill_md())
    assert good["ok"] is True
    assert good["level"] == "L3"
    assert good["error_codes"] == []
    assert good["section_count"] == 3
    assert good["has_executable_example"] is True
    assert good["has_io_shape"] is True
    assert good["has_anti_patterns"] is True
    assert good["executable_examples"] >= 1

    # Frontmatter is mandatory.
    no_fm = crystallizer.lint_skill_markdown("# No frontmatter\n\n## Run\n$ python -m pytest -q\n")
    assert no_fm["ok"] is False
    assert "missing_frontmatter" in no_fm["error_codes"]


def test_l3_linter_accepts_prompt_command_and_labeled_io():
    text = """---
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
    lint = crystallizer.lint_skill_markdown(text)
    assert lint["ok"] is True, lint
    assert lint["level"] == "L3"
    assert lint["has_executable_example"] is True
    assert lint["has_io_shape"] is True
    assert lint["has_anti_patterns"] is True
    assert lint["section_count"] == 2


def test_l3_linter_warns_on_section_overflow_and_long_description():
    long_desc = "Deploy the service " + ("with careful verification " * 15)
    text = _good_skill_md(description=long_desc.strip()) + "\n## Extra\nDetail.\n\n## Even More\nDetail.\n"
    lint = crystallizer.lint_skill_markdown(text)
    assert lint["ok"] is True
    assert "too_many_sections" in lint["warning_codes"]
    assert "description_not_concise" in lint["warning_codes"]
    assert lint["section_count"] == 5
    assert lint["level"] == "L3"

    # Bad slug names fail the standard.
    bad_name = _good_skill_md().replace("name: deploy-helper", "name: Deploy_Helper", 1)
    assert "invalid_name" in crystallizer.lint_skill_markdown(bad_name)["error_codes"]


# ── crystallize: agentskills.io export + promotion gate ───────────────────────
def test_crystallize_exports_agentskills_ready_directory(tmp_path):
    out_root = tmp_path / "skills"
    result = crystallizer.crystallize(
        "Deploy Helper",
        description="Deploy the service with kubectl and verify the rollout.",
        out_root=out_root,
        example="kubectl apply -f deploy.yaml && kubectl rollout status deploy/app",
        input_shape="service name and manifest path",
        output_shape="rollout status JSON and evidence log",
        anti_patterns=["Do not skip the rollout status check", "Never deploy without a health check"],
        steps=["Apply the manifest", "Wait for the rollout to finish"],
        references={"checklist.md": "# Checklist\n- health check\n"},
        scripts={"verify.sh": "#!/bin/sh\nkubectl rollout status deploy/app\n"},
        templates={"report.md": "# Report\n{{summary}}\n"},
    )
    assert result["ok"] is True, result
    assert result["name"] == "deploy-helper"
    assert result["export_format"] == "agentskills.io"
    assert result["standard"] == "L3"
    assert result["lint"]["ok"] is True
    assert result["promoted"] is False
    assert "no_baseline_evidence" in result["gate"]["reasons"]
    dest = Path(result["path"])
    assert dest == out_root / "deploy-helper"
    assert result["files"] == [
        "SKILL.md",
        "references/checklist.md",
        "scripts/verify.sh",
        "templates/report.md",
    ]
    for rel in result["files"]:
        assert (dest / rel).is_file()
    text = (dest / "SKILL.md").read_text(encoding="utf-8")
    assert text.startswith("---\nname: deploy-helper\n")
    assert "description: Deploy the service with kubectl" in text
    assert "kubectl rollout status deploy/app" in text
    assert "Anti-patterns" in text
    # Round-trip: exported directory passes the same L3 linter.
    lint_dir = crystallizer.lint_skill_dir(dest)
    assert lint_dir["ok"] is True and lint_dir["level"] == "L3"
    # Unsafe support paths are rejected, never written.
    unsafe = crystallizer.crystallize(
        "Deploy Helper",
        description="Deploy the service with kubectl and verify the rollout.",
        out_root=out_root,
        example="kubectl rollout status deploy/app",
        input_shape="manifest",
        output_shape="status",
        anti_patterns=["Do not skip rollout status"],
        references={"../escape.md": "nope"},
    )
    assert unsafe["ok"] is True
    assert "references/../escape.md" not in unsafe["files"]
    assert any("unsafe references path" in p for p in unsafe["problems"])
    assert not (out_root / "escape.md").exists()


def test_crystallize_promotion_gate_blocks_regressions(tmp_path):
    common = dict(
        description="Deploy the service with kubectl and verify the rollout.",
        out_root=tmp_path / "skills",
        example="kubectl rollout status deploy/app",
        input_shape="manifest path",
        output_shape="rollout status",
        anti_patterns=["Do not skip the rollout status check"],
    )
    improved = crystallizer.crystallize(
        "deploy-helper",
        baseline={"pass_rate": 0.5, "turns": 10},
        candidate={"pass_rate": 0.75, "turns": 7},
        **common,
    )
    assert improved["ok"] is True
    assert improved["promoted"] is True
    assert improved["gate"]["promote"] is True
    assert improved["gate"]["regressed"] is False

    regressed = crystallizer.crystallize(
        "deploy-helper",
        baseline={"pass_rate": 0.5, "turns": 10},
        candidate={"pass_rate": 0.25, "turns": 12},
        **common,
    )
    assert regressed["ok"] is True  # exported for review...
    assert regressed["promoted"] is False  # ...but never auto-activated
    assert regressed["gate"]["regressed"] is True
    assert "pass_rate_regressed:0.5->0.25" in regressed["gate"]["reasons"]
    assert "turns_regressed:10->12" in regressed["gate"]["reasons"]

    forced = crystallizer.crystallize(
        "deploy-helper",
        baseline={"pass_rate": 0.5, "turns": 10},
        candidate={"pass_rate": 0.25, "turns": 12},
        force_promote=True,
        **common,
    )
    assert forced["promoted"] is False
    assert any("manual_override_refused:regression" in r for r in forced["gate"]["reasons"])

    # Turn regression alone also blocks promotion.
    turns_up = crystallizer.crystallize(
        "deploy-helper",
        baseline={"pass_rate": 0.8, "turns": 5},
        candidate={"pass_rate": 0.8, "turns": 6},
        **common,
    )
    assert turns_up["promoted"] is False
    assert turns_up["gate"]["regressed"] is True

    # Tie (no regression) promotes; manual override covers missing baseline evidence.
    tied = crystallizer.crystallize(
        "deploy-helper",
        baseline={"pass_rate": 0.8, "turns": 5},
        candidate={"pass_rate": 0.8, "turns": 5},
        **common,
    )
    assert tied["promoted"] is True
    forced_no_baseline = crystallizer.crystallize("deploy-helper", force_promote=True, **common)
    assert forced_no_baseline["promoted"] is True
    assert "manual_override:no_baseline_evidence" in forced_no_baseline["gate"]["reasons"]


def test_crystallize_rejects_prose_body_without_writing(tmp_path):
    out_root = tmp_path / "skills"
    result = crystallizer.crystallize(
        "prose-only",
        description="A skill made only of prose essays.",
        body=PROSE_SKILL,
        out_root=out_root,
    )
    assert result["ok"] is False
    assert result["error"] == "L3 lint failed"
    assert result["promoted"] is False
    assert "missing_executable_example" in result["lint"]["error_codes"]
    assert not (out_root / "prose-only").exists()
    assert result["files"] == []
    # Missing structured fields fail before lint.
    missing = crystallizer.crystallize("bare", description="", out_root=out_root)
    assert missing["ok"] is False
    assert "missing structured fields" in missing["error"]
    assert crystallizer.crystallize("bad name!", out_root=out_root)["ok"] is False
    dry = crystallizer.crystallize(
        "deploy-helper",
        description="Deploy the service with kubectl and verify the rollout.",
        out_root=out_root,
        example="kubectl rollout status deploy/app",
        input_shape="manifest path",
        output_shape="rollout status",
        anti_patterns=["Do not skip rollout status"],
        baseline={"pass_rate": 0.5, "turns": 4},
        candidate={"pass_rate": 0.9, "turns": 3},
        dry_run=True,
    )
    assert dry["ok"] is True and dry["dry_run"] is True
    assert dry["would_promote"] is True and dry["promoted"] is False
    assert not (out_root / "deploy-helper").exists()


def test_export_skill_dir_copies_support_files(tmp_path):
    src = tmp_path / "src" / "deploy-helper"
    (src / "references").mkdir(parents=True)
    (src / "scripts").mkdir()
    (src / "templates").mkdir()
    (src / "SKILL.md").write_text(_good_skill_md(), encoding="utf-8")
    (src / "references" / "card.md").write_text("# Card\n", encoding="utf-8")
    (src / "scripts" / "verify.sh").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    (src / "templates" / "report.md").write_text("# Report\n", encoding="utf-8")

    out_root = tmp_path / "out"
    result = crystallizer.export_skill_dir(src, out_root)
    assert result["ok"] is True, result
    assert result["name"] == "deploy-helper"
    assert result["export_format"] == "agentskills.io"
    assert sorted(result["files"]) == ["SKILL.md", "references/card.md", "scripts/verify.sh", "templates/report.md"]
    assert (out_root / "deploy-helper" / "references" / "card.md").read_text(encoding="utf-8") == "# Card\n"
    assert (out_root / "deploy-helper" / "scripts" / "verify.sh").is_file()

    prose_dir = tmp_path / "src" / "prose-only"
    prose_dir.mkdir(parents=True)
    (prose_dir / "SKILL.md").write_text(PROSE_SKILL, encoding="utf-8")
    rejected = crystallizer.export_skill_dir(prose_dir, out_root)
    assert rejected["ok"] is False and rejected["error"] == "L3 lint failed"
    assert not (out_root / "prose-only").exists()

    summary = crystallizer.lint_skills_root(tmp_path / "src")
    assert summary["ok"] is True
    assert summary["total"] == 2 and summary["l3_count"] == 1


# ── paired ablation evaluator ─────────────────────────────────────────────────
def test_paired_eval_skill_receipt_with_injected_runner(tmp_path):
    calls = []

    def runner(spec):
        calls.append((spec["arm"], spec["env"].get("HERMES_SWARM_ACTIVE_SKILL"), spec["env"].get("HERMES_SWARM_SKILL_COUNT")))
        if spec["arm"] == "with_skill":
            return {"passed": True, "turns": 3, "tokens": 800, "seconds": 1.2, "critical_steps": 2}
        return {"passed": False, "turns": 5, "tokens": 1200, "seconds": 2.0, "critical_steps": 4}

    receipt = paired_eval.compare_skill(
        "diagnose-flake",
        runs=2,
        runner=runner,
        base_sha="abc123",
        model="test-model",
        evidence_cmd="pytest -q",
        receipts_dir=tmp_path / "receipts",
    )
    assert receipt["ok"] is True, receipt
    assert receipt["kind"] == "skill"
    assert receipt["comparison"] == "without_skill vs with_skill"
    assert receipt["runs_per_arm"] == 2
    assert receipt["base_sha"] == "abc123"
    assert receipt["model"] == "test-model"
    assert set(receipt["arms"]) == {"without_skill", "with_skill"}
    assert receipt["arms"]["without_skill"]["label"] == "Without Skill"
    assert receipt["arms"]["with_skill"]["label"] == "With Skill"
    without = receipt["arms"]["without_skill"]
    with_skill = receipt["arms"]["with_skill"]
    assert without["pass_rate"] == 0.0 and with_skill["pass_rate"] == 1.0
    assert without["turns"] == 5.0 and with_skill["turns"] == 3.0
    assert without["tokens"] == 1200.0 and with_skill["tokens"] == 800.0
    assert without["passed"] == 0 and with_skill["passed"] == 2 and with_skill["runs"] == 2
    assert receipt["delta"]["pass_rate"] == 1.0
    assert receipt["delta"]["turns"] == -2.0
    assert receipt["delta"]["tokens"] == -400.0
    assert receipt["delta"]["critical_steps_speedup"] == 2.0
    assert receipt["promote"] is True
    assert receipt["verdict"] == "promote"
    assert receipt["gate"]["regressed"] is False
    assert len(calls) == 4
    # Arms are interleaved A/B per run so drift affects both equally.
    assert [c[0] for c in calls] == ["without_skill", "with_skill", "without_skill", "with_skill"]
    assert calls[0] == ("without_skill", None, "0")
    assert calls[1] == ("with_skill", "diagnose-flake", "1")
    text = paired_eval.format_receipt(receipt)
    assert "Without Skill" in text and "With Skill" in text and "verdict=promote" in text
    # Receipt persisted as valid JSON with the same id.
    assert receipt["receipt_id"] and len(receipt["receipt_id"]) == 12
    saved = json.loads(Path(receipt["receipt_path"]).read_text(encoding="utf-8"))
    assert saved["receipt_id"] == receipt["receipt_id"]
    assert saved["kind"] == "skill"


def test_paired_eval_modes_receipt_solo_vs_parallel(tmp_path):
    seen = []

    def runner(spec):
        seen.append((spec["mode"], spec["env"].get("HERMES_SWARM_MODE"), spec["env"].get("HERMES_SWARM_PARALLEL")))
        if spec["mode"] == "parallel":
            return {"passed": True, "turns": 2, "tokens": 600, "seconds": 0.5, "critical_steps": 2}
        return {"passed": True, "turns": 4, "tokens": 1000, "seconds": 1.0, "critical_steps": 4}

    receipt = paired_eval.compare_modes(
        "solo,parallel",
        runs=1,
        runner=runner,
        base_sha="deadbeef",
        model="test-model",
        evidence_cmd="swarm task",
        receipts_dir=tmp_path / "receipts",
    )
    assert receipt["ok"] is True, receipt
    assert receipt["kind"] == "modes"
    assert receipt["comparison"] == "solo vs parallel"
    assert receipt["modes"] == ["solo", "parallel"]
    assert receipt["baseline_mode"] == "solo"
    assert set(receipt["arms"]) == {"solo", "parallel"}
    assert receipt["arms"]["solo"]["pass_rate"] == 1.0
    assert receipt["arms"]["solo"]["turns"] == 4.0
    assert receipt["arms"]["parallel"]["turns"] == 2.0
    assert receipt["arms"]["parallel"]["critical_steps"] == 2.0
    assert receipt["deltas"]["parallel"]["vs"] == "solo"
    assert receipt["deltas"]["parallel"]["critical_steps_speedup"] == 2.0
    assert receipt["deltas"]["parallel"]["token_efficiency"] == pytest.approx(1.667, abs=1e-3)
    assert receipt["deltas"]["parallel"]["turns"] == -2.0
    assert receipt["winner"] == "parallel"
    assert "parallel" in paired_eval.format_receipt(receipt)
    assert seen == [("solo", "solo", "0"), ("parallel", "parallel", "1")]
    # Aliases + validation.
    assert paired_eval.normalize_modes("Solo, parallel, iterative-refinement") == [
        "solo",
        "parallel",
        "iterative_refinement",
    ]
    only_one = paired_eval.compare_modes("solo", runner=runner)
    assert only_one["ok"] is False and "at least two" in only_one["error"]
    bad_baseline = paired_eval.compare_modes("solo,parallel", baseline_mode="pyramid", runner=runner)
    assert bad_baseline["ok"] is False and "baseline mode" in bad_baseline["error"]


def test_paired_eval_real_evidence_cmd_distinguishes_arm_env(tmp_path):
    python = str(sys.executable).replace("\\", "/")
    cmd = (
        f'"{python}" -c "import os,sys; '
        "sys.exit(0 if os.environ.get('HERMES_SWARM_ACTIVE_SKILL') == 'demo-skill' "
        "and os.environ.get('HERMES_SWARM_SKILL_COUNT') == '1' else 1)\""
    )
    receipt = paired_eval.compare_skill(
        "demo-skill",
        evidence_cmd=cmd,
        cwd=str(tmp_path),
        runs=1,
        skill_path=str(tmp_path / "demo-skill" / "SKILL.md"),
    )
    assert receipt["ok"] is True, receipt
    assert receipt["skill_resolved"] is True
    assert receipt["arms"]["without_skill"]["pass_rate"] == 0.0
    assert receipt["arms"]["with_skill"]["pass_rate"] == 1.0
    assert receipt["arms"]["with_skill"]["passed"] == 1
    assert receipt["arms"]["with_skill"]["turns"] == 1.0
    assert receipt["arms"]["with_skill"]["seconds"] >= 0.0
    assert receipt["delta"]["pass_rate"] == 1.0
    assert receipt["promote"] is True
    assert receipt["verdict"] == "promote"
    assert "receipt_path" not in receipt


def test_paired_eval_saves_and_lists_receipts(tmp_path):
    def runner(spec):
        if spec["arm"] == "with_skill":
            return {"passed": True, "turns": 2}
        return {"passed": False, "turns": 3}

    receipt = paired_eval.compare_skill("alpha-skill", runner=runner, receipts_dir=tmp_path / "receipts")
    assert receipt["ok"] is True
    assert receipt["verdict"] == "promote"
    path = Path(receipt["receipt_path"])
    assert path.is_file()
    assert path.name == f"{receipt['receipt_id']}.json"
    # No-regression tie stays "keep"; a regression is rejected.
    tie = paired_eval.compare_skill("alpha-skill", runner=lambda spec: {"passed": True, "turns": 3})
    assert tie["promote"] is True and tie["verdict"] == "keep"
    worse = paired_eval.compare_skill(
        "alpha-skill",
        runner=lambda spec: {"passed": spec["arm"] == "without_skill", "turns": 4 if spec["arm"] == "with_skill" else 3},
    )
    assert worse["promote"] is False and worse["verdict"] == "reject"
    assert "pass_rate_regressed" in " ".join(worse["reasons"])

    listed = paired_eval.list_receipts(tmp_path / "receipts")
    assert len(listed) == 1
    assert listed[0]["receipt_id"] == receipt["receipt_id"]
    assert paired_eval.gate_from_receipt(receipt)["promote"] is True


def test_paired_eval_and_gate_fail_safe():
    assert paired_eval.compare_skill("")["ok"] is False
    assert paired_eval.compare_skill("x")["ok"] is False  # no evidence_cmd and no runner
    assert paired_eval.compare_modes("solo,parallel")["ok"] is False
    assert paired_eval.normalize_modes(None) == []
    assert paired_eval.normalize_modes(["bad mode!", "SOLO", "solo"]) == ["solo"]

    def boom(spec):
        raise RuntimeError("runner exploded")

    crashed = paired_eval.compare_skill("x", runner=boom)
    assert crashed["ok"] is False
    assert "runner_error:RuntimeError" in crashed["error"]
    crashed_modes = paired_eval.compare_modes("solo,parallel", runner=boom)
    assert crashed_modes["ok"] is False and "runner_error" in crashed_modes["error"]

    gate_missing = paired_eval.promotion_gate({"turns": 3}, {"pass_rate": 0.5, "turns": 3})
    assert gate_missing["promote"] is False
    assert "insufficient_evidence" in gate_missing["reasons"][0]
    gate_none = paired_eval.promotion_gate(None, None)
    assert gate_none["promote"] is False
    assert paired_eval.format_receipt({"ok": False, "error": "nope"}).startswith("eval failed")
    assert paired_eval.list_receipts(Path("/nonexistent/receipts/dir")) == []
