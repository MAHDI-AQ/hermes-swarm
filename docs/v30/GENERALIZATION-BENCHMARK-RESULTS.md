# v0.30.0 Generalization Benchmark Results

Candidate: commit `6604fb4` (pre-release v0.30.0 tree; version carriers still `0.29.0` during the run)
Protocol: Amendment v1.1 (frozen prompts/seeds/instruments under
`scratch/v29-bench/` + `scratch/v30-bench/`; arm A = stock Hermes with plugin disabled,
arm B = `/swarm` + plugin installed from the candidate repo; Linux WSL Python scoring).

**Status: COMPLETE VALID PAIRS for all four archetypes; honest result — the plugin did NOT meet
the v0.30 wall-clock/token/tool targets in the generalization matrix, while blind rubric scores
were `>=` stock on all four archetypes (hidden acceptance parity or +1 check).**

## Matrix results (valid scored pairs)

| Archetype | Run | Arm | Outcome | Wall (s) | Tools | `hive_*` | Sessions (workers) | Hidden | Cache read | Input | Output |
|---|---|---|---|---|---:|---:|---:|---:|---|---:|---:|---:|
| 1 held-out `SPECPIPE-HO` | `v30-matrix-6` | A stock | done | 552.6 | 32 | 0 | 2 (0) | 92/92 | 928,768 | 52,468 | 64,436 |
| | | B plugin | done | 846.6 | 67 | 12 | 6 (4) | 92/92 | 2,694,016 | 455,804 | 154,488 |
| 2 `DOSSIER20-HO` | `v30-matrix-4` | A stock | done | 280.6 | 10 | 0 | 2 (0) | 88/90 | 369,152 | 37,982 | 29,107 |
| | | B plugin | done | 1539.8 | 516 | 118 | 15 (13) | 89/90 | 26,698,368 | 1,419,834 | 381,470 |
| 3 `FUZZYAPP` | `v30-matrix-4` | A stock | done | 188.2 | 14 | 0 | 2 (0) | 59/59 | 191,488 | 35,711 | 10,686 |
| | | B plugin | done | 1190.1 | 159 | 34 | 4 (2) | 59/59 | 8,381,824 | 301,501 | 139,024 |
| 4 `STATEOPT` | `v30-matrix-6` | A stock | done | 821.5 | 32 | 0 | 2 (0) | 91/91 | 1,259,136 | 110,126 | 60,639 |
| | | B plugin | done | 2819.4 | 248 | 58 | 7 (5) | 91/91 | 11,796,480 | 413,973 | 288,426 |

### Ratios (B / A)

| Archetype | Wall | Tools | Cache read | Input+Output | Hidden delta |
|---|---:|---:|---:|---:|---:|
| 1 `SPECPIPE-HO` | 1.53x | 2.09x | 2.90x | 5.22x | 0 |
| 2 `DOSSIER20-HO` | 5.49x | 51.60x | 72.32x | 26.85x | +1 (89 vs 88) |
| 3 `FUZZYAPP` | 6.32x | 11.36x | 43.77x | 9.49x | 0 |
| 4 `STATEOPT` | 3.43x | 7.75x | 9.37x | 4.11x | 0 |

All eight arms are `valid`, `done`, and `hidden accepted`; all four pairs passed instrument scoring.
Compared with the pre-registered thresholds (e.g. SPECPIPE-HO wall `<=1.35x`, tokens `<=1.50x`;
LedgerLoop target `<=1.15x` wall / `<=1.45x` tokens), **none of the speed/token thresholds are met**.
Arm B also recorded large `resumption_idle_gap_s` values (`0.0024 s` ar1h, `893.8 s` ar2,
`666.3 s` ar3, `1840.3 s` ar4) — the Python baton's idle gap metric is high when the harness
counts long model-thinking turns between seats as orchestrator idle, and remains bounded by wall.

## Stage 2 canary (context for the difference)

`FUZZYAPP` Arm B as a single lean canary on `2bd81ba` (frozen run 1): hidden `59/59`, 22 tools,
1 `hive_*`, 0 rejections, gap `0.0125 s`, cache `257,536`, wall `303.38 s` (300 s cap + 3.38 s
teardown). Eight exploratory canary attempts and the frozen run are logged in
[`IMPLEMENTATION-LOG.md`](IMPLEMENTATION-LOG.md); the gap between the canary (~300 s, 22 tools) and
the matrix FUZZYAPP run (1190 s, 159 tools) is the model choosing a larger multi-agent topology and
tool-churn path on the identical prompt — the central honest finding of this benchmark.

## Protocol deviations and harness fixes (operator log)

- `v30-matrix-1`: aborted on start (`not a git repo`) — the candidate tree had been staged with
  `git archive`; fixed by cloning `2bd81ba` into `/home/hermes/v30-src/hermes-swarm-native`.
- `v30-matrix-2`: exploratory run on `2bd81ba`; revealed Hermes's 420 s host tool-call timeout
  killing `hive_scope(launch, wait=True)` mid-baton and causing Primary to fall back to status
  polling. Fix committed in `6604fb4`: wait in bounded 300 s slices returning a resumable
  `status='timeout'` payload (`next: resume wait=True`). Matrix-2 also had an ar4 arm-b dispatch
  failure. Matrix-3 (ar4 retry) was killed when the wait-slice fix was applied.
- `v30-matrix-4` (on `6604fb4`, `--parallel-slots 2`, full order): produced the valid `ar2` and
  `ar3` pairs used above. `ar4` arm B failed dispatch verification (em-dash normalization in the
  prompt's first line broke the harness marker match); `ar1h` arm B reached done-equivalent state but
  the harness counted an empty placeholder subagent session (`child-session-*`, 0 messages,
  `model=test-model`) as active work and waited to the 3600 s cap. `ar1h` was rerun in matrix-6.
- Harness fixes (scratch `v30-bench/scripts/run_arm.py`, no plugin code): normalize em/en dashes in
  the dispatch marker, accept a normalized first-line match in any session, and ignore empty
  placeholder child sessions in `active_work`. `v30-matrix-6` then completed `ar1h` and `ar4`
  cleanly (both pairs `all_ok=1`).
- Protocol v1.1 pure prompt symmetry was preserved: Arm B received exactly `/swarm ` + the frozen
  task body; Arm A received the frozen body with no plugin installed (stock integrity checks passed
  on each pair); hidden scoring and judge probes ran under WSL Linux Python; pairs remained
  counterbalanced and serial within each slot.

## Blind rubric judging

Blinded X/Y packages were built from the deliverables of the runs above with a sealed random
mapping (`scratch/v30-bench/judge_v30/<arch>/{X,Y,TASK.md}`; key in
`scratch/v30-bench/judge_v30_key/key.json`). One independent blinded judge (fresh subagent, given
only the package directory, frozen task prompt, and rubric; not shown logs, metrics, or the key)
scores each dimension 1–5 and a weighted overall. Judge sheets are recorded in the run scratch and
summarized below (`n_judges = 1` per archetype; no inter-rater agreement; judges did not see logs,
metrics, or the key; the mapping was sealed until all sheets were locked).

| Archetype | X overall | Y overall | Mapping (sealed) | Unblinded A (stock) | Unblinded B (plugin) | B − A |
|---|---:|---:|---|---:|---:|---:|
| ar1h SPECPIPE-HO | 4.45 | 4.85 | X=A, Y=B | 4.45 | 4.85 | **+0.40** |
| ar2 DOSSIER20-HO | 5.00 | 5.00 | X=B, Y=A | 5.00 | 5.00 | 0.00 |
| ar3 FUZZYAPP | 4.75 | 4.40 | X=B, Y=A | 4.40 | 4.75 | **+0.35** |
| ar4 STATEOPT | 4.70 | 5.00 | X=A, Y=B | 4.70 | 5.00 | **+0.30** |

Judge-sheet highlights (full JSON: `scratch/v30-bench/judge_v30/<arch>/` transcripts; package
mapping `judge_v30_key/key.json`):

- **ar1h**: both packages near-reference; B (`Y`) was stricter on non-canonical decode input,
  emits byte-exact LF on all platforms, had broader tabulated edge-case coverage and a defensive
  flood guard; A (`X`) was fully atomic with fsync and no stray files. B scored 4.85 vs 4.45.
- **ar2**: both dossiers passed every citation/arithmetic/contradiction check and scored 5.00;
  B included an extra cumulative-spend contradiction and two extra recommendations, A was slightly
  more concise.
- **ar3**: B (`X`) shipped strict schema validation, advisory locking with real multi-process
  concurrency tests, ambiguity detection, deep README and 53 tests; A (`Y`) was tighter and more
  faithful on the duplicate-add notice wording with 8 tests and no locking. B scored 4.75 vs 4.40; both
  carried minor deductions (B had stray `.swarm/` harness residue and heavier machinery).
- **ar4**: both fixed all defect classes and passed perf gates; B (`Y`) additionally normalized
  corrupt snapshot/journal structures to `ValueError` subclasses and emitted JSON for argparse
  errors with 53 tests vs A's 41. B scored 5.00 vs 4.70.

Mechanical verdicts against the pre-registered thresholds: **hidden parity/superiority achieved
(ar2 +1, others equal); blind rubric parity/superiority achieved (3 wins, 1 tie); wall-clock and
token ceilings missed on every archetype.**

## What this means

The v0.30 changes did what they claimed on the engineering surface: hidden correctness is at parity
with stock Hermes and independent blind judges scored the plugin higher or equal on every archetype
(including an independent concurrency-aware ar3 and error-precedence-aware ar4). The speed premise
did not generalize: when the model chose wider multi-agent topologies, `hive_*` orchestration
overhead (12–118 calls), extra sessions (4–15), extra tool calls (67–516) and cache reads
(2.7M–26.7M) produced 1.5x–6.3x wall slowdown and 4x–27x input+output tokens. The lean canary path
(22 tools, 1 `hive_*`, ~5 min) is real but not the default outcome across archetypes. The next
architectural step is to make the lean topology the enforced default (topology selection in Primary
prompting is insufficient) rather than further prompt tuning.

## Defects and limits

- Single attempt per archetype; provider latency variance is large (single LLM responses measured
  78–275 s in canary diagnostics), but the tool/token/cache gaps are 2–70x and not explainable by
  latency noise alone.
- The matrix ran on a pre-release `6604fb4` tree with version carriers at `0.29.0`; the release
  bump to `0.30.0` does not change runtime behaviour from `6604fb4`.
- The v30 speed premise holds only for the lean Primary path (single launch wait=True, 1 builder
  + lean verifier). On three of four archetypes the model chose wider topologies with many
  `hive_*` calls and sessions, and on FUZZYAPP it also happened in the matrix. Fixing that
  topology-selection gap — not more prompt pressure — is the next architectural work item.
