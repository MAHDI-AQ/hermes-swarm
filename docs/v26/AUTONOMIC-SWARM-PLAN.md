# Autonomic swarms and full lifecycle resilience — `v25.1 → v26.0`

> **Status: Waves 1–4 implemented and shipped in `v26.0.0`.** Wave 1 (`v25.1`, invisible plumbing),
> Wave 2 (`v25.2`, cross-session memory, dual-database sync, host resilience), Wave 3 (`v26.0`, elastic
> auto-sizing, failure reshaping, reversible landing) and Wave 4 (SwarmBench) all landed on
> `v25.1-invisible-plumbing` and are cut together as the annotated tag
> [`v26.0.0`](https://github.com/MAHDI-AQ/hermes-swarm/tree/v26.0.0) on the release commit; neither
> `v25.1` nor `v25.2` carries a separate tag. That tagged tree is CI-green on all five jobs,
> SwarmBench is `15/15` and no production gap is open. There is **no GitHub Release and no marketplace
> listing** — the tag is the artifact, so install with `git checkout v26.0.0` or a checkout. See
> [`docs/ROADMAP.md`](../ROADMAP.md) for the horizon order and
> [`docs/v25/release-gate.md`](../v25/release-gate.md) for the rows behind the `v25.0.0` tag.
> This is a handoff plan: it specifies mechanics, module placement, numeric targets, stop conditions
> and the evidence each wave must produce.

## Design principle

Keep 100% of the governance, worktree, claim, verification and cockpit machinery, and move 100% of the
plumbing below the waterline. **Replace refusal loops with transparent virtualization, auto-mediation
and self-healing wherever agent or user intent is unambiguous and safe.** The operator types one
sentence, walks away, and gets either verified work or one precise question.

Three properties define "done" for the whole programme:

1. **No wasted turns.** A worker never burns a turn on a worktree path, a missing test command, a
   read-only report path, or a teammate's lease.
2. **No false alarms.** A human editing unrelated files, a laptop sleeping, a provider outage and an
   unknown MCP tool are normal conditions, not incidents.
3. **No lost work.** Closed swarms stay readable across sessions, and any landing can be undone.

---

## Guardrails and invariants

Read this section before writing code. A change that violates any row is rejected regardless of what it
buys.

1. **Do not derail `v25.0.0`.** The v25 exit scorecard tracked in
   [`docs/v25/audit-ledger.md`](../v25/audit-ledger.md) and scored by `scripts/audit_score.py` must be
   frozen green first. Each wave lands on a branch cut from the tagged release — Wave 1 and Wave 2
   both landed on `v25.1-invisible-plumbing`; Wave 3 will land on `v26-autonomic-lifecycle`.
2. **Zero host edits.** No change to `hermes-agent` core; no dependency on, import of, or coupling to
   `antigravity-hermes-bridge`. Host capabilities are feature-detected, and every host integration has a
   stock-host fallback.
3. **Exactly nine public tools.** `PUBLIC_HIVE_TOOL_NAMES` stays at
   `hive_scope`, `hive_spawn`, `hive_post`, `hive_inbox`, `hive_memory`, `hive_artifact`, `hive_task`,
   `hive_review`, `hive_submit`. New capability is exposed as:
   - an `action` enum value on `hive_scope` / `hive_task` (e.g. `history`, `inspect_archive`, `undo`,
     `harvest_partial`, `launch`),
   - a gateway route under `/api/plugins/hermes-swarm/`,
   - a `/swarm <subcommand>` handler in `commands.py`.

   Never a tenth tool. `scripts/check_tool_namespaces.py` is the oracle.
4. **Governance invariants stay intact.** Independent read-only verification (`verdict_record`), no
   self-approval, human-only `needs_you`, append-only messages in open scopes, read-only GET routes
   (`?mode=ro`), close as a verification gate, claims as write ACLs, and worker/leaf isolation from
   owner-only surfaces.
5. **Additive schema migrations only.** `SCHEMA_VERSION` `8 → 9` and `LINEAGE_SCHEMA_VERSION` `1 → 2`
   through idempotent `CREATE TABLE IF NOT EXISTS` plus `_apply_additive_columns` in
   `store_schema.py`. Every existing database upgrades in place with zero data loss and no rewrite of
   historical rows. Board API stays `"v": 3`; new keys are additive, and absent keys must not break an
   older cockpit build.
6. **Cohesive domain ownership.** Modules are organized by the domain they own; length is an outcome,
   never a target. **The `1,100`-line module ceiling is retracted in v27**
   ([`docs/ROADMAP.md`](../ROADMAP.md) standing constraints): no wave may split a working module to hit a
   line count, and no audit or review may flag file length. Split only along a real seam (a distinct
   domain, a bounded dependency), and extract a shared helper only when duplicate copies of the same rule
   have diverged and cause behavioral difference. The module paths named below mark the domain each new
   file owns — they are not a size budget.
7. **Fail safe.** Tool handlers return `{"ok": false, "error": …}` instead of raising; hooks never raise
   and are no-ops without a swarm. Every new background path has a bounded timeout and a typed failure.
8. **Virtualization never widens a clamp.** Auto-mapping rewrites a path **into** the caller's sandbox;
   it never grants access outside `allowed_paths`. A denied path stays denied, with the denial reason
   naming the clamp rather than the raw absolute path.

---

## Quantitative exit targets

Every wave moves and asserts the same four metrics in `SwarmBench` (see Wave 4). A wave that improves
features but regresses a metric does not ship.

| # | Metric | Definition | Target |
|---|---|---|---|
| 1 | **Wasted guard / retry turn ratio** | `(gate_blocks + rejected_hive_submits) / total_child_turns` | `< 2%` on standard coding and knowledge runs |
| 2 | **False-positive human interrupt rate** | `needs_you` or escape-latch blocks on non-ambiguous goals, including while the human edits unrelated files in `project_root` | `0%` |
| 3 | **Cold-start time-to-first-worker-action** | scope open → first builder tool call | `< 10 s` for `P3`; `< 20 s` for `P5`/`P7` |
| 4 | **Cross-session and post-prune survival** | closed swarm verdicts, cost rollups, summaries and diffs still browsable from any later session after host session rows are pruned | `100%` |

Supporting counters reported alongside them: worktree path errors per run, escape-latch trips per run,
`refinery` invocations, provider-outage burned attempts (target `0`), undo success rate, and verifier
slot wait at close.

---

## Wave 1 (v25.1): Invisible plumbing and workspace virtualization

*Goal: agents never waste turns fighting worktree paths, missing test commands, read-only report paths,
or a human co-editing the same repository.*

> **Implemented; rolled into `v26.0.0` (no separate `v25.1` tag).** Wave 1 landed on
> `v25.1-invisible-plumbing` at `a7df413`, and CI
> run `48985019000` is green on all five jobs (Windows, macOS, Linux, host-doctor, docs) with pytest
> totals Windows 1149/19, macOS 1144/24, Linux 1143/25; the local run is 1151/17. SwarmBench scenarios
> 1–3 and 9 (the Wave 1 exit targets) now run green in the Wave 4 suite, which is also green 15/15.

### 1.1 Chroot-style path virtualization

`_guard/virtual_paths.py` (new), `_hooks/pre_tool.py`, `_runner/work_packet.py`.

- **Structured file-tool auto-mapping.** When a worktree-isolated caller invokes `read_file`,
  `write_file`, `patch`/`edit_file`, `glob` or `grep`/`search_files` with an absolute path `P` that
  resolves inside `project_root` and outside that lane's `worktree_path` / scratch, compute
  `rel = P.relative_to(project_root)` and return
  `{"action": "modify", "args": <rewritten to worktree_path / rel>}` **after** symlink, reparse-point,
  alternate-data-stream containment and `allowed_paths` checks on `rel`.
  Mapping **reads as well as writes** is mandatory, otherwise a worker reads a stale pre-edit file from
  `project_root` and reports a defect that no longer exists.
- **Environment and packet sanitization.** Child runner `cwd` defaults to `worktree_path`, the
  environment exports `SWARM_WORKSPACE_ROOT=<worktree_path>`, and `compile_work_packet` rewrites literal
  `project_root` prefixes in `goal`, `assignment` and `allowed_paths` to repo-relative paths (`./src/…`)
  so the prompt never teaches the model an absolute path it is not allowed to use.
- **Verifier scratch-to-artifact auto-routing.** When a read-only judge (`can_judge=True`, e.g.
  `verifier`, `critic`, `security`) calls `write_file` targeting `project_root/<rel>` (a QA report, a
  screenshot), do not fail with a role error. Redirect the write to `<lane_scratch>/<rel>` and register
  it as a room-scoped CAS `hive_artifact`, visible in the cockpit `Files` tab and addressable by the
  verdict that cites it.

### 1.2 Live human co-editing via implicit human claims

`_guard/root_latch.py`, `_hooks/post_tool.py`, `_runner/worktrees_handback.py`.

- **Eliminate false-positive escape latches** by replacing blind directory-diff latching with causal
  attribution. Track `(path, inode, mtime_ns, size, sha256)` for `project_root` files modified
  externally: files already dirty at `scope_open`, and files changed while no lane command referenced
  `project_root` and outside the git-tracked paths of active lanes.
- Classify externally added or edited files as **implicit `human` claims**
  (`holder_session='human:external'`), surfaced gently in cockpit `Claims` as *"Edited by you"* — not as
  `project_root_escape`.
- Fire `project_root_escape` **only** when a clamped lane's tool call causally mutates `project_root`
  `HEAD`, or overwrites git-tracked or swarm-claimed files outside its clamp.
- **Non-destructive merge around human edits.** At `integrate_scope_worktrees`, allow fast-forward or
  three-way apply whenever swarm lane diffs do not overlap `human:external` dirty paths, using
  path-scoped index updates or worktree apply rather than rejecting the whole repository for an
  unrelated untracked screenshot. Escalate to `needs_you` **only** on true file or hunk overlap between
  a swarm delta and a human dirty file, and name the overlap.

### 1.3 Event-driven claim wait queue

`_bus/claims.py`, `_tools/tasks.py`, `_runner/wake_steer.py`.

In shared-repo mode, when worker B requests or touches a path currently leased by active worker A, and
the path is inside B's `allowed_paths`, support `wait_on_conflict=True` (default for
`hive_task(claim)`): record a `claim_waiters` row, park B at `state='waiting'` at zero token cost,
subscribe to `claim.released` on `EVENT_HUB`, and auto-acquire plus wake B the instant A releases the
path. No idle polling: the wake is event-driven, consistent with the existing `data_version`-fenced
stream. A waiter that outlives the lease owner expires with a typed reason rather than hanging.

### 1.4 Self-driving verification: auto-oracles and in-submit execution

`packages/plugin/_oracles/` (new), `_tools/submit.py`.

- **200 ms toolchain preflight** (`_oracles/preflight.py`). At `scope_open`, detect available repo
  runners and host binaries — `pytest`, `vitest`/`jest`/`npm test`, `cargo test`, `go test`, `tsc`,
  `node`, `ruff`, `playwright`, a local `chromium`/`chrome` binary — under a 200 ms cap. Persist the
  result in `scopes.oracle_manifest_json` and render the exact available commands in
  `compile_work_packet`, so a verifier never spends a turn discovering that `playwright` is missing.
- **Zero-dependency built-in fallback oracles** (`_oracles/builtins.py`). When a step has no explicit
  `evidence_cmd` and the repo has no test suite, assign a deterministic validator by touched extension:
  - `.html` / `.htm` / `.svg`: HTML parse, inline `<script>` syntax check (`node --check`), local
    relative asset check, plus an optional headless console-error pass when a browser is in
    `oracle_manifest_json`;
  - `.py` / `.js` / `.mjs`: `py_compile` / `ast.parse` / `node --check`;
  - `.json` / `.yaml` / `.toml`: strict syntax/schema parse;
  - `.md` / `.txt`: non-empty UTF-8, required contract headings present, valid citation references, zero
    broken relative links.
- **Auto-run `evidence_cmd` inside `hive_submit(done)`.** When a writer submits `done` and no valid
  evidence artifact exists for the current `git_tree_sha`, do not bounce with *"run verification
  checks first"*. Execute the step's `evidence_cmd` (or the built-in oracle) inside the submit call,
  under `set -o pipefail` on POSIX and a bounded timeout:
  - exit `0` → record the tree-SHA-bound evidence artifact and complete the submission in one turn;
  - non-zero → return
    `{"ok": false, "error_code": "verification_failed", "command": …, "returncode": …, "stderr_tail": …}`
    so the worker fixes the real defect instead of guessing.

---

## Wave 2 (v25.2): Cross-session memory, dual-database sync and host resilience

*Goal: zero amnesia across sessions, zero split-brain drift with the host session store, and resilience
to updates, MCP tools, provider outages, sleep and non-git folders.*

> **Implemented; rolled into `v26.0.0` (no separate `v25.2` tag).** Wave 2 landed as `9e26719` on
> `v25.1-invisible-plumbing` (no separate
> `v25.2-dual-store` branch). CI run `49000572842` is green on all five jobs (Windows, macOS, Linux,
> host-doctor, docs), with pytest totals Windows 1221/19, macOS 1216/24, Linux 1215/25 and local
> 1223/17. SwarmBench scenarios 4–7 (the Wave 2 exit
> targets) now run green in the Wave 4 suite, which is also green 15/15.

### 2.1 Cross-session history and same-repo collision guard

`_bus/lineage.py`, `_bus/archive.py`, `dashboard/routes_read.py`, `packages/desktop/`.

- **`LINEAGE_SCHEMA_VERSION = 2`** (`session_lineage.db`) adds two lightweight tables:

  ```text
  swarm_catalog(root_swarm_id PRIMARY KEY, owner_session, project_root_realpath, repo_label,
                goal_title, profile, state, verified, steps_done, steps_total, cost_usd,
                total_tokens, git_base_sha, git_landed_sha, integrate_branch,
                pinned INTEGER DEFAULT 0, summary_digest, created_ts, closed_ts, db_relpath)

  workspace_locks(project_root_realpath PRIMARY KEY, active_root_swarm_id, owner_session, acquired_ts)
  ```

- **Owner-scoped read access, workers stay fenced.** Add
  `hive_scope(action='history', repo='current'|'all', query=…, limit=20)` and
  `hive_scope(action='inspect_archive', target_swarm_id=…)`, restricted to Primary (`owner`) and never
  exposed to leaf workers, preserving prompt-injection isolation. Add `GET /swarms`, a
  `/swarm history` slash command, and a **Past Swarms** drawer in the cockpit so an authenticated human
  in any later session can browse archived boards, verdicts and diffs for this repo or all repos,
  pin/unpin a swarm, and fork it into the current session (`POST /fork`).
- **Same-repo collision guard.** When `hive_scope(open|launch)` targets a `project_root_realpath` that
  already has an `open` row in `workspace_locks` from another live session, refuse silent double
  mutation and return a typed choice — `attach`, `queue`, or `isolated_branch` — so two chat tabs never
  clobber one repository.

### 2.2 Dual-database lifecycle sync

`_bus/scopes.py`, `_watchdog/retention.py`.

- **Close-time archival capsule** (`SCHEMA_VERSION = 9`). On `scope_close` / `scope_cancel`, snapshot
  final per-member telemetry (`input_tokens`, `cached_tokens`, `output_tokens`, `reasoning_tokens`,
  `cost_usd`, `model`) plus a compact per-member turn/deliverable digest into the swarm database
  (`member_snapshots`, `scopes.close_capsule_json`) and update `swarm_catalog`. `/telemetry` and
  `/transcript` fall back to these snapshots whenever the host session store has pruned the rows.
- **Parent-coupled two-tier retention** — no surprise disappearance on day 14:
  - **Tier 1 (24 h after close):** prune `scratch/` and remove already-merged `/wt/<hash>` worktree
    directories, keeping branch refs until the retention window or manual undo expiry ends.
  - **Tier 2 (`retention_days`, default 14 d):** when `pinned == 0`, prune unreferenced intermediate
    blobs and `VACUUM`, but **never** delete a swarm database or its close capsule while
    `owner_session` (or its compacted `tip_session_id` lineage) still exists in the host session store.
- **Privacy tombstone sync.** During idle retention sweeps, if the host store is readable and a closed
  swarm's `owner_session` and every lineage `tip_session_id` have been deleted by the user, and
  `pinned == 0`, purge that partition's database, CAS blobs and catalog row, so "Delete chat" leaves no
  hidden prompt data behind.
- **Self-healing storage.** `/swarm repair` plus graceful reads: if an external cleaner deletes files
  under `blobs/` or `wt/`, `/artifact` returns a metadata tombstone (`blob_missing: true`, summary, SHA
  and verdict preserved) instead of a 500, and open worktrees re-materialize from
  `swarm/<scope>/<lane>` on wake.

### 2.3 Host updates, MCP tools, provider outages, non-git folders, OS sleep

`_runner/hermes_bridge.py`, `dashboard/routes_read.py`, `_policies/capability.py`, `_hooks/pre_tool.py`,
`_runner/child_turn.py`, `_runner/work_packet.py`, `_runner/shadow_git.py` (new), `_watchdog/service.py`,
`packages/desktop/`.

- **Host update canary.** Cache `PRAGMA table_info` checks on the host session store before telemetry or
  transcript queries; if columns change in a future host release, degrade to live telemetry plus swarm
  capsules with a non-fatal compatibility flag. `verify_host_internals()` is checked by `/swarm doctor`
  and at registration: if private host hooks drift, fall back to public subagent tool delegation instead
  of crashing mid-spawn.
- **Third-party MCP and unknown-tool gate.** Any tool outside host built-ins and
  `PUBLIC_HIVE_TOOL_NAMES` (for example `mcp__*` servers or third-party plugins) defaults to
  **mutating / Tier-3 gated** for a vision-only Primary and for `can_judge` read-only roles, unless the
  tool metadata carries `readOnlyHint=True` or the name matches a strict read-only verb allowlist
  (`get_*`, `list_*`, `read_*`, `search_*`). Denials name the rule, not just the tool.
- **Lossless provider freeze and context adaptation.** Classify `401`, `402`, quota exhaustion and
  local-endpoint `ConnectionRefused` separately from task errors: never increment `step.attempt`, park
  lanes in `paused_provider`, pause the watchdog, and resume cleanly on `/swarm resume`. Scale
  `compile_work_packet` file-index and board-context budgets to the active model's reported context
  window so small-context local models work without truncation surprises.
- **Invisible shadow git for non-git folders.** When `hive_scope(open|launch)` runs in a directory
  without `.git`, initialize a separated shadow repository under `<swarm-bus>/shadow-git/<scope_id>/`
  (`--git-dir=<shadow> --work-tree=<project_root>`). Non-git folders then get diff previews,
  `git_tree_sha` evidence binding and one-click `/swarm undo` without creating a `.git` directory inside
  the user's folder.
- **Drift, missing workspace, disk and secret guards.** If `project_root` is moved or deleted mid-run,
  transition to `paused_workspace_missing` and stop the sweep quietly. If the user checks out another
  branch mid-swarm, land onto `swarm/<scope>/integrate` instead of merging onto the wrong branch, and
  ask where to apply. Check `shutil.disk_usage(bus_root)` before worktree fanout (`< 2 GiB` free →
  shared-claims mode), block auto-committing generated files `> 25 MiB`, and scan posts, artifacts and
  lane commits for `.env` / live credential patterns (`sk-`, `ghp_`, `AKIA`, PEM headers) before
  persistence.
- **Laptop sleep grace and polite reboot prompt.** Measure the elapsed delta between watchdog ticks; a
  gap above 60 s (sleep/hibernate) shifts active stall deadlines by `gap + 120 s` so waking a laptop
  never false-stalls active agents. After an unclean shutdown with open scopes, keep orphaned steps
  parked and surface one cockpit/CLI prompt — `[Resume] [Keep Parked] [Cancel]` — instead of silently
  burning credits, unless the scope is an opted-in autonomous campaign. The desktop UI renders every
  preview and diff through `/artifact` and `/attachment` HTTP routes, with zero `file://` URLs, so
  WSL2, SSH and container gateways work unchanged.

---

## Wave 3 (v26.0): Elastic auto-sizing, autonomic self-healing and reversibility

*Goal: type one sentence and walk away — automatic profile selection, failure reshaping, one-click undo
and PR-ready proof capsules.*

> **Implemented and shipped in `v26.0.0`.** Wave 3 is the release body of the `v26.0.0` tag; the
> mechanical detail below matches what landed.

### 3.1 Fused fast launch and elastic `profile: auto`

`_bus/profiles.py`, `_tools/scope.py`, `commands.py`, `packages/desktop/`.

- **Default `profile` when unset or `auto`** is chosen by a deterministic turn-0 blast-radius estimator
  over the goal and the repo index:
  - single file, small bug, direct question → `P3` pocket (one builder, one verifier, shared claims,
    fused launch);
  - multi-file feature (2–8 files, one surface) → `P5` / `P7`;
  - multi-surface work → `P9` / `P12`.
- **Fused launch.** `hive_scope(action='launch', goal=…, auto_team=True)` opens the scope, runs the
  200 ms preflight, plans the initial DAG and dispatches turn 1 of the builder/coordinator in a single
  tool call, halving cold-start latency.
- **Live elastic promotion and retrenchment.** `@coordinator` may promote `P3 → P5 → P7 → P12` mid-run
  only while ready-step fanout across disjoint subtrees exceeds active seats, and auto-parks or retires
  surplus lanes as waves converge. Capacity still comes from the host profile
  ([`docs/architecture/07-capacity-and-residency.md`](../architecture/07-capacity-and-residency.md));
  the plugin sizes roles, not model memory.
- **Progressive cockpit.** Panel density follows `profile.ui.surface`: `status` renders a compact
  three-avatar pill plus a live diff summary with an *Expand mission control* toggle; `cockpit` and
  above open the full five-tab view.

### 3.2 Autonomic failure reshaping and headless Primary arbitration

`_bus/steps_dag.py`, `_runner/outer_loop.py`.

- **Reshape before attempt 2.** When attempt 1 fails on `timeout`, `context_length_exceeded` or
  `loop_entropy`, trigger a deterministic or coordinator `step_split` into smaller file-scoped
  sub-steps instead of blindly retrying the identical prompt.
- **Closed-loop conflict resolution.** On merge conflict at submit or close, auto-create the
  `@refinery` step seeded with both lane diffs and their step goals, and chain an independent
  `@verifier` check on `swarm/<scope>/integrate` (`requires_verdict=True` in strict mode) before
  finalizing close. Interrupt the human only if refinery and verification both fail.
- **Bounded headless Primary arbitration (level-3 closure).** When `@coordinator` opens a level-3
  (`audience='primary'`) question and Primary has no active turn, run one bounded read-only Primary
  turn against conversation history and `vision_anchor`. If the answer follows from prior user context,
  Primary replies and unblocks the coordinator autonomously. Only genuine product ambiguity or Tier-3
  risk mints a level-4 `needs_you` as a structured multiple-choice card with a recommended default.

### 3.3 Reversibility, partial harvest, proof capsules and repo flywheel

`_tools/scope_lifecycle.py`, `commands.py`, `playbooks.py`.

- **Verified completion receipt and undo.** Every closed scope emits a structured `completion_receipt`:
  files landed, base→head commits, verification commands with exit codes, independent judge verdicts,
  visual attachments, cost, elapsed time. `hive_scope(action='undo')` / `/swarm undo` and a cockpit
  *Undo merge* button verify `project_root` `HEAD == git_landed_sha` (or clean revertability), then
  reset/revert to `git_base_sha` while **preserving `swarm/<scope>/integrate`**, so no work is ever
  lost. Unattended campaigns land on `swarm/<campaign>/ready` and produce a morning executive brief
  instead of mutating the default branch.
- **Live course correction and partial harvest.** `/swarm-goal <updated goal>` preserves completed
  non-conflicting steps and commits, selectively invalidates and replans affected downstream steps, and
  delivers `[Course Correction]` steers to active lanes. `hive_scope(action='harvest_partial')` /
  *Land verified work now* integrates only branches from `done` + `verified` workstreams and moves
  blocked or failed steps into follow-up backlog items.
- **Standalone proof capsule and repo memory flywheel.** `/swarm export` writes a self-contained,
  secret-redacted single-file HTML capsule (DAG, diffs, check output, independent verdicts, embedded
  screenshots, cost) suitable for attaching to a pull request. Verified per-repo toolchain facts
  (`test_cmd`, `package_manager`, `build_layout`) are promoted into `playbooks.db` on verified close, so
  later swarms on the same repository skip environment discovery.

---

## Wave 4: SwarmBench continuous verification suite

`packages/plugin/tests/swarmbench/` (new).

> **Implemented and shipped in `v26.0.0`.** Ten scenarios plus five suite-level checks (record schema,
> metric gate, mock model, plan coverage) live on `v25.1-invisible-plumbing` alongside Waves 1–3 and
> ship in the `v26.0.0` tag. The bench is green **15/15** and records **no production gaps**. There is
> no GitHub Release and no marketplace listing — the tag is the artifact.

A ten-scenario end-to-end harness, runnable against a deterministic local SSE mock model in CI and
against real models in release labs. Each scenario asserts the four programme metrics, writes a JSON
record using the existing finding schema shape, and fails the release gate on regression.

| # | Scenario | What it proves |
|---|---|---|
| 1 | One-file static app (`P3` auto-selected) | zero coordinator overhead, built-in HTML/JS oracle runs inside `hive_submit`, `< 10 s` to first edit, `0` blocked retries |
| 2 | Multi-lane overlapping feature (`P7`) | path virtualization yields `0` worktree path errors; conflict → auto-`@refinery` → `@verifier` → clean atomic close |
| 3 | Human live co-editing | operator edits `README.md` and drops an image mid-run → classified `human:external`, `0` escape-latch trips, clean merge around human files |
| 4 | Knowledge synthesis (`P5`, non-git folder) | runs in a plain directory via shadow git, verifier report auto-routes to a CAS artifact, doc oracle passes, undo restores the exact pre-swarm folder state |
| 5 | Cross-session archive and prune simulation | close swarm A, delete its subagent rows from a mock host store, query `hive_scope(history)` and `GET /swarms` from a fresh session → cost, verdicts and summary capsules intact |
| 6 | Same-repo dual-session collision | open swarm B on the same `project_root` while A is `open` → `workspace_locks` catches it with a typed choice |
| 7 | Privacy tombstone sync | delete the parent session → the retention sweep purges that swarm's partition and blobs completely |
| 8 | Provider outage and laptop sleep | inject `429` / `ConnectionRefused` plus a multi-hour tick jump → `0` burned attempts, `0` false stall kills, clean `/swarm resume` |
| 9 | Unknown MCP tool confinement | read-only `@verifier` and a vision-only Primary attempt an unannotated `mcp__db__execute` → blocked as Tier-3/mutating; a `readOnlyHint=True` search tool → allowed |
| 10 | Mid-flight course correction and partial harvest | update the goal mid-run, freeze one of three lanes, run `harvest_partial` → two verified lanes land, one parks in backlog, `/swarm export` produces valid standalone HTML |

CI shape: all ten rows run against the mock model on every push (`pytest packages/plugin/tests/swarmbench`),
and the records are uploaded as an artifact. Release labs run the same ten rows against a live model
route. No scenario may hardcode a provider or model; the suite asserts that.

The implemented rows differ in places from the sketch above (for example the implemented row 6 is
flaky/bad-lane recovery, not dual-session collision, and row 7 is provider outage): `docs/SWARMBENCH.md`
is the contract for what actually runs.

### Wave 4 evidence (v26.0, shipped in the `v26.0.0` tag)

**Implemented:** `packages/plugin/tests/swarmbench/` — ten numbered scenarios (one module each),
a loopback deterministic SSE model (`mock_model.py`), the room/ledger harness (`harness.py`), the
four-metric evaluator (`metrics.py`), the finding-shaped record writer (`record.py`), a runner and
a pytest entry point. `docs/SWARMBENCH.md` documents the contract.

Run: `python -m pytest packages/plugin/tests/swarmbench -q` (no network, no API key; about 8–9
minutes for all ten rows on the reference Windows host). Records are written per scenario; `SWARMBENCH_RECORD_DIR` keeps them and
CI uploads them as an artifact.

What the rows drive, end to end: `hive_scope(action='launch')` (auto profile, 200 ms preflight,
DAG plan), the `pre_tool_call` guard (Wave 1.1 virtualization, clamps, claims, human attribution),
the spawn worktree provisioner, `hive_submit` (contract, evidence, in-submit builtin oracles),
`@refinery` conflict chain, close gate + completion receipt, close capsule + lineage archive reads,
shadow git, `harvest_partial`, `undo_scope_git`, provider park/resume, and the FastAPI board routes.

Measured on the green rerun (15/15 tests, ten records, no gaps):

* wasted guard/retry ratio `0.00%` on every row except the flaky-lane row, which injects one failure
  and records metric 1 as exempt by design;
* false-positive human interrupts `0` (row 7 exempts metric 2: an outage *should* ask);
* cold start `1.13 s`–`8.11 s` against the `10 s` (P3) / `20 s` (P5/P7) targets;
* cross-session survival `100%` after host session rows are pruned;
* row 10's board payload `34,123 B` (~33 KB) at `board_limit=20` (limit 96 KB).

Close-gate refusals that are correct governance are no longer recorded as gaps. Row 9 (partial
harvest) is terminal on purpose: the harvest cancels the scope, so the harness skips the close
(`Case.skip_close`) and asserts `closed`/`cancelled` plus the kept `swarm.db`. Rows 6 and 10 leave
plan lanes the scenario never runs (a broken builder, surplus capacity, an unclaimed judge step);
the gate's refusal is kept as a note plus `close.gate_refused` in the record. A forced close that
lands unverified, or one refused for an unverified writer delta, still records a gap.

**The eight gaps the first run recorded are all fixed; no production gap is open.** Shadow-git
detection no longer mistakes a plain folder inside a checkout for a work tree and `undo` is an exact
restore (`_runner/shadow_git.py`); `undo_scope_git` routes non-git roots through the shadow repo
(`_tools/scope_lifecycle.py`); `harvest_partial` names a branchless lane (`_tools/scope_lifecycle.py`);
a judge's report routes into the minted confined scratch instead of being refused
(`_hooks/pre_tool.py`); the conflict chain's chained verifier is claimable once the refinery submits
(`_bus/autonomic.py`); `GET /swarms` keys on the authenticated session and `POST /say` accepts a
room-wide owner message (`dashboard/routes_read.py`, `dashboard/routes_write.py`). Each fix is pinned
by a regression test in `test_v26_wave4_swarmbench_gaps.py` or `test_v26_swarmbench_gaps.py`; the gap
table with "what changed / where" is in `docs/SWARMBENCH.md`. The records' `production_gaps` lists are
empty on the rerun, and the field is kept so a future finding is still reported.


---

## Planned file and module map

| Wave | Path | Change | Owns |
|---|---|---|---|
| 1 | `packages/plugin/_guard/virtual_paths.py` | new | path math, containment, read/write mapping |
| 1 | `packages/plugin/_hooks/pre_tool.py` | modify | rewrite decision, MCP gate ordering |
| 1 | `packages/plugin/_runner/work_packet.py` | modify | prompt path sanitization, oracle commands |
| 1 | `packages/plugin/_guard/root_latch.py` | modify | causal attribution, implicit human claims |
| 1 | `packages/plugin/_hooks/post_tool.py` | modify | external-change fingerprinting |
| 1 | `packages/plugin/_runner/worktrees_handback.py` | modify | non-destructive merge around human paths |
| 1 | `packages/plugin/_bus/claims.py` | modify | waiters table, event-driven handoff |
| 1 | `packages/plugin/_tools/tasks.py` | modify | `claim(wait_on_conflict=True)` |
| 1 | `packages/plugin/_runner/wake_steer.py` | modify | wake-on-release |
| 1 | `packages/plugin/_oracles/{preflight,builtins}.py` | new | toolchain probe, fallback validators |
| 1 | `packages/plugin/_tools/submit.py` | modify | in-submit evidence execution |
| 2 | `packages/plugin/_bus/lineage.py` | modify | `LINEAGE_SCHEMA_VERSION = 2`, catalog, locks |
| 2 | `packages/plugin/_bus/archive.py` | new | owner-scoped history reads, fork payloads |
| 2 | `packages/plugin/_bus/scopes.py` | modify | close capsule, member snapshots |
| 2 | `packages/plugin/_watchdog/retention.py` | modify | two-tier retention, tombstone sync |
| 2 | `packages/plugin/_runner/shadow_git.py` | new | shadow repo lifecycle for non-git roots |
| 2 | `packages/plugin/_runner/hermes_bridge.py` | modify | host canary, capability fallback |
| 2 | `packages/plugin/_policies/capability.py` | modify | unknown-tool default-deny |
| 2 | `packages/plugin/_runner/child_turn.py` | modify | provider freeze classification |
| 2 | `packages/plugin/_watchdog/service.py` | modify | sleep grace, boot reconciliation prompt |
| 2 | `packages/plugin/dashboard/routes_read.py` | modify | `/swarms`, telemetry fallback |
| 2 | `packages/plugin/dashboard/plugin_api.py` | modify | `GET /swarms`, `POST /fork`, `/repair` |
| 3 | `packages/plugin/_bus/profiles.py` | modify | `auto` sizing, promotion/retrenchment |
| 3 | `packages/plugin/_tools/scope.py` | modify | `launch`, `undo`, `harvest_partial`, `history` |
| 3 | `packages/plugin/_bus/steps_dag.py` | modify | reshape-before-attempt-2 |
| 3 | `packages/plugin/_runner/outer_loop.py` | modify | arbitration turn, conflict chain |
| 3 | `packages/plugin/_tools/scope_lifecycle.py` | new | receipts, undo, partial harvest |
| 3 | `packages/plugin/commands.py` | modify | `/swarm undo`, `/swarm export`, `/swarm history`, `/swarm-goal` |
| 3 | `packages/plugin/playbooks.py` | modify | verified toolchain fact promotion |
| 3–4 | `packages/plugin/tests/swarmbench/` | new | ten scenarios + metric assertions |

Cross-cutting, one commit each: `store_schema.py` (`SCHEMA_VERSION 8 → 9`, additive columns),
`packages/desktop/src/*` plus `plugin.js` rebuild (Past Swarms drawer, undo, density), and
`docs/BOARD-API.md` (additive `swarm_catalog`, `capacity`, `receipt` keys). Nine tools, one manifest,
`version:` bumped in lockstep with `__init__.py`, `bus.py`, `skills/*/SKILL.md` and
`packages/desktop/.hermes-package.json`.

---

## Dependencies

Ordering is a hard constraint, not advice.

1. **`v25.0.0` tag exists and the audit gate is green.** Nothing starts before.
2. **Wave 1 depends on** the existing clamp/`allowed_paths` resolver, `EVENT_HUB` plus
   `PRAGMA data_version` streaming, the worktree manager, and the submit evidence contract. It
   introduces no schema change.
3. **Wave 2 depends on Wave 1** because close capsules archive the evidence artifacts Wave 1 creates,
   and because implicit human claims must exist before history/receipts describe a landing accurately.
   It requires the `8 → 9` migration and the lineage `1 → 2` migration, both additive.
4. **Wave 3 depends on Wave 2** because undo validates `git_landed_sha` against the catalog and because
   receipts embed archived telemetry.
5. **SwarmBench grows with each wave**: scenarios 1–3 and 9 land with Wave 1, 4–7 with Wave 2, 8 and 10
   with Wave 3. No wave merges with its scenarios missing.
6. **Host contract**: the plugin feature-detects host capabilities and never imports host internals. If
   a host capability is absent, the fallback path is the supported path, and the fallback is tested.

---

## Stop conditions

Halt the wave, open an issue, and do not merge when any of these is true.

- **Gate regression:** the v25 audit gate, the full unit suite, the desktop surface/browser checks, or
  `scripts/check_tool_namespaces.py` is red.
- **Tenth tool:** any change that adds a public tool, or that requires a worker to call a route only a
  tool can reach.
- **Migration risk:** an in-place upgrade drops a row, rewrites history, or cannot be applied twice
  idempotently; or a `v8` database fails to open.
- **Artificial split:** a module is carved up to hit a line count, or a split changes public symbols
  without shims. Module length is not a stop condition — the `1,100`-line ceiling was retracted in v27
  ([`docs/ROADMAP.md`](../ROADMAP.md)).
- **Clamp widening:** any path rewrite that admits a path outside `allowed_paths`, or any escape
  detection that fires on a human edit.
- **False human interrupts:** metric 2 moves above `0%` in any SwarmBench run.
- **Unverified close:** any code path that can produce `verified: true` without an independent
  read-only verdict, or that self-approves.
- **Secret persistence:** a credential pattern reaches the bus, an artifact, a log or a capsule.
- **Metric regression:** a wave improves a feature while any of the four targets gets worse.

---

## Acceptance evidence

Each wave ships a receipt. A claim without a command and its output is not evidence.

| Wave | Evidence required |
|---|---|
| 1 | `pytest packages/plugin/tests -q` green; SwarmBench 1–3 and 9 green with metric rows; a transcript showing zero worktree-path retries and one-turn verified submit; a run where a human edits `README.md` mid-flight with zero latch trips |
| 2 | `LINEAGE_SCHEMA_VERSION` 2 and `SCHEMA_VERSION` 9 migrate a `v8` fixture twice with identical results; SwarmBench 4–7 green; `GET /swarms` returns a pruned swarm's verdict and cost; a deleted host session leaves no blob behind |
| 3 | SwarmBench 8 and 10 green; `P3` cold start under 10 s from the bench log; undo restores `git_base_sha` with `integrate` preserved; an exported capsule opens standalone with no external requests |
| All | `node packages/desktop/build.mjs`, `node packages/desktop/tests/surface.test.mjs`, `node packages/desktop/tests/browser_verify.mjs`; `python scripts/install.py --verify`; `hermes plugins doctor hermes-swarm --ci` in an isolated profile |

Live proof follows the workspace rule: an isolated Hermes profile or throwaway container with its own
home, no host mutation, no leftover credentials, torn down afterwards. Green unit tests are not a live
proof, and a live proof is not a reason to leave an environment running.

## Out of scope

- Any host core edit, any dependency on a bridge package, any forked tool registry.
- Model memory, KV-cache or decode-slot management — the inference engine owns residency; the plugin
  sizes logical roles only ([`docs/architecture/07-capacity-and-residency.md`](../architecture/07-capacity-and-residency.md)).
- Distributed or multi-host swarms, hosted sync, and remote execution.
- Changing Board API to `"v": 4`; the cockpit contract stays additive at `v3` through v26.0.

## Change log

| Date | Change |
|---|---|
| 2026-12-12 | Plan filed from the engineering handoff draft. Status set to **Planned, gated** on `v25.0.0`; waves, module map, targets, stop conditions and acceptance evidence written down. No code, test or config touched. |
| 2026-12-12 | Status moved to **Wave 1 implemented, not released**: Wave 1 landed on `v25.1-invisible-plumbing` at `a7df413`, CI run `48985019000` green on all five jobs (Windows 1149/19, macOS 1144/24, Linux 1143/25; local 1151/17). No tag, no release, no marketplace listing. Waves 2–4 remain planned and unstarted. |
| 2026-12-12 | Status moved to **Waves 1 and 2 implemented, not released**: Wave 2 landed as `9e26719` on `v25.1-invisible-plumbing` (no separate `v25.2-dual-store` branch), CI run `49000572842` green on all five jobs (Windows 1221/19, macOS 1216/24, Linux 1215/25; local 1223/17). No `v25.2` tag, no release, no marketplace listing — `v25.0.0` is still the only tag. Wave 3 (`v26.0`) is next; Waves 3–4 remain planned and unstarted. |
| 2026-12-13 | Status moved to **Waves 1–4 shipped in `v26.0.0`**: the annotated tag `v26.0.0` is cut on the release commit of `v25.1-invisible-plumbing`; that tagged tree is CI-green on all five jobs, SwarmBench is `15/15` and no production gap is open. Waves 1 (`v25.1`) and 2 (`v25.2`) were rolled into `26.0.0` and carry no separate tag. No GitHub Release and no marketplace listing — the tag is the artifact. |
