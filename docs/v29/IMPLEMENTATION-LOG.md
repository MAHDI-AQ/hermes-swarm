# v29 implementation log

The only place where v29 work is recorded. A row is filled from a command that ran in this tree, or it
stays empty. **No row may claim a status this file cannot support with a command, a commit and a CI run
id.**

## The sequential rule

**No wave starts until the previous wave's landing commit has its own pushed green CI run.** The order is
fixed — `Wave 29.0` → `Wave 29.6`, one wave per landing commit, never two waves in one unverified commit.
A wave's row is complete only when the CI cell names the run that measured **that exact pushed SHA**; a
tree that is green locally but unpushed is `in progress`, never `done`.

Plan and invariants: [`V29-PROPORTIONAL-EXCELLENCE-PLAN.md`](V29-PROPORTIONAL-EXCELLENCE-PLAN.md) ·
[`docs/ROADMAP.md`](../ROADMAP.md).

## Wave status

`Status` is one of `not started` (no work in this tree), `in progress`, `blocked` (the same cell names the
blocker and the next action), `done`. `Commit`, `CI run` and `Tests` are `—` until a wave produces them;
files that appear in the working tree without an evidence row do not change a status.

| Wave | Scope | Status | Commit | CI run | Tests | Notes |
|---|---|---|---|---|---|---|
| **29.0** | Per-seat cost, token & latency forensics profiler: `_bus/finops_forensics.py` (`tokens_in`/`tokens_out`/`cache_read`/`cache_write`/`reasoning_tokens`, `wall_active_s` vs `resumption_idle_gap_s`, `domain_tool_calls` vs `protocol_tool_calls` + `protocol_rejections_count`, `orchestration_overhead_ratio`), `CostResult`-based `estimated_api_equiv_usd` alongside `reported_cost_usd`, `/swarm telemetry [scope_id]`, Cockpit Seat & Protocol-Overhead HUD | done | `ee41d2b` (integration merge of `wave/29.0`) + `41c0cda` (landing log) + `bb3eacb` (integration fixes: coalesced FinOps flush, condensed help, regenerated `§2` inventory) | [run 50202550332](https://github.com/MAHDI-AQ/hermes-swarm/actions/runs/50202550332) at `bb3eacb`, 8/8 jobs success (ubuntu 3.11/3.13/3.14, macos 3.11, windows 3.11, desktop browser, host doctor, docs consistency) | `python -m pytest packages/plugin/tests/test_v29_00_forensics_profiler.py -q` -> `8 passed in 0.84s`; focused coalescing/help/wave-29 regression (`test_v24_wave1_cold_and_budget.py::test_w12_coalesced_budget_flusher_pooled_conn_and_freeze_100`, `test_v26_wave3_elastic.py::test_swarm_help_stays_one_word_per_intention`, `test_v29_00_forensics_profiler.py`) -> `10 passed`; telemetry/commands/board regression (`test_v15_reliability_and_telemetry.py`, `test_v24_wave2_board_perf.py`, `test_v25_ux_commands.py`, `test_v28_07a_board_messaging.py`, `test_v28_07b_board_ui.py`, `test_board_ui.py`, `test_v28_22_marketplace_compliance.py`, plus wave-24-wave1 and wave-26-wave3 files) -> `148 passed, 1 failed` (the lone failure is the host-only `test_live_host_doctor_and_validate_pass_on_packages_plugin`, which exits `hermes: no dependency environment is committed for this install; run hermes pm repair` on this host; the blocking host doctor job passed in CI); `node packages/desktop/build.mjs` -> built v0.28.0 clean; `node packages/desktop/tests/surface.test.mjs` -> `ALL CHECKS PASSED`; `node packages/desktop/tests/browser_verify.mjs` -> `ALL BROWSER VERIFICATION CHECKS PASSED`; `python scripts/verify_doc_truth.py` -> `doc truth: OK` | Merged `wave/29.0` (`42b4925`) into `v28-master` with `--no-ff`; zero merge conflicts (v28-master only changed the v29 plan doc). Integration fixes `bb3eacb`: FinOps hook attribution now queues in RAM and flushes inside the existing coalesced budget/span transaction (restores the zero-inline-write contract on read-only tool turns), `/swarm telemetry` folded into the help line to keep `<= 14` lines, and `docs/ARCHITECTURE.md` `§2` inventory regenerated. No version bump (lockstep stays `0.28.0` until Wave 29.6), no schema/DDL change. |

## How a row is filled

- **Commit** — the wave's landing commit SHA on `v28-master`. A wave split into segments records the
  segment SHAs in the same cell and the wave rows in *Wave evidence* below.
- **CI run** — the run id / URL, the jobs that ran and their conclusion, for the SHA in the previous
  cell.
- **Tests** — the exact command and its result line (`N passed, M skipped`, or
  `node packages/desktop/tests/surface.test.mjs` → `ALL CHECKS PASSED`). A claimed test with no command in
  this log is not evidence.
