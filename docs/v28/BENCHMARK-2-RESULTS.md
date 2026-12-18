# Benchmark 2 — results (`LedgerLoop`, paired run `n = 1`)

**Status: paired run complete with deviations.** One paired comparison was executed: **Arm A —
normal delegation** (blind label **Y**) and **Arm B — Hermes Swarm** (blind label **X**, clean
rerun attempt 3, `20261218T000000Z`). Both arms were **valid** under the pre-registered validity
rules, both completed with outcome `done`, and both were **accepted at 118/118** on the hidden
acceptance suite. The paired result shows **no acceptance gain** for full Hermes Swarm governance
on this task, at **1.84× the wall-clock** and **3.03× the input+output tokens** (4.42× cache reads),
with a slightly **lower** blind-rubric score than the normal-delegation arm (4.35 vs 4.60).

- **Protocol (pre-registered):** [`BENCHMARK-2-LEDGERLOOP.md`](BENCHMARK-2-LEDGERLOOP.md)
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

## 1. Unblinding

The judge saw only two anonymised copies labelled `X` and `Y`, with run identity, arm, paths,
timestamps, transcripts, cost and orchestration evidence stripped. The mapping was sealed until
both score sheets were locked and is now opened:

| Label | Arm | Description |
|---|---|---|
| **X** | **Arm B — Hermes Swarm** | `/swarm` launch, `@coordinator` + `hive_*` teammates, scope closed, 0 active; **attempt 3** |
| **Y** | **Arm A — normal** | standard Hermes delegation via `delegate_task`; plugin installed but dormant |

`n_judges = 1`; no inter-rater agreement exists to report.

---

## 2. Validity verdicts (pre-registered rules)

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

## 3. Disclosed deviation — hidden-suite defect and post-validation fix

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

## 4. Attempt history (invalid, partial and excluded attempts reported)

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

## 5. Measured results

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

## 6. Raw token table and ratios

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

## 7. Blind judge rubric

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

### 7.1 Judge edge findings (qualitative)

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

## 8. Hypothesis-by-hypothesis outcome

| Hypothesis | Pre-registered prediction | What the run showed | Verdict |
|---|---|---|---|
| **H1 (acceptance, confirmatory)** | B > A on hidden-suite acceptance | Both accepted at **118/118** (mandatory groups pass, 100% ≥ 95%) | **Not supported** — no acceptance gain; tie at ceiling |
| **H2 (time, descriptive)** | B no later than A, or surplus spent on verification/coordination | A 1,507.4 s (25.1 min); B 2,771.8 s (46.2 min), **1.84×** slower; B used 15 sessions / 964 messages | **Direction against B** (descriptive) |
| **H3 (quality, descriptive)** | B higher on spec/correctness/verification; equal or lower on conciseness | Blind rubric A **4.60** vs B **4.35**; A scored higher on code quality (5 vs 4) and docs (5 vs 4); spec/correctness/concurrency/tests/verification tied | **Direction against B** on the weighted rubric (descriptive, `n = 1`) |
| **H4 (cost, descriptive)** | B spends more tokens, turns, tool calls | B **3.30×** input, **2.31×** output, **3.03×** input+output, **4.42×** cache reads, **1.46×** reasoning; **2.5×** sessions, **4.7×** messages, 8 spawns, 165 `hive_*` calls; USD cost unavailable | **Supported** (descriptive) |
| **H0 (no material difference)** | No material difference | Acceptance is tied at 118/118; time and token costs are materially higher for B; rubric slightly higher for A | **Rejected on cost/time; not rejected on acceptance** |

---

## 9. Interpretation — measured vs interpreted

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

## 10. Limitations and caveats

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

## 11. Questions for the consultant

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

## 12. Evidence, sanitisation and reproducibility

- **Report inputs:** the scored run records for both arms, the fixed hidden-suite reports
  (118/118 each), the sealed blind judge sheets (X/Y), and the attempt history above.
- **Sanitisation:** no host paths, usernames, emails, API keys, tokens, provider/model ids or
  model capability values appear in this report; the route is described only as the
  host-configured route.
- **Evidence handling:** raw transcripts, databases, deliverables and judge scratch files were
  lab-only and are not committed. This report records aggregated counts and ratios only; it does
  not claim file hashes, manifest ids or teardown verification beyond what is stated here.
- **Reproduction:** the pre-registered protocol, spec and task prompt are in
  [`BENCHMARK-2-LEDGERLOOP.md`](BENCHMARK-2-LEDGERLOOP.md). The hidden suite and reference
  implementation live with the lab harness, outside this repository.
- **Pre-registration note:** protocol §11 names the results report
  `docs/v28/BENCHMARK-2-LEDGERLOOP-RESULTS.md`; this document is the results report at
  `docs/v28/BENCHMARK-2-RESULTS.md`, and the protocol now links here.

---

## 13. Bottom line

**Paired run complete with deviations; both arms valid and accepted at 118/118; no measured
acceptance gain for Hermes Swarm on this task.** The normal-delegation arm was **1.84× faster**
and used **3.03× fewer input+output tokens** (input 3.30×, output 2.31×, cache read 4.42×,
reasoning 1.46×), with a slightly higher blind-rubric score (4.60 vs 4.35). Full Swarm governance
looks like **over-governance for cost** on this well-specified single-repo medium task; the
recommendation is a lean default (solo / P4-Ring), full Swarm opt-in for high-risk or
long-horizon work, budget/seat caps and cheaper worker routing — with the cost-vs-governance
decision reserved to the consultant. **Do not generalize this result to long-horizon or risky
work, which was not tested.**
