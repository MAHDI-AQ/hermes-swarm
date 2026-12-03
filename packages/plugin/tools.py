"""Tool handlers — the code that runs when the parent or a child calls a bus tool.

Rules for handlers (plugin surface contract):
1. Signature ``handler(args: dict, **kwargs)`` — the dispatcher injects
   ``task_id``/``session_id``/``user_task`` only when the signature accepts them.
2. Always return a JSON string, success and errors alike. Never raise.
3. ``session_id`` is the CALLER's session: the parent's own id on the parent
   side, the child's own id inside a delegated child. That is what makes the
   same tool resolve to different swarm roles with no extra plumbing.

Identity rule: a caller's swarm is ``swarm_of_child(caller)`` when the caller
is a registered child, else ``latest_swarm_for_parent(caller)`` when the
caller is the parent that owns a swarm. Anything else is "no swarm".
"""

from __future__ import annotations

import json
import logging
from typing import Any

from . import bus as _bus

logger = logging.getLogger(__name__)

_DB_FILENAME = "swarm_bus.db"


def _db_path() -> str:
    try:
        from plugins.plugin_storage import plugin_data_dir
    except Exception:
        try:
            from hermes_cli.plugin_storage import plugin_data_dir  # type: ignore
        except Exception:
            import os
            from pathlib import Path

            home = os.environ.get("HERMES_HOME", str(Path.home() / ".hermes"))
            return str(Path(home) / "plugin-data" / "swarm-bus" / _DB_FILENAME)
    try:
        return str(plugin_data_dir("swarm-bus") / _DB_FILENAME)
    except Exception:
        # A host whose storage auth module is missing must still get a working
        # bus rather than an exception inside every hook.
        import os
        from pathlib import Path

        home = os.environ.get("HERMES_HOME", str(Path.home() / ".hermes"))
        return str(Path(home) / "plugin-data" / "swarm-bus" / _DB_FILENAME)


def _ok(**fields: Any) -> str:
    return json.dumps({"ok": True, **fields})


def _fail(error: str) -> str:
    return json.dumps({"ok": False, "error": error})


def _resolve_swarm(conn: Any, caller: str) -> str | None:
    """Caller session -> swarm id, child-first then parent-owned."""
    if not caller:
        return None
    swarm = _bus.swarm_of_child(conn, caller)
    if swarm:
        return swarm
    return _bus.latest_swarm_for_parent(conn, caller)


def _resolve_sender(conn: Any, caller: str) -> tuple[str, str]:
    """Human-readable sender label plus role for a caller session."""
    swarm = _bus.swarm_of_child(conn, caller)
    if swarm:
        members = _bus.roster(conn, swarm)
        for m in members:
            if m["child_session"] == caller:
                short = _short(caller)
                role = m.get("role") or _bus.kind_of_member(
                    m.get("role") or "", m.get("role_kind")
                )
                return f"{role} {short}", role
    return "primary", "primary"


def _short(session: str, n: int = 8) -> str:
    return session[-n:] if len(session) > n else session


# Addressing names are resolved BEFORE any roster match, so "to: primary" can
# never land on a member whose session id happens to end with the same letters.
# `primary` is the room's parent session; `coordinator` is the one active
# coordinator member, and there is no fallback — a room without one says so.
PRIMARY_ALIASES = frozenset({"primary", "parent", "chat"})
COORDINATOR_ALIASES = frozenset({"coordinator", "lead", "orchestrator"})


def _resolve_addressee(conn: Any, swarm: str, to: str) -> str | None:
    """Resolve ``to`` to one session (or None for broadcast).

    Raises ValueError with a message the model can act on: the primary is
    always the room's parent session, the coordinator must actually exist, and
    a member is matched by exact id or by a unique suffix among ACTIVE members.
    """
    to = (to or "").strip()
    if not to:
        return None
    low = to.lower()
    if low in PRIMARY_ALIASES:
        return _bus.parent_session_of(conn, swarm)
    if low in COORDINATOR_ALIASES:
        coord = _bus.coordinator_session(conn, swarm)
        if not coord:
            raise ValueError(
                "no coordinator registered — address the primary as 'primary', "
                "or omit 'to' to broadcast"
            )
        return coord
    sessions = [
        m["child_session"] for m in _bus.roster(conn, swarm) if m["status"] == "active"
    ]
    if to in sessions:
        return to
    hits = [s for s in sessions if s.endswith(to)]
    if len(hits) == 1:
        return hits[0]
    names = ", ".join(_short(s) for s in sessions) or "none"
    if len(hits) > 1:
        raise ValueError(
            f"{to!r} matches several active members ({', '.join(_short(s) for s in hits)})"
            " — use more of the session id, or to: coordinator"
        )
    raise ValueError(
        f"no active member matching {to!r} (active: {names}; address the primary as "
        "'primary' or the coordinator as 'coordinator'; omit to for broadcast)"
    )


def _to_label(conn: Any, swarm: str, to: str | None) -> str:
    """Name the addressee for the reply: primary, coordinator, or a short id."""
    if not to:
        return "broadcast"
    parent = _bus.parent_session_of(conn, swarm)
    if to == parent:
        return "primary"
    if to == _bus.coordinator_session(conn, swarm):
        return "coordinator"
    return _short(to)


def swarm_post(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session (no children registered yet)")
        sender, role = _resolve_sender(conn, session_id)
        to = _resolve_addressee(conn, swarm, args.get("to") or "")
        msg_id = _bus.post(
            conn,
            swarm,
            sender,
            role,
            (args.get("kind") or "").strip(),
            args.get("subject") or "",
            args.get("body") or "",
            to,
            sender_session=session_id,
        )
        return _ok(message_id=msg_id, swarm_id=swarm, to=to, to_label=_to_label(conn, swarm, to))
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("swarm_post failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def swarm_inbox(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session")
        limit = args.get("limit", 20)
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 20
        result = _bus.inbox(conn, swarm, session_id, limit)
        result["swarm_id"] = swarm
        return _ok(**result)
    except Exception as exc:
        logger.warning("swarm_inbox failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def swarm_board(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session")
        action = (args.get("action") or "").strip().lower()
        if action == "set":
            key = args.get("key") or ""
            value = args.get("value")
            if value is None:
                return _fail("value is required for set")
            sender, _ = _resolve_sender(conn, session_id)
            _bus.note_set(conn, swarm, key, str(value), sender)
            return _ok(swarm_id=swarm, key=key.strip())
        if action == "get":
            note = _bus.note_get(conn, swarm, args.get("key") or "")
            if note is None:
                return _fail(f"no note {(args.get('key') or '').strip()!r} in this swarm")
            return _ok(swarm_id=swarm, **note)
        if action == "list":
            return _ok(swarm_id=swarm, notes=_bus.note_list(conn, swarm))
        return _fail("action must be one of: set, get, list")
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("swarm_board failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def swarm_claim(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session")
        action = (args.get("action") or "").strip().lower()
        if action == "list":
            return _ok(swarm_id=swarm, claims=_bus.open_claims(conn, swarm))
        sender, _ = _resolve_sender(conn, session_id)
        item = args.get("item") or ""
        if action == "claim":
            ttl = args.get("ttl", _bus.DEFAULT_CLAIM_TTL)
            try:
                ttl = int(ttl)
            except (TypeError, ValueError):
                ttl = _bus.DEFAULT_CLAIM_TTL
            result = _bus.claim(conn, swarm, item, sender, ttl)
            result["swarm_id"] = swarm
            return _ok(**result) if result.get("ok") else json.dumps({**result, "swarm_id": swarm})
        if action == "release":
            result = _bus.release(conn, swarm, item, sender)
            result["swarm_id"] = swarm
            return _ok(**result) if result.get("ok") else json.dumps({**result, "swarm_id": swarm})
        return _fail("action must be one of: claim, release, list")
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("swarm_claim failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def swarm_status(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        ref = (args.get("ref") or "").strip()
        if ref:
            swarm = _bus.resolve_swarm_ref(conn, ref)
            if not swarm:
                return _fail(f"no swarm matches {ref!r}")
        else:
            swarm = _resolve_swarm(conn, session_id)
            if not swarm:
                return _fail("no active swarm for this session")
        short_sessions = {}
        for m in _bus.roster(conn, swarm):
            sid = m["child_session"]
            short_sessions[sid] = _short(sid)
        result = _bus.status(conn, swarm)
        for m in result["roster"]:
            m["child"] = short_sessions.get(m["child_session"], m["child_session"])
        for slot in result["slots"]:
            sid = slot.get("child_session")
            slot["child"] = short_sessions.get(sid, _short(sid)) if sid else None
        # The tree is what a reader needs first: who is the primary, who runs the
        # wave, which specialists are behind that coordinator (and how much each
        # still has unread). Short ids here too, so it can be quoted in chat.
        tree = result.get("tree") or {}
        for node in (tree.get("coordinator"), *(tree.get("specialists") or [])):
            if node:
                node["child"] = short_sessions.get(node["session"], _short(node["session"]))
        if tree.get("primary"):
            tree["primary"]["child"] = _short(tree["primary"]["session"])
        result["viewer"] = _viewer_info(conn, swarm, session_id)
        parent = result.get("parent_session") or swarm
        result["parent"] = _short(parent)
        return _ok(**result)
    except Exception as exc:
        logger.warning("swarm_status failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ── registration: the primary starts a wave, the coordinator runs it ────────

DELEGATE_CONTEXT_MAX = 1400

_COORDINATOR_CONTEXT = """You are the `coordinator` on swarm `{swarm}`{lane} — the room is the primary's session; you are its one child for this wave.
Goal: {goal}

You run the wave; you do not do the lane work yourself:
1. `swarm_status()` ONCE at the start: tree, open claims, board keys.
2. For each lane: `swarm_register(role="specialist", name=<lane>, goal=<what it must produce>)`.
   Each call returns a `delegate_context` block.
3. `delegate_task` once per specialist, pasting that block unchanged as its context.
4. When the wave closes: `swarm_post(kind="task_done", to="primary", subject=..., body=<what landed>)`.
   `swarm_post(kind="need_decision", to="primary", ...)` only for a choice the human must make.
Specialists never spawn; delegation depth is 2 (`engineer` is an alias of `specialist`).
{brief}"""

_SPECIALIST_CONTEXT = """You are a `specialist` on swarm `{swarm}` (slot {slot_id}{lane}) — the room is the primary's session.
Goal: {goal}

Bus norms for this run — follow them without being asked:
1. `swarm_status()` ONCE at the start: tree, open claims, board keys.
2. Before a shared write or a task unit: `swarm_claim` action=claim item=<path-or-unit>; release it when done.
3. `swarm_post` kind=finding for anything a sibling needs (subject <=140 chars).
4. Before you finish: `swarm_post` kind=task_done, to="coordinator".
5. Need a decision from the coordinator: `swarm_post` kind=need_decision, to="coordinator".
Never call `swarm_register` or `delegate_task`: delegation depth is 2.
{brief}"""


def _delegate_context(swarm: str, slot: dict, kind: str) -> str:
    """A ready-to-paste delegate_task context block for one pending slot."""
    brief = (slot.get("brief") or "").strip()
    label = (slot.get("role") or "").strip()
    lane = f" (lane `{label}`)" if label and label != kind else ""
    template = _COORDINATOR_CONTEXT if kind == _bus.ROLE_COORDINATOR else _SPECIALIST_CONTEXT
    text = template.format(
        swarm=swarm,
        slot_id=slot["slot_id"],
        lane=lane,
        goal=slot.get("goal") or "(as briefed)",
        brief=("\nBrief:\n" + brief) if brief else "",
    )
    return text[:DELEGATE_CONTEXT_MAX]


def _viewer_info(conn: Any, swarm: str, session_id: str) -> dict:
    """Who is reading: role, label, unread count, and its place in the tree."""
    parent = _bus.parent_session_of(conn, swarm)
    coord = _bus.coordinator_session(conn, swarm)
    is_primary = bool(session_id) and session_id == parent
    kind = "primary" if is_primary else ""
    label = "primary" if is_primary else ""
    if not kind and session_id:
        if session_id == coord:
            kind = _bus.ROLE_COORDINATOR
            label = kind
        else:
            for m in _bus.roster(conn, swarm):
                if m["child_session"] == session_id:
                    kind = _bus.kind_of_member(m.get("role") or "", m.get("role_kind"))
                    label = m.get("role") or kind
                    break
    try:
        unread = _bus.unread_count(conn, swarm, session_id) if session_id else 0
    except Exception:
        unread = 0
    cursors = _bus.cursor_map(conn, swarm)
    return {
        "session": session_id,
        "child": _short(session_id) if session_id else None,
        "label": label or ("specialist" if session_id else "unknown"),
        "role": kind or ("specialist" if session_id else ""),
        "is_primary": is_primary,
        "is_coordinator": bool(session_id) and session_id == coord,
        "unread": int(unread),
        "last_read": int(cursors.get(session_id, 0)),
    }


def _caller_kind(conn: Any, session_id: str) -> str:
    """Topology role of a tool caller: primary, coordinator or specialist."""
    swarm = _bus.swarm_of_child(conn, session_id)
    if swarm:
        return _bus.role_of(conn, swarm, session_id) or _bus.ROLE_SPECIALIST
    return _bus.ROLE_PRIMARY


def swarm_register(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """Hold a pending member slot and hand back the delegate_task context.

    The primary registers the wave's coordinator (first registration when the
    caller is the primary); the coordinator registers specialists. A specialist
    is refused: delegation depth is exactly 2.
    """
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        role = (args.get("role") or "").strip()
        goal = (args.get("goal") or "").strip()
        if not role:
            return _fail("role is required (coordinator, specialist, or a lane label)")
        if not goal:
            return _fail("goal is required (what the child must accomplish)")
        kind_in = _bus.role_kind(role)
        if kind_in == _bus.ROLE_PRIMARY:
            return _fail(
                "primary is this room's parent session — it cannot be registered as a member"
            )
        caller_kind = _caller_kind(conn, session_id)
        if caller_kind == _bus.ROLE_SPECIALIST:
            return _fail(
                "specialists cannot register members — delegation depth is 2 "
                "(primary → coordinator → specialists)"
            )
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            if not session_id:
                return _fail("no session id — cannot open a swarm room")
            # A coordinator plans the board BEFORE the first child exists. The
            # room is keyed by this session, so opening it here is the same room
            # the subagent_start hook would have created a moment later.
            swarm = _bus.ensure_swarm(conn, session_id)
        coord = _bus.coordinator_session(conn, swarm)
        if kind_in == _bus.ROLE_COORDINATOR:
            if coord or _bus.coordinator_pending(conn, swarm):
                who = f" ({_short(coord)})" if coord else " (slot held)"
                return _fail(f"a coordinator is already registered{who} — one per room")
            kind = _bus.ROLE_COORDINATOR
        elif kind_in == _bus.ROLE_SPECIALIST:
            kind = _bus.ROLE_SPECIALIST
        elif caller_kind == _bus.ROLE_PRIMARY and not coord and not _bus.coordinator_pending(
            conn, swarm
        ):
            # The primary's first registration IS the wave coordinator: the brief
            # tells that child to run the wave and report back with task_done.
            kind = _bus.ROLE_COORDINATOR
        else:
            kind = _bus.ROLE_SPECIALIST
        lane = (args.get("name") or "").strip() or (role if not kind_in else kind)
        brief = args.get("brief") or ""
        slot = _bus.register_slot(conn, swarm, lane, goal, str(brief), kind)
        return _ok(
            swarm_id=swarm,
            **slot,
            you_are=kind,
            delegate_context=_delegate_context(swarm, slot, kind),
            note=(
                "Slot held, nothing spawned. Call delegate_task with delegate_context as the "
                "child's context; the child claims this slot on subagent_start."
            ),
        )
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("swarm_register failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _member_status(raw: str) -> str:
    return _bus.member_status(raw)


def swarm_members(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """Roster + plan: who is here, who is only planned, and when each last acted."""
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session")
        st = _bus.status(conn, swarm)
        members = []
        for m in st["roster"]:
            sid = m["child_session"]
            members.append(
                {
                    "session": sid,
                    "child": _short(sid),
                    "role": m.get("role") or "specialist",
                    "role_kind": m.get("role_kind") or _bus.kind_of_member(
                        m.get("role") or "", m.get("role_kind")
                    ),
                    "status": _member_status(m.get("status") or ""),
                    "status_raw": m.get("status") or "",
                    "goal": m.get("goal") or "",
                    "unread": m.get("unread", 0),
                    "last_seen_s": m.get("last_seen_s"),
                    "last_seen_ts": m.get("last_seen_ts"),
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
            "active": len([m for m in members if m["status"] == "active"]),
            "done": len([m for m in members if m["status"] == "done"]),
            "departed": len([m for m in members if m["status"] == "departed"]),
            "pending": len(pending),
            "unread": sum(int(m.get("unread") or 0) for m in members),
        }
        # One list with the whole plan: real sessions carry their status, and a
        # slot that never got a child shows up as a pending member with no
        # session. ``members`` stays strictly joinable rows for the board.
        roster_view = members + [
            {
                "session": None,
                "child": None,
                "role": p["role"],
                "status": "pending",
                "status_raw": "pending",
                "goal": p["goal"],
                "unread": 0,
                "last_seen_s": None,
                "last_seen_ts": None,
                "started_ts": None,
                "stopped_ts": None,
                "summary": None,
                "slot_id": p["slot_id"],
            }
            for p in pending
        ]
        return _ok(
            swarm_id=swarm,
            viewer=_viewer_info(conn, swarm, session_id),
            members=members,
            pending=pending,
            roster=roster_view,
            slots=st["slots"],
            counts=counts,
            head_seq=st.get("head_seq", 0),
        )
    except Exception as exc:
        logger.warning("swarm_members failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass
