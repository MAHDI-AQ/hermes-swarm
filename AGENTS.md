# hermes-swarm-native — agent instructions

A Hermes-native swarm: coordinator is the chat agent, `delegate_task` is the spawn, the board is SQLite, the desktop
half is a Hermes desktop plugin. **Never** import, modify or depend on `MAHDI-AQ/antigravity-hermes-bridge` — that
project bridges Antigravity and is out of scope here.

## Commands

```
python -m pytest packages/plugin/tests -q          # the bus and hook tests
python packages/plugin/board_server.py --dev       # serve the board on 127.0.0.1 for browser work
python scripts/install.py                          # install into ~/.hermes and enable
python scripts/install.py --uninstall              # remove both halves and disable
```

## Layout

| path | what |
|---|---|
| `packages/plugin/bus.py` | SQLite store: rooms, members, messages, notes, claims. Pure stdlib, no threads, no network |
| `packages/plugin/tools.py` | the `hive_*` tool handlers; every one returns a JSON string |
| `packages/plugin/__init__.py` | hooks: `subagent_start/stop`, `pre_llm_call`, `post_compaction`, `/swarm` command |
| `packages/plugin/board_server.py` | loopback HTTP: `GET /canvas` (the board page), `GET /state` (JSON), `GET /events` (SSE signal) for the desktop half |
| `packages/plugin/dashboard/plugin_api.py` | the gateway's `/api/plugins/<name>/` door: `/canvas` URL + `/state` proxy for `ctx.rest` |
| `packages/board/index.html` | the board itself — one self-contained page, no external assets, no network beyond `/state` and `/events` |
| `packages/desktop/plugin.js` | `composer.top` band + panel, one instance per composer (session-scoped by `useComposerSession`); no route, pane or chip |
| `docs/BOARD-UI-SPEC.md` | the board's required features and the `/state` shape |

## Invariants

- A plugin loads once per session: a code change needs a new chat, a config change needs a gateway restart.
- `swarm_id` is the parent session id. Every row is addressed by it; a session never sees another session's rows.
- Tool handlers never raise — they return `{"ok": false, "error": "…"}`. Hooks never raise and are no-ops without a swarm.
- The desktop frame is sandboxed (`allow-scripts allow-forms`) and has no app privileges. It talks to the plugin through
  `plugin.js` and `ctx.rest`, never by importing app code.
- No network beyond `127.0.0.1`. No Node server. No Bearer tokens — the desktop half runs in-process.
- Messages are append-only; read marks and departures are separate columns, never edits to the body.
