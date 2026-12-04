# Architecture

## Topology

```
                    ┌──────────────────────────────────────────────┐
   chat session ───▶│  PRIMARY  (the chat agent, room's parent)    │
   (one per swarm)  │  work itself first · budget: 5 children max  │
                    │  hive_register ×N ─▶ delegate_task ×N        │
                    └───┬───────────────┬────────────────┬─────────┘
                        │               │                │  every member is a
                        ▼               ▼                ▼  DIRECT child
              ┌──────────────┐  ┌──────────────┐  ┌──────────────┐
              │ COORDINATOR  │◀▶│ SPECIALIST   │◀▶│ SPECIALIST   │  ← peers
              │ plan + close │  │ one lane     │  │ one lane     │
              └──────┬───────┘  └──────┬───────┘  └──────────────┘
                     │ at most ONE leaf│
                     ▼                 ▼
              ┌──────────────────────────────────────────────┐
              │  LEAVES (depth 2) — parent, coordinator and  │
              │  primary only; never spawn                   │
              └──────────────────────────────────────────────┘
                     │ post · claim · board (one room)
                     ▼
              ┌──────────────────────────────────────────────┐
              │  BOARD: messages · notes · claims · slots    │
              │  swarm_id = primary session id               │
              └──────────────────┬───────────────────────────┘
                                 │ GET /state?k=<token>
                                 ▼
              ┌──────────────────────────────────────────────┐
              │  DESKTOP: page /swarm · right pane · chip    │
              │  reads /state natively, no embedded frame     │
              └──────────────────────────────────────────────┘
```

The human stays in the primary chat. The primary **works itself first** and
spawns only for genuine parallel breadth: it registers every member of the first
rank, so the coordinator and the specialists are siblings — brothers and
sisters, not a chain. The coordinator is **first among equals**: it owns the
plan and the close of the wave, never the other sessions. A peer may spawn one
leaf; a leaf spawns nothing. `depth` is 2 and Hermes runs at most 5 concurrent
children, leaves included.

## One swarm per session

`swarm_id` **is** the primary's session id. The coordinator and every specialist resolve the room through their
own session id; the primary resolves it through its own. No registration handshake, no name collision, and two chats
cannot see each other's board. That is the same `1 conversation = 1 swarm` rule the Antigravity bridge uses, minus the
transport.

## Roles

| role | who | can |
|---|---|---|
| `primary` | the chat agent — always the room's parent session | work itself, register its children (one coordinator + peers), spawn them, decide, close the wave |
| `coordinator` | elected among the primary's **direct children** | plan the wave, brief peers by name, post to anyone, close with `task_done`; spawn at most one leaf. It does not own the other sessions |
| `specialist` (`engineer` alias) | a direct child of the primary — a peer of the coordinator | work one lane, address any peer by name, claim scopes, spawn at most one leaf |
| `leaf` | a peer's child, one rank down | its parent's slice; addresses its parent, the coordinator and the primary only; never spawns |

A member is registered by the session that spawned it: `parent_session` on the
roster row is that lineage, `primary` has none, and `depth` falls out of it
(1 = the primary's child, 2 = a leaf). A **pending slot** is a planned member
with no session yet — written by `hive_register` before the spawn, claimed by
the first starting child that matches its role. A lane label (`backend`,
`tester`) is a member's **name**, not a fourth role: it is what `to="backend"`
matches.

## Lifecycle

State lives in `roster.state`; `status` keeps the host's raw departure word for
older readers.

| state | how it is reached | slot |
|---|---|---|
| `active` | `subagent_start` — the child is running | held |
| `idle` | it posted `task_done`, or stopped `completed`/`interrupted` | **held** — wake it |
| `sleeping` | quiet for > `SLEEP_AFTER_SECONDS` (600 s); swept on `hive_status` | held |
| `retired` | `hive_retire`, or a `failed` session that never returned | released |

`hive_wake(member, message)` does not spawn: it returns the exact
`delegate_task(action="continue", subagent_id=…, message=…)` call to make, and
refuses — naming the reason — when the member is retired, is the primary, or has
no subagent id on record. `hive_members` exposes `state`, `subagent_id`,
`parent`, `depth` and `last_seen` so a finished peer can be resumed instead of
replaced.

`hive_status` publishes `budget: {children_max: 5, active, leaves, free}`:
`active` counts every member that still holds a slot, `free` what is left to
spawn. The plugin cannot count Hermes' children, so the number is published and
the rule ("prefer self-work, never spend a slot on an idle peer") lives in the
skill.

## The board is mail, not a log

Messages are append-only rows with a per-swarm `seq`. Fields: `seq`, `sender`, `role`, `kind`, `subject`, `body`, `to`,
`created_at`, `read_at`. Seven kinds:

| kind | meaning | wakes |
|---|---|---|
| `directive` | work assigned downward | no |
| `question` | a member needs information | no |
| `finding` | something another member should know | no |
| `progress` | a milestone, not a result | no |
| `need_decision` | blocked on a choice: a specialist's goes to its coordinator, a coordinator's to the primary | the coordinator / the primary |
| `task_done` | the result, with evidence; the coordinator's closes the wave | the primary |
| `ack` | acknowledgement | no |

`to` is a **peer's name** (`to="backend"`) in every direction — specialist↔specialist,
specialist→coordinator, anyone→primary — or `primary` (the room's parent session), `coordinator` (the elected one; the
alias fails with `no coordinator registered` when there is none), a member session id/suffix, `all` for an explicit
broadcast, or omitted for the same broadcast. Names and aliases resolve before the roster, so no member can capture them
by sharing a suffix. One restriction stands: a **leaf** addresses only its parent, the coordinator and the primary —
sideways would let a helper assign work inside another lane.

**Wake-up** is a `pre_llm_call` hook scoped by rank, not by volume: the primary and the coordinator are woken by
`need_decision` and `task_done` only, and visibility already limits that to mail addressed to them or broadcast, so peer
chatter stays quiet. A specialist or a leaf is woken by anything addressed to it — siblings' findings are its working
material. One line is prepended to the context, capped at ~300 chars, oldest `need_decision` first. It marks nothing
read — reading is `hive_inbox`. `post_compaction` re-injects the swarm id, role, unread count and open claims, so a
compacted member still knows the bus exists.

## Scope locks

A claim is `(item, owner, expires_at)`. `hive_claim(item, ttl)` returns `ok` or the current owner and expiry. A claim is
advisory and self-expiring (default 600 s, max 3600 s); the board shows stale claims dimmed. This is the Antigravity
bridge's `409` conflict guard without the HTTP.

## Spawn

`hive_register(role, goal, brief?)` writes the pending slot and returns a brief the caller pastes into `delegate_task`.
The **caller's depth** decides what comes back, and the role is forced to match it:

```
from the primary, role=coordinator  — "You are the COORDINATOR … first among equals, not their owner.
                                       1. hive_status() once (budget).  2. brief peers by name.
                                       3. close with task_done to primary."
from the primary, role=specialist   — "You are a SPECIALIST PEER … every peer is a direct child.
                                       1. hive_status() once.  2. claim before a shared write.
                                       3. findings/task_done to primary; one leaf only if budget.free."
from a peer, any role               — "You are a LEAF … spawned by <parent> one rank down.
                                       1. hive_status() once.  2. parent/coordinator/primary only.
                                       3. task_done to your parent.  Never register or spawn."
```

The primary's first registration in a room is the coordinator by default, and a second coordinator is refused so the
tree stays readable. A peer's registration always becomes a leaf, whatever label it typed; a leaf that calls
`hive_register` is refused with `delegation depth is 2`, and the primary cannot register a leaf directly.

The plugin never spawns. `delegate_task` is the only spawn path, so the primary keeps the wave's budget, model and
parenting, and every peer keeps its own.

## Desktop half

`packages/desktop/plugin.js` registers three things: a route `/swarm`, a right pane docked 560 px, and a status chip.
All three render **native** Hermes UI over one proxied read: `ctx.rest('/state')`, which the gateway routes to
`packages/plugin/dashboard/plugin_api.py`, which in turn makes one authenticated loopback GET against
`board_server.py`. Nothing is embedded in a frame.

The board page at `GET /canvas` still exists, but only as a dev/browser surface (`python
packages/plugin/board_server.py --dev` opens it): the desktop does not mount it, it refuses to be framed
(`frame-ancestors 'self'`, `X-Frame-Options: SAMEORIGIN`), and it is served under the same per-start token as every
other route. See `docs/BOARD-API.md` for the wire and the token model.

Anything the desktop performs on the user's behalf (clipboard, opening a link) is a real UI action in `plugin.js`, not
a capability granted to a page.

## What we take from the Antigravity swarm, and what we drop

| take | why |
|---|---|
| one conversation = one swarm | the isolation rule that makes it usable |
| a board with kinds and `@mention` addressing | it is the whole point: mail, not polling |
| scope locks with a conflict answer | two agents editing one tree is the default failure |
| event-driven wakeups | an idle coordinator that has to poll is not a coordinator |
| compaction survival | a long session compacts; identity must outlive it |
| sticky board UI, `#seq` jump, claims view, filters | the features the sidecar has and a chat cannot |
| per-worker read-only conversation tabs | later: `state.db?mode=ro` browsing |

| drop | why |
|---|---|
| MCP **control plane** (HTTP, 7 tools) + Node sidecar | the in-process tools are the swarm's only transport: one auth model, one error shape. A **minimal stdio MCP** (`packages/mcp`, 8 tools) ships for external clients that cannot call Hermes tools — no HTTP, no control plane, no sidecar, and nothing in the swarm depends on it |
| Bearer `cap_v1.*` capability tokens | no capability model to carry: the loopback server mints one per-start token for its own reads (`docs/BOARD-API.md` §Security), and the board is a file on one machine, not a network service |
| Antigravity as coordinator | this project exists because Hermes is the coordinator |
| token/TPS telemetry in v1 | the data exists in `state.db`; it lands after the board is honest |
