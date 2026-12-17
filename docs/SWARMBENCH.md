# SwarmBench — the continuous verification suite

Forty-six end-to-end scenarios (v28) — ten in v26, fifteen in v27 — that exercise the plugin the way
a live swarm does, then assert the same four programme metrics on every row. A wave that improves a
feature but regresses a metric does not ship (`docs/v26/AUTONOMIC-SWARM-PLAN.md`, "Quantitative exit
targets"). Rows 1–10 are the v26 Wave 4 table; rows 11–15 are the v27 Wave 5 expansion; rows 16–46
are the v28 expansion (`SwarmBench v28`, `MAX_SCENARIO = 46`). Their receipts are archived in
`docs/v27/receipts/` and `docs/v28/receipts/` so the proof outlives CI artifacts.

**Release status (`0.28.0` tagged `v0.28.0` on `v28-master`):** all 46 rows are green — **`46/46`
PASS, `production_gaps_open: 0`** — with the pre-tag receipt
`docs/v28/receipts/swarmbench-v28.23b-46-3a7876f.json` (a pre-tag label receipt, so `tag_commit` is
empty and `git_describe` names the measured tree), followed by the post-tag `v0.28.0` receipt
committed at R2. The previous tagged release is `v27.0.0` at `5aad76d`: `15/15` PASS, receipt
`docs/v27/receipts/swarmbench-v27.0.0-5aad76d.json`, written at tag time with `tag_commit: 5aad76d…`
and `git_describe: v27.0.0`. The earlier pre-tag receipt
`docs/v27/receipts/swarmbench-v27.0.0-wave5-07026e2.json` names the tag *line* `v27.0.0-wave5`, not a
git tag, so it carries an empty `tag_commit` and `git_describe` names the measured tree instead. The
pair is the audit trail: pre-tag proof, then tagged proof.

```bash
python -m pytest packages/plugin/tests/swarmbench -q             # all fifteen rows
python -m pytest packages/plugin/tests/swarmbench -q -k scenario_03
python packages/plugin/tests/swarmbench/runner.py                # manual run, prints a summary
python packages/plugin/tests/swarmbench/runner.py \
    --receipts docs/v27/receipts --tag v27.0.0-wave5   # archive what the run measured
```

A receipt always covers all fifteen rows — it is the whole-suite proof, so `--only` narrows a run
without a receipt. `--tag` names the release *line*; while it is not a real git tag the receipt
keeps `tag_commit` empty and records the tree in `git_describe`, so a pre-tag proof never borrows
the commit of a tag it did not measure.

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
| 11 | Judge ground truth | `@verifier` reads/tests a **detached inspection worktree** at the coder's unmerged commit (the same test passes there and fails on the stale `project_root`); two lanes green alone but semantically opposed are merged onto `swarm/<scope>/integrate`, the scope's pytest oracle runs **inside** that tree, fails, `project_root` never moves, and the refreshed `integration_evidence` is bound to the tree that was tested; the refinery's reconciliation then lands and the close verifies |
| 12 | Priority steer + blinded critic | one early `steer` survives **thirty** `info` posts (rendered, watermark honest, `(+N older info posts omitted)` announced) and the teammate's next turn obeys it; a `@critic` brief is blinded (`Blinded review:` note, maker decision-fact and maker `info` post withheld), `hive_inbox` reports `hidden_maker_posts`, and the operator's steer still reaches it |
| 13 | Fork / repo lock / campaign | `POST /fork` at the v1 sequence returns a 40-hex base for **v1**, not `HEAD` v2, and the fork's first worktree holds v1's bytes; a second tab on the same repo gets the typed `attach`/`queue`/`isolated_branch` choice, `repo_mode='queue'` refuses with `repo_busy`, and two concurrent acquisitions produce exactly one live holder; a bounded two-round campaign advances Round 1 → Round 2 by itself, ships a digest, and stops at the cap |
| 14 | Inheritance + honest commit | a spawned lane keeps the `skills` baseline and both parent `mcp-*` servers (`inherited_mcp` reported, not silently dropped), receives its own free `SWARM_PORT`/`SWARM_PORT_EXTRA` lease in the work packet, and a simulated git commit failure makes `hive_submit` return typed `worktree_commit_failed` + `next=` without marking the step done or losing the lane's edits |
| 15 | CLI-only steering | `/swarm-goal` re-aims a running swarm from the terminal (anchor rewritten, finished work kept, unstarted work skipped, one pinned `[Course Correction]` steer, no campaign opened), `/swarm approve #id` resolves a Tier-3 action with an operator receipt, `/swarm reply` (and a plain Primary reply) clears `needs_you` — with no `ctx.rest`/`ctx.socket` and no desktop module loaded |

Rows 1–3 and 9 are the Wave 1 exit targets, 4–5 and 10 the Wave 2/3 surfaces, 6–8 the recovery
work, and 11–15 the v27 Wave 5 rows. The numbering is the bench's; the right-hand column is the plan
row it proves.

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
(`audit_id`, `auditor`, `commit`, `domain`, `findings[]` with `BENCH-01`…`BENCH-15`) plus a
`swarmbench` sidecar carrying the metric numbers and the plan row it proves. Two documented deltas
from the v25 schema are asserted by the suite itself: `audit_id` accepts `v26-…`/`v27-…`, and
`auditor` accepts `swarmbench`. Every `findings` item is validated against the **unmodified** audit
subschema, so the shape really is shared (`SWARMBENCH_AUDIT_PREFIX` picks the release line).

Records land in a per-run temp directory by default. Set `SWARMBENCH_RECORD_DIR` to keep them
(CI uploads them as an artifact). `SWARMBENCH_ONLY=1,4` narrows a run.

### Tagged-run receipts (`docs/v27/receipts/`)

`runner.write_receipt` rolls the fifteen records into **one receipt** — run identity (`tag`,
`tag_commit`, `git_describe`, `commit`, `generated_at`, host), the gate verdict
(`suite.all_passed`, `passed`/`failed`, `production_gaps_open`, `plan_rows_covered`) and every row's
numbers — and drops the per-row records beside it. The receipt is committed so a reviewer can audit
what the bench saw without trusting a CI artifact:

```bash
python3 packages/plugin/tests/swarmbench/runner.py \
    --receipts docs/v27/receipts --tag v27.0.0
```

`docs/v27/receipts/swarmbench-v27.0.0-wave5-<sha>.json` is the pre-tag Wave 5 receipt (tag name
`v27.0.0-wave5`: written before the release tag existed, so `tag_commit` is empty and `git_describe`
names the real tree). The tagged receipt `docs/v27/receipts/swarmbench-v27.0.0-5aad76d.json` sits next
to it with a non-empty `tag_commit` of `5aad76d…`;
`test_records_roll_up_into_a_tagged_run_receipt` validates the same shape on every pytest run.

### Receipt privacy: a committed record names the swarm, not the machine

A record is committed, so it must not carry the machine that produced it. pytest's temp tree
(`C:\Users\<name>\AppData\Local\Temp\pytest-of-<name>\…`) reaches worktree, oracle and board
evidence, and the first Wave 5 receipt committed it verbatim — a privacy leak in a file that lives
in git forever, and a receipt no other host can reproduce.

`record.sanitize_record` now runs on **every** serialisation — `record.build_record` (so the
in-memory copy already matches its file), `record.write_record` and `runner.write_receipt` —
replacing each local root with a stable label and keeping the tail byte-for-byte:

| found | written |
|---|---|
| `C:\Users\alice\AppData\Local\Temp\pytest-of-alice\pytest-7\bench\scenario-11\wt\ab12\app.js` | `<tmp>\pytest-of-<user>\pytest-7\bench\scenario-11\wt\ab12\app.js` |
| `C:/Users/alice/projects/app.js`, `/home/alice/app.js`, `/Users/alice/app.js` | `<home>/…` |
| ``git -C C:/Users/alice/…/wt/4938a status`` | ``git -C <tmp>/…/wt/4938a status`` |

The rules are shape-based (`redact.py`), never "whatever `tempfile.gettempdir()` says here", and
cover every encoding the evidence uses — native, forward-slash, JSON-doubled/quadrupled and MSYS.
The trailing username is scrubbed exactly-case (`<user>`), so a project such as `MAHDI-AQ` is not
mistaken for a person. That makes the step deterministic and idempotent: same evidence, same
bytes, on any host and with any `TMPDIR`. Every record says which rules ran
(`swarmbench.redaction = {version, home, temp, user}`).

What it deliberately does **not** do: rewrite `pytest-7`/`scenario-11` run ids (they are evidence,
not identity), touch hashes, scope ids, commands or relative paths, or relabel a temp directory
that lives outside every known shape (`D:\scratch`) — that prefix names no person, and the
username is still removed from it.

Two modules keep it true: `test_receipt_redaction.py` pins the rule itself, both serialisation
paths (a hand-built record and a receipt built from outcomes) and every archived receipt;
`test_swarmbench.py::test_records_carry_no_host_paths_or_usernames` checks the fifteen records the
live run just wrote — so a home path is a failing test, not a quiet commit.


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

Three rows exempt one metric **by design, and say so in the record**:

* row 6 skips metric 1 — it injects exactly one failure to prove recovery, so the honest bar is
  "one injected failure, no cascade" (asserted directly);
* row 7 skips metric 2 — a provider outage is precisely when a human *should* be told;
* row 14 skips metric 1 for the same reason as row 6 — it injects exactly one rejected
  `hive_submit` (the simulated git commit failure), and asserts "exactly one rejection, typed
  `worktree_commit_failed`, step not done, edits intact" directly instead of pretending the
  rejection never happened.

## Production gaps: all eight closed — and none opened by Wave 5

The first ten-row run recorded eight production gaps instead of failing the suite outright.
All eight are fixed, each with a regression test that drives the production code path, and the
bench was rerun green afterwards: **46 tests pass** (the fifteen scenarios, the record-schema,
receipt, metric-gate, mock-model, plan-coverage and Wave 5 gap checks, and the 21 receipt-privacy
tests added in Wave 5A) and **no production gap is
open on any row** — every record's `production_gaps` list is empty, and the five Wave 5 rows are
additionally pinned to an empty list on every run. The field stays in the record shape so a future
finding is reported rather than swallowed; a receipt's `suite.production_gaps_open` is per-run data
summed from the rows, never a hand-maintained number.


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
| 11–15 | P5 / P7 | 0.00% (row 14 exempt: it injects one rejected submit) | 0 | `0.23 s`–`1.04 s` (target 20 s) | 100% |

Board payload on row 10: `34,123 B` (~33 KB) at `board_limit=20` (limit 96 KB). Row 9: two lanes
landed, the blocked lane named in the manifest, scope cancelled, `swarm.db` kept.

### Wave 5 rows: measured result and what each one now pins

Wave 5 run (all 15 rows, `46 passed` after Wave 5A added the receipt-privacy tests, receipt
`docs/v27/receipts/swarmbench-v27.0.0-wave5-<sha>.json`): **15/15 rows PASS, 0 production gaps**
and 26–41 checks per row. Rows 11–15 are additionally pinned to an empty `production_gaps` list by
`test_wave5_rows_record_no_production_gaps`, so a future regression on these five rows fails the
suite instead of quietly appearing in a receipt.


| Row | Plan items | Checks | The sharp assertion |
|---|---|---|---|
| 11 | `VER-01`, `VER-02` | 41 | the same pytest invocation exits `0` in the detached inspection worktree and non-zero on the untouched `project_root`; the combined-tree run fails, `project_root` HEAD is byte-identical afterwards, `integration_evidence.ok == false` is bound to the tested tree SHA, the scope reopens, and the reconciled integrate branch later lands with a verified close |
| 12 | `CTX-05`, `CTX-08` | 28 | the `FREEZE-42` steer is in the wake prompt after 30 `info` posts (with `(+11 older info posts omitted…)`) and the next turn writes `value.strip()`; the critic brief carries `Blinded review:` but not the maker's decision fact or `info` post, `hive_inbox` reports `hidden_maker_posts >= 1`, and the operator's steer still arrives |
| 13 | `SILENT-06`, `LIFE2-02`, `SILENT-04` | 31 | fork base is v1's 40-hex SHA while `project_root` is at v2, and the fork's worktree contains `v1`; a second tab gets the typed collision choice, `queue` refuses `repo_busy`, two threads produce exactly one holder; Round 1 advances to Round 2 with a digest and stops at the cap with no Round 3 |
| 14 | `TOOL-01`, `TOOL-06`, `PROJ-08` | 26 | resolved toolsets contain `skills` + both `mcp-*` servers and `inherited_mcp` reports them; the lane's `SWARM_PORT`/`SWARM_PORT_EXTRA` pair binds on loopback and appears in the work packet; a simulated commit failure returns `worktree_commit_failed` + `next=`, the step stays un-done, the edit survives, and the resubmit then succeeds |
| 15 | `UX-03`, `UX-05`, `UX-06` | 27 | anchor rewritten with `previous_goal`, finished step kept, pending steps `skipped`, one pinned `[Course Correction]` steer, no `campaign_open` dispatched; approval row `approved` with a `host-cli-operator` receipt; `needs_you` clear after `/swarm reply` and after a plain reply — all with no `ctx.rest`/`ctx.socket` and no desktop module imported |

Row 11 is the only row that deliberately walks the whole repair chain (failure → reopen →
refinery reconciliation → landing), so its close is `strict_close` and must be clean: if combined
acceptance reports a tree that never actually landed, that row fails rather than notes.

## Non-goals

* Not a load generator: one room at a time, no real concurrency stress beyond row 13's
  two-thread lock race (see `test_v24_wave2_scale_bus.py` for the scale suite).
* No real model: distribution shift is invisible here by construction. Release labs run the same
  fifteen rows against a live route; the harness only guarantees the *shape* is identical.
* No desktop rendering: the cockpit contract is asserted as JSON (`v3`, bounded size), and the
  Electron bundle has its own SSR/browser checks. Row 15 proves the *opposite* direction — every
  steering action works with no cockpit at all.
