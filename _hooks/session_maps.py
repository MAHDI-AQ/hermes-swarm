"""In-RAM opt-in, discovery, cold-session, role-hint, and turn-mutation tracking maps."""

from __future__ import annotations

import contextlib
import time
import json
import os
import threading
from collections.abc import Mapping
from collections import OrderedDict
from typing import Any

from . import db_conn as _db_conn
from .state import (
    _ACTIVE_TURN_EPOCH, _ACTIVE_TURN_START_TS, _COLD_FAST_LOCK, _DYN_REMINDER_SENT, _KNOWN_COLD_SESSIONS,
    _LIVE_LLM_SESSIONS, _NON_SWARM_LOCK, _NON_SWARM_SEEN, _NON_SWARM_TTL_SECONDS, _NUDGED_TURNS,
    _NUDGED_TURNS_LOCK, _NUDGED_TURNS_TTL_SECONDS, _OPT_IN_LOCK, _OPT_OUT_HYDRATED, _OPT_OUT_SESSIONS, _REARM, _REARM_LOCK,
    _RECENT_SWARM_CAP, _RECENT_SWARM_LOCK, _RECENT_SWARM_SESSIONS, _RECENT_SWARM_TTL_SECONDS,
    _ROLE_HINT_LOCK, _ROLE_HINT_QUEUE, _SEEN_STEERS, _SEEN_STEER_LOCK, _SESSION_COORDS,
    _SESSION_COORDS_LOCK, _SESSION_KEY_TO_IDS, _SLASH_OPT_IN_SESSIONS, _STICKY_PROMPT_MODE, _SUSPENDED_SCOPES,
    _SWARM_ARMED_HINT, _SWARM_DISCOVERY_SESSIONS, _SWARM_OPT_IN_SESSIONS, _TELEMETRY_CAP, _TOOL_CALL_COUNTED,
    _TOOL_CALL_ERR_COUNTED, _TOOL_CALL_INNER, _TOOL_CALL_LOCK, _TURN_MUTATING_CWD, _TURN_MUTATING_TERMINAL,
    _TURN_MUT_LOCK, _TURN_STATUS_ONLY_SESSIONS, _tip_alias_clear, _tip_alias_get, _tip_alias_set, _bus_mod,
    REARM_CAP, REARM_MAX_CHARS, _SESSION_ROLE_PROFILES, _TERMINAL_CAP, _TERMINAL_TTL_SECONDS, _TIP_ALIAS_LOCK,
    _TIP_ALIAS_MAP, _event_hub, _loop_driver,
)

def _clear_seen_steers(*session_ids: str) -> None:
    sids = {str(s).strip() for s in session_ids if str(s or "").strip()}
    if not sids:
        return
    with _SEEN_STEER_LOCK:
        for k in [k for k in _SEEN_STEERS if k[0] in sids]:
            _SEEN_STEERS.pop(k, None)


def _clear_rearm(*session_ids: str) -> None:
    sids = {str(s).strip() for s in session_ids if str(s or "").strip()}
    if not sids:
        return
    with _REARM_LOCK:
        for sid in sids:
            _REARM.pop(sid, None)

def _clear_non_swarm_seen(*session_ids: str) -> None:
    sids = {str(s).strip() for s in session_ids if str(s or "").strip()}
    if not sids:
        return
    with _NON_SWARM_LOCK:
        for k in [k for k in _NON_SWARM_SEEN if k[1] in sids]:
            _NON_SWARM_SEEN.pop(k, None)
    with _COLD_FAST_LOCK:
        for sid in sids:
            _KNOWN_COLD_SESSIONS.pop(sid, None)


def _mark_known_cold_session(session_id: str, db_sig: tuple[int, int], db_key: str) -> None:
    sid = str(session_id or "").strip()
    if not sid:
        return
    now = time.monotonic()
    with _COLD_FAST_LOCK:
        _KNOWN_COLD_SESSIONS[sid] = (now, db_sig, db_key)
        _KNOWN_COLD_SESSIONS.move_to_end(sid)
        while len(_KNOWN_COLD_SESSIONS) > _TELEMETRY_CAP:
            _KNOWN_COLD_SESSIONS.popitem(last=False)


def _is_non_swarm_seen(session_id: str) -> bool:
    """O(1) RAM check (with DB mtime validation) for recently confirmed non-swarm sessions; zero DB opens."""
    sid = str(session_id or "").strip()
    if not sid:
        return False
    now = time.monotonic()
    matched: list[tuple[str, float, tuple[int, int]]] = []
    with _NON_SWARM_LOCK:
        for (k_db, k_sid), (neg_ts, neg_sig) in _NON_SWARM_SEEN.items():
            if k_sid == sid:
                matched.append((k_db, neg_ts, neg_sig))
    if not matched:
        return False
    for k_db, neg_ts, neg_sig in matched:
        if (now - neg_ts) < _NON_SWARM_TTL_SECONDS:
            if not k_db or _db_conn._db_file_sig(k_db) == neg_sig:
                return True
    return False


def _is_in_ram_swarm_maps(session_id: str) -> bool:
    """True if session_id is tracked in RAM swarm session coordinate or tip-alias maps."""
    sid = str(session_id or "").strip()
    if not sid:
        return False
    with _SESSION_COORDS_LOCK:
        if sid in _SESSION_COORDS:
            return True
    with _TIP_ALIAS_LOCK:
        if sid in _TIP_ALIAS_MAP:
            return True
    tip_to_canon = globals().get("_TIP_TO_CANON")
    if isinstance(tip_to_canon, Mapping) and sid in tip_to_canon:
        return True
    return False

def _bind_session_to_scope(
    session_id: str,
    root_swarm_id: str = "",
    scope_id: str = "",
    *,
    canonical: str = "",
    role_profile: str = "",
) -> None:
    """Bind a live seat session id (including a freshly rebuilt child id) to its scope in RAM.

    The host may run a persistent seat under a session id that differs from the roster's
    canonical ``child_session``: a launch placeholder, a cold relaunch, or a compacted tip.
    Tool handlers and wake routing resolve through the in-RAM coordinates / tip alias first,
    so an unbound real session reports ``no_scope`` even though the DB row exists. This helper
    keeps the positive maps authoritative and clears any cached negative ("non-swarm") entry.
    """
    sid = str(session_id or "").strip()
    canon = str(canonical or "").strip()
    if not sid and not canon:
        return
    root = str(root_swarm_id or "").strip()
    sc = str(scope_id or "").strip()
    ids = tuple(dict.fromkeys(x for x in (sid, canon) if x))
    if canon and sid and sid != canon:
        try:
            _tip_alias_set(sid, canon)
        except Exception:
            pass
    for one in ids:
        if root or sc:
            with _SESSION_COORDS_LOCK:
                _SESSION_COORDS[one] = (root, sc)
                while len(_SESSION_COORDS) > _TELEMETRY_CAP:
                    _SESSION_COORDS.pop(next(iter(_SESSION_COORDS)), None)
        if role_profile:
            with _SESSION_COORDS_LOCK:
                _SESSION_ROLE_PROFILES[one] = str(role_profile).strip().lower()
        _clear_non_swarm_seen(one)
        _mark_recent_swarm_session(one)


def _is_known_cold_session(session_id: str) -> bool:
    sid = str(session_id or "").strip()
    if not sid:
        return False
    with _COLD_FAST_LOCK:
        item = _KNOWN_COLD_SESSIONS.get(sid)
    if item is None:
        return False
    _, cached_sig, cached_db_key = item
    # If a test monkeypatched _db_path or _open, verify DB signature matches cached cold state.
    if _db_conn._explicit_db_override() or not _db_conn._is_default_open():
        cur_db = _db_conn._resolve_hook_db_path(sid) or ""
        if cur_db != cached_db_key or _db_conn._db_file_sig(cur_db) != cached_sig:
            return False
    elif cached_db_key:
        if _db_conn._db_file_sig(cached_db_key) != cached_sig:
            return False
    return True

def _mark_recent_swarm_session(session_id: str) -> None:
    sid = str(session_id or "").strip()
    if not sid:
        return
    now = time.monotonic()
    with _RECENT_SWARM_LOCK:
        _RECENT_SWARM_SESSIONS[sid] = now
        _RECENT_SWARM_SESSIONS.move_to_end(sid)
        while len(_RECENT_SWARM_SESSIONS) > _RECENT_SWARM_CAP:
            _RECENT_SWARM_SESSIONS.popitem(last=False)


def _has_recent_swarm_session(session_id: str) -> bool:
    sid = str(session_id or "").strip()
    if not sid:
        return False
    now = time.monotonic()
    with _RECENT_SWARM_LOCK:
        ts = _RECENT_SWARM_SESSIONS.get(sid)
        if ts is None:
            return False
        if (now - ts) > _RECENT_SWARM_TTL_SECONDS:
            _RECENT_SWARM_SESSIONS.pop(sid, None)
            return False
        return True


def _bound_opt_in_set(cache: OrderedDict[str, float], sid: str, now: float) -> None:
    cache[sid] = now
    cache.move_to_end(sid)
    while len(cache) > _TELEMETRY_CAP:
        cache.popitem(last=False)


def mark_swarm_opt_in(
    session_id: str, *, slash_or_skill: bool = False, user_armed: bool = True, durable_clear: bool = True
) -> None:
    """Arm swarm mode for the session; ``durable_clear=False`` stays write-free.

    The per-turn re-affirmation of an already-open scope passes ``durable_clear=False``:
    it must not touch SQLite from the pre-LLM hook. Explicit opt-ins (slash command,
    natural language, scope open) keep the default and erase any durable `/swarm off` row.
    """
    sid = str(session_id or "").strip()
    if not sid:
        return
    now = time.monotonic()
    with _OPT_IN_LOCK:
        if user_armed or slash_or_skill:
            _bound_opt_in_set(_SWARM_OPT_IN_SESSIONS, sid, now)
        if slash_or_skill:
            _bound_opt_in_set(_SLASH_OPT_IN_SESSIONS, sid, now)
        _OPT_OUT_SESSIONS.pop(sid, None)
        _OPT_OUT_HYDRATED.pop(sid, None)
        _TURN_STATUS_ONLY_SESSIONS.pop(sid, None)
    _clear_non_swarm_seen(sid)
    if durable_clear:
        # An explicit re-arm supersedes a durable /swarm off (idempotent, best-effort).
        _clear_persisted_swarm_opt_out(sid)


def mark_swarm_discovery(session_id: str) -> None:
    sid = str(session_id or "").strip()
    if not sid:
        return
    with _OPT_IN_LOCK:
        _bound_opt_in_set(_SWARM_DISCOVERY_SESSIONS, sid, time.monotonic())
    _clear_non_swarm_seen(sid)


def _clear_swarm_discovery(session_id: str) -> None:
    sid = str(session_id or "").strip()
    if not sid:
        return
    with _OPT_IN_LOCK:
        _SWARM_DISCOVERY_SESSIONS.pop(sid, None)


def _is_discovery_locked(session_id: str) -> bool:
    sid = str(session_id or "").strip()
    if not sid:
        return False
    with _OPT_IN_LOCK:
        if sid in _OPT_OUT_SESSIONS or sid in _TURN_STATUS_ONLY_SESSIONS:
            return False
        return sid in _SWARM_DISCOVERY_SESSIONS


def _is_user_armed(session_id: str) -> bool:
    """True when the USER armed swarm mode (slash command OR explicit plain-text opt-in).

    Reading the `swarm` skill sets discovery, not arming: a documentation read must never
    rewrite a session's tool policy. Discovery alone is advisory.
    """
    sid = str(session_id or "").strip()
    if not sid:
        return False
    if _is_opted_out(sid):
        return False
    with _OPT_IN_LOCK:
        if sid in _TURN_STATUS_ONLY_SESSIONS:
            return False
        return sid in _SWARM_OPT_IN_SESSIONS or sid in _SLASH_OPT_IN_SESSIONS


def mark_swarm_opt_out(session_id: str, *, persist: bool = True) -> None:
    """Authoritative disarm: clear RAM arming, sticky prompt, queued hints, and durable state.

    ``persist=False`` keeps the pre-LLM hot path write-free (it may re-detect an
    opt-out from conversation history); the durable row is written by `/swarm off`.
    """
    sid = str(session_id or "").strip()
    if not sid:
        return
    now = time.monotonic()
    with _OPT_IN_LOCK:
        _bound_opt_in_set(_OPT_OUT_SESSIONS, sid, now)
        _SWARM_OPT_IN_SESSIONS.pop(sid, None)
        _SLASH_OPT_IN_SESSIONS.pop(sid, None)
        _SWARM_DISCOVERY_SESSIONS.pop(sid, None)
        _DYN_REMINDER_SENT.pop(sid, None)
        # Freeze the composed prompt section to empty; a stale armed prompt must not survive.
        _STICKY_PROMPT_MODE[sid] = False
        _STICKY_PROMPT_MODE.move_to_end(sid)
        while len(_STICKY_PROMPT_MODE) > _TELEMETRY_CAP:
            _STICKY_PROMPT_MODE.popitem(last=False)
        _OPT_OUT_HYDRATED[sid] = 1.0
        _OPT_OUT_HYDRATED.move_to_end(sid)
        while len(_OPT_OUT_HYDRATED) > _TELEMETRY_CAP:
            _OPT_OUT_HYDRATED.popitem(last=False)
    # Drop the queued one-shot armed hint (and any compaction digest) for this session.
    with _ROLE_HINT_LOCK:
        queued = str(_ROLE_HINT_QUEUE.get(sid) or "")
        if queued and _SWARM_ARMED_HINT in queued:
            _ROLE_HINT_QUEUE.pop(sid, None)
    _clear_rearm(sid)
    _clear_non_swarm_seen(sid)
    if persist:
        _persist_swarm_opt_out(sid)


def _opt_out_kv_key(session_id: str) -> str:
    return f"swarm_opt_out:{session_id}"


def _persist_swarm_opt_out(session_id: str) -> bool:
    """Write the durable opt-out row; never creates a DB that did not already exist."""
    sid = str(session_id or "").strip()
    if not sid:
        return False
    try:
        db_file = _db_conn._resolve_hook_db_path(sid) or ""
        if not db_file or _db_conn._db_missing_for_default_open(db_file):
            return False
        setter = getattr(_bus_mod(), "runtime_kv_set", None)
        if not callable(setter):
            return False
        conn, must_close = _db_conn._open_hook_conn(sid)
        if conn is None:
            return False
        try:
            setter(conn, "global", _opt_out_kv_key(sid), {"opted_out": True, "session_id": sid, "ts": time.time()})
            return True
        finally:
            _db_conn._close_conn(conn, force_close=must_close)
    except Exception:
        return False


def _clear_persisted_swarm_opt_out(session_id: str) -> None:
    """Delete the durable opt-out row after an explicit re-arm; best-effort."""
    sid = str(session_id or "").strip()
    if not sid:
        return
    try:
        db_file = _db_conn._resolve_hook_db_path(sid) or ""
        if not db_file or _db_conn._db_missing_for_default_open(db_file):
            return
        deleter = getattr(_bus_mod(), "runtime_kv_delete", None)
        if not callable(deleter):
            return
        conn, must_close = _db_conn._open_hook_conn(sid)
        if conn is None:
            return
        try:
            deleter(conn, "global", _opt_out_kv_key(sid))
        finally:
            _db_conn._close_conn(conn, force_close=must_close)
    except Exception:
        return


def _load_persisted_swarm_opt_out(session_id: str) -> bool:
    """Read the durable opt-out row without creating or writing anything."""
    sid = str(session_id or "").strip()
    if not sid:
        return False
    try:
        db_file = _db_conn._resolve_hook_db_path(sid) or ""
        if not db_file or _db_conn._db_missing_for_default_open(db_file):
            return False
        getter = getattr(_bus_mod(), "runtime_kv_get", None)
        if not callable(getter):
            return False
        conn, must_close = _db_conn._open_hook_conn(sid, read_only=True)
        if conn is None:
            return False
        try:
            val = getter(conn, "global", _opt_out_kv_key(sid), default=None)
            return bool(isinstance(val, Mapping) and val.get("opted_out"))
        finally:
            _db_conn._close_conn(conn, force_close=must_close)
    except Exception:
        return False


def _hydrate_opt_out(session_id: str) -> bool:
    """Lazily hydrate a durable opt-out once per session per process (read-only)."""
    sid = str(session_id or "").strip()
    if not sid:
        return False
    with _OPT_IN_LOCK:
        if sid in _OPT_OUT_SESSIONS:
            return True
        if sid in _OPT_OUT_HYDRATED:
            return False
    found = _load_persisted_swarm_opt_out(sid)
    with _OPT_IN_LOCK:
        _OPT_OUT_HYDRATED[sid] = 1.0 if found else 0.0
        _OPT_OUT_HYDRATED.move_to_end(sid)
        while len(_OPT_OUT_HYDRATED) > _TELEMETRY_CAP:
            _OPT_OUT_HYDRATED.popitem(last=False)
        if found:
            _bound_opt_in_set(_OPT_OUT_SESSIONS, sid, time.monotonic())
            _SWARM_OPT_IN_SESSIONS.pop(sid, None)
            _SLASH_OPT_IN_SESSIONS.pop(sid, None)
    return bool(found)


def _is_opted_out(session_id: str) -> bool:
    """True if this session opted out in RAM or via a durable /swarm off row."""
    return _is_opted_out_ram(session_id) or _hydrate_opt_out(session_id)


def _mark_turn_status_only(session_id: str, active: bool) -> None:
    sid = str(session_id or "").strip()
    if not sid:
        return
    with _OPT_IN_LOCK:
        if active:
            _bound_opt_in_set(_TURN_STATUS_ONLY_SESSIONS, sid, time.monotonic())
        else:
            _TURN_STATUS_ONLY_SESSIONS.pop(sid, None)


def _clear_opt_in(*session_ids: str) -> None:
    sids = {str(s).strip() for s in session_ids if str(s or "").strip()}
    if not sids:
        return
    with _OPT_IN_LOCK:
        for sid in sids:
            _SWARM_OPT_IN_SESSIONS.pop(sid, None)
            _SLASH_OPT_IN_SESSIONS.pop(sid, None)
            _SWARM_DISCOVERY_SESSIONS.pop(sid, None)
            _OPT_OUT_SESSIONS.pop(sid, None)
            _OPT_OUT_HYDRATED.pop(sid, None)
            _TURN_STATUS_ONLY_SESSIONS.pop(sid, None)
            _STICKY_PROMPT_MODE.pop(sid, None)
            _DYN_REMINDER_SENT.pop(sid, None)
            _LIVE_LLM_SESSIONS.pop(sid, None)
    with _ROLE_HINT_LOCK:
        for sid in sids:
            _ROLE_HINT_QUEUE.pop(sid, None)
    with _SESSION_COORDS_LOCK:
        for sid in sids:
            _SESSION_ROLE_PROFILES.pop(sid, None)
    _clear_non_swarm_seen(*sids)


def set_scope_suspended(scope_id: str, suspended: bool) -> None:
    sc = str(scope_id or "").strip()
    if not sc:
        return
    with _OPT_IN_LOCK:
        if suspended:
            _SUSPENDED_SCOPES[sc] = True
        else:
            _SUSPENDED_SCOPES.pop(sc, None)


def is_scope_suspended(scope: Mapping[str, Any] | None) -> bool:
    if not scope:
        return False
    sc_id = str(scope.get("scope_id") or "").strip()
    st = str(scope.get("state") or "").strip().lower()
    if st == "suspended":
        return True
    raw_spec = scope.get("loop_spec_json")
    try:
        spec = json.loads(raw_spec) if isinstance(raw_spec, str) and raw_spec.strip() else (raw_spec if isinstance(raw_spec, Mapping) else {})
    except Exception:
        spec = {}
    if isinstance(spec, Mapping) and ("suspended" in spec or "primary_unlocked" in spec):
        # TOPO-07: the stored scope row is authoritative once it records an opinion. The in-process
        # ``_SUSPENDED_SCOPES`` map stays a cache for rows that predate the persisted flag — it must
        # never override a resume that landed in SQLite (or a pause that landed there and reached a
        # process which never got the call).
        return bool(spec.get("suspended")) or bool(spec.get("primary_unlocked"))
    if sc_id:
        with _OPT_IN_LOCK:
            if _SUSPENDED_SCOPES.get(sc_id):
                return True
    return False


def _is_opted_in_ram(session_id: str) -> bool:
    sid = str(session_id or "").strip()
    if not sid:
        return False
    with _OPT_IN_LOCK:
        return sid in _SWARM_OPT_IN_SESSIONS


def _is_slash_or_skill_opted_in(session_id: str) -> bool:
    sid = str(session_id or "").strip()
    if not sid:
        return False
    with _OPT_IN_LOCK:
        return sid in _SLASH_OPT_IN_SESSIONS


def _is_opted_out_ram(session_id: str) -> bool:
    sid = str(session_id or "").strip()
    if not sid:
        return False
    with _OPT_IN_LOCK:
        return sid in _OPT_OUT_SESSIONS


def _is_turn_status_only(session_id: str) -> bool:
    sid = str(session_id or "").strip()
    if not sid:
        return False
    with _OPT_IN_LOCK:
        return sid in _TURN_STATUS_ONLY_SESSIONS


def _role_hint_put(session_id: str, text: str) -> None:
    sid = str(session_id or "").strip()
    msg = str(text or "").strip()
    if not sid or not msg:
        return
    with _ROLE_HINT_LOCK:
        prev = str(_ROLE_HINT_QUEUE.get(sid, "") or "").strip()
        if prev:
            if msg in prev:
                combined = prev
            else:
                combined = f"{prev}\n{msg}"
        else:
            combined = msg
        _ROLE_HINT_QUEUE[sid] = combined[:REARM_MAX_CHARS]
        _ROLE_HINT_QUEUE.move_to_end(sid)
        while len(_ROLE_HINT_QUEUE) > REARM_CAP:
            _ROLE_HINT_QUEUE.popitem(last=False)


def _role_hint_take(session_id: str) -> str:
    sid = str(session_id or "").strip()
    if not sid:
        return ""
    with _ROLE_HINT_LOCK:
        return str(_ROLE_HINT_QUEUE.pop(sid, "") or "")


def _dedupe_tcid_once(cache: OrderedDict[tuple[str, str], float], session_id: str, tool_call_id: str) -> bool:
    if not tool_call_id:
        return True
    canon = _tip_alias_get(session_id) or session_id
    key = (canon, str(tool_call_id))
    now = time.monotonic()
    with _TOOL_CALL_LOCK:
        prev = cache.get(key)
        if prev is not None and (now - prev) < _TERMINAL_TTL_SECONDS:
            return False
        cache[key] = now
        cache.move_to_end(key)
        while len(cache) > _TERMINAL_CAP:
            cache.popitem(last=False)
    return True


def _mark_tool_call_counted(session_id: str, tool_call_id: str) -> bool:
    return _dedupe_tcid_once(_TOOL_CALL_COUNTED, session_id, tool_call_id)


def _mark_tool_error_counted(session_id: str, tool_call_id: str) -> bool:
    return _dedupe_tcid_once(_TOOL_CALL_ERR_COUNTED, session_id, tool_call_id)


def _remember_tool_call_inner(session_id: str, tool_call_id: str, inner_name: str) -> None:
    if not session_id or not tool_call_id or not inner_name:
        return
    canon = _tip_alias_get(session_id) or session_id
    key = (canon, str(tool_call_id))
    with _TOOL_CALL_LOCK:
        _TOOL_CALL_INNER[key] = str(inner_name)
        _TOOL_CALL_INNER.move_to_end(key)
        while len(_TOOL_CALL_INNER) > _TERMINAL_CAP:
            _TOOL_CALL_INNER.popitem(last=False)


def _take_tool_call_inner(session_id: str, tool_call_id: str) -> str:
    if not session_id or not tool_call_id:
        return ""
    canon = _tip_alias_get(session_id) or session_id
    with _TOOL_CALL_LOCK:
        val = _TOOL_CALL_INNER.pop((canon, str(tool_call_id)), "")
        if not val and canon != session_id:
            val = _TOOL_CALL_INNER.pop((session_id, str(tool_call_id)), "")
        return val


def _record_live_llm_session(session_id: str) -> None:
    sid = str(session_id or "").strip()
    if not sid:
        return
    now = time.monotonic()
    with _OPT_IN_LOCK:
        _LIVE_LLM_SESSIONS[sid] = now
        _LIVE_LLM_SESSIONS.move_to_end(sid)
        while len(_LIVE_LLM_SESSIONS) > _TELEMETRY_CAP:
            _LIVE_LLM_SESSIONS.popitem(last=False)


def _turn_mut_mark(session_id: str, cwd: str = "") -> None:
    if not session_id:
        return
    with _TURN_MUT_LOCK:
        if len(_TURN_MUTATING_TERMINAL) >= _TELEMETRY_CAP:
            _TURN_MUTATING_TERMINAL.clear()
            _TURN_MUTATING_CWD.clear()
        _TURN_MUTATING_TERMINAL.add(session_id)
        if cwd:
            _TURN_MUTATING_CWD[session_id] = cwd


def _turn_mut_clear(*session_ids: str) -> None:
    with _TURN_MUT_LOCK:
        for sid in session_ids:
            if sid:
                _TURN_MUTATING_TERMINAL.discard(sid)
                _TURN_MUTATING_CWD.pop(sid, None)
                _ACTIVE_TURN_EPOCH.pop(sid, None)
                _ACTIVE_TURN_START_TS.pop(sid, None)


def _turn_epoch_pin(session_id: str, wake_count: Any = 0, last_turn_end_ts: Any = 0.0) -> None:
    if not session_id:
        return
    with _TURN_MUT_LOCK:
        if len(_ACTIVE_TURN_EPOCH) >= _TELEMETRY_CAP:
            _ACTIVE_TURN_EPOCH.clear()
            _ACTIVE_TURN_START_TS.clear()
        _ACTIVE_TURN_EPOCH[session_id] = max(1, int(wake_count or 0) + 1)
        _ACTIVE_TURN_START_TS[session_id] = float(last_turn_end_ts or 0.0)


def _turn_epoch_pinned(session_id: str) -> tuple[int | None, float | None]:
    if not session_id:
        return None, None
    with _TURN_MUT_LOCK:
        return _ACTIVE_TURN_EPOCH.get(session_id), _ACTIVE_TURN_START_TS.get(session_id)


def _turn_mut_has(*session_ids: str) -> bool:
    with _TURN_MUT_LOCK:
        return any(bool(sid and sid in _TURN_MUTATING_TERMINAL) for sid in session_ids)


def _turn_mut_cwd(*session_ids: str) -> str:
    with _TURN_MUT_LOCK:
        for sid in session_ids:
            if sid:
                val = _TURN_MUTATING_CWD.get(sid, "")
                if val and os.path.isdir(val):
                    return val
    return ""


def _nudged_turn_check_and_mark(canon_sid: str, turn_key: str) -> bool:
    """Return True if already nudged this turn; otherwise mark and return False (LRU-bounded)."""
    key = (str(canon_sid or ""), str(turn_key or ""))
    now = time.monotonic()
    with _NUDGED_TURNS_LOCK:
        prev = _NUDGED_TURNS.get(key)
        if prev is not None and (now - prev) < _NUDGED_TURNS_TTL_SECONDS:
            _NUDGED_TURNS.move_to_end(key)
            return True
        _NUDGED_TURNS[key] = now
        _NUDGED_TURNS.move_to_end(key)
        while len(_NUDGED_TURNS) > _TELEMETRY_CAP:
            _NUDGED_TURNS.popitem(last=False)
    return False


def _nudged_turn_clear(*session_ids: str) -> None:
    sids = {str(s).strip() for s in session_ids if str(s or "").strip()}
    if not sids:
        return
    with _NUDGED_TURNS_LOCK:
        for k in [k for k in _NUDGED_TURNS if k[0] in sids]:
            _NUDGED_TURNS.pop(k, None)


# ── conversation rooms: compaction-proof session identity (Wave 28.1B) ───────
# A chat is not a session id. Compaction rotates the session id inside one conversation, and
# gateway delivery, lane env and opt-in all key on "which chat is this". The host reports the
# conversation root; we keep ``conversation_id -> sessions`` with the session id as the
# fallback key, so a rotated session keeps its room without ever inventing a lineage.
_ROOM_LOCK = threading.RLock()
#: conversation_id -> the session ids seen in that conversation (ordered, bounded).
_CONVERSATION_ROOMS: OrderedDict[str, "OrderedDict[str, float]"] = OrderedDict()
#: session_id -> conversation_id (only when the host actually reported one).
_SESSION_CONVERSATION: dict[str, str] = {}
ROOM_BINDING_CAP = _TELEMETRY_CAP


def _conversation_env() -> str:
    """The conversation id the host exported for this process (``""`` when it did not)."""
    for name in ("HERMES_CONVERSATION_ID", "HERMES_SESSION_CONVERSATION_ID"):
        raw = str(os.environ.get(name) or "").strip()
        if raw:
            return raw
    return ""


def _bind_conversation_room(session_id: str, conversation_id: str = "") -> str:
    """Bind ``session_id`` to its conversation room; returns the room key to route on.

    ``conversation_id`` empty (hosts that predate it, kanban workers, cold probes) falls back to
    the session id itself, so every caller gets a stable key without a lineage guess.
    """
    sid = str(session_id or "").strip()
    if not sid:
        return ""
    conv = str(conversation_id or "").strip() or _conversation_env()
    with _ROOM_LOCK:
        if not conv:
            conv = _SESSION_CONVERSATION.get(sid, "")
        if conv:
            _SESSION_CONVERSATION[sid] = conv
            members = _CONVERSATION_ROOMS.setdefault(conv, OrderedDict())
            members[sid] = time.monotonic()
            _CONVERSATION_ROOMS.move_to_end(conv)
            while len(members) > ROOM_BINDING_CAP:
                members.popitem(last=False)
            while len(_CONVERSATION_ROOMS) > ROOM_BINDING_CAP:
                _CONVERSATION_ROOMS.popitem(last=False)
            while len(_SESSION_CONVERSATION) > ROOM_BINDING_CAP:
                _SESSION_CONVERSATION.pop(next(iter(_SESSION_CONVERSATION)), None)
    return conv or sid


def _room_key_for_session(session_id: str) -> str:
    """The conversation room for ``session_id``, or the session id when none is known."""
    sid = str(session_id or "").strip()
    if not sid:
        return ""
    with _ROOM_LOCK:
        conv = _SESSION_CONVERSATION.get(sid) or ""
    return conv or sid


def _sessions_in_room(session_or_room: str) -> tuple[str, ...]:
    """Every session id in the same conversation room (a plain session answers ``(itself,)``)."""
    key = str(session_or_room or "").strip()
    if not key:
        return ()
    with _ROOM_LOCK:
        conv = _SESSION_CONVERSATION.get(key) or key
        members = _CONVERSATION_ROOMS.get(conv)
        if members:
            return tuple(members.keys())
    return (key,)


def _forget_conversation_rooms(*session_ids: str, conversation_id: str = "") -> int:
    """Drop the room bindings for the given sessions (or a whole conversation)."""
    sids = {str(s or "").strip() for s in session_ids if str(s or "").strip()}
    conv = str(conversation_id or "").strip()
    removed = 0
    with _ROOM_LOCK:
        for sid in sids:
            bound = _SESSION_CONVERSATION.pop(sid, "")
            if bound:
                removed += 1
                members = _CONVERSATION_ROOMS.get(bound)
                if members is not None:
                    members.pop(sid, None)
                    if not members:
                        _CONVERSATION_ROOMS.pop(bound, None)
        if conv:
            members = _CONVERSATION_ROOMS.pop(conv, None)
            if members is not None:
                removed += len(members)
                for sid in list(members):
                    if _SESSION_CONVERSATION.get(sid) == conv:
                        _SESSION_CONVERSATION.pop(sid, None)
    return removed


def _forget_session_bindings(*session_ids: str, conversation_id: str = "") -> dict[str, int]:
    """Full session teardown: room bindings plus the lane env injected into its tool children.

    Runs on session delete/reset/finalize. The lane env half lives in the runner (it owns the
    marker the sweep reads), so it is reached through the facade and never imported directly.
    """
    sids = {str(s or "").strip() for s in session_ids if str(s or "").strip()}
    out = {"rooms": 0, "lane_env": 0}
    out["rooms"] = _forget_conversation_rooms(*sids, conversation_id=conversation_id)
    clear_lane_env = None
    try:
        ld = _loop_driver()
        clear_lane_env = getattr(ld, "clear_lane_env", None) if ld is not None else None
    except Exception:
        clear_lane_env = None
    if callable(clear_lane_env):
        for sid in sids:
            try:
                out["lane_env"] += int(clear_lane_env(sid) or 0)
            except Exception:
                continue
    return out


def _on_session_delete(
    *,
    session_id: str = "",
    conversation_id: str = "",
    deleted_ids: Any = None,
    **_: Mapping,
) -> None:
    """``on_session_delete``: cancel live scopes/runners & tombstone RAM for single/bulk deletes."""
    try:
        ids: list[str] = []
        primary = str(session_id or "").strip()
        if primary:
            ids.append(primary)
        if isinstance(deleted_ids, (list, tuple, set)):
            for item in deleted_ids:
                s = str(item or "").strip()
                if s and s not in ids:
                    ids.append(s)
        conv = str(conversation_id or "").strip()
        if not ids and not conv:
            return
        # RACE-03: halt any active scopes/runners/timers owned by deleted session(s) before purging RAM.
        try:
            from . import lifecycle as _lc  # type: ignore[import-not-found]
        except Exception:
            _lc = None
        try:
            from . import activity as _act  # type: ignore[import-not-found]
        except Exception:
            _act = None
        halt_fn = getattr(_lc, "halt_owner_scopes_on_user_stop", None) if _lc is not None else None
        clear_act_fn = getattr(_act, "_clear_live_activity", None) if _act is not None else None
        pop_coords_fn = getattr(_act, "_session_coords_pop", None) if _act is not None else None
        cancel_timer_fn = getattr(_act, "_cancel_settle_timer", None) if _act is not None else None
        stream_store = getattr(_event_hub, "LIVE_MEMBER_STREAM", None)
        clear_stream_fn = getattr(stream_store, "clear_session", None) if stream_store is not None else None
        for sid in ids:
            # Resolve alias chain BEFORE clearing so halt_owner_scopes sees A2->A1.
            if callable(halt_fn):
                with contextlib.suppress(Exception):
                    halt_fn(sid, reason="session_deleted")
            if callable(cancel_timer_fn):
                with contextlib.suppress(Exception):
                    cancel_timer_fn(sid)
            if callable(clear_stream_fn):
                with contextlib.suppress(Exception):
                    clear_stream_fn(sid)
            if callable(clear_act_fn):
                with contextlib.suppress(Exception):
                    clear_act_fn(sid, reason="session_deleted")
            if callable(pop_coords_fn):
                with contextlib.suppress(Exception):
                    pop_coords_fn(sid)
            # CI5-03 / END5-05: clear BOTH forward & reverse tip aliases and session_key_to_ids.
            with contextlib.suppress(Exception):
                _tip_alias_clear(sid)
            with contextlib.suppress(Exception):
                with _SESSION_COORDS_LOCK:
                    _SESSION_KEY_TO_IDS.pop(sid, None)
                    for skey in [k for k, v in _SESSION_KEY_TO_IDS.items() if isinstance(v, set) and sid in v]:
                        v = _SESSION_KEY_TO_IDS.get(skey)
                        if isinstance(v, set):
                            v.discard(sid)
                            if not v:
                                _SESSION_KEY_TO_IDS.pop(skey, None)
            _clear_opt_in(sid)
            _clear_seen_steers(sid)
            _clear_rearm(sid)
            _clear_non_swarm_seen(sid)
            _nudged_turn_clear(sid)
            _turn_mut_clear(sid)
            _forget_session_bindings(sid, conversation_id=conv if (sid == primary or not primary) else "")
        if not ids and conv:
            _forget_session_bindings("", conversation_id=conv)
    except Exception:
        return


def _on_session_finalize(*, session_id: str = "", conversation_id: str = "", **_: Mapping) -> None:
    """``on_session_finalize``: the conversation is closing; drop its room and lane env."""
    try:
        sid = str(session_id or "").strip()
        conv = str(conversation_id or "").strip()
        if not sid and not conv:
            return
        _forget_session_bindings(sid, conversation_id=conv)
    except Exception:
        return


def _deliver_to_session(ctx: Any, session_id: str, text: str) -> dict[str, Any]:
    """Deliver one agent turn to a session via ``ctx.inject_message``.

    Note: Hermes v1.0.8 ``ctx.emit_to_session(session_id, event, payload=None)`` pushes
    a viewer UI event (NOT a chat turn), so passing prompt text as ``event`` was invalid.
    """
    out: dict[str, Any] = {"ok": False, "mode": "", "session_id": str(session_id or "")}
    sid = str(session_id or "").strip()
    body = str(text or "")
    if not sid or not body:
        out["error"] = "no session or no text"
        return out
    room = _room_key_for_session(sid)
    inject = getattr(ctx, "inject_message", None) if ctx is not None else None
    if callable(inject):
        for target in [room or sid, sid]:
            try:
                if inject(body, session_key=target):
                    out.update({"ok": True, "mode": "inject_message", "target": target})
                    return out
            except Exception:
                continue
    out["error"] = "host has no inject_message delivery path for this session"
    return out
