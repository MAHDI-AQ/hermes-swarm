"""Wave 1B (v0.36.0) — Role, Domain & Oracle SSOT tests (failing-first, hermetic)."""

from __future__ import annotations

from pathlib import Path

import pytest

from _kit import load

tools = load("tools")
profiles = load("_policies.profiles")
aliases = load("_policies.aliases")
postures = load("_oracles.postures")
packets = load("_runner.packets.__init__")
topology_gate = load("_runner.topology_gate")
scope_mod = load("_tools.scope")


# ── 1. perf role split-brain & JUDGE_ROLE_NAMES derived from ROLE_PROFILES ───


def test_judge_role_names_derived_from_role_profiles_and_excludes_perf() -> None:
    expected_from_profiles = {name for name, prof in profiles.ROLE_PROFILES.items() if prof.can_judge}
    assert "perf" not in expected_from_profiles
    assert "perf" not in profiles.JUDGE_ROLE_NAMES
    assert expected_from_profiles <= profiles.JUDGE_ROLE_NAMES
    assert "judge" in profiles.JUDGE_ROLE_NAMES
    assert "reviewer" in profiles.JUDGE_ROLE_NAMES
    assert "warden" in profiles.JUDGE_ROLE_NAMES
    assert profiles.is_judge_role("perf") is False
    assert profiles.is_maker_role("perf") is True

    # Every canonical name in JUDGE_ROLE_NAMES resolves to can_judge=True.
    for role in profiles.JUDGE_ROLE_NAMES:
        assert profiles.resolve_role_profile(role, strict=True).can_judge is True, role

    # Packet composer routes perf to worker/builder, never judge.
    assert packets._JUDGE_ROLE_NAMES == profiles.JUDGE_ROLE_NAMES
    assert packets.seat_kind_for("perf", "perf") == packets.SEAT_WORKER
    assert packets.seat_kind_for("perf", "perf-bench") == packets.SEAT_WORKER
    assert packets.seat_kind_for("verifier", "qa") == packets.SEAT_JUDGE
    assert packets.seat_kind_for("security", "sec") == packets.SEAT_JUDGE


def test_critic_default_tier_not_forced_vision_and_keeps_vision_toolset() -> None:
    critic = profiles.ROLE_PROFILES["critic"]
    assert critic.default_model_tier == "reasoning"
    assert "vision" in critic.allowed_toolsets
    assert "browser" in critic.allowed_toolsets


def test_doc_roles_include_office_and_markup_globs() -> None:
    required_exts = (".docx", ".pptx", ".csv", ".rst", ".tex")
    for role_name in ("documenter", "editor", "synthesizer"):
        globs = profiles.ROLE_PROFILES[role_name].default_path_globs
        for ext in required_exts:
            assert any(g.endswith(ext) for g in globs), f"{role_name} missing glob for {ext}: {globs}"


# ── 2. Knowledge-work specialists & domain-neutral defaults ──────────────────


@pytest.mark.parametrize("role", ["analyst", "researcher", "scout", "explorer", "reader"])
def test_scope_tier1_preserves_knowledge_work_specialist_role(tmp_path: Path, role: str) -> None:
    proj = tmp_path / "research"
    proj.mkdir()
    (proj / "notes.md").write_text("# Notes\n", encoding="utf-8")
    contract = scope_mod._resolve_launch_contract(
        {
            "goal": "Analyze market trends and save summary to output/brief.md",
            "domain": "research",
            "steps": [
                {
                    "name": "lead-analyst",
                    "role": role,
                    "paths": ["output/brief.md"],
                    "objective": "Synthesize findings into output/brief.md",
                },
                {
                    "name": "auditor",
                    "role": "auditor",
                    "read_only": True,
                    "depends_on_indices": [0],
                    "objective": "Audit citations",
                },
            ],
        },
        str(proj),
    )
    assert contract["steps"], contract
    lead_step = contract["steps"][0]
    assert lead_step["role"] == role, f"role silently rewritten: {lead_step}"
    assert "admission:tier1_writable_maker" not in contract["origins"]


@pytest.mark.parametrize(
    "slug",
    ["worker", "specialist", "default", "general", "helper", "teammate", "agent", "custom-unknown-role"],
)
def test_generic_and_unknown_slugs_stay_domain_neutral_on_non_code_scopes(slug: str) -> None:
    # Research domain -> researcher, not coder
    assert aliases.normalize_avatar_role(slug, domain="research") == "researcher"
    role_r, persona_r = scope_mod._normalize_launch_step_role(slug, domain="research")
    assert role_r == "researcher" and persona_r == slug

    # Writing domain -> documenter, not coder
    assert aliases.normalize_avatar_role(slug, domain="writing") == "documenter"
    role_w, persona_w = scope_mod._normalize_launch_step_role(slug, domain="writing")
    assert role_w == "documenter" and persona_w == slug

    # Planning domain -> planner, not coder
    assert aliases.normalize_avatar_role(slug, domain="planning") == "planner"
    role_p, persona_p = scope_mod._normalize_launch_step_role(slug, domain="planning")
    assert role_p == "planner" and persona_p == slug

    # Software domain keeps coder default (except read-only helper alias -> researcher).
    role_s, _ = scope_mod._normalize_launch_step_role(slug, domain="software")
    assert role_s == ("researcher" if slug == "helper" else "coder")


def test_role_aliases_count_invariant_preserved() -> None:
    assert len(aliases.ROLE_ALIASES) == 125


# ── 3. Oracle postures avoid non-code over-triggering ────────────────────────


def test_postures_route_knowledge_work_away_from_executable_oracle() -> None:
    assert postures.auto_select("audit our vendor policy", []) == "fact_source_check"
    assert postures.auto_select("audit our vendor policy", ["policy.docx"]) == "fact_source_check"
    assert postures.auto_select("build a quarterly strategy deck", []) == "dynamic_rubric"
    assert postures.auto_select("build a quarterly strategy deck", ["q4.pptx"]) == "dynamic_rubric"
    assert postures.auto_select("", ["report.docx"]) == "dynamic_rubric"
    assert postures.auto_select("", ["budget.xlsx"]) == "dynamic_rubric"
    assert postures.auto_select("", ["deck.pptx"]) == "dynamic_rubric"
    assert postures.auto_select("", ["metrics.csv"]) == "dynamic_rubric"

    # Genuine software/code/test/build/CLI tasks stay on executable_oracle.
    assert postures.auto_select("implement the parser", ["src/parser.py"]) == "executable_oracle"
    assert postures.auto_select("run pytest on auth module", []) == "executable_oracle"
    assert postures.auto_select("build the release package", []) == "executable_oracle"
    assert postures.auto_select("audit auth.py for injection", ["src/auth.py"]) == "executable_oracle"


# ── 4. Topology gate edge cases & Windows PowerShell 5.1 chaining ────────────


def test_topology_gate_docstring_matches_default_max_tier2_workers() -> None:
    doc = topology_gate.__doc__ or ""
    assert f"default ``{topology_gate.DEFAULT_MAX_TIER2_WORKERS}``" in doc


def test_topology_gate_windows_powershell_evidence_cmd_chaining() -> None:
    cmds = ["pytest -q tests/test_a.py", "pytest -q tests/test_b.py"]
    win_joined = topology_gate._join_evidence_cmds(cmds, is_windows=True)
    assert " && " not in win_joined
    assert "$LASTEXITCODE" in win_joined
    assert "tests/test_a.py" in win_joined and "tests/test_b.py" in win_joined

    posix_joined = topology_gate._join_evidence_cmds(cmds, is_windows=False)
    assert posix_joined == "pytest -q tests/test_a.py && pytest -q tests/test_b.py"

    # Direct collapse_to_tier1_pair check matches current OS contract.
    import os

    pair = topology_gate.collapse_to_tier1_pair(
        [
            {"role": "coder", "paths": ["a.py"], "evidence_cmd": cmds[0]},
            {"role": "coder", "paths": ["b.py"], "evidence_cmd": cmds[1]},
        ],
        goal="Implement a and b",
    )
    if os.name == "nt":
        assert " && " not in pair[0]["evidence_cmd"]
        assert "$LASTEXITCODE" in pair[0]["evidence_cmd"]
    else:
        assert " && " in pair[0]["evidence_cmd"]


def test_topology_gate_manager_step_with_specialists_does_not_collapse_to_tier1(tmp_path: Path) -> None:
    proj = tmp_path / "mgr"
    proj.mkdir()
    steps = [
        {"name": "lead", "role": "coordinator", "objective": "Coordinate specialists"},
        {"name": "alpha", "role": "coder", "paths": ["pkg_a/mod.py"], "objective": "Build A"},
        {"name": "beta", "role": "coder", "paths": ["pkg_b/mod.py"], "objective": "Build B"},
    ]
    adm = topology_gate.admit_topology(project_root=proj, steps=steps)
    assert adm.collapse_to_pair is False, adm
    assert adm.tier != "tier_1", adm

    # Also test 1 specialist + 1 lead without explicit paths.
    steps_lead_one = [
        {"name": "lead", "role": "lead", "objective": "Guide work"},
        {"name": "writer", "role": "documenter", "objective": "Draft docs"},
        {"name": "auditor", "role": "auditor", "objective": "Verify docs"},
    ]
    adm_one = topology_gate.admit_topology(project_root=proj, steps=steps_lead_one)
    assert adm_one.collapse_to_pair is False, adm_one
    assert adm_one.tier != "tier_1", adm_one


def test_topology_gate_auto_tier1_steps_domain_aware_maker_role() -> None:
    r_steps = topology_gate.auto_tier1_steps("Research global battery recycling economics")
    assert r_steps[0]["role"] == "researcher"

    w_steps = topology_gate.auto_tier1_steps("Draft a policy whitepaper on AI safety", paths=["whitepaper.docx"])
    assert w_steps[0]["role"] == "documenter"

    p_steps = topology_gate.auto_tier1_steps("Build a quarterly strategy deck", paths=["deck.pptx"])
    assert p_steps[0]["role"] == "planner"

    c_steps = topology_gate.auto_tier1_steps("Implement strict CLI parser", paths=["src/cli.py"])
    assert c_steps[0]["role"] == "coder"

    # Word-boundary guard: "recycling" contains "cli", "report" contains "repo", "capital" contains "api".
    cap_steps = topology_gate.auto_tier1_steps("Write a capital report on battery recycling")
    assert cap_steps[0]["role"] == "documenter"

    explicit_steps = topology_gate.auto_tier1_steps("Prepare summary", domain="research")
    assert explicit_steps[0]["role"] == "researcher"


def test_topology_gate_rel_code_path_regex_matches_root_and_office_extensions() -> None:
    samples = [
        ("Create report.docx and deck.pptx", ["report.docx", "deck.pptx"]),
        ("Edit sheet.xlsx and data.csv", ["sheet.xlsx", "data.csv"]),
        ("Author manual.pdf, guide.rst, paper.tex", ["manual.pdf", "guide.rst", "paper.tex"]),
        ("Build App.vue, Nav.svelte, index.astro", ["App.vue", "Nav.svelte", "index.astro"]),
        ("Own ONLY these paths: README.md, src/App.vue, docs/brief.docx", ["README.md", "src/App.vue", "docs/brief.docx"]),
    ]
    for obj, expected in samples:
        got = topology_gate.infer_step_paths_from_objective({"objective": obj})
        for exp in expected:
            assert exp in got, f"expected {exp!r} from {obj!r}, got {got}"

    # Still ignores URLs.
    url_got = topology_gate.infer_step_paths_from_objective({"objective": "Fetch https://example.com/report.pdf"})
    assert not any("example.com" in p for p in url_got), url_got


def test_scope_tier2_without_steps_does_not_fabricate_serial_coder_pair(tmp_path: Path, monkeypatch) -> None:
    proj = tmp_path / "t2"
    proj.mkdir()
    fake_adm = topology_gate.TopologyAdmission(
        tier="tier_2",
        needs_coordinator=False,
        max_workers=4,
        allow_spec_tester=False,
        collapse_to_pair=False,
        auto_plan_pair=True,
        disjoint_roots=("a/", "b/", "c/", "d/"),
        est_tokens=250_000,
        file_count=80,
        reasons=("synthetic_tier2_no_steps",),
    )
    monkeypatch.setattr(topology_gate, "admit_topology", lambda **kw: fake_adm)
    contract = scope_mod._resolve_launch_contract({"goal": "Refactor four services"}, str(proj))
    assert contract["steps"] == [], contract
    assert "admission:tier2_missing_steps" in contract["origins"]


def test_topology_gate_judge_roles_exclude_perf_and_include_warden() -> None:
    assert "perf" not in topology_gate._JUDGE_ROLES
    assert "security" in topology_gate._JUDGE_ROLES
    assert "warden" in topology_gate._JUDGE_ROLES
    assert topology_gate._is_builder_step({"role": "perf"}) is True
    assert topology_gate._is_builder_step({"role": "security"}) is False
