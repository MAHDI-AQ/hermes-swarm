# v29 — Full Report: Completion Report and Generalization Benchmark Results

> **Combined standalone consultation document.** This file reproduces, in full, the two v29
> release records requested for consultant review: the `0.29.0` completion report and the
> Wave 29.6 anti-overfitting generalization benchmark results appended after it. Nothing is
> summarised away or replaced by a link; each source document is embedded below (headings shifted
> down one level for the combined table of contents, relative links adjusted to resolve from
> `docs/consultation/`).

**Subject:** `hermes-swarm` `0.29.0` — release completion for Waves 29.0–29.6 and the Wave 29.6
four-archetype generalization benchmark attempt record.

**Compiled:** 2026-12-19.
**Branch / base:** `v28-master`; release branch `release/0.29.0` (`17d2173`) merged into
`v28-master` over base `e0b8a36` (release commit R1
`6cb41cf2f1356a521be162d6aea03ab3675157d8`, annotated tag `v0.29.0`, CI run `50415780589` 8/8
green, GitHub Release <https://github.com/MAHDI-AQ/hermes-swarm/releases/tag/v0.29.0>), with R2
the post-tag catalog-SHA/receipt commit.

**Prior v28 full report (not duplicated here):** [`09-v28-full-report.md`](09-v28-full-report.md)
reproduces the `0.28.0` completion report plus **Experiment 1** (`TaskFlow` productivity pilot,
[`../v28/PRODUCTIVITY-EXPERIMENT-RESULTS.md`](../v28/PRODUCTIVITY-EXPERIMENT-RESULTS.md)) and
**Experiment 2** (`LedgerLoop` Benchmark 2 paired run,
[`../v28/BENCHMARK-2-RESULTS.md`](../v28/BENCHMARK-2-RESULTS.md)). Those v28 records and their
experiments are referenced, not repeated; read `09-v28-full-report.md` for them.

**Bottom line in one paragraph:** Waves `29.0`–`29.5` landed green, each on its own pushed
commit and 8/8 CI run, and `0.29.0` is released (annotated tag `v0.29.0` on R1, CI run
`50415780589` 8/8 green, published non-draft GitHub Release, version lockstep, marketplace
checklist 35/36, catalog draft pinned to R1 in R2). Wave `29.6`'s pre-registered generalization
benchmark froze and validated all five instruments, but executed attempts produced **no valid
complete Arm A / Arm B pair** (prompt contamination in early runs, parallel-lab/port failures,
then incomplete/invalid corrected reruns that were stopped with labs removed; harness/validator
bugs documented). **Verdict: INCONCLUSIVE / NOT PASSED — no valid paired evidence; no judge
engaged; H1–H4 not confirmed.** The benchmark is **WAIVED (not passed)** in the release sign-off;
the release makes no benchmark-result claim.

**Source documents (reproduced below in full):**

1. [`docs/v29/COMPLETION-REPORT.md`](../v29/COMPLETION-REPORT.md) — v29 completion report
   (`0.29.0`): exact wave commits/CI runs, shipped features/live wiring, verification evidence,
   residuals, honest benchmark gap, tag/CI/release/catalog-pin receipt.
2. [`docs/v29/GENERALIZATION-BENCHMARK-RESULTS.md`](../v29/GENERALIZATION-BENCHMARK-RESULTS.md) —
   Wave 29.6 benchmark results: protocol link, instrument validation table, all attempt outcomes
   and invalidity reasons (including stopped corrected reruns), harness bugs, verdict and limits.

**Table of contents**

| Part | Contents | Source | Status |
|---|---|---|---|
| [Part 1](#part1) | v29 completion report (`0.29.0`) | `docs/v29/COMPLETION-REPORT.md` | Released with benchmark gap disclosed |
| [Part 2](#part2) | Wave 29.6 generalization benchmark results | `docs/v29/GENERALIZATION-BENCHMARK-RESULTS.md` | Inconclusive / not passed — no valid pair; WAIVED |

---

<a id="part1"></a>

# Part 1 — v29 Completion Report (`0.29.0`)

*Reproduced in full from [`docs/v29/COMPLETION-REPORT.md`](../v29/COMPLETION-REPORT.md). Headings are shifted down one level; relative links are adjusted.*

## v29 — Completion Report (`0.29.0`)

**Subject:** `hermes-swarm` `0.29.0` "proportional excellence" — the seven-wave delivery
(`Waves 29.0–29.6`) against
[`docs/v29/V29-PROPORTIONAL-EXCELLENCE-PLAN.md`](../v29/V29-PROPORTIONAL-EXCELLENCE-PLAN.md).
**Release artifact:** `0.29.0` released at release commit **R1**
`6cb41cf2f1356a521be162d6aea03ab3675157d8` on `v28-master` (the merge of `release/0.29.0`
`17d2173` into `v28-master`, which also carries the CI Node.js 22 upgrade `c93182a` over base
`e0b8a36` and the CI-failure fix commit after the first release-doc commit), tagged annotated
**`v0.29.0`** (tag object `8cb55d67ddf2c8658a0857dfc2d1c1994d9af701`), with a published
non-draft GitHub Release at <https://github.com/MAHDI-AQ/hermes-swarm/releases/tag/v0.29.0>.
**R1 push CI:** run [`50415780589`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50415780589)
— 8/8 jobs green.
**Post-tag commit:** **R2** — catalog-SHA pin, release evidence and this report's final receipt.
**Repository:** <https://github.com/MAHDI-AQ/hermes-swarm> (`origin`).
**Prepared / released:** 2026-12-19.

---

### 0. How to read this report

| Label | Meaning |
|---|---|
| **verified** | Re-read or re-run in this tree: `git`, CI run pins/URLs, `plugin.yaml`, `store_schema.py`, `verify_doc_truth.py`, desktop build/surface, and targeted tests. |
| **recorded** | A wave result that exists in [`IMPLEMENTATION-LOG.md`](../v29/IMPLEMENTATION-LOG.md) with its command, commit and CI run. The full 2,000+-test suite was not re-executed for this report. |
| **waived / not passed** | A plan gate that was not met and is explicitly disclosed rather than claimed. Only the Wave 29.6 generalization benchmark carries this label. |

Two release facts are kept separate:

- **Released `0.29.0`** — version lockstep, release commit R1, annotated tag `v0.29.0`, green 8/8
  CI on R1, published non-draft GitHub Release, and a catalog draft pinning R1 in R2.
- **Benchmark passed** — **NOT claimed.** Wave 29.6's anti-overfitting generalization benchmark
  produced no valid paired evidence and is **WAIVED (not passed)**. `0.29.0` ships with that gap
  on the sign-off record; no document claims H1–H4 or a win/parity result.

---

### 1. Executive summary

1. **Waves 29.0–29.5 landed green, each on its own pushed commit and its own 8/8 CI run:**
   - **29.0** Per-seat cost/token/latency forensics + deterministic API-equivalent USD estimator
     — `ee41d2b`, `41c0cda`, `bb3eacb`; CI run **`50202550332`** at `bb3eacb`, 8/8 green.
   - **29.1** Deterministic Python baton engine and live-runner stall elimination —
     `f5fa05e`, `c02192f`; CI run **`50217501502`** at `c02192f`, 8/8 green.
   - **29.2** Silent Craftsman workers (push-only leaf context, one-shot submit, turn-end
     auto-harvest) — `241a369`, `20c7b1d`, `d26b109`, `28b3d69`, `6369f9c`; CI run
     **`50241494262`** at `6369f9c`, 8/8 green.
   - **29.3** Primary-led cognitive topology dispatch, verbatim source pinning and promotion
     safety net — `379102f`, merge `c633f95`, `ca1afed`, `68b8cb3`; CI run **`50269433147`** at
     `68b8cb3`, 8/8 green.
   - **29.4** Source-obligation adversarial verifier and architectural cohesion finisher —
     `debf66c`, merge `a3838f3`, `49f9c48`; CI run **`50275786784`** at `49f9c48`, 8/8 green.
   - **29.5** Deferred `v0.28` live hook wiring, documentation refresh and marketplace row 30 —
     `6410dee`, merge `07fb5b6`, `fd78f1f`, `3bd1258`; CI run **`50286930485`** at `3bd1258`,
     8/8 green.
2. **Release `0.29.0` is prepared and published with version lockstep** across `plugin.yaml`,
   `pyproject.toml`, `.hermes-package.json`, both `SKILL.md` frontmatters, rebuilt `plugin.js`
   (32 modules) and the Python manifest-version fallbacks (`_policies/config.py`,
   `_bus/pool.py`, `_hooks/state.py`, `_board/room_auth.py`). Schema is unchanged:
   `SCHEMA_VERSION = 12`, `LINEAGE_SCHEMA_VERSION = 2`, Board API `"v": 3`, 25 tables,
   9 `hive_*` tools, 29 hooks, 6 commands, 2 skills, 1 middleware. Plugin-only: no host-core
   edits, no `antigravity-hermes-bridge` coupling.
3. **Wave 29.6 benchmark is WAIVED (not passed).** Protocol pre-registered; all five instruments
   frozen and reference-validated (123/123, 92/92, 90/90, 59/59, 91/91 twice, with stubs/mutants
   rejected). Executed attempts hit prompt contamination, parallel-lab/port failures and
   validator bugs; corrected reruns were incomplete/invalid and stopped with labs removed. **No
   valid paired Arm A / Arm B evidence exists; no judge was engaged; H1–H4 are not confirmed.**
   Full record: [`GENERALIZATION-BENCHMARK-RESULTS.md`](../v29/GENERALIZATION-BENCHMARK-RESULTS.md).
4. **Marketplace checklist is 35/36 PASS.** Row 33 (upstream catalog submission/marketplace
   listing) remains `UNVERIFIED`; the catalog draft is pinned to R1 in R2 and no catalog PR has
   been opened.
5. **The release is truthful about the gap.** CHANGELOG, README, ROADMAP, SUPPORT-MATRIX,
   ARCHITECTURE, MARKETPLACE-CHECKLIST, the implementation log and the plan checklist all say
   Waves 29.0–29.5 are done and Wave 29.6 benchmark is waived/not passed.

---

### 2. Release artifact and commit chain

| Item | Value |
|---|---|
| Base | `v28-master` at `e0b8a36` (`merge: v0.29 generalization benchmark protocol`) |
| Release-prep branch commit | `release/0.29.0` at `17d2173` (`release(v0.29.0): version lockstep and release docs (Wave 29.6 prep)`) |
| Extra base commit carried into R1 | `c93182a` (`security(ci): upgrade GitHub Actions Node.js from EOL 20 to LTS 22`) |
| Merge | `release/0.29.0` merged into `v28-master` (R1 release commit) |
| Release commit (R1) | `6cb41cf2f1356a521be162d6aea03ab3675157d8` on `v28-master` |
| Annotated tag | `v0.29.0` on R1; tag object `8cb55d67ddf2c8658a0857dfc2d1c1994d9af701` |
| Post-tag commit (R2) | catalog SHA pin to R1, release evidence/CHANGELOG/log/report updates; hash recorded in §11 |
| Version | `0.29.0` in every lockstep carrier |
| Catalog pin | `docs/v29/plugin-catalog-entry.yaml` `sha` pinned to R1 `6cb41cf2f1356a521be162d6aea03ab3675157d8` at R2 (no placeholder) |
| Previous release | `v0.28.0` at R1 `405e468` (annotated tag, published GitHub Release) |

R1 contains the release-prep docs/version lockstep merged with the v28-master CI Node.js 22
upgrade. R2 is docs + catalog-pin only; no runtime code, version, or schema changes.

#### 2.1 Version lockstep verified in this tree

`packages/plugin/plugin.yaml` = `0.29.0`; `packages/plugin/pyproject.toml` = `0.29.0`;
`packages/desktop/.hermes-package.json` = `0.29.0`; both bundled skill frontmatters = `0.29.0`;
`packages/desktop/plugin.js` builds as `v0.29.0` from 32 modules with `node --check OK` and
`PLUGIN_VERSION_FALLBACK = '0.29.0'`; Python fallbacks `_policies/config.py`, `_bus/pool.py`,
`_hooks/state.py`, `_board/room_auth.py` read `0.29.0`.

---

### 3. Wave map and status

| Wave | Theme | Status | Landing commit(s) | CI run |
|---|---|---|---|---|
| **29.0** | Per-seat FinOps forensics profiler, `/swarm telemetry`, Cockpit Seat & Protocol-Overhead HUD | `done` | `ee41d2b`, `41c0cda`, `bb3eacb` | `50202550332` at `bb3eacb`, 8/8 |
| **29.1** | Deterministic Python baton engine and live-runner stall elimination | `done` | `f5fa05e`, `c02192f` | `50217501502` at `c02192f`, 8/8 |
| **29.2** | Silent Craftsman workers: push-only leaf context, one-shot submit, turn-end auto-harvest | `done` | `241a369`, `20c7b1d`, `d26b109`, `28b3d69`, `6369f9c` | `50241494262` at `6369f9c`, 8/8 |
| **29.3** | Primary-led cognitive topology dispatch, verbatim source pinning, promotion safety net | `done` | `379102f`, merge `c633f95`, `ca1afed`, `68b8cb3` | `50269433147` at `68b8cb3`, 8/8 |
| **29.4** | Source-obligation adversarial verifier and architectural cohesion finisher | `done` | `debf66c`, merge `a3838f3`, `49f9c48` | `50275786784` at `49f9c48`, 8/8 |
| **29.5** | Deferred `v0.28` live hook wiring, docs refresh, marketplace row 30 (35/36) | `done` | `6410dee`, merge `07fb5b6`, `fd78f1f`, `3bd1258` | `50286930485` at `3bd1258`, 8/8 |
| **29.6** | Anti-overfitting four-archetype generalization benchmark and `0.29.0` release | **release artifact prepared/released; benchmark WAIVED (not passed)** | protocol `dab682c` (merged `e0b8a36`); release prep `17d2173`; R1/R2 | R1 push CI run in §11 |

---

### 4. What shipped, grouped by subsystem

#### 4.1 Per-seat forensics and cost attribution (Wave 29.0)

- `_bus/finops_forensics.py` records per-seat `tokens_in` / `tokens_out` / `cache_read` /
  `cache_write` / `reasoning_tokens`, `wall_active_s` vs `resumption_idle_gap_s`,
  `domain_tool_calls` vs `protocol_tool_calls` with `protocol_rejections_count`, and
  `orchestration_overhead_ratio`.
- `_hooks/telemetry_budget.py` reports `CostResult`-based `estimated_api_equiv_usd` alongside
  provider-billed `reported_cost_usd` (never conflated).
- `/swarm telemetry [scope_id]` and the Cockpit Seat & Protocol-Overhead HUD expose the
  breakdown; FinOps writes are coalesced in RAM inside the existing budget/span transaction, and
  the help line stays within its line budget.

#### 4.2 Zero-token baton and runner reliability (Wave 29.1)

- `_runner/outer_loop.py` advances routine DAG transitions in Python: builder → downstream
  dispatch, verifier dispatch, verifier PASS integrate/close/resume-Primary, verifier FAIL direct
  builder retry — zero intermediate `@coordinator` LLM turns.
- `_runner/wake_steer.py` event-driven resumption retry queue (`0.5s/2s/5s/15s/30s` plus
  re-attach flush); `_runner/child_turn.py` fixes persistent-resume route re-resolution;
  `_tools/submit.py` resolves the full alias chain and active lease for `stale_owner`;
  `_watchdog/nudges.py`/`service.py` bound vision/aux timeouts and warn once on an auto-gateway
  `--idle-exit` launch.

#### 4.3 Silent Craftsman workers (Wave 29.2)

- Push-only leaf builder context and schemas (no `hive_inbox`/`hive_task` polling),
  one-shot `hive_submit` with auto-inferred files, checklist flip and in-submit evidence/oracle
  execution, and implicit turn-end auto-harvest.
- Integration fixes bind headless submit to the step project root, preserve checklist-gate
  precedence, and recognize runner-driven auto-flip. The private-import baseline and late async
  lane-env bindings were tightened.

#### 4.4 Primary-led topology dispatch and source pinning (Wave 29.3)

- `/swarm <goal>` hands the goal plus a `< 20 ms`, zero-LLM workspace-fact snapshot to `Primary`
  instead of a Python heuristic router.
- `hive_scope(action='launch')` accepts `needs_coordinator`, `topology`, `pin_sources` and
  `steps`; pinned sources mount verbatim in Radix Stratum 1; structural blockers promote/replan
  mid-flight; the `swarm` skill carries the decision rubric within its progressive-disclosure
  budget.

#### 4.5 Obligation-falsifying verification and cohesion (Wave 29.4)

- `_oracles/obligation_auditor.py` and `_bus/verification.py` falsify explicit source
  edge-clauses (ordering, pragmas, escaping, concurrency, `SIGTERM`, prose math) as a close
  blocker.
- `@verifier` receives a compact falsification matrix and multi-builder cohesion checklist while
  preserving the ≥90% cross-agent radix shared-prefix budget.

#### 4.6 Live hook wiring, i18n, docs and marketplace row 30 (Wave 29.5)

- `_hooks/live_wiring.py` fires launch `preflight_spend_shield` plus proportional spawn/token
  envelopes, close-time `repo_janitor`, `.swarm/wiki/` updates, TDD tamper check, SSH devbox
  report and async post-close `@steward` dispatch.
- Dashboard mounts `POST /artifact/inline-edit` and resolves room-mode `project_root`;
  `ctx.register_locale` catalogs and a cold-chat discoverability hint are wired; the dashboard
  route contract includes the mounted route.
- `docs/architecture/01–06` refreshed for v29; `scripts/verify_doc_truth.py` gained wave-status
  and CHANGELOG-tagging gates; marketplace checklist closed row 30 at **35/36 PASS**.

#### 4.7 Wave 29.6 release prep and benchmark protocol

- Pre-registered four-archetype protocol (`dab682c`, merged `e0b8a36`) with five frozen,
  validated instruments and a labelled harness deviation note.
- `0.29.0` version lockstep, rebuilt desktop bundle, regenerated `ARCHITECTURE.md` §2 inventory,
  catalog draft with Rule 13 disclosure, and honest release documentation.
- Benchmark execution **did not yield a valid pair**; see
  [`GENERALIZATION-BENCHMARK-RESULTS.md`](../v29/GENERALIZATION-BENCHMARK-RESULTS.md).

---

### 5. Verification evidence

#### 5.1 Per-wave CI (recorded)

Each landed wave commit has its own pushed 8/8 green run:
`50202550332` (29.0 at `bb3eacb`), `50217501502` (29.1 at `c02192f`), `50241494262` (29.2 at
`6369f9c`), `50269433147` (29.3 at `68b8cb3`), `50275786784` (29.4 at `49f9c48`),
`50286930485` (29.5 at `3bd1258`). The eight jobs cover Ubuntu 3.11/3.13/3.14, macOS 3.11,
Windows 3.11, desktop browser, host doctor and docs consistency.

#### 5.2 Release commit R1 CI

R1 push CI run [`50415780589`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50415780589)
at `6cb41cf2f1356a521be162d6aea03ab3675157d8` is **8/8 jobs green**: Ubuntu 3.11/3.13/3.14,
macOS 3.11, Windows 3.11, desktop browser, host doctor (blocking `doctor --ci` and
`validate --install-deps`) and docs consistency. The first release-doc push (`8ebeb45`) failed
CI on two real integration defects — SwarmBench scenario 46 still read the `v28` catalog after
the `0.29.0` version bump, and README had lost the literal in-development horizon phrase — both
fixed in R1 before tagging. Read-back evidence: §11.

#### 5.3 Local targeted verification on the release tree (R1)

Run on this checkout with the Hermes agent venv Python (`pytest 9.1.1`) and Node:

- `python -m pytest packages/plugin/tests/test_v29_00_forensics_profiler.py
  packages/plugin/tests/test_v29_01_python_baton_and_runner.py
  packages/plugin/tests/test_v29_02_silent_craftsman.py
  packages/plugin/tests/test_v29_03_primary_cognitive_dispatch.py
  packages/plugin/tests/test_v29_04_obligation_verifier.py
  packages/plugin/tests/test_v29_05_live_hook_wiring.py
  packages/plugin/tests/test_v28_22_marketplace_compliance.py
  packages/plugin/tests/test_versions.py packages/plugin/tests/test_v28_01a_sdk_foundation.py
  -q --tb=short` → **`68 passed, 2 skipped, 1 failed`**, where the single failure is the known
  local host-environment check `test_live_host_doctor_and_validate_pass_on_packages_plugin`
  (`hermes plugins doctor …` exits 1 with `hermes: no dependency environment is committed for
  this install; run hermes pm repair`). The two skips are host-only paths (including the
  host locale-validator import skip already recorded for Wave 29.5). CI runs the host-doctor job
  separately.
- `python scripts/verify_doc_truth.py` → **`doc truth: OK`** (schema versions, tag claims and §2
  inventory match this tree).
- `node packages/desktop/build.mjs` → `v0.29.0` from `32` modules, `node --check OK`.
- `node packages/desktop/tests/surface.test.mjs` → **`ALL CHECKS PASSED`**, `139` `ok` checks.

#### 5.4 What this does not prove

- No fresh real-model WSL live-lab run was performed for the `0.29.0` release; the live-lab PASS
  on record belongs to `0.28.0` (`docs/v28/live-lab-report.md`). The Wave 29.5 live-wiring tests
  are targeted unit/integration checks, not a model-backed lab.
- No benchmark result, hidden-suite score or blind rubric score exists for Wave 29.6 arms.
- A real Hermes Desktop app mount remains unverified; the SSR surface and headless checks are
  the desktop evidence.
- Local host-only failures above are environment-specific and are covered in CI by dedicated
  jobs; they were not waived silently.

---

### 6. Wave 29.6 benchmark — WAIVED (not passed)

**Verdict: INCONCLUSIVE / NOT PASSED — no valid paired evidence.** Full details, instrument
validation table, every attempt outcome (including stopped corrected reruns), harness/validator
bugs and limits are in
[`GENERALIZATION-BENCHMARK-RESULTS.md`](../v29/GENERALIZATION-BENCHMARK-RESULTS.md).

Summary:

- All five instruments were frozen and validated before dispatch: `LedgerLoop-123` 123/123
  twice (stub 2/123), held-out `SPECPIPE-HO` 92/92 twice (stub 1/92), held-out `DOSSIER20-HO`
  90/90 twice (stub 5/90, mutant 84/90), `FUZZYAPP` 59/59 twice (stub 6/59, mutant 52/59),
  `STATEOPT` 91/91 twice (seed 39/91, partial mutant 78/91).
- Early executed pairs hit prompt contamination (Arm B received the old `MUST use delegate_task`
  clause → 6 `delegate_task` calls) and parallel-lab/port failures.
- Corrected runs with a neutral task body plus arm-specific wrapper were still invalid or
  incomplete: ar3 Arm A finished `512.5 s` with only 2 `delegate_task`; ar4 Arm A finished
  `1002.97 s` with 3 `delegate_task` but was flagged `operator prompt matches != 1`; active
  ar1/ar2/ar3 arms were stopped and their lab roots removed. No valid pair was produced.
- Harness/validator bugs are documented; no cherry-picking; no hidden scoring or judge;
  **H1–H4 are not confirmed**.
- Sign-off item 7 is explicitly **WAIVED / unmet**; the CHANGELOG and all release surfaces state
  that the benchmark is not passed and make no benchmark claim.

---

### 7. Marketplace readiness (35/36 PASS)

- Checklist: **35 PASS / 1 UNVERIFIED / 36 total**. The only open row is **33** (upstream plugin
  catalog submission PR / published marketplace listing); no catalog PR has been opened.
- `docs/v29/plugin-catalog-entry.yaml` carries `version: "0.29.0"`, the capabilities mirror, the
  Catalog Rule 13 disclosure and (pinned at R2) the full 40-hex R1 release commit SHA
  `6cb41cf2f1356a521be162d6aea03ab3675157d8` (no placeholder remains).
- Row 32 records the released `0.29.0` version/tag/CI/release evidence; row 22 reflects this
  released CHANGELOG entry.
- Local host admission gates (`hermes plugins doctor`, `validate --install-deps`) pass in CI's
  host-doctor job; the local developer-host failure noted in §5.3 is `hermes pm repair`
  environment state, not a manifest validation failure.

---

### 8. Plan sign-off checklist

The plan's eight-item checklist is marked in
[`V29-PROPORTIONAL-EXCELLENCE-PLAN.md`](../v29/V29-PROPORTIONAL-EXCELLENCE-PLAN.md):

| # | Item | Status |
|---:|---|---|
| 1 | Per-seat cost/protocol forensics (29.0) | **MET** — `_bus/finops_forensics.py`, `/swarm telemetry`, HUD; `test_v29_00_forensics_profiler.py`; CI `50202550332` |
| 2 | Zero-token Python baton / zero runner stalls (29.1) | **MET** — `_runner/outer_loop.py`, `wake_steer.py`, `child_turn.py`, submit/watchdog fixes; `test_v29_01_python_baton_and_runner.py`; CI `50217501502` |
| 3 | Silent Craftsman workers (29.2) | **MET** — push-only leaf context/schemas, one-shot submit, auto-harvest; `test_v29_02_silent_craftsman.py`; CI `50241494262` |
| 4 | Primary-led topology dispatch & verbatim pinning (29.3) | **MET** — `/swarm` → Primary with workspace facts, launch fields, Radix Stratum-1 pinning, promotion/replan; `test_v29_03_primary_cognitive_dispatch.py`; CI `50269433147` |
| 5 | Obligation-matrix falsifier & cohesion (29.4) | **MET** — `_oracles/obligation_auditor.py`, `_bus/verification.py`, compact verifier matrix/cohesion within radix budget; `test_v29_04_obligation_verifier.py`; CI `50275786784` |
| 6 | 100% live v28 hook wiring & 35/36 marketplace (29.5) | **MET** — `_hooks/live_wiring.py`, inline-edit mount, locale catalogs, refreshed dossiers, doc-truth gates, row 30 PASS; `test_v29_05_live_hook_wiring.py`; CI `50286930485` |
| 7 | Anti-overfitting 4-archetype generalization proof (29.6) | **WAIVED — NOT PASSED (unmet)** — instruments validated and attempts executed, but no valid paired evidence; no judge; H1–H4 not confirmed; gap disclosed in the release |
| 8 | Clean `v0.29.0` artifact | **MET for the release artifact** — version lockstep, R1 CI 8/8, `verify_doc_truth`, doctor/validate in CI, annotated tag, documented receipt discipline, published release and pinned catalog draft; the external catalog PR (row 33) remains unopened and is tracked separately as marketplace residual |

---

### 9. Residuals and limits

1. **Benchmark gap (waived):** no valid Wave 29.6 pair; harness/validator fixes were not re-run;
   H1–H4 untested. This is the principal release caveat.
2. **Marketplace row 33:** catalog PR to `NousResearch/hermes-agent` not opened; listing not
   published.
3. **No fresh v29 real-model WSL live lab:** the 0.28.0 lab PASS is not re-claimed for 0.29.0.
4. **Desktop real app mount** remains unverified (SSR/headless only).
5. **Host-only test skips/failures** on a local developer host (locale-validator import,
   `hermes pm repair` dependency environment) are excluded via CI's dedicated jobs but remain
   local-environment limitations.
6. **Version carriers in the benchmark labs** were installed from base `e0b8a36` (manifest
   `plugin_version 0.28.0`); recorded as a deviation in the results document.

---

### 10. What is not claimed

- No claim that the Wave 29.6 benchmark passed, or that any hypothesis H1–H4 was confirmed.
- No claim of a win, parity or loss versus `delegate_task` on any archetype, cost, latency,
  session-count or rubric measure.
- No claim that a marketplace listing exists.
- No claim that a v0.29 live-lab model-backed run occurred.
- No claim that the not-yet-opened catalog PR is merged.

---

### 11. Post-tag release receipt (R2)

Read back from `origin` and the GitHub API after R1 CI went green and the tag/release were cut:

- **R1 commit (full SHA):** `6cb41cf2f1356a521be162d6aea03ab3675157d8` on `v28-master`.
- **Annotated tag `v0.29.0`:** tag object `8cb55d67ddf2c8658a0857dfc2d1c1994d9af701`; peeled
  commit `6cb41cf2f1356a521be162d6aea03ab3675157d8`; pushed to `origin`.
- **R1 push CI run (8/8 green):** [`50415780589`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50415780589)
  — all eight jobs completed `success` (Ubuntu 3.11/3.13/3.14, macOS 3.11, Windows 3.11,
  desktop browser, host doctor, docs consistency).
- **GitHub Release `v0.29.0`:** <https://github.com/MAHDI-AQ/hermes-swarm/releases/tag/v0.29.0>
  — published, `isDraft: false`, `isPrerelease: false`, `publishedAt: 2026-12-19T00:38:01Z`,
  target `6cb41cf2f1356a521be162d6aea03ab3675157d8`.
- **Catalog pin (`docs/v29/plugin-catalog-entry.yaml` `sha`):**
  `6cb41cf2f1356a521be162d6aea03ab3675157d8` (R1 full 40-hex; placeholder removed; no catalog
  PR opened, marketplace row 33 remains `UNVERIFIED`, checklist 35/36).
- **SwarmBench receipt (`--tag v0.29.0`):** not generated at R2 — the local developer-host
  `hermes` CLI is in `hermes pm repair` state, which fails the live host-doctor checks inside
  scenario 46; no fabricated or partial receipt is committed. The R1 CI run's `SwarmBench records`
  step and the `host doctor` job both passed at R1 (`50415780589`). CI continues to run and upload
  SwarmBench records on every push; the v28 receipts under `docs/v28/receipts/` remain untouched.
- **R2 commit hash:** the post-tag commit carrying this receipt on `v28-master` (catalog pin +
  report/CHANGELOG/log updates); `master` is fast-forwarded to the same commit. No runtime code,
  version, or schema changes are in R2.

---

<a id="part2"></a>

# Part 2 — Wave 29.6 Generalization Benchmark Results

*Reproduced in full from [`docs/v29/GENERALIZATION-BENCHMARK-RESULTS.md`](../v29/GENERALIZATION-BENCHMARK-RESULTS.md). Headings are shifted down one level; relative links are adjusted.*

## v0.29 Anti-Overfitting 4-Archetype Generalization Benchmark — Results

**Status / verdict: INCONCLUSIVE — NOT PASSED. No valid paired evidence exists.**
This is the post-run record for the pre-registered protocol in
[`GENERALIZATION-BENCHMARK-PROTOCOL.md`](../v29/GENERALIZATION-BENCHMARK-PROTOCOL.md). The five
instruments were frozen and validated before dispatch; benchmark attempts were executed on
2026-12-18 and the corrected reruns were stopped on 2026-12-19. None produced a valid complete
Arm A / Arm B pair, no judge was engaged, and no hidden-suite or rubric scores were produced.
**No result here confirms hypotheses H1–H4.** The Wave 29.6 benchmark is **WAIVED (not passed)**
in the v0.29.0 release sign-off; the release ships `0.29.0` with that disclosed gap.

**Protocol:** [`GENERALIZATION-BENCHMARK-PROTOCOL.md`](../v29/GENERALIZATION-BENCHMARK-PROTOCOL.md)
(pre-registered at `dab682c`, merged `e0b8a36`; base `0965588`).
**Harness / instruments / raw evidence:** scratch tree outside the repository,
`v29-bench/scripts/`, `v29-bench/archetype1/`, `v29-bench/archetype1-heldout/`,
`v29-bench/archetype2/`, `v29-bench/archetype3/`, `v29-bench/archetype4/` and
`v29-bench/runs/<run-id>/<archetype>/`. Paths are recorded sanitized; no credentials or
operator paths are reproduced here.
**Release:** `0.29.0` — see [`COMPLETION-REPORT.md`](../v29/COMPLETION-REPORT.md) and [`README.md`](../v29/README.md).

---

### 1. Instrument validation (completed before any arm dispatch)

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

### 2. Attempt outcomes (all runs, including stopped corrected reruns)

Execution: isolated WSL2 `hermes-lab`, throwaway `HERMES_HOME` per arm, host-configured model
route copied at runtime, counterbalanced pair order per protocol (`ar1 A→B`, `ar2 B→A`,
`ar3 A→B`, `ar4 B→A`). Early runs ran pairs in parallel; the corrected runs (`20261218T230500Z-*`)
used a neutral task body plus an arm-specific wrapper. **No pair reached the blind-judging stage.**

#### 2.1 Early runs (parallel labs; prompt-contaminated Arm B wrapper)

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

#### 2.2 Corrected rerun (neutral task body + arm-specific wrapper) — stopped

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

### 3. Harness and validator bugs documented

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

### 4. Verdict, limits and what is not claimed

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
