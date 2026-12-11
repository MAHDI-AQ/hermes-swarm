# Report 2 — Governance and the work lifecycle

This report describes how the plugin decides **who may do what**, **what work exists**, and **when work
may be called finished**. It is written against the tree at `f7f8d4a` (code `a51475f`) and every
structural claim carries a `file:line` reference; where the documentation and the code disagree, the
code is quoted.

Three enforcement planes do the governing, and they should not be confused:

| Plane | Mechanism | Fails how |
|---|---|---|
| **Hook plane** (`_hooks/pre_tool.py`, `_hooks/post_tool.py`) | In-process gates that run before/after every tool call in a swarm session | Block with an explanatory message, or fail open on internal error (`pre_tool.py:3076-3078`) |
| **Tool plane** (`_tools/*.py`) | `hive_*` handlers validate authority and return typed JSON refusals | `{"ok": false, "error_code": …}` — never an exception |
| **Store plane** (`_bus/*.py`) | SQLite invariants under `BEGIN IMMEDIATE` via `_run_immediate` | Refuse inside the transaction; concurrent claims of the same row lose the CAS |

A rule is only real if it appears in at least one of these. Several rules deliberately appear in two
(e.g. the depth cap in both `_tools/spawn.py` and the capacity governor) so that a caller bypassing the
tool cannot bypass the policy.

---

## 1. The cast, and the shape of authority

### 1.1 Vision-Only Primary (`owner`)

The Primary is the human's proxy. Its contract is in the bundled skill, not in a runtime check: it owns
the goal and final acceptance and does not edit, build, test or self-verify
(`packages/plugin/skills/swarm/SKILL.md:8`). That soft rule has three hard backstops:

1. **Tool gates.** Once a scope is armed and bound, the pre-tool hook refuses writes, mutating shell,
   browser use, `execute_code` and `delegate_task` (`_guard/primary_gates.py:631-649`); read-only
   measurement shell is exempt (`646-647`), so the Primary can inspect proof without gaining write
   access.
2. **Batch-spawn gate.** If a coordinator already leads the swarm, a batch of specialist spawns is
   refused with a message naming it (`_tools/spawn_warm.py:52-60`).
3. **Human mint.** Only the root owner can author a level-4 (human) escalation
   (`_bus/messaging.py:993-998`, downgrade at `1010-1012`).

The gate is scoped, not global: a closed, cancelled or suspended scope restores Primary tools
(`_hooks/db_queries.py:551-556`; suspend sets `primary_unlocked`, `_tools/scope.py:556-557`). The Primary
is constrained *while a swarm runs*, not for the rest of the chat.

### 1.2 `@coordinator` and `@lead`

`coordinator` is the only leaf-managing role with a coordination-document write clamp
(`_policies/profiles.py:84-102`). It can manage, spawn, plan, close and write coordination artifacts; it
cannot judge and does not produce code by default. Requested paths are rewritten down to `docs/**`,
`*.md`, `**/*.md`, `.swarm/**`, lane scratch and configured `record_globs`
(`_policies/capability.py:194-236`, applied `277-312`): ask for `src/**` and you get `src/docs/**` plus
scratch.

That clamp is the most consequential decision in the profile table. The orchestrator is structurally
unable to compete with its workers for files under construction, and a coordinator cannot "just fix it"
when a lane stalls — it must claim the step itself or warm-reassign a worker.

`lead` shares the profile (`profiles.py:103-121`) with a different reporting line;
`COORDINATOR_HELPER_ROLES = {lead, planner, secretary}` (`570`) marks the roles a coordinator may
delegate. Both anchors resist surgery: skipping, cancelling or splitting a `can_manage` step is refused
unless `force=True` (`_bus/steps_dag.py:300-306`, `353-359`, `461-466`).

### 1.3 Workers and verifiers

Two property families matter more than any role name:

- **Writers** (`needs_refinery`/`allow_write_by_default`): `coder`, `debugger`, `perf`, `devops`,
  `designer`, `chore`, `architect`, `refinery` (`profiles.py:141-159`, `217-253`, `275-331`,
  `451-469`).
- **Judges** (`can_judge`): `verifier`, `auditor`, `security`, `breaker`, `critic`
  (`profiles.py:255-274`, `370-450`).

Everything else is a scoped writer or a narrower reader; `documenter`/`editor` default to documentation
globs (`344`, `363`), so a doc lane cannot wander into source.

### 1.4 Effective capabilities, not role names

A profile is a *default*; the effective posture is resolved per spawn/step by
`resolve_effective_capabilities` (`_policies/capability.py:532-601`):

| Input | Effect |
|---|---|
| `can_judge` | forces `read_only`, empty `write_paths`, no mutating shell — unconditionally (`256-267`) |
| `read_only=True` / `can_write=False` | same clamp (`268-276`) |
| coordinator + `allow_code_writes=False` | path clamp (`277-312`) |
| explicit `allowed_paths` | narrowed to the profile's set (`313-328`) |
| `toolsets` | profile toolsets ∩ parent toolsets, minus `delegate_task`/`swarm-manage` for leaves (`381-409`) |

A verifier therefore **cannot** be granted write access by any caller; that is why the live lab's
verifier could not write its report into the project root (`docs/v25/live-lab-report.md:47`) — the
platform was right and the *packet* was wrong. A leaf also cannot acquire a toolset its spawning
coordinator did not hold.

---

## 2. Claims as write ACLs

### 2.1 The model

A claim row is `(scope_id, item, holder_session, lease_gen, expires_ts, heartbeat_ts, ts)`: `item` is a
normalized path or glob, `holder_session` a canonical child session, `lease_gen` a monotonic fence bumped
on every ownership change (`_bus/claims.py:633-646`, `336`). Paths are relativized against the scope's
project root before storage (`412-452`), so `src/api/x.py` and its absolute form collapse to one key.

Overlap is structural, not string equality: prefix containment for concrete paths and a DP glob matcher
for `*`, `?`, `**` and `[...]` (`118-208`). A concrete directory owns its subtree (`201-203`), which
makes `claim("src/api")` an exclusion rather than a literal string.

### 2.2 Acquire, renew, release, transfer

`claim_acquire` is `claim_upsert` (`claims.py:649-651`), and the upsert is idempotent:

- **Acquire.** Sweep expired rows in the same transaction, scan live rows across the *claim group* (open
  sibling scopes sharing a `root_swarm_id` and project root, `523-549`), refuse on overlap with another
  holder, insert with `lease_gen=1` (`588-636`).
- **Renew.** Same holder on a live row updates `expires_ts` and keeps `lease_gen` (`640-645`).
  `claim_renew` is explicit and fails with `error_code="not_held"` plus a `held_claims` list
  (`653-701`) — a refusal that says what you *do* hold.
- **Release.** Deletes rows held by any alias of the caller and logs one `release` row per item
  (`703-741`); `claim_release_all` serves lifecycle events (`743-758`).
- **Transfer.** Item-scoped, multi-sender, able to *carve* a child lease out of a covering parent claim
  while recording the transfer against the covering holder (`795-949`, carve `900-912`). The
  whole-holder form returns an integer count (`831-839`), hence two return types.

Every transition writes a `claim_history` row with an `action` and a `lease_gen` (`210-249`) — the trail
behind `hive_scope(include_claim_history=True)` and `hive_task(action='lease', op='history')`
(`_tools/tasks.py:411-423`).

### 2.3 Expiry, and why there are two clocks

A lease expires on **elapsed** time, not on the wall clock (`claims.py:286-357`). `CLOCK_SKEW_MAX_S =
300` (`22`) bounds cross-process disagreement: `_lease_ref` clamps a *forward* jump larger than that to
a monotonic projection, so a clock step cannot mass-expire live leases (`68-80`). Backward steps are
left alone because they only make a lease look younger — the fail-safe direction. When the wall clock is
untrusted, the sweep keeps a lease the projection says is alive and republishes its remaining life in
the current epoch (`317-330`), and reaping bumps `lease_gen` (`336`) so a stale reader can tell it lost
the race. SCALE-04 was exactly this defect and is now `PASS_WITH_RESIDUALS` (`reverify-scale.json`).

### 2.4 Fairness, quotas, and what a claim is *not*

A holder may own at most `max(32, ceil(group_live × 0.5))` live leases **once another holder competes**
(`claims.py:29-30`, `552-585`). Solo holders are never capped, so one lane can still take every path it
needs. The check runs only when *creating* an item (`624-632`), which makes it prospective: an existing
holder keeps what it has until TTL or release (`reverify-scale.json` records that residual), and the
floor of 32 blocks new acquisitions as soon as anyone else is live.

The gate is a hook, not a store rule: `pre_tool.py:3040-3071` collects write/shell/exec targets, calls
`claim_conflicts_prefix`, and refuses with the holder's label and remaining seconds. Mode is `auto | off |
warn | refuse` from `claims_enforce` (`_hooks/config.py:233-234`); `auto` means `warn` on tier-A scopes
(`pre_tool.py:3041`). Read-only peers in the same `race_group` are exempt from each other
(`claims.py:399-403`), which lets a race wave of verifiers read the same files without deadlocking.

What a claim does **not** do:

- it does not authorize a write — the path clamp is separate (`pre_tool.py:3035-3038`), and claiming a
  path outside your `write_paths` does not widen them;
- it does not stop a git command that mutates the project root (§9) — that is the latch's job;
- it does not outlive a close: `scope_close` deletes every claim and logs the releases
  (`_bus/scopes.py:735-738`), and `scope_cancel` does the same across descendants (`776-821`).

---

## 3. The task DAG

### 3.1 A step is a row with a lifecycle

`steps` carries `status`, `attempt`, `max_attempts`, `depends_on_json`, `work_packet_json`,
`requires_verdict`, `evidence_cmd`, `git_base_sha`, `lane_key`, `race_group`, `edges_json` and
`subscribe_facts_json` (`_bus/steps.py:75-82`). Statuses in use: `pending`, `active`, `waiting`, `done`,
`failed`, `blocked`, `skipped`; submit words normalize so `pass`/`ok` land as `done`
(`535-539`).

Readiness is computed, never stored: `step_ready` returns pending rows whose dependency expression is true
(`228-231`), and claiming is a compare-and-set on `status='pending'`
(`233-264`, `_bus/steps_dag.py:9-47`). Two coordinators racing for one step produce one winner and one
`"step claimed concurrently"`, never two owners.

### 3.2 Dependencies

`depends_on` takes a list (implicit `all`) or a predicate with `all`, `any`, `quorum{k, of}` and
`on_fail` (`_bus/steps.py:9-50`, evaluated `163-214`):

- a dependency is satisfied by `done` **or** `skipped` (`168`), so a deliberate skip never deadlocks its
  children;
- `on_fail` requires a named dependency to be `failed`/`blocked` (`193-205`), which gates a repair lane
  on failure rather than success;
- `plan_steps` rejects unknown ids and forward references inside a batch (`steps_dag.py:235-245`);
  `step_reparent` rejects self- and downstream dependencies by computing the dependent closure first
  (`385-431`);
- `step_split` refuses a child depending on the parent or anything downstream (`473-496`) and then
  **rewires** existing dependents onto the new children (`512-524`), so a split never orphans a
  downstream step.

### 3.3 split, skip, cancel, reparent, requeue

| Action | Store behaviour | Refusals that matter |
|---|---|---|
| `split` | children inserted atomically, dependents rewired, parent `skipped` with `split_into`, `step:<id>` claims released (`steps_dag.py:449-554`) | anchor (`461-466`), terminal parent (`467-468`), cycle (`487-496`) |
| `skip` | `skipped` + `skip_reason`/`skipped_by`, internal escalation resolved, claims released (`280-331`) | anchor without `force` (`300-306`) |
| `cancel` | `skipped` + `cancelled=true` + reason, escalation resolved, claims released (`333-383`) | anchor without `force` (`353-359`) |
| `reparent` | deps rewired, `child_session`/`lane_key` reassigned (`385-447`) | cycle via dependent closure (`414-429`) |
| `requeue` | back to `pending`, session/subagent cleared, escalation cleared, `max_attempts` raised to ≥ `attempt+1` (`_tools/tasks.py:885-919`) | active **and** not proven orphaned (`901-902`) |

Two honesty rules live here. `skip` on a terminal step is a no-op reporting `skipped=false, changed=false`
rather than pretending work was discarded (`_tools/tasks.py:838-856`). And `requeue` will not steal a live
step: it proceeds only when the row is orphaned by boot epoch, dead pid, or an explicit flag (`887-900`).

### 3.4 lease, checkpoint, adopt_winner

- **`lease`** wraps the claim API for a running lane — `renew`, `release` (path, `all`, or task),
  `transfer`, `history` (`_tools/tasks.py:406-521`). TTL defaults to 600 s, clamps to 30–3600 s at the
  tool layer (`428`), inside the store's 4 h maximum (`_bus/pool.py:110`).
- **`checkpoint`** appends a `delta`/`report` artifact named `checkpoint-<step>` and mirrors a summary
  into the packet (`568-596`) — a durable trail without a false completion.
- **`adopt_winner`** resolves a `race_group`: winner forced `done`, non-terminal racers `skipped`, their
  members retired (`598-649`); owner/coordinator only (`599-601`).

### 3.5 Declarative edges

`edges_json` lets a step route itself without an LLM turn: `evaluate_step_edges` matches a condition
against `outcome` or a metric, enforces a per-edge `max_loops` counter in the packet, and returns
`warm_reassign`, `trigger_step` or `escalate_coordinator` (`steps_dag.py:556-664`). Loop exhaustion
escalates rather than spinning (`621-632`), which keeps verify→fix→verify bounded.

---

## 4. Spawn, reuse, and warm reassignment

### 4.1 The authority gate runs before anything is created

`_batch_primary_gate` (`_tools/spawn_warm.py:9-68`) decides *before* a scope is opened or a row written:
a batch of coordinator/lead profiles is always allowed (`11`, `48`); a caller that is neither root/scope
owner nor a coordinator role is refused with `error_code="unauthorized"` (`38-47`); the Primary, when a
distinct coordinator exists, is told to route work (`50-60`); and any failure to resolve authority fails
**closed** for specialist spawns, open only for coordinator profiles (`14-20`, `61-68`).

### 4.2 Reuse before spawn

Three reuse paths run in order, which is why a "wave 2" does not multiply sessions:

1. **Open step exists** for the lane → return `already_active`/`queued` instead of a second spawn
   (`_tools/spawn.py:780-811`).
2. **Adoptable pending step** — unassigned, matching the lane name or uniquely overlapping paths — is
   adopted rather than duplicated (`_tools/spawn_warm.py:439-505`, used at `spawn.py:812-824`).
3. **Warm member** with the same lane and a compatible role class → `step_reassign_warm`
   (`_bus/steps.py:266-396`), which creates a new **active** step on the existing `child_session`,
   increments `wave_num`, carries `edges_json`/`edge_loops` forward (`320-329`), merges allowed paths,
   and leaves the roster `waiting` so the wake path performs the single `waiting → active` CAS
   (`368-373`).

`_launch_warm_reassignment` then repairs or re-provisions the worktree, re-binds claims, and wakes or
parks the member (`_tools/spawn_warm.py:106-371`). Warm reuse preserves the lane's worktree, branch and
base SHA where they still exist (`166-198`), so a follow-up continues the same branch.

### 4.3 Budget, depth, capacity

Three independent ceilings apply, in this order:

1. **Depth** — `child_depth > DEPTH_LIMIT` is refused with `error_code="depth_limit"`
   (`_tools/spawn.py:825-839`); defaults are 6 and `CHILDREN_MAX=24` (`_bus/pool.py:116`). Depth comes
   from the roster, not from the caller's claim (`_tools/spawn.py:42-63`).
2. **Member budget** — `roster_try_reserve_spawn` refuses with `"member budget reached (live/cap)"`
   (`_bus/roster.py:71-73`). The snapshot counts live rows across the `root_swarm_id` tree and the local
   scope, honours `scopes.max_members`, and falls back to `SWARM_MAX_MEMBERS` (16) with a tier-C
   widening rule (`_bus/campaigns_audit.py:9-35`).
3. **Logical capacity** — see §8.

---

## 5. Independent verification, and the anti-self-judge rule

### 5.1 A judge is read-only by construction

`can_judge` forces `read_only=True`, `write_paths=()`, `can_mutating_shell=False`
(`_policies/capability.py:256-267`). A verifier that can edit the code it judges is not a verifier, and
no flag makes one.

### 5.2 `verdict_record` is where independence is enforced

`_bus/verification.py:268-340` refuses, in order:

1. **Self-verdict.** The judge's aliases must not intersect the step author's or the scope owner's
   (`281-292`). The one exception is a `can_judge` step closing *itself* in `standalone` mode, and that
   verdict is stamped `self_verdict: true, verifies: false` (`293-295`, `317-325`), so no close gate can
   credit it.
2. **Role.** A member whose profile cannot judge is refused (`296-298`).
3. **Contamination.** A judge that produced a write `delta` in the scope is refused (`301-310`) — a
   judge who touched the code may not bless it.

On success it writes a `verdict` artifact and message and advances the step: `PASS` → `done`, `FAIL` →
`failed` (`326-334`). It also stamps the author and judge model families (`311-325`) — a *disclosure*,
not a gate; same-family judging reaches the board but is not blocked.

### 5.3 The evidence gate

`gate_eval` (`verification.py:439-497`) is the per-step check used by close, digest and refinery:

- the latest `delta` for the attempt defines the expected tree SHA (`452-458`);
- evidence counts only if `returncode == 0`, `valid != False`, it matches that tree SHA when one exists,
  and the recorded command satisfies the declared `evidence_cmd` after stripping `cd`, pipes and
  `2>&1` (`459-489`, matcher `410-437`);
- only the latest evidence per `(producer, command)` counts, so an older green run cannot outvote a
  newer red one (`473-478`);
- `requires_verdict` additionally needs a valid PASS (`490`, via `_has_valid_verdict` `342-373`, which
  filters owner, author and self-verdicts).

Close-time evaluation is stricter: a step that produced a delta **must** carry exit-0 evidence even with
no declared acceptance command (`468-470`) — that is `step_qa_gate` (`605-655`), which `scope_qa_gate`
walks per scope across the tree (`658-695`).

### 5.4 A skipped writer is not a verified writer

`step_skip_gate` (`verification.py:566-602`) treats a skipped or cancelled *writer* that produced a
delta exactly like an unverified done step: it blocks close until an independent judge records a PASS.
`scope_close` folds these into the same `unverified` list (`_bus/scopes.py:691-692`) and keeps
`verified=False` **even when the close is forced** (`697-699`). Skipping is a scheduling decision;
laundering it into a verified close is not.

### 5.5 Submit-side honesty checks

- **Sycophancy guard.** `verifier`/`breaker`/`critic` cannot submit `PASS` with zero evidence artifacts
  and zero recorded runs (`_tools/submit.py:641-669`) unless `qa_gate_mode='advisory'`.
- **Blind visual verdict.** A visual judge whose summary admits it did not look, in a scope with
  screenshots, is refused (`629-640`).
- **Declarative contract.** A judge submission missing the step's required structured fields is refused
  with `error_code="contract_incomplete"` (`596-605`, validator `153-201`).

---

## 6. Close: verdicts, the gate, the merge queue, refinery, integrate

### 6.1 The close sequence

`hive_scope(action='close')` (`_tools/scope_lifecycle.py:760-860`) is a sequence:

1. **Mark closing** — the two-phase guard against a half-closed scope (`_bus/scopes.py:496-580`); if the
   mark fails while every step is done and verified, the tool retries with `force`
   (`scope_lifecycle.py:764-767`).
2. **Cancel runners** for the scope and descendants (`772-780`).
3. **Integrate** every descendant whose project root is known (`792-818`). If integration fails and the
   close is not forced, the mark is **rolled back** and the call returns `ok:false` with conflicts,
   unlanded branches and `needs_refinery` (`819-839`) — the GIT-07 fix, so a verified close can no longer
   report success with zero landed work.
4. **Finalize** via the store-level close (`_bus/scopes.py:647-774`).

### 6.2 The gate itself

`scope_close` refuses with `open`/`unverified` lists when any step is non-terminal or unverified
(`scopes.py:680-695`); open children block unless forced (`670-679`). On success it compiles and stores a
digest (plus a `scope_digest` artifact in the parent scope), resolves non-human escalations, moves roster
rows to `dormant` — or `retired` on cancellation — deletes every claim and logs the releases, sets
`state='closed'`/`closed_by`/`summary`, mutes the watchdog, publishes `scope.closed`, and truncates the WAL
outside a transaction (`714-773`).

`force=True` skips the open/unverified *refusal* but does not lie about it: the result carries
`verified:false`, `closed_by="forced"`, and the skipped-writer list (`696-709`, `748-752`).

### 6.3 Merge queue and refinery

The queue is a small table with an explicit state machine: `queued → merged | conflict | commit_failed
| repo_lock_stale | error`, and `applied` once the integrate branch has landed on the project root
(`_bus/governance.py:18-82`; states at `_runner/worktrees_git.py:658`, `680`, `727`, `748`, `758`;
`applied` at `_runner/worktrees_handback.py:534`).

On submit, a worktree lane enqueues its branch and attempts a locked rebase onto
`swarm/<scope>/integrate` (`worktrees_git.py:644-781`). A conflict aborts the merge, records the conflict
files, and returns a `refinery_packet` (`751-776`). The queue row is the durable record; git is the truth.

`integrate_scope_worktrees` (`worktrees_handback.py:448`) deliberately ignores queue state as evidence:
it re-derives candidates from recorded lane branches (`_integration_candidates`, `~340-391`), treats a
branch already reachable from HEAD as landed (`530-536`, `551-554`), merges the rest into the integrate
worktree, and applies **all-or-nothing** — only with no conflict, no apply error and no overlap with
uncommitted project-root changes (`600-628`). It never deletes a branch, worktree or queue row.

A refinery step is created at most once per scope, and only when it can help: no open steps remain, no
refinery step exists, and either two `needs_refinery` mutators produced deltas or a member owns a
worktree (`_bus/scope_ops.py:229-254`); the runtime heuristic agrees when any worktree exists or two
mutators touched one file (`_runner/outer_loop.py:257-288`). A single coder in shared claims skips
refinery entirely.

---

## 7. Escalation, `needs_you`, and the nudge ladder

### 7.1 Four rungs

The ladder is a fixed rank (`_board/escalations.py:214-215`): level 1 `lead`, 2 `coordinator`, 3
`primary`, 4 `human`. `escalation_open` (`_bus/messaging.py:968-1012`) routes by authority, not by the
string the caller passed:

- a root-owner caller asking for `human` gets level 4; any other question from the root owner stays
  internal at level 3 (`993-998`);
- a named member target takes that member's rank (`999-1003`);
- otherwise `next_authority` walks to the next rung above the asker (`1004-1009`);
- a non-Primary sender can never mint level 4 — it is downgraded to level 2 (`1010-1012`).

The board re-derives the audience on read and treats a human request authored by a non-owner as
`primary` or `coordinator` (`_board/escalations.py:217-235`). Two implementations of one rule is how a
rule becomes hard to bypass.

### 7.2 `needs_you` is human-only

`needs_you` is true only for an unresolved level-4 escalation **or** a pending Tier-3 approval, and
false whenever the scope or root is closed (`escalations.py:456-507`). Internal rungs never raise it:
the human's attention is scarce, and a level-3 question is the Primary's job. `/swarm status` reads the
same block rather than re-deriving it (`commands.py:190-228`), which closes the earlier "status
disagrees with the board" defect.

Stale internal escalations are hidden rather than accumulated: a `need_decision` whose sender is
retired, whose step is terminal, whose lane has no open steps, or which already has a later resolution
reply counts as resolved (`escalations.py:289-306`). Without that, the list would only ever grow.

### 7.3 The watchdog nudge ladder

The watchdog is the last automated actor (`_watchdog/nudges.py:274-320`), with a tiny budget: at most
two nudges per target with 30 s → 60 s backoff (`292`); on exhaustion, escalate exactly one tier
(`295-300`); at the root, if no open human escalation exists, emit **one** `[Watchdog Pause]` and
persist a muted state (`302-318`). It never wakes the Primary's LLM to ask for help — the human
escalation *is* the handoff.

### 7.4 Tier-3 approvals

Actions needing a human decision are recorded in `pending_external_actions`
(`_bus/governance.py:84-113`) and resolved by `pending_action_resolve`, which enforces four guards in
the write transaction (`226-324`):

- only a `pending` row transitions; `approved`/`rejected`/`consumed` are terminal (`254-265`);
- the row must live under the same root swarm as the approver (`266-277`);
- **no self-approval** unless the decision came through the host-attested channel (`278-291`);
- the audit row records the actor's real role, not a hard-coded `owner` (`312-323`).

Host attestation is *not* a `hive_*` tool (`171-187`), so an agent cannot mint the receipt that
resolution requires, and consumption is single-use and atomic (`327-391`).

---

## 8. Budgets, capacity, depth, tree caps

Three budgets exist because they answer three questions.

**How many members may exist?** `scopes.max_members` per scope, `tree_cap` per root swarm, and
`SWARM_MAX_MEMBERS` (16) as fallback (`_bus/campaigns_audit.py:9-35`, `_bus/pool.py:120`). The snapshot
counts rows that are not `retired`/`dormant`, so a parked member costs nothing — which is what makes warm
reuse cheaper than spawning.

**How deep may the tree go?** `DEPTH_LIMIT` (6), `CHILDREN_MAX` (24), `WORKERS_MAX = CHILDREN_MAX - 1`
(`pool.py:116`, `698-713`), enforced at spawn (`_tools/spawn.py:825-839`).

**How much concurrent work can the host run?** The capacity governor (`_bus/capacity.py`). Its defaults
are deliberately *unconfigured*: `active_sessions=0` means no admission ceiling, `decode_slots=0` means
the host reported no width, `context_limit=0` means no routing limit (`310-345`). The plugin never
invents a ceiling, and `_capacity_admit` returns `None` — proceed as if absent — when the module or
config is missing (`_tools/spawn.py:245-298`).

When configured, admission is classed (`control`, `verify`, `lead`, `worker`/`helper`) with reserves that
always sum to the ceiling: control 15 % (min 2), verify 10 % (min 1), lead 12.5 % (min 1), rest elastic
(`capacity.py:415-445`). The spawn outcome is one of:

| Status | Spawn result |
|---|---|
| `granted` | proceeds; the agent key is recorded in the packet (`spawn.py:1192-1199`) |
| `queued` | `ok:true, status:"queued", queue:"capacity", position:N` — a queue, not a failure (`1125-1161`) |
| `fallback` / `capacity_full` / `deadlock` | typed `error_code="capacity_<status>"` with a `fallback` sentence (`1162-1191`) |

Queued versus refused is the whole point: a full engine slows a swarm down rather than silently shrinking
it, and context is never truncated to make a role fit (`1187-1190`).

---

## 9. The project-root escape latch

The static pre-tool guard sees tool arguments. It cannot see a repo alias, a script the lane wrote,
`python -c`, or a shell wrapper; the latch is the detection net for everything the static guard misses
(`_hooks/post_tool.py:117-133`).

**Arm.** Before a mutating call from a lane or a path-clamped caller, the hook records HEAD plus a
per-path digest of the project root (`pre_tool.py:~1840-1880`), with a 300 s TTL and a 128-entry cap
(`190-196`).

**Detect.** `_project_root_integrity_check` re-probes and diffs (`post_tool.py:117-190`): changed or
removed paths outside the caller's claims are offenders (`145-152`); build/test caches are ignored when
attributing unclaimed paths, never when attributing an escaped commit (`114-120`, `152-158`); a HEAD move
is an escape **when the caller has a worktree**, while a worktree-less path-clamped caller (a docs-only
coordinator) may commit its own claimed paths, so the move is attributed to the committed file list
(`161-171`).

**Latch and enforce.** An offence stores a session-keyed detail with a 900 s TTL (`pre_tool.py:1884-1910`)
and queues the hint (`post_tool.py:183-190`). While it is live, any write, mutating shell, exec, git
mutation, script dispatch or unknown git form is refused with a message naming the root, the paths, the
HEAD move and the remediation (`2602-2615`, message `1913-1926`).

**Clear.** Any `tool_call` whose wrapped calls are *all* `hive_*` clears it (`2514-2518`) — escalating is
the sanctioned exit, and the remediation path can never be blocked by what it remediates.

This is a real safety property with a real cost: it cannot distinguish a lane's escape from the user's
own screenshot landing in the root, and there is no path-scoped acknowledgement. The live lab caught
exactly that (`docs/v25/live-lab-report.md:44`); §13 records it as a limit.

---

## 10. The audit chain

### 10.1 Append

Governance decisions append rows to `audit_chain` with `(ts, scope_id, epoch_num, actor_session, role,
event_type, tool_name, args_sha256, decision, reason, cost_usd, prev_hash, entry_hash)`
(`_bus/governance.py:504-637`). The hash is SHA-256 over the previous hash plus every field (`465-483`),
so a row cannot be edited without breaking the next.

Append is more than a hash (`535-602`): read the persisted anchor (`audit_chain_anchor`, singleton with
`chain_count`, `head_seq`, `head_hash`, `generation`, `reset_count` — `_bus/audit_anchor.py:61-71`);
compare it with the live chain shape in one query (`74-91`); **fail closed** with
`error_code="audit_chain_tampered"` on any disagreement (`governance.py:562-571`); then insert and rewrite
the anchor in the same `BEGIN IMMEDIATE` (`572-587`). An empty chain with a non-empty anchor is a reset,
not a tamper: the anchor restarts, the generation bumps, and the external receipt is rotated rather than
deleted (`550-554`, `607-623`).

### 10.2 Receipt and verify

A JSONL receipt (`audit_receipts.jsonl`, one hashed line per entry) is appended once the row is durable
and skipped inside a nested transaction (`488-502`, `604-636`). `audit_verify` re-hashes the chain,
checks sequence adjacency, compares anchor and receipt, and reports anomalies without raising (`639-791`);
`audit_verify_strict` raises `AuditChainTamperedError` (`794-809`); `audit_chain_reanchor` refuses to
re-anchor a broken chain (`812-856`).

A denial spike — five `block`/`deny` rows from one actor in 60 s — is flagged as
`possible_prompt_injection` on append and verify (`588-599`, `684-695`): a heuristic, not a block.

---

## 11. Restart, failure, cancel, pause, suspend, reopen

### 11.1 Restart reconciliation

Every process gets a `BOOT_EPOCH_ID` (`_bus/pool.py:50`), and roster rows record `owner_pid` and
`boot_epoch_id` (`_bus/roster.py:75-79`) — the pair that separates "mine and alive" from "belongs to a
process that no longer exists". The watchdog's S1 rule (`_watchdog/sweep.py:217-355`) classifies a member
that is `active`/`spawning` but not live:

| Condition | Classification | Action |
|---|---|---|
| owner pid dead, boot epoch mismatch, or pre-boot start with a pending wake | `restart_orphan` | a step at max attempts is **requeued cleanly** without burning an attempt (`283-299`) |
| peer process alive but silent past the long-tool window | `peer_silent` | stale only after the longer threshold (`241-245`) |
| otherwise stale | `stale_active` | step failed, then retry-or-freeze (`300-311`) |

Recovery is fenced by a compare-and-set on the observed `last_seen_ts`
(`roster_apply_stale_recovery`, `257-269`), releases the member's claims (`270`), and wakes exactly one
unsticker (`319-352`). The CAS matters: a wake or reopen committed between the read and the write must
not be undone by a pass acting on stale observations.

A second path handles the two-phase close: a partition whose only work is a close that died between phase
1 and 2 has no open scope, so discovery never selects it, and `reconcile_stuck_closing_partitions` sweeps
it at watchdog boot **and** every tick (`_watchdog/service.py:95-113`, `_watchdog/sweep.py:788-840`,
`_bus/scopes.py:426-495`).

### 11.2 Failure

A worker that exits without submitting has its step flipped to `failed` (`_bus/steps.py:408-419`), then
`step_retry_or_freeze` decides (`633-696`): `attempt < max_attempts` → `pending` with `attempt+1`, session cleared,
failure recorded (`645-652`); otherwise **2-Fail Freeze** — `waiting`, an internal `need_decision`, and an
`escalation_json` with `frozen: true` (`653-695`). The audience comes from depth, parent scope and owner,
so a nested pod asks its coordinator and a root pod asks the Primary (`660-666`). A frozen step is not
dead: an authority reply routes through `step_reactivate_blocked_for_member` (`488-517`), which resolves
the escalation in the same transaction.

### 11.3 Cancel

- **Step cancel** (`_bus/steps_dag.py:333-383`): `cancelled` in the packet, `skipped`, non-human
  escalation resolved, `step:<id>` claims released, member parked if nothing else is open (`107-130`);
  the tool layer also cancels the live runner (`_tools/tasks.py:805-813`).
- **Scope cancel** (`_bus/scopes.py:776-854`): descendants walked bottom-up, non-terminal steps skipped,
  escalations resolved, members retired, claims deleted, `closed_by='cancelled'`.

Cancellation is terminal: `scope_reopen` refuses a `cancelled` scope (`_bus/scope_ops.py:94-100`).

### 11.4 Pause and suspend

- **Watchdog pause** is a *message*, not a state: the `[Watchdog Pause]` human escalation plus a muted
  watchdog (`nudges.py:302-318`) stops nudging and changes nothing about the DAG.
- **Scope suspend** is a state flag: `loop_spec.suspended=true`, `primary_unlocked=true`, watchdog muted,
  in-process flag set (`_tools/scope.py:540-585`); resume reverses all three. A suspended scope restores
  Primary tools (`_hooks/db_queries.py:551-556`) and refuses a re-arm until resumed
  (`_hooks/pre_llm.py:42-45`, re-arm `99-188`).

Suspension means "stop governing this swarm and give the human their tools back", not "freeze the DAG".

### 11.5 Reopen

`hive_scope(action='reopen')` (`_bus/scope_ops.py:47-185`) is a state transition: open is a no-op
(`84-93`); cancelled is refused (`94-100`); the scope reopens and the watchdog unmutes (`102-105`);
`dormant` members return to `waiting` while **`retired` members stay retired** (`107-110`); the latest
coordinator/lead is reactivated with its latest step `active` (`111-124`); `include_children` reopens
closed non-cancelled descendants (`126-147`); `scope.reopened` is published (`158-184`).

Because close moves members to `dormant` unless it was a cancellation (`_bus/scopes.py:730-734`), a normal
close is reversible and a cancellation is not — the difference between "we are done" and "we gave up".

---

## 12. The intended flow, end to end

The designed path, with the code that enforces each stage. §13 says where reality still diverges.

1. **Open → spawn → plan.** `hive_scope(open)` creates the scope with tier, loop spec and optional
   `tree_cap` (`_tools/scope.py:393-420`, `_bus/scopes.py:54-96`); `hive_spawn(role='coordinator')`
   reserves a roster row and wakes it (`_tools/spawn.py:301-435`); `plan_steps` lands `pending` steps with
   dependency expressions (`_bus/steps_dag.py:210-278`).
2. **Admit → claim.** Depth, budget then capacity decide the spawn (`spawn.py:825-839`, `1110-1199`); the
   worker CAS-claims a ready step and pre-binds claims (`_tools/tasks.py:232-262`); the hook then enforces
   the path clamp and the claims gate on every write (`_hooks/pre_tool.py:3035-3071`).
3. **Work → submit.** The lane writes inside its worktree or claims while the integrity probe watches each
   mutation (`_hooks/post_tool.py:117-190`); `hive_submit` records a `delta` and holds a
   `requires_verdict` step at `waiting` until a PASS exists (`_bus/steps.py:557-566`).
4. **Integrate → verify.** A worktree lane enqueues its branch and merges onto the integrate branch
   (`_runner/worktrees_git.py:644-781`); an independent read-only judge runs real checks and submits
   PASS/FAIL (`_bus/verification.py:268-340`, `_tools/submit.py:567-670`).
5. **Close.** Mark closing → integrate → finalize; open or unverified steps block, a skipped writer blocks
   verification, and a failed integration rolls the close back (`_tools/scope_lifecycle.py:760-839`,
   `_bus/scopes.py:647-774`).
6. **Escalate → record.** A frozen lane asks one rung up; the watchdog nudges twice at most, then escalates
   one tier, and only the Primary reaches the human (`_bus/steps.py:633-696`,
   `_watchdog/nudges.py:274-320`). Decisions are hash-chained (`_bus/governance.py:504-637`).

### 12.1 Where each rule actually lives
| Rule | Primary enforcement | Second line |
|---|---|---|
| Primary cannot write during a swarm | `_guard/primary_gates.py:631-649` | `_tools/spawn_warm.py:52-60` |
| Only coordinator/lead may spawn | `_tools/spawn_warm.py:38-47` | — |
| Coordinator writes only coordination docs | `_policies/capability.py:277-312` | `_hooks/pre_tool.py:3035-3038` |
| Claims are a write ACL | `_hooks/pre_tool.py:3040-3071` | `_bus/claims.py:588-647` |
| A judge cannot write or self-verify | `capability.py:256-267`, `verification.py:281-310` | `_tools/submit.py:567-670` |
| A skipped writer is unverified | `_bus/verification.py:566-602` | `_bus/scopes.py:691-699` |
| A close must land its work | `_tools/scope_lifecycle.py:792-839` | `_runner/worktrees_handback.py:600-628` |
| A lane cannot touch the project root | `_hooks/post_tool.py:117-190` + latch | git forms in `_guard/primary_gates.py` |
| No self-approval of Tier-3 | `_bus/governance.py:278-291` | host attestation is not a tool (`171-187`) |
| Human escalation is Primary-only | `_bus/messaging.py:993-1012` | `_board/escalations.py:217-235` |
| DAG cannot contain a cycle | `_bus/steps_dag.py:414-429`, `473-496` | `_tools/tasks.py:363-367` |
| Depth and tree caps | `_tools/spawn.py:825-839` | `_bus/campaigns_audit.py:9-35` |
| Audit chain cannot be silently edited | `_bus/governance.py:535-587` | `_bus/audit_anchor.py:61-91` |

---

## 13. Known limits

Nothing in this section is a prediction. Each item is either a recorded residual in the project's own
evidence, or a property visible in the code above.

### 13.1 What the live run actually caught

`docs/v25/live-lab-report.md` is the only end-to-end evidence that this governance survives a real
model. Four findings are governance defects rather than polish:

1. **Worktree/root confusion.** A worktree-isolated coder was told the project-root path, tried to
   write it, and was blocked until it found its worktree (`live-lab-report.md:42`). Every guard behaved
   correctly; the *packet* was wrong. A clamp with a bad path in the brief produces a retry loop.
2. **The evidence loop.** `hive_submit` refused until a passing verification run existed, and a
   single-artifact goal had no default check (`:43`). The gate is right; the missing default acceptance
   command is a design gap (`:57-59`).
3. **The latch fired on the user's own files.** A screenshot and a helper script written into the
   project root outside any claim latched `project_root_escape` and blocked the lane (`:44`). There is
   still no path-scoped acknowledgement; the recommendation (`:60-61`) is unbuilt.
4. **A lane-owned browser survived stop** (`:45`). Lane process registration and tree-kill arrived with
   OS-05; this run is the evidence they were missing.

The rest is narrower: a timing-sensitive tap assertion produced a false FAIL (`:46`), a verifier could
not write its report into the project root because the packet did not say to use scratch (`:47`), and a
one-file goal grew into several tasks (`:49`). The verifier restriction is correct behaviour (§1.5).

### 13.2 Residuals recorded in the audit

| Item | Status | Why it matters here |
|---|---|---|
| SCALE-04 (lease/stall clocks) | `PASS_WITH_RESIDUALS` | Two-clock design is in (`claims.py:46-80`, `286-357`); the passive WAL checkpoint still throttles on the caller's wall clock, and a backward step suppresses it (`reverify-scale.json`) |
| SCALE-02 residual (fairness) | `PASS_WITH_RESIDUALS` | The quota is prospective and floored at 32: a holder above the floor is blocked from *growing*, not shrunk (`claims.py:552-585`) |
| DATA-07 (audit chain) | `PASS` with residuals | Anchor deletion is still an attacker option; residual R1 is a warm verifier reporting green after a total wipe (`reverify-data.json`) |
| OS-02 (macOS case folding) | `UNVERIFIED` | Claim match keys lowercase only on `nt` (`claims.py:458`); a case-insensitive APFS volume can carry two keys for one file, and the probe is unmeasured (`audit-ledger.md:96`) |
| OPS-04 (rollback) | `PASS_WITH_RESIDUALS` | A same-generation drill works; pre-v24 tags lack `--verify` and pre-seeded config (`audit-ledger.md:107`) |
| MKT-05 (release evidence) | open | The ledger still credits FAIL artifacts and the docs contradict the live-lab report (`audit-ledger.md:102`) — evidence integrity, not runtime |

The ledger's summary is 101 answered, 76 passed, 16 open P0/P1 (`audit-ledger.md:31-45`) — a
verifier-resolved view the scorer does not reproduce (`:56-60`). Both must be green before release, by
re-issuing the auditor packages rather than only re-running probes.

### 13.3 Properties of the design that are limits, not bugs

- **`needs_you` is human-only.** A level-3 escalation to the Primary never raises it
  (`_board/escalations.py:502-507`); if nobody reads the board, an internal question can sit
  indefinitely — attention traded against latency.
- **Tier-A scopes downgrade claims enforcement to `warn`.** `auto` means `warn` on tier-A
  (`_hooks/pre_tool.py:3041`) and the config accepts `off` (`_hooks/config.py:233-234`): two lanes can
  write one file and the conflict is reported, not prevented.
- **Same-family judging is disclosed, not blocked.** `verdict_record` stamps the families
  (`verification.py:311-325`); a single-family deployment gets correlated judges.
- **A forced close closes.** `force=True` guarantees only the labels — `verified:false`,
  `closed_by="forced"`, skipped-writer list (`_bus/scopes.py:696-709`). Nothing *prevents* closing a
  broken swarm.
- **Budget counts rows, not processes** (`_bus/campaigns_audit.py:11-12`): a crashed-but-unreconciled
  member still occupies budget.
- **The lane's write path comes from the packet, not from governance.** The clamp enforces a path; it
  does not choose one. That is structural and is the root cause of live-lab finding 1.
- **The shell guard over-blocks read-only inspection.** `_BUS_WRITE_API_RE` (`_guard/paths.py:25-29`)
  matches bus writer names (`scope_close`, `step_submit`, `verdict_record`, …) inside *any* shell or
  `execute_code` payload, so a read-only `grep` naming such a symbol is refused. It happened three times
  while writing this report — twice on shell commands and once on the script that wrote this section. The
  intent is right; the operand is command text, so inspection and documentation pay for a defence aimed
  at mutation.

### 13.4 Open governance questions

1. **Should a skip with no delta be silent?** Today it is (`verification.py:583-584`). Where a writer's
   tools failed early, "no delta" and "did nothing" are indistinguishable.
2. **Should claims migrate between scopes?** `claim_transfer` is scope-local (`claims.py:795-949`); the
   claim group shares only conflict *detection* (`523-549`). A lane changing pods must release and
   re-acquire.
3. **What is the contract for a refinery failure?** It has `max_attempts=2` and no verdict requirement
   (`_bus/scope_ops.py:249-252`) and lands in the ordinary retry-or-freeze path with no
   integration-specific escalation.
4. **Should the escape latch have a path-scoped acknowledge?** The live lab recommends it
   (`live-lab-report.md:60-61`); the answer today is "escalate via `hive_post`" (`pre_tool.py:1918-1922`),
   which assumes a live coordinator.
5. **Should capacity queueing appear in `needs_you`?** A queued spawn is `ok:true`
   (`_tools/spawn.py:1137-1155`), so a swarm can be blocked on capacity while the human sees nothing.

---

## 14. Reading order for a reviewer

1. `_policies/profiles.py:83-565` — the role table; everything else follows from it.
2. `_policies/capability.py:239-352` — the write/judge/coordinator clamps.
3. `_bus/claims.py:286-357`, `588-741` — lease semantics and expiry.
4. `_bus/steps.py:528-696` — submit, gate interaction, retry-or-freeze.
5. `_bus/verification.py:268-497` — anti-self-judge and the evidence gate.
6. `_bus/scopes.py:647-854` and `_tools/scope_lifecycle.py:760-839` — close, cancel,
   integrate-before-close.
7. `_hooks/pre_tool.py:3035-3071`, `_hooks/post_tool.py:117-190` — the two hooks that make claims and the
   project root real.
8. `docs/v25/live-lab-report.md:38-50` — what a real model did to all of it.
