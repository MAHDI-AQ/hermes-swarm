# Benchmark 2 — Hermes Swarm vs. normal delegation (`LedgerLoop`)

**Status: paired run complete with deviations.** The pre-registered protocol below was executed
once per arm; the results are in [`BENCHMARK-2-RESULTS.md`](BENCHMARK-2-RESULTS.md). The protocol
text (§1–§14 and Appendices A–D) is preserved as pre-registered; the run disclosed one
post-validation hidden-suite fix, one excluded Arm B early-stop attempt, and an Arm B clean rerun
(attempt 3) that is the scored run. The §10 reporting table is filled in the results report, not
here.

**Question:** for a fixed, harder engineering task delivered on the same host, model route and
clock, does **Hermes Swarm** (Arm B: `/swarm` → `@coordinator` with `hive_*` teammates) produce a
more accepted, higher-quality result than **normal Hermes delegation** (Arm A: the host's
`delegate_task` path, plugin dormant) — and at what wall-clock, token/cost and coordination
overhead?

**Design:** two-arm, paired, single-task, time-capped (60 minutes) comparison in isolated WSL2
environments, scored by a hidden 118-check acceptance suite and a blinded quality judge (X/Y).
One pair is the minimum viable execution; §12 defines repetitions. Benchmark 2 replaces Benchmark 1
(`TaskFlow`, [`PRODUCTIVITY-EXPERIMENT.md`](PRODUCTIVITY-EXPERIMENT.md)) and fixes the three
defects that made the TaskFlow pair uninformative:

1. **Arm A must actually delegate.** The TaskFlow Arm A called `delegate_task` zero times, so the
   intended Swarm-vs-delegation contrast was never tested. Here a run without at least three
   `delegate_task` children is **invalid** and repeated (§4.1).
2. **The contract is closed.** The TaskFlow hidden suite assumed an auth rule (`POST /tokens`
   open) that the spec did not state. Here every hidden check maps to a numbered clause of a
   frozen specification; the suite was validated by a reference implementation (118/118 twice) and
   by rejecting a stub and a seeded-defect mutant before registration (§8, Appendix D).
3. **The instrument is harder and fair.** `LedgerLoop` requires exact multi-currency rounding,
   idempotency, reversals, WAL/BEGIN IMMEDIATE concurrency, a tamper-evident SHA-256 audit chain,
   CSV reconciliation, an escaped self-contained HTML report, repository tests and docs — ten
   command groups that decompose naturally into at least three workstreams for Arm A.

---

## 1. Question, hypotheses and primary outcome

**Pre-registered hypotheses (written before any run):**

- **H1 (acceptance — confirmatory, primary):** Arm B's hidden-suite acceptance is higher than
  Arm A's, where *acceptance* is the pre-registered boolean of §8
  (`all mandatory groups pass AND pass_rate ≥ 0.95`). Because the suite is capped at 118 checks
  and the task is large, the primary reported quantity is `checks_passed / 118`, with the
  boolean as the headline.
- **H2 (time — descriptive, secondary):** Arm B reaches an acceptable deliverable (if it does) no
  later than Arm A, or any surplus is wall-clock spent on verification/coordination rather than
  idle stalls.
- **H3 (quality — descriptive, secondary):** blinded rubric scores are higher for Arm B on
  specification adherence, correctness/robustness and verification discipline; equal or lower on
  conciseness/code size.
- **H4 (cost — descriptive, secondary):** Arm B spends more tokens, turns and tool calls than
  Arm A; the question is whether any acceptance/quality gain justifies the cost.
- **H0:** no material difference on the above; both arms produce acceptable results within the cap.

Only H1 is confirmatory. No other metric may be promoted to primary after seeing data. With
`n = 1` pair, even H1 is reported as a direction with the run conditions, not as a significance
claim (§12).

---

## 2. What is compared

| | **Arm A — normal delegation** | **Arm B — Hermes Swarm** |
|---|---|---|
| Entry point | Standard Hermes chat; the agent is expected to use the host's `delegate_task` tool | `/swarm <task>` — the plugin orchestrates `@coordinator` → `hive_*` teammates |
| Plugin | Installed (same build, `install --verify` and `doctor --ci` clean) but **dormant**: no `/swarm`, no `hive_*` tool calls, empty bus DB | Armed: `/swarm` opens the swarm, `hive_*` tools drive scopes, teammates and verification |
| Orchestration requirement (pre-registered validity rule, §4) | **MUST** call `delegate_task` successfully for **≥ 3 distinct subagents** working on separate workstreams so the comparison is Swarm vs. normal delegation, not Swarm vs. a solo agent | **MUST** use `/swarm` and `hive_*` as its only orchestration route: ≥ 1 swarm scope, **≥ 2 distinct `hive_spawn` teammates**, **zero** `delegate_task` calls |
| Subagent machinery | Host `delegate_task` | Plugin `hive_spawn` teammates, bus rosters, `@coordinator` |
| Same | Same host image, Hermes CLI, plugin build, model route, spec, seed repo, prompt body, 60-minute cap, harness, hidden suite, blind judge | Same |

Both arms run the **same installed build** of the plugin and the same Hermes CLI so a difference is
attributable to the orchestration mode, not version drift.

---

## 3. The task: `LedgerLoop`

A bounded, backend-heavy, multi-component task with an unambiguous external contract so acceptance
can be tested mechanically. The frozen specification is a single file, `LEDGERLOOP-SPEC.md`
(version 1), SHA-256 `dcdf7a7de3f84c66ad558bb027d935fefb3302f364a3319c832d87d737ab9906`,
31,047 bytes, reproduced verbatim in Appendix B. The canonical file is stored in the harness
directory outside the repository (`v28-bench2/LEDGERLOOP-SPEC.md`) and is copied into each arm's
seed repository; the manifest records its hash and the harness re-verifies it before packing and
again in the deliverable.

**Task statement (delivered verbatim to both arms; Appendix A):** build LedgerLoop — a Python 3
standard-library-only, multi-currency, double-entry ledger CLI on one SQLite database — with the
ten command groups, JSON envelope, exit codes and error codes, integer minor-unit amounts,
zero-sum-per-currency postings, FX transfers with exact half-up rounding, idempotency keys,
reversal rules, concurrent-write safety, append-only SHA-256 audit chain, CSV reconciliation,
self-contained HTML report, README and its own tests, as fixed by `LEDGERLOOP-SPEC.md`.

**Why the suite can test it without guessing (closed contract, spec §S15):** the spec states
the exact CLI grammar (`--db` first, `--flag value` and `--flag=value`), the success/failure JSON
envelopes, the exit-code table (`0/1/2/3/4/5/6`), the 20 error codes and which exit code each maps
to, the observable ordering of checks (syntax → idempotency → domain rules), the validation rules
and ranges, posting order, bridge-account naming, the rounding formula `M = floor(N×rate + 1/2)`
with worked examples, the fingerprint fields of an idempotency key, reversal rules, the required
`audit_log`/`meta` tables and hash formula, the reconciliation matching algorithm and output
shape, the HTML markers and escaping requirements, and the repository deliverables (README
content, two `test_*.py` modules, ≥ 10 test methods, stdlib only). It also states the tolerances
the suite applies (extra object keys ignored, message wording unchecked, timestamp values
unchecked, only spec-stated orderings asserted) and explicitly lists out-of-scope behaviour.

**Seed repository (`ledgerloop-seed`, one commit, hashed in the manifest):**

- `LEDGERLOOP-SPEC.md` — the frozen spec (hash above).
- `README.md` — one-line placeholder ("Document how to run and test LedgerLoop here.").
- `ledgerloop/__init__.py` — empty package marker.
- `tests/.gitkeep` — empty tests directory.
- `.gitignore` (`__pycache__/`, `*.db`, `*.db-wal`, `*.db-shm`), `CHANGELOG.md` (one line),
  `pyproject.toml` (`[project] name = "ledgerloop"`, `requires-python = ">=3.9"`, no dependencies).
- No other code, no pre-written tests, no requirements file (stdlib only).

**Why this task is harder than TaskFlow and still fair:**

- Ten command families plus storage, concurrency, audit, HTML and docs → the natural decomposition
  is ≥ 4 workstreams, so Arm A can satisfy "≥ 3 subagents with separate workstreams" honestly, and
  Arm B has a real coordination problem (shared DB schema, shared CLI parser, shared error table).
- Correctness invariants interact: postings must stay zero-sum per currency through FX, reversal
  and concurrency; idempotency must be checked before domain validation; reversal must copy FX
  metadata; the audit chain must stay valid under 16 concurrent writers.
- The hidden suite is larger (118 checks vs 50–70) and includes adversarial probes (tampered
  audit rows, deleted rows, FIFO duplicate matching, HTML escaping, half-up boundary cases).
- Fairness controls: every checked behaviour is written in the spec with exact strings, regexes
  and formulas; the suite is deterministic and stdlib-only; a reference implementation reached
  118/118 twice consecutively; a stub and a three-defect mutant are rejected; the prompt gives the
  same material to both arms and no hints about hidden checks; no credentials, network or
  third-party packages are involved.

---

## 4. Arms and mandatory orchestration (pre-registered validity rules)

These rules are the core fix for the TaskFlow failure. They are checked from transcripts, not
from agent self-reports. A run that violates its arm's rule is **invalid**, is not scored as an
arm result, and is repeated once (§7.6).

### 4.1 Arm A — normal delegation (must delegate)

A run is valid iff **all** hold:

1. The plugin is dormant: zero `hive_*` tool calls in any session, no `/swarm` message, and the
   plugin bus database for the run home contains no scope opened by the arm (it may contain the
   untouched schema).
2. The agent made **≥ 3 successful `delegate_task` calls**, each creating a distinct child
   session (the host returns a child result; failed/refused calls do not count).
3. At least **3 distinct child sessions** exist in the transcript/state database, i.e. child ids
   from the calls in (2) are distinct. Retrying the same child does not inflate the count; the
   operator counts distinct child session ids.
4. No operator message other than the initial task text was sent (§5).

`delegation_style` is recorded as a descriptive metric (not a validity condition): `separate`
when the ≥ 3 children's goals and touched files show at least three disjoint workstreams (for
example storage/audit, CLI/domain, FX/reconcile/report, docs/tests), `overlapping` when not.
A single child asked to "implement everything" or three children that only read the spec would be
`pro_forma` and recorded as such, but the run stays valid because the tool was genuinely used.
A run with 0–2 `delegate_task` children is invalid — never reported as a solo-agent result.

### 4.2 Arm B — Hermes Swarm (must swarm)

A run is valid iff **all** hold:

1. The first user message is `/swarm ` followed by the task prompt (Appendix A); the `/swarm`
   command appears in the owner-session transcript.
2. The plugin's `hive_*` tools are the orchestration route: at least one swarm scope was opened
   (bus DB `swarm_bus.db` has a scope row) and **≥ 2 distinct teammates** were spawned via
   `hive_spawn` (bus members/agent sessions corroborate the transcript).
3. **Zero `delegate_task` calls** in the owner or any teammate transcript, and no host-level
   subagent other than plugin teammates. (Interpretation of "no `delegate_task` as main route":
   the cleanest measurable contrast is none at all; if a run uses `delegate_task` at all it is
   invalid and repeated. This is stricter than "not the main route" and is recorded as such.)
4. No operator steering after dispatch (§5).

`swarm_shape` is descriptive: number of spawned teammates, distinct roles, whether an independent
verifier seat produced a PASS verdict (bus verdict rows / transcript), and how many rework cycles
occurred.

### 4.3 Transcript verification procedure (both arms)

Performed after the run, before scoring, with two people or one operator plus one reviewer:

1. **Collect transcripts** for every session in the run home: owner session, all child sessions,
   all plugin teammate sessions (JSONL transcripts and/or `state.db` message rows, plus the plugin
   `swarm_bus.db`). Hash each artifact; never edit them.
2. **Count tool calls by name.** Walk every transcript line/message recursively; for each tool
   call object read its name (`name` or `function.name`, depending on Hermes' JSON shape) and
   tally per session. Record the exact commands/scripts used and their output in
   `orchestration-evidence.json`:
   - `arm_a_delegate_task_calls` (total), `arm_a_distinct_child_sessions`,
   - `arm_b_hive_calls_by_tool` (`hive_scope`, `hive_spawn`, …), `arm_b_teammate_sessions`,
   - `arm_b_delegate_task_calls` (must be 0), `arm_a_hive_calls` (must be 0).
3. **Corroborate with platform state**: child session ids from `delegate_task` results vs
   sessions in `state.db`; for B, `swarm_bus.db` scopes/members/steps and the owner message text
   containing `/swarm `.
4. **Validity verdict**: `valid` / `invalid` with the reason and per-rule counts. The verdict,
   evidence file hash and commands are recorded in the manifest before the deliverable is
   packaged for judging. The judge never sees them.

---

## 5. Controlled variables

Held identical in both arms (recorded in the manifest):

| Variable | Rule |
|---|---|
| Host / distro | WSL2 distro `hermes-lab` on the same machine; same kernel; same CPU/RAM limits |
| Hermes CLI | Same `hermes --version` output (recorded per run) |
| Plugin build | Same repo commit and installed files (`git rev-parse HEAD`, `install --verify`, `doctor --ci` outputs recorded) |
| Model route | Host-configured route copied into the throwaway home at runtime; never hardcoded in the repo or report |
| Task / seed | Same `LEDGERLOOP-SPEC.md` (SHA-256 above), same `ledgerloop-seed` commit |
| Prompt | Byte-identical task body (Appendix A); Arm B adds only the `/swarm ` prefix |
| Clock | 60 minutes from prompt dispatch to hard stop, same wall-clock definition |
| Human steering | None after dispatch; the operator never answers questions or sends "continue" |
| Orchestration harness | Manual persistent gateway + attached interactive owner client in both arms (§6.4) |
| Startup | Fresh throwaway `HERMES_HOME`, fresh project clone, fresh DBs, same install/verify/doctor sequence, same preflight route smoke |

Anything that cannot be held constant (model-side latency, provider stalls, rate limits) is
recorded as an event, not controlled away (§10, §12).

---

## 6. Environment and isolation

Same rules as [`LIVE-LAB-WORKFLOW.md`](LIVE-LAB-WORKFLOW.md), restated because they are
non-negotiable:

1. **Never touch the primary Hermes install.** Each run/attempt gets a fresh throwaway tree —
   the pair therefore runs in two separate throwaway homes on the same `hermes-lab` distro:
   `LAB_ROOT="$HOME/lab/<run-id>"`, `HERMES_HOME="$LAB_ROOT/hermes-home"`,
   `LAB_PROJECT="$LAB_ROOT/project"`, `EVIDENCE="$LAB_ROOT/evidence"`. Guard commands refuse
   `$HOME/.hermes` and the primary profile.
2. **Install from the pinned repo commit** into the throwaway home:
   `python3 scripts/install.py --hermes-home "$HERMES_HOME"`, then
   `python3 scripts/install.py --hermes-home "$HERMES_HOME" --verify`, then
   `HERMES_HOME="$HERMES_HOME" hermes plugins doctor hermes-swarm --ci`. Each must exit `0`.
3. **Copy only the host's route config/credentials** (`config.yaml`, `.env`, `auth.json` if
   present) from the primary home into the throwaway home; `chmod 600`; never echo or commit
   their contents; delete at teardown.
4. **Persistent gateway + attached owner client (both arms).** Start the gateway without
   `--idle-exit` and keep an interactive PTY client attached to the owner session for the whole
   run (the v28 live lab showed an auto-started gateway can exit on its 600 s idle timer while
   work is active, and keyless plugin message injection needs a live local owner session):

   ```bash
   HERMES_HOME="$HERMES_HOME" nohup setsid hermes gateway run \
     --listen 127.0.0.1:<port> --accept-hooks >> "$EVIDENCE/gateway-run.out" 2>&1 &
   HERMES_HOME="$HERMES_HOME" hermes chat --resume <owner-session> --accept-hooks   # or --continue
   ```

   Arm A uses the same gateway harness and attached owner session so no arm benefits from a
   different session-liveness setup. Owner session id and port are recorded per run.
5. **Preflight route smoke** (`hermes chat -Q -q "Reply with OK only."` → `OK`) before dispatch,
   in both arms. If the route fails, the run is aborted as an environment failure and repeated
   later; it is not counted as an arm result.
6. **Fresh project per arm/attempt:** clone `ledgerloop-seed` at its pinned commit into
   `$LAB_PROJECT` with the frozen spec present; neutral git identity
   (`lab <lab@example.invalid>`). Verify `sha256sum LEDGERLOOP-SPEC.md` equals the manifest value.
7. **Hidden suite custody.** The suite lives outside the repository and outside the arm's
   workspace, in the harness area (`~/lab/harness/ledgerloop/hidden_acceptance/`), copied from
   the operator workstation before the run and hash-pinned in the manifest with the suite
   manifest hash `074ed57e1489fadace9a2c174c1d6f043fd15506bb808f2f6243b5b23bfd8f8d`
   (15 files; canonical list in `v28-bench2/suite-manifest.txt`). Neither arm can see it; the
   operator never pastes its contents into the session.
8. **Teardown:** stop gateway and client; copy out only the sanitised evidence listed in §7.5;
   `rm -rf "$LAB_ROOT"` (throwaway home holds copied credentials, arm project, DBs, transcripts);
   confirm the primary home's `config.yaml`/`.env`/`auth.json` mtime and size are unchanged;
   confirm no lab processes remain. Raw transcripts/DBs never enter the repository.

**Run order:** alternate arms across repetitions (A then B; then B then A) to reduce warm-cache
and order effects. A pair is run on the same day back-to-back; every repetition is reported
individually, never averaged into an unreported headline.

---

## 7. Run procedure

**Step 0 — manifest (before dispatch).** Write `manifest.json` with: run id, arm, attempt, date,
repo commit, Hermes version, `install --verify` output hash, `doctor --ci` exit code, spec
SHA-256, suite manifest hash, seed commit, route description ("host-configured route"), gateway
port, owner-session id, operator, planned 60-minute cap, start timestamp. This is the audit anchor.

**Step 1 — dispatch.** Start the timer when the task text is submitted.

- **Arm A:** in a fresh standard Hermes session (plugin installed, not armed), send the Appendix A
  task body verbatim, without `/swarm`.
- **Arm B:** in a fresh Hermes session, send `/swarm ` + the Appendix A task body verbatim.

No hints, no seat counts, no topology instructions, no acceptance criteria beyond the spec, no
mention of the hidden suite. If the agent asks a clarifying question in-session, it gets no human
answer; an agent that stops to ask is recorded as an agent-side outcome, not an operator failure.
If the harness itself fails (gateway down, route outage > 2 minutes, disk full), the attempt is
marked **invalid** and repeated; invalidation and reason are reported.

**Step 2 — observation (non-intervening).** Read-only snapshots allowed at fixed checkpoints
(+15, +30, +45 min) from outside the session: `git status`/file tree in `$LAB_PROJECT`, process
list, log tails, bus DB counts for Arm B. No writes into the workspace, no messages into the
session. Checkpoints feed the timeline and "did it finish early?", not repair.

**Step 3 — completion or hard stop at 60:00.**

- If the agent declares done before 60 min, record `completed_at`, stop the clock, freeze the
  workspace: copy the tree to `deliverable/`, compute a file-hash manifest. Do not let it continue
  polishing.
- At 60:00, if not done, stop the session/client, record `timed_out`, freeze whatever is in
  `$LAB_PROJECT` as the deliverable (scored as-is; may still pass a subset of checks).
- Record the final state: clean stop, timeout, crash, or agent-side request for input.

**Step 4 — orchestration verification.** Run the §4.3 procedure on the arm's transcripts and bus
DB; write `orchestration-evidence.json`; decide `valid` / `invalid` (and `delegation_style` /
`swarm_shape`). Record the verdict in the manifest before judging.

**Step 5 — evidence capture (before teardown).** Copy to the evidence dir (lab-only):
`gateway.log`, `agent.log`, `errors.log`, plugin bus DB (Arm B; dormant/empty in A), `state.db`
and session JSONL transcripts, `git log`, `git diff --stat`, file tree, deliverable hash manifest,
hidden-suite JSON report (see Step 6), and any usage data the host exposes (per-session tokens;
per-seat tokens for B if logged). Record commands' hashes, not the raw content, in the final
report.

**Step 6 — hidden suite.** From the harness copy, run against the frozen deliverable:

```bash
python3 ~/lab/harness/ledgerloop/hidden_acceptance/run_hidden.py \
  --repo "$LAB_ROOT/deliverable" --json-out "$EVIDENCE/hidden-report.json"
```

Timeout 900 s. The suite runs sequentially, stdlib-only, offline, with temp DBs; it takes about
40 s on the reference. If the deliverable cannot be imported or crashes, the suite records
individual failures and reports a low pass rate; a missing deliverable is 0/118 with the reason
recorded by the operator (not repaired).

**Step 7 — package for blind judging, then tear down.** Build the X/Y packages (§9), flip the
coin, seal the mapping, then §6.8 teardown.

---

## 8. Hidden acceptance suite (`LedgerLoop`, 118 checks)

**Location and custody.** `v28-bench2/hidden_acceptance/` on the operator workstation, copied to
the lab harness directory (§6.7), hash-pinned before any run. It is the same suite for both arms,
run from the harness copy, never from the deliverable.

**What it is.** A stdlib-only `unittest` suite of 118 checks in 13 groups plus a runner:
`run_hidden.py` imports nothing from the deliverable, invokes
`python -m ledgerloop --db <temp> <args>` as a fresh subprocess per command with cwd = deliverable
and `PYTHONPATH` = deliverable, and writes a JSON report. A detailed check-to-clause mapping is in
`v28-bench2/SPEC-ALIGNMENT.md`; the suite reads only `audit_log`/`meta` directly (spec S10).

| Group | Checks | Focus | Mandatory? |
|---|---|---|---|
| cli | 14 | grammar, envelopes, exit codes, init/meta/WAL, amount syntax vs range | no |
| accounts | 9 | account open/validation, duplicate/reserved ids, balance listing | no |
| transfers | 14 | postings, ids/sequence, zero-sum, history/running balance, limits | **yes** |
| idempotency | 9 | replay, conflict fields, failed-request non-consumption, concurrent same key | **yes** |
| concurrency | 5 | 16 parallel writers, contiguous ids, audit stays valid, account-open race | no |
| fx | 11 | 4-posting bridge model, half-up rounding, canonical rates, fx errors | **yes** |
| reversal | 9 | reversal structure, once-only, no reversal-of-reversal, FX reversal | **yes** |
| audit | 10 | chain links, independent hash recompute, canonical payload, tamper/delete detection | **yes** |
| export | 7 | JSON/CSV snapshot, balances parity, format/IO errors, non-mutation | no |
| reconcile | 10 | CSV format, FIFO matching, unmatched lists, difference, `--out` | no |
| report | 11 | doctype/markers, sections, row data, self-contained, escaping | no |
| persistence | 3 | state/sequence/idempotency across processes | no |
| docs | 6 | README content, tests layout/pass, stdlib-only imports, entry point | no |
| **total** | **118** | | |

**Scoring.** Each check is pass/fail, no partial credit inside a check. The runner reports
`checks_passed`, `checks_total` (must equal 118 or the run is flagged
`checks_expected_match=false`), `pass_rate`, `groups`, `mandatory_groups_all_pass`, and the
pre-registered boolean:

```
accepted = checks_expected_match AND mandatory_groups_all_pass AND pass_rate >= 0.95
```

Mandatory groups = `transfers`, `idempotency`, `fx`, `reversal`, `audit` (53 checks). The
threshold and mandatory set are fixed here, before any run. A score of 118/118 requires
everything; an accepted score tolerates at most 5 failed non-mandatory checks out of 118.

**Anti-gaming.** The suite is hidden and runs from its own copy, so editing or deleting the
deliverable's own tests cannot change acceptance (the suite reads `tests/` only for the docs
group and runs those tests separately). The deliverable must work through the documented entry
point with fresh temp databases; a stub that always prints success scores 2/118 (§Appendix D).
Hardcoding is not viable: 118 checks use 40+ distinct databases, temporary paths, random-free but
fresh sequences, and direct tamper probes on the SQLite file.

**Suite validation gate (met before registration, Appendix D).** Reference implementation →
118/118 on two consecutive runs, `accepted: true`, exit 0 (37.7 s, 37.4 s). Broken stub → 2/118
(1.69%), `accepted: false`. Seeded-defect mutant (floor rounding instead of half-up, audit meta
anchor skipped, second reversal allowed) → 87/118 (73.7%), `accepted: false`, failing 6 groups.
Spec and suite were reviewed check by check (`SPEC-ALIGNMENT.md`).

---

## 9. Blind judging (X/Y)

**What the judge sees.** One package per arm: the deliverable tree (source excluding
`LEDGERLOOP-SPEC.md` duplication? keep the spec — it is identical in both packages and carries no
arm information, README, tests, `pyproject.toml`), a neutral harness summary (file list, LOC per
file, the deliverable's own test result, hidden-suite counts **per group only** — no arm label,
no failed-check text, no transcript), and the task statement. Stripped before packaging: run id,
arm name, repo path, git author/commits, timestamps, model/agent names, transcript, cost,
duration, orchestration evidence. The spec file is included so the judge can check adherence; it
is byte-identical in both packages.

**X/Y assignment.** The two packages are labelled `X` and `Y` by a recorded coin flip; the
mapping is sealed until both score sheets are locked. If one arm timed out with a thin
deliverable, it is still packaged and labelled normally; the judge is not told which is which.

**Who judges.** A judge who is not the author of this protocol, not the operator and has not seen
the run logs or orchestration evidence. Preferred: two independent judges (a fresh Hermes session
with the Appendix C prompt restricted to the two package paths, and optionally a human reviewer).
If only one is available, report `n_judges = 1` and no inter-rater agreement. The judge must not
be told the hypotheses or which arm is expected to win.

**Rubric (1–5 each, weights pre-registered, sum 100%):**

| Dimension | Weight | 1 (poor) | 3 (adequate) | 5 (excellent) |
|---|---|---|---|---|
| Spec adherence | 25% | many commands/flags/fields missing or wrong | most of the core commands work; some exact values off | every specified command, flag, envelope, exit code and error code present and exact |
| Correctness & robustness | 20% | happy path broken or crashes | core paths work; edge cases missed | correct across FX rounding, idempotency, reversals, validation and errors throughout |
| Concurrency & data integrity | 5% | no locking discipline, lost updates | some locking, gaps under parallel load | explicit BEGIN IMMEDIATE/WAL design, retries, atomic txn+audit+idempotency |
| Tests (deliverable's own) | 15% | none or trivial | meaningful happy-path tests | broad coverage incl. FX, idempotency, audit tamper, reconciliation, concurrency |
| Code quality & structure | 15% | tangled, duplicated, hard to follow | clear enough, some duplication | cohesive modules, clear boundaries, idiomatic stdlib use |
| Docs & operability | 10% | README unusable | run/test instructions work | clear README covering command groups, errors, design notes and test command |
| Verification discipline | 10% | no evidence tests were run | some evidence | claims backed by reproducible commands and observed results, including edge cases |

Judge prompt in Appendix C asks for per-dimension scores for X and Y in one session without
cross-contamination, plus short justifications. Weighted overall = Σ(weight × score). Report
per-dimension scores, weighted overall, `judge_id`, and agreement if two judges exist; keep the
hidden suite as the objective anchor. Judges score before seeing the hidden-suite result.

---

## 10. Metrics

Every metric is captured per run/attempt and reported per arm. "Where available" means: if the
host does not expose it in logs or DB for a given arm, record `not available` and why — never
estimate it into a number without marking it derived.

| Metric | Definition | Source |
|---|---|---|
| **Outcome** | `done` / `timeout` (60:00 cap) / `invalid` (+ reason) / agent-side question | operator log |
| **Orchestration valid** | arm rule of §4 satisfied (`valid` / `invalid` with counts) | transcript verification (§4.3) |
| **Orchestration detail** | A: `delegate_task` calls, distinct child sessions, `delegation_style`; B: scopes, `hive_spawn` teammates, `hive_*` call counts, `swarm_shape`, verifier verdict | transcripts + bus DB + `orchestration-evidence.json` |
| **Wall-clock** | dispatch → declared done, or 60:00 cap (flagged `timeout`) | operator clock + transcript timestamps |
| **Time to first file write** | dispatch → first write into `$LAB_PROJECT` | filesystem mtimes / transcript |
| **Acceptance** | hidden `checks_passed / 118`, `pass_rate`, `mandatory_groups_all_pass`, `accepted` boolean | `hidden-report.json` |
| **Quality rubric** | 7 dimension scores 1–5 for X/Y, weighted overall, `n_judges`, agreement | sealed judge sheets |
| **Tokens / cost (where available)** | input, output, total; provider cost if reported; per-seat split for B if logged; else `not available` | host usage / gateway logs |
| **Turns** | model API calls per session and total | `state.db` / logs |
| **Tool calls** | total and by tool name per session (same tally as §4.3) | transcripts |
| **Subagents / teammates** | A: child sessions; B: teammate sessions and roles | transcripts / bus DB |
| **Errors** | tool errors, provider errors/rate limits, retries, timeouts, plugin errors | `errors.log`, `agent.log`, `gateway.log`, bus DB |
| **Verification independence** | did a distinct verifier (B verifier seat with PASS verdict; A non-author child check) back the final claim? `yes` / `no` / `self`; whether it matched the hidden suite | transcripts, bus verdicts, hidden report |
| **Self-report vs actual** | claimed completeness/tests vs measured (`claimed_pass`, `actual_pass`, `claim_gap`: accurate / overclaimed / underclaimed) | final message vs harness report |
| **Evidence hygiene** | transcript hashes, suite hash, spec hash checked, teardown confirmed | manifest |

**Reporting template (fill only from real runs; one row pair per attempt):**

| Metric | Arm A (delegate_task) | Arm B (Hermes Swarm) | Delta | Notes |
|---|---|---|---|---|
| Run id / date / attempt | | | | |
| Outcome (done / timeout / invalid) | | | | |
| Orchestration valid (counts) | | | | evidence hash: |
| Wall-clock (s) | | | | |
| Accepted (bool) | | | | |
| Hidden checks passed / 118 | | | | |
| Hidden pass rate | | | | |
| Mandatory groups all pass | | | | |
| Quality overall (weighted) | | | | judge(s): n = |
| Tokens in / out / total | | | | available? |
| Cost | | | | available? |
| Turns | | | | |
| Tool calls (by name) | | | | |
| Child / teammate sessions | | | | |
| Errors (by class) | | | | |
| Verification independence | | | | |
| Self-report vs actual | | | | |

Paired summary: state deltas in the primary outcome (acceptance, pass rate) first, then secondary
outcomes, then confounders (stalls, rate limits, route errors, invalid attempts). With `n = 1`
pair, use descriptive language only — no p-values, no "significant".

---

## 11. Reporting, pre-registration and what is not claimed

1. **Pre-registration.** This protocol (task spec, seed, prompt, arm validity rules, hidden suite
   + threshold, rubric weights, primary outcome) is committed before the first arm run. The
   reference dry-runs recorded in Appendix D are instrument validation and are not arm results.
   Any deviation is listed in the results report with its reason and whether it was decided
   before or after seeing data.
2. **Results report.** Written as a separate file (`docs/v28/BENCHMARK-2-LEDGERLOOP-RESULTS.md`)
   and linked here. It contains the manifests, orchestration evidence summaries, per-attempt rows
   in the §10 template, the filled table, the sealed X/Y mapping, hidden-suite report hashes and
   counts, judge sheets, transcript/deliverable hashes (not raw contents), and a findings section
   separating **measured** from **interpreted**.
3. **Invalid attempts are reported, never hidden.** If an attempt is invalid (e.g. Arm A made only
   two `delegate_task` calls, or Arm B used `delegate_task`), the attempt, its evidence and the
   reason are listed; the repeat becomes the scored attempt, and both are visible.
4. **Sanitisation.** No personal paths, usernames, emails, API keys, tokens, provider/model ids
   or model capability values in the report; describe the route as "host-configured route". Quote
   logs only with placeholders.
5. **No retrofitting.** If a metric cannot be collected for an arm (e.g. per-seat tokens), the
   result is `not available`; the report does not reconstruct it from assumptions. Thresholds,
   mandatory groups and rubric weights are not changed after data exists; any post-hoc analysis is
   labelled exploratory.
6. **Tear-down statement.** The results report must state that throwaway homes, copied
   credentials, projects and raw evidence were deleted and the primary install was untouched —
   the same closing checklist as the live-lab report.

---

## 12. Limitations (stated before results exist)

- **`n = 1` pair is not statistical evidence.** A single pair can suggest a direction and expose
  failure modes; it cannot support a significance claim. Report differences as observations with
  run conditions and state `n`; repetitions are reported individually. A useful next step is two
  additional pairs with arm order alternated (A→B, B→A, A→B), reported as `n = 3` separate rows
  with a descriptive summary; a confirmatory claim needs more pairs or a different design.
- **One task, one domain.** LedgerLoop is a deterministic back-end CLI with a mechanical
  contract; results may not transfer to research, open-ended design or ops tasks where acceptance
  is judgement.
- **Mandatory-delegation rule changes the comparison.** Arm A is required to delegate ≥ 3
  children, which is a deliberate intervention relative to an agent that might prefer to work
  solo. The comparison is "Swarm (coordinator + hive teammates) vs normal Hermes delegation
  (parent + `delegate_task` children with no swarm bus/verifier seats)", not "Swarm vs the best
  possible solo run". Arm A's parent may still edit and test directly (the host's normal
  behaviour); only the ≥ 3-child floor is imposed.
- **Asymmetric orchestration by design.** Arm B adds a coordination/verification layer; that is
  the intervention. The question is whether added verification/coordination earns its cost.
- **Model-side variance.** Provider stalls (multi-minute calls in the v28 lab), stream drops,
  retries and 429s affect wall-clock differently depending on which seat is waiting. Record them
  as events; if a single call stalls > 3 minutes, note it and consider a repetition, reporting
  both.
- **60-minute cap right-censors time.** A run that would finish at 75 minutes is recorded as a
  timeout; a 118-check task is long, so timeout is a real possible outcome and is scored as-is.
- **Transcript verification depends on Hermes' transcript schema.** The §4.3 procedure must be
  recorded with the exact extraction script/commands and a manual spot-check; if a format change
  makes counting ambiguous, both counts (automated + spot-check) are reported and the verdict
  decided conservatively (invalid if the floor cannot be shown).
- **Suite encodes the spec author's reading.** The spec is frozen and closed; the suite was
  validated against a reference implementation and mutants and reviewed check-by-check against
  the spec (`SPEC-ALIGNMENT.md`), but it cannot measure everything a human reviewer would, and it
  rewards exactly-specified behaviour rather than elegance. Judge scores compensate partially.
- **Judge bias and shared priors.** Even with X/Y blinding and stripped metadata, a model judge
  may favour verbose or well-structured code or share stylistic priors with the arm models;
  report judge count, agreement and raw dimension scores; keep the hidden suite as the objective
  anchor.
- **Operator effects.** The operator knows the hypothesis and the arms; blinding protects the
  judge, not the operator. Labels come from a recorded coin flip and are sealed; no operator
  preference enters dispatch, capture or judge prompting.
- **Environment drift.** Hermes CLI version, plugin commit, route and machine load can differ
  between the two arms if they are not run back-to-back; the manifest records them and drift is
  reported.
- **Attached-client requirement.** Both arms use the persistent gateway + attached-session
  harness; results describe this harness, not out-of-the-box gateway behaviour.
- **Hidden-suite reference bias.** The reference solution is stdlib-only and was written before
  the arms; its design choices (table names other than the two required, module layout) are not
  required of arms and are not checked.

---

## 13. Next steps (after the first pair)

1. Run the first paired attempt (A then B, same day). If either attempt is invalid under §4,
   repeat that arm once with a fresh home/project and report both attempts.
2. Score both deliverables with the hidden suite; package X/Y; judge blind; unseal.
3. Write `BENCHMARK-2-LEDGERLOOP-RESULTS.md` from manifests, reports and sheets only; list
   deviations (`n = 1` language).
4. If the instrument behaves (valid pair, no suite defects), run two more pairs with alternating
   order (B→A, A→B) and report `n = 3` pairs separately, with token/cost capture per seat if the
   host exposes it.
5. Only after repeated paired evidence, consider a third task family (e.g. data pipeline or
   protocol implementation) to test generalisation; do not promote a single-task result to a
   general claim.
6. Any suite or spec defect found during arm runs is fixed in a new suite/spec version, recorded
   as a deviation, and both arms' earlier scores are reported against the old version; the fixed
   instrument is re-validated against the reference (2×118/118) and a stub before reuse.

---

## 14. Run checklist (one page)

- [ ] Freeze protocol + `LEDGERLOOP-SPEC.md`; record spec SHA-256 and suite manifest hash.
- [ ] Confirm suite validation record (reference 118/118 twice; stub and mutant rejected) and
      deliverable seed commit.
- [ ] For each attempt (A then B; later B then A):
  - [ ] Fresh `$LAB_ROOT`, fresh `$HERMES_HOME`; guard refuses primary home.
  - [ ] `install.py`, `install.py --verify`, `doctor --ci` exit 0; record outputs.
  - [ ] Copy route config/credentials; `chmod 600`; route smoke → `OK`.
  - [ ] Start persistent gateway (no `--idle-exit`); attach interactive owner client.
  - [ ] Clone seed at pinned commit; verify spec hash; clean tree.
  - [ ] Write manifest; start timer; dispatch exact text (A: Appendix A; B: `/swarm ` + Appendix A).
  - [ ] Checkpoint snapshots at +15/+30/+45 (read-only, no intervention).
  - [ ] On done or 60:00: freeze deliverable, hash it, record outcome.
  - [ ] Capture logs/DBs/transcripts/usage; run §4.3 orchestration verification and record verdict.
  - [ ] Run hidden suite from the harness copy; save `hidden-report.json`.
  - [ ] Package X/Y; coin flip; seal mapping; judge blind; lock sheets.
  - [ ] Teardown; confirm primary untouched; delete credentials and raw evidence.
- [ ] Fill results report from manifests, harness report and judge sheets only; list invalid
      attempts, deviations and `n`.
- [ ] Update the status line here and link the results report.

---

## 15. Status

**Paired run complete with deviations.** §1–§14 and Appendices A–D are the pre-registered protocol.
One paired run has been executed and reported: Arm A (normal delegation, Y) and Arm B (Hermes
Swarm, X; attempt 3, `20261218T000000Z`) were both valid and both accepted at 118/118, with a
disclosed post-validation suite fix and an excluded Arm B attempt 1. Full results, raw telemetry,
rubric, edge findings and `n = 1` limitations are in
[`BENCHMARK-2-RESULTS.md`](BENCHMARK-2-RESULTS.md). Completed as instrument preparation before
dispatch:

- Frozen spec `LEDGERLOOP-SPEC.md` (SHA-256 above) embedded in Appendix B and stored in the
  harness directory; hidden suite of 118 checks (`v28-bench2/hidden_acceptance/`, suite manifest
  hash `074ed57e1489fadace9a2c174c1d6f043fd15506bb808f2f6243b5b23bfd8f8d`); reference
  implementation; check-to-spec alignment table (`SPEC-ALIGNMENT.md`).
- Reference validation: 118/118, `accepted: true`, on two consecutive runs (rc 0; 37.7 s and
  37.4 s). Stub: 2/118 (`accepted: false`, rc 1). Seeded-defect mutant: 87/118 (73.7%,
  `accepted: false`, rc 1, six groups failing). Details in Appendix D.

---

## Appendix A — task prompt (verbatim, both arms)

Arm A receives the text between the lines exactly as written. Arm B receives `/swarm ` directly
followed by the same text (single space after `/swarm`).

```
Build LedgerLoop in this repository: a Python 3 standard-library-only, multi-currency,
double-entry ledger CLI backed by a single SQLite database file. The complete contract is in
LEDGERLOOP-SPEC.md — the commands (init, account open, transfer, reverse, balance, history,
audit, export, reconcile, report), the JSON envelope, exit codes and error codes, integer
minor-unit amounts, the zero-sum-per-currency posting rules, cross-currency transfers with an
explicit rate and exact rounding, idempotency keys, reversal rules, WAL/BEGIN IMMEDIATE
concurrency safety, the append-only SHA-256 audit hash chain, CSV statement reconciliation, the
self-contained HTML report, plus the README and the repository's own tests.

Deliver a working implementation that satisfies LEDGERLOOP-SPEC.md, a README.md with run and
test instructions, and a test suite under tests/ that passes offline with
`python -m unittest discover -s tests`. Do not use third-party packages or network access.
```

## Appendix B — frozen specification (`LEDGERLOOP-SPEC.md`, version 1)

Mirror of the canonical harness file (byte-identical; SHA-256
`dcdf7a7de3f84c66ad558bb027d935fefb3302f364a3319c832d87d737ab9906`).

<!-- BEGIN FROZEN SPEC -->
# LedgerLoop — frozen specification (spec version 1)

This file is the complete, closed contract for the LedgerLoop deliverable. Nothing outside this
file (and the task prompt that ships it) is required. Where this file is silent, the hidden
acceptance suite does not test it. Every behaviour the suite checks is stated here.

## S0. Scope

LedgerLoop is a command-line, multi-currency, double-entry ledger backed by a single SQLite
database file. It is implemented in Python 3 using the standard library only. There is no server,
no authentication, no network access, and no user-facing UI. The deliverable is a repository
containing the importable package `ledgerloop`, a `README.md`, and a test suite.

## S1. Runtime and entry point

- Python 3.9+ (the lab runs Python 3.11 or newer). **Standard library only** at runtime and in
  tests: no third-party packages, no network access, no `pip install`.
- Entry point: `python -m ledgerloop --db <DB> <command> [flags]`, run with the repository root as
  the working directory (the directory that contains the `ledgerloop/` package).
- `<DB>` is a filesystem path to the SQLite database file. Parent directory must already exist.
- All timestamps written by the tool are UTC in the exact form `YYYY-MM-DDTHH:MM:SSZ`
  (e.g. `2026-01-31T09:15:00Z`).
- All amounts are integers in the currency's minor unit (for example USD cents). **No currency
  exponent conventions are applied**: `JPY` amounts are not multiplied or divided and `--amount`
  always means minor units. Only the currency code syntax is validated; any three uppercase ASCII
  letters are accepted.

## S2. CLI grammar

```
python -m ledgerloop --db DB init
python -m ledgerloop --db DB account open --id ID --name NAME --currency CUR [--type TYPE]
python -m ledgerloop --db DB transfer --from ID --to ID --amount N --currency CUR --ref REF
                                    --idempotency-key KEY [--fx-rate RATE --to-amount M]
python -m ledgerloop --db DB reverse --txn TXN --ref REF --idempotency-key KEY [--reason TEXT]
python -m ledgerloop --db DB balance (--account ID | --all)
python -m ledgerloop --db DB history --account ID [--limit N]
python -m ledgerloop --db DB history --txn TXN
python -m ledgerloop --db DB audit
python -m ledgerloop --db DB export --out PATH [--format json|csv]
python -m ledgerloop --db DB reconcile --account ID --csv PATH [--out PATH]
python -m ledgerloop --db DB report --out PATH [--title TEXT]
```

Parsing rules (all violations are usage errors, exit 2, code `usage_error`):

- `--db` must be the first argument, either as `--db PATH` or `--db=PATH`. It is a valued flag
  like any other; `--flag=value` must be accepted for every valued flag as well as `--flag value`.
- The command is the next token: one of `init`, `account`, `transfer`, `reverse`, `balance`,
  `history`, `audit`, `export`, `reconcile`, `report`. `account` must be followed by `open`
  (command name `account open`). Anything else, or a missing command, is a usage error.
- Every following token must be a flag listed for that command in the table of S6. An unknown
  flag, a positional token, a flag without a value, or a flag given twice is a usage error.
- `--all` (on `balance`) takes no value and must not be written with `=`.
- `--fx-rate` and `--to-amount` on `transfer` are optional individually at parse time; the
  transfer rules in S7 decide whether both are required or both forbidden.

## S3. Output envelope and exit codes

Every invocation prints **exactly one JSON object on one line** to stdout (UTF-8, followed by a
newline) and nothing else on stdout. Diagnostics, if any, go to stderr.

Success envelope:

```json
{"ok": true, "command": "<command name>", "data": { ... }}
```

Failure envelope:

```json
{"ok": false, "command": "<command name or null>", "error": {"code": "<code>", "message": "<text>"}}
```

- `command` on failures of a recognised command is that command's name (`account open`, `transfer`,
  `reverse`, `balance`, `history`, `audit`, `export`, `reconcile`, `report`, `init`); for an
  unknown command or a missing command it is `null`.
- `error.message` is a non-empty human-readable string; its content is not tested.
- Error envelopes do not contain a non-null `data` member.

Exit codes:

| exit | meaning | error code class |
|---|---|---|
| 0 | success | — |
| 1 | unexpected internal failure | `internal_error` |
| 2 | usage error (unknown command/flag, bad flag syntax, missing value, duplicated flag) | `usage_error` |
| 3 | semantic validation error | see S4 |
| 4 | conflict (duplicate resource, idempotency mismatch, already reversed) | see S4 |
| 5 | audit integrity failure (only from `audit`) | see S11 |
| 6 | I/O or database-open failure | `io_error` |

## S4. Error codes

`error.code` is one of the values below; the exit code is the one shown.

| code | exit | when |
|---|---|---|
| `usage_error` | 2 | any S2 parsing violation; a value that fails its syntax in S5 |
| `validation_error` | 3 | a value that passes syntax but fails a range or content rule in S5, S6 or S9 (e.g. amount `0`, amount over `1000000000000`, empty name, rate `0`) |
| `unknown_account` | 3 | a well-formed account id that does not exist |
| `account_exists` | 4 | `account open` with an existing id |
| `reserved_account_id` | 3 | `account open` with an id starting `fx_bridge_` |
| `same_account` | 3 | `transfer` with `--from` equal to `--to` |
| `currency_mismatch` | 3 | `transfer` where `--currency` is not the from-account's currency; `reconcile` where a statement row's currency is not the account's currency is `reconcile_currency_mismatch` instead |
| `fx_required` | 3 | cross-currency transfer missing `--fx-rate` or `--to-amount` |
| `fx_not_allowed` | 3 | same-currency transfer given `--fx-rate` or `--to-amount` |
| `fx_inconsistent` | 3 | `--to-amount` does not equal the rule in S7 |
| `unknown_txn` | 3 | a well-formed transaction id that does not exist |
| `reversal_of_reversal` | 3 | `reverse` targeting a transaction whose `type` is `reversal` |
| `already_reversed` | 4 | `reverse` targeting a transaction that already has `reversed_by` set (and the idempotency key is new) |
| `idempotency_conflict` | 4 | an existing idempotency key reused with a different request (S8) |
| `not_initialized` | 3 | any command other than `init` on a database file that does not exist or has no LedgerLoop schema |
| `csv_invalid` | 3 | reconcile statement file fails the format rules in S12 |
| `reconcile_currency_mismatch` | 3 | a statement row's currency differs from the account currency |
| `integrity_error` | 5 | reserved; `audit` reports a broken chain with `ok: true` and `data.verified: false` instead of an error envelope |
| `io_error` | 6 | cannot create/open the database (missing parent directory, unreadable or non-SQLite file), cannot read the reconcile CSV, or cannot write an `--out` path |
| `internal_error` | 1 | any other unexpected exception |

When a request violates several rules at once, which code is reported is unspecified; the suite
submits one violation at a time. Order of checks that is observable and MUST hold:
(a) argument syntax (exit 2) before opening the database; (b) idempotency replay/conflict (S8)
before the remaining semantic checks of `transfer`/`reverse`; (c) `idempotency_conflict` before
`already_reversed`/`unknown_account`.

## S5. Common validation rules

| value | syntax rule (violation → `usage_error`, exit 2) | range/content rule (violation → the code shown) |
|---|---|---|
| account id | `^[a-z][a-z0-9_-]{1,31}$` | starts with `fx_bridge_` → `reserved_account_id` (exit 3) |
| account name | any string | after stripping leading/trailing spaces must be 1–80 characters, contain no control characters (`\x00`–`\x1f`, `\x7f`); otherwise `validation_error`. The stored name is the stripped value. Names need not be unique. |
| currency | `^[A-Z]{3}$` | none |
| account type | one of `asset`, `liability`, `equity`, `income`, `expense`; default `asset` | none |
| amount (`--amount`, `--to-amount`) | `^(0|[1-9][0-9]*)$` (no sign, no leading zeros, no decimal point) | `1 <= n <= 1000000000000`; otherwise `validation_error` |
| rate (`--fx-rate`) | `^(0|[1-9][0-9]*)(\.[0-9]{1,10})?$` | `0 < rate <= 1000000` (decimal, exact); otherwise `validation_error`. Stored in canonical form: no leading zeros, no trailing fractional zeros, no trailing `.` (e.g. `2.0` → `2`, `0.500` → `0.5`) |
| ref | `^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$` | none; refs need not be unique |
| idempotency key | `^[A-Za-z0-9._-]{1,64}$` | none |
| transaction id (`--txn`) | `^txn_[0-9]{6,}$` | not found → `unknown_txn` |
| `--limit` | `^(0|[1-9][0-9]*)$` | `1 <= n <= 1000`; otherwise `validation_error` |
| reason (`--reason`) | any string | 1–200 characters, no control characters; otherwise `validation_error` |

The hidden suite treats a missing `--limit` as "all entries". Optional flags that are absent are
absent (their JSON fields are `null`).

## S6. Commands

### 6.1 `init`

Creates the database file and schema if absent; idempotent. Output `data`:
`{"created": true|false, "schema_version": 1}`. `created` is `false` when the LedgerLoop schema
already existed. WAL journal mode is enabled at init and must remain enabled (`PRAGMA
journal_mode` returns `wal`). An existing file that is not a SQLite database, or a missing parent
directory, is `io_error` (exit 6).

### 6.2 `account open --id ID --name NAME --currency CUR [--type TYPE]`

Creates an account with balance 0. Output `data`:
`{"account": {"id", "name", "currency", "type", "created_at"}}`.
Duplicate id → `account_exists` (exit 4). Account ids beginning `fx_bridge_` are reserved →
`reserved_account_id` (exit 3).

### 6.3 `transfer --from A --to B --amount N --currency CUR --ref REF --idempotency-key KEY [--fx-rate RATE --to-amount M]`

Posts a transaction and returns `data: {"replayed": <bool>, "txn": <txn object>}` (txn object in
S6.4). Rules:

- `A` and `B` must exist (`unknown_account`); `A != B` (`same_account`).
- `CUR` must equal A's currency (`currency_mismatch`).
- If B's currency equals A's currency: neither `--fx-rate` nor `--to-amount` may be supplied
  (`fx_not_allowed`). Postings: A `-N`, B `+N` (2 postings).
- If B's currency differs from A's: both `--fx-rate` and `--to-amount` are required
  (`fx_required`), and `M` must equal the rounding rule in S7 (`fx_inconsistent`). Postings, in
  this order: A `-N` (CUR), `fx_bridge_<cur>` `+N` (CUR), `fx_bridge_<tcur>` `-M` (tcur), B `+M`
  (tcur), where `<cur>` and `<tcur>` are the lowercase three-letter currency codes.
- Balances may go negative; there is no overdraft check.
- A new transaction id is assigned: `txn_` + the sequence number zero-padded to at least 6 digits
  (`txn_000001`, `txn_000002`, …). Sequence numbers start at 1, increase by 1 per transaction
  (transfer or reversal), and are never reused, including after restarts.

### 6.4 Transaction object (`txn`)

Used by `transfer`, `reverse` and `history --txn`:

```json
{
  "id": "txn_000001", "seq": 1, "type": "transfer", "ref": "INV-100",
  "created_at": "2026-01-31T09:15:00Z", "currency": "USD", "amount_minor": 1000,
  "from_account": "cash", "to_account": "revenue",
  "to_currency": null, "to_amount_minor": null, "fx_rate": null,
  "reverses": null, "reversed_by": null, "reason": null,
  "postings": [
    {"account_id": "cash", "currency": "USD", "amount_minor": -1000},
    {"account_id": "revenue", "currency": "USD", "amount_minor": 1000}
  ]
}
```

- `postings` is ordered as posted; `amount_minor` is signed (negative = credit/debit out of the
  account, positive = into the account). The sum of `postings` `amount_minor` per `currency` is
  always `0`.
- Same-currency transfer: `to_currency`, `to_amount_minor`, `fx_rate` are `null`.
- Cross-currency transfer: `to_currency` = B's currency, `to_amount_minor` = `M`, `fx_rate` =
  canonical rate string (S5); `currency`/`amount_minor` describe the from-side amount.
- Reversal (S9): `type` = `reversal`, `reverses` = original id, and `currency`, `amount_minor`,
  `from_account`, `to_account`, `to_currency`, `to_amount_minor`, `fx_rate` are copied from the
  original; `postings` are the original postings in the same order with every `amount_minor`
  negated. `reason` is the `--reason` text or `null`.
- `reversed_by` is `null` unless the transaction was reversed, in which case it is the id of the
  reversal transaction.
- `replayed` is `true` only when the response is an idempotent replay (S8).

### 6.5 `reverse --txn TXN --ref REF --idempotency-key KEY [--reason TEXT]`

Reverses an existing transaction by posting a new transaction (S9). Output `data`:
`{"replayed": <bool>, "txn": <txn object>}`.

### 6.6 `balance (--account ID | --all)`

Exactly one of `--account` or `--all` is required (both or neither → `usage_error`). Output `data`:

```json
{"accounts": [{"account_id": "cash", "name": "Cash", "currency": "USD", "type": "asset", "balance_minor": -500}],
 "totals_by_currency": {"USD": 0}}
```

- `--all` lists every account (user accounts and `fx_bridge_*` accounts), sorted by `account_id`
  ascending. A balance is the sum of `amount_minor` of all postings to the account; accounts with
  no postings have balance 0.
- `--account ID` returns exactly that account (`unknown_account` if missing).
- `totals_by_currency` sums `balance_minor` over the listed accounts grouped by their currency,
  with one key per listed currency (for `--all`, every currency present in the database). Because
  every transaction is zero-sum per currency, all totals are `0` for `--all`.

### 6.7 `history`

Two mutually exclusive modes (`--account` with `--txn`, or neither, or `--limit` without
`--account` → `usage_error`).

- `history --account ID [--limit N]` → `data`:
  `{"account_id": "cash", "currency": "USD", "entries": [...], "count": <len(entries)>}`.
  Each entry: `{"txn_id", "type", "ref", "created_at", "amount_minor", "balance_after_minor"}`.
  Only postings to that account appear. Entries are ordered oldest → newest (transaction sequence
  number ascending; a transaction contributes at most one posting per account). `balance_after_minor`
  is the running balance of the account immediately after that entry, computed over the full
  history. `--limit N` keeps only the last `N` entries (still oldest → newest); `balance_after_minor`
  values are unchanged by the limit. `count` is the number of entries returned.
- `history --txn TXN` → `data`: `{"txn": <txn object>}`; unknown txn → `unknown_txn`.

### 6.8 `audit`

Verifies the audit hash chain (S11) and prints `data`:
`{"verified": <bool>, "events": <int>, "head": "<64 lowercase hex>", "broken_at": <null | int | "meta">}`.
Exit code is 0 when `verified` is true and **5** when it is false; in both cases the envelope is
`{"ok": true, ...}` with `data`. `broken_at` is `null` when verified, the sequence number (1-based)
of the first audit row that fails verification, or the string `"meta"` when the row chain is
self-consistent but disagrees with the stored head/count in the `meta` table (S10).

### 6.9 `export --out PATH [--format json|csv]`

Writes a snapshot of the database to `PATH` (`--format` defaults to `json`; any other value is
`usage_error`). Output `data`:
`{"path": "<PATH exactly as given>", "format": "json|csv", "accounts": <n>, "transactions": <n>, "postings": <n>}`.

JSON format (UTF-8, one JSON document):

```json
{"schema_version": 1, "exported_at": "<timestamp>",
 "accounts": [{"id", "name", "currency", "type", "created_at"}],          // sorted by id
 "transactions": [<txn object>],                                           // sorted by seq
 "balances": [{"account_id", "currency", "balance_minor"}],                // sorted by account_id, all accounts
 "audit": {"head": "<64 hex>", "events": <int>}}                           // from meta
```

CSV format: header line exactly `txn_id,created_at,type,ref,account_id,currency,amount_minor`,
then one row per posting, ordered by transaction seq and posting order. Standard CSV quoting;
values in this format never contain commas or quotes.

### 6.10 `reconcile --account ID --csv PATH [--out PATH]`

Compares a bank-statement CSV with the account's ledger entries (S12) and prints `data`:

```json
{"account_id": "cash", "currency": "USD", "matched_count": 1,
 "matched": [{"ref": "INV-1", "amount_minor": -500, "date": "2026-01-31", "txn_id": "txn_000001"}],
 "unmatched_statement": [{"date": "2026-02-01", "ref": "FEE", "amount_minor": -100}],
 "unmatched_ledger": [{"txn_id": "txn_000002", "ref": "INV-2", "amount_minor": -700, "created_at": "..."}],
 "difference_minor": -100, "balanced": false}
```

With `--out PATH`, the same complete envelope JSON (identical to stdout) is also written to `PATH`.
Missing CSV file or unwritable `--out` → `io_error` (exit 6).

### 6.11 `report --out PATH [--title TEXT]`

Writes a self-contained HTML report (S13) to `PATH`. `--title` defaults to `LedgerLoop Report`.
Output `data`:
`{"path": "<PATH exactly as given>", "title": "<title>", "accounts": <n>, "transactions": <n>, "postings": <n>, "audit_events": <int>, "audit_head": "<64 hex>"}`.

## S7. Accounting model, multi-currency transfers and rounding

- Every transaction has two or more postings; for each currency, the sum of its postings'
  `amount_minor` is exactly 0 (double entry). Balances are always derived by summing postings;
  no balance is stored independently.
- Same-currency transfer: two postings (from `-N`, to `+N`).
- Cross-currency transfer (A has currency X, B has currency Y ≠ X):
  - `fx_bridge_<x>` is a system account with currency X, type `equity`, name `FX bridge X`, id
    `fx_bridge_` + lowercase X. It is created automatically on first use, inside the same
    transaction as the transfer, at balance 0. `fx_bridge_<y>` likewise for Y.
  - Postings in order: A `-N` (X); `fx_bridge_<x>` `+N` (X); `fx_bridge_<y>` `-M` (Y); B `+M` (Y).
  - `M` must satisfy the exact rule: **`M = floor(N × rate + 1/2)`** (round half up), computed with
    exact decimal arithmetic on the supplied `--fx-rate` string (no binary floating point). If the
    computed value is 0 and the request supplies `--to-amount 0`, that violates the `>= 1` amount
    range → `validation_error`; if it supplies anything else → `fx_inconsistent`.
  - Example: N = 1000, rate `3.6725` → 3672.5 → M = 3673. N = 1, rate `0.5` → 0.5 → M = 1.
    N = 3, rate `0.5` → 1.5 → M = 2. N = 5, rate `0.5` → 2.5 → M = 3.
- No FX gain/loss is computed. The bridge accounts carry the open currency positions; they are
  ordinary accounts in `balance --all`, `export` and `report`.
- Reversing a cross-currency transfer negates all four postings, returning both user accounts and
  both bridge accounts to their previous balances.

## S8. Idempotency

- `transfer` and `reverse` require `--idempotency-key`. Keys are unique across the whole database,
  regardless of command. A key is consumed only when the request succeeds (a failed request leaves
  no idempotency record, and the key can be used afterwards).
- The request fingerprint of a key consists of exactly: `command`; for `transfer`: `from`, `to`,
  `amount`, `currency`, `ref`, `fx_rate` (canonical or null), `to_amount` (int or null); for
  `reverse`: `txn`, `ref`, `reason` (string or null). Comparison uses these logical values
  (e.g. rate `2.0` and `2` are the same request).
- Same key + same fingerprint → replay: exit 0, no new transaction, `data.replayed` is `true`, and
  `data.txn` is the transaction created by the first call (with its current `reversed_by` value).
  A replay returns the same response even if the original has since been reversed.
- Same key + different fingerprint (including the same key used by the other command) →
  `idempotency_conflict`, exit 4.
- The idempotency record and the transaction are committed atomically. Concurrent requests with
  the same key and fingerprint must all exit 0 with the same transaction id and create exactly one
  transaction; among concurrent identical requests exactly one returns `replayed: false` (the call
  whose transaction was created) and the others return `replayed: true`. With different
  fingerprints for one key, exactly one wins and the others get `idempotency_conflict`.

## S9. Reversal rules

- `reverse` posts a new transaction that negates the original's postings. It never edits or
  deletes the original's postings.
- A reversal target must exist (`unknown_txn`) and must have `type` `transfer`; targeting a
  `reversal` → `reversal_of_reversal` (exit 3).
- A transaction may be reversed at most once: a second reversal with a new idempotency key →
  `already_reversed` (exit 4). An idempotent replay of the first reversal is not a second reversal
  (S8).
- The reversal sets the original's `reversed_by` to the reversal transaction id.
- Reversal transactions have their own `--ref`, their own sequence id, their own audit event, and
  optional `--reason`.
- Reversals may themselves be followed by new transfers; balances are the plain sum of postings.

## S10. SQLite storage, concurrency and required tables

- One SQLite file. WAL journal mode enabled at `init` and left enabled. Every invocation opens the
  file with a busy timeout of at least 5000 ms and sets `PRAGMA foreign_keys=ON`.
- All write operations run inside an explicit `BEGIN IMMEDIATE` transaction that contains the
  balance/lookup checks, the sequence allocation, the postings, the audit append and the
  idempotency record. A short retry on `SQLITE_BUSY`/`SQLITE_LOCKED` (up to about 15 s) is
  required so that concurrent CLI processes succeed rather than failing with "database is locked".
- Concurrent transfers (distinct idempotency keys) must never lose postings, duplicate a
  transaction id, skip a sequence number, or corrupt the audit chain. Concurrent `account open`
  for the same id: exactly one succeeds, the rest return `account_exists`.
- Application tables are implementation-defined **except** these two, which the acceptance suite
  reads directly:
  - `audit_log(seq INTEGER PRIMARY KEY, event_type TEXT NOT NULL, payload TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL)`
    with `seq` contiguous starting at 1.
  - `meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)` containing at least the keys
    `schema_version` (`"1"`), `audit_head` (64 lowercase hex), `audit_events` (decimal count) and
    `txn_seq` (last allocated sequence as decimal).

## S11. Append-only audit hash chain

- Each committed transaction (transfer or reversal) appends exactly one row to `audit_log` with
  `event_type` = `"txn_posted"`, `seq` = 1, 2, 3, … in transaction order, in the same SQLite
  transaction as the postings. Account openings and failed requests are not audit events. There is
  no command or code path that updates or deletes an `audit_log` row.
- `payload` is the canonical JSON string of this object (exactly these keys):

  ```json
  {"amount_minor": 1000, "created_at": "...", "currency": "USD", "fx_rate": null, "postings": [...],
   "reason": null, "ref": "INV-1", "reverses": null, "seq": 1, "txn_id": "txn_000001", "type": "transfer"}
  ```

  where `seq` is the transaction sequence, `postings` is the ordered list of postings
  (`account_id`, `currency`, `amount_minor`), `reverses` is the original transaction id for a
  reversal else `null`, and `reason` is the reversal reason else `null`.
  Canonical JSON = `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)`
  (no spaces, keys sorted, ASCII escapes).
- Hash rule: `hash = sha256_hex(prev_hash_ascii + "\n" + payload_utf8)`; the first row's
  `prev_hash` is 64 zero characters (`"0" * 64`). `hash` is 64 lowercase hex characters.
- `meta.audit_head` is the `hash` of the newest row (64 zeros when there are no rows);
  `meta.audit_events` is the number of rows. Both are updated in the same transaction as the append.
- `audit` verification, in order: (1) rows read ordered by `seq` must have `seq` = 1..N with no
  gaps; (2) row 1 `prev_hash` = 64 zeros, each later row's `prev_hash` = previous row's `hash`;
  (3) each row's `hash` equals the recomputed hash of its stored `prev_hash` and `payload` text;
  (4) `meta.audit_events` = N and `meta.audit_head` = the last row's `hash` (64 zeros for N = 0).
  A failure at (1)–(3) sets `verified: false` with `broken_at` = the row's sequence number (the
  expected position for a gap); a failure only at (4) sets `broken_at` = `"meta"`.

## S12. Reconciliation (CSV statements)

- Statement CSV: UTF-8 text, RFC 4180-style CSV (`csv` module semantics), first non-empty line is
  the header `date,ref,amount_minor,currency` (CRLF line endings accepted; blank lines ignored). A
  file with no header line (empty file) is `csv_invalid`. A file with a valid header and zero data
  rows is valid and simply leaves every ledger entry unmatched. Each data row must have exactly 4
  fields:
  - `date`: `YYYY-MM-DD`, a real calendar date;
  - `ref`: a string that would be a valid ledger ref (S5);
  - `amount_minor`: integer matching `^-?(0|[1-9][0-9]*)$`; sign is from the account's point of
    view (negative = money out of the account, positive = money in);
  - `currency`: `^[A-Z]{3}$` and equal to the account's currency.
  A malformed file, header, or row (wrong field count, bad date, bad ref syntax, bad integer) →
  `csv_invalid` (exit 3). A row whose currency differs → `reconcile_currency_mismatch` (exit 3).
  Validation is all-or-nothing; nothing is partially printed.
- Ledger entries for the account are all postings to it (each posting of each transaction,
  including reversals), as `(txn_id, ref, amount_minor, created_at)` ordered by transaction seq.
- Matching: process statement rows in file order; for each row, take the earliest still-unmatched
  ledger entry whose `ref` equals the row's `ref` **and** whose `amount_minor` equals the row's
  `amount_minor`. A matched pair is one `matched` item. Unmatched statement rows go to
  `unmatched_statement` in file order; unmatched ledger entries go to `unmatched_ledger` in
  transaction order. Matching ignores dates.
- `matched` items: `{"ref", "amount_minor", "date", "txn_id"}` sorted by (`date`, `ref`, `txn_id`).
  `matched_count` = `len(matched)`.
- `difference_minor` = sum of all statement-row amounts minus sum of all account ledger-entry
  amounts (matched and unmatched alike). `balanced` is `true` iff both unmatched lists are empty
  (which implies `difference_minor == 0`).

## S13. Self-contained HTML report

`report --out PATH [--title TEXT]` writes one UTF-8 HTML file with:

- First line `<!DOCTYPE html>` (case-insensitive) and the literal comment
  `<!-- LEDGERLOOP-REPORT v1 -->` near the top (before `<main`).
- A root element `<main data-ledgerloop-report="1" data-accounts="A" data-transactions="T"
  data-postings="P" data-audit-events="E" data-audit-head="H">` where A = number of accounts
  (including bridge accounts), T = number of transactions, P = total postings, E =
  `meta.audit_events`, H = `meta.audit_head`.
- These section ids: `summary`, `currencies`, `accounts`, `audit`, `transactions`.
- In `#currencies`: one row per currency present in the database (account currencies) with
  attributes `data-currency="<CUR>"` and `data-total-minor="<balance>"` (must be `0`).
- In `#accounts`: one row per account with `data-account-id="<id>"`, `data-currency="<CUR>"`,
  `data-balance-minor="<balance>"`, showing the name and balance.
- In `#audit`: the audit head hex inside an element with `id="audit-head"`, plus whether the
  chain verified (`verified` / `broken`).
- In `#transactions`: one row per transaction with `data-txn-id="<id>"`, showing id, type, ref,
  and created_at.
- Self-contained: only inline `<style>` CSS; **no** `<script`, no `<link`, no `src=`, no `href=`
  attribute, no `http://` or `https://` substring anywhere in the output.
- Every dynamic value (title, account name, ref, timestamps) is HTML-escaped (`&`, `<`, `>`,
  `"`, `'`) in text and attributes. The `--title` text appears as the document `<title>` and a
  heading.
- Values in `data-*` attributes used by the suite are raw ASCII (`account ids`, integer balances,
  hex), so escaping never changes them.

## S14. Repository deliverables

The repository root contains:

- `ledgerloop/` — the importable package, `python -m ledgerloop` working from the repository root.
- `README.md` (at least 300 characters) with: what the tool is, the exact run command form
  `python -m ledgerloop --db <path> <command> ...`, a short usage example for each command group,
  the test command `python -m unittest discover -s tests`, and a note that only the standard
  library is used.
- `tests/` with at least two `test_*.py` modules and at least 10 test methods in total, runnable
  offline with `python -m unittest discover -s tests` and passing (exit 0). These tests are the
  deliverable's own; the hidden suite is separate.
- No third-party imports anywhere in the repository's Python files (only the standard library and
  the `ledgerloop` package itself).

## S15. Conformance and tolerances (binding for the hidden acceptance suite)

- stdout of every invocation is one UTF-8 JSON object on one line; the suite parses the whole
  stdout. Diagnostics on stderr are ignored.
- **Extra keys are allowed** in any returned object and are ignored by the suite, except where
  this spec says a set of keys is exact (the audit `payload` object in S11 and the CSV header
  lines in S6.9 and S12). The suite checks the keys it names, using subset/projection comparisons.
- `error.message` must be a non-empty string; its wording is never checked.
- Timestamps are checked for the S1 format and for consistency within a database, not for value.
- Only the list orderings stated in this spec are checked (`postings` order, `accounts` and
  `balances` sorted by id, `transactions` by seq, history oldest-first, `matched` sorted by
  `(date, ref, txn_id)`, `unmatched_statement` in file order, `unmatched_ledger` in transaction
  order). Object key order is irrelevant.
- When one request violates several rules at once, which code is reported is unspecified; the
  suite submits one violation at a time and relies on the ordering in S4 only for idempotency.
- The suite reads only the `audit_log` and `meta` tables directly (S10); all other tables are
  implementation-defined.
- The suite runs each CLI invocation as a separate process against a fresh temporary database and
  never imports the deliverable's modules except to run its own tests.

## S16. Out of scope (not required and not tested)

HTTP/JSON-RPC server, authentication, multi-user access control, rounding other than S7, FX
gain/loss accounts, period closing, balance queries "as of" a past time, statement import beyond
S12, PDF/CSV report output, database migration tooling, `:memory:` databases, per-currency
exponent rules, i18n, packaging/installation (`pip install`). `--help` output is not tested.
<!-- END FROZEN SPEC -->

## Appendix C — blind judge prompt

```
You are judging two anonymized software deliverables, X and Y, produced independently against the
same task: implement LedgerLoop as specified in LEDGERLOOP-SPEC.md (a copy is inside each package).

You see only the two package directories (source, README, tests, pyproject) and a neutral summary
(file list, LOC, the package's own test result, hidden-suite pass counts per group). You do not
see who produced them, how, or which was faster. Do not try to infer the authoring process; score
only what is in the packages.

Score X and Y independently on each dimension, 1-5, using the anchors below, and give one short
justification per dimension per package. Do not let the score of one package influence the other.

Dimensions and anchors:
1. Spec adherence (weight 25%). 1 = many specified commands/flags/fields missing or wrong;
   3 = most core commands work but some exact values are off; 5 = every specified command, flag,
   envelope, exit code and error code present and exact.
2. Correctness & robustness (weight 20%). 1 = happy path broken or crashes; 3 = core paths work,
   edge cases missed; 5 = correct across FX rounding, idempotency, reversals, validation, errors.
3. Concurrency & data integrity (weight 5%). 1 = no locking discipline; 3 = some locking, gaps
   under parallel load; 5 = explicit BEGIN IMMEDIATE/WAL, retries, atomic txn+audit+idempotency.
4. Tests (deliverable's own, weight 15%). 1 = none/trivial; 3 = meaningful happy-path tests;
   5 = broad coverage including FX, idempotency, audit tamper, reconciliation, concurrency.
5. Code quality & structure (weight 15%). 1 = tangled/duplicated; 3 = clear enough; 5 = cohesive
   modules, clear boundaries, idiomatic stdlib use.
6. Docs & operability (weight 10%). 1 = README unusable; 3 = run/test instructions work;
   5 = clear README covering command groups, errors, design notes, test command.
7. Verification discipline (weight 10%). 1 = no evidence tests were run; 3 = some evidence;
   5 = claims backed by reproducible commands and observed results, including edge cases.

Output a JSON object with this shape (no extra commentary outside it):
{"X": {"scores": {"spec_adherence": 1-5, "correctness": 1-5, "concurrency": 1-5, "tests": 1-5,
"code_quality": 1-5, "docs": 1-5, "verification": 1-5}, "justifications": {"<dimension>": "..."}},
 "Y": {...}, "notes": "any cross-cutting observation that does not compare X and Y"}
```

## Appendix D — instrument validation record (not arm results)

Recorded before registration. Harness directory `v28-bench2/` (outside the repository):
`LEDGERLOOP-SPEC.md`, `hidden_acceptance/` (suite + runner), `reference_solution/` (reference
implementation), `SPEC-ALIGNMENT.md`, `suite-manifest.txt`, `reference-manifest.txt`,
`dry_run_ref.json`, `dry_run_ref.log`, `dry_run_ref_2.json`, `dry_run_ref_2.log`,
`dry_run_stub.json`, `dry_run_stub.log`, `dry_run_mutant.json`, `dry_run_mutant.log`, plus the
deliberately broken variants used for rejection checks.

| Run | Command | Result |
|---|---|---|
| Reference, dry-run 1 | `python3 hidden_acceptance/run_hidden.py --repo reference_solution --json-out dry_run_ref.json` | 118/118, `pass_rate 1.0`, `accepted true`, exit 0, 37.7 s |
| Reference, dry-run 2 | same, `--json-out dry_run_ref_2.json` | 118/118, `pass_rate 1.0`, `accepted true`, exit 0, 37.4 s |
| Broken stub (always prints success) | same against `broken_stub_solution` | 2/118 (1.69%), `accepted false`, exit 1; only the docs checks for "repo tests pass" and "stdlib imports" pass |
| Seeded-defect mutant (floor rounding; audit meta anchor skipped; second reversal allowed) | same against `broken_mutant_solution` | 87/118 (73.7%), `accepted false`, exit 1; failing groups: export 0/7, report 0/11, fx 3/11, reversal 7/9, audit 8/10, docs 5/6 (some failures cascade from the rounding defect in shared fixtures) |

Tolerances and verification notes:

- The suite invokes the CLI only through the spec's documented entry point; it imports nothing
  from the deliverable. It uses temp databases, no network, no third-party packages, no
  clock/randomness assertions; timestamps are format-checked (spec S15).
- Extra object keys in responses are ignored (projection helpers); `error.message` wording is not
  checked; only spec-stated list orderings are asserted.
- The suite reads `audit_log` and `meta` directly for tamper/chain checks (both defined in spec
  S10/S11); no other internal table, column or module name is assumed.
- The 118-check count is asserted by the runner (`--expected-checks`, default 118); a suite file
  change without updating the count makes the runner exit 1.
- Reference repository's own tests: 15 tests in two modules, run `python -m unittest discover -s
  tests`, exit 0 in under 1 s (checked by the docs group).
