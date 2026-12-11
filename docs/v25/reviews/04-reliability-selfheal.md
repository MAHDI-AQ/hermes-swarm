# 04 — Reliability & self-healing review

**Frozen artifact:** `8eec919` (working tree has in-flight fixes; this review is of the committed SHA only).
**Lens:** reliability and self-healing. Assume any agent can stall, crash, lie, or overreach, and that the
system must recover without an operator babysitting it.
**Method:** read-only static review of the frozen tree (`git archive 8eec919`), cross-checked against the
already-recorded, command-verified waves (`scale.json`, `data.json`, `git.json`, `api.json`). No code,
install, git write, swarm tool call, or model call was made. Because `8eec919` is a docs-only commit over
`5e78998` (`git show --stat 8eec919` = 5 docs files), every command result recorded at `5e78998` is
evidence for the same code this review reads.

**Verdict: NOT READY.** The self-healing machinery is real and unusually well designed — restart reconcile,
zombie recovery, a bounded nudge ladder, monotonic deques for nudge budgets, idempotent step submit — but
four failure classes break the "no babysitting" property: (a) recovery decisions are made from wall-clock
timestamps and from in-process liveness only, so the system can reclaim a *live* member; (b) a crash inside
the two-phase close wedges a room with no automatic path out; (c) close still reports verified success while
discarding every lane's work; (d) the watchdog itself has no supervisor, and delivery failures are counted
as successful nudges, so a transient runtime gap is converted into a human-required pause.

| # | Sev | Finding |
|---|---|---|
| R-01 | **P0** | Close discards `integrate_scope_worktrees`' result and then deletes the worktrees → `ok:true, verified:true` with zero landed work (same defect as GIT-07; reliability consequence is the part added here) |
| R-02 | **P1** | Leases and every stall rule use wall clock: a forward step mass-expires live claims; a backward step silences S1–S5 for the whole skew window (SCALE-04, confirmed at `8eec919`) |
| R-03 | **P1** | A crash between `scope_mark_closing` and `scope_close` wedges the scope in `closing` forever: the watchdog only scans `open`, boot reconcile ignores scopes, and re-close is refused while steps are non-terminal |
| R-04 | **P1** | Cross-process liveness is DB-timestamp-only; sweep in process A reclaims process B's live member after 45 s (heartbeat policy is 120 s / 300 s) and releases its claims. The sharded sidecar union that already solves this is not consulted |
| R-05 | **P1** | The nudge ladder counts *undeliverable* nudges (`wake_teammate` refused, `loop_driver` absent), then escalates to a human pause and latches `watchdog_muted` — a transient delivery failure becomes a permanent stall |
| R-06 | **P1** | The watchdog daemon thread has no outer exception guard, no supervisor, and no health consumer; a dead or wedged thread is silent and nothing restarts it |
| R-07 | **P1** | Cancellation is advisory only: no process-tree kill, and close/cancel delete worktrees (and prune git admin) while a child may still be executing a long tool |
| R-08 | **P1** | No run-generation fence on submit: after reclaim, a step with `child_session=NULL` accepts a `done` from any session, so a late runner can close work it no longer owns |
| R-09 | **P2** | Frozen sweep is unbounded (no time budget, no cursor), does O(scopes) N+1 queries, and opens a fresh connection per partition every 10 s tick (SCALE-08) |
| R-10 | **P2** | Any open human escalation blinds *all* recovery for the scope, including releasing claims of provably dead peers |
| R-11 | **P2** | S1 `continue` defers every remaining zombie in the roster by one tick; WAL/retention throttle is wall-clock based |
| R-12 | **P2** | `_ACTIVE_CLOSING_MARKS` is process-local, so two processes can close the same scope concurrently (double integrate + worktree cleanup race) |
| R-13 | **P2** | `hive_post` has no replay idempotency (submit does), so a retried tool call duplicates board messages and can re-open resolved tickets |

---

## 1. What the system gets right

These are not politeness: each one is a load-bearing property that the findings below rely on or attack.

1. **Restart reconcile is real and targeted.** `reconcile_stale_active_on_boot` (`_bus/roster.py:568-625`)
   retires unborn `spawning:` placeholders (`orphaned=1`), converts prior-epoch / dead-PID active rows to
   `waiting`, deletes their claims with `boot_reconcile` audit rows, and requeues the active step **without
   consuming an attempt**. `_reconcile_on_boot` (`_hooks/db_queries.py:709`) enumerates lineage roots, so
   this runs for every active partition at plugin load, not just the current one.
2. **Recovery is attempt-aware.** S1 distinguishes `restart_orphan` from `runtime_crash` using
   `owner_pid`, `boot_epoch_id`, and pre-boot `started_ts` (`_watchdog/sweep.py:197-206`) and, at
   `attempt >= max_attempts`, requeues a gateway-restart orphan *without* burning the attempt
   (`sweep.py:238-254`). A genuine crash still burns an attempt and eventually freezes. That is the correct
   asymmetry.
3. **A single unsticker, bounded.** `_resolve_unsticker_target` and `_next_escalated_target`
   (`_watchdog/nudges.py:92-143`) always pick one target, walk coordinator → parent coordinator → primary
   owner, and stop at `human`. The ladder allows two nudges with 30 s → 60 s backoff keyed by a *progress
   epoch* (max execution artifact id + per-step status/attempt), so raw chat does not reset it
   (`sweep.py:50-59`). Budgets are persisted to `scopes.watchdog_state_json`, so a process restart does not
   re-nudge from zero (`_watchdog/state.py:308-348`).
4. **The pause is a real circuit breaker.** When every tier is exhausted the ladder opens one
   `[Watchdog Pause]` human escalation, sets `watchdog_muted=1`, and never wakes the primary LLM in a loop
   (`nudges.py:235-259`). This is the right failure direction — it just triggers too easily (R-05).
5. **No ABA on runner bookkeeping.** `register_active_child` stamps a `run_token` and
   `unregister_active_child` refuses to remove an entry whose token differs (`_runner/cancel_steer.py:136-174`),
   so a late `finally` from an old run cannot unregister its replacement.
6. **Execution re-checks ownership after queueing.** A worker that waited on the concurrency semaphore
   re-reads scope and member state before running and returns if the scope closed or the member is no longer
   `active` (`_runner/child_turn.py:442-454`). This closes the most common double-execution window.
7. **Transactions are safe to nest and safe to retry.** `_run_immediate` uses `BEGIN IMMEDIATE` at depth 0
   and SAVEPOINTs below, rolls back on any exception, retries only `SQLITE_BUSY/LOCKED` up to 16 attempts
   with capped backoff, and re-raises everything else (`_bus/pool.py:510-571`). Tool handlers convert that
   into `{ok:false, error_code, retryable}` rather than raising (DATA-04).
8. **Idempotent submit.** An identical `hive_submit` for the same (scope, step, attempt, status, summary,
   files) returns the prior artifact/message ids and appends nothing (`_tools/submit.py:401-417`, re-verified
   as LIFE-05 PASS).
9. **Write ordering at the storage boundary is crash-correct.** CAS blob is `os.replace`d before the row is
   written (DATA-01), and the v6→v8 migration is a single transaction that rolls back cleanly (DATA-03).
10. **The board tells the truth about liveness.** `runtime_liveness` exposes `stalled_sessions`,
    `orphaned_sessions` (with `boot_reconcile` / `dead_owner_pid` / `stale_boot_epoch` reasons) and
    `watchdog_muted` (`_board/projection.py:705-721`, `_board/members_liveness.py:840-857`). The diagnosis
    surface exists; the findings below are mostly about the *reaction* surface.

---

## 2. Findings

### R-01 — P0 — A "verified" close can discard all lane work and delete the evidence

**Evidence.** `_scope_action_close` integrates inside `contextlib.suppress(Exception)` and throws away the
return value (`_tools/scope_lifecycle.py:709-716`), then removes the per-scope worktrees
(`:713-716`) and clears `roster.worktree_path` (`:717-724`). `integrate_scope_worktrees` returns
`{ok:false, applied:false, needs_refinery:true, conflicts:[...]}` on a conflict, and the queue rows keep
`state='merged'` (GIT-07, measured twice: `{ok:true, closed:true, verified:true}` with `project_root` and
`HEAD` byte-identical and `src/ok5.py` never landed).

**Why this is a reliability finding, not only a git finding.** The close is the *only* automatic point where
verified work reaches `project_root`. Making it silently lossy removes the last automatic recovery from "the
team finished but nothing shipped", and the post-close worktree cleanup destroys the on-disk evidence that
would let anyone notice later. There is no ledger state for "merged onto integrate but not applied", so the
detector the board exposes (`merge_queue.state`) actively lies.

**Desired direction:** fail closed. A non-force close must refuse with `error_code='integration_conflict'`
and `needs_refinery=true`; a force close must report `applied=false` and the conflicting lanes; worktree
cleanup must not run while the integrate branch has commits that are not ancestors of `project_root`.

**Test:** two-lane conflict fixture with full verification → `hive_scope(close)` must either refuse or carry
the conflict set; assert `project_root` content and that the worktrees survive until applied.

---

### R-02 — P1 — Wall-clock arithmetic decides lease expiry and every stall rule

**Evidence.** `_now()` is `time.time()` (`_bus/pool.py:141-142`). Claim leases are written as
`expires = now + ttl` and swept with `expires_ts <= now` (`_bus/claims.py:178-208`, called from
`run_once` with no injected clock at `_watchdog/sweep.py:663-668`). The watchdog's five rules compare raw
floats against `time.time()`: S1 `seen < now_ts - zombie_stale_s` (`sweep.py:204`), S2
`last_act < now_ts - all_parked_stale_s` (`:603-604`), S3 `turn_end >= now_ts - parked_active_step_stale_s`
(`:352-354`), S4 `seen_ts < now_ts - pending_wake_stale_s` (`:391-395`), S5
`esc_ts >= now_ts - stale_esc_s` (`:455-457`). The same inversion throttles WAL maintenance
(`_watchdog/retention.py:32-44`).

**Failure shape.**
- *Forward step* (NTP correction after a wrong CMOS clock, VM resume): every in-flight lease is instantly
  expired; the probe in SCALE-04 releases a 1800 s lease with a +1801 s step and lets a second agent take
  the same path. Files are then edited by two agents, and the second edit is invisible to the first.
- *Backward step*: every stored timestamp is now "in the future", so S1–S5 all go quiet for the whole skew
  window. A hung member is not recovered, no claim is swept, and the room sits idle with no nudge — SCALE-04
  needed +700 s of fake time before the hung member was recovered. The no-permanent-stall property is only
  true while the clock never steps.

**Desired direction:** store a monotonic anchor beside every wall stamp (`boot_epoch_id` + `monotonic`
delta); treat any future-dated stamp as stale (not fresh); clamp lease expiry to elapsed monotonic time
within a process while keeping `expires_ts` for cross-process visibility.

**Test:** grant a 1800 s lease, sweep with `now+1801`, assert the row is **not** released while
elapsed-monotonic < ttl; write `last_seen_ts=now+600` for an alive-pid member and assert S1 still recovers;
call the WAL throttle with decreasing `now` and assert `reason != 'throttled'`. Each must fail at `8eec919`.

*(Recorded as SCALE-04 P1; this review re-derives it from the frozen code and adds the backward-step effect
on S2–S5, which SCALE-04 only measured for S1.)*

---

### R-03 — P1 — A crash mid-close wedges the scope; nothing recovers it

**Evidence.** Close is two-phase: `scope_mark_closing` CASes `open → closing` and stamps an **in-process**
mark (`_bus/scopes.py:389-457`, `_ACTIVE_CLOSING_TTL_S = 15.0`), then
`_scope_action_close` cancels runners with a 1.5 s drain (`_tools/scope_lifecycle.py:652-660`) and finally
commits `scope_close` (`_bus/scopes.py:500+`). A hard kill anywhere in that window leaves the row at
`closing` with the steps still `active`.

Recovery is then blocked on three sides:
- the watchdog only selects `relstate='open'` (`_watchdog/sweep.py:677-682`), so it never visits the scope;
- `reconcile_stale_active_on_boot` reconciles roster rows of *open* scopes only
  (`_bus/roster.py:589-591` guards on `scope_state == "open"`);
- re-entry via `hive_scope(close)` re-runs `scope_mark_closing`, which (correctly) refuses a non-force close
  while steps are non-terminal (`scopes.py:422-427`) — but the members were already cancelled/silenced, so
  those steps will never progress on their own.

The result is a permanent "closing" room that the board renders as still busy, with no automatic path to
either `closed` or `open`. The only exits are `force=True` (discarding verification) or a manual spawn, which
re-opens via `_reopen_closing_scope` (`_runner/work_packet.py:53`) — but nobody is nudged to do it, because
the watchdog is not watching.

**Desired direction:** treat `closing` as a supervised state. Boot reconcile (and the watchdog) should
re-open a `closing` scope that has no live runner and an old `closing` timestamp, publish
`scope.reopened`, and let S2/S3 re-drive the work; or auto-complete the close idempotently.

**Test:** kill the process between `scope_mark_closing` and `scope_close`; on the next process, assert the
scope is either `open` again with a recovery action, or `closed`, never `closing` after one sweep.

---

### R-04 — P1 — Cross-process liveness is a 45 s DB stamp, so a live peer can be reclaimed

**Evidence.** `_sweep_once_from_disk` sweeps **every** open ownership partition registered in
`session_lineage.db`, not just its own (`_watchdog/discovery.py:209-228` → `_bus/lineage.py:422-463`, no
owner filter). For a member owned by another live process, every liveness source in
`_session_is_live` is process-local: `rt["active_sessions"]` / `active_runners` / `queued_wakes`
(`_runner/cancel_steer.py:655-690`), `act_map` (`_hooks/activity.py`), and the event hub's stream state
(`discovery.py:129-166`). None of them can see another process.

So the decision falls through to: `pid_dead` is false (the owner is alive) → `seen < now - 45`
(`sweep.py:203-206`). The roster heartbeat is written by **one** caller, `post_tool`
(`_hooks/post_tool.py:487`) with a 30 s debounce, while the system's own heartbeat policy for a quiet turn
is 120 s and 300 s for long tools (`_watchdog/state.py:35-36`). A member spending >45 s inside a single
long tool (a `terminal` build, `browser_exec`, `execute_code`, a slow `patch`) therefore looks dead to the
other process.

The consequences are not cosmetic: S1 calls `claim_release_all_for_session` **before** it knows the member
cannot continue (`sweep.py:214`), then flips the roster to `waiting` and fails/requeues the step
(`:216-266`). Another worker may now claim the same paths (`_bus/claims.py:403-433`), and the victim process
keeps editing them. This is the double-edit window that claim enforcement exists to prevent (SCALE-02).

**The fix already exists in-tree.** Cross-process liveness is sharded per writer and unioned by
`read_live_state_union` / `_merge_session_map`, including `active_turns` with timestamps and a PID fence
(`_hub/sidecar.py:504-573`, re-verified as ARCH-02 PASS). The watchdog simply does not read it.

**Sub-case (in-process, P2): the launch window.** After `_QUEUED_WAKES.pop` (`child_turn.py:434`) and before
`register_active_child` (`:581`), the worker builds the child and loads its persisted history — for a long
session this can be tens of seconds. Nothing marks the member live during that stretch, and the state check
at `:446` happens *before* the build. If a sweep lands in the gap, claims are released and the step reset
while the fresh child is about to run; the child's later `hive_submit` fails with "no matching step". It
fails safe, but it wastes a run and leaves unclaimed edits.

**Desired direction:** add a `launch_in_progress` liveness marker for the build window, and make S1 require a
*provable* death or an explicit cross-process negative (sidecar union + wall-stamp freshness) before releasing
claims. If the peer is alive, escalate/nudge instead of reclaiming.

**Test:** two processes (or a simulated second owner shard) on one bus root; process B's member runs a
60 s tool with no post_tool event; assert A's `run_once` produces no `zombie_active_member` action and no
claim release, and that the step keeps its assignee.

---

### R-05 — P1 — Undeliverable nudges are counted, then converted into a human-required pause

**Evidence.** `_send_nudge_action` returns `{"ok": False, "error": "wake_teammate unavailable"}` /
`"loop_driver unavailable"` (`_watchdog/nudges.py:166-167, 175-176, 191-192`) and can be refused by the
breaker (`wake cap reached`, cooldown) upstream. `_dispatch_with_ladder` never inspects the result: it builds
the action with `"result": res`, saves `count: 1`, emits the hub event, and returns success
(`nudges.py:271-288`, same at `:295-312`). After two such "nudges" it advances a tier; at the top tier it
opens `[Watchdog Pause]`, sets `muted`, and returns (`:235-259`).

`muted` is read on every subsequent sweep and short-circuits the scope (`sweep.py:136-141`), and the only
unmute path is `_resolve_watchdog_pause_if_owner`, called from `hive_post` / `hive_spawn` / `hive_collab`
(`_tools/messaging.py:909`, `_tools/spawn.py:902`, `_tools/collab.py:75`). So:

- a watchdog that starts before `set_plugin_ctx` binds the loop driver,
- a member at its wake cap,
- a member in cooldown,

each buy a nudge that was never delivered, and two of them stop the room for the rest of the session. The
user sees one pause card and a swarm that will never self-heal again, even after the underlying condition
clears.

**Desired direction:** treat a refused delivery as "no nudge": do not increment the budget, record
`action="nudge_undelivered"` with the reason, and retry on the next tick or escalate the *transport* problem
(bind the ctx, wait for cooldown) rather than the *work*. Only count delivered nudges toward the human pause.

**Test:** fake `wake_teammate` returning `ok:false` for three consecutive sweeps; assert `count` stays 0, no
`[Watchdog Pause]` is created, and the scope is still supervised on tick 4.

---

### R-06 — P1 — The watchdog has no supervisor and no outer guard

**Evidence.** `_watchdog_loop` calls `_discovery._sweep_once_from_disk(local_stop)` with no `try/except`
(`_watchdog/service.py:30-39`). Most inner paths are guarded, but several are not (`b.has_open_scopes(cand)`
and the target build at `discovery.py:192-228` are only partially wrapped), and a single unexpected
exception (or a `MemoryError`, or a `KeyboardInterrupt` in the thread) kills the daemon silently. The thread
is restarted only by `ensure_started`, which is called from spawn and scope-tool paths
(`_runner/cancel_steer.py:633-643`, `_runner/spawn.py:513`, `_tools/scope_lifecycle.py:31-41`) — i.e. only
when someone is doing something. A swarm that stalls is exactly the state where nobody calls a tool.

The same shape applies to a *hang*: `_SWEEP_LOCK` is acquired non-blocking (`discovery.py:232-233`), so if a
sweep wedges (a 15 s `busy_timeout` × retries × many partitions) every later tick silently returns `None`
while `_STATS["sweeps"]` stops advancing. Nothing treats a stalled `last_sweep_ts` as an incident, and
`get_status()` has no consumer that restarts or surfaces it.

**Desired direction:** wrap the loop body in `try/except BaseException` with backoff and `last_error`, add a
watchdog-of-the-watchdog (a `last_sweep_ts` staleness check evaluated on the next hook call / board read),
and surface `sweep_age_s` in `/state` so the cockpit can show "self-healing is down".

**Test:** monkeypatch `run_once` to raise once; assert the thread survives and `get_status()["running"]`
stays true. Separately, block a sweep for >3 poll intervals and assert a degraded-health signal, not silence.

---

### R-07 — P1 — Cancellation is advisory, and cleanup deletes worktrees under a live child

**Evidence.** `_interrupt_live_runner` sets a `cancel_event`, calls `request_hard_interrupt(agent, ...)` and
`interrupt_subagent(sub_id)` — all cooperative, all wrapped in `contextlib.suppress`; there is no process
kill and no process-group/tree operation anywhere in `_runner/` (`_runner/cancel_steer.py:418-433`).
`cancel_scope_runners` drains for at most 1.5-2 s and then returns (`:457-522`).

Close then proceeds to `cleanup_scope_worktrees` and `git worktree remove --force` for every closed scope
(`_tools/scope_lifecycle.py:706-716`), and cancel does the same (`:453-459`). A child that is still inside a
5-minute `terminal` call when the cancel is issued will either keep running with its working directory
deleted, or (on Windows, where an open handle blocks removal) leave the worktree behind while the DB says
the path is cleared (`:460-467`). `shutdown_runtime` uses `executor.shutdown(wait=False, cancel_futures=True)`
(`cancel_steer.py:693-724`): running threads are not stopped, and when the host pool class is not
`DaemonThreadPoolExecutor` (`_runner/hermes_bridge.py:78-84`) interpreter exit blocks on them.

**Failure containment.** There is no kill boundary between "the swarm decided this lane is done" and "an
external process is writing files for that lane". That is how a cancelled lane produces a torn file, or a
`git index.lock` that blocks the repository (GIT-08), or a half-written artifact in `project_root`.

**Desired direction:** on Windows use a job object per lane (or `taskkill /T` on the child PID) and on POSIX a
process group, so cancel/close can enforce the boundary; never delete a worktree whose lane still has a
registered runner or a live PID; surface `cancelled_while_running` in the close payload.

**Test:** start a lane that sleeps 60 s in `terminal`, cancel the scope, and assert the child process is gone
(or the worktree is retained and reported), no `index.lock` remains, and `project_root` is unchanged.

---

### R-08 — P1 — No run-generation fence: a reclaimed step accepts a late `done`

**Evidence.** `step_submit` reads the step, applies the artifact and the status update, and never checks that
the producer still owns the step or that the submit belongs to the current run generation
(`_bus/steps.py:528-566`). The tool-layer ownership check exists but is conditional on a non-empty owner:
`if session_id and step_owner and canon_caller != step_owner ...` (`_tools/submit.py:343`), so once S1's
restart-orphan requeue has set `child_session=NULL` (`_watchdog/sweep.py:240-246`), or a forced close/retry
has cleared the assignee, any session that passes `step_id` can submit.

The attempt field does not fence it either: `attempt_override` can *raise* the attempt for an owner-followup
or an `active`/`waiting` step (`_bus/steps.py:546-555`), so a late runner can also jump the attempt counter.

Combined with R-04/R-07, the sequence is: live child is misjudged as a zombie → claims released, step
requeued → another lane takes and finishes the work → the original child wakes up and submits `done` with its
own summary/artifact, overwriting the step result and appending a duplicate board message. Nothing records
that two producers submitted for one attempt.

**Desired direction:** add an `owner_epoch`/`run_token` to steps, set it on spawn/wake, require it on submit
(reject `stale_owner` with a typed error), and treat a submit from a reclaimed generation as an audit event,
not a state transition.

**Test:** reclaim a step via `run_once`, respawn it, then submit from the old session id; assert
`error_code='stale_owner'`, the step keeps the new owner's result, and `claim_history`/audit show the refusal.

---

### R-09 — P2 — The sweep is unbounded in the frozen SHA

**Evidence.** `run_once` iterates every open scope in one pass with no deadline and no resume cursor
(`_watchdog/sweep.py:677-709`), and per scope it re-reads all steps, all roster rows, up to five activity
aggregates, and every escalation message (`:62-77`, `:515-519`). `_sweep_once_from_disk` additionally opens a
fresh SQLite connection per partition on every tick (`pooled=False`, `discovery.py:241`). Measured at
`5e78998`: 50 partitions ≈ 0.19-0.86 s, i.e. linear (~4 s at 1000). Beyond roughly 2000 partitions one pass
exceeds `POLL_DEFAULT_S = 10`, at which point stall detection degrades in proportion to the partition count
and every skip is silent (the non-blocking `_SWEEP_LOCK`).

**Direction:** land the in-flight budget + cursor design (a bounded pass with a resume cursor is the correct
shape), and consider a per-partition interval hint so a 1000-partition install does not re-open 1000 DBs
every 10 s.

**Test:** 2000 partitions with one zombie; assert a sweep completes inside the budget, `sweep_truncated=true`,
and the zombie is recovered within two ticks.

---

### R-10 — P2 — An open human escalation blinds every recovery path in the scope

**Evidence.** `_run_scope` returns `[]` when `scope_has_open_human_escalation(conn, scope_id)` is true
(`_watchdog/sweep.py:157-158`), and for child scopes it also checks the root (`:159-160`). This is a deliberate
"hands off while a human is deciding" rule, and it is the right default. The cost is that a *dead peer's*
claims are not released either, so the room is frozen with locks held by a process that no longer exists.
A human escalation opened hours ago therefore keeps a stale claim set alive, and a new member spawned after
the human answers immediately collides with claims nobody holds.

**Direction:** keep the rule for nudges and step retries, but always allow the provably-dead cleanup subset
(release claims, mark the member orphaned) while a human escalation is open.

**Test:** open a human escalation, set a second member's pid to a dead one, run a sweep, and assert the dead
member's claims are released while no nudge is sent.

---

### R-11 — P2 — Two small correctness warts in the sweep

- **S1 `continue` skips the rest of the zombies for the tick.** `if any_froze and all_froze_already_notified:
  continue` sits inside the `for m, z_reason, is_restart_orphan in zombies` loop (`sweep.py:272-273`). One
  already-notified freeze defers every later zombie in the roster by one tick; with N zombies that is N
  ticks of extra downtime and N extra claim-release rounds.
- **WAL/retention throttle uses wall clock.** `maybe_passive_wal_checkpoint` compares `now - last_ts <
  interval` with `time.time()` and stores it in a module dict (`retention.py:32-44`); a backward step
  reports `throttled` for the skew window, a forward step allows an immediate second checkpoint. The
  interval should be monotonic.

**Test:** three zombies where the first is an already-notified freeze → assert all three are processed in one
sweep; call the checkpoint with a decreasing `now` → assert it is not throttled by the wall jump.

---

### R-12 — P2 — Close mutual exclusion is in-process only

**Evidence.** `_ACTIVE_CLOSING_MARKS` and its 15 s TTL live in a module dict (`_bus/scopes.py:352-387`), and
`scope_mark_closing` uses the mark to answer "already closing" (`:399-400`). Two processes therefore both see
an unmarked `closing` scope and both proceed: two `integrate_scope_worktrees`, two
`cleanup_scope_worktrees`, two `cancel_scope_runners`. Git-level effects are mostly serialized by the repo
lock (SCALE-07), but the worktree removal is not, and it runs after the integrate in both processes.

**Direction:** persist the closing mark (`closing_ts`, `closing_by`, `closing_boot_epoch`) on the scope row
and require the marker to be live-and-owned before a second process proceeds; otherwise return
`error_code='close_in_progress'` with the owner.

**Test:** two connections in one test spawn state `closing` and call `scope_mark_closing`; assert exactly one
gets `closing=true` and the other gets `close_in_progress` naming the owner.

---

### R-13 — P2 — `hive_post` replay is not idempotent

**Evidence.** Submit has an idempotency record (`_tools/submit.py:211-240, 401-417`); `hive_post` has none —
`messaging.py` appends unconditionally. A tool call that is retried after a timeout (or a harness that
replays the last turn) duplicates the message, bumps `board_seq`, and can re-open a `need_decision` ticket
that was already resolved.

**Direction:** accept an optional `client_msg_id` and store it on the row with a unique index per scope, or
derive a short-window dedupe key (sender, scope, body hash, ≤N seconds).

**Test:** post the same body twice with the same `client_msg_id`; assert one row, one `board_seq`, and the
second call returns the first `message_id` with `idempotent_replay=true`.

---

## 3. Depth-3 and depth-4 pyramid failure cases

The chain is `primary → coordinator → sub-coordinator → worker`. Each level adds a hop that can die and a
place where a stall hides. These are the cases the current tests do not exercise.

| Case | What happens | Gap |
|---|---|---|
| **P3-1** Depth-3 sub-coordinator dies while its two workers are active | Watchdog sweeps the sub-scope; S1 recovers the coordinator's roster row (or not — its runner may still be registered); the workers keep running. Escalation walks to the *parent* coordinator, which may itself be parked. | Nobody owns reassignment: `_resolve_unsticker_target` only nudges; it never re-spawns a coordinator. `outer_loop.on_step_completed` will report "tasks still block closing" to the parent, which is the correct minimum. Verify at depth 3 that the parent is actually woken (it is `waiting` on worker work → S3 skips it by design, `sweep.py:345-348`). |
| **P3-2** Depth-3 worker hangs after its parent coordinator died | The parent's step is `active`, the worker's step is `active`, both are reclaimed in the same sweep. `_escalate_freeze` posts `need_decision` to `parent_target`, which is a dead session, so the freeze message goes nowhere. | `_escalate_freeze` picks the parent coordinator without a liveness check (`_runner/outer_loop.py:175-181`). It should fall through to the nearest live ancestor, or mark the ticket unowned so S5 reassigns it. |
| **P3-3** Depth-4: all four levels exist, the root owner is idle in chat | S2 fires only when `not any_worker_busy and not owner_busy`; with four scopes it evaluates per scope, and `_has_busy_child_scope` returns true for any child with activity in the last 35 s (`sweep.py:80-102`), so a *single* live grandchild suppresses the all-parked nudge for every ancestor. | A leaf that is alive-but-stuck pins S2 off for the whole ancestor chain. S3 exists for this, but only when the leaf is parked with an active step — a leaf that is "active" and doing nothing is covered only by S1, which needs its roster heartbeat to age out. |
| **P3-4** Depth-4 fan-out with a shared file at two leaves | Two leaves at different depths claim overlapping paths; one is at depth 2, one at depth 4. Claim conflict detection is scoped to open scopes sharing `root_swarm_id` (SCALE-02), so the conflict is detected — but only if both leases are live. With R-02's clock step or R-04's cross-process reclaim, one lease vanishes and the conflict scan passes. | The correctness of the whole pyramid rests on lease freshness. Fixing R-02/R-04 is the depth-4 fix. |
| **P3-5** Depth-2 pod closes while depth-3 children are open | `scope_close` refuses non-force close with open children (`scopes.py:523-528`); `_scope_action_close` marks closing, cancels, then force-closes children. If the process dies between the child closes, the parent is left `closing` with one child `closed` and one `open` — R-03 with a tree. | Needs the same `closing` supervisor as R-03, plus a per-child close ledger so a retry can resume rather than restart. |

---

## 4. Fail-closed vs recover

The system needs one explicit answer per property. Today several are accidental.

| Property | Should it fail closed or recover? | Current | Verdict |
|---|---|---|---|
| Claim granted to a possibly-live peer | fail closed (keep the lease) | reclaims on 45 s DB stamp / clock step | **wrong** (R-02, R-04) |
| Step result when two producers submit | fail closed (first valid generation wins, second audited) | last writer wins | **wrong** (R-08) |
| Close with an unresolved integration conflict | fail closed (refuse, keep worktrees) | reports success, deletes worktrees | **wrong** (R-01) |
| Close interrupted mid-way | recover (re-open or finish) | stuck `closing` forever | **wrong** (R-03) |
| Nudge delivery failure | recover (retry transport) | counted, then human pause | **wrong** (R-05) |
| Watchdog thread failure | recover (supervise) | silent death | **wrong** (R-06) |
| Member enters `error` after a runner exception | recover (rollback wake, escalate) | `roster_rollback_wake` / `roster_park` + `_escalate_runner_failure` | **correct** |
| Restart orphan with attempts exhausted | recover without burning attempt | requeue cleanly | **correct** |
| Attempts exhausted after a real crash | fail closed (freeze + escalate) | `step_retry_or_freeze` + freeze notification | **correct** |
| Two-phase close re-entry | fail closed with a *typed* error | `"scope is already closing"` (untyped, no owner) | partly |
| Human escalation open | fail closed for nudges, recover for dead-peer cleanup | frozen entirely | **too closed** (R-10) |
| Cancelled lane still running | fail closed (kill or retain + report) | advisory cancel, delete worktree | **wrong** (R-07) |

---

## 5. Failure-injection / property-test matrix

Faults are injectable without a model call: monkeypatched bus helpers, a fake `ctx`, temp `HERMES_HOME`, and
subprocess kills (`os._exit`) as used by the DATA wave. Each row states the oracle; "now" is the expected
result at `8eec919`.

| ID | Injection | Oracle | Now |
|---|---|---|---|
| FI-01 | Kill `-9` the process between `scope_mark_closing` and `scope_close` | Scope is `open` (with a recovery action) or `closed` after one sweep; never `closing` | **fails** (R-03) |
| FI-02 | Kill `-9` mid-`hive_submit` after the artifact row, before the step update | Exactly one artifact, step not `done`, retry succeeds, no duplicate message | passes (transactional) — regression-guard it |
| FI-03 | Kill `-9` mid-spawn after `roster_try_reserve_spawn`, before promote | Boot reconcile retires the `spawning:` row, step returns to `pending`, member cap freed | passes (`roster.py:597-612`) |
| FI-04 | Two lanes, conflicting merge, full verification, `hive_scope(close)` | Refuse with `integration_conflict` + `needs_refinery`; worktrees retained; `project_root` unchanged | **fails** (R-01) |
| FI-05 | Forward wall-clock step +1801 s with a live 1800 s lease | Lease **not** released; no second claimant | **fails** (R-02) |
| FI-06 | Backward wall-clock step −600 s with a hung member | S1 still recovers within `zombie_active_stale_s` | **fails** (R-02) |
| FI-07 | `last_seen_ts = now + 600`, alive pid, current boot epoch | S1 recovers the member (a future stamp cannot prove liveness) | **fails** (R-02) |
| FI-08 | Second owner shard in the sidecar with a live `active_turns` entry; peer's member quiet for 60 s | No `zombie_active_member`, no claim release | **fails** (R-04) |
| FI-09 | Fake `wake_teammate` → `{ok:false}` ×3 | `count` unchanged, no `[Watchdog Pause]`, still supervised | **fails** (R-05) |
| FI-10 | `loop_driver` unresolvable for one sweep | Nudge deferred with `undelivered`, not counted | **fails** (R-05) |
| FI-11 | `run_once` raises once | Watchdog thread survives; `last_error` set; next tick sweeps | **fails** (R-06) |
| FI-12 | Sweep blocked 3× poll interval | Degraded-health signal (`sweep_age_s`), not silence | **fails** (R-06) |
| FI-13 | Cancel a scope while a lane sleeps 60 s in `terminal` | Child process gone (or worktree retained + reported); no `index.lock` | **fails** (R-07) |
| FI-14 | Reclaim a step, respawn it, then submit from the old session | `stale_owner` refusal; new owner's result preserved | **fails** (R-08) |
| FI-15 | Plant `.git/index.lock` with a dead owner, then integrate | Reap-and-retry or `repo_lock_stale` surfaced through submit **and** close | **fails** (GIT-08) |
| FI-16 | 2000 partitions, one zombie | One pass inside budget, `sweep_truncated=true`, recovered within 2 ticks | **fails** (R-09) |
| FI-17 | Open human escalation + dead peer holding claims | Claims released, no nudge sent | **fails** (R-10) |
| FI-18 | 3 zombies, first one an already-notified freeze | All 3 processed in one sweep | **fails** (R-11) |
| FI-19 | Two processes call `scope_mark_closing` concurrently | Exactly one `closing=true`; other `close_in_progress` with owner | **fails** (R-12) |
| FI-20 | Post the same body twice with `client_msg_id` | One row, one `board_seq` | **fails** (R-13) |
| FI-21 | Depth-3: sub-coordinator killed, workers active | Parent coordinator woken (S3 must not skip a *dead* coordinator) | unverified — add |
| FI-22 | Depth-4: one leaf alive-but-idle, ancestors parked | An ancestor nudge fires within `all_parked_stale_s` + poll | unverified — add |
| FI-23 | SIGKILL during `git merge` in the integrate worktree | Integrate worktree clean or recoverable; no half-merge in `project_root` | unverified — add |
| FI-24 | Disk full on the bus partition during `hive_post` | Typed retryable error, 0 rows, integrity ok, retry succeeds | passes (DATA-04) |
| FI-25 | `sqlite3.DatabaseError: database disk image is malformed` on one partition | That partition is skipped, others still sweep, health flag set | unverified — add |

**Property tests (hypothesis-style, no I/O):**
- `run_once` is *idempotent within a tick* for any (scope, roster, claims) state: applying it twice with the
  same clock produces at most one nudge per (target, epoch) and never a second claim release.
- For any roster row, `recoverable(row) → eventually(not active or not owned-by-dead-pid)` — a liveness
  fuzz over `(state, owner_pid alive/dead, boot_epoch, last_seen offset, pending_wake)`.
- For any claim, `released(claim) → (lease expired in monotonic time) or (holder provably dead)` — this is
  the assertion that R-02 and R-04 violate.
- For any close, `closed(scope) → integrated(applied=true) or reported(needs_refinery)`. R-01 violates it.

---

## 6. Keep / Change / Defer

**Keep (do not rewrite):**
- Two-phase close (`mark_closing` → `close`) and the closing TTL mark — add persistence, do not redesign.
- `run_once` as a pure function of `(conn, now, runtime_snapshot, live_activity)` — this is what makes the
  fault matrix above cheap. Keep the injectable clock; the *default* must stop using wall time for ages.
- The attempt-aware restart-orphan requeue and the two-nudge ladder with progress epochs.
- `roster_rollback_wake` / `roster_park` / `_escalate_runner_failure` as the single error funnel for a child
  run.
- Sub-splitting `_watchdog/` into `discovery/state/sweep/nudges/retention/service` (max 709 L) — the
  separation is why this review could reason about liveness without reading 3k lines.

**Change (before release):**
1. R-01: surface the integrate result; refuse non-force close on conflict; do not delete worktrees while the
   integrate branch is unapplied.
2. R-02: monotonic anchors for leases and stall ages; future stamps are stale.
3. R-03: supervise `closing` in boot reconcile and the watchdog.
4. R-04: consult the sidecar union before declaring a peer dead; add the launch-window marker.
5. R-05: only delivered nudges count.
6. R-06: guarded loop + watchdog-of-the-watchdog + `sweep_age_s` in `/state`.
7. R-07/R-08: an enforceable cancel boundary and an owner-generation fence on submit.

**Defer (document with an owner and a date):**
- R-09 bounded sweep (in-flight; measure at 1000 partitions before and after).
- R-10 dead-peer cleanup during a human pause.
- R-12 persistent closing mark.
- R-13 `client_msg_id` for `hive_post`.

---

## 7. What this review did not verify

- No live swarm, no model call, no process kill, no install. Every claim above is either a code path at
  `8eec919` or a command result recorded at `5e78998` (identical code). Findings R-01, R-02, R-09 and the
  GIT-08 row reuse those verified probes and say so.
- The depth-3/4 rows FI-21…FI-23 are reasoned from code, not executed. They are the highest-value next
  probes because they are the least covered by the existing suite.
- `_hub`, `dashboard/`, and `_board` were read only where they feed a reliability decision (sidecar union,
  `runtime_liveness`, `watchdog_muted`). Their own findings are in the API/DATA waves.
- Multi-process behaviour was inferred from `lineage_active_roots` + per-process runtime snapshots, not
  reproduced with two live gateways.

---

## 8. Cross-references

| Ref | Relationship |
|---|---|
| SCALE-04 (P1) | Same wall-clock defect as R-02; this review adds the backward-step effect on S2–S5 and the forward-step mass-reclaim of *claims* |
| GIT-07 (P0) | R-01 is the reliability framing of the discarded integrate result and the worktree deletion that follows it |
| GIT-08 (P2) | FI-15; the stale `index.lock` is also the concrete artifact of R-07's unenforced kill boundary |
| DATA-07 (P0) | Audit-chain truncation is invisible; R-08's duplicate submit and R-01's silent close both write rows that no anchor catches |
| DATA-06 (P2) | The sidecar union's missing room filter is a separate defect; R-04 would use the same union, so fix DATA-06 before wiring the watchdog to it |
| API-08 (P1) | Replay's two clocks are the read-side twin of R-02's two clocks; both should be one room-scoped monotonic sequence |
| LIFE-05 (PASS) | Submit replay idempotency is real; R-13 is the `hive_post` gap next to it |
| ARCH-02 (PASS) | Cross-process telemetry sharding exists and is verified; R-04 is that the watchdog does not consume it |
