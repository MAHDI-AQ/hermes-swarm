"""SQLite hook connection pool helpers and coalesced 1.0s budget/span batch buffer."""

from __future__ import annotations

import contextlib
import inspect
import json
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .state import _bus, _bus_mod, _get_scope_budget_frozen, _set_scope_budget_frozen, _tools_mod, logger

def _db_path() -> str:
    bus_m = _bus_mod()
    fn = getattr(bus_m, "db_path", None)
    if callable(fn):
        return str(fn())
    tm = _tools_mod()
    return str(tm._db_path()) if tm is not None else ""


_DEFAULT_DB_PATH = _db_path
_DEFAULT_BUS_DB_PATH = getattr(_bus, "db_path", None)
_DEFAULT_TOOLS_DB_PATH = getattr(_tools_mod(), "_db_path", None) if _tools_mod() is not None else None


def _explicit_db_override() -> str | None:
    """Return explicit single-DB override path when tests monkeypatch _db_path or HERMES_SWARM_DB_PATH is set."""
    env_p = str(os.environ.get("HERMES_SWARM_DB_PATH") or "").strip()
    if env_p:
        return env_p
    cur_init = _db_path
    tools_m = _tools_mod()
    bus_m = _bus_mod()
    cur_tools = getattr(tools_m, "_db_path", None)
    cur_bus = getattr(bus_m, "db_path", None)
    def_init = _DEFAULT_DB_PATH
    def_tools = _DEFAULT_TOOLS_DB_PATH
    def_bus = _DEFAULT_BUS_DB_PATH
    tools_patched = cur_tools is not None and def_tools is not None and cur_tools is not def_tools
    patched = (
        cur_init is not def_init
        or tools_patched
        or (cur_bus is not None and def_bus is not None and cur_bus is not def_bus)
    )
    if tools_patched and callable(cur_tools):
        try:
            t_res = str(cur_tools())
            if t_res:
                return t_res
        except Exception:
            pass
    try:
        resolved_cur = str(cur_init())
    except Exception:
        resolved_cur = ""
    if patched:
        if resolved_cur:
            return resolved_cur
        if callable(cur_tools):
            try:
                return str(cur_tools())
            except Exception:
                pass
    try:
        bus_def = str(bus_m.db_path()) if callable(getattr(bus_m, "db_path", None)) else ""
        if resolved_cur and bus_def and Path(resolved_cur).resolve(strict=False) != Path(bus_def).resolve(strict=False):
            return resolved_cur
    except Exception:
        pass
    return None


def _resolve_hook_db_path(session_id: str = "", *, scope_id: str = "", create_for_owner: bool = False) -> str | None:
    """Resolve session-partitioned DB path (or single-DB override when tests patch _db_path)."""
    if _open is not _DEFAULT_OPEN:
        try:
            return str(_db_path())
        except Exception:
            return None
    override = _explicit_db_override()
    sid = str(session_id or "").strip()
    sc_id = str(scope_id or "").strip()
    if override:
        return override
    try:
        base_db: str | None = str(_db_path())
    except Exception:
        base_db = None
    bus_m = _bus_mod()
    db_for_sess = getattr(bus_m, "db_path_for_session", None)
    if sid and callable(db_for_sess):
        try:
            p = db_for_sess(sid, create_for_owner=create_for_owner, base_db_path=base_db, explicit_override=None)
            if p is not None:
                return str(p)
        except Exception:
            pass
    lin_res = getattr(bus_m, "lineage_resolve", None)
    if sc_id and callable(lin_res):
        try:
            route = lin_res(sid, scope_id=sc_id, base_db_path=base_db)
            if route and route.get("db_path"):
                return str(route["db_path"])
        except Exception:
            pass
    return None


def _open():
    try:
        target = _resolve_hook_db_path()
        if not target:
            return None
        return _bus_mod().connect(target)
    except Exception as exc:
        logger.warning("hermes-swarm store unavailable: %s", exc)
        return None


_DEFAULT_OPEN = _open


def _is_default_open() -> bool:
    return _open is _DEFAULT_OPEN


def _db_missing_for_default_open(db_file: str) -> bool:
    return bool(
        _is_default_open()
        and db_file
        and not db_file.startswith("file:")
        and ":memory:" not in db_file
        and not os.path.exists(db_file)
    )


_CONNECT_POOLED_CACHE_LOCK = threading.Lock()
_CONNECT_POOLED_CACHE: dict[int, tuple[Any, bool]] = {}
_CONNECT_READONLY_CACHE: dict[int, tuple[Any, bool]] = {}


def _connect_accepts_keyword(connect_fn: Any, keyword: str, cache: dict[int, tuple[Any, bool]]) -> bool:
    fn_id = id(connect_fn)
    with _CONNECT_POOLED_CACHE_LOCK:
        cached = cache.get(fn_id)
        if cached is not None and cached[0] is connect_fn:
            return cached[1]
    try:
        accepts = keyword in inspect.signature(connect_fn).parameters
    except Exception:
        accepts = False
    with _CONNECT_POOLED_CACHE_LOCK:
        if len(cache) >= 16:
            cache.clear()
        cache[fn_id] = (connect_fn, accepts)
    return accepts


def _connect_accepts_pooled(connect_fn: Any) -> bool:
    return _connect_accepts_keyword(connect_fn, "pooled", _CONNECT_POOLED_CACHE)


def _connect_accepts_read_only(connect_fn: Any) -> bool:
    return _connect_accepts_keyword(connect_fn, "read_only", _CONNECT_READONLY_CACHE)


def _open_unpooled_path(db_target: str) -> tuple[Any, bool]:
    if not db_target or _db_missing_for_default_open(db_target):
        return None, False
    bus_m = _bus_mod()
    connect_fn = bus_m.connect
    if _connect_accepts_pooled(connect_fn):
        try:
            return connect_fn(db_target, pooled=False), True
        except Exception:
            pass
    try:
        return connect_fn(db_target), False
    except Exception as exc:
        logger.warning("hermes-swarm store unavailable: %s", exc)
        return None, False


def _open_unpooled(
    session_id: str = "",
    *,
    scope_id: str = "",
    create_for_owner: bool = False,
) -> tuple[Any, bool]:
    """Open a non-pooled SQLite connection scoped to session_id; returns (conn, must_close)."""
    if not _is_default_open():
        conn = _open()
        return conn, False
    target = _resolve_hook_db_path(session_id, scope_id=scope_id, create_for_owner=create_for_owner)
    if not target:
        return None, False
    if not create_for_owner and _db_missing_for_default_open(target):
        return None, False
    return _open_unpooled_path(target)


_DEFAULT_OPEN_UNPOOLED = _open_unpooled


def _open_hook_conn_path(db_target: str, *, read_only: bool = False) -> tuple[Any, bool]:
    """Open a thread-local pooled SQLite connection for hook hot paths; returns (conn, must_close).

    ``read_only=True`` opens ``mode=ro`` and therefore never runs schema
    initialization/migrations: a read cannot bump any other connection's
    ``PRAGMA data_version`` (pre-LLM KV-cache safety). Read-only handles are never
    pooled, so they always report ``must_close=True``.
    """
    if not db_target or _db_missing_for_default_open(db_target):
        return None, False
    bus_m = _bus_mod()
    connect_fn = bus_m.connect
    if read_only:
        if _connect_accepts_read_only(connect_fn):
            try:
                return connect_fn(db_target, read_only=True), True
            except Exception as exc:
                logger.debug("hermes-swarm read-only hook open failed: %s", exc)
        return None, False
    if _connect_accepts_pooled(connect_fn):
        try:
            return connect_fn(db_target, pooled=True), False
        except Exception:
            pass
    try:
        return connect_fn(db_target), False
    except Exception as exc:
        logger.warning("hermes-swarm store unavailable: %s", exc)
        return None, False


def _open_hook_conn(
    session_id: str = "",
    *,
    scope_id: str = "",
    create_for_owner: bool = False,
    read_only: bool = False,
) -> tuple[Any, bool]:
    """Open a thread-local pooled SQLite connection for hooks (respects test overrides on _open/_open_unpooled).

    ``read_only=True`` is for read-only hook paths (pre-LLM, arming checks): the
    handle never writes and never initializes the schema.
    """
    if not _is_default_open():
        conn = _open()
        return conn, False
    if read_only:
        create_for_owner = False
    elif _open_unpooled is not _DEFAULT_OPEN_UNPOOLED:
        return _open_unpooled(session_id, scope_id=scope_id, create_for_owner=create_for_owner)
    target = _resolve_hook_db_path(session_id, scope_id=scope_id, create_for_owner=create_for_owner)
    if not target:
        return None, False
    if not create_for_owner and _db_missing_for_default_open(target):
        return None, False
    return _open_hook_conn_path(target, read_only=read_only)


def _close_conn(conn: Any, *, force_close: bool = False) -> None:
    if conn is None:
        return
    if not force_close and hasattr(_bus_mod(), "close_pooled"):
        return
    try:
        conn.close()
    except Exception:
        pass


def _run_write(conn: Any, fn: Any) -> Any:
    run_imm = getattr(_bus_mod(), "_run_immediate", None)
    if callable(run_imm):
        return run_imm(conn, fn)
    res = fn()
    conn.commit()
    return res


def _db_file_sig(db_path_str: str) -> tuple[int, int]:
    """Return (db_mtime_ns, wal_mtime_ns) cleanly without creating missing files."""
    if not db_path_str or db_path_str.startswith("file:") or ":memory:" in db_path_str:
        return (0, 0)
    try:
        db_mt = os.stat(db_path_str).st_mtime_ns
    except OSError:
        db_mt = 0
    try:
        wal_mt = os.stat(db_path_str + "-wal").st_mtime_ns
    except OSError:
        wal_mt = 0
    return (db_mt, wal_mt)


def _db_budget_sig(db_path_str: str) -> tuple[int, int, int, int]:
    """Return (db_mtime_ns, db_size, wal_mtime_ns, wal_size) cleanly with zero SQLite opens."""
    if not db_path_str or db_path_str.startswith("file:") or ":memory:" in db_path_str:
        return (0, 0, 0, 0)
    try:
        st_db = os.stat(db_path_str)
        db_mt, db_sz = st_db.st_mtime_ns, st_db.st_size
    except OSError:
        db_mt, db_sz = 0, 0
    try:
        st_wal = os.stat(db_path_str + "-wal")
        wal_mt, wal_sz = st_wal.st_mtime_ns, st_wal.st_size
    except OSError:
        wal_mt, wal_sz = 0, 0
    return (db_mt, db_sz, wal_mt, wal_sz)


# ── Coalesced 1.0s Telemetry / Budget / Span Batch Flusher (NC-5) ────────────

_BUDGET_FLUSH_INTERVAL_S = 1.0
_BUDGET_SNAPSHOT_TTL_S = 1.0
_BUDGET_MAX_PENDING_SPANS = 512
_BUDGET_MAX_SCOPES = 512
_BUDGET_FREEZE_MSG = "[swarm] Blast-radius budget cap (100%) reached; workers paused (Primary tools remain unlocked)."


def _format_budget_freeze_msg(
    scope_id: str,
    usage: Mapping[str, Any] | None = None,
    limits: Mapping[str, Any] | None = None,
    *,
    source: str = "",
) -> str:
    """Actionable freeze message naming limit_key, used/cap, source, and exact Primary override."""
    sid = str(scope_id or "").strip()
    u = usage if isinstance(usage, Mapping) else {}
    l = limits if isinstance(limits, Mapping) else {}
    limit_key = ""
    used_txt = ""
    cap_txt = ""
    for ukey, lkey in _BUDGET_DIM_MAP:
        try:
            lim_val = float(l.get(lkey) or l.get(ukey) or 0.0)
        except (TypeError, ValueError):
            lim_val = 0.0
        if lim_val <= 0.0:
            continue
        try:
            cur_val = float(u.get(ukey) or 0.0)
        except (TypeError, ValueError):
            cur_val = 0.0
        if cur_val >= lim_val:
            limit_key = lkey
            if lkey == "max_cost_usd":
                used_txt = f"${cur_val:.2f}"
                cap_txt = f"${lim_val:.2f}"
            else:
                used_txt = f"{int(cur_val):,}"
                cap_txt = f"{int(lim_val):,}"
            break
    if not limit_key and sid:
        return (
            f"[swarm] Scope {sid} hit an explicit budget limit (100%). Primary tools remain unlocked. "
            f"Fix: hive_scope(action='unfreeze', scope_id='{sid}', clear_limits=true) "
            f"or hive_scope(action='set_limits', scope_id='{sid}', max_tokens=0)."
        )
    if not limit_key:
        return _BUDGET_FREEZE_MSG
    src = str(source or "explicit").strip() or "explicit"
    return (
        f"[swarm] Scope {sid} hit {limit_key} ({used_txt}/{cap_txt}, source={src}). "
        f"Primary tools remain unlocked. Fix: hive_scope(action='unfreeze', scope_id='{sid}', clear_limits=true) "
        f"or hive_scope(action='set_limits', scope_id='{sid}', {limit_key}=0)."
    )


def _budget_source_label(bud: Mapping[str, Any] | None) -> str:
    if not isinstance(bud, Mapping):
        return "explicit"
    le = bud.get("launch_envelope")
    if isinstance(le, Mapping) and le.get("enforced"):
        return "launch_envelope"
    src = str(bud.get("source") or "").strip()
    return src or "explicit"


def _scope_row_is_inactive_or_unlocked(row: Any) -> bool:
    """True when a scope row is closed/closing/cancelled/retired/suspended/primary_unlocked."""
    if row is None:
        return False
    get = row.get if isinstance(row, Mapping) else (lambda k, d=None: row[k] if k in row.keys() else d)
    st = str(get("state") or "open").strip().lower()
    if st in ("closed", "closing", "cancelled", "canceled", "retired", "suspended"):
        return True
    if get("closed_ts"):
        return True
    raw_lp = get("loop_spec_json")
    if isinstance(raw_lp, Mapping):
        lp = raw_lp
    elif isinstance(raw_lp, str) and raw_lp.strip():
        try:
            lp = json.loads(raw_lp)
        except Exception:
            lp = {}
    else:
        lp = {}
    return bool(
        isinstance(lp, Mapping)
        and (lp.get("suspended") or lp.get("user_stopped") or lp.get("primary_unlocked"))
    )
_BUDGET_DIM_MAP: tuple[tuple[str, str], ...] = (
    ("cost_usd", "max_cost_usd"),
    ("uncached_tokens", "max_uncached_tokens"),
    ("wall_seconds", "max_wall_seconds"),
    ("files_changed", "max_files_changed"),
    ("loc_churn", "max_loc_churn"),
    ("tool_errors", "max_tool_errors"),
)


def _eval_budget_status_ram(
    usage: Mapping[str, Any],
    limits: Mapping[str, Any],
    *,
    d_cost: float = 0.0,
    d_tokens: int = 0,
    d_wall: float = 0.0,
    d_files: int = 0,
    d_loc: int = 0,
    d_errors: int = 0,
) -> str:
    if not limits:
        return "ok"
    deltas = {
        "cost_usd": d_cost,
        "uncached_tokens": float(d_tokens),
        "wall_seconds": d_wall,
        "files_changed": float(d_files),
        "loc_churn": float(d_loc),
        "tool_errors": float(d_errors),
    }
    warned = False
    for ukey, lkey in _BUDGET_DIM_MAP:
        try:
            lim_val = float(limits.get(lkey) or limits.get(ukey) or 0.0)
        except (TypeError, ValueError):
            lim_val = 0.0
        if lim_val <= 0.0:
            continue
        try:
            cur_val = float(usage.get(ukey) or 0.0) + deltas[ukey]
        except (TypeError, ValueError):
            cur_val = deltas[ukey]
        if cur_val >= lim_val:
            return "freeze_100"
        if cur_val >= 0.8 * lim_val:
            warned = True
    return "warn_80" if warned else "ok"


class _ScopeUsageBuffer:
    """Thread-safe in-RAM coalesced accumulator for per-scope 5D budget deltas, spans, and budget snapshots."""

    def __init__(self, *, flush_interval_s: float = _BUDGET_FLUSH_INTERVAL_S, snapshot_ttl_s: float = _BUDGET_SNAPSHOT_TTL_S) -> None:
        self._lock = threading.Lock()
        self._flush_interval_s = max(0.05, float(flush_interval_s))
        self._snapshot_ttl_s = max(0.05, float(snapshot_ttl_s))
        self._buckets: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()

    @staticmethod
    def _new_bucket() -> dict[str, Any]:
        return {
            "cost_usd": 0.0,
            "cost_status": "unknown",
            "uncached_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "reasoning_tokens": 0,
            "total_tokens": 0,
            "wall_seconds": 0.0,
            "compute_seconds": 0.0,
            "files_changed": 0,
            "files_changed_paths": set(),
            "write_calls": 0,
            "loc_churn": 0,
            "tool_errors": 0,
            "command_nonzero": 0,
            "policy_blocks": 0,
            "tool_failures": 0,
            "spans": [],
            "last_flush_ts": 0.0,
            "warned_logged": False,
            "snapshot_loaded": False,
            "status": "ok",
            "usage": {},
            "limits": {},
            "cached_ts": 0.0,
            "db_sig": None,
            "frozen": False,
            "freeze_msg": "",
        }

    def _get_or_create_locked(self, key: tuple[str, str]) -> dict[str, Any]:
        b = self._buckets.get(key)
        if b is None:
            b = self._new_bucket()
            self._buckets[key] = b
            while len(self._buckets) > _BUDGET_MAX_SCOPES:
                self._buckets.popitem(last=False)
        else:
            self._buckets.move_to_end(key)
        return b

    @staticmethod
    def _resolve_key(scope_id: str, session_id: str = "", db_path: str = "") -> tuple[str, str]:
        sc = str(scope_id or "").strip()
        dbp = str(db_path or "").strip()
        if not dbp:
            dbp = str(_resolve_hook_db_path(session_id, scope_id=sc) or "").strip()
        return (dbp, sc)

    def _load_snapshot_ro(
        self,
        key: tuple[str, str],
        *,
        session_id: str = "",
        conn: Any = None,
    ) -> dict[str, Any] | None:
        dbp, sc = key
        if not sc:
            return None
        own_conn = conn is None
        must_close = False
        c = conn
        if own_conn:
            if dbp and _is_default_open():
                c, must_close = _open_hook_conn_path(dbp)
            else:
                c, must_close = _open_hook_conn(session_id, scope_id=sc)
        if c is None:
            return None
        try:
            row = c.execute(
                "SELECT budget_json, state, closed_ts, loop_spec_json FROM scopes WHERE scope_id=?",
                (sc,),
            ).fetchone()
            if row is None:
                return None
            # LCK-01 / LCK-03: terminal/suspended/primary_unlocked scopes are never frozen.
            if _scope_row_is_inactive_or_unlocked(row):
                now_m = time.monotonic()
                cur_sig = _db_budget_sig(dbp)
                with self._lock:
                    b = self._get_or_create_locked(key)
                    b["snapshot_loaded"] = True
                    b["status"] = "ok"
                    b["inactive"] = True
                    b["frozen"] = False
                    b["freeze_msg"] = ""
                    b["usage"] = {}
                    b["limits"] = {}
                    b["cost_usd"] = 0.0
                    b["cost_status"] = "unknown"
                    b["uncached_tokens"] = 0
                    b["wall_seconds"] = 0.0
                    b["compute_seconds"] = 0.0
                    b["files_changed"] = 0
                    b["files_changed_paths"] = set()
                    b["write_calls"] = 0
                    b["loc_churn"] = 0
                    b["tool_errors"] = 0
                    b["command_nonzero"] = 0
                    b["policy_blocks"] = 0
                    b["tool_failures"] = 0
                    b["cached_ts"] = now_m
                    b["db_sig"] = cur_sig
                    _set_scope_budget_frozen(sc, "")
                    return dict(b)
            raw = row["budget_json"] if isinstance(row, Mapping) or hasattr(row, "keys") else row[0]
            try:
                bud = json.loads(raw) if isinstance(raw, str) and raw.strip() else (dict(raw) if isinstance(raw, Mapping) else {})
            except Exception:
                bud = {}
            raw_u = bud.get("usage")
            raw_l = bud.get("limits")
            usage = dict(raw_u) if isinstance(raw_u, Mapping) else {}
            limits = dict(raw_l) if isinstance(raw_l, Mapping) else {}
            status = str(bud.get("status") or "").strip()
            if status not in ("ok", "warn_80", "freeze_100"):
                status = _eval_budget_status_ram(usage, limits)
            now_m = time.monotonic()
            cur_sig = _db_budget_sig(dbp)
            frozen = status == "freeze_100"
            src_lbl = _budget_source_label(bud)
            freeze_msg = _format_budget_freeze_msg(sc, usage, limits, source=src_lbl) if frozen else ""
            with self._lock:
                b = self._get_or_create_locked(key)
                b["snapshot_loaded"] = True
                b["status"] = status
                b["inactive"] = False
                b["usage"] = usage
                b["limits"] = limits
                b["source"] = src_lbl
                b["cached_ts"] = now_m
                b["db_sig"] = cur_sig
                b["frozen"] = frozen
                b["freeze_msg"] = freeze_msg
                return dict(b)
        except Exception as exc:
            logger.debug("hermes-swarm budget snapshot RO load failed (%s): %s", sc, exc)
            return None
        finally:
            if own_conn:
                _close_conn(c, force_close=must_close)

    def _pause_campaign_if_needed(self, conn: Any, scope_id: str) -> None:
        bus_m = _bus_mod()
        if hasattr(bus_m, "campaign_for_scope") and hasattr(bus_m, "campaign_update"):
            try:
                camp = bus_m.campaign_for_scope(conn, scope_id)
                if isinstance(camp, Mapping) and camp.get("campaign_id") and str(camp.get("state") or "") != "paused":
                    bus_m.campaign_update(conn, str(camp["campaign_id"]), state="paused")
            except Exception as exc:
                logger.debug("hermes-swarm budget freeze campaign pause skipped (%s): %s", scope_id, exc)

    def check_budget(
        self,
        session_id: str,
        scope_id: str,
        *,
        db_path: str = "",
        conn: Any = None,
    ) -> str | None:
        """O(1) RAM budget gate check for pre_tool_call / pre_api_request; zero SQLite writes."""
        sc = str(scope_id or "").strip()
        if not sc:
            return None
        key = self._resolve_key(sc, session_id=session_id, db_path=db_path)
        dbp = key[0]
        now_m = time.monotonic()
        cur_sig = _db_budget_sig(dbp)
        has_file_sig = cur_sig != (0, 0, 0, 0)

        needs_load = False
        needs_freeze_flush = False
        with self._lock:
            b = self._buckets.get(key)
            if b is not None and b["snapshot_loaded"]:
                cache_fresh = (
                    (b["db_sig"] == cur_sig)
                    if has_file_sig
                    else ((now_m - float(b["cached_ts"] or 0.0)) < self._snapshot_ttl_s)
                )
                if b["frozen"] and cache_fresh:
                    return b["freeze_msg"] or _BUDGET_FREEZE_MSG
                if cache_fresh:
                    proj = _eval_budget_status_ram(
                        b["usage"],
                        b["limits"],
                        d_cost=float(b["cost_usd"]),
                        d_tokens=int(b["uncached_tokens"]),
                        d_wall=float(b["wall_seconds"]),
                        d_files=int(b["files_changed"]),
                        d_loc=int(b["loc_churn"]),
                        d_errors=int(b["tool_errors"]),
                    )
                    if proj == "freeze_100":
                        needs_freeze_flush = True
                    else:
                        return None
                else:
                    needs_load = True
            else:
                needs_load = True

        if needs_freeze_flush:
            res = self.flush(sc, db_path=dbp, session_id=session_id, conn=conn, force=True)
            if isinstance(res, Mapping) and res.get("status") == "freeze_100":
                return _format_budget_freeze_msg(sc, res.get("usage"), res.get("limits"), source=str(res.get("source") or "explicit"))
            return None

        if needs_load:
            loaded = self._load_snapshot_ro(key, session_id=session_id, conn=conn)
            if loaded is None:
                frozen_cached = _get_scope_budget_frozen(sc)
                return frozen_cached or None
            if loaded.get("inactive"):
                _set_scope_budget_frozen(sc, "")
                return None
            proj = _eval_budget_status_ram(
                loaded["usage"],
                loaded["limits"],
                d_cost=float(loaded["cost_usd"]),
                d_tokens=int(loaded["uncached_tokens"]),
                d_wall=float(loaded["wall_seconds"]),
                d_files=int(loaded["files_changed"]),
                d_loc=int(loaded["loc_churn"]),
                d_errors=int(loaded["tool_errors"]),
            )
            if loaded["status"] == "freeze_100" or proj == "freeze_100":
                has_pending = bool(
                    loaded["cost_usd"]
                    or loaded["uncached_tokens"]
                    or loaded["wall_seconds"]
                    or loaded["files_changed"]
                    or loaded["loc_churn"]
                    or loaded["tool_errors"]
                    or loaded["spans"]
                )
                if has_pending:
                    self.flush(sc, db_path=dbp, session_id=session_id, conn=conn, force=True)
                else:
                    own_c = conn is None
                    c2, mc2 = (conn, False) if not own_c else (
                        _open_hook_conn_path(dbp) if (dbp and _is_default_open()) else _open_hook_conn(session_id, scope_id=sc)
                    )
                    if c2 is not None:
                        try:
                            self._pause_campaign_if_needed(c2, sc)
                        finally:
                            if own_c:
                                _close_conn(c2, force_close=mc2)
                msg = _format_budget_freeze_msg(
                    sc, loaded.get("usage"), loaded.get("limits"), source=str(loaded.get("source") or "explicit")
                )
                with self._lock:
                    b2 = self._get_or_create_locked(key)
                    b2["frozen"] = True
                    b2["status"] = "freeze_100"
                    b2["freeze_msg"] = msg
                    b2["db_sig"] = _db_budget_sig(dbp)
                _set_scope_budget_frozen(sc, msg)
                return msg
            _set_scope_budget_frozen(sc, "")
        return None

    def record_delta(
        self,
        session_id: str,
        scope_id: str,
        *,
        db_path: str = "",
        conn: Any = None,
        cost_usd: float = 0.0,
        cost_status: str = "",
        uncached_tokens: int = 0,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        reasoning_tokens: int = 0,
        total_tokens: int = 0,
        wall_seconds: float = 0.0,
        compute_seconds: float = 0.0,
        files_changed: int = 0,
        files_changed_paths: list[str] | tuple[str, ...] | None = None,
        write_calls: int = 0,
        loc_churn: int = 0,
        tool_errors: int = 0,
        command_nonzero: int = 0,
        policy_blocks: int = 0,
        tool_failures: int = 0,
        span_event: Mapping[str, Any] | None = None,
        force: bool = False,
    ) -> str | None:
        """Accumulate numeric deltas & span events in RAM; flush only on 1.0s window, 80%/100% threshold, or force=True."""
        sc = str(scope_id or "").strip()
        if not sc:
            return None
        key = self._resolve_key(sc, session_id=session_id, db_path=db_path)
        dbp = key[0]
        now_m = time.monotonic()

        d_cost = max(0.0, float(cost_usd or 0.0))
        d_cs = str(cost_status or "").strip().lower()
        d_tok = max(0, int(uncached_tokens or 0))
        d_cr = max(0, int(cache_read_tokens or 0))
        d_cw = max(0, int(cache_write_tokens or 0))
        d_rs = max(0, int(reasoning_tokens or 0))
        d_tot = max(0, int(total_tokens or 0))
        d_wall = max(0.0, float(wall_seconds or 0.0))
        d_comp = max(0.0, float(compute_seconds or 0.0))
        d_files = max(0, int(files_changed or 0))
        d_paths = [str(p).strip() for p in (files_changed_paths or ()) if str(p or "").strip()]
        d_writes = max(0, int(write_calls or 0))
        d_loc = max(0, int(loc_churn or 0))
        d_err = max(0, int(tool_errors or 0))
        d_cnz = max(0, int(command_nonzero or 0))
        d_pblk = max(0, int(policy_blocks or 0))
        d_tfail = max(0, int(tool_failures or 0))

        need_ro_seed = False
        with self._lock:
            b = self._get_or_create_locked(key)
            if not b["snapshot_loaded"]:
                need_ro_seed = True
            else:
                cur_sig = _db_budget_sig(dbp)
                if cur_sig != (0, 0, 0, 0) and b["db_sig"] != cur_sig:
                    need_ro_seed = True

        if need_ro_seed and not force:
            self._load_snapshot_ro(key, session_id=session_id, conn=conn)

        should_flush = bool(force)
        with self._lock:
            b = self._get_or_create_locked(key)
            if b["last_flush_ts"] <= 0.0:
                b["last_flush_ts"] = now_m
            b["cost_usd"] += d_cost
            if d_cost > 0.0 and d_cs:
                if d_cs in ("priced", "reported"):
                    b["cost_status"] = "priced"
                elif d_cs in ("estimated", "api_equiv_estimated") and b.get("cost_status") != "priced":
                    b["cost_status"] = "estimated"
            b["uncached_tokens"] += d_tok
            b["cache_read_tokens"] = int(b.get("cache_read_tokens") or 0) + d_cr
            b["cache_write_tokens"] = int(b.get("cache_write_tokens") or 0) + d_cw
            b["reasoning_tokens"] = int(b.get("reasoning_tokens") or 0) + d_rs
            b["total_tokens"] = int(b.get("total_tokens") or 0) + d_tot
            b["wall_seconds"] += d_wall
            b["compute_seconds"] = float(b.get("compute_seconds") or 0.0) + d_comp
            b["files_changed"] += d_files
            if d_paths:
                pset = b.setdefault("files_changed_paths", set())
                for dp in d_paths:
                    if len(pset) < 512:
                        pset.add(dp)
            b["write_calls"] = int(b.get("write_calls") or 0) + d_writes
            b["loc_churn"] += d_loc
            b["tool_errors"] += d_err
            b["command_nonzero"] = int(b.get("command_nonzero") or 0) + d_cnz
            b["policy_blocks"] = int(b.get("policy_blocks") or 0) + d_pblk
            b["tool_failures"] = int(b.get("tool_failures") or 0) + d_tfail
            if isinstance(span_event, Mapping) and span_event.get("event_type"):
                spans = b["spans"]
                if len(spans) < _BUDGET_MAX_PENDING_SPANS:
                    spans.append(
                        {
                            "ts": float(span_event.get("ts") or time.time()),
                            "scope_id": sc,
                            "epoch_num": int(span_event.get("epoch_num") or 0),
                            "event_type": str(span_event.get("event_type") or "")[:128],
                            "actor": str(span_event.get("actor") or session_id or "")[:128],
                            "payload_json": (
                                span_event["payload_json"]
                                if isinstance(span_event.get("payload_json"), str)
                                else json.dumps(span_event.get("payload") or {}, ensure_ascii=False)
                            ),
                        }
                    )
            if not should_flush:
                if (now_m - float(b["last_flush_ts"])) >= self._flush_interval_s:
                    should_flush = True
                elif b["limits"]:
                    proj = _eval_budget_status_ram(
                        b["usage"],
                        b["limits"],
                        d_cost=float(b["cost_usd"]),
                        d_tokens=int(b["uncached_tokens"]),
                        d_wall=float(b["wall_seconds"]),
                        d_files=int(b["files_changed"]),
                        d_loc=int(b["loc_churn"]),
                        d_errors=int(b["tool_errors"]),
                    )
                    prev_st = str(b["status"] or "ok")
                    if proj == "freeze_100" and prev_st != "freeze_100":
                        should_flush = True
                    elif proj == "warn_80" and prev_st == "ok":
                        should_flush = True

        if should_flush:
            res = self.flush(sc, db_path=dbp, session_id=session_id, conn=conn, force=True)
            if isinstance(res, Mapping) and res.get("status") == "freeze_100":
                return _format_budget_freeze_msg(
                    sc, res.get("usage"), res.get("limits"), source=str(res.get("source") or "explicit")
                )
        return None

    def flush(
        self,
        scope_id: str,
        *,
        db_path: str = "",
        session_id: str = "",
        conn: Any = None,
        force: bool = True,
    ) -> dict[str, Any] | None:
        """Flush buffered deltas + pending span.* events in ONE batched BEGIN IMMEDIATE transaction."""
        sc = str(scope_id or "").strip()
        if not sc:
            return None
        now_m = time.monotonic()
        target_key: tuple[str, str] | None = None
        dbp_hint = str(db_path or "").strip()
        if not dbp_hint and session_id:
            dbp_hint = str(_resolve_hook_db_path(session_id, scope_id=sc) or "").strip()

        with self._lock:
            if dbp_hint and (dbp_hint, sc) in self._buckets:
                target_key = (dbp_hint, sc)
            else:
                for k in self._buckets:
                    if k[1] == sc:
                        target_key = k
                        break
            if target_key is None:
                return None
            b = self._buckets[target_key]
            if not force and (now_m - float(b["last_flush_ts"] or 0.0)) < self._flush_interval_s:
                return None
            d_cost = float(b["cost_usd"])
            d_cs = str(b.get("cost_status") or "")
            d_tok = int(b["uncached_tokens"])
            d_cr = int(b.get("cache_read_tokens") or 0)
            d_cw = int(b.get("cache_write_tokens") or 0)
            d_rs = int(b.get("reasoning_tokens") or 0)
            d_tot = int(b.get("total_tokens") or 0)
            d_wall = float(b["wall_seconds"])
            d_comp = float(b.get("compute_seconds") or 0.0)
            d_files = int(b["files_changed"])
            d_paths = list(b.get("files_changed_paths") or ())
            d_writes = int(b.get("write_calls") or 0)
            d_loc = int(b["loc_churn"])
            d_err = int(b["tool_errors"])
            d_cnz = int(b.get("command_nonzero") or 0)
            d_pblk = int(b.get("policy_blocks") or 0)
            d_tfail = int(b.get("tool_failures") or 0)
            spans = list(b["spans"])
            has_num = bool(
                d_cost > 0.0 or d_tok > 0 or d_cr > 0 or d_cw > 0 or d_rs > 0 or d_tot > 0
                or d_wall > 0.0 or d_comp > 0.0 or d_files > 0 or d_paths or d_writes > 0
                or d_loc > 0 or d_err > 0 or d_cnz > 0 or d_pblk > 0 or d_tfail > 0
            )
            bus_m = _bus_mod()
            finops_ops: list[Any] = []
            if hasattr(bus_m, "finops_drain_pending"):
                try:
                    finops_ops = list(bus_m.finops_drain_pending(sc) or [])
                except Exception:
                    finops_ops = []
            if not has_num and not spans and not finops_ops:
                b["last_flush_ts"] = now_m
                return None
            # Drain optimistically under lock
            b["cost_usd"] = 0.0
            b["cost_status"] = "unknown"
            b["uncached_tokens"] = 0
            b["cache_read_tokens"] = 0
            b["cache_write_tokens"] = 0
            b["reasoning_tokens"] = 0
            b["total_tokens"] = 0
            b["wall_seconds"] = 0.0
            b["compute_seconds"] = 0.0
            b["files_changed"] = 0
            b["files_changed_paths"] = set()
            b["write_calls"] = 0
            b["loc_churn"] = 0
            b["tool_errors"] = 0
            b["command_nonzero"] = 0
            b["policy_blocks"] = 0
            b["tool_failures"] = 0
            b["spans"] = []
            b["last_flush_ts"] = now_m

        eff_dbp = target_key[0] or dbp_hint
        own_conn = conn is None
        must_close = False
        c = conn
        if own_conn:
            if eff_dbp and _is_default_open():
                c, must_close = _open_hook_conn_path(eff_dbp)
            else:
                c, must_close = _open_hook_conn(session_id, scope_id=sc)
        if c is None:
            # Restore drained deltas if DB is unavailable
            with self._lock:
                b_rest = self._get_or_create_locked(target_key)
                b_rest["cost_usd"] += d_cost
                if d_cs == "priced" or (d_cs == "estimated" and b_rest.get("cost_status") != "priced"):
                    b_rest["cost_status"] = d_cs
                b_rest["uncached_tokens"] += d_tok
                b_rest["cache_read_tokens"] = int(b_rest.get("cache_read_tokens") or 0) + d_cr
                b_rest["cache_write_tokens"] = int(b_rest.get("cache_write_tokens") or 0) + d_cw
                b_rest["reasoning_tokens"] = int(b_rest.get("reasoning_tokens") or 0) + d_rs
                b_rest["total_tokens"] = int(b_rest.get("total_tokens") or 0) + d_tot
                b_rest["wall_seconds"] += d_wall
                b_rest["compute_seconds"] = float(b_rest.get("compute_seconds") or 0.0) + d_comp
                b_rest["files_changed"] += d_files
                if d_paths:
                    pset = b_rest.setdefault("files_changed_paths", set())
                    for dp in d_paths:
                        if len(pset) < 512:
                            pset.add(dp)
                b_rest["write_calls"] = int(b_rest.get("write_calls") or 0) + d_writes
                b_rest["loc_churn"] += d_loc
                b_rest["tool_errors"] += d_err
                b_rest["command_nonzero"] = int(b_rest.get("command_nonzero") or 0) + d_cnz
                b_rest["policy_blocks"] = int(b_rest.get("policy_blocks") or 0) + d_pblk
                b_rest["tool_failures"] = int(b_rest.get("tool_failures") or 0) + d_tfail
                if spans:
                    b_rest["spans"] = (spans + b_rest["spans"])[:_BUDGET_MAX_PENDING_SPANS]
            if finops_ops and hasattr(bus_m, "finops_restore_pending"):
                try:
                    bus_m.finops_restore_pending(sc, finops_ops)
                except Exception:
                    pass
            return None

        bud_res: dict[str, Any] | None = None
        try:
            def _batch_tx() -> dict[str, Any] | None:
                res_local: dict[str, Any] | None = None
                if has_num and hasattr(bus_m, "record_usage_and_check_budget"):
                    rec_kw: dict[str, Any] = {
                        "cost_usd": d_cost,
                        "uncached_tokens": d_tok,
                        "wall_seconds": d_wall,
                        "files_changed": d_files,
                        "loc_churn": d_loc,
                        "tool_errors": d_err,
                    }
                    try:
                        _sig_p = inspect.signature(bus_m.record_usage_and_check_budget).parameters
                        _has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in _sig_p.values())
                    except (TypeError, ValueError):
                        _sig_p = {}
                        _has_varkw = False
                    for _tk, _tv in (
                        ("cost_status", d_cs),
                        ("compute_seconds", d_comp),
                        ("files_changed_paths", d_paths or None),
                        ("write_calls", d_writes),
                        ("command_nonzero", d_cnz),
                        ("policy_blocks", d_pblk),
                        ("tool_failures", d_tfail),
                        ("cache_read_tokens", d_cr),
                        ("cache_write_tokens", d_cw),
                        ("reasoning_tokens", d_rs),
                        ("total_tokens", d_tot),
                    ):
                        if _has_varkw or _tk in _sig_p:
                            rec_kw[_tk] = _tv
                    res_local = bus_m.record_usage_and_check_budget(c, sc, **rec_kw)
                    if isinstance(res_local, Mapping) and res_local.get("status") == "freeze_100":
                        self._pause_campaign_if_needed(c, sc)
                if spans:
                    rows = [
                        (
                            float(sp["ts"]),
                            str(sp["scope_id"]),
                            int(sp["epoch_num"]),
                            str(sp["event_type"]),
                            str(sp["actor"]),
                            str(sp["payload_json"]),
                        )
                        for sp in spans
                    ]
                    c.executemany(
                        "INSERT INTO events(ts, scope_id, epoch_num, event_type, actor, payload_json) "
                        "VALUES(?, ?, ?, ?, ?, ?)",
                        rows,
                    )
                fin_res_local = None
                if finops_ops and hasattr(bus_m, "finops_apply_ops_in_tx"):
                    fin_res_local = bus_m.finops_apply_ops_in_tx(c, sc, finops_ops)
                if isinstance(res_local, Mapping):
                    return dict(res_local)
                return dict(fin_res_local) if isinstance(fin_res_local, Mapping) else None

            bud_res = _run_write(c, _batch_tx)
        except Exception as exc:
            logger.debug("hermes-swarm coalesced budget/span flush failed (%s): %s", sc, exc)
            with self._lock:
                b_rest = self._get_or_create_locked(target_key)
                b_rest["cost_usd"] += d_cost
                if d_cs == "priced" or (d_cs == "estimated" and b_rest.get("cost_status") != "priced"):
                    b_rest["cost_status"] = d_cs
                b_rest["uncached_tokens"] += d_tok
                b_rest["cache_read_tokens"] = int(b_rest.get("cache_read_tokens") or 0) + d_cr
                b_rest["cache_write_tokens"] = int(b_rest.get("cache_write_tokens") or 0) + d_cw
                b_rest["reasoning_tokens"] = int(b_rest.get("reasoning_tokens") or 0) + d_rs
                b_rest["total_tokens"] = int(b_rest.get("total_tokens") or 0) + d_tot
                b_rest["wall_seconds"] += d_wall
                b_rest["compute_seconds"] = float(b_rest.get("compute_seconds") or 0.0) + d_comp
                b_rest["files_changed"] += d_files
                if d_paths:
                    pset = b_rest.setdefault("files_changed_paths", set())
                    for dp in d_paths:
                        if len(pset) < 512:
                            pset.add(dp)
                b_rest["write_calls"] = int(b_rest.get("write_calls") or 0) + d_writes
                b_rest["loc_churn"] += d_loc
                b_rest["tool_errors"] += d_err
                b_rest["command_nonzero"] = int(b_rest.get("command_nonzero") or 0) + d_cnz
                b_rest["policy_blocks"] = int(b_rest.get("policy_blocks") or 0) + d_pblk
                b_rest["tool_failures"] = int(b_rest.get("tool_failures") or 0) + d_tfail
                if spans:
                    b_rest["spans"] = (spans + b_rest["spans"])[:_BUDGET_MAX_PENDING_SPANS]
            if finops_ops and hasattr(bus_m, "finops_restore_pending"):
                try:
                    bus_m.finops_restore_pending(sc, finops_ops)
                except Exception:
                    pass
            return None
        finally:
            if own_conn:
                _close_conn(c, force_close=must_close)

        post_sig = _db_budget_sig(eff_dbp)
        post_mono = time.monotonic()
        status = str((bud_res or {}).get("status") or "")
        should_warn_log = False
        with self._lock:
            b_up = self._get_or_create_locked(target_key)
            if isinstance(bud_res, Mapping) and bud_res.get("ok") is not False:
                b_up["snapshot_loaded"] = True
                b_up["status"] = status or "ok"
                if isinstance(bud_res.get("usage"), Mapping):
                    b_up["usage"] = dict(bud_res["usage"])
                if isinstance(bud_res.get("limits"), Mapping):
                    b_up["limits"] = dict(bud_res["limits"])
                b_up["cached_ts"] = post_mono
                b_up["db_sig"] = post_sig
                if status == "freeze_100":
                    msg_up = _format_budget_freeze_msg(
                        sc, b_up.get("usage"), b_up.get("limits"), source=str(b_up.get("source") or "explicit")
                    )
                    b_up["frozen"] = True
                    b_up["freeze_msg"] = msg_up
                else:
                    msg_up = ""
                    b_up["frozen"] = False
                    b_up["freeze_msg"] = ""
                if status == "warn_80" and not b_up["warned_logged"]:
                    b_up["warned_logged"] = True
                    should_warn_log = True
            else:
                msg_up = ""
                b_up["db_sig"] = post_sig
                b_up["cached_ts"] = post_mono

        if should_warn_log:
            logger.warning("hermes-swarm scope %s reached 80%% blast-radius budget warning", sc)
        if status == "freeze_100":
            _set_scope_budget_frozen(sc, msg_up or _format_budget_freeze_msg(sc))
        elif status:
            _set_scope_budget_frozen(sc, "")
        return bud_res

    def flush_all(self, *, force: bool = True) -> int:
        with self._lock:
            keys = list(self._buckets.keys())
        flushed = 0
        for dbp, sc in keys:
            try:
                res = self.flush(sc, db_path=dbp, force=force)
                if res is not None:
                    flushed += 1
            except Exception:
                pass
        return flushed

    def clear(self, scope_id: str = "") -> None:
        sc = str(scope_id or "").strip()
        with self._lock:
            if not sc:
                self._buckets.clear()
            else:
                for k in [kk for kk in self._buckets if kk[1] == sc]:
                    self._buckets.pop(k, None)

    def snapshot_for(self, scope_id: str, *, db_path: str = "") -> dict[str, Any] | None:
        sc = str(scope_id or "").strip()
        dbp = str(db_path or "").strip()
        with self._lock:
            if dbp and (dbp, sc) in self._buckets:
                b = self._buckets[(dbp, sc)]
                return {**b, "spans": list(b["spans"]), "usage": dict(b["usage"]), "limits": dict(b["limits"])}
            for k, b in self._buckets.items():
                if k[1] == sc:
                    return {**b, "spans": list(b["spans"]), "usage": dict(b["usage"]), "limits": dict(b["limits"])}
        return None


_SCOPE_USAGE_BUFFER = _ScopeUsageBuffer()


def flush_scope_usage_buffer(
    scope_id: str,
    *,
    db_path: str = "",
    session_id: str = "",
    conn: Any = None,
    force: bool = True,
) -> dict[str, Any] | None:
    return _SCOPE_USAGE_BUFFER.flush(scope_id, db_path=db_path, session_id=session_id, conn=conn, force=force)


def clear_scope_usage_buffer(scope_id: str = "") -> None:
    _SCOPE_USAGE_BUFFER.clear(scope_id)


def clear_scope_budget_freeze_ram(scope_id: str) -> None:
    """Synchronously clear ALL in-RAM budget freeze caches for *scope_id* (locked Iter 7 contract).

    Called on ``suspend``, ``cancel``, ``close``, ``unfreeze``, and ``set_limits``.
    """
    sc = str(scope_id or "").strip()
    if not sc:
        return
    with _SCOPE_USAGE_BUFFER._lock:  # noqa: SLF001
        for k, b in list(_SCOPE_USAGE_BUFFER._buckets.items()):  # noqa: SLF001
            if k[1] == sc:
                b["frozen"] = False
                b["freeze_msg"] = ""
                b["status"] = "ok"
                b["inactive"] = False
                b["usage"] = {}
                b["limits"] = {}
                b["cost_usd"] = 0.0
                b["uncached_tokens"] = 0
                b["snapshot_loaded"] = False
                b["db_sig"] = None
    with contextlib.suppress(Exception):
        _set_scope_budget_frozen(sc, "")
    with contextlib.suppress(Exception):
        from . import telemetry_budget as _tb_clr  # type: ignore[import-not-found]
        with _tb_clr._BUDGET_RAM_LOCK:  # noqa: SLF001
            _tb_clr._BUDGET_RAM.pop(sc, None)  # noqa: SLF001
            _tb_clr._BUDGET_PHASE_RECORDED.pop(sc, None)  # noqa: SLF001
            _tb_clr._BUDGET_WRAPUP_NOTIFIED.discard(sc)  # noqa: SLF001
