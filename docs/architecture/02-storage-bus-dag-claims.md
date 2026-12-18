# Architecture Dossier 02 — Storage, Bus, DAG, Claims & Playbooks (`v0.29 refresh`)

> **v24 post-decomposition addendum (2026-12-11):** `bus.py` is now a 20 L facade over `_bus/*` (`pool`, `lineage`, `scopes`, `steps`, `roster`, `messaging`, `claims`, `memory_artifacts`, `campaigns_audit`, `governance`, …). Line references below are **v23 baseline** pointers; see [`00-v24-decomposition-map.md`](00-v24-decomposition-map.md).
>
> **v0.29 refresh (Wave 29.5, 2026-12-18):** module map and `file:line` pointers re-measured against the `v0.29` tree; the schema claims below were reconciled to `store_schema.py` (`SCHEMA_VERSION = 12`, `LINEAGE_SCHEMA_VERSION = 2`, `25` tables).

## 0. v0.29 Module Map & Verified `file:line` Pointers

| Module (`packages/plugin/`) | LOC | Verified pointers (`file:line`) |
|---|---:|---|
| `store_schema.py` | 1051 | `SCHEMA_VERSION = 12` :14 · `LINEAGE_SCHEMA_VERSION = 2` :20 · `ALL_TABLES` (25) :260 |
| `_bus/scopes.py` | 1499 | `scope_open()` :55 · `scope_get_or_open_root()` :124 · `scope_close()` :1194 |
| `_bus/profiles.py` | 1867 | `estimate_profile()` :1464 · `auto_team_plan()` :1598 |
| `_bus/memory_artifacts.py` | 903 | `artifact_add()` :273 (`ARTIFACT_TYPES` in `_bus/pool.py:100`) |
| `_bus/claims.py` | 1895 | claim leases / waiters |
| `_bus/steps_dag.py` | 1801 | DAG planning / step edges |
| `_bus/verification.py` | 2467 | verdicts / anti-gold-plating |
| `_bus/finops_forensics.py` | 931 | per-seat FinOps attribution |
| `_tools/scope.py` | 2719 | `_open_scope_impl()` :276 · `_scope_action_launch()` :1243 |
| `_tools/scope_lifecycle.py` | 4217 | `_scope_action_close()` :616 · `resume_paused_scope()` :3108 |

Live close-time persistence: `bus.scope_close` / `scope_cancel` are wrapped in `_hooks/lifecycle.py` (`_install_live_v295_scope_hooks`) and record a `close_hooks/<scope_id>.json` report artifact (`type=report`) beside the completion receipt.

- **Repository:** `hermes-swarm-native` (`v23-production-hardening`, `HEAD 87df413`, `plugin.yaml` `23.0.0`)
- **Primary Sources Audited:** `packages/plugin/store_schema.py` (776 LOC), `packages/plugin/legacy_v6_migrate.py` (378 LOC), `packages/plugin/bus.py` (8,687 LOC), `packages/plugin/playbooks.py` (273 LOC), plus call-site verification in `policies.py`, `runtime_state.py`, `tools.py`, `loop_driver.py`, `hooks.py`, `commands.py`, and `dashboard/plugin_api.py`.
- **Audience:** Independent frontier architecture consultation. Every table, column, index, function, constant, and edge-case noted below is directly verified against source.

---

## 1. Persistence Topology & Storage Layout

All persistent state lives under `<HERMES_HOME>/plugin-data/swarm-bus/` (resolved by `_default_db_path()` and `playbooks.default_playbooks_db_path()`: `HERMES_HOME` env → `%LOCALAPPDATA%\hermes` on Windows if present → `~/.hermes`).

```text
<HERMES_HOME>/plugin-data/swarm-bus/
├── swarm_bus.db                        # Fallback/central SQLite bus (SCHEMA_VERSION = 12)
├── session_lineage.db                  # Zero-payload global routing DB (LINEAGE_SCHEMA_VERSION = 2)
├── playbooks.db                        # Isolated opt-in Reflexion rule store (never touches MEMORY.md)
├── audit.log                           # Append-only JSONL human/Dashboard action log (dashboard/plugin_api.py)
├── blobs/<safe_root>/<sha256><ext>     # Legacy/ownerless CAS vault (also used by post_msg auto-spill)
├── cache/scratch/<safe_scope>/...      # Ownerless scratch fallback
└── sessions/<owner_key>/               # Confined per-root-owner partition (<slug_20>_<sha256_12>)
    ├── swarm.db                        # Partitioned SQLite bus (SCHEMA_VERSION = 12)
    ├── blobs/<safe_root>/<sha256><ext> # Owner-partitioned CAS vault (25 MiB cap/blob)
    └── scratch/<safe_scope>[/<lane>]/  # Confined ephemeral worker scratch directory
```

### 1.1 Partition Routing (`session_lineage.db`) & File Stores

| Store | Schema / Format | Key Responsibility & Isolation Guarantees |
|---|---|---|
| **`swarm_bus.db` / `sessions/<owner_key>/swarm.db`** | SQLite WAL (`SCHEMA_VERSION = 12`) | Stores all 25 swarm tables + `facts_fts` FTS5 virtual table (`0` views, `0` triggers). Per-root-owner partitioning (`db_path_for_owner`) isolates unrelated root sessions on disk using Windows `MAX_PATH`-safe `owner_partition_key` (`<slug[:20]>_<sha256[:12]>`). |
| **`session_lineage.db`** | SQLite WAL (`LINEAGE_SCHEMA_VERSION = 2`) | Zero-payload routing index (`session_routes`, `active_roots`, `scope_routes`) mapping `session_id`, compacted `tip_session_id`, `subagent_id`, and `scope_id` to `db_relpath` (confined via `is_relative_to(bus_root)`). `lineage_resolve()` is strictly `?mode=ro` (`PRAGMA query_only=ON`) and never creates DB files on cold queries. |
| **`playbooks.db`** | SQLite (`playbook_rules`) | Physically isolated from `swarm_bus.db` and `MEMORY.md`. Only touched when `playbooks_opt_in = True` (default `False`). |
| **CAS Blob Vault (`blobs/`)** | Content-addressed regular files | `blob_vault_dir()` confines paths to `<partition>/blobs/<_safe_blob_root>` (or `<bus_root>/blobs/<_safe_blob_root>` when `owner_session` is empty). Max `25 MiB` (`_BLOB_MAX_BYTES`), symlink-rejecting (`blob_store_file`, `blob_resolve`), magic-byte verified (`_detect_blob_mime_ext`), atomic write via `.tmp-<uuid>` + `os.replace`, addressed as `swarm-blob://<safe_root>/<sha256>`. |
| **Session Scratch (`scratch/`)** | Confined directory tree | `scratch_root_for_owner()` creates `<partition>/scratch/<safe_scope_id>[/<safe_lane_key>]` (or `<bus_root>/cache/scratch/...`) with `is_relative_to` traversal confinement. |
| **`audit.log`** | JSONL file | Written best-effort by `dashboard/plugin_api._audit()` (`AUDIT_FILENAME = "audit.log"`) on every Dashboard/human action (`say`, `wake`, `retire`, `pod` steer/pause, `campaign`, `approval`, `fork`). Complemented by SQLite `audit_chain` and optional JSONL `write_epoch_receipt()` files. |

### 1.2 Exact Table & Index Inventory

#### A. `session_lineage.db` (3 Tables, 4 Indexes, `user_version = 1`)

| Table | Primary Key / Unique | Key Columns | Indexes |
|---|---|---|---|
| `session_routes` | `session_id` PK | `tip_session_id`, `root_owner_session`, `root_swarm_id`, `scope_id`, `db_relpath`, `updated_ts` | `idx_sr_tip(tip_session_id)`, `idx_sr_owner(root_owner_session, updated_ts DESC)` |
| `active_roots` | `root_owner_session` PK | `root_swarm_id`, `db_relpath`, `state` (`'open' \| 'closed'`), `updated_ts` | `idx_ar_state(state, updated_ts DESC)` |
| `scope_routes` | `scope_id` PK | `root_owner_session`, `root_swarm_id`, `db_relpath`, `updated_ts` | `idx_scr_owner(root_owner_session, updated_ts DESC)` |

#### B. `playbooks.db` (1 Table, 1 Index)

| Table | Primary Key | Key Columns | Indexes |
|---|---|---|---|
| `playbook_rules` | `rule_id` PK (`AUTOINCREMENT`) | `domain`, `stack_tags_json`, `trigger_pattern`, `guidance`, `status` (`'quarantined' \| 'active' \| 'demoted'`), `confidence`, `success_runs`, `uses`, `regressions`, `created_ts`, `updated_ts` | `idx_pb_status_domain(status, domain)` |

#### C. `swarm_bus.db` / `swarm.db` (25 Base Tables + `facts_fts` Virtual Table, `0` Views, `0` Triggers, `user_version = 12`)

`store_schema.ALL_TABLES` groups the 25 tables into their additive eras (`V7_TABLES` + `V12_TABLES` + `V18_TABLES` + `V19_TABLES` + `V8_TABLES` plus the later additive tables):

| Era | Table | PK / Unique | Key Columns & Invariants | Indexes |
|---|---|---|---|---|
| **V7 (7)** | `scopes` | `scope_id` PK | `root_swarm_id`, `parent_scope_id`, `parent_step_id`, `scope_path`, `depth`, `owner_session`, `tier` (`'A'\|'B'\|'C'`), `vision_anchor_json`, `plan_json`, `loop_spec_json`, `max_members`, `state` (`'open'\|'closing'\|'closed'`), `created_ts`, `closed_ts`, `closed_by`, `summary`, `watchdog_state_json`, `watchdog_muted`, `domain_profile`, `budget_json`, `domain_pack`, `oracle_manifest_json`, `paused_pods_json` | `idx_scopes_root(root_swarm_id, parent_scope_id)`, `idx_scopes_owner(owner_session, created_ts)` |
| **V7** | `steps` | `step_id` PK (`AUTOINCREMENT`) | `scope_id`, `name`, `role_profile`, `kind`, `status`, `attempt` (def `1`), `max_attempts` (def `2`), `depends_on_json`, `work_packet_json`, `requires_verdict`, `evidence_cmd`, `git_base_sha`, `child_session`, `subagent_id`, `lane_key`, `started_ts`, `ended_ts`, `escalation_json`, `race_group`, `edges_json`, `subscribe_facts_json`, `author_model_family`, `orphaned`, `wave_num` (def `1`) | `idx_steps_scope(scope_id, status, step_id)`, `idx_steps_race(scope_id, race_group, status)` |
| **V7** | `roster` | `(scope_id, child_session)` PK | `subagent_id`, `role_name`, `role_profile`, `parent_session`, `model`, `provider`, `worktree_path`, `ephemeral`, `state`, `channels`, `started_ts`, `last_seen_ts`, `stopped_ts`, `goal`, `context`, `toolsets_json`, `endpoint`, `tip_session_id`, `allowed_paths_json`, `wake_count`, `last_turn_end_ts`, `last_wake_seq`, `root_parent_session_id`, `pending_wake`, `compaction_count`, `owner_pid`, `boot_epoch_id`, `orphaned` | `idx_roster_child(child_session)`, `idx_roster_tip(tip_session_id)` |
| **V7** | `messages` | `id` PK (`AUTOINCREMENT`) | `scope_id`, `sender_session`, `sender_name`, `kind`, `body`, `to_session`, `channel`, `verdict_of_step`, `verdict_of_attempt`, `steer_delivered_ts`, `ts`, `audience`, `resolved_ts`, `resolved_by`, `board_seq`, `attachments_json`, `reply_to`, `thread_id`, `urgency`, `pinned`, `wake_exempt` | `idx_messages_scope(scope_id, id)`, `idx_messages_scope_bseq(scope_id, board_seq)`, `idx_messages_thread(scope_id, thread_id, pinned, id)` |
| **V7** | `cursors` | `(scope_id, child_session, channel)` PK | `last_read` (monotonically advances via `MAX(cursors.last_read, excluded.last_read)`) | *(PK index)* |
| **V7** | `claims` | `(scope_id, item)` PK | `holder_session` (`''` when expired/swept), `lease_gen` (monotonic integer), `expires_ts`, `heartbeat_ts`, `ts` | *(PK index)* |
| **V7** | `artifacts` | `id` PK (`AUTOINCREMENT`), `UNIQUE(scope_id, producer_session, step_id, name, attempt, version)` | `scope_id`, `step_id`, `attempt`, `name`, `type`, `body`, `meta_json`, `git_tree_sha`, `producer_session`, `created_ts`, `mime_type`, `byte_size`, `sha256`, `uri`, `message_id`, `version` | `idx_artifacts_step(scope_id, step_id, attempt, id DESC)`, `idx_artifacts_sha(scope_id, sha256)` |
| **V12 (3)** | `facts` | `id` PK (`AUTOINCREMENT`) | `scope_id`, `project_key`, `namespace`, `key`, `value_json`, `kind`, `confidence`, `status` (`'active'\|'verified'\|'superseded'\|'disputed'\|'retracted'`), `author_session`, `author_name`, `evidence_ref`, `supersedes_id`, `created_ts` | `idx_facts_scope(scope_id, status, namespace, id DESC)`, `idx_facts_project(project_key, status, id DESC)` |
| **V12** | `artifact_annotations` | `id` PK (`AUTOINCREMENT`) | `scope_id`, `artifact_id`, `author_session`, `author_name`, `severity`, `anchor_json`, `body`, `resolved`, `created_ts` | `idx_art_ann_scope(scope_id, artifact_id, id ASC)` |
| **V12** | `reviews` | `id` PK (`AUTOINCREMENT`) | `scope_id`, `artifact_ref`, `author_session`, `author_name`, `rubric_json`, `reviewers_json`, `quorum_json`, `blind`, `round`, `max_rounds`, `state` (`'open'\|'changes_requested'\|'converged'\|'escalated'`), `votes_json`, `crs_json`, `created_ts`, `updated_ts` | `idx_reviews_scope(scope_id, artifact_ref, state, id DESC)` |
| **V18 (4)** | `campaigns` | `campaign_id` PK | `scope_id`, `root_swarm_id`, `owner_session`, `goal`, `mode` (`'bounded'\|'metric'\|'overnight'`), `target_metric_json`, `max_epochs`, `max_wall_seconds`, `max_cost_usd`, `base_branch`, `campaign_branch`, `state`, `invariants_json`, `signature_hash`, `current_epoch`, `total_cost_usd`, `capsule_text`, `morning_digest`, `created_ts`, `updated_ts`, `ended_ts` | `idx_campaigns_scope(scope_id, state, created_ts DESC)` |
| **V18** | `epochs` | `id` PK, `UNIQUE(campaign_id, epoch_num)` | `campaign_id`, `epoch_num`, `scope_id`, `coordinator_session`, `branch_name`, `base_sha`, `end_sha`, `state`, `outcome`, `metric_value`, `metric_delta`, `cost_usd`, `wall_seconds`, `files_changed_json`, `error_signature`, `lessons_json`, `summary`, `started_ts`, `ended_ts` | `idx_epochs_camp(campaign_id, epoch_num DESC)` |
| **V18** | `backlog_items` | `id` PK (`AUTOINCREMENT`) | `campaign_id`, `title`, `description`, `priority`, `status`, `source`, `epoch_num`, `files_hint_json`, `signature_hash`, `meta_json`, `created_ts`, `updated_ts` | `idx_backlog_camp(campaign_id, status, priority ASC, id ASC)` |
| **V18** | `events` | `seq` PK (`AUTOINCREMENT`) | `ts`, `scope_id`, `epoch_num`, `event_type`, `actor`, `payload_json` | `idx_events_scope(scope_id, seq ASC)` |
| **V18 (FTS)** | `facts_fts` | FTS5 virtual table | `fact_id UNINDEXED, scope_id UNINDEXED, namespace, key, value_text, kind` | FTS5 inverted index (shadow tables) |
| **V19 (3)** | `merge_queue` | `id` PK (`AUTOINCREMENT`) | `scope_id`, `step_id`, `lane_name`, `branch_name`, `base_sha`, `state`, `conflict_files_json`, `resolution_summary`, `created_ts`, `updated_ts` | `idx_mq_scope(scope_id, state, id ASC)` |
| **V19** | `pending_external_actions` | `id` PK (`AUTOINCREMENT`) | `scope_id`, `epoch_num`, `actor_session`, `tool_name`, `args_json`, `args_sha256`, `tier`, `reason`, `status` (`'pending'\|'approved'\|'rejected'`), `created_ts`, `resolved_ts` | `idx_pea_scope(scope_id, status, id ASC)` |
| **V19** | `audit_chain` | `seq` PK (`AUTOINCREMENT`) | `ts`, `scope_id`, `epoch_num`, `actor_session`, `role`, `event_type`, `tool_name`, `args_sha256`, `decision`, `reason`, `cost_usd`, `prev_hash`, `entry_hash` | `idx_audit_scope(scope_id, seq ASC)` |
| **V8 (2)** | `claim_history` | `id` PK (`AUTOINCREMENT`) | `scope_id`, `item`, `holder_session`, `holder_name`, `action`, `actor_session`, `lease_gen`, `ts`, `expires_ts`, `meta_json` | `idx_claim_history_scope(scope_id, id DESC)`, `idx_claim_history_item(scope_id, item, id DESC)` |
| **V8** | `worktrees` | `id` PK (`AUTOINCREMENT`) | `scope_id`, `step_id`, `lane_key`, `wt_path`, `branch_name`, `base_sha`, `status`, `created_ts`, `cleaned_ts` | `idx_worktrees_scope(scope_id, status, step_id)` |

> **Schema Note:** `store_schema.py` carries `SCHEMA_VERSION = 12` (`PRAGMA user_version = 12`); additive tables and columns from the earlier v10 (`_V10_COLUMNS`), v11 (`_V11_COLUMNS`), v12 (`ensure_v12_schema`), v18 (`ensure_v18_schema`), v19 (`ensure_v19_schema`), and v20 (`ensure_v20_schema`) eras are all idempotently created inside `_ensure_all_v8()`.

### 1.3 Lazy `legacy_v6_migrate.py` Upgrade Path

`store_schema.ensure_schema(conn)` (aliased as `migrate_v6_to_v7` and `migrate_to_v8`) runs under `BEGIN IMMEDIATE`:
1. Checks `PRAGMA user_version`, presence of any `_LEGACY_TABLES` (`counters`, `wakes`, `acked`, `threads`, `notes`, `escalations`, `slots`, `swarms`, `members`), or any `_SHARED_TABLES` (`steps`, `roster`, `messages`, `cursors`, `claims`, `artifacts`, `events`) missing `scope_id`.
2. Only when legacy markers exist does it dynamically load `legacy_v6_migrate.py` via `_load_legacy_migrate()`.
3. `migrate_legacy_v6()` drops legacy triggers (`trg_messages_trail`, `trg_events_trail`, etc.) and views (`trail`, etc.), renames pre-v7 shared tables to `_v6_<tbl>`, creates the full v8 schema via `_ensure_all_v8()`, maps `swarms` + `notes` + `threads` → `scopes` (`plan_json`, `vision_anchor_json`, `summary`), `slots` / `_v6_steps` → `steps` (`departed` → `failed`, `ready` → `pending`), `members` / `_v6_roster` → `roster`, `_v6_messages` + `acked` → `messages`, `_v6_claims` → `claims` (canonicalized via `normalize_claim_item` and conflict-resolved by latest `ts`), `_v6_artifacts` → `artifacts`, and `escalations` → `need_decision` messages + `steps.escalation_json`.
4. Runs `_backfill_board_seq()` (assigning monotonic per-`root_swarm_id` `board_seq` values), drops all `_v6_*` and `LEGACY_TABLES`, and sets `PRAGMA user_version = 8`.
5. On non-legacy DBs, `_ensure_all_v8(conn)` runs additive `ALTER TABLE ... ADD COLUMN` migrations (`_V71_COLUMNS`, `_V10_COLUMNS`, `_V11_COLUMNS`, `_V12_COLUMNS`, `_V18_COLUMNS`, `_V19_COLUMNS`, `_V20_COLUMNS`, `_V8_COLUMNS`) and, if `artifacts` lacks `, version)` in its `sqlite_master` DDL, rebuilds `artifacts` via `_v10_artifacts_new` to upgrade the `UNIQUE` constraint.

---

## 2. SQLite Concurrency, Connection Pooling & WAL Hygiene

### 2.1 Connection Pooling & Pragma Configuration

`bus.connect(path=None, *, read_only=False, pooled=True)` manages an LRU pool per OS thread (`_POOL = threading.local()`, `OrderedDict`, `_POOL_MAX_PER_THREAD = 2`):
- **Pool Bypass:** `:memory:`, `file::memory:`, `read_only=True` (`?mode=ro`), or `pooled=False` always open a fresh connection and never enter `_POOL`.
- **Pragmas (`_configure_conn`):**
  - Every connection: `row_factory = sqlite3.Row`, `PRAGMA busy_timeout=15000`, `PRAGMA foreign_keys=ON`.
  - Read-only (`read_only=True`): opens URI `?mode=ro` with `PRAGMA query_only=ON`.
  - Writable: `PRAGMA synchronous=NORMAL`, `PRAGMA journal_size_limit=33554432` (`32 MiB`).
- **One-Time Initialization & Drift Check:** On first open for a canonical `_pool_key`, `_initialize_db()` acquires `_INIT_LOCK`, sets `PRAGMA journal_mode=WAL` (retried up to `_INIT_ATTEMPTS = 6` on `locked`/`busy`), calls `migrate_v6_to_v7(conn)`, and caches the key in `_INITIALIZED`. Subsequent connections for an already-initialized key perform a fast `sqlite_master` + `PRAGMA user_version` + `_cols()` completeness probe and re-trigger `_initialize_db()` if a DB was externally replaced or downgraded.
- **Idle WAL Snapshot Hygiene (`_release_idle_snapshot`):** Every time a pooled connection is retrieved from `_POOL`, `_release_idle_snapshot(cached)` checks whether `_TX_DEPTH[(id(conn), tid)] == 0` and `cached.in_transaction` is `True`. If an earlier read left an implicit SQLite `DEFERRED` transaction open, it calls `cached.commit()` immediately so a parked worker thread never pins a stale WAL snapshot and blocks checkpoint truncation.

### 2.2 Write Serialization (`_run_immediate` & Jittered Backoff)

SQLite WAL permits concurrent readers, but upgrading a `DEFERRED` read transaction to a write lock returns immediate `SQLITE_BUSY` without honoring `busy_timeout` (especially prevalent on Windows). `bus.py` eliminates this via `_run_immediate(conn, fn, attempts=16)`:

```text
Thread enters _run_immediate(conn, fn)
  ├─ Acquire per-connection threading.RLock (_TX_CONN_LOCKS[id(conn)], capped at 512 entries)
  ├─ Increment reentrancy depth _TX_DEPTH[(id(conn), tid)]
  ├─ If depth == 0 (outermost):
  │    Loop try_i in 0..15:
  │      1. _schema._begin_immediate(conn, attempts=16) -> executes "BEGIN IMMEDIATE"
  │         On OperationalError("locked"|"busy"): sleep min(0.5, 0.01 * 2^min(i,6)) * Uniform(0.75, 1.25)
  │      2. Execute fn(); conn.commit()
  │      3. On OperationalError("locked"|"busy") during fn/commit: rollback(), jittered backoff, retry
  └─ If depth > 0 (nested call):
       SAVEPOINT _hsw_sp_<depth> -> fn() -> RELEASE SAVEPOINT (or ROLLBACK TO SAVEPOINT on error)
```

### 2.3 Read-Only (`?mode=ro`) vs Write Lock Patterns

- **Zero-Write Cold Paths:** `lineage_resolve()`, `lineage_active_roots()`, `has_open_scopes()`, and `dashboard/plugin_api.py` read routes open with `?mode=ro` (`uri=True`) + `PRAGMA query_only=ON`. `has_open_scopes()` checks `os.path.isfile(target)` first and uses `timeout=2.0` so cold sessions pay zero DB creation or WAL-lock cost.
- **Lineage Serialization:** `lineage_register`, `lineage_mark_state`, and `lineage_update_root_state` serialize both in-process via `_LINEAGE_LOCK` (`threading.Lock`) and cross-process via `_schema._begin_immediate` on `session_lineage.db`, then close the short-lived connection immediately in `finally:`.
- **Playbooks Connection:** `playbooks._connect_pb()` opens unpooled connections with `timeout=10.0`, `PRAGMA busy_timeout=5000`, default journal mode (no explicit `WAL`), and closes per operation.
- **WAL Checkpoint Hygiene:** `close_and_checkpoint()` closes pooled connections and opens a short-lived connection (`busy_timeout=2000`) to run `PRAGMA wal_checkpoint(TRUNCATE)`. `scope_close()` and `scope_cancel()` also issue `PRAGMA wal_checkpoint(TRUNCATE)` right after their outer commit when `!conn.in_transaction`.

### 2.4 Process & Boot Epoch Liveness (`boot_epoch_id` / `owner_pid`)

- `BOOT_EPOCH_ID` is generated once at module import (`uuid.uuid4().hex[:16]`).
- `owner_pid()` returns `os.getpid()`. Every `roster_try_reserve_spawn`, `roster_promote_spawn`, `roster_upsert`, `roster_try_wake`, `roster_touch`, and `step_reassign_warm` stamps both `owner_pid` and `boot_epoch_id`.
- `_pid_is_alive(pid)` checks OS liveness cross-platform:
  - **Windows (`os.name == "nt"`):** `kernel32.OpenProcess(0x1000 /* PROCESS_QUERY_LIMITED_INFORMATION */, False, pid)` (treating `ERROR_ACCESS_DENIED == 5` as alive) + `GetExitCodeProcess == 259` (`STILL_ACTIVE`).
  - **POSIX:** `os.kill(pid, 0)` (`ProcessLookupError` → dead; `PermissionError` → alive).

---

## 3. Core Domain State Machines

### 3.1 Scopes (`scopes`)

- **Tier Hierarchy & Tree:**
  - **Tier A (`depth=0`):** Direct `Primary` + `2–3` persistent teammates; no Coordinator ceremony.
  - **Tier B (`depth=0..1`):** `Primary` → `@coordinator` + `3–5` domain teammates.
  - **Tier C (`depth=0..2`+):** Fractal `Primary` → `@coordinator` → Domain Leads (child scopes via `parent_scope_id` + `parent_step_id`, `scope_path = "<parent>/<sid>"`) → leaf teammates.
- **Ancestor Cycle Detection Under `DEPTH_LIMIT = 0`:** In `scope_open()`, when `parent_scope_id` is supplied, the parent chain is walked upward (`visited = {sid}`) *unconditionally* before checking `DEPTH_LIMIT`:
  ```python
  if DEPTH_LIMIT > 0 and depth >= DEPTH_LIMIT:
      raise ValueError(...)
  ```
  Thus setting `max_spawn_depth = 0` (`DEPTH_LIMIT = 0`, unlimited nesting) never disables DAG cycle protection.
- **`0 = unlimited` Limits (`set_limits` / `set_member_cap`):**
  - `bus.py` initializes fallback globals `DEPTH_LIMIT=6, CHILDREN_MAX=24, WORKERS_MAX=24, TREE_CAP=0, SWARM_MAX_MEMBERS=16`.
  - At runtime, `runtime_state.apply_runtime_config()` applies `policies.CONFIG_DEFAULTS` (`max_concurrent_children=16, max_spawn_depth=0, tree_cap=0, swarm_max_members=0`) via `set_limits(..., source=...)`.
  - In `set_limits()`, values `<= 0` for `children_max`, `workers_max`, `spawn_depth`, `tree_cap`, and `member_cap` map to `0` (`unlimited`). Note in `_budget_snapshot()`: if `_TREE_CAP_CONFIGURED` is `False` and `SWARM_MAX_MEMBERS > 0`, Tier C scopes automatically bump `default_cap = max(SWARM_MAX_MEMBERS, 32)` when `SWARM_MAX_MEMBERS >= 8`.
- **Suspend / Resume (`hive_scope(action='suspend'|'resume')`, `/swarm suspend|resume`):**
  - Implemented across `tools.py`, `commands.py`, and `runtime_state.py` (`set_scope_suspended`, `is_scope_suspended`).
  - Mutates `scopes.loop_spec_json` (`suspended: bool`, `primary_unlocked: bool`, `suspended_ts`/`resumed_ts`, `suspend_reason`/`resume_reason`), toggles `scope_set_watchdog_muted()`, and sets in-RAM `_SUSPENDED_SCOPES[scope_id]`. `scopes.state` remains `'open'` (though `is_scope_suspended` defensively recognizes `state == 'suspended'` too).
- **Two-Phase Close, Cancel Cascade & `scope_active_unsubmitted_with_work`:**
  1. **Pre-close Invariant (`tools.py:5517–5551`):** When `force=False`, `hive_scope(close)` calls `scope_active_unsubmitted_with_work(conn, scope_id)`, which flags any non-coordinator/non-manager `active` step that has produced non-`evidence`/non-`scope_digest` artifacts (`active_unsubmitted_work`), preventing silent loss of unsubmitted work. Root scopes with writer steps also require `scope_verification_summary()` to show `has_judge_pass` or `has_converged_review`.
  2. **Phase 1 (`scope_mark_closing`):** Evaluates bottom-up descendants (`_scope_descendants_bottom_up`) and `gate_eval` on all non-skipped steps. Atomically CAS-flips `scopes.state` `'open' → 'closing'` on the scope and open descendants, and records an in-memory `_ACTIVE_CLOSING_MARKS` lease (`15.0s` TTL) to reject concurrent close races while allowing stale crashes to recover. On abort, `scope_reopen_from_closing()` rolls `'closing' → 'open'`.
  3. **Phase 2 (`scope_close` / `scope_cancel`):**
     - `scope_close(force=True)` recursively closes open child scopes, flips non-done steps to `'skipped'`, marks `verified=False` / `closed_by='forced'` if root QA was bypassed, compiles `ScopeDigest` (`<= 8,000` chars) and writes `scope_digest:<scope_id>` artifact to `parent_scope_id`, resolves non-human escalations (or all on `force`), transitions live roster rows to `'dormant'` (`'retired'` if `closed_by == 'cancelled'`), deletes + logs all `claims`, mutes `watchdog_muted=1`, sets `state='closed'`, updates `session_lineage.db` if no open root scopes remain, and runs `wal_checkpoint(TRUNCATE)`.
     - `scope_cancel()` performs the same cascade across the entire descendant tree in one `_run_immediate` transaction, tagging `work_packet_json.cancelled = True`, resolving *all* `need_decision` rows, and setting `roster.state = 'retired'`.
     - `scope_reopen()` can revive a non-cancelled closed scope (`closed_by.lower() != 'cancelled'`), restoring `state='open'`, reactivating the latest coordinator/lead to `'waiting'`, and re-opening its step.

### 3.2 Steps DAG (`steps`)

```text
                    plan_steps / step_create / step_split
                                     │
                                     ▼
                                 [pending] ◀── step_retry_or_freeze (attempt < max_attempts)
                                     │       ◀── requeue (orphaned active / failed / blocked / waiting)
         step_claim_cas /            │
         step_claim_ready            ▼
                                 [active]  ──(2-fail freeze / needs_info / requires_verdict)──▶ [waiting]
                                   │   │                                                            │
      hive_submit(done & gate ok) ─┘   └─(crash / fail / FAIL verdict)──▶ [failed]                  │
                 │                     └─(hive_submit outcome='blocked')─▶ [blocked] ◀──────────────┘
                 ▼                                                           │   (escalation_resolve /
              [done]                                                         └──▶ reactivate -> active)
                                 Any non-done ──(step_skip / step_cancel / step_split / force close)──▶ [skipped]
```

- **Status Vocabulary Caveat:** `bus.STEP_STATES = ("pending", "active", "waiting", "done", "failed", "blocked", "skipped")`. Notably, `bus.step_cancel()` writes `status='skipped'` with `work_packet_json.cancelled=True`, whereas `tools.py` contains a fallback path (`_driver._mark_step_terminal(..., "cancelled")` when `step_cancel` is absent) and `board_state.py` recognizes `'cancelled'` as terminal.
- **DAG Predicates (`_eval_dep_expr`):** `depends_on_json` supports nested boolean combinators: `int` / `list[int]` (all `done` or `skipped`), `{"all": [...]}`, `{"any": [...]}`, `{"quorum": {"k": N, "of": [...]}}`, and `{"on_fail": [...]}` (triggers when referenced step is `failed` or `blocked`).
- **`plan_steps` vs `step_split`:**
  - Both insert batches atomically via `_insert_subtasks_dag_tx()`, resolving `depends_on_indices` (validated strictly `< idx` to forbid forward/self cycles) alongside external `depends_on` IDs.
  - `step_split` additionally enforces the **coordinator step guard** (`_policies.is_coordinator_role(pstep_role)` → refused, must use `plan_steps`), computes the transitive `downstream_closure` of `parent_step_id` so split children cannot depend on the parent or its descendants, rewires open downstream steps' `depends_on_json` via `_rewire_dep_expr(cur_expr, pid, created_ids)`, marks the parent step `skipped` with `split_into`, releases `step:<pid>` claims, and parks the member via `_sync_member_roster_after_step_stop_tx`.
- **Step Mutation Controls (`cancel`, `reparent`, `skip`, `requeue`):**
  - `step_skip` & `step_cancel`: Refuse coordinator/lead steps unless `force=True`, set `status='skipped'`, resolve non-human (or all on cancel) escalations, release `step:<id>` claims, and park idle members.
  - `step_reparent`: Computes downstream closure of `step_id` and rejects any `depends_on` intersecting `closure`, preventing DAG cycles.
  - `requeue` (`tools.py:8771`): Permits requeuing non-active steps *or* `active` steps whose `orphaned=1` or whose roster owner has a prior `boot_epoch_id` / dead `owner_pid`. Sets `status='pending'`, clears `child_session`/`subagent_id`/`started_ts`/`ended_ts`/`escalation_json`, resets `orphaned=0`, and bumps `max_attempts = max(cur_max, cur_att + 1)`.
- **`wave_num` vs `attempt` vs `max_attempts`:**
  - `attempt` (`1..max_attempts`, role default via `RoleProfile.max_attempts`, typically `2`) counts retry iterations of the *same* step after failure (`step_retry_or_freeze` increments `attempt` and clears `child_session` until `attempt >= max_attempts`, then performs **2-Fail Freeze** to `waiting` + `need_decision` escalation).
  - `wave_num` (`>= 1`) counts sequential follow-up tasks assigned to the *same* warm teammate via `step_reassign_warm()` (`wave_num = prev_wave + 1`, resetting `attempt = 1` on a brand-new `steps` row).
- **`blocked` Zero-Attempt-Cost Rule:**
  - In `loop_driver.py:4654–4656`, waking/rebinding a step updates `attempt = CASE WHEN status = 'failed' THEN MIN(attempt + 1, COALESCE(max_attempts, attempt + 1)) ELSE attempt END`.
  - In `bus.step_submit()`, `attempt_override` is explicitly ignored when `norm == 'blocked'` or `is_needs_info`.
  - In `bus.step_retry_or_freeze()`, steps in `('blocked', 'waiting')` return `action='hold'` without incrementing `attempt`. Thus `blocked`/`waiting` never consume retry budget.
- **Zero-Token `evaluate_step_edges`:**
  - Evaluates `steps.edges_json` deterministically inside `_run_immediate` with zero LLM tokens.
  - `_eval_edge_condition()` matches `*`/`always`/`true`, literal outcomes (`pass`, `fail`, `done`, `failed`, `blocked`, `needs_info`), `verdict|outcome ==|!= <val>`, and numeric `metric <|<=|>|>=|==|!= <num>`.
  - Persists per-edge loop counters in `work_packet_json["edge_loops"][str(idx)]`; once `used >= max_loops` (default `3`), returns `action="escalate_coordinator"` (`reason="max_loops_exhausted"`), otherwise returns `warm_reassign | trigger_step | escalate_coordinator` with `target` and `brief`.

### 3.3 Roster (`roster`)

```text
  roster_try_reserve_spawn ──▶ [spawning] ──(boot orphan / unborn)──▶ [retired]
                                   │
                    roster_promote_spawn (binds child_session & Turn-1 metadata)
                                   ▼
   ┌──────────────────────────▶ [active] ◀──────────────────────────┐
   │                               │                                │
   │ roster_try_wake               ├──(roster_park on stop)──▶ [waiting / idle / sleeping]
   │ (wake_count++, CAS)           ├──(crash / 429)──────────▶ [error]
   │                               └──(scope_close !cancel)──▶ [dormant] ──(roster_reactivate_dormant)──┘
   │                                                                │
   └───────────(roster_retire / scope_cancel / scope_close cancel)──▶ [retired] (terminal)
```

- **Persistent Identity & Compaction Aliasing:**
  - Primary key is `(scope_id, child_session)`. Turn-1 immutable prompt-cache fields (`goal`, `context`, `toolsets_json`, `model`, `provider`, `endpoint`, `root_parent_session_id`) are written once by `roster_promote_spawn` / `roster_upsert` (`CASE WHEN goal='' ...` preserves originals).
  - When Hermes compacts a child conversation, `roster_update_tip()` updates `tip_session_id`, increments `compaction_count`, and syncs `session_lineage.db`. Every identity-sensitive bus lookup (`member_row`, `scope_of_session`, `is_session_authorized_for_scope`, `unread_mentions_for`, `claim_release*`, `step_reactivate_blocked_for_member`) resolves `child_session = ? OR (tip_session_id != '' AND tip_session_id = ?)`.
- **Orphan Recovery (`reconcile_stale_active_on_boot`):**
  - Scans `roster` rows in `('spawning', 'active', 'waiting')` excluding `active_sessions`.
  - Considers a row stale if `boot_epoch_id` belongs to a prior epoch (`row_epoch != BOOT_EPOCH_ID`), `owner_pid` is another dead PID (`not _pid_is_alive(pid)`), or `last_seen_ts < boot_ts` when epoch is empty.
  - **Unborn `spawning`:** Retires roster row (`state='retired', orphaned=1`), releases claims (`actor='boot_reconcile'`), and resets any `active` step back to `pending` with `orphaned=1, child_session=NULL, subagent_id=NULL`.
  - **Stale `active` / `waiting` with open step:** Parks roster row to `waiting` with `orphaned=1`, sets `pending_wake=1` (when dead-PID / prior-epoch / `pid==0` and step is `active`), releases claims, and marks active steps `orphaned=1` **without** modifying `attempt` or `max_attempts`.

---

## 4. Communication, Claims, Artifacts, Verdicts & Playbooks

### 4.1 Messages & Cursors (`messages`, `cursors`)

- **3-Tier Audience & Routing:** `AUDIENCES = frozenset({"", "coordinator", "lead", "primary", "human"})`. Escalations (`escalation_open`, `escalation_resolve_msg`) enforce that **only** `root_owner` (or root scope caller) may target `audience='human'`; non-root coordinators/workers are routed to `'coordinator'` or `'primary'`.
- **Kinds & Threading:** `MESSAGE_KINDS = ("info", "need_decision", "verdict", "steer")`. Each message receives a monotonic `board_seq` per `root_swarm_id` (`MsgRef(msg_id, board_seq)`), `urgency` (`low|normal|high|urgent|blocking`), `reply_to` / `thread_id`, `pinned`, `wake_exempt`, and `attachments_json`. `steer` messages bypass `cursors` and remain unread until `steer_delivered_ts` is stamped (`mark_steer_delivered` / `roster_advance_wake_seq` / `inbox_bounded`).
- **Auto-Spill to CAS:** In `post_msg()`, bodies exceeding `MAX_BODY = 64_000` chars are written via `blob_store_bytes(..., name="message_full.md")` to CAS (`root_id`), truncated to `MAX_BODY - 180` with a CAS SHA footer, and attached to `attachments_json` + indexed as an `artifacts` row (`step_id=0`). *(Note: `post_msg` omits `owner_session` when calling `blob_store_bytes`, so spilled message blobs land under `<bus_root>/blobs/<root_id>/` rather than `<partition>/blobs/`.)*
- **`inbox_bounded` Paging & Budgets:**
  - Supports cursor mode (`since_seq is None`, reading `_UNREAD_FILTER` via `cursors.last_read` on `channel` or `'*'`) and replay/window mode (`since_seq` + `before_seq` on `COALESCE(NULLIF(board_seq, 0), id)`).
  - Filters by `kinds`, `from_member` (expanded across `child_session`, `tip_session_id`, `role_name`), `thread_id`, `pinned_only`, `min_urgency`, and `channel` (`''` or `'*'` = all).
  - Enforces `limit` (`40`, max `200`), `preview_chars` (`1,200`), `max_chars` character budget, and `compact=True` (omits `body`, retains `preview` + `pointer: {seq, id, artifact_id, cas}` + `truncated_ids`). Advances `cursors.last_read` and `steer_delivered_ts` atomically when `advance=True`.

### 4.2 Shared Memory (`facts` + `facts_fts` FTS5; Migrated from v6 `notes`)

*(Legacy v6 `notes` rows are folded into `scopes.plan_json['notes']` during migration; v12+ shared memory uses `facts` + `facts_fts`, exposed via `hive_memory`.)*

- **Scoping & Lifecycle:** Facts are scoped to `scope_id` (`fact_put`, `fact_query`, `fact_verify`, `fact_retract`) with `namespace` (default `'workspace'`), `kind` in `FACT_KINDS` (`env|port|schema|contract|cmd|decision|artifact|convention`), and finite `confidence` in `[0.0, 1.0]`. `fact_query` supports optional `include_project_key`, which joins `scopes` to allow cross-scope sharing *strictly* within the same `root_swarm_id` or `root_owner`, preferring scope-local then newest entries per `(namespace, key)`. There is **no** wall-clock TTL column; staleness is managed via automatic same-key supersession (`status='superseded'` + FTS deletion in `fact_put`), `fact_verify` (`verified`/`disputed`/`retracted`), and `fact_retract`.
- **FTS5 Search (`fact_search`) & Subscriptions:**
  - `facts_fts` (`fact_id UNINDEXED, scope_id UNINDEXED, namespace, key, value_text, kind`) is kept in sync by `fact_put` and lazily backfilled per `scope_id` by `_backfill_facts_fts()`.
  - `fact_search()` tokenizes `[A-Za-z0-9_.-]+` terms (up to 12) into prefix `OR` queries (`"term"*`), ranks by `bm25(facts_fts) ASC, confidence DESC, id DESC`, falls back to `LIKE` if FTS5 is unavailable or yields 0 rows, and packs results within `max_tokens` (default `1500`).
  - `matching_fact_subscribers()` matches `steps.subscribe_facts_json` (`*`, exact key, or trailing-`*` prefix) for reactive wakes when `hive_memory(action='put')` runs.

### 4.3 Claims & D2 History (`claims`, `claim_history`)

- **Path Normalization (`normalize_claim_item` & `claim_normalize_path`):**
  - `normalize_claim_item` calls `_strip_claim_trailing_wildcards()` (turning `dir`, `dir/`, `dir/*`, `dir/**` into identical `dir` keys, while preserving `/` and `C:/` roots and collapsing `.`, `./*`, `*`, `**` to `.`) followed by `os.path.normcase(os.path.normpath(...))`.
  - `claim_normalize_path(path, project_root="")` additionally relativizes absolute paths inside `project_root` via `os.path.realpath`, lowercases Windows drive letters (`os.name == "nt"`), normalizes POSIX/UNC paths, and strips trailing `/*` or `/**`.
- **Glob-to-Glob Overlap (`_paths_overlap`):**
  - Non-glob paths use direct prefix containment (`na == nb`, `na.startswith(nb + '/')`, `nb.startswith(na + '/')`).
  - When either side contains `*`, `?`, or `[`: concrete non-glob directory paths (lacking a file extension per `_looks_like_concrete_file`) are promoted to `[*segs, "**"]` so a directory claim protects its entire subtree; `_claim_glob_segments_overlap()` + `_single_seg_globs_overlap()` then run 2D memoized DP across segment and character wildcards.
  - `claim_conflicts_prefix()` performs zero-write conflict detection and exempts read-only steps sharing a `race_group` (`_session_race_ro_map`).
- **Lease Generations, Transfer & D2 History:**
  - TTLs clamp to `[1, MAX_CLAIM_TTL=14_400]` (default `1,800s`). `_sweep_expired_claims()` blanks `holder_session=''`, increments `lease_gen`, and appends `action='expire'` (`actor_session='ttl_sweep'`) to `claim_history`.
  - `claim_transfer()` supports both whole-holder transfer (`UPDATE claims SET holder_session=?, lease_gen=lease_gen+1`) and item-scoped multi-sender transfer (`items=[...]`, `from_sessions=[...]`, `to_session=...`), including **subtree carving**: if a sender holds a covering parent/glob lease, `claim_transfer` inserts a new child lease for `to_canon` and logs `meta={"carved_from": ...}`.
  - `claim_history_list()` queries `claim_history` newest-first across `acquire`, `renew`, `release`, `expire`, and `transfer`.

### 4.4 Artifacts, Verdicts, Approvals, Reviews, Worktrees, Events & Playbooks

- **Artifacts & Deduplication (`artifacts`, `artifact_annotations`):**
  - `artifact_add()` enforces `ARTIFACT_TYPES` (16 types) and `MAX_ARTIFACT_BODY = 512_000`. It performs smart SHA/stem deduplication (merging metadata and preserving extension-bearing names) and evidence command deduplication (`_evidence_cmd_key`, clearing `stale`/`invalidated_*` flags on fresh `valid=True` runs), otherwise bumps `version` under `UNIQUE(scope_id, producer_session, step_id, name, attempt, version)`.
  - `evidence_record()` and `evidence_invalidate()` bind test runs to `git_tree_sha` (computed with a `2.0s`-TTL `.git/index`-mtime cache in `compute_git_tree_sha()`). `gate_eval()` requires `attempt >= step.attempt`, `returncode == 0`, `valid != False`, `_cmd_satisfies(evidence_cmd, cmd)`, and exact `git_tree_sha` match when a `delta` artifact exists.
- **Verdicts & Anti-Self-Judge Guards (Stored in `artifacts` + `messages` — no separate `verdicts` table):**
  - `verdict_record()` records `artifacts(type='verdict')` + `messages(kind='verdict')` and transitions `active/waiting → done` (`PASS`) or `done/waiting → failed` (`FAIL`).
  - **Anti-Self-Judge Guards:** Rejects `scope.owner_session`, rejects `step.child_session` (unless `standalone=True` and step role has `can_judge`), rejects non-`can_judge` roles, and rejects any judge that produced a write `delta` artifact (excluding `report:*` or judge-role steps). `scope_verification_summary()` re-verifies writer vs judge independence across all `tip_session_id` aliases.
- **Blind Peer Reviews (`reviews`):**
  - `review_open`, `review_critique`, `review_vote`, `review_resolve`, `review_status`/`review_list` enforce `author != reviewer`, listed-reviewer membership, sealed-bid visibility while `blind=1` and `state='open'` (`_scrub_sealed_reviewer_text` strips `@handles` and `session_id`s from CRs), and quorum convergence (`open → converged | changes_requested | escalated`).
- **Approvals, Worktrees, Events & SHA-256 Audit Chain:**
  - `pending_external_actions` (`pending_action_enqueue`, `pending_action_list`, `pending_action_resolve`) queues Tier-3 overnight actions and automatically logs resolutions to `audit_chain`.
  - `worktrees` (`worktree_register`, `worktree_mark_cleaned`, `worktree_list`) + `merge_queue` (`merge_queue_enqueue`, `merge_queue_list`, `merge_queue_update`) track per-lane worktree lifecycles and conflict queues.
  - `events` (`event_append`, `events_since`) provides an immutable monotonic (`seq`) event stream alongside in-memory `EVENT_HUB` pub/sub.
  - `audit_chain` (`audit_append`, `audit_verify`) chains every entry with `SHA-256(prev_hash|ts|scope_id|epoch_num|actor_session|role|event_type|tool_name|args_sha256|decision|reason|cost_usd)` starting from `"0"*64`, flags `denial_spike` / `possible_prompt_injection` when `>= 5` denials for one actor occur within `60s`, and cross-verifies optional external JSONL receipt files (`write_epoch_receipt`).
- **Campaigns, Epochs, Budgets & Time-Travel (`campaigns`, `epochs`, `backlog_items`):**
  - `check_epoch_breakers()` evaluates 4 circuit breakers (`oscillation`, `diminishing_returns` `< epsilon`, `consecutive_failures` `>= 2`, and `cost_cap`/`epoch_cap`/`wall_cap`). `build_epoch_capsule()` compiles a `<= 6 KiB` handoff capsule. `record_usage_and_check_budget()` tracks 6 usage counters (`cost_usd`, `uncached_tokens`, `wall_seconds`, `files_changed`, `loc_churn`, `tool_errors`) on `scopes.budget_json` returning `ok | warn_80 | freeze_100`.
  - `replay_state_at_seq()` + `fork_scope_from_seq()` reconstruct historical `events`, `messages`, `steps`, `facts`, and `git_tree_sha` to fork counterfactual scopes; `score_warm_affinity()` implements Contract-Net scoring (`+40` role match, `+15` parked, `-50` active, `+10..30` done steps, `+20/path` overlap).
- **Opt-In Reflexion Playbooks (`playbooks.py`):**
  - **Sanitization (`sanitize_playbook_guidance`):** Whitespace-normalizes, caps at 400 chars, and regex-rejects `url` (`https?://`), `credential` (`sk-`/`ghp_`/tokens/Bearer), `shell_override` (`rm -rf`, `curl|sh`, `mkfs.`, `dd if=`), and `prompt_injection` (`ignore previous`, `system prompt`, `disable guard`, `bypass check/auth/security`). Returns `(bool, str)`.
  - **Lifecycle:** `record_candidate_rule` inserts `'quarantined'` rules (deduplicating on `(domain, trigger_pattern, guidance)` by bumping `success_runs`); `promote_eligible_rules` activates rules once `success_runs >= 2` (or `approve=True`); `select_active_rules` injects at most `3` rules within `120` tokens (scored by `stack_tags` overlap + domain match, skipped for blinded reviewers in `loop_driver.py:2401`); `record_rule_outcome` auto-demotes to `'demoted'` when `regressions >= 2`.

---

## 5. Architectural Tensions, Bottlenecks & Consultation Questions

### 5.1 Decomposition of `bus.py` (8,687 Lines / 432.7 KB)

`bus.py` currently concentrates ~150+ public/private functions across 11 distinct responsibilities (pooling/locks, lineage routing, CAS filesystem vault, git tree hashing, scope tree + close cascades, step DAG + edges, roster + boot reconcile, messages/inbox, claims/globs, facts/FTS5 + reviews/artifacts/verdicts, campaigns/budgets/audit/replay/Contract-Net). This creates circular-import workarounds (`_load_sibling`), slow test isolation, and high merge-conflict surface.

**Recommended Repository Split (behind a thin `bus.py` re-export facade for backward compatibility):**
1. `storage/pool.py` — `_POOL`, `_run_immediate`, `_release_idle_snapshot`, `close_and_checkpoint`, `BOOT_EPOCH_ID`, `_pid_is_alive`.
2. `storage/lineage.py` — `session_lineage.db` lifecycle, `owner_partition_key`, `db_path_for_session`.
3. `storage/blob_vault.py` — CAS `blobs/`, `scratch_root_for_owner`, magic-byte detection, `swarm-blob://` resolution.
4. `repos/scopes.py` — `scopes`, two-phase close, `_ACTIVE_CLOSING_MARKS`, `scope_rollup_to_parent`, `pod_*`, `record_usage_and_check_budget`.
5. `repos/steps.py` — `steps`, DAG predicates, `plan_steps`, `step_split`, `step_reparent`, `evaluate_step_edges`, `step_retry_or_freeze`.
6. `repos/roster.py` — `roster`, `tip_session_id` aliasing, `grant_member_paths`, `reconcile_stale_active_on_boot`, `score_warm_affinity`.
7. `repos/messaging.py` — `messages`, `cursors`, `board_seq`, `inbox_bounded`, escalations (`_resolve_non_human_escalations_tx`).
8. `repos/claims.py` — `claims`, `claim_history`, `claim_normalize_path`, `_paths_overlap`, `claim_transfer`.
9. `repos/memory.py` — `facts`, `facts_fts`, `fact_search`, `matching_fact_subscribers`.
10. `repos/verification.py` — `artifacts`, `artifact_annotations`, `evidence_*`, `verdict_record`, `gate_eval`, `reviews`.
11. `repos/campaigns_audit.py` — `campaigns`, `epochs`, `backlog_items`, `events`, `merge_queue`, `pending_external_actions`, `audit_chain`, `replay_state_at_seq`, `fork_scope_from_seq`.

### 5.2 Single-DB SQLite Write Serialization at >50 Concurrent Workers

Per-root-owner partitioning (`sessions/<owner_key>/swarm.db`) isolates *different* swarms, **but inside a single 50+ worker Tier C swarm or overnight campaign**, all workers, the coordinator, watchdog, and Dashboard hit one `swarm.db` (and all sessions share one `session_lineage.db`):
- **Global Single-Writer Bottleneck:** Every `_run_immediate` acquires `BEGIN IMMEDIATE`, serializing all writes across all 25 tables in that swarm DB. With `busy_timeout=15000` and 16 jittered backoff retries, sustained concurrent `roster_touch` heartbeats, `evidence_record`, `post_msg`, `audit_append`, and `claim_upsert` bursts risk thundering-herd retries and tail-latency spikes.
- **Hot Write Transactions Doing O(N) Python Work:**
  - `post_msg()` runs `SELECT COALESCE(MAX(m.board_seq), 0) ... FROM messages m LEFT JOIN scopes s ...` (full scope-tree scan when `board_seq` is unindexed across `root_swarm_id`) *plus* optional synchronous CAS file writes (`blob_store_bytes`) *plus* N `artifact_add` calls **inside** `_run_immediate`.
  - `claim_upsert()` and `claim_transfer()` fetch all active claims in `scope_id` and run O(N²) `_paths_overlap` DP in Python while holding the `BEGIN IMMEDIATE` write lock.
  - `step_claim_cas()` / `step_claim_ready()` fetch *all* steps in `scope_id` and evaluate `_deps_satisfied()` under the write lock.
  - `audit_append()` queries `SELECT entry_hash FROM audit_chain ORDER BY seq DESC LIMIT 1` inside `BEGIN IMMEDIATE`, forcing strict global serialization across every audited tool call in the swarm.
- **Global `session_lineage.db` Lock:** `_LINEAGE_LOCK` (`threading.Lock`) + `conn.close()` per call serializes every spawn, tip-update, and scope open across *all* concurrent swarms in the gateway process.

### 5.3 CAS Blob, WAL, Retention & Bug Findings in the Current Implementation

1. **Missing `retention_pass` Implementation (`hooks.py:1314` vs `bus.py:1061`):**
   - `plugin.yaml` (`retention_days: 14`) and `runtime_state.py` call `bus.set_retention_days(eff_retention)`, storing `_RETENTION_DAYS`.
   - `hooks.py:1314` calls `getattr(bus_m, "retention_pass", None)(conn)` on every `subagent_start`, **but `retention_pass` does not exist in `bus.py`**. Currently, only `post_msg()` prunes `messages` beyond `RETAIN_MESSAGES = 5000` on closed scopes; `blobs/`, `sessions/<owner_key>/`, `events`, `audit_chain`, `claim_history`, and closed `scopes` are never auto-pruned.
2. **CAS Auto-Spill Partition Escape (`bus.py:3713`):**
   - `post_msg()` calls `blob_store_bytes(..., root_id, ..., db_path=_conn_db_path(conn))` **without** passing `owner_session`. Because `blob_vault_dir()` only routes into `sessions/<owner_key>/blobs/` when `owner_session` is non-empty (and falls back to `db_dir/blobs/` = `sessions/<owner_key>/blobs/` when `db_path` is already `swarm.db`, *or* `<bus_root>/blobs/` for central DB), mixed-owner or central-DB message spills diverge from owner-scoped artifact blobs, complicating partition deletion.
3. **`sanitize_playbook_guidance` Tuple Stringification Bug (`tools.py:5680`, `loop_driver.py:2415`):**
   - `playbooks.sanitize_playbook_guidance(text)` returns `tuple[bool, str]` (`(True, cleaned)` or `(False, reason)`).
   - Both `tools.py:5680` (`clean_g = str(san_fn(raw_g) or "").strip()`) and `loop_driver.py:2415` (`g_txt = str(san_fn(g_txt) or "").strip()`) coerce that tuple via `str(...)`, resulting in literal `"(True, 'Lane ...')"` strings being passed to `record_candidate_rule` and injected into worker prompts.
4. **WAL Checkpoint Cadence:** `PRAGMA wal_checkpoint(TRUNCATE)` only runs on `close_and_checkpoint`, `scope_close`, and `scope_cancel`. During multi-hour overnight `campaigns`, continuous appends without periodic `PASSIVE` checkpoints (or `wal_autocheckpoint` tuning) can grow `-wal` toward `JOURNAL_SIZE_LIMIT = 32 MiB` or beyond if a reader holds a snapshot.
5. **Step Cancel Status Skew:** `bus.step_cancel()` persists `status='skipped'` (+ `work_packet_json.cancelled=True`), while `tools.py:8723` fallback persists `status='cancelled'`, and `bus.STEP_STATES` omits `'cancelled'`.

### 5.4 Explicit Questions for the Architecture Consultant

1. **Write-Path Contention at 50–150 Concurrent Workers:** Should we move high-frequency, append-only or heartbeat writes (`roster_touch` heartbeats, `audit_chain`, `events`, `evidence_record`) onto a dedicated async/batch writer actor or separate per-concern WAL DBs (e.g., splitting `audit_chain`/`events` out of `swarm.db`), or is single-DB WAL with shorter lock-hold transactions (pre-computing CAS writes, `board_seq` counter tables, and read-then-CAS-write for `claim_upsert`) sufficient up to ~150 workers?
2. **`board_seq` & `audit_chain` Serialization:** Replacing `MAX(board_seq)` scans with a `scope_counters` row removes the join scan, and `audit_chain` requires strict linear `seq` hash chaining. What is the cleanest pattern to preserve tamper-evident hash chaining without making `audit_append` a global mutex across 50+ parallel tool calls? (e.g., per-scope/per-worker Merkle sub-chains rolled up at epoch/scope close, or a dedicated in-process single-writer ring buffer?)
3. **Retention & CAS Garbage Collection Semantics:** Given `audit_chain` tamper-evidence and `fork_scope_from_seq` time-travel replay, what should `retention_pass` delete vs archive? Specifically: should CAS `blobs/` use reference-counting against `artifacts.sha256` + `messages.attachments_json` before unlinking, or rely strictly on per-`owner_key` partition directory expiry (`mtime` > `retention_days`) once all root scopes in that partition are closed?
4. **Decomposing `bus.py` Safely Without Breaking Monkeypatched Tests:** Extensive test suites import `bus` directly and inspect/monkeypatch module globals (`DEPTH_LIMIT`, `SWARM_MAX_MEMBERS`, `_INITIALIZED`). What module-boundary pattern (e.g., `Repository` classes bound to `ConnectionPool` + `__getattr__`/delegated globals on `bus.py`) minimizes migration risk during v23 hardening?
5. **Playbooks & Shared Memory Convergence:** `playbooks.db` currently uses unpooled rollback-journal SQLite connections and string-regex sanitization, while `facts` + `facts_fts` lives inside each partitioned `swarm.db`. Should cross-session project memory (`project_key`) and `playbooks.db` converge onto a unified FTS5-indexed knowledge store with `WAL` mode and explicit provenance/approval gates, or remain strictly decoupled?
