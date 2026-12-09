# Hermes Swarm (`hermes-swarm`)

Dynamic, session-bound multi-agent orchestration and Agentic Development Environment (ADE) for Hermes. Stays dormant (`$0` / zero DB writes) on simple single-step chats and activates a three-tier team inside your session when complex multi-step work calls for it:

1. **Vision-Only Primary** — the chat session keeps high-level vision, goals, and user acceptance without solo-coding or self-verifying.
2. **`@coordinator` (+ optional `@lead` / `@planner` / `@secretary` helpers)** — plans the DAG, spawns and reassigns domain specialists in parallel waves, tracks blockers, and closes verified work.
3. **Domain Specialists (`26` roles)** — `coder`, `architect`, `strategist`, `designer`, `documenter`, `verifier`, `auditor`, `breaker`, `debugger`, `security`, `perf`, `devops`, `researcher`, `librarian`, `briefer`, `analyst`, `editor`, `critic`, `synthesizer`, `refinery`, and `chore`.

## Key Capabilities (`v18.0.0`)

- **9 Disjoint `hive_*` Tools** (`hive_scope`, `hive_spawn`, `hive_post`, `hive_inbox`, `hive_submit`, `hive_memory`, `hive_artifact`, `hive_task`, `hive_review`) with Loose-In/Strict-Out deferred-tool schemas, batch `hive_spawn(workers=[...])`, batch `hive_scope(action="retire", targets=[...]|target="all_settled")`, `hive_scope(action="list")` alias, and integer artifact ID attachments.
- **Loops-Within-Loops Epoch Engine (`campaigns` / `epochs` / `backlog_items`)** — run `bounded`, `metric`, or `overnight` multi-epoch campaigns with `<= 6 KB` Institutional Memory Capsules across fresh-context epoch boundaries, deduplicated/tombstoned backlog replenishment, 4 deterministic circuit breakers (`oscillation`, `diminishing_returns`, `consecutive_failures`, `cost_cap`), `GET /brief` + `POST /campaign/control`, and `morning_digest.md` / `ctx.post_card` executive summaries.
- **Declarative Cyclic State-Graphs, FTS5 `hive_memory` & 5D Blast-Radius Budgets** — zero-token `evaluate_step_edges` routing (`warm_reassign` / `trigger_step` / `escalate_coordinator` with `max_loops`), DAG cycle rejection + cascading terminal failure skip, SQLite `FTS5` `fact_search` with `max_tokens` packing + `subscribe_facts` auto-wakes, 5-dimensional budget enforcement (`warn_80` / `freeze_100`), append-only `events` ledger, and heterogeneous `model_tier` routing (`reasoning` | `coding` | `fast` | `vision`) with automatic `429`/quota fallback.
- **Native Hermes Plugin Settings (`12` `config_schema` keys), Middleware & Slash Commands** — live `config.yaml` refresh (`max_concurrent_children`, `tree_cap` up to `64`, `default_topology`, `qa_gate_mode`, `require_visual_qa`, `mascot_motion`, `default_members_density`, `collapse_completed_threshold`, `max_cost_usd_default`, `default_epoch_cap`, `auto_model_routing`, `notify_on_complete`), `/swarm-goal` / `/swarm-pause` / `/swarm-resume` commands, and feature-detected `llm_execution`/`tool_execution` middleware.
- **Adaptive Mission Control Cockpit (`packages/desktop`)** — per-pane isolated modals/shortcuts, `Cards` (`64×64`) -> `Squad Tiles` (`48×48`) -> `Workstream/@lead Pods + Pixel Matrix` (`32×32`) with `Auto | Cards | Matrix` density toggle, `CampaignTrajectoryStrip` + collapsible Morning Executive Brief card, `statusBar.right` live pill, `ctx.os.notify` / `ctx.pet.say` alerts, and `64×64` (`512×512` `8×`) `crispEdges` pixel-art mascots.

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
