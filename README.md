# Hermes Swarm (`hermes-swarm`)

Dynamic, session-bound multi-agent orchestration and Agentic Development Environment (ADE) for Hermes. Stays dormant (`$0` / zero DB writes) on simple single-step chats and activates a three-tier team inside your session when complex multi-step work calls for it:

1. **Vision-Only Primary** — the chat session keeps high-level vision, goals, and user acceptance without solo-coding or self-verifying.
2. **`@coordinator` (+ optional `@lead` / `@planner` / `@secretary` helpers)** — plans the DAG, spawns and reassigns domain specialists in parallel waves, tracks blockers, and closes verified work.
3. **Domain Specialists (`26` roles)** — `coder`, `architect`, `strategist`, `designer`, `documenter`, `verifier`, `auditor`, `breaker`, `debugger`, `security`, `perf`, `devops`, `researcher`, `librarian`, `briefer`, `analyst`, `editor`, `critic`, `synthesizer`, `refinery`, and `chore`.

## Key Capabilities (`v17.0.0`)

- **9 Disjoint `hive_*` Tools** (`hive_scope`, `hive_spawn`, `hive_post`, `hive_inbox`, `hive_submit`, `hive_memory`, `hive_artifact`, `hive_task`, `hive_review`) with Loose-In/Strict-Out deferred-tool schemas, batch `hive_spawn(workers=[...])`, batch `hive_scope(action="retire", targets=[...]|target="all_settled")`, `hive_scope(action="list")` alias, and integer artifact ID attachments.
- **Universal Multi-Domain Orchestration & 32-Agent `@lead` Pods** — intent-first domain inference (`software`, `research`, `planning`, `design`, `writing`, `ops`), localization (`translator`/`localizer`/`l10n`, `locales/**`, `*.po`/`*.xliff`), expanded coordinator planning globs, leaf-only concurrency semaphore (`max_concurrent_children`, `tree_cap` 32 up to `64` ceiling) so `@coordinator`/`@lead` wakes never starve, and progressive-disclosure skill guides under `packages/plugin/skills/swarm/references/`.
- **Native Hermes Plugin Settings (`config_schema`)** — 8 configurable options in `plugin.yaml` (`max_concurrent_children`, `tree_cap`, `default_topology`, `qa_gate_mode`, `require_visual_qa`, `mascot_motion`, `default_members_density`, `collapse_completed_threshold`) refreshed live from `config.yaml`.
- **Warm Persistent Teammates & Session-Bound Isolation** — clean `scope_close` transitions workers to `dormant`, warm `hive_spawn` reassignment reuses `saved_sid` history with fresh per-run `run_subagent_id` tracking so Desktop subagent bars persist across wakes, plus own-scratch isolation (`$SWARM_SCRATCH`, `/tmp/`, read-only own-blob heredocs, scratch-confined QA scripts) and root-first capability inheritance.
- **Adaptive Mission Control Cockpit (`packages/desktop`)** — per-pane isolated modals/shortcuts, `Cards` (`64×64`) -> `Squad Tiles` (`48×48`) -> `Workstream/@lead Pods + Pixel Matrix` (`32×32`) with `Auto | Cards | Matrix` density toggle, `900ms` state-dwell anti-flicker, and `64×64` (`512×512` `8×`) `crispEdges` pixel-art mascots.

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
