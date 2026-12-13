"""The fifteen plan rows, in row order, each with its own module and row label.

Rows 1–10 are the v26 Wave 4 table; rows 11–15 are the v27 Wave 5 expansion (judge ground truth,
priority wakes and blinding, time-travel fork + repo lock + campaigns, tool/skill/MCP inheritance
and honest git failures, CLI-only parity).
"""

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
    s11_judge_ground_truth,
    s12_priority_steer_and_blinding,
    s13_time_travel_lock_campaign,
    s14_inheritance_port_and_honest_commit,
    s15_cli_only_steering,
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
    Scenario(
        number=11,
        title="The verifier tests the unmerged candidate and a semantic conflict is caught before landing",
        row="VER-01 + VER-02 judge ground truth (inspection worktree at the candidate, combined-tree oracle blocks the land)",
        kind="git",
        run=s11_judge_ground_truth.run,
        profile="P7",
        strict_close=True,
    ),
    Scenario(
        number=12,
        title="One early steer survives thirty info posts and a blinded critic cannot read the maker",
        row="CTX-05 + CTX-08 priority wake and blinded review (steer rendered and obeyed, maker rationale withheld)",
        kind="git",
        run=s12_priority_steer_and_blinding.run,
        profile="P5",
    ),
    Scenario(
        number=13,
        title="A fork branches from the historical commit, the repo lock collides atomically, and two rounds advance",
        row="SILENT-06 + LIFE2-02 + SILENT-04 time-travel fork, same-repo atomic lock, autonomous round 2",
        kind="git",
        run=s13_time_travel_lock_campaign.run,
        profile="P5",
    ),
    Scenario(
        number=14,
        title="A child inherits skills and MCP servers with a port lease, and a failed git commit fails honestly",
        row="TOOL-01 + TOOL-06 + PROJ-08 toolset/MCP inheritance, per-lane SWARM_PORT, honest commit failure",
        kind="git",
        run=s14_inheritance_port_and_honest_commit.run,
        profile="P5",
    ),
    Scenario(
        number=15,
        title="Goal correction, approval and reply all run from a terminal with zero Desktop dependency",
        row="UX-03 + UX-05 + UX-06 CLI-only /swarm-goal, approve and reply (no cockpit, no HTTP)",
        kind="git",
        run=s15_cli_only_steering.run,
        profile="P5",
        strict_close=True,
    ),
)

BY_NUMBER = {scenario.number: scenario for scenario in SCENARIOS}
