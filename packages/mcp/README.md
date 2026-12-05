# hermes-swarm MCP server

A standalone MCP server (JSON-RPC 2.0 over stdio, one JSON object per line) for the
hermes-swarm board. It imports `packages/plugin/bus.py` by path and opens the same
SQLite file the Hermes plugin uses, so Claude Code, Cursor, Antigravity, or another
Hermes profile can read and post to the same room while a swarm is running.

Pure stdlib. No `mcp` package, no dependencies, no daemon, no network.

## One-line command

```bash
python C:/Users/<user>/Projects/MAHDI-AQ/hermes-swarm-native/packages/mcp/server.py \
  --room <parent-session-id> --room-token <token> --name claude-code \
  --db "C:/Users/<user>/AppData/Local/hermes/plugin-data/swarm-bus/swarm_bus.db"
```

The server speaks newline-delimited JSON-RPC on stdin/stdout and logs only to stderr.
It is bound to one room and one member; every tool call addresses that room.

## Joining a room is granted, never guessed

A room id **is** a session id, and session ids are printed in status output, logs and
board listings. So the id alone is not access: a `--room` request must name a room on
the owner's allowlist **and** present that room's token.

The allowlist is `mcp_rooms.json`, a sibling of `swarm_bus.db` (so `--db` selects both
the board and its grants — a client cannot read one board's roster against another
board's allowlist):

```json
{
  "rooms": [
    {"room": "<parent-session-id>", "token": "<secret>", "created_ts": 1.0, "note": ""}
  ]
}
```

The owner mints an entry; nothing mints one automatically:

```bash
# mint a token for one room (the room must already exist — see below)
python .../packages/mcp/server.py --grant-room <parent-session-id> \
  --db "…/plugin-data/swarm-bus/swarm_bus.db"
# → prints the JSON stanza and appends it to mcp_rooms.json (mode 0600 on POSIX;
#   on Windows it rewrites the ACL with icacls, best effort, never fatal)

# which rooms are granted? ids only — tokens are never printed
python .../packages/mcp/server.py --list-rooms --db "…/swarm_bus.db"
```

Carry the token any one of three ways:

1. `--room-token <token>` in `args` (or `HERMES_SWARM_ROOM_TOKEN` in the client's `env`);
2. `HERMES_SWARM_ROOM_TOKEN` in the environment;
3. a `room_token` field on the individual tool call.

Tokens are compared with `hmac.compare_digest`. The allowlist is re-read on every tool
call, so editing `mcp_rooms.json` (or removing an entry) takes effect without a restart.
Every refusal is a normal MCP result with `isError: true` and a sentence saying what to
do; none of them falls back to "some other room":

| what you asked for | answer |
|---|---|
| a room that is not in `mcp_rooms.json` | refused — the owner must `--grant-room` it |
| a granted room with no token | refused — pass `--room-token` / `HERMES_SWARM_ROOM_TOKEN` |
| a granted room with a wrong token | refused — ask the owner to re-grant |
| `mcp_rooms.json` missing entirely | every join is refused; `initialize`, `tools/list` and `ping` still answer |

**The server never opens a room.** If the id is not in `swarms` it refuses and tells you
to start the swarm in its own chat (`hive_register` there opens the room for that
session), then grant the MCP client a token. Only the owning chat creates rooms; an MCP
client that could would be able to bind a session id it does not own.

## Point it at the plugin's database, not at a guess

The plugin writes `plugin-data/swarm-bus/swarm_bus.db` under the **Hermes data root**,
which is not always `~/.hermes`. On this machine the root is
`C:/Users/<user>/AppData/Local/hermes`, so the live board is:

```
C:/Users/<user>/AppData/Local/hermes/plugin-data/swarm-bus/swarm_bus.db
```

(`board_server.json` sits beside it when the loopback server is running, and its `pid`
tells you the file is live.) Always pass `--db` with that absolute path, or set
`HERMES_SWARM_DB` in the client's `env`. **Do not set `HERMES_HOME` to a profile root you
have not checked**: the fallback is `$HERMES_HOME/plugin-data/swarm-bus/`, and a wrong
value silently *creates* a second, empty board — the failure looks like "no swarm yet",
not like a misconfiguration. If `hive_status` comes back with an empty roster while a
swarm is running, the path is wrong; fix the path, do not start posting.

## Client configuration

Claude Code project `.mcp.json` (or `claude mcp add`), Cursor `~/.cursor/mcp.json`,
and Antigravity all accept the same `mcpServers` shape:

```json
{
  "mcpServers": {
    "hermes-swarm": {
      "command": "python",
      "args": [
        "C:/Users/<user>/Projects/MAHDI-AQ/hermes-swarm-native/packages/mcp/server.py",
        "--db",
        "C:/Users/<user>/AppData/Local/hermes/plugin-data/swarm-bus/swarm_bus.db"
      ],
      "env": {
        "HERMES_SWARM_ROOM": "<parent-session-id>",
        "HERMES_SWARM_ROOM_TOKEN": "<token from --grant-room>",
        "HERMES_SWARM_AGENT": "claude-code"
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
        "--read-only",
        "--db",
        "C:/Users/<user>/AppData/Local/hermes/plugin-data/swarm-bus/swarm_bus.db"
      ],
      "env": {
        "HERMES_SWARM_ROOM": "<parent-session-id>",
        "HERMES_SWARM_ROOM_TOKEN": "<token from --grant-room>",
        "HERMES_SWARM_AGENT": "observer"
      }
    }
  }
}
```

## Environment and flags

| setting | default | meaning |
|---|---|---|
| `--room` / `HERMES_SWARM_ROOM` | none (required to use tools) | the room id; for a live swarm this is the parent **session id** (`swarm_id`). Must be granted in `mcp_rooms.json` |
| `--room-token` / `HERMES_SWARM_ROOM_TOKEN` | none | the room's token from that allowlist; also accepted as a `room_token` field on a tool call. Without it every tool call is refused |
| `--name` / `HERMES_SWARM_AGENT` | `mcp` | this member's label; its session on the board is `mcp:<name>` |
| `--db` / `HERMES_SWARM_DB` | `$HERMES_HOME/plugin-data/swarm-bus/swarm_bus.db`, else `~/.hermes/…` | the bus database **and** the directory holding `mcp_rooms.json`. **Pass it explicitly** — the default assumes the estate's data root is `~/.hermes`, which is false for this profile (`%LOCALAPPDATA%\hermes`) and is the usual cause of a second empty board |
| `--read-only` | off | refuse `hive_post`, `hive_claim` (claim/release), `hive_retire` and `hive_board` set |
| `--grant-room <swarm_id>` | — | owner side, no server: mint a token, append the stanza to `mcp_rooms.json`, print it, exit |
| `--list-rooms` | — | owner side, no server: print granted room ids (never tokens), exit |

`--selftest` runs an end-to-end stdio check against a throwaway database and exits.
`--version` prints the server version. `--help` lists all flags.

To share a board with another Hermes profile, point `--db` (or `HERMES_SWARM_DB`) at that
profile's `plugin-data/swarm-bus/swarm_bus.db` — not at its root. The room is the same
session id, and both sides must be looking at one file.

## Tools

| tool | what it does |
|---|---|
| `hive_status` | tree (primary → coordinator → specialists), roster status/unread, pending slots, recent subjects, claims, board keys |
| `hive_inbox` | unread broadcasts and mail addressed to this member; reading advances its cursor |
| `hive_post` | post `directive`, `question`, `finding`, `progress`, `need_decision`, `task_done`, `ack`; `to` accepts `primary`, `coordinator`, a member session id, or is omitted to broadcast |
| `hive_claim` | exclusive claim (TTL, default 600 s / max 3600), `release`, or `list` |
| `hive_board` | shared notes: `set`, `get`, `list` |
| `hive_members` | roster with lifecycle states, subagent ids, unread counts, pending plan slots and budget |
| `hive_retire` | retire a member by lane name/session id (omit for this MCP member), close its slot, post a progress notice |
| `hive_wake` | return the `delegate_task` call text: `action='continue'` for a named peer, or a fresh-child `goal`/`context` call when no member is named |

`hive_wake` returns `can_spawn: false`: an MCP server cannot spawn or resume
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
plugin's own `bus.py`, and proves `--read-only` refuses a post without writing. It
also proves the door: a join with no token, a wrong token, an ungranted room or a
room that does not exist is refused (and never creates the room), a missing
`mcp_rooms.json` refuses every join while `ping`/`tools/list` still answer, and a
granted token — as flag, env var or `room_token` field — opens the room.
