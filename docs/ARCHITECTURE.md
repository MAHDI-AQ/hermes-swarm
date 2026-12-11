# Architecture — `hermes-swarm` v24.0.0

> **Canonical Baseline:** `hermes-swarm-native` · branch `v23-production-hardening` · manifest `version: "24.0.0"` (`Board API v3`, `SCHEMA_VERSION = 8`) · verified `2026-12-11`.
>
> **v25 work-in-progress (`v25-production-readiness`):** V25.1 plugin-only Primary fallback and V25.2 separation-of-concerns splits are implemented on the branch; `watchdog.py`/`event_hub.py`/`policies.py` are now 24/25/22-line facades over `_watchdog/`, `_hub/`, `_policies/`. Release version remains 24.0.0 until the v25 gate passes.

`hermes-swarm` is a **100% plugin-only** multi-agent orchestration, verification, and mission-control system built directly atop the Hermes Agent plugin SDK and Hermes Desktop host extension APIs. It requires **zero edits to `hermes-agent` core** and maintains **zero runtime or import coupling to `antigravity-hermes-bridge`**.

---

## 1. Executive Summary

- **100% Plugin-Only Architecture:** All runtime orchestration runs inside `packages/plugin/` (`18` host hooks, `9` deferred `hive_*` tools, `6` slash commands, `2` skills, `1` `DelegationProvider`, `15` FastAPI routes under `/api/plugins/hermes-swarm/`, and a background anti-stall watchdog). All Desktop UI runs inside `packages/desktop/plugin.js` (`composer.top`, `composer.actions`, palette, keybinds, status bar, kanban badges, settings). The plugin opens no standalone HTTP server or port file.
- **3-Tier Execution & Delegation Model:**
  - **Tier 1 — `Vision-Only Primary`:** Once a swarm scope is open (and not `/swarm suspend`ed), the host `primary` session is hook-enforced read-only (`intent_guard.py` + `hooks.py`), keeping the user-facing agent focused on goals, pushback, and human approvals.
  - **Tier 2 — `@coordinator` + `@lead` Domain Pods:** `Tier A` (direct `Primary + 2–3` persistent teammates), `Tier B` (`Primary -> @coordinator + 3–5` specialists), and `Tier C` (fractal `Primary -> @coordinator -> @lead` child scopes -> leaf teams).
  - **Tier 3 — `25` Canonical `ROLE_PROFILES` + `primary` (`26` Roles, `111` Aliases):** Capability-confined specialists spanning orchestrators (`coordinator`, `lead`), writable builders (`coder`, `debugger`, `perf`, `refinery`, `chore`, `devops`, `designer`), architecture/planning (`architect`, `strategist`, `planner`), docs/knowledge (`documenter`, `editor`, `librarian`, `synthesizer`, `secretary`), read-only researchers (`briefer`, `researcher`, `analyst`), and independent QA judges (`verifier`, `breaker`, `critic`, `security`, `auditor` — with `blinded_review=True` on `security`/`breaker`/`critic`).
- **O(1) Cold-Session Dormancy:** Non-swarm conversations short-circuit in `_KNOWN_COLD_SESSIONS` (keyed by `(mono_ts, (db_mtime_ns, wal_mtime_ns), db_key)`), start zero background watchdog threads when no open explicit scope exists, incur zero middleware wrapper overhead (`CS-2`), and never touch `$HERMES_HOME` user files (`CS-1`).
- **`0 = unlimited` Scaling:** Numeric ceilings (`max_concurrent_children`, `tree_cap`, `swarm_max_members`, `max_spawn_depth`, `max_wakes_per_member`, `max_pair_bounces`, `max_cost_usd_default`, `default_epoch_cap`, `retention_days`, `collapse_completed_threshold`) pass through `path_utils.clamp_nonneg_int(..., allow_zero_unlimited=True)` / `clamp_nonneg_float(...)`, treating `0` as uncapped while preserving unconditional DAG cycle detection even at `max_spawn_depth = 0`.

---

## 2. File & LOC Inventory

### 2.1 v24 post-decomposition inventory (authoritative)

**Runtime baseline (v24.0.0):** `67,755` L of backend Python across `109` modules, `23,067` L of Desktop ES source across `22` modules (`plugin.js` is the same `23,067` L bundled), `1,214` L of packaging scripts, and `24,538` L across `45` pytest files (`40` `test_*.py` modules) plus `3` Node/Playwright harnesses.

> **Measured LOC trade-off:** the v23 monoliths totalled `57,488` L. Wave 3 cut the largest module from `9,103` L to `1,816` L and removed the import cycles, but facades, re-export tables, and module scaffolding added **+10,267 L net (+17.9%)**. The consultation's `-8,500` LOC projection was **not** met; coupling and blast radius fell, raw LOC did not. Recorded as a deliberate, measured trade-off rather than claimed as a reduction.

| Package | Files | LOC | Module map (LOC) |
|---|---:|---:|---|
| top-level (`packages/plugin/*.py`) | 19 | 8,904 | `__init__` 248, `runtime_state` 42, `hooks` 57, `intent_guard` 31, `bus` 20, `tools` 70, `loop_driver` 62, `board_state` 77, `watchdog` 1,792, `event_hub` 1,816, `policies` 1,446, `store_schema` 812, `domain_packs` 575, `schemas` 409, `path_utils` 388, `legacy_v6_migrate` 378, `commands` 340, `playbooks` 335, `conftest` 6 |
| `_bus/` | 17 | 9,800 | `__init__` 156, `_ref` 57, `pool` 648, `lineage` 690, `blobs` 488, `scopes` 700, `scope_ops` 578, `steps` 696, `steps_dag` 664, `roster` 800, `messaging` 865, `claims` 737, `memory_artifacts` 644, `reviews` 468, `verification` 477, `campaigns_audit` 647, `governance` 485 |
| `_tools/` | 13 | 9,765 | `__init__` 157, `_ref` 53, `common` 990, `confinement` 858, `confinement_roots` 502, `scope` 962, `scope_lifecycle` 1,008, `spawn` 971, `spawn_warm` 505, `messaging` 1,022, `tasks` 901, `submit` 962, `collab` 874 |
| `_hooks/` | 16 | 9,617 | `__init__` 26, `facade` 172, `state` 529, `config` 287, `db_conn` 886, `db_queries` 873, `session_maps` 489, `activity` 600, `telemetry_store` 375, `telemetry_budget` 581, `opt_in` 553, `tier3_oracle` 880, `pre_llm` 714, `pre_tool` 922, `post_tool` 758, `lifecycle` 972 |
| `_guard/` | 8 | 4,517 | `__init__` 23, `_compat` 21, `paths` 543, `js_scan` 55, `shell_lex` 951, `python_ast` 868, `storage_paths` 1,038, `primary_gates` 1,018 |
| `_runner/` | 15 | 10,087 | `__init__` 117, `state` 828, `runtime_kv` 363, `stream_callbacks` 412, `hermes_bridge` 759, `work_packet` 969, `worktrees` 112, `worktrees_git` 681, `worktrees_handback` 487, `cancel_steer` 724, `child_turn` 695, `spawn` 1,016, `wake_steer` 934, `wait_member` 977, `outer_loop` 1,013 |
| `_board/` | 14 | 10,393 | `__init__` 249, `room_auth` 983, `labels` 707, `telemetry_shared` 686, `watermarks` 521, `steps_overview` 663, `workstreams` 881, `members_liveness` 1,015, `artifacts_board` 950, `blackboard` 382, `graph_timeline` 831, `escalations` 772, `base_slices` 843, `projection` 910 |
| `dashboard/` | 7 | 4,672 | `plugin_api` 155 (router facade), `auth` 890, `attachments` 767, `ws_transport` 777, `sse_shim` 155, `routes_read` 1,043, `routes_write` 885 |

**Largest modules:** `event_hub.py` `1,816`, `watchdog.py` `1,792`, `policies.py` `1,446`; every other Python module is `<=1,100` L. `plugin.yaml` (202 L) declares `version: "24.0.0"`, `9` tools, `18` hooks, `6` commands, `2` skills, `27` `config_schema` keys.

#### 2.1.1 v25 work-in-progress (implemented, not released)

| Area | v24 | v25 branch | Max module |
|---|---:|---:|---:|
| `watchdog.py` | 1,792 L monolith | 24 L facade + `_watchdog/` 1,932 L over 7 modules | 709 (`sweep.py`) |
| `event_hub.py` | 1,816 L monolith | 25 L facade + `_hub/` 1,989 L over 5 modules | 974 (`live_stream.py`) |
| `policies.py` | 1,446 L monolith | 22 L facade + `_policies/` 1,646 L over 6 modules | 631 (`capability.py`) |
| Runtime Python | 67,755 L / 109 modules | 68,603 L / 127 modules | 974 (`_hub/live_stream.py`) |
| Tests | 317 collected | 811 collected / 807 passed, 4 skipped | — |
| Role aliases | documented 104 | **111** (measured; docs corrected) | — |

Every Python runtime module is now `<=1,100` L. The net +848 runtime LOC is facade/scaffolding cost for the three splits plus the V25.4 security hardening; behavior and wire contracts are unchanged.

**Desktop cockpit (`23` modules, `23,748` L):** `01-state` 1,383; `02-formatters` 319; mascot `03a/03b/03c` 634/1,727/801; `04-markdown` 847; telemetry `05a/05b` 887/1,133; `06-transport` 403; overview `07a/07b/07c` 849/1,677/1,302; capacity `07d`; board `08` 675; members `09a/09b/09c` 1,299/917/1,104; graph `10a/10b` 1,764/1,545; `11-panel` 1,600; `12-styles` 1,111; `13-i18n` 920; `14-index` 170. `plugin.js` is `23,748` L / `1,017,171` characters (`1,025,775` bytes on disk) with the `24.0.0` version injected from `.hermes-package.json`.

**Skills, packaging & tests:** `161` L across `8` skill files; `1,214` L across `3` scripts (`install.py` 1,112, `check_tool_namespaces.py` 80, `uninstall.py` 22); `811` collected tests (`807 passed, 4 skipped`), `surface.test.mjs` 2,172, `browser_verify.mjs` 4,533, `live_e2e.mjs` 895, and `live_gateway_e2e.py` (real `uvicorn` + HTTP/WS/SSE/Chromium E2E).

### 2.2 v23 baseline inventory (historical, pre-decomposition)

**Runtime & packaging baseline:** `82,701` LOC (`82,711` current line count across runtime/packaging files on `HEAD 87df413`, plus `30` pytest modules and `2` Node/Playwright JS test harnesses).

#### 2.2.1 Backend Plugin (`packages/plugin/` — `20` Python files + `plugin.yaml`) — v23

| File | LOC | Responsibility |
|---|---:|---|
| `tools.py` | 9,103 | `9` public `hive_*` handlers + `3` legacy compat handlers, `B5` attachment confinement, `C1` step adoption, `B4` claim transfer |
| `bus.py` | 8,687 | SQLite WAL store (`_POOL`, `_run_immediate`), `session_lineage.db`, CAS vault, scopes/DAG/roster/messages/claims/artifacts/verdicts/reviews/campaigns/audit |
| `loop_driver.py` | 7,669 | `PersistentRunner`, `state.db` resume + stand-in, exact steer/withdraw/tail-drain, `compile_work_packet`, Git worktrees + merge queue, AIMD, loop breaker |
| `board_state.py` | 7,434 | Strictly read-only (`API_VERSION = 3`) deterministic board projection, workstream clustering, strict `needs_you`, `runtime_liveness`/orphans |
| `dashboard/plugin_api.py` | 4,676 | FastAPI gateway router (`14` HTTP + `1` WS), `?mode=ro` read isolation, viewer/lineage/root-owner auth, rate limits, `audit.log` |
| `hooks.py` | 4,629 | All `18` host hooks, `B1-SEC` role-as-tool repair, Tier-3 & oracle gates, `pre_verify`, system prompt section, `DelegationProvider` |
| `intent_guard.py` | 3,632 | Tokenized shell/PowerShell-encoded/Python AST inspection, `CS-1` storage isolation, scratch/worktree confinement, skill/memory protection |
| `runtime_state.py` | 3,321 | Shared RAM locks/caches, `VERSION`, `_apply_config` hot-reload, opt-in/cold state, `LIVE_TELEMETRY`, `LIVE_ACTIVITY`, settled timers |
| `watchdog.py` | 1,663 | Single daemon anti-stall sweeper (`S1–S5`, `10s` poll), long-tool heartbeats (`300s`), bounded nudge ladder, human-mute ceiling |
| `policies.py` | 1,431 | `CONFIG_CHOICES` (`8`), `CONFIG_DEFAULTS` (`27`), `ROLE_PROFILES` (`25`), `ROLE_ALIASES` (`111`), capability/toolset/publish policies |
| `event_hub.py` | 1,368 | Process-wide `EVENT_HUB` pub/sub, `LIVE_MEMBER_STREAM` (`128`-cap LRU), lock-free coalescing Desktop event bridge |
| `store_schema.py` | 776 | `SCHEMA_VERSION = 8` (`19` base tables + `facts_fts`), `LINEAGE_SCHEMA_VERSION = 1`, idempotent column/table migrations |
| `__init__.py` | 769 | Thin facade (`register(ctx)`), skill frontmatter parser, `300+` compatibility re-exports |
| `domain_packs.py` | 575 | `11` built-in `DomainPack`s + custom YAML pack loader, workstream taxonomy, verification oracles |
| `path_utils.py` | 388 | Leaf OS path normalization, NTFS ADS/trailing-junk & reparse/junction checks, `load_sibling_module`, nonneg clamps |
| `schemas.py` | 383 | `ALL_SCHEMAS` (`9` deferred `hive_*` schemas, `14,281` chars / `3,570.25` est. tokens) |
| `legacy_v6_migrate.py` | 378 | Lazy v6 -> v7/v8 schema migration loaded only when legacy tables/triggers exist |
| `commands.py` | 327 | `6` slash command handlers (`/swarm`, `/swarm-status`, `/swarm-goal`, `/swarm-pause`, `/swarm-resume`, `/swarm-replay`) |
| `playbooks.py` | 273 | Isolated `playbooks.db` Reflexion rule store (`quarantined -> active -> demoted`), regex sanitizer |
| `conftest.py` | 6 | Pytest root marker preventing `__init__.py` top-level test-package import collision |
| **Python Subtotal (`20` files)** | **57,488** | *(`57,482` runtime LOC + `6` L `conftest.py`; `57,416` L dossier baseline)* |
| `plugin.yaml` | 202 | Canonical manifest (`version: "24.0.0"`, `9` tools, `18` hooks, `6` commands, `2` skills, `27` `config_schema` keys) |
| `dashboard/manifest.json` | 4 | Gateway plugin router registration (`"api": "plugin_api.py"`) |

#### 2.2.2 Desktop Cockpit (`packages/desktop/` — `14` JS modules -> `plugin.js`) — v23

| File | LOC | Bytes | Responsibility |
|---|---:|---:|---|
| `src/01-state.js` | 1,383 | 55,698 | SDK bindings, `$ui` (`atom`), `$liveStreams` (`max(256, active*2)`), `$liveActivities`, `$lightbox`, `$mascotInspector`, `$fxMode` |
| `src/02-formatters.js` | 319 | 11,911 | Relative age, compact numbers (`3.684M`), state predicates, `TONE`, `label()` |
| `src/03-mascot.js` | 4,418 | 150,328 | Pure `64x64 crispEdges` pixel-art SVG compiler (`26` roles × `8` coder personas × `11` states + `3` Standby vignettes), WAAPI rig |
| `src/04-markdown.js` | 847 | 31,464 | Cached markdown parser, `InlineDiffBlock`, `FilePreviewDrawer`, `MediaLightbox`, `LightboxVisualCompare` (swipe + onion-skin) |
| `src/05-telemetry.js` | 2,020 | 71,717 | `MissionPhaseHud`, `MascotStudioModal`, `#hsw-fx-layer` top-layer popover, `AbsorbMetric` WAAPI flights |
| `src/06-transport.js` | 403 | 15,194 | `useSwarmEvents` (`WS -> SSE -> 3.5s HTTP poll`), `useSwarm`, `useTelemetry`, `useLane` |
| `src/07-overview.js` | 3,828 | 158,228 | `Band`, `Head`, `Breadcrumbs`, `Foot`, `WorkstreamCard`/`Detail`, `BlackboardPanel`, `CampaignTrajectoryStrip`, `GovernanceAndDomainStrip`, `Overview` |
| `src/08-board.js` | 675 | 25,731 | Ascending feed, custom dark-mode filter popover, `BoardCard`, sticky sentinel + jump-to-latest |
| `src/09-members.js` | 3,320 | 130,322 | `TriageBar`, adaptive density (`cards <=8`, `tiles 9–24`, `matrix >=25`), `LaneDetail`, `LaneSay`, `Recover` orphan button |
| `src/10-graph.js` | 3,309 | 130,438 | `Hive` hex canvas, `Mentions` arcs, `Timeline` waterfall, `FlamegraphCanvas`, `ScrubberTrack` time-travel replay + fork |
| `src/11-panel.js` | 1,600 | 61,789 | `FilesTab`, `CommandPalette` (`Ctrl+K`), resizable `Panel` (`MIN_H=300`, `72vh`), `SwarmSurface`, `SwarmStatusBarPill`, `SwarmActionButton` |
| `src/12-styles.js` | 1,109 | 119,062 | Single `<style id="hermes-swarm-surface">` stylesheet (`--ui-*` host tokens, `5` `@container` queries, `@starting-style`, `reduced-motion`) |
| `src/13-i18n.js` | 920 | 35,631 | 100% key-parity `EN` and `AR` localization bundles |
| `src/14-index.js` | 170 | 5,749 | `register(ctx)` host slot bindings + `ctx.onEvent('*')` router |
| **Concatenated `plugin.js`** | **24,321** | **1,003,262** | Zero-dep output of `build.mjs` (`35` L) + `.hermes-package.json` (`6` L); `24,356` L dossier baseline |

#### 2.2.3 Skills, Packaging & Verification Suite — v23

- **Bundled Skills (`packages/plugin/skills/` — `161` L across `8` files; `156` L baseline; `16,224` chars / `~4,056` est. tokens):** `swarm/SKILL.md` (`22` L), `swarm-cooperation/SKILL.md` (`13` L), plus `6` on-demand `swarm/references/*.md` files (`topologies.md` `25` L, `campaigns-and-epochs.md` `26` L, `worktrees-and-oracles.md` `18` L, `domain-playbooks.md` `22` L, `qa-and-verification.md` `18` L, `ade-mission-control.md` `17` L).
- **Packaging & Gates (`scripts/` — `494` L across `3` files):** `install.py` (`392` L: idempotent Windows-safe mirroring via `dirs_exist_ok=True`, backup-protected line-patching of `config.yaml`, `--dry-run`, `--verify`, `--uninstall`), `check_tool_namespaces.py` (`80` L: `hive_*` vs `swarm_*` disjointness gate), `uninstall.py` (`22` L).
- **Verification Pyramid:** `30` pytest modules (`packages/plugin/tests/test_*.py`, `240` collected tests) + `_kit.py` + `integration_probe.py` + `live_ws_probe.py`; plus `packages/desktop/tests/surface.test.mjs` (`2,172` L Node SSR contract suite) and `packages/desktop/tests/browser_verify.mjs` (`4,067` L headless Chromium Playwright suite).

---

## 3. System Layers & Data Flows

```text
[User / Hermes Host]
   ├─ Slash cmds (/swarm*) + Opt-in classifier ──▶ runtime_state.py + commands.py
   ├─ 18 Host Hooks + B1-SEC / Intent / Tier-3  ──▶ hooks.py + intent_guard.py + policies.py
   ├─ 9 Deferred hive_* Tools (3,570.25 tok)    ──▶ tools.py + schemas.py
   │
   ▼
[Persistence & Coordination Bus (<HERMES_HOME>/plugin-data/swarm-bus/)]
   ├─ swarm_bus.db / sessions/<owner>/swarm.db  ──▶ store_schema.py (v8, 19 tables + facts_fts) + bus.py
   ├─ session_lineage.db (3 routing tables)     ──▶ zero-payload ?mode=ro cross-session isolation
   ├─ playbooks.db + blobs/ CAS + audit.log     ──▶ opt-in Reflexion rules + 25 MiB blobs + SHA-256 audit
   │
   ▼
[Execution, Worktrees & Liveness]
   ├─ PersistentRunner + DaemonThreadPool       ──▶ loop_driver.py (state.db resume, steer/withdraw, KV-cache)
   ├─ Git Worktrees + Merge Queue + Campaigns   ──▶ /wt/<hash> MAX_PATH, mklink /J, multi-outcome handback
   ├─ Anti-Stall Watchdog + DomainPacks         ──▶ watchdog.py (S1-S5) + domain_packs.py (11+ packs)
   └─ EventHub + LIVE_MEMBER_STREAM (unbounded active + capped text) ──▶ event_hub.py (lock-free coalescing Desktop bridge)
   │
   ▼
[Board API v3 & Desktop Cockpit]
   ├─ FastAPI Router (/api/plugins/hermes-swarm)──▶ plugin_api.py (15 routes, ?mode=ro) + board_state.py (v3)
   └─ Hermes Desktop Cockpit (plugin.js)        ──▶ WS /ws -> SSE /events -> 3.5s poll -> 5-Tab UI + Mascots
```

1. **Entry, Opt-In & Cold-Session Short-Circuit (`runtime_state.py`, `commands.py`, `hooks.py`):**
   - `register(ctx)` binds `9` tools, `18` hooks, `6` commands, `2` skills, system prompt section (`max_chars=1200`), and `_SwarmDelegationProvider`, then reconciles prior-process `spawning`/`active` rows (`reconcile_stale_active_on_boot`) and starts `watchdog` **only** if open explicit scopes exist.
   - `pre_llm_call` keeps cold conversations O(1) via `_KNOWN_COLD_SESSIONS` and keyword pre-checks. Reading `swarm` skill/schemas enters advisory `_SWARM_DISCOVERY_SESSIONS` (`A2` — never arms); `/swarm <goal>`, `/swarm-goal`, explicit opt-in, or `hive_scope(open)` arms `_SWARM_OPT_IN_SESSIONS`. `G2` authority precedence (`user > repo truth > hooks > schemas/skills > config > memory`) prevents stale `MEMORY.md` overrides.
2. **Hooks & Intent Guards (`hooks.py`, `intent_guard.py`, `policies.py`):**
   - `pre_tool_call` runs envelope unwrapping, blast-radius budget checks, loop-entropy breaker (`>=3`), `B1-SEC` role-as-tool rewrite (`hive_spawn`), Layer-3 opt-in gating, unconditional storage/memory/skill isolation (`CS-1`), `delegate_task` bans, Tier-3 action checks (`pending_external_actions`), Vision-Only Primary enforcement, `EffectiveCapabilities` (`ROLE_PROFILES` + `B3` judge read-only isolation + worktree/scratch confinement + oracle anti-tamper), and `claims` conflict checks.
   - `post_tool_call` tracks `transform_terminal_output` exit codes, records/invalidates `git_tree_sha`-bound `evidence`, and runs `pre_verify` stop checks on mutating builder/verifier turns.
3. **9 `hive_*` Tools & Deferred Schemas (`schemas.py`, `tools.py`):**
   - `swarm-leaf` (`hive_submit` — `491.0` tok), `swarm-collab` (`hive_post`, `hive_inbox`, `hive_memory`, `hive_artifact`, `hive_task`, `hive_review` — `2,001.0` tok), and `swarm-manage` (`hive_scope`, `hive_spawn` — `1,078.25` tok) total `3,570.25` deferred tokens.
   - `tools.py` implements Loose-In / Strict-Out execution: argument unwrapping/aliasing, partitioned DB routing, `B5` attachment/path confinement, and non-raising JSON envelopes (`_ok` / `_fail` with scrubbed paths and typed `error_code`s).
4. **Storage, Bus, DAG, Claims & Playbooks (`store_schema.py`, `bus.py`, `playbooks.py`, `legacy_v6_migrate.py`):**
   - `swarm_bus.db` / `sessions/<owner_key>/swarm.db` uses SQLite WAL (`SCHEMA_VERSION = 8`, `19` base tables + `facts_fts`, `0` views, `0` triggers) with `BEGIN IMMEDIATE` write serialization (`_run_immediate`, 16 jittered retries, nested `SAVEPOINT`s).
   - `session_lineage.db` (`3` tables) routes `session_id`, compacted `tip_session_id`, and `scope_id` to owner-partitioned DBs via `?mode=ro` cold lookups.
   - `claims` + `claim_history` normalize paths across OSes (`claim_normalize_path`, 2D glob overlap DP) and carve subtrees atomically on `claim_transfer`. `audit_chain` links every audited decision via SHA-256 hashes and flags denial spikes (`>=5` in `60s`). `playbooks.db` isolates opt-in Reflexion rules (`<=3` rules / `120` tokens, skipped for blinded judges).
5. **Execution Runner, Worktrees, Watchdog, `DomainPack`s & `EventHub` (`loop_driver.py`, `watchdog.py`, `domain_packs.py`, `event_hub.py`):**
   - `PersistentRunner` lazily binds Hermes internal subagent primitives (`_build_child_preserving_parent_tools`, `_run_child_lifecycle`, `stored_child_session`, `_ActivityIsolatedParentProxy`) and constructs a headless `_build_stand_in_parent` for cold Desktop wakes.
   - On Turn 2+, `wake_teammate` skips `compile_work_packet`, reuses immutable Turn-1 `goal`/`context`/`toolsets` + `_DB_PERSISTED_MARKER` message objects for KV-cache prefix hits, and drains steer tickets (`child.withdraw_steer`) before `roster_park` so zero messages are lost or duplicated.
   - `DaemonThreadPoolExecutor` scales up to `512` threads (`0 = unlimited`), throttled by `_GLOBAL_CONCURRENCY_SEM`, `_LEAF_CONCURRENCY_SEM` (with AIMD `429` multiplicative decrease / additive recovery), and `_scope_semaphore` — all bypassed by coordinators and unblockers.
   - Git worktrees mitigate Windows `MAX_PATH` (`<bus_root>/wt/<sha12>` + `.meta.json`), hydrate `node_modules`/`.venv` via junctions, filter secrets, harvest deliverables on **all** terminal/paused outcomes, and drain through `merge_queue` onto `swarm/<scope>/integrate`.
   - `watchdog.py` runs `S1–S5` stall heuristics every `10s` (`300s` heartbeat for `terminal`/`browser_exec`/`execute_code`) with a bounded 2-nudge ladder escalating up to one `audience="human"` alert + `muted=True`. `event_hub.py` routes typed pub/sub events through a lock-free coalescing Desktop bridge (`0.10s–0.40s`) and `LiveMemberStreamStore` (unbounded active-turn liveness, dynamically capped text buffers, `6s` settle TTL, cross-process `live_state.json` sidecar).
6. **Board API v3 (`board_state.py`, `dashboard/plugin_api.py`):**
   - `board_state.py` (`API_VERSION = 3`) is strictly read-only (`SELECT`/`PRAGMA` only), projecting `7` `slice_revs`-hashed slices (`overview`, `board`, `members`, `graph`, `files`, `blackboard`, `activity`), `DomainPack`-aware workstreams, strict `needs_you` human escalation gating, and `runtime_liveness`/orphan synthesis (`boot_reconcile`, `dead_owner_pid`, `stale_boot_epoch`).
   - `plugin_api.py` exposes `15` routes (14 HTTP + `WS /ws`), opens DBs with `?mode=ro`, enforces viewer/lineage/root-owner authorization and WebSocket `Origin` checks, serves confined CAS attachments (`nosniff`, inert SVG), and pushes event-driven SSE `/events` and coalesced WS `/ws` `patch`/`lane_delta` frames without 1s idle polling.
7. **Desktop 5-Tab Cockpit (`packages/desktop/`):**
   - `useSwarmEvents` connects via `ctx.socket('/ws')`, falling back to gateway SSE (only on `http(s):` or explicit base URL) and `3.5s` HTTP polling, overlaid with `ctx.onEvent('*')` scoped to mounted panes.
   - Renders collapsed `Band` + resizable `Panel` (`MIN_H=300`, `72vh`) across `Overview`, `Board` (ascending feed), `Members` (`cards`/`tiles`/`matrix` + `LaneDetail`), `Files` (`MediaLightbox` swipe/onion-skin), and `Graph` (`Hive`/`Mentions`/`Timeline`/`Flamegraph` + `ScrubberTrack` time-travel replay/fork), with `64x64 crispEdges` WAAPI mascots and EN/AR localization.

---

## 4. Core Security, Concurrency, and Schema Invariants

| Invariant | Enforcement Mechanism |
|---|---|
| **Zero Core Edits & Namespace Disjointness** | Lazy dynamic imports in `loop_driver.py`; `scripts/check_tool_namespaces.py` verifies `9` `hive_*` tools never intersect `antigravity-hermes-bridge` `7` `swarm_*` tools. |
| **Cold-Session & Storage Isolation (`CS-1`, `CS-2`)** | `_KNOWN_COLD_SESSIONS` O(1) short-circuit; zero middleware wrappers; `_guarded_storage_roots` blocks non-`hive_*` access to `swarm-bus` / `swarm-blob://` / `$HERMES_HOME/tools` / skill tampering across all sessions. |
| **Viewer Fencing & `?mode=ro` Reads** | `board_state.resolve_room` never falls back to newest room; `lineage_resolve` validates `stored_session`; root-owner-only writes (`/say`, `/transcript`, `/fork`, `/campaign/control`, `/approvals/resolve`); all `GET` routes use SQLite `?mode=ro`. |
| **Human-Only `needs_you` & 3-Tier Escalation** | Workers escalate to `coordinator`, coordinator to `primary`; only root owner can set `audience="human"`. `awaiting.needs_you` ignores prose `?` and closes cleanly on `scope_close`. |
| **Role, Judge & Oracle Separation (`B3`, `B1-SEC`)** | `B1-SEC` rewrites role-named calls to `hive_spawn` and falls through downstream gates; `can_judge` roles stay read-only even with `allowed_paths` (`review_paths`); `verdict_record` bans self-judging/delta-authors; `oracle_anti_tamper` guards `oracles/`. |
| **Atomic Concurrency & Exact-Once Steers** | All bus mutations use `BEGIN IMMEDIATE` (`_run_immediate`); `child.steer` + `withdraw_steer` + `roster_park` `unread_mentions_for` prevent lost or duplicated messages; claims release on park and re-bind on wake. |
| **Progress-Aware Breaker & `0 = unlimited`** | `0` disables concurrency/depth/wake/cost/epoch/retention caps; pair-bounce breaker resets whenever `(max_artifact_id, done_steps, latest_git_sha)` advances; coordinators/unblockers bypass leaf/global semaphores and AIMD sleeps. |

---

## 5. Package Documentation Index

- **[`docs/BOARD-API.md`](BOARD-API.md)** — Authoritative `API_VERSION = 3` (`"v": 3`) HTTP & WebSocket reference (`15` routes, auth, schemas, status payloads).
- **[`docs/CONSULTATION-BRIEF.md`](CONSULTATION-BRIEF.md)** — Independent frontier architecture consultation brief (baseline metrics, verified code-level tensions/bugs, `8` high-leverage questions, consultant deliverable contract).
- **[`docs/architecture/system-diagram.html`](architecture/system-diagram.html)** — Standalone dark-themed inline SVG end-to-end architecture & security diagram.
- **Subsystem Architecture Dossiers (`docs/architecture/`):**
  1. [`00-v24-decomposition-map.md`](architecture/00-v24-decomposition-map.md) — **authoritative v24 facade map**, old→new module mapping, import rules, measured deltas, verification receipt.
  2. [`01-runtime-hooks-and-guards.md`](architecture/01-runtime-hooks-and-guards.md) — Runtime lifecycle, `18` hooks, opt-in/cold isolation, `intent_guard.py`, `policies.py`, `commands.py`.
  3. [`02-storage-bus-dag-claims.md`](architecture/02-storage-bus-dag-claims.md) — `SCHEMA_VERSION = 8` (`19` tables + `facts_fts`), `session_lineage.db`, `playbooks.db`, CAS blobs, DAG, claims, `audit_chain`.
  4. [`03-execution-runner-worktrees-watchdog.md`](architecture/03-execution-runner-worktrees-watchdog.md) — `PersistentRunner`, `state.db` resume, steer/tail-drain, AIMD, Git worktrees/merge queue, `watchdog.py`, `DomainPack`s, `EventHub`.
  5. [`04-tools-schemas-and-skills.md`](architecture/04-tools-schemas-and-skills.md) — `9` `hive_*` tools, deferred schemas (`3,570.25` tok), `B5` attachment confinement, `C1`/`B4`/`E1–E3`/`D1–D2`, `2` skills + `6` references.
  6. [`05-board-api-transport-telemetry.md`](architecture/05-board-api-transport-telemetry.md) — `board_state.py`, `plugin_api.py`, WS/SSE/Desktop bridge push architecture, `LIVE_TELEMETRY` ⋈ `state.db`, `/flamegraph`, `/replay`/`/fork`.
  7. [`06-desktop-cockpit-packaging-tests.md`](architecture/06-desktop-cockpit-packaging-tests.md) — `packages/desktop` (`22` modules -> `plugin.js`), `64x64` mascots, EN/AR i18n, `scripts/install.py`, live gateway E2E.
  8. [`07-capacity-and-residency.md`](architecture/07-capacity-and-residency.md) — host-reported capacity governor, queue/park/residency, control/verify reservations, deadlock avoidance.
  9. [`08-profile-ladder.md`](architecture/08-profile-ladder.md) — P3–P128 profile presets, seat composition, reporting lines, verification and escalation defaults.
  > Dossiers `01`–`06` are v23 behavioral baselines; their `file:line` pointers resolve through `00-v24-decomposition-map.md`. Dossiers `07`–`08` are v25 work-in-progress baselines.
