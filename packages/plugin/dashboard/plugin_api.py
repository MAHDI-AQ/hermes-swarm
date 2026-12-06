"""Dashboard API for the swarm board, mounted at ``/api/plugins/<name>``.

This *is* the board's server. It runs inside Hermes' gateway — already bound to
the profile, already authenticated, already the only place the desktop can
reach — and answers ``/state`` straight out of ``swarm_bus.db`` (read-only,
``?mode=ro``) through ``board_state.py``. ``/canvas`` serves the same board as
one HTML page from the same origin; ``/events`` is a server-sent signal that
fires when the room's head seq moves.

There is no second listener, no port file, no per-start token and no daemon to
reap, because none of that bought anything: a second loopback server handing the
same document to the same pane is one more thing to configure, secure and leak.

Stdlib plus ``fastapi.APIRouter``, which is the one thing the dashboard loader
requires of a plugin API file.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter

router = APIRouter()

DATA_DIRNAME = "swarm-bus"
CANVAS_PATH = "/canvas"
CANVAS_PAGE_PATH = "/canvas.html"
AUDIT_FILENAME = "audit.log"
SSE_RETRY_MS = 3000
SSE_TICK_S = 1.5
SSE_PING_S = 15.0
# A human writing to a lane is still an actor in a shared room: bounded, and
# every one of them leaves a line behind.
SAY_KINDS = ("steer", "directive", "question", "ack")
SAY_MAX_CHARS = 2000
SAY_PER_MINUTE = 30

def _data_dir() -> Path:
    home = os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")
    return Path(home) / "plugin-data" / DATA_DIRNAME


def _board_state():
    """``board_state.py`` beside this file: the board's payload, no transport.

    The board is not a server. This module is already running inside the
    gateway, which is an HTTP server bound to the profile and authenticated to
    it; a second loopback listener with its own token, port file and idle timer
    existed only to hand this same document to the pane. Reading the store here
    is the whole feature.
    """
    import importlib.util

    key = "hermes_swarm_board_state"
    if key in sys.modules:
        return sys.modules[key]
    path = Path(__file__).resolve().parent.parent / "board_state.py"
    spec = importlib.util.spec_from_file_location(key, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module


def _open_bus():
    """A read-only connection to the board's store."""
    import sqlite3

    path = _bus_db()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


_TELEMETRY_SQL_USAGE = """
SELECT session_id, model,
       COALESCE(SUM(input_tokens),0), COALESCE(SUM(cache_read_tokens),0),
       COALESCE(SUM(cache_write_tokens),0), COALESCE(SUM(output_tokens),0),
       COALESCE(SUM(reasoning_tokens),0), COALESCE(SUM(api_call_count),0),
       COALESCE(SUM(estimated_cost_usd),0.0),
       MIN(first_seen), MAX(last_seen)
FROM session_model_usage WHERE session_id IN ({marks}) GROUP BY session_id, model
"""


def _bus_db() -> Path:
    return _data_dir() / "swarm_bus.db"


def _state_db() -> Path:
    # plugin-data/swarm-bus -> up two levels is the Hermes home
    return _data_dir().parent.parent / "state.db"


def _room_for(bus, viewer: str) -> str:
    """The room this viewer owns, else the newest room for an unscoped read.

    A viewer that owns no room gets ``""``: the caller answers "no room for this
    viewer". Falling through to the newest room here would show a fresh chat
    somebody else's retired room — the exact leak the board server had.
    """
    if viewer:
        row = bus.execute("SELECT swarm_id FROM swarms WHERE swarm_id=? OR parent_session=?",
                          (viewer, viewer)).fetchone()
        return str(row[0]) if row else ""
    row = bus.execute("SELECT swarm_id FROM swarms ORDER BY created_ts DESC LIMIT 1").fetchone()
    return str(row[0]) if row else ""



def _room_of(bus, viewer: str) -> str:
    """The room a session takes part in — as its parent OR as a member.

    ``_room_for`` answers for owners only, which is right for /state. The
    transcript door needs the other case: a member that names its own room must
    reach the room and then be refused by name, not be told the room does not
    exist.
    """
    if not viewer:
        return ""
    row = bus.execute(
        "SELECT swarm_id FROM swarms WHERE swarm_id=? OR parent_session=?", (viewer, viewer)
    ).fetchone()
    if row:
        return str(row[0])
    row = bus.execute(
        "SELECT swarm_id FROM roster WHERE child_session=? ORDER BY started_ts DESC LIMIT 1",
        (viewer,),
    ).fetchone()
    return str(row[0]) if row else ""


def _member_telemetry(state, sessions: list[str]) -> dict:
    if not sessions:
        return {}
    marks = ",".join("?" * len(sessions))
    out: dict[str, dict] = {}
    for sid, model, pure, cached, cwrite, out_tok, reasoning, calls, cost, first, last in state.execute(
            _TELEMETRY_SQL_USAGE.format(marks=marks), sessions):
        proc = pure + cached + cwrite + out_tok
        hit = (cached / (pure + cached)) if (pure + cached) else 0.0
        span = max(0.0, float(last or 0) - float(first or 0))
        entry = out.setdefault(str(sid), {
            "session": sid, "models": [], "pure": 0, "cached": 0, "cacheWrite": 0,
            "out": 0, "reasoning": 0, "calls": 0, "cost": 0.0, "proc": 0,
            "first": first, "last": last,
        })
        entry["models"].append(model)
        entry["pure"] += int(pure)
        entry["cached"] += int(cached)
        entry["cacheWrite"] += int(cwrite)
        entry["out"] += int(out_tok)
        entry["reasoning"] += int(reasoning)
        entry["calls"] += int(calls)
        entry["cost"] += float(cost or 0.0)
        entry["proc"] += proc
        entry["first"] = min(x for x in (entry["first"], first) if x is not None)
        entry["last"] = max(x for x in (entry["last"], last) if x is not None)
    for entry in out.values():
        span = max(0.0, float(entry["last"] or 0) - float(entry["first"] or 0))
        denom = entry["pure"] + entry["cached"]
        entry["cacheHitRate"] = (entry["cached"] / denom) if denom else 0.0
        # mean throughput over the session span; the reference's turn-delta needs per-call
        # timestamps Hermes does not store, so this is labelled as a mean, not a live rate.
        entry["tpsMean"] = (entry["out"] / span) if span > 0 else 0.0
        entry["spanSeconds"] = span
    return out


@router.get("/telemetry")
def telemetry(viewer: str = "") -> dict:
    """Token economy for this room: processed / pure / cached / output, per member and swarm-wide.

    Source of truth is Hermes' own `session_model_usage` (the billable counters), joined to the bus
    roster by `child_session`. Context-window usage is NOT reported: Hermes does not store a per-call
    context size (`messages.token_count` is null throughout), so inventing one would be a lie.
    """
    import sqlite3

    bus_path, state_path = _bus_db(), _state_db()
    for path in (bus_path, state_path):
        if not path.exists():
            return {"ok": False, "error": f"telemetry unavailable: {path.name} not found"}

    try:
        bus = sqlite3.connect(f"file:{bus_path.as_posix()}?mode=ro", uri=True)
        state = sqlite3.connect(f"file:{state_path.as_posix()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"telemetry unavailable: {exc}"}

    try:
        room = _room_for(bus, viewer)
        if not room:
            return {"ok": False, "error": "no swarm room for this viewer"}
        rows = list(bus.execute(
            "SELECT role, child_session, status, state FROM roster WHERE swarm_id=?", (room,)))
        members = [
            {"role": str(r[0] or "agent"), "session": str(r[1] or ""),
             "status": str(r[2] or ""), "state": str(r[3] or "")}
            for r in rows
        ]
        sessions = [m["session"] for m in members if m["session"]]
        if viewer:
            sessions.append(viewer)
        tele = _member_telemetry(state, sorted(set(sessions)))

        swarm_totals = {"pure": 0, "cached": 0, "cacheWrite": 0, "out": 0,
                        "proc": 0, "calls": 0, "cost": 0.0}
        for m in members:
            t = tele.get(m["session"])
            m["telemetry"] = t
            if t:
                for key in ("pure", "cached", "cacheWrite", "out", "proc", "calls", "cost"):
                    swarm_totals[key] += t[key]
        primary = tele.get(viewer)
        if primary:
            for key in ("pure", "cached", "cacheWrite", "out", "proc", "calls", "cost"):
                swarm_totals[key] += primary[key]

        denom = swarm_totals["pure"] + swarm_totals["cached"]
        swarm_totals["cacheHitRate"] = (swarm_totals["cached"] / denom) if denom else 0.0
        return {
            "ok": True,
            "swarm_id": room,
            "totals": swarm_totals,
            "primary": primary,
            "members": members,
            "note": "context usage is not reported: Hermes stores no per-call context size",
        }
    finally:
        bus.close()
        state.close()


@router.get("/canvas")
def canvas(request: Any = None) -> dict:
    """Where the same board lives as one HTML page.

    The desktop answers ``ctx.rest('/canvas')`` with this and hands ``url`` to
    ``openExternal``. Built from the request's own base URL, so it is right
    behind any gateway port, profile prefix or tunnel — nothing to configure.
    """
    base = ""
    try:
        base = str(request.base_url).rstrip("/")
    except Exception:
        base = ""
    if not base:
        return {"ok": False, "url": None, "error": "cannot resolve this gateway's own URL"}
    return {
        "ok": True,
        "url": f"{base}{CANVAS_PAGE_PATH}",
        "state_url": f"{base}/state",
        "events_url": f"{base}/events",
        "version": _board_state().API_VERSION,
    }


@router.get("/canvas.html")
def canvas_page():
    """The board page itself: one self-contained document on this origin."""
    try:
        from fastapi.responses import HTMLResponse
    except Exception:  # pragma: no cover - a host without fastapi.responses
        return {"ok": False, "error": "this host cannot serve HTML: use the desktop panel"}
    return HTMLResponse(canvas_html(), headers={"Cache-Control": "no-store"})


def canvas_html() -> str:
    """The shipped page, read once per process."""
    global _canvas_cache
    if _canvas_cache:
        return _canvas_cache
    path = Path(__file__).resolve().parent.parent / "board" / "index.html"
    if not path.exists():  # packaged layouts keep the page beside the plugin
        path = Path(__file__).resolve().parent.parent.parent / "board" / "index.html"
    _canvas_cache = path.read_text(encoding="utf-8")
    return _canvas_cache


_canvas_cache = ""


@router.get("/state")
def state(viewer: str = "", swarm: str = "", owner: str = "") -> dict:
    """The board, read from the store in this process.

    Scoped to the asking session: without a viewer it answers for the newest
    room in the profile, which is only correct for a bare browser page. The
    desktop half always passes the focused session id, so a chat that never
    started a swarm gets "no room" instead of another chat's retired board.
    """
    board = _board_state()
    try:
        conn = _open_bus()
    except Exception as exc:
        return {"ok": False, "error": f"bus unavailable: {exc}"}
    try:
        payload, refused = board.payload_for(
            conn,
            swarm_ref=(swarm or "").strip(),
            viewer=(viewer or "").strip(),
            owner=(owner or "").strip().lower() in ("1", "true", "yes"),
        )
    except Exception as exc:
        return {"ok": False, "error": f"state read failed: {exc}"}
    finally:
        try:
            conn.close()
        except Exception:
            pass
    return payload


@router.get("/events")
def events(viewer: str = ""):
    """The board's change signal, straight from the store.

    One frame per change of the room's head seq. ``plugin.js`` opens one
    ``EventSource`` per window and re-reads ``/state`` when it fires; polling
    stays as the fallback for a host without ``EventSource``. Nothing is pushed
    whole: the frame carries counts, so the stream cannot become a second,
    staler copy of the board.
    """
    import time

    try:
        from fastapi.responses import StreamingResponse
    except Exception:  # pragma: no cover - a minimal host simply polls
        return {"ok": False, "error": "streaming is unavailable in this host: poll /state"}

    board = _board_state()

    def frames():
        import json as _json

        last = -1
        last_ping = 0.0
        yield f"retry: {SSE_RETRY_MS}\n\n"
        while True:
            payload = None
            try:
                conn = _open_bus()
            except Exception:
                conn = None
            if conn is not None:
                try:
                    room = board.resolve_room(conn, "", (viewer or "").strip())
                    if room:
                        head = int(
                            conn.execute(
                                "SELECT COALESCE(MAX(id),0) FROM messages WHERE swarm_id=?",
                                (room,),
                            ).fetchone()[0]
                        )
                        if head != last:
                            last = head
                            payload = board.stream_payload(conn, room, head)
                except Exception:
                    payload = None
                finally:
                    try:
                        conn.close()
                    except Exception:
                        pass
            now = time.monotonic()
            if payload is not None:
                yield "event: state\ndata: " + _json.dumps(payload) + "\n\n"
            elif now - last_ping >= SSE_PING_S:
                yield ": ping\n\n"
                last_ping = now
            time.sleep(SSE_TICK_S)

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


# ── the human's door: say something, release, retire, close ────────────────


def _bus_module():
    """The write half of the same store, loaded once for the whole process.

    ``board_state`` owns the loader so the reader and the writer cannot end up
    with two copies of the module (and therefore two event buffers).
    """
    return _board_state().load_bus()


def _audit(entry: dict) -> None:
    """One line per human action: who, what, to whom, when. Never raises."""
    try:
        folder = _data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        line = json.dumps({**entry, "ts": __import__("time").time()}, ensure_ascii=False)
        with open(folder / AUDIT_FILENAME, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


_SAY_SEEN: dict[str, list[float]] = {}


def _rate_ok(viewer: str) -> bool:
    import time as _time

    now = _time.time()
    window = [t for t in _SAY_SEEN.get(viewer, []) if now - t < 60.0]
    if len(window) >= SAY_PER_MINUTE:
        _SAY_SEEN[viewer] = window
        return False
    window.append(now)
    _SAY_SEEN[viewer] = window
    return True


def _owner_room(bus, viewer: str) -> tuple[str, str]:
    """``(room, "")`` when the viewer owns that room, else ``("", reason)``.

    The only door that writes into a room from outside it. A member may read its
    own room; only the primary it belongs to may speak as the primary.
    """
    if not viewer:
        return "", "viewer is required (the chat session id that owns the room)"
    row = bus.execute(
        "SELECT swarm_id, parent_session FROM swarms WHERE swarm_id=? OR parent_session=?"
        " ORDER BY created_ts DESC LIMIT 1",
        (viewer, viewer),
    ).fetchone()
    if row is None:
        # A member still resolves to its room, so the refusal names the rank
        # instead of pretending the room does not exist.
        row = bus.execute(
            "SELECT swarm_id FROM roster WHERE child_session=?"
            " ORDER BY started_ts DESC LIMIT 1",
            (viewer,),
        ).fetchone()
        if row is None:
            return "", "no swarm room for this viewer"
        return "", "only the room's primary session may act on it from here"
    room, parent = str(row[0]), str(row[1] or "")
    if viewer != parent:
        return "", "only the room's primary session may act on it from here"
    return room, ""


def _write_room(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Open the bus for one owner action and run it. Never raises."""
    viewer = str(payload.get("viewer") or "").strip()
    try:
        bus_mod = _bus_module()
    except Exception as exc:  # pragma: no cover - only if the file is missing
        return {"ok": False, "error": f"bus unavailable: {exc}"}
    import sqlite3

    try:
        conn = sqlite3.connect(str(_bus_db()))
        conn.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"bus unavailable: {exc}"}
    try:
        room, why = _owner_room(conn, viewer)
        if not room:
            return {"ok": False, "error": why}
        if action == "say":
            to = str(payload.get("to") or "").strip()
            kind = str(payload.get("kind") or "steer").strip().lower()
            body = str(payload.get("body") or "").strip()
            if kind not in SAY_KINDS:
                return {"ok": False, "error": f"kind must be one of: {', '.join(SAY_KINDS)}"}
            if not to:
                return {"ok": False, "error": "to is required (a lane name or session id)"}
            if not body:
                return {"ok": False, "error": "body is required"}
            if len(body) > SAY_MAX_CHARS:
                return {"ok": False, "error": f"body exceeds {SAY_MAX_CHARS} chars"}
            row = conn.execute(
                "SELECT child_session, role FROM roster WHERE swarm_id=?"
                " AND (lower(role)=lower(?) OR child_session=?) AND state!='retired'",
                (room, to, to),
            ).fetchone()
            if row is None:
                return {"ok": False, "error": f"no live lane matching {to!r} in this room"}
            if conn.execute("SELECT 1 FROM swarms WHERE swarm_id=? AND closed_ts IS NOT NULL", (room,)).fetchone():
                return {"ok": False, "error": "this wave is closed — a closed room takes no new mail"}
            if not _rate_ok(viewer):
                return {"ok": False, "error": f"slow down: {SAY_PER_MINUTE} messages a minute"}
            message_id = bus_mod.post(
                conn, room, "primary", bus_mod.ROLE_PRIMARY, kind,
                f"from the owner: {kind}", body, row["child_session"],
                sender_session=viewer,
            )
            _audit({"action": "say", "room": room, "viewer": viewer,
                    "to": row["child_session"], "kind": kind, "chars": len(body)})
            return {"ok": True, "message_id": message_id, "room": room,
                    "to": row["child_session"], "to_label": row["role"], "kind": kind}
        if action == "resolve":
            raw = payload.get("id")
            answer = str(payload.get("answer") or "").strip()
            if not str(raw or "").strip().isdigit():
                return {"ok": False, "error": "id is required (the escalation to answer)"}
            if not answer:
                return {"ok": False, "error": "answer is required"}
            if not _rate_ok(viewer):
                return {"ok": False, "error": f"slow down: {SAY_PER_MINUTE} actions a minute"}
            try:
                out = bus_mod.resolve_escalation(
                    conn, room, int(raw), by=viewer, answer=answer[:2000]
                )
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            _audit({"action": "resolve", "room": room, "viewer": viewer, "id": int(raw),
                    "chars": len(answer)})
            return {"ok": True, "room": room, "escalation": out}
        if action == "release":
            item = str(payload.get("item") or "").strip()
            if not item:
                return {"ok": False, "error": "item is required"}
            row = conn.execute(
                "SELECT holder FROM claims WHERE swarm_id=? AND item=?", (room, item)
            ).fetchone()
            if row is None:
                return {"ok": False, "error": f"{item!r} is not claimed"}
            out = bus_mod.release(conn, room, item, str(row["holder"]))
            _audit({"action": "release", "room": room, "viewer": viewer, "item": item,
                    "holder": row["holder"], "ok": bool(out.get("ok"))})
            return {"ok": bool(out.get("ok")), "item": item, "holder": row["holder"]}
        if action == "retire":
            member = str(payload.get("member") or "").strip()
            if not member:
                return {"ok": False, "error": "member is required"}
            row = conn.execute(
                "SELECT child_session, role FROM roster WHERE swarm_id=?"
                " AND (lower(role)=lower(?) OR child_session=? OR child_session LIKE ?)",
                (room, member, member, f"%{member}"),
            ).fetchone()
            if row is None:
                return {"ok": False, "error": f"no member matching {member!r}"}
            out = bus_mod.retire_member(
                conn, room, str(row["child_session"]),
                summary=str(payload.get("reason") or "retired by the owner"),
            )
            _audit({"action": "retire", "room": room, "viewer": viewer,
                    "member": row["child_session"], "ok": bool(out)})
            return {"ok": bool(out), "member": row["child_session"], "label": row["role"]}
        if action == "close":
            out = bus_mod.close_room(conn, room, "primary")
            gate = bus_mod.verdict_gate(conn, room)
            if not gate["ok"] and not payload.get("force"):
                return {"ok": False, "error": f"refused: {gate['reason']} (pass force to close unverified)"}
            digest = bus_mod.closure_digest(conn, room, "primary")
            _audit({"action": "close", "room": room, "viewer": viewer,
                    "verified": bool(gate["ok"]), "already": bool(out.get("already"))})
            return {"ok": True, "closed": True, "verified": bool(gate["ok"]),
                    "already": bool(out.get("already")), "digest": digest["text"]}
        return {"ok": False, "error": f"unknown action {action!r}"}
    except Exception as exc:
        return {"ok": False, "error": f"{action} failed: {exc}"}
    finally:
        try:
            conn.close()
        except Exception:
            pass


@router.post("/say")
def say(payload: dict) -> dict:
    """Speak into the room as its primary: the human's half of "steering is a message".

    Restricted to the room's parent session, rate-limited, and audited: an owner
    action is still an action in a shared room, and the lanes deserve to know it
    came from outside.
    """
    return _write_room("say", payload or {})


@router.post("/release")
def release_claim(payload: dict) -> dict:
    """Release a claim on the owner's behalf (a lane that died holding one)."""
    return _write_room("release", payload or {})


@router.post("/retire")
def retire(payload: dict) -> dict:
    """Retire a lane from the panel: the owner's version of hive_retire."""
    return _write_room("retire", payload or {})


@router.post("/resolve")
def resolve_escalation(payload: dict) -> dict:
    """Answer an escalation from the panel — the human's end of the ladder.

    Owner-only, like every other door that writes into a room. The answer goes
    to the lane that asked and its step leaves ``waiting``, so the ladder closes
    at the top instead of leaving a lane parked.
    """
    return _write_room("resolve", payload or {})


@router.post("/close")
def close_wave(payload: dict) -> dict:
    """Close the wave from the panel, with the same verdict gate as the tool."""
    return _write_room("close", payload or {})


@router.get("/transcript")
def transcript(
    viewer: str = "",
    member: str = "",
    limit: int = 40,
    after: int = 0,
    include_tools: bool = False,
    max_bytes: int = 120_000,
) -> dict:
    """One lane's actual conversation, read straight out of Hermes' own store.

    This is the difference between a board of messages and a swarm you can
    inspect: the child's session already exists — prompts, replies, tool calls —
    inside Hermes' ``state.db``. The plugin does not record any of it; it reads
    the rows Hermes wrote, read-only, and hands back a bounded window.

    Three limits, because a conversation is other people's context:

    - **owner only** — ``viewer`` must be the room's parent session. A member
      cannot read a sibling's conversation through the same door it uses to
      read the board.
    - **tool output is off by default** — ``include_tools=true`` opts in, and
      each tool result is cut at 600 chars: one ``read_file`` of a 4,000-line
      file is 130 KB.
    - **a hard total cap** — ``max_bytes`` bounds the whole answer, so the
      window is truncated by size as well as by count.
    """
    import sqlite3

    bus_path, state_path = _bus_db(), _state_db()
    for path in (bus_path, state_path):
        if not path.exists():
            return {"ok": False, "error": f"transcript unavailable: {path.name} not found"}
    if not member:
        return {"ok": False, "error": "member is required (a roster session id)"}

    try:
        bus = sqlite3.connect(f"file:{bus_path.as_posix()}?mode=ro", uri=True)
        state = sqlite3.connect(f"file:{state_path.as_posix()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"transcript unavailable: {exc}"}

    try:
        room = _room_of(bus, viewer)
        if not room:
            return {"ok": False, "error": "no swarm room for this viewer"}
        owner_row = bus.execute(
            "SELECT parent_session FROM swarms WHERE swarm_id=?", (room,)
        ).fetchone()
        owner = str(owner_row[0] or "") if owner_row else ""
        if not viewer or viewer != owner:
            return {
                "ok": False,
                "error": (
                    "owner only: a lane's conversation is readable by the room's primary "
                    "session, not by a member. Pass viewer=<the chat session that owns the room>."
                ),
                "source": "hermes state.db",
            }
        row = bus.execute(
            "SELECT child_session, role, role_kind, state, goal FROM roster"
            " WHERE swarm_id=? AND child_session=?",
            (room, member),
        ).fetchone()
        if row is None:
            return {"ok": False, "error": "that member is not in this room"}
        name, kind, life, goal = row[1], row[2], row[3], row[4] or ""
        model_row = state.execute(
            "SELECT model FROM sessions WHERE id=?", (member,)
        ).fetchone()
        model = str(model_row[0] or "") if model_row else ""
        limit = max(1, min(int(limit or 40), 120))
        budget = max(2000, min(int(max_bytes or 120_000), 400_000))
        rows = list(
            state.execute(
                "SELECT id, role, tool_name, content, tool_calls, timestamp FROM messages"
                " WHERE session_id=? AND id>? ORDER BY id DESC LIMIT ?",
                (member, int(after or 0), limit),
            )
        )
        items = []
        spent = 0
        truncated_by = ""
        for mid, role, tool, content, calls, ts in reversed(rows):
            if str(role or "") == "tool" and not include_tools:
                continue
            text = str(content or "")
            if not text and calls:
                # An assistant turn that only called tools carries the intent in
                # tool_calls, not in content — name them instead of showing blank.
                try:
                    names = [
                        str((c.get("function") or {}).get("name") or "")
                        for c in json.loads(calls) if isinstance(c, dict)
                    ]
                    text = " → ".join(n for n in names if n)
                except Exception:
                    text = ""
            cap = 600 if role == "tool" else 4000
            text = text[:cap]
            if spent + len(text) > budget:
                cut = max(0, budget - spent)
                if cut < 200:
                    truncated_by = "max_bytes"
                    break
                text = text[:cut]
                truncated_by = "max_bytes"
            spent += len(text.encode("utf-8"))
            items.append({
                "id": int(mid),
                "role": str(role or ""),
                "tool": str(tool or ""),
                "text": text,
                "truncated": len(str(content or "")) > len(text),
                "ts": ts,
            })
            if truncated_by:
                break
        head = int(state.execute(
            "SELECT COALESCE(MAX(id),0) FROM messages WHERE session_id=?", (member,)
        ).fetchone()[0])
        return {
            "ok": True,
            "swarm_id": room,
            "member": member,
            "name": name,
            "kind": kind,
            "state": life,
            "goal": goal,
            "model": model,
            "head": head,
            "count": len(items),
            "bytes": spent,
            "max_bytes": budget,
            "include_tools": bool(include_tools),
            "truncated": bool(truncated_by),
            "truncated_by": truncated_by,
            "items": items,
            "source": "hermes state.db",
            "note": (
                "Read-only view of the session Hermes wrote: this reads Hermes' own "
                "state.db, not a copy the plugin keeps. Tool results are off unless "
                "include_tools=true, cut at 600 chars, and the whole answer is capped "
                "at max_bytes."
            ),
        }
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"transcript unavailable: {exc}"}
    finally:
        try:
            bus.close()
            state.close()
        except Exception:
            pass
