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
import inspect
import json
import logging
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import fastapi as _fastapi

logger = logging.getLogger(__name__)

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
WS_COALESCE_S = 0.25
WS_HEARTBEAT_S = 15.0
WS_CATCHUP_S = 8.0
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


_PLUGIN_PARENT_DIR = Path(__file__).resolve().parent.parent
_BOARD_STATE_TARGET = (_PLUGIN_PARENT_DIR / "board_state.py").resolve()
_LOOP_DRIVER_TARGET = (_PLUGIN_PARENT_DIR / "loop_driver.py").resolve()


def _board_state():
    """``board_state.py`` beside this file: the board's payload, no transport (O(1) hot path)."""
    import importlib.util

    key = "hermes_swarm_board_state"
    cached = sys.modules.get(key)
    if cached is not None:
        return cached
    for mod in list(sys.modules.values()):
        if mod is None or getattr(mod, "__name__", None) == key:
            continue
        mod_file = getattr(mod, "__file__", None)
        if not mod_file or os.path.basename(str(mod_file)) != "board_state.py":
            continue
        try:
            if Path(mod_file).resolve() == _BOARD_STATE_TARGET:
                sys.modules[key] = mod
                return mod
        except Exception:
            continue
    spec = importlib.util.spec_from_file_location(key, _BOARD_STATE_TARGET)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {_BOARD_STATE_TARGET}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module


def _bus_module():
    """The write half of the same store, loaded once for the whole process."""
    return _board_state().load_bus()


def _loop_driver():
    """Return the live ``loop_driver.py`` module if loaded (O(1) hot path)."""
    import importlib.util

    key = "hermes_swarm_loop_driver_for_api"
    cached = sys.modules.get(key)
    if cached is not None:
        return cached
    for mod in list(sys.modules.values()):
        if mod is None:
            continue
        mod_file = getattr(mod, "__file__", None)
        if not mod_file or os.path.basename(str(mod_file)) != "loop_driver.py":
            continue
        try:
            if Path(mod_file).resolve() == _LOOP_DRIVER_TARGET:
                sys.modules[key] = mod
                return mod
        except Exception:
            continue
    if not _LOOP_DRIVER_TARGET.exists():
        return None
    spec = importlib.util.spec_from_file_location(key, _LOOP_DRIVER_TARGET)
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
    """Open swarm_bus.db read/write via ``bus.connect(..., pooled=False)`` for transient HTTP writes."""
    path = _bus_db()
    bus_mod = _bus_module()
    connect_fn = getattr(bus_mod, "connect", None)
    if callable(connect_fn):
        try:
            return connect_fn(path, pooled=False)
        except TypeError:
            return connect_fn(path)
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


def _state_table_columns(state: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {str(r[1]) for r in state.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return set()


def _new_session_tele_entry(sid: str) -> dict[str, Any]:
    return {
        "session": str(sid),
        "models": [],
        "pure": 0,
        "cached": 0,
        "cacheWrite": 0,
        "out": 0,
        "reasoning": 0,
        "calls": 0,
        "tool_calls": 0,
        "cost": 0.0,
        "cost_usd": 0.0,
        "proc": 0,
        "first": None,
        "last": None,
    }


def _finalize_tele_entry(entry: dict[str, Any]) -> dict[str, Any]:
    entry["proc"] = int(entry["pure"]) + int(entry["cached"]) + int(entry["cacheWrite"]) + int(entry["out"])
    entry["cost"] = round(float(entry.get("cost") or 0.0), 6)
    entry["cost_usd"] = entry["cost"]
    span = max(0.0, float(entry.get("last") or 0) - float(entry.get("first") or 0))
    denom = int(entry["pure"]) + int(entry["cached"])
    entry["cacheHitRate"] = (int(entry["cached"]) / denom) if denom else 0.0
    entry["tpsMean"] = (int(entry["out"]) / span) if span > 0 else 0.0
    entry["spanSeconds"] = span
    return entry


def _member_telemetry(state: sqlite3.Connection, sessions: list[str]) -> dict[str, dict[str, Any]]:
    if not sessions:
        return {}
    marks = ",".join("?" * len(sessions))
    out: dict[str, dict[str, Any]] = {}
    try:
        rows = list(state.execute(_TELEMETRY_SQL_USAGE.format(marks=marks), sessions))
    except sqlite3.OperationalError:
        rows = []
    for sid, model, pure, cached, cwrite, out_tok, reasoning, calls, cost, first, last in rows:
        entry = out.setdefault(str(sid), _new_session_tele_entry(str(sid)))
        if model and model not in entry["models"]:
            entry["models"].append(model)
        entry["pure"] += int(pure or 0)
        entry["cached"] += int(cached or 0)
        entry["cacheWrite"] += int(cwrite or 0)
        entry["out"] += int(out_tok or 0)
        entry["reasoning"] += int(reasoning or 0)
        entry["calls"] += int(calls or 0)
        entry["cost"] += float(cost or 0.0)
        if first is not None:
            entry["first"] = min(x for x in (entry["first"], first) if x is not None)
        if last is not None:
            entry["last"] = max(x for x in (entry["last"], last) if x is not None)

    sess_cols = _state_table_columns(state, "sessions")
    if "id" in sess_cols:
        select_cols = ["id"]
        optional_cols = (
            "model",
            "tool_call_count",
            "estimated_cost_usd",
            "input_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "output_tokens",
            "reasoning_tokens",
        )
        for col in optional_cols:
            if col in sess_cols:
                select_cols.append(col)
        if len(select_cols) > 1:
            try:
                srows = list(
                    state.execute(
                        f"SELECT {', '.join(select_cols)} FROM sessions WHERE id IN ({marks})",
                        sessions,
                    )
                )
            except sqlite3.OperationalError:
                srows = []
            for srow in srows:
                sd = dict(zip(select_cols, srow))
                sid = str(sd["id"])
                entry = out.setdefault(sid, _new_session_tele_entry(sid))
                s_model = str(sd.get("model") or "").strip()
                if s_model and s_model not in entry["models"]:
                    entry["models"].append(s_model)
                if "tool_call_count" in sd:
                    entry["tool_calls"] = max(int(entry.get("tool_calls") or 0), int(sd.get("tool_call_count") or 0))
                if "estimated_cost_usd" in sd:
                    entry["cost"] = max(float(entry.get("cost") or 0.0), float(sd.get("estimated_cost_usd") or 0.0))
                for k_dst, k_col in (
                    ("pure", "input_tokens"),
                    ("cached", "cache_read_tokens"),
                    ("cacheWrite", "cache_write_tokens"),
                    ("out", "output_tokens"),
                    ("reasoning", "reasoning_tokens"),
                ):
                    if k_col in sd:
                        entry[k_dst] = max(int(entry.get(k_dst) or 0), int(sd.get(k_col) or 0))

    for entry in out.values():
        _finalize_tele_entry(entry)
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
        "tool_calls": 0,
        "cost": 0.0,
        "cost_usd": 0.0,
        "rateLimitErrors": 0,
        "cacheHitRate": 0.0,
    }


def _add_totals(dst: dict[str, Any], src: dict[str, Any]) -> None:
    for key in ("pure", "cached", "cacheWrite", "out", "reasoning", "proc", "calls", "tool_calls", "rateLimitErrors"):
        dst[key] = int(dst.get(key, 0) or 0) + int(src.get(key, 0) or 0)
    src_cost = src.get("cost")
    if src_cost is None:
        src_cost = src.get("cost_usd", 0.0)
    dst["cost"] = round(float(dst.get("cost", 0.0) or 0.0) + float(src_cost or 0.0), 6)
    dst["cost_usd"] = dst["cost"]
    denom = int(dst["pure"]) + int(dst["cached"])
    dst["cacheHitRate"] = (int(dst["cached"]) / denom) if denom else 0.0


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


def _telemetry_for_conn(
    bus: sqlite3.Connection,
    state: sqlite3.Connection | None,
    board: Any,
    *,
    root_id: str,
    eff_viewer: str,
    scope_id: str = "",
) -> dict[str, Any]:
    live_data = _read_live_telemetry()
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
    roster_cols = {str(r[1]) for r in bus.execute("PRAGMA table_info(roster)").fetchall()}
    tip_sel = "tip_session_id" if "tip_session_id" in roster_cols else "'' AS tip_session_id"
    roster_rows = list(
        bus.execute(
            f"SELECT scope_id, role_name, role_profile, child_session, state, {tip_sel} "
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
        tip = str(r["tip_session_id"] or "")
        if cs:
            sessions_by_scope.setdefault(sid, set()).add(cs)
            all_sessions.add(cs)
        if tip:
            all_sessions.add(tip)
        members.append(
            {
                "scope_id": sid,
                "role": str(r["role_name"] or "agent"),
                "role_profile": str(r["role_profile"] or ""),
                "session": cs,
                "tip_session_id": tip,
                "state": str(r["state"] or ""),
            }
        )
    if eff_viewer:
        all_sessions.add(eff_viewer)

    tele = _member_telemetry(state, sorted(all_sessions)) if (state is not None and all_sessions) else {}

    raw_scopes = live_data.get("scopes") or live_data.get("by_scope")
    raw_sessions = live_data.get("sessions") or live_data.get("by_session")
    live_scopes = raw_scopes if isinstance(raw_scopes, dict) else {}
    live_sessions = raw_sessions if isinstance(raw_sessions, dict) else {}

    def _merge_live_into(target: dict[str, Any], live_entry: dict[str, Any]) -> None:
        for k_dst, k_src in (
            ("pure", "input_tokens"),
            ("cached", "cache_read_tokens"),
            ("cacheWrite", "cache_write_tokens"),
            ("out", "output_tokens"),
            ("reasoning", "reasoning_tokens"),
            ("calls", "calls"),
            ("tool_calls", "tool_calls"),
            ("cost", "cost_usd"),
            ("rateLimitErrors", "rate_limit_errors"),
        ):
            val = live_entry.get(k_src, live_entry.get(k_dst, 0)) or 0
            if k_dst == "cost":
                target[k_dst] = max(float(target.get(k_dst) or 0.0), float(val))
            else:
                target[k_dst] = max(int(target.get(k_dst) or 0), int(val))
        _finalize_tele_entry(target)

    for m in members:
        sess = m["session"]
        tip = m.get("tip_session_id") or ""
        distinct_sids = [s for s in dict.fromkeys((sess, tip)) if s]
        t: dict[str, Any] | None = None
        for dsid in distinct_sids:
            db_t = tele.get(dsid)
            if db_t:
                if t is None:
                    t = {**_new_session_tele_entry(sess or dsid)}
                for k in ("pure", "cached", "cacheWrite", "out", "reasoning", "calls", "tool_calls"):
                    t[k] = int(t[k]) + int(db_t.get(k) or 0)
                t["cost"] = float(t["cost"]) + float(db_t.get("cost") or 0.0)
                for md in db_t.get("models") or []:
                    if md not in t["models"]:
                        t["models"].append(md)
                if db_t.get("first") is not None:
                    t["first"] = min(x for x in (t["first"], db_t["first"]) if x is not None)
                if db_t.get("last") is not None:
                    t["last"] = max(x for x in (t["last"], db_t["last"]) if x is not None)
            ls = live_sessions.get(dsid)
            if isinstance(ls, dict):
                if t is None:
                    t = _new_session_tele_entry(sess or dsid)
                if dsid == sess or len(distinct_sids) == 1:
                    _merge_live_into(t, ls)
                else:
                    # Add live delta from tip session when tip != canonical
                    tip_live = _new_session_tele_entry(dsid)
                    _merge_live_into(tip_live, ls)
                    for k in ("pure", "cached", "cacheWrite", "out", "reasoning", "calls", "tool_calls"):
                        t[k] = max(int(t[k]), int(tip_live.get(k) or 0))
                    t["cost"] = max(float(t["cost"]), float(tip_live.get("cost") or 0.0))
        if t is not None:
            _finalize_tele_entry(t)
        m["telemetry"] = t

    direct_by_scope: dict[str, dict[str, Any]] = {sid: _empty_totals() for sid in subtree}
    for m in members:
        if m["telemetry"]:
            _add_totals(direct_by_scope[m["scope_id"]], m["telemetry"])

    for sid in subtree:
        lsc = live_scopes.get(sid)
        if isinstance(lsc, dict):
            _merge_live_into(direct_by_scope[sid], lsc)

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


@router.get("/telemetry")
def telemetry(viewer: str = "", scope_id: str = "", request: Request = None) -> dict[str, Any]:
    """Recursive per-``scope_id`` token & cost telemetry merging ``state.db`` and live hooks."""
    eff_viewer, err, _ = _resolve_viewer(request, viewer)
    if err:
        return {"ok": False, "error": err}

    bus_path, state_path = _bus_db(), _state_db()
    if not bus_path.exists():
        return {"ok": False, "error": f"telemetry unavailable: {bus_path.name} not found"}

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
        return _telemetry_for_conn(
            bus,
            state,
            board,
            root_id=root_id,
            eff_viewer=eff_viewer,
            scope_id=scope_id,
        )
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


_LANE_STREAM_EVENTS = frozenset({"reasoning.delta", "thinking.delta", "stream.delta", "tool.start", "tool.complete", "stream.settled", "stream.clear"})
_WS_IGNORED_HUB_EVENTS = frozenset({"stream.delta", "reasoning.delta", "thinking.delta"})


def _parse_json_field(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default


def _event_hub(board: Any):
    fn = getattr(board, "_event_hub_module", None)
    eh = fn() if callable(fn) else None
    if eh is not None:
        return getattr(eh, "EVENT_HUB", None), getattr(eh, "LIVE_MEMBER_STREAM", None)
    return None, None


def _live_stream_for_member(board: Any, session_ids: tuple[str, ...], life: str = "") -> dict[str, Any] | None:
    if str(life or "").lower() == "retired":
        return None
    _, stream_store = _event_hub(board)
    if stream_store is None:
        return None
    snap_fn = getattr(stream_store, "snapshot", None)
    if not callable(snap_fn):
        return None
    for sid in session_ids:
        s = str(sid or "").strip()
        if not s:
            continue
        try:
            snap = snap_fn(s)
            if isinstance(snap, dict):
                return snap
        except Exception as exc:
            logger.debug("live_stream snapshot failed for %s: %s", s, exc)
            continue
    return None


def _sse_poll_snapshot(board: Any, ref: str, eff_viewer: str) -> tuple[str | None, dict[str, Any] | None]:
    if not _bus_db().exists():
        return None, None
    conn = None
    try:
        live_rev = board.get_live_rev() if hasattr(board, "get_live_rev") else 0
        conn = _open_bus()
        room = board.resolve_room(conn, ref, eff_viewer)
        if not room:
            return None, None
        watermark = board.head_seq_for_root(conn, room)
        composite = f"{watermark}:{live_rev}"
        return composite, board.stream_payload(conn, room, watermark)
    except Exception as exc:
        logger.debug("sse poll snapshot failed: %s", exc)
        return None, None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


@router.get("/events")
async def events(viewer: str = "", swarm: str = "", request: Request = None):
    """Non-blocking event-driven SSE stream using ``EVENT_HUB`` + ``asyncio.to_thread``."""
    eff_viewer, err, _ = _resolve_viewer(request, viewer)
    if err:
        return {"ok": False, "error": err}

    try:
        from fastapi.responses import StreamingResponse
    except Exception:  # pragma: no cover
        return {"ok": False, "error": "streaming is unavailable in this host: poll /state"}

    board = _board_state()
    ref = (swarm or "").strip()
    hub, _ = _event_hub(board)

    async def frames():
        last: Any = None
        last_ping = time.monotonic()
        sub_id = ""
        hub_q: asyncio.Queue[dict[str, Any]] | None = None
        if hub is not None and callable(getattr(hub, "subscribe", None)):
            sub_id, hub_q = hub.subscribe(root_swarm_id=None, loop=asyncio.get_running_loop(), queue_maxsize=64)
        yield f"retry: {SSE_RETRY_MS}\n\n"
        try:
            while True:
                composite, payload = await asyncio.to_thread(_sse_poll_snapshot, board, ref, eff_viewer)
                now = time.monotonic()
                if payload is not None and composite != last:
                    last = composite
                    yield "event: state\ndata: " + json.dumps(payload) + "\n\n"
                    last_ping = now
                elif now - last_ping >= SSE_PING_S:
                    yield ": ping\n\n"
                    last_ping = now

                if hub_q is not None:
                    try:
                        await asyncio.wait_for(hub_q.get(), timeout=SSE_TICK_S)
                        while not hub_q.empty():
                            try:
                                hub_q.get_nowait()
                            except asyncio.QueueEmpty:
                                break
                    except asyncio.TimeoutError:
                        pass
                else:
                    await asyncio.sleep(SSE_TICK_S)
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
                mt.get("tool_calls"),
                mt.get("proc"),
                mt.get("cost"),
                round(float(mem_cache or 0.0), 4),
            )
        )
    return (
        t.get("calls"),
        t.get("tool_calls"),
        t.get("proc"),
        t.get("cost"),
        round(float(t.get("cacheHitRate") or 0.0), 4),
        tuple(mem_sigs),
    )


def _extract_patch_data(st: dict[str, Any], changed_slices: list[str]) -> dict[str, Any]:
    data: dict[str, Any] = {}
    changed = set(changed_slices)
    if "overview" in changed:
        for k in (
            "overview",
            "awaiting",
            "steps",
            "claims",
            "artifacts",
            "scopes_tree",
            "active_scope",
            "status",
            "counts",
            "tree_counts",
            "metrics",
            "viewer",
            "root_swarm",
            "swarm",
        ):
            if k in st:
                data[k] = st[k]
    if "board" in changed:
        for k in ("messages", "head_seq", "board_head_seq", "raw_head_seq", "watermark", "status", "counts"):
            if k in st:
                data[k] = st[k]
    if "members" in changed or "activity" in changed:
        for k in ("members", "live_rev", "status", "counts"):
            if k in st:
                data[k] = st[k]
    if "graph" in changed and "graph" in st:
        data["graph"] = st["graph"]
    return data


def _ws_compute_bundle(
    board: Any,
    *,
    eff_viewer: str,
    root_ref: str,
    req_scope_id: str,
    watched_session: str,
    last_tx_head: int,
    include_tools: bool,
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None, set[str]]:
    if not _bus_db().exists():
        st = {
            "ok": False,
            "v": board.API_VERSION,
            "generated_at": board.now_iso(),
            "error": "no_room",
            "swarms": [],
        }
        return st, None, None, set()

    bus = None
    state = None
    try:
        bus = _open_bus()
        if _state_db().exists():
            try:
                state = _open_state()
            except sqlite3.Error:
                state = None

        st, _ = board.payload_for(
            bus,
            swarm_ref=root_ref,
            viewer=eff_viewer,
            scope_id=req_scope_id,
            owner=False,
        )
        root_id = str((st.get("root_swarm") or {}).get("id") or "")
        tele: dict[str, Any] | None = None
        lane: dict[str, Any] | None = None
        watched_aliases: set[str] = set()
        if st.get("ok") and root_id:
            tele = _telemetry_for_conn(
                bus,
                state,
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
                live_stream = _live_stream_for_member(
                    board,
                    tuple(dict.fromkeys(s for s in (mem_lookup, *(watched_aliases)) if s)),
                    life=str((matched_member or {}).get("state") or ""),
                )
                if state is not None:
                    tr = _transcript_for_conn(
                        bus,
                        state,
                        board,
                        root_id=root_id,
                        eff_viewer=eff_viewer,
                        member_id=mem_lookup,
                        scope_id="all",
                        limit=20 if last_tx_head <= 0 else 80,
                        after=max(0, int(last_tx_head or 0)),
                        include_tools=include_tools,
                        max_bytes=120_000,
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
        return {"ok": False, "error": f"state read failed: {exc}"}, None, None, set()
    finally:
        if bus is not None:
            try:
                bus.close()
            except Exception:
                pass
        if state is not None:
            try:
                state.close()
            except Exception:
                pass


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


@router.websocket("/ws")
async def ws_events(
    websocket: WebSocket,
    viewer: str = "",
    swarm: str = "",
    scope_id: str = "",
    watched_session: str = "",
):
    """Event-driven WebSocket stream (``hello`` / ``patch`` / ``lane_delta`` / ``heartbeat``)."""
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
    hub, _ = _event_hub(board)
    loop = asyncio.get_running_loop()
    sub_id = ""
    if hub is not None and callable(getattr(hub, "subscribe", None)):
        sub_id, hub_q = hub.subscribe(root_swarm_id=None, loop=loop, queue_maxsize=128)
    else:
        hub_q = asyncio.Queue()
    cmd_q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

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

    async def _push_hello(reset_lane: bool = True) -> None:
        nonlocal last_sent_ok, last_slices, last_tele_sig, last_room, last_tx_head, last_lane_sig, watched_aliases, last_ping
        if reset_lane:
            last_tx_head = 0
            last_lane_sig = None
        st, tele, lane, aliases = await asyncio.to_thread(
            _ws_compute_bundle,
            board,
            eff_viewer=cur_viewer,
            root_ref=cur_root,
            req_scope_id=cur_scope,
            watched_session=cur_watched,
            last_tx_head=last_tx_head,
            include_tools=cur_include_tools,
        )
        if aliases:
            watched_aliases = aliases
        if not st.get("ok"):
            await websocket.send_json(
                {
                    "type": "ready",
                    "ok": False,
                    "ts": time.time(),
                }
            )
            last_ping = time.monotonic()
            last_sent_ok = False
            last_slices = {}
            last_tele_sig = None
            last_room = ""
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

            now = time.monotonic()
            until_ping = max(0.05, float(WS_HEARTBEAT_S) - (now - last_ping))
            until_catchup = max(0.05, float(WS_CATCHUP_S) - (now - last_catchup))
            wait_s = min(until_ping, until_catchup)

            done, _ = await asyncio.wait(
                {cmd_wait, hub_wait},
                timeout=wait_s,
                return_when=asyncio.FIRST_COMPLETED,
            )

            force_hello = False
            force_lane = False
            saw_hub_event = False
            saw_lane_hub_ev = False

            if cmd_wait in done:
                cmd = cmd_wait.result()
                cmd_wait = None
                if cmd is None:
                    return
                if str(cmd.get("type") or "").lower() == "subscribe":
                    if "viewer" in cmd and str(cmd.get("viewer") or "").strip():
                        nv, nerr, _ = _resolve_viewer(websocket, str(cmd["viewer"]))
                        if nerr:
                            await websocket.send_json({"type": "error", "error": nerr})
                            continue
                        if nv != cur_viewer:
                            cur_viewer = nv
                            force_hello = True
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

            if hub_wait in done:
                batch = [hub_wait.result()]
                hub_wait = None
                saw_hub_event = True
                # Coalesce rapid token/tool bursts cleanly (~80ms)
                deadline = time.monotonic() + float(WS_COALESCE_S)
                while True:
                    while not hub_q.empty():
                        try:
                            batch.append(hub_q.get_nowait())
                        except asyncio.QueueEmpty:
                            break
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        break
                    if not cmd_q.empty():
                        break
                    try:
                        nxt = await asyncio.wait_for(hub_q.get(), timeout=rem)
                        batch.append(nxt)
                    except asyncio.TimeoutError:
                        break

                relevant_any = False
                for ev in batch:
                    ev_type = str(ev.get("type") or "")
                    if ev_type in _WS_IGNORED_HUB_EVENTS:
                        continue
                    ev_root = str(ev.get("root_swarm_id") or "")
                    if not (last_room and ev_root and ev_root != last_room):
                        relevant_any = True
                    if (
                        cur_watched
                        and ev_type in _LANE_STREAM_EVENTS
                        and (not ev.get("session_id") or ev.get("session_id") in watched_aliases)
                    ):
                        saw_lane_hub_ev = True
                if not relevant_any and not force_hello and not force_lane:
                    saw_hub_event = False

            if force_hello:
                await _push_hello(reset_lane=True)
                last_catchup = time.monotonic()
                continue

            now = time.monotonic()
            need_catchup = (now - last_catchup) >= float(WS_CATCHUP_S)
            if saw_hub_event or force_lane or need_catchup:
                last_catchup = now
                st, tele, lane, aliases = await asyncio.to_thread(
                    _ws_compute_bundle,
                    board,
                    eff_viewer=cur_viewer,
                    root_ref=cur_root,
                    req_scope_id=cur_scope,
                    watched_session=cur_watched,
                    last_tx_head=last_tx_head,
                    include_tools=cur_include_tools,
                )
                if aliases:
                    watched_aliases = aliases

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
                            await websocket.send_json(
                                {
                                    "type": "patch",
                                    "rev": st.get("rev", ""),
                                    "live_rev": st.get("live_rev", 0),
                                    "slice_revs": new_slices,
                                    "changed_slices": changed_slices,
                                    "data": patch_data,
                                    "telemetry": tele,
                                }
                            )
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

            now = time.monotonic()
            if (now - last_ping) >= float(WS_HEARTBEAT_S):
                await websocket.send_json({"type": "heartbeat", "ts": time.time()})
                last_ping = now
    except (WebSocketDisconnect, asyncio.CancelledError):
        return
    except Exception as exc:
        logger.debug("ws_events terminated on error: %s", exc)
        try:
            await websocket.close()
        except Exception as close_exc:
            logger.debug("ws_events close failed: %s", close_exc)
    finally:
        for t in (recv_task, cmd_wait, hub_wait):
            if t is not None and not t.done():
                t.cancel()
        if sub_id and hub is not None and callable(getattr(hub, "unsubscribe", None)):
            try:
                hub.unsubscribe(sub_id)
            except Exception as unsub_exc:
                logger.debug("ws_events unsubscribe failed: %s", unsub_exc)


# ── the human's door: say something (strictly root owner only) ───────────────


def _audit(entry: dict[str, Any]) -> None:
    """One line per human action: who, what, to whom, when. Never raises."""
    try:
        folder = _data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        line = json.dumps({**entry, "ts": time.time()}, ensure_ascii=False)
        with open(folder / AUDIT_FILENAME, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError as exc:
        logger.debug("audit log write failed: %s", exc)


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
            mark_fn = getattr(ld, "mark_intentional_cancel", None) if ld is not None else None
            if callable(mark_fn):
                try:
                    mark_fn(
                        post_scope,
                        target_session,
                        "retire",
                        tip_session_id=str(row["tip_session_id"] or ""),
                    )
                except Exception as exc:
                    logger.debug("mark_intentional_cancel failed for %s: %s", target_session, exc)
            cancel_fn = getattr(ld, "cancel_active_runner", None) if ld is not None else None
            if callable(cancel_fn):
                try:
                    sig_params = inspect.signature(cancel_fn).parameters
                    if "mark_intentional" in sig_params:
                        cancel_fn(post_scope, target_session, reason="retired_from_ui", mark_intentional="retire")
                    else:
                        cancel_fn(post_scope, target_session, reason="retired_from_ui")
                except Exception as exc:
                    logger.debug("cancel_active_runner failed for %s: %s", target_session, exc)
            retired_ok = bool(bus_mod.roster_retire(conn, post_scope, target_session, summary="retired by user", fail_waiting=False))
            claim_rel = getattr(bus_mod, "claim_release_all", None)
            if callable(claim_rel):
                try:
                    claim_rel(conn, post_scope, target_session)
                except Exception as exc:
                    logger.debug("claim_release_all failed for %s: %s", target_session, exc)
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
            except Exception as exc:
                logger.debug("escalation_resolve_msg failed (seq=%r): %s", reply_to_seq, exc)
        resolve_sess_fn = getattr(bus_mod, "escalation_resolve_for_session", None)
        if callable(resolve_sess_fn):
            try:
                if resolve_sess_fn(conn, post_scope, target_session, eff_viewer):
                    resolved = True
            except Exception as exc:
                logger.debug("escalation_resolve_for_session failed (%s): %s", target_session, exc)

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
                except Exception as exc:
                    logger.debug("wake_teammate failed for %s: %s", target_session, exc)

        raw_msg_id = int(message_id)
        msg_bseq = int(getattr(message_id, "board_seq", 0) or 0)
        if msg_bseq <= 0 and hasattr(board, "board_head_seq_for_root"):
            try:
                msg_bseq = int(board.board_head_seq_for_root(conn, root_id) or raw_msg_id)
            except Exception as exc:
                logger.debug("board_head_seq_for_root fallback for %s: %s", root_id, exc)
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
        logger.debug("_write_say failed: %s", exc)
        return {"ok": False, "error": f"say failed: {exc}"}
    finally:
        try:
            conn.close()
        except Exception as exc:
            logger.debug("_open_bus_rw close failed: %s", exc)


@router.post("/say")
def say(payload: dict, request: Request = None) -> dict[str, Any]:
    """Speak into the room as its root primary: strictly ``viewer == root_scope.owner_session``."""
    return _write_say(payload or {}, request=request)


_TRANSCRIPT_FIELDS = (
    "id",
    "role",
    "content",
    "tool_call_id",
    "tool_calls",
    "tool_name",
    "tool_call_labels",
    "timestamp",
    "finish_reason",
    "reasoning",
    "reasoning_content",
    "display_kind",
    "display_metadata",
)


def _transcript_for_conn(
    bus: sqlite3.Connection,
    state: sqlite3.Connection,
    board: Any,
    *,
    root_id: str,
    eff_viewer: str,
    member_id: str,
    scope_id: str = "",
    limit: int = 80,
    after: int = 0,
    include_tools: bool = False,
    max_bytes: int = 120_000,
) -> dict[str, Any]:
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

    canon_session_id = str(row["child_session"] or "")
    tip_session_id = str(row["tip_session_id"] or "")
    state_session_id = tip_session_id or canon_session_id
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

    model_row = state.execute("SELECT model FROM sessions WHERE id=?", (state_session_id,)).fetchone()
    if model_row is None and state_session_id != member_id:
        model_row = state.execute("SELECT model FROM sessions WHERE id=?", (member_id,)).fetchone()
    model = str(model_row[0] or "") if model_row else ""

    after_id = max(0, int(after or 0))
    lim = max(1, min(int(limit or 80), 200))
    budget = max(2000, min(int(max_bytes or 120_000), 400_000))

    msg_cols = _state_table_columns(state, "messages")
    select_exprs = [col if col in msg_cols else f"NULL AS {col}" for col in _TRANSCRIPT_FIELDS]
    order_dir = "ASC" if after_id > 0 else "DESC"
    raw_rows = list(
        state.execute(
            f"SELECT {', '.join(select_exprs)} FROM messages "
            f"WHERE session_id=? AND id>? ORDER BY id {order_dir} LIMIT ?",
            (state_session_id, after_id, lim),
        )
    )
    ordered_rows = raw_rows if after_id > 0 else list(reversed(raw_rows))

    items: list[dict[str, Any]] = []
    spent = 0
    truncated_by = ""
    for raw_r in ordered_rows:
        md = dict(zip(_TRANSCRIPT_FIELDS, raw_r))
        role = str(md.get("role") or "")
        if role == "tool" and not include_tools:
            continue

        raw_content = str(md.get("content") or "")
        parsed_calls_raw = _parse_json_field(md.get("tool_calls"), [])
        parsed_calls = parsed_calls_raw if isinstance(parsed_calls_raw, list) else []
        parsed_labels = _parse_json_field(md.get("tool_call_labels"), None)
        parsed_disp_meta = _parse_json_field(md.get("display_metadata"), None)
        if parsed_disp_meta is None and md.get("display_metadata") not in (None, ""):
            parsed_disp_meta = str(md.get("display_metadata"))

        text = raw_content
        if not text and parsed_calls:
            names = [
                str((c.get("function") or {}).get("name") or c.get("name") or "")
                for c in parsed_calls
                if isinstance(c, dict)
            ]
            text = " -> ".join(n for n in names if n)
        cap = 600 if role == "tool" else 4000
        clipped_content = raw_content[:cap] if raw_content else ""
        text = text[:cap]
        reasoning_val = str(md.get("reasoning") or "")
        if len(reasoning_val) > 4000:
            reasoning_val = reasoning_val[:4000]
        reasoning_content_val = str(md.get("reasoning_content") or "")
        if len(reasoning_content_val) > 4000:
            reasoning_content_val = reasoning_content_val[:4000]

        encoded_len = len(text.encode("utf-8")) + len(reasoning_val.encode("utf-8")) + len(reasoning_content_val.encode("utf-8"))
        if parsed_calls:
            encoded_len += len(json.dumps(parsed_calls, ensure_ascii=False, default=str).encode("utf-8"))
        if spent + encoded_len > budget:
            cut = max(0, budget - spent)
            if cut < 200:
                truncated_by = "max_bytes"
                break
            text = text[:cut]
            clipped_content = clipped_content[:cut]
            encoded_len = len(text.encode("utf-8"))
            truncated_by = "max_bytes"
        spent += encoded_len

        tool_name_val = str(md.get("tool_name") or "")
        items.append(
            {
                "id": int(md["id"]),
                "role": role,
                "content": clipped_content,
                "text": text,
                "tool": tool_name_val,
                "tool_name": tool_name_val,
                "tool_call_id": str(md.get("tool_call_id") or ""),
                "tool_calls": parsed_calls,
                "tool_call_labels": parsed_labels,
                "truncated": len(raw_content) > len(text),
                "ts": md.get("timestamp"),
                "timestamp": md.get("timestamp"),
                "finish_reason": str(md.get("finish_reason") or ""),
                "reasoning": reasoning_val,
                "reasoning_content": reasoning_content_val,
                "display_kind": str(md.get("display_kind") or ""),
                "display_metadata": parsed_disp_meta,
            }
        )
        if truncated_by:
            break

    head = int(
        state.execute(
            "SELECT COALESCE(MAX(id),0) FROM messages WHERE session_id=?", (state_session_id,)
        ).fetchone()[0]
    )
    live_stream = _live_stream_for_member(
        board,
        tuple(dict.fromkeys(s for s in (state_session_id, member_id, canon_session_id) if s)),
        life=life,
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
        "live_stream": live_stream,
        "source": "hermes state.db",
        "note": (
            "Read-only view of the session Hermes wrote: this reads Hermes' own "
            "state.db, not a copy the plugin keeps. Tool results are off unless "
            "include_tools=true, cut at 600 chars, and the whole answer is capped "
            "at max_bytes."
        ),
    }


@router.get("/transcript")
def transcript(
    viewer: str = "",
    member: str = "",
    scope_id: str = "",
    limit: int = 80,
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
        return _transcript_for_conn(
            bus,
            state,
            board,
            root_id=root_id,
            eff_viewer=eff_viewer,
            member_id=member_id,
            scope_id=scope_id,
            limit=limit,
            after=after,
            include_tools=include_tools,
            max_bytes=max_bytes,
        )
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
