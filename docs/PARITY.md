# PARITY — Antigravity swarm (reference) vs Hermes swarm (ours)

Read-only audit, 2026-12-04. Reference paths are relative to `C:/Users/<user>/Projects/MAHDI-AQ/hermes-swarm`;
ours are relative to this repo. `packages/mcp` **exists** here as a minimal stdio MCP (8 tools, one room, no HTTP);
what we still do not have is the reference's HTTP **control plane** and Node sidecar (`docs/ARCHITECTURE.md` §drop).
Effort: S ≤ 1 day, M ≈ 2–4 days, L ≈ 1–2 weeks, `—` = nothing to do.

## 1. Feature inventory

| feature | what it does in the reference (file:line) | ours | where in ours | effort | why it matters |
|---|---|---|---|---|---|
| Topology: primary → peers (coordinator + specialists) → leaves | 3 tiers, IDE specialists + Hermes workers on one board (`docs/ARCHITECTURE.md:9-14`) | have (v3: peers under the primary) | `docs/ARCHITECTURE.md:3-42` | — | same isolation rule, minus the IDE tier |
| Depth-2 registry (role-tiered roster) | `register_member` (`packages/mcp-server/board.py:513`), tier filter `board.py:827` | have | `packages/plugin/tools.py:427` (refusal), `bus.py:331` | — | a specialist that spawns makes the tree unreadable |
| Spawn a worker with a role and a goal | `swarm_worker(action="spawn")` (`server.py:959`), prompt built in `runtime.py:556` | have (different mechanism) | `tools.py:369,427` — slot + brief, spawn is `delegate_task` | — | the board shows plan vs reality before anyone runs |
| resume / switch_model / steer a live worker | `runtime.py:586,607,578` | partial (v3: resume) | `hive_wake` returns `delegate_task(action="continue", subagent_id=…)`; no switch_model/steer | M | a finished peer is resumed instead of replaced; model switching still needs a fresh spawn |
| Fan-out `n` and context `fork` | `runtime.py:556` (`n`, `fork_from`), seed at `:296` | missing | — | M | five identical lanes currently cost five hand-written briefs |
| Board kinds + per-swarm `seq` | `post_message` (`board.py:335`), 7 kinds | have | `bus.py:45,402` | — | the mail model itself |
| `@peer` / `@all` / `@#channel` addressing | mention scan `db.py:389,411`; routing `board.py:486,850` | have (v3: names + `all`) | `tools.py:113` resolves a peer **name** in every direction; `all` broadcasts; no `#channel` | S | peer addressing needs no session suffix, so agents stop broadcasting instead |
| Cursor-free read (`since`, `seqs`, `search`, `full`) | `swarm_board_read` (`server.py:1187`, `board.py:376`) | partial | `bus.py:563` (inbox advances cursor), `bus.py:602` (recent = 10) | S | re-reading the board must not eat the owner's mail; only the UI can do it today |
| Scope claims: atomic conflict answer + TTL | `claim_scope` (`board.py:654`), `409` semantics | have | `bus.py:668` (atomic upsert), `:707` release | — | two agents editing one file is the default failure |
| Claims visible in the UI | raw-tab JSON only (`app.js:1605`) | have (better) | `packages/board/index.html:263`; `plugin.js:271` | — | we already beat the reference here |
| Wake-up at turn boundary, scoped by role | `swarm_wait` (`server.py:1276`), deliveries (`http_server.py:2914`) | have | `__init__.py:349,403` (`pre_llm_call`) | — | one line, never specialist chatter to the primary |
| Blocking wait / long-poll with lease + ack | `GET /internal/deliveries/wait` (`http_server.py:2914-2955`), `swarm_tools.py:449` | missing | — | M | a waiting coordinator burns a turn per poll; ours has no way to block |
| Session binding across compaction | `bind_session` / `unbind_session` RPC (`gateway_client.py:270,275`), `migrate_compaction` (`swarm_tools.py:168`) | partial | `__init__.py:426` re-arms the line | M | ours survives compaction only if the session id is unchanged; no old→new migration |
| Kill: gateway interrupt + process tree + orphan sweep | `kill_worker` (`runtime.py:653`), sweep (`:704`), `session.interrupt` (`gateway_client.py:343`) | missing | — | L | a runaway lane is currently stoppable only by the human; needs a host interrupt API (unverified) |
| Kill fence + `403` for stale workers | `http_server.py:338`, fence `swarm_tools.py:558` | missing | — | M | only meaningful once kill exists |
| Bearer capability tokens (`cap_v1.*`) | `runtime.py:86`, `http_server.py:317` | deliberate drop (capability model); a per-start loopback token instead | `board_server.py` `_token_ok` | — | the capability model defends a multi-tenant service; we mint one secret per start for one local reader |
| MCP control plane (7 tools) + Node sidecar | `server.py:359-1276`, routes `http_server.py:3072-3092` | partial: stdio MCP only | `packages/mcp` (8 tools, one room, no HTTP, no sidecar); in-process tools in `packages/plugin` | — | an external client gets in without a second HTTP transport |
| Per-worker model / provider / reasoning / effort | `server.py:960-975`, `models.py:500` | missing | — | L | blocked on a per-call knob `delegate_task` does not have |
| Per-worker git worktree | `worktree.py`, `runtime.py:556` (`worktree=`) | missing | — | M | claims are advisory; two lanes in one tree still clobber |
| Aggregated git status / diff / prune | `swarm_workspace` (`server.py:378`), `diff_worker` | missing | — | M | the coordinator cannot verify a lane's patch from the board |
| `set_plan` publication (goal / tasks / threads) | `board.py:704`, `server.py:850` | partial | `bus.py:741` slots, `status()` "plan" | M | planned lanes exist; the goal and thread structure do not |
| Explicit close / clear_finished | `server.py:876,856`, `board.py:580` | missing | — | S | "done" is terminal-by-inactivity (`docs/BOARD-UI-SPEC.md:155`), so a reopened wave reads wrong |
| Telemetry strip (pure / cached / CTX / t/s / $) | `telemetry.py:1-20`, strip `app.js:869-917` | missing | — | L | the honest ctx/cost signal; no bus field exists to fake it |
| Read-only live conversation tabs (`?mode=ro`) | `http_server.py:2297`, `transcripts.py:531`, `app.js:2065` | missing | — | L | watching a lane work is the reference's best feature |
| Board filters, `#seq` jump, windowing, sticky | `app.js:956,1848,1161`; `docs/UI_GUIDE.md:14` | have (canvas) / partial (desktop) | `index.html:705,461,290,41`; `plugin.js:369` (kind+sender filters, page 40, no search, no jump) | S | the 560 px pane is the surface people actually leave open |
| Archive roll-off + raw endpoints | 1000-msg window / `board_archive.jsonl` (`docs/ARCHITECTURE.md:22`), `http_server.py:3073` | missing | `bus.py:611` (200-row window) | M | a long wave silently loses its first half |
| Graph / Overview / Raw tabs | `docs/UI_GUIDE.md:41-43` | deliberate drop | — | — | no edge set, no narrator artifact (see §3) |
| Screenshot frames (`/board/frame`, ≤ 8 MiB) | `docs/ARCHITECTURE.md:23` | missing | — | S | serves bytes from disk for an IDE-only artifact |
| `pre_verify` unreleased-claim warning | `swarm_tools.py:604`, hook `hermes-bridge/__init__.py:46` | missing | — | S | a lane finishing while holding a lock is invisible until the next claim conflicts |
| `role_policy` (ide-only roles, reject) | `role_policy.py`, `docs/CONFIGURATION.md:45` | n/a | — | — | policy for a mixed IDE/Hermes estate; we have one worker tier |

## 1b. Shipped since this audit (4.1.0)

Rows 18, 19, 33 and 36 above are done — `hive_read` (cursor-free, pageable,
searchable), `@mention` routing in a post body, `hive_close` with its stamp on
`/state`, and search plus `#seq` jump in the desktop board. Each has tests in
`packages/plugin/tests/test_swarm_v41.py`.

## 2. Ranked build order — next three waves

**Wave 1 — shipped in 4.1.0** (kept for the reasoning, not as a to-do)

1. **Cursor-free `swarm_read`** (S). Add `since/limit/search/seqs` over `messages_window`, no cursor write.
   Unblocks: any agent re-reading the board without consuming mail — today only the UI can (`bus.py:611`).
   Cost: one handler, one schema, four tests; the query already exists.
2. **Mention parsing + `@all`** (M). Tokenize `@name` in `body`, resolve through `_resolve_addressee`, refuse
   ambiguity by name. Unblocks: peer addressing without session suffixes (`tools.py:98`).
   Cost: ~150 LOC in `bus.py`/`tools.py`, plus a `to` vs mention precedence rule.
3. **`pre_verify` claims warning** (S). Refuse-or-warn when the caller holds an unreleased claim.
   Unblocks: no silent lock leak at turn end (reference `swarm_tools.py:604`). Cost: one hook, one test.
4. **Desktop surface parity** (S). Search and `#seq` jump in `plugin.js`; kind and sender filters already match the
   canvas (`plugin.js:369`), which has the jump predicate to port (`index.html:705-733`). Unblocks: a usable
   560 px pane at 200 rows.
5. **Explicit close** (S). A `close` action that stamps the room and is read by `status()`.
   Unblocks: a truthful `done`, instead of inferred inactivity.

**Wave 2 — the coordination loop (≈ 3 weeks, one new mechanism each)**

6. **`swarm_wait` + delivery lease** (M). Blocking wait on head-seq with a timeout, lease and ack, honouring the
   `need_decision`/`task_done` scope. Unblocks: a coordinator that waits instead of polling; without it the
   turn-boundary wake (`__init__.py:403`) is the only signal. Cost: one table or a poll loop plus the hook interplay.
7. **Kill / interrupt with fence** (L). *Verify first* whether the host exposes an interrupt for a `delegate_task`
   child — nothing in our tree does. If it does: revoke the member, fence its tools (`403`-equivalent in
   `tools.py`), sweep its slots and claims. Unblocks: bounded failure. Without it a runaway lane outlives the wave.
8. **Worktree + diff per child** (M). `worktree=True` on spawn, `git diff` per lane folded into `hive_status`.
   Unblocks: two lanes writing one tree (claims only warn). Cost: worktree lifecycle, cleanup, Windows path cases.
9. **`set_plan`** (M). Publish `{goal, tasks, threads}`; render it above the feed and in `status()`. Unblocks:
   plan vs reality; the slots half already exists (`bus.py:741`). Cost: schema + one board panel.

**Wave 3 — the observability tier (≈ 3 weeks, one shared reader)**

10. **Read-only `state.db` reader** (L). Session list, per-session turns, tool calls, compaction boundaries
    (`transcripts.py:531` is the reference's shape). Unblocks both items below; it is the whole cost.
11. **Telemetry strip** (M on top of 10). pure/cached/CTX/t/s once the reader exists. Do not ship counters labelled
    as tokens — `docs/BOARD-UI-SPEC.md:111` is right that the bus has no such field.
12. **Conversation tabs** (M on top of 10). Per-member read-only transcript, opened from the members rail.
13. **Archive pagination** (M). Roll messages past the 200-row window into a JSONL and page them from the board.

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
4. **Hive graph + replay scrubber.** The bus stores one optional `to_child` per message (`bus.py:611`) — no mention
   graph, no plan threads. `hive.js` is 133 KB of canvas for an edge set we cannot populate.
5. **Overview tab from `view.json`.** It renders an agent-published artifact; we have no narrator and no artifact,
   so the tab would display a status nobody wrote.
6. **Screenshot frames (`/board/frame`).** The reference serves IDE image references; our messages carry text and
   paths. A loopback server that returns arbitrary bytes from disk is an exfiltration path with no consumer.
7. **A spawn RPC.** `delegate_task` is the only spawn (`docs/ARCHITECTURE.md:110`) and that is what keeps budget,
   parenting and model policy in one place. Per-worker model selection is therefore deferred, not refused: it needs
   that RPC, and it should be built only when lane cost — not lane capability — is the constraint.
