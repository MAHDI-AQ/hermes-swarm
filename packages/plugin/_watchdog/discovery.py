"""Watchdog discovery: live runtime/activity snapshots, partitioned roots, and legacy-root exclusion."""
from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import threading
import time
from typing import Any

from . import retention as _retention
from . import state as _state
from . import sweep as _sweep

# ── Wave 3.4A (MOD-04): reasoning phases get the long heartbeat budget ────────
#
# A provider that buffers a long chain-of-thought emits no tokens and no tool call, so a 45–120s
# heartbeat makes a healthy lane look stalled and lets the watchdog reclaim it mid-thought. The
# thinking/pre-tool phases (and an explicit buffered-reasoning marker) therefore get the same
# 300s budget as a long-running tool.
_THINKING_PHASES: frozenset[str] = frozenset(
    {"thinking", "reasoning", "buffered", "buffered_reasoning", "pre_tool_thinking", "planning"}
)
_THINKING_TOOL_NAMES: frozenset[str] = frozenset({"thinking", "reasoning"})
_THINKING_HEARTBEAT_S = 300.0


def _scope_row_suspended(scope: dict[str, Any] | None) -> bool:
    """True when a scope row is parked at scope level (TOPO-07).

    Row-only, no connection: callers that already hold a scope row can decide without another
    read, and the same rule is applied by the runner (``_runner.outer_loop._scope_suspended``).
    """
    row = scope or {}
    if str(row.get("state") or "").strip().lower() == "suspended":
        return True
    spec = row.get("loop_spec_json")
    if isinstance(spec, str):
        try:
            spec = json.loads(spec or "{}")
        except Exception:
            return False
    return bool(spec.get("suspended")) if isinstance(spec, dict) else False


def _entry_in_thinking_phase(entry: Any) -> bool:
    """True when a liveness entry says the member is inside a reasoning/pre-tool phase."""
    if not isinstance(entry, dict):
        return False
    phase = str(entry.get("phase") or "").strip().lower()
    if phase in _THINKING_PHASES:
        return True
    if entry.get("buffered_reasoning") or entry.get("pre_tool_thinking"):
        return True
    tool = str(entry.get("tool") or entry.get("active_tool_name") or "").strip().lower()
    return tool in _THINKING_TOOL_NAMES


def _heartbeat_limit(entry: Any, *, long_tool: bool, ctx: Any = None) -> float:
    """Heartbeat budget for one entry: default/long tool, widened to 300s while thinking."""
    hb_def = _state._stall_threshold("heartbeat_default_s", "HEARTBEAT_DEFAULT_S", ctx)
    hb_long = _state._stall_threshold("heartbeat_long_tool_s", "HEARTBEAT_LONG_TOOL_S", ctx)
    limit = float(hb_long if long_tool else hb_def)
    if _entry_in_thinking_phase(entry):
        limit = max(limit, _THINKING_HEARTBEAT_S)
    return limit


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
    limit = _heartbeat_limit(entry, long_tool=tool in _state._LONG_RUNNING_TOOLS, ctx=ctx)
    hb = float(entry.get("updated_ts") or entry.get("since_ts") or 0.0)
    return hb > 0.0 and (now_ts - hb) < limit


def _cross_process_stale_s(ctx: Any = None) -> float:
    """Window for which another *live* process's shard still proves a peer is alive."""
    hb_long = _state._stall_threshold("heartbeat_long_tool_s", "HEARTBEAT_LONG_TOOL_S", ctx)
    return max(15.0, float(hb_long or 300.0))


def _sidecar_bus_dir(db_path: str = "") -> str:
    """Directory holding this partition's writer shards (the bus dir beside its DB)."""
    cand = str(_state.sidecar_dir_get() or "").strip()
    if cand:
        return cand
    b = _state._bus()
    if db_path:
        with contextlib.suppress(Exception):
            return os.path.dirname(os.path.abspath(str(db_path)))
    if b is not None:
        fn = getattr(b, "db_path", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                p = str(fn() or "")
                if p:
                    return os.path.dirname(os.path.abspath(p))
        bus_dir = str(getattr(b, "BUS_DIR", "") or "").strip()
        if bus_dir:
            return bus_dir
    return ""


def _cross_process_live_map(root_id: str, *, ctx: Any = None) -> dict[str, dict[str, Any]]:
    """Union of *other* live writers' active turns/streams for ``root_id`` (R-04).

    In-process liveness sources in ``_session_is_live`` are blind to a peer process, so a
    member owned by another gateway looks dead as soon as its 45s roster stamp ages -- while
    the system's own heartbeat policy is 120s/300s. The sharded sidecar union already knows
    the truth (per-writer shards fenced on writer-PID liveness); this returns it, cached per
    sweep tick because every member of every scope asks the same question.
    """
    eh = _state._event_hub()
    union_fn = getattr(eh, "read_live_state_union", None) if eh is not None else None
    if not callable(union_fn):
        return {}
    bus_dir = _sidecar_bus_dir()
    if not bus_dir or not os.path.isdir(bus_dir):
        return {}
    room = str(root_id or "").strip()
    cache_key = f"{os.path.normcase(os.path.abspath(bus_dir))}|{room}"
    hit, cached = _state.cross_proc_cache_get(cache_key)
    if hit:
        return dict(cached or {})
    max_age = _cross_process_stale_s(ctx)
    payload: dict[str, Any] | None = None
    with contextlib.suppress(Exception):
        payload = union_fn(bus_dir, max_age_s=max_age, exclude_pid=os.getpid(), root_swarm_id=room)
    live: dict[str, dict[str, Any]] = {}
    if isinstance(payload, dict):
        for section in ("active_turns", "streams"):
            entries = payload.get(section)
            if not isinstance(entries, dict):
                continue
            for sid, entry in entries.items():
                if isinstance(entry, dict) and str(sid or "").strip():
                    live.setdefault(str(sid), dict(entry))
        activity = payload.get("activity")
        if isinstance(activity, dict):
            for sid, entry in activity.items():
                if isinstance(entry, dict) and str(sid or "").strip():
                    live.setdefault(str(sid), dict(entry))
    _state.cross_proc_cache_put(cache_key, live)
    return live


def _cross_process_session_live(
    sid: str,
    live_map: dict[str, dict[str, Any]],
    now_ts: float,
    *,
    ctx: Any = None,
) -> bool:
    """True when a peer process's shard proves ``sid`` is inside a live turn/tool."""
    entry = live_map.get(str(sid or ""))
    if not isinstance(entry, dict):
        return False
    if entry.get("settled"):
        return False
    phase = str(entry.get("phase") or "").strip().lower()
    has_tools = bool(entry.get("has_active_tools"))
    if phase and phase not in ("thinking", "generating", "streaming", "tool", "tools", "tool_running", "awaiting_tool", "launching") and not has_tools:
        return False
    upd = float(entry.get("updated_ts") or entry.get("turn_started_ts") or entry.get("since_ts") or 0.0)
    if upd <= 0.0:
        return True  # shard presence with no stamp still means "do not reclaim a peer"
    names = [str(entry.get("active_tool_name") or "")]
    names.extend(str(t or "") for t in (entry.get("active_tool_names") or ()))
    is_long = has_tools or any(n.strip().lower() in _state._LONG_RUNNING_TOOLS for n in names)
    limit = _heartbeat_limit(entry, long_tool=is_long, ctx=ctx)
    return (now_ts - upd) < float(limit)


def _has_live_stream_activity(sid: str, now_ts: float, *, ctx: Any = None) -> bool:
    if not sid:
        return False
    eh = _state._event_hub()
    if eh is None:
        return False
    _ACTIVE_PHASES = ("thinking", "generating", "streaming", "tool", "tools", "tool_running", "awaiting_tool")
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
                        limit = _heartbeat_limit(meta, long_tool=is_long, ctx=ctx)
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
        limit = _heartbeat_limit(snap, long_tool=is_long, ctx=ctx)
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
    root_swarm_id: str = "",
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
    launching = {str(x) for x in (rt.get("launching") or ()) if x}
    active_runners = rt.get("active_runners") or ()
    queued = rt.get("queued_wakes") or ()
    cooldown = rt.get("cooldown_timers") or ()
    cross_map: dict[str, dict[str, Any]] | None = None
    for sid in sids:
        if sid in active_sessions or sid in sub_reg or sid in launching:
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
        # R-04: a member owned by another live gateway is invisible to every source above.
        # Only the sharded sidecar union (writer-PID fenced) can give the cross-process
        # negative that must precede a reclaim.
        if cross_map is None:
            cross_map = _cross_process_live_map(
                root_swarm_id or str(scope_id or ""), ctx=ctx
            )
        if cross_map and _cross_process_session_live(sid, cross_map, now_ts, ctx=ctx):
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


# ── Wave 3.4A (FRIC-09): revive a 'waiting' step whose lane can never return ──
#
# A step parked on `waiting` is woken by a message or by its assignee's next turn. When the
# assignee is *retired* (or its roster row is gone), nothing will ever wake that step: the board
# shows a waiting lane and the scope never closes. Reviving it to `pending` with no assignee lets
# the normal dispatcher re-spawn the lane, instead of a human noticing a silent wedge.

_STRANDED_WAITING_GRACE_S = 90.0


def _stranded_waiting_enabled(ctx: Any = None) -> bool:
    raw_env = str(os.environ.get("HERMES_SWARM_REVIVE_STRANDED") or "").strip().lower()
    if raw_env in ("0", "false", "no", "off"):
        return False
    eff_ctx = ctx if ctx is not None else _state._get_ctx()
    if eff_ctx is not None and hasattr(eff_ctx, "get_config"):
        for key in ("revive_stranded_waiting", "swarm_revive_stranded_waiting"):
            with contextlib.suppress(Exception):
                val = eff_ctx.get_config(key)
                if val is not None:
                    return bool(val)
    return True


def revive_stranded_waiting(
    conn: sqlite3.Connection,
    *,
    ctx: Any = None,
    now_ts: float | None = None,
    grace_s: float = _STRANDED_WAITING_GRACE_S,
    limit: int = 8,
    rt: dict[str, Any] | None = None,
    act_map: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Revive ``waiting`` steps whose assignee is retired/gone; returns the revived records.

    Only a *provably* dead assignee (missing roster row, `retired`, or `error` with no live turn
    past the grace window) qualifies, so a parked teammate waiting for its next steer is never
    touched (that is S4's job). The step returns to ``pending`` with its assignee cleared, so the
    ordinary dispatcher spawns a fresh lane; every revive is reported as a watchdog action.
    """
    if conn is None or not _stranded_waiting_enabled(ctx):
        return []
    now = float(now_ts if now_ts is not None else time.time())
    grace = max(1.0, float(grace_s or _STRANDED_WAITING_GRACE_S))
    if rt is None or act_map is None:
        snap, _shutting = _runtime_snapshot(None)
        rt = dict(rt if rt is not None else snap or {})
        act_map = dict(act_map if act_map is not None else _live_activity_map(None))
    out: list[dict[str, Any]] = []
    try:
        rows = conn.execute(
            "SELECT s.*, sc.state AS scope_state, sc.closed_ts AS scope_closed_ts, "
            "sc.loop_spec_json AS scope_loop_spec_json, "
            "sc.root_swarm_id AS root_swarm_id, COALESCE(sc.owner_session, '') AS scope_owner "
            "FROM steps s JOIN scopes sc ON sc.scope_id = s.scope_id "
            "WHERE s.status = 'waiting' AND sc.state IN ('open', 'closing') "
            "AND (sc.closed_ts IS NULL OR sc.closed_ts = 0) ORDER BY s.step_id ASC LIMIT ?",
            (max(1, int(limit or 8)) * 4,),
        ).fetchall()
    except Exception as exc:
        _state._log.debug("revive_stranded_waiting scan failed: %s", exc)
        return []
    for raw in rows:
        if len(out) >= max(1, int(limit or 8)):
            break
        step = dict(raw)
        # TOPO-07: a lane of a suspended scope is parked on purpose; reviving it would hand the
        # work to a fresh assignee mid-pause and defeat the operator's hold.
        if _scope_row_suspended({"state": step.get("scope_state"), "loop_spec_json": step.get("scope_loop_spec_json")}):
            continue
        esc = _state._parse_json_obj(step.get("escalation_json"))
        if str(esc.get("state") or "") == "open":
            continue
        cs = str(step.get("child_session") or "").strip()
        if not cs:
            continue
        scope_id = str(step.get("scope_id") or "")
        try:
            mrow = conn.execute(
                "SELECT * FROM roster WHERE scope_id = ? AND child_session = ?",
                (scope_id, cs),
            ).fetchone()
        except Exception:
            continue
        member = dict(mrow) if mrow is not None else None
        member_state = str((member or {}).get("state") or "").strip().lower()
        reason = ""
        if member is None:
            reason = "assignee_row_missing"
        elif member_state == "retired":
            reason = "assignee_retired"
        elif member_state == "error":
            root_id = str(step.get("root_swarm_id") or scope_id)
            live = _session_is_live(
                scope_id,
                member,
                cs,
                rt,
                act_map,
                now,
                ctx=ctx,
                root_swarm_id=root_id,
            )
            if not live:
                reason = "assignee_error_and_dead"
        if not reason:
            continue
        stamps = [
            float(step.get("ended_ts") or 0.0),
            float(step.get("started_ts") or 0.0),
            float((member or {}).get("stopped_ts") or 0.0),
            float((member or {}).get("last_seen_ts") or 0.0),
        ]
        last = max([s for s in stamps if s > 0.0] or [0.0])
        if last > 0.0 and (now - last) < grace:
            continue  # a retry/close may still be racing this revive
        try:
            cur = conn.execute(
                "UPDATE steps SET status = 'pending', child_session = NULL, subagent_id = NULL "
                "WHERE scope_id = ? AND step_id = ? AND status = 'waiting'",
                (scope_id, int(step.get("step_id") or 0)),
            )
            conn.commit()
        except Exception as exc:
            _state._log.debug("revive stranded step %s failed: %s", step.get("step_id"), exc)
            continue
        if int(cur.rowcount or 0) <= 0:
            continue
        out.append(
            {
                "rule": "stranded_waiting_revived",
                "scope_id": scope_id,
                "step_id": int(step.get("step_id") or 0),
                "lane_key": str(step.get("lane_key") or step.get("name") or ""),
                "target_session": cs,
                "reason": reason,
                "message": f"Step {step.get('step_id')} was waiting on a lane that cannot return ({reason}); returned to pending for re-dispatch.",
            }
        )
    return out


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
    stale_after = max(
        30.0,
        float(_state.sweep_budget_s()) * 6.0,
    )
    lock_token = _state.sweep_lock_acquire(stale_after_s=stale_after)
    if not lock_token:
        return None
    all_actions: list[dict[str, Any]] = []
    try:
        for target_db in targets:
            if _state._STOP_EVENT.is_set() or (local_stop is not None and local_stop.is_set()):
                break
            conn: sqlite3.Connection | None = None
            dir_token = _state.sidecar_dir_set(os.path.dirname(os.path.abspath(str(target_db))))
            try:
                conn = b.connect(target_db, pooled=False)
                with contextlib.suppress(Exception):
                    revived = revive_stranded_waiting(conn, ctx=_state._get_ctx())
                    if revived:
                        all_actions.extend(revived)
                all_actions.extend(_sweep.run_once(conn, ctx=_state._get_ctx()) or [])
            except Exception as exc:
                with _state._STATE_LOCK:
                    _state._STATS["last_error"] = str(exc)
                _state._log.debug("watchdog sweep error (%s): %s", target_db, exc)
            finally:
                _state.sidecar_dir_reset(dir_token)
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
        return all_actions
    finally:
        _state.sweep_lock_release(lock_token)
