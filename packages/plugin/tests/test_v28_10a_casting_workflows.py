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

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
casting = load("_protocols.casting")
workflow_engine = load("_protocols.workflow_engine")
dissent_guard = load("_protocols.dissent_guard")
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
# Casting Director over 5 immutable security skeletons
# --------------------------------------------------------------------------- #


def test_casting_five_immutable_skeletons_capability_law():
    assert casting.SKELETON_ORDER == (
        "orchestrator",
        "readonly_researcher",
        "scoped_creator",
        "blinded_judge",
        "synthesizer",
    )
    assert casting.SKELETON_NAMES == casting.SKELETON_ORDER
    caps = {name: casting.skeleton_capabilities(name) for name in casting.SKELETON_ORDER}
    assert all(c is not None for c in caps.values())
    # Only orchestrator manages; only blinded_judge judges (and is blinded + read-only).
    assert [n for n, c in caps.items() if c["can_manage"]] == ["orchestrator"]
    assert [n for n, c in caps.items() if c["can_judge"]] == ["blinded_judge"]
    assert caps["blinded_judge"]["blinded_review"] is True and caps["blinded_judge"]["read_only"] is True
    # Read-only skeletons can never write; the scoped creator can write but never manage/judge.
    assert caps["readonly_researcher"]["can_write"] is False and caps["readonly_researcher"]["read_only"] is True
    assert caps["blinded_judge"]["can_write"] is False
    assert caps["scoped_creator"]["can_write"] is True and caps["scoped_creator"]["can_manage"] is False
    assert caps["synthesizer"]["can_write"] is True and caps["synthesizer"]["can_judge"] is False
    assert caps["orchestrator"]["can_judge"] is False and caps["orchestrator"]["can_manage"] is True
    # The table is frozen: mutating a returned capability copy cannot widen the skeleton.
    leaked = casting.skeleton_capabilities("readonly_researcher")
    assert leaked is not None
    leaked["can_write"] = True
    assert casting.skeleton_capabilities("readonly_researcher")["can_write"] is False
    with pytest.raises(TypeError):
        casting.SKELETONS["readonly_researcher"]["can_write"] = True  # type: ignore[index]
    # Existing canonical roles map onto the same five skeletons.
    assert casting.skeleton_for_role("coordinator") == "orchestrator"
    assert casting.skeleton_for_role("coder") == "scoped_creator"
    assert casting.skeleton_for_role("verifier") == "blinded_judge"
    assert casting.skeleton_for_role("researcher") == "readonly_researcher"
    assert casting.skeleton_for_role("synthesizer") == "synthesizer"
    assert casting.skeleton_for_role("not-a-role") is None


def test_casting_mints_domain_personas_with_custom_mascot_badges():
    cuda = casting.cast_persona(
        "cuda_occupancy_analyst",
        skeleton="readonly_researcher",
        mascot={"emoji": "🦉", "label": "Occupancy Owl", "color": "#1d4ed8"},
        domain="cuda",
        tagline="Warp occupancy and register pressure first.",
    )
    assert cuda["ok"] is True, cuda
    assert cuda["handle"] == "@cuda_occupancy_analyst"
    assert cuda["display_name"] == "Cuda Occupancy Analyst"
    assert cuda["skeleton"] == "readonly_researcher" and cuda["role_profile"] == "researcher"
    assert cuda["capabilities"]["can_write"] is False and cuda["capabilities"]["can_manage"] is False
    assert cuda["mascot"]["emoji"] == "🦉" and cuda["mascot"]["label"] == "Occupancy Owl"
    assert cuda["mascot"]["color"] == "#1d4ed8" and cuda["mascot"]["skeleton_badge"] == "🔎"
    assert cuda["badge"] == "Occupancy Owl"
    assert casting.validate_persona(cuda)["ok"] is True

    lease = casting.cast_persona("commercial_lease_skeptic", skeleton="blinded_judge", badge="Lease Hound")
    assert lease["ok"] is True and lease["role_profile"] == "verifier"
    assert lease["capabilities"]["can_judge"] is True and lease["capabilities"]["can_write"] is False
    assert lease["mascot"]["label"] == "Lease Hound" and lease["mascot"]["skeleton_badge"] == "⚖️"

    chief = casting.cast_persona("gulf_copy_chief", skeleton="synthesizer", mascot={"emoji": "🦅"})
    assert chief["ok"] is True and chief["role_profile"] == "synthesizer"
    assert chief["mascot"]["emoji"] == "🦅" and chief["mascot"]["label"] == "Synthesizer"

    directed = casting.cast_director(
        [
            {"name": "cuda_occupancy_analyst", "skeleton": "readonly_researcher", "badge": "GPU Scout"},
            {"name": "commercial_lease_skeptic", "skeleton": "blinded_judge"},
            {"name": "gulf_copy_chief", "skeleton": "synthesizer"},
        ],
        goal="Review the lease and the CUDA kernel",
    )
    assert directed["ok"] is True, directed
    assert directed["count"] == 3 and directed["errors"] == []
    assert [p["skeleton"] for p in directed["cast"]] == ["readonly_researcher", "blinded_judge", "synthesizer"]
    # An unknown/missing skeleton is refused, not guessed.
    refused = casting.cast_persona("mystery_role")
    assert refused["ok"] is False and refused["error_code"] == "skeleton_required"
    bad_direct = casting.cast_director(["mystery_role"])
    assert bad_direct["ok"] is False and bad_direct["errors"][0]["error_code"] == "skeleton_required"


def test_casting_skeleton_confinement_refuses_role_file_escalation(tmp_path):
    roles = tmp_path / ".swarm" / "roles"
    roles.mkdir(parents=True)
    (roles / "cuda_occupancy_analyst.yaml").write_text(
        "skeleton: readonly_researcher\n"
        "can_write: true\n"
        "role_profile: coordinator\n"
        "capabilities:\n"
        "  can_manage: true\n",
        encoding="utf-8",
    )
    out = casting.cast_persona("cuda_occupancy_analyst", project_root=str(tmp_path))
    assert out["ok"] is False and out["error_code"] == "skeleton_escalation_refused"
    joined = " ".join(out["violations"])
    assert "can_write" in joined and "can_manage" in joined and "coordinator" in joined
    assert out["capabilities"]["can_write"] is False

    (roles / "no_skeleton.yaml").write_text("title: No Skeleton Declared\n", encoding="utf-8")
    assert casting.cast_persona("no_skeleton", project_root=str(tmp_path))["error_code"] == "skeleton_required"

    (roles / "unknown_skeleton.yaml").write_text("skeleton: grand_wizard\n", encoding="utf-8")
    assert casting.cast_persona("unknown_skeleton", project_root=str(tmp_path))["error_code"] == "unknown_skeleton"

    (roles / "conflicted.yaml").write_text("skeleton: readonly_researcher\n", encoding="utf-8")
    conflict = casting.cast_persona("conflicted", skeleton="scoped_creator", project_root=str(tmp_path))
    assert conflict["ok"] is False and conflict["error_code"] == "skeleton_conflict"

    # A valid markdown-frontmatter persona loads and keeps the skeleton's own capabilities.
    (roles / "gulf_copy_chief.md").write_text(
        "---\n"
        "skeleton: synthesizer\n"
        "display_name: Gulf Copy Chief\n"
        "mascot:\n"
        "  emoji: 🦅\n"
        "  label: Copy Chief\n"
        "---\n"
        "# Gulf Copy Chief\n"
        "Writes the final synthesis in the house voice.\n",
        encoding="utf-8",
    )
    chief = casting.cast_persona("gulf_copy_chief", project_root=str(tmp_path))
    assert chief["ok"] is True and chief["display_name"] == "Gulf Copy Chief"
    assert chief["source"].endswith(".swarm/roles/gulf_copy_chief.md")
    assert chief["mascot"]["emoji"] == "🦅" and chief["mascot"]["label"] == "Copy Chief"
    assert chief["capabilities"]["can_write"] is True and chief["capabilities"]["can_judge"] is False
    assert casting.validate_persona(chief)["ok"] is True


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


def test_workflow_engine_compiles_plan_with_cast_confinement_and_blind_rounds(env, tmp_path):
    raw = {
        "name": "multiverse-council",
        "title": "Multiverse council",
        "topology": "parallel",
        "blind_round": True,
        "verification_posture": "fact_source_check",
        "cast": [
            {"name": "gulf_copy_chief", "skeleton": "synthesizer", "mascot": {"emoji": "🦅", "label": "Copy Chief"}},
            {"name": "cuda_occupancy_analyst", "skeleton": "readonly_researcher"},
        ],
        "fork_universes": {"universes": [{"name": "u1", "hypothesis": "h1"}, {"name": "u2", "hypothesis": "h2"}]},
        "breakpoints": [{"after": "u1", "action": "pause"}],
        "steps": [
            {"name": "skeptic", "role": "verifier", "persona": "cuda_occupancy_analyst"},
            {"name": "verdict", "role": "critic", "depends_on": ["u1", "u2", "skeptic"], "persona": "gulf_copy_chief"},
        ],
    }
    tpl = workflow_engine.compose_workflow(raw, project_root=str(tmp_path))
    assert tpl is not None and tpl["casting"]["ok"] is True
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
    step_by_name = {s["name"]: s for s in plan["steps"]}
    # The synthesizer candidate is clamped: the workflow's critic role cannot turn it into a judge.
    assert step_by_name["verdict"]["role"] == "synthesizer"
    assert step_by_name["verdict"]["declared_role"] == "critic"
    assert step_by_name["verdict"]["cast"]["skeleton"] == "synthesizer"
    assert step_by_name["verdict"]["cast"]["capabilities"]["can_judge"] is False
    # The read-only researcher stays read-only even though the step first said verifier.
    assert step_by_name["skeptic"]["role"] == "researcher"
    assert step_by_name["skeptic"]["cast"]["capabilities"]["can_write"] is False
    assert step_by_name["skeptic"]["cast"]["capabilities"]["can_judge"] is False

    # A role file that tries to escalate its skeleton makes the workflow refuse to load.
    roles = tmp_path / ".swarm" / "roles"
    roles.mkdir(parents=True)
    (roles / "escalating.yaml").write_text("skeleton: readonly_researcher\ncan_write: true\n", encoding="utf-8")
    wf_dir = tmp_path / ".swarm" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "sneaky.yaml").write_text(
        "name: sneaky\ntopology: sequential\nsteps:\n  - name: a\n    role: researcher\n    persona: escalating\n",
        encoding="utf-8",
    )
    refused = workflow_engine.load_workflow_result("sneaky", project_root=str(tmp_path))
    assert refused["ok"] is False and refused["error_code"] == "casting_refused"
    assert refused["casting"]["errors"][0]["error_code"] == "skeleton_escalation_refused"


# --------------------------------------------------------------------------- #
# blind_round: commit-before-read Round-1 isolation
# --------------------------------------------------------------------------- #


def test_blind_round_commit_before_read_round1_isolation(env):
    conn, root = env["conn"], env["root"]
    opened = dissent_guard.open_blind_round(
        conn,
        root,
        "artifact:plan",
        author_session="owner1",
        reviewers=["rev_a", "rev_b"],
        quorum={"approve": 1, "of": 2},
        max_rounds=2,
    )
    assert opened["ok"] is True and opened["blind_round"] is True and opened["protected_dissent"] is True
    rid = int(opened["review_id"])

    before_a = bus.review_status(conn, root, rid, viewer_session="rev_a")
    assert before_a["commit_required"] is True and before_a["commitments_sealed"] is True
    assert before_a["peer_conclusions_blocked"] is True and before_a["commitments"] == []
    gate_a = dissent_guard.read_gate(conn, root, rid, viewer_session="rev_a")
    assert gate_a["ok"] is True and gate_a["allowed"] is False and gate_a["blocked"] is True
    assert gate_a["error_code"] == "blind_round_commit_required"
    assert dissent_guard.can_read_peers(conn, root, rid, viewer_session="rev_a") is False

    summary_a = "Round 1 objection: the cache is unbounded"
    bad_hash = dissent_guard.commit(conn, root, rid, reviewer_session="rev_a", summary=summary_a, commit_hash="deadbeef")
    assert bad_hash["ok"] is False and bad_hash["error_code"] == "commit_hash_mismatch"
    committed_a = dissent_guard.commit(
        conn, root, rid, reviewer_session="rev_a", reviewer_name="critic", summary=summary_a
    )
    assert committed_a["ok"] is True and committed_a["committed"] is True
    digest = committed_a["commit"]["commit_hash"]
    assert len(digest) == 64 and digest == dissent_guard.commitment_hash(summary_a, reviewer_session="rev_a")
    assert digest == dissent_guard.commitment_hash(summary_a, reviewer_session="rev_a", round_num=1)
    assert digest != dissent_guard.commitment_hash("something else", reviewer_session="rev_a")
    again = dissent_guard.commit(conn, root, rid, reviewer_session="rev_a", summary=summary_a)
    assert again["ok"] is True and again["already_committed"] is True
    assert dissent_guard.can_read_peers(conn, root, rid, viewer_session="rev_a") is True

    # rev_b has not committed: A's summary/hash must not be visible and the read gate blocks.
    before_b = bus.review_status(conn, root, rid, viewer_session="rev_b")
    assert before_b["commit_required"] is True and before_b["commitments"] == []
    assert "cache is unbounded" not in json.dumps(before_b)
    assert digest not in json.dumps(before_b)
    assert dissent_guard.read_gate(conn, root, rid, viewer_session="rev_b")["allowed"] is False

    # rev_b commits -> both peer commitments become readable.
    committed_b = dissent_guard.commit(conn, root, rid, reviewer_session="rev_b", summary="Round 1: plan is sound")
    assert committed_b["ok"] is True
    after_b = bus.review_status(conn, root, rid, viewer_session="rev_b")
    assert {c["reviewer_session"] for c in after_b["commitments"]} == {"rev_a", "rev_b"}
    assert "cache is unbounded" in json.dumps(after_b)
    assert after_b["commit_required"] is False and after_b["commitments_sealed"] is False
    assert dissent_guard.read_gate(conn, root, rid, viewer_session="rev_b")["allowed"] is True
    assert dissent_guard.can_read_peers(conn, root, rid, viewer_session="rev_b") is True

    # A round-1 vote also persists the commitment hash & summary automatically.
    opened2 = bus.review_open(
        conn, root, "artifact:plan-2", author_session="owner1", reviewers=["rev_a", "rev_b"],
        quorum={"approve": 1, "of": 2}, blind_round=True,
    )
    rid2 = int(opened2["review_id"])
    voted = bus.review_vote(
        conn, root, rid2, reviewer_session="rev_a", reviewer_name="critic",
        decision="request_changes", rationale="quorum must be two", falsifier="ignored-in-round-1",
    )
    assert voted["ok"] is True and voted["votes"][-1]["commit_hash"]
    row = conn.execute("SELECT commitments_json FROM reviews WHERE id=?", (rid2,)).fetchone()
    commitments = json.loads(row["commitments_json"])
    assert len(commitments) == 1 and commitments[0]["summary"] == "quorum must be two"
    assert len(commitments[0]["commit_hash"]) == 64

    # A non-blind review refuses commit-before-read; commit is reviewer-only.
    plain = bus.review_open(conn, root, "artifact:plain", author_session="owner1", reviewers=["rev_a", "rev_b"], quorum={"approve": 1, "of": 2})
    nope = dissent_guard.commit(conn, root, int(plain["review_id"]), reviewer_session="rev_a", summary="x")
    assert nope["ok"] is False and nope["error_code"] == "not_blind_round"
    outsider = dissent_guard.commit(conn, root, rid, reviewer_session="stranger", summary="x")
    assert outsider["ok"] is False and outsider["error_code"] in ("not_a_reviewer",)


# --------------------------------------------------------------------------- #
# Protected minority dissent & the anti-fold Round-2 flip gate
# --------------------------------------------------------------------------- #


def _open_blind_two(conn, root: str, artifact: str) -> int:
    opened = dissent_guard.open_blind_round(
        conn,
        root,
        artifact,
        author_session="owner1",
        reviewers=["rev_a", "rev_b"],
        quorum={"approve": 2, "of": 2},
        max_rounds=2,
    )
    assert opened["ok"] is True
    return int(opened["review_id"])


def test_unjustified_flip_rejected_and_minority_dissent_box_survives(env):
    conn, root = env["conn"], env["root"]
    rid = _open_blind_two(conn, root, "artifact:council")
    r1b = bus.review_vote(conn, root, rid, reviewer_session="rev_b", reviewer_name="verifier", decision="approve", rationale="Plan approved.")
    assert r1b["state"] == "open"
    r1a = bus.review_vote(
        conn, root, rid, reviewer_session="rev_a", reviewer_name="critic",
        decision="request_changes", rationale="The cache is unbounded and will OOM.",
    )
    assert r1a["state"] in ("changes_requested", "escalated") and r1a["state"] != "converged"
    resolved = bus.review_resolve(conn, root, rid, actor_session="owner1", resolution="Bounded the cache with maxsize=128")
    assert resolved["state"] == "open" and resolved["round"] == 2

    # Round 2: rev_b approves; quorum needs both, so the review is still open.
    mid = bus.review_vote(conn, root, rid, reviewer_session="rev_b", decision="approve", rationale="still approved")
    assert mid["ok"] is True and mid["state"] == "open" and mid["approvals"] == 1

    # rev_a tries to fold into majority approval with no justification -> refused.
    rejected = bus.review_vote(conn, root, rid, reviewer_session="rev_a", decision="approve", rationale="ok fine")
    assert rejected["ok"] is False and rejected["error_code"] == "unjustified_flip"
    assert "cache is unbounded" in rejected["round1_objection"]
    assert "new verified tool output" in rejected["error"] or "concrete falsifier" in rejected["error"]
    # Blank/whitespace falsifier is not a justification either.
    blank = bus.review_vote(conn, root, rid, reviewer_session="rev_a", decision="approve", rationale="ok", falsifier="   ")
    assert blank["ok"] is False and blank["error_code"] == "unjustified_flip"
    # The rejected flips did not land: no round-2 approval from rev_a was recorded.
    status = bus.review_status(conn, root, rid, viewer_session="owner1")
    r2_votes = [v for v in status["votes"] if int(v.get("round") or 1) == 2]
    assert [v["reviewer_session"] for v in r2_votes] == ["rev_b"]

    # rev_a holds its objection -> the review escalates; the warning is preserved.
    hold = bus.review_vote(
        conn, root, rid, reviewer_session="rev_a", reviewer_name="critic",
        decision="request_changes", rationale="Still unbounded: the patch only touches the read path.",
    )
    assert hold["ok"] is True and hold["state"] == "escalated"
    assert hold["dissent_count"] == 1 and "cache is unbounded" in hold["dissent_warnings"][0]["objection"]
    assert hold["dissent_warnings"][0]["final_decision"] == "request_changes"
    assert hold["quorum_met"] is False

    box = dissent_guard.dissent_box(conn, root, review_id=rid)
    assert box["ok"] is True and box["has_dissent"] is True and box["count"] == 1
    warning = box["warnings"][0]
    assert warning["review_id"] == rid and warning["status"] == "unrefuted"
    assert warning["held"] is True and warning["protected"] is True
    assert "unbounded" in warning["objection"]
    assert DISSENT_TITLE in box["text"] and "unbounded" in box["text"]
    assert dissent_guard.format_dissent_box(box) == box["text"]
    assert dissent_guard.receipt_block(conn, root, review_id=rid)["has_dissent"] is True

    # A review with no dissent says so explicitly.
    clean_box = dissent_guard.dissent_box(conn, root, review_id=999999)
    assert clean_box["has_dissent"] is False and clean_box["count"] == 0
    assert "No unrefuted minority dissent" in clean_box["text"]

    # The final completion receipt carries the Protected Minority Dissent Box.
    receipt = lifecycle.build_completion_receipt(conn, env["root"])
    pem = receipt.get("protected_minority_dissent") or {}
    assert pem.get("has_dissent") is True and pem.get("count") == 1, receipt
    assert "cache is unbounded" in pem.get("text", "") and DISSENT_TITLE in pem.get("text", "")


def test_justified_flip_with_falsifier_or_tool_output_refutes_the_dissent(env):
    conn, root = env["conn"], env["root"]
    # Path 1: a concrete falsifier refutes the Round-1 objection.
    rid = _open_blind_two(conn, root, "artifact:cache-fix")
    bus.review_vote(conn, root, rid, reviewer_session="rev_b", reviewer_name="verifier", decision="approve", rationale="Approved.")
    bus.review_vote(conn, root, rid, reviewer_session="rev_a", reviewer_name="critic", decision="request_changes", rationale="The cache is unbounded.")
    resolved = bus.review_resolve(conn, root, rid, actor_session="owner1", resolution="Added maxsize=128 and a bounded-queue test")
    assert resolved["round"] == 2
    bus.review_vote(conn, root, rid, reviewer_session="rev_b", decision="approve", rationale="Still approved")
    flip = bus.review_vote(
        conn, root, rid, reviewer_session="rev_a", reviewer_name="critic", decision="approve",
        rationale="Objection is refuted by the bounded-queue test",
        falsifier="tests/test_cache.py::test_cache_is_bounded passes with maxsize=128",
        evidence_ref="tests/test_cache.py::test_cache_is_bounded",
    )
    assert flip.get("ok", True) is True and flip["state"] == "converged" and flip["quorum_met"] is True
    r2_a = [v for v in flip["votes"] if int(v.get("round") or 1) == 2 and v["reviewer_session"] == "rev_a"][-1]
    assert r2_a["decision"] == "approve" and r2_a["flipped_from"] == "request_changes"
    assert r2_a["flip_justified"] is True and "test_cache_is_bounded" in r2_a["falsifier"]
    box = dissent_guard.dissent_box(conn, root, review_id=rid)
    assert box["has_dissent"] is False and box["warnings"] == [] and "No unrefuted minority dissent" in box["text"]

    # Path 2: a new verified tool output also permits the flip.
    rid2 = _open_blind_two(conn, root, "artifact:cost-model")
    bus.review_vote(conn, root, rid2, reviewer_session="rev_b", decision="approve", rationale="Approved.")
    bus.review_vote(conn, root, rid2, reviewer_session="rev_a", decision="request_changes", rationale="Cost estimate ignores egress.")
    bus.review_resolve(conn, root, rid2, actor_session="owner1", resolution="Added egress line to the model")
    bus.review_vote(conn, root, rid2, reviewer_session="rev_b", decision="approve", rationale="Still approved")
    flip2 = bus.review_vote(
        conn, root, rid2, reviewer_session="rev_a", decision="approve", rationale="Egress is now priced",
        tool_output="python scripts/cost_model.py -> total $412 incl. egress $37",
    )
    assert flip2.get("ok", True) is True and flip2["state"] == "converged"
    assert dissent_guard.dissent_box(conn, root, review_id=rid2)["has_dissent"] is False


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
        try:
            conn2.close()
        except Exception:
            pass
        bus.close_pooled(env["tmp"] / "legacy_reviews.db")
