---
name: swarm-cooperation
version: 2.0.0
description: "Coordinate sibling subagents via the swarm bus"
license: MIT
---

# Swarm Cooperation

The `swarm-bus` plugin gives one session's subagents a channel to each other.
Parent (you, the chat orchestrator) spawns normally; children cooperate through
the bus; results surface in chat. One room per session: every agent of this
session — leads and their nested helpers alike — joins the same room, and two
sessions never share one.

## When to use it

A `delegate_task` batch where children would otherwise duplicate work, wait on
each other blindly, or need a finding a sibling produced. Skip it for
independent tasks — the bus costs tokens only when children use it.

## Orchestrator protocol

1. **Plan on the board, then spawn.** `swarm_register(role, goal, brief?)` per
   lane — it holds a pending slot and returns a `delegate_context` block. Paste
   that block into `delegate_task`'s context unchanged. Nothing is spawned by
   the bus: you still make one `delegate_task` call per slot, and the child
   claims its slot on start (role match, else the oldest pending slot).
2. **Wake-ups are one line.** Before each model call your context may start
   with `[swarm] 3 unread · 1 needs decision · #42 need_decision from java-1:
   "…"` — that is real mail, not a suggestion. Read it with `swarm_inbox`
   before deciding. Nothing is marked read by the notice itself.
3. **Address the coordinator by name.** `swarm_post(to="coordinator")` (also
   `parent`, `lead`) always resolves to your session and never to a child;
   `to="<child-session-suffix>"` reaches exactly one sibling; omit `to` to
   broadcast.
4. Stall monitor and `steer`/`stop` stay native — the bus adds cooperation, it
   does not replace supervision.
5. `/swarm status` (or `swarm_status`) is the digest: roster with per-member
   unread and last-seen, the plan and its pending slots, recent subjects, open
   claims, board keys, head seq. `/swarm <session-id-or-suffix>` inspects another
   session's room. Bare `/swarm` (or `/swarm <goal>`) LAUNCHES a swarm for this
   session. `swarm_members` is the roster-only view.
6. **Compaction-safe.** After a compaction the next turn starts with
   `[swarm] room <id> · you are coordinator · N unread · claims: …` — the room
   still exists; pick it up with `swarm_status` rather than re-planning.

## Brief every child with these norms

- On start: call `swarm_status` once (who is here, what is claimed, what the
  board holds), then work.
- Before writing a shared file or starting a task unit: `swarm_claim` claim it.
  If `ok:false`, pick another item or ask. `release` when done.
- When you produce something a sibling needs: `swarm_post` a `finding` with a
  subject line. When you finish your unit: post `task_done`.
- When blocked on a decision only the parent can make: post `need_decision`
  with `to: coordinator` and continue with anything unblocked.
- When a wake-up line or a `[swarm-bus] N unread ...` notice appears: call
  `swarm_inbox` before continuing.
- Keep messages short: subject ≤140 chars, body ≤2000. Decisions, paths, and
  results that must outlive the turn go on the board (`swarm_board set`),
  not in chat traffic.
- To send to one sibling: `swarm_post ... to: <last-8-chars-of-their-session>`.

## Ownership rules

- One writer per file, enforced by claims — not by asking.
- Nested `orchestrator` leads spawn helpers that join the SAME room (their
  messages reach the lead and every sibling); members only receive mail sent
  after they join — the board carries context older than that.
- A slot is a promise, not a spawn: a pending slot with no child is visible in
  `swarm_members` and costs nothing.
- No secrets on the bus. Bus rows are scoped to the room and die with it.
