# Changelog

All notable changes to `hermes-swarm` are documented in this file. This project follows [Semantic Versioning](https://semver.org/).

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
