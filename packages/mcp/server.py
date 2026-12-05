#!/usr/bin/env python3
"""hermes-swarm MCP server — stdio bridge to the same SQLite board as the plugin.

Pure stdlib, no dependencies. JSON-RPC 2.0, one object per line on stdin and
stdout. The server is bound to one room and one member; it imports ``bus.py``
from the sibling plugin package by path, so the MCP client and a Hermes session
read and write the exact same ``swarm_bus.db``.

Run:
    python packages/mcp/server.py --room <session-id> --name claude-code
    python packages/mcp/server.py --selftest
"""

from __future__ import annotations

import argparse
import hmac
import importlib.util
import json
import os
import queue
import secrets
import subprocess
import sys
import tempfile
import threading
import time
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


# ── the owner's room allowlist ──────────────────────────────────────────────
#
# A room id is a session id, and a session id is not a secret: it appears in
# logs, in `/status`, in the plugin's own diagnostics. So the room id alone
# must not open the MCP door. Joining is granted per room, by the owner, with a
# token that lives in ``mcp_rooms.json`` beside ``swarm_bus.db``:

ROOMS_FILENAME = "mcp_rooms.json"


def default_rooms_path() -> str:
    """The allowlist beside the *default* bus database."""
    return str(Path(default_db_path()).parent / ROOMS_FILENAME)


def rooms_path_for(db_path: str) -> Path:
    """The allowlist that belongs to the board a server actually opens.

    ``--db`` (or ``HERMES_SWARM_DB``) selects both: pointing at a profile's
    ``swarm_bus.db`` also points at that board's ``mcp_rooms.json``, so a
    client never reads one board's roster and another board's grants.
    """
    return Path(str(db_path)).expanduser().parent / ROOMS_FILENAME


def read_rooms_file(path: str | Path) -> list[dict]:
    """Read the allowlist leniently — a missing or broken file grants nothing.

    Shape: ``{"rooms": [{"room": ..., "token": ..., "created_ts": ..., "note": ...}]}``.
    Unknown keys inside an entry are carried through, so a hand-edited file is
    not silently rewritten. Entries with no usable room id are dropped.
    """
    try:
        with open(str(path), "r", encoding="utf-8") as fh:
            document = json.load(fh)
    except (OSError, ValueError):
        return []
    if not isinstance(document, dict):
        return []
    raw = document.get("rooms")
    if not isinstance(raw, list):
        return []
    rooms: list[dict] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        room = entry.get("room")
        if not isinstance(room, str) or not room.strip():
            continue
        token = entry.get("token")
        rooms.append(
            {
                **entry,
                "room": room.strip(),
                "token": token.strip() if isinstance(token, str) else "",
            }
        )
    return rooms


def write_rooms_file(path: str | Path, rooms: list[dict]) -> None:
    """Replace the allowlist atomically, then restrict it to the owner."""
    target = Path(str(path))
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ToolError(f"cannot create allowlist directory {target.parent}: {exc}")
    tmp = target.with_name(target.name + ".tmp")
    payload = json.dumps({"rooms": rooms}, indent=2, ensure_ascii=True) + "\n"
    try:
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, target)
    except OSError as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise ToolError(f"cannot write allowlist {target}: {exc}")
    restrict_to_owner(target)


def restrict_to_owner(path: Path) -> None:
    """Owner-only mode: POSIX 0600, Windows a best-effort icacls ACL.

    Never raises. A filesystem that cannot express the mode must not stop a
    grant from landing — a token the client cannot receive is worse than the
    exposure the owner was already told about.
    """
    try:
        if os.name == "posix":
            os.chmod(path, 0o600)
            return
    except OSError:
        return
    user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    if not user:
        return
    try:
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def make_room_stanza(room: str, note: str = "") -> dict:
    """A fresh grant record for one room."""
    return {
        "room": room,
        "token": secrets.token_urlsafe(32),
        "created_ts": round(time.time(), 3),
        "note": note or "granted by server.py --grant-room",
    }


# ── board: one bound room + one bound member ────────────────────────────────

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
        room_token: str = "",
        rooms_path: str | None = None,
    ):
        self.room = (room or "").strip()
        self.member = (member or "").strip() or "mcp"
        self.db_path = str(Path(db_path).expanduser())
        self.read_only = bool(read_only)
        self.room_token = (room_token or "").strip()
        self.rooms_path = (
            str(Path(rooms_path).expanduser())
            if rooms_path
            else str(rooms_path_for(self.db_path))
        )
        # A stable session id for this external member. The prefix keeps it
        # from ever colliding with a real Hermes session UUID.
        self.session = f"mcp:{self.member}"

    # ── the door: room allowlist + token ────────────────────────────────

    def allowlist_entry(self) -> dict | None:
        """This server's grant, or None when the room was never granted."""
        for entry in read_rooms_file(self.rooms_path):
            if entry.get("room") == self.room:
                return entry
        return None

    def authorize(self, room_token: Any = None) -> None:
        """Refuse a join unless this room is granted *and* the token matches.

        A room id names a session anyone can read off a board listing, so the
        id alone is never access. There is deliberately no fallback: an
        unknown room, a granted room with no token supplied, and a wrong token
        are three separate refusals, and none of them opens "some other room".
        """
        if not self.room:
            raise ToolError(
                "no room bound: pass --room (and its --room-token) or set "
                "HERMES_SWARM_ROOM / HERMES_SWARM_ROOM_TOKEN"
            )
        supplied = self.room_token
        if isinstance(room_token, str) and room_token.strip():
            supplied = room_token.strip()
        elif room_token is not None and not isinstance(room_token, str):
            raise ToolError("room_token must be a string")

        entry = self.allowlist_entry()
        if entry is None:
            raise ToolError(
                f"room {self.room!r} is not on this machine's MCP allowlist "
                f"({self.rooms_path}). A room id alone does not grant access: "
                f"the owner must run `server.py --grant-room {self.room}` "
                "(with the same --db) to mint a token for it."
            )
        expected = (entry.get("token") or "").strip()
        if not expected:
            raise ToolError(
                f"the allowlist entry for room {self.room!r} carries no token; "
                f"re-grant it with `server.py --grant-room {self.room}`"
            )
        if not supplied:
            raise ToolError(
                f"room {self.room!r} requires its token: pass --room-token "
                "(or set HERMES_SWARM_ROOM_TOKEN, or send room_token in the "
                "tool call). The room id alone does not grant access."
            )
        if not hmac.compare_digest(
            supplied.encode("utf-8", "surrogatepass"),
            expected.encode("utf-8", "surrogatepass"),
        ):
            raise ToolError(
                f"room token for {self.room!r} is wrong; ask the owner to "
                f"re-grant it with `server.py --grant-room {self.room}`"
            )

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
        row = conn.execute(
            "SELECT 1 FROM swarms WHERE swarm_id=?", (self.room,)
        ).fetchone()
        if row:
            return
        raise ToolError(
            f"room {self.room!r} does not exist on this board ({self.db_path}). "
            "This MCP server never opens a room: start the swarm in its own "
            "chat first (hive_register there opens the room for that session), "
            "then join with the granted --room-token. Check the id with "
            "`server.py --list-rooms` on the owner side."
        )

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
        granted = self.board.allowlist_entry() is not None
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": (
                f"Bound to swarm room {self.board.room or '(none)'} as "
                f"{self.board.member!r}. Shared SQLite board at "
                f"{self.board.db_path}."
                + ("" if granted else " ROOM NOT GRANTED: tool calls are refused until the owner grants this room a token.")
                + (" READ-ONLY: writes are refused." if self.board.read_only else "")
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
        # The door comes before the board: an ungranted call never touches the
        # database, so a probe cannot distinguish an empty board from a busy one.
        try:
            self.board.authorize(args.get("room_token"))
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
    granted = board.allowlist_entry() is not None
    print(
        f"[hermes-swarm] room={board.room or '(unset)'} member={board.member} "
        f"db={board.db_path} read_only={board.read_only} "
        f"granted={'yes' if granted else 'no'} "
        f"token={'present' if board.room_token else 'absent'}",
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
            "HERMES_SWARM_ROOM_TOKEN",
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
        # Two steps this server deliberately cannot do for itself: the owning
        # chat opens the room, and the owner grants this client a token.
        conn = bus.connect(db)
        try:
            bus.ensure_swarm(conn, room, "selftest")
        finally:
            conn.close()
        stanza = make_room_stanza(room, "selftest")
        write_rooms_file(rooms_path_for(db), [stanza])
        token = stanza["token"]
        alpha = _PipeClient(
            ["--db", db, "--room", room, "--room-token", token, "--name", "alpha"]
        )
        beta = None
        denied = None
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

            # The door first: the same room, no token, must be refused.
            denied = _PipeClient(["--db", db, "--room", room, "--name", "denied"])
            denied.request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "selftest-denied", "version": "0"},
                },
            )
            denied.notify("notifications/initialized")
            gate = denied.tool("hive_status", {})
            assert gate["isError"] is True, gate
            assert "token" in gate["payload"].get("error", ""), gate
            _ok("door refuses a token-less join")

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
                ["--db", db, "--room", room, "--room-token", token, "--name", "beta"]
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
            if denied is not None:
                denied.close()
            if beta is not None:
                beta.close()
            alpha.close()
        print("SELFTEST PASSED", flush=True)
    return 0


# ── entry point ─────────────────────────────────────────────────────────────


# ── owner-side room grants ──────────────────────────────────────────────────


def list_rooms(db_path: str | None = None) -> int:
    """Print allowlisted room ids, one per line. Never prints a token."""
    path = rooms_path_for(db_path) if db_path else Path(default_rooms_path())
    rooms = read_rooms_file(path)
    if not rooms:
        print(f"no granted rooms in {path}", file=sys.stderr, flush=True)
        return 0
    for entry in rooms:
        print(entry["room"], flush=True)
    return 0


def grant_room(room: str, db_path: str | None = None, note: str = "") -> int:
    """Mint a token for one room, append it to the allowlist, print the stanza."""
    room = (room or "").strip()
    if not room:
        print(
            "--grant-room needs a room id (the parent session id)",
            file=sys.stderr,
            flush=True,
        )
        return 2
    path = rooms_path_for(db_path) if db_path else Path(default_rooms_path())
    # Re-granting replaces this room's entry and keeps every other room in
    # order; unknown keys on the other entries survive the rewrite.
    kept = [e for e in read_rooms_file(path) if e.get("room") != room]
    stanza = make_room_stanza(room, note)
    try:
        write_rooms_file(path, kept + [stanza])
    except ToolError as exc:
        print(str(exc), file=sys.stderr, flush=True)
        return 1
    print(json.dumps(stanza, ensure_ascii=True, sort_keys=True), flush=True)
    print(
        f"[hermes-swarm] granted room {room} in {path} — pass the token as "
        "--room-token or HERMES_SWARM_ROOM_TOKEN",
        file=sys.stderr,
        flush=True,
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hermes-swarm-mcp",
        description="MCP stdio server for the hermes-swarm SQLite board.",
    )
    parser.add_argument(
        "--room",
        default=None,
        help="swarm room id (parent session); defaults to HERMES_SWARM_ROOM",
    )
    parser.add_argument(
        "--room-token",
        default=None,
        help=(
            "the room's token from mcp_rooms.json; defaults to "
            "HERMES_SWARM_ROOM_TOKEN. Required to join a room"
        ),
    )
    parser.add_argument(
        "--grant-room",
        metavar="SWARM_ID",
        default=None,
        help=(
            "owner side: mint a token for this room, append it to "
            "mcp_rooms.json beside the board's --db, and print the stanza"
        ),
    )
    parser.add_argument(
        "--list-rooms",
        action="store_true",
        help="owner side: print the allowlisted room ids (never their tokens)",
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
    if args.grant_room:
        return grant_room(args.grant_room, args.db or default_db_path())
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
    token = (
        args.room_token
        if args.room_token is not None
        else os.environ.get("HERMES_SWARM_ROOM_TOKEN", "")
    ) or ""
    db = args.db or default_db_path()
    board = Board(
        room=room,
        member=name,
        db_path=db,
        read_only=args.read_only,
        room_token=token,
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
