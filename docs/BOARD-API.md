# BOARD API — v25.0.0 Reference

The gateway is the socket; the board owns the pixels. Four files define the read/transport surface:

- `packages/plugin/dashboard/plugin_api.py` — 18 FastAPI routes (17 HTTP + 1 WebSocket) mounted by Hermes at `/api/plugins/hermes-swarm/…`.
- `packages/plugin/board_state.py` — deterministic, strictly read-only projection engine (`API_VERSION = 3`, `"v": 3`).
- `packages/plugin/event_hub.py` — process-wide pubsub hub (`EVENT_HUB`), Desktop event bridge, and live stream ring (`LIVE_MEMBER_STREAM`).
- `packages/plugin/store_schema.py` + `packages/plugin/bus.py` — the `SCHEMA_VERSION = 8` store (**21** base tables + the `facts_fts` FTS5 virtual table in `swarm_bus.db`, plus the 3-table `session_lineage.db` router).

## Where it lives

The plugin opens **no port of its own** and ships no standalone HTML server. All routes below are relative to `/api/plugins/hermes-swarm` inside the Hermes gateway.

## Store Surface (`SCHEMA_VERSION = 8`)

`swarm_bus.db` contains **21 base tables** across six schema waves (plus the `facts_fts` FTS5 index and its five shadow tables, 0 views, 0 triggers). `store_schema.ALL_TABLES` is the canonical list (`store_schema.py:201-207`):

- **Core v7 (7):** `scopes`, `steps`, `roster`, `messages`, `cursors`, `claims`, `artifacts`
- **v8 hardening (2):** `claim_history`, `worktrees`
- **v12 ADE / memory / blind review (3):** `facts`, `artifact_annotations`, `reviews`
- **v18 campaigns & event ledger (4):** `campaigns`, `epochs`, `backlog_items`, `events`
- **v19 governance & safety (3):** `merge_queue`, `pending_external_actions`, `audit_chain`
- **v24 counters & runtime KV (2):** `scope_counters`, `runtime_kv`

`session_lineage.db` adds 3 zero-payload routing tables: `session_routes`, `active_roots`, `scope_routes`.

## Security, Auth & `?mode=ro` Guarantees

1. **Authenticated session binding (`_resolve_viewer_identity`, `_resolve_viewer_and_aliases`):**
   - Extracts the authenticated session from Hermes `request.state` (`session_id`, `authenticated_session`, `native_http_principal`, `session`) or trusted headers (`x-hermes-authenticated-session`, `x-hermes-session-id`, `x-session-id`).
   - Rejects (`403`) mismatched `?viewer=` query/body parameters, empty viewers, generic aliases (`primary`, `owner`, `user`, `human`, `all`), control characters, or identifiers `> 256` chars.
   - **A claimed `?viewer=` is never identity.** Mutating routes require a host-attested session (`request.state.session`/`session_id`/`native_principal`), a verified hosted-plugin admission, a configured `HERMES_DASHBOARD_SESSION_TOKEN`, or the plugin's `X-Swarm-Viewer-Token`/HMAC credential. Without one they return `403`, even on loopback.
   - Optional `X-Swarm-Viewer-Token` / `?viewer_token=` validation supports shared tokens (`request.state.swarm_viewer_token`, `HERMES_SWARM_VIEWER_TOKEN`) or HMAC-SHA256 (`HERMES_SWARM_VIEWER_SECRET`, including combined `effective_viewer|stored_session` or `effective_viewer:stored_session` signatures).
   - `stored_session` is accepted only after `_lineage_status` verifies shared `root_owner_session` in `session_lineage.db` (or same-root membership in legacy DBs) or a combined HMAC token.
2. **Zero empty-viewer or unknown-room fallback:**
   - `board_state.resolve_room` never falls back to the newest room when `viewer` is empty, generic, or unknown (`no_room` is returned instead).
   - When `swarm=<id-or-suffix>` is supplied, `_viewer_belongs_to_root` must still succeed for that `root_swarm_id`; otherwise access is denied.
3. **Strict root-owner writes & transcripts:**
   - `POST /say`, `GET /transcript`, `POST /campaign/control`, `POST /approvals/resolve`, and `POST /fork` verify `_viewer_is_authorized_root_owner` (which explicitly blocks roster workers or sub-scope owners from escalating via `stored_session`).
   - Mutating routes are rate-limited (`SAY_PER_MINUTE = 60` per `eff_viewer`) and append JSONL records to `audit.log` via `_audit(...)` (plus `audit_chain` entries for `/approvals/resolve`).
4. **Read-only by construction (`?mode=ro`):**
   - All `GET` routes open `swarm_bus.db` and Hermes `state.db` via `_open_ro` (`sqlite3.connect("file:<path>?mode=ro", uri=True, timeout=5.0)` + `PRAGMA busy_timeout=5000`). No `GET` route mutates state.
5. **WebSocket Origin & Artifact Containment:**
   - `WS /ws` enforces `_ws_origin_allowed` (allows empty/`null` origin, loopback `127.0.0.1`/`localhost`/`::1`, Desktop schemes `app`/`file`/`tauri`/`capacitor`/`vscode-webview`, or `HERMES_SWARM_ALLOWED_ORIGINS`).
   - `GET /artifact` and `GET /attachment` set `X-Content-Type-Options: nosniff`, confine CAS blob reads to room/owner vault roots (`is_relative_to`), validate image magic bytes (`10 MiB` cap), cap text at `2 MiB`, and serve `.svg` strictly as inert `text/plain` (`"kind": "svg"`).

---

## Route Inventory

| Method & Path | Auth / Guards | Purpose |
|---|---|---|
| `GET /state` | Viewer + room membership (`?mode=ro`) | Full `"v": 3` board projection (`board_state.payload_for`) |
| `GET /events` | Viewer + room membership (`?mode=ro`) | Event-driven SSE (`EVENT_HUB` + `_lightweight_rev_sig` + `PRAGMA data_version`) |
| `WS /ws` | Origin check + viewer + room (`?mode=ro`) | Event-driven WebSocket (`hello` / `ready` / `patch` / `lane_delta` / `heartbeat`) |
| `POST /say` | Root owner only + rate limit + audit | Post message, wake/pause/retire/nudge lanes, steer/pause pods, dismiss watchdog, cancel scope |
| `GET /transcript` | Root owner only (`403` otherwise, `?mode=ro`) | Paginated conversation from Hermes `state.db` + `LIVE_MEMBER_STREAM` |
| `GET /telemetry` | Viewer + room membership (`?mode=ro`) | Recursive per-`scope_id` token/cache/cost rollup (`state.db` + `LIVE_TELEMETRY`) |
| `GET /flamegraph` | Viewer + room + rate limit (`?mode=ro`) | OTel-style step DAG latency/token spans + critical path |
| `GET /replay` | Viewer + room + rate limit (`?mode=ro`) | Time-travel state reconstruction up to `seq` (`replay_state_at_seq`) |
| `POST /fork` | Root owner only + rate limit + audit | Counterfactual scope fork from `at_seq` (`fork_scope_from_seq`) |
| `GET /artifact` | Viewer + room (`?mode=ro`, `nosniff`) | Room-scoped artifact body or confined CAS blob + annotations |
| `GET /attachment` | Viewer + room (`?mode=ro`, `nosniff`) | Room-authenticated attachment by `artifact_id` or 64-hex `sha256` |
| `GET /brief` | Viewer + room (`?mode=ro`) | Morning Executive Brief (`campaign`, `morning_digest`, `telemetry`, `checks`, `awaiting`) |
| `POST /campaign/control` | Root owner only + rate limit + audit | Campaign `pause`, `resume`, or `inject_backlog` |
| `GET /audit/verify` | Viewer + room (`?mode=ro`) | Verify SHA-256 `audit_chain` hash links and denial-spike anomalies |
| `POST /approvals/resolve` | Root owner only + rate limit + audit | Approve/reject Tier-3 `pending_external_actions` item (`audit_chain` recorded) |
| `GET /swarms` | Owner gate (routed workers refused) + rate limit (`?mode=ro`) | Past Swarms list: archived root swarms for this repo or every repo |
| `GET /swarms/detail` | Owner gate (routed workers refused) + rate limit (`?mode=ro`) | One archived swarm: summary, steps, independent verdicts, artifacts/diffs, SHAs |
| `POST /swarms/pin` | Owner gate + authenticated mutation + rate limit + audit | Pin/unpin an archived swarm (catalog metadata only; never opens the archive) |

---

## `GET /state`

Query parameters:
- `viewer` (string, required unless bound by authenticated request context)
- `swarm` (string, optional root swarm ID, scope ID, or suffix `>= 4` chars; viewer must belong to the resolved root)
- `scope_id` (string, optional target scope ID or `"all"` for tree-wide view; defaults to root scope)
- `owner` (bool-like string, accepted for API compatibility; membership is enforced by `resolve_room`)
- `board_before` (int, optional message `db_id` cursor for older board pagination)
- `board_limit` (int, default `100`, clamped `1..500`)
- `stored_session` (string, optional lineage-verified prior session ID)

### `GET /state` Success Payload (`"v": 3`)

```json
{
  "ok": true,
  "v": 3,
  "plugin_version": "25.0.0",
  "generated_at": "2026-12-10T12:00:00+03:00",
  "rev": "12:4:12:abcd1234ef56",
  "live_rev": 4,
  "slice_revs": {
    "overview": "a1b2c3d4e5",
    "board": "12:12:12:0",
    "members": "f0e1d2c3b4",
    "graph": "0123456789",
    "files": "9876543210",
    "blackboard": "1122334455",
    "activity": "4:abcdef0123"
  },
  "ui_prefs": {
    "mascot_motion": "smooth",
    "default_members_density": "auto",
    "collapse_completed_threshold": 12,
    "default_topology": "auto",
    "qa_gate_mode": "strict",
    "notify_on_complete": true
  },
  "campaign": null,
  "domain_pack": { "id": "software", "label": "Software Engineering", "ui_vocabulary": {} },
  "audit_chain_status": { "verified": true, "entries": 0, "anomalies": [] },
  "pending_approvals": [],
  "merge_queue": [],
  "race_groups": [],
  "paused_pods": [],
  "playbook_stats": { "opt_in": false, "active_rules": 0, "quarantined_rules": 0 },
  "root_swarm": { "id": "sw-root", "short": "sw-root", "owner": "sess-owner", "owner_short": "ss-owner", "parent": "sess-owner", "parent_short": "ss-owner" },
  "swarm": { "id": "sw-root", "short": "sw-root", "owner": "sess-owner", "owner_short": "ss-owner", "parent": "sess-owner", "parent_short": "ss-owner" },
  "active_scope": {
    "scope_id": "sw-root", "root_swarm_id": "sw-root", "parent_scope_id": null,
    "parent_step_id": null, "scope_path": "/", "label": "Primary", "depth": 0,
    "owner_session": "sess-owner", "tier": "B", "state": "open", "scope_cancelled": false,
    "vision_anchor": { "goal": "..." }, "plan": {}, "loop_spec": {},
    "max_members": 0, "created_ts": 0.0, "closed_ts": null, "closed_by": null,
    "summary": "", "watchdog_muted": false, "domain_profile": "auto",
    "cost_usd": 0.0, "breadcrumbs": []
  },
  "scopes_tree": [],
  "overview": {
    "goal": "...", "goal_title": "...", "goal_subtitle": "",
    "vision_anchor": { "goal": "..." }, "scope_cancelled": false,
    "summary_progress": { "done": 0, "done_only": 0, "cancelled": 0, "skipped": 0, "failed": 0, "active_total": 0, "total": 0, "scope_cancelled": false, "active": 0, "review": 0, "waiting": 0, "blocked": 0, "queued": 0 },
    "workstreams": [], "team_preview": [], "claims_summary": {},
    "cache_hit_pct": 0.0, "telemetry_summary": {},
    "tasks": [], "threads": [],
    "mission_phase": { "current": "launch", "phase": "launch", "label": "Launch", "completed": [] },
    "swarm_badges": [],
    "needs_you": false
  },
  "viewer": {
    "session": "sess-owner", "child": "ss-owner", "role": "primary",
    "is_primary": true, "is_coordinator": false, "unread": 0, "last_read": 0
  },
  "status": {
    "members_active": 1, "members_total": 1, "members_pending": 0,
    "head_seq": 1, "raw_head_seq": 1, "board_head_seq": 1, "message_count": 1,
    "run_status": "running", "closed": false, "scope_cancelled": false,
    "closed_at": null, "closed_by": null,
    "stalled": [], "orphaned": [],
    "threads": { "total": 0, "items": [] }
  },
  "runtime_liveness": {
    "boot_epoch_id": "",
    "orphaned_count": 0,
    "orphaned_sessions": [],
    "stalled_count": 0,
    "stalled_sessions": []
  },
  "counts": {
    "messages": 1, "members": 1, "active": 1, "pending": 0,
    "steps": 0, "claims": 0, "claim_history": 0, "verdicts": 0,
    "artifacts": 0, "artifacts_total": 0, "threads": 0
  },
  "tree_counts": { "scopes": 1, "members": 1, "active": 1, "pending": 0, "steps": 0, "messages": 1, "claims": 0, "artifacts": 0 },
  "members": [],
  "steps": [],
  "messages": [],
  "board_has_older": false,
  "board_oldest_id": 0,
  "board_total": 1,
  "claims": [],
  "claim_history": [],
  "verdicts": [],
  "artifacts": [],
  "files": { "items": [], "locks": [], "counts": { "all": 0, "images": 0, "notes": 0, "diffs": 0, "checks": 0 } },
  "blackboard": { "open_decisions": [], "resolved_decisions": [], "contracts": [], "facts": [], "reviews": [], "checks": { "summary": {}, "items": [] } },
  "awaiting": {
    "steps": 0,
    "escalations": 0,
    "human_escalations": [],
    "internal_escalations": [],
    "escalations_resolved": [],
    "pending_approvals": [],
    "needs_you": false,
    "watchdog_muted": false,
    "total": 0
  },
  "graph": {
    "scope_cancelled": false, "summary": {}, "center": {},
    "clusters": [], "nodes": [], "edges": [], "dep_edges": [],
    "timeline": { "total_posts": 0, "start_ts": 0.0, "end_ts": 0.0, "span_seconds": 0, "events": [], "lanes": [], "critical_path_steps": [] }
  },
  "metrics": {
    "steps": { "total": 0, "done": 0, "cancelled": 0, "active": 0, "waiting": 0, "failed": 0 },
    "unverified_completion_rate": null,
    "redundant_work_rate": null,
    "cache_hit_pct": 0.0
  },
  "head_seq": 1,
  "board_head_seq": 1,
  "raw_head_seq": 1,
  "watermark": "1:abcd1234ef56"
}
```

### Key Field Contracts

- **`awaiting.needs_you` (Strict Human-Escalation Contract):** `true` **only** when the scope/root is open AND (`human_escalations` is non-empty OR `pending_approvals` is non-empty). `human_escalations` requires explicit `kind='need_decision'` messages with `audience='human'` (or posted by a root owner alias with empty/`human` recipient) and `resolved_ts IS NULL`. Internal worker/coordinator blockers (`audience` in `coordinator`/`lead`/`primary`) go to `awaiting.internal_escalations` and never flip `needs_you`. Never infers escalations from `?` characters in prose.
- **`members[]` Liveness & Synthesis:** Each member includes `state` (`active | waiting | error | dormant | retired`), `display_state` (`working | waiting | waiting_escalation | error | done | retired`), `triage_tier` (`attention | active | standby | settled`), `activity_kind` (11-state mascot contract), `activity_detail`, `tool_name`, `thinking_since_ts`, `waiting_on`, `waiting_on_workers`, `live_activity`, `live_stream`, `activity_bins` (12 x 15 s cadence bins), `badges`, `workstream_id`, `workstream_ids`, `is_lead`, `pod_label`, `telemetry`, `active_claims`, `quiet_s`, `stalled` (`eff_state == 'active'` and `quiet_s >= threshold` where default is `120` s and long-running tools/thinking use `300` s), `orphaned`, `orphan_reason` (`"" | "boot_reconcile" | "dead_owner_pid" | "stale_boot_epoch"`), and `runtime_liveness` (`{live, orphaned, orphan_reason, owner_pid, boot_epoch_id, quiet_s, stalled}`).
- **`claim_history` & `verdicts`:** `claim_history` is **capped at 25 rows** on the cockpit surface — `overview.claims_summary.history` is `claim_history[:25]` with the full length in `claims_summary.history_count` (`_board/artifacts_board.py:807-808`). The query itself reads at most `100` rows across `target_scope_ids` (`ORDER BY id DESC LIMIT 100`, `_board/artifacts_board.py:761`), so the top-level `state.claim_history` array can carry up to 100 entries while the summary never shows more than 25. Each row: `id`, `scope_id`, `item`, `display_item`, `holder_session`, `holder_label`, `lease_gen`, `action`, `actor_session`, `actor_label`, `ts`, `expires_ts`. `verdicts` extracts structured verdict artifacts (`id`, `artifact_id`, `scope_id`, `step_id`, `attempt`, `verdict`, `status`, `producer_session`, `producer_label`, `evidence_refs`, `verdict_data`, `passed_checks`, `failed_checks`, `falsifier`, `blockers`, `checks`, `summary`, `created_ts`).
- **No-Room & Refusal Payloads:**
  - `no_room`: `{"ok": false, "v": 3, "generated_at": "...", "error": "no_room" | "no swarm room in this session yet" | "viewer session is required", "swarms": []}`
  - `refused` (`403`): `{"ok": false, "refused": true, "v": 3, "generated_at": "...", "error": "...", "swarms": []}`

---

## `GET /events` (SSE)

Query parameters: `viewer`, `swarm`, `scope_id`, `stored_session`.

- **Response headers:** `Content-Type: text/event-stream`, `Cache-Control: no-store`, `X-Accel-Buffering: no`.
- **Auth (same contract as the JSON read routes):** the handler takes the real `Request`, so a host-attested session (`request.state`) outranks `?viewer=`, a configured `HERMES_SWARM_VIEWER_TOKEN` / `HERMES_SWARM_VIEWER_SECRET` credential is read from the `X-Swarm-Viewer-Token` header (never the query string), and `stored_session` follows the same lineage rules. A refusal is a typed JSON body `{"ok": false, "error": ..., "error_code": ..., "http_status": ...}` at the matching status (`400 viewer_required` / `invalid_viewer`, `403 viewer_mismatch` / `forbidden`): a viewer/host mismatch and a named `swarm` the viewer is not a member of are both refused instead of opening a stream. Only a successful check answers `text/event-stream`.
- **Transport:** Event-driven wakeup via `EVENT_HUB.subscribe(root_swarm_id=..., queue_maxsize=256)` combined with `_lightweight_rev_sig(bus_path, board, room)` (`(hub_rev, live_rev, stat_sig(db + -wal), (0,0,0,0))`) rather than unconditional 1 s SQLite polling. When woken or on signature change, `_sse_poll_snapshot` opens `swarm_bus.db` `?mode=ro`, reads `PRAGMA data_version`, resolves the room, computes `head_seq_for_root`, and builds `board_state.stream_payload`.
- **`scope_id` filtering:** `_hub_event_matches_viewer` filters incoming `EVENT_HUB` items against `last_room`, `viewer_aliases`, and `req_scope_id` (passing `scope.*` lifecycle events and matching `ev_scope`); emitted frames include `"scope_id": req_scope` when requested.
- **Framing:** Sends `retry: 3000`, `: ping` comment every `SSE_PING_S = 15.0`, and `event: state` whenever `f"{watermark}:{live_rev}"` changes:

```json
{
  "ok": true,
  "v": 3,
  "plugin_version": "25.0.0",
  "generated_at": "2026-12-10T12:00:00+03:00",
  "swarm": { "id": "sw-root", "short": "sw-root" },
  "head": "12:abcd1234ef56",
  "head_seq": 12,
  "live_rev": 4,
  "rev": "12:4:12:abcd1234ef56",
  "active": 2,
  "members": 4,
  "counts": { "messages": 12, "members": 4, "active": 2, "claims": 1, "steps": 5, "artifacts": 3 }
}
```

---

## `WS /ws` (WebSocket)

Query parameters: `viewer`, `swarm`, `scope_id`, `watched_session`, `stored_session`.

- **Handshake:** Rejects disallowed `Origin` (`close(1008)`), accepts socket, validates viewer/aliases (sends `{"type": "error", "error": ...}` + `close(1008)` on failure).
- **Server → Client Frames:**
  - `hello`: initial full snapshot (and on `root`/`scope_id` re-subscribe): `{"type": "hello", "rev", "live_rev", "slice_revs", "state": <full /state>, "telemetry": <full /telemetry>}`.
  - `ready`: emitted when no room exists yet (`{"type": "ready", "ok": false, "ts"}`). Transitions immediately (`0` ms coalesce) to `hello` on first `scope.opened`.
  - `patch`: coalesced (`WS_COALESCE_S = 0.25` s) incremental slice delivery when `slice_revs` or `_tele_signature(tele)` changes: `{"type": "patch", "rev", "live_rev", "slice_revs", "changed_slices", "data": {...}, "telemetry"}`. Note: `_WS_IGNORED_HUB_EVENTS` (`stream.delta`, `reasoning.delta`, `thinking.delta`) do not trigger board rebuilds; `WS_CATCHUP_S = 8.0` uses `_lightweight_rev_sig` to skip DB reads when idle.
  - `lane_delta`: sent when `watched_session` is active and `head` or `lane["sig"]` (`live_stream`, `live_activity`, `state`, `activity_kind`, `head`) changes: `{"type": "lane_delta", "session_id", "activity", "live_stream", "transcript_tail", "head"}`.
  - `heartbeat`: `{"type": "heartbeat", "ts"}` every `WS_HEARTBEAT_S = 15.0`.
  - `error`: `{"type": "error", "error"}`.
- **Client → Server Frames:**
  - `{"type": "subscribe", "root"|"swarm"?: str, "scope_id"?: str, "watched_session"?: str, "include_tools"?: bool}` — updates root/scope (triggers `hello`) or watched lane (triggers `lane_delta`). Attempting to switch `viewer` or `stored_session` outside the bound socket's `bound_alias_set` is rejected with `error`.

---

## `POST /say`

Root-owner-only write door (`SAY_PER_MINUTE = 60` rate limit, `SAY_MAX_CHARS = 16000`, audited to `audit.log`).

**Request JSON:**
```json
{
  "viewer": "sess-owner",
  "stored_session": "",
  "scope_id": "sw-root",
  "action": "say",
  "to": "coder",
  "kind": "steer",
  "body": "Use temp table instead of in-place overwrite.",
  "wake": true,
  "reply_to_seq": 14,
  "attachments": [{ "path": "src/fix.diff", "caption": "target patch" }],
  "pod_label": "Core & Logic"
}
```

- **Supported `action` values (12):**
  - `say` (default), `reply`, `wake`, `resume`, `nudge`: posts message (`kind`: `steer | info | need_decision`; legacy `directive -> steer`, `question | ack -> info`), resolves `reply_to_seq` + open escalations (`escalation_resolve_msg`, `escalation_resolve_for_session`), optionally resolves room-confined `attachments` (max 16), and calls `loop_driver.wake_teammate(..., allow_stand_in=True)` when `wake=true` (forced `true` for `wake`/`resume`/`nudge`). Returns `ok`, `message_id`, `db_id`, `seq`, `swarm`, `room`, `scope_id`, `to`, `to_label`, `kind`, `woke`, `resumed`, `nudged`, `member_state`, `resolved`, `attachments`.
  - `pause`: cancels active runner (`mark_intentional_cancel(..., "pause")`), sets `roster.state='waiting', pending_wake=0`, optionally posts a `steer` `body`.
  - `retire`: cancels active runner (`"retire"`), retires lane via `bus.roster_retire(..., fail_waiting=False)`, releases all claims (`claim_release_all`). Refuses retiring the root owner.
  - `dismiss_watchdog`: sets `watchdog_muted=1` on `target_scope` (or all scopes under `root_id` if `scope_id` omitted) and resolves watchdog pause.
  - `cancel_scope`: calls `bus.scope_cancel`, silences active runners (`_silence_scope_runtime` / `cancel_active_runner`), returns `cancelled: true`, `closed: true`, `scope_ids`, `session_ids`, `skipped_steps`, `resolved_escalations`, `retired_members`.
  - `pause_pod` / `resume_pod`: toggles `pod_label` (`pod` alias) in `scopes.paused_pods_json` via `bus.pod_set_paused`.
  - `steer_pod`: posts `[pod:<pod_label>] <body>` as `kind="steer"` to `target_scope`.

---

## `GET /transcript`

Strictly **root owner only** (`403` for non-owners or workers). Opens `swarm_bus.db` and Hermes `state.db` `?mode=ro`.

Query parameters: `viewer`, `member` (required roster `child_session` or `tip_session_id`), `scope_id` (`""` or `"all"` searches whole root), `limit` (`1..500`, default `100`), `after` (`id > after`), `before` (`id < before`), `include_tools` (`false` default filters `role != 'tool'`), `max_bytes` (`2000..2_000_000`, default `512_000`), `stored_session`.

- Resolves `tip_session_id || child_session` for reading `state.db` `messages` and `sessions.model`.
- Caps per-item `content`/`text` (`8,000` chars for `role='tool'`, `16,000` otherwise) and `reasoning`/`reasoning_content` (`16,000` chars), enforcing cumulative `max_bytes` budget.
- Attaches ephemeral `live_stream` from `LIVE_MEMBER_STREAM` (unless `retired`/`dormant`).
- Response: `ok`, `swarm_id`, `scope_id`, `member`, `name`, `kind`, `state`, `goal`, `model`, `head`, `count`, `total_count`, `oldest_id`, `has_more_older`, `bytes`, `max_bytes`, `include_tools`, `truncated`, `truncated_by`, `items[]`, `live_stream`.

---

## `GET /telemetry`

Query parameters: `viewer`, `scope_id` (optional subtree root or `"all"`), `stored_session`.

- Joins Hermes `state.db` (`session_model_usage` + `sessions`) with in-process `LIVE_TELEMETRY` across all loaded plugin module instances (`_read_live_telemetry`) using per-metric `max(...)` merging to prevent double-counting.
- Rolls up direct member metrics + `live_scopes` recursively down the `children_map` subtree.
- Response: `ok`, `swarm_id`, `scope_id`, `totals`, `scopes` (map `scope_id -> rollup`), `primary`, `members[]` (each with `scope_id`, `role`, `role_profile`, `session`, `tip_session_id`, `state`, `telemetry`), `note` (`"context usage is not reported: Hermes stores no per-call context size"`).
- Token/cache fields per entry/total: `pure` (input), `cached` (cache read), `cacheWrite` (cache write), `out` (output), `reasoning`, `proc` (`pure + cached + cacheWrite + out`), `calls`, `tool_calls`, `cost`, `cost_usd`, `cacheHitRate` (`cached / (pure + cached)`), `cache_hit_pct`, `tpsMean`, `spanSeconds`, `rateLimitErrors` (in totals).

---

## `GET /flamegraph`

Query parameters: `viewer`, `swarm`, `scope_id`, `stored_session`. Rate-limited (`429`).

- `scope_id=all` (the cockpit's default selector) is normalized to the room root, exactly like `/state` and `/telemetry`; any other unknown scope id returns `404`.
- Reads `steps` (`LIMIT 200`) for `target_scope` and aggregates per-session token counts (`input_tokens + output_tokens`) from `state.db` `session_model_usage`.
- Computes longest-duration DAG critical path over `depends_on_json` (`is_critical_path`).
- Response: `ok`, `root_swarm_id`, `scope_id`, `total_dur_ms`, `total_tokens`, `spans[]` (`span_id`: `"step:<id>"`, `parent_id`, `step_id`, `member`, `kind`, `title`, `status`, `start_ms`, `dur_ms`, `tokens`, `cost_usd`, `is_critical_path`).

---

## `GET /replay` & `POST /fork`

- **`GET /replay`** (`viewer`, `swarm`, `scope_id`, `seq`, `stored_session`; rate-limited):
  - Verifies `scope_id` belongs to `root_id` (`404` otherwise) and invokes `bus.replay_state_at_seq(conn, target_scope, at_seq)` (with fallback read-only queries on `messages`, `steps`, `facts`, `events`).
  - Returns `ok`, `root_swarm_id`, `scope_id`, `at_seq`, `cutoff_ts`, `git_tree_sha`, `messages`, `steps`, `facts`, `events`.
- **`POST /fork`** (root owner only + rate-limited + audited):
  - Body: `{"viewer", "swarm"|"swarm_id", "stored_session", "scope_id", "at_seq"|"seq", "steer_note", "override_goal"}`.
  - Calls `bus.fork_scope_from_seq(...)` (creating a new scope seeded with historical facts up to `at_seq`, `git_base_sha`, and optional `steer_note`).
  - Returns `ok`, `source_scope_id`, `at_seq`, `scope_id` / `forked_scope_id`, `git_base_sha`, `copied_facts`, `scope`.

---

## `GET /swarms`, `GET /swarms/detail` & `POST /swarms/pin` (Wave 2.1)

The Past Swarms drawer and `/swarm history`. This surface is **additive to Board API v3**: the keys below
are new, existing v3 consumers never call these routes, and every payload also carries `v` and
`generated_at` so a cockpit can keep the same contract check as `/state`.

**Access is owner-only at the door.** The gateway classifies the authenticated viewer from lineage
routing (plus the caller's own roster as a second opinion) and refuses any routed member — leaf worker,
child, or coordinator — with `403 {"ok": false, "refused": true, "error": "...", "swarms": []}` before
the catalog or an archive is read. A fresh Primary session with no routing rows is allowed, which is what
makes history survive across chats. No read creates a file; a pruned archive is a typed tombstone.

### `GET /swarms`

Query parameters:
- `viewer` (string, required unless bound by the authenticated request context)
- `stored_session` (string, optional lineage-verified prior session ID)
- `repo` (`current` default, or `all`)
- `q` (string, optional substring across goal, repo label, swarm id and owner)
- `limit` (int, default `20`, clamped `1..100`)
- `state` (string, optional exact catalog state, e.g. `closed`)
- `pinned` (bool-like, optional filter)
- `mine` (bool-like, optional: only swarms opened by this viewer and its aliases)
- `project_root` (string, optional explicit repo path for `repo=current`)

Additive keys in the response:

```json
{
  "ok": true,
  "v": 3,
  "generated_at": "2026-12-12T10:00:00+03:00",
  "role": "owner",
  "repo": "current",
  "repo_root": "/abs/path/hermes-swarm-native",
  "repo_label": "hermes-swarm-native",
  "count": 2,
  "truncated": false,
  "swarms": [
    {
      "swarm_id": "sw-old-1", "root_swarm_id": "sw-old-1",
      "goal": "ship the parser fix", "repo_label": "hermes-swarm-native",
      "project_root_realpath": "/abs/path/hermes-swarm-native", "profile": "default",
      "state": "closed", "verified": true,
      "steps_done": 4, "steps_total": 5,
      "cost_usd": 1.25, "total_tokens": 180000,
      "git_base_sha": "abc123…", "git_landed_sha": "def456…", "integrate_branch": "swarm/past-1",
      "pinned": true, "summary_digest": "sha256:…",
      "created_ts": 1796000000.0, "closed_ts": 1796003600.0,
      "created_at": "2026-12-01T10:00:00Z", "closed_at": "2026-12-01T12:00:00Z",
      "mine": false, "owner_tag": "sess-own", "available": true, "repo_match": true
    }
  ]
}
```

Pinned rows sort first, then newest `COALESCE(closed_ts, created_ts)`. `available: false` means the
archived database was pruned or is unreadable — the row and its digest still render.

### `GET /swarms/detail`

Query parameters: `viewer`, `stored_session`, `swarm_id` (required), `limit` (default `20`, clamped
`1..100`, caps verdict/artifact/scope rows).

Returns the same `v`/`generated_at`/`role` wrapper plus one archived record:

- `swarm` — the same row shape as `GET /swarms`.
- `summary`, `state`, `verified`, `cost_usd`, `total_tokens`, `git_base_sha`, `git_landed_sha`,
  `integrate_branch`, `forkable`.
- `verdicts[]` — `{artifact_id, step_id, judge, verdict, checks?, verdict_data?}`.
- `artifacts[]` — `{artifact_id, name, type, scope_id}` (diffs are the rows whose `type` is
  `diff`/`patch`/`worktree_diff`).
- `steps{}` — status → count; `steps_done`, `steps_total`; `scopes[]`, `members`, `capsule`.
- `available`, `archive_missing`, `reason` — a pruned archive answers `200` with
  `available: false, archive_missing: true`; an unknown id answers `404` (`error_code: not_found`).

### `POST /swarms/pin`

JSON body: `{viewer, stored_session?, swarm_id, pinned}` where `pinned` must be a boolean (the strings
`true/false`, `1/0`, `pin/unpin` are accepted). Requires the same owner gate **and** an authenticated
mutation (host-admitted request or viewer token), is rate-limited on the mutation bucket, and records
`swarm_pin`/`swarm_unpin` in the audit chain.

```json
{ "ok": true, "v": 3, "generated_at": "…", "swarm_id": "sw-old-1", "pinned": true,
  "role": "owner", "swarm": { "root_swarm_id": "sw-old-1", "pinned": true } }
```

Pin is catalog metadata only: it never opens the archived database and never creates one. `404` when the
id is not in this profile's catalog, `400` for a missing id or a non-boolean `pinned`.

### Desktop & `/swarm history`

The cockpit's sixth tab (**Past**) and its composer-action drawer render this same data: repo
current/all, search, mine/pinned filters, row pin/unpin, an inspect pane (summary, verdicts, diffs,
landing SHAs) and **Fork / Continue**, which posts `{viewer, swarm, scope_id, at_seq, override_goal}` to
the existing `POST /fork`. The CLI equivalent is `/swarm history [--all] [--mine] [--pinned]
[--limit N] [query]` and `/swarm history --inspect <swarm-id>`; both go through
`hive_scope(action='history'|'inspect_archive')` and inherit the same worker fence.

---

## `GET /artifact` & `GET /attachment`

Both set `X-Content-Type-Options: nosniff` and validate room ownership before reading DB rows or CAS blobs.

- **`GET /artifact`** (`id` | `artifact_id`, `viewer`, `swarm`, `stored_session`):
  - Queries `artifacts` joined with `scopes` for `root_swarm_id`. Resolves CAS blob via `_resolve_confined_blob` (bounded by `_blob_vault_roots`), or falls back to `artifacts.body`. Loads `artifact_annotations`.
  - Returns `ok`, `id`, `artifact_id`, `scope_id`, `step_id`, `attempt`, `version`, `name`, `type`, `kind`, `mime`, `bytes`, `sha256`, `uri`, `git_tree_sha`, `producer_session`, `created_ts`, `meta`, `annotations[]`, `annotations_count`, plus either `text` (text/diff/json/markdown/inert `svg`) or `data_b64` (validated PNG/JPEG/GIF/WEBP).
- **`GET /attachment`** (`sha256`, `artifact_id` | `id`, `scope_id`, `viewer`, `swarm`, `stored_session`):
  - If `artifact_id`/`id > 0`, delegates to `_artifact_by_id_for_conn`.
  - Otherwise validates `64`-char hex `sha256`, verifies room ownership via `_sha256_belongs_to_room` (`artifacts` and `messages.attachments_json`), and serves the confined CAS blob (`sha256`, `scope_id`, `name`, `mime`, `bytes`, `kind`, `text` | `data_b64`).

---

## `GET /brief` & `POST /campaign/control`

- **`GET /brief`** (`viewer`, `swarm`, `scope_id`, `stored_session`):
  - Morning Executive Brief combining `payload_for`, `campaigns.morning_digest` (fallback `morning_digest.md` artifact, capped `16,384` chars), and `_telemetry_for_conn`.
  - Returns `ok`, `swarm_id`, `scope_id`, `generated_at`, `campaign`, `mission_phase`, `summary_progress`, `swarm_badges`, `cache_hit_pct`, `cost_usd`, `checks`, `files_counts`, `awaiting`, `morning_digest`.
- **`POST /campaign/control`** (root owner only + rate-limited + audited):
  - Body: `{"viewer", "swarm", "stored_session", "action": "pause" | "resume" | "inject_backlog", "campaign_id"?, "title"|"objective"|"body"?, "priority"?}`.
  - Updates `campaigns.state` (`paused` / `active`) or inserts into `backlog_items` (`source="user"`).

---

## `GET /audit/verify` & `POST /approvals/resolve`

- **`GET /audit/verify`** (`viewer`, `swarm`, `scope_id`, `stored_session`):
  - Runs `bus.audit_verify(conn, scope_id=None)` over `audit_chain` (returns `ok`, `root_swarm_id`, `verified`, `entries`, `anomalies` capped at 20).
- **`POST /approvals/resolve`** (root owner only + rate-limited + audited):
  - Body: `{"viewer", "swarm"|"swarm_id", "stored_session", "action": "approve" | "reject", "id"|"action_id": int}`.
  - Verifies the pending action belongs to `root_id`, calls `bus.pending_action_resolve` (updating `pending_external_actions.status` + `resolved_ts` and appending to `audit_chain`), wakes SSE/WS via `loop_driver.signal_board_event()`, and returns `{"ok": true, "id", "action", "status": "approved" | "rejected"}`.

---

`v` is `board_state.API_VERSION` (`"v": 3`); `packages/plugin/tests/test_versions.py` fails if this document and the server disagree.
