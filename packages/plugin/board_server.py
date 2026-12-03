"""Loopback HTTP server for the desktop board — data plane only, no UI.

The desktop half embeds ``GET /canvas`` in a SandboxedFrame. This module owns
the socket and the JSON; the board's HTML is the other package's job (see the
TODO in ``CANVAS_HTML``). Everything is stdlib and binds ``127.0.0.1`` on a
random port; the chosen port and the ready-made URLs are written to
``board_server.json`` in this plugin's data dir so the embedding side can find
them without guessing.

Routes:

- ``GET /state``  — the board's whole world: swarm id/short/parent, viewer,
  counts, members (role/status/unread/last-seen), messages with ``seq``,
  claims, notes, pending spawn slots, per-session unread, head seq.
- ``GET /canvas`` — a minimal HTML shell with a fetch of /state and a TODO
  where the real board is mounted.
- ``GET /health`` — liveness + pid/port, no database read.

No token and no CORS: the boundary is "loopback only, random port", and the
``Host`` header must name loopback (a DNS-rebinding page cannot pass that).
Read-only by construction: nothing here advances a cursor or writes a row, so
a polling UI can never mark the owner's mail read.
"""

from __future__ import annotations

import json
import os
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

CANVAS_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>swarm board</title>
<style>
  body{margin:0;font:13px/1.45 system-ui,sans-serif;background:#101014;color:#e8e8ef}
  pre{padding:14px;white-space:pre-wrap;word-break:break-word}
</style>
</head>
<body>
<!-- TODO(board): mount the swarm board UI here. It reads GET /state as
     {v, generated_at, swarm, viewer, counts, members, messages[{seq,…}],
     claims, notes, pending, unread, head_seq}. This file is a placeholder that
     dumps that JSON so the embed can be proven end to end. -->
<pre id="dump">loading…</pre>
<script>
  fetch("/state" + (location.search || ""), {cache: "no-store"})
    .then(r => r.json())
    .then(s => { document.getElementById("dump").textContent = JSON.stringify(s, null, 2); })
    .catch(e => { document.getElementById("dump").textContent = "state unavailable: " + e; });
</script>
</body>
</html>
"""

_lock = Lock()
_server: ThreadingHTTPServer | None = None
_info: dict[str, Any] = {}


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
    st = _bus.status(conn, swarm)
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
    viewer_role = "coordinator" if is_parent else "child"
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
            "is_coordinator": is_parent,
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

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, "application/json; charset=utf-8", body)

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
            self._send(200, "text/html; charset=utf-8", CANVAS_HTML.encode("utf-8"))
            return
        self._json(404, {"ok": False, "error": "routes: /canvas, /state, /health"})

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
