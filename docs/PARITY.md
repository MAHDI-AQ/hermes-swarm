# PARITY — Antigravity swarm (reference) vs Hermes swarm (ours)

Reference paths are relative to `C:/Users/<user>/Projects/MAHDI-AQ/hermes-swarm`;
ours are relative to this repo, at 5.0.0. `packages/mcp` **exists** here as a minimal stdio MCP (8 tools, one room, no HTTP);
what we still do not have is the reference's HTTP **control plane** and Node sidecar (`docs/ARCHITECTURE.md` §drop).
Effort: S ≤ 1 day, M ≈ 2–4 days, L ≈ 1–2 weeks, `—` = nothing left to do.

## 1. Feature inventory

| feature | what it does in the reference (file:line) | ours | where in ours | effort | why it matters |
|---|---|---|---|---|---|
| Topology: primary → peers (coordinator + specialists) → leaves | 3 tiers, IDE specialists + Hermes workers on one board (`docs/ARCHITECTURE.md:9-14`) | have (peers under the primary) | `docs/ARCHITECTURE.md` §Topology | — | same isolation rule, minus the IDE tier |
| Depth-2 registry (role-tiered roster) | `register_member` (`packages/mcp-server/board.py:513`), tier filter `board.py:827` | have | `hive_register` refuses a member below depth 1; `bus.member_depth` derives the rank from lineage | — | a specialist that spawns makes the tree unreadable |
| Spawn a worker with a role and a goal | `swarm_worker(action="spawn")` (`server.py:959`), prompt built in `runtime.py:556` | have (different mechanism) | `hive_register` — a pending slot plus a `delegate_context` brief; the spawn is `delegate_task` | — | the board shows plan vs reality before anyone runs |
| resume / switch_model / steer a live worker | `runtime.py:586,607,578` | have (resume, steer); no switch_model | `hive_wake` returns `delegate_task(action="continue", subagent_id=…)`, or posts a `steer` when the lane is still running; `hive_post(kind="steer", to=<lane>)` needs no wake at all | S | a finished peer is resumed and a running one is steered; only the model stays fixed at spawn |
| Fan-out `n` and context `fork` | `runtime.py:556` (`n`, `fork_from`), seed at `:296` | have | `hive_register(n=…, fork_from=<lane>)`: n slots in one call, one `delegate_context` each, goal/brief/channels copied from the forked lane; the 6-child ceiling still refuses an n the room cannot hold | — | five identical lanes used to cost five hand-written briefs |
| Board kinds + per-swarm `seq` | `post_message` (`board.py:335`), 7 canonical kinds | have (9 kinds) | `bus.KINDS`; `messages.id` is the per-room seq | — | the mail model itself |
| `@peer` / `@all` / `@#channel` addressing | mention scan `db.py:389,411`; routing `board.py:486,850` | have (names, `all`, channels); no `@#topic` routing | `hive_post` resolves a lane name in every direction, `all` broadcasts, `@lane` in the body routes; a `channel=` tags the post and `hive_read`/`hive_inbox` filter on it | S | peer addressing needs no session suffix, so agents stop broadcasting instead |
| Cursor-free read (`since`, `seqs`, `search`, `full`) | `swarm_board_read` (`server.py:1187`, `board.py:376`) | have | `bus.read_window` + `hive_read`: `since`/`before`/`query`/`limit`, no cursor write, scoped to the caller unless `all=true` from the primary or coordinator | — | re-reading the board must not eat the owner's mail |
| Scope claims: atomic conflict answer + TTL | `claim_scope` (`board.py:654`), `409` semantics | have | `bus.claim` (atomic upsert) / `bus.release`; holder is a session id, `holder_label` is rendered from the roster | — | two agents editing one file is the default failure |
| Claims visible in the UI | raw-tab JSON only (`app.js:1605`) | have (better) | `index.html` claims rail; `plugin.js` tasks tab (claims, threads, pending slots) | — | we already beat the reference here |
| Wake-up at turn boundary, scoped by role | `swarm_wait` (`server.py:1276`), deliveries (`http_server.py:2914`) | have | `__init__._wake_line` called from `pre_llm_call`; a steer's text is injected and that one message acked | — | one line, never specialist chatter to the primary |
| Blocking wait / long-poll with lease + ack | `GET /internal/deliveries/wait` (`http_server.py:2914-2955`), `swarm_tools.py:449` | missing | — | M | a waiting coordinator burns a turn per poll; ours has no way to block |
| Session binding across compaction | `bind_session` / `unbind_session` RPC (`gateway_client.py:270,275`), `migrate_compaction` (`swarm_tools.py:168`) | partial | `post_compaction` re-arms the line for the same session id | M | ours survives compaction only if the session id is unchanged; no old→new migration |
| Kill: gateway interrupt + process tree + orphan sweep | `kill_worker` (`runtime.py:653`), sweep (`:704`), `session.interrupt` (`gateway_client.py:343`) | partial (stop, no sweep) | `hive_kill` returns `delegate_task(action="stop", subagent_id=…)` and marks nothing; the host stops the child, so a stopped lane lands `idle` and stays wakeable | S | a runaway lane is stoppable from the chat; its orphan processes are the host's problem |
| Kill fence + `403` for stale workers | `http_server.py:338`, fence `swarm_tools.py:558` | missing | — | M | only meaningful once a stopped member can still call tools; today `delegate_task(stop)` ends its turn |
| Bearer capability tokens (`cap_v1.*`) | `runtime.py:86`, `http_server.py:317` | deliberate drop (capability model); a per-start loopback token instead | `board_server.py` `_token_ok` | — | the capability model defends a multi-tenant service; we mint one secret per start for one local reader |
| MCP control plane (7 tools) + Node sidecar | `server.py:359-1276`, routes `http_server.py:3072-3092` | partial: stdio MCP only | `packages/mcp` (8 tools, one room, no HTTP, no sidecar); in-process tools in `packages/plugin` | — | an external client gets in without a second HTTP transport |
| Per-worker model / provider / reasoning / effort | `server.py:960-975`, `models.py:500` | missing | — | L | blocked on a per-call knob `delegate_task` does not have |
| Per-worker git worktree | `worktree.py`, `runtime.py:556` (`worktree=`) | missing | — | M | claims are advisory; two lanes in one tree still clobber |
| Aggregated git status / diff / prune | `swarm_workspace` (`server.py:378`), `diff_worker` | partial (status + diffstat) | `hive_diff`: `git status --short` and `git diff --stat` in the repo containing `workdir`, plus the lane's claims and named files; confined to cwd / `HERMES_SWARM_DIFF_ROOTS` and run with `--no-textconv`, `-c diff.external=`, `-c core.hooksPath=` | S | the coordinator can see the tree's state, not a lane's patch |
| `set_plan` publication (goal / tasks / threads) | `board.py:704`, `server.py:850` | partial (threads) | `hive_plan` stores `{id, title, owner}` and derives each state from its owner's newest post; no goal field, no task objects | S | thread structure exists and cannot drift; the goal line and task objects do not |
| Explicit close / clear_finished | `server.py:876,856`, `board.py:580` | have (close); no bulk clear | `hive_close` stamps `closed_ts`/`closed_by` and refuses new members. Clearing is per member (`hive_retire`), and `member=slot:<id>` cancels a plan that never spawned | — | "done" is something somebody wrote |
| Telemetry strip (pure / cached / CTX / t/s / $) | `telemetry.py:1-20`, strip `app.js:869-917` | partial (no CTX, no t/s) | `/api/plugins/hermes-swarm/telemetry`: `session_model_usage` joined to the roster — pure, cached, cacheWrite, out, calls, cost, cache-hit rate; context size is not stored, so it is not shown | S | cost and cache are honest numbers; CTX and t/s have no source |
| Read-only live conversation tabs (`?mode=ro`) | `http_server.py:2297`, `transcripts.py:531`, `app.js:2065` | partial (no live tail) | `/api/plugins/hermes-swarm/transcript` reads `state.db` read-only for one lane, bounded and paged with `after`; the pane re-reads, nothing streams | S | a lane can be inspected where it ran; watching it work in real time is the reference's edge |
| Board filters, `#seq` jump, windowing, sticky | `app.js:956,1848,1161`; `docs/UI_GUIDE.md:14` | have (canvas) / partial (desktop) | `index.html`: search, `#42` jump, kind + member filters, paged window, sticky chrome. `plugin.js`: search and a sender filter over the newest 200, no jump, no paging | S | the 560 px pane is the surface people actually leave open |
| Archive roll-off + raw endpoints | 1000-msg window / `board_archive.jsonl` (`docs/ARCHITECTURE.md:22`), `http_server.py:3073` | missing | `RETAIN_MESSAGES` trims at 500 on write; `/state` serves the newest 200 (`FEED_LIMIT`) | M | a long wave loses its first half, by design |
| Graph / Overview / Raw tabs | `docs/UI_GUIDE.md:41-43` | deliberate drop | — | — | no edge set, no narrator artifact (see §3) |
| Screenshot frames (`/board/frame`, ≤ 8 MiB) | `docs/ARCHITECTURE.md:23` | missing | — | S | serves bytes from disk for an IDE-only artifact |
| `pre_verify` unreleased-claim warning | `swarm_tools.py:604`, hook `hermes-bridge/__init__.py:46` | missing | — | S | a lane finishing while holding a lock is invisible until the next claim conflicts |
| `role_policy` (ide-only roles, reject) | `role_policy.py`, `docs/CONFIGURATION.md:45` | n/a | — | — | policy for a mixed IDE/Hermes estate; we have one worker tier |

## 1b. Shipped

Done since the table was written: resume and steer, `hive_read`, `hive_kill`,
`hive_diff`, `hive_close` with its stamp on `/state`, and the canvas's search,
`#42` jump, kind/member filters and paged window. The desktop pane got search and
a sender filter — not the jump, not paging. Later waves added what the table had
no row for: the `verdict` kind with the close gate, `hive_plan` threads,
`/telemetry` and `/transcript` behind the gateway, and a `channel` on every post
with per-channel cursors.

## 2. Ranked build order — what is left

Shipped, and therefore not a to-do: cursor-free `hive_read`; `@mention` routing
and `all`; `hive_close`; `verdict` and the close gate; `hive_plan` threads;
`hive_diff` (status plus diffstat, confined); `hive_kill` (the host's stop);
desktop search and a sender filter; the canvas's `#42` jump, filters and window;
`/telemetry`; `/transcript`.

**Wave 1 — cheap, one mechanism each**

1. **A blocking wait** (M). A wait on head-seq with a timeout, honouring the
   `need_decision`/`task_done` scope, is the one thing the reference's long-poll
   buys that a hook cannot: a coordinator that waits instead of ending its turn.
   Without it the turn-boundary wake (`pre_llm_call`) is the only signal.
2. **Desktop filter parity** (S). Kind filter, `#42` jump and a windowed feed in
   `plugin.js`; the canvas has all three and is the place to port them from.
3. **A goal on the plan** (S). `hive_plan` stores `{id, title, owner}` per
   thread; a wave-level goal is one more column, while the reference's `tasks`
   objects remain unmodelled.

**Wave 2 — each one needs something the host does not expose yet**

4. **Worktree + diff per child** (M). `delegate_task` has no worktree parameter,
   so two lanes in one tree still clobber; claims only warn. Blocked on the host,
   not on the bus.
5. **Kill fence** (M). `hive_kill` asks the host to stop a child; fencing a
   stopped member's tool calls with a `403`-equivalent needs a tool-level veto the
   plugin does not have.
6. **Per-worker model / provider / reasoning** (L). `delegation.model` and
   `provider` are config-level, and a child's model is fixed at spawn: this needs
   a per-call knob on `delegate_task`.

**Wave 3 — the observability tier**

7. **A live tail** (M). `/transcript` reads one lane's conversation from
   `state.db` with an `after` cursor; making the pane follow it needs a stream the
   desktop already knows how to hold (`/events` is the shape).
8. **CTX and t/s** (M). Cost, cache and call counts come from
   `session_model_usage`; context size and tokens-per-second are not stored
   anywhere, so they stay absent until a source exists. Do not print counters
   labelled as what they are not.
9. **Archive pagination** (M). `RETAIN_MESSAGES` trims at 500 on write; a JSONL
   roll-off with a paged reader is the reference's answer, and the read side has
   to exist before the roll-off is worth writing.

## 3. Deliberately NOT build

1. **MCP control plane + Node sidecar.** The reference spends `http_server.py` 3.3k lines and `server.py` 1.4k
   lines to expose over HTTP what Hermes calls in-process. Two transports means two auth models, two error shapes
   and two places a message can be lost. What we do ship is `packages/mcp`: stdio, one room, eight tools, no HTTP,
   no sidecar, nothing in the swarm depending on it. The seam for anything richer stays the JSON contract in
   `docs/BOARD-API.md`.
2. **Bearer `cap_v1` capability tokens and per-worker `403` fences.** Those model a multi-tenant gateway; we have one
   local reader. The board server binds `127.0.0.1`, refuses any non-loopback `Host` header, and mints one token per
   start that every route requires (`board_server.py` `_token_ok`) — enough to stop a page that scanned the port,
   without rotation, scope or a revocation list. Revisit only if the server binds off-loopback or is proxied.
3. **IDE specialist tier and `ide_only_roles` enforcement.** There is no IDE in the loop and one worker tier, so
   the policy has nothing to separate (`docs/CONFIGURATION.md:45` exists to keep frontier models out of execution
   roles in a mixed estate).
4. **Hive graph + replay scrubber.** The bus stores one optional `to_child` per message, and a thread is three
   columns (`id, title, owner`) — no mention graph, no edge set. `hive.js` is 133 KB of canvas for data we cannot
   populate.
5. **Overview tab from `view.json`.** It renders an agent-published artifact; we have no narrator and no artifact,
   so the tab would display a status nobody wrote.
6. **Screenshot frames (`/board/frame`).** The reference serves IDE image references; our messages carry text and
   paths. A loopback server that returns arbitrary bytes from disk is an exfiltration path with no consumer.
7. **A spawn RPC.** `delegate_task` is the only spawn (`docs/ARCHITECTURE.md` §Spawn) and that is what keeps budget,
   parenting and model policy in one place. Per-worker model selection is therefore deferred, not refused: it needs
   that RPC, and it should be built only when lane cost — not lane capability — is the constraint.
