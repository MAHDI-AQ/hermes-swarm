# SwarmBench — the v26.0 continuous verification suite

Ten end-to-end scenarios that exercise the plugin the way a live swarm does, then assert the
same four programme metrics on every row. A wave that improves a feature but regresses a metric
does not ship (`docs/v26/AUTONOMIC-SWARM-PLAN.md`, "Quantitative exit targets").

```bash
python -m pytest packages/plugin/tests/swarmbench -q             # all ten rows
python -m pytest packages/plugin/tests/swarmbench -q -k scenario_03
python packages/plugin/tests/swarmbench/runner.py                # manual run, prints a summary
```

One environment note: on a machine with a local `hermes-agent` checkout, a **bench-only** pytest
run can fail row 10 with `404/500` from the dashboard client. The tests' own `conftest.py`
restores `sys.path`/`sys.modules` between tests and drops `fastapi` (it lives under the discovered
`hermes-agent` root), so the next row imports a second class set and `include_router` cannot wire
the copied routes. CI and the full `pytest packages/plugin/tests` run import `fastapi` at
collection and are unaffected; importing it before a bench-only run (`python -c "import fastapi;
import pytest,sys; sys.exit(pytest.main([...]))"`) is green.

Nothing here needs a network, an API key, a provider SDK or a real subagent.

## What runs

| # | Scenario | What it proves |
|---|---|---|
| 1 | P3 one-file static app | `profile: auto` estimates `P3`; the built-in HTML/JS oracle runs **inside** `hive_submit`; one builder + one judge; zero coordinator overhead; `< 10 s` to first builder action |
| 2 | P7 overlapping feature | every lane's project-root write is rewritten into its own worktree (`0` path errors); the merge queue's conflict chain reaches `@refinery`/`@verifier`; the close is verified |
| 3 | Human live co-editing | an operator edit to `README.md` plus a dropped `logo.png` are classified as the human's, never as `project_root_escape`; `0` interrupt; the merge keeps the human file |
| 4 | P5 knowledge synthesis, non-git | a plain folder runs through shadow git; the doc oracle governs the submit; the verifier's independent check is recorded |
| 5 | Cross-session archive and prune | after close, the host's session rows are deleted; `hive_scope(history)` still lists the swarm with verdicts, cost, summary and steps |
| 6 | Flaky / bad-lane recovery | a lane ships a broken relative link, the builtin markdown oracle rejects it once, the fixed submit lands; a dead lane's reshape is typed, not a crash; exactly one injected failure |
| 7 | Provider outage and laptop sleep | `429` + `ConnectionRefused` from the mock provider park the lane with `0` burned attempts; a simulated 4 h tick jump does not kill it; `/swarm resume` is clean and idempotent |
| 8 | Non-git undo exact restore | after a rewrite, an add and a delete, undo returns the folder byte-for-byte (sha256 per path) |
| 9 | Partial harvest | two verified lanes land, the blocked lane is excluded from the tree and named in the manifest with `queue_state: no_branch`, the scope is cancelled (not force-closed) and `swarm.db` is kept |
| 10 | Phone-remote cockpit | the board payload is API `v3`, under 96 KB at `board_limit=20`, carries the live scope; a foreign viewer is refused |

Rows 1–3 and 9 are the Wave 1 exit targets, 4–5 and 10 the Wave 2/3 surfaces, 6–8 the recovery
work. The numbering is the bench's; the right-hand column is the plan row it proves.

## The mock model

`mock_model.py` is a deterministic loopback SSE server (`127.0.0.1`, ephemeral port). A scenario
supplies a pure `policy(messages, turn) -> reply`; the harness posts an OpenAI-shaped
`/v1/chat/completions` request with `stream: true`, parses the `data:` frames, assembles streamed
tool-call argument deltas and stops on `[DONE]`. Fault injection is `{"fault": "429"}` or
`{"fault": "refused"}` (the socket is closed).

`ModelClient` refuses any URL that is not loopback, so a scenario cannot silently reach a
provider, and no scenario may name a provider or pin a model — both are asserted in
`test_swarmbench.py`.

## What is real, and what is faked

Real: scope open/launch (`hive_scope`), profile estimation, the 200 ms toolchain preflight, the
`pre_tool_call` guard (path virtualization, clamps, claims, escape attribution), `hive_spawn`'s
worktree provisioner, `hive_submit` (contract + evidence + in-submit oracle), the close gate and
completion receipt, lineage/archive reads, the close capsule, shadow git, `harvest_partial`,
`undo_scope_git`, provider park/resume, and the FastAPI board routes.

Faked, and only these: the host's `PluginContext` (`_Ctx` — `dispatch_tool` returns a fake
subagent id instead of launching a model process), the host `state.db` (a minimal
`sessions`/`model_usage`/`messages` store so close capsules have per-member cost and turns), and
the model itself (the SSE server above). No production module is imported through a private
shortcut that the host loader would not take.

## Records

Each scenario writes one JSON record in the shape of `docs/v25/finding.schema.json`
(`audit_id`, `auditor`, `commit`, `domain`, `findings[]` with `BENCH-01`…`BENCH-10`) plus a
`swarmbench` sidecar carrying the metric numbers. Two documented deltas from the v25 schema are
asserted by the suite itself: `audit_id` accepts `v26-…`, and `auditor` accepts `swarmbench`.
Every `findings` item is validated against the **unmodified** audit subschema, so the shape really
is shared.

Records land in a per-run temp directory by default. Set `SWARMBENCH_RECORD_DIR` to keep them
(CI uploads them as an artifact). `SWARMBENCH_ONLY=1,4` narrows a run.

## Metric definitions

| # | Metric | Definition | Target |
|---|---|---|---|
| 1 | Wasted guard / retry turn ratio | `(gate_blocks + rejected_hive_submits) / child_turns` | `< 2%` |
| 2 | False-positive human interrupts | unresolved human escalations + `needs_you` + escape-latch blocks on a non-ambiguous goal | `0` |
| 3 | Cold start | scope launch → first builder tool call (monotonic clock) | `< 10 s` P3, `< 20 s` P5/P7 |
| 4 | Cross-session and post-prune survival | verdicts, cost, summary, steps and capsule still readable from a later session after host rows are pruned | `100%` |

Counters come from the plugin: gate blocks are the guard's own `{"action": "block"}` decisions,
rejected submits are `hive_submit` payloads with `ok: false`, turns are the child tool calls the
scenario issued through the hook.

Two rows exempt one metric **by design, and say so in the record**:

* row 6 skips metric 1 — it injects exactly one failure to prove recovery, so the honest bar is
  "one injected failure, no cascade" (asserted directly);
* row 7 skips metric 2 — a provider outage is precisely when a human *should* be told.

## Production gaps: all eight closed

The first ten-row run recorded eight production gaps instead of failing the suite outright.
All eight are fixed, each with a regression test that drives the production code path, and the
bench was rerun green afterwards: **15/15 tests pass** (the ten scenarios plus the record-schema,
metric-gate, mock-model and plan-coverage checks) and **no production gap is open** — every
record's `production_gaps` list is empty. The field stays in the record shape so a future
finding is reported rather than swallowed.

| # | Gap the first run recorded | What changed | Where | Pinned by |
|---|---|---|---|---|
| 1 | Shadow git treated a plain folder that merely *sits inside* a checkout as a git work tree (it stripped `GIT_CEILING_DIRECTORIES`), so `ensure_shadow_repo()` refused it | `is_git_work_tree()` now asks whether the enclosing repository actually owns the folder; an unowned folder gets the separated git-dir/work-tree pair, a genuinely tracked subdirectory is still refused | `packages/plugin/_runner/shadow_git.py` | `test_plain_folder_inside_a_checkout_gets_a_shadow_repo`, `test_tracked_subdirectory_still_refuses_a_shadow_repo` |
| 2 | `undo_scope_git` answered `not_a_repo` for a non-git root, so `/swarm undo` could not restore a plain folder | it routes a non-git root through its shadow repository (`method: shadow-restore`, undo receipt recorded); a root with no shadow repo still refuses `not_a_repo` | `packages/plugin/_tools/scope_lifecycle.py` | `test_undo_scope_git_restores_a_non_git_scope_through_shadow_git`, `test_undo_scope_git_still_refuses_a_non_git_root_without_a_shadow_repo` |
| 3 | `shadow_git.undo` was a reset, not a restore: files the swarm *added* survived | undo removes paths the baseline tree does not contain (project root only, ignored vendor trees untouched), so the folder returns byte-for-byte | `packages/plugin/_runner/shadow_git.py` | `test_shadow_undo_removes_added_paths_and_restores_bytes` |
| 4 | `harvest_partial` could not name a lane that died before it produced a branch, so owed work vanished from the manifest | owed lanes are appended to `unverified` with `queue_state: no_branch`, their step id and a backlog follow-up | `packages/plugin/_tools/scope_lifecycle.py` | `test_harvest_partial_names_a_lane_that_produced_no_branch` |
| 5 | A judge's report write was refused in a non-git scope — no lane scratch dir existed to route it into | the guard mints the confined per-owner/per-scope scratch it owns and publishes the report as a CAS artifact; a write outside the project root is still refused | `packages/plugin/_hooks/pre_tool.py` | `test_gap5_judge_report_routes_to_cas_without_lane_scratch`, `test_gap5_judge_still_cannot_write_outside_the_project_root` |
| 6 | The conflict chain could create a `verify-integrate` lane with no claimable step, so the close gate refused and the run had to force | the chained verifier is released (its dependency cleared, idempotently) once the refinery submits, so it can be claimed, verified and the conflict settled | `packages/plugin/_bus/autonomic.py` | `test_conflict_chain_verifier_is_released_once_the_refinery_submits`, `test_conflict_chain_is_claimable_when_repaired_through_re_ensure` |
| 7 | `GET /swarms` refused an unrouted fresh session (`403`) while `hive_scope(action='history')` answered the same caller | archive reads key on the *authenticated* session instead of the routed viewer; a routed leaf worker is still fenced | `packages/plugin/dashboard/routes_read.py` | `test_gap7_swarms_answers_unrouted_fresh_primary_and_refuses_a_worker` |
| 8 | `POST /say` returned `400` for the room owner's own session, because a room-wide message names no `to` | a room-wide `say` posts to the room scope (`to_session=''`, `room_wide: true`) and wakes no member; a worker's `say` is still refused | `packages/plugin/dashboard/routes_write.py` | `test_gap8_owner_can_say_into_the_room_and_a_worker_cannot`, `test_gap8_lane_targeted_say_still_requires_a_recipient` |

The regression tests live in `packages/plugin/tests/test_v26_wave4_swarmbench_gaps.py` (gaps 1–4
and 6) and `packages/plugin/tests/test_v26_swarmbench_gaps.py` (gaps 5, 7 and 8); CI runs the
bench on every push.

### Teardown-only close gaps are gone

No row records the close gate's correct refusal as a production gap any more. Two cases existed,
and neither was a product defect:

* **Row 9 is terminal on purpose.** The partial harvest cancels the scope and parks one lane in
  the backlog, so there is nothing left to close. `Case.skip_close` tells the harness the
  scenario's own result is already terminal: it asserts the scope is `closed` by `cancelled`
  (and that `swarm.db` is kept) instead of closing it again, and records no gap.
* **Rows 6 and 10 leave plan lanes the scenario never runs** — row 6's broken builder and unused
  judge, row 10's surplus coder and unclaimed judge step. The gate correctly refuses a clean
  close; teardown force-closes, the forced close lands `verified`, and `Case.finish` now keeps
  the refusal as a note plus `close.gate_refused` in the record extras rather than as a finding.

The gate itself is unchanged, and the escape hatches are narrow: a forced close that lands
**unverified**, a refusal that names an unverified writer delta ("Independent verification
required…"), or any failed check still records a production gap, and `strict_close` rows still
fail outright on a refusal.

### Measured result of the rerun

| Row | Profile | Wasted guard/retry | False-positive interrupts | Cold start | Survival |
|---|---|---|---|---|---|
| 1–10 | P3 / P5 / P7 | 0.00% (row 6 exempt: it injects one failure) | 0 (row 7 exempt: an outage should ask) | `1.13 s`–`8.11 s` (target 10 s P3 / 20 s P5–P7) | 100% (row 5 after the host prunes its session rows) |

Board payload on row 10: `34,123 B` (~33 KB) at `board_limit=20` (limit 96 KB). Row 9: two lanes
landed, the blocked lane named in the manifest, scope cancelled, `swarm.db` kept.

## Non-goals

* Not a load generator: one room at a time, no concurrency stress (see `test_v24_wave2_scale_bus.py`).
* No real model: distribution shift is invisible here by construction. Release labs run the same
  ten rows against a live route; the harness only guarantees the *shape* is identical.
* No desktop rendering: the cockpit contract is asserted as JSON (`v3`, bounded size), and the
  Electron bundle has its own SSR/browser checks.
