# v27 implementation log

The only place where v27 work is recorded. A row is filled from a command that ran in this tree, or it
stays empty. Wave 1 is recorded from its CI run; Wave 2 is recorded from the local suite result of its
2A/2B segments and stays `in progress` because four of its exit-condition lines have no implementation
yet and no CI run covers it.

Plan, wave definitions and invariants: [`README.md`](README.md) ·
[`docs/consultation/v27.md`](../consultation/v27.md) · [`docs/ROADMAP.md`](../ROADMAP.md).

## Wave status

`Owner` is the lane handle that owns the wave, assigned by `@coordinator` at launch; `unassigned` is the
honest value until then. `Status` is one of `not recorded` (no evidence row yet), `in progress`,
`blocked`, `done`. Files that appear in the working tree without an evidence row do not change a status.

| Wave | Scope | Owner | Files | Tests | CI | Status |
|---|---|---|---|---|---|---|
| **1** | Test-suite acceleration and deterministic foundation (`SIMP-09`, `FRIC-08`, `G4`) | `wave-1` | `packages/plugin/tests/conftest.py`, `packages/plugin/tests/_gitkit.py`, `packages/plugin/tests/test_v27_wave1_test_foundation.py`, `packages/plugin/_runner/worktrees_git.py`, 10 test modules migrated to the golden-repo template | `python -m pytest packages/plugin/tests -q --tb=short` → `1343 passed, 21 skipped in 459.00s` (Windows CI) / `1337 passed, 27 skipped` (Linux) / `1338 passed, 26 skipped` (macOS) | run [49091393606](https://github.com/MAHDI-AQ/hermes-swarm-native/actions/runs/49091393606) @ `2f502a2` — 5/5 jobs success | done |
| **2** | Ground-truth verification and anti-gaming (`VER-01`–`VER-10`, `CTX-08/09`, `PROJ-06/08`, `MOD-10`, `TOPO-05`, `SILENT-03`) | `wave-2a`, `wave-2b` | `packages/plugin/_bus/verification.py`, `_hooks/pre_tool.py`, `_hooks/post_tool.py`, `_runner/spawn.py`, `_runner/work_packet.py`, `_runner/worktrees_git.py`, `_runner/worktrees_handback.py`, `_tools/spawn.py`, `_tools/submit.py`, `tests/test_v27_wave2a_judge_ground_truth.py`, `tests/test_v27_wave2b_ground_truth.py` | `pytest .../test_v27_wave2a_judge_ground_truth.py` → `11 passed`; `pytest .../test_v27_wave2b_ground_truth.py` → `51 passed`; full suite `pytest packages/plugin/tests -q` → `1407 passed, 17 skipped, 2 deselected in 502.35s` (serial) and `1407 passed, 17 skipped in 165.15s` (`-n 4`) | run [49100718766](https://github.com/MAHDI-AQ/hermes-swarm-native/actions/runs/49100718766) @ `4bdf1fe` — 5/5 jobs success (`1405 passed, 21 skipped` Windows, `1400/26` macOS, `1399/27` Linux) | in progress |
| **3** | Agent experience: tools, topology, context, models, friction (`TOOL`, `TOPO`, `PROJ`, `MOD`, `CTX`, `FRIC`) | unassigned | — | — | — | not recorded |
| **4** | Lifecycle integrity, silent bugs, CLI parity, Cockpit (`SILENT`, `LIFE2`, `UX`, `OBS`, `SIMP-03/07`) | unassigned | — | — | — | not recorded |
| **5** | `SwarmBench` 10 → 15, CI gate parity, `v27.0.0` release | unassigned | — | — | — | not recorded |

## How a row is filled

- **Files** — the paths the wave actually changed, relative to the repository root. A path that was
  planned but not touched does not belong here.
- **Tests** — the exact command and its result line (e.g. the `pytest` command and its `N passed, M
  skipped` summary, or `node packages/desktop/tests/surface.test.mjs` → `ALL CHECKS PASSED`). A claimed
  test that has no command in this cell is not evidence.
- **CI** — the run id / URL, the jobs that ran, and their conclusion. `local only` when the wave was
  never pushed.
- **Status** — moves to `done` only when every exit condition in the wave map has a line in the *Wave
  evidence* section below. `blocked` names the blocker and the next action in the same cell.
- Live proof, when a wave claims one, follows the workspace rule: isolated `HERMES_HOME` or a throwaway
  container, no host mutation, torn down afterwards. It is recorded with the commands that produced it.

## Wave evidence

### Wave 1 — test-suite acceleration and deterministic foundation

- [x] `conftest.py` module-global resets audited (`_RUNTIME_CONFIG`, `_KNOWN_COLD_SESSIONS`,
      `_SUSPENDED_SCOPES`, `_ACTIVE_LANES`, `subprocess.Popen` monkeypatch, `_POOL`, `EVENT_HUB`, env)
      — `pytest packages/plugin/tests/test_v27_wave1_test_foundation.py -q` → `13 passed` (each
      polluter/after pair: runtime caches, lane lease + `Popen`, `EVENT_HUB` subscribers, pooled connection)
- [x] Suite passes serially and under `pytest -n auto` with per-worker temp roots — serial
      `python -m pytest packages/plugin/tests -q --tb=short` → `1343 passed, 21 skipped in 459.00s`
      (Windows CI @ `2f502a2`); `python -m pytest packages/plugin/tests -q -n 4` on the Wave 2 tree →
      `1407 passed, 17 skipped in 165.15s` (local Windows, Python 3.12.13)
- [x] Golden git-repository template replaces per-test `git init`/commit subprocesses —
      `test_golden_template_spawns_zero_git_processes_per_copy` (zero git subprocesses per copy)
- [x] `git submodule` probes skipped when `.gitmodules` is absent —
      `test_provision_and_commit_spawn_no_submodule_process_without_gitmodules`,
      `test_ensure_submodules_is_a_pure_noop_without_gitmodules`
- [ ] Full-suite wall time recorded before and after — only the *after* numbers exist (above). No
      pre-Wave-1 full-suite timing was captured on this branch (it was cut from the docs-only `4d85bad`),
      so no speed-up delta is claimed.

Evidence: CI run [49091393606](https://github.com/MAHDI-AQ/hermes-swarm-native/actions/runs/49091393606)
at `2f502a2`, 5/5 jobs success — `windows-latest · python 3.11`: `1343 passed, 21 skipped in 459.00s`;
`ubuntu-latest · python 3.11`: `1337 passed, 27 skipped in 161.87s`; `macos-latest · python 3.11`:
`1338 passed, 26 skipped in 317.40s`; plus `host doctor · ubuntu-latest` and
`docs consistency · ubuntu-latest` green.

### Wave 2 — ground-truth verification and anti-gaming

Landed in two segments: **2A** (`VER-01`, `VER-02`, `VER-06`, `CTX-09`) and **2B** (`VER-03`, `PROJ-08`,
`MOD-10`).

- [x] One shared workspace-binding helper used by cold spawn, warm reassignment, wake and judge dispatch —
      `bind_judge_workspace` (`_runner/worktrees_handback.py`) is the only binding: cold spawn
      (`_runner/spawn.py`), warm wake (`_runner/spawn.py`), judge dispatch (`_tools/spawn.py`); no second
      copy of the resolution rule exists
- [x] Judges get a detached inspection worktree of the candidate/integrate tree, hydrated for tests —
      `provision_judge_worktree` (`git worktree add --detach <candidate sha>` + `_hydrate_inspection_deps`);
      `test_ver01_judge_worktree_is_detached_at_the_candidate_tree`,
      `test_ver01_warm_wake_refreshes_the_judge_worktree_to_the_new_candidate`,
      `test_ver01_spawn_spec_launches_the_judge_in_the_inspection_tree`
- [x] Read-path virtualization active for read-only judges; write guards unchanged —
      `_virtual_relative_operand` + `map_relative` in `_hooks/pre_tool.py`;
      `test_ver01_guard_maps_project_root_reads_into_the_inspection_tree`
- [x] Combined-tree verification before `project_root` moves, with `integration_evidence` bound to the tree
      SHA — `verify_integrate_tree` / `_record_integration_evidence` (`meta.verified_tree_sha`);
      `test_ver02_combined_tree_failure_blocks_landing_and_reopens_the_scope`,
      `test_ver02_clean_combination_lands_and_records_integration_evidence`,
      `test_ver02_gate_decision_matrix`, `test_ver02_no_tests_collected_never_blocks_a_landing`
- [x] Judge packets carry base SHA, candidate SHA, bounded unified diff and the test-integrity banner —
      `resolve_review_tree` / `_judge_review_lines` / `bounded_unified_diff` / `test_integrity_findings` in
      `_runner/work_packet.py`; `test_ver06_*` (3 tests)
- [x] Version/help/noop probes rejected as evidence — `is_non_evidence_cmd`,
      `is_verification_runner_cmd`, `is_verification_evidence_cmd` in `_bus/verification.py`, consumed by
      `gate_eval` and delegated to by `_hooks/post_tool.py`; `test_ver03_*` (6 tests, incl. probe rejection
      at the hook and at the gate, and a passing oracle artifact satisfying the runner rule)
- [x] `hive_submit` returns `worktree_commit_failed` instead of a false `ok`; large/binary/notebook guards —
      `_land_worktree_commit` + `_commit_remediation` in `_tools/submit.py`, `MAX_SINGLE_FILE_COMMIT_BYTES`
      and `_strip_oversized_notebook_outputs` in `_runner/worktrees_git.py`; `test_proj08_*` (7 tests)
- [x] `verdict_data` / `structured_output` container keys validate — `test_mod10_container_keys_satisfy_required_fields`,
      `test_mod10_missing_container_still_fails`
- [ ] Blind isolation, review quorum/veto, profile verification modes, `needs_info` loop — not implemented in
      2A/2B: no `verification_mode`, `review_quorum` or `blind_review` symbol exists in `packages/plugin`
- [ ] `DomainPack` knowledge oracles executable; `require_visual_qa` wired with before/after screenshots — not
      implemented in 2A/2B (`require_visual_qa` is still a config flag with no screenshot capture behind it)

Evidence: `python -m pytest packages/plugin/tests/test_v27_wave2a_judge_ground_truth.py -q` → `11 passed in
12.85s`; `python -m pytest packages/plugin/tests/test_v27_wave2b_ground_truth.py -q` → `51 passed in 2.47s`;
both files together → `62 passed in 15.17s`. Full suite
`python -m pytest packages/plugin/tests -q --tb=short --deselect test_v25_api_residuals.py::test_api06_events_requires_a_viewer_and_refuses_a_host_mismatch --deselect test_v25_api_residuals.py::test_api06_events_honors_the_viewer_token_header`
→ `1407 passed, 17 skipped, 2 deselected in 502.35s`, and the same selection under `-n 4` → `1407 passed,
17 skipped in 165.15s` (local Windows, Python 3.12.13; `1407 + 17 + 2 = 1426` = the `2f502a2` baseline
`1364` + these `62` new tests). The two deselected cases are the local-only `?viewer=` SSE hangs — they are
executed by CI at `2f502a2` (no deselect there) and are not part of this wave, but they do hang on this
Windows host and are named here instead of being dropped silently. CI: run
[49100718766](https://github.com/MAHDI-AQ/hermes-swarm-native/actions/runs/49100718766) at `4bdf1fe`,
5/5 jobs success — `windows-latest`: `1405 passed, 21 skipped in 375.52s`; `macos-latest`: `1400 passed,
26 skipped in 250.23s`; `ubuntu-latest`: `1399 passed, 27 skipped in 147.46s` (1426 collected on Windows,
the same total as the local run); `host doctor` and `docs consistency` green.

### Wave 3 — agent experience

- [ ] Priority-directive wake inbox with watermark rule (no steer evicted by chatter)
- [ ] Post-compaction re-arm of step, role, workspace, `allowed_paths`, acceptance/evidence commands
- [ ] Contradictory batching bullets and duplicated QA taxonomy unified in the work packet
- [ ] `facts_fts`-ranked memory; `playbooks.db` Reflexion loop closed
- [ ] Cold-chat token diet: trimmed schemas, `defer="never"` only on `hive_scope`, lazy lexers
- [ ] `skills` and parent `mcp-*` toolsets inherited; `inherited_mcp` / `dropped_toolsets` in spawn output
- [ ] Segmented MCP read classification; policy-based workspace-write detection; structured-tool evidence
- [ ] Multimodal image handoff; per-lane port leases; exact process attribution; hung-thread release; `host_adapter`
- [ ] Map-reduce fan-in digest; race comparison packet; child-scope integration; pause/resume step persistence
- [ ] Workflow templates and the `P3` three-turn path
- [ ] Unborn `HEAD`, pre-dirty trees, nested subrepos, polyglot hydration
- [ ] Resilient argument parsing, reasoning heartbeat budget, context-window classification, token ceilings, live model switch

Evidence: —

### Wave 4 — lifecycle, CLI parity and Cockpit

- [ ] Honest YAML config status plus `record_internal_warning` counters visible in support bundle and `/state`
- [ ] 40-hex historical commit SHA stored and passed as `git_base_sha` on fork
- [ ] Atomic same-repo dual-tab `workspace_locks` in `session_lineage.db`
- [ ] Autonomous campaign round advancement and `morning_digest`
- [ ] Pod pause, `worktrees` table sync, `EVENT_HUB` protected events, claim holders, pool FD cap
- [ ] Partition retention, vanished workspace, HEAD divergence on resume/reopen, branch GC, bus-relative paths
- [ ] `/swarm-goal` mid-flight course correction; `/swarm reply|approve|reject|fork|retire|nudge|pin|pod`; no Desktop-only strings
- [ ] Plain-English copy, CLI phase lines, rich close digest, root-level notifications, RTL, in-app settings
- [ ] Error boundaries per tab/canvas with reload card; `waiting_reason` explainability banner
- [ ] Patch ordering, responsive breakpoints, diff virtualization, flamegraph edges, `scope_metrics_json`, IIFE module closure in `build.mjs`

Evidence: —

### Wave 5 — bench expansion, CI parity, release

- [ ] Bench rows 11–15 implemented and green
- [ ] Tagged-run receipts archived under `docs/v27/receipts/`
- [ ] CI runs `browser_verify.mjs` and `check_tool_namespaces.py`; `host-doctor` resolves the real `hermes` version
- [ ] Tracked scratch `notes.md` removed; `CHANGELOG.md`, `ARCHITECTURE.md`, `SUPPORT-MATRIX.md`, `ROADMAP.md` updated before the tag
- [ ] Annotated `v27.0.0` tag cut; version lockstep holds across `plugin.yaml`, `__init__.py`, `bus.py`, both `SKILL.md` files and `.hermes-package.json`

Evidence: —
