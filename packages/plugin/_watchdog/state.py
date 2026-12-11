"""Watchdog core state: globals, thresholds/config, locks, and budget persistence."""
from __future__ import annotations

import collections
import contextlib
import importlib
import importlib.util
import json
import logging
import sqlite3
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any

_PKG_ROOT = (__package__ or "").rpartition(".")[0]
_PLUGIN_DIR = Path(__file__).resolve().parent.parent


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
    if _PKG_ROOT:
        _path_utils: Any = importlib.import_module(f"{_PKG_ROOT}.path_utils")
    else:  # bare ``import watchdog``: no parent package to resolve path_utils from
        _path_utils = None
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
                    package=_PKG_ROOT or "",
                    anchor_file=__file__,
                    standalone_pkg=_STANDALONE_PKG,
                    sibling_aliases=("bus", "watchdog", "event_hub", "policies", "store_schema", "schemas", "loop_driver"),
                )
                if loaded is not None:
                    return loaded
            except Exception:
                pass
    pkg = _PKG_ROOT or ""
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
    plugin_dir = _PLUGIN_DIR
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
    pkg = _PKG_ROOT or ""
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
