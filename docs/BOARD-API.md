# BOARD API — what the desktop half consumes

The plugin owns the socket; the board owns the pixels. Two files matter:

- `packages/plugin/board_server.py` — the server (stdlib, daemon thread, `127.0.0.1`, port 0).
- `packages/plugin/tools.py` / `bus.py` — the data these routes read.

## Starting it

```python
from hermes_plugins.hermes_swarm import board_server
info = board_server.start()      # {"ok", "port", "pid", "token", "canvas_url", "state_url", …}
board_server.stop()
```

The plugin only auto-starts it when `plugins.entries.<plugin>.board_server: true`;
otherwise nothing is listening and no port is published. For browser work:
`python packages/plugin/board_server.py --dev`.

`start()` writes `board_server.json` next to `swarm_bus.db` in the plugin data dir
(`%LOCALAPPDATA%\hermes\plugin-data\swarm-bus\`) atomically — sibling temp file,
fsync, `os.replace` — and `stop()` removes it:

```json
{
  "ok": true, "host": "127.0.0.1", "port": 51873, "pid": 12345,
  "token": "<43-char url-safe secret, fresh per start>",
  "base": "http://127.0.0.1:51873",
  "canvas_url": "http://127.0.0.1:51873/canvas?k=<token>",
  "state_url":  "http://127.0.0.1:51873/state?k=<token>",
  "events_url": "http://127.0.0.1:51873/events?k=<token>",
  "started_at": "2026-12-04T01:40:00+03:00", "version": 2
}
```

**A port file can outlive the process that wrote it.** Before using it, `GET
/health` and compare its `pid` (and, cheaply, its `started_at`) with the file's:
a matching port with a different pid is somebody else's server, and a matching
pid with no answer is a dead one. Do not trust the file alone.

## Security: loopback is reachability, not a boundary

Any page in any browser can scan `127.0.0.1` for open ports, so a random port
authenticates nothing. Three things do:

1. **A per-start token.** Every route (`/state`, `/canvas`, `/health`,
   `/events`) requires it, as `?k=<token>` or `X-Swarm-Token: <token>`; no
   token or a wrong one is `403 {"ok": false, "error": "token required …"}`.
   `secrets.token_urlsafe(32)`, minted in `start()`, published in
   `board_server.json` and in every returned URL, compared with
   `secrets.compare_digest`, dead when the process is.
2. **No CORS, ever.** No `Access-Control-Allow-*` header is sent for any
   origin, `Origin: null` included. A sandboxed frame on another site can send
   the request but cannot read the answer.
3. **No framing.** `/canvas` answers `X-Frame-Options: SAMEORIGIN` and
   `Content-Security-Policy: frame-ancestors 'self'`, so the page cannot be
   clickjacked into a foreign frame.

On top of that the `Host` header must be exactly a loopback name
(`127.0.0.1`, `localhost`, `[::1]`), optionally with one numeric port. A
comma- or whitespace-joined list (`127.0.0.1:51873, evil.com`), a second colon
or a non-numeric port is refused with `403` — that is the DNS-rebinding guard,
parsed with `partition`, not `rsplit`, so a smuggled list has nowhere to hide.

The token rides in the URL, so a `canvas_url`/`state_url` is a credential: do not
paste one into a chat, a log or an issue. It expires with the process; restarting
invalidates every old link.

Read-only by construction: nothing here advances a cursor or writes a row, so
the board can sit open without eating the owner's mail.

## Routes

Every route takes `?k=<token>` (or `X-Swarm-Token`). All responses are
`Cache-Control: no-store`.

| route | body |
|---|---|
| `GET /canvas` | The board page itself — `packages/board/index.html`, served byte-for-byte. `HERMES_SWARM_BOARD_HTML` overrides the path. **Dev/browser surface only**: the desktop half does not embed it (see "The desktop half's door"). The page forwards its own `?k=` to `/state` and `/events`. |
| `GET /state` | JSON below. Query: `swarm=<id-or-suffix>` (default: the viewer's own room — the newest room in the profile is served only for a read that names no `viewer`, i.e. the bare canvas page), `viewer=<session>` (default: room parent). |
| `GET /events` | `text/event-stream`: `retry: 3000`, then one `state` frame (`{ok, v, generated_at, swarm, head, active, members, counts}`) whenever the room's head seq moves, plus a `: ping` comment every 15 s. A change signal, never rows: the page re-reads `/state` on a head change. |
| `GET /health` | `{ok, pid, port, started_at, version}` — no database read. `pid`/`started_at` are what a consumer compares against the port file. |

`/events` builds its counts from the same `bus.status(swarm, sweep_claims=False)`
pass that `/state` uses, so a frame and the page can never quote different
numbers; neither route writes, and the stream holds no write transaction.

`HEAD` is answered on every route (same status, no body). `OPTIONS` is `405`
with `Allow: GET, HEAD` — there is no CORS to preflight.

## The desktop half's door

`plugin.js` never embeds the canvas and never dials this server directly. It
calls `ctx.rest('/state')`, which the gateway routes to
`packages/plugin/dashboard/plugin_api.py` (`/api/plugins/<name>/state`). That
module reads the port file above and makes one loopback GET carrying the
published `?k=` token; it never starts a socket itself. With no port file, a
health check that fails, or a token the server rejects, `/state` answers
`{ok: false, error}` and the desktop shows an `EmptyState`.

`GET /canvas` through the same proxy exists for browser work only; nothing in
`packages/desktop` mounts it in a frame.


## `GET /state`

```json
{
  "ok": true, "v": 2, "generated_at": "2026-12-04T01:40:03+03:00",
  "swarm": { "id": "20261204_9f3c1a02", "short": "9f3c1a02",
             "parent": "20261204_9f3c1a02", "parent_short": "9f3c1a02" },
  "viewer": { "session": "…", "child": "9f3c1a02", "role": "coordinator",
              "is_primary": false, "is_coordinator": true, "unread": 3, "last_read": 38 },
  "status": { "members_active": 3, "members_total": 4, "members_pending": 1,
              "head_seq": 47, "message_count": 47,
              "run_status": "running", "closed": false,
              "closed_at": null, "closed_by": null,
              "stalled": ["…ab12cd34"], "threads": { "total": 2, "items": [] } },
  "counts": { "messages": 47, "members": 4, "active": 3, "pending": 1,
              "claims": 2, "notes": 3 },
  "members": [{ "session": "…ab12cd34", "child": "ab12cd34", "role": "agent-java",
                "name": "agent-java", "kind": "leaf", "status": "active",
                "status_raw": "active", "state": "active",
                "parent_session": "…9f3c1a02", "goal": "Fix collation cast",
                "unread": 0, "last_read": 41, "last_seen_s": 12, "last_seen_ts": 1764800100.0,
                "started_ts": 1764800000.0, "stopped_ts": null, "summary": null,
                "last_tool": "hive_claim", "quiet_s": 12, "stalled": false,
                "channels": "db,jvm" }],
  "messages": [{ "seq": 41, "sender": "agent-java ab12cd34", "sender_session": "…",
                 "sender_role": "agent-java", "kind": "finding",
                 "subject": "Collation cast needed", "body": "…",
                 "to": null, "ts": 1764800100.0, "channel": "db" }],
  "claims": [{ "item": "Handler.java", "holder": "…ab12cd34",
               "holder_label": "agent-java", "expires_in": 512 }],
  "notes": [{ "key": "departed:cd34ab12", "preview": "[agent-db] done: …",
              "updated_by": "…cd34ab12", "ts": 1764800200.0 }],
  "pending": [{ "slot_id": 2, "role": "tester", "goal": "verify", "status": "pending", "age_s": 40 }],
  "slots": [ /* the pending plan only, capped at 20 (SLOT_CAP): slot_id, role, role_kind,
               goal, brief, status, child_session, created_ts, claimed_ts, age_s */ ],
  "unread": { "…parent…": 3, "…ab12cd34": 0 },
  "head_seq": 47
}
```

`v` is `board_server.API_VERSION`; `packages/plugin/tests/test_versions.py`
fails if this document and the server disagree.

Notes for the UI:

- `messages[].seq` is the bus id — the board's `#seq` jump and the `New` divider
  (`seq > viewer.last_read && sender_session != viewer.session`). `channel` is
  the message's topic (`main` when nobody named one).
- `members[].status` is the closed set `active | done | departed` (`status_raw`
  keeps the child's own word, e.g. `completed`); planned-but-unspawned lanes
  live in `pending`/`slots`, never in `members`.
- `members[].channels` is the member's subscription as stored (`*`, or `a,b`);
  it is what the member planned to follow, not a filter applied to its mail.
- `members[].last_read` is the furthest seq that member has read across its
  channel cursors (`MAX(last_read)`), so a filtered inbox read still moves it.
- `claims[].holder` is the holder's session id — a rename cannot orphan a
  claim — and `holder_label` is that session rendered as its lane name from the
  roster.
- `slots` is the **pending** plan only, capped at 20; `status.threads` is the
  derived plan (`{total, items}`), `status.stalled` names the active lanes that
  have neither run a tool nor posted for 420 s.
- `status.closed` is a stamp somebody wrote (`hive_close`), not an inference:
  `closed_at`/`closed_by` name when and who, and `run_status` is then
  `closed`. While open, `run_status` falls out of the room (`empty` / `idle` /
  `running` / `done`). A closed room keeps its history and still accepts a
  post-mortem post; it just refuses new members and wakes nobody.
- `members[].state` is the **lifecycle** the roster actually holds:
  `active | idle | sleeping | retired` (`docs/ARCHITECTURE.md` §Lifecycle). Draw
  who is running, asleep or gone from this; `status` is only the coarse
  active/done/departed bucket.
- `members[].parent_session` is the session that spawned this member — the
  lineage edge. The room's parent has none; a peer's child points at the peer,
  which is how a leaf is drawn one rank below its own parent rather than beside
  it.
- `viewer.is_primary` is true only when the viewer **is** the room's parent
  session (then `viewer.role` is `primary`); otherwise it is the member's own
  role. `viewer.is_coordinator` is the separate elected flag — false for the
  primary even though the primary outranks the coordinator.
- `unread` is per session; `viewer.unread` is this viewer's number.
- A read that resolves to no room is a 200 with `{ok: false, v, generated_at,
  error, swarms: []}` and an `error` that says whose answer it is — "no swarm
  room in this session yet" for a request that named a `viewer`, "…in this
  profile yet" for the bare canvas. It is not a transport error.
- A `to` equal to the room's parent session means "addressed to the coordinator".
- There is no token/CTX/cost telemetry in the bus. Do not invent it here (see
  `docs/BOARD-UI-SPEC.md` §5); the plugin's `/telemetry` route reads Hermes'
  own `session_model_usage` beside this payload, not inside it.
