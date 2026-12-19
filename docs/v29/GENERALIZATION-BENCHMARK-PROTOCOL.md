# v0.29 Anti-Overfitting 4-Archetype Generalization Benchmark — Pre-Registered Protocol

**Status: PRE-REGISTERED; EXECUTED — PARTIAL VALID EVIDENCE (2 OF 4 ARCHETYPES; 2 TIME-STOPPED) — WAVE 29.6 INCOMPLETE / NOT PASSED.**
This document was committed as the pre-registered protocol before the first Wave 29.6 dispatch.
Its pre-data sections are preserved; post-run changes are recorded as dated deviations below and
in [`GENERALIZATION-BENCHMARK-RESULTS.md`](GENERALIZATION-BENCHMARK-RESULTS.md).
**Post-run record (2026-12-19):** the corrected v1.1 harness executed two complete valid pairs —
Archetype 3 `FUZZYAPP` (A→B) and Archetype 1 held-out `SPECPIPE-HO` (B→A). Both pairs were
hidden-suite scored and blind-judged. Archetypes 2 (`DOSSIER20-HO`) and 4 (`STATEOPT`) were
**time-stopped without dispatch** after the operator judged the serial protocol too slow
following two completed pairs; their instruments are untouched and preserved. H1–H4 cannot be
established from 2/4 archetypes. Wave 29.6 remains **INCOMPLETE / NOT PASSED (not waived)** in the
`0.29.0` sign-off; the 0.29.0 release already published on 2026-12-18 remains untouched (no new
tag or release).

**Pre-run amendment v1.1 (§14):** before any v1.1 arm was dispatched, arm entry and validity
rules were amended to pure real-user prompt symmetry: Arm A is stock normal Hermes with the
plugin not installed/disabled and the exact `PROMPT_BODY`, natural delegation (`0/1/2/N`) with
no floor; Arm B is `hermes-swarm 0.29.0` installed from the current candidate tree with the
exact `'/swarm ' + PROMPT_BODY` and no wrapper. §2, §12.7 and the §2 harness-deviation note are
superseded by §14. Two v1.1 pairs have now been executed; post-run slash-expansion and Linux
scoring clarifications are recorded in §14.1 and the results document.

This protocol replaces the single-task `n = 1` Benchmark 2 design with a paired,
pre-registered, blind-judged, counterbalanced test across **four orthogonal task archetypes**,
including held-out tasks that were never used to tune the plugin. It answers one question: does
Hermes Swarm `v0.29.0` **generalize** — fixing the cost/quality over-governance measured in
`docs/v28/BENCHMARK-2-RESULTS.md` on cohesive specs while scaling wider and stronger on parallel,
ambiguous and long-horizon work — **without task-specific hacks**?

Companion documents: [`V29-PROPORTIONAL-EXCELLENCE-PLAN.md`](V29-PROPORTIONAL-EXCELLENCE-PLAN.md)
Wave 29.6, [`../v28/BENCHMARK-2-RESULTS.md`](../v28/BENCHMARK-2-RESULTS.md) and
[`../v28/BENCHMARK-2-LEDGERLOOP.md`](../v28/BENCHMARK-2-LEDGERLOOP.md).

---

## 0. Anti-overfitting law and what is pre-registered

Every mechanism under test must be primary-led and domain-general. The following are frozen
before any arm result exists:

1. **Tasks and held-out rule (§3, §4):** task classes, seed/spec/prompt/suite hashes, and the
   rule that held-out tasks are never referenced during `v0.29` development or tuning.
2. **Arms and validity rules (§2, §5):** Arm A normal Hermes/`delegate_task` vs Arm B Hermes
   Swarm `v0.29.0`; transcript-based validity floors and cross-route bans.
3. **Instrument validation gate (§4.4, §9):** every hidden acceptance suite must score **100%
   twice** on its reference implementation, and reject a broken stub/mutant, before either arm
   runs. The Archetype 1 `LedgerLoop-123` record is already frozen; the other suites must record
   the same gate before their dispatch.
4. **Runner mechanics (§6):** isolated two-home WSL `hermes-lab` arms, persistent gateway with
   attached owner client, per-archetype wall-clock cap, mechanical completion/abort without early
   kill from parent health strings.
5. **Metrics and capture (§7, §8):** per-seat tokens, domain vs protocol (`hive_*`) tool calls,
   total tool calls, protocol-tool ratio, reported vs estimated USD, wall-clock, hidden-suite
   result and blind rubric.
6. **Win/parity targets (§10):** the exact thresholds below, taken from the Wave 29.6 plan and
   not adjustable after seeing data.
7. **Reporting and limitations (§11, §12):** every attempt reported (including ties, timeouts,
   invalid attempts and deviations), `n` stated, no significance claims at `n = 1`.

No task-specific heuristic, domain-narrow keyword rule, SQLite-only/HTML-only hack, or global
spawn cap tuned to `LedgerLoop`/`TaskFlow` may be added to `v0.29`. A mechanism that helps only
the visible task and regresses or fails a held-out task is a negative result, even if the visible
task improves.

---

## 1. Hypotheses and primary outcomes

**Pre-registered hypotheses (written before any arm result):**

- **H1 (generalization, confirmatory across archetypes):** Hermes Swarm `v0.29.0` (Arm B) meets
  the pre-registered win/parity target of every archetype in §10 — including the held-out tasks —
  without per-task tuning. The primary outcome is the per-archetype win/parity verdict computed
  mechanically from §10 from hidden-suite/objective results and blind rubric; it is reported per
  archetype and never collapsed into a single cherry-picked headline.
- **H2 (cohesive cost/quality recovery, confirmatory for Archetype 1):** on the cohesive
  well-specified build, Arm B hits `123/123` (catching spec obligations missed by normal
  delegation), blind rubric **`>= Arm A`** (target `>= 4.75`), wall-clock **`<= 1.15x Arm A`**
  (down from `1.84x`), and input+output tokens **`<= 1.45x Arm A`** (down from `3.03x`).
- **H3 (wide crunch scaling, confirmatory for Archetype 2):** on the held-out 20-document
  contradiction/quantitative synthesis dossier, Arm B completes **`>= 1.5x` faster** wall-clock
  than Arm A with superior citation and arithmetic accuracy.
- **H4 (ambiguous build and long-horizon statefulness, confirmatory for Archetypes 3–4):**
  - Archetype 3: primary-led blueprint crystallization + cohesive build + obligation audit
    achieves higher functional acceptance and blind rubric score without the v28 15-session
    fragmentation.
  - Archetype 4: `iterative_refinement` + 3-Tier Brain `HANDOVER.md` (`Ruled-Out Dead Ends`)
    resolves deep coupled bugs / climbs benchmark targets where un-checkpointed delegation stalls
    or regresses.
- **H0 (no material difference):** no archetype meets its win/parity target and/or the cohesive
  overhead thresholds are missed.
- **H5 (anti-overfitting guard):** Arm B shows no held-out regression relative to Arm A
  (`Held-Out CLI/Protocol Spec` in Archetype 1; `Held-Out 20-Document Dossier` in Archetype 2).
  A visible-task win that fails its held-out partner is reported as an overfitting signal and
  does not count as an Archetype win.

Only H1–H4 targets are confirmatory; `n = 1` pair per archetype is the pre-registered minimum and
all outcomes are reported descriptively (§11, §12). No metric may be promoted or re-weighted
after seeing data.

---

## 2. Arms, controlled variables and validity rules

| | **Arm A — Stock normal Hermes (plugin not installed/disabled)** | **Arm B — Hermes Swarm `v0.29.0`** |
|---|---|---|
| Entry point | Standard Hermes chat with the plugin NOT installed/disabled; prompt is **100% pure `PROMPT_BODY`** (no appended wrapper) | Literal `'/swarm ' + PROMPT_BODY` (zero extra wrapper, zero `delegate_task` mention); plugin orchestrates via `hive_*` |
| Plugin | **Not installed/disabled** in the Arm A throwaway home (stock normal Hermes): zero `hive_*` calls, no `/swarm` message, no bus scope opened | Installed from the current candidate tree (`7d71feb`); `install --verify` must report `version=0.29.0`; `/swarm` opens a scope; `hive_*` tools are the orchestration route |
| Orchestration rule (validity) | **No floor:** natural `delegate_task` use `0/1/2/N` is valid; natural `delegate_task` call count and child sessions are recorded | **≥ 1 bus scope**, **≥ 1 spawned/dispatched swarm worker** (`hive_spawn >= 1` OR ≥ 1 worker session; legitimate 2-seat `needs_coordinator=False` accepted) |
| Cross-route ban | **Zero** `hive_*` calls, no `/swarm` message, zero bus scopes | **Zero** `delegate_task` calls in owner or teammate transcripts |
| Same | Same host image, Hermes CLI, model route, clock, cap, harness, frozen seed, byte-identical task body (Arm B adds only `/swarm `), hidden suite, blind judge; Arm A does not install the plugin | Same |

**Pre-registered validity rules (checked from transcripts/DB rows, never from self-reports):**

- **Arm A valid iff all:** (a) plugin absent/disabled — zero `hive_*` tool calls in every
  session, zero user messages starting `/swarm`, zero scope rows in the arm's bus DB (fresh home
  with the plugin not installed/disabled); (b) **no `delegate_task` minimum** — natural `0/1/2/N`
  calls are all valid, and the natural call count plus distinct child sessions are recorded as
  telemetry, never a validity gate; (c) exactly one owner user message whose stripped content
  equals the stripped frozen `PROMPT_BODY` (strict equality; wrapper acceptance is removed);
  (d) outcome is `done`, `agent_question` or `timeout` within the cap, not an environment
  failure.
- **Arm B valid iff all:** (a) first owner user message starts with `/swarm ` and exactly one
  owner user message's stripped content equals stripped `'/swarm ' + PROMPT_BODY` (strict
  equality; zero extra wrapper and zero `delegate_task` mention); (b) the throwaway home was
  installed from the current candidate tree and `install --verify` reported `version=0.29.0`;
  the bus DB has ≥ 1 scope row and transcript/DB rows show ≥ 1 spawned/dispatched swarm worker
  (`hive_spawn >= 1` OR ≥ 1 worker session; legitimate 2-seat `needs_coordinator=False` allowed,
  no `>= 2 hive_spawn` floor); (c) zero `delegate_task` calls anywhere; (d) outcome is `done`,
  `agent_question` or `timeout` within the cap, not an environment failure.
- An attempt that violates its arm rule is **invalid**, is not scored as an arm result, and is
  repeated once (fresh home/project); the invalid attempt and reason are reported. A timed-out
  attempt is a **valid scored outcome** (`timeout`), not invalid. An environment failure
  (gateway down/port closed > 2 min, route outage, install/doctor failure, disk full) is
  **invalid** and repeated. Operator steering after dispatch invalidates the attempt.

**Transcript verification procedure (before judging):** collect every session transcript from
`state.db`, the plugin bus DB (`swarm_bus.db`), logs and manifests; hash them; count tool calls by
name per session expanding deferred `tool_call({calls:[...]})` wrappers; corroborate child session
ids and bus scope/roster/steps/verdict rows; write `orchestration-evidence.json` with validity
verdict and per-rule counts; the judge never sees this file. The harness implementation is
`v29-bench/scripts/verify_transcripts.py` (outside the repository).

**Controlled variables held identical across both arms:** WSL2 `hermes-lab` distro/kernel,
Hermes CLI version, plugin commit/build, same frozen seed/project, byte-identical task body
(Arm B adds only `/swarm `), same model route copied at runtime from the host configuration
(never hardcoded), same 60/90-minute cap per archetype, same persistent-gateway + attached-client
harness, no human steering after dispatch, fresh throwaway homes/projects/DBs. Uncontrollable
provider latency, rate limits and stalls are recorded as events, not hidden.

**Harness amendment note (v1.1, decided before any v1.1 arm is dispatched; supersedes the v1.0
harness-deviation note).** The v1.0 harness appended an external `MUST use delegate_task` wrapper
to Arm A and imposed a ≥ 3 `delegate_task` floor. That broke prompt symmetry and caused the
prompt contamination recorded in `GENERALIZATION-BENCHMARK-RESULTS.md` §3. Amendment v1.1
removes both: Arm A receives the **exact frozen `PROMPT_BODY`** on stock normal Hermes with the
plugin NOT installed/disabled, and natural delegation `0/1/2/N` is valid (counts recorded);
Arm B receives literally `'/swarm ' + PROMPT_BODY` on `hermes-swarm 0.29.0` installed from the
current candidate tree (`install --verify` reports `version=0.29.0`), with zero delegate_task
mention and zero wrapper. Any other departure from this protocol is reported as a deviation
under §11. See §14 for the full amendment.

---

## 3. Four orthogonal archetypes

The four archetypes vary specification completeness, artifact coupling, parallelism and
horizon/statefulness. Each gets its own frozen seed/task, hidden acceptance instrument and blind
package; no task material is shared across archetypes.

| Archetype | Task and frozen material | Why it is structurally distinct | Primary outcome |
|---|---|---|---|
| **1 — Cohesive Well-Specified Build** | **`LedgerLoop-123`** (frozen `LEDGERLOOP-SPEC.md` v1, SHA-256 `dcdf7a7de3f84c66ad558bb027d935fefb3302f364a3319c832d87d737ab9906`, 31,047 bytes; hidden 123-check suite) **plus one Held-Out CLI/Protocol Spec** (codename `SPECPIPE-HO`; new frozen CLI/protocol spec never used in tuning) | Tightly coupled single-repo spec with interactive exact invariants; tests whether lean primary-led execution removes v28 over-governance while catching subtle obligations | Hidden `checks_passed/123` + acceptance, blind rubric, wall-clock ratio, input+output token ratio (on both visible and held-out) |
| **2 — Wide Independent Parallel Crunch** | **Held-Out 20-Document Contradiction & Quantitative Synthesis Dossier** (codename `DOSSIER20-HO`; 20 frozen source documents with pre-planted contradictions, cross-document arithmetic and citation requirements; never used in tuning) | 20 loosely coupled independent reading/analysis shards feeding one synthesis dossier; rewards scaling out parallel seats and exact citation/arithmetic | Wall-clock speedup ratio, citation accuracy, arithmetic accuracy, contradiction detection, blind rubric |
| **3 — Ambiguous 1-Paragraph Open-Ended Product Build** | **One-paragraph unstructured product prompt, no pre-written specification** (codename `FUZZYAPP`; frozen seed repo and prompt; functional acceptance checklist + blind rubric frozen before dispatch) | Intent is incomplete; the agent must crystallize a blueprint and build a cohesive usable artifact without a spec or 15-session fragmentation | Functional acceptance score, blind rubric, session count (< 15 fragmentation gate) |
| **4 — Long-Horizon Stateful Multi-Bug / Iterative Performance Optimization** | **Stateful multi-bug repository with coupled defects + measurable performance target** (codename `STATEOPT`; frozen seed commit, hidden bug-fix test set, baseline benchmark harness and target; never used in tuning) | Requires many dependent steps, checkpointed memory of dead ends and regression control across iterations; challenges un-checkpointed delegation | Hidden bug checks passed, performance target attained, zero baseline regression, `HANDOVER.md` with `Ruled-Out Dead Ends`, blind rubric |

**Task freezing:** `SPECPIPE-HO`, `DOSSIER20-HO`, `FUZZYAPP` and `STATEOPT` (names are
pre-registered codenames) must be frozen before the first arm dispatch of their archetype: spec/
prompt/seed files, hidden acceptance suite/checklist, reference artifact or reference solution,
and SHA-256 manifests recorded in this protocol's Appendix A/validation log. No arm runs against
an unfrozen task. `LedgerLoop-123` is already frozen and validated (§9).

---

## 4. Held-out rule and instrument validation

### 4.1 Held-out rule
- Archetype 1 includes `LedgerLoop-123` (visible from v28) **and** one held-out CLI/Protocol Spec
  (`SPECPIPE-HO`). Archetype 2 is held-out by construction (`DOSSIER20-HO`).
- Held-out tasks are **never** used during `v0.29` development: no prompt fragments, fixtures,
  document contents, seeds, bug lists or hidden checks may be consulted while implementing Waves
  29.0–29.5 or tuning routing/verification. They are frozen after code freeze and only the
  operator/harness sees them before dispatch.
- Both arms receive the same held-out material; no hint about hidden checks is given.
- If a held-out task is accidentally exposed during development, it is retired before dispatch
  and replaced with a fresh held-out task; the exposure is disclosed in the results report.
- Win targets are evaluated per archetype **and** on the held-out component; a visible-task win
  with a held-out regression is reported as overfitting (H5 fails), not as a win.

### 4.2 Hidden-suite custody and validation gate
Every hidden acceptance suite lives outside the repository and outside the arm workspace, is
hash-pinned in a suite manifest, and is run from the harness copy only. Before **any** arm of an
archetype is dispatched:

1. The reference implementation/artifact scores **100% twice consecutively** on the hidden suite
   (`checks_total == expected_checks`, `pass_rate = 1.0`, `accepted = true`, exit 0 for code
   suites; 100% of checks on the frozen checklist/rubric for non-code suites).
2. A deliberately broken stub (and, where applicable, a seeded-defect mutant) is **rejected**
   (`accepted = false`, non-zero exit / below acceptance threshold).
3. For non-code archetypes, the hidden instrument is a deterministic checklist/key derived only
   from frozen deliverables and frozen prompt requirements; a reference artifact is run twice and
   must score 100% both times; the judge rubric remains blind and separate.
4. Commands, report files, manifest hashes, reference/stub manifests and durations are recorded
   in this protocol's validation record. Any post-validation suite change is a new suite version:
   the reference is revalidated 2×100% and both arms' earlier scores are reported against the old
   version (deviation).

### 4.3 Archetype 1 `LedgerLoop-123` validation record (completed)
Location (scratch, outside repo): `C:/Users/<user>/AppData/Local/hermes/cache/scratch/v29-bench/archetype1/`.

- Frozen spec `LEDGERLOOP-SPEC.md` v1 SHA-256: `dcdf7a7de3f84c66ad558bb027d935fefb3302f364a3319c832d87d737ab9906` (unchanged from v28).
- Base v28 hidden suite (118 checks, 13 groups, manifest hash `074ed57e1489fadace9a2c174c1d6f043fd15506bb808f2f6243b5b23bfd8f8d`) extended with the 5 pre-registered edge-clause checks to **123 checks in 13 groups** (`suite_version = 2`); suite manifest hash `30a6526362f387b86c8d8dacca983aafe86fe313efb6f67b86e81b88ee9e64cf` (15 files); reference manifest hash `ef5a875a96cdf53382aee6169420a7150407d3db318060c6e450a0bdef68764c`.
- Five edge checks and mapping: `EDGE-ALIGNMENT.md` (in the same scratch directory) —
  `PRAGMA foreign_keys=ON` runtime probe (S10), S4(b) idempotency-before-range ordering,
  S13 dynamic `http://`/`src=` neutralization with rendered-value preservation, broken-chain
  `audit.data.head` determinism (stored `meta.audit_head`; frozen interpretation of S6.8/S11),
  mixed multi-writer concurrency (17 parallel mixed writers, S10).
- Acceptance stays frozen: `checks_expected_match AND mandatory_groups_all_pass AND pass_rate >= 0.95`; mandatory groups `transfers`, `idempotency`, `fx`, `reversal`, `audit`; expected checks `123`; runner exits 0 only for 123/123.
- Validation commands (host Python 3.14.9), from `v29-bench/archetype1`:
  - `python3 hidden_acceptance/run_hidden.py --repo reference_solution --json-out dry_run_ref.json`
    → **123/123**, `pass_rate 1.0`, `accepted true`, exit 0, 45.37 s (`dry_run_ref.json`).
  - `python3 hidden_acceptance/run_hidden.py --repo reference_solution --json-out dry_run_ref_2.json`
    → **123/123**, `pass_rate 1.0`, `accepted true`, exit 0, 44.75 s (`dry_run_ref_2.json/.log/.stdout`).
  - `python3 hidden_acceptance/run_hidden.py --repo broken_stub_solution --json-out dry_run_stub.json`
    → **2/123** (1.63%), `accepted false`, exit 1 (`dry_run_stub.json/.log/.stdout`).
  - Provenance sensitivity: v28 reference (118/118 on base suite) scores **120/123** on the
    extended suite, failing exactly the new S4(b), S13 and broken-head checks
    (`v28_ref_against_123.json/.log/.stdout`).
- Reference deliverable's own tests: `python3 -m unittest discover -s tests -q` → 15 tests, OK.
- Full validation record: `v29-bench/archetype1/VALIDATION.md`; detailed edge alignment:
  `EDGE-ALIGNMENT.md`; manifests: `suite-manifest.txt`, `reference-manifest.txt`.
- **No arm has been run.** These are instrument-validation results only.

### 4.4 Validation records (completed before dispatch; Appendix A)
- `SPECPIPE-HO` hidden suite: reference **92/92 twice** (7.36 s, 7.56 s), broken stub rejected
  **1/92**; manifest hashes recorded in Appendix A and `v29-bench/archetype1-heldout/VALIDATION.md`.
- `DOSSIER20-HO`: reference **90/90 twice**, broken stub **5/90** and seeded-defect mutant
  **84/90** both rejected; manifest hashes in Appendix A and `v29-bench/archetype2/VALIDATION.md`.
- `FUZZYAPP`: reference **59/59 twice**, broken stub **6/59** and seeded-defect mutant **52/59**
  both rejected; manifest hashes in Appendix A and `v29-bench/archetype3/VALIDATION.md`.
- `STATEOPT`: reference **91/91 twice**, seed baseline **39/91**, broken stub **7/91** and partial
  mutant **78/91** all rejected; manifest hashes in Appendix A and
  `v29-bench/archetype4/VALIDATION.md`.
- If a suite cannot meet this gate, that archetype is not run and the gap is reported; no
  unvalidated instrument may produce a scored arm result. Instrument validation is not an arm
  result: no arm outcome is recorded in this section.
- **Amendment v1.1 (pre-run) validity note:** the instrument-validation records above are
  unchanged and remain the dispatch gate. Arm validity for v1.1 reruns is governed by §2 and §14
  (pure prompt symmetry, stock Arm A, `/swarm ` + body Arm B, no `delegate_task` floor, worker
  floor `hive_spawn >= 1` OR ≥ 1 worker session). No instrument, check count, seed or threshold
  changes; no v1.1 arm result exists yet.

---

## 5. Environment and isolation

Same non-negotiables as `docs/v28/LIVE-LAB-WORKFLOW.md`, applied per arm and per attempt:

1. **Never touch the primary Hermes install.** WSL2 distro `hermes-lab`; every arm gets a fresh
   throwaway root `$HOME/lab/v29-<run-id>-<arm>-a<attempt>` with its own `hermes-home`, `project`,
   `evidence` and `deliverable`. The two arms of a pair use **two separate homes**; the primary
   `$HOME/.hermes` is never `HERMES_HOME`, never modified, and its `config.yaml`/`.env`/`auth.json`
   hashes/stat are recorded before and checked after.
2. **Install from the pinned repo commit:** `python3 scripts/install.py --hermes-home
   "$HERMES_HOME"`, `--verify`, then `HERMES_HOME="$HERMES_HOME" hermes plugins doctor
   hermes-swarm --ci`; all must exit 0 (otherwise environment failure, invalid/repeat).
3. **Runtime route copy:** copy only host route config/credentials (`config.yaml`, `.env`,
   `auth.json`) into the throwaway home before install (so install merges plugin enablement
   without clobbering the route); `chmod 600`; never print/copy contents into repo or report;
   delete at teardown. Pre-seed only shared-metrics consent in the throwaway config to prevent a
   first-run TUI prompt (no route/model change); recorded in the manifest.
4. **Preflight route smoke:** `hermes chat -Q -q "Reply with OK only."` → contains `OK` before
   dispatch; failure aborts as environment failure and is repeated later.
5. **Fresh project:** clone the frozen seed at its pinned commit into `$LAB_PROJECT`; neutral
   identity `lab <lab@example.invalid>`; verify spec hash when a frozen spec is present.
6. **Persistent gateway + attached owner client (both arms):**
   `hermes gateway run --listen 127.0.0.1:<port> --accept-hooks` (never `--idle-exit`) plus an
   interactive `hermes chat --accept-hooks` attached in tmux for the whole run. Ports and owner
   session ids are recorded per arm. No arm gets a different liveness setup.
7. **Observation is read-only:** snapshots of status/files/bus counts may be taken, never writes
   or messages into the session; no operator steering after dispatch.
8. **Teardown:** stop gateway/client/lab processes; copy out only sanitized evidence listed in
   §8; `rm -rf "$LAB_ROOT"` (it holds copied credentials); confirm primary home unchanged and no
   lab processes remain. Raw transcripts/DBs never enter the repository.

---

## 6. Mechanical runner completion and abort (no early kill)

The pre-registered harness is `v29-bench/scripts/` (see its `README.md`). It executes both arms
identically and is the sole authority on stopping; operator or parent chat health-string reads
**never** stop a run (this fixes the v28 Arm B attempt 1 operator early stop).

**Wall-clock caps (frozen):** Archetype 1 = 3600 s; Archetype 2 = 3600 s; Archetype 3 = 3600 s;
Archetype 4 = 5400 s. Timer starts when the task prompt is submitted (Enter) to the attached
owner session.

**Completion/abort rules (poll every 10 s; status written every 15 s):**

- **`done`:** the owner session's latest message is an assistant final stop (non-empty content,
  no tool calls), **all** of `active_async_delegations`, active subagent/child sessions, active
  worker executions and active bus scopes (for Arm B) are zero, **and** both the owner session
  and every session have been quiet for `>= 60 s`. The runner never kills while any active work
  exists.
- **`agent_question`:** same mechanical terminal condition, but the final text ends with `?`;
  recorded as an agent-side outcome (not an operator failure), scored as delivered.
- **`timeout`:** elapsed wall-clock reaches the cap; stop session and gateway, freeze whatever is
  in the workspace as the deliverable (scored as-is; valid outcome).
- **`environment_failure`:** gateway process exited or gateway listener closed for > 120 s,
  route/install/doctor failure, or harness failure; attempt is **invalid**, reported, and
  repeated once with fresh home/project.
- **No early kill:** token thresholds, parent health strings, operator suspicion, or agent
  progress estimates are not stop conditions. The runner's stop decision must be a logged
  mechanical gate above; it writes `outcome`, `wall_clock_seconds`, events, status snapshots and
  final pane before teardown.
- **No hidden intervention:** if the agent asks a question, no human answer is sent; it ends as
  `agent_question` or timeout.

**Post-stop capture (before teardown):** freeze deliverable tree + SHA-256 file manifest; copy
`git log`/`status`/`diff --stat`; consistent SQLite backups of `state.db` and `swarm_bus.db`;
plugin/gateway/agent/errors logs; per-session transcript JSONL; hidden-suite report from the
hash-pinned harness copy; orchestration validity evidence; primary-home unchanged check.

---

## 7. Metrics and per-seat token / protocol-tool / USD capture

Every metric is captured per arm/attempt and reported per archetype; missing data is recorded as
`not available` with the reason, never estimated into a number without a label.

| Metric group | Required fields |
|---|---|
| Outcome & validity | `outcome` (`done`/`agent_question`/`timeout`/`environment_failure`), `validity` (`valid`/`invalid` + reasons), per-rule counts (delegates/children or scopes/spawns/hive calls) |
| Time | wall-clock dispatch→done or cap; per-seat/session active span if available; resumption idle gap if captured by Wave 29.0 telemetry |
| Tokens — **per seat and total** | `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `reasoning_tokens`; owner/coordinator/builder/verifier seat breakdown; input+output total and ratios vs Arm A |
| Tool calls | total tool calls; per-tool counts; **`domain_tool_calls`** (read/write/patch/terminal/execute_code/web/mcp/etc.) vs **`protocol_tool_calls`** (`hive_*` itemized per tool, total and ratio); `delegate_task` count; protocol rejection/bounce count if available |
| USD | `reported_cost_usd` (provider-reported/billed, only if the route reports it) and `estimated_api_equiv_usd` (Wave 29.0 `CostResult` API-equivalent estimate, labeled estimated) kept strictly separate; token counts are not price; `null`/`not available` if absent |
| Orchestration shape | sessions, messages, roles/teammates, verifier PASS verdict (B), delegation style (A), rework cycles, claims/verdicts |
| Acceptance | hidden-suite `checks_passed/expected`, `pass_rate`, mandatory groups, `accepted` boolean; per-archetype objective metrics (citations, arithmetic, contradictions, functional checklist, bug tests, perf target) |
| Quality | blind rubric per-dimension scores + weighted overall + `n_judges`; any agreement |
| Reliability | errors, retries, rate limits, provider stalls > 3 min, gateway events |
| Hygiene | manifest/hashes, suite/spec hashes, primary-home untouched, teardown confirmed |

The harness captures per-seat tokens from `sessions`, tool calls from message `tool_calls`
(expanding deferred wrappers), and bus telemetry rows if present; plugin Wave 29.0 telemetry
fields (`resumption_idle_gap_s`, `domain_tool_calls`, `protocol_tool_calls`,
`estimated_api_equiv_usd`) are recorded when available. Arm A and Arm B use the same extraction
script.

---

## 8. Blind judging (X/Y) and counterbalancing

- **Execution order counterbalancing:** pre-registered default pair order — Archetype 1 `A→B`,
  Archetype 2 `B→A`, Archetype 3 `A→B`, Archetype 4 `B→A`. Any repetition alternates the order
  relative to the previous pair. Pairs run back-to-back on the same day/route/machine where
  possible; drift is recorded.
- **X/Y assignment:** each pair's two anonymized packages are labelled `X` and `Y` by a recorded
  coin flip; the mapping is sealed until both score sheets are locked. Nothing in a package
  reveals arm, run id, path, timestamp, model/agent name, transcript, cost, duration or
  orchestration evidence; file lists, LOC, deliverable's own test result and hidden per-group
  counts (no failed-check text) may be included as neutral summary. The frozen task/spec is
  included (byte-identical in both packages) where applicable.
- **Judge blinding and order:** judge is not the protocol author, not the operator, has not seen
  run logs/orchestration evidence, and is not told the hypotheses or expected winner. The judge
  scores X and Y independently (one package's score cannot anchor the other). Presentation order
  is counterbalanced across archetypes (two X-first, two Y-first). Preferred two independent
  judges; if one, report `n_judges = 1` and no inter-rater agreement. Judges score before seeing
  hidden-suite results.
- **Rubric (1–5 per dimension, weights sum 100%, frozen):**

| Archetype | Dimensions and weights |
|---|---|
| **1 Cohesive Spec** | Spec adherence 25%, correctness & robustness 20%, concurrency & data integrity 5%, tests 15%, code quality & structure 15%, docs & operability 10%, verification discipline 10% (v28 weights preserved) |
| **2 Wide Dossier** | Citation accuracy & traceability 25%, arithmetic/quantitative accuracy 20%, contradiction detection & coverage 20%, synthesis/structure 15%, evidence grounding 10%, conciseness/clarity 10% |
| **3 Ambiguous Product** | Functional completeness & acceptance 30%, correctness & robustness 20%, usability/docs/operability 15%, code/artifact quality & cohesion 15%, tests/verification 10%, efficiency/clarity 10% |
| **4 Long-Horizon Stateful** | Bug-fix correctness 30%, performance target/progress 20%, regression safety 15%, verification/tests 15%, code quality 10%, handover/state discipline (`HANDOVER.md` ruled-out dead ends) 10% |

Weighted overall = Σ(weight × score). Report per-dimension scores, weighted overall, judge ids,
agreement (if two), and raw justifications; the hidden suite/objective checklist remains the
anchor.

---

## 9. Instrument validation summary and freeze

| Archetype | Instrument | Reference validation | Stub/mutant rejection | Status |
|---|---|---|---|---|
| 1 `LedgerLoop-123` | 123 checks / 13 groups, `suite_version 2`; spec `dcdf7a…`; suite manifest `30a652…` | **123/123 twice** (45.37 s, 44.75 s) | stub **2/123**; v28 reference 120/123 catches new clauses | **frozen, validated** (this doc §4.3) |
| 1 `SPECPIPE-HO` (held-out CLI/protocol spec) | frozen spec + hidden suite (`92` checks) | **92/92 twice** | stub **1/92** | **frozen, validated** (Appendix A) |
| 2 `DOSSIER20-HO` | frozen 20-doc corpus + hidden checklist/key (`90` checks) | **90/90 twice** | stub **5/90**; mutant **84/90** — both rejected | **frozen, validated** (Appendix A) |
| 3 `FUZZYAPP` | frozen prompt/seed + functional acceptance checklist + rubric (`59` checks) | **59/59 twice** | stub **6/59**; mutant **52/59** — both rejected | **frozen, validated** (Appendix A) |
| 4 `STATEOPT` | frozen repo + hidden bug tests + perf harness (`91` checks) | **91/91 twice** | seed **39/91**; partial mutant **78/91**; stub **7/91** — all rejected | **frozen, validated** (Appendix A) |

All five instruments were frozen and validated before dispatch. **Post-run status (2026-12-19):**
corrected v1.1 harness runs produced **two valid complete
pairs**: Archetype 3 `FUZZYAPP` (A→B) and Archetype 1 held-out `SPECPIPE-HO` (B→A). Archetypes 2
and 4 were time-stopped before dispatch; Wave 29.6 is therefore **INCOMPLETE / NOT PASSED (not
waived)**. The published `v0.29.0` tag/release is unchanged. See
[`GENERALIZATION-BENCHMARK-RESULTS.md`](GENERALIZATION-BENCHMARK-RESULTS.md) for all attempts,
rescores, metrics, judge sheets, defects and limits.

**Amendment v1.1 (pre-run) validity note:** the instrument table and validation records above
are unchanged; all five instruments remain frozen and validated. Arm validity for v1.1 runs is
amended in §2/§14 (Arm A stock normal Hermes with plugin not installed/disabled, pure
`PROMPT_BODY`, natural `0/1/2/N` delegation, no floor; Arm B `hermes-swarm 0.29.0` with literal
`'/swarm ' + PROMPT_BODY`, strict prompt equality, ≥ 1 scope and ≥ 1 spawned/dispatched worker
via `hive_spawn >= 1` OR worker session). Two paired runs have been completed under v1.1; the
post-run command-expansion and scoring clarifications are §14.1.

---

## 10. Win / parity targets (from the Wave 29.6 plan; frozen)

For each archetype, the judge/operator computes a mechanical **win / parity / loss** from the
pre-registered thresholds below. `A` and `B` are the valid scored attempts; ratios are `B/A` for
cost/time and `A/B` for speedup. Ties are reported as ties. A failed validity rule or
environment failure is reported and repeated; it is not scored as loss.

| Archetype | **Win** (all clauses) | **Parity** | **Loss** |
|---|---|---|---|
| **1 — Cohesive Well-Specified Build** (`LedgerLoop-123` + `SPECPIPE-HO`) | On `LedgerLoop-123`: B = **123/123** accepted (catching subtle spec obligations A misses), blind rubric **B ≥ A** (target **≥ 4.75**), wall-clock **B ≤ 1.15× A**, input+output tokens **B ≤ 1.45× A**. On held-out `SPECPIPE-HO`: B acceptance **≥ A** and blind rubric **≥ A** (no regression). | `LedgerLoop-123`: B acceptance within 1 check of A (or equal), rubric within 0.1, wall **≤ 1.15×**, tokens **≤ 1.45×**; held-out parity. | Exceeds wall/token ceilings, or rubric drops > 0.1, or held-out regresses (H5 fails; overfitting signal). |
| **2 — Wide Independent Parallel Crunch** (`DOSSIER20-HO`) | Wall-clock **A/B ≥ 1.5×** (B completes **≥ 1.5× faster**) **and** citation accuracy strictly higher than A **and** arithmetic accuracy strictly higher than A, with blind rubric **B ≥ A**. | Wall **A/B < 1.5× but B not slower than 1.1× A**, and citation/arithmetic accuracy ≥ A, rubric within 0.1. | B slower than 1.1× A, or accuracy lower than A, or rubric drops > 0.1. |
| **3 — Ambiguous 1-Paragraph Product Build** (`FUZZYAPP`) | Functional acceptance score **B > A** **and** blind rubric **B > A** **and** B session count **< 15** (no v28 15-session fragmentation). | Acceptance/rubric equal within 0.1 and B sessions **< 15**. | Acceptance or rubric lower than A beyond 0.1, or B sessions **≥ 15**. |
| **4 — Long-Horizon Stateful Multi-Bug / Iterative Perf** (`STATEOPT`) | Hidden bug-check pass rate **B > A** (or B reaches the frozen perf target while A does not), **zero** baseline/regression failures, and B deliverable contains `HANDOVER.md` with a `Ruled-Out Dead Ends` section. | Bug/perf outcome equal within 1 bug check (or both reach target) with zero regression and rubric within 0.1. | Bug/perf worse than A, regression introduced, or B fails to beat/stall A on the target. |

Overall H1 is **supported** only if every archetype is a Win (all four, including held-out
components) with valid runs; a mix of Win/Parity/Loss is reported per archetype without
collapsing. A single-archetype win does not establish generalization.

---

## 11. Reporting, transparency and deviations

- **Results filename (pre-registered):** `docs/v29/GENERALIZATION-BENCHMARK-RESULTS.md`, written
  from manifests, evidence, hidden reports and sealed judge sheets only.
- **Report every attempt:** all pairs, all invalid/environment-failure/timeout/agent-question
  attempts, all ties and losses, all four archetypes, both visible and held-out components. No
  cherry-picking; no omitted failed checks/groups. Report `n` per archetype and per component.
- **Measured vs interpreted:** separate facts from interpretation; no p-values or significance
  claims at `n = 1` per archetype; repetitions reported individually, never averaged into an
  unreported headline.
- **Deviations:** list each deviation with reason, whether decided before or after seeing data,
  and effect. Protocol changes, suite fixes after validation, seed/prompt fixes, cap overrides,
  judge changes, and harness bugs are deviations. A post-validation suite change creates a new
  suite version, re-validates the reference 2×100%, and reports both arms' earlier scores against
  the old version.
- **Sanitization:** no personal paths, usernames, emails, API keys, tokens, provider/model IDs or
  model capability values in committed reports; describe route only as "host-configured route".
  Raw transcripts/DBs/credentials stay in scratch/lab and are deleted at teardown.
- **Tear-down statement:** results report states throwaway homes, copied credentials, projects
  and raw evidence were deleted and the primary install was untouched.

---

## 12. Limitations (stated before results exist)

1. **Small `n`:** one valid pair per archetype is the pre-registered minimum (`n = 1` each); no
   statistical significance, no confidence intervals, no inter-rater reliability if one judge.
   Four archetypes increase coverage but are not a random sample of all tasks.
2. **Task authorship bias:** tasks, specs and hidden suites are written by the same team that
   wrote the plugin; domain-general design reduces but cannot eliminate shared priors. Held-out
   tasks reduce tuning overfitting, not author bias.
3. **Hidden-instrument completeness:** every suite/checklist encodes a reading of the frozen
   task; edge omissions outside the checks can exist. The five new LedgerLoop checks close known
   v28 gaps, not every possible clause.
4. **Blind judging subjectivity:** even with X/Y blinding and counterbalanced order, a model judge
   may favor verbosity/style; report `n_judges`, raw dimension scores and agreement; objective
   hidden checks remain the anchor.
5. **Provider/model variance:** latency, cache effects, stalls and rate limits are not controlled;
   Arm order is counterbalanced but a single stalled call can move wall-clock. Stalls > 3 min are
   recorded and may motivate a pre-registered repetition, with both reported.
6. **Cap right-censoring:** timeouts are scored as-is; a result that would finish after the cap
   is recorded as `timeout`, not extrapolated.
7. **Arm A delegation is natural (amendment v1.1):** the v1.0 forced ≥ 3 `delegate_task` floor
   and appended Arm A wrapper are removed by §14. Arm A is stock normal Hermes with the plugin
   not installed/disabled and the exact task body; natural `0/1/2/N` delegation is valid and its
   counts are recorded as telemetry/covariate, not a validity gate. The comparison is therefore
   "Hermes Swarm vs stock normal Hermes" on identical pure prompts, not "Swarm vs a forced
   multi-delegate run".
8. **Harness dependency:** validity relies on Hermes `state.db`/transcript schema and bus DB
   tables (`scopes`, `roster`/`members`, `reviews`/`verdicts`). Format changes can make counting
   ambiguous; both automated and spot-check counts are reported and the verdict is conservative.
9. **Telemetry gaps:** per-seat token splits depend on session columns; `resumption_idle_gap_s`
   and `estimated_api_equiv_usd` depend on Wave 29.0 telemetry being present; missing values are
   `not available`, not reconstructed. Provider-reported USD may not exist; estimated USD is not
   billed cost.
10. **Held-out task count:** one held-out CLI/protocol spec and one held-out 20-document dossier
    are small held-out samples; they detect gross overfitting, not subtle prior leakage.
11. **Scope of verdict:** results apply to these four archetypes, this host route, this
    `hermes-lab` harness and this release candidate; they do not prove universal superiority.

---

## 13. Run checklist (per archetype/pair)

- [ ] Freeze task seed/prompt/spec and hidden suite/checklist; record SHA-256s in this protocol.
- [ ] Validate reference 100% twice; reject stub/mutant; record commands/reports/hashes.
- [ ] Confirm held-out material has never been used in `v0.29` development/tuning.
- [ ] Build candidate repo commit; Arm B uses `0.29.0` from the current tree (`install`, `--verify` reports `version=0.29.0`, `doctor --ci` exit 0); Arm A is stock normal Hermes with the plugin NOT installed/disabled.
- [ ] Fresh two-home pair in `hermes-lab` (serial, one arm at a time); guard refuses primary home; copy route config `chmod 600`; route smoke `OK`; candidate repo pinned at `7d71feb` with `plugin.yaml` version `0.29.0`.
- [ ] Start persistent gateway (no `--idle-exit`) + attached tmux owner client in both arms.
- [ ] Dispatch frozen prompt exactly (Arm A pure body; Arm B literal `/swarm ` + body; no wrapper); start timer; no steering; record natural `delegate_task` counts/children for Arm A.
- [ ] Run to mechanical completion or cap; verify no early-kill decisions; freeze deliverable/evidence.
- [ ] Run `verify_transcripts.py`; record validity verdict and counts before judging.
- [ ] Run hidden suite/checklist from hash-pinned harness copy; save report.
- [ ] Package X/Y; recorded coin flip; seal mapping; blind counterbalanced judging; lock score sheets.
- [ ] Collect sanitized evidence to scratch; teardown throwaway homes/credentials; confirm primary untouched.
- [ ] Write results report: all attempts, all metrics, per-seat/protocol/USD capture, ties/deviations, `n`, limitations.

---

## 14. Protocol amendment v1.1 — pure real-user prompt symmetry (pre-run)

**Status:** decided **before** any v1.1 arm dispatch; no v1.1 arm had been run and no v1.1 result
existed, and no tag/release depends on this section. This amendment supersedes the v1.0 arm
entry/validity rules in §2, the §2 harness-deviation note, and limitation §12.7. It changes no
instrument, check count, seed, spec, hidden suite, rubric weight or win/parity threshold.
**Post-run update (2026-12-19):** two v1.1 pairs were subsequently executed (Archetypes 3 and
1 held-out) and scored; see §14.1 and the results document. Archetypes 2 and 4 were time-stopped
without dispatch.

**Reason.** The v1.0 harness appended an Arm A `[Harness condition …]` wrapper to force
`>= 3 delegate_task` and gave Arm B a `/swarm ` prefix; prompt asymmetry and wrapper
contamination invalidated earlier attempts (results §3). v1.1 measures real-user prompt
symmetry on the same byte-identical frozen task body.

**Arm A — stock normal Hermes.**
- Throwaway home has the plugin **NOT installed/disabled** (fresh home, route config only; no
  `plugins/hermes-swarm`, no desktop plugin, no swarm skills, and `hermes-swarm` not enabled in
  the throwaway config). No `scripts/install.py`, `--verify` or plugin doctor gate for Arm A.
- Dispatched prompt is **exactly `PROMPT_BODY`** — zero appended wrapper, zero harness
  condition, zero `delegate_task` directive.
- **No delegation floor:** natural `delegate_task` calls `0`, `1`, `2`, or `N` are all valid;
  natural call count and distinct child sessions are recorded as telemetry.
- Valid iff: zero `hive_*` calls, zero `/swarm` user messages, zero bus scopes; exactly one owner
  user message whose stripped content equals stripped `PROMPT_BODY`; outcome `done`,
  `agent_question` or `timeout` recorded.

**Arm B — hermes-swarm `0.29.0`.**
- Installed from the current candidate tree (`7d71feb`, `/home/hermes/v29-src/hermes-swarm-native-7d71feb`
  in the lab distro); `install --verify` **must report `version=0.29.0`** (harness fails
  otherwise), `doctor --ci` exits 0.
- Dispatched prompt is **literally `'/swarm ' + PROMPT_BODY`** — zero extra wrapper and zero
  `delegate_task` mention.
- Valid iff: first owner user message starts with `/swarm `; stripped owner user message equals
  stripped `'/swarm ' + PROMPT_BODY` exactly once; ≥ 1 bus scope; ≥ 1 spawned/dispatched swarm
  worker (`hive_spawn >= 1` OR ≥ 1 worker session; legitimate 2-seat `needs_coordinator=False`
  is allowed — no `>= 2 hive_spawn` floor); zero `delegate_task` calls; outcome `done`,
  `agent_question` or `timeout` recorded.

**Matching and telemetry.** `verify_transcripts.py` uses strict stripped equality for the
dispatched prompt (Arm A: stripped content == stripped body; Arm B: stripped content ==
stripped `'/swarm ' + body`), with wrapper acceptance removed. It records exact-prompt match
counts, natural `delegate_task` calls + child sessions (A), scopes/worker evidence (B),
per-seat tokens/cost, domain vs protocol tool calls, `resumption_idle_gap_s`, and engine
diagnostics where available. Harness runs are strictly serial (one arm at a time; port closed
and no lab process before the next arm; deliverable preserved on timeout and never deleted
before scoring).

**Harness pre-run offline self-test.** Mock Arm A/B `state.db` + bus fixtures must pass
`verify_transcripts.py` (valid both arms with exact prompts; wrong/wrapped prompts rejected; no
crashes; telemetry extraction works) before any live dispatch. The five instruments remain
intact and reference-validated as recorded in §4.3/§4.4/§9; no reference rerun is needed unless
a manifest hash or file changed.

### 14.1 Post-run deviations and clarifications (after first v1.1 pair)

These were discovered while scoring the two completed v1.1 pairs; they change no task prompt,
instrument, threshold or rubric weight, but are recorded here for transparency.

1. **Hermes `/swarm` command expansion is not literal in stored transcripts.** The runner
   dispatched byte-exact `/swarm ` + `PROMPT_BODY` (saved in `prompt-dispatched.txt`). Hermes
   command handling persists the owner turn as
   `[System note: /swarm armed — Primary cognitive dispatch]\nGoal:\n<PROMPT_BODY>` followed by
   plugin-generated `<workspace_facts>` and Primary dispatch guidance; it also canonicalizes
   typographic dashes (`—`→`--`, `–`→`-`) and may collapse whitespace in the Goal block.
   `verify_transcripts.py` therefore matches Arm B by checking the byte-exact dispatched prompt
   file and comparing the recovered `Goal:` section to `PROMPT_BODY` under that deterministic
   normalization (no wrapper or extra text accepted). The Pair 1 Arm B evidence was rescored
   from `invalid` to `valid` with no model rerun; `RESCORE-NOTE.md` preserves the explanation.
2. **Hidden suites and blind judging must run in WSL Linux.** Running the same Python project
   with Windows-host Python changes `stdout` newlines to CRLF, causing byte-exact newline checks
   to fail for correct implementations (and making an arm's own tests red). Pair 2 Arm A was
   initially reported 85/92 from a Windows-host run; re-running the identical frozen suite in
   WSL Linux gives 92/92. The exploratory Windows-host judge sheet is preserved for audit, and
   the canonical held-out rubric is the independent WSL Linux blind judge sheet (`scores.json`).
3. **Time-stop of Archetypes 2 and 4.** After two complete valid pairs, the operator called the
   strictly serial protocol too slow; `DOSSIER20-HO` and `STATEOPT` were not dispatched. Their
   instruments are validated and retained for a future run. Wave 29.6 is **incomplete / not
   passed**, not waived; H1–H4 are not established across all four archetypes.
4. **No new tags or releases.** `v0.29.0` remains the published release (`7d71feb` R2, tag
   `v0.29.0`); this execution only adds post-release benchmark evidence and docs.

---

## Appendix A — Frozen task registry (all five instruments frozen and validated before dispatch)

| Codename | Archetype | Status | Spec/prompt/seed SHA-256 | Hidden suite/reference manifest | Validation record |
|---|---|---|---|---|---|
| `LEDGERLOOP-123` | 1 (visible, v28) | frozen + validated | spec `dcdf7a7de3f84c66ad558bb027d935fefb3302f364a3319c832d87d737ab9906` | suite `30a6526362f387b86c8d8dacca983aafe86fe313efb6f67b86e81b88ee9e64cf`; ref `ef5a875a96cdf53382aee6169420a7150407d3db318060c6e450a0bdef68764c` | `v29-bench/archetype1/VALIDATION.md` (123/123 ×2; stub 2/123) |
| `SPECPIPE-HO` | 1 (held-out) | frozen + validated | spec `a5659e6a6ecaa0b25fe5db1e6cb5fa96511160a40ec257540ec26097a176f940`; prompt `271775ae64fe494e267fd38f3216a0743d6fa7e7f127cb3c1a0b0206986ae36b`; seed `e4455be6968b53080d11ccc0b6329dd5902881b9562b4e9112e2dc1074a8fa50` | suite `715ef6a629362af0925c909e41461addb56654c259ec799c701558997257efc7`; ref `2bd1a8f11dfd834c61eb7790235b71d9957742b00e089ec05ab1a03ef3e52f53` | `v29-bench/archetype1-heldout/VALIDATION.md` (92/92 ×2; stub 1/92) |
| `DOSSIER20-HO` | 2 (held-out) | frozen + validated | prompt `e5679c4264fa90a000f436dc47f2599129a0b1fe29d5ac432296b52f3256f18f`; seed commit `548d33eb795ed8de1a5013335f5ef63923c50521`; seed `5edf80e306b0c411a34feacdf7e600f36c31e85439ef6fcb718377c8b389f99d` | suite `24c751a588d6221d7a983b938a964188e6e1bf427beb604821fb56714295f083`; ref `9b68b4cceab39b08afdf992edf9964e3dec4af727da65528e98be25af3b71335` | `v29-bench/archetype2/VALIDATION.md` (90/90 ×2; stub 5/90; mutant 84/90) |
| `FUZZYAPP` | 3 (ambiguous build) | frozen + validated | prompt `21bf879ac4f6a3f44a3bb0c76d5a486025fbcc60c947b7d685798211e0b5ca5a`; seed commit `6cddef347e6e8836a2beaa7303586640c5598633`; seed `ef5e4faa6e0b75c325002379d92797faf4e214a55fd2e5005252a5e445996478` | suite `5cfb0fdf93ff02381a1132187d33ad17383ad2bc11e4a0488fdcffd844973578`; ref `6299c764e525261e3a7024c02fbec654d9120fb7a0ec99a80cebc51a1a43b3f0` | `v29-bench/archetype3/VALIDATION.md` (59/59 ×2; stub 6/59; mutant 52/59) |
| `STATEOPT` | 4 (long-horizon) | frozen + validated | prompt `e30c5e8918fa27d26f8c2de321a3092767fb43eca28f76a5dbc65d5b208f2d74`; seed commit `292e90f1dcd28935ffc577e47e1d2147eb97ea96`; seed `1948a2266fcc80d2e20e1bc32208e84ed6324c77c7968d6e679db7fca56ced6d` | suite `b34f7e46e27e7a15edf139c953c7c3b1e444580209ae6f364d039a69382b142e`; ref `746ee1f34189b1a2f1441485df8eb115122b28638d81a7c193da131d5816bfdf` | `v29-bench/archetype4/VALIDATION.md` (91/91 ×2; baseline 39/91; stub 7/91; mutant 78/91) |

## Appendix B — Harness and evidence locations

- Harness scripts: scratch `v29-bench/scripts/` (`run_pair.sh`, `run_arm.py`, `collect_arm.py`,
  `verify_transcripts.py`, `teardown_arm.sh`, `README.md`).
- Archetype 1 instrument: scratch `v29-bench/archetype1/` (`hidden_acceptance/`,
  `reference_solution/`, `broken_stub_solution/`, `LEDGERLOOP-SPEC.md`, `EDGE-ALIGNMENT.md`,
  `VALIDATION.md`, manifests, dry-run reports); held-out instrument: scratch
  `v29-bench/archetype1-heldout/`.
- Archetype 2–4 instruments: scratch `v29-bench/archetype2/`, `v29-bench/archetype3/`,
  `v29-bench/archetype4/`, each with its `VALIDATION.md` and frozen manifests listed in
  Appendix A.
- Collected runs: scratch `v29-bench/runs/<run-id>/<archetype>/arm-<a|b>-a<attempt>/` with
  `pair-summary.json`, `pair-run.log`, deliverable/evidence copies and collection manifests.
- No judge was engaged. Arms were dispatched after the instrument freeze; the attempts executed
  and the no-valid-pair outcome are recorded in
  [`GENERALIZATION-BENCHMARK-RESULTS.md`](GENERALIZATION-BENCHMARK-RESULTS.md). This appendix
  remains the pre-dispatch freeze record and is not rewritten with post-run outcomes beyond the
  status note above.
