# Productivity experiment — results (`TaskFlow`, paired run `n = 1`)

**Status: one paired run executed; no demonstrated productivity or acceptance win for either arm.**
This is a single pilot pair (`n = 1` per arm) that did not execute the pre-registered comparison as
designed. It is **not** evidence that Hermes Swarm beats normal delegation, and it is **not** evidence
that it loses to it either: the arm meant to represent "normal delegation" never delegated.

- **Protocol (pre-registered):** [`PRODUCTIVITY-EXPERIMENT.md`](PRODUCTIVITY-EXPERIMENT.md)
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

## 1. Unblinding

The judge saw only two stripped packages labelled `X` and `Y`. The mapping was sealed until both
score sheets were locked and is now opened:

| Label | Arm | Description |
|---|---|---|
| **X** | **Arm B — Hermes Swarm** | `/swarm` launch, `@coordinator` + seats, board, verifier gate |
| **Y** | **Arm A — normal** | plain task statement; `delegate_task` was available and was never used |

`n_judges = 1`; no inter-rater agreement exists to report.

---

## 2. Deviations from the pre-registered protocol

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

## 3. Measured results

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

## 4. Pre-registered acceptance (primary outcome)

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

### 4.1 Post-hoc corrected probe (exploratory — not pre-registered)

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

## 5. Blind judge scores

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

## 6. Hypothesis-by-hypothesis outcome

| Hypothesis | Pre-registered prediction | What the run showed | Verdict |
|---|---|---|---|
| **H1 (acceptance, primary)** | B > A on hidden-suite acceptance | Both `accepted = false`; 15/74 vs 16/74 due to a suite/auth defect | **Not tested; invalid instrument.** Corrected probe near-identical (77 vs 76) |
| **H2 (time)** | B no slower than A, or slower only for verification | A 599.6 s, B 982.5 s (1.64×); B took 180 turns vs 19. Verification structure was a large part of B's work, but a single pair cannot attribute the surplus | **Direction against B**, descriptive only |
| **H3 (quality)** | B higher on verification/tests/spec, not on conciseness | B higher overall (4.50 vs 3.80), equal on spec, worse on conciseness | **Weak direction for B**, `n = 1` |
| **H4 (cost)** | B spends more tokens/turns | B 6.26× in+out tokens, 10.43× cache reads, 9.47× turns, 7.64× tool calls; cost not available | **Supported** (descriptive) |
| **H0 (no material difference)** | — | Pre-registered acceptance: no separation. Corrected probe: no separation. Rubric: +0.70 B. Time/cost: materially B | **Not rejected** on the primary outcome |

---

## 7. Interpretation — what this run does and does not show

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

## 8. Findings for the next run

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

## 9. Sanitisation, evidence and teardown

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
- **Reproducibility.** Protocol: [`PRODUCTIVITY-EXPERIMENT.md`](PRODUCTIVITY-EXPERIMENT.md). The
  pre-registered suite, seed spec and reference solution live with the lab harness, not in this repo;
  their hashes are `not recorded` in the run summary.

---

## 10. Bottom line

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
