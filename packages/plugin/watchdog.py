"""Google-Swarm-style deterministic anti-stall monitor (zero LLM overhead while healthy)."""
from __future__ import annotations

import collections
import contextlib
import importlib
import importlib.util
import inspect
import json
import logging
import os
import sqlite3
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any

_log = logging.getLogger("hermes_swarm.watchdog")

POLL_DEFAULT_S = 10.0
SCOPE_GRACE_S = 20.0
MEMBER_START_GRACE_S = 15.0
ZOMBIE_ACTIVE_STALE_S = 45.0
ALL_PARKED_STALE_S = 35.0
PARKED_ACTIVE_STEP_STALE_S = 30.0
UNREAD_MENTION_STALE_S = 30.0
PENDING_WAKE_STALE_S = 15.0
STALE_ESC_S = 60.0
IDLE_ABANDONMENT_S = 86400.0
HEARTBEAT_DEFAULT_S = 120.0
HEARTBEAT_LONG_TOOL_S = 300.0
WAL_MAINT_INTERVAL_S = 60.0
WAL_PASSIVE_THRESHOLD_BYTES = 16 * 1024 * 1024
NUDGE_BACKOFF_1_TO_2_S = 30.0
NUDGE_BACKOFF_2_TO_ESC_S = 60.0
MAX_NUDGES_PER_TARGET = 2
_LONG_RUNNING_TOOLS = frozenset({"terminal", "browser_exec", "execute_code"})
_BUDGETS_MAX = 2048
_BOOT_TS = time.time()
_STANDALONE_PKG = "_hermes_swarm_plugin_pkg"
_DEFAULT_THRESHOLDS: dict[str, float] = {
    "poll_s": POLL_DEFAULT_S,
    "scope_grace_s": SCOPE_GRACE_S,
    "member_start_grace_s": MEMBER_START_GRACE_S,
    "zombie_active_stale_s": ZOMBIE_ACTIVE_STALE_S,
    "all_parked_stale_s": ALL_PARKED_STALE_S,
    "parked_active_step_stale_s": PARKED_ACTIVE_STEP_STALE_S,
    "unread_mention_stale_s": UNREAD_MENTION_STALE_S,
    "pending_wake_stale_s": PENDING_WAKE_STALE_S,
    "stale_esc_s": STALE_ESC_S,
    "idle_abandonment_s": IDLE_ABANDONMENT_S,
    "heartbeat_default_s": HEARTBEAT_DEFAULT_S,
    "heartbeat_long_tool_s": HEARTBEAT_LONG_TOOL_S,
    "nudge_backoff_1_to_2_s": NUDGE_BACKOFF_1_TO_2_S,
    "nudge_backoff_2_to_esc_s": NUDGE_BACKOFF_2_TO_ESC_S,
}

try:
    from . import path_utils as _path_utils
except Exception:  # pragma: no cover
    _path_utils = None  # type: ignore[assignment]

_STATE_LOCK = threading.RLock()
_SWEEP_LOCK = threading.Lock()
_COND = threading.Condition()
_STOP_EVENT = threading.Event()
_THREAD_STOP: threading.Event | None = None
_WAKE_PENDING = False
_THREAD: threading.Thread | None = None
_CTX: Any = None
_POLL_S = POLL_DEFAULT_S
_BUDGETS: collections.OrderedDict[tuple[Any, ...], dict[str, Any]] = collections.OrderedDict()
_FROZEN_NOTIFIED: collections.OrderedDict[tuple[str, int, int], float] = collections.OrderedDict()
_LAST_WAL_CHECK_TS: dict[str, float] = {}
_STATS: dict[str, Any] = {
    "sweeps": 0,
    "actions": 0,
    "last_sweep_ts": 0.0,
    "last_error": "",
    "last_actions": [],
}


def _resolve_mod(name: str) -> Any:
    if _path_utils is not None:
        loader = getattr(_path_utils, "load_sibling_module", None)
        if callable(loader):
            try:
                loaded = loader(
                    name,
                    package=__package__ or "",
                    anchor_file=__file__,
                    standalone_pkg=_STANDALONE_PKG,
                    sibling_aliases=("bus", "watchdog", "event_hub", "policies", "store_schema", "schemas", "loop_driver"),
                )
                if loaded is not None:
                    return loaded
            except Exception:
                pass
    pkg = __package__ or ""
    if pkg:
        cand = sys.modules.get(f"{pkg}.{name}")
        if cand is not None:
            return cand
    for key in (name, f"hermes_swarm_{name}", f"packages.plugin.{name}", f"swarm_bus_test_pkg.{name}", f"{_STANDALONE_PKG}.{name}"):
        cand = sys.modules.get(key)
        if cand is not None:
            return cand
    if pkg:
        try:
            return importlib.import_module(f".{name}", package=pkg)
        except Exception:
            pass
    plugin_dir = Path(__file__).resolve().parent
    fp = plugin_dir / f"{name}.py"
    if not fp.is_file():
        return None
    eff_pkg = pkg
    if not eff_pkg:
        eff_pkg = _STANDALONE_PKG
        if eff_pkg not in sys.modules:
            pkg_mod = types.ModuleType(eff_pkg)
            pkg_mod.__path__ = [str(plugin_dir)]
            pkg_mod.__package__ = eff_pkg
            sys.modules[eff_pkg] = pkg_mod
        for sib in ("bus", "watchdog", "event_hub", "policies", "store_schema", "schemas"):
            loaded = sys.modules.get(sib) or sys.modules.get(f"hermes_swarm_{sib}")
            if loaded is not None:
                sys.modules.setdefault(f"{eff_pkg}.{sib}", loaded)
    modname = f"{eff_pkg}.{name}"
    spec = importlib.util.spec_from_file_location(modname, fp)
    if spec is not None and spec.loader is not None:
        mod = importlib.util.module_from_spec(spec)
        sys.modules[modname] = mod
        spec.loader.exec_module(mod)
        return mod
    return None


def _stall_threshold(key: str, global_name: str, ctx: Any = None) -> float:
    """Resolve stall threshold, honoring test monkeypatches first, then ctx config, then default."""
    cur_global = float(globals().get(global_name, _DEFAULT_THRESHOLDS.get(key, 10.0)))
    shipped = float(_DEFAULT_THRESHOLDS.get(key, cur_global))
    if abs(cur_global - shipped) > 1e-9:
        return max(0.05, cur_global)
    eff_ctx = ctx if ctx is not None else _get_ctx()
    if eff_ctx is not None and hasattr(eff_ctx, "get_config"):
        for cfg_key in (f"watchdog_{key}", key):
            with contextlib.suppress(Exception):
                raw = eff_ctx.get_config(cfg_key, None)
                if raw is not None and not isinstance(raw, bool):
                    val = float(raw)
                    if val > 0.0:
                        return val
    return max(0.05, cur_global)


def _bus():
    return _resolve_mod("bus")


def _loop_driver():
    return _resolve_mod("loop_driver")


def _event_hub():
    return _resolve_mod("event_hub")


def _init_mod():
    pkg = __package__ or ""
    if pkg:
        cand = sys.modules.get(pkg)
        if cand is not None and not getattr(cand, "__swarm_test_placeholder__", False):
            return cand
    for key in ("hermes_swarm", "packages.plugin", "__init__", "hermes_plugin_hermes_swarm"):
        cand = sys.modules.get(key)
        if cand is not None and not getattr(cand, "__swarm_test_placeholder__", False):
            return cand
    return None


def _parse_json_obj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    try:
        val = json.loads(raw or "{}")
        return val if isinstance(val, dict) else {}
    except Exception:
        return {}


def _get_ctx() -> Any:
    with _STATE_LOCK:
        return _CTX


def set_plugin_ctx(ctx: Any) -> None:
    """Bind the Hermes PluginContext cleanly for watchdog-triggered owner/child wakes."""
    global _CTX
    with _STATE_LOCK:
        _CTX = ctx


def nudge_wakeup() -> None:
    """Wake the background watchdog thread early without resetting poll timer permanently."""
    global _WAKE_PENDING
    with _COND:
        _WAKE_PENDING = True
        _COND.notify_all()


def get_status() -> dict[str, Any]:
    with _STATE_LOCK:
        th = _THREAD
        alive = bool(th is not None and th.is_alive())
        return {
            "running": alive and not _STOP_EVENT.is_set(),
            "thread_alive": alive,
            "poll_s": float(_POLL_S),
            "sweeps": int(_STATS["sweeps"]),
            "actions": int(_STATS["actions"]),
            "last_sweep_ts": float(_STATS["last_sweep_ts"]),
            "last_error": str(_STATS["last_error"]),
            "last_actions": list(_STATS["last_actions"]),
            "budgets_count": len(_BUDGETS),
        }


def _emit_hub_event(
    scope_id: str,
    root_swarm_id: str,
    session_id: str,
    action: dict[str, Any],
    *,
    root_owner_session: str = "",
) -> None:
    try:
        eh = _event_hub()
        hub = getattr(eh, "EVENT_HUB", None) if eh is not None else None
        if hub is not None and callable(getattr(hub, "publish", None)):
            pub_kw: dict[str, Any] = {
                "root_swarm_id": str(root_swarm_id or scope_id),
                "scope_id": str(scope_id),
                "session_id": str(session_id or ""),
                "payload": dict(action),
            }
            if root_owner_session:
                with contextlib.suppress(Exception):
                    if "root_owner_session" in inspect.signature(hub.publish).parameters:
                        pub_kw["root_owner_session"] = str(root_owner_session)
            hub.publish("watchdog.action", **pub_kw)
    except Exception as exc:
        _log.debug("watchdog event publish skipped: %s", exc)


def _runtime_snapshot(override: dict[str, Any] | None) -> tuple[dict[str, Any], bool]:
    if override is not None:
        return dict(override), False
    ld = _loop_driver()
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
            _log.debug("get_runtime_liveness_snapshot failed: %s", exc)
    return {}, False


def _live_activity_map(override: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if override is not None:
        return {str(k): dict(v) for k, v in override.items() if isinstance(v, dict)}
    mod = _init_mod()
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
                _log.debug("watchdog %s failed: %s", attr, exc)
    return {}


def _is_fresh_activity(entry: Any, now_ts: float, *, ctx: Any = None) -> bool:
    if not isinstance(entry, dict):
        return False
    tool = str(entry.get("tool") or "").strip().lower()
    hb_def = _stall_threshold("heartbeat_default_s", "HEARTBEAT_DEFAULT_S", ctx)
    hb_long = _stall_threshold("heartbeat_long_tool_s", "HEARTBEAT_LONG_TOOL_S", ctx)
    limit = hb_long if tool in _LONG_RUNNING_TOOLS else hb_def
    hb = float(entry.get("updated_ts") or entry.get("since_ts") or 0.0)
    return hb > 0.0 and (now_ts - hb) < limit


def _has_live_stream_activity(sid: str, now_ts: float, *, ctx: Any = None) -> bool:
    if not sid:
        return False
    eh = _event_hub()
    if eh is None:
        return False
    _ACTIVE_PHASES = ("thinking", "generating", "streaming", "tool", "tools", "tool_running", "awaiting_tool")
    hb_def = _stall_threshold("heartbeat_default_s", "HEARTBEAT_DEFAULT_S", ctx)
    hb_long = _stall_threshold("heartbeat_long_tool_s", "HEARTBEAT_LONG_TOOL_S", ctx)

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
                        is_long = tool_name in _LONG_RUNNING_TOOLS
                        if not is_long:
                            tool_names = meta.get("active_tool_names") or ()
                            is_long = any(
                                str(t or "").strip().lower() in _LONG_RUNNING_TOOLS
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
        is_long = tool_name in _LONG_RUNNING_TOOLS
        if not is_long and has_tools:
            is_long = any(
                str((t or {}).get("tool_name") or (t or {}).get("name") or "").strip().lower() in _LONG_RUNNING_TOOLS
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


def _is_superseded_step(step: dict[str, Any], all_steps: list[dict[str, Any]]) -> bool:
    """Return True when a failed, blocked, or frozen waiting step was replaced by a newer step on the same lane/session."""
    pkt = _parse_json_obj(step.get("work_packet_json"))
    if pkt.get("superseded_by"):
        return True
    st = str(step.get("status") or "").lower()
    esc = _parse_json_obj(step.get("escalation_json"))
    is_frozen_wait = st == "waiting" and (
        bool(esc.get("frozen"))
        or (str(esc.get("state") or "") == "open" and "frozen after" in str(esc.get("question") or "").lower())
    )
    if st not in ("failed", "blocked") and not is_frozen_wait:
        return False
    cur_id = int(step.get("step_id") or 0)
    lane = str(step.get("lane_key") or pkt.get("lane_key") or step.get("name") or "").strip().lower()
    cs = str(step.get("child_session") or "").strip()
    for other in all_steps:
        o_id = int(other.get("step_id") or 0)
        if o_id <= cur_id:
            continue
        o_st = str(other.get("status") or "").lower()
        o_esc = _parse_json_obj(other.get("escalation_json"))
        o_frozen_wait = o_st == "waiting" and bool(o_esc.get("frozen"))
        if o_st not in ("pending", "active", "waiting", "done") or o_frozen_wait:
            continue
        o_pkt = _parse_json_obj(other.get("work_packet_json"))
        o_lane = str(other.get("lane_key") or o_pkt.get("lane_key") or other.get("name") or "").strip().lower()
        o_cs = str(other.get("child_session") or "").strip()
        if (lane and o_lane and lane == o_lane) or (cs and o_cs and cs == o_cs):
            return True
    return False


def _scope_progress_epoch(conn: sqlite3.Connection, scope_id: str, steps: list[dict[str, Any]]) -> tuple[int, tuple[tuple[int, str, int], ...]]:
    """Compute execution-only progress epoch (never reset by raw chat messages or wake state flips)."""
    row_art = conn.execute(
        "SELECT COALESCE(MAX(id), 0) AS n FROM artifacts "
        "WHERE scope_id=? AND type IN ('delta', 'verdict', 'evidence', 'context_pack', 'scope_digest', 'report')",
        (scope_id,),
    ).fetchone()
    max_art = int(row_art["n"]) if row_art else 0
    step_sig = tuple((int(s["step_id"]), str(s.get("status") or ""), int(s.get("attempt") or 1)) for s in steps)
    return (max_art, step_sig)


def _last_scope_activity_ts(conn: sqlite3.Connection, scope: dict[str, Any]) -> float:
    sid = str(scope["scope_id"])
    vals = [float(scope.get("created_ts") or 0.0)]
    for sql in (
        "SELECT COALESCE(MAX(ts), 0.0) FROM messages WHERE scope_id=?",
        "SELECT COALESCE(MAX(MAX(COALESCE(last_seen_ts, 0.0), COALESCE(last_turn_end_ts, 0.0), COALESCE(stopped_ts, 0.0), COALESCE(started_ts, 0.0))), 0.0) FROM roster WHERE scope_id=?",
        "SELECT COALESCE(MAX(MAX(COALESCE(started_ts, 0.0), COALESCE(ended_ts, 0.0))), 0.0) FROM steps WHERE scope_id=?",
        "SELECT COALESCE(MAX(created_ts), 0.0) FROM artifacts WHERE scope_id=?",
    ):
        try:
            r = conn.execute(sql, (sid,)).fetchone()
            if r and r[0] is not None:
                vals.append(float(r[0]))
        except sqlite3.Error:
            pass
    return max(vals) if vals else 0.0


def _active_coordinator(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    exclude: set[str] | tuple[str, ...] = (),
    rt: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    excl = {str(x) for x in exclude if x}
    for r in conn.execute(
        "SELECT * FROM roster WHERE scope_id=? AND state NOT IN ('retired', 'spawning', 'error')"
        " AND lower(role_profile) IN ('coordinator', 'lead') ORDER BY started_ts ASC",
        (scope_id,),
    ).fetchall():
        d = dict(r)
        cs = str(d.get("child_session") or "")
        if cs and cs not in excl:
            return d
    return None


def _parent_coordinator_or_owner(
    conn: sqlite3.Connection,
    scope: dict[str, Any],
    *,
    exclude: set[str] | tuple[str, ...] = (),
) -> tuple[str, str, str]:
    """Walk ancestor scopes returning (session_id, target_scope_id, level_label) for the first non-retired coordinator or owner."""
    b = _bus()
    excl = {str(x) for x in exclude if x}
    seen = {str(scope["scope_id"])}
    pid = scope.get("parent_scope_id")
    while pid and str(pid) not in seen:
        seen.add(str(pid))
        psc = b.scope_get(conn, str(pid))
        if psc is None:
            break
        if int(psc.get("depth") or 0) <= 0:
            p_own = str(psc.get("owner_session") or "")
            if p_own and p_own not in excl:
                return p_own, str(psc["scope_id"]), "primary"
            break
        p_coord = _active_coordinator(conn, str(psc["scope_id"]), exclude=excl)
        if p_coord is not None:
            return str(p_coord["child_session"]), str(psc["scope_id"]), "parent_coordinator"
        p_own = str(psc.get("owner_session") or "")
        if p_own and p_own not in excl:
            pm = b.member_row(conn, str(psc["scope_id"]), p_own)
            if pm is None or pm.get("state") != "retired":
                return p_own, str(psc["scope_id"]), "parent_coordinator"
        pid = psc.get("parent_scope_id")
    return "", "", ""


def _resolve_unsticker_target(
    conn: sqlite3.Connection,
    scope: dict[str, Any],
    root_scope: dict[str, Any],
    *,
    exclude: set[str] | tuple[str, ...] = (),
) -> tuple[str, str, str]:
    """Pick the ONE highest-leverage non-retired unsticker: active coordinator -> parent coord -> primary owner."""
    sid = str(scope["scope_id"])
    excl = {str(x) for x in exclude if x}
    coord = _active_coordinator(conn, sid, exclude=excl)
    if coord is not None:
        return str(coord["child_session"]), sid, "coordinator"
    p_sid, p_scope, p_tier = _parent_coordinator_or_owner(conn, scope, exclude=excl)
    if p_sid:
        return p_sid, p_scope, p_tier
    if int(scope.get("depth") or 0) > 0:
        s_own = str(scope.get("owner_session") or "")
        if s_own and s_own not in excl:
            sm = _bus().member_row(conn, sid, s_own)
            if sm is None or sm.get("state") != "retired":
                return s_own, sid, "coordinator"
    root_owner = str(root_scope.get("owner_session") or scope.get("owner_session") or "")
    if root_owner and root_owner not in excl:
        return root_owner, str(root_scope.get("scope_id") or sid), "primary"
    return "", "", ""


def _budget_get(key: tuple[Any, ...]) -> dict[str, Any] | None:
    with _STATE_LOCK:
        entry = _BUDGETS.get(key)
        if entry is not None:
            _BUDGETS.move_to_end(key)
            return dict(entry)
        return None


def _budget_put(key: tuple[Any, ...], data: dict[str, Any]) -> None:
    with _STATE_LOCK:
        _BUDGETS[key] = dict(data)
        _BUDGETS.move_to_end(key)
        while len(_BUDGETS) > _BUDGETS_MAX:
            _BUDGETS.popitem(last=False)


def purge_scope_budgets(scope_id: str) -> int:
    """Drop in-memory watchdog nudge budgets for scope_id on cancel/close."""
    sid = str(scope_id or "").strip()
    if not sid:
        return 0
    removed = 0
    with _STATE_LOCK:
        for k in [k for k in _BUDGETS if k and k[0] == sid]:
            _BUDGETS.pop(k, None)
            removed += 1
        for fk in [fk for fk in _FROZEN_NOTIFIED if fk and fk[0] == sid]:
            _FROZEN_NOTIFIED.pop(fk, None)
    return removed


def _freeze_key(scope_id: str, step_id: int, attempt: int) -> tuple[str, int, int]:
    return (str(scope_id), int(step_id or 0), max(1, int(attempt or 1)))


def _is_freeze_notified(conn: sqlite3.Connection, scope_id: str, step_id: int, attempt: int) -> bool:
    fk = _freeze_key(scope_id, step_id, attempt)
    with _STATE_LOCK:
        if fk in _FROZEN_NOTIFIED:
            _FROZEN_NOTIFIED.move_to_end(fk)
            return True
    b = _bus()
    wd_get = getattr(b, "scope_watchdog_state_get", None) if b is not None else None
    if callable(wd_get):
        with contextlib.suppress(Exception):
            st = wd_get(conn, scope_id) or {}
            fn_map = st.get("frozen_notified")
            tok = f"{fk[1]}:{fk[2]}"
            if isinstance(fn_map, dict) and tok in fn_map:
                with _STATE_LOCK:
                    _FROZEN_NOTIFIED[fk] = float(fn_map[tok] or 0.0)
                    _FROZEN_NOTIFIED.move_to_end(fk)
                    while len(_FROZEN_NOTIFIED) > _BUDGETS_MAX:
                        _FROZEN_NOTIFIED.popitem(last=False)
                return True
    return False


def _mark_freeze_notified(conn: sqlite3.Connection, scope_id: str, step_id: int, attempt: int, now_ts: float) -> None:
    fk = _freeze_key(scope_id, step_id, attempt)
    with _STATE_LOCK:
        _FROZEN_NOTIFIED[fk] = float(now_ts)
        _FROZEN_NOTIFIED.move_to_end(fk)
        while len(_FROZEN_NOTIFIED) > _BUDGETS_MAX:
            _FROZEN_NOTIFIED.popitem(last=False)
    b = _bus()
    wd_get = getattr(b, "scope_watchdog_state_get", None) if b is not None else None
    wd_set = getattr(b, "scope_watchdog_state_set", None) if b is not None else None
    if callable(wd_get) and callable(wd_set):
        with contextlib.suppress(Exception):
            st = dict(wd_get(conn, scope_id) or {})
            fn_map = dict(st.get("frozen_notified") or {})
            fn_map[f"{fk[1]}:{fk[2]}"] = float(now_ts)
            if len(fn_map) > 512:
                for old_k in list(fn_map.keys())[:-512]:
                    fn_map.pop(old_k, None)
            st["frozen_notified"] = fn_map
            wd_set(conn, scope_id, st)


def _epoch_token(epoch: Any) -> str:
    try:
        return json.dumps(epoch, separators=(",", ":"), sort_keys=True)
    except Exception:
        return repr(epoch)


def _budget_load(conn: sqlite3.Connection, scope_id: str, epoch: Any, target: str) -> dict[str, Any] | None:
    key = (scope_id, epoch, target)
    ram = _budget_get(key)
    if ram is not None:
        return ram
    b = _bus()
    wd_get = getattr(b, "scope_watchdog_state_get", None) if b is not None else None
    if not callable(wd_get):
        return None
    try:
        st = wd_get(conn, scope_id) or {}
    except Exception:
        return None
    if not isinstance(st, dict) or st.get("epoch") != _epoch_token(epoch):
        return None
    targets = st.get("targets")
    if isinstance(targets, dict) and isinstance(targets.get(target), dict):
        entry = dict(targets[target])
        _budget_put(key, entry)
        return entry
    return None


def _budget_save(conn: sqlite3.Connection, scope_id: str, epoch: Any, target: str, data: dict[str, Any]) -> None:
    _budget_put((scope_id, epoch, target), data)
    b = _bus()
    wd_get = getattr(b, "scope_watchdog_state_get", None) if b is not None else None
    wd_set = getattr(b, "scope_watchdog_state_set", None) if b is not None else None
    if not (callable(wd_get) and callable(wd_set)):
        return
    try:
        tok = _epoch_token(epoch)
        st = dict(wd_get(conn, scope_id) or {})
        if st.get("epoch") != tok:
            st = {"epoch": tok, "targets": {}, "muted": bool(st.get("muted"))}
        targets = dict(st.get("targets") or {})
        targets[str(target)] = dict(data)
        st["targets"] = targets
        wd_set(conn, scope_id, st)
    except Exception as exc:
        _log.debug("watchdog state persist skipped (%s): %s", scope_id, exc)


def _next_escalated_target(
    conn: sqlite3.Connection,
    scope: dict[str, Any],
    root_scope: dict[str, Any],
    cur_session: str,
    cur_tier: str,
    *,
    visited: set[str],
) -> tuple[str, str, str]:
    sid = str(scope["scope_id"])
    root_id = str(root_scope.get("scope_id") or sid)
    root_owner = str(root_scope.get("owner_session") or scope.get("owner_session") or "")
    excl = visited | {cur_session}
    if cur_tier in ("worker", ""):
        coord = _active_coordinator(conn, sid, exclude=excl)
        if coord is not None:
            return str(coord["child_session"]), sid, "coordinator"
    if cur_tier in ("worker", "coordinator", ""):
        p_sid, p_scope, p_tier = _parent_coordinator_or_owner(conn, scope, exclude=excl)
        if p_sid:
            return p_sid, p_scope, p_tier
    if root_owner and root_owner not in excl:
        return root_owner, root_id, "primary"
    return "", "", "human"


def _has_busy_child_scope(
    conn: sqlite3.Connection,
    scope_id: str,
    rt: dict[str, Any],
    act_map: dict[str, dict[str, Any]],
    now_ts: float,
) -> bool:
    b = _bus()
    for ch in conn.execute(
        "SELECT * FROM scopes WHERE parent_scope_id=? AND state='open' AND closed_ts IS NULL",
        (scope_id,),
    ).fetchall():
        ch_d = dict(ch)
        ch_id = str(ch_d["scope_id"])
        if _last_scope_activity_ts(conn, ch_d) >= now_ts - ALL_PARKED_STALE_S:
            return True
        for rm in b.roster_list(conn, ch_id):
            if str(rm.get("state") or "").lower() != "retired" and (
                _session_is_live(ch_id, rm, str(rm.get("child_session") or ""), rt, act_map, now_ts)
                or _has_queued_or_cooldown(ch_id, rm, str(rm.get("child_session") or ""), rt)
            ):
                return True
    return False


def _step_summary_text(scope: dict[str, Any], steps: list[dict[str, Any]]) -> str:
    done_n = sum(1 for s in steps if s.get("status") == "done")
    parts = [f"{s.get('name') or s.get('role_profile') or 'task'} ({s.get('status')})" for s in steps[:12]]
    if len(steps) > 12:
        parts.append(f"+{len(steps) - 12} more")
    return f"{done_n}/{len(steps)} tasks complete ({', '.join(parts)})"


def _send_nudge_action(
    conn: sqlite3.Connection,
    scope: dict[str, Any],
    root_scope: dict[str, Any],
    *,
    target_session: str,
    target_scope_id: str,
    tier: str,
    rule: str,
    message: str,
    ctx: Any = None,
    step_id: int = 0,
    ticket: int = 0,
    use_replay: bool = False,
) -> dict[str, Any]:
    ld = _loop_driver()
    b = _bus()
    root_id = str(root_scope.get("scope_id") or scope.get("root_swarm_id") or scope["scope_id"])
    scope_id = str(scope["scope_id"])
    root_owner = str(root_scope.get("owner_session") or scope.get("owner_session") or "")
    if ld is None:
        return {"ok": False, "error": "loop_driver unavailable"}
    if use_replay and callable(getattr(ld, "replay_pending_wakes", None)):
        res = ld.replay_pending_wakes(conn, root_id, ctx=ctx)
        return {"ok": True, "method": "replay_pending_wakes", "results": res}
    t_member = b.member_row(conn, target_scope_id or scope_id, target_session) or b.roster_find_in_tree(conn, root_id, target_session)
    is_owner_or_primary = (tier == "primary" or target_session == root_owner or t_member is None)
    if is_owner_or_primary:
        fn = getattr(ld, "notify_owner_or_wake", None)
        if not callable(fn):
            return {"ok": False, "error": "notify_owner_or_wake unavailable"}
        aud = "primary" if (target_session == root_owner or tier == "primary") else "coordinator"
        kw: dict[str, Any] = {
            "ctx": ctx,
            "audience": aud,
            "ticket": 0,
            "step_id": int(step_id or 0),
        }
        try:
            if "bypass_dedup" in inspect.signature(fn).parameters:
                kw["bypass_dedup"] = True
        except Exception:
            pass
        return fn(conn, root_id, target_scope_id or scope_id, target_session, message, **kw)
    fn = getattr(ld, "wake_teammate", None)
    if not callable(fn):
        return {"ok": False, "error": "wake_teammate unavailable"}
    return fn(
        root_id,
        str(t_member["scope_id"]),
        str(t_member["child_session"]),
        message,
        ctx=ctx,
        conn=conn,
        reason=f"watchdog_{rule}",
        step_id=int(step_id or 0),
        ticket=int(ticket or 0),
        allow_stand_in=True,
    )


def _dispatch_with_ladder(
    conn: sqlite3.Connection,
    scope: dict[str, Any],
    root_scope: dict[str, Any],
    progress_epoch: tuple[Any, ...],
    *,
    initial_target: str,
    initial_scope_id: str,
    initial_tier: str,
    rule: str,
    message: str,
    escalated_message_fn: Any = None,
    now_ts: float,
    ctx: Any = None,
    step_id: int = 0,
    ticket: int = 0,
    use_replay: bool = False,
) -> tuple[dict[str, Any] | None, bool]:
    """Execute bounded single-unsticker nudge (max 2 w/ 30s->60s backoff) and escalate one tier on exhaustion."""
    scope_id = str(scope["scope_id"])
    root_id = str(root_scope.get("scope_id") or scope.get("root_swarm_id") or scope_id)
    root_owner = str(root_scope.get("owner_session") or scope.get("owner_session") or "")
    cur_target = initial_target
    cur_scope = initial_scope_id or scope_id
    cur_tier = initial_tier or "worker"
    visited: set[str] = set()
    was_escalated = False

    while True:
        if not cur_target or cur_tier == "human":
            # Root primary exhausted nudge budget -> emit ONE human escalation, persist muted state (preserving open escalation card), NEVER wake Primary LLM!
            b = _bus()
            if not b.scope_has_open_human_escalation(conn, scope_id):
                q = "[Watchdog Pause] The team stopped making progress after automated nudges across all levels. User guidance is needed to continue."
                esc = b.escalation_open(conn, scope_id, asked_by=root_owner, question=q, audience="human")
                esc_mid = int(esc.get("message_id") or 0)
                wd_get = getattr(b, "scope_watchdog_state_get", None)
                wd_set = getattr(b, "scope_watchdog_state_set", None)
                if callable(wd_get) and callable(wd_set):
                    with contextlib.suppress(Exception):
                        st_wd = dict(wd_get(conn, scope_id) or {})
                        st_wd["muted"] = True
                        st_wd["paused_msg_id"] = esc_mid
                        wd_set(conn, scope_id, st_wd)
                act = {
                    "rule": f"{rule}_human_pause",
                    "scope_id": scope_id,
                    "target_session": "human",
                    "tier": "human",
                    "message_id": esc_mid,
                }
                _emit_hub_event(scope_id, root_id, root_owner, act, root_owner_session=root_owner)
                return act, False
            return None, True

        visited.add(cur_target)
        entry = _budget_load(conn, scope_id, progress_epoch, cur_target)
        count = int(entry.get("count") or 0) if entry else 0
        last_ts = float(entry.get("last_nudge_ts") or 0.0) if entry else 0.0
        already_esc = bool(entry.get("escalated")) if entry else False

        if not already_esc:
            if count == 0:
                msg = escalated_message_fn(cur_target, cur_tier) if (was_escalated and callable(escalated_message_fn)) else message
                res = _send_nudge_action(
                    conn, scope, root_scope,
                    target_session=cur_target, target_scope_id=cur_scope, tier=cur_tier,
                    rule=rule, message=msg, ctx=ctx, step_id=step_id, ticket=ticket,
                    use_replay=use_replay and not was_escalated,
                )
                _budget_save(conn, scope_id, progress_epoch, cur_target, {"count": 1, "last_nudge_ts": now_ts, "escalated": False})
                act = {
                    "rule": rule if not was_escalated else f"{rule}_escalated",
                    "scope_id": scope_id,
                    "target_session": cur_target,
                    "tier": cur_tier,
                    "nudge": 1,
                    "step_id": int(step_id or 0),
                    "result": res,
                }
                _emit_hub_event(scope_id, root_id, cur_target, act, root_owner_session=root_owner)
                return act, False

            if count < MAX_NUDGES_PER_TARGET:
                backoff_1_2 = _stall_threshold("nudge_backoff_1_to_2_s", "NUDGE_BACKOFF_1_TO_2_S", ctx)
                if (now_ts - last_ts) < backoff_1_2:
                    return None, True
                msg = escalated_message_fn(cur_target, cur_tier) if (was_escalated and callable(escalated_message_fn)) else message
                res = _send_nudge_action(
                    conn, scope, root_scope,
                    target_session=cur_target, target_scope_id=cur_scope, tier=cur_tier,
                    rule=rule, message=msg, ctx=ctx, step_id=step_id, ticket=ticket,
                    use_replay=use_replay and not was_escalated,
                )
                _budget_save(conn, scope_id, progress_epoch, cur_target, {"count": count + 1, "last_nudge_ts": now_ts, "escalated": False})
                act = {
                    "rule": rule if not was_escalated else f"{rule}_escalated",
                    "scope_id": scope_id,
                    "target_session": cur_target,
                    "tier": cur_tier,
                    "nudge": count + 1,
                    "step_id": int(step_id or 0),
                    "result": res,
                }
                _emit_hub_event(scope_id, root_id, cur_target, act, root_owner_session=root_owner)
                return act, False

            backoff_2_esc = _stall_threshold("nudge_backoff_2_to_esc_s", "NUDGE_BACKOFF_2_TO_ESC_S", ctx)
            if (now_ts - last_ts) < backoff_2_esc:
                return None, True

            # Budget exhausted without epoch progress -> mark exhausted and advance ONE tier up.
            _budget_save(conn, scope_id, progress_epoch, cur_target, {"count": count, "last_nudge_ts": last_ts, "escalated": True})

        nxt_target, nxt_scope, nxt_tier = _next_escalated_target(conn, scope, root_scope, cur_target, cur_tier, visited=visited)
        cur_target, cur_scope, cur_tier = nxt_target, nxt_scope, nxt_tier
        was_escalated = True


def _run_scope(
    conn: sqlite3.Connection,
    scope: dict[str, Any],
    root_scope: dict[str, Any],
    *,
    ctx: Any,
    now_ts: float,
    rt: dict[str, Any],
    act_map: dict[str, dict[str, Any]],
    replayed_roots: set[str] | None = None,
) -> list[dict[str, Any]]:
    b = _bus()
    ld = _loop_driver()
    scope_id = str(scope["scope_id"])
    root_id = str(root_scope.get("scope_id") or scope.get("root_swarm_id") or scope_id)
    root_owner = str(root_scope.get("owner_session") or scope.get("owner_session") or "")
    cur_pid = os.getpid()

    # Hard hands-off & opt-in guards.
    if scope.get("state") != "open" or scope.get("closed_ts"):
        return []
    if int(scope.get("watchdog_muted") or 0) == 1 or int(root_scope.get("watchdog_muted") or 0) == 1:
        return []
    wd_get = getattr(b, "scope_watchdog_state_get", None)
    if callable(wd_get):
        with contextlib.suppress(Exception):
            if (wd_get(conn, scope_id) or {}).get("muted"):
                return []
            if root_id != scope_id and (wd_get(conn, root_id) or {}).get("muted"):
                return []
    scope_grace_s = _stall_threshold("scope_grace_s", "SCOPE_GRACE_S", ctx)
    member_start_grace_s = _stall_threshold("member_start_grace_s", "MEMBER_START_GRACE_S", ctx)
    zombie_stale_s = _stall_threshold("zombie_active_stale_s", "ZOMBIE_ACTIVE_STALE_S", ctx)
    all_parked_stale_s = _stall_threshold("all_parked_stale_s", "ALL_PARKED_STALE_S", ctx)
    parked_active_step_stale_s = _stall_threshold("parked_active_step_stale_s", "PARKED_ACTIVE_STEP_STALE_S", ctx)
    unread_mention_stale_s = _stall_threshold("unread_mention_stale_s", "UNREAD_MENTION_STALE_S", ctx)
    pending_wake_stale_s = _stall_threshold("pending_wake_stale_s", "PENDING_WAKE_STALE_S", ctx)
    stale_esc_s = _stall_threshold("stale_esc_s", "STALE_ESC_S", ctx)
    idle_abandonment_s = _stall_threshold("idle_abandonment_s", "IDLE_ABANDONMENT_S", ctx)

    if not b.is_explicit_swarm_scope_row(scope_id, scope.get("loop_spec_json"), root_id):
        return []
    if float(scope.get("created_ts") or 0.0) > now_ts - scope_grace_s:
        return []
    if b.scope_has_open_human_escalation(conn, scope_id):
        return []
    if root_id != scope_id and (root_scope.get("state") != "open" or root_scope.get("closed_ts") or b.scope_has_open_human_escalation(conn, root_id)):
        return []

    steps = b.step_list(conn, scope_id)
    roster_rows = b.roster_list(conn, scope_id)
    has_pw_any = any(int(m.get("pending_wake") or 0) == 1 and str(m.get("state") or "") != "retired" for m in roster_rows)
    has_live_any = any(
        str(m.get("state") or "").lower() != "retired"
        and _session_is_live(scope_id, m, str(m.get("child_session") or ""), rt, act_map, now_ts, ctx=ctx)
        for m in roster_rows
    )
    if not has_live_any and not has_pw_any and _last_scope_activity_ts(conn, scope) < now_ts - idle_abandonment_s:
        return []
    epoch = _scope_progress_epoch(conn, scope_id, steps)
    actions: list[dict[str, Any]] = []
    deferred_to_specific = False

    by_sid: dict[str, dict[str, Any]] = {}
    for m in roster_rows:
        cs = str(m.get("child_session") or "")
        tip = str(m.get("tip_session_id") or "")
        if cs:
            by_sid[cs] = m
        if tip:
            by_sid[tip] = m

    # S1: Zombie active/spawning member recovery (distinguishing restart_orphan from runtime_crash).
    cur_boot_epoch = str(getattr(b, "BOOT_EPOCH_ID", "") or (getattr(ld, "BOOT_EPOCH_ID", "") if ld is not None else "") or "").strip()
    zombies: list[tuple[dict[str, Any], str, bool]] = []
    for m in roster_rows:
        m_state = str(m.get("state") or "").lower()
        if m_state not in ("active", "spawning"):
            continue
        if float(m.get("started_ts") or 0.0) > now_ts - member_start_grace_s:
            continue
        cs = str(m.get("child_session") or "")
        if _session_is_live(scope_id, m, cs, rt, act_map, now_ts, ctx=ctx):
            continue
        opid = int(m.get("owner_pid") or 0)
        pid_dead = bool(opid > 0 and opid != cur_pid and not b._pid_is_alive(opid))
        m_boot = str(m.get("boot_epoch_id") or "").strip()
        boot_mismatch = bool(m_boot and cur_boot_epoch and m_boot != cur_boot_epoch)
        pre_boot_started = bool(0.0 < float(m.get("started_ts") or 0.0) < _BOOT_TS and (opid != cur_pid or opid == 0))
        is_restart_orphan = pid_dead or boot_mismatch or (pre_boot_started and int(m.get("pending_wake") or 0) == 1)
        seen = float(m["last_seen_ts"] if m.get("last_seen_ts") is not None else (m.get("started_ts") or 0.0))
        if pid_dead or boot_mismatch or seen < now_ts - zombie_stale_s:
            z_reason = "restart_orphan" if is_restart_orphan else "stale_active"
            zombies.append((m, z_reason, is_restart_orphan))

    if zombies:
        zombie_sids = {str(m["child_session"]) for m, _, _ in zombies}
        for m, z_reason, is_restart_orphan in zombies:
            cs = str(m["child_session"])
            tip = str(m.get("tip_session_id") or "")
            role_label = str(m.get("role_name") or cs[-8:])
            b.claim_release_all_for_session(conn, scope_id, cs)

            def _recover_roster_tx(_cs: str = cs) -> bool:
                cur = conn.execute(
                    "UPDATE roster SET state='waiting', pending_wake=0, stopped_ts=COALESCE(stopped_ts, ?), last_seen_ts=?"
                    " WHERE scope_id=? AND child_session=? AND state IN ('active', 'spawning')",
                    (now_ts, now_ts, scope_id, _cs),
                )
                return bool(cur.rowcount)

            b._run_immediate(conn, _recover_roster_tx)

            recovered_steps: list[dict[str, Any]] = []
            all_froze_already_notified = True
            any_froze = False
            retry_fn = getattr(ld, "step_retry_or_freeze", None) if ld is not None else None
            if not callable(retry_fn):
                retry_fn = b.step_retry_or_freeze
            ids_set = {x for x in (cs, tip) if x}
            for st in b.step_list(conn, scope_id):
                if st.get("status") == "active" and str(st.get("child_session") or "") in ids_set:
                    sid_i = int(st["step_id"])
                    cur_att = max(1, int(st.get("attempt") or 1))
                    max_att = max(1, int(st.get("max_attempts") or 2))
                    if is_restart_orphan and cur_att >= max_att:
                        # Gateway restart orphan at max_attempts: re-queue cleanly without burning/freezing!
                        def _requeue_orphan_tx(_sid: int = sid_i) -> bool:
                            cur = conn.execute(
                                "UPDATE steps SET status='pending', child_session=NULL, subagent_id=NULL, started_ts=NULL "
                                "WHERE scope_id=? AND step_id=? AND status='active'",
                                (scope_id, _sid),
                            )
                            return bool(cur.rowcount)

                        if b._run_immediate(conn, _requeue_orphan_tx):
                            recovered_steps.append({
                                "step_id": sid_i,
                                "restart_orphan": True,
                                "retry": {"action": "requeued_restart_orphan", "step_id": sid_i, "attempt": cur_att},
                            })
                            all_froze_already_notified = False
                    elif b.step_mark_failed_if_active(conn, scope_id, sid_i, reason="teammate exited unexpectedly"):
                        r_res = retry_fn(conn, scope_id, sid_i, f"@{role_label} exited before submitting")
                        recovered_steps.append({"step_id": sid_i, "restart_orphan": is_restart_orphan, "retry": r_res})
                        r_act = str((r_res or {}).get("action") or "").lower() if isinstance(r_res, dict) else ""
                        if r_act == "frozen":
                            any_froze = True
                            f_att = int((r_res or {}).get("attempt") or cur_att)
                            if not _is_freeze_notified(conn, scope_id, sid_i, f_att):
                                all_froze_already_notified = False
                                _mark_freeze_notified(conn, scope_id, sid_i, f_att, now_ts)
                        else:
                            all_froze_already_notified = False

            # Refresh steps/epoch after zombie recovery and wake ONE single unsticker.
            steps = b.step_list(conn, scope_id)
            roster_rows = b.roster_list(conn, scope_id)
            epoch = _scope_progress_epoch(conn, scope_id, steps)
            if any_froze and all_froze_already_notified:
                continue
            u_target, u_scope, u_tier = _resolve_unsticker_target(conn, scope, root_scope, exclude=zombie_sids)
            if u_target:
                msg = (
                    f"@{role_label} stopped unexpectedly; active file locks were released "
                    f"and {len(recovered_steps)} active task(s) reset for retry or reassignment."
                    if recovered_steps
                    else f"@{role_label} stopped unexpectedly; active file locks were released."
                )
                act, blocked = _dispatch_with_ladder(
                    conn, scope, root_scope, epoch,
                    initial_target=u_target, initial_scope_id=u_scope, initial_tier=u_tier,
                    rule="zombie_active_member", message=msg, now_ts=now_ts, ctx=ctx,
                    step_id=recovered_steps[0]["step_id"] if recovered_steps else 0,
                )
                if act is not None:
                    act["zombie_session"] = cs
                    act["zombie_reason"] = z_reason
                    act["restart_orphan"] = is_restart_orphan
                    act["recovered_steps"] = recovered_steps
                    actions.append(act)
                elif blocked:
                    deferred_to_specific = True
            else:
                z_act = {
                    "rule": "zombie_active_member",
                    "scope_id": scope_id,
                    "zombie_session": cs,
                    "zombie_reason": z_reason,
                    "restart_orphan": is_restart_orphan,
                    "recovered_steps": recovered_steps,
                    "target_session": "",
                }
                _emit_hub_event(scope_id, root_id, cs, z_act, root_owner_session=root_owner)
                actions.append(z_act)
        # Re-read steps/roster after S1 so subsequent rules see updated state cleanly.
        steps = b.step_list(conn, scope_id)
        roster_rows = b.roster_list(conn, scope_id)
        epoch = _scope_progress_epoch(conn, scope_id, steps)
        by_sid = {}
        for m in roster_rows:
            cs_k, tip_k = str(m.get("child_session") or ""), str(m.get("tip_session_id") or "")
            if cs_k:
                by_sid[cs_k] = m
            if tip_k:
                by_sid[tip_k] = m

    # S3: Parked worker holding an active step (no open escalation on that step).
    busy_child_scopes = _has_busy_child_scope(conn, scope_id, rt, act_map, now_ts)
    has_open_worker_work = busy_child_scopes or any(
        str(s.get("role_profile") or "").lower() not in ("coordinator", "lead")
        and str(s.get("status") or "").lower() in ("pending", "active", "waiting")
        for s in steps
    ) or any(
        str(rm.get("state") or "").lower() != "retired"
        and str(rm.get("role_profile") or "").lower() not in ("coordinator", "lead")
        and (
            _session_is_live(scope_id, rm, str(rm.get("child_session") or ""), rt, act_map, now_ts)
            or _has_queued_or_cooldown(scope_id, rm, str(rm.get("child_session") or ""), rt)
        )
        for rm in roster_rows
    )
    for st in steps:
        if st.get("status") != "active":
            continue
        esc = _parse_json_obj(st.get("escalation_json"))
        if esc.get("state") == "open":
            continue
        owner_sid = str(st.get("child_session") or "")
        m = by_sid.get(owner_sid)
        if m is None or str(m.get("state") or "").lower() not in ("waiting", "idle", "sleeping", "error"):
            continue
        is_mgr_role = str(m.get("role_profile") or st.get("role_profile") or "").lower() in ("coordinator", "lead")
        if is_mgr_role and has_open_worker_work:
            # Coordinator is intentionally parked waiting on active worker steps / child scopes.
            continue
        cs = str(m["child_session"])
        if _session_is_live(scope_id, m, cs, rt, act_map, now_ts, ctx=ctx) or _has_queued_or_cooldown(scope_id, m, cs, rt):
            continue
        turn_end = float(m.get("last_turn_end_ts") or m.get("stopped_ts") or m.get("last_seen_ts") or 0.0)
        if turn_end <= 0.0 or turn_end >= now_ts - parked_active_step_stale_s:
            continue
        st_id = int(st["step_id"])
        role_label = str(m.get("role_name") or st.get("name") or cs[-8:])
        task_label = str(st.get("name") or role_label)
        tier0 = "coordinator" if is_mgr_role else "worker"
        msg = (
            f"@{role_label}: your task ({task_label}) is still active after your previous turn ended. "
            "Finish remaining work and call hive_submit, or ask for help via hive_post(decision=True)."
        )
        act, blocked = _dispatch_with_ladder(
            conn, scope, root_scope, epoch,
            initial_target=cs, initial_scope_id=scope_id, initial_tier=tier0,
            rule="parked_active_step",
            message=msg,
            escalated_message_fn=lambda _t, _tr, rl=role_label, tl=task_label: (
                f"@{rl} has not resumed active work ({tl}) after repeated nudges; check in or reassign."
            ),
            now_ts=now_ts, ctx=ctx, step_id=st_id,
        )
        if act is not None:
            actions.append(act)
        elif blocked:
            deferred_to_specific = True

    # S4: Dangling pending_wake=1 or stale unread direct to_session message on parked member.
    woken_by_s4: set[str] = {str(a.get("target_session") or "") for a in actions}
    for m in roster_rows:
        m_state = str(m.get("state") or "").lower()
        if m_state not in ("waiting", "idle", "sleeping", "error"):
            continue
        cs = str(m.get("child_session") or "")
        tip = str(m.get("tip_session_id") or "")
        if not cs or cs in woken_by_s4:
            continue
        if _session_is_live(scope_id, m, cs, rt, act_map, now_ts, ctx=ctx) or _has_queued_or_cooldown(scope_id, m, cs, rt):
            continue
        has_pw = int(m.get("pending_wake") or 0) == 1
        seen_ts = float(m.get("last_seen_ts") or m.get("stopped_ts") or m.get("started_ts") or 0.0)
        m_pid = int(m.get("owner_pid") or 0)
        turn_end_ts = float(m.get("last_turn_end_ts") or 0.0)
        boot_replay = (m_pid > 0 and m_pid != cur_pid) or (0.0 < turn_end_ts < _BOOT_TS)
        pw_ready = has_pw and (boot_replay or seen_ts < now_ts - pending_wake_stale_s)
        direct_unread: list[dict[str, Any]] = []
        if not pw_ready:
            ids_set = {x for x in (cs, tip) if x}
            unread = b.unread_mentions_for(conn, scope_id, cs, include_broadcast=False)
            direct_unread = [
                um for um in unread
                if str(um.get("to_session") or "") in ids_set
                and float(um.get("ts") or 0.0) < now_ts - unread_mention_stale_s
                and not (str(um.get("kind") or "") == "need_decision" and um.get("resolved_ts") is not None)
                and not (str(um.get("kind") or "") == "steer" and um.get("steer_delivered_ts") is not None)
            ]
        if not pw_ready and not direct_unread:
            continue
        if pw_ready and replayed_roots is not None and root_id in replayed_roots:
            continue
        role_label = str(m.get("role_name") or cs[-8:])
        tier0 = "coordinator" if str(m.get("role_profile") or "").lower() in ("coordinator", "lead") else "worker"
        if pw_ready:
            msg = f"@{role_label}: resuming your interrupted turn."
            tick = 0
        else:
            newest = direct_unread[-1]
            tick = int(newest.get("id") or 0)
            sender_lbl = str(newest.get("sender_name") or "a teammate")
            msg = f"@{role_label}: you have an unread message from {sender_lbl}: {str(newest.get('body') or '')[:1000]}"
        act, blocked = _dispatch_with_ladder(
            conn, scope, root_scope, epoch,
            initial_target=cs, initial_scope_id=scope_id, initial_tier=tier0,
            rule="pending_wake_or_unread_mention",
            message=msg,
            escalated_message_fn=lambda _t, _tr, rl=role_label: (
                f"@{rl} has not responded to pending updates after repeated nudges; please check in."
            ),
            now_ts=now_ts, ctx=ctx, ticket=tick, use_replay=pw_ready,
        )
        if act is not None:
            actions.append(act)
            woken_by_s4.add(cs)
            if pw_ready and replayed_roots is not None:
                replayed_roots.add(root_id)
        elif blocked:
            deferred_to_specific = True

    # S5: Stale non-human escalation (>60s open on steps.escalation_json or messages.need_decision).
    handled_esc_mids: set[int] = set()
    for st in steps:
        if _is_superseded_step(st, steps):
            continue
        esc = _parse_json_obj(st.get("escalation_json"))
        if esc.get("state") != "open" or str(esc.get("audience") or "").lower() == "human":
            continue
        esc_mid = int(esc.get("msg_id") or 0)
        if esc_mid > 0:
            handled_esc_mids.add(esc_mid)
        st_id = int(st["step_id"])
        st_att = max(1, int(st.get("attempt") or 1))
        is_frozen_esc = bool(esc.get("frozen")) or ("frozen after" in str(esc.get("question") or "").lower())
        if is_frozen_esc and _is_freeze_notified(conn, scope_id, st_id, st_att):
            continue
        esc_ts = float(esc.get("updated_ts") or esc.get("created_ts") or 0.0)
        if esc_ts <= 0.0 or esc_ts >= now_ts - stale_esc_s:
            continue
        asked_by = str(esc.get("asked_by") or st.get("child_session") or "")
        holder = str(esc.get("holder") or "")
        holder_m = (by_sid.get(holder) or b.member_row(conn, scope_id, holder)) if holder else None
        is_known_owner = holder in {x for x in (scope.get("owner_session"), root_owner) if x}
        need_reassign = (
            not holder
            or holder == b.OWNER
            or holder == asked_by
            or (holder_m is not None and str(holder_m.get("state") or "").lower() in ("retired", "spawning", "error"))
            or (holder_m is None and not is_known_owner)
        )
        t_scope = scope_id
        t_tier = "coordinator"
        if need_reassign:
            excl_s = {x for x in (asked_by, holder) if x}
            new_h, t_scope, t_tier = _resolve_unsticker_target(conn, scope, root_scope, exclude=excl_s)
            if new_h:
                holder = new_h
                esc["holder"] = holder
                esc["updated_ts"] = now_ts

                def _upd_esc_tx(_sid: int = st_id, _esc: dict[str, Any] = dict(esc)) -> None:
                    conn.execute(
                        "UPDATE steps SET escalation_json=? WHERE scope_id=? AND step_id=?",
                        (json.dumps(_esc, ensure_ascii=False), scope_id, _sid),
                    )

                b._run_immediate(conn, _upd_esc_tx)
                holder_m = by_sid.get(holder) or b.member_row(conn, scope_id, holder)
        if not holder:
            continue
        if holder_m is not None:
            if _session_is_live(scope_id, holder_m, holder, rt, act_map, now_ts, ctx=ctx) or _has_queued_or_cooldown(scope_id, holder_m, holder, rt):
                continue
            t_tier = "primary" if holder == root_owner else "coordinator"
        else:
            if _is_fresh_activity(act_map.get(holder), now_ts, ctx=ctx) or _has_live_stream_activity(holder, now_ts, ctx=ctx) or holder in (rt.get("active_sessions") or ()):
                continue
            t_tier = "primary" if holder == root_owner else "coordinator"
        q_txt = str(esc.get("question") or "")[:1000]
        asker_lbl = str(st.get("name") or "a teammate")
        resolve_hint = f"resolves={esc_mid}" if esc_mid > 0 else "your response"
        msg = f"A question from {asker_lbl} is waiting on a decision: {q_txt}. Reply via hive_post ({resolve_hint})."
        act, blocked = _dispatch_with_ladder(
            conn, scope, root_scope, epoch,
            initial_target=holder, initial_scope_id=t_scope, initial_tier=t_tier,
            rule="stale_non_human_escalation",
            message=msg,
            now_ts=now_ts, ctx=ctx, step_id=st_id, ticket=esc_mid,
        )
        if act is not None:
            if is_frozen_esc:
                _mark_freeze_notified(conn, scope_id, st_id, st_att, now_ts)
            actions.append(act)
        elif blocked:
            deferred_to_specific = True

    stale_msgs = conn.execute(
        "SELECT * FROM messages WHERE scope_id=? AND kind='need_decision' AND resolved_ts IS NULL"
        " AND lower(COALESCE(audience, ''))!='human' AND ts < ? ORDER BY id ASC",
        (scope_id, now_ts - stale_esc_s),
    ).fetchall()
    steps_by_id = {int(s["step_id"]): s for s in steps}
    for r in stale_msgs:
        mid = int(r["id"])
        if mid in handled_esc_mids:
            continue
        body_s = str(r["body"] or "")
        if "frozen after" in body_s.lower():
            import re as _re
            m_f = _re.search(r"step\s*#?\s*(\d+)", body_s, _re.IGNORECASE)
            if m_f:
                f_sid = int(m_f.group(1))
                f_att = max(1, int((steps_by_id.get(f_sid) or {}).get("attempt") or 1))
                if _is_freeze_notified(conn, scope_id, f_sid, f_att):
                    continue
        sender = str(r["sender_session"] or "")
        raw_to = str(r["to_session"] or "")
        raw_aud = str(r["audience"] or "").lower()
        holder = raw_to
        holder_m = by_sid.get(holder) if holder else None
        is_known_owner = holder in {x for x in (scope.get("owner_session"), root_owner) if x}
        need_pick = (
            not holder
            or holder == b.OWNER
            or holder == sender
            or (holder_m is not None and str(holder_m.get("state") or "").lower() in ("retired", "spawning", "error"))
            or (holder_m is None and not is_known_owner)
        )
        t_scope = scope_id
        t_tier = "primary" if (holder == root_owner or raw_aud == "primary") else "coordinator"
        if need_pick:
            excl_s = {x for x in (sender, raw_to) if x}
            if raw_aud == "primary" and root_owner:
                holder, t_scope, t_tier = root_owner, root_id, "primary"
            else:
                holder, t_scope, t_tier = _resolve_unsticker_target(conn, scope, root_scope, exclude=excl_s)
            holder_m = by_sid.get(holder) if holder else None
        if not holder:
            continue
        if holder_m is not None:
            if _session_is_live(scope_id, holder_m, holder, rt, act_map, now_ts, ctx=ctx) or _has_queued_or_cooldown(scope_id, holder_m, holder, rt):
                continue
        elif _is_fresh_activity(act_map.get(holder), now_ts, ctx=ctx) or _has_live_stream_activity(holder, now_ts, ctx=ctx) or holder in (rt.get("active_sessions") or ()):
            continue
        sender_lbl = str(r["sender_name"] or "a teammate")
        msg = f"Unresolved decision from {sender_lbl}: {body_s[:1000]} (reply via hive_post with resolves={mid})."
        act, blocked = _dispatch_with_ladder(
            conn, scope, root_scope, epoch,
            initial_target=holder, initial_scope_id=t_scope, initial_tier=t_tier,
            rule="stale_non_human_escalation",
            message=msg,
            now_ts=now_ts, ctx=ctx, ticket=mid,
        )
        if act is not None:
            if "frozen after" in body_s.lower():
                import re as _re
                m_f = _re.search(r"step\s*#?\s*(\d+)", body_s, _re.IGNORECASE)
                if m_f:
                    f_sid = int(m_f.group(1))
                    f_att = max(1, int((steps_by_id.get(f_sid) or {}).get("attempt") or 1))
                    _mark_freeze_notified(conn, scope_id, f_sid, f_att, now_ts)
            actions.append(act)
        elif blocked:
            deferred_to_specific = True

    # S2: All-parked open scope recovery (only if no S1/S3/S4/S5 rule already fired or owns backoff).
    if not actions and not deferred_to_specific and not busy_child_scopes:
        any_worker_busy = any(
            str(m.get("state") or "").lower() != "retired"
            and (
                _session_is_live(scope_id, m, str(m.get("child_session") or ""), rt, act_map, now_ts, ctx=ctx)
                or _has_queued_or_cooldown(scope_id, m, str(m.get("child_session") or ""), rt)
            )
            for m in roster_rows
        )
        owner_busy = bool(
            root_owner
            and (
                _is_fresh_activity(act_map.get(root_owner), now_ts, ctx=ctx)
                or _has_live_stream_activity(root_owner, now_ts, ctx=ctx)
                or root_owner in {str(x) for x in (rt.get("active_sessions") or ()) if x}
                or root_owner in {str(x) for x in (rt.get("subagent_registry_active") or ()) if x}
            )
        )
        last_act = _last_scope_activity_ts(conn, scope)
        if not any_worker_busy and not owner_busy and last_act < now_ts - all_parked_stale_s:
            active_view = [s for s in steps if not _is_superseded_step(s, steps)]
            non_skipped = [s for s in active_view if s.get("status") != "skipped"]
            all_done = bool(active_view) and all(s.get("status") == "done" for s in non_skipped)
            stranded = [s for s in active_view if s.get("status") in ("pending", "active", "waiting", "failed", "blocked")]
            u_target, u_scope, u_tier = _resolve_unsticker_target(conn, scope, root_scope)
            if u_target:
                if all_done:
                    summary = _step_summary_text(scope, active_view)
                    msg = f"The team finished all tasks ({summary}). Review the work, update the user, and close the swarm when ready."
                    act, _ = _dispatch_with_ladder(
                        conn, scope, root_scope, epoch,
                        initial_target=u_target, initial_scope_id=u_scope, initial_tier=u_tier,
                        rule="all_parked_scope_ready",
                        message=msg,
                        now_ts=now_ts, ctx=ctx,
                    )
                    if act is not None:
                        actions.append(act)
                elif stranded or not steps:
                    if stranded:
                        st_brief = ", ".join(f"{s.get('name') or s.get('role_profile') or 'task'} ({s.get('status')})" for s in stranded[:12])
                        msg = f"No teammates are currently active, and these tasks still need attention: {st_brief}."
                    else:
                        msg = "The team is idle with no active teammates or pending tasks. Assign follow-up work or close the swarm."
                    act, _ = _dispatch_with_ladder(
                        conn, scope, root_scope, epoch,
                        initial_target=u_target, initial_scope_id=u_scope, initial_tier=u_tier,
                        rule="all_parked_stranded_steps",
                        message=msg,
                        now_ts=now_ts, ctx=ctx,
                    )
                    if act is not None:
                        actions.append(act)

    return actions


def _conn_main_db_file(conn: sqlite3.Connection) -> str:
    try:
        for _seq, name, filename in conn.execute("PRAGMA database_list").fetchall():
            if str(name) == "main":
                return str(filename or "").strip()
    except Exception:
        pass
    return ""


def maybe_passive_wal_checkpoint(
    conn: sqlite3.Connection,
    *,
    now: float | None = None,
    threshold_bytes: int | None = None,
    interval_s: float | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Every 60s per DB, run non-blocking PRAGMA wal_checkpoint(PASSIVE) if companion -wal exceeds 16 MiB."""
    eff_now = float(now) if now is not None else time.time()
    eff_thresh = WAL_PASSIVE_THRESHOLD_BYTES if threshold_bytes is None else max(0, int(threshold_bytes))
    eff_interval = WAL_MAINT_INTERVAL_S if interval_s is None else max(0.0, float(interval_s))
    db_file = _conn_main_db_file(conn)
    if not db_file or db_file in (":memory:", "file::memory:") or db_file.startswith("file:"):
        return {"ok": True, "checkpointed": False, "reason": "in_memory"}
    db_key = os.path.normcase(os.path.abspath(db_file))
    with _STATE_LOCK:
        if not force:
            last_ts = _LAST_WAL_CHECK_TS.get(db_key, 0.0)
            if last_ts > 0.0 and (eff_now - last_ts) < eff_interval:
                return {"ok": True, "checkpointed": False, "reason": "throttled", "db_path": db_file}
        _LAST_WAL_CHECK_TS[db_key] = eff_now
    wal_path = db_file + "-wal"
    try:
        wal_size = os.path.getsize(wal_path) if os.path.isfile(wal_path) else 0
    except OSError:
        wal_size = 0
    if wal_size <= eff_thresh:
        return {
            "ok": True,
            "checkpointed": False,
            "reason": "below_threshold",
            "wal_bytes": wal_size,
            "threshold_bytes": eff_thresh,
            "db_path": db_file,
        }
    try:
        row = conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        busy, log_frames, ckpt_frames = (int(row[0]), int(row[1]), int(row[2])) if row is not None else (0, 0, 0)
        return {
            "ok": True,
            "checkpointed": True,
            "mode": "PASSIVE",
            "wal_bytes": wal_size,
            "busy": busy,
            "log_frames": log_frames,
            "checkpointed_frames": ckpt_frames,
            "db_path": db_file,
        }
    except Exception as exc:
        _log.debug("watchdog passive WAL checkpoint failed (%s): %s", db_file, exc)
        return {"ok": False, "checkpointed": False, "error": str(exc), "db_path": db_file}


def run_once(
    conn: sqlite3.Connection,
    *,
    ctx: Any = None,
    now: float | None = None,
    runtime_snapshot: dict[str, Any] | None = None,
    live_activity: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Run one deterministic self-healing watchdog sweep across all open scopes."""
    if _STOP_EVENT.is_set():
        return []
    b = _bus()
    if b is None:
        return []
    now_ts = float(now) if now is not None else time.time()
    eff_ctx = ctx if ctx is not None else _get_ctx()
    rt, shutting_down = _runtime_snapshot(runtime_snapshot)
    if shutting_down:
        return []
    act_map = _live_activity_map(live_activity)

    sweep_fn = getattr(b, "sweep_expired_claims", None)
    if callable(sweep_fn):
        try:
            sweep_fn(conn)
        except Exception as exc:
            _log.debug("watchdog sweep_expired_claims skipped: %s", exc)

    try:
        maybe_passive_wal_checkpoint(conn, now=now_ts)
    except Exception as exc:
        _log.debug("watchdog passive WAL maintenance skipped: %s", exc)

    ret_fn = getattr(b, "retention_pass", None)
    if callable(ret_fn):
        db_file = _conn_main_db_file(conn)
        if db_file and db_file not in (":memory:", "file::memory:") and not db_file.startswith("file:"):
            try:
                root_fn = getattr(b, "swarm_bus_root", None)
                eff_root = root_fn(db_file) if callable(root_fn) else None
                ret_fn(conn, max_budget_ms=50.0, bus_root=eff_root)
            except Exception as exc:
                _log.debug("watchdog retention_pass skipped: %s", exc)

    open_scopes = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM scopes WHERE state='open' AND closed_ts IS NULL ORDER BY depth ASC, created_ts ASC"
        ).fetchall()
    ]
    all_actions: list[dict[str, Any]] = []
    replayed_roots: set[str] = set()
    for scope in open_scopes:
        if _STOP_EVENT.is_set():
            break
        root_id = str(scope.get("root_swarm_id") or scope["scope_id"])
        root_scope = b.scope_get(conn, root_id) or scope
        acts = _run_scope(
            conn,
            scope,
            root_scope,
            ctx=eff_ctx,
            now_ts=now_ts,
            rt=rt,
            act_map=act_map,
            replayed_roots=replayed_roots,
        )
        all_actions.extend(acts)

    with _STATE_LOCK:
        _STATS["sweeps"] += 1
        _STATS["actions"] += len(all_actions)
        _STATS["last_sweep_ts"] = now_ts
        _STATS["last_error"] = ""
        if all_actions:
            _STATS["last_actions"] = list(all_actions[-25:])
    return all_actions


def _sweep_once_from_disk(
    local_stop: threading.Event | None = None,
    *,
    db_path: str | os.PathLike[str] | None = None,
) -> list[dict[str, Any]] | None:
    if _STOP_EVENT.is_set() or (local_stop is not None and local_stop.is_set()):
        return None
    b = _bus()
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
                _log.debug("watchdog lineage_active_roots failed: %s", exc)
        if env_ov and os.path.isfile(env_ov) and b.has_open_scopes(env_ov):
            norm_ov = os.path.normcase(os.path.abspath(env_ov))
            if norm_ov not in seen_targets:
                seen_targets.add(norm_ov)
                targets.append(env_ov)
    if not targets:
        ret_fn = getattr(b, "retention_pass", None)
        root_fn = getattr(b, "swarm_bus_root", None)
        if callable(ret_fn) and callable(root_fn):
            try:
                eff_root = Path(root_fn(db_path if db_path is not None else None))
                if eff_root.is_dir():
                    ret_fn(None, max_budget_ms=50.0, bus_root=eff_root)
            except Exception as exc:
                _log.debug("watchdog idle retention_pass skipped: %s", exc)
        return None
    if not _SWEEP_LOCK.acquire(blocking=False):
        return None
    all_actions: list[dict[str, Any]] = []
    try:
        for target_db in targets:
            if _STOP_EVENT.is_set() or (local_stop is not None and local_stop.is_set()):
                break
            conn: sqlite3.Connection | None = None
            try:
                conn = b.connect(target_db, pooled=False)
                all_actions.extend(run_once(conn, ctx=_get_ctx()) or [])
            except Exception as exc:
                with _STATE_LOCK:
                    _STATS["last_error"] = str(exc)
                _log.debug("watchdog sweep error (%s): %s", target_db, exc)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        return all_actions
    finally:
        _SWEEP_LOCK.release()


def _watchdog_loop(local_stop: threading.Event) -> None:
    global _WAKE_PENDING
    while not local_stop.is_set() and not _STOP_EVENT.is_set():
        with _STATE_LOCK:
            wait_s = max(0.05, float(_POLL_S or POLL_DEFAULT_S))
        with _COND:
            _COND.wait_for(lambda: local_stop.is_set() or _STOP_EVENT.is_set() or _WAKE_PENDING, timeout=wait_s)
            _WAKE_PENDING = False
        if local_stop.is_set() or _STOP_EVENT.is_set():
            break
        _sweep_once_from_disk(local_stop)


def _is_loop_shutting_down() -> bool:
    ld = _loop_driver()
    return bool(ld is not None and getattr(ld, "_SHUTTING_DOWN", False))


def start(ctx: Any = None, *, poll_s: float = POLL_DEFAULT_S) -> bool:
    """Start the single background daemon watchdog thread (idempotent if already running)."""
    global _THREAD, _THREAD_STOP, _POLL_S, _WAKE_PENDING, _BOOT_TS
    if _is_loop_shutting_down():
        return False
    with _STATE_LOCK:
        if _is_loop_shutting_down():
            return False
        if ctx is not None:
            set_plugin_ctx(ctx)
        _POLL_S = max(0.05, float(poll_s or POLL_DEFAULT_S))
        if _THREAD is not None and _THREAD.is_alive() and not _STOP_EVENT.is_set():
            return False
        if _STOP_EVENT.is_set():
            _STOP_EVENT.clear()
        _BOOT_TS = time.time()
        local_stop = threading.Event()
        _THREAD_STOP = local_stop
        with _COND:
            _WAKE_PENDING = False
        th = threading.Thread(target=_watchdog_loop, args=(local_stop,), name="hermes-swarm-watchdog", daemon=True)
        _THREAD = th
        th.start()
        return True


def ensure_started(ctx: Any = None, *, poll_s: float = POLL_DEFAULT_S) -> bool:
    """Ensure the background watchdog daemon thread is running; returns True while active."""
    if _is_loop_shutting_down():
        return False
    with _STATE_LOCK:
        if _is_loop_shutting_down():
            return False
        if ctx is not None:
            set_plugin_ctx(ctx)
        if _THREAD is not None and _THREAD.is_alive() and not _STOP_EVENT.is_set():
            return True
        return start(ctx, poll_s=poll_s)


def stop(timeout_s: float = 2.0) -> None:
    """Stop the background watchdog daemon thread cleanly."""
    global _THREAD, _THREAD_STOP, _WAKE_PENDING
    with _STATE_LOCK:
        _STOP_EVENT.set()
        if _THREAD_STOP is not None:
            _THREAD_STOP.set()
        th = _THREAD
    with _COND:
        _WAKE_PENDING = True
        _COND.notify_all()
    if th is not None and th is not threading.current_thread():
        th.join(timeout=max(0.05, float(timeout_s or 2.0)))
    with _STATE_LOCK:
        if _THREAD is th and (th is None or not th.is_alive()):
            _THREAD = None
            _THREAD_STOP = None


def reset_state_for_tests() -> None:
    """Stop worker thread and clear all watchdog budgets/stats between tests."""
    global _CTX, _POLL_S, _WAKE_PENDING, _THREAD_STOP, _BOOT_TS
    stop(timeout_s=2.0)
    with _STATE_LOCK:
        _STOP_EVENT.clear()
        _THREAD_STOP = None
        _BOOT_TS = time.time()
        with _COND:
            _WAKE_PENDING = False
        _CTX = None
        _POLL_S = POLL_DEFAULT_S
        _BUDGETS.clear()
        _FROZEN_NOTIFIED.clear()
        _LAST_WAL_CHECK_TS.clear()
        _STATS["sweeps"] = 0
        _STATS["actions"] = 0
        _STATS["last_sweep_ts"] = 0.0
        _STATS["last_error"] = ""
        _STATS["last_actions"] = []
