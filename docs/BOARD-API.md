# BOARD API — what the desktop half consumes

The plugin owns the socket; the board owns the pixels. Two files matter:

- `packages/plugin/board_server.py` — the server (stdlib, daemon thread, `127.0.0.1`, port 0).
- `packages/plugin/tools.py` / `bus.py` — the data these routes read.

## Starting it

```python
from hermes_plugins.hermes_swarm import board_server
info = board_server.start()      # {"ok", "port", "canvas_url", "state_url", …}
board_server.stop()
```

The plugin only auto-starts it when `plugins.entries.<plugin>.board_server: true`;
otherwise nothing is listening and no port is published. For browser work:
`python packages/plugin/board_server.py --dev`.

`start()` writes `board_server.json` next to `swarm_bus.db` in the plugin data dir
(`%LOCALAPPDATA%\hermes\plugin-data\swarm-bus\`):

```json
{
  "ok": true, "host": "127.0.0.1", "port": 51873, "pid": 12345,
  "base": "http://127.0.0.1:51873",
  "canvas_url": "http://127.0.0.1:51873/canvas",
  "state_url":  "http://127.0.0.1:51873/state",
  "started_at": "2026-12-04T01:40:00+03:00", "version": 2
}
```

Embed `canvas_url` in the SandboxedFrame. There is no token: the boundary is
loopback-only on a random port, and the server refuses any request whose `Host`
header does not name loopback (`403`), which also defeats DNS rebinding. The
file is removed on `stop()`.

## Routes

| route | body |
|---|---|
| `GET /canvas` | The board page itself — `packages/board/index.html`, served byte-for-byte. `HERMES_SWARM_BOARD_HTML` overrides the path. |
| `GET /state` | JSON below. Query: `swarm=<id-or-suffix>` (default: viewer's room, else newest), `viewer=<session>` (default: room parent). |
| `GET /events` | `text/event-stream`: `retry: 3000`, then one `state` frame (`{ok, v, generated_at, swarm, head, active, members, counts}`) whenever the room's head seq moves, plus a `: ping` comment every 15 s. A change signal, never rows: the page re-reads `/state` on a head change. |
| `GET /health` | `{ok, pid, port, version}` — no database read. |

All responses are `Cache-Control: no-store`. `/state` is read-only: polls never
advance a cursor, so a board can sit open without eating the owner's mail.
`/events` is read-only too — it counts claims with a `SELECT`, it never sweeps
them. Responses echo `Access-Control-Allow-Origin: null` (and nothing else):
the desktop host's `SandboxedFrame` has no `allow-same-origin`, so its document
origin is opaque even though the URL is this server's; a named origin gets no
grant.

## The desktop half's door

`plugin.js` never dials this server directly. It calls `ctx.rest('/canvas')`
and `ctx.rest('/state')`, which the gateway routes to
`packages/plugin/dashboard/plugin_api.py` (`/api/plugins/<name>/…`). That module
reads the port file above and proxies one loopback GET; it never starts a
socket itself. With no port file, or a health check that fails, `/canvas`
answers `{ok: false, url: null, error}` and the desktop shows an `EmptyState`.


## `GET /state`

```json
{
  "ok": true, "v": 2, "generated_at": "2026-12-04T01:40:03+03:00",
  "swarm": { "id": "20261204_9f3c1a02", "short": "9f3c1a02",
             "parent": "20261204_9f3c1a02", "parent_short": "9f3c1a02" },
  "viewer": { "session": "…", "child": "9f3c1a02", "role": "coordinator",
              "is_coordinator": true, "unread": 3, "last_read": 38 },
  "status": { "members_active": 3, "members_total": 4, "members_pending": 1,
              "head_seq": 47, "message_count": 47 },
  "counts": { "messages": 47, "members": 4, "active": 3, "pending": 1,
              "claims": 2, "notes": 3 },
  "members": [{ "session": "…ab12cd34", "child": "ab12cd34", "role": "agent-java",
                "status": "active", "status_raw": "active", "goal": "Fix collation cast",
                "unread": 0, "last_read": 41, "last_seen_s": 12, "last_seen_ts": 1764800100.0,
                "started_ts": 1764800000.0, "stopped_ts": null, "summary": null }],
  "messages": [{ "seq": 41, "sender": "agent-java ab12cd34", "sender_session": "…",
                 "sender_role": "agent-java", "kind": "finding",
                 "subject": "Collation cast needed", "body": "…",
                 "to": null, "ts": 1764800100.0 }],
  "claims": [{ "item": "Handler.java", "holder": "agent-java ab12cd34", "expires_in": 512 }],
  "notes": [{ "key": "departed:cd34ab12", "preview": "[agent-db] done: …",
              "updated_by": "…cd34ab12", "ts": 1764800200.0 }],
  "pending": [{ "slot_id": 2, "role": "tester", "goal": "verify", "status": "pending", "age_s": 40 }],
  "slots": [ /* every slot, with child_session + claimed_ts + age_s */ ],
  "unread": { "…parent…": 3, "…ab12cd34": 0 },
  "head_seq": 47
}
```

Notes for the UI:

- `messages[].seq` is the bus id — the board's `#seq` jump and the `New` divider
  (`seq > viewer.last_read && sender_session != viewer.session`).
- `members[].status` is the closed set `active | done | departed` (`status_raw`
  keeps the child's own word, e.g. `completed`); planned-but-unspawned lanes
  live in `pending`/`slots`, never in `members`.
- `unread` is per session; `viewer.unread` is this viewer's number.
- A `to` equal to the room's parent session means "addressed to the coordinator".
- There is no token/CTX/cost telemetry in the bus. Do not invent it (see
  `docs/BOARD-UI-SPEC.md` §5).
