"""Loopback HTTP server for the desktop board.

The desktop half embeds ``GET /canvas`` in a SandboxedFrame. This module owns
the socket and the JSON; the page served at ``/canvas`` is
``packages/board/index.html`` (``HERMES_SWARM_BOARD_HTML`` overrides the path).
Everything is stdlib and binds ``127.0.0.1`` on a random port; the chosen port
and the ready-made URLs are written to ``board_server.json`` in this plugin's
data dir so the embedding side can find them without guessing.

Routes:

- ``GET /state``  — the board's whole world: swarm id/short/parent, viewer,
  counts, members (role/status/unread/last-seen), messages with ``seq``,
  claims, notes, pending spawn slots, per-session unread, head seq.
- ``GET /canvas`` — the board page itself (one self-contained HTML document;
  it reads ``/state`` and listens on ``/events``).
- ``GET /events`` — a minimal SSE signal: ``retry:``, a ``state`` frame with
  ``head``/``counts`` whenever the room's head seq moves, and a ``: ping``
  comment every 15 s. The page treats it as "something changed" and re-reads
  ``/state``; rows are never pushed whole.
- ``GET /health`` — liveness + pid/port, no database read.

No token and no CORS for named origins: the boundary is "loopback only, random
port", and the ``Host`` header must name loopback (a DNS-rebinding page cannot
pass that). An opaque origin (``Origin: null`` — what the host's sandboxed
frame sends, since it has no ``allow-same-origin``) is echoed back because the
frame's document origin is opaque even though the URL is this server's.
Read-only by construction: nothing here advances a cursor or writes a row, so
a polling UI can never mark the owner's mail read.
"""

from __future__ import annotations

import json
import os
import select
import socket
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread
from typing import Any
from urllib.parse import parse_qs, urlparse

if __package__:
    from . import bus as _bus
    from . import tools as _tools
else:  # `python packages/plugin/board_server.py --dev`
    import importlib.util
    import sys

    _pkg_dir = Path(__file__).resolve().parent
    _pkg_name = "hermes_swarm_plugin"
    _spec = importlib.util.spec_from_file_location(
        _pkg_name, _pkg_dir / "__init__.py", submodule_search_locations=[str(_pkg_dir)]
    )
    if _spec is None or _spec.loader is None:
        raise SystemExit("board_server: cannot load the plugin package")
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules.setdefault(_pkg_name, _mod)
    _spec.loader.exec_module(_mod)
    _bus = sys.modules[_pkg_name + ".bus"]
    _tools = sys.modules[_pkg_name + ".tools"]

HOST = "127.0.0.1"
STATE_FILENAME = "board_server.json"
FEED_LIMIT = 200
API_VERSION = 2
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]"})

CANVAS_HTML_ENV = "HERMES_SWARM_BOARD_HTML"
SSE_RETRY_MS = 3000
SSE_TICK_S = 1.5
SSE_PING_S = 15.0
SSE_MAX_S = 1800.0

_lock = Lock()
_server: ThreadingHTTPServer | None = None
_info: dict[str, Any] = {}
_html_cache: dict[str, Any] = {"key": None, "body": b""}


# ── the board document ───────────────────────────────────────────────────────


def board_html_candidates() -> list[Path]:
    """Every place ``index.html`` can live, most specific first.

    Repo layout is ``packages/plugin/board_server.py`` beside ``packages/board``;
    an install that copies only the plugin directory can carry ``board/`` inside
    it instead. ``HERMES_SWARM_BOARD_HTML`` wins over both.
    """
    here = Path(__file__).resolve()
    return [
        here.parent / "board" / "index.html",
        here.parent.parent / "board" / "index.html",
        here.parent.parent.parent / "board" / "index.html",
    ]


def board_html_path() -> Path | None:
    override = os.environ.get(CANVAS_HTML_ENV, "").strip()
    if override:
        path = Path(override)
        return path if path.is_file() else None
    for path in board_html_candidates():
        if path.is_file():
            return path
    return None


def board_html() -> bytes:
    """The board document, re-read when the file changes (mtime+size keyed)."""
    path = board_html_path()
    if path is None:
        raise FileNotFoundError(
            f"board page not found; set {CANVAS_HTML_ENV}. looked at: "
            + ", ".join(str(p) for p in board_html_candidates())
        )
    stat = path.stat()
    key = f"{path}:{stat.st_mtime_ns}:{stat.st_size}"
    with _lock:
        if _html_cache["key"] != key:
            _html_cache["body"] = path.read_bytes()
            _html_cache["key"] = key
        return _html_cache["body"]


# ── paths ────────────────────────────────────────────────────────────────────


def _data_dir() -> Path:
    path = Path(_tools._db_path()).parent
    path.mkdir(parents=True, exist_ok=True)
    return path


def state_path() -> Path:
    return _data_dir() / STATE_FILENAME


def _write_state_file(info: dict[str, Any]) -> None:
    target = state_path()
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(info, indent=2), encoding="utf-8")
    tmp.replace(target)


def _remove_state_file() -> None:
    try:
        state_path().unlink()
    except FileNotFoundError:
        pass
    except Exception:
        pass


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _short(session: str, n: int = 8) -> str:
    return session[-n:] if len(session) > n else session


# ── payload (shared with tests and any in-process caller) ────────────────────


def resolve_room(conn: Any, swarm_ref: str = "", viewer: str = "") -> str | None:
    """Pick the room a request is about: explicit ref, the viewer's room, else newest.

    An explicit ref that matches nothing is an error (None), never a silent
    fall-through to some other session's room.
    """
    if swarm_ref:
        return _bus.resolve_swarm_ref(conn, swarm_ref)
    if viewer:
        room = _bus.swarm_of_child(conn, viewer) or _bus.latest_swarm_for_parent(
            conn, viewer
        )
        if room:
            return room
    row = conn.execute(
        "SELECT swarm_id FROM swarms ORDER BY created_ts DESC LIMIT 1"
    ).fetchone()
    return row["swarm_id"] if row else None


def state_payload(
    conn: Any, swarm: str, viewer: str = "", feed_limit: int = FEED_LIMIT
) -> dict:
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
    return {
        "ok": True,
        "v": API_VERSION,
        "generated_at": _now_iso(),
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
        },
        "counts": {
            "messages": st.get("message_count", 0),
            "members": st["members_total"],
            "active": st["members_active"],
            "pending": len(pending),
            "claims": len(st["claims"]),
            "notes": len(st["notes"]),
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
        "unread": unread,
        "head_seq": st.get("head_seq", 0),
    }


def _stream_payload(conn: Any, room: str, head: int) -> dict:
    """Counts for one SSE frame — read-only, so the long-lived stream never
    holds a write transaction (``_bus.status`` sweeps claims, which writes)."""
    now = time.time()
    roster = _bus.roster(conn, room)
    active = len([m for m in roster if m.get("status") == "active"])
    claims = conn.execute(
        "SELECT COUNT(*) AS n FROM claims WHERE swarm_id=? AND expires_ts>?", (room, now)
    ).fetchone()["n"]
    notes = conn.execute(
        "SELECT COUNT(*) AS n FROM notes WHERE swarm_id=?", (room,)
    ).fetchone()["n"]
    return {
        "ok": True,
        "v": API_VERSION,
        "generated_at": _now_iso(),
        "swarm": {"id": room, "short": _short(room)},
        "head": head,
        "active": active,
        "members": len(roster),
        "counts": {
            "messages": _bus.message_count(conn, room),
            "members": len(roster),
            "active": active,
            "claims": int(claims),
            "notes": int(notes),
        },
    }


def _payload_for(query: dict[str, list[str]]) -> dict:
    swarm_ref = (query.get("swarm") or [""])[0].strip()
    viewer = (query.get("viewer") or [""])[0].strip()
    conn = _bus.connect(_tools._db_path())
    try:
        room = resolve_room(conn, swarm_ref, viewer)
        if not room:
            return {
                "ok": False,
                "v": API_VERSION,
                "generated_at": _now_iso(),
                "error": "no swarm room in this profile yet",
                "swarms": [],
            }
        return state_payload(conn, room, viewer)
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ── HTTP ─────────────────────────────────────────────────────────────────────


def _host_ok(handler: BaseHTTPRequestHandler) -> bool:
    """Only a loopback Host header is served — a rebinding page cannot send one."""
    host = (handler.headers.get("Host") or "").strip().lower()
    if not host:
        return False
    if host.startswith("["):  # [::1]:port
        name = host.split("]", 1)[0] + "]"
    elif ":" in host:
        name = host.rsplit(":", 1)[0]
    else:
        name = host
    return name in LOOPBACK_HOSTS


class _Handler(BaseHTTPRequestHandler):
    server_version = "swarm-board/2"
    protocol_version = "HTTP/1.1"

    def _cors(self) -> None:
        """Echo an opaque origin only. The host's SandboxedFrame has no
        ``allow-same-origin``, so its document origin is ``null`` even though it
        is loading this server's own URL; a named external origin gets nothing."""
        if (self.headers.get("Origin") or "").strip().lower() == "null":
            self.send_header("Access-Control-Allow-Origin", "null")
            self.send_header("Vary", "Origin")

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, "application/json; charset=utf-8", body)

    def do_OPTIONS(self) -> None:  # noqa: N802 — preflight for a same-URL frame
        if not _host_ok(self):
            self._json(403, {"ok": False, "error": "host not allowed"})
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Accept, Last-Event-ID")
        self.send_header("Access-Control-Max-Age", "600")
        self._cors()
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802 — http.server API
        if not _host_ok(self):
            self._json(403, {"ok": False, "error": "host not allowed"})
            return
        parsed = urlparse(self.path)
        route = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        if route == "/state":
            try:
                self._json(200, _payload_for(query))
            except Exception as exc:  # never crash the server on one bad read
                self._json(500, {"ok": False, "error": f"state read failed: {exc}"})
            return
        if route == "/health":
            self._json(
                200,
                {
                    "ok": True,
                    "pid": os.getpid(),
                    "port": (_info or {}).get("port"),
                    "version": API_VERSION,
                },
            )
            return
        if route == "/canvas":
            try:
                body = board_html()
            except FileNotFoundError as exc:
                self._send(500, "text/plain; charset=utf-8", f"{exc}\n".encode("utf-8"))
                return
            except OSError as exc:
                self._send(500, "text/plain; charset=utf-8", f"board page unreadable: {exc}\n".encode("utf-8"))
                return
            self._send(200, "text/html; charset=utf-8", body)
            return
        if route == "/events":
            self._events(query)
            return
        self._json(404, {"ok": False, "error": "routes: /canvas, /state, /events, /health"})

    # ── SSE: a change signal, never rows ─────────────────────────────────────

    def _events(self, query: dict[str, list[str]]) -> None:
        """``text/event-stream``: `retry`, a `state` frame per head-seq change,
        a `: ping` every 15 s. Closed by the client or after 30 minutes (the
        browser reconnects with its own `retry` policy)."""
        if self.command == "HEAD":
            self._json(200, {"ok": True, "stream": "/events", "retry_ms": SSE_RETRY_MS})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self._cors()
        self.end_headers()
        self.close_connection = True

        out = self.wfile

        def frame(event: str, data: dict, ident: int | None = None) -> None:
            chunk = ""
            if ident is not None:
                chunk += f"id: {ident}\n"
            chunk += f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
            out.write(chunk.encode("utf-8"))
            out.flush()

        swarm_ref = (query.get("swarm") or [""])[0].strip()
        viewer = (query.get("viewer") or [""])[0].strip()
        deadline = time.monotonic() + SSE_MAX_S
        last_ping = time.monotonic()
        head: int | None = None
        conn = None
        room: str | None = None
        try:
            out.write(f"retry: {SSE_RETRY_MS}\n\n".encode("utf-8"))
            out.flush()
            while time.monotonic() < deadline:
                payload = None
                try:
                    if conn is None:
                        conn = _bus.connect(_tools._db_path())
                        room = resolve_room(conn, swarm_ref, viewer)
                    current = _bus.head_seq(conn, room) if room else 0
                    if head is None or current != head:
                        head = current
                        if room:
                            payload = _stream_payload(conn, room, head)
                        else:
                            payload = {
                                "ok": False,
                                "v": API_VERSION,
                                "head": 0,
                                "error": "no swarm room in this profile yet",
                            }
                except Exception:
                    # A locked/busy store is not a broken stream: drop the
                    # connection, keep the client, retry on the next tick.
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass
                    conn, room = None, None
                if payload is not None:
                    try:
                        frame("state", payload, head)
                    except OSError:
                        return
                if time.monotonic() - last_ping >= SSE_PING_S:
                    try:
                        out.write(b": ping\n\n")
                        out.flush()
                    except OSError:
                        return
                    last_ping = time.monotonic()
                time.sleep(SSE_TICK_S)
                # A closed client is an EOF on the socket. Peeking it ends the
                # handler now instead of on the next failed write.
                try:
                    readable, _, _ = select.select([self.connection], [], [], 0)
                    if readable and not self.connection.recv(1, socket.MSG_PEEK):
                        return
                except (OSError, ValueError):
                    return
        except OSError:
            pass  # client went away mid-write
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def log_message(self, format: str, *args: Any) -> None:  # keep the host console quiet
        return


# ── lifecycle ────────────────────────────────────────────────────────────────


def start(port: int = 0, host: str = HOST) -> dict:
    """Bind a random loopback port, serve in a daemon thread, publish the port.

    Idempotent: a second call returns the running server's info.
    """
    global _server, _info
    with _lock:
        if _server is not None:
            return {"ok": True, "already_running": True, **_info}
        try:
            httpd = ThreadingHTTPServer((host, int(port)), _Handler)
            httpd.daemon_threads = True
            bound = int(httpd.server_address[1])
            thread = Thread(target=httpd.serve_forever, name="swarm-board-http", daemon=True)
            thread.start()
            _server = httpd
            base = f"http://{host}:{bound}"
            _info = {
                "ok": True,
                "host": host,
                "port": bound,
                "pid": os.getpid(),
                "base": base,
                "canvas_url": f"{base}/canvas",
                "state_url": f"{base}/state",
                "started_at": _now_iso(),
                "version": API_VERSION,
            }
            _write_state_file(_info)
            return dict(_info)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}


def ensure_started() -> dict:
    """Start if needed; never raises."""
    try:
        return start()
    except Exception as exc:  # pragma: no cover - start() already guards
        return {"ok": False, "error": str(exc)}


def info() -> dict:
    return dict(_info) if _server is not None else {}


def stop() -> dict:
    """Shut the server down and remove the published port file."""
    global _server, _info
    with _lock:
        if _server is None:
            _remove_state_file()
            return {"ok": True, "stopped": False}
        try:
            _server.shutdown()
            _server.server_close()
        except Exception:
            pass
        _server, _info = None, {}
        _remove_state_file()
        return {"ok": True, "stopped": True}


def main(argv: list[str] | None = None) -> int:
    """``python packages/plugin/board_server.py --dev`` — serve until Ctrl-C."""
    import argparse
    import time

    parser = argparse.ArgumentParser(description="Serve the swarm board state on loopback.")
    parser.add_argument("--dev", action="store_true", help="run in the foreground (browser work)")
    parser.add_argument("--port", type=int, default=0, help="0 = pick a random free port")
    args = parser.parse_args(argv)
    started = start(port=args.port)
    print(json.dumps(started, indent=2))
    if not started.get("ok"):
        return 1
    print(f"\nboard canvas: {started['canvas_url']}\nstate JSON:   {started['state_url']}")
    print("Ctrl-C to stop.")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
