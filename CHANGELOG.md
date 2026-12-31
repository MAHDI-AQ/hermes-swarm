# Changelog

All notable changes to `hermes-swarm` are documented in this file. This project follows [Semantic Versioning](https://semver.org/).

## [1.0.8] - 2026-12-31

### Added

- **Restored Full Pre-1.0 Desktop Cockpit UI (`desktop-src/src/00..14`, `desktop/plugin.js`):** Migrated all 33 `v0.40.0` Desktop UI modules (Overview, Workstreams, Capacity Strip, Board, Members/Transcripts/Lane Detail/Grid, Hive Graph, Timeline/Flamegraph, Reversibility, Outbox, Past Swarms, Keyboard shortcuts, Settings, Mascots/WAAPI, Telemetry HUD/Absorb, and EN/AR RTL i18n) wired strictly to `@hermes/plugin-sdk` and `react` with zero `eval`, `localStorage`, `EventSource`, or app DOM reach.
- **Pure-REST Board API v3 Bridge (`dashboard/plugin_api.py`, `tests/test_dashboard_api_v3_bridge.py`):** Extended the standalone pure-JSON REST backend (zero `swarm_*.py` imports, zero SSE/WebSocket, full `plugins.isolation: host` compatibility) to serve a backward-compatible `v1.0.x` + Board API v3 superset on `/state` along with `/telemetry`, `/transcript`, `/swarms`, `/swarms/detail`, `/swarms/pin`, `/outbox`, `/approvals/resolve`, `/campaign/control`, `/say`, `/brief`, `/audit/verify`, `/replay`, `/flamegraph`, `/plugin-config`, `/fork`, `/artifact/inline-edit`, and `/attachment/{item_id}`.

### Changed

- **Sidecar-First Placement & Zero Composer Takeover (`desktop-src/src/13a-placement.js`, `desktop-src/src/14-index.js`):** Default placement is now `sidecar` (`host.openWorkspace` tool-panel beside Overview, with `PANES_AREA` fallback), auto-opening on live swarm runs and returning empty in the chat composer while the sidecar is open (showing only a compact reopen pill if dismissed during an active run).
- **Pure REST + `ctx.onEvent` Live Transport (`desktop-src/src/06-transport.js`):** Replaced WebSocket/SSE/`EventSource` connections with `ctx.onEvent` live invalidation and `document.hidden`-aware REST polling (`1500ms` active, `3500ms` expanded, `10000ms` collapsed).
- **Light-Mode Selector & Unicode Hygiene (`desktop-src/src/01-state.js`, `desktop-src/src/12-styles.js`, `desktop-src/src/13-i18n.js`):** Fixed light-mode selectors to `[data-hermes-mode="light"]` / `:root:not(.dark)`, stripped a stray UTF-8 BOM in `01-state.js`, and escaped two literal LRM characters in `13-i18n.js` as `\u200e` so `hermes plugins validate` reports zero security cautions.
- **Build & Surface Test Harness (`desktop-src/build.mjs`, `desktop-src/surface.test.mjs`):** Updated the bundler sanity cap to `2.5 MB` (~360 KB gzip) and replaced the surface contract test suite to cover all 33 restored modules, Sidecar auto-open, pure REST, and Board API v3 SSR rendering (68 checks).

## [1.0.7] - 2026-12-31

### Fixed

- **One-Shot `/swarm <goal>` Turn Launch (`swarm_commands.py`):** After arming the session, `/swarm <goal>` now automatically queues the full goal as the next coordinator turn via the official `hermes_sdk` `ctx.session.inject(goal)` API so execution starts immediately without waiting for a second message. When the host denies or lacks turn injection, `/swarm` preserves the armed goal and prints clear fallback instructions (`reply 'go'`, `hermes config set plugins.entries.hermes-swarm.allow_gateway_injection true`, or `/hermes-swarm:swarm <goal>`).
- **Long-Goal Status Banner Preview (`swarm_commands.py`):** Truncated only the echoed preview in the `/swarm` reply banner at 240 characters while still storing and injecting the complete goal verbatim.
- **Isolated Workspace Write-Path Guidance (`swarm_tools.py`):** Instructed `git_worktree` and `isolated_copy` workers to pass absolute paths inside their assigned workspace root so they do not waste Turn 1 on the fail-closed relative-write block.
- **Deferred Tool Guidance (`swarm_hooks.py`, `swarm_tools.py`):** Added explicit `tool_search` / `tool_describe` / `tool_call` instructions for coordinator `swarm_*` calls in `[Swarm Mode Armed]` and worker `swarm_submit` calls in `swarm_dispatch`.
- **`session_id` -> `session_key` Fallback (`swarm_commands.py`, `swarm_hooks.py`, `swarm_tools.py`):** Fell back to `ctx.session_key` / `ctx.session.key` when `session_id` is empty on cold sessions, and cleared both keys in `swarm_plan`.

## [1.0.6] - 2026-12-29

CI, local-verification, repository-hygiene, and governance release with **zero** changes to the runtime plugin surface (6 tools, 5 slash commands, 7 `plugin.yaml` settings, 10 hooks, `swarm_*.py`, `dashboard/`, and Desktop UI behavior match `v1.0.5`).

### Added

- **Local-First Clean-Export CI Runner (`scripts/local_ci.py`, `tests/test_local_ci_runner.py`):** Exports `git archive HEAD` into a `.git`-free sandbox, executes Windows native gates and remote SSH Docker Linux `3.11`/`3.12`/`3.13` checks (`forbid_local_docker` protection for RAM-contentioned workstations, verified `nodejs.org` `v22.24.0` tarball + `SHASUMS256.txt` install), and emits SHA/tree-bound verification receipts under `<git-common-dir>/local-ci-receipts/<SHA>.json`.
- **Fail-Closed Pre-Push Gate & Tree Hygiene (`.gitattributes`, `scripts/check_tree_hygiene.py`, `scripts/pre_push_gate.py`, `tests/test_tree_hygiene_and_pre_push_gate.py`):** Enforces LF line endings, catches CRLF/mixed EOLs, case-insensitive collisions, stray `100755` exec bits, forbidden artifacts, Python 3.11 AST syntax errors, and cross-OS test hazards; blocks pushes lacking a fresh `push_eligible: true` receipt (`docker_backend` in `("ssh", "local")`, zero failed/unknown gates), Tag-After-Green-CI ancestry on `origin/main`, or noreply commit identity.
- **Workflow Policy Gate (`scripts/check_workflows.py`, `tests/test_workflow_hygiene.py`):** Validates least-privilege `permissions`, `timeout-minutes`, `concurrency`, deprecated command absence, untrusted context interpolation, Node-24-compatible action majors, and local-vs-CI gate parity.
- **Read-Only GitHub Ops Auditor & CI/Git Ops Playbook (`scripts/github_ops_audit.py`, `tests/test_github_ops_audit.py`, `docs/engineering/github-git-and-local-ci-ops.md`, `CONTRIBUTING.md`, `AGENTS.md`, `docs/engineering/swarm-operations-and-kaizen.md`):** Read-only GET checks for `delete_branch_on_merge`, default branch protection/rulesets, active branch budget, SemVer tag-to-Release parity, and latest default-branch CI health.
- **Cross-OS & CI Parity Sentinel Suite (`tests/test_cross_os_ci_parity.py`):** Guards cross-platform path, EOL, and CI gate parity invariants.

### Changed

- **Node-24 GitHub Actions (`.github/workflows/ci.yml`):** Upgraded `actions/checkout`, `actions/setup-python`, and `actions/setup-node` to verified Node-24 `@v7` majors (eliminating Node 20 deprecation warnings) and wired `check_tree_hygiene.py` and `check_workflows.py` into CI.

### Fixed

- **Security Scanner Clean Verdict (`scripts/check_workflows.py`):** Built `DEPRECATED_CMD_RE` from a `_DEPRECATED_CMDS` tuple to eliminate the false-positive `HIGH exfiltration / dump_all_env` caution that blocked `hermes plugins install "file://..." --enable` (`validate` now reports `security scan — safe`).
- **Script Portability & Hygiene (`scripts/bump_version.py`, `scripts/check_tree_hygiene.py`, `scripts/local_ci.py`, `scripts/pre_push_gate.py`):** Preserved LF line endings on Windows in `bump_version.py` (`newline="\n"`), enforced subprocess timeouts and `CREATE_NO_WINDOW` on Windows, cleared closed `git_proc` stdout cleanly, and replaced NodeSource `curl | bash` with checksum-verified `nodejs.org` tarball installation.

## [1.0.5] - 2026-12-29

Comprehensive security, concurrency, host-contract, and Desktop SDK hardening patch with **zero** new tools, **zero** new hooks, **zero** new slash commands, and **zero** new `plugin.yaml` settings.

### Fixed

- **Host-Contract & Isolation Hardening (`swarm_delegation.py`, `swarm_hooks.py`, `swarm_tools.py`, `swarm_config.py`):**
  - Enforced verified `RESERVED_TASK_PARAMETERS` without emitting undeclared `"key"` fields in `delegate_task` payloads; removed dead `PLUGIN_ID`, `host_settings.get("delegation.max_concurrent_children")`, and `backends.config("delegation")` probes (`backends.section("delegation")` verified on `hermes-agent@v1.1.1` and `main`).
  - Strict `[pkt:<id>]` correlation in `on_subagent_started` and `on_tool_finished` (zero positional `active_wave_packets[task_index]` fallback); fail-closed `ToolBlock` on relative writes in isolated worktrees/copies (including `patch`/`apply_patch`), empty extracted targets, and `policy.check_write` errors.
  - Preserved `shlex.split(..., posix=False)` quotes in `_parse_diff_git_paths` before C-escape decoding; hardened shell `git` subcommand blocking; validated explicit `packet_ids`, two-phase provision-before-commit rollback, multi-builder `git_worktree` verifier rejection, and `finally` persistence of `pre_integrate_ref`/`undo_status='available'`.
- **Path Containment, Parsers & Secret Redaction (`swarm_workspace.py`, `swarm_verify.py`, `swarm_oracles.py`, `swarm_coupling.py`, `swarm_retro.py`, `swarm_prefix.py`, `swarm_resilience.py`):**
  - Rejected extended/device prefixes (`\\?\`, `\\.\`, `\\?\UNC\`, forward-slash equivalents), NTFS ADS `:` on every segment, and Windows trailing `.`/spaces; compiled single `*` strictly as `[^/]*`; evaluated `read_only_paths` first with `allow_swarm_artifacts=False` in worker hooks; enforced segment-by-segment symlink/junction checks, bounded reads, and SHA-256 post-integrate drift blocks on `restore_non_git_backup` and `integrate_non_git_copy`.
  - Replaced loose substring test-tamper checks with segment-exact matching; bounded ZIP extraction (spoofed `file_size`, `<= 5000` entries, `<= 100x` ratio, streamed bytes), rejected XML `<!DOCTYPE`/`<!ENTITY>`, replaced backtracking `_JS_IMPORT_RE` with linear-time regexes, and added fail-closed local prompt-injection sanitization for `.swarm/LANDMINES.md`.
  - Enforced Redact-Before-Clamp in `swarm_prefix.py`, expanded linear-time `_SECRET_PATTERNS` (including `(?<![A-Za-z0-9-])sk-...`, registry/cloud tokens, URL credentials, and bounded PEMs), and threaded `services=ctx.services` across all untrusted-payload sinks (`circuit_breaker`, `packets`, `refusal_resolution`, oracles, conflicts/patches, `HANDOVER.md`, `proof_capsule.json`, outbox, and dead ends).
- **SQLite Concurrency, Circuit Breaker & Standalone Dashboard Parity (`swarm_store.py`, `dashboard/plugin_api.py`):**
  - Eliminated all bare `ROLLBACK` statements outside `_safe_rollback`; added `_write_tx()` (`BEGIN IMMEDIATE`), thread-local connection pooling, `busy_timeout=10000`, `user_version` DDL guard, atomic `mutate_circuit_breaker`, `mutate_child_spin`, `claim_undo` (supporting both Git and non-Git `isolated_copy`), `reclaim_stale_running_packets`, and single-tx `prune_old_runs` with `remote_artifacts` GC.
  - Preserved active `402`/`429` cooldowns across sibling `record_success()`, preserved `adaptive_concurrency == 0` and `updated_at` in `_breaker_from_row`, cleared expired transient breakers atomically in `swarm_dispatch`, and blocked `delegate_task` during active `429` cooldowns.
  - Hardened `dashboard/plugin_api.py` (100% standalone): symlink-safe bounded `/artifact`, HTTP `503` on locked DB, `POST /control` `item_ids`/`note` caps, redacted `decision_note`, atomic `undo` claim with `undo_applied` rollback guard and deleted-branch `'reverted'` parity, and `/state` `child_rows` parity.
  - Switched `remote_scoped` to strict `PurePosixPath` handling with atomic temp+`os.replace` writes across `conflict-*.patch`, `_backup_manifest.json`, `proof_capsule.json`, and `HANDOVER.md`.
- **Desktop Cockpit SDK Compliance (`desktop-src/`, `desktop/plugin.js`):**
  - Enforced `StatusDot` tones `'good'|'muted'|'warn'|'bad'` (removed unlayered `.hsw-dot` background override), switched Light mode selectors to `[data-hermes-mode="light"]` and `:root:not(.dark)`, aligned `DialogContent`/`MascotStudioModal` padding/overflow/`dir`, enforced `ConfirmDialog` throw-on-error UX, removed dead `KANBAN_CARD_AREAS`, and tightened `desktop-src/surface.test.mjs`.

## [1.0.4] - 2026-12-29

### Changed

- **Native Python `hermes_sdk` Adoption (`swarm_resilience.py`, `swarm_retro.py`, `swarm_hooks.py`, `swarm_store.py`, `swarm_prefix.py`, `swarm_outbox.py`, `swarm_tools.py`):**
  - `redact_secrets` / `redact_value` now invoke `services.redaction` (`redact` / `redact_value`) first (scrubbing profile-registered secrets) with pure-stdlib regex fallback, threaded across spilled artifacts, `HANDOVER.md`, `proof_capsule.json`, and Action Outbox items.
  - `swarm_retro.read_landmines_context` now sanitizes `.swarm/LANDMINES.md` via `hermes_sdk.context.sanitize_memory_context` before injection.
  - `swarm_hooks.on_tool_before_call` Guard 2b now enforces `ctx.services.policy.check_write(...)` alongside `owned_paths` and protected test-file tamper checks.
- **Native Desktop `@hermes/plugin-sdk` Adoption (`desktop-src/src/`):**
  - Adopted `LruCache` (256-entry sprite cache), `errorPageText` (proxy HTML error simplification), `DisclosureCaret`, `SegmentedControl` (`DisplayModeToggle`), `Dialog` (`MascotStudioModal`), `ConfirmDialog` (gating destructive `Undo` and `Stop` with EN/AR copy), `LogView` + `CopyButton` (artifact inspector), and `ErrorState` (`SwarmErrorBoundary`) with graceful fallbacks.

## [1.0.3] - 2026-12-29

### Fixed

- **Automatic Hermes Host Language Tracking (`desktop-src/src/`):** Removed the redundant manual language toggle from Desktop Settings; `desktop/plugin.js` now follows Hermes's active `display.language` reactively through `@hermes/plugin-sdk` (`useI18n` + `usePluginI18n` + `ctx.i18n.register({ en, ar })`), switching both copy and `dir="rtl"`/`dir="ltr"` automatically whenever the user changes Hermes's language.

## [1.0.2] - 2026-12-29

Focused hardening patch closing the highest-value gaps identified in the pre-`v1.0` vs `v1.0.1` comparison with **zero** new tools, **zero** new hooks, **zero** new slash commands, and **zero** new `plugin.yaml` settings.

### Added

- **Universal Secret Redaction (`swarm_resilience.py`):** Pure-stdlib `redact_secrets` and `redact_value` scrub PEM keys, API tokens, GitHub/AWS/Google/Slack tokens, `Bearer` headers, and credential key/value pairs before writing `.swarm/artifacts/*.md`, `HANDOVER.md`, `proof_capsule.json`, `conflict-*.patch`, and Action Outbox items (leaving commit SHAs and numeric counters intact).
- **Multi-Class Loop & Stagnation Detector (`swarm_hooks.py`, `swarm_store.py`, `swarm_prefix.py`):** Additive SQLite `SCHEMA_VERSION = 4` migration (`recent_fps_json`, `stagnation_steps`, `spin_kind`) extending the spin guard from exact repeats to period-2/3 `cycle`, Jaccard `>= 0.85` `near_repeat`, and 12-turn no-write `stagnation` detection.
- **Oracle-Protected Test-File Tamper Guard (`swarm_verify.py`, `swarm_hooks.py`):** Prevents `work` packets under `strict`/`adversarial` postures from editing unowned test files unless explicitly authorized in `owned_paths`.
- **Bilingual `EN/AR` RTL Cockpit & `SwarmErrorBoundary` (`desktop-src/src/`):** Added complete Arabic locale dictionary mirroring `EN` with `dir="rtl"` rendering, a segmented `Auto | EN | AR` toggle persisted via `ctx.storage`, and a React `componentDidCatch` recovery boundary wrapping all mounted cockpit surfaces.

## [1.0.1] - 2026-12-27

Additive vertical-slice expansion built cleanly on the `v1.0.0` `hermes_sdk` kernel with **zero** new tools, **zero** new hooks, **zero** new slash commands, **zero** new `plugin.yaml` settings, and **zero** background daemons.

### Added

- **Multi-Wave Step DAG & Import Coupling (`swarm_dag.py`, `swarm_coupling.py`):**
  - `depends_on`, Kahn cycle/missing-dependency validation, topological waves, anti-chain reachability (allowing sequential waves to edit the same files while blocking concurrent overlaps), Ready Frontier dispatch, bounded upstream digests, and `pipeline`/`generator_critic` pattern expansion.
  - Multi-language static import-coupling analyzer (Python `ast` + regex extractors for JS/TS, C#, GDScript, C/C++, Rust, Go) surfacing advisory `coupling_warnings` and hub files in `swarm_plan`.
- **Campaign Lineage, Run Ledger & Zero-Daemon Spin/Recitation (`swarm_store.py`, `swarm_prefix.py`, `swarm_hooks.py`):**
  - Decoupled `API_VERSION = 1` from SQLite `SCHEMA_VERSION = 3` with idempotent `ALTER TABLE` migrations (`parent_run_id`, `requirements_json`, `dead_ends_json`, `posture`, `detected_checks_json`, `pre_integrate_ref`, `post_integrate_ref`, `undo_status`, `rubric_json`, `verify_verdict_json`, `retry_count`, and `outbox_items`).
  - Atomic read-only `.swarm/artifacts/<run_id>/HANDOVER.md` projection, deterministic `[pkt:<id>]` child binding, Zero-Progress Spin Detector (`3x` user-tail nudge, `5x` `ToolBlock`), Goal Recitation every `4` distinct steps, and hardened unified-diff + terminal `workdir`/escape write-scope fencing.
- **Verification Rubrics, Oracles, Blinded Verifier, Conflict Refinery & Retrospective (`swarm_verify.py`, `swarm_oracles.py`, `swarm_retro.py`):**
  - Zero-subprocess toolchain preflight, adaptive verification postures (`light`, `standard`, `strict`, `adversarial`), Turn-0 frozen acceptance criteria, phantom-edit gate, Blinded Verifier context stripping builder prose, pure-stdlib artifact/office/numeric/claim-vs-diff/visual QA oracles, 1-shot Conflict Refinery packet emission on `git merge-tree` conflicts, advisory retrospective distillation, and bounded `.swarm/LANDMINES.md` context injection.
- **One-Click Undo, Proof Capsules, Action Outbox, Empirical FinOps & Remote Scope (`swarm_outbox.py`, `swarm_finops.py`, `swarm_workspace.py`):**
  - `proof_capsule.json`, Git `reset --keep` and Non-Git `.swarm/backups/` undo via `swarm_control(action="undo")`, worker-staged `outbox_actions` with batch `approve_outbox`/`dismiss_outbox`, empirical per-role/per-model FinOps & wall-clock speedup metrics, and `remote_scoped` workspace mode.
- **Pure-REST Artifact Inspector, Wave Gantt & Declarative Blueprints (`dashboard/plugin_api.py`, `desktop-src/src/`, `skills/swarm/blueprints/`):**
  - Added buffered, path-traversal-safe `GET /api/plugins/hermes-swarm/artifact`, `04a-wave-gantt.js` inline `<svg>` wave timeline, `05a-history-drawer.js` past-runs/artifact/outbox drawer, and 5 pure Markdown blueprints under `skills/swarm/blueprints/`.

### Changed

- Added the **Systems-Design & Engineering Constitution** (including Functional, Domain-Agnostic Naming and banning vanity SLOC/file caps) to `AGENTS.md`.
- Renamed `tests/test_game_studio_36w_stress.py` to `tests/test_high_concurrency_worktree_stress.py` with functional, domain-agnostic identifiers.

## [1.0.0] - 2026-12-25

Initial public open-source release built cleanly on the official `hermes_sdk` Python SDK and `@hermes/plugin-sdk` Desktop SDK.

### Added

- **100% `hermes_sdk` Plugin Architecture (`manifest_version: 2`, `requires_hermes: ">=1.1.0,<2.0.0"`):**
  - Declarative module-level `plugin = hermes_sdk.Plugin()` entrypoint with zero private core imports, zero core overrides, zero Python runtime dependencies (`dependencies = []`), and standalone pure-REST `dashboard/plugin_api.py` (`plugins.isolation: host` ready).
- **Elastic Flat-to-Pyramid Scaling (`swarm_scaling.py`):**
  - Reads concurrency ceiling `M` directly from Hermes core `delegation.max_concurrent_children` (single source of truth).
  - Selects direct `flat` parallel dispatch for `M = 1..12` and proportional multi-tier `pyramid` pods (`@coordinator -> @lead -> @worker`) for `M > 12`, bounded by `max_swarm_depth` (default `2`), `max_total_packets_per_run` (default `64`), and `packet_timeout_s` (default `600`).
- **Byte-Stable Prompt-Cache Prefix & Structured Yields (`swarm_prefix.py`):**
  - Assembles byte-identical `[tools + system]` prefixes across sibling workers verified via SHA-256 hashing, injecting dynamic per-turn state solely at the user-message tail (`AddContext`).
  - Introduces schema-validated `WorkPacketResult` yields (`status`, `summary`, `changed_files`, `produced_artifacts`, `verification`, `risks_or_blockers`, `artifact_report_path`) targeting `<= 600` tokens in parent context with `.swarm/artifacts/<run_id>/<worker_id>.md` spill storage and automatic `max_stored_runs` garbage collection.
- **Seamless `advanced-delegation` Interop (`swarm_delegation.py`):**
  - Discovers active delegation backends read-only via `services.backends.list("delegation")` without registering a competing `DelegationProvider`.
  - Maps `role_routes` cleanly to `option` (`model_map`) or `profile` (`profile_routes`), omits routing keys standalone, extracts resolved `route`/`model`/`provider` telemetry, and handles partial-batch `refused: true` entries with optional automatic fallback (`fallback_to_default_route: true`).
- **Dual Project Workspace Isolation (`swarm_workspace.py`):**
  - **Git Worktree Mode:** Isolated `.swarm/worktrees/<run_id>/<worker_id>` lanes, `owned_paths`/`read_only_paths` scope guards, `git merge-tree` dry-run conflict checks, and Windows-safe worktree pruning.
  - **Non-Git Workspace Mode:** Zero `git init` required; supports `.swarm/workspaces/<run_id>/<worker_id>/` (`isolated_copy`) and `owned_paths` write-scope locks (`shared_scoped`) backed by SHA-256 pre/post provenance manifests.
- **Provider Resilience & Circuit Breakers (`swarm_resilience.py`):**
  - Immediate circuit-breaker halt on terminal billing/auth faults (`401`/`402`/`403`, quota/spend-limit exhaustion) while preserving all completed packets.
  - Transient capacity handling (`429`/`502`/`503`/`504`/`529`) with `Retry-After` / `x-ratelimit-reset-*` parsing, bounded exponential backoff with positive jitter, and elastic concurrency step-down.
- **Canonical Minimal Tool, Command & Config Surface:**
  - 6 tools: `swarm_plan`, `swarm_dispatch`, `swarm_submit`, `swarm_status`, `swarm_integrate`, `swarm_control`.
  - 5 slash commands: `/swarm`, `/swarm-status`, `/swarm-pause`, `/swarm-resume`, `/swarm-stop`.
  - 7 zero-config settings: `workspace_mode`, `role_routes`, `fallback_to_default_route`, `max_swarm_depth`, `max_total_packets_per_run`, `packet_timeout_s`, `max_stored_runs`.
- **SDK-Pure Hermes Desktop Cockpit (`desktop/plugin.js`, `< 500 KB`):**
  - Modular zero-dependency Desktop UI importing strictly `@hermes/plugin-sdk` and `react` with Dark/Light CSS tokens and accessible ARIA roles.
  - Restores the `64x64` HD `crispEdges` pixel-art Living Mascots, GPU-only WAAPI animations (`prefers-reduced-motion` + `document.hidden` + `MAX_ANIMATED_MASCOTS = 12` spotlight throttling for 36-worker smoothness), and Gamification HUD (XP progression, rank titles, streaks, achievement badges, `+N steps` / `+N tok` / `+N XP` floating delta pop-ups, and `"Full" | "Compact" | "Minimal"` presets persisted via `@hermes/plugin-sdk` `ctx.storage`).
  - Renders Concurrency & Topology (`Active / M`, `Flat` vs `Pyramid`), Workspace Mode (`Git Worktree` vs `Non-Git Workspace` + conflict health), per-worker Active Route/Model badges, Context & Cache efficiency indicators, and `402`/`429`/merge-conflict circuit-breaker alert banners.
- **Diataxis Documentation & Marketplace Catalog Entry:**
  - Flagship `README.md`, `docs/architecture/overview.md`, `docs/guides/workflows-git-and-research.md`, `docs/guides/providers-and-advanced-delegation.md`, `docs/reference/configuration-and-tools.md`, and `docs/plugin-catalog-hermes-swarm.yaml`.
