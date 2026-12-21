"""Event-driven SSE invalidation shim (``/events``) over ``EVENT_HUB`` + lightweight revision signatures."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from . import auth as _auth
from . import ws_transport as _ws_transport

try:  # pragma: no cover - the host always ships FastAPI; the fallback keeps import safe
    from fastapi.responses import JSONResponse, StreamingResponse
except Exception:  # pragma: no cover
    JSONResponse = None  # type: ignore[assignment]
    StreamingResponse = None  # type: ignore[assignment]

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


def _json_failure(payload: dict[str, Any]) -> Any:
    """Return an HTTP failure body that carries ``error_code`` + ``http_status``.

    Every other route answers a refusal as ``{ok: false, error, error_code,
    http_status}`` at the matching transport status. ``/events`` is an
    ``EventSource`` target, so the failure must leave the stream contract loudly
    (a JSON body with a real status) instead of a 200 that a client reads as a
    successful connection.
    """
    status = int(payload.get("http_status") or 400)
    if JSONResponse is None:  # pragma: no cover - no FastAPI, nothing to build a response with
        return payload
    return JSONResponse(content=payload, status_code=status)


def _room_refusal(
    board: Any,
    eff_viewer: str,
    aliases: tuple[str, ...],
    swarm_ref: str,
    response: Any,
) -> dict[str, Any] | None:
    """Room auth identical to the JSON read routes: a named swarm must contain the viewer.

    ``resolve_room`` never falls back to another room when a ref is named, so an
    unknown/foreign ``?swarm=`` is a 403 ``forbidden`` (as on /state) instead of a
    retry-only stream. An empty ref keeps the documented "stream until this session
    has a room" bootstrap: no bus file is not a refusal.
    """
    ref = (swarm_ref or "").strip()
    if not ref:
        return None
    bus_path, _, _ = _auth._resolve_viewer_db(aliases, swarm_ref=ref)
    if bus_path is None or not bus_path.exists():
        return None
    conn = None
    try:
        conn = _auth._open_ro(bus_path)
        room = board.resolve_room(conn, ref, eff_viewer, viewer_aliases=aliases)
    except Exception as exc:
        return _auth._error_payload(
            "unavailable", f"bus unavailable: {_auth._redact_error_text(exc)}", response=response
        )
    finally:
        _auth._close_quietly(conn)
    if not room:
        return _auth._refused_payload(
            "forbidden",
            "viewer is not a member of the requested swarm",
            response=response,
            status=403,
            board=board,
        )
    return None


async def events(
    request: Request,
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    stored_session: str = "",
):
    """Thin event-driven SSE invalidation shim over ``EVENT_HUB`` + lightweight rev signature.

    The first parameter is the real ``Request`` so FastAPI injects it: host-attested
    state and ``X-Swarm-Viewer-Token`` are seen exactly as the JSON read routes see
    them. Refusals leave as typed JSON envelopes, never as an untyped 200/403 body.
    """
    board = _auth._board_state()
    resp = Response() if callable(Response) else None
    eff_viewer, aliases, err_payload = _auth._resolve_viewer_or_error(
        request, viewer, stored_session, resp, board=board
    )
    if err_payload is not None:
        return _json_failure(err_payload)
    refusal = _room_refusal(board, eff_viewer, aliases, swarm, resp)
    if refusal is not None:
        return _json_failure(refusal)
    if StreamingResponse is None:  # pragma: no cover
        return _json_failure(
            _auth._error_payload("unavailable", "streaming is unavailable in this host: poll /state")
        )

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
                        # S4B-03: even on blank chats (not last_room), filter hub events to this viewer
                        # so foreign room traffic never thrashes _sse_poll_snapshot across idle tabs.
                        if any(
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
                cur_sig = _ws_transport._lightweight_rev_sig(last_bus_path, board, last_room)
                if cur_sig != last_sig:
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
