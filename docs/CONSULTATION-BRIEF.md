# `hermes-swarm` v23.0.0 — Independent Frontier Architecture Consultation Brief

- **Owner:** Mahdi Almiskin (`hermes-swarm-native`)
- **Audience:** Independent frontier architecture consultant (read-only analysis + concrete decomposition/hardening plan; **zero code edits**).
- **Date / Baseline:** `2026-12-10` (`2026-12-10T08:44:19Z`) · Repo `C:\Users\mahdi\Projects\MAHDI-AQ\hermes-swarm-native` · Branch `v23-production-hardening` · `HEAD 87df413` · Manifest `version: "23.0.0"` · `Board API v3`.
- **Evidence Convention:** Every metric, bug, and line reference below is `[observed]` directly from the `v23.0.0` source tree and the six verified architecture dossiers (`docs/architecture/01..06.md`). Open design choices are marked `[question]`.

---

## §1 Context, Hard Constraints & Measured Baseline

`hermes-swarm` grew from a single-file v7 plugin into an `~82.7K`-LOC multi-agent orchestration, verification, worktree-isolation, and Desktop mission-control platform across `v7`–`v23` without breaking its core architectural vow: **100% plugin-only, zero edits to `hermes-agent` core**. That rapid feature growth succeeded functionally, but concentrated `57.5K` Python LOC and `24.3K` Desktop JS LOC into a handful of large modules (`tools.py`, `bus.py`, `loop_driver.py`, `board_state.py`, `plugin_api.py`, `hooks.py`, `03-mascot.js`, `07-overview.js`), introduced minor schema/config drift, and exposed scaling bottlenecks at 50–200+ concurrent agents.

### Measured Baseline (`2026-12-10`, `HEAD 87df413`)

| Surface | Baseline / Current Measurement | Notes |
|---|---:|---|
| **Runtime & Packaging Total** | **`82,701` LOC** *(`82,711` L exact)* | Zero `hermes-agent` core files touched; zero `antigravity-hermes-bridge` imports |
| **Backend Python (`packages/plugin/`)** | `20` files (`57,416` L baseline / `57,488` L exact) | Top 6: `tools.py` (`9,103`), `bus.py` (`8,687`), `loop_driver.py` (`7,669`), `board_state.py` (`7,434`), `plugin_api.py` (`4,676`), `hooks.py` (`4,629`) |
| **Desktop JS (`packages/desktop/`)** | `14` `src/*.js` -> `plugin.js` (`24,356` L baseline / `24,321` L exact) | Plus `build.mjs` (`35` L) and `.hermes-package.json` (`6` L); zero npm build dependencies |
| **Manifest, Skills, Scripts** | `plugin.yaml` `202` L · `skills/*` `156` L (`161` L exact) · `scripts/*` `494` L | `9` `hive_*` tools (`3,570.25` est. deferred tokens), `18` hooks, `6` slash commands, `2` skills + `6` references (`16,224` chars) |
| **Verification Suite** | `240 passed / 2 skipped` (`30` pytest modules) + `surface.test.mjs` (`2,172` L) + `browser_verify.mjs` (`4,067` L) | Plus `scripts/check_tool_namespaces.py` (`9` `hive_*` vs `7` `swarm_*` disjointness), `integration_probe.py`, `live_ws_probe.py` |

### Hard Constraints (Non-Negotiable)

1. **100% Plugin-Only:** Zero modifications to `hermes-agent` core; zero imports or runtime dependencies on `antigravity-hermes-bridge` (`hive_*` vs `swarm_*` must remain strictly disjoint).
2. **Net Complexity & LOC Reduction:** Any proposed decomposition or hardening must yield fewer hidden couplings, zero dead abstractions, and a simpler mental model — **no new governance framework or extra rule layers**.
3. **Preserve Hardened Invariants:** `CS-1`, `CS-2`, `B1-SEC`, `A2-REG`, `C1–C5`, `B2–B5`, `E1–E4`, `G1-BYP`, `G2`, `D1/D2`, `0 = unlimited`, `?mode=ro` read routes, strict human-only `needs_you`, anti-self-judge QA, and `O(1)` cold-session dormancy must remain intact.
4. **Cross-OS Compatibility:** Must run cleanly on Windows 11 (`MAX_PATH`, NTFS junctions/ADS, `SQLITE_BUSY`, file-locked upgrades) and POSIX (Linux/macOS).

---

## §2 Complete Architecture Documentation Map

Read in this order for full context without re-crawling the repository:

1. **`docs/ARCHITECTURE.md`** — Authoritative `23.0.0` Master Architecture: executive summary, full file & LOC inventory, 7-layer data flows, invariant matrix.
2. **`docs/architecture/system-diagram.html`** — Standalone dark-themed inline SVG topology showing Host/Desktop, Security Perimeter (`pre_tool_call` / `intent_guard` / Tier-3 / Claims), Bus/Transport strip (`Board API v3` / `EventHub`), Execution Plane (`PersistentRunner` / Worktrees / Watchdog), and Persistence Plane (`swarm.db` v8 / `session_lineage.db` / CAS / `playbooks.db`).
3. **`docs/BOARD-API.md`** — Complete `API_VERSION = 3` (`"v": 3`) HTTP/SSE/WS contract (`15` routes), auth/lineage fencing, and exact `/state` schema.
4. **Six Subsystem Architecture Dossiers (`docs/architecture/`):**
   - `01-runtime-hooks-and-guards.md` — `__init__.py`, `runtime_state.py`, `hooks.py`, `intent_guard.py`, `commands.py`, `policies.py`, `path_utils.py`.
   - `02-storage-bus-dag-claims.md` — `store_schema.py`, `legacy_v6_migrate.py`, `bus.py`, `playbooks.py`.
   - `03-execution-runner-worktrees-watchdog.md` — `loop_driver.py`, `watchdog.py`, `domain_packs.py`, `event_hub.py`.
   - `04-tools-schemas-and-skills.md` — `schemas.py`, `tools.py`, `plugin.yaml`, `skills/swarm*`, `check_tool_namespaces.py`.
   - `05-board-api-transport-telemetry.md` — `board_state.py`, `dashboard/plugin_api.py`, `EVENT_HUB`, `LIVE_TELEMETRY`, `/flamegraph`, `/replay`/`/fork`.
   - `06-desktop-cockpit-packaging-tests.md` — `packages/desktop/src/01..14.js`, `build.mjs`, `scripts/install.py` / `uninstall.py`, 3-tier verification pyramid.

---

## §3 Verified Code-Level Tensions, Coupling & Bugs Surfaced During Exploration

Every item below was directly observed in the `v23.0.0` source during dossier authoring:

### 3.1 Concrete Bugs & Disconnected Loops

1. **`_STALE_WRITE_LOCKOUT_RE` Cold-Session Leak & Failed-`patch` Misdirection (`hooks.py:77-80, 3362-3370`):**
   - `post_tool_call` runs `if em["is_write"] and _result_is_error(...): if _is_stale_write_lockout_result(...): _rs._role_hint_put(session_id, "[swarm] write_file hit a Windows read-tracking lockout ...")` inside `if session_id:` **with no `is_swarm` or opt-in guard**.
   - In a completely cold non-swarm session, a failed `write_file` or `patch` queues a `[swarm]` hint; on the next turn `_on_pre_llm_call` (`hooks.py:3896`) sees non-empty `role_hint`, defeats `_KNOWN_COLD_SESSIONS` O(1) short-circuit, refreshes config, opens SQLite (`3955-3957`), and injects `[swarm]` text. Additionally, because `"patch" in WRITE_TOOLS`, a failed `patch` receives a misleading hint advising `"use patch(...)"`. *(Successful `patch` partial-view warnings do not trigger it because `_result_is_error` returns `False`.)*
2. **Missing `bus.retention_pass` (`hooks.py:1314` vs `bus.py:1061`):**
   - `plugin.yaml` (`retention_days: 14`) and `runtime_state.py` configure `bus.set_retention_days(eff_retention)`, and `hooks.py:1314` calls `getattr(bus_m, "retention_pass", None)(conn)` on every `subagent_start`, **but `retention_pass` does not exist in `bus.py`**. Closed partitions, `blobs/`, `events`, `audit_chain`, `claim_history`, and closed `scopes` are never auto-pruned (only `post_msg` trims `messages` past `RETAIN_MESSAGES = 5000` on closed scopes).
3. **Disconnected Tier-3 Interactive Approval Persistence (`hooks.py:2306, 2366, 4391`):**
   - `_check_tier3_gate` checks `bus.pending_action_list(..., status="approved")` and `getattr(bus_m, "approval_has_valid", None)` — **but `approval_has_valid` does not exist in `bus.py`**, and `_on_post_approval_response` (`hooks.py:4391`) only clears `LIVE_ACTIVITY` without persisting an approval row into `pending_external_actions`. Host interactive approvals therefore do not survive retries unless explicitly resolved via `hive_scope(approval_resolve)`.
4. **`bus.post_msg` Omitting `owner_session` on CAS Spills (`bus.py:3713`):**
   - `post_msg()` calls `blob_store_bytes(..., root_id, ..., db_path=_conn_db_path(conn))` without passing `owner_session`, causing auto-spilled >64 KB message blobs on central/mixed DBs to land in `<bus_root>/blobs/` rather than `<partition>/blobs/`, complicating owner partition cleanup.
5. **`sanitize_playbook_guidance` Tuple Stringification (`tools.py:5680`, `loop_driver.py:2415`):**
   - `playbooks.sanitize_playbook_guidance(text)` returns `tuple[bool, str]` (`(True, cleaned)` or `(False, reason)`). Both `tools.py:5680` and `loop_driver.py:2415` wrap the return in `str(san_fn(...) or "").strip()`, persisting and injecting literal `"(True, 'Lane ...')"` strings.
6. **`step_cancel` `'skipped'` vs Fallback `'cancelled'` Skew (`bus.py` vs `tools.py:8723`):**
   - `bus.step_cancel()` writes `status='skipped'` (+ `work_packet_json.cancelled=True`) and `bus.STEP_STATES` omits `'cancelled'`, while `tools.py:8723` fallback calls `_mark_step_terminal(..., "cancelled")` and `board_state.py` accepts `'cancelled'` as terminal.
7. **`_ORACLE_BUILDER_ROLES` & Judge Scratch Gaps (`hooks.py:2190, 2974-2975`):**
   - `_ORACLE_BUILDER_ROLES` (`{"coder", "refactor", "frontend", "backend", "fullstack", "mobile", "systems"}`) omits canonical writable builders `debugger`, `perf`, `devops`, `designer`, `refinery`, `chore`, and `architect` (bypassing `_oracle_tamper_reason`), while listing 6 names absent from `policies.ROLE_ALIASES`. Separately, `hooks.py:2974` omits `"security"` from its explicit judge tuple and sets `allow_scratch_only=False` whenever a judge has `review_paths` (`allowed_paths` non-empty, `hooks.py:2975`).
8. **Dead `_ToolCtx` & Hot-Path Reflection (`tools.py:509-607`):**
   - `_ToolCtx` / `_open_tool_ctx` was written to centralize `_unwrap_args` + `_connect_for_session` + `_resolve_scope_id` + cleanup, **yet zero handlers call it**; all 12 handlers duplicate connection/auth/cleanup boilerplate and repeatedly run `inspect.signature(_bus.*)` per tool call.
9. **Loose-In Schema vs Handler Drift & Bloat (`schemas.py` vs `tools.py` vs `test_v23`):**
   - Hermes `validate_deferred_call_args` runs `jsonschema` against `schemas.py` (`additionalProperties` left open, `required: []` on 5 tools). Actively handled parameters are missing from `schemas.py`: `hive_task(plan_steps)` `steps` (`tools.py:8593`) and `step_id` (`8707`); `hive_scope` `status`/`decision`/`reason`/`campaign_id`/`limit`/`include_vision`/`include_messages`; `hive_post` `kind`; `hive_submit` `step_id`/`status`/`verdict`; `hive_inbox` `advance`; `hive_spawn` `isolation_mode`/`evidence_cmd`; and `HIVE_SPAWN.workers.items.properties.role` lacks `enum: _ROLES_ENUM`. Additionally, `test_v23_production_hardening.py:602` passes `line_start=2` to `hive_artifact(annotate)` which `tools.py:7910` silently ignores (`anchor` only), and `hive_scope(status)` defaults to `compact=False, limit=0`, risking context bloat on 32+ worker swarms.
10. **Config & Default Deltas (`plugin.yaml` vs `policies.py` vs `commands.py` / `tools.py` / `bus.py`):**
    - `plugin.yaml` omits `"off"` in `activation_mode`, omits `minimal`/`managed`/`triad` in `default_topology`, and omits 2 choices each in `mascot_motion` and `default_members_density` compared to `policies.CONFIG_CHOICES`.
    - `commands.py:242` breaks `0 = unlimited` for `default_epoch_cap` via `int(rc.get("default_epoch_cap", 10) or 10)`; `hive_scope(campaign_open)` defaults `max_epochs` to `5` while config defaults to `10`; `bus.py` internal retention fallback is `30` vs `14` in `plugin.yaml`; and modules probe 10+ unlisted legacy config keys (`opt_in_mode`, `max_tree_active_workers`, `swarm_qa_gate_mode`, etc.).

### 3.2 Structural, Scale & Transport Tensions

11. **`LiveMemberStreamStore` `128`-Session Cliff vs Desktop `max(256, active*2)` (`event_hub.py:28, 726` vs `01-state.js:829-848`):**
    - Backend `LiveMemberStreamStore._max` is fixed at `128` sessions, whereas the Desktop client scales dynamically (`Math.max(256, active*2)`) and never evicts active streams. Above 128 concurrent teammates, backend LRU evicts live active streams on token deltas, breaking UI continuity and causing `watchdog._has_live_stream_activity` to return `False`.
12. **`board_state.py` O(N) Rebuild & `audit_verify` Scan (`board_state.py`, `plugin_api.py`):**
    - Every `/state` call and every `0.25s`-coalesced WS wakeup runs `state_payload` (~15–20 SQLite queries across `swarm_bus.db` + `state.db`), scans the entire `audit_chain` (`SELECT * FROM audit_chain ORDER BY seq ASC`) via `audit_verify`, computes all 7 slices, and hashes every slice into `slice_revs`. Moreover, `"overview"` in `_extract_patch_data` bundles 23 keys (`steps`, `claims`, `artifacts`, `scopes_tree`, etc.), defeating narrow diffs; `board_state` and `plugin_api` duplicate `session_model_usage` telemetry rollups; and `GET /flamegraph` ignores `span.*` rows in `events`.
13. **Scale Limits Beyond 50–200 Concurrent Agents & Cross-Process Split:**
    - **Thread-per-worker GIL/memory:** `DaemonThreadPoolExecutor` scales up to `512` OS threads holding full `AIAgent`s and `history` lists in RAM.
    - **Single-DB Write Serialization:** One swarm's workers, coordinator, watchdog, and audit chain serialize on `_run_immediate` (`BEGIN IMMEDIATE`), with `post_msg` doing `MAX(board_seq)` joins + CAS writes + `artifact_add`, `claim_upsert` running O(N²) `_paths_overlap` DP, and `audit_append` querying `ORDER BY seq DESC LIMIT 1` **inside** the write lock. All swarms share global `_LINEAGE_LOCK` on `session_lineage.db`; `playbooks.db` uses unpooled non-WAL mode.
    - **Volatile RAM Control State & Cross-Process Visibility:** `_AIMD_STATE`, `_PAIR_BOUNCES`, `_IN_FLIGHT_STEER_TEXTS`, `_ROOT_OWNERS`, `LIVE_TELEMETRY`, `LIVE_ACTIVITY`, `LIVE_MEMBER_STREAM`, and `EVENT_HUB` live strictly in process RAM — invisible across separate gateway/worker processes and lost on crash/restart.
14. **Cold-Session Hook Overhead & Classifier Asymmetry (`hooks.py`, `intent_guard.py`):**
    - `_on_pre_tool_call` runs JSON/dict unwrapping, Gate 2b path/AST checks, and `_is_primary_disallowed_action` (`hooks.py:2862`) *before* `if not is_swarm:` (`2867`), and `post_api_request`/`api_request_error` skip `_KNOWN_COLD_SESSIONS`. `intent_guard.py` runs `shlex.split(..., posix=True)` (backslash hazard on Windows paths) and inspects inline Python via full `ast.parse` vs regex/substring checks for inline Node/JS.
15. **Desktop Bundle Hygiene, RTL CSS & CI Live Integration Gap (`packages/desktop/`, `scripts/install.py`):**
    - `03-mascot.js` (`4,418` L), `07-overview.js` (`3,828` L), `09-members.js` (`3,320` L), and `10-graph.js` (`3,309` L) share one global lexical scope via raw concatenation in `build.mjs`, which comments `node --check` without executing it and leaves `PLUGIN_VERSION_FALLBACK` hardcoded in `01-state.js`. `12-styles.js` uses physical CSS directional rules despite full `AR` i18n (`13-i18n.js`). `surface.test.mjs` and `browser_verify.mjs` depend on `$HERMES_HOME/hermes-agent` `node_modules` and stub `ctx.rest`/`ctx.socket`, leaving real `plugin_api.py + board_state.py + SQLite + plugin.js` integration untested automatically in CI.

---

## §4 Eight High-Leverage Consultation Questions

1. **Monolith Decomposition (`tools.py` 9.1K L, `bus.py` 8.7K L, `loop_driver.py` 7.7K L, `board_state.py` 7.4K L, `plugin_api.py` 4.7K L, `hooks.py` 4.6K L, `desktop/src/*`):**
   - *Context:* Six Python modules account for `42,203` L (`73%` of Python LOC), tightly coupled via `__init__.__dict__` dual-bindings, `_load_sibling`, shared global locks, and monkeypatched test seams (`_kit.load(...)`).
   - *Options & Tradeoffs:* (A) Split into subpackages (`tools/`, `storage/` + `repos/`, `runner/`, `board/`, `hooks/`) behind thin `__getattr__`/re-export facades preserving `_kit.load` monkeypatches vs (B) class-based services (`SwarmBus`, `HookRuntime`, `ToolContext`) with explicit dependency injection requiring broader test-fixture migration. How should we sequence the split to cut LOC/coupling without breaking `30` pytest modules?
2. **Hook Surface & Intent Classifier Simplification vs Cold-Session Safety (`hooks.py`, `intent_guard.py`, `runtime_state.py`):**
   - *Context:* `18` hooks run hot-path guards; `_STALE_WRITE_LOCKOUT_RE` leaked into cold sessions, Gate 2b + `_is_primary_disallowed_action` run pre-`is_swarm`, `post_api_request` skips `_KNOWN_COLD_SESSIONS`, `_ORACLE_BUILDER_ROLES` drifted from `policies.ROLE_PROFILES`, and `shlex.split(posix=True)` risks Windows `\` false blocks.
   - *Options & Tradeoffs:* (A) Introduce a per-turn/per-call `SessionGuardState` evaluated once (strictly splitting unconditional `CS-1` storage/skill keyword prefilters from active-swarm policy gates) and declarative `RoleProfile` flags vs (B) consolidating hooks further or moving static shell/JS checks into a unified cross-OS lexer.
3. **Scale Beyond 50–200 Concurrent Agents (`loop_driver.py`, `bus.py`, `event_hub.py`):**
   - *Context:* `DaemonThreadPoolExecutor` (`512` threads), GIL contention, `LiveMemberStreamStore` `128`-session eviction, single-DB `_run_immediate` lock hold (O(N²) claims, `MAX(board_seq)` joins, `audit_chain` tail hashing), global `_LINEAGE_LOCK`, and volatile RAM AIMD/bounce/steer state.
   - *Options & Tradeoffs:* (A) Keep `AIAgent` thread pool + shorten SQLite transactions (`scope_counters` row, pre-computed CAS blobs, batched/sharded `events`/`audit_chain`, decoupled active-liveness table in `LiveMemberStreamStore`, persisted AIMD cooldowns) vs (B) move LLM streaming I/O onto an async event loop or multi-process per-`root_swarm_id` worker pool. Where does SQLite WAL + CPython threading actually break first?
4. **Loose-In Schema Ergonomics vs Strict Deferred `jsonschema` Validation (`schemas.py`, `tools.py`):**
   - *Context:* `schemas.py` leaves `additionalProperties` open and `required: []` on 5 tools so LLM aliases pass Hermes `validate_deferred_call_args`, but omits actively handled params (`steps`, `step_id`, `campaign_id`, `kind`, `advance`, `status`, `reason`), silently drops `line_start` in `hive_artifact(annotate)`, retains `LEGACY_TOOL_HANDLERS`, and defaults read tools (`hive_scope(status)`, `hive_inbox`, `hive_artifact(fetch)`) to verbose payloads.
   - *Options & Tradeoffs:* (A) Keep Loose-In `additionalProperties` open while exposing all active params + `workers[].role` enum in `schemas.py` and flipping read tools to `compact=True` defaults vs (B) strict per-action `oneOf` JSON Schemas with explicit deprecation of legacy aliases and `LEGACY_TOOL_HANDLERS`.
5. **Board State Incremental Projections & Tri-Path Transport Consolidation (`board_state.py`, `plugin_api.py`, `event_hub.py`):**
   - *Context:* `state_payload` rebuilds all 7 slices + O(N) `audit_verify` on every `0.25s` WS coalesce tick; `"overview"` ships 23 keys per diff; `WS /ws`, `SSE /events`, and `EventHub` Desktop bridge overlap; `state.db` telemetry queries are duplicated; `/flamegraph` ignores `span.*` events; and cross-process RAM `LIVE_TELEMETRY`/`LIVE_MEMBER_STREAM` are invisible across separate processes.
   - *Options & Tradeoffs:* (A) Table-watermark incremental slice cache (`board_state.py`), lazy/incremental `audit_verify`, splitting `"overview"` into fine slices, retiring/thinning SSE `/events` onto WS + `EventHub`, and unifying `/flamegraph` with `events` vs (B) full event-sourced SQLite projection table (`board_projections`). How should cross-process `LIVE_TELEMETRY`/`LIVE_MEMBER_STREAM` work if gateway and CLI/agent ever split processes?
6. **Cross-OS Worktree & Merge-Queue Reliability (`loop_driver.py`, `path_utils.py`, `bus.py`):**
   - *Context:* Windows `MAX_PATH` `/wt/<sha12>` hashing protects worktree roots but not deep `node_modules`/build paths; `mklink /J` junctions share `.venv`/`node_modules` mutably across parallel lanes; `git add -A` can commit unignored build noise; and `git worktree add`/`merge` contend on `.git/index.lock` and `packed-refs.lock`.
   - *Options & Tradeoffs:* (A) Per-`project_root` git-mutation lock/queue + read-only/isolated dependency overlay + `.gitignore`/allowlist guard before `git add` vs (B) patch-artifact handback without per-worker git worktrees by default (`isolation_mode="shared_claims"`).
7. **Desktop Bundle Pipeline (`build.mjs`), Pixel Mascot Asset Separation (`03-mascot.js` 4.4K L) & RTL Logical CSS (`12-styles.js`, `13-i18n.js`):**
   - *Context:* `build.mjs` raw-concatenates `01..14.js` into a shared scope without running `node --check` or injecting `.hermes-package.json` version; `03-mascot.js` (`150 KB`) mixes static pixel-grid data with runtime WAAPI choreography; and `12-styles.js` mixes physical (`margin-left`, `border-right`) properties with full Arabic (`AR`) i18n.
   - *Options & Tradeoffs:* (A) Keep zero-npm-dep `build.mjs` enhanced with IIFE/module-scope isolation + `node --check` + `.hermes-package.json` version injection + splitting pixel tables (`03a-mascot-data.js`) + CSS logical properties + `dir="rtl"` Playwright pass vs (B) adopting a minimal `esbuild` bundle step (given `esbuild` is already needed by `browser_verify.mjs`).
8. **Packaging, Atomic Upgrades on Windows & Live Gateway Integration Testing (`scripts/install.py`, `packages/*/tests/`):**
   - *Context:* On Windows, `install.py` mirrors in-place (`dirs_exist_ok=True`) over open Hermes Desktop/gateway handles (risking mixed-version Python/JS states mid-upgrade), `retention_pass` is missing, and no CI test boots real `plugin_api.py + board_state.py + SQLite + plugin.js` end-to-end without stubbing `ctx.rest`/`ctx.socket` or relying on `$HERMES_HOME/hermes-agent/apps/desktop/node_modules`.
   - *Options & Tradeoffs:* (A) Staged install + version-marker/atomic swap where unlocked + real `retention_pass` GC design + lightweight FastAPI `TestClient`/uvicorn live-bridge Playwright harness vs (B) keeping current fake-ctx unit/SSR pyramid with expanded contract checks.

---

## §5 Consultant Deliverable Contract & Guardrails

**Output Format (Analysis + Actionable Plan Only — Zero Code Edits):**

- **D1 — Root-Cause Diagnosis & Bug Triage:** Validate/prioritize the 15 verified findings in §3 (distinguishing silent correctness bugs, cold-session safety leaks, scale cliffs, and pure tech debt).
- **D2 — Target Architecture:** Exact module boundaries (Python & Desktop JS), concurrency/SQLite write-path design for `50–200+` agents, incremental Board projection & transport consolidation, schema/tool contract alignment, and Tier-3/retention lifecycle.
- **D3 — Ordered Implementation Plan:** Numbered, dependency-ordered phases executable by an implementer agent from the plan alone — each step specifying exact file paths, net LOC/complexity impact, **acceptance oracle**, and **rollback**.
- **D4 — Explicit Non-Changes & Open Owner Decisions (`<= 5`):** What must *not* be rewritten, plus at most 5 concise tradeoff decisions requiring Mahdi's sign-off.

**Mandatory Acceptance Oracles & No-Regret Invariants:**

- **Zero Core Edits & Namespace Disjointness:** `scripts/check_tool_namespaces.py` exits `0` (`9` `hive_*` vs `7` `swarm_*`); zero imports from `antigravity-hermes-bridge` or edits to `hermes-agent`.
- **Preserved Safety & Behavioral Gates:** `CS-1` (`$HERMES_HOME` isolation), `CS-2` (zero middleware), `B1-SEC` (role-as-tool fallthrough), `A2-REG` (discovery != opt-in, stale tip preservation), `C1–C5` (step adoption, DAG cycles, orphan recovery), `B2–B5` (judge isolation, claim transfer, attachment confinement), `E1–E4` (paged inbox, contracts, `inject_message` safety), `G1-BYP` / `G2`, `D1/D2` (claim history), `0 = unlimited`, `?mode=ro`, strict `needs_you`, anti-self-judge.
- **Verification Floor:** All existing Python tests (`240+` across `30` modules), `packages/desktop/tests/surface.test.mjs`, `packages/desktop/tests/browser_verify.mjs`, and `scripts/install.py --verify` must pass (plus any new live gateway/RTL/retention tests added by the plan).
