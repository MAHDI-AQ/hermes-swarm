# BOARD API — what the desktop half consumes

The gateway is the socket; the board owns the pixels. Three files matter:

- `packages/plugin/dashboard/plugin_api.py` — the routes, mounted by Hermes at
  `/api/plugins/hermes-swarm/…`.
- `packages/plugin/board_state.py` — the payload those routes return (`API_VERSION = 3`).
- `packages/plugin/bus.py` + `packages/plugin/store_schema.py` — the 7-table store they read.

## Where it lives

The plugin opens **no port of its own** and ships no standalone HTML canvas. Everything
below is relative to `/api/plugins/hermes-swarm`.

## Security

1. **The gateway's own authentication + session binding.** `_resolve_viewer` extracts
   the authenticated session from Hermes request context/headers when present and
   rejects mismatched `?viewer=` parameters, empty viewers, and cross-room lookups.
2. **No empty-viewer fall-through.** `board_state.resolve_room` never falls back to the
   newest room when `viewer` is empty or unknown (`no_room` is returned instead).
3. **Strict root-owner writes & transcripts.** `POST /say` and `GET /transcript` require
   `viewer == root_scope.owner_session` (rate-limited and audited for `/say`).
4. **Read-only by construction.** All GET routes open `swarm_bus.db` and `state.db` with
   `file:…?mode=ro` + `PRAGMA busy_timeout=5000`; no GET route mutates state.

## Routes

| route | body |
|---|---|
| `GET /state` | The v3 board payload. Query: `viewer=<session>`, optional `swarm=<id-or-suffix>`, optional `scope_id=<scope>`. |
| `GET /events` | `text/event-stream`: `retry: 3000`, emits `state` frame whenever `board_state.head_seq_for_root` changes across `scopes`, `steps`, `messages`, `artifacts`, `claims`, and `roster`, plus `: ping` every 15 s. |
| `GET /transcript` | One lane's conversation from Hermes `state.db`, strictly root owner only (`include_tools=false`, `max_bytes` capped). |
| `GET /telemetry` | Recursive per-`scope_id` token/cache/cost rollup joining `session_model_usage` with in-process `LIVE_TELEMETRY`. |
| `POST /say` | `{viewer, to, kind, body, scope_id?}` — root primary speaks/steers into a scope (`steer | info | need_decision`). |

## `GET /state`

```json
{
  "ok": true, "v": 3, "generated_at": "2026-12-06T07:40:00+03:00",
  "root_swarm": { "id": "sw-root", "short": "sw-root", "owner": "sess-owner", "owner_short": "ss-owner" },
  "active_scope": {
    "scope_id": "sw-root", "root_swarm_id": "sw-root", "parent_scope_id": null,
    "parent_step_id": null, "scope_path": "/", "label": "Primary", "depth": 0,
    "tier": "B", "state": "open", "vision_anchor": { "goal": "..." },
    "cost_usd": 0.0, "breadcrumbs": []
  },
  "scopes_tree": [],
  "overview": {
    "goal": "...", "vision_anchor": { "goal": "..." },
    "tasks": [], "threads": [], "needs_you": false
  },
  "viewer": {
    "session": "sess-owner", "child": "ss-owner", "role": "primary",
    "is_primary": true, "is_coordinator": false, "unread": 0, "last_read": 0
  },
  "status": {
    "members_active": 1, "members_total": 1, "members_pending": 0,
    "head_seq": 1, "message_count": 1, "run_status": "running",
    "closed": false, "closed_at": null, "closed_by": null,
    "stalled": [], "threads": { "total": 0, "items": [] }
  },
  "counts": { "messages": 1, "members": 1, "active": 1, "pending": 0, "steps": 0, "claims": 0, "artifacts": 0, "threads": 0 },
  "members": [], "steps": [], "messages": [], "claims": [], "artifacts": [],
  "awaiting": { "steps": 0, "escalations": 0, "needs_you": false, "total": 0 },
  "metrics": { "steps": { "total": 0, "done": 0, "active": 0, "waiting": 0, "failed": 0 }, "unverified_completion_rate": null, "redundant_work_rate": null },
  "head_seq": 1, "watermark": "1:abcd1234ef56"
}
```

`v` is `board_state.API_VERSION`; `packages/plugin/tests/test_versions.py`
fails if this document and the server disagree.
