# Architecture

## Topology

```
                    ┌──────────────────────────────────────────┐
   chat session ───▶│  PRIMARY  (the chat agent, room's parent)│
   (one per swarm)  │  tools: swarm_status / swarm_post /      │
                    │  swarm_register(role="coordinator")      │
                    └──────────────┬───────────────────────────┘
                                   │ delegate_task — exactly ONE child
                                   ▼
                    ┌──────────────────────────────────────────┐
                    │  COORDINATOR  (runs the wave)            │
                    │  swarm_status once → swarm_register ×N   │
                    │  → delegate_task ×N → task_done→primary  │
                    └──────────────┬───────────────────────────┘
                                   │ delegate_task — one per lane
                                   ▼
                    ┌──────────────────────────────────────────┐
                    │  SPECIALISTS  (leaves; never spawn)      │
                    └──────────────┬───────────────────────────┘
                                   │ post · claim · board (one room)
                                   ▼
                    ┌──────────────────────────────────────────┐
                    │  BOARD: messages · notes · claims · slots│
                    │  swarm_id = primary session id           │
                    └──────────────┬───────────────────────────┘
                                   │ GET /state, GET /canvas
                                   ▼
                    ┌──────────────────────────────────────────┐
                    │  DESKTOP: page /swarm · right pane · chip │
                    │  SandboxedFrame, no app privileges        │
                    └──────────────────────────────────────────┘
```

The human stays in the primary chat. The primary does not do the work: it
registers one coordinator, spawns it, and judges what comes back. Delegation is
two levels deep and the bus enforces it — `swarm_register` refuses a specialist.

## One swarm per session

`swarm_id` **is** the primary's session id. The coordinator and every specialist resolve the room through their
own session id; the primary resolves it through its own. No registration handshake, no name collision, and two chats
cannot see each other's board. That is the same `1 conversation = 1 swarm` rule the Antigravity bridge uses, minus the
transport.

## Roles

| role | who | can |
|---|---|---|
| `primary` | the chat agent — always the room's parent session | register the coordinator, spawn it, read mail, decide, close the wave |
| `coordinator` | the one child the primary spawns to run a wave | register specialists, spawn them, post to anyone, close the wave with `task_done` |
| `specialist` (`engineer` alias) | a child of the coordinator | post, claim scopes, ask the coordinator; never registers or spawns |

A child is a member from the moment it starts (`subagent_start` marks it active) until it stops (`subagent_stop` writes a
departure summary and marks it done). A **pending slot** is a member row with no session yet — written by
`swarm_register` before the spawn, claimed by the first starting child that matches its role. A lane label (`backend`,
`tester`) is a specialist's name, not a fourth role.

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

`to` is `primary` (the room's parent session), `coordinator` (the active coordinator member — the alias fails with
`no coordinator registered` when there is none), a member session suffix, or `NULL` for broadcast. Both names resolve
before any roster match, so no member can capture them by sharing a suffix.

**Wake-up** is a `pre_llm_call` hook scoped to the tree: the primary is woken by its coordinator's `need_decision` and
`task_done` only (never by specialist chatter), the coordinator by its specialists' `need_decision`, a specialist by
anything. One line is prepended to the context, capped at ~300 chars, oldest `need_decision` first. It marks nothing
read — reading is `swarm_inbox`. `post_compaction` re-injects the swarm id, role, unread count and open claims, so a
compacted member still knows the bus exists.

## Scope locks

A claim is `(item, owner, expires_at)`. `swarm_claim(item, ttl)` returns `ok` or the current owner and expiry. A claim is
advisory and self-expiring (default 600 s, max 3600 s); the board shows stale claims dimmed. This is the Antigravity
bridge's `409` conflict guard without the HTTP.

## Spawn

`swarm_register(role, goal, brief?)` writes the pending slot and returns a brief the caller pastes into `delegate_task`.
The role decides which brief comes back:

```
coordinator  — "You are the `coordinator` on swarm <id> …
               1. swarm_status() once.  2. swarm_register(role="specialist", …) per lane.
               3. delegate_task per specialist.  4. task_done to primary when the wave closes."
specialist   — "You are a `specialist` on swarm <id> (slot N) …
               1. swarm_status() once.  2. swarm_claim before a shared write.
               3. findings/task_done to the coordinator.  Never register or spawn."
```

The primary's first registration in a room is the coordinator by default. A specialist that calls `swarm_register` is
refused with `specialists cannot register members — delegation depth is 2`, and a second coordinator is refused so the
tree stays readable.

The plugin never spawns. `delegate_task` is the only spawn path, so the primary keeps the wave's budget, model and
parenting, and the coordinator keeps its own.

## Desktop half

`packages/desktop/plugin.js` registers three things: a route `/swarm`, a right pane docked 560 px, and a status chip.
All three embed the same canvas — `GET /canvas` from `board_server.py`, served on `127.0.0.1` with a random port written
to plugin-data, inside a `SandboxedFrame` with `allow-scripts allow-forms` and no app privileges. The chip polls
`GET /state` every 3 s for `{ running, working, run }`.

The frame cannot read the app, write the clipboard and open windows on its own: any such action travels as a
`postMessage` that `plugin.js` performs only on a real click.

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
| MCP control plane + Node sidecar | Hermes calls its own tools in-process; two transports is two bugs |
| Bearer capability tokens, `403` fences | the bus is a file on one machine, not a network service |
| Antigravity as coordinator | this project exists because Hermes is the coordinator |
| token/TPS telemetry in v1 | the data exists in `state.db`; it lands after the board is honest |
