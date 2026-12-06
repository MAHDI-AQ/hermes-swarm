# BOARD API — what the desktop half consumes

The gateway is the socket; the board owns the pixels. Three files matter:

- `packages/plugin/dashboard/plugin_api.py` — the routes, mounted by Hermes at
  `/api/plugins/hermes-swarm/…`.
- `packages/plugin/board_state.py` — the payload those routes return.
- `packages/plugin/bus.py` — the store they read.

## Where it lives

The plugin opens **no port of its own**. It used to run a second loopback
listener with a per-start token, a port file and an idle timer; the gateway is
already an authenticated HTTP surface bound to the profile, so a second one was
another thing to secure, reap and explain for the same document. Everything
below is relative to `/api/plugins/hermes-swarm`.

Nothing needs starting, configuring or granting: enable the plugin, open a chat
that has a swarm, and the pane reads its room.

## Security

1. **The gateway's own authentication.** The pane reaches these routes the way
   it reaches anything else in Hermes. There is no anonymous listener on the
   machine to scan for.
2. **A scoped read.** `/state?swarm=<other room>` is refused unless the viewer
   is that room's primary and says `owner=1`. A viewer with no room gets
   `ok:false` — never a fall-through to somebody else's board.
3. **An owner-only write door.** `POST /say|/release|/retire|/close` act as the
   room's primary (rate-limited, audited). A member session is refused by name.
4. **Read-only by construction.** The store is opened
   `file:…?mode=ro`; no route advances a cursor or writes a row, so a board left
   open never eats the owner's mail.

`/transcript` reads Hermes' own `state.db`, so it answers only the room's parent
session, hides tool rows unless `include_tools=true`, and caps the whole answer
at `max_bytes`. `/telemetry` reads `session_model_usage` for the room's sessions
and never invents a context-window figure Hermes does not store.

## Routes

| route | body |
|---|---|
| `GET /state` | The board: JSON below. Query `viewer=<session>` (the composer's session; without it the newest room is served, which is only right for a bare page), `swarm=<id-or-suffix>` (scoped, see above), `owner=1`. |
| `GET /canvas` | `{ok, url, state_url, events_url, version}` — where the same board lives as one HTML page, built from the request's own base URL. The desktop hands `url` to `openExternal`. |
| `GET /canvas.html` | `packages/board/index.html`, served byte-for-byte on the same origin. The page derives its own base path and reads `/state` and `/events` relative to it. |
| `GET /events` | `text/event-stream`: `retry: 3000`, then one `state` frame (`{ok, v, generated_at, swarm, head, active, members, counts}`) whenever the room's head seq moves, plus a `: ping` comment every 15 s. A change signal, never rows. A host that cannot stream answers `{ok:false, error: "…poll /state"}` and the pane polls. |
| `GET /transcript` | One lane's conversation, owner only (see above). |
| `GET /telemetry` | Token economy for the room, joined to `session_model_usage`. |
| `POST /say` | `{viewer, to, kind, body}` — the owner speaks into the room as its primary. |
| `POST /release`, `/retire`, `/close` | The panel's other owner actions; `/close` keeps the verdict gate. |

`/events` builds its counts from the same `bus.status(swarm, sweep_claims=False)`
pass that `/state` uses, so a frame and the page can never quote different
numbers; neither route writes.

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

`v` is `board_state.API_VERSION`; `packages/plugin/tests/test_versions.py`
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
