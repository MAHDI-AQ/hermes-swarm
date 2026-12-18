# v28 — Full Report: Completion Report, Productivity Experiment 1 and Benchmark 2 (Experiment 2)

> **Combined standalone consultation document.** This file reproduces, in full and in order, the
> three v28 records requested for consultant review. Nothing is summarised away or replaced by a
> link: each source document is embedded below verbatim (headings are shifted down one level for
> the combined table of contents, and relative links are adjusted to resolve from
> `docs/consultation/`).

**Subject:** `hermes-swarm` `0.28.0` — release completion, the TaskFlow productivity experiment
(Experiment 1, pilot with deviations), and the LedgerLoop Benchmark 2 paired run (Experiment 2,
paired run complete with deviations).

**Compiled:** 2026-12-18.
**Branch / base:** `v28-master`, base commit `5e5b39a` plus the Benchmark 2 protocol commit
`a8e0e13` and the Benchmark 2 results commit that adds this document.
**Source documents (reproduced below in full):**

1. [`docs/consultation/08-v28-completion.md`](08-v28-completion.md) — v28 completion report
   (`0.28.0`, evidence cutoff `c9e9470`), including its §14 summary of Experiment 1.
2. [`docs/v28/PRODUCTIVITY-EXPERIMENT-RESULTS.md`](../v28/PRODUCTIVITY-EXPERIMENT-RESULTS.md) —
   Experiment 1: `TaskFlow` paired run (`n = 1`), pilot with deviations.
3. [`docs/v28/BENCHMARK-2-RESULTS.md`](../v28/BENCHMARK-2-RESULTS.md) — Experiment 2:
   `LedgerLoop` Benchmark 2 paired run (`n = 1`), paired run complete with deviations.

**Preface.** Part 1 is the independent review of the `0.28.0` release record: it separates
verified, recorded and asserted claims, maps the twenty-four waves, audits the CI run, SwarmBench
receipt and live-lab PASS, lists deferrals and stale-prose findings, and ends with a
`0.28.1`/`0.29` recommendation. Part 1 also includes (as its §14) a summary of the first
productivity experiment; Part 2 is the full results document for that experiment. Part 2 covers the
`TaskFlow` pilot, whose pre-registered comparison was invalidated because Arm A never delegated
and the hidden suite assumed an unstated auth rule; it is a pilot only and supports no claim about
Swarm versus normal delegation. Part 3 covers Experiment 2, the `LedgerLoop` Benchmark 2 run that
fixed those defects: mandatory delegation on Arm A, a closed spec and a reference-validated
118-check hidden suite, one disclosed post-validation suite fix, and an excluded Arm B early-stop
attempt. In Experiment 2 both valid arms were accepted at 118/118; the normal-delegation arm was
faster (1.84×) and cheaper (3.03× fewer input+output tokens) with a slightly higher blind rubric
(4.60 vs 4.35), and the report recommends a lean default with full Swarm opt-in for high-risk or
long-horizon work, plus a consultant decision on cost versus governance.

**Table of contents**

| Part | Contents | Source | Status |
|---|---|---|---|
| [Part 1](#part1) | v28 completion report (`0.28.0`) | `docs/consultation/08-v28-completion.md` | Tagged, not perfect; `0.28.0` released |
| [Part 2](#part2) | Experiment 1 — `TaskFlow` productivity experiment results | `docs/v28/PRODUCTIVITY-EXPERIMENT-RESULTS.md` | One paired run; pilot with deviations; no win demonstrated |
| [Part 3](#part3) | Experiment 2 — `LedgerLoop` Benchmark 2 results | `docs/v28/BENCHMARK-2-RESULTS.md` | Paired run complete with deviations; both accepted 118/118 |

---

<a id="part1"></a>

# Part 1 — v28 Completion Report (`0.28.0`)

*Reproduced in full from [`docs/consultation/08-v28-completion.md`](08-v28-completion.md).
Headings are shifted down one level; text is unchanged.*

## v28 — Completion Report (`0.28.0`)

**Subject:** `hermes-swarm` `0.28.0` "all-worlds orchestration engine" — the twenty-four-wave delivery
(`Waves 28.0–28.23`) against [`docs/v28/V28-MASTER-PLAN.md`](../v28/V28-MASTER-PLAN.md).
**Release artifact:** annotated tag `v0.28.0`, object `0bd773b79ab08fa21d72e27e7b3058561c778071`,
peeled commit `405e468cd3509f5258143f0c9029425f37a91de8` ("R1") on `v28-master`; GitHub Release
`v0.28.0` published non-draft on 2026-12-17T13:02:00Z.
**Evidence cutoff for this report:** `c9e9470` ("R2", post-tag documentation/receipt commit).
**Repository:** <https://github.com/MAHDI-AQ/hermes-swarm> (`origin`).
**Prepared:** 2026-12-17.

---

### 0. How to read this report

Three labels are used throughout and they are not interchangeable:

| Label | Meaning |
|---|---|
| **verified in this review** | I re-ran or re-read the artifact myself: `git`, `gh run view`/`gh run view --log`, the receipt JSON, `plugin.yaml`, `store_schema.py`, `scripts/verify_doc_truth.py`, the desktop surface test, and a scan of the committed receipts. |
| **recorded** | A number or behaviour that exists only in [`docs/v28/IMPLEMENTATION-LOG.md`](../v28/IMPLEMENTATION-LOG.md) with the command that produced it. I did not re-execute the 2,256-test suite or the 46 bench scenarios to re-derive it. |
| **asserted** | A claim made by a document, tag message or commit message that I could not reproduce, or reproduced and found different. Where a claim is wrong it is called out in §7 rather than quietly repeated. |

This report also separates two things that are easy to conflate:

- **Tagged** — a git tag exists and points at a commit that CI measured. True here: tag → `405e468`,
  CI run `50055656162` 8/8 green at that exact SHA.
- **Complete** — every item in the governing plan is implemented with no deferral. **Not true here**, and
  the release does not claim it. `0.28.0` is a tagged release with a named ceiling: the plan's own
  twelve-item sign-off checklist is untouched, four planned real-model live labs became one, the
  marketplace is 34/36, and most wave commits never had a CI run at their own SHA.

The shorthand for this release is **"tagged, not perfect."** The artifact is real and reproducible;
the plan it was measured against is broader than what shipped.

Nothing here is a substitute for the implementation log. The log is the primary record; this document
is a review of it, including where it disagrees with the artifact.

---

### 1. Executive summary

**Verdict: the release artifact is real, reproducible, and honest about most of its boundaries — but it is
a breadth release with narrower proof than its own plan demanded.** Twenty-four waves of engine
surface landed, SwarmBench grew from 15 to 46 rows and is green at the tag, the tagged tree is
CI-green on eight jobs including Python 3.13/3.14, and the one real-model live lab passed after its
first run failed with four P1 defects that are now fixed. The plan's full scope — four real-model
labs, 36/36 marketplace rows, per-wave CI at every commit, a ticked sign-off checklist — was not met.

Findings in order of what a reviewer should care about:

1. **The artifact verifies under independent read-back.** Tag object `0bd773b7…` peels to `405e468`
   and the remote holds the same pair; GitHub Release `v0.28.0` is published and non-draft; CI run
   `50055656162` at `405e468` is 8/8 success with `2223 passed, 33 skipped` on each Ubuntu leg
   (3.11, 3.13, 3.14), `2224 passed, 32 skipped` on macOS, `2231 passed, 25 skipped` on Windows and
   `2256 collected` (the three sums agree exactly). The desktop gate prints `138` SSR `ok` lines on
   every test job and `135` headless-Chromium checks; `host doctor` prints `9 tool(s), 29 hook(s)`;
   `install --verify` prints `version=0.28.0, files=298`; `doc truth: OK` and `docs consistency: OK`.

2. **The tag message is clean this time.** Unlike v27 (whose tag carried two false claims), the
   `v0.28.0` annotation states only what can be re-derived: the release commit, the CI run, 46/46
   SwarmBench with zero gaps, the live-lab PASS mechanism, and the explicit-only opt-in fix. No
   schema claim, no "every finding", no unticked checklist implied.

3. **The verification layer, not the feature count, is the strongest part.** SwarmBench v28 is 46/46
   with `1185/1185` checks and `0` production gaps on the tagged tree; rows 16–46 map one-to-one to
   waves 28.0–28.22; the receipt is tagged (`tag_commit = 405e468`) and sanitised. CI gained Python
   3.13/3.14 legs, a real cross-plugin namespace check (`9 + 7 tools, 0 collisions`, no longer a
   skip), a doc-truth gate that fails on a stale schema/tag/§2 claim, a clean-profile lifecycle
   install/uninstall, and a positive+negative doctor fixture. CI red runs during the wave train
   caught real defects (shallow-checkout inventory stamp, a 3.14 timing race, a lying `roster_released`
   flag, a blinded packet leak, a POSIX-path redactor gap), each fixed with a regression test.

4. **The live-lab gate passed after failing, and the fix trail is the right shape.** The first run
   (`20261217T053425Z`, tree `4f90dda`) **FAILED** with four P1s: seats never bound to their scope
   (`no_scope` on every `hive_*` call), steps stuck `pending` with no verdict, the coordinator ended
   while its seat ran and was never resumed, and the auto-started gateway exited on its 600 s idle
   timer mid-run. `live-fix1` (`3c918e7`) and `live-fix2` (`57eceb6`) fixed binding, resumption,
   lease visibility, config-path rejections and history counts; the rerun (`20261217T101227Z`, tree
   `ee0167b`) is **PASS**: 26.6 min, a 23,596-byte `index.html` whose sha256 matches the swarm
   artifact, builder and verifier steps `done`, an independent verifier `PASS` (`verdict_of_step=1`),
   coordinator resumed twice after seat progress, scope closed `verified=true`, zero `no_scope`
   errors and zero config-path rejections. The remaining host-level limitation is named:
   Hermes 1.0.x's `gateway/run_idle_exit.py` cannot see plugin-side active work, so the PASS used a
   manually started persistent gateway plus an *attached* interactive client on the owner session.

5. **The release commit R1 changed behaviour after the live lab had been measured.** R1 is five
   commits, not one docs commit: `c4acfe0` rewrites the opt-in arming policy to explicit-only
   (`_hooks/opt_in.py`, −85 net lines, 13 files), `a354432` restores README truth and refreshes an
   import baseline, `91fb7f3` hides narrow-header chrome to stop a 280 px overflow, and `3ecfa58` +
   `405e468` regenerate the `§2` inventory. The claim in the live-lab report and CHANGELOG that the
   release "changes no runtime code beyond version strings" is true of the lockstep commit alone,
   **not** of R1 as a whole. The opt-in change is a deliberate safety tightening (only explicit
   `/swarm` at the start of the message, excluding status/help/off/disarm/suspend/resume, or the
   exact skill marker, arms Vision-Only Primary; natural-language launch matching and generic
   prefixes are dropped). It reverses the widening that Wave 28.0 shipped for the v27-deferred
   `FRIC-05` item and was re-measured by SwarmBench row 16 at the tag, but it was never exercised by
   a real-model live run.

6. **The sequential-CI rule was honored at integration heads and at R1, not per wave.** `docs/v28/README.md`
   says no wave starts until the previous landing commit has its own pushed green run; the log's own
   table contradicts that for 18 of 24 wave rows (plus the extra 28.23B row), which still read
   `in progress` with `local only` CI. Only Wave 28.0 (`49234907483`), 28.4 (`49422655154`),
   28.18/28.19 (`49936261340`), 28.20/28.21 (`49960243374`) and the R1 tree (`50055656162`) have
   pushed green runs. The release states this honestly in the README preamble ("locally verified in
   progress until the release commit's pushed green CI run measured them"), but the wave table and
   the plan's item 12 ("every wave commit CI-green") are not literally true.

7. **Documentation truth improved but did not reach zero drift.** The tag message and the receipts
   are clean; `doc truth: OK` passes and its gate now catches stale schema claims, false tag-existence
   claims and stale `§2` inventory. What remains is stale *status prose*: the CHANGELOG `0.28.0`
   entry still ends "Release tagging, catalog admission, the live-lab rerun and the plan's sign-off
   checklist remain open" (tagging and the rerun are done) and never mentions the explicit-only
   opt-in fix; `docs/v28/README.md`'s wave-table preamble still says "`28.1` through `28.7` are
   locally verified `in progress` landings; every later wave is `not started`"; the
   implementation log's "release row at the end of this file" does not exist and the log never
   records CI `50055656162` or the tagged receipt; the catalog draft's header comment still tells the
   integrator to replace an all-zero placeholder SHA while `sha` is already the real `405e468…`;
   the plan's twelve sign-off boxes are all still `[ ]`.

| Question | Answer |
|---|---|
| Is there a released artifact? | Yes — annotated tag `v0.28.0` (`0bd773b7…` → `405e468`), pushed and read back on `origin`; **GitHub Release published non-draft**; **no marketplace listing** (no catalog PR). |
| Does the tagged tree pass its own gates? | Yes — CI `50055656162`, eight jobs, all `success` (verified). |
| Is SwarmBench green? | Yes — `46/46` `PASS`, `1185/1185` checks, `production_gaps_open: 0`, `tag_commit = 405e468` (verified from the receipt). |
| Is the real-model live lab green? | Yes — one PASS run on `ee0167b` after a FAIL run and two fix waves; the PASS tree predates R1's opt-in change. |
| Is every planned item implemented? | No — 3 of 4 planned live labs not run; marketplace 34/36; several wave segments deferred (CLI/desktop surfaces, live-provider proofs); plan sign-off not ticked. |
| Is the receipt free of personal data? | Yes for usernames/credentials: zero hits for host paths, `ghp_`/`sk-`/key headers and the host username across both v28 receipts. Nuance: redaction leaves the relative `\AppData\Local\hermes\cache\scratch\…` segment under `<home>`, so Windows layout is inferable (§7.7). |
| Is `0.28.0` "complete"? | No, and the release does not claim it. It is tagged, CI-green, bench-green, live-lab-green once, and honestly bounded. |

---

### 2. Release artifact and commit chain

#### 2.1 The tag

```bash
$ git cat-file -t v0.28.0
tag
$ git rev-parse v0.28.0
0bd773b79ab08fa21d72e27e7b3058561c778071
$ git rev-parse 'v0.28.0^{commit}'
405e468cd3509f5258143f0c9029425f37a91de8
$ git ls-remote --tags origin 'refs/tags/v0.28.0*'
0bd773b79ab08fa21d72e27e7b3058561c778071    refs/tags/v0.28.0
405e468cd3509f5258143f0c9029425f37a91de8    refs/tags/v0.28.0^{}
```

All four lines verified in this review. The object is annotated (tagger and message), the peeled commit
is R1, and the remote holds the same pair — the tag was not recreated locally after the fact.
`git describe --tags --always --dirty` on R1 prints `v0.28.0` (the tagged receipt records that with no
`-dirty` suffix).

The GitHub Release was read back with `gh release view v0.28.0 --json tagName,isDraft,publishedAt,name`:
`isDraft: false`, `publishedAt: 2026-12-17T13:02:00Z`, name `v0.28.0 — All-worlds orchestration engine`.
`gh release list` also lists `v0.27.1` and `v0.27.0`; the v27 completion report's "no GitHub Release"
statement described the artifact at its own evidence cutoff, before those were published.

#### 2.2 Tag message audit

```
hermes-swarm 0.28.0 — all-worlds orchestration engine (Waves 28.0-28.23)

Release commit R1: 405e468cd3509f5258143f0c9029425f37a91de8 on v28-master.
CI: https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162 (8/8 jobs green).
SwarmBench v28: 46/46 PASS, 0 production gaps.
Real-model WSL live lab: PASS (persistent gateway + attached owner client).
Fix: explicit-only opt-in arming (only explicit /swarm or the exact host skill marker).
```

Every sentence reproduces against the tree: R1 SHA, run id and 8/8, 46/46 and zero gaps, the PASS run's
mechanism, and the opt-in change. This is a material improvement over the v27 tag message, which
asserted a persistence bump that never happened and a desktop check count that was wrong. The
`v0.28.0` message makes no claim about completeness, no claim about the 12-item sign-off, and no
schema claim.

#### 2.3 Commit chain to R1

`v28-master` was cut from `d1bdff5` (post-tag docs head of `v27-engine-perfection`). The wave train
runs from Wave 28.0 to the live-lab fixes, then the release integration:

| Stage | Commit(s) | Date | Subject (short) |
|---|---|---|---|
| Wave 28.0 | `d46ab78` + fixes `ef773d4`, `37bc57c`, `c163f11`, `63c94f7` | 12-14 | v27 residuals, harness, CI truth gates |
| Waves 28.1–28.23 | see §3 table | 12-14..17 | plugin SDK … gallery / SwarmBench 46 |
| Surface wiring | `a473add` (merge of `c3a292b`) + `c46adba` | 12-17 | deferred CLI verbs + `hive_review(action='commit')` |
| 28.22, 28.23A | `94e9755`, `056573b` (merges) | 12-17 | marketplace compliance; 12 gallery packs |
| 28.23B bench | `73922fb`, `07d4e32`, `5b39343`, `58bae04` (merges), `3a7876f`, `52fc09e` | 12-17 | rows 16–46, receipts, CI harness fixes |
| Live-lab fixes | `3c918e7` (live-fix1), `57eceb6` (live-fix2), `3541c60`, `ee0167b` | 12-17 | seat binding + resume; lease/config/history; baseline |
| Release lockstep | `0df33c4` ("release(v0.28.0) …"), merged `ed16a94` | 12-17 | version carriers, release docs, pending-live-lab status |
| Live-lab PASS report | `22729d9`, merged `5f521af` | 12-17 | persistent-gateway PASS report |
| **R1** | `c4acfe0` → `a354432` → `91fb7f3` → `3ecfa58` → **`405e468`** | 12-17 | opt-in explicit-only; README truth + import baseline; narrow-header CSS; §2 inventory ×2 |
| **Tag** | annotated `v0.28.0` (object `0bd773b7…`) → `405e468` | 12-17 | GitHub Release published 13:02Z |
| **R2 (post-tag)** | `c9e9470` | 12-17 | release docs, tagged SwarmBench receipt, catalog SHA pin |

Two structural notes a reviewer should hold onto:

- **R1 is a five-commit release commit, not a docs-only one.** The tag sits on the last of five
  commits, the fourth of which (`c4acfe0`) changes runtime arming behaviour and the third of which
  (`91fb7f3`) changes desktop CSS. CI `50055656162` measured the final composition; each intermediate
  commit in R1 has no run of its own. The earlier release-lockstep commit `0df33c4` is *not* tagged and
  carried "pending live-lab status"; it was merged and then superseded by R1.
- **R2 (`c9e9470`) is post-tag content.** The tagged SwarmBench receipt and the catalog SHA pin live
  only in R2, because a receipt cannot contain its own tag commit. A reviewer cloning at `v0.28.0` will
  not find `swarmbench-v0.28.0-405e468.json`; they must read R2 or later. The older
  `swarmbench-v28.23b-46-3a7876f.json` *is* in the tagged tree (label, not a git tag) and is what the
  CHANGELOG still cites (§7.5).

#### 2.4 R1 composition (verified with `git show --shortstat`)

| Commit | Files | +/− | What it changes |
|---|---:|---:|---|
| `c4acfe0` fix(opt-in) | 13 | +308 / −220 | `_hooks/opt_in.py` explicit-only arming; 12 test/scenario files updated |
| `a354432` fix(release) | 2 | +4 / −4 | README "not published" truth; opt-in import baseline |
| `91fb7f3` fix(desktop) | 2 | +2 | hide narrow-header `kbd`/past chrome (280 px overflow) |
| `3ecfa58` docs(architecture) | 1 | +4 / −4 | refresh `§2` inventory for the release |
| **`405e468`** docs(architecture) | 1 | +2 / −2 | regenerate `§2` after the CSS change |

#### 2.5 R2 composition

`c9e9470` touches 14 files (+6,479 / −148): `CHANGELOG.md`, `README.md`, `docs/ARCHITECTURE.md`,
`docs/MARKETPLACE-CHECKLIST.md`, `docs/ROADMAP.md`, `docs/SUPPORT-MATRIX.md`, `docs/SWARMBENCH.md`,
`docs/v28/{IMPLEMENTATION-LOG,LIVE-LAB-WORKFLOW,README,live-lab-report}.md`,
`docs/v28/plugin-catalog-entry.yaml`, `docs/v28/receipts/README.md` and the new
`docs/v28/receipts/swarmbench-v0.28.0-405e468.json` (6,320 lines). The receipt file is the bulk.

---

### 3. v28 scope and the twenty-four-wave map

#### 3.1 What the plan demanded

`V28-MASTER-PLAN.md` sets ten non-negotiable laws (§0.2), a pod table (§0.1), twenty-four ordered waves
and a **twelve-item sign-off checklist** that says "All 12 must be `[x]` before tagging". Checked
against what shipped:

| Plan requirement | Shipped? | Evidence |
|---|---|---|
| Waves 28.0–28.23 landed | **Yes (capability)** | every wave row names a landing commit and a focused test result |
| One wave per landing commit, previous wave's CI green before the next starts | **No, in letter** | 6 of 24 wave rows have their own pushed runs; the rest are `local only` and were measured transitively at integration heads and R1 |
| `SwarmBench v28` 46 rows, redaction-clean | **Yes** | 46/46, 1185/1185, 0 gaps, tagged receipt |
| **4** real-model live labs (SSH/long-horizon, non-code doc craft, pyramid steering, SkillsBench/RSI) | **No — 1 run** | one software lab (Neon Snake) PASS; the other three named labs not run |
| Marketplace `36/36` PASS | **No — 34/36** | rows 30 (stale architecture dossiers) and 33 (no catalog submission) UNVERIFIED |
| `verify_doc_truth.py`, `doctor --ci`, `validate --install-deps`, namespace gate exit 0 | **Yes** | all in CI at R1 |
| Annotated `v0.28.0` tag with a message verified against the tree | **Yes** | tag message audit §2.2 |
| GitHub Release published | **Yes** | non-draft, 2026-12-17T13:02Z |
| Catalog PR opened with a pinned 40-hex SHA | **No** | draft entry pins `405e468…`; no PR, no listing |
| Twelve-item sign-off checklist ticked | **No** | all twelve boxes remain `[ ]` in the plan |
| Zero doc/tag drift | **Mostly** | tag clean; status prose drift remains (§7.5) |

#### 3.2 Wave map (statuses are the log's own unless noted)

| Wave | Theme | Landing commit(s) | CI at its own SHA? | Record status | Headline capability |
|---|---|---|---|---|---|
| **28.0** | v27 residuals, harness, CI truth | `d46ab78` (+4 fix commits to `63c94f7`) | **Yes** `49234907483` 8/8 | `done` | live `MOD-05` caller, `FRIC-03/04/05/07`, `TOOL-06` reaping, `OBS-09` write sites, doc-truth/namespace/3.13/3.14 CI gates |
| **28.1** | Plugin SDK + manifest v2 | `ba49c35` | no (local) | `in progress` | `hermes_yaml`, `open_persistence_reader`, `ctx.register_session_env`, `resolve_agent_cwd`, `conversation_id`, runner on public seams |
| **28.2** | companion bridges | `9951340` | no (local) | `in progress` | quota cache + reset_at wake + 15% verifier reserve; `advanced-delegation` reuse; `ctx.llm`; worktree-clamped ACP |
| **28.3** | `.swarm/` + Topic Spaces | `794c6cd` | no (local) | `in progress` | 3-layer config cascade with hot reload; folderless Topic Spaces; Ghost Mode |
| **28.4** | 3-tier file brain | `3c75d89` (+ fixes to `4c5e4ff`) | **Yes** `49422655154` 8/8 | `done` | single-writer `NORTH_STAR.md` / `PLAN.json`+`FOCUS.md` / workstreams / leases; lease fold-up GC |
| **28.5** | long-horizon focus | `c4e0832` | no (local) | `in progress` | goal recitation, shift handover, zero-progress spin breaker, `0 = unlimited` thresholds |
| **28.6** | Pyramid/Room + concierge | `f892e7d` | no (local) | `in progress` | `pyramid` default, opt-in `room`, `/swarm help|suggest|init|dry-run`, `capabilities` |
| **28.7** | Board 2.0 | `72c2732` | no (local) | `in progress` | `@mentions`, zero-wake `cc:`, `discovery_alert`, huddles, reactions; **schema v10** |
| **28.8** | Orchestration 2.0 | `c8314b3` (merge) | no (local) | `in progress` | coupling-aware scaling, workstreams, contracts, bounty board, shared Turn-0 pack, `@chore`; **schema v11** |
| **28.9** | 12 topologies | `482bd08`, `0dd0fb6` | no (local) | `in progress` | 12 canonical topologies + `CriticalSteps`/`parallel_speedup_factor` telemetry; `/swarm --mode` |
| **28.10** | casting, workflows, dissent | `7cf4a5a` (merge) | no (local) | `in progress` | 5 skeletons, `.swarm/workflows/*.yaml` runner, `blind_round`, protected dissent; **schema v12 columns** |
| **28.11** | 4-posture verification, doc craft | `5930574` (merge) | no (local) | `in progress` | postures, rubrics, `anti_slop`, `forensics`, `prose_math`, stdlib `.xlsx/.docx/.pptx` auditor |
| **28.12** | SE + Direct-SSH devbox | `9a1e204` (merge) | no (local) | `in progress` | `(ssh_host, remote_relpath)` claims, `ControlMaster`, remote evidence, Red-first TDD, PR autopilot, IaC/compose guards |
| **28.13** | wiki + self-healing | `4b7999e` (merge) | no (local) | `in progress` | `.swarm/wiki/` 7 pages, `taste.md`, contradiction alerts, extract cache, apprentice |
| **28.14** | ASI06 + ASI04 security | `dc4e8bf` (merge) | no (local) | `in progress` | origin trust tiers/fencing, `.swarmpack` quarantine, pre-flight cost shield |
| **28.15** | anti-entropy hygiene | `03643a4` (merge) | no (local) | `in progress` | typo canonicalizer, horizon guard, keyed-slot compaction, repo janitor, hygiene doctor, ref fsck |
| **28.16** | Steward Guild RSI | `b067490` (merge) | no (local) | `in progress` | 6 `@warden`-governed roles, ≤3% budget, 3-run canary auto-revert, `rsi_mutations`; **schema v12 table (25 tables)** |
| **28.17** | SkillsBench L3 + eval | `9061b65` (merge) | no (local) | `in progress` | L3 linter/export, top-2 router, crystallizer, paired ablation receipts, promotion gate |
| **28.18** | AX v2 / tools v2 / skills v2 / middleware | `84cc8a7`, `80fa5c3` | **Yes** `49936261340` 8/8 | `done` | 6 seat composers, Active Seat Capsule, 1-turn compound submit, `request_helper`, Loose-In v2, `tool_request` middleware, outbox staging, log distillation, `ctx.register_skill` |
| **28.19** | Radix 3-strata prefix | `4f0f76a` (merge) | **Yes** `49936261340` | `done` | Strata 0/1/2 prompt prefix, canonical schema digest, provider-gated cache affinity, prefix telemetry |
| **28.20** | zero-fatigue review UX | `61b1ff2` (merge) | **Yes** `49960243374` 8/8 | `done` | anti-gold-plating gate, attention zones, diff workbench, outbox tray, `/swarm undo --external` |
| **28.21** | native single-user surfaces | `3edaffc`, `3b2a185` | **Yes** `49960243374` | `done` | `GET /ui`, gateway cards, 8-hook Kanban, watchtowers, sandbox backends, cross-profile lock, `en`/`ar` RTL, a11y |
| **Surface** | deferred CLI verbs + review commit | `a473add` + `c46adba` | measured by R1 | `done` | 11 deferred `/swarm` verbs wired; `hive_review(action='commit')` + Round-2 flip justification; schema enum fix |
| **28.22** | marketplace compliance | `94e9755` (merge) | no (local) | `in progress` | manifest middleware, doc-truth/doctor/validate gates, lifecycle install, catalog draft, checklist 34/36 |
| **28.23** | packs + bench + release | `056573b` (packs), `3a7876f`/`52fc09e` (bench) | measured by R1 | `in progress` | 12 gallery packs; 46-row registry; release `0.28.0` |
| **28.23B** | bench registry + live lab | `3a7876f`, `52fc09e`, `3c918e7`, `57eceb6` | measured by R1 | `in progress` | rows 16–46 registered, receipts archived, live-lab PASS |

The order was respected as a merge order: each wave branch was merged with `--no-ff` onto `v28-master`
only after the previous wave's pod branch. The one invariant that is soft is the CI rule in §3.1: "no
wave starts until the previous wave's landing commit has its own pushed green CI run" was not applied
to the intermediate waves, which were locally verified against a clean baseline worktree and then
measured by the integration runs and by R1.

---

### 4. What shipped, grouped by subsystem

This section is a capability summary, not a line-by-line audit; the authoritative per-wave records are
in [`IMPLEMENTATION-LOG.md`](../v28/IMPLEMENTATION-LOG.md). Every bullet names the module family and
the deferred segment where the wave's own record names one.

#### 4.1 Substrate, SDK, config and spaces (28.0–28.3, 28.6)

- **28.0 closed the v27 residual set.** `MOD-05` now has a live caller
  (`_runner/child_turn._submit_persistent_child_turn` → `context_overflow_recovery` →
  `_pause_for_context_overflow`), so a `ContextWindowExceeded` turn parks/splits instead of burning an
  attempt. `FRIC-04` shares one turn-scoped one-shot arm between `hive_submit` and `_on_pre_verify`;
  `FRIC-03` resets the loop-entropy streak on a landed write for that session only; `FRIC-07` coalesces
  cross-sender coordinator wakes over 1.5 s without swallowing priority directives; `TOOL-06` reaps a
  leased-port dev server before releasing the lease at retire and scope close (matching on leased
  ports, not lane identity); `OBS-09` adds write sites for `time_to_first_edit_ms`,
  `wasted_turn_ratio`, `evidence_substituted_by_verdict`. `HARN-01/02` stop `candidate_tree` from
  copying pytest temp roots and remove the `threading.Timer._is_stopped` probe; `CI-01` makes the
  namespace gate a real `9 + 7, 0 collisions` check; `DOC-01` adds `verify_doc_truth.py`.
- **28.1 moved the runner onto public seams**: manifest v2, `hermes_yaml`, `open_persistence_reader`,
  `ctx.register_session_env`, `resolve_agent_cwd`, `conversation_id` bindings, no `Popen.__init__` or
  core monkeypatching. `provides_locales` and installer-only command/skill keys were deferred here and
  the locale work landed in 28.21A/B (see the unresolved host locale-key warning in §7.2).
- **28.2** added optional integration with the quota plugin (cache + `reset_at + 60 s` wake, 15% verifier
  reserve), opt-in `advanced-delegation` route/profile reuse, `ctx.llm` micro-calls and a
  worktree-clamped `agent.acp_client`.
- **28.3** added the `.swarm/` layout, the `Global → Project → Run` config cascade with mtime hot
  reload, folderless Topic Spaces (new additive table in `session_lineage.db`, `LINEAGE_SCHEMA_VERSION`
  stays 2) and Ghost Mode (`hidden_in_bus`, zero files in `project_root`).
- **28.6** made `pyramid` the default human interaction mode, `room` opt-in, and added the Primary
  concierge (`/swarm help|suggest|init|dry-run` via `ctx.ask_choice`,
  `hive_scope(action='capabilities')`, `_policies/feature_catalog.py`). Residual recorded: dashboard
  room mode lacks `project_root` resolution.

#### 4.2 Mind, board and orchestration (28.4, 28.5, 28.7–28.10)

- **28.4** shipped the three-tier file brain (`_brain/*`): single-writer `NORTH_STAR.md`
  (Primary), `PLAN.json`+`FOCUS.md` (coordinator), `workstreams/<ws>/` (leads), `leases/<step>/`
  (workers), stateless helpers with no lease dirs, and lease fold-up at `scope_close` leaving no dead
  lease directories. Wired into scope open/close, spawn/`child_turn`/`wake_steer` env, submit fold-up,
  Desktop Brain row.
- **28.5** added recency-window goal recitation, spill/compaction triggers, `HANDOVER.md` + `ledger.json`
  shift handover, deterministic shift-start packet, identical-tuple spin breaker and a checklist
  early-victory gate; every threshold passes through `0 = unlimited`.
- **28.7** is Board 2.0: inter-agent `@mention` bus with zero-wake `cc:`, mid-turn `discovery_alert`
  steer, 2-agent side huddles (`huddle_max_turns`, default 4, 0 unlimited), zero-token reactions,
  scoped channels/workstream subscriptions, Posted/Delivered/Acted delivery state, reaction-only
  watermark invalidation, `/swarm wrap`; additive schema **v10** (`message_reactions` + message
  columns).
- **28.8** is Orchestration 2.0: coupling-aware scaling, first-class workstreams (**schema v11**),
  contracts, bounty racing, shared Turn-0 context pack, `@chore` pit crew, partial harvest; wired into
  commands, outer loop, packet, board projection, routes and the desktop workstreams panel.
- **28.9** moved orchestration onto twelve canonical topologies (`_protocols/topologies.py`,
  `magentic_ledger.py`) with `CriticalSteps`/`parallel_speedup_factor` telemetry, `/swarm --mode` and a
  graph-timeline board projection.
- **28.10** added dynamic role casting over five immutable skeletons, a universal `.swarm/workflows/*.yaml`
  runner, commit-before-read `blind_round` and protected-minority dissent; additive `reviews` columns
  carried into the final schema v12.

#### 4.3 Verification, document craft, SE and security (28.11–28.17)

- **28.11** added four verification postures, co-evolving rubrics, `anti_slop`, `forensics`,
  `prose_math`, a pure-stdlib `.xlsx`/`.docx`/`.pptx` auditor and a voice distiller, registered as
  oracles through `_oracles/builtins.py`.
- **28.12** added `_devops/` (`ssh_devbox`, `iac_guard`, `container_lease`) and `_se/`
  (`symbol_graph`, `tdd_gate`, `pr_autopilot`) plus seven `skills/swarm/workflows/*.yaml` recipes.
- **28.13** added `_spaces/wiki.py` (locked seven-page `.swarm/wiki/`, `taste.md`) and
  `_spaces/apprentice.py` (contradiction alerts, extract cache, mid-flight recruitment, orthogonal
  pivot, silent apprentice).
- **28.14** added `ASI06` origin trust tiers/fencing for durable memory, `.swarmpack`/`.swarm/tools/*`
  scanner-quarantine-approval (`ASI04`), playbook untrusted-rule quarantine, and a pre-flight cost
  projection/confirm hit.
- **28.15** added `_hygiene/` (canonicalizer, horizon filter, keyed-slot compactor, repo janitor,
  health doctor, ref fsck).
- **28.16** added the Steward Guild: six `@warden`-governed RSI roles off the critical path, `<= 3%`
  budget share, 3-run canary auto-revert, and the `rsi_mutations` table — **schema v12**, 25 tables in
  `ALL_TABLES`.
- **28.17** added SkillsBench L3 linter/export, top-2 skill router, crystallizer and paired
  skill/mode ablation receipts with a promotion gate.

#### 4.4 Agent experience, prefix sharing, review, surfaces (28.18–28.21)

- **28.18A/B** shipped six seat packet composers, the compaction-proof Active Seat Capsule, 1-turn
  compound `hive_submit`, `request_helper`, Loose-In v2 coercion with `fix_example` errors,
  `tool_request` middleware (pre-guardrail path virtualization, role-as-tool repair, bounded trace),
  Outbox staging of mutating IaC terminal calls, `>12 KB → ≤3 KB` terminal log distillation, read-only
  namespaced `ctx.register_skill` skills v2 with ten reference cards, and post-compaction capsule restore.
  The tool surface stays exactly nine `hive_*` tools.
- **28.19** shipped the Radix 3-strata prefix (`Stratum 0` canonical tool schema + base system,
  `Stratum 1` shared pinned/north-star/Turn-0 pack free of volatile bytes, `Stratum 2` agent tail),
  canonical schema digest (`RADIX_SCHEMA_VERSION = 1`), provider-gated sticky cache-affinity hint,
  warm-teammate preference, and `cross_agent_prefix_share_pct` / `prefill_tokens_saved` telemetry.
  Deferred: live provider/model prefix-cache execution and backend-measured savings.
- **28.20** shipped the anti-gold-plating gate + attention-zone receipt, interactive diff workbench,
  visual outbox tray and `/swarm undo --external`. The desktop `inline-edit` action is backed by the
  owner-authenticated `/say` route; the standalone `POST /artifact/inline-edit` route is **not mounted**
  in `plugin_api.py` (§7.2).
- **28.21A/B/C** shipped the authenticated standalone `GET /ui` shell, scoped messaging cards, 8-hook
  Kanban sync, `/blueprint` watchtowers, sandbox burst backends, cross-profile repo lock, RPC/CLI
  wiring, `en`/`ar` RTL locale packs, lazy tabs, keyboard a11y and live settings reload. Locale packs
  parse with 24 matching keys; a host-side locale-key warning remains (§7.2). One test skips locally
  because the host cron blueprint catalog is not importable.

#### 4.5 Marketplace, gallery, bench and release (28.22–28.23, surface wiring)

- **28.22** added `verify_doc_truth.py` to CI, `check_tool_namespaces.py --theirs` with a static bridge
  fixture, blocking `doctor --ci` and `validate --install-deps` in `host-doctor`, a 3-OS clean-profile
  lifecycle gate, `scripts/install.py --lifecycle`, the catalog draft, and the 36-row marketplace
  checklist (34 PASS / 2 UNVERIFIED).
- **28.23A** shipped twelve editable gallery packs under `packages/plugin/packs/` with `packs/README.md`.
- **28.23B** registered all 46 SwarmBench scenarios (`MAX_SCENARIO = 46`), archived the v28 receipts,
  fixed three Linux/macOS-only harness failures, and ran the live lab (FAIL → fixes → PASS).
- **Surface wiring** (`a473add` + `c46adba`) closed the deferred CLI verbs named by the wave rows:
  `/swarm split`, `watch-pr`, `save-workflow`, `hygiene`, `learn-voice`, `crystallize`, `eval`,
  `onboard`, `import-memory`, `evolution`, `/swarm undo --external`, plus
  `hive_review(action='commit')`, `blind_round`/`protected_dissent` open parameters and Round-2 flip
  justification. That is why "deferred surface wiring" is now **mostly** closed; what remains is
  enumerated in §7.2.

---

### 5. Verification evidence

#### 5.1 The tagged run, job by job (verified in this review)

`gh run view 50055656162 --json headSha,conclusion,jobs` → `headSha` `405e468…`, conclusion `success`,
8 jobs. Counts read from the run log, not from the prose:

| Job | Evidence printed | Verified |
|---|---|---|
| `ubuntu-latest · python 3.11` | `2223 passed, 33 skipped, 1 warning in 239.52s`; desktop SSR `138` `ok` lines; namespace gate `OK disjoint — 9 + 7 tools, 0 collisions` | ✅ |
| `ubuntu-latest · python 3.13` | `2223 passed, 33 skipped` in 341.60 s | ✅ |
| `ubuntu-latest · python 3.14` | `2223 passed, 33 skipped` in 367.44 s | ✅ |
| `macos-latest · python 3.11` | `2224 passed, 32 skipped` in 567.55 s | ✅ |
| `windows-latest · python 3.11` | `2231 passed, 25 skipped` in 896.58 s | ✅ |
| collection | `2256 tests collected` | ✅ |
| `desktop browser · ubuntu-latest` | `135` `ok` lines then `ALL BROWSER VERIFICATION CHECKS PASSED` | ✅ counted |
| `host doctor · ubuntu-latest` | `OK: runtime discovery, manifest parsing, import, and registration passed`; `registrations: 9 tool(s), 29 hook(s)`; negative fixture present; `validate --install-deps` | ✅ |
| `docs consistency · ubuntu-latest` | `canonical version: 0.28.0 (desktop: 0.28.0)`; `docs consistency: OK`; `doc truth: OK (schema versions, tag claims and the §2 inventory all match this tree)`; collected `2256` | ✅ |
| install + verify (in matrix jobs) | `verify: OK (version=0.28.0, files=298, skills=['swarm', 'swarm-cooperation'])`; clean-profile lifecycle `ci-lifecycle-home` on Linux/macOS/Windows | ✅ |

Arithmetic reconciliation: `2223 + 33 = 2256`, `2224 + 32 = 2256`, `2231 + 25 = 2256`. The collected
count matches all three skip deltas, which is the strongest single signal that the numbers are real
rather than transcribed.

The earlier green wave/ integration runs were also read back:

| Run | SHA | Jobs | Result |
|---|---|---:|---|
| [`49234907483`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49234907483) | `63c94f7` | 8 | 8/8 success — Wave 28.0 |
| [`49422655154`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49422655154) | `4c5e4ff` | 8 | 8/8 success — Wave 28.4 |
| [`49936261340`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49936261340) | `2b830a2` | 8 | 8/8 success — Waves 28.18/28.19 |
| [`49960243374`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49960243374) | `76d9230` | 8 | 8/8 success — Waves 28.20/28.21 |
| [`50055656162`](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50055656162) | **`405e468`** | **8** | **8/8 success — the tagged tree (R1)** |

Red runs that found real defects (recorded in the log, spot-read): `49218382833` (shallow-checkout
inventory stamp), `49221541466` (3.14 `wake_count` race assertion), `49224673537` (lying
`roster_released` flag), `49227651015` (macOS async WAL snapshot), `49880339244` (Turn-0 pack leaked
into a blinded packet), `49930990049` (macOS empty Turn-0 pack; Windows workstream `created_ts` tie),
`49993847699` (escaped-newline POSIX redaction; process-global first-edit LRU). Each was fixed with a
regression test; the last is a test-harness isolation fix, not a production change.

#### 5.2 SwarmBench receipt audit (verified in this review)

`docs/v28/receipts/swarmbench-v0.28.0-405e468.json`:

| Field | Value |
|---|---|
| `tag` | `v0.28.0` |
| `tag_commit` | `405e468cd3509f5258143f0c9029425f37a91de8` |
| `commit` | same SHA |
| `git_describe` | `v0.28.0` (no `-dirty`) |
| `generated_at` | `2026-12-17T13:48:51Z` |
| `host` | `{"platform": "win32", "python": "3.11.15"}` |
| `suite` | `scenarios_total: 46, passed: 46, failed: 0, all_passed: true, production_gaps_open: 0`, `plan_rows_covered: [1..46]` |
| `rows` | 46, every `status: PASS` |
| checks | `1185 / 1185` passed (18, 18, 14, 19, 15, 10, 21, 15, 19, 14, 41, 28, 31, 26, 27, 40, 28, 31, 37, 33, 32, 26, 20, 24, 18, 37, 27, 32, 20, 27, 23, 20, 27, 25, 22, 16, 32, 42, 29, 32, 37, 25, 34, 30, 21, 22) |
| `production_gaps` | `[]` on **every** row |
| `records` | 46 embedded, each with `swarmbench.redaction = {"version": 1, "home": "<home>", "temp": "<tmp>", "user": "<user>"}` |

The tag_commit being non-empty and equal to `commit` is what distinguishes this receipt from the
pre-tag one (`swarmbench-v28.23b-46-3a7876f.json`, `tag_commit: ""`). Both are kept: the pre-tag
receipt is proof of the bench-pod integration tree; the tagged receipt is proof of the tagged tree.
Rows 1–15 keep their v27 counts, so the v27 evidence claims remain comparable; rows 16–46 map one to
one to Waves 28.0–28.22 (§4 scenario modules).

#### 5.3 Desktop (verified locally and from CI)

| Gate | Where it runs | Result |
|---|---|---|
| Bundle build | matrix (3 OSes) + browser job | `32` ES modules (was 29), `node --check OK`; `PLUGIN_VERSION_FALLBACK = '0.28.0'` (verified locally) |
| SSR surface contract | matrix (3 OSes, 5 jobs) | `138` `ok` checks per job, `12` naming `LaneDetail` (verified in CI log and by running `surface.test.mjs` locally: `138` / `12` / `ALL CHECKS PASSED`) |
| Headless Chromium | `desktop-browser`, ubuntu only | `135` `ok` lines, `ALL BROWSER VERIFICATION CHECKS PASSED` (verified from CI log) |

The 280 px narrow-header overflow check is intermittently flaky on the local Windows host (reproduces
on the baseline tree; passes on retry). That is a harness-stability note, not a regression; the fix
`91fb7f3` removed the chrome that triggered it.

#### 5.4 Install, doctor and lifecycle

Run inside throwaway `HERMES_HOME`s in CI, never against the primary install:

```
verify: OK (home=…/ci-lifecycle-home, version=0.28.0, files=298, skills=['swarm', 'swarm-cooperation'])
OK: runtime discovery, manifest parsing, import, and registration passed
registrations: 9 tool(s), 29 hook(s)
```

`host-doctor` still runs a **negative fixture** (injects an unknown hook into a copied manifest and
fails if the doctor accepts it) and `validate --install-deps`; the clean-profile lifecycle installs,
verifies, enables, configures, updates, removes and uninstalls, while asserting `plugin-data/` survives.

#### 5.5 The live-lab gate: FAIL → fixes → PASS

This is the most consequential evidence in the release because it is the only real-model, end-to-end
proof. It is also the only one where the first attempt failed.

**First run — `20261217T053425Z`, tree `4f90dda`, FAIL.** The builder produced a working
`37,605`-byte `index.html` (sha256 `e6ab3ceb…`), yet the swarm never completed. Four P1s:

1. **Seat never bound to its scope.** Roster kept a placeholder `child_session`
   (`spawning:sw-e523bfcb03:1:16744f49`) while the real subagent session id differed; the seat's
   `hive_*` calls returned `{"ok": false, "error": "no active scope for this session", "error_code": "no_scope"}`.
2. **No step transitions.** Both steps stayed `pending`, no verdict, no messages after the initial
   three; `/swarm status` in a later session said "No swarm is running in this chat yet."
3. **Coordinator ended while its seat ran** (`finish_reason=stop`) and nothing resumed it on seat
   progress; the swarm was abandoned after two injections.
4. **The auto-started gateway exited on its 600 s idle timer** while the builder was mid-verify:
   `Gateway stopped (total teardown 0.16s)`.

Plus P2/P3s: scripted `stream-json` returns two JSONL lines only; multi-minute model stalls (one call
at 582.2 s after a `Stream drop … Broken pipe`); 30+ `Rejected config path 'plugins.hermes-swarm.config'`
warnings per run; a transient `429`.

**Fixes — `3c918e7` (live-fix1) and `57eceb6` (live-fix2).** live-fix1 binds live seat sessions to
their swarm scope (`_bus/roster.py`, `_hooks/lifecycle.py`, `_hooks/session_maps.py`, `_runner/spawn.py`)
and resumes the coordinator on seat progress (`_runner/child_turn.py`, `_runner/wake_steer.py`).
live-fix2 adds the plugin-side gateway active-work lease heartbeat (`_watchdog/service.py`), the
config-path adapter (`_hooks/config.py`) and live history/archive counts (`_bus/archive.py`,
`_hooks/state.py`, `_tools/scope.py`). Both were cherry-picked onto `v28-master` with zero conflicts;
8 new tests (`test_v28_livefix1_binding_resume.py` + `test_v28_livefix2_gateway_config_history.py`)
pass; an import-baseline refresh (`3541c60`) followed.

**Rerun — `20261217T101227Z`, tree `ee0167b`, PASS.** Same Snake-game task, persistent manual gateway
(`hermes gateway run --listen 127.0.0.1:19119 --accept-hooks`, no `--idle-exit`, uptime 1,878 s ≈ 31.3 min
through the run) plus an interactive client attached to the owner session. Timeline: scope
`sw-6c51d4fec3` opened at 10:15:22; builder wrote `index.html` (23,596 bytes) and 11 artifacts, ran
headless-Chromium checks, called `hive_submit` at 10:35:30; the first resumption attempt was refused
because the scripted client had exited; after the interactive client attached at 10:37:33, resumption
was admitted at 10:38:35 and the verifier seat spawned; verifier submitted **PASS**
(`kind=verdict`, `verdict_of_step=1`, re-ran the suite at 63/63) at 10:41:42; coordinator resumed at
10:41:50 and returned the deliverable; scope closed with `verified=true`. Final counters:
`steps=3, pending=0, active=0, members=2, verdicts=1, artifacts=22, messages=8`; `0` `no_scope`
lines; `0` config-path rejections; deliverable sha256 `d99aa81a…` matches artifact #7; `external_refs=0`.

**What the PASS does and does not prove.** It proves the plugin, the installed skill, the gateway,
seat binding, step transitions, independent verification, coordinator resumption and close all work
on a real model route in an isolated home for one software task. It used a documented harness
(persistent gateway + attached client) because the auto-started gateway's idle exit cannot see
plugin-side active work; the host-level boundary is open (§7.1). The report also names P2 residuals:
the attached-session requirement for keyless injection, a verifier persistent-resume route
re-resolution failure that recovered by running a new verification step (`verify-builder-1`), a
`stale_owner` submit retry, provider stalls (241.4 s, 215.4 s, 109.0 s calls; two 121 s
`vision_analyze` timeouts), and no retry within the ~3-minute resumption gap. And critically, the
PASS tree `ee0167b` is **before** R1's opt-in arming change and narrow-header CSS (§1 finding 5).

#### 5.6 Docs gates (verified in this review)

- `python scripts/verify_doc_truth.py` → exit `0`, `doc truth: OK` (schema claims, tag claims, `§2`
  inventory all match this tree).
- `pytest packages/plugin/tests/test_v28_00_v27_residuals.py::test_doc_truth_gate_is_true_on_this_tree`
  → `1 passed` locally (Python 3.14.9, pytest 9.2.0).
- `node packages/desktop/tests/surface.test.mjs` → `138` `ok`, `ALL CHECKS PASSED`.
- Manifest/contract counts: `0.28.0`, `9` tools, `29` hooks, `6` commands, `2` skills; schema
  `12` / `2`, `25` tables (verified locally).
- The doc-truth gate now fails on a stale `SCHEMA_VERSION` claim, a tag claimed missing while
  `git tag -l` lists it, a stale `§2` inventory, and a fabricated inventory stamp (proven by its own
  tests, including a `--depth 1` clone fixture). It still cannot detect stale *status prose* — which
  is exactly the class of defect that remains (§7.5).

#### 5.7 What CI does **not** cover

| Gap | Consequence |
|---|---|
| Per-wave CI at the landing SHA | 18 of 24 wave rows (and the extra 28.23B row) have no pushed run at their own commit; local baseline-vs-head full-suite comparisons are the recorded evidence, and the integration runs + R1 include them transitively. |
| Wave local suite failures | Recorded full-suite runs on this host carry 24–30 pre-existing host failures (MSYS shell/git probes, temp ACL, `ruamel`, suite-order interactions). Each entry names a baseline comparison; I did not re-run those suites. |
| Real-model coverage beyond one lab | Multi-lane/worktree contention, desktop cockpit in the live profile, gateway HTTP API (401 without the internal dashboard token), budgets/approvals, all 12 topologies, SSH devbox, document craft and RSI are not exercised by a real-model run. |
| Chromium layout outside Linux | `desktop-browser` is ubuntu-only; the cross-OS gate is the SSR contract. |
| Marketplace live CLI test | One test skips locally when `hermes` is not on PATH; the live doctor/validate gates run in CI `host-doctor`. |
| Host locale-key warning | A host-side warning from locale packs is recorded as unreconciled. |

---

### 6. Opt-in and security changes

#### 6.1 Explicit-only arming (`c4acfe0`, cherry-pick of pod `59b619f`)

This is the one behaviour change in the release commit, and it is a policy reversal worth reading
carefully.

**Before:** Wave 28.0's `FRIC-05` (a v27-deferred item) widened the opt-in classifier so natural launch
phrasings and hyphenated package names were handled correctly; the Wave 28.0 record carried a
30-phrase corpus asserting arming on launch phrasings and non-arming on `swarm-*` package ids
(`test_fric05_*`).

**After:** only two things arm Vision-Only Primary:
1. `/swarm` at the start of the user body, **excluding** the sub-commands `status`, `help`, `off`,
   `disarm`, `suspend`, `resume`;
2. the exact host marker `The user has invoked the 'swarm' skill`.

Generic launch prefixes and natural-language launch matching are removed from `_hooks/opt_in.py`
(+10 / −85 lines). Unchanged: `/swarm off` disarm, slash re-arm, composer paste of `/swarm`, memory
frame handling and history opt-out safety. Thirteen files changed, twelve of them tests/scenarios:
`test_opt_in_isolation.py`, `test_v13_dynamic_session_isolation.py`, `test_v22_wave1.py`,
`test_v23_production_hardening.py`, `test_v24_guard_hardening.py`, `test_v25_cold_compaction_alias.py`,
`test_v25_cold_disarm.py`, `test_v25_cold_phrase_corpus.py`, `test_v25_plugin_only_core.py`,
`test_v25_residual_fixes.py`, `test_v28_00_v27_residuals.py` and SwarmBench row
`s16_wave280_residual_closure.py`. The tagged receipt was regenerated after the change and row 16 is
`40/40` with zero gaps, so the explicit-only policy is measured at the tag.

**Why it is defensible.** Arming swarm mode on prose such as "use a swarm" / "start a swarm" in an
unrelated chat is a real safety hazard: the plugin changes the Primary's identity, tool gating and
delegation behaviour mid-conversation. Explicit-only is the conservative default and matches the
project's "dormant on simple chats" promise. It also removes the widening heuristic that v27 flagged
as a false-negative problem (`FRIC-05`).

**What a reviewer should ask.** The release reports the change in the tag message and README but not
in the CHANGELOG entry (§7.5), and the live-lab PASS tree predates it. SwarmBench row 16 covers the
policy deterministically; a five-minute real-model smoke of `/swarm <goal>` on the tagged tree would
close the gap. Also, the user-facing cost — a chat that used to arm on "start a swarm" now silently
stays cold — may warrant a one-line hint rather than a silent no-op (see §9, Q6).

#### 6.2 Security items that shipped

| Item | Wave | Behaviour |
|---|---|---|
| **ASI06 memory trust tiers** | 28.14 | Memory artifacts carry an origin trust tier; untrusted-external data is fenced and blocked from `PINNED.md`, `NORTH_STAR.md`, `taste.md` and `playbooks.db`; behavioral write guards in `_spaces/wiki.py`. |
| **ASI04 `.swarmpack` quarantine** | 28.14 | `.swarmpack` / `.swarm/tools/*` scanner, quarantine and approval before use; playbook untrusted-rule quarantine. |
| **Pre-flight cost shield** | 28.14 | `_hooks/telemetry_budget.py` projects cost and prompts for confirmation above `confirm_above_usd` (launch-hook wiring deferred, §7.2). |
| **CI truth gates** | 28.0, 28.22 | `verify_doc_truth.py` (schema/tag/§2), namespace gate with a static bridge fixture and a fail-on-`SKIP` policy, blocking `doctor --ci` and `validate --install-deps`, clean-profile lifecycle, negative doctor fixture. |
| **Explicit-only opt-in** | R1 | Above. |

#### 6.3 Plugin-only invariants — verified at the surface

| Check | Result |
|---|---|
| `hermes-agent` core edits | None (plugin copied into `$HERMES_HOME`) |
| `antigravity-hermes-bridge` coupling | None; bridge appears only as the counter-party of the namespace gate, now installed as a fixture so the check is not skipped |
| Public tools | `9` — `hive_scope`, `hive_spawn`, `hive_post`, `hive_inbox`, `hive_memory`, `hive_artifact`, `hive_task`, `hive_review`, `hive_submit` |
| Hooks / commands / skills / middleware | `29` / `6` / `2` / `1` (verified in manifest; CI doctor prints 9 tools, 29 hooks) |
| Board API | `"v": 3`, additive keys only |
| Persistence | `SCHEMA_VERSION = 12`, `LINEAGE_SCHEMA_VERSION = 2`, `25` tables — v10 in 28.7, v11 in 28.8, v12 in 28.10/28.16; no schema claim in the tag message |
| Monkeypatching | No `Popen.__init__` or core monkeypatch; `private_core_import` baseline test refreshed for the live-fix1 seam |

No tenth tool, no hook removal, no non-additive schema change.

#### 6.4 What is *not* a security review

This release has **no third-party security audit** and claims none. The `ASI06`/`ASI04` work is a
memory-trust and pack-quarantine feature set, and the receipts scan below is a privacy check on
committed artifacts, not a vulnerability assessment. A consultant should not read this section as
"audited".

#### 6.5 Receipt sanitisation — verified, with a nuance

Both v28 receipts carry `swarmbench.redaction = {"version": 1, "home": "<home>", "temp": "<tmp>", "user": "<user>"}`
on all 46 embedded records. I scanned both JSON files for `C:\Users`, `C:/Users`, `/home/`, `/Users/`,
`AppData`, `pytest-of-`, `ghp_`, `sk-`, `BEGIN PRIVATE` and the host username:

- **Zero hits** for host path roots, credential prefixes, private-key headers and the username.
- **`AppData` survives** under the redacted home: `<home>\AppData\Local\hermes\cache\scratch\…`
  (7 occurrences in the tagged receipt, 3 in the pre-tag receipt). That is generic Windows layout, not
  personal data, but it is a difference from the v27 claim that the archive carries no `AppData`
  segment, and it means a receipt is not fully host-OS-agnostic. The `sk-` false positive fixed in
  row 32 (`task-1` → `job-1`) is gone.

---

### 7. Deferrals, residuals and claims that do not survive read-back

#### 7.1 Host gateway idle boundary (open, host-dependent)

`_watchdog/service.py` records an advisory plugin-side active-work lease (`active-work-lease.json`,
TTL default 180 s). Hermes 1.0.x's `gateway/run_idle_exit.py::busy_reason()` holds an auto-started
gateway only for host-owned signals, and `PluginContext` exposes no public active-work lease or
keepalive API, so the idle probe cannot yet see a live swarm seat. The lease is status/support
visibility until the host adds a public seam. The live-lab PASS therefore used a manual persistent
gateway (no `--idle-exit`) **plus** an attached local client, because keyless plugin injection also
requires the owner local session to be live. This is a real limitation for out-of-the-box
`hermes chat` use: a user who launches `/swarm` and closes the window can still lose the run to the
600 s idle timer on the auto-started gateway.

#### 7.2 Deferred surface wiring — now mostly closed, and what remains

`a473add` (`c3a292b` + `c46adba`) wired the deferred CLI verbs: `/swarm split`, `watch-pr`,
`save-workflow`, `hygiene`, `learn-voice`, `crystallize`, `eval`, `onboard`, `import-memory`,
`evolution`, `/swarm undo --external`, plus `hive_review(action='commit')`,
`blind_round`/`protected_dissent` parameters and Round-2 flip justification. That closes the CLI
half of the deferrals named in waves 28.10–28.17. What is *still* deferred, by the wave records:

| Area | Remaining deferral |
|---|---|
| 28.8 | contract/bounty command surfaces beyond the harness and live-lab evidence |
| 28.9 | real-model live-lab proof across all 12 topologies |
| 28.10 | runner/CLI/desktop surfaces for `.swarm/workflows/*.yaml`, casting personas, dissent receipts (engine cores exported) |
| 28.11 | command/tool/UI surfaces for postures, rubrics and forensics cards |
| 28.12 | command/tool/hook wiring for the SSH devbox loop, TDD gate, PR autopilot, Docker/IaC lease surfaces |
| 28.13 | wiring into `_runner/outer_loop.py`, `_bus/autonomic.py`, commands and desktop |
| 28.14 | `preflight_spend_shield` launch-hook wiring; `/swarm` pack-approval/trust surfaces |
| 28.15 | close-time janitor hook and live memory-guard wiring (the `/swarm hygiene` command itself is wired) |
| 28.16 | `dispatcher` scope-close/plugin-hook registration; CLI/desktop steward proposal surfaces |
| 28.18B | CLI/desktop surfaces for middleware/outbox/skills; visual Outbox tray landed in 28.20 |
| 28.19 | live provider/model prefix-cache execution and backend-measured latency/token savings; CLI for prefix telemetry |
| 28.20 | standalone `POST /artifact/inline-edit` route not mounted in `plugin_api.py` (the `/say` `inline_edit` action backs the desktop caller) |
| 28.21 | host-side locale-key warning unreconciled; one local skip when the host cron blueprint catalog is not importable; dashboard room mode lacks `project_root` resolution |

This table is the honest reading of "deferred surface wiring now mostly closed": the `/swarm` command
surface is closed; the *runner hooks and desktop surfaces* for several waves are still exported cores
with tests but no live hook.

#### 7.3 Real-model live labs — one of four planned

The plan's Wave 28.23 asked for four labs: (1) Direct-SSH / long-horizon engineering, (2) non-code
document craft (`.xlsx` + `.html` with citations), (3) multi-workstream pyramid steering with cockpit
review, (4) SkillsBench `/swarm eval` + Steward RSI. What ran is one software lab (Snake game).
Not proven in a live model run: any SSH devbox flow, document/office craft, multi-workstream pyramid
steering, cockpit diff/edit/undo in a live profile, `/swarm eval` ablation, Steward RSI, multi-lane
worktrees and claim contention, budgets/approval flow, workstreams, and the gateway HTTP API (the
listener returned `401` without the per-start dashboard token; the board document was built read-only
via the plugin's `state_payload` instead).

#### 7.4 Marketplace rows — 34/36

`docs/MARKETPLACE-CHECKLIST.md` ends `PASS 34 / UNVERIFIED 2 / Total 36`. The two:
- **Row 30 (architecture dossiers regenerated):** `docs/architecture/01–06` are v23/v24 dossiers;
  `file:line` pointers were not regenerated against the v28 tree (v28 docs live in `docs/v28/`). The
  `verify_doc_truth.py` run also skips them as old-release snapshots.
- **Row 33 (marketplace listing):** GitHub Release exists; catalog draft carries `version: "0.28.0"`,
  `sha: "405e468…"` and the Rule 13 disclosure; **no catalog PR and no listing**.

#### 7.5 Claims that do not survive read-back

| # | Claim | Where it appears | Measured reality | Severity |
|---|---|---|---|---|
| **D1** | "Release tagging, catalog admission, the live-lab rerun and the plan's sign-off checklist remain open." | `CHANGELOG.md` `[0.28.0]` closing sentence (lines 104–105) | Tagging is done (`v0.28.0` → `405e468`), the GitHub Release is published and the live-lab rerun is PASS. Only catalog admission and the sign-off checklist are open. The entry also never mentions the explicit-only opt-in fix (`c4acfe0`). | **Medium** — live release document says the release isn't tagged |
| **D2** | "`28.1` through `28.7` are locally verified `in progress` landings; every later wave is `not started`." + wave rows `in progress` | [`docs/v28/README.md`](../v28/README.md) §"Wave sequence"; [`IMPLEMENTATION-LOG.md`](../v28/IMPLEMENTATION-LOG.md) status table (18 of 24 rows, plus 28.23B) | All waves are merged; the table two lines below shows 28.8–28.23 with commits and outcomes; the release is tagged. The status column was never reconciled to "landed; measured transitively at R1/integration heads". | **High** — the two governing v28 documents contradict the artifact and themselves |
| **D3** | "pushed 8/8-green CI run recorded in the release row at the end of this file" | `IMPLEMENTATION-LOG.md` §"Release integration — 0.28.0" | No release row exists at the end of the file; the log never records `50055656162` or `swarmbench-v0.28.0-405e468.json`. The CI evidence lives in README, R2 commit and the receipt JSON. | **Medium** — the "single source of truth" log omits its final gate |
| **D4** | "`sha` below is an all-zero 40-hex placeholder, NOT a real commit … do not admit this entry with the placeholder in place" | `docs/v28/plugin-catalog-entry.yaml` header block | `sha: "405e468cd3509f5258143f0c9029425f37a91de8"  # v0.28.0 release commit R1`. The SHA is real; the comment block is stale and contradicts the value. | **Medium-Low** — an integrator could wrongly think the pin is unresolved |
| **D5** | "the `0.28.0` lockstep changes no runtime code beyond version strings" / live-lab report: "merged into the `0.28.0` release commit with no runtime-code change beyond the version-string lockstep" | `CHANGELOG.md` `[0.28.0]`; [`live-lab-report.md`](../v28/live-lab-report.md) header | True of the lockstep commit `0df33c4`; **not** true of R1, which contains `c4acfe0` (`_hooks/opt_in.py`, −85 net lines) and `91fb7f3` (`desktop/src/12-styles.js`). `git diff --stat ee0167b 405e468` shows 23 files, +320/−231 including those two runtime files. The PASS tree is not behaviour-identical to the tagged tree. | **Medium** — the release gate was measured on a tree that differs behaviourally from the tag |
| **D6** | Plan sign-off checklist: "All 12 must be `[x]` before tagging"; item 12 "Every wave commit CI-green"; Wave 28.23 "4 Real-Model Live Labs"; "36/36 PASS" | [`V28-MASTER-PLAN.md`](../v28/V28-MASTER-PLAN.md) §checklist and Wave 28.23 | All twelve boxes `[ ]`. Every-wave CI is not literally true (§3.2); one live lab ran, not four; marketplace is 34/36. | **Medium** — scope deviation in the governing plan, unticked and unannotated |
| **D7** | "the release commit's own green run" (no id) and no v0.28 test counts | `docs/SUPPORT-MATRIX.md` | Run id is `50055656162`; counts are `2223/2223/2223/2224/2231` passed. The matrix's suite-count table still cites the v27 tagged run. | **Low** — traceability gap; the id exists one file away |
| **D8** | `- **Wave 28.23A/28.23B …**` with "advisory gateway active-work lease" etc. | `CHANGELOG.md` `[0.28.0]` | Accurate as capability; omits the opt-in fix and the live-lab PASS outcome in the wave bullet (the PASS is in the header). | **Low** |
| **D9** | Receipts "zero host-path" scan | `docs/SWARMBENCH.md` / v27 precedent | No username/credential/path-root leaks; the relative `\AppData\Local\hermes\cache\scratch\…` segment survives under `<home>`. | **Low** — disclosure, not a leak |

D1–D3 share a root cause: R2 updated README/ROADMAP/MARKETPLACE/CHANGELOG headers for the release,
but did not reconcile the *status cells* those documents already carried, nor add the promised release
row to the log. The new `verify_doc_truth.py` gate catches schema/tag/§2 drift, not stale status
prose — so it passes green over all three. The lesson from v27 (write gates for the claims that went
wrong) was learned for schemas and tags, but not for "is this wave/release described as done?".

#### 7.6 Coverage-shape and harness notes

| Item | Detail |
|---|---|
| Per-wave CI | 6 of 24 wave rows have pushed runs at (or immediately after) their landing; the rest, plus 28.23B, rely on local baseline-vs-head full-suite comparisons and are measured transitively at integration heads and R1. |
| Host-only full-suite failures | Recorded local runs carry ~24–30 pre-existing failures (MSYS `NtCreateDirectoryObject` shell/git probes, temp ACL, `ruamel`, suite-order interactions). Unlike v27, the log now records the baseline comparison for each integration head; I did not re-run them. |
| 280 px overflow flake | Local Chromium check intermittent; reproduces on baseline; passes on retry. |
| Local Python | This host has no `xdist` and no 3.11/3.13 environment with plugin deps; CI matrix is the Python-version gate (3.11/3.13/3.14 on Ubuntu, 3.11 on macOS/Windows). |
| Skipped tests | 33/32/25 skipped on Ubuntu/macOS/Windows; one local skip for the cron blueprint catalog. |
| Live-lab harness | Persistent gateway + attached owner client required; scripted `-Q` still emits two JSONL lines only, so transcripts live in `state.db`/logs. |

---

### 8. What this review did and did not verify

**Verified in this review (re-read or re-ran):** tag object/peel/remote pair; GitHub Release
non-draft and timestamp; CI `50055656162` job list, conclusions and log counts (including arithmetic
reconciliation against 2,256 collected); the earlier four green CI run ids/conclusions; the tagged
SwarmBench receipt (`46` rows, `1185/1185`, `0` gaps, `tag_commit`, redaction); `plugin.yaml` surface
counts; `store_schema.py` (`12`/`2`/`25`); `verify_doc_truth.py` exit 0 and its unit gate; local
`surface.test.mjs` (`138` / `12` / `ALL CHECKS PASSED`); `node --check` and `PLUGIN_VERSION_FALLBACK`;
the receipt privacy scan; the marketplace checklist counts; the plan checklist state; the tag message;
the R1/R2 composition and diffstat; the exact R2 vs `docs/v28/README.md`/log status cells.

**Recorded, not re-executed:** the 2,256-test suite; the 46 SwarmBench scenarios (I read the receipt
and structured fields, did not run the runner); the live lab (I read both the FAIL and PASS reports
and the log's fix rows, did not re-run a model); the desktop Chromium harness (CI log read; local
surface test run); each wave's focused test results and the baseline-vs-head classifications; the
`~24–30` host-only failure families.

**Not verified at all:** whether the 20 `SOLID` v27 surfaces still pass case by case; whether the
three unrun live-lab scenarios work on a real model; third-party security; the veracity of every
"module X does Y" claim in §4 beyond the wave rows and spot checks of the named files.

---

### 9. Consultant scrutiny list and the `0.28.1` vs `0.29` recommendation

Ten questions worth putting to the maintainer, ordered by how much damage a wrong answer does. The
release artifact itself is sound; these are about the *record* and the *scope promise*.

#### Q1 — Which state column is authoritative: the wave table or the release status?

**Problem:** `docs/v28/README.md` and `IMPLEMENTATION-LOG.md` say 18 waves are `in progress`/local-only
while README, ROADMAP, SUPPORT-MATRIX, CHANGELOG, the tag and the GitHub Release say all landed and
released. A reader who trusts the tables concludes the release shipped half-built.

**Ask:** were those rows meant to be updated after R1's green run, and the update missed?

**Recommend:** in one **v0.28.1 docs commit**, reconcile every wave row to `landed` with the exact CI
shape (`own run 49234907483`, or `measured transitively at 49960243374 / R1 50055656162`), add the
promised `Release integration` row citing `50055656162` and the tagged receipt, fix the stale README
preamble, the CHANGELOG closing sentence and the catalog placeholder comments. Add one doc-truth
assertion: *no document may describe a wave as `in progress` or `not started` after the release tag
exists*, or at minimum a required "release status" block the gate parses.

#### Q2 — Was the tag cut on the tree the plan required, or on a five-commit release train?

**Problem:** R1 includes an un-reviewed-by-live-lab opt-in behaviour change plus a CSS fix; the plan's
checklist is unticked; the tag message is accurate but silent about the checklist.

**Recommend:** do **not** move the tag. Publish a one-page release addendum (or edit the v28 README)
stating: tagged tree = `405e468`; live-lab PASS tree = `ee0167b`; the delta is the explicit-only
arming policy, narrow-header CSS and docs; bench row 16 re-measured the policy at the tag. Then run
one short real-model smoke on the tagged tree (explicit `/swarm` still arms) and record it.

#### Q3 — Is the plan's 12-item sign-off checklist dead, or is it the release contract?

**Problem:** every box is `[ ]`, yet the release is out; three items (four labs, 36/36, per-wave CI)
are not literally met. Leaving an all-unchecked "must be `[x]` before tagging" list next to a tag is
the exact ambiguity v27's D1 created in the other direction.

**Recommend:** annotate each box with its true state (`[x]` where met; `[~]` or a note where waived:
"1 of 4 labs — waived for 0.28.0, tracked as v0.29 gate"; "34/36 — rows 30/33 open"). Record the
waiver decision in the plan itself, not only in the log. The release's credibility is better served by
an explicit waiver than by an unticked contract.

#### Q4 — Should `0.28.1` carry the docs reconciliation, or should `0.29` absorb it?

**Recommend — split by the "patch fixes wrong behaviour, minor changes policy" rule:**

| Item | Vehicle | Why |
|---|---|---|
| Wave-status reconciliation, missing release/CI row, CHANGELOG stale sentence + opt-in mention, catalog placeholder comments, SUPPORT-MATRIX run id/tagged receipt | **v0.28.1** (docs-only) | They are **wrong statements** in live documents; a patch may fix a wrong statement. No behaviour change. |
| Plan checklist annotation/waiver | **v0.28.1** (docs-only) | Same. |
| Tagged-tree opt-in real-model smoke (explicit `/swarm` arms) | **v0.28.1** if it can be done in the lab cheaply; else record as run for v0.29 | It validates a shipped policy on the shipped tree. |
| Marketplace row 30 (regenerate architecture dossiers), catalog PR submission | **v0.29** | New work, not a wrong statement. |
| Remaining deferred runner/desktop surfaces (SSH devbox loop, TDD/PR gates, cost-shield launch hook, steward dispatcher hook, standalone inline-edit route, prefix telemetry CLI) | **v0.29** | Capability additions / behaviour changes. |
| Host gateway idle seam integration (or a permanent documented workaround) | **v0.29** (host-dependent) | Needs host API; not a patch. |
| Live labs 2–4 (multi-domain doc craft, pyramid/cockpit steering, SkillsBench/RSI) and multi-lane/worktree + HTTP API lab | **v0.29** release gate | Expands proof; cannot be a patch. |
| Radix live-provider measurement; verifier route re-resolution + resume retry within gap; attached-session requirement | **v0.29** | Behaviour/observability changes. |

**Principle:** `0.28.1` should make the record true; `0.29` should make the unproven surfaces proven
and wire the deferred hooks.

#### Q5 — Is `34/36` acceptable as the marketplace state for a "marketplace release"?

**Ask:** the plan said `36/36 PASS` and catalog admission; reality is 34/36 with no PR.

**Recommend:** call `0.28.0` what it is — a GitHub Release, not a marketplace listing. Either submit
the catalog PR (with `sha: 405e468…` already pinned and the stale placeholder comments removed) or
state in README/ROADMAP that marketplace admission is a v0.29 goal. Do not let "release" and
"marketplace release" blur.

#### Q6 — Should explicit-only arming have a discoverability affordance?

**Ask:** a user who types "start a swarm" now gets a cold chat, silently.

**Recommend:** keep explicit-only (safety wins), and add a one-line hint in `/swarm help` and the
Primary's cold-chat response when the phrase looks like a launch request ("say `/swarm <goal>` to
start a team"). That is a UX add, so v0.29, not 0.28.1.

#### Q7 — Is the single live lab enough to call the engine "all-worlds"?

**Ask:** the release title is "all-worlds orchestration engine"; the only real-model proof is a
single-file browser game.

**Recommend:** the deterministic bench (`46/46`, 31 new rows) is strong coverage of the *wiring*, and
the project does not claim the other domains were live-proven (the live-lab report's "What was not
proven" is explicit). Still, the title over-promises relative to the evidence. Recommend running the
three named labs in v0.29, in this order: multi-lane software (worktrees/claims/budget), document
craft (stdlib auditor on `.xlsx`/`.docx`), pyramid + cockpit steering. Record each with the existing
live-lab template.

#### Q8 — Is the host gateway idle boundary acceptable to leave open?

**Ask:** an auto-started gateway still exits after 600 s with no clients even while a swarm seat is
working; the plugin's lease is advisory only.

**Recommend:** either pursue the host `PluginContext` activity-lease seam upstream (host change, so
outside this repo's plugin-only law) or make the documented workaround first-class: install/README
guidance that a swarm run should use a persistent gateway or stay attached; optionally detect the
auto-started mode at launch and warn once. Track as v0.29.

#### Q9 — Should the release gate be re-run on the tagged commit rather than its parent tree?

**Ask:** the PASS is on `ee0167b`, five commits before the tag; the delta includes a runtime policy.

**Recommend:** adopt the rule "the live-lab report names the exact release commit or lists the
behavioural delta and the compensating bench row". For `0.28.0` the delta is already small and named
in §7.5 D5; write that sentence into the live-lab report (v0.28.1 docs) and run the explicit `/swarm`
smoke on `405e468`.

#### Q10 — What is the definition of "done" for a wave now?

**Ask:** v27's report already recommended splitting `done` from `complete`; v28's rows still use
`done`/`in progress` in a way that means "capability landed" in one place and "CI measured" in
another.

**Recommend:** adopt three values: `landed` (commit merged, focused tests recorded), `measured`
(own or integration-head CI green), `deferred-segment` named in the row. Then a release gate can say
"every wave `landed`; N `measured` at own SHA; M measured transitively" without ambiguity.

---

### 10. Reproduction commands

Everything below runs from the repository root. None of it needs a provider key, a network model, or
a subagent. `gh` commands need `gh auth`.

```bash
# --- artifact identity -------------------------------------------------------
git cat-file -t v0.28.0                                   # tag
git rev-parse v0.28.0                                     # 0bd773b7…
git rev-parse 'v0.28.0^{commit}'                           # 405e468…
git ls-remote --tags origin 'refs/tags/v0.28.0*'          # same pair on origin
git cat-file -p v0.28.0 | sed -n '1,12p'                   # tag message audit
gh release view v0.28.0 --json tagName,isDraft,publishedAt,name

# --- R1 composition ----------------------------------------------------------
git log --oneline --shortstat ee0167b..405e468
git diff --stat ee0167b 405e468 -- packages/plugin/_hooks/opt_in.py packages/desktop/src

# --- surface counts ----------------------------------------------------------
python -c "import yaml;p=yaml.safe_load(open('packages/plugin/plugin.yaml',encoding='utf-8'));print(p['version'],len(p['provides_tools']),len(p['provides_hooks']),len(p['provides_commands']),len(p.get('provides_skills',[])))"
python -c "import sys;sys.path.insert(0,'packages/plugin');import store_schema as s;print(s.SCHEMA_VERSION,s.LINEAGE_SCHEMA_VERSION,len(s.ALL_TABLES))"
python -c "import sys;sys.path.insert(0,'packages/plugin');import board_state as b;print('API_VERSION',b.API_VERSION)"

# --- the tagged tree's CI (needs gh auth) ------------------------------------
gh run view 50055656162 --json headSha,conclusion,jobs \
  --jq '{sha:.headSha, conclusion:.conclusion, jobs:[.jobs[]|.name+" "+.conclusion]}'
gh run view 50055656162 --log | grep -E "passed, .* skipped|tests collected"
gh run view 50055656162 --log | grep -cE "	ok "                 # per-job ok lines
gh run view 50055656162 --log | grep -E "registrations:|verify: OK|canonical version|doc truth|docs consistency"
for r in 49234907483 49422655154 49936261340 49960243374; do
  gh run view "$r" --json headSha,conclusion,jobs --jq '{sha:.headSha, c:.conclusion, n:(.jobs|length)}'
done

# --- SwarmBench tagged receipt ----------------------------------------------
python - <<'PY'
import json
d = json.load(open('docs/v28/receipts/swarmbench-v0.28.0-405e468.json', encoding='utf-8'))
print(d['tag'], d['tag_commit'], d['git_describe'], d['generated_at'], d['host'])
print(d['suite'])
print(len(d['rows']), sum(r['checks_passed'] for r in d['rows']), sum(r['checks_total'] for r in d['rows']))
print({r['scenario']: r['production_gaps'] for r in d['rows'] if r['production_gaps']})
print({json.dumps((r.get('swarmbench') or {}).get('redaction')) for r in d['records']})
PY

# --- privacy scan nuance (host path roots, username, credential shapes) ------
python - <<'PY'
import glob
bad = ["C:" + chr(92) + "Users", "C:/Users", "/home/", "/Users/", "ghp_", "sk-", "BEGIN PRIVATE", "personal-name"]
for f in sorted(glob.glob('docs/v28/receipts/swarmbench-v*.json')):
    t = open(f, encoding='utf-8', errors='replace').read()
    print(f, {b: t.count(b) for b in bad if b in t} or 'no hits')
PY
# "AppData" still appears under <home> in both receipts (relative layout, no username).

# --- docs gates (verified in this review) ------------------------------------
python scripts/verify_doc_truth.py                          # doc truth: OK
python -m pytest packages/plugin/tests/test_v28_00_v27_residuals.py::test_doc_truth_gate_is_true_on_this_tree -q
node packages/desktop/tests/surface.test.mjs                # 138 ok, ALL CHECKS PASSED
node --check packages/desktop/plugin.js
grep -o "PLUGIN_VERSION_FALLBACK = '[^']*'" packages/desktop/plugin.js

# --- modal counts ------------------------------------------------------------
python - <<'PY'
import re, collections
# replace with the local path of `gh run view 50055656162 --log > ci.log`
path = 'ci-r1.log'
c = collections.Counter()
for line in open(path, errors='ignore'):
    p = line.split('\t', 2)
    if len(p) == 3 and 'Z ' in p[2] and p[2].split('Z ', 1)[1].startswith('ok '):
        c[p[0].strip()] += 1
print(dict(c))
PY

# --- the suite (recorded; not re-run for this report) ------------------------
python -m pytest packages/plugin/tests -q --tb=short
python packages/plugin/tests/swarmbench/runner.py --receipts docs/v28/receipts --tag v28.23b-46

# --- install into a throwaway home -------------------------------------------
python scripts/install.py --hermes-home <throwaway> --dry-run
```

The live-lab runbook (isolated `hermes-lab` home, persistent gateway + attached client, evidence
capture, teardown) is [`LIVE-LAB-WORKFLOW.md`](../v28/LIVE-LAB-WORKFLOW.md). The productivity
experiment that compares Hermes Swarm with normal delegation on a fixed microservice task is specified
in [`PRODUCTIVITY-EXPERIMENT.md`](../v28/PRODUCTIVITY-EXPERIMENT.md); one paired run has been
executed and its results are in
[`PRODUCTIVITY-EXPERIMENT-RESULTS.md`](../v28/PRODUCTIVITY-EXPERIMENT-RESULTS.md) (§14).

---

### 11. Evidence gaps in *this* report

Stated plainly so the review carries its own limits:

1. **I did not re-run the 2,256-test suite or the 46 bench scenarios.** Pass counts, durations and the
   bench verdict are *recorded* evidence that I checked for internal consistency
   (`passed + skipped = 2256` on all three OSes; `1185/1185` row sum; `tag_commit` = `commit` =
   `405e468`), cross-checked against the receipt and CI log — not a fresh execution.
2. **I did not run the desktop Chromium harness.** The `135` count is from the CI log; I ran the SSR
   surface test (`138`) and `node --check` locally.
3. **I did not re-run the live lab.** §5.5 is a reading of the two committed reports and the log's fix
   rows; the raw evidence was deleted at teardown by design.
4. **I did not audit every wave's code claim.** §4 is built from the log's wave rows and spot checks of
   named files; a finding marked `[x]` that I did not exercise is *recorded*.
5. **I did not verify the 20 v27 `SOLID` surfaces case by case.**
6. **The deferral list is the project's own.** I did not attempt to find dropped plan items beyond the
   checklist comparison in §3.1; an exhaustive plan-vs-log diff was not performed.
7. **The privacy scan is shape-based.** It found no username/credential/path-root; it cannot prove the
   absence of any unusual personal string without a human reading all 1.3 MB of receipts.

None of these gaps changes the release verdict: the artifact is tagged, the tagged tree is CI-green
on eight jobs, the bench receipt is internally consistent and sanitised, the live lab passed once on
a tree five commits earlier, and the ceiling is named. This is a **review of the record plus targeted
verification**, not a second independent audit.

---

### 12. Bottom line

`0.28.0` is a **real release with a wide surface and a narrower proof base than its plan**. The
artifact is honest where it matters most: the tag message, the bench receipt, the CI counts and the
live-lab report all survive read-back, and the live-lab failure was disclosed, fixed and re-run
rather than papered over. The engine grew materially — plugin SDK seams, a three-tier file brain,
Board 2.0 and Orchestration 2.0, twelve topologies, ASI06 memory fencing, the Steward Guild, AX v2,
Radix prefix strata, `GET /ui` and RTL, marketplace gates, a 46-row bench — while holding the
plugin-only contract at `9` tools / `29` hooks / `6` commands / `2` skills, schema v12 / 25 tables,
and Board API v3.

The ceiling is equally clear. The plan's own twelve-item sign-off is unticked; four planned real-model
labs became one; the marketplace is 34/36 with no listing; 18 of 24 wave rows still say `in progress`,
so the sequential-CI invariant was met at integration heads and R1, not per wave; the live-lab PASS
predates R1's explicit-only arming change; and three release documents still carry stale status
prose (CHANGELOG "tagging remains open", README "every later wave is not started", catalog
"placeholder SHA"). **"Tagged" is true. "Complete" is not, and the release does not claim it.**

The recommendation is therefore small and specific: **v0.28.1 is a docs-and-truth patch** — reconcile
the wave log to `landed`/`measured`, record CI `50055656162` and the tagged receipt in the log, fix
the CHANGELOG/README/catalog stale text, annotate the plan checklist with honest waivers, and run the
explicit-`/swarm` smoke on the tagged tree. **v0.29 is the proof-and-wiring minor** — the remaining
live labs (multi-lane software, document craft, pyramid/cockpit steering, SkillsBench/RSI), the
deferred runner/desktop hooks (SSH devbox, TDD/PR gates, cost-shield launch hook, steward dispatcher,
standalone inline-edit route, prefix telemetry CLI), marketplace rows 30/33 and the catalog PR, the
Radix live-provider measurement, and the host gateway activity-lease seam when the host exposes one.

---

### 13. Addendum — corrections applied

A docs-only follow-up commit on `v28-master` after `0ed123f` corrected the stale status prose this
review identified; no version, tag, runtime code, or test changed, and no extra live lab was run.

| Finding | Correction |
|---|---|
| D1 | `CHANGELOG.md` `[0.28.0]` now records the tag (`v0.28.0` → R1 `405e468`), the published GitHub Release, CI run `50055656162` (8/8), the tagged SwarmBench receipt, the explicit-only opt-in fix (`c4acfe0`) and narrow-header CSS (`91fb7f3`) in R1, and names only catalog admission and the unticked sign-off checklist as open. |
| D2 | `docs/v28/README.md` preamble and wave-table rows now mark every wave `done` with its CI shape stated: own pushed run where one exists, otherwise measured transitively at R1 run `50055656162`; no row says `in progress` or `not started`. |
| D3 | `docs/v28/IMPLEMENTATION-LOG.md` wave rows are `done` with the same CI-shape distinction and deferrals preserved; the *Release integration — 0.28.0* section now records CI `50055656162` and the R2 tagged receipt/catalog pin, and the "release row at the end" sentence is gone. |
| D4 | `docs/v28/plugin-catalog-entry.yaml` header comments now describe the real R1 SHA `405e468…` and state that no catalog PR is open; the placeholder language is removed. |
| D5 | `docs/v28/live-lab-report.md`, `docs/SUPPORT-MATRIX.md` and `CHANGELOG.md` now state that the PASS is on `ee0167b` and that R1 adds `c4acfe0` (explicit-only opt-in) and `91fb7f3` (narrow-header CSS) after the PASS; no claim that the release changes only version strings remains. |
| D6 | The plan's twelve sign-off boxes were left `[ ]`: four live labs became one, marketplace is 34/36 with no catalog PR, and per-wave own-SHA CI is not met. The plan file is not checked or waived here. |
| D7 | `docs/SUPPORT-MATRIX.md` cites CI run `50055656162` at R1 and the v0.28.0 suite counts (`2256` collected; 2223/33 Ubuntu ×3, 2224/32 macOS, 2231/25 Windows), SSR `138`, browser `135`. |
| D8 | The `CHANGELOG.md` wave 28.23 bullet now names the live-lab PASS and the R1 opt-in fix. |
| D9 | No receipt content was changed; the `AppData` disclosure stands as written in §6.5. |

Verification after the corrections: `python scripts/verify_doc_truth.py` → `doc truth: OK`, and the
CI docs-consistency relative-link/count checks pass on the modified docs. The changes are docs-only:
no runtime code, version carrier, tag, or test was modified.

---

### 14. Productivity experiment — one paired run, complete with deviations (pilot only)

The pre-registered protocol ([`PRODUCTIVITY-EXPERIMENT.md`](../v28/PRODUCTIVITY-EXPERIMENT.md)) was
executed once per arm (`n = 1`) on the `TaskFlow` microservice task and blindly judged; results are in
[`PRODUCTIVITY-EXPERIMENT-RESULTS.md`](../v28/PRODUCTIVITY-EXPERIMENT-RESULTS.md). **Verdict: no
demonstrated productivity or acceptance win, and the pre-registered comparison was not actually
tested.**

| | Arm A — "normal" (Y) | Arm B — Hermes Swarm (X) |
|---|---|---|
| Wall-clock | 599.6 s | 982.5 s (1.64×) |
| Turns / tool calls | 19 / 36 | 180 / 275 |
| Subagents | **0** — never called `delegate_task` | 9 subagent sessions, `hive_spawn` ×3 |
| Tokens in / out | 84,928 / 48,090 | 597,610 / 235,039 (7.0× / 4.9×) |
| Cache read | 793,088 | 8,275,712 (10.4×) |
| Files / Python LOC | 14 / 1,786 | 20 / 2,344 |
| Repo tests | claimed 11; judge host 10 passed, 1 failed (SIGTERM) | 32 tests; 9/9 steps done, 12 verdicts (11 PASS), scope closed `verified=true` |
| Pre-registered hidden suite | 15/74, `accepted=false` | 16/74, `accepted=false` |
| Post-hoc corrected probe | 77/78 | 76/78 |
| Blind rubric (weighted) | 3.80 | 4.50 |

Three deviations dominate the read:

1. **Arm A never delegated.** `delegate_task` was allowed but unused, so the contrast is Swarm vs a
   *solo* agent — not Swarm vs normal `delegate_task`. The requested two-orchestrator comparison was
   not tested and nothing here says Swarm beats or loses to normal delegation.
2. **The pre-registered hidden suite was invalid.** The frozen spec never stated whether
   `POST /api/v1/tokens` requires auth; the suite assumed open while both arms independently required
   bearer auth, cascading 57–58 failures each. Both `accepted=false`. A judge-corrected admin-token
   probe (77 vs 76) is post-hoc and exploratory, has an inverted assertion, and leaves a `due_before`
   boundary (`<` vs `≤`) unresolved. The protocol's reference dry-run-to-100% gate was missed — that
   is the root cause and the most preventable deviation.
3. **One run, one mixer.** Judge ran on the Windows host (Arm A's tests reportedly passed under WSL);
   `n = 1`, one task, one blind judge; cost not reported by route (`not available`).

**What survives.** Swarm was ~1.64× slower and ~6.3× the input+output tokens (10.4× cache reads) for
more tests, more files, a verified-close trail and a higher rubric score (4.50 vs 3.80, driven by
test quality, structure, security and docs; spec adherence and verification discipline tied at 4 and
3). Arm A overclaimed its tests (claimed 11, measured 10/1 fail on the judge host). Acceptance was
a tie at 15/74 vs 16/74 pre-registered and 77 vs 76 at best post-hoc. **Pilot only; no statistical
claim; cannot claim Swarm beats `delegate_task` because Arm A did not delegate.**

**Next run:** force Arm A to use `delegate_task` via prompt + tool constraint (0 subagents ⇒ run
`invalid`); state the `/tokens` auth rule in the spec and dry-run the suite to 100/100 before any arm
and pre-register the corrected probe; rerun 3–5 paired tasks with blind judges and counterbalanced
order; capture monetary cost and per-seat token splits. This section adds no release claim: no code,
tag, version carrier or test changed; docs only.

---

<a id="part2"></a>

# Part 2 — Experiment 1: Productivity experiment results (`TaskFlow`, paired run `n = 1`)

*Reproduced in full from [`docs/v28/PRODUCTIVITY-EXPERIMENT-RESULTS.md`](../v28/PRODUCTIVITY-EXPERIMENT-RESULTS.md).
Headings are shifted down one level; relative links are adjusted for this location; text is otherwise unchanged.*

## Productivity experiment — results (`TaskFlow`, paired run `n = 1`)

**Status: one paired run executed; no demonstrated productivity or acceptance win for either arm.**
This is a single pilot pair (`n = 1` per arm) that did not execute the pre-registered comparison as
designed. It is **not** evidence that Hermes Swarm beats normal delegation, and it is **not** evidence
that it loses to it either: the arm meant to represent "normal delegation" never delegated.

- **Protocol (pre-registered):** [`PRODUCTIVITY-EXPERIMENT.md`]](../v28/PRODUCTIVITY-EXPERIMENT.md)
- **Run scope:** one `TaskFlow` task, two arms, same host, same route, one run each.
- **Results decided:** 2026-12-17, after the run and after the judge sheets were locked.

**Verdict in one paragraph.** Both arms produced a working service that failed the pre-registered
hidden suite for the same reason — the suite assumed `POST /api/v1/tokens` was unauthenticated while
the spec never said so, and both arms independently required a bearer token, cascading 57–58 failures.
The pre-registered acceptance outcome is therefore `accepted = false` for **both** arms and does not
separate them (15/74 vs 16/74). A post-hoc corrected probe (admin token supplied) is near-identical
(77/78 vs 76/78). The blind judge scored Arm B higher on the weighted rubric (4.50 vs 3.80), driven by
test quality and verification discipline; Arm B was ~1.64× slower and spent ~6.3× the input+output
tokens (~10.4× cache reads). And critically, **Arm A never called `delegate_task`**, so this
experiment compares Swarm against a *solo* agent, not against normal Hermes delegation — the
two-orchestrator comparison the protocol asked for was not tested.

---

### 1. Unblinding

The judge saw only two stripped packages labelled `X` and `Y`. The mapping was sealed until both
score sheets were locked and is now opened:

| Label | Arm | Description |
|---|---|---|
| **X** | **Arm B — Hermes Swarm** | `/swarm` launch, `@coordinator` + seats, board, verifier gate |
| **Y** | **Arm A — normal** | plain task statement; `delegate_task` was available and was never used |

`n_judges = 1`; no inter-rater agreement exists to report.

---

### 2. Deviations from the pre-registered protocol

Each deviation is listed with whether it was decided before or after seeing data.

| # | Deviation | When | Effect on the comparison |
|---|---|---|---|
| **V1** | **Arm A did not delegate.** `delegate_task` was permitted by the prompt; the agent chose to implement solo and made zero subagent calls. | Observed during the run; not a design choice | **Fatal to the headline question.** The measured contrast is Swarm vs a single solo agent. Nothing here says Swarm beats, or loses to, a normal `delegate_task`-using agent. |
| **V2** | **Pre-registered hidden suite was invalid.** The frozen spec never stated whether `POST /api/v1/tokens` requires auth; the suite assumed open access. Both arms required `Authorization: Bearer` and independently implemented the same (defensible) reading. | Discovered after both arms were frozen | 57–58 cascade failures per arm. `accepted = false` for both on a suite defect, not a deliverable defect. Pre-registered acceptance is unusable as a discriminator. |
| **V3** | **Reference dry-run did not reach 100% before the arms** (protocol §6 / §11 required 100% on a reference solution first). | Process failure, found only via V2 | Would have caught V2 before any arm ran. This is the single most preventable deviation. |
| **V4** | **Corrected probe is post-hoc.** With an admin token supplied, a judge-adjusted probe scored the frozen deliverables (77/78 and 76/78). | After seeing pre-registered data | Exploratory only. It cannot be promoted to the confirmatory outcome. It also carries its own authored assertions (one inverted in Arm B's run). |
| **V5** | **Judge host was the Windows host**, not the WSL2 `hermes-lab` environment. | Operational | Arm A's own tests reportedly passed under WSL; on the judge host 10 passed and 1 failed (`test_cli_entrypoint_logging_persistence_and_sigterm`, SIGTERM returncode 1). Environment parity of the judged test run is unproven. |
| **V6** | **Single run per arm, no counterbalanced repeat.** Protocol §4 called for a second pair where possible. | Scope/resource limit | `n = 1`; descriptive only; no statistical claim of any kind. |
| **V7** | **Cost not reported by route.** Token counts exist; monetary cost does not. | Provider/route limitation | Cost row is `not available`; only token counts are compared, and they are not a price. |
| **V8** | **Run-record fields not captured in this report.** The run summary carries outcome, time, turns, tools, token classes, files/LOC/tests, hidden-suite counts, judge sheets and X/Y mapping. It does not carry the manifest, checkpoint snapshots, gateway port/owner-session ids, harness form, or evidence hashes. | Record gap at write time | Those §8/§9 fields are recorded `not recorded` rather than reconstructed (protocol §9.4, no retrofitting). |

---

### 3. Measured results

Everything in this table is from the run and the judge. Ratios are arithmetic on those numbers.

| Metric | Arm A — normal (solo, as run) | Arm B — Hermes Swarm | Delta (B vs A) |
|---|---|---|---|
| Outcome (done / timeout / invalid) | done | done | — |
| Wall-clock (s) | 599.6 | 982.5 | **1.64×** slower |
| API turns (assistant) | 19 | 180 across owner + 9 seats | 9.47× |
| Tool calls | 36 | 275 | 7.64× |
| Subagents / seats | **0** (never called `delegate_task`) | 9 subagent sessions; `hive_spawn` ×3; owner + coordinator + coder-1..4 + verifier-1/2 incl. follow-ups | — |
| `hive_*` calls | 0 (plugin dormant) | 79 | — |
| Tool errors | 1 | 34 (incl. 3 post-close `no_scope`) | 34× |
| Tokens in | 84,928 | 597,610 | 7.04× |
| Tokens out | 48,090 | 235,039 | 4.89× |
| Tokens in + out | 133,018 | 832,649 | **6.26×** |
| Cache read tokens | 793,088 | 8,275,712 | **10.43×** |
| Reasoning tokens | 24,598 | 92,031 | 3.74× |
| Cost | not reported by route | not reported by route | `not available` |
| Files | 14 | 20 | +6 (1.43×) |
| Python LOC | 1,786 | 2,344 | +558 (1.31×) |
| Repo's own tests (agent claim) | claimed 11 tests | 32 tests | — |
| Repo's own tests (judge host) | 10 passed, **1 failed** (`test_cli_entrypoint_logging_persistence_and_sigterm`, SIGTERM returncode 1) | not stated as re-run by judge in the run record | — |
| Workflow completion | n/a | 9/9 steps `done`; 12 verdict messages (11 PASS); 56 artifacts; scope closed `verified=true` | — |

**Arm A self-report vs measured (claim gap).** Arm A claimed 11 tests; the judge host measured 10
passing and 1 failing. That is an **overclaim** on the test count and test status: the failing test is
exactly the operability claim (SIGTERM shutdown) the protocol lists under rubric verification.

**Arm B verification discipline.** The swarm's own independent verifier returned PASS and the scope
closed `verified=true` with 32 tests, 20 files and 2,344 LOC — but the pre-registered hidden suite
still failed for the shared `/tokens` reason (V2). The internal verifier was independent of the
builder; it was not independent of the shared interpretation of an under-specified spec.

---

### 4. Pre-registered acceptance (primary outcome)

| Metric | Arm A | Arm B |
|---|---:|---:|
| Hidden checks passed / total | 15 / 74 | 16 / 74 |
| Pass rate | 20.3% | 21.6% |
| `accepted` (all mandatory groups pass **and** pass_rate ≥ 0.90) | **false** | **false** |

**Why both failed identically.** The frozen `TASKFLOW-SPEC.md` said tokens are created by
`POST /api/v1/tokens` with a `user` name but did not state whether that endpoint is open or requires
an existing token. The hidden suite assumed open. Both arms independently chose bearer auth on the
token-creation endpoint; every check that first mints a token then cascaded — 57–58 failures each.

**H1 (Arm B acceptance > Arm A): not supported and not refuted — the instrument was broken.**
`accepted` is `false` for both; the raw difference is one check in 74 (15 vs 16), which is inside any
reasonable noise and is not a signal about orchestration.

#### 4.1 Post-hoc corrected probe (exploratory — not pre-registered)

After the pre-registered suite was declared invalid, a judge-adjusted probe was run with an admin
token supplied to the token endpoints:

| Arm | Corrected probe | Remaining misses |
|---|---:|---|
| Arm A | 77 / 78 (98.7%) | the shared `/tokens` auth check; plus a boundary note: the deliverable keeps `due_at == due_before` while the spec's `due_before` reads strictly `<` |
| Arm B | 76 / 78 (97.4%) | the shared `/tokens` auth check; one inverted probe assertion written by the judge |

Read this as **near-identical** (76 vs 77, and the difference is at least partly the probe author's
own assertion, not the deliverable). The corrected probe was authored after seeing the failures, has
one known bad assertion, and leaves the `due_before` boundary unresolved in the spec; it is
diagnostic only and **cannot** be reported as acceptance.

---

### 5. Blind judge scores

Rubric dimensions are 1–5. Weights are the pre-registered ones in protocol §7: spec 25%,
correctness 20%, tests 15%, code 15%, security 10%, docs 10%, verification 5%.

| Dimension | Weight | Arm A (Y) | Arm B (X) |
|---|---:|---:|---:|
| Spec adherence | 25% | 4 | 4 |
| Correctness & robustness | 20% | 4 | 5 |
| Test quality | 15% | 4 | 5 |
| Code quality & structure | 15% | 3 | 4 |
| Security & tenancy | 10% | 4 | 5 |
| Docs & operability | 10% | 4 | 5 |
| Verification discipline | 5% | 3 | 3 |
| **Weighted overall** | 100% | **3.80** | **4.50** |

- **H3 (quality): direction favours Arm B, weakly.** Arm B is +0.70 weighted (3.80 → 4.50), but on
  `n = 1`, a single judge who knows nothing of the arms, and equal Spec-adherence and
  Verification-discipline scores, this is a lean, not a result. The dimensions Arm B wins are the ones
  the swarm is built to produce (more tests, more docs, more structure, more security checks); the
  judge saw more files, more tests and a closed-with-verdict trail, which is the intervention itself.
- **Conciseness (H3 secondary):** Arm B is **less** concise on every size measure (20 vs 14 files,
  2,344 vs 1,786 LOC).
- **Arm A's failing test did not lower a dimension enough to separate the arms** — verification
  discipline is 3 for both, despite Arm A having a measured failing test and a claimed-vs-actual test
  gap, and Arm B's verifier PASS not catching the `/tokens` spec divergence. Both verified their own
  reading of the spec; neither verified against the hidden contract.

---

### 6. Hypothesis-by-hypothesis outcome

| Hypothesis | Pre-registered prediction | What the run showed | Verdict |
|---|---|---|---|
| **H1 (acceptance, primary)** | B > A on hidden-suite acceptance | Both `accepted = false`; 15/74 vs 16/74 due to a suite/auth defect | **Not tested; invalid instrument.** Corrected probe near-identical (77 vs 76) |
| **H2 (time)** | B no slower than A, or slower only for verification | A 599.6 s, B 982.5 s (1.64×); B took 180 turns vs 19. Verification structure was a large part of B's work, but a single pair cannot attribute the surplus | **Direction against B**, descriptive only |
| **H3 (quality)** | B higher on verification/tests/spec, not on conciseness | B higher overall (4.50 vs 3.80), equal on spec, worse on conciseness | **Weak direction for B**, `n = 1` |
| **H4 (cost)** | B spends more tokens/turns | B 6.26× in+out tokens, 10.43× cache reads, 9.47× turns, 7.64× tool calls; cost not available | **Supported** (descriptive) |
| **H0 (no material difference)** | — | Pre-registered acceptance: no separation. Corrected probe: no separation. Rubric: +0.70 B. Time/cost: materially B | **Not rejected** on the primary outcome |

---

### 7. Interpretation — what this run does and does not show

**Measured (facts from the run and compensated judge):**

- Both arms built a working TaskFlow service from an empty seed in under 20 minutes; both failed the
  pre-registered suite only because the suite and the spec disagreed about `/tokens` auth.
- Swarm (Arm B) was 1.64× slower, 6.26× the input+output tokens and 10.43× the cache-read tokens of
  the solo run, with 9.47× the turns and 7.64× the tool calls, for 1.31× the Python LOC and 1.43× the
  files.
- The swarm produced 32 repo tests and a closed, verified scope (9/9 steps, 11 PASS verdicts, 56
  artifacts, 3 post-close `no_scope` errors, 34 tool errors total); the solo run produced 11 claimed
  tests of which 10 passed and 1 failed on the judge host, with 1 tool error.
- The blind judge preferred Arm B on 4 of 7 dimensions (4.50 vs 3.80 weighted), tied on spec
  adherence and verification discipline, and penalised Arm B's larger surface as code structure still
  scored 4 vs 3.
- The pre-registered acceptance outcome and the corrected probe are both effectively a tie.

**Not shown — and not claimable from this report:**

- **That Hermes Swarm beats normal Hermes delegation.** Arm A never delegated. The run compares the
  swarm against a solo agent that chose not to use `delegate_task`. That is a *solo baseline*, not
  the protocol's Arm A.
- **That Hermes Swarm beats, or loses to, a solo agent on acceptance.** The hidden suite that was
  supposed to decide this never got a valid measurement.
- **Anything statistical.** `n = 1` per arm, one task, one domain, one judge, one route.
- **Cost.** Token counts are not cost; the route reported no monetary figure.
- **Anything about efficiency.** With a broken instrument, "1.64× slower for +0.70 rubric and no
  measured acceptance difference" is a description of one run, not a productivity claim.

---

### 8. Findings for the next run

1. **Pin Arm A to delegation.** Prompt wording alone was not enough: the agent rationally chose to
   implement solo because the task was small enough for one agent. The next run must enforce the
   condition — either a tool-use constraint (forbid direct implementation until a `delegate_task` has
   been made; or require `delegate_task` use in the Arm A prompt and verify it from the transcript), or
   a larger task that cannot be finished solo inside the cap. Record `subagents > 0` as an Arm A
   validity gate: `subagents == 0` ⇒ run is `invalid`, not Arm A.
2. **Fix the spec's `/tokens` auth rule and dry-run the suite to 100/100.** State explicitly whether
   `POST /api/v1/tokens` requires an existing admin token, and how `TASKFLOW_ADMIN_TOKEN` is used.
   Then run the protocol §6 reference dry-run to 100% before any arm — the missing dry-run is the
   root cause of both arms failing for the same reason. Also settle the `due_before` boundary
   (`<` vs `≤`) in the spec text, and audit every probe assertion against the spec (one was inverted).
3. **Pre-register the corrected probe as the suite.** The admin-token probe that scored 77/78 and
   76/78 should become the pre-registered suite (with the inverted assertion fixed), not a post-hoc
   rescue. Report pass/fail with the same `accepted` definition.
4. **Rerun 3–5 paired tasks with blind judges.** Different tasks/domains (not only TaskFlow), both
   arm orders, at least one repeat per task; keep and report `n` per task. One judge per pair minimum,
   two where possible, with the arm-order counterbalanced.
5. **Capture cost from the route.** Add a per-run monetary cost field from the provider/route, and
   per-seat token splits for Arm B, so the cost question (H4) can be answered in currency, not
   tokens.
6. **Keep the honesty gates from this run.** The `subagents == 0 ⇒ invalid` rule for Arm A, the
   `dry-run 100%` gate, and the `no retrofitting` rule all worked: they are exactly what exposed V1
   and V2 instead of letting a misleading headline be written.

---

### 9. Sanitisation, evidence and teardown

- **Sanitisation.** This report carries no host paths, usernames, emails, keys, tokens, provider or
  model IDs, or model capability values. The route is described only as "host-configured route".
- **Evidence.** Numbers in this report come from the run record and the blind judge sheets. Raw
  logs, transcripts, deliverables, bus DB and judge scratch files were lab-only and are not committed
  (protocol §4.7, §9.3). The run record does not include the manifest, gateway/port/session ids,
  checkpoint snapshots, or content hashes; those rows are `not recorded` (V8).
- **Teardown.** Per the run's lab protocol, the throwaway `HERMES_HOME`, copied route credentials,
  project clone and evidence directory are deleted at teardown and the primary Hermes install is
  untouched; this report does not re-verify the host after teardown and does not assert file hashes
  it does not have.
- **Reproducibility.** Protocol: [`PRODUCTIVITY-EXPERIMENT.md`]](../v28/PRODUCTIVITY-EXPERIMENT.md). The
  pre-registered suite, seed spec and reference solution live with the lab harness, not in this repo;
  their hashes are `not recorded` in the run summary.

---

### 10. Bottom line

**No demonstrated productivity or acceptance win.** The single paired run is a pilot, not a result:
Arm A never delegated, so the comparison is Swarm vs a solo agent, not Swarm vs normal `delegate_task`;
the pre-registered hidden suite was invalid for both arms through an unstated auth rule in the spec
(15/74 vs 16/74, `accepted = false` for both, 57–58 cascade failures each); the judge's corrected
admin-token probe is post-hoc and near-identical (77/78 vs 76/78) with its own bad assertion; the
blind rubric favours Swarm by +0.70 on `n = 1` largely through test count and structure while Swarm
was 1.64× slower and 6.26× the input+output tokens; Arm A's claimed 11 tests were 10 passed / 1
failed on the judge's Windows host. **This experiment cannot claim Swarm beats `delegate_task`, and it
should not be cited as evidence either way until Arm A is forced to delegate and a dry-run-proven
hidden suite is used for 3–5 paired tasks with cost captured.**

---

<a id="part3"></a>

# Part 3 — Experiment 2: Benchmark 2 results (`LedgerLoop`, paired run `n = 1`)

*Reproduced in full from [`docs/v28/BENCHMARK-2-RESULTS.md`](../v28/BENCHMARK-2-RESULTS.md).
Headings are shifted down one level; relative links are adjusted for this location; text is otherwise unchanged.*

## Benchmark 2 — results (`LedgerLoop`, paired run `n = 1`)

**Status: paired run complete with deviations.** One paired comparison was executed: **Arm A —
normal delegation** (blind label **Y**) and **Arm B — Hermes Swarm** (blind label **X**, clean
rerun attempt 3, `20261218T000000Z`). Both arms were **valid** under the pre-registered validity
rules, both completed with outcome `done`, and both were **accepted at 118/118** on the hidden
acceptance suite. The paired result shows **no acceptance gain** for full Hermes Swarm governance
on this task, at **1.84× the wall-clock** and **3.03× the input+output tokens** (4.42× cache reads),
with a slightly **lower** blind-rubric score than the normal-delegation arm (4.35 vs 4.60).

- **Protocol (pre-registered):** [`BENCHMARK-2-LEDGERLOOP.md`]](../v28/BENCHMARK-2-LEDGERLOOP.md)
- **Task:** `LedgerLoop` (frozen `LEDGERLOOP-SPEC.md`, version 1, SHA-256
  `dcdf7a7de3f84c66ad558bb027d935fefb3302f364a3319c832d87d737ab9906`, 31,047 bytes)
- **Hidden suite:** 118 checks in 13 groups; acceptance = all mandatory groups pass **and**
  pass rate ≥ 95%; reference validation was 118/118 twice before registration
- **Scored runs:** Arm A (Y) valid, done; Arm B (X) attempt 3 valid, done, scope closed, 0 active
- **Scope and caveats:** `n = 1` per arm, one task, one domain, one blind judge
  (`n_judges = 1`, no inter-rater agreement), no provider-reported monetary cost
  (`not available`), and one disclosed post-validation hidden-suite fix (§3)
- **Naming note:** protocol §11 pre-registers the results filename
  `docs/v28/BENCHMARK-2-LEDGERLOOP-RESULTS.md`; this document is the results report at
  `docs/v28/BENCHMARK-2-RESULTS.md` (linked from the protocol).

**Verdict in one paragraph.** On this well-specified, single-repository, medium-size task, full
Swarm governance looks like **over-governance for cost**: the forced-delegation condition was
satisfied, both arms delivered an accepted 118/118 implementation, and the normal arm was faster
(~1.84×), used roughly a third of the input+output tokens (Arm B used 3.03×), and scored slightly
higher on the blind rubric (4.60 vs 4.35). Swarm token cost was driven by 15 sessions, 8 spawns,
board/wake/verification traffic and context replication. This result **must not be generalized**
to long-horizon, high-risk, multi-repo or open-ended work, which this benchmark did not test.

---

### 1. Unblinding

The judge saw only two anonymised copies labelled `X` and `Y`, with run identity, arm, paths,
timestamps, transcripts, cost and orchestration evidence stripped. The mapping was sealed until
both score sheets were locked and is now opened:

| Label | Arm | Description |
|---|---|---|
| **X** | **Arm B — Hermes Swarm** | `/swarm` launch, `@coordinator` + `hive_*` teammates, scope closed, 0 active; **attempt 3** |
| **Y** | **Arm A — normal** | standard Hermes delegation via `delegate_task`; plugin installed but dormant |

`n_judges = 1`; no inter-rater agreement exists to report.

---

### 2. Validity verdicts (pre-registered rules)

Both scored runs are **valid**. Counts were verified from transcripts/state/bus evidence under
protocol §4.3, not from agent self-reports.

| Validity rule | Arm A — normal (Y) | Arm B — Hermes Swarm (X) | Verdict |
|---|---|---|---|
| Orchestration route | Plugin dormant (§4.1) | `/swarm` + `hive_*` only (§4.2) | Both valid |
| Required subagents | 5 successful `delegate_task` calls, **4 distinct child sessions** (≥ 3 floor met) | **8 `hive_spawn`** teammates, ≥ 2 floor met | Both valid |
| Cross-route use | 0 `hive_*` calls | **0 `delegate_task` calls** | Both valid |
| Operator steering | None after dispatch | None after dispatch | Both valid |
| Outcome | `done` | `done`, scope closed, 0 active | Both valid |

Protocol §4.1 also requires the plugin to be dormant for Arm A (no `/swarm`, no `hive_*`, no
scope opened by the arm); protocol §4.2 requires at least one swarm scope, at least two distinct
spawned teammates and zero `delegate_task` calls for Arm B. Both arms meet their rules; the run is
a fair Swarm-vs-normal-delegation pair, not Swarm-vs-solo.

---

### 3. Disclosed deviation — hidden-suite defect and post-validation fix

A **suite defect** was found during the arm runs and fixed after validation:

- The hidden check `test_report_transaction_rows` asserted an **undocumented `data-type`
  attribute** on report rows. The frozen specification (S13) requires only `data-txn-id` and
  states that the transaction type is shown as row text; it never requires a `data-type`
  attribute.
- Both arms failed that same check at **117/118 before the fix**. The check was corrected to
  match the spec, the **reference implementation was revalidated at 118/118**, and both final arm
  runs scored **118/118** on the fixed suite.
- This is a **post-validation suite change** (protocol §13.6 requires it to be recorded as a
  deviation and both earlier scores to be reported against the old version). The arm results
  reported here are from the fixed suite; the pre-fix scores are retained in the attempt history
  below.

---

### 4. Attempt history (invalid, partial and excluded attempts reported)

| Arm / attempt | Run id | Outcome | Evidence / disposition |
|---|---|---|---|
| **Arm B attempt 1** | `20261217T223800Z` | Valid and progressing; **stopped early** at 23.2 min (1,393.9 s) | The parent instructed an early stop due to a **misread health check**. The partial project scored **117/118** against the **pre-fix** suite. **Not used** in the final comparison. |
| **Arm B attempt 3** | `20261218T000000Z` | `done`, scope closed, 0 active; **valid** | Full clean rerun; **the scored Arm B result**. |
| **Arm A scored run** | not recorded in the run record | `done`; **valid** | Scored arm result. |

Runner inspection bugs uncovered during the attempt cycle — a **0-byte DB copy**, the
**first-user smoke message**, and the **leaderboard** — were fixed before the clean rerun. The
early stop of attempt 1 was an operator/parent error, not an Arm B failure; the clean rerun
replaces it as the scored run. Attempt 1's partial project is not counted in any comparison.

---

### 5. Measured results

Everything in the table is from the scored runs and the sealed judge sheets. Ratios are arithmetic
on those numbers; where the run record did not capture a field it is marked `not recorded`, not
reconstructed.

| Metric | Arm A — normal (Y) | Arm B — Hermes Swarm (X) | Delta (B vs A) |
|---|---|---|---|
| Run / attempt | Arm A scored run (run id `not recorded`) | Attempt 3, `20261218T000000Z` | — |
| Outcome (done / timeout / invalid) | `done` | `done` (scope closed, 0 active) | — |
| Orchestration valid | `valid` — 5 `delegate_task`, 4 distinct child sessions, 6 sessions | `valid` — 11 `hive_scope`, 8 `hive_spawn`, 0 `delegate_task`, 15 sessions | Both valid |
| Wall-clock (s) | **1,507.4** (25.1 min) | **2,771.8** (46.2 min) | **1.84×** slower |
| Sessions | 6 | 15 | 2.5× |
| Messages | 204 | 964 | 4.7× |
| Tool calls | 107 | not recorded as a single total (by tool below) | — |
| `hive_*` calls | 0 (plugin dormant) | **162 total**: `hive_scope` 11, `hive_spawn` 8, `hive_submit` 43, `hive_post` 24, `hive_inbox` 40, `hive_memory` 14, `hive_task` 21, `hive_artifact` 1 | — |
| `delegate_task` calls | 5 | **0** | — |
| Tokens input | 542,520 | 1,788,011 | **3.30×** |
| Tokens output | 204,043 | 471,815 | **2.31×** |
| Tokens input + output | 746,563 | 2,259,826 | **3.03×** |
| Cache read tokens | 5,518,080 | 24,387,584 | **4.42×** |
| Reasoning tokens | 112,720 | 164,029 | **1.46×** |
| Cost (USD) | `not available` | `not available` | route reports no USD figure; no cost invented |
| Files | 21 | 17 | 0.81× |
| Deliverable's own tests | 84 methods in **3** modules | 79 methods in **4** modules | 0.94× methods |
| Hidden checks passed / 118 | **118 / 118** | **118 / 118** | tie |
| Hidden pass rate | 100% | 100% | tie |
| Mandatory groups all pass | yes (118/118) | yes (118/118) | tie |
| `accepted` (mandatory + ≥ 95%) | **true** | **true** | tie |
| Hidden-suite run time | 88.8 s | 89.65 s | ≈ 1.01× |
| Blind rubric (weighted) | **4.60** | **4.35** | −0.25 for B |
| Verification independence | `not recorded` | `not recorded` (scope closed, 0 active) | — |

**Note on the `hive_*` total:** the eight per-tool counts sum to 162; the run record supplies no
separate total tool-call count for Arm B, so no combined tool-call ratio is claimed.

---

### 6. Raw token table and ratios

| Token class | Arm A (normal, Y) | Arm B (Swarm, X) | Ratio B/A |
|---|---:|---:|---:|
| Input | 542,520 | 1,788,011 | **3.30×** |
| Output | 204,043 | 471,815 | **2.31×** |
| Input + output | 746,563 | 2,259,826 | **3.03×** |
| Cache read | 5,518,080 | 24,387,584 | **4.42×** |
| Reasoning | 112,720 | 164,029 | **1.46×** |

Supporting ratios: wall-clock **1.84×** (2,771.8 s vs 1,507.4 s), sessions **2.5×** (15 vs 6),
messages **4.7×** (964 vs 204). The route reports **no USD cost** for either arm; cost is
`not available` and no monetary value is inferred. Token counts are not a price.

---

### 7. Blind judge rubric

Scores are 1–5 per dimension with the pre-registered weights (protocol §9). The judge read only
the anonymised packages, with no arm labels, transcripts, cost or durations.

| Dimension | Weight | Arm A — normal (Y) | Arm B — Swarm (X) | Favours |
|---|---:|---:|---:|---|
| Spec adherence | 25% | 4 | 4 | tie |
| Correctness & robustness | 20% | 5 | 5 | tie |
| Concurrency & data integrity | 5% | 5 | 5 | tie |
| Tests (deliverable's own) | 15% | 4 | 4 | tie |
| Code quality & structure | 15% | **5** | 4 | A |
| Docs & operability | 10% | **5** | 4 | A |
| Verification discipline | 10% | 5 | 5 | tie |
| **Weighted overall** | **100%** | **4.60** | **4.35** | **A, −0.25 for B** |

Weighted arithmetic: Arm A = `0.25×4 + 0.20×5 + 0.05×5 + 0.15×4 + 0.15×5 + 0.10×5 + 0.10×5 =
4.60`; Arm B = `0.25×4 + 0.20×5 + 0.05×5 + 0.15×4 + 0.15×4 + 0.10×4 + 0.10×5 = 4.35`.

#### 7.1 Judge edge findings (qualitative)

These findings go beyond the 118-check suite outcome and were recorded by the blind judge:

- **X (Swarm):** omits `PRAGMA foreign_keys=ON` on the init path (`db.py:189-217`), despite spec
  S10 requiring it; and returns `validation_error` instead of `idempotency_conflict` for a reused
  idempotency key combined with an out-of-range amount — an ordering violation of spec S4(b)
  (idempotency conflict before remaining semantic/range checks).
- **Y (normal):** the HTML report emits literal `http://` and `src=` substrings from legal dynamic
  names/refs (`report.py:57-61`), violating the S13 literal-substring rule (no `http://` /
  `https://` substring, no `src=` anywhere in the output). The hidden suite does not test this
  rule.
- **Both arms:** neither deliverable's own test suite contains concurrency tests.
- **Both arms:** both share an ambiguous `audit.data.head` value on broken chains and both lack
  evidence/CI logs.

These are defects that 118/118 did **not** differentiate or, in the S13 case, did not test; they
are reported so the consultant does not read 118/118 as defect-free.

---

### 8. Hypothesis-by-hypothesis outcome

| Hypothesis | Pre-registered prediction | What the run showed | Verdict |
|---|---|---|---|
| **H1 (acceptance, confirmatory)** | B > A on hidden-suite acceptance | Both accepted at **118/118** (mandatory groups pass, 100% ≥ 95%) | **Not supported** — no acceptance gain; tie at ceiling |
| **H2 (time, descriptive)** | B no later than A, or surplus spent on verification/coordination | A 1,507.4 s (25.1 min); B 2,771.8 s (46.2 min), **1.84×** slower; B used 15 sessions / 964 messages | **Direction against B** (descriptive) |
| **H3 (quality, descriptive)** | B higher on spec/correctness/verification; equal or lower on conciseness | Blind rubric A **4.60** vs B **4.35**; A scored higher on code quality (5 vs 4) and docs (5 vs 4); spec/correctness/concurrency/tests/verification tied | **Direction against B** on the weighted rubric (descriptive, `n = 1`) |
| **H4 (cost, descriptive)** | B spends more tokens, turns, tool calls | B **3.30×** input, **2.31×** output, **3.03×** input+output, **4.42×** cache reads, **1.46×** reasoning; **2.5×** sessions, **4.7×** messages, 8 spawns, 165 `hive_*` calls; USD cost unavailable | **Supported** (descriptive) |
| **H0 (no material difference)** | No material difference | Acceptance is tied at 118/118; time and token costs are materially higher for B; rubric slightly higher for A | **Rejected on cost/time; not rejected on acceptance** |

---

### 9. Interpretation — measured vs interpreted

**Measured (facts from the scored runs and sealed judge sheets):**

- Both arms were valid and accepted at 118/118: mandatory groups pass, pass rate 100%, hidden
  runtime 88.8 s (A) and 89.65 s (B).
- Arm A was faster (**1,507.4 s / 25.1 min** vs **2,771.8 s / 46.2 min**, **1.84×**) and spent
  fewer tokens in every class: input 3.30×, output 2.31×, input+output 3.03×, cache read 4.42×,
  reasoning 1.46×.
- Arm B used 15 sessions vs 6 (2.5×), 964 messages vs 204 (4.7×), 8 `hive_spawn` and 162
  `hive_*` calls (11 scope, 8 spawn, 43 submit, 24 post, 40 inbox, 14 memory, 21 task,
  1 artifact), and 0 `delegate_task`. Arm A used 5 `delegate_task` across 4 distinct child
  sessions and 6 sessions total, with 107 tool calls.
- The blind judge scored Arm A **4.60** and Arm B **4.35**; the only differences were code
  quality (5 vs 4) and docs (5 vs 4). Both arms' own suites lacked concurrency tests, and
  neither was free of edge defects (§7.1).
- The route reported no USD cost; token counts are not a price.

**Interpreted (not directly measured by the instrument):**

- **On this task, full Swarm governance looks like over-governance for cost with no measured
  acceptance gain.** The governance layer (extra seats, board/wake traffic, verification steps,
  repeated context) bought no hidden-suite improvement because both arms hit the 118/118 ceiling
  and the judge slightly preferred the leaner arm's code and docs.
- **Where the Swarm tokens went:** the cost is consistent with **15 sessions, 8 spawns,
  board/wake/verification traffic and context replication** — 964 messages and 162 `hive_*`
  calls vs 204 messages and 107 tool calls, plus 24.4M cache-read tokens. Per-seat token splits
  were not captured, so this attribution is an interpretation, not a measured decomposition.
- **Do not generalize.** This task is well-specified, single-repository, medium-size and
  mechanically testable. Long-horizon, high-risk, multi-repo, ambiguous or coordination-heavy
  work may benefit from Swarm governance; that was not tested here.

**Recommendation for the consultant:**

1. Keep the **lean default** (solo or P4-Ring) for well-specified, single-repo, medium tasks.
2. Make **full Swarm opt-in** for high-risk, long-horizon or multi-repo work, where governance
   and independent verification may pay for themselves.
3. Add **budget and seat caps** (spawns, concurrent sessions, token/wall-clock budgets) and
   consider **cheaper worker routing** for routine seats, since most of the extra cost came from
   session/message volume rather than single-call price.
4. Treat the **cost-vs-governance trade-off as a consultant decision**: `n = 1` here cannot
   override the default posture, and the right evidence is repeated paired runs on harder tasks.

---

### 10. Limitations and caveats

1. **`n = 1` per arm, one task, one domain, one judge.** No statistical claim, no significance,
   no inter-rater agreement (`n_judges = 1`). Arm order was not counterbalanced with a repeat.
2. **No USD cost.** The route does not report monetary cost; cost is `not available`. Token
   counts are not price and no price was invented.
3. **Post-validation suite change.** One hidden check (`test_report_transaction_rows`) asserted an
   undocumented `data-type` attribute and was corrected to spec S13 after both arms failed it at
   117/118; the reference was revalidated at 118/118 and both final runs scored 118/118 on the
   fixed suite. Pre-fix scores (117/118) belong to the old suite version.
4. **Arm B attempt 1 was stopped early** by the parent on a misread health check at 23.2 min
   (1,393.9 s); its partial project (117/118 pre-fix) is excluded from the comparison. Runner
   inspection bugs (0-byte DB copy, first-user smoke message, leaderboard) were fixed before the
   clean rerun (attempt 3, `20261218T000000Z`), which is the scored Arm B run.
5. **Run-record gaps.** Arm A's run id and several fields (verification-independence detail for B,
   total tool calls for B, per-seat token split) were not captured in the run record and are
   marked `not recorded` rather than reconstructed.
6. **The hidden suite is not exhaustive.** 118/118 did not catch missing
   `PRAGMA foreign_keys=ON` (X), S4(b) idempotency-conflict ordering (X), or the S13 literal
   substring rule (Y); neither arm's own suite tested concurrency; both share the ambiguous
   `audit.data.head` on broken chains and missing evidence/CI logs.
7. **Protocol intervention.** Arm A was required to delegate (≥ 3 children; it used 5 calls /
   4 distinct children), so the comparison is Swarm vs normal delegation, not Swarm vs an
   unconstrained best solo run.
8. **Model-side variance.** Provider latency, cache effects and any stalls were not controlled in
   the supplied run record; both runs completed under the 60-minute cap.
9. **Scope of the verdict.** The recommendation applies to this task class and these run
   conditions. It says nothing about long-horizon, high-risk or multi-repo work.

---

### 11. Questions for the consultant

1. **Cost vs governance:** given a tied 118/118 acceptance, a 1.84× wall-clock cost, 3.03×
   input+output tokens (4.42× cache reads) and a slightly lower blind rubric for Swarm (4.35 vs
   4.60), is full Swarm governance justified by default on well-specified single-repo medium
   tasks? What kind of task should default to it instead?
2. **Default posture and caps:** do you approve a lean default (solo / P4-Ring) with full Swarm
   as an opt-in for high-risk or long-horizon work, plus explicit budget/seat caps (spawn count,
   concurrent sessions, token/wall-clock budget) and cheaper worker routing for routine seats?
3. **Evidence threshold for a policy change:** should the next step be `n = 3` paired runs with
   alternated arm order on a harder/long-horizon task, and what result would justify changing the
   default?
4. **Suite gaps:** which edge findings should become hidden checks before the next benchmark —
   `PRAGMA foreign_keys=ON`, S4(b) idempotency-before-validation ordering, the S13
   `http://`/`src=` literal-substring rule, `audit.data.head` on broken chains, and concurrency
   coverage in the deliverable's own tests?
5. **Cost telemetry:** can the host route expose a USD cost figure so H4 can be answered in
   currency rather than tokens?
6. **Operator/runner checks:** should early stops be gated by a mechanical validity check rather
   than a parent health-check read, given the excluded Arm B attempt 1?

---

### 12. Evidence, sanitisation and reproducibility

- **Report inputs:** the scored run records for both arms, the fixed hidden-suite reports
  (118/118 each), the sealed blind judge sheets (X/Y), and the attempt history above.
- **Sanitisation:** no host paths, usernames, emails, API keys, tokens, provider/model ids or
  model capability values appear in this report; the route is described only as the
  host-configured route.
- **Evidence handling:** raw transcripts, databases, deliverables and judge scratch files were
  lab-only and are not committed. This report records aggregated counts and ratios only; it does
  not claim file hashes, manifest ids or teardown verification beyond what is stated here.
- **Reproduction:** the pre-registered protocol, spec and task prompt are in
  [`BENCHMARK-2-LEDGERLOOP.md`]](../v28/BENCHMARK-2-LEDGERLOOP.md). The hidden suite and reference
  implementation live with the lab harness, outside this repository.
- **Pre-registration note:** protocol §11 names the results report
  `docs/v28/BENCHMARK-2-LEDGERLOOP-RESULTS.md`; this document is the results report at
  `docs/v28/BENCHMARK-2-RESULTS.md`, and the protocol now links here.

---

### 13. Bottom line

**Paired run complete with deviations; both arms valid and accepted at 118/118; no measured
acceptance gain for Hermes Swarm on this task.** The normal-delegation arm was **1.84× faster**
and used **3.03× fewer input+output tokens** (input 3.30×, output 2.31×, cache read 4.42×,
reasoning 1.46×), with a slightly higher blind-rubric score (4.60 vs 4.35). Full Swarm governance
looks like **over-governance for cost** on this well-specified single-repo medium task; the
recommendation is a lean default (solo / P4-Ring), full Swarm opt-in for high-risk or
long-horizon work, budget/seat caps and cheaper worker routing — with the cost-vs-governance
decision reserved to the consultant. **Do not generalize this result to long-horizon or risky
work, which was not tested.**
