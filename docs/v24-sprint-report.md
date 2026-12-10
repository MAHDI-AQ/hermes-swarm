# hermes-swarm v24.0.0 — Sprint Completion Report

> **Candidate:** code `5fdd85445132c878a72a3a3b6bef74a5a6e73f52` · docs tip `f8df0a0` · branch `v24-production-hardening`
> **Remote:** `github.com/MAHDI-AQ/hermes-swarm` — `master` and `v24-production-hardening` both at the docs tip
> **Date:** 2026-12-11 · **Scope:** Waves 0–5 of the 2026-12-10 architecture consultation
> **Verdict:** `WORKING` for source, gate, build, install, and push. Two rows remain `UNVERIFIED`: a real multi-agent swarm run, and a real locked-file Windows upgrade.

This report replaces the earlier vague sprint summary. It names what shipped, what was measured, what is still wrong, and what was not exercised.

---

## 1. Claim ladder

| Row | State | Evidence |
|---|---|---|
| Source complete | **YES** | 167 files committed in `5fdd854`; working tree clean; `master` fast-forwarded from v21 (`381a738`) to `5fdd854` and pushed |
| Gate complete | **YES** | `pytest packages/plugin/tests -q` → **315 passed, 2 skipped, 0 failed** (317 collected), 86.76 s |
| Built | **YES** | `node packages/desktop/build.mjs` → v24.0.0, 22 modules, 23,067 L, 984,860 bytes, `node --check OK` |
| Desktop contract | **YES** | `surface.test.mjs` ALL CHECKS PASSED; `browser_verify.mjs` EN + AR RTL, 5 tabs × 3 widths, 0 overflow / console / page errors |
| Live transport | **YES** | `live_gateway_e2e.py` 2 passed: real `uvicorn` HTTP+WS+SSE and compiled `plugin.js` mounted in Chromium |
| Namespace disjoint | **YES** | `check_tool_namespaces.py` → 9 + 7 tools, intersection `[]`, 0 collisions |
| Installed | **YES** | `install.py` staged+swapped 119 plugin + 2 desktop + 8 skill files; `hermes plugins doctor` → 24.0.0, 9 tools, 18 hooks |
| Install parity | **YES** | `install.py --verify` → OK, version 24.0.0, 129 files, skills `[swarm, swarm-cooperation]` |
| Pushed | **YES** | `origin/master` = `origin/v24-production-hardening` = `5fdd854` |
| Live multi-agent behavior | **UNVERIFIED** | No swarm was run in this session (explicit "no swarm" instruction) |
| Real locked-file upgrade | **UNVERIFIED** | Installer `PermissionError` path tested with simulated `os.rename`/`os.replace` failures, not a real Electron file handle |

---

## 2. What was actually built

### Wave 0 — P0 correctness, security, lifecycle, worktrees, direct tools

- **Teammate tools are direct.** Permitted `hive_*` schemas are promoted into `child.tools` / `child.valid_tool_names` in `_runner/hermes_bridge.py` and `_runner/spawn.py`, with the frozen tool-snapshot generation so compaction cannot re-defer them. The old prose workaround was deleted.
- **Worktree data loss closed.** `_runner/worktrees_handback.py` stores deliverables in CAS only; the `shutil.copy2` mirror onto `project_root` is gone. `_runner/worktrees_git.py` unlinks NTFS junctions before removal, serializes mutations under a per-`git_common_dir` lock, stages a filtered path list, asserts `git commit` return code, and lands the verified `integrate` branch with fast-forward/3-way apply.
- **Lifecycle truth.** Clean close keeps members `dormant`/`standby` (never clobbers to `retired`); `park_close` retains claims for an open step; `roster_revive` warm-revives compatible retirees without duplicate ghost rows; `step_reassign_warm` no longer pre-marks `active`.
- **Security.** Tier-3 `approval_resolve` is root-human-only; `approval_has_valid(consume=True)` makes approvals single-use; `_on_post_approval_response` persists decisions; per-segment matching covers `# swarm/`, trailing `localhost`, `curl -d/-F`, PowerShell `-EncodedCommand`, and `execute_code` subprocess AST; oracle-amendment SQL and the builder-role list are repaired; judge scratch is decoupled from `review_paths`.
- **Broken public actions repaired.** `hive_task(reparent)` passes `depends_on=`; `hive_scope(fork)` reads `events.seq`; `max_epochs=0` renders "unlimited"; `step_cancel` returns the persisted status and stops an active runner; `verdict_record` accepts `critic`.
- **Tree-wide behavior.** Child-pod close wakes the parent `@coordinator` (not Primary); root QA aggregates descendants; sibling-pod claims overlap; coordinator lookup is consistently latest-first; `@parent` posts and tree artifact reads are allowed.
- **Opt-in hardening.** Synthetic user frames (`[ASYNC DELEGATION…]`, compaction, internal notifications) are ignored; `/swarm off` disarms; casual "using swarm" no longer arms.

### Wave 1 — scale engine and cold-session cost

- `_bus/pool.py`: `WeakKeyDictionary` connection locks; schema verification cached per `(ino, ctime_ns, schema_version)`; no `table_info` on warm opens.
- `store_schema.py`: `scope_counters` (O(1) `board_seq`, no `MAX()` join), `runtime_kv` (durable AIMD, bounces, pending wake payloads, edge loops), `idx_audit_actor_ts`.
- `_bus/blobs.py`: hourly `retention_pass` (closed partitions, orphan CAS, audit chain preserved) invoked by `watchdog.py`; passive WAL checkpoint above 16 MiB; no live `TRUNCATE` on session end.
- `_hooks/telemetry_budget.py`: in-RAM budget cache + 1.0 s coalesced flush for cost/tokens/spans.
- `_runner/wake_steer.py` / `wait_member.py`: event-driven `hive_wake(wait)`; durable wake text survives restart; no 350 ms four-query loop.
- `_guard/shell_lex.py` / `python_ast.py` / `js_scan.py`: cross-OS tokenizer; Windows backslash paths no longer false-block; JS bracket access and piped-stdin mutation detected.

### Wave 2 — schema, board, transport

- `schemas.py`: all actively handled params exposed; `workers[].role` enum; ≤4,600-token budget; handler-parity lint now scans `_tools/*`.
- Auto-compact `hive_scope(status)`, `hive_inbox`, `hive_artifact(fetch)`; cross-scope `@parent` and tree artifact reads.
- `_board/watermarks.py` + `projection.py`: single-roundtrip per-table watermark cache and `_SLICE_CACHE`; incremental `audit_verify` is O(delta) on `/state`; full verify remains on `GET /audit/verify`.
- `_board/graph_timeline.py` + `dashboard/routes_read.py`: Kahn topological sort, dict-shaped deps, `tip_session_id`, `span.*` child spans, `state.db` filtered to room sessions.
- `dashboard/ws_transport.py`: fine-grained slices (`steps`, `claims`, `artifacts`, `governance`, `scopes`) so telemetry ticks no longer resend members/overview.
- `event_hub.py`: `live_state.json` cross-process sidecar; active liveness decoupled from text-buffer caps (no 128-session cliff).

### Wave 3 — facade-preserving decomposition

Facades: `bus.py` 20 L, `tools.py` 70 L, `hooks.py` 57 L, `intent_guard.py` 31 L, `runtime_state.py` 42 L, `loop_driver.py` 62 L, `board_state.py` 77 L, `dashboard/plugin_api.py` 155 L.

Subpackages: `_bus/` 17 modules, `_tools/` 13, `_hooks/` 16, `_guard/` 8, `_runner/` 15, `_board/` 14, `dashboard/` 7.

Each facade installs a `ModuleType` subclass in place so attribute reads forward and `monkeypatch.setattr` propagates to the owning submodule. `RuntimeState` is a singleton in `sys.modules["_hermes_swarm_shared_runtime_v24"]`; scalar globals are real descriptors, not copies. Largest module fell from 9,103 L to 1,816 L.

**Resume defects found and fixed (5):**

| ID | Failure | Fix |
|---|---|---|
| SEAM-1 | `_tools/common.py` did `from . import runtime_state`; inside `_tools` that resolves to `_tools.runtime_state`, fails, and is swallowed. Config fell back to defaults (`default_epoch_cap=10`, `qa_gate_mode=strict`). | Lazy parent-package resolution via `_import_parent_sibling`. |
| SEAM-2 | `_tools/scope_lifecycle.py` did `from . import watchdog`; same failure made `_ensure_watchdog_started` a silent no-op. | Parent-package resolution. |
| SEAM-3 | Facade decomposition made `db_fn.__module__ != bus.__name__` always true, so `watchdog._sweep_once_from_disk` treated the legacy base DB as test-patched and swept it. | Sweep the base DB only on explicit `HERMES_SWARM_DB_PATH`; skip it in lineage. |
| SEAM-4 | Schema-parity lint read only the 70-line `tools.py` facade. | Scan `tools.py` + `_tools/*.py`; same for the source-hygiene test. |
| SEAM-5 | `/flamegraph?scope_id=all` returned 404 while `/state` and `/telemetry` normalized it. | Normalize `all` → root in `_open_ro_board_room`; regression test added. |

### Wave 4 — desktop, RTL, live E2E

- `build.mjs`: version injected from `.hermes-package.json`, `node --check`, duplicate top-level symbol check; 22 modules.
- Mascot split: `03a-mascot-data` (634), `03b-mascot-renderer` (1,727), `03c-mascot-waapi` (801); duplicate grid/color/hash engine removed.
- Tabs split: `07a/b/c`, `09a/b/c`, `10a/b`; every module ≤1,800 L.
- `12-styles.js`: 65 physical directional rules converted to logical properties; technical code/diff/file chips keep `direction: ltr` inside `dir="rtl"`.
- `browser_verify.mjs`: EN + AR pass for all 5 tabs at 340/760/1200 px, `--mute-audio`, guaranteed process-tree kill.
- `live_gateway_e2e.py` + `live_e2e.mjs`: real ephemeral `uvicorn`, real router, real SQLite, real `EVENT_HUB`, compiled `plugin.js` in Chromium; verifies WS `ready→hello→patch`, `lane_delta`, `/say`, `/transcript`, `/flamegraph`, `/replay`, `/fork`, `/artifact`, `/audit/verify`, SSE.

### Wave 5 — installer and docs

- `scripts/install.py`: unified `hermes_home()`; atomic sibling staging + directory swap; Windows lock fallback copies to `<file>.new-<pid>` then `os.replace` without pre-deleting unlocked files; returns exit 3 (`PARTIAL_LOCKED`) with the locked file list; writes `.install-manifest.json` with SHA-256 per file; `--verify` checks manifest, repo↔install byte parity, `allow_gateway_injection: true`, version lockstep, namespace disjointness, and imports; comment-preserving YAML patch with backup rollback; hardened `--uninstall` clears read-only bits and avoids reparse recursion.
- Version lockstep at **24.0.0** across `plugin.yaml`, `_hooks/state.py`, `_bus/pool.py`, `_board/room_auth.py`, both skills, `.hermes-package.json`, and the rebuilt `plugin.js`.
- Docs: `docs/architecture/00-v24-decomposition-map.md` is authoritative; `ARCHITECTURE.md §2.1` carries the measured v24 inventory; dossiers 01–06 are marked as v23 behavioral baselines with addenda; `CHANGELOG.md` has the 24.0.0 entry; `BOARD-API.md` documents `scope_id=all`.

---

## 3. Metrics

| Metric | v23 baseline | v24 shipped | Direction |
|---|---:|---:|---|
| Backend Python LOC | 57,488 | 67,755 | **+10,267 (+17.9%)** |
| Python modules | 20 | 109 | +89 |
| Largest module | 9,103 (`tools.py`) | 1,816 (`event_hub.py`) | −80% |
| Modules >1,800 L | 4 | 1 | −3 |
| Modules >1,100 L | 8 | 3 | −5 |
| Facades | none | 20–155 L | n/a |
| Desktop source LOC | 24,321 | 23,067 | −1,254 |
| Desktop modules | 14 | 22 | +8 (splits) |
| Collected tests | 240 | 317 | +77 |
| Test result | 240 passed (v23) | 315 passed / 2 skipped / 0 failed | green |
| API / schema version | 3 / 8 | 3 / 8 | unchanged |
| `hive_*` + `swarm_*` collisions | 0 | 0 | unchanged |

The consultation projected a **net −8,500 LOC**. The measured result is **+10,267**. The delta is real: facade installers, explicit export tables, per-module headers, and compatibility shims cost more than the monolith boilerplate they replaced. Maintaining eight facades and 90 small modules is easier to reason about and test, but it is not a LOC reduction. This is documented in `docs/ARCHITECTURE.md §2.1` and the changelog.

---

## 4. What is better

1. **Blast radius.** The largest file a change can touch fell 80%. Import cycles are gone.
2. **Worktree safety.** Failed, cancelled, and conflicting lanes can no longer copy files onto `project_root`; merges serialize; junction targets survive cleanup.
3. **Teammate tool access.** No more `tool_search` → `tool_describe` → `tool_call` detour for `hive_*`; tools survive compaction.
4. **Security gates.** Autonomous Tier-3 approval is closed; approvals are single-use; local artifact reads are confined; Windows reparse points are checked.
5. **Scale path.** O(1) board sequence, schema cache, durable control state, 1 s batched budget flushes, event-driven waits, retention in the watchdog.
6. **Transport.** Slice cache, O(1) incremental audit verify, fine-grained WS patches, unified telemetry, working `/flamegraph`.
7. **Install correctness.** Atomic swap, SHA-256 parity, lock-safe fallback, comment-preserving config edits.
8. **Cockpit.** 22 coherent modules, full Arabic RTL pass, live-gateway E2E with zero stubbed API responses.

---

## 5. What is not better, or not done

1. **LOC rose.** See §3. The "net simplification" goal was missed even though coupling fell.
2. **Three modules remain over 1,100 L.** `event_hub.py` 1,816, `watchdog.py` 1,792, `policies.py` 1,446. A W3.4 split was not attempted.
3. **Docs dossiers are baselines, not regenerated.** Dossiers 01–06 describe v23 behavior and line numbers; addenda point to the v24 facade map. They are not a line-by-line rewrite.
4. **The core SDK patch is uncommitted and vulnerable to updates.** Owner Decision #1 authorized a generic `defer="never"` capability. It exists as a working-tree patch in the installed `hermes-agent`:
   - `hermes_cli/plugins_context.py` (+21/−1)
   - `tools/deferral.py` (+76/−13)
   - Total 84 insertions, 13 deletions.
   It is not committed, not upstreamed, and not carried as a patch file in this repo. A Hermes update can overwrite it. This is the one place where "100% plugin-only" is no longer literally true.
5. **No live multi-agent swarm run in this session.** The user said "no swarm". Tests and the live gateway E2E exercise the code paths, but not an actual `@coordinator` team building a task end to end.
6. **Windows lock path not exercised against a real lock.** The installer's lock fallback is tested with monkeypatched `os.rename`/`os.replace` failures.
7. **No human visual review of the cockpit.** Headless Chromium checks overflow, clipping, console errors, and LTR isolation; it does not judge aesthetics.
8. **No commit-level bisect history for the waves.** The v24 changes landed as one release commit because the working tree already contained the aggregated wave edits. The commit message enumerates waves; it is not six independently passing commits.

---

## 6. Git and release receipt

| Ref | SHA | State |
|---|---|---|
| `master` | `5fdd85445132c878a72a3a3b6bef74a5a6e73f52` | pushed to origin |
| `v24-production-hardening` | `5fdd85445132c878a72a3a3b6bef74a5a6e73f52` | pushed to origin |
| `v23-production-hardening` | `87df413` | deleted locally; contained in `master` |
| `v22-hardening` | `d9143f6` | deleted locally; contained in `master` |

The release commit contains 167 files, +85,704 / −66,040 lines. Working tree is clean.

---

## 7. Next actions

1. **Activate the installed build:** new chat for Python tools/hooks; reload Hermes Desktop from the tray for `plugin.js`.
2. **Run one small real swarm** and record the result; this is the only path to turn the "live multi-agent behavior" row green.
3. **Decide the core patch's home:** upstream it, pin it in a hermes-agent fork, or carry `patches/hermes-agent-defer-never.patch` and apply after updates. Do not leave it as an unversioned working-tree edit.
4. **Optional W3.4:** split `event_hub.py`, `watchdog.py`, `policies.py`.
5. **Optional docs pass:** regenerate dossiers 01–06 against the v24 tree.

---

## 8. Whole-plugin artifact

The interactive architecture map is at
`docs/architecture/v24-plugin-map.html` — seven tabs covering the module map, seven execution flows, storage/API surface, security invariants, wave/defect ledger, measured deltas, and this receipt.
