# Report 1 — Runtime and substrate

This report describes how `hermes-swarm` runs: the process and session model, the plugin entry
point and hook surface, the four planes of execution, the SQLite substrate and its append-only
message log, the DAG and lease semantics that decide what may run, capacity admission, the board
projection and its two transports, the desktop cockpit's data flow, the pre-tool and post-tool guard
architecture, and the spawn → turn → submit → merge → close path. It is written against the frozen
tree at `f7f8d4a` (code `a51475f`); every structural claim names the file and line that implements
it.

Two conventions matter for reading the code:

1. **Public modules are facades.** `bus.py`, `board_state.py`, `hooks.py`, `tools.py`,
   `runtime_state.py`, `intent_guard.py`, `event_hub.py`, `watchdog.py` and `policies.py` are thin
   shells that install a facade class over a cohesive subpackage (`_bus/`, `_board/`, `_hooks/`,
   `_tools/`, `_guard/`, `_hub/`, `_watchdog/`, `_policies/`, `_runner/`). The facade preserves
   historical symbol names and propagates attribute monkeypatches into the owning submodule
   (`packages/plugin/_bus/__init__.py:103-156`). The real logic lives in the subpackages; a reader
   who greps only the top-level files will conclude the plugin is a couple of thousand lines when the
   Python tree is ~85,900 lines (`find packages/plugin -name '*.py' -not -path '*/tests/*' | xargs wc -l`)
   and the desktop sources are ~23,700 more.
2. **A faceted plugin is still one process.** Nothing here is a service mesh. Teammates are Hermes
   subagent sessions inside the host process (or the gateway process); the coordination state is a
   SQLite file per root owner; cross-process visibility is limited to what is written to disk plus a
   small `live_state.json` sidecar.

---

## 1. The process model, stated plainly

| Layer | What it is | Where |
|---|---|---|
| Host | Hermes Agent loads the plugin once per session and calls `register(ctx)` | `packages/plugin/__init__.py:116` |
| Plugin runtime | Module-level state: config snapshot, DB path, session→coordinate caches, locks, event hub | `_hooks/state.py`, `_hooks/config.py`, `_hooks/db_conn.py` |
| Coordination store | SQLite partitions, one per root-owner session, routed by a zero-payload lineage DB | `_bus/lineage.py:17-53`, `store_schema.py:13-44` |
| Workers | Hermes child sessions launched by the runner, each with a roster row and (optionally) a git worktree | `_runner/spawn.py:68`, `_bus/roster.py:53-208` |
| Presentation | FastAPI router mounted under the host's plugin API prefix, plus an in-process desktop plugin | `dashboard/plugin_api.py:119-134`, `packages/desktop/src/14-index.js:10` |

There is no supervisor process and no broker, but three concurrency surfaces are plugin-owned: the
watchdog daemon (`_watchdog/service.py:86-120`), started only when an open scope exists
(`__init__.py:144-170`); the event-hub bridge thread that fans events out to the desktop bridge
(`_hub/core.py:174`); and a plugin-created executor pool that actually runs child turns, sized from the
leaf cap (or dynamically when the cap is unlimited) and capped at 512 workers
(`_runner/cancel_steer.py:72-91`).

---

## 2. Session and process lifecycle

### 2.1 Load and registration

`register(ctx)` is deliberately defensive, because host APIs drift. It installs the context, applies
the config snapshot, reconciles state left by a previous process, then registers tools, prompt
sections, the delegation provider, eighteen hooks, six slash commands and two skills
(`__init__.py:116-270`).

Tool registration is filtered twice: by `PUBLIC_HIVE_TOOL_NAMES` and by the presence of a handler, so
a schema without an implementation is skipped with a warning rather than crashing load
(`__init__.py:198-208`). If the host supports deferred tools the plugin passes `defer="never"`
(`__init__.py:210-211`) — the nine `hive_*` tools are meant to be one direct hop from Primary, not a
retrieval step. When the host *does* defer by default, a second prompt section is registered to tell
Primary how to reach them (`__init__.py:217-219`).

Prompt sections are size-bounded (`1200` chars for the main section, `400` for the defer note,
`__init__.py:216-219`), and every registration call passes through `_supported_kwargs`, which drops
unknown keyword arguments instead of raising `TypeError` on an older host (`__init__.py:101-113`).
That function is the compatibility policy in one place: degrade to the minimal call, never abort the
load. Teardown is registered twice — `ctx.on_unload` and `atexit` — both pointing at
`_shutdown_runtime`, which cancels timers, interrupts live runners and kills lane process trees
(`__init__.py:172-179`, `_runner/cancel_steer.py:921`).

### 2.2 Dormancy is the default

A cold session must not pay for the plugin. The pre-LLM hook has an O(1) RAM short-circuit before it
scans conversation history or stats config: known-cold and not re-armed and not opted in and the
message contains none of the trigger words returns `None` immediately
(`_hooks/pre_llm.py:396-409`).

Activation is a separate state machine from *discovery*. Discovery is cheap and passive; opt-in is
sticky and explicit. The hook walks the last 120 user messages for an opt-in or opt-out phrase,
classifies hard opt-outs, and marks status-only turns so that `/swarm status` does not arm a swarm
(`_hooks/pre_llm.py:414-444`). `hive_scope(open)` re-checks the gate server-side and refuses with a
typed message when the user never asked for a swarm (`_tools/scope.py:96-105`).

The consequence is a two-key system: `is_swarm_opt_in_allowed` decides whether a swarm may be created,
and `_resolve_swarm_coords` decides whether *this* session is already inside one.

### 2.3 Scope binding

`_resolve_swarm_coords(session_id)` returns `(root_swarm_id, scope_id)` or `None`
(`_hooks/db_queries.py:504`). It is the hot-path primitive that everything else keys off: pre-tool
gating, evidence capture, budget accounting, board room selection.

Its shape is worth noting because it is where most "the gate did nothing" reports originate:

- a RAM cache hit returns immediately (`:509-511`);
- a known-cold session short-circuits before any disk work (`:512-513`);
- a negative cache keyed by `(db_path, session_id)` with a DB file signature prevents repeated
  misses from re-opening SQLite (`:517-530`);
- the actual lookup opens the partition **read-only**, because coordinate resolution runs on the
  pre-LLM path and a write-mode open would run schema DDL and bump `data_version` (`:531-536`);
- a scope row must be an explicit swarm scope or the session must appear in its roster
  (`:541-547`).

A session that is armed but cannot be bound is a special case: the pre-tool gate fails **closed** and
explains that Primary must pick or create a scope before mutating (`_hooks/pre_tool.py:2536-2537`,
message at `:53`).

### 2.4 Child lifecycle

Child sessions are correlated by two hooks. `_on_subagent_start` parses a `[scope#step]` tag out of
the child goal (`_hooks/lifecycle.py:208-210`), validates that the parent is authorised for that scope
(`:213`), and binds the child to a scope by tag, by explicit argument, or by an existing roster row
(`:212-239`). `_on_subagent_stop` resolves the scope, flushes buffered evidence, flush usage, marks
steer messages delivered, then parks the member (`_hooks/lifecycle.py:576-646`).

Member state is a small closed set — `spawning`, `active`, `waiting`, `idle`, `sleeping`, `dormant`,
`error`, `retired` (`_bus/pool.py:81-83`) — with `LIVE_STATES` excluding `dormant` and `retired`
(`:83`). The transitions that matter are:

| Transition | Function | Effect |
|---|---|---|
| reserve before launch | `roster_try_reserve_spawn` (`_bus/roster.py:53`) | inserts a `spawning:` placeholder so two spawners cannot both win |
| promote after launch | `roster_promote_spawn` (`_bus/roster.py:129`) | rewrites the placeholder to the real child session, subagent id, model, endpoint |
| park | `roster_park` (`_bus/roster.py:524`) | `waiting` with `pending_wake` bookkeeping |
| retire | `roster_retire` (`_bus/roster.py:750`) | terminal; claims are released elsewhere |

### 2.5 Boot reconciliation and shutdown

A process that dies leaves `active` rows with live-looking timestamps. `reconcile_stale_active_on_boot`
marks them `orphaned=1` and `pending_wake=1` when the owner pid is dead or the boot epoch differs,
and retires placeholders that never got a child session (`_bus/roster.py:616`, with the CAS fence at
`:565`). It does not burn an attempt: an orphan is recoverable work, not a failure.

The counterpart is `BOOT_EPOCH_ID`, a per-process random id written into every roster row
(`_bus/pool.py:50`). That single column is what lets the board distinguish "this member is mine and
alive" from "this member belongs to a process that ended" without a heartbeat protocol.

---

## 3. The four planes

The code does not use the word "plane"; the separation is nonetheless real and maps cleanly onto
module boundaries. Naming it is useful because each plane has a different failure posture.

| Plane | Question it answers | Modules | Failure posture |
|---|---|---|---|
| **Control** | What work exists, who owns it, what was said | `_bus/*` (scopes, steps, messaging, verification), `_board/*` | transactional, fail-closed on state transitions |
| **Enforcement** | May this tool call proceed, from this session, on this path | `_hooks/pre_tool.py`, `post_tool.py`, `_guard/*`, `intent_guard.py` | **fail-open** on internal error, fail-closed on policy |
| **Liveness** | Is this member actually alive, and what should be nudged | `_watchdog/*`, `_hub/*`, `_runner/wake_steer.py` | best-effort, self-healing, never races the DB |
| **Work** | Run the turn, isolate the edits, hand them back | `_runner/*`, `_tools/spawn.py`, `submit.py` | retry/freeze with escalation, never silent success |

The important asymmetry is in row two: the enforcement plane catches its own exceptions and allows the
call (`_hooks/pre_tool.py:3076-3078`, `_hooks/post_tool.py:711-712`). That is a deliberate
availability choice, and it is the reason the audit spends so much effort on whether a *policy* gate can
also throw — a policy that raises is a policy that permits.

---

## 4. The substrate

### 4.1 Partitions and routing

State is not one database. It is:

```
<swarm-bus>/sessions/<owner_slug>_<sha12>/swarm.db     one per root-owner session
<swarm-bus>/sessions/<owner_slug>_<sha12>/blobs/...    content-addressed attachments
<swarm-bus>/sessions/<owner_slug>_<sha12>/scratch/     lane scratch
<swarm-bus>/session_lineage.db                          routing only, zero payload
<swarm-bus>/worktrees/...                               lane checkouts (optional)
```

The partition key is a slug plus a SHA-256 prefix of the canonical owner session, sized to stay inside
Windows path limits (`_bus/lineage.py:17-24`), and every derived path is re-validated with
`is_relative_to` against its root before use (`:42-49`, `:55-69`).

`session_lineage.db` holds three tables and nothing else: `session_routes`, `active_roots`,
`scope_routes` (`store_schema.py:16-44`). Its job is to answer "which partition owns this session or
scope" without copying any coordination payload — hence *zero-payload lineage*. `db_path_for_session`
and `lineage_resolve` are the read paths; the hook resolver prefers an explicit test override, then
the session route, then the scope route (`_hooks/db_conn.py:78-110`).

Why this shape matters: a plugin session must never leak rows into another session's partition. The
isolation is physical, not a `WHERE scope_id=?` convention that one forgotten query can violate.

### 4.2 Transaction discipline

Every write goes through `_run_immediate`, which takes a per-connection lock and retries
`BEGIN IMMEDIATE` on `SQLITE_BUSY` with jittered exponential backoff
(`_bus/pool.py:591`, `store_schema.py:349-364`). Schema creation and migration run under the same
discipline (`store_schema.py:777-808`).

Two properties follow, and both are load-bearing:

- **No long-lived write transaction crosses a tool call.** A handler opens, mutates, commits, closes.
  The desktop read path opens read-only connections instead (`mode=ro`), so a board poll cannot block
  a claim acquisition.
- **Read-modify-write is always CAS-shaped.** Ready-step claiming updates
  `WHERE status='pending' AND COALESCE(child_session,'')=''` and checks `rowcount == 1`
  (`_bus/steps_dag.py:38-44`); scope close CASes `state='open'` (`_bus/scopes.py:551-552`); roster
  wake CASes `waiting→active` (`_bus/roster.py:276`).

### 4.3 Schema

`SCHEMA_VERSION = 8`, `LINEAGE_SCHEMA_VERSION = 1` (`store_schema.py:13-14`). The base schema is 21
tables across six generations, plus an FTS5 virtual table for memory search
(`store_schema.py:618-621`):

| Generation | Tables | Purpose |
|---|---|---|
| v7 core | `scopes`, `steps`, `roster`, `messages`, `cursors`, `claims`, `artifacts` | the coordination core |
| v12 ADE | `facts`, `artifact_annotations`, `reviews` | shared memory, annotation, review quorum |
| v18 campaign | `campaigns`, `epochs`, `backlog_items`, `events` | multi-epoch campaigns and the event ledger |
| v19 governance | `merge_queue`, `pending_external_actions`, `audit_chain` | integration queue, Tier-3 approvals, hash-chained audit |
| v8 scale | `claim_history`, `worktrees` | lease audit trail, worktree registry |
| v24 scale | `scope_counters`, `runtime_kv` | O(1) board sequence, durable runner KV |

Migration is additive and idempotent: each generation has an `ensure_vNN_schema` that creates missing
tables, then `_apply_additive_columns` adds missing columns by `PRAGMA table_info` diff
(`store_schema.py:384-391`). Only one migration is destructive — the v10 artifact rebuild that adds
`version` to the uniqueness key — and it is guarded by inspecting the existing DDL
(`store_schema.py:428-457`). Legacy v6 databases are detected by the presence of the old table set or
by shared tables lacking `scope_id`, and routed through `legacy_v6_migrate`
(`store_schema.py:785-800`).

The columns that carry the runtime's semantics are worth naming, because they are what the board and
the gates read:

- `steps.depends_on_json`, `edges_json`, `requires_verdict`, `evidence_cmd`, `git_base_sha`,
  `attempt`/`max_attempts`, `race_group`, `wave_num`, `orphaned` (`store_schema.py:63-78`);
- `roster.state`, `allowed_paths_json`, `worktree_path`, `pending_wake`, `wake_count`,
  `boot_epoch_id`, `owner_pid`, `orphaned` (`:80-98`);
- `messages.board_seq`, `audience`, `urgency`, `reply_to`, `thread_id`, `wake_exempt`,
  `resolved_ts` (`:100-111`);
- `claims.lease_gen`, `expires_ts`, `heartbeat_ts` (`:114`);
- `scopes.loop_spec_json`, `budget_json`, `oracle_manifest_json`, `paused_pods_json`,
  `watchdog_state_json` (`:46-60`).

### 4.4 The append-only message log

Messages are the board's event source. `post_msg` inserts one row and allocates a per-root
`board_seq` from `scope_counters` in the same transaction, using `UPDATE ... RETURNING` so the
allocation is O(1) rather than a `MAX()` scan (`_bus/messaging.py:462-494`). The counter is seeded once
from legacy messages if it is missing (`:484-492`), and a one-time backfill assigns sequences to
pre-counter rows while preserving their order (`store_schema.py:393-416`).

`board_seq` is deliberately *per root swarm*, not per scope and not global. A tree of nested scopes
therefore has one total order that both the SSE watermark and the WS slice hash can agree on, without
a global lock.

The append-only rule needs one precise qualification, because the code does three things that are not
pure insertion:

1. **Lifecycle stamps.** `steer_delivered_ts`, `resolved_ts`/`resolved_by`, and
   `attachments_json` are updated after insert (`_bus/messaging.py:634-635`;
   `mark_steer_delivered` at `:669`). The body is never edited.
2. **Closed-scope retention.** Once a scope is not `open`, `post_msg` deletes all but the newest
   `RETAIN_MESSAGES = 5000` rows, preserving unresolved `need_decision` messages
   (`_bus/messaging.py:636-641`; constant at `_bus/pool.py:110`). This is retention, not mutation —
   but it means "append-only" is a live-scope contract, not a permanent one.
3. **Cursors.** Read position lives in `cursors`, keyed `(scope_id, child_session, channel)`
   (`store_schema.py:113`), so inbox reads never touch the message rows themselves.

Each post also publishes `board.post` to the event hub with the message id, sequence, kind, audience
and attachments (`_bus/messaging.py:648-665`). That single publish is what wakes the cockpit.

---

## 5. DAG, readiness, attempts

### 5.1 Dependency expressions

`depends_on_json` is not a list of ids; it is an expression tree evaluated by `_eval_dep_expr`
(`_bus/steps.py:164-207`). Supported forms:

| Form | Semantics |
|---|---|
| `3` or `"3"` | step 3 is `done` or `skipped` |
| `[1,2]` | implicit `all` |
| `{"all": [...]}` | every child satisfied |
| `{"any": [...]}` | at least one satisfied |
| `{"quorum": {"k": n, "of": [...]}}` | at least `n` of the listed steps satisfied |
| `{"on_fail": [...]}` | at least one listed step is `failed` or `blocked` |

`on_fail` is how a repair lane is expressed without inventing a second graph: it is satisfied by
failure, so it becomes ready exactly when the thing it repairs broke.

### 5.2 Ready set and claiming

`step_ready` lists `pending` steps whose dependencies are satisfied (`_bus/steps.py:228-231`).
`step_claim_ready` then atomically upgrades one of them to `active` and binds the claimant
(`_bus/steps_dag.py:9-47`). The selection order is: explicit `step_id`, then role match, then
earliest ready (`:26-34`). `step_claim_cas` is the runner-side variant that also honours a pinned
`subagent_id` and `lane_key` (`_bus/steps.py:233-264`).

Both funnel through `_run_immediate`, so the "list ready then claim one" window is closed by the
`status='pending' AND child_session=''` predicate: a concurrent claim loses with
`"step claimed concurrently"` rather than double-assigning.

### 5.3 Mutation with cycle checks

Three operations mutate the graph, and all three are cycle-checked inside the transaction:

- `plan_steps` rejects `depends_on_indices` that do not point strictly backwards, and rejects unknown
  external ids (`_bus/steps_dag.py:235-245`);
- `step_reparent` computes the transitive downstream closure of the step and refuses a new dependency
  inside it (`:420-429`);
- `step_split` validates every child against the parent's downstream closure *before* writing, then
  rewrites downstream `depends_on` references through `_rewire_dep_expr` so the graph stays connected
  (`:473-524`).

Coordinator/lead anchor steps are protected: `step_skip`, `step_cancel` and `step_split` refuse them
without `force=True` (`:300-306`, `:353-359`, `:461-466`). This is a governance property, not a
convenience: the orchestration step is the audit's anchor, and silently skipping it is how a swarm
"completes" without doing anything.

### 5.4 Cyclic edges

`edges_json` adds a second, declarative graph that is evaluated *after* a step ends:
`evaluate_step_edges` matches a condition against the outcome and optional metric, then returns an
action — `warm_reassign`, `trigger_step`, or `escalate_coordinator` (`_bus/steps_dag.py:578-664`).
Loop counters are stored in `work_packet_json.edge_loops`, and exceeding `max_loops` converts the edge
into an escalation instead of a loop (`:618-632`). Conditions are deliberately tiny:
`pass`/`fail`/`done`/`blocked`/`needs_info`, `verdict == x`, or `metric >= n` (`:556-576`).

The design point: cyclic behaviour is data the coordinator writes once, evaluated deterministically
without an extra LLM turn.

### 5.5 Attempts and freezing

`step_retry_or_freeze` increments the attempt and returns the step to `pending` while
`attempt < max_attempts`; at the cap it parks the step in `waiting` with an `escalation_json`
(`_bus/steps.py:633-691`). This is the "two-fail freeze" the skills document: a lane cannot spin
forever, and the human-visible outcome is an escalation, not a silent stop.

---

## 6. Claims and leases

### 6.1 What a claim is

A claim is a path lease: `(scope_id, item) -> holder_session`, with `lease_gen`,
`expires_ts`, `heartbeat_ts` (`store_schema.py:114`). Items are normalised so that `dir`, `dir/`,
`dir/*` and `dir/**` collapse to one key (`store_schema.py:301-335`). On POSIX the normalisation is
case-preserving — a fact that becomes a known limit in §14.

### 6.2 Conflict detection

`claim_upsert` sweeps expired rows, resolves the holder's alias set, then checks every live claim in
the claim group for overlap (`_bus/claims.py:588-616`). Overlap is a segment-wise glob comparison with
a DP fallback (`_paths_overlap` at `:178`, `_claim_glob_segments_overlap` at `:149`), not a string
prefix test — `src/a.py` and `src/*.py` conflict, `src/a.py` and `src/b.py` do not.

The return shape on conflict is informative on purpose: `held_by`, `conflict_item`, `lease_gen`,
`expires_in`, and `conflict_scope_id` when the holder is in a sibling scope (`:610-616`). A blocked
writer is told who holds the path and for how long.

### 6.3 Leases and the clock

Lease liveness does not trust the wall clock. `CLOCK_SKEW_MAX_S = 300` bounds how far a wall stamp may
lead the monotonic projection (`_bus/claims.py:22`, `:68-80`); a lease granted by this process is
additionally vetoed against its true monotonic age (`:83-101`). A forward NTP step therefore cannot
mass-expire live leases, and a backward step cannot make a dead lease immortal — it can only delay
expiry, which is the fail-safe direction.

Renewal logic encodes ownership: a lease renewed by the same holder keeps `lease_gen`; a lease taken
over by a different holder increments it (`:637-646`). That generation is what lets a downstream
consumer detect that its claim was stolen rather than renewed.

### 6.4 Fairness

A single holder cannot monopolise a contested group: once another holder is live, a holder may own at
most `max(32, ceil((group_live + 1) * 0.5))` leases (`_bus/claims.py:552-586`). A solo holder is
never capped. This is a *share*, not a worker cap — it does not change how many workers run, only how
many paths one of them can fence off.

### 6.5 History

Every acquire, renew, release and steal writes a `claim_history` row with the lease generation and
expiry (`_bus/claims.py:210-250`). The board exposes the last 25 to the cockpit
(`_board/artifacts_board.py:807`). Without this table, "who had this file at 14:02" is unanswerable
after the fact.

---

## 7. Capacity admission

Capacity is a *logical* admission layer, distinct from the runner's thread semaphores.

`CapacityConfig` describes the host engine's active-session limit, context limit, and reserves
(`_bus/capacity.py:310-447`). `derive_reserves` carves guarantees out of the total for the classes
that must never be starved: control, verify and lead (`:415-446`). Requests are classified into
`control`, `verify`, `lead`, `worker`, `helper` (`:71-75`, `slot_class_for` at `:2379`).

`admit(room, agent_id, ...)` is the entry point (`:2519`). Its behaviour is intentionally boring when
the host reports no capacity: `configured == False` returns `capacity_unconfigured` and the caller
proceeds as if no governor existed (`:2537-2546`). That is what keeps the feature from becoming a
mandatory configuration.

When configured, `CapacityGovernor.spawn` decides in this order (`:1165-1362`):

1. already leased → `granted` (`:1235-1250`);
2. already queued → `queued` with position (`:1251-1266`);
3. context budget exceeds every profile → typed `fallback` (`:1286-1304`);
4. requires a different engine profile → queue for a switch; the plugin never switches the engine
   itself (`:1306-1321`);
5. profile draining → queue (`:1323-1332`);
6. non-essential helper while slots are saturated → `fallback` with a degraded-latency factor
   (`:1334-1352`);
7. a slot is free or can be reclaimed by parking a borrower → `granted` (`:1354-1358`);
8. otherwise queue or reject (`:1360-1362`).

Queued control/verify/lead requests additionally trigger deadlock detection and a bounded repair
attempt before surfacing `capacity_deadlock` (`:2560-2582`, detector at `:1896`, resolver at `:1943`).
The spawn tool turns a `queued` result into a persisted `capacity_queued` packet and a `queued`
response rather than an error (`_tools/spawn.py:1114-1176`).

Three limits are worth stating: the governor is process-local (`CapacityRegistry` at `:2421`), it
models sessions rather than threads, and the runner still enforces its own concurrency caps
independently — global, per-scope, and leaf (`_runner/child_turn.py:406-415`). Two admission systems
is one more than ideal; §14 returns to it.

---

## 8. Board API v3

`API_VERSION = 3` (`_board/room_auth.py:38`). The document is built by `payload_for`
(`_board/projection.py:879`), which returns `(payload, refused)`; the HTTP layer turns `refused` into a
403 rather than a root fallback.

Top-level keys (`_board/projection.py:673-772`) group into five families:

| Family | Keys |
|---|---|
| identity | `ok`, `v`, `plugin_version`, `generated_at`, `root_swarm`, `swarm`, `active_scope`, `scopes_tree`, `viewer`, `status` |
| revision | `rev`, `live_rev`, `slice_revs`, `watermark`, `head_seq`, `board_head_seq`, `raw_head_seq` |
| work | `overview`, `counts`, `tree_counts`, `steps`, `members`, `graph`, `race_groups`, `merge_queue`, `paused_pods` |
| evidence | `artifacts`, `files`, `verdicts`, `audit_chain_status`, `playbook_stats` |
| conversation | `messages`, `board_has_older`, `board_oldest_id`, `board_total`, `claims`, `claim_history`, `blackboard`, `awaiting` |

Slices are the unit of change detection. `slice_revs` hashes each slice's inputs
(`_board/base_slices.py:799`), and `rev` is composed from the board head sequence, the live revision
and the watermark, so two clients that agree on `rev` agree on content. This is what makes the WS
`patch` cheap: only slices whose hash changed are shipped.

Caps are explicit and intentional: messages page at `board_limit` clamped to `1..500` with a default
of 100 (`dashboard/routes_read.py:308-311`), evidence on artifacts is trimmed to 30
(`_board/projection.py:622`), claim history to 25 (`_board/artifacts_board.py:807`), paused pods to 50
(`_board/graph_timeline.py:197`), member task history to 8 (`_board/members_liveness.py:876`). The
board is a view, not an archive.

### 8.1 Liveness and orphans

`_build_members_slice` computes, per member, `quiet_s`, `stalled`, and a `runtime_liveness` object with
`live`, `orphaned`, `orphan_reason`, `owner_pid`, `boot_epoch_id` (`_board/members_liveness.py:819-862`).
Three independent orphan reasons exist (`:840-853`): the DB row says orphaned, the owning pid is dead,
or the boot epoch does not match the running process. A member can be `active` in the database and
manifestly dead in reality; this is where that distinction is made visible rather than inferred.

`needs_you` is deliberately **not** here. It is computed in the escalation slice and is true only when
the scope is open and there is a human-audience escalation at level ≥4 or a pending Tier-3 approval
(`_board/escalations.py:502-507`). Strictness is the point: a board that says "needs you" for every
warning trains the operator to ignore it.

---

## 9. Transport and cockpit

### 9.1 HTTP

`plugin_api.py` registers its routes in one block (`:119-134`): `/telemetry`, `/state`, `/events`,
`/ws`, `/artifact`, `/attachment`, `/say`, `/brief`, `/campaign/control`, `/audit/verify`,
`/approvals/resolve`, `/replay`, `/fork`, `/flamegraph`, `/transcript`. A catch-all registered last
returns a typed `method_not_allowed` with an `Allow` header for known paths and a typed `not_found`
otherwise (`:136-202`).

Auth is per-handler, not a router dependency. Each handler resolves a viewer from host-attested
request state or a signed viewer token (`dashboard/auth.py:1117-1145`), and mutations require the
mutation resolver plus a separate rate bucket (`routes_write.py:579`). Bare session-id headers are
explicitly not trusted (`auth.py:467-504`).

### 9.2 SSE

`/events` is an invalidation channel, not a data channel. The stream starts with `retry: 3000`
(`sse_shim.py:153`) so the browser owns reconnection, then emits `event: state` frames whose payload is
a small count, plus a `: ping` comment every 15 seconds to keep intermediaries from closing it
(`:110-222`).

Waking is event-driven with a safety net. Each iteration waits on an `EVENT_HUB` subscription
(`:148-152`), then compares a revision signature built from the hub revision, the board live revision,
and stat signatures of the partition DB, the state DB and `live_state.json` (`:23-46`, `:168-205`).
The `PRAGMA data_version` read is what lets a frame be emitted when another process wrote the file —
without a 1-second poll.

### 9.3 WebSocket

`/ws` is the stateful path (`ws_transport.py:454`). Lifecycle: origin gate (`:147`), viewer and alias
resolution (`:472`), `accept()`, subscribe with a bounded queue, `hello`, then a loop that coalesces
hub events on a 250 ms window and emits `patch` frames containing only changed slices
(`:579-588`, `:786-800`). A heartbeat goes out every 15 s (`:824`), and an 8 s signature check acts as
catch-up if an event was coalesced away.

The two transports are not redundant. SSE says "something changed, refetch"; WS says "here is the
delta, and here is the lane's live token stream". A client that only implements SSE still converges;
it just does more work.

### 9.4 Cockpit

`packages/desktop/src/06-transport.js:3` implements the browser side as a three-state machine:
WebSocket, then `EventSource`, then a 3.5 s HTTP poll (`:64-71`, `:102`, `:188`). Failures fall back
rather than spin: five failed sends or a pre-open close demotes the transport (`:194-205`), and the
transport is surfaced in the store so the UI can show it.

State reconciliation is structural, not a blind replace.
`reconcileStateData(prev, next)` reuses the previous arrays and objects when the relevant
`slice_revs` entry is unchanged (`01-state.js:568-616`), and `mergeStatePatch` shallow-merges a patch
and refuses a root-swarm switch or a closed→open transition (`:620-633`). Applied in the panel hook
(`11-panel.js:1088-1137`), this keeps React identity stable across 250 ms patches — the difference
between a calm cockpit and a re-render storm.

The build is a plain, deterministic concatenation: `src/*.js` sorted by code-point, duplicate top-level
symbols rejected, version placeholder injected from the package manifest, `node --check` at the end
(`build.mjs:59-61`, `:399-432`, `:461-465`). One flat module, one host entry
(`14-index.js:10`). There is no tree-shaking and no per-file scope; a name collision is a build error,
which is the only defence the design has.

---

## 10. Enforcement: pre-tool and post-tool

### 10.1 The pipeline

`_on_pre_tool_call` (`_hooks/pre_tool.py:2321`) is the single choke point for every tool invocation.
Its order is a policy statement in itself:

| # | Gate | Refusal / effect |
|---|---|---|
| 1 | envelope repair for wrapped `tool_call` | may return `action: modify` (`:2332-2345`) |
| 2 | swarm coordinate resolution | sets `is_swarm` (`:2347-2354`) |
| 3 | budget and span accounting | may block on budget (`:2358`) |
| 4 | loop-entropy breaker | blocks a repeated unproductive streak (`:2379-2408`) |
| 5 | role-as-tool rewrite/block | prevents a role name being used as a tool (`:2411-2440`) |
| 6 | opt-in gate for scope open/spawn | refuses an unrequested swarm (`:2443-2451`) |
| 7 | unconditional tamper gate | bus DB, installed runtime, skills (`:2453-2498`) |
| 8 | empty `tool_call` payload | typed repair message (`:2506-2512`) |
| 9 | all-`hive_*` fast allow | also clears the escape latch (`:2514-2518`) |
| 10 | Primary arming | armed-but-unbound fails **closed** (`:2526-2539`) |
| 11 | escape latch | blocks mutations (`:2602-2612`) |
| 12 | scope/roster/step resolution | membership and ownership (`:2622-2662`) |
| 13 | tier-3 gate | irreversible/external actions (`:2689-2691`) |
| 14 | Vision-Only Primary | Primary may not write source (`:2694-2708`) |
| 15 | role write policy, path clamp, git isolation | the main body (`:2710-3038`) |
| 16 | claim conflicts | last, and blocking in `refuse` mode (`:3040-3072`) |

Gate 7 is worth an example, because it is not theoretical: a shell command that reads internal bus
write APIs is blocked by name for *every* session, including Primary, with the message at `:2469`.
That rule is what makes "the bus is not a scripting surface" enforceable rather than advisory.

The return contract is minimal — `{"action": "block", "message": ...}` or `{"action": "modify",
"args": ...}`. Refusals are prose prefixed `[swarm]`, and the audit trail records a `gate_block` event
(`_hooks/tier3_oracle.py:936-944`). There is no machine-readable error code on this path; a model
reads the sentence and adapts.

### 10.2 Claims in the gate

Claim enforcement is mode-driven: `warn` when the scope tier is `A`, otherwise the configured
override or `refuse` (`_hooks/pre_tool.py:3041-3047`). `off` returns allow immediately. Otherwise the
gate extracts write targets per tool family, adds git claim targets derived from pathspecs, and calls
`claim_conflicts_prefix` (`:3048-3061`). In `refuse` mode a conflict blocks with the holder and
remaining seconds (`:3063-3071`).

Note what is *not* here: the gate does not auto-acquire. Acquisition happens at spawn for concrete
allowed paths (`_hooks/lifecycle.py:149`, `:523`), and release happens on submit or stop
(`_tools/submit.py:1129-1147`, `_hooks/lifecycle.py:732`). The gate only adjudicates.

### 10.3 Path and worktree clamps

The clamp is built from three inputs: `allowed_paths` (step packet first, then roster), the project
root, and the member's `worktree_path` (`_hooks/pre_tool.py:2716-2726`), filtered through the role's
capability and write policy (`:2729-2737`).

Target extraction is per family: write tools via `_write_targets` (`_guard/paths.py:340`), code
execution via `_execute_code_target_paths` (`_guard/python_ast.py:600`), shell via
`_terminal_target_paths` (`_guard/shell_lex.py:1741`). A worktree-isolated caller's targets are
re-resolved relative to the worktree and checked against the worktree realpath plus its own scratch
(`_hooks/pre_tool.py:2877-2950`). An empty operand set is not assumed safe: it falls back to the
shell's unresolved-mutation check (`:2906`) or a cwd-containment test (`:2914-2920`).

Two bypasses are closed explicitly: NTFS alternate data streams and symlink escapes
(`:2849`, `_has_unsafe_target_path` at `_guard/primary_gates.py:695`), and package installation that
would write outside the lane (`:2951-2962`).

### 10.4 Git isolation and opaque shell

Git gets its own analyser because `git` is a shell inside a shell. `_git_sub_is_mutating` classifies
subcommands with argument sensitivity (`_hooks/pre_tool.py:1160-1195`): `branch` is mutating only with
`-d/-D/-m`, `tag` listing is read-only, `worktree` is mutating except `list`, `config` except `--get`.
`_git_command_is_mutating` then treats any unparseable invocation, any run-time argv source, and any
unresolved alias body as mutating (`:1196-1215`) — the default is guilt.

`_git_isolation_violation` returns `(reason, claim_targets)` (`:1561`). It refuses unbalanced quoting,
`-c alias.x='!...'` bodies for every caller, run-time argv (`xargs`, `find -exec`, stdin shells,
`eval`) for clamped callers, unknown repositories, a worktree caller whose repo resolves to the
project root, `git worktree` lifecycle commands, submodule operations outside the lane, deletes or
forces on protected refs, and commits whose staged or unstaged paths violate the lane
(`:1580-1757`). The invocation walker that feeds it handles `cd` anchors, env assignments, variable
command words, nested `bash -c`, `find -exec`, `parallel`, `eval`, `awk`, and `xargs`
(`:949-1155`).

Opaque shell is refused **conditionally**. `_opaque_shell_reason` classifies function definitions,
grouping, negation, control keywords, `eval`/`source`, inline `-c` payloads, pipelines into a stdin
shell, backtick substitution and unbalanced quoting (`_guard/shell_lex.py:2109-2173`). The gate then
blocks only when the caller is worktree- or path-clamped (`_hooks/pre_tool.py:2760-2775`), with the
message telling the caller to run a simple, fully parsed command. For an unclamped caller, opacity is
not a refusal — it only forces the role policy to evaluate the call. That asymmetry is the design:
confinement is what makes opacity dangerous, so opacity is what confinement refuses.

### 10.5 The project-root escape net

This is the layer that catches a lane which *did* something the classifier missed.

Before a risky call from a worktree- or git-clamped caller, `_watch_project_root` snapshots HEAD and a
working-tree digest under a per-session, per-tool-call key (`_hooks/pre_tool.py:1832`, probe at
`:1779`). After the call, `_project_root_integrity_check` diffs paths and HEAD, ignoring known
ephemeral artefacts (`_hooks/post_tool.py:121-171`). On a mismatch it notes the escape with the
offending paths, adds a role hint, and posts a pinned `need_decision` to the board
(`post_tool.py:183-189`, `:60-88`).

Every subsequent mutation from that session is then blocked (`_hooks/pre_tool.py:2602-2612`) with a
message that names the reason and the recovery route (`:1913-1925`). The latch is time-bounded (900 s,
`:200`) and is cleared by the remediation path itself — any call that is entirely `hive_*` clears it
(`:2514-2518`), because escalating through the swarm tools is how a lane reports what it did.

### 10.6 Post-tool

`_on_post_tool_call` (`_hooks/post_tool.py:432`) does four jobs: resolve the inner calls and per-entry
metadata (`:445-483`), run the project-root integrity assertion (`:496-497`), update telemetry,
activity streak and budget (`:499-548`), and record or invalidate evidence (`:656-708`).

Evidence is the part that closes the loop with the submit gate: a non-trivial terminal command records
`(command, returncode, tree_sha)` against the step (`:693-708`), and any non-doc, non-scratch edit
invalidates prior evidence (`:656-691`). `transform_terminal_output` is capture-only and always
returns `None` (`:352-368`); it exists to observe, not to rewrite.

`_on_pre_verify` (`:801`) is the turn-end counterpart: if the turn mutated, it requires evidence
matching the current tree SHA and returns `{"action": "continue", "message": ...}` once per turn
(`:816-911`). This is the mechanism that makes "verify before you claim done" a runtime behaviour
rather than a prompt request.

### 10.7 The posture

Three statements summarise the enforcement plane:

1. **Policy failures are closed; engine failures are open.** Broad `try/except` with an allow on
   exception (`_hooks/pre_tool.py:3076-3078`).
2. **A missing store disables gating for the session.** `_open_gate_conn` returns `(None, False)`
   (`:1928`), and the hook logs `store unavailable` (`_hooks/db_conn.py`). This is the OS-03-R1
   residual, and it is the single most important caveat in this section: an unreadable partition turns
   a confinement layer into a no-op for that session.
3. **Layer, don't centralise.** Claims, path clamp, git analyser and the escape latch are independent.
   Any one can miss; the design assumes the others are watching. That is also why the residual risk in
   §14 is phrased as "the enumerated spellings are blocked", not "escape is impossible".

---

## 11. Execution: spawn, turn, packet, submit, merge, close

### 11.1 Spawn

`hive_spawn` (`_tools/spawn.py:435`) validates the role and profile, creates or adopts a step, decides
isolation (worktree vs shared claims) from the role's write capability and the config default
(`:970-987`), optionally provisions a worktree and records `worktree_path`/`branch_name`/`base_sha`
into the packet (`:1019`), requests a capacity slot (`:1114`), and then calls `driver.spawn_step`
(`:1200`).

`_runner/spawn.py:68` is where the preconditions live: scope open, step present and not already
done/active, no lane conflict, stale assignee cleared (`:73-179`); dependencies satisfied or explicitly
queued (`:182-238`); write policy resolved (`:282-314`); worktree provisioned if needed (`:325-343`);
budget checked (`:376`); exclusive claims pre-bound (`:392-408`); packet compiled (`:474`); roster
placeholder reserved (`:604`); child launched and placeholder promoted (`:754`); step bound (`:787`);
turn dispatched (`:798`).

Two ordering choices matter. The budget check is skipped when an existing member was found
(`:362-374`), so re-waking a teammate does not consume a spawn budget. And claims are bound *before*
the child launches (`:392-408`), so a conflict fails the spawn rather than the child's first write.

### 11.2 Child turn

`_submit_persistent_child_turn` (`_runner/child_turn.py:314`) queues a worker onto the executor and
returns a wake token immediately (`:728`). A newer token supersedes an older one and the stale worker
rolls back (`:336-340`, `:418-444`), which is how a rapid double-wake does not become two concurrent
turns on one member.

Concurrency is enforced by three semaphores acquired in order — global tree, leaf, per-scope — with
coordinators and unblockers bypassing them (`:406-415`). A cold child rebuilds context from its
`tip_session_id`, and if the history is empty it recompiles the work packet (`:497-598`). The actual
agent loop runs inside Hermes core; the plugin observes it only through stream callbacks
(`_runner/stream_callbacks.py:155`).

### 11.3 Work packet

`compile_work_packet` returns **a prompt string**, not JSON (`_runner/work_packet.py:524`). That is a
deliberate boundary: structured state stays in `steps.work_packet_json` (`:268`), and the child sees a
rendered brief with role, workstream, goal, assignment, constraints, acceptance, editable or review
paths, scratch directory, out-of-scope list, checks, prior feedback, relevant memory facts, optional
playbook bullets, a worktree note, and a workspace file index (`:723-839`).

Blinded roles (`breaker`, `blinded_review`) get maker commentary and prior-failure text stripped
(`:551-575`). This is the mechanical half of anti-sycophancy: a blinded judge cannot read the author's
rationale.

### 11.4 Submit

`hive_submit` (`_tools/submit.py:376`) is the only path that turns work into state. It checks
ownership (`:463-482`), fences on the owner generation (error `stale_owner`, `:488`), returns an
idempotent replay for a duplicate submit (`:537`), and then applies the writer gate: contract
completeness and citation checks (`:948-967`), and evidence — an `evidence` artifact with
`returncode == 0`, valid, matching the delta's `git_tree_sha`, and satisfying the declared command
(`:981-1049`).

The transition itself is one `BEGIN IMMEDIATE` (`:1056-1094`) calling `step_submit`
(`_bus/steps.py:528`), which writes the delta artifact (`:557-560`), sets `waiting` when a verdict is
required and absent (`:561`), updates status/attempt, posts a board message or opens an escalation
(`:570-600`), and returns the gate evaluation.

The verifier path is separate and stricter: only `pass|fail|needs_info`; PASS is blocked by a blind
visual verdict requirement and by a zero-evidence sycophancy guard (`:629-641`), and the verdict is
recorded through `verdict_record`, which refuses a judge who is the step author or the scope owner
(`_bus/verification.py:268-292`) and refuses a judge who produced a write delta in the scope
(`:301-310`). Same-model-family judging is not blocked; it is recorded
(`:311-322`), so the board can show a reviewer that the judge shared the author's family.

`gate_eval` is the single definition of "verified": valid exit-0 evidence for the attempt, optionally
matching the delta's tree SHA, plus a PASS verdict when the step requires one
(`_bus/verification.py:439-497`).

### 11.5 Merge, integrate, close

Handback is per-lane. A worktree lane commits inside its own tree (hooks are not bypassed), inserts a
`merge_queue` row, then merges into an integrate worktree; a conflict aborts and records
`conflict_files` plus a refinery packet (`_runner/worktrees_git.py:540-779`). Batch integration
re-checks that every row actually landed using `merge-base --is-ancestor` before flipping it to
`applied` (`_runner/worktrees_handback.py:566-679`) — a merge command that returns zero is not
evidence that the commit is an ancestor.

Close is two-phase by design. `scope_mark_closing` evaluates readiness and CASes `open → closing`
(`_bus/scopes.py:496-564`), and it recovers a row stranded in `closing` by a crash instead of wedging
the scope (`:507-518`). `scope_close` re-evaluates, force-skips non-terminal steps only when forced,
and computes `verified` — which is set false when a skipped writer hid a delta, and false when a
forced root close has writers but no judge pass or converged review (`:647-709`). The two-phase split
is what makes "closing" observable and recoverable rather than a boolean.

---

## 12. Invariants and where they are enforced

| Invariant | Enforcement point |
|---|---|
| One partition per root owner; no cross-session rows | `_bus/lineage.py:42-53`; `_hooks/db_conn.py:78-110` |
| Every write is a short `BEGIN IMMEDIATE` transaction | `_bus/pool.py:591`; `store_schema.py:349-364` |
| Messages are append-only while a scope is open | `_bus/messaging.py:600-641` (body never updated; retention only on closed scopes) |
| `board_seq` is per-root, gapless and O(1) | `_bus/messaging.py:462-494`; `store_schema.py:185-190` |
| A ready step is claimed exactly once | `_bus/steps_dag.py:38-44`; `_bus/steps.py:261-263` |
| The DAG has no cycles, including after split/reparent | `_bus/steps_dag.py:240-245`, `:420-429`, `:473-524` |
| Coordinator anchor steps cannot be skipped/split silently | `_bus/steps_dag.py:300-306`, `:461-466` |
| A lease cannot be expired by a forward clock step | `_bus/claims.py:22`, `:68-101` |
| A holder cannot monopolise a contested claim group | `_bus/claims.py:552-586` |
| A tool call cannot write outside its clamp | `_hooks/pre_tool.py:2716-2950` |
| A worktree lane cannot mutate the project root via git | `_hooks/pre_tool.py:1561-1757` |
| Opaque shell is refused for confined callers | `_hooks/pre_tool.py:2760-2775`; `_guard/shell_lex.py:2109-2173` |
| An out-of-lane change is detected and latched | `_hooks/post_tool.py:121-189`; `_hooks/pre_tool.py:2602-2612` |
| Submit requires exit-0 evidence matching the tree | `_tools/submit.py:981-1049`; `_bus/verification.py:439-497` |
| A judge cannot be the author or the owner | `_bus/verification.py:291-292` |
| Closing cannot report verified over zero landed work | `_bus/scopes.py:696-709` |
| Handlers never raise; hooks never abort a turn | `__init__.py:198-208`; `_hooks/pre_tool.py:3076-3078` |

---

## 13. Failure modes

| Failure | What the code does | Residual risk |
|---|---|---|
| Host API drift | `_supported_kwargs` drops unknown kwargs; missing handler → skip with warning | a silently missing tool/section |
| Process dies mid-flight | boot reconcile marks orphans, sets `pending_wake`, retires unborn placeholders (`_bus/roster.py:616-660`) | work resumes only if a wake is replayed |
| Crash between close phases | `closing` rows recovered by boot/tick reconciliation (`_bus/scopes.py:507-518`; `_watchdog/service.py:95-113`) | narrow window, covered |
| Wall-clock step | monotonic lease projection (`_bus/claims.py:68-101`) | WAL checkpoint throttle still wall-clock (SCALE-04 residual) |
| Store unreadable | hook logs and returns `None`, gating disabled (`_hooks/db_conn.py:78-110`) | **fail-open** (OS-03-R1) |
| Classifier miss | escape latch catches the write after the fact (`_hooks/post_tool.py:121-189`) | latch fires on benign root changes |
| Child turn crashes | quota → model-tier fallback; else park as `error` + escalation (`_runner/child_turn.py:634-691`) | escalation must be seen |
| Submit without evidence | refused with a remediation message (`_tools/submit.py:981-1049`) | no default check for one-artifact goals |
| Merge returns zero | ancestor check before marking applied (`_runner/worktrees_handback.py:664-679`) | — |
| Claim stolen | `lease_gen` increments; renew fails with `not_held` (`_bus/claims.py:637-657`) | caller must re-read |
| Watchdog wedged | `get_status` exposes `degraded`, `sweep_age_s`, `restarts` (`_watchdog/service.py:27-83`) | needs a consumer to alert |

Two of these are structural rather than incidental. The **fail-open hook** is the price of never
breaking a user's turn: defensible for a plugin, indefensible as a security boundary, so the honest
framing is that confinement holds while the store is readable. The **escape latch** is a correct
mechanism with an operator-experience defect: it fires on any unclaimed change in the project root,
including a change the human made, and its recovery route ("call a `hive_*` tool") is not obvious from
the block message. That is recorded as a P1 usability defect in the live lab (§14).

---

## 14. Known limits

This section is deliberately narrower than "what could go wrong". It lists what the evidence package
actually says, and refuses to upgrade an adjacent green row into a proof.

### 14.1 What the single live run proved

One model-backed run was performed in an isolated environment with its own home directory, against a
stock host, with no primary profile touched (`docs/v25/live-lab-report.md:3-5`). It proved: install,
`--verify` (153 files), `doctor` (9 tools, 18 hooks), scope open, planning, a coder/documenter/verifier
team, a coordinator that stayed alive across the run, and work landing through the merge path
(`:23-29`). The artifact was genuinely self-contained and a headless browser exercised it
(`:30-36`).

That is the strongest behavioural evidence in the repository, and it is still one run of one shape. It
does not prove concurrency at scale, it does not prove crash recovery, and it does not prove the
absence of the defects it happened to hit.

### 14.2 The runtime defects that run found

Four P1s and five P2s are recorded (`docs/v25/live-lab-report.md:40-50`). Three of the P1s are
runtime/substrate defects, not UI polish:

1. **Worktree instruction contradicts the clamp.** The isolated coder was told the project-root path
   and repeatedly tried to write it; the guard blocked each attempt until it wrote inside its worktree
   (`:42`). Every layer behaved as designed; the prompt did not. The failure mode is burnt turns and
   a stall, not an escape.
2. **Submit has no default verification for a single-artifact goal.** `hive_submit(outcome='done')`
   refused until a passing run existed, and a one-file page has no obvious check (`:43`). The gate is
   correct; the missing default is the defect.
3. **The escape latch is not recoverable by instruction.** It fired on unclaimed root changes
   including the operator's own screenshots and helper scripts, then blocked all lane mutations
   (`:44`). This is the §10.5 net working exactly as written, with no acknowledgement command in the
   message.

The fourth P1 is a process-attribution defect (a lane-started browser survived stop, `:45`), which the
ledger records as fixed with residuals at `OS-05` (`docs/v25/audit-ledger.md:99`).

### 14.3 OS-02: unmeasured, not failed

`OS-02` is `UNVERIFIED` at the audit candidate (`docs/v25/audit-ledger.md:96`). The specific claim is
narrow and should be quoted narrowly: macOS APFS case-collision behaviour and TCC-protected paths were
never measured, and claim/glob keys are case-sensitive on every POSIX host. The measured part is that
`os.path.normcase` is the identity on POSIX and `normalize_claim_item` keeps `src/Auth.py` and
`src/auth.py` as distinct keys, so two lanes could claim the same APFS file under different case
(`docs/v25/findings/final-os4.json`, OS-02 evidence; implementation at `store_schema.py:330-335`).

macOS CI being green is not evidence for this question: a suite-level pass does not execute an APFS
case-collision probe, and the tree contains no casefold/APFS/TCC test. The honest statement is "no
evidence", not "unsupported" and not "fine".

### 14.4 OS-07: enumerated verbs pass, spellings remain open

`OS-07` is marked fixed and `PASS` at `a569ae3`, with 80/80 wrapped opaque rows and 168/168 adversarial
rows blocking while in-lane and read-only controls stayed allowed (`docs/v25/audit-ledger.md:100`).
The residual findings are the part that matters for a runtime report:

| Residual | Severity | State | Meaning |
|---|---|---|---|
| `OS-07-R4` | P1 | open | `eval` and interpreter `-e` payloads (e.g. a `system()`/backtick form) are not classified; a writer or read-only verifier can delete outside the lane |
| `OS-07-R5` | P1 | open | PowerShell `& { ... }`, `. { ... }`, `iex` and `Invoke-Expression` execute an outside `Remove-Item` under allow; the read-only verifier also allows the `iex` form because it is classified non-mutating |
| `OS-07-R1` | P1 | fixed | single `&` is now a separator; `>&`/`<&` distinguished |
| `OS-07-R2` | P2 | fixed | cmd `for %i in (...) do rd` expands and blocks |
| `OS-07-R3` | P3 | fixed | `icacls <in-lane> /grant u:f` no longer reads the trustee as a path |

(`docs/v25/findings/final-os4.json`, `residuals`.)

So the accurate sentence is: the enumerated cmd/PowerShell verb set is blocked and measured; two
indirect-execution spellings are known open at P1. Since the escape latch is the compensating layer,
the practical exposure is bounded by whether the latch observes the effect — it does for project-root
changes, and it does not for a deletion outside the project root.

### 14.5 Other runtime-adjacent residuals

| Residual | State | Runtime consequence |
|---|---|---|
| `SCALE-04` wall-clock WAL checkpoint | `PASS_WITH_RESIDUALS` (`docs/v25/audit-ledger.md:79-80`) | a backward clock step suppresses the maintenance checkpoint; SQLite's autocheckpoint still bounds WAL size |
| `OS-03-R1` unreadable store | P2 unchanged (`final-os4.json`) | gating fails open for that session |
| `SCALE-02` claim fairness | fixed, measured at 50/100/200 writers (`reverify-scale.json`) | per-holder share, not a worker cap |
| Capacity governor | process-local (`_bus/capacity.py:2421`) | two admission systems (governor + semaphores) can disagree about "full" |
| Dossiers `01–06` | not regenerated for v25 (`docs/MARKETPLACE-CHECKLIST.md:49`) | `file:line` pointers in the *architecture dossiers* are v24-era; this report's pointers are against `f7f8d4a` |

### 14.6 What this report does not claim

- Not that confinement is complete: the enumerated spellings are blocked, the clamp is enforced per
  tool family, and a second layer observes project-root effects.
- Not that the board is a consistent multi-slice snapshot: each slice has a revision hash and the
  client reconciles by revision, but a read can straddle a write.
- Not that capacity admission is global: it is per process and coexists with the runner's semaphores.
- Not that the runtime is proven at scale: the largest measured concurrency evidence is a
  storage/lease run (200 writers, zero errors, gapless `board_seq`), not a model-backed swarm of that
  size (`docs/v25/findings/reverify-scale.json`).
