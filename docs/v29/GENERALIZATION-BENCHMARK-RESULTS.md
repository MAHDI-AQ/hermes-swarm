# v0.29 Anti-Overfitting 4-Archetype Generalization Benchmark — Results

**Status / verdict: INCONCLUSIVE — NOT PASSED. No valid paired evidence exists.**
This is the post-run record for the pre-registered protocol in
[`GENERALIZATION-BENCHMARK-PROTOCOL.md`](GENERALIZATION-BENCHMARK-PROTOCOL.md). The five
instruments were frozen and validated before dispatch; benchmark attempts were executed on
2026-12-18 and the corrected reruns were stopped on 2026-12-19. None produced a valid complete
Arm A / Arm B pair, no judge was engaged, and no hidden-suite or rubric scores were produced.
**No result here confirms hypotheses H1–H4.** The Wave 29.6 benchmark is **WAIVED (not passed)**
in the v0.29.0 release sign-off; the release ships `0.29.0` with that disclosed gap.

**Protocol:** [`GENERALIZATION-BENCHMARK-PROTOCOL.md`](GENERALIZATION-BENCHMARK-PROTOCOL.md)
(pre-registered at `dab682c`, merged `e0b8a36`; base `0965588`).
**Harness / instruments / raw evidence:** scratch tree outside the repository,
`v29-bench/scripts/`, `v29-bench/archetype1/`, `v29-bench/archetype1-heldout/`,
`v29-bench/archetype2/`, `v29-bench/archetype3/`, `v29-bench/archetype4/` and
`v29-bench/runs/<run-id>/<archetype>/`. Paths are recorded sanitized; no credentials or
operator paths are reproduced here.
**Release:** `0.29.0` — see [`COMPLETION-REPORT.md`](COMPLETION-REPORT.md) and [`README.md`](README.md).

---

## 1. Instrument validation (completed before any arm dispatch)

Every hidden acceptance suite scored **100% twice on its reference implementation** and rejected
broken stubs/mutants before either arm was dispatched. Hashes for the frozen prompts, specs,
seeds, suites and references are recorded in the protocol Appendix A and in the scratch
`VALIDATION.md` and manifest files beside each instrument.

| Instrument | Archetype | Checks | Reference validation | Negative control(s) | Validation record |
|---|---|---:|---|---|---|
| `LedgerLoop-123` | 1 — Cohesive well-specified build | 123 | **123/123** twice (`pass_rate 1.0`, accepted) | Broken always-success stub **2/123**; v28 base suite manifest retained for provenance | scratch `v29-bench/archetype1/VALIDATION.md` |
| `SPECPIPE-HO` | 1 — held-out cohesive spec | 92 | **92/92** twice | Broken stub **1/92** | scratch `v29-bench/archetype1-heldout/VALIDATION.md` |
| `DOSSIER20-HO` | 2 — wide independent parallel crunch (held-out) | 90 | **90/90** twice | Stub **5/90**; mutant **84/90** — both rejected | scratch `v29-bench/archetype2/VALIDATION.md` |
| `FUZZYAPP` | 3 — ambiguous one-paragraph product build | 59 | **59/59** twice | Stub **6/59**; mutant **52/59** — both rejected | scratch `v29-bench/archetype3/VALIDATION.md` |
| `STATEOPT` | 4 — long-horizon stateful multi-bug + optimization | 91 | **91/91** twice | Seed/baseline **39/91**; partial mutant **78/91**; stub **7/91** — all rejected | scratch `v29-bench/archetype4/VALIDATION.md` |

Validation establishes that the instruments can discriminate reference from broken work; it does
**not** establish anything about Hermes Swarm versus normal `delegate_task`. The protocol's
harness deviation note (usage-limit/timeout allowances and the corrected-rerun plan) was recorded
before any scored result existed.

---

## 2. Attempt outcomes (all runs, including stopped corrected reruns)

Execution: isolated WSL2 `hermes-lab`, throwaway `HERMES_HOME` per arm, host-configured model
route copied at runtime, counterbalanced pair order per protocol (`ar1 A→B`, `ar2 B→A`,
`ar3 A→B`, `ar4 B→A`). Early runs ran pairs in parallel; the corrected runs (`20261218T230500Z-*`)
used a neutral task body plus an arm-specific wrapper. **No pair reached the blind-judging stage.**

### 2.1 Early runs (parallel labs; prompt-contaminated Arm B wrapper)

| Run | Arch. | Order | Arm A | Arm B | Pair outcome / validity reason |
|---|---|---|---|---|---|
| `20261218T121500Z` | ar1 | A→B | no result collected | no result collected | Aborted early during lab/port setup; deliverable trees missing; pair summary has both arms `null` |
| `20261218T122000Z` | ar1 | A→B | `done`, `valid`; wall `1669.34 s`; 5 sessions; 3 `delegate_task`; 0 `hive_*`; tokens in/out `309,747 / 203,086` | `done`, `invalid`; wall `2826.11 s`; 6 sessions; **6 `delegate_task`**; 4 `hive_*`; tokens in/out `302,441 / 370,962` | **No valid pair.** Arm B received the old `MUST use delegate_task` clause (prompt contamination) and violated the cross-route ban; validity reasons: first user message does not start with `/swarm `, `hive_spawn < 2`, `delegate_task` nonzero, operator prompt matches != 1 |
| `20261218T123500Z` | ar2 | B→A | no result collected | no result collected | Aborted before arms completed; pair summary both `null`; deliverable/lab-port issue |
| `20261218T123500Z` | ar3 | A→B | no result collected | `done`, `invalid`; wall `542.27 s`; 4 sessions; 0 `delegate_task`; 13 `hive_*`; tokens in/out `136,967 / 47,327` | **No valid pair.** Contaminated/wrapped Arm B prompt: first user message does not start with `/swarm `, `hive_spawn < 2`, operator prompt matches != 1 |
| `20261218T123500Z` | ar4 | B→A | no result collected | no result collected | Aborted before arms completed; pair summary both `null` |
| `20261218T124500Z-ar2` | ar2 | B→A | `done`, `invalid`; wall `252.29 s`; 2 sessions; 0 `delegate_task`; tokens in/out `55,230 / 25,492` | `timeout`, `invalid`; wall `3608.26 s` (cap 3600); 6 sessions; 0 `delegate_task`; 44 `hive_*`; tokens in/out `338,521 / 109,537` | **No valid pair.** Arm A below the pre-registered floor (`fewer than 3 delegate_task calls`, `fewer than 3 distinct child sessions`); Arm B timed out and failed wrapper/bus validity checks; environment/lab concurrency issues |
| `20261218T124500Z-ar3` | ar3 | A→B | `done`, `invalid`; wall `242.49 s`; 2 sessions; 0 `delegate_task`; tokens in/out `41,332 / 15,783` | `environment_failure`, `invalid`; wall `246.23 s`; 3 sessions; 1 `hive_*`; tokens in/out `51,940 / 6,185` | **No valid pair.** Arm A used no subagents (floor unmet); Arm B gateway/environment failure and wrapper validity failures |
| `20261218T124500Z-ar4` | ar4 | B→A | `done`, `invalid`; wall `423.09 s`; 2 sessions; 0 `delegate_task`; tokens in/out `101,969 / 51,768` | no result collected | **No valid pair.** Arm A below delegation floor; Arm B did not complete/collect |
| `20261218T150000Z` | ar1 | A→B | no result collected | no result collected | Aborted early during setup; pair summary both `null` |

### 2.2 Corrected rerun (neutral task body + arm-specific wrapper) — stopped

Corrected runs were launched as `20261218T230500Z-ar1` … `-ar4`. After partial/failed outcomes were
observed and no valid pair was reachable without cherry-picking or re-running, the active arms
were stopped and their lab roots were removed. Stopped arms left no pair summary and no scored
result.

| Run | Arch. | Order | Arm A | Arm B | Outcome / invalidity reason |
|---|---|---|---|---|---|
| `20261218T230500Z-ar1` | ar1 | A→B | started; active when stopped | not completed | **No pair.** Arm A stopped mid-run; no deliverable/validity result; lab root removed |
| `20261218T230500Z-ar2` | ar2 | B→A | not started | started; active when stopped | **No pair.** Arm B stopped mid-run; no deliverable/validity result; lab root removed |
| `20261218T230500Z-ar3` | ar3 | A→B | `done`, `invalid`; wall `512.5 s`; 6 sessions; **2 `delegate_task`**; 0 `hive_*`; tokens in/out `194,579 / 72,886` | started 23:23:20Z; stopped | **No pair — incomplete.** Arm A finished but is below the pre-registered delegation floor (`fewer than 3 delegate_task calls`) and flagged `operator prompt matches != 1`; Arm B stopped before completion; lab root removed |
| `20261218T230500Z-ar4` | ar4 | B→A | `done`, `invalid`; wall `1002.97 s`; 5 sessions; **3 `delegate_task`**; 0 `hive_*`; tokens in/out `319,983 / 122,316` | started; stopped | **No pair — incomplete.** Arm A met the delegation/session counts but was flagged `operator prompt matches != 1` (validator recorded 0 matches although the dispatched prompt was present in `state.db`; see §3.4). Arm B stopped before completion; lab root removed |

**No run was re-scored as valid after the fact.** Partial arms are listed for transparency only;
none is treated as a win, loss, parity or candidate result. Hidden acceptance suites were not
scored against partial deliverables and no blind judge was engaged. There is therefore no valid
`n`, no ratio table, no rubric table and no win/parity/loss classification.

---

## 3. Harness and validator bugs documented

1. **Prompt contamination in early runs.** The Arm B dispatch in early runs used an operator
   wrapper that still carried the old `MUST use delegate_task` clause intended for normal Hermes.
   In `20261218T122000Z` Arm B made **6 `delegate_task` calls**, violating the pre-registered
   cross-route ban, and its first user message did not start with `/swarm `; several early Arm B
   arms failed the same wrapper/operator-prompt checks. Those runs cannot be scored.
2. **Parallel lab / port conflicts.** Pairs were launched concurrently in one WSL2 distro. Runs
   collided on lab roots, host gateways/ports and deliverable-tree creation, producing aborted
   pairs, missing deliverables (`deliverable tree missing`), a 3608 s timeout and an
   `environment_failure`. The corrected rerun tried to serialize the work but did not finish.
3. **Arm A wrapper contradicts a neutral prompt.** `run_arm.py` appends an explicit
   `[Harness condition for Arm A …] You MUST use the host delegate_task tool …` block to the
   Arm A prompt so the normal Hermes route can satisfy the pre-registered `>= 3 delegate_task`
   floor. That makes the dispatched prompts asymmetric, and when the wrapper was applied to the
   wrong arm it became the contamination above. In the corrected runs Arm A still received the
   appended condition; the task body itself was neutral, but the full prompt was not byte-identical
   across arms.
4. **Operator-prompt match validator bug.** In the corrected ar3 and ar4 Arm A evidence,
   `verify_transcripts.py` reported `operator prompt matches != 1`. The stored
   `orchestration-evidence.json` validity detail recorded
   `owner_operator_prompt_matches: 0`, while the sanitized `state.db` owner user message contained
   the full dispatched prompt (frozen body plus the Arm A harness condition) and matched under the
   current matcher when checked post-hoc. The mismatch is a harness/validator bug (prompt-file vs
   dispatched-prompt comparison and/or a stale validator invocation), not evidence about arm
   behaviour. It was documented and **not** patched into a retroactive pass.
5. **Delegation-floor strictness.** Several completed Arm A runs made 0 (and corrected ar3 made 2)
   `delegate_task` calls. The pre-registered floor of `>= 3` calls and `>= 3` distinct child
   sessions therefore invalidated them even when the owner had produced a deliverable. This is the
   protocol working as written — the result is a validity-floor failure, not a quality signal.
6. **Candidate version-carrier mismatch in lab manifests.** Labs were installed from the
   pre-release base `e0b8a36`, whose version carriers still read `0.28.0`; the `0.29.0` lockstep
   landed only in the release-prep commit `17d2173`. Manifests consequently record
   `plugin_version: 0.28.0` even though the tree contained Waves 29.0–29.5. This is a further
   deviation from a clean `v0.29.0` candidate run and is disclosed rather than hidden.

---

## 4. Verdict, limits and what is not claimed

- **Verdict:** `INCONCLUSIVE / NOT PASSED` — **no valid paired evidence**. The pre-registered
  hypotheses **H1–H4 are not confirmed**; no claim is made that Hermes Swarm beats, matches or
  loses to normal `delegate_task` on any archetype, held-out task, cost, latency, session-count or
  rubric dimension.
- **What is established:** all five instruments are frozen, hash-recorded and reference-validated
  (`123/123`, `92/92`, `90/90`, `59/59`, `91/91` twice) with negative controls rejected; the
  protocol, harness scripts, per-arm manifests and sanitized partial evidence exist in scratch for
  audit; the attempts and failures are recorded here without cherry-picking.
- **What is not established:** a valid pair for any archetype; any hidden-suite score on a
  non-reference arm; any blind rubric score (no judge engaged); any token/latency overhead ratio;
  generalization across the four archetypes; any Wave 29.6 exit-gate target.
- **Limits:** the run did not complete a corrected pair, so the fixes for the harness/validator
  bugs are untested end-to-end; partial Arm A deliverables were not scored or judged; the lab
  evidence lives in scratch and is not committed (no personal paths or credentials are reproduced
  here); no benchmark reruns were performed after the stop; the release proceeds with this gap
  explicitly waived and disclosed.
- **Release truth:** `0.29.0` is released with Waves 29.0–29.5 shipped and verified, the benchmark
  Wave 29.6 **waived (not passed)**, and no benchmark-result claim in the CHANGELOG, README,
  completion report or catalog entry.
