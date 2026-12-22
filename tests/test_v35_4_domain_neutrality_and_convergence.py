"""v0.35.4 — Domain Neutrality, Verification Convergence & Hermes Plugin Standards.

Hermetic tests (zero LLM / network calls, throwaway HERMES_HOME) verifying:
1. Non-code judge packets (e.g. ``domain_profile='research'``) select ``NON_CODE_*`` rubric/obligations/cohesion,
   omit SWE-only boilerplate (``Win Node ESM``, ``pathToFileURL``, ``Test-Tamper Alert``, ``evidence matches SHA``),
   and never emit unconditional screenshot directives.
2. Code judge, coordinator, lead, and worker packets enforce targeted non-redundant evidence,
   severity-gated convergence (1-2 passes), and scoped retries without breaking warden/blinding contracts.
3. ``schemas.py`` stays <= 14,000 chars with zero UTF-8 mojibake.
4. ``feature_catalog`` removes internal ``v28 topology`` titles (keeping IDs) and uses
   ``Creative, Media & Document Studio``.
5. ``skills/swarm/SKILL.md`` (<=30 lines) and ``skills/swarm-cooperation/SKILL.md`` (<=18 lines)
   preserve frontmatter budgets, include ``research/docs`` proof, and omit ``pathToFileURL``.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from _kit import PLUGIN_DIR, load

bus = load("bus")
commands = load("commands")
feature_catalog = load("_policies.feature_catalog")
init = load("__init__")
schemas = load("schemas")
work_packet = load("_runner.work_packet")
judge_pkt = load("_runner.packets.judge")
coord_pkt = load("_runner.packets.coordinator")
lead_pkt = load("_runner.packets.lead")
worker_pkt = load("_runner.packets.worker")
primary_pkt = load("_runner.packets.primary")


@pytest.fixture()
def bus_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(tmp_path / "plugin-data"))
    db = bus.db_path()
    conn = bus.connect(db, pooled=False)
    yield SimpleNamespace(conn=conn, db=db, tmp=tmp_path)
    try:
        bus.close_pooled(db)
    except Exception:
        pass


def test_non_code_judge_packet_uses_non_code_rubric_and_omits_swe_boilerplate(bus_env):
    conn, tmp = bus_env.conn, bus_env.tmp
    proj = tmp / "research-workspace"
    proj.mkdir()
    sid = "sw-v354-research-judge"
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session="primary-owner",
        tier="B",
        vision_anchor={"goal": "Synthesize peer-reviewed climate finance sources into an executive report"},
        loop_spec={"domain_profile": "research", "project_root": str(proj)},
    )
    step_id = bus.step_create(
        conn,
        sid,
        name="audit-report",
        role_profile="verifier",
        lane_key="verifier-1",
        work_packet={
            "objective": "Audit the climate finance report citations, arithmetic, and required sections.",
            "review_paths": ["report.md"],
            "project_root": str(proj),
        },
    )
    rendered = work_packet.compile_work_packet(conn, sid, step_id)

    assert len(judge_pkt.OBLIGATION_FALSIFICATION_CLASSES) == 5
    assert len(judge_pkt.NON_CODE_OBLIGATION_CLASSES) == 5
    assert judge_pkt.NON_CODE_RUBRIC[1] in rendered
    assert "Factual Grounding & Source Verification" in rendered
    assert "Internal Consistency & Cross-Section Parity" in rendered
    assert "Consistent terminology, structure, voice, and formatting across sections." in rendered
    assert "docs/research=sources+rubric/math audit" in rendered
    assert "skip on non-UI tasks" in rendered or "for UI tasks use DOM/layout checks" in rendered
    assert "Severity gate: FAIL only for a concrete violation" in rendered
    assert "Omit verdict_data.falsifier on PASS — never put 'none'" in rendered

    for forbidden in (
        "Win Node ESM",
        "pathToFileURL",
        "Test-Tamper Alert",
        "evidence matches SHA",
        "- Inspect screenshots with vision_analyze before judging.",
        "README / CLI operability commands verified by actual execution.",
    ):
        assert forbidden not in rendered, f"non-code judge leaked SWE directive: {forbidden!r}"

    # Direct review_sections check for folderless / is_non_code parity.
    sections = judge_pkt.review_sections({"is_non_code": True, "tamper_checked": True})
    joined = "\n\n".join(sections)
    assert "Test-Tamper Alert" not in joined
    assert judge_pkt.NON_CODE_RUBRIC[0] in joined
    assert "evidence matches SHA" not in joined


def test_code_and_non_code_packets_enforce_convergence_and_scoped_retries(bus_env):
    conn, tmp = bus_env.conn, bus_env.tmp
    proj = tmp / "app-repo"
    proj.mkdir()

    # Code judge packet keeps code defaults + targeted evidence + severity gate.
    sid_code = "sw-v354-code-judge"
    bus.scope_open(
        conn,
        root_swarm_id=sid_code,
        scope_id=sid_code,
        owner_session="primary-owner",
        tier="B",
        vision_anchor={"goal": "Build REST API service"},
        loop_spec={"domain_profile": "software", "project_root": str(proj)},
    )
    j_step = bus.step_create(
        conn,
        sid_code,
        name="verify-api",
        role_profile="verifier",
        lane_key="verifier-api",
        work_packet={"objective": "Verify API contract and tests.", "review_paths": ["src/api.py"], "project_root": str(proj)},
    )
    code_judge_text = work_packet.compile_work_packet(conn, sid_code, j_step)
    assert "Checks ran on candidate tree; evidence matches SHA." in code_judge_text
    assert "Win Node ESM: pathToFileURL(p).href" in code_judge_text
    assert "docs/research=citations+rubric" in code_judge_text
    assert "targeted, representative, non-redundant evidence set" in code_judge_text
    assert "targeted, non-redundant; no exhaustive sweeps" in code_judge_text
    assert "Severity gate: FAIL only for a concrete violation" in code_judge_text
    assert "Omit verdict_data.falsifier on PASS — never put 'none'" in code_judge_text
    assert "- Inspect screenshots with vision_analyze before judging." not in code_judge_text

    # Coordinator (code vs non-code) scaling hints & convergence rules.
    c_step = bus.step_create(
        conn,
        sid_code,
        name="coordinator",
        role_profile="coordinator",
        lane_key="coordinator",
        work_packet={"objective": "Coordinate API build.", "project_root": str(proj)},
    )
    code_coord_text = work_packet.compile_work_packet(conn, sid_code, c_step)
    assert "discovered host toolchain/runtime paths (runtime, test runner, browser if UI)" in code_coord_text
    assert "Convergence gate: fix only blocking/high-severity defects" in code_coord_text
    assert "1-2 targeted review/fix passes" in code_coord_text

    sid_nc_coord = "sw-v354-nc-coord"
    bus.scope_open(
        conn,
        root_swarm_id=sid_nc_coord,
        scope_id=sid_nc_coord,
        owner_session="primary-owner",
        tier="B",
        vision_anchor={"goal": "Draft policy whitepaper"},
        loop_spec={"domain_profile": "writing", "project_root": str(proj)},
    )
    nc_c_step = bus.step_create(
        conn,
        sid_nc_coord,
        name="coordinator",
        role_profile="coordinator",
        lane_key="coordinator",
        work_packet={"objective": "Coordinate policy whitepaper.", "project_root": str(proj)},
    )
    nc_coord_text = work_packet.compile_work_packet(conn, sid_nc_coord, nc_c_step)
    assert "env_runtime" not in nc_coord_text
    assert "drafts, tables, reports, or evidence" in nc_coord_text
    assert "Clean up any temporary files" in nc_coord_text
    assert "Convergence gate: fix only blocking/high-severity defects" in nc_coord_text

    # Child lead coordinator, root lead, code worker, non-code worker, and primary.
    child_lead_g = coord_pkt.guidance({"is_child_lead": True, "is_non_code": True})
    assert "Convergence gate:" in child_lead_g
    assert "drafts, tables, reports, or evidence" in child_lead_g

    lead_g = lead_pkt.guidance({"workstream": "core"})
    assert "Convergence gate: fix only blocking/high-severity defects" in lead_g
    assert "1-2 targeted review/fix passes" in lead_g

    code_worker_g = worker_pkt.guidance({"is_non_code": False, "scratch_dir": "/tmp/s"})
    assert "patch only reported blocking defects" in code_worker_g
    assert "no polish churn" in code_worker_g

    nc_worker_g = worker_pkt.guidance({"is_non_code": True, "scratch_dir": "/tmp/s"})
    assert "address only reported blocking defects" in nc_worker_g
    assert "no polish churn" in nc_worker_g
    assert not worker_pkt.has_code_jargon(nc_worker_g)

    # Judge direct guidance preserves warden read-only invariant + non-redundant evidence + re-verify rule.
    judge_g = judge_pkt.guidance({"role": "verifier", "scratch_dir": "/tmp/s"})
    assert "targeted, representative, non-redundant evidence set" in judge_g
    assert "re-verify only fixed defect + smoke." in judge_g
    warden_g = judge_pkt.guidance({"role": "warden", "scratch_dir": "/tmp/s"})
    assert "only in /tmp/s" not in warden_g

    # Primary seat + /swarm dispatch cover knowledge work + concise step objectives.
    pri_g = primary_pkt.guidance({})
    assert "knowledge-work" in pri_g and "<=2 KB" in pri_g
    dispatch = commands._primary_dispatch_content("Research global battery recycling economics", "")
    assert "knowledge-work" in dispatch and "<=2 KB" in dispatch


def test_schemas_budget_zero_mojibake_and_domain_neutral_descriptions():
    all_json = json.dumps(schemas.ALL_SCHEMAS)
    assert len(all_json) <= 14_000, f"ALL_SCHEMAS exceeded 14000 chars: {len(all_json)}"

    src = (PLUGIN_DIR / "schemas.py").read_text(encoding="utf-8")
    for bad in ("â€”", "â€¦", "â”€"):
        assert bad not in src, f"mojibake {bad!r} still present in schemas.py"

    art_desc = schemas.HIVE_ARTIFACT["description"]
    assert "reports" in art_desc and "tables" in art_desc and "data" in art_desc
    steps_desc = schemas.HIVE_SCOPE["parameters"]["properties"]["steps"]["description"]
    assert "synthesis" in steps_desc and "<=2KB" in steps_desc


def test_feature_catalog_titles_and_pack_labels_are_domain_neutral():
    all_feats = feature_catalog.all_features()
    for feat in all_feats:
        assert "v28 topology" not in feat["title"].lower(), feat
    assert feature_catalog.get_feature("mode:v28-topology:parallel")["title"] == "Orchestration mode: Parallel / fanout_gather"
    creative = feature_catalog.get_feature("domain_pack:creative.studio")
    assert creative is not None
    assert "Creative, Media & Document Studio" in creative["title"]
    assert "Creative & Game Studio" not in creative["title"]


def test_skills_and_manifest_standards_stay_within_budgets_and_domain_neutral():
    swarm_path = PLUGIN_DIR / "skills" / "swarm" / "SKILL.md"
    coop_path = PLUGIN_DIR / "skills" / "swarm-cooperation" / "SKILL.md"
    qa_ref_path = PLUGIN_DIR / "skills" / "swarm" / "references" / "qa-and-verification.md"

    swarm_txt = swarm_path.read_text(encoding="utf-8")
    coop_txt = coop_path.read_text(encoding="utf-8")
    qa_txt = qa_ref_path.read_text(encoding="utf-8")

    s_desc, _ = init._parse_skill_frontmatter(swarm_path)  # noqa: SLF001
    c_desc, _ = init._parse_skill_frontmatter(coop_path)  # noqa: SLF001

    assert len(swarm_txt.splitlines()) <= 30, len(swarm_txt.splitlines())
    assert len(s_desc) == 58, len(s_desc)
    assert len(coop_txt.splitlines()) <= 18, len(coop_txt.splitlines())
    assert len(c_desc) == 57, len(c_desc)

    for txt, label in ((swarm_txt, "swarm/SKILL.md"), (coop_txt, "swarm-cooperation/SKILL.md")):
        assert "research/docs" in txt, f"{label} missing research/docs proof"
        assert "pathToFileURL" not in txt, f"{label} still contains narrow pathToFileURL clause"
        assert "1-2 passes" in txt, f"{label} missing bounded convergence rule"

    assert "Single Integrated Gate & Bounded Convergence" in qa_txt
    assert "research/docs" in qa_txt

    plugin_yaml_head = "\n".join((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8").splitlines()[:6])
    pyproject_head = "\n".join((PLUGIN_DIR / "pyproject.toml").read_text(encoding="utf-8").splitlines()[:3])
    assert "Wave 28.1A" not in plugin_yaml_head
    assert "Wave 28.1A" not in pyproject_head
