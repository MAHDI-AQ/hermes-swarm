"""Loopback HTTP server for the desktop board.

This module owns the socket and the JSON; the page served at ``/canvas`` is
``packages/board/index.html`` (``HERMES_SWARM_BOARD_HTML`` overrides the path).
Everything is stdlib and binds ``127.0.0.1`` on a random port. The desktop half
does not embed that page: ``packages/desktop/plugin.js`` reads the proxied
``/state`` natively, and ``/canvas`` is a dev/browser surface only.

Security model — loopback is a reachability hint, not a boundary. Any web page
can scan ``127.0.0.1`` ports, so a random port alone authenticates nothing:

- every start mints a fresh token (``secrets.token_urlsafe``) and every route
  requires it as ``?k=<token>`` or ``X-Swarm-Token: <token>``; without it the
  answer is ``403``. The token lives in ``board_server.json`` and in the
  returned URLs, and dies with the process.
- no CORS headers are ever sent, not even for ``Origin: null``: a sandboxed
  frame on another site cannot read a response it is not allowed to see.
- ``/canvas`` is denied to framers (``X-Frame-Options: SAMEORIGIN`` and
  ``frame-ancestors 'self'``), so the page cannot be clickjacked into a
  cross-site frame.
- the ``Host`` header must name loopback exactly (no comma-joined list, no
  whitespace, no extra colon), which defeats DNS rebinding.

Routes:

- ``GET /state``  — the board's whole world: swarm id/short/parent, viewer,
  counts, members (role/state/unread/last-seen), messages with ``seq``,
  claims, notes, pending spawn slots, per-session unread, head seq.
- ``GET /canvas`` — the board page itself (one self-contained HTML document;
  it reads ``/state`` and listens on ``/events``, forwarding its own ``?k=``).
- ``GET /events`` — a minimal SSE signal: ``retry:``, a ``state`` frame with
  ``head``/``counts`` whenever the room's head seq moves, and a ``: ping``
  comment every 15 s. The page treats it as "something changed" and re-reads
  ``/state``; rows are never pushed whole.
- ``GET /health`` — liveness plus ``pid``/``port``/``started_at``/``version``,
  no database read. Consumers must compare ``pid`` with the file's publisher:
  a port file can outlive the process that wrote it.

Read-only by construction: nothing here advances a cursor or writes a row, so
a polling UI can never mark the owner's mail read.
"""

from __future__ import annotations

import json
import os
import secrets
import select
import socket
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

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
TOKEN_PARAM = "k"
TOKEN_HEADER = "X-Swarm-Token"

CANVAS_HTML_ENV = "HERMES_SWARM_BOARD_HTML"
SSE_RETRY_MS = 3000
SSE_TICK_S = 1.5
SSE_PING_S = 15.0
SSE_MAX_S = 1800.0

_lock = Lock()
_server: ThreadingHTTPServer | None = None
_info: dict[str, Any] = {}
_token = ""  # minted per start(); never reused, never written anywhere else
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
    """Publish the port file atomically: a reader never sees a half-written JSON.

    Write a sibling temp file, fsync it, then ``os.replace`` — the only rename a
    reader can observe is the complete document.
    """
    target = state_path()
    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(info, indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _remove_state_file(pid: int | None = None) -> None:
    """Remove the port file — only when this process published it.

    A stale file is advertised by whatever process wrote it; stopping this
    server must not delete a file another instance has since replaced.
    """
    target = state_path()
    if pid is not None:
        try:
            owner = int(json.loads(target.read_text(encoding="utf-8")).get("pid") or 0)
        except (OSError, ValueError, TypeError, AttributeError):
            owner = 0
        if owner and owner != int(pid):
            return
    try:
        target.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def _new_token() -> str:
    """A fresh per-start secret: 32 random bytes, URL-safe."""
    return secrets.token_urlsafe(32)


def _token_ok(supplied: str) -> bool:
    expected = _token
    supplied = (supplied or "").strip()
    if not expected or not supplied:
        return False
    return secrets.compare_digest(supplied, expected)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _short(session: str, n: int = 8) -> str:
    return session[-n:] if len(session) > n else session


# ── payload (shared with tests and any in-process caller) ────────────────────


def resolve_room(conn: Any, swarm_ref: str = "", viewer: str = "") -> str | None:
    """Pick the room a request is about: explicit ref, else the viewer's own room.

    A request that names a room or a session is answered for that room only: an
    unknown ref, or a viewer that owns no room, is ``None`` — never a silent
    fall-through to whichever room happens to be newest. Without that rule a
    fresh chat that never started a swarm rendered somebody else's retired room
    (its agents, its notes) as if it were live.

    The newest-room default is only for a read that names no session at all:
    the bare ``/canvas`` page, which has no chat of its own.
    """
    if swarm_ref:
        return _bus.resolve_swarm_ref(conn, swarm_ref)
    if viewer:
        return _bus.swarm_of_child(conn, viewer, include_idle=True) or _bus.latest_swarm_for_parent(
            conn, viewer
        )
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
        "unread": unread,
        "head_seq": st.get("head_seq", 0),
    }


def _stream_payload(conn: Any, room: str, head: int) -> dict:
    """Counts for one SSE frame — the same read-only pass ``/state`` uses.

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
        "generated_at": _now_iso(),
        "swarm": {"id": room, "short": _short(room)},
        "head": head,
        "active": counts["active"],
        "members": counts["members"],
        "counts": counts,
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
                # A scoped read that found nothing is this session's answer, not
                # the profile's: saying so keeps the pane honest and matches the
                # desktop's no-room state instead of looking like a transport error.
                "error": (
                    "no swarm room in this session yet"
                    if viewer
                    else "no swarm room in this profile yet"
                ),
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
    """Only a loopback ``Host`` is served — a rebinding page cannot send one.

    Parsed by ``partition``, not ``rsplit``: a header may carry only one
    ``name[:port]`` value. A comma- or whitespace-joined list
    (``127.0.0.1:51873, evil.com``), a second colon, or a non-numeric port is a
    smuggling attempt, not a loopback name, and is refused.
    """
    raw = handler.headers.get("Host") or ""
    host = raw.strip().lower()
    if not host or any(ch in host for ch in " \t\r\n,;"):
        return False
    if host.startswith("["):  # [::1] or [::1]:port
        name, _, rest = host.partition("]")
        if rest and not (rest.startswith(":") and rest[1:].isdigit()):
            return False
        return name + "]" in LOOPBACK_HOSTS
    name, sep, port = host.partition(":")
    if sep and not (port.isdigit() and 0 < int(port) < 65536):
        return False
    return name in LOOPBACK_HOSTS


class _Handler(BaseHTTPRequestHandler):
    server_version = "swarm-board/2"
    protocol_version = "HTTP/1.1"

    def _send(
        self,
        status: int,
        content_type: str,
        body: bytes,
        extra_headers: list[tuple[str, str]] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in extra_headers or []:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, "application/json; charset=utf-8", body)

    def _token_from_request(self, query: dict[str, list[str]]) -> str:
        return (query.get(TOKEN_PARAM) or [""])[0] or self.headers.get(TOKEN_HEADER) or ""

    def do_OPTIONS(self) -> None:  # noqa: N802 — no CORS, so no preflight is granted
        self.send_response(405)
        self.send_header("Allow", "GET, HEAD")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802 — http.server API
        if not _host_ok(self):
            self._json(403, {"ok": False, "error": "host not allowed"})
            return
        parsed = urlparse(self.path)
        route = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        if not _token_ok(self._token_from_request(query)):
            self._json(
                403,
                {
                    "ok": False,
                    "error": f"token required: ?{TOKEN_PARAM}=<token> or {TOKEN_HEADER}: <token>",
                },
            )
            return
        if route == "/state":
            try:
                self._json(200, _payload_for(query))
            except Exception as exc:  # never crash the server on one bad read
                self._json(500, {"ok": False, "error": f"state read failed: {exc}"})
            return
        if route == "/health":
            info = _info or {}
            self._json(
                200,
                {
                    "ok": True,
                    "pid": os.getpid(),
                    "port": info.get("port"),
                    "started_at": info.get("started_at"),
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
            # A dev/browser surface, never a frame: refuse to be framed by any
            # other origin (the desktop reads /state natively, not this page).
            self._send(
                200,
                "text/html; charset=utf-8",
                body,
                extra_headers=[
                    ("X-Frame-Options", "SAMEORIGIN"),
                    ("Content-Security-Policy", "frame-ancestors 'self'"),
                ],
            )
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


def _published_state() -> dict[str, Any] | None:
    """The state file as written by whichever process last started a board."""
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("port") else None


def _port_live(port: Any) -> bool:
    """True when something accepts a TCP connection on loopback at that port."""
    import socket

    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=0.4):
            return True
    except (OSError, TypeError, ValueError):
        return False


def start(port: int = 0, host: str = HOST, token: str = "") -> dict:
    """Bind a random loopback port, mint a token, serve, publish the port file.

    Idempotent: a second call returns the running server's info (and its token).
    The token is fresh per start unless one is passed (tests); it is the only
    thing that authorises a request, so it never survives the process.
    """
    global _server, _info, _token
    with _lock:
        if _server is not None:
            return {"ok": True, "already_running": True, **_info}
        # Another process may already be serving. Reuse it: a short-lived caller used to bind its own
        # port and overwrite the state file on the way out, leaving a live board unreachable.
        stale = _published_state()
        if stale and stale.get("pid") != os.getpid() and _port_live(stale.get("port")):
            return {"ok": True, "already_running": True, **stale}
        tok = (token or "").strip() or _new_token()
        try:
            httpd = ThreadingHTTPServer((host, int(port)), _Handler)
            httpd.daemon_threads = True
            bound = int(httpd.server_address[1])
            _token = tok  # before the first request can arrive
            thread = Thread(target=httpd.serve_forever, name="swarm-board-http", daemon=True)
            thread.start()
            _server = httpd
            base = f"http://{host}:{bound}"
            key = quote(tok, safe="")
            _info = {
                "ok": True,
                "host": host,
                "port": bound,
                "pid": os.getpid(),
                "token": tok,
                "base": base,
                "canvas_url": f"{base}/canvas?{TOKEN_PARAM}={key}",
                "state_url": f"{base}/state?{TOKEN_PARAM}={key}",
                "events_url": f"{base}/events?{TOKEN_PARAM}={key}",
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
    """Shut the server down and remove the port file this process published."""
    global _server, _info, _token
    with _lock:
        if _server is None:
            _remove_state_file(os.getpid())
            return {"ok": True, "stopped": False}
        try:
            _server.shutdown()
            _server.server_close()
        except Exception:
            pass
        _server, _info = None, {}
        _token = ""
        _remove_state_file(os.getpid())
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
    print(f"\nboard canvas: {started['canvas_url']}")
    print(f"state JSON:   {started['state_url']}")
    print(f"token header: {TOKEN_HEADER}: {started['token']}   (or keep ?{TOKEN_PARAM}= in the URL)")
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
