# Changelog

One entry per release. Each entry names every behaviour that changed, so a
reader can tell a refactor from a semantic break.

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
