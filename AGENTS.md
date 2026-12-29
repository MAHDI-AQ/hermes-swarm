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

## Systems-Design & Engineering Constitution

`hermes-swarm` is a public Marketplace meta-system running on top of an evolving host (`NousResearch/hermes-agent`). Every contributor and AI agent must enforce architectural cohesion, host-boundary discipline, and evidence-gated evolution over speculative feature velocity.

### 1. Composable Kernel vs. Projection Surfaces (Single-Owner Map)

All runtime behavior is partitioned into **orthogonal kernel primitives** and **thin projection surfaces**. Business logic, state transitions, and isolation rules must live inside their single owning primitive and never leak into projection surfaces or duplicate across modules:

| Layer | Owning Module(s) | Single Responsibility & Boundary |
|---|---|---|
| **Topology & Admission Primitive** | `swarm_config.py`, `swarm_scaling.py` | Pure deterministic sizing from host `M = delegation.max_concurrent_children` (`flat` vs `pyramid` vs `elastic`), depth guards, and packet circuit breakers. Zero I/O side effects. |
| **Dependency DAG Primitive** | `swarm_dag.py`, `swarm_coupling.py` | Pure multi-wave DAG validation (Kahn acyclicity, wave assignment, anti-chain reachability for sequential `owned_paths`), Ready Frontier selection, bounded upstream digests, and advisory multi-language import-coupling analysis. Zero SQLite or daemon state. |
| **Verification & Oracle Primitive** | `swarm_verify.py`, `swarm_oracles.py`, `swarm_retro.py` | Zero-subprocess toolchain preflight, Turn-0 rubrics, phantom-edit/submission gates, blinded verifier context stripping, pure-stdlib artifact/office/numeric/visual oracles, advisory retrospective, and bounded `.swarm/LANDMINES.md` reader. |
| **Workspace Transaction Primitive** | `swarm_workspace.py` | Git worktree, Non-Git (`shared_scoped` / `isolated_copy`), and `remote_scoped` provisioning, `owned_paths` scope enforcement, `git merge-tree` and SHA-256 manifest conflict checks, conflict patch spillover, backup/undo rollback, and Windows-safe cleanup. |
| **Prefix & Bounded-Yield Primitive** | `swarm_prefix.py` | Byte-stable `[tools + system]` prefix hashing, user-message tail `AddContext` assembly (coordinator runtime state, child goal recitation, spin nudges), and `<= 600`-token `WorkPacketResult` compaction with `.swarm/artifacts/<run_id>/` spillover. |
| **Run, Outbox & FinOps State Machine** | `swarm_store.py`, `swarm_outbox.py`, `swarm_finops.py` | Authoritative SQLite coordination store (`runs`, `packets`, `child_sessions`, `telemetry`, `circuit_breaker`, `armed_sessions`, `outbox_items`) with deterministic, idempotent state transitions, additive `SCHEMA_VERSION` migrations, empirical FinOps aggregation, and read-only `HANDOVER.md` projection. |
| **Resilience & Route Interop Primitive** | `swarm_resilience.py`, `swarm_delegation.py` | Terminal (`401`/`402`/`403`) circuit breaking (preserving completed packets), transient (`429`/`502`/`503`/`504`/`529`) `Retry-After` backoff and step-down, and read-only `advanced-delegation` route pass-through. |
| **Thin Projection Surfaces** | `swarm_tools.py`, `swarm_commands.py`, `swarm_hooks.py`, `dashboard/plugin_api.py`, `desktop-src/` -> `desktop/plugin.js`, `skills/swarm/SKILL.md` | Stateless adapters projecting tool calls, slash commands, lifecycle hooks, pure JSON REST snapshots, Desktop cockpit UI, and coordinator prompting policy onto the kernel primitives. |

### 2. The Host-Boundary Test (Mandatory Before Designing Any Feature)

Before proposing or implementing any capability, evaluate these four gates in order. Stop at the first match:

1. **Does Hermes Core or `advanced-delegation` already own this domain?** (LLM client transport, credentials, prompt-cache breakpoints, subagent execution loop, model/profile routing, long-term memory, session storage). If **yes**, reject in `hermes-swarm`; compose with the public `hermes_sdk` contract or propose it upstream to `NousResearch/hermes-agent`.
2. **Can this be expressed as coordinator or worker policy in `skills/swarm/SKILL.md` or documentation?** (Task decomposition heuristics, reviewer assignment patterns, verification habits, conflict-recovery playbooks). If **yes**, implement in `SKILL.md` only with zero Python/JS runtime code.
3. **Can this be solved by composing or tightening an existing kernel primitive without expanding the public surface?** (Keep tools at 6, slash commands at 5, and `plugin.yaml` settings at 7 unless justified). If **yes**, refine the owning primitive additively.
4. **Does it require a new public tool, slash command, or `plugin.yaml` setting?** Default answer is **NO**. Every extra tool increases static prompt-prefix token cost on every worker turn and degrades tool-selection accuracy; every extra setting multiplies the support matrix. New public surface requires explicit maintainer approval and proof that optional fields or auto-detection cannot express it.

### 3. Pre-Coding Architecture Spine (Gate for Non-Trivial Changes)

For any change beyond an obvious single-owner bug fix, establish this 6-point contract before writing implementation code:

1. **Observed Evidence:** Which real workload, reproduction trace, or host SDK change triggered this work? (Reject purely speculative wishlist items.)
2. **Single Owner:** Which kernel primitive (or thin surface) owns the state and decision?
3. **Public Surface & Migration Impact:** Confirm zero breaking changes to existing `plugin.yaml` configs, 6 tool schemas, 5 slash commands, REST payloads, and `swarm.db` rows (SQLite schema changes must be additive and backward-compatible).
4. **Failure & Concurrency Invariant:** What happens on partial worker failure, `402`/`429` mid-wave, process restart, concurrent SQLite hook writes, and Windows file-handle locks?
5. **Rejected Alternative:** Name at least one simpler alternative (including `SKILL.md`-only or doing nothing) and state the concrete reason it failed.
6. **Fail-Capable Oracle:** Define the exact automated check or test that fails before the change and passes after it.

### 4. Module Discipline & Quality Metrics (No Vanity Caps, No Sideways Sprawl)

Judge code health by architectural invariants and physical protocol budgets, never by arbitrary file-count or SLOC ceilings:

| Decision Rule | Enforcement Standard |
|---|---|
| **No Arbitrary SLOC or File-Count Caps** | Never golf code, delete edge-case guards, or merge unrelated domains into god-files to satisfy an invented line or file quota. Volume is not entropy; coupling and duplicate state ownership are. |
| **Enforce Physical Protocol Budgets** | Strictly enforce real external budgets: `desktop/plugin.js < 500 KB` (`<= 450 KB` target), `WorkPacketResult <= 600` parent context tokens, `STATIC_SWARM_SYSTEM_SECTION <= 2400` chars, and `<= 12` concurrent WAAPI-animated spotlight cards. |
| **When to Extend an Existing `swarm_*.py` Module** | Default path whenever the change belongs to an existing primitive's domain and keeps the dependency graph acyclic (`config/scaling/resilience -> prefix/workspace/delegation/dag/store -> hooks/tools/commands -> __init__`). |
| **When to Split or Add a `swarm_*.py` Module** | Only when a primitive exceeds a single coherent responsibility or needs an isolated pure-stdlib sub-module to keep the import DAG acyclic — never to bolt on a parallel state store or shadow subsystem. |
| **When to Say No** | Reject pass-through wrappers, dead feature flags, speculative plugin-within-a-plugin registries, unexercised config knobs, and sideways fallback tables that duplicate `swarm_store.py`. |
| **Functional, Domain-Agnostic Naming** | Name all test files, scripts, functions, and fixtures strictly after the system capability and behavior under test (e.g., `test_pyramid_worktree_dispatch_and_pruning`). Never use arbitrary sprint codes, themed labels, or project names (e.g., `game_studio`, `m36`, `v39`). |

### 5. Anti-Churn & Additive Release Protocol

1. **Ban Multi-Wave Speculative Mega-Sprints:** Never batch a backlog of unvalidated features into multi-wave implementation sprints. Ship **one bounded vertical slice at a time**, validate it under real workloads inside an isolated `HERMES_HOME`, and let observed friction pull the next slice.
2. **Additive SemVer Only (`plugin.yaml` Canonical):**
   - `1.0.x` (Patch): Bug fixes, resilience/cleanup hardening, cross-platform edge cases, additive vertical slices with zero breaking surface changes, and `SKILL.md` or doc updates.
   - `1.x.0` (Minor): Backward-compatible capability expansion with explicit maintainer sign-off (optional tool parameters with safe defaults, additive SQLite migrations).
   - `2.0.0` (Major): Reserved exclusively for breaking `hermes_sdk` / `requires_hermes` major API transitions — never for internal "cleanup rewrites."
3. **Preserve Partial Work Under All Faults:** Every error path, timeout, conflict halt, pause/stop action, and circuit-breaker trip must leave already-completed packets, `.swarm/artifacts/<run_id>/` reports, and user repositories intact and recoverable.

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

## Local Install & Live Testing

Install and update `hermes-swarm` via the normal Hermes CLI — never create Windows NTFS Junctions or symlinks inside `$HERMES_HOME/plugins/`:

```bash
hermes plugins install "file://$PWD" --enable
hermes plugins doctor hermes-swarm --ci
```

Use a temporary `HERMES_HOME` only for automated CI clean-room tests, not as a blanket restriction on local development.

## Autonomous Release & Push Discipline

On `origin` (`MAHDI-AQ/hermes-swarm`), do not pause to ask routine permission before pushing verified work:

1. Run the full pre-push checklist locally: all 8 required verification gates, Python 3.11 AST syntax check, diff/status audit, and secret/privacy scan (`0` hits) across `git diff origin/main..HEAD`.
2. Commit with noreply author `MAHDI-AQ <133544056+MAHDI-AQ@users.noreply.github.com>`, tag releases cleanly, push fast-forward to `origin/main` (plus release tags), and watch GitHub Actions CI until every matrix job is green (fixing and re-pushing any CI failure immediately).
3. Ask before acting only for destructive force-pushes or submissions to third-party/upstream repositories.
