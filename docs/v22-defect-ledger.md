# hermes-swarm v22 defect ledger

Source: `docs/2026-12-10-sprint1-defects.md` in the bridge repo, written by the primary of the
2026-12-10 Feature Factory sprint (scope `sw-e5f6a9fb81`). Every entry below was re-checked against
this tree before being accepted; the "proof" column names the code path or the test that now holds
the line.

Branch: `v22-hardening` (staged — no install, no reload while live scopes are running).

## Wave 1 — entry, activation, spawn, record rights (implemented)

| # | Defect | Fix in this tree | Test |
|---|---|---|---|
| A1 | `/swarm` advertised but never registered; the CLI refused the text before the model saw it | `_make_swarm_launch_handler` + `ctx.register_command("swarm")` + `provides_commands` entry. `/swarm <goal>` arms, queues the launch turn, `/swarm off` disarms | `test_a1_swarm_command_registered_and_launches` |
| A2 | `skill_view('swarm')` armed a blocking swarm silently and irrevocably | Discovery is advisory: `_is_user_armed()` gates the Primary guard, so only a user arm (slash/explicit request) blocks tools. A one-line hint is queued on discovery; `/swarm off` clears both | `test_a2_reading_the_skill_does_not_block_tools`, `test_a2b_user_armed_session_still_guards`, `test_a2c_swarm_off_disarms` |
| A3 | Opt-in depended on prose the user cannot see (`_OPT_IN_LAUNCH_RE` missed "swarm edition") | `swarm (edition|mode)` alternative added; arming now announces itself (`_SWARM_ARMED_HINT`) so a false positive is visible and reversible | `test_a3_opt_in_phrases_accepted`, `test_a3_opt_out_phrases_rejected` |
| B1 | Single-teammate spawn refused on the `tool_call` transport ("'coordinator' is a teammate role, not a Hermes tool name") | `_repair_role_as_spawn_calls` rewrites a spawn-shaped role call into `hive_spawn` (`modify`, not `block`); a bare role with no brief still blocks | `test_b1_role_as_tool_spawn_is_repaired_not_blocked` |
| B2 | Coordinator write-blocked once workers launch — could not write its own claims, wave notes or evidence | `_COORDINATOR_COORD_GLOBS` extended with the record roots (`Evidence/`, `Handoffs/`, `Authority/`, `Execution/`, `Plans/`, `claims/`) | `test_b2_coordinator_can_write_the_record` |

Suite on this branch: `224 passed, 2 skipped, 3 failed` — the 3 failures pre-date v22 (see below).

## Wave 2 — state truth (pending)

| # | Defect | Intended change |
|---|---|---|
| B3 | Lanes cannot write their own `claim.json` / `Evidence/*.md` ("outside assigned writable paths") | give every writable lane the record roots in `resolve_effective_write_policy`, or have `hive_submit` write the claim through `hive_artifact` |
| B4 | Claim-then-spawn deadlocks (`claim conflict … held by <own claim>`) | make spawn accept `paths` + claim atomically; ignore a claim held by the same session |
| B5 | `hive_artifact publish(path=…)` rejects files the same role may write | feed the caller's effective write paths into `_resolve_confined_attachment_path`'s `allowed_roots` |
| C1 | Split-created steps survive the spawn's own steps → phantom `active` steps | dedupe step sets on spawn; never leave orphans `active` |
| C2 | Coordinator's step reads `skipped` while its member reads `active` | step state derives from member state |
| C3 | Retry accounting off (`attempt 4` of `max_attempts 3`; BLOCK == crash) | **done (wave 1b):** `wake_teammate` re-bind now bumps `attempt` only for `waiting`/`failed` and clamps at `max_attempts`; a BLOCK no longer consumes an attempt | test pending — the change is exercised by the wake re-bind path, not yet asserted directly |
| C4 | False "modified 1 file(s) and cannot finish yet. Missing: call hive_submit" wake | wake only on completion or an explicit stall |
| D1 | `status.claims` is `[]` while claims exist on disk | read claims from the store into the status payload |
| D2 | No claim history | keep released/expired leases, expose them in status/inbox |
| E1 | No inbox paging (`since_seq=0` returned 115 KB) | `since_seq` + `kinds` + `max_chars` + one-line summaries |
| E2 | Verdicts are prose | structured verdict on submit (`{surface, verdict, falsifier, links, files, commands}`) |
| E3 | `hive_submit` enforces nothing | reject malformed submissions |
| E4 | Asymmetric read tools (read_file allowed, execute_code/search_files blocked) | allow read-only measurement for the Primary |
| G1 | Enforcement by tool name, not intent (writing a report blocked as "building") | classify intent for the armed Primary guard |
| G2 | A stale string outranks the owner | per-task exemption + precedence note in the prompt section |

## Pre-existing failures (not caused by v22)

`test_wave3_tier_c_cross_scope_colon_id_binding_under_bound_root`,
`test_wave3_wake_member_wait_transitions_and_bound_parent_actions`,
`test_v10_bug3_gate_eval_coordinator_close_final1_and_guards` — red at `381a7389` too, on a clean
`uv` venv (pytest 8, fastapi, httpx, ruamel.yaml). They are root-binding / coordinator-close
behaviour, unrelated to the entry and spawn paths touched here.
