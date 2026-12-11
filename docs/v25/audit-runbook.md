# v25 audit runbook — how to run the auditors without lying to ourselves

> The audit is an instrument, not a meeting. It must be able to return FAIL, and every PASS must name the evidence that could have made it FAIL.

## 0. Freeze the candidate

1. `git rev-parse HEAD` and record the full SHA in every findings file.
2. `git status --porcelain -uall` must be empty. If it is not, stop: an audit of a moving tree is not an audit.
3. Record the installed version and `install.py --verify` state separately; source and install are different rows.
4. Put the SHA in `audit_id`, e.g. `v25-2026-12-12`.

## 1. Why these questions

A question is only useful if its answer can expose a defect. The bank uses six shapes:

| Shape | Pattern | Example |
|---|---|---|
| **Invariant** | "Which invariant does this rely on, where is it enforced, and what test fails if removed?" | ARCH-03 |
| **Boundary** | "What crosses this boundary, who validates it, and what happens to malformed/oversized input?" | SEC-04, API-02 |
| **Failure injection** | "Kill the process here / lock this file / fill this disk — what is lost or duplicated?" | LIFE-05, INS-02 |
| **Interleaving** | "Which two operations can interleave, and what is the lock order?" | SCALE-03, GIT-03 |
| **State machine** | "Enumerate states and transitions; which illegal edge is refused in code?" | LIFE-01 |
| **Stranger test** | "A user with none of your context does X — where do they get stuck?" | MKT-01, COLD-06 |

Rules:
- No "is X good?" questions. Ask what happens under a named failure.
- No compound questions that can be half-true; split them.
- A PASS must name the command/payload/test and its output.
- `UNVERIFIED` is honest; a guessed PASS is corruption.
- A question that cannot fail in this repository is deleted, not answered "PASS".

## 2. Auditor roster (disjoint lenses, read-only)

Each auditor is a normal subagent with a read-only mandate. No auditor edits code. Fixes happen after triage.

| Auditor | Question pack | Owns |
|---|---|---|
| `architect` | ARCH-01..08 | dependency graph, state ownership, invariant enforcement, duplication, dead code |
| `install-matrix` | INS-01..08 | fresh/upgrade/uninstall, locks, paths, offline, idempotency |
| `lifecycle` | LIFE-01..08 | spawn/wake/park/retire/reopen/crash/cancel/caps |
| `concurrency` | SCALE-01..08 | locks, 50–200 agents, resources, backpressure, parallel merges |
| `storage-recovery` | DATA-01..08 | CAS/DB crash windows, retention, migration, disk-full, restore, tamper |
| `security` | SEC-01..08 | auth, Tier-3, prompt injection, path escapes, cross-room, XSS, secrets, SSRF |
| `worktree-git` | GIT-01..08 | junctions, failed lanes, merge serialization, dirty/submodule/LFS, conflicts |
| `board-api` | API-01..08 | route auth, scope resolution, WS/SSE, size, errors, rate limits, replay |
| `desktop-ui` | UI-01..07 | RTL, 200 members, reconnect, XSS, a11y, large payloads, version mismatch |
| `cross-platform` | OS-01..08 | Windows/macOS/Linux paths, CRLF/BOM, process trees, locks, shells, locale |
| `marketplace` | MKT-01..07 | cold install, license/privacy, secrets/PII, CI matrix, versioning, contributor DX |
| `operations` | OPS-01..07 | error messages, logs, doctor truth, rollback, support bundle, crash recovery, disable |
| `verifier` | all P0/P1 | independent re-check; cannot be the finder; confirms or rejects with new evidence |

The `cross-platform` and `install-matrix` auditors need real OS runners; a Windows-only audit must mark macOS/Linux rows `UNVERIFIED`, not PASS.

## 3. Subagent prompt template

Copy this verbatim into `delegate_task` (or the swarm if one is running later). Replace the bracketed parts.

```text
You are the [ROLE] auditor for hermes-swarm 25.0.0, an independent, read-only architecture
and production-readiness audit. Repo: C:\Users\<user>\Projects\MAHDI-AQ\hermes-swarm-native
Candidate: [FULL SHA]. You may read and run non-destructive commands/tests. You must NOT edit,
create, or delete any file, and must NOT commit, install, or restart Hermes.

Your question pack is [DOMAIN] from docs/v25/question-bank.yaml. Answer every question with
exactly one verdict: PASS, FAIL, UNVERIFIED, or BLOCKED.

Evidence contract:
- PASS: name the command/test/payload and the observed output. A code citation alone is not a
  runtime PASS.
- FAIL: give a minimal reproduction and the exact file:line or command output that proves it.
- UNVERIFIED: state what you could not run and why. Do not guess.
- BLOCKED: a dependency prevented the test; name it and what would unblock it.

Write ONLY to docs/v25/findings/<role>.json using docs/v25/finding.schema.json. Every FAIL
needs impact, fix sketch, and the test that should be added. No prose outside the JSON file.
Do not trust comments, docs, or prior reports as evidence; read the code and run the probe.
A finding without a reproduction is a hypothesis, not a finding.
```

## 4. Verification pass (anti-self-judge)

Every P0/P1 FAIL is re-checked by a different subagent:

- It receives the finding, not the finder's reasoning.
- It re-runs the reproduction on the same SHA.
- It writes `confirmed_by` with its role and either confirms the finding or rejects it with evidence.
- A rejected finding stays in the ledger with the rejection evidence; it is not deleted.
- The same model family should not grade its own architectural claim; use a different model or a deterministic probe.

## 5. Triage and fix waves

1. Sort by severity, then blast radius.
2. Deduplicate by root cause, not symptom.
3. For every fix: write the failing test first (RED), fix, prove GREEN, then re-run the auditor's exact probe.
4. Fix waves are disjoint by file scope; never let two writers touch the same module.
5. After each wave: full suite, doctor, install verify, namespace check, and the affected auditor probe.
6. Update the ledger with `fixed_in` SHA and the test name.
7. Re-audit the fixed question with the verifier; a fix is not done until the probe flips from FAIL to PASS.

## 6. Gate

```bash
python scripts/audit_score.py --selftest
python scripts/audit_score.py --findings docs/v25/findings --bank docs/v25/question-bank.yaml
```

- Exit 2 means measured nothing; fix the audit, not the score.
- Exit 1 means unresolved P0/P1 or a coverage gap; do not release.
- Exit 0 means every in-scope question was answered and every P0/P1 passed.
- For a single-domain run, pass `--no-require-coverage` and state that the result is partial.

Marketplace gate (all required):

| Gate | Requirement |
|---|---|
| P0 | 0 open FAIL/BLOCKED/UNVERIFIED |
| P1 | 0 open, or a signed exception in the ledger with owner + expiry |
| Install | Windows, macOS, Linux fresh + upgrade + uninstall all PASS |
| Security | SEC-01..08 PASS |
| Live swarm | at least one software task and one knowledge task on the release candidate |
| Docs | README cold-start, license, privacy, support matrix, changelog |
| CI | 3-OS matrix green on the release SHA |
| Version | lockstep across plugin.yaml, code, skills, desktop, installed manifest |
| Plugin-only | no required edit to hermes-agent core |

## 7. Honesty rules (the ones that get violated under deadline)

- A green suite is not a PASS for a question it does not exercise. Name the test that covers the **specific** oracle.
- "The code looks safe" is not evidence. Cite the guard and the negative control that proves it fires.
- A check that has only ever passed is a hypothesis. Add a known-bad fixture and watch it fail before trusting the pass.
- A mock is not a runtime. If the question is about Windows file locks, a monkeypatched `os.replace` is `UNVERIFIED`, not PASS.
- A doc claim is not a code fact. Read the source that runs.
- A fix that weakens the test is not a fix. The auditor's probe must still fail on the old code.
- Never mark a row PASS because the release is late.

## 8. Output layout

```text
docs/v25/
  question-bank.yaml        # 101 questions, 13 domains
  finding.schema.json       # output contract
  audit-runbook.md          # this file
  audit-ledger.md           # live status, one row per question
  findings/
    architect.json
    install-matrix.json
    ...
    verifier-confirmations.json
```

The ledger is the human view; the JSON files are the machine evidence. Neither replaces the other.
