# Master Engineering & Parallel Orchestration Plan: `hermes-swarm v0.30.0`
**Zero-Gap Synchronous Execution Physics, Concurrent `Maker || Verifier` Overlap, RAM-First Brain, Zero-Chatter Protocol Diet & Parallelized Fail-Fast Validation**

---

## 0. Root-Cause Autopsy (`v0.29.0` Live Evidence) & Why `v0.30.0` Changes the Execution Physics

### 0.1 Hard Measured Facts From `docs/consultation/11-v29-benchmark-execution.md`
In `v0.29.0` (`7d71feb`), two clean, symmetric v1.1 paired runs completed validly (`FUZZYAPP` 59/59 and held-out `SPECPIPE-HO` 92/92). `v0.29.0` cured v28’s 15-session fragmentation (`4–5` sessions) and edged out stock Hermes on both blind judges (`4.40` vs. `4.30`; `4.68` vs. `4.54`), **but lost badly on wall-clock latency (`6.20x` and `5.89x` slower) and tokens (`6.12x` and `3.80x` more in+out; `47x` and `12x` cache reads)**:

| Measured Forensic Metric | Pair 1 `FUZZYAPP` (A vs. B) | Pair 2 `SPECPIPE-HO` (A vs. B) | Root Architectural Defect Exposed |
|---|---|---|---|
| **Wall-Clock Seconds** | `182.2 s` vs. **`1,129.6 s` (`6.20x`)** | `353.3 s` vs. **`2,079.6 s` (`5.89x`)** | Sequential `Primary → Builder → Verifier → Primary` + dead resumption gaps |
| **Dead Resumption Idle Gap** | (`1,189.7 s` span-bug) | **`510.05 s` (8.5 min dead air!)** | `hive_scope(launch)` detaches asynchronously (`"queued"`), losing 25% of wall time to gateway resumption waits |
| **Orchestrator & Protocol Tokens** | `6.66M` cache read (`47x` A) | **`2,004,865` orchestrator + `827,941` protocol tok** | Asynchronous detach causes repeated orchestrator status/inbox wakes over 80K+ cached contexts |
| **Protocol `hive_*` Calls** | `0` vs. **`47` calls!** (`17 post`, `11 scope`, `11 submit`, `6 inbox`) | `0` vs. **`26` calls + `5` rejections!** | `Primary` and `@verifier` still poll `hive_scope`/`hive_inbox`, post chatter, and hit `hive_submit` metadata rejections |
| **Domain Tool Calls** | `16` vs. **`97` (`6.1x`)** (`144` total) | `21` vs. **`143` (`6.8x`)** (`169` total) | Disk I/O on `COMPASS.md`/`CHECKLIST.json`/`NOTES.md` + writing 128 unit tests + Verifier sequentially writing a 180-trial fuzzer from scratch |

### 0.2 First-Principles Speed Math for `v0.30.0`
An LLM tool round-trip costs `~10–12 seconds`. You cannot execute `169` serial tool turns + `510 seconds` of idle resumption waits and finish in `6 minutes`. To bring cohesive builds from **`34.7 min` down to `~5–7 min` (`<= 1.25x` stock Hermes)** while **keeping independent verification superiority**, `v0.30.0` fixes four root physics laws:
1. **Synchronous In-Tool Execution (`wait=True`):** `hive_scope(action='launch', wait=True)` blocks inside the tool call on a worker pool (exactly like `delegate_task`), driving the entire DAG in-process and returning the final verified receipt in **one tool return** → **`resumption_idle_gap_s` drops from `510s` to `0.0s`**, **`2.0M` orchestrator polling tokens drop to `0`**, and Hermes’s 600s auto-gateway `--idle-exit` bug is eliminated permanently!
2. **Concurrent `Maker || Black-Box Test-Author` Overlap:** Never leave `@verifier` idle for 18 minutes waiting for `@maker`! Dispatch `@maker` and `@verifier`’s black-box obligation test author **in parallel at `t = 0`**, execute both test suites + `git diff` deterministically **in Python (`< 3s`)** when `@maker` finishes, and wake `@verifier` for **1–2 final sign-off turns (`< 25s`)**—compressing critical-path wall time from `T_maker + T_verifier` to `max(T_maker, T_spec_tests) + 25s`!
3. **RAM-First Brain & Strict `<= 3` `hive_*` Protocol Diet:** Keep single-wave `COMPASS`/`CHECKLIST` state in RAM (`0` worker disk `read_file`/`write_file` turns on brain files unless compacting or multi-wave), strip chatty `hive_post`/`hive_inbox`/`hive_scope(status)` loops from non-room scopes, eliminate all `5` `protocol_rejections` causes, and calibrate proportional test density (`25–45` high-signal tests instead of `300+` redundant micro-tests on small CLIs).
4. **Multi-Slot Parallel Benchmark Runner:** Run isolated benchmark pairs/arms concurrently across disjoint ports and directories so full 4-archetype validation finishes in **`~40–50 minutes` instead of `3.5 hours`**.

---

## 1. Parallelized Build Orchestration Protocol (Build `v0.30.0` in Hours, Not a Full Day!)

> **CRITICAL DIRECTIVE FOR THE IMPLEMENTING ORCHESTRATOR:**
> Do **NOT** execute `v0.30.0` as 7 slow serial waves each waiting 20 minutes on separate GitHub Actions queues! Use **Contract-First DAG Parallelism** so all four core subsystems build **simultaneously in parallel worktrees**, followed by **one fail-fast 5-minute live speed canary** *before* running the full matrix!

### 1.1 The 4-Stage Parallel Build DAG

```text
STAGE 0 (~15 min): Forensic Trace Read + Frozen `_runner/v30_contracts.py` Interface
       │
       ├──▶ POD A (Worktree 1): Synchronous In-Tool Baton (`wait=True`, 0s gap, 0 polling)
       ├──▶ POD B (Worktree 2): Concurrent `Maker || Spec-Tester` + Python Pre-Exec + <=3-Turn Judge
       ├──▶ POD C (Worktree 3): RAM-First Brain, Zero-Bounce <=3-Call `hive_*` Diet & Forensics Fix
       └──▶ POD D (Worktree 4): Multi-Slot Parallel Benchmark Runner (`v30-bench`, 2-3x faster labs)
       │
       ▼  (All 4 Pods Merge via `@chore_integrator` + `@blinded_wave_verifier`)
STAGE 2 (~20 min): Combined Local Suite (`pytest -n auto`) + 10-Min FAIL-FAST `FUZZYAPP` Speed Canary + ONE 8/8 CI Push
       │  (HARD GATE: `FUZZYAPP` Arm B MUST finish <= 300s, <= 35 total tool calls, <= 4 `hive_*` calls!)
       ▼
STAGE 3 (~45 min): Multi-Slot Parallel 4-Archetype Generalization Benchmark + `v0.30.0` Release Tag
```

### 1.2 Disjoint File Ownership Across the 4 Concurrent Stage-1 Pods (Zero Merge Conflicts!)

| Concurrent Pod | Owned Files (Strict Disjoint Claims) | Must Not Touch |
|---|---|---|
| **`Pod A` (`@sync_kernel_coder`)** | `packages/plugin/_runner/sync_baton.py` (new), `_runner/{outer_loop.py,wake_steer.py,cancel_steer.py}`, `_tools/scope.py`, `_watchdog/service.py`, `tests/test_v30_pod_a_sync_baton.py` | `work_packet.py`, `packets/*`, `obligation_auditor.py`, `_brain/*`, `submit.py` |
| **`Pod B` (`@parallel_verify_coder`)** | `packages/plugin/_runner/parallel_verify.py` (new), `_oracles/obligation_auditor.py`, `_runner/packets/judge.py`, `_bus/verification.py`, `tests/test_v30_pod_b_parallel_verify.py` | `outer_loop.py`, `scope.py`, `packets/{worker,primary,coordinator}.py`, `_brain/*` |
| **`Pod C` (`@lean_craft_coder`)** | `packages/plugin/_brain/{layout.py,fold_up.py,recitation.py}`, `_runner/packets/{worker.py,primary.py,coordinator.py}`, `_runner/work_packet.py`, `_tools/{submit.py,messaging.py}`, `schemas.py`, `_bus/finops_forensics.py`, `tests/test_v30_pod_c_lean_craft.py` | `outer_loop.py`, `scope.py`, `obligation_auditor.py`, `packets/judge.py` |
| **`Pod D` (`@bench_harness_coder`)** | External/scratch `v29-bench/scripts/*` → `v30-bench/scripts/*` (`run_matrix_parallel.py`, `run_pair.sh`, `run_arm.py`, `verify_transcripts.py`, `selftest_v30.py`), `scripts/canary_v30_speed.py` (new), `tests/test_v30_pod_d_bench_harness.py` | All `packages/plugin/*` runtime modules |

### 1.3 Preserved Hard Invariants
* **100% plugin-only:** Zero edits to `hermes-agent` core; zero coupling to `antigravity-hermes-bridge`; zero `Popen`/core monkeypatches (`Catalog Rule 9`); zero `eval`/`new Function` (`Catalog Rule 8`).
* **Exactly 9 public `hive_*` tools:** `hive_scope`, `hive_spawn`, `hive_post`, `hive_inbox`, `hive_memory`, `hive_artifact`, `hive_task`, `hive_review`, `hive_submit`.
* **Schema & API stability:** `SCHEMA_VERSION` stays `12` (`LINEAGE_SCHEMA_VERSION = 2`), `Board API "v": 3` additive only, `0 = unlimited` honored on every numeric threshold, no module LOC caps, explicit-only `/swarm` arming preserved, anti-overfitting law enforced (zero benchmark-name or task-specific keyword hacks).

---

## Stage 0 (`Wave 30.0`) — Preserved Trace Autopsy & Frozen Interface Contracts (~15 Minutes)

* **Owner:** `@architect` / Orchestrator before fanning out Pods `A–D`.
* **Implementation Steps:**
  1. **Inspect Preserved `v0.29` Benchmark Traces on Disk (Zero Guessing!):**
     * Read the preserved evidence in `scratch/v29-bench/runs/20261219T054500Z-ar3/ar3/arm-b-a1/` and `scratch/v29-bench/runs/20261219T064500Z-ar1h/ar1/arm-b-a1/`:
       * List the exact `5` `protocol_rejections_count` error codes from Pair 2 and the exact caller breakdown of Pair 1’s `47` `hive_*` calls (`17 hive_post`, `11 hive_scope`, `11 hive_submit`, `6 hive_inbox`) and `97`/`143` domain tool calls.
       * Record a 20-line summary in `docs/v30/IMPLEMENTATION-LOG.md` §0 so Pods `A–C` eliminate 100% of observed rejection/polling triggers.
  2. **Freeze `packages/plugin/_runner/v30_contracts.py` (~60 lines):**
     * Define the clean dataclasses/protocols shared between `Pod A`, `Pod B`, and `Pod C` so all four pods code in parallel with zero signature mismatch:
       * `SyncLaunchOptions(wait: bool = True, timeout_s: float = 0.0, break_on_human_escalation: bool = True)`
       * `ParallelVerifyPlan(enabled: bool, spec_sources: tuple[str, ...], spec_tester_step_id: int | None)`
       * `PrecomputedVerifyBundle(diff_stat: str, unified_diff: str, builder_test_cmd: str, builder_test_rc: int, builder_test_output: str, obligation_script_path: str, obligation_rc: int | None, obligation_output: str, tamper_warnings: tuple[str, ...])`
       * `BrainStorageMode = Literal["ram_ephemeral", "disk_durable"]`

---

## Stage 1 — Four Parallel Engineering Pods (`Waves 30.1A || 30.1B || 30.1C || 30.1D`)

### Pod A (`Wave 30.1A`) — Synchronous In-Tool Baton Execution (`wait=True` Kernel)
*Purpose: Drop `resumption_idle_gap_s` from `510s` to `0.0s`, drop `2.0M` orchestrator polling tokens to `0`, and cure the Hermes 600s auto-gateway `--idle-exit` timeout permanently.*

1. **Blocking Synchronous Execution Inside `hive_scope(action='launch')` (`_runner/sync_baton.py`, `_tools/scope.py`, `_runner/outer_loop.py`):**
   * Add `wait: bool = True` (default `True` for all interactive `/swarm` launches; `False` only when `--detach` / `background=True` or multi-day background `campaign` is explicitly requested).
   * When `wait=True`:
     * `hive_scope(action='launch')` opens the scope, materializes the initial DAG, dispatches ready lanes onto the runner worker pool, and **enters `run_scope_until_settled_or_blocked(ctx, scope_id, timeout_s=...)` inside the tool call** rather than returning `"queued"` immediately!
     * While blocked inside `run_scope_until_settled_or_blocked`, Python’s event-driven condition variable (`EVENT_HUB` / per-scope `threading.Condition`, **zero busy-polling sleep loops!**) reacts within `< 10 ms` to every child `subagent_stop` / `hive_submit`:
       * Advances ready downstream steps (`Pod B` parallel verify join, retries on `FAIL`, workstream integration, `scope_close`) directly in-process;
       * Streams 100% of live token deltas, tool activity, and board updates to `EVENT_HUB`, `live_state.json`, `/events` SSE, and `/ws` WebSocket so Desktop Cockpit and `GET /ui` render live progress identically!
     * **Early Return Triggers (Never Hang on Human Input or Cancel):**
       1. Scope reaches `closed` (`verified=true` or terminal freeze) → returns the complete **`completion_receipt` + changed files + check summary + diff stat** directly as `hive_scope(launch)`’s JSON return value! `Primary` then answers the user in **1 final turn (`2` total `Primary` API calls for the whole run: `1 launch` + `1 final presentation`!)**.
       2. A genuine `level 4` `needs_you` human escalation or Tier-3 Outbox approval opens (and no active lanes can make further progress without it) → returns `{"ok": true, "status": "awaiting_human", "needs_you": [...], "next": "Ask the user, then call hive_scope(action='resume', wait=True)"}` immediately!
       3. User triggers `Ctrl+C`, Stop, `/swarm pause`, or `/swarm wrap` (`busy_policy="dispatch"` slash commands signal the scope’s `Condition` immediately!) → parks/wraps cleanly within `< 2s`.
       4. If `needs_coordinator=True` and an exception-only level-2 blocker/conflict occurs, runs the bounded `@coordinator` replan turn *inside* the same `wait=True` loop and continues driving the updated DAG!
2. **Gateway Idle-Timer Immunity (`_watchdog/service.py`):**
   * Because `Primary`’s turn and tool call remain actively in-flight for the entire duration of `wait=True`, Hermes’s gateway `busy_reason()` natively sees an active turn (`active_agents >= 1`), **completely preventing the 600-second auto-started gateway `--idle-exit` shutdown** even without a separate manual gateway!
* **Pod A Unit/Integration Tests (`test_v30_pod_a_sync_baton.py`):** Assert a 3-stage `Maker → Verifier FAIL → Maker Retry → Verifier PASS → Integrate & Close` scope completes inside **one** `hive_scope(launch, wait=True)` call with `resumption_idle_gap_s < 0.2s`, `0` `hive_scope(status)` polls, instant wakeup on `needs_you` / `/swarm wrap`, and live `EVENT_HUB` streaming throughout.

---

### Pod B (`Wave 30.1B`) — Concurrent `Maker || Spec-Tester` Overlap & Pre-Computed 2-Turn Judge
*Purpose: Cut verification wall-clock time by `75–80%` (from `15+ minutes / 50 tool calls` down to `< 45 seconds` on the critical path) while catching subtle edge-precedence bugs like `SPECPIPE-HO`’s `E_LIMIT` vs. `E_RECORD`!*

1. **Parallel Black-Box Obligation Test Authoring at `t = 0` (`_runner/parallel_verify.py`):**
   * When a scope launches with concrete requirements/interfaces (a pinned spec file, CLI contract, schema, API spec, or `DESIGN_CONTRACT` with `requires_verdict=True` and `<= 2` cohesive builder slices):
     * **Do NOT leave the verification seat idle waiting for `@coder` to finish!**
     * At `t = 0` (concurrently with `@coder`), dispatch a lightweight, read-only **`@spec_test_author` burst (`max 4–6 tool calls`, running in a clean scratch workspace with the pinned verbatim spec)** to author a standalone black-box Python/shell **Obligation & Precedence Probe** (`<scope_scratch>/obligation_probe.py`) from the spec *while `@coder` is writing the implementation*!
     * If `@coder` takes `4 minutes` and `@spec_test_author` takes `2 minutes`, `@spec_test_author`’s wall-clock cost on the critical path is **`0.0 seconds`** (100% hidden under `@coder`’s runtime!).
2. **Deterministic Python Pre-Execution Bundle Before Waking `@verifier` (`parallel_verify.py`):**
   * The instant `@coder` finishes its worktree edits, **Python itself** (in `< 3 seconds`, `0` LLM tokens!) executes inside the detached inspection worktree (`VER-01`):
     1. `@coder`’s declared `evidence_cmd` / unit test suite;
     2. `@spec_test_author`’s pre-written `obligation_probe.py` (when applicable);
     3. `git diff --stat` + bounded unified `git diff <base>..<candidate>` + `test_integrity_findings` tamper scan;
     4. Packages all four outputs into `PrecomputedVerifyBundle`.
   * **Short-Circuit Instant Retry on Deterministic Probe Failure (`0` Judge LLM Turns Wasted!):**
     * If `evidence_cmd` OR a deterministic `obligation_probe.py` check fails with a clear spec violation, Python routes the exact failing test traceback straight back to `@coder` (or lets `@verifier` adjudicate in 1 turn if ambiguous) without burning 20 Judge discovery turns!
3. **2-Turn Final `@verifier` Audit Budget & Error-Precedence Fidelity (`_runner/packets/judge.py`, `_oracles/obligation_auditor.py`):**
   * When `@verifier` wakes for final judgment, `PrecomputedVerifyBundle` is **already in its prompt** (full diff + green unit-test transcript + green obligation-probe transcript)!
   * Instruct `@verifier` explicitly: *"Unit tests, obligation probe, and unified diff are ALREADY executed and included below. Do NOT re-read unchanged files, do NOT re-run already-green test suites unless testing one uncovered edge hypothesis, and do NOT build massive secondary fuzzers when obligations are already proven. Audit the diff against the spec in `1–3` tool calls max and call `hive_submit(verdict=...)`."*
   * **Sequential Error-Precedence Check (`obligation_auditor.py`):** Explicitly add **Multi-Violation Error Precedence** to the obligation checklist (*"When an input violates two rules at once—e.g. a record limit >4,096 lines AND a malformed earlier record on line 12—verify the implementation checks conditions in the exact sequential/precedence order stated by the spec rather than pre-scanning out of order"*—directly curing the `E_LIMIT` vs. `E_RECORD` defect caught by Blind Judge P2!).
* **Pod B Unit/Integration Tests (`test_v30_pod_b_parallel_verify.py`):** Prove `@coder` and `@spec_test_author` run concurrently (`wall_time < max(t_coder, t_spec) + 1.0s`), `PrecomputedVerifyBundle` pre-populates diff + test results, `@verifier` signs off in `<= 2` tool calls, and multi-violation error-precedence bugs are flagged.

---

### Pod C (`Wave 30.1C`) — RAM-First Brain, `<= 3-Call` `hive_*` Protocol Diet, Proportional Test Calibration & Exact Forensics Math
*Purpose: Cut total tool calls on single-wave tasks from `144–169` down to `20–35` (`hive_*` calls from `26–47` down to `2–4`, `0` protocol rejections) while keeping 100% of 3-Tier Brain durability for long-horizon tasks.*

1. **RAM-First Ephemeral Brain on Short Scopes, Disk Materialization on Long-Horizon (`_brain/layout.py`, `fold_up.py`, `recitation.py`):**
   * Classify scope horizon mode (`BrainStorageMode`):
     * **`"ram_ephemeral"` (Default when `needs_coordinator=False` and single-wave DAG):** Keep `COMPASS`, `CHECKLIST`, and `Ruled-Out Dead Ends` **100% in-memory** inside SQLite/RAM (`_brain` state dict) and inject `[COMPASS & FOCUS PULSE]` purely from RAM! **Zero** `$SWARM_LEASE_DIR/{COMPASS.md, CHECKLIST.json, NOTES.md}` disk files are created and workers are **never** instructed to spend `read_file`/`write_file` tool calls maintaining scratchpad files on disk!
     * **`"disk_durable"` (Auto-promoted on `post_compaction`, step retry/replacement, `needs_coordinator=True` multi-workstream scopes, `iterative_refinement`, `magentic`, or multi-round campaigns):** Flush the RAM brain state seamlessly onto `.swarm/brain/{NORTH_STAR.md, ledger.json, HANDOVER.md}` and lease files so multi-hour / multi-session work keeps 100% physical disk durability!
2. **Enforce the `<= 3-Call` `hive_*` Protocol Diet & Zero-Bounce `hive_submit` (`schemas.py`, `_runner/packets/`, `_tools/submit.py`):**
   * **Eliminate `hive_*` Chatter in Structured Topologies:**
     * In `needs_coordinator=False` / Python-Baton runs:
       * `Primary` makes **1** `hive_*` call (`hive_scope(action='launch', wait=True)` — which auto-closes on `PASS` and returns the receipt, eliminating `7–11` `hive_scope(status|close)` calls!).
       * Leaf `Worker` sees **only `hive_submit`** among `hive_*` tools (plus `hive_post` restricted strictly to `kind='blocker'` when stuck—banning routine `hive_post(kind='info')` progress narration that caused `17 hive_post`s in Pair 1!).
       * `Judge` sees **only Judge-projected `hive_submit`** (no `hive_inbox`, no `hive_post` narration—`hive_submit(verdict=...)` already posts the verdict card automatically!).
   * **Eliminate All `5` `protocol_rejections_count` Causes (`_tools/submit.py`):**
     * Fix every rejection signature observed in Stage 0’s Pair 1/Pair 2 trace autopsy:
       * Never reject `hive_submit(done)` for missing `files`, `summary`, `checklist_completed`, or `verdict_data` container shape when recoverable from git diff / args text / green `PrecomputedVerifyBundle`;
       * When `Pod B`’s Python pre-execution already ran `evidence_cmd` at current `git_tree_sha` with `returncode == 0`, credit it immediately without re-running or rejecting!
3. **Proportional Craft & Test-Density Calibration (`_runner/packets/worker.py`):**
   * Replace any prompt language that pressures workers into over-fragmenting small tasks or writing 100+ redundant micro-tests with **Proportional Craft Guidance**:
     * *"Batch coherent edits cleanly (create complete modules in 1 write rather than 10 micro-patches). Write a focused, high-signal test suite covering every spec requirement, error code, and boundary edge case without redundant combinatorial padding, and run `pytest` in consolidated passes rather than after every trivial edit."*
4. **Fix Forensics Span & Token Reconciliation Bugs (`_bus/finops_forensics.py`):**
   * Fix `resumption_idle_gap_s` calculation (which reported `1,189.72s` on a `1,129.62s` wall-clock run in Pair 1!) by merging overlapping parallel seat `[start_ts, end_ts]` intervals into a **disjoint union of active intervals** first, then computing `resumption_idle_gap_s = max(0.0, scope_wall_s - sum_union_active_s)` (mathematically guaranteed `0.0 <= resumption_idle_gap_s <= scope_wall_s`).
   * Reconcile `finops_forensics` scope token sums with top-level session token sums by explicitly reporting `primary_session_tokens`, `worker_seat_tokens`, `judge_seat_tokens`, and `coordinator_seat_tokens` summing identically to total run tokens.
* **Pod C Unit/Integration Tests (`test_v30_pod_c_lean_craft.py`):** Prove single-wave scopes create `0` disk brain files until compaction/retry promotion, total `hive_*` calls across an entire `Primary → Maker → Judge → Close` scope equal **`<= 3`** (`1 launch + 1 maker submit + 1 judge submit`) with `0` rejections, and `resumption_idle_gap_s` never exceeds `wall_s` under overlapping parallel workers.

---

### Pod D (`Wave 30.1D`) — Multi-Slot Parallel Benchmark Runner & 90s Speed Canary
*Purpose: Make running the 4-archetype benchmark `2–3x` faster (`~45 min` instead of `3+ hours`) with zero port/directory collisions, and provide an instant speed-regression canary.*

1. **Isolated Multi-Slot Parallel Execution in `v30-bench/scripts/` (`run_matrix_parallel.py`):**
   * Keep the two arms *within* a pair counterbalanced and cleanly isolated, while supporting `--parallel-slots K` (default `K = 2`, configurable `1..4`) across independent archetypes/arms using **strict physical slot isolation**:
     * Slot `k` gets dedicated gateway port `19200 + k * 20`, dedicated isolated WSL directory `/home/hermes/lab/slot-<k>/<run-id>/`, dedicated `TMPDIR`, and explicit subprocess PID tracking (never touching global ports or sibling slot directories!).
     * Automatically enforce **Linux WSL Python** for all hidden-suite scoring and blind-judge test probes (preventing the Windows CRLF `85/92` false failure permanently!).
     * Include a `--canary` mode (`scripts/canary_v30_speed.py`) that runs **1 single live arm (`FUZZYAPP` Arm B)** and enforces hard fail-fast budgets (`wall_s <= 300`, `total_tool_calls <= 35`, `protocol_tool_calls <= 5`, `protocol_rejections_count == 0`, `resumption_idle_gap_s <= 5.0`, `hidden_passed == 59/59`).
* **Pod D Unit/Self-Tests (`test_v30_pod_d_bench_harness.py`):** Run 3 mock benchmark slots concurrently (`slot-0`, `slot-1`, `slot-2`), asserting zero port/path cross-talk, Linux LF scoring enforcement, and exact telemetry reconciliation.

---

## Stage 2 (`Wave 30.2`) — Integration, 10-Minute Live Speed Canary & Single Combined 8/8 CI Gate

* **Owner:** `@chore_integrator` + `@blinded_wave_verifier`.
* **Execution Steps (Do NOT skip the Live Speed Canary before Stage 3!):**
  1. Merge `Pod A`, `Pod B`, `Pod C`, and `Pod D` branches onto `v30-master`.
  2. Rebuild `packages/desktop/plugin.js` (`node packages/desktop/build.mjs`), run `pytest packages/plugin/tests -n auto -q`, `surface.test.mjs`, `browser_verify.mjs`, and `scripts/verify_doc_truth.py`.
  3. **RUN THE 10-MINUTE FAIL-FAST LIVE SPEED CANARY (`FUZZYAPP` Arm B in `hermes-lab`):**
     * Compare directly against `v0.29.0` Pair 1 Arm B (`1,129.62 s`, `144` tool calls, `47` `hive_*` calls, `338,349` in+out tokens, `6.66M` cache reads):
     * **Mandatory Pass Thresholds Before Advancing to Stage 3:**
       * Hidden acceptance: **`59 / 59`**;
       * Wall-clock: **`<= 300 s` (< 5.0 min — at least `3.7x` faster than `v0.29.0`’s `1,129.6 s`!)**;
       * Total tool calls: **`<= 35` (down from `144`)**;
       * Protocol `hive_*` calls: **`<= 5` (down from `47`, with `0` rejections)**;
       * `resumption_idle_gap_s`: **`<= 5.0 s`**;
       * Cache-read tokens: **`<= 1,500,000` (down `>75%` from `6.66M`)**.
     * *If any threshold above misses:* inspect the single canary transcript right away, tune the offending prompt/baton rule in 10 minutes, and re-run the 4-minute canary until green!
  4. Push the verified `Stage 2` commit once and record its **8/8 green GitHub Actions CI run**.

---

## Stage 3 (`Wave 30.3`) — Multi-Slot 4-Archetype Generalization Benchmark & `v0.30.0` Release

* **Owner:** `@blinded_wave_verifier` + `@chore_integrator`.
* **Execution Steps:**
  1. **Execute All 4 Pre-Registered Archetypes Using `run_matrix_parallel.py --parallel-slots 2` (~45–60 Min Total Wall Time!):**
     * Prioritize the previously unrun multi-agent archetypes first so all four worlds have complete valid pairs (scored & blind-judged strictly in **WSL Linux Python** under Amendment v1.1 pure prompt symmetry):
       1. **Archetype 4 — `STATEOPT` (`91` checks, `B → A`):** Stateful multi-bug + iterative performance optimization (proving `disk_durable` Brain `HANDOVER.md` + `iterative_refinement` where un-checkpointed stock Hermes struggles).
       2. **Archetype 2 — `DOSSIER20-HO` (`90` checks, `A → B`):** Held-out 20-document parallel contradiction & quantitative crunch (proving parallel shard fanout beats single-agent sequential reading on wall-clock & accuracy).
       3. **Archetype 1 Held-Out — `SPECPIPE-HO` (`92` checks, `B → A`):** Re-measuring the cohesive frozen spec (`v0.29.0` took `2,079.6 s` / `5.89x`; `v0.30.0` target: **`<= 1.35x` wall-clock & `<= 1.50x` tokens** with `92/92` acceptance and `>=` blind rubric, fixing the `E_LIMIT` vs. `E_RECORD` precedence edge!).
       4. **Archetype 3 — `FUZZYAPP` (`59` checks, `A → B`):** Ambiguous 1-paragraph product build (`59/59`, `< 5 min`, `<= 5` `hive_*` calls).
       *(Plus optional `LedgerLoop-123` `A → B` if time/quota permits.)*
  2. **Honest Reporting & `v0.30.0` Lockstep Release:**
     * Write complete, un-cherry-picked tables, blind Linux judge sheets, and `Wave 30` forensics into `docs/v30/GENERALIZATION-BENCHMARK-RESULTS.md` and standalone **`docs/consultation/12-v30-full-report.md`**.
     * Bump all lockstep version carriers (`plugin.yaml`, `pyproject.toml`, `.hermes-package.json`, both `skills/*/SKILL.md` frontmatters, rebuilt `desktop/plugin.js`, Python fallbacks) to `0.30.0`, regenerate `docs/ARCHITECTURE.md` §2 inventory, verify `scripts/verify_doc_truth.py` + `8/8` CI green on release commit **R1**, cut annotated tag **`v0.30.0`**, publish the GitHub Release, and update `docs/v30/plugin-catalog-entry.yaml` pinned to R1’s 40-char SHA.

---

## Final `v0.30.0` Master Sign-Off Checklist

- [ ] **1. Trace Autopsy & Contracts (`Stage 0`):** Exact `v0.29` Pair 1/2 rejection & `hive_*` call triggers documented and eliminated; `v30_contracts.py` frozen.
- [ ] **2. Synchronous Zero-Gap Baton (`Pod A`):** `hive_scope(launch, wait=True)` executes full DAG in-tool with `resumption_idle_gap_s < 5s`, `0` orchestrator status-polling turns, and immunity to the 600s gateway `--idle-exit` timer.
- [ ] **3. Parallel Verification & Pre-Computed Judge (`Pod B`):** `@spec_test_author` runs concurrently with `@coder` at `t=0`; Python pre-computes `pytest` + probe + `git diff`; `@verifier` finishes final sign-off in `<= 3` tool calls and checks multi-violation error precedence.
- [ ] **4. RAM-First Brain & `<= 3-Call` Protocol Diet (`Pod C`):** Single-wave runs create `0` disk brain files (auto-promoting to disk on compaction/retry/multi-wave), emit `<= 5` `hive_*` calls with `0` rejections, and fix `resumption_idle_gap_s <= wall_s` union-interval math.
- [ ] **5. Fail-Fast Live Speed Canary (`Stage 2`):** `FUZZYAPP` Arm B completes `59/59` in `<= 300 s` (`>= 3.7x` faster than `v0.29.0`), `<= 35` total tool calls, and `<= 1.5M` cache-read tokens before full matrix launch.
- [ ] **6. Multi-Slot 4-Archetype Generalization Proof & Clean `v0.30.0` Tag (`Stage 3`):** All 4 archetypes (`STATEOPT`, `DOSSIER20-HO`, `SPECPIPE-HO`, `FUZZYAPP`) scored & blind-judged in WSL Linux; `8/8` CI + `verify_doc_truth.py` + `doctor --ci` + `validate --install-deps` exit `0`; annotated `v0.30.0` tag & GitHub Release published.