# v27 discovery question bank

**Status: planned, not started.** Read-only discovery begins only after `v25.0.0` and `v26.0` are
closed and tagged. This bank changes no runtime code.

## Agent prompt

```text
Run a read-only deep-dive discovery audit of `hermes-swarm` against
`docs/v27-discovery/QUESTION-BANK.md` (12 domains, 120 questions: TOOL, TOPO, PROJ, CTX, MOD,
SILENT, FRIC, LIFE2, UX, VER, OBS, SIMP).

Rules:
1. READ-ONLY AUDIT: Do not edit runtime code. Spawn parallel read-only researchers/auditors (one
   per domain or pair of domains) and a synthesizer.
2. NO GUESSING OR OPINIONS: Every answer MUST cite exact `file:line` references AND where
   applicable run a small read-only Python probe/measurement (e.g., counting tokens, timing
   imports/scans, checking schema readers vs writers, testing path edge cases).
3. CLASSIFY EVERY QUESTION as one of:
   - `SOLID` (fully wired, low friction, proven)
   - `FRICTION` (works, but wastes turns/tokens/latency or leaks jargon to LLM/user)
   - `HALF_WIRED` (schema/config/code exists, but missing reader, writer, or UI hook)
   - `SILENT_BUG` (swallowed exception, wrong assumption, race, or logic flaw)
   - `MISSING` (capability gap blocking universal topology/project/tool/user support)
4. DELIVERABLES: Write three detailed Markdown consultation reports under
   `docs/v27-discovery/` ready to hand to an external Principal Architect:
   - `01-universal-harness-topologies-and-tools.md` (Domains TOOL, TOPO, PROJ, MOD)
   - `02-context-prompts-verification-and-friction.md` (Domains CTX, FRIC, VER, UX)
   - `03-silent-bugs-lifecycle-observability-and-simplification.md` (Domains SILENT, LIFE2, OBS, SIMP)
   - `summary-scorecard.json` (all 120 IDs with classification, severity P0-P3, `file:line`,
     one-sentence finding, and measured metric).
```

## Domain 1 — Tool & harness universality (`TOOL-01..10`)

**Goal:** works seamlessly with every native Hermes tool, MCP server, skill, browser, vision input,
and future tool.

- **`TOOL-01` (Tool Inheritance):** In `_runner/hermes_bridge.py`, when
  `_build_child_preserving_parent_tools` builds a child session, which parent tools, **MCP server
  tools**, and **custom skills** are inherited vs. silently dropped?
- **`TOOL-02` (Unknown/MCP Tool Gating):** When a `Vision-Only Primary` or read-only `@verifier`
  calls an unknown third-party or `mcp__*` tool, does `_hooks/pre_tool.py` allow external mutations
  by default, over-block read-only MCP lookups, or fail to classify it?
- **`TOOL-03` (Non-Standard Write Tools):** If the host or an MCP server provides a file-mutating
  tool not named in `_write_targets` (e.g., notebook edit, AST refactor tool, MCP filesystem write),
  do claims, worktree clamps, and evidence invalidation miss it completely?
- **`TOOL-04` (Evidence Beyond `terminal`):** In `_hooks/post_tool.py`, can `evidence` be recorded
  by structured non-shell verification tools (`browser_exec`, `execute_code`, MCP test/query tools),
  or does `gate_eval` force every role to shell out via `terminal`?
- **`TOOL-05` (Multimodal / Vision Flow):** Can a worker capture/generate an image or PDF and pass
  it directly into a `@verifier` or `@designer`'s **multimodal vision context** (not just text path
  references), or is vision lost across `hive_post` / `hive_artifact`?
- **`TOOL-06` (Long-Running Background Daemons):** How can a coder start a local dev server
  (`npm run dev`, `uvicorn`) in Turn 1, test against `localhost:<port>` in Turn 2, let `@verifier`
  hit that server, and guarantee clean teardown on step end without port collisions across parallel
  worktrees?
- **`TOOL-07` (Subagent Delegation Collisions):** What happens if another Hermes plugin or skill
  uses `DelegationProvider` or `cron` / background jobs in the same session while `hermes-swarm` is
  installed (both cold and armed)?
- **`TOOL-08` (Skill Compatibility):** Can a worker load and follow a user's domain-specific Hermes
  `SKILL.md` (e.g., internal company deployment or style skill) inside its turn without triggering
  Gate 7 skill-tamper false positives?
- **`TOOL-09` (Streaming & Cancellation Fidelity):** When a child tool call hangs inside a
  synchronous Python/C extension or HTTP request (not a child subprocess), does
  `cancel_active_runner` actually interrupt it or leak a zombie thread in the 512-worker pool?
- **`TOOL-10` (Host-Agnostic Seam):** How tightly coupled is `packages/plugin/` to Hermes internals?
  List every import/assumption touching Hermes core and measure how small an adapter layer would
  make the engine portable across any agent harness.

## Domain 2 — Topology universality & loop physics (`TOPO-01..10`)

**Goal:** any multi-agent graph — solo loop, pair, map-reduce, race, debate, cyclic optimizer,
fractal pods — runs without deadlocks or boilerplate.

- **`TOPO-01` (Cyclic Evaluator-Optimizer Loop):** Trace `edges_json` (`evaluate_step_edges` in
  `_bus/steps_dag.py`): if you wire `Coder ⇄ Verifier` for up to `max_loops=4` until a benchmark
  score passes, does each iteration actually receive the prior diff + verifier critique cleanly, or
  stall/duplicate steps?
- **`TOPO-02` (Best-of-N Competitive `race_group`):** Trace `race_group` + `adopt_winner`
  end-to-end with 3 parallel coders: do all 3 automatically get isolated worktrees, how does a
  blinded judge compare all 3 branches fairly, and are losing worktrees/branches cleaned up after
  `adopt_winner`?
- **`TOPO-03` (Map-Reduce Fan-Out at 30+ Shards):** If a coordinator fans out 30 parallel
  file-migration steps and 1 downstream `synthesizer`/`refinery` depends on `{"all": [1..30]}`, what
  exact prompt size and inbox flood hits the downstream step when all 30 complete?
- **`TOPO-04` (Reactive Fact Subscriptions):** Inspect `steps.subscribe_facts_json`: when a
  researcher writes a new fact via `hive_memory`, does `subscribe_facts_json` actually trigger/wake
  subscribed workers, or is it half-wired/dead schema?
- **`TOPO-05` (Multi-Reviewer Quorum & Debate):** Trace `hive_review` and `reviews` table quorum
  logic: when `@security` votes `FAIL` and `@verifier` votes `PASS`, how is conflict resolved, and
  does `scope_close` strictly enforce unresolved review quorums?
- **`TOPO-06` (Fractal Tier-C Child Scopes):** When a `@lead` opens a child scope
  (`parent_scope_id`), runs 3 coders in worktrees, and closes the child scope, **when and where do
  the child scope's commits merge** — into a child integrate branch, parent integrate branch, or
  `project_root`? Trace multi-level git handback for bugs.
- **`TOPO-07` (Dynamic Mid-Flight Graph Surgery):** If a worker discovers mid-task that its step
  needs a prerequisite DB migration, can `@coordinator` pause the active step, insert a prerequisite
  step via `step_reparent`, and resume the parked worker without losing its in-progress worktree
  edits?
- **`TOPO-08` (Zero-Overhead Solo Loop — `P3` vs Single Agent):** Compare token count, wall-clock
  overhead, and tool-call ceremony of a `P3` swarm on a 20-line bugfix against plain single-agent
  Hermes. How many calls are pure orchestration tax?
- **`TOPO-09` (Peer-to-Peer Direct Collaboration):** If `@frontend` and `@backend` need to negotiate
  an API JSON contract directly via `hive_post` mentions (`@backend`), does `wake_teammate` route
  peer DMs without bottlenecking on `@coordinator` or hitting `max_pair_bounces` prematurely?
- **`TOPO-10` (Custom User Topologies):** Can a user or skill define a reusable workflow template
  (e.g., `TDD: Write Failing Test → Implement → Refactor → Security Audit`) declaratively without
  writing Python code in `packages/plugin/`?

## Domain 3 — Project & domain agnosticism (`PROJ-01..10`)

**Goal:** works on greenfield empty folders, 100k-file monorepos, non-code research/writing folders,
data science, and weird OS paths.

- **`PROJ-01` (No-Git Plain Directory):** Trace every crash, degraded gate, or disabled feature
  when `/swarm` is launched inside a normal folder with **no `.git` directory** (e.g.,
  `~/Desktop/market-research`).
- **`PROJ-02` (Empty Brand-New Repo — Unborn `HEAD`):** Trace what `worktrees_git.py`,
  `git_base_sha`, and `_watch_project_root` do in a freshly `git init`ed repo that has **zero
  commits (`HEAD` unborn)**. Classic git crash vector.
- **`PROJ-03` (100,000-File Monorepo Scaling):** Benchmark `compile_work_packet`'s workspace file
  indexer and `_watch_project_root`'s directory digest probe on a synthetic 50,000-file tree. What
  is the latency in milliseconds and RAM/token cost?
- **`PROJ-04` (Unicode, Spaces & RTL Paths):** Test paths containing spaces, parentheses, symlinks,
  and non-ASCII/Arabic characters (e.g., `.../مشروع جديد/src (v2)/file.py`) through
  `shell_lex.py`, `claims.py`, `worktrees_git.py`, and CAS attachments.
- **`PROJ-05` (Pure Knowledge / Non-Code Tasks):** Trace a pure research/writing/spreadsheet swarm
  (`researcher → analyst → writer → editor`): which software-centric prompts, git checks, or
  `evidence_cmd` requirements feel alien or broken for non-code users?
- **`PROJ-06` (`DomainPack` Reality Check):** Audit all 11 built-in `DomainPack`s in
  `domain_packs.py`: what do they *actually* change at runtime vs. cosmetic UI labels? Are any of
  their `oracles` or workstream rules dead or ignored by `_runner/` and `_tools/`?
- **`PROJ-07` (Dirty Working Tree at Launch):** Trace what happens when a user runs `/swarm` in a
  repo that *already* has 12 uncommitted modified files and 5 staged files before `/swarm` starts
  (`worktree` base point vs `integrate_scope_worktrees` close).
- **`PROJ-08` (Binary Assets, Large Files & `.ipynb` Notebooks):** What happens when a
  designer/data-scientist lane edits `.ipynb` JSON notebooks, PNGs, SQLite files, or generates a
  100 MB dataset inside a worktree at `hive_submit` / auto-commit time?
- **`PROJ-09` (Submodules, Nested Git Repos & Workspaces):** If a directory contains multiple nested
  git repositories (e.g., `frontend/.git` and `backend/.git` under a non-git parent folder), how do
  `worktrees`, `claims`, and `_watch_project_root` behave?
- **`PROJ-10` (Environment Hydration Across Ecosystems):** `worktrees_git.py` hydrates
  `node_modules` and `.venv`. What happens for Rust (`target/`), Go, Java/Gradle, PHP (`vendor/`),
  Ruby, or `.env.local` config files needed for tests to pass inside a fresh worktree?

## Domain 4 — Context engineering, prompt quality & KV-cache economics (`CTX-01..10`)

**Goal:** zero wasted prompt tokens, true KV-cache hits, zero amnesia after context compaction,
crystal-clear role instructions.

- **`CTX-01` (True Cold-Session Token Footprint):** Measure the exact number of system-prompt chars
  and tool-schema tokens injected into a **100% cold non-swarm chat** today (accounting for
  `defer="never"` in `__init__.py:210-211`).
- **`CTX-02` (KV-Cache Prefix Stability on Turn 2+):** Inspect the exact message array sent on
  Turn 1 vs. Turn 2 vs. Turn 3 of a woken teammate (`wake_steer.py` / `child_turn.py`). Does
  anything mutate earlier messages or the system prefix (timestamps, dynamic hints, board counters)
  and silently destroy KV-cache hit rates?
- **`CTX-03` (Post-Compaction Amnesia):** When a long-running worker or coordinator triggers Hermes
  context compaction (`session_id → tip_session_id`), inspect what survives: does the compacted
  agent lose its `scope_id`, `step_id`, `worktree_path`, `allowed_paths`, or `vision_anchor`?
- **`CTX-04` (Prompt Contradictions & Instruction Overload):** Dump the full rendered
  `compile_work_packet` + system prompt section + role hint + `SKILL.md` seen by `@primary`,
  `@coordinator`, `@coder`, and `@verifier`. Measure total tokens and identify every contradictory,
  duplicated, or overly verbose rule.
- **`CTX-05` (Board Noise & Inbox Pollution):** In a 10-member swarm with 80 board posts, what exact
  slice of messages gets injected into a woken worker's turn, and can noisy `info` posts drown out
  a critical `steer` or `contract`?
- **`CTX-06` (`hive_memory` FTS5 Signal-to-Noise):** Audit `compile_work_packet`'s automatic memory
  fact injection: how are "relevant facts" ranked from `facts_fts`, what happens if an injection
  query has special FTS5 syntax characters (`-`, `:`, `"`, `*` — classic SQLite FTS5
  `OperationalError` crash), and can stale facts mislead later waves?
- **`CTX-07` (`playbooks.db` Reflexion Loop):** Trace `playbooks.py` end-to-end: how does a rule
  actually get created, move from `quarantined → active → demoted`, and get injected? Has
  `playbooks.db` ever fired in a real run, or is the promotion trigger unreachable?
- **`CTX-08` (Blinded Judge Leakage Audit):** Audit `compile_work_packet` for `blinded_review=True`
  roles (`breaker`, `critic`, `security`): can a blinded judge still read the author's rationale via
  `hive_inbox`, `messages`, git commit body, or `artifacts` table? Huge anti-sycophancy check.
- **`CTX-09` (Artifact & Diff Handoff Efficiency):** When `@coder` finishes a 400-line change, how
  does `@verifier` inspect it — by re-reading entire files from scratch, or is a clean unified git
  diff + touched-line map handed directly to `@verifier`?
- **`CTX-10` (Schema Token Diet):** Measure each of the 9 `hive_*` JSON schemas in `schemas.py`
  (`3,570` tokens total). Which polymorphic parameters can be simplified so models make fewer
  schema errors while cutting schema tokens by 30–40%?

## Domain 5 — Model diversity & multi-provider resilience (`MOD-01..10`)

**Goal:** works reliably across Claude, GPT, Gemini, DeepSeek, and small 14B–32B local models.

- **`MOD-01` (Heterogeneous Role-to-Model Routing):** Trace how a user or profile assigns different
  models per role (e.g., frontier model for `@coordinator`/`@verifier`, fast/local model for
  `@coder`). Does `roster` / `PersistentRunner` actually switch models/endpoints per child cleanly?
- **`MOD-02` (Weak/Local Model Tool-Call Failure Modes):** Audit `tools.py` / `_tools/common.py`
  argument normalization: where do smaller models fail (stringified JSON arrays, positional
  confusion, missing `action` enum, role-as-tool calls), and where do strict checks reject
  recoverable inputs?
- **`MOD-03` (32k Context Local Model Survival):** Simulate a 16k/32k context limit: where does
  `compile_work_packet` + `ALL_SCHEMAS` + file index overflow small context windows before Turn 1
  even finishes?
- **`MOD-04` (Reasoning-Token Accounting & Timeouts):** For deep-thinking models that emit 60–180
  seconds of `reasoning_content` before any tool call or visible text delta, does `_watchdog` or
  `thinking_since_ts` ever misclassify deep reasoning as a `120s` stall?
- **`MOD-05` (Provider Error Taxonomy):** Audit `_runner/child_turn.py:634-691`: exactly which
  HTTP/SDK errors (`401`, `402`, `429`, `503`, `ContextWindowExceeded`, `ConnectionError`) burn
  `step.attempt` vs. back off vs. fall back vs. pause cleanly?
- **`MOD-06` (Zero-Price / Custom Endpoint Cost Caps):** When using local models or custom proxies
  where `cost_usd == 0.0`, does `max_cost_usd_default` leave the swarm with **zero** runaway
  token/turn ceiling?
- **`MOD-07` (Same-Model-Family Blindness):** `verdict_record` logs when author and judge share a
  model family. Is there any built-in option to auto-route `@verifier` to an alternate configured
  model family when multiple providers exist in Hermes?
- **`MOD-08` (Parallel Rate-Limit Thundering Herd):** Trace AIMD in `_runner/`: when 8 parallel
  lanes hit `429 Too Many Requests` simultaneously, do all 8 hammer retries on synchronized timers
  or coordinate via a shared provider-key backoff bucket?
- **`MOD-09` (Mid-Session Model Switch):** If the user runs `/model <new-model>` in Hermes
  mid-swarm and wakes a parked teammate, which model runs, and does KV-cache/message formatting
  survive cross-provider history (e.g., Anthropic thinking blocks replayed to OpenAI)?
- **`MOD-10` (Structured Verdict Parsing Reliability):** How often does `hive_submit` on a verifier
  reject valid human-readable verdicts because of strict `contract_incomplete` JSON field names?

## Domain 6 — Silent logic bugs, dead schema & half-wired features (`SILENT-01..10`)

**Goal:** uncover every swallowed exception, phantom table, unwired config key, and false-green
feature.

- **`SILENT-01` (Swallowed Exception Census):** Scan all 127 runtime `.py` files for
  `except Exception` / bare `except:` blocks that `pass`, `return None`, or `return {}` without
  logging or incrementing an error counter. List the top 15 most dangerous silent swallows.
- **`SILENT-02` (22-Table Reader/Writer Matrix):** For every table and column in `store_schema.py`
  (+ `audit_anchor.py` and `playbooks.py`), map **who writes it** and **who reads it**. Flag every
  write-only ("black hole") or read-only ("always empty") table/column.
- **`SILENT-03` (27 Config Keys End-to-End Audit):** For all 27 keys in `plugin.yaml`
  `config_schema`, trace `plugin.yaml → _hooks/config.py → runtime consumer → Desktop Settings UI`.
  Which config keys are ignored, shadowed, or disconnected from the UI?
- **`SILENT-04` (`Campaigns`, `Epochs` & `Backlog` E2E Truth):** Trace `campaigns`, `epochs`, and
  `backlog_items` from creation to multi-epoch advancement and `morning_digest`: is the multi-epoch
  outer loop 100% autonomous today, or does it stop after Epoch 1 unless nudged manually?
- **`SILENT-05` (`paused_pods_json` Enforcement):** When a user clicks `pause_pod` in Cockpit
  (`POST /say`), `scopes.paused_pods_json` updates. Does `_runner/` and `_watchdog/` actually
  **stop spawning and waking members in that pod**, or is `paused_pods_json` cosmetic?
- **`SILENT-06` (`replay_state_at_seq` & `fork_scope_from_seq` Truth):** Test `/replay` and
  `POST /fork` on a real completed scope with worktree commits and artifacts: does
  `fork_scope_from_seq` actually check out `git_base_sha`/historical git state and produce a
  working runnable scope, or only copy DB rows while leaving git at `HEAD`? Massive check.
- **`SILENT-07` (`EVENT_HUB` Dropped Events):** Every WS/SSE subscriber uses a bounded queue
  (`maxsize=256`). Under bursty token streaming + 20 workers, can `board.post` or `scope.closed`
  events get dropped from full queues without triggering immediate catch-up?
- **`SILENT-08` (Alias & Session ID Drift):** Trace all places where `session_id`, `child_session`,
  `subagent_id`, and `tip_session_id` are compared: are there still joins/checks that forget
  `tip_session_id` after compaction?
- **`SILENT-09` (SQLite Connection & FD Leaks):** Measure open file descriptors (`swarm.db`,
  `-wal`, `-shm`, `state.db`, `session_lineage.db`, `audit.log`) after opening/closing 30 scopes and
  100 `/state` + `/events` requests. Does `_POOL` bound total FDs strictly?
- **`SILENT-10` (Thread-Safety of Module Globals):** Audit `_hooks/state.py` and `_runner/state.py`
  in-memory dicts/sets accessed concurrently by 16+ worker threads, FastAPI async handlers, and the
  watchdog thread without locks (or under inconsistent lock ordering).

## Domain 7 — Friction, latency & failure-loop forensics (`FRIC-01..10`)

**Goal:** shave every wasted second and eliminate every multi-turn retry loop.

- **`FRIC-01` (Cold-Start Latency Breakdown):** Profile wall-clock milliseconds of `register(ctx)`,
  first `_on_pre_llm_call`, `hive_scope(open)`, `worktree` creation + junction hydration, and
  `hive_spawn` before Turn-1 first token. Where are the >100 ms stalls?
- **`FRIC-02` (Refusal Message Actionability Audit):** Extract every `[swarm]` hook block string and
  `_fail()` tool error across the codebase. Grade each: does it include the **exact valid
  command/argument** to run next, or force the LLM to guess?
- **`FRIC-03` (Loop-Entropy False Positives):** Trace the `loop-entropy breaker` (`>=3` in
  `pre_tool.py:2379-2408`): if a coder legitimately runs `pytest` 4 times in a row while fixing 4
  different test failures via `patch`, can the entropy breaker falsely block it?
- **`FRIC-04` (`_on_pre_verify` vs `hive_submit` Double-Bounce):** Trace the interaction between
  `_on_pre_verify` (`post_tool.py:801`, which injects `"continue"` at turn end if evidence is
  missing) and `hive_submit(done)` (`submit.py:981`). Can an agent get nagged twice for the same
  missing check?
- **`FRIC-05` (Opt-In Classifier False Negatives & False Positives):** Test `_hooks/opt_in.py`
  against 30 realistic user phrasings (*"have a team review this PR"*, *"spin up parallel agents"*,
  *"explain Redis cluster swarm"*, *"use subagents to benchmark"*). Where does opt-in block a wanted
  swarm or arm an unwanted one?
- **`FRIC-06` (`Vision-Only Primary` Over-Locking):** While a swarm is running in the background, if
  the user asks Primary a quick harmless side question in chat (*"run `git log -3`"* or *"calculate
  this in python"*), which read-only actions get unnecessarily blocked by `_guard/primary_gates.py`?
- **`FRIC-07` (Coordinator Bottleneck Serialization):** When 5 workers finish within 2 seconds of
  each other and post to `@coordinator`, does `@coordinator` handle all 5 in one batched wake turn,
  or get woken 5 sequential times burning 5× coordinator overhead?
- **`FRIC-08` (Worktree Provisioning Latency):** Measure how long `git worktree add` +
  `node_modules`/`.venv` hydration + secret filtering takes on a real repo on Windows vs. Linux. Can
  worktrees be pooled or lazily created on first write?
- **`FRIC-09` (Stuck `spawning` or `waiting` Dead-Ends):** Trace every state transition into
  `waiting`: is there *any* path where a member enters `waiting` with `pending_wake=0` and an open
  `active` step so neither the runner nor the watchdog ever wakes it again?
- **`FRIC-10` (Close Ceremony Overhead):** Count the minimum total LLM turns and tool calls required
  to open, build, verify, and close a trivial 1-file task today vs. the theoretical minimum (3
  turns: build → verify → close).

## Domain 8 — Cross-session, multi-day & lifecycle continuity (`LIFE2-01..10`)

**Goal:** bulletproof behavior across days, tabs, suspends, crashes, and host deletions.

- **`LIFE2-01` (Cross-Session Blindness):** Confirm every barrier in `lineage.py`, `db_queries.py`,
  and `room_auth.py` that prevents Primary or Desktop in Session B from listing, inspecting, or
  continuing a closed/open swarm from Session A.
- **`LIFE2-02` (Dual-Tab Same-Repo Race):** Simulate two independent Hermes sessions opening swarms
  on the exact same `project_root` simultaneously: trace what breaks in `worktrees` branch naming
  (`swarm/<scope>/...`), `claims`, `_watch_project_root`, and git `index.lock`.
- **`LIFE2-03` (`suspend → user edits → resume` Transition):** Trace `/swarm suspend` → user edits 5
  files and makes a `git commit` in normal chat → `/swarm resume`: what breaks in `git_base_sha`,
  worktree rebasing, active claims, and `_watch_project_root`?
- **`LIFE2-04` (`state.db` Prune Resilience):** Simulate deleting subagent rows from Hermes
  `state.db` for a closed swarm: what exact fields break or turn `0` / empty in `/state`,
  `/telemetry`, `/transcript`, `/flamegraph`, and `/brief`?
- **`LIFE2-05` (Parent Session Deleted vs. Retained):** Verify `retention_pass`
  (`_bus/blobs.py:334`): does it delete 15-day-old `swarm.db` partitions whose parent chat is still
  alive in `state.db`, AND fail to delete 1-day-old `swarm.db` partitions whose parent chat was
  deleted by the user?
- **`LIFE2-06` (Laptop Sleep / Clock Jump in Watchdog):** Trace `_watchdog/sweep.py` and
  `nudges.py` when OS sleep pauses execution for 4 hours (`time.time()` jumps `+14,400s` in one
  tick): which timers use `time.time()` vs. `time.monotonic()`, and do active lanes get falsely
  failed?
- **`LIFE2-07` (Missing/Moved `project_root` Mid-Lifecycle):** Simulate renaming `project_root` on
  disk while a scope is `open`: what errors repeat every 10s in `_watchdog`, and can the scope still
  be closed or cancelled cleanly?
- **`LIFE2-08` (Reopen After `git` Diverged):** Close a scope cleanly → user makes 10 new commits on
  `main` over 3 days → user calls `hive_scope(action='reopen')`: do warm teammates' old
  worktrees/base SHAs reconcile onto the new `HEAD` or conflict catastrophically?
- **`LIFE2-09` (Orphaned Git Branches & Worktrees on Disk):** After 50 completed/cancelled swarms
  on one repo, how many `refs/heads/swarm/*` git branches and `<swarm-bus>/wt/*` folders remain on
  disk? Is git branch GC complete?
- **`LIFE2-10` (Backup, Export & Machine Migration):** If a user copies `$HERMES_HOME` to a new
  laptop (where username / home path changed from `/Users/alice` to `/Users/bob`), do absolute
  paths stored inside `session_lineage.db` or `swarm.db` (`worktree_path`, `db_path`, `uri`) break?
  Classic machine-migration bug.

## Domain 9 — Verification depth & anti-gaming (`VER-01..10`)

**Goal:** verification proves the deliverable genuinely works — never rubber-stamps the wrong
directory or a trivial check.

- **`VER-01` (CRITICAL — Which Directory Does `@verifier` Actually Test?):** Trace a
  worktree-isolated `@coder` submitting Step 1 (`requires_verdict=True`) **before** `scope_close`:
  where do Coder 1's edits live at that exact moment (`worktree_path`? `swarm/<scope>/integrate`?
  NOT `project_root`!), and **what directory is `@verifier`'s `cwd` and `read_file` pointed at when
  judging Step 1?**
- **`VER-02` (Multi-Coder Integration Testing Gap):** If Coder A passes unit tests in Worktree A
  and Coder B passes unit tests in Worktree B, **who runs the test suite on the *combined*
  `swarm/<scope>/integrate` tree before `integrate_scope_worktrees` mutates `project_root`?**
- **`VER-03` (Trivial Command Gaming):** When `evidence_cmd` is empty on a step, what exact terminal
  commands currently count as "non-trivial" in `post_tool.py:693-708`? Could `echo ok`, `pwd`, or
  `python --version` satisfy `gate_eval`?
- **`VER-04` (Evidence Invalidation Completeness):** List every file extension/path currently
  exempted from invalidating prior evidence in `post_tool.py:656-691` ("non-doc, non-scratch"). Could
  editing `.json`, `.yaml`, `.html`, `.sql`, or `.toml` config break the app *without* invalidating
  prior green `pytest` evidence? Huge catch.
- **`VER-05` (Visual / UI Verification Ergonomics):** When building web/UI artifacts, what built-in
  helper or workflow exists for `@verifier` to render, screenshot, check console errors, and attach
  before/after images for `LightboxVisualCompare` without writing 80 lines of fragile custom CDP
  scripts each time?
- **`VER-06` (Regression vs. New Feature Testing):** Does `compile_work_packet` give `@verifier`
  `git_base_sha` so it can easily `git diff <base>..<head>` and verify no existing tests were
  deleted or weakened (`@pytest.mark.skip`) by `@coder`?
- **`VER-07` (`qa_gate_mode` Modes):** Compare `strict` vs `advisory` vs profile verification modes
  (`single`, `per_step_lead_review`, `dual_high_risk`, `cross_review` in `_bus/profiles.py`): are
  those 7 profile verification modes **actually enforced in `_bus/verification.py`**, or are they
  currently descriptive metadata only?
- **`VER-08` (Partial Failure Feedback Loop):** When `@verifier` submits `FAIL` with 3 failed checks
  and a falsifier, trace the exact prompt `@coder` receives on retry: does `@coder` get the
  structured `failed_checks` + `falsifier` prominently, or buried in board prose?
- **`VER-09` (`needs_info` Verdict Path):** Trace `hive_submit(verdict='needs_info')` by a verifier:
  what state does the step transition to, who gets woken, and can `needs_info` deadlock a step in
  `waiting`?
- **`VER-10` (Knowledge-Work Verification):** How are non-code deliverables (research claims,
  citations, math/data accuracy) verified today when there is no shell test suite?

## Domain 10 — Human UX, jargon & steering ergonomics (`UX-01..10`)

**Goal:** zero learning curve for first-time users; effortless surgical control for power users.

- **`UX-01` (Jargon Leakage Audit):** Audit every user-facing string in `commands.py`, status pills,
  error toasts, and Cockpit headers for internal jargon (`scope`, `tier B`, `cas`, `lease_gen`,
  `refinery`, `oracle`, `epoch`, `stand-in`, `watermark`). List plain-English replacements.
- **`UX-02` (First 60 Seconds Experience):** Trace every visible message/UI change a brand-new user
  sees in CLI and Desktop from typing `/swarm build X` through completion. Is there any dead air
  `>5s` with zero visual progress feedback?
- **`UX-03` (Mid-Flight Course Correction):** Trace `/swarm-goal <new goal>` in `commands.py` right
  now: what does it actually mutate in SQLite, does it wake or steer running lanes, and what happens
  to already-completed conflicting steps?
- **`UX-04` (Reversibility / Undo Today):** If a swarm closes and merges changes into `project_root`
  that the user dislikes, what exact steps must the user take manually today to undo it vs. what
  data already exists in `scopes`/`merge_queue` to automate `/swarm undo`?
- **`UX-05` (`needs_you` Decision Quality):** When `needs_you` fires in Cockpit and CLI, how clear is
  the call-to-action? Can the user reply directly in normal chat in CLI (not just Cockpit `POST
  /say`) and have Primary automatically resolve the escalation and wake the blocked lane?
- **`UX-06` (`/swarm` Slash Command Completeness):** Compare the 6 slash commands (`/swarm`,
  `/swarm-status`, `/swarm-goal`, `/swarm-pause`, `/swarm-resume`, `/swarm-replay`) against Cockpit
  capabilities: what can you do in Desktop Cockpit that you *cannot* do in CLI-only mode (e.g.,
  Tier-3 approval resolve, lane retire, fork, undo)? Critical for CLI/SSH users.
- **`UX-07` (Notification & Attention Discipline):** Audit `notify_on_complete` and sound/badge
  triggers in `packages/desktop/`: does the UI notify cleanly once on completion/`needs_you`, or
  spam/miss notifications?
- **`UX-08` (Localization Parity & RTL Layout):** Audit `13-i18n.js` (`EN` and `AR`) +
  `12-styles.js`: are any new v24/v25 strings (capacity strip, skew banner, recovery buttons)
  hardcoded in English or visually broken in RTL (`dir="rtl"`)?
- **`UX-09` (Completion Summary Quality):** Inspect the final message/digest delivered to the user
  when a swarm closes: does it clearly list changed files, verification proof, caveats, and next
  steps, or raw internal IDs?
- **`UX-10` (Settings Overload):** Look at the 27 config settings exposed to users: which 4–5
  settings actually belong in primary UI Settings vs. folded under an "Advanced Engine Tuning"
  drawer?

## Domain 11 — Cockpit, transport & observability truth (`OBS-01..10`)

**Goal:** real-time UI never lies, leaks memory, drops patches, or diverges from SQLite truth.

- **`OBS-01` (4-Hour Soak & Memory Leak Check):** Trace `$liveStreams`, `$liveActivities`, timeline
  events, and DOM nodes in `packages/desktop/src/` during a simulated 5,000-message, 50-member
  campaign. Are all client stores strictly bounded?
- **`OBS-02` (Patch vs. Full-State Convergence):** Fuzz `reconcileStateData` and `mergeStatePatch`
  (`01-state.js`) across every scope lifecycle transition (`open → closing → rollback open → closed
  → reopened → forked`): do incremental WS `patch` frames ever diverge from a fresh `GET /state`?
- **`OBS-03` (Narrow / Split-Screen / High-DPI Layout):** Test Cockpit rendering at `360px`, `600px`
  (half-screen IDE split), and `1440px` heights/widths: do any tabs, modals (`MascotStudio`,
  `Lightbox`, `Flamegraph`), or popovers clip or overflow?
- **`OBS-04` (Cost & Token Accounting Accuracy):** Compare `GET /telemetry` totals against actual
  provider usage across: (a) streaming turns cancelled mid-generation, (b) retried failed turns,
  and (c) compacted sessions (`session_id` + `tip_session_id`). Is anything under-counted or
  double-counted?
- **`OBS-05` ("Why Is Nothing Moving?" Explainability):** When every member is `waiting` (e.g.,
  blocked on capacity queue, rate-limit AIMD sleep, unresolved dependency, or paused pod), does the
  Cockpit Overview banner explicitly explain **why** the swarm is waiting in one sentence?
- **`OBS-06` (Diff & Artifact Viewer Fidelity):** Test `FilesTab` and `InlineDiffBlock` on binary
  images, SVG, 5,000-line diffs, deleted files, and renamed files: where does diff rendering
  truncate awkwardly or fail?
- **`OBS-07` (Flamegraph & Critical Path Math):** Audit `/flamegraph` (`routes_read.py`): does
  critical-path calculation handle `any` / `quorum` / `on_fail` dependency expressions and
  multi-attempt retries accurately, or assume simple `all` lists?
- **`OBS-08` (Audit Chain Performance at Scale):** Benchmark `audit_verify` (`GET /audit/verify`,
  called or surfaced in `/state` `audit_chain_status`) when `audit_chain` has 10,000 rows: is
  `/state` re-hashing the entire chain on every board refresh? Watch for `O(N)` per `/state` poll.
- **`OBS-09` (Structured Metrics / Self-Telemetry):** Does the database record per-scope operational
  quality metrics (`gate_blocks_count`, `submit_rejections_count`, `worktree_conflicts_count`,
  `time_to_first_edit_ms`) so regressions are measurable automatically?
- **`OBS-10` (Error Boundary & Corrupt-Payload Resilience):** Does `packages/desktop/` wrap
  tabs/canvases in React Error Boundaries so one malformed markdown table, artifact meta JSON, or
  NaN coordinate in `Flamegraph`/`Hive` canvas never white-screens the whole Cockpit?

## Domain 12 — Architectural subtraction & simplification (`SIMP-01..10`)

**Goal:** cut accidental complexity so the codebase stays fast, clean, and fearless to evolve.

- **`SIMP-01` (LOC & Complexity Heatmap):** Rank the top 20 largest files across `packages/plugin/`
  and `packages/desktop/src/` by exact LOC, cyclomatic complexity, and import fan-in/fan-out.
- **`SIMP-02` (Duplicated Shell/Git/Path Parsers):** Map every place that parses shell commands,
  git invocations, or path globs across `_hooks/pre_tool.py`, `_guard/shell_lex.py`,
  `_guard/primary_gates.py`, `_guard/paths.py`, and `_bus/claims.py`. How many lines disappear if
  unified into one parser pipeline?
- **`SIMP-03` (Dual Admission Collapse):** Map the exact overlap and conflict points between
  `_bus/capacity.py` (~2,600 L) and `_runner/`'s three concurrency semaphores. Design the smallest
  unified admission primitive.
- **`SIMP-04` (Spawn / Wake / Warm-Reassign Unification):** Compare `_tools/spawn.py`,
  `_tools/spawn_warm.py`, `_runner/spawn.py`, and `_runner/wake_steer.py`: factor out the shared
  lane-preparation state machine and estimate LOC saved.
- **`SIMP-05` (Facade & Compatibility Debt):** Measure exact LOC spent on dynamic facade classes,
  `_ref.py` indirections, `300+` `__init__.py` legacy re-exports, and `legacy_v6_migrate.py`. What
  can be deleted or frozen cleanly?
- **`SIMP-06` (Redundant DB Queries on Hot Paths):** Count how many separate SQLite
  connections/queries run during **one** `_on_pre_tool_call` + `_on_post_tool_call` cycle and **one**
  `GET /state` call. Can hot-path queries be batched or cut in half?
- **`SIMP-07` (Desktop Bundle Modularization):** Audit `packages/desktop/build.mjs` flat-scope
  concatenation (23 files, ~23.7k L): identify cross-file implicit global dependencies and the
  cleanest zero-dependency module wrapper to isolate file scopes.
- **`SIMP-08` (Role & Profile Simplification):** Audit the `26` roles (`111` aliases) and `11`
  profiles (`P3..P128`): which roles have **identical** `EffectiveCapabilities` at runtime
  (differing only by a 1-line prompt persona), and how can roles become clean composable data
  presets?
- **`SIMP-09` (Test Suite Speed & Determinism):** Profile `pytest packages/plugin/tests`: total wall
  time, slowest 15 tests, flaky/sleep-based tests, and coverage blind spots.
- **`SIMP-10` (The "Delete 15,000 Lines Without Losing 1 Feature" Proposal):** Based on `SILENT`
  and `SIMP` findings, propose a concrete refactor map that removes 10,000–15,000 lines of
  duplication/scaffolding while keeping 100% of user-visible features intact.

## Scoring

Each answer is classified `SOLID`, `FRICTION`, `HALF_WIRED`, `SILENT_BUG` or `MISSING`, with
severity `P0`–`P3`, exact `file:line` evidence, and a measured metric where the question asks for
one. The summary scorecard carries all 120 IDs; the three reports group them by domain.
