"""Row 27 — Wave 28.9 Topologies Part 2 (7-12): the loop, delegation and gate topologies.

* ``iterative_refinement`` climbs a numeric benchmark target, keeps improvements and reverts
  regressions until the target is met or patience plateaus.
* ``handoff`` is a decentralized 3-peer baton chain with zero coordinator.
* ``group_chat`` selects speakers deterministically; ``magentic`` keeps dual ledgers and
  replans after a stall; ``blackboard`` matches ``subscribe_facts_json`` triggers; ``hitl``
  checkpoints policy by risk threshold.
"""

from __future__ import annotations

from pathlib import Path

from _kit import load

from ..harness import git, write_text
from .base import Case, as_json

topo = load("_protocols.topologies")
ledger = load("_protocols.magentic_ledger")

BASE_JS = "export const value = 1;\n"
LANDED_JS = "export const value = 2;\n"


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
    _start(room, case, "Exercise the loop, delegation and gate topologies")

    # ── iterative_refinement: climb to the numeric target, revert regressions ──
    loop = topo.IterativeRefinementLoop(target_metric=90, patience_rounds=2, direction="max")
    r1 = loop.consider(50)
    r2 = loop.consider(70)
    r3 = loop.consider(70)
    r4 = loop.consider(90)
    case.check("refinement_keeps_improvement", r1["kept"] is True and r1["best"] == 50.0 and r2["kept"] is True and r2["best"] == 70.0, as_json([r1, r2])[:300])
    case.check("refinement_reverts_regression", r3["kept"] is False and r3["reverted"] is True and r3["best"] == 70.0, as_json(r3)[:300])
    case.check("refinement_stops_at_target", r4["target_met"] is True and r4["stop"] is True and r4["stop_reason"] == "target_met" and r4["best"] == 90.0, as_json(r4)[:300])
    snap = loop.snapshot()
    case.check("refinement_snapshot_counts", snap["rounds_run"] == 4 and snap["kept_rounds"] == 3 and snap["reverted_rounds"] == 1, as_json(snap)[:300])
    plateau = topo.run_iterative_refinement([50, 45, 46, 47, 9], target_metric=10, patience_rounds=2, direction="min")
    case.check("refinement_plateau_stops", plateau["rounds_run"] == 4 and plateau["stop_reason"] == "plateau" and plateau["best"] == 45.0, as_json(plateau)[:300])
    refine_plan = topo.build_execution_plan("iterative_refinement", goal="tune cache latency", target_metric=12.5, patience_rounds=3, direction="min", metric_pattern=r"latency=([\d.]+)", benchmark_cmd="python bench.py")
    case.check("refinement_plan_feedback_loop", topo.validate_plan(refine_plan)["ok"] is True and refine_plan["feedback"][0]["until"] == "target_met_or_plateau" and [n["kind"] for n in refine_plan["nodes"]] == ["benchmark", "agent", "benchmark", "decider"], as_json(refine_plan["feedback"])[:200])

    # ── handoff: 3-peer baton, zero coordinator ──
    baton = topo.HandoffBaton(["@researcher", "@builder", "@reviewer"], context={"goal": "ship"})
    h1 = baton.transfer("@builder", context={"findings": ["f1"]}, note="research done")
    h2 = baton.transfer("@reviewer", context={"patch": "diff"}, note="built")
    h3 = baton.transfer("@researcher", note="review feedback")
    baton_snap = baton.snapshot()
    case.check("baton_three_hops", [h["hop"] for h in (h1, h2, h3)] == [1, 2, 3] and [h["to"] for h in baton_snap["history"]] == ["@builder", "@reviewer", "@researcher"], as_json(baton_snap)[:300])
    case.check("baton_zero_coordinator", baton_snap["coordinator"] is False and baton_snap["current"] == "@researcher" and baton_snap["context"] == {"goal": "ship", "findings": ["f1"], "patch": "diff"}, as_json(baton_snap)[:300])
    refused = False
    try:
        baton.transfer("@ghost")
    except ValueError:
        refused = True
    case.check("baton_refuses_unknown_peer", refused, "unknown peer raised ValueError")
    handoff_plan = topo.build_handoff_plan(peers=["@researcher", "@builder", "@reviewer"])
    case.check("handoff_plan_is_decentralized_chain", handoff_plan["coordinator"] is False and [n["params"]["baton_to"] for n in handoff_plan["nodes"]] == ["@builder", "@reviewer", ""] and handoff_plan["edges"] == [["peer-1", "peer-2"], ["peer-2", "peer-3"]], as_json(handoff_plan["options"])[:200])

    # ── group_chat: deterministic speaker selection ──
    chat_plan = topo.build_group_chat_plan(peers=["@a", "@b", "@c"], speaker_strategy="relevance", max_turns=4)
    case.check("group_chat_plan_shape", topo.validate_plan(chat_plan)["ok"] is True and chat_plan["options"]["shared_room"] is True and [n["kind"] for n in chat_plan["nodes"]] == ["selector", "speaker", "speaker", "speaker"], as_json(chat_plan["options"])[:200])
    peers = ["@a", "@b", "@c"]
    rr = [topo.select_speaker(peers, t, strategy="round_robin") for t in range(6)]
    case.check("group_chat_round_robin", rr == ["@a", "@b", "@c", "@a", "@b", "@c"], as_json(rr))
    relevant = topo.select_speaker(peers, 2, strategy="relevance", relevance={"@a": 5.0, "@b": 4.0, "@c": 1.0}, history=["@a", "@b"])
    case.check("group_chat_avoids_recent_speakers", relevant == "@c", relevant)

    # ── magentic: dual ledger, stall detection, replan ──
    mission_root = room.tmp / "missions"
    mission_root.mkdir(parents=True, exist_ok=True)
    led = ledger.MagenticLedger(str(mission_root), "scope-27", "solve unknown environment", stall_rounds=2)
    led.update_task(plan=["try A"], facts=["baseline measured"])
    r1 = led.record_round(specialist="@a", outcome="ok", verified=True, next_specialist="@b")
    c1 = (bool(r1.get("stalled")), int(r1.get("stall_count") or 0))
    led.record_round(specialist="@b", outcome="no change", next_specialist="@b")
    c2 = (bool(led.progress.get("stalled")), int(led.progress.get("stall_count") or 0))
    r3 = led.record_round(specialist="@b", outcome="still stuck", next_specialist="@b")
    c3 = (bool(r3.get("stalled")), int(r3.get("stall_count") or 0))
    case.check("magentic_progress_then_stall", c1 == (False, 0) and c2 == (False, 1) and c3 == (True, 2) and r3["replan_required"] is True, as_json({"c1": c1, "c2": c2, "c3": c3, "replan_required": r3.get("replan_required")}))
    replanned = led.replan(["try B", "try C"], reason="stall", next_specialist="@c", facts=["environment is flaky"])
    case.check("magentic_replan_archives_plan", replanned["task"]["plan"] == ["try B", "try C"] and replanned["task"]["plan_version"] == 2 and replanned["task"]["replans"][0]["previous_plan"] == ["try A"] and replanned["stall"]["stalled"] is False, as_json(replanned["task"]["replans"])[:300])
    on_disk = mission_root / "missions" / "scope-27" / "coordinator"
    case.check("magentic_dual_ledger_files", (on_disk / "task_ledger.json").is_file() and (on_disk / "progress_ledger.json").is_file(), str(on_disk))
    reloaded = ledger.MagenticLedger(str(mission_root), "scope-27", stall_rounds=2)
    case.check("magentic_replan_survives_reload", reloaded.task["plan_version"] == 2 and reloaded.task["plan"] == ["try B", "try C"] and reloaded.stalled is False and "environment is flaky" in reloaded.task["facts"], as_json(reloaded.snapshot())[:300])
    mag_plan = topo.build_magentic_plan(specialists=["@researcher", "@builder"], stall_rounds=3, max_rounds=4)
    case.check("magentic_plan_dual_ledgers", mag_plan["options"]["dual_ledger"] is True and mag_plan["options"]["stall_rounds"] == 3 and mag_plan["feedback"][0]["until"] == "stall_replan" and "ledger-task" in [n["id"] for n in mag_plan["nodes"]] and "ledger-progress" in [n["id"] for n in mag_plan["nodes"]], as_json(mag_plan["options"])[:200])

    # ── blackboard: subscribe_facts_json stigmergy ──
    triggers = {"artifact.contract": ["@verifier", "@builder"], "goal.*": ["@researcher", "@verifier"]}
    bb_plan = topo.build_blackboard_plan(facts_triggers=triggers)
    board = bb_plan["nodes"][0]
    case.check("blackboard_plan_subscribe_facts_json", board["params"]["subscribe_facts_json"] == [
        {"pattern": "artifact.contract", "agents": ["@verifier", "@builder"]},
        {"pattern": "goal.*", "agents": ["@researcher", "@verifier"]},
    ] and bb_plan["coordinator"] is False, as_json(board["params"])[:400])
    matches = topo.blackboard_matches(triggers, "artifact.contract")
    detail = topo.blackboard_triggers_for_fact(triggers, "goal.ready")
    case.check("blackboard_fact_triggers_subscribers", matches == ["@verifier", "@builder"] and detail["triggered"] is True and detail["agents"] == ["@researcher", "@verifier"] and topo.blackboard_matches(triggers, "goal") == [], as_json(detail)[:300])

    # ── hitl: policy checkpoint ──
    low = topo.checkpoint_action(0.1)
    high = topo.checkpoint_action(0.8)
    hitl_plan = topo.build_hitl_plan(stages=["plan", "execute", "ship"], risk_threshold=0.7)
    gates = [n for n in hitl_plan["nodes"] if n["kind"] == "checkpoint"]
    case.check("hitl_risk_policy", low["action"] == "auto_approve" and low["requires_human"] is False and high["action"] == "pause" and high["requires_human"] is True, as_json({"low": low, "high": high})[:400])
    case.check("hitl_plan_checkpoints", hitl_plan["requires_human"] is True and len(gates) == 3 and gates[0]["role"] == "human" and gates[0]["params"]["actions"] == ["pause", "approve", "steer"] and gates[0]["params"]["risk_threshold"] == 0.7, as_json(gates[0])[:300])
    case.check("hitl_plan_valid_chain", topo.validate_plan(hitl_plan)["ok"] is True and hitl_plan["edges"][0] == ["work-1", "gate-1"] and hitl_plan["edges"][-1] == ["work-3", "gate-3"], as_json(hitl_plan["edges"])[:300])

    _close_lane(room, case)
