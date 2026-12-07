# Architecture — 7.1.0

This describes the v7.1 Persistent-Teammates architecture across `store_schema.py`, `bus.py`, `loop_driver.py`, `tools.py`, `schemas.py`, `__init__.py`, `board_state.py`, `dashboard/plugin_api.py`, and `packages/desktop/plugin.js`.

**What changed from 7.0.** In v7.0, leaves were `ephemeral=True` single-shot runners auto-retired on `subagent_stop`, forcing coordinators to spawn dozens of `*-patcher` and `verify-*` clones while internal worker errors leaked into `"Waiting on you"`. **v7.1 keeps the 100% plugin-only design (zero Hermes core edits) and upgrades teammates to persistent, wakeable conversations** that park at `$0` tokens / `0` held threads in `waiting` and resume their exact `state.db` transcript + KV-cache prefix on `@mention`, `hive_wake`, or Desktop UI `"Wake & Send"`.

---

## 1. Persistent Teammate Lifecycle & `PersistentRunner`

Teammates follow a single durable state machine persisted in SQLite (`roster.state`) with `BEGIN IMMEDIATE` CAS transitions:

```text
  hive_spawn (roster_try_reserve_spawn)
        │
        ▼
    spawning ──(launch failure)──▶ retired
        │
        ▼ (_on_subagent_start binds child_session)
     active ◀─────────────────────────────┐
     │    │                               │
     │    └──(crash / 429 / max_iter)──▶ error (auto-wakes @coordinator; resumable)
     │                                    │
     └──(clean exit: roster_park)──▶ waiting ($0 tokens, 0 threads; claims released)
                                          │
     ┌────────────────────────────────────┘
     ├─▶ active  (@mention / hive_wake / UI Wake via roster_try_wake CAS)
     └─▶ retired (explicit hive_wake(retire) / UI Retire / scope_close)
```

### Plugin-Only `state.db` Session Resume (`PersistentRunner`)

Because `ctx.inject_message` silently drops on finished subagents (`ROUTING: []`) and `delegate_task(action="continue")` rejects `subagent_lifecycle.launch()` children (`route_request = null`), `loop_driver.py` implements `PersistentRunner` directly over Hermes's public/internal subagent primitives:

1. **Park (`0` tokens, `0` threads):** When a turn finishes, `_on_subagent_stop` calls `bus.roster_park(...)`, releasing active file `claims`, updating `tip_session_id` + `last_turn_end_ts`, and transitioning `roster.state = 'waiting'` (or `'error'` on unsubmitted crash).
2. **Resume on Wake (`full history` + `KV-cache prefix`):**
   - Resolve compaction tip via `stored_child_session(store, subagent_id, [root_parent_session_id, child_session])`.
   - Load exact message dicts via `store.messages.read_conversation(tip_sid, ConversationRequest(repair_alternation=True))` (preserving object identity `id(item)` for Hermes's `_DB_PERSISTED_MARKER` so zero duplicate rows are inserted).
   - Call `store.sessions.reopen(tip_sid)` and `_build_child_preserving_parent_tools(...)` using the **immutable Turn-1 `goal`, `context`, `toolsets`, `model`, `endpoint`** to preserve prompt-cache prefix hits.
   - Attach `child._delegate_continue_history = history` and `child._delegate_run_origin = "continue"`, then run `_run_child_lifecycle(0, wakeup_delta, child, parent_agent)` on a dedicated plugin `DaemonThreadPoolExecutor(max_workers=8)` gated by a bounded active-worker semaphore + FIFO wake queue (`MAX_ACTIVE_WORKERS`), inside `bind_scope_owner(root_swarm_id)` and `suppress_post_tool_call_hook(False)`.
3. **Exact-Once Mid-Turn Steer & Tail Drain:** When `hive_post` targets an `active` teammate, it calls `child.steer(formatted_msg, ticket=msg_id)`. Before `roster_park`, `PersistentRunner` calls `child.withdraw_steer(msg_id)`: `False` confirms the LLM consumed the steer mid-turn (advance `last_wake_seq`, zero duplicates); `True` means it arrived after the final tool batch (leave `last_wake_seq` unadvanced so `roster_park`'s atomic `unread_mentions_for` schedules **one** clean follow-up wake, zero drops).
4. **Compaction Aliasing & Restart Recovery:**
   - The `"post_compaction"` hook + `_on_subagent_stop` keep `roster.tip_session_id` synced; all bus/hook lookups (`_roster_row`, `scope_of_session`, `step_for_session`, `LIVE_TELEMETRY`) resolve `WHERE child_session = ? OR tip_session_id = ?`.
   - On process boot, `reconcile_stale_active_on_boot` resets prior-process `spawning`/`active` rows to `'waiting'` and sweeps stale `claims`. Primary sessions lazily re-bind `bound_root_agent` on next turn; cold Desktop UI wakes construct a temporary headless `_stand_in_parent` `AIAgent` and close its `Persistence` handle + clients in `finally:`.

---

## 2. Adaptive Topologies (Tier A / B / C)

| Tier | Topology | Depth | Use Case |
|---|---|---|---|
| **Tier A (Direct)** | `Primary` + `2–3` persistent teammates (`@builder`, `@verifier`, optional `@docs`) | `depth=0` | Small/focused tasks (`1–2` modules, `<= ~5` files); no Coordinator/Briefer ceremony. |
| **Tier B (Standard)** | `Primary` → `@coordinator` + `3–5` persistent domain owners (`@storage`, `@cli`, `@docs`, `@verifier`) | `depth=0..1` | Multi-domain builds (`2–5` coupled modules); optional `@briefer` only on unfamiliar repos. |
| **Tier C (Fractal)** | `Primary` → `@coordinator` → `2–3` Domain Leads → `2–4` persistent teammates each | `depth=0..2` (`max 4`) | Large multi-subsystem projects; strict intra-scope `@mention` isolation, `ScopeDigest` (`<= 600` chars) rollups, default Tier C `max_members = 16` (ceiling `24`). |

---

## 3. The Store (7 Tables, `user_version = 7`, Additive v7.1 Columns)

`store_schema.py` keeps exact **`7` tables, `0` views, `0` triggers**, and `SCHEMA_VERSION = 7` for lossless backward compatibility and safe rollback (`sw-746e2ceecc` untouched). Idempotent `_ensure_v7_columns` runs once per process on writable `connect()` via `ALTER TABLE ... ADD COLUMN`:

| Table | Key v7.0 Columns | v7.1 Additive Columns & Role |
|---|---|---|
| `scopes` | `scope_id` PK · `root_swarm_id` · `parent_scope_id` · `parent_step_id` · `depth` · `owner_session` · `tier` · `vision_anchor_json` · `plan_json` · `loop_spec_json` · `max_members` · `state` · `closed_ts/by` | `loop_spec_json.owner_route_key` captured on both `hive_scope(open)` and `_on_subagent_start` auto-open |
| `steps` | `step_id` PK · `scope_id` · `name` · `role_profile` · `status` · `attempt` · `max_attempts` · `depends_on_json` · `work_packet_json` · `requires_verdict` · `evidence_cmd` · `child_session` · `subagent_id` · `lane_key` · `escalation_json` | Lightweight updatable task ledger decoupled from persistent `roster` identity (`requires_verdict` defaults `False`) |
| `roster` | `(scope_id, child_session)` · `role_name` · `role_profile` · `state` · `subagent_id` · `ephemeral` · timestamps | `goal` · `context` · `toolsets_json` · `endpoint` · `tip_session_id` · `allowed_paths_json` · `wake_count` · `last_turn_end_ts` · `last_wake_seq` · `root_parent_session_id` · `pending_wake` · `compaction_count` |
| `messages` | `id` (seq) · `scope_id` · `sender_session` · `sender_name` · `kind` · `body` · `to_session` · `channel` | `audience` (`'' | 'coordinator' | 'primary' | 'human'`) · `resolved_ts` · `resolved_by` |
| `cursors` | `(scope_id, child_session, channel)` → `last_read` | Per-channel bounded inbox cursor |
| `claims` | `(scope_id, item)` → `holder_session` · `expires_ts` · `lease_gen` | Released cleanly on `waiting` park; re-acquired on wake |
| `artifacts` | `id` · `scope_id` · `step_id` · `attempt` · `name` · `type` · `body` · `meta_json` · `git_tree_sha` · `producer_session` | `git_tree_sha`-bound `delta`, `evidence`, `verdict`, `context_pack`, `scope_digest` |

All multi-statement and read-then-write bus mutations run inside `_run_immediate` (`BEGIN IMMEDIATE`) to eliminate Windows WAL `SQLITE_BUSY` upgrade failures.

---

## 4. Strict 3-Tier Escalation & Human-Only `Needs you`

```text
Worker blocker / crash / freeze ──(audience="coordinator", auto-wakes @coordinator)──▶ @coordinator
Coordinator blocker             ──(audience="primary", auto-wakes @primary)──────────▶ @primary
Vision / product / approval     ──(ONLY @primary explicit to="human")────────────────▶ Human User
```

- Leaf workers and coordinators cannot set `audience="human"`.
- `board_state.py` excludes internal coordinator/lead roles (`"coordinator"`, `"lead"`, `"manager"`, and legacy aliases) from human `authority_sessions`, surfacing internal blockers under `awaiting.internal_escalations` (`Waiting on @coordinator` / `Waiting on @primary`) while gating `awaiting.needs_you` strictly on open `audience == "human"` items.
- Internal escalations auto-resolve when addressed, when the teammate is woken/reassigned, or on `scope_close`. Closed scopes suppress `needs_you` and treat legacy `idle` members as `retired`.

---

## 5. Hooks (10) & Reshaped 8 Tools (`8 + 7` Disjoint with Bridge)

| Hook | Responsibility in v7.1 |
|---|---|
| `subagent_start` | Promote `spawning → active` (or re-bind on wake), sync `tip_session_id`, best-effort re-acquire `allowed_paths` claims, arm loop |
| `subagent_stop` | Flush pending evidence, release all claims, sync `tip_session_id`, mark crash → `'error'` + auto-wake `@coordinator`/`@primary`, else `roster_park` → `'waiting'` + atomic tail-drain wake if unread `@mentions` arrived after last steer |
| `pre_tool_call` | Role write/mutating-shell enforcement (`ROLE_PROFILES` via canonical `child_session` or `tip_session_id`), `allowed_paths` prefix confinement, `swarm_bus.db` tamper block, write-only claim conflict refusal, per-turn loop-entropy breaker |
| `transform_terminal_output` | Capture true subprocess `returncode` and `git_tree_sha` in RAM (KV-cache safe) |
| `post_tool_call` | Record `git_tree_sha`-bound `evidence`; invalidate stale evidence on writes or mutating `terminal` |
| `pre_verify` | Edit-turn Stop gate across Turn 1 and resumed Turn 2+ (`turn_epoch = wake_count + 1` + live `git_tree_sha` check when `changed_paths` or mutating `terminal` landed; zero friction on read-only Q&A turns) |
| `pre_llm_call` | Lazy root re-bind for primary sessions + 1-shot `post_compaction` recovery digest (zero DB writes) |
| `post_api_request` / `api_request_error` | Thread-safe token, cache-hit, 429, and cost aggregation in `LIVE_TELEMETRY` (aliased across `tip_session_id`) |
| `post_compaction` | Refresh `roster.tip_session_id` + `compaction_count` and snapshot recovery digest |

### The 8 `hive_*` Tools (3 Toolsets)

| Toolset | Tools | v7.1 Semantics |
|---|---|---|
| `swarm-leaf` | `hive_submit`, `hive_escalate`, `hive_inbox` | `hive_submit` records deliverable/verdict and parks in `waiting`; `hive_escalate` enforces 3-tier `audience` + `resolve` |
| `swarm-collab` | `hive_post`, `hive_claim` | Granted to all persistent teammates (`coordinator`, `lead`, `briefer`, `coder`, `documenter`, `verifier`, `refinery`). `hive_post` auto-wakes `@name` (anti-storm `@all` queues unread only) |
| `swarm-manage` | `hive_scope`, `hive_spawn`, `hive_wake` | `hive_spawn` is Find-or-Spawn (`ephemeral=False`, `requires_verdict=False`); `hive_scope(plan)` is optional; `hive_wake` supports `wait | wake | steer | cancel | retire` |

---

## 6. Desktop Cockpit & Board API v3

- **Preserved 5-Route HTTP Surface (`dashboard/plugin_api.py`):** `/telemetry`, `/state`, `/events`, `/say`, `/transcript`. `POST /say` supports `action="say" | "wake" | "retire"` and `reply_to_seq` under strict viewer auth, rate limits, and audit logging.
- **4-Tab Cockpit (`packages/desktop/plugin.js`: `Overview` · `Board` · `Members` · `Graph`):**
  - **6 Calm States:** `Working` (pulsing green), `Waiting` (calm hollow ready ring — `$0` tokens, never `BLOCKED`), `Review` (cyan/indigo), `Waiting on @coordinator/@primary` (subtle internal handoff chip), `Blocked` (red strictly for unresolved failures/freezes), `Retired` (desaturated grayscale in collapsible `RETIRED` section).
  - **`Members` & `LaneDetail`:** Live `Working`/`Waiting` badge beside full `@name`, multi-wave `tasks_done`/`wake_count` pill, state-aware `LaneSay` (**"Wake & Send"** when parked, read-only archived bar when retired/closed), and owner **"Retire"** action.
  - **`Graph` (`Hive` & `Mentions`):** `@primary` authority node pinned top-center so `@primary ↔ @coordinator` edges never drop, `ended_ts` reserved strictly for permanent retirement for accurate multi-wave timeline scrubbing, and multi-mention `to_ids` fan-out arcs.

---

## 7. Security & Concurrency Invariants

| Boundary | Enforcement |
|---|---|
| **Scope & cross-team isolation** | Every query keys on `scope_id`; intra-scope `@mentions` cannot wake sibling child scopes (`Tier C`). |
| **Role & path confinement** | `pre_tool_call` enforces `ROLE_PROFILES` and `allowed_paths` via canonical `child_session` / `tip_session_id` lookup. |
| **Anti-self-judge verification** | `bus.verdict_record` bans `coder`/`documenter` roles, `delta` producers, and `scope.owner_session` from judging. |
| **Multi-wave evidence & claims** | Claims release on `waiting` park and re-acquire on wake; `pre_verify` requires fresh `git_tree_sha`-matched `exit=0` evidence on every mutating turn. |
| **Concurrency & loop safety** | `BEGIN IMMEDIATE` CAS (`roster_try_reserve_spawn`, `roster_try_wake`, `roster_park`), ticketed `child.steer`/`withdraw_steer`, ping-pong circuit breaker (`MIN_WAKE_COOLDOWN_S=1.0`, `MAX_PAIR_BOUNCES=4`, `MAX_WAKES_PER_MEMBER=20`), `scope_close` cascade, and `on_unload`/`atexit` teardown of `DaemonThreadPoolExecutor`. |
