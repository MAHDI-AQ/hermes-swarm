"""Dashboard API for the swarm board, mounted at ``/api/plugins/<name>``.

The desktop half never talks to the loopback board server directly: it calls
``ctx.rest('/canvas')`` for the frame URL and ``ctx.rest('/state')`` for the
status chip, and this module answers both from the port file the server
publishes (``board_server.json`` next to ``swarm_bus.db``). When no
live board answers, ``_ensure_board()`` starts a DETACHED one: ``register()`` runs in short-lived
agent processes, so a board started there dies with the turn and leaves the dashboard blank.

Stdlib only (``urllib``) plus ``fastapi.APIRouter``, which is the one thing the
dashboard loader requires of a plugin API file.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlparse
from urllib.request import Request, urlopen

from fastapi import APIRouter

router = APIRouter()

STATE_FILENAME = "board_server.json"
DATA_DIRNAME = "swarm-bus"
TIMEOUT_S = 1.5
AUDIT_FILENAME = "audit.log"
# A human writing to a lane is still an actor in a shared room: bounded, and
# every one of them leaves a line behind.
SAY_KINDS = ("steer", "directive", "question", "ack")
SAY_MAX_CHARS = 2000
SAY_PER_MINUTE = 30

_NOT_RUNNING = (
    "the swarm board server is not running: enable the plugin's board_server option "
    "(plugins.entries.<plugin>.board_server: true) and open a new chat, or run "
    "`python packages/plugin/board_server.py --dev` for browser work"
)


def _data_dir() -> Path:
    home = os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")
    return Path(home) / "plugin-data" / DATA_DIRNAME


def _published() -> dict[str, Any] | None:
    """The port file the board server wrote on start; None when it is not there."""
    try:
        data = json.loads((_data_dir() / STATE_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("port") else None


def _token_of(info: dict[str, Any]) -> str:
    """The per-start token, read out of the published URL.

    It is not stored as its own key: one copy of a secret is enough, and the URL
    a consumer has to forward anyway already carries it. An older running board
    may still publish ``token``, so that is read as a fallback.
    """
    raw = str(info.get("state_url") or info.get("canvas_url") or "")
    if raw:
        try:
            found = (parse_qs(urlparse(raw).query).get("k") or [""])[0]
            if found:
                return found
        except ValueError:
            pass
    return str(info.get("token") or "")


def _get(path: str, timeout: float = TIMEOUT_S) -> dict[str, Any]:
    """One loopback GET against the board server; a dict on both outcomes.

    The server mints a per-start token and refuses every route without it, so
    the token published beside the port is attached here (``?k=``): an
    unauthenticated proxy would be an open door to the board.
    """
    info = _published()
    if info is None:
        return {"ok": False, "error": _NOT_RUNNING}
    token = _token_of(info)
    url = f"http://127.0.0.1:{int(info['port'])}{path}"
    if token:
        url += ("&" if "?" in url else "?") + f"k={quote(token, safe='')}"
    req = Request(url, headers={"Accept": "application/json"})
    try:
        with urlopen(req, timeout=timeout) as resp:  # noqa: S310 — loopback only
            payload = json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        return {"ok": False, "error": f"board server returned HTTP {exc.code} for {path}"}
    except (URLError, OSError, ValueError) as exc:
        # A stale port file (server stopped, port reused) is the common case.
        return {"ok": False, "error": f"{_NOT_RUNNING} ({exc})"}
    if not isinstance(payload, dict):
        return {"ok": False, "error": f"board server returned a non-object for {path}"}
    return payload


def _board_alive() -> bool:
    return _get("/health", timeout=0.75).get("ok") is True


def _spawn_board() -> bool:
    """Start board_server.py as a detached process and wait for it to answer."""
    import subprocess
    import sys
    import time

    script = Path(__file__).resolve().parent.parent / "board_server.py"
    if not script.exists():
        return False
    flags = 0
    if os.name == "nt":
        flags = 0x00000008 | 0x08000000  # DETACHED_PROCESS | CREATE_NO_WINDOW
    subprocess.Popen(
        [sys.executable, str(script), "--dev"],
        cwd=str(script.parent),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )
    for _ in range(40):
        time.sleep(0.1)
        if _board_alive():
            return True
    return False


def _ensure_board() -> bool:
    """A live board, starting a detached one if the published port is a corpse."""
    if _board_alive():
        return True
    try:
        return _spawn_board()
    except Exception:
        return False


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
def canvas() -> dict:
    """The absolute loopback URL a SandboxedFrame may embed, or why there is none."""
    health = _get("/health", timeout=0.75)
    if health.get("ok") is not True and _ensure_board():
        health = _get("/health", timeout=0.75)
    info = _published()
    if not info or health.get("ok") is not True:
        return {"ok": False, "url": None, "error": health.get("error") or _NOT_RUNNING}
    return {
        "ok": True,
        "url": str(info.get("canvas_url") or f"http://127.0.0.1:{info['port']}/canvas"),
        "state_url": str(info.get("state_url") or f"http://127.0.0.1:{info['port']}/state"),
        "port": int(info["port"]),
        "pid": info.get("pid"),
        "version": info.get("version"),
    }


@router.get("/state")
def state(viewer: str = "") -> dict:
    """The board server's own /state, scoped to the asking session.

    Without ``viewer`` the server answers for the newest room in the profile,
    which is only correct for the bare canvas. The desktop half always passes
    the focused session id, so a chat that never started a swarm gets "no room"
    instead of another chat's retired board.
    """
    path = f"/state?viewer={quote(viewer, safe='')}" if viewer else "/state"
    out = _get(path)
    if out.get("ok") is not True and _ensure_board():
        out = _get(path)
    return out

@router.get("/events")
def events(viewer: str = ""):
    """The board's change signal, proxied for the renderer.

    ``plugin.js`` runs in the app, not in the sandboxed board frame, but a page's
    CSP still decides what it may connect to: loopback is not in it. So the
    stream is re-served from the plugin's own origin and the desktop opens one
    ``EventSource`` per window against this route. Every line the board sends is
    forwarded as-is (``retry:``, ``data:``, ``: ping``); the frame is never
    parsed here, which is why this cannot drift from the board's format.
    """
    info = _published()
    if info is None:
        return {"ok": False, "error": _NOT_RUNNING}
    try:
        from fastapi.responses import StreamingResponse
    except Exception:
        return {"ok": False, "error": "streaming is unavailable in this host: poll /state"}
    token = _token_of(info)
    path = "/events" + (f"?viewer={quote(viewer, safe='')}" if viewer else "")
    if token:
        path += ("&" if "?" in path else "?") + f"k={quote(token, safe='')}"
    url = f"http://127.0.0.1:{int(info['port'])}{path}"

    def piped():
        try:
            with urlopen(url, timeout=90) as resp:  # noqa: S310 — loopback only
                for raw in resp:
                    line = raw.decode("utf-8", "replace").rstrip("\r\n")
                    if line.startswith(("data:", "event:", "id:", ":", "retry:")) or not line:
                        yield (line + "\n") if line else "\n"
        except Exception:
            return

    return StreamingResponse(
        piped(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


# ── the human's door: say something, release, retire, close ────────────────


def _bus_module():
    """Load ``bus.py`` beside this file: the write half of the same store.

    The dashboard API is loaded by the host as a standalone module, so it
    cannot ``from .. import bus``. ``bus.py`` is stdlib-only and imports nothing
    from the package, which is what makes this safe.
    """
    import importlib.util

    key = "hermes_swarm_bus_for_api"
    if key in sys.modules:
        return sys.modules[key]
    path = Path(__file__).resolve().parent.parent / "bus.py"
    spec = importlib.util.spec_from_file_location(key, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module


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
