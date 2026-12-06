# Architecture — 7.0.0

This describes the code as shipped. `store_schema.py`, `bus.py`, `loop_driver.py`, `tools.py`, `__init__.py`,
`board_state.py` and `dashboard/plugin_api.py` are the authority; a line here the code does not do is a bug in the
document.

**What changed from 6.0.** The plugin stopped being a board that agents consult and became **the driver of the wave**.
Hermes exposes `PluginContext.subagent_lifecycle` (async child launch), `ctx.inject_message`, and the hooks
`pre_verify` / `transform_terminal_output` / `post_tool_call` / `post_api_request` / `api_request_error`. Those make a
Python-owned loop possible, so 7.0 takes it: retries, freeze, verification and digests are now deterministic code
instead of instructions a model may follow. **The trade is explicit: a bug in the driver halts the wave; in 6.0 a bug
in the bus merely annoyed it.**

Size: `bus.py` ~1 060 · `loop_driver.py` ~1 280 · `__init__.py` ~2 050 · `store_schema.py` 325 · `board_state.py`
~1 170 · `tools.py` ~1 050. 46 tests.

---

## 1. What it is

A Hermes plugin that runs *scoped* swarms: a chat session opens a **scope**, declares a plan, and the plugin spawns
role-profiled subagents, drives them through a Tier A/B/C loop, verifies their work in a fresh context, retries or
freezes on failure, integrates, and rolls a digest up to the parent.

It has six verbs, and nothing else:

| verb | mechanism |
|---|---|
| **observe** | 10 host hooks |
| **persist** | one SQLite file, 7 tables, WAL, pooled connections, `BEGIN IMMEDIATE` CAS |
| **refuse** | `pre_tool_call` / `pre_verify` returning block |
| **speak** | `ctx.inject_message` into a live child, and the next-model-call wake line |
| **drive** | `loop_driver.py`, reacting to `subagent_stop` (after child teardown) |
| **serve** | the gateway's Board API v3, read-only |

No daemon. No listener. Stdlib only.

---

## 2. The topology

```
owner (human) → primary chat session
                  └─ hive_scope(open)            a scope, owner = the session
                       └─ hive_spawn(step)       launch a role child (async)
                            └─ child submits → loop_driver decides the next step
                                 ├─ verifier (fresh context, no write, no mutating shell)
                                 ├─ retry with a failure delta (max_attempts, default 2)
                                 ├─ 2-Fail Freeze → escalation one scope up
                                 └─ refinery → scope digest (≤600 chars) → parent
```

Scopes nest: a step may open a **child scope** (`parent_scope_id`, `scope_path`, `depth`), each with an immutable
`vision_anchor`. Every scope belongs to one `root_swarm_id`, and the member budget is enforced **per root**, not per
scope — the tree-wide ceiling Hermes itself does not offer.

**Tiers** decide how much ceremony a scope gets: `A` (docs, renames, small fixes) runs without a verifier; `B` and `C`
default `requires_verdict=1` on `coder`/`documenter` steps and trigger `refinery` when 2+ mutators or worktrees exist (single-coder non-worktree scopes emit a `ScopeDigest` directly).

**Roles** are profiles, not titles — `coordinator`, `lead`, `briefer`, `coder`, `documenter`, `verifier`, `refinery`
(`RoleProfile` in `loop_driver.py`, with domain role aliases such as engineer, developer, researcher, architect, strategist, and QA mapped cleanly, plus Briefer `context_pack` auto-injection). A profile carries its allowed toolsets, whether it may write files, whether it
may run mutating shell, its default model tier, and its Hermes role string. The profile is what the tool gate
enforces; the model's own claim about what it is allowed to do is never trusted.

---

## 3. The store (7 tables, `user_version = 7`)

| table | key columns |
|---|---|
| `scopes` | `scope_id` PK · `root_swarm_id` · `parent_scope_id` · `parent_step_id` · `scope_path` · `depth` · `owner_session` · `tier` · `vision_anchor_json` · `plan_json` · `loop_spec_json` · `max_members` · `state` · `closed_ts/by` |
| `steps` | `step_id` PK · `scope_id` · `name` · `role_profile` · `kind` · `status` · `attempt` · `max_attempts` · `depends_on_json` · `work_packet_json` · `requires_verdict` · `evidence_cmd` · `git_base_sha` · `child_session` · `subagent_id` · `lane_key` · `escalation_json` |
| `roster` | `(scope_id, child_session)` · `role_profile` · `state` · `subagent_id` · `lane_key` · timestamps |
| `messages` | `id` (the seq) · `scope_id` · `sender_session` · `sender_name` · `kind` · `body` · `to_child` |
| `cursors` | `(scope_id, child_session, channel)` → `last_read` |
| `claims` | `(scope_id, item)` → `holder_session` · `expires_ts` · `lease_gen` · heartbeat |
| `artifacts` | `id` · `scope_id` · `step_id` · `attempt` · `name` · `type` · `body` · `meta_json` · `git_tree_sha` · `producer_session` |

No views and no triggers: ordering across tables is `head_seq_for_root`, computed per read. The 6.x `trail_seq`
counter and `trail` view were removed with the tables that needed them.

**Invariants:** messages are append-only · the board opens the DB `?mode=ro` · claims are keyed by the holder's
*scope-bound* session and matched by **normalised path prefix** (`src/` covers `src/a.py`) · an artifact carries the
`git_tree_sha` it was produced against, and a later write invalidates it · every mutation is a `BEGIN IMMEDIATE`
compare-and-set, so two concurrent transitions cannot both win.

**Migration** is automatic and lossless: `migrate_v6_to_v7` detects legacy tables, recreates what it can (a 6.x
`swarms` row becomes a root scope), and leaves the old data readable. A hybrid database (7 tables + recreated 6.x
`swarms`) migrates cleanly, and the migration is idempotent — both are tested.

---

## 4. The loop, as a decision table

`on_step_completed(ctx, conn, scope_id, step_id)` runs in this order:

1. **coder/documenter, status `done`|`waiting`, tier B|C, has a delta, no open escalation** → create a *fresh*
   verifier step and spawn it (`spawned_verifier`). Once per attempt (`_has_verifier_for`).
2. **verifier finished** → read its verdict artifact. `FAIL` (or a crashed verifier) → `step_retry_or_freeze`:
   - attempt < `max_attempts` → clear the lane, stamp a `failure_delta` into the packet, respawn the coder
     (`retried_coder`);
   - otherwise → **2-Fail Freeze**: step `waiting`, escalation recorded, message posted one scope up, parent woken
     (`frozen_escalated`).
3. **no open steps** → tier B|C with deltas and no refinery yet → spawn `refinery` (`spawned_refinery`); else compile
   the `ScopeDigest` (≤600 chars), write it as an artifact into the **parent** scope, notify up
   (`scope_digest_ready`).
4. otherwise → return the steps that are now ready (`step_completed`).

`spawn_step` is the other half: it validates scope state, budget (per root), `depends_on`, pre-binds exclusive claims
for concrete allowed paths, resolves the role's model tier, **intersects the role's toolsets with what the parent
session actually enabled** (a child can never gain a tool the parent lacks), compiles a ≤4 400-char work packet, then
launches. Three launch paths, in order: `subagent_lifecycle.launch` (async, the real one), `ctx.dispatch_tool(
"delegate_task")` (sync fallback), and finally returning a `launch_spec` for the caller to perform.

---

## 5. Hooks (10)

| hook | job |
|---|---|
| `subagent_start` | bind the child to its step, write the roster row, arm the loop |
| `subagent_stop` | retire the lane, release its claims, mark its step, drive `on_step_completed` |
| `pre_tool_call` | role enforcement: write tools only for write roles, mutating shell only where allowed, glob/prefix confinement to `allowed_paths`, claim refusal |
| `transform_terminal_output` | capture the real `returncode` and `git_tree_sha` as evidence |
| `post_tool_call` | **invalidate** artifacts when a later write changes the tree |
| `pre_verify` | the edit-turn Stop gate: a verifier cannot be waved through on an edit turn |
| `pre_llm_call` | the wake line; deliberately **no** database write (KV-cache safety) |
| `post_api_request` | live cost / token / 429 telemetry into `LIVE_TELEMETRY` |
| `api_request_error` | same, for failures |
| `post_compaction` | one-shot re-injection of scope context |

All are fail-open. `pre_llm_call` doing no I/O is a deliberate 7.0 change: touching the DB there invalidated the
provider's prompt cache on every turn.

---

## 6. Tools (8) and toolsets (3)

| toolset | tools | ≈ tokens |
|---|---|---|
| `swarm-leaf` | `hive_submit`, `hive_escalate`, `hive_inbox` | 559 |
| `swarm-collab` | `hive_post`, `hive_claim` | — |
| `swarm-manage` | `hive_scope`, `hive_spawn`, `hive_wake` | — |
| **total** | 8 | ~1 564 |

Every handler returns JSON and never raises. `hive_scope` opens/closes/lists scopes; `hive_spawn` launches a step;
`hive_submit` is the leaf's one way to finish (it writes the delta artifact and drives the loop); `hive_escalate` is
the baton up one scope; `hive_wake` resumes or steers a lane. A leaf sees three schemas — it cannot close a scope,
spawn a peer, or read another lane's state.

---

## 7. The board

Board API **v3**, served by the gateway, read-only, strictly resolved: an empty `viewer` is refused rather than
defaulting to a room, and `?viewer=` spoofing is refused unless that session owns the room. `head_seq_for_root`
gives one sequence per root across tables; `overview` and `needs_you` are deterministic; `/telemetry` is recursive per
scope.

Desktop: a 5-tab cockpit — **Overview**, **Agents**, **Steps**, **Inbox**, **Claims** — with a scope breadcrumb and
nested step accordions.

---

## 8. Security boundaries

| boundary | enforced by |
|---|---|
| scope isolation | every query keys on `scope_id`; a session resolves to the scopes it owns or belongs to |
| role confinement | `pre_tool_call`: write tools for write roles only, **path prefix** confinement, mutating-shell allowlist |
| evidence | a tool event with a real `returncode` and the `git_tree_sha` it ran against; a later write invalidates it |
| verifier independence | fresh context, no write tool, no mutating shell, `pre_verify` Stop gate |
| claims | normalised prefix matching, `BEGIN IMMEDIATE` CAS, lease generation |
| budget | per-root member ceiling, checked before a spawn |
| board | read-only connection, strict viewer resolution |
| toolsets | a child's set is the **intersection** of its role and the parent's enabled toolsets |

---

## 9. Live Hermes runtime & loop recovery guarantees

1. **Non-suppressed child `post_tool_call` & clean hook correlation.** `loop_driver.spawn_step` wraps `ctx.subagent_lifecycle.launch` in `suppress_post_tool_call_hook(False)` so child threads do not inherit Hermes's tool-dispatch ContextVar suppression. `_on_transform_terminal_output` / `_on_post_tool_call` correlate via `tool_call_id` (across `task_id='default'` vs `'t1'`) using non-pooled SQLite connections (`pooled=False`).
2. **Wave advancement decoupled from dying leaves.** `hive_submit` only records artifacts/verdicts; `_on_subagent_stop` advances the wave after child teardown, re-binding the captured alive depth-0 root `AIAgent` via `bind_scope_owner` (falling back to `ctx.inject_message` when the root agent is closed).
3. **Crash recovery across coders, verifiers, and refinery.** `_on_subagent_stop` flips crashed or un-submitted `active` steps to `'failed'` before `on_step_completed` runs, driving retry or 2-Fail Freeze across `coder`, `documenter`, `verifier` (`skipped` + replacement), and `refinery`.
4. **Tier B/C defaults, glob prefix claims & `hive_wake(wait)`.** Tier B/C `hive_scope(plan)` and `hive_spawn` default `requires_verdict=1`; `allowed_paths` globs (e.g. `.../wave-1/**`) pre-bind concrete directory prefixes; read-only `python -c` (`>=`) is permitted for verifiers and test evidence; `hive_wake(action='wait', timeout_s)` polls cleanly without `sleep`.
5. **Remaining runtime boundaries:** `delegate_task` fallback is synchronous; `hive_*` tools use Hermes deferred discovery (`tool_search`/`tool_call`); `post_api_request` does not receive a cost field from `hermes-agent` so live `cost_usd` remains `0` until `state.db` is read.

---

## 10. Files

```
packages/plugin/__init__.py        hooks, gates, tool registration, /swarm
packages/plugin/store_schema.py    the 7 tables and the v6→v7 migration
packages/plugin/bus.py             store access, CAS, claims, artifacts, messages
packages/plugin/loop_driver.py     role profiles, work packets, spawn, wake, the loop
packages/plugin/tools.py           the 8 handlers
packages/plugin/schemas.py         tool schemas
packages/plugin/board_state.py     Board API v3 payloads
packages/plugin/dashboard/        gateway routes
packages/plugin/skills/swarm-cooperation/SKILL.md   what teaches an agent to use this
packages/desktop/plugin.js         the 5-tab cockpit
scripts/install.py · scripts/check_tool_namespaces.py
tests: 46 (store, loop, gates, migration, e2e, concurrency, schemas)
```

Removed in 7.0.0 and preserved only at tag `v6.0.0-pre-v7`: `packages/mcp`, `packages/board`.
