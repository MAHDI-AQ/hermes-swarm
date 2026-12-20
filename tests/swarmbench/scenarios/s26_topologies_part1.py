"""Row 26 — Wave 28.9 Topologies Part 1 (1-6): deterministic plans and CriticalSteps math.

* ``solo``, ``sequential``, ``parallel`` (``fanout_gather``), ``router``, ``hierarchical``
  (``pyramid``) and ``generator_critic`` all build canonical, validated plans.
* ``critical_steps``, ``total_steps`` and ``parallel_speedup_factor`` are computed from the
  plan + real per-node weights for every topology and agree with the closed form.
* ``outer_loop.record_topology_telemetry`` persists the selected topology, plan and
  telemetry into the live scope's ``loop_spec`` + ``runtime_kv``.
"""

from __future__ import annotations

import json

from _kit import load

from ..harness import bus, git, write_text
from .base import Case, as_json

commands = load("commands")
outer_loop = load("_runner.outer_loop")
topo = load("_protocols.topologies")

BASE_JS = "export const value = 1;\n"
LANDED_JS = "export const value = 2;\n"

PLAN_OPTIONS = {
    "solo": {},
    "sequential": {"stages": ["scope", "implement", "verify"]},
    "parallel": {"shards": 3},
    "router": {"specialists": [
        {"name": "@builder", "keywords": ["build", "implement", "code"]},
        {"name": "@researcher", "keywords": ["research", "find"]},
        {"name": "@verifier", "keywords": ["verify", "test"]},
    ]},
    "hierarchical": {"leads": 2, "workers_per_lead": 2},
    "generator_critic": {"max_rounds": 2},
}


def _start(room, case: Case, goal: str) -> None:
    write_text(room.project, "app.js", BASE_JS)
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")
    payload = room.launch(goal, paths=["app.js"], profile="P3")
    case.profile = str((payload.get("profile") or {}).get("profile") or "P3")
    case.check("scope_launched", bool(payload.get("ok")), as_json(payload)[:200])


def _close_lane(room, case: Case) -> None:
    room.lane("builder-1")
    room.write("builder-1", "app.js", LANDED_JS)
    submit = room.submit("builder-1", summary="app.js helper landed", files=["app.js"])
    case.check("lane_submitted", bool(submit.get("ok")), as_json(submit)[:300])
    room.lane("verifier-1", role="verifier")
    verdict = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "builder-1",
            "summary": "independent check passed for the topology run",
            "evidence": ["oracle:builtin", "app.js"],
        },
    )
    case.check("verifier_pass", bool(verdict.get("ok")) and str(verdict.get("verdict")) == "PASS", as_json(verdict)[:300])


def run(room, case: Case) -> None:
    _start(room, case, "Wire topology telemetry into the app lane")

    ids = [spec["id"] for spec in topo.list_topologies()][:6]
    case.check("first_six_topologies_listed", ids == ["solo", "sequential", "parallel", "router", "hierarchical", "generator_critic"], as_json(ids))
    aliases = {"fanout_gather": "parallel", "pyramid": "hierarchical", "generator-critic": "generator_critic"}
    case.check(
        "aliases_normalize",
        all(topo.normalize_topology(raw) == expected for raw, expected in aliases.items()),
        as_json({raw: topo.normalize_topology(raw) for raw in aliases}),
    )

    plans = {mode: topo.build_execution_plan(mode, goal=f"goal for {mode}", **PLAN_OPTIONS[mode]) for mode in PLAN_OPTIONS}
    for mode, plan in plans.items():
        check = topo.validate_plan(plan)
        case.check(f"plan_valid_{mode}", check["ok"] is True and plan["mode"] == mode, as_json(check)[:200])
        case.check(f"plan_nodes_six_{mode}", bool(plan["nodes"]) and len([n["id"] for n in plan["nodes"]]) == len(set(n["id"] for n in plan["nodes"])), str(len(plan["nodes"])))

    solo = plans["solo"]
    case.check("solo_is_one_node_no_edges", [n["id"] for n in solo["nodes"]] == ["solo-1"] and solo["edges"] == [] and solo["coordinator"] is False, as_json(solo.get("edges")))
    seq = plans["sequential"]
    case.check("sequential_is_typed_chain", [n["id"] for n in seq["nodes"]] == ["seq-1", "seq-2", "seq-3"] and seq["edges"] == [["seq-1", "seq-2"], ["seq-2", "seq-3"]], as_json(seq.get("edges")))
    par = plans["parallel"]
    gather = next(n for n in par["nodes"] if n["id"] == "gather-1")
    case.check("parallel_fanout_gather_shape", gather["kind"] == "gather" and gather["depends_on"] == ["shard-1", "shard-2", "shard-3"], as_json(gather)[:300])
    case.check("parallel_alias_plan_matches", topo.build_parallel_plan(shards=3)["options"]["fanout_width"] == 3, "fanout width 3")

    router = plans["router"]
    router_nodes = {n["id"]: n for n in router["nodes"]}
    case.check("router_selects_owner_with_full_transfer", router["options"]["selected"] == "@builder" and router_nodes["router-1"]["params"]["ownership_transfer"] == "100%" and router_nodes["specialist-1"]["depends_on"] == ["router-1"], as_json(router["options"])[:300])
    hier = plans["hierarchical"]
    case.check("pyramid_three_tiers", hier["coordinator"] is True and hier["options"]["depth"] == 3 and [n["id"] for n in hier["nodes"]] == ["coord-1", "lead-1", "lead-2", "worker-1-1", "worker-1-2", "worker-2-1", "worker-2-2"], as_json(hier["options"]))
    gc = plans["generator_critic"]
    case.check("generator_critic_blinded_feedback", [n["id"] for n in gc["nodes"]] == ["generator-1", "critic-1"] and gc["nodes"][1]["params"]["blinded"] is True and gc["feedback"][0]["until"] == "oracle_pass", as_json(gc.get("feedback"))[:300])

    # CriticalSteps math: total = sum(weights); critical = longest dependency path; speedup = total / critical.
    weights = {
        "solo": {"solo-1": 4},
        "sequential": {"seq-1": 2, "seq-2": 2, "seq-3": 2},
        "parallel": {"shard-1": 3, "shard-2": 3, "shard-3": 3, "gather-1": 1},
        "router": {"router-1": 1, "specialist-1": 4},
        "hierarchical": {
            "coord-1": 1, "lead-1": 2, "lead-2": 1,
            "worker-1-1": 3, "worker-1-2": 1, "worker-2-1": 2, "worker-2-2": 5,
        },
        "generator_critic": {"generator-1": 5, "critic-1": 2},
    }
    expected = {
        "solo": (4.0, 4.0, 1.0),
        "sequential": (6.0, 6.0, 1.0),
        "parallel": (10.0, 4.0, 2.5),
        "router": (5.0, 5.0, 1.0),
        "hierarchical": (15.0, 7.0, round(15 / 7, 4)),
        "generator_critic": (7.0, 7.0, 1.0),
    }
    for mode in plans:
        tele = topo.compute_critical_telemetry(plans[mode], weights[mode])
        total, critical, speedup = expected[mode]
        case.extras[mode] = {k: tele.get(k) for k in ("critical_steps", "total_steps", "parallel_speedup_factor", "critical_path")}
        case.check(
            f"critical_math_{mode}",
            tele["total_steps"] == total and tele["critical_steps"] == critical
            and tele["parallel_speedup_factor"] == speedup,
            as_json(tele)[:300],
        )

    # Live-scope wiring: persist an explicit parallel mode and record telemetry through the runner.
    persisted = commands._persist_scope_topology(room.owner, room.scope_id, "parallel")
    case.check("topology_mode_persisted", persisted is True, f"persisted={persisted}")
    scope = bus.scope_get(room.conn, room.scope_id) or {}
    state = outer_loop.record_topology_telemetry(room.conn, scope, room.step_rows())
    case.check("live_topology_recorded", state.get("topology") == "parallel" and state.get("explicit") is True, as_json({k: state.get(k) for k in ("topology", "explicit", "reason")})[:300])
    plan_nodes = [n.get("id") for n in (state.get("plan") or {}).get("nodes", [])]
    case.check("live_plan_is_parallel_plan", plan_nodes == ["shard-1", "shard-2", "shard-3", "gather-1"], as_json(plan_nodes))
    case.check(
        "live_telemetry_math_consistent",
        state.get("total_steps", 0.0) > 0.0
        and state.get("critical_steps", 0.0) > 0.0
        and state.get("parallel_speedup_factor") == round(float(state["total_steps"]) / float(state["critical_steps"]), 4),
        as_json({k: state.get(k) for k in ("critical_steps", "total_steps", "parallel_speedup_factor")}),
    )
    metrics = bus.runtime_kv_get(room.conn, room.scope_id, "scope_metrics", default={}) or {}
    case.check("scope_metrics_carry_critical_steps", metrics.get("topology") == "parallel" and metrics.get("critical_steps") == state.get("critical_steps") and metrics.get("parallel_speedup_factor") == state.get("parallel_speedup_factor"), as_json(metrics)[:300])
    loop_spec = json.loads((bus.scope_get(room.conn, room.scope_id) or {}).get("loop_spec_json") or "{}")
    case.check("loop_spec_keeps_selected_topology", loop_spec.get("topology") == "parallel" and loop_spec.get("selected_topology") == "parallel", as_json(loop_spec)[:200])

    _close_lane(room, case)
