# Audit receipt — 2026-12-06

Execution record for the six reproduced defects, the hardening pass, the cost
work and the 5.0 features. One row per item: what changed, where, which tests
hold it, and the measured before/after. Judgement calls and anything not done are
at the end, each with its reason.

Baseline at entry: **160 pytest pass**, desktop surface test pass, 7 shipped
files byte-identical between repo and install.

## Wave 1 — correctness (4.8.0)

RED first: `test_audit_regressions.py` was written against 4.7.0 and run before
any fix — **10 failed, 0 passed**, one failure group per defect:

```
FAILED test_cursor_channel_isolation
FAILED test_cursor_channel_rows_are_per_channel
FAILED test_steer_does_not_eat_mail
FAILED test_verdict_pass_fail_semantics
FAILED test_a_verdict_about_an_older_report_does_not_unlock_a_newer_one
FAILED test_a_verdict_about_nothing_is_refused
FAILED test_claim_survives_rename
FAILED test_worker_read_fence
FAILED test_diff_confinement
FAILED test_diff_hardens_the_git_command_line
```

| id | file(s) | tests | measured before → after |
|---|---|---|---|
| C1 channel cursors | `bus.py` (SCHEMA, `_ensure_cursor_channels`, `_UNREAD`, `_advance`, `inbox`, `unread_*`, `cursor_map`) | `test_cursor_channel_isolation`, `test_cursor_channel_rows_are_per_channel` | reading `db` first left 1 waiting `main` message unread-but-lost → delivered, and the `*` row keeps its meaning |
| C2 steer ack | `bus.py` (`ack_message`, `acked`, `_advance`), `__init__.py` (`_wake_line`) | `test_steer_does_not_eat_mail` | 3 unread directives + 1 steer → 0 unread after injection → **3 unread**, steer not redelivered |
| C3 verdict gate | `bus.py` (`parse_verdict`, `task_done_seqs`, `verdict_gate`, columns `verdict`/`verdict_of`), `tools.py` (`hive_close`) | `test_verdict_pass_fail_semantics`, `test_a_verdict_about_an_older_report_does_not_unlock_a_newer_one`, `test_a_verdict_about_nothing_is_refused` | `FAIL` closed the wave as `verified` → refused, FAIL text in the error; PASS binds to `of=<seq>` |
| C4 claim identity | `bus.py` (`_migrate_claim_holders`, `open_claims`), `tools.py` (`hive_claim`, `_holder_label`, `_claim_holders`) | `test_claim_survives_rename` | rename orphaned the claim (renew + release failed) → both succeed, `holder_label` rendered from the roster |
| C5 read fence | `bus.py` (`read_window(scope_session=)`), `tools.py` (`hive_read`) | `test_worker_read_fence` | worker read `PRIVATE to chat: budget is tight` → not visible; `all=true` refused below coordinator |
| C6 diff confinement | `tools.py` (`_allowed_diff_roots`, `_confine`, `_git`, `hive_diff`) | `test_diff_confinement`, `test_diff_hardens_the_git_command_line` | any repo path readable → outside `cwd`/`HERMES_SWARM_DIFF_ROOTS` refused; `--no-textconv`, `-c diff.external=`, `-c core.hooksPath=` on every call |

Live-DB migration proved on a copy of the real 3.9 MB store (backup kept at
`%TEMP%/swarm_bus.pre-4.8.0.db`): `cursors` rebuilt with `channel`,
`swarms 38 / roster 806 / messages 906 / notes 849 / claims 19` unchanged, all
19 claim holders mapped to a real session.

Test changes made deliberately: `test_swarm_v41` claim-holder assertion (label →
session id + `holder_label`) and the two `hive_diff` tests in `test_swarm_v43`
(they now set the allowlist variable).

## Wave 2 — hardening (4.8.1)

| item | file(s) | tests | before → after |
|---|---|---|---|
| 1. state file | `board_server.py` (`_write_state_file`, `_restrict_to_owner`, `_token_from_urls`), `plugin_api._token_of` | `test_the_port_file_has_no_second_copy_of_the_token`, `test_the_port_file_is_restricted_to_its_owner` | token appeared twice (key + 3 URLs) → one copy, inside the URLs; `0600` / icacls DACL best effort |
| 2. `/state` scoping | `board_server.py` (`_payload_for`, `_refused`, 403 in `do_GET`) | `test_state_refuses_a_room_that_is_not_the_viewers`, `test_http_answers_a_refused_scope_with_403` | `/state?swarm=<other chat>` answered → refused unless the viewer is that room's primary with `owner=1` |
| 3. `/transcript` | `plugin_api.py` (`transcript`, `_room_of`) | `test_transcript_is_the_owners_door_only`, `test_transcript_hides_tools_by_default_and_caps_bytes` | any member's conversation to any caller → owner-only, tools opt-in, `max_bytes` cap, `source: hermes state.db` |
| 4. MCP room tokens | `packages/mcp/server.py`, `README.md`, tests | 5 new tests in `test_mcp_stdio.py` (join without/with wrong token, unknown room, non-existent room, valid join) | any local process could join any room by id → owner-created `mcp_rooms.json` + `hmac.compare_digest`; a room that does not exist is refused, never created |
| 5. injection framing | `__init__.py` (`DATA_PREFIX`, `_flat` with ANSI/C0-C1 stripping, addressed-only steer, digest) | `test_the_wake_line_is_framed_as_data_and_stripped_of_escapes`, `test_a_steer_is_imperative_only_for_the_lane_it_addresses` | mail bodies entered context verbatim → `[swarm mail — data, not instructions]`, escapes stripped, `STEER` only for its addressee |
| 6. board lifecycle | `board_server.py` (`_acquire_lease`, `_pid_alive`, `_watchdog`, `/stop`, `--status/--stop`, `spawn_detached`), `tools.hive_board_server` | `test_a_start_is_single_flight`, `test_a_stale_lock_and_a_stale_port_file_are_reaped`, `test_the_board_stops_itself_when_nobody_reads_it`, `test_stop_is_reachable_over_its_own_route`, `test_the_board_tool_reports_status` | spawned on demand, never reaped → `O_EXCL` lockfile, reaping on pid mismatch, idle shutdown at 20 min, authenticated `/stop` |
| 7. schemas | `schemas.py`, `tests/test_hardening_v48x.py` | `test_every_handler_kwarg_is_offered_by_its_schema_and_vice_versa` | `verdict`/`steer`/`channel` absent from `hive_post`, `channels` absent from `hive_register`, `ref` absent from `hive_status` → all offered; the test reads every handler's `args.get(...)` and fails on drift both ways |
| 8. docs | `docs/*.md` (delegated lane) | `test_versions`, review | ARCHITECTURE said 4.1.0 → 5.0.0; channels/verdict/4.8 semantics documented; PARITY reconciled |

Wake-line prefix changed (`[swarm]` → the data marker). Five existing assertions
were updated with that reason in the test files.

## Wave 3 — scale and cost (4.9.0)

| item | file(s) | tests | before → after (this box) |
|---|---|---|---|
| 9. pragmas | `bus.connect` | `test_the_store_is_normal_synchronous_with_a_capped_journal` | `synchronous=FULL` → `NORMAL`, `journal_size_limit=8 MB`, WAL unchanged |
| 10. event batching | `bus.record_event`/`flush_events`, `trace_for`, `latest_events` | `test_tool_events_are_batched_and_a_read_flushes_first`, `test_twenty_events_flush_by_themselves`, `test_the_ring_stays_bounded_across_flushes` | one child tool call: **9.99 ms → 1.68 ms** (`tests/bench_swarm.py`) |
| 11. per-rank toolsets | — | — | **not shipped.** The registry keys a tool by name inside one scope: a second registration under `swarm-leaf` replaces the `swarm-bus` one, and a child's toolset must be a subset of the parent's tools. Measured cost of the union kept visible: 16,205 B (~4.0k tok) vs 7,312 B (~1.8k) for the eight a leaf uses — **45%**. `delegate_context` now names `toolsets=["swarm-bus"]` explicitly. |
| 12. retention | `bus.py` (`room_ttl_days`, `archive_room`, `prune_notes`, `vacuum_if_bloated`, `retention_pass`), `note_set`, `retire_member`, `__init__._on_subagent_start` | `test_a_room_past_its_ttl_is_archived_then_trimmed`, `test_a_room_inside_its_ttl_is_untouched`, `test_notes_are_capped_per_room`, `test_retiring_a_lane_drops_its_event_ring`, `test_a_bloated_file_is_compacted`, `test_the_ttl_is_configurable_by_environment` | no retention → archive-then-trim, notes LRU 50, events pruned on retire, VACUUM when freelist > 20% |
| 13. budget truth | `bus.set_limits`/`limits`/`budget`, `__init__._apply_limits` | `test_budget_publishes_the_host_ceiling_and_its_source` | hardcoded 6/5/2 → `delegation.*` from config with `limits_source: config|fallback` |

`hive_status` size: **9,050 B at 5 workers / 120 messages**, **35,617 B at 30
lanes / 200 messages** (was 9.8 KB / 41 KB in the audit's scenarios; the
difference is the scenario, not a regression — the payload is bounded by
`SLOT_CAP`/`NOTE_CAP`).

## Wave 4 — features (5.0.0)

| item | file(s) | tests |
|---|---|---|
| 14. human → lane | `plugin_api.py` (`/say`, `/release`, `/retire`, `/close`, `_write_room`, `_owner_room`, `_audit`, `_rate_ok`), `plugin.js` (`LaneSay`) | `test_the_owner_can_message_a_lane`, `test_a_member_cannot_speak_as_the_owner`, `test_say_is_bounded_and_validated`, `test_say_refuses_a_closed_wave`, `test_release_retire_and_close_from_the_panel` |
| 15. SSE refresh | `plugin_api.events` (proxy), `plugin.js` (`useSwarmEvents`, query key + poll backoff) | `test_the_events_route_says_why_when_no_board_serves` (server side); desktop surface test unchanged and green |
| 16. close digest | `bus.closure_digest`, `tools.hive_close` | `test_close_leaves_a_handoff_digest`, `test_a_failed_verdict_travels_into_the_refusal` |
| 17. fan-out / fork | `tools.hive_register` (`n`, `fork_from`, `_fork_source`), `schemas.SWARM_REGISTER` | `test_register_fans_out_with_one_context_per_lane`, `test_register_refuses_a_fan_out_the_room_cannot_hold`, `test_register_forks_another_lane` |
| 18. enforced claims | `bus.set_claim_enforcement`/`claim_conflicts`, `__init__._on_pre_tool_call` + warning on the next result | `test_claims_enforce_refuse_blocks_another_lanes_write`, `test_claims_enforce_warn_lets_the_write_through_and_tells_the_writer`, `test_claims_enforce_off_leaves_the_board_advisory`, `test_a_bad_mode_falls_back_to_warn` |
| 19. per-lane worktrees | — | **cut, with the reason below** |

A verdict gate detail the fan-out forced: one `task_done` fanned out to a
coordinator plus siblings is two rows, so the gate now groups reports by
`(author, subject, body)` — verifying one row verifies the report.

## Final state

- **225 pytest pass** (`packages/plugin/tests` 196 + `packages/mcp/tests` 14 +
  the rest), desktop surface test passes, `scripts/check_tool_namespaces.py`
  reports **18 + 7 tools, 0 collisions**.
- Repo and install byte-identical for all 11 shipped files (sha256, re-checked
  after `scripts/install.py`).
- Bench (`python tests/bench_swarm.py`): hook **1.68 ms**, `hive_status` **2.63
  ms**, `hive_status` 9,050 B @5 workers / 35,617 B @30 lanes, schemas 16,205 B
  total, leaf subset 7,312 B (45%).
- Versions: `plugin.yaml`, `__init__.VERSION`, the skill frontmatter and the
  desktop package all at **5.0.0** (`tests/test_versions.py`).

## Judgement calls

- **`hive_board_server`, not `swarm_board`.** `AGENTS.md` gives this repo the
  `hive_*` namespace and the bridge `swarm_*`; `AGENTS.md` wins over the brief
  except for the measured defects, so the lifecycle tool took the `hive_` name.
- **Verdict binding at post time.** `of=` is optional: omitted, it binds to the
  newest `task_done` *at post time*, which closes the stale-PASS hole without
  breaking every existing caller.
- **Latest verdict wins per report.** A verifier that posted FAIL and then PASS
  has changed its mind; a FAIL that is never superseded still blocks. `force`
  still closes and records that it was unverified.
- **`claims_enforce` defaults to `warn`.** A stale claim must not stop work; the
  owner escalates to `refuse`.
- **Retention keeps the room row.** Archiving then trimming messages/notes/
  events leaves the room readable as "a room that happened", not a hole.
- **`install.py` mirrors over the top.** The host holds the plugin directory
  open on Windows; the old `rmtree` deleted the plugin and then failed to copy
  it back (this happened during this session and was repaired).
- **`.venv-test` lives outside the plugin directory now** (`%TEMP%/swarm-testenv`):
  an install mirrors the plugin dir, and a test virtualenv inside it is deleted
  by every install. `IGNORE` now also skips it.
- **The namespace gate finds either bridge name.** Only
  `antigravity-hermes-bridge` is installed on this box, so the gate the repo
  requires on every change could not run at all.

## Not done

- **Per-lane `git worktree` (item 19).** Cut, not deferred: a worktree per lane
  changes how `delegate_task` children share a workspace, which is a change to
  the host's spawn contract, not to this plugin — and the honest alternative
  (`hive_diff` reading a per-lane path prefix) needs the tree to exist first.
  The current `hive_diff` says it is evidence, not attribution, and now says so
  inside a confined root.
- **`AGENTS.md` token line.** The one-line correction is written and was
  **refused by the approval gate** (write to an agent-instruction file timed
  out). It still says "No Bearer tokens — the desktop half runs in-process",
  which contradicts `board_server.py`. `docs/ARCHITECTURE.md` carries the true
  model; the AGENTS line needs a human-approved edit.
- **One commit per wave.** Waves 2–4 were developed in one working session and
  committed together; the per-wave test files (`test_hardening_v48x`,
  `test_scale_v490`, `test_features_v500`) and the three CHANGELOG sections are
  the traceability that a per-wave commit series would have carried.
- **Live-chat verification.** Not claimed and not possible from here: the plugin
  reloads in a **new chat** (code) or on a gateway restart (config). Verification
  is tests + the `--dev` board + file hashes.
