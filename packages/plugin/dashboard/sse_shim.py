"""Event-driven SSE invalidation shim (``/events``) over ``EVENT_HUB`` + lightweight revision signatures."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from . import auth as _auth
from . import ws_transport as _ws_transport
from .auth import Request, Response  # noqa: F401


def _sse_poll_snapshot(
    board: Any,
    ref: str,
    eff_viewer: str,
    viewer_aliases: tuple[str, ...] = (),
    req_scope_id: str = "",
) -> tuple[str | None, dict[str, Any] | None, str, Path | None]:
    aliases = viewer_aliases or ((eff_viewer,) if eff_viewer else ())
    bus_path, _, _ = _auth._resolve_viewer_db(aliases, swarm_ref=ref)
    if bus_path is None or not bus_path.exists():
        return None, None, "", None
    conn = None
    try:
        conn = _auth._open_ro(bus_path)
        _ = _ws_transport._read_pragma_data_version(conn)
        room = board.resolve_room(conn, ref, eff_viewer, viewer_aliases=aliases)
        if not room:
            return None, None, "", bus_path
        watermark = board.head_seq_for_root(conn, room)
        live_rev = board.get_live_rev() if hasattr(board, "get_live_rev") else 0
        payload = board.stream_payload(conn, room, watermark)
        if isinstance(payload, dict) and req_scope_id:
            payload["scope_id"] = req_scope_id
        return f"{watermark}:{live_rev}", payload, room, bus_path
    except Exception as exc:
        _auth.logger.debug("sse poll snapshot failed: %s", exc)
        return None, None, "", bus_path
    finally:
        _auth._close_quietly(conn)


async def events(
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    stored_session: str = "",
    request: Any = None,
):
    """Thin event-driven SSE invalidation shim over ``EVENT_HUB`` + lightweight rev signature."""
    eff_viewer, aliases, err, mismatch = _auth._resolve_viewer_and_aliases(request, viewer, stored_session)
    if err:
        if mismatch:
            try:
                from fastapi.responses import JSONResponse

                return JSONResponse({"ok": False, "error": err}, status_code=403)
            except Exception:
                pass
        return {"ok": False, "error": err}
    try:
        from fastapi.responses import StreamingResponse
    except Exception:  # pragma: no cover
        return {"ok": False, "error": "streaming is unavailable in this host: poll /state"}

    board = _auth._board_state()
    ref, req_scope = (swarm or "").strip(), (scope_id or "").strip()
    hub, _ = _auth._event_hub(board)
    alias_set = set(aliases)

    async def frames():
        last, last_room, last_bus_path, last_sig = None, ref, None, None
        last_ping, need_snap = time.monotonic(), True
        loop = asyncio.get_running_loop()
        sub_root: str | None = last_room or None
        sub_id, hub_q = (
            hub.subscribe(root_swarm_id=sub_root, loop=loop, queue_maxsize=256)
            if (hub is not None and callable(getattr(hub, "subscribe", None)))
            else ("", None)
        )
        yield f"retry: {_auth.SSE_RETRY_MS}\n\n"
        try:
            while True:
                if need_snap:
                    comp, payload, room_id, bp = await asyncio.to_thread(
                        _sse_poll_snapshot, board, ref, eff_viewer, aliases, req_scope
                    )
                    last_bus_path = bp or last_bus_path
                    if room_id:
                        last_room = room_id
                        sub_id, sub_root, new_q = _ws_transport._hub_resubscribe(
                            hub, sub_id, sub_root, room_id, loop
                        )
                        if new_q is not None:
                            hub_q = new_q
                    last_sig = _ws_transport._lightweight_rev_sig(last_bus_path, board, last_room)
                    now = time.monotonic()
                    if payload is not None and comp != last:
                        last = comp
                        yield "event: state\ndata: " + json.dumps(payload) + "\n\n"
                        last_ping = now
                    elif now - last_ping >= _auth.SSE_PING_S:
                        yield ": ping\n\n"
                        last_ping = now
                    need_snap = False

                wait_s = max(0.5, float(_auth.SSE_PING_S) - (time.monotonic() - last_ping))
                if hub_q is not None:
                    try:
                        evs = [await asyncio.wait_for(hub_q.get(), timeout=wait_s)]
                        while not hub_q.empty():
                            try:
                                evs.append(hub_q.get_nowait())
                            except asyncio.QueueEmpty:
                                break
                        if not last_room or any(
                            _ws_transport._hub_event_matches_viewer(
                                e if isinstance(e, dict) else {},
                                last_room=last_room,
                                viewer_aliases=alias_set,
                                req_scope_id=req_scope,
                            )
                            for e in evs
                        ):
                            need_snap = True
                            continue
                    except asyncio.TimeoutError:
                        pass
                else:
                    await asyncio.sleep(wait_s)

                now = time.monotonic()
                if not last_room or _ws_transport._lightweight_rev_sig(last_bus_path, board, last_room) != last_sig:
                    need_snap = True
                elif now - last_ping >= _auth.SSE_PING_S:
                    yield ": ping\n\n"
                    last_ping = now
        except asyncio.CancelledError:
            return
        finally:
            if sub_id and hub is not None and callable(getattr(hub, "unsubscribe", None)):
                try:
                    hub.unsubscribe(sub_id)
                except Exception:
                    pass

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
