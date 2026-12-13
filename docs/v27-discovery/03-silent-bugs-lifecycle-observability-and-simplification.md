# v27 discovery — 03 · silent bugs, lifecycle, observability, simplification

**Repo:** `hermes-swarm-native` · **Ref:** `v25.1-invisible-plumbing` @ `dfa85db` (tag `v26.0.0`)
**Mode:** read-only discovery. No runtime code, test, config or git state was modified by this audit.
**Domains:** `SILENT` (10) · `LIFE2` (10) · `OBS` (10) · `SIMP` (10) — 40 questions, 40 scored entries.
**Companion scorecard:** [`scorecard-03.json`](scorecard-03.json) (same 40 ids, machine-readable).

| | count |
|---|---|
| `SOLID` | 7 |
| `FRICTION` | 18 |
| `HALF_WIRED` | 7 |
| `SILENT_BUG` | 5 |
| `MISSING` | 3 |
| severity `P1` / `P2` / `P3` | 4 / 24 / 12 |

Every answer below cites exact `file:line`. Where a claim is quantitative, the probe that produced it is
listed in [Appendix A](#appendix-a--probe-inventory) with the raw numbers. Nothing here is estimated
from reading alone unless it is labelled *(static)*.

---

## Verdict in one page

The v25 hardening wave did real work: worker-state concurrency is genuinely locked, the audit chain is
incremental, retention is session-aware, laptop sleep is handled, and the client stores are capped.
What remains is not crash-class risk — it is **plumbing that records intent but never acts on it**, and
the two most expensive instances are in the git/fork and repository-lock paths.

**Fix these five first (all P1):**

1. **`SILENT-06` — fork/replay has no git.** `fork_scope_from_seq` writes a *content fingerprint*
   (16-hex sha256 of `HEAD`+porcelain+diff, `_bus/pool.py:324-325`) into `loop_spec.git_base_sha`, and
   all three `provision_worker_worktree` call sites pass no `base_sha` at all. A fork therefore starts
   at today's `HEAD`, not at the replayed instant. Probe: `git rev-parse <digest>` → exit 128.
2. **`LIFE2-02` — same-repo guard is advisory in practice.** Lock liveness is derived from
   `active_roots`/`swarm_catalog` rows with `state='open'` (`_bus/lineage.py:1286-1315`), and both
   catalog writes are wrapped in `contextlib.suppress(Exception)` (`:583-584`). Probe: two acquisitions
   for the same repo, different sessions → both return `acquired=True`.
3. **`SILENT-04` — campaigns stop after epoch 1.** `campaign_next_epoch` has exactly one implementation
   (`_tools/scope.py:1656-1672`) and **no** caller in `_runner/` or `_watchdog/`. The only nudge is a
   `next_action` string (`_bus/campaigns_audit.py:199`), i.e. the outer loop is LLM-driven.
4. **`SILENT-01` — a malformed `config.yaml` reports healthy and silently discards every override.**
   `_record_yaml_status("ok")` happens at `_hooks/config.py:106`, *before* `yaml.safe_load`, whose
   failure returns `{}` at `:107-110`. Census: 1,482 handlers, 1,049 broad, 560 fully silent.
5. **`SILENT-05`/`SILENT-07` pair — pause and event loss are both cosmetic at the edges.** Paused pods
   block only *new* spawns (`_runner/spawn.py:260-272`, one call site); full subscriber queues evict
   oldest frames with no client-side gap detection.

**Also worth a v27 line item:** `OBS-10` (zero error boundaries in 25k LOC of Cockpit), `OBS-05`
(no "why is nothing moving" reason anywhere), `OBS-09` (no operational metrics), `SILENT-03` (2 config
keys with no reader), and the parser/spawn duplication that makes every new tool surface a four-file change.

---

## Domain 6 — `SILENT` (silent logic bugs, dead schema, half-wiring)

| id | class | sev | one-line finding |
|---|---|---|---|
| SILENT-01 | `SILENT_BUG` | P1 | 560/1,482 handlers swallow silently; bad `config.yaml` reports `ok` and drops all overrides |
| SILENT-02 | `HALF_WIRED` | P3 | 28 live tables, 0 dead columns, but `worktrees` has no in-tree writer |
| SILENT-03 | `HALF_WIRED` | P2 | 28 config keys parsed; `require_visual_qa` and `auto_model_routing` have no reader |
| SILENT-04 | `HALF_WIRED` | P1 | epoch advancement is a tool call only — no autonomous outer loop |
| SILENT-05 | `HALF_WIRED` | P2 | `paused_pods_json` blocks spawns, never wakes |
| SILENT-06 | `SILENT_BUG` | P1 | fork/replay `git_base_sha` is a fingerprint, never checked out; provisioning ignores it |
| SILENT-07 | `SILENT_BUG` | P2 | full queues drop `board.post`/`scope.closed`; gap markers have no consumer |
| SILENT-08 | `FRICTION` | P3 | `steps` has no `tip_session_id`, so claim fences stop at compaction |
| SILENT-09 | `SILENT_BUG` | P2 | pool is per-thread only; `close_pooled()` cannot reclaim other threads' FDs |
| SILENT-10 | `SOLID` | P3 | 35 locks; AST sweep finds no unlocked module-global mutation |

### SILENT-01 — Swallowed exception census
**`SILENT_BUG` · P1.** Census over the 143 runtime modules: **1,482** `except` handlers, **1,049** of them
broad (`except Exception` or bare), **560** with a single silent statement (`pass`, `return`,
`return {}`, `return None`) and no logger call. *(static + AST probe, Appendix A.1)*

The most damaging fifteen, ranked by user-visible consequence:

| # | site | shape | consequence |
|---|---|---|---|
| 1 | `_hooks/config.py:106-110` | status `ok` then `return {}` | malformed `config.yaml` silently disables every plugin override |
| 2 | `commands.py:551` | `_runtime_config()` → `return {}` | `/swarm status` renders as if unconfigured |
| 3 | `_bus/scope_ops.py:468` | `fact_put` in `fork_scope_from_seq` → `pass` | a fork can lose historical facts with no count mismatch beyond `copied_facts` |
| 4 | `_tools/scope.py:1661` | `contextlib.suppress` around `epoch_close` | an epoch can advance without closing the previous one |
| 5 | `store_schema.py:685` | `except sqlite3.OperationalError: pass` on `facts_fts` | FTS5 absence is invisible; memory recall silently degrades to LIKE |
| 6 | `_board/telemetry_shared.py:62` | `_live_stream_snapshots()` → `return {}` | telemetry reads empty with no error code |
| 7 | `_hooks/db_queries.py:92` | `_lineage_route_for_session()` → `return {}` | a session loses its room route silently |
| 8 | `_hooks/lifecycle.py:49` | `_step_packet()` JSON decode → `return {}` | a member wakes with an empty work packet |
| 9 | `_hub/core.py:98` | `q.get_nowait()` drain → `break` | partial drain leaves the queue in an unspecified order |
| 10 | `_bus/pool.py:214,221` | `_tag_conn_key()` → `pass` | connections fall back to per-call PRAGMA lookups |
| 11 | `_runner/proc_tree.py:606` | `_capture_enabled()` → `return True` | capture stays on after a failed env read (cost, not correctness) |
| 12 | `_oracles/builtins.py:100` | `_norm_root()` → `return base` | oracle root comparison silently becomes lexical |
| 13 | `path_utils.py:174` | `_probe_case_insensitive()` → `None` | case-collision detection silently off |
| 14 | `_bus/blobs.py:30` | `_conn_db_path()` → `pass` | memory DBs get the temp-dir fallback path |
| 15 | `_hooks/state.py:343` | `_loop_driver()` → `None` | driver features no-op when the module import fails |

None of the fifteen increments an error counter or a health flag. The codebase has the vocabulary for it
(`_rt.yaml_dependency`, `dependency_status()`), but only the missing-PyYAML case uses it.

### SILENT-02 — Reader/writer matrix
**`HALF_WIRED` · P3.** The live schema is **28 tables** (`store_schema.py` + `ensure_v18/v19/v20/v24`),
not the "22" in `AGENTS.md` and the question bank. Probe: every table has ≥1 reader and ≥1 writer, and
**0 columns** are unreferenced outside `store_schema.py` except the 6 internal `facts_fts_*` columns.
So the matrix is *fully wired at the column level* — the debt is one level up:

- `worktrees` (`store_schema.py:150-166`) is written only by `worktree_register`
  (`_bus/campaigns_audit.py:41-68`), whose own docstring says *"no in-tree caller, kept for external
  consumers"* (`:54-56`). `worktree_mark_cleaned` (`:70`) is likewise unused in-tree.
- Consequently the worktrees lifecycle table is empty in live runs, and retention GC walks the
  filesystem instead (`_bus/blobs.py:1077`). The table is a compatibility shell, not a reader of truth.

Docs drift: `AGENTS.md` lists `members`, `notes`, `verdicts` as tables; **none of the three exists**
(0 `FROM|INTO|UPDATE` references anywhere, 0 `CREATE TABLE`). `member_snapshots` is what replaced them.

### SILENT-03 — Config keys end-to-end
**`HALF_WIRED` · P2.** `plugin.yaml` declares **28** keys (the bank says 27). All 28 are coerced and
written into `_RUNTIME_CONFIG` (`_hooks/config.py:317-352`), so nothing is silently *unparsed*. Two keys
have **no runtime reader at all**:

- `require_visual_qa` — read at `_hooks/config.py:293`, stored at `:336`. Repo-wide grep: appears only in
  `plugin.yaml:110`, docs, tests and the defaults dict (`_hooks/state.py:162`, `_policies/config.py:51`).
  No gate, oracle or prompt consumes it, although `skills/swarm/references/qa-and-verification.md:14`
  documents it as a live gate.
- `auto_model_routing` — read at `:301`, stored at `:342`; `_runner/hermes_bridge.py:152` resolves tiers
  from `swarm_model_tiers` **unconditionally**, never consulting this flag.

All other keys have a consumer (e.g. `dynamic_topology_morph` → `_runner/work_packet.py:292`,
`record_globs` → `_policies/capability.py:326`). "Desktop Settings UI" is the host's generated plugin form;
no key name appears in `packages/desktop/src` except one incidental `profile` string, so there is no
swarm-specific UI surface to disconnect.

### SILENT-04 — Campaigns, epochs, backlog E2E
**`HALF_WIRED` · P1.** The multi-epoch outer loop is **not** autonomous.
`campaign_next_epoch` exists once, as a tool branch (`_tools/scope.py:1656-1672`): it closes the epoch
(suppressed), checks breakers, then starts the next one. Grep for callers: `schemas.py:308` (enum),
`_bus/campaigns_audit.py:199` (`next_action` **string**), `_runner/work_packet.py:883` (prompt text).
No `_runner/` module, no `_watchdog/` module, no cron path ever calls it. So after epoch 1 the swarm waits
for the coordinator LLM to be woken and to choose to advance. `morning_digest` is generated only on a
tripped breaker (`:1668`) or a pause (`:1679`) — never on normal epoch completion.

### SILENT-05 — `paused_pods_json` enforcement
**`HALF_WIRED` · P2.** `pod_is_paused` (`_bus/scope_ops.py:492-496`) has exactly **one caller**:
`_runner/spawn.py:260-272`, which refuses a *new* launch into a paused pod with
`"Pod '<x>' is paused; resume it before launching new steps."`. Nothing in `_runner/wake_steer.py`,
`_watchdog/sweep.py` or `_watchdog/nudges.py` consults it, so members already running in that pod keep
being woken, and the UI's "paused" pill (fed by `_board/graph_timeline.py:197-204`) overstates control.
`POST /say` writes correctly (`dashboard/routes_write.py:174-198`, `_bus/scope_ops.py:498-517`) and emits
`pod.paused`/`pod.resumed` events (`:516`), so this is purely a missing reader.

### SILENT-06 — `replay_state_at_seq` / `fork_scope_from_seq`
**`SILENT_BUG` · P1.** Two independent defects in one feature:

1. **The recorded base is not a git object.** `replay_state_at_seq` returns `git_tree_sha`
   (`_bus/replay.py:128-137`) by taking `artifacts.git_tree_sha`. That column is populated from
   `bus.compute_git_tree_sha()` (`_hooks/post_tool.py:733`, `_tools/submit.py:945`), which is
   `sha256(HEAD + porcelain + diff + stat-lines)[:16]` (`_bus/pool.py:308-325`) — a change-detection
   fingerprint, not a commit or tree id. Probe: `git rev-parse 7c0fc0632fa551ed` → exit 128
   `fatal: ambiguous argument`. `fork_scope_from_seq` then stores it as
   `loop_spec["git_base_sha"]` (`_bus/scope_ops.py:439-440`).
2. **Nothing ever reads it as a base.** All three provisioning call sites omit `base_sha`:
   `_runner/spawn.py:343`, `_tools/spawn_warm.py:189`, `_tools/spawn.py:1046`. `provision_worker_worktree`
   defaults to `""` and resolves `HEAD` (`_runner/worktrees_git.py:423-426`). A forked scope therefore
   branches from today's working tree while its DB rows, facts and messages describe an older instant —
   the exact "copied rows, git at HEAD" failure the question predicted.

`/swarm-replay` (`commands.py:1596-1620`) is honest about what it shows (`git_tree_sha=<12 hex>`), so the
misreading is in the fork path, not the read path.

### SILENT-07 — `EVENT_HUB` dropped events
**`SILENT_BUG` · P2.** Subscriber queues are bounded (`_hub/core.py:326`, `maxsize=max(4, n)`; SSE 256,
WS 512 — `dashboard/sse_shim.py:149`, `dashboard/ws_transport.py:490`). On overflow, `_enqueue_coalesced`
evicts the **oldest** frame and stamps `coalesced += 1` on the new one (`_hub/core.py:92-119`); for
critical types (`scope.`, `board.`, `lifecycle.`, `step.`, `escalation.`) there is no priority rescue, so
`scope.closed` is evicted as readily as a delta. Probe: maxsize 4 + 10 `board.post` → 4 delivered, 6
dropped; maxsize 256 + 600 events → 256 delivered, 344 dropped.

The hub does emit a gap marker — `coalesced` (`:103,114`) and a monotonic `root_rev` (`:651`) — but
**no consumer exists**: zero references to either name in `packages/dashboard/` or `packages/desktop/`.
Without that, a dropped `scope.closed` is indistinguishable from a quiet swarm until the next 20 s
`/state` poll (`packages/desktop/src/01-state.js:85`).

### SILENT-08 — Alias & session-id drift
**`FRICTION` · P3.** The compaction work is mostly complete: `roster_promote_spawn` migrates
`child_session`→`tip_session_id` (`_bus/roster.py:160-198`), and five SQL sites follow tip
(`_bus/roster.py:15,29,39`, `_bus/governance.py:158`, `_bus/archive.py:73`, plus
`dashboard/auth.py:632-633,1051-1052`). The residual hole is the `steps` table: it has `child_session`
and `subagent_id` but **no `tip_session_id`** (`store_schema.py:78-92`), so `_claim_step_holders`
(`_bus/claims.py:576-582`) cannot follow a second compaction, and the claim fence silently sees fewer
holders than actually exist.

### SILENT-09 — SQLite connection & FD behaviour
**`SILENT_BUG` · P2.** `_POOL` is a `threading.local` with `_POOL_MAX_PER_THREAD = 2`
(`_bus/pool.py:129`) and per-thread LRU eviction that closes the evicted connection (`:471-474`). There is
no process-wide ceiling. `close_pooled()` walks `_GLOBAL_POOL_REGISTRY`, which is a `WeakSet` per key
(`:131-132,504-520`), so it can only close connections whose weakrefs are still alive *and* whose owner
thread is the caller.

Probe (process handle count via `psutil`): baseline 167 → 177 after 10 DB opens on one thread (2 pooled);
→ **277** after 16 threads × 2 DBs (30 live conns across 10 registry entries); **271** after
`close_pooled()` — i.e. 6 of ~100 handles reclaimed, 10 registry entries and 30 connections still alive.
FD growth is therefore bounded per thread but *unbounded in threads*, which is exactly the FastAPI
threadpool shape.

### SILENT-10 — Thread-safety of module globals
**`SOLID` · P3.** 35 `threading.Lock/RLock` objects across runtime modules; the hot containers are
guarded (`_rs._TERMINAL_LOCK` around `_TERMINAL_OUTPUTS` at `_hooks/post_tool.py:312-317`,
`LIVE_ACTIVITY` under the activity lock at `_hooks/activity.py:252-266`, `_TIP_ALIAS_MAP` at
`_hooks/state.py:484-492`). AST sweep of all 143 modules: only **3** module-level mutable containers are
mutated outside a `with *LOCK*:` block, all initialisation-time
(`_hooks/logs.py:198,209`, `_watchdog/service.py:61`, `_runner/__init__.py:116`).

---

## Domain 8 — `LIFE2` (cross-session, multi-day, lifecycle continuity)

| id | class | sev | one-line finding |
|---|---|---|---|
| LIFE2-01 | `SOLID` | P2 | three independent owner/tip gates prevent cross-session inspection |
| LIFE2-02 | `HALF_WIRED` | P1 | same-repo lock liveness depends on a suppressed catalog write; measured silent takeover |
| LIFE2-03 | `FRICTION` | P2 | `resume` clears the flag but never re-bases worktrees |
| LIFE2-04 | `SOLID` | P2 | state.db pruning degrades to capsule/snapshot fallbacks |
| LIFE2-05 | `HALF_WIRED` | P2 | host-store-absent branch purges on age alone, including live-parent partitions |
| LIFE2-06 | `SOLID` | P3 | explicit sleep-grace shifts every stall threshold |
| LIFE2-07 | `FRICTION` | P2 | no watchdog probe for a vanished `project_root`; only 2 local `isdir` guards |
| LIFE2-08 | `FRICTION` | P2 | `reopen` re-locks the repo but does not re-base warm worktrees |
| LIFE2-09 | `HALF_WIRED` | P3 | worktrees cleaned; lane branches kept by design and never GC'd |
| LIFE2-10 | `FRICTION` | P3 | absolute worktree paths break on migration, but blobs are scheme-based and re-provision is self-healing |

### LIFE2-01 — Cross-session blindness
**`SOLID` · P2.** Three barriers, all fail-closed:
`resolve_room` requires the viewer to be the scope owner, a roster `child_session`/`tip_session_id`, a
`root_parent_session_id`, or a `loop_spec_json` route key (`_board/room_auth.py:640-665`), and the
fallback owner lookup repeats the same condition (`:769-781`). Above that, `_legacy_same_root_member`
(`dashboard/auth.py:611-646`) and the roster query with the optional tip branch (`:628-642`) verify
membership against the *stored* owner, returning `(False, True)` for a foreign session. `/transcript` is
stricter still — "strictly root owner only" (`dashboard/routes_read.py:1483`).

### LIFE2-02 — Dual-tab same-repo race
**`HALF_WIRED` · P1.** The machinery is real: `workspace_locks` v2 DDL (`_bus/lineage.py:784-790`),
probe/acquire/release/sweep (`:1318-1478`), a typed three-way choice
(`attach`/`queue`/`isolated_branch`, `_tools/scope.py:443-449`), and re-acquire on reopen (`:594-596`).
The liveness test is the weak point:

```
_lock_is_live(row, live_ids, now):
    rid in live_ids  and  0 < now - acquired_ts < 30 days
_live_root_ids:  SELECT root_swarm_id FROM active_roots WHERE state='open'
                 SELECT root_swarm_id FROM swarm_catalog WHERE state='open'
```
(`_bus/lineage.py:1310-1315, 1280-1295, 795`)

`swarm_catalog` rows are written by `catalog_sync_scope` through `_partition_sync_scope`
(`:580-584`), which is wrapped in `contextlib.suppress(Exception)` — any failure (locked DB, migration
gap, older layout) leaves *no* open catalog row, so `_lock_is_live` returns False and the next
acquisition from another session **reclaims** the lock. Probe: acquire for `sessA`, then for `sessB`, same
repo, no open catalog row → both `acquired=True`, `collision=None`, `choices=[]`.

Git-side colliding artefacts are handled separately and well: `swarm/<scope>/<lane>` branch slugs are
derived from unique scope ids (`_runner/worktrees_git.py:428-430`), and `index.lock` contention is
serialised by `_git_repo_lock` (`:202,435`) with one stale-lock repair (`:809-838`).

### LIFE2-03 — `suspend → user edits → resume`
**`FRICTION` · P2.** `/swarm suspend` sets `loop_spec.suspended` and the RAM suspension set
(`_tools/scope_lifecycle.py:2880-2890`, `_hooks/session_maps.py:400-408`); resume clears both
(`:2916-2933,2969-2970`). Neither path touches git: no `git_base_sha` refresh, no worktree re-base, no
claim invalidation. The first place the user's new commits are noticed is `enqueue_and_rebase_worktree`
at integrate time (`_runner/worktrees_git.py:644-704`), so a 3-day edit gap surfaces as a close-time
conflict instead of a resume-time warning.

### LIFE2-04 — `state.db` prune resilience
**`SOLID` · P2.** Three documented fallbacks, and no code path requires a live `state.db` row:
telemetry answers from close-capsule totals (`dashboard/routes_read.py:179`), `/transcript` notes
"a missing host store is no longer fatal" and reads the capsule tail (`:1517-1518`), and
`member_snapshots` carries usage (`_bus/scopes.py:721-750`). `/state` keeps serving from the bus DB —
the catalog row survives because close writes it before routing early-returns
(`_bus/lineage.py:627-636`).

### LIFE2-05 — `retention_pass` vs parent chat liveness
**`HALF_WIRED` · P2.** The design is correct and the question's first hypothesis is *not* reproduced:
`_partition_lifecycle` collects every root's `owner_session` plus all `child_session`/`tip_session_id`
(`_bus/blobs.py:482-506`), and `_host_session_presence` checks them against `state.db`'s `sessions` and
`messages` (`:372-404`). If any is present, the partition is kept and only blobs are pruned (`:1095-1101`).
The second hypothesis (never tombstone a 1-day-old orphan) is true by construction — the age gate at
`:1087-1088` runs first.

The real defect is the third branch: when the host store cannot be resolved,
`_host_session_presence` returns `(False, set())`, `host_store` becomes `"absent"`, and
`:1107-1110` purges **on age alone** — deleting a partition whose parent chat is alive but whose
`state.db` moved (isolated profile, relocated `HERMES_HOME`, a machine-migration copy). The docstring's
"an unreadable host store always keeps the database" (`:1008-1009`) is not what the code does.

### LIFE2-06 — Laptop sleep / clock jump
**`SOLID` · P3.** Sleep is explicitly modelled: `SLEEP_GAP_S = 60` and `SLEEP_GRACE_EXTRA_S = 120`
(`_watchdog/service.py:20-23`); a detected gap shifts six named stall thresholds by `gap + 120 s`
(`:26-35, 71-98`) and auto-expires. Clock discipline is right: 1 `time.time()` in `sweep.py` (wall-clock
comparison, `:872`) versus 10 monotonic reads in `state.py`; the tick gap itself is monotonic (`:434-438`).

### LIFE2-07 — Missing or moved `project_root`
**`FRICTION` · P2.** There is no watchdog-side probe. Only two runtime `isdir(project_root)` guards exist:
`_runner/worktrees_git.py:413-415` (provisioning returns `{"fallback": "shared_claims", "reason":
"project_root directory missing"}`) and `:956` (cleanup takes the `shutil.rmtree` branch at `:984-992`).
`_hooks/pre_tool.py:3708` guards a tool path. Net effect: provisioning quietly falls back to shared claims,
cleanup still removes directories, and the scope can be closed — but nothing *reports* the vanished root,
so the swarm looks "waiting" rather than "misconfigured" (see `OBS-05`, which is also missing).

### LIFE2-08 — Reopen after `git` diverged
**`FRICTION` · P2.** `_scope_action_reopen` (`_tools/scope_lifecycle.py:1154-1215`) enforces ownership,
recovers a stuck `closing` state (`:1161-1173`) and refuses to reopen under a cancelled parent (`:1192-1193`).
The catalog row is re-marked open and the repo lock re-taken (`_tools/scope.py:577-596`). Warm members are
not re-based: their worktrees still sit on the pre-close base until the integrate-time rebase
(`_runner/worktrees_git.py:644-704`). So reopen is *safe* but *stale* — 10 new commits on `main` do not
conflict immediately, they conflict at `integrate`.

### LIFE2-09 — Orphaned branches & worktrees
**`HALF_WIRED` · P3.** Directory cleanup is thorough: `_remove_single_worktree` detaches junctions first,
runs `worktree remove --force`, repairs a stale `index.lock`, prunes, and force-removes as last resort
(`_runner/worktrees_git.py:943-993`); `cleanup_scope_worktrees` walks both layout roots
(`_runner/worktrees.py:83-141`). Branches are **deliberately** kept:

```
if branch_name:
    # Branches are kept on purpose: an unmerged lane branch is the only record of work
    # that never landed (cleanup reports it instead of deleting it).
    pass
```
(`_runner/worktrees_git.py:978-981`)

There is no GC for `refs/heads/swarm/*`; the ledger reports orphan branches
(`_runner/worktrees.py:143`) but nothing acts on the report. After 50 swarms a repo accumulates ≥100
branches (one per lane plus one integrate branch per scope).

### LIFE2-10 — Backup, export & machine migration
**`FRICTION` · P3.** Absolute-path exposure is narrow: `roster.worktree_path` and `worktrees.wt_path`
hold native paths (`_runner/worktrees_git.py:452`), which break when `/Users/alice` becomes `/Users/bob`.
Everything else is already portable: artifact URIs use the `swarm-blob://<root>/<sha>` scheme
(`dashboard/attachments.py:788`), and the catalog stores `db_relpath` **relative** to the bus root
(`_bus/lineage.py:1248-1252`). Recovery is self-healing: warm spawn re-provisions when the stored worktree
is gone (`_tools/spawn_warm.py:186-194`), so a migrated install loses isolation briefly rather than data.

---

## Domain 11 — `OBS` (cockpit, transport, observability truth)

| id | class | sev | one-line finding |
|---|---|---|---|
| OBS-01 | `SOLID` | P2 | every traffic-scaled client store is capped |
| OBS-02 | `SILENT_BUG` | P2 | patches apply with no rev ordering; stale frames can overwrite newer slices |
| OBS-03 | `FRICTION` | P2 | 2 media queries in 25k LOC; 360 px relies on overflow |
| OBS-04 | `FRICTION` | P3 | no runner-side usage capture: cancelled generations are invisible |
| OBS-05 | `MISSING` | P2 | no "why is the swarm waiting" reason anywhere |
| OBS-06 | `FRICTION` | P3 | truncation signalled, but no size-class handling for large diffs/binaries |
| OBS-07 | `FRICTION` | P2 | critical path ignores `any`/`quorum`/`on_fail` and retries |
| OBS-08 | `SOLID` | P3 | incremental audit verify: 90 ms cold, <2 ms warm at 10k rows |
| OBS-09 | `MISSING` | P2 | no per-scope operational quality metrics |
| OBS-10 | `MISSING` | P2 | zero error boundaries in the Cockpit |

### OBS-01 — Soak & memory bounds
**`SOLID` · P2.** Client caps are explicit and applied at every growth site:
`TRANSCRIPT_MAX_ITEMS = 1200` and `STREAM_MAX_CHARS = 64000` (`packages/desktop/src/01-state.js:94,100`),
every `$liveStreams` write routes through `pruneMapObj(..., getLiveStreamCap())` (`:886,1018,1072`),
`$liveActivities` is pruned per insert (`:892-909`), and the absorb layer caps chips and DOM nodes at
4 / 64 (`05b-telemetry-absorb.js:1-2,176`) with a 400-key dedupe map (`:403-410`). Reuse helpers
(`reuseArrayItems`, `01-state.js:545-566`) keep object identity, so React re-renders do not accumulate.

### OBS-02 — Patch vs full-state convergence
**`SILENT_BUG` · P2.** Both reducers are careful about *identity* and *room* — `reconcileStateData`
returns the incoming document on a root change or a closed→reopened transition (`01-state.js:568-580`),
`mergeStatePatch` returns `null` for a foreign root or a stale "reopen" patch (`:620-626`) — but neither
compares **rev order**:

```js
const merged = { ...prev, ...(patch.data || {}), rev: patch.rev ?? prev.rev, ... }
```
(`packages/desktop/src/01-state.js:627-633`)

`patch.rev` is copied, not validated, and `06-transport.js` (411 lines) contains **zero** references to
`rev`. A WS frame that arrives out of order — or a patch assembled before a re-sync — therefore overwrites
newer slices. Slice-level `slice_revs` protect reconcile (`:582-616`) but not the patch path.

### OBS-03 — Narrow / split-screen / high-DPI
**`FRICTION` · P2.** `12-styles.js` is 1,234 lines of CSS with **two** `@media` rules: a
`min-width:720px` grid for the diff split (`:336`) and `prefers-reduced-motion` (`:1148`). At 360 px the
tab strip, modals and popovers have no reflow rule — the panel relies on `overflow-x` (9 declarations).
Narrow-awareness exists only inside the canvas renderers: `isNarrow` at `10a-graph-hive.js:438,1471` and
`stageWidth < 460` at `10b-graph-timeline-flame.js:570-604`. The panel itself exposes a resize handle with
`MAX_FRACTION = 0.72` (`11-panel.js:752`) but no minimum-content strategy.

### OBS-04 — Cost & token accounting
**`FRICTION` · P3.** All accounting is downstream of the host: `record_usage_and_check_budget`
(`_bus/campaigns_audit.py:528`) is called from the hook layer (`_hooks/telemetry_budget.py:344`,
`_hooks/db_conn.py:779-780`) with a 1.0 s coalesced flush, and `/telemetry` merges `state.db` rows with
live deltas keyed by canonical session (`_board/telemetry_shared.py:300-330`), deduplicating through
`tip_map` (`dashboard/routes_read.py:925`). `_runner/child_turn.py` contains **no** usage capture (0
occurrences of `usage` in 1,064 lines) and `cancel_steer` does not settle a partial turn, so (a) a
generation cancelled mid-stream is under-counted, and (b) a retried turn is counted once per host row —
no double count, but no attempt-level granularity either.

### OBS-05 — "Why is nothing moving?"
**`MISSING` · P2.** No layer produces a cause sentence. Repo-wide grep for
`waiting_reason|wait_reason|blocked_reason|stall_reason|why_wait` over 143 modules returns **2** hits, both
oracle-internal (`_oracles/glue.py:336,341`). The Cockpit shows numbers without causes:
`07d-capacity-strip.js:104-120` renders `queued`, `context`, `wait_p95` values, and the Overview reads
`awaiting.needs_you` only (`07a-overview-chrome.js:80,185,533`). Blocked-on-capacity, rate-limit AIMD sleep,
unresolved dependency and paused-pod all present identically as "waiting".

### OBS-06 — Diff & artifact viewer fidelity
**`FRICTION` · P3.** Truncation is at least *signalled* rather than silent: a literal `@@ truncated @@`
marker in the transcript timeline (`09a-members-transcript.js:189`), plus an attachment preview warning
(`04-markdown.js:322` → i18n `attachments.truncatedWarn`, `13-i18n.js:275`) and a `truncated` flag from the
pagination API (`07e-past-swarms.js:509`). What is missing is size-class handling: no hunk virtualisation
or `MAX_DIFF` constant exists, so a 5,000-line diff, a renamed file and a binary asset all flow through the
same text path, and only the split/stacked grid changes at 720 px (`12-styles.js:336`).

### OBS-07 — Flamegraph & critical-path math
**`FRICTION` · P2.** Both implementations are textbook longest-path DP over a predecessor map:
`_board/graph_timeline.py:659-680` and `dashboard/routes_read.py:900-916` (`best_end[pred] = max(...)`).
Predecessors are flattened earlier, and **neither module mentions** `quorum`, `on_fail`, `any` or
`edges_json` (0 references in 831 + 1,755 lines; `_bus/steps_dag.py` has all four). Consequences: an
`any`-of-3 join is drawn as an all-3 dependency, `on_fail` edges are invisible, and a step retried twice
collapses into a single span because `dur_map` is keyed by `step_id`
(`routes_read.py:922-929` keys `spans` by `sid` only).

### OBS-08 — Audit chain at scale
**`SOLID` · P3.** `_audit_verify_incremental` (`_board/watermarks.py:396-455`) verifies against
`audit_chain_anchor` (count, head seq, head hash) plus SQLite's own integrity, caches 64 entries
(`:40-42`), and fails closed with `error_code="audit_chain_tampered"`. Probe with **10,000** rows
(appended in 10.7 s): cold verify **90.65 ms**, warm **1.31 ms**, then **0.82 ms** — O(1) on repeat, so
`/state` is not re-hashing the chain per poll. Surfaced through `_board/graph_timeline.py:71-76` →
`_board/projection.py:685`.

### OBS-09 — Structured metrics / self-telemetry
**`MISSING` · P2.** Zero hits for `gate_blocks|submit_rejections|worktree_conflicts|time_to_first_edit`
across runtime code. What is recorded is tokens/cost/turns/attempts
(`_bus/scopes.py:721-750`, `member_snapshots` 22 columns) — enough for billing, not for regression
detection. Every gate block, submit rejection and conflict is only visible in `audit_chain` prose or logs.

### OBS-10 — Error boundaries
**`MISSING` · P2.** `0` matches for `ErrorBoundary|componentDidCatch` in 25 source files / 25,101 LOC.
Tabs are rendered directly (`11-panel.js:1131-1160`), markdown is parsed inline (`04-markdown.js:322-554`),
and the canvases compute geometry from unvalidated numbers (`10b-graph-timeline-flame.js:570`,
`05b-telemetry-absorb.js:185-215`). One malformed `meta_json`, a `NaN` coordinate or a broken table
therefore unmounts the whole panel rather than one tab.

---

## Domain 12 — `SIMP` (architectural subtraction)

| id | class | sev | one-line finding |
|---|---|---|---|
| SIMP-01 | `FRICTION` | P2 | 5 files = 15% of runtime LOC, 3 of them one lifecycle |
| SIMP-02 | `FRICTION` | P2 | ~67 regexes + 3 git-flag tables across 5 parser modules |
| SIMP-03 | `FRICTION` | P2 | admission exists twice (capacity.py + 3 dynamic semaphores + bus tx) |
| SIMP-04 | `FRICTION` | P2 | spawn/wake = 4 modules / 4,206 LOC for one lane-prep machine |
| SIMP-05 | `FRICTION` | P3 | ~600 lines of facades + a 177-name export list |
| SIMP-06 | `SOLID` | P3 | hot path is RAM-first: 2 SQL executes per tool call |
| SIMP-07 | `FRICTION` | P2 | 25 files / 25.1k LOC bundled into one flat scope |
| SIMP-08 | `FRICTION` | P3 | 25 roles / 111 aliases → 22 distinct capability sets |
| SIMP-09 | `FRICTION` | P2 | 1,351 tests; git-subprocess-bound, ~20-25 min projected |
| SIMP-10 | `FRICTION` | P2 | ~9.3k lines directly removable, 11-15k with duplicated guards |

### SIMP-01 — LOC & complexity heatmap
**`FRICTION` · P2.** 143 runtime modules, **104,447** LOC. Top twenty:

| LOC | file | note |
|---|---|---|
| 4,133 | `_hooks/pre_tool.py` | entire tool admission + guards in one function body (3,202-4,132) |
| 3,317 | `_tools/scope_lifecycle.py` | open/close/reopen/resume/undo |
| 2,815 | `_bus/capacity.py` | adaptive admission, 1 class at :2,272 |
| 2,328 | `_guard/shell_lex.py` | shell grammar |
| 2,201 | `_tools/scope.py` | tool surface + campaign branch |
| 1,890 | `_bus/claims.py` | leases + fence |
| 1,797 | `_runner/proc_tree.py` | process tree/registry |
| 1,756 | `dashboard/routes_read.py` | /state, /telemetry, /brief, /flamegraph, /replay, /transcript |
| 1,628 | `commands.py` | slash commands |
| 1,573 | `_bus/lineage.py` | routing + catalog + locks |
| 1,479 | `_bus/scopes.py` | |
| 1,427 | `_bus/profiles.py` | |
| 1,391 | `_tools/spawn.py` | |
| 1,336 | `dashboard/auth.py` | |
| 1,276 | `dashboard/routes_write.py` | |
| 1,276 | `_tools/submit.py` | |
| 1,253 | `_bus/messaging.py` | |
| 1,247 | `_runner/wake_steer.py` | |
| 1,208 | `_tools/tasks.py` | |
| 1,198 | `_bus/blobs.py` | retention/CAS |

Import fan-out is highest in the facade hubs (`_hooks/state.py`, `_tools/common.py`, `bus.py`), which is
also why monkeypatch propagation exists at all (`board_state.py:48-70`).

### SIMP-02 — Duplicated shell/git/path parsers
**`FRICTION` · P2.** Five modules re-parse the same surface:
`_guard/shell_lex.py` (36 `re.compile`, 2,328 lines), `_hooks/pre_tool.py` (14 regexes, 4,132 lines, plus
three separate flag tables at `:174`, `:1253`, `:1778`), `_guard/paths.py` (11 regexes),
`_guard/primary_gates.py` (6), `_bus/claims.py` (1,889 lines of item/glob comparison). Total ≈ **67
compiled regexes and 3 git-flag tables** for one grammar; only `_guard/python_ast.py`,
`_guard/shell_lex.py` and `_hooks/tier3_oracle.py` import `shlex` at all. Each new write-capable tool needs
a matching patch in `_WRITE_TOOLS` (`_hooks/state.py:43-47`), `_guard/primary_gates.py`, and the claims
normaliser.

### SIMP-03 — Dual admission collapse
**`FRICTION` · P2.** Three admission primitives that never share a decision record:
`_bus/capacity.py` (2,815 lines, per-profile pool logic, cache lock at `:2,272`);
`_runner/state.py:212-213` (`_DynamicSemaphore(8)` leaf + `_DynamicSemaphore(0)` global) instantiated again
at `:675`; and the bus's `budget_check` under `BEGIN IMMEDIATE` (`_bus/campaigns_audit.py:37-39`).
A waiter in one layer cannot see queue position or wait time in another, which is why `OBS-05` has no
single answer to "why is it waiting".

### SIMP-04 — Spawn / wake / warm-reassign unification
**`FRICTION` · P2.** Four modules, 4,206 LOC: `_tools/spawn.py` (1,391), `_tools/spawn_warm.py` (505),
`_runner/spawn.py` (1,064), `_runner/wake_steer.py` (1,246). All four re-derive the same lane-prep steps —
resolve profile, `resolve_effective_write_policy`, resolve/provision worktree, compute scratch dir, write
roster row. The duplication is visible in the code shape: `resolve_effective_write_policy` is called on
both spawn paths (`_runner/spawn.py:277`, and the warm path re-provisions at `_tools/spawn_warm.py:187-194`).
Each of the pid/compaction/claim bugs fixed in v25 needed the same edit in more than one of these files.

### SIMP-05 — Facade & compatibility debt
**`FRICTION` · P3.** `board_state.py` is 77 lines that ends by swapping the module's `__class__` to a
`_FacadeModule` proxy so monkeypatches propagate to submodules (`:48-70`). Around it:
`_hooks/facade.py` (172), `_bus/_ref.py` (57) + `_tools/_ref.py` (53) indirection objects,
`_board/__init__.py` (249 lines, **177** exported names), `_policies/profiles.py` re-export shims, and
`legacy_v6_migrate.py` (378). Total ≈ 600 lines of pure indirection plus a dynamic-module class — the
largest single drift surface in the plugin.

### SIMP-06 — Redundant DB queries on hot paths
**`SOLID` · P3.** Measured statically (AST) and consistent with the design: `_on_pre_tool_call`
(`_hooks/pre_tool.py:3202-4132`, 930 lines) performs **2** `execute/fetch` calls, `_on_post_tool_call`
(`_hooks/post_tool.py:472-752`, 281 lines) performs **0**, and all of `post_tool.py` performs 3. Budget,
span and telemetry writes are buffered in RAM and flushed on a 1.0 s coalesced pass
(`_hooks/db_conn.py:378-813`). The heavier path is `/state`, which is slice-cached
(`_board/watermarks.py:1-120`) and audit-incremental (see `OBS-08`).

### SIMP-07 — Desktop bundle modularisation
**`FRICTION` · P2.** `build.mjs` (471 lines) reads `src/*.js`, concatenates in filename order and emits one
`plugin.js`; `scanModule()` extracts every top-level `const/let/var/function/class` identifier and the build
**fails** on duplicates. With 25 files / 25,101 LOC in one scope and zero `import`/`export` statements in
`src/`, module boundaries are enforced only by naming discipline, and any two files that both want a helper
named `fmt` or `clamp` collide at build time. The largest files (`10a-graph-hive.js` 1,764,
`03b-mascot-renderer.js` 1,727, `07b-overview-workstreams.js` 1,677, `11-panel.js` 1,663) are exactly the
ones that would benefit from closures.

### SIMP-08 — Role & profile simplification
**`FRICTION` · P3.** Imported registry: `ROLE_PROFILES` = **25** entries (docs say 26),
`ROLE_ALIASES` = **111**, `CANONICAL_ROLES` = 25. Distinct `RoleProfile` field-sets = **22**:
`coder` = `debugger` = `perf` (3 roles, one capability vector), `coordinator` = `lead` (2 roles). Roles are
therefore mostly *persona text*, and the 111 aliases collapse onto 25 names. A composable preset table
(`capability × persona`) would remove ~19 duplicate dataclass bodies and the alias sprawl.

### SIMP-09 — Test suite speed & determinism
**`FRICTION` · P2.** **1,351** tests collected in 0.68 s. Measured: the git/isolation file
(`test_v25_git_isolation.py`) runs 44 passed in **39.63 s** (~0.9 s/test, dominated by real `git`
subprocesses; slowest `test_git07_conflict_never_reports_landed_and_close_fails` at 6.19 s,
`test_git04_worker_worktree_initialises_submodules` at 4.26 s). A full run **did not finish in 420 s**,
having progressed to ~27% (~365 tests) — projected wall time **20-25 min** on this host. No fake clock is
used at the boundary that matters (process spawn + git), and the suite is a single serial session
(`conftest.py` restores global state between tests, which rules out naive parallelism).

### SIMP-10 — "Delete 10-15k lines without losing a feature"
**`FRICTION` · P2.** Concrete map, all reversible stepwise:

| move | removes | keeps |
|---|---|---|
| Collapse `_tools/spawn.py` + `spawn_warm.py` + `_runner/spawn.py` + `wake_steer.py` into one lane-prep state machine (SIMP-04) | ~2,500-3,000 lines | every spawn/wake behaviour; the four entrypoints become thin adapters |
| One shell/git/path grammar in `_guard/shell_lex.py`, consumed by `pre_tool`, `primary_gates`, `paths`, `claims` (SIMP-02) | ~2,000-2,900 lines + 3 flag tables | all guards, provided the parser exposes `argv/flags/paths/redirects` |
| Merge admission: `capacity.py` pools + `_DynamicSemaphore` + `budget_check` behind one `Admission.decide()` (SIMP-03) | ~1,000-1,200 lines | AIMD, fairness, capacity strip numbers |
| Freeze facades: keep `board_state.py` public surface, drop `_FacadeModule` class swap + `_ref.py` indirection + `legacy_v6_migrate.py` (SIMP-05) | ~600 lines | package/bare import mode, monkeypatch tests |
| Generate `_board/__init__.py` exports from `_OWNING_EXPORTS` at import time instead of listing 177 names | ~200 lines | identical `__all__` |
| Delete the unused `worktrees` writer surface and 2 config keys, or wire them (SILENT-02/03) | ~120 lines | documented behaviour |

Direct total ≈ **9.3k lines**; with the duplicated guard variants that disappear alongside the parser
unification, the realistic range is **11-15k**. None of these moves touches a user-visible feature, and
each is independently shippable behind the existing test suite (which is why SIMP-09 matters first: a
20-minute suite makes this refactor painful, not the code).

---

## Cross-domain synthesis for v27

**Pattern 1 — write-only plumbing.** Five findings share one shape: the writer exists, the reader does not.
`paused_pods_json` (SILENT-05), the `worktrees` table (SILENT-02), `require_visual_qa` /
`auto_model_routing` (SILENT-03), `coalesced`/`root_rev` (SILENT-07), and `next_action` for epochs
(SILENT-04). A single "schema → reader" lint (grep every schema column/event field for a reader, as
`SILENT-02`'s probe does mechanically) would have caught four of them before release.

**Pattern 2 — two vocabularies for one fact.** `git_base_sha` means "content fingerprint" in the
evidence path and "commit" in the worktree path (SILENT-06); `waiting` means five different conditions
(OBS-05); `active_root_swarm_id` is the lock key while `catalog.state` is the liveness key (LIFE2-02).
Each is a silent bug waiting for the second caller.

**Pattern 3 — degradation without a reason string.** `SILENT-01`'s 560 silent handlers, `LIFE2-05`'s
absent-host-store purge, `OBS-05`'s missing waiting reason and `OBS-09`'s missing metrics are the same
defect at four altitudes: the system knows something is wrong and says nothing.

**Pattern 4 — the desktop is the thinnest layer and it shows.** `OBS-10` (no error boundaries),
`OBS-03` (2 media queries), `OBS-02` (no rev ordering) and `SIMP-07` (flat bundle) are all consequences of
25k lines written as one script-free scope with no module boundaries and no defensive shell.

**Suggested v27 order of work:** SILENT-06 → LIFE2-02 → SILENT-04 → SILENT-01(config) → SILENT-05/07 →
OBS-10/05/09 → then SIMP-09 (test speed) as the enabler for SIMP-02/03/04/10.

---

## Appendix A — probe inventory

All probes were read-only: they read repository files, or built throwaway databases under `$TMPDIR`.
No file inside the repo was written except the two deliverables of this report, and no git state changed.

| # | probe | what it did | result |
|---|---|---|---|
| A.1 | exception census (AST) | walked 143 runtime modules, classified every `ExceptHandler` by type and by single-statement body, excluded those containing a logger/print call | 1,482 handlers; 1,049 broad; 560 silent; 96 files affected |
| A.2 | schema materialisation | executed `SCHEMA_STATEMENTS` + `ensure_v18/v19/v20/v24` into `sqlite3(":memory:")` and read `sqlite_master` | 28 tables, 0 views, 0 triggers (facts_fts + 4 internal FTS tables counted) |
| A.3 | column reader matrix | for every table.column, counted word-boundary references outside `store_schema.py` | 0 dead columns outside `facts_fts_*` internals (6) |
| A.4 | table reader/writer matrix | regex `INSERT/UPDATE/DELETE` vs `FROM/JOIN` per table across all modules | every table has ≥1 writer and ≥1 reader; `worktrees` writer = public-compat API only |
| A.5 | config key consumer map | quoted-name counts per key in `_hooks/config.py`, other modules, `packages/desktop/src`, plus repo-wide grep | 28/28 parsed; 2 with no runtime reader |
| A.6 | git base-sha reality check | built a temp repo, ran the exact `compute_git_tree_sha` payload, then `git rev-parse <digest>` and `git rev-parse HEAD` | digest = `7c0fc0632fa551ed` (16 hex); `rev-parse <digest>` → exit 128; `HEAD` → 40 hex, exit 0 |
| A.7 | fork base propagation | grepped every `provision_worker_worktree(` call site for a `base_sha` argument | 3/3 call sites omit it (`spawn.py:343`, `spawn_warm.py:189`, `tools/spawn.py:1046`) |
| A.8 | event-hub drop test | instantiated `EventHub`, subscribed `maxsize` 4/256, published N events, drained after yielding to the loop | 4/10 kept (6 dropped), 256/600 kept (344 dropped); `coalesced` stamped on survivors |
| A.9 | pool FD probe | `psutil.Process().num_handles()` around pool `connect()` calls: 10 DBs on 1 thread, then 16 threads × 2 DBs, then `close_pooled()` | 167 → 177 → 277 → 271; thread-local pool 2; registry 10 keys / 30 conns after close |
| A.10 | lock-guard AST sweep | for each module-level mutable container, found mutations (`[k]=`, `.add/.pop/.update/...`) not nested in a `with *LOCK*:` block | 3 init-time sites only (`_hooks/logs.py:198,209`, `_watchdog/service.py:61`, `_runner/__init__.py:116`) |
| A.11 | workspace lock probe | `workspace_lock_acquire()` twice for the same repo path with different sessions/roots, against a temp lineage DB | both `acquired=True`, `collision=None` (no open catalog row ⇒ lock treated as dead) |
| A.12 | audit chain scale | appended 10,000 `audit_append` rows to a temp bus DB, then timed `_audit_verify_incremental` cold and twice warm | append 10.7 s; cold **90.65 ms**; warm **1.31 ms**, **0.82 ms**; `verified=True` |
| A.13 | hot-path SQL count (AST) | counted `execute/executemany/fetch*` calls inside `_on_pre_tool_call`, `_on_post_tool_call`, `_on_pre_llm_call` | pre-tool 2, post-tool 0 (module total 3), pre-LLM 6 |
| A.14 | test-suite timing | `pytest --collect-only`, then `--durations=15` on the git/isolation file, then a full run under a 420 s cap | 1,351 collected; 44 tests in 39.63 s (slowest 6.19 s); full run reached ~27% in 420 s |
| A.15 | role capability dedupe | imported `_policies.profiles` / `_policies.aliases`, hashed each `RoleProfile` field-set | 25 roles, 111 aliases, 22 distinct capability sets |
| A.16 | client-store caps | grep for `MAX_*`/`slice(-`/`pruneMapObj` in `packages/desktop/src` and read each cap site | 6 caps; every `$liveStreams` write pruned |

## Appendix B — documentation drift found while measuring

| claim | where | measured |
|---|---|---|
| "22 tables" (incl. `members`, `notes`, `verdicts`) | `AGENTS.md`, `QUESTION-BANK.md` SILENT-02 | **28** tables; `members`, `notes`, `verdicts` do not exist (0 references, 0 DDL) |
| "27 config keys" | `QUESTION-BANK.md` SILENT-03 | **28** keys in `plugin.yaml` |
| "26 roles" | `QUESTION-BANK.md` SIMP-08 | **25** `RoleProfile` entries, 111 aliases |
| "23 files, ~23.7k L" desktop | `QUESTION-BANK.md` SIMP-07 | **25** files, **25,101** LOC |
| "`require_visual_qa` gates visual QA" | `plugin.yaml:110`, `skills/swarm/references/qa-and-verification.md:14` | no runtime reader (SILENT-03) |
| "an unreadable host store always keeps the database" | `_bus/blobs.py:1008-1009` | absent store ⇒ age-based purge (`:1107-1110`) |
| "`fact` FTS5 index" | schema `facts_fts` (`store_schema.py:682`) | created inside `except sqlite3.OperationalError: pass`; absence invisible |
| "`@coordinator` never needs a nudge to advance epochs" | `skills/swarm` campaign text | advancement requires a tool call (SILENT-04) |
