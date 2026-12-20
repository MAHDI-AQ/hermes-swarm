# hermes-swarm v0.31.0 — Implementation Log (Anti-Slop Razor Wave)

## §0 Phase 0 Ground-Truth Autopsy (`v0.30.0`, HEAD `44394e4`, tag `v0.30.0`)

Read-only code autopsy (`code-auditor`), transcript & WSL autopsy (`transcript-auditor`), and Phase 1 insertion-point audit captured against the untouched `v0.30.0` tree and preserved `v30-bench` runs (`v30-matrix-4`, `v30-matrix-6`).

### 0.1 Git & Environment Baseline
- **Repo**: `main...origin/main`, HEAD `44394e4`, tag `v0.30.0` present (untracked: `docs/v30/V30-ALL-REPORTS.md`).
- **WSL2 `hermes-lab`**: online (`Running`); `$HOME/v30-src/hermes-swarm-native` detached at `6604fb4`; configured route: DeepSeek 4.1 Flash (sanitized, no credentials recorded).
- **Windows benchmark artifacts**: `$env:LOCALAPPDATA\hermes\cache\scratch\v30-bench\` (note: not inside repo `scratch/`). `v29-bench/` seeds kept read-only.
- **Guardrail ceiling**: `packages/plugin/_watchdog/service.py` is **1,098 lines** against `SUBMODULE_MAX_LINES = 1100` (`tests/test_v25_watchdog_facade.py:28`) — **2 lines headroom**.

### 0.2 Measured v0.30.0 Matrix Evidence (`orchestration-evidence.json` + `state.db`)

| Archetype | Wall A (s) | Wall B (s) | Score A / B | Arm B Seats / Tools | Arm B `hive_*` (rej) | Verifier tools (target 1-3) | `PrecomputedVerifyBundle` | `gap_s` |
|---|---|---|---|---|---|---|---|---|
| `ar1h SPECPIPE-HO` (`m6`) | 552.6 | 846.6 | 92/92 vs 92/92 | 6 sess / 67 tools | 12 (2) | `verifier-2`: **28** (5 `patch`, 1 `write_file`) | 0/1 | 0.0024 |
| `ar2 DOSSIER20-HO` (`m4`) | 280.6 | 1539.8 | 88/90 vs 89/90 | 15 sess / 516 tools | 118 (35, 29.7%) | `verifier-1..6`: **16,35,21,30,36,47** (sum **185**) | 0/6 | 893.8 |
| `ar3 FUZZYAPP` (`m4`) | 188.2 | 1190.1 | 59/59 vs 59/59 | 4+ sess | — | `verifier-2`: **68** (9 `write_file`, 3 `patch`) | 0/1 | 666.3 |
| `ar4 STATEOPT` (`m6`) | — | — | — | hit `pocket_full` x3 | 32 `hive_*` | **55** (16 `patch`, 6 `write_file`), **45** (3 `write_file`, 2 `patch`) | 0/2 | 1840.3 |

*(Per-seat highlights: `ar1h-B` auto-spawned `spec_test_author` (`researcher`, **300,330** uncached in, **1,067,008** cr, **723.8s**). `ar2-B` `coordinator` ran **105 turns**, **787,297** uncached in, **13,479,168** cr (**50.5%** of cache read), **1,277.5s**, spawning 13 workers across 3 waves.)*

### 0.3 Confirmed Root Causes (Defects a–f)

1. **(a) Zero Python topology admission control**: `_tools/scope.py:1406-1419,1591-1637,1755-1809` trusted `needs_coordinator` verbatim (defaulting `True`), sizing via `estimate_profile` and forcing `first={"name":"coordinator"}`. `outer_loop.py:955-999` also silently promoted Tier-1 scopes mid-flight.
2. **(b) Prompt / schema / hook bloat & tool dump storms**:
   - `HIVE_SCOPE` (`schemas.py:292-386`): **53 properties**, **27 actions**, **3,996 compact chars** (all 9 `PUBLIC_SCHEMAS`: **12,779 compact chars**; canonical JSON **12,789 chars**).
   - Minimal seat packets: `primary.py` **2,918c**, `coordinator.py` root **2,519c** / child **1,891c**, `judge.py` **1,878c**, `worker.py` **944c** (code push-only) / **538c** (non-code). `radix.BASE_SYSTEM_BLOCK`: **8,112c**; `stratum0_block(include_schemas=True)`: **21,068c**.
   - **Worst transcript dumps** were `hive_scope` & `hive_inbox` (0 `pytest -vv` hits): `ar4-B` `hive_scope(close)` **147,351c (143.9 KB)**, `ar3-B` `hive_scope(close)` **73,584c**, `ar1h-B` `hive_scope(close)` **41,070c**, `ar2-B` `hive_scope(resume)` **38,291c**, `ar3-B` `hive_inbox` **24,409c**, `ar1h-B` `hive_inbox` **13,837c**.
   - `_brain/recitation.py:36-40,321-333`: `DEFAULT_RECITATION_INTERVAL_CALLS = 5`, `MAX_PULSE_TOKENS = 160` (literal `[COMPASS & FOCUS PULSE]` count was 0 in `state.db` messages).
3. **(c) Cross-seat tool-list divergence & missing `PrecomputedVerifyBundle`**:
   - `_hooks/pre_llm.py:1439-1460`: `_system_prompt_section` IS sticky per session (no mid-session prompt hash mutation observed in `state.db`).
   - **Real cache break**: `system_prompts` had **7–9 distinct rows** per run across seats (`coder`: 13 tools / 16,419c; `spec_test_author`: 17 / 22,524c; `verifier`: 19 / 24,375c; `Primary`: 19–20 / 34,461–37,552c) via `_runner/hermes_bridge.py:1413-1448`.
   - **0 of 10 verifier sessions** received `PrecomputedVerifyBundle`! Root causes:
     - `packages/plugin/_runner/work_packet.py:2424-2426` filters `judge.review_sections()` to `("Rubric:", "Obligation Falsification", "Cohesion & Operability")`, silently **dropping** `"Precomputed Verify Bundle"`.
     - `outer_loop.py` skipped `_precompute_verifier_bundle` on `_p3_autochain_verifier` (`:1268`), `requires_verdict` verifier (`:2713`), and crash replacement verifier (`:2785`).
   - `PrecomputedVerifyBundle` caps (`parallel_verify.py:89-94`): `MAX_DIFF_CHARS=20_000`, `MAX_STAT_CHARS=4_000`, `MAX_TEST_OUTPUT_CHARS=6_000`, `MAX_PROBE_OUTPUT_CHARS=6_000` (up to 36 KB raw stdout/diff when green).
4. **(d) `@spec_test_author` default ON & zero `pre_tool` verifier caps**:
   - `sync_baton.py:1298-1300` -> `parallel_verify.py:491-518` unconditionally spawned `@spec_test_author` whenever `concrete` spec evidence existed and `1 <= len(builders) <= 2` (`ar1h-B`: 300k uncached in, 723.8s!).
   - `_hooks/pre_tool.py` had **zero** read-only write block and **zero** `max_tool_calls` enforcement for `@verifier` / `@spec_test_author`. Verifiers edited production code directly on `ar1h`, `ar3`, and `ar4`.
5. **(e) `300s` wait-slice `"timeout"`, no Primary polling lock & `resumption_idle_gap_s` split-seat bug**:
   - `sync_baton.py:63,1030-1043,1289-1319`: `_SYNC_WAIT_SLICE_S = 300.0` returned `status="timeout"` on internal host-safe slices.
   - `_hooks/pre_tool.py` had **zero** Primary polling lock during active `wait=True` baton runs (only coordinator shell sleep-poll at `:4030-4033`).
   - `finops_forensics.py:943-973,1012-1067` + `orchestration-evidence.json` double-emitted Primary (active row `gap=0`, plus zero-active row holding **300s wait-slice durations**: `ar3=628.7s`, `ar4=1,759.7s`, `ar2=138.5s`). Actual Primary initial think time was only **5.9–9.9s** — NOT long thinking turns.
6. **(f) `.swarm/` deliverable pollution on ALL 4 Arm B matrix runs**:
   - `ar1h-B` & `ar3-B`: **10 entries** (`.swarm/close_hooks/sw-*.json` + `.swarm/wiki/*.md`).
   - `ar2-B` & `ar4-B`: **17 entries** (same + `.swarm/brain/{HANDOVER.md,NORTH_STAR.md,domains/general/BRIEF.md,ledger.json}`).
   - Writers: `_brain/layout.py:56,465-480,540-582`, `_hooks/live_wiring.py:805`, `_spaces/wiki.py:393-404`, `_runner/outer_loop.py:856,916,926,1737,1754-1756`, `_runner/spawn.py:320`, `_devops/container_lease.py:421`.

### 0.4 Guard Tests Tracked for Phase 1
- Schema budgets/counts: `test_v27_wave32_cold_chat_diet.py:34-66,114-166`, `test_schemas_namespaces_v7.py:52,70-75,103-124`, `test_v90_google_craft.py:180,190,213`.
- Radix >=90%: `test_v28_19_radix_prefix_caching.py:130-134,248-259,362-383`, `test_v30_pod_b_parallel_verify.py:682`, `swarmbench/scenarios/s40_radix_prefix_sharing.py`.
- Watchdog ceiling: `test_v25_watchdog_facade.py:28` (`_watchdog/service.py` = 1,098 / 1,100).
- `sync_baton` wait-slice status: `test_v30_pod_a_sync_baton.py:628,644`.
- Doc truth gate: `scripts/verify_doc_truth.py` -> `docs/ARCHITECTURE.md` §2.
- `.swarm/` assertions: 29 test files (preserve when `<project>/.swarm` pre-exists or `in_repo_state=True`).
