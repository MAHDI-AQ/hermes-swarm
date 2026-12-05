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
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from fastapi import APIRouter

router = APIRouter()

STATE_FILENAME = "board_server.json"
DATA_DIRNAME = "swarm-bus"
TIMEOUT_S = 1.5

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


def _get(path: str, timeout: float = TIMEOUT_S) -> dict[str, Any]:
    """One loopback GET against the board server; a dict on both outcomes.

    The server mints a per-start token and refuses every route without it, so
    the token published beside the port is attached here (``?k=``): an
    unauthenticated proxy would be an open door to the board.
    """
    info = _published()
    if info is None:
        return {"ok": False, "error": _NOT_RUNNING}
    token = str(info.get("token") or "")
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

@router.get("/transcript")
def transcript(viewer: str = "", member: str = "", limit: int = 40, after: int = 0) -> dict:
    """One lane's actual conversation, read straight out of Hermes' own store.

    This is the difference between a board of messages and a swarm you can
    inspect: the child's session already exists — prompts, replies, tool calls,
    reasoning — inside ``state.db``. The plugin does not record any of it; it
    reads the rows Hermes wrote, read-only, and hands back a bounded window.

    Tool results are truncated hard on purpose: one `read_file` of a 4,000-line
    file is 130 KB, and a pane that pastes that is unreadable.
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
        room = _room_for(bus, viewer)
        if not room:
            return {"ok": False, "error": "no swarm room for this viewer"}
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
        rows = list(
            state.execute(
                "SELECT id, role, tool_name, content, tool_calls, timestamp FROM messages"
                " WHERE session_id=? AND id>? ORDER BY id DESC LIMIT ?",
                (member, int(after or 0), limit),
            )
        )
        items = []
        for mid, role, tool, content, calls, ts in reversed(rows):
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
            items.append({
                "id": int(mid),
                "role": str(role or ""),
                "tool": str(tool or ""),
                "text": text[:cap],
                "truncated": len(text) > cap,
                "ts": ts,
            })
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
            "items": items,
            "note": (
                "Read-only view of the session Hermes wrote. Tool results are cut at 600 "
                "chars; reasoning is not included."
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
