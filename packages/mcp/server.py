#!/usr/bin/env python3
"""hermes-swarm MCP server — stdio bridge to the same SQLite board as the plugin.

Pure stdlib, no dependencies. JSON-RPC 2.0, one object per line on stdin and
stdout. The server is bound to one room, one member and one session identity; it
imports ``bus.py`` from the sibling plugin package by path, so the MCP client and
a Hermes session read and write the exact same ``swarm_bus.db``.

Access is the session's own membership of the room, not a token: the transport
is a local stdio pipe running as the same OS user who can read the board
directly. ``--session`` (or ``HERMES_SESSION_ID``) is the identity the server
checks against the room's parent session and roster.

Run:
    python packages/mcp/server.py --room <session-id> --session <session-id> \
        --name claude-code
    python packages/mcp/server.py --selftest
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import traceback
from pathlib import Path
from typing import Any

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "hermes-swarm"
SERVER_VERSION = "1.0.0"

# ── plugin bus, loaded by path (never copied) ───────────────────────────────

PLUGIN_DIR = Path(__file__).resolve().parent.parent / "plugin"
BUS_FILE = PLUGIN_DIR / "bus.py"


def _load_bus():
    """Import ``packages/plugin/bus.py`` under a private module name."""
    if not BUS_FILE.is_file():
        raise RuntimeError(f"plugin bus not found: {BUS_FILE}")
    name = "hermes_swarm_plugin_bus"
    existing = sys.modules.get(name)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(name, BUS_FILE)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load plugin bus: {BUS_FILE}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


bus = _load_bus()


# ── configuration ───────────────────────────────────────────────────────────


def default_db_path() -> str:
    """The plugin's database: $HERMES_HOME/plugin-data/swarm-bus/swarm_bus.db.

    ``HERMES_SWARM_DB`` is an explicit override used by tests and by profiles
    that keep their data somewhere other than the default home.
    """
    explicit = os.environ.get("HERMES_SWARM_DB", "").strip()
    if explicit:
        return str(Path(explicit).expanduser())
    home = os.environ.get("HERMES_HOME", "").strip()
    base = Path(home).expanduser() if home else Path.home() / ".hermes"
    return str(base / "plugin-data" / "swarm-bus" / "swarm_bus.db")


def _short(value: str, n: int = 8) -> str:
    value = value or ""
    return value[-n:] if len(value) > n else value


class ToolError(Exception):
    """A tool-level failure: reported as an MCP result with isError true."""


# ── the session identity the server speaks for ──────────────────────────────
#
# A room id IS a session id, and it is not a secret: it appears in logs, in
# `/status`, in the plugin's own diagnostics. What decides whether this server
# may read a room is the *session's own* membership of it — the room's parent
# session, or a row on its roster. That is the same rule the plugin applies, and
# it needs no setup step: the host already knows which session it is.
#
# There is deliberately no per-room token or allowlist file. The MCP transport
# is stdio (a local pipe) running as the same OS user who can open
# ``swarm_bus.db`` and read every row of it directly. A file of secrets beside
# that database would protect nothing a local process could not already do —
# see README.md, "Trust boundary".

SESSION_ENV_NAMES = ("HERMES_SESSION_ID", "HERMES_SESSION_KEY")


def identity_from_env() -> str:
    """The session id the host already binds for this process, if any.

    ``HERMES_SESSION_ID`` is what the TUI/desktop sets around plugin work;
    ``HERMES_SESSION_KEY`` is the plugin's own fallback. Nothing is guessed from
    the board: with no identity, room-bound tools are refused rather than
    attached to "whatever room is newest".
    """
    for name in SESSION_ENV_NAMES:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


# ── board: one bound room, one bound member, one session identity ───────────

PRIMARY_ALIASES = frozenset({"primary", "parent", "chat"})
COORDINATOR_ALIASES = frozenset({"coordinator", "lead", "orchestrator"})
BROADCAST_ALIASES = frozenset({"all", "broadcast", "*"})


class Board:
    def __init__(
        self,
        room: str,
        member: str,
        db_path: str,
        read_only: bool = False,
        identity: str = "",
    ):
        self.room = (room or "").strip()
        self.member = (member or "").strip() or "mcp"
        self.db_path = str(Path(db_path).expanduser())
        self.read_only = bool(read_only)
        # The session this server acts for: the host's own chat session, not a
        # room id it guessed. Empty means "the host told us nothing".
        self.identity = (identity or "").strip()
        # A stable session id for this external member. The prefix keeps it
        # from ever colliding with a real Hermes session UUID.
        self.session = f"mcp:{self.member}"

    # ── the door: the session's own membership of the room ───────────────

    def _room_exists(self, conn) -> bool:
        row = conn.execute(
            "SELECT 1 FROM swarms WHERE swarm_id=?", (self.room,)
        ).fetchone()
        return row is not None

    def _identity_in_room(self, conn) -> bool:
        """True when this identity is the room's parent or a live member.

        ``bus.role_of`` is the plugin's own answer to the same question: the
        room's parent session is always ``primary``, a registered member has its
        stored kind, and a session that is neither (or has retired) has no role.
        """
        if not self.identity:
            return False
        try:
            return bool(bus.role_of(conn, self.room, self.identity))
        except Exception:
            return False

    def _missing_room_message(self) -> str:
        return (
            f"room {self.room!r} does not exist on this board ({self.db_path}). "
            "This MCP server never opens a room: the chat that owns the swarm "
            "opens it — run `hive_register` in that chat (or `/swarm`) — then "
            "start this server with --room <that session id>."
        )

    def authorize(self) -> None:
        """Refuse a join unless the bound session belongs to the bound room.

        No token is involved: a stdio server runs as the same OS user, on the
        same file, as the board's owner. What this check buys is honesty — a
        server started for a room its session is not part of refuses instead of
        reading somebody else's wave, and a server with no identity refuses
        instead of attaching itself to "the newest room".
        """
        if not self.room:
            raise ToolError(
                "no room bound: pass --room <room-id> (or set HERMES_SWARM_ROOM) "
                "with the id of a room this session is part of"
            )
        if not self.identity:
            raise ToolError(
                "no session identity: room-bound tools are refused. The host "
                "must set HERMES_SESSION_ID for this process (or pass --session "
                "<session-id>), so the server can check that session's place in "
                f"room {self.room!r}. It never guesses a room or a session."
            )
        if not Path(self.db_path).is_file():
            raise ToolError(
                f"no board at {self.db_path}: nothing has been registered there. "
                "Point --db (or HERMES_SWARM_DB) at the live swarm_bus.db — opening "
                "a path that does not exist silently makes a second, empty board."
            )
        conn = self._open()
        try:
            if not self._room_exists(conn):
                raise ToolError(self._missing_room_message())
            if not self._identity_in_room(conn):
                raise ToolError(
                    f"session {self.identity!r} is not part of room "
                    f"{self.room!r}: a room answers its parent session and the "
                    "members on its roster, nothing else. Start this server for "
                    "a session that owns or has joined the room (--session "
                    "<id>), or open the room first with `hive_register` in the "
                    "chat that should own it."
                )
        finally:
            conn.close()

    # ── connection helpers ──────────────────────────────────────────────

    def _open(self):
        if not self.room:
            raise ToolError("no room bound: pass --room or set HERMES_SWARM_ROOM")
        path = Path(self.db_path)
        if self.read_only and not path.exists():
            raise ToolError(f"bus database not found: {path}")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ToolError(f"cannot create bus directory {path.parent}: {exc}")
        try:
            return bus.connect(str(path))
        except Exception as exc:  # sqlite error, permissions, corrupt file
            raise ToolError(f"bus unavailable at {path}: {exc}")

    def _ensure_room(self, conn) -> None:
        """Refuse a room that is not on the board. This server never opens one.

        Opening a room is the owning chat's job (``hive_register`` there binds
        ``swarm_id`` to that session). An MCP client that could conjure a room
        would be able to bind a session id it does not own, so a missing room
        is a refusal with the instruction, not an implicit ``ensure_swarm``.
        """
        if self._room_exists(conn):
            return
        raise ToolError(self._missing_room_message())

    def _ensure_member(self, conn) -> None:
        row = conn.execute(
            "SELECT * FROM roster WHERE swarm_id=? AND child_session=?",
            (self.room, self.session),
        ).fetchone()
        if row is not None:
            state = self._state_of(dict(row))
            if state == "retired":
                raise ToolError(
                    f"MCP member {self.member!r} is retired on this board; "
                    "restart the server with a new --name to join again"
                )
            return
        bus.register_child(
            conn,
            self.room,
            self.session,
            "",  # an MCP client has no host subagent id to resume
            self.member,
            f"MCP client {self.member}",
            role_kind_value=bus.ROLE_SPECIALIST,
        )

    def _viewer(self, conn) -> dict:
        role = bus.role_of(conn, self.room, self.session) or "external"
        try:
            unread = bus.unread_count(conn, self.room, self.session)
        except Exception:
            unread = 0
        return {
            "session": self.session,
            "child": _short(self.session),
            "name": self.member,
            "role": role,
            "unread": int(unread),
            "read_only": self.read_only,
        }

    # ── address resolution, mirroring tools.py ───────────────────────────

    def _matches(self, conn, ref: str) -> list[dict]:
        """Roster rows a reference names: exact label first, then session/suffix."""
        rows = bus.roster(conn, self.room)
        low = ref.lower()
        by_name = [
            m for m in rows if (m.get("role") or "").strip().lower() == low
        ]
        if by_name:
            return by_name
        exact = [m for m in rows if m["child_session"] == ref]
        if exact:
            return exact
        return [m for m in rows if m["child_session"].endswith(ref)]

    @staticmethod
    def _is_live(member: dict) -> bool:
        """Idle and sleeping peers are addressable; retired ones are not."""
        state = member.get("state")
        if state is not None:
            return state != getattr(bus, "STATE_RETIRED", "retired")
        return member.get("status") == "active"

    @staticmethod
    def _state_of(member: dict) -> str:
        """Lifecycle state, with a fallback for databases from the older bus."""
        state = member.get("state")
        if state:
            return str(state)
        status = (member.get("status") or "").strip().lower()
        if status == "active":
            return "active"
        if status == "departed":
            return "retired"
        if status == "done":
            return "idle"
        return status or "active"

    def _resolve_addressee(self, conn, to: str) -> str | None:
        to = (to or "").strip()
        if not to:
            return None
        low = to.lower()
        if low in BROADCAST_ALIASES:
            return None
        if low in PRIMARY_ALIASES:
            return bus.parent_session_of(conn, self.room)
        if low in COORDINATOR_ALIASES:
            coord = bus.coordinator_session(conn, self.room)
            if not coord:
                raise ToolError(
                    "no coordinator registered — address the primary as 'primary', "
                    "or omit 'to' to broadcast"
                )
            return coord
        hits = self._matches(conn, to)
        live = [m for m in hits if self._is_live(m)]
        if not live:
            if hits:
                raise ToolError(
                    f"{to!r} is retired — its slot was released; address a live "
                    "peer or the primary"
                )
            names = ", ".join(
                f"{m.get('role') or _short(m['child_session'])}"
                for m in bus.roster(conn, self.room)
                if self._is_live(m)
            ) or "none"
            raise ToolError(
                f"no live member matching {to!r} (live: {names}; address the "
                "primary as 'primary' or the coordinator as 'coordinator'; "
                "omit to for broadcast)"
            )
        if len(live) > 1:
            raise ToolError(
                f"{to!r} matches several members "
                f"({', '.join(_short(m['child_session']) for m in live)}) — "
                "use a session id, or rename the lane"
            )
        return live[0]["child_session"]

    def _to_label(self, conn, to: str | None) -> str:
        if not to:
            return "broadcast"
        if to == bus.parent_session_of(conn, self.room):
            return "primary"
        if to == bus.coordinator_session(conn, self.room):
            return "coordinator"
        return _short(to)

    # ── tools ────────────────────────────────────────────────────────────

    def hive_status(self, args: dict) -> dict:
        conn = self._open()
        try:
            self._ensure_room(conn)
            result = bus.status(conn, self.room, sweep_claims=not self.read_only)
            for m in result.get("roster") or []:
                m["child"] = _short(m["child_session"])
            for slot in result.get("slots") or []:
                sid = slot.get("child_session")
                slot["child"] = _short(sid) if sid else None
            tree = result.get("tree") or {}
            for node in [tree.get("coordinator")] + [
                n
                for key in ("peers", "specialists", "leaves")
                for n in (tree.get(key) or [])
            ]:
                if node:
                    node["child"] = _short(node.get("session") or "")
            if tree.get("primary"):
                tree["primary"]["child"] = _short(tree["primary"].get("session") or "")
            result["viewer"] = self._viewer(conn)
            result["parent"] = _short(result.get("parent_session") or self.room)
            result["read_only"] = self.read_only
            return result
        finally:
            conn.close()

    def hive_inbox(self, args: dict) -> dict:
        conn = self._open()
        try:
            self._ensure_room(conn)
            limit = args.get("limit", 20)
            try:
                limit = int(limit)
            except (TypeError, ValueError):
                limit = 20
            result = bus.inbox(conn, self.room, self.session, limit)
            result["swarm_id"] = self.room
            result["viewer"] = self._viewer(conn)
            return result
        finally:
            conn.close()

    def hive_post(self, args: dict) -> dict:
        conn = self._open()
        try:
            self._ensure_room(conn)
            self._ensure_member(conn)
            kind = (args.get("kind") or "").strip()
            subject = args.get("subject") or ""
            body = args.get("body") or ""
            to = self._resolve_addressee(conn, args.get("to") or "")
            msg_id = bus.post(
                conn,
                self.room,
                self.member,
                bus.ROLE_SPECIALIST,
                kind,
                subject,
                body,
                to,
                sender_session=self.session,
            )
            return {
                "ok": True,
                "message_id": msg_id,
                "swarm_id": self.room,
                "to": to,
                "to_label": self._to_label(conn, to),
                "sender": self.member,
                "sender_session": self.session,
            }
        finally:
            conn.close()

    def hive_claim(self, args: dict) -> dict:
        conn = self._open()
        try:
            self._ensure_room(conn)
            action = (args.get("action") or "").strip().lower()
            if action == "list":
                return {
                    "ok": True,
                    "swarm_id": self.room,
                    "claims": bus.open_claims(
                        conn, self.room, sweep=not self.read_only
                    ),
                }
            item = args.get("item") or ""
            if action == "claim":
                self._ensure_member(conn)
                ttl = args.get("ttl", bus.DEFAULT_CLAIM_TTL)
                try:
                    ttl = int(ttl)
                except (TypeError, ValueError):
                    ttl = bus.DEFAULT_CLAIM_TTL
                result = bus.claim(conn, self.room, item, self.member, ttl)
                result["swarm_id"] = self.room
                result["holder"] = self.member
                return result
            if action == "release":
                self._ensure_member(conn)
                result = bus.release(conn, self.room, item, self.member)
                result["swarm_id"] = self.room
                return result
            raise ToolError("action must be one of: claim, release, list")
        finally:
            conn.close()

    def hive_board(self, args: dict) -> dict:
        conn = self._open()
        try:
            self._ensure_room(conn)
            action = (args.get("action") or "").strip().lower()
            if action == "set":
                key = args.get("key") or ""
                value = args.get("value")
                if value is None:
                    raise ToolError("value is required for set")
                self._ensure_member(conn)
                bus.note_set(conn, self.room, key, str(value), self.member)
                return {
                    "ok": True,
                    "swarm_id": self.room,
                    "key": key.strip(),
                    "updated_by": self.member,
                }
            if action == "get":
                note = bus.note_get(conn, self.room, args.get("key") or "")
                if note is None:
                    raise ToolError(
                        f"no note {(args.get('key') or '').strip()!r} in this swarm"
                    )
                return {"ok": True, "swarm_id": self.room, **note}
            if action == "list":
                return {
                    "ok": True,
                    "swarm_id": self.room,
                    "notes": bus.note_list(conn, self.room),
                }
            raise ToolError("action must be one of: set, get, list")
        finally:
            conn.close()

    def hive_members(self, args: dict) -> dict:
        conn = self._open()
        try:
            self._ensure_room(conn)
            st = bus.status(conn, self.room, sweep_claims=not self.read_only)
            members = []
            for m in st["roster"]:
                sid = m["child_session"]
                members.append(
                    {
                        "session": sid,
                        "child": _short(sid),
                        "role": m.get("role") or "specialist",
                        "role_kind": m.get("role_kind")
                        or bus.kind_of_member(
                            m.get("role") or "", m.get("role_kind")
                        ),
                        "status": bus.member_status(m.get("status") or ""),
                        "status_raw": m.get("status") or "",
                        "state": self._state_of(m),
                        "depth": m.get("depth"),
                        "subagent_id": m.get("subagent_id"),
                        "goal": m.get("goal") or "",
                        "unread": m.get("unread", 0),
                        "last_seen_s": m.get("last_seen_s"),
                        "started_ts": m.get("started_ts"),
                        "stopped_ts": m.get("stopped_ts"),
                        "summary": m.get("summary"),
                    }
                )
            pending = [
                {
                    "slot_id": s["slot_id"],
                    "role": s["role"],
                    "goal": s["goal"],
                    "status": s["status"],
                    "age_s": s.get("age_s"),
                }
                for s in st["slots"]
                if s["status"] == "pending"
            ]
            counts = {
                "members": len(members),
                "active": len([m for m in members if m["state"] == "active"]),
                "idle": len([m for m in members if m["state"] == "idle"]),
                "sleeping": len([m for m in members if m["state"] == "sleeping"]),
                "retired": len([m for m in members if m["state"] == "retired"]),
                "done": len([m for m in members if m["status"] == "done"]),
                "departed": len([m for m in members if m["status"] == "departed"]),
                "pending": len(pending),
                "unread": sum(int(m.get("unread") or 0) for m in members),
            }
            budget = st.get("budget")
            if budget is None and hasattr(bus, "budget"):
                budget = bus.budget(conn, self.room)
            return {
                "ok": True,
                "swarm_id": self.room,
                "viewer": self._viewer(conn),
                "members": members,
                "pending": pending,
                "counts": counts,
                "budget": budget or {},
                "slots": st["slots"],
                "head_seq": st.get("head_seq", 0),
                "read_only": self.read_only,
            }
        finally:
            conn.close()

    def _target_member(self, conn, ref: str) -> dict | None:
        """Resolve a member for retire/wake, refusing the primary by name.

        An empty reference means this MCP member itself. Returns None only for
        that empty case when the member has not joined the roster yet.
        """
        ref = (ref or "").strip()
        if not ref:
            for m in bus.roster(conn, self.room):
                if m["child_session"] == self.session:
                    return m
            return None
        if ref.lower() in PRIMARY_ALIASES or ref == bus.parent_session_of(
            conn, self.room
        ):
            raise ToolError(
                "the primary is the room's parent session — it cannot be woken "
                "or retired"
            )
        hits = self._matches(conn, ref)
        if not hits:
            names = ", ".join(
                f"{m.get('role') or _short(m['child_session'])}"
                for m in bus.roster(conn, self.room)
            ) or "none"
            raise ToolError(f"no member matching {ref!r} in this swarm (members: {names})")
        if len(hits) > 1:
            raise ToolError(
                f"{ref!r} matches several members "
                f"({', '.join(_short(m['child_session']) for m in hits)}) — "
                "use a session id"
            )
        return hits[0]

    @staticmethod
    def _label(member: dict) -> str:
        return (member.get("role") or "").strip() or _short(
            member.get("child_session") or ""
        )

    def _budget(self, conn) -> dict:
        if hasattr(bus, "budget"):
            try:
                return bus.budget(conn, self.room)
            except Exception:
                return {}
        return {}

    def hive_retire(self, args: dict) -> dict:
        conn = self._open()
        try:
            self._ensure_room(conn)
            member = self._target_member(
                conn, args.get("member") or args.get("name") or ""
            )
            reason = str(args.get("reason") or args.get("summary") or "")
            if member is None:
                return {
                    "ok": True,
                    "swarm_id": self.room,
                    "member": self.session,
                    "label": self.member,
                    "state": "not_registered",
                    "already": True,
                    "was_member": False,
                    "slots_closed": 0,
                    "budget": self._budget(conn),
                    "note": "This MCP member is not on the roster yet — nothing to retire.",
                }
            session = member["child_session"]
            label = self._label(member)
            state = self._state_of(member)
            if state == "retired":
                return {
                    "ok": True,
                    "swarm_id": self.room,
                    "member": session,
                    "label": label,
                    "state": "retired",
                    "already": True,
                    "was_member": True,
                    "slots_closed": 0,
                    "budget": self._budget(conn),
                }
            # The bus gained an explicit lifecycle retire; use it when present
            # so the board shows `state=retired`, and fall back to depart_child.
            if hasattr(bus, "retire_member"):
                bus.retire_member(conn, self.room, session, reason)
                final_status, final_state = "departed", "retired"
            else:
                bus.depart_child(conn, self.room, session, "departed", reason)
                final_status, final_state = "departed", "departed"
            closed = bus.finish_slot(conn, self.room, session, "departed")
            try:
                bus.post(
                    conn,
                    self.room,
                    self.member,
                    bus.ROLE_SPECIALIST,
                    "progress",
                    f"{label} retired",
                    f"{label} was retired from the room; its slot is free.",
                    None,
                    sender_session=self.session,
                )
            except Exception:
                pass
            return {
                "ok": True,
                "swarm_id": self.room,
                "member": session,
                "label": label,
                "status": final_status,
                "state": final_state,
                "already": False,
                "was_member": True,
                "slots_closed": closed,
                "budget": self._budget(conn),
                "note": "Slot released. This member is retired on the board; a new --name joins afresh.",
            }
        finally:
            conn.close()

    def hive_wake(self, args: dict) -> dict:
        """Return the delegate_task call text; this server cannot make the call.

        With ``member``: mirror the plugin's resume semantics —
        ``delegate_task(action='continue', subagent_id=..., message=...)``.
        Without it: return a fresh-child call text (goal/context) for a Hermes
        primary to run, which is what an MCP-only client can hand off.
        """
        conn = self._open()
        try:
            self._ensure_room(conn)
            ref = (args.get("member") or args.get("name") or "").strip()
            message = (args.get("message") or "").strip()
            role = (args.get("role") or "specialist").strip() or "specialist"
            goal = (args.get("goal") or "").strip() or (
                f"Join swarm room {self.room} as {role} and act on the board."
            )
            brief = (args.get("brief") or "").strip()

            member = None
            subagent_id = ""
            mode = "spawn_text"
            call: dict
            call_text: str
            target_session = self.session
            if ref:
                member = self._target_member(conn, ref)
                if member is None:
                    raise ToolError(f"no member matching {ref!r} in this swarm")
                target_session = member["child_session"]
                label = self._label(member)
                state = self._state_of(member)
                if state == "retired":
                    raise ToolError(
                        f"{label!r} is retired — its session is gone; ask the "
                        "primary to spawn a replacement instead of waking it"
                    )
                subagent_id = (member.get("child_subagent") or "").strip()
                if not subagent_id:
                    raise ToolError(
                        f"{label!r} has no subagent id on record (the host's "
                        "subagent_start hook supplied none for it), so it cannot "
                        "be resumed — spawn a fresh child"
                    )
                mode = "resume"
                message = message or (
                    f"Swarm room {self.room}: you were woken. Call hive_inbox, "
                    "then continue your lane and post task_done when it lands."
                )
                call = {
                    "name": "delegate_task",
                    "arguments": {
                        "action": "continue",
                        "subagent_id": subagent_id,
                        "message": message[:1000],
                    },
                }
                call_text = (
                    "delegate_task(action='continue', subagent_id="
                    f"{subagent_id!r}, message={message[:1000]!r})"
                )
            else:
                context = (
                    f"You are a `{role}` on swarm `{self.room}` — the room is the "
                    "primary's session.\n"
                    f"Goal: {goal}\n\n"
                    "Bus norms for this run:\n"
                    "1. `hive_status` once at the start: tree, open claims, board keys.\n"
                    "2. Before a shared write: `hive_claim` action=claim item=<path-or-unit>; "
                    "release it when done.\n"
                    "3. `hive_post` kind=finding for anything a sibling needs.\n"
                    "4. Before you finish: `hive_post` kind=task_done.\n"
                    "5. Need a decision: `hive_post` kind=need_decision.\n"
                    f"{('Brief: ' + brief) if brief else ''}"
                ).strip()
                call = {
                    "name": "delegate_task",
                    "arguments": {"goal": goal, "context": context},
                }
                call_text = (
                    "delegate_task(\n"
                    f"  goal={json.dumps(goal)},\n"
                    f"  context={json.dumps(context)}\n"
                    ")"
                )

            preview = bus.unread_preview(conn, self.room, target_session)
            parts = [f"{int(preview.get('unread') or 0)} unread"]
            decisions = int(preview.get("needs_decision") or 0)
            if decisions:
                parts.append(f"{decisions} needs decision")
            focus = preview.get("oldest_decision") or preview.get("oldest_unread")
            if focus:
                quote = " ".join(
                    str(focus.get("subject") or focus.get("body") or "").split()
                )[:120]
                parts.append(
                    f"#{focus.get('id')} {focus.get('kind')} from "
                    f"{focus.get('sender')}: \"{quote}\""
                )
            return {
                "ok": True,
                "swarm_id": self.room,
                "mode": mode,
                "member": target_session,
                "label": self._label(member) if member else self.member,
                "state": self._state_of(member) if member else "external",
                "subagent_id": subagent_id or None,
                "viewer": self._viewer(conn),
                "wake": "[swarm] " + " · ".join(parts),
                "unread": int(preview.get("unread") or 0),
                "needs_decision": decisions,
                "sample": preview.get("sample") or [],
                "can_spawn": False,
                "call": call,
                "delegate_task_call": call_text,
                "instruction": call_text,
                "note": (
                    "An MCP client cannot spawn or resume subagents. Make the "
                    "delegate_task call above yourself, once, in a Hermes session; "
                    "the child joins this same room."
                ),
                "budget": self._budget(conn),
            }
        finally:
            conn.close()


# ── tool catalogue ──────────────────────────────────────────────────────────


def _obj(props: dict | None = None, required: list[str] | None = None) -> dict:
    return {
        "type": "object",
        "properties": props or {},
        "required": required or [],
    }


TOOL_SPECS: list[dict] = [
    {
        "name": "hive_status",
        "description": (
            "Digest of the bound swarm room: the primary → coordinator → "
            "specialists tree, each member's role/status/unread count, pending "
            "spawn slots, recent message subjects, open claims and board keys."
        ),
        "inputSchema": _obj(),
        "handler": "hive_status",
    },
    {
        "name": "hive_inbox",
        "description": (
            "Read new messages on the bound room: broadcasts plus anything "
            "addressed to this MCP member. Reading advances this member's cursor."
        ),
        "inputSchema": _obj(
            {
                "limit": {
                    "type": "integer",
                    "description": "Max messages to return (1-50, default 20).",
                }
            }
        ),
        "handler": "hive_inbox",
    },
    {
        "name": "hive_post",
        "description": (
            "Post a message on the swarm board. Kinds: directive, question, "
            "finding, progress, need_decision, task_done, ack. Address 'primary' "
            "or 'coordinator', a member session id, or omit 'to' for broadcast."
        ),
        "inputSchema": _obj(
            {
                "kind": {
                    "type": "string",
                    "enum": list(bus.KINDS),
                    "description": "Message kind.",
                },
                "subject": {
                    "type": "string",
                    "description": "Short subject line (140 chars max).",
                },
                "body": {
                    "type": "string",
                    "description": "Message body (2000 chars max).",
                },
                "to": {
                    "type": "string",
                    "description": (
                        "Optional addressee: primary, coordinator, or a member "
                        "session id (last 8 chars accepted). Omit to broadcast."
                    ),
                },
            },
            ["kind", "body"],
        ),
        "handler": "hive_post",
    },
    {
        "name": "hive_claim",
        "description": (
            "Exclusive work claim on the room (a file set, task id or topic). "
            "Actions: claim (default TTL 600 s, max 3600), release, list."
        ),
        "inputSchema": _obj(
            {
                "action": {
                    "type": "string",
                    "enum": ["claim", "release", "list"],
                    "description": "One of: claim, release, list.",
                },
                "item": {
                    "type": "string",
                    "description": "Item to claim or release.",
                },
                "ttl": {
                    "type": "integer",
                    "description": "Claim lifetime in seconds (default 600, max 3600).",
                },
            },
            ["action"],
        ),
        "handler": "hive_claim",
    },
    {
        "name": "hive_board",
        "description": (
            "Shared blackboard notes for the room: set a key so siblings and the "
            "primary can read it, get one, or list all keys. Values up to 4000 chars."
        ),
        "inputSchema": _obj(
            {
                "action": {
                    "type": "string",
                    "enum": ["set", "get", "list"],
                    "description": "One of: set, get, list.",
                },
                "key": {"type": "string", "description": "Note key."},
                "value": {
                    "type": "string",
                    "description": "Note value (required for set, 4000 chars max).",
                },
            },
            ["action"],
        ),
        "handler": "hive_board",
    },
    {
        "name": "hive_members",
        "description": (
            "Roster and plan for the bound room: active/done/departed members "
            "with unread counts and last-seen age, plus pending slots that have "
            "no child yet."
        ),
        "inputSchema": _obj(),
        "handler": "hive_members",
    },
    {
        "name": "hive_retire",
        "description": (
            "Release a member's slot for good: it becomes 'retired', its spawn "
            "slot closes and it can no longer be woken or addressed. Target a "
            "member by lane name or session id; omit 'member' to retire this MCP "
            "member. The primary cannot be retired. Refused by --read-only."
        ),
        "inputSchema": _obj(
            {
                "member": {
                    "type": "string",
                    "description": (
                        "Member lane name or session id (last 8 chars accepted). "
                        "Omit to retire this MCP member."
                    ),
                },
                "reason": {
                    "type": "string",
                    "description": "Optional one-line reason for the record.",
                },
            }
        ),
        "handler": "hive_retire",
    },
    {
        "name": "hive_wake",
        "description": (
            "Wake a finished peer instead of spawning a replacement: returns the "
            "exact delegate_task(action='continue', subagent_id=..., message=...) "
            "call text. Without 'member', returns a fresh-child delegate_task call "
            "text instead. It never spawns or resumes anything itself — an MCP "
            "client cannot; the result says so."
        ),
        "inputSchema": _obj(
            {
                "member": {
                    "type": "string",
                    "description": (
                        "Member lane name or session id to resume. Omit for a "
                        "fresh-child call text."
                    ),
                },
                "message": {
                    "type": "string",
                    "description": "What to tell the woken member (1000 chars max).",
                },
                "role": {
                    "type": "string",
                    "description": "Role for a fresh-child call text (default specialist).",
                },
                "goal": {
                    "type": "string",
                    "description": "Goal for a fresh-child call text.",
                },
                "brief": {
                    "type": "string",
                    "description": "Optional brief appended to the fresh-child context.",
                },
            }
        ),
        "handler": "hive_wake",
    },
]

TOOLS_BY_NAME = {spec["name"]: spec for spec in TOOL_SPECS}

# Tools (or actions inside a tool) that a read-only server refuses.
READ_ONLY_TOOLS = frozenset({"hive_post", "hive_retire"})


def _read_only_refusal(name: str, args: dict) -> str | None:
    if name in READ_ONLY_TOOLS:
        return (
            f"read-only MCP server: {name} is refused "
            "(restart without --read-only to write)"
        )
    if name == "hive_claim":
        action = str(args.get("action") or "").strip().lower()
        if action in {"claim", "release"}:
            return (
                f"read-only MCP server: hive_claim action={action} is refused "
                "(restart without --read-only to write)"
            )
    if name == "hive_board":
        action = str(args.get("action") or "").strip().lower()
        if action == "set":
            return (
                "read-only MCP server: hive_board action=set is refused "
                "(restart without --read-only to write)"
            )
    return None


# ── JSON-RPC ────────────────────────────────────────────────────────────────


class RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _error(mid: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def _result(mid: Any, result: Any) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _content(payload: dict) -> list[dict]:
    return [
        {
            "type": "text",
            "text": json.dumps(payload, ensure_ascii=True, sort_keys=True),
        }
    ]


class Server:
    def __init__(self, board: Board):
        self.board = board

    def initialize_result(self, params: dict) -> dict:
        board = self.board
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": (
                f"Bound to swarm room {board.room or '(none)'} as "
                f"{board.member!r}, acting for session {board.identity or '(none)'}. "
                f"Shared SQLite board at {board.db_path}."
                + (
                    ""
                    if board.identity
                    else " NO SESSION IDENTITY: room-bound tools are refused until"
                    " the host sets HERMES_SESSION_ID (or passes --session)."
                )
                + (" READ-ONLY: writes are refused." if board.read_only else "")
            ),
        }

    def tools_list(self) -> dict:
        return {
            "tools": [
                {
                    "name": spec["name"],
                    "description": spec["description"],
                    "inputSchema": spec["inputSchema"],
                }
                for spec in TOOL_SPECS
            ]
        }

    def call_tool(self, params: dict) -> dict:
        if not isinstance(params, dict):
            raise RpcError(-32602, "tools/call params must be an object")
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise RpcError(-32602, "tools/call requires a tool name")
        spec = TOOLS_BY_NAME.get(name)
        if spec is None:
            raise RpcError(-32602, f"unknown tool: {name}")
        args = params.get("arguments", {})
        if args is None:
            args = {}
        if not isinstance(args, dict):
            raise RpcError(-32602, "tool arguments must be an object")

        refusal = _read_only_refusal(name, args) if self.board.read_only else None
        if refusal:
            return {
                "content": _content({"ok": False, "error": refusal}),
                "isError": True,
            }
        # The door comes before any handler: a refused call writes nothing, so a
        # probe cannot join a room by aiming at it.
        try:
            self.board.authorize()
        except ToolError as exc:
            return {
                "content": _content({"ok": False, "error": str(exc)}),
                "isError": True,
            }
        try:
            payload = getattr(self.board, spec["handler"])(args)
            return {"content": _content(payload), "isError": False}
        except ToolError as exc:
            return {
                "content": _content({"ok": False, "error": str(exc)}),
                "isError": True,
            }
        except ValueError as exc:  # bus validation, bad kind/body/ttl, ...
            return {
                "content": _content({"ok": False, "error": str(exc)}),
                "isError": True,
            }
        except Exception as exc:  # never kill the loop
            print(
                f"[hermes-swarm] tool {name} crashed: {exc}",
                file=sys.stderr,
                flush=True,
            )
            traceback.print_exc(file=sys.stderr)
            return {
                "content": _content({"ok": False, "error": f"internal error in {name}"}),
                "isError": True,
            }

    def handle(self, message: Any) -> dict | None:
        """One JSON-RPC message in, at most one response out."""
        if not isinstance(message, dict):
            return _error(None, -32600, "Invalid Request")
        has_id = "id" in message
        mid = message.get("id")
        method = message.get("method")
        if not isinstance(method, str) or not method:
            if not has_id:
                return None
            return _error(mid, -32600, "Invalid Request: missing method")
        params = message.get("params")
        if params is None:
            params = {}

        # Notifications never get a response, including unknown ones.
        if not has_id:
            return None

        try:
            if method == "initialize":
                return _result(mid, self.initialize_result(params if isinstance(params, dict) else {}))
            if method == "ping":
                return _result(mid, {})
            if method == "tools/list":
                return _result(mid, self.tools_list())
            if method == "tools/call":
                return _result(mid, self.call_tool(params))
            if method == "notifications/initialized":
                return None
            return _error(mid, -32601, f"Method not found: {method}")
        except RpcError as exc:
            return _error(mid, exc.code, exc.message)
        except Exception as exc:
            print(f"[hermes-swarm] rpc error: {exc}", file=sys.stderr, flush=True)
            traceback.print_exc(file=sys.stderr)
            return _error(mid, -32603, "Internal error")


def _write(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=True, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def serve(board: Board) -> int:
    server = Server(board)
    print(
        f"[hermes-swarm] room={board.room or '(unset)'} member={board.member} "
        f"session={board.identity or '(none)'} db={board.db_path} "
        f"read_only={board.read_only}",
        file=sys.stderr,
        flush=True,
    )
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            _write(_error(None, -32700, f"Parse error: {exc.msg}"))
            continue
        response = server.handle(message)
        if response is not None:
            _write(response)
    return 0


# ── selftest: two identities, one temp database, real stdio ─────────────────


class _PipeClient:
    """Minimal JSON-RPC client for a child server process."""

    def __init__(self, argv: list[str]):
        env = os.environ.copy()
        for key in (
            "HERMES_SWARM_ROOM",
            "HERMES_SWARM_AGENT",
            "HERMES_SWARM_DB",
            "HERMES_SESSION_ID",
            "HERMES_SESSION_KEY",
        ):
            env.pop(key, None)
        self.proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve())] + argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=env,
        )
        self.lines: queue.Queue = queue.Queue()
        self.stderr: list[str] = []
        threading.Thread(target=self._pump_stdout, daemon=True).start()
        threading.Thread(target=self._pump_stderr, daemon=True).start()
        self._next_id = 1

    def _pump_stdout(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def _pump_stderr(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self.stderr.append(line)

    def _read(self, timeout: float = 15.0) -> dict:
        try:
            line = self.lines.get(timeout=timeout)
        except queue.Empty:
            raise RuntimeError(
                "server did not answer in time; stderr=" + "".join(self.stderr[-8:])
            )
        if line is None:
            raise RuntimeError(
                "server exited; stderr=" + "".join(self.stderr[-8:])
            )
        return json.loads(line)

    def request(self, method: str, params: dict | None = None) -> dict:
        mid = self._next_id
        self._next_id += 1
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": mid, "method": method}
        if params is not None:
            msg["params"] = params
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        while True:
            reply = self._read()
            if reply.get("id") == mid:
                if "error" in reply:
                    raise RuntimeError(f"{method}: {reply['error']}")
                return reply.get("result", {})
            # Notification or stale response: keep reading.

    def notify(self, method: str, params: dict | None = None) -> None:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def tool(self, name: str, args: dict | None = None) -> dict:
        result = self.request(
            "tools/call", {"name": name, "arguments": args or {}}
        )
        text = (result.get("content") or [{}])[0].get("text", "{}")
        payload = json.loads(text)
        return {"payload": payload, "isError": bool(result.get("isError"))}

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()
            try:
                self.proc.wait(timeout=3)
            except Exception:
                pass


def _ok(line: str) -> None:
    print(f"OK {line}", flush=True)


def run_selftest() -> int:
    """End-to-end over real stdio against a throwaway database."""
    with tempfile.TemporaryDirectory(prefix="swarm-mcp-selftest-") as td:
        db = str(Path(td) / "swarm_bus.db")
        room = "selftest-room"
        peer = "selftest-peer-session"
        # Two things this server deliberately cannot do for itself: the owning
        # chat opens the room, and a session joins its roster. Access is then the
        # session's own place in that room — no token, no allowlist, no setup
        # step beyond naming the session.
        conn = bus.connect(db)
        try:
            bus.ensure_swarm(conn, room, "selftest")
            bus.register_child(
                conn,
                room,
                peer,
                "",
                "selftest-peer",
                "selftest peer",
                role_kind_value=bus.ROLE_SPECIALIST,
            )
        finally:
            conn.close()
        alpha = _PipeClient(
            ["--db", db, "--room", room, "--session", room, "--name", "alpha"]
        )
        beta = None
        ghost = None
        stranger = None
        anonymous = None
        try:
            init = alpha.request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "selftest", "version": "0"},
                },
            )
            assert init.get("protocolVersion") == PROTOCOL_VERSION, init
            assert init.get("serverInfo", {}).get("name") == SERVER_NAME, init
            assert "tools" in init.get("capabilities", {}), init
            alpha.notify("notifications/initialized")
            _ok(f"initialize protocolVersion={PROTOCOL_VERSION} server={SERVER_NAME}")

            # 1. A room that does not exist is refused — and not created.
            ghost = _PipeClient(
                ["--db", db, "--room", "selftest-no-such-room", "--session", room]
            )
            ghost.request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "selftest-ghost", "version": "0"},
                },
            )
            ghost.notify("notifications/initialized")
            missing = ghost.tool("hive_status", {})
            assert missing["isError"] is True, missing
            text = missing["payload"].get("error", "")
            assert "does not exist" in text, missing
            assert "hive_register" in text, missing
            _ok("refused: room that does not exist")

            # 2. A room this identity is not part of is refused.
            stranger = _PipeClient(
                [
                    "--db",
                    db,
                    "--room",
                    room,
                    "--session",
                    "selftest-unrelated-session",
                ]
            )
            stranger.request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "selftest-stranger", "version": "0"},
                },
            )
            stranger.notify("notifications/initialized")
            outside = stranger.tool("hive_status", {})
            assert outside["isError"] is True, outside
            assert "not part of" in outside["payload"].get("error", ""), outside
            _ok("refused: session is not part of the room")

            # 3. No identity at all is refused, not bound to "the newest room".
            anonymous = _PipeClient(["--db", db, "--room", room, "--name", "nobody"])
            anonymous.request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "selftest-anonymous", "version": "0"},
                },
            )
            anonymous.notify("notifications/initialized")
            nameless = anonymous.tool("hive_status", {})
            assert nameless["isError"] is True, nameless
            assert "HERMES_SESSION_ID" in nameless["payload"].get("error", ""), nameless
            _ok("refused: no session identity")

            tools = alpha.request("tools/list").get("tools") or []
            names = {t.get("name") for t in tools}
            expected = {
                "hive_status",
                "hive_inbox",
                "hive_post",
                "hive_claim",
                "hive_board",
                "hive_members",
                "hive_retire",
                "hive_wake",
            }
            assert names == expected, f"tool list mismatch: {sorted(names)}"
            for tool in tools:
                assert tool.get("inputSchema", {}).get("type") == "object", tool
            _ok(f"tools/list {len(tools)} tools")

            post = alpha.tool(
                "hive_post",
                {
                    "kind": "finding",
                    "subject": "selftest round trip",
                    "body": "hello from the MCP server",
                },
            )
            assert not post["isError"], post
            assert post["payload"].get("ok") is True, post
            message_id = post["payload"].get("message_id")
            _ok(f"post message_id={message_id}")

            beta = _PipeClient(
                ["--db", db, "--room", room, "--session", peer, "--name", "beta"]
            )
            beta.request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "selftest-beta", "version": "0"},
                },
            )
            beta.notify("notifications/initialized")
            inbox = beta.tool("hive_inbox", {"limit": 10})
            assert not inbox["isError"], inbox
            bodies = [m.get("body") for m in inbox["payload"].get("messages", [])]
            assert "hello from the MCP server" in bodies, inbox
            _ok(f"inbox beta saw {inbox['payload'].get('count')} message(s)")

            status = alpha.tool("hive_status", {})
            assert not status["isError"], status
            assert status["payload"].get("swarm_id") == room, status
            _ok(
                "status room={} members={} messages={}".format(
                    status["payload"].get("swarm_id"),
                    status["payload"].get("members_total"),
                    status["payload"].get("message_count"),
                )
            )

            claim = alpha.tool(
                "hive_claim",
                {"action": "claim", "item": "selftest/item", "ttl": 60},
            )
            assert not claim["isError"], claim
            assert claim["payload"].get("ok") is True, claim
            _ok(f"claim selftest/item holder={claim['payload'].get('holder')}")

            retire = alpha.tool(
                "hive_retire",
                {"status": "done", "summary": "selftest complete"},
            )
            assert not retire["isError"], retire
            assert retire["payload"].get("ok") is True, retire
            _ok(f"retire alpha status={retire['payload'].get('status')}")

            board = alpha.tool("hive_board", {"action": "list"})
            assert not board["isError"], board
            members = alpha.tool("hive_members", {})
            assert not members["isError"], members
            wake = alpha.tool("hive_wake", {"goal": "verify the board"})
            assert wake["payload"].get("can_spawn") is False, wake
            assert "delegate_task(" in wake["payload"].get("delegate_task_call", ""), wake
            _ok("board/members/wake")
        finally:
            for client in (ghost, stranger, anonymous, beta):
                if client is not None:
                    client.close()
            alpha.close()
        print("SELFTEST PASSED", flush=True)
    return 0


# ── owner-side room listing (no secrets to list) ────────────────────────────


def list_rooms(db_path: str | None = None) -> int:
    """Print this board's room ids with their open/closed status, one per line.

    Nothing here is a secret: a room id is a session id, and there is no token
    in this design. The status is the useful part — a closed room still reads,
    it is just over.

    A missing board is reported, never created: opening a ``--db`` path that
    does not exist is the classic way to end up with a second, empty board that
    looks like "no swarm yet".
    """
    path = Path(str(db_path or default_db_path())).expanduser()
    if not path.is_file():
        print(f"no board at {path}", file=sys.stderr, flush=True)
        return 0
    try:
        conn = bus.connect(str(path))
    except Exception as exc:  # sqlite error, permissions, corrupt file
        print(f"cannot read board {path}: {exc}", file=sys.stderr, flush=True)
        return 1
    try:
        rows = conn.execute(
            "SELECT swarm_id, created_ts, closed_ts FROM swarms"
            " ORDER BY created_ts DESC, swarm_id ASC"
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        print(f"no rooms on {path}", file=sys.stderr, flush=True)
        return 0
    for row in rows:
        status = "closed" if row["closed_ts"] else "open"
        print(f"{row['swarm_id']}\t{status}", flush=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hermes-swarm-mcp",
        description="MCP stdio server for the hermes-swarm SQLite board.",
    )
    parser.add_argument(
        "--room",
        default=None,
        help=(
            "swarm room id to join (a live room's id is its parent session id); "
            "defaults to HERMES_SWARM_ROOM. The room must already exist — this "
            "server never opens one"
        ),
    )
    parser.add_argument(
        "--session",
        metavar="SESSION_ID",
        default=None,
        help=(
            "the session this server acts for; its own membership of --room is "
            "the access check. Defaults to HERMES_SESSION_ID, then "
            "HERMES_SESSION_KEY. With no identity, room-bound tools are refused"
        ),
    )
    parser.add_argument(
        "--list-rooms",
        action="store_true",
        help=(
            "print this board's room ids with their open/closed status and exit "
            "(nothing here is secret)"
        ),
    )
    parser.add_argument(
        "--name",
        default=None,
        help="member name bound to this server; defaults to HERMES_SWARM_AGENT or 'mcp'",
    )
    parser.add_argument(
        "--db",
        default=None,
        help=(
            "bus database path; defaults to HERMES_SWARM_DB or "
            "$HERMES_HOME/plugin-data/swarm-bus/swarm_bus.db"
        ),
    )
    parser.add_argument(
        "--read-only",
        action="store_true",
        help="refuse hive_post, hive_claim, hive_retire and board writes",
    )
    parser.add_argument(
        "--selftest",
        action="store_true",
        help="run an end-to-end stdio check against a temporary database and exit",
    )
    parser.add_argument("--version", action="version", version=SERVER_VERSION)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.list_rooms:
        return list_rooms(args.db or default_db_path())
    if args.selftest:
        try:
            return run_selftest()
        except AssertionError as exc:
            print(f"SELFTEST FAILED: {exc}", file=sys.stderr, flush=True)
            return 1
        except Exception as exc:
            print(f"SELFTEST FAILED: {exc}", file=sys.stderr, flush=True)
            return 1

    room = (args.room if args.room is not None else os.environ.get("HERMES_SWARM_ROOM", "")) or ""
    name = (
        args.name
        if args.name is not None
        else os.environ.get("HERMES_SWARM_AGENT", "")
    ) or "mcp"
    identity = (
        args.session if args.session is not None else identity_from_env()
    ) or ""
    db = args.db or default_db_path()
    board = Board(
        room=room,
        member=name,
        db_path=db,
        read_only=args.read_only,
        identity=identity,
    )
    try:
        return serve(board)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    try:
        sys.stdin.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")  # type: ignore[attr-defined]
    except Exception:
        pass
    raise SystemExit(main())
