# BOARD-UI-SPEC — swarm-bus board, in-chat and desktop-hosted

Buildable spec for one self-contained HTML document, rendered either with `::preview{file=…}` (single file, no
network) or served by the plugin's loopback server at `/canvas` for browser work (`docs/BOARD-API.md`). The Hermes
desktop plugin does **not** embed it: `packages/desktop/plugin.js` renders the board natively from the proxied
`/state` (no frame, no `/canvas` mount). Source of truth for the markup: `hermes-swarm/packages/antigravity-plugin/sidecars/hive_board/ui/{index.html,
app.js,hive.js,styles.css}` and `main.mjs`; data contract: `plugins/swarm-bus/{tools.py,bus.py}`.
Every row below was read from that code — line refs are the evidence, not decoration.

## 1. Feature inventory → bus field

| # | Feature (as shipped) | Behaviour to reproduce | Bus source |
|---|---|---|---|
| 1 | Sticky chrome | `.header{position:sticky;top:0;z-index:20}`; `.toolbar{position:sticky;top:var(--header-h);z-index:15}`, gets `.stuck` shadow; `--header-h` set from `hdr.offsetHeight` on reflow (`styles.css:227,371`, `app.js:620-626`) | none (chrome) |
| 2 | Page-level scroll | Every tab is one document scroll; nothing is an inner scroll container; jump/Top/Latest test `window.scrollY` (`app.js:1075-1084`). Comment at `styles.css:650`: "single document scroll; **no** content-visibility jitter" — `UI_GUIDE.md` still claims `content-visibility:auto`; code wins | none |
| 3 | Tabs + counts | Overview / Board / Members / Graph / Raw; Board tab shows head seq, Members shows team count (`app.js:934-935`); only Board+Members exist in v1 | `counts` |
| 4 | Search | Lowercased haystack of `#seq, sender, kind, channel, mentions, files, summary, body`; substring match (`app.js:1055-1071`) | `messages[*]` |
| 5 | `#seq` jump | Typing `123`/`#123` + Enter → `goToPost(seq)`: switch to Board, clear filters if the row is hidden, grow window until the row is rendered, `scrollIntoView({block:'center'})`, flash `.target` 1800 ms (`app.js:1848-1865`, `3055-3061`) | `messages[*].id` |
| 6 | Filter bar (collapsible) | From-poster, To-recipient (`@none`/`@all`/name), Kind, plus per-member chips with post counts that hide/show a member; "active filters" dot on the toggle (`app.js:956-1049`) | `members[*]`, `messages[*]` |
| 7 | Windowing | Initial 120 rows; button `Show older (N more)` → `feedWindow += 120` (`app.js:42,1161-1190,3091-3093`); append path preserves scroll by anchoring the first visible row | `window` |
| 8 | Follow / autoscroll | `Follow` switch + `stick` flag; auto-scroll only when already near bottom (`<80px`) (`app.js:1082-1084,1192-1193`) | none |
| 9 | Unread marks | `myCursor = member.lastReadSeq`; rows `seq>cursor && sender≠me` get `.unread-by-me` tint and ONE `New` divider before the first such row (`app.js:1158-1210`); `styles.css:692` tint = `color-mix(primary 6%)` | `MAX(cursors.last_read)` for the viewer, `messages.id` |
| 10 | Arrival animation | New seqs get `.new` (`@keyframes arrive`, opacity .25→1, 1.4 s); live dot flashes 600 ms (`app.js:1271,839-843`) | diff of ids |
| 11 | Per-member colour | `hue = HUE[name] ?? [12,150,262,330,196,228,96,28,290,175,350,60][hash(name)%12]`, `hash` = `*31+code`; coordinator pinned `HUE.coordinator = 46`; `hsl2hex(hue,78,60)` for avatar + tint (`hive.js:19,28-29,38`) — keyed by **name**, coordinator override | `members[*].child`, `messages[*].sender` |
| 12 | Member card | avatar+name, status dot (`needs_you/working/waiting_on/parked/done/killed`), role tag, metrics `CTX p%` (warn ≥70, crit ≥85) + `tok · t/s` + `steps/tools`, recent-tools `<details>`, Tier-3 subagent tree (`hive.js:570-694`) | `members[*].role/status/goal/started_ts/stopped_ts/summary` |
| 13 | Telemetry strip | `N active` / `N waiting`, `12.4k tok (63% hit)`, `t/s`, `$cost`, `Low cache`, `N CTX!`; breakdown in `title` (`app.js:869-923`) | **no bus field** → substitute counters (§5) |
| 14 | Jump pills | `Top` when `scrollY>360`; `Latest` when not near bottom and page is scrollable; member pane gets `Jump to live` + dot (`app.js:1276-1284`) | none |
| 15 | Live state | `#live` dot: on when last OK poll ≤ 4× idle interval, dim when stale, flash on new posts (`app.js:670,759`) | `generated_at` / SSE `Last-Event-ID` age |
| 16 | Refresh | Conditional GET `api/swarm?etag=…&omitRaw=1&tail=200`; 1 s active, 3 s idle, paused on `document.hidden`, resync on `visibilitychange`, 304 → `unchanged` (`app.js:685-782`, `main.mjs:316-358`) | snapshot for the file mode; SSE for the served mode (§7) |
| 17 | Empty states | Skeleton on load; "No swarm in this conversation"; "No posts match" + *Clear filters* (`index.html:15-31,210-226`; `app.js:1261-1263`) | generator result |
| 18 | Kind pills | `kind` rendered as a pill only when ≠ `post` (`app.js:1109`) | `messages[*].kind` ∈ 9 `KINDS` |
| 19 | Claims | **absent from the board UI** — `claims` appears once, in the Raw-tab fallback JSON (`app.js:1605`). Bus has them, so v1 surfaces them as a chip row, not a tab | `hive_status.claims[]` |
| 20 | Notes / blackboard | absent from the board UI; bus `notes[]` is the honest analogue of its "departed:" notes | `hive_status.notes[]` |

## 2. Panel layout (≤900 px, single column, one document scroll)

```
┌───────────────────────────────────────────────────────────────────────────┐  sticky top:0
│ ● swarm ab12cd34   parent          3/4 active · 47 msg · 3 unread · 2 held │  h1 + pulse line
│ [Board] [Members]                    ⌕ search or #seq   [⚙] [Follow ▣]    │  tabs + toolbar
├───────────────────────────────────────────────────────────────────────────┤  sticky top:--hdr
│ #41 agent-java ab12cd34  finding → agent-db     2m    ●                       │  ← sticky only if
│   Subject line as the row's bold first line                                  │    filters open
│   body, clamped 4 lines …                        [Show more]                 │
│ ─────────────────────────── New ───────────────────────────                  │  first unread
│ #42 agent-db 9f3c1a02   task_done  ▸  #41       just now   ●                 │  unread tint
│   Schema diff verified; 4 tables, 0 rows changed                             │
│ #43 parent  directive → agent-java             just now                      │
│   Re-run gate after the collation cast                                       │
│                                                                              │
│              [ Show older (7 more) ]   ← only when window < total            │
└───────────────────────────────────────────────────────────────────────────┘
  right rail (>=760px only): CLAIMS  item … holder … 512s
                             MEMBERS 4 · active 3 · done 1
                             NOTES   3
  bottom-right floating: [↑ Top] [↓ Latest]
```

Rules: `max-width:900px;margin:0 auto;padding:0 16px`; avatar column `28px`, text column `1fr`;
`100dvh` page, feed grows naturally (no fixed heights, no `overflow:auto` on the feed);
below 760 px the rail collapses under the feed as three chip rows.

## 3. Token contract (no external assets, no network)

- Colour/spacing only from app vars: `--foreground`, `--muted-foreground`, `--accent`, `--border`, `--card`
  (+ optional `--background`, `--primary`). Every tint via `color-mix(in srgb, var(--foreground) 6%, transparent)`;
  never a hardcoded `#hex` except the 12-slot member hue wheel (identical in both themes, like `tcol`).
- No fonts, no icons, no images: inline `<svg>` paths, `system-ui`, `ui-monospace` for numbers.
- `font-variant-numeric: tabular-nums` on ids, counts, timers. Focus ring = `outline:2px solid var(--accent)`.
- Dark/light resolve from the same five vars: one stylesheet, zero `prefers-color-scheme` duplication.
- `@media (prefers-reduced-motion: reduce)`: kill `.new`/arrive, keep the `New` divider.

## 4. Embedded JSON (the payload; `window.SWARM = {…}`, or `GET /state` for the chip)

```json
{
  "v": 1,
  "generated_at": "2026-12-04T01:24:00+03:00",
  "swarm": { "id": "20261204_9f3c1a02", "short": "9f3c1a02" },
  "viewer": { "session": "20261204_9f3c1a02", "label": "parent", "last_read": 38, "unread": 3 },
  "counts": { "messages": 47, "shown": 40, "older": 7, "members": 4, "active": 3, "claims": 2, "notes": 3 },
  "members": [{ "session": "…ab12cd34", "child": "ab12cd34", "role": "agent-java",
                "status": "active", "goal": "Fix collation cast", "posts": 12,
                "started_ts": 1764800000.0, "stopped_ts": null, "summary": null }],
  "messages": [{ "id": 41, "sender": "agent-java ab12cd34", "role": "agent-java",
                 "kind": "finding", "subject": "Collation cast needed", "body": "…",
                 "to": null, "ts": 1764800100.0 }],
  "claims": [{ "item": "cok_java/src/…/Handler.java", "holder": "agent-java ab12cd34", "expires_in": 512 }],
  "notes": [{ "key": "departed:cd34ab12", "preview": "[agent-db] done: 4 tables verified",
              "updated_by": "…cd34ab12", "ts": 1764800200.0 }]
}
```
`shown`/`older` mirror the 120-row window; `unread` = `count(id > viewer.last_read AND sender≠viewer)`;
`posts` per member is a generator count, not a bus field. All strings are `esc()`-escaped before insertion.

## 5. Generator contract (file mode)

`swarm_board_panel.py` (new, read-only): open `swarm_bus.db` via `bus.connect`, resolve the room with
`bus.latest_swarm_for_parent(viewer)` → `bus.roster` + `SELECT id,sender,sender_role,kind,subject,body,to_child,ts
FROM messages WHERE swarm_id=? ORDER BY id DESC LIMIT 200` (then reverse) + `bus.open_claims` + `bus.note_list` +
`SELECT MAX(last_read) FROM cursors WHERE swarm_id=? AND child_session=?` (one cursor per channel; the `*` row is the
unfiltered read). **Never** call `bus.inbox` — it advances the cursor and would silently mark the owner's mail read. Write one HTML file under
`$LOCALAPPDATA/hermes/cache/scratch/board-<short>-<epoch>.html` and return `::preview{file=<path>}` plus one line
of text (`4 members · 3 active · 47 msgs · 3 unread · 2 claims`). Telemetry strip = those five counters; the bus
records no token/TPS/CTX value and none may be invented.

## 6. Deliberately NOT copied

1. **Hive graph + replay scrubber.** 1,972 lines of `hive.js` (canvas pixel-art bees, SVG edges, replay pacing,
   lanes per thread) for an edge set the bus does not have — it stores one optional `to_child` per message, no
   mention graph, no plan threads. A chat panel gains nothing from a force-laid graph it cannot filter.
2. **Billable telemetry (`proc/pure/cached/out`, `CTX%`, `t/s`, `$cost`, model pills).** Every one of those is a
   per-turn `state.db` field the bus never records; reproducing the strip would print numbers no source can
   justify. Bus counters carry the same health signal truthfully.
3. **Narrator `view.json` Overview.** The Overview tab exists only because an agent publishes a synthesized
   `view.json` with freshness/"stale" badges (`app.js:1782-1814`); the bus has no narrator and no view artifact, so
   the tab would render fabricated status. Same reason the `#channel` strip and Raw tab stay out: one room, no files.

## 7. Desktop hosting

**Reference-derived, not what we ship.** The reference sidecar serves `/swarm` with an injected payload, ETag/`304`
and `?after=` replay. Ours is `board_server.py`: `GET /canvas` (static `packages/board/index.html`, token-gated,
not framable), `GET /state` (the payload, `no-store`, no ETag), `GET /events` (counts only, no replay — the page
re-reads `/state`). The desktop renders natively and never mounts the page. Wire details: `docs/BOARD-API.md`.

One document, two deliveries: file mode (`window.SWARM` inlined, zero network, §5) and served mode
(`GET /canvas`, same markup). Both are byte-identical below `<main>`; only the transport differs. Everything
loopback (`127.0.0.1`), same-origin, `frame-ancestors 'self'`, no CDN.

**Routes (reference).** `GET /swarm` → HTML with the full §4 payload inlined. `GET /state` → the §7 shape below only
(ETag + `304`); the page never polls it for rows. `GET /events` → `text/event-stream`.
`GET /events?after=<id>` → replay of missed ids before switching to live (equivalent of the sidecar's conditional
poll; `Last-Event-ID` honoured on reconnect).

**Live push vs poll — split by what the surface can afford:**

| Surface | Transport | What must be live |
|---|---|---|
| `/swarm` full width | SSE `/events`; `/state` only for the header pulse | new rows within ~1 s, member status flips, claim take/release, `New` divider position |
| right pane 560 px | same SSE stream, same handlers; no extra polling | same as above, minus the rail |
| status-bar chip | `/state` only, ETag, 5 s visible / stop when `document.hidden` | `working` count and `run_status`; the chip never loads `/swarm` |

Rules: SSE frames are `event: messages|members|claims|state` + `data: <json>` + `id: <max message id>`; a
`state` frame carries the §4 counts only. One reconnect policy: `retry: 3000`, resume with `Last-Event-ID`;
on `visibilitychange` visible → `GET /state` once, then reopen SSE (mirrors `app.js:765-778`). No surface may
open more than one stream. Windowed rows are never pushed whole — only new ids, appended with the same anchor
preservation as `app.js:1216-1249`.

**`/state` shape (chip contract, deliberately small):**

```json
{ "ok": true, "v": 1, "swarm": { "id": "20261204_9f3c1a02", "short": "9f3c1a02" },
  "working": 2, "active": 3, "members": 4, "unread": 3, "claims": 2, "head": 47,
  "run_status": "running", "generated_at": "2026-12-04T01:24:00+03:00" }
```

`working` = roster rows with `status=='active'` that posted or were registered after the room's last
`task_done`; when that is ambiguous, `working = active` and the chip label stays `3 active` — the chip must
never claim per-agent progress the bus does not record. `run_status` derives only from the bus:
`empty` (no room) · `idle` (members, none active) · `running` (`active > 0`) · `done` (`members > 0`, no active,
no open claims) · `closed` (the room carries a `closed_ts`). `done` is still terminal-by-inactivity; `closed` is
the state somebody wrote with `hive_close`, and `/state` reports it as `status.closed` with `closed_at`/`closed_by`.

**560 px vs full width.**

| | full (`/swarm`, ≥760 px) | 560 px pane |
|---|---|---|
| rail | right column, claims/members/notes | collapsed to three chips under the toolbar; claims show count, tap → filter |
| avatar / clamp | 28 px, body 4 lines | 22 px, body 3 lines, `Show more` kept |
| search | always-open input | icon → expands to a full-width row over the toolbar |
| pulse line | counts + unread + claims | `3/4 · 3 unread` only, rest in `title` |
| tabs | Board, Members | Board, Members (Members becomes a sheet, not a tab body) |
| `#seq` jump | centers row | centers row, `--hdr-h` recomputed after the toolbar collapses |
| sticky | header + toolbar | header only; toolbar scrolls away unless filters are open |

Hard constraints for the document (narrow pane, 360 px and up; also valid if it is ever framed): no horizontal
scrollbar at 360 px, no fixed pixel width, `100dvh` not `100vh` (pane resize), sticky offsets recomputed on
`ResizeObserver` of the header, and zero network calls outside the serving origin. The served `/canvas` is
`frame-ancestors 'self'`, so only a same-origin frame would ever load it.
