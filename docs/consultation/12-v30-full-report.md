# v0.30 Full Report — Zero-Gap Speed Wave

Date: 2026-12-19. Plan: [`docs/v30/V30-ZERO-GAP-SPEED-AND-ROOT-PHYSICS-PLAN.md`](../v30/V30-ZERO-GAP-SPEED-AND-ROOT-PHYSICS-PLAN.md).
Implementation log and CI receipts: [`docs/v30/IMPLEMENTATION-LOG.md`](../v30/IMPLEMENTATION-LOG.md).
Benchmark tables and judge sheets: [`docs/v30/GENERALIZATION-BENCHMARK-RESULTS.md`](../v30/GENERALIZATION-BENCHMARK-RESULTS.md).

## 1. Executive summary

- Four parallel pods shipped a synchronous in-tool baton, deterministic pre-computed
  verification, RAM-first lean prompts and a multi-slot parallel benchmark harness.
- All four held-out / generalization archetypes produced valid scored pairs (`91/91`, `92/92`,
  `89/90` vs `88/90`, `59/59`): hidden acceptance is at parity with stock Hermes (plus one check on
  `DOSSIER20-HO`), and independent blind judges scored the plugin **≥ stock on all four**
  (`+0.40`, `0.00`, `+0.35`, `+0.30`).
- **The speed target did not generalize.** On the matrix, the plugin arm was `1.53x–6.32x` slower
  wall-clock, with `2.1x–51.6x` more tool calls and `2.9x–72.3x` more cache reads than stock Hermes.
  Only the single lean canary run reached the intended shape (`59/59`, 22 tools, 1 `hive_*`, 0
  rejections, wall 303.4s at the 300s cap + teardown).
- Root cause is architectural, not a missing prompt sentence: when `Primary` chooses a wider
  multi-agent topology, the plugin's per-turn protocol, extra seats and tool churn swamp the
  gains of the synchronous baton. This report records that honestly; `v0.30.0` ships the verified
  seam fixes and the measured trade-off, not a speed-win claim.

## 2. Stage 0 — trace autopsy and frozen contracts

`docs/v30/IMPLEMENTATION-LOG.md` §0 records the exact v0.29 rejection signatures from preserved
Pair 1 (`FUZZYAPP`, 47 `hive_*` calls, `invalid_param` lease-path dicts, 2x `stale_owner`) and
Pair 2 (`SPECPIPE-HO`, 26 `hive_*` calls, 2x `verification_gate`, 1x `pocket_full`, 1x `not_found`,
1x `stale_owner`, `510 s` idle gap) and the per-seat wall/token breakdowns behind them.
`packages/plugin/_runner/v30_contracts.py` froze `SyncLaunchOptions`, `ParallelVerifyPlan`,
`PrecomputedVerifyBundle`, `BrainStorageMode` and the cross-pod seam names before parallel work.

## 3. Stage 1 — pods

- **Pod A (`a6cf10c`) — synchronous baton.** `_runner/sync_baton.py` drives the full DAG in-tool
  behind an event-driven condition, returning closed / awaiting-human / paused / timeout
  payloads; `hive_scope(action='launch')` defaults `wait=True`; watchdog lease stays active while
  blocked. Follow-up fix in `6604fb4`: wait is capped at 300 s slices below Hermes's observed
  420 s host tool-call timeout, returning a resumable `status='timeout'` payload so Primary
  re-enters with `hive_scope(action='resume', wait=True)` instead of being killed and falling back
  to status polling.
- **Pod B (`67e584e`) — parallel verification.** `_runner/parallel_verify.py` adds
  `plan_parallel_verify`, `maybe_dispatch_spec_tester`, `precompute_verify_bundle`,
  `bundle_to_packet_fields`/`bundle_from_packet_fields` and `render_verify_bundle`; judge packets
  carry the deterministic bundle after static gates with the 1–3 tool-call directive;
  `obligation_auditor` adds multi-violation error precedence.
- **Pod C (`8d941a2`) — lean craft.** RAM-first ephemeral brain with disk promotion on
  compaction/retry/coordinator/multi-wave scopes; role-projected tools (judge only
  `hive_submit`, leaf `hive_submit` + blocker-only `hive_post`); `hive_scope` gains
  `wait`/`detach`/`timeout_s`; `hive_submit` leniency/verdict-target resolution; union-interval
  `resumption_idle_gap_s` and 4-way token reconciliation in `finops_forensics`.
- **Pod D (`42f0a70`) — benchmark harness.** `v30-bench` multi-slot runner (slot `k`: port
  `19200+k*20`, WSL `/home/hermes/lab/slot-<k>/<run-id>/`, dedicated TMPDIR, per-slot lock),
  Linux-only scoring, `scripts/canary_v30_speed.py` with pure threshold evaluation.

Integration (`436e7f3`) merged A→B→C→D without conflicts, wired `/swarm wrap` to the baton,
restored prompt-size headroom and regenerated `ARCHITECTURE.md` §2. CI run `50459497200` at
`436e7f3` is 8/8 green. Canary-driven seam fixes landed in `2bd81ba` (CI run `50467349117`, 8/8
green): verdict target resolution from `depends_on`, bundle attachment to planner-created
verifiers, inconclusive `rc=-1` handling, lenient `evidence`/`checks`/`targets` coercion,
post-submit turn-end near suppression, and duplicate-verifier avoidance. `6604fb4` adds the 300 s
wait-slice fix (CI run `50473741090`, 8/8 green). All pod worktrees/branches were removed after
merge evidence.

## 4. Stage 2 — live speed canary

Eight exploratory canary attempts (`FUZZYAPP` Arm B on `hermes-lab`, throwaway homes, WSL Linux
scoring) are tabulated in `IMPLEMENTATION-LOG.md`; seven hit the 300 s wall cap, with five already
at `59/59` hidden, tools as low as 14, `hive_*` as low as 1 and 0 rejections. Frozen run 1 on
`2bd81ba`: `59/59`, 22 tools, 1 `hive_*`, 0 rejections, gap `0.0125 s`, cache `257,536`, wall
`303.38 s` (300 s cap + 3.38 s teardown). A prompt-pressure variant that told the bundled verifier
to override probing and PASS on green was evaluated and reverted — it would have traded the
plugin's independence claim for a timer, so it is not in the shipped code.

## 5. Stage 3 — four-archetype generalization matrix

Candidate `6604fb4`, `--parallel-slots 2`, protocol v1.1, all pairs valid and counterbalanced.
Selected valid pairs: `v30-matrix-6` for ar1h/ar4 (after harness fixes), `v30-matrix-4` for
ar2/ar3. Full numbers, judge sheets, deviations and harness fixes are in
[`GENERALIZATION-BENCHMARK-RESULTS.md`](../v30/GENERALIZATION-BENCHMARK-RESULTS.md).

| Archetype | A wall / tools / hidden | B wall / tools / hidden | B/A wall | B/A tools | Rubric A → B |
|---|---|---|---:|---:|---:|
| SPECPIPE-HO | 553 s / 32 / 92/92 | 847 s / 67 / 92/92 | 1.53x | 2.09x | 4.45 → 4.85 |
| DOSSIER20-HO | 281 s / 10 / 88/90 | 1540 s / 516 / 89/90 | 5.49x | 51.6x | 5.00 → 5.00 |
| FUZZYAPP | 188 s / 14 / 59/59 | 1190 s / 159 / 59/59 | 6.32x | 11.4x | 4.40 → 4.75 |
| STATEOPT | 821 s / 32 / 91/91 | 2819 s / 248 / 91/91 | 3.43x | 7.75x | 4.70 → 5.00 |

Blind judging: one fresh blinded judge per archetype scored sealed X/Y packages built from the
deliverables; mapping was opened after all sheets were locked (`judge_v30_key/key.json`). No judge
saw logs, metrics or the key. Hidden checks and rubric scores agree: the plugin's outputs are at
least as good and often slightly better, but the orchestration overhead is the whole story of
v0.30's speed miss.

Harness-only operator fixes (scratch `v30-bench/scripts/run_arm.py`, no plugin semantics): em-dash
normalization in the dispatch marker check (ar4 prompt), and ignoring empty placeholder
`child-session-*` subagent rows in `active_work` (they otherwise held the runner open to cap
despite an idle finished owner). Earlier matrices aborted by missing `.git` in a `git archive`
candidate, by the host 420 s tool timeout, and by an ar4 dispatch failure are listed as deviations
in the results file; no failed arm was counted as a valid pair.

## 6. Architectural verdict and next steps

What worked: synchronous in-tool baton reachable and gap `~0.01 s`; hidden correctness parity and
blind-rubric ≥ stock; precomputed bundle + judge target resolution removed the v0.29 self-targeting
and missing-bundle stalls; submit leniency and turn-end fix removed the observed rejection classes
on clean paths.

What did not: **cost per result at scale.** Across archetypes the model's chosen topology (4–15
sessions, 12–118 `hive_*` calls, up to 516 tool calls and 26.7M cache reads) is the dominant
factor, and the v0.30 prompt guidance/protocol did not force the lean path. The 300 s canary is
therefore a best-case point, not a median. Next architectural work (not prompt tuning):
1. Make the lean topology an enforced launch default for small/cohesive prompts (e.g. explicit
   topology budget validated at `hive_scope(launch)`, rejecting plain `@coordinator` fan-out
   unless the task truly needs multi-shard work).
2. Budget per seat/step at the baton layer (tool-call and token ceilings with clean blocked
   receipts), so one runaway seat cannot 10x the run.
3. Re-measure with N≥3 runs per archetype, reporting medians and p90, and keep the canary as a
   regression alarm rather than a single-shot gate.

## 7. Release receipt

- Release commit R1: `a9cfbd28560eec240a40f3ab4dce369d8732c421` (v0.30.0 lockstep bump, matrix
  results, blind judge sheets, consultation report, catalog DRAFT).
- Annotated tag: `v0.30.0` (tag object `88b90acedf09028d7fa4aa578cbdfc98e2e37182`), peeled to R1.
- R1 CI: run `50490364638` — 8/8 green (one Windows rerun after a SwarmBench scenario 33
  cold-start timing flake `11.23 s > 10 s`; rerun green). Earlier R1 push `50488807059` failed
  docs consistency/marketplace gates for missing `docs/v30` catalog/status lines and was fixed
  before the tag was cut.
- GitHub Release: <https://github.com/MAHDI-AQ/hermes-swarm/releases/tag/v0.30.0> (published,
  non-draft).
- R2: pins `docs/v30/plugin-catalog-entry.yaml` to R1 (`fe4d297208b08ffed982555bac6a54f8172870f2`);
  R2 push CI run `50496010000` is 8/8 green after one failed desktop-browser first attempt
  (`.hsw-files` visibility timeout; rerun green).
