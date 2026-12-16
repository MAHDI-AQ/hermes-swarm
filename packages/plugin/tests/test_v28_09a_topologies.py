"""Wave 28.9A core topology engine focused tests.

Covers:
  * all 12 canonical topologies in the registry, alias normalization, and error paths;
  * deterministic auto-selection rules (``select_topology``);
  * execution plan builders for every topology: shapes, edges, stages, params, JSON safety;
  * plan validation (cycles, bad refs, duplicate ids, edge mirroring);
  * ``CriticalSteps`` telemetry math: ``critical_steps``, ``total_steps``, ``parallel_speedup_factor``;
  * ``iterative_refinement`` numeric keep/revert loop (max/min, target, patience, unlimited);
  * ``handoff`` decentralized 3-peer baton chain with zero coordinator;
  * router scoring, group_chat speaker selection, blackboard fact triggers, HITL checkpoints;
  * ``magentic_ledger`` dual-ledger persistence, stall detection, replanning, and sanitization.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest
from _kit import load

topo = load("_protocols.topologies")
ledger = load("_protocols.magentic_ledger")

CANONICAL = (
    "solo", "sequential", "parallel", "router", "hierarchical", "generator_critic",
    "iterative_refinement", "handoff", "group_chat", "magentic", "blackboard", "hitl",
)


# ── registry & normalization ─────────────────────────────────────────────────
def test_registry_lists_all_twelve_canonical_topologies():
    assert topo.TOPOLOGY_IDS == CANONICAL
    assert topo.CANONICAL_TOPOLOGIES == CANONICAL
    specs = topo.list_topologies()
    assert [s["id"] for s in specs] == list(CANONICAL)
    for spec in specs:
        assert spec["title"]
        assert spec["family"]
        assert spec["description"]
        assert isinstance(spec["aliases"], list)
        assert isinstance(spec["default_params"], dict)
        json.dumps(spec)
    # Flags match the topology semantics.
    assert topo.topology_spec("hierarchical")["coordinator"] is True
    assert topo.topology_spec("magentic")["coordinator"] is True
    assert topo.topology_spec("handoff")["coordinator"] is False
    assert topo.topology_spec("parallel")["parallel"] is True
    assert topo.topology_spec("hitl")["requires_human"] is True
    assert topo.topology_spec("solo")["requires_human"] is False
    with pytest.raises(topo.UnknownTopologyError):
        topo.topology_spec("nope")


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("solo", "solo"),
        ("Solo-Turbo", "solo"),
        ("  SOLO  ", "solo"),
        ("single", "solo"),
        ("sequential", "sequential"),
        ("pipeline", "sequential"),
        ("linear", "sequential"),
        ("fanout_gather", "parallel"),
        ("fanout-gather", "parallel"),
        ("fanout gather", "parallel"),
        ("map-reduce", "parallel"),
        ("dispatcher", "router"),
        ("router", "router"),
        ("pyramid", "hierarchical"),
        ("hierarchical", "hierarchical"),
        ("generator-critic", "generator_critic"),
        ("generator_critic", "generator_critic"),
        ("maker-critic", "generator_critic"),
        ("iterative-refinement", "iterative_refinement"),
        ("iterative", "iterative_refinement"),
        ("baton", "handoff"),
        ("baton_pass", "handoff"),
        ("hand-off", "handoff"),
        ("group-chat", "group_chat"),
        ("groupchat", "group_chat"),
        ("dual_ledger", "magentic"),
        ("magentic", "magentic"),
        ("managed", "magentic"),
        ("stigmergy", "blackboard"),
        ("blackboard", "blackboard"),
        ("human-in-the-loop", "hitl"),
        ("human_in_the_loop", "hitl"),
        ("hitl", "hitl"),
        ("@parallel", "parallel"),
        ("/swarm --mode pyramid", "hierarchical"),
    ],
)
def test_normalize_topology_aliases(raw, expected):
    assert topo.normalize_topology(raw) == expected
    assert topo.is_topology(raw) is True


def test_normalize_topology_unknown_and_coerce():
    assert topo.is_topology("quantum") is False
    with pytest.raises(topo.UnknownTopologyError) as excinfo:
        topo.normalize_topology("quantum")
    assert "solo" in str(excinfo.value) and "blackboard" in str(excinfo.value)
    assert topo.coerce_topology("quantum") == "solo"
    assert topo.coerce_topology("", default="sequential") == "sequential"
    assert topo.coerce_topology(None) == "solo"
    assert topo.normalize_topology("quantum", strict=False, default="router") == "router"


# ── selection ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "kwargs,expected",
    [
        ({}, "solo"),
        ({"task_count": 4}, "parallel"),
        ({"parallel_width": 3}, "parallel"),
        ({"task_count": 2, "coupling": 0.9}, "sequential"),
        ({"task_count": 2, "coupling": 0.2}, "parallel"),
        ({"verification": True}, "generator_critic"),
        ({"verification": True, "task_count": 4}, "parallel"),
        ({"debate": True}, "group_chat"),
        ({"needs_triage": True}, "router"),
        ({"tiers": 2}, "hierarchical"),
        ({"team_size": 9}, "hierarchical"),
        ({"needs_handoff_chain": True}, "handoff"),
        ({"unknown_environment": True}, "magentic"),
        ({"has_metric_target": True}, "iterative_refinement"),
        ({"has_facts_triggers": True}, "blackboard"),
        ({"requires_approval": True}, "hitl"),
        ({"risk": 0.9}, "hitl"),
        ({"risk": 0.2}, "solo"),
        ({"risk": 0.79, "risk_threshold": 0.8}, "solo"),
        ({"risk": 0.8, "risk_threshold": 0.8}, "hitl"),
    ],
)
def test_select_topology_auto_rules(kwargs, expected):
    res = topo.select_topology("ship the feature", **kwargs)
    assert res["mode"] == expected
    assert res["topology"] == expected
    assert res["explicit"] is False
    assert res["reason"]
    assert set(res["scores"]) == set(CANONICAL)
    assert res["scores"][expected] == 1.0
    assert sum(res["scores"].values()) == 1.0
    assert res["inputs"]["goal"] == "ship the feature"
    json.dumps(res)


def test_select_topology_priority_and_explicit():
    # Risk/approval beats a metric objective; metric beats triggers; etc.
    res = topo.select_topology("tune kernel", has_metric_target=True, requires_approval=True)
    assert res["mode"] == "hitl"
    res = topo.select_topology("tune kernel", has_metric_target=True, has_facts_triggers=True)
    assert res["mode"] == "iterative_refinement"
    res = topo.select_topology("x", has_facts_triggers=True, unknown_environment=True)
    assert res["mode"] == "blackboard"
    res = topo.select_topology("x", unknown_environment=True, needs_triage=True)
    assert res["mode"] == "magentic"
    res = topo.select_topology("x", needs_triage=True, tiers=3)
    assert res["mode"] == "router"
    res = topo.select_topology("x", tiers=3, needs_handoff_chain=True)
    assert res["mode"] == "hierarchical"

    # Explicit mode always wins and accepts aliases.
    res = topo.select_topology("x", explicit="pyramid", requires_approval=True)
    assert res == {
        "mode": "hierarchical",
        "topology": "hierarchical",
        "reason": "explicit",
        "explicit": True,
        "inputs": {"goal": "x"},
        "scores": {tid: (1.0 if tid == "hierarchical" else 0.0) for tid in CANONICAL},
    }
    res = topo.select_topology("x", explicit="auto", task_count=3)
    assert res["mode"] == "parallel" and res["explicit"] is False
    with pytest.raises(topo.UnknownTopologyError):
        topo.select_topology("x", explicit="bogus")


# ── execution plans: all 12 ──────────────────────────────────────────────────
_PLAN_OPTIONS = {
    "solo": {},
    "sequential": {"stages": ["scope", "implement", "verify"]},
    "parallel": {"shards": 4},
    "router": {"specialists": [{"name": "@builder", "keywords": ["build", "implement"]}, "@researcher"]},
    "hierarchical": {"leads": 2, "workers_per_lead": 2},
    "generator_critic": {"max_rounds": 2},
    "iterative_refinement": {"target_metric": 100.0, "patience_rounds": 3, "direction": "max", "benchmark_cmd": "pytest -q"},
    "handoff": {"peers": ["@researcher", "@builder", "@reviewer"]},
    "group_chat": {"peers": ["@a", "@b", "@c"], "speaker_strategy": "relevance"},
    "magentic": {"stall_rounds": 2, "max_rounds": 5},
    "blackboard": {"facts_triggers": {"artifact.contract": ["@verifier", "@builder"], "goal.*": ["@researcher"]}},
    "hitl": {"stages": ["plan", "execute"], "risk_threshold": 0.7},
}


@pytest.mark.parametrize("mode", CANONICAL)
def test_all_twelve_plans_validate_and_serialize(mode):
    plan = topo.build_execution_plan(mode, goal=f"goal for {mode}", **_PLAN_OPTIONS[mode])
    assert plan["mode"] == mode
    assert plan["topology"] == mode
    assert plan["goal"] == f"goal for {mode}"
    assert plan["title"]
    check = topo.validate_plan(plan)
    assert check == {"ok": True, "errors": []}, check
    ids = [n["id"] for n in plan["nodes"]]
    assert ids and len(ids) == len(set(ids))
    assert topo.topological_order(plan) and set(topo.topological_order(plan)) == set(ids)
    for node in plan["nodes"]:
        assert set(node) == {"id", "kind", "role", "label", "stage", "depends_on", "params"}
        assert node["stage"] in [s["id"] for s in plan["stages"]]
    assert len(plan["edges"]) == sum(len(n["depends_on"]) for n in plan["nodes"])
    assert isinstance(plan["feedback"], list)
    roundtrip = json.loads(json.dumps(plan))
    assert roundtrip == plan
    # Alias dispatch produces the same plan shape.
    alias_plan = topo.build_execution_plan(mode.upper().replace("_", "-"), goal="x", **_PLAN_OPTIONS[mode])
    assert alias_plan["mode"] == mode
    assert topo.validate_plan(alias_plan)["ok"] is True


def test_plan_specific_shapes_solo_sequential_parallel():
    solo = topo.build_execution_plan("solo", goal="fix typo")
    assert [n["id"] for n in solo["nodes"]] == ["solo-1"]
    assert solo["edges"] == []
    assert solo["coordinator"] is False
    assert solo["options"]["delegation_hops"] == 0
    assert solo["options"]["tools"] == "full"
    assert solo["requires_human"] is False

    seq = topo.build_execution_plan("sequential", stages=["scope", "implement", "verify"])
    assert [n["id"] for n in seq["nodes"]] == ["seq-1", "seq-2", "seq-3"]
    assert seq["edges"] == [["seq-1", "seq-2"], ["seq-2", "seq-3"]]
    assert [s["id"] for s in seq["stages"]] == ["stage_1", "stage_2", "stage_3"]
    assert seq["stages"][1]["depends_on"] == ["stage_1"]
    assert seq["options"]["artifact_flow"] is True
    assert seq["options"]["stage_count"] == 3
    assert all(n["params"]["passes"] == "typed_artifact" for n in seq["nodes"])
    assert seq["nodes"][1]["params"]["input_from"] == "seq-1"
    # int stages shorthand
    assert len(topo.build_sequential_plan(stages=2)["nodes"]) == 2

    par = topo.build_execution_plan("parallel", shards=4)
    shard_ids = [f"shard-{i}" for i in range(1, 5)]
    gather = [n for n in par["nodes"] if n["id"] == "gather-1"][0]
    assert gather["kind"] == "gather" and gather["role"] == "synthesizer"
    assert gather["depends_on"] == shard_ids
    assert par["options"]["fanout_width"] == 4
    assert par["parallel"] is True
    assert [s["id"] for s in par["stages"]] == ["fanout", "gather"]
    assert par["stages"][1]["depends_on"] == ["fanout"]

    named = topo.build_parallel_plan(shards=[{"name": "api", "role": "reviewer_api"}, "ui"])
    assert [n["role"] for n in named["nodes"][:-1]] == ["reviewer_api", "ui"]
    assert named["nodes"][-1]["depends_on"] == ["shard-1", "shard-2"]
    # default shard count
    assert topo.build_parallel_plan()["options"]["fanout_width"] == 3


def test_plan_specific_shapes_router_hierarchical_generator_critic():
    router = topo.build_router_plan(
        "build and implement a python parser",
        specialists=[
            {"name": "@builder", "keywords": ["build", "implement", "code"]},
            {"name": "@researcher", "keywords": ["research", "find"]},
            {"name": "@verifier", "keywords": ["verify", "test"]},
        ],
    )
    assert router["options"]["selected"] == "@builder"
    assert router["options"]["ownership_transfer"] == "100%"
    router_node = [n for n in router["nodes"] if n["id"] == "router-1"][0]
    target = [n for n in router["nodes"] if n["id"] == "specialist-1"][0]
    assert router_node["kind"] == "router" and router_node["role"] == "dispatcher"
    assert router_node["params"]["ownership_transfer"] == "100%"
    assert target["role"] == "@builder"
    assert target["depends_on"] == ["router-1"]
    assert target["params"]["ownership"] == "100%"
    assert [s["id"] for s in router["stages"]] == ["triage", "execute"]
    assert router["edges"] == [["router-1", "specialist-1"]]
    # default specialists with a goal naming one specialist
    routed = topo.build_router_plan("ask the researcher to find sources")
    assert routed["options"]["selected"] == "researcher"

    hier = topo.build_hierarchical_plan(leads=2, workers_per_lead=2)
    ids = [n["id"] for n in hier["nodes"]]
    assert ids == ["coord-1", "lead-1", "lead-2", "worker-1-1", "worker-1-2", "worker-2-1", "worker-2-2"]
    assert hier["coordinator"] is True
    assert hier["options"]["depth"] == 3
    assert hier["options"]["tier_count"] == 3
    by_id = {n["id"]: n for n in hier["nodes"]}
    assert by_id["coord-1"]["kind"] == "coordinator"
    assert by_id["lead-1"]["depends_on"] == ["coord-1"]
    assert by_id["lead-2"]["depends_on"] == ["coord-1"]
    assert by_id["worker-1-2"]["depends_on"] == ["lead-1"]
    assert by_id["worker-2-2"]["depends_on"] == ["lead-2"]
    assert by_id["worker-1-1"]["params"]["workstream"] == "ws-1"
    assert len(hier["edges"]) == 6
    assert [s["id"] for s in hier["stages"]] == ["tier-0", "tier-1", "tier-2"]
    no_workers = topo.build_hierarchical_plan(leads=["alpha", "beta"], workers_per_lead=0)
    assert no_workers["options"]["depth"] == 2
    assert [n["role"] for n in no_workers["nodes"] if n["kind"] == "lead"] == ["alpha", "beta"]

    gc = topo.build_generator_critic_plan("write the parser", max_rounds=4)
    assert [n["id"] for n in gc["nodes"]] == ["generator-1", "critic-1"]
    assert gc["nodes"][1]["kind"] == "critic"
    assert gc["nodes"][1]["depends_on"] == ["generator-1"]
    assert gc["nodes"][1]["params"]["blinded"] is True
    assert gc["nodes"][1]["params"]["verdict_required"] is True
    assert gc["feedback"] == [{
        "from": "critic-1", "to": "generator-1", "until": "oracle_pass", "max_rounds": 4,
    }]
    assert gc["options"]["max_rounds"] == 4
    assert gc["options"]["blinded_critic"] is True
    assert gc["coordinator"] is False


def test_plan_specific_shapes_iterative_refinement():
    plan = topo.build_iterative_refinement_plan(
        "tune kernel latency",
        target_metric=12.5,
        patience_rounds=3,
        direction="min",
        metric_pattern=r"latency=([\d.]+)",
        benchmark_cmd="python bench.py",
        max_rounds=0,
    )
    assert [n["id"] for n in plan["nodes"]] == ["baseline-1", "modify-1", "benchmark-1", "decide-1"]
    assert plan["edges"] == [
        ["baseline-1", "modify-1"],
        ["modify-1", "benchmark-1"],
        ["benchmark-1", "decide-1"],
    ]
    assert [n["kind"] for n in plan["nodes"]] == ["benchmark", "agent", "benchmark", "decider"]
    bench = plan["nodes"][2]
    assert bench["params"]["command"] == "python bench.py"
    assert bench["params"]["pattern"] == r"latency=([\d.]+)"
    assert bench["params"]["parse_metric"] is True
    decide = plan["nodes"][3]
    assert decide["params"]["target_metric"] == 12.5
    assert decide["params"]["patience_rounds"] == 3
    assert decide["params"]["direction"] == "min"
    assert decide["params"]["keep_or_revert"] is True
    assert plan["options"]["target_metric"] == 12.5
    assert plan["options"]["patience_rounds"] == 3
    assert plan["options"]["direction"] == "min"
    assert plan["feedback"] == [{
        "from": "decide-1", "to": "modify-1", "until": "target_met_or_plateau", "max_rounds": 4,
    }]
    # patience 0 => unlimited loop (max_rounds 0)
    unlimited = topo.build_iterative_refinement_plan(patience_rounds=0)
    assert unlimited["feedback"][0]["max_rounds"] == 0
    assert unlimited["options"]["patience_rounds"] == 0
    # explicit max_rounds caps feedback
    capped = topo.build_iterative_refinement_plan(patience_rounds=5, max_rounds=2)
    assert capped["feedback"][0]["max_rounds"] == 2
    with pytest.raises(ValueError):
        topo.build_iterative_refinement_plan(direction="sideways")


def test_plan_specific_shapes_handoff_group_chat_magentic_blackboard_hitl():
    handoff = topo.build_handoff_plan(peers=["@researcher", "@builder", "@reviewer"])
    assert [n["id"] for n in handoff["nodes"]] == ["peer-1", "peer-2", "peer-3"]
    assert handoff["edges"] == [["peer-1", "peer-2"], ["peer-2", "peer-3"]]
    assert handoff["coordinator"] is False
    assert handoff["options"]["peers"] == ["@researcher", "@builder", "@reviewer"]
    assert handoff["options"]["decentralized"] is True
    assert handoff["options"]["coordinator"] is False
    batons = [n["params"]["baton_to"] for n in handoff["nodes"]]
    assert batons == ["@builder", "@reviewer", ""]
    assert handoff["nodes"][0]["params"]["receives_from"] == ""
    assert handoff["nodes"][2]["params"]["receives_from"] == "@builder"
    assert all(n["kind"] == "peer" for n in handoff["nodes"])
    # default 3-peer chain
    assert len(topo.build_handoff_plan()["nodes"]) == 3

    chat = topo.build_group_chat_plan(peers=["@a", "@b", "@c"], speaker_strategy="relevance", max_turns=4)
    assert [n["id"] for n in chat["nodes"]] == ["selector-1", "speaker-1", "speaker-2", "speaker-3"]
    assert chat["nodes"][0]["kind"] == "selector"
    assert chat["nodes"][0]["params"]["strategy"] == "relevance"
    assert all(n["depends_on"] == ["selector-1"] for n in chat["nodes"][1:])
    assert chat["options"]["max_turns"] == 4
    assert chat["options"]["speaker_strategy"] == "relevance"
    assert chat["options"]["shared_room"] is True
    assert chat["coordinator"] is False
    assert topo.build_group_chat_plan()["options"]["max_turns"] == 6
    with pytest.raises(ValueError):
        topo.build_group_chat_plan(speaker_strategy="random")

    mag = topo.build_magentic_plan(specialists=["@researcher", "@builder"], stall_rounds=3, max_rounds=4)
    assert [n["id"] for n in mag["nodes"]] == [
        "manager-1", "ledger-task", "ledger-progress", "specialist-1", "stall-check-1",
    ]
    assert mag["coordinator"] is True
    by_id = {n["id"]: n for n in mag["nodes"]}
    assert by_id["manager-1"]["kind"] == "manager"
    assert by_id["manager-1"]["params"]["replan_on_stall"] is True
    assert by_id["ledger-task"]["kind"] == "ledger"
    assert by_id["ledger-task"]["params"]["file"] == "task_ledger.json"
    assert by_id["ledger-task"]["params"]["fields"] == ["facts", "assumptions", "plan"]
    assert by_id["ledger-progress"]["params"]["file"] == "progress_ledger.json"
    assert by_id["specialist-1"]["depends_on"] == ["manager-1", "ledger-task", "ledger-progress"]
    assert by_id["stall-check-1"]["kind"] == "gate"
    assert by_id["stall-check-1"]["params"]["stall_rounds"] == 3
    assert mag["feedback"] == [{
        "from": "stall-check-1", "to": "manager-1", "until": "stall_replan", "max_rounds": 4,
    }]
    assert mag["options"]["ledger_dir"] == "missions/<scope_id>/coordinator/"
    assert mag["options"]["stall_rounds"] == 3
    assert mag["options"]["dual_ledger"] is True

    bb = topo.build_blackboard_plan(
        facts_triggers={"artifact.contract": ["@verifier", "@builder"], "goal.*": ["@researcher", "@verifier"]}
    )
    assert bb["coordinator"] is False
    board = bb["nodes"][0]
    assert board["id"] == "blackboard-1" and board["kind"] == "blackboard"
    assert board["params"]["subscribe_facts_json"] == [
        {"pattern": "artifact.contract", "agents": ["@verifier", "@builder"]},
        {"pattern": "goal.*", "agents": ["@researcher", "@verifier"]},
    ]
    subs = {n["role"]: n for n in bb["nodes"][1:]}
    assert [n["role"] for n in bb["nodes"][1:]] == ["@verifier", "@builder", "@researcher"]
    assert subs["@verifier"]["depends_on"] == ["blackboard-1"]
    assert subs["@verifier"]["params"]["subscriptions"] == ["artifact.contract", "goal.*"]
    assert subs["@builder"]["params"]["subscriptions"] == ["artifact.contract"]
    assert bb["options"]["subscribers"] == ["@verifier", "@builder", "@researcher"]
    assert bb["options"]["reactive"] is True
    assert [s["id"] for s in bb["stages"]] == ["board", "react"]

    hitl = topo.build_hitl_plan(stages=["plan", "execute", "ship"], risk_threshold=0.7)
    assert [n["id"] for n in hitl["nodes"]] == [
        "work-1", "gate-1", "work-2", "gate-2", "work-3", "gate-3",
    ]
    assert hitl["requires_human"] is True
    gates = [n for n in hitl["nodes"] if n["kind"] == "checkpoint"]
    assert len(gates) == 3
    assert gates[0]["role"] == "human"
    assert gates[0]["params"]["actions"] == ["pause", "approve", "steer"]
    assert gates[0]["params"]["risk_threshold"] == 0.7
    assert gates[0]["params"]["auto_approve_below"] == 0.7
    assert gates[0]["params"]["checkpoint_for"] == "plan"
    # chain: work-1 -> gate-1 -> work-2 -> gate-2 -> work-3 -> gate-3
    assert hitl["edges"] == [
        ["work-1", "gate-1"], ["gate-1", "work-2"], ["work-2", "gate-2"],
        ["gate-2", "work-3"], ["work-3", "gate-3"],
    ]
    # subset of checkpoints only gates those stages
    partial = topo.build_hitl_plan(stages=["plan", "execute", "ship"], checkpoints=["execute"])
    assert [n["id"] for n in partial["nodes"]] == ["work-1", "work-2", "gate-2", "work-3"]
    assert partial["options"]["checkpoints"] == ["execute"]
    # explicit empty checkpoint list disables human requirement
    none_gated = topo.build_hitl_plan(stages=["plan"], checkpoints=[])
    assert none_gated["requires_human"] is False
    assert all(n["kind"] != "checkpoint" for n in none_gated["nodes"])


def test_build_execution_plan_rejects_unknown():
    with pytest.raises(topo.UnknownTopologyError):
        topo.build_execution_plan("teleport")
    with pytest.raises(topo.UnknownTopologyError):
        topo.build_execution_plan("")


# ── validation ───────────────────────────────────────────────────────────────
def test_plan_validation_detects_cycles_and_bad_refs():
    plan = topo.build_execution_plan("sequential", stages=["a", "b", "c"])
    assert topo.validate_plan(plan)["ok"] is True

    # cycle: seq-1 depends on seq-3
    cyc = copy.deepcopy(plan)
    cyc["nodes"][0]["depends_on"] = ["seq-3"]
    cyc["edges"].append(["seq-3", "seq-1"])
    res = topo.validate_plan(cyc)
    assert res["ok"] is False
    assert any("cycle" in e for e in res["errors"])

    # unknown dependency
    bad_dep = copy.deepcopy(plan)
    bad_dep["nodes"][1]["depends_on"] = ["ghost"]
    bad_dep["edges"] = [["seq-2", "seq-3"]]
    res = topo.validate_plan(bad_dep)
    assert res["ok"] is False
    assert any("unknown node 'ghost'" in e for e in res["errors"])

    # duplicate node id
    dup = copy.deepcopy(plan)
    dup["nodes"][1]["id"] = "seq-1"
    res = topo.validate_plan(dup)
    assert res["ok"] is False
    assert any("duplicate node id" in e for e in res["errors"])

    # unknown stage reference
    bad_stage = copy.deepcopy(plan)
    bad_stage["nodes"][0]["stage"] = "nowhere"
    res = topo.validate_plan(bad_stage)
    assert res["ok"] is False
    assert any("unknown stage 'nowhere'" in e for e in res["errors"])

    # edge mismatch
    edge_mismatch = copy.deepcopy(plan)
    edge_mismatch["edges"] = []
    res = topo.validate_plan(edge_mismatch)
    assert res["ok"] is False
    assert any("edges do not match" in e for e in res["errors"])

    # empty / malformed plans
    assert topo.validate_plan({"mode": "solo", "nodes": []})["ok"] is False
    assert topo.validate_plan("nope")["ok"] is False  # type: ignore[arg-type]
    assert topo.validate_plan({"mode": "bogus", "nodes": [{"id": "a"}]})["ok"] is False


# ── CriticalSteps telemetry ──────────────────────────────────────────────────
def test_critical_telemetry_parallel_speedup_math():
    plan = topo.build_parallel_plan(shards=4)
    counts = {f"shard-{i}": 3 for i in range(1, 5)}
    counts["gather-1"] = 1
    tele = topo.compute_critical_telemetry(plan, counts)
    assert tele["total_steps"] == 13.0
    assert tele["critical_steps"] == 4.0
    assert tele["parallel_speedup_factor"] == 3.25
    assert tele["critical_path"] == ["shard-1", "gather-1"]
    assert tele["node_count"] == 5
    assert tele["mode"] == "parallel"
    assert tele["node_steps"]["shard-1"] == 3.0
    json.dumps(tele)
    assert topo.critical_telemetry is topo.compute_critical_telemetry
    assert topo.plan_critical_telemetry is topo.compute_critical_telemetry

    # Default weights of 1: 5 total, critical 2, speedup 2.5.
    default_tele = topo.compute_critical_telemetry(plan)
    assert default_tele["total_steps"] == 5.0
    assert default_tele["critical_steps"] == 2.0
    assert default_tele["parallel_speedup_factor"] == 2.5

    # Missing node ids fall back to default_steps.
    partial = topo.compute_critical_telemetry(plan, {"shard-1": 10}, default_steps=2)
    # shard-1=10, other shards=2, gather=2 => total 10+6+2=18, critical 12.
    assert partial["total_steps"] == 18.0
    assert partial["critical_steps"] == 12.0
    assert partial["parallel_speedup_factor"] == 1.5
    assert partial["critical_path"] == ["shard-1", "gather-1"]


def test_critical_telemetry_sequential_and_diamond_and_hierarchical():
    seq = topo.build_sequential_plan(stages=["a", "b", "c"])
    tele = topo.compute_critical_telemetry(seq, {"seq-1": 2, "seq-2": 2, "seq-3": 2})
    assert tele["total_steps"] == 6.0
    assert tele["critical_steps"] == 6.0
    assert tele["parallel_speedup_factor"] == 1.0
    assert tele["critical_path"] == ["seq-1", "seq-2", "seq-3"]

    # Diamond: a(2) -> b(3), c(1) -> d(4)
    diamond = {
        "mode": "parallel",
        "nodes": [
            {"id": "a", "depends_on": []},
            {"id": "b", "depends_on": ["a"]},
            {"id": "c", "depends_on": ["a"]},
            {"id": "d", "depends_on": ["b", "c"]},
        ],
    }
    tele = topo.compute_critical_telemetry(diamond, {"a": 2, "b": 3, "c": 1, "d": 4})
    assert tele["total_steps"] == 10.0
    assert tele["critical_steps"] == 9.0
    assert tele["parallel_speedup_factor"] == round(10 / 9, 4)
    assert tele["critical_path"] == ["a", "b", "d"]

    hier = topo.build_hierarchical_plan(leads=2, workers_per_lead=2)
    counts = {
        "coord-1": 1, "lead-1": 2, "lead-2": 1,
        "worker-1-1": 3, "worker-1-2": 1, "worker-2-1": 2, "worker-2-2": 5,
    }
    tele = topo.compute_critical_telemetry(hier, counts)
    assert tele["total_steps"] == 15.0
    assert tele["critical_steps"] == 7.0
    assert tele["parallel_speedup_factor"] == round(15 / 7, 4)
    assert tele["critical_path"] == ["coord-1", "lead-2", "worker-2-2"]

    # Zero weights never divide by zero.
    zero = topo.compute_critical_telemetry(seq, {"seq-1": 0, "seq-2": 0, "seq-3": 0})
    assert zero["critical_steps"] == 0.0
    assert zero["total_steps"] == 0.0
    assert zero["parallel_speedup_factor"] == 0.0
    assert topo.compute_critical_telemetry({"nodes": []})["critical_steps"] == 0.0


# ── iterative refinement loop ────────────────────────────────────────────────
def test_iterative_refinement_max_target_keep_revert():
    loop = topo.IterativeRefinementLoop(target_metric=90, patience_rounds=2, direction="max")
    r1 = loop.consider(50)
    assert r1["kept"] is True and r1["improved"] is True and r1["reverted"] is False
    assert r1["best"] == 50.0 and r1["stop"] is False
    r2 = loop.consider(70)
    assert r2["kept"] is True and r2["best"] == 70.0 and r2["round"] == 2
    r3 = loop.consider(70)
    assert r3["kept"] is False and r3["reverted"] is True and r3["improved"] is False
    assert r3["best"] == 70.0 and r3["no_improve"] == 1 and r3["stop"] is False
    r4 = loop.consider(90)
    assert r4["kept"] is True and r4["best"] == 90.0
    assert r4["target_met"] is True and r4["stop_reason"] == "target_met" and r4["stop"] is True
    assert loop.stopped is True and loop.best == 90.0
    snap = loop.snapshot()
    assert snap["rounds_run"] == 4
    assert snap["kept_rounds"] == 3
    assert snap["reverted_rounds"] == 1
    assert snap["stop_reason"] == "target_met"
    assert snap["target_met"] is True
    assert len(snap["history"]) == 4
    json.dumps(snap)


def test_iterative_refinement_min_direction_and_plateau():
    loop = topo.IterativeRefinementLoop(target_metric=10, patience_rounds=2, direction="min")
    assert loop.consider(50)["kept"] is True
    assert loop.consider(45)["kept"] is True
    r3 = loop.consider(46)
    assert r3["reverted"] is True and r3["no_improve"] == 1 and r3["stop"] is False
    r4 = loop.consider(47)
    assert r4["reverted"] is True and r4["no_improve"] == 2
    assert r4["stop_reason"] == "plateau" and r4["stop"] is True
    assert r4["best"] == 45.0 and r4["target_met"] is False
    # Further values are ignored by run_iterative_refinement once stopped.
    snap = topo.run_iterative_refinement(
        [50, 45, 46, 47, 9], target_metric=10, patience_rounds=2, direction="min"
    )
    assert snap["rounds_run"] == 4
    assert snap["best"] == 45.0
    assert snap["stop_reason"] == "plateau"
    assert snap["target_met"] is False
    assert snap["kept_rounds"] == 2
    assert snap["reverted_rounds"] == 2


def test_iterative_refinement_patience_zero_and_max_rounds_and_initial_best():
    # patience 0 = unlimited: no plateau stop even after many non-improving rounds.
    loop = topo.IterativeRefinementLoop(target_metric=None, patience_rounds=0, max_rounds=4)
    assert loop.consider(10)["kept"] is True
    assert loop.consider(9)["stop"] is False
    assert loop.consider(8)["stop"] is False
    r3 = loop.consider(7)
    assert r3["stop_reason"] == "max_rounds" and r3["stop"] is True and r3["round"] == 4
    assert r3["kept"] is False and r3["reverted"] is True
    assert loop.best == 10.0

    unlimited = topo.run_iterative_refinement([5, 4, 3, 2, 1], patience_rounds=0)
    assert unlimited["rounds_run"] == 5
    assert unlimited["stop_reason"] == ""
    assert unlimited["best"] == 5.0
    assert unlimited["reverted_rounds"] == 4

    # initial_best is kept when the first candidate is not better.
    seeded = topo.IterativeRefinementLoop(initial_best=100, direction="max", patience_rounds=1)
    first = seeded.consider(80)
    assert first["kept"] is False and first["reverted"] is True and first["best"] == 100.0
    assert first["stop_reason"] == "plateau"

    # Invalid values are reverted and count against patience.
    junk = topo.IterativeRefinementLoop(patience_rounds=1)
    r = junk.consider("not-a-number")
    assert r["value"] is None and r["kept"] is False and r["reverted"] is True
    assert r["stop_reason"] == "plateau"

    with pytest.raises(ValueError):
        topo.IterativeRefinementLoop(direction="up")
    with pytest.raises(ValueError):
        topo.IterativeRefinementLoop(target_metric="abc")

    replay = topo.run_iterative_refinement([3, "x", 5, 4], patience_rounds=2)
    assert replay["rounds_run"] == 4
    assert replay["best"] == 5.0
    assert replay["stop_reason"] == ""
    assert [h["kept"] for h in replay["history"]] == [True, False, True, False]
    stalled = topo.run_iterative_refinement([3, "x", "y", 99], patience_rounds=2)
    assert stalled["rounds_run"] == 3
    assert stalled["stop_reason"] == "plateau"
    assert stalled["best"] == 3.0


@pytest.mark.parametrize(
    "output,pattern,expected",
    [
        ("metric=12.5", None, 12.5),
        ("score: 0.85", None, 0.85),
        ("latency 42.3 ms", None, 42.3),
        ("123.4", None, 123.4),
        ("result: -3.5e2", None, -350.0),
        ("run 3 iterations, score=7", None, 7.0),
        ("tokens/sec=512\n", r"tokens/sec=(\d+)", 512.0),
        ("throughput: 900", r"throughput:\s*(\d+)", 900.0),
        ("no numbers here", None, None),
        ("metric=abc", None, None),
        ("", None, None),
        ("", r"x=(\d+)", None),
        (None, None, None),
        ("total 1,234.5 ops", None, 1234.5),
        ("accuracy=0.91", r"accuracy=([0-9.]+)", 0.91),
        ("accuracy=0.91", r"missing=([0-9.]+)", None),
    ],
)
def test_parse_metric_variants(output, pattern, expected):
    assert topo.parse_metric(output, pattern) == expected


# ── handoff / router / group chat / blackboard / hitl helpers ────────────────
def test_handoff_baton_three_peers_zero_coordinator():
    baton = topo.HandoffBaton(["@researcher", "@builder", "@reviewer"], context={"goal": "ship"})
    assert baton.current == "@researcher"
    assert baton.hops == 0
    h1 = baton.transfer("@builder", context={"findings": ["f1"]}, note="research done")
    assert h1 == {
        "hop": 1, "from": "@researcher", "to": "@builder",
        "note": "research done", "context_keys": ["findings", "goal"],
    }
    h2 = baton.transfer("@reviewer", context={"patch": "diff"}, note="built")
    assert h2["hop"] == 2 and h2["to"] == "@reviewer"
    h3 = baton.transfer("@researcher", note="review feedback")
    assert h3["hop"] == 3 and h3["to"] == "@researcher"
    snap = baton.snapshot()
    assert snap["coordinator"] is False
    assert snap["current"] == "@researcher"
    assert snap["hops"] == 3
    assert [h["to"] for h in snap["history"]] == ["@builder", "@reviewer", "@researcher"]
    assert snap["context"] == {"goal": "ship", "findings": ["f1"], "patch": "diff"}
    json.dumps(snap)

    with pytest.raises(ValueError):
        baton.transfer("@ghost")
    with pytest.raises(ValueError):
        baton.transfer("@researcher")  # self handoff
    with pytest.raises(ValueError):
        topo.HandoffBaton(["@a"], start="@b")
    with pytest.raises(ValueError):
        topo.HandoffBaton([])
    # custom start
    b2 = topo.HandoffBaton([{"name": "@x"}, {"name": "@y"}], start="@y")
    assert b2.current == "@y" and b2.transfer("@x")["hop"] == 1


def test_route_goal_and_select_speaker():
    res = topo.route_goal(
        "build and implement a python parser",
        [
            {"name": "@builder", "keywords": ["build", "implement"]},
            {"name": "@researcher", "keywords": ["research", "find"]},
        ],
    )
    assert res["specialist"] == "@builder"
    assert res["scores"] == {"@builder": 2.0, "@researcher": 0.0}
    assert res["reason"] == "keyword_relevance"
    # name mention scores +3 on top of token overlap
    res = topo.route_goal("ask researcher to find sources", ["researcher", "builder"])
    assert res["specialist"] == "researcher"
    assert res["scores"]["researcher"] == 5.0
    # ties fall back to declaration order
    res = topo.route_goal("something unrelated", ["alpha", "beta"])
    assert res["specialist"] == "alpha"
    assert res["score"] == 0.0
    assert res["reason"] == "fallback_first_specialist"
    assert topo.route_goal("x", [])["specialist"] == "generalist"
    json.dumps(res)

    peers = ["@a", "@b", "@c"]
    assert [topo.select_speaker(peers, t, strategy="round_robin") for t in range(7)] == [
        "@a", "@b", "@c", "@a", "@b", "@c", "@a",
    ]
    assert topo.select_speaker(peers, 0, strategy="relevance", relevance={"@a": 0.1, "@b": 0.9, "@c": 0.2}) == "@b"
    # avoids speakers from the last two turns when possible
    assert topo.select_speaker(
        peers, 2, strategy="relevance", relevance={"@a": 5.0, "@b": 0.1, "@c": 0.2},
        history=["@c", "@b"],
    ) == "@a"
    assert topo.select_speaker(
        peers, 2, strategy="relevance", relevance={"@a": 5.0, "@b": 4.0, "@c": 1.0},
        history=["@a", "@b"],
    ) == "@c"
    # relevance from goal keywords when no scores given
    assert topo.select_speaker(
        ["researcher", "builder"], 0, strategy="relevance", goal="implement builder changes"
    ) == "builder"
    assert topo.select_speaker([], 0) == ""
    with pytest.raises(ValueError):
        topo.select_speaker(peers, 0, strategy="chaos")


def test_blackboard_trigger_matching_and_normalization():
    triggers = {
        "artifact.contract": ["@verifier", "@builder"],
        "goal.*": ["@researcher", "@verifier"],
        "build.*.done": ["@integrator"],
    }
    assert topo.normalize_blackboard_triggers(None) == [
        {"pattern": "goal.*", "agents": ["researcher", "builder", "verifier"]},
    ]
    assert topo.normalize_blackboard_triggers([]) == []
    assert topo.normalize_blackboard_triggers({"agents": ["@a"], "pattern": "p.*"}) == [
        {"pattern": "p.*", "agents": ["@a"]},
    ]
    assert topo.normalize_blackboard_triggers("fact.*") == [
        {"pattern": "fact.*", "agents": ["researcher", "builder", "verifier"]},
    ]
    assert topo.normalize_blackboard_triggers([{"fact": "f", "notify": ["@x"]}]) == [
        {"pattern": "f", "agents": ["@x"]},
    ]
    assert topo.normalize_blackboard_triggers(triggers) == [
        {"pattern": "artifact.contract", "agents": ["@verifier", "@builder"]},
        {"pattern": "goal.*", "agents": ["@researcher", "@verifier"]},
        {"pattern": "build.*.done", "agents": ["@integrator"]},
    ]
    assert topo.blackboard_matches(triggers, "artifact.contract") == ["@verifier", "@builder"]
    assert topo.blackboard_matches(triggers, "goal.ready") == ["@researcher", "@verifier"]
    assert topo.blackboard_matches(triggers, "goal") == []  # prefix requires the dot
    assert topo.blackboard_matches(triggers, "build.api.done") == ["@integrator"]
    assert topo.blackboard_matches(triggers, "unrelated.fact") == []
    assert topo.blackboard_matches({"*": ["@a", "@b"]}, "anything") == ["@a", "@b"]
    # order preserved, duplicates collapsed
    assert topo.blackboard_matches(
        [{"pattern": "x.*", "agents": ["@a", "@b"]}, {"pattern": "*", "agents": ["@b", "@c"]}], "x.1"
    ) == ["@a", "@b", "@c"]
    detail = topo.blackboard_triggers_for_fact(triggers, "goal.ready")
    assert detail == {
        "fact": "goal.ready", "patterns": ["goal.*"],
        "agents": ["@researcher", "@verifier"], "triggered": True,
    }
    assert topo.blackboard_triggers_for_fact(triggers, "nope")["triggered"] is False


def test_hitl_checkpoint_action():
    assert topo.checkpoint_action(0.1) == {
        "action": "auto_approve", "requires_human": False, "risk": 0.1, "risk_threshold": 0.8,
    }
    assert topo.checkpoint_action(0.8)["requires_human"] is True
    assert topo.checkpoint_action(0.8)["action"] == "pause"
    assert topo.checkpoint_action(0.95, risk_threshold=0.9)["requires_human"] is True
    assert topo.checkpoint_action(0.1, force=True)["requires_human"] is True
    assert topo.checkpoint_action("bad")["requires_human"] is False


# ── magentic dual ledger ─────────────────────────────────────────────────────
def test_magentic_ledger_task_and_progress_roundtrip(tmp_path):
    root = str(tmp_path)
    led = ledger.MagenticLedger(root, "scope-1", "optimize the cache", stall_rounds=2)
    led.update_task(facts=["baseline 12ms"], assumptions=["cpu-bound"], plan=["measure", "patch"])
    assert led.task["goal"] == "optimize the cache"
    assert led.task["facts"] == ["baseline 12ms"]
    assert led.task["assumptions"] == ["cpu-bound"]
    assert led.task["plan"] == ["measure", "patch"]
    assert led.task["plan_version"] == 1

    r1 = led.record_round(specialist="@researcher", outcome="found hotspot", verified=True, next_specialist="@builder")
    assert r1["round"] == 1
    assert r1["rounds"][-1]["progress"] is True
    assert r1["stalled"] is False and r1["replan_required"] is False
    assert r1["next_specialist"] == "@builder"

    # Paths and files under missions/<scope_id>/coordinator/.
    assert os.path.relpath(led.directory, root).replace("\\", "/") == "missions/scope-1/coordinator"
    assert led.task_path.endswith(os.path.join("missions", "scope-1", "coordinator", "task_ledger.json"))
    assert led.progress_path.endswith(os.path.join("missions", "scope-1", "coordinator", "progress_ledger.json"))
    assert os.path.isfile(led.task_path) and os.path.isfile(led.progress_path)
    on_disk_task = json.loads(Path(led.task_path).read_text(encoding="utf-8"))
    on_disk_progress = json.loads(Path(led.progress_path).read_text(encoding="utf-8"))
    assert on_disk_task["goal"] == "optimize the cache"
    assert on_disk_progress["round"] == 1
    assert on_disk_progress["rounds"][0]["specialist"] == "@researcher"

    # Reload from disk.
    reloaded = ledger.MagenticLedger(root, "scope-1")
    assert reloaded.task["goal"] == "optimize the cache"
    assert reloaded.task["facts"] == ["baseline 12ms"]
    assert reloaded.task["plan"] == ["measure", "patch"]
    assert reloaded.progress["round"] == 1
    assert len(reloaded.progress["rounds"]) == 1
    assert reloaded.next_specialist == "@builder"
    assert reloaded.stalled is False
    snap = reloaded.snapshot()
    assert snap["scope_id"] == "scope-1"
    assert snap["stall"]["stalled"] is False
    json.dumps(snap)

    # Facts added through rounds are deduped into the Task Ledger.
    led.record_round(specialist="@builder", facts=["baseline 12ms", "cache line 64"], assumptions=["cpu-bound"])
    assert led.task["facts"] == ["baseline 12ms", "cache line 64"]
    assert led.task["assumptions"] == ["cpu-bound"]
    assert led.progress["rounds"][-1]["new_facts"] == ["cache line 64"]
    assert led.progress["rounds"][-1]["progress"] is True

    # update_task append + replace modes
    led.update_task(add_facts=["new fact"])
    assert led.task["facts"] == ["baseline 12ms", "cache line 64", "new fact"]
    led.update_task(facts=["only"], assumptions=["one"], replace=True)
    assert led.task["facts"] == ["only"] and led.task["assumptions"] == ["one"]


def test_magentic_ledger_stall_triggers_replan(tmp_path):
    root = str(tmp_path)
    led = ledger.MagenticLedger(root, "scope-stall", "solve unknown env", stall_rounds=2)
    led.update_task(plan=["try A"])

    # Round 1: progress via verification.
    r1 = led.record_round(specialist="@a", outcome="ok", verified=True, next_specialist="@b")
    assert r1["stalled"] is False and r1["stall_count"] == 0

    # Round 2: no progress -> stall_count 1, not yet stalled.
    r2 = led.record_round(specialist="@b", outcome="no change", next_specialist="@b")
    assert r2["stalled"] is False and r2["stall_count"] == 1
    assert r2["replan_required"] is False
    assert led.stalled is False

    # Round 3: no progress -> stalled, replan required.
    r3 = led.record_round(specialist="@b", outcome="still stuck", next_specialist="@b")
    assert r3["stall_count"] == 2
    assert r3["stalled"] is True and r3["replan_required"] is True
    assert led.stalled is True
    check = led.stall_check()
    assert check["stalled"] is True and check["stall_count"] == 2
    assert check["stall_rounds"] == 2 and check["round"] == 3
    assert check["replan_required"] is True and check["next_specialist"] == "@b"

    # Replan archives the old plan, bumps the version, clears the stall.
    snap = led.replan(["try B", "try C"], reason="stall", next_specialist="@c", facts=["environment is flaky"])
    assert snap["task"]["plan"] == ["try B", "try C"]
    assert snap["task"]["plan_version"] == 2
    assert len(snap["task"]["replans"]) == 1
    archive = snap["task"]["replans"][0]
    assert archive["version"] == 2
    assert archive["reason"] == "stall"
    assert archive["previous_plan"] == ["try A"]
    assert snap["progress"]["replans"] == 1
    assert snap["progress"]["stall_count"] == 0
    assert snap["progress"]["stalled"] is False
    assert snap["progress"]["next_specialist"] == "@c"
    assert snap["stall"]["stalled"] is False
    assert "environment is flaky" in snap["task"]["facts"]
    assert snap["progress"]["round"] == 3  # replan does not add a round

    # A fresh non-progress round only starts counting from 1 again.
    r4 = led.record_round(specialist="@c", outcome="exploring", next_specialist="@c")
    assert r4["stall_count"] == 1 and r4["stalled"] is False

    # A round that contributes a new fact counts as progress and resets the counter.
    r5 = led.record_round(specialist="@c", facts=["discovered config knob"], next_specialist="@c")
    assert r5["rounds"][-1]["progress"] is True
    assert r5["stall_count"] == 0 and r5["stalled"] is False
    assert r5["rounds"][-1]["new_facts"] == ["discovered config knob"]

    # Persistence round-trip of the replan archive.
    reloaded = ledger.MagenticLedger(root, "scope-stall", stall_rounds=2)
    assert reloaded.task["plan"] == ["try B", "try C"]
    assert reloaded.task["plan_version"] == 2
    assert len(reloaded.task["replans"]) == 1
    assert reloaded.task["replans"][0]["previous_plan"] == ["try A"]
    assert reloaded.progress["replans"] == 1
    assert reloaded.progress["round"] == 5
    assert len(reloaded.progress["rounds"]) == 5
    assert reloaded.stalled is False
    assert "environment is flaky" in reloaded.task["facts"]

    # Second stall + replan stacks versions and archives.
    reloaded.record_round(specialist="@d", outcome="stuck")
    reloaded.record_round(specialist="@d", outcome="stuck")
    assert reloaded.stalled is True
    snap2 = reloaded.replan(["try D"], reason="pushback", next_specialist="@d")
    assert snap2["task"]["plan_version"] == 3
    assert [r["reason"] for r in snap2["task"]["replans"]] == ["stall", "pushback"]
    assert snap2["task"]["replans"][1]["previous_plan"] == ["try B", "try C"]
    assert snap2["progress"]["replans"] == 2


def test_magentic_ledger_scope_sanitized_corrupt_and_pure_stall(tmp_path):
    root = str(tmp_path)
    assert ledger.sanitize_scope_id("../../evil/scope") == "evil-scope"
    assert "/" not in ledger.sanitize_scope_id("a/b\\c") and "\\" not in ledger.sanitize_scope_id("a/b\\c")
    assert ".." not in ledger.sanitize_scope_id("..")
    assert ledger.sanitize_scope_id("") == "scope"
    assert ledger.sanitize_scope_id(None) == "scope"
    assert len(ledger.sanitize_scope_id("x" * 200)) == 64

    led = ledger.MagenticLedger(root, "../../evil/scope", "goal")
    missions = os.path.join(root, "missions")
    assert os.path.commonpath([os.path.abspath(led.directory), os.path.abspath(missions)]) == os.path.abspath(missions)
    assert ".." not in os.path.relpath(led.directory, root)

    # Corrupt ledger files fall back to fresh ledgers without raising.
    os.makedirs(led.directory, exist_ok=True)
    Path(led.task_path).write_text("{not json", encoding="utf-8")
    Path(led.progress_path).write_text("[1, 2, 3]", encoding="utf-8")
    fresh = ledger.load_task_ledger(root, "evil-scope", goal="recover")
    assert fresh["goal"] == "recover" and fresh["facts"] == [] and fresh["plan_version"] == 1
    fresh_progress = ledger.load_progress_ledger(root, "evil-scope", stall_rounds=3)
    assert fresh_progress["round"] == 0 and fresh_progress["stalled"] is False
    assert fresh_progress["stall_rounds"] == 3
    assert ledger.load_task_ledger(root, "evil-scope", create=False) is None or isinstance(
        ledger.load_task_ledger(root, "evil-scope", create=False), dict
    )

    # Pure stall detection.
    assert ledger.detect_stall([{"progress": True}, {"progress": False}, {"progress": False}], 2)["stalled"] is True
    assert ledger.detect_stall([{"progress": False}, {"new_facts": ["x"]}], 2)["stall_count"] == 0
    assert ledger.detect_stall([{"verified": True}], 1)["stall_count"] == 0
    zero = ledger.detect_stall([{"progress": False}] * 5, 0)
    assert zero["stalled"] is False and zero["stall_count"] == 5

    # stall_rounds=0 disables automatic stall/replan.
    never = ledger.MagenticLedger(root, "never-stall", "g", stall_rounds=0)
    never.record_round(specialist="@a", outcome="x")
    r = never.record_round(specialist="@a", outcome="y")
    assert r["stalled"] is False and r["replan_required"] is False

    # new_progress_ledger / new_task_ledger constructors are sane.
    task = ledger.new_task_ledger("g", facts=["f"], assumptions=["a"], plan="p")
    assert task["facts"] == ["f"] and task["plan"] == ["p"] and task["plan_version"] == 1
    prog = ledger.new_progress_ledger(stall_rounds=-4, next_specialist="@x")
    assert prog["stall_rounds"] == 0 and prog["next_specialist"] == "@x" and prog["round"] == 0


def test_magentic_plan_ledger_dir_matches_runtime_layout(tmp_path):
    plan = topo.build_magentic_plan("goal", stall_rounds=2)
    assert plan["options"]["ledger_dir"] == "missions/<scope_id>/coordinator/"
    led = ledger.MagenticLedger(str(tmp_path), "scope-x", "goal", stall_rounds=plan["options"]["stall_rounds"])
    rel = os.path.relpath(led.directory, str(tmp_path)).replace("\\", "/")
    assert rel == "missions/scope-x/coordinator"
    assert led.stall_rounds == plan["options"]["stall_rounds"]
