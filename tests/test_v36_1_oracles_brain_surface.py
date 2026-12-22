"""v0.36.1 Lane A — Oracles, Brain Anchoring & Surface Estimator tests (hermetic, zero LLM).

Covers:
1. Bug #1A: prose_math false positives & default advisory mode (with explicit opt-in hard fail intact).
2. Bug #1B: scope_needs_refinery & scope_claim_refinery require >= 2 distinct needs_refinery=True mutators.
3. Bug #4: deliverable_root Brain anchoring & zero stale parent-folder HANDOVER.md leakage into cold chats.
4. Bug #6C: surface estimator uses word-boundary regexes (no substring collisions).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from _kit import load

init = load("__init__")
rs = load("runtime_state")
bus = load("bus")
prose_math = load("_oracles.prose_math")
builtins = load("_oracles.builtins")
profiles = load("_bus.profiles")
brain_layout = load("_brain.layout")
fold_up = load("_brain.fold_up")
shift_ritual = load("_brain.shift_ritual")
pre_llm = load("_hooks.pre_llm")
lifecycle = load("_hooks.lifecycle")
spawn_mod = load("_runner.spawn")


# ---------------------------------------------------------------------------
# Bug #1A: prose_math false positives & default advisory
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sentence",
    [
        # 1. Arrow transition
        "Battery efficiency improved from 78% -> 91% in the second prototype.",
        # 2. Unicode arrow transition
        "Error rate moved 12% → 3% after retry tuning.",
        # 3. Equation / subtraction / multiplication / division operators
        "Remaining headroom is 100% - 35% = 65% under peak load.",
        "Margin check: 100% - 40% - 20% = 40% combined.",
        "Allocation ratio: 80% / 2 = 40% per zone, plus 60% peak reserve.",
        # 4. vs / versus comparisons
        "Lithium-ion efficiency is 85% vs 72% for flow batteries, totaling 157% only if mis-summed.",
        "Round-trip efficiency was 90% versus 68% across pilot sites.",
        # 5. Year / temporal / baseline / target / cap / limit / peak / average / overlap
        "Solar share rose from 32% in 2022 to 48% in 2025 with a 55% target cap.",
        "Average utilization is 62% with peak load at 94%, overlapping standby capacity of 41%.",
        # 6. Research prose with vague phrases (accounts for / share of / combined / of total)
        "Grid storage accounts for 45% of peak shaving, while residential share of backup is 60% combined.",
        "The baseline share of renewable demand is 70% and the reduced curtailment metric is 45% of total.",
        # 7. Unrelated metric lines ending with a combined/overall summary line (not a bullet partition)
        "Availability target: 99%\nLatency reduction: 40%\nCombined SLA score: 95%\n",
        # 8. Multi-number prose lines without bullet syntax
        "Peak load reached 85% while off-peak stayed at 40%\nBaseline reserve cap: 70%\nTotal grid health: 92%\n",
    ],
)
def test_prose_math_eliminates_false_positives_without_rewriting_percent(sentence: str) -> None:
    res = prose_math.check_prose(sentence)
    assert res["ok"] is True, f"false positive for {sentence!r}: {res['findings']}"
    assert res["findings"] == []


def test_prose_math_still_catches_real_broken_partitions_and_equations() -> None:
    # Explicit partition summing past 100%
    bad = prose_math.check_prose("Housing is 60% of spend and operations is 50%, totaling 110% of the budget.")
    assert bad["ok"] is False
    assert any(f["kind"] == "percentage_sum" for f in bad["findings"])

    # Explicit bullet partition mismatch & >100%
    bullet = "- Housing: 60%\n- Food: 50%\n- Total: 110%\n"
    res_b = prose_math.check_prose(bullet)
    assert res_b["ok"] is False
    assert any(f["kind"] == "percentage_sum" for f in res_b["findings"])

    # Stated total mismatch on genuine partition
    mismatch = prose_math.check_prose("Alpha is 30% of the budget and Beta is 30%, totaling 70% of the budget.")
    assert mismatch["ok"] is False
    assert any(f["kind"] == "percentage_total_mismatch" for f in mismatch["findings"])

    # Explicit broken arithmetic equation
    eq_bad = prose_math.check_prose("The budget formula gives 12 + 30 = 45.")
    assert eq_bad["ok"] is False
    assert eq_bad["findings"][0]["kind"] == "equation"


def test_builtins_prose_math_defaults_advisory_even_on_analytical_pack_and_hard_fails_on_opt_in(
    tmp_path: Path,
) -> None:
    doc = tmp_path / "brief.md"
    doc.write_text(
        "# Budget Brief\n\nHousing is 60% of spend and operations is 50%, totaling 110% of the budget.\n",
        encoding="utf-8",
    )

    # Default (auto posture, even with research.* analytical pack) => advisory, never hard-fail.
    plan_auto = builtins.build_plan(["brief.md"], str(tmp_path), domain_pack="research.energy")
    res_auto = builtins.run_plan(plan_auto, root=str(tmp_path), domain_pack="research.energy", manifest={})
    pm_auto = [c for c in res_auto["checks"] if c["check"] == "prose_math"]
    assert pm_auto, f"prose_math should still emit advisory check: {res_auto['checks']}"
    assert pm_auto[0]["ok"] is True
    assert res_auto["ok"] is True
    assert "advisory:" in pm_auto[0]["detail"].lower()
    assert "%" in pm_auto[0]["detail"] and "percent" in pm_auto[0]["detail"].lower()

    # Explicit opt-in via plan.prose_math=True => hard-fail.
    plan_opt = {**plan_auto, "prose_math": True}
    res_opt = builtins.run_plan(plan_opt, root=str(tmp_path), manifest={})
    pm_opt = [c for c in res_opt["checks"] if c["check"] == "prose_math"]
    assert pm_opt and pm_opt[0]["ok"] is False
    assert res_opt["ok"] is False

    # Explicit opt-in via manifest enforce_prose_math=True => hard-fail.
    res_man = builtins.run_plan(plan_auto, root=str(tmp_path), manifest={"enforce_prose_math": True})
    pm_man = [c for c in res_man["checks"] if c["check"] == "prose_math"]
    assert pm_man and pm_man[0]["ok"] is False
    assert res_man["ok"] is False


# ---------------------------------------------------------------------------
# Bug #1B: scope_needs_refinery & scope_claim_refinery
# ---------------------------------------------------------------------------


def _make_refinery_scope(tmp_path: Path, scope_id: str) -> sqlite3.Connection:
    conn = bus.connect(str(tmp_path / f"{scope_id}.db"), pooled=False)
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        scope_id=scope_id,
        owner_session="sess-owner-ref",
        tier="B",
        vision_anchor={"goal": "test refinery gating"},
        loop_spec={"project_root": str(tmp_path)},
    )
    return conn


def test_scope_needs_refinery_requires_two_distinct_mutator_worktrees(tmp_path: Path) -> None:
    conn = _make_refinery_scope(tmp_path, "sc-ref-1")
    try:
        # 1. Single coder worktree -> False (never auto-spawn refinery for single writer).
        bus.roster_upsert(
            conn, "sc-ref-1", "w1", role_name="w1", role_profile="coder",
            parent_session="owner", worktree_path=str(tmp_path / "wt-1"),
        )
        assert bus.scope_needs_refinery(conn, "sc-ref-1") is False

        # Verify scope_claim_refinery also rejects single coder worktree when require_multi_mutator=True.
        s1 = bus.step_create(conn, "sc-ref-1", name="c1", role_profile="coder")
        bus.step_claim_cas(conn, "sc-ref-1", "w1", role_name="w1")
        bus.step_submit(conn, "sc-ref-1", s1, "w1", "done", summary="ok", files_changed=["a.py"])
        assert bus.scope_claim_refinery(conn, "sc-ref-1", require_multi_mutator=True) is None

        # 2. Second worktree belonging to a non-mutator/researcher role (needs_refinery=False) -> still False.
        bus.roster_upsert(
            conn, "sc-ref-1", "r1", role_name="r1", role_profile="researcher",
            parent_session="owner", worktree_path=str(tmp_path / "wt-research"),
        )
        assert bus.scope_needs_refinery(conn, "sc-ref-1") is False
        assert bus.scope_claim_refinery(conn, "sc-ref-1", require_multi_mutator=True) is None

        # 3. Second distinct mutator worktree (needs_refinery=True) -> True!
        bus.roster_upsert(
            conn, "sc-ref-1", "w2", role_name="w2", role_profile="coder",
            parent_session="owner", worktree_path=str(tmp_path / "wt-2"),
        )
        assert bus.scope_needs_refinery(conn, "sc-ref-1") is True
        ref_id = bus.scope_claim_refinery(conn, "sc-ref-1", require_multi_mutator=True)
        assert ref_id is not None and ref_id > 0
    finally:
        conn.close()


def test_scope_needs_refinery_false_for_pure_research_dossier_worktrees(tmp_path: Path) -> None:
    conn = _make_refinery_scope(tmp_path, "sc-ref-res")
    try:
        for i in (1, 2):
            bus.roster_upsert(
                conn, "sc-ref-res", f"r{i}", role_name=f"r{i}", role_profile="researcher",
                parent_session="owner", worktree_path=str(tmp_path / f"wt-r{i}"),
            )
            st = bus.step_create(conn, "sc-ref-res", name=f"res-{i}", role_profile="researcher")
            bus.step_claim_cas(conn, "sc-ref-res", f"r{i}", role_name=f"r{i}")
            bus.step_submit(conn, "sc-ref-res", st, f"r{i}", "done", summary="dossier", files_changed=["notes.md"])
        assert bus.scope_needs_refinery(conn, "sc-ref-res") is False
        assert bus.scope_claim_refinery(conn, "sc-ref-res", require_multi_mutator=True) is None
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Bug #4: Deliverable-root Brain anchoring & stale parent HANDOVER leakage
# ---------------------------------------------------------------------------


def test_brain_anchors_to_deliverable_root_and_never_leaks_parent_handover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hh = tmp_path / "hermes-home"
    monkeypatch.setenv("HERMES_HOME", str(hh))
    parent = tmp_path / "workspace"
    pinball = parent / "OVERCLOCK PINBALL"
    energy = parent / "energy-storage-brief"
    pinball.mkdir(parents=True)
    energy.mkdir(parents=True)

    # 1. Closing a scope inside OVERCLOCK PINBALL writes handover anchored to pinball, NOT parent.
    fold_res = fold_up.close_scope_fold(
        None,
        "sc-pinball",
        project_root=str(parent),
        goal="Build OVERCLOCK PINBALL inside subfolder `OVERCLOCK PINBALL/`",
        deliverable_root=str(pinball),
        summary="Shipped OVERCLOCK PINBALL physics engine and table art.",
        next_priority="Tune bumper restitution",
        remove_mission=False,
    )
    assert fold_res["ok"] is True
    pinball_bd = Path(fold_res["brain_dir"])
    parent_bd = brain_layout.resolve_brain_dir(parent)
    assert pinball_bd != parent_bd
    ho_text = (pinball_bd / "HANDOVER.md").read_text(encoding="utf-8")
    assert "OVERCLOCK PINBALL" in ho_text
    assert "deliverable_root" in ho_text
    assert "sc-pinball" in ho_text

    # 2. Simulate legacy stale OVERCLOCK PINBALL handover already present directly in parent brain.
    brain_layout.ensure_project_brain(parent, primary_session="sess-old")
    fold_up.append_handover(
        parent_bd,
        "## Handover — 2026-12-01T00:00:00Z — scope sc-pinball-legacy\n\n"
        f"<!-- hermes-swarm:meta {json.dumps({'scope_id': 'sc-pinball-legacy', 'deliverable_root': str(pinball)})} -->\n\n"
        "### Summary\nOVERCLOCK PINBALL multiball scoring finished.\n",
    )

    # 3. Querying shift_start_packet for energy-storage-brief MUST return "" (cross-subfolder rejected).
    pkt_cross = shift_ritual.shift_start_packet(
        project_root=str(parent),
        deliverable_root=str(energy),
        user_message="Write an energy storage brief in folder `energy-storage-brief/`",
    )
    assert "OVERCLOCK PINBALL" not in pkt_cross
    assert pkt_cross == ""

    # 4. Cold unrelated chat in parent folder MUST NOT receive stale handover AND MUST stay dormant.
    rs.reset_runtime_state_for_tests() if hasattr(rs, "reset_runtime_state_for_tests") else None
    out = pre_llm._on_pre_llm_call(
        session_id="sess-fresh-energy",
        platform="desktop",
        user_message="Write an energy storage brief inside subfolder `energy-storage-brief/`.",
        cwd=str(parent),
    )
    assert out is None or "OVERCLOCK PINBALL" not in str(out.get("context") or "")
    assert out is None


def test_pre_llm_cold_chat_never_bypasses_dormancy_on_parent_handover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hh = tmp_path / "hermes-home-cold"
    monkeypatch.setenv("HERMES_HOME", str(hh))
    parent = tmp_path / "workspace"
    parent.mkdir(parents=True)
    info = brain_layout.ensure_project_brain(parent, primary_session="sess-prev")
    bd = Path(info["brain_dir"])
    fold_up.append_handover(
        bd,
        "## Handover — 2026-12-01T00:00:00Z — scope sc-old\n\n"
        "### Summary\nOVERCLOCK PINBALL multiball scoring finished.\n",
    )

    # Unrelated fresh session (no resume intent, no swarm opt-in) must return None and NOT leak handover.
    out = pre_llm._on_pre_llm_call(
        session_id="sess-unrelated-cold-1",
        platform="desktop",
        user_message="Explain how solid-state batteries work.",
        cwd=str(parent),
    )
    assert out is None

    # Explicit resume session on the same project still gets orientation!
    out_resume = pre_llm._on_pre_llm_call(
        session_id="sess-resume-same-1",
        platform="desktop",
        user_message="Continue where we left off on the previous task.",
        cwd=str(parent),
    )
    assert out_resume is not None
    assert "[SHIFT-START ORIENTATION" in str(out_resume.get("context") or "")
    assert "OVERCLOCK PINBALL" in str(out_resume.get("context") or "")


def test_resolve_deliverable_root_supports_missing_subfolder_safely(tmp_path: Path) -> None:
    parent = tmp_path / "projects"
    parent.mkdir()
    resolved = brain_layout.resolve_deliverable_root(
        parent,
        goal="Create an energy brief inside subfolder `energy-storage-brief/`",
        allow_missing=True,
    )
    assert Path(resolved) == (parent / "energy-storage-brief").resolve()
    # Still rejects traversal even when allow_missing=True.
    escaped = brain_layout.resolve_deliverable_root(
        parent,
        goal="Create inside subfolder `../escape/`",
        allow_missing=True,
    )
    assert Path(escaped) == parent.resolve()


# ---------------------------------------------------------------------------
# Bug #6C: Surface estimator word-boundary precision
# ---------------------------------------------------------------------------


def test_estimate_profile_no_substring_false_positives_for_node_api_prose() -> None:
    est = profiles.estimate_profile(
        "Build a Node.js API serving static assets, CSS classes, client address lookup, and bandwidth monitoring."
    )
    assert "gateway" not in est["surfaces"], est
    assert "cli" not in est["surfaces"], est
    assert "docs" not in est["surfaces"], est
    assert "desktop" not in est["surfaces"], est
    assert est["profile"] != "P12", est
    assert est["band"] != "multi_surface", est


def test_estimate_profile_still_matches_real_surface_tokens() -> None:
    est = profiles.estimate_profile(
        "Update the gateway FastAPI SSE endpoint, CLI installer, and desktop cockpit."
    )
    assert "gateway" in est["surfaces"]
    assert "cli" in est["surfaces"]
    assert "desktop" in est["surfaces"]
    assert est["band"] == "multi_surface"
