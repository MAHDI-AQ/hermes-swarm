# Hermes Swarm

A swarm of agents inside one Hermes session: a primary, one coordinator it spawns, the specialists that coordinator
spawns, a board they mail each other on, scope locks, and a desktop board you can watch.

It is not the Antigravity bridge. `MAHDI-AQ/antigravity-hermes-bridge` connects Hermes workers to an Antigravity IDE
coordinator over MCP; this project has no Antigravity in it and no MCP server. Hermes is the whole system: the chat
agent is the primary, `delegate_task` is the spawn, and the board is a SQLite file.

## What it gives you

- **One swarm per session, two levels deep.** The chat session is the primary; it spawns one coordinator, which
  spawns the specialists. Every one of them joins the same room, and two sessions never share one.
- **A board, not just tool results.** Typed mail (`directive`, `question`, `finding`, `progress`, `need_decision`,
  `task_done`, `ack`) with sequence numbers, `to:` addressing (`primary` is the chat session, `coordinator` the wave
  lead), read marks, and a blackboard of shared notes.
- **Wake-ups.** A coordinator that needs a decision — or closes the wave — is injected into the primary's next turn as
  one line. Specialist chatter wakes the coordinator, not the chat.
- **Spawn from the board.** The caller writes a slot with a role and a goal, gets a paste-ready delegate brief, and the
  child claims the slot when it starts. A specialist cannot register or spawn: depth is 2.
- **Scope locks.** A claim with a TTL on a file set or a topic, so two agents do not edit the same thing.
- **A desktop board** — a page at `/swarm`, a dockable right pane, and a status chip that says how many agents are
  building.

## Layout

```
packages/plugin/    Python: bus (SQLite), tools, hooks, loopback board server
packages/desktop/   Hermes desktop plugin: page, right pane, status chip
docs/               ARCHITECTURE.md, BOARD-UI-SPEC.md
scripts/            install + uninstall (copy into ~/.hermes, enable in config)
```

## Install

```
python scripts/install.py        # links packages/plugin into ~/.hermes/plugins/hermes-swarm
                                 # and packages/desktop into ~/.hermes/desktop-plugins/hermes-swarm
                                 # then enables it in config.yaml
```

A plugin's tools and hooks load when a session starts, so open a new chat after installing. The desktop half appears
after the app reloads its plugins.

## Lineage

The bus is `swarm-bus` v1.1.3, kept and extended in `packages/plugin`. The board's feature set and the desktop hosting
model follow the Antigravity swarm's sidecar UI, without its transport: no Bearer capability tokens, no MCP control
plane, no Node sidecar. See `docs/ARCHITECTURE.md`.
