"""Event-driven WebSocket transport (``/ws``), slice patching, and lightweight revision tracking."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
import urllib.parse
from pathlib import Path
from typing import Any

from . import auth as _auth
from . import routes_read as _routes_read
from .auth import WebSocket, WebSocketDisconnect

_LANE_STREAM_EVENTS = frozenset({"reasoning.delta", "thinking.delta", "stream.delta", "tool.start", "tool.generating", "tool.complete", "stream.settled", "stream.clear"})
_WS_IGNORED_HUB_EVENTS = frozenset({"stream.delta", "reasoning.delta", "thinking.delta"})
_WS_RESYNC_DEBOUNCE_S = 0.5


def _hub_event_matches_viewer(
    ev: dict[str, Any],
    *,
    last_room: str,
    viewer_aliases: set[str],
    watched_aliases: set[str] | None = None,
    req_scope_id: str = "",
) -> bool:
    """Strictly match an EventHub item to this socket/SSE viewer or bound room."""
    ev_type = str(ev.get("type") or "").strip()
    ev_root = str(ev.get("root_swarm_id") or "").strip()
    ev_scope = str(ev.get("scope_id") or "").strip()
    ev_owner = str(ev.get("root_owner_session") or ev.get("owner_session") or "").strip()
    ev_sess = str(ev.get("session_id") or "").strip()
    scope_filter = (req_scope_id or "").strip()
    if (
        scope_filter
        and scope_filter.lower() != "all"
        and last_room
        and scope_filter != last_room
        and ev_scope
        and ev_scope != scope_filter
        and ev_scope != last_room
        and not ev_type.startswith("scope.")
    ):
        return False
    if last_room:
        if ev_root:
            return ev_root == last_room
        if ev_owner:
            return ev_owner in viewer_aliases
        if watched_aliases and ev_sess in watched_aliases:
            return True
        return bool(ev_sess and ev_sess in viewer_aliases)
    if ev_owner:
        return ev_owner in viewer_aliases
    return bool(ev_sess and ev_sess in viewer_aliases)


def _stat_sig(path: Path | None) -> tuple[int, int, int, int]:
    if path is None:
        return (0, 0, 0, 0)
    try:
        st = path.stat()
        wal = path.with_name(path.name + "-wal")
        wst = wal.stat() if wal.exists() else None
        return (
            int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))),
            int(st.st_size),
            int(getattr(wst, "st_mtime_ns", int(wst.st_mtime * 1e9))) if wst else 0,
            int(wst.st_size) if wst else 0,
        )
    except OSError:
        return (0, 0, 0, 0)


def _read_pragma_data_version(conn: sqlite3.Connection) -> int:
    try:
        row = conn.execute("PRAGMA data_version").fetchone()
        return int(row[0]) if row else 0
    except Exception:
        return 0


def _sidecar_dir_stat_sig(bus_dir: Path | None) -> tuple[Any, ...]:
    """Stat signature covering legacy ``live_state.json`` and all ``live_state.*.*.json`` shards."""
    if bus_dir is None:
        return ()
    entries: list[tuple[str, tuple[int, int, int, int]]] = []
    try:
        legacy = bus_dir / "live_state.json"
        if legacy.exists():
            entries.append(("live_state.json", _stat_sig(legacy)))
        shard_paths: list[Path] = []
        with os.scandir(bus_dir) as it:
            for entry in it:
                name = entry.name
                if name.startswith("live_state.") and name.endswith(".json") and name != "live_state.json":
                    shard_paths.append(Path(entry.path))
        shard_paths.sort(key=lambda p: p.name)
        for sp in shard_paths:
            entries.append((sp.name, _stat_sig(sp)))
    except OSError:
        return ()
    return tuple(entries)


def _lightweight_rev_sig(
    bus_path: Path | None,
    board: Any,
    room: str = "",
    *,
    state_path: Path | None = None,
) -> tuple[Any, ...]:
    hub, _ = _auth._event_hub(board)
    hub_rev = 0
    if hub is not None and callable(getattr(hub, "get_rev", None)):
        try:
            hub_rev = int(hub.get_rev(room) or 0)
        except Exception:
            hub_rev = 0
    live_rev = 0
    if hasattr(board, "get_live_rev"):
        try:
            live_rev = int(board.get_live_rev() or 0)
        except Exception:
            live_rev = 0
    bus_dir = bus_path.parent if bus_path is not None else None
    return (
        hub_rev,
        live_rev,
        _stat_sig(bus_path),
        _stat_sig(state_path),
        _sidecar_dir_stat_sig(bus_dir),
    )


def _hub_resubscribe(
    hub: Any,
    sub_id: str,
    sub_root: str | None,
    new_room: str,
    loop: asyncio.AbstractEventLoop,
    *,
    queue_maxsize: int = 256,
) -> tuple[str, str | None, asyncio.Queue[dict[str, Any]] | None]:
    """Re-bind an EventHub subscription to ``new_room`` if changed; returns ``(sub_id, sub_root, queue)``."""
    if hub is None or not new_room or sub_root == new_room or not callable(getattr(hub, "subscribe", None)):
        return sub_id, sub_root, None
    if sub_id and callable(getattr(hub, "unsubscribe", None)):
        try:
            hub.unsubscribe(sub_id)
        except Exception:
            pass
    new_id, new_q = hub.subscribe(root_swarm_id=new_room, loop=loop, queue_maxsize=queue_maxsize)
    return new_id, new_room, new_q


class _WsFatal(Exception):
    """Raised after a fatal protocol-error frame was sent; ends the socket cleanly."""


def _ws_origin_allowed(websocket: Any, *, host_authenticated: bool = False) -> bool:
    """Reject cross-site and opaque-origin handshakes unless the host vouched for the caller."""
    return _auth._origin_allowed(websocket, host_authenticated=host_authenticated)


def _budget_sig(bs: Any) -> Any:
    if not isinstance(bs, dict):
        return None
    lim = bs.get("limits") if isinstance(bs.get("limits"), dict) else {}
    return (
        bool(bs.get("unlimited")),
        bs.get("status"),
        bool(bs.get("budget_frozen") or bs.get("frozen")),
        bs.get("binding_limit"),
        bs.get("pct_used"),
        bs.get("freeze_reason"),
        bool(bs.get("reserve_locked")),
        bs.get("cost_status"),
        lim.get("max_tokens"),
        lim.get("max_uncached_tokens"),
        lim.get("max_cost_usd"),
        lim.get("max_wall_seconds"),
        lim.get("max_files_changed"),
    )


def _tele_signature(tele: dict[str, Any] | None) -> Any:
    if not isinstance(tele, dict) or not tele.get("ok"):
        return None
    t = tele.get("totals") or {}
    mem_sigs = []
    for m in tele.get("members") or []:
        mt = m.get("telemetry") or {}
        mem_cache = mt.get("cacheHitRate") if mt.get("cacheHitRate") is not None else m.get("cacheHitRate")
        mem_sigs.append(
            (
                m.get("session"),
                mt.get("calls"),
                mt.get("steps"),
                mt.get("tool_calls"),
                mt.get("proc"),
                mt.get("pure"),
                mt.get("cached"),
                mt.get("out"),
                mt.get("cost"),
                mt.get("cost_status"),
                round(float(mem_cache or 0.0), 4),
            )
        )
    return (
        t.get("calls"),
        t.get("steps"),
        t.get("tool_calls"),
        t.get("proc"),
        t.get("pure"),
        t.get("cached"),
        t.get("out"),
        t.get("cost"),
        tele.get("cost_status") or t.get("cost_status"),
        round(float(t.get("cacheHitRate") or 0.0), 4),
        _budget_sig(tele.get("budget_summary")),
        tuple(mem_sigs),
    )


def _extract_patch_data(st: dict[str, Any], changed_slices: list[str]) -> dict[str, Any]:
    data: dict[str, Any] = {}
    changed = set(changed_slices)

    def _copy_keys(keys: tuple[str, ...]) -> None:
        for k in keys:
            if k in st:
                data[k] = st[k]

    if "overview" in changed:
        _copy_keys(
            (
                "overview",
                "ui_prefs",
                "awaiting",
                "status",
                "counts",
                "metrics",
                "viewer",
                "root_swarm",
                "swarm",
            )
        )
    if "telemetry" in changed:
        _copy_keys(("live_rev", "counts", "metrics", "status", "active_scope"))
        ov = st.get("overview")
        if isinstance(ov, dict):
            ov_patch: dict[str, Any] = {}
            if "telemetry_summary" in ov:
                data["telemetry_summary"] = ov["telemetry_summary"]
                ov_patch["telemetry_summary"] = ov["telemetry_summary"]
            if "cache_hit_pct" in ov:
                data["cache_hit_pct"] = ov["cache_hit_pct"]
                ov_patch["cache_hit_pct"] = ov["cache_hit_pct"]
            if ov_patch and "overview" not in data:
                data["overview_patch"] = ov_patch
    if "steps" in changed:
        _copy_keys(("steps", "race_groups", "counts", "status", "active_scope", "metrics"))
    if "claims" in changed:
        _copy_keys(("claims", "claim_history", "counts"))
    if "artifacts" in changed:
        _copy_keys(("artifacts", "verdicts", "counts"))
    if "governance" in changed:
        _copy_keys(
            (
                "campaign",
                "domain_pack",
                "audit_chain_status",
                "pending_approvals",
                "merge_queue",
                "race_groups",
                "paused_pods",
                "playbook_stats",
                "awaiting",
                "status",
                "active_scope",
            )
        )
    if "scopes" in changed:
        _copy_keys(("scopes_tree", "active_scope", "tree_counts", "root_swarm", "swarm"))
    if "board" in changed:
        _copy_keys(
            (
                "messages",
                "board_has_older",
                "board_oldest_id",
                "board_total",
                "head_seq",
                "board_head_seq",
                "raw_head_seq",
                "watermark",
                "status",
                "counts",
            )
        )
    if "members" in changed:
        _copy_keys(("members", "overview", "ui_prefs", "live_rev", "status", "counts", "runtime_liveness"))
    elif "activity" in changed:
        _copy_keys(("members", "live_rev", "status", "counts"))
    if "graph" in changed and "graph" in st:
        data["graph"] = st["graph"]
    if "files" in changed and "files" in st:
        data["files"] = st["files"]
    if "blackboard" in changed and "blackboard" in st:
        data["blackboard"] = st["blackboard"]
    if "capacity" in changed:
        _copy_keys(("capacity",))
    if "brain" in changed:
        _copy_keys(("brain", "status"))
    if "workstreams" in changed:
        _copy_keys(("workstream_records", "counts"))
    if "reversibility" in changed:
        _copy_keys(("git_landed_sha", "review_receipt", "attention_zones"))
    if "interaction_mode" in changed:
        _copy_keys(("interaction_mode",))
    if "waiting_reason" in changed:
        _copy_keys(("status", "active_scope"))
        st_status = st.get("status")
        if isinstance(st_status, dict) and "waiting_reason" in st_status:
            data["waiting_reason"] = st_status["waiting_reason"]
        elif "waiting_reason" in st:
            data["waiting_reason"] = st["waiting_reason"]
        if isinstance(st_status, dict) and "pause_summary" in st_status:
            data["pause_summary"] = st_status["pause_summary"]
    if "budget" in changed:
        _copy_keys(("status", "active_scope"))
        st_status = st.get("status")
        if isinstance(st_status, dict) and "budget_summary" in st_status:
            data["budget_summary"] = st_status["budget_summary"]
    if "scope_metrics" in changed:
        _copy_keys(("status",))
        st_status = st.get("status")
        if isinstance(st_status, dict) and "scope_metrics" in st_status:
            data["scope_metrics"] = st_status["scope_metrics"]
        elif "scope_metrics" in st:
            data["scope_metrics"] = st["scope_metrics"]
    return data


def _ws_state_db_path() -> Path:
    fn = getattr(_routes_read, "_state_db_path", None)
    if callable(fn):
        try:
            return Path(fn())
        except Exception:
            pass
    return _auth._state_db()


def _ws_open_state() -> sqlite3.Connection | None:
    """Open host ``state.db`` via ``routes_read._open_state`` (honoring ``sdk_compat`` + ``file_safety``)."""
    state_path = _ws_state_db_path()
    if not state_path.exists():
        return None
    opener = getattr(_routes_read, "_open_state", None)
    try:
        if callable(opener):
            return opener()
        return _auth._open_state()
    except (sqlite3.Error, OSError):
        return None


def _ws_compute_bundle(
    board: Any,
    *,
    eff_viewer: str,
    root_ref: str,
    req_scope_id: str,
    watched_session: str,
    last_tx_head: int,
    include_tools: bool,
    viewer_aliases: tuple[str, ...] = (),
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None, set[str]]:
    aliases = viewer_aliases or ((eff_viewer,) if eff_viewer else ())
    bus_path, _, _ = _auth._resolve_viewer_db(aliases, swarm_ref=root_ref)
    if bus_path is None or not bus_path.exists():
        st = {
            "ok": False,
            "v": board.API_VERSION,
            "generated_at": board.now_iso(),
            "error": "no_room",
            "swarms": [],
        }
        return st, None, None, set()

    bus = None
    state_conn = None
    try:
        bus = _auth._open_ro(bus_path)
        state_conn = _ws_open_state()

        # API-02 residual: a requested scope must belong to the resolved room. Without this
        # guard ``payload_for`` silently painted the *root* board for an unknown/foreign
        # ?scope_id — the same wrong-scope rendering the HTTP routes answer with 404.
        # Enforce foreign swarm= refusal (403) before falling back to empty no_room.
        room_cand = board.resolve_room(
            bus, swarm_ref=root_ref, viewer=eff_viewer, viewer_aliases=aliases
        )
        if not room_cand and str(root_ref or "").strip():
            return (
                {
                    "ok": False,
                    "refused": True,
                    "v": board.API_VERSION,
                    "generated_at": board.now_iso(),
                    "error": "no swarm room for this viewer",
                    "error_code": "forbidden",
                    "http_status": 403,
                    "swarms": [],
                },
                None,
                None,
                set(),
            )
        scope_req = str(req_scope_id or "").strip()
        if scope_req and scope_req.lower() != "all":
            if room_cand:
                resolved_scope, scope_ok = _auth._scope_in_room(bus, str(room_cand), scope_req)
                if not scope_ok:
                    return (
                        {
                            "ok": False,
                            "v": board.API_VERSION,
                            "generated_at": board.now_iso(),
                            "error": _auth._redact_error_text(
                                f"scope {resolved_scope!r} does not belong to this swarm"
                            ),
                            "error_code": "scope_not_found",
                            "http_status": 404,
                            "swarms": [],
                        },
                        None,
                        None,
                        set(),
                    )

        st, _ = board.payload_for(
            bus,
            swarm_ref=root_ref,
            viewer=eff_viewer,
            scope_id=req_scope_id,
            owner=False,
            viewer_aliases=aliases,
        )
        root_id = str((st.get("root_swarm") or {}).get("id") or "")
        tele: dict[str, Any] | None = None
        lane: dict[str, Any] | None = None
        watched_aliases: set[str] = set()
        if st.get("ok") and root_id:
            tele = _routes_read._telemetry_for_conn(
                bus,
                state_conn,
                board,
                root_id=root_id,
                eff_viewer=eff_viewer,
                scope_id=req_scope_id,
            )
            w = (watched_session or "").strip()
            if w:
                watched_aliases.add(w)
                matched_member = None
                for m in st.get("members") or []:
                    if w in (m.get("session"), m.get("tip_session_id"), m.get("name")):
                        matched_member = m
                        break
                if matched_member:
                    for cand in (
                        matched_member.get("session"),
                        matched_member.get("tip_session_id"),
                    ):
                        if cand:
                            watched_aliases.add(str(cand))
                mem_lookup = (matched_member.get("session") if matched_member else "") or w
                tx_head = last_tx_head
                tx_items: list[dict[str, Any]] = []
                live_stream = _auth._live_stream_for_member(
                    board,
                    tuple(dict.fromkeys(s for s in (mem_lookup, *(watched_aliases)) if s)),
                    life=str((matched_member or {}).get("state") or ""),
                )
                if state_conn is not None:
                    tr = _routes_read._transcript_for_conn(
                        bus,
                        state_conn,
                        board,
                        root_id=root_id,
                        eff_viewer=eff_viewer,
                        member_id=mem_lookup,
                        scope_id="all",
                        limit=40 if last_tx_head <= 0 else 120,
                        after=max(0, int(last_tx_head or 0)),
                        include_tools=include_tools,
                        max_bytes=512_000,
                        viewer_aliases=aliases,
                    )
                    if tr.get("ok"):
                        tx_head = int(tr.get("head") or 0)
                        tx_items = list(tr.get("items") or [])
                        if live_stream is None:
                            live_stream = tr.get("live_stream")
                activity = (matched_member or {}).get("live_activity")
                sig = (
                    json.dumps(live_stream, sort_keys=True, default=str) if live_stream else "",
                    json.dumps(activity, sort_keys=True, default=str) if activity else "",
                    str((matched_member or {}).get("state") or ""),
                    str((matched_member or {}).get("activity_kind") or ""),
                    tx_head,
                )
                lane = {
                    "session_id": w,
                    "activity": activity,
                    "live_stream": live_stream,
                    "transcript_tail": tx_items,
                    "head": tx_head,
                    "sig": sig,
                }
        return st, tele, lane, watched_aliases
    except Exception as exc:
        return {"ok": False, "error": f"state read failed: {_auth._redact_error_text(exc)}"}, None, None, set()
    finally:
        _auth._close_quietly(bus, state_conn)


async def _ws_reader(websocket: WebSocket, cmd_q: asyncio.Queue[dict[str, Any] | None]) -> None:
    try:
        while True:
            raw = await websocket.receive_json()
            if isinstance(raw, dict):
                await cmd_q.put(raw)
    except (WebSocketDisconnect, asyncio.CancelledError):
        try:
            await cmd_q.put(None)
        except Exception:
            pass
    except Exception:
        try:
            await cmd_q.put(None)
        except Exception:
            pass


async def ws_events(
    websocket: WebSocket,
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    watched_session: str = "",
    stored_session: str = "",
):
    """Event-driven WebSocket stream (``hello`` / ``patch`` / ``lane_delta`` / ``heartbeat``)."""
    # API-03: an opaque/null origin is only admitted for a host-attested socket, and the
    # socket's identity is the host session - never a claimed ?viewer= or a forged header.
    host_attested = _auth._host_attested(websocket)
    if not _ws_origin_allowed(websocket, host_authenticated=host_attested):
        try:
            await websocket.close(code=1008)
        except Exception:
            pass
        return
    eff_viewer, aliases, err, _ = _auth._resolve_viewer_and_aliases(
        _auth._ws_auth_view(websocket), viewer, stored_session
    )
    await websocket.accept()
    if err:
        try:
            await websocket.send_json({"type": "error", "error": err})
            await websocket.close(code=1008)
        except Exception:
            pass
        return

    board = _auth._board_state()
    hub, _ = _auth._event_hub(board)
    loop = asyncio.get_running_loop()
    sub_id = ""
    sub_root = (swarm or "").strip() or None
    if hub is not None and callable(getattr(hub, "subscribe", None)):
        sub_id, hub_q = hub.subscribe(root_swarm_id=sub_root, loop=loop, queue_maxsize=512)
    else:
        hub_q = asyncio.Queue()
    cmd_q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    bound_aliases = tuple(aliases)
    bound_alias_set = set(bound_aliases)
    cur_viewer = eff_viewer
    cur_root = (swarm or "").strip()
    cur_scope = (scope_id or "").strip()
    cur_watched = (watched_session or "").strip()
    cur_include_tools = True

    last_sent_ok = False
    last_slices: dict[str, str] = {}
    last_tele_sig: Any = None
    last_room = ""
    last_tx_head = 0
    last_lane_sig: Any = None
    watched_aliases: set[str] = {cur_watched} if cur_watched else set()
    last_ping = time.monotonic()
    last_catchup = time.monotonic()
    last_resync_ts = 0.0
    resync_deferred = False
    last_ws_light_sig: tuple[Any, ...] | None = None
    last_ws_bus_path: Path | None = None

    def _sync_ws_hub_root(room_id: str) -> None:
        nonlocal sub_id, sub_root, hub_q, hub_wait
        sub_id, sub_root, new_q = _hub_resubscribe(hub, sub_id, sub_root, room_id, loop, queue_maxsize=512)
        if new_q is not None:
            hub_q = new_q
            if hub_wait is not None and not hub_wait.done():
                hub_wait.cancel()
                hub_wait = None

    def _refresh_ws_light_sig(room_id: str) -> None:
        nonlocal last_ws_bus_path, last_ws_light_sig
        bp, _, _ = _auth._resolve_viewer_db(bound_aliases, swarm_ref=cur_root)
        if bp is not None:
            last_ws_bus_path = bp
        sp = _ws_state_db_path()
        last_ws_light_sig = _lightweight_rev_sig(
            last_ws_bus_path,
            board,
            room_id,
            state_path=sp if sp.exists() else None,
        )

    async def _push_hello(reset_lane: bool = True) -> None:
        nonlocal last_sent_ok, last_slices, last_tele_sig, last_room, last_tx_head, last_lane_sig, watched_aliases, last_ping
        if reset_lane:
            last_tx_head = 0
            last_lane_sig = None
        st, tele, lane, lane_aliases = await asyncio.to_thread(
            _ws_compute_bundle,
            board,
            eff_viewer=cur_viewer,
            root_ref=cur_root,
            req_scope_id=cur_scope,
            watched_session=cur_watched,
            last_tx_head=last_tx_head,
            include_tools=cur_include_tools,
            viewer_aliases=bound_aliases,
        )
        if lane_aliases:
            watched_aliases = lane_aliases
        if not st.get("ok"):
            # A scope that is not in the room is a client error, not a transport hiccup:
            # answer the typed 404 frame the HTTP routes use and end the stream instead of
            # quietly rendering the root board.
            err_code = str(st.get("error_code") or "")
            if err_code in ("scope_not_found", "forbidden"):
                http_st = int(st.get("http_status") or (403 if err_code == "forbidden" else 404))
                await websocket.send_json(
                    {
                        "type": "error",
                        "error": str(st.get("error") or ("forbidden" if err_code == "forbidden" else "scope does not belong to this swarm")),
                        "error_code": err_code,
                        "http_status": http_st,
                    }
                )
                await websocket.close(code=1008)
                raise _WsFatal()
            await websocket.send_json({"type": "ready", "ok": False, "ts": time.time()})
            last_ping = time.monotonic()
            last_sent_ok = False
            last_slices = {}
            last_tele_sig = None
            last_room = ""
            _refresh_ws_light_sig("")
            return

        await websocket.send_json(
            {
                "type": "hello",
                "rev": st.get("rev", ""),
                "live_rev": st.get("live_rev", 0),
                "slice_revs": dict(st.get("slice_revs") or {}),
                "state": st,
                "telemetry": tele,
            }
        )
        last_ping = time.monotonic()
        last_sent_ok = True
        last_slices = dict(st.get("slice_revs") or {})
        last_tele_sig = _tele_signature(tele)
        last_room = str((st.get("root_swarm") or {}).get("id") or "")
        _sync_ws_hub_root(last_room)
        _refresh_ws_light_sig(last_room)
        if cur_watched and lane is not None:
            await websocket.send_json(
                {
                    "type": "lane_delta",
                    "session_id": lane["session_id"],
                    "activity": lane["activity"],
                    "live_stream": lane["live_stream"],
                    "transcript_tail": lane["transcript_tail"],
                    "head": lane["head"],
                }
            )
            last_tx_head = int(lane["head"])
            last_lane_sig = lane["sig"]

    recv_task = asyncio.create_task(_ws_reader(websocket, cmd_q))
    cmd_wait: asyncio.Task[Any] | None = None
    hub_wait: asyncio.Task[Any] | None = None

    try:
        await _push_hello(reset_lane=True)

        while True:
            if cmd_wait is None or cmd_wait.done():
                cmd_wait = asyncio.create_task(cmd_q.get())
            if hub_wait is None or hub_wait.done():
                hub_wait = asyncio.create_task(hub_q.get())
            cur_cmd_wait = cmd_wait
            cur_hub_wait = hub_wait
            assert cur_cmd_wait is not None and cur_hub_wait is not None

            now = time.monotonic()
            until_ping = max(0.05, float(_auth.WS_HEARTBEAT_S) - (now - last_ping))
            until_catchup = max(0.05, float(_auth.WS_CATCHUP_S) - (now - last_catchup))
            wait_s = min(until_ping, until_catchup)

            done, _ = await asyncio.wait(
                {cur_cmd_wait, cur_hub_wait},
                timeout=wait_s,
                return_when=asyncio.FIRST_COMPLETED,
            )

            force_hello = False
            force_lane = False
            saw_hub_event = False
            saw_lane_hub_ev = False

            if cur_cmd_wait in done:
                cmd = cur_cmd_wait.result()
                cmd_wait = None
                if cmd is None:
                    return
                if str(cmd.get("type") or "").lower() == "subscribe":
                    sub_v = str(cmd.get("viewer") or "").strip() if "viewer" in cmd else ""
                    sub_stored = str(cmd.get("stored_session") or "").strip() if "stored_session" in cmd else ""
                    if sub_v and sub_v not in bound_alias_set:
                        await websocket.send_json({"type": "error", "error": "cannot switch viewer on bound websocket"})
                        continue
                    if sub_stored and sub_stored not in bound_alias_set:
                        await websocket.send_json({"type": "error", "error": "cannot switch stored_session on bound websocket"})
                        continue
                    raw_root = cmd.get("root") if "root" in cmd else (cmd.get("swarm") if "swarm" in cmd else cur_root)
                    raw_scope = cmd.get("scope_id") if "scope_id" in cmd else cur_scope
                    raw_watched = cmd.get("watched_session") if "watched_session" in cmd else cur_watched
                    new_root = str(raw_root or "").strip()
                    new_scope = str(raw_scope or "").strip()
                    new_watched = str(raw_watched or "").strip()
                    new_inc = bool(cmd.get("include_tools", cur_include_tools))
                    if new_root != cur_root or new_scope != cur_scope:
                        cur_root = new_root
                        cur_scope = new_scope
                        force_hello = True
                    if new_watched != cur_watched or new_inc != cur_include_tools:
                        cur_watched = new_watched
                        cur_include_tools = new_inc
                        watched_aliases = {cur_watched} if cur_watched else set()
                        last_tx_head = 0
                        last_lane_sig = None
                        if cur_watched and not force_hello:
                            force_lane = True

            if cur_hub_wait in done:
                batch = [cur_hub_wait.result()]
                hub_wait = None
                saw_hub_event = True
                # Instant 0ms coalesce on first dynamic scope.opened; coalesce steady-state bursts
                coalesce_s = 0.0 if not last_sent_ok else float(_auth.WS_COALESCE_S)
                if coalesce_s > 0.0:
                    deadline = time.monotonic() + coalesce_s
                    while True:
                        while not hub_q.empty():
                            try:
                                batch.append(hub_q.get_nowait())
                            except asyncio.QueueEmpty:
                                break
                        rem = deadline - time.monotonic()
                        if rem <= 0 or not cmd_q.empty():
                            break
                        try:
                            nxt = await asyncio.wait_for(hub_q.get(), timeout=rem)
                            batch.append(nxt)
                        except asyncio.TimeoutError:
                            break
                else:
                    while not hub_q.empty():
                        try:
                            batch.append(hub_q.get_nowait())
                        except asyncio.QueueEmpty:
                            break

                relevant_any = False
                saw_resync_ev = False
                saw_critical_ev = False
                for ev in batch:
                    if not isinstance(ev, dict):
                        continue
                    ev_type = str(ev.get("type") or "")
                    if ev_type in _WS_IGNORED_HUB_EVENTS:
                        continue
                    if not _hub_event_matches_viewer(
                        ev,
                        last_room=last_room,
                        viewer_aliases=bound_alias_set,
                        watched_aliases=watched_aliases,
                    ):
                        continue
                    if ev.get("resync") is True:
                        saw_resync_ev = True
                    if ev_type.startswith(("scope.", "lifecycle.", "escalation.", "watchdog.", "board.")):
                        saw_critical_ev = True
                    relevant_any = True
                    if (
                        cur_watched
                        and ev_type in _LANE_STREAM_EVENTS
                        and (not ev.get("session_id") or ev.get("session_id") in watched_aliases)
                    ):
                        saw_lane_hub_ev = True
                # RACE-07 / CI5-10: never drop critical scope/lifecycle/escalation events inside resync debounce,
                # and mark resync_deferred so a debounced resync still triggers on the next catchup tick.
                if saw_resync_ev and not saw_critical_ev and not force_hello and not force_lane:
                    now_r = time.monotonic()
                    if (now_r - last_resync_ts) < _WS_RESYNC_DEBOUNCE_S:
                        relevant_any = False
                        resync_deferred = True
                    else:
                        last_resync_ts = now_r
                        resync_deferred = False
                elif saw_resync_ev:
                    last_resync_ts = time.monotonic()
                    resync_deferred = False
                if not relevant_any and not force_hello and not force_lane:
                    saw_hub_event = False

            if force_hello:
                await _push_hello(reset_lane=True)
                last_catchup = time.monotonic()
                resync_deferred = False
                continue

            now = time.monotonic()
            need_catchup = resync_deferred or (now - last_catchup) >= float(_auth.WS_CATCHUP_S)
            if resync_deferred and (now - last_resync_ts) >= _WS_RESYNC_DEBOUNCE_S:
                resync_deferred = False
                last_resync_ts = now
            elif resync_deferred:
                need_catchup = (now - last_catchup) >= float(_auth.WS_CATCHUP_S)
            if need_catchup and not saw_hub_event and not force_lane and last_sent_ok:
                sp = _ws_state_db_path()
                cur_ws_sig = _lightweight_rev_sig(
                    last_ws_bus_path,
                    board,
                    last_room,
                    state_path=sp if sp.exists() else None,
                )
                if last_ws_light_sig is not None and cur_ws_sig == last_ws_light_sig:
                    last_catchup = now
                    need_catchup = False
            if saw_hub_event or force_lane or need_catchup:
                last_catchup = now
                # RACE-07: capture lightweight sig BEFORE computing the bundle so concurrent writes during compute trigger next catchup.
                _refresh_ws_light_sig(last_room)
                st, tele, lane, lane_aliases = await asyncio.to_thread(
                    _ws_compute_bundle,
                    board,
                    eff_viewer=cur_viewer,
                    root_ref=cur_root,
                    req_scope_id=cur_scope,
                    watched_session=cur_watched,
                    last_tx_head=last_tx_head,
                    include_tools=cur_include_tools,
                    viewer_aliases=bound_aliases,
                )
                if lane_aliases:
                    watched_aliases = lane_aliases
                resolved_room = str((st.get("root_swarm") or {}).get("id") or last_room)
                _sync_ws_hub_root(resolved_room)
                if resolved_room != last_room:
                    last_room = resolved_room
                    _refresh_ws_light_sig(resolved_room)

                if st.get("ok"):
                    new_slices = dict(st.get("slice_revs") or {})
                    new_tele_sig = _tele_signature(tele)
                    if not last_sent_ok:
                        await websocket.send_json(
                            {
                                "type": "hello",
                                "rev": st.get("rev", ""),
                                "live_rev": st.get("live_rev", 0),
                                "slice_revs": new_slices,
                                "state": st,
                                "telemetry": tele,
                            }
                        )
                        last_sent_ok = True
                        last_slices = new_slices
                        last_tele_sig = new_tele_sig
                        last_room = str((st.get("root_swarm") or {}).get("id") or "")
                        last_ping = time.monotonic()
                    else:
                        changed_slices = [k for k, v in new_slices.items() if last_slices.get(k) != v]
                        tele_changed = new_tele_sig != last_tele_sig
                        if changed_slices or tele_changed:
                            patch_data = _extract_patch_data(st, changed_slices)
                            patch_msg: dict[str, Any] = {
                                "type": "patch",
                                "rev": st.get("rev", ""),
                                "live_rev": st.get("live_rev", 0),
                                "slice_revs": new_slices,
                                "changed_slices": changed_slices,
                                "data": patch_data,
                            }
                            if tele_changed:
                                patch_msg["telemetry"] = tele
                            await websocket.send_json(patch_msg)
                            last_slices = new_slices
                            last_tele_sig = new_tele_sig
                            last_room = str((st.get("root_swarm") or {}).get("id") or "")
                            last_ping = time.monotonic()

                    if cur_watched and lane is not None:
                        if force_lane or saw_lane_hub_ev or int(lane["head"]) > last_tx_head or lane["sig"] != last_lane_sig:
                            await websocket.send_json(
                                {
                                    "type": "lane_delta",
                                    "session_id": lane["session_id"],
                                    "activity": lane["activity"],
                                    "live_stream": lane["live_stream"],
                                    "transcript_tail": lane["transcript_tail"],
                                    "head": lane["head"],
                                }
                            )
                            last_tx_head = int(lane["head"])
                            last_lane_sig = lane["sig"]
                            last_ping = time.monotonic()
                elif last_sent_ok:
                    err_code = str(st.get("error_code") or st.get("error") or "no_room")
                    http_st = int(st.get("http_status") or (403 if err_code == "forbidden" else 200))
                    if err_code == "no_room":
                        await websocket.send_json({"type": "no_room", "ok": False, "error": "no_room"})
                    else:
                        await websocket.send_json(
                            {
                                "type": "error",
                                "ok": False,
                                "error": str(st.get("error") or err_code),
                                "error_code": err_code,
                                "http_status": http_st,
                            }
                        )
                    last_sent_ok = False
                    last_slices = {}
                    last_tele_sig = None
                    last_ping = time.monotonic()
                    if http_st == 403 or err_code == "forbidden":
                        try:
                            await websocket.close(code=1008)
                        except Exception:
                            pass
                        raise _WsFatal()

            now = time.monotonic()
            if (now - last_ping) >= float(_auth.WS_HEARTBEAT_S):
                await websocket.send_json({"type": "heartbeat", "ts": time.time()})
                last_ping = now
    except _WsFatal:
        return
    except (WebSocketDisconnect, asyncio.CancelledError):
        return
    except Exception as exc:
        _auth.logger.debug("ws_events terminated on error: %s", exc)
        try:
            await websocket.close()
        except Exception as close_exc:
            _auth.logger.debug("ws_events close failed: %s", close_exc)
    finally:
        for t in (recv_task, cmd_wait, hub_wait):
            if t is not None and not t.done():
                t.cancel()
        if sub_id and hub is not None and callable(getattr(hub, "unsubscribe", None)):
            try:
                hub.unsubscribe(sub_id)
            except Exception as unsub_exc:
                _auth.logger.debug("ws_events unsubscribe failed: %s", unsub_exc)
