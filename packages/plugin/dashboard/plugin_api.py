"""Dashboard API for the swarm board, mounted at ``/api/plugins/<name>``.

The desktop half never talks to the loopback board server directly: it calls
``ctx.rest('/canvas')`` for the frame URL and ``ctx.rest('/state')`` for the
status chip, and this module answers both from the port file the server
publishes (``board_server.json`` next to ``swarm_bus.db``). Nothing is started
here — a dashboard request must not open a socket; the plugin's own
``register()`` starts the board when ``board_server: true`` is configured.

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


@router.get("/canvas")
def canvas() -> dict:
    """The absolute loopback URL a SandboxedFrame may embed, or why there is none."""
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

    Without ``viewer`` the server falls back to the newest room in the profile —
    which is some other chat. The desktop half passes the focused session id.
    """
    path = f"/state?viewer={quote(viewer, safe='')}" if viewer else "/state"
    return _get(path)
