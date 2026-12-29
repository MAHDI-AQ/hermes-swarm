# hermes-swarm — Agent & Maintainer Instructions

`hermes-swarm` is a 100% plugin-only multi-agent orchestration extension packaged at repo root as an official Hermes Marketplace unified package (`manifest_version: 2`, `requires_hermes: ">=1.1.0,<2.0.0"`, `requires-python = ">=3.11,<4.0"`, zero Python runtime dependencies).

## Core Architectural Invariants

1. **100% Public `hermes_sdk` Python Surface:**
   - `__init__.py` exports module-level `plugin = hermes_sdk.Plugin()` (never legacy `register(ctx)`).
   - Import strictly from the 14 public `hermes_sdk` modules in `plugin_api.json` (never internal `hermes_sdk.*` or core packages `agent.*`, `tools.*`, `gateway.*`, `hermes_cli.*`, `persistence.*`).
   - Never create root-level `tools.py` or `utils.py` (collides with core packages under `--require-sdk`). Name runtime modules `swarm_*.py` with relative imports (`from . import ...`).
   - Never monkey-patch or override Hermes core modules (`no core override` gate).
2. **Host-Isolation Ready Dashboard API:**
   - `dashboard/plugin_api.py` stays standalone (no other plugin `.py` imports it) serving pure JSON REST (`/api/plugins/hermes-swarm/state`, `/runs`, `/control`) with zero SSE/WebSocket streams (`host_ready: true` under `plugins.isolation: host`).
3. **SDK-Pure Desktop Cockpit (`< 500 KB`):**
   - Modular ES sources in `desktop-src/src/*.js` bundle via `node desktop-src/build.mjs` into `desktop/plugin.js` (`<= 450 KB` target, `< 500 KB` hard cap, under 1 MB Marketplace single-file cap).
   - `desktop/plugin.js` imports ONLY `@hermes/plugin-sdk` and `react`. Ban `eval`, `new Function`, dynamic `import()`, `window.localStorage`, `EventSource`, `window.hermesDesktop`, `<script>`, native `<select>`, `--ui-bg-input`, and app `[data-slot|tour|sidebar|testid]` selectors.
   - Persist UI prefs (`displayMode: "Full" | "Compact" | "Minimal"`) and gamification solely via `ctx.storage`; keep Dark & Light WCAG CSS variables; throttle WAAPI animations to `<= 12` spotlight workers; honor `prefers-reduced-motion: reduce` and `document.hidden`; never auto-open the Sidecar on idle chats.
4. **Single-Source Concurrency & `advanced-delegation` Interop:**
   - Read ceiling `M` directly from Hermes core `delegation.max_concurrent_children` (never duplicate in `plugin.yaml`). `M = 1..12` uses `flat`; `M > 12` uses proportional `pyramid` pods (`max_swarm_depth`, default `2`).
   - Never register a competing `DelegationProvider`. Inspect backends read-only via `services.backends.list("delegation")` and pass `option` (`model_map`) or `profile` (`profile_routes`) to `delegate_task`, omitting route keys cleanly when standalone.
5. **Byte-Stable Prefix & Compact Structured Yields:**
   - Keep `[tools + system]` static prefixes byte-identical across sibling workers; inject dynamic per-turn state only at user-message tail (`AddContext` on `turn.before_start`); never mutate `reasoning_content` or `<think>` blocks.
   - Every worker submits a 7-field `WorkPacketResult` (`status`, `summary`, `changed_files`, `produced_artifacts`, `verification`, `risks_or_blockers`, `artifact_report_path`) targeting `<= 600` tokens in parent context with full logs spilled under `.swarm/artifacts/<run_id>/`.
6. **Dual Workspace Isolation & Provider Resilience:**
   - Support Git Worktree Mode (`.swarm/worktrees/<run_id>/<worker_id>`, `git merge-tree` dry-run, Windows-safe pruning, rejecting `/` and `$HOME`) and Non-Git Mode (zero `git init`, write-scope locks, SHA-256 pre/post manifests).
   - Trip immediate circuit breaker on terminal `401`/`402`/`403` (preserving completed packets); use `Retry-After` + bounded exponential backoff with jitter + elastic step-down on `429`/`502`/`503`/`504`/`529`.
7. **Single-Source SemVer Versioning & Clean Packaging:**
   - `plugin.yaml` is canonical version source (`X.Y.Z`, starting at `1.0.0`). Always update via `python scripts/bump_version.py` — never hand-edit version carriers or hardcode semver literals in runtime `.py`.
   - Never commit `.hermes-package.json`, root `package.json`, `.venv*`, `.swarm/`, `.worktrees/`, or `.plugin-under-test.mjs`. Keep `desktop/plugin.js` tracked and current.

## Canonical `v1.0.0` Public Surface

| Surface | Entries |
|---|---|
| 6 Tools | `swarm_plan`, `swarm_dispatch`, `swarm_submit`, `swarm_status`, `swarm_integrate`, `swarm_control` |
| 5 Slash Commands | `/swarm`, `/swarm-status`, `/swarm-pause`, `/swarm-resume`, `/swarm-stop` |
| 7 Settings (`plugin.yaml`) | `workspace_mode`, `role_routes`, `fallback_to_default_route`, `max_swarm_depth`, `max_total_packets_per_run`, `packet_timeout_s`, `max_stored_runs` |
| Bundled Skill | `skills/swarm/SKILL.md` |

## Systems-Design & Engineering Constitution

`hermes-swarm` is a public Marketplace meta-system on top of an evolving host (`NousResearch/hermes-agent`). Enforce architectural cohesion, host-boundary discipline, and evidence-gated evolution over speculative velocity.

### 1. Composable Kernel vs. Projection Surfaces (Single-Owner Map)

Partition runtime behavior into **orthogonal kernel primitives** and **thin projection surfaces**; business logic and isolation rules stay inside their single owner:

| Layer | Owning Module(s) | Single Responsibility & Boundary |
|---|---|---|
| **Topology & Admission** | `swarm_config.py`, `swarm_scaling.py` | Pure deterministic sizing from host `M` (`flat`/`pyramid`/`elastic`), depth guards, packet circuit breakers. Zero I/O. |
| **Dependency DAG** | `swarm_dag.py`, `swarm_coupling.py` | Pure multi-wave Kahn DAG validation, anti-chain reachability for sequential `owned_paths`, Ready Frontier, bounded upstream digests, advisory multi-language import coupling. Zero DB/daemon state. |
| **Verification & Oracles** | `swarm_verify.py`, `swarm_oracles.py`, `swarm_retro.py` | Zero-subprocess preflight, Turn-0 rubrics, phantom-edit/submission gates, blinded verifier stripping, pure-stdlib artifact/office/numeric/visual oracles, advisory retro, bounded `.swarm/LANDMINES.md`. |
| **Workspace Transaction** | `swarm_workspace.py` | Git worktree, Non-Git (`shared_scoped`/`isolated_copy`), `remote_scoped` provisioning, `owned_paths` enforcement, `git merge-tree`/SHA-256 conflict checks, patch spillover, backup/undo rollback, Windows cleanup. |
| **Prefix & Bounded-Yield** | `swarm_prefix.py` | Byte-stable `[tools + system]` prefix hashing, user-tail `AddContext` (coordinator state, goal recitation, spin nudges), `<= 600`-token `WorkPacketResult` compaction + `.swarm/artifacts/<run_id>/` spillover. |
| **Run, Outbox & FinOps Store** | `swarm_store.py`, `swarm_outbox.py`, `swarm_finops.py` | Authoritative SQLite store (`runs`, `packets`, `child_sessions`, `telemetry`, `circuit_breaker`, `armed_sessions`, `outbox_items`), idempotent transitions, additive `SCHEMA_VERSION` migrations, FinOps, read-only `HANDOVER.md`. |
| **Resilience & Interop** | `swarm_resilience.py`, `swarm_delegation.py` | Terminal (`401`/`402`/`403`) circuit breaking, transient (`429`/`502`/`503`/`504`/`529`) `Retry-After` backoff/step-down, read-only `advanced-delegation` route pass-through. |
| **Thin Projection Surfaces** | `swarm_tools.py`, `swarm_commands.py`, `swarm_hooks.py`, `dashboard/plugin_api.py`, `desktop-src/` -> `desktop/plugin.js`, `skills/swarm/SKILL.md` | Stateless adapters projecting tools, slash commands, hooks, pure JSON REST snapshots, Desktop cockpit UI, and coordinator policy onto kernel primitives. |

### 2. The Host-Boundary Test (Mandatory Before Designing Any Feature)

Evaluate in order and stop at the first match:
1. **Owned by Hermes Core or `advanced-delegation`?** (LLM transport, credentials, prompt-cache breakpoints, subagent loop, model/profile routing, memory, session storage). Reject in `hermes-swarm`; compose via `hermes_sdk` or propose upstream.
2. **Expressible as policy in `skills/swarm/SKILL.md` or docs?** Implement in `SKILL.md` only with zero Python/JS runtime code.
3. **Solvable by composing/tightening an existing kernel primitive without expanding public surface?** Refine the owning primitive additively (keep 6 tools, 5 commands, 7 settings).
4. **Requires a new public tool, command, or `plugin.yaml` setting?** Default is **NO** (extra tools inflate every worker's static prefix and hurt tool selection). Needs explicit maintainer approval and proof optional fields/auto-detection cannot express it.

### 3. Pre-Coding Architecture Spine (Gate for Non-Trivial Changes)

Establish this 6-point contract before coding non-trivial changes:
1. **Observed Evidence:** Real workload, trace, or host SDK change (reject speculative wishlists).
2. **Single Owner:** Kernel primitive or thin surface owning the state/decision.
3. **Public Surface & Migration Impact:** Zero breaking changes to `plugin.yaml`, 6 tools, 5 commands, REST payloads, and `swarm.db` (additive SQLite migrations only).
4. **Failure & Concurrency Invariant:** Behavior on partial failure, `402`/`429` mid-wave, restart, concurrent SQLite hook writes, and Windows file locks.
5. **Rejected Alternative:** Simpler alternative (`SKILL.md`-only or no-op) and why it failed.
6. **Fail-Capable Oracle:** Exact automated check that fails before the change and passes after.

### 4. Module Discipline & Quality Metrics

| Decision Rule | Enforcement Standard |
|---|---|
| **No Vanity SLOC/File Caps** | Never golf code, drop edge-case guards, or merge unrelated domains to hit an invented quota. Entropy is coupling and duplicate state ownership, not volume. |
| **Physical Protocol Budgets** | `AGENTS.md <= 20,000` B (`<= 19,500` target), `desktop/plugin.js < 500 KB` (`<= 450 KB` target), `WorkPacketResult <= 600` tokens, `STATIC_SWARM_SYSTEM_SECTION <= 2400` chars, `<= 12` WAAPI spotlight cards. |
| **Extend Existing `swarm_*.py`** | Default when within a primitive's domain and keeping import DAG acyclic (`config/scaling/resilience -> prefix/workspace/delegation/dag/store -> hooks/tools/commands -> __init__`). |
| **Split/Add `swarm_*.py`** | Only when a primitive exceeds one coherent responsibility or needs a pure-stdlib sub-module for acyclicity — never to add a parallel store or shadow subsystem. |
| **When to Say No** | Reject pass-through wrappers, dead feature flags, speculative plugin registries, unexercised config knobs, and shadow tables duplicating `swarm_store.py`. |
| **Functional Naming** | Name tests, scripts, functions, and fixtures strictly after system capability/behavior (e.g., `test_pyramid_worktree_dispatch_and_pruning`). Never use sprint codes, themed labels, or project names. |

### 5. Anti-Churn & Additive Release Protocol

1. **Ban Speculative Mega-Sprints:** Ship one bounded vertical slice at a time, validate under real workloads, and let observed friction pull the next slice.
2. **Additive SemVer Only (`plugin.yaml`):** `1.0.x` (Patch) for fixes, hardening, cross-platform edge cases, non-breaking additive slices, docs/`SKILL.md`; `1.x.0` (Minor) for backward-compatible expansion with maintainer sign-off; `2.0.0` (Major) only for breaking `hermes_sdk` / `requires_hermes` transitions.
3. **Preserve Partial Work Under All Faults:** Every error, timeout, conflict halt, pause/stop, and breaker trip preserves completed packets, `.swarm/artifacts/<run_id>/`, and user repositories.

### 6. Size Cap & Zero-Stale Law

- Always-loaded `AGENTS.md` MUST stay **`<= 20,000` bytes** (`<= 19,500` target), enforced by `scripts/verify_doc_truth.py`. Route deep checklists to `docs/engineering/`.
- **Zero-Stale Rule:** Never put volatile state (SHAs, test counts, PIDs, wave cursors, live metrics) in static rule files; store volatile state only in runtime stores or scratch handoffs.

### 7. Basiirah First, Anti-Vibe & Anti-Test-Theater Laws

- **Verify Real Host Source First:** Inspect actual `NousResearch/hermes-agent` source (pinned release AND upstream `main`) and `@hermes/plugin-sdk` contracts before calling host APIs, CSS tokens, props, or writing stubs.
- **Zero Self-Approval:** Separate Implementer from Independent Verifier. Verifiers report without editing author files; authors fix.
- **Fail-Capable Red-Before-Green Oracles:** Every P0/P1 fix or guard needs an automated test proven failing before the fix and passing after. Ban permissive rubber-stamp mocks and silent `try/except: pass`.
- **Task-Proportional & Anti-Vibe:** Protect real hard boundaries (correctness, security, isolation, concurrency, budgets); skip ceremony on trivial fixes; zero fabricated evidence. Every completion ends with `UNVERIFIED / UNTESTED SURFACE: <exact list or "none">`.

### 8. Hard Security, Path & SQLite Concurrency Floor

Non-negotiable red-lines (full checklists in `docs/engineering/`):
- **Host Contracts:** Emit ONLY keys in `RESERVED_TASK_PARAMETERS` + active backend metadata (no undeclared `key`); correlate children via `[pkt:<id>]` in `goal`; when `ws_path != project_root`, rewrite or `ToolBlock` relative writes in `_FILE_WRITE_TOOLS`; in `remote_scoped`, use `PurePosixPath` strictly (never local `Path.resolve()` or `policy.check_write()`).
- **Path & Symlink-Before-I/O:** Reject `\\?\`/`\\.\`/`\\?\UNC\` before `is_absolute()`, NTFS ADS `:` on every segment, and Windows trailing `.`/spaces; single `*` = `[^/]*`; check `not p.is_symlink()` and `p.resolve().is_relative_to(root)` before every I/O (including `restore_non_git_backup`, `/artifact`, `LANDMINES.md`, oracles, coupling); check `read_only_paths` first with zero unconditional `.swarm/` bypass (`allow_swarm_artifacts=False` in worker hooks); fail closed on empty write targets, `policy.check_write` errors, and diff/terminal parsers; segment-exact test-tamper checks.
- **Parsers & Redaction:** Stream-read `read(MAX + 1)`, cap ZIP entries/ratios/uncompressed bytes, reject XML `<!DOCTYPE`/`<!ENTITY>`, use linear-time regexes anchored with `find`/`rfind`. Enforce **Redact-Before-Clamp** (discard raw strings after redaction; clamp only redacted output) across ALL sinks (`circuit_breaker.reason`, `packets.error`, `refusal_resolution_json`, oracle/verify verdicts, conflicts, patches, artifacts, `LANDMINES.md` with fail-closed local prompt-injection fallback, HTTP 500 details).
- **SQLite & `M=36` Concurrency:** All writes via `_write_tx()`/`_safe_rollback()` (zero bare `ROLLBACK`); single-tx `BEGIN IMMEDIATE` RMW for breaker/spin/control/prune; thread-local pooling + `busy_timeout >= 10000` + `user_version` DDL guard; sibling `record_success()` never clears active `402`/`429` cooldowns; crash-restart `packet_timeout_s` reclamation; atomic temp+`os.replace` writes; `_get_repo_lock` + Windows backoff.
- **Desktop SDK Parity:** `StatusDot` tones strictly `'good'|'muted'|'warn'|'bad'` (no unlayered `.hsw-dot` bg override); honor `DialogContent` portal/shell/padding/`dir` + `ConfirmDialog` throw-on-error; Light-mode `[data-hermes-mode="light"]` / `:root:not(.dark)`; frozen `KanbanCard` contract.

### 9. Always-On `@chief-architect-advisor` & Zero-Public-Red-CI Protocol

- **Multi-File `/swarm` Campaigns:** Spawn a persistent read-only highest-tier `@chief-architect-advisor` on Turn 1 using the verbatim 4-block anti-sycophancy format (`<= 250` words) at 4 gates (**Pre-Run**, **Post-Run/Regression**, **8-min Anti-Stall**, **Pre-Closeout**). Never write literal wildcard broadcast mentions on boards.
- **Zero-Public-Red-CI ("100 local failures > 1 red public CI run"):** Run `scripts/local_ci.py --matrix full` (clean export; SSH Docker offload via `HERMES_CI_SSH_HOST`/`$HOME/.config/local-ci/config.json`) + `scripts/pre_push_gate.py` before push/tag.

### 10. Privacy & Cloud-Egress Guard

1. **Zero personal IDs** (names, emails, phones, addresses, private domains, internal org/lab names) — use synthetic placeholders.
2. **Zero workstation/network fingerprints** (OS user paths, hostnames, LAN/overlay IPs, SSH aliases, private ports) — use `$HOME` / `tmp_path`.
3. **Zero real AI/session dumps as fixtures** (prompts, memories, transcripts, `.env`, API payloads, runtime DBs) — use minimal synthetic fixtures.
4. **Zero self-leaking denylists** — keep private patterns outside git, never hardcoded in tracked scanners, regexes, `AGENTS.md`, or CI YAML.
5. **Noreply & UTC** — commit with configured noreply identity and `TZ=UTC`.
6. **Never `--no-verify`** — never bypass privacy hooks; stop, fix, and notify on any blocked commit or leak.

### 11. Master Engineering Playbook Routing Table

**Mandatory:** Read the matching playbook FIRST before editing its subsystem:

| Playbook | Read FIRST Before Touching |
|---|---|
| [`docs/engineering/host-contract-and-verification.md`](docs/engineering/host-contract-and-verification.md) | `swarm_delegation.py`, `swarm_config.py`, `swarm_hooks.py`, `dashboard/plugin_api.py`, `desktop-src/`, `surface.test.mjs`, or any test/oracle harness |
| [`docs/engineering/security-and-concurrency-invariants.md`](docs/engineering/security-and-concurrency-invariants.md) | `swarm_workspace.py`, `swarm_verify.py`, `swarm_oracles.py`, `swarm_coupling.py`, `swarm_retro.py`, `swarm_prefix.py`, `swarm_store.py`, `swarm_tools.py`, `swarm_resilience.py`, `swarm_outbox.py`, or `dashboard/plugin_api.py` I/O & SQLite |
| [`docs/engineering/swarm-operations-and-kaizen.md`](docs/engineering/swarm-operations-and-kaizen.md) | Multi-agent `/swarm` campaigns, worker briefs, verification chains, debugging stalls/races, releases, or CI/PR workflows |
| [`docs/engineering/github-git-and-local-ci-ops.md`](docs/engineering/github-git-and-local-ci-ops.md) | `.github/`, `scripts/local_ci.py`, `scripts/check_*`, `scripts/pre_push_gate.py`, `.gitattributes`, releases, pushes, CI |

## Required Verification Gates

Every change must exit `0` across all 8 gates before commit or push, with `pytest tests` covering host-contract parity, adversarial security/redaction, and multi-thread SQLite/worktree concurrency:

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

1. Run the full pre-push checklist locally: all 8 verification gates, clean-export (`git archive HEAD`) check, Python 3.11 AST check, diff/status audit, and secret/privacy scan (`0` hits) across `git diff origin/main..HEAD`.
2. Commit with noreply author `MAHDI-AQ <133544056+MAHDI-AQ@users.noreply.github.com>`, tag releases cleanly, push fast-forward to `origin/main` (plus release tags), and watch GitHub Actions CI until every matrix job is green (fixing and re-pushing any CI failure immediately).
3. Ask before acting only for destructive force-pushes or submissions to third-party/upstream repositories.
