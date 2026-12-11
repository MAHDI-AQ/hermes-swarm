# v25 audit ledger — live control

> The question bank is the source of truth for **what** is asked; the JSON files are the evidence for
> **what was observed**. This ledger is the human status view. Do not duplicate per-question evidence
> here — link the finding file and the exact SHA.

## Status legend

| Status | Meaning |
|---|---|
| `UNVERIFIED` | not yet answered on this candidate; blocks release for P0/P1 |
| `PASS` | answered with named evidence; the probe can fail and did not |
| `FAIL` | reproduced defect; fix + test required |
| `BLOCKED` | a dependency prevented the test; owner named |
| `FIXED` | fix landed, but the auditor has not re-run; not PASS yet |

## Candidate

| Field | Value |
|---|---|
| Release | `25.0.0` (not started) |
| Audit candidate SHA | `UNSET` — freeze before the first finding |
| Installed version | `24.0.0` (current) |
| Audit start | `UNSET` |
| Audit owner | `@verifier` (cannot be the finder of a P0/P1) |

## Domain coverage

| Domain | Questions | P0 | P1 | P2 | Answered | Passed | Open P0/P1 | Owner |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| ARCH | 8 | 4 | 3 | 1 | 0 | 0 | 8 | architect |
| INS | 8 | 4 | 3 | 1 | 0 | 0 | 7 | install-matrix |
| COLD | 8 | 5 | 3 | 0 | 0 | 0 | 8 | lifecycle |
| LIFE | 8 | 6 | 2 | 0 | 0 | 0 | 8 | lifecycle |
| SCALE | 8 | 3 | 4 | 1 | 0 | 0 | 7 | concurrency |
| DATA | 8 | 6 | 2 | 0 | 0 | 0 | 8 | storage-recovery |
| SEC | 8 | 6 | 2 | 0 | 0 | 0 | 8 | security |
| GIT | 8 | 4 | 3 | 1 | 0 | 0 | 7 | worktree-git |
| API | 8 | 3 | 5 | 0 | 0 | 0 | 8 | board-api |
| UI | 7 | 1 | 3 | 3 | 0 | 0 | 4 | desktop-ui |
| OS | 8 | 1 | 6 | 1 | 0 | 0 | 7 | cross-platform |
| MKT | 7 | 3 | 3 | 1 | 0 | 0 | 6 | marketplace |
| OPS | 7 | 2 | 4 | 1 | 0 | 0 | 6 | operations |
| **Total** | **101** | **51** | **41** | **9** | **0** | **0** | **92** | — |

The table is initialized from `question-bank.yaml`; `scripts/audit_score.py --json` recomputes it from
actual findings. If the two disagree, the JSON wins.

## Open blockers

| ID | Severity | Finding | Owner | Fix wave | Re-audit |
|---|---|---|---|---|---|
| — | — | none recorded yet; the audit has not run | — | — | — |

## Signed exceptions (P1 only)

| Question | Reason | Owner | Expiry | Compensating control |
|---|---|---|---|---|
| — | — | — | — | — |

No P0 exception is allowed. A P1 exception without an expiry is not an exception; it is a release lie.

## Change log

| Date | SHA | Change |
|---|---|---|
| 2026-12-11 | `7319e11` | Bank, schema, scorer, runbook and plan created; no audit run yet |
| 2026-12-11 | branch `v25-production-readiness` | V25.1 plugin-only fallback implemented (stock-host one-hop prompt + frozen-prompt role-hint delivery); V25.2 splits shipped: `_watchdog/` (max 709 L), `_hub/` (max 974 L), `_policies/` (max 631 L); V25.3 real Windows lock + 3-OS CI; V25.4 SEC-01..08 red team; V25.6 marketplace docs; 364 passed / 3 skipped |
