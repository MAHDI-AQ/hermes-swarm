# Hermes Swarm (`hermes-swarm`)

Dynamic, session-bound multi-agent orchestration and Agentic Development Environment (ADE) for Hermes. Stays dormant (`$0` / zero DB writes) on simple single-step chats and activates a three-tier team inside your session when complex multi-step work calls for it:

1. **Vision-Only Primary** — the chat session keeps high-level vision, goals, and user acceptance without solo-coding or self-verifying.
2. **`@coordinator` (+ optional `@lead` / `@planner` / `@secretary` helpers)** — plans the DAG, spawns and reassigns domain specialists in parallel waves, tracks blockers, and closes verified work.
3. **Domain Specialists (`26` roles)** — `coder`, `architect`, `strategist`, `designer`, `documenter`, `verifier`, `auditor`, `breaker`, `debugger`, `security`, `perf`, `devops`, `researcher`, `librarian`, `briefer`, `analyst`, `editor`, `critic`, `synthesizer`, `refinery`, and `chore`.

## Key Capabilities (`v16.0.0`)

- **9 Disjoint `hive_*` Tools** (`hive_scope`, `hive_spawn`, `hive_post`, `hive_inbox`, `hive_submit`, `hive_memory`, `hive_artifact`, `hive_task`, `hive_review`) with Loose-In/Strict-Out deferred-tool schemas, batch `hive_spawn(workers=[...])`, and batch `hive_scope(action="retire", targets=[...]|target="all_settled")`.
- **Warm Persistent Teammates** — clean `scope_close` transitions workers to `dormant` rather than discarding context; follow-up `hive_spawn` calls can warmly reassign finished teammates (`attempt += 1`) with wake coalescing and automatic write-claim release on `hive_submit(done)`.
- **Independent QA & Security Boundaries** — session-partitioned SQLite WAL storage (`swarm-bus/sessions/<owner_key>/swarm.db`), path-confined file claims, root-first toolset inheritance (so `verifier`/`critic`/`designer` keep `vision` and `browser`), `blind_visual_verdict` protection, per-lane `$SWARM_SCRATCH` isolation, and independent judge-backed verification before clean close.
- **Desktop ADE Cockpit (`packages/desktop`)** — per-session band and expandable panel above the composer with `Overview` (`MissionPhaseHud` + `Blackboard`), `Board`, `Members` (smart `Completed` collapse at scale), `Files`, and interactive `Graph` / `Timeline` waterfall, powered by `64×64` (`512×512` `8×`) `crispEdges` pixel-art mascots across 11 live activity states and 3 Standby vignettes.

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

**`packages/plugin/plugin.yaml` is canonical**: `packages/plugin/__init__.py` (`VERSION`), `packages/plugin/bus.py` (`VERSION`), bundled skill frontmatter (`SKILL.md`), and `packages/desktop/.hermes-package.json` (`plugin.js`) are verified in lockstep (`16.0.0`).

## License

MIT — see [LICENSE](LICENSE).
