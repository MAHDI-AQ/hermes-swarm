"""Watchdog discovery: live runtime/activity snapshots, partitioned roots, and legacy-root exclusion."""
from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
from typing import Any

from . import retention as _retention
from . import state as _state
from . import sweep as _sweep


def _runtime_snapshot(override: dict[str, Any] | None) -> tuple[dict[str, Any], bool]:
    if override is not None:
        return dict(override), False
    ld = _state._loop_driver()
    if ld is None:
        return {}, False
    if bool(getattr(ld, "_SHUTTING_DOWN", False)):
        return {}, True
    fn = getattr(ld, "get_runtime_liveness_snapshot", None)
    if callable(fn):
        try:
            snap = fn()
            if isinstance(snap, dict):
                return snap, False
        except Exception as exc:
            _state._log.debug("get_runtime_liveness_snapshot failed: %s", exc)
    return {}, False


def _live_activity_map(override: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if override is not None:
        return {str(k): dict(v) for k, v in override.items() if isinstance(v, dict)}
    mod = _state._init_mod()
    if mod is None:
        return {}
    for attr in ("get_live_activity_map", "get_live_activity_snapshot"):
        fn = getattr(mod, attr, None)
        if callable(fn):
            try:
                res = fn()
                if isinstance(res, tuple) and len(res) == 2 and isinstance(res[1], dict):
                    res = res[1]
                if isinstance(res, dict):
                    return {str(k): dict(v) for k, v in res.items() if isinstance(v, dict)}
            except Exception as exc:
                _state._log.debug("watchdog %s failed: %s", attr, exc)
    return {}


def _is_fresh_activity(entry: Any, now_ts: float, *, ctx: Any = None) -> bool:
    if not isinstance(entry, dict):
        return False
    tool = str(entry.get("tool") or "").strip().lower()
    hb_def = _state._stall_threshold("heartbeat_default_s", "HEARTBEAT_DEFAULT_S", ctx)
    hb_long = _state._stall_threshold("heartbeat_long_tool_s", "HEARTBEAT_LONG_TOOL_S", ctx)
    limit = hb_long if tool in _state._LONG_RUNNING_TOOLS else hb_def
    hb = float(entry.get("updated_ts") or entry.get("since_ts") or 0.0)
    return hb > 0.0 and (now_ts - hb) < limit


def _has_live_stream_activity(sid: str, now_ts: float, *, ctx: Any = None) -> bool:
    if not sid:
        return False
    eh = _state._event_hub()
    if eh is None:
        return False
    _ACTIVE_PHASES = ("thinking", "generating", "streaming", "tool", "tools", "tool_running", "awaiting_tool")
    hb_def = _state._stall_threshold("heartbeat_default_s", "HEARTBEAT_DEFAULT_S", ctx)
    hb_long = _state._stall_threshold("heartbeat_long_tool_s", "HEARTBEAT_LONG_TOOL_S", ctx)

    # Check unbounded active-turn liveness table FIRST so >128 concurrent agents never suffer LRU eviction stalls.
    meta_fn = getattr(eh, "stream_active_turn_meta", None)
    if not callable(meta_fn):
        store = getattr(eh, "LIVE_MEMBER_STREAM", None)
        meta_fn = getattr(store, "active_turn_meta", None) if store is not None else None
    if callable(meta_fn):
        with contextlib.suppress(Exception):
            meta = meta_fn(sid)
            if isinstance(meta, dict):
                phase = str(meta.get("phase") or "").strip().lower()
                has_tools = bool(meta.get("has_active_tools"))
                if phase in _ACTIVE_PHASES or has_tools:
                    upd = float(meta.get("updated_ts") or meta.get("turn_started_ts") or 0.0)
                    if upd > 0.0:
                        tool_name = str(meta.get("active_tool_name") or "").strip().lower()
                        is_long = tool_name in _state._LONG_RUNNING_TOOLS
                        if not is_long:
                            tool_names = meta.get("active_tool_names") or ()
                            is_long = any(
                                str(t or "").strip().lower() in _state._LONG_RUNNING_TOOLS
                                for t in tool_names
                            )
                        limit = hb_long if is_long else hb_def
                        if (now_ts - upd) < limit:
                            return True

    snap_fn = getattr(eh, "stream_snapshot", None)
    if not callable(snap_fn):
        return False
    with contextlib.suppress(Exception):
        snap = snap_fn(sid)
        if not isinstance(snap, dict):
            return False
        phase = str(snap.get("phase") or "").strip().lower()
        active_tools = snap.get("active_tools")
        has_tools = isinstance(active_tools, dict) and bool(active_tools)
        if phase not in _ACTIVE_PHASES and not has_tools:
            return False
        upd = float(snap.get("updated_ts") or snap.get("turn_started_ts") or 0.0)
        if upd <= 0.0:
            return False
        tool_name = str(snap.get("active_tool_name") or "").strip().lower()
        is_long = tool_name in _state._LONG_RUNNING_TOOLS
        if not is_long and has_tools:
            is_long = any(
                str((t or {}).get("tool_name") or (t or {}).get("name") or "").strip().lower() in _state._LONG_RUNNING_TOOLS
                for t in active_tools.values()
                if isinstance(t, dict)
            )
        limit = hb_long if is_long else hb_def
        return (now_ts - upd) < limit
    return False


def _session_is_live(
    scope_id: str,
    member: dict[str, Any] | None,
    session_id: str,
    rt: dict[str, Any],
    act_map: dict[str, dict[str, Any]],
    now_ts: float,
    *,
    ctx: Any = None,
) -> bool:
    cands = [str(session_id or "").strip()]
    if member is not None:
        cands.extend(
            str(member.get(k) or "").strip()
            for k in ("child_session", "tip_session_id", "subagent_id")
        )
    sids = {c for c in cands if c}
    if not sids:
        return False
    active_sessions = {str(x) for x in (rt.get("active_sessions") or ()) if x}
    sub_reg = {str(x) for x in (rt.get("subagent_registry_active") or ()) if x}
    active_runners = rt.get("active_runners") or ()
    queued = rt.get("queued_wakes") or ()
    cooldown = rt.get("cooldown_timers") or ()
    for sid in sids:
        if sid in active_sessions or sid in sub_reg:
            return True
        if _is_fresh_activity(act_map.get(sid), now_ts, ctx=ctx):
            return True
        if _has_live_stream_activity(sid, now_ts, ctx=ctx):
            return True
        if (scope_id, sid) in active_runners or sid in active_runners:
            return True
        if (scope_id, sid) in queued or sid in queued:
            return True
        if (scope_id, sid) in cooldown or sid in cooldown:
            return True
    return False


def _has_queued_or_cooldown(scope_id: str, member: dict[str, Any] | None, session_id: str, rt: dict[str, Any]) -> bool:
    sids = {str(session_id or "").strip()}
    if member is not None:
        for k in ("child_session", "tip_session_id"):
            v = str(member.get(k) or "").strip()
            if v:
                sids.add(v)
    queued = rt.get("queued_wakes") or ()
    cooldown = rt.get("cooldown_timers") or ()
    return any((scope_id, sid) in queued or sid in queued or (scope_id, sid) in cooldown or sid in cooldown for sid in sids if sid)


def _sweep_once_from_disk(
    local_stop: threading.Event | None = None,
    *,
    db_path: str | os.PathLike[str] | None = None,
) -> list[dict[str, Any]] | None:
    if _state._STOP_EVENT.is_set() or (local_stop is not None and local_stop.is_set()):
        return None
    b = _state._bus()
    if b is None:
        return None
    targets: list[str] = []
    if db_path is not None and str(os.fspath(db_path)).strip():
        cand = str(os.fspath(db_path)).strip()
        if os.path.isfile(cand) and b.has_open_scopes(cand):
            targets.append(cand)
    else:
        seen_targets: set[str] = set()
        # The default (base) bus DB is the pre-partition legacy root: only an explicit
        # override may sweep it, never lineage leftovers from old single-DB runs.
        env_ov = str(os.environ.get("HERMES_SWARM_DB_PATH") or "").strip()
        default_norm = ""
        if not env_ov:
            db_fn = getattr(b, "db_path", None)
            if callable(db_fn):
                try:
                    default_norm = os.path.normcase(os.path.abspath(str(db_fn())))
                except Exception:
                    default_norm = ""
        lineage_fn = getattr(b, "lineage_active_roots", None)
        if callable(lineage_fn):
            try:
                for entry in lineage_fn(state="open"):
                    p = str((entry or {}).get("db_path") or "").strip()
                    if not p or not os.path.isfile(p):
                        continue
                    norm_p = os.path.normcase(os.path.abspath(p))
                    if default_norm and norm_p == default_norm:
                        continue
                    if norm_p not in seen_targets and b.has_open_scopes(p):
                        seen_targets.add(norm_p)
                        targets.append(p)
            except Exception as exc:
                _state._log.debug("watchdog lineage_active_roots failed: %s", exc)
        if env_ov and os.path.isfile(env_ov) and b.has_open_scopes(env_ov):
            norm_ov = os.path.normcase(os.path.abspath(env_ov))
            if norm_ov not in seen_targets:
                seen_targets.add(norm_ov)
                targets.append(env_ov)
    if not targets:
        _retention._maybe_idle_retention_pass(db_path)
        return None
    if not _state._SWEEP_LOCK.acquire(blocking=False):
        return None
    all_actions: list[dict[str, Any]] = []
    try:
        for target_db in targets:
            if _state._STOP_EVENT.is_set() or (local_stop is not None and local_stop.is_set()):
                break
            conn: sqlite3.Connection | None = None
            try:
                conn = b.connect(target_db, pooled=False)
                all_actions.extend(_sweep.run_once(conn, ctx=_state._get_ctx()) or [])
            except Exception as exc:
                with _state._STATE_LOCK:
                    _state._STATS["last_error"] = str(exc)
                _state._log.debug("watchdog sweep error (%s): %s", target_db, exc)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        return all_actions
    finally:
        _state._SWEEP_LOCK.release()
