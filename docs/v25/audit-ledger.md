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
| ARCH | 8 | 4 | 3 | 1 | 8 | 3 | 0 | architect |
| INS | 8 | 4 | 3 | 1 | 8 | 5 | 0 | install-matrix |
| COLD | 8 | 5 | 3 | 0 | 8 | 8 | 1 | lifecycle |
| LIFE | 8 | 6 | 2 | 0 | 8 | 5 | 0 | lifecycle |
| SCALE | 8 | 3 | 4 | 1 | 8 | 7 | 1 | concurrency |
| DATA | 8 | 6 | 2 | 0 | 8 | 8 | 0 | storage-recovery |
| SEC | 8 | 6 | 2 | 0 | 8 | 5 | 0 | security |
| GIT | 8 | 4 | 3 | 1 | 8 | 7 | 1 | worktree-git |
| API | 8 | 3 | 5 | 0 | 8 | 7 | 0 | board-api |
| UI | 7 | 1 | 3 | 3 | 0 | 0 | 4 | desktop-ui |
| OS | 8 | 1 | 6 | 1 | 0 | 0 | 7 | cross-platform |
| MKT | 7 | 3 | 3 | 1 | 0 | 0 | 6 | marketplace |
| OPS | 7 | 2 | 4 | 1 | 0 | 0 | 6 | operations |
| **Total** | **101** | **51** | **41** | **9** | **72** | **55** | **3** | — |

The table is initialized from `question-bank.yaml`; `scripts/audit_score.py --json` recomputes it from
actual findings. If the two disagree, the JSON wins.

## Open blockers

| ID | Severity | Finding | Owner | Fix wave | Re-audit |
|---|---|---|---|---|---|
| ARCH-01 | P0 | `commands.py` lacks the `__package__` guard; flat import raises ImportError | architect | fixed in `5e931e8` | **PASS** `reverify-architect.json` |
| ARCH-02 | P0 | single `live_state.json` is whole-file-replaced; two processes erase each other's live turns | architect | fixed in `5e931e8` | **PASS** `reverify-architect.json` |
| ARCH-06 | P1 | stale ui_prefs enums; collapse default 8 vs 12; three version parsers | architect | fixed in `5e931e8` | **PASS** `reverify-architect.json` |
| ARCH-07 | P0 | `register()` passes ungoverned kwargs; older host aborts load | architect | fixed in `5e931e8` | **PASS** `reverify-architect.json` |
| LIFE-01 | P1 | roster storage can un-retire with no revive audit | lifecycle | fixed in `5e931e8` | **PASS** `reverify-lifecycle.json` |
| LIFE-07 | P0 | child pods skip verification; one PASS verifies every writer step | lifecycle | fixed in `5e931e8` | **PASS** `reverify-lifecycle.json` |
| SEC-01 | P0 | caller-asserted viewer authorizes `/say` and `/approvals/resolve` | security | fixed in `5e931e8` | **PASS** `reverify-security.json` |
| SEC-02 | P0 | loopback-exempt curl self-approves Tier-3 | security | fixed in `5e931e8` | **PASS** `reverify-security.json` |
| SEC-03 | P0 | board/artifact/review content reaches agents unlabeled | security | fixed in `5e931e8` | **PASS** `reverify-security.json` |
| COLD-03 | P0 | `/swarm off` leaves the armed prompt/hint live and the next turn silently re-arms | lifecycle | fixed in `5e78998` | **PASS** `reverify-cold.json` |
| COLD-05 | P0 | Docker/Kubernetes “swarm mode” phrases arm Vision-Only Primary and block writes, including from history | lifecycle | fixed in `5e78998` | **PASS** `reverify-cold.json` |
| COLD-08 | P1 | rotated compaction loses the Primary’s scope binding; gates open while `hive_*` says no scope | lifecycle | fixed in `5e78998` | **PASS** `reverify-cold.json` |
| COLD-03-R1 | P1 | `/swarm <goal>` after `/swarm off` reuses the suspended scope; prompt/gates stay empty while an armed hint is queued | lifecycle | fixed in `35620dd` | **PASS** `reverify2-capacity-residuals.json` |
| SCALE-04 | P1 | wall-clock time drives lease/stall decisions; a clock step mass-expires live claims or suppresses zombie recovery | concurrency | fixed in `6614c3a` | **PASS_WITH_RESIDUALS** `reverify-scale.json` |
| SCALE-04-WAL | P1 | `maybe_passive_wal_checkpoint` still throttles on the caller’s wall clock; a backward step suppresses checkpoints | concurrency | fixed in `35620dd` | **PASS** `reverify2-capacity-residuals.json` |
| DATA-06 | P2 | legacy `live_state.json` union has no room filter or PID fence | storage-recovery | fixed in `6614c3a` | **PASS** `reverify-data.json` |
| DATA-07 | P0 | audit-chain truncation and truncate-then-append verify green; no persisted chain head/count | storage-recovery | fixed in `6614c3a` | **PASS_WITH_RESIDUALS** `reverify-data.json` |
| GIT-02 | P0 | worktree-isolated coder can commit/check out source into `project_root` with `git -C <root>`, bypassing the merge queue | worktree-git | fixed in `35620dd` | **FAIL** `reverify2-git.json` — `-c` shell aliases and script dispatch still escape; post-tool latch not armed for scripts/worktree-less callers; env/wrappers/POSIX hook PASS |
| GIT-04 | P1 | lane commits bypass hooks (`--no-verify`); worker worktrees get uninitialised submodules | worktree-git | fixed in `6614c3a` | **PASS** `reverify-git.json` |
| GIT-07 | P0 | verified close returns `ok:true` while zero verified work landed; merge result is discarded | worktree-git | fixed in `6614c3a` | **PASS** `reverify-git.json` |
| GIT-08 | P2 | stale `.git/index.lock` permanently blocks integration; cleanup never detects or repairs it | worktree-git | fixed in `6614c3a` | **PASS** `reverify-git.json` |
| API-02 | P2 | `/state` and `/telemetry` silently root-fallback unknown/foreign scope ids | board-api | fixed in `6614c3a` | **PASS** `reverify-api.json` |
| API-03 | P1 | WS admits `Origin: null` then binds any claimed viewer | board-api | fixed in `6614c3a` | **PASS** `reverify-api.json` |
| API-06 | P2 | error envelopes are untyped: 19/21 omit `error_code`, many refusals return 200 | board-api | fixed in `35620dd` | **PARTIAL** `reverify2-api.json` — artifact/attachment/replay/transcript typed; 405 still FastAPI default |
| API-07 | P2 | rate limiting misses mutations and most reads; rotating claimed viewer bypasses it | board-api | fixed in `6614c3a` | **PASS** `reverify-api.json` |
| API-08 | P1 | `/replay` applies one seq to per-root message `board_seq` and DB-global event seq | board-api | fixed in `6614c3a` | **PASS** `reverify-api.json` |

## Review blockers (six lenses)

| ID | Severity | Finding | Status |
|---|---|---|---|
| REV-GOV-VERIFY | P0 | verifier self-PASS / coordinator step-skip / one PASS for many steps | fixed in `35620dd`; **PASS** with skip-payload residual |
| REV-TIER3 | P0 | Tier-3 self-approval via `hive_scope(approval_resolve)` | fixed in `35620dd`; **PASS** |
| REV-UX | P0 | no five-minute first-run path | fixed in `35620dd`; **PARTIAL** — path passes, README stale audit claims + status needs_you mismatch |
| REV-GIT | P0 | `git -C`/env/shell worktree escape | fixed in `35620dd`; **FAIL** — `-c` shell aliases + script dispatch still escape |
| REV-GIT-ALIAS | P0 | `-c` shell alias whose body is not a literal `git` + lane-authored script dispatch bypass guard and latch | open |
| REV-UX-STATUS | P1 | `/swarm status` digest ignores authoritative board `needs_you` | open |
| REV-GOV-SKIP | P2 | agent force-close payload omits `skipped_writers`; skip on done step is a no-op | open |
| REV-API-405 | P2 | 405/unmatched still FastAPI `{detail}` | open |
| REV-CLOSE | P0 | close reports verified with zero landed work | fixed in `6614c3a`; reverify PASS |
| REV-AUDIT | P0 | audit-chain truncation verifies green | fixed in `6614c3a`; reverify PASS_WITH_RESIDUALS |
| REV-DEPTH | P1 | depth-4 helpers / verifier write ban | fixed in `35620dd`; **PASS** (children_max unenforced residual) |
| REV-RELIABILITY | P1 | stuck closing, cross-process liveness, nudge delivery, watchdog supervisor, cancellation, generation fence | open |
| REV-CAPACITY | P1 | logical slot governor not yet wired into `hive_spawn` | module **PASS**; integration open |

**Re-verified:** ARCH-01/02/06/07, SEC-01/02/03, LIFE-01/05/07 all PASS on `b20c185` (code identical to `5e931e8`; docs-only commits after). Independent probes: flat/package imports, two real writer processes with shard fencing, fake older host, unauthenticated mutation 403, loopback Tier-3, envelope framing, per-step/per-scope gate, roster revival audit, submit replay.

Non-blocking findings: INS-03 (P3 comment/null), INS-06 (P2 PyYAML traceback), INS-08 (P2 stale `.old-*` plugin), ARCH-08 (P2 dead helpers). LIFE-05 was fixed and re-verified PASS; its residual is signature-based idempotency (edited summary/files can append).

## CI evidence

`5e931e8` pushed to `v25-production-readiness`; GitHub Actions run [48718007883](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/48718007883) is **green on windows-latest, ubuntu-latest and macos-latest** (Python 3.11). Local proof: Windows 433 passed / 3 skipped; Linux 426 passed / 10 skipped; desktop SSR all checks passed.

CI fixes were real cross-platform defects, not only workflow ordering:
- pre-LLM hooks opened write connections and ran schema migration; now read-only.
- `bus.connect()` evicted and closed a pooled connection another caller still held; eviction no longer closes it.
- blob cleanup closed every pooled connection for a partition; now excludes the active connection and the caller's thread.
- installer/uninstaller lock simulation and MSYS path semantics are Windows-only; POSIX skips them.
- the namespace gate treated a missing antigravity bridge as failure; now verifies `hive_*` namespacing and skips the optional bridge.
- error redaction now includes temp roots (`/tmp`, `TMPDIR`, `TEMP`, `TMP`), not only Windows home paths.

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
| 2026-12-11 | `3d3f436` | Frozen audit candidate; 4 read-only auditors answered 32/101 questions: 18 PASS, 14 FAIL, 9 P0/P1 blockers |
| 2026-12-11 | `5e931e8` | All 9 P0/P1 blockers fixed with regressions; 3-OS CI green (run 48718007883); Windows 433 passed / 3 skipped, Linux 426 passed / 10 skipped |
| 2026-12-11 | `b20c185` | Independent re-verification: ARCH-01/02/06/07, SEC-01/02/03, LIFE-01/05/07 all PASS |
| 2026-12-11 | `b20c185` | COLD domain audited: 5 PASS, 3 FAIL — COLD-03 P0 disarm resurrection, COLD-05 P0 Docker “swarm mode” false positive, COLD-08 P1 compaction alias loss |
| 2026-12-11 | `5e78998` | COLD-03/05/08 fixed; Windows 464 passed/3 skipped; Linux VM 429 passed/8 skipped; SEC-07 temp-root redaction hardened |
| 2026-12-11 | `5e78998` | SCALE/DATA/GIT/API audited: 72/101 answered. SCALE 7/8 PASS (SCALE-04 P1 clock), DATA 6/8 (DATA-07 P0 audit chain, DATA-06 P2 room fence), GIT 4/8 (GIT-02/GIT-07 P0 worktree escape and discarded merge, GIT-04 P1 hooks/submodules, GIT-08 P2 index.lock), API 3/8 (API-03/08 P1 WS origin and replay seq, API-02/06/07 P2) |
| 2026-12-11 | `09c9c27` | Six independent reviews recorded: UX, orchestration/governance, scale, reliability, security, git/architecture. 7 P0 / 32 P1 / 35 P2 findings; 6 unique P0s |
| 2026-12-11 | `6614c3a` | GIT/DATA/SCALE/API fixes landed: native worktrees + argv git guard + close integration gate; audit-chain anchor/receipt; monotonic lease projection + fair write admission; WS host attestation + room-scoped replay + typed API errors. Full suite 500 passed / 5 skipped / 4 pre-existing order-dependent env failures (base 457/5/5) |
| 2026-12-11 | `9b23b4e` | Independent reverify: GIT-04/07/08, DATA-06/07, SCALE-04 (with WAL residual), API-02/03/07/08, COLD-03/05/08 PASS. GIT-02 FAIL (GIT_DIR/GIT_WORK_TREE + `bash -lc` escape), API-06 partial, SCALE WAL throttle, COLD-03-R1 P1 |
| 2026-12-11 | `plan.md` | Added V25.8 capacity/residency/deadlock roadmap: host-reported capacity profile, logical active-session admission with host-owned residency, slot classes, reservations, queueing, preemption, and the capacity acceptance matrix |
| 2026-12-11 | `35620dd` | Closed GIT-02 env/shell escape, verifier self-PASS/skip/depth-4/verifier-write, Tier-3 host attestation, API-06/WS/approval-card/read-auth, first-run UX, capacity governor, WAL throttle and COLD-03-R1. Full suite 594 passed / 5 skipped / 4 pre-existing order-dependent env failures; desktop build + SSR all checks passed |
| 2026-12-11 | `48f4883` | Reverify2: GIT-02 env/wrappers/POSIX hook PASS but `-c` shell aliases + script dispatch FAIL; governance 5/6 PASS with skip-payload residual; API 19/20 (405 remains); UX first-run path PASS but README stale + status needs_you mismatch; capacity/WAL/COLD PASS |
