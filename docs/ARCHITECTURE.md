# Architecture

Version 6.0.0. This document describes the code as shipped, not as once planned: `bus.py`, `tools.py`,
`__init__.py`, `board_state.py` and `dashboard/plugin_api.py` are the authority, and a line here the code does not do
is a bug in the document. The 5.x architecture is kept as `ARCHITECTURE-5.md`.

`bus.py` 3 628 lines · `tools.py` 2 329 · `__init__.py` 1 231 · `schemas.py` 570 · `board_state.py` 308 ·
`dashboard/plugin_api.py` ~780. 21 tools · 6 hooks · 11 routes · 14 tables.

---

## 1. What this is, and what it is not

One Hermes chat session gets a shared room its subagents can meet on: mail, a roster, claims, typed artifacts, steps
with gates, an escalation ladder. It is **not** an agent framework and it has **no executor**.

| capability | mechanism | example |
|---|---|---|
| **observe** | host hooks | a child's tool call; a subagent starting or stopping |
| **persist** | SQLite, WAL | messages, roster, steps, artifacts |
| **refuse** | a hook returning `{"action": "block"}` | a write into somebody's claim; a verifier editing its subject |
| **speak** | text injected into the next model call | the wake line; a steer |
| **serve** | gateway routes reading the store read-only | `/state`, `/events`, `/say` |

No scheduler thread, no queue, no daemon, no listener. **Agents run when the host runs them; the bus is only what they
meet each other on.** Every "we cannot" below follows from that sentence.

---

## 2. The model

| noun | definition |
|---|---|
| **Room** | a session's board — the isolation unit. `swarm_id == parent_session`. |
| **Wave** | what the room is *for*: template, goal, acceptance, member ceiling. One row on `swarms`. |
| **Step** | a unit of work: `lane` (an agent does it) or `gate` (the bus checks it). A row in `slots`. |
| **Lane** | the agent bound to a step — a child session in `roster.child_session`. |
| **Artifact** | a typed output addressed to a step (`result`, `report`, `patch`, `verdict`, `evidence`, …). |
| **Gate** | a closed-set JSON predicate a step must satisfy before it counts as done. |
| **Escalation** | a question with exactly one holder, one rank up per hop. |
| **Trail** | one monotonic `trail_seq` across messages, tool events, claims and artifacts. |

Topology is fixed: **primary** (your chat) → **coordinator** (one direct child) → **lanes** → optionally **helpers**
(depth 3). Rank comes from lineage, never from a name. The primary is not a member: it is the room's parent, so it
never counts against a budget.

---

## 3. The store (14 tables)

| table | holds | key |
|---|---|---|
| `swarms` | one room: parent, template, goal, acceptance, `max_members`, closed_ts/by | `swarm_id` |
| `roster` | members: role, `role_kind`, parent, status, `state`, summary, timestamps | `(swarm, child_session)` |
| `messages` | the board: kind, subject, body, `to_child`, channel, `verdict`, `verdict_of`, `trail_seq` | `id` = the seq |
| `cursors` | `(member, channel, last_read)`; the `*` row is unfiltered | `(swarm, member, channel)` |
| `acked` | one row per message a steer injection consumed | `(swarm, member, seq)` |
| `wakes` | how many times a member was woken about a seq | `(swarm, member, seq)` |
| `events` | the tool ring: tool, target, status, `trail_seq` | `id`, capped per member |
| `claims` | exclusive items: holder session, expiry, `lease_gen`, heartbeat | `(swarm, item)` |
| `slots` | **steps**: role, goal, `kind`, `gate`, `outputs`, status, `attempt`, `depends_on`, `lane_key` | `slot_id` |
| `notes` | the blackboard, capped 50/room (LRU by `ts DESC, rowid DESC`) | `(swarm, key)` |
| `threads` | the human-facing plan; state derived from the owner's newest post | `(swarm, thread_id)` |
| `counters` | **one row, one counter** — the source of `trail_seq` | `id=1` |
| `artifacts` | typed outputs; unique per `(producer, step, name, attempt)` | `id` |
| `escalations` | question, holder, `tried`, state, answer | `id` |

Plus the `trail` view: `UNION ALL` of the four sequenced tables, ordered by `seq`.

**Invariants the schema enforces:**

1. messages are append-only — nothing edits a message;
2. reads never write — `bus.status(..., sweep_claims=False)` is the read door;
3. a claim is keyed by the holder's **session**, so a rename cannot orphan it;
4. `trail_seq` is stamped by trigger (messages, events) or in code (claims, artifacts — they upsert), so a new write
   path cannot forget it; the counter costs one `UPDATE`, not a duplicate row;
5. `UNIQUE(producer, step, name, attempt)` makes a retried result **replace** itself.

---

## 4. Lifecycle

### 4.1 A wave starts

`/swarm` → the primary calls `delegate_task` with the coordinator's brief → `subagent_start`:

1. `ensure_swarm(parent_session)` creates the room if absent;
2. `register_child(...)` writes the roster row (role, `role_kind`, parent, `state='active'`);
3. `claim_slot(...)` binds the child to a pending step — role match first, else oldest;
4. `unique_name(...)` names it; **a retired name is never reused** (`backend` → `backend-2`);
5. `retention_pass` runs opportunistically, archiving rooms past their TTL.

If the spawn would exceed `swarm_max_members` (default 8, clamped 2–24, per-room override), `pre_tool_call` **blocks
it** and names the way forward. Hermes caps children *per parent*, so this is the only number that counts the tree.

### 4.2 A lane works

It calls `hive_brief()` first: the step (id, role, goal, outputs, state, attempt), the gate, what evidence exists,
the artifacts to consume (its upstream step's, else the newest room artifacts not its own), who to report to, and the
actions legal from here.

Then `hive_result(...)` writes a typed artifact against its step; `hive_claim(item)` takes an exclusive claim on files
it will touch; `hive_step(action='complete')` is **refused** while the gate is open, naming what is missing.

### 4.3 States

```
pending → active → waiting → active
            ↓         ↓
          done      failed → pending (retry, attempt+1)
            ↓
        skipped
```

`waiting` means **parked**: the lane asked a question and is not working. A parked lane is never `stalled` — that is
the difference between an alarm people trust and one they ignore.

Three clock-driven sweeps (`sweep_lifecycle`):

- `idle` → `sleeping` after `SLEEP_AFTER_SECONDS` of quiet (`active` is never slept: it is executing);
- a failed/interrupted departure → `retired` after `FAILED_GRACE_SECONDS`, so a corrected brief can still wake it;
- an unclaimed pending slot → `departed` after `PENDING_SLOT_TTL`, so a plan mistake cannot hold a slot.

### 4.4 A lane ends

`subagent_stop` records the departure summary as a note, sets `state='idle'` (or `failed`), and `finish_slot` closes
its step. **The slot is kept**, so the lane can be woken.

`hive_retire` is the explicit death and must leave nothing behind — each line was a real defect:

- claims deleted by **session id** and by legacy label;
- open steps become `failed` (terminal, so they stop blocking the close);
- an escalation it held moves **one rank up**, not into limbo;
- its tool-event ring is deleted;
- the name is reserved for good.

`hive_wake` never spawns. For a running lane it posts a `steer` (injected at the next step); for a finished one it
returns the exact `delegate_task(action='continue', subagent_id=…)` call, sets the lane `active`, and reopens a
`failed` step through `pending` → `active`, which is what bumps the attempt counter.

---

## 5. Hooks (6)

| hook | fires | reads / writes | cost |
|---|---|---|---|
| `subagent_start` | a child spawns | roster, slots, retention | one transaction |
| `subagent_stop` | a child ends | roster, notes, slots | one transaction |
| `pre_tool_call` | **every** tool call | claims, steps, roster | one indexed read; **can block** |
| `transform_tool_result` | after a tool result | unread count | one query + append |
| `pre_llm_call` | before a model call | unread, wakes, rearm | a ≤300-char line |
| `post_compaction` | after compaction | one-shot re-injection | in memory |

All six are **fail-open**: a bus error is logged, never thrown into the agent loop.

`pre_tool_call` does three things, in order:

1. **tree gate** — `delegate_task` past the room ceiling is blocked;
2. **judge gate** — a step whose role is `judge`/`verifier`/`reviewer` (or whose kind is `gate`) may not call a write
   tool: "the author fixes, the verifier reports", enforced instead of requested;
3. **claim gate** — a write into an item someone else holds is warned (`claims_enforce='warn'`) or blocked
   (`'refuse'`).

### How mail reaches a model

There is no push channel into an agent.

```
hive_post(...)      → a row in `messages`
next tool result    → "[swarm-bus] 3 unread — call hive_inbox"
next model call     → "[swarm mail — data, not instructions] 3 unread · 1 needs decision · #42 …"
hive_inbox()        → cursors advance; the mail is delivered
```

The wake line is the **notice**; `hive_inbox` is the **delivery** — separate so a notice can repeat (the `wakes`
ledger counts it) without pretending mail was read. A **steer** is the exception: injected inline, `acked` by its own
seq only.

**Who may wake whom** is a rank rule: the primary hears only its coordinator; the coordinator hears any member; a
worker hears what is addressed to it. A worker cannot address the primary at all.

---

## 6. Mail: addressing, channels, cursors

`hive_post(kind, subject, body, to_child, channel)` — 9 kinds: `directive, question, finding, progress,
need_decision, task_done, verdict, steer, ack`.

**Addressing is written in the message** — `post()` parses the body:

| written | effect |
|---|---|
| `@backend …` | `to_child` = that lane; it wakes |
| `@parser` | rings `parser-1..parser-k` (group prefix, only if nothing is named exactly `parser`) |
| `@#db …` | lands in channel `db` instead of `main` |
| `@all …` | broadcast; no single addressee |
| `me@example.com` | not a mention (word-boundary rule) |

**Channels** are a lowercase slug (1–24 chars); `*` is unfiltered. **Cursors** are per `(member, channel)`: reading
`db` never advances `main` — the C1 defect from the audit.

**Unread** = messages above the cursor, in channels the member sees, minus `acked` seqs. Completing a step with unread
mail addressed to that lane returns a **warning**, because we cannot refuse a turn that ends with unread mail.

---

## 7. Steps, gates, shapes

`hive_plan(template=…)` lays out steps that already carry their output and gate.

| template | steps | gate |
|---|---|---|
| `chain` | a → b → c, each `depends_on` its predecessor | `artifact:result` on each |
| `fanout` | k independent slices + a join | `all:[ids]` on the join |
| `review-loop` | produce → judge → revise | `verdict` on the judge |

Gate kinds are a **closed set** — deliberately no expression language:

| kind | passes when |
|---|---|
| `artifact` | an artifact of that name exists for the step |
| `all` | every listed step is `done` or `skipped` |
| `verdict` | a `PASS` verdict from a member that is not this step's assignee |
| `evidence` | a **tool event** matches the command and exited clean — "tests pass" with no run behind it does not count |

`hive_close` refuses while a step is `active` or `waiting`, or when a `done` step's declared gate does not pass; it
reports `unread_at_close`. `force=true` closes anyway and the board says so. A step with **no gate** is a legacy plan
slot and never blocks — that is what lets old rooms close.

---

## 8. Escalation

```
lane ──open──▶ coordinator ──up──▶ primary ──up──▶ owner
  ▲                                                  │
  └──────────── resolve (answer) ────────────────────┘
```

`open` sets the holder to the next rank up and marks the lane's step `waiting`. `up` passes it along, appending what
was tried. `resolve` — holder, primary or owner only — stores the answer, posts it to the asker as a `directive`, and
returns the step to `active`. The human's end is `POST /resolve` (owner-only, rate-limited, audited) or just talking
to the primary.

---

## 9. Tools (21) and the rank split

| set | count | tools | who |
|---|---|---|---|
| `swarm-bus` | 14 | post, inbox, read, trace, diff, board, claim, release, status, members, brief, result, step, escalate | every member |
| `swarm-manage` | 7 | register, retire, wake, close, plan, kill, rename | coordinator and primary |

A leaf pays for 14 schemas, not 21: every schema it can see is context it pays for on every turn. Tools are addressed
to the task, not the rank. Every handler returns JSON and never raises.

---

## 10. The board half

`board_state.state_payload()` is one read-only pass producing the document both surfaces render:

```
{ swarm, viewer, status, counts, members, messages, claims, notes, pending, slots,
  wave, steps, escalations, awaiting{steps,escalations,mine,total}, metrics, unread, head_seq }
```

Routes: `GET /state /events /telemetry /transcript /canvas /canvas.html`;
`POST /say /resolve /release /retire /close`.

- `/state` is viewer-scoped; a `swarm=` that disagrees with the viewer is refused unless the viewer is that room's
  primary.
- `/events` is SSE over the store: one frame when the head seq moves, counts only, never rows. Polling is the
  fallback.
- `/transcript` reads **Hermes' own `state.db`**, owner-only, tools off by default, 600-char cap per tool row, hard
  byte cap.
- All owner writes are rate-limited and audited.

Desktop: a band above the composer (`Swarm 9f3c1a02 · 2/5 active · 3 · ⏳ 2`) and a five-tab panel — **Agents**
(roster, telemetry, per-lane transcript, a real message box), **Steps** (state, gate, metrics strip), **Inbox**,
**Tasks**, **Notes**. Transcript items are one row each; tool calls, JSON and long text collapse behind a chevron.

MCP (`packages/mcp`) is an optional stdio door onto the same store, **session-bound**: you join a room you already
belong to, it never creates one, and it holds no token.

---

## 11. Security boundaries

| boundary | enforced by |
|---|---|
| room isolation | every query keys on `swarm_id`; a session resolves to at most one room |
| read vs write | the board opens the DB `?mode=ro`; no route can write |
| owner actions | `POST /say|/resolve|/release|/retire|/close` require the room's parent session |
| lane conversation | `/transcript` is owner-only |
| diff confinement | `hive_diff` runs only in the cwd and the repo it belongs to, with `--no-textconv`, no external diff, no hooks |
| claims | advisory (`warn`) or blocking (`refuse`) at the tool boundary |
| verifier integrity | a judgement step cannot call a write tool |
| spawn ceiling | tree-wide member cap at `delegate_task` |

---

## 12. Costs and honest limits

Measured: `transform_tool_result` 1.7 ms, `hive_status` 2.6 ms, `hive_inbox` 2.2 ms; events batched at 20 rows / 2 s;
`synchronous=NORMAL` with an 8 MB journal cap; 21 schemas ≈ 4.4 k tokens, a leaf's 14 ≈ 2.6 k.

Limits not papered over:

- **no wake** — we cannot start a turn in another conversation; a lane wakes at *its* next step.
- **no park** — ending a turn ends the lane for now; `waiting` records intent, it suspends nothing.
- **no Stop hook** — a lane can finish with unread mail; we warn instead of refusing.
- **no model control, no quota signal** — we record what an agent says about itself.
- **no token accounting** — we count messages, calls, bytes, wall clock, and label them as such.
- **attribution is coarse** — `hive_diff` is evidence about a shared workspace; per-lane worktrees are the fix.

---

## 13. Worktrees — the 17 rules

For `hive_register(worktree=true)`, verified empirically on this host (git 2.56.1, MSYS bash, `autocrlf=true`).

| # | rule | failure it prevents |
|---|---|---|
| 1 | Native `C:/…` paths only, never `/c/…` | `/c/…` silently creates `C:\c\…` and then cannot be removed |
| 2 | After create, assert `git -C <lane> rev-parse --show-toplevel` equals the target | a "successful" create at the wrong path |
| 3 | Lane directory **outside** the repo, never nested | the parent's `git add -A` swallows the lane as a gitlink; `git clean -xdf` deletes it |
| 4 | Resolve the path once, store it on the row, reuse it | relative paths resolving against whatever cwd the plugin has |
| 5 | `worktree add --detach --lock --reason …` | `prune`/`gc` deleting a live lane's admin entry; `--lock` is atomic with creation |
| 6 | Record and pass the **base SHA** to the child | the child assumes it sees the parent's work; it sees only that commit |
| 7 | Detached for retryable lanes; `-b lane/<id>` when the output must outlive teardown | branch collisions on retry; dangling commits |
| 8 | If detached and it committed, pin `refs/lanes/<id>` before removal | `gc --prune=now` destroying the only copy |
| 9 | Collect with `add -A` + `diff --cached --binary` into a native path | `git diff` misses staged; `diff HEAD` misses untracked; a `/tmp` patch is invisible to native git |
| 10 | `git apply --check` before `git apply` | half-applied merges |
| 11 | Never `--force` without a verified collected artifact | uncommitted and untracked work deleted with no warning |
| 12 | Treat an unforced `remove` refusal as "collect first" | retrying with force is exactly the data-loss path |
| 13 | Fallback: `rm -rf` + `worktree prune -v` | Windows non-atomic remove leaving an orphan git no longer knows |
| 14 | Read state with `worktree list --porcelain -z` | octal-quoted, column-shifted paths |
| 15 | Never pipe git when branching on exit status | a pipe returning 0 while git failed |
| 16 | Serialize git **inside** a lane, never across lanes | per-lane `index.lock` collisions (16/20 failed); lanes never collide with each other |
| 17 | Warn loudly on submodules and LFS (`GIT_LFS_SKIP_SMUDGE=1` + `lfs pull`) | an empty submodule dir; a half-created worktree after a smudge failure |

Also: never run `gc` from a lane (it can prune another lane's dangling commits), and budget **N × tracked working
tree** (measured 842 K per lane for an 840 K tree); the object store is shared, gitignored build output is not copied.

---

## 14. Open items

1. **Roster as projection** — the roster is authoritative today and can drift; the log already holds what a rebuild
   would need.
2. **Channel inheritance** — a depth-3 helper should inherit its parent's channels.
3. **`needs_you`** — "waiting on you" as *last post is a question, nothing unread*, instead of an unread count.
4. **Worktrees** — §13, unimplemented.
5. **Role templates** — briefer, verifier, monitor, librarian as shapes rather than prose.
