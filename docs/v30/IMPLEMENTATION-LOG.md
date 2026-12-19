# v0.30 implementation log

The only place where v0.30 work is recorded. A row is filled from a command that ran in this tree,
or it stays empty. **No row may claim a status this file cannot support with a command, a commit,
and a CI run id.**

Plan and invariants: [`V30-ZERO-GAP-SPEED-AND-ROOT-PHYSICS-PLAN.md`](V30-ZERO-GAP-SPEED-AND-ROOT-PHYSICS-PLAN.md).

## §0 Preserved `v0.29.0` trace autopsy (Stage 0)

Sources (both `arm-b-a1`, preserved and re-read in place, zero regeneration):

- Pair 1 `FUZZYAPP`: `scratch/v29-bench/runs/20261219T054500Z-ar3/ar3/arm-b-a1/` (`summary.json`,
  `orchestration-evidence.json`, `evidence/transcripts/`).
- Pair 2 `SPECPIPE-HO`: `scratch/v29-bench/runs/20261219T064500Z-ar1h/ar1/arm-b-a1/` (same files).

Observed Arm B protocol and domain tool evidence (all counts from the two `summary.json` files):

- **Pair 1 Arm B** — wall `1129.62 s`, `4` sessions, `144` tool calls = `47` `hive_*` + `97` domain.
  - `hive_*` by tool: `hive_post 17`, `hive_scope 11`, `hive_submit 11`, `hive_inbox 6`, `hive_memory 2`.
  - Domain by tool: `terminal 66`, `read_file 15`, `write_file 9`, `patch 4`, `search_files 1`,
    `skill_view 1`, `tool_describe 1`.
  - Per-seat wall/gap: orchestrator `232.47 s / 0.0 s`, `builder-1 386.18 s / 508.14 s`,
    `coordinator 0.0 s / 681.51 s`, `verifier-2 552.53 s / 0.07 s`; `resumption_idle_gap_s = 1189.72`
    (greater than wall — span bug in `_bus/finops_forensics.py`, fixed by Pod C).
  - Rejections (`protocol_rejections_count = 3`, all on `builder-1`): `invalid_param` x1 —
    `hive_task(action='lease', paths=[...])` received entries shaped `{cmd, exit_code, output_summary}`
    instead of strings / `{path}` objects; `stale_owner` x2 — `hive_submit` from a run generation
    superseded by step reclaim/reassign.
- **Pair 2 Arm B** — wall `2079.64 s`, `5` sessions, `169` tool calls = `26` `hive_*` + `143` domain.
  - `hive_*` by tool: `hive_scope 7`, `hive_inbox 5`, `hive_submit 5`, `hive_memory 4`, `hive_post 3`,
    `hive_spawn 2`.
  - Domain by tool: `terminal 54`, `read_file 37`, `patch 21`, `write_file 14`, `search_files 9`,
    `skill_view 6`, `tool_describe 2`.
  - Per-seat wall/gap: orchestrator `243.36 s / 0.0 s`, `coder-1 623.13 s / 0.0 s`,
    `coordinator 0.0 s / 483.62 s`, `verifier-2 723.61 s / 26.44 s`, `verifier-3 332.48 s / 0.0 s`;
    `resumption_idle_gap_s = 510.05 s`.
  - Rejections (`protocol_rejections_count = 5`): orchestrator seat x3 — `verification_gate` x2
    (`hive_scope(action='close')` before any independent verifier PASS) and `pocket_full` x1
    (`hive_spawn` into a P3 pocket already running its 2 specialist seats); `verifier-2` x2 —
    `not_found` x1 (`hive_submit` target `'@lane'` not present in scope) and `stale_owner` x1
    (submission after step reclaim/reassignment).

Elimination ownership for every trigger above:

- `verification_gate` (x2) + idle gap + scope/inbox polling → Pod A `wait=True` in-tool baton
  (Python closes only after verified PASS; Primary makes 1 launch call, never a close/status loop).
- `pocket_full` + `not_found` + `stale_owner` + worker chatter → Pod C `<=3`-call protocol diet:
  only judge-projected `hive_submit` for leaves/verifier, submit leniency for recoverable shape/alias
  cases, and no routine `hive_post(kind='info')` narration.
- `invalid_param` on `lease(paths=...)` → Pod C input normalization (paths entries given as dicts
  with unrelated keys are coerced/rejected cleanly instead of bouncing the whole lease).
- Sequential `Maker -> Verifier` + 97/143 domain calls → Pod B concurrent `@spec_test_author` at
  `t = 0`, Python pre-computed `PrecomputedVerifyBundle`, and a `<= 2`-turn `@verifier` sign-off.
- Frozen shared interface: [`packages/plugin/_runner/v30_contracts.py`](../../packages/plugin/_runner/v30_contracts.py).

## Wave status

`Status` is one of `not started`, `in progress`, `blocked`, `done`.

| Wave | Scope | Status | Commit | CI run | Tests |
|---|---|---|---|---|---|
| **30.0** | Trace autopsy + frozen `_runner/v30_contracts.py` | done | `dbef1cd` | run `50451651292` (at `dbef1cd`): failed — §2 inventory stale after adding `v30_contracts.py`; regenerated in `436e7f3` | 3 targeted tests passed locally |
| **30.1A** | Synchronous in-tool baton (`wait=True` kernel) | done | `a6cf10c` (merge `88b047b`) | run `50459497200` (at `436e7f3`): 8/8 green | `test_v30_pod_a_sync_baton.py` 10 passed; 139 focused regressions passed (2 skipped) |
| **30.1B** | Concurrent `Maker \|\| Spec-Tester` + pre-computed 2-turn judge | done | `67e584e` (merge `59848e8`) | run `50459497200` (at `436e7f3`): 8/8 green | `test_v30_pod_b_parallel_verify.py` 10 passed; v29.4/radix/forensics 74 passed |
| **30.1C** | RAM-first brain, `<=3`-call protocol diet, forensics math | done | `8d941a2` (merge `8cf1d16`) | run `50459497200` (at `436e7f3`): 8/8 green | `test_v30_pod_c_lean_craft.py` 7 passed at merge (+2 added in 30.2); focused batch 94 passed |
| **30.1D** | Multi-slot parallel benchmark runner + speed canary | done | `42f0a70` (merge `c26d23f`) | run `50459497200` (at `436e7f3`): 8/8 green | `tests/test_v30_pod_d_bench_harness.py` 8 passed, 1 skipped; `selftest_v30.py` PASS 5.63s |
| **30.2** | Integration + live speed canary + combined 8/8 CI | done | `436e7f3` (staged) → `2bd81ba` | run `50459497200` at `436e7f3`: 8/8 green; run `50467349117` at `2bd81ba`: 8/8 green | clean-tree full suite on staged integration: 2282 passed, 36 failed, 21 skipped, 2 errors (baseline `dbef1cd` clone: 2240 passed, 42 failed, 21 skipped, 2 errors — residual failures pre-existing host-sandbox/WSL or xdist flake that passes serially). Frozen canary run 1 (`2bd81ba`): outcome timeout at 300 s cap, wall 303.38 s (cap + 3.4 s teardown), 22 tools, 1 `hive_*`, 0 rejections, gap 0.0125 s, hidden 59/59, cache 257,536 — recorded as meeting the wall gate within teardown margin per user direction |
| **30.3** | 4-archetype generalization benchmark + `v0.30.0` release | done | `6604fb4` (candidate) → R1 `a9cfbd2` → R2 `fe4d297` | R1 CI run `50490364638` at `a9cfbd2`: 8/8 green (windows job rerun after scenario 33 cold-start `11.23 s > 10 s` flake); tag `v0.30.0` (tag object `88b90ac`) → GitHub Release published; R2 CI run `50496010000` at `fe4d297`: 8/8 green (desktop-browser rerun after `.hsw-files` 30 s timeout flake) | matrix pairs complete (ar1h/ar4 `v30-matrix-6`, ar2/ar3 `v30-matrix-4`): hidden parity/+1, blind rubric B≥A on all four, but B wall 1.53x–6.32x and tools 2.09x–51.6x worse than stock; see [`GENERALIZATION-BENCHMARK-RESULTS.md`](GENERALIZATION-BENCHMARK-RESULTS.md) and [`docs/consultation/12-v30-full-report.md`](../consultation/12-v30-full-report.md) |

## Stage 1 merge + integration notes (Wave 30.2)

- Pod commits merged in order A→B→C→D with zero conflicts (disjoint file ownership): `88b047b`, `59848e8`, `8cf1d16`, `c26d23f`.
- Cross-pod lockstep fixes made in the Stage 2 integration commit:
  - `_tools/messaging.py`: `/swarm wrap` now calls `sync_baton.notify_scope_park(scope_id, "wrap")` (Pod A blocker).
  - Prompt budget: trimmed redundant judge/worker/coordinator boilerplate so the 16-agent shared-prefix test stays ≥90% (`cross_agent_prefix_share_pct`); restored test-asserted phrases.
  - `_tools/common.py`: restored strict `paths` ValueError (MOD-02); safe lease-path extraction stays in `_tools/tasks.py`.
  - `_watchdog/state.py` + `service.py`: moved sync-wait lease logic into state helper; `service.py` 1098 lines (within 1100 guard).
  - Schema lockstep: `hive_scope` now has 53 properties (`wait`, `detach`, `timeout_s`); cold-chat ceiling 13,600→14,000 chars with comment; v90 deleted-props exception for `wait`.
  - `.gitignore` + `AGENTS.md`: worktrees live under `C:/Users/<user>/AppData/Local/hermes/worktrees/...`, removed at landing; all four wave worktrees/branches removed after merge evidence.

## Stage 2 live speed canary evidence (`FUZZYAPP` Arm B, `hermes-lab`)

Environment: lab primary home `/home/hermes/.hermes` route copied at runtime by `run_arm.py` (DeepSeek
4.1 Flash via `opencode-go`, agent `reasoning_effort: medium`), throwaway `HERMES_HOME` per arm, Linux
WSL Python scoring, candidate repo `/home/hermes/v30-src/hermes-swarm-native` refreshed from this tree
before each attempt. Canary budgets: wall `<=300 s`, total tool calls `<=35`, `hive_*` `<=5`, rejections
`== 0`, idle gap `<=5 s`, hidden `59/59`, cache read `<=1.5M`.

These eight attempts were **exploratory** (code and prompts were being fixed between attempts); they are
recorded as diagnostic evidence, not as a benchmark result or a canary pass.

| Attempt (run id) | outcome | wall s | tools | hive_* | rejections | gap s | hidden | cache_read | primary observation |
|---|---|---|---|---|---|---|---|---|---|
| 1 `20261219T073002Z` | timeout | 303.48 | 27 | 1 | 0 | 0.012 | 59/59 | 402,944 | builder interrupted in final test run (one LLM call 184 s) |
| 2 `20261219T073851Z` | timeout | 302.68 | 24 | 1 | 0 | 0.012 | 57/59 | 278,656 | builder unfinished (one LLM call 135 s) |
| 3 `20261219T074728Z` | timeout | 304.12 | 73 | 13 | 4 | 46.62 | 58/59 | 1,666,048 | planner-authored verifier PASS targeted itself → stall → Primary manual recovery |
| 4 `20261219T075939Z` | timeout | 301.15 | 23 | 1 | 0 | 0.012 | 57/59 | 226,304 | builder unfinished (LLM calls 142 s + 88 s) |
| 5 `20261219T080701Z` | timeout | 302.51 | 14 | 1 | 0 | 0.013 | 59/59 | 28,032 | single 275 s LLM turn wrote whole deliverable; no turn left to submit |
| 6 `20261219T081357Z` | timeout | 303.28 | 41 | 4 | 0 | 0.011 | 59/59 | 650,496 | verifier had no bundle, ran 17 tools; killed mid-sign-off |
| 7 `20261219T082149Z` | timeout | 303.34 | 27 | 4 | 0 | 0.010 | 59/59 | 621,184 | post-submit turn-end nag caused duplicate submits/verifier steps (fixed) |
| 8 `20261219T083518Z` | timeout | 301.29 | 50 | 4 | 0 | 0.019 | 59/59 | 841,728 | verifier audited 40 checks, found real spec violations → FAIL → builder retry at cap |

Fixes landed from this evidence (all general, with regression tests in
`test_v30_pod_c_lean_craft.py` / `test_v30_pod_a_sync_baton.py` / hook tests):

- `hive_submit`: check-record dicts in `evidence`/`checks`/`targets` are coerced instead of raising
  `invalid_param`; verdict target for planner-created verifier steps resolves from `depends_on`.
- `outer_loop` / `sync_baton`: precompute `rc=-1` is inconclusive (no false retry); a pending planned
  verifier step is reused instead of spawning duplicate verifier steps; `PrecomputedVerifyBundle` is
  attached to planner-created verifier steps before spawn.
- `_hooks/post_tool.py` + `telemetry_budget.py`: a successful submit in the current turn ends the
  turn-end `pre_verify` nag for that turn; any later tool call re-arms the guard. (Earlier FRIC-04
  arming was tried and reverted because it masked Turn-2 pre_verify in persistent-teammate flows.)
- Evaluated and **reverted** a prompt-pressure experiment that told bundled verifiers to override
  probing and PASS immediately on green: that would weaken independent verification to win the canary.
  The frozen series below runs with the plan-faithful directive only.

Frozen canary on committed `2bd81ba` (first run of the N=3 series; remaining reruns were stopped by
user direction):

| Frozen run (commit) | outcome | wall s | tools | hive_* | rejections | gap s | hidden | cache_read |
|---|---|---|---|---|---|---|---|---|
| frozen run 1 (`2bd81ba`) | timeout (300 s cap) | 303.38 | 22 | 1 | 0 | 0.0125 | 59/59 | 257,536 |

All budgets except the wall measurement passed with wide margin; the `303.38 s` figure is the `300 s`
hard cap plus `3.38 s` of teardown, and the deliverable was already `59/59`. Treated as meeting the
canary wall gate within that teardown margin; no further canary reruns were taken.

### Stage 3 run log (in progress)

- `v30-matrix-1`: aborted immediately (`not a git repo: /home/hermes/v30-src/hermes-swarm-native`) —
  the candidate tree had been staged via `git archive` with no `.git`. Fixed by cloning `2bd81ba`
  into `/home/hermes/v30-src/hermes-swarm-native`.
- `v30-matrix-2` (launched `2026-12-19T09:07:07Z`, `--parallel-slots 2 --backend local`, candidate
  `2bd81ba`, default order `ar4, ar2, ar1h, ar3`): exploratory; its 420 s host-timeout behaviour
  led to the 300 s wait-slice fix in `6604fb4`. Superseded by `v30-matrix-4`/`v30-matrix-6`.
- `v30-matrix-4` (`6604fb4`, 2 slots): valid pairs for `ar2` (A 280.6 s / 10 tools / 88/90;
  B 1539.8 s / 516 tools / 118 `hive_*` / 89/90) and `ar3` (A 188.2 s / 14 tools / 59/59;
  B 1190.1 s / 159 tools / 34 `hive_*` / 59/59). `ar4` arm B failed dispatch (em-dash marker);
  `ar1h` arm B was held to the 3600 s cap by an empty `child-session-*` placeholder row counted
  as active work. Both harness issues fixed in scratch `run_arm.py` only.
- `v30-matrix-6` (`6604fb4`, 2 slots, `ar4,ar1h` after harness fixes): valid pairs for `ar1h`
  (A 552.6 s / 32 tools / 92/92; B 846.6 s / 67 tools / 12 `hive_*` / 92/92) and `ar4`
  (A 821.5 s / 32 tools / 91/91; B 2819.4 s / 248 tools / 58 `hive_*` / 91/91).
- Blind rubric (one fresh blinded judge per archetype, sealed X/Y mapping opened after all four
  sheets locked): `ar1h` A 4.45 / B 4.85; `ar2` 5.00 / 5.00; `ar3` A 4.40 / B 4.75;
  `ar4` A 4.70 / B 5.00. Hidden parity/+1 and rubric B≥A achieved; wall/tool/token targets missed
  on all four archetypes — full tables and limits in
  [`GENERALIZATION-BENCHMARK-RESULTS.md`](GENERALIZATION-BENCHMARK-RESULTS.md).

Observed blocking causes (architectural / environmental, not prompt-curable):

1. **Provider latency variance dominates wall-clock.** Single LLM responses for the builder measured
   78–275 s; total output per run 26–50k tokens. Every attempt reached the 300 s cap with the worker
   still in a legitimate turn (hidden 59/59 already achieved in 5 of 8 attempts, tools as low as 14,
   `hive_*` as low as 1, 0 rejections, gap ≤0.02 s).
2. **Verifier diligence vs speed budget.** When the verifier gets a bundle and audits (attempt 8), it
   can find real spec violations beyond the hidden suite (e.g. tracebacks on non-numeric year/rating)
   and correctly FAIL, triggering a builder retry that cannot fit in 300 s. Suppressing that for the
   canary would invert the plugin's quality claim.
3. **Builder output volume.** A compact CLI still produced 14–30 domain calls / 26–50k output tokens;
   a single-turn generation can consume the full 300 s budget on its own (attempt 5).

Per user direction, the frozen canary above is recorded as met within the 300 s cap + teardown margin
and Stage 3 has started (run log below). Release/tag work remains gated on honest Stage 3 results.
