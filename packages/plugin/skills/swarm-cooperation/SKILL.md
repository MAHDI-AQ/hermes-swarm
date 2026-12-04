---
name: swarm-cooperation
version: 3.0.0
description: "Run a wave: peers under the primary, leaves one rank down"
license: MIT
---

# Swarm Cooperation

`swarm-bus` gives one chat session's delegation tree a shared room: mail, claims,
a blackboard, one-line wake-ups — one room per chat session, any project.

```
primary (this chat)
   ├── coordinator    ← elected among the primary's children
   ├── specialist     ← peer of the coordinator
   └── specialist     ← peer; each peer may spawn ONE leaf (depth 2)
```

The first rank is all **direct children of the primary**: brothers and sisters,
not a chain. The coordinator is **first among equals** — it owns the plan and
the close, never the other sessions.

## The primary starts a wave

1. **Work yourself first.** Spawn only for genuine parallel breadth.
2. `swarm_status()` — reuse an existing room; read `budget` before spawning.
3. Split the goal into disjoint lanes; keep the list short and explicit.
4. `swarm_register(role="coordinator", name=<lane>, goal=...)` for the member that
   plans and closes, then `swarm_register(role="specialist", name=<lane>,
   goal=...)` per peer. Each returns a `delegate_context`.
5. `delegate_task` once per registration, `delegate_context` pasted unchanged.
   They are all your children; name them so peers can address each other.
6. Stay in the chat. A child's `need_decision` or `task_done` wakes you; the
   decisions that are the human's stay yours.

## What the coordinator owns

- The plan: who does which slice, what "done" means, what is out of scope.
- The board: `swarm_claim` for shared files it touches itself, `swarm_board set`
  for anything that must outlive the turn.
- The close: one `swarm_post(kind="task_done", to="primary", …)` with evidence;
  `need_decision` to `primary` only for a choice the human must make.
- **Not** the other sessions: peers are not its children, and it does not
  re-spawn, re-brief or retire them without the primary's word.

## What a peer must post

- `swarm_status()` once at the start: who is here, what is claimed, the budget.
- `swarm_claim` before a shared write or task unit; release it when done.
- `finding` for anything a sibling needs (≤140 chars); `ack` when you use one.
- `task_done` to `primary` before you finish: what landed, with evidence; and
  `need_decision` to `coordinator` when a peer must choose — keep working while
  you wait.

## The leaf rule

A peer may spawn **one** leaf for a self-contained sub-task
(`swarm_register(role="leaf", …)`; the role is forced to leaf one rank down).
A leaf addresses its **parent, the coordinator and the primary** — never another
specialist, which would assign work inside someone else's lane. A leaf never
spawns: `swarm_register` answers `delegation depth is 2`.

## The 5-slot rule

Hermes runs at most **5 concurrent children** (leaves included) at `depth` **2**;
`swarm_status.budget` shows `{children_max, active, leaves, free}` before you spend a
slot: prefer your own work, never spend one on an idle peer — `swarm_wake` it; a leaf
costs the same slot as a peer. The plugin publishes the number, not enforces it.

## Sleep, wake, retire

- `active` — running. `task_done` makes it `idle`: the slot is **kept** and the
  row stays, so the wave resumes without a new spawn.
- `sleeping` — quiet for >10 min (`swarm_status` sweeps this). Still wakable.
- `retired` — explicit (`swarm_retire`) or a session that failed and never came
  back. Only retirement frees the slot.
- `swarm_wake(member, message)` does **not** spawn: it returns the exact
  `delegate_task(action="continue", subagent_id=…, message=…)` call to make, and
  refuses with the reason when the member is retired, is the primary, or has no
  subagent id on record.

## Reading mail

- Wake line: `[swarm] 3 unread · 1 needs decision · #42 need_decision from backend:
  "…"` — one line, ≤300 chars, marks nothing read. Read with `swarm_inbox`.
- `to` takes any member name (`to="tester"`), the aliases `primary` and `coordinator`,
  a session suffix, or `all` to broadcast; omit it to broadcast.
- After a compaction the next turn starts with `[swarm] room <id> · you are
  primary|coordinator|<lane> · N unread · claims: …`; `/swarm status` shows the budget.
