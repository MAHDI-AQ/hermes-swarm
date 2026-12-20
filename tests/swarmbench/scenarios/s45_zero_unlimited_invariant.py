"""Row 45 — the universal ``0 = unlimited`` invariant across v28 numeric thresholds.

Every soft cap and numeric guard exercised here treats ``0`` as unlimited/disabled: it is
preserved by parsing/clamping, it never triggers a block, a spin interrupt, a spill, a
compaction, a subdivision failure or a division-by-zero error, and it does not turn into a
default value — while a non-zero limit still enforces.
"""

from __future__ import annotations

import json
from pathlib import Path

from _kit import load

from ..harness import git, write_text
from .base import Case, Scenario, as_json

path_utils = load("path_utils")
router = load("_spaces.skill_router")
postures = load("_oracles.postures")
compactor = load("_hygiene.budget_compactor")
warden = load("_stewards.warden")
recitation = load("_brain.recitation")
spin = load("_brain.spin_detector")
post_tool = load("_hooks.post_tool")
runner_state = load("_runner.state")
pool = load("_bus.pool")
bus = load("bus")


class _ZeroCtx:
    """Config view exposing zero for every cap the runner reads."""

    def __init__(self, value: int = 0) -> None:
        self._value = value

    def get_config(self, key: str, default=None):
        return self._value

    def session_cwd(self) -> str:
        return ""


def _settle(room, case: Case) -> None:
    with room.conn:
        for step in room.step_rows():
            role = str(step.get("role_profile") or "").lower()
            if role in ("coordinator", "verifier"):
                continue
            if str(step.get("status") or "") != "done":
                room.conn.execute(
                    "UPDATE steps SET status='done' WHERE scope_id=? AND step_id=?",
                    (room.scope_id, step["step_id"]),
                )
    room.conn.commit()
    verifier = next(
        (
            s
            for s in room.step_rows()
            if str(s.get("role_profile") or "").lower() == "verifier"
            and str(s.get("status") or "") != "done"
        ),
        None,
    )
    if verifier:
        room.lane(str(verifier["name"]), role="verifier")
        passed = room.submit(
            str(verifier["name"]),
            verdict="PASS",
            target="coder-1",
            summary="0=unlimited invariant verified across v28 thresholds",
            evidence=["README.md"],
        )
        case.check("verifier_verdict_recorded", bool(passed.get("ok")), as_json(passed)[:300])


def run(room, case: Case) -> None:
    write_text(room.project, "README.md", "# checkout\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")
    room.launch("Verify every zero threshold stays unlimited", paths=["README.md"], profile="P5")
    conn = room.conn

    # ── shared parsing/clamping primitives ────────────────────────────────────
    case.check("clamp_int_preserves_zero_as_unlimited", path_utils.clamp_nonneg_int(0, 5) == 0 and path_utils.clamp_nonneg_int("0", 5) == 0 and path_utils.clamp_nonneg_int(-3, 5) == 0, "0 and negatives clamp to unlimited 0")
    case.check("clamp_float_preserves_zero_as_unlimited", path_utils.clamp_nonneg_float(0.0, 1.5) == 0.0 and path_utils.clamp_nonneg_float("0", 1.5) == 0.0 and path_utils.clamp_nonneg_float(-1.0, 1.5) == 0.0, "0.0 preserved")
    case.check("clamp_nonzero_limits_still_enforced", path_utils.clamp_nonneg_int(99, 5, max_val=10) == 10 and path_utils.clamp_nonneg_int(0, 5, allow_zero_unlimited=False) == 5 and path_utils.clamp_nonneg_float(0, 1.5, allow_zero_unlimited=False) == 1.5, "non-zero path enforced")

    # ── skill routing: max_auto_skills=0 is unlimited ─────────────────────────
    for name, desc in {
        "pytest-runner": "Run pytest test suites and triage failing tests",
        "git-pr": "Open GitHub pull requests and review diffs",
        "docs-writer": "Write release notes and markdown documentation",
    }.items():
        write_text(room.home, f"skills/{name}/SKILL.md", f"---\nname: {name}\ndescription: {desc}\n---\n# {name}\n")
    old_skills_tool = router._skills_tool
    router._skills_tool = lambda: None
    try:
        routed = router.route_task("fix failing pytest tests and open a github pull request with release notes", max_auto_skills=0)
        case.check("max_auto_skills_zero_routes_all_matches", router.resolve_max_auto_skills(0) == 0 and router.resolve_max_auto_skills("0") == 0 and routed.get("unlimited") is True and len(routed.get("names") or []) == 3 and routed.get("omitted") == [], as_json(routed.get("names")))
    finally:
        router._skills_tool = old_skills_tool

    # ── polish rounds: 0 = unlimited ──────────────────────────────────────────
    unlimited_plan = postures.select_posture("write a memo", [], override="dynamic_rubric", max_polish_rounds=0)
    default_plan = postures.select_posture("write a memo", [], override="dynamic_rubric")
    case.check("polish_rounds_zero_is_unlimited", unlimited_plan.get("max_polish_rounds") == 0 and unlimited_plan.get("unlimited_polish") is True and postures.polish_rounds_allowed(unlimited_plan, 99) is True, as_json({k: unlimited_plan.get(k) for k in ("max_polish_rounds", "unlimited_polish")}))
    case.check("polish_rounds_default_still_caps", int(default_plan.get("max_polish_rounds") or 0) > 0 and postures.polish_rounds_allowed(default_plan, 1) is True and postures.polish_rounds_allowed(default_plan, int(default_plan.get("max_polish_rounds") or 0)) is False, str(default_plan.get("max_polish_rounds")))

    # ── hygiene soft targets: 0 = unlimited ───────────────────────────────────
    long_memory = "# Pinned\n" + "\n".join(f"- rule {i} with enough words" for i in range(80)) + "\n"
    compacted_text = compactor.compact_text(long_memory, target=0)
    pinned_file = room.project / ".swarm" / "PINNED.md"
    pinned_file.parent.mkdir(parents=True, exist_ok=True)
    pinned_text = "\n".join(f"- row {i}" for i in range(90)) + "\n"
    pinned_file.write_text(pinned_text, encoding="utf-8")
    untouched = compactor.apply_soft_target(pinned_file, kind="pinned", target=0)
    case.check("soft_target_zero_never_over_limit", compactor.resolve_soft_target("pinned", config={"pinned_soft_lines": 0}) == 0 and compactor.is_over_soft_target(1000, 0) is False and compactor.is_over_soft_target(1000, 50) is True, "over-limit check")
    case.check("compaction_target_zero_leaves_text_untouched", compacted_text.get("changed") is False and compacted_text.get("lines_after") == len(long_memory.splitlines()) == 81, as_json(compacted_text)[:250])
    case.check("soft_target_file_zero_leaves_file_untouched", untouched.get("changed") is False and len(pinned_file.read_text(encoding="utf-8").splitlines()) == 90, as_json(untouched)[:250])

    # ── steward role memory: 0 = unlimited ────────────────────────────────────
    long_role = "# Role memory — coder\n\n" + "\n".join(f"- lesson {i}: unique detail {i}" for i in range(45)) + "\n"
    unlimited_review = warden.review(
        {"steward": "coach", "target_path": ".swarm/roles/coder.memory.md", "content": long_role},
        project_root=str(room.project),
        config={"role_memory_soft_lines": 0, "rsi_mode": "canary_auto"},
    )
    case.check("role_memory_zero_skips_compaction", unlimited_review.get("allowed") is True and unlimited_review.get("compacted") is False and len(str(unlimited_review.get("proposal", {}).get("content") or "").splitlines()) == 47, as_json({k: unlimited_review.get(k) for k in ("allowed", "compacted")}))
    case.check("rsi_budget_zero_is_off_not_error", warden.resolve_rsi_max_budget_share(0) == 0.0 and warden.resolve_rsi_max_budget_share(0.05) == 0.05, "budget share")

    # ── log spill threshold: 0 disables spill ────────────────────────────────
    try:
        recitation.set_setting("log_spill_threshold_chars", 0)
        digest = post_tool._on_transform_terminal_output(
            command="pytest -q",
            output="x" * 60000 + "\nERROR boom\n",
            returncode=1,
            task_id="no-lease-45",
            tool_call_id="tc-45",
        )
        case.check("log_spill_threshold_zero_disables_spill", recitation.get_int_setting("log_spill_threshold_chars", 12000) == 0 and digest is None, f"threshold={recitation.get_int_setting('log_spill_threshold_chars', 12000)} digest={str(digest)[:80]}")
    finally:
        recitation.set_setting("log_spill_threshold_chars", None)

    # ── repeated-error spin threshold: 0 disables intervention ────────────────
    try:
        recitation.set_setting("repeat_error_threshold", 0)
        spin.reset_session("spin-45")
        observations = [
            spin.observe_result(
                "spin-45",
                tool_name="terminal",
                args={"command": "pytest -q"},
                result="AssertionError: boom",
                failed=True,
            )
            for _ in range(20)
        ]
        case.check("repeat_error_threshold_zero_never_intervenes", spin.get_repeat_error_threshold() == 0 and len(observations) == 20 and all(o.get("intervene") is False and o.get("reason") == "disabled" for o in observations), as_json(observations[-1])[:250])
        case.check("pre_tool_block_empty_when_spin_disabled", spin.pre_tool_block("spin-45", "terminal", {"command": "pytest -q"}) == "", "no block")
        recitation.set_setting("repeat_error_threshold", 2)
        spin.reset_session("spin-45")
        first = spin.observe_result("spin-45", tool_name="terminal", args={"command": "pytest -q"}, result="AssertionError: boom", failed=True)
        second = spin.observe_result("spin-45", tool_name="terminal", args={"command": "pytest -q"}, result="AssertionError: boom", failed=True)
        case.check("nonzero_spin_threshold_still_enforces", first.get("intervene") is False and second.get("intervene") is True, as_json({"first": first.get("intervene"), "second": second.get("intervene")}))
    finally:
        recitation.set_setting("repeat_error_threshold", None)
        spin.reset_session("spin-45")

    # ── runner concurrency / wake / bounce caps: 0 = unlimited ────────────────
    zero_ctx = _ZeroCtx(0)
    caps = {
        "children": runner_state._max_concurrent_children_cap(zero_ctx),
        "tree": runner_state._max_tree_active_workers_cap(zero_ctx),
        "scope": runner_state._max_scope_active_workers_cap(zero_ctx),
        "wakes": runner_state._max_wakes_per_member_cap(zero_ctx),
        "bounces": runner_state._max_pair_bounces_cap(zero_ctx),
    }
    case.extras["runner_caps_zero"] = caps
    case.check("runner_caps_preserve_zero", all(v == 0 for v in caps.values()), as_json(caps))

    # ── spawn depth 0 = unlimited, non-zero still refuses ─────────────────────
    prev_limits = pool.limits()
    try:
        limited = pool.set_limits(spawn_depth=0, children_max=0, workers_max=0, tree_cap=0)
        case.check("pool_limits_preserve_zero", limited.get("spawn_depth") == 0 and limited.get("children_max") == 0 and limited.get("workers_max") == 0 and limited.get("tree_cap") == 0, as_json(limited)[:300])
        root = "sc2845-root"
        bus.scope_open(conn, root_swarm_id=root, owner_session="owner_45", tier="B", vision_anchor={"goal": "depth probe"}, scope_id=root)
        bus.scope_open(conn, root_swarm_id=root, parent_scope_id=root, owner_session="owner_45", tier="B", vision_anchor={"goal": "depth probe"}, scope_id="sc2845-child1")
        grandchild = bus.scope_open(conn, root_swarm_id=root, parent_scope_id="sc2845-child1", owner_session="owner_45", tier="B", vision_anchor={"goal": "depth probe"}, scope_id="sc2845-child2")
        case.check("spawn_depth_zero_allows_nested_sub_swarms", bool(grandchild) and int(grandchild.get("depth") or 0) == 2, as_json(grandchild)[:250])
        pool.set_limits(spawn_depth=1, children_max=16, workers_max=15, tree_cap=0)
        refused = False
        try:
            bus.scope_open(conn, root_swarm_id=root, parent_scope_id="sc2845-child2", owner_session="owner_45", tier="B", vision_anchor={"goal": "depth probe"}, scope_id="sc2845-child3")
        except ValueError as exc:
            refused = "max_spawn_depth" in str(exc)
        case.check("nonzero_spawn_depth_refuses_next_level", refused, "depth limit enforced")
    finally:
        pool.set_limits(
            children_max=prev_limits.get("children_max"),
            workers_max=prev_limits.get("workers_max"),
            spawn_depth=prev_limits.get("spawn_depth"),
            tree_cap=prev_limits.get("tree_cap"),
            member_cap=prev_limits.get("member_cap"),
            source=prev_limits.get("source") or "config",
        )

    _settle(room, case)


SCENARIO = Scenario(
    number=45,
    title="Universal 0 = unlimited invariant: every numeric threshold/soft-cap disables cleanly without false blocks or division-by-zero",
    row="Universal 0 = unlimited Invariant Check (asserting 0 cleanly disables every numeric threshold/soft-cap across v28 without division-by-zero, errors, or false blocks)",
    kind="git",
    run=run,
    profile="P5",
    strict_close=True,
)
