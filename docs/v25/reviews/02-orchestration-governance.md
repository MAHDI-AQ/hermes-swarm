# Review 02 — Orchestration & Governance (depth 0–4 pyramid)

**Target:** `hermes-swarm-native` at frozen SHA `8eec919` (working-tree fixes were not reviewed).
**Lens:** orchestration and governance, with a depth-0…4 pyramid: Primary → coordinator (+ secretary/documentation helpers) → workstream leads → lead kids as workers → worker subagent helpers.
**Method:** read-only review of `AGENTS.md`, `docs/ARCHITECTURE.md`, the v25 question bank/findings, `_hooks/*`, `_tools/*`, `_bus/{roster,verification,claims,scopes,messaging,campaigns_audit}.py`, and `_runner/*`; plus throwaway temp-DB probes at the frozen SHA (no live model calls, no installs, no repository writes).
**Verdict:** **CHANGES REQUIRED.** Depths 0–3 exist as a real, code-enforced skeleton. Depth 4 (worker subagent helpers) does not exist, the `max_spawn_depth` cap is both off-by-one and not a cap on `hive_spawn`, and two “no self-approval” paths allow a coordinator or verifier to turn unverified work into a `verified=true` close.

---

## 1. Executive summary

The plugin has a genuine governance skeleton:

- Primary is blocked from writes/QA/browser/delegation while an explicit swarm scope is open (`_hooks/pre_tool.py:781-795`).
- Only a coordinator/lead can spawn; workers are refused in the tool layer (`_tools/spawn.py:421-430`) and `delegate_task` is banned for every teammate (`_hooks/pre_tool.py:752-770`, `_policies/capability.py:377-379`).
- Coordinator/lead writes are clamped to docs, markdown, `.swarm`, and explicit record globs (`_policies/capability.py:265-300`).
- An author or scope owner cannot record a verdict on its own step (`_bus/verification.py:301-302`).
- Human-audience escalations are root-owner-only, and the ladder worker → coordinator → parent coordinator → primary → human is implemented (`_bus/messaging.py:634-668,714-726,744-762`; `_watchdog/nudges.py:99-143,235-260`).
- Nested scopes are role-gated and cycle-checked (`_tools/scope.py:67-86`; `_bus/scopes.py:72-85`).

But the pyramid is not uniformly enforced:

1. **Depth 4 is not supported as “worker subagent helpers.”** A worker cannot call `hive_spawn` (tool role gate) and cannot call `delegate_task` (hook + toolset ban). Only a coordinator/lead can grow the tree.
2. **`max_spawn_depth` does not mean what its label says.** `max_spawn_depth=4` refuses a depth-4 sub-swarm; `max_spawn_depth=1` refuses the first nested sub-swarm. It also has no effect on `hive_spawn`, which can build an arbitrarily deep chain of coordinators/leads inside one scope.
3. **A verifier can self-pass its own QA step.** `scope_verification_summary()` counts that self-pass as `has_judge_pass`, so a writer with its own exit-0 evidence can close `verified=true` without any independent reviewer (`_bus/verification.py:154-167`; probe below).
4. **A coordinator can skip writer steps and close `verified=true`.** Skipped steps are excluded from both gates (`_bus/verification.py:137-140,547-549`; `_bus/scopes.py:533-546`; `_tools/tasks.py:765-768,824-836`). Force-close at least records `verified=false`; skip-close does not.
5. **Claims are not write ACLs.** The write ACL is the roster/step `allowed_paths`; claims only veto an overlap when a concrete prefix was claimed (`_hooks/pre_tool.py:965-996`). A coder spawned with no paths gets effective `("**",)` and claims nothing.
6. **A dead coordinator/lead has no automatic successor.** The watchdog finds and nudges the next authority, but does not reassign leadership or the child scope; a dead lead’s sub-scope can only be force-closed by the parent/root, which discards verification.

---

## 2. Depth-0…4 test matrix

The matrix distinguishes **scope depth** (`scopes.depth`, created by `hive_scope(open, parent_scope_id=…)`) from **agent depth** (spawned `hive_*` teammates). The target pyramid is agent depth; the plugin only stores depth on scopes. D0–D3 were exercised at the bus/policy layer and by code inspection of the tool/hook gates; no live model or `hive_spawn` call was permitted in this review.

| Level | Target entity | Mechanism in the plugin | Test / observation at `8eec919` | Result |
|---|---|---|---|---|
| **D0** | Primary (vision, chats with owner) | Root `scopes` row (`depth=0`, owner = primary); `pre_tool_call` Vision-Only gate blocks write/shell/browser/`execute_code`/`delegate_task` while the explicit scope is open (`_hooks/pre_tool.py:781-795`) | Root scope opens; gate is code-enforced. **Caveat:** the owner can call `hive_scope(action='suspend')`; the same hook then returns allow (`_hooks/pre_tool.py:723-724`), so the gate is one tool call from being switched off by the agent itself. | **PASS with P1 caveat** |
| **D1** | Coordinator + coordinator helpers (secretary/documentation) | Primary may spawn only a coordinator first (`_tools/spawn.py:431-448`); coordinator has `swarm-manage`, can spawn secretary/planner/lead (`_policies/profiles.py:83-121,570`); secretary is a non-manager doc writer (`profiles.py:470-488`) | Coordinator role is `can_manage=True`; secretary exists and is a write-docs-only role; nested sub-swarms are refused for a plain coder and allowed for a coordinator (`_tools/scope.py:67-86`; probe). | **PASS** |
| **D2** | Workstream lead | `lead` has the same `can_manage`/spawn/close authority as `coordinator` (`_policies/profiles.py:103-121`); a lead can open a child scope with `parent_scope_id` and own it | Coordinator-opened child scope succeeds; lead role is functionally a coordinator. The plugin does **not** create a D2 lead scope for a workstream automatically; the coordinator must call `hive_scope(open, parent_scope_id=…)` or spawn a lead and have it do so. | **PARTIAL (manual topology)** |
| **D3** | Lead kids as workers | A lead can spawn coder/verifier/etc. workers; a worker cannot spawn (`_tools/spawn.py:421-430`); child toolsets ban `swarm-manage` and `delegate_task` (`_policies/capability.py:377-379`) | Worker `hive_spawn` is `unauthorized` (also measured in `docs/v25/findings/scale.json`); coder toolsets are `swarm-leaf, swarm-collab, file, terminal`; nested scope open by a coder is refused (“Only @coordinator or @lead may open nested sub-swarms”). | **PASS** |
| **D4** | Worker subagent helpers | No mechanism: a D3 worker is a non-manager; `hive_spawn` refuses it, `delegate_task` is blocked by the hook and banned from its toolset; `hive_task(split)` creates sibling *steps*, not agents | A D3 worker cannot create any D4 agent. A D4 **scope** can be created only by making the D3 node a coordinator/lead, i.e. by changing its role, which is no longer “worker subagent helpers.” | **FAIL** |
| D4 (scope variant) | A fourth nested sub-swarm | `scope_open(parent_scope_id=…)` with `DEPTH_LIMIT=0` accepts depth 5+; each parent must be owned by a coordinator/lead | Probe: `spawn_depth=0` allowed depths 1–5; `spawn_depth=5` allowed depth 4 and refused depth 5; `spawn_depth=4` **refused depth 4**. | **PASS only at 0/5; off-by-one at 4** |

### 2.1 Depth probe (temp DB, frozen SHA)

Commands used a throwaway `HERMES_HOME` and `bus.connect()`; no live agents. Results:

```text
spawn_depth=0: depth 1 ok, 2 ok, 3 ok, 4 ok, 5 ok
spawn_depth=4: depth 1 ok, 2 ok, 3 ok, depth 4 -> "scope depth 4 reaches DEPTH_LIMIT=4"
spawn_depth=5: depth 1..4 ok, depth 5 -> "scope depth 5 reaches DEPTH_LIMIT=5"
```

The check is `if DEPTH_LIMIT > 0 and depth >= DEPTH_LIMIT: raise` (`_bus/scopes.py:84`), while the manifest labels the key **“Max Sub-Swarm Depth”** and explains “Maximum nested sub-swarm depth” (`plugin.yaml`). A value of 4 therefore does not allow a depth-4 sub-swarm. The lab playbook’s `max_spawn_depth: 1` (`AGENTS.md`) refuses even the first child sub-swarm.

### 2.2 What `max_spawn_depth` does not cap

`_tools/spawn.py` contains no `DEPTH_LIMIT`/`max_spawn_depth` reference. `hive_spawn` creates a step in the resolved scope regardless of its depth (`_tools/spawn.py:728-868`). A coordinator can spawn a second coordinator (different `name`) in the same scope; that coordinator can spawn another, and so on, with `max_spawn_depth=1` and no new scope. The cap therefore limits only explicit `hive_scope(open, parent_scope_id=…)` nesting, not the agent hierarchy the config name implies.

---

## 3. Findings

Severity is impact on the stated governance target. P0 = false “verified” trust result / broken core invariant; P1 = core flow/orchestration broken or bypassable; P2 = degradation or ambiguity.

### P0-1 — A verifier can self-pass its own QA step, and the close gate counts it as independent verification

**Evidence.** `verdict_record()` explicitly allows a standalone `can_judge` member to judge its own step:

- `is_standalone_verifier = bool(standalone and step_can_judge)` (`_bus/verification.py:300`)
- the self check is skipped for that case: `if canon == owner or (not is_standalone_verifier and canon == step.child_session): raise` (`:301-302`)
- `hive_submit` sets `standalone = is_judge_role` when the verifier supplies no explicit target (`_tools/submit.py:475-480`).

`scope_verification_summary()` then counts a PASS on the verifier’s **own** step as a judge pass:

```text
self_lv = latest verdict for the judge step itself
has_self_pass = self_lv PASS and producer not owner   # does NOT exclude producer == step author
if (has_self_pass or has_target_pass) and not unresolved_fail:
    judge_pass_steps.append(...)
```

(`_bus/verification.py:154-167`). It never checks that the PASS is about a writer step.

**Probe.** A coder writer step with a delta and valid exit-0 evidence but **no verdict**, plus a verifier step that submits PASS against itself (`standalone=True`):

```text
self standalone verdict: PASS
summary: has_writer_steps=true, has_judge_pass=true, writer_steps=['api'], judge_pass_steps=['qa']
scope_qa_gate: ok=true (writer has evidence)
scope_close: ok=true, closed=true, verified=true, closed_by='coord'
```

The writer was never reviewed by a second agent, yet the root close reports independent verification. This is a direct break of “no self-approval” and of the “independent verifier” premise. The same summary logic is used by `scope_close` at `_tools/scope_lifecycle.py:588-604`.

**Impact.** A coordinator can spawn a verifier, have it submit PASS without a target (or simply instruct it to “verify its QA step”), and close a writer that only has its own test evidence. The board and close result say `verified=true`. This is a false trust result, not a cosmetic export bug.

**Fix direction.** In `scope_verification_summary()`, exclude `self_lv[1]` when its aliases intersect the QA step’s own `child_session` aliases, mirroring `_step_latest_judge_verdict()` (`_bus/verification.py:518-528`). Only a PASS on a **different** writer step (or a converged review with a different judge) should set `has_judge_pass`.

---

### P1-1 — A coordinator can skip writer steps and close with `verified=true`

**Evidence.** `hive_task(action='skip')` is authorized for the owner or coordinator (`_tools/tasks.py:765-768`) and sets the step to `skipped` without a gate (`:824-836`). Both close-time verifiers then ignore skipped steps:

- `scope_verification_summary()` skips them (`_bus/verification.py:137-140`), so `has_writer_steps=false`.
- `step_qa_gate()` returns `applicable:false` for any non-`done` status (`_bus/verification.py:547-549`).
- `scope_close()` only collects `open_steps` from `STEP_OPEN`/failed and `unverified` from `done`; skipped is untouched (`_bus/scopes.py:533-546`).
- `verified` is then `not open_steps and not unverified` (`_bus/scopes.py:546`).

**Probe.** A coder step was marked `skipped` (simulating `hive_task(skip)`), then `scope_close()`:

```text
verification_summary: has_writer_steps=false, has_judge_pass=false, writer_steps=[]
close: ok=true, closed=true, verified=true, closed_by='coord'
```

Force-close is at least marked: a forced root close with genuinely unverified work returns `verified=false` and `closed_by='forced'` (probe). Skip-close has no equivalent marker. (Force-close can still be `verified=true` when the QA summary is satisfied by the self-pass in P0-1; see that finding.)

**Impact.** A coordinator can discard failing or inconvenient work, skip every writer, and report a clean, verified close. Skipped is printed in the digest (“N skipped”), but the machine-readable `verified=true` and `has_writer_steps=false` are what the owner/dashboard consume. This is a governance bypass of the verification gate.

**Fix direction.** Treat skipped writer steps as unverified for close purposes, or require a human/owner approval to skip a writer with a delta; at minimum set `verified=false` when any writer step with a delta is skipped, and expose `skipped_writers` in the close result.

---

### P1-2 — `max_spawn_depth` is off-by-one and does not cap the agent tree

**Evidence.** `_bus/scopes.py:83-85` computes `depth = parent.depth + 1` and refuses when `depth >= DEPTH_LIMIT`. The manifest calls this “Max Sub-Swarm Depth” (`packages/plugin/plugin.yaml`, `max_spawn_depth`). With `max_spawn_depth=4`, a depth-4 sub-swarm is refused; with 1, the first sub-swarm is refused. `docs/v25/findings/scale.json` records the same behavior (“1 refuses depth 1, 2 allows depth 1 and refuses depth 2”) and calls it PASS, but that contradicts the manifest/AGENTS semantics.

Separately, `hive_spawn` has no depth check. `grep -n "DEPTH_LIMIT\|max_spawn_depth" packages/plugin/_tools/spawn.py` returns no matches. `hive_spawn` creates a step in the current scope (`_tools/spawn.py:728-868`), so a chain of coordinators/leads can be built inside one scope with `max_spawn_depth=1`.

**Impact.** The documented cap cannot express the stated pyramid, and can be bypassed by the main spawn tool. Setting the AGENTS lab value `max_spawn_depth: 1` makes nested sub-swarms impossible, while still allowing an arbitrarily deep chain of `hive_spawn` coordinators. That is a governance configuration that looks enforced and is not.

**Fix direction.** Define the semantics once (“number of levels below the root” vs “maximum scope depth”), fix the comparison to `depth > DEPTH_LIMIT` if the label is “max depth,” or rename to `max_scope_depth` and document the exclusion of root. Add an agent-depth counter (or a `parent_depth` on roster rows) and enforce it in `hive_spawn`, not only in `hive_scope`.

---

### P1-3 — The verifier write ban is opt-out; a writable verifier can edit code and then PASS it

**Evidence.** The verifier profile defaults to read-only (`_policies/profiles.py:390-409`: `allow_write_by_default=False`, `can_judge=True`). But `resolve_effective_write_policy()` treats an explicit `read_only=False` as an unlock:

- `explicit_write_unlock = (read_only is False) or (can_write is True)` (`_policies/capability.py:301`)
- `can_scoped = bool(paths) and (...) and (not eff_ro_default or explicit_write_unlock)` (`:302-306`)
- `hive_spawn` passes `read_only` straight from the caller (`_tools/spawn.py:340,349`); there is no `can_judge` hard guard.

Probe:

```text
verifier default: can_write=False, write_paths=(), read_only=True
verifier with allowed_paths=['src/'], read_only=False:
  can_write=True, write_paths=('src/', '.swarm/**'), read_only=False
```

A writable verifier is not caught by the “judge produced a write delta” check if the delta is on its own QA step. The query at `_bus/verification.py:307-316` only rejects deltas on the target step (`(?=0 AND a.step_id=?)`) or deltas produced by a step whose role is not a judge role. A verifier’s own delta has a verifier step role, so it passes. Probe:

```text
verifier writes src/app.py (delta, step=judge QA step)
verdict_record on the coder step -> PASS allowed ("edited and approved")
```

**Impact.** When a coordinator/lead passes `read_only=false` (accidentally or deliberately), the verifier can modify the very code it judges, and the `verdict_record` anti-tamper check will not stop it. That breaks the B3 judge separation and can combine with P0-1.

**Fix direction.** Make `can_judge` an unconditional read-only bit in `resolve_effective_write_policy()` (ignore `read_only=False` for `can_judge` roles), reject `hive_spawn(read_only=false)` for judge roles, and extend the bad-delta check to any delta produced by the judge anywhere in the scope, not only on the target step.

---

### P1-4 — Countermanding the primary is one tool call: `hive_scope(suspend)` unlocks Vision-Only Primary

**Evidence.** `hive_scope(action='suspend'/'resume')` is available to the owner or coordinator (`_tools/scope.py:540-577`); it writes `primary_unlocked=true` into the scope loop spec (`:557`). `pre_tool_call` returns allow for any tool when the scope is suspended/closing/closed (`_hooks/pre_tool.py:723-724`) before the role/write checks. All `hive_*` calls are also short-circuited to allow at `:643-644`, so the Primary can call the suspend action itself.

**Impact.** “Primary never builds” is true only while the scope is open and the model chooses not to call `hive_scope(suspend)`. There is no human confirmation, no command-only path, and no audit chain row for the unlock. The same is true of a coordinator that suspends the scope to hand control back. This is governance by prompt/model behavior at exactly the moment it matters.

**Fix direction.** Require the user-facing `/swarm suspend` command (host-authenticated) rather than a `hive_scope` tool action for `primary_unlocked`; or require an explicit human approval row. Record the unlock in `audit_chain`.

---

### P1-5 — Claims are collision leases, not write ACLs; the default coder is unbounded and claimless

**Evidence.** The write check is path-based (`allowed_paths`/profile globs), then a **conflict** check:

- `_hooks/pre_tool.py:965-996` only looks for `claim_conflicts_prefix()`; if no one holds a conflicting claim, the write is allowed. It never requires the caller to hold a claim.
- `subagent_start` only claims **concrete** paths (`_hooks/lifecycle.py:51-64`); wildcard/empty paths are not claimed.
- `resolve_effective_capabilities("coder")` with no paths returns `can_write=True, write_paths=("**",)` (probe); `hive_spawn` passes `[]` for `allowed_paths` when the caller supplies none (`_tools/spawn.py:402`).
- `_prebind_member_claims()` can claim prefixes for concrete paths (`_runner/work_packet.py:887-962`), but with `allowed_paths=[]` there is nothing to claim.

Probe:

```text
coder default: can_write=True, write_paths=('**',)
claim_conflicts_prefix(scope, coder, ["src/app.py"]) with no claims -> []
claim "src" by coder1; coder2 claim "src/app.py" -> ok=false, held_by=coder1
```

**Impact.** Two coders spawned without `paths` are both unbounded writers and neither holds a claim; their overlap is invisible to the claims gate. The claim system works when the coordinator supplies concrete paths and the default isolation is `worktree`, but “claims as write ACLs” is not what the code implements. In `shared_claims` (or a worktree fallback), a single coder can write the whole repo, and two coders can collide.

**Fix direction.** In `shared_claims`, require a claim for every mutating target (or auto-claim the project root for a `("**",)` writer). Refuse an unbounded writer unless the owner explicitly requested it; make `hive_spawn` require `paths` for writable roles, or auto-derive them from the step objective and pre-bind them.

---

### P1-6 — Coordinator/lead failure has no automatic replacement; a dead lead can strand its sub-scope

**Evidence.** The watchdog recovers a zombie member to `waiting` and releases claims, then resolves **one** unsticker: active coordinator → parent coordinator/owner → primary (`_watchdog/sweep.py:185-307`; `_watchdog/nudges.py:92-117`). It never reassigns the coordinator/lead role, never opens a replacement scope, and never assigns a new owner.

- `_tools/common.py:80-106` returns the latest non-retired coordinator; a dead row in `waiting`/`error` can still be selected.
- `hive_spawn` de-duplicates by role name (`_bus/roster.py:67-70`); a replacement coordinator must use a different name and is not created automatically.
- A child scope owner that dies leaves the child scope with no member able to close it: `_scope_action_close` only allows direct owner, a coordinator **member of that scope**, or an ancestor owner with `force=True` (`_tools/scope_lifecycle.py:512-538`). The parent coordinator is not a member of the child, so recovery requires `force=True`, which sets `verified=false`.

**Impact.** The pyramid survives a worker crash (step retry/freeze + nudge), but not a coordinator/lead crash without the Primary or parent agent manually spawning a replacement or force-closing the child. Overnight campaigns have no succession plan; the root becomes a single point of failure and the child pod can be stranded with unverified work.

**Fix direction.** On a zombie coordinator/lead, permit the parent authority to spawn a replacement with the same logical role (distinct name + `successor_of`), or define a deputy in the roster and promote it. Add a `scope_reassign_owner` action restricted to the parent/root owner, with an audit row, before force-close is the only option.

---

### P2-1 — Campaign control is not scoped to the caller’s campaign

**Evidence.** `hive_scope` dispatches `campaign_open/status/next_epoch/pause/resume/backlog_*` (`_tools/scope.py:422-532`). `campaign_pause`, `campaign_resume`, `campaign_next_epoch`, and `backlog_add` take `campaign_id` from the args or resolve the latest campaign for the caller’s scope (`:480-484`), then call `campaign_update`/`epoch_close` with no check that the campaign belongs to the caller’s scope, root, or authority (`_bus/campaigns_audit.py:208-231`). A lead in a child scope can pass the root campaign id and pause/advance it.

**Impact.** Campaign/epoch state is a governance control (cost/epoch breakers, morning digest). Any coordinator/lead with `swarm-manage` and the id can stop or advance it; the bus has no actor check.

**Fix direction.** Resolve the campaign by `(scope_id, root_swarm_id)` and require the caller to be the root owner or the coordinator of that scope; audit every transition.

---

### P2-2 — “Blinded” and “independent” review are author-selectable; same-model family is a warning only

**Evidence.** `hive_review(action='open')` lets the author choose `reviewers`, `blind`, and `quorum` (`_tools/collab.py:769-816`; `_bus/reviews.py:192-214`). `blind=false` is accepted. The auto cross-family judge only runs when no reviewers are supplied (`_tools/collab.py:789-804`). `verdict_record` computes `same_model_family` and stores it (`_bus/verification.py:317-329`), but `scope_qa_gate`/`_step_latest_judge_verdict` never reject a same-family judge; the summary merely emits `same_model_family_warnings` (`:185-193`).

**Impact.** “Independent” means “a different roster row with a judge role,” not a different model family or a blind context. A coordinator can list a friendly judge, disable blinding, and still pass the gate. The warning is advisory.

**Fix direction.** For `security`/`breaker`/`critic`/`verifier` steps, require `blind=true` and a different model family (or require an explicit owner override), and make `same_model_family` a gate failure for P0 scopes.

---

### P2-3 — Secretary/documentation work is classified non-writer, so it is never QA-gated

**Evidence.** `_NON_WRITER_VERIF_ROLES` includes `secretary` (`_bus/verification.py:9-13`), and `scope_verification_summary` excludes those roles from `writer_steps` (`:168-173`). But `secretary` is a writable doc role (`_policies/profiles.py:470-488`, `allow_write_by_default=True`, docs/markdown globs). A documentation-only swarm with a secretary (or a lead) can close with no writer steps and no judge pass.

**Impact.** The exact “secretary/documentation” helper described in the target can produce the project’s docs and close `verified=true` without independent review. `documenter` is correctly treated as a writer; `secretary` is not.

**Fix direction.** If a secretary/lead writes project docs, count it as a writer when a delta exists; or add a documentation-specific gate that requires a `documenter`/`editor` PASS.

---

### P2-4 — Peer mail is same-scope/parent-only and does not enforce the chain of command

**Evidence.** `hive_post` resolves addressees only within the current scope, or routes `@parent`/`@parent_coordinator` to the parent scope (`_tools/messaging.py:769-793`). There is no sibling-scope routing. `post_msg` allows the current scope’s owners, and `_roster_names` adds `primary`/`owner` for the root (`_bus/messaging.py:10-27,245-266`), so a worker can address the Primary directly instead of the coordinator.

**Impact.** Peer-to-peer mail works inside a pod and upward, not across sibling pods. That is a reasonable hierarchy, but the target’s “peer-to-peer mail” is narrower than it sounds, and a worker can bypass the coordinator to lobby the Primary. There is no enforced chain-of-command on messages.

**Fix direction.** Document the scope of peer mail explicitly; optionally require worker→primary messages to be copies to the coordinator, or expose a cross-sibling routing action through the parent.

---

### P2-5 — A single agent can still be the whole team

**Evidence.** A coder with no `paths` has `write_paths=("**",)` and can run the full implementation. A coordinator can spawn one coder, let it do all work, spawn one verifier, and close. There is no minimum fan-out, role diversity, or “one writer per workstream” check. The only hero prevention is the Primary gate (`_hooks/pre_tool.py:781-795`), and it can be suspended (P1-4).

**Impact.** The system supports the pyramid but does not require it. For a large task, a coordinator can still produce a one-worker “swarm,” which is effectively hero mode with extra process. This is acceptable for small tasks, but the UI/close result should not imply a team was used.

**Fix direction.** If the product promise is “no hero,” add an explicit `min_writers`/`min_judges` policy for scopes above a size threshold, or surface `single_writer=true` in the close digest/board so the owner can see the truth.

---

## 4. Enforcement type by invariant

| Claim | Enforced by | Assessment |
|---|---|---|
| Primary cannot write/run/build while swarm open | `_hooks/pre_tool.py:781-795` | Enforced, but self-suspend unlocks (P1-4) |
| Only coordinator/lead may spawn | `_tools/spawn.py:421-430`; `_policies/capability.py:377-379` | Enforced |
| Worker cannot `delegate_task` | `_hooks/pre_tool.py:752-770`; `_policies/capability.py:377-379` | Enforced |
| Coordinator read-only on source | `_policies/capability.py:265-300` | Enforced (docs/.swarm clamp) |
| Verifier write ban | `_policies/profiles.py:390-409` + `capability.py:301-316` | Default only; `read_only=false` opt-out (P1-3) |
| No self-approval | `_bus/verification.py:301-302` | Author/owner blocked; QA-step self-pass and skip-close bypass (P0-1/P1-1) |
| Claims are write ACLs | `_hooks/pre_tool.py:965-996`; `_hooks/lifecycle.py:51-64` | Not ACLs; conflict leases only (P1-5) |
| Escalation is 3-tier, human-only at root | `_bus/messaging.py:634-668,714-726,744-762`; `_watchdog/nudges.py:235-260` | Strong |
| Nested sub-swarms only by coordinator/lead | `_tools/scope.py:67-86`; `_bus/scopes.py:72-85` | Strong |
| Depth is capped at `max_spawn_depth` | `_bus/scopes.py:83-85` | Off-by-one and scope-only (P1-2) |
| Coordinator/lead failure is reassigned | none | Not enforced; watchdog nudges only (P1-6) |
| Campaign/epoch control is owner-scoped | `_tools/scope.py:422-532` | Not enforced (P2-1) |
| Blinded/independent review | `_bus/reviews.py:168-214`; `verification.py:185-193` | Author-selectable / warning-only (P2-2) |

---

## 5. What is genuinely strong (keep)

- **Coordinator-first spawn gate.** The refusal messages are actionable and the rule is enforced in the tool, not just the prompt (`_tools/spawn.py:266-271,431-448`).
- **Worker spawn denial.** The role check uses the roster’s canonical `role_profile`, not the caller’s claim (`_tools/spawn.py:421-430`). The `scale.json` probe also measured it.
- **Coordinator write clamp.** It works even for nested scope paths: `src/` becomes `src/docs/**`, `src/*.md`, etc. (`_policies/capability.py:194-236`; probe).
- **Anti-self verdict at the normal path.** An author and the scope owner are refused (`_bus/verification.py:301-302`; probe).
- **Human-only escalation.** `audience='human'` can only be resolved by the root owner, and non-root callers cannot request it (`_bus/messaging.py:714-726,744-762`; `_tools/messaging.py:67-69`).
- **3-tier escalation ladder.** Worker → coordinator → parent coordinator → primary → human, with bounded nudges and a human pause (`_watchdog/nudges.py:92-143,235-260`).
- **Nested scope authorization and cycle detection.** A coder is refused; a coordinator is allowed; ancestor cycles are detected even at `DEPTH_LIMIT=0` (`_tools/scope.py:67-86`; `_bus/scopes.py:72-85`).
- **Per-step close gate.** LIFE-07’s fix is present: `scope_qa_gate()` checks each writer step independently and child scopes are included (`_bus/verification.py:541-632`; `_tools/scope_lifecycle.py:562-604`).
- **Role catalog.** Coordinator, lead, secretary, documenter, editor, verifier, breaker, critic, auditor, and the builder roles are distinct profiles with toolsets and write flags (`_policies/profiles.py`).

---

## 6. Keep / change / defer

### Keep

1. Coordinator-first spawn gate, worker spawn denial, and the `delegate_task` ban.
2. Coordinator/lead source-write clamp and `docs/**` authority.
3. Anti-self verdict and human-only Tier-3 approvals.
4. 3-tier escalation and watchdog recovery of crashed workers.
5. Nested-scope role gate + ancestor cycle detection.
6. Per-step `scope_qa_gate` and `scope_close` aggregation.
7. Worktree isolation and the claims conflict/lease subsystem (as collision detection, not as an ACL).

### Change (before calling the depth-3/4 pyramid supported)

1. **Fix `has_self_pass`** so a judge step’s own PASS never satisfies `has_judge_pass` for the scope; require a PASS on a different writer step or a different judge for the QA step (`_bus/verification.py:154-167`). Add a regression test with a writer-evidence-only step + self-PASS verifier.
2. **Make `can_judge` unconditionally read-only**; ignore `read_only=False` for verifier/auditor/breaker/critic/security and reject it at `hive_spawn` (`capability.py:301-316`; `_tools/spawn.py:340`).
3. **Extend the judge-delta check** to any delta produced by the judge in the scope, not just the target step (`_bus/verification.py:307-316`).
4. **Govern `skip`**: a skipped writer with a delta must make `verified=false`, or require owner/human approval; include `skipped_writers` in the close payload (`_bus/scopes.py:533-546`; `_tools/tasks.py:824-836`).
5. **Fix depth semantics**: change `depth >= DEPTH_LIMIT` to match the manifest label (or rename the key), and add an agent-depth check to `hive_spawn` so a coordinator chain cannot bypass it (`_bus/scopes.py:84`; `_tools/spawn.py` has no depth check).
6. **Make claims an ACL in `shared_claims`**: require a claim for each mutating target, and auto-claim the project root for `("**",)` writers; otherwise a coder without `paths` is unbounded and claimless (`_hooks/pre_tool.py:965-996`; `_policies/capability.py:317-332`).
7. **Add coordinator/lead succession**: on a zombie coordinator/lead, let the parent/root spawn a successor with an audit row, or promote a deputy; add a `scope_reassign_owner` action before force-close is the only recovery (`_watchdog/sweep.py:185-307`; `_tools/scope_lifecycle.py:512-538`).
8. **Require human approval for `primary_unlocked`**: move suspend/resume behind the `/swarm` command or an approval row; audit the unlock (`_tools/scope.py:540-577`; `_hooks/pre_tool.py:723-724`).
9. **Scope campaign control** to the campaign’s root/owner and audit pause/advance (`_tools/scope.py:478-519`; `_bus/campaigns_audit.py:208-231`).

### Defer

1. **Depth-4 worker helpers.** Either declare them out of scope (workers cannot spawn helpers) or add a deliberate `helper` capability for leaf workers with read-only/narrow-write grants. Do not represent the current behavior as D4 support.
2. **Minimum fan-out / role diversity.** A single coder + verifier is a valid small-task topology; if “no hero” is a hard promise, add a threshold-based policy and surface `single_writer` in the digest.
3. **Secretary/documentation verification.** Decide whether secretary-authored docs are deliverables; if yes, gate them like `documenter` work.
4. **Cross-sibling peer mail.** Add only if real workstreams need peer-to-peer lateral traffic; today the parent route is coherent and auditable.
5. **Blinded/same-family enforcement.** This is a policy choice; the current warning is adequate for non-P0 scopes but not for security-critical reviews.

---

## 7. Test gaps

The frozen SHA has no test that exercises the depth-3/4 matrix end to end. `docs/v25/findings/scale.json` measures `scope_open` depth but interprets the off-by-one as correct. There is no test for:

- a verifier self-PASS on its own QA step followed by a root close;
- `hive_task(skip)` of a writer with a delta followed by `scope_close`;
- `read_only=false` on a judge role + a judge delta on its own step;
- a coordinator crash at depth 2 with a live child scope and a subsequent recovery;
- a coordinator chain inside one scope with `max_spawn_depth=1`;
- campaign pause/advance from a child-scope lead.

Recommended regression fixtures (unit-level, no model calls): build the scope/roster/steps directly on a temp bus, call `verdict_record`/`scope_verification_summary`/`scope_close`, and assert `verified=false` for each bypass above. Add one tool-level fake-ctx test for `hive_scope(suspend)` + a write attempt to prove the Primary unlock is either blocked or audited.

---

## 8. Evidence index

| Claim | File:line / command |
|---|---|
| Depth check and off-by-one | `_bus/scopes.py:83-85`; probe `spawn_depth=4` refused depth 4 |
| `max_spawn_depth` default/unlimited | `_policies/config.py:42`; `_bus/pool.py:616-618` |
| `hive_spawn` has no depth check | `grep -n "DEPTH_LIMIT\|max_spawn_depth" packages/plugin/_tools/spawn.py` -> no matches |
| Nested scope role gate | `_tools/scope.py:67-86`; probe coder refused, coordinator allowed |
| Worker spawn denial | `_tools/spawn.py:421-430`; `docs/v25/findings/scale.json` role probe |
| Coordinator-first | `_tools/spawn.py:266-271,431-448` |
| `delegate_task` ban | `_hooks/pre_tool.py:752-770`; `_policies/capability.py:377-379` |
| Coordinator source clamp | `_policies/capability.py:194-236,265-300`; probe `src/` -> `src/docs/**` |
| Verifier read-only default | `_policies/profiles.py:390-409` |
| Verifier write unlock | `_policies/capability.py:301-316`; `_tools/spawn.py:340,349`; probe |
| Author/owner verdict block | `_bus/verification.py:295-305`; probe `REFUSED` |
| Self-PASS counted as judge pass | `_bus/verification.py:154-167,300-302`; `_tools/submit.py:475-480`; probe `has_judge_pass=true` + `verified=true` |
| Judge delta check gap | `_bus/verification.py:307-316`; probe `PASS` after judge delta |
| Skipped writer excluded | `_bus/verification.py:137-140,547-549`; `_bus/scopes.py:533-546`; `_tools/tasks.py:765-768,824-836`; probe `verified=true` |
| Force close is honest | `_bus/scopes.py:544-556`; probe `verified=false, closed_by='forced'` |
| Primary suspend unlock | `_tools/scope.py:540-577`; `_hooks/pre_tool.py:643-644,723-724` |
| Claims conflict-only | `_hooks/pre_tool.py:965-996`; `_hooks/lifecycle.py:51-64`; `_policies/capability.py:317-332`; probe no-claim -> `[]` |
| 3-tier escalation | `_bus/messaging.py:634-668,714-726,744-762`; `_watchdog/nudges.py:92-143,235-260` |
| Coordinator recovery, no successor | `_watchdog/sweep.py:185-307`; `_watchdog/nudges.py:99-117`; `_tools/common.py:80-106` |
| Child-scope close authority | `_tools/scope_lifecycle.py:512-538`; force at `:540-605` |
| Campaign control authorization | `_tools/scope.py:422-532`; `_bus/campaigns_audit.py:208-231` |
| Blinded review author-controlled | `_bus/reviews.py:168-214`; `_tools/collab.py:769-816` |
| Same-family warning only | `_bus/verification.py:185-193,317-329` |
| Secretary non-writer | `_bus/verification.py:9-13,168-173`; `_policies/profiles.py:470-488` |
| Peer mail scope/parent only | `_tools/messaging.py:769-793`; `_bus/messaging.py:10-27,245-266` |
| Single coder unbounded | `_policies/capability.py:317-332`; probe `write_paths=('**',)` |

---

**Bottom line:** the coordinator/lead/worker layers (D0–D3) are a credible, testable skeleton. The D4 worker-helper layer is absent, and three claims should not be marketed as enforced until the P0/P1 fixes land: independent verification (self-PASS), no-self-approval close (skip), and claims-as-ACLs.
