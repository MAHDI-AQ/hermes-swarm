# hermes-swarm-native — agent instructions

A Hermes-native, 100% plugin-only swarm: `@coordinator` orchestrates `hive_*` teammates (`hive_spawn`), the coordination store is SQLite (`bus.py` + `board_state.py`), the gateway API runs via `dashboard/plugin_api.py`, and the desktop cockpit is a Hermes Desktop plugin (`packages/desktop/src/*` -> `build.mjs` -> `plugin.js`). **Never** import, modify, or depend on `antigravity-hermes-bridge` or modify `hermes-agent` core.

## Critical orchestration rule

**The parent agent does not do the work; it dispatches it.** The parent must never read or search files, edit files, run terminal commands, or run tests/CI checks itself. Every investigation, implementation, test run, documentation edit, verification, and CI check is dispatched to subagents via `delegate_task`. The parent only dispatches, aggregates, and integrates — minimal `git commit`/`git push` is permitted only after a subagent wave has been verified. Violating this rule is a **hard failure** of the task.

## Commands

```bash
pytest packages/plugin/tests -q --tb=short                 # Python bus, tool, hook, and Board API tests
node packages/desktop/build.mjs                            # Bundle packages/desktop/src/*.js -> plugin.js
node packages/desktop/tests/surface.test.mjs               # Desktop SSR contract checks
node packages/desktop/tests/browser_verify.mjs             # Headless Chromium Desktop verification
python scripts/install.py [--dry-run] [--verify]           # Install into $HERMES_HOME and enable
python scripts/uninstall.py [--dry-run]                    # Remove installed halves and disable
```

## Layout

| path | what |
|---|---|
| `packages/plugin/plugin.yaml` | Canonical plugin manifest (`version: "0.27.1"`), tools, hooks, commands, and `config_schema` |
| `packages/plugin/bus.py` | SQLite store (`swarm_bus.db`): scopes, members, steps, messages, notes, claims, verdicts, artifacts |
| `packages/plugin/board_state.py` | Board API v3 state builder (`API_VERSION = 3`): workstreams, `runtime_liveness`/orphans, `needs_you`, `claim_history`, `verdicts` |
| `packages/plugin/tools.py` | The 9 `hive_*` tool handlers; every handler returns a JSON string |
| `packages/plugin/__init__.py` | Lifecycle hooks (`subagent_start/stop`, `pre_llm_call`, `post_compaction`, etc.) & `/swarm*` commands |
| `packages/plugin/dashboard/plugin_api.py` | FastAPI gateway router `/api/plugins/hermes-swarm/`: `/state`, event-driven SSE `/events`, WS `/ws`, `/flamegraph`, `/say` |
| `packages/desktop/src/*.js` + `build.mjs` | Modular ES source bundled cleanly into `packages/desktop/plugin.js` (`composer.top` band + 5-tab ADE cockpit) |
| `packages/plugin/skills/` | Bundled `swarm` and `swarm-cooperation` skills installed to `$HERMES_HOME/skills/` |
| `scripts/install.py` + `scripts/uninstall.py` | Idempotent installer/uninstaller & `--verify` parity check |

## Isolated live testing

Run live Hermes/plugin experiments in an isolated Hermes profile or a throwaway VM/container with its own
`HERMES_HOME`. Never mutate or restart the primary Hermes install to test plugin code: install with
`python3 scripts/install.py`, verify with `hermes plugins doctor hermes-swarm --ci`, and prove live behaviour
there. Prefer tests that make no LLM calls; use the host's configured model route rather than hardcoding one.
Record the evidence, tear down the test profile/VM, and leave no credentials or state behind. A green unit
suite is not a live-swarm proof, and a live-swarm proof is not a reason to leave the isolated environment
running.

## Invariants

- **100% Plugin-Only**: Zero edits to `hermes-agent` core. A plugin loads once per session: code changes require a new chat, config changes require a gateway restart.
- **Canonical Version Lockstep**: `packages/plugin/plugin.yaml` is the single source of truth for the version; keep `__init__.py`, `bus.py`, `skills/*/SKILL.md`, and `packages/desktop/.hermes-package.json` in lockstep with it. Never hardcode a version in docs or tests.
- **Session & Scope Isolation**: Every row is addressed by `swarm_id` / `scope_id`; a session never leaks into another session's rows.
- **Fail-Safe Handlers & Sandbox**: Tool handlers never raise (return `{"ok": false, "error": "…"}`). Hooks never raise and are no-ops without a swarm. The desktop plugin runs in-process via `ctx.rest` and `ctx.socket('/ws')`, never importing app internals.
- **No Idle Polling / Append-Only Messages**: `/events` SSE and `/ws` wake via `EVENT_HUB` + `PRAGMA data_version` checks (zero 1s idle SQLite polling). Messages are append-only.
