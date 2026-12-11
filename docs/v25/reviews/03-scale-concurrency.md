# Review 03 — Scale & Concurrency

**Subject:** `hermes-swarm-native` @ `8eec919` (`audit(v25): record SCALE/DATA/GIT/API wave`)
**Lens:** scale and concurrency — SQLite WAL contention, per-root write serialization, claim CAS, `board_seq` allocation, queues/backpressure, memory, WAL growth, partition sweeps, 100s of workers, depth-3/4 fan-out, and whether any cap is arbitrary.
**Mode:** read-only. No code edits, no installs, no git writes, no swarm tools, no live model calls. The only write is this file.
**Reviewed at the frozen SHA**, not the working tree. The tree carries an in-flight fix set on exactly the files this lens cares about (`_bus/pool.py`, `_bus/claims.py`, `_bus/governance.py`, `_watchdog/*`, `dashboard/*`); §A.1 records what those fixes claim, and every finding below is re-read at `8eec919`.

---

## Verdict

**16 workers: yes, today. 32: only after the write path stops convoying. 100: not on one SQLite file at the current cost per write.**

The coordination store is *correct* under concurrency — I found no P0. At 200 threads the audit measured zero escaped `SQLITE_BUSY`, a unique gapless `board_seq`, zero duplicate step claims, one holder per 32-way claim race, and no deadlock across 12,128 randomized mixed operations. Those are the properties that would have made this a P0 review, and they hold.

What does not hold is **capacity**. Every write for a swarm serializes on one `BEGIN IMMEDIATE` of one partition file, and the measured ceiling is **135 ops/s** with a tail that grows without bound (p95 1.2 s at 50 clients, 4.35 s at 200, max 8.4 s). That is a closed-loop convoy, not a workload limit: the same run did ~1200 transactions. The arithmetic that matters:

| agents | writes/agent/s (peak) | offered tx/s | measured ceiling | utilisation |
|---|---|---|---|---|
| 16 | 3 | 48 | 135 | **0.36 — healthy** |
| 32 | 3 | 96 | 135 | **0.71 — latency degrades, tail-sensitive** |
| 100 | 2–3 | 200–300 | 135 | **1.5–2.2 — structurally impossible; queue depth diverges** |

At *average* rates (one control write per 30 s turn) all three are comfortable — 16 agents need ~0.5 tx/s. The table is the **burst** case: a plan is posted, 32 members each claim a step and reply inside one second. Bursts are what a swarm actually does, and they are what the current write path cannot absorb.

A single-writer store with U ≥ 1 does not "get slow" — it grows an unbounded queue, and every one of those queued writers is a worker whose turn is blocked on a coordination write. At 100 agents this is the failure mode, and no cap, retry, or backoff changes it. Throughput has to rise (cheaper writes, fewer writes) or the workload has to leave the single file.

Two secondary ceilings bite before SQLite does at 100 agents:

- **The board build.** `/state` is a full rebuild (1.54 MB, 391 ms cold at 200 members/10 k messages) and its cache is keyed on table watermarks, so *any* write invalidates it. A busy 100-agent room is never quiescent → every push pays the cold path, and the WS recomputes at up to 4 Hz per cockpit.
- **The caps.** The effective leaf concurrency and spawn depth are read from the **host's** `delegation.*`, not the plugin's own schema (live install: `max_concurrent_children: 12`, `max_spawn_depth: 2`). The plugin's `tree_cap`, `swarm_max_members`, and `max_spawn_depth` all default to `0 = unlimited`. So today there is a *silent* concurrency cap the owner did not set, and no upper bound at all on live members — the exact inversion of what a scale story needs.

**Release position from this lens:** ship for 16. **P1-gated** for 32 until RV03-01/02/03 land and the W1/W3 budgets pass. **Not supported** at 100 without the write-cost reduction in RV03-02 and the incremental projection in RV03-03; publishing "100s of agents" before that is a promise the queue cannot keep.

---

## The model this review uses

There are exactly four serialized resources in the whole design. Everything below is one of them:

1. **One write lock per partition file.** Sub-scopes of one root share a DB file (`db_path_for_owner`), so a depth-3 tree of 85 members has *one* writer. Fan-out across depth does not add files; it adds writers to the same file.
2. **The Python GIL** for the non-SQL work done *inside* the write transaction (claim prefix matching, dependency JSON parsing, roster scans).
3. **The board payload.** One full projection per changed watermark, serialized to JSON.
4. **The sweeper.** One sequential sweep loop per process over every open partition.

Capacity rule used in the budgets: **U = offered / ceiling ≤ 0.5**. At U = 0.5 an M/M/1 queue doubles the mean wait; above 0.8 the tail is a coin flip. This is why the audit's own numbers (p50 1.1 ms, p95 4.35 s at 200 clients) look like two different systems — they are: the uncontended path is microseconds, the queued path is seconds.

---

## Strengths (keep these; they are the reason the failures are latency and not corruption)

1. **`board_seq` is allocated inside the message transaction and is O(1).** `scope_counters` row bump via `UPDATE … RETURNING` (`_bus/messaging.py:152-185`), called in the same `BEGIN IMMEDIATE` as the INSERT (`:278-285`). Measured gapless and unique 1..N with two sibling scopes writing the same root concurrently. This is the right design — no `MAX()+1`, no second transaction, no gap on rollback.
2. **Claim acquisition is a real CAS.** Conflict scan + insert/update happen under one `BEGIN IMMEDIATE` (`_bus/claims.py:370-434`), so a 32-way same-path race leaves exactly one holder (16 `ok:true` = winner + its own renewals, zero errors). `release` frees the row and the retry succeeds with `lease_gen+1`. Cross-scope detection is scoped by `root_swarm_id` + `project_root`, not globally.
3. **Step claim cannot double-assign.** `UPDATE steps … WHERE status='pending'` and a `rowcount==1` check (`_bus/steps.py:261-263`); the audit measured `dup_step_claims=0` at 200 members.
4. **WAL discipline is correct and bounded on an idle or moderately loaded box.** `synchronous=NORMAL`, `journal_size_limit=32 MB`, SQLite's 1000-page autocheckpoint (~4.4 MB measured), plus a 16 MiB passive checkpoint with a 60 s per-DB throttle (`_watchdog/retention.py:23-75`), plus `_release_idle_snapshot()` so pooled connections do not pin a read snapshot between operations (`_bus/pool.py:321-331`). Measured WAL settled at 4.26–4.42 MB after a 4 k-message burst.
5. **Event-driven wake, no idle polling.** `/events` and `/ws` wake on `EVENT_HUB` + `PRAGMA data_version`, subscriber queues are bounded (8/256/512) with in-band coalescing counters, and the desktop bridge has its own 1024-entry priority queue (`_hub/core.py:301,439-444`). A stalled consumer holds memory, never grows it.
6. **Per-root partition + per-repo git lock are the right isolation units.** 8 concurrent lane merges serialized to `max_concurrent_merges=1` with no sibling abort (`SCALE-07`, `GIT-03`); no section of `_bus/*` imports `_watchdog`, so the sweep→connection lock order can never invert (SCALE-03).
7. **Heartbeats are debounced to 30 s in RAM** (`_hooks/db_queries.py:688-706`, `_hooks/state.py:65`), so an idle member costs no writes. Without this, N agents would add N writes per turn for liveness alone.
8. **Handlers do not leak lock errors.** `{"ok":false,"retryable":true}` envelopes on transient DB faults (DATA-04), and no `SQLITE_BUSY` escaped at 50 or 200 clients.
9. **The spawn reservation is a single transaction** covering open-scope check, name uniqueness, budget, and the `spawning` row (`_bus/roster.py:53-84`) — no two coordinators can reserve the same role name.

---

## Findings

Severity is **capacity/operability**: P0 = data loss/corruption or a broken core invariant under load (none found); P1 = the stated target (32, then 100) cannot be met or fails unsafely; P2 = a silent ceiling, an unbounded resource, or an evidence gap that will mislead capacity planning.

### RV03-01 — P1 — Writers convoy on `BEGIN IMMEDIATE` with a 15 s busy timeout and a doubled retry loop: no fair admission, and a single slow writer can stall a caller for minutes

**Evidence.** At `8eec919` the only in-process gate is *per connection* (`_bus/pool.py:510-516`): two different pooled connections — every thread has its own (`_pool_map()` is thread-local, `pool.py:129`) — hit `BEGIN IMMEDIATE` simultaneously and SQLite's busy handler picks the winner.

```python
# _bus/pool.py:520-544
if depth == 0:
    conn.execute("PRAGMA busy_timeout=15000")
    for try_i in range(max_tries):              # _TX_ATTEMPTS = 16
        _schema._begin_immediate(conn, attempts=max_tries)   # ← itself retries 16×
        try: res = fn(); conn.commit(); return res
        except sqlite3.OperationalError as exc:
            if ("locked" in msg or "busy" in msg) and try_i + 1 < max_tries:
                _backoff_sleep(try_i, base_s=0.01, cap_s=0.5); continue
```

and `_begin_immediate` (`store_schema.py:349-364`) retries 16 times with 0.01–0.5 s sleeps **before** raising the error that the outer loop retries again. Measured consequence (SCALE-01, same code): 200 clients → 135 ops/s, p50 1.1 ms, **p95 4.35 s, max 8.38 s**, and the audit's own commentary calls it "a single-writer convoy at 200 members". Theoretical worst case per write, if a writer holds the lock: 16 inner attempts × 15 s busy-wait × 16 outer attempts ≈ **64 minutes** before the tool returns an error — and during that time the caller's turn is blocked, so the watchdog sees a stalled member.

That is the difference between "queueing" and "lottery": the losers do not wait their turn, they wait a random 15 s and try again, which is why p95 is 4000× p50.

**Impact.** At 32 workers, a burst (plan posted, 32 members each claim a step and post) drives U to 0.7–0.9; tail latency becomes scheduler-dependent and the *watchdog* reacts to the resulting stalls by producing more writes (nudges, wake rollbacks), a positive feedback loop on the same lock. At 100 it is the binding constraint.

**Fix.**
1. Land the per-file admission gate (already drafted in the working tree) as a **bounded FIFO**: acquire a per-database-file re-entrant lock with a deadline; only the head touches SQLite's write lock.
2. Once a gate exists, **drop `busy_timeout` to 750–1500 ms** — a 15 s busy-wait is what converts a queue into a stall. Long waits should surface as `retryable` errors with the actual wait in the envelope, not as silent 15 s blocks.
3. **Delete the double retry.** One retry layer, one wall-clock budget (`_TX_RETRY_BUDGET_S`), and no inner retry inside `_begin_immediate` when the caller already budgets.
4. Expose `busy_retries`, `max_wait_ms`, and `queue_depth` per partition in `/state` (or a `/health` slice) so a capacity regression is visible before a user sees a 4 s wait.

**Verification (add as a unit test, no LLM):** with 64 threads on one file and a deliberately slow `fn` (10 ms sleep), assert (a) no call exceeds `budget + one service time`, (b) inter-arrival order is FIFO within 10 %, (c) `SQLITE_BUSY` retries are 0 in-process. Today that test fails (a) by construction.

---

### RV03-02 — P1 — Serialized work per write grows with the size of the scope, so throughput *falls* exactly when the swarm grows

**Evidence.** Five in-transaction scans/writes scale with data held by the swarm, all inside the one write lock:

1. **Every claim acquisition sweeps expired claims first.** `claim_upsert` calls `_sweep_expired_claims(conn, scope_id, now)` unconditionally (`_bus/claims.py:379`; `claim_renew` does the same at `:450`), which is an `UPDATE claims … WHERE scope_id=? AND expires_ts<=?` (`:185`) executed **even when nothing is expired** — an index range over every claim row in the scope. There is no `(scope_id, expires_ts)` index (`store_schema.py:114` declares only `PRIMARY KEY (scope_id, item)`), so the predicate cannot seek.
2. **Then it scans all live claims in the scope and prefix-matches in Python** (`claims.py:402-422`), plus a query per sibling scope sharing `root_swarm_id` (`:387-400`), plus `_claim_holder_ids` (a roster read) and a `claim_history` INSERT per acquire/renew.
3. **Step claim loads every step row in the scope with all columns** — including `work_packet_json` — and `json.loads` the dependency expression per pending row (`_bus/steps.py:240-242, 209-214`).
4. **Spawn reservation counts the live tree** joined across scopes on every spawn (`_bus/campaigns_audit.py:11-13`).
5. **Every post writes the sender's roster row again** (`_bus/messaging.py:322-324`), on top of the 30 s debounced heartbeat — one extra row update per message, inside the same transaction.

At the audit's own 200-member point this is a few hundred rows; at 100 workers each holding 10–30 paths it is **1,000–3,000 claim rows and 300–800 steps**, and every one of those rows is re-scanned on every claim. Service time per write therefore grows with N, which is why throughput at 200 clients (135 ops/s) is no better than at 50 (112 ops/s) despite 4× the concurrency: the convoy's service time grew with the client count.

**Impact.** This is the reason "just raise `max_concurrent_children` to 32" will feel worse, not better: the write path is O(live claims + steps) per write, and the swarm is the thing that grows those tables.

**Fix.**
- `CREATE INDEX idx_claims_exp ON claims(scope_id, expires_ts)` and a `SELECT 1 … LIMIT 1` probe before the expiry UPDATE (or a `WHERE EXISTS` guard), so the common "nothing expired" case is one index seek, not a range update.
- Throttle the expiry sweep per scope in RAM (e.g. once per 5 s per scope) instead of per claim; make `claim_upsert` strictly about the requested item.
- Store a normalized prefix key column (or use `LIKE`/`GLOB` with an index) for path containment instead of a Python scan over all live claims; keep the Python check only as a fallback for exotic patterns.
- `step_claim_cas`: select `WHERE scope_id=? AND status='pending'` with the columns actually needed, or maintain a `(scope_id, status, step_id)` index-only scan; parse dependencies only for rows that pass the cheap filter.
- Do the budget `COUNT(*)` once per reservation in SQL (it is already), but bound it with `LIMIT cap+1` — you only need "is it at the cap", not the exact count.

**Budget to verify:** single-threaded claim `p50` ≤ 1.5 ms with 3,000 live claims and 500 steps (today's shape implies ~2–4 ms from the two range scans alone). Add `tests/v25/test_scale_claim_cost.py` that seeds 3,000 claims / 500 steps and asserts `p95` of 200 serialized `claim_upsert` calls.

---

### RV03-03 — P1 — The board is a full rebuild and its cache is invalidated by any write, so a busy room pays the cold path on every push

**Evidence.** `_board/projection.py:100-131` computes eight watermarks in one query and then:

```python
# projection.py:126-131
# Fast-path full payload cache hit (0 rebuild SQL queries when watermarks & live state unchanged!)
if sc_cache is not None:
    cached_full = sc_cache.get("full_payload_slot")
    if cached_full is not None and c_wm == all_wm_tuple:   # exact equality of every table watermark
```

`all_wm_tuple` includes messages `COUNT/MAX`, claims, steps, roster (`wake_count`, `last_turn_end_ts`), artifacts and governance. Any single post, claim, step transition, or artifact invalidates **the whole payload**, and the rebuild is the cold path: measured **391 ms** first request, **26.5 ms p95 warm**, **1.54 MB** at 200 members / 10 k messages / 40 artifacts (API-05). The warm number is the quiescent case; a 100-agent room has a write every few hundred ms, so a cockpit sees the cold path almost every time.

The push loop compounds it: the WS bundle is the full `board.payload_for(...)` (`dashboard/ws_transport.py:270-303`) recomputed per coalesced batch, coalescing at a fixed **250 ms** (`auth.py:39`, `ws_transport.py:616`). At 200 members that is 4 × 1.54 MB ≈ **6 MB/s per cockpit** through the plugin bridge and 4 × ~200–390 ms of CPU; at 500 members the CPU cost alone exceeds a core.

`COUNT(*)` makes it worse over time: `projection.py:837`, `room_auth.py:822-906`, `base_slices.py:271-299` count every message/claim/artifact row per build, and messages in an *open* scope are never trimmed (RV03-05).

**Impact.** This, not SQLite, is what a user experiences as "the cockpit got slow" at 32–100 agents: a 1.5–4 MB payload per push, re-rendered, on the same machine that is running 100 agent turns. It also means the board's cost is paid by the *owner's* box even when nothing needs attention.

**Fix.**
- Make the slice cache **per table**: reuse the previous messages/claims/steps/roster slices when only their own watermark moved, instead of discarding the whole payload. The plumbing is already there (`sc_cache`, `slice_revs`) — only the invalidation granularity is wrong.
- Replace `COUNT(*)` with maintained counters (`scope_counters` already exists for `board_seq`; add `msg_count`, `claim_count`, `artifact_count`, updated in the same write transaction).
- Make `WS_COALESCE_S` adaptive and configurable: `max(WS_COALESCE_S, members/400)` or a target "≤ 1 push/s per cockpit above 50 members". A 1 s coalesce at 100 members costs 1 push/s instead of 4 and is invisible to a human.
- Serve members/board pages (`board_limit` already clamps messages at 500; do the same for members above ~150) instead of one 1.5 MB document.

**Budget:** `/state` p95 ≤ 100 ms at 16, ≤ 150 ms at 32, ≤ 300 ms at 100 members on a continuously-written room; payload ≤ 2 MB; WS bytes/s per cockpit ≤ 2 MB/s at 100.

---

### RV03-04 — P1 — The effective concurrency cap comes from the host's `delegation.*`, and every *upper* bound defaults to unlimited

**Evidence.** `_hooks/config.py:149-163` reads `ctx.get_config("delegation")` and, when present, overrides `children_raw` from it; `plugin.yaml:56-79` defaults are `max_concurrent_children: 16`, `tree_cap: 0`, `swarm_max_members: 0`, `max_spawn_depth: 0`. On this live install `config.yaml:243-251` says `max_concurrent_children: 12`, `max_spawn_depth: 2`. So:

- the plugin's documented "16" is **not** the active number — 12 is, and an operator raising the plugin schema will see no effect while a host `delegation` block exists;
- depth 3/4 is **impossible on this install** (host caps at 2), regardless of `max_spawn_depth: 0` in the plugin;
- nothing bounds live members: `_budget_snapshot` (`_bus/campaigns_audit.py:9-35`) returns `unlimited: true` when `tree_cap <= 0`, and the module fallback `SWARM_MAX_MEMBERS = 16` (`_bus/pool.py:120`) only applies until the first config refresh overwrites it with 0 — i.e. the *only* number that ever looked like "16 members per scope" is a transient fallback, not policy.

**Impact.** Three separate problems for the same goal: (a) the number the owner thinks they set is not the number in force, so "32 agents" can silently be 12; (b) depth-3/4 fan-out is a config illusion on a default install; (c) with no tree cap, a looping coordinator plus a wide fan-out at depth 2 can enqueue hundreds of members onto a 12-permit semaphore — hundreds of queued executor tasks, one SQLite file, no alarm. That is the "arbitrary cap" question answered honestly: the caps are *arbitrary in both directions* — one is inherited from the host, the others are absent.

**Fix.**
- One source of truth for effective limits, reported in `/state.limits` with `source: "plugin" | "delegation" | "default"`, and a `hive_scope`/doctor warning when the two disagree.
- Sensible non-zero defaults for the upper bounds: `tree_cap = max(4 × max_concurrent_children, 32)` and `swarm_max_members = 64`, with `0 = unlimited` kept as an explicit opt-in rather than the default.
- Make the module fallback follow config (`SWARM_MAX_MEMBERS` should start at 0 and be set only by config), so there is no 16-member surprise on a partially-initialised process.
- Document the depth story: the effective depth is `min(plugin max_spawn_depth, host delegation.max_spawn_depth)`.

---

### RV03-05 — P2 — Durable rows for an open scope have no pruning path, and two of them are read linearly per board build and per verify

**Evidence.** Measured growth (SCALE-05): 20,000 posts on an open scope → 20,000 rows, no cap, 164 B/message; `messages` is trimmed to `RETAIN_MESSAGES=5000` **only when a post lands on a non-open scope** (`_bus/messaging.py:316-321`). `claim_history` gains a row per acquire/renew/expire with no per-scope cap. `audit_chain` is never pruned (DATA-07), and a full verify re-hashes every row in Python (`_bus/governance.py:411-450`, O(N) per call, called by `/audit/verify`).

At 100 workers, a long-lived room plausibly produces 50 k messages/day, 5–20 k claim-history rows/day, and an audit row per mutation. `/state` then pays `COUNT(*)` over that table on every build (RV03-03), and any audit verify walks it.

**Impact.** Latency creep rather than a cliff: the board is fine at 10 k messages (32 ms) and will not be at 1 M rows (~10× the count cost), and audit verify goes from milliseconds to minutes without ever failing.

**Fix.** Time- and size-bounded retention for *open* scopes (keep last N messages plus pinned/decisions/verdicts; cap `claim_history` per scope; segment `audit_chain` with a per-segment anchor so verify is O(segment) and truncation is still detectable — the DATA-07 fix and this one are the same mechanism). Expose `db_bytes`, `rows.messages`, `rows.claim_history` in `/state` so growth is observable.

**Budget:** DB growth ≤ 300 B/message and ≤ 1 KB per claim operation; open-scope DB ≤ 200 MB at 100 agents for a 7-day run; audit verify p95 ≤ 50 ms at 1 M rows.

---

### RV03-06 — P2 — The sweeper has no cross-process leader and takes a write transaction per partition per tick, even when it does nothing

**Evidence.** `sweep.run_once` begins with `sweep_expired_claims(conn)` — a `BEGIN IMMEDIATE` + `UPDATE`, unconditional (`_watchdog/sweep.py:663-668`; `_bus/claims.py:206-208`, `178-191`) — then a passive checkpoint and a retention pass. `_sweep_once_from_disk` iterates every open partition **sequentially**, one connection at a time (`_watchdog/discovery.py:232-253`), with `_SWEEP_LOCK` per process and no cross-process lease. `ensure_started` is called from scope open and from the loop driver (`_tools/scope_lifecycle.py:37`, `_runner/cancel_steer.py:638`, `__init__.py:162`), so every Hermes process that has held a scope runs its own sweeper over the same partition set.

Measured cost: 0.19–0.22 s warm for 50 partitions, 0.86 s cold (SCALE-08) — linear, ~4 ms/partition, no global time budget.

**Impact.** At 50 partitions × 2–3 processes (desktop + gateway + a lab VM pointed at the same home) the overhead is small in absolute terms but it is *write* traffic on files that workers are also writing, and it scales with the number of processes rather than the number of partitions. Past ~2,000 partitions a sweep exceeds one 10 s poll and stall detection degrades proportionally.

**Fix.** A `runtime_kv`/lockfile lease so exactly one process sweeps each partition per tick; a cheap read-only "does anything need sweeping" probe before the write transaction; a time budget with a resumable cursor (sweep ≤ 1 s, continue next tick).

---

### RV03-07 — P2 — Liveness fan-in is hard-capped at 64 shards with a silent drop, read in full per board build

**Evidence.** `_hub/sidecar.py:45-48` sets `_SIDECAR_SHARD_GLOB` / `_SIDECAR_MAX_SHARDS = 64`; `fresh_live_state_shards` reads and JSON-parses every fresh shard, sorts by `updated_ts`, and keeps only the last 64 (`:425-490`) — older writers disappear without a counter. `read_live_state_union` runs on the board path, has no room filter, and accepts a dead writer's legacy mirror (DATA-06).

**Impact.** A host with more than 64 live Hermes writers silently loses the oldest agents' telemetry and activity — at exactly the scale ("hundreds of agents for other users") where telemetry matters most. Per-build cost is O(shards), so the board pays 64 file reads on Windows each time.

**Fix.** Raise/parameterise the cap to the active session count (or 256) and return `shards_dropped` in the payload so the truncation is visible; pass `root_swarm_id` through the union (the DATA-06 fix); cache parsed shards by `(path, mtime, size)` instead of re-parsing per build.

---

### RV03-08 — P2 — Connection and thread fan-out is uncapped and untuned; the pool grows with the thread pool, not with the database

**Evidence.** The connection pool is thread-local with `_POOL_MAX_PER_THREAD = 2` (`_bus/pool.py:129`) and **no global cap**; `_GLOBAL_POOL_REGISTRY` exists only to close connections (`:387-395`). `_configure_conn` sets `busy_timeout=15000`, `foreign_keys=ON`, `synchronous=NORMAL`, `journal_size_limit` — **no `cache_size`, no `mmap_size`, no `page_size`** (`:295-303`), so each connection carries SQLite's default ~2 MB page cache. Executor sizing is `max(32, cap + 16, min(512, queued + 16))` (`_runner/cancel_steer.py:66-79`) — the 512 clamp applies only to the queued term, so `cap = 100` yields 116 threads and `cap = 600` yields 616. `_DynamicSemaphore.acquire` busy-polls with `cond.wait(timeout=0.5)` and `notify_all` (`_runner/state.py:142-157`): at 100 blocked waiters that is ~200 wakeups/s through the GIL for no progress.

**Impact.** At 100 workers the plugin's own footprint is up to ~116 threads × (1–2 connections) × (~2 MB page cache + connection state) ≈ **230–450 MB** worst case before a single token of model context, plus ~116 handles. On the 96 GB audit box that is invisible; on a 16 GB laptop it is the difference between 100 agents and 40.

**Fix.** Cap connections globally (e.g. 32 per database, shared across threads) and set `PRAGMA cache_size=-8000` explicitly; clamp the executor to `min(512, cap + 32)`; replace the poll-wait semaphore with a condition wait (no timeout) or a `threading.Semaphore` re-created on cap change. Report `threads` and `sql_connections` in `/state`.

**Budget:** plugin-attributable RSS ≤ 150 MB @16, ≤ 300 MB @32, ≤ 700 MB @100; handles ≤ 3N; no monotonic growth over a 2 h soak.

---

### RV03-09 — P2 — Fixed-size caches keyed by room/scope count thrash above 64, and the push coalesce window is not configurable

**Evidence.** `_board/watermarks.py:21` `_SLICE_CACHE_MAX = 64`, `:26` `_AUDIT_CACHE_MAX = 64` — LRU over `(db_key, root_swarm_id, scope_id)`. `WS_COALESCE_S = 0.25` and `WS_CATCHUP_S = 8.0` are module constants (`dashboard/auth.py:39,41`), not config.

**Impact.** A host with more than 64 concurrently-viewed rooms/scopes evicts payload caches before they are reused (the exact opposite of the intent), and the 250 ms push window cannot be relaxed for a 200-member room where 1 s would be correct.

**Fix.** Size the caches from active sessions (`max(64, 4 × active)`), and expose `ws_coalesce_s` in `config_schema` with a member-count-aware default.

---

### RV03-10 — P2 — The evidence does not cover the operating point it is meant to justify (16 and 32 are unmeasured; the 200-thread probe oversubscribes the host 6:1)

**Evidence.** SCALE-01 measured **50** and **200** members with 50/200 *threads* on a 32-logical-core i9-13900K. 200 threads on 32 cores is a 6:1 oversubscription: part of the 4.35 s p95 is OS scheduling and GIL contention, not SQLite, and the report contains no run at 16 or 32 — the two numbers the owner actually cares about. `ops_per_s` is reported as a single closed-loop figure, so it cannot be decomposed into service time vs queue time, and no per-op p50/p95 is reported for the individual functions (except `roster_upsert` p95 7.3 s).

**Impact.** The current SCALE verdict ("PASS at 50 and 200") is technically true for correctness and misleading for capacity: at 200 clients the system is saturated, and the audit never measures the healthy region, so there is no baseline to detect a regression against.

**Fix.** The matrix below: fix thread count to the worker count, add think-time and burst modes, report service time separately from queue time, and store a JSON receipt per run under `docs/v25/bench/`.

---

## Keep / Change / Defer

| # | Decision | Item | Why |
|---|---|---|---|
| K1 | **Keep** | `board_seq` in-transaction allocator (`messaging.py:152-185`) | O(1), gapless, no second transaction; do not "simplify" it into `MAX()+1` |
| K2 | **Keep** | Claim/step CAS under `BEGIN IMMEDIATE` | Proven at 32-way race; the single-writer lock is the correct primitive for a *file* store |
| K3 | **Keep** | One partition file per root owner | Correct isolation unit and the restore story (DATA-05); sharding per scope is a later, larger change |
| K4 | **Keep** | WAL settings + 16 MiB passive checkpoint + `_release_idle_snapshot` | WAL bounded at ~4–16 MB measured; readers do not starve writers |
| K5 | **Keep** | Event-driven wake + bounded coalescing queues | Zero idle polling is a real product property; do not replace with polling |
| K6 | **Keep** | 30 s debounced roster heartbeat | Avoids N writes/turn for liveness |
| C1 | **Change** | Fair per-file admission + one retry layer + `busy_timeout` 750–1500 ms (RV03-01) | Highest-leverage single change; the in-flight fix is the right direction but must be bounded and tested at 32/100 |
| C2 | **Change** | Claim/step write cost: `(scope_id, expires_ts)` index, throttled sweep, no full-scope Python scan (RV03-02) | Makes throughput independent of swarm size; prerequisite for 100 |
| C3 | **Change** | Per-table slice cache + maintained counters + adaptive `WS_COALESCE_S` (RV03-03) | The board, not SQLite, is the first ceiling at 100 agents and the first thing a user feels |
| C4 | **Change** | One effective-limits source, non-zero `tree_cap`/`swarm_max_members` defaults, `/state.limits` (RV03-04) | Removes the silent 12-vs-16 and unlimited-tree surprises |
| C5 | **Change** | Global connection cap + `cache_size`/`mmap_size` + executor clamp (RV03-08) | Makes the per-agent footprint predictable on 16 GB machines |
| C6 | **Change** | Sweeper lease + read-only idle probe (RV03-06); sidecar cap + drop counter (RV03-07) | Cheap, removes two silent multi-process defects |
| C7 | **Change** | Open-scope retention + audit segmentation (RV03-05) | Converts unbounded growth into a budget the benchmark can enforce |
| D1 | **Defer** | Sharding one room across multiple writer files | Only needed above ~150 concurrent writers; large change, breaks single-file restore until a manifest lands |
| D2 | **Defer** | Any external store (Redis/NATS/Postgres) | Explicitly out of scope (no third-party services) and not required to reach 32 |
| D3 | **Defer** | Delta/diff protocol for `/ws` (send changes, not the bundle) | Do C3 first; deltas without a correct slice cache just move the cost into the client |
| D4 | **Defer** | Cross-process mutex per `(scope, session)` turn | Single-gateway topology is the supported model today; document it instead of building it |
| D5 | **Defer** | Depth-4 fan-out support/tests | Host `max_spawn_depth=2`; the plugin should report the effective depth, not test a topology the host forbids |

---

## Benchmark plan — 16 / 32 / 100 workers

**Ground rules (so the numbers are attributable and cheap).**

- No LLM calls: the harness stubs the model client and measures the *coordination plane* only. No third-party services.
- Fresh `HERMES_HOME` per run; one root room; N worker threads == N workers (no oversubscription); pin the process to the 32 cores available and record CPU count with the receipt.
- Three runs per point; report median and p95/p99. Every run writes `docs/v25/bench/<scenario>-<N>.json` (params, host, per-op counts, service vs queue time, WAL peak, RSS, handles, DB bytes).
- Measure **service time** (one thread, no contention) separately from **queue time** (N threads). The ratio is the whole story; the audit currently reports only their sum.
- Sanity gate: the same harness must reproduce the audit's baseline at 50/200 threads within ±20 %, or the environment differs and the run is void.

### Scenario matrix

| ID | Scenario | Load | What it proves |
|---|---|---|---|
| W0 | Service time | 1 thread, 500 iterations of each op (post, claim, step claim, audit, roster upsert, inbox read) | Uncontended cost per op; derives the real write ceiling `T = 1/s_max` |
| W1 | Mixed control plane | N threads, think-time 0 (saturation) | Throughput ceiling + queue time at N; `T(N)` must not fall as N rises |
| W2 | Turn-realistic | N threads, 2 writes/agent, 15 s think-time | The steady state a real swarm lives in; p95/p99 of a control write |
| W3 | Wake latency | N waiting members, coordinator posts one directed message per member | post→wake p50/p95/p99 (stubbed model makes the turn start measurable) |
| W4 | Claim contention | N/2 threads racing K ∈ {1, 10, 100} overlapping paths, N/2 disjoint | One holder per path at every K; claim p95 vs live-claim count (1 k/3 k rows) |
| W5 | Board under fire | 1 cockpit (WS) + 1 `/events` client against a room written at 5/s | `/state` p95, bytes, WS bytes/s, CPU share of the projection |
| W6 | Depth fan-out | Tree 1→3→9→27 (40 members) on one root | Contention amplification vs a flat 40; no deadlock; depth does not add files |
| W7 | Soak | 32 workers, realistic think-time, 2 h | WAL peak, DB growth/agent-hour, RSS/handle drift, `claim_history`/audit growth |

### Pass/fail budgets

Derived from `U = offered/T ≤ 0.5` at the stated offered load; "today" = measured at `8eec919`.

| Metric | 16 workers | 32 workers | 100 workers | Today |
|---|---|---|---|---|
| **Write ceiling `T`** (W0/W1) | ≥ 250 tx/s | ≥ 300 tx/s | ≥ 400 tx/s | 135 tx/s (flat) — **fail 32/100** |
| **`T(100)/T(16)`** (no collapse) | — | — | ≥ 0.9 | not measured |
| **Control-write p95** (W2) | ≤ 40 ms | ≤ 60 ms | ≤ 120 ms | 7.4 ms/op elapsed at U≈1; p95 4.35 s |
| **Control-write p99** (W1 burst of 3N ops in 1 s) | ≤ 200 ms | ≤ 500 ms | ≤ 1.5 s | max 8.4 s @200 — **fail** |
| **Any single write** | ≤ 1 s | ≤ 1.5 s | ≤ 2 s | 8.4 s — **fail** |
| **DB busy** | 0 escaped `SQLITE_BUSY`; retries ≤ 1 % of ops | 0; ≤ 1 % | 0; ≤ 1 % | 0 escaped, retries unmeasured |
| **Wake p95 / p99** (W3) | ≤ 200 / 600 ms | ≤ 350 / 1000 ms | ≤ 800 / 2500 ms | not measured |
| **Claim fairness** (W4) | 1 holder/path, 0 duplicate grants in 10 k races | same | same | 1 holder @32-way — pass |
| **`/state` p95 / bytes** (W5) | ≤ 100 ms / ≤ 2 MB | ≤ 150 ms / ≤ 2.5 MB | ≤ 300 ms / ≤ 3 MB | 32 ms warm / 391 ms cold / 1.54 MB — **fail at 100** |
| **`/state` cost at 100 k messages** | ≤ 2× the 10 k-message p95 | same | same | not measured |
| **Sweep tick** (W7, 10/100/1000 partitions) | ≤ 300 ms | ≤ 1 s | ≤ 3 s (with cursor), never > 1 interval | 0.19 s/50 (measured), ~4 s/1000 (extrapolated) — **fail** at 1000 |
| **Plugin RSS delta** (W1) | ≤ 150 MB | ≤ 300 MB | ≤ 700 MB | 35 MB @8 threads — pass, untested at 100 |
| **Handles** | ≤ 3N | ≤ 3N | ≤ 3N, no growth over soak | +9 @8 threads |
| **WAL peak per partition** | ≤ 32 MB, no `busy` checkpoint longer than 5 ticks | same | same | 4.4 MB idle — pass, untested under fire |
| **DB growth** | ≤ 300 B/message, ≤ 1 KB/claim op | same | same, ≤ 200 MB per 7-day room | 164 B/message — pass on rows, **no cap on count** |
| **Audit verify p95** at 1 M rows | ≤ 50 ms | ≤ 50 ms | ≤ 50 ms | O(N) Python re-hash — **fail** |

**Stop-the-line (any one = the point fails regardless of averages):** any escaped `SQLITE_BUSY` or 5xx; any write > 2 s; throughput that *falls* by more than 30 % when N triples; a duplicate claim holder; RSS growth > 5 % over the 2 h soak; WAL > 64 MB transient or a checkpoint reporting `busy` for > 5 consecutive ticks.

**What "pass at 32" buys, concretely:** 32 workers × 3 writes/s = 96 tx/s. Against today's 135 tx/s ceiling that is U = 0.71 — too close, and the reason the tail already looks like seconds. Against the 300 tx/s target it is U = 0.32, which leaves headroom for a plan-post burst (96 ops inside one second) at p99 ≤ 500 ms. That is the target the owner should hold the release to. 100 needs C2 + C3 before the same sentence is honest.

---

## Appendix

### A.1 State of the in-flight fix (not reviewed, recorded for the next reviewer)

`git diff` on the frozen SHA shows the working tree already adds a per-database-file admission lock (`_admit_lock`, `_conn_db_key`, `_tag_conn_key`; `pool.py` +101 lines) with a comment citing *SCALE-01* and a `_TX_RETRY_BUDGET_S = 8.0` deadline. That is the right shape for RV03-01, with two caveats I would hold it to: (a) an RLock is not FIFO, so the "fair admission" claim needs the W1 inter-arrival test, not just a latency number; (b) re-entrancy is required and is present, but the lock is keyed on `PRAGMA database_list`, which for a plain `sqlite3.Connection` falls back to `id(conn)` — pooled connections are tagged, ad-hoc ones are not, so two ad-hoc connections to one file can still race. Not verified by running it (read-only review).

### A.2 Arithmetic behind the capacity table

- Measured: 1200 ops in 8.87 s with 200 client threads ⇒ 135 tx/s closed loop ⇒ 7.4 ms of *elapsed* time per op, of which an unknown fraction is queueing.
- Single-thread service time is not in the evidence. The in-flight fix's comment asserts "0.7 s of actual work" for that run (≈0.6 ms/op ⇒ a ~1,700 tx/s gate-only ceiling). **I could not verify that number — no artifact exists.** W0 exists precisely to replace the assertion with a measurement.
- Upper bound used for budgets: with a fair gate, `T ≈ 1/s_service`. The 16/32/100 targets (250/300/400 tx/s) assume `s_service` ≤ 4/3.3/2.5 ms. If W0 shows 7 ms, the 32 target requires RV03-02 before it can pass, and 100 requires both RV03-02 and RV03-03.

### A.3 Concrete cost of the convoy at the owner's current scale

At 16 agents with cap 12 (live install), 12 concurrent turns × ~4 writes/turn spread over a 30 s turn = ~1.6 tx/s. The write path is not the problem at 16 — which is why "it works today" is true and why the same design can still fail at 32 the moment a plan is posted and everyone claims at once. The benchmark's **W1 burst** (3N writes inside 1 s) is the scenario that matters, not the average.

### A.4 Verified line references at `8eec919`

`_bus/pool.py:110-120,129-136,295-303,321-331,390-395,510-549`; `store_schema.py:114,349-364`; `_bus/claims.py:178-208,370-434`; `_bus/steps.py:209-214,233-263`; `_bus/messaging.py:152-185,188-285,316-321`; `_bus/roster.py:53-84,321-328`; `_bus/campaigns_audit.py:9-35`; `_board/projection.py:100-131,837`; `_board/watermarks.py:21,26`; `dashboard/ws_transport.py:270-303,616`; `dashboard/auth.py:39,41`; `_watchdog/sweep.py:642-709`; `_watchdog/discovery.py:181-255`; `_watchdog/retention.py:23-75`; `_hub/sidecar.py:45-48,425-490`; `_runner/state.py:130-157`; `_runner/cancel_steer.py:66-79`; `_hooks/config.py:137-184`; `plugin.yaml:56-79`; live `config.yaml:243-251`.

### A.5 Not run / limits of this review

- No benchmark was executed (read-only; the benchmark is specified, not performed). All "today" numbers are quoted from `docs/v25/findings/scale.json`, `data.json`, `api.json`, with the caveats in RV03-10.
- The 200-thread tail is not decomposed into scheduling vs SQLite; I state that rather than guess.
- Multi-process behaviour (desktop + gateway sharing one `HERMES_HOME`) was reasoned from code (per-process sweeper, per-process semaphore, 64-shard cap), not measured.
- Depth-3/4 fan-out was not exercised; on the audited install the host's `max_spawn_depth: 2` forbids it, which is itself a finding (RV03-04).
- Windows-specific WAL behaviour (antivirus/Defender scanning the `-wal` file, `FlushFileBuffers` cost) is not measured and can move `s_service` substantially between machines; the benchmark should record the AV state of the run host.
