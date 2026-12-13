"""The ten Wave 4 rows, in plan order, each with its own module and row label."""

from __future__ import annotations

from .base import Scenario

from . import (
    s01_p3_one_file_app,
    s02_p7_overlapping_feature,
    s03_human_coedit,
    s04_non_git_knowledge,
    s05_cross_session_archive,
    s06_flaky_lane_recovery,
    s07_provider_outage,
    s08_non_git_undo,
    s09_partial_harvest,
    s10_phone_remote_cockpit,
)

SCENARIOS: tuple[Scenario, ...] = (
    Scenario(
        number=1,
        title="One-file static app auto-selects P3 and the HTML oracle runs inside hive_submit",
        row="P3 one-file app (zero coordinator overhead, < 10 s cold start, 0 blocked retries)",
        kind="git",
        run=s01_p3_one_file_app.run,
        profile="P3",
        strict_close=True,
    ),
    Scenario(
        number=2,
        title="P7 overlapping feature: lane paths virtualize, conflict chain reaches refinery and verifier",
        row="P7 overlapping feature (0 worktree path errors, conflict -> refinery -> verifier -> atomic close)",
        kind="git",
        run=s02_p7_overlapping_feature.run,
        profile="P7",
    ),
    Scenario(
        number=3,
        title="Human co-editing is classified as human:external with zero escape-latch trips",
        row="Human live co-edit (0 false-positive interrupts, clean merge around human files)",
        kind="git",
        run=s03_human_coedit.run,
        profile="P5",
    ),
    Scenario(
        number=4,
        title="P5 knowledge synthesis in a non-git folder via shadow git and a routed verifier report",
        row="Knowledge synthesis (P5, non-git folder: shadow git, CAS report, doc oracle)",
        kind="plain",
        run=s04_non_git_knowledge.run,
        profile="P5",
    ),
    Scenario(
        number=5,
        title="Closed swarm stays browsable from a fresh session after the host prunes its rows",
        row="Cross-session archive and prune (verdicts, cost, summary, steps survive at 100%)",
        kind="git",
        run=s05_cross_session_archive.run,
        profile="P3",
        strict_close=True,
    ),
    Scenario(
        number=6,
        title="A broken lane is rejected once, repaired, and a dead lane is reshaped instead of retried",
        row="Flaky / bad-lane recovery (exactly one injected failure, no cascade, no gate blocks)",
        kind="git",
        run=s06_flaky_lane_recovery.run,
        profile="P7",
    ),
    Scenario(
        number=7,
        title="Provider outage parks the lane for zero burned attempts and resumes after sleep",
        row="Provider outage and laptop sleep (429 + refused, 4 h tick jump, clean /swarm resume)",
        kind="git",
        run=s07_provider_outage.run,
        profile="P5",
    ),
    Scenario(
        number=8,
        title="Undo on a non-git root restores the exact pre-swarm folder, byte for byte",
        row="Non-git undo exact restore (sha256 tree equality after shadow-git undo)",
        kind="plain",
        run=s08_non_git_undo.run,
        profile="P5",
        strict_close=True,
    ),
    Scenario(
        number=9,
        title="Partial harvest lands two verified lanes and parks the blocked one in the manifest",
        row="Partial harvest (verified lanes land, blocked lane parked, honest manifest)",
        kind="git",
        run=s09_partial_harvest.run,
        profile="P7",
    ),
    Scenario(
        number=10,
        title="Phone-remote cockpit serves a small board API v3 payload, accepts /say, refuses strangers",
        row="Phone-remote cockpit (board v3 under 96 KB, feed round-trip, auth refusal)",
        kind="git",
        run=s10_phone_remote_cockpit.run,
        profile="P5",
    ),
)

BY_NUMBER = {scenario.number: scenario for scenario in SCENARIOS}
