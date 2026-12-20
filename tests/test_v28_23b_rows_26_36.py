"""Wave 28.23B pod 2 — SwarmBench rows 26-36 (v28 waves 28.9 through 28.16).

Runs each new scenario module through the same ``Scenario.execute`` + ``Case`` harness the
SwarmBench suite uses, asserting every row passes its concrete checks with zero production
gaps. The integration wave registers the same rows in ``scenarios/__init__.py``; this pod
keeps its own metadata table so the test also guards the registry wiring.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from swarmbench.scenarios import (  # noqa: E402
    s26_topologies_part1,
    s27_topologies_part2,
    s28_casting_workflows_dissent,
    s29_verification_and_documents,
    s30_ssh_remote_devbox,
    s31_se_ci_devops,
    s32_wiki_self_healing,
    s33_security_trust_fence,
    s34_hygiene_anti_entropy,
    s35_steward_guild_rsi,
    s36_warden_canary_rollback,
)
from swarmbench.scenarios.base import Scenario  # noqa: E402

POD_ROWS: tuple[Scenario, ...] = (
    Scenario(
        number=26,
        title="Topologies Part 1 (solo, sequential, parallel, router, hierarchical, generator_critic) compute CriticalSteps math",
        row="Wave 28.9 topologies 1-6 (canonical plans + critical_steps/parallel_speedup_factor telemetry)",
        kind="git",
        run=s26_topologies_part1.run,
        profile="P3",
    ),
    Scenario(
        number=27,
        title="Topologies Part 2 (iterative_refinement, handoff, group_chat, magentic, blackboard, hitl) run deterministically",
        row="Wave 28.9 topologies 7-12 (numeric refinement, baton handoff, dual-ledger stall replan, stigmergy, HITL)",
        kind="git",
        run=s27_topologies_part2.run,
        profile="P3",
    ),
    Scenario(
        number=28,
        title="Casting Director confines personas, workflow overrides hot-reload, blind_round preserves dissent",
        row="Wave 28.10 casting skeletons, .swarm/workflows hot override, save-workflow round-trip, blind_round dissent box",
        kind="git",
        run=s28_casting_workflows_dissent.run,
        profile="P3",
    ),
    Scenario(
        number=29,
        title="Verification postures, anti-slop/voice, forensics badges, prose math and stdlib document auditor",
        row="Wave 28.11 four postures, learn-voice, forensics badges, 108% prose sum, xlsx/docx/pptx doc_file_auditor",
        kind="git",
        run=s29_verification_and_documents.run,
        profile="P3",
    ),
    Scenario(
        number=30,
        title="Direct-SSH devbox claims lock, ControlMaster opts inject, remote evidence works without local git",
        row="Wave 28.12 (ssh_host, remote_relpath) claim lock, SWARM_SSH_OPTS ControlMaster, remote evidence/benchmark",
        kind="git",
        run=s30_ssh_remote_devbox.run,
        profile="P3",
    ),
    Scenario(
        number=31,
        title="Symbol partitioner, Red-first TDD lock, IaC Outbox, Compose lease teardown, /swarm split and watch-pr",
        row="Wave 28.12 SE/CI enforcers (symbol coupling, red-first TDD tamper lock, terraform plan vs apply Outbox, compose teardown)",
        kind="git",
        run=s31_se_ci_devops.run,
        profile="P3",
    ),
    Scenario(
        number=32,
        title="Wiki contradictions, SHA-256 extract cache, onboard brief, specialist recruitment, pivot and preference pills",
        row="Wave 28.13 wiki DECISIONS alert, extract cache, /swarm onboard, recruit specialist, Orthogonal Pivot, Silent Apprentice",
        kind="git",
        run=s32_wiki_self_healing.run,
        profile="P3",
    ),
    Scenario(
        number=33,
        title="Scraped injection is fenced and blocked from behavioral files, packs quarantine tools, cost shield preflights",
        row="Wave 28.14 ASI06 untrusted fence + behavioral blocks, .swarmpack scanner/tools quarantine, confirm_above_usd shield",
        kind="git",
        run=s33_security_trust_fence.run,
        profile="P3",
    ),
    Scenario(
        number=34,
        title="Typo canonicalizer, utterance horizon, slot compaction, janitor sweep/restore, host memory silence, hygiene backup",
        row="Wave 28.15 anti-entropy (baord->board, turn-only gate, keyed slots, repo janitor, MEMORY.md silence, /swarm hygiene)",
        kind="git",
        run=s34_hygiene_anti_entropy.run,
        profile="P3",
    ),
    Scenario(
        number=35,
        title="Steward Guild spends zero tokens on clean runs, PROTEA locates Step-2 drop, coach lesson cuts retries",
        row="Wave 28.16 Steward RSI (0 tokens clean run, @kaizen PROTEA Step-2 fault, @coach delta lesson <=3% budget 0 ms wait)",
        kind="git",
        run=s35_steward_guild_rsi.run,
        profile="P3",
    ),
    Scenario(
        number=36,
        title="@warden canary rollback restores before_snapshot atomically when retry or undo metrics regress",
        row="Wave 28.16 @warden canary rollback (canary -> auto_reverted on regressive retry/undo metrics, exact snapshot restore)",
        kind="git",
        run=s36_warden_canary_rollback.run,
        profile="P3",
    ),
)


def test_pod_rows_cover_26_through_36_with_unique_labels():
    numbers = [scenario.number for scenario in POD_ROWS]
    assert numbers == list(range(26, 37))
    assert len({scenario.row for scenario in POD_ROWS}) == len(POD_ROWS)
    assert all("Wave 28." in scenario.row for scenario in POD_ROWS)


@pytest.mark.parametrize("scenario", POD_ROWS, ids=[f"row_{s.number}" for s in POD_ROWS])
def test_wave_28_23b_row(scenario, tmp_path):
    root = tmp_path / f"row-{scenario.number}"
    root.mkdir(parents=True, exist_ok=True)
    outcome = scenario.execute(root)
    detail = {
        "scenario": outcome.number,
        "title": outcome.title,
        "failed": outcome.failed_checks,
        "violations": outcome.violations,
        "gaps": outcome.gaps,
        "checks_total": len(outcome.checks),
    }
    assert outcome.passed, json.dumps(detail, indent=2, default=str)
    assert outcome.gaps == [], json.dumps(detail, indent=2, default=str)
    assert outcome.checks and all(ok for _name, ok, _detail in outcome.checks), json.dumps(detail, indent=2, default=str)
    assert len(outcome.checks) >= 8, f"row {outcome.number} ran too few checks: {len(outcome.checks)}"
