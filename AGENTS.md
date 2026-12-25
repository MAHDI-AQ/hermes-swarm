# hermes-swarm — Agent & Maintainer Instructions

`hermes-swarm` is a 100% plugin-only multi-agent orchestration extension packaged at the repository root as an official Hermes Marketplace unified package (`manifest_version: 2`, `requires_hermes: ">=1.1.0,<2.0.0"`, `requires-python = ">=3.11,<4.0"`, zero Python runtime dependencies).

## Core Architectural Invariants

1. **100% Public `hermes_sdk` Python Surface:**
   - `__init__.py` exports module-level `plugin = hermes_sdk.Plugin()` (never a legacy `register(ctx)` entrypoint).
   - Import strictly from the 14 public `hermes_sdk` modules declared in Hermes's `plugin_api.json` (never internal `hermes_sdk.*` submodules and never core packages such as `agent.*`, `tools.*`, `gateway.*`, `hermes_cli.*`, or `persistence.*`).
   - Never create root-level `tools.py` or `utils.py` files (they collide with Hermes core package names during `--require-sdk` AST analysis). Name runtime modules `swarm_*.py` and use relative imports (`from . import ...`).
   - Never monkey-patch or override Hermes core modules (`no core override` gate).
2. **Host-Isolation Ready Dashboard API:**
   - `dashboard/plugin_api.py` must stay standalone (no other plugin `.py` file imports it) and serve pure JSON REST endpoints (`/api/plugins/hermes-swarm/state`, `/runs`, `/control`) with zero SSE or WebSocket streams so `plugins.isolation: host` remains `host_ready: true`.
3. **SDK-Pure Desktop Cockpit (`< 500 KB`):**
   - Modular ES sources live in `desktop-src/src/*.js` and bundle via `node desktop-src/build.mjs` into `desktop/plugin.js` (`<= 450 KB` target, `< 500 KB` hard cap, strictly under the 1 MB Marketplace single-file cap).
   - `desktop/plugin.js` imports ONLY `@hermes/plugin-sdk` and `react`. Never use `eval`, `new Function`, dynamic `import()`, `window.localStorage`, `EventSource`, `window.hermesDesktop`, `<script>`, native `<select>`, `--ui-bg-input`, or app `[data-slot|tour|sidebar|testid]` selectors.
   - Persist UI preferences (`displayMode: "Full" | "Compact" | "Minimal"`) and gamification progression solely through `ctx.storage`, keep Dark & Light WCAG-readable CSS variables, throttle live WAAPI animations to `<= 12` spotlight workers on large rosters, honor `prefers-reduced-motion: reduce` and `document.hidden`, and never auto-open the Sidecar on idle chats.
4. **Single-Source Concurrency & `advanced-delegation` Interop:**
   - Concurrency ceiling `M` is read directly from Hermes core `delegation.max_concurrent_children` (never duplicated in `plugin.yaml`). `M = 1..12` uses `flat` dispatch; `M > 12` uses proportional `pyramid` pods (`max_swarm_depth`, default `2`).
   - Never register a competing `DelegationProvider`. Inspect backends read-only via `services.backends.list("delegation")` and pass per-task `option` (`model_map`) or `profile` (`profile_routes`) to `delegate_task`, omitting route keys cleanly when standalone.
5. **Byte-Stable Prefix & Compact Structured Yields:**
   - Keep `[tools + system]` static prefixes byte-identical across sibling workers; inject dynamic per-turn state only at the user-message tail (`AddContext` on `turn.before_start`), and never mutate `reasoning_content` or `<think>` blocks.
   - Every worker submits a 7-field `WorkPacketResult` (`status`, `summary`, `changed_files`, `produced_artifacts`, `verification`, `risks_or_blockers`, `artifact_report_path`) targeting `<= 600` tokens in parent context with full logs spilled under `.swarm/artifacts/<run_id>/`.
6. **Dual Workspace Isolation & Provider Resilience:**
   - Support Git Worktree Mode (`.swarm/worktrees/<run_id>/<worker_id>`, `git merge-tree` conflict dry-run, Windows-safe pruning, rejecting `/` and `$HOME`) and Non-Git Workspace Mode (zero `git init`, write-scope locks, SHA-256 pre/post manifests).
   - Trip an immediate circuit breaker on terminal `401`/`402`/`403` billing/quota faults (preserving partial completed packets), and use `Retry-After` + bounded exponential backoff with jitter + elastic step-down on `429`/`502`/`503`/`504`/`529`.
7. **Single-Source SemVer Versioning & Clean Packaging:**
   - `plugin.yaml` is the single canonical source of truth for version (`X.Y.Z`, starting at `1.0.0`). Always update versions via `python scripts/bump_version.py` — never hand-edit version carriers or hardcode semver literals in runtime `.py` files.
   - Never commit `.hermes-package.json`, a root `package.json`, `.venv*`, `.swarm/`, `.worktrees/`, or `.plugin-under-test.mjs`. Keep `desktop/plugin.js` tracked and up to date.

## Canonical `v1.0.0` Public Surface

| Surface | Entries |
|---|---|
| 6 Tools | `swarm_plan`, `swarm_dispatch`, `swarm_submit`, `swarm_status`, `swarm_integrate`, `swarm_control` |
| 5 Slash Commands | `/swarm`, `/swarm-status`, `/swarm-pause`, `/swarm-resume`, `/swarm-stop` |
| 7 Settings (`plugin.yaml`) | `workspace_mode`, `role_routes`, `fallback_to_default_route`, `max_swarm_depth`, `max_total_packets_per_run`, `packet_timeout_s`, `max_stored_runs` |
| Bundled Skill | `skills/swarm/SKILL.md` |

## Required Verification Gates

Every change must exit `0` across these commands before commit or push:

```bash
pytest tests -q --tb=short
python scripts/bump_version.py --check
python scripts/verify_doc_truth.py
node desktop-src/build.mjs
git diff --exit-code -- desktop/plugin.js
node desktop-src/surface.test.mjs
hermes plugins validate . --require-sdk --install-deps
hermes plugins doctor . --ci
```

## Isolated Live Testing

Test live plugin behavior only inside a throwaway `HERMES_HOME` directory — never mutate an operator's primary Hermes configuration:

```bash
HERMES_HOME=/tmp/hermes-swarm-test hermes plugins install "file://$PWD" --enable
HERMES_HOME=/tmp/hermes-swarm-test hermes plugins doctor hermes-swarm --ci
```

Remove the throwaway directory after verification so no temporary state or credentials remain on disk.
