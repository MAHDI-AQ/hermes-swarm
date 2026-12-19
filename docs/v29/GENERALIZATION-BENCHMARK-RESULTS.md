# v0.29 Anti-Overfitting 4-Archetype Generalization Benchmark — Results (v1.1 execution)

**Status: PARTIAL VALID EVIDENCE — 2 paired runs completed (Archetype 3 complete; Archetype 1 held-out component only), remaining instruments time-stopped — Wave 29.6 INCOMPLETE / NOT PASSED (not waived).**
**Snapshot date:** 2026-12-19. **Scope:** post-release benchmark execution for `v0.29.0` (`7d71feb` R2; no new tags or releases were created for this run).

This is the post-run record for the pre-registered protocol in
[`GENERALIZATION-BENCHMARK-PROTOCOL.md`](GENERALIZATION-BENCHMARK-PROTOCOL.md), including
**Protocol Amendment v1.1** (§14, pure real-user prompt symmetry) and the **post-run §14.1**
scoring clarifications. The earlier waived record (`WAIVED / no valid pair`) is superseded as
historical status only: the corrected harness has now produced **two valid, hidden-scored,
blind-judged pairs**. The benchmark is **still not a pass**: only two paired runs completed
before an operator time-stop, so H1–H4 across all four archetypes are **not established**.
`v0.29.0` remains published as-is with Wave 29.6 recorded incomplete / not passed.

---

## 0. Executive summary

| Measure | Pair 1 — `FUZZYAPP` (archetype 3, ambiguous product) | Pair 2 — `SPECPIPE-HO` (archetype 1 held-out CLI/spec) |
|---|---|---|
| Run ID / order | `20261219T054500Z-ar3` / **A→B** | `20261219T064500Z-ar1h` / **B→A** |
| Validity | **A valid; B valid** (B rescored after verifier command-expansion fix) | **A valid; B valid** (hidden + rubric rescored in WSL Linux) |
| Hidden acceptance | **A 59/59; B 59/59** | **A 92/92; B 92/92** |
| Blind rubric (1 judge each, 1–5) | **A 4.30; B 4.40** (+0.10 B) | **A 4.54; B 4.68** (+0.14 B) |
| Wall clock | A **182.18 s**; B **1,129.62 s** → **B/A 6.20×** | A **353.30 s**; B **2,079.64 s** → **B/A 5.89×** |
| Input + output tokens | A **55,268**; B **338,349** → **B/A 6.12×** | A **152,913**; B **581,728** → **B/A 3.80×** |
| Sessions / worker sessions | A 2 / 0; B 4 / 2 | A 2 / 0; B 5 / 3 |
| Natural `delegate_task` | A **0**; B **0** | A **0**; B **0** |
| Protocol (`hive_*`) calls | A 0; B **47** | A 0; B **26** |
| Verdict under §10 | **Parity** (acceptance equal; rubric +0.10; B sessions 4 < 15; efficiency outside targets) | **Held-out component parity on acceptance, +0.14 B rubric; efficiency outside targets**. Full archetype-1 verdict unavailable (visible `LedgerLoop-123` not run) |

**Plain-English reading.** In both completed pairs, `hermes-swarm 0.29.0` matched stock Hermes
on every hidden acceptance check and scored slightly higher on the single blind rubric judge.
It did **not** show a speed or token advantage: it took **~6× longer** and used **3.8–6.1× more
input+output tokens**, with **4–5 total sessions and 2–3 worker sessions** (far below the old
v28 15-session fragmentation, but still substantially more work than normal Hermes' 2-session),
and **47 / 26 protocol calls**. The narrowed topology did not eliminate over-governance on these
well-specified tasks; the benchmark therefore gives **no efficiency win** and only a narrow
quality edge at high cost. Generalization across all four archetypes remains **unproven**.

---

## 1. Safety, scope and isolation

- **No new git tags and no GitHub Releases** were cut for this execution. The published
  `v0.29.0` tag/release at `7d71feb` was not modified.
- All arms ran inside isolated throwaway `HERMES_HOME` directories under WSL2 distro
  **`hermes-lab`**, with only host-configured model-route config/credentials copied at runtime
  (`chmod 600`). The primary Windows `$HERMES_HOME` was never used for a live arm or mutated.
- **No deliverable was deleted before hidden scoring.** Arm deliverables were collected to
  scratch `runs/<run-id>/.../deliverable/`, hidden-scored, and preserved; both pairs' evidence
  and JSON telemetry remain in scratch for audit. Deliverables were preserved on timeout/stop.
- **No waiver:** the pre-existing `v0.29.0` conclusion remains "Wave 29.6 incomplete / not
  passed" even though two valid pairs now exist; this run does not pretend 2/4 pairs is a pass.
- This document records only measured values from preserved manifests, hidden reports and
  sealed judge sheets. No personal paths, provider/model IDs, credentials or capability values
  are committed here.

---

## 2. Instruments and preconditions

All five frozen instruments were intact and hash-verified before dispatch (no restoration was
needed):

| Instrument | Checks | Reference validation | Negative controls | Status |
|---|---|---|---|---|
| `LedgerLoop-123` | 123 | **123/123 twice** | stub 2/123 | intact, frozen (not dispatched — time-stop) |
| `SPECPIPE-HO` | 92 | **92/92 twice** | stub 1/92 | intact; executed Pair 2 |
| `DOSSIER20-HO` | 90 | **90/90 twice** | stub 5/90; mutant 84/90 | intact (not dispatched — time-stop) |
| `FUZZYAPP` | 59 | **59/59 twice** | stub 6/59; mutant 52/90→52/59 | intact; executed Pair 1 |
| `STATEOPT` | 91 | **91/91 twice** | seed 39/91; partial mutant 78/91; stub 7/91 | intact (not dispatched — time-stop) |

- Spec/fixture hashes and manifests are unchanged from Appendix A of the protocol (e.g.
  `SPECPIPE-SPEC.md` sha256 `a5659e6a6ecaa0b25fe5db1e6cb5fa96511160a40ec257540ec26097a176f940`).
- Candidate repo for Arm B refreshed to WSL path
  `/home/hermes/v29-src/hermes-swarm-native-7d71feb` at commit
  `7d71febf98b3f04ffcd5b66f0cfd6be8a16e0ed9`; `packages/plugin/plugin.yaml` version `0.29.0`.
  Arm B installs verified `install.py --verify` reports `version=0.29.0` in both completed
  pairs; Arm A had no plugin installed/disabled.
- Offline harness self-test passed in **4.23 s** across mock Arm A/B fixtures (valid/invalid
  prompt patterns, wrapper rejection, version gate, telemetry extraction, no-crash).

---

## 3. Protocol Amendment v1.1 — pure real-user prompt symmetry

Recorded in the protocol before any v1.1 live arm:

- **Arm A — stock normal Hermes:** plugin NOT installed/disabled; prompt is **exactly
  `PROMPT_BODY`** with zero appended wrapper and zero forced delegation. Natural
  `delegate_task` counts `0/1/2/N` are all valid and recorded as telemetry (both completed
  Arm A runs naturally used **0** calls).
- **Arm B — `hermes-swarm 0.29.0`:** installed from the current `7d71feb` tree with
  `--verify` asserting `version=0.29.0`; prompt is **literally `'/swarm ' + PROMPT_BODY`**,
  no wrapper, no `delegate_task` mention. Valid iff first owner message reflects the `/swarm`
  dispatch, ≥1 scope, ≥1 spawned/dispatched worker (`hive_spawn >= 1` OR ≥1 worker session),
  and zero `delegate_task` calls. A legitimate 2-seat `needs_coordinator=False` run is allowed
  (no arbitrary ≥2-spawn floor).
- **Post-run §14.1 clarifications** (details in protocol):
  - Hermes expands `/swarm ` into `[System note: /swarm armed — Primary cognitive dispatch]\nGoal:\n<body>`
    plus plugin-generated `<workspace_facts>`; it canonicalizes typographic dashes and may
    collapse whitespace. The byte-exact dispatched prompt is preserved in
    `prompt-dispatched.txt`; verifier matches that and compares the recovered `Goal:` body to
    `PROMPT_BODY` under deterministic normalization. Pair 1 Arm B was rescored from invalid to
    valid without a model rerun (note at `.../arm-b-a1/RESCORE-NOTE.md`).
  - Hidden suites and blind judging must execute with **WSL Linux Python**. Windows-host
    Python converts stdout to CRLF and falsely fails byte-exact newline assertions; Pair 2
    Arm A moved from an initial Windows-run 85/92 to **92/92 in WSL Linux**, and the canonical
    held-out rubric sheet is the Linux blind-judge result.

---

## 4. Harness / protocol defects found and fixed (pre-run and post-run)

| # | Defect in earlier attempts | Fix applied |
|---|---|---|
| 1 | Prompt contamination: early Arm B dispatch still carried `MUST use delegate_task`; wrappers broke neutrality | Removed wrappers entirely; prompts byte-exact `PROMPT_BODY` (A) / `'/swarm '+PROMPT_BODY` (B); selftest rejects wrapped prompts |
| 2 | Parallel lab/port collisions (`Terminated rc=143`, lab-root exists, env failures, missing arm) | `run_pair.sh` serial lock; one arm at a time; unique lab roots; port/process gate before next arm |
| 3 | Artificial Arm A `[Harness condition]` and ≥3 `delegate_task` floor | Removed entirely; natural 0/1/2/N delegation valid; counts recorded |
| 4 | Prompt matcher false failures (stored `/swarm` expansion, whitespace/punctuation, stale match) | Arm-aware verifier checks dispatched prompt file + recovered `Goal:` normalized body; rejects wrappers; self-test covers mock A/B fixtures; Pair 1 B and Pair 2 rescored from preserved evidence |
| 5 | Early killing / deliverable deletion risk and shared lab cleanup races | Strict serial runner; mechanical completion/cap; deliverable copied/preserved before score; never `rm -rf` pre-score |
| 6 | Version-carrier mismatch: candidate base `e0b8a36` reported `0.28.0`, not `0.29.0` | Refreshed candidate to released `7d71feb`; Arm B install gate asserts `install.py --verify` version == `0.29.0` (fails otherwise) |
| + | Post-run: Windows Python CRLF falsely failed hidden suite and biased exploratory judge | Canonical scoring/judging re-run in WSL Linux; Windows exploratory report preserved for audit |

Additional pre-dispatch failures (no model results counted): an early v1.1 launch could not find
`hermes` on a non-login WSL PATH and was preserved as `20261219T054500Z-ar3-launch-env-fail`;
a dry-run/preflight command was parsed into an empty run directory and moved aside; Pair 2's
first start aborted because the seed repo lacked `.git` before any model call, then was
git-initialized and rerun (old directory preserved as `...-seed-missing-git`).

---

## 5. Execution ledger (all attempts)

### 5.1 Superseded v1.0 attempts (no valid pair; retained for transparency)

- Parallel runs `20261218T121500Z`, `122000Z`, `123500Z` (ar1/ar2/ar3/ar4), `124500Z`,
  `150000Z`: aborted, missing deliverables, wrapper/prompt contamination, Arm A zero
  delegation under the old ≥3 floor, one 3608 s timeout, one `environment_failure`.
- Corrected-wrapper runs `20261218T230500Z-ar1..ar4`: stopped; ar1 Arm A and ar2/ar3 Arm B
  hung with open scopes; ar3 Arm A invalid (2 `delegate_task` under old floor); ar4 Arm A
  invalid (`operator prompt matches != 1` from stale matcher) and ar4 Arm B missing. No pair
  reached judging. Old lab roots from these killed attempts were not used as evidence.

### 5.2 v1.1 runs

| Run | Purpose/outcome |
|---|---|
| `20261219T054500Z-ar3` (Pair 1) | Completed; A valid (done, 182.18 s); B valid after verifier rescore (done, 1,129.62 s); hidden 59/59 both; blind judge P1 |
| `20261219T064500Z-ar1h` (Pair 2) | Completed after a failed seed-missing-git preflight; A valid (done, 353.30 s), hidden 92/92 Linux; B valid (done, 2,079.64 s), hidden 92/92; Linux blind judge P2 |
| `20261219T063500Z-ar1h` preflight | Aborted before model work (parse/dry-run path); moved aside; no result |
| `20261219T064500Z-ar1h-seed-missing-git` | Aborted before model work; seed git-init fix; rerun above |
| Not dispatched | `LedgerLoop-123` (visible archetype 1), `DOSSIER20-HO` (archetype 2), `STATEOPT` (archetype 4) — **time-stopped** by operator after two valid serial pairs; instruments intact |

---

## 6. Detailed completed pairs

### 6.1 Pair 1 — `FUZZYAPP` (archetype 3, ambiguous one-paragraph product) — A→B

**Validity:** Arm A valid (`outcome=done`); Arm B valid after rescore (`outcome=done`).

**Hidden suite:** 59/59 both arms (groups: add 8/8, cli 4/4, docs 3/3, errors 5/5, hygiene 1/1, list 5/5, persistence 5/5, rating 8/8, remove 5/5, search 4/4, state 4/4, stats 7/7).

| Arm | Wall | Tokens in / out / reasoning / cache_read | Sessions / workers | Protocol calls | Natural `delegate_task` | Hidden | Rubric |
|---|---|---|---|---|---|---|---|
| A stock Hermes | 182.18 s | 38,389 / 16,879 / 7,666 / 141,824 | 2 / 0 | 0 | 0 | **59/59** | **4.30** |
| B swarm 0.29.0 | 1,129.62 s | 251,569 / 86,780 / 23,254 / 6,661,632 | 4 / 2 | 47 (`hive_scope` 11, `hive_post` 17, `hive_submit` 11, `hive_inbox` 6, `hive_memory` 2) | 0 | **59/59** | **4.40** |

Ratios: wall **6.20×**, input+output **6.12×**, cache_read **46.97×**, sessions 4 vs 2. Arm B
telemetry notes: `resumption_idle_gap_s = 1189.72` (raw field exceeds its 1,129.62 s wall
because of span/session accounting; recorded, not used in verdict); no `hive_spawn` call was
needed — two worker sessions satisfied the ≥1 worker rule.

**Blind judge P1 (`judge/P1/scores.json`, n=1, blinded X=b/Y=a):**
- Arm A 4.30: accepted features complete; strong for its size; but **7 test methods** and misses edge cases; reproduced **uncaught traceback on non-UTF-8 data file**; duplicate add returns stdout/exit 0 and OR search as task suggests; save avoids spurious writes.
- Arm B 4.40: **49 tests**, robust against corrupt JSON/wrong shape/non-UTF-8 with clean errors, atomic writes, aligned output, ambiguity refusal; task-edge mismatches: duplicate add is exit-1 error, search is AND not OR, `--data-file` / read-only commands always rewrite/create `shelf.json`, empty file is error.
- Verdict: X (B) slightly better 4.40 vs 4.30; both satisfy all hidden checks; B's verification/robustness edge outweighs A's small semantic wins.

**Classification (pre-registered):** not a Win (acceptance equal, not strictly higher); **Parity**
(acceptance equal; rubric delta +0.10 within 0.1; B total sessions 4 < 15). Efficiency is far
outside v1.1 targets (wall 6.20× > 1.15×, tokens 6.12× > 1.45×).

---

### 6.2 Pair 2 — `SPECPIPE-HO` (archetype 1 held-out frozen CLI/protocol spec) — B→A

**Validity:** Arm A valid (`done`); Arm B valid (`done`).

**Hidden suite:** **92/92 both arms in WSL Linux** (groups: cli 12/12, decode 15/15, docs 3/3,
encode 16/16, frame 12/12, pack 8/8, unframe 18/18, verify 8/8). An initial Windows-host run
reported A 85/92 solely from CRLF stdout newline bytes; the authoritative Linux re-run is 92/92
and Windows report is preserved separately.

| Arm | Wall | Tokens in / out / reasoning / cache_read | Sessions / workers | Protocol calls | Natural `delegate_task` | Hidden | Rubric |
|---|---|---|---|---|---|---|---|
| A stock Hermes | 353.30 s | 103,377 / 49,536 / 28,917 / 567,296 | 2 / 0 | 0 | 0 | **92/92** | **4.54** |
| B swarm 0.29.0 | 2,079.64 s | 403,233 / 178,495 / 80,754 / 6,917,120 | 5 / 3 | 26 (`hive_scope` 7, `hive_inbox` 5, `hive_submit` 5, `hive_memory` 4, `hive_post` 3, `hive_spawn` 2) | 0 | **92/92** | **4.68** |

Ratios: wall **5.89×**, input+output **3.80×**, cache_read **12.19×**, sessions 5 vs 2, worker
sessions 3. Raw `resumption_idle_gap_s = 510.05`; plugin forensics recorded
`orchestration_overhead_ratio=0.368`, `orchestrator_seat_tokens=2,004,865`,
`protocol_turn_tokens=827,941`, `protocol_rejections_count=5` (forensic scope totals differ
slightly from session-summed top-level tokens: 382,571/181,489 vs 403,233/178,495 in/out; both
preserved; ratios above use top-level session tokens).

**Blind judge P2 — canonical Linux (`judge/P2/scores.json`, n=1, blinded X=a/Y=b):**
- Arm A 4.54: **spec adherence 5.0**; complete single 762-line `cli.py`; 45-test suite passes
  in Linux; all frozen vectors exact; 210-case independent battery — 4 differences only on
  obscure 4,097-line sequential precedence where A returns `E_RECORD` (literal reading); strong
  catch-all error handler; atomic output. Loses on monolithic structure, shorter README, less
  granular tests; catch-all maps unexpected internal errors to `E_IO`.
- Arm B 4.68: **spec adherence 4.6**; modular `errors.py`/`framing.py`/`records.py`/`cli.py`;
  **128-test green suite**; stronger docs/destination validation/coverage; pre-check of >4096
  lines returns `E_LIMIT` before per-line `E_RECORD` on malformed/blank lines (narrow real
  defect); `main()` catches only `SpecError` (potential traceback on unexpected exception; no
  reachable trigger in fuzzing); both match all frozen vectors and 206/210 battery cases; 180
  fuzz inputs and randomized roundtrips pass with zero invariant violations.
- Verdict: Y (B) 4.68 vs X (A) 4.54; narrow B win on engineering breadth, not on hidden
  acceptance (both 92/92).
- Exploratory Windows-host judge (4.50 vs 4.825) is **not canonical**; it penalized A for
  Windows-only CRLF stdout and was preserved at `judge/P2/scores-windows-host-exploratory.json`.

**Classification (pre-registered):** held-out component meets B acceptance ≥ A and B rubric ≥ A
(92=92; 4.68 > 4.54), so no held-out regression; wall/token gates are far outside targets
(5.89× wall, 3.80× tokens). Full archetype-1 verdict is unavailable because the visible
`LedgerLoop-123` counterpart was time-stopped.

---

## 7. Aggregate view and hypothesis/verdict status

| Check | Pair 1 `FUZZYAPP` | Pair 2 `SPECPIPE-HO` | Status |
|---|---|---|---|
| Hidden acceptance equal or better for B | equal 59/59 | equal 92/92 | no B functional win; no regression |
| Blind rubric B vs A | +0.10 (4.40 vs 4.30) | +0.14 (4.68 vs 4.54) | small B edge on 2/2, n=1 judge each |
| Wall-clock B/A (target ≤1.15×) | **6.20×** | **5.89×** | **fails both** |
| Input+output tokens B/A (target ≤1.45×) | **6.12×** | **3.80×** | **fails both** |
| B sessions <15 (no v28 fragmentation) | **4** | **5** | passes (much lower than v28 15) |
| Natural delegation (Arm A) | 0 calls | 0 calls | stock Hermes did not delegate; counts valid under v1.1 |
| Overall H1–H4 confirmation | not established | not established | need remaining archetypes/visible pair |

**What is established:** two valid pairs under v1.1 with preserved evidence, both hidden
suites exactly equal, small consistent rubric edge for `0.29.0`, and no speed/token win on
these two well-specified cohesive tasks. The lean topology cut session counts to 4–5 (vs v28's
15) but not orchestration cost: protocol/worker turns still multiply wall time and tokens.

**What is not established:** generalization across ambiguous/wide/long-horizon archetypes;
any win, tie-breaking or loss for `LedgerLoop-123`, `DOSSIER20-HO` or `STATEOPT`; statistical
significance; universal superiority. Wave 29.6 remains **incomplete / not passed**; this is not
a waiver or a release re-grade.

---

## 8. Forensic bottleneck observations (why B was slower)

1. **Serial model turns + worker loops dominate wall time.** Pair 1 Arm B took 1,129.6 s across
   4 sessions (2 workers) and 47 `hive_*` calls plus 97 domain tool calls (total 144 tool
   calls) against A's 182.2 s / 2 sessions / 16 domain calls. Pair 2 B took 2,079.6 s across 5
   sessions (3 workers), 26 `hive_*` + 143 domain calls (169 total) vs A 353.3 s / 21 calls.
   More agents executing sequentially through verification loops costs 6× wall regardless of
   lower session count than v28.
2. **Token amplification is still large.** Pair 1 B used 338,349 in+out (6.12× A) and 6.66 M
   cache read (46.97× A); Pair 2 B used 581,728 in+out (3.80× A) and 6,917,120 cache read
   (12.19× A). Pair 2 B's protocol turn tokens were 827,941 and orchestrator seat
   tokens 2,004,865 in forensic scope accounting — the coordination layer remains the largest
   consumer.
3. **Verification overhead is not free.** Both B runs actually used multiple workers and
   verifier verification (Pair 1 2 worker sessions, Pair 2 3 workers with 2 `hive_spawn`), and
   produced robust deliverables; but hidden acceptance did not exceed A because A already
   solved the well-specified task at 100%.
4. **Arm A natural behavior matters.** With the artificial ≥3 delegate floor removed, stock
   Hermes solved both tasks itself in 2 sessions, 0 `delegate_task`, 55k/153k tokens and
   182/353 s; under v1.1 this is valid baseline behavior, so B's overhead is not compensating
   for missing baseline delegation.

---

## 9. Residual instrument/process limitations

- **n=2 pairs, 2 blind judges (one per pair, `n_judges=1` each, no inter-rater agreement):**
  no confidence intervals or significance claims; small sample and different archetypes.
- **Time-stop bias:** remaining three instruments (`LedgerLoop-123`, `DOSSIER20-HO`,
  `STATEOPT`) were not run because operator judged serial progress too slow after two valid
  pairs; they are retained, unaltered, for a future run. No result is fabricated for them.
- **Held-out single task:** `SPECPIPE-HO` is one held-out CLI/protocol task; it detects gross
  overfitting, not subtle prior leakage.
- **Provider/model nondeterminism:** one host-configured route, wall-clock and cache effects
  uncontrolled; session accounting fields (`resumption_idle_gap_s`, forensic vs top-level token
  sums) were captured raw and not normalized away.
- **Judge/Hermes platform:** judging requires Linux WSL Python for byte-exact newline behavior;
  a non-canonical Windows judge sheet is retained to make this artifact auditable.
- **No release/tag changes:** the benchmark docs were updated after `v0.29.0`; no new tag or
  GitHub Release was created; the release artifact remains `v0.29.0` at `7d71feb`.

---

## 10. Evidence paths (sanitized)

- Pair 1: scratch `v29-bench/runs/20261219T054500Z-ar3/ar3/` — `pair-summary.json`,
  `arm-a-a1/`, `arm-b-a1/` (including `hidden-report.json`, `RESCORE-NOTE.md`).
- Pair 2: scratch `v29-bench/runs/20261219T064500Z-ar1h/ar1/` — `pair-summary.json`,
  `arm-a-a1/` (`hidden-report.json` canonical Linux, Windows CRLF report preserved),
  `arm-b-a1/hidden-report.json`.
- Blind rubrics: scratch `v29-bench/judge/P1/scores.json`; `judge/P2/scores.json` (canonical
  Linux) with `scores-windows-host-exploratory.json` retained as non-canonical audit note.
- Harness/self-test: scratch `v29-bench/` (`scripts/`, `selftest/`, `VALIDATION` records);
  WSL candidate `/home/hermes/v29-src/hermes-swarm-native-7d71feb` (`0.29.0`).
- Protocol: [`GENERALIZATION-BENCHMARK-PROTOCOL.md`](GENERALIZATION-BENCHMARK-PROTOCOL.md)
  §14/§14.1; full release context in
  [`COMPLETION-REPORT.md`](COMPLETION-REPORT.md) and
  [`docs/consultation/10-v29-full-report.md`](../consultation/10-v29-full-report.md).

---

## 11. Verdict

**Wave 29.6 remains INCOMPLETE / NOT PASSED (not waived).** The corrected v1.1 harness
successfully produced two valid paired results: `FUZZYAPP` and held-out `SPECPIPE-HO`, both
with exact hidden acceptance parity (59/59 and 92/92), a small blind rubric edge for
`hermes-swarm 0.29.0` (+0.10 and +0.14), **no functional win**, and substantially worse wall
time (5.9–6.2×) and token use (3.8–6.1×). Remaining archetypes were time-stopped and carry no
scores; generalization across the full benchmark is not established.
