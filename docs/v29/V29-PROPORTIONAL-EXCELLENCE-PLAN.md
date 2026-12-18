# Master Engineering & Orchestrator Execution Plan: `hermes-swarm v0.29.0`
**Proportional Elastic Orchestration, Zero-Ceremony Execution, Obligation-Falsifying Verification, Live `v0.28` Hook Completion & Anti-Overfitting Multi-Domain Generalization**

---

## 0. Strategic Mandate, Orchestrator Dispatch & Anti-Overfitting Laws (Read First)

### 0.1 Why `v0.29.0` Exists (Measured Baseline From `v0.28.0` Benchmark 2)
In `v0.28.0` (`405e468`), `Hermes Swarm` passed `2,256` unit/integration tests (`8/8` CI jobs green) and `46/46` SwarmBench scenarios (`1,185/1,185` checks). However, in the blind-judged `LedgerLoop` paired benchmark (`docs/v28/BENCHMARK-2-RESULTS.md`, Arm A `delegate_task` vs. Arm B `Hermes Swarm`):
* Both arms achieved `118/118` hidden-suite acceptance, **but** Arm B (`Hermes Swarm`) took **`1.84x` longer wall-clock (`2,771.8 s` vs. `1,507.4 s`)**, spent **`3.03x` input+output tokens (`2,259,826` vs. `746,563`)** and **`4.42x` cache reads (`24.4M` vs. `5.5M`)** across **`15` sessions (`964` messages, `162` `hive_*` calls: `43` `hive_submit`, `40` `hive_inbox`, `24` `hive_post`, `21` `hive_task`)**, and scored **slightly lower on the blind quality rubric (`4.35` vs. `4.60`)**, missing `PRAGMA foreign_keys=ON` (Spec S10) and S4(b) idempotency-before-range ordering while Arm A missed Spec S13 (`http://`/`src=` escaping) and concurrency tests.

`v0.29.0` fixes the **universal structural root causes** of that overhead and quality loss—making `Hermes Swarm` faster, `55–70%` leaner in tokens, and *higher quality* than `delegate_task` on cohesive single-repo specs **while scaling even wider and stronger** on massive parallel, ambiguous, and long-horizon workloads.

### 0.2 Orchestrator-Mode Execution Protocol
Execute sequentially **one wave at a time (`Wave 29.0` → `Wave 29.6`)** on top of `v0.28.0` (`v28-master`). Never batch multiple waves into one unverified commit. For each wave, dispatch parallel specialist subagents across disjoint file territories:

| Specialist Subagent | Disjoint Codebase Territory | Responsibility |
|---|---|---|
| **`@bus_schema_specialist`** | `packages/plugin/store_schema.py`, `packages/plugin/_bus/*`, `packages/plugin/playbooks.py` | Per-seat FinOps attribution, verification obligation gates, additive schema/KV state. |
| **`@runner_hooks_specialist`** | `packages/plugin/plugin.yaml`, `__init__.py`, `schemas.py`, `_runner/*`, `_hooks/*`, `_guard/*`, `_watchdog/*`, `_policies/*` | Python deterministic baton engine, resumption retry fixes, push-only Silent Craftsman packets, live hook wiring. |
| **`@domain_engine_specialist`** | `packages/plugin/_protocols/*`, `_oracles/*`, `_se/*`, `_devops/*`, `_spaces/*`, `_stewards/*`, `_hygiene/*` | 3-axis Elastic Topology Router, verbatim source pinning, Obligation-Matrix Falsifier, Steward/Janitor live hooks. |
| **`@surface_ui_specialist`** | `packages/plugin/commands.py`, `dashboard/*`, `locales/*`, `packages/desktop/src/*`, `packages/desktop/build.mjs`, `skills/*` | `/swarm telemetry`, `POST /artifact/inline-edit`, Cockpit Seat/Overhead HUD, `Skills v2` updates. |
| **`@chore_integrator`** | `packages/desktop/plugin.js`, `scripts/*`, `docs/*`, `CHANGELOG.md`, `.github/workflows/ci.yml` | Rebuilds `plugin.js` (`node packages/desktop/build.mjs`), updates `verify_doc_truth.py`, refreshes dossiers, keeps `git status` clean. |
| **`@blinded_wave_verifier`** | Read-only candidate worktree inspection + `packages/plugin/tests/*`, `packages/desktop/tests/*` | Writes falsifiable E2E tests proving every writer has a live runtime reader, runs `pytest -n auto`, `surface.test.mjs`, and `browser_verify.mjs`. |

**Mandatory Per-Wave Exit Gate:** Push and record a green **8-job GitHub Actions CI run** at **every wave’s landing commit** in `docs/v29/IMPLEMENTATION-LOG.md` before starting the next wave.

### 0.3 Standing Anti-Overfitting & Architectural Laws (Non-Negotiable)
1. **The Anti-Overfitting Law (Zero Benchmark Hacks):**
   * **Never** hardcode task-specific heuristics, domain-narrow keyword checks (e.g., SQLite-only or HTML-only hacks), or rigid global spawn caps tuned specifically to `LedgerLoop` or `TaskFlow`.
   * Every routing, prompt, and verification mechanism in `v0.29` must operate on **domain-general structural signals** (*Source Specificity*, *Artifact Coupling Density*, *Independent Shard Width*, and *Explicit Source Obligations*) and must improve or hold steady across **all four orthogonal task archetypes** in `Wave 29.6` (including **Held-Out tasks** never used during development tuning).
2. **Preserve All `v0.28.0` Contracts & Capabilities:**
   * Keep `100%` plugin-only isolation (zero `hermes-agent` core edits, zero `antigravity-hermes-bridge` coupling), `9` public `hive_*` tools, `Board API v3` (`"v": 3`) additive compatibility, `SCHEMA_VERSION = 12` (bump to `13` *only* if DDL tables/columns change, enforced by `scripts/verify_doc_truth.py`), `0 = unlimited` configurable thresholds, no module LOC caps, 100% Mission Control `BoardCard` UI aesthetic, and explicit-only `/swarm` arming (`c4acfe0`).
   * Keep all 12 canonical orchestration topologies, 3-Tier File Brain, Board 2.0, `ASI06` memory security, Anti-Entropy Hygiene, and Steward Guild intact—making them **lean, fast, and wired into the live runtime**.

---

## Wave 29.0 — Per-Seat Cost, Token & Latency Forensics Profiler
*Architectural Purpose: Eliminate telemetry blind spots from Benchmark 2 (where per-seat token splits, total Arm-B tool calls, protocol-vs-domain call ratios, and USD cost equivalents were `not recorded`) so every `v0.29` optimization is measured with exact attribution.*

* **Pod Dispatch:** `@bus_schema_specialist` (`packages/plugin/_bus/finops_forensics.py`), `@runner_hooks_specialist` (`_hooks/telemetry_budget.py`, `_hooks/post_tool.py`, `_runner/wake_steer.py`), `@surface_ui_specialist` (`_board/telemetry_shared.py`, `packages/desktop/src/05a-telemetry-hud.js`, `commands.py`), `@blinded_wave_verifier` (`tests/test_v29_00_forensics_profiler.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Per-Seat & Protocol-Tax Attribution (`_bus/finops_forensics.py`, `_hooks/post_tool.py`):**
     * Track exact per-session and per-role counters in `scope_metrics_json` and close capsules:
       * Token breakdown: `tokens_in`, `tokens_out`, `cache_read`, `cache_write`, `reasoning_tokens`;
       * Time breakdown: `wall_active_s` (in-turn execution) vs. `resumption_idle_gap_s` (dead time between a seat finishing and the downstream seat/orchestrator waking);
       * Tool breakdown: **`domain_tool_calls`** (`read_file`, `write_file`, `patch`, `terminal`, `execute_code`, `web_*`, `mcp__*`, etc.) vs. **`protocol_tool_calls`** (`hive_*` calls itemized per tool name + `protocol_rejections_count`).
     * Compute **`orchestration_overhead_ratio`** (`(orchestrator_seat_tokens + protocol_turn_tokens) / max(1, total_scope_tokens)`).
  2. **Deterministic API-Equivalent USD Estimator (`_hooks/telemetry_budget.py`):**
     * Whenever a custom/subscription route omits provider-reported USD cost, compute a clearly labeled `estimated_api_equiv_usd` via Hermes’s public `agent.usage_pricing.CostResult` (pricing pure input, cache write, cache read, output, and reasoning tokens distinctly) alongside `reported_cost_usd` (never conflating estimated vs. billed values).
     * Expose `/swarm telemetry [scope_id]` in CLI and a **Seat & Protocol-Overhead Breakdown** panel in Cockpit Telemetry HUD (`05a-telemetry-hud.js`).
* **Verification Gate:** `test_v29_00_forensics_profiler.py` verifies exact per-seat token/tool rollups, `domain_tool_calls` vs. `protocol_tool_calls` separation, `resumption_idle_gap_s` timing, and `CostResult` pricing accuracy.

---

## Wave 29.1 — Deterministic Python Baton Engine & Live-Runner Stall Elimination
*Architectural Purpose: Cut 10–15 minutes of dead wall-clock wait and ~40% of orchestration tokens across ALL topologies by letting Python (`0 ms`, `0 tokens`) execute routine DAG baton passes instead of waking an LLM `@coordinator` middleman for every status transition—and fix all four P2 live-runner stalls uncovered in the `0.28.0` live lab.*

* **Pod Dispatch:** `@runner_hooks_specialist` (`packages/plugin/_runner/{outer_loop.py,wake_steer.py,child_turn.py,spawn.py}`, `_tools/submit.py`, `_watchdog/service.py`), `@blinded_wave_verifier` (`tests/test_v29_01_python_baton_and_runner.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Zero-Token Python DAG Baton Advancement (`_runner/outer_loop.py`):**
     * Once a scope’s steps/workstreams exist in SQLite (whether created by `Primary` fused launch, a `.swarm/workflows/*.yaml` template, `/swarm split`, or `@coordinator` Turn 1), **drive standard forward transitions deterministically in Python without waking `@coordinator`**:
       1. *Builder step `done` + downstream step `depends_on` satisfied* → Python spawns or wakes the downstream lane immediately (`< 50 ms`).
       2. *All builder steps in a workstream/scope `done`* → Python runs the `@chore` auto-formatter hook (when enabled on code scopes) and dispatches `@verifier` on the candidate/integrate worktree immediately.
       3. *`@verifier` records `PASS` and all required `PLAN.json` / `ledger.json` items for the scope pass* → Python runs `integrate_scope_worktrees` (including `VER-02` combined-tree verification), compiles the completion receipt, closes the scope (`verified=true`), and resumes `Primary` once with the final deliverable!
       4. *`@verifier` records `FAIL` (with remaining attempts `< max_attempts`)* → Python routes the structured `retry_brief` (`failed_checks` + `falsifier`) directly back to the owning builder without a middleman detour!
     * **Exception-Only `@coordinator` Wakes:** Wake an LLM `@coordinator` *only* when genuine cognitive re-architecture is required: (a) initial Turn-0 decomposition of a large multi-workstream scope that has no DAG yet, (b) a worker posts `kind='blocker'` / `need_decision` at level 2, (c) a step freezes at `max_attempts` or hits an unresolvable merge conflict, or (d) `magentic` dual-ledger stall replanning fires.
  2. **Eliminate the 4 Live-Lab P2 Runner Stalls (`docs/consultation/08-v28-completion.md` §5.5 & §7.1):**
     * **Event-Driven Resumption Retry Queue (`wake_steer.py`):** Replace one-shot owner/coordinator resumption (which lost ~3 minutes when a client briefly detached) with a persistent retry queue (`0.5s, 2s, 5s, 15s, 30s` + immediate flush on session re-attach).
     * **Persistent-Resume Route Re-Resolution (`child_turn.py`):** Fix warm judge/teammate persistent-resume route re-resolution so waking an existing `@verifier` never errors out into spawning a redundant `verify-builder-1` step.
     * **Eliminate False `stale_owner` Submit Bounces (`_tools/submit.py`):** Resolve ownership across the full `(child_session, tip_session_id, conversation_id)` alias chain and active lease generation so legitimate turns after heartbeats or compactions never hit a spurious `stale_owner` retry.
     * **Bounded Vision/Tool Timeouts & Auto-Gateway Idle Notice (`_watchdog/service.py`):** Guard `vision_analyze` / auxiliary calls with clean fallback timeouts so a slow vision endpoint never stalls a lane 240+ seconds; detect auto-started Hermes gateways with `--idle-exit` and warn once at launch with the persistent gateway flag while holding any available public `PluginContext` keepalive seam.
* **Verification Gate:** `test_v29_01_python_baton_and_runner.py` proves a `2 Parallel Builders → Verifier FAIL → Direct Builder Retry → Verifier PASS → Integrate & Close` lifecycle executes with **zero intermediate `@coordinator` LLM turns**, `< 100 ms` Python baton handoffs, zero `stale_owner` errors, and automatic resumption retry recovery.

---

## Wave 29.2 — "Silent Craftsman" Workers: Push-Only Context & 1-Shot / Auto-Harvest Submission
*Architectural Purpose: Cut `hive_*` protocol tool calls on medium tasks by `>85%` (from `162` calls down to `< 15`) by removing inbox-polling and multi-submit ticket ceremony from leaf makers across ALL domains.*

* **Pod Dispatch:** `@runner_hooks_specialist` (`packages/plugin/_runner/packets/worker.py`, `schemas.py`, `_runner/{hermes_bridge.py,child_turn.py}`, `_tools/submit.py`, `_hooks/post_tool.py`), `@blinded_wave_verifier` (`tests/test_v29_02_silent_craftsman.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Push-Only Context for Leaf Makers (`0 hive_inbox` / `0 hive_task` Polling):**
     * In structured execution modes (`solo`, `sequential`, `parallel`, `pyramid`/`P4-Ring`, `generator_critic`, `iterative_refinement`), omit `hive_inbox` and `hive_task` management actions from leaf builder prompts/schemas (retaining them for `@coordinator`, `@lead`, and decentralized `group_chat`/`handoff`/`blackboard` peers).
     * Python pushes 100% of steers, signed contracts, and upstream predecessor digests straight into the builder’s prompt (`Stratum 1/2`). Builders use `hive_post` *only* for genuine `blocker` escalations or urgent `@peer` `ping`s—never routine status narration.
  2. **Frictionless 1-Shot `hive_submit` & Turn-End Auto-Harvest (`_tools/submit.py`, `child_turn.py`):**
     * Remove pedantic metadata bounces that caused 8 teammates to call `hive_submit` 43 times:
       * Auto-infer `files` from `git status` / `shadow_git` modified paths whenever omitted;
       * Auto-flip `CHECKLIST.json` items to `done: true` when the step’s `evidence_cmd` / built-in oracle exits `0` (requiring manual item explanations only when no automated oracle exists);
       * Auto-execute `evidence_cmd` inside `hive_submit(done)` in one shot when current-tree evidence is not yet recorded.
     * **Implicit Turn-End Harvest:** If a leaf builder modifies workspace deliverables, already has valid current-tree exit-0 evidence (or passes auto-oracle check on `subagent_stop`), and ends its turn cleanly with a summary without calling `hive_submit`, auto-commit and harvest the step completion in Python instead of burning an extra nag turn!
* **Verification Gate:** `test_v29_02_silent_craftsman.py` verifies leaf builders complete multi-file work with **0 `hive_inbox` calls, 0 `hive_task` calls, `<= 1` `hive_submit` call per step**, and zero lost deliverables under implicit turn-end auto-harvest.

---

## Wave 29.3 — Proportional Elastic Topology Router & Verbatim Source-Document Pinning
*Architectural Purpose: Prevent BOTH Over-Sharding (fragmenting a cohesive 17-file service across 8 writers → `4.35` stitched quality & `3x` token waste) AND Under-Sharding (processing 50 independent documents sequentially) via domain-agnostic structural physics—and eliminate lossy manager "telephone" on specs and source documents.*

* **Pod Dispatch:** `@domain_engine_specialist` (`packages/plugin/_protocols/elastic_router.py`, `_se/symbol_graph.py`), `@runner_hooks_specialist` (`_bus/profiles.py`, `_runner/{outer_loop.py,shared_context.py}`, `_runner/packets/`), `@blinded_wave_verifier` (`tests/test_v29_03_elastic_router_and_pinning.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **3-Axis Domain-General Elastic Topology Router (`_protocols/elastic_router.py`):**
     * Wire adaptive sizing directly into live `/swarm` launch (`outer_loop.py` when `orchestration_mode: auto` and `profile: auto`), evaluating every task on three **universal structural invariants** (zero benchmark keywords):
       1. **`source_specificity` (`0.0–1.0`):** Ratio of concrete constraints/schemas/acceptance rules/files already specified in the user prompt + workspace vs. open-ended ambiguity.
       2. **`coupling_density` (`0.0–1.0`):** Degree to which target outputs share a tight dependency/state/narrative graph (`_se/symbol_graph.py` import/type coupling for code; single unified document/spreadsheet vs. separate items for non-code).
       3. **`independent_shard_count` ($N$):** Count of genuinely decoupled work units (disjoint file subtrees, input PDFs/URLs, independent services, or requested creative variants).
     * **Proportional Sizing Law:**
       * *Cohesive & Specified (`source_specificity >= 0.6` and `coupling_density >= 0.5`, $N \le 2$):* Route to **Cohesive `P4-Ring` / Maker-Verifier Dyad** — **1 Continuous Lead Builder** (or max **2** builders split strictly along a zero-cycle interface contract), **0 LLM `@coordinator` turns** (Python Baton Engine drives!), + **1 Independent Obligation Verifier** (`2–4` sessions total; hard default spawn cap preventing 15-session sprawl!).
       * *Wide & Decoupled (`coupling_density < 0.4` and $N \ge 4$):* Route to **`Parallel / Map-Reduce`** — fan out up to $N$ concurrent shard workers (routed to fast/economy `advanced-delegation` routes when available) converging into 1 Frontier Synthesizer + Verifier!
       * *Ambiguous / Under-Specified (`source_specificity < 0.4`, complex scope):* Run a fast **Turn-0 Architect / Blueprint Crystallizer** step to write one unified `DESIGN_CONTRACT.md` before unlocking builders so makers never invent conflicting designs!
       * *Empirical Metric / Elusive Bug Target:* Route to **`iterative_refinement`** or **`Bounty Race`** with 1 continuous stateful spine + 3-Tier Brain `HANDOVER.md`.
  2. **Zero-Loss Verbatim Source-Document Pinning (`_runner/shared_context.py`):**
     * Automatically detect primary authority artifacts in the prompt or workspace (`*SPEC*.md`, `PRD*.md`, `RFC*.md`, `REQUIREMENTS*`, contract files, SQL/OpenAPI schemas, rubric docs, up to a configurable context budget e.g. `64 KB`, `0 = unlimited`).
     * Mount those authoritative texts **verbatim inside Radix Stratum 1** (prefilled once and shared via KV cache across every builder and verifier!)—and forbid planner/coordinator step briefs from paraphrasing away the source document (step packets cite exact section headings/clauses against the pinned verbatim text).
* **Verification Gate:** `test_v29_03_elastic_router_and_pinning.py` proves: (a) a cohesive 20-file service spec automatically selects `<= 4` sessions with 0 `@coordinator` turns and mounts the full 31 KB spec verbatim into Stratum 1; (b) a 24-document folder fans out to parallel map-reduce shards; and (c) an ambiguous 1-sentence product prompt runs Turn-0 Blueprint Crystallization before building.

---

## Wave 29.4 — Source-Obligation Adversarial Verifier & Architectural Cohesion Finisher
*Architectural Purpose: Make `/swarm` consistently deliver higher correctness and blind-rubric quality than `delegate_task` (`4.80–5.00` vs. `4.60`) by hunting the exact edge obligations single-pass coders miss—and polishing multi-builder deliverables into one unified voice.*

* **Pod Dispatch:** `@domain_engine_specialist` (`packages/plugin/_oracles/obligation_auditor.py`), `@runner_hooks_specialist` (`_runner/packets/judge.py`, `_runner/outer_loop.py`), `@bus_schema_specialist` (`_bus/verification.py`), `@blinded_wave_verifier` (`tests/test_v29_04_obligation_verifier.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Domain-General Source-Obligation Matrix & Adversarial Probe (`_oracles/obligation_auditor.py`, `judge.py`):**
     * Upgrade `@verifier` across code, DevOps, research, legal, and document tasks from *"re-run builder’s happy-path tests"* to **Source-Obligation Falsification**:
       1. **Obligation Extraction:** Deterministic + judge pass over the pinned verbatim prompt/spec extracting high-risk obligation classes:
          * *Precedence & Ordering Rules* ("check A before validating B");
          * *Initialization, Runtime & Storage Invariants* (DB pragmas, transaction isolation, env defaults, signal/shutdown handling);
          * *Negative Constraints & Security/Output Escaping* ("never emit substring X", tenant isolation, redaction);
          * *Concurrency & Idempotency Under Contention* (parallel requests/writes, duplicate keys);
          * *Quantitative, Citation & Completeness Rules* (table math matching prose, every required section/CLI flag present).
       2. **Adversarial Gap Testing:** Inside its detached candidate worktree (`VER-01`), `@verifier` audits which obligations lack direct assertions in the builder’s tests, **authors and runs an adversarial probe targeting those exact untested edges** (including real concurrent worker contention whenever shared state/DBs exist!), and returns `FAIL` with exact source-clause + `file:line` falsifiers on any violation!
  2. **Unified Cohesion & Operability Gate (`outer_loop.py`, `judge.py`):**
     * Include an explicit **Cohesion & Operability Checklist** in `@verifier` (and run a fast 1-turn Cohesion Finisher pass whenever `>= 2` builders contributed and style/doc seams appear): consistent architecture/naming across modules, clean error envelopes, zero dead/duplicated helpers, and `README`/CLI operability commands verified by actual execution.
* **Verification Gate:** `test_v29_04_obligation_verifier.py` tests `@verifier` against synthetic builds containing five subtle real-world classes of omissions (missing DB init invariant, inverted check ordering, unescaped forbidden substring in dynamic report output, broken `SIGTERM` shutdown, and race condition under concurrent writes)—proving `@verifier` catches all five!

---

## Wave 29.5 — Complete Deferred `v0.28.0` Live Runtime Hook Wiring & Documentation/Marketplace Polish
*Architectural Purpose: Wire every remaining "exported core without live hook" from `v0.28.0` (`docs/consultation/08-v28-completion.md` §7.2, §7.4, §9) into live runtime execution and bring Marketplace readiness to `35/36` (only external upstream PR merge remaining).*

* **Pod Dispatch:** `@runner_hooks_specialist` (`_runner/outer_loop.py`, `_hooks/{pre_llm.py,pre_tool.py,lifecycle.py,telemetry_budget.py}`), `@domain_engine_specialist` (`_stewards/dispatcher.py`, `_hygiene/repo_janitor.py`, `_devops/ssh_devbox.py`), `@surface_ui_specialist` (`dashboard/{plugin_api.py,routes_read.py}`, `packages/plugin/locales/*`), `@chore_integrator` (`scripts/verify_doc_truth.py`, `docs/architecture/01..06-*.md`, `docs/MARKETPLACE-CHECKLIST.md`), `@blinded_wave_verifier` (`tests/test_v29_05_live_hook_wiring.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Wire All Remaining `v28` Live Hooks (`08-v28-completion.md` §7.2):**
     * Wire `preflight_spend_shield` (`confirm_above_usd`) and proportional spawn/token envelopes into live `/swarm` scope launch (`28.14`);
     * Wire close-time `repo_janitor` sweep (`28.15`) and async post-close `@steward` `dispatcher` + `ctx.register_idle_task` (`28.16`) into live `scope_close` / `register(ctx)`;
     * Wire `_devops/ssh_devbox.py`, `_se/tdd_gate.py`, and `_spaces/wiki.py` update hooks cleanly into `outer_loop.py` / `scope_close` (`28.12`, `28.13`);
     * Mount standalone `POST /artifact/inline-edit` in `dashboard/plugin_api.py` (`28.20`), fix dashboard `room` mode `project_root` resolution (`28.6`), resolve the host-side `locales/*.yaml` key warning (`28.21`), and add a 1-line cold-chat discoverability hint when an un-armed message clearly asks to launch a multi-agent team without `/swarm` (`08-v28-completion.md` §9 Q6).
  2. **Close Marketplace Row #30 & Upgrade `verify_doc_truth.py` (`§7.4`, `§9 Q1`):**
     * Update `docs/architecture/01–06` with current `v0.29` module maps and `file:line` pointers so `docs/MARKETPLACE-CHECKLIST.md` Row #30 becomes `PASS` (`35/36 PASS`, leaving only Row #33 upstream catalog PR merge).
     * Extend `scripts/verify_doc_truth.py` so it fails if any wave row in `docs/v29/IMPLEMENTATION-LOG.md` or `docs/v29/README.md` still reads `in progress` / `not started` when the release tag exists, or if `CHANGELOG.md` claims tagging is still open on a tagged commit.
* **Verification Gate:** `test_v29_05_live_hook_wiring.py` exercises `preflight_spend_shield`, close-time `repo_janitor`, post-close `@steward` dispatch, `.swarm/wiki/` close updates, and `POST /artifact/inline-edit` through real `/swarm` + FastAPI endpoints without direct internal helper calls, and `verify_doc_truth.py` exits `0`.

---

## Wave 29.6 — Anti-Overfitting 4-Archetype Generalization Benchmark (`Harness-Delta Attribution` Gate) & `v0.29.0` Release
*Architectural Purpose: Prove with pre-registered, blind-judged, counterbalanced paired experiments (`Arm A: Normal Hermes / delegate_task` vs. `Arm B: Hermes Swarm v0.29.0`) across **four structurally distinct task archetypes** (including Held-Out tasks) that `v0.29.0` generalizes without overfitting.*

* **Pod Dispatch:** `@blinded_wave_verifier` (`packages/plugin/tests/swarmbench/`, `docs/v29/GENERALIZATION-BENCHMARK-PROTOCOL.md`, `docs/v29/GENERALIZATION-BENCHMARK-RESULTS.md`), `@chore_integrator` (lockstep `0.29.0`, `CHANGELOG.md`, `ARCHITECTURE.md`, `SUPPORT-MATRIX.md`, `MARKETPLACE-CHECKLIST.md`, `ROADMAP.md`, `docs/v29/plugin-catalog-entry.yaml`).
* **Step-by-Step Implementation Blueprint:**
  1. **Strict Experimental Hygiene (Preventing Every Deviation From Experiments 1 & 2):**
     * Validate every hidden acceptance suite to **100% twice on a reference implementation** before running either arm;
     * Gate runner completion/abort strictly on mechanical process + DB liveness (never early-stopping on a parent health-string misread);
     * Capture full `Wave 29.0` per-seat token attribution, total tool calls, `protocol_tool_calls`, and `CostResult` API-equivalent USD for both arms;
     * Blind (`X`/`Y`) and counterbalance arm execution order across **4 Task Archetypes** (with at least 1 **Held-Out** task per tuning cycle that prompts/routers were never tuned on):
       * **Archetype 1 — Cohesive Well-Specified Build (`LedgerLoop-123` + 1 Held-Out CLI/Protocol Spec):** Adds the 5 real edge-clause checks from Benchmark 2 §7.1 (`PRAGMA foreign_keys=ON`, S4b idempotency-before-range ordering, S13 dynamic `http://`/`src=` escaping, broken-chain `audit.data.head` determinism, and multi-writer concurrency).
         * *Win/Parity Target:* Swarm hits `123/123` (catching subtle spec obligations `delegate_task` misses), blind rubric **`>= Arm A`** (`>= 4.75`), wall-clock **`<= 1.15x Arm A`** (down from `1.84x`), and input+output tokens **`<= 1.45x Arm A`** (down from `3.03x`).
       * **Archetype 2 — Wide Independent Parallel Crunch (Held-Out 20-Document Contradiction & Quantitative Synthesis Dossier):**
         * *Win Target:* Elastic Router scales out parallel shards, completing **`>= 1.5x` faster** wall-clock than normal sequential/delegated execution with superior citation and arithmetic accuracy.
       * **Archetype 3 — Ambiguous 1-Paragraph Open-Ended Product Build (No Pre-Written Spec):**
         * *Win Target:* Turn-0 Blueprint Crystallization + cohesive build + obligation audit achieves higher functional acceptance and blind rubric score without 15-session fragmentation.
       * **Archetype 4 — Long-Horizon Stateful Multi-Bug / Iterative Performance Optimization:**
         * *Win Target:* `iterative_refinement` + 3-Tier Brain `HANDOVER.md` (`Ruled-Out Dead Ends`) resolves deep coupled bugs / climbs benchmark targets where un-checkpointed delegation stalls or regresses.
  2. **Zero-Drift `0.29.0` Release & Official Catalog Submission:**
     * Report all paired runs transparently (including any deviations or ties—zero cherry-picking!).
     * Bump all lockstep version carriers (`plugin.yaml`, `pyproject.toml`, `.hermes-package.json`, both `skills/*/SKILL.md` frontmatters, rebuilt `desktop/plugin.js`, Python fallbacks) to `0.29.0`, regenerate `docs/ARCHITECTURE.md` §2 inventory, verify all 8 CI jobs + `SwarmBench` + `doctor --ci` + `validate --install-deps` + `verify_doc_truth.py` exit `0` on the release commit, cut annotated tag `v0.29.0`, archive the sanitized tagged receipt, publish the GitHub Release, and submit the pinned 40-char SHA `plugin-catalog/hermes-swarm.yaml` PR to `NousResearch/hermes-agent`.

---

## Final `v0.29.0` Master Sign-Off Checklist (Every Box Must Be `[x]` or Explicitly Waived Before Tagging)

- [ ] **1. Per-Seat Cost & Protocol Forensics (`Wave 29.0`):** Exact per-seat tokens, `domain_tool_calls` vs. `protocol_tool_calls`, `resumption_idle_gap_s`, and `CostResult` USD equivalents recorded on every run.
- [ ] **2. Zero-Token Python Baton & Zero Runner Stalls (`Wave 29.1`):** Routine DAG transitions execute in Python (`0` intermediate `@coordinator` LLM turns); resumption retry queue, warm judge route re-resolution, and `stale_owner` fixes verified.
- [ ] **3. Silent Craftsman Workers (`Wave 29.2`):** Leaf builders execute with `0 hive_inbox` calls, `0 hive_task` calls, and `<= 1 hive_submit` call per step (with implicit turn-end auto-harvest).
- [ ] **4. Elastic Router & Verbatim Source Pinning (`Wave 29.3`):** Cohesive specs run in `<= 4` sessions with verbatim Stratum-1 spec pinning; decoupled multi-doc/multi-module tasks scale out wide automatically; fuzzy prompts crystallize a blueprint first.
- [ ] **5. Obligation-Matrix Falsifier & Cohesion (`Wave 29.4`):** `@verifier` extracts and tests explicit source edge-clauses (ordering, pragmas, escaping, concurrency, `SIGTERM`, prose math) and enforces unified multi-builder code/docs cohesion.
- [ ] **6. 100% Live `v28` Hook Wiring & `35/36` Marketplace Checklist (`Wave 29.5`):** `preflight_spend_shield`, close-time `repo_janitor`, post-close `@steward`, `.swarm/wiki/`, and `POST /artifact/inline-edit` all fire live; `docs/architecture/01–06` refreshed; `verify_doc_truth.py` checks wave-status completion.
- [ ] **7. Anti-Overfitting 4-Archetype Generalization Proof (`Wave 29.6`):** Paired blind-judged runs across Cohesive Spec, Wide Parallel Crunch, Fuzzy Build, and Long-Horizon Debug/Perf (including Held-Out tasks) prove `<= 1.45x` token overhead and `<= 1.15x` latency on cohesive specs while beating `delegate_task` on edge-clause correctness, quality, and wide/long-horizon tasks.
- [ ] **8. Clean `v0.29.0` Artifact:** All wave commits + release commit 8/8 CI-green; `doctor --ci` & `validate --install-deps` exit `0`; annotated `v0.29.0` tag, sanitized receipt, GitHub Release, and pinned `plugin-catalog/hermes-swarm.yaml` ready.