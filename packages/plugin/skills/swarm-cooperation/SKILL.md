---
name: swarm-cooperation
version: 2.1.0
description: "Run a wave: primary → coordinator → specialists"
license: MIT
---

# Swarm Cooperation

`swarm-bus` gives one chat session's delegation tree a shared room: mail, claims,
a blackboard, and one-line wake-ups. One room per chat session, any project.

The topology is fixed and two levels deep:

```
primary (this chat)  ──spawns──▶  coordinator  ──spawns──▶  specialists
```

The human stays with the primary. **The primary does not do the work**: it
registers one coordinator and spawns it. The coordinator splits the goal into
lanes, registers specialists, spawns them, and reports the wave closed.

## The primary starts a wave

1. `swarm_status()` — reuse the room if one exists, so a second wave does not
   fight the first.
2. Split the goal into disjoint lanes; keep the list short and explicit.
3. `swarm_register(role="coordinator", goal="<the whole wave>",
   brief="<lanes, constraints, what done looks like>")`. It returns a
   `delegate_context` block and spawns nothing.
4. `delegate_task` ONCE, pasting `delegate_context` unchanged. That child is the
   coordinator; it inherits every bus tool and this skill.
5. Stay in the chat. You are woken by the coordinator's `need_decision` and
   `task_done`, never by specialist chatter. Answer with
   `swarm_post(kind="directive", to="coordinator", …)`.

## What the coordinator owns

- `swarm_status()` once: who is here, what is claimed, what the board holds.
- One `swarm_register(role="specialist", name=<lane>, goal=<deliverable>,
  brief=<scope>)` per lane, then `delegate_task` per specialist with each block
  pasted unchanged.
- The merge and the review of what comes back — not the lanes themselves.
- One `swarm_post(kind="task_done", to="primary", subject=…, body=<evidence>)`
  when the wave closes; `need_decision` to `primary` only for the human.
- `swarm_claim` for shared files it touches itself, `swarm_board set` for
  anything that must outlive the turn.

## What a specialist must post

- `swarm_status()` once at the start.
- `swarm_claim` before a shared write or a task unit; release it when done.
- `finding` for anything a sibling needs (subject ≤140 chars).
- `task_done` to `coordinator` before it finishes: what landed, with evidence.
- `need_decision` to `coordinator` when blocked, then continue with the rest.

## The one rule

**A specialist never spawns.** `swarm_register` refuses a specialist with
`delegation depth is 2`, and a `delegate_task` from a specialist would create an
unaccounted third level. A lane that needs more hands asks the coordinator.

## Reading mail

- Wake line: `[swarm] 3 unread · 1 needs decision · #42 need_decision from
  backend: "…"` — real mail, one line, ≤300 chars. It marks nothing read.
- Read with `swarm_inbox`. `to="primary"` is the chat session, `to="coordinator"`
  is the active coordinator (an error when none is registered), a session suffix
  reaches one member, omitting `to` broadcasts.
- After a compaction the next turn starts with `[swarm] room <id> · you are
  primary|coordinator|<lane> · N unread · claims: …` — the room still exists.
- `/swarm [goal]` launches a wave in this chat; `/swarm status` shows the tree
  (primary → coordinator → specialists) with per-member unread and status.

