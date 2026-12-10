# hermes-swarm v22 defect ledger

Source: `docs/2026-12-10-sprint1-defects.md` in the bridge repo, written by the primary of the
2026-12-10 Feature Factory sprint (scope `sw-e5f6a9fb81`). Every entry below was re-checked against
this tree before being accepted; the "proof" column names the code path or the test that now holds
the line.

Branch `v22-hardening`: `65a258a` (wave 1), `3603909` (C3), `0e2386f` (wave 2). Installed into the
plugin directory under the Hermes home and verified there by symbol parity.

## Wave 1 — entry, activation, spawn, record rights (implemented)

| # | Defect | Fix in this tree | Test |
|---|---|---|---|
| A1 | `/swarm` advertised but never registered; the CLI refused the text before the model saw it | `_make_swarm_launch_handler` + `ctx.register_command("swarm")` + `provides_commands` entry. `/swarm <goal>` arms, queues the launch turn, `/swarm off` disarms | `test_a1_swarm_command_registered_and_launches` |
| A2 | `skill_view('swarm')` armed a blocking swarm silently and irrevocably | Discovery is advisory: `_is_user_armed()` gates the Primary guard, so only a user arm (slash/explicit request) blocks tools. A one-line hint is queued on discovery; `/swarm off` clears both | `test_a2_reading_the_skill_does_not_block_tools`, `test_a2b_user_armed_session_still_guards`, `test_a2c_swarm_off_disarms` |
| A3 | Opt-in depended on prose the user cannot see (`_OPT_IN_LAUNCH_RE` missed "swarm edition") | `swarm (edition|mode)` alternative added; arming now announces itself (`_SWARM_ARMED_HINT`) so a false positive is visible and reversible | `test_a3_opt_in_phrases_accepted`, `test_a3_opt_out_phrases_rejected` |
| B1 | Single-teammate spawn refused on the `tool_call` transport ("'coordinator' is a teammate role, not a Hermes tool name") | `_repair_role_as_spawn_calls` rewrites a spawn-shaped role call into `hive_spawn` (`modify`, not `block`); a bare role with no brief still blocks | `test_b1_role_as_tool_spawn_is_repaired_not_blocked` |
| B2 | Coordinator write-blocked once workers launch — could not write its own claims, wave notes or evidence | `_COORDINATOR_COORD_GLOBS` extended with the record roots (`Evidence/`, `Handoffs/`, `Authority/`, `Execution/`, `Plans/`, `claims/`) | `test_b2_coordinator_can_write_the_record` |

Suite on this branch: **227 passed, 2 skipped, 3 failed** (the three pre-existing ones below).

## Remaining

| # | Defect | Why it is not in this drop |
|---|---|---|
| B4 | Claim-then-spawn deadlocks (`claim conflict … held by <own claim>`) | needs the claim store and spawn path changed together; a wrong patch strands live lanes |
| B5 | `hive_artifact publish(path=…)` rejects files the same role may write | the allowlist (`_allowed_attachment_roots`) is a security surface; needs a reviewed change, not a blind widening |
| C1 | Split-created steps survive the spawn's own steps → phantom `active` steps | needs a live DAG to reproduce the duplicate set; no fixture covers split+spawn in one scope |
| C2 | Coordinator's step reads `skipped` while its member reads `active` | same: two writers must be observed against one scope |
| D2 | No claim history | needs a schema migration retaining claim generations; not safe to ship untested before a restart |
| E1 | No inbox paging (`since_seq=0` returned 115 KB) | output shaping across `hive_inbox`; wants a size test against a real 40-message board |
| E2 | Verdicts are prose | schema change on `hive_submit` plus every role packet — too large to land safely at the end of a session |
| E3 | `hive_submit` enforces nothing | depends on E2's structure |

## Later waves — done after the first draft

| # | Defect | Fix |
|---|---|---|
| B3 | Lanes could not write their own `claim.json` / `Evidence/*.md` | `record_globs()` appended to every writable lane's paths; the new `record_globs` config key overrides the shipped names for other layouts (`test_b3_*`) |
| C3 | Retry accounting off (`attempt 4` of `max_attempts 3`; BLOCK == crash) | `wake_teammate` re-bind bumps only on `waiting`/`failed`, clamped at `max_attempts`; a BLOCK keeps its attempt (exercised via the wake path) |
| C4 | False "modified N file(s) and cannot finish yet" wake | `pre_verify` ignores parked/blocked reports and nudges at most once per turn (`test_c4_*`) |
| D1 | `status.claims` is `[]` while claims exist on disk | status lists claim rows regardless of lease expiry (`live: false`) |
| E4 | Measurement blocked as "building" / "self-verifying" | `execute_code` judged by detected mutation; narrow inspection allowlist for shell (`test_e4_*`) |
| G1 | Enforcement by tool name, not intent | same change: the classifier reads what the action does |
| G2 | A stale string outranks the owner | prompt authority order starts at the user's newest instruction (`test_g2_*`) |

## Pre-existing failures (not caused by v22)

`test_wave3_tier_c_cross_scope_colon_id_binding_under_bound_root`,
`test_wave3_wake_member_wait_transitions_and_bound_parent_actions`,
`test_v10_bug3_gate_eval_coordinator_close_final1_and_guards` — red at `381a7389` too, on a clean
`uv` venv (pytest 8, fastapi, httpx, ruamel.yaml). They are root-binding / coordinator-close
behaviour, unrelated to the entry and spawn paths touched here.
