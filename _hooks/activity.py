"""Live activity tracking, stream settle timers, and session coordinate caches."""

from __future__ import annotations

import threading
import time
from typing import Any

from .session_maps import _clear_non_swarm_seen
from .state import (
    LIVE_ACTIVITY, LIVE_ACTIVITY_LOCK, _SESSION_COORDS, _SESSION_COORDS_LOCK, _SESSION_KEY_TO_IDS,
    _SESSION_ROLE_PROFILES, _SETTLED_TIMERS, _SETTLE_LOCK, _TELEMETRY_CAP, _coerce_text, _event_hub, _rt,
    _tip_alias_get, _read_session_env, logger,
)

def _bump_live_rev() -> int:
    with LIVE_ACTIVITY_LOCK:
        _rt.live_rev += 1
        return int(_rt.live_rev)


def get_live_rev() -> int:
    """Return monotonic revision bumped on every live activity or telemetry update."""
    with LIVE_ACTIVITY_LOCK:
        return int(_rt.live_rev)


def get_live_activity_snapshot() -> tuple[int, dict[str, dict[str, Any]]]:
    """Return (live_rev, {canonical_session_id: activity_dict}) for board_state / plugin_api."""
    with LIVE_ACTIVITY_LOCK:
        snap = {sid: dict(val) for sid, val in LIVE_ACTIVITY.items()}
        return int(_rt.live_rev), snap


def get_live_activity_map() -> dict[str, dict[str, Any]]:
    """Return a thread-safe {session_id: activity_dict} copy for watchdog liveness checks."""
    with LIVE_ACTIVITY_LOCK:
        return {sid: dict(val) for sid, val in LIVE_ACTIVITY.items()}


_CANONICAL_ACTIVITY_KINDS = frozenset(
    {
        "thinking",
        "writing",
        "reading",
        "searching",
        "running",
        "waiting_tool",
        "coordinating",
        "reviewing",
        "standby",
        "done",
        "blocked",
    }
)
_LEGACY_TO_CANON_ACTIVITY = {
    "thinking": "thinking",
    "think": "thinking",
    "commentary": "thinking",
    "write": "writing",
    "writing": "writing",
    "edit": "writing",
    "read": "reading",
    "reading": "reading",
    "vision": "reading",
    "search": "searching",
    "searching": "searching",
    "run": "running",
    "running": "running",
    "test": "running",
    "browser": "running",
    "tool": "running",
    "wait": "waiting_tool",
    "waiting": "waiting_tool",
    "waiting_tool": "waiting_tool",
    "awaiting_tool": "waiting_tool",
    "approval": "waiting_tool",
    "post": "coordinating",
    "spawn": "coordinating",
    "coord": "coordinating",
    "coordinating": "coordinating",
    "escalate": "coordinating",
    "submit": "coordinating",
    "review": "reviewing",
    "reviewing": "reviewing",
    "standby": "standby",
    "idle": "standby",
    "done": "done",
    "completed": "done",
    "blocked": "blocked",
    "error": "blocked",
    "failed": "blocked",
}
_QA_ROLE_PROFILES = frozenset({"verifier", "auditor", "breaker", "critic", "security"})


def _normalize_activity_kind(raw_ak: str = "", legacy_kind: str = "") -> str:
    ak = str(raw_ak or "").strip().lower()
    if ak in _CANONICAL_ACTIVITY_KINDS:
        return ak
    if ak in _LEGACY_TO_CANON_ACTIVITY:
        return _LEGACY_TO_CANON_ACTIVITY[ak]
    lk = str(legacy_kind or "").strip().lower()
    if lk in _CANONICAL_ACTIVITY_KINDS:
        return lk
    return _LEGACY_TO_CANON_ACTIVITY.get(lk, "running")

def _session_coords_set(session_id: str, root_swarm_id: str, scope_id: str) -> None:
    sid = str(session_id or "").strip()
    root_id = str(root_swarm_id or scope_id or "").strip()
    sc_id = str(scope_id or root_id or "").strip()
    if not sid or not (root_id or sc_id):
        return
    canon = _tip_alias_get(sid) or sid
    with _SESSION_COORDS_LOCK:
        for target in dict.fromkeys((sid, canon)):
            _SESSION_COORDS[target] = (root_id, sc_id)
            _SESSION_COORDS.move_to_end(target)
        while len(_SESSION_COORDS) > _TELEMETRY_CAP:
            _SESSION_COORDS.popitem(last=False)
    _clear_non_swarm_seen(sid, canon)


def _session_coords_get(session_id: str) -> tuple[str, str] | None:
    sid = str(session_id or "").strip()
    if not sid:
        return None
    canon = _tip_alias_get(sid) or sid
    with _SESSION_COORDS_LOCK:
        return _SESSION_COORDS.get(canon) or _SESSION_COORDS.get(sid)


def _session_coords_pop(session_id: str) -> None:
    """Remove stale ``_SESSION_COORDS`` entries for *session_id* and its canonical alias."""
    sid = str(session_id or "").strip()
    if not sid:
        return
    canon = _tip_alias_get(sid) or sid
    with _SESSION_COORDS_LOCK:
        for target in dict.fromkeys((sid, canon)):
            _SESSION_COORDS.pop(target, None)


def _record_session_role_profile(session_id: str, role_profile: str) -> None:
    sid = str(session_id or "").strip()
    role = str(role_profile or "").strip().lower()
    if not sid or not role:
        return
    canon = _tip_alias_get(sid) or sid
    with _SESSION_COORDS_LOCK:
        for target in dict.fromkeys((sid, canon)):
            _SESSION_ROLE_PROFILES[target] = role
            _SESSION_ROLE_PROFILES.move_to_end(target)
        while len(_SESSION_ROLE_PROFILES) > _TELEMETRY_CAP:
            _SESSION_ROLE_PROFILES.popitem(last=False)


def _get_session_role_profile(session_id: str) -> str:
    sid = str(session_id or "").strip()
    if not sid:
        return ""
    canon = _tip_alias_get(sid) or sid
    with _SESSION_COORDS_LOCK:
        return str(_SESSION_ROLE_PROFILES.get(canon) or _SESSION_ROLE_PROFILES.get(sid) or "")


def _record_session_key_binding(session_id: str, session_key: str = "") -> None:
    sid = str(session_id or "").strip()
    if not sid:
        return
    skey = str(session_key or "").strip() or _read_session_env("HERMES_SESSION_KEY")
    if not skey:
        return
    with _SESSION_COORDS_LOCK:
        bucket = _SESSION_KEY_TO_IDS.setdefault(skey, set())
        bucket.add(sid)
        if len(_SESSION_KEY_TO_IDS) > _TELEMETRY_CAP:
            oldest = next(iter(_SESSION_KEY_TO_IDS))
            if oldest != skey:
                _SESSION_KEY_TO_IDS.pop(oldest, None)


def _sessions_for_key_or_id(session_key: str = "", session_id: str = "", *extra_ids: str) -> list[str]:
    out: list[str] = []
    for raw in (session_id, *extra_ids):
        sid = str(raw or "").strip()
        if sid and sid not in out:
            out.append(sid)
    skey = str(session_key or "").strip()
    if skey:
        with _SESSION_COORDS_LOCK:
            mapped = list(_SESSION_KEY_TO_IDS.get(skey, ()))
        for item in mapped:
            if item and item not in out:
                out.append(item)
        if skey not in out:
            if skey in _SESSION_COORDS or skey in LIVE_ACTIVITY or skey in _event_hub.LIVE_MEMBER_STREAM:
                out.append(skey)
    return out


def _publish_telemetry_delta(root_id: str, scope_id: str, step_id: int, session_id: str, rev: int) -> None:
    if not (root_id or scope_id):
        return
    try:
        _event_hub.EVENT_HUB.publish(
            "telemetry.delta",
            root_swarm_id=root_id,
            scope_id=scope_id,
            session_id=session_id,
            payload={"step_id": int(step_id or 0), "live_rev": int(rev)},
        )
    except Exception:
        pass


def touch_live_activity(
    session_id: str,
    *,
    activity_kind: str = "",
    kind: str = "",
    label: str = "",
    detail: str = "",
    tool: str = "",
    root_swarm_id: str = "",
    scope_id: str = "",
    keep_since_ts: bool = True,
    min_interval_s: float = 1.5,
    ok: bool | None = None,
) -> None:
    """Update thread-safe LIVE_ACTIVITY with canonical 11-state fields and optional publish throttling."""
    if not session_id:
        return
    canon = _tip_alias_get(session_id) or session_id
    now_ts = time.time()
    eff_ak = _normalize_activity_kind(activity_kind, kind)
    eff_kind = str(kind or eff_ak or "tool")[:32]
    eff_label = str(label or "")[:80]
    eff_detail = str(detail or eff_label or "")[:120]
    tool_s = str(tool or "")[:48]
    eff_ok = True if ok is None else bool(ok)

    entry: dict[str, Any]
    with LIVE_ACTIVITY_LOCK:
        prev = LIVE_ACTIVITY.get(canon)
        if (
            min_interval_s > 0.0
            and isinstance(prev, dict)
            and prev.get("activity_kind") == eff_ak
            and prev.get("tool") == tool_s
            and prev.get("label") == eff_label
            and prev.get("detail") == eff_detail
            and (now_ts - float(prev.get("updated_ts") or 0.0)) < min_interval_s
        ):
            prev["updated_ts"] = now_ts
            return
        since_ts = now_ts
        if keep_since_ts and isinstance(prev, dict):
            prev_ak = str(prev.get("activity_kind") or _normalize_activity_kind("", str(prev.get("kind") or "")))
            prev_tool = str(prev.get("tool") or "")
            if prev_ak == eff_ak and (prev_tool == tool_s or not tool_s):
                since_ts = float(prev.get("since_ts") or now_ts)
        if len(LIVE_ACTIVITY) >= _TELEMETRY_CAP and canon not in LIVE_ACTIVITY:
            oldest = min(LIVE_ACTIVITY.items(), key=lambda kv: kv[1].get("since_ts", 0.0))[0]
            LIVE_ACTIVITY.pop(oldest, None)
        entry = {
            "kind": eff_kind,
            "activity_kind": eff_ak,
            "label": eff_label,
            "detail": eff_detail,
            "activity_detail": eff_detail,
            "tool": tool_s,
            "since_ts": since_ts,
            "updated_ts": now_ts,
            "ok": eff_ok,
        }
        LIVE_ACTIVITY[canon] = entry
        _rt.live_rev += 1
        rev = int(_rt.live_rev)
    coords = (root_swarm_id, scope_id) if (root_swarm_id or scope_id) else _session_coords_get(canon)
    if coords and (coords[0] or coords[1]):
        try:
            _event_hub.EVENT_HUB.publish(
                "activity.update",
                root_swarm_id=coords[0],
                scope_id=coords[1],
                session_id=canon,
                payload={"activity": dict(entry), "live_rev": rev},
            )
        except Exception:
            pass


def _set_live_activity(
    session_id: str,
    *,
    kind: str,
    label: str,
    detail: str = "",
    tool: str = "",
    root_swarm_id: str = "",
    scope_id: str = "",
    activity_kind: str = "",
    ok: bool | None = None,
) -> None:
    touch_live_activity(
        session_id,
        activity_kind=activity_kind or _normalize_activity_kind("", kind),
        kind=kind,
        label=label,
        detail=detail,
        tool=tool,
        root_swarm_id=root_swarm_id,
        scope_id=scope_id,
        keep_since_ts=False,
        min_interval_s=0.0,
        ok=ok,
    )


def _clear_live_activity(*session_ids: str, reason: str = "") -> None:
    cleared: list[str] = []
    with LIVE_ACTIVITY_LOCK:
        removed = False
        for sid in session_ids:
            if not sid:
                continue
            if LIVE_ACTIVITY.pop(sid, None) is not None:
                removed = True
                cleared.append(sid)
            canon = _tip_alias_get(sid)
            if canon and canon != sid and LIVE_ACTIVITY.pop(canon, None) is not None:
                removed = True
                cleared.append(canon)
        if removed:
            _rt.live_rev += 1
        rev = int(_rt.live_rev)
    if cleared:
        seen_pub: set[str] = set()
        for sid in cleared:
            canon = _tip_alias_get(sid) or sid
            if canon in seen_pub:
                continue
            seen_pub.add(canon)
            coords = _session_coords_get(canon) or _session_coords_get(sid)
            if coords and (coords[0] or coords[1]):
                try:
                    _event_hub.EVENT_HUB.publish(
                        "activity.clear",
                        root_swarm_id=coords[0],
                        scope_id=coords[1],
                        session_id=canon,
                        payload={"reason": str(reason or ""), "live_rev": rev},
                    )
                except Exception:
                    pass


def _current_stream_gen(session_id: str) -> int:
    hub = getattr(_event_hub, "EVENT_HUB", None)
    if hub is None or not session_id:
        return 0
    fn = getattr(hub, "get_stream_gen", None)
    if callable(fn):
        try:
            return int(fn(session_id) or 0)
        except Exception:
            pass
    lock = getattr(hub, "_lock", None)
    smap = getattr(hub, "_stream_gen", None)
    if isinstance(smap, dict):
        if lock is not None:
            with lock:
                return int(smap.get(session_id, 0) or 0)
        return int(smap.get(session_id, 0) or 0)
    return 0


def _cancel_settle_timer(session_id: str) -> None:
    sid = str(session_id or "").strip()
    if not sid:
        return
    with _SETTLE_LOCK:
        prev = _SETTLED_TIMERS.pop(sid, None)
    if prev is not None:
        try:
            prev[1].cancel()
        except Exception:
            pass


def cancel_settled_timers_for_sessions(session_ids: Any) -> int:
    """Cancel and remove pending settled-stream expiry timers for *session_ids* (alias-aware)."""
    if isinstance(session_ids, str):
        raw_iter: tuple[Any, ...] = (session_ids,)
    else:
        try:
            raw_iter = tuple(session_ids or ())
        except TypeError:
            raw_iter = ()
    targets: list[str] = []
    for raw in raw_iter:
        sid = str(raw or "").strip()
        if not sid:
            continue
        if sid not in targets:
            targets.append(sid)
        alias = _tip_alias_get(sid)
        if alias and alias not in targets:
            targets.append(alias)
    if not targets:
        return 0
    popped: list[threading.Timer] = []
    with _SETTLE_LOCK:
        for sid in targets:
            prev = _SETTLED_TIMERS.pop(sid, None)
            if prev is not None:
                popped.append(prev[1])
    cancelled = 0
    for tm in popped:
        try:
            tm.cancel()
            cancelled += 1
        except Exception:
            pass
    return cancelled


def _cancel_all_settle_timers() -> None:
    with _SETTLE_LOCK:
        timers = list(_SETTLED_TIMERS.values())
        _SETTLED_TIMERS.clear()
    for _, tm in timers:
        try:
            tm.cancel()
        except Exception:
            pass


def _clear_member_stream_immediate(
    *session_ids: str,
    root_swarm_id: str = "",
    scope_id: str = "",
    reason: str = "",
) -> None:
    seen: set[str] = set()
    for raw_sid in session_ids:
        sid = str(raw_sid or "").strip()
        if not sid or sid in seen:
            continue
        seen.add(sid)
        _cancel_settle_timer(sid)
        _event_hub.stream_clear(
            sid,
            root_swarm_id=root_swarm_id,
            scope_id=scope_id,
            reason=reason,
        )


def _clear_if_settled_stream(
    *session_ids: str,
    root_swarm_id: str = "",
    scope_id: str = "",
    reason: str = "next_turn",
) -> None:
    store = getattr(_event_hub, "LIVE_MEMBER_STREAM", None)
    if store is None:
        return
    seen: set[str] = set()
    for raw_sid in session_ids:
        sid = str(raw_sid or "").strip()
        if not sid or sid in seen:
            continue
        seen.add(sid)
        try:
            snap = store.snapshot(sid)
        except Exception:
            snap = None
        if isinstance(snap, dict) and str(snap.get("phase") or "").strip().lower() == "settled":
            _clear_member_stream_immediate(
                sid,
                root_swarm_id=root_swarm_id,
                scope_id=scope_id,
                reason=reason,
            )


def _settle_member_stream(
    session_id: str,
    *,
    root_swarm_id: str = "",
    scope_id: str = "",
    reason: str = "session_end",
    grace_seconds: float | None = None,
) -> bool:
    """Keep final stream text visible briefly in ``phase='settled'`` to prevent turn-end UI blink."""
    sid = str(session_id or "").strip()
    if not sid:
        return False
    eff_grace = float(grace_seconds if grace_seconds is not None else _rt.settle_grace_seconds)
    _cancel_settle_timer(sid)
    now = time.time()
    r_id = str(root_swarm_id or "")
    sc_id = str(scope_id or "")
    snap: dict[str, Any] | None = None

    settle_fn = getattr(_event_hub, "stream_settle", None)
    if callable(settle_fn):
        try:
            res = settle_fn(
                sid,
                root_swarm_id=r_id,
                scope_id=sc_id,
                reason=str(reason or "session_end"),
                settled_ts=now,
            )
            if isinstance(res, dict):
                snap = res
        except TypeError:
            try:
                res = settle_fn(sid, root_swarm_id=r_id, scope_id=sc_id, reason=str(reason or "session_end"))
                if isinstance(res, dict):
                    snap = res
            except Exception:
                snap = None
        except Exception:
            snap = None

    if snap is None:
        store = getattr(_event_hub, "LIVE_MEMBER_STREAM", None)
        if store is None:
            return False
        lock = getattr(store, "_lock", None)
        entries = getattr(store, "_entries", None)
        copy_fn = getattr(store, "_copy_entry", None)
        if lock is None or not isinstance(entries, dict):
            return False
        with lock:
            entry = entries.get(sid)
            if entry is None:
                return False
            entry["phase"] = "settled"
            entry["settled_ts"] = float(now)
            entry["active_tools"] = {}
            entry["updated_ts"] = float(now)
            if r_id:
                entry["root_swarm_id"] = r_id
            if sc_id:
                entry["scope_id"] = sc_id
            snap = copy_fn(entry) if callable(copy_fn) else dict(entry)
            snap.setdefault("settled_ts", float(now))
        gen_now = _current_stream_gen(sid)
        try:
            _event_hub.EVENT_HUB.publish(
                "stream.settled",
                root_swarm_id=str(snap.get("root_swarm_id") or r_id),
                scope_id=str(snap.get("scope_id") or sc_id),
                session_id=sid,
                payload={
                    "phase": "settled",
                    "settled_ts": float(snap.get("settled_ts") or now),
                    "active_tools": {},
                    "stream_gen": gen_now,
                    "turn_started_ts": float(snap.get("turn_started_ts") or 0.0),
                    "reason": str(reason or "session_end"),
                },
            )
        except Exception:
            pass

    gen_at_settle = _current_stream_gen(sid)
    settled_ts_val = float(snap.get("settled_ts") or now)
    eff_root = str(snap.get("root_swarm_id") or r_id)
    eff_scope = str(snap.get("scope_id") or sc_id)

    with _SETTLE_LOCK:
        _rt.settle_seq += 1
        token = _rt.settle_seq

        def _expire() -> None:
            try:
                with _SETTLE_LOCK:
                    cur = _SETTLED_TIMERS.get(sid)
                    if cur is None or cur[0] != token:
                        return
                    _SETTLED_TIMERS.pop(sid, None)
                cur_snap = _event_hub.stream_snapshot(sid)
                if not isinstance(cur_snap, dict):
                    return
                if str(cur_snap.get("phase") or "").strip().lower() != "settled":
                    return
                if _current_stream_gen(sid) != gen_at_settle:
                    return
                cur_settled = float(cur_snap.get("settled_ts") or cur_snap.get("updated_ts") or 0.0)
                if cur_settled > settled_ts_val + 1e-4:
                    return
                _event_hub.stream_clear(
                    sid,
                    root_swarm_id=eff_root,
                    scope_id=eff_scope,
                    reason="settled_timeout",
                )
            except Exception as exc:
                logger.debug("settled stream expiry skipped: %s", exc)

        tm = threading.Timer(max(0.05, eff_grace), _expire)
        tm.daemon = True
        _SETTLED_TIMERS[sid] = (token, tm)
        tm.start()
    return True
