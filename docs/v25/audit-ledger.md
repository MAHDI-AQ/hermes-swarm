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
| `ACCEPTED EXCEPTION` | a non-PASS P1 covered by an unexpired signed exception in `exceptions.yaml`; non-blocking, but never a `PASS`, and blocking again after its expiry |

## Candidate

| Field | Value |
|---|---|
| Release | `25.0.0` — annotated tag `v25.0.0` at `d13d2d5` (`d13d2d50b4d99a5440451e220c12cfe44d7b11e3`); no GitHub Release published |
| Audit candidate SHA | `3857258` (`38572584eb047febad36d4bc3cd1bf987fbe87dd`) on `v25-production-readiness` |
| Fix candidate SHA | code `a51475f`, docs head `25d931e`, severity-floor fix `cf2d47e`; release head `d13d2d5` (tagged) |
| CI evidence | `48961535052` at `d13d2d5` — five jobs green (Windows `1093 passed, 19 skipped`; macOS `1088 passed, 24 skipped`; Linux `1087 passed, 25 skipped`; host-doctor; docs). Earlier green run `48940243523` at `66c2e70` (Windows `1055 passed, 13 skipped`; macOS `1050 passed, 18 skipped`; Linux `1049 passed, 19 skipped`; local Windows `1057 passed, 11 skipped`, `1068 collected`), and `48878797674` (`a51475f`) / `48882721600` (`25d931e`) before it, are superseded. |
| Installed version | `25.0.0` (from the tagged tree) |
| Audit start | `2026-12-11` |
| Audit owner | `@verifier` (cannot be the finder of a P0/P1) |
| Evidence root | `docs/v25/findings/` — 13 per-domain packages (the release gate's input) plus 25 `reverify*.json` verification artifacts, of which the scorer skips 23 |

## Domain coverage

| Domain | Questions | P0 | P1 | P2 | Answered | Passed | Open P0/P1 | Owner |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| ARCH | 8 | 4 | 3 | 1 | 8 | 7 | 0 | architect |
| INS | 8 | 4 | 3 | 1 | 8 | 8 | 0 | install-matrix |
| COLD | 8 | 6 | 2 | 0 | 8 | 8 | 0 | lifecycle |
| LIFE | 8 | 7 | 1 | 0 | 8 | 8 | 0 | lifecycle |
| SCALE | 8 | 3 | 4 | 1 | 8 | 8 | 0 | concurrency |
| DATA | 8 | 7 | 1 | 0 | 8 | 8 | 0 | storage-recovery |
| SEC | 8 | 6 | 2 | 0 | 8 | 8 | 0 | security |
| GIT | 8 | 4 | 3 | 1 | 8 | 8 | 0 | worktree-git |
| API | 8 | 3 | 5 | 0 | 8 | 8 | 0 | board-api |
| UI | 7 | 1 | 4 | 2 | 7 | 7 | 0 | desktop-ui |
| OS | 8 | 1 | 6 | 1 | 8 | 7 | 0 | cross-platform |
| MKT | 7 | 3 | 3 | 1 | 7 | 7 | 0 | marketplace |
| OPS | 7 | 2 | 4 | 1 | 7 | 7 | 0 | operations |
| **Total** | **101** | **51** | **41** | **9** | **101** | **99** | **0** | — |

`Passed` and `Open P0/P1` are the **release-gate view**, recomputed from the 13 final packages
exactly as `docs/v25/release-gate.md` runs them
(`records=101 passed=99 unresolved=2 blockers=0 accepted_exceptions=1`, exit `0`). OS-02 is not
passed and is not closed: it is an **accepted P1 exception** (see “Signed exceptions” below), which
is why the OS domain shows 7/8 passed and 0 open P0/P1 in the same row.
**Answered** = a package or verifier observation exists. A question counts as passed only when every
scored record for it is `PASS`. **Open P0/P1** is the unresolved set at the severity the gate applies,
`max(bank.severity, finding.severity)`, *after* a valid signed exception moves a row out of the
blocker set. `ARCH-08` remains a P2 non-blocking FAIL, and INS-03/INS-06/INS-08 were re-issued PASS in
`final-ins.json`. The `P0/P1/P2` columns are the
question bank's planned severities and sum to `101` (`51/41/9`).

Scoring the **whole** `docs/v25/findings/` directory instead — which still holds superseded auditor
packages plus every `reverify*.json` — reports `records=213 passed=53 unresolved=53 blockers=46`,
exit `1`: it scores audit packages that were never rewritten after their fix, and it skips 23 of the
25 verification artifacts (the other two, `reverify4-ops.json` and `reverify5-ops.json`, load as
ordinary packages). That number is deliberately not the release number.

## Blocker register

`scripts/audit_score.py` over the 13 final packages exits **`0`** on
`records=101 passed=99 unresolved=2 blockers=0 accepted_exceptions=1`: there is **no blocking row**.
The one row that would block on evidence alone is OS-02 (**P1**, `UNVERIFIED`), covered by the signed
P1 exception below; `ARCH-08` is a P2 FAIL and is non-blocking by severity. INS-03, INS-06 and INS-08
are PASS in `final-ins.json` at `8c2d2df`. Every other row in the table further down is kept as
history: its "Re-audit" column is the last verifier verdict, and a `PASS`/`PASS_WITH_RESIDUALS` row no
longer blocks the gate.

| Question | Effective severity | Finding | Gate status |
|---|---|---|---|
| OS-02 | **P1** `UNVERIFIED` / **ACCEPTED EXCEPTION** | APFS case-collision and TCC-protected path probes: APFS measured in CI, TCC unmeasurable on a hosted runner | Non-blocking under `docs/v25/exceptions.yaml`, expires `2027-03-12` |
| ARCH-08 | P2 `FAIL` | dead helpers and a no-op compatibility stub | Non-blocking (P2) |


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
| GIT-02 | P0 | worktree-isolated coder can commit/check out source into `project_root` with `git -C <root>`, bypassing the merge queue | worktree-git | fixed in `a73f05a` | **PASS** `final-git5.json` @`5686206` — 8/8 GIT questions; variable, command-substitution, grouping, stdin and opaque-shell forms block for lane and docs-clamped callers |
| GIT-04 | P1 | lane commits bypass hooks (`--no-verify`); worker worktrees get uninitialised submodules | worktree-git | fixed in `6614c3a` | **PASS** `reverify-git.json` |
| GIT-07 | P0 | verified close returns `ok:true` while zero verified work landed; merge result is discarded | worktree-git | fixed in `6614c3a` | **PASS** `reverify-git.json` |
| GIT-08 | P2 | stale `.git/index.lock` permanently blocks integration; cleanup never detects or repairs it | worktree-git | fixed in `6614c3a` | **PASS** `reverify-git.json` |
| API-02 | P2 | `/state` and `/telemetry` silently root-fallback unknown/foreign scope ids | board-api | fixed in `6614c3a` | **PASS** `reverify-api.json` |
| API-03 | P1 | WS admits `Origin: null` then binds any claimed viewer | board-api | fixed in `6614c3a` | **PASS** `reverify-api.json` |
| API-06 | P2 | error envelopes are untyped: 19/21 omit `error_code`, many refusals return 200 | board-api | fixed in `35620dd` | **PASS** `reverify3-core.json` @`3857258` — 405 is a typed `method_not_allowed` with `Allow`, unknown routes typed 404, artifact/attachment/replay/transcript typed; HEAD supported on safe reads in `a73f05a` |
| API-07 | P2 | rate limiting misses mutations and most reads; rotating claimed viewer bypasses it | board-api | fixed in `6614c3a` | **PASS** `reverify-api.json` |
| API-08 | P1 | `/replay` applies one seq to per-root message `board_seq` and DB-global event seq | board-api | fixed in `6614c3a` | **PASS** `reverify-api.json` |
| UI-03 | P1 | WS/SSE fallback is invisible and a first-load `/state` failure collapses the cockpit to nothing | desktop-ui | fixed in `a73f05a` | **PASS** `reverify4-ui.json` @`68b43b7` — error+reason+Retry, loading chip, silent no-room, offline keeps last payload |
| UI-06 | P2 | transcripts and member grids are unvirtualized; “Load older” bypasses the 1200-item cap | desktop-ui | fixed in `a73f05a` | **PASS** `reverify4-ui.json` @`68b43b7` — 1200-item cap on older/live merges; 120-cell member window with Show more |
| UI-07 | P1 | no host/plugin or API-version negotiation; a mismatched gateway renders a silently degraded cockpit | desktop-ui | fixed in `a73f05a` | **PASS** `reverify5-ui.json` @`6217c3c` — plugin_version 23.9.9/25.0.0 banner, silent matching 24.0.0, v:3 skeletal partial, v:99, persistence; built bundle probe 23/23 |
| OS-01 | P2 | junctioned worktree root turns every Windows lane write into a false “worktree-isolated” block (spellings normalise) | cross-platform | fixed in `a73f05a` | **PASS** `reverify4-git-os.json` @`68b43b7` — junction-in worktree allows, escape/plain/`..` block |
| OS-02 | P1 | macOS case-insensitive APFS and TCC-protected paths unmeasured; claim/glob keys case-sensitive on every POSIX host | cross-platform | accepted exception `ab49424` (no code wave) | **UNVERIFIED / ACCEPTED EXCEPTION** `final-os7.json` @`a569ae3` + `docs/v25/exceptions.yaml` @`ab49424` — APFS case-collision measured in CI on the real boot volume, TCC refusal unmeasurable on a hosted runner; signed P1 (owner `repository owner`, accepted `2026-12-12`, expires `2027-03-12`), non-blocking, returns to a blocker on expiry |
| OS-03 | P1 | read-only home raises a raw traceback with a fail-open hook; a symlinked worktree root blocks every write on Linux | cross-platform | fixed in `a73f05a` | **PASS_WITH_RESIDUALS** `reverify4-os-install.json` @`68b43b7` — typed install/read-only/ACL errors; hook fail-open residual remains P2 |
| OS-04 | P1 | UTF-8 BOM before the first `plugins:` key appends a second plugins block and drops other enabled plugins | cross-platform | fixed in `a73f05a` | **PASS** `reverify4-os-install.json` @`68b43b7` — one block, BOM/EOL/comments preserved, duplicate refused |
| OS-05 | P1 | lane processes are never registered, so cancel/shutdown kill nothing and detached children survive as “success” | cross-platform | fixed in `6217c3c` | **PASS_WITH_RESIDUALS** `reverify4-os-install.json` + CI `48803865663` @`6217c3c` — production lease registers/kills tree, macOS/Linux suite green after ps/zombie/own-group fixes; P3 attribution residual |
| OS-07 | P1 | cmd/PowerShell verbs (`rd`, `move`, `copy`, `md`, `attrib`, `ri`, `mi`, `sc`) are not classified mutating; Windows lanes escape POSIX-equivalent confinement | cross-platform | fixed in `a73f05a` | **PASS** `final-os7.json` @`a569ae3` — 80/80 wrapped opaque rows block, 168/168 adversarial rows block, in-lane/read-only controls preserved; P2 residual: a code-only `powershell -EncodedCommand` payload is allowed; P3 residuals: one `cmd /c "for …"` in-lane over-block and no wrapper-specific regression test |
| MKT-04 | P1 | no CI run on the candidate, and the doctor gate is skipped on stock runners | marketplace | fixed in `6217c3c` | **PASS** `final-mkt4.json` @`a51475f` — CI run `48878797674` green on all five jobs; host-doctor runs the installed tree and rejects a broken manifest |
| MKT-05 | P1 | release status, CI history and test counts contradict each other; support matrix is 29 commits stale | marketplace | fixed in `f3ce174` | **PASS** `final-mkt7.json` @`f3ce174` — support matrix, checklist and ledger agree on WSL2, both live scenarios and the locked-file upgrade; no FAIL artifact is cited as PASS |
| MKT-06 | P1 | documented contributor setup cannot collect the test suite (8 `ModuleNotFoundError`) | marketplace | fixed in `6217c3c` | **PASS** `final-mkt4.json` @`a51475f` — fresh documented venv collects 957 tests, suite 953 passed / 4 skipped |
| MKT-07 | P2 | no issue or PR templates and no code of conduct; advisory channel unverified | marketplace | fixed in `a73f05a` | **PASS** templates/CoC present; advisory disabled state documented in SECURITY.md |
| OPS-01 | P1 | missing PyYAML makes `install.py` exit with a raw `ModuleNotFoundError` traceback | operations | fixed in `a73f05a` | **PASS** `reverify5-ops.json` @`6217c3c` — exit 2 typed DEPENDENCY_MISSING, names PyYAML/pip, no traceback, target never created |
| OPS-02 | P2 | swarm log records have no scope/session correlation field; 141 of 172 calls omit any scope token | operations | fixed in `a73f05a` | **PASS** `reverify5-ops.json` @`6217c3c` — scope/session/swarm correlation on every plugin record |
| OPS-04 | P1 | no upgrade/rollback procedure or previous-version drill; upgrade is marked unverified | operations | fixed in `6217c3c` | **PASS_WITH_RESIDUALS** `reverify5-ops.json` @`6217c3c` — env fallback, local-tree drill, schema refusal; existing pre-v24 tags still lack `--verify`/pre-seeded config, documented in ROLLBACK.md |
| OPS-05 | P2 | no support-bundle script or documented recipe to collect redacted diagnostics | operations | fixed in `a73f05a` | **PASS** `reverify4-ops.json` @`68b43b7` — redacted zip; secrets/paths/identity removed |
| OPS-06 | P1 | watchdog health is computed but never surfaced; a stalled supervisor is silent and no guide lists manual recovery | operations | fixed in `a73f05a` | **PASS** `reverify4-ops.json` @`68b43b7` — health consumed by status; closing-only partitions swept at boot/tick |
| OPS-07 | P1 | uninstall has no live-process check; a held file leaves a partial tree with the plugin already disabled | operations | fixed in `a73f05a` | **PASS** `reverify4-ops.json` @`68b43b7` — live pid exit 4, held file exit 3, zero mutations, siblings preserved, re-run converges |

## Review blockers (six lenses)

| ID | Severity | Finding | Status |
|---|---|---|---|
| REV-GOV-VERIFY | P0 | verifier self-PASS / coordinator step-skip / one PASS for many steps | fixed in `35620dd`; **PASS** `reverify3-core.json` GOV-01/GOV-03 (P3 residual R2: a forced close over a failed writer names no step) |
| REV-TIER3 | P0 | Tier-3 self-approval via `hive_scope(approval_resolve)` | fixed in `35620dd`; **PASS**; not re-run at `3857258` (governance/auth code unchanged) |
| REV-UX | P0 | no five-minute first-run path | fixed in `35620dd`; **PASS** `reverify3-core.json` UX-01/02/03 (P3 residual R3: README/ledger SHA prose) |
| REV-GIT | P0 | `git -C`/env/shell worktree escape | fixed in `a73f05a`; **PASS** `reverify4-git-os.json` — exact eval/subshell alias bodies blocked for both roles; env/wrappers/scripts/POSIX hook hold |
| REV-GIT-ALIAS | P0 | `-c` shell alias whose body is not a literal `git` + lane-authored script dispatch bypass guard and latch | **PASS** `reverify4-git-os.json` — eval/subshell bodies block; script dispatch allowed but arms the latch; in-worktree/docs-only aliases still allowed |
| REV-UX-STATUS | P1 | `/swarm status` digest ignores authoritative board `needs_you` | **PASS** `reverify3-core.json` UX-02 — reads the same awaiting block |
| REV-GOV-SKIP | P2 | agent force-close payload omits `skipped_writers`; skip on done step is a no-op | **PASS** `reverify3-core.json` GOV-02 — skip on a done step is an honest no-op and cannot launder a writer past the gate |
| REV-API-405 | P2 | 405/unmatched still FastAPI `{detail}` | **PASS** `reverify3-core.json` API-06 — typed `method_not_allowed` + `Allow`; P3 residual R4: HEAD/OPTIONS answer 405 |
| REV-CLOSE | P0 | close reports verified with zero landed work | fixed in `6614c3a`; reverify **PASS** |
| REV-AUDIT | P0 | audit-chain truncation verifies green | fixed in `6614c3a`; reverify **PASS_WITH_RESIDUALS** |
| REV-DEPTH | P1 | depth-4 helpers / verifier write ban | fixed in `35620dd`; **PASS** (children_max has two input sources — info R5) |
| REV-RELIABILITY | P1 | stuck closing, cross-process liveness, nudge delivery, watchdog supervisor, cancellation, generation fence | **PASS** `reverify3-core.json` REL-01..05; P3 residual R1: stuck-closing recovery has no boot/watchdog caller |
| REV-CAPACITY | P1 | logical slot governor not yet wired into `hive_spawn` | **PASS** `reverify3-capacity-scrub.json` — wired into `hive_spawn` (queue/reserve/preempt), 3 P3 residuals |

**Re-verified at `3857258`:** `reverify3-core.json` — 14/14 core clauses PASS across 57 independent probes plus 71 repository tests on a frozen `git archive` export (governance, typed API errors, board `needs_you`, cross-process liveness, nudge, watchdog, cancel, generation fence). `reverify3-capacity-scrub.json` — PASS (unconfigured-by-default profile, configured ladder, queue/reserve/preempt, 54 capacity tests; 3 P3 residuals). `reverify3-git-escalation.json` — FAIL: 90 GIT checks + 49 escalation checks; only eval/subshell `-c` alias bodies escaped (fixed after).

**Re-verified at `68b43b7` / `6217c3c`:** `reverify4-git-os.json` — PASS (16/16: eval/subshell alias bodies block both roles; cmd/PowerShell verbs block outside lane; junction containment). `reverify4-os-install.json` — OS-05/04/03 PASS_WITH_RESIDUALS. `reverify5-ui.json` — all UI-07/03/06 clauses PASS on the built bundle (plugin skew 23.9.9/25.0.0, silent 24.0.0, v:3 skeletal, 1200-item cap, 120-cell window). `reverify5-ops.json` — OPS-01/02/05/06/07 PASS; OPS-04 PASS_WITH_RESIDUALS (pre-v24 tags lack `--verify`/pre-seeded config; documented). `final-mkt7.json` — all MKT-01..07 PASS at `f3ce174`; support matrix, checklist and ledger agree. CI run `48882721600` at `25d931e` is green on Windows, macOS, Linux, host-doctor and docs. Earlier: ARCH-01/02/06/07, SEC-01/02/03, LIFE-01/05/07 PASS on `b20c185`; COLD-03/05/08 on `5e78998`; GIT-04/07/08, DATA-06/07, API-02/03/07/08 on `9b23b4e`.

Blocking findings: **none**. OS-02 (P1, `UNVERIFIED`) is the only row that would block on evidence
alone, and it is covered by the signed P1 exception below — non-blocking while the exception is
unexpired, blocking again the day after `2027-03-12`. INS-03 (bank P0), INS-06
(bank P1) and INS-08 (bank P1) were re-issued PASS in `final-ins.json` at `8c2d2df`; the scorer uses
`max(bank.severity, finding.severity)` (`scripts/audit_score.py`), so a future downgrade cannot
hide and a P1 exception can never cover a P0. Non-blocking finding still recorded as `FAIL`: ARCH-08
(P2 dead helpers). Resolved with residuals,
not blockers: UI-06,
OS-01, OS-03, OS-05, OPS-02, OPS-04, OPS-05, SCALE-04, DATA-07, MKT-07. LIFE-05 was fixed and
re-verified PASS; its residual is signature-based idempotency (edited summary/files can append).

## CI evidence

**Current:** `d13d2d5` is the tagged release commit (`v25.0.0`) on `v25-production-readiness`; GitHub
Actions run [48961535052](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/48961535052) is
**green on all five jobs** — windows-latest (`1093 passed, 19 skipped`), macos-latest (`1088 passed,
24 skipped`), ubuntu-latest (`1087 passed, 25 skipped`), host-doctor, and docs consistency. The
previous green run [48940243523](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/48940243523) at
`66c2e70` recorded windows-latest `1055 passed, 13 skipped`, macos-latest `1050 passed, 18 skipped`,
ubuntu-latest `1049 passed, 19 skipped`, with local Windows `1057 passed, 11 skipped` (`1068
collected`). The earlier runs [48878797674](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/48878797674)
at `a51475f` (Windows `949 passed, 8 skipped`; macOS/Linux `941 passed, 16 skipped`) and
[48882721600](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/48882721600) at `25d931e` were
green on the same five jobs but are superseded; their counts describe those SHAs.

Earlier: `5e931e8` pushed to `v25-production-readiness`; run [48718007883](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/48718007883) was green on all three OSes (Python 3.11). Local proof: Windows 433 passed / 3 skipped; Linux 426 passed / 10 skipped; desktop SSR all checks passed.

CI fixes were real cross-platform defects, not only workflow ordering:
- pre-LLM hooks opened write connections and ran schema migration; now read-only.
- `bus.connect()` evicted and closed a pooled connection another caller still held; eviction no longer closes it.
- blob cleanup closed every pooled connection for a partition; now excludes the active connection and the caller's thread.
- installer/uninstaller lock simulation and MSYS path semantics are Windows-only; POSIX skips them.
- the namespace gate treated a missing antigravity bridge as failure; now verifies `hive_*` namespacing and skips the optional bridge.
- error redaction now includes temp roots (`/tmp`, `TMPDIR`, `TEMP`, `TMP`), not only Windows home paths.

No CI run exists on the original audit candidate `3857258`: `marketplace.json` MKT-04 (P1) records that
the workflow matrix was defined but never ran for that SHA. The tag's run is `48961535052` at
`d13d2d5` (all five jobs); it is evidence for the release commit, not for `3857258`.

## Signed exceptions (P1 only)

The machine-readable register is [`exceptions.yaml`](exceptions.yaml); `scripts/audit_score.py` reads
it by default (`--exceptions PATH`) and prints `accepted_exceptions=N`. This table is the human copy —
keep the two in step.

| Question | Reason | Owner | Accepted | Expiry | Compensating control |
|---|---|---|---|---|---|
| OS-02 | GitHub-hosted macOS pre-grants Full Disk Access to `/bin/bash` and the runner agent chain (`actions/runner-images` `configure-tccdb-macos.sh`), so no protected path can refuse a job: run `48946794085` reports all six candidates `readable` and the darwin oracle skips with its per-candidate classification. A real TCC denial needs a Mac whose process was never granted FDA, and none was reachable before the release date. The APFS half is measured in CI and is not excepted. | `repository owner` | `2026-12-12` | `2027-03-12` | (1) APFS CI probe on the real case-insensitive boot volume (`test_v25_claim_case_folding.py::test_real_macos_volume_is_probed`) plus the case-sensitive override contract test; (2) typed TCC fail-closed tests (`test_v25_macos_tcc_paths.py`: classifier, `EPERM`/`EACCES`/absent/readable envelope, installer `HOME_NOT_WRITABLE`) pinned on every OS; (3) manual run of `packages/plugin/tests/test_v25_macos_tcc_paths.py` on a non-FDA Mac before the next release, per [`os02-tcc-exception.md`](os02-tcc-exception.md); (4) support matrix marks macOS supported with TCC best-effort/known limitation. |

No P0 exception is allowed. A P1 exception without an expiry is not an exception; it is a release lie.
An exception never turns a non-PASS row into a PASS: the row keeps its verdict, stays in
`unresolved`, and only leaves `blockers`. The gate refuses (exit `2`) a file whose policy or entry
claims P0.

## Change log

| Date | SHA | Change |
|---|---|---|
| 2026-12-11 | `7319e11` | Bank, schema, scorer, runbook and plan created; no audit run yet |
| 2026-12-11 | branch `v25-production-readiness` | V25.1 plugin-only fallback implemented (stock-host one-hop prompt + frozen-prompt role-hint delivery); V25.2 splits shipped: `_watchdog/`, `_hub/`, `_policies/` (current maxima on this branch: `947` L, `1,009` L, `643` L); V25.3 real Windows lock + 3-OS CI; V25.4 SEC-01..08 red team; V25.6 marketplace docs; 364 passed / 3 skipped |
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
| 2026-12-11 | `3857258` | UI/OS/MKT/OPS audited: 29 answers, 10 PASS / 18 FAIL / 1 UNVERIFIED. UI 4/7, OS 2/8, MKT 3/7, OPS 1/7. Coverage now 101/101; unresolved P0/P1 = 16 (1 P0 GIT-02, 15 P1), P2/P3 = 9 |
| 2026-12-11 | `3857258` | Reverify3: core 14/14 PASS across 57 probes (governance/API/UX/reliability), capacity PASS (3 P3 residuals), GIT-02 FAIL narrowed to `eval`/subshell `-c` alias bodies (GIT-02c/02d/02f). API-06, REV-GOV-SKIP, REV-UX-STATUS, REV-API-405, REV-RELIABILITY and REV-CAPACITY close |
| 2026-12-11 | `3857258` | Ledger integrated: candidate SHA set, domain table recomputed at that SHA (101 answered, 76 passed, 16 open P0/P1 — the audit-package view; the gate view recorded then was 96 passed / 3 blocking, and the final gate is `passed=99 blockers=0 accepted_exceptions=1`), 19 new blocker rows, `finding.schema.json` accepts 2-letter domains (`^[A-Z]{2,5}-[0-9]{2}$`), `audit_score.py` skips verification artifacts and no longer prints `RESULT: PASS` for invalid records |
| 2026-12-12 | `ab49424` | OS-02 accepted as a signed P1 exception (owner `repository owner`, accepted `2026-12-12`, expires `2027-03-12`): `docs/v25/exceptions.yaml` added and `scripts/audit_score.py` gained `--exceptions` (default that file), `accepted_exceptions=N`, P0 refusal and expiry enforcement. Gate is `records=101 passed=99 unresolved=2 blockers=0 accepted_exceptions=1`, exit `0`; `tests/test_v25_release_exceptions.py` pins accepted/expired/P0/exit-0. macOS stays supported; TCC is best-effort and re-opens as a blocker on expiry |
| 2026-12-12 | `d13d2d5` | Released: version lockstep bumped to `25.0.0` and the annotated tag `v25.0.0` created at `d13d2d5`. CI run `48961535052` green on all five jobs (Windows `1093 passed, 19 skipped`; macOS `1088 passed, 24 skipped`; Linux `1087 passed, 25 skipped`). No GitHub Release and no marketplace listing is published; OS-02 stays an accepted P1 exception until `2027-03-12` and its manual non-FDA Mac checklist remains owed |

