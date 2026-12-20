# v27 implementation log

The only place where v27 work is recorded. A row is filled from a command that ran in this tree, or it
stays empty. Wave 1 is recorded from its CI run. Wave 2 is recorded from its three landed segments
(**2A**, **2B**, **2C**) and the CI run that covers 2A/2B; 2C is local-only and the row says so. Wave 3
is recorded the same way from **3.1**–**3.4** (3.4 local-only). Wave 4 is recorded from its own local
runs and has no CI run of its own — the gaps are named in the rows, not hidden. Wave 5 is recorded in
**5A** (receipt privacy and reproducibility), **5B** (CI gate parity, the release-document sweep and
the `27.0.0` version lockstep) and **5C** (the annotated tag and the tagged-run receipt). The annotated
`v27.0.0` tag **is cut**: tag object `08c9372`, peeling to commit `5aad76d`, pushed to origin, with the
receipt commit landing after it. Until 5C landed this paragraph said the tag was not cut: true when it
was written, false the moment the tag was cut. `scripts/verify_doc_truth.py` now fails when a document
claims a tag is missing while `git tag -l` lists it, so the sentence cannot rot back.

Plan, wave definitions and invariants: [`README.md`](README.md) ·
[`docs/consultation/v27.md`](../consultation/v27.md) · [`docs/ROADMAP.md`](../ROADMAP.md).

## Wave status

`Owner` is the lane handle that owns the wave, assigned by `@coordinator` at launch; `unassigned` is the
honest value until then. `Status` is one of `not recorded` (no evidence row yet), `in progress`,
`blocked`, `done`. Files that appear in the working tree without an evidence row do not change a status.

| Wave | Scope | Owner | Files | Tests | CI | Status |
|---|---|---|---|---|---|---|
| **1** | Test-suite acceleration and deterministic foundation (`SIMP-09`, `FRIC-08`, `G4`) | `wave-1` | `packages/plugin/tests/conftest.py`, `packages/plugin/tests/_gitkit.py`, `packages/plugin/tests/test_v27_wave1_test_foundation.py`, `packages/plugin/_runner/worktrees_git.py`, 10 test modules migrated to the golden-repo template | `python -m pytest packages/plugin/tests -q --tb=short` → `1343 passed, 21 skipped in 459.00s` (Windows CI) / `1337 passed, 27 skipped` (Linux) / `1338 passed, 26 skipped` (macOS) | run [49091393606](https://github.com/MAHDI-AQ/hermes-swarm-native/actions/runs/49091393606) @ `2f502a2` — 5/5 jobs success | done |
| **2** | Ground-truth verification and anti-gaming (`VER-01`–`VER-10`, `CTX-08/09`, `PROJ-06/08`, `MOD-10`, `TOPO-05`, `SILENT-03`) | `wave-2a`, `wave-2b`, `wave-2c`, `wave-2c-2` | `packages/plugin/_bus/verification.py`, `_bus/profiles.py`, `_bus/reviews.py`, `_hooks/pre_tool.py`, `_hooks/post_tool.py`, `_runner/spawn.py`, `_runner/work_packet.py`, `_runner/worktrees_git.py`, `_runner/worktrees_handback.py`, `_tools/spawn.py`, `_tools/submit.py`, `_tools/messaging.py`, `_oracles/builtins.py`, `_oracles/visual.py` (new), `_policies/config.py`, `domain_packs.py`, `tests/test_v27_wave2a_judge_ground_truth.py`, `tests/test_v27_wave2b_ground_truth.py`, `tests/test_v27_wave2c_blinding_quorum.py` (new), `tests/test_v27_wave2c_domain_visual_oracles.py` (new), `tests/swarmbench/scenarios/s04_non_git_knowledge.py` | `pytest .../test_v27_wave2a_judge_ground_truth.py` → `11 passed`; `...test_v27_wave2b_ground_truth.py` → `51 passed`; `...test_v27_wave2c_blinding_quorum.py` → `14 passed`; `...test_v27_wave2c_domain_visual_oracles.py` → `22 passed`; the five `test_v27_*` files together → `111 passed in 30.82s`; `pytest packages/plugin/tests/swarmbench` → `15 passed in 55.07s`; full suite `pytest packages/plugin/tests -q` (two local SSE cases deselected) → `1443 passed, 17 skipped, 2 deselected in 540.95s` | run [49100718766](https://github.com/MAHDI-AQ/hermes-swarm-native/actions/runs/49100718766) @ `4bdf1fe` — 5/5 jobs success, covers **2A/2B** (`1405 passed, 21 skipped` Windows, `1400/26` macOS, `1399/27` Linux); **2C is local only** — no CI run covers the 2C commit yet | done |
| **3** | Agent experience: tools, topology, context, models, friction (`TOOL`, `TOPO`, `PROJ`, `MOD`, `CTX`, `FRIC`) — landed segments **3.1** (`CTX-05`, `CTX-03`), **3.2** (`CTX-01`, `CTX-10`, `FRIC-01`), **3.3** (`TOOL-01`–`TOOL-04`, `TOOL-07`, `TOOL-09`, `TOOL-10`), **3.4A** (`TOPO-02/03`, `TOOL-05/06`, `CTX-04/06/07`, `MOD-02/04/06/09`, `FRIC-02/08/09`, `MOD-05` classifier, `hive_spawn` toolset report) and **3.4B** (`TOPO-06/07/08/10`, `PROJ-02/07/09/10`) | `wave-3.1`, `wave-3.2`, `wave-3.3`, `wave-3.4a`, `wave-3.4b` | `packages/plugin/schemas.py`, `packages/plugin/__init__.py`, `packages/plugin/_hooks/pre_llm.py`, `_hooks/pre_tool.py`, `_hooks/post_tool.py`, `_policies/profiles.py`, `_policies/capability.py`, `_guard/storage_paths.py`, `_runner/wake_steer.py`, `_runner/cancel_steer.py`, `_runner/proc_tree.py`, `_runner/host_adapter.py` (new), `tests/test_v27_wave31_ax.py` (new), `tests/test_v27_wave32_cold_chat_diet.py` (new), `tests/test_v27_wave3_tool_universality.py` (new), `tests/test_v27_wave34a_resilience.py` (new), `tests/test_v27_wave34_topologies.py` (new), `_bus/scope_ops.py`, `_bus/steps.py`, `_bus/steps_dag.py`, `_bus/playbooks.py`, `_guard/paths.py`, `_runner/hermes_bridge.py`, `_runner/outer_loop.py`, `_runner/spawn.py`, `_runner/work_packet.py`, `_runner/worktrees_git.py`, `_tools/common.py`, `_tools/scope.py`, `_tools/spawn.py`, `_tools/tasks.py`, `_watchdog/discovery.py`, `_watchdog/sweep.py`, `tests/test_v12_flagship_ade.py`, `tests/test_v24_wave0_nondeferred_primary.py`, `tests/test_v25_arch_fixes.py`, `tests/test_v25_plugin_only_core.py`, `tests/test_v25_policies_facade.py`, `tests/test_v80_hardening.py`, `tests/conftest.py` | `pytest .../test_v27_wave31_ax.py` → `6 passed`; `...test_v27_wave32_cold_chat_diet.py` → `7 passed`; `...test_v27_wave3_tool_universality.py` → `62 passed`; the three together → `75 passed in 9.28s`; per-file sweep of all 111 modules → 110 exit `0`, 1 is the pre-existing `test_api06_events_*` SSE hang (its other 11 tests pass); full suite `pytest packages/plugin/tests -q` (two local SSE cases deselected) → `1520 passed, 15 skipped, 2 deselected in 562.97s`; **3.4** adds `pytest .../test_v27_wave34a_resilience.py` → `37 passed`, `...test_v27_wave34_topologies.py` → `33 passed`, `...test_v27_wave32_cold_chat_diet.py` → `7 passed` (schema discoverability + budget), and the full suite after 3.4 `pytest packages/plugin/tests -q` (two local SSE cases deselected, this host, Python 3.14.9 / pytest 9.2.0) → `26 failed, 1560 passed, 17 skipped, 2 deselected, 2 errors in 523.51s`, with the failure set diffed against a `17166c6` worktree run (`28 failed, 1488 passed, 17 skipped, 2 deselected, 2 errors in 564.89s`): **zero new failures**, and every one of the 26 also fails at `17166c6` (`1560 = 1488 + 70 new tests + 2 baseline-worktree artifacts`) | run [49137394440](https://github.com/MAHDI-AQ/hermes-swarm-native/actions/runs/49137394440) @ `049236d` — **5/5 jobs success** (Windows `1586 passed, 21 skipped`, macOS `1579/28`, Linux `1578/29`, plus docs consistency and host doctor); the `17166c6` run [49123968871](https://github.com/MAHDI-AQ/hermes-swarm-native/actions/runs/49123968871) was 5/5 at `1516/21`, `1511/26`, `1510/27`, so 3.4 adds 70 tests and keeps every job green — the 26 local failures are Python 3.14.9/pytest 9.2.0 environment artifacts that do not reproduce on CI | in progress (3.1–3.4 landed and green on CI; `FRIC-03/04/05/07` and the `MOD-05` live caller remain) |
| **4** | Lifecycle integrity, silent bugs, CLI parity, Cockpit (`SILENT`, `LIFE2`, `UX`, `OBS`, `SIMP-03/07`) | `wave-4a`, `wave-4b`, `wave-4c` | Per-item paths are named in the Wave 4 section; the new desktop modules are `00-notify.js`, `00-rtl.js`, `11b-resilience.js`, `13b-settings.js`, and the tests are `tests/test_v27_wave4a_backend.py`, `test_v27_wave4a_campaigns.py`, `test_v27_wave4a_pool.py`, `test_v27_wave4a_watchdog.py`, `test_v27_wave4b_cli_steering.py`, `packages/desktop/tests/wave4c.test.mjs` | `pytest .../test_v27_wave4a_backend.py test_v27_wave4a_campaigns.py test_v27_wave4a_pool.py test_v27_wave4a_watchdog.py test_v27_wave4b_cli_steering.py -q` → `57 passed in 9.5s` (5/5 repeats); full suite locally → `5 failed, 1642 passed, 17 skipped`, against `6 failed, 1584 passed, 17 skipped` on a `c38fd4c` worktree = **zero new failures** | local only — no CI run covers `5762499`; the next run is 49172018320 @ `07026e2` on top of it | done (local only) |
| **5** | `SwarmBench` 10 → 15, CI gate parity, `v27.0.0` release — segments **5A** (receipt privacy and reproducibility), **5B** (CI gates, release documents, `27.0.0` lockstep) and **5C** (annotated tag, tagged-run receipt) | `wave-5a`, `wave-5b`, `wave-5c` | `packages/plugin/tests/swarmbench/redact.py` (new), `record.py`, `runner.py`, `test_receipt_redaction.py` (new), `test_swarmbench.py`, `.github/workflows/ci.yml`, `packages/plugin/plugin.yaml`, `_policies/config.py`, `_bus/pool.py`, `_hooks/state.py`, `_board/room_auth.py`, both `skills/*/SKILL.md`, `packages/desktop/.hermes-package.json`, `packages/desktop/plugin.js`, `CHANGELOG.md`, `README.md`, `SECURITY.md`, `PRIVACY.md`, `CONTRIBUTING.md`, `AGENTS.md`, `.github/PULL_REQUEST_TEMPLATE.md`, `.gitignore`, `docs/ROADMAP.md`, `docs/SUPPORT-MATRIX.md`, `docs/ARCHITECTURE.md`, `docs/SWARMBENCH.md`, `docs/v27/README.md`, `docs/v27/receipts/*` | see the 5A and 5B sections: `pytest packages/plugin/tests/swarmbench -q` → `46 passed`; the run receipt → 15/15 `PASS`, `production_gaps_open 0`; 5B → bundle `v27.0.0` from 29 modules, SSR `ALL CHECKS PASSED`, headless Chromium `ALL BROWSER VERIFICATION CHECKS PASSED` (123 checks), namespace gate `OK disjoint — 9 + 7 tools, 0 collisions`, `install.py --dry-run`/install/`--verify` exit `0` (`version=27.0.0, files=165`), docs consistency `OK` | run 49172018320 @ `07026e2` is green 5/5 and is the base of this prep; the tagged commit `5aad76d` is run [49189565557](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49189565557) — six jobs success (ubuntu `1668 passed, 29 skipped`, macOS `1669/28`, Windows `1676/21`, `1697` collected); 5C tagged that tree and archived `swarmbench-v27.0.0-5aad76d.json` (15/15 `PASS`, `tag_commit` `5aad76d…`) | done (tag `v27.0.0` cut at `5aad76d`) |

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

Landed in three segments: **2A** (`VER-01`, `VER-02`, `VER-06`, `CTX-09`), **2B** (`VER-03`, `PROJ-08`,
`MOD-10`) and **2C** (`CTX-08`, `TOPO-05`, `VER-07`, `VER-08`, `VER-09`, `PROJ-06`, `VER-05`, `VER-10`,
`SILENT-03`).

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
- [x] Blind-judge isolation: a blinded packet withholds the maker's rationale/decision memory, `info`
      commentary and commit bodies while keeping the contract, acceptance criteria, diff and checks —
      `_blinded_builder_scope`, `_compact_packet_facts(exclude_rationale=…)` and `_strip_commit_prose`
      (`_runner/work_packet.py`), `_blinded_judge_maker_sessions` (`_tools/messaging.py`);
      `test_blinded_packet_withholds_maker_rationale_but_keeps_contract`,
      `test_blinded_packet_strips_maker_commentary_from_the_objective`,
      `test_blinded_inbox_hides_maker_info_but_keeps_steers`,
      `test_judge_commit_header_exposes_subjects_never_bodies`
- [x] Review quorum and veto: a review no longer converges on one approve of a 1-of-2 quorum while another
      assigned reviewer holds `request_changes`, and a close refuses while any review in the tree is
      `open` / `changes_requested` / `escalated` — `review_vote` + `scope_review_gate` (`_bus/reviews.py`),
      `review_blockers` in `scope_qa_gate`; `test_review_does_not_converge_on_one_approve_of_two`,
      `test_review_converges_only_when_every_required_vote_approves`, `test_close_refuses_while_a_review_is_open`
- [x] Profile verification modes: `dual_*` / `cross_*` profiles owe two DISTINCT independent judge PASSes on a
      mutating or high-risk step (and any independent FAIL for the attempt vetoes it), while `single`/lead modes
      keep one — `is_dual_judge_mode` / `verification_contract` (`_bus/profiles.py`),
      `scope_verification_dials` / `step_is_high_risk` / `step_verification_requirement` and the dual branch of
      `step_qa_gate` (`_bus/verification.py`); `test_dual_profile_requires_two_distinct_judges`,
      `test_single_profile_still_accepts_one_judge`, `test_high_risk_step_needs_two_judges_even_before_a_delta`
- [x] Structured retries: a FAIL carrying `failed_checks` / `falsifier` records a numbered retry brief that leads
      the next packet's prior feedback — `format_retry_directives` / `_checks_marked_failed` +
      `verdict_record`'s `retry_brief` (`_bus/verification.py`), `format_retry_directives` consumer in
      `compile_work_packet` (`_runner/work_packet.py`); `test_failed_verdict_records_numbered_checks_and_falsifier`,
      `test_work_packet_puts_the_retry_brief_at_the_top_of_prior_feedback`
- [x] `needs_info` loop: a judge's question becomes an artifact, reaches the builder as a priority steer, and the
      builder's next `done` submit hands the answer back and wakes that judge — `needs_info_open` /
      `needs_info_answer` / `needs_info_pending` / `needs_info_close` (`_bus/verification.py`), judge and builder
      wake wiring (`_tools/submit.py`); `test_needs_info_records_artifact_and_returns_to_the_judge`,
      `test_judge_needs_info_submit_wakes_the_builder_and_builder_reply_returns_it`
- [x] `DomainPack` knowledge oracles are executable: every non-software pack declares `verification_oracles.executable`
      (citation count, reference format + local resolution, markdown table/numeric consistency, required sections),
      the pack reaches the oracle through the scope's `oracle_manifest_json`, and `run_step_evidence` executes it —
      `oracle_specs` (`domain_packs.py`), `run_pack_checks` + `citation_stats` / `_run_references` / `_run_tables` /
      `_run_sections` (`_oracles/builtins.py`); `test_every_non_software_pack_declares_executable_oracles`,
      `test_research_report_passes_every_declared_oracle`,
      `test_research_report_without_citations_fails_the_typed_check`,
      `test_run_step_evidence_fails_a_citation_free_research_report`,
      `test_a_crashed_oracle_is_advisory_not_a_failed_submit`
- [x] `require_visual_qa` has a real reader and a renderer: the config flag is read from the live runtime config and
      a built-in headless backend (Playwright, else Chrome/Chromium/Edge) renders a local page or dev-server URL,
      fails on uncaught page errors, captures before/after screenshots and fills `base_url` / `prev_url` /
      `after_url` for the attachment — `require_visual_qa` (`_policies/config.py`), `_oracles/visual.py`,
      `run_visual_check` / `visual_qa_gate` (`_oracles/builtins.py`); `test_require_visual_qa_reads_config_and_falls_back_to_the_default`,
      `test_visual_qa_gate_blocks_a_broken_web_step_when_required`, `test_visual_helper_fails_on_an_uncaught_page_error`,
      `test_visual_helper_skips_gracefully_without_a_browser`

Wave 2 caveats — behaviour that is deliberate and pinned by tests, not an unnoticed hole:

- **Late-veto review window.** `review_vote` accepts a vote only while a review is `open`; a veto that arrives after
  the review converged or escalated is refused ("resolve first for next round"). The round has to be reopened for a
  late objection to count, so a reviewer who sees a defect after convergence raises it as a new round rather than
  silently flipping a settled review.
- **`needs_info` is a note artifact, not an artifact type.** It is stored as `type='note'` with
  `meta.kind='needs_info'` and an `needs_info:<step>:<attempt>` name, because `ARTIFACT_TYPES` in
  `_bus/pool.py` is a schema contract that a plugin does not extend mid-major. Board/dashboard views that filter
  by artifact `type` therefore do not surface it as its own category; they see a note.
- **Command-evidence bypass.** `step_qa_gate` still lets a non-self PASS stand in for exit-0 command evidence
  (`evidence_ok or verdict_ok`), and in a dual/cross profile the gate is verdict-only (`ok = verdict_ok`). The
  judges' PASS is the evidence in that path; a step with no command output is never *blocked* once the required
  independent judges have verified it.

Evidence: `python -m pytest packages/plugin/tests/test_v27_wave2a_judge_ground_truth.py -q` → `11 passed in
12.85s`; `.../test_v27_wave2b_ground_truth.py -q` → `51 passed`; `.../test_v27_wave2c_blinding_quorum.py -q` →
`14 passed in 1.60s`; `.../test_v27_wave2c_domain_visual_oracles.py -q` → `22 passed in 6.46s`; the five
`test_v27_*` files together → `111 passed in 30.82s`; `python -m pytest packages/plugin/tests/swarmbench -q` →
`15 passed in 55.07s` (scenario row 4 now produces a research-grade synthesis, so the executable pack oracle
passes at `hive_submit` instead of rejecting it). Full suite
`python -m pytest packages/plugin/tests -q --tb=short --deselect test_v25_api_residuals.py::test_api06_events_requires_a_viewer_and_refuses_a_host_mismatch --deselect test_v25_api_residuals.py::test_api06_events_honors_the_viewer_token_header`
→ `1443 passed, 17 skipped, 2 deselected in 540.95s` (local Windows, Python 3.11.15; `1443 + 17 + 2 = 1462` =
the `2f502a2` baseline `1364` + the `62` 2A/2B tests + the `36` 2C tests). The two deselected cases are the
local-only `?viewer=` SSE hangs: CI runs them (no deselect there) and they are not part of this wave, but they do
hang on this Windows host and are named here instead of being dropped silently. CI: run
[49100718766](https://github.com/MAHDI-AQ/hermes-swarm-native/actions/runs/49100718766) at `4bdf1fe`,
5/5 jobs success — `windows-latest`: `1405 passed, 21 skipped in 375.52s`; `macos-latest`: `1400 passed,
26 skipped in 250.23s`; `ubuntu-latest`: `1399 passed, 27 skipped in 147.46s`; `host doctor` and
`docs consistency` green. That run covers **2A/2B**; the 2C commit is verified by the local suite above and has
no CI run of its own yet.

### Wave 3 — agent experience

Landed in three segments: **3.1** (`CTX-05`, `CTX-03`), **3.2** (`CTX-01`, `CTX-10`, `FRIC-01`) and **3.3**
(`TOOL-01`, `TOOL-02`, `TOOL-03`, `TOOL-04`, `TOOL-07`, `TOOL-09`, `TOOL-10`). Everything a v27 `TOOL`/`CTX`/
`FRIC` row asks for that is **not** in those three segments belongs to **3.4**, which has not started: its
bullets stay unchecked below, and the two partially-landed bullets are split so the missing half is named
instead of implied.

- [x] Priority-directive wake inbox with watermark rule (no steer evicted by chatter) — `render_wake_inbox`,
      `_is_priority_directive`, `_wake_owner_sessions` (`_runner/wake_steer.py`) render every steer /
      `need_decision` / `contract` / `verdict` and every direct owner order in full and chronologically, fill
      the rest of the 20-message cap with the newest `info` chatter, and append an explicit omitted-count line;
      the wake advances `last_wake_seq` only over ids it actually rendered, and stops below any directive it
      could not render — `test_wave31_early_steer_survives_thirty_info_posts`,
      `test_wave31_steer_buried_mid_stream_is_never_skipped`,
      `test_wave31_direct_owner_info_outranks_peer_chatter`,
      `test_wave31_watermark_tracks_rendered_messages_only`,
      `test_wave31_render_wake_inbox_renders_every_directive_past_cap`
- [x] Post-compaction re-arm of step, role, workspace, `allowed_paths`, acceptance/evidence commands —
      `_compaction_worker_rearm_lines` (`_hooks/pre_llm.py`) re-injects active step id/status/attempt, role,
      worktree vs workspace root, allowed paths, acceptance/evidence command and packet/scope constraints, placed
      before plan and claims so a long plan cannot truncate it; `test_wave31_compacted_worker_reloads_paths`
- [ ] Contradictory batching bullets and duplicated QA taxonomy unified in the work packet — **pending (3.4)**
- [ ] `facts_fts`-ranked memory; `playbooks.db` Reflexion loop closed — **pending (3.4)**
- [x] Cold-chat token diet: trimmed schemas, `defer="never"` only on `hive_scope`, lazy lexers — `schemas.py`
      keeps every tool, action and property while dropping descriptions a name already implies (helper-built
      string/integer/boolean/object/array types so no dict is aliased), `EAGER_HIVE_TOOL_NAMES` (`__init__.py`)
      is the single eager door and `_cold_boot_has_bus_state` skips boot reconciliation when no
      `sessions/*/swarm.db` exists; `test_cold_chat_schema_budget_preserves_every_action_and_property`,
      `test_cold_chat_schema_preconditions_still_hold`,
      `test_register_keeps_only_hive_scope_eager_when_host_supports_defer`,
      `test_register_still_registers_all_nine_on_legacy_host`,
      `test_cold_boot_skips_reconcile_when_no_partition_dbs`,
      `test_cold_boot_reconciles_when_a_partition_db_exists`,
      `test_cold_boot_reconciles_under_explicit_db_override`
- [x] `skills` and parent `mcp-*` toolsets inherited — every `RoleProfile` carries `skills`, a parent's live
      `mcp-*` servers follow the child by default, and only an explicit `toolsets=[...]` narrows them
      (`resolve_child_toolsets`, `inherited_mcp_toolsets`, `disallowed_parent_mcp_toolsets`,
      `_policies/profiles.py`); `test_every_role_profile_ships_the_skills_toolset`,
      `test_parent_mcp_servers_are_inherited_by_default`, `test_explicit_toolsets_is_the_only_mcp_restriction`
- [ ] `inherited_mcp` / `dropped_toolsets` in spawn output — **pending**: the values are computed
      (`toolset_inheritance_report`) and carried on `EffectiveCapabilities.inherited_mcp` /
      `dropped_toolsets`, and `test_spawn_report_and_capabilities_carry_the_inheritance` pins them, but **no
      `hive_*` tool returns them yet** — wiring the report into the `hive_spawn` result is the remaining step,
      so a lane missing a server is still diagnosed from the board rather than from the spawn response.
- [x] Segmented MCP read classification; policy-based workspace-write detection; structured-tool evidence —
      `tool_name_segments` / `tool_verb_verdict` classify `mcp__jira__jql_search` as a read while a mutating
      segment outranks a read segment and `readOnlyHint` outranks both; `is_workspace_write_entry` +
      `workspace_write_targets` (`_policies/capability.py`) is the one write predicate consulted by
      `_hooks/pre_tool.py`, `_hooks/post_tool.py` and `_guard/storage_paths.py`, so an MCP file writer is
      claim-checked, virtualized into the lane and invalidates evidence like a host edit; a non-shell verifier
      (browser run, asserting `execute_code`, read-only MCP test runner) records evidence bound to
      `git_tree_sha`; `test_read_verb_segments_classify_read_only`,
      `test_mutating_segment_outranks_read_segment`, `test_readonly_hint_beats_the_tool_name`,
      `test_workspace_write_names_stay_in_lockstep_with_the_hook_set`,
      `test_structured_writers_are_write_entries`, `test_mcp_and_plugin_file_writers_are_write_entries`,
      `test_workspace_write_targets_extracts_real_paths`,
      `test_guard_and_hooks_consult_the_same_predicate`,
      `test_pre_tool_claim_targets_cover_mcp_writer_keys`,
      `test_mcp_writes_are_virtualized_into_the_lane`, `test_structured_verification_classification`,
      `test_structured_evidence_label_is_stable_and_specific`,
      `test_non_shell_verification_records_git_tree_bound_evidence`
- [x] Exact process attribution; hung-thread release; `host_adapter` — a spawn is attributed to a lane only on
      positive evidence (thread lease, lane `ContextVar`, `HERMES_SWARM_LANE_ID` marker) and the
      "exactly one lane is running" guess is gone (`_runner/proc_tree.py`); a cancelled runner thread still
      wedged after `HUNG_THREAD_DETACH_S` is detached, its leaf slot and roster row released and the lane
      reported as `abandoned_threads` (`_runner/cancel_steer.py`); `_runner/host_adapter.py` declares the whole
      host surface once behind five seams with a signature guard, so a host rename degrades one capability
      instead of raising inside a cancel path; `test_single_active_lane_never_attributes_another_thread`,
      `test_context_var_and_env_marker_attribute_a_lane`,
      `test_cancelled_stuck_thread_is_detached_and_releases_slot`,
      `test_host_adapter_declares_the_whole_surface`,
      `test_signature_guard_refuses_drifted_host_callables`,
      `test_tool_registry_seam_reads_the_live_registry`,
      `test_daemon_executor_seam_falls_back_cleanly`, `test_toolset_expander_is_declared_on_the_seam`
- [x] Multimodal image handoff; per-lane port leases — *3.4A*: `TOOL-05` renders image paths as vision
      blocks for a vision-capable lane only and refuses them for a text-only model; `TOOL-06` leases one
      port per lane idempotently, threads it into the launch spec env and releases it on retire —
      `test_tool05_image_blocks_only_for_vision_and_capped`, `test_tool05_packet_renders_image_paths_and_hints`,
      `test_tool06_port_leases_are_distinct_idempotent_and_releasable`, `test_tool06_lease_reaches_launch_spec_env`
- [x] Map-reduce fan-in digest; race comparison packet; child-scope integration; pause/resume step persistence
      — *3.4A/3.4B*: `TOPO-03` gives a fan-in step a budget-capped digest of what its prerequisites produced,
      `TOPO-02` compares race candidates blinded and maps the winner to its branch, `TOPO-06` merges a child
      scope onto the *parent* integrate branch (never `project_root`), and `TOPO-07` persists a step/scope
      pause in SQLite so the runner, the close gate, the claim path and the watchdog all honour it —
      `test_topology_upstream_digest_renders_outcome_and_artifacts`,
      `test_topology_upstream_digest_is_budget_capped`,
      `test_race_comparison_is_blinded_and_maps_winner_to_branch`,
      `test_topo06_child_scope_integrate_targets_the_parent_branch`,
      `test_topo06_child_lane_merges_onto_parent_integrate_worktree`,
      `test_topo07_pause_persists_status_and_resume_restores_it`,
      `test_topo07_pause_active_step_releases_claims_and_refuses_submit`,
      `test_topo07_scope_pause_parks_open_steps_and_keeps_manual_parks`,
      `test_topo07_runner_and_close_gate_honour_a_pause`,
      `test_topo07_scope_pause_outranks_a_step_pause_for_every_lane`,
      `test_topo07_pause_without_a_spec_write_still_reads_as_a_scope_pause`,
      `test_topo07_a_suspended_scope_is_never_closed_by_a_late_verdict`,
      `test_topo07_watchdog_does_not_revive_lanes_of_a_suspended_scope`
- [x] Workflow templates and the `P3` three-turn path — *3.4B*: `TOPO-10` ships the six built-in templates
      (`tdd`, `bugfix-fast`, `security-audit`, `map-reduce`, `race-best-of-3`, `research-brief`), a repo
      `.swarm/workflows/<name>.yaml` override, and `hive_scope(action='launch', workflow=…)` — with the
      template recorded at `open`/`reopen` being what a later launch without a `workflow=` argument plans, so
      the two entry points cannot disagree about the DAG shape; `TOPO-08`
      chains builder submit → verifier on the builder's own tree → verified close in three turns —
      `test_topo10_builtin_catalog_is_complete_and_normalized`,
      `test_topo10_workflow_subtasks_plan_a_runnable_dag`,
      `test_topo10_repo_workflow_file_overrides_a_builtin`,
      `test_topo10_broken_workflow_file_is_refused_not_guessed`,
      `test_topo10_launch_plans_the_workflow_and_refuses_unknown_names`,
      `test_topo10_a_workflow_declared_at_open_is_what_the_launch_plans`,
      `test_topo08_p3_builder_submit_chains_a_verifier_on_its_tree`,
      `test_topo08_p3_verifier_pass_finalizes_a_verified_close`,
      `test_topo08_non_pocket_scopes_do_not_autochain`
- [x] Unborn `HEAD`, pre-dirty trees, nested subrepos, polyglot hydration — *3.4B*: `PROJ-02` mints a shared
      baseline root commit plus a `shadow_git` repo for an unborn `HEAD`, `PROJ-07` copies pre-launch tracked
      edits in and records them as a `human:external` baseline (their fingerprints keep untouched copies out
      of the lane's commit), `PROJ-09` resolves an umbrella folder to the nested repository a lane's paths
      belong to, and `PROJ-10` junctions `node_modules`/`vendor`/`target`/`.gradle` and copies
      `.worktreeinclude` test-env files read-only —
      `test_proj02_unborn_head_gets_a_shared_baseline_and_shadow_repo`,
      `test_proj07_pre_dirty_edits_ride_along_under_a_human_baseline`,
      `test_proj07_clean_tree_records_no_baseline`,
      `test_proj09_nested_repos_are_detected_and_resolved`,
      `test_proj09_umbrella_lane_provisions_from_its_own_subrepo`,
      `test_proj10_hydration_links_vendor_cargo_and_gradle_caches`,
      `test_proj10_worktreeinclude_copies_test_env_readonly_and_refuses_secrets`,
      `test_proj10_nested_repo_files_are_not_swallowed_by_the_parent_commit`,
      `test_proj_provisioning_facts_reach_the_work_packet`
- [x] Resilient argument parsing, reasoning heartbeat budget, context-window classification, token ceilings,
      live model switch — *3.4A*: `MOD-02` coerces malformed ints/paths into typed errors instead of a crash,
      `MOD-04` gives a thinking phase the long heartbeat, `MOD-05` classifies a `ContextWindowExceeded` turn
      as non-attempt-burning and reshapes on recurrence, `MOD-06` resolves/clamps token and turn ceilings,
      `MOD-09` strips stale thinking blocks on a provider switch and rebuilds a warm child —
      `test_mod02_hive_spawn_refuses_malformed_arguments_with_a_typed_error`, `test_mod02_int_recovery`,
      `test_mod02_int_rejects_garbage_loudly`, `test_mod02_path_list_recovery`,
      `test_mod02_malformed_payloads_raise_typed_errors`, `test_mod04_thinking_phase_gets_the_long_heartbeat`,
      `test_mod05_context_overflow_never_burns_an_attempt_and_reshapes_when_repeated`,
      `test_mod06_limits_resolve_coerce_and_clamp`,
      `test_mod09_thinking_blocks_stripped_only_on_provider_switch`,
      `test_mod09_warm_child_rebuilt_on_model_or_provider_change`
- [x] `hive_spawn` toolset-inheritance report; lazy `_guard` import — *3.4A*: a spawn response names the MCP
      servers it inherited and the toolsets it dropped, so a lane missing a server is diagnosed from the
      response instead of a mystery —
      `test_spawn_report_carries_inherited_mcp_and_dropped_toolsets`, `test_intent_guard_is_loaded_lazily`
- [x] Prewarm and stranded-lane revive — *3.3/3.4A*: `FRIC-08` provisions the next pending lane's worktree in
      the background, `FRIC-09` revives a `waiting` step whose assignee is provably gone —
      `test_fric08_prewarms_the_next_pending_lane`,
      `test_fric09_revives_waiting_step_whose_lane_is_gone`,
      `test_fric09_sweep_pass_reports_the_revived_step`
- [x] One batching rule, one QA taxonomy, fact-ranked memory, Reflexion loop beside `repo_toolchain`,
      exact next-`call` hints — *3.4A*: `CTX-04`, `CTX-06`, `CTX-07`, `FRIC-02` —
      `test_ctx04_prompt_has_one_batching_rule_and_one_qa_taxonomy`,
      `test_ctx06_memory_is_ranked_by_the_step_query`,
      `test_ctx07_verified_close_promotes_rules_and_records_outcomes`,
      `test_ctx07_unverified_close_teaches_nothing`,
      `test_fric02_recoverable_failures_name_the_next_call`
- [x] Pause is discoverable and its scope level wins: `hive_task(action='pause_step'|'resume_step')` and
      `hive_scope(workflow=…)` are declared in the tool schemas (no earlier action dropped, budget test
      updated), the runner and the P3 close gate answer `scope_paused` before `step_paused` for every lane of
      a suspended scope, a `mark_spec=False` pause can no longer leave parked steps under a scope that reads
      as live, the prompt hooks read the stored row rather than a stale in-process `_SUSPENDED_SCOPES` entry,
      and the watchdog neither revives nor nudges a suspended tree —
      `test_wave34_new_surface_is_discoverable_in_the_tool_schemas`,
      `test_topo07_scope_pause_outranks_a_step_pause_for_every_lane`,
      `test_topo07_pause_without_a_spec_write_still_reads_as_a_scope_pause`,
      `test_topo07_hooks_read_the_scope_row_not_a_stale_in_process_map`,
      `test_topo07_a_suspended_scope_is_never_closed_by_a_late_verdict`,
      `test_topo07_watchdog_does_not_revive_lanes_of_a_suspended_scope`
- [ ] **Deferred, on purpose:** `FRIC-03` (loop-entropy false positive on legitimate reruns), `FRIC-04`
      (`_on_pre_verify` vs `hive_submit` double bounce), `FRIC-05` (opt-in classifier false negatives),
      `FRIC-07` (coalesce multi-worker wakes to `@coordinator`) — and the live caller that would let
      `MOD-05`'s `context_overflow_recovery` reshape a step mid-turn (`_runner/hermes_bridge.py` implements and
      tests the classifier, but no child-turn exception path calls it yet). These are behaviour changes in the
      turn loop, not additive surface, so they stay out of 3.4 rather than ship half-wired.

Evidence: `python -m pytest packages/plugin/tests/test_v27_wave34a_resilience.py -q` → `37 passed`;
`.../test_v27_wave34_topologies.py -q` → `33 passed`; both new files together → `70 passed in 10.35s`.
Full suite (`python -m pytest packages/plugin/tests -q --tb=no -rf`, the two local SSE cases deselected, this
host, Python 3.14.9 / pytest 9.2.0) → `26 failed, 1560 passed, 17 skipped, 2 deselected, 2 errors in 523.51s`.
The same command on a `17166c6` worktree (same host, same interpreter, same deselects) → `28 failed,
1488 passed, 17 skipped, 2 deselected, 2 errors in 564.89s`, and the two failure lists diffed to **zero new
failures**: every one of the working tree's 26 also fails at `17166c6`. Two baseline-only failures
(`test_v21_handback_integrate_domain_profile_campaign_and_noncode_evidence`,
`test_nc13_warm_reassignment_preserves_and_reprovisions_worktree`) are worktree-path artifacts of the control
tree — they pass on this tree both alone and in the whole-suite run — so they are not claimed as a 3.4 fix.
The 26 are the *same* environment-level failures the `17166c6` baseline shows under Python 3.14.9 (shell
classification, submit auto-oracles, submodule/worktree provisioning); the earlier `1520 passed` line above was
measured under Python 3.11.15, which is why the totals differ without either tree regressing. `1560 = 1488 + 70`
(new Wave 3.4 tests) `+ 2` (the two baseline-worktree artifacts). CI run
[49137394440](https://github.com/MAHDI-AQ/hermes-swarm-native/actions/runs/49137394440) @ `049236d` is **5/5
jobs success**: Windows `1586 passed, 21 skipped` (608.32s), macOS `1579 passed, 28 skipped` (343.73s), Linux
`1578 passed, 29 skipped` (145.59s), plus docs consistency and host doctor — so none of the 26 local Python 3.14
failures is a Wave 3.4 regression, and the wave is green on every real platform.

Evidence: `python -m pytest packages/plugin/tests/test_v27_wave31_ax.py -q` → `6 passed`; `.../test_v27_wave32_cold_chat_diet.py -q`
→ `7 passed`; `.../test_v27_wave3_tool_universality.py -q` → `62 passed`; the three files together →
`75 passed in 9.28s`. Full suite
(`python -m pytest packages/plugin/tests -q --tb=short` with the two local SSE cases deselected) →
`1520 passed, 15 skipped, 2 deselected in 562.97s`. Full-suite parity is also measured per file so one hang
cannot hide a failure: 110 of the 111 `packages/plugin/tests/test_*.py` modules exit `0`, and the single
non-zero module is `test_v25_api_residuals.py`, whose 11 other tests pass (`11 passed, 2 deselected`) while its
two `test_api06_events_*` `?viewer=` SSE cases hang — the same two cases hang on the `02a22c3` baseline
worktree (`timeout 70 pytest … -k api06_events` → exit `124`, no output), so they are a pre-existing local
Windows hang, not a Wave 3 regression. The same command on a `02a22c3` worktree (this host, this
interpreter, today) reports `9 failed, 1436 passed, 15 skipped, 2 deselected in 692.13s`: seven
`test_v25_os_process_registry.py` attribution cases plus
`test_v90_concurrent_hive_spawn_optin_and_cold_pre_verify` fail **in the whole-suite run** while each file
passes on its own, so the cross-module defect is pre-existing and latent, not introduced by Wave 3. It is a
stale `Popen.__init__` capture patch: the plugin is loaded under more than one package alias, a copy that
uninstalls restores the original callable underneath a sibling that still believes it is armed, and TOOL-07
(which correctly removed the "exactly one lane is running" guess) turned that into
`spawn_capture_active() is True` with an empty registry for every later lane. `_install_spawn_capture` now
verifies the identity of the live `Popen.__init__` and re-arms on top of it, `_uninstall_spawn_capture`
restores only when its own wrapper is live, the test conftest resets the lane `ContextVar` between tests, and
`test_spawn_capture_rearms_after_a_sibling_copy_restores_popen` pins the behaviour; post-fix the same command
reports `1520 passed, 15 skipped, 2 deselected` with **0 failures** (`1520 = 1436 + 9 + 75`). The ninth
baseline failure, `test_v25_policies_facade::test_role_profile_objects_round_trip_through_capability_code`,
fails inside the baseline *worktree* even when run alone (path-derived project root), so it is a worktree
artifact and not evidence about either tree. Local platform and interpreter: Windows, Python 3.11.15
(`hermes-agent` venv). No CI run covers these commits yet; CI runs the two deselected cases and has never hung
on them.

### Wave 4 — lifecycle, CLI parity and Cockpit

- [x] Honest YAML config status plus `record_internal_warning` counters visible in support bundle and
      `/state` — *SILENT-01*: a malformed `config.yaml` is a typed `parse_error` with line/column (never a
      silent `{}`), an absent file is `ok`, and the bounded warning counters ride `/state` and the support
      bundle — `test_malformed_yaml_is_a_typed_parse_error_with_line_column`,
      `test_absent_config_yaml_is_ok_not_unknown`
- [x] 40-hex historical commit SHA stored and passed as `git_base_sha` on fork — *SILENT-06*: a fork records
      the historical commit (never today's `HEAD`) plus the separate 16-hex tree fingerprint, and every
      `provision_worker_worktree` call site (`_runner/spawn.py` prewarm + launch, `_tools/spawn.py`,
      `_tools/spawn_warm.py`) now resolves a real 40-hex base through `worktree_base_sha` instead of
      branching from `HEAD` — `test_fork_uses_recorded_historical_commit_not_head`,
      `test_fric08_prewarms_the_next_pending_lane`
- [x] Atomic same-repo dual-tab `workspace_locks` in `session_lineage.db` — *LIFE2-02*: the lock carries
      `state`/`owner_pid`/`boot_epoch_id`/`acquired_ts` and stays live when the best-effort catalog sync
      never lands — `test_workspace_lock_records_identity_and_survives_missed_catalog_sync`
- [x] Autonomous campaign round advancement and `morning_digest` — *SILENT-04*: the outer loop closes a
      converged round, honours the cost/epoch caps, always stores a digest, and advances through the same
      `epoch_close` → breakers → `epoch_start` primitives the CLI uses; the watchdog sweep is the backup
      driver. The round fence is idempotent under a coarse clock because it resolves same-tick ties by step
      creation order, not by an epsilon — `test_silent04_round_advances_epoch_and_persists_morning_digest`,
      `test_silent04_cost_cap_pauses_with_digest_and_starts_no_next_round`,
      `test_silent04_scope_without_campaign_is_unchanged`, `test_silent04_paused_campaign_is_not_advanced`,
      `test_silent04_unconverged_round_does_not_advance`,
      `test_silent04_watchdog_advances_a_finished_campaign_epoch_once`,
      `test_silent04_unfinished_campaign_is_left_to_the_team`
- [x] Pod pause, `worktrees` table sync, `EVENT_HUB` protected events, claim holders, pool FD cap —
      *SILENT-02/05/07/08/09*: provisioning/cleanup/re-materialisation write the `worktrees` row through one
      helper (bus-relative path, reconciled to `missing`, closed on removal), a paused pod is never nudged or
      woken, `scope.*`/`escalation.*`/`board.post` survive queue pressure and a real loss emits a `resync`
      marker, a `roster.tip_session_id` that ran ahead of the lane keeps its `step:<id>` claim holders, and
      the connection pool has a global LRU cap with a cross-thread shutdown close —
      `test_protected_events_are_never_dropped_for_a_stream_delta`,
      `test_saturated_protected_queue_emits_a_resync_marker`,
      `test_bridge_eviction_protects_scope_and_board_events`,
      `test_silent_05_paused_pod_step_is_not_nudged`, `test_silent_05_paused_pod_member_is_not_revived`,
      `test_worktree_rows_store_bus_relative_paths_and_reconcile`,
      `test_pool_cap_evicts_and_actually_closes_the_lru_tail`, `test_fd_soft_cap_derives_from_rlimit_and_never_starves_the_pool`,
      `test_fd_soft_cap_follows_the_posix_rlimit_branch`, `test_small_working_set_keeps_default_pooling_behaviour`,
      `test_close_all_from_another_thread_closes_foreign_handles_and_is_idempotent`,
      `test_connect_after_shutdown_returns_a_usable_fresh_generation`,
      `test_concurrent_connects_respect_the_cap_and_never_hand_out_closed_handles`
- [x] Partition retention, vanished workspace, HEAD divergence on resume/reopen, branch GC, bus-relative
      paths — *LIFE2-05/07/03/08/09/10*: an unresolvable host `state.db` keeps the partition (age alone is
      not proof the parent chat is gone) and only prunes its blobs, a vanished `project_root` pauses the
      scope with one `paused_workspace_missing` event and clears itself when the folder returns, `/swarm
      resume` and `reopen` rebase clean warm worktrees onto the current `HEAD` (dirty/conflicting lanes are
      reported and left intact), and merged `refs/heads/swarm/*` branches are GC'd inside the retention
      window — `test_partition_is_kept_when_the_host_store_is_absent`,
      `test_life2_07_vanished_project_root_pauses_scope_with_one_event`,
      `test_life2_07_pause_failure_never_raises_and_never_loops`, `test_life2_07_restored_root_clears_the_marker`,
      `test_clean_warm_worktree_is_rebased_onto_moved_base`, `test_dirty_worktree_is_reported_and_left_alone`,
      `test_life2_09_gc_deletes_only_merged_swarm_branches`,
      `test_life2_09_gc_respects_the_age_window_and_checked_out_branches`,
      `test_life2_09_retention_pass_gcs_the_recorded_project_root`, `test_life2_09_gc_never_raises_on_a_non_repo`
- [x] `/swarm-goal` mid-flight course correction; `/swarm reply|approve|reject|fork|retire|nudge|pin|pod`; no
      Desktop-only strings — *UX-03/05/06*: the steering verbs resolve by `#id`/`@lane` from the terminal,
      approvals are resolved without the panel, `/swarm-goal` re-aims in place (keeping finished work) and
      only opens a campaign with `--rounds`/`--campaign`, and the copy has no "open the Desktop panel" dead
      ends — `test_course_correction_reaims_in_place_and_keeps_finished_work`,
      `test_course_correction_opens_and_dedupes_a_campaign_only_with_rounds`,
      `test_swarm_goal_without_a_running_swarm_still_opens_a_campaign`, `test_plain_reply_resolves_the_single_needs_you`,
      `test_plain_reply_lists_ambiguity_and_routes_approvals`, `test_reply_by_id_answers_and_reply_at_lane_steers`,
      `test_pod_pause_resume_and_lane_retire_from_the_cli`, `test_approve_and_reject_resolve_tier3_actions`,
      `test_approve_refuses_a_chat_that_does_not_own_the_swarm`, `test_pin_keeps_the_current_swarm_in_history`,
      `test_no_desktop_dead_ends_remain_in_command_copy`, `test_help_advertises_the_cli_steering_verbs_within_budget`
- [x] Plain-English copy, CLI phase lines, rich close digest, root-level notifications, RTL, in-app settings —
      *UX-01/02/07/08/10*: rounds read as rounds (phases become badges), launch prints progressive phase
      lines, close prints the rich digest (paths, checks, cost, next), notifications root at the owner,
      every tab is RTL-clean with code/diff islands pinned `direction:ltr`, and settings are a real
      component with Save/Reset (no native `<select>`) — `test_rounds_replace_epochs_and_phases_become_badges`,
      `test_status_shows_a_friendly_round_line`, `test_launch_prints_progressive_phase_lines`,
      `test_summarize_completion_names_paths_checks_cost_and_hints`, `test_swarm_stop_renders_the_rich_close_summary`,
      `test_stop_command_still_ends_the_swarm`, the 45 `wave4c` desktop checks and the RTL/notification rows of
      `browser_verify.mjs`
- [x] Error boundaries per tab/canvas with reload card; `waiting_reason` explainability banner — *OBS-05,
      UX-09*: `11b-resilience.js` wraps each tab and canvas in a boundary with a reload card, first-load 503
      renders an error chip with the real reason plus Retry, and the projection explains an idle room —
      `test_waiting_reason_is_none_while_active_and_explains_idle_rooms`, the `UI-03`/`UX-10` rows of
      `browser_verify.mjs`
- [x] Patch ordering, responsive breakpoints, diff virtualization, flamegraph edges, `scope_metrics_json`,
      IIFE module closure in `build.mjs` — *OBS-06/07/09*: `/flamegraph` now carries declarative control-flow
      edges, per-kind counts and synthetic retry spans; `record_scope_metric` keeps per-scope counters
      (`gate_blocks`, `submit_rejections`, `steers_delivered`, `worktree_conflicts` are wired at the call
      sites, the rest are derived) and `/state` exposes them as `scope_metrics_json`; the Files tab windows a
      pathological diff without changing an ordinary one; `build.mjs` bundles 29 ES modules (four new:
      `00-notify`, `00-rtl`, `11b-resilience`, `13b-settings`) into one IIFE — 
      `test_flamegraph_edges_and_retry_spans`, `test_scope_metrics_merge_recorded_and_derived_values`,
      `test_cancelled_turn_flushes_partial_token_estimates`, the `OBS-06` checks in `wave4c.test.mjs`

Evidence: `python -m pytest packages/plugin/tests/test_v27_wave4a_backend.py
test_v27_wave4a_campaigns.py test_v27_wave4a_pool.py test_v27_wave4a_watchdog.py
test_v27_wave4b_cli_steering.py -q` → `57 passed in 9.5s`, repeated 5× with the same result (the campaign
round fence was flaky against this host's coarse clock before it was pinned; see below). The same five files
plus `test_v82_watchdog_antistall.py` → `67 passed`, 5/5 runs. Desktop: `node packages/desktop/build.mjs` →
29 modules bundled, `node packages/desktop/tests/surface.test.mjs` → `ALL CHECKS PASSED`,
`node packages/desktop/tests/wave4c.test.mjs` → `ALL WAVE 4C CHECKS PASSED` (45 checks),
`node packages/desktop/tests/browser_verify.mjs` → `ALL BROWSER VERIFICATION CHECKS PASSED` (5 tabs × 3
widths, RTL, zero console/page errors). Full suite (`python -m pytest packages/plugin/tests -q --tb=short -rf`
with the two local `?viewer=` SSE cases deselected and `--basetemp` outside the checkout, Python 3.11.15) →
`5 failed, 1642 passed, 17 skipped in 607.21s`. The same command on a `c38fd4c` worktree (same host, same
interpreter, same deselects) → `6 failed, 1584 passed, 17 skipped in 586.05s`; diffing the two failure lists
gives **zero new failures** and one baseline-only failure
(`test_v25_policies_facade::test_role_profile_objects_round_trip_through_capability_code`, which fails inside
any worktree because the project root is path-derived). The five remaining local failures are the
order-dependent gate/security family (`test_gates_security_v7`, `test_v15_reliability_and_telemetry`,
`test_v25_git_wrapper_pipeline`, `test_v25_os_shell_paths`, `test_v90_google_craft`); each module passes on
its own, they fail identically on `c38fd4c`, and CI (which runs them without the local deselects) has never
failed them.

Integration notes (what "wire" actually meant this wave):

- **Worktree lifecycle API drift.** `_bus/scope_ops.py` had made `worktree_register`/`worktree_mark_cleaned`
  keyword-only and dropped `worktree_list`, while `_bus/campaigns_audit.py` still carried the older public
  copies — so `bus.worktree_register(conn, scope, path)` (the documented public call, and what
  `test_v25_arch08_dead_code` / `test_v25_2_dual_db_lifecycle` use) raised `TypeError`, and the exported
  surface depended on submodule import order. The three functions now have one owner (`scope_ops`), keep the
  positional `wt_path`, return the stored row, are marked `PUBLIC_COMPAT_API`, and the duplicates were removed
  from `campaigns_audit`. `worktree_list` is restored.
- **SILENT-04 round fence.** `_campaign_round_has_new_work` compared `ended_ts > started_ts + 1e-6`. On this
  host `time.time()` is coarse enough that 2000 consecutive reads are identical, so a lane submitted right
  after `epoch_start` tied with the epoch and the round reported `campaign_round_already_advanced` (~1 run in
  5 when the whole suite ran). A clock-slack epsilon was rejected: it also made the duplicate
  `subagent_stop` + `hive_submit` call advance a third epoch. The fence now resolves a same-tick tie by step
  creation order against a `runtime_kv` marker (`campaign_round_last_step`) written when a round is closed,
  which is exactly the "already consumed" fact the fence needs.
- **LIFE2-05 changed behaviour on purpose.** The host-store-absent branch used to purge a partition on age
  alone; it now keeps the partition and prunes only blobs, with `kept_no_host_store` in the report.
  `test_protection_wins_over_the_age_rule_without_a_host_store` pinned the old (unsafe) rule and was rewritten
  as `test_partition_is_kept_when_the_host_store_is_absent`.
- **Local harness landmine (not a code defect, documented not fixed).** `test_v25_ops_recovery.candidate_tree`
  copies `REPO_ROOT`; when pytest's temp base lands *inside* the checkout (`<repo>/pytest-of-user/...`, which
  `pytest-of-*/` in `.gitignore` anticipates) `shutil.copytree` descends into its own output and the run
  becomes recursive. Every full-suite number above was produced with `--basetemp` outside the checkout. Adding
  `pytest-of-*` to that test's ignore list is the durable fix; it is left as a Wave 5 harness item so this
  wave's diff stays on behaviour.

Residual deferrals for Wave 4: no CI run covers this commit yet (CI runs the two deselected SSE cases and the
five local order-dependent failures do not reproduce there); `time_to_first_edit_ms` and `wasted_turn_ratio`
are exposed/derived but have no write site yet; the browser verification is local Chromium only.

### Wave 5 — bench expansion, CI parity, release

Wave 5 lands in two recorded segments: **5A** — receipt privacy and reproducibility, this entry — and
**5B** — CI gate parity, the release-document sweep and the annotated `v27.0.0` tag, not started. The
rows 11–15 scenarios themselves landed at `07026e2` and are unchanged by 5A.

- [x] Bench rows 11–15 implemented and green
- [x] Tagged-run receipts archived under `docs/v27/receipts/` — regenerated in 5A so no committed record
      carries a host path; the archived receipt names the tag line `v27.0.0-wave5`, which is **not** a git tag
- [x] CI runs `browser_verify.mjs` and `check_tool_namespaces.py`; `host-doctor` resolves the real `hermes` version (5B)
- [x] Tracked scratch `notes.md` removed; `CHANGELOG.md`, `ARCHITECTURE.md`, `SUPPORT-MATRIX.md`, `ROADMAP.md` updated before the tag (5B)
- [x] Version lockstep holds across `plugin.yaml`, `__init__.py`, `bus.py`, both `SKILL.md` files, `.hermes-package.json` and the regenerated `plugin.js` (5B)
- [ ] Annotated `v27.0.0` tag cut — **not done by design**: the tag is cut on the reviewed prep commit, and no
      `v27.0.0` receipt exists yet

#### Wave 5A — receipt privacy and reproducibility (`done`)

**The defect.** The Wave 5 receipt and its fifteen records committed absolute local paths inside their
evidence: `C:\Users\<user>\AppData\Local\Temp\pytest-of-user\pytest-5541\test_scenario_scenario_11_0\…`
appeared in worktree, oracle, board and scratch-directory details, in five encodings (native,
JSON-doubled, JSON-quadrupled, forward-slash and drive-less). A receipt is committed and archived
forever, so that is a privacy leak — it names the contributor and their home directory — and a
reproducibility defect: no other host can produce the same file, so a diff between two runs is noise.

**The fix.** `packages/plugin/tests/swarmbench/redact.py` (new) rewrites each local root to a stable
label and keeps the tail verbatim, so the evidence still means what it said:

| found | written |
|---|---|
| `C:\Users\<name>\AppData\Local\Temp\pytest-of-<name>\pytest-7\bench\scenario-11\wt\ab12\app.js` | `<tmp>\pytest-of-<user>\pytest-7\bench\scenario-11\wt\ab12\app.js` |
| `C:/Users/<name>/projects/app.js`, `/home/<name>/app.js`, `/Users/<name>/app.js`, `/root/app.js` | `<home>/…` |
| ``git -C C:/Users/<name>/…/wt/4938a status`` | ``git -C <tmp>/…/wt/4938a status`` |

The rules are **shape-based, not environment-based** — deliberately: `tempfile.gettempdir()` on this
host resolves *into the checkout* (the sandbox refuses writes under the system temp), and an
env-rooted sanitiser would have relabelled the repository as `<tmp>`. Shapes are matched in every
encoding the evidence uses, the trailing username is scrubbed exactly-case (`<user>`) so a project
name such as `MAHDI-AQ` is never mistaken for a person, and run ids, worktree shas, hashes, scope ids
and whole commands are left alone. The step is deterministic and idempotent: same evidence, same
bytes, any host, any `TMPDIR`.

It is applied at **three** serialisation points so no path can slip past: `record.build_record`
(the in-memory record already matches its file), `record.write_record`, and `runner.write_receipt`
(whose rows are built from `Outcome` objects — including scratch and worktree paths that never
touched a record file). Every record now carries `swarmbench.redaction = {version, home, temp, user}`,
so an archived receipt can say which rules produced it without re-leaking what they removed.

**Tests added.** `test_receipt_redaction.py` (21 tests): the rule in all seven encodings, home/temp
roots, meaning preservation (file names, relative paths, commands), determinism under a hostile
`TMPDIR`, idempotence, a hand-built record and an outcome-built receipt that both must reach disk
clean, and a scan of every archived file for host paths, the username and credential-shaped tokens.
`test_swarmbench.py::test_records_carry_no_host_paths_or_usernames` checks the fifteen records the
live run just wrote, so a regression fails the suite rather than quietly archiving.

**Evidence.**

```
$ python packages/plugin/tests/swarmbench/runner.py --receipts docs/v27/receipts --tag v27.0.0-wave5
01 PASS P3 … 15 PASS P5 …            (15/15 PASS, production gaps 0)
receipt: docs/v27/receipts/swarmbench-v27.0.0-wave5-07026e2.json
$ python -m pytest packages/plugin/tests/swarmbench -q
46 passed, 1 warning in 78.10s
```

The receipt records `tag: "v27.0.0-wave5"`, `tag_commit: ""` (no such git tag exists — no `v27.0.0`
claim), `git_describe: v26.0.0-11-g07026e2-dirty`, `commit: 07026e2`, `suite.all_passed: true`,
`production_gaps_open: 0`, and each row's metrics: wasted `0.00%` (row 6 `12.50%` and row 14 `20.00%`
are the two rows that inject a failure by design and say so), interrupts `0`, cold start
`0.17 s`–`1.51 s` against the `10 s`/`20 s` targets, survival `100%`.

Hygiene scan over the regenerated archive — 16 files, 299,709 bytes:

| token | occurrences |
|---|---|
| `C:\Users`, `C:/Users`, `/Users/`, `/home/`, `/root/`, `AppData` | `0` |
| the username (`<owner-handle>`, case-sensitive) — bare or as a path segment | `0` |
| `pytest-of-<name>`, `sk-`, `Bearer `, `api_key`, `password`, `token=` | `0` |
| labels written instead | `<home>` ×122, `<tmp>` ×30, `<user>` ×40 |

The superseded receipt `swarmbench-v27.0.0-wave5-5762499.json` (and the fifteen records beside it)
was deleted, not edited, in the same change.

**Residual caveats.**

- A receipt cannot contain its own commit: `commit`/`git_describe` name the tree that was measured
  (`07026e2`, dirty) and the receipt lands in the next commit. The `v27.0.0` receipt written at tag
  time will name its own tag commit; until then `tag_commit` stays empty by design.
- Evidence on this host reads `<home>\Projects\MAHDI-AQ\hermes-swarm-native\swarmbench-run-…`, not
  `<tmp>\…`: the sandbox refuses writes under the system temp, so `tempfile.mkdtemp()` falls back to
  the checkout and the checkpoint *is* the repository. The label is still stable and carries no
  username; a host with a writable temp root writes `<tmp>\…`.
- Run ids (`pytest-5541`, `test_scenario_scenario_12_0`, `swarmbench-run-zn5rf8vg`), worktree shas and
  `generated_at`/`host.python` are kept deliberately: they say when and with what, not who or where.
- A temp root outside every known shape (`D:\scratch`) keeps its drive-relative prefix; its username
  is still scrubbed, but the prefix itself is not relabelled.
- `runner.main()` still roots its scratch tree at `tempfile.gettempdir()`. `test_partial_run_archives_no_receipt`
  now pins `tempfile.tempdir` so the suite leaves nothing in the checkout, but a *manual* run in a
  sandboxed checkout still drops a `swarmbench-run-*` directory there (deleted before this commit). A
  `.gitignore` line is the durable fix and is outside this change's file scope.
- No CI run covers this commit yet; every number above is this host, Python 3.14.9 (`.venv-check`),
  pytest 9.2.0.

#### Wave 5B — CI gate parity, release documents and the `27.0.0` lockstep (`done`; tag cut in 5C)

**Version lockstep `26.0.0` → `27.0.0`.** `packages/plugin/plugin.yaml` is the source of truth and the other copies
follow it: both bundled `skills/*/SKILL.md` frontmatters, `packages/desktop/.hermes-package.json`, the four Python
manifest fallbacks (`_policies/config.py::MANIFEST_VERSION_FALLBACK`, `_bus/pool.py` ×2, `_hooks/state.py` ×2,
`_board/room_auth.py`), and the regenerated `plugin.js` (`PLUGIN_VERSION_FALLBACK`). Nothing else about the runtime
moved: `__init__.py` and `bus.py` read the manifest version through the one parser, so they carry no literal.
the schema was `9` at the v27 tag, `LINEAGE_SCHEMA_VERSION` stays `2`, Board API stays `"v": 3`, and the public surface is
unchanged at 9 tools / 18 hooks / 6 commands / 2 skills.

**CI gate parity (`.github/workflows/ci.yml`).**

- `v27-*` joins the push triggers (`v26-*` is kept), so this branch runs CI on every push rather than only on PRs.
- New `Tool namespace gate` step in the Windows/macOS/Linux matrix:
  `python scripts/check_tool_namespaces.py --ours packages/plugin/plugin.yaml`. A colliding tool name exits `1`, a
  missing manifest exits `2`, so the gate fails instead of passing quietly, and it now runs on all three OSes.
- New `desktop-browser` job (ubuntu-latest): builds the bundle, installs the repository's **own** dev-only test
  package (`packages/desktop/tests/package.json`: Playwright, esbuild, React 19, `@tanstack/react-query` — the
  supported path that already existed, so no third-party service and no app internals are involved), runs
  `npx playwright install --with-deps chromium`, then gates on
  `node packages/desktop/tests/browser_verify.mjs --screenshots …` and uploads the screenshots. The shipped
  `plugin.js` still has zero npm dependencies; only the harness resolves these modules.
- `host-doctor` receipt: the step had no `HERMES_HOME`, so `hermes --version` resolved the launcher against the
  default home and the artifact recorded `CLI missing` on a host where the CLI had installed fine. It now sets
  `HERMES_HOME`, resolves the binary explicitly (`command -v hermes` → `$HERMES_HOME/src/.hermes/bin/hermes` →
  `$HOME/.local/bin/hermes`), keeps stderr (the launcher prints its repair hint there), records `hermes_bin=` plus
  `hermes=`, and exits `1` when the version cannot be read rather than archiving `CLI missing` as a result.

**Release documents.** `CHANGELOG.md` gains a `27.0.0` entry (all five waves, the lockstep, SwarmBench `15/15`, the
receipts) with `25.1`/`25.2`/`26.0.0` history untouched; `docs/ROADMAP.md` v27 row moves to *release candidate*;
`docs/SUPPORT-MATRIX.md` carries the rc as the current tree with the new run's counts and the new CI rows;
`docs/ARCHITECTURE.md` states the current manifest version and marks its §2 inventory as the frozen `cf2d47e`
measurement; `docs/SWARMBENCH.md` records the release status of the fifteen rows; `README.md`, `SECURITY.md`,
`PRIVACY.md`, `CONTRIBUTING.md`, `AGENTS.md` and `.github/PULL_REQUEST_TEMPLATE.md` stop claiming `26.0.0` as the
source version. No test count is quoted in `README.md` or `CONTRIBUTING.md` (the CI `docs` job fails if one is).

**Scratch hygiene.** `notes.md` was removed in `2e697a4` and is absent from `git ls-files`; `git ls-files` also
shows no `*.log`/`*.txt` run debris and no `pytest-of-*` or `swarmbench-run-*` path. `.gitignore` gains
`swarmbench-run-*/` — the durable half of the caveat 5A left open, because a manual `runner.py` run in a sandboxed
checkout roots its scratch tree at `tempfile.gettempdir()`, which resolves back into the repository.

**Evidence** (this host — Windows 11, CPython 3.14.9, pytest 9.2.0, Node 26.4.0):

```
$ node packages/desktop/build.mjs
Built packages/desktop/plugin.js v27.0.0 from 29 modules (26568 lines, 1165781 bytes, ... node --check OK)
$ node packages/desktop/tests/surface.test.mjs
ALL CHECKS PASSED
$ node packages/desktop/tests/browser_verify.mjs
ALL BROWSER VERIFICATION CHECKS PASSED        (123 checks, 5 tabs x 3 widths, RTL, zero console/page errors)
$ python3 scripts/check_tool_namespaces.py --ours packages/plugin/plugin.yaml
OK disjoint — 9 + 7 tools, 0 collisions        (exit 0)
$ python3 scripts/install.py --hermes-home <throwaway> --dry-run / (install) / --verify
exit 0 / exit 0 / verify: OK (version=27.0.0, files=165, skills=['swarm', 'swarm-cooperation'])
$ <the docs job's own python block over README/SUPPORT-MATRIX/CONTRIBUTING>
canonical version: 27.0.0 (desktop: 27.0.0)
docs consistency: OK
$ python3 -m pytest packages/plugin/tests --collect-only -q
1696 tests collected
$ python3 -m pytest packages/plugin/tests -q --tb=no --basetemp <outside the checkout>
1 failed, 1678 passed, 17 skipped in 553.08s
```

The single local failure is `test_v11_ade.py::test_v11_zombie_nudger_persisted_mute_progress_epoch_and_runtime_silence`,
which reads `threading.Timer._is_stopped` — an attribute CPython 3.14 removed, inside an `assert … or True` line the
test never needed. It passed on the CPython 3.11.15 interpreter CI uses (`2 passed in 1.22s` for it and the README
oracle together), so it is an interpreter-API artefact of this host, not a v27 regression; the test itself is
untouched. `test_v25_ux_commands.py::test_readme_status_claims_point_at_the_live_ledger` failed on the first run of
this prep because the rewritten README had dropped the words *not published*; the README was corrected and that
test now passes on both interpreters.

`1696` is this host's collection (CPython 3.14.9, Windows); CI on 3.11 collects `1674`, which is the number recorded
in `docs/SUPPORT-MATRIX.md`. CI run 49172018320 at `07026e2` is the green 5/5 base this prep sits on.

**Residual caveats.**

- **Resolved in 5C**: the annotated `v27.0.0` tag and its receipt. The tag now exists (object `08c9372` at
  `5aad76d`) and `receipts/swarmbench-v27.0.0-5aad76d.json` is the tagged-run proof — see the Wave 5C section
  below. This caveat is kept in its original tense so the 5B record still reads as it was written.
- `desktop-browser` runs on ubuntu-latest only. The SSR surface contract is the cross-platform gate (three OSes) and
  Chromium's layout engine is what the browser harness tests, so one OS covers the check without tripling the
  Chromium download on every run.
- The prep commit has no CI run of its own yet; the gates it adds are exercised locally above and will run on push
  (`v27-*`), which is also the first time `desktop-browser` and the namespace step execute on GitHub runners.
- The Wave 4 row remains local-only; run 49172018320 at `07026e2` is the first CI coverage of a tree containing Wave
  4, but the commit that *landed* Wave 4 (`5762499`) has no run of its own.

#### Wave 5C — the annotated `v27.0.0` tag and the tagged-run receipt (`done`)

**Tag.** Cut at the commit the green run measured, and pushed as an explicit refspec so nothing else could
ride along:

```bash
$ git rev-parse HEAD
5aad76d8494d0cd96eb57eee0ef50c8fe1e9065e
$ git status --porcelain            # empty: the tree is clean, so describe cannot say -dirty
$ git tag -l 'v27*'                 # empty before the cut
$ git tag -a v27.0.0 5aad76d -F <release message>
$ git push origin refs/tags/v27.0.0
 * [new tag]         v27.0.0 -> v27.0.0
```

Read back on both sides — the object is annotated, its peeled commit is the release commit, and the remote
holds the same object:

```bash
$ git cat-file -t v27.0.0
tag
$ git rev-parse v27.0.0
08c9372b6972e7335b9dcf72afcb717d0ccdbb9d
$ git rev-parse 'v27.0.0^{commit}'
5aad76d8494d0cd96eb57eee0ef50c8fe1e9065e
$ git ls-remote --tags origin 'refs/tags/v27.0.0*'
08c9372b6972e7335b9dcf72afcb717d0ccdbb9d    refs/tags/v27.0.0
5aad76d8494d0cd96eb57eee0ef50c8fe1e9065e    refs/tags/v27.0.0^{}
$ git describe --tags --always --dirty
v27.0.0
```

**The tagged tree's gates** (CI run [49189565557](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49189565557),
`headSha` `5aad76d…`, all six jobs `success`, read back with `gh run view --json jobs`): ubuntu
`1668 passed, 29 skipped`, macOS `1669 passed, 28 skipped`, Windows `1676 passed, 21 skipped`, `1697`
collected; desktop `138` SSR surface checks (`12` of them `LaneDetail`) plus `135` headless-Chromium
checks; host doctor `27.0.0` with 9 tools and 18 hooks; docs consistency `OK`. Nothing was pushed
between the run and the tag.

**Count correction (2026-12-14, post-tag).** The gate sentence above first read `97` surface checks with no
Chromium figure. Read back from the run's own job logs (`gh run view 49189565557 --log`), the ubuntu
`Desktop SSR surface checks` step prints `138` lines beginning `ok` (`12` of them name `LaneDetail`) and the
desktop-browser `Headless Chromium verification` step prints `135`; the post-tag docs commit reports the same
pair in run [49192119733](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/49192119733). The annotated
tag message was cut at `5aad76d` before this correction, so it still quotes `97`; the tag object `08c9372` is
left untouched and this entry is the corrected reading.

**Receipt.** The runner measured the clean tagged tree — the tag object already existed, so `tag_commit` is
the real commit rather than an empty string:

```bash
$ python3 packages/plugin/tests/swarmbench/runner.py --receipts docs/v27/receipts --tag v27.0.0
SwarmBench summary
01 PASS … 15 PASS            (15/15 rows, production_gaps_open 0)
receipt: docs/v27/receipts/swarmbench-v27.0.0-5aad76d.json
```

`tag` `v27.0.0`, `tag_commit` `5aad76d8494d0cd96eb57eee0ef50c8fe1e9065e`, `commit` the same SHA, `git_describe`
`v27.0.0`, `generated_at` `2026-12-14T01:24:23Z`, `suite` `{scenarios_total: 15, passed: 15, failed: 0,
all_passed: true, production_gaps_open: 0}`, 15 rows and 15 embedded records, `316/316` checks passed.

**Sanitisation.** Every embedded record carries `swarmbench.redaction = {version: 1, home: <home>, temp:
<tmp>, user: <user>}`. A scan of all 17 archived JSON files for `C:\Users`, `C:/Users`, `/home/`, `/Users/`,
`AppData`, `pytest-of`, the host user name and credential-shaped tokens (`ghp_…`, `sk-…`, private-key
headers) returns **zero hits**, and each of the fifteen sidecars is byte-identical to the record embedded in
the tagged receipt (`test_receipt_redaction.py` → `21 passed`).

**The archive check had to learn the second receipt.** `test_archived_receipt_matches_the_committed_records`
compared *every* archived receipt against the fifteen sidecars, which can only describe one tree — so the
pre-tag receipt (`…-wave5-07026e2.json`, commit `07026e2`, `tag_commit` empty by design) failed the moment the
tagged run rewrote the sidecars. Deleting the pre-tag proof was not acceptable, and pointing the sidecars at
it would have been a lie about which tree was measured. The test now (a) still requires the receipt that
measured the sidecar tree to match all fifteen sidecars byte-for-byte, (b) requires **exactly one** receipt to
claim that tree, so a stale *live* receipt still fails, and (c) requires every older receipt to stay
internally consistent and to carry the commit its own embedded records name.

```bash
$ python3 -m pytest packages/plugin/tests/swarmbench -q
46 passed, 1 warning in 94.60s
```

**Not claimed.** No GitHub Release object and no marketplace listing accompany the tag. The release is the tag,
the green run at that commit, and the archived receipt; the post-tag documentation commit sits on top of
`5aad76d` and leaves the tag where it is.
