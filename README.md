# Hermes Swarm (`hermes-swarm`)

Dynamic, session-bound multi-agent orchestration and Agentic Development Environment (ADE) for Hermes. Stays dormant (`$0` / zero DB writes) on simple single-step chats and activates a three-tier team inside your session when complex multi-step work calls for it:

1. **Vision-Only Primary** — the chat session keeps high-level vision, goals, and user acceptance without solo-coding or self-verifying.
2. **`@coordinator` (+ optional `@lead` / `@planner` / `@secretary` helpers)** — plans the DAG, spawns and reassigns domain specialists in parallel waves, tracks blockers, and closes verified work.
3. **Domain Specialists (`26` roles)** — `coder`, `architect`, `strategist`, `designer`, `documenter`, `verifier`, `auditor`, `breaker`, `debugger`, `security`, `perf`, `devops`, `researcher`, `librarian`, `briefer`, `analyst`, `editor`, `critic`, `synthesizer`, `refinery`, and `chore`.

## Key Capabilities (`v20.0.0`)

- **9 Disjoint `hive_*` Tools** (`hive_scope`, `hive_spawn`, `hive_post`, `hive_inbox`, `hive_submit`, `hive_memory`, `hive_artifact`, `hive_task`, `hive_review`) with Loose-In/Strict-Out deferred-tool schemas, `hive_scope(action="fork")` counterfactual branching, `hive_scope(action="audit_verify"|"approvals_list"|"approval_resolve")`, `hive_task(action="adopt_winner")`, and `hive_review(ab_swap=...)`.
- **Research-Lab Mission Control Cockpit (`packages/desktop`)** — Time-Travel Replay Scrub Bar (`Live` vs `Replay #seq` via `GET /replay`) + `[Fork from #seq]` (`POST /fork`), Critical-Path Token/Latency Flamegraph (`GET /flamegraph` + `Critical Path Only` toggle + click-to-jump), Pod-Level Live Steering (`[Pause Pod]`/`[Resume Pod]`/`[Whisper]` via `POST /say`), Artifact Studio (`Unified | Split` diff toggle, Before/After Swipe Slider + Onion-Skin overlay in `MediaLightbox`, Rubric Scorecards), and `64×64` `crispEdges` pixel-art mascots.
- **Contract-Net Affinity, Dynamic Topology Morphing & Opt-In Isolated `playbooks.db`** — `score_warm_affinity` teammate ranking, `should_morph_step_to_subgraph` (`topology.morph_recommended` on `>=2` failures or `>=70%` budget), `/swarm-replay` command, `18` native `config_schema` settings (`playbooks_opt_in`, `enable_flamegraph_spans`, `dynamic_topology_morph`), and sanitized `playbooks.db` (quarantine -> promote -> select `<=3`/`<=120 tok` -> auto-demote, never touching `MEMORY.md`).
- **Git Worktree-per-Worker Pool, 11 `DomainPack`s, 4-Tier Guardrails & SHA-256 `audit_chain`** — isolated `swarm/<scope_id>/<lane_name>` worktrees + `merge_queue` rebase, 11 built-in `DomainPack`s + custom `packs/*.yaml`, parameter-bound Tier-3 approvals + Morning Approval Queue, tamper-evident SHA-256 `audit_chain`, oracle anti-tamper custody, `sycophancy_guard`, `citation_oracle_failed`, and `race_group` tournaments.
- **Loops-Within-Loops Epoch Engine, Cyclic State-Graphs & FTS5 `hive_memory`** — `bounded`/`metric`/`overnight` campaigns, `<= 6 KB` Epoch Capsules, 4 circuit breakers, zero-token `evaluate_step_edges`, 5D blast-radius budgets, and heterogeneous `model_tier` routing.

## Layout

```text
packages/plugin/    Python plugin: SQLite bus, tools, hooks, policies, watchdog, dashboard API, skills
packages/desktop/   Hermes Desktop plugin: in-session band, 5-tab ADE panel, 64×64 pixel mascot engine
scripts/            install.py, uninstall.py, and check_tool_namespaces.py
LICENSE             MIT License
CHANGELOG.md        Versioned release notes
```

## Install

```bash
python scripts/install.py
```

This copies the runtime plugin into `$HERMES_HOME/plugins/hermes-swarm`, the desktop UI into `$HERMES_HOME/desktop-plugins/hermes-swarm`, and the bundled `swarm` skill into `$HERMES_HOME/skills/swarm`, excluding test suites and caches, and enables `hermes-swarm` in `config.yaml`.

Open a new chat session to load the plugin tools and hooks, and reload the Hermes Desktop app to mount the cockpit UI.

## Verification

```bash
pytest packages/plugin/tests -q --tb=short
node packages/desktop/tests/surface.test.mjs
node packages/desktop/tests/browser_verify.mjs
python scripts/check_tool_namespaces.py --ours packages/plugin/plugin.yaml
```

## Versions

**`packages/plugin/plugin.yaml` is canonical**: `packages/plugin/__init__.py` (`VERSION`), `packages/plugin/bus.py` (`VERSION`), bundled skill frontmatter (`SKILL.md`), and `packages/desktop/.hermes-package.json` (`plugin.js`) are verified in lockstep (`17.0.0`).

## License

MIT — see [LICENSE](LICENSE).
