# Architecture Overview

Hermes Swarm (`1.0.1`) is designed as a lean, strictly public-API orchestration layer that composes with Hermes Agent core rather than re-implementing or monkey-patching it.

## 1. Elastic Scaling Math (`M` Single Source of Truth)

Hermes Swarm does not duplicate concurrency caps in its own configuration. Instead, `swarm_config.py` reads the active concurrency ceiling `M` directly from Hermes core:

```text
M = delegation.max_concurrent_children
```

`swarm_scaling.py` derives the orchestration topology deterministically from `M` and the planned packet count:

| Ceiling `M` | Topology Mode | Hierarchy | Dispatch Characteristics |
|---|---|---|---|
| `1 <= M <= 12` | `flat` | `@coordinator -> @worker` | Direct parallel waves up to `M` active workers with minimal coordination overhead |
| `M > 12` | `pyramid` | `@coordinator -> @lead -> @worker` | Proportional multi-tier pods where `@coordinator` delegates workstreams to `@lead` sub-orchestrators, each managing a bounded slice of `M` |
| Adaptive step-down | `elastic` | Active ceiling `< M` | Automatically throttled concurrency during transient `429`/`503`/`529` provider pressure, stepping back up once requests stabilize |

### Anti-Recursion & Packet Guards

- **`max_swarm_depth` (default `2`):** Prevents unbounded recursive fan-out. Depth `0` is the coordinator, depth `1` is a workstream lead, and depth `2` consists exclusively of leaf workers.
- **`max_total_packets_per_run` (default `64`):** Hard circuit-breaker cap on total packets dispatched in a single run, guarding against runaway decomposition loops.
- **`packet_timeout_s` (default `600`):** Per-packet execution deadline enforced during dispatch and integration.

## 2. Byte-Stable Prompt-Cache Prefix Invariance

Parallel multi-agent runs quickly become expensive if every worker invalidates KV-cache prefixes on every turn. `swarm_prefix.py` enforces strict prefix discipline that aligns with Hermes Agent's native caching stack (`prompt_caching.py`, `sibling_cache_scope`, `PrefixCacheGate`, and `PromptCacheWarmer`):

1. **Static `[tools + system]` Prefix:** Tool schemas (`swarm_plan`, `swarm_dispatch`, `swarm_submit`, `swarm_status`, `swarm_integrate`, `swarm_control`) and shared system instructions are assembled byte-identically across all sibling workers and verified via SHA-256 prefix hashing.
2. **User-Message Tail Injection Only:** Dynamic per-turn state (active packet ID, owned paths, peer updates) is injected strictly via `AddContext` on `turn.before_start` at the user-message tail — never by mutating the static system prompt or reordering tool schemas mid-session.
3. **Reasoning Integrity:** Hermes Swarm never mutates `reasoning_content` or `<think>` blocks, and never injects custom `cache_control` headers that would collide with Hermes core's 4-breakpoint prompt caching.
4. **Native Sibling Cache Alignment:** Delegated workers inherit Hermes core's `sibling_cache_scope`. Pairing with `delegation.prefix_stagger_seconds` lets the cohort leader warm the prefix before followers fire, avoiding cold parallel cache-write storms.

## 3. Compact Structured `WorkPacketResult` Yields

Raw subagent transcripts and verbose terminal logs rapidly bloat parent coordinator context. Every worker submits a schema-validated `WorkPacketResult` via `swarm_submit`:

- **Parent Context Target (`<= 600` tokens):** Only the compact JSON fields (`status`, `summary`, `changed_files`, `produced_artifacts`, `verification`, `risks_or_blockers`, `artifact_report_path`) return to the parent coordinator.
- **Full Evidence Spillover:** Detailed logs, benchmarks, diffs, and long-form notes spill to `.swarm/artifacts/<run_id>/<worker_id>.md` on disk, referenced by `artifact_report_path`.
- **Bounded Artifact Garbage Collection:** Completed runs beyond `max_stored_runs` (default `25`) are pruned automatically so `.swarm/artifacts/` never grows without bound.

## 4. Dual Workspace Isolation Engine

`swarm_workspace.py` supports two first-class project modes selected automatically by `workspace_mode: "auto"`:

### Git Worktree Mode (`git_worktree`)

- Resolves the repository root via `git rev-parse --show-toplevel` and explicitly rejects `/` and the user home directory.
- Creates isolated per-worker worktrees under `.swarm/worktrees/<run_id>/<worker_id>` with declared `owned_paths` and `read_only_paths`.
- Runs `git merge-tree` dry-run conflict checks before merging changes back, halting cleanly with actionable conflict metadata if two lanes collide.
- Performs Windows-safe worktree pruning (clearing read-only attributes and closing handles cleanly).

### Non-Git & Remote Scoped Workspace Modes (`shared_scoped` / `isolated_copy` / `remote_scoped`)

- Operates on plain directories (research corpora, data analysis folders, writing workspaces) without requiring `git init`.
- Isolates parallel writers either inside `.swarm/workspaces/<run_id>/<worker_id>/` (`isolated_copy`), through disjoint `owned_paths` enforced by write-scope locks (`shared_scoped`), or via `remote_scoped` (auto-selected on `ssh`/`docker` backends with artifacts persisted under plugin data storage).
- Captures SHA-256 pre/post file manifests and incremental `.swarm/backups/<run_id>/` snapshots so `swarm_integrate` can detect unexpected concurrent mutations and support rollback.

## 5. Multi-Wave DAG, Verification Oracles, Outbox & FinOps (`v1.0.1`)

`v1.0.1` adds composable, zero-daemon kernel primitives without expanding the 6-tool / 10-hook / 5-command / 7-setting public surface:

- **Multi-Wave Step DAG & Import Coupling (`swarm_dag.py`, `swarm_coupling.py`):** Validates `depends_on` graphs via Kahn acyclicity checks, assigns topological waves, applies anti-chain reachability (allowing sequential waves to touch the same files while blocking concurrent overlap), dispatches Ready Frontier waves with bounded upstream digests, expands `pipeline`/`generator_critic` patterns, and surfaces advisory multi-language import-coupling warnings (`Python`, `JS/TS`, `C#`, `GDScript`, `C/C++`, `Rust`, `Go`).
- **Verification Rubrics, Oracles, Conflict Refinery & Retrospective (`swarm_verify.py`, `swarm_oracles.py`, `swarm_retro.py`):** Zero-subprocess toolchain preflight, adaptive verification postures (`light`, `standard`, `strict`, `adversarial`), frozen Turn-0 acceptance criteria, phantom-edit and pure-stdlib artifact/office/numeric/visual oracles, Blinded Verifier context stripping builder prose, 1-shot Conflict Refinery packet emission on Git merge conflicts, advisory retrospective distillation, and bounded `.swarm/LANDMINES.md` injection.
- **One-Click Undo, Action Outbox & Empirical FinOps (`swarm_outbox.py`, `swarm_finops.py`):** Writes `proof_capsule.json`, supports Git `reset --keep` and Non-Git `.swarm/backups/` rollback via `swarm_control(action="undo")`, stages worker `outbox_actions` for batch `approve_outbox`/`dismiss_outbox` review, and aggregates per-role/per-model empirical FinOps metrics from `telemetry` and `child_sessions`.

## 6. Resilience & Circuit-Breaker Architecture

`swarm_resilience.py` separates terminal provider faults from transient capacity spikes:

- **Terminal Billing & Auth Faults (`401`, `402`, `403`, `insufficient_quota`, `billing_hard_limit_reached`, `enforced_spend_limit_reached`, `credit balance is too low`):** Immediately trips the circuit breaker, stops further dispatch to avoid wasted retries, preserves all already-completed work packets, and surfaces a prominent alert in `/swarm-status` and Hermes Desktop.
- **Transient Capacity Faults (`429`, `502`, `503`, `504`, `529`):** Parses `Retry-After` and `x-ratelimit-reset-*` headers, applies bounded exponential backoff with positive random jitter, and steps down active concurrency elastically.

## 7. Clean Composition with Hermes Core & Host Isolation

Hermes Swarm is engineered to pass `hermes plugins validate . --require-sdk --install-deps` and run cleanly under `plugins.isolation: host`:

| Layer | Implementation Boundary |
|---|---|
| Python Plugin Entry (`__init__.py`) | Exports module-level `plugin = hermes_sdk.Plugin()` using strictly the 14 public `hermes_sdk` modules; zero private core imports, zero core overrides |
| Coordination Store (`swarm_store.py`) | Local SQLite database (`SCHEMA_VERSION = 3`, `API_VERSION = 1`) configured via `hermes_sdk.services.configure_sqlite()` under `$HERMES_HOME/plugin-data/hermes-swarm/`, projecting read-only `HANDOVER.md` snapshots |
| Delegation Routing (`swarm_delegation.py`) | Inspects active backends via `services.backends.list("delegation")`; never registers a competing `DelegationProvider` so `advanced-delegation` stays authoritative |
| Dashboard REST API (`dashboard/plugin_api.py`) | Standalone pure JSON REST endpoints (`/state`, `/runs`, `/artifact`, `/control`) with zero SSE/WebSocket streams, ensuring `host_ready: true` under host isolation |
| Desktop Cockpit (`desktop-src/` -> `desktop/plugin.js`) | Zero-dependency 33-module ESM bundle importing strictly `@hermes/plugin-sdk` and `react`; full pre-1.0 cockpit (Overview, Workstreams, Capacity Strip, Board, Members/Transcripts, Hive Graph, Timeline/Flamegraph, Reversibility, Outbox, Past Swarms, Mascots, EN/AR RTL i18n) defaulting to automatic Sidecar placement over pure REST + `ctx.onEvent` with zero `eval`, `localStorage`, `EventSource`, or app DOM queries |

## 8. Desktop Living Mascots, WAAPI Animations & Gamification

The Desktop cockpit couples live `/api/plugins/hermes-swarm/state` snapshots with an ultra-optimized, SDK-pure visual telemetry layer (`desktop-src/src/03a-mascot-data.js` through `03d-gamification.js`):

- **64x64 `crispEdges` Pixel-Art Mascots:** Pure integer SVG horizontal-run paths with LRU layer caching (`cap 256`), 26 role personas plus 8 diverse coder personas, reactive expressions (`thinking`, `writing`, `reviewing`, `coordinating`, `celebrating`, standby vignettes, and `402`/`429`/conflict reactions), and an interactive Studio preview modal.
- **60 FPS GPU-Only WAAPI Engine:** Animates strictly `transform` and `opacity`, pauses automatically when `document.hidden` or off-screen via `IntersectionObserver`, disables all motion under `prefers-reduced-motion: reduce`, and caps live animated worker cards to a 12-card spotlight (prioritizing Pyramid Leads and active/alerted workers) so 36-worker Pyramid swarms (`4` Leads + `32` Leaf Workers) render cleanly without overflow or frame drops.
- **Idempotent Gamification & `ctx.storage` Persistence:** Tracks high-water per-run progress to drive floating `+N steps` / `+N tok` / `+N XP` delta pop-ups, progressive ranks, streaks, achievement badges, wave completion celebrations, and `"Full" | "Compact" | "Minimal"` display presets stored exclusively in `@hermes/plugin-sdk` `ctx.storage`.
