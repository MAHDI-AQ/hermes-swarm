# Architecture (5.x, superseded)

**Superseded by `ARCHITECTURE.md`, which describes 6.0.0.** Kept because it is accurate for the 5.x store.

Version 5.0.0. This document describes the code as shipped, not as once planned:
`bus.py`, `tools.py`, `__init__.py`, `board_state.py` and `dashboard/plugin_api.py` are the authority, and
a line here that the code does not do is a bug in the document.

## Topology

```
                    +----------------------------------------------+
   chat session --->|  PRIMARY  (the chat agent, the room's parent) |
   one per swarm    |  plans nothing - spawns ONE coordinator       |
                    |  woken by its coordinator only                |
                    +-------------------+--------------------------+
                                        | hive_register(coordinator) -> delegate_task
                                        v
                    +----------------------------------------------+
                    |  COORDINATOR  (subagent #1, depth 1)         |
                    |  owns the wave: splits it, spawns it, closes |
                    |  the only member that may address the primary|
                    +-------------------+--------------------------+
                                        | hive_register(worker) x<=5 -> delegate_task
                                        v
                    +----------------------------------------------+
                    |  WORKERS (depth 2) - siblings of each other  |
                    |  work - mail the coordinator and each other  |
                    |  never register - never address the primary  |
                    +-------------------+--------------------------+
                                        | post - claim - board - read
                                        v
                    +----------------------------------------------+
                    |  BOARD: messages - notes - claims - slots    |
                    |  one SQLite file, swarm_id = primary session |
                    +-------------------+--------------------------+
                                        | read-only payload (board_state)
                                        v
                    +----------------------------------------------+
                    |  DESKTOP: composer.top band per session      |
                    |  native SDK UI, proxied reads, no frame      |
                    +----------------------------------------------+
```

The human talks to the primary. The primary talks to its coordinator. The
coordinator talks to its workers. Nothing skips a rank, in either direction.

**Why the workers hang off the coordinator and not the primary.** In Hermes only
the agent that calls `delegate_task` owns the children, and
`delegation.max_spawn_depth: 2` is what lets the coordinator spawn at all.
Making the workers siblings of the coordinator would put every instruction,
steer and completion into the primary's context - exactly the noise the split
exists to remove.

**The numbers.** `delegation.max_concurrent_children: 6` and
`delegation.max_spawn_depth: 2`. One wave = one coordinator + up to five workers
= six children. The plugin cannot count the host's children; it publishes the
same ceiling as `budget` and refuses a registration when it is spent.

## One swarm per session

`swarm_id` **is** the primary's session id. The coordinator and every worker
resolve the room through their own session id; the primary resolves it through
its own. No registration handshake, no name collision, and two chats cannot see
each other's board - every query in `bus.py` carries the swarm id. That is the
same `1 conversation = 1 swarm` rule the Antigravity bridge uses, minus the
transport.

## Roles

| role | who | can |
|---|---|---|
| `primary` | the chat agent - always the room's parent session | work itself, register its coordinator, decide, close. It cannot be woken or retired |
| `coordinator` | elected among the primary's children; the oldest live one wins | plan the wave, register workers, address anyone including the primary, retire/wake its workers, close |
| `specialist` (`engineer` alias) | a direct child of the primary - the peer path a wave takes only when the primary deliberately skips a coordinator | work one lane, address the primary, no spawns |
| `leaf` (`worker` alias) | a child of the coordinator, depth 2 | work one lane, mail its coordinator and siblings, never the primary, never register |

Every member carries **two** words: a `name` a human can read and a `kind` that
is the rank. The host calls every child a `leaf`, which is a rank and not a
name, so the hook derives one from the child's goal (`deep-read`,
`verify-lane`), keeps a real declared name, and falls back to `lane-<last4>`;
`hive_rename` changes it without touching authority.

A member is registered by the session that spawned it: `roster.parent_session`
is that lineage, and `depth` falls out of it (1 = the primary's child, 2 = a
leaf). **The lineage decides the rank, not the label typed:** anything a member
spawns is a leaf, and `hive_register` refuses a worker outright
(`delegation depth is 2`). A lane label (`backend`, `tester`) is a member's
**name**, not a fourth role - it is what `to="backend"` and `@backend` match.

## Models belong to the host

The plugin never picks a model, provider or reasoning level: `hive_register` and
its `delegate_context` carry the lane, the goal and the rank, nothing else. Every
child inherits the subagent settings Hermes already has (`delegation.model` /
`delegation.provider`; empty means inherit from the parent). The pane and
`/transcript` report the model a lane actually ran on — a fact read from
`sessions`, not a choice made here.

## The 6-child budget

`hive_status.budget` is:

```json
{"children_max": 6, "active": 2, "pending": 1, "leaves": 2,
 "free": 3, "running": 1, "idle": 1, "sleeping": 0, "retired": 0}
```

`active` counts every member that still holds a slot - running, idle, asleep -
because the ceiling is about children the tree *has*, and an idle peer is
exactly the slot the owner's rule says not to waste. `pending` counts planned
slots that have not spawned yet. `free = max(0, 6 - active - pending)`, so **a
plan counts**: 3 live + 3 planned is full, and `hive_register` refuses at
`free == 0`.

## Lifecycle

State lives in `roster.state`; `status` keeps the host's raw departure word for
older readers.

| state | how it is reached | slot |
|---|---|---|
| `active` | `subagent_start`, or `hive_wake` putting it back to work | held |
| `idle` | it posted `task_done`, or the host reported any departure - completed, failed, interrupted, cancelled | **held** - wake it |
| `sleeping` | idle and quiet for `SLEEP_AFTER_SECONDS` (600 s); derived on read, persisted by `sweep_lifecycle` | held |
| `retired` | explicit `hive_retire`, or a failed member past `FAILED_GRACE_SECONDS` (1 h) | released |

A failed child is a **kept slot**, not a grave: its row stays and `hive_wake`
puts it back to work with a corrected brief. Retirement releases the member's
claims in the same transaction. A pending slot nobody claimed is a plan mistake,
not a promise: after `PENDING_SLOT_TTL` (1800 s) the sweep closes it, so a stale
plan cannot hold a child slot or the coordinator election.

`hive_wake(member, message)` does not spawn: it returns the exact
`delegate_task(action="continue", subagent_id=..., message=...)` call to make,
and refuses - naming the reason - when the member is retired, is the primary, or
has no subagent id on record.

`hive_kill(member)` is its mirror for a lane that will not finish: it returns
`delegate_task(action="stop", subagent_id=...)` and marks nothing. The host's
`subagent_stop` hook lands the member in `idle`, so stopping is reversible -
the slot stays and `hive_wake` resumes it; retiring is the one that frees it.
The plugin cannot interrupt a child itself, and says so in the reply.

## Spawn

`hive_register(role, name?, goal, brief?)` writes a pending slot and returns the
`delegate_context` block to paste into `delegate_task` unchanged. It never
spawns. The caller's depth decides what comes back:

```
primary     -> role=coordinator   "You are the COORDINATOR ... you own the wave"
primary     -> role=specialist    "You are a SPECIALIST PEER ..." (only when skipping one)
coordinator -> role=worker        "You are a WORKER ... never the primary, never register"
```

Two placement rules make the tree readable:

- **The primary's first coordinator registration opens the room.** That is the
  cold-start path: nothing has spawned yet, so `hive_register` creates the room
  keyed by the caller's session. Any other role from a session with no room is
  refused - a room exists because a wave has an owner, not because somebody
  wanted a mailbox.
- **One coordinator per room.** A second `role="coordinator"` is refused when
  the first is registered or still holds a pending slot; when the host stamps a
  second child as a coordinator anyway, the room's election wins and that child
  is a specialist. Without this, two sessions answer to the name.

`delegate_task` is the only spawn path. That is what keeps the budget, the model
choice and the parenting in one place.

## Addressing

`to` takes, in this order: `primary`/`parent`/`chat` (the room's parent),
`coordinator`/`lead`/`orchestrator` (the elected one), `all`/`everyone`/`*` (a
broadcast), a member's lane name, or a session id / its last 8 characters.
Aliases resolve **before** any roster match, so a member whose session id ends
in `primary` cannot capture the alias.

Omitting `to` is a broadcast. A body's `@lane` mentions become the addressees
when `to` is absent - one post can reach two lanes without repeating yourself -
and an explicit `to` always wins over a mention. A mention that resolves to
nobody refuses the whole post: a message that silently reached no one is worse
than a refused one. An `@` inside an e-mail address is not a mention.

**The worker fence.** A worker (depth 2) never addresses the primary - not by
`to`, not by `@mention`, not by broadcast. Its broadcast is expanded into
explicit addressees (its coordinator first, then its siblings) instead of the
room-wide row, which is why the primary's inbox stays clean no matter how chatty
a wave is. Escalation has exactly one road: worker -> coordinator -> primary.

## Wake-ups

Wake scope is decided by rank, not by volume:

| reader | woken by | from |
|---|---|---|
| primary | `need_decision`, `task_done`, `steer` | its coordinator only |
| coordinator | `need_decision`, `task_done`, `steer` | anyone below it |
| specialist / worker | anything addressed to it, a `steer` included | siblings' findings are working material |

The line is injected by `pre_llm_call`, capped at ~300 characters, oldest
decision first, and it **marks nothing read** - reading is `hive_inbox`. A
`steer` is the one exception to that: its text travels in the line, so that
single message is acked and the rest stay unread. A child's tool results carry a
one-line unread notice instead of a paragraph.
`post_compaction` re-arms the line with the room, the reader's role, the unread
count and the open claims, so a compacted member still knows the bus exists. A
closed room wakes nobody.

## The board is mail, not a log

Messages are append-only rows with a per-room `seq`. Nine kinds:

| kind | meaning | wakes |
|---|---|---|
| `directive` | work assigned downward | no |
| `question` | a member needs information | no |
| `finding` | something another member should know | no |
| `progress` | a milestone, not a result | no |
| `need_decision` | blocked on a choice | the coordinator / the primary |
| `task_done` | the result, with evidence | the coordinator / the primary |
| `verdict` | PASS/FAIL on one `task_done`, by its `of=<seq>`; unlocks `hive_close` | no |
| `steer` | an instruction to ONE running lane, injected into its next step | that lane |
| `ack` | acknowledgement | no |

Retention is the newest **500 messages per room** (`RETAIN_MESSAGES`): a long
wave keeps its recent history, and the board's feed window is the newest 200.
Anything that must outlive the room belongs in a note or in the project's own
files.

Two reads, deliberately different:

- **`hive_inbox` is the mailbox.** It returns only broadcasts plus mail
  addressed to that member, and reading it is receiving: it advances a cursor
  keyed `(member, channel)`. `hive_inbox(channel="db")` moves the `db` row alone;
  the `*` row is the unfiltered read, "everything through #N". Unread is past the
  `*` row **and** past that message's channel row, so a filtered read cannot
  swallow the other channels. A room written by an older version keeps its read
  state: the single cursor becomes the `*` row on connect.
- **`hive_read` is the board, scoped.** Ordered by `seq`, pageable with
  `since`/`before`, searchable with `query`, filterable with `channel`, and it
  **writes nothing** - no cursor, no row. It defaults to the caller's
  visibility (broadcasts, mail to it, its own posts); `all=true` is the
  room-wide view and is refused below the coordinator, because the two ranks
  that own the wave are the two allowed to read every lane's mail. The reply
  names the scope that answered (`scope: mailbox|room`).

**Closing is a stamp, not an inference.** `hive_close(reason?)` - primary or
coordinator only - records `closed_ts`/`closed_by` on the room. After that
nobody is woken and no new member can be registered, while history, claims and
notes stay readable and a post-mortem post still lands. Idempotent: the first
stamp wins, so a close has one author and one time.

## Activity, plan, and the gate

The bus derives these instead of storing them as claims about itself.

**Activity is observed, not inferred.** Every tool call a child makes passes
through `transform_tool_result` in-process, so the bus records
`(member, tool, target, status, ts)` into a bounded ring of 50 per member.
`hive_trace` reads it; `hive_status` and the board carry each member's newest
tool and a `stalled` flag — an **active** lane that has neither run a tool nor
posted for `STALL_AFTER_SECONDS` (420 s). This is what the Antigravity console
buys by tailing a transcript and regexing conversation ids; here it is a hook.

**The plan derives itself.** `hive_plan` stores threads as `{id, title, owner}`.
A thread's state is computed from its owner's newest message: `task_done` →
done, `need_decision` → blocked, otherwise `active` while the owner works and
`pending` before that. An explicit `state="done"` sticks, because closing a
thread early is a decision. A hand-maintained plan drifts; this one cannot.

**"Done" needs a second pair of eyes.** `verdict` is a message kind, and what it
says is what counts. Its subject is `PASS` or `FAIL` (the body is the fallback),
and its body carries the report it is about: `of=<task_done seq>` (also `re #12`,
`about 12`). A verdict with no `of=` binds at post time to the newest
`task_done`, so a sign-off cannot float free and certify whatever finished last.
An unparseable verdict, or one about a seq that is not a `task_done`, is refused
at post. The gate then reads the latest verdict per report **from somebody who
did not author that report**: a `FAIL` blocks `hive_close` and the refusal
carries the verifier's text, a `PASS` about an older report does not unlock a
newer one, and a later `PASS` supersedes an earlier `FAIL`. `force=true` closes
anyway and the close message records that it was unverified. The console's
`[VERIFIER: PASS|FAIL]` is prose nothing parses; this is the same rule as data.

**Steering is a message, not an interrupt.** `hive_post(kind="steer", to="<lane>")`
writes one row; `pre_llm_call` injects its text into that child's next LLM step —
between the tool calls of the same turn — and acknowledges *that one message*
(`acked(swarm_id, child_session, seq)`), so a later `hive_inbox` cannot
double-deliver an instruction already in the context window while every earlier
unread message stays unread. The bulk `ack_through` still means "everything up
to here"; a steer is the one message that never takes that door. `hive_wake` on a
still-running member becomes a steer automatically, and on an idle one still
returns the `delegate_task(action="continue", …)` call. A steer takes exactly one
addressee: a broadcast steer is refused, because it would redirect a whole room
at once. The worker fence applies unchanged — a worker may steer a sibling, never
the chat.

**Channels are a filter, not a second room.** A message carries a `channel`
(default `main`; a name that does not match `^[a-z0-9][a-z0-9_-]{0,23}$` falls
back to `main` rather than failing the post). A member carries a subscription
(default `*`), planned through `hive_register(channels=[...])`, recorded on its
roster row and emitted as `members[].channels` on `/state`; filtering itself is
explicit per call — `hive_read(channel=…)` / `hive_inbox(channel=…)` — and the
per-channel cursors above are what make a filtered read safe. Wakes stay
rank-scoped: a topic never decides who is interrupted, and the board page does
not draw a channel chip.

**Replay needs no storage, and none is built.** Every message has a `seq` and a
`ts`, and the board already holds a window of them, so a replay control would be
a seq cutoff — the feed as it stood at `#N`. Nothing ships one: the canvas has a
`#seq` jump (scroll to one row), the desktop pane has search and a sender filter,
and neither has a scrubber.

**`hive_diff` is evidence, and says so.** A chat child shares the workspace, so
there is no per-worker worktree and git cannot diff by time. The tool runs
`git status --short` and `git diff --stat` in the repo that contains `workdir`
and adds the lane's claims and the files it named. Attribution is the claims,
not the diff. It is also confined and disarmed: `workdir` must resolve inside the
session's cwd or a root listed in `HERMES_SWARM_DIFF_ROOTS` (`os.pathsep`-
separated), and every git call carries `--no-textconv`, `-c diff.external=` and
`-c core.hooksPath=` — a repository cannot name a program for the board to run.

## Claims

A claim is `(item, holder, expires_at)`, keyed by the **holder's session id**, not
its label: `hive_rename` must not orphan a claim. The lane label is rendered
beside it from the roster as `holder_label` — on `hive_claim`, on
`hive_claim(action="list")` and on `/state` — and a name that no longer exists
falls back to the session id. `hive_claim(action="claim", item, ttl)` is an
atomic upsert: two siblings racing for a free item cannot both win, and a
refusal names the holder, its seconds left and what to do instead. `hive_release`
(or `action="release"`) is the one-word exit; `action="list"` is the room's open
work. Claims are advisory and self-expiring - default 600 s, max 3600 s - and
the board dims one that is about to lapse. Retiring a member drops its claims in
the same transaction. This is the Antigravity bridge's `409` conflict guard
without the HTTP.

## What 4.9 and 5.0 changed

**Cost.** Tool events are buffered in process and written in one transaction at
20 rows or 2 s (every read of the ring flushes first), so a child's tool call no
longer pays a write + commit: measured 9.99 ms → 1.74 ms. The store
runs `synchronous=NORMAL` with an 8 MB journal cap — an application crash (a
killed turn) is still safe, which is the failure that happens here. `budget`
reads `delegation.max_concurrent_children` / `max_spawn_depth` from the host and
reports `limits_source: config|fallback` instead of assuming 6/2.

**Retention.** A room past `SWARM_ROOM_TTL_DAYS` (default 30) is archived to
`plugin-data/swarm-bus/archive/<room>.jsonl` and then trimmed; the room row
survives. Notes keep the newest 50 per room, a retired lane's event ring is
dropped with it, and the pass runs on write paths (spawn, close, retire), at
most once an hour. `VACUUM` runs only when more than a fifth of the file is free
pages, because it needs an exclusive lock a live stream would block.

**Per-rank toolsets: not shipped, and why.** The registry keys a tool by name
inside one scope, so the same handler cannot live under both `swarm-bus` and a
narrower `swarm-leaf`; the second registration replaces the first. A child's
toolset must also be a subset of the parent's *tools*, which is satisfied only
if every tool sits in the parent's toolset. There is therefore no way, from the
plugin API, to give a worker eight of eighteen schemas. The measured cost is
kept visible instead: the union is 15,833 bytes (~4.0k tokens) and the eight a
leaf actually uses are 7,312 (~1.8k) — 46% of it. `_delegate_context` now names
`toolsets=["swarm-bus"]` explicitly, so a child asks for the bus rather than
inheriting whatever the parent had.

**The owner's door.** `plugin.js` can now message a lane from the panel
(`POST /say`), release a claim, retire a lane and close the wave — each as the
primary, rate-limited (30/min), audited, and refused for a member session. The
panel keeps "ask this lane" (composer insert) *and* the real send.

**The stream.** `plugin_api` proxies the board's `/events` SSE as
`GET /api/plugins/hermes-swarm/events`; `plugin.js` opens one `EventSource` per
window and invalidates its queries on each frame, with polling kept as the
fallback when the host has no `EventSource` or the stream errors.

**A wave closes with an artifact.** `hive_close` writes a `handoff` note — one
lane per line: state, its `task_done` seq and subject, the verdict and who gave
it, the claims it still held — and returns the same text as `digest`. The
primary summarises from that instead of re-reading the room.

**Fan-out and fork.** `hive_register(n=…, fork_from=<lane>)` holds `n` sibling
slots in one call and returns one `delegate_context` per lane, optionally
copying another lane's goal, brief and channels. Nothing is spawned; the
6-child ceiling still applies, and `n` is refused when the room cannot hold it.

**`hive_diff` reads one place.** The process cwd and the git repository that cwd
belongs to — no environment variable, nothing a model can widen. Git runs with
`--no-textconv`, `-c diff.external=` and `-c core.hooksPath=`, so a repository
cannot name a program for the board to run.

**Enforced claims.** `claims_enforce: off|warn|refuse` (default `warn`). The
`pre_tool_call` hook reads the file paths a write tool names and compares them
with the room's claims: `warn` lets the write land and tells the writer on the
next tool result, `refuse` blocks it with the holder's name. The board is
advisory until the owner says otherwise, because a stale claim must never stop
work.

## Storage

One SQLite file, WAL, under the profile's plugin-data directory
(`plugin-data/swarm-bus/swarm_bus.db`). No daemon, no network, no threads in the
store. Every mutation is one small transaction; every read is indexed. WAL
switching, schema creation and migrations happen once per process per file under
a lock, because concurrent children starting at the same moment would otherwise
race the write lock.

| table | holds |
|---|---|
| `swarms` | one row per room: parent session, parent turn, `created_ts`, and the close stamp (`closed_ts`, `closed_by`) |
| `roster` | members: role, `role_kind`, `parent_session` (lineage), goal, raw `status`, lifecycle `state`, subagent id, summary, channel subscription, timestamps |
| `messages` | the board: sender, sender session, kind, subject, body, `to_child`, ts, `channel`, and for a verdict its parsed `verdict` and `verdict_of` |
| `cursors` | `(member, channel, last_read)` - one mailbox pointer per channel, `*` for the unfiltered read |
| `acked` | `(member, seq)` - the one message a steer injection consumed; pruned as a cursor passes it |
| `wakes` | `(member, seq, first_ts, last_ts, times)` - the wake ledger behind "still unread (wake N)" |
| `events` | the activity ring: member, tool, target, status, ts, newest 50 per member |
| `threads` | the plan's threads: `(thread_id, title, owner, state, updated_ts)` |
| `notes` | blackboard keys: value, `updated_by`, ts |
| `claims` | `(item, holder, expires_ts, ts)` - `holder` is a session id |
| `slots` | the spawn plan: role, kind, goal, brief, status (`pending`/`active`/`done`/`departed`), channel subscription, the child that claimed it |

## Desktop half

`packages/desktop/plugin.js` registers ONE thing: a `composer.top` contribution.
The host mounts one instance per composer — the main pane and every split/tile —
and the surface reads `useComposerSession()` for the session that composer *is*,
so each chat draws its own swarm and nothing else. No route, no sidebar row, no
window-level pane, no status-bar chip: a pane in the layout tree exists once per
window, so it can only ever show one chat's swarm and has to guess which.

```
plugin.js  ->  ctx.rest('/state?viewer=<composer session>')
           ->  gateway: /api/plugins/hermes-swarm/state
           ->  dashboard/plugin_api.py  (opens swarm_bus.db read-only)
           ->  board_state.state_payload   (no socket, no token, no port file)
```

The `viewer` is the *composer's* session id (`useComposerSession()`), not the
window's focused session: in a four-way split every pane has its own composer,
so every pane reads its own room and no pane can render another chat's swarm. A
session with no room gets `ok:false` and the surface renders nothing at all.
Nothing is embedded in a frame; the panel carries the roster with a per-lane
transcript, the feed with a text search and a sender filter, and a tasks tab with
threads, open claims and the pending plan.

`GET /api/plugins/hermes-swarm/canvas.html` serves the same board as one
self-contained page, on the same origin, reading `/state` and `/events` relative
to its own path. `GET /canvas` answers with that URL for
`ctx.os.openExternal`. Nothing about either needs configuring.

`GET /api/plugins/hermes-swarm/telemetry` is the token-economy read: Hermes'
own billable counters (`session_model_usage`) joined to the room's roster,
read-only, with context-window usage deliberately absent because Hermes stores
no per-call context size. Counters no source can justify are not printed.

`GET /api/plugins/hermes-swarm/events` streams one `state` frame per change of
the room's head seq, carrying counts and never rows; the pane invalidates its
queries on each frame and falls back to polling when the host cannot stream.

## The board's security model

**The plugin opens no port.** It used to: a second loopback listener with a
per-start token, a port file, a lockfile and an idle timer, all to hand one JSON
document to the pane. That was a second surface to secure, a second lifecycle to
reap and a second thing to configure - for a document the gateway already knows
how to serve. The board is now a payload read inside the gateway.

What does the work instead, in one place:

1. **The gateway's own authentication.** The pane reaches `/state` the same way
   it reaches anything else in Hermes: through the authenticated plugin API.
   There is no anonymous listener on the machine to find.
2. **A scoped read.** `/state?swarm=<other room>` is refused unless the viewer
   is that room's primary and says `owner=1`; a viewer with no room gets
   `ok:false`, never a fall-through to somebody else's board.
3. **An owner-only write door.** `POST /say|/release|/retire|/close` act as the
   room's primary, rate-limited and audited to
   `plugin-data/swarm-bus/audit.log`. A member session is refused by name.
4. **Read-only by construction.** The connection is opened
   `file:...?mode=ro`: no route can advance a cursor or write a row, so a board
   left open on a screen never eats the owner's mail.

`/transcript` is the owner's door for the same reason: it reads Hermes' own
`state.db`, so it answers only the room's parent session, hides tool rows unless
`include_tools=true`, and caps the whole answer at `max_bytes`.

The wire contract is `docs/BOARD-API.md`.

## Hooks

| hook | why |
|---|---|
| `subagent_start` | auto-join the child into its parent's room, claim the planned slot, adopt the plan's role spelling |
| `subagent_stop` | record the departure summary as a note and move the member to `idle` |
| `pre_tool_call` | refuse (or warn about) a write into an item another lane has claimed, per `claims_enforce` |
| `transform_tool_result` | append the one-line unread notice to a child's tool result, and the claim warning |
| `pre_llm_call` | inject the wake line (and the post-compaction re-arm) |
| `post_compaction` | arm that re-arm; the hook itself is an observer, so the line rides the next turn |

Every hook is fail-open: a bus error is logged and never breaks the agent loop.

## Version

`packages/plugin/plugin.yaml` is the canonical version. `__init__.VERSION` and
the bundled skill's frontmatter must match it - the host reads the manifest, the
code reports it, and the skill ships with the plugin. `packages/desktop` and
`packages/mcp` are separate packages on their own schedule; they only have to
declare a version at all. `tests/test_versions.py` enforces both rules.

## What we take from the Antigravity swarm, and what we drop

| take | why |
|---|---|
| one conversation = one swarm | the isolation rule that makes it usable |
| a board with kinds and name addressing | it is the whole point: mail, not polling |
| scope claims with a conflict answer | two agents editing one tree is the default failure |
| event-driven wake-ups | an idle coordinator that has to poll is not a coordinator |
| compaction survival | a long session compacts; identity must outlive it |
| a cursor-free read | re-reading the board must not eat the owner's mail |
| sticky board UI, `#seq` jump, filters, claims view | the features the sidecar has and a chat cannot |
| an explicit close | "done" should be something somebody wrote |

| drop | why |
|---|---|
| MCP **control plane** (HTTP + 7 tools) and the Node sidecar | the in-process tools are this swarm's only transport: one auth model, one error shape. A **minimal stdio MCP** (`packages/mcp`, 8 tools) ships for external clients - no HTTP, no control plane, no sidecar, and nothing in the swarm depends on it |
| Bearer `cap_v1.*` capability tokens | no multi-tenant surface to carry: one per-start token for one local reader |
| Antigravity as coordinator | this project exists because Hermes is the coordinator |
| per-worker model / worktree, and a process-level kill | they need a spawn RPC `delegate_task` does not have; deferred, not refused. `hive_kill` is the stop the host does expose, and a stopped lane stays wakeable |

## Not decided yet

- Whether a worker may hold two lanes, and whether the coordinator may take a
  lane itself.
- Whether a second, parallel wave per session is allowed, and how two waves
  would share six slots.
- Archiving rolled-off messages instead of trimming at 500 - a long wave
  currently loses its first half by design.
- Whether a claim should ever be enforced rather than advisory.
