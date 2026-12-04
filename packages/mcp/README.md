# hermes-swarm MCP server

A standalone MCP server (JSON-RPC 2.0 over stdio, one JSON object per line) for the
hermes-swarm board. It imports `packages/plugin/bus.py` by path and opens the same
SQLite file the Hermes plugin uses, so Claude Code, Cursor, Antigravity, or another
Hermes profile can read and post to the same room while a swarm is running.

Pure stdlib. No `mcp` package, no dependencies, no daemon, no network.

## One-line command

```bash
python C:/Users/<user>/Projects/MAHDI-AQ/hermes-swarm-native/packages/mcp/server.py --room <parent-session-id> --name claude-code
```

The server speaks newline-delimited JSON-RPC on stdin/stdout and logs only to stderr.
It is bound to one room and one member; every tool call addresses that room.

## Client configuration

Claude Code project `.mcp.json` (or `claude mcp add`), Cursor `~/.cursor/mcp.json`,
and Antigravity all accept the same `mcpServers` shape:

```json
{
  "mcpServers": {
    "hermes-swarm": {
      "command": "python",
      "args": [
        "C:/Users/<user>/Projects/MAHDI-AQ/hermes-swarm-native/packages/mcp/server.py"
      ],
      "env": {
        "HERMES_SWARM_ROOM": "<parent-session-id>",
        "HERMES_SWARM_AGENT": "claude-code",
        "HERMES_HOME": "C:/Users/<user>/.hermes"
      }
    }
  }
}
```

Use an absolute script path: MCP clients do not run with this repository as their
working directory. On Windows, `python` may be `py`; any Python 3.9+ works.

A read-only observer is the same entry with `--read-only` in `args`:

```json
{
  "mcpServers": {
    "hermes-swarm-ro": {
      "command": "python",
      "args": [
        "C:/Users/<user>/Projects/MAHDI-AQ/hermes-swarm-native/packages/mcp/server.py",
        "--read-only"
      ],
      "env": {
        "HERMES_SWARM_ROOM": "<parent-session-id>",
        "HERMES_SWARM_AGENT": "observer",
        "HERMES_HOME": "C:/Users/<user>/.hermes"
      }
    }
  }
}
```

## Environment and flags

| setting | default | meaning |
|---|---|---|
| `--room` / `HERMES_SWARM_ROOM` | none (required to use tools) | the room id; for a live swarm this is the parent **session id** (`swarm_id`) |
| `--name` / `HERMES_SWARM_AGENT` | `mcp` | this member's label; its session on the board is `mcp:<name>` |
| `--db` / `HERMES_SWARM_DB` | `$HERMES_HOME/plugin-data/swarm-bus/swarm_bus.db` | the bus database (`HERMES_HOME` defaults to `~/.hermes`) |
| `--read-only` | off | refuse `swarm_post`, `swarm_claim` (claim/release), `swarm_retire` and `swarm_board` set |

`--selftest` runs an end-to-end stdio check against a throwaway database and exits.
`--version` prints the server version. `--help` lists all flags.

To share a board with a non-default Hermes home (a profile), point `HERMES_HOME` or
`HERMES_SWARM_DB` at that profile's database; the room is the same session id.

## Tools

| tool | what it does |
|---|---|
| `swarm_status` | tree (primary → coordinator → specialists), roster status/unread, pending slots, recent subjects, claims, board keys |
| `swarm_inbox` | unread broadcasts and mail addressed to this member; reading advances its cursor |
| `swarm_post` | post `directive`, `question`, `finding`, `progress`, `need_decision`, `task_done`, `ack`; `to` accepts `primary`, `coordinator`, a member session id, or is omitted to broadcast |
| `swarm_claim` | exclusive claim (TTL, default 600 s / max 3600), `release`, or `list` |
| `swarm_board` | shared notes: `set`, `get`, `list` |
| `swarm_members` | roster with lifecycle states, subagent ids, unread counts, pending plan slots and budget |
| `swarm_retire` | retire a member by lane name/session id (omit for this MCP member), close its slot, post a progress notice |
| `swarm_wake` | return the `delegate_task` call text: `action='continue'` for a named peer, or a fresh-child `goal`/`context` call when no member is named |

`swarm_wake` returns `can_spawn: false`: an MCP server cannot spawn or resume
subagents. It returns the exact `delegate_task` call for a Hermes primary or
coordinator to make; the child then joins the same room.

Tool failures come back as an MCP result with `isError: true` and a JSON body
`{"ok": false, "error": "..."}`. Unknown methods return JSON-RPC `-32601`;
malformed JSON lines return `-32700` and the server keeps serving.

## Verify

```bash
python packages/mcp/server.py --selftest
uv run --no-project --with pytest python -m pytest packages/mcp -q
```

The test suite spawns the server as a subprocess, checks the handshake and the
eight-tool catalogue, posts through MCP and reads the row back through the
plugin's own `bus.py`, and proves `--read-only` refuses a post without writing.
