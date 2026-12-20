"""Watchdog discovery: live runtime/activity snapshots, partitioned roots, legacy-root exclusion,
and the per-scope eligibility guards (vanished ``project_root``, paused pods, campaign epochs).
"""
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


def _sync_baton_mod() -> Any:
    """Resolve ``_runner.sync_baton`` lazily without circular imports (fail-safe)."""
    try:
        from .._runner import sync_baton as _sb  # type: ignore[import-not-found]
        return _sb
    except Exception:
        pass
    try:
        from _runner import sync_baton as _sb  # type: ignore[no-redef]
        return _sb
    except Exception:
        pass
    ld = _state._loop_driver()
    if ld is not None and (hasattr(ld, "sync_wait_active") or hasattr(ld, "notify_scope_state_changed")):
        return ld
    return None


def _sync_wait_active(scope_id: str = "") -> bool:
    """True when a synchronous wait=True baton is actively blocked on *scope_id*."""
    sb = _sync_baton_mod()
    fn = getattr(sb, "sync_wait_active", None) if sb is not None else None
    if callable(fn):
        try:
            return bool(fn(str(scope_id or "")))
        except Exception as exc:
            _state._log.debug("watchdog sync_wait_active check failed (%s): %s", scope_id, exc)
    return False


def _notify_sync_baton(scope_id: str, *, reason: str = "") -> None:
    """Wake any synchronous baton waiter after watchdog mutates step/scope state."""
    sid = str(scope_id or "").strip()
    if not sid:
        return
    sb = _sync_baton_mod()
    fn = getattr(sb, "notify_scope_state_changed", None) if sb is not None else None
    if callable(fn):
        try:
            fn(sid, reason=str(reason or ""))
        except Exception as exc:
            _state._log.debug("watchdog notify_scope_state_changed failed (%s): %s", sid, exc)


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
        step_i = int(step.get("step_id") or 0)
        b = _state._bus()
        run_imm = getattr(b, "_run_immediate", None) if b is not None else None

        def _revive_tx(_sid: str = scope_id, _step_id: int = step_i) -> int:
            cur = conn.execute(
                "UPDATE steps SET status = 'pending', child_session = NULL, subagent_id = NULL "
                "WHERE scope_id = ? AND step_id = ? AND status = 'waiting'",
                (_sid, _step_id),
            )
            return int(cur.rowcount or 0)

        try:
            if callable(run_imm):
                changed = int(run_imm(conn, _revive_tx) or 0)
            else:
                changed = _revive_tx()
                conn.commit()
        except Exception as exc:
            _state._log.debug("revive stranded step %s failed: %s", step.get("step_id"), exc)
            continue
        if changed <= 0:
            continue
        _notify_sync_baton(scope_id, reason="watchdog_revived_step")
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
    # Strictly above supervisor wedge-restart threshold (poll_s * 6 = 60s) so slow sweeps never overlap.
    stale_after = max(
        75.0,
        float(_state.sweep_budget_s()) * 13.0,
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


# ---------------------------------------------------------------------------
# LIFE2-07 / SILENT-05 / SILENT-04 guards
# ---------------------------------------------------------------------------
#: Reason recorded on a scope whose ``project_root`` vanished mid-run.
WORKSPACE_MISSING_REASON = "paused_workspace_missing"
#: Action rules the guards below emit (kept stable: the board and tests read them).
WORKSPACE_MISSING_RULE = "workspace_missing"
PAUSED_POD_RULE = "paused_pod_idle"
CAMPAIGN_ADVANCE_RULE = "campaign_epoch_advance"

#: Keys a loop_spec/vision_anchor may carry the project root under, in precedence order.
_ROOT_KEYS = ("project_root", "repo_root", "cwd", "workspace", "root_dir")


def _project_root_of(row: dict[str, Any] | None) -> str:
    """Best-effort project root from ``loop_spec_json`` then ``vision_anchor_json``."""
    if not row:
        return ""
    for raw in (row.get("loop_spec_json"), row.get("vision_anchor_json")):
        obj = _state._parse_json_obj(raw)
        for key in _ROOT_KEYS:
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def _dir_exists(path: str) -> bool:
    try:
        return bool(path) and os.path.isdir(path)
    except (OSError, ValueError):
        return False


def _watchdog_state(conn: sqlite3.Connection, scope_id: str) -> dict[str, Any]:
    b = _state._bus()
    get = getattr(b, "scope_watchdog_state_get", None) if b is not None else None
    if not callable(get):
        return {}
    try:
        return dict(get(conn, scope_id) or {})
    except Exception:  # noqa: BLE001 - a state read must never break a sweep
        return {}


def _watchdog_state_put(conn: sqlite3.Connection, scope_id: str, state: dict[str, Any]) -> None:
    b = _state._bus()
    put = getattr(b, "scope_watchdog_state_set", None) if b is not None else None
    if not callable(put):
        return
    with contextlib.suppress(Exception):
        put(conn, scope_id, state)


def _emit_scope_event(
    conn: sqlite3.Connection,
    scope_id: str,
    event_type: str,
    payload: dict[str, Any],
    *,
    root_id: str = "",
) -> None:
    """Append the event to the durable ledger, then wake SSE/WS subscribers (best effort)."""
    b = _state._bus()
    if b is None:
        return
    with contextlib.suppress(Exception):
        b.event_append(conn, scope_id, event_type, payload=dict(payload))
    pub = getattr(b, "_publish_scope_event", None)
    if callable(pub):
        with contextlib.suppress(Exception):
            pub(
                conn,
                event_type,
                root_swarm_id=str(root_id or scope_id),
                scope_id=scope_id,
                session_id="",
                payload=dict(payload),
            )


def _pause_missing_workspace(conn: sqlite3.Connection, scope: dict[str, Any], scope_id: str, reason: str) -> dict[str, Any]:
    """Suspend a scope (never close it) and park its open steps. Returns the bus result."""
    b = _state._bus()
    pause_fn = getattr(b, "scope_pause", None) if b is not None else None
    if callable(pause_fn):
        try:
            res = pause_fn(conn, scope_id, reason=reason, actor_session="watchdog", pause_open_steps=True)
            if isinstance(res, dict):
                if res.get("ok"):
                    _notify_sync_baton(scope_id, reason="pause")
                return res
            return {"ok": False, "error": "scope_pause returned a non-dict result"}
        except Exception as exc:  # noqa: BLE001 - one scope never stops the sweep
            _state._log.debug("watchdog workspace pause skipped (%s): %s", scope_id, exc)
            return {"ok": False, "error": str(exc)}
    # Fallback for a bus without ``scope_pause``: write the same SQLite suspension flag
    # ``scope_is_paused``/``_scope_row_suspended`` read, so the scope still stops being swept.
    try:
        patch = {
            "suspended": True,
            "suspended_ts": float(time.time()),
            "suspend_reason": reason,
            "suspended_by": "watchdog",
        }
        patch_fn = getattr(b, "scope_patch_loop_spec", None) if b is not None else None
        if callable(patch_fn):
            patch_fn(conn, scope_id, patch)
        else:
            spec = _state._parse_json_obj(scope.get("loop_spec_json"))
            spec.update(patch)
            run_imm = getattr(b, "_run_immediate", None) if b is not None else None
            if callable(run_imm):
                run_imm(
                    conn,
                    lambda: conn.execute(
                        "UPDATE scopes SET loop_spec_json=? WHERE scope_id=?",
                        (json.dumps(spec, ensure_ascii=False), scope_id),
                    ),
                )
            else:
                conn.execute("UPDATE scopes SET loop_spec_json=? WHERE scope_id=?", (json.dumps(spec, ensure_ascii=False), scope_id))
                conn.commit()
        _notify_sync_baton(scope_id, reason="pause")
        return {"ok": True, "scope_id": scope_id, "paused": True, "paused_step_ids": []}
    except (sqlite3.Error, ValueError, TypeError) as exc:
        _state._log.debug("watchdog workspace pause fallback failed (%s): %s", scope_id, exc)
        return {"ok": False, "error": str(exc)}


def _is_watchdog_workspace_pause(scope: dict[str, Any]) -> bool:
    spec = _state._parse_json_obj(scope.get("loop_spec_json"))
    return (
        not spec.get("user_stopped")
        and bool(spec.get("suspended"))
        and str(spec.get("suspend_reason") or "") == WORKSPACE_MISSING_REASON
        and str(spec.get("suspended_by") or "") == "watchdog"
    )


def _write_sql(conn: sqlite3.Connection, fn: Any) -> None:
    b = _state._bus()
    run_imm = getattr(b, "_run_immediate", None) if b is not None else None
    if callable(run_imm):
        run_imm(conn, fn)
    else:
        fn()
        conn.commit()


def _resume_restored_workspace(
    conn: sqlite3.Connection, scope: dict[str, Any], scope_id: str, paused_step_ids: list[int],
) -> dict[str, Any]:
    """Auto-clear ONLY a watchdog-owned ``paused_workspace_missing`` pause when the folder reappears."""
    if not _is_watchdog_workspace_pause(scope):
        return {"ok": False, "reason": "not_watchdog_workspace_pause"}
    b = _state._bus()
    resume_fn = getattr(b, "scope_resume", None) if b is not None else None
    if callable(resume_fn):
        with contextlib.suppress(Exception):
            res = resume_fn(conn, scope_id, actor_session="watchdog", resume_steps=True)
            if isinstance(res, dict) and res.get("ok"):
                _notify_sync_baton(scope_id, reason="resume_workspace_restored")
                return res
    try:
        patch = {"suspended": False, "suspend_reason": "", "suspended_by": "", "suspended_ts": 0.0}
        patch_fn = getattr(b, "scope_patch_loop_spec", None) if b is not None else None
        if callable(patch_fn):
            patch_fn(conn, scope_id, patch)
        else:
            spec = _state._parse_json_obj(scope.get("loop_spec_json"))
            spec.update(patch)
            _write_sql(conn, lambda: conn.execute(
                "UPDATE scopes SET loop_spec_json=? WHERE scope_id=?", (json.dumps(spec, ensure_ascii=False), scope_id),
            ))
        clean_ids = [int(i) for i in paused_step_ids if int(i) > 0]
        if clean_ids:
            marks = ",".join("?" * len(clean_ids))
            _write_sql(conn, lambda: conn.execute(
                f"UPDATE steps SET status='pending' WHERE scope_id=? AND status='paused' AND step_id IN ({marks})",
                (scope_id, *clean_ids),
            ))
        _notify_sync_baton(scope_id, reason="resume_workspace_restored")
        return {"ok": True, "scope_id": scope_id, "resumed": True, "resumed_step_ids": list(paused_step_ids)}
    except (sqlite3.Error, ValueError, TypeError) as exc:
        _state._log.debug("watchdog workspace auto-resume failed (%s): %s", scope_id, exc)
        return {"ok": False, "error": str(exc)}


def enforce_workspace_present(
    conn: sqlite3.Connection,
    scope: dict[str, Any],
    root_scope: dict[str, Any],
    *,
    scope_id: str,
    root_id: str,
    now_ts: float,
) -> dict[str, Any] | None:
    """LIFE2-07: pause (never close) a scope whose previously observed project root vanished.

    Greenfield subfolders that have never been observed on disk (``root_ever_seen_ts <= 0``)
    are NOT paused. When a watchdog-owned ``paused_workspace_missing`` folder reappears (and
    the scope is not ``user_stopped``), the pause is automatically cleared.
    """
    root = _project_root_of(scope) or _project_root_of(root_scope)
    if not root:
        return None
    if _dir_exists(root):
        st_now: dict[str, Any] = {}
        try:
            st_now = dict(_watchdog_state(conn, scope_id) or {}) if scope.get("state") == "open" else {}
        except Exception:  # noqa: BLE001
            st_now = {}
        changed = False
        if float(st_now.get("root_ever_seen_ts") or 0.0) <= 0.0 and scope.get("state") == "open":
            st_now["root_ever_seen_ts"] = float(now_ts)
            changed = True
        wm = st_now.get("workspace_missing")
        if wm:
            st_now.pop("workspace_missing", None)
            changed = True
        if changed:
            with contextlib.suppress(Exception):
                _watchdog_state_put(conn, scope_id, st_now)
        if _is_watchdog_workspace_pause(scope):
            paused_ids = [
                int(x) for x in ((wm or {}).get("paused_step_ids") or [])
                if str(x).isdigit() or isinstance(x, int)
            ] if isinstance(wm, dict) else []
            if _resume_restored_workspace(conn, scope, scope_id, paused_ids).get("ok"):
                action: dict[str, Any] = {
                    "rule": WORKSPACE_MISSING_RULE, "scope_id": scope_id, "root_swarm_id": root_id,
                    "project_root": root, "reason": "workspace_restored", "resumed": True,
                    "resumed_step_ids": paused_ids, "ts": float(now_ts),
                }
                _emit_scope_event(
                    conn, scope_id, "scope.resumed",
                    {"reason": "workspace_restored", "project_root": root, "resumed_step_ids": paused_ids,
                     "root_owner_session": str(root_scope.get("owner_session") or scope.get("owner_session") or "")},
                    root_id=root_id,
                )
                return {"skip": False, "restored": True, "project_root": root, "action": action}
        return None
    st = dict(_watchdog_state(conn, scope_id) or {})
    if float(st.get("root_ever_seen_ts") or 0.0) <= 0.0:
        # Greenfield subfolder never observed on disk — do not self-pause.
        return None
    if st.get("workspace_missing"):
        # Already paused and reported for this root: stay out of the rules, emit nothing.
        return {"skip": True, "already": True, "project_root": root}
    paused_ids: list[int] = []
    pause_res = _pause_missing_workspace(conn, scope, scope_id, WORKSPACE_MISSING_REASON)
    for raw_id in (pause_res.get("paused_step_ids") or []):
        with contextlib.suppress(TypeError, ValueError):
            paused_ids.append(int(raw_id))
    action = {
        "rule": WORKSPACE_MISSING_RULE,
        "scope_id": scope_id,
        "root_swarm_id": root_id,
        "project_root": root,
        "reason": WORKSPACE_MISSING_REASON,
        "paused": bool(pause_res.get("ok")),
        "paused_step_ids": paused_ids,
        "ts": float(now_ts),
    }
    if not pause_res.get("ok") and pause_res.get("error"):
        action["error"] = str(pause_res.get("error"))[:240]
    st["workspace_missing"] = {
        "root": root,
        "ts": float(now_ts),
        "reason": WORKSPACE_MISSING_REASON,
        "paused_step_ids": paused_ids,
    }
    _watchdog_state_put(conn, scope_id, st)
    _emit_scope_event(
        conn,
        scope_id,
        "scope.paused",
        {
            "reason": WORKSPACE_MISSING_REASON,
            "project_root": root,
            "paused_step_ids": paused_ids,
            "root_owner_session": str(root_scope.get("owner_session") or scope.get("owner_session") or ""),
        },
        root_id=root_id,
    )
    with _state._STATE_LOCK:
        _state._STATS["workspace_missing_paused"] = int(_state._STATS.get("workspace_missing_paused") or 0) + 1
    _state._log.warning("watchdog paused scope %s: project root %r is gone", scope_id, root)
    return {"skip": True, "already": False, "project_root": root, "action": action}


# --- SILENT-05: paused pods are intentionally idle, never nudged/revived/escalated ---
def _step_pod_labels(step: dict[str, Any]) -> set[str]:
    """Every label a step can be addressed by in the cockpit (workstream, lane, name)."""
    pkt = _state._parse_json_obj(step.get("work_packet_json"))
    labels: set[str] = set()
    for raw in (pkt.get("workstream"), pkt.get("lane_key"), step.get("lane_key"), step.get("name")):
        lbl = str(raw or "").strip().lower()
        if lbl:
            labels.add(lbl)
    return labels


def _paused_pod_labels(conn: sqlite3.Connection, scope_id: str) -> set[str]:
    """One query per scope: the labels paused on this scope row (empty for most scopes)."""
    b = _state._bus()
    fn = getattr(b, "pod_list_paused", None) if b is not None else None
    if not callable(fn):
        return set()
    try:
        return {str(x).strip().lower() for x in (fn(conn, scope_id) or []) if str(x or "").strip()}
    except Exception:  # noqa: BLE001
        return set()


def _paused_pod_index(
    steps: list[dict[str, Any]], paused_labels: set[str]
) -> tuple[set[int], set[str]]:
    """(paused step ids, sessions every one of whose steps sits in a paused pod)."""
    if not paused_labels:
        return set(), set()
    step_ids: set[int] = set()
    member_all: dict[str, bool] = {}
    for st in steps:
        hit = bool(_step_pod_labels(st) & paused_labels)
        if hit:
            with contextlib.suppress(TypeError, ValueError):
                step_ids.add(int(st.get("step_id") or 0))
        cs = str(st.get("child_session") or "")
        if cs:
            member_all[cs] = member_all.get(cs, True) and hit
    return step_ids, {cs for cs, ok in member_all.items() if ok}


def _campaign_epoch_of(conn: sqlite3.Connection, campaign_id: str, epoch_num: int) -> dict[str, Any] | None:
    try:
        row = conn.execute(
            "SELECT * FROM epochs WHERE campaign_id=? AND epoch_num=?", (campaign_id, int(epoch_num))
        ).fetchone()
    except sqlite3.Error:
        return None
    return dict(row) if row is not None else None


def _pending_backlog_count(conn: sqlite3.Connection, campaign_id: str) -> int:
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM backlog_items WHERE campaign_id=? AND status='pending'",
            (campaign_id,),
        ).fetchone()
    except sqlite3.Error:
        return 0
    try:
        return int(row["n"] or 0) if row is not None else 0
    except (TypeError, ValueError, IndexError):
        return 0


def maybe_advance_campaign_epoch(
    conn: sqlite3.Connection,
    scope: dict[str, Any],
    root_scope: dict[str, Any],
    active_steps: list[dict[str, Any]],
    *,
    now_ts: float,
    root_id: str = "",
) -> dict[str, Any] | None:
    """SILENT-04: the sweep advances a finished campaign epoch when the LLM never does.

    ``active_steps`` is the caller's already-filtered view (the sweep drops superseded
    steps). Advancement is only taken for an **active** campaign whose current epoch is open,
    whose every real step is ``done``, and where at least one of those steps finished *inside*
    this epoch (so an idle campaign with no work is never churned). One advance per epoch is
    latched in the same ``watchdog_state_json`` flag store the nudge budgets use, so a second
    sweep in the same epoch is a no-op. Never raises.
    """
    try:
        b = _state._bus()
        camp_fn = getattr(b, "campaign_for_scope", None) if b is not None else None
        ep_close = getattr(b, "epoch_close", None) if b is not None else None
        ep_start = getattr(b, "epoch_start", None) if b is not None else None
        if not (callable(camp_fn) and callable(ep_close) and callable(ep_start)):
            return None
        scope_id = str(scope.get("scope_id") or "")
        camp = camp_fn(conn, scope_id) or {}
        if not isinstance(camp, dict) or not camp:
            return None
        if str(camp.get("state") or "").strip().lower() not in ("active", "running"):
            return None
        cid = str(camp.get("campaign_id") or "")
        cur = int(camp.get("current_epoch") or 0)
        max_ep = int(camp.get("max_epochs") or 0)
        if not cid or cur <= 0 or (max_ep > 0 and cur >= max_ep):
            return None
        epoch = _campaign_epoch_of(conn, cid, cur)
        if epoch is None or str(epoch.get("state") or "").strip().lower() not in ("active", "open", "running"):
            return None
        started = float(epoch.get("started_ts") or 0.0)
        active_view = list(active_steps)
        if not active_view or any(str(s.get("status") or "") != "done" for s in active_view):
            return None
        if not any(started > 0.0 and float(s.get("ended_ts") or 0.0) >= started for s in active_view):
            return None
        mode = str(camp.get("mode") or "").strip().lower()
        if _pending_backlog_count(conn, cid) <= 0 and mode not in ("metric", "overnight"):
            return None
        st = _watchdog_state(conn, scope_id)
        adv = st.get("campaign_epoch")
        if isinstance(adv, dict) and int(adv.get("epoch") or 0) >= cur:
            return None
        closed = ep_close(conn, cid, summary="watchdog advanced the epoch: every task finished")
        if not isinstance(closed, dict) or not closed.get("ok"):
            return None
        brk = closed.get("breakers") if isinstance(closed.get("breakers"), dict) else {}
        if brk.get("tripped"):
            upd_fn = getattr(b, "campaign_update", None)
            if callable(upd_fn):
                with contextlib.suppress(Exception):
                    upd_fn(conn, cid, state="paused", pause_reason=str(brk.get("reason") or "breaker_tripped"))
            st["campaign_epoch"] = {"epoch": cur, "ts": float(now_ts), "advanced": False, "reason": "breaker_tripped"}
            _watchdog_state_put(conn, scope_id, st)
            return {
                "rule": CAMPAIGN_ADVANCE_RULE,
                "scope_id": scope_id,
                "root_swarm_id": root_id or scope_id,
                "campaign_id": cid,
                "epoch": cur,
                "advanced": False,
                "paused": True,
                "breakers": brk,
                "ts": float(now_ts),
            }
        nex = ep_start(conn, cid, coordinator_session=str(scope.get("owner_session") or ""))
        next_ep = int((nex or {}).get("epoch_num") or 0) if isinstance(nex, dict) else 0
        st["campaign_epoch"] = {"epoch": cur, "next_epoch": next_ep, "ts": float(now_ts), "advanced": bool(next_ep)}
        _watchdog_state_put(conn, scope_id, st)
        action: dict[str, Any] = {
            "rule": CAMPAIGN_ADVANCE_RULE,
            "scope_id": scope_id,
            "root_swarm_id": root_id or scope_id,
            "campaign_id": cid,
            "epoch": cur,
            "next_epoch": next_ep,
            "advanced": bool(next_ep),
            "paused": False,
            "steps_done": len(active_view),
            "ts": float(now_ts),
        }
        _emit_scope_event(
            conn,
            scope_id,
            "campaign.epoch_advanced",
            {"campaign_id": cid, "epoch": cur, "next_epoch": next_ep, "by": "watchdog"},
            root_id=root_id or scope_id,
        )
        with _state._STATE_LOCK:
            _state._STATS["campaign_epoch_advanced"] = int(_state._STATS.get("campaign_epoch_advanced") or 0) + 1
        return action
    except Exception as exc:  # noqa: BLE001 - a campaign guard must never kill the sweep
        _state._log.debug("watchdog campaign epoch advance skipped: %s", exc)
        return None
