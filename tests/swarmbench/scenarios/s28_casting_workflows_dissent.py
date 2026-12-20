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

casting = load("_protocols.casting")
workflow_engine = load("_protocols.workflow_engine")
dissent_guard = load("_protocols.dissent_guard")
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

    # ── Casting Director over the five immutable skeletons ──
    case.check("five_security_skeletons", casting.SKELETON_ORDER == ("orchestrator", "readonly_researcher", "scoped_creator", "blinded_judge", "synthesizer"), str(casting.SKELETON_ORDER))
    cuda = casting.cast_persona(
        "cuda_occupancy_analyst",
        skeleton="readonly_researcher",
        mascot={"emoji": "🦉", "label": "Occupancy Owl", "color": "#1d4ed8"},
        domain="cuda",
    )
    lease = casting.cast_persona("commercial_lease_skeptic", skeleton="blinded_judge", badge="Lease Hound")
    chief = casting.cast_persona("gulf_copy_chief", skeleton="synthesizer", mascot={"emoji": "🦅"})
    case.check("persona_confined_to_skeleton", cuda["ok"] is True and cuda["capabilities"]["can_write"] is False and cuda["capabilities"]["can_manage"] is False and cuda["mascot"]["skeleton_badge"] == "🔎", as_json(cuda)[:300])
    case.check("judge_persona_is_blinded_judge", lease["ok"] is True and lease["capabilities"]["can_judge"] is True and lease["capabilities"]["can_write"] is False, as_json(lease)[:300])
    case.check("synthesizer_persona_badge", chief["ok"] is True and chief["mascot"]["emoji"] == "🦅" and casting.validate_persona(chief)["ok"] is True, as_json(chief)[:300])
    directed = casting.cast_director(
        [
            {"name": "cuda_occupancy_analyst", "skeleton": "readonly_researcher"},
            {"name": "commercial_lease_skeptic", "skeleton": "blinded_judge"},
            {"name": "gulf_copy_chief", "skeleton": "synthesizer"},
        ],
        goal="Review the lease and the kernel",
    )
    case.check("casting_director_casts_three", directed["ok"] is True and directed["count"] == 3 and directed["errors"] == [] and [p["skeleton"] for p in directed["cast"]] == ["readonly_researcher", "blinded_judge", "synthesizer"], as_json(directed)[:400])
    missing = casting.cast_persona("mystery_role")
    case.check("unknown_skeleton_refused", missing["ok"] is False and missing["error_code"] == "skeleton_required", as_json(missing)[:200])

    roles_dir = room.project / ".swarm" / "roles"
    roles_dir.mkdir(parents=True, exist_ok=True)
    (roles_dir / "escalating.yaml").write_text("skeleton: readonly_researcher\ncan_write: true\nrole_profile: coordinator\n", encoding="utf-8")
    escalation = casting.cast_persona("escalating", project_root=str(room.project))
    case.check("role_file_escalation_refused", escalation["ok"] is False and escalation["error_code"] == "skeleton_escalation_refused" and escalation["capabilities"]["can_write"] is False, as_json(escalation)[:400])
    (roles_dir / "gulf_copy_chief.md").write_text(
        "---\nskeleton: synthesizer\ndisplay_name: Gulf Copy Chief\nmascot:\n  emoji: 🦅\n  label: Copy Chief\n---\n# Gulf Copy Chief\nHouse voice.\n",
        encoding="utf-8",
    )
    md_persona = casting.cast_persona("gulf_copy_chief", project_root=str(room.project))
    case.check("markdown_persona_loads", md_persona["ok"] is True and md_persona["capabilities"]["can_write"] is True and md_persona["capabilities"]["can_judge"] is False, as_json(md_persona)[:300])

    # ── workflow YAML hot override ──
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

    # ── blind_round commit-before-read and Protected Minority Dissent ──
    # The review lifecycle runs in its own child-free scope so the live P3 lane's close gate
    # (which correctly refuses to close while any review in its tree is still open) is not
    # coupled to the deliberately escalated dissent demonstration.
    review_scope = getattr(room, "scope_id") + "-reviews"
    bus.scope_open(room.conn, root_swarm_id=review_scope, owner_session=room.owner, tier="B", vision_anchor="blind-round review scope", scope_id=review_scope)
    bus.roster_upsert(room.conn, review_scope, room.owner, role_name="coordinator", role_profile="coordinator", parent_session=room.owner)
    rev_a, rev_b = "rev-a-session", "rev-b-session"
    bus.roster_upsert(room.conn, review_scope, rev_a, role_name="critic-a", role_profile="critic", parent_session=room.owner)
    bus.roster_upsert(room.conn, review_scope, rev_b, role_name="verifier-b", role_profile="verifier", parent_session=room.owner)
    opened = dissent_guard.open_blind_round(
        room.conn, review_scope, "artifact:plan",
        author_session=room.owner, reviewers=[rev_a, rev_b],
        quorum={"approve": 2, "of": 2}, max_rounds=2,
    )
    case.check("blind_round_opened", opened["ok"] is True and opened["blind_round"] is True and opened["protected_dissent"] is True, as_json(opened)[:300])
    rid = int(opened["review_id"])
    gate = dissent_guard.read_gate(room.conn, review_scope, rid, viewer_session=rev_a)
    case.check("peer_read_blocked_before_commit", gate["allowed"] is False and gate["error_code"] == "blind_round_commit_required", as_json(gate)[:300])
    bad_hash = dissent_guard.commit(room.conn, review_scope, rid, reviewer_session=rev_a, summary="objection", commit_hash="deadbeef")
    case.check("commit_hash_mismatch_rejected", bad_hash["ok"] is False and bad_hash["error_code"] == "commit_hash_mismatch", as_json(bad_hash)[:200])
    summary_a = "Round 1 objection: the cache is unbounded"
    committed_a = dissent_guard.commit(room.conn, review_scope, rid, reviewer_session=rev_a, reviewer_name="critic", summary=summary_a)
    case.check("reviewer_a_commit_hashed", committed_a["ok"] is True and len(committed_a["commit"]["commit_hash"]) == 64 and committed_a["commit"]["commit_hash"] == dissent_guard.commitment_hash(summary_a, reviewer_session=rev_a), as_json(committed_a)[:300])
    before_b = bus.review_status(room.conn, review_scope, rid, viewer_session=rev_b)
    case.check("sibling_still_sealed", before_b["commit_required"] is True and before_b["commitments"] == [] and summary_a not in json.dumps(before_b), as_json(before_b)[:300])
    committed_b = dissent_guard.commit(room.conn, review_scope, rid, reviewer_session=rev_b, reviewer_name="verifier", summary="Round 1: plan is sound")
    after_b = bus.review_status(room.conn, review_scope, rid, viewer_session=rev_b)
    case.check("both_committed_peer_readable", committed_b["ok"] is True and {c["reviewer_session"] for c in after_b["commitments"]} == {rev_a, rev_b} and dissent_guard.can_read_peers(room.conn, review_scope, rid, viewer_session=rev_b) is True, as_json(after_b)[:300])

    # Unjustified Round-2 flip is rejected; minority dissent survives to the receipt box.
    rid2 = int(dissent_guard.open_blind_round(
        room.conn, review_scope, "artifact:council", author_session=room.owner,
        reviewers=[rev_a, rev_b], quorum={"approve": 2, "of": 2}, max_rounds=2,
    )["review_id"])
    bus.review_vote(room.conn, review_scope, rid2, reviewer_session=rev_b, reviewer_name="verifier", decision="approve", rationale="Plan approved.")
    r1a = bus.review_vote(room.conn, review_scope, rid2, reviewer_session=rev_a, reviewer_name="critic", decision="request_changes", rationale="The cache is unbounded and will OOM.")
    case.check("round1_objection_opens_round2", r1a["state"] != "converged", str(r1a.get("state")))
    resolved = bus.review_resolve(room.conn, review_scope, rid2, actor_session=room.owner, resolution="Bounded the cache with maxsize=128")
    case.check("round2_started", resolved["state"] == "open" and resolved["round"] == 2, as_json(resolved)[:200])
    mid = bus.review_vote(room.conn, review_scope, rid2, reviewer_session=rev_b, decision="approve", rationale="still approved")
    rejected = bus.review_vote(room.conn, review_scope, rid2, reviewer_session=rev_a, decision="approve", rationale="ok fine")
    case.check("unjustified_flip_refused", mid["approvals"] == 1 and rejected["ok"] is False and rejected["error_code"] == "unjustified_flip" and "cache is unbounded" in rejected["round1_objection"], as_json(rejected)[:400])
    hold = bus.review_vote(room.conn, review_scope, rid2, reviewer_session=rev_a, reviewer_name="critic", decision="request_changes", rationale="Still unbounded: the patch only touches the read path.")
    case.check("held_objection_escalates", hold["ok"] is True and hold["state"] == "escalated" and hold["dissent_count"] == 1, as_json(hold)[:300])
    box = dissent_guard.dissent_box(room.conn, review_scope, review_id=rid2)
    warning = box["warnings"][0] if box.get("warnings") else {}
    case.check("protected_dissent_box_preserved", box["ok"] is True and box["has_dissent"] is True and box["count"] == 1 and warning.get("protected") is True and warning.get("status") == "unrefuted" and DISSENT_TITLE in box["text"], as_json(box)[:400])
    receipt = dissent_guard.receipt_block(room.conn, review_scope, review_id=rid2)
    case.check("receipt_carries_dissent_box", receipt.get("has_dissent") is True and DISSENT_TITLE in str(receipt.get("text") or ""), as_json(receipt)[:300])

    _close_lane(room, case)
