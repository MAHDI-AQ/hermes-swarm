# The Antigravity swarm vs this one — line by line

Two systems share the name "hermes swarm" and nothing else. This is the
comparison a maintainer needs before porting anything: every tool, every
behaviour, the UI, the agent instructions, and the loop.

| | **Antigravity swarm** (`MAHDI-AQ/hermes-swarm`) | **This one** (`hermes-swarm-native`, 4.8.0) |
|---|---|---|
| what it is | a **control plane**: a daemon owning workers it starts, watches, steers and kills | a **bus**: a store plus hooks over `delegate_task`, the host owns execution |
| process model | Python MCP server on :9910 + Node sidecar + Antigravity IDE conversations + gateway WS clients | one plugin inside the chat process; SQLite on disk; a loopback board for the desktop |
| code | 16,923 lines (mcp-server) + 5,612 (bridge + sidecar UI) | 4,169 lines (plugin) + 807 + 928 (desktop + canvas) |
| orchestration driver | a coordinator **loop** that long-polls `swarm_wait` | a coordinator **agent** woken by hook-injected lines |
| tool count | 7 MCP tools / ~30 actions | 17 tools, one job each |
| isolation key | `swarm_id` (a created row, many per workspace) | `swarm_id` = the primary's session id (one per chat) |
| per-worker isolation | own model, worktree, branch, toolsets, skills, budget | none — `delegate_task` decides |
| streaming | `message.delta`/`tool.start`/`session.usage` per turn | none; the parent sees the final summary |
| wake mechanism | SQLite delivery outbox, leases, acks, dedupe | unread counters + a cursor + `pre_llm_call` |
| UI | 5-tab sidecar app (3,238 + 1,972 lines), graph replay, hive map | one `composer.top` band per composer + a standalone canvas page; no route, no chip, no frame |
| auth | global bearer + per-member `cap_v1` tokens, CSRF, scope checks | one per-start token, no CORS, no framing, read-only |
| agent doctrine | 30-line handoff skill + 143-line playbook | 130-line skill: ranks, addressing, budget |

## 1. Tool surface, action by action

### 1.1 `swarm_manage` (11 actions) — the largest gap

| Antigravity action | what it does | here |
|---|---|---|
| `init` / `create` | creates a swarm row, returns `open_board`, `http_url`, `observer_ui_url`, `role_policy` | **implicit** — the room is created by the first `hive_register(coordinator)` or by the first `subagent_start`. No board URL because the desktop route is static |
| `title` / `rename` | renames a swarm | **no equivalent** — the id is the session id; a title would be a column on a row nothing reads |
| `bind_coordinator` | stamps which conversation is the coordinator and mints/attaches its model | **no equivalent** — the coordinator is elected from lineage (`bus.coordinator_session`) and bound by the spawn that created it |
| `register_member` | writes a roster row for an already-existing conversation (IDE side), `channels` default `["*"]` | `hive_register` — but it registers a **plan** and returns `delegate_context`; the row is filled by `subagent_start` |
| `spawn_specialist` | calls Antigravity's `ConversationService/CreateConversation`, gets a real IDE conversation back, auto-registers it | `hive_register(role="specialist")` + `delegate_task` — a Hermes child, not an IDE conversation. **No remote conversation control** |
| `remove_member` | marks a member `done`/`killed` and drops it from the roster's live set | `hive_retire` — releases claims and frees the slot in the same transaction |
| `set_plan` | stores a `goal` + 1–6 `threads` + `tasks` object the whole UI renders | `hive_plan` stores `{id, title, owner}` threads and derives each state from its owner's newest post; the goal and the `tasks` objects are still missing |
| `clear_finished` | bulk-removes terminal members | **no equivalent** — `sweep_lifecycle` retires failures after an hour, and `hive_retire` frees a slot by hand |
| `channel` (list/create/subscribe/unsubscribe/archive) | topic channels, `@#topic` routing, archived-channel refusal | **partial** — a post carries `channel=`, a member carries a subscription, `hive_read`/`hive_inbox` filter on it; no channel lifecycle, no `@#topic` routing, one room |
| `close` | `closed`/`archived`, drops pending deliveries, closes members | `hive_close` — stamps `closed_ts`/`closed_by`, stops wakes, refuses new members, keeps history |
| `status` | status + board + telemetry + members + tasks + role_policy in **one** payload | `hive_status` — deliberate subset; the board goes to `/state` instead |

### 1.2 `swarm_worker` (6 actions) — the structural gap

| Antigravity action | what it does | here |
|---|---|---|
| `spawn` | starts a Hermes session over the gateway WS (or a child process), streams the turn, records artifacts; params include `n`, `tasks[]`, `fork`, `worktree`, `model`, `provider`, `base_url`, `reasoning`, `profile`, `toolsets`, `skills`, `max_turns`, `run_budget_seconds`, `role_prompt`, `return_immediately`, `wait_seconds`, `include_patch` | `hive_register` + `delegate_task`. The plugin picks the **brief**, not the model, the tools or the transport |
| `resume` | re-enters a warm session with a new prompt, reusing the task id | `hive_wake` — returns the exact `delegate_task(action="continue", subagent_id=…)` call and marks the member active. Honest: the host does the resuming |
| `switch_model` | changes the model on a live worker, lossless (warm context kept), used for quota fallback | **the one real host gap.** `delegation.model`/`provider` exist only at config level and a child's model is fixed at spawn. What a plugin can do: refuse to guess (report the wave's real model from config), and make quota fallback a *lane* move — retire, re-register with a note, wake — which keeps the roster honest instead of pretending a live swap happened |
| `status` | per-worker telemetry (tokens, tps, context bar) + task snapshot | `hive_members` + `hive_status` — lifecycle only; token telemetry lives on the desktop `/telemetry` |
| `diff` | per-turn `status --short` + `diff --stat` + bounded patch, `truncated` flag | **not built, not blocked**: the board server is a real process in the workspace, so it can run `git status --short` / `git diff --stat` itself and window the result by claim time — `hive_diff` gives evidence without worktrees. What is genuinely absent is *isolation*, not the diff |
| `kill` | task cancel → prompt.cancel → session.interrupt → optional detach → remote pgid kill → orphan sweep; `killed` true only when every abort verified | **not built, but not impossible**: `delegate_task(action="stop", subagent_id=…)` does interrupt a child, and the plugin already keeps `subagent_id` on every roster row. `hive_kill` returning that exact call closes this. It was mis-called a structural gap |

### 1.3 The rest

| Antigravity | here |
|---|---|
| `swarm_board_post(sender, summary, kind, channel, to[], details, files, reply_to, thread_id)` | `hive_post(subject, body, kind, to, reply?)` — `to` and body `@mentions` route; worker's `@primary` is refused |
| `swarm_board_read(since, seqs, status, agent, limit, mention, sender, kind, mark_read_by, include_archive, before_seq, search, full)` + `scope_action=claim/release/list` | split four ways: `hive_inbox` (cursor, advances), `hive_read` (cursor-free, pageable, searchable, scoped to the caller unless `all=true` from the primary/coordinator), `hive_claim`/`hive_release` (scope), `hive_board` (blackboard key/value — no Antigravity analogue) |
| `swarm_wait(since, mentions_only, timeout<=150)` | **no equivalent, by design.** The chat is woken by `pre_llm_call`; there is no process to park |
| `swarm_channel(action, channel, topic, members)` | **no lifecycle** — channels exist as a post field and a reader's filter, not as rows to create, archive or populate |
| `swarm_catalog(profile)` — live models/providers/skills/toolsets | **no equivalent.** The host already knows; the plugin would only be copying config |
| `swarm_workspace(get/set/git_status/git_diff/prune_worktrees)` | **no equivalent** |
| — | `hive_status`, `hive_members`, `hive_register`, `hive_wake`, `hive_retire`, `hive_close` — rank, budget and lifecycle tools the control plane folds into `swarm_manage`/`swarm_worker` |

## 2. Message model

| | Antigravity | here |
|---|---|---|
| kinds | 8 canonical: `post, question, decision, handoff, escalation, digest, ack, system` + aliases `progress, status, result, brief, info, ask, approval_request, directive, plan, blocker, alert` | 9: `directive, question, finding, progress, need_decision, task_done, verdict, steer, ack` |
| addressing | `@name`, `@prefix-N`, `@all`, `@#channel`; coordinator gets unaddressed `question/escalation/handoff/blocker`; `[done]`/`[stall]` recognised | `to=` aliases (primary/coordinator/all), lane name, session suffix; `@name` in the body; a `channel=` tags a post without addressing it (no `@#channel`); `task_done` is a kind, not a bracket tag |
| retention | unbounded in SQLite; `MAX_BOARD_MESSAGES=1000` is **dead** (legacy file path only) | newest 500 per room (`RETAIN_MESSAGES`), enforced on write |
| read model | `read_by_json` per message + per-member cursor + `mark_read_by` | per-member, per-channel cursor (`cursors(channel, last_read)`) plus a per-message `acked` row for a steer; explicit mailbox/board split |
| caps | summary/details trimmed at display; body cap 2 MiB (HTTP) | subject 140, body 2000, note 4000, brief 4000 — enforced where written |
| dead field | `messages.status` defaults `open`, nothing ever changes it | none known |

## 3. Roles and topology

| | Antigravity | here |
|---|---|---|
| roles | `primary, coordinator, worker, verifier, researcher, monitor, narrator, subagent` + IDE roles (`architect, designer, planner, consultant, reviewer, auditor, engineer, specialist`) | `primary, coordinator, specialist(engineer), leaf(worker)` — **4**, and the label cannot grant a rank |
| who may spawn | coordinator spawns workers and IDE specialists; workers may spawn tier-3 leaves via `delegate_task` if toolsets allow | only the coordinator spawns (depth 2). A worker registering anyone is refused |
| who may address the primary | specialists by design, workers via the coordinator's relay (`name-2` suffix) | the coordinator only. A worker's `@primary` is refused at every entry point |
| coordinator election | explicit: `bind_coordinator` stamps it | derived: the oldest live child at depth 1; a second coordinator is downgraded to specialist |
| budget | none published; worker count is whatever the machine tolerates | `{children_max: 6, active, pending, leaves, free, running, idle, sleeping, retired}`; a plan counts; refuses at `free == 0` |

## 4. Lifecycle

| | Antigravity `MemberState` | here |
|---|---|---|
| states | `working, waiting, idle, done, failed, canceled, killed, stopped, input_required` (**`idle` is declared and never assigned** — `models.py:90`, no writer) | `active, idle, sleeping, retired` |
| who drives | the server: `waiting` on `set_member_wait`, `working` again when the cursor advances, `done` on close, `killed` on kill, `canceled` on cancel, `stopped` on restart | the hooks: `subagent_start`/`stop`; `task_done` post; `sweep_lifecycle` for sleeping and the 1 h failure grace |
| slot semantics | none — a member is a row, a task is the unit | a slot is held while idle/sleeping and freed only by retire; a failed child is a **kept** slot |
| task states | 9 A2A states (`SUBMITTED…REJECTED`), restarts rewrite non-terminal to `FAILED` | none — the host owns task state; the bus deliberately does not model it |

## 5. The loop — the deepest difference

**Antigravity.** The coordinator is a long-lived process-level loop:

```
swarm_wait(timeout=150) -> board_read(since) -> dispatch -> post -> wait again
```

It must poll because it is a *different agent in a different process* that has to
be interrupted. Waking it is a network event: an outbox row, a lease, an SSE
frame, a `session.steer`. `runtime.py:789-807` exists purely to steer a busy
gateway target; `wakeup.py:418-521` exists purely to lease and ack deliveries.
The cost is visible everywhere: 150 s clamps, `INPUT_REQUIRED` alerts, `[stall]`
detection, a 64-subscriber SSE cap, reconnect logic for a dying gateway socket.

**Here.** There is no loop. The coordinator is a `delegate_task` child; its
turn *ends* and `task_done`/`need_decision` mail ends up in the primary's unread
count, which `pre_llm_call` turns into a one-line wake. Nothing polls, nothing
leases, nothing reconnects. The price is paid elsewhere: no streaming (no
deltas), no per-turn artifacts, and a stop that is a request the host may or may
not honour (`hive_kill`) rather than a process kill. The wake line is
at-least-once; the turn that would consume it is not.

Both are coherent. They're answering different questions: *how does a
supervisor keep 5 remote processes alive* vs *how do 6 agents in one tree talk
without flooding the chat*.

## 6. Wake / delivery

| | Antigravity | here |
|---|---|---|
| store | `deliveries` table: `(swarm, recipient, event_seq, kind)` UNIQUE, `pending/leased/acked/dropped` | none — unread = messages past the `*` cursor and past their channel's cursor, minus the seqs this member acked |
| guarantees | at-least-once: claim with 60 s lease, ack on delivery, release back to `pending` on failure | at-least-once at the line: `wakes(member, seq, times)` counts injections and the message stays unread until a cursor or an ack covers it, so the next `pre_llm_call` repeats it. No lease, no delivery row |
| dedupe | SQL UNIQUE key + in-memory 4,096-entry LRU for SSE (lost on restart) | the cursor and the `acked` row: a message is delivered once it is read or acked, and a steer acks exactly itself |
| wake scope | rules in `_insert_deliveries_for_post`: direct mention, `@all`, channel, coordinator-implicit for question/escalation/handoff, lifecycle events | rank table: primary ← its coordinator only (`need_decision`/`task_done`/`steer`), coordinator ← anyone below, workers ← anything addressed |
| steering a busy target | yes: `session.steer(urgent=True)`, `[urgent]` prefix | yes, as a message: `hive_post(kind="steer", to=<lane>)` is injected into that child's next LLM step, between its tool calls, and acked on injection |
| compaction | `post_compaction` migrates a binding, emits a one-shot reminder | `post_compaction` arms a re-inject on the next turn (observer hook → `REARM_TTL_SECONDS=900`) |

## 7. Claims

| | Antigravity | here |
|---|---|---|
| model | scope string + holder + `ttlSeconds` (3600 cap) + task/worktree, stored in `claims` | item + holder + `expires_ts` (600 default, 3600 cap) |
| conflict | `ScopeConflictError` → HTTP 409 → bridge `conflict:true` | atomic upsert; refusal returns holder + seconds left + a `hint` |
| force | `force=True` for scoped workers, 403 if a killed member tries | none — no force |
| cleanup | released by `remove_member`/close | released by `hive_retire`/`hive_close` in the same transaction |
| enforcement | advisory, plus a `pre_verify` warning if claims remain when finishing | advisory only; the board dims a claim about to lapse |

## 8. UI / UX

| surface | Antigravity sidecar (8,900 lines incl. CSS) | here (1,735 lines) |
|---|---|---|
| shell | header + 5 tabs (`overview, feed, members, graph, raw`) + a sixth `agent` inspector pane that is deliberately not in `TABS` | one `composer.top` band per composer: a summary line and a panel of tabs (feed, tasks, lanes, notes). No route, no pane, no chip; a standalone canvas page exists for the browser |
| board | search + `#seq` jump, filters (from/to/kind/channel), per-member chips, follow-scroll, incremental tail append, unread divider, `↩ #seq` reply pill, markdown with clamp | canvas: search + `#42` jump, kind/member filters, paged window, sticky chrome, rail of claims/members/notes. desktop pane: search and a sender filter over the newest 200, no jump, no paging |
| overview | rendered `view.json` narrative (narrator), system alerts, staleness badge, ack footer | **none** — no narrator concept |
| graph | mentions graph (SVG, ring/paged layout, edge weights, `@all` badges) + **replay player** (play/pause/scrub, even or real pacing, 0.5–8×) | **none** |
| hive map | hex cells with bee sprites, hashed hue per member, pan/zoom, pixel sprites | **none** |
| members | tea/crew tiles, per-member metrics, onboarding stage | member list in the rail |
| agent inspector | full transcript timeline: prompt + preamble, thinking blocks, tool cards with args/results, files changed, compaction marker, live tail, per-subagent pills | one lane's transcript on request (`/transcript`, read from `state.db` with an `after` cursor), bounded and truncated; no live tail |
| raw artifacts | board.json / meta / members / view / archive, copy button, size + line count | **none** — `/state` is the only document |
| telemetry | pulse in the header, per-member CTX/tps/cost strip, aggregate in `/board` | `/telemetry` endpoint + strip in the desktop pane (joined to `session_model_usage`) |
| polling | 1 s active / 3 s idle, ETag + 304, generation-guarded aborts, visibility pause, 150 ms retry on empty-304, 12 s liveness → "Reconnecting" | one shared `useQuery` with a 15 s stale window, viewer-scoped |
| theming | `--sw-*` token set, runtime luminance probe, light/dark re-declaration, 14 keyframes, reduced-motion kill switch | desktop tokens only (the app's own), so it inherits theme/font for free |

The sidecar wins on **inspection**: it is a forensic console for a remote swarm.
The native half wins on **integration**: it is the app's own chrome, viewer-scoped,
and cannot leak across rooms because there is no conversation id to pin.

## 9. Security

| | Antigravity | here |
|---|---|---|
| transport | loopback HTTP + optional WS; strict loopback URL validation, redirects disabled, proxy off | loopback HTTP only |
| auth | global bearer **and** per-member `cap_v1.<b64>.<hmac>` tokens bound to `members.capability_hmac`; killed members 403 | one per-start `token_urlsafe(32)`, `compare_digest`, dies with the process |
| browser attack surface | CSRF (Origin/Sec-Fetch-Site), Host allowlist, JSON content-type on writes, 2 MiB body cap, 64 SSE subscribers, IDOR-pinned conversation id, payload scope check | no CORS headers at all, Host check (rebinding), `X-Frame-Options`/`frame-ancestors` on `/canvas`, no writes at all |
| write surface | ~9 internal write routes | **zero** — every route is read-only by construction |

## 10. Agent instructions

| | Antigravity | here |
|---|---|---|
| entry | `SKILL.md`, 30 lines, `disable-model-invocation: true` — `/hermes-swarm` only | `swarm-cooperation` skill, 181 lines, loaded when the bus is in play |
| the primary's role | *stay vanilla in chat*; hand off and end the turn; relay follow-ups to the coordinator | silent but present: register the coordinator, delegate once, answer wake lines, close the wave |
| the coordinator's law | "thin dispatcher": dispatch in 1–2 turns, never read deep code, delegate research to IDE specialists and execution to Hermes workers | owns the wave, splits it into disjoint lanes, spawns ≤5, is the only channel to the chat |
| worker naming guard | names matching `research*`/`arch*`/`design*`/`plan*`/`consult*`/`verify*`/`review*`/`audit*` are rejected unless the role is IDE — a workaround because both kinds of agent share one namespace | ranks are derived from lineage, so a name can never misrepresent a role |
| verification gate | `[VERIFIER: PASS/FAIL]` required from a fresh verifier before "done" — **prose only**; no code parses the token | `hive_post(kind="verdict", subject="PASS" or "FAIL", body="of=<task_done seq>")` from somebody who did not do the work; `hive_close` refuses on a FAIL or a report with no PASS, and `force=true` records the close as unverified |
| escalation doctrine | never revert on a regression before a Frontier Researcher diagnoses it; STOP before abandoning | none — the coordinator decides |
| close policy | **never auto-close**; leave the swarm open in standby | `hive_close` after `task_done`, because a closed room is a fact |
| enforced vs prose | only three rules are code: the 150 s clamp, the `[urgent]` steer, and claim conflicts. `role_policy` is `off` by default, so even the naming guard is opt-in | most rules are code: rank matrix, worker fence, budget, one-coordinator election, slot lifecycle, closed-room refusal |

That asymmetry is the real finding: **the Antigravity swarm's strength is its
control, and its weakness is that its doctrine is documentation**, while this
one's rules are mechanical but it gives up everything that needs a process.

## 11. What the Antigravity swarm does better, and is worth taking

1. **`set_plan`** — a goal + threads + task states is the one structural thing
   this plugin lacks. A coordinator currently narrates a plan in prose; nothing
   can render progress or say which thread is blocked.
2. **`worktree` + `diff`** — per-worker isolation and a diff the coordinator can
   actually read. `delegate_task` has no worktree parameter, so this needs the
   host, not the plugin.
3. **`kill`** — a hung child is currently unkillable from inside the chat.
4. **`switch_model`** — quota fallback without losing warm context.
5. **Delivery leases** — at-least-once. A dropped wake line here is silent.
6. **`swarm_catalog`** — knowing which models exist before naming one in a brief.
7. **Channel lifecycle** — a channel you can create, archive, and address as `@#topic`. We have the field and the filter; not the object.
8. **The replay player** — a post-hoc view of who talked to whom, and when.
9. **`[done]` closeout convention** — the UI understands it; here `task_done` is
   a kind but nothing marks a thread finished.

## 12. What a chat-native swarm can build instead

The first draft of this document called most of the console's features
"impossible in a chat". That was wrong, and it was lazy: what is impossible is
the *process* machinery, not the *capability*. Three of the console's features
exist because it cannot see inside a worker — it tails a transcript and regexes
conversation ids to guess. Here the hook is in the same process as the child,
so the same capabilities come cheaper and, in one case, better.

| capability | how the console gets it | how it can be got here | status |
|---|---|---|---|
| live activity per member | tail the Antigravity transcript, parse `currentTool`/`recentTools` (`transcripts.py:392-406`) | `transform_tool_result` receives every child tool call, recorded into a 50-event ring per member → `hive_trace` + per-member `last_tool` on the board | **done in 4.3.0** |
| stall detection | transcript mtime vs 60 s/120 s budget (`transcripts.py:19`) | an active lane with no tool event and no post for 420 s → `stalled` in `hive_status` and `status.stalled` on `/state` | **done in 4.3.0** |
| a plan someone can read | `set_plan` — hand-maintained `goal`/`threads`/`tasks` JSON | `threads` table; state **derived** from the owner's newest post (`task_done`→done, `need_decision`→blocked), so it cannot drift. Rendered in the pane's Tasks tab; no goal, no task objects | **done in 4.3.0** (threads only) |
| per-lane diff evidence | per-turn worktree diff (`workers.py:233-268`) | `git status --short` + `git diff --stat` in the repo containing `workdir`, plus the lane's claims and named files. Labelled as evidence, not attribution | **done in 4.3.0** |
| a verification gate | prose: `[VERIFIER: PASS/FAIL]`, parsed by nothing (`models.py:65` only names the role) | a `verdict` kind: `PASS`/`FAIL` plus `of=<task_done seq>`, refused at post when unparseable or about no report; `hive_close` refuses on a FAIL or an unpassed report; `force=true` records "unverified" | **done** (4.3.0, hardened in 4.8.0) |
| at-least-once wake | delivery outbox, 60 s leases, ack (`db.py:2568-2649`) | a `wakes(member, seq, first_ts, last_ts, times)` row: a message stays unread until a cursor or an `acked` row covers it, so the next `pre_llm_call` repeats the oldest one and says how many times. A dropped turn is retried, no daemon | **done** (no lease: a wake is a line, not a job) |
| channels / topic filters | `messages.channel` + `channels_json` + `@#topic` | one column on the message + a subscription string on the roster; `hive_read`/`hive_inbox` filter, per-channel cursors, `@#topic` routing still absent | **done as a filter** |
| replay | graph replay player over board history (`app.js:1518-1573`) | every message has `ts` and every member has `joined/left`; a scrubber in the pane needs no new storage | not built |
| model discovery | `swarm_catalog` shells `hermes` for live models | read `config.yaml` read-only: providers, `delegation.model`, `max_concurrent_children` → a brief that names a model that exists | not built |
| mid-flight stop | `session.interrupt` + tree kill + orphan sweep | `delegate_task(action='stop', subagent_id=…)` — **shipped in 4.2.0 as `hive_kill`**, which returns the call and leaves the lane wakeable | **done** |

### 12.1 The two that really are host-only

- **Per-child worktree isolation.** `delegate_task` has no worktree parameter;
  children share the workspace. What the plugin can give instead is attribution
  (claims + time-windowed diffs), not isolation.
- **Mid-flight model switch.** `delegation.model`/`provider` are config-level and
  a child's model is fixed at spawn. The honest substitute is a *lane* move:
  retire, re-register with the model named in the brief, wake — and have
  `hive_status` report the wave's real model so a mismatch is visible instead of
  assumed away.

### 12.2 Why this is not just imitation

The console's observability is forensic: it reads another process's log files
after the fact. Here the same information is produced by the child itself, in
process, at the moment of the tool call — which means the *desktop pane can show
a live tool trace the console would have to reconstruct*. Copying the machinery
would be a mistake; copying the capability is the whole point.

## 13. Where the two agree, and that is worth knowing

- one conversation = one swarm;
- a board with kinds and name addressing rather than polling;
- claims before a shared write, with a conflict answer that names the holder;
- compaction survival;
- a cursor-free read so inspecting the board never eats the owner's mail;
- explicit close rather than inferred done;
- read-only UI over a token-guarded loopback.
