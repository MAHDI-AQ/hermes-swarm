"""v0.36.0 Wave 1C tests — Prompt, Schema & Radix SSOT.

Covers:
1. Hard budgets: SKILL.md <= 30 lines (exact 58-char description),
   swarm-cooperation SKILL.md <= 18 lines (57-char description),
   ALL_SCHEMAS <= 14,000 chars, MICRO_SCHEMA_MAX_TOKENS <= 800 with headroom,
   all 9 hive_* tools and all 36 hive_scope actions preserved, zero semver literals.
2. Domain-neutrality & judge SSOT in work_packet.py and radix.py:
   - Canonical domain_packs.py non-code IDs (science.lit, legal.compliance,
     strategy.product, edu.curriculum, l10n.global, exec.cos, creative.studio)
     detected as non-code even when folder-backed (no pathToFileURL, >600-900 LOC,
     visual/web=shots+console).
   - Fallback non-code words (research, planning, design, writing, ops) still work.
   - Code packs (software, quant.ml, ops.sre) remain code-scoped.
   - QA runtime & read-only scratch gated on profile.can_judge (breaker/security included).
   - radix.BASE_SYSTEM_BLOCK removes node -e / Python / bash leakage and is PowerShell 5.1 aware.
3. Schema & prompt contract parity:
   - schemas._JUDGE_ROLE_NAMES excludes "perf".
   - resolved_falsifiers declared in HIVE_SUBMIT and MICRO_SUBMIT (and surfaced in judge.py & SKILL.md).
   - worker.py builder outcomes aligned to done/blocked (no 'fail').
   - Stratum-2 deduplication: falsifier omit-on-PASS rule appears once on judge packets;
     read-only scratch rule appears once on judge packets;
     Wave-0 / >600-900 LOC / warm-reuse appear once on coordinator packets.
   - 05-se-ssh-tdd-and-prs.md aligns with auto-commit on hive_submit.
4. Single-SSOT Turn-1 launch prompts & CLI flag parity:
   - pre_llm._ROOT_PROMPT_PREFIX and SKILL.md align with primary_turn1_launch_instructions
     (goal <= 1 KB, pin_sources, parallel steps=[...]).
   - commands.py supports --coordinator and --campaign flags cleanly.
5. EL-08 Stratum-0 default & honest Radix telemetry:
   - compile_work_packet defaults include_schemas=False (does not build/strip 12.8 KB schemas).
   - radix.measure_radix_prefix measures final transmitted bytes.
   - hermes_bridge._build_child_kwargs records honest transmitted bytes with no double-counting
     and replaces any inflated pre-strip entry.
6. Verifier hive_submit echo payload caps:
   - structured_bundle, inline_artifacts, and attachments are bounded cleanly with
     truncation/count metadata (EL-22).
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import PLUGIN_DIR, load

bus = load("bus")
commands = load("commands")
init = load("__init__")
schemas = load("schemas")
tools = load("tools")
pre_llm = load("_hooks.pre_llm")
hermes_bridge = load("_runner.hermes_bridge")
work_packet = load("_runner.work_packet")
coord_pkt = load("_runner.packets.coordinator")
judge_pkt = load("_runner.packets.judge")
primary_pkt = load("_runner.packets.primary")
radix = load("_runner.packets.radix")
worker_pkt = load("_runner.packets.worker")
submit_mod = load("_tools.submit")


@pytest.fixture()
def bus_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(tmp_path / "plugin-data"))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: str(db))
    conn = bus.connect(db, pooled=False)
    yield SimpleNamespace(conn=conn, db=db, tmp=tmp_path)
    try:
        conn.close()
    except Exception:
        pass
    try:
        bus.close_pooled(db)
    except Exception:
        pass


# ── 1. Hard budgets & invariant locks ────────────────────────────────────────


def test_hard_budgets_skills_schemas_and_zero_semver_literals():
    swarm_path = PLUGIN_DIR / "skills" / "swarm" / "SKILL.md"
    coop_path = PLUGIN_DIR / "skills" / "swarm-cooperation" / "SKILL.md"
    swarm_txt = swarm_path.read_text(encoding="utf-8")
    coop_txt = coop_path.read_text(encoding="utf-8")

    s_desc, _ = init._parse_skill_frontmatter(swarm_path)  # noqa: SLF001
    c_desc, _ = init._parse_skill_frontmatter(coop_path)  # noqa: SLF001
    assert len(swarm_txt.splitlines()) <= 30, len(swarm_txt.splitlines())
    assert len(s_desc) == 58, (len(s_desc), s_desc)
    assert len(coop_txt.splitlines()) <= 18, len(coop_txt.splitlines())
    assert len(c_desc) == 57, (len(c_desc), c_desc)

    all_json = json.dumps(schemas.ALL_SCHEMAS)
    assert len(all_json) <= 14_000, len(all_json)
    assert len(schemas.ALL_SCHEMAS) == 9
    scope_actions = schemas.HIVE_SCOPE["parameters"]["properties"]["action"]["enum"]
    assert len(scope_actions) == 36, len(scope_actions)
    assert "pin_sources" in schemas.HIVE_SCOPE["parameters"]["properties"]
    assert "step_control" in scope_actions
    assert "member_control" in scope_actions

    assert schemas.MICRO_SCHEMA_MAX_TOKENS <= 800
    for seat, names in schemas.SEAT_MICRO_SCHEMAS.items():
        tokens = schemas.estimate_schema_tokens([schemas.MICRO_SCHEMAS[n] for n in names])
        assert tokens <= schemas.MICRO_SCHEMA_MAX_TOKENS, f"{seat}={tokens}"
    # Real headroom for coordinator/lead below 800 tokens (not sitting at 797/800)
    coord_tokens = schemas.estimate_schema_tokens(
        [schemas.MICRO_SCHEMAS[n] for n in schemas.SEAT_MICRO_SCHEMAS["coordinator"]]
    )
    assert coord_tokens <= 775, f"coordinator micro-schema lacks headroom: {coord_tokens}"

    # No hardcoded semver literals in modified runtime .py files.
    semver_re = re.compile(r"\b\d+\.\d+\.\d+\b")
    for rel in (
        "schemas.py",
        "commands.py",
        "_hooks/pre_llm.py",
        "_runner/packets/primary.py",
        "_runner/packets/worker.py",
        "_runner/packets/judge.py",
        "_runner/packets/coordinator.py",
        "_runner/packets/radix.py",
        "_runner/work_packet.py",
        "_runner/hermes_bridge.py",
        "_tools/submit.py",
    ):
        tree = ast.parse((PLUGIN_DIR / rel).read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                val = node.value.strip()
                if re.fullmatch(r"\d+\.\d+\.\d+", val):
                    raise AssertionError(f"Hardcoded semver literal {val!r} in {rel}:{node.lineno}")
                assert not (val.startswith("v") and semver_re.fullmatch(val[1:])), (
                    f"Hardcoded semver tag {val!r} in {rel}:{node.lineno}"
                )


# ── 2. Domain-neutrality & judge SSOT ────────────────────────────────────────


@pytest.mark.parametrize(
    "domain_id",
    [
        "science.lit",
        "legal.compliance",
        "strategy.product",
        "edu.curriculum",
        "l10n.global",
        "exec.cos",
        "creative.studio",
        "research",
        "writing",
    ],
)
def test_canonical_non_code_domain_packs_omit_code_hygiene_when_folder_backed(bus_env, domain_id: str):
    conn, tmp = bus_env.conn, bus_env.tmp
    proj = tmp / f"ws-{domain_id.replace('.', '_')}"
    proj.mkdir(parents=True, exist_ok=True)
    sid = f"sw-nc-{domain_id.replace('.', '-')}"
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session="sess-owner",
        tier="B",
        vision_anchor={"goal": f"Deliver structured {domain_id} output"},
        loop_spec={"domain_profile": domain_id, "project_root": str(proj)},
    )
    step_id = bus.step_create(
        conn,
        sid,
        name="author",
        role_profile="documenter",
        lane_key="author",
        work_packet={
            "objective": "Write final report deliverable",
            "allowed_paths": ["report.md"],
            "project_root": str(proj),
        },
    )
    pkt = work_packet.compile_work_packet(conn, sid, step_id)
    assert "pathToFileURL" not in pkt, f"{domain_id} leaked pathToFileURL"
    assert "600-900 LOC" not in pkt, f"{domain_id} leaked 600-900 LOC"
    assert "visual/web=shots+console" not in pkt, f"{domain_id} leaked visual/web=shots+console"


def test_code_domain_packs_stay_code_scoped(bus_env):
    conn, tmp = bus_env.conn, bus_env.tmp
    for domain_id in ("software", "quant.ml", "ops.sre"):
        proj = tmp / f"code-{domain_id.replace('.', '_')}"
        proj.mkdir(parents=True, exist_ok=True)
        sid = f"sw-code-{domain_id.replace('.', '-')}"
        bus.scope_open(
            conn,
            root_swarm_id=sid,
            scope_id=sid,
            owner_session="sess-owner",
            tier="B",
            vision_anchor={"goal": "Build and verify system"},
            loop_spec={"domain_profile": domain_id, "project_root": str(proj)},
        )
        step_id = bus.step_create(
            conn,
            sid,
            name="builder",
            role_profile="coder",
            lane_key="builder",
            work_packet={"objective": "Implement core module", "allowed_paths": ["app.py"], "project_root": str(proj)},
        )
        pkt = work_packet.compile_work_packet(conn, sid, step_id)
        assert "pathToFileURL" in pkt, f"{domain_id} should stay code-scoped"


def test_can_judge_gates_qa_runtime_and_scratch_for_breaker_and_security(bus_env):
    conn, tmp = bus_env.conn, bus_env.tmp
    proj = tmp / "py-proj"
    proj.mkdir(parents=True, exist_ok=True)
    (proj / ".venv").mkdir()
    (proj / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    sid = "sw-v36-judges"
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session="sess-owner",
        tier="B",
        vision_anchor={"goal": "Verify API security and edge cases"},
        loop_spec={"domain_profile": "software", "project_root": str(proj)},
    )
    for role in ("breaker", "security"):
        scr = str(tmp / f"scratch-{role}")
        step_id = bus.step_create(
            conn,
            sid,
            name=f"{role}-check",
            role_profile=role,
            lane_key=f"{role}-1",
            work_packet={
                "objective": f"Run {role} verification",
                "read_only": True,
                "review_paths": ["app.py"],
                "project_root": str(proj),
                "scratch_dir": scr,
            },
        )
        pkt = work_packet.compile_work_packet(conn, sid, step_id)
        assert "- QA runtime:" in pkt, f"{role} missing QA runtime line"
        assert scr in pkt
        # Read-only scratch directive emitted ONCE (no judge.py + work_packet.py double copy).
        assert pkt.lower().count("only in " + scr.lower()) == 1, f"{role} duplicated scratch directive"


def test_radix_base_system_block_is_domain_neutral_and_powershell_aware():
    block = radix.BASE_SYSTEM_BLOCK
    for leaked in ("node -e", "Python, or bash", "bash strings"):
        assert leaked not in block, f"BASE_SYSTEM_BLOCK leaked {leaked!r}"
    assert "PowerShell 5.1" in block
    assert "$LASTEXITCODE" in block
    assert "forward slashes" in block
    assert "background=true" in block
    assert "scratch_dir" in block


# ── 3. Schema & prompt contract parity ───────────────────────────────────────


def test_schema_and_prompt_contract_parity(bus_env):
    # Verify schemas.py's fallback _JUDGE_ROLE_NAMES excludes "perf" (independent of _policies/profiles.py in Wave 1B).
    schemas_src = (PLUGIN_DIR / "schemas.py").read_text(encoding="utf-8")
    tree = ast.parse(schemas_src)
    fallback_sets = [
        {c.value for c in node.value.args[0].elts if isinstance(c, ast.Constant)}
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "_JUDGE_ROLE_NAMES" for t in node.targets)
        and isinstance(node.value, ast.Call)
        and node.value.args
        and isinstance(node.value.args[0], ast.Set)
    ]
    assert fallback_sets and all("perf" not in s for s in fallback_sets), fallback_sets
    assert "resolved_falsifiers" in schemas.HIVE_SUBMIT["parameters"]["properties"]
    assert "resolved_falsifiers" in schemas.MICRO_SUBMIT["parameters"]["properties"]
    assert "resolved_falsifiers" in judge_pkt.guidance({"role": "verifier", "scratch_dir": "/tmp/s"})

    swarm_skill = (PLUGIN_DIR / "skills" / "swarm" / "SKILL.md").read_text(encoding="utf-8")
    assert "resolved_falsifiers" in swarm_skill

    wg = worker_pkt.guidance({"is_non_code": False, "scratch_dir": "/tmp/s"})
    assert "outcome='done'|'blocked'" in wg
    assert "'fail'" not in wg

    ref_text = (PLUGIN_DIR / "skills" / "swarm" / "references" / "05-se-ssh-tdd-and-prs.md").read_text(encoding="utf-8")
    assert "Commit in the worktree with a clear message" not in ref_text
    assert "auto-commit" in ref_text.lower()

    # Stratum-2 deduplication on live compiled packets.
    conn, tmp = bus_env.conn, bus_env.tmp
    proj = tmp / "dedup-proj"
    proj.mkdir()
    sid = "sw-v36-dedup"
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session="sess-owner",
        tier="B",
        vision_anchor={"goal": "Build modular service"},
        loop_spec={"domain_profile": "software", "project_root": str(proj)},
    )
    ver_id = bus.step_create(
        conn,
        sid,
        name="ver",
        role_profile="verifier",
        lane_key="ver-1",
        work_packet={"objective": "Verify service", "review_paths": ["app.py"], "scratch_dir": str(tmp / "sv")},
    )
    ver_pkt = work_packet.compile_work_packet(conn, sid, ver_id)
    assert ver_pkt.lower().count("omit verdict_data.falsifier on pass") == 1

    coord_id = bus.step_create(
        conn,
        sid,
        name="coord",
        role_profile="coordinator",
        lane_key="coordinator",
        work_packet={"objective": "Coordinate service", "scratch_dir": str(tmp / "sc")},
    )
    c_pkt = work_packet.compile_work_packet(conn, sid, coord_id)
    assert c_pkt.lower().count("wave-0 contract-first") == 1
    assert c_pkt.lower().count("600-900 loc") == 1
    assert c_pkt.lower().count("reuse warm teammates") == 1
    # Non-code coordinator omits LOC rule.
    nc_coord_g = coord_pkt.guidance({"is_non_code": True})
    assert "600-900 loc" not in nc_coord_g.lower()


# ── 4. Single-SSOT Turn-1 launch prompts & CLI flags ─────────────────────────


def test_turn1_launch_prompts_and_cli_flags_parity():
    prefix = pre_llm._ROOT_PROMPT_PREFIX  # noqa: SLF001
    swarm_skill = (PLUGIN_DIR / "skills" / "swarm" / "SKILL.md").read_text(encoding="utf-8")
    ssot = primary_pkt.primary_turn1_launch_instructions(composer_paste=False)
    for text, label in ((prefix, "_ROOT_PROMPT_PREFIX"), (swarm_skill, "SKILL.md"), (ssot, "primary_turn1_launch_instructions")):
        assert "pin_sources" in text, f"{label} missing pin_sources"
        assert "steps=" in text, f"{label} missing steps="
        assert "<=1 KB" in text or "<= 1 KB" in text, f"{label} missing goal <=1 KB"
    assert "wait=True" in prefix

    coord, camp, rest = commands._strip_opt_in_flags("--coordinator --campaign Build analytics API")  # noqa: SLF001
    assert coord is True and camp is True and rest == "Build analytics API"

    coord2, camp2, rest2 = commands._strip_opt_in_flags("Fix typo in README")  # noqa: SLF001
    assert coord2 is False and camp2 is False and rest2 == "Fix typo in README"

    dispatch = commands._primary_dispatch_content(  # noqa: SLF001
        "Build analytics API",
        "",
        coordinator_opt_in=True,
        campaign_opt_in=True,
    )
    assert "coordinator_opt_in=True" in dispatch
    assert "campaign_open" in dispatch


# ── 5. EL-08 Stratum-0 default & honest Radix telemetry ──────────────────────


def test_compile_work_packet_defaults_include_schemas_false_and_honest_telemetry(bus_env):
    conn, tmp = bus_env.conn, bus_env.tmp
    proj = tmp / "radix-proj"
    proj.mkdir()
    sid = "sw-v36-radix"
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session="sess-owner",
        tier="B",
        vision_anchor={"goal": "Build telemetry service"},
        loop_spec={"domain_profile": "software", "project_root": str(proj)},
    )
    radix.reset_radix_stats(sid)
    s1 = bus.step_create(
        conn, sid, name="a", role_profile="coder", lane_key="a",
        work_packet={"objective": "Build a.py", "allowed_paths": ["a.py"], "project_root": str(proj)},
    )
    s2 = bus.step_create(
        conn, sid, name="b", role_profile="coder", lane_key="b",
        work_packet={"objective": "Build b.py", "allowed_paths": ["b.py"], "project_root": str(proj)},
    )
    p1 = work_packet.compile_work_packet(conn, sid, s1)
    assert "Canonical hive_* tool schemas" not in p1
    expected_s0 = radix.stratum0_block(include_schemas=False)
    assert p1.startswith(expected_s0)

    # Verify compile_work_packet(include_schemas=True) followed by hermes_bridge._build_child_kwargs
    # overwrites telemetry with the exact stripped final bytes (zero double-counting, zero inflation).
    p2_full = work_packet.compile_work_packet(conn, sid, s2, include_schemas=True)
    assert "Canonical hive_* tool schemas" in p2_full
    inflated = radix.scope_prefix_stats(sid)

    kw = hermes_bridge._build_child_kwargs(  # noqa: SLF001
        goal="Build b.py",
        context=p2_full,
        toolsets=["swarm-leaf"],
        model=None,
        parent_agent=None,
        role="coder",
        scope_id=sid,
        agent_key=f"{s2}:b",
    )
    assert "Canonical hive_* tool schemas" not in kw["context"]
    final_shared, final_total = radix.measure_radix_prefix(kw["context"])
    assert final_total == len(kw["context"])
    assert final_shared < inflated["shared_prefix_chars"] or final_total < inflated["total_chars"]

    honest = radix.scope_prefix_stats(sid)
    assert honest["agents"] == 2  # overwritten, NOT double-counted as 3!
    assert honest["total_chars"] == len(p1) + len(kw["context"])
    assert honest["prefill_tokens_saved"] <= inflated["prefill_tokens_saved"]


# ── 6. Verifier hive_submit echo payload caps ────────────────────────────────


def test_cap_verifier_echo_bounds_large_payloads():
    huge_bundle = {
        "verdict_data": {
            "target": "@coder",
            "status": "PASS",
            "gaps": [f"gap-{i}-" + ("x" * 100) for i in range(15)],
            "advisories": [f"adv-{i}" for i in range(12)],
            "note": "n" * 1200,
        },
        "checks": [
            {"cmd": f"pytest t{i}.py", "exit_code": 0, "output_summary": "o" * 800}
            for i in range(12)
        ],
        "artifacts_produced": [f"art-{i}.md" for i in range(14)],
        "structured_output": {"blob": "z" * 4000},
    }
    huge_inline = [{"id": i, "name": f"inl_{i}.txt", "body": "b" * 900} for i in range(12)]
    huge_atts = [{"id": i, "name": f"att_{i}.png", "caption": "c" * 900} for i in range(12)]

    capped = submit_mod._cap_verifier_echo(huge_bundle, huge_inline, huge_atts)  # noqa: SLF001
    assert len(capped["checks"]) == 8
    assert capped["checks_count"] == 12
    assert capped["checks_truncated"] is True
    assert len(capped["checks"][0]["output_summary"]) <= 240
    assert len(capped["artifacts_produced"]) == 8
    assert capped["artifacts_produced_count"] == 12 or capped["artifacts_produced_count"] == 14
    assert len(capped["inline_artifacts"]) == 8
    assert capped["inline_artifacts_count"] == 12
    assert capped["inline_artifacts_truncated"] is True
    assert len(capped["attachments"]) == 8
    assert capped["attachments_count"] == 12
    assert capped["attachments_truncated"] is True
    assert capped["structured_output_truncated"] is True
    # Original input dicts must not be mutated.
    assert len(huge_bundle["checks"]) == 12
    assert len(huge_inline) == 12
    assert len(huge_atts) == 12
