"""Durable runtime_kv store, AIMD backoff hydration/persistence & pending wake payloads."""

from __future__ import annotations

import contextlib
import json
import os
import time
from typing import Any

from .state import (
    _AIMD_HYDRATED_DBS,
    _AIMD_LOCK,
    _AIMD_STATE,
    _KV_DDL_DONE_DBS,
    _KV_DDL_LOCK,
    _SCOPE_DB_PATHS,
    _SCOPE_DB_PATHS_LOCK,
    _bus,
    _connect_for_scope,
    _db_write,
    _json_loads,
    _max_concurrent_children_cap,
    logger,
)


def _kv_conn_id(conn: Any) -> str:
    try:
        r = conn.execute("PRAGMA database_list").fetchone()
        if r is not None and len(r) >= 3 and str(r[2] or "").strip():
            return str(r[2]).strip()
    except Exception:
        pass
    return f"conn:{id(conn)}"


def _kv_ensure_fallback_table(conn: Any) -> None:
    cid = _kv_conn_id(conn)
    if cid in _KV_DDL_DONE_DBS:
        return
    with _KV_DDL_LOCK:
        if cid in _KV_DDL_DONE_DBS:
            return
        _db_write(
            conn,
            lambda: conn.execute(
                "CREATE TABLE IF NOT EXISTS runtime_kv ("
                "scope_id TEXT NOT NULL, "
                "key TEXT NOT NULL, "
                "value_json TEXT NOT NULL, "
                "updated_ts REAL NOT NULL, "
                "PRIMARY KEY(scope_id, key))"
            ),
        )
        if len(_KV_DDL_DONE_DBS) > 256:
            _KV_DDL_DONE_DBS.clear()
        _KV_DDL_DONE_DBS.add(cid)


def _kv_get(conn: Any, scope_id: str, key: str, default: Any = None) -> Any:
    """Safely read runtime_kv via bus.runtime_kv_get when available, else SQLite fallback."""
    if conn is None or not scope_id or not key:
        return default
    fn = getattr(_bus, "runtime_kv_get", None)
    if callable(fn):
        try:
            try:
                val = fn(conn, scope_id, key)
            except TypeError:
                val = fn(conn, f"{scope_id}:{key}")
            if val is None:
                return default
            if isinstance(val, str):
                parsed = _json_loads(val, None)
                return parsed if parsed is not None else val
            return val
        except Exception as exc:
            logger.debug("runtime_kv_get fallback (%s:%s): %s", scope_id, key, exc)
    try:
        row = conn.execute(
            "SELECT value_json FROM runtime_kv WHERE scope_id = ? AND key = ?",
            (str(scope_id), str(key)),
        ).fetchone()
        if row is None:
            return default
        raw = row["value_json"] if hasattr(row, "keys") else row[0]
        parsed = _json_loads(raw, None)
        return parsed if parsed is not None else default
    except Exception:
        return default


def _kv_set(conn: Any, scope_id: str, key: str, value: Any) -> bool:
    """Safely persist runtime_kv via bus.runtime_kv_set when available, else SQLite fallback."""
    if conn is None or not scope_id or not key:
        return False
    fn = getattr(_bus, "runtime_kv_set", None)
    if callable(fn):
        try:
            try:
                fn(conn, scope_id, key, value)
            except TypeError:
                fn(conn, f"{scope_id}:{key}", value)
            return True
        except Exception as exc:
            logger.debug("runtime_kv_set fallback (%s:%s): %s", scope_id, key, exc)
    try:
        _kv_ensure_fallback_table(conn)
        payload = json.dumps(value, ensure_ascii=False)
        now_ts = time.time()
        _db_write(
            conn,
            lambda: conn.execute(
                "INSERT INTO runtime_kv(scope_id, key, value_json, updated_ts) VALUES(?, ?, ?, ?) "
                "ON CONFLICT(scope_id, key) DO UPDATE SET value_json = excluded.value_json, updated_ts = excluded.updated_ts",
                (str(scope_id), str(key), payload, now_ts),
            ),
        )
        return True
    except Exception as exc:
        logger.debug("runtime_kv fallback write failed (%s:%s): %s", scope_id, key, exc)
        return False


def _kv_delete(conn: Any, scope_id: str, key: str) -> bool:
    """Safely delete runtime_kv via bus.runtime_kv_delete when available, else SQLite fallback."""
    if conn is None or not scope_id or not key:
        return False
    fn = getattr(_bus, "runtime_kv_delete", None)
    if callable(fn):
        try:
            try:
                fn(conn, scope_id, key)
            except TypeError:
                fn(conn, f"{scope_id}:{key}")
            return True
        except Exception as exc:
            logger.debug("runtime_kv_delete fallback (%s:%s): %s", scope_id, key, exc)
    try:
        _db_write(
            conn,
            lambda: conn.execute(
                "DELETE FROM runtime_kv WHERE scope_id = ? AND key = ?",
                (str(scope_id), str(key)),
            ),
        )
        return True
    except Exception:
        return False


def _resolve_aimd_db_path() -> str:
    with _SCOPE_DB_PATHS_LOCK:
        for p in _SCOPE_DB_PATHS.values():
            if p and os.path.exists(p):
                return p
    try:
        base = str(_bus.db_path())
        if base and os.path.exists(base):
            return base
    except Exception:
        pass
    return ""


def reset_aimd_state() -> dict[str, Any]:
    """Clear in-RAM AIMD rate-limit backoff immediately."""
    with _AIMD_LOCK:
        _AIMD_STATE["limit"] = 0
        _AIMD_STATE["consecutive_429"] = 0
        _AIMD_STATE["consecutive_ok"] = 0
        _AIMD_STATE["cooldown_until"] = 0.0
        return dict(_AIMD_STATE)


def _persist_aimd_state(snapshot: dict[str, Any], *, conn: Any = None) -> None:
    """No-op: AIMD backoff is strictly ephemeral in-RAM per process (never cripples future runs)."""
    return None


def hydrate_aimd_state(conn: Any = None, *, force: bool = False) -> dict[str, Any]:
    """Return current in-RAM AIMD state (never reloads stale cross-run global:aimd throttles)."""
    with _AIMD_LOCK:
        return dict(_AIMD_STATE)


def note_rate_limit_backoff(ctx: Any = None, *, retry_after_s: float = 0.0, conn: Any = None) -> dict[str, Any]:
    """Apply short in-RAM AIMD backoff on 429/quota rate-limit errors with fast recovery."""
    base_cap = _max_concurrent_children_cap(ctx)
    with _AIMD_LOCK:
        cur_lim = int(_AIMD_STATE["limit"] or 0)
        if cur_lim <= 0:
            seed = base_cap if base_cap > 0 else 16
            new_lim = max(1, seed // 2)
        else:
            new_lim = max(1, cur_lim // 2)
        c429 = int(_AIMD_STATE["consecutive_429"] or 0) + 1
        delay = float(retry_after_s or 0.0)
        if delay <= 0.0:
            delay = min(15.0, 1.0 * (2 ** min(3, c429 - 1)))
        _AIMD_STATE["limit"] = new_lim
        _AIMD_STATE["consecutive_429"] = c429
        _AIMD_STATE["consecutive_ok"] = 0
        _AIMD_STATE["cooldown_until"] = max(
            float(_AIMD_STATE["cooldown_until"] or 0.0),
            time.monotonic() + max(0.25, delay),
        )
        return dict(_AIMD_STATE)


def note_request_success(ctx: Any = None, *, conn: Any = None) -> dict[str, Any]:
    """Apply fast AIMD recovery after clean worker completions (clears throttle after 2 clean wins)."""
    with _AIMD_LOCK:
        _AIMD_STATE["consecutive_429"] = 0
        cur_lim = int(_AIMD_STATE["limit"] or 0)
        if cur_lim <= 0:
            return dict(_AIMD_STATE)
        ok_n = int(_AIMD_STATE["consecutive_ok"] or 0) + 1
        if ok_n >= 2:
            _AIMD_STATE["limit"] = 0
            _AIMD_STATE["consecutive_ok"] = 0
            _AIMD_STATE["cooldown_until"] = 0.0
        else:
            _AIMD_STATE["consecutive_ok"] = ok_n
        return dict(_AIMD_STATE)


def _effective_leaf_concurrency_cap(ctx: Any = None) -> int:
    base_cap = _max_concurrent_children_cap(ctx)
    with _AIMD_LOCK:
        aimd_lim = int(_AIMD_STATE["limit"] or 0)
    if aimd_lim > 0:
        return min(base_cap, aimd_lim) if base_cap > 0 else aimd_lim
    return base_cap


def _aimd_cooldown_remaining_s() -> float:
    with _AIMD_LOCK:
        until = float(_AIMD_STATE["cooldown_until"] or 0.0)
    rem = until - time.monotonic()
    return rem if rem > 0.0 else 0.0


def _persist_pending_wake_payload(
    conn: Any,
    scope_id: str,
    child_session: str,
    *,
    wakeup_text: str,
    kind: str,
    step_id: int = 0,
    ticket: int = 0,
    by_session: str = "",
    reason: str = "",
) -> bool:
    """Persist actual wakeup_text to runtime_kv alongside pending_wake=1 so restarts replay the real prompt."""
    sc = str(scope_id or "").strip()
    cs = str(child_session or "").strip()
    txt = str(wakeup_text or "").strip()
    if conn is None or not sc or not cs or not txt:
        return False
    return _kv_set(
        conn,
        sc,
        f"pending_wake:{cs}",
        {
            "wakeup_text": txt,
            "kind": str(kind or "pending_wake"),
            "ts": time.time(),
            "step_id": int(step_id or 0),
            "ticket": int(ticket or 0),
            "by_session": str(by_session or ""),
            "reason": str(reason or ""),
        },
    )


def _clear_pending_wake_payload(conn: Any, scope_id: str, child_session: str) -> None:
    sc = str(scope_id or "").strip()
    cs = str(child_session or "").strip()
    if conn is None or not sc or not cs:
        return
    _kv_delete(conn, sc, f"pending_wake:{cs}")
