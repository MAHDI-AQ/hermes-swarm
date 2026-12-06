# Hermes Swarm

A swarm of agents inside one Hermes session: a primary, one coordinator it spawns, the specialists that coordinator
spawns, a board they mail each other on, scope locks, and a desktop board you can watch.

It is not the Antigravity bridge. The `antigravity-hermes-bridge` project connects Hermes workers to an Antigravity IDE
coordinator over MCP; this project has no Antigravity in it. Hermes is the whole system: the chat agent is the
primary, `delegate_task` is the spawn, and the board is a SQLite file. `packages/mcp/` is an **optional** stdio MCP
transport over that same board — eight tools for an external client (Claude Code, Cursor, another profile) to read
and post while a swarm runs. Nothing in the swarm needs it; the plugin's tools are in-process.

## What it gives you

- **One swarm per session, two levels deep.** The chat session is the primary; it spawns one coordinator, which
  spawns the specialists. Every one of them joins the same room, and two sessions never share one.
- **A board, not just tool results.** Typed mail (`directive`, `question`, `finding`, `progress`, `need_decision`,
  `task_done`, `verdict`, `steer`, `ack`) with sequence numbers, `to:` addressing (`primary` is the chat session,
  `coordinator` the wave lead), per-channel read marks, and a blackboard of shared notes.
- **Wake-ups.** A coordinator that needs a decision — or closes the wave — is injected into the primary's next turn as
  one line. Specialist chatter wakes the coordinator, not the chat.
- **Spawn from the board.** The caller writes a slot with a role and a goal, gets a paste-ready delegate brief, and the
  child claims the slot when it starts. A specialist cannot register or spawn: depth is 2.
- **Scope locks.** A claim with a TTL on a file set or a topic, so two agents do not edit the same thing.
- **The swarm, inside the session it belongs to** — one band above that chat's composer (agents, feed, claims, notes),
  mounted per composer so a split/tiled session shows its own swarm and never another chat's. No room, no surface.

## Layout

```
packages/plugin/    Python: bus (SQLite), tools, hooks, loopback board server
packages/desktop/   Hermes desktop plugin: the per-session composer band + panel
packages/mcp/       optional stdio MCP transport over the same board (8 tools)
docs/               ARCHITECTURE.md, BOARD-API.md, BOARD-UI-SPEC.md, PARITY.md,
                    COMPARISON-antigravity.md, ORCHESTRATION-MODES.md, AUDIT-RECEIPT-*.md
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

## Versions

One version per package. **`packages/plugin/plugin.yaml` is canonical**: `packages/plugin/__init__.py`'s `VERSION`,
the bundled skill's frontmatter and the manifest all carry the same number, and `packages/plugin/tests/test_versions.py`
fails the suite when they drift — as it does when `docs/BOARD-API.md` documents a payload `v` the server does not
serve. `packages/desktop` and `packages/mcp` are separate packages on their own release beat; they are **not** pinned
to the plugin's version, so do not bump them to match by hand.

## Lineage

The bus is `swarm-bus` v1.1.3, kept and extended in `packages/plugin`. The board's feature set and the desktop hosting
model follow the Antigravity swarm's sidecar UI without its transport: no HTTP control plane, no Node sidecar, and no
Bearer capability tokens — the only credential is the per-start token the loopback server mints for itself
(`docs/BOARD-API.md` §Security). See `docs/ARCHITECTURE.md`.
