# hermes-swarm MCP server

A standalone MCP server (JSON-RPC 2.0 over stdio, one JSON object per line) for the
hermes-swarm board. It imports `packages/plugin/bus.py` by path and opens the same
SQLite file the Hermes plugin uses, so Claude Code, Cursor, Antigravity, or another
Hermes profile can read and post to the same room while a swarm is running.

Pure stdlib. No `mcp` package, no dependencies, no daemon, no network.

## One-line command

```bash
python C:/Users/<user>/Projects/MAHDI-AQ/hermes-swarm-native/packages/mcp/server.py \
  --room <room-id> --session <session-id> --name claude-code \
  --db "C:/Users/<user>/AppData/Local/hermes/plugin-data/swarm-bus/swarm_bus.db"
```

The server speaks newline-delimited JSON-RPC on stdin/stdout and logs only to stderr.
It is bound to one room, one member and one session identity; every tool call addresses
that room.

## Trust boundary

This transport is stdio — a local pipe — and the process runs as the same OS user who
owns `swarm_bus.db`. That user can open the database and read every row directly, with
or without this server, so a token file on disk would protect nothing: it would only be
a manual setup step. Access control here is the OS user, full stop; the server still
binds a session and refuses rooms that session is not part of, because an honest
refusal is better than silently reading somebody else's wave. A token only starts to
mean something on a surface a **browser page** talks to, because a page is a different
principal from the process that started it — that is the one place authentication
belongs, and it is not this pipe.

## Joining a room: your session's own membership

A room is joined by naming it. A room id **is** a session id (`swarm_id` == the parent
session), and it is not a secret — it appears in status output, logs and board
listings. What decides access is whether the session this server acts for belongs to
that room:

* **the room's parent session** (the chat that opened the swarm), or
* **a member on the room's roster** (a live row — retired members are no longer part).

That is the same rule the plugin applies, so the MCP client can never see a room its
session could not see from the chat.

The identity comes from `--session <id>`, or from the environment the host already sets:
`HERMES_SESSION_ID`, then `HERMES_SESSION_KEY`. **There is no fallback.** A server with
no identity refuses room-bound tools; it never attaches itself to "the newest room".

**The server never opens a room.** If the id is not in `swarms` it refuses and says how
a room gets opened: run `hive_register` in the chat that should own the swarm (or
`/swarm` there), then start the client with `--room <that session id>`. An MCP client
that could conjure a room would be able to bind a session id it does not own.

Every refusal is a normal MCP result with `isError: true` and a sentence saying what to
do:

| what you asked for | answer |
|---|---|
| no `--room` at all | refused — pass the room id |
| room bound, no identity (no `--session`, no `HERMES_SESSION_ID`) | refused — the host must set the session id; no DB is touched, so a wrong `--db` is not created |
| a room that is not in `swarms` | refused — open it with `hive_register` in its own chat (or `/swarm`) |
| a real room this session is neither parent of nor a member of | refused — naming a room never falls back to another one |
| a room this session is the parent of, or a live member of | allowed |

`--list-rooms` prints what is on the board and exits — ids plus `open`/`closed`, one
tab-separated row per room. Nothing here is a secret:

```bash
python .../packages/mcp/server.py --list-rooms --db "…/swarm_bus.db"
# 4f0c…-parent-session<TAB>open
# 9a12…-older-session<TAB>closed
```

A missing `--db` path is reported, never created: opening a board that does not exist is
the usual way to end up with a second, empty one.

## Point it at the plugin's database, not at a guess

The plugin writes `plugin-data/swarm-bus/swarm_bus.db` under the **Hermes data root**,
which is not always `~/.hermes`. On this machine the root is
`C:/Users/<user>/AppData/Local/hermes`, so the live board is:

```
C:/Users/<user>/AppData/Local/hermes/plugin-data/swarm-bus/swarm_bus.db
```

(`archive/` and the WAL files sit beside it; the database is the board whether or not
anything is reading it.) Always pass `--db` with that absolute path, or set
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
        "HERMES_SWARM_ROOM": "<room-id, i.e. the parent session id>",
        "HERMES_SESSION_ID": "<the session this client acts for>",
        "HERMES_SWARM_AGENT": "claude-code"
      }
    }
  }
}
```

The session id must be one that is the parent of that room or on its roster. For a
client acting *as the chat that opened the swarm*, those two ids are the same value.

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
        "HERMES_SWARM_ROOM": "<room-id>",
        "HERMES_SESSION_ID": "<a session in that room>",
        "HERMES_SWARM_AGENT": "observer"
      }
    }
  }
}
```

## Environment and flags

| setting | default | meaning |
|---|---|---|
| `--room` / `HERMES_SWARM_ROOM` | none (required to use tools) | the room id; for a live swarm this is the parent **session id** (`swarm_id`). Must already exist in `swarms` |
| `--session` / `HERMES_SESSION_ID` (then `HERMES_SESSION_KEY`) | none | the session this server acts for; its own place in the room — parent or roster member — is the access check. Without it every room-bound tool call is refused |
| `--name` / `HERMES_SWARM_AGENT` | `mcp` | this member's label; its session on the board is `mcp:<name>` |
| `--db` / `HERMES_SWARM_DB` | `$HERMES_HOME/plugin-data/swarm-bus/swarm_bus.db`, else `~/.hermes/…` | the bus database. **Pass it explicitly** — the default assumes the estate's data root is `~/.hermes`, which is false for this profile (`%LOCALAPPDATA%\hermes`) and is the usual cause of a second empty board |
| `--read-only` | off | refuse `hive_post`, `hive_claim` (claim/release), `hive_retire` and `hive_board` set |
| `--list-rooms` | — | no server: print this board's room ids with `open`/`closed`, exit |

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
also proves the door: a room that does not exist is refused (and never created), a
real room refuses a session that is neither its parent nor a member, a server with no
identity refuses every room-bound tool without even opening the board, a session that
does belong answers (by flag or environment), and `--list-rooms` prints ids and status
with no secret in it. `--selftest` walks the same three join cases over real stdio in
one command.
