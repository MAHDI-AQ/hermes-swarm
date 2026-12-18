# 05 — Board API, Projection Engine, Transport & Telemetry Architecture

> **v24 post-decomposition addendum (2026-12-11):** `board_state.py` is a 77 L facade over `_board/*`; `dashboard/plugin_api.py` is a 155 L router facade over `dashboard/{auth,attachments,ws_transport,sse_shim,routes_read,routes_write}.py`. Line references below are **v23 baseline** pointers; see [`00-v24-decomposition-map.md`](00-v24-decomposition-map.md).
>
> **v0.29 refresh (Wave 29.5, 2026-12-18):** module map and `file:line` pointers re-measured against the `v0.29` tree; the v23 narrative below is retained as design rationale.

## 0. v0.29 Module Map & Verified `file:line` Pointers

| Module (`packages/plugin/`) | LOC | Verified pointers (`file:line`) |
|---|---:|---|
| `board_state.py` (facade) | 77 | re-exports `_board/*` (`API_VERSION = 3`) |
| `dashboard/plugin_api.py` | 249 | `router.post("/say")` :135 · `router.post("/artifact/inline-edit")` :153 · `api_unmatched()` :186 |
| `dashboard/routes_read.py` | 1895 | `telemetry()` :526 · `state()` :583 · `brief()` :662 · `flamegraph_endpoint()` :928 |
| `dashboard/routes_write.py` | 2195 | `_interaction_mode()` :58 · `say()` :974 · `_room_project_root()` :1500 · `_handle_inline_edit_payload()` :1848 · `artifact_inline_edit()` :2114 |
| `dashboard/ws_transport.py` | 844 | WS `/ws` reader/coalescer |
| `dashboard/sse_shim.py` | 223 | SSE `/events` lease + shim |
| `dashboard/auth.py` | 1335 | viewer/room auth + typed error envelopes |
| `dashboard/standalone_ui.py` | 198 | `locale_metadata()` :58 · `ui()` :157 (`GET /ui`) |
| `dashboard/attachments.py` | 845 | artifact/attachment blob vault reads |
| `_board/projection.py` | 1516 | board projection |
| `_board/blackboard.py` | 382 | blackboard slice |
| `_board/telemetry_shared.py` | 927 | shared telemetry rollups (Seat/Overhead HUD) |

Live wiring (Wave 29.5): the standalone `POST /artifact/inline-edit` route is mounted on the gateway router (`plugin_api.py:153`); room interaction mode resolves its `project_root` (`routes_write.py:58` + `:1500`) so `.swarm/project.yaml` overrides apply in dashboard room mode.

**Scope:** `hermes-swarm` v0.29 refresh (`API_VERSION = 3`, `SCHEMA_VERSION = 12`, `LINEAGE_SCHEMA_VERSION = 2`, 25 tables + `facts_fts` + 3-table `session_lineage.db`)
**Primary Source Files:**
- `packages/plugin/board_state.py` (7,434 lines) — deterministic read-only board projection engine
- `packages/plugin/dashboard/plugin_api.py` (4,676 lines) — FastAPI HTTP/WS gateway router
- `packages/plugin/event_hub.py` (1,368 lines) — process-wide pubsub hub, Desktop bridge, and live stream ring
- `packages/plugin/runtime_state.py` (3,321 lines) & `packages/plugin/hooks.py` (4,629 lines) — `LIVE_TELEMETRY`, `LIVE_ACTIVITY`, span & cost capture
- `packages/plugin/bus.py` (`replay_state_at_seq`, `fork_scope_from_seq`, `audit_verify`, `pending_action_resolve`)

---

## 1. End-to-End Read & Transport Topology

```text
  Agent Hooks / Loop Driver                 Gateway FastAPI Router (/api/plugins/hermes-swarm)
  ─────────────────────────                 ──────────────────────────────────────────────────
  post_api_request ──▶ LIVE_TELEMETRY       GET /state ────────▶ board_state.payload_for (?mode=ro)
  pre/post_tool    ──▶ LIVE_ACTIVITY        GET /events (SSE) ─▶ EVENT_HUB.subscribe + _lightweight_rev_sig
  stream deltas    ──▶ LIVE_MEMBER_STREAM                        + PRAGMA data_version + stream_payload
                         │                  WS  /ws ───────────▶ EVENT_HUB.subscribe + _ws_compute_bundle
                         ▼                                       + slice_revs diff ─▶ hello / patch / lane_delta
                    EVENT_HUB.publish       GET /telemetry ────▶ _telemetry_for_conn (state.db ⋈ LIVE_TELEMETRY)
                         │                  GET /flamegraph ───▶ steps DAG critical-path + session_model_usage
                         ├──▶ async queues  GET /transcript ───▶ root-owner state.db messages + live_stream
                         └──▶ bridge thread POST /say, /fork, /approvals/resolve, /campaign/control
                              (_broadcast_desktop)               ──▶ root-owner check + rate limit + BEGIN IMMEDIATE + audit
```

Both `plugin_api.py` and `board_state.py` share process-wide singletons (`bus`, `policies`, `event_hub`, `loop_driver`) by resolving sibling files via canonical path (`path_utils.load_sibling_module` / `BUS_MODULE_KEY` / `EVENT_HUB_MODULE_KEY`), ensuring the gateway router reads the exact same in-RAM `EVENT_HUB`, `LIVE_MEMBER_STREAM`, `LIVE_ACTIVITY`, and `LIVE_TELEMETRY` objects mutated by agent hooks.

---

## 2. Projection Engine (`board_state.py`, 7,434 L)

`board_state.py` is strictly read-only (`API_VERSION = 3`). It owns no sockets, spawns no threads, and executes only `SELECT` / `PRAGMA` queries.

### 2.1 Room Resolution & Zero-Fallback Isolation

1. **Viewer Alias Sanitization (`normalize_viewer_aliases`):** Strips whitespace, rejects identifiers `> 256` chars or containing control chars (`< 0x20`), and drops generic aliases (`primary`, `owner`, `user`, `human`, `all`).
2. **Strict `resolve_room(conn, swarm_ref, viewer, viewer_aliases)`:**
   - **Never** falls back to the newest room when `aliases` is empty or unknown (returns `None` → `no_room()`).
   - When `swarm_ref` is given: `_resolve_root_ref` resolves exact `root_swarm_id`/`scope_id` or unique `>= 4`-char suffix, then **must** pass `_viewer_belongs_to_root` (checking `scopes.owner_session`, `roster.child_session` / `tip_session_id` / `root_parent_session_id`, and `scopes.loop_spec_json.owner_route_key`).
   - When `swarm_ref` is empty: checks ownership candidates (`scopes.owner_session` at `depth=0`, `roster.root_parent_session_id`, `loop_spec.owner_route_key` across newest 250 root scopes) scored by `(_scope_state_rank(state), created_ts)` (`open=2 > non-closed=1 > closed=0`), then falls back to `roster.child_session` / `tip_session_id` membership, then sub-scope `owner_session`.
3. **Lineage-Checked `stored_session` (`payload_for` → `_stored_session_relation`):** Before merging a client-supplied `stored_session` into `viewer_aliases`, `payload_for` verifies via `bus.lineage_resolve` (or `_viewer_belongs_to_root` on legacy DBs) that `stored_session` shares the same root owner; conflicting foreign sessions return `refused(...)` (`403`).

### 2.2 Workstream Grouping & `domain_packs`

`state_payload` projects `overview.workstreams` (and back-annotates `members[].workstream_id`, `members[].pod_label`, `messages[].workstream_id`) through three mutually exclusive topology paths:

1. **Multi-child-scope mode** (`len(child_scopes) >= 2` when viewing root or `scope_id=all`): one workstream per child scope (`is_child_scope=True`).
2. **Single-coordinator wrapper** (`len(child_scopes) == 1` and `len(steps) == 1` with `child_scope_id`): unwraps the single child scope directly.
3. **Flat / semantic bucket mode:** excludes coordinator/lead orchestration steps and routes each step via `_classify_workstream(step, domain_pack)`:
   - **Explicit tags first:** `workstream` → `domain` → `group` (on step or `work_packet`), normalized via `_WORKSTREAM_TAG_ALIASES` (canonical buckets: `research`, `core`, `ui`, `integration`, `docs`, `verification`, `general`; unknown tags remain custom slugs).
   - **Role profile mapping:** `_ROLE_TO_WORKSTREAM` (e.g., `verifier`/`auditor`/`breaker`/`security`/`critic` → `verification`; `designer` → `ui`; `refinery`/`devops`/`perf`/`chore` → `integration`; `briefer`/`architect`/`researcher`/`planner`/`analyst`/`synthesizer` → `research`).
   - **Name-token heuristic:** splits `step.name` on `[^a-z0-9]+` against `_NAME_TOKEN_WORKSTREAM`.
   - **DomainPack adaptation:** `_resolve_active_domain_pack` loads explicit `scopes.domain_pack` or runs `domain_packs.auto_detect_domain_pack(goal_text)`. When `domain_pack.id != "software"`, `_domain_workstream_title` maps `verification`/`docs`/`core` titles from `domain_pack["ui_vocabulary"]` (`checks`, `deliverables`, `files`), and `recommended_roles` fall into `core`.
   - **Cap & unassigned fallback:** buckets beyond 8 collapse into `general`. Active/parked members without materialized steps are clustered via `_classify_workstream` into existing or fallback workstreams.

### 2.3 Strict `needs_you` Human-Escalation Contract

`awaiting.needs_you` is computed strictly from SQLite rows with **zero `?` regex or prose-guessing**:

1. Fetches `FEED_LIMIT = 600` recent messages plus all unresolved `kind='need_decision'` rows (`resolved_ts IS NULL`) across `target_scope_ids`.
2. `_classify_escalation_audience` assigns `audience`:
   - Explicit `msg.audience` (`human`, `primary`, `coordinator`, `lead`).
   - Implicit `human` **only** if `sender` is in `root_owner_aliases` and recipient is empty/`"human"`.
   - Coordinator-to-owner escalations become `primary`; worker escalations become `coordinator`.
3. **Auto-stale filtering for internal (`aud != "human"`) escalations:** Marked resolved if the sender is retired, the referenced `verdict_of_step` (or all scope steps) is `done`/`skipped`, or `_has_later_resolution_reply` finds a subsequent `steer`/`info`/`verdict` from the target/coordinator/owner.
4. **Tier-3 Approval Queue:** Queries `pending_external_actions` where `status='pending'` (up to 25).
5. **Final Gate:**
   - If `closed or root_closed`: `needs_you = False` and `awaiting.total = 0`.
   - Otherwise: `needs_you = bool(human_escalations) or bool(pending_approvals_early)`, and `awaiting.total = len(human_escalations) + len(eff_pending_approvals)`. Internal blockers stay in `awaiting.internal_escalations` (`Waiting on @coordinator` / `Waiting on @primary`).

### 2.4 `STALL_AFTER_SECONDS` Heartbeat Sync & `runtime_liveness` / Orphan Synthesis

- **Dynamic Stall Threshold (`_stall_threshold_for_member`):** Defaults to `STALL_AFTER_SECONDS = 120` s and `STALL_LONG_TOOL_SECONDS = 300` s (`_LONG_RUNNING_TOOLS = {"terminal", "browser_exec", "execute_code"}`), dynamically synced with `watchdog.HEARTBEAT_DEFAULT_S` and `watchdog.HEARTBEAT_LONG_TOOL_S` when `watchdog` is loaded in `sys.modules`. Upgrades threshold to `long_s` whenever `live_activity.tool` or `live_stream.active_tool_name` is a long-running tool, `live_stream.phase` is unsettled (`tool_running` / `thinking`), or `live_activity.kind` is `thinking`/`running`/long-tool.
- **Effective Quiet Calculation:** `eff_last_seen_ts = max(roster.last_seen_ts, live_activity.updated_ts, unsettled live_stream.updated_ts)`. `stalled = (eff_state == "active" and quiet_s >= eff_stall_threshold)`.
- **`runtime_liveness` & Orphan Synthesis:**
  - Pulls `_runtime_liveness_snapshot()` from `loop_driver.get_runtime_liveness_snapshot()` (`active_sessions`, `subagent_registry_active`, `active_runners`, `boot_epoch_id`).
  - Evaluates `is_rt_live` from live session/subagent sets, active runner keys, `mem_live_act`, or unsettled `mem_live_stream`.
  - Synthesizes `orphaned` + `orphan_reason` for open scopes and non-retired/non-dormant members:
    - `db_orphaned` (`roster.orphaned != 0`) → `"boot_reconcile"`
    - `eff_state in ("active", "spawning")` and `not is_rt_live` and `owner_pid > 0 != os.getpid()` and `not _pid_is_alive(owner_pid)` (Win32 `OpenProcess`/`GetExitCodeProcess`, POSIX `os.kill(pid, 0)`) → `"dead_owner_pid"`
    - `eff_state in ("active", "spawning")` and `not is_rt_live` and `rt_boot_epoch` differs from `roster.boot_epoch_id` → `"stale_boot_epoch"`
  - Aggregates into `status.orphaned`, `status.stalled`, and top-level `runtime_liveness` (`boot_epoch_id`, `orphaned_count`, `orphaned_sessions`, `stalled_count`, `stalled_sessions`).

### 2.5 Time-Travel `replay_state_at_seq` & Counterfactual `fork`

- **`bus.replay_state_at_seq(conn, scope_id, at_seq)`** (surfaced by `GET /replay`):
  - Queries `events WHERE scope_id=? AND seq<=?` and `messages WHERE scope_id=? AND COALESCE(NULLIF(board_seq, 0), id)<=?`.
  - Computes `cutoff_ts = max(event/message timestamps)` (fallback `scope.created_ts`).
  - Reconstructs `steps` active at `cutoff_ts` (filtering `started_ts > cutoff_ts`; reverting steps with `ended_ts > cutoff_ts` back to `"active"` / `ended_ts = None`).
  - Deduplicates latest-version `facts` with `created_ts <= cutoff_ts`, and resolves `git_tree_sha` from the latest prior artifact (or step `git_base_sha`).
- **`bus.fork_scope_from_seq(conn, source_scope_id, at_seq, override_goal, steer_note)`** (surfaced by `POST /fork`):
  - Calls `replay_state_at_seq`, opens a fresh root scope seeded with `forked_from` metadata (`at_seq`, `git_base_sha`), copies historical `facts`, optionally posts a `steer` message (`steer_note`), and appends a `scope.forked` event.

---

## 3. Gateway Router & Push Transport (`plugin_api.py` & `event_hub.py`)

### 3.1 Auth, CSRF/Origin, Rate Limiting & Audit Guards

- **Viewer & Token Resolution:** `_resolve_viewer_identity` prioritizes Hermes-authenticated session context/headers (`x-hermes-authenticated-session`, `x-hermes-session-id`, `x-session-id`) and rejects mismatched `?viewer=` (`403`). `_check_viewer_token` enforces `X-Swarm-Viewer-Token` / `?viewer_token=` when `swarm_viewer_token`, `HERMES_SWARM_VIEWER_TOKEN`, or `HERMES_SWARM_VIEWER_SECRET` (HMAC-SHA256) is configured. Mutating routes additionally require host-attested identity, verified hosted admission, a configured dashboard token, or the plugin token; a claimed viewer or bare `x-hermes-session-id` header authorizes nothing.
- **Loopback Is Not Exempt:** A shell `curl`/`iwr` mutation that targets the plugin's own `/api/plugins/<name>/...` gateway is classified Tier-3 (`loopback dashboard API mutation`), so a worker cannot approve its own pending action through loopback. Approval resolution is single-use and refuses `actor == approver`.
- **Privilege Escalation Guard (`_viewer_is_authorized_root_owner`):** Even if `stored_session` resolves to a valid lineage alias, write endpoints (`/say`, `/campaign/control`, `/approvals/resolve`, `/fork`) and `/transcript` reject the caller if `eff_viewer` appears in `roster` or as a `depth > 0` sub-scope owner.
- **WebSocket Origin Check (`_ws_origin_allowed`):** Blocks cross-site browser origins while permitting empty/`null`, `127.0.0.1`/`localhost`/`::1`, `app://`/`file://`/`tauri://`/`capacitor://`/`vscode-webview://`, and `HERMES_SWARM_ALLOWED_ORIGINS`.
- **Rate Limiting & Audit:** `_rate_ok` enforces a 60-second sliding window of `SAY_PER_MINUTE = 60` requests per `eff_viewer` on mutating endpoints plus `/replay`, `/flamegraph`. `_audit` appends timestamped JSON lines to `audit.log`; `/approvals/resolve` additionally writes hash-chained rows into `audit_chain`.

### 3.2 `EVENT_HUB`-Driven Push Without Idle 1 s SQLite Polling

`EventHub` (`event_hub.py`) maintains monotonic global `_rev` and per-root `_root_revs` alongside:
- Async subscriber queues (`_subs`, bounded `queue_maxsize`, coalescing low-priority deltas via `_enqueue_coalesced` when full while preserving `scope.*`/`board.*`/`lifecycle.*`/`step.*`/`escalation.*`).
- Sync `threading.Event` subscribers (`_sync_subs`).
- A single daemon Desktop bridge worker (`_bridge_worker_loop`, max queue `1024`) dispatching `emit_plugin_session_event` / `broadcast_plugin_event` **with zero locks held**, coalescing `stream.delta`/`reasoning.delta`/`thinking.delta` at `0.10 s`, `activity.update` at `0.12 s`, and `telemetry.delta` at `0.40 s`, and dropping stale-generation deltas on `stream.clear`.

**Transport Endpoints:**
1. **`GET /events` (SSE):** Subscribes to `EVENT_HUB` and waits up to `SSE_PING_S = 15.0` s on `hub_q.get()`. On timeout (or non-matching event), checks `_lightweight_rev_sig(bus_path, board, last_room)` — combining `(hub.get_rev(room), board.get_live_rev(), _stat_sig(db + -wal))` — using pure `stat()` + RAM ints with **zero SQLite opens when idle**. Only when `need_snapshot` flips does `_sse_poll_snapshot` run in `asyncio.to_thread`, calling `PRAGMA data_version`, `head_seq_for_root`, and `stream_payload`.
2. **`WS /ws` (WebSocket):**
   - Wakes on `cmd_q.get()` or `hub_q.get()` with `wait_s = min(until_ping, until_catchup)`.
   - **Coalescing:** Steady-state bursts coalesce for `WS_COALESCE_S = 0.25` s (`0.0` s when `not last_sent_ok`, giving instant `ready` → `hello` on `scope.opened`).
   - **Catchup Guard:** Periodic catchup (`WS_CATCHUP_S = 8.0` s) checks `_lightweight_rev_sig(..., state_path=...)` first and skips `_ws_compute_bundle` completely if unchanged.
   - **Stream Delta Isolation:** `_WS_IGNORED_HUB_EVENTS` (`stream.delta`, `reasoning.delta`, `thinking.delta`) are ignored for full-board patches so token-by-token streaming does not trigger full `state_payload` rebuilds; watched lanes (`watched_session`) receive `lane_delta` on `tool.start`/`tool.complete`/`stream.settled`/`stream.clear` or `head`/signature change.
   - **Slice Diffing:** `_extract_patch_data` sends only slices whose `slice_revs[k]` changed (`overview`, `board`, `members`/`activity`, `graph`, `files`, `blackboard`), plus `telemetry` when `_tele_signature` changed.

### 3.3 Stream Snapshot Throttling, Attachment Serving & `state.db` Transcripts

- **Stream Ring & Settling:** `LiveMemberStreamStore` holds up to `_MAX_STREAM_SESSIONS = 128` sessions, caps text at `_MAX_TEXT_CHARS = 65536` (`_MAX_COALESCED_CHUNK = 16384`), and allocates monotonic `(stream_gen, seq)` cursors. `touch_live_activity` throttles identical `LIVE_ACTIVITY` publishes at `min_interval_s = 1.5` s. At turn end, `_settle_member_stream` transitions `phase="settled"` for `_SETTLED_TTL_S = 6.0` s (`_SETTLE_GRACE_SECONDS`) before timer-guarded `stream_clear` to eliminate UI flicker.
- **Attachment & Artifact Serving:** `_blob_vault_roots` + `_resolve_confined_blob` enforce `Path.resolve().is_relative_to(...)` against the room's vault (`sessions/<owner>/blobs/<scope>` or legacy `swarm-bus/blobs/<scope>`). `_sha256_belongs_to_room` verifies the hash appears in room `artifacts` or `messages.attachments_json`. `_format_attachment_payload` validates PNG/JPEG/GIF/WEBP magic bytes (`10 MiB` cap), rejects NUL-containing binaries, caps text at `2 MiB`, forces `.svg` to `mime="text/plain"` (`kind="svg"`), and sets `X-Content-Type-Options: nosniff`.
- **`state.db` Transcript Access:** `_transcript_for_conn` enforces root-owner-only access, resolves `tip_session_id || child_session`, filters `role != 'tool'` when `include_tools=False`, truncates content (`8,000` chars for `tool`, `16,000` otherwise) and `reasoning`/`reasoning_content` (`16,000` chars), enforces `max_bytes` (`2,000..2,000,000`, default `512,000`), and merges `LIVE_MEMBER_STREAM` snapshots. *(Note: `_transcript_for_conn` bounds size and filters tool rows, and `board_state._redact_sealed_review_data` scrubs blinded reviewer identities, but `_transcript_for_conn` does not perform regex secret redaction on raw assistant message text.)*

---

## 4. Telemetry, Cost Rollup & Flamegraph Spans

### 4.1 `LIVE_TELEMETRY` Capture & Pricing

1. **In-RAM Store (`runtime_state.py`):** `LIVE_TELEMETRY` is a lock-guarded dict (`LIVE_TELEMETRY_LOCK`, capped at `_TELEMETRY_CAP`) keyed by `(scope_id, step_id, session_id)` storing `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `reasoning_tokens`, `api_calls`/`calls`, `tool_calls`, `tool_errors`, `tools_by_kind`, `rate_limit_429s`/`rate_limit_errors`, `api_errors`, and `cost_usd`.
2. **Hook Updates (`hooks.py`):**
   - `_on_post_api_request` resolves `(root_id, scope_id, step_id, canon_sid)` via `_tip_alias_get`, computes cost via `_compute_api_request_cost_usd` (priority: explicit `usage.estimated_cost_usd`/`cost_usd`/`cost` → `agent.usage_pricing.estimate_usage_cost` / `normalize_usage` → fallback `_state_db_session_cost`), increments counters, bumps `_LIVE_REV`, and publishes `telemetry.delta`.
   - `_on_api_request_error` increments `api_errors` and `rate_limit_429s` (triggering AIMD backoff on 429).
   - `_telemetry_bump_tool_call` / `_telemetry_bump_tool_error` increment `tool_calls`, `tools_by_kind[kind]`, and `tool_errors`.

### 4.2 `state.db` Join & Cache-Hit Accounting

Both `board_state._collect_session_telemetry` and `plugin_api._telemetry_for_conn` merge persisted and live counters without double-counting:

- **SQLite Read:** Queries `state.db` `session_model_usage` (`GROUP BY session_id` in `board_state.py`, `GROUP BY session_id, model` in `plugin_api.py`) for `input_tokens`, `cache_read_tokens`, `cache_write_tokens`, `output_tokens`, `reasoning_tokens`, `api_call_count`, `estimated_cost_usd`, `MIN(first_seen)`, `MAX(last_seen)`, then folds `sessions` (`model`, `tool_call_count`, `estimated_cost_usd`, and fallback token columns using `max(...)`).
- **In-Memory Join:** Merges `get_live_telemetry(root_swarm_id)` across all loaded plugin module instances using `max(db_val, live_val)` per field (with `tip_session_id` mapped back to canonical `child_session`).
- **Cache-Hit & Rollup Formulas:**
  - `proc = pure + cached + cacheWrite + out` (`pure = input_tokens`, `cached = cache_read_tokens`)
  - `cacheHitRate = cached / (pure + cached)` when denominator `> 0`, else `0.0`; `cache_hit_pct = round(rate * 100.0, 1)`
  - `_telemetry_for_conn` aggregates member totals into `direct_by_scope`, merges `live_scopes`, and rolls up recursively over `children_map` (`scopes[scope_id]` and `totals`), adding the primary root session if not already in `roster`.
  - `_scope_cost_map` in `board_state.py` performs the analogous `max(live_scope_cost, sum(state.db session costs))` per scope for `scopes_tree[].cost_usd` and `active_scope.cost_usd`.

### 4.3 Flamegraph Span Extraction

1. **Hook-Time Span Events (`hooks.py` `_check_budget_and_record_span`):** When `enable_flamegraph_spans` is `True` (default), `_on_post_api_request` records `span.llm_execution` (`duration_ms`, `error`) into the `events` table alongside blast-radius budget accounting (`record_usage_and_check_budget`).
2. **Lazy Critical-Path Flamegraph (`GET /flamegraph`):** Reads up to 200 `steps` for `target_scope`, joins per-session `input_tokens + output_tokens` from `state.db` `session_model_usage`, computes `start_ms` / `dur_ms` relative to `scope.created_ts`, and runs longest-duration topological DAG DP over `depends_on_json` to flag `is_critical_path` spans. (`board_state.py` independently runs an analogous DAG longest-path pass to populate `graph.timeline.critical_path_steps` and `graph.timeline.lanes`.)

---

## 5. Architectural Tensions & Consultation Questions

1. **Full-State Rebuild Cost in `board_state.py` (7,434 L):**
   - Every `/state` request and every `/ws` wakeup (`_ws_compute_bundle`) calls `state_payload`, which executes ~15–20 SQLite queries across `swarm_bus.db` and `state.db`, verifies the entire `audit_chain` (`_build_v19_metadata` → `audit_verify` scans `SELECT * FROM audit_chain ORDER BY seq ASC`), computes all 7 slices (`overview`, `board`, `members`, `graph`, `files`, `blackboard`, `activity`), and SHA-256 hashes every slice into `slice_revs` *just to discover which slice changed*. Under high-frequency tool/message bursts or 100-agent swarms, `audit_verify` O(N) re-hashing and `timeline` / `graph` / `workstream` reconstruction repeat on every `0.25 s` WS coalesce tick.
2. **Pseudo-Incremental `patch` vs True Delta Projection:**
   - `/ws` `patch` frames compute full snapshots server-side and trim top-level keys via `_extract_patch_data`. Moreover, `"overview"` in `_extract_patch_data` re-emits 23 keys (including `steps`, `claims`, `artifacts`, `scopes_tree`, `active_scope`, `status`, `counts`, `metrics`, `viewer`), so any step or claim change transmits almost the entire board payload anyway.
3. **WS `/ws` vs SSE `/events` vs Desktop Bridge Tri-Path Complexity:**
   - The server maintains three overlapping push mechanisms: (a) `EventHub` bridge → `emit_plugin_session_event` (Gateway WebSocket), (b) `/ws` custom `hello`/`patch`/`lane_delta` protocol, and (c) `/events` SSE `stream_payload` summary frames (which force SSE clients to re-fetch `GET /state`). Keeping viewer auth, `scope_id` filtering, `live_rev`, and `stream_gen` fencing consistent across all three paths is brittle.
4. **In-Memory Telemetry/Liveness Split Across Processes:**
   - `LIVE_TELEMETRY`, `LIVE_ACTIVITY`, `LIVE_MEMBER_STREAM`, and `EVENT_HUB` live in process RAM. When agents run in a separate process from the Dashboard Gateway, `_lightweight_rev_sig` still notices `swarm_bus.db` / `-wal` `stat()` changes, and `state.db` bridges telemetry, but live streaming deltas (`LIVE_MEMBER_STREAM`) and sub-second `LIVE_ACTIVITY` states are invisible across process boundaries.
5. **Dual Cost/Telemetry Rollup Implementations:**
   - `board_state._collect_session_telemetry` and `plugin_api._telemetry_for_conn` independently query `state.db` `session_model_usage` + `sessions` and merge `LIVE_TELEMETRY`, while `board_state._scope_cost_map` runs a third query over `session_model_usage`. Furthermore, `GET /flamegraph` queries `events`? No—its docstring mentions `steps + events`, yet the implementation only queries `steps` + `session_model_usage`, leaving `span.*` rows in `events` unused by `/flamegraph`.

### Questions for the Consultant

1. **Incremental Read Model:** Should `board_state.py` move to an event-sourced / table-watermark incremental slice cache (keyed by `(root_swarm_id, scope_id, per-table max_id/updated_ts)`) so `overview`, `graph`, `files`, `blackboard`, and `audit_chain_status` are only recomputed when their backing tables actually advance—and specifically, should `audit_verify` run incrementally from the last verified `seq` or only on `GET /audit/verify`?
2. **Wire Delta Granularity:** In `_extract_patch_data`, splitting `"overview"` into finer slices (`steps`, `scopes`, `claims`, `artifacts`, `escalations`, `campaign`) or adopting JSON Patch (RFC 6902) / keyed-array diffs for `members[]` and `messages[]` would shrink steady-state `/ws` frames by >80% at 100 agents. Which boundary gives the best complexity-to-bandwidth ratio for the Desktop client?
3. **Transport Consolidation:** Can `/events` SSE be retired (or reduced to a thin compatibility shim over `WS /ws`), and can `WS /ws` subscribe directly to `EventHub` typed events (`stream.delta`, `activity.update`, `telemetry.delta`) instead of running `_ws_compute_bundle` in a worker thread on every wakeup?
4. **Cross-Process Live State & `span.*` Convergence:** If `hermes-swarm` supports multi-process gateway + worker execution, should `LIVE_ACTIVITY` / `LIVE_TELEMETRY` / `span.*` unify around SQLite WAL (or a lightweight local IPC/shared-memory ring) and should `GET /flamegraph` incorporate `events` (`span.llm_execution`, `span.*`) as sub-spans under `step:{sid}`?
