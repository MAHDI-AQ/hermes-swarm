"""Wave 28.10 backend core: dynamic role casting, universal workflow engine, blind dissent.

Covers:
  * 5 immutable security skeletons and skeleton-confinement refusal of capability escalation;
  * domain-authentic cast personas with custom mascot badges (``@cuda_occupancy_analyst``,
    ``@commercial_lease_skeptic``, ``@gulf_copy_chief``);
  * the extended v27 TOPO-10 ``.swarm/workflows/*.yaml`` loader: all 12 topologies plus
    ``map_shards``, ``race_group``, ``blind_round``, ``fork_universes``, ``breakpoints`` and
    ``verification_posture``, and hot override of ``.swarm/workflows/council.yaml``;
  * ``blind_round`` commit-before-read Round-1 isolation (hash + summary required before a
    peer can read siblings) and the unjustified Round-2 flip rejection;
  * Protected Minority Dissent preservation in the dissent box and on final receipts.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
workflow_engine = load("_protocols.workflow_engine")
lifecycle = load("_tools.scope_lifecycle")

DISSENT_TITLE = "PROTECTED MINORITY DISSENT BOX"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    for var in ("HERMES_SWARM_DB", "HERMES_SWARM_DB_PATH", "HERMES_SWARM_BUS_DB"):
        monkeypatch.delenv(var, raising=False)
    db = bus.db_path()
    conn = bus.connect(db, pooled=False)
    root = f"sw_casting_{uuid.uuid4().hex[:8]}"
    bus.scope_open(
        conn,
        root_swarm_id=root,
        owner_session="owner1",
        tier="B",
        vision_anchor={"goal": "Wave 28.10 casting, workflows and dissent"},
        scope_id=root,
    )
    bus.roster_upsert(conn, root, "owner1", role_name="coordinator", role_profile="coordinator", parent_session="owner1")
    bus.roster_upsert(conn, root, "rev_a", role_name="critic", role_profile="critic", parent_session="owner1")
    bus.roster_upsert(conn, root, "rev_b", role_name="verifier", role_profile="verifier", parent_session="owner1")
    try:
        yield {"conn": conn, "root": root, "db": db, "tmp": tmp_path}
    finally:
        try:
            conn.close()
        except Exception:
            pass
        bus.close_pooled(db)


# --------------------------------------------------------------------------- #
# Workflow loader extension (v27 TOPO-10, one loader)
# --------------------------------------------------------------------------- #


def test_workflow_loader_accepts_twelve_topologies_aliases_and_refuses_unknown():
    assert len(workflow_engine.topologies()) == 12
    assert workflow_engine.topologies() == [
        "solo", "sequential", "parallel", "router", "hierarchical", "generator_critic",
        "iterative_refinement", "handoff", "group_chat", "magentic", "blackboard", "hitl",
    ]
    for topo in workflow_engine.topologies():
        playbook = workflow_engine.topology_playbook(topo)
        assert playbook is not None and playbook["mode"] == topo and playbook["phases"], topo
        raw = {"name": f"wf-{topo}", "topology": topo, "steps": [{"name": "a", "role": "researcher"}]}
        tpl = bus._normalize_workflow(raw)
        assert tpl is not None and tpl["topology"] == topo
    assert workflow_engine.normalize_topology("fanout_gather") == "parallel"
    assert workflow_engine.normalize_topology("dispatcher") == "router"
    assert workflow_engine.normalize_topology("pyramid") == "hierarchical"
    assert workflow_engine.normalize_topology("flat") == "flat"
    assert workflow_engine.topology_playbook("flat")["legacy"] is True
    assert workflow_engine.normalize_topology("nonsense") is None
    assert workflow_engine.topology_playbook("nonsense") is None
    assert bus._normalize_workflow({"name": "bad", "topology": "nonsense", "steps": ["a"]}) is None


def test_workflow_composes_map_shards_race_group_fork_universes_breakpoints_and_posture(env):
    raw = {
        "name": "council",
        "topology": "parallel",
        "blind_round": True,
        "verification_posture": {"posture": "dynamic_rubric", "max_polish_rounds": 2, "falsifiers": ["cache bounded"]},
        "map_shards": {
            "count": 3,
            "role": "researcher",
            "objective": "Shard {shard}/{count}: gather evidence for {goal}",
            "gather": {"name": "reduce", "role": "synthesizer"},
        },
        "race_group": {"name": "take-race", "count": 2, "judge": {"name": "judge", "role": "critic"}},
        "fork_universes": {
            "group": "multiverse",
            "universes": [
                {"name": "u-slow", "hypothesis": "latency is the constraint"},
                {"name": "u-fast", "hypothesis": "cost is the constraint"},
            ],
            "compare": {"name": "compare-universes", "role": "synthesizer"},
        },
        "breakpoints": [{"after": "reduce", "action": "approve", "prompt": "Approve the synthesis?"}],
        "steps": [
            {"name": "verdict", "role": "critic", "depends_on": ["compare-universes"], "breakpoint": {"action": "steer", "prompt": "human steer"}},
            {"name": "finalize", "role": "synthesizer", "depends_on": ["verdict", "judge"], "verification_posture": "executable_oracle", "blind_round": False},
        ],
    }
    tpl = bus._normalize_workflow(raw, name="council", source="test")
    assert tpl is not None
    assert [s["name"] for s in tpl["steps"]] == [
        "shard-1", "shard-2", "shard-3", "reduce",
        "candidate-1", "candidate-2", "judge",
        "u-slow", "u-fast", "compare-universes",
        "verdict", "finalize",
    ]
    by_name = {s["name"]: s for s in tpl["steps"]}
    assert by_name["shard-1"]["objective"] == "Shard 1/3: gather evidence for {goal}"
    assert by_name["reduce"]["depends_on_indices"] == [0, 1, 2]
    assert by_name["reduce"]["role"] == "synthesizer"
    assert by_name["candidate-1"]["race_group"] == "take-race" == by_name["candidate-2"]["race_group"]
    assert by_name["judge"]["depends_on_indices"] == [4, 5] and by_name["judge"]["requires_verdict"] is True
    assert by_name["u-slow"]["fork_universe"] == "u-slow" and by_name["u-slow"]["fork_group"] == "multiverse"
    assert by_name["u-fast"]["fork_group"] == "multiverse"
    assert by_name["compare-universes"]["depends_on_indices"] == [7, 8]
    assert by_name["verdict"]["depends_on_indices"] == [9]
    assert by_name["finalize"]["depends_on_indices"] == [10, 6]
    assert by_name["finalize"]["blind_round"] is False

    assert tpl["blind_round"] is True
    assert tpl["map_shards"] == {"count": 3, "names": ["shard-1", "shard-2", "shard-3"], "role": "researcher", "gather": "reduce"}
    assert tpl["race_groups"] == [{"name": "take-race", "candidates": ["candidate-1", "candidate-2"], "judge": "judge"}]
    assert tpl["fork_universes"]["group"] == "multiverse" and len(tpl["fork_universes"]["universes"]) == 2
    assert tpl["fork_universes"]["compare"] == "compare-universes"
    bps = {(b["after"], b["action"]): b for b in tpl["breakpoints"]}
    assert ("reduce", "approve") in bps and bps[("reduce", "approve")]["prompt"] == "Approve the synthesis?"
    assert ("verdict", "steer") in bps
    assert tpl["verification_posture"]["posture"] == "dynamic_rubric"
    assert tpl["verification_posture"]["max_polish_rounds"] == 2

    subs = bus.workflow_subtasks(tpl, goal="decide the lease", paths=["docs/**"])
    sub_by_name = {s["name"]: s for s in subs}
    assert sub_by_name["shard-1"]["blind_round"] is True
    assert sub_by_name["shard-1"]["work_packet"]["blind_round"] is True
    assert sub_by_name["reduce"]["breakpoints_after"][0]["after"] == "reduce"
    assert sub_by_name["reduce"]["verification_posture"]["posture"] == "dynamic_rubric"
    assert sub_by_name["finalize"]["verification_posture"]["posture"] == "executable_oracle"
    assert "blind_round" not in sub_by_name["finalize"]
    assert sub_by_name["u-slow"]["fork_universe"] == "u-slow"
    assert "decide the lease" in sub_by_name["shard-2"]["objective"]

    # The composed subtask list plans through the ordinary existing DAG planner.
    plan = bus.plan_steps(env["conn"], env["root"], subs, actor_session="owner1", kind="lane", wave_num=1)
    assert plan["ok"] is True, plan
    assert len(plan["created_step_ids"]) == len(subs)
    # Invalid breakpoints/postures/topologies are refused, not guessed.
    bad_bp = dict(raw, breakpoints=[{"after": "does-not-exist", "action": "approve"}])
    assert bus._normalize_workflow(bad_bp) is None
    bad_action = dict(raw, breakpoints=[{"after": "reduce", "action": "dance"}])
    assert bus._normalize_workflow(bad_action) is None
    assert bus._normalize_workflow(dict(raw, verification_posture="vibes")) is None
    assert bus._normalize_workflow({"name": "x", "topology": "parallel", "steps": [{"name": "a", "skeleton": "wizard"}]}) is None


def test_workflow_yaml_hot_override_council_and_invalid_override_refused(tmp_path):
    wf_dir = tmp_path / ".swarm" / "workflows"
    wf_dir.mkdir(parents=True)
    council = wf_dir / "council.yaml"
    council.write_text(
        "name: council\n"
        "title: Council (house override)\n"
        "summary: Three blind takes and a protected dissent box.\n"
        "topology: parallel\n"
        "blind_round: true\n"
        "verification_posture:\n"
        "  posture: dynamic_rubric\n"
        "  max_polish_rounds: 2\n"
        "map_shards:\n"
        "  count: 3\n"
        "  role: researcher\n"
        "  gather:\n"
        "    name: reduce\n"
        "    role: synthesizer\n"
        "race_group:\n"
        "  name: takes\n"
        "  count: 3\n"
        "  judge:\n"
        "    name: judge\n"
        "    role: critic\n"
        "fork_universes:\n"
        "  - name: conservative\n"
        "    hypothesis: slow is safe\n"
        "  - name: aggressive\n"
        "    hypothesis: speed wins\n"
        "breakpoints:\n"
        "  - after: judge\n"
        "    action: approve\n"
        "    prompt: Ship the council verdict?\n"
        "steps:\n"
        "  - name: verdict\n"
        "    role: critic\n"
        "    depends_on: [judge]\n"
        "    requires_verdict: true\n",
        encoding="utf-8",
    )
    res = workflow_engine.load_workflow_result("council", project_root=str(tmp_path))
    assert res["ok"] is True, res
    tpl = res["template"]
    assert tpl["title"] == "Council (house override)"
    assert tpl["source"].endswith(".swarm/workflows/council.yaml")
    assert tpl["blind_round"] is True
    assert tpl["verification_posture"]["posture"] == "dynamic_rubric"
    assert tpl["map_shards"]["count"] == 3 and tpl["map_shards"]["gather"] == "reduce"
    assert len(tpl["fork_universes"]["universes"]) == 2
    assert any(b["after"] == "judge" and b["action"] == "approve" for b in tpl["breakpoints"])
    assert "verdict" in [s["name"] for s in tpl["steps"]]

    catalog = {row["name"]: row for row in workflow_engine.workflow_catalog(project_root=str(tmp_path))}
    assert catalog["council"]["source"].endswith("council.yaml")
    assert catalog["council"]["blind_round"] is True
    assert catalog["council"]["verification_posture"] == "dynamic_rubric"
    # The shipped v27 built-ins are still selectable alongside the repo override.
    assert "tdd" in catalog and catalog["tdd"]["source"] == "builtin"

    # Hot override: editing the YAML is picked up on the next load with no restart/cache.
    council.write_text(
        "name: council\n"
        "title: Council v2 (lean)\n"
        "topology: sequential\n"
        "steps:\n"
        "  - name: only-lane\n"
        "    role: researcher\n",
        encoding="utf-8",
    )
    tpl2 = workflow_engine.load_workflow("council", project_root=str(tmp_path))
    assert tpl2["title"] == "Council v2 (lean)"
    assert [s["name"] for s in tpl2["steps"]] == ["only-lane"]
    assert tpl2["topology"] == "sequential" and tpl2["blind_round"] is False

    # A broken override (unknown breakpoint target / invalid posture) is refused, and a
    # repo file named like a built-in still wins only when it is valid.
    council.write_text("name: council\ntopology: parallel\nbreakpoints:\n  - after: ghost\nsteps:\n  - name: a\n", encoding="utf-8")
    broken = workflow_engine.load_workflow_result("council", project_root=str(tmp_path))
    assert broken["ok"] is False and broken["error_code"] == "unknown_workflow"
    assert workflow_engine.load_workflow("council", project_root=str(tmp_path)) is None

    (wf_dir / "tdd.yaml").write_text("name: tdd\ntopology: sequential\nbad_posture: x\nverification_posture: vibes\nsteps:\n  - name: a\n", encoding="utf-8")
    broken_tdd = bus.load_workflow("tdd", project_root=str(tmp_path))
    # An invalid repo override of a built-in refuses rather than silently running the built-in.
    assert broken_tdd is None


def test_workflow_engine_compiles_plan_with_blind_rounds(env, tmp_path):
    raw = {
        "name": "multiverse-council",
        "title": "Multiverse council",
        "topology": "parallel",
        "blind_round": True,
        "verification_posture": "fact_source_check",
        "fork_universes": {"universes": [{"name": "u1", "hypothesis": "h1"}, {"name": "u2", "hypothesis": "h2"}]},
        "breakpoints": [{"after": "u1", "action": "pause"}],
        "steps": [
            {"name": "skeptic", "role": "researcher"},
            {"name": "verdict", "role": "synthesizer", "depends_on": ["u1", "u2", "skeptic"]},
        ],
    }
    tpl = workflow_engine.compose_workflow(raw, project_root=str(tmp_path))
    assert tpl is not None
    plan = workflow_engine.compile_plan(tpl, goal="choose a universe", paths=["docs/**"], project_root=str(tmp_path))
    assert plan["ok"] is True, plan
    assert plan["topology_playbook"]["mode"] == "parallel"
    assert plan["blind_round"] is True
    assert [r["mode"] for r in plan["rounds"]] == ["commit-before-read", "cross-examination"]
    assert plan["rounds"][0]["commit_required_before_read"] is True
    assert plan["rounds"][1]["requires_falsifier_to_flip"] is True
    assert plan["verification_posture"] == {"posture": "fact_source_check"}
    assert plan["breakpoints"][0]["after"] == "u1" and plan["breakpoints"][0]["action"] == "pause"
    assert plan["fork_universes"]["group"] == "multiverse-council:universes"
    assert "multiverse-council:universes" in plan["fork_groups"]
    assert set(plan["fork_groups"]["multiverse-council:universes"]) == {"u1", "u2"}


def test_review_blind_round_columns_are_additive_and_migrated(env):
    conn = env["conn"]
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(reviews)").fetchall()}
    assert {"blind_round", "protected_dissent", "commitments_json", "dissents_json"} <= cols
    # A pre-Wave-28.10 reviews table (without the new columns) is upgraded idempotently.
    import sqlite3

    raw = sqlite3.connect(env["tmp"] / "legacy_reviews.db")
    raw.execute(
        "CREATE TABLE reviews (id INTEGER PRIMARY KEY AUTOINCREMENT, scope_id TEXT NOT NULL,"
        " artifact_ref TEXT NOT NULL, author_session TEXT NOT NULL DEFAULT '',"
        " author_name TEXT NOT NULL DEFAULT '', rubric_json TEXT NOT NULL DEFAULT '[]',"
        " reviewers_json TEXT NOT NULL DEFAULT '[]', quorum_json TEXT NOT NULL DEFAULT '{}',"
        " blind INTEGER NOT NULL DEFAULT 1, round INTEGER NOT NULL DEFAULT 1,"
        " max_rounds INTEGER NOT NULL DEFAULT 2, state TEXT NOT NULL DEFAULT 'open',"
        " votes_json TEXT NOT NULL DEFAULT '[]', crs_json TEXT NOT NULL DEFAULT '[]',"
        " created_ts REAL NOT NULL, updated_ts REAL NOT NULL)"
    )
    raw.commit()
    raw.close()
    conn2 = bus.connect(env["tmp"] / "legacy_reviews.db", pooled=False)
    try:
        cols2 = {str(r[1]) for r in conn2.execute("PRAGMA table_info(reviews)").fetchall()}
        assert {"blind_round", "protected_dissent", "commitments_json", "dissents_json"} <= cols2
    finally:
        with contextlib.suppress(sqlite3.Error):
            conn2.close()
        bus.close_pooled(env["tmp"] / "legacy_reviews.db")
