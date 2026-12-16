# Master Engineering & Orchestrator Execution Plan: `hermes-swarm v28.0`
**`v27` Residual Closure, Official Hermes Plugin SDK Foundation, Long-Horizon 3-Tier File Brain, All-12 Industry Orchestration Topologies, Radix Cross-Agent KV-Prefix Engineering, `SkillsBench` L3 Discipline, All-Worlds Workflows, Direct-SSH & CI/DevOps, AX v2, Memory Immune System, Steward RSI & Official Hermes Marketplace Readiness**

---

## 0. Master Orchestrator Playbook, Subagent Dispatch & Non-Negotiable Engineering Laws

### 0.1 How the Orchestrator Agent Must Execute This Master Plan
Execute this specification as a **parallel wave-pod programme (Wave 28.0 → Wave 28.23)**: independent waves run concurrently in isolated git worktrees/branches with disjoint file territories, while waves that share a hot file serialize on that file's single owner. **Never** combine multiple waves into one giant unverified commit, and **never** leave a wave’s landing commit without its own pushed green CI run; a wave’s row is `done` only when its own commit and CI evidence exist. Integrate branches in dependency order.

Inside every wave, operate in **Orchestrator Mode** following this mandatory 5-stage loop:

1. **Stage 1 — Pre-Wave Scout (`@briefer` / `@architect`):**
   * Read the exact files named in the wave’s territory before making edits. Verify live line numbers, function signatures, `store_schema.py` DDL, and existing `v25–v27` tests so you extend existing primitives cleanly rather than introducing duplicate copies or regressions.
2. **Stage 2 — Parallel Specialist Pod Dispatch (Disjoint File Claims):**
   * Partition implementation across non-overlapping specialist subagents matched to the codebase’s domain architecture so parallel git worktrees merge cleanly with zero file clobbering:

| Specialist Subagent | Disjoint Codebase Territory (Owned Paths) | Primary Engineering Responsibility |
|---|---|---|
| **`@bus_schema_specialist`** | `packages/plugin/store_schema.py`, `packages/plugin/_bus/*`, `packages/plugin/playbooks.py` | Additive SQLite schema migrations (only when DDL changes), `BEGIN IMMEDIATE` CAS transactions, lineage/workspace locks, archive capsules, verification & review gates. |
| **`@runner_hooks_specialist`** | `packages/plugin/plugin.yaml`, `packages/plugin/pyproject.toml`, `packages/plugin/__init__.py`, `packages/plugin/schemas.py`, `_runner/*`, `_hooks/*`, `_guard/*`, `_watchdog/*`, `_hub/*`, `_policies/*` | Manifest v2, `tool_request` middleware, hooks, `ctx.register_session_env`, Radix 3-strata packet composers, goal recitation, wake coalescing, watchdog sweeps, spin detection. |
| **`@domain_engine_specialist`** | Dedicated domain subpackages under `packages/plugin/`: `_host/`, `_spaces/`, `_brain/`, `_protocols/`, `_se/`, `_devops/`, `_oracles/`, `_stewards/`, `_hygiene/` | Hermes SDK & companion bridges (`quota`, `advanced-delegation`), `.swarm/` spaces, 3-tier file brain & fold-up engine, 12 orchestration modes, SSH devbox & DevOps guards, stdlib document auditors, hygiene doctor, 6 RSI stewards. |
| **`@surface_ui_specialist`** | `packages/plugin/commands.py`, `packages/plugin/dashboard/*`, `packages/plugin/locales/*`, `packages/desktop/src/*`, `packages/desktop/build.mjs`, `packages/plugin/skills/*`, `packages/plugin/packs/*` | `/swarm` & `hermes swarm` CLI commands, FastAPI/RPC endpoints, standalone `GET /ui`, Desktop React/JS views, `en`+`ar` RTL language packs, `Skills v2` (`L3` standard), `.swarmpack` blueprints. |
| **`@chore_integrator`** | `packages/desktop/plugin.js` (generated), `scripts/*`, `docs/*`, `CHANGELOG.md`, `.github/workflows/ci.yml` | Rebuilds `plugin.js` via `node packages/desktop/build.mjs`, syncs `_policies/feature_catalog.py`, runs formatters, sweeps untracked repo litter, runs `verify_doc_truth.py`, `hermes plugins doctor --ci`, and `hermes plugins validate`. |
| **`@blinded_wave_verifier`** | Read-only inspection + `packages/plugin/tests/*`, `packages/desktop/tests/*` | Writes falsifiable E2E tests in an isolated candidate worktree proving **every new writer has a live runtime reader**, runs `pytest packages/plugin/tests -n auto -q`, `surface.test.mjs`, and `browser_verify.mjs`. |

3. **Stage 3 — Post-Wave `@chore` Hygiene & Bundle Rebuild:**
   * Whenever any file under `packages/desktop/src/` or `plugin.yaml` changes, rebuild `packages/desktop/plugin.js` (`node packages/desktop/build.mjs`) and verify `node --check` passes and `git status --porcelain` has zero untracked scratch litter.
4. **Stage 4 — Blinded Combined-Tree Verification:**
   * `@blinded_wave_verifier` must test the **integrated** tree (`swarm/<scope>/integrate` before `project_root` advances), running both the wave’s new `test_v28_NN_*.py` file and full `pytest packages/plugin/tests -n auto -q`, `surface.test.mjs`, and `browser_verify.mjs`.
5. **Stage 5 — Wave Commit, Push & Recorded CI Receipt:**
   * Commit cleanly (`feat(v28.N): <summary>`), push so GitHub Actions measures **that exact wave commit SHA** (eliminating unmeasured wave commits), and record the CI run ID + counts in `docs/v28/IMPLEMENTATION-LOG.md` before starting `Wave 28.(N+1)`.

---

### 0.2 Ten Non-Negotiable Architectural & Marketplace Laws
1. **NO Line-of-Code Quotas & NO Artificial File Splitting:**
   * The v24 `<= 1,100` L file ceiling was retracted in `v27` and **stays permanently retracted**. There is **no** module line cap and **no** total-LOC reduction quota. **Never** chop cohesive working modules (`pre_tool.py`, `scope_lifecycle.py`, `capacity.py`, `shell_lex.py`, `routes_read.py`) into fragmented sub-files glued together by circular-import shims or proxy facades. Create new modules only for cohesive new subsystems explicitly named in this plan, and extract shared helpers *only* when duplicate copies cause behavioral divergence.
2. **NO Arbitrary Hard Limits (`0 = unlimited` Everywhere):**
   * Every numeric ceiling or soft target across `v28` (`recitation_interval_calls`, `repeat_error_threshold`, `pinned_soft_lines`, `north_star_soft_lines`, `handover_max_entries`, `huddle_max_turns`, `max_polish_rounds`, `max_auto_skills`, `max_cost_usd`, `max_tokens`, `patience_rounds`, `log_spill_threshold_chars`) **must** pass through `path_utils.clamp_nonneg_int(..., allow_zero_unlimited=True)` / `clamp_nonneg_float(..., allow_zero_unlimited=True)` so **`0` disables the ceiling completely**.
   * **Zero Command-Count Penalties on Productive SSH / Server Work:** Never block, throttle, or nag on consecutive `ssh`, `scp`, `docker`, compiler, or benchmark commands by count! Engineers running 100+ consecutive distinct SSH commands on remote Linux/GPU devboxes must experience **zero warnings and zero blocks**. Only intervene on **identical-command + identical-error zero-progress spin**.
3. **Single-User Sovereign Power Tool (Zero Gimmicks, Zero Multiplayer Bloat):**
   * `hermes-swarm` is a single-user orchestration engine—not Jira, Notion, or multiplayer Google Docs. Never add multi-human co-editing CRDTs, guest tunnel invites, fake gambling wallets, podcast radio players, 2D drag-and-drop whiteboards, GPU VRAM `ollama ps` drivers, pixel-SSIM computer vision, `ffmpeg` video editors, persistent background LSP daemons, or embedded DuckDB BI databases.
4. **Core Engine in Python, Domain Intelligence in Editable `.swarm/` Files:**
   * Build universal execution primitives in Python (3-Tier File Brain, 12 Orchestration Topologies, Radix 3-Strata Packets, Dynamic Role Casting over 5 safe skeletons, Blind Commit-Before-Read rounds, 4 Verification Postures, Outbox staging). Express domain workflows (`tdd`, `ssh-devbox-loop`, `council`, `delphi`, `takes`, `crunch`, `sre-incident`, `fix-ci`, etc.), custom personas, and rubrics as clean, human-readable `.swarm/` YAML/Markdown files editable by the user or their Primary agent.
5. **Official Hermes Plugin SDK First (Catalog Rules 6, 8, 9, 11 & 12):**
   * Always consume Hermes’s documented `Public plugin API` (`hermes_cli/data/plugin_api.json`): `plugins.plugin_storage.{plugin_data_dir,plugin_db}`, `plugins.plugin_utils.{lazy_singleton,SingletonSlot}`, `hermes_yaml.{safe_load,safe_dump}`, `hermes_cli.config.load_config_readonly`, `hermes_cli.config_effective.load_root_config`, `agent.runtime_cwd.resolve_agent_cwd`, `gateway.session_context.get_session_env`, `agent.file_safety.{get_read_block_error,get_write_denied_error,is_write_denied}`, `ctx.redact_text(..., force=True)`, `hermes_time.deadline_clock`, `persistence_assembly.open_persistence_reader`, `ctx.llm`, `ctx.subagent_lifecycle`, `agent.acp_client`, `ctx.register_middleware`, `ctx.register_session_env`, `ctx.register_skill`, `ctx.ask_choice`, `ctx.register_rpc`, `ctx.emit_to_session`, `ctx.request_client`, `ctx.register_idle_task`, `ctx.register_automation_blueprint`, `ctx.register_slack_action_handler`, and `ctx.register_platform_handler`.
   * **Catalog Rule 9:** Zero runtime monkeypatching of `AIAgent`, Hermes core modules, `sys.modules`, or `subprocess.Popen.__init__`.
   * **Catalog Rule 11:** Never read `.env`, `auth.json`, or `~/.codex/auth.json` directly; use `agent.secret_scope.get_secret` and `credentialed_provider_request`.
   * **Catalog Rule 8:** Zero `eval` / `new Function` and zero host `[data-slot]` DOM scraping in `packages/desktop/src/*.js`.
6. **Tool Handler, Callback & Session-Identity Contracts:**
   * Every tool handler must follow `def handler(args: dict, **kwargs) -> str`, catch all exceptions internally, and **always return a valid JSON string**.
   * Every hook, slash command, middleware, and RPC callback must accept `**kwargs`.
   * Key conversation-persistent room bindings on `conversation_id` (falling back to `session_id` only when `conversation_id` is empty) so rotating context compactions never orphan an open swarm.
   * Never access `ctx._cli_ref` (`None` in gateway, `hermes chat -q`, and kanban workers); always use `ctx.profile_name` and `ctx.dispatch_tool`.
7. **9 Public `hive_*` Tools & Truthful Additive Storage/API Compatibility:**
   * Keep `PUBLIC_HIVE_TOOL_NAMES` at **exactly 9 tools** (`hive_scope`, `hive_spawn`, `hive_post`, `hive_inbox`, `hive_memory`, `hive_artifact`, `hive_task`, `hive_review`, `hive_submit`), 100% disjoint from `antigravity-hermes-bridge`’s 7 `swarm_*` tools.
   * **The `v27.0.0` baseline shipped schema v9 and `LINEAGE_SCHEMA_VERSION = 2`** (`store_schema.py` was unchanged in v27); the live tree is now `SCHEMA_VERSION = 12` after Waves 28.10/28.16 (v11 in Wave 28.8, v10 in Wave 28.7). Bump only when a `v28` wave adds actual SQLite tables/columns—never claim a schema bump in docs or tag messages unless `store_schema.py` changed. Keep `Board API v3` (`"v": 3`) strictly additive.
8. **Board Visual Identity Preservation:**
   * Keep 100% of the native Hermes Swarm Cockpit `Board` design language (`08-board.js` structured `BoardCard` layout, `--ui-*` host tokens, clean technical/editorial typography). Never reskin the Board into consumer messenger speech bubbles and never use consumer chat-app names anywhere in code, filenames, skills, prompts, or UI strings.
9. **Zero Write-Only Plumbing (The E2E Law):**
   * Every table column, `.swarm/` file, config key, message kind, CLI command, and UI control must have both a live writer and a live runtime reader tested end-to-end.
10. **Core Verification Independence:**
    * Preserve `verdict_record` independence (author ≠ judge, owner ≠ judge, read-only judges running inside a detached candidate/integrate worktree per `v27` `VER-01` + combined-tree verification per `VER-02`), human-only `needs_you` escalation minting, `?mode=ro` read endpoints, and close-as-a-gate semantics.

---

### 0.3 Existing `v27.0.0` Baseline Modules — Extend In Place, Never Duplicate!
`v27.0.0` (`5aad76d`) already created and verified the following modules, UI wrappers, and CI jobs. Every `v28` wave **must extend these existing implementations** rather than creating competing duplicates:
* **Host Adapter Seam:** `packages/plugin/_runner/host_adapter.py` (5 declared seams: `ChildRunner`, `SessionPersistence`, `ToolRegistry`, `DaemonExecutor`, `EventSink`) → extend directly in `Waves 28.1–28.2`.
* **Workflow Catalogue & `.swarm/workflows/*.yaml` Override Loader:** Shipped in `v27` Wave 3.4B (`TOPO-10`: `tdd`, `bugfix-fast`, `security-audit`, `map-reduce`, `race-best-of-3`, `research-brief`) → extend this exact catalogue and loader in `Waves 28.9–28.12`.
* **Cold-Chat Eager Door, Pack Oracles & Visual Renderer:** `EAGER_HIVE_TOOL_NAMES = ("hive_scope",)` and `_cold_boot_has_bus_state` in `packages/plugin/__init__.py`; `oracle_specs` in `domain_packs.py`; `run_pack_checks` in `_oracles/builtins.py`; and `packages/plugin/_oracles/visual.py`.
* **Port Leases:** `lane_port_lease` and `release_scope_port_leases` (`SWARM_PORT`, `SWARM_PORT_EXTRA`, `SWARM_DEV_URL`) in `packages/plugin/_tools/common.py`.
* **Desktop IIFE Bundler & Resilience/Settings Modules (29 ES modules):** `packages/desktop/build.mjs` already wraps each module in an IIFE, and `00-notify.js`, `00-rtl.js`, `11b-resilience.js` (per-tab/canvas `ErrorBoundary`), and `13b-settings.js` already ship → extend them in place in `Waves 28.20–28.21`.
* **CI & Receipt Privacy Redactor:** `.github/workflows/ci.yml` already runs `desktop-browser` (`browser_verify.mjs`) and `check_tool_namespaces.py`, and `packages/plugin/tests/swarmbench/redact.py` already performs shape-based privacy redaction on receipts → reuse `redact.py` for all `v28` receipts.

---

## Wave 28.0 — `v27.0.0` Residual Closure, Local Python 3.14 / Test-Harness Cleanup & CI Truth Gates
*Architectural Purpose: Close every named deferral, half-wired edge, local Python 3.14 test flake, and doc-truth gap recorded in the `v27.0.0` completion audit (`docs/consultation/07-v27-completion.md`) so `Waves 28.1–28.23` build on a 100% flake-free, zero-debt foundation.*

* **Pod Dispatch:** `@runner_hooks_specialist` (`_runner/{child_turn.py,wake_steer.py,cancel_steer.py}`, `_hooks/{opt_in.py,post_tool.py,telemetry_budget.py}`, `_tools/{common.py,submit.py}`), `@bus_schema_specialist` (`_bus/verification.py`), `@chore_integrator` (`.github/workflows/ci.yml`, `scripts/verify_doc_truth.py`, `docs/ARCHITECTURE.md`, `docs/v27/IMPLEMENTATION-LOG.md`), `@blinded_wave_verifier` (`tests/test_v25_ops_recovery.py`, `tests/test_v11_ade.py`, `tests/test_v25_api_residuals.py`, `tests/fixtures/antigravity_bridge_plugin.yaml`, `tests/test_v28_00_v27_residuals.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Wire the 5 Deferred `v27` Turn-Loop & Daemon-Reaping Items:**
     * **`MOD-05` Live Caller (`_runner/child_turn.py`):** Wire `_runner/hermes_bridge.py`’s already-shipped `context_overflow_recovery` classifier into `child_turn.py`’s exception handler so `ContextWindowExceeded` triggers compaction / `reshape_step_for_failure` without burning `step.attempt`.
     * **`FRIC-04` Shared Turn-Nudge Key (`_tools/submit.py`, `_hooks/post_tool.py`):** Have `hive_submit` mark `_nudged_turn_check_and_mark` on evidence rejection so `_on_pre_verify` never double-nags the worker in the same turn.
     * **`FRIC-03` Edit-Aware Entropy Reset (`_hooks/telemetry_budget.py`):** Reset/decay the `(session_id, tool_name, args_hash)` circuit-breaker failure streak whenever an intervening workspace write/patch succeeds in that session, preventing false blocks during legitimate `edit → pytest → edit → pytest` TDD loops.
     * **`FRIC-05` Natural Opt-In Corpus (`_hooks/opt_in.py`):** Widen `_OPT_IN_LAUNCH_RE` for natural agentic phrasings (`"spawn/assemble/get/have a swarm"`, `"swarm of <roles>"`, `"put a team of agents on"`) while excluding hyphenated package identifiers (`swarm-js`, `swarm-*`), pinned by a 30-phrase positive/negative corpus test.
     * **`FRIC-07` Cross-Sender Coordinator Wake Coalescing (`_runner/wake_steer.py`):** Coalesce multi-worker completion wakes to `@coordinator` keyed on `(scope_id, resolved_target)` over a `1.5s` quiet batch window while strictly preserving `CTX-05`’s priority-directive watermark rule.
     * **`TOOL-06` Second Half — Dev-Server Daemon Reaping (`_tools/common.py`, `_runner/cancel_steer.py`):** On step completion/retire and scope close, deterministically terminate lingering background dev-server processes holding the lane’s leased `SWARM_PORT` / `SWARM_PORT_EXTRA` (or carrying `SWARM_LANE_ID` / `SWARM_DEV_URL`) before releasing the port lease.
  2. **Wire Missing `OBS-09` Metrics & `step_qa_gate` Substitution Counter:**
     * Add real write sites for `time_to_first_edit_ms` (first workspace mutation timestamp minus step `started_ts` in `_hooks/post_tool.py`) and `wasted_turn_ratio` (`(gate_blocks + submit_rejections) / max(1, total_turns)`), and increment `evidence_substituted_by_verdict` in `scope_metrics_json` whenever `step_qa_gate` (`_bus/verification.py`) passes via independent judge verdict without exit-0 command evidence.
  3. **Fix All Local Python 3.14 & Windows Test-Harness Landmines:**
     * In `tests/test_v25_ops_recovery.py` (`candidate_tree`), pass `ignore=shutil.ignore_patterns("pytest-of-*", "swarmbench-run-*", ".git", "__pycache__", ".venv*")` to `shutil.copytree` so running `pytest` without `--basetemp` never recurses infinitely into its own temp directory.
     * In `tests/test_v11_ade.py`, replace `threading.Timer._is_stopped` (removed in CPython 3.14) with public `not timer.is_alive()` / `timer.finished.is_set()`.
     * Resolve the 2 local Windows `?viewer=` SSE stream-close hangs in `test_v25_api_residuals.py` (`test_api06_events_*`) and the 5 local order-dependent gate/security fixture leaks so **full `pytest` passes 100% green locally on Python 3.11–3.14 without `--deselect` or `--basetemp` workarounds**. Add a Python `3.13`/`3.14` leg + `v28-*` branch push trigger to `.github/workflows/ci.yml`.
  4. **Eliminate the CI Namespace `SKIP` & Add Automated Doc-Truth Gates (`scripts/verify_doc_truth.py`, `.github/workflows/ci.yml`):**
     * Commit a static 12-line fixture `packages/plugin/tests/fixtures/antigravity_bridge_plugin.yaml` listing the 7 `swarm_*` tool names and pass `--theirs` in `.github/workflows/ci.yml` so `check_tool_namespaces.py` executes a real `9 + 7, 0 collisions` check on Windows, macOS, and Linux instead of printing `SKIP`.
     * Add `scripts/verify_doc_truth.py` to CI’s `docs` job asserting: (a) every `SCHEMA_VERSION` / `LINEAGE_SCHEMA_VERSION` claimed in `docs/` or `README.md` equals `store_schema.py`; (b) no live doc claims a `vX.Y.Z` tag "does not exist" when `git tag -l vX.Y.Z` lists it (and clean up the stale top paragraph of `docs/v27/IMPLEMENTATION-LOG.md`); and (c) regenerate `docs/ARCHITECTURE.md` §2’s module/LOC/table inventory from the live tree stamped with the measured SHA.
* **Verification Gate:** `test_v28_00_v27_residuals.py` passes; full local `pytest packages/plugin/tests -n auto -q` exits `0` on Python 3.11 and 3.14 with **zero `--deselect` and zero `--basetemp` flags**; CI `check_tool_namespaces.py` prints `OK disjoint` (never `SKIP`); and `scripts/verify_doc_truth.py` exits `0`.

---

## Wave 28.1 — Official Hermes Plugin SDK & Marketplace Foundation
*Architectural Purpose: Replace legacy private-core assumptions, raw `import yaml`, raw `state.db` SQL, `os.getcwd()`, and `Popen` monkeypatches with Hermes’s official public plugin SDK (`hermes_cli/data/plugin_api.json`) so every subsequent wave is 100% future-proof and Catalog-valid.*

* **Pod Dispatch:** `@runner_hooks_specialist` (`plugin.yaml`, `pyproject.toml`, `__init__.py`, `_hooks/*`, `_runner/{host_adapter.py,proc_tree.py}`), `@domain_engine_specialist` (`packages/plugin/_host/sdk_compat.py`), `@surface_ui_specialist` (`dashboard/routes_read.py`, `_board/telemetry_shared.py`, `commands.py`), `@blinded_wave_verifier` (`test_v28_01_sdk_foundation.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Manifest v2, Unified Package Layout & `pyproject.toml` (`plugin.yaml`, `pyproject.toml`):**
     * Upgrade `packages/plugin/plugin.yaml` to `manifest_version: 2`, `api_version: 1`, `license: MIT`, `homepage`, `tags: [orchestration, multi-agent, swarm, verification, workflows]`, complete `provides_tools` (all 9 `hive_*` tools), complete `provides_hooks`, `provides_locales` (`en`, `ar` with `rtl: true`), optional `capabilities` (`llm.side_question`, `llm.session_fork`, `gateway.platform_actions` — probed via `ctx.has_capability(...)` with clean fallback when ungranted!), `config_keys: [delegation.backends]`, and advisory load-order `requires_plugins: [{id: quota}, {id: advanced-delegation}]`.
     * Ensure `packages/desktop/build.mjs` syncs `desktop/plugin.js` into the unified plugin directory layout so `hermes plugins doctor` stale-bundle detection and `hermes plugins install` work natively alongside `scripts/install.py`.
     * Replace `import yaml` across runtime plugin files with `from hermes_yaml import safe_load, safe_dump` (stock Hermes does not ship PyYAML!) and host config reads with `from hermes_cli.config import load_config_readonly`. Use `ctx.get_config` / `ctx.set_config` for plugin settings and `ctx.state` for `< 10 MiB` cursors. Create `packages/plugin/pyproject.toml` (`requires-python = ">=3.11"`, `dependencies = []` for zero-prompt PM admission; if optional dependencies are ever declared, enforce `<next_major` upper bounds tested with `uv --exclude-newer "3 days"`).
  2. **Migrate Deprecated `hermes_state` / Raw `state.db` SQL to `open_persistence_reader` (`_host/sdk_compat.py`, `_runner/host_adapter.py`, `dashboard/routes_read.py`, `_board/telemetry_shared.py`):**
     * `hermes_state` and direct `state.db` SQL are removed in Hermes `v0.27+`. Route host session metadata, transcript, and compression-chain reads through `from persistence_assembly import open_persistence_reader, profile_scope` (`store.sessions.get`, `store.sessions.list_sessions(SessionQuery(), SessionWindow(...))`, `store.messages.read_transcript`, `store.lineage.lineage(session_id)`), keeping a guarded `try/except ImportError` fallback only for `< 0.24` hosts.
     * Standardize on `plugins.plugin_storage.plugin_data_dir("hermes-swarm")` (catching `FileNotFoundError` in background hooks if an active named agent was deleted), `sqlite_support.{apply_wal_with_fallback,read_only_db_uri}`, `hermes_time.deadline_clock()` for sleep-advancing cache/token TTLs (never persisted to disk or compared against `time.time()`), `plugins.plugin_utils.{lazy_singleton,SingletonSlot}`, `from agent.file_safety import get_read_block_error, get_write_denied_error, is_write_denied` (exact function imports per `hermes plugins validate` rules!), and `ctx.redact_text(text, force=True)`.
  3. **Eliminate Global `Popen` Monkeypatch via `ctx.register_session_env` (`_runner/proc_tree.py`, `__init__.py`):**
     * Delete the process-wide `subprocess.Popen.__init__` patch (`Catalog Rule 9`).
     * Register `ctx.register_session_env(["SWARM_LANE_ID", "SWARM_WORKSPACE_ROOT", "SWARM_PORT", "SWARM_PORT_EXTRA", "SWARM_DEV_URL", "SWARM_LEASE_DIR", "SWARM_SSH_OPTS"], resolver)` (never declaring reserved `HERMES_*` names!). `resolver(session_id)` maps `session_id` to its active lane in `< 0.1 ms` so every local `terminal` and `execute_code` subprocess receives isolated lane env vars without leaking into Hermes’s shared shell snapshot. Combine `SWARM_LANE_ID` `/proc/<pid>/environ` scanning on POSIX with Win32 Job Objects (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) on plugin-spawned helpers for exact process cleanup.
  4. **Gateway-Safe Working Directory, Actor Identity, `conversation_id` Routing & `plugins.isolation: host` Support:**
     * Replace every `os.getcwd()` call in slash commands and tools with `from agent.runtime_cwd import resolve_agent_cwd` (slash commands execute inside the gateway daemon’s directory, not the user’s project folder!).
     * Read session context via `from gateway.session_context import get_session_env` (`HERMES_SESSION_PLATFORM`, `HERMES_SESSION_CHAT_ID`, `HERMES_SESSION_ACTOR_ID`).
     * Key swarm room bindings on `conversation_id` (with `session_id` + `store.lineage.lineage` continuity), subscribe to `on_session_delete`, `on_session_reset`, and `on_session_finalize`, and use `ctx.emit_to_session` / `ctx.cron_delivery_platforms()` so both `in_process` and `plugins.isolation: host` modes operate cleanly.
* **Orchestrator Pitfalls to Avoid:** Never write `import agent.file_safety` or `import gateway.session_context` as bare module imports (`hermes plugins validate` flags bare module imports as private; always import the documented function names explicitly).
* **Verification Gate:** `test_v28_01_sdk_foundation.py` proves zero raw `import yaml` or `Popen.__init__` monkeypatches remain in runtime code, `resolve_agent_cwd()` resolves session folders in gateway mode, `conversation_id` survives rotating compaction, and `hermes plugins validate packages/plugin` passes core-override checks.

---

## Wave 28.2 — Lean Companion Ecosystem Bridges (`rarf/hermes-quota-plugin`, `NousResearch/advanced-delegation`, `ctx.llm`, `ctx.subagent_lifecycle` & `agent.acp_client`)
*Architectural Purpose: Reuse Hermes’s companion plugins and public SDK modules for quotas, model/profile routing, auxiliary micro-LLM calls, and external ACP harnesses instead of maintaining custom billing engines or competing `DelegationProvider`s.*

* **Pod Dispatch:** `@domain_engine_specialist` (`packages/plugin/_host/{quota_bridge.py,delegation_compat.py,acp_worker.py}`), `@runner_hooks_specialist` (`_hooks/telemetry_budget.py`, `_runner/{host_adapter.py,hermes_bridge.py,child_turn.py}`), `@surface_ui_specialist` (`05a-telemetry-hud.js`, `commands.py`), `@blinded_wave_verifier` (`test_v28_02_companion_bridges.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Zero-Latency Quota & Reset-Window Reader (`_host/quota_bridge.py`):**
     * Implement `read_provider_headroom(provider, account_label="")` (`< 1 ms`, zero network I/O):
       1. When `ctx.has_plugin("quota")` or `$HERMES_HOME/quota_cache.json` (written by `rarf/hermes-quota-plugin`) is present and fresh, read rolling-window `used_percent`, `reset_at` timestamps, limiting-account badges, and special-reset windows directly from `quota_cache.json`.
       2. Otherwise, call Hermes’s public `agent.account_usage.fetch_account_usage(provider, read_only=True)` (`AccountUsageSnapshot`, never refreshing/rotating OAuth tokens).
     * Before high-fanout spawns or on HTTP `429` (`agent.retry_utils.parse_retry_after_seconds`): if `used_percent >= 90%`, step helpers/shards down to a healthier `advanced-delegation` route (or let `agent.credential_pool` rotate); in overnight/unattended runs when all eligible routes are exhausted and `reset_at` is known, park in `paused_quota_timer` with a persisted `_watchdog` wake alarm at `reset_at + 60s`.
  2. **Lean Scope Budget Cap + 15% Verification Reserve (`_hooks/telemetry_budget.py`):**
     * Price token usage via Hermes’s public `agent.usage_pricing.CostResult` and `agent.aux_accounting.main_endpoint_pricing_key` (relying natively on Hermes Core’s MCP `tool_costs` / `spend_limit` for paid MCP tools—zero custom MCP billing ledger!).
     * Honor `max_tokens_default` (`0 = unlimited`) alongside `max_cost_usd_default` (`0.0 = unlimited`).
     * **15% Close Reserve:** Whenever a non-zero `max_cost_usd` or `max_tokens` ceiling is set on a scope, lock `15%` exclusively for `@verifier`/judges and `@synthesizer` close; at `75%` builder spend, downshift helper models and `agent.reasoning_effort.clamp_effort`; at `85%`, trigger graceful synthesis/verification wrap-up using the `15%` reserve so builders never starve verification and leave the user with zero landed output.
  3. **Seamless `NousResearch/advanced-delegation` Route & Profile Reuse (`_host/delegation_compat.py`):**
     * Do **not** register a competing `DelegationProvider` by default (leaving `/delegation` and `delegate_task` prompt caching undisturbed).
     * Read `delegation.backends.model_map.options` (named routes e.g. `fast`, `deep`, `local`, `daybreak`, presets, `service_tier`, `reasoning_effort`, `fallback_providers`) and `delegation.backends.profile_routes.profiles` via `load_config_readonly()` / `ctx.delegation_backends.list_backends()` (never exposing raw secret keys).
     * Allow swarm role profiles, `.swarm/project.yaml`, and `hive_spawn` to bind seats directly to `route: "<model_map_option>"` or `profile_route: "<profile_name>"`, and consult `<HERMES_HOME>/plugin-data/advanced-delegation/routing-ledger.jsonl` when present. Display active `advanced-delegation` routes read-only in Cockpit Settings (`13b-settings.js`) with a direct pointer to `hermes delegation config`.
  4. **Native `ctx.llm`, `ctx.subagent_lifecycle` & Optional `agent.acp_client` Workers (`_host/acp_worker.py`):**
     * Register plugin auxiliary tasks (`ctx.register_auxiliary_task`) and route 1-shot non-conversational micro-calls (Stewards, Canonicalizer, Utterance Classifier) through `ctx.llm.complete(..., task=...)`.
     * Wrap Hermes’s public `agent.acp_client` as an optional per-seat execution driver (`driver: "acp"`) confined inside the lane’s provisioned `git worktree` (`cwd = worktree_path`, `depth=1` non-recursive clamp, verified post-turn by `@verifier`).
* **Verification Gate:** `test_v28_02_companion_bridges.py` proves `quota_cache.json` `>=90%` route fallback + `reset_at` wake timer, `15%` verifier reserve landing work cleanly at cap, `advanced-delegation` `fast`/`deep`/`local` route resolution without `DelegationProvider` collision, and `0 = unlimited` token/cost behavior.

---

## Wave 28.3 — The `.swarm/` Project Architecture, 3-Layer Config Cascade & Folderless "Topic Spaces"
*Architectural Purpose: Give real project directories a human- and Primary-editable `.swarm/` control tree while giving normal folderless Hermes chats isolated Topic Spaces so conversations in Hermes’s default directory never collide.*

* **Pod Dispatch:** `@domain_engine_specialist` (`packages/plugin/_spaces/{resolver.py,cascade.py,watcher.py,packs.py}`), `@bus_schema_specialist` (`_bus/lineage.py`), `@surface_ui_specialist` (`commands.py`), `@blinded_wave_verifier` (`test_v28_03_spaces_and_cascade.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Homeless / Default-Directory Isolation & Virtual Topic Spaces (`_spaces/resolver.py`):**
     * Inspect `resolve_agent_cwd()`: classify as `"homeless_default"` whenever unset or equal to `$HERMES_HOME`, `$HERMES_HOME/workspace`, `$HOME`, OS temp roots, or `/`. Never share `.swarm/` state or workspace locks across `"homeless_default"`.
     * Auto-provision isolated **Virtual Topic Spaces** under `plugin_data_dir("hermes-swarm") / "spaces" / "<YYYYMMDD>-<topic-slug>-<id6>"` (`deliverables/`, `sources/`, `.swarm/`). Support `/swarm space list`, `/swarm space save <name>` (promotes a Topic Space into a permanent **Named Space** at `.../spaces/<name>/`), `/swarm space attach <name>`, and `/swarm space detach`, persisting `(conversation_id -> space_path)` in `session_lineage.db`.
  2. **Standardized Human-Readable `.swarm/` Control Tree (`_spaces/cascade.py`):**
     * Support the identical plain-Markdown + YAML hierarchy in `<project>/.swarm/`, Ghost Mode (`plugin_data_dir("hermes-swarm") / "project-dna" / "<realpath_sha12>"` when `project_storage: "hidden_in_bus"` is set for zero-footprint client repos), and Named Spaces:
       ```text
       .swarm/
         ├── project.yaml        # Project defaults: interaction_mode (pyramid|room), orchestration_mode, verification_posture, routes, remote_ssh
         ├── local.yaml          # Personal gitignored overrides (personal model routes, spend cap, notifications)
         ├── PINNED.md           # Constitutional project rules, taste & hard constraints (soft target 50 lines; 0 = unlimited)
         ├── brain/              # Durable Project & Domain Cortex (Wave 28.4)
         ├── roles/*.md          # Custom project specialists (+ optional <role>.memory.md)
         ├── workflows/*.yaml    # Editable workflow templates (extending v27 TOPO-10)
         ├── rubrics/*.md        # Custom quality scorecards, voice guides & anti-slop rules
         ├── templates/*.md      # Output formatting templates
         ├── wiki/               # Compiled institutional knowledge (MAP.md, LANDMINES.md, DECISIONS.md, GLOSSARY.md)
         ├── tools/              # Verified project micro-tools (quarantined until owner-approved)
         └── outbox/             # Staged external action cards awaiting approval
       ```
  3. **Global Library, 3-Layer Inheritance, Hot-Reload & `.swarmpack` Bundles:**
     * Mirror global user defaults in `$HERMES_HOME/swarm/` (`config.yaml`, `taste.md`, `roles/`, `workflows/`, `rubrics/`, `templates/`, `packs/`).
     * Resolve `1. Global ($HERMES_HOME/swarm/) → 2. Project (.swarm/project.yaml + local.yaml) or Attached Space → 3. Per-Run Override` with `(mtime_ns, size)` live hot-reload (`_spaces/watcher.py`).
     * Keep `.swarm/local.yaml` and `.swarm/outbox/` out of git staging; auto-detect existing `AGENTS.md`/`CLAUDE.md`/`.claude`/`.cursorrules` on `/swarm init` for optional linking; hook `on_session_delete` to purge unpinned ephemeral Topic Spaces when the parent Hermes chat is deleted; and implement `/swarm pack export|import <file.swarm.yaml>`.
* **Verification Gate:** `test_v28_03_spaces_and_cascade.py` proves two concurrent folderless chats in Hermes’s default directory get isolated Topic Spaces, 3-layer YAML/Markdown cascade hot-reloads on edit without restart, `on_session_delete` purges unpinned Topic Spaces immediately, and `hidden_in_bus` leaves zero files in `project_root`.

---

## Wave 28.4 — The 3-Tier File-Backed Cognitive Brain & Lease-Fold Architecture
*Architectural Purpose: Replace Hermes’s fragile in-memory notepad with a physical file-backed cognitive hierarchy across all four decision-making tiers (`Primary`, `@coordinator`, `@lead`, and `Workers`—keeping `Helpers` stateless), engineered so parallel agents NEVER overwrite each other’s files and 1,000 dispensable workers over 6 months leave ZERO dead agent folders behind.*

* **Pod Dispatch:** `@domain_engine_specialist` (`packages/plugin/_brain/{layout.py,ledger.py,lease_desk.py,fold_up.py}`), `@runner_hooks_specialist` (`_runner/{spawn.py,child_turn.py,wake_steer.py}`, `_hooks/lifecycle.py`, `_tools/submit.py`), `@surface_ui_specialist` (`_board/projection.py`, `11-panel.js`), `@blinded_wave_verifier` (`test_v28_04_three_tier_file_brain.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Single-Writer Ownership & Domain-Indexed Durability (`_brain/layout.py`):**
     * **Core Design Invariant:** Every active file on disk has **at most ONE writer session** at a time (eliminating concurrent file clobbers), while long-lived project files are organized strictly by **Project & Domain**—never by ephemeral agent IDs (eliminating 100-agent directory bloat!).
     * **Tier 1 — Durable Project & Domain Cortex (`<project_or_space>/.swarm/brain/`):** Persists across months of sessions:
       * `NORTH_STAR.md` (**single writer: `Primary`**; soft target `80` lines, `0 = unlimited`, semantically compacted) — Executive project vision, current milestone horizon, architectural invariants, and explicit **Out-of-Scope Fence**.
       * `ledger.json` (**single transactional writer: `_brain/ledger.py` under bus lock**) — Anthropic-style structured JSON feature/milestone requirement ledger:
         ```json
         [
           {
             "id": "M-01",
             "domain": "inference-cache",
             "requirement": "Align prefix blocks across parallel workers",
             "acceptance_check": "pytest tests/test_radix_prefix.py -q",
             "passes": false,
             "verified_by": null,
             "evidence_ref": null,
             "updated_ts": 1765670000.0
           }
         ]
         ```
         **Anti-Amnesia Lock:** Agents are forbidden from deleting or rewriting `"requirement"` text to declare premature victory; `"passes"` flips `false → true` *only* on verified step/scope completion!
       * `HANDOVER.md` (rolling window of latest `handover_max_entries` shift handovers, default `10`, `0 = unlimited`; older entries roll into `.swarm/brain/archive/handover-YYYY-MM.md`) — Records *Completed & Verified*, *Current Workspace/SSH/Server State*, *Ruled-Out Dead Ends (Negative Knowledge)*, and *Exact Next Priority*.
       * `domains/<domain_slug>/BRIEF.md` (e.g., `auth/`, `cuda-kernels/`, `ssh-devbox/`, `market-research/`) — Durable domain architecture, working runbooks/SSH commands, and verified domain facts distilled from closed workstreams.
     * **Tier 2 — Active Mission & Workstream Desks (`plugin_data_dir("hermes-swarm") / "missions" / "<scope_id>"`):** Stored outside the user’s git tree while a swarm is `open` so `git status` stays clean:
       * `coordinator/` (**single writer: `@coordinator`**):
         * `PLAN.json` — Structured mission DAG, workstream map, and acceptance criteria synced with SQLite `steps`/`workstreams`.
         * `FOCUS.md` — Active wave objective, critical-path blockers, cross-workstream dependencies, and delegation plan.
         * `OPS_LOG.md` — Shared operational state (leased ports, remote SSH hosts/paths, running services/containers, preflight results).
       * `workstreams/<ws_slug>/` (**single writer: that workstream’s `@lead`**, or `@coordinator` in flat scopes — **1 isolated directory per workstream so parallel leads never collide!**):
         * `WS_PLAN.md` — Vertical-slice plan, signed Interface Contracts, and workstream checklist.
         * `RESEARCH.md` — Consolidated technical/domain discoveries folded up from workers in this workstream.
         * `EVIDENCE.md` — Verified command outputs, benchmark numbers, citations, and artifact links.
     * **Tier 3 — Dispensable Worker "Flight-Recorder" Leases (`.../missions/<scope_id>/leases/<step_id>_<role>_<hash4>/`):**
       * Provisioned automatically at step claim/spawn for every **`Worker`** and **`Judge`**, exposed via `SWARM_LEASE_DIR` (`ctx.register_session_env`).
       * **`Helpers` (`@briefer`, `@chore`, `@toolsmith`, `@secretary`, `@refinery`, and `@stewards`) are explicitly STATELESS:** Zero personal lease directory created!
       * Inside each Worker’s private lease folder (**single writer: that exact Worker session**):
         * `COMPASS.md` — Generated from the step packet + `NORTH_STAR.md` slice: *(1) My Seat & Workstream, (2) My Exact Deliverable Objective, (3) My Allowed Paths / Remote SSH Target, (4) What Is Outside My Scope (Escalate Instead of Drifting), (5) My Reporting Line (`@lead` / `@coordinator`)*.
         * `CHECKLIST.json` — Step-level structured sub-items (`[{"item": "...", "done": false, "proof": ""}]`) updated by the worker as sub-goals pass.
         * `NOTES.md` — Live scratchpad for observations, benchmark readings, and **`Ruled-Out Dead Ends`** (approaches/commands tried that failed and why).
         * `raw_logs/` — Spill directory where `transform_terminal_output` archives full `> 12 KB` terminal/SSH/compiler outputs (`cmd_001.log`).
  2. **The "Fold-Up & Garbage-Collect" Protocol (`_brain/fold_up.py`, `_tools/submit.py`, `_hooks/lifecycle.py`):**
     * Whenever a Worker step terminates (`done` via `hive_submit`, `retired`, `skipped`, or `replaced` on retry):
       1. Extract a compact **Lease Distillation** (`5–10` structured lines from `CHECKLIST.json` + `NOTES.md`: *Verified Findings/Edits, Evidence Refs, and Ruled-Out Dead Ends*).
       2. Append atomically into `workstreams/<ws_slug>/RESEARCH.md` and `EVIDENCE.md` (and if retrying on Attempt 2, inject `Ruled-Out Dead Ends` directly into Attempt 2’s new `COMPASS.md` so Attempt 2 never repeats Attempt 1’s failed ideas!).
       3. **Delete the dispensable `leases/<step_id>_<role>_<hash4>/` directory immediately** (archiving only referenced CAS artifacts).
     * On `scope_close`: fold verified Workstream summaries into `.swarm/brain/HANDOVER.md`, flip verified `ledger.json` items to `passes: true`, wake `@cartographer` asynchronously if new domain truths emerged for `.swarm/brain/domains/<domain>/BRIEF.md`, and remove the closed `missions/<scope_id>/` tree!
* **Verification Gate:** `test_v28_04_three_tier_file_brain.py` spawns Primary, Coordinator, 3 Leads, 12 Workers, and 4 Helpers, proving: (a) 0 file-write collisions across parallel agents; (b) Helpers create 0 lease folders; (c) Attempt-2 worker receives Attempt-1’s `Ruled-Out Dead Ends`; and (d) after `scope_close`, **0 worker lease folders remain on disk** while `.swarm/brain/` retains clean domain-indexed knowledge.

---

## Wave 28.5 — Long-Horizon Focus & Anti-Drift Engine: Manus Recency-Window Goal Recitation, Shift-Handover Rituals & Zero-Progress Spin Detection (`0 = unlimited`)
*Architectural Purpose: Cure Turn-20 plan amnesia and "Lone-Wolf Hero Syndrome" at the transformer-attention level across 100+ tool calls, remote SSH devboxes, and multi-day compactions—with ZERO arbitrary command-count blocks on productive SSH/server work.*

* **Pod Dispatch:** `@domain_engine_specialist` (`packages/plugin/_brain/{recitation.py,spin_detector.py,shift_ritual.py}`), `@runner_hooks_specialist` (`_hooks/{pre_llm.py,post_tool.py,pre_tool.py}`, `_tools/submit.py`), `@blinded_wave_verifier` (`test_v28_05_recitation_and_handover.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Manus-Style Recency-Window Goal Recitation (`_brain/recitation.py`, `_hooks/pre_llm.py`):**
     * **KV-Cache Safe Injection:** `pre_llm_call` returns `{"context": ...}`, which Hermes appends ephemerally to the **current turn’s user message** (never mutating the system prompt or persisted history, preserving 100% of prompt-cache prefixes!).
     * Every `recitation_interval_calls` tool calls (default `5`, configurable, **`0 = off`**—or immediately after any context compaction or `> 12 KB` spilled terminal output), inject a crisp (`<= 160` tokens) **`[COMPASS & FOCUS PULSE]`** read live from the agent’s desk files:
       * *`Primary`:* `NORTH_STAR.md` active milestone + `ledger.json` pass count + reminder of Vision/Planning seat while a swarm runs.
       * *`@coordinator`:* `coordinator/FOCUS.md` + `PLAN.json` progress + active blockers + reminder to delegate low-level debugging rather than acting solo.
       * *`@lead`:* `WS_PLAN.md` checklist + contract obligations + lane statuses.
       * *`Worker`:* `COMPASS.md` (*Objective + Allowed Scope + Escalation Target*) + `CHECKLIST.json` (`[x]` done vs `[ ]` remaining) + `Ruled-Out Dead Ends`.
  2. **Anti-Hero Orchestrator Nudge & Pure Zero-Progress Spin Detection (`_brain/spin_detector.py` — ZERO Arbitrary SSH/Command Caps!):**
     * **Explicit Non-Interference Guarantee for SSH / Devbox Work:** Never count or penalize `ssh`, `scp`, `docker`, compiler, or benchmark commands when commands, files, or outputs are advancing! An engineer’s worker running 100+ consecutive distinct SSH/CUDA/build commands on a remote cloud server runs with **0 warnings and 0 blocks**.
     * **Orchestrator Anti-Hero Nudge (Advisory, Never Blocking):** If `@coordinator` (whose write policy is clamped to coordination docs) executes `>= 5` consecutive low-level code/server inspection shell commands without updating `PLAN.json`/`FOCUS.md` or spawning/steering a specialist, inject a non-blocking `[ORCHESTRATOR FOCUS REMINDER]` reminding it to dispatch `@debugger`/`@devops`/`@coder` rather than solo-debugging.
     * **Identical-Error Spin Detector (`repeat_error_threshold`, default `4`, `0 = unlimited/off`):** Intervene on a Worker **only** when `(normalized_tool_name, normalized_args_or_cmd, normalized_failure_signature)` repeats `>= repeat_error_threshold` consecutive times with **zero** intervening file edits, `CHECKLIST.json` updates, or `NOTES.md` dead-end entries—prompting the worker to log the ruled-out hypothesis in `NOTES.md` and pivot strategy or `hive_post(kind='blocker', to='@lead')`.
  3. **Anthropic Shift-Handover Ritual & `CHECKLIST.json` Early-Victory Prevention (`_brain/shift_ritual.py`, `_tools/submit.py`):**
     * **Shift-Start Orientation:** When opening/resuming a session on a project with an existing `.swarm/brain/ledger.json`, inject the **Shift-Start Packet** (`NORTH_STAR.md` + latest `HANDOVER.md` entry + next unverified `ledger.json` items + `Ruled-Out Dead Ends`) so the new session continues seamlessly in Turn 1.
     * **Early-Victory Gate:** `hive_submit(done)` on a Worker checks `CHECKLIST.json`; if unchecked items remain without an explicit blocker/partial explanation, it returns a typed reminder naming the unfinished checklist item (with `fix_example`).
     * **Deterministic Shift-End Handover:** On `scope_close`, `/swarm pause`, `/swarm wrap`, or `post_compaction`, write a clean handover entry to `.swarm/brain/HANDOVER.md`.
* **Verification Gate:** `test_v28_05_recitation_and_handover.py` proves: (a) 60 consecutive distinct `ssh devbox '...'` commands execute with **0 blocks and 0 rabbit-hole warnings** while receiving helpful `[COMPASS & FOCUS PULSE]` refreshes; (b) 4 identical failing commands with identical stderr trigger the spin pivot prompt; (c) `CHECKLIST.json` prevents premature half-done `hive_submit(done)`; and (d) multi-session `HANDOVER.md` preserves dead-ends across sessions.

---

## Wave 28.6 — Dual Human Interaction Modes (`Pyramid` Default vs. `Room` Opt-In), Primary Concierge & `/swarm help` Suite
*Architectural Purpose: Default to strict Pyramid chain-of-command (`User ↔ Vision-Only Primary ↔ @coordinator ↔ Leads ↔ Workers`) so users who prefer working exclusively with Primary in Vision/Planning/Research mode never deal with sub-agent chit-chat—while offering an opt-in `Room` mode for users who enjoy direct group-room interaction with all agents.*

* **Pod Dispatch:** `@runner_hooks_specialist` (`_policies/{config.py,feature_catalog.py}`, `_hooks/pre_llm.py`, `_tools/scope.py`), `@surface_ui_specialist` (`commands.py`, `dashboard/routes_write.py`, `packages/desktop/src/{08-board.js,11-panel.js}`), `@blinded_wave_verifier` (`test_v28_06_interaction_modes_concierge.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **`interaction_mode: "pyramid" (Default) | "room" (Opt-In)`:**
     * Declare `interaction_mode` (`choices: ["pyramid", "room"]`, **`default: "pyramid"`**) in `plugin.yaml` `config_schema`, `.swarm/project.yaml`, and per-run flags (`/swarm --room ...` or `/swarm --pyramid ...`).
     * **`"pyramid"` Mode (Default):** The user talks **only to `Primary`** in normal chat. While a swarm runs underneath, Primary remains a free, responsive Vision, Planning, Architecture & Research partner. Direct human-to-worker chat bars on the Board UI stay tucked away; when the user tells Primary a course correction in chat, Primary updates `NORTH_STAR.md` and issues one executive `steer` down to `@coordinator`. Sub-agents never message the human directly—all escalations climb `Worker → @lead → @coordinator → Primary`, and Primary surfaces `needs_you` *only* on genuine product ambiguity or Tier-3 Outbox approvals.
     * **`"room"` Mode (Opt-In):** Exposes the live multi-agent group composer in Cockpit `08-board.js` and CLI `/swarm say @<agent|all> <msg>`, direct quote-replies to specialists, and open group-room collaboration.
  2. **CI-Verified Master Feature Catalog & Primary Swarm Concierge (`_policies/feature_catalog.py`, `_hooks/pre_llm.py`):**
     * Single structured registry of all `v28` orchestration modes, workflows, `.swarm/` files, slash commands, and domain packs grouped under **6 Top-Level Intents** (*Code & SSH/Architecture · DevOps & Incidents · Research & Synthesis · Decide & Debate · Write & Document Craft · Organize & Customize*), verified in CI.
     * Expose `hive_scope(action='capabilities', intent=..., query=...)` (`< 5 ms`) and govern Primary’s proactive 2–3 option pitches via `proactive_suggestions: "smart" | "frequent" | "off"`.
  3. **Interactive `/swarm help` & QoL Command Suite (`commands.py`, `busy_policy="dispatch"`, `ctx.ask_choice`):**
     * Implement `/swarm help` (categorized Markdown Master Table + Cockpit **Capability & Recipe Explorer** modal), `/swarm help <topic>`, `/swarm suggest` (5 tailored commands for current chat/folder), `/swarm init` (interactive `.swarm/` setup via `ctx.ask_choice`), `/swarm dry-run <goal>` (2s zero-token preview of cast, orchestration mode, rubric, and estimated spend), `/swarm why`, subcommand typo auto-repair, and `Ctrl+K` / `?` Cockpit Recipe Palette.
* **Verification Gate:** `test_v28_06_interaction_modes_concierge.py` verifies `pyramid` default keeps human interaction strictly `User ↔ Primary ↔ @coordinator` while `room` opt-in unlocks direct `/say @agent` group steering, and 100% of commands/modes are indexed in `FEATURE_CATALOG`.

---

## Wave 28.7 — Board 2.0: Inter-Agent `@mention` Bus, Scoped Channels, Side Huddles, Reactions & Live Interrupts
*Architectural Purpose: Give sub-agents fast, low-ceremony underwater peer coordination (`@mentions`, `cc:`, `ping`, `huddle`, `⚠️` alerts, scoped channels, reactions) while strictly preserving 100% of the native Hermes Mission Control `BoardCard` UI.*

* **Pod Dispatch:** `@bus_schema_specialist` (`store_schema.py`, `_bus/messaging.py`), `@runner_hooks_specialist` (`_tools/messaging.py`, `_runner/wake_steer.py`), `@surface_ui_specialist` (`_board/base_slices.py`, `08-board.js`, `10a-graph-hive.js`), `@blinded_wave_verifier` (`test_v28_07_board_v2.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Schema & Multi-Target `@mention` Grammar (`store_schema.py`, `_bus/messaging.py`):**
     * Add additive columns on `messages` (`channel`, `thread_kind`, `mentions_json`, `cc_mentions_json`, `read_by_json`, `acted_by_json`) plus table `message_reactions` (bringing the schema to v10 from v9 cleanly once for all `v28` additive DDL; Wave 28.8 later adds `workstreams` at v11).
     * Parse explicit `to`/`mentions[]` and inline prose `@tokens` (ignoring emails and code fences), resolving member names, `ROLE_ALIASES`, custom `.swarm/roles/` names, and group handles (`@all`, `@here`, `@judges`, `@pod:<label>`, `@ws:<slug>`, `@role:<skeleton>`, `@human`).
     * Separate **Action Mentions** (coalesced wake/steer) from **FYI Mentions** (`cc: @lead` / `cc=[...]`, inbox-linked with **zero** LLM wake turn).
  2. **Semantic Intents, Scoped Channels, Side Huddles, Reactions & Delivery Badges:**
     * Support `ping` (fast 1-turn peer micro-question answered without step reset), `handoff` (baton pass with `files[]` & `artifact_ids[]`), `contract` (requires `approved` reactions), `discovery_alert` (`⚠️ Hold On!` live `child.steer()` into active sibling turns when a shared premise breaks), `proposal`, `blocker`, `steer`, `need_decision`, and `info`.
     * Route channels (`#general`, `#announcements`, `#contracts`, `#chore`, `#ws:<slug>`) with automatic workstream-scoped subscriptions; support **2-Agent Side Huddles** (`thread_kind='huddle'`, `huddle_max_turns` default `4`, `0 = unlimited`, rendered as expandable summary pills in `08-board.js`), zero-token `message_reactions` (`ack`, `eyes`, `approved`, `veto`, `hold`), `BoardCard` delivery indicators (`Posted · Delivered · Acted`), `/swarm wrap` (30s graceful wrap-up synthesis), and Concise Updates vs. Technical Log toggle.
* **Verification Gate:** `test_v28_07_board_v2.py` proves multi-`@mention` + `cc:` wake accuracy, mid-turn `discovery_alert` sibling steering, Side Huddle summary collapse, Mission Control `BoardCard` DOM preservation, and zero consumer chat-app strings anywhere in `packages/`.

---

## Wave 28.8 — Orchestration 2.0: Coupling-Aware Scaling, First-Class Workstreams, Contracts, Bounty Racing, Shared Turn-0 Context & `@chore` Pit-Crew
*Architectural Purpose: Prevent sequential multi-agent handoff loss, elevate workstreams into real execution/branch/harvest containers, cut duplicate Turn-1 file reads by `>=35%`, race hard searches via Open Bounties, and automate repo hygiene via `@chore`.*

* **Pod Dispatch:** `@bus_schema_specialist` (`store_schema.py`, `_bus/{profiles.py,workstreams.py}`), `@runner_hooks_specialist` (`_runner/{outer_loop.py,shared_context.py,chore_crew.py}`), `@domain_engine_specialist` (`_protocols/bounty_board.py`), `@surface_ui_specialist` (`_board/workstreams.py`, `07b-overview-workstreams.js`, `commands.py`), `@blinded_wave_verifier` (`test_v28_08_orchestration_v2.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Coupling-Aware Topology Law (`_bus/profiles.py`):**
     * Score Turn-0 tasks on **Parallel Fanout Width** vs. **Sequential State Coupling**: trivial tasks → `Solo-Turbo`; tightly-coupled sequential state chains → **`P4-Ring` ("1 Continuous Builder + 3 Parallel Read-Only Scouts/Critics")** avoiding multi-writer telephone loss; wide decomposable tasks → multi-workstream `P7–P16`.
  2. **First-Class Workstreams & Cross-Workstream Contracts (`_bus/workstreams.py`, `07b-overview-workstreams.js`):**
     * Add table `workstreams(ws_id TEXT PRIMARY KEY, scope_id TEXT, slug TEXT, title TEXT, lead_session TEXT, owned_globs_json TEXT, integrate_branch TEXT, contract_ids_json TEXT, state TEXT, verified INTEGER DEFAULT 0, health_json TEXT, created_ts REAL, updated_ts REAL)`.
     * Bind each workstream to `missions/<scope_id>/workstreams/<slug>/`, `#ws:<slug>`, staging branch `swarm/<scope>/ws/<slug>`, and **1-click `[Land Workstream Now]` Partial Harvest** (`/swarm land --workstream <slug>`). Require `approved` reactions on `kind='contract'` artifacts before unlocking shared-interface edits.
  3. **Shared Turn-0 Scout Context Cache (`_runner/shared_context.py`), Open Bounty Racing (`bounty_board.py`) & `@chore` Pit-Crew (`chore_crew.py`):**
     * Pre-compute a RAM-cached **Shared Turn-0 Workspace Context Pack** (directory tree, symbol/heading map, target file excerpts, toolchain manifest, relevant `.swarm/brain/domains/` briefs) mounted into Stratum 1 of every spawned teammate.
     * **Open Bounty Board:** Race 2–4 diverse search/falsification strategies in parallel on tough targets; first verified proof wins and triggers immediate `EVENT_HUB` cancellation of redundant siblings.
     * **Post-Wave `@chore` Sweep:** Auto-run detected formatters/autofixers (`ruff`, `prettier`, `eslint --fix`, `gofmt`, `cargo fmt`) on touched files, clean debug prints, and verify export/i18n parity pre-verify; expose `/swarm chore <deps-upgrade|dead-code-prune|lint-debt|docs-sync|changelog-prep>`.
* **Verification Gate:** `test_v28_08_orchestration_v2.py` proves `P4-Ring` selection on sequential chains, `>=35%` fewer duplicate `read_file`/`rg` calls via Shared Turn-0 Context, instant Open Bounty sibling cancellation, `@chore` formatting sweep, and independent workstream Partial Harvest.

---

## Wave 28.9 — The 12 Canonical Industry Orchestration Topologies & `CriticalSteps` Efficiency Telemetry
*Architectural Purpose: Implement all 12 recognized industry orchestration patterns (Google ADK, Microsoft Agent Framework 1.0, Anthropic, OpenAI, Moonshot Kimi K2.5) natively over one unified graph runtime so any user or workflow can choose or compose the exact right coordination physics.*

* **Pod Dispatch:** `@domain_engine_specialist` (`packages/plugin/_protocols/{topologies.py,magentic_ledger.py}`), `@runner_hooks_specialist` (`_runner/outer_loop.py`), `@surface_ui_specialist` (`_board/graph_timeline.py`, `07a-overview-chrome.js`, `commands.py`), `@blinded_wave_verifier` (`test_v28_09_twelve_topologies.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Native Execution of All 12 Canonical Topologies (`_protocols/topologies.py`):**
     * Selectable via `/swarm --mode <mode>`, `.swarm/project.yaml` (`orchestration_mode: auto | <mode>`), or per-stage inside `.swarm/workflows/*.yaml`:
       1. **`solo`** — Direct single-agent execution with full tools/skills and zero delegation hops.
       2. **`sequential`** — Deterministic linear assembly line (`Stage 1 → Stage 2 → Stage 3`) passing typed artifacts forward.
       3. **`parallel` (`fanout_gather`)** — Concurrent execution across $N$ independent shards/reviewers converging into a `Gather` synthesizer.
       4. **`router` (`dispatcher`)** — Fast front-door intent triage transferring 100% turn ownership to the single best-matched specialist.
       5. **`hierarchical` (`pyramid`)** — Multi-tier `Primary ↔ @coordinator ↔ @lead workstreams ↔ Workers` tree.
       6. **`generator_critic`** — Paired `Maker ⇄ Blinded Verifier/Critic` dyad iterating until oracle/rubric pass.
       7. **`iterative_refinement` *(Metric Optimization Loop)*:** Stateful scientific loop (`Modify → Run Local or SSH Benchmark Command → Parse Numeric Metric → Keep Best Patch/Commit or Revert → Repeat`) until `target_metric` is met or improvement plateaus across `patience_rounds` (`0 = unlimited`). Built for kernel/inference tuning, latency optimization, and benchmark climbing.
       8. **`handoff` *(Decentralized Baton-Pass)*:** Peer-to-peer control transfer (`hive_submit(outcome='handoff', handoff_to='@specialist', context=...)`) with zero central coordinator bottleneck.
       9. **`group_chat`** — Shared multi-specialist room coordinated by a round-robin or relevance speaker-selector.
       10. **`magentic` *(Adaptive Dual-Ledger Replanner)*:** Dynamic manager maintaining an explicit **Task Ledger** (facts, assumptions, plan) + **Progress Ledger** (stall check, next specialist) in `missions/<scope_id>/coordinator/`, replanning automatically when unknown environments push back.
       11. **`blackboard` *(Reactive Stigmergy)*:** Event-driven decentralized coordination via `hive_memory` `subscribe_facts_json` pattern triggers.
       12. **`hitl` *(Policy Checkpoints)*:** Declarative human pause/approve/steer ports at explicit stage transitions or risk thresholds.
  2. **Moonshot Kimi K2.5 `CriticalSteps` Speedup Telemetry (`_board/graph_timeline.py`, `07a-overview-chrome.js`):**
     * Compute `critical_steps` ($\sum_{\text{stage}} \max_i S_{\text{agent}, i}$ along the DAG critical path), `total_steps`, and `parallel_speedup_factor` (`total_steps / critical_steps`), persisting them in `scope_metrics_json` and `/telemetry`.
* **Verification Gate:** `test_v28_09_twelve_topologies.py` runs E2E executions of all 12 modes (including `iterative_refinement` climbing a numeric benchmark metric and `handoff` chaining 3 peers without a coordinator) and asserts accurate `critical_steps` telemetry.

---

## Wave 28.10 — Dynamic Role Casting, Universal `.swarm/workflows/*.yaml` Runner (Extending `v27` `TOPO-10`) & Commit-Before-Read Dissent Protection
*Architectural Purpose: Extend `v27`’s `.swarm/workflows/*.yaml` loader so any domain methodology (Council, Blind Delphi, Pre-Mortem, 3-Takes, 100-Doc Crunch, Focus Group, Multiverse) runs as clean user/Primary-editable YAML files backed by Dynamic Role Casting and anti-sycophancy dissent protection.*

* **Pod Dispatch:** `@domain_engine_specialist` (`packages/plugin/_protocols/{casting.py,workflow_engine.py,dissent_guard.py}`), `@bus_schema_specialist` (`_bus/reviews.py`), `@surface_ui_specialist` (`commands.py`, `packages/plugin/skills/swarm/workflows/*.yaml`), `@blinded_wave_verifier` (`test_v28_10_casting_and_workflows.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Turn-0 Casting Director Over 5 Immutable Security Skeletons (`_protocols/casting.py`):**
     * Mint domain-authentic personas (e.g., `@cuda_occupancy_analyst`, `@commercial_lease_skeptic`, `@gulf_copy_chief`) bound strictly to `orchestrator`, `readonly_researcher`, `scoped_creator`, `blinded_judge`, or `synthesizer` capability skeletons with custom mascot badges.
  2. **Blind Commit-Before-Read & Anti-Fold Protected Minority Dissent (`_protocols/dissent_guard.py`, `_bus/reviews.py`):**
     * On stages with `blind_round: true`, block parallel peers from reading `#general` sibling conclusions until their own Round-1 commitment hash & summary is persisted.
     * Reject Round-2 flips toward majority consensus unless accompanied by a new verified tool output or concrete falsifier refuting the agent’s Round-1 objection; surface unrefuted minority warnings in a **Protected Minority Dissent Box** on final receipts.
  3. **Extend `v27` Workflow Loader & Add `/swarm save-workflow` (`_protocols/workflow_engine.py`):**
     * Extend `v27`’s existing `.swarm/workflows/<name>.yaml` catalogue/loader (never creating a duplicate loader!) to compose any of the 12 topologies, `map_shards`, `race_group` (`[Hybridize Take A + Take C]`), `blind_round`, `fork_universes` (`multiverse` matrix), `breakpoints`, and `verification_posture`.
     * Implement `/swarm save-workflow <name>` exporting any successful ad-hoc run into editable `.swarm/workflows/<name>.yaml`; add built-in editable workflows alongside `v27`’s 6: `council.yaml`, `delphi.yaml`, `premortem.yaml`, `takes.yaml`, `crunch.yaml`, `interview.yaml`, `focus-group.yaml`, `multiverse.yaml`, and `dissect.yaml`.
* **Verification Gate:** `test_v28_10_casting_and_workflows.py` verifies skeleton confinement on custom-cast personas, `blind_round` Round-1 isolation + Protected Minority Dissent preservation, hot-override of `.swarm/workflows/council.yaml`, and `/swarm save-workflow` round-trip execution.

---

## Wave 28.11 — Universal 4-Posture Verification, Co-Evolving Rubrics, Anti-Slop & Swarm-Audited Document/Office Craft
*Architectural Purpose: Extend `v27`’s `domain_packs.py` and `_oracles/` with 4 adaptive verification postures and a zero-dependency pure-stdlib Office/Document File-Auditor loop (`Planner → Builder/@toolsmith → Stdlib ZIP/XML File-Auditor`) that catches `.xlsx`/`.docx`/`.pptx`/`.html` defects single-agent skills miss.*

* **Pod Dispatch:** `@domain_engine_specialist` (`packages/plugin/_oracles/{builtins.py,postures.py,rubric_gen.py,anti_slop.py,forensics.py,prose_math.py,doc_file_auditor.py}`, `_spaces/voice_distiller.py`), `@surface_ui_specialist` (`packages/desktop/src/04-markdown.js`, `commands.py`), `@blinded_wave_verifier` (`test_v28_11_universal_verification_docs.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **4-Tier Adaptive Verification Posture (`postures.py`) & Co-Evolving Task Rubrics (`rubric_gen.py`):**
     * Auto-select (and allow 1-click header / `.swarm/project.yaml` switching): `flow_off`, `fact_source_check`, `dynamic_rubric` (4 concrete Turn-0 criteria + falsifiers; `max_polish_rounds` default `2`, `0 = unlimited`), or `executable_oracle`.
  2. **Anti-Slop, Fabrication Forensics, Prose-Math Auditor & `/swarm learn-voice`:**
     * Strip generic LLM filler per `.swarm/rubrics/anti-slop.md` (`anti_slop.py`); distill 3–10 user samples into `.swarm/rubrics/voice.md` (`/swarm learn-voice <paths>`); verify URLs/quotes/stats against tool spans with `[Estimate / Assumption]` badges + Confidence Cards (`forensics.py`); verify arithmetic embedded inside prose essays/plans in Python (`prose_math.py`).
  3. **Swarm-Audited Office & Document Craft Triad (`doc_file_auditor.py` — 100% Python Stdlib, Zero C Dependencies!):**
     * When generating `.xlsx`, `.docx`, `.pptx`, `.csv`, or standalone `.html` files, Builder + `@toolsmith` generate the artifact and independent `@verifier` runs `doc_file_auditor.py` (`zipfile`, `xml.etree.ElementTree`, `csv`, `html.parser`):
       * **`.xlsx`:** Verifies `xl/worksheets/sheet*.xml` computed totals use live `<f>` formulas rather than hardcoded numbers, checks cached `<v>` cells for zero `#REF!`/`#DIV/0!`/`#VALUE!`/`#NAME?` errors, and reconciles sheet totals against prose summary numbers.
       * **`.docx`:** Verifies `word/document.xml` contains all required headings, zero leftover `[TODO]`/`Lorem ipsum` placeholders, balanced table rows, and valid `<w:ins>`/`<w:del>` Track-Changes XML when redlining.
       * **`.pptx`:** Verifies `ppt/slides/slide*.xml` slide count matches outline, zero blank template slides, and readable per-slide text/bullet density (flagging 400-word slide overflow).
       * **Cockpit Prose Redlines (`04-markdown.js`):** Add a clean **Word-Level Prose Diff Toggle** (red strikethrough / green insertion) alongside code line diffs.
* **Verification Gate:** `test_v28_11_universal_verification_docs.py` proves `doc_file_auditor.py` and `prose_math.py` catch `.xlsx` `#REF!`/static-sum bugs, `.docx` `[TODO]` leaks, `.pptx` slide overflow, and `108%` prose-math errors using pure stdlib, and pass corrected files.

---

## Wave 28.12 — Software Engineering, Direct-SSH Remote Devbox Mode & CI/DevOps Core Enforcers
*Architectural Purpose: Serve BOTH software engineering worlds at peak quality—frictionless Direct-SSH / Cloud GPU Devbox workflows (zero CI/CD required!) AND full enterprise CI/CD, TDD, IaC-to-Outbox, Container, and PR-Autopilot workflows.*

* **Pod Dispatch:** `@domain_engine_specialist` (`packages/plugin/_devops/{ssh_devbox.py,iac_guard.py,container_lease.py}`, `packages/plugin/_se/{symbol_graph.py,tdd_gate.py,pr_autopilot.py}`), `@surface_ui_specialist` (`commands.py`, `packages/plugin/skills/swarm/workflows/{ssh-devbox-loop,debug-bisect,perf-bench,codemod,db-migration,fix-ci,sre-incident}.yaml`), `@blinded_wave_verifier` (`test_v28_12_se_ssh_devops.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **First-Class Direct-SSH & Remote Cloud/GPU Devbox Mode (`_devops/ssh_devbox.py`):**
     * Support `remote_ssh: {host: "...", workdir: "...", control_persist: "10m"}` in `.swarm/project.yaml` (or auto-detected from Hermes’s SSH terminal backend / `OPS_LOG.md`) for engineers whose primary code, compilers, GPUs, and services live directly on a remote SSH server without local git checkouts or CI/CD pipelines:
       * Book SQLite path claims on canonical `(ssh_host, remote_relpath)` keys so parallel SSH teammates never clobber the same remote file simultaneously;
       * Inject SSH `ControlMaster` connection-multiplexing flags via `SWARM_SSH_OPTS` (`ctx.register_session_env`) so 50 sequential/parallel `ssh` calls pay zero repeated TCP/auth handshake latency;
       * Run `evidence_cmd`, `@perf` benchmarks, and `iterative_refinement` metric loops directly over SSH (`ssh $SWARM_SSH_OPTS <host> 'cd <workdir> && <cmd>'`), capturing remote `git diff` / checksums cleanly into `@verifier` packets!
  2. **Symbol Coupling Partitioner (`_se/symbol_graph.py`), Red-First TDD Gate (`_se/tdd_gate.py`), `/swarm split` & `/swarm watch-pr`:**
     * Cluster coupled imports/symbols into shared workstreams; enforce `require_red_first: true` (`returncode != 0` on base SHA before coder unlocks + test-tamper lock); implement `< 1s` developer-led `/swarm split` bullet-to-worktree dispatch; implement `/swarm watch-pr <pr_num>` (`pr_autopilot.py`) auto-fixing remote CI failures, conflicts, and review comments without unapproved auto-merge.
  3. **IaC Plan-to-Outbox Guard (`iac_guard.py`), Container Port/Teardown Lease (`container_lease.py`) & Editable SE/SRE YAML Workflows:**
     * Allow `terraform`/`kubectl`/`helm`/`ansible`/`aws`/`gcloud`/`az` read/validate/plan/dry-run commands while staging `apply`/`destroy`/`delete`/`rollout` into the Visual Outbox Tray with plan diffs attached.
     * Enforce isolated `COMPOSE_PROJECT_NAME=swarm_<scope>_<ws>` + `SWARM_PORT` leases + guaranteed `docker compose down -v --remove-orphans` on stop/close.
     * Add editable YAML workflows extending `v27`’s `tdd` & `security-audit`: `ssh-devbox-loop.yaml`, `debug-bisect.yaml`, `perf-bench.yaml`, `codemod.yaml`, `db-migration.yaml`, `fix-ci.yaml`, and `sre-incident.yaml`.
* **Verification Gate:** `test_v28_12_se_ssh_devops.py` verifies remote `(ssh_host, remote_relpath)` claim locking + SSH `evidence_cmd` verification without requiring a local git repo, Red-first TDD enforcement, `terraform apply` Outbox interception, and `/swarm split` parallel dispatch.

---

## Wave 28.13 — Compiled `.swarm/wiki/` Institutional Memory, `taste.md` & Metacognitive Self-Healing
*Architectural Purpose: Compound verified project knowledge in clean Markdown pages and self-heal mid-run obstacles organically.*

* **Pod Dispatch:** `@domain_engine_specialist` (`packages/plugin/_spaces/{wiki.py,apprentice.py}`), `@bus_schema_specialist` (`_bus/autonomic.py`), `@runner_hooks_specialist` (`_runner/outer_loop.py`), `@surface_ui_specialist` (`commands.py`, `07e-past-swarms.js`), `@blinded_wave_verifier` (`test_v28_13_wiki_and_selfhealing.py`).
* **Step-by-Step Implementation Blueprint:**
  1. Maintain `.swarm/wiki/{INDEX.md,MAP.md,LANDMINES.md,DECISIONS.md,GLOSSARY.md,ENTITIES.md,LESSONS.md}` and `$HERMES_HOME/swarm/taste.md`; flag contradictions against prior `DECISIONS.md`; cache PDF/web extracts by SHA-256; enforce `ttl_days` on ephemeral facts; provide `/swarm onboard` (30s catch-up), `/swarm import-memory <source>`, and Cockpit Wiki/Memory Inspector.
  2. Support organic mid-flight specialist recruitment, fresh-mind respawn + Orthogonal Pivot (forbidding repetition of a twice-failed strategy), 12s non-blocking `"3-Vibe Sketch (A/B/C)"` on open creative tasks, Silent Apprentice preference pills (`review_signals` + `ctx.fork_session`), and dead-source/paywall rerouting.
* **Verification Gate:** `test_v28_13_wiki_and_selfhealing.py` verifies `DECISIONS.md` contradiction alerts, `/swarm onboard` catch-up accuracy, and Orthogonal Pivot enforcement.

---

## Wave 28.14 — Memory Security (`ASI06` Origin Trust Tiers), `.swarmpack` Quarantine (`ASI04`) & Pre-Flight Cost Shield
*Architectural Purpose: Stop indirect prompt injections in scraped web/PDF/MCP data from surviving across sessions inside `.swarm/wiki/` or `.swarm/brain/`, quarantine imported scripts, and prevent accidental high-fanout spend surprises.*

* **Pod Dispatch:** `@bus_schema_specialist` (`_bus/memory_artifacts.py`), `@domain_engine_specialist` (`_spaces/{wiki.py,packs.py}`), `@runner_hooks_specialist` (`_hooks/telemetry_budget.py`), `@blinded_wave_verifier` (`test_v28_14_asi06_security.py`).
* **Step-by-Step Implementation Blueprint:**
  1. Stamp every `facts` row, lease fold-up, Silent Apprentice candidate, `playbooks.db` rule, and `.swarm/wiki/` / `.swarm/brain/` write with `trust_origin IN ('human_direct', 'verified_local_tool', 'untrusted_external')`. Wrap `untrusted_external` content in `<untrusted_external_fact>` delimiters and **hard-block** automatic promotion into behavioral instruction files (`PINNED.md`, `NORTH_STAR.md`, `taste.md`, `roles/*.md`, `triggers.yaml`, active `playbooks.db` rules) without explicit human diff sign-off.
  2. Scan imported `.swarmpack`s for prompt injection and exfiltration URLs; display a **Pack Permission Manifest**; keep `.swarm/tools/*` non-executable (`quarantined=True`) until owner-approved.
  3. Estimate pre-flight spend via `agent.usage_pricing` before high-fanout workflows; when above `confirm_above_usd` (default `$1.00`, `0.0 = off`), prompt once via `ctx.ask_choice` / Cockpit card with **`[Auto-Route Shards to Fast/Local Route]`**.
* **Verification Gate:** `test_v28_14_asi06_security.py` proves prompt-injected instructions inside scraped external docs are fenced as `untrusted_external` and blocked from entering `PINNED.md`, `NORTH_STAR.md`, or `playbooks.db`.

---

## Wave 28.15 — Anti-Entropy, Anti-Literalism, Memory Immune System & `/swarm hygiene` Health Doctor
*Architectural Purpose: Keep user projects, `.swarm/` files, `AGENTS.md`, and Hermes host `MEMORY.md` spotless across years of heavy use—zero enshrined chat typos, zero 3-AM venting stored as eternal law, semantic compaction instead of unbounded prose bloat, and 1-click reversible spring cleaning.*

* **Pod Dispatch:** `@domain_engine_specialist` (`packages/plugin/_hygiene/{canonicalizer.py,horizon_filter.py,budget_compactor.py,ref_fsck.py,repo_janitor.py,health_doctor.py}`), `@runner_hooks_specialist` (`_runner/hermes_bridge.py`, `_hooks/{pre_tool.py,lifecycle.py}`), `@surface_ui_specialist` (`commands.py`, `11-panel.js`), `@blinded_wave_verifier` (`test_v28_15_hygiene_immune_system.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Intent & Identifier Canonicalizer (`canonicalizer.py`):** Compare chat-derived filenames, scripts, branch slugs, wave/step titles, skills, and memory rules against the live Project Vocabulary Set; auto-normalize non-vocabulary tokens within edit/phonetic distance `<= 2` of standard dictionary/technical terms (`baord → board`, `messagin → messaging`, `overhuail → overhaul`, `profuct → product`) to canonical spelling unless explicitly literal-quoted.
  2. **Utterance-Horizon Classifier (`horizon_filter.py`):** Classify user directives into `EPHEMERAL_TURN` (*"skip tests right now," "shorter"* → **0% persisted**), `SCOPE_LOCAL` (discarded at close), and `DURABLE_CANDIDATE` (requires `>= 3` closed scopes or explicit `"always / from now on"`, normalized into neutral 1-line rules).
  3. **Host `MEMORY.md` / `AGENTS.md` Quarantine & Semantic Keyed-Slot Compaction (`budget_compactor.py`):**
     * Suppress host auto-memory extraction on swarmed child turns so internal swarm chatter **never** pollutes `$HERMES_HOME` `MEMORY.md`; block unrequested worker edits to root `AGENTS.md`, `CLAUDE.md`, `.cursorrules`, or `$HERMES_HOME/skills/*`.
     * Store preferences in **keyed slots** (`package_manager`, `test_cmd`, `tone`, `interaction_mode`, `orchestration_mode`) that **overwrite in place**. Apply configurable soft targets (`pinned_soft_lines=50`, `taste_soft_lines=35`, `role_memory_soft_lines=30`; `0 = unlimited`) that trigger automatic **`MERGE / SUPERSEDE / DEMOTE`** semantic summarization into `.swarm/wiki/` FTS5 rather than append-only prose growth.
  4. **Dead-Path `fsck`, 45-Day Decay, Close-Time Repo Litter Janitor & `/swarm hygiene` Doctor:** Auto-quarantine rules referencing deleted files; sweep stray throwaway scratch (`tmp_*`, `probe_*`, `debug_*`, stray `notes.md`, `.bak`) into `<plugin-data>/sessions/<owner>/archived_scratch/<scope_id>/` at close; implement `/swarm hygiene` grading health `A–F` with timestamped backups under `$HERMES_HOME/.hermes-swarm-backups/hygiene-<utc>/`.
* **Verification Gate:** `test_v28_15_hygiene_immune_system.py` proves misspelled chat never creates misspelled filenames or memory rules, turn-only commands never persist, keyed slots overwrite cleanly without unbounded growth, stray scratch is swept on close, and host `MEMORY.md` stays untouched.

---

## Wave 28.16 — "The Steward Guild" Perfected: 6 Specialized, `@warden`-Governed RSI Roles
*Architectural Purpose: Run all 6 dedicated Recursive Self-Improvement (RSI) specialists (`@kaizen`, `@cartographer`, `@coach`, `@calibrator`, `@alchemist`, `@warden`) off the critical path (`0 ms` user wait, `<= 3%` budget) under `@warden`’s constitutional guard and 3-Run Canary Auto-Revert.*

* **Pod Dispatch:** `@domain_engine_specialist` (`packages/plugin/_stewards/{dispatcher.py,fault_locator.py,kaizen.py,cartographer.py,coach.py,calibrator.py,alchemist.py,warden.py,canary_ledger.py}`), `@bus_schema_specialist` (`store_schema.py`, `_policies/profiles.py`), `@surface_ui_specialist` (`commands.py`, `11-panel.js`), `@blinded_wave_verifier` (`test_v28_16_steward_guild_rsi.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Six Distinct `steward`-Family Profiles (`_policies/profiles.py`, `ctx.llm` + `review_signals` + `ctx.register_idle_task`):**
     * Wake **only** the specific Steward whose delta trigger fired after `scope_close` (`0 tokens` on clean 1-try runs!):
       * **`@kaizen` *(Swarm-Wise + PROTEA Backward Fault Locator)*:** On wasted turns/conflicts/spins → traces failures backward up the DAG (`fault_locator.py`) to locate the earliest upstream step that dropped a fact/constraint, and tunes `.swarm/project.yaml` coupling/mode/route hints.
       * **`@cartographer` *(Project-Wise)*:** On structural diffs or undocumented repo/SSH traps → updates `.swarm/wiki/MAP.md` & `LANDMINES.md` + `.swarm/brain/domains/<domain>/BRIEF.md`.
       * **`@coach` *(Agents-Wise)*:** On Attempt-1 fail → Attempt-2/Human-edit fix → distills `[Fail vs. Fix]` delta into `roles/<role>.memory.md` / `playbooks.db`.
       * **`@calibrator` *(Verification-Wise)*:** On Judge-vs-Human disagreement (`/swarm undo` right after Judge `PASS`, or human overruling a flaky `FAIL`) → sharpens `.swarm/rubrics/*.md` falsifiers and flags flaky checks (hard-blocked from weakening `verdict_record`, Tier-3, or `ASI06`).
       * **`@alchemist` *(Workflow & Tool-Wise)*:** Every 5 closed runs (or idle sweep) → detects repeated tool-call patterns and stages 1-click `.swarm/workflows/*.yaml` or `.swarm/tools/*.py` candidates.
       * **`@warden` *(Constitutional Gatekeeper Over the Other 5)*:** Every Steward proposal must pass `@warden`, enforcing `Wave 28.15` Canonicalization & Semantic Compaction, `Wave 28.14` `ASI06` untrusted-taint bans, and `rsi_max_budget_share` (default `0.03`, `0 = off`).
  2. **3-Run Canary Probation Ledger (`rsi_mutations` Table) & `/swarm evolution`:**
     * Support `rsi_mode: "canary_auto" | "propose_only" | "off"`. Every `@kaizen`/`@coach`/`@calibrator` edit records `before_snapshot` in `status='canary'`; promotes after 3 matching runs with improved/steady metrics and `0` `/swarm undo`s, or **atomically restores `before_snapshot` (`'auto_reverted'`)** on regression!
* **Verification Gate:** `test_v28_16_steward_guild_rsi.py` verifies `0` Steward tokens on clean runs, *PROTEA* upstream Step-2 fault localization, `@coach` cutting Run #2 retries, and `@warden` auto-reverting a regressive Canary rule back to `before_snapshot`.

---

## Wave 28.17 — `SkillsBench` Skill Engineering (`L3` Executable Standard, Surgical Routing) & Paired Ablation Evaluator (`/swarm eval`)
*Architectural Purpose: Apply empirical laws from `SkillsBench` (`arXiv:2602.12670`)—preventing multi-skill context dilution, requiring concrete `L3` executable examples, and providing a built-in paired A/B evaluator (`With-Skill vs. Without-Skill` & `Mode A vs. Mode B`) so unverified skills or topologies never degrade performance.*

* **Pod Dispatch:** `@domain_engine_specialist` (`packages/plugin/_oracles/paired_eval.py`, `packages/plugin/_spaces/skill_router.py`, `_spaces/crystallizer.py`), `@surface_ui_specialist` (`commands.py`, `packages/plugin/skills/*`), `@blinded_wave_verifier` (`test_v28_17_skillsbench_and_eval.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Surgical Skill Router, `L3` Linter & `/swarm crystallize` (`skill_router.py`, `crystallizer.py`):**
     * Discover available skills via Hermes’s public `tools.skills_tool.{find_all_skills,locate_skill,skill_lookup_path_error}`.
     * **Surgical Focus:** Match and recommend `max_auto_skills` (default `2`, `0 = unlimited/manual`) high-relevance skills per worker task to prevent skill-dump attention dilution.
     * **`L3` Executable Skill Standard:** Validate that bundled, crystallized (`/swarm crystallize`), and `@alchemist`-drafted skills stay focused (`<= 3` concise sections recommended) and include **`L3` concrete executable command/code examples, input/output shapes, and explicit anti-patterns** rather than abstract prose essays; export `agentskills.io` / `hermes skills tap`-ready skill directories.
  2. **Paired Ablation & Orchestration Benchmark Harness (`_oracles/paired_eval.py`, `/swarm eval`):**
     * Implement `/swarm eval` (`hermes swarm eval`) executing paired, isolated A/B runs on the exact same base SHA/model against a deterministic `evidence_cmd` / benchmark metric:
       * `--compare-skill <skill_name>`: `Without Skill` vs. `With Skill` (pass rate, turns, wall-clock seconds, token delta).
       * `--compare-modes <m1,m2,...>`: e.g. `solo` vs. `pyramid` vs. `iterative_refinement` (pass rate, `critical_steps` speedup, token efficiency).
     * Gate `@alchemist` / `/swarm crystallize` auto-activation so newly generated skills never promote if they regress pass rate or turn count against the no-skill baseline.
* **Verification Gate:** `test_v28_17_skillsbench_and_eval.py` verifies top-2 surgical skill routing, `L3` example linting, and `/swarm eval` generating paired `with-skill vs. no-skill` and `solo vs. parallel` evaluation receipts.

---

## Wave 28.18 — Tiered Agent Experience (`AX v2`), Tools `v2`, `ctx.register_skill` Skills `v2` & Symbiotic Middleware/Hooks `v2`
*Architectural Purpose: Upgrade packets, compound 1-turn tool ergonomics, namespaced read-only skills, `tool_request` path-virtualization middleware, and `>12KB → 3KB` terminal log distillation across all 6 agent seats (`Primary`, `@coordinator`, `@lead`, `Worker`, `Helper`, `Judge`).*

* **Pod Dispatch:** `@runner_hooks_specialist` (`schemas.py`, `__init__.py`, `_runner/{work_packet.py,hermes_bridge.py}`, `packages/plugin/_runner/packets/{primary.py,coordinator.py,lead.py,worker.py,helper.py,judge.py}`, `_tools/{common.py,submit.py,tasks.py}`, `_hooks/{pre_tool.py,post_tool.py,pre_llm.py}`), `@surface_ui_specialist` (`packages/plugin/skills/swarm/SKILL.md`, `skills/swarm-cooperation/SKILL.md`, `skills/swarm/references/01..10-*.md`), `@blinded_wave_verifier` (`test_v28_18_ax_tools_skills_hooks_v2.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Six Dedicated Seat Packet Composers (`_runner/packets/`) & Compaction-Proof `Active Seat Capsule`:**
     * Purpose-built composers for **Primary**, **`@coordinator`**, **`@lead`**, **`Worker`** (zero git/pytest/worktree jargon in non-code/folderless scopes!), **`Helper`** (`< 600`-token stateless micro-packet), and **`Judge`** (candidate/integrate tree `cwd`, `base..candidate` unified diff + Test-Tamper Alert, Rubric/Oracle, strict maker-rationale blinding). Restore a `<= 250`-token **Active Seat Capsule** (including `$SWARM_LEASE_DIR` and `COMPASS.md`) on `post_compaction`.
  2. **Compound Atomic 1-Turn `hive_submit`, `request_helper`, `Loose-In v2` & Optional Micro-Schemas (`schemas.py`, `_tools/`):**
     * Allow `hive_submit` to commit inline `artifacts=[...]`, `facts=[...]`, `checklist_completed=[...]`, `handoff={"to": ..., "summary": ...}`, auto-oracle execution, and Lease Fold-Up in **1 atomic tool turn**.
     * Add `hive_task(action='request_helper', helper='toolsmith'|'briefer'|'chore', brief=...)`; auto-coerce `camelCase → snake_case`, Python-literal lists, and scalars→arrays in `_tools/common.py` with 100% `fix_example` JSON error strings.
     * Support seat-scoped micro-schemas (`< 800` tokens for standalone small models when `radix_shared_prefix: false`) while defaulting parallel waves to `Wave 28.19` Radix-identical Stratum-0 schemas!
  3. **Skills `v2` (`ctx.register_skill`) & Symbiotic Middleware/Hooks `v2`:**
     * Register read-only `hermes-swarm:swarm` and `hermes-swarm:swarm-cooperation` (`L3` executable standard) + 10 reference cards (`01-topologies-and-workstreams.md`, `02-file-brain-and-long-horizon.md`, `03-board-v2-messaging-and-mentions.md`, `04-all-worlds-workflows-and-casting.md`, `05-se-ssh-tdd-and-prs.md`, `06-devops-iac-and-sre.md`, `07-verification-rubrics-and-documents.md`, `08-spaces-customization-and-wiki.md`, `09-hygiene-security-and-stewards.md`, `10-surfaces-cli-ui-and-gateways.md`) via `ctx.register_skill`.
     * Use `ctx.register_middleware("tool_request", ...)` for clean pre-guardrail path virtualization and role-as-tool repair (`middleware_trace` audited); use `transform_terminal_output` / `transform_tool_result` to spill outputs `> log_spill_threshold_chars` (default `12000`, `0 = off`) to `$SWARM_LEASE_DIR/raw_logs/cmd_<seq>.log` and return a 3 KB failure-focused digest; subscribe to `post_api_request` / `api_request_error` for exact request telemetry; convert external mutations into `staged_in_outbox` confirmations.
* **Verification Gate:** `test_v28_18_ax_tools_skills_hooks_v2.py` verifies zero code jargon in non-code packets, 1-call compound `hive_submit`, `tool_request` path virtualization, and 60KB→3KB terminal log distillation.

---

## Wave 28.19 — DeepSeek / `RadixAttention` Cross-Agent 3-Strata Prefix-Tree KV-Cache Optimization
*Architectural Purpose: Maximize cross-agent KV-cache prefix sharing (`90–95%+` shared prefill hit rate) across parallel agents on both high-throughput local multi-GPU inference engines (SGLang RadixAttention, vLLM block-hash, custom multi-GPU MoE engines) and cloud prompt-caching APIs (DeepSeek Disk Cache, Anthropic, OpenAI, Gemini).*

* **Pod Dispatch:** `@runner_hooks_specialist` (`packages/plugin/_runner/packets/`, `_runner/{work_packet.py,hermes_bridge.py,wake_steer.py}`, `schemas.py`), `@surface_ui_specialist` (`_board/telemetry_shared.py`, `05a-telemetry-hud.js`), `@blinded_wave_verifier` (`test_v28_19_radix_prefix_caching.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Radix-Aligned 3-Strata Prompt Ordering (`_runner/packets/`, `work_packet.py`):**
     * Eliminate early-token divergence (where putting `Role: @coder_2` at character `0` busts prefix KV reuse across 16 concurrent agents!):
       * **Stratum 0 *(100% byte- and token-identical across ALL concurrent agents in the swarm when `radix_shared_prefix: true`, default)*:** Deterministically sorted canonical tool-schema block + immutable base system instructions (enforcing per-seat tool restrictions via Stratum-2 instructions + `pre_tool_call`!).
       * **Stratum 1 *(100% byte- and token-identical across all teammates in the scope/workstream)*:** `PINNED.md` + `NORTH_STAR.md` + **Shared Turn-0 Workspace Context Pack** (`Wave 28.8` — repo map, shared file excerpts, domain briefs, canonically sorted with **zero** timestamps, UUIDs, or counters).
       * **Stratum 2 *(Agent-Specific Leaf Suffix — placed strictly at the tail!)*:** Specific Seat (`@coder_2`), step objective, `$SWARM_LEASE_DIR/COMPASS.md`, role-allowed tool subset rule, and append-only turn deltas.
     * Result: Agent 1 prefills Strata `0 + 1` once; concurrent Agents `2..16` hit the shared Radix/block KV cache across 90%+ of prompt tokens, prefilling only their `< 1,000`-token Stratum-2 leaf suffix!
  2. **Sticky Cache-Affinity Routing Hints & Cross-Agent Prefix Telemetry (`hermes_bridge.py`, `telemetry_shared.py`):**
     * Forward deterministic scope-level cache-affinity hints (`prompt_cache_key` / session-affinity metadata keyed on `(root_swarm_id, scope_id)` where accepted by the provider/host signature filter) so multi-worker routers steer sibling agents to the cache-warm shard; bias `wake_steer.py` to wake warm teammates before provider cache TTL expiry (`300s` / `1800s`).
     * Compute and surface **`cross_agent_prefix_share_pct`** and **`prefill_tokens_saved`** in `scope_metrics_json`, `/telemetry`, and Cockpit HUD.
* **Verification Gate:** `test_v28_19_radix_prefix_caching.py` compiles Turn-1 requests for 16 concurrent heterogeneous teammates over a 30,000-char shared workspace context, proving byte-for-byte prefix identity across the first `>= 90%` of prompt chars for all 16 agents and zero volatile tokens in Strata `0–1`.

---

## Wave 28.20 — Zero-Fatigue Human Review UX, Interactive Diff Workbench & Visual Outbox Staging Tray
*Architectural Purpose: Respect the human’s 60-second review budget via scope-discipline anti-bloat checks, 🔴/🟡/🟢 Attention-Zone receipts, inline diff comments/quick-edits, and safe Outbox batching.*

* **Pod Dispatch:** `@bus_schema_specialist` (`_bus/{verification.py,governance.py}`), `@runner_hooks_specialist` (`_tools/scope_lifecycle.py`), `@surface_ui_specialist` (`dashboard/routes_write.py`, `packages/desktop/src/{04-markdown.js,07f-reversibility.js,11-panel.js,18-outbox.js}`), `@blinded_wave_verifier` (`test_v28_20_review_ux_and_outbox.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Anti-Gold-Plating Gate & 🔴 Red / 🟡 Yellow / 🟢 Green Attention-Zone Receipts:** Flag unrequested out-of-scope file/prose bloat into `parked_followups[]`; group receipts into **🔴 Red Zone** (shown first: auth, money/math, deletions, legal clauses, `[Estimate / Assumption]` items), **🟡 Yellow Zone** (1-sentence *Why* tour per decision), and **🟢 Green Zone** (auto-collapsed verified boilerplate) + 1-Tap Momentum Chips.
  2. **Interactive Pre-Merge Diff Workbench (`04-markdown.js`, `routes_write.py`):** Line-anchored review comments routed back to `@coder` (`[Request Changes (N comments)]`) + root-owner-authenticated **Direct Inline Quick-Edits** (`POST /artifact/inline-edit`) before landing.
  3. **Visual Outbox Staging Tray (`18-outbox.js`, `.swarm/outbox/`) & Compensating External Undo:** Batch external MCP/API mutations and IaC `apply` plans into editable dry-run cards for **`[Approve & Execute All]`** + `/swarm undo --external` resource rollback descriptors.
* **Verification Gate:** `test_v28_20_review_ux_and_outbox.py` verifies Red/Yellow/Green receipt zoning, inline diff comment retry + direct quick-edit landing, and batch Outbox approval + compensating undo.

---

## Wave 28.21 — Native Single-User Surfaces: Standalone `GET /ui`, Gateway Buttons, 8-Hook `Hermes Kanban`, `/blueprint` Watchtowers, Sandbox Bursting & `en`/`ar` RTL Locales
*Architectural Purpose: Unlock the full visual Cockpit in any browser or IDE Webview (`GET /ui` — ideal for headless/SSH servers!), wire native messaging buttons, 8-hook `Hermes Kanban`, `/blueprint` Watchtowers, 7 sandbox backends, cross-profile `-p` repo locks, and `en`+`ar` RTL locales.*

* **Pod Dispatch:** `@surface_ui_specialist` (`dashboard/{plugin_api.py,standalone_ui.py}`, `packages/plugin/locales/*`, `packages/desktop/{build.mjs,src/*}`), `@domain_engine_specialist` (`packages/plugin/_host/{messaging_cards.py,kanban_sync.py,sandbox_burst.py}`, `scripts/install.py`), `@runner_hooks_specialist` (`__init__.py`, `_bus/lineage.py`), `@blinded_wave_verifier` (`test_v28_21_native_surfaces.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Standalone Browser/IDE Cockpit (`GET /api/plugins/hermes-swarm/ui`), `plugin-rpc-v1` & `hermes swarm` CLI:**
     * Serve an authenticated HTML shell mounting `plugin.js`—extending `v27`’s 29 IIFE-wrapped modules (`00-notify.js`, `00-rtl.js`, `11b-resilience.js`, `13b-settings.js`) in place with `< 400 KB` lazy tab hydration, keyboard `j/k/r/a/u/1-5/Esc` + ARIA `a11y`, and `ctx.onEvent('plugin.hermes-swarm.settings.changed', reload)`.
     * Register `ctx.register_rpc` / `ctx.request_client` (`plugin-rpc-v1`) and `ctx.register_cli_command("swarm", ...)` (`hermes swarm <status|eval|history|hygiene|packs|evolution|open-ui>`).
  2. **Zero-Monkeypatch External Messaging Cards, 8-Hook `Hermes Kanban`, `/blueprint` Watchtowers, Sandbox Bursting & Cross-Profile Locks:**
     * Wire `ctx.register_slack_action_handler`, pattern-scoped `ctx.register_platform_handler` (`telegram` `pattern=r"^swarm:"`, `discord`, `teams`, `matrix`), and `gateway_platform_event` for single in-place live-edited progress cards, inline Approve/Option/Undo buttons, and `Hermes Mobile` push alerts; authorize privileged actions via `HERMES_SESSION_ACTOR_ID`; unpack Email Gateway attachments into Space `sources/`.
     * Subscribe to all 8 native `Hermes Kanban` hooks via `ctx.profile_name` and `ctx.dispatch_tool("kanban_*", ...)`; register Watchtower & Standup templates via `ctx.register_automation_blueprint` (`cron.plugin_api` aware); support `sandbox_backend: auto | local | docker | ssh | modal | daytona | vercel`; coordinate cross-profile (`hermes -p`) repo locks via `load_root_config()` + `.git/hermes-swarm.lock` / `$TMPDIR/hermes-swarm-locks/`; ship `provides_locales` (`locales/en*.yaml`, `locales/ar*.yaml` with `rtl: true`).
* **Verification Gate:** `test_v28_21_native_surfaces.py` verifies `GET /ui` renders in headless Chromium (`browser_verify.mjs`), scoped Slack/Telegram callbacks resolve escalations without swallowing core buttons, Kanban hooks sync without `_cli_ref`, `ar` RTL locale validates, and cross-profile `-p` locks prevent dual-profile repo collisions.

---

## Wave 28.22 — Hermes Marketplace Validation, Packaging Compliance & Catalog Admission Gate
*Architectural Purpose: Pass every automated validator and human review criterion in the official Hermes Plugin Catalog submission guide so `hermes plugins install hermes-swarm` is 100% ready for admission.*

* **Pod Dispatch:** `@chore_integrator` (`packages/plugin/plugin.yaml`, `packages/plugin/pyproject.toml`, `scripts/install.py`, `.github/workflows/ci.yml`, `docs/v28/plugin-catalog-entry.yaml`), `@blinded_wave_verifier` (`test_v28_22_marketplace_compliance.py`).
* **Step-by-Step Implementation Blueprint:**
  1. **Mandatory `doctor` & `validate` CI Gates (`.github/workflows/ci.yml`):**
     * Run `hermes plugins doctor packages/plugin --ci` (under an `in_process` test profile, asserting zero network socket calls at registration and fresh `desktop/plugin.js` parity) **and** `hermes plugins validate packages/plugin --install-deps` as blocking CI steps.
     * Audit all Hermes imports against `hermes_cli/data/plugin_api.json` (`catalog_core_imports` check), ensuring zero undocumented private imports, zero `eval`/`new Function` in `desktop/`, zero raw `.env`/`auth.json` reads, and `open_credentialed_url` redirect-safe HTTP on any webhook.
  2. **Clean-Profile 3-OS Lifecycle Matrix & Catalog Entry Draft:**
     * Verify clean-profile cold install → enable → `hermes plugins config hermes-swarm` → `hermes plugins idle-tasks hermes-swarm` → update → `hermes plugins remove` (confirming `plugin_data_dir("hermes-swarm")` persists intact) on Windows, macOS, and Linux, bringing `docs/MARKETPLACE-CHECKLIST.md` to **`36/36 PASS`**.
     * Author `docs/v28/plugin-catalog-entry.yaml` (`plugin-catalog/hermes-swarm.yaml` with `requires_hermes`, 40-char commit SHA pin slot, `subdir`, capabilities & Catalog Rule 13 disclosure block).
* **Verification Gate:** `hermes plugins doctor packages/plugin --ci` and `hermes plugins validate packages/plugin --install-deps` both exit `0` with zero errors across CI.

---
## Wave 28.23 — Starter `.swarmpack` Gallery (12 Editable Packs), `SwarmBench v28` (46 E2E Scenarios), Multi-Domain Live Lab & `v28.0.0` Official Marketplace Release
*Architectural Purpose: Ship 12 customizable domain packs, prove the complete `v28` engine across 46 deterministic `SwarmBench` scenarios (privacy-sanitized via `v27`’s `redact.py`) plus real-model live runs, cut the annotated `v28.0.0` tag with zero doc/tag drift, and submit to the official Hermes Marketplace.*

* **Pod Dispatch:** `@surface_ui_specialist` (`packages/plugin/packs/*`), `@chore_integrator` (lockstep `28.0.0`, `CHANGELOG.md`, `ARCHITECTURE.md`, `SUPPORT-MATRIX.md`, `MARKETPLACE-CHECKLIST.md`, `ROADMAP.md`, `docs/v28/plugin-catalog-entry.yaml`), `@blinded_wave_verifier` (`packages/plugin/tests/swarmbench/`).
* **Step-by-Step Implementation Blueprint:**
  1. **Bundle 12 Editable `.swarmpack` Blueprints (`packages/plugin/packs/`):**
     * Ship 12 production-tested, plain-YAML/Markdown blueprints ready to import or customize via `/swarm pack import <name>` or Primary chat:
       1. `ssh-gpu-perf-lab` (Direct-SSH remote devbox + `iterative_refinement` benchmark loop + Radix prefix telemetry)
       2. `strict-tdd-engineering` (Red-first TDD + test-tamper lock + combined-tree `integrate` gate + `@chore` sweep)
       3. `sre-incident-warroom` (Dual-track Outbox mitigation + root-cause fix + `.swarm/wiki/INCIDENTS/` blameless RCA)
       4. `council-advisor` (3–5 orthogonal viewpoints + 2 blind-first cross-examination rounds + Protected Minority Dissent)
       5. `delphi-forecaster` (Blind Round-1 quantitative/strategic estimates → anonymized Round-2 median/IQR convergence)
       6. `academic-lit-review` (Map-reduce PDF/URL sharding + verbatim source locker + `forensics` citation check)
       7. `contract-redliner` (Clause risk audit + Word-level prose redlines / `<w:ins>/<w:del>` `.docx` verification)
       8. `bilingual-ar-en-studio` (Paired Native Arabic + English drafting locked to `.swarm/wiki/GLOSSARY.md` + RTL preview)
       9. `market-competitor-dossier` (Parallel competitor scouts + contradiction audit + standalone HTML report)
       10. `spreadsheet-document-studio` (`Planner → Builder/@toolsmith → Stdlib doc_file_auditor` `.xlsx`/`.docx`/`.pptx` craft)
       11. `longform-writers-room` (3-Tier `.swarm/brain/` continuity + `anti_slop` + `/swarm learn-voice` rubric)
       12. `folder-declutterer` (Content-aware bulk file classification → mandatory Dry-Run Preview Table + `/swarm undo` manifest)

  2. **Pass `SwarmBench v28` (`46` Deterministic E2E Scenarios) + Multi-Domain Real-Model Live Lab:**
     * Retain all 15 `v26/v27` scenarios (`1–15`) intact and implement **31 new `v28` scenarios (`16–46`)** proving every wave (`28.0 – 28.22`) end-to-end:
       * **`(16)` `Wave 28.0` Residual Closure:** `MOD-05` live `child_turn` context-overflow reshape (`0` burned attempts), `FRIC-03/04/05/07` edit-aware entropy reset & 1.5s cross-sender coordinator wake coalescing, `TOOL-06` dev-server daemon reaping on leased ports, and `OBS-09` live write sites (`time_to_first_edit_ms`, `wasted_turn_ratio`, `evidence_substituted_by_verdict`).
       * **`(17)` `Wave 28.1` Official SDK Foundation:** `open_persistence_reader`, `ctx.register_session_env`, `hermes_yaml`, `resolve_agent_cwd`, `conversation_id` compaction survival, `on_session_delete` instant tombstone, and zero `Popen.__init__` monkeypatching.
       * **`(18)` `Wave 28.2` Quota & Budget Reserve:** `$HERMES_HOME/quota_cache.json` `>=90%` route downshift + `paused_quota_timer` `reset_at + 60s` automatic wake + `15%` `@verifier` budget reserve landing verified work cleanly when builders hit `85%`.
       * **`(19)` `Wave 28.2` Companion Delegation & ACP:** `NousResearch/advanced-delegation` `fast`/`deep`/`local` & `profile_routes` reuse with zero `DelegationProvider` collision + `ctx.llm` micro-calls + worktree-clamped `agent.acp_client`.
       * **`(20)` `Wave 28.3` Topic Spaces & `.swarm/` Cascade:** Concurrent folderless chats in Hermes’s default directory isolated into separate Topic Spaces + Named Space promotion + 3-layer `Global → Project → Run` mtime hot-reload + Ghost Mode (`hidden_in_bus`) leaving `0` files in `project_root`.
       * **`(21)` `Wave 28.4` 3-Tier File Brain & Fold-Up GC:** Single-writer file isolation across `Primary` (`NORTH_STAR.md`), `@coordinator` (`PLAN.json`/`FOCUS.md`), 3 `@lead`s (`workstreams/<ws>/`), and 12 `Workers` (`leases/<step>/`), stateless `Helpers` (`0` lease dirs), Attempt-1 `Ruled-Out Dead Ends` carried to Attempt-2, and **0 dead worker lease directories remaining on disk** after `scope_close`.
       * **`(22)` `Wave 28.5` Long-Horizon Focus & SSH Freedom:** 60 consecutive distinct `ssh devbox '...'` commands executing with **0 blocks and 0 rabbit-hole warnings**, Manus `[COMPASS & FOCUS PULSE]` `pre_llm_call` recitation preserving system-prompt cache, 4-repeat identical-error spin prompt, `CHECKLIST.json` early-victory lock, and multi-session `HANDOVER.md` + `ledger.json` continuity.
       * **`(23)` `Wave 28.6` Pyramid vs. Room & Concierge:** Default `pyramid` mode keeping human interaction strictly `User ↔ Vision-Only Primary ↔ @coordinator`, opt-in `room` mode enabling direct `/say @agent`, and `ctx.ask_choice` `/swarm init` & `/swarm dry-run`.
       * **`(24)` `Wave 28.7` Board 2.0:** Inline multi-`@mention` + zero-wake `cc:` + mid-turn `⚠️ discovery_alert` sibling `child.steer()` + collapsed 2-agent Side Huddle + zero-token reactions, with 100% Mission Control `BoardCard` UI preserved and zero consumer chat-app strings.
       * **`(25)` `Wave 28.8` Orchestration 2.0:** Coupling-Aware `P4-Ring` single-builder spine selection, Shared Turn-0 Context Pack cutting duplicate worker `read_file`/`rg` calls `>= 35%`, Open Bounty instant sibling cancellation, post-wave `@chore` auto-formatting sweep, and single-workstream `[Land Workstream Now]` Partial Harvest.
       * **`(26)` `Wave 28.9` Topologies Part 1 (`1–6`):** Deterministic E2E runs of `solo`, `sequential`, `parallel` (`fanout_gather`), `router`, `hierarchical` (`pyramid`), and `generator_critic`, asserting Moonshot Kimi K2.5 `critical_steps` and `parallel_speedup_factor` math.
       * **`(27)` `Wave 28.9` Topologies Part 2 (`7–12`):** Deterministic E2E runs of `iterative_refinement` (climbing a numeric benchmark target), `handoff` (3-peer baton transfer with zero coordinator), `group_chat`, `magentic` (dual-ledger stall replan), `blackboard` (`subscribe_facts_json` stigmergy), and `hitl` (policy checkpoint).
       * **`(28)` `Wave 28.10` Casting, Workflows & Dissent:** Casting Director 5-skeleton security confinement on bespoke personas, `blind_round: true` Commit-Before-Read + Anti-Fold Protected Minority Dissent Box, `.swarm/workflows/*.yaml` hot-override, and `/swarm save-workflow` round-trip execution.
       * **`(29)` `Wave 28.11` Universal Verification & Document Craft:** 4 postures (`flow_off` through `executable_oracle`), `anti_slop` + `/swarm learn-voice`, `forensics` `[Estimate / Assumption]` badges, `prose_math` catching `108%` prose sum errors, and pure-stdlib `doc_file_auditor.py` catching `.xlsx` `#REF!`/static-sum, `.docx` `[TODO]`, and `.pptx` slide overflow.
       * **`(30)` `Wave 28.12` Direct-SSH Remote Devbox:** `(ssh_host, remote_relpath)` SQLite claim conflict locking, `SWARM_SSH_OPTS` `ControlMaster` injection, and remote SSH `evidence_cmd` / benchmark verification with zero local git checkout required.
       * **`(31)` `Wave 28.12` SE & CI/DevOps Enforcers:** Symbol-coupling workstream partitioner, enforced Red-first TDD (`returncode != 0` on base SHA + test-tamper lock), IaC `terraform plan`-allowed vs. `apply`-to-Outbox, port-leased Compose teardown, `/swarm split`, and `/swarm watch-pr`.
       * **`(32)` `Wave 28.13` Wiki & Self-Healing:** `.swarm/wiki/DECISIONS.md` contradiction alert, SHA-256 extract cache, `/swarm onboard`, mid-flight specialist recruitment, Orthogonal Pivot blocking duplicate failed strategies, and Silent Apprentice preference pill.
       * **`(33)` `Wave 28.14` `ASI06` & `ASI04` Security:** Scraped external prompt-injection payload fenced as `untrusted_external` and blocked from entering `PINNED.md`, `NORTH_STAR.md`, `taste.md`, or `playbooks.db`; `.swarmpack` scanner & `.swarm/tools/*` quarantine; `confirm_above_usd` pre-flight check.
       * **`(34)` `Wave 28.15` Anti-Entropy & Hygiene Doctor:** Typo Canonicalizer normalizing `baord → board` in filenames/waves/memory, Utterance-Horizon blocking turn-only imperatives from durable storage, keyed-slot semantic compaction, close-time Repo Litter Janitor, host `MEMORY.md` silence, and reversible `/swarm hygiene` backup.
       * **`(35)` `Wave 28.16` Steward Guild RSI:** `0` Steward tokens on clean 1-try runs, `@kaizen` *PROTEA* backward Step-2 fault localization, and `@coach` Attempt-1→2 delta lesson cutting Run #2 retries (`<= 3%` budget, `0 ms` critical-path wait).
       * **`(36)` `Wave 28.16` Steward `@warden` Canary Rollback:** Deliberately regressive Canary rule automatically restored to `before_snapshot` (`canary → auto_reverted`) when retry/undo metrics worsen.
       * **`(37)` `Wave 28.17` `SkillsBench` Discipline & `/swarm eval`:** Surgical top-2 skill routing, `L3` executable-example linter rejecting example-free prose skills, `/swarm crystallize` `agentskills.io` export, and `/swarm eval` paired `with-skill vs. no-skill` & `mode A vs. mode B` receipt.
       * **`(38)` `Wave 28.18` `AX v2` & `Tools v2`:** 6 seat packet composers with zero git/pytest jargon in non-code/folderless scopes, Compaction-Proof `Active Seat Capsule`, 1-turn compound `hive_submit` (`artifacts + facts + checklist + handoff + auto-oracle + fold-up`), `request_helper('toolsmith')`, and `Loose-In v2` `fix_example`.
       * **`(39)` `Wave 28.18` Middleware & Log Distillation:** `ctx.register_skill` namespaced skills, `tool_request` path-virtualization middleware populating `middleware_trace`, `transform_terminal_output` 60KB→3KB failure digest spilled to `$SWARM_LEASE_DIR/raw_logs/`, and `staged_in_outbox` non-error mediation.
       * **`(40)` `Wave 28.19` Radix 3-Strata Prefix Sharing:** 16 concurrent heterogeneous teammates over a 30,000-char shared workspace context sharing `>= 90%` byte-identical prefix tokens with zero volatile timestamps/UUIDs in Strata `0–1`, reporting `cross_agent_prefix_share_pct` & `prefill_tokens_saved`.
       * **`(41)` `Wave 28.20` Review UX & Outbox:** Anti-Gold-Plating gate + `parked_followups[]`, 🔴/🟡/🟢 Attention-Zone Receipt, Interactive Diff Workbench line comments & `POST /artifact/inline-edit`, and Outbox batch approval + `/swarm undo --external`.
       * **`(42)` `Wave 28.21` Standalone `GET /ui`, RPC & CLI:** `GET /api/plugins/hermes-swarm/ui` headless Chromium verification (`< 400 KB` active initial boot), `plugin-rpc-v1`, `hermes swarm` CLI subcommands, and `plugin.hermes-swarm.settings.changed` live sync.
       * **`(43)` `Wave 28.21` Gateway, Kanban & Sandboxes:** Pattern-scoped Slack/Telegram button callbacks without swallowing core buttons, 8-hook `Hermes Kanban` sync without `_cli_ref`, `/blueprint` Watchtower registration, and 7-backend sandbox bursting.
       * **`(44)` `Wave 28.21` Multi-Profile, Locales & `a11y`:** Cross-profile `load_root_config()` repo lock preventing `-p work` vs. `-p bot` collisions, `provides_locales` (`en`+`ar` RTL) validation, and keyboard `j/k/r/a/u/1-5/Esc` + ARIA `a11y`.
       * **`(45)` Universal `0 = unlimited` Invariant Check:** Asserting `0` cleanly disables every numeric threshold/soft-cap across `v28` without division-by-zero, errors, or false blocks.
       * **`(46)` `Wave 28.22` Marketplace Gate:** `scripts/verify_doc_truth.py`, `check_tool_namespaces.py --theirs`, `hermes plugins doctor --ci`, and `hermes plugins validate --install-deps` all exiting `0`, with all 46 receipts passing `redact.py` zero-PII/zero-host-path scan.

  3. **Execute 4 Real-Model Live Labs (`docs/v28/live-lab-report.md`):**
     * In an isolated `HERMES_HOME` / container (zero host profile mutation, torn down cleanly afterwards), run and record 4 real-model end-to-end labs:
       1. **Direct-SSH / Long-Horizon Engineering Lab:** Multi-turn remote SSH devbox build + `iterative_refinement` benchmark loop proving zero SSH command blocks, `>85%` Radix prefix reuse, and clean 3-Tier `.swarm/brain/` handover across sessions.
       2. **All-Worlds Non-Code & Document Craft Lab:** Folderless Topic Space research (`crunch` + `delphi`) delivering a stdlib-audited `.xlsx` workbook + executive `.html` report with verified math and citations.
       3. **Pyramid Chain-of-Command Steering Lab:** Multi-workstream `P7` build where the human talks exclusively to `Vision-Only Primary` in `pyramid` mode, issues a mid-flight course correction, reviews the 🔴/🟡/🟢 receipt, quick-edits 1 line in Cockpit Diff Workbench, and tests `/swarm undo`.
       4. **`SkillsBench` `/swarm eval` & Steward RSI Lab:** Two consecutive runs proving `/swarm eval` paired comparison and `@coach`/`@cartographer`/`@warden` cutting Run #2 turns within the `<= 3%` RSI budget.

  4. **Zero-Drift Release Commit, Annotated `v28.0.0` Tag & Marketplace Catalog PR:**
     * **Prevent `v27` `D1–D4` Release-Doc Drift:**
       1. Bump all lockstep version carriers (`packages/plugin/plugin.yaml`, `packages/plugin/pyproject.toml`, `packages/desktop/.hermes-package.json`, both `skills/*/SKILL.md` frontmatters, rebuilt `desktop/plugin.js`, and Python manifest fallbacks) to `28.0.0`.
       2. Update `CHANGELOG.md`, `README.md`, `SECURITY.md`, `PRIVACY.md`, `docs/ARCHITECTURE.md` (auto-regenerated §2 inventory), `docs/SUPPORT-MATRIX.md`, `docs/SWARMBENCH.md`, `docs/MARKETPLACE-CHECKLIST.md` (`36/36 PASS`), and `docs/ROADMAP.md` so every `SCHEMA_VERSION`, desktop check count, and status line matches the exact code tree (`scripts/verify_doc_truth.py` exit `0`!).
       3. Push the release-prep commit and wait for **all CI jobs** (`test` × 3 OSes + Python 3.13/3.14, `desktop-browser`, `host-doctor` incl. `hermes plugins validate --install-deps`, and `docs`) to finish **green**.
       4. Cut the annotated `v28.0.0` tag (`git tag -a v28.0.0 <green_sha>`) with a tag message whose schema version, check counts, and scope match `scripts/verify_doc_truth.py` verbatim; archive the tagged-run sanitized receipt (`docs/v28/receipts/swarmbench-v28.0.0-<sha>.json`) in a single post-tag receipt commit; publish the GitHub Release; and open the pinned 40-char SHA pull request for `plugin-catalog/hermes-swarm.yaml` in `NousResearch/hermes-agent`.

---

## Final `v28.0.0` Master Sign-Off Checklist (All 12 Must Be `[x]` Before Tagging)

- [ ] **1. Zero `v27` Debt:** `MOD-05` live caller, `FRIC-03/04/05/07`, `TOOL-06` daemon reaping, `OBS-09` write sites, and Python 3.11–3.14 local zero-deselect `pytest -n auto` all green (`Wave 28.0`).
- [ ] **2. Official Hermes SDK & Zero Core Overrides:** Manifest v2, `hermes_yaml`, `open_persistence_reader`, `ctx.register_session_env`, `resolve_agent_cwd`, `conversation_id`, and zero `Popen`/core monkeypatches (`Wave 28.1`).
- [ ] **3. Lean Ecosystem Synergy:** `quota_cache.json` + `account_usage` + `15%` `@verifier` reserve + `advanced-delegation` route/profile reuse + `ctx.llm` + `agent.acp_client` (`Wave 28.2`).
- [ ] **4. Spaces & 3-Tier Brain:** Homeless default-dir Topic Spaces + `.swarm/` 3-layer hot-reload + single-writer `Primary`/`Coordinator`/`Lead`/`Worker` file brain + Lease Fold-Up leaving `0` dead agent folders (`Waves 28.3–28.4`).
- [ ] **5. Long-Horizon Focus & SSH Freedom:** Manus `[COMPASS & FOCUS PULSE]` recitation + Anthropic immutable JSON ledgers + `HANDOVER.md` + **0 arbitrary command blocks** on 100+ command SSH devbox runs (`Waves 28.5, 28.12`).
- [ ] **6. Pyramid Default & Board 2.0:** `pyramid` chain-of-command default + opt-in `room` mode + Concierge `/swarm help|suggest|init|dry-run` + Board 2.0 `@mentions`/`cc:`/`ping`/`huddle`/`⚠️` with 100% Mission Control UI preserved (`Waves 28.6–28.7`).
- [ ] **7. All 12 Topologies & Workflows:** Coupling-Aware `P4-Ring`/Workstreams/Contracts/Bounties/`@chore` + all 12 canonical orchestration modes + `critical_steps` telemetry + Casting Director + `blind_round` Anti-Fold Dissent (`Waves 28.8–28.10`).
- [ ] **8. All-Worlds & Document Verification:** 4 verification postures + `anti_slop` + `prose_math` + pure-stdlib `doc_file_auditor.py` (`.xlsx`/`.docx`/`.pptx`) + word-level prose redlines (`Wave 28.11`).
- [ ] **9. Memory Immunity & Steward RSI:** `ASI06` trust-tier firewall + `.swarmpack` quarantine + Anti-Entropy Typo Canonicalizer + keyed-slot compaction (`0 = unlimited`) + 6 `@warden`-policed RSI Stewards with 3-Run Canary auto-revert (`Waves 28.13–28.16`).
- [ ] **10. `SkillsBench` & Radix KV Physics:** `L3` executable skills + `/swarm eval` paired ablation + `AX v2` 1-turn compound `hive_submit` + `tool_request` middleware + 60KB→3KB log distillation + `>=90%` 16-agent Radix 3-Strata prefix sharing (`Waves 28.17–28.19`).
- [ ] **11. Zero-Fatigue Review & Universal Surfaces:** 🔴/🟡/🟢 Attention-Zone Receipts + Inline Diff Workbench + Visual Outbox Tray + Standalone `GET /ui` + scoped Slack/Telegram buttons + 8-Hook `Hermes Kanban` + `/blueprint` Watchtowers + `en`/`ar` RTL (`Waves 28.20–28.21`).
- [ ] **12. Marketplace & Truth Gate:** Every wave commit CI-green; `verify_doc_truth.py`, `check_tool_namespaces.py --theirs`, `hermes plugins doctor --ci`, and `hermes plugins validate --install-deps` exit `0`; `SwarmBench v28` `46/46 PASS` (privacy-clean via `redact.py`); 4 Real-Model Live Labs recorded (`Waves 28.22–28.23`).