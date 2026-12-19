# v0.29 Wave 29.6 Generalization Benchmark — Execution Report

**Prepared for:** product/engineering consultant review  
**Date:** 2026-12-19  
**Release surface:** post-release benchmark execution for `hermes-swarm 0.29.0` (R2 `7d71feb`)  
**Result status:** **PARTIAL VALID EVIDENCE — Wave 29.6 INCOMPLETE / NOT PASSED (not waived)**

---

## 1. One-screen answer

We actually executed the repaired benchmark harness rather than waiving Wave 29.6. Two full
paired runs completed validly — `FUZZYAPP` (A→B) and held-out `SPECPIPE-HO` (B→A) — with
hidden acceptance, telemetry, blind rubric scoring and preserved evidence. The remaining three
frozen instruments (`LedgerLoop-123`, `DOSSIER20-HO`, `STATEOPT`) were **time-stopped before
dispatch** after the operator called the strictly serial protocol too slow following two valid
pairs.

| | Pair 1 `FUZZYAPP` | Pair 2 `SPECPIPE-HO` (held-out) |
|---|---|---|
| Hidden acceptance A / B | 59/59 / **59/59** | 92/92 / **92/92** |
| Blind rubric A / B (1–5) | 4.30 / **4.40** | 4.54 / **4.68** |
| Wall A / B | 182.18 s / 1,129.62 s (**6.20×**) | 353.30 s / 2,079.64 s (**5.89×**) |
| Input+output tokens A / B | 55,268 / 338,349 (**6.12×**) | 152,913 / 581,728 (**3.80×**) |
| Sessions A / B | 2 / 4 | 2 / 5 |
| Worker sessions A / B | 0 / 2 | 0 / 3 |
| Natural `delegate_task` A / B | 0 / 0 | 0 / 0 |
| Protocol `hive_*` calls A / B | 0 / 47 | 0 / 26 |

**Bottom line:** `hermes-swarm 0.29.0` tied stock Hermes on every hidden check and scored a
small rubric edge on both completed pairs, but at **~6× wall time** and **3.8–6.1× tokens**.
It is not a productivity win on these well-specified tasks. It did sharply reduce session
fragmentation versus the v28 experiment (4–5 total sessions vs 15), but the remaining
coordination/verification loop still dominates cost. With only two of four archetypes covered,
H1–H4 remain unproven; Wave 29.6 stays incomplete and not passed. No new tag or release was
created and the published `v0.29.0` release is untouched.

---

## 2. What changed since the waived v29 record

The earlier Wave 29.6 attempts (2026-12-18/19) produced no valid pair because of harness and
protocol defects, some self-inflicted. The repair work was done before the valid runs, plus
two post-run scoring clarifications:

1. **Pure prompt symmetry (Amendment v1.1).** Arm A is stock normal Hermes (plugin not
   installed/disabled) receiving **exactly `PROMPT_BODY`**, with no artificial wrappers and no
   `>=3 delegate_task` floor; natural `0/1/2/N` delegation is valid. Arm B is
   `hermes-swarm 0.29.0` installed from the current `7d71feb` tree with `install --verify`
   asserting `version=0.29.0`, and receives **exactly `'/swarm ' + PROMPT_BODY`**, with no
   `delegate_task` mention. Validity: first owner turn reflects `/swarm`, ≥1 scope, ≥1
   spawned/dispatched worker, zero `delegate_task`; 2-seat runs allowed.
2. **Strict serial execution.** One arm at a time with a pair lock, unique throwaway WSL
   `HERMES_HOME` per arm, port/process gates, and per-pair checkpoints. This removed earlier
   parallel-lab collisions.
3. **Verifier prompt matching.** Hermes expands `/swarm` into a system-note + `Goal:` block
   plus plugin-generated `<workspace_facts>`, canonicalizes typographic dashes, and may
   collapse whitespace. The verifier now compares the byte-exact dispatched prompt file and
   the recovered `Goal:` body under deterministic normalization, and rejects wrappers.
   Pair 1 Arm B was rescored from invalid to valid with no model rerun; `RESCORE-NOTE.md`
   documents it.
4. **Linux-only scoring and judging.** Running the same Python projects with Windows-host
   Python changes stdout newlines to CRLF and falsely fails byte-exact checks. Pair 2 Arm A's
   hidden score moved from 85/92 (Windows host) to **92/92 in WSL Linux**, and the canonical
   held-out blind rubric was produced in Linux. The Windows-host exploratory judge sheet is
   preserved as non-canonical audit data.
5. **Offline harness self-test passed in 4.23 s** (mock Arm A/B fixtures, valid/invalid prompt
   cases, wrapper rejection, version gate, telemetry extraction, no crashes).
6. **Operational cleanups:** seed repo missing `.git` aborted one start before any model call
   and was rerun; a dry-run/preflight directory was moved aside; a launch without `hermes` on
   a non-login WSL PATH aborted early and was preserved as `...-launch-env-fail`.

All five instruments were intact and hash-verified before dispatch. No deliverable was
deleted before scoring; deliverables and JSON reports from both valid pairs remain preserved.

---

## 3. Execution ledger and why it stopped

| Run / attempt | Outcome |
|---|---|
| Early v1.0 parallel attempts `20261218T121500Z`–`150000Z` | No valid pair: prompt contamination, missing deliverables/arms, wrapper violations, timeout |
| Corrected v1.0 wrapper attempts `20261218T230500Z-ar1..ar4` | Stopped; hung arms, stale matcher failures, under-delegation under old floor; no pair reached judging |
| `20261219T054500Z-ar3` (Pair 1 `FUZZYAPP`, A→B) | **Valid pair.** A done 182.18 s; B done 1,129.62 s after verifier rescore; hidden 59/59 both; blind judged |
| `20261219T063500Z-ar1h` preflight | Aborted before model work; moved aside |
| `20261219T064500Z-ar1h-seed-missing-git` | Aborted before model work; seed repo initialized and rerun |
| `20261219T064500Z-ar1h` (Pair 2 `SPECPIPE-HO`, B→A) | **Valid pair.** A done 353.30 s; B done 2,079.64 s; hidden 92/92 both after Linux rescore; Linux blind judged |
| `LedgerLoop-123`, `DOSSIER20-HO`, `STATEOPT` | **Not dispatched — time-stopped.** Instruments validated and retained for a future run |

**Time-stop reason:** after two completed valid pairs, the operator explicitly objected that
strict serial execution was too slow; continuing would require another 1–2+ hours. The stop is
recorded as a protocol/process deviation, **not** a waiver and **not** an instrument failure.
No results are claimed for the unrun instruments.

---

## 4. Pair 1 — `FUZZYAPP` (archetype 3, ambiguous product, A→B)

**Task shape:** a single one-paragraph request to build a small shelf/book manager CLI;
hidden acceptance has 59 checks across add/cli/docs/errors/hygiene/list/persistence/rating/
remove/search/state/stats.

| Arm | Wall | In / Out / Reasoning / Cache read | Sessions / workers | Protocol calls | Hidden | Rubric |
|---|---|---|---|---|---|---|
| A stock Hermes | 182.18 s | 38,389 / 16,879 / 7,666 / 141,824 | 2 / 0 | 0 | **59/59** | 4.30 |
| B swarm 0.29.0 | 1,129.62 s | 251,569 / 86,780 / 23,254 / 6,661,632 | 4 / 2 | 47 (`hive_post` 17, `hive_scope` 11, `hive_submit` 11, `hive_inbox` 6, `hive_memory` 2) | **59/59** | 4.40 |

- Ratios: wall **6.20×**, in+out **6.12×**, cache read **46.97×**.
- Both arms had **0 natural `delegate_task`** calls; Arm B's 2 worker sessions satisfied the
  v1.1 validity rule without any explicit `hive_spawn` call.
- Hidden group scores were perfect in every group for both arms (59/59 each).
- Raw telemetry anomaly recorded, not used: Arm B `resumption_idle_gap_s = 1189.72` exceeds
  its 1,129.62 s wall clock because of span/session accounting; preserved as-is.

**Blind judge (one judge, anonymized X/Y, n=1; X=Arm B, Y=Arm A):**
- Arm A **4.30**: all commands and hidden behaviors worked; concise code; but only **7 test
  methods**, missing edge cases; reproduced an **uncaught traceback on a non-UTF-8 data file**;
  duplicate add returns informative stdout/exit 0 and multi-word search uses OR (matching the
  loose prompt wording); read-only commands do not rewrite data.
- Arm B **4.40**: **49 tests**; clean error handling for corrupt JSON, wrong shape, invalid
  UTF-8/empty file, directory paths, atomic temp+fsync+replace save, aligned table output,
  ambiguity detection. Mismatches: duplicate add exits 1 with stderr, multi-word search uses
  AND, read-only commands rewrite/create `shelf.json`, empty data file is an error.
- Verdict: X (Arm B) slightly better; stronger verification and robustness outweigh A's
  semantic edge. Pre-registered class: **Parity** (acceptance equal; rubric +0.10; 4 sessions
  < 15); efficiency far outside targets.

---

## 5. Pair 2 — `SPECPIPE-HO` (archetype 1 held-out frozen CLI/protocol spec, B→A)

**Task shape:** a frozen, detailed `SPECPIPE v1.0` CLI/framing/record spec with hidden
acceptance of 92 checks across cli/decode/docs/encode/frame/pack/unframe/verify.

| Arm | Wall | In / Out / Reasoning / Cache read | Sessions / workers | Protocol calls | Hidden | Rubric |
|---|---|---|---|---|---|---|
| A stock Hermes | 353.30 s | 103,377 / 49,536 / 28,917 / 567,296 | 2 / 0 | 0 | **92/92** | 4.54 |
| B swarm 0.29.0 | 2,079.64 s | 403,233 / 178,495 / 80,754 / 6,917,120 | 5 / 3 | 26 (`hive_scope` 7, `hive_inbox` 5, `hive_submit` 5, `hive_memory` 4, `hive_post` 3, `hive_spawn` 2) | **92/92** | 4.68 |

- Ratios: wall **5.89×**, in+out **3.80×**, cache read **12.19×**.
- Hidden scoring: the first run used Windows-host Python and reported Arm A 85/92, with all 7
  failures being stdout CRLF vs LF assertions; the same preserved deliverable and frozen suite
  re-run in Linux WSL Python scored **92/92**. Both reports are preserved; Linux is canonical.
- All hidden groups were perfect for both arms (cli 12, decode 15, docs 3, encode 16, frame
  12, pack 8, unframe 18, verify 8).
- Forensics (Arm B, raw): `orchestration_overhead_ratio=0.368`,
  `orchestrator_seat_tokens=2,004,865`, `protocol_turn_tokens=827,941`,
  `protocol_rejections_count=5`, `resumption_idle_gap_s=510.05`. Forensic scope totals
  (382,571 in/181,489 out) differ slightly from session-summed top-level tokens
  (403,233/178,495); both are retained and top-level tokens are used for ratios.

**Blind judge — canonical Linux WSL run (one judge, anonymized X/Y; X=Arm A, Y=Arm B):**
- Arm A **4.54**: spec adherence 5.0; complete standalone implementation in one 762-line
  `cli.py`; 45-test Linux suite green; every frozen vector byte-exact; 210-case independent
  probe found only 4 differences on obscure 4,097-line precedence inputs where A's literal
  sequential reading returns `E_RECORD`; atomic output; catch-all error handler. Losses:
  monolithic structure, thinner README, less granular tests; catch-all may mislabel unforeseen
  internal errors as `E_IO`.
- Arm B **4.68**: modular `errors.py`/`framing.py`/`records.py`/`cli.py`; 128-test Linux
  suite green; matches frozen vectors, 206/210 cross-probe cases, 180 junk-input fuzz trials
  with no invariant violations, randomized roundtrips exact, stronger destination validation
  and documentation. Narrow real defect: it pre-checks >4,096 lines before per-line validation
  and can return `E_LIMIT` where sequential reading returns `E_RECORD`; `main()` catches only
  `SpecError`, so an unforeseen internal exception could traceback (none reached in fuzzing).
- Exploratory Windows-host judge sheet (4.50 vs 4.825) was **superseded/non-canonical**
  because it penalized Arm A's Windows-only CRLF stdout; retained at
  `judge/P2/scores-windows-host-exploratory.json`.

Pre-registered reading: held-out component has B acceptance ≥ A and rubric ≥ A → no held-out
regression; full archetype-1 classification cannot be issued because the paired visible task
(`LedgerLoop-123`) was not run.

---

## 6. What these numbers mean

1. **No functional differentiation on well-specified tasks.** Stock Hermes already achieved
   59/59 and 92/92; the swarm matched it. There is no evidence here that the swarm improves
   correctness or acceptance.
2. **Quality edge is small and non-decisive.** +0.10 and +0.14 rubric points from one blind
   judge per pair, with concrete pluses (tests, modularity, robustness) and concrete minuses
   (task-edge behavior, monolithic vs modular). n=1 judge, n=2 pairs: no significance claim.
3. **Over-governance is still the dominant cost.** Wall 5.89–6.20×, tokens 3.80–6.12×,
   cache-read 12–47×. The v29 scope work cut session count to 4–5 (vs v28's 15), so
   fragmentation is no longer the main story; protocol/verification loops and extra model
   turns are.
4. **Arm A's natural behavior matters.** With the old artificial delegation floor removed,
   stock Hermes solved both tasks itself in 2 sessions / 0 `delegate_task`. Any comparison that
   forces normal Hermes to delegate would be asymmetric and is invalid.
5. **Release conclusion unchanged.** `v0.29.0` remains published with Wave 29.6 recorded
   incomplete/not passed. This evidence narrows the gap but does not convert it into a pass.

---

## 7. Residual defects and process risks

- **Sample:** four archetypes required; only two paired runs executed. Time-stop bias and
  untested ambiguity/wide/long-horizon archetypes mean no generalization claim.
- **Serial clock:** one pair alone ran ~52 minutes (run runner duration) for Pair 2; strict
  serial protocol makes full coverage hours long. This was the direct reason execution ended
  after two pairs.
- **Single judge per pair:** no inter-rater agreement or compensation for judge variance.
- **Platform sensitivity:** hidden suites and judge test runs require Linux Python for
  byte-exact newline behavior; this is documented but an easy trap for future runners.
- **Telemetry accounting quirks:** `resumption_idle_gap_s` can exceed wall for Pair 1 B;
  forensic totals differ slightly from session-summed token totals. Raw values are preserved;
  claims use top-level session tokens.
- **Deliverable edge behavior:** future rubric should clarify duplicate-add exit semantics,
  multi-word search OR/AND, empty-file handling, and read-only data-file stability; judge
  findings show both arms made reasonable but divergent choices.
- **Build hygiene:** no new tag/release was created; `master` remains at `7d71feb` plus
  doc-only post-release changes.

---

## 8. Evidence index

- Detailed results and ledger: `docs/v29/GENERALIZATION-BENCHMARK-RESULTS.md`
- Pre-registered protocol + Amendment v1.1 + §14.1: `docs/v29/GENERALIZATION-BENCHMARK-PROTOCOL.md`
- Earlier release context: `docs/consultation/10-v29-full-report.md`, `docs/v29/COMPLETION-REPORT.md`
- Pair 1 evidence: `scratch/v29-bench/runs/20261219T054500Z-ar3/ar3/` (`pair-summary.json`,
  `arm-a-a1/`, `arm-b-a1/`, `arm-b-a1/RESCORE-NOTE.md`)
- Pair 2 evidence: `scratch/v29-bench/runs/20261219T064500Z-ar1h/ar1/` (`pair-summary.json`,
  both arms; Arm A `hidden-report.json` canonical Linux + preserved Windows CRLF report)
- Judge sheets: `scratch/v29-bench/judge/P1/scores.json`,
  `scratch/v29-bench/judge/P2/scores.json` (Linux canonical), plus
  `scores-windows-host-exploratory.json` (audit only)
- Harness and self-test: `scratch/v29-bench/scripts/`, `scratch/v29-bench/selftest/`
- Candidate tree used for Arm B: WSL `/home/hermes/v29-src/hermes-swarm-native-7d71feb`
  (`0.29.0`)

---

## 9. Recommended next step

Do not re-grade `v0.29.0` on this partial evidence. When there is appetite for another serial
block, run only the remaining instruments in the order that answers the biggest open question
first: `STATEOPT` (long-horizon utility), then `DOSSIER20-HO` (wide parallel crunch), then
`LedgerLoop-123` (complete archetype 1). Fix only harness mechanics if needed; keep prompts
and instruments frozen. Otherwise, record this as **2/4 completed, 2/4 time-stopped, Wave
29.6 not passed**, and consider reducing default swarm topology or gating it behind an
explicit opt-in for well-specified tasks until coordination overhead drops.
