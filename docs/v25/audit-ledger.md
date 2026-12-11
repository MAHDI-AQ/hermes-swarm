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
| ARCH | 8 | 4 | 3 | 1 | 8 | 3 | 5 | architect |
| INS | 8 | 4 | 3 | 1 | 8 | 5 | 0 | install-matrix |
| COLD | 8 | 5 | 3 | 0 | 0 | 0 | 8 | lifecycle |
| LIFE | 8 | 6 | 2 | 0 | 8 | 5 | 2 | lifecycle |
| SCALE | 8 | 3 | 4 | 1 | 0 | 0 | 7 | concurrency |
| DATA | 8 | 6 | 2 | 0 | 0 | 0 | 8 | storage-recovery |
| SEC | 8 | 6 | 2 | 0 | 8 | 5 | 3 | security |
| GIT | 8 | 4 | 3 | 1 | 0 | 0 | 7 | worktree-git |
| API | 8 | 3 | 5 | 0 | 0 | 0 | 8 | board-api |
| UI | 7 | 1 | 3 | 3 | 0 | 0 | 4 | desktop-ui |
| OS | 8 | 1 | 6 | 1 | 0 | 0 | 7 | cross-platform |
| MKT | 7 | 3 | 3 | 1 | 0 | 0 | 6 | marketplace |
| OPS | 7 | 2 | 4 | 1 | 0 | 0 | 6 | operations |
| **Total** | **101** | **51** | **41** | **9** | **32** | **18** | **9** | — |

The table is initialized from `question-bank.yaml`; `scripts/audit_score.py --json` recomputes it from
actual findings. If the two disagree, the JSON wins.

## Open blockers

| ID | Severity | Finding | Owner | Fix wave | Re-audit |
|---|---|---|---|---|---|
| ARCH-01 | P0 | `commands.py` lacks the `__package__` guard; flat import raises ImportError | architect | v25-fix-arch | pending |
| ARCH-02 | P0 | single `live_state.json` is whole-file-replaced; two processes erase each other's live turns | architect | v25-fix-sidecar | pending |
| ARCH-06 | P1 | stale ui_prefs enums; collapse default 8 vs 12; three version parsers | architect | v25-fix-arch | pending |
| ARCH-07 | P0 | `register()` passes ungoverned kwargs; older host aborts load | architect | v25-fix-arch | pending |
| LIFE-01 | P1 | roster storage can un-retire with no revive audit | lifecycle | v25-fix-life | pending |
| LIFE-07 | P0 | child pods skip verification; one PASS verifies every writer step | lifecycle | v25-fix-life | pending |
| SEC-01 | P0 | caller-asserted viewer authorizes `/say` and `/approvals/resolve` | security | v25-fix-sec | pending |
| SEC-02 | P0 | loopback-exempt curl self-approves Tier-3 | security | v25-fix-sec | pending |
| SEC-03 | P0 | board/artifact/review content reaches agents unlabeled | security | v25-fix-sec | pending |

Non-blocking findings: INS-03 (P3 comment/null), INS-06 (P2 PyYAML traceback), INS-08 (P2 stale `.old-*` plugin), LIFE-05 (P2 duplicate submit message), ARCH-08 (P2 dead helpers).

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
