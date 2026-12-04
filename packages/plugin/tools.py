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
    """Caller session -> swarm id, member-first then parent-owned.

    Membership includes idle and sleeping peers: a woken member that posts
    again is still in the room, and so is a peer that answered and went quiet.
    """
    if not caller:
        return None
    swarm = _bus.swarm_of_child(conn, caller, include_idle=True)
    if swarm:
        return swarm
    return _bus.latest_swarm_for_parent(conn, caller)


def _resolve_sender(conn: Any, caller: str) -> tuple[str, str]:
    """Human-readable sender label plus role for a caller session."""
    swarm = _bus.swarm_of_child(conn, caller, include_idle=True)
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


def _iso(ts: Any) -> str | None:
    """Epoch seconds -> UTC ISO string (None stays None)."""
    if not ts:
        return None
    try:
        from datetime import datetime, timezone

        return datetime.fromtimestamp(float(ts), timezone.utc).isoformat(timespec="seconds")
    except Exception:
        return None


# Addressing names are resolved BEFORE any roster match, so "to: primary" can
# never land on a member whose session id happens to end with the same letters.
# `primary` is the room's parent session; `coordinator` is the elected one
# among the primary's children; `all` is an explicit broadcast. Everything else
# is a member name (its lane label) or a session id / suffix.
PRIMARY_ALIASES = frozenset({"primary", "parent", "chat"})
COORDINATOR_ALIASES = frozenset({"coordinator", "lead", "orchestrator"})
BROADCAST_ALIASES = frozenset({"all", "everyone", "broadcast", "*"})


def _matches(conn: Any, swarm: str, ref: str) -> list[dict]:
    """Roster rows a reference names: exact label first, then session/suffix."""
    rows = _bus.roster(conn, swarm)
    low = ref.lower()
    by_name = [m for m in rows if (m.get("role") or "").strip().lower() == low]
    if by_name:
        return by_name
    exact = [m for m in rows if m["child_session"] == ref]
    if exact:
        return exact
    return [m for m in rows if m["child_session"].endswith(ref)]


def _resolve_member(conn: Any, swarm: str, to: str, caller: str = "") -> dict | None:
    """Resolve ``to`` to one live member row, or None for a broadcast.

    Raises ValueError with a sentence the model can act on. Peers address each
    other in every direction by name; the two name aliases and ``all`` resolve
    before any member match. A leaf may only reach its own parent, the
    coordinator and the primary — that is the one standing restriction.
    """
    to = (to or "").strip()
    if not to:
        return None
    low = to.lower()
    if low in BROADCAST_ALIASES:
        return None
    parent = _bus.parent_session_of(conn, swarm)
    if low in PRIMARY_ALIASES:
        return {"child_session": parent, "role": "primary", "role_kind": "primary",
                "state": "active", "parent_session": None}
    if low in COORDINATOR_ALIASES:
        coord = _bus.coordinator_session(conn, swarm)
        if not coord:
            raise ValueError(
                "no coordinator registered in this room — address the primary as "
                "'primary', a peer by name, or omit 'to' to broadcast"
            )
        return _bus.member_row(conn, swarm, coord)
    hits = _matches(conn, swarm, to)
    live = [m for m in hits if (m.get("state") or "") != _bus.STATE_RETIRED]
    if not live:
        if hits:
            raise ValueError(
                f"{to!r} is retired — its slot was released; wake a live peer or ask "
                "the primary to spawn a replacement"
            )
        names = ", ".join(
            f"{m.get('role') or _short(m['child_session'])}"
            for m in _bus.roster(conn, swarm)
            if m.get("state") != _bus.STATE_RETIRED
        ) or "none"
        raise ValueError(
            f"no live member matching {to!r} (live: {names}; 'primary', 'coordinator' "
            "and 'all' resolve before any member name)"
        )
    if len(live) > 1:
        raise ValueError(
            f"{to!r} matches several members ("
            + ", ".join(_short(m["child_session"]) for m in live)
            + ") — use a session id, or rename the lane"
        )
    target = live[0]
    if caller and _bus.member_depth(conn, swarm, caller) == 2:
        if not _leaf_may_address(conn, swarm, caller, target["child_session"]):
            spawner = (_bus.member_row(conn, swarm, caller) or {}).get("parent_session") or ""
            raise ValueError(
                "a leaf addresses only its parent"
                f" ({_short(spawner) or '?'}), the coordinator and the primary — "
                f"{to!r} is not in that scope; report up instead"
            )
    return target


def _leaf_may_address(conn: Any, swarm: str, leaf: str, target: str) -> bool:
    """A leaf's standing scope: its parent, the coordinator, the primary.

    Leaves are not siblings of their parent's peers — reaching one directly
    would let a helper assign work inside another lane. Everything else goes
    up through the parent, which owns the leaf's brief.
    """
    row = _bus.member_row(conn, swarm, leaf) or {}
    allowed = {
        _bus.parent_session_of(conn, swarm),
        _bus.coordinator_session(conn, swarm),
        row.get("parent_session") or "",
    }
    return target in allowed


def _resolve_addressee(conn: Any, swarm: str, to: str, caller: str = "") -> str | None:
    """Session id for ``to`` (None = broadcast), from :func:`_resolve_member`."""
    target = _resolve_member(conn, swarm, to, caller)
    return target["child_session"] if target else None


def _to_label(conn: Any, swarm: str, to: str | None, explicit: str = "") -> str:
    """Name the addressee for the reply: alias, member label, or short id."""
    if (explicit or "").strip().lower() in BROADCAST_ALIASES:
        return "all"
    if not to:
        return "broadcast"
    parent = _bus.parent_session_of(conn, swarm)
    if to == parent:
        return "primary"
    if to == _bus.coordinator_session(conn, swarm):
        return "coordinator"
    row = _bus.member_row(conn, swarm, to)
    if row and row.get("role"):
        return row["role"]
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
        to = _resolve_addressee(conn, swarm, args.get("to") or "", session_id)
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
        return _ok(
            message_id=msg_id,
            swarm_id=swarm,
            to=to,
            to_label=_to_label(conn, swarm, to, args.get("to") or ""),
        )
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


# ── registration: the primary starts a wave, peers may add one leaf ─────────

DELEGATE_CONTEXT_MAX = 1400

_COORDINATOR_CONTEXT = """You are the COORDINATOR on swarm `{swarm}`{lane} — the primary spawned you and the specialists in one rank, so you are peers: first among equals, not their owner. You run the wave: you own the plan and the close, never the other sessions.
Goal: {goal}

1. `swarm_status()` ONCE: the budget ({children_max} concurrent children), who is live, open claims, board keys.
2. The primary spawns the specialists. Do not re-spawn them: post `directive` to each peer BY NAME (`to=<lane>`) with its slice, and let it work.
3. Your own work first. Only for genuine parallel breadth may you `swarm_register(role="leaf", name=..., goal=...)` and `delegate_task` ONE helper; never spend a slot on an idle peer — `swarm_wake` it instead.
4. Peers are your siblings: `finding` for what they need, `ack` when you consume theirs, `to="all"` to broadcast.
5. Planning and closing are yours: split the work, keep the board honest, and close with `swarm_post(kind="task_done", to="primary", ...)`. `need_decision` to `primary` only for the human.
{lease}
{brief}"""

_SPECIALIST_CONTEXT = """You are a SPECIALIST PEER on swarm `{swarm}` (slot {slot_id}{lane}). Every peer — the coordinator included — is a direct child of the primary: siblings, not a chain.
Goal: {goal}

1. `swarm_status()` ONCE: peers, budget, open claims, board keys.
2. `swarm_claim` action=claim before a shared write or task unit; release it when done.
3. Address anyone by name (`to="backend"`), the coordinator as `coordinator`, the primary as `primary`, `all` to broadcast. Post `finding` for what a peer needs (subject <=140 chars).
4. You may spawn ONE leaf (`swarm_register(role="leaf", name=..., goal=...)`) only for genuine parallel breadth and only while `budget.free` > 0. Work yourself first.
5. Before you finish: `swarm_post(kind="task_done", to="primary", subject=..., body=<what landed>)`. Blocked on a choice a peer owns: `swarm_post(kind="need_decision", to="coordinator", ...)`.
{lease}
{brief}"""

_LEAF_CONTEXT = """You are a LEAF on swarm `{swarm}` (slot {slot_id}{lane}), spawned by `{parent}` one level down. You are not a sibling of the specialists.
Goal: {goal}

1. `swarm_status()` ONCE, for the room and its claims.
2. Mail your parent (`to="{parent}"`), the coordinator (`to="coordinator"`) or the primary. Other specialists are out of scope — report up, never sideways.
3. `swarm_claim` before a shared write; release it when done.
4. `task_done` to your parent before you finish, with evidence.
Never call `swarm_register` or `delegate_task`: delegation depth is 2.
{brief}"""


def _delegate_context(swarm: str, slot: dict, kind: str, parent: str = "") -> str:
    """A ready-to-paste delegate_task context block for one pending slot."""
    brief = (slot.get("brief") or "").strip()
    label = (slot.get("role") or "").strip()
    lane = f" (lane `{label}`)" if label and label != kind else ""
    if kind == _bus.ROLE_COORDINATOR:
        template = _COORDINATOR_CONTEXT
    elif kind == _bus.ROLE_LEAF:
        template = _LEAF_CONTEXT
    else:
        template = _SPECIALIST_CONTEXT
    text = template.format(
        swarm=swarm,
        slot_id=slot.get("slot_id"),
        lane=lane,
        goal=slot.get("goal") or "(as briefed)",
        parent=_short(parent) if parent else "your parent",
        children_max=_bus.CHILDREN_MAX,
        lease=(
            "You are the elected coordinator for this room; you plan and close the wave."
            if kind == _bus.ROLE_COORDINATOR
            else ""
        ),
        brief=("\nBrief:\n" + brief) if brief else "",
    )
    return text[:DELEGATE_CONTEXT_MAX]


def _viewer_info(conn: Any, swarm: str, session_id: str) -> dict:
    """Who is reading: role, label, lifecycle state, depth and unread count."""
    parent = _bus.parent_session_of(conn, swarm)
    coord = _bus.coordinator_session(conn, swarm)
    is_primary = bool(session_id) and session_id == parent
    kind = "primary" if is_primary else ""
    label = "primary" if is_primary else ""
    state = _bus.STATE_ACTIVE
    depth = 0 if is_primary else -1
    if not kind and session_id:
        row = _bus.member_row(conn, swarm, session_id)
        if row:
            kind = _bus.kind_of_member(row.get("role") or "", row.get("role_kind"))
            label = row.get("role") or kind
            state = row.get("state") or _bus.STATE_ACTIVE
            depth = _bus.member_depth(conn, swarm, session_id)
        elif session_id == coord:
            kind, label = _bus.ROLE_COORDINATOR, _bus.ROLE_COORDINATOR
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
        "state": state,
        "depth": depth,
        "is_primary": is_primary,
        "is_coordinator": bool(session_id) and session_id == coord,
        "unread": int(unread),
        "last_read": int(cursors.get(session_id, 0)),
    }


def _caller_kind(conn: Any, session_id: str) -> str:
    """Topology role of a tool caller: primary, coordinator, specialist or leaf."""
    swarm = _bus.swarm_of_child(conn, session_id, include_idle=True)
    if swarm:
        return _bus.role_of(conn, swarm, session_id) or _bus.ROLE_SPECIALIST
    return _bus.ROLE_PRIMARY


def _caller_depth(conn: Any, session_id: str) -> int:
    """0 primary, 1 peer of the primary, 2 leaf. Unknown sessions count as peers."""
    swarm = _bus.swarm_of_child(conn, session_id, include_idle=True)
    if not swarm:
        return 0
    depth = _bus.member_depth(conn, swarm, session_id)
    return depth if depth >= 0 else 2


def _retired_row(conn: Any, session_id: str) -> dict | None:
    """A retired roster row for this session in any room (a slot it no longer holds)."""
    if not session_id:
        return None
    row = conn.execute(
        "SELECT swarm_id, child_session FROM roster WHERE child_session=? AND state='retired'"
        " ORDER BY started_ts DESC LIMIT 1",
        (session_id,),
    ).fetchone()
    return dict(row) if row else None


def swarm_register(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """Hold a pending member slot and hand back the delegate_task context.

    Two placements only: the primary registers its peers (one coordinator and
    any number of specialists — all direct children of the primary), and a peer
    registers a leaf for itself. A leaf is refused: delegation depth is 2.
    Nothing is spawned here.
    """
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        role = (args.get("role") or "").strip()
        goal = (args.get("goal") or "").strip()
        if not role:
            return _fail("role is required (coordinator, specialist, leaf, or a lane label)")
        if not goal:
            return _fail("goal is required (what the child must accomplish)")
        if _bus.role_kind(role) == _bus.ROLE_PRIMARY:
            return _fail(
                "primary is this room's parent session — it cannot be registered as a member"
            )
        if _retired_row(conn, session_id):
            return _fail(
                "this session was retired from its room — start a new wave from the "
                "primary instead of registering members"
            )
        depth = _caller_depth(conn, session_id)
        if depth >= _bus.DEPTH_LIMIT:
            return _fail(
                "a leaf cannot register members — delegation depth is 2 "
                "(primary → peers → leaves)"
            )
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            if not session_id:
                return _fail("no session id — cannot open a swarm room")
            # A peer plans before the first child exists. The room is keyed by
            # the primary's session, which for a fresh wave is this caller.
            swarm = _bus.ensure_swarm(conn, session_id)
        kind_in = _bus.role_kind(role)
        if depth == 1:
            # A child of a peer is a leaf, whatever it was called: the lineage
            # decides the role, not the label someone typed.
            kind = _bus.ROLE_LEAF
        else:
            coord = _bus.coordinator_session(conn, swarm)
            if kind_in == _bus.ROLE_COORDINATOR:
                if coord or _bus.coordinator_pending(conn, swarm):
                    who = f" ({_short(coord)})" if coord else " (slot held)"
                    return _fail(f"a coordinator is already registered{who} — one per room")
                kind = _bus.ROLE_COORDINATOR
            elif kind_in == _bus.ROLE_LEAF:
                return _fail(
                    "the primary does not spawn leaves — register a specialist peer "
                    "and let it spawn its own helper"
                )
            elif kind_in == _bus.ROLE_SPECIALIST:
                kind = _bus.ROLE_SPECIALIST
            elif not coord and not _bus.coordinator_pending(conn, swarm):
                # The first lane the primary plans IS the coordinator: one member
                # has to own the plan and the close.
                kind = _bus.ROLE_COORDINATOR
            else:
                kind = _bus.ROLE_SPECIALIST
        lane = (args.get("name") or "").strip() or (role if not kind_in else kind)
        brief = args.get("brief") or ""
        slot = _bus.register_slot(conn, swarm, lane, goal, str(brief), kind)
        parent = _bus.parent_session_of(conn, swarm)
        bud = _bus.budget(conn, swarm)
        return _ok(
            swarm_id=swarm,
            **slot,
            you_are=kind,
            parent=parent if depth == 0 else session_id,
            budget=bud,
            delegate_context=_delegate_context(swarm, slot, kind, parent=session_id),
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
    """Roster + plan: state, subagent id, last-seen age, and who is only planned."""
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
                    "state": m.get("state") or _bus.STATE_ACTIVE,
                    "status": _member_status(m.get("status") or ""),
                    "status_raw": m.get("status") or "",
                    "subagent_id": m.get("subagent_id") or "",
                    "parent": m.get("parent_session") or None,
                    "depth": m.get("depth", 1),
                    "goal": m.get("goal") or "",
                    "unread": m.get("unread", 0),
                    "last_seen": _iso(m.get("last_seen_ts")),
                    "last_seen_s": m.get("last_seen_s"),
                    "last_seen_ts": m.get("last_seen_ts"),
                    "started_ts": m.get("started_ts"),
                    "stopped_ts": m.get("stopped_ts"),
                    "wakeable": bool(m.get("subagent_id"))
                    and (m.get("state") or "") != _bus.STATE_RETIRED,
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
            "active": len([m for m in members if m["state"] == _bus.STATE_ACTIVE]),
            "idle": len([m for m in members if m["state"] == _bus.STATE_IDLE]),
            "sleeping": len([m for m in members if m["state"] == _bus.STATE_SLEEPING]),
            "retired": len([m for m in members if m["state"] == _bus.STATE_RETIRED]),
            "done": len([m for m in members if m["status"] == "done"]),
            "departed": len([m for m in members if m["status"] == "departed"]),
            "pending": len(pending),
            "unread": sum(int(m.get("unread") or 0) for m in members),
        }
        # One list with the whole plan: real sessions carry their state, and a
        # slot that never got a child shows up as a pending member with no
        # session. ``members`` stays strictly joinable rows for the board.
        roster_view = members + [
            {
                "session": None,
                "child": None,
                "role": p["role"],
                "state": "pending",
                "status": "pending",
                "status_raw": "pending",
                "subagent_id": "",
                "parent": None,
                "depth": None,
                "goal": p["goal"],
                "unread": 0,
                "last_seen": None,
                "last_seen_s": None,
                "last_seen_ts": None,
                "started_ts": None,
                "stopped_ts": None,
                "wakeable": False,
                "summary": None,
                "slot_id": p["slot_id"],
            }
            for p in pending
        ]
        return _ok(
            swarm_id=swarm,
            viewer=_viewer_info(conn, swarm, session_id),
            budget=st.get("budget") or _bus.budget(conn, swarm),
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


# ── sleep / wake / retire: a finished peer is a kept slot, not a grave ──────


def _target_member(conn: Any, swarm: str, ref: str) -> dict:
    """Resolve a member for retire/wake, refusing the primary by name."""
    ref = (ref or "").strip()
    if not ref:
        raise ValueError("member is required (a lane name or a session id)")
    parent = _bus.parent_session_of(conn, swarm)
    if ref.lower() in PRIMARY_ALIASES or ref == parent:
        raise ValueError("the primary is the room's parent session — it cannot be woken or retired")
    hits = _matches(conn, swarm, ref)
    if not hits:
        names = ", ".join(
            f"{m.get('role') or _short(m['child_session'])}" for m in _bus.roster(conn, swarm)
        ) or "none"
        raise ValueError(f"no member matching {ref!r} in this swarm (members: {names})")
    if len(hits) > 1:
        raise ValueError(
            f"{ref!r} matches several members ("
            + ", ".join(_short(m["child_session"]) for m in hits)
            + ") — use a session id"
        )
    return hits[0]


def _label(m: dict) -> str:
    return (m.get("role") or "").strip() or _short(m["child_session"])


def swarm_retire(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """Release a member's slot for good (explicit retirement)."""
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session")
        member = _target_member(conn, swarm, args.get("member") or args.get("name") or "")
        if (member.get("state") or "") == _bus.STATE_RETIRED:
            return _ok(
                swarm_id=swarm,
                member=member["child_session"],
                label=_label(member),
                state=_bus.STATE_RETIRED,
                already=True,
                budget=_bus.budget(conn, swarm),
            )
        _bus.retire_member(conn, swarm, member["child_session"], args.get("reason") or "")
        _bus.finish_slot(conn, swarm, member["child_session"], "departed")
        role = (member.get("role") or "child").strip()
        _bus.post(
            conn,
            swarm,
            "primary",
            "primary",
            "progress",
            f"{role} retired",
            f"{role} was retired from the wave; its slot is free.",
            None,
            sender_session=session_id,
        )
        return _ok(
            swarm_id=swarm,
            member=member["child_session"],
            label=_label(member),
            state=_bus.STATE_RETIRED,
            budget=_bus.budget(conn, swarm),
        )
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("swarm_retire failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def swarm_wake(args: dict, session_id: str = "", task_id: str = "", **_: Any) -> str:
    """Return the exact delegate_task(continue) call that resumes a peer.

    It never spawns and never resumes anything itself: the plugin has no
    delegate tool, so it hands the caller the one call to make. A member with
    no recorded subagent id cannot be resumed — the answer says so plainly.
    """
    try:
        conn = _bus.connect(_db_path())
    except Exception as exc:
        return _fail(f"bus unavailable: {exc}")
    try:
        swarm = _resolve_swarm(conn, session_id)
        if not swarm:
            return _fail("no active swarm for this session")
        member = _target_member(conn, swarm, args.get("member") or args.get("name") or "")
        label = _label(member)
        if (member.get("state") or "") == _bus.STATE_RETIRED:
            return _fail(
                f"{label!r} is retired — its session is gone; ask the primary to spawn a "
                "replacement instead of waking it"
            )
        subagent_id = (member.get("child_subagent") or "").strip()
        if not subagent_id:
            return _fail(
                f"{label!r} has no subagent id on record (the host's subagent_start hook "
                "supplied none for it), so it cannot be resumed — spawn a fresh child"
            )
        message = (args.get("message") or "").strip() or (
            f"Swarm room {swarm}: you were woken. Call swarm_inbox, then continue your lane "
            f"and post task_done when it lands."
        )
        call = {
            "name": "delegate_task",
            "arguments": {
                "action": "continue",
                "subagent_id": subagent_id,
                "message": message[:1000],
            },
        }
        return _ok(
            swarm_id=swarm,
            member=member["child_session"],
            label=label,
            state=member.get("state") or _bus.STATE_ACTIVE,
            subagent_id=subagent_id,
            call=call,
            instruction=(
                f"delegate_task(action='continue', subagent_id='{subagent_id}', "
                f"message={message[:1000]!r})"
            ),
            note="Nothing was resumed here: make that call yourself, once.",
            budget=_bus.budget(conn, swarm),
        )
    except ValueError as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.warning("swarm_wake failed: %s", exc)
        return _fail("internal bus error")
    finally:
        try:
            conn.close()
        except Exception:
            pass
