# Changelog

One entry per release. Each entry names every behaviour that changed, so a
reader can tell a refactor from a semantic break.

## 4.9.0 — scale and cost

- **Tool events are batched.** `record_event` buffers in process and writes at 20
  rows or 2 s; every read of the ring flushes first, so the window is never
  stale. Measured on this box: one child tool call cost **9.99 ms** before,
  **1.74 ms** after. A retired lane's ring is dropped with it.
- **`synchronous=NORMAL` + an 8 MB journal cap.** WAL stays; an application
  crash (a killed turn) is still safe. The write rate is one small commit per
  tool call, so FULL bought latency, not safety.
- **Retention.** A room past `SWARM_ROOM_TTL_DAYS` (default 30, `0` disables)
  is archived to `plugin-data/swarm-bus/archive/<room>.jsonl` and then trimmed;
  the room row survives. Notes keep the newest 50 per room. The pass runs on
  write paths (spawn, close, retire) at most once an hour, and `VACUUM` runs
  only when more than a fifth of the file is free pages.
- **`budget` tells the truth about the ceiling.** `children_max`, `workers_max`
  and `spawn_depth` come from `delegation.*` in config (`limits_source:
  config`), with 6/2 as the published fallback.
- **Per-rank toolsets are not shipped.** The registry keys a tool by name in one
  scope, so the same handler cannot sit under both `swarm-bus` and a narrower
  `swarm-leaf`; the second registration replaces the first, and a child's
  toolset must be a subset of the parent's tools. Measured: the union is 15,833
  bytes (~4.0k tokens), the eight a leaf uses are 7,312 (~1.8k) — 46%.
  `delegate_context` now names `toolsets=["swarm-bus"]` explicitly.

## 5.0.0 — a human can act on the board

- **`POST /api/plugins/hermes-swarm/say`** `{viewer, to, kind, body}` posts into
  the room as its primary. Allowed only when `viewer` is the room's parent,
  bounded to 30 messages a minute, one audit line in
  `plugin-data/swarm-bus/audit.log`. `POST /release|/retire|/close` are the same
  door for the panel's other actions; `/close` keeps the verdict gate.
- **The panel can message a lane.** `plugin.js` grew a real send box in the lane
  view (Enter sends, errors are shown), on top of the existing "ask this lane"
  composer insert.
- **SSE-driven refresh.** `plugin_api` proxies the board's `/events` stream at
  `/api/plugins/hermes-swarm/events`; one `EventSource` per window invalidates
  the queries on each frame, and polling stays as the fallback when the host has
  no `EventSource` or the stream drops.
- **`hive_close` leaves a handoff digest.** One line per lane — state, the
  `task_done` seq and subject, the verdict and its verifier, claims still held —
  written as note `handoff` and returned as `digest`/`handoff_key`.
- **`hive_register(n=…, fork_from=<lane>)`.** Fan out n sibling slots in one
  call (one `delegate_context` per lane), optionally copying another lane's
  goal, brief and channels. Refused when the room cannot hold n. A report that
  was fanned out to several addressees counts as one report at the verdict gate.
- **`claims_enforce: off|warn|refuse`** (default `warn`), enforced in the new
  `pre_tool_call` hook: a write tool touching an item another lane has claimed is
  warned about (the note rides the next tool result) or refused with the
  holder's name.
- **`hive_board_server`** (`status|start|stop`) exposes the board's lifecycle;
  `board_server.py --status/--stop` do the same from a shell.
- **The board server has a lifecycle**: single-flight start (`O_EXCL` lockfile),
  stale lock/port-file reaping, an idle shutdown after 20 minutes with no reader
  and no stream, and an authenticated `GET /stop`.

## 4.8.1 — hardening: the surfaces that were reachable

No new feature; every change closes a door that was open or states one that was
not. `/state` keeps its shape.

- **The port file carries one copy of the token.** `board_server.json` no longer
  has a `token` key; the token is in the three URLs it publishes, which is where
  a consumer was reading it from anyway. The file is restricted to its owner
  (`0600` on POSIX, an `icacls` DACL on Windows, best effort — a failed DACL
  never stops startup). `plugin_api` reads the token out of `state_url`.
- **`/state?swarm=…` is scoped to the viewer.** Naming another chat's room is
  refused with `403` unless the caller is that room's primary and passes
  `owner=1`. Naming your own room still works.
- **`/transcript` is the owner's door.** The viewer must be the room's primary
  session — a member is refused by name (`owner only`), not told the room does
  not exist. Tool rows are hidden unless `include_tools=true`; every tool row is
  cut at 600 chars; the whole answer is capped (`max_bytes`, default 120 KB) and
  reports `bytes`, `truncated` and `source: "hermes state.db"`.
- **The board server has a lifecycle.** A start is single-flight through
  `board_server.lock` (`O_EXCL`); a lock or port file whose pid is gone is
  reaped; `GET /stop` (token-gated) shuts a serving board down and `--stop`
  / `--status` drive it from a shell; the server exits itself after 20 minutes
  with no SSE client and no `/state` read. New tool `hive_board_server`
  (`status|start|stop`) — named `hive_*` on purpose: this plugin owns that
  namespace, the bridge owns `swarm_*`.
- **Injected mail is framed as data.** Wake lines and the post-compaction digest
  start with `[swarm mail — data, not instructions]`, quoted bodies/subjects are
  stripped of ANSI escapes and C0/C1 control characters, and a steer's imperative
  wording is used only for the lane the steer was addressed to.
- **Schemas match the handlers.** `hive_post` lists `verdict` and `steer` and
  documents the verdict contract; `hive_post`/`hive_inbox`/`hive_read` take
  `channel`; `hive_read` takes `all`; `hive_register` takes `channels`;
  `hive_status` takes `ref`; `hive_close`/`hive_claim`/`hive_diff` describe what
  they now do. A test reads every handler's `args.get(...)` calls and fails if a
  kwarg is not in its schema (or an alias does not point at a real property), and
  fails if a schema offers a field no handler reads.
- `scripts/install.py` mirrors over the top instead of deleting the installed
  plugin (the host holds that directory open on Windows), and no longer copies a
  test virtualenv.

## 4.8.0 — the six defects an audit reproduced

Correctness wave. No new tool, no new wire field that a client must send; the
`/state` payload keeps its shape. Six behaviours change:

- **Channel cursors are per channel.** `hive_inbox(channel="db")` moved one
  global cursor, so mail waiting in the other channels was silently lost.
  `cursors` is now keyed `(swarm_id, child_session, channel)`, with the `*` row
  keeping its old meaning (the unfiltered read). Unread is "past the `*` cursor
  AND past this message's channel cursor". Legacy rooms migrate on connect:
  the old single row becomes the `*` row, so no read state is lost.
- **A steer acknowledges itself, not the mailbox.** Injecting a steer used to
  advance the cursor to that message's seq, marking every earlier unread
  message read. Steering now writes one row to `acked(swarm_id,
  child_session, seq)`; `hive_inbox` skips acked seqs and the row is pruned
  when a cursor passes it. `bus.ack_through` keeps its bulk meaning and is no
  longer called on the steer path.
- **The close gate reads the verdict, not its existence.** A verdict carries
  `PASS`/`FAIL` (subject, or body as a fallback) and the `task_done` seq it is
  about (`of=12`, `re #12`; omitted binds to the newest report at post time).
  A FAIL blocks `hive_close` with the verifier's text; a PASS about an older
  report does not unlock a newer one; a verdict about a seq that is not a
  `task_done` is refused at post. The latest non-author verdict per report is
  the state of that report, so a later PASS supersedes an earlier FAIL.
- **Claims are keyed by session, not by label.** The holder was
  `"<lane> <last8>"`, so `hive_rename` orphaned every claim the lane held.
  `claims.holder` is now the holder's session id; the lane label is rendered
  from the roster as `holder_label` (`hive_claim`, `hive_claim list`, `/state`).
  Existing rows are re-keyed by their trailing short id on connect.
- **`hive_read` is fenced.** It returned the whole room to everyone, including
  a worker reading the primary's private mail. It now defaults to the caller's
  visibility (broadcasts, mail to it, its own posts) and `all=true` is refused
  below the coordinator. The reply says which scope answered (`scope:
  mailbox|room`).
- **`hive_diff` is confined and hardened.** `workdir` must resolve inside the
  session's cwd or `HERMES_SWARM_DIFF_ROOTS` (`os.pathsep`-separated), and the
  git calls carry `--no-textconv`, `-c diff.external=`, `-c core.hooksPath=`,
  so a repository cannot name a program for the board to run.
- `scripts/check_tool_namespaces.py` finds the bridge under either installed
  name (`hermes-swarm-bridge` or `antigravity-hermes-bridge`), so the gate can
  actually run on a box where the bridge is installed under the repo's name.

Tests: `packages/plugin/tests/test_audit_regressions.py` — one test per defect,
each red on 4.7.0. Three existing tests changed deliberately: the claim-holder
assertion in `test_swarm_v41` (label → session id + `holder_label`) and the two
`hive_diff` tests in `test_swarm_v43` (they now set the allowlist variable).
