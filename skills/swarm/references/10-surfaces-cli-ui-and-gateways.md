# Surfaces: CLI, Desktop Cockpit, Gateway & Kanban

## Slash commands and CLI
- `/swarm <goal>` opens or drives a swarm; `/swarm status`, `/swarm pause`, `/swarm resume`, `/swarm stop` control it. `/swarm-goal` starts a long-running campaign; `/swarm-replay` inspects prior state.
- `/swarm` commands are handled by the command layer; do not duplicate their response from a hook in the same turn.
- CLI aliases (`hermes swarm <status|eval|history|hygiene|packs|evolution|open-ui>`) mirror the cockpit for headless hosts.

## Desktop Cockpit and Board API
- The gateway exposes `/api/plugins/hermes-swarm/` endpoints: `/state` (Board API v3 payload), SSE `/events`, WebSocket `/ws`, `/flamegraph` and `/say`.
- The Desktop plugin runs in-process via `ctx.rest` and `ctx.socket('/ws')`; it never imports host app internals.
- Updates are event-driven: SSE/WS wake on bus events and `PRAGMA data_version`; no idle polling loops. Messages are append-only.

## Gateway messaging and Kanban
- Messaging cards update one in-place progress message with Approve/Option/Undo buttons; privileged actions check the session actor. Attachments from email/gateway land in the Space `sources/`.
- Kanban hooks sync board state through `ctx.dispatch_tool('kanban_*', ...)` using the profile name; they do not shell out to a CLI.
- Standalone `GET /ui` serves the same cockpit shell for browser/IDE webviews.

Anti-patterns: hardcoding dashboard URLs or host paths; polling `/state` every second from a component; duplicating command replies in hooks; exposing internal IDs in user-facing surfaces.
