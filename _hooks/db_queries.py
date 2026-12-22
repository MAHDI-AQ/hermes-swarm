"""SQLite scope/roster/step queries, boot reconciliation, browser cleanup, and shutdown."""

from __future__ import annotations

import inspect
import json
import os
import sqlite3
import time
import urllib.parse
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import db_conn as _db_conn
from .facade import import_plugin_module as _import_plugin_module
from .activity import _cancel_all_settle_timers, _session_coords_get, _session_coords_set
from .config import _get_activation_mode
from .session_maps import (
    _has_recent_swarm_session, _is_in_ram_swarm_maps, _is_known_cold_session, _is_opted_in_ram,
    _is_opted_out_ram, _is_slash_or_skill_opted_in, _is_turn_status_only, _turn_epoch_pinned,
    is_scope_suspended,
)
from .state import (
    _BOOT_LOCK, _BOOT_RECONCILED_DBS, _BROWSER_URLS_LOCK, _COLD_FAST_LOCK, _FILE_URL_RE,
    _KNOWN_COLD_SESSIONS, _LAST_TOUCH_TS, _LOOPBACK_URL_RE, _NON_SWARM_LOCK, _NON_SWARM_SEEN,
    _RECENT_SWARM_TTL_SECONDS, _SCOPE_BROWSER_CAP, _SCOPE_BROWSER_URLS, _TELEMETRY_CAP,
    _BUDGET_FROZEN_SCOPES, _DYN_REMINDER_SENT, _LIVE_LLM_SESSIONS, _NON_SWARM_TTL_SECONDS,
    _OPT_IN_BLOCK_MSG, _OPT_IN_LOCK, _OPT_OUT_BLOCK_MSG, _OPT_OUT_SESSIONS, _ROLE_HINT_LOCK,
    _ROLE_HINT_QUEUE, _SESSION_COORDS_LOCK, _SESSION_ROLE_PROFILES, _SLASH_OPT_IN_SESSIONS,
    _STICKY_PROMPT_MODE, _SUSPENDED_SCOPES, _SWARM_DISCOVERY_SESSIONS, _SWARM_OPT_IN_SESSIONS,
    _TURN_STATUS_ONLY_SESSIONS, _args_dict, _TOUCH_DEBOUNCE_SECONDS, _TOUCH_LOCK, _bus_mod,
    _hermes_home_dir, _loop_driver, _path_utils, _remove_relay_noise_filter, _rt, _tip_alias_get,
    _tip_alias_set, _watchdog, get_plugin_ctx, logger,
)

def _mark_non_swarm_seen(db_key: str, sid: str, now: float, db_sig: tuple[int, int]) -> None:
    with _NON_SWARM_LOCK:
        _NON_SWARM_SEEN[(db_key, sid)] = (now, db_sig)
        _NON_SWARM_SEEN.move_to_end((db_key, sid))
        while len(_NON_SWARM_SEEN) > _TELEMETRY_CAP:
            _NON_SWARM_SEEN.popitem(last=False)


def _is_explicit_swarm_scope(conn: Any, scope: Mapping[str, Any] | None) -> bool:
    if not scope:
        return False
    sc_id = str(scope.get("scope_id") or "").strip().lower()
    root_id = str(scope.get("root_swarm_id") or "").strip().lower()
    if sc_id.startswith(("sw-", "sw_")) or root_id.startswith(("sw-", "sw_")):
        return True
    raw_spec = scope.get("loop_spec_json")
    try:
        spec = json.loads(raw_spec) if isinstance(raw_spec, str) and raw_spec.strip() else (raw_spec if isinstance(raw_spec, Mapping) else {})
    except Exception:
        spec = {}
    if isinstance(spec, Mapping) and spec.get("opt_in"):
        return True
    return False


def _conn_db_file(conn: Any) -> str:
    """Best-effort path of the SQLite file backing *conn* ('' for in-memory connections)."""
    try:
        for row in conn.execute("PRAGMA database_list").fetchall():
            try:
                path = str(row[2] or "").strip()
            except (IndexError, KeyError):
                continue
            if path and path != ":memory:":
                return path
    except Exception:
        pass
    return ""


def _lineage_route_for_session(conn: Any, session_id: str) -> dict[str, Any]:
    """Read-only lineage route (session -> scope/root/owner) used for rotated-compaction aliasing."""
    sid = str(session_id or "").strip()
    if not sid:
        return {}
    fn = getattr(_bus_mod(), "lineage_resolve", None)
    if not callable(fn):
        return {}
    try:
        route = fn(sid, base_db_path=_conn_db_file(conn) or None)
    except TypeError:
        try:
            route = fn(sid)
        except Exception:
            return {}
    except Exception:
        return {}
    return dict(route) if isinstance(route, Mapping) else {}


def _open_scope_binding(conn: Any, scope_id: str) -> str | None:
    """Return scope_id iff it is bound in *conn* and still open and not closed."""
    cand = str(scope_id or "").strip()
    if not cand:
        return None
    sc = _scope_get(conn, cand)
    if not sc:
        return None
    if str(sc.get("state") or "") != "open" or sc.get("closed_ts"):
        return None
    return str(sc.get("scope_id") or cand)


def _scope_id_direct(
    conn: Any,
    session_id: str,
    *,
    prefer_owned: bool = False,
    open_only: bool = True,
) -> str | None:
    """Exact-match scope lookup (owner row, bus scope_of_session, roster child/tip) for one session id."""
    if not session_id:
        return None
    own_filter = "AND state='open' AND closed_ts IS NULL" if open_only else ""
    scope_filter = "AND s.state='open' AND s.closed_ts IS NULL" if open_only else ""
    if prefer_owned:
        try:
            row = conn.execute(
                f"SELECT scope_id FROM scopes WHERE owner_session=? {own_filter} "
                "ORDER BY depth DESC, created_ts DESC LIMIT 1",
                (session_id,),
            ).fetchone()
            if row:
                return str(row["scope_id"] if isinstance(row, Mapping) or hasattr(row, "keys") else row[0])
        except Exception:
            pass
    if open_only:
        fn = getattr(_bus_mod(), "scope_of_session", None)
        if callable(fn):
            try:
                scope = fn(conn, session_id)
                if scope:
                    return str(scope)
            except Exception:
                pass
    try:
        try:
            row = conn.execute(
                "SELECT r.scope_id FROM roster r JOIN scopes s ON r.scope_id=s.scope_id "
                "WHERE (r.child_session=? OR (r.tip_session_id!='' AND r.tip_session_id=?)) "
                f"{scope_filter} "
                "ORDER BY (r.state!='retired') DESC, r.started_ts DESC LIMIT 1",
                (session_id, session_id),
            ).fetchone()
        except Exception:
            row = conn.execute(
                "SELECT r.scope_id FROM roster r JOIN scopes s ON r.scope_id=s.scope_id "
                f"WHERE r.child_session=? {scope_filter} ORDER BY r.started_ts DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        if row:
            return str(row[0])
        row = conn.execute(
            f"SELECT scope_id FROM scopes WHERE owner_session=? {own_filter} "
            "ORDER BY depth DESC, created_ts DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        if row:
            return str(row[0])
    except Exception:
        pass
    return None


def _scope_id_via_route(
    conn: Any,
    session_id: str,
    *,
    prefer_owned: bool = False,
    open_only: bool = True,
) -> str | None:
    """Follow the compaction alias route: in-RAM tip alias first, then durable session lineage.

    A rotated compaction commits a *new* session id while the scope row keeps the old owner
    (or roster child_session) id. Without this hop the new id resolves to no scope at all, which
    silently opened the Primary gates and made ``hive_*`` report ``no_scope`` after compaction.
    """
    sid = str(session_id or "").strip()
    if not sid:
        return None
    canon = str(_tip_alias_get(sid) or "").strip()
    if canon and canon != sid:
        found = _scope_id_direct(conn, canon, prefer_owned=prefer_owned, open_only=open_only)
        if found:
            return found
    route = _lineage_route_for_session(conn, sid)
    if not route:
        return None
    for key in ("scope_id", "root_swarm_id"):
        cand = str(route.get(key) or "").strip()
        if not cand or cand == sid or cand == canon:
            continue
        if open_only:
            live = _open_scope_binding(conn, cand)
            if live:
                return live
            continue
        if _scope_get(conn, cand):
            return cand
    return None


def _resolve_scope_for_session(conn: Any, session_id: str, *, prefer_owned: bool = False) -> str | None:
    """Resolve a session's open scope, following the rotated-compaction alias/lineage route."""
    sid = str(session_id or "").strip()
    if not sid or conn is None:
        return None
    try:
        found = _scope_id_direct(conn, sid, prefer_owned=prefer_owned)
        if found:
            return found
        return _scope_id_via_route(conn, sid, prefer_owned=prefer_owned, open_only=True)
    except Exception:
        return None


def _resolve_scope_for_session_any_state(conn: Any, session_id: str) -> str | None:
    """Resolve the last scope bound to a session in ANY state (post-close/unbound disambiguation)."""
    sid = str(session_id or "").strip()
    if not sid or conn is None:
        return None
    try:
        found = _scope_id_direct(conn, sid, open_only=False)
        if found:
            return found
        return _scope_id_via_route(conn, sid, open_only=False)
    except Exception:
        return None


def _scope_get(conn: Any, scope_id: str) -> dict[str, Any] | None:
    if not scope_id:
        return None
    fn = getattr(_bus_mod(), "scope_get", None)
    if callable(fn):
        try:
            res = fn(conn, scope_id)
            if isinstance(res, dict):
                return res
        except Exception:
            pass
    try:
        row = conn.execute("SELECT * FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
        return dict(row) if row is not None else None
    except Exception:
        return None


def _roster_row(conn: Any, scope_id: str, session_id: str) -> dict[str, Any] | None:
    if not scope_id or not session_id:
        return None
    bus_m = _bus_mod()
    for fn_name in ("roster_find_by_session", "member_row"):
        fn = getattr(bus_m, fn_name, None)
        if callable(fn):
            try:
                res = fn(conn, scope_id, session_id)
                if isinstance(res, dict):
                    canon = str(res.get("child_session") or "")
                    if canon and canon != session_id:
                        _tip_alias_set(session_id, canon)
                    return res
            except Exception:
                pass
    try:
        try:
            row = conn.execute(
                "SELECT * FROM roster WHERE scope_id=? AND (child_session=? OR (tip_session_id!='' AND tip_session_id=?)) LIMIT 1",
                (scope_id, session_id, session_id),
            ).fetchone()
        except Exception:
            row = conn.execute(
                "SELECT * FROM roster WHERE scope_id=? AND child_session=?",
                (scope_id, session_id),
            ).fetchone()
        if row is not None:
            out = dict(row)
            canon = str(out.get("child_session") or "")
            if canon and canon != session_id:
                _tip_alias_set(session_id, canon)
            return out
        return None
    except Exception:
        return None


def _step_for_session(conn: Any, scope_id: str, session_id: str) -> dict[str, Any] | None:
    if not scope_id or not session_id:
        return None
    try:
        row = conn.execute(
            "SELECT * FROM steps WHERE scope_id=? AND child_session=? "
            "ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'waiting' THEN 1 WHEN 'pending' THEN 2 ELSE 3 END, "
            "step_id DESC LIMIT 1",
            (scope_id, session_id),
        ).fetchone()
        if row is not None:
            return dict(row)
        canon = _tip_alias_get(session_id)
        if canon and canon != session_id:
            row = conn.execute(
                "SELECT * FROM steps WHERE scope_id=? AND child_session=? "
                "ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'waiting' THEN 1 WHEN 'pending' THEN 2 ELSE 3 END, "
                "step_id DESC LIMIT 1",
                (scope_id, canon),
            ).fetchone()
            if row is not None:
                return dict(row)
    except Exception:
        return None
    return None


def _roster_allowed_paths(member: Mapping[str, Any] | None) -> list[str]:
    if not member:
        return []
    raw = member.get("allowed_paths_json")
    try:
        val = json.loads(raw) if isinstance(raw, str) and raw.strip() else raw
    except Exception:
        val = None
    if isinstance(val, (list, tuple)):
        return [str(x).strip() for x in val if str(x).strip()]
    return []


def _effective_turn_epoch(member: Mapping[str, Any] | None, step: Mapping[str, Any] | None) -> int:
    if step is not None:
        return max(1, int(step.get("attempt") or 1))
    canon = str((member or {}).get("child_session") or "")
    pinned_ep, _ = _turn_epoch_pinned(canon)
    if pinned_ep is not None:
        return pinned_ep
    wake_n = int((member or {}).get("wake_count") or 0)
    return max(1, wake_n + 1)


def _step_work_packet(step: Mapping[str, Any] | None) -> dict[str, Any]:
    if not step:
        return {}
    raw = step.get("work_packet_json")
    try:
        val = json.loads(raw) if isinstance(raw, str) and raw.strip() else raw
    except Exception:
        val = {}
    return dict(val) if isinstance(val, Mapping) else {}


def _step_allowed_paths(step: Mapping[str, Any] | None) -> list[str]:
    pkt = _step_work_packet(step)
    paths = pkt.get("allowed_paths")
    if isinstance(paths, (list, tuple)):
        return [str(x).strip() for x in paths if str(x).strip()]
    return []


def _step_or_roster_read_only(step: Mapping[str, Any] | None, member: Mapping[str, Any] | None) -> bool | None:
    pkt = _step_work_packet(step)
    if "read_only" in pkt and pkt.get("read_only") is not None:
        return bool(pkt.get("read_only"))
    if member and member.get("read_only") is not None:
        return bool(member.get("read_only"))
    return None


def _step_acceptance_cmd(step: Mapping[str, Any] | None) -> str:
    pkt = _step_work_packet(step)
    raw = pkt.get("acceptance")
    if isinstance(raw, Mapping):
        return str(raw.get("cmd") or raw.get("command") or "").strip()
    if isinstance(raw, str):
        return raw.strip()
    return ""


def _step_scratch_dir(step: Mapping[str, Any] | None, write_paths: tuple[str, ...] | list[str] = ()) -> str:
    """Resolve the active step's assigned scratch directory from work_packet or allowed write_paths."""
    if step:
        pkt = _step_work_packet(step)
        sc = _path_utils.from_msys_drive_path(str(pkt.get("scratch_dir") or "").strip())
        if sc:
            return sc
    for pat in write_paths or ():
        norm = _path_utils.from_msys_drive_path(str(pat or "").strip()).replace("\\", "/").rstrip("/")
        low = norm.lower()
        if "/scratch/" in low or low.endswith("/scratch"):
            return norm
    return ""


def _is_session_authorized_for_scope(conn: Any, target_scope_id: str, session_id: str) -> bool:
    """Return True iff session_id is an owner, member, or ancestor supervisor/owner of target_scope_id."""
    sess = str(session_id or "").strip()
    sc_id = str(target_scope_id or "").strip()
    if not sess or not sc_id or conn is None:
        return False
    canon = _tip_alias_get(sess) or sess
    bus_auth = getattr(_bus_mod(), "is_session_authorized_for_scope", None)
    if callable(bus_auth):
        try:
            if bus_auth(conn, sc_id, sess):
                return True
            if canon != sess and bus_auth(conn, sc_id, canon):
                return True
            return False
        except Exception:
            pass
    aliases = {sess, canon}
    seen: set[str] = set()
    cur_id = sc_id
    for _ in range(16):
        if not cur_id or cur_id in seen:
            break
        seen.add(cur_id)
        sc = _scope_get(conn, cur_id)
        if not sc:
            break
        own = str(sc.get("owner_session") or "").strip()
        if own in aliases:
            return True
        raw_spec = sc.get("loop_spec_json")
        try:
            spec = json.loads(raw_spec) if isinstance(raw_spec, str) and raw_spec.strip() else (raw_spec if isinstance(raw_spec, Mapping) else {})
        except Exception:
            spec = {}
        if isinstance(spec, Mapping):
            for spec_k in ("parent_session", "root_parent_session_id"):
                if str(spec.get(spec_k) or "").strip() in aliases:
                    return True
        for al in aliases:
            if _roster_row(conn, cur_id, al) is not None:
                return True
        cur_id = str(sc.get("parent_scope_id") or "").strip()
    return False


def _session_has_open_explicit_scope(conn: Any, sid: str) -> bool:
    if conn is None or not sid:
        return False
    sc_id = _resolve_scope_for_session(conn, sid, prefer_owned=True)
    if not sc_id:
        return False
    sc = _scope_get(conn, sc_id)
    return bool(
        sc is not None
        and str(sc.get("state") or "") == "open"
        and not sc.get("closed_ts")
        and not is_scope_suspended(sc)
        and _is_explicit_swarm_scope(conn, sc)
    )


def _launch_spend_gate(session_id: str, payload: Mapping[str, Any]) -> tuple[bool, str]:
    """Wave 29.5: live pre-flight spend shield + proportional envelopes for ``launch``.

    Runs at the same opt-in gate ``hive_scope(action='launch')`` already passes through, so a
    refusal (cancel/pending confirmation above ``confirm_above_usd``) blocks the real launch.
    """
    if str(payload.get("action") or "").strip().lower() != "launch":
        return True, ""
    try:
        from . import live_wiring as _live_wiring
    except Exception:
        return True, ""
    try:
        res = _live_wiring.launch_spend_shield(session_id, payload)
    except Exception:
        return True, ""
    if isinstance(res, Mapping) and res.get("allowed") is False:
        return False, str(res.get("message") or "Launch paused by the pre-flight spend shield.")
    return True, ""


def _gate_allow(session_id: str, payload: Mapping[str, Any]) -> tuple[bool, str]:
    return _launch_spend_gate(session_id, payload)


def is_swarm_opt_in_allowed(
    session_id: str,
    args: Mapping[str, Any] | None = None,
) -> tuple[bool, str]:
    """Enforce activation policy, inverted opt-out guard, and fail-closed parent_scope_id checks."""
    sid = str(session_id or "").strip()
    if not sid:
        return False, _OPT_IN_BLOCK_MSG
    if _is_opted_out_ram(sid):
        return False, _OPT_OUT_BLOCK_MSG
    if _is_turn_status_only(sid):
        return False, _OPT_IN_BLOCK_MSG

    payload = _args_dict(args)
    parent_sc = str(payload.get("parent_scope_id") or "").strip()
    if parent_sc:
        conn, must_close = _db_conn._open_hook_conn(sid, scope_id=parent_sc)
        if conn is not None:
            try:
                if _is_session_authorized_for_scope(conn, parent_sc, sid):
                    return _gate_allow(sid, payload)
            finally:
                _db_conn._close_conn(conn, force_close=must_close)
        return False, "Not authorized to access the requested scope."

    mode = _get_activation_mode()
    if mode == "off":
        return False, _OPT_IN_BLOCK_MSG
    if mode == "dynamic":
        return _gate_allow(sid, payload)
    if mode == "slash_only" and _is_slash_or_skill_opted_in(sid):
        return _gate_allow(sid, payload)
    if mode == "explicit" and _is_opted_in_ram(sid):
        return _gate_allow(sid, payload)

    conn, must_close = _db_conn._open_hook_conn(sid)
    if conn is not None:
        try:
            if _session_has_open_explicit_scope(conn, sid):
                return _gate_allow(sid, payload)
        finally:
            _db_conn._close_conn(conn, force_close=must_close)
    return False, _OPT_IN_BLOCK_MSG


def _resolve_swarm_coords(session_id: str) -> tuple[str, str] | None:
    """Resolve (root_swarm_id, scope_id) for active swarm sessions; fast RAM cache + mtime-validated negative cache."""
    sid = str(session_id or "").strip()
    if not sid:
        return None
    cached = _session_coords_get(sid)
    if cached is not None:
        return cached
    if not _is_in_ram_swarm_maps(sid) and _is_known_cold_session(sid):
        return None
    db_key = _db_conn._resolve_hook_db_path(sid) or ""
    if not db_key or _db_conn._db_missing_for_default_open(db_key):
        return None
    db_sig = _db_conn._db_file_sig(db_key)
    now = time.monotonic()
    with _NON_SWARM_LOCK:
        item = _NON_SWARM_SEEN.get((db_key, sid))
        if item is not None:
            neg_ts, neg_sig = item
            if (now - neg_ts) < _NON_SWARM_TTL_SECONDS and neg_sig == db_sig:
                return None
    # Read-only: coordinate resolution is a pure read and runs on the pre-LLM hot
    # path, where a write-mode open would run schema DDL and bump data_version.
    conn, must_close = _db_conn._open_hook_conn(sid, read_only=True)
    if conn is None:
        return None
    try:
        scope_id = _resolve_scope_for_session(conn, sid) or ""
        if not scope_id:
            _mark_non_swarm_seen(db_key, sid, now, db_sig)
            return None
        sc = _scope_get(conn, scope_id)
        if sc is not None and not _is_explicit_swarm_scope(conn, sc):
            member = _roster_row(conn, scope_id, sid)
            if member is None:
                _mark_non_swarm_seen(db_key, sid, now, db_sig)
                return None
        root_id = str((sc or {}).get("root_swarm_id") or scope_id)
        _session_coords_set(sid, root_id, scope_id)
        return root_id, scope_id
    except Exception:
        return None
    finally:
        _db_conn._close_conn(conn, force_close=must_close)


def _has_open_or_recent_swarm_ro(session_id: str = "") -> bool:
    """True if THIS session owns/joined an open or recently closed explicit swarm scope (strictly session-bound)."""
    sid = str(session_id or "").strip()
    if not sid:
        return False
    if _resolve_swarm_coords(sid) is not None or _is_opted_in_ram(sid) or _has_recent_swarm_session(sid):
        return True
    db_file = _db_conn._resolve_hook_db_path(sid)
    if not db_file or (_db_conn._is_default_open() and _db_conn._db_missing_for_default_open(db_file)):
        return False
    canon = _tip_alias_get(sid) or sid
    aliases = (sid, canon)
    cutoff = time.time() - _RECENT_SWARM_TTL_SECONDS

    def _rows_for_session(c: Any) -> bool:
        rows = c.execute(
            "SELECT DISTINCT s.scope_id, s.loop_spec_json FROM scopes s "
            "LEFT JOIN roster r ON r.scope_id = s.scope_id "
            "WHERE (s.state='open' OR s.closed_ts IS NULL OR s.closed_ts >= ?) "
            "AND (s.owner_session IN (?, ?) OR r.child_session IN (?, ?) "
            "OR (r.tip_session_id!='' AND r.tip_session_id IN (?, ?)))",
            (cutoff, aliases[0], aliases[1], aliases[0], aliases[1], aliases[0], aliases[1]),
        ).fetchall()
        for row in rows:
            sc_id = str((row["scope_id"] if isinstance(row, Mapping) or hasattr(row, "keys") else row[0]) or "").lower()
            if sc_id.startswith(("sw-", "sw_")):
                return True
            raw_spec = row["loop_spec_json"] if isinstance(row, Mapping) or hasattr(row, "keys") else row[1]
            try:
                spec = json.loads(raw_spec) if isinstance(raw_spec, str) and raw_spec.strip() else {}
                if isinstance(spec, Mapping) and bool(spec.get("opt_in")):
                    return True
            except Exception:
                pass
        return False

    if _db_conn._is_default_open():
        try:
            uri = f"{Path(db_file).resolve().as_uri()}?mode=ro"
            rconn = sqlite3.connect(uri, uri=True, timeout=0.5)
            try:
                return _rows_for_session(rconn)
            finally:
                rconn.close()
        except Exception:
            return False
    conn, must_close = _db_conn._open_unpooled(sid)
    if conn is None:
        return False
    try:
        return _rows_for_session(conn)
    except Exception:
        return False
    finally:
        _db_conn._close_conn(conn, force_close=must_close)


def _has_open_scopes_ro(db_file: str) -> bool:
    if not db_file or not os.path.exists(db_file):
        return False
    has_fn = getattr(_bus_mod(), "has_open_scopes", None)
    if callable(has_fn):
        try:
            return bool(has_fn(db_file))
        except Exception:
            return False
    try:
        uri = f"{Path(db_file).resolve().as_uri()}?mode=ro"
        rconn = sqlite3.connect(uri, uri=True, timeout=0.5)
        try:
            for row in rconn.execute(
                "SELECT scope_id, loop_spec_json FROM scopes WHERE state='open' AND closed_ts IS NULL"
            ).fetchall():
                sid = str(row[0] or "")
                if sid.startswith(("sw-", "sw_")):
                    return True
                try:
                    if isinstance(row[1], str) and row[1].strip():
                        spec = json.loads(row[1])
                        if isinstance(spec, Mapping) and bool(spec.get("opt_in")):
                            return True
                except Exception:
                    pass
            return False
        finally:
            rconn.close()
    except Exception:
        return False


def _collect_live_active_sessions() -> set[str]:
    active: set[str] = set()
    try:
        ld = _loop_driver()
        runners = getattr(ld, "_ACTIVE_RUNNERS", None) if ld is not None else None
        lock = getattr(ld, "_RUNNERS_LOCK", None) if ld is not None else None
        if isinstance(runners, Mapping):
            if lock is not None:
                with lock:
                    keys = list(runners.keys())
            else:
                keys = list(runners.keys())
            for item in keys:
                if isinstance(item, tuple) and len(item) >= 2 and item[1]:
                    active.add(str(item[1]))
    except Exception:
        pass
    try:
        ha_mod = _import_plugin_module(__package__, "_runner.host_adapter")
        cr = ha_mod.host_adapter().child_runner if ha_mod is not None else None
        reg_map = cr.active_subagents() if cr is not None else {}
        reg_lock = cr.active_subagents_lock() if cr is not None else None
        if isinstance(reg_map, Mapping):
            if reg_lock is not None:
                with reg_lock:
                    vals = list(reg_map.values())
            else:
                vals = list(reg_map.values())
            for entry in vals:
                ag = getattr(entry, "agent", None) if not isinstance(entry, Mapping) else entry.get("agent")
                sid = getattr(ag, "session_id", "") if ag is not None else ""
                if sid:
                    active.add(str(sid))
    except Exception:
        pass
    return active


def _touch_roster_debounced(conn: Any, scope_id: str, canon_sid: str) -> None:
    if conn is None or not scope_id or not canon_sid:
        return
    touch_fn = getattr(_bus_mod(), "roster_touch", None)
    if not callable(touch_fn):
        return
    now = time.monotonic()
    with _TOUCH_LOCK:
        last = _LAST_TOUCH_TS.get(canon_sid, 0.0)
        if last and (now - last) < _TOUCH_DEBOUNCE_SECONDS:
            return
        _LAST_TOUCH_TS[canon_sid] = now
        _LAST_TOUCH_TS.move_to_end(canon_sid)
        while len(_LAST_TOUCH_TS) > _TELEMETRY_CAP:
            _LAST_TOUCH_TS.popitem(last=False)
    try:
        touch_fn(conn, scope_id, canon_sid)
    except Exception as exc:
        logger.debug("roster_touch skipped: %s", exc)


def _reconcile_on_boot() -> int:
    bus_m = _bus_mod()
    reconcile_fn = getattr(bus_m, "reconcile_stale_active_on_boot", None)
    if not callable(reconcile_fn):
        return 0
    targets: list[str] = []
    if not _db_conn._is_default_open():
        targets.append("__custom_open__")
    else:
        override = _db_conn._explicit_db_override()
        if override:
            targets.append(override)
        else:
            active_fn = getattr(bus_m, "lineage_active_roots", None)
            if callable(active_fn):
                try:
                    base_db = str(_db_conn._db_path())
                    for item in active_fn(state="open", base_db_path=base_db) or ():
                        p = str(item.get("db_path") or "").strip()
                        if p and p not in targets:
                            targets.append(p)
                except Exception:
                    pass
    if not targets:
        return 0
    live_active = _collect_live_active_sessions()
    supports_active = False
    try:
        supports_active = "active_sessions" in inspect.signature(reconcile_fn).parameters
    except Exception:
        supports_active = False
    total = 0
    for db in targets:
        if db != "__custom_open__" and _db_conn._db_missing_for_default_open(db):
            continue
        with _BOOT_LOCK:
            if db in _BOOT_RECONCILED_DBS:
                continue
            _BOOT_RECONCILED_DBS.add(db)
        conn, must_close = _db_conn._open_unpooled() if db == "__custom_open__" else _db_conn._open_unpooled_path(db)
        if conn is None:
            continue
        try:
            res = (
                reconcile_fn(conn, _rt.boot_ts, active_sessions=live_active)
                if supports_active
                else reconcile_fn(conn, _rt.boot_ts)
            )
            if isinstance(res, Mapping):
                total += int(res.get("reconciled", res.get("count", 0)) or 0)
            else:
                total += int(res or 0)
        except Exception as exc:
            logger.warning("hermes-swarm boot reconciliation failed for %s: %s", db, exc)
        finally:
            _db_conn._close_conn(conn, force_close=must_close)
    return total


def _resolve_watchdog_module() -> Any:
    """Resolve the ``watchdog`` facade module even if ``_FacadeModule.__setattr__`` overwrote ``_watchdog``.

    Importing ``watchdog.py`` executes ``from ._watchdog import ...``, which causes Python to bind
    ``<pkg>._watchdog = <module '_watchdog'>``. ``_FacadeModule.__setattr__`` then propagates that
    module over ``_hooks.state._watchdog`` and ``_hooks.db_queries._watchdog``, turning ``_watchdog()``
    into ``TypeError: 'module' object is not callable``. Calling ``_watchdog`` only when callable
    preserves test monkeypatches while falling back cleanly to module import by name.
    """
    wd_ref = _watchdog
    if callable(wd_ref):
        return wd_ref()
    try:
        return _import_plugin_module(__package__, "watchdog")
    except Exception:
        return None


def _ensure_watchdog_started(ctx: Any) -> None:
    if ctx is None:
        return
    try:
        ld_rt = _loop_driver()
        if bool(getattr(ld_rt, "_SHUTTING_DOWN", False)):
            return
        wd = _resolve_watchdog_module()
        if wd is None:
            return
        set_ctx_fn = getattr(wd, "set_plugin_ctx", None)
        if callable(set_ctx_fn):
            set_ctx_fn(ctx)
        ensure_fn = getattr(wd, "ensure_started", None)
        if callable(ensure_fn):
            ensure_fn(ctx)
    except Exception as exc:
        logger.warning("hermes-swarm watchdog ensure_started failed: %s", exc)


# ── Browser Tab Cleanup & Runtime Shutdown ───────────────────────────────────


def _norm_file_url_path(raw_path: str) -> str:
    clean = urllib.parse.unquote(str(raw_path or "")).split("?", 1)[0].split("#", 1)[0]
    clean = clean.replace("\\", "/").lstrip("/")
    return clean.lower() if os.name == "nt" else clean


def _extract_local_browser_targets(blob: Any) -> set[str]:
    if blob is None:
        return set()
    if isinstance(blob, Mapping):
        text = "\n".join(str(v) for v in blob.values() if isinstance(v, str))
    elif isinstance(blob, (list, tuple)):
        text = "\n".join(str(v) for v in blob if isinstance(v, str))
    else:
        text = str(blob)
    if not text or ("://" not in text and "file:" not in text.lower()):
        return set()
    targets: set[str] = set()
    for m in _LOOPBACK_URL_RE.finditer(text):
        scheme = m.group(1).lower()
        try:
            port = int(m.group(2))
        except (TypeError, ValueError):
            continue
        if 1 <= port <= 65535:
            targets.add(f"loopback:{scheme}:{port}")
    for m in _FILE_URL_RE.finditer(text):
        norm_p = _norm_file_url_path(m.group(1))
        if not norm_p:
            continue
        targets.add(f"file:{norm_p}")
        parts = [p for p in norm_p.split("/") if p]
        if len(parts) >= 3 and "." in parts[-1]:
            parent_p = norm_p.rsplit("/", 1)[0].rstrip("/") + "/"
            targets.add(f"file:{parent_p}")
    return targets


def _record_scope_browser_urls(scope_id: str, *blobs: Any) -> None:
    sid = str(scope_id or "").strip()
    if not sid:
        return
    found: set[str] = set()
    for b in blobs:
        found |= _extract_local_browser_targets(b)
    if not found:
        return
    with _BROWSER_URLS_LOCK:
        bucket = _SCOPE_BROWSER_URLS.get(sid)
        if bucket is None:
            bucket = set()
            _SCOPE_BROWSER_URLS[sid] = bucket
        bucket |= found
        _SCOPE_BROWSER_URLS.move_to_end(sid)
        while len(_SCOPE_BROWSER_URLS) > _SCOPE_BROWSER_CAP:
            _SCOPE_BROWSER_URLS.popitem(last=False)


def _read_hermes_devtools_endpoint() -> tuple[int, str] | None:
    home = _hermes_home_dir()
    for cand in (
        home / "browser-profile" / "chrome" / "DevToolsActivePort",
        home / "browser-profile" / "DevToolsActivePort",
    ):
        try:
            if not cand.is_file():
                continue
            lines = cand.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        except OSError:
            continue
        if len(lines) < 2:
            continue
        port_s = lines[0].strip()
        ws_path = lines[1].strip()
        if not port_s.isdigit() or not ws_path.startswith("/devtools/browser/"):
            continue
        port = int(port_s)
        if 1 <= port <= 65535:
            return port, ws_path
    return None


def _cdp_loopback_get(url: str, timeout_s: float = 0.5) -> bytes:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout_s) as resp:
        return resp.read()


def _browser_target_matches(raw_url: str, tracked: set[str]) -> bool:
    url = str(raw_url or "").strip()
    if not url or url.startswith(("about:", "chrome:", "devtools:", "edge:", "data:")):
        return False
    parsed = urllib.parse.urlsplit(url)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if scheme in ("http", "https") and host in ("127.0.0.1", "localhost", "::1"):
        port = parsed.port or (443 if scheme == "https" else 80)
        return f"loopback:{scheme}:{port}" in tracked
    if scheme == "file":
        cand = _norm_file_url_path(parsed.path or "")
        if not cand:
            return False
        cand_key = f"file:{cand}"
        for pat in tracked:
            if not pat.startswith("file:"):
                continue
            if cand_key == pat or (pat.endswith("/") and cand_key.startswith(pat)):
                return True
    return False


def cleanup_scope_headless_tabs(scope_id: str) -> int:
    sid = str(scope_id or "").strip()
    if not sid:
        return 0
    with _BROWSER_URLS_LOCK:
        targets: set[str] = set()
        for k in [k for k in _SCOPE_BROWSER_URLS if k == sid or k.startswith(f"{sid}:")]:
            targets |= _SCOPE_BROWSER_URLS.pop(k, set())
    if not targets:
        return 0
    endpoint = _read_hermes_devtools_endpoint()
    if endpoint is None:
        return 0
    port, ws_path = endpoint
    base = f"http://127.0.0.1:{port}"
    try:
        ver_raw = _cdp_loopback_get(f"{base}/json/version", timeout_s=0.5)
        ver = json.loads(ver_raw.decode("utf-8", errors="replace"))
        ws_url = str((ver or {}).get("webSocketDebuggerUrl") or "")
        if not ws_url.endswith(ws_path):
            return 0
        tabs_raw = _cdp_loopback_get(f"{base}/json/list", timeout_s=0.5)
        tabs = json.loads(tabs_raw.decode("utf-8", errors="replace"))
    except Exception:
        return 0
    if not isinstance(tabs, list):
        return 0
    closed = 0
    for tab in tabs:
        if not isinstance(tab, Mapping):
            continue
        if str(tab.get("type") or "").lower() != "page":
            continue
        if not _browser_target_matches(str(tab.get("url") or ""), targets):
            continue
        tid = str(tab.get("id") or "").strip()
        if not tid:
            continue
        try:
            _cdp_loopback_get(f"{base}/json/close/{urllib.parse.quote(tid, safe='')}", timeout_s=0.5)
            closed += 1
        except Exception:
            pass
    return closed


def _shutdown_runtime() -> None:
    _cancel_all_settle_timers()
    _remove_relay_noise_filter()
    try:
        with _BROWSER_URLS_LOCK:
            pending_sids = list(_SCOPE_BROWSER_URLS.keys())
        for sid in pending_sids:
            cleanup_scope_headless_tabs(sid)
    except Exception as exc:
        logger.debug("hermes-swarm browser tab cleanup on shutdown skipped: %s", exc)
    try:
        wd = _resolve_watchdog_module()
        stop_fn = getattr(wd, "stop", None) if wd is not None else None
        if callable(stop_fn):
            stop_fn(timeout_s=2.0)
    except Exception as exc:
        logger.debug("hermes-swarm watchdog stop skipped: %s", exc)
    try:
        ld = _loop_driver()
        fn = getattr(ld, "shutdown_runtime", None) if ld is not None else None
        if callable(fn):
            fn()
    except Exception as exc:
        logger.debug("hermes-swarm shutdown_runtime skipped: %s", exc)
    try:
        _db_conn._SCOPE_USAGE_BUFFER.flush_all(force=True)
    except Exception as exc:
        logger.debug("hermes-swarm usage buffer flush on shutdown failed: %s", exc)
    try:
        close_fn = getattr(_bus_mod(), "close_pooled", None)
        if callable(close_fn):
            close_fn()
    except Exception as exc:
        logger.debug("hermes-swarm close_pooled on shutdown failed: %s", exc)
    _db_conn._SCOPE_USAGE_BUFFER.clear()
    with _OPT_IN_LOCK:
        _LIVE_LLM_SESSIONS.clear()
        _SWARM_OPT_IN_SESSIONS.clear()
        _SLASH_OPT_IN_SESSIONS.clear()
        _SWARM_DISCOVERY_SESSIONS.clear()
        _OPT_OUT_SESSIONS.clear()
        _TURN_STATUS_ONLY_SESSIONS.clear()
        _STICKY_PROMPT_MODE.clear()
        _DYN_REMINDER_SENT.clear()
        _SUSPENDED_SCOPES.clear()
        _BUDGET_FROZEN_SCOPES.clear()
    with _ROLE_HINT_LOCK:
        _ROLE_HINT_QUEUE.clear()
    with _SESSION_COORDS_LOCK:
        _SESSION_ROLE_PROFILES.clear()
    with _COLD_FAST_LOCK:
        _KNOWN_COLD_SESSIONS.clear()
