# Hermes Swarm (`hermes-swarm`)

Dynamic, session-bound multi-agent orchestration and Agentic Development Environment (ADE) for Hermes. Stays dormant (`$0` / zero DB writes) on simple single-step chats and activates a three-tier team inside your session when complex multi-step work calls for it:

1. **Vision-Only Primary** — the chat session keeps high-level vision, goals, and user acceptance without solo-coding or self-verifying.
2. **`@coordinator` (+ optional `@lead` / `@planner` / `@secretary` helpers)** — plans the DAG, spawns and reassigns domain specialists in parallel waves, tracks blockers, and closes verified work.
3. **Domain Specialists (`26` roles)** — `coder`, `architect`, `strategist`, `designer`, `documenter`, `verifier`, `auditor`, `breaker`, `debugger`, `security`, `perf`, `devops`, `researcher`, `librarian`, `briefer`, `analyst`, `editor`, `critic`, `synthesizer`, `refinery`, and `chore`.

## Key Capabilities (`v24.0.0`)

- **Production hardening (46 verified defects, Waves 0–5)** — P0 lifecycle/worktree/security repairs, non-deferred teammate `hive_*` tools, O(1) cold-session cost, SQLite scale engine (`scope_counters`, `runtime_kv`, `retention_pass`), O(1) incremental `/state` and `/flamegraph`, atomic Windows stage-and-swap installer with SHA-256 `--verify`, and a facade-preserving backend decomposition (`_bus`, `_tools`, `_hooks`, `_guard`, `_runner`, `_board`, `dashboard`) with 24/7 live-gateway E2E coverage.
- **9 Disjoint `hive_*` Tools** (`hive_scope`, `hive_spawn`, `hive_post`, `hive_inbox`, `hive_submit`, `hive_memory`, `hive_artifact`, `hive_task`, `hive_review`) with Loose-In/Strict-Out deferred-tool schemas, `hive_scope(action="integrate")` zero-turn `merge_queue` drain, `hive_scope(action="fork"|"suspend"|"resume")`, `hive_scope(action="audit_verify"|"approvals_list"|"approval_resolve")`, `hive_task(action="adopt_winner"|"plan_steps"|"cancel"|"reparent")`, and `hive_review(ab_swap=...)`.
- **CWD-Safe Worktree Shell, Venv Read-Only QA & Auto-Handback** — worktree-isolated writers can run `pytest`, `node`, and `git commit` inside their own `worktree_path` (while `project_root` writes/commits and escapes stay blocked), `verifier`/`critic`/`auditor` execute project suites read-only with scratch cache dirs, `collect_worktree_handback_files` mirrors gitignored screenshots/reports back to `project_root` + CAS, and **3-Tier QA** + `campaign_pending_summary` eliminate redundant gate loops.
- **Research-Lab Mission Control Cockpit (`packages/desktop`)** — Modular ES source (`packages/desktop/src/*.js` built via `node packages/desktop/build.mjs` into `packages/desktop/plugin.js`), Time-Travel Replay Scrub Bar (`Live` vs `Replay #seq`) + `[Fork from #seq]`, Critical-Path Token/Latency Flamegraph (`GET /flamegraph`), Pod-Level Live Steering (`[Pause Pod]`/`[Resume Pod]`/`[Whisper]`), calm Orphan Session Recovery, Artifact Studio (`Unified | Split` diff, Before/After Swipe + Onion-Skin `MediaLightbox`, Rubric Scorecards), and `64×64` `crispEdges` pixel-art mascots.
- **11 `DomainPack`s, Contract-Net Affinity, Dynamic Topology Morphing & Opt-In `playbooks.db`** — built-in packs across 11 fields + custom `packs/*.yaml`, intent-first `_infer_domain_profile`, `score_warm_affinity`, `should_morph_step_to_subgraph`, `/swarm-replay`, `22` native `config_schema` settings (`0 = unlimited` limits), and sanitized `playbooks.db` (never touching `MEMORY.md`).
- **4-Tier Guardrails, SHA-256 `audit_chain`, Loops-Within-Loops & FTS5 `hive_memory`** — parameter-bound Tier-3 approvals + Morning Approval Queue, tamper-evident SHA-256 `audit_chain`, oracle anti-tamper custody, `sycophancy_guard`, `citation_oracle_failed`, `race_group` tournaments, `bounded`/`metric`/`overnight` campaigns, and zero-token `evaluate_step_edges`.

## Layout

```text
packages/plugin/    Python plugin: SQLite bus, tools, hooks, policies, watchdog, dashboard API, skills
packages/desktop/   Hermes Desktop plugin: modular src/*.js + build.mjs -> plugin.js, 5-tab ADE cockpit
scripts/            install.py, uninstall.py, and check_tool_namespaces.py
LICENSE             MIT License
CHANGELOG.md        Versioned release notes
```

## Install & Uninstall

```bash
python scripts/install.py            # install plugin, desktop half, and all skills; enable in config.yaml
python scripts/install.py --verify   # verify installed files, config enablement, version parity, and imports
python scripts/install.py --dry-run  # preview changes without modifying files
python scripts/uninstall.py          # remove plugin, desktop half, and skills; disable in config.yaml
```

`install.py` copies the runtime plugin into `$HERMES_HOME/plugins/hermes-swarm`, the desktop UI into `$HERMES_HOME/desktop-plugins/hermes-swarm`, and all bundled skills (`swarm`, `swarm-cooperation`) into `$HERMES_HOME/skills/`, excluding test suites and caches, and enables `hermes-swarm` in `config.yaml` (creating `plugins.enabled`/`disabled` idempotently if needed; `--hermes-home <dir>` overrides `$HERMES_HOME`).

Open a new chat session to load the plugin tools and hooks, and reload the Hermes Desktop app to mount the cockpit UI.

## Verification

```bash
pytest packages/plugin/tests -q --tb=short
node packages/desktop/build.mjs
node packages/desktop/tests/surface.test.mjs
node packages/desktop/tests/browser_verify.mjs
python scripts/check_tool_namespaces.py --ours packages/plugin/plugin.yaml
python scripts/audit_score.py --selftest
```

The `scripts/audit_score.py` gate and the 101-question v25 bank live under
[`docs/v25/`](docs/v25/README.md). It exits `1` on any open P0/P1 or coverage gap and `2` when it
measured nothing.

## Versions

**`packages/plugin/plugin.yaml` is canonical (`24.0.0`)**: `packages/plugin/__init__.py` (`VERSION`), `packages/plugin/bus.py` (`VERSION`), bundled skill frontmatter (`skills/*/SKILL.md`), and `packages/desktop/.hermes-package.json` (`plugin.js` fallback + live `/state` metadata) stay in lockstep (`24.0.0`).

## License

MIT — see [LICENSE](LICENSE).
