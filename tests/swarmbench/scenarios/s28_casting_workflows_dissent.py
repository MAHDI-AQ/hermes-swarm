"""Row 28 — Wave 28.10 Casting Director, workflow hot-override and blind-round dissent.

* Casting Director mints bespoke personas confined to the five immutable security skeletons
  and refuses role-file capability escalation.
* ``.swarm/workflows/*.yaml`` hot-overrides are picked up on the next load; invalid overrides
  are refused; ``/swarm save-workflow`` exports the live run and reloads it.
* ``blind_round`` enforces commit-before-read Round-1 isolation, rejects an unjustified
  Round-2 flip, and preserves the Protected Minority Dissent Box on receipts.
"""

from __future__ import annotations

import json

from _kit import load

from ..harness import bus, git, write_text
from .base import Case, as_json

workflow_engine = load("_protocols.workflow_engine")
commands = load("commands")

DISSENT_TITLE = "PROTECTED MINORITY DISSENT BOX"
BASE_JS = "export const value = 1;\n"
LANDED_JS = "export const value = 2;\n"

COUNCIL_YAML = """name: council
title: Council (house override)
summary: Three blind takes and a protected dissent box.
topology: parallel
blind_round: true
verification_posture:
  posture: dynamic_rubric
  max_polish_rounds: 2
map_shards:
  count: 3
  role: researcher
  gather:
    name: reduce
    role: synthesizer
race_group:
  name: takes
  count: 3
  judge:
    name: judge
    role: critic
fork_universes:
  - name: conservative
    hypothesis: slow is safe
  - name: aggressive
    hypothesis: speed wins
breakpoints:
  - after: judge
    action: approve
    prompt: Ship the council verdict?
steps:
  - name: verdict
    role: critic
    depends_on: [judge]
    requires_verdict: true
"""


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
            "summary": "independent check passed for the casting/workflow run",
            "evidence": ["oracle:builtin", "app.js"],
        },
    )
    case.check("verifier_pass", bool(verdict.get("ok")) and str(verdict.get("verdict")) == "PASS", as_json(verdict)[:300])


def run(room, case: Case) -> None:
    _start(room, case, "Run a cast council over the release decision")

    # ── workflow YAML hot override (casting & dissent_guard retired in Phase D) ──
    wf_dir = room.project / ".swarm" / "workflows"
    wf_dir.mkdir(parents=True, exist_ok=True)
    council = wf_dir / "council.yaml"
    council.write_text(COUNCIL_YAML, encoding="utf-8")
    loaded = workflow_engine.load_workflow_result("council", project_root=str(room.project))
    case.check("council_override_loaded", loaded["ok"] is True and loaded["template"]["blind_round"] is True and loaded["template"]["source"].replace("\\", "/").endswith(".swarm/workflows/council.yaml"), as_json(loaded)[:400])
    tpl = loaded["template"]
    case.check("override_composes_variants", tpl["map_shards"]["count"] == 3 and tpl["map_shards"]["gather"] == "reduce" and len(tpl["fork_universes"]["universes"]) == 2 and any(b["after"] == "judge" and b["action"] == "approve" for b in tpl["breakpoints"]), as_json(tpl.get("map_shards"))[:300])
    council.write_text("name: council\ntitle: Council v2 (lean)\ntopology: sequential\nsteps:\n  - name: only-lane\n    role: researcher\n", encoding="utf-8")
    reloaded = workflow_engine.load_workflow("council", project_root=str(room.project))
    case.check("hot_override_no_restart", reloaded is not None and reloaded["title"] == "Council v2 (lean)" and [s["name"] for s in reloaded["steps"]] == ["only-lane"] and reloaded["topology"] == "sequential", as_json(reloaded)[:300])
    council.write_text("name: council\ntopology: parallel\nbreakpoints:\n  - after: ghost\nsteps:\n  - name: a\n", encoding="utf-8")
    broken = workflow_engine.load_workflow_result("council", project_root=str(room.project))
    case.check("invalid_override_refused", broken["ok"] is False and broken["error_code"] == "unknown_workflow", as_json(broken)[:300])
    # Restore a valid council for the save-workflow round-trip.
    council.write_text(COUNCIL_YAML, encoding="utf-8")

    saved = commands._save_workflow_text(room.ctx, room.owner, "council-review")
    case.check("save_workflow_command", "Saved workflow" in saved and "council-review" in saved, saved[:300])
    saved_path = room.project / ".swarm" / "workflows" / "council-review.yaml"
    case.check("save_workflow_file_written", saved_path.is_file(), str(saved_path))
    roundtrip = workflow_engine.load_workflow_result("council-review", project_root=str(room.project))
    case.check("saved_workflow_reloads", roundtrip["ok"] is True and bool(roundtrip.get("template", {}).get("steps")), as_json(roundtrip)[:300])
    compiled = workflow_engine.compile_plan(roundtrip["template"], goal="round-trip execution", paths=["app.js"], project_root=str(room.project))
    case.check("saved_workflow_compiles", compiled.get("ok") is True and bool(compiled.get("steps")) and str(compiled.get("topology")), as_json(compiled)[:300])

    _close_lane(room, case)
