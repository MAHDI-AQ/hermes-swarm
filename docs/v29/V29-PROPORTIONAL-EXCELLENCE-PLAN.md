# Master Engineering & Orchestrator Execution Plan: `hermes-swarm v0.29.0`
**Primary-Led Proportional Orchestration, Zero-Ceremony Execution, Obligation-Falsifying Verification, Live `v0.28` Hook Completion & Anti-Overfitting Multi-Domain Generalization**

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
| **`@domain_engine_specialist`** | `packages/plugin/_protocols/*`, `_oracles/*`, `_se/*`, `_devops/*`, `_spaces/*`, `_stewards/*`, `_hygiene/*` | Workspace fact snapshot probe, verbatim source pinning, Obligation-Matrix Falsifier, Steward/Janitor live hooks. |
| **`@surface_ui_specialist`** | `packages/plugin/commands.py`, `dashboard/*`, `locales/*`, `packages/desktop/src/*`, `packages/desktop/build.mjs`, `skills/*` | `/swarm telemetry`, `POST /artifact/inline-edit`, Cockpit Seat/Overhead HUD, `Skills v2` updates. |
| **`@chore_integrator`** | `packages/desktop/plugin.js`, `scripts/*`, `docs/*`, `CHANGELOG.md`, `.github/workflows/ci.yml` | Rebuilds `plugin.js` (`node packages/desktop/build.mjs`), updates `verify_doc_truth.py`, refreshes dossiers, keeps `git status` clean. |
| **`@blinded_wave_verifier`** | Read-only candidate worktree inspection + `packages/plugin/tests/*`, `packages/desktop/tests/*` | Writes falsifiable E2E tests proving every writer has a live runtime reader, runs `pytest -n auto`, `surface.test.mjs`, and `browser_verify.mjs`. |

**Mandatory Per-Wave Exit Gate:** Push and record a green **8-job GitHub Actions CI run** at **every wave’s landing commit** in `docs/v29/IMPLEMENTATION-LOG.md` before starting the next wave.

### 0.3 Standing Anti-Overfitting & Architectural Laws (Non-Negotiable)
1. **The Anti-Overfitting Law (Zero Benchmark Hacks):**
   * **Never** hardcode task-specific heuristics, domain-narrow keyword checks (e.g., SQLite-only or HTML-only hacks), or rigid global spawn caps tuned specifically to `LedgerLoop` or `TaskFlow`.
   * Every routing, prompt, and verification mechanism in `v0.29` must be **Primary-led and domain-general**: `Primary` makes semantic topology/coordinator decisions from the goal plus factual workspace telemetry, Python supplies only fast factual facts and zero-token graph execution, and verification operates on explicit source obligations. No task-specific heuristics may be tuned to `LedgerLoop` or `TaskFlow`; all mechanisms must improve or hold steady across **all four orthogonal task archetypes** in `Wave 29.6` (including **Held-Out tasks** never used during development tuning).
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

## Wave 29.3 — `Primary`-Led Cognitive Topology Dispatch, Mid-Flight Escalation & Verbatim Source Pinning
*Architectural Purpose: Let `Primary` use its full LLM reasoning + conversation context to decide `topology`, `needs_coordinator`, custom role casting, and `pin_sources` at launch (eliminating brittle Python regex/float guessing across arbitrary domains), while Python supplies `<20 ms` workspace facts, mounts pinned specs verbatim in Radix Stratum 1, and drives execution.*

> **Architectural Correction (Supersedes `Wave 29.3` Python Heuristic Router):**
> Do **NOT** use Python float-threshold heuristics (`source_specificity >= 0.6`, `coupling_density >= 0.5`) or pre-LLM Python `estimate_profile` guesses in `commands.py:_fused_launch` to decide topology or whether `@coordinator` is needed. Python cannot understand arbitrary human prompts, domains, or languages—**`Primary` is the reasoning LLM initiating the swarm and MUST make the semantic topology & coordinator decision**, while Python provides fast factual workspace telemetry and zero-token graph execution.

* **Pod Dispatch:** `@runner_hooks_specialist` (`packages/plugin/commands.py`, `schemas.py`, `_tools/scope.py`, `_runner/{outer_loop.py,shared_context.py}`, `_runner/packets/primary.py`), `@domain_engine_specialist` (`packages/plugin/_protocols/workspace_probe.py`), `@blinded_wave_verifier` (`tests/test_v29_03_primary_cognitive_dispatch.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Route `/swarm <goal>` Through `Primary` With `< 20 ms` Factual Workspace Telemetry (`commands.py`, `_protocols/workspace_probe.py`):**
     * Stop `commands.py:_fused_launch` from blindly guessing a profile in Python and spawning `@coordinator` before `Primary` reasons about `<goal>`.
     * Instead, compute a fast (`< 20 ms`), zero-LLM **Workspace Fact Snapshot** (`workspace_probe.py`): file/directory counts, top-level subpackages, git/dirty state, detected spec/schema/doc candidates (`*SPEC*.md`, `PRD*.md`, `RFC*.md`, `README.md`, OpenAPI/SQL schemas with byte sizes), and any user-pinned preferences in `.swarm/project.yaml` or CLI `--mode` / `--workflow` flags.
     * Arm the session and deliver `<goal>` + `<workspace_facts>` to **`Primary`** so `Primary` initiates execution via one structured `hive_scope(action='launch', ...)` call on Turn 1. *(Exception: if the user explicitly invoked a deterministic zero-planning command like `/swarm split` or `/swarm --workflow <file.yaml>`, honor that explicit workflow directly.)*
  2. **Structured Launch Contract on `hive_scope(action='launch')` (`schemas.py`, `_tools/scope.py`, `_runner/packets/primary.py`):**
     * Equip `hive_scope(action='launch')` with clean, explicit architectural parameters decided by `Primary` (honoring any hard user override from `.swarm/project.yaml` or `--mode`):
       * **`needs_coordinator: bool`:**
         * `False` *(Lean Direct Graph)* — Chosen by `Primary` whenever the blueprint/steps can be stated cleanly upfront (e.g., cohesive single-service spec, focused feature/bugfix, pair `Builder → Verifier`, `parallel` map-reduce shards, `council`/`delphi`, or `iterative_refinement`). `Primary` passes `steps=[...]` directly into `hive_scope(launch)`, and **Python’s Baton Engine (`Wave 29.1`) drives the entire DAG from Builder → Verifier → Merge → Close with `0` `@coordinator` LLM turns!**
         * `True` *(Managed Multi-Workstream / Discovery Swarm)* — Chosen by `Primary` when the project spans multiple coupled subsystems needing cross-team contract negotiation, multi-round campaigns, or open-ended discovery where Wave 2 cannot be planned until Wave 1 returns. Spawns `@coordinator` (while Python Baton still handles routine green-light step handoffs).
       * **`topology: str`:** Any of the 12 canonical topologies (`p4_ring`, `generator_critic`, `sequential`, `parallel`, `pyramid`, `iterative_refinement`, `handoff`, `group_chat`, `magentic`, `blackboard`, `router`, `hitl`).
       * **`pin_sources: list[str]`:** Exact workspace files (e.g., `["LEDGERLOOP-SPEC.md"]`, schemas, contracts) and/or prompt sections that must never be summarized away.
       * **`steps: list[dict]`:** Initial DAG steps (`role`, `persona`, `objective`, `paths`, `spec_sections`, `depends_on_indices`, `evidence_cmd`) when `needs_coordinator=False` (limiting cohesive single-island builds to `1–2` builders + `1` independent obligation verifier to preserve `5/5` architectural & doc unity).
     * Give `Primary` (`_runner/packets/primary.py` & `skills/swarm/SKILL.md`) a crisp 10-line decision rubric teaching **when to set `needs_coordinator=False` vs. `True`** and how to size builder count to artifact coupling rather than over-sharding.
  3. **Zero-Loss Verbatim Source Pinning in Radix Stratum 1 (`_runner/shared_context.py`):**
     * Mount every file listed in `pin_sources` (plus any auto-detected referenced spec file within context budget, configurable, `0 = unlimited`) **verbatim inside Radix Stratum 1**—prefilled once and shared across all builders and verifiers via KV cache—so neither `Primary` nor `@coordinator` ever plays lossy "telephone" with detailed user requirements.
  4. **Mid-Flight Trajectory Promotion Safety Net (`_runner/outer_loop.py`):**
     * If `Primary` launched with `needs_coordinator=False` and execution hits unexpected structural friction—(a) a builder posts `kind='blocker'` requesting architectural decomposition, (b) parallel builders hit a cross-slice merge/contract conflict, or (c) `@verifier` fails a step twice on structural design issues—Python automatically wakes `Primary` (headless arbitration/replan turn) or promotes the scope by spawning `@coordinator` mid-flight with the current `NOTES.md` and blocker state!
* **Verification Gate:** `test_v29_03_primary_cognitive_dispatch.py` proves: (a) `/swarm <goal>` hands `<goal>` + `<20 ms workspace_facts>` to `Primary` instead of Python blindly spawning `@coordinator`; (b) `Primary` calling `hive_scope(launch, needs_coordinator=False, pin_sources=[...], steps=[...])` executes the full `Builder → Obligation Verifier → Close` pipeline via Python Baton with **0 `@coordinator` spawns** and verbatim Stratum-1 spec mounting; (c) `needs_coordinator=True` spawns `@coordinator` for multi-workstream orchestration; and (d) a structural `blocker` inside a `needs_coordinator=False` run cleanly promotes/replans mid-flight.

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
         * *Win Target:* Primary-led topology dispatch scales out parallel shards, completing **`>= 1.5x` faster** wall-clock than normal sequential/delegated execution with superior citation and arithmetic accuracy.
       * **Archetype 3 — Ambiguous 1-Paragraph Open-Ended Product Build (No Pre-Written Spec):**
         * *Win Target:* Primary-led blueprint crystallization (chosen by `Primary` from the unstructured prompt, not Python heuristics) + cohesive build + obligation audit achieves higher functional acceptance and blind rubric score without 15-session fragmentation.
       * **Archetype 4 — Long-Horizon Stateful Multi-Bug / Iterative Performance Optimization:**
         * *Win Target:* `iterative_refinement` + 3-Tier Brain `HANDOVER.md` (`Ruled-Out Dead Ends`) resolves deep coupled bugs / climbs benchmark targets where un-checkpointed delegation stalls or regresses.
  2. **Zero-Drift `0.29.0` Release & Official Catalog Submission:**
     * Report all paired runs transparently (including any deviations or ties—zero cherry-picking!).
     * Bump all lockstep version carriers (`plugin.yaml`, `pyproject.toml`, `.hermes-package.json`, both `skills/*/SKILL.md` frontmatters, rebuilt `desktop/plugin.js`, Python fallbacks) to `0.29.0`, regenerate `docs/ARCHITECTURE.md` §2 inventory, verify all 8 CI jobs + `SwarmBench` + `doctor --ci` + `validate --install-deps` + `verify_doc_truth.py` exit `0` on the release commit, cut annotated tag `v0.29.0`, archive the sanitized tagged receipt, publish the GitHub Release, and submit the pinned 40-char SHA `plugin-catalog/hermes-swarm.yaml` PR to `NousResearch/hermes-agent`.

**Post-run outcome (recorded at release):** waves 29.0–29.5 landed green; Wave 29.6 prepared the `0.29.0` artifact and ran the pre-registered benchmark, which produced **no valid paired evidence** and is **WAIVED (not passed)** — see [`GENERALIZATION-BENCHMARK-RESULTS.md`](GENERALIZATION-BENCHMARK-RESULTS.md) and [`COMPLETION-REPORT.md`](COMPLETION-REPORT.md).

---

## Final `v0.29.0` Master Sign-Off Checklist (Every Box Must Be `[x]` or Explicitly Waived Before Tagging)

- [x] **1. Per-Seat Cost & Protocol Forensics (`Wave 29.0`):** **MET** — `_bus/finops_forensics.py` records per-seat tokens, `domain_tool_calls` vs. `protocol_tool_calls` + `protocol_rejections_count`, `wall_active_s` vs. `resumption_idle_gap_s`, `orchestration_overhead_ratio` and `CostResult`-based `estimated_api_equiv_usd` alongside `reported_cost_usd`; `/swarm telemetry` and Cockpit HUD expose it (`test_v29_00_forensics_profiler.py`, CI `50202550332` at `bb3eacb`).
- [x] **2. Zero-Token Python Baton & Zero Runner Stalls (`Wave 29.1`):** **MET** — `_runner/outer_loop.py` executes routine DAG transitions in Python with zero intermediate `@coordinator` LLM turns; `_runner/wake_steer.py` retry queue, `_runner/child_turn.py` route re-resolution, `_tools/submit.py` alias-chain/`stale_owner`, and watchdog timeout bounds verified (`test_v29_01_python_baton_and_runner.py`, CI `50217501502` at `c02192f`).
- [x] **3. Silent Craftsman Workers (`Wave 29.2`):** **MET** — push-only leaf context/schemas (no `hive_inbox`/`hive_task` polling), one-shot `hive_submit` with auto-inferred files/checklist flip/in-submit evidence, and implicit turn-end auto-harvest (`test_v29_02_silent_craftsman.py`, CI `50241494262` at `6369f9c`).
- [x] **4. Primary-Led Topology Dispatch & Verbatim Source Pinning (`Wave 29.3`):** **MET** — `/swarm` hands goal + `<20 ms` zero-LLM workspace facts to `Primary`; `hive_scope(action='launch')` accepts `needs_coordinator`, `topology`, `steps`, `pin_sources`; pinned sources mount verbatim in Radix Stratum 1; structural blockers promote/replan mid-flight; decision rubric sits in the `swarm` skill (`test_v29_03_primary_cognitive_dispatch.py`, CI `50269433147` at `68b8cb3`).
- [x] **5. Obligation-Matrix Falsifier & Cohesion (`Wave 29.4`):** **MET** — `_oracles/obligation_auditor.py` and `_bus/verification.py` falsify explicit source edge-clauses as a close blocker; `@verifier` gets a compact falsification matrix and multi-builder cohesion checklist within the ≥90% radix shared-prefix budget (`test_v29_04_obligation_verifier.py`, CI `50275786784` at `49f9c48`).
- [x] **6. 100% Live `v28` Hook Wiring & `35/36` Marketplace Checklist (`Wave 29.5`):** **MET** — `_hooks/live_wiring.py` fires launch `preflight_spend_shield`, close-time `repo_janitor`, `.swarm/wiki/` updates, TDD tamper check, SSH devbox report and async post-close `@steward`; dashboard mounts `POST /artifact/inline-edit` and resolves room-mode `project_root`; locale catalogs/cold-chat hint wired; `docs/architecture/01–06` refreshed for v0.29; `verify_doc_truth.py` checks wave-status and CHANGELOG tagging; checklist **35/36 PASS** (`test_v29_05_live_hook_wiring.py`, CI `50286930485` at `3bd1258`).
- [x] **7. Anti-Overfitting 4-Archetype Generalization Proof (`Wave 29.6`):** **WAIVED — NOT PASSED (UNMET).** All five instruments were frozen and reference-validated, and paired attempts were executed, but **no valid complete Arm A / Arm B pair exists**, no judge was engaged, and **H1–H4 are not confirmed**. Corrected reruns were incomplete/invalid and stopped with labs removed; harness/validator bugs and every attempt outcome are recorded in [`GENERALIZATION-BENCHMARK-RESULTS.md`](GENERALIZATION-BENCHMARK-RESULTS.md). The `0.29.0` release ships with this gap explicitly disclosed; no benchmark-result claim is made.
- [x] **8. Clean `v0.29.0` Artifact:** **MET for the release artifact; external catalog PR open as marketplace residual (row 33).** Waves `29.0`–`29.5` each have their own pushed 8/8 green CI run and release commit R1 is 8/8 green with annotated tag `v0.29.0`, published non-draft GitHub Release, `verify_doc_truth.py` OK, and host doctor/validate in CI; `docs/v29/plugin-catalog-entry.yaml` is pinned to R1's full 40-hex SHA at R2. No catalog submission PR has been opened to `NousResearch/hermes-agent`, so marketplace row 33 remains `UNVERIFIED` (35/36).