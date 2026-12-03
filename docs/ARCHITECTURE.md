# Architecture

## Topology

```
                       ┌──────────────────────────────────────────┐
   chat session ───────▶│  COORDINATOR  (the chat agent itself)    │
   (one per swarm)      │  tools: swarm_register / swarm_post /    │
                        │  swarm_inbox / swarm_status / swarm_claim│
                        └───────┬──────────────────────┬───────────┘
                                │ delegate_task        │ pre_llm_call hook
                                ▼                      │ (unread mail, 1 line)
                     ┌─────────────────────┐           │
                     │  MEMBERS            │           │
                     │  lead ─ leaf ─ leaf │──post────▶│
                     │  (same room)        │           │
                     └─────────┬───────────┘           │
                               │ SQLite (WAL)          │
                               ▼                       │
                     ┌─────────────────────────────────┴────────┐
                     │  BOARD: messages · notes · claims        │
                     │  swarm_id = parent session id            │
                     └───────────────┬──────────────────────────┘
                                     │ GET /state, GET /canvas
                                     ▼
                     ┌──────────────────────────────────────────┐
                     │  DESKTOP: page /swarm · right pane · chip │
                     │  SandboxedFrame, no app privileges        │
                     └──────────────────────────────────────────┘
```

## One swarm per session

`swarm_id` **is** the coordinator's session id. A child resolves its swarm through its own session id; the coordinator
resolves it through its own. No registration handshake, no name collision, and two chats cannot see each other's board.
That is the same `1 conversation = 1 swarm` rule the Antigravity bridge uses, minus the transport.

## Roles

| role | who | can |
|---|---|---|
| coordinator | the chat agent | post anything, address anyone, register slots, spawn, close |
| lead | a child that itself calls `delegate_task` | post, address members and the coordinator, claim scopes |
| leaf | a child of a lead | post, claim scopes, ask the coordinator |

A child is a member from the moment it starts (`subagent_start` marks it active) until it stops (`subagent_stop` writes a
departure summary and marks it done). A **pending slot** is a member row with no session yet — written by
`swarm_register` before the spawn, claimed by the first starting child that matches its role.

## The board is mail, not a log

Messages are append-only rows with a per-swarm `seq`. Fields: `seq`, `sender`, `role`, `kind`, `subject`, `body`, `to`,
`created_at`, `read_at`. Seven kinds:

| kind | meaning | wakes the coordinator |
|---|---|---|
| `directive` | work assigned downward | no |
| `question` | a member needs information | no |
| `finding` | something another member should know | no |
| `progress` | a milestone, not a result | no |
| `need_decision` | blocked on a choice only the coordinator can make | **yes** |
| `task_done` | the result, with evidence | no |
| `ack` | acknowledgement | no |

`to` is a member session suffix, or the literal `coordinator` / `parent` / `lead`. Broadcast is `to = NULL`.

**Wake-up** is a `pre_llm_call` hook: if the calling session owns a swarm and has unread mail, one line is prepended to
the context, capped at ~300 chars, oldest `need_decision` first. It marks nothing read — reading is `swarm_inbox`.
`post_compaction` re-injects the swarm id, role, unread count and open claims, so a compacted coordinator still knows
the bus exists.

## Scope locks

A claim is `(item, owner, expires_at)`. `swarm_claim(item, ttl)` returns `ok` or the current owner and expiry. A claim is
advisory and self-expiring (default 600 s, max 3600 s); the board shows stale claims dimmed. This is the Antigravity
bridge's `409` conflict guard without the HTTP.

## Spawn

`swarm_register(role, goal)` writes the pending slot and returns a brief the coordinator pastes into `delegate_task`:

```
You are member "<role>" of swarm <swarm_id>.
1. swarm_status — who is here, what is claimed.
2. Work only inside: <scope>.
3. swarm_post(kind="task_done", subject="…", body="…", to="coordinator") before you finish.
4. Blocked on a decision? swarm_post(kind="need_decision", …) and stop waiting.
```

The plugin never spawns. `delegate_task` is the only spawn path, so the coordinator keeps its own budget, model and
parenting.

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
