"""The board's payload, in one place, with no transport attached.

This module is the whole read side of the desktop half: given an open bus
connection and a room, it answers the document the panel renders. It owns no
socket, mints no token, starts no thread and writes nothing — ``bus.status`` is
read-only by contract, so a board left open on a screen can never consume the
owner's mail.

Two callers share it, and that is the point: the gateway's plugin API serves it
over Hermes' own HTTP surface (`/api/plugins/hermes-swarm/state`), and the
tests read the same function directly. There is no second server to start,
nothing to configure, and no port file to find.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

# The store is a module, not a package: the plugin loads it as part of itself,
# and the dashboard API loads this file by path (it has no package to be part
# of). One key, so both doors get the same object — bus keeps process state.
BUS_MODULE_KEY = "hermes_swarm_bus_for_api"


def load_bus():
    """``bus.py`` beside this file, loaded once per process."""
    if BUS_MODULE_KEY in sys.modules:
        return sys.modules[BUS_MODULE_KEY]
    path = Path(__file__).resolve().parent / "bus.py"
    spec = importlib.util.spec_from_file_location(BUS_MODULE_KEY, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[BUS_MODULE_KEY] = module
    spec.loader.exec_module(module)
    return module


try:  # loaded as part of the plugin package
    from . import bus as _bus
except ImportError:  # loaded by path, by the dashboard API
    _bus = load_bus()

# Bumped when the payload's shape changes in a way a client must notice.
# ``tests/test_versions.py`` holds docs/BOARD-API.md to this number.
API_VERSION = 2
FEED_LIMIT = 200


def _short(session: str, n: int = 8) -> str:
    return session[-n:] if len(session) > n else session


def _gate_label(raw: Any) -> str:
    """A gate as a short label: ``artifact:result``, ``all:3``, ``verdict``."""
    if not raw:
        return ""
    try:
        spec = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except Exception:
        return "?"
    kind = str(spec.get("kind") or "")
    if kind == "artifact":
        return f"artifact:{spec.get('name') or 'result'}"
    if kind == "all":
        return "all:" + ",".join(str(x) for x in (spec.get("of") or []))
    return kind or "?"


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def resolve_room(conn: Any, swarm_ref: str = "", viewer: str = "") -> str | None:
    """Pick the room a request is about: explicit ref, else the viewer's own room.

    A request that names a room or a session is answered for that room only: an
    unknown ref, or a viewer that owns no room, is ``None`` — never a silent
    fall-through to whichever room happens to be newest. Without that rule a
    fresh chat that never started a swarm rendered somebody else's retired room
    (its agents, its notes) as if it were live.

    The newest-room default is only for a read that names no session at all —
    a bare browser page, which has no chat of its own.
    """
    if swarm_ref:
        return _bus.resolve_swarm_ref(conn, swarm_ref)
    if viewer:
        return _bus.swarm_of_child(conn, viewer, include_idle=True) or _bus.latest_swarm_for_parent(
            conn, viewer
        )
    row = conn.execute("SELECT swarm_id FROM swarms ORDER BY created_ts DESC LIMIT 1").fetchone()
    return row["swarm_id"] if row else None


def state_payload(conn: Any, swarm: str, viewer: str = "", feed_limit: int = FEED_LIMIT) -> dict:
    """Everything the board renders, in one read-only pass."""
    st = _bus.status(conn, swarm, sweep_claims=False)  # read-only: never delete a row
    parent = st.get("parent_session") or swarm
    viewer = viewer or parent
    members = []
    for m in st["roster"]:
        sid = m["child_session"]
        members.append(
            {
                "session": sid,
                "child": _short(sid),
                "role": m.get("role") or "child",
                "name": m.get("role") or _short(sid),
                "kind": m.get("role_kind") or "",
                "status": _bus.member_status(m.get("status") or ""),
                "status_raw": m.get("status") or "",
                "state": m.get("state") or m.get("status") or "",
                "parent_session": m.get("parent_session") or "",
                "goal": m.get("goal") or "",
                "unread": int(m.get("unread") or 0),
                "last_read": int(m.get("last_read") or 0),
                "last_seen_s": m.get("last_seen_s"),
                "last_seen_ts": m.get("last_seen_ts"),
                "started_ts": m.get("started_ts"),
                "stopped_ts": m.get("stopped_ts"),
                "summary": m.get("summary"),
                # Observed, not inferred: the child's own newest tool call.
                "last_tool": m.get("last_tool") or "",
                "quiet_s": m.get("quiet_s"),
                "stalled": bool(m.get("stalled")),
                "channels": m.get("channels") or "*",
            }
        )
    pending = [s for s in st["slots"] if s["status"] == "pending"]
    is_parent = viewer == parent
    viewer_role = "primary" if is_parent else "child"
    for m in members:
        if m["session"] == viewer:
            viewer_role = m["role"]
            break
    unread = st.get("unread") or {}
    steps = [
        {
            "id": s["slot_id"],
            "role": s["role"],
            "kind": s.get("kind") or "lane",
            "state": s["status"],
            "goal": s.get("goal") or "",
            "gate": _gate_label(s.get("gate")),
            "assignee": s.get("child_session") or "",
            "attempt": int(s.get("attempt") or 1),
            "depends_on": int(s.get("depends_on") or 0),
            "age_s": s.get("age_s"),
        }
        for s in _bus.slots(conn, swarm)
    ]
    escalations = _bus.escalation_list(conn, swarm, state="open")
    waiting = sum(1 for s in steps if s["state"] == "waiting")
    mine = sum(1 for e in escalations if e.get("holder") == viewer)
    return {
        "ok": True,
        "v": API_VERSION,
        "generated_at": now_iso(),
        "swarm": {
            "id": swarm,
            "short": _short(swarm),
            "parent": parent,
            "parent_short": _short(parent),
        },
        "viewer": {
            "session": viewer,
            "child": _short(viewer),
            "role": viewer_role,
            "is_primary": is_parent,
            "is_coordinator": viewer_role == "coordinator",
            "unread": int(unread.get(viewer, 0)),
            "last_read": int((st.get("cursors") or {}).get(viewer, 0)),
        },
        "status": {
            "members_active": st["members_active"],
            "members_total": st["members_total"],
            "members_pending": st.get("members_pending", 0),
            "head_seq": st.get("head_seq", 0),
            "message_count": st.get("message_count", 0),
            # A close is a statement someone made, not an inference: the board
            # shows it instead of guessing "done" from silence.
            "run_status": st.get("run_status") or "empty",
            "closed": bool(st.get("closed")),
            "closed_at": st.get("closed_at"),
            "closed_by": st.get("closed_by"),
            "stalled": list(st.get("stalled") or []),
            "threads": st.get("threads") or {"total": 0, "items": []},
        },
        "counts": {
            # notes_total survives the status cap; len(st["notes"]) is the window
            "messages": int(st.get("message_count") or 0),
            "members": int(st["members_total"]),
            "active": int(st["members_active"]),
            "pending": int(st.get("members_pending") or 0),
            "claims": len(st["claims"]),
            "notes": int(st.get("notes_total") or len(st["notes"])),
        },
        "members": members,
        "messages": _bus.messages_window(conn, swarm, feed_limit),
        "claims": st["claims"],
        "notes": st["notes"],
        "pending": [
            {
                "slot_id": s["slot_id"],
                "role": s["role"],
                "goal": s["goal"],
                "status": s["status"],
                "age_s": s.get("age_s"),
            }
            for s in pending
        ],
        "slots": st["slots"],
        "wave": _bus.set_wave(conn, swarm),
        "steps": steps,
        "escalations": escalations,
        "metrics": _bus.metrics(conn, swarm),
        # What needs a human, in one number, so the band can say it without a query.
        "awaiting": {
            "steps": waiting,
            "escalations": len(escalations),
            "mine": mine,
            "total": waiting + len(escalations),
        },
        "unread": unread,
        "head_seq": st.get("head_seq", 0),
    }


def stream_payload(conn: Any, room: str, head: int) -> dict:
    """Counts for one event frame — the same read-only pass ``state_payload`` uses.

    One source of truth: ``bus.status(..., sweep_claims=False)`` invents no
    second SQL, so a frame and the page can never quote different numbers, and
    the long-lived stream never opens a write transaction.
    """
    st = _bus.status(conn, room, sweep_claims=False)
    counts = {
        "messages": st.get("message_count", 0),
        "members": st["members_total"],
        "active": st["members_active"],
        "claims": len(st["claims"]),
        "notes": int(st.get("notes_total") or len(st["notes"])),
    }
    return {
        "ok": True,
        "v": API_VERSION,
        "generated_at": now_iso(),
        "swarm": {"id": room, "short": _short(room)},
        "head": head,
        "active": counts["active"],
        "members": counts["members"],
        "counts": counts,
    }


def refused(reason: str) -> dict:
    """A read the caller may not make: a refusal the UI can render, not an error dump."""
    return {
        "ok": False,
        "refused": True,
        "v": API_VERSION,
        "generated_at": now_iso(),
        "error": reason,
        "swarms": [],
    }


def no_room(viewer: str) -> dict:
    """This session has no room — an answer, not a transport error."""
    return {
        "ok": False,
        "v": API_VERSION,
        "generated_at": now_iso(),
        "error": (
            "no swarm room in this session yet" if viewer else "no swarm room in this profile yet"
        ),
        "swarms": [],
    }


def payload_for(
    conn: Any, swarm_ref: str = "", viewer: str = "", owner: bool = False
) -> tuple[dict, bool]:
    """``(payload, refused)`` for one read — scoped to the viewer, always.

    Naming a room does not open it: the viewer sees its own room, or a room it
    is the primary of when it says ``owner=1``. Otherwise ``/state?swarm=<other
    chat>`` would be a board of somebody else's wave.
    """
    room = resolve_room(conn, swarm_ref, viewer)
    if not room:
        return no_room(viewer), False
    if swarm_ref and viewer:
        own = _bus.swarm_of_child(conn, viewer, include_idle=True) or _bus.latest_swarm_for_parent(
            conn, viewer
        )
        if own != room and not (owner and _bus.parent_session_of(conn, room) == viewer):
            return refused(
                "that room is not yours: /state answers for the viewer's own room, or for a room "
                "the viewer is the primary of when owner=1"
            ), True
    return state_payload(conn, room, viewer), False
