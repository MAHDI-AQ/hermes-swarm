# Report 4 — the v25 completion report, start to end

This report closes the v25 horizon for the consultation bundle. Reports 1–3 describe the system as it
stood at the production-readiness candidate; this one answers the programme question: **what did v25
set out to prove, what was measured, what was found and fixed, what was tagged, what was built after
the tag, and what is still owed.**

It is written against the repository as it exists today, not against memory of the sprint. Every
number below was re-derived from the tree or the GitHub API on 2026-12-13, and every conflict between
a document and the repository is flagged in §12 rather than smoothed over.

Two rules from the project's own runbook govern it (`docs/v25/audit-runbook.md` §7): **a green suite
is not a PASS for a question it does not exercise**, and **a doc claim is not a code fact**.

---

## 0. The one-paragraph answer

v25 started from a `24.0.0` tree that passed 315 tests, had never run a live multi-agent task, had
never survived a real locked-file upgrade, and depended on an uncommitted edit to the Hermes core.
It ended with `v25.0.0` **tagged at `d13d2d5`**, a 101-question/13-domain adversarial audit answered
101/101 with **99 PASS, one accepted P1 exception (OS-02), one non-blocking P2 FAIL (ARCH-08)**, a
five-job CI matrix green at the tag (`48961535052`), 1,112 collected tests (the same total on all
three OSes), and zero required edits to `hermes-agent`. After the tag, two waves were **implemented on
`v25.1-invisible-plumbing` and never tagged** — v25.1 invisible plumbing (`a7df413`) and v25.2
cross-session/lifecycle (`9e26719`) — then rolled forward into `v26.0.0` (`dfa85db`). No `v25.1` and
no `v25.2` tag exists, and none should be cited.

| Row | State | Instrument |
|---|---|---|
| Source complete | **YES** | `v25-production-readiness` tip `d13d2d5`; annotated tag object `28479eb` → that commit |
| Audit complete | **YES, 101/101 answered** | 13 final domain packages under `docs/v25/findings/` |
| Gate | **PASS, exit `0`** | `records=101 passed=99 unresolved=2 blockers=0 accepted_exceptions=1` (reproduced 2026-12-13) |
| Tagged | **YES** | annotated tag `v25.0.0` → commit `d13d2d5` |
| CI at tag | **YES, 5/5 jobs success** | run `48961535052` (verified via GitHub API) |
| GitHub Release / marketplace listing | **NO** | `GET /repos/.../releases` → `0` on 2026-12-13 |
| Installed / live | **PARTIAL** | one WSL2 software scenario; no clean-profile install, no knowledge-task scenario |
| Post-tag waves | **IMPLEMENTED, UNTAGGED** | `a7df413` (v25.1), `9e26719` (v25.2) on `v25.1-invisible-plumbing` |

---

## 1. Pre-v25 baseline: what “done” looked like before the sprint

The v24 horizon shipped untagged. Verified by tag enumeration (`git for-each-ref refs/tags`,
`GET /repos/MAHDI-AQ/hermes-swarm/tags`): the tag list reads `v16.0.0 … v21.0.0`, then `v25.0.0`,
`v26.0.0`. **There is no `v22`, `v23` or `v24` tag** — those releases exist only as `CHANGELOG.md`
headings, so v25 was the first tagged artifact since `v21.0.0` (`381a738`). Anything a consultant
needs to bisect before v25 must use branch history, not tags.

The v24 sprint receipt (`docs/v24-sprint-report.md`) recorded, at code `5fdd854`:

| Row | v24.0.0 value |
|---|---|
| Suite | **315 passed, 2 skipped** (317 collected) |
| Desktop bundle | `v24.0.0`, 22 modules, 23,067 L, `node --check OK` |
| Installed | 119 plugin + 2 desktop + 8 skill files; `doctor` → `24.0.0`, 9 tools, 18 hooks |
| Declared **UNVERIFIED** | live multi-agent behaviour; a real locked-file Windows upgrade |

`docs/v25/plan.md` §1 turned that into a colour ledger of **eight rows — one red, seven amber** — and
made the rule explicit: “Anything that becomes red during the sprint blocks the release; it is not
deferred to 25.1.”

| Baseline item | Colour | Why it was flagged | v25 workstream |
|---|---|---|---|
| Core SDK `defer=never` patch | **RED** | plugin-only invariant depended on an uncommitted core edit | V25.1 |
| `watchdog.py` 1,792 L | AMBER | six concerns in one module | V25.2 |
| `event_hub.py` 1,816 L | AMBER | pub/sub + live stream + sidecar + coalescing | V25.2 |
| `policies.py` 1,446 L | AMBER | profiles + aliases + config + capability | V25.2 |
| Docs dossiers 01–06 | AMBER | v23 line numbers, addenda only | V25.6 |
| Live multi-agent behaviour | AMBER | never exercised on v24 | V25.5 |
| Real locked-file upgrade | AMBER | only simulated | V25.3 |
| macOS/Linux install | AMBER | no real runner yet | V25.3 |

The red row was a real dependency, not a preference: stock `PluginContext.register_tool` has no
`defer` parameter, and `is_deferrable_tool_name()` classifies every plugin toolset as deferrable, so
all nine `hive_*` tools are hidden behind `tool_search`/`tool_describe`/`tool_call`. A plugin cannot
opt itself out through configuration (`docs/v25/plan.md` §2).

---

## 2. The v25 goal, stated as an exit oracle

> A stranger on Windows/macOS/Linux can install `hermes-swarm 25.0.0`, it runs **100% plugin-only**,
> it passes an **independent 101-question audit with zero open P0/P1**, and it ships the evidence an
> open-source marketplace listing needs. — `docs/v25/plan.md` header

Six workstreams, each with its own oracle rather than a promise:

| Stream | Oracle | Outcome |
|---|---|---|
| V25.1 plugin-only core | a fake `PluginContext` with **no** `defer` parameter still registers all 9 tools; prompt instructs one `tool_call` hop; zero `tool_search` calls in a live test | **done** — feature-detected at registration, `_supported_kwargs` trims unsupported kwargs so an older host loses a feature instead of aborting load (`CHANGELOG.md:33`) |
| V25.2 separation of concerns | no Python module >1,100 L; public names and `monkeypatch` propagation preserved; Board API untouched | **done for the three packages** — facades at 24/25/22 L (`watchdog.py`, `event_hub.py`, `policies.py`, measured on the branch today); the tree-wide form of the oracle did **not** hold (§9.3) |
| V25.3 install/platform matrix | `install.py` exit 0/3 as designed on three real runners; no partial tree on exit 3 | **done** — three-OS CI job installs into a throwaway `HERMES_HOME` with `--verify` on every run |
| V25.4 security red team | SEC-01..08 as adversarial tests, not review; a failing test before each fix | **done** — 8/8 PASS in `final-sec.json` |
| V25.5 scenario E2E | one software task *and* one knowledge task on the release candidate | **partial** — one software task (WSL2), no knowledge task (§11.2) |
| V25.6 marketplace packaging | checklist all evidence-backed, docs regenerated, no personal paths | **partial** — 4 rows still UNVERIFIED (§11.3) |

The single sharpest design decision of the sprint is worth naming because everything downstream
depends on it: v25 did **not** monkeypatch `hermes-agent`. Instead it feature-detects `defer=` at
registration and, on a stock host, injects one prompt sentence telling the model to call `hive_*`
through `tool_call` in one hop, never via `tool_search` (`docs/v25/plan.md` §2). A monkeypatch would
be “a core edit in disguise: it breaks on upgrade, violates the marketplace contract, and cannot be
audited as plugin code.”

---

## 3. The audit kit: 101 questions, 13 domains, one refusing gate

`docs/v25/README.md` describes the kit as the mechanism that makes “is it ready?” an evidence
question. It is four artifacts plus two registers.

### 3.1 The bank

`docs/v25/question-bank.yaml` — **101 questions across 13 domains**, parsed directly from the file:

| Domain | Q | P0 | P1 | P2 | Owner lens |
|---|---:|---:|---:|---:|---|
| ARCH | 8 | 4 | 3 | 1 | architect |
| INS | 8 | 4 | 3 | 1 | install-matrix |
| COLD | 8 | 6 | 2 | 0 | lifecycle |
| LIFE | 8 | 7 | 1 | 0 | lifecycle |
| SCALE | 8 | 3 | 4 | 1 | concurrency |
| DATA | 8 | 7 | 1 | 0 | storage-recovery |
| SEC | 8 | 6 | 2 | 0 | security |
| GIT | 8 | 4 | 3 | 1 | worktree-git |
| API | 8 | 3 | 5 | 0 | board-api |
| UI | 7 | 1 | 4 | 2 | desktop-ui |
| OS | 8 | 1 | 6 | 1 | cross-platform |
| MKT | 7 | 3 | 3 | 1 | marketplace |
| OPS | 7 | 2 | 4 | 1 | operations |
| **Total** | **101** | **51** | **41** | **9** | 12 lenses + verifier |

The distribution is itself a claim: **51 of 101 questions are P0**, i.e. the bank is deliberately
skewed toward “what breaks a stranger's repository”, not toward feature coverage.

A question is admissible only if it names a scenario, a failure mode, and an observable oracle, in
one of six shapes (`docs/v25/audit-runbook.md` §1): invariant, boundary, failure injection,
interleaving, state machine, stranger test. The runbook bans “is X good?” questions, compound
questions that can be half-true, and questions that cannot fail in this repository:

> `UNVERIFIED` is honest; a guessed PASS is corruption. A question that cannot fail in this
> repository is deleted, not answered “PASS”.

### 3.2 The findings contract

`docs/v25/finding.schema.json` (JSON Schema 2020-12) is the machine half. Per file: `audit_id`
(`^v25-\d{4}-\d{2}-\d{2}$`), `auditor` (closed enum of 13 roles incl. `verifier`), `commit`
(`^[0-9a-f]{7,40}$`), `domain`, `findings[]`. Per finding: `question_id`, `verdict` ∈
{PASS, FAIL, UNVERIFIED, BLOCKED}, `severity` ∈ P0–P3, `title`, `evidence`, and — **only when
`verdict` is `FAIL`** — a conditional `allOf` that requires `impact`, `fix`, `test`, and
`evidence.repro`. A finding without a reproduction cannot be expressed in the schema; it is a
hypothesis.

### 3.3 The scorer

`scripts/audit_score.py` (586 L) is a gate, not a reporter:

| Behaviour | Where | Why it matters |
|---|---|---|
| Exit `0` pass, `1` unresolved P0/P1 or coverage gap, `2` measured nothing / unreadable input | `scripts/audit_score.py:527+` | an empty or broken run cannot look green |
| Effective severity = `max(bank, recorded)` | `scripts/audit_score.py:259` (`_effective_severity`) | an auditor cannot downgrade a bank-P0 by recording P2 |
| Verification artifacts skipped by filename heuristic | `scripts/audit_score.py:96` | scoring `docs/v25/findings/` wholesale scores superseded packages — it returns `records=213 passed=53 unresolved=53 blockers=46`, exit `1`, by design |
| P0 exception = configuration error, exit `2` | `scripts/audit_score.py:491+` | “P0 is never excepted” is enforced, not asserted |
| Expiry enforced per row | `docs/v25/exceptions.yaml` policy block | an expired exception stops applying the next day |
| Selftest proves the gate can fail | `--selftest` | `good=0 bad=1 empty=2 accepted=0 expired=1 p0_exception=1 p0_row=1 -> PASS` |

Re-run on 2026-12-13 in this repository: selftest `PASS`; gate `RESULT: PASS (1 accepted P1
exception)`, exit `0`, per-domain `ARCH 7/8`, `OS 7/8`, all other domains full.

---

## 4. The adversarial method: how the audit was run

The method is the part a consultant should copy or attack; the 101 verdicts are only its output.

| Step | Rule | Evidence (runbook section) |
|---|---|---|
| 0. Freeze | record the full SHA in every package; `git status --porcelain -uall` must be empty; source and installed rows are different rows | `docs/v25/audit-runbook.md` §0 |
| 1. Disjoint lenses | 12 read-only domain auditors (one pack each) + a `verifier` lens that cannot be the finder; no auditor edits code | runbook §2 roster |
| 2. Read-only mandate | “You may read and run non-destructive commands/tests. You must NOT edit, create, or delete any file, and must NOT commit, install, or restart Hermes” | runbook §3 prompt template |
| 3. Evidence contract | PASS names the command/test/payload **and** its observed output; FAIL gives a minimal reproduction; a code citation alone is not a runtime PASS | runbook §3 |
| 4. Anti-self-judge | every P0/P1 FAIL is re-checked by a **different** subagent that receives the finding, not the finder's reasoning, re-runs the repro on the same SHA, and records `confirmed_by` | runbook §4 |
| 5. Fix waves | severity then blast radius; dedupe by root cause; failing test first (RED), fix, prove GREEN, re-run the auditor's exact probe; disjoint file scopes per wave | runbook §5 |
| 6. Six independent reviews | UX, orchestration/governance, scale, reliability, security, git/architecture — **7 P0 / 32 P1 / 35 P2 findings, 6 unique P0s** | `docs/v25/audit-ledger.md` change log, 2026-12-11 `09c9c27`; `docs/v25/reviews/` |
| 7. Re-audit | a fix is not done until the probe flips FAIL→PASS; a rejected finding stays in the ledger with its rejection evidence | runbook §4, §5 step 7 |

The audit ran in five observable stages, and the ledger records the arc honestly rather than only
the endpoint:

| Stage | SHA | Answered | Result |
|---|---|---|---|
| First four auditors | `3d3f436` | 32/101 | 18 PASS, 14 FAIL, **9 P0/P1 blockers** |
| Wave 1 fixes | `5e931e8` | 32/101 | all 9 blockers fixed with regressions; 3-OS CI green (`48718007883`) |
| COLD + SCALE/DATA/GIT/API | `5e78998` | 72/101 | SCALE 7/8, DATA 6/8, GIT 4/8, API 3/8; GIT-02/GIT-07/DATA-07 P0s open |
| UI/OS/MKT/OPS | `3857258` | **101/101** | 10 PASS / 18 FAIL / 1 UNVERIFIED; unresolved P0/P1 = **16** |
| Close-out | `66c2e70` … `d13d2d5` | 101/101 | 99 PASS, 1 P2 FAIL, 1 accepted P1 exception, **0 blockers** |

The intermediate numbers matter: an audit that arrives at 99 PASS without ever having 16 open P0/P1
is a rubber stamp. This one went 9 → 16 → 0 against named SHAs and left every superseded package in
`docs/v25/findings/` and `docs/v25/audit-history/` (16 archived intermediates) where it can be read.

---

## 5. The release gate: exact command, exact output, exact meaning

`docs/v25/release-gate.md` is the authoritative command: the scorer over **13** named final packages
(not the directory), the bank, and the signed-exception register.

```
records=101 passed=99 unresolved=2 blockers=0 accepted_exceptions=1
questions=101 coverage_enforced=True
verdicts: FAIL=1, PASS=99, UNVERIFIED=1
ACCEPTED EXCEPTIONS (1, signed P1, non-blocking)
  [P1] OS-02 UNVERIFIED: APFS case-collision and TCC probes remain unmeasured; …
RESULT: PASS (1 accepted P1 exception)          → exit 0
```

`unresolved=2` is the honest count, and the gate is green only because both rows are non-blocking:

| Row | Effective severity | Finding | Gate effect |
|---|---|---|---|
| OS-02 | **P1**, `UNVERIFIED` | macOS TCC-protected paths; APFS measured in CI, TCC unmeasurable on a hosted runner | accepted P1 exception, owner `repository owner`, expires **2027-03-12** |
| ARCH-08 | **P2**, `FAIL` | dead helpers and a no-op compatibility stub, zero call sites | non-blocking by severity; the gate blocks on P0/P1 only |

What the exception does **not** buy, quoted from `docs/v25/release-gate.md` §“What the exception does
and does not buy”: it buys time, not a measurement. It never rewrites the verdict — `verdicts:` still
reports `UNVERIFIED=1`, the ledger still shows the row unresolved, and the APFS half is *not* covered
by it. It cannot hide an unanswered question, because coverage is enforced independently.

---

## 6. What the audit found, and what was fixed

Across 68 JSON artifacts (52 in `docs/v25/findings/`, 16 in `docs/v25/audit-history/`), **48 of the
101 questions carried a `FAIL` verdict at least once on the branch** — 17 at recorded P0, 23 at
P1, 8 at P2. That is not the same as “48 open defects”: most were closed within a wave and re-probed
by a second auditor.

The fix register in `docs/v25/audit-ledger.md` has **45 question rows — 12 P0, 23 P1, 10 P2** — plus
**13 review-lens rows — 7 P0, 4 P1, 2 P2**. The review P0s dedupe to 6 unique root causes
(`-c`-alias escape is a child of the `git -C` escape).

### 6.1 The twelve P0 question rows

| ID | Defect (one line) | Fixed in | Re-audit evidence |
|---|---|---|---|
| ARCH-01 | `commands.py` lacks the `__package__` guard; flat import raises ImportError | `5e931e8` | `reverify-architect.json` PASS |
| ARCH-02 | single `live_state.json` whole-file-replaced; two processes erase each other's live turns | `5e931e8` | `reverify-architect.json` PASS |
| ARCH-07 | `register()` passes ungoverned kwargs; an older host aborts plugin load | `5e931e8` | `reverify-architect.json` PASS |
| SEC-01 | caller-asserted viewer authorizes `/say` and `/approvals/resolve` | `5e931e8` | `reverify-security.json` PASS |
| SEC-02 | loopback-exempt `curl` self-approves Tier-3 | `5e931e8` | `reverify-security.json` PASS |
| SEC-03 | board/artifact/review content reaches agents unlabeled (injection as data) | `5e931e8` | `reverify-security.json` PASS |
| LIFE-07 | child pods skip verification; one PASS verifies every writer step | `5e931e8` | `reverify-lifecycle.json` PASS |
| COLD-03 | `/swarm off` leaves the armed prompt live; the next turn silently re-arms | `5e78998` | `reverify-cold.json` PASS |
| COLD-05 | Docker/Kubernetes “swarm mode” phrases arm Vision-Only Primary and block writes, incl. from history | `5e78998` | `reverify-cold.json` PASS |
| DATA-07 | audit-chain truncation and truncate-then-append verify green; no persisted chain head | `6614c3a` | `reverify-data.json` **PASS_WITH_RESIDUALS** |
| GIT-02 | worktree-isolated coder can commit/check out into `project_root` via `git -C <root>`, bypassing the merge queue | `a73f05a` | `final-git5.json` @ `5686206` — 8/8 GIT; variable, command-substitution, grouping, stdin and opaque-shell forms block |
| GIT-07 | verified close returns `ok:true` while zero verified work landed; merge result discarded | `6614c3a` | `reverify-git.json` PASS |

### 6.2 The review P0s (governance and escape)

| ID | Defect | Fixed in | Re-audit |
|---|---|---|---|
| REV-GOV-VERIFY | verifier self-PASS / coordinator step-skip / one PASS for many steps | `35620dd` | PASS `reverify3-core.json` GOV-01/GOV-03 |
| REV-TIER3 | Tier-3 self-approval via `hive_scope(approval_resolve)` | `35620dd` | PASS (governance/auth code unchanged since) |
| REV-UX | no five-minute first-run path | `35620dd` | PASS UX-01/02/03 |
| REV-GIT / REV-GIT-ALIAS | `git -C`/env/shell worktree escape; `-c` alias with a non-literal body; script dispatch bypass | `a73f05a` | PASS `reverify4-git-os.json` — eval/subshell bodies block, script dispatch allowed but arms the latch |
| REV-CLOSE | close reports verified with zero landed work | `6614c3a` | PASS |
| REV-AUDIT | audit-chain truncation verifies green | `6614c3a` | PASS_WITH_RESIDUALS |

### 6.3 Representative P1 rows (23 in the register)

| ID | Defect | Fixed in |
|---|---|---|
| COLD-08 | rotated compaction loses the Primary's scope binding; gates open while `hive_*` says no scope | `5e78998` |
| COLD-03-R1 | `/swarm <goal>` after `/swarm off` reuses the suspended scope | `35620dd` |
| SCALE-04 / SCALE-04-WAL | wall-clock leases; a clock step mass-expires claims or suppresses WAL checkpoints | `6614c3a` / `35620dd` |
| GIT-04 | lane commits bypass hooks (`--no-verify`); worktrees get uninitialised submodules | `6614c3a` |
| API-03 / API-08 | WS admits `Origin: null`; `/replay` applies one seq to two different sequences | `6614c3a` |
| UI-03 / UI-07 | transport fallback invisible; no host/plugin or API-version negotiation | `a73f05a` / `6217c3c` |
| OS-02..OS-07 | macOS case-folding/TCC; read-only home traceback; UTF-8 BOM drops plugins; unregistered lane processes; cmd/PowerShell verbs unclassified | `a73f05a`, `6217c3c`, exception |
| MKT-04/05/06 | no CI on the candidate; contradictory docs; documented setup cannot collect the suite | `6217c3c`, `f3ce174` |
| OPS-01/04/06/07 | raw `ModuleNotFoundError`; no rollback drill; watchdog health never surfaced; uninstall with no live-process check | `a73f05a`, `6217c3c` |

Three of these are worth reading as *classes* rather than tickets, because they are the patterns a
reviewer should look for in any successor:

1. **Silent success.** GIT-07 and REV-CLOSE both reported `ok:true` for a close with nothing landed;
   DATA-07 reported a truncated audit chain as verified. The fix pattern was always the same — a
   persisted artifact that the wrong answer cannot produce (landed-SHA check, chain head + count).
2. **Trusting the caller.** SEC-01/SEC-02/API-03/REV-TIER3 all trusted a viewer, an origin, or an
   approval claim the caller asserted. The fix pattern was host attestation plus peer-keyed rate
   buckets, never a second self-report.
3. **Denylist containment.** GIT-02, GIT-04 and OS-07 are all “the guard knew some spellings”. The
   honest claim after the fix is *the enumerated forms are blocked, and the latch is the second
   layer* — not “shell escape is impossible” (§11.4).

---

## 7. The v25.0.0 release

### 7.1 The artifact

| Field | Value |
|---|---|
| Tag | annotated `v25.0.0`, tag object `28479eb`, message “hermes-swarm v25.0.0 — plugin-only multi-agent orchestration, Windows/Linux/macOS with a signed TCC exception” |
| Commit | `d13d2d5` (`d13d2d50b4d99a5440451e220c12cfe44d7b11e3`), “release(v25): bump lockstep to 25.0.0”, 2026-12-12 |
| Branch | `v25-production-readiness` |
| Version lockstep | `25.0.0` in `plugin.yaml`, `packages/desktop/.hermes-package.json`, both skill frontmatters, generated `plugin.js`, and the Python manifest fallbacks (`CHANGELOG.md:27-31`) |
| GitHub Release | **none** — `GET /repos/MAHDI-AQ/hermes-swarm/releases` returned `[]` on 2026-12-13 |
| Marketplace listing | **none** — `docs/MARKETPLACE-CHECKLIST.md` rows 3, 29, 30, 33 remain UNVERIFIED |

`docs/v25/README.md:6-9` states the position plainly: “the tag is the artifact.” Install is
`git checkout v25.0.0`.

### 7.2 CI at the tag — verified, not quoted

Run **`48961535052`**, `head_sha = d13d2d5`, `run_number 71`, `conclusion: success`, five jobs, all
`success`, each on `python 3.11` (`GET /actions/runs/48961535052/jobs`, 2026-12-13):

| Job | Recorded pytest totals (`docs/v25/audit-ledger.md`) |
|---|---|
| `windows-latest · python 3.11` | **1093 passed, 19 skipped** |
| `macos-latest · python 3.11` | **1088 passed, 24 skipped** |
| `ubuntu-latest · python 3.11` | **1087 passed, 25 skipped** |
| `host doctor · ubuntu-latest` | install into throwaway `HERMES_HOME` + `hermes plugins doctor` + negative manifest fixture |
| `docs consistency · ubuntu-latest` | version lockstep, count location, relative links |

The job conclusions are objectively verified; the per-job pytest totals are **doc-sourced**, because
CI logs and artifacts expire (30 days, `ci.yml`) and the API job payload does not carry test counts.
That asymmetry is stated here rather than hidden — see §12, gap G2.

### 7.3 Receipt ladder at the tag

| Row | State | Evidence |
|---|---|---|
| Source complete | YES | tag at `d13d2d5` |
| Gate | YES | exit `0`, `blockers=0`, 1 accepted exception |
| Built | YES | `build.mjs` → `v25.0.0`, 23 modules, 23,748 L, `node --check OK` (`CHANGELOG.md:44`) |
| Desktop contract | YES | `surface.test.mjs` → 121 checks; headless Chromium 123 checks (report 3 §16) |
| Install matrix | YES | three OS jobs, fresh + `--verify` on every run |
| Installed / live | **PARTIAL** | one WSL2 software scenario (`docs/v25/live-lab-report.md`); no clean-profile install, no knowledge scenario |
| Published | **NO** | no Release, no listing |

---

## 8. After the tag: v25.1 and v25.2 — implemented, never tagged

This section exists because the naming invites a false claim. **There is no `v25.1` tag and no
`v25.2` tag.** Tag enumeration returns `v25.0.0` then `v26.0.0`; `docs/ROADMAP.md:9-10` says so
explicitly (“**not tagged**”; “`v25.0.0` remains the only tag”), and the planned
`v25.2-dual-store` / `v26-autonomic-lifecycle` branches were never cut — both waves landed on
`v25.1-invisible-plumbing`.

| Wave | Commit | Date | CI run | Windows | macOS | Linux | Local |
|---|---|---|---|---|---|---|---|
| v25.1 invisible plumbing | `a7df413` | 2026-12-12 17:21 | `48985019000` (5/5 success) | 1149/19 | 1144/24 | 1143/25 | 1151/17 |
| v25.2 cross-session / lifecycle | `9e26719` | 2026-12-12 19:55 | `49000572842` (5/5 success) | 1221/19 | 1216/24 | 1215/25 | 1223/17 |
| v26.0 autonomic (rolls both up) | `6172e02` → tag `dfa85db` | 2026-12-13 | `49063519352` (5/5 success) | 1330/21 | 1325/26 | 1324/27 | — |

Job conclusions for all three runs verified via the GitHub API; counts are doc-sourced
(`docs/ROADMAP.md:33-41`, `docs/v26/AUTONOMIC-SWARM-PLAN.md` wave headers).

### 8.1 v25.1 — invisible plumbing (`a7df413`)

Its goal was to remove the four ways a live worker burned turns: worktree path confusion, a missing
test command, a read-only report path, and a human editing the same repo. All four correspond
one-to-one with defects the WSL2 lab found (§11.2), which is why this wave reads as a fix list rather
than a feature list.

| Mechanism | Files | What changed |
|---|---|---|
| Chroot-style path virtualization | `_guard/virtual_paths.py` (new), `_hooks/pre_tool.py`, `_runner/work_packet.py` | absolute `project_root` paths in `read_file`/`write_file`/`patch`/`glob`/`grep` are rewritten to `worktree_path/rel` **after** symlink, reparse-point, ADS and `allowed_paths` checks; reads are mapped too, so a worker cannot report a stale pre-edit file; `SWARM_WORKSPACE_ROOT` exported; work packets rewrite literal prefixes to `./src/…` |
| Verifier scratch→artifact routing | `_hooks/pre_tool.py` | a read-only judge writing a QA report under `project_root` is redirected to `<lane_scratch>/` and registered as a room-scoped CAS artifact instead of failing with a role error |
| Implicit human claims | `_guard/root_latch.py`, `_hooks/post_tool.py`, `_runner/worktrees_handback.py` | blind directory-diff latching replaced by causal attribution on `(path, inode, mtime_ns, size, sha256)`; externally edited files become `human:external` claims shown as “Edited by you”; `project_root_escape` fires only on causal mutation of `HEAD` or overwrite of git-tracked/claimed files; merge proceeds non-destructively around human dirty paths and escalates only on true overlap |
| Event-driven claim wait | `_bus/claims.py`, `_tools/tasks.py`, `_runner/wake_steer.py` | `claim_waiters` row, worker parked at `state='waiting'` at zero token cost, subscribe to `claim.released`, auto-acquire + wake on release; no idle polling; a waiter that outlives the lease expires with a typed reason |
| Auto-oracles + in-submit verification | `_oracles/preflight.py`, `_oracles/builtins.py` (new), `_tools/submit.py` | 200 ms toolchain preflight persisted to `scopes.oracle_manifest_json` and rendered into the work packet; zero-dependency validators by extension (`.html` parse + `node --check` + asset check, `.py` compile, `.json`/`.yaml`/`.toml` parse, `.md` links/headings); `hive_submit(done)` runs `evidence_cmd` or the builtin oracle in one turn and returns a typed `verification_failed` with `stderr_tail` instead of bouncing |

### 8.2 v25.2 — cross-session and lifecycle (`9e26719`)

| Mechanism | Files | What changed |
|---|---|---|
| Cross-session archive | `_bus/lineage.py`, `_bus/archive.py`, `dashboard/routes_read.py`, desktop | `LINEAGE_SCHEMA_VERSION = 2` adds `swarm_catalog` and `workspace_locks`; `hive_scope(history/inspect_archive)` is Primary-only and never exposed to leaf workers (injection isolation); `GET /swarms`, `/swarm history`, a Past Swarms drawer, pin/unpin, and `POST /fork` |
| Same-repo collision guard | `_bus/scopes.py`, `workspace_locks` | a second live session on the same `project_root_realpath` gets a typed choice (`attach` / `queue` / `isolated_branch`) instead of silent double mutation |
| Close capsule + retention | `_bus/scopes.py`, `_watchdog/retention.py`, `SCHEMA_VERSION = 9` | per-member token/cost snapshots and `close_capsule_json` so `/telemetry` and `/transcript` survive host pruning; tier 1 (24 h) prunes scratch and merged worktrees but keeps branch refs; tier 2 (`retention_days`, 14 d) never deletes a swarm DB while the owner session (or lineage tip) still exists |
| Privacy tombstone | `_watchdog/retention.py` | if the host deleted the owner session *and* every lineage tip and `pinned = 0`, the partition DB, CAS blobs and catalog row are purged |
| Host resilience | `_runner/hermes_bridge.py`, `_policies/capability.py`, `_hooks/pre_tool.py`, `_runner/shadow_git.py` (new), `_watchdog/service.py` | host-schema canary; unknown/`mcp__*` tools default to mutating/Tier-3 unless `readOnlyHint` or a strict read-only verb; provider 401/402/quota/`ConnectionRefused` park lanes as `paused_provider` without incrementing `attempt`; shadow git for non-git folders; workspace-missing and mid-run branch drift handled; sleep gap > 60 s shifts stall deadlines; `.env`/`sk-`/`ghp_`/`AKIA`/PEM scanning before persistence |

### 8.3 Roll-up into v26.0.0

Both waves are ancestors of `v26.0.0` (tag object `c1901c1` → commit `dfa85db`, 2026-12-13). The
v26 tree carries `version: "26.0.0"` in `packages/plugin/plugin.yaml:2`, adds elastic auto-sizing,
failure reshaping, reversibility and the SwarmBench suite, and reports **15/15** SwarmBench green
(ten scenarios + five suite checks) at `6172e02`.

The measurement that matters for v25's purposes: **SwarmBench rows 1–3 and 9 are the Wave 1 exit
targets, rows 4–7 the Wave 2 targets**, and all are green (`docs/SWARMBENCH.md` “What runs”). In
other words the post-tag waves did not merely compile — they were exercised end to end against a
deterministic local mock model, with no network, API key or real subagent.

What SwarmBench does **not** prove: that a real model, a real user repository and a real Desktop
mount behave the same way. See §12, gap G6.

---

## 9. Architecture and invariants: what held, what did not

### 9.1 Held

Measured on the code as tagged at `v26.0.0` (`dfa85db`). The branch has since advanced one docs-only
commit (`35d678f`, v27 discovery packaging), which touches no code; code figures below are pinned to
`dfa85db`.

| Invariant | Verification |
|---|---|
| 100% plugin-only, zero `hermes-agent` edits | no path in the tree writes outside `packages/plugin`, `packages/desktop`, `scripts`, `docs`; `register_tool` feature-detects `defer=` instead of requiring it |
| Exactly **nine** public tools | `packages/plugin/plugin.yaml:8-17` → `hive_scope, hive_spawn, hive_post, hive_inbox, hive_submit, hive_memory, hive_artifact, hive_task, hive_review` |
| **18** hooks, unchanged surface | `provides_hooks` at the tag and at the branch head both list 18 |
| Board API stays `"v": 3` | `packages/plugin/_board/room_auth.py:38` `API_VERSION = 3`; changes additive only |
| Additive persistence | `SCHEMA_VERSION = 9` (`packages/plugin/store_schema.py:14`), `LINEAGE_SCHEMA_VERSION = 2` (`:19`); migrations in place |
| Facade splits preserved names | `watchdog.py` **24 L**, `event_hub.py` **25 L**, `policies.py` **22 L**; behind them `_watchdog/` (7 files), `_hub/` (5 files), `_policies/` (6 files incl. a `facade.py`) |
| No idle polling | `/events` + `/ws` wake on `EVENT_HUB` + `PRAGMA data_version`; claim waits are event-driven |
| Messages append-only | no update path for `messages`; retention prunes closed partitions only |

### 9.2 Held with a caveat

The three V25.2 splits are real, but the “max 974 L” figure in `docs/v25/plan.md:46` is a statement
about the **split packages**, not about the tree. Read it as scoped or it is false.

### 9.3 Did not hold: the 1,100-line rule

`docs/ROADMAP.md` “Standing constraints” says **“No module over 1,100 lines”**, and `docs/v25/plan.md`
§3 states it as a V25.2 acceptance criterion. Neither the tagged tree nor the branch meets it.
Measured by counting lines of every non-test `.py` under `packages/plugin` at each ref:

| Ref | Modules >1,100 L | Top modules |
|---|---:|---|
| `v25.0.0` | **16** | `_hooks/pre_tool.py` **3,309**, `_bus/capacity.py` **2,814**, `_guard/shell_lex.py` **2,327**, `_runner/proc_tree.py` **1,796**, `_bus/claims.py` **1,356** |
| `v26.0.0` (`dfa85db`) | **24** | `_hooks/pre_tool.py` **4,132**, `_tools/scope_lifecycle.py` **3,316**, `_bus/capacity.py` **2,814**, `_guard/shell_lex.py` **2,327**, `_tools/scope.py` **2,200** |

So the project met its *stated* V25.2 oracle (the three flagged files became facades) and did not meet
its *standing* one; the rule is not enforced by any check in `scripts/` or `.github/workflows/ci.yml`,
and the post-tag waves added eight more modules above the line. `pre_tool.py` — the single file that
owns path virtualization, clamps, claims, human attribution and the shell guard — grew 3,309 → 4,132 L
across those waves. That is the largest unexamined risk surface in the tree, because it is the file
where a missed branch is a containment failure rather than a cosmetic one. Flagged, not judged: the
policy question is whether the rule should exist, be enforced, or be retracted.

---

## 10. Verification counts, with the SHA attached

Every number belongs to a SHA. The suite grew **317 collected at v24 (`5fdd854`) → 1,112 at the tag
(`d13d2d5`) → 1,351 on the v26 tree (`6172e02`)**; the intermediate counts below belong to their own
SHAs and must not be quoted for another.

| Run | SHA | Jobs | Windows | macOS | Linux | Note |
|---|---|---|---|---|---|---|
| `48718007883` | `5e931e8` | 3-OS | 433/3 | — | 426/10 | first green after 9 blockers |
| `48803865663` | `6217c3c` | 5 | — | — | — | OS-05 process-tree evidence |
| `48878797674` | `a51475f` | 5 | 949/8 | 941/16 | 941/16 | superseded; macOS and Linux recorded jointly |
| `48882721600` | `25d931e` | 5 | — | — | — | green; per-OS totals not recorded in docs |
| `48940243523` | `66c2e70` | 5 | 1055/13 | 1050/18 | 1049/19 | local Windows 1057/11 (1068 collected) |
| **`48961535052`** | **`d13d2d5`** | **5/5** | **1093/19** | **1088/24** | **1087/25** | **the tag** |
| `48985019000` | `a7df413` | 5/5 | 1149/19 | 1144/24 | 1143/25 | v25.1, local 1151/17 |
| `49000572842` | `9e26719` | 5/5 | 1221/19 | 1216/24 | 1215/25 | v25.2, local 1223/17 |
| `49063519352` | `6172e02` | 5/5 | 1330/21 | 1325/26 | 1324/27 | v26.0, SwarmBench 15/15 |
| `48946794085` | `acf90f3` | — | — | — | — | **`failure` by design** — the TCC probe that measured six candidates `readable` and refused to claim a TCC oracle (§11.1) |

The platform split is a **skip** split, not a collection or failure split: in every run above the
three OSes collect the *same* total (1,068 at `66c2e70`, 1,112 at the tag, 1,168 at v25.1, 1,240 at
v25.2, 1,351 at v26.0), and Windows simply runs five to six fixtures that macOS and Linux skip
(Windows-only installer, file-lock and `MSYS` path cases). macOS carries one more skip than Linux
because the darwin-only probes skip when the environment cannot answer (§11.1). Every job's conclusion
is `success`; no job above reports a failure.

---

## 11. The accepted exception and the known limits

### 11.1 OS-02 — the one accepted exception

| Field | Value |
|---|---|
| Question | OS-02 (P1): macOS case-insensitive APFS and TCC-protected paths |
| Verdict | **`UNVERIFIED`** (`final-os7.json` @ `a569ae3`) — the exception does not change it |
| Measured | APFS case-collision folding on the real case-insensitive boot volume, in CI (`test_v25_claim_case_folding.py::test_real_macos_volume_is_probed`) |
| Not measured | a genuine TCC refusal (`stat` OK, read `EPERM`) and the typed envelope it produces |
| Why not | the hosted macOS image pre-grants Full Disk Access to the shell and runner chain, so no protected path refuses the job; run `48946794085` measured **all six candidates `readable`**, including the system `TCC.db` |
| Controls | APFS CI probe + typed fail-closed TCC tests pinned on every OS + a manual non-FDA Mac checklist + a support matrix that labels TCC best-effort |
| Owner / expiry | `repository owner` / **2027-03-12** |

The exception's own document is unusually honest about what would falsify it:
`docs/v25/os02-tcc-exception.md` lists the rejected levers (`tccutil reset`, editing `TCC.db`,
`codesign` entitlements, `sandbox-exec`, MDM PPPC, `sudo -u`) and states that a mock
`PermissionError`, a `chmod 000` directory or a green suite is **not** TCC evidence. Closing evidence
is both *no SKIPPED line for the six darwin tests* and a warnings summary reading
`EPERM denial present (TCC/SIP-class, not explained by mode bits)`; a run showing only POSIX-mode
`EACCES` denials is a partial close and must be reported as one.

After 2027-03-12 the row is scored P1 and becomes a blocker again with no other change required. A
consultant should treat that date as a real gate, not a formality: nothing in the repository
schedules it.

### 11.2 Live-lab defects (open by declaration)

`docs/v25/live-lab-report.md` — one WSL2 run, isolated `HERMES_HOME`, Hermes `1.0.1`, plugin from the
branch. It proved the merge path end to end (18,229-byte self-contained `index.html`, headless
Chromium loop advanced 151 → 415 ticks, QA 18/19) and it produced nine defects:

| # | Sev | Defect | Where it landed |
|---|---|---|---|
| 1 | P1 | worktree-isolated coder is told the project-root path and retries against the guard | path virtualization, v25.1 |
| 2 | P1 | `hive_submit(done)` refuses until a verification run exists; a static page has no default check | in-submit builtin oracles, v25.1 |
| 3 | P1 | escape latch fires on any unclaimed root change (a screenshot, a helper script) with no recovery command | causal attribution + implicit human claims, v25.1 |
| 4 | P1 | a lane-started browser survives `/swarm stop` | process-tree registration (OS-05), v25.0.0 |
| 5–9 | P2 | tick-sensitive tap assertion; verifier write location; browser tooling fragility; task inflation for a one-file goal; one internal escalation error | partially: scratch→artifact routing, v25.1 |

Rows 5–9 are **not** closed by a tagged fix; treat them as open usability debt.

### 11.3 Marketplace posture

`docs/MARKETPLACE-CHECKLIST.md` leaves **4 of 36 rows UNVERIFIED**:

| # | Row | Why it stays open |
|---|---|---|
| 3 | Clean-profile cold install | no fresh user profile or clean VM was used |
| 29 | Dependency / supply-chain policy | the plan's “zero runtime dependencies” does not hold as written — `PyYAML` is required by the installer and custom packs; FastAPI/Starlette/Uvicorn are host-provided |
| 30 | Architecture dossiers regenerated for v25 | `docs/architecture/01`–`06` remain v23 behavioural dossiers with v24 addenda; `file:line` pointers were not regenerated |
| 33 | Marketplace listing | no GitHub Release, listing or store metadata exists |

### 11.4 Residuals, ranked by what they could hide

| Residual | Severity | State |
|---|---|---|
| Wrapper-class containment is enumerated, not proved complete | P1-class risk | GIT-02 and OS-07 PASS for the enumerated spellings; an unenumerated wrapper is untested, not proven safe. A code-only `powershell -EncodedCommand` payload is still allowed (P2 residual) |
| `OS-03` hook fail-open | P2 | typed install/read-only/ACL errors landed; the hook still fails open on an unexpected error |
| `OS-05` process attribution | P3 | tree kill works; attribution of a zombie to a lane is heuristic |
| `DATA-07` audit-chain verification window | P2-class | anchor + receipt landed; a truncation inside the window is still detected only by the receipt |
| `SCALE-04` lease/stall clock edges | P3 | monotonic projection landed; edge residual remains |
| Review residuals R1–R5 | P3 | stuck-closing recovery has no boot/watchdog caller; a forced close over a failed writer names no step; README/ledger SHA prose; HEAD/OPTIONS answer 405; `children_max` has two input sources |
| `ARCH-08` | P2 | dead helpers / no-op stub — the one row recorded FAIL at the tag |
| Pre-v24 tags lack `--verify` / pre-seeded config | P2 | documented in `ROLLBACK.md`; the rollback drill uses local trees |
| Local lockstep-bump test cluster | unknown | `CHANGELOG.md:44` records `1088 passed, 7 failed, 13 skipped` **locally** at the release tree, with the same cluster failing on the pre-bump tree in that environment and every test passing individually. Not root-caused; not seen in CI |

---

## 12. Where the documents disagree with the repository

This is the section a consultant should read before quoting anything else. Each row was verified
against `git` or the GitHub API on 2026-12-13.

| # | Claim | Where | What the repository says | Verdict |
|---|---|---|---|---|
| C1 | “**No `v26.0.0` tag exists yet**; the branch head is still the artifact” | `docs/ROADMAP.md:11,39-42`, `CHANGELOG.md:8-9`, `docs/SUPPORT-MATRIX.md:4-6` | annotated tag `v26.0.0` → `dfa85db` exists locally **and** on the remote (`GET /tags` lists it first) | **stale doc** — the tag was created 2026-12-13 07:29, after those files were last written. Cite the tag, not the sentence |
| C2 | OS-02 exception landed in `ab49424` | `docs/v25/audit-ledger.md` OS-02 row and change log 2026-12-12 | `ab49424` is “fix(v25): keep live parks free of stopped_ts” (roster + 2 tests); `docs/v25/exceptions.yaml` first appears in **`750ef29`** (`git log --diff-filter=A`) | **wrong SHA** in the ledger |
| C3 | Audit bank/schema/runbook/scorer created in `7319e11` | `docs/v25/audit-ledger.md` change log, 2026-12-11 | `7319e11` is a two-line `docs(v24)` edit; the kit landed in **`91f93d6`** (“add production-readiness audit bank, runbook, schema and refusing gate”) | **wrong SHA** in the ledger |
| C4 | “The current `1` is expected and correct … `blockers=1`” and “Newest tag `v21.0.0`” | report 3 §15 and §14 | the gate returns `blockers=0 accepted_exceptions=1`, exit `0`; tags now include `v25.0.0` and `v26.0.0` | **superseded** by this report; report 3 predates the exception and the tag |
| C5 | Report 3's gate command uses `install-matrix.json` | report 3 §15 | `docs/v25/release-gate.md` uses `final-ins.json` | **wrong input**; the current package is `final-ins.json` |
| C6 | `watchdog.py` was 1,792 L | `docs/v25/plan.md:13-17` | `CHANGELOG.md:34` says 1,806 L at the split | **minor conflict**; use “~1.8 kL” |
| C7 | “max Python module 974 L” / “no Python module >1,100 L” | `docs/v25/plan.md:46`, `:130`; `docs/ROADMAP.md:58` | tag tree: `_hooks/pre_tool.py` 3,309 L; branch: 4,132 L | **false as written** for the tree; true for the split packages only (§9.3) |
| C8 | Gate summary line: “APFS case-collision **and TCC** probes remain unmeasured” | gate output quoted in `docs/v25/release-gate.md:41`, `README.md` | the same page says APFS **is** measured in CI and the exception covers TCC only | **stale summary string**; the detailed sections are correct |
| C9 | “all five jobs green” vs local “7 failed” | `docs/v25/audit-ledger.md` CI table vs `CHANGELOG.md:44` | both true at different scopes: CI green at `d13d2d5`; the local Windows run of the same tree had an ordering-sensitive cluster | **not a contradiction of record**, but never root-caused (G4) |
| C10 | v25.1/v25.2 as releases | prose in several handoffs | no tags; both waves are commits on `v25.1-invisible-plumbing` | **not releases**; do not cite as such |

### Evidence gaps (things verified as *absent*, not as *wrong*)

| # | Gap | Why it matters |
|---|---|---|
| G1 | No CI run exists for the audit candidate `3857258` | the "audit + CI" claim stitches two SHAs; the tag's run is evidence for `d13d2d5` only |
| G2 | CI artifacts expire after 30 days | the per-OS pytest totals cannot be re-derived from the API; only conclusions can |
| G3 | 2 of 25 `reverify*.json` files load as ordinary packages | the filename heuristic in `scripts/audit_score.py:96` misclassifies them; a `supersedes` edge is the fix (report 3, open question 2) |
| G4 | The local lockstep-bump failure cluster is unexplained | a green CI does not explain a red local cluster on the same tree |
| G5 | No live gateway E2E, no real Desktop mount, no knowledge-task scenario, no 50-member scale run, no crash/restart-at-4-points run, no 24→25 upgrade with an open scope, no held-file upgrade on macOS/Linux | these are V25.5 rows; only one live software task ran (`docs/SUPPORT-MATRIX.md`, report 3 §16) |
| G6 | SwarmBench runs against a deterministic mock model | it proves the mechanics, not model behaviour |
| G7 | No `v25.1` / `v25.2` tag | bisecting a regression to a wave requires a commit range, not a tag |
| G8 | The branch is a moving target | code figures here are pinned to `dfa85db`; `v25.1-invisible-plumbing` has since advanced a docs-only commit (`35d678f`). Re-pin before quoting |

---

## 13. What a consultant should scrutinise

Ordered by “what would change a release decision”, not by effort.

1. **The author audited the author.** The bank, the fixes, the receipts and the capsule prose were
   produced inside one programme. The mitigations are real (disjoint read-only lenses, a verifier
   that cannot be the finder, `max(bank, recorded)` severity, a scorer selftest that must be able to
   fail) but they are all *same-author* mitigations. The single most valuable external act is to
   re-run the gate and three P0 probes on `d13d2d5` from a clean clone.
2. **OS-02 is an expiring promise, not a measurement.** Everything macOS claims after 2027-03-12
   rests on a manual checklist that no CI can run. Nothing schedules it; the day after expiry the row
   silently becomes a blocker. Ask what mechanism enforces the date — today the answer is “the next
   person who runs the gate”.
3. **The 1,100-line invariant is broken, and the largest file is the guard.** 16 non-test modules
   exceeded it at the tag and 24 on the branch; `_hooks/pre_tool.py` at 4,132 L owns virtualization,
   clamps, claims, human attribution and the shell policy. It is the file where a missed branch
   becomes a containment failure, and it grew 25% after the tag. Neither ref was re-audited as a unit
   after the waves — only per-finding probes were.
4. **Containment is a denylist.** GIT-02/OS-07 PASS means “the enumerated spellings are blocked and
   the latch is the second layer”. A code-only `powershell -EncodedCommand` is still allowed. Ask
   whether the second layer is sufficient for the threat model, or whether the honest claim is
   “defence in depth” rather than “isolation”.
5. **Live evidence is n=1 and dated.** One WSL2 software scenario, one Hermes version, one model
   route. The nine defects it found are the best argument that live runs find what unit tests cannot
   — and only four of the nine got a targeted fix. SwarmBench's mock model narrows, not closes, that
   gap.
6. **Wrong SHAs in the ledger.** C2 and C3 show the ledger is hand-maintained prose, not generated
   from the artifacts, and report 3 still cites a superseded gate result and a two-tags-old horizon
   (C4, C5). That is a process defect with a cheap fix (generate the change log from `git log` plus
   the artifact diff) and a real cost: a consultant who trusts citations will cite the wrong commit.
7. **The audit-scoring model still needs two views to agree.** The gate scores 13 named packages;
   the ledger recomputes the same rows by hand; the reverify artifacts are scored only if the
   filename heuristic lets them through. Two of 25 are misclassified today. A first-class
   `supersedes` edge removes the manual step and the shape-sensitivity together.
8. **Untagged post-tag waves.** v25.1 and v25.2 are real, CI-green, exercised by SwarmBench, and
   untagged — rolled into `v26.0.0`. That is defensible as a release strategy, but it means
   “which wave introduced this?” is answered by commit range, and any external consumer pinning
   “v25.1” will fail. If the waves matter to consumers, tag them retroactively at `a7df413` and
   `9e26719`; if they do not, stop naming them as versions.
9. **The capacity governor has no live saturation test.** V25.8 specified a 100-session simulation,
   200 role definitions, helper fallback and close-during-saturation. The governor is wired into
   `hive_spawn` and PASSes its scrub (`reverify3-capacity-scrub.json`, 54 capacity tests, 3 P3
   residuals), but no live run filled all decode slots with real agents. Residual risk is
   deadlock-shaped and only visible under load.
10. **The supply-chain sentence overreaches.** “Zero runtime dependencies” is false as written
    (`PyYAML` for the installer and custom packs). A marketplace reviewer will check this first;
    fixing the sentence is cheaper than defending it.

---

## 14. Appendix — reproduction index

```bash
# The gate (13 final packages + bank + signed exceptions); expect exit 0 and 1 accepted exception.
python scripts/audit_score.py \
  --findings docs/v25/findings/final-sec.json docs/v25/findings/final-scale.json \
             docs/v25/findings/final-git5.json docs/v25/findings/final-api2.json \
             docs/v25/findings/final-ui.json docs/v25/findings/final-os7.json \
             docs/v25/findings/final-mkt7.json docs/v25/findings/final-ops.json \
             docs/v25/findings/final-arch.json docs/v25/findings/final-ins.json \
             docs/v25/findings/final-cold.json docs/v25/findings/final-life.json \
             docs/v25/findings/final-data.json \
  --bank docs/v25/question-bank.yaml --exceptions docs/v25/exceptions.yaml
python scripts/audit_score.py --selftest      # the gate must be able to fail

# Tag and tree identity.
git show --no-patch v25.0.0; git rev-parse v25.0.0^{commit}    # d13d2d5
git for-each-ref refs/tags --format='%(refname:short) %(objecttype) %(objectname:short)'

# Platform matrix (conclusions; counts are in the docs).
curl -s https://api.github.com/repos/MAHDI-AQ/hermes-swarm/actions/runs/48961535052/jobs
```

| Question | File |
|---|---|
| What was asked, and with what oracle | `docs/v25/question-bank.yaml` |
| What a finding must contain | `docs/v25/finding.schema.json` |
| How the audit was run | `docs/v25/audit-runbook.md` |
| What was found, fixed, re-probed | `docs/v25/audit-ledger.md` |
| The exact gate and its interpretation | `docs/v25/release-gate.md` |
| The one exception and what closes it | `docs/v25/os02-tcc-exception.md`, `docs/v25/exceptions.yaml` |
| The live run and its nine defects | `docs/v25/live-lab-report.md` |
| The sprint plan and baseline colour ledger | `docs/v25/plan.md` |
| Post-tag waves and their mechanics | `docs/v26/AUTONOMIC-SWARM-PLAN.md`, `docs/SWARMBENCH.md` |
| Horizon status | `docs/ROADMAP.md` |
| Marketplace posture | `docs/MARKETPLACE-CHECKLIST.md`, `docs/SUPPORT-MATRIX.md` |
| Release notes | `CHANGELOG.md` (`25.0.0`, `26.0.0`) |

Reading order for a consultant arriving cold: `docs/ROADMAP.md` → this report §0–§2 →
`docs/v25/release-gate.md` → `docs/v25/audit-ledger.md` §blocker register → `docs/v25/live-lab-report.md`
→ §12 and §13 above.
