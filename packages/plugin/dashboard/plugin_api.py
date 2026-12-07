"""Dashboard API for the swarm board, mounted at ``/api/plugins/<name>``.

This *is* the board's server. It runs inside Hermes' gateway — already bound to
the profile, already authenticated, already the only place the desktop can
reach — and answers ``/state``, ``/events``, ``/telemetry``, ``/transcript``,
and ``/say`` straight out of ``swarm_bus.db`` (``?mode=ro`` + ``busy_timeout=5000``
on all reads) through ``board_state.py``.

Stdlib plus ``fastapi.APIRouter``, which is the one thing the dashboard loader
requires of a plugin API file.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import fastapi as _fastapi

APIRouter = _fastapi.APIRouter
Request = getattr(_fastapi, "Request", Any)
WebSocket = getattr(_fastapi, "WebSocket", Any)
WebSocketDisconnect = getattr(_fastapi, "WebSocketDisconnect", Exception)

router = APIRouter()

DATA_DIRNAME = "swarm-bus"
AUDIT_FILENAME = "audit.log"
SSE_RETRY_MS = 3000
SSE_TICK_S = 1.0
WS_ACTIVE_TICK_S = 0.4
WS_IDLE_TICK_S = 1.0
SSE_PING_S = 15.0
SAY_KINDS = ("steer", "info", "need_decision")
_SAY_LEGACY_KIND_MAP = {
    "directive": "steer",
    "question": "info",
    "ack": "info",
}
SAY_MAX_CHARS = 2000
SAY_PER_MINUTE = 30
_VIEWER_MAX_CHARS = 256


def _data_dir() -> Path:
    env = os.environ.get("HERMES_HOME", "").strip()
    if env:
        home = Path(env)
    elif os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        candidate = Path(local_app) / "hermes" if local_app else None
        home = candidate if (candidate is not None and candidate.exists()) else (Path.home() / ".hermes")
    else:
        home = Path.home() / ".hermes"
    return home / "plugin-data" / DATA_DIRNAME


def _bus_db() -> Path:
    return _data_dir() / "swarm_bus.db"


def _state_db() -> Path:
    return _data_dir().parent.parent / "state.db"


def _board_state():
    """``board_state.py`` beside this file: the board's payload, no transport."""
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


def _bus_module():
    """The write half of the same store, loaded once for the whole process."""
    return _board_state().load_bus()


def _loop_driver():
    """Return the live ``loop_driver.py`` module if loaded (or load it beside ``board_state.py``)."""
    import importlib.util

    target_path = (Path(__file__).resolve().parent.parent / "loop_driver.py").resolve()
    for mod in list(sys.modules.values()):
        if mod is None:
            continue
        mod_file = getattr(mod, "__file__", None)
        if not mod_file:
            continue
        try:
            if Path(mod_file).resolve() == target_path:
                return mod
        except Exception:
            continue
    key = "hermes_swarm_loop_driver_for_api"
    if key in sys.modules:
        return sys.modules[key]
    if not target_path.exists():
        return None
    spec = importlib.util.spec_from_file_location(key, target_path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(key, None)
        return None
    return module


def _open_ro(path: Path) -> sqlite3.Connection:
    """Open an existing SQLite DB read-only with ``PRAGMA busy_timeout=5000``."""
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _open_bus() -> sqlite3.Connection:
    return _open_ro(_bus_db())


def _open_state() -> sqlite3.Connection:
    return _open_ro(_state_db())


def _open_bus_rw() -> sqlite3.Connection:
    path = _bus_db()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _header_value(headers: Any, name: str) -> str:
    if headers is None:
        return ""
    try:
        val = headers.get(name)
        if val:
            return str(val).strip()
    except Exception:
        pass
    if isinstance(headers, dict):
        lower = name.lower()
        for k, v in headers.items():
            if str(k).lower() == lower and v:
                return str(v).strip()
    return ""


def _authenticated_session(request: Any) -> str:
    """Extract authenticated chat session id from Hermes request context/headers if present."""
    if request is None:
        return ""
    state = getattr(request, "state", None)
    if state is not None:
        for attr in ("session_id", "authenticated_session"):
            val = getattr(state, attr, None)
            if isinstance(val, str) and val.strip():
                return val.strip()
        native = getattr(state, "native_http_principal", None)
        if isinstance(native, dict):
            for key in ("session_id", "session"):
                val = native.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
        sess_obj = getattr(state, "session", None)
        if sess_obj is not None:
            sid = sess_obj.get("session_id") if isinstance(sess_obj, dict) else getattr(sess_obj, "session_id", None)
            if isinstance(sid, str) and sid.strip():
                return sid.strip()
    headers = getattr(request, "headers", None)
    for hdr in ("x-hermes-authenticated-session", "x-hermes-session-id", "x-session-id"):
        val = _header_value(headers, hdr)
        if val:
            return val
    return ""


def _resolve_viewer(request: Any, claimed_viewer: str) -> tuple[str, str, bool]:
    """Return ``(effective_viewer, error_reason, is_mismatch)``.

    Never trusts a spoofed ``?viewer=`` over an authenticated session from
    Hermes request context/headers, and rejects empty/malformed viewers.
    """
    claimed = str(claimed_viewer or "").strip()
    auth_session = _authenticated_session(request)

    if auth_session:
        if claimed and claimed != auth_session:
            return "", "viewer mismatch with authenticated session", True
        effective = auth_session
    else:
        effective = claimed

    if not effective:
        return "", "viewer is required", False
    if len(effective) > _VIEWER_MAX_CHARS or any(ord(ch) < 32 for ch in effective):
        return "", "invalid viewer identifier", True
    return effective, "", False


_TELEMETRY_SQL_USAGE = """
SELECT session_id, model,
       COALESCE(SUM(input_tokens),0), COALESCE(SUM(cache_read_tokens),0),
       COALESCE(SUM(cache_write_tokens),0), COALESCE(SUM(output_tokens),0),
       COALESCE(SUM(reasoning_tokens),0), COALESCE(SUM(api_call_count),0),
       COALESCE(SUM(estimated_cost_usd),0.0),
       MIN(first_seen), MAX(last_seen)
FROM session_model_usage WHERE session_id IN ({marks}) GROUP BY session_id, model
"""


def _member_telemetry(state: sqlite3.Connection, sessions: list[str]) -> dict[str, dict[str, Any]]:
    if not sessions:
        return {}
    marks = ",".join("?" * len(sessions))
    out: dict[str, dict[str, Any]] = {}
    try:
        rows = list(state.execute(_TELEMETRY_SQL_USAGE.format(marks=marks), sessions))
    except sqlite3.OperationalError:
        return {}
    for sid, model, pure, cached, cwrite, out_tok, reasoning, calls, cost, first, last in rows:
        proc = int(pure) + int(cached) + int(cwrite) + int(out_tok)
        entry = out.setdefault(
            str(sid),
            {
                "session": str(sid),
                "models": [],
                "pure": 0,
                "cached": 0,
                "cacheWrite": 0,
                "out": 0,
                "reasoning": 0,
                "calls": 0,
                "cost": 0.0,
                "proc": 0,
                "first": first,
                "last": last,
            },
        )
        if model and model not in entry["models"]:
            entry["models"].append(model)
        entry["pure"] += int(pure)
        entry["cached"] += int(cached)
        entry["cacheWrite"] += int(cwrite)
        entry["out"] += int(out_tok)
        entry["reasoning"] += int(reasoning)
        entry["calls"] += int(calls)
        entry["cost"] += float(cost or 0.0)
        entry["proc"] += proc
        if first is not None:
            entry["first"] = min(x for x in (entry["first"], first) if x is not None)
        if last is not None:
            entry["last"] = max(x for x in (entry["last"], last) if x is not None)
    for entry in out.values():
        span = max(0.0, float(entry["last"] or 0) - float(entry["first"] or 0))
        denom = entry["pure"] + entry["cached"]
        entry["cacheHitRate"] = (entry["cached"] / denom) if denom else 0.0
        entry["tpsMean"] = (entry["out"] / span) if span > 0 else 0.0
        entry["spanSeconds"] = span
    return out


def _empty_totals() -> dict[str, Any]:
    return {
        "pure": 0,
        "cached": 0,
        "cacheWrite": 0,
        "out": 0,
        "reasoning": 0,
        "proc": 0,
        "calls": 0,
        "cost": 0.0,
        "rateLimitErrors": 0,
        "cacheHitRate": 0.0,
    }


def _add_totals(dst: dict[str, Any], src: dict[str, Any]) -> None:
    for key in ("pure", "cached", "cacheWrite", "out", "reasoning", "proc", "calls", "cost", "rateLimitErrors"):
        dst[key] += src.get(key, 0) or 0
    denom = dst["pure"] + dst["cached"]
    dst["cacheHitRate"] = (dst["cached"] / denom) if denom else 0.0


def _read_live_telemetry() -> dict[str, Any]:
    """Read ``__init__.get_live_telemetry()`` from all loaded plugin instances in-process."""
    merged_scopes: dict[str, dict[str, Any]] = {}
    merged_sessions: dict[str, dict[str, Any]] = {}
    seen_stores: set[int] = set()
    for mod in list(sys.modules.values()):
        if mod is None:
            continue
        fn = getattr(mod, "get_live_telemetry", None)
        if not callable(fn) or not (
            getattr(mod, "PLUGIN_NAME", None) in ("hermes-swarm", "swarm-bus")
            or getattr(mod, "VERSION", None) is not None
        ):
            continue
        store = getattr(mod, "LIVE_TELEMETRY", None)
        if store is not None:
            if id(store) in seen_stores:
                continue
            seen_stores.add(id(store))
        try:
            res = fn()
        except Exception:
            continue
        if not isinstance(res, dict):
            continue
        scopes = res.get("scopes") or res.get("by_scope") or {}
        sessions = res.get("sessions") or res.get("by_session") or {}
        if isinstance(scopes, dict):
            for k, v in scopes.items():
                if isinstance(v, dict):
                    merged_scopes[str(k)] = v
        if isinstance(sessions, dict):
            for k, v in sessions.items():
                if isinstance(v, dict):
                    merged_sessions[str(k)] = v
    return {"scopes": merged_scopes, "sessions": merged_sessions}


@router.get("/telemetry")
def telemetry(viewer: str = "", scope_id: str = "", request: Request = None) -> dict[str, Any]:
    """Recursive per-``scope_id`` token & cost telemetry merging ``state.db`` and live hooks."""
    eff_viewer, err, _ = _resolve_viewer(request, viewer)
    if err:
        return {"ok": False, "error": err}

    bus_path, state_path = _bus_db(), _state_db()
    if not bus_path.exists():
        return {"ok": False, "error": f"telemetry unavailable: {bus_path.name} not found"}

    live_data = _read_live_telemetry()
    state = None
    try:
        bus = _open_bus()
        if state_path.exists():
            state = _open_state()
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"telemetry unavailable: {exc}"}

    try:
        board = _board_state()
        root_id = board.resolve_room(bus, "", eff_viewer)
        if not root_id:
            return {"ok": False, "error": "no swarm room for this viewer"}

        scope_rows = list(
            bus.execute(
                "SELECT scope_id, parent_scope_id, scope_path, depth, owner_session, tier, state "
                "FROM scopes WHERE root_swarm_id=? ORDER BY depth ASC, created_ts ASC",
                (root_id,),
            )
        )
        if not scope_rows:
            return {"ok": False, "error": "no swarm room for this viewer"}

        valid_scopes = {str(r["scope_id"]) for r in scope_rows}
        req_scope = (scope_id or "").strip()
        target_root = root_id if req_scope.lower() == "all" else (req_scope if req_scope in valid_scopes else root_id)

        children_map: dict[str, list[str]] = {sid: [] for sid in valid_scopes}
        owner_by_scope: dict[str, str] = {}
        for r in scope_rows:
            sid = str(r["scope_id"])
            owner_by_scope[sid] = str(r["owner_session"] or "")
            psid = r["parent_scope_id"]
            if psid and str(psid) in children_map:
                children_map[str(psid)].append(sid)

        def _subtree_ids(sid: str) -> list[str]:
            acc = [sid]
            for cid in children_map.get(sid, []):
                acc.extend(_subtree_ids(cid))
            return acc

        subtree = _subtree_ids(target_root)
        subtree_set = set(subtree)

        marks = ",".join("?" * len(subtree))
        roster_rows = list(
            bus.execute(
                f"SELECT scope_id, role_name, role_profile, child_session, state "
                f"FROM roster WHERE scope_id IN ({marks}) ORDER BY started_ts ASC",
                subtree,
            )
        )

        members: list[dict[str, Any]] = []
        sessions_by_scope: dict[str, set[str]] = {sid: set() for sid in subtree}
        all_sessions: set[str] = set()
        for r in roster_rows:
            sid = str(r["scope_id"])
            cs = str(r["child_session"] or "")
            if cs:
                sessions_by_scope.setdefault(sid, set()).add(cs)
                all_sessions.add(cs)
            members.append(
                {
                    "scope_id": sid,
                    "role": str(r["role_name"] or "agent"),
                    "role_profile": str(r["role_profile"] or ""),
                    "session": cs,
                    "state": str(r["state"] or ""),
                }
            )
        if eff_viewer:
            all_sessions.add(eff_viewer)

        tele = _member_telemetry(state, sorted(all_sessions)) if (state is not None and all_sessions) else {}

        # Merge live telemetry per session or per scope if loaded in-process
        raw_scopes = live_data.get("scopes") or live_data.get("by_scope")
        raw_sessions = live_data.get("sessions") or live_data.get("by_session")
        live_scopes = raw_scopes if isinstance(raw_scopes, dict) else {}
        live_sessions = raw_sessions if isinstance(raw_sessions, dict) else {}

        for m in members:
            sess = m["session"]
            t = dict(tele[sess]) if sess in tele else None
            ls = live_sessions.get(sess)
            if isinstance(ls, dict):
                if t is None:
                    t = {**_empty_totals(), "session": sess, "models": []}
                for k_dst, k_src in (
                    ("pure", "input_tokens"),
                    ("cached", "cache_read_tokens"),
                    ("cacheWrite", "cache_write_tokens"),
                    ("out", "output_tokens"),
                    ("reasoning", "reasoning_tokens"),
                    ("calls", "calls"),
                    ("cost", "cost_usd"),
                    ("rateLimitErrors", "rate_limit_errors"),
                ):
                    t[k_dst] = max(t.get(k_dst, 0), ls.get(k_src, ls.get(k_dst, 0)) or 0)
                t["proc"] = int(t["pure"]) + int(t["cached"]) + int(t["cacheWrite"]) + int(t["out"])
                denom = t["pure"] + t["cached"]
                t["cacheHitRate"] = (t["cached"] / denom) if denom else 0.0
            m["telemetry"] = t

        direct_by_scope: dict[str, dict[str, Any]] = {sid: _empty_totals() for sid in subtree}
        for m in members:
            if m["telemetry"]:
                _add_totals(direct_by_scope[m["scope_id"]], m["telemetry"])

        # Include live scope-level deltas if no session entry already captured them
        for sid in subtree:
            lsc = live_scopes.get(sid)
            if isinstance(lsc, dict):
                d = direct_by_scope[sid]
                for k_dst, k_src in (
                    ("pure", "input_tokens"),
                    ("cached", "cache_read_tokens"),
                    ("cacheWrite", "cache_write_tokens"),
                    ("out", "output_tokens"),
                    ("calls", "calls"),
                    ("cost", "cost_usd"),
                    ("rateLimitErrors", "rate_limit_errors"),
                ):
                    d[k_dst] = max(d[k_dst], lsc.get(k_src, lsc.get(k_dst, 0)) or 0)
                d["proc"] = int(d["pure"]) + int(d["cached"]) + int(d["cacheWrite"]) + int(d["out"])
                denom = d["pure"] + d["cached"]
                d["cacheHitRate"] = (d["cached"] / denom) if denom else 0.0

        recursive_by_scope: dict[str, dict[str, Any]] = {}

        def _rollup(sid: str) -> dict[str, Any]:
            if sid in recursive_by_scope:
                return recursive_by_scope[sid]
            tot = _empty_totals()
            _add_totals(tot, direct_by_scope.get(sid, {}))
            for cid in children_map.get(sid, []):
                if cid in subtree_set:
                    _add_totals(tot, _rollup(cid))
            recursive_by_scope[sid] = tot
            return tot

        _rollup(target_root)
        swarm_totals = dict(recursive_by_scope[target_root])

        primary = tele.get(eff_viewer)
        if primary and target_root == root_id and not any(m["session"] == eff_viewer for m in members):
            _add_totals(swarm_totals, primary)

        return {
            "ok": True,
            "swarm_id": root_id,
            "scope_id": target_root,
            "totals": swarm_totals,
            "scopes": recursive_by_scope,
            "primary": primary,
            "members": members,
            "note": "context usage is not reported: Hermes stores no per-call context size",
        }
    finally:
        try:
            bus.close()
        except Exception:
            pass
        if state is not None:
            try:
                state.close()
            except Exception:
                pass


@router.get("/state")
def state(
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    owner: str = "",
    request: Request = None,
) -> dict[str, Any]:
    """Read-only v7.0 board payload for the authenticated viewer's swarm and scope."""
    board = _board_state()
    eff_viewer, err, mismatch = _resolve_viewer(request, viewer)
    if err:
        return board.refused(err) if mismatch else board.no_room("")
    if not _bus_db().exists():
        return {
            "ok": False,
            "v": board.API_VERSION,
            "generated_at": board.now_iso(),
            "error": "no_room",
            "swarms": [],
        }

    try:
        conn = _open_bus()
    except Exception as exc:
        return {"ok": False, "error": f"bus unavailable: {exc}"}
    try:
        payload, _ = board.payload_for(
            conn,
            swarm_ref=(swarm or "").strip(),
            viewer=eff_viewer,
            scope_id=(scope_id or "").strip(),
            owner=(owner or "").strip().lower() in ("1", "true", "yes"),
        )
        return payload
    except Exception as exc:
        return {"ok": False, "error": f"state read failed: {exc}"}
    finally:
        try:
            conn.close()
        except Exception:
            pass


@router.get("/events")
def events(viewer: str = "", swarm: str = "", request: Request = None):
    """SSE change signal triggered by ``head_seq_for_root`` + ``live_rev``."""
    eff_viewer, err, _ = _resolve_viewer(request, viewer)
    if err:
        return {"ok": False, "error": err}

    try:
        from fastapi.responses import StreamingResponse
    except Exception:  # pragma: no cover - a minimal host simply polls
        return {"ok": False, "error": "streaming is unavailable in this host: poll /state"}

    board = _board_state()
    ref = (swarm or "").strip()

    def frames():
        last: Any = None
        last_ping = 0.0
        yield f"retry: {SSE_RETRY_MS}\n\n"
        while True:
            payload = None
            conn = None
            try:
                live_rev = board.get_live_rev() if hasattr(board, "get_live_rev") else 0
                conn = _open_bus()
                room = board.resolve_room(conn, ref, eff_viewer)
                if room:
                    watermark = board.head_seq_for_root(conn, room)
                    composite = f"{watermark}:{live_rev}"
                    if composite != last:
                        last = composite
                        payload = board.stream_payload(conn, room, watermark)
            except Exception:
                payload = None
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
            now = time.monotonic()
            if payload is not None:
                yield "event: state\ndata: " + json.dumps(payload) + "\n\n"
            elif now - last_ping >= SSE_PING_S:
                yield ": ping\n\n"
                last_ping = now
            time.sleep(SSE_TICK_S)

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.websocket("/ws")
async def ws_events(websocket: WebSocket, viewer: str = "", swarm: str = ""):
    """WebSocket push stream for Electron Desktop ``ctx.socket('/ws', ...)``."""
    eff_viewer, err, _ = _resolve_viewer(websocket, viewer)
    await websocket.accept()
    if err:
        try:
            await websocket.send_json({"type": "error", "error": err})
            await websocket.close(code=1008)
        except Exception:
            pass
        return

    board = _board_state()
    ref = (swarm or "").strip()
    last_composite: str | None = None
    last_ping = time.monotonic()

    try:
        while True:
            push_frame: dict[str, Any] | None = None
            tick_s = WS_IDLE_TICK_S
            conn = None
            try:
                live_rev = board.get_live_rev() if hasattr(board, "get_live_rev") else 0
                if _bus_db().exists():
                    conn = _open_bus()
                    room = board.resolve_room(conn, ref, eff_viewer)
                    if room:
                        watermark = board.head_seq_for_root(conn, room)
                        bseq_head = (
                            board.board_head_seq_for_root(conn, room)
                            if hasattr(board, "board_head_seq_for_root")
                            else 0
                        )
                        composite = f"{watermark}:{live_rev}"
                        if composite != last_composite:
                            last_composite = composite
                            sp = board.stream_payload(conn, room, watermark)
                            if int(sp.get("active") or 0) > 0:
                                tick_s = WS_ACTIVE_TICK_S
                            push_frame = {
                                "type": "state",
                                "rev": sp.get("rev") or f"{bseq_head}:{live_rev}:{watermark}",
                                "head_seq": sp.get("head_seq", bseq_head),
                                "live_rev": live_rev,
                                "watermark": watermark,
                                "active": sp.get("active", 0),
                                "counts": sp.get("counts", {}),
                            }
                        else:
                            act_row = conn.execute(
                                "SELECT 1 FROM roster r JOIN scopes s ON r.scope_id=s.scope_id "
                                "WHERE s.root_swarm_id=? AND r.state IN ('active','spawning') LIMIT 1",
                                (room,),
                            ).fetchone()
                            if act_row is not None:
                                tick_s = WS_ACTIVE_TICK_S
            except Exception:
                push_frame = None
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

            now = time.monotonic()
            if push_frame is not None:
                await websocket.send_json(push_frame)
                last_ping = now
            elif now - last_ping >= SSE_PING_S:
                await websocket.send_json({"type": "ping", "ts": time.time()})
                last_ping = now
            await asyncio.sleep(tick_s)
    except (WebSocketDisconnect, asyncio.CancelledError):
        return
    except Exception:
        try:
            await websocket.close()
        except Exception:
            pass


# ── the human's door: say something (strictly root owner only) ───────────────


def _audit(entry: dict[str, Any]) -> None:
    """One line per human action: who, what, to whom, when. Never raises."""
    try:
        folder = _data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        line = json.dumps({**entry, "ts": time.time()}, ensure_ascii=False)
        with open(folder / AUDIT_FILENAME, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


_SAY_SEEN: dict[str, list[float]] = {}


def _rate_ok(viewer: str) -> bool:
    now = time.time()
    window = [t for t in _SAY_SEEN.get(viewer, []) if now - t < 60.0]
    if len(window) >= SAY_PER_MINUTE:
        _SAY_SEEN[viewer] = window
        return False
    window.append(now)
    _SAY_SEEN[viewer] = window
    return True


def _write_say(payload: dict[str, Any], request: Any = None) -> dict[str, Any]:
    eff_viewer, err, _ = _resolve_viewer(request, str(payload.get("viewer") or ""))
    if err:
        return {"ok": False, "error": err}
    if not _bus_db().exists():
        return {"ok": False, "error": "no_room"}

    try:
        bus_mod = _bus_module()
    except Exception as exc:  # pragma: no cover
        return {"ok": False, "error": f"bus unavailable: {exc}"}

    try:
        conn = _open_bus_rw()
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"bus unavailable: {exc}"}

    try:
        board = _board_state()
        root_id = board.resolve_room(conn, "", eff_viewer)
        if not root_id:
            return {"ok": False, "error": "no swarm room for this viewer"}

        root_row = conn.execute(
            "SELECT scope_id, owner_session, state, closed_ts FROM scopes "
            "WHERE root_swarm_id=? AND depth=0 ORDER BY created_ts ASC LIMIT 1",
            (root_id,),
        ).fetchone()
        if root_row is None:
            root_row = conn.execute(
                "SELECT scope_id, owner_session, state, closed_ts FROM scopes WHERE scope_id=?",
                (root_id,),
            ).fetchone()
        root_owner = str(root_row["owner_session"] or "") if root_row else ""
        if not eff_viewer or eff_viewer != root_owner:
            return {"ok": False, "error": "only the root room's primary owner_session may post via /say"}

        req_scope = str(payload.get("scope_id") or "").strip()
        if req_scope.lower() == "all":
            req_scope = ""
        target_scope = root_id
        if req_scope:
            sc_row = conn.execute(
                "SELECT scope_id, state, closed_ts FROM scopes WHERE scope_id=? AND root_swarm_id=?",
                (req_scope, root_id),
            ).fetchone()
            if sc_row is None:
                return {"ok": False, "error": f"scope {req_scope!r} does not belong to this swarm"}
            target_scope = str(sc_row["scope_id"])
            if sc_row["state"] == "closed" or sc_row["closed_ts"] is not None:
                return {"ok": False, "error": "this scope is closed — a closed scope takes no new mail"}
        elif root_row and (root_row["state"] == "closed" or root_row["closed_ts"] is not None):
            return {"ok": False, "error": "this wave is closed — a closed room takes no new mail"}

        action = str(payload.get("action") or "say").strip().lower()
        if action not in ("say", "wake", "retire", "reply"):
            return {"ok": False, "error": "action must be one of: say, wake, retire, reply"}

        to = str(payload.get("to") or "").strip()
        raw_kind = str(payload.get("kind") or "steer").strip().lower()
        canonical_kind = _SAY_LEGACY_KIND_MAP.get(raw_kind, raw_kind)
        body = str(payload.get("body") or "").strip()
        wake_flag = True if action == "wake" else bool(payload.get("wake", True))
        reply_to_seq = payload.get("reply_to_seq")

        if not to:
            return {"ok": False, "error": "to is required (a role name or session id)"}
        if action != "retire":
            if canonical_kind not in SAY_KINDS:
                return {"ok": False, "error": f"kind must be one of: {', '.join(SAY_KINDS)}"}
            if not body:
                if action == "wake":
                    body = "Wake up and check unread board messages or your current assignment."
                else:
                    return {"ok": False, "error": "body is required"}
            if len(body) > SAY_MAX_CHARS:
                return {"ok": False, "error": f"body exceeds {SAY_MAX_CHARS} chars"}

        has_tip = any(str(r[1]) == "tip_session_id" for r in conn.execute("PRAGMA table_info(roster)").fetchall())
        tip_match = " OR (r.tip_session_id!='' AND r.tip_session_id=?)" if has_tip else ""
        tip_select = "r.tip_session_id" if has_tip else "'' AS tip_session_id"
        params: tuple[Any, ...] = (
            (root_id, target_scope, req_scope, to, to, to, target_scope)
            if has_tip
            else (root_id, target_scope, req_scope, to, to, target_scope)
        )
        row = conn.execute(
            f"SELECT r.child_session, r.role_name, r.scope_id, r.state, {tip_select} FROM roster r "
            f"JOIN scopes s ON r.scope_id=s.scope_id "
            f"WHERE s.root_swarm_id=? AND (r.scope_id=? OR ?='') "
            f"AND (lower(r.role_name)=lower(?) OR r.child_session=?{tip_match}) AND r.state!='retired' "
            f"ORDER BY (r.scope_id=?) DESC, r.started_ts DESC LIMIT 1",
            params,
        ).fetchone()
        if row is None:
            return {"ok": False, "error": f"no live lane matching {to!r} in this room"}

        if not _rate_ok(eff_viewer):
            return {"ok": False, "error": f"slow down: {SAY_PER_MINUTE} messages a minute"}

        target_session = str(row["child_session"])
        post_scope = str(row["scope_id"])
        target_label = str(row["role_name"] or "")
        prev_state = str(row["state"] or "active").lower()

        if action == "retire":
            if target_session == root_owner:
                return {"ok": False, "error": "cannot retire the primary root owner"}
            ld = _loop_driver()
            cancel_fn = getattr(ld, "cancel_active_runner", None) if ld is not None else None
            if callable(cancel_fn):
                try:
                    cancel_fn(post_scope, target_session, reason="retired_from_ui")
                except Exception:
                    pass
            retired_ok = bool(bus_mod.roster_retire(conn, post_scope, target_session, summary="retired by user", fail_waiting=False))
            claim_rel = getattr(bus_mod, "claim_release_all", None)
            if callable(claim_rel):
                try:
                    claim_rel(conn, post_scope, target_session)
                except Exception:
                    pass
            _audit(
                {
                    "action": "retire",
                    "room": root_id,
                    "scope_id": post_scope,
                    "viewer": eff_viewer,
                    "to": target_session,
                }
            )
            return {
                "ok": True,
                "swarm": root_id,
                "room": root_id,
                "scope_id": post_scope,
                "to": target_session,
                "to_label": target_label,
                "retired": retired_ok,
                "member_state": "retired",
            }

        message_id = bus_mod.post_msg(
            conn,
            post_scope,
            eff_viewer,
            "primary",
            canonical_kind,
            body,
            to_session=target_session,
        )

        resolved = False
        if reply_to_seq is not None and str(reply_to_seq).strip() != "":
            try:
                seq_int = int(reply_to_seq)
                has_bseq = any(str(r[1]) == "board_seq" for r in conn.execute("PRAGMA table_info(messages)").fetchall())
                if has_bseq:
                    msg_sc_row = conn.execute(
                        "SELECT m.id, m.scope_id FROM messages m JOIN scopes s ON m.scope_id=s.scope_id "
                        "WHERE s.root_swarm_id=? AND (m.board_seq=? OR m.id=?) "
                        "ORDER BY (m.board_seq=?) DESC LIMIT 1",
                        (root_id, seq_int, seq_int, seq_int),
                    ).fetchone()
                else:
                    msg_sc_row = conn.execute(
                        "SELECT m.id, m.scope_id FROM messages m JOIN scopes s ON m.scope_id=s.scope_id "
                        "WHERE s.root_swarm_id=? AND m.id=? LIMIT 1",
                        (root_id, seq_int),
                    ).fetchone()
                real_msg_id = int(msg_sc_row["id"]) if msg_sc_row is not None else seq_int
                esc_scope = str(msg_sc_row["scope_id"]) if msg_sc_row is not None else post_scope
                resolve_msg_fn = getattr(bus_mod, "escalation_resolve_msg", None)
                if callable(resolve_msg_fn):
                    resolve_msg_fn(conn, esc_scope, real_msg_id, eff_viewer)
                    resolved = True
            except Exception:
                pass
        resolve_sess_fn = getattr(bus_mod, "escalation_resolve_for_session", None)
        if callable(resolve_sess_fn):
            try:
                if resolve_sess_fn(conn, post_scope, target_session, eff_viewer):
                    resolved = True
            except Exception:
                pass

        woke = False
        member_state = prev_state
        if wake_flag:
            ld = _loop_driver()
            wake_fn = getattr(ld, "wake_teammate", None) if ld is not None else None
            if callable(wake_fn):
                try:
                    wres = wake_fn(
                        root_id,
                        post_scope,
                        target_session,
                        f"[UI message #{message_id} from primary]: {body}",
                        by_session=eff_viewer,
                        reason="ui_say",
                        ticket=int(message_id),
                        allow_stand_in=True,
                    )
                    if isinstance(wres, dict):
                        woke = bool(wres.get("woke"))
                        if wres.get("state"):
                            member_state = str(wres["state"])
                        elif woke:
                            member_state = "active"
                except Exception:
                    pass

        raw_msg_id = int(message_id)
        msg_bseq = int(getattr(message_id, "board_seq", 0) or 0)
        if msg_bseq <= 0 and hasattr(board, "board_head_seq_for_root"):
            try:
                msg_bseq = int(board.board_head_seq_for_root(conn, root_id) or raw_msg_id)
            except Exception:
                msg_bseq = raw_msg_id
        if msg_bseq <= 0:
            msg_bseq = raw_msg_id

        _audit(
            {
                "action": action,
                "room": root_id,
                "scope_id": post_scope,
                "viewer": eff_viewer,
                "to": target_session,
                "kind": canonical_kind,
                "chars": len(body),
                "woke": woke,
                "resolved": resolved,
            }
        )
        return {
            "ok": True,
            "message_id": raw_msg_id,
            "db_id": raw_msg_id,
            "seq": msg_bseq,
            "swarm": root_id,
            "room": root_id,
            "scope_id": post_scope,
            "to": target_session,
            "to_label": target_label,
            "kind": canonical_kind,
            "woke": woke,
            "member_state": member_state,
            "resolved": resolved,
        }
    except Exception as exc:
        return {"ok": False, "error": f"say failed: {exc}"}
    finally:
        try:
            conn.close()
        except Exception:
            pass


@router.post("/say")
def say(payload: dict, request: Request = None) -> dict[str, Any]:
    """Speak into the room as its root primary: strictly ``viewer == root_scope.owner_session``."""
    return _write_say(payload or {}, request=request)


@router.get("/transcript")
def transcript(
    viewer: str = "",
    member: str = "",
    scope_id: str = "",
    limit: int = 40,
    after: int = 0,
    include_tools: bool = False,
    max_bytes: int = 120_000,
    request: Request = None,
) -> dict[str, Any]:
    """One lane's conversation read-only from Hermes ``state.db`` — strictly root owner only."""
    eff_viewer, err, _ = _resolve_viewer(request, viewer)
    if err:
        return {"ok": False, "error": err}

    bus_path, state_path = _bus_db(), _state_db()
    for path in (bus_path, state_path):
        if not path.exists():
            return {"ok": False, "error": f"transcript unavailable: {path.name} not found"}
    member_id = (member or "").strip()
    if not member_id:
        return {"ok": False, "error": "member is required (a roster session id)"}

    try:
        bus = _open_bus()
        state = _open_state()
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"transcript unavailable: {exc}"}

    try:
        board = _board_state()
        root_id = board.resolve_room(bus, "", eff_viewer)
        if not root_id:
            return {"ok": False, "error": "no swarm room for this viewer"}

        owner_row = bus.execute(
            "SELECT owner_session FROM scopes WHERE root_swarm_id=? AND depth=0 "
            "ORDER BY created_ts ASC LIMIT 1",
            (root_id,),
        ).fetchone()
        if owner_row is None:
            owner_row = bus.execute(
                "SELECT owner_session FROM scopes WHERE scope_id=?",
                (root_id,),
            ).fetchone()
        root_owner = str(owner_row["owner_session"] or "") if owner_row else ""
        if not eff_viewer or eff_viewer != root_owner:
            return {
                "ok": False,
                "error": (
                    "owner only: a lane's conversation is readable only by the root swarm's "
                    "owner_session."
                ),
                "source": "hermes state.db",
            }

        req_scope = (scope_id or "").strip()
        if req_scope.lower() == "all":
            req_scope = ""
        has_tip = any(str(r[1]) == "tip_session_id" for r in bus.execute("PRAGMA table_info(roster)").fetchall())
        tip_col = "r.tip_session_id" if has_tip else "'' AS tip_session_id"
        tip_where = " OR (r.tip_session_id!='' AND r.tip_session_id=?)" if has_tip else ""
        tr_params: tuple[Any, ...] = (
            (root_id, member_id, member_id, req_scope, req_scope)
            if has_tip
            else (root_id, member_id, req_scope, req_scope)
        )
        row = bus.execute(
            f"SELECT r.child_session, r.role_name, r.role_profile, r.state, r.scope_id, {tip_col}, "
            f"st.work_packet_json "
            f"FROM roster r JOIN scopes s ON r.scope_id=s.scope_id "
            f"LEFT JOIN steps st ON st.scope_id=r.scope_id AND st.child_session=r.child_session "
            f"WHERE s.root_swarm_id=? AND (r.child_session=?{tip_where}) AND (?='' OR r.scope_id=?) "
            f"ORDER BY r.started_ts DESC LIMIT 1",
            tr_params,
        ).fetchone()
        if row is None:
            return {"ok": False, "error": "that member is not in this room"}

        state_session_id = str(row["tip_session_id"] or "") or str(row["child_session"])
        name = str(row["role_name"] or "")
        kind = str(row["role_profile"] or "")
        life = str(row["state"] or "")
        goal = ""
        wp_raw = row["work_packet_json"]
        if wp_raw:
            try:
                wp = json.loads(wp_raw)
                if isinstance(wp, dict):
                    goal = str(wp.get("objective") or wp.get("brief") or "")
            except Exception:
                goal = ""

        model_row = state.execute(
            "SELECT model FROM sessions WHERE id=?", (state_session_id,)
        ).fetchone()
        if model_row is None and state_session_id != member_id:
            model_row = state.execute("SELECT model FROM sessions WHERE id=?", (member_id,)).fetchone()
        model = str(model_row[0] or "") if model_row else ""

        lim = max(1, min(int(limit or 40), 120))
        budget = max(2000, min(int(max_bytes or 120_000), 400_000))
        rows = list(
            state.execute(
                "SELECT id, role, tool_name, content, tool_calls, timestamp FROM messages "
                "WHERE session_id=? AND id>? ORDER BY id DESC LIMIT ?",
                (state_session_id, int(after or 0), lim),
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
                try:
                    names = [
                        str((c.get("function") or {}).get("name") or "")
                        for c in json.loads(calls)
                        if isinstance(c, dict)
                    ]
                    text = " -> ".join(n for n in names if n)
                except Exception:
                    text = ""
            cap = 600 if role == "tool" else 4000
            text = text[:cap]
            encoded_len = len(text.encode("utf-8"))
            if spent + encoded_len > budget:
                cut = max(0, budget - spent)
                if cut < 200:
                    truncated_by = "max_bytes"
                    break
                text = text[:cut]
                encoded_len = len(text.encode("utf-8"))
                truncated_by = "max_bytes"
            spent += encoded_len
            items.append(
                {
                    "id": int(mid),
                    "role": str(role or ""),
                    "tool": str(tool or ""),
                    "text": text,
                    "truncated": len(str(content or "")) > len(text),
                    "ts": ts,
                }
            )
            if truncated_by:
                break

        head = int(
            state.execute(
                "SELECT COALESCE(MAX(id),0) FROM messages WHERE session_id=?", (state_session_id,)
            ).fetchone()[0]
        )
        return {
            "ok": True,
            "swarm_id": root_id,
            "scope_id": str(row["scope_id"]),
            "member": member_id,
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
        except Exception:
            pass
        try:
            state.close()
        except Exception:
            pass
