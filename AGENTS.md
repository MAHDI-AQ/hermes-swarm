# hermes-swarm-native — agent instructions

A Hermes-native, 100% plugin-only swarm: `@coordinator` orchestrates `hive_*` teammates (`hive_spawn`), the coordination store is SQLite (`bus.py` + `board_state.py`), the gateway API runs via `dashboard/plugin_api.py`, and the desktop cockpit is a Hermes Desktop plugin (`packages/desktop/src/*` -> `build.mjs` -> `plugin.js`). **Never** import, modify, or depend on `antigravity-hermes-bridge` or modify `hermes-agent` core.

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
| `packages/plugin/plugin.yaml` | Canonical plugin manifest (`version: "24.0.0"`), tools, hooks, commands, and `config_schema` |
| `packages/plugin/bus.py` | SQLite store (`swarm_bus.db`): scopes, members, steps, messages, notes, claims, verdicts, artifacts |
| `packages/plugin/board_state.py` | Board API v3 state builder (`API_VERSION = 3`): workstreams, `runtime_liveness`/orphans, `needs_you`, `claim_history`, `verdicts` |
| `packages/plugin/tools.py` | The 9 `hive_*` tool handlers; every handler returns a JSON string |
| `packages/plugin/__init__.py` | Lifecycle hooks (`subagent_start/stop`, `pre_llm_call`, `post_compaction`, etc.) & `/swarm*` commands |
| `packages/plugin/dashboard/plugin_api.py` | FastAPI gateway router `/api/plugins/hermes-swarm/`: `/state`, event-driven SSE `/events`, WS `/ws`, `/flamegraph`, `/say` |
| `packages/desktop/src/*.js` + `build.mjs` | Modular ES source bundled cleanly into `packages/desktop/plugin.js` (`composer.top` band + 5-tab ADE cockpit) |
| `packages/plugin/skills/` | Bundled `swarm` and `swarm-cooperation` skills installed to `$HERMES_HOME/skills/` |
| `scripts/install.py` + `scripts/uninstall.py` | Idempotent installer/uninstaller & `--verify` parity check |

## Hermes Lab VM (isolated plugin testing)

Use the dedicated WSL2 distro `hermes-lab` for live Hermes/plugin experiments. Never restart or mutate the
primary Hermes install to test plugin code. This section is deliberately sprint-agnostic: sync the repo to
whatever branch or release is under test, and do not encode a version number here.

- **Launch:** `wsl -d hermes-lab -u hermes -- bash -lc 'export PATH="$HOME/.local/bin:$PATH"; hermes ...'`
- **Repo:** clone this repository into `~/hermes-swarm-native`; before each experiment, fetch and check out the
  branch under test. Install with `python3 scripts/install.py`; verify with
  `hermes plugins doctor hermes-swarm --ci` (expect the manifest's tool/hook counts).
- **Model policy:** use only the route configured in the VM; do not let delegation or auxiliary tasks fall back
  to another model. The current lab route is `opencode-go` / `deepseek-v4.1-flash` with
  `agent.reasoning_effort: medium` and `delegation.reasoning_effort: medium`. The owner may change this route;
  change it in config, not in this file.
- **Quota discipline:** prefer unit/integration tests that make no LLM calls. Run targeted tests first; the full
  suite only before integration. One minimal live completion per test batch; keep
  `delegation.max_concurrent_children` small and `max_spawn_depth: 1`. Kill the swarm and terminate the distro
  after the experiment. The goal is to prove functionality, not to ship a finished product in the VM.
- **Secrets:** `.env` is `0600`; copy only the needed key into the VM; never print or commit credentials.
- **Closeout:** record the evidence, kill the swarm, `wsl --terminate hermes-lab`, and export a snapshot when a
  configuration is worth keeping. A green unit suite is not a live-swarm proof; a live-swarm proof is not a
  reason to leave the VM running.

## Invariants

- **100% Plugin-Only**: Zero edits to `hermes-agent` core. A plugin loads once per session: code changes require a new chat, config changes require a gateway restart.
- **Canonical Version Lockstep**: `packages/plugin/plugin.yaml` is the single source of truth for the version; keep `__init__.py`, `bus.py`, `skills/*/SKILL.md`, and `packages/desktop/.hermes-package.json` in lockstep with it. Never hardcode a version in docs or tests.
- **Session & Scope Isolation**: Every row is addressed by `swarm_id` / `scope_id`; a session never leaks into another session's rows.
- **Fail-Safe Handlers & Sandbox**: Tool handlers never raise (return `{"ok": false, "error": "…"}`). Hooks never raise and are no-ops without a swarm. The desktop plugin runs in-process via `ctx.rest` and `ctx.socket('/ws')`, never importing app internals.
- **No Idle Polling / Append-Only Messages**: `/events` SSE and `/ws` wake via `EVENT_HUB` + `PRAGMA data_version` checks (zero 1s idle SQLite polling). Messages are append-only.
