"""Watchdog core state: globals, thresholds/config, locks, and budget persistence."""
from __future__ import annotations

import collections
import contextlib
import contextvars
import importlib
import importlib.util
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

_PKG_ROOT = (__package__ or "").rpartition(".")[0]
_PLUGIN_DIR = Path(__file__).resolve().parent.parent


_log = logging.getLogger("hermes_swarm.watchdog")

POLL_DEFAULT_S = 10.0
SWEEP_BUDGET_S = 6.0
SCOPE_GRACE_S = 20.0
MEMBER_START_GRACE_S = 15.0
ZOMBIE_ACTIVE_STALE_S = 45.0
FOREIGN_ZOMBIE_STALE_S = 300.0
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
#: Consecutive undelivered nudges after which the *transport* is reported degraded (never a mute).
UNDELIVERED_TRANSPORT_ALERT_N = 3
_LONG_RUNNING_TOOLS = frozenset({"terminal", "browser_exec", "execute_code"})
_BUDGETS_MAX = 2048
_BOOT_TS = time.time()
_STANDALONE_PKG = "_hermes_swarm_plugin_pkg"
_DEFAULT_THRESHOLDS: dict[str, float] = {
    "poll_s": POLL_DEFAULT_S,
    "sweep_budget_s": SWEEP_BUDGET_S,
    "scope_grace_s": SCOPE_GRACE_S,
    "member_start_grace_s": MEMBER_START_GRACE_S,
    "zombie_active_stale_s": ZOMBIE_ACTIVE_STALE_S,
    "foreign_zombie_stale_s": FOREIGN_ZOMBIE_STALE_S,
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
_SWEEP_LOCK_OWNER = ""
_SWEEP_LOCK_TS = 0.0
_COND = threading.Condition()
_STOP_EVENT = threading.Event()
_THREAD_STOP: threading.Event | None = None
_WAKE_PENDING = False
_THREAD: threading.Thread | None = None
_SUPERVISOR: threading.Thread | None = None
_SUPERVISOR_STOP: threading.Event | None = None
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
    "sweep_truncated": False,
    "sweep_cursor": None,
    "sweep_scopes": 0,
    "last_iter_mono": 0.0,
    "iterations": 0,
    "error_count": 0,
    "consecutive_errors": 0,
    "restarts": 0,
    "degraded": False,
    "stale_lock_reclaims": 0,
    "undelivered_nudges": 0,
    # v27 Wave 4A guards (LIFE2-07, SILENT-05, SILENT-04, LIFE2-09).
    "workspace_missing_paused": 0,
    "paused_pod_scopes": 0,
    "last_paused_pod": {},
    "campaign_epoch_advanced": 0,
    "branch_gc": {},
}


FUTURE_SKEW_EPS_S = 2.0
_ANCHOR_MAX = 4096
_HEARTBEAT_LOCK = threading.RLock()
# (scope_id, member_id) -> (age_s at observation, monotonic at observation, wall stamp observed)
_HEARTBEAT_ANCHORS: collections.OrderedDict[tuple[str, str], tuple[float, float, float]] = collections.OrderedDict()
_SWEEP_CURSORS: dict[str, tuple[float, float, str]] = {}

# Cross-process liveness (R-04): the sharded sidecar union is authoritative for peers,
# so one read per sweep tick is cached here instead of one read per member.
_CROSS_PROC_LOCK = threading.RLock()
_CROSS_PROC_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}
CROSS_PROC_CACHE_TTL_S = 2.0
#: Bus directory of the partition currently being swept (its sidecar shards live beside it).
_SIDECAR_DIR: contextvars.ContextVar[str] = contextvars.ContextVar("hermes_swarm_watchdog_sidecar_dir", default="")


def sidecar_dir_set(path: str) -> contextvars.Token:
    return _SIDECAR_DIR.set(str(path or ""))


def sidecar_dir_reset(token: contextvars.Token) -> None:
    with contextlib.suppress(Exception):
        _SIDECAR_DIR.reset(token)


def sidecar_dir_get() -> str:
    return str(_SIDECAR_DIR.get() or "")


def cross_proc_cache_get(key: str, *, ttl_s: float = CROSS_PROC_CACHE_TTL_S) -> tuple[bool, dict[str, Any] | None]:
    """Return ``(hit, value)`` for a cached cross-process liveness union."""
    k = str(key or "")
    now_m = time.monotonic()
    with _CROSS_PROC_LOCK:
        rec = _CROSS_PROC_CACHE.get(k)
        if rec is not None and (now_m - rec[0]) <= max(0.0, float(ttl_s)):
            return True, rec[1]
    return False, None


def cross_proc_cache_put(key: str, value: dict[str, Any] | None) -> None:
    k = str(key or "")
    with _CROSS_PROC_LOCK:
        if len(_CROSS_PROC_CACHE) > 128:
            _CROSS_PROC_CACHE.clear()
        _CROSS_PROC_CACHE[k] = (time.monotonic(), value)


def reset_cross_process_cache() -> None:
    with _CROSS_PROC_LOCK:
        _CROSS_PROC_CACHE.clear()


def sweep_lock_acquire(*, token: str = "", stale_after_s: float = 0.0) -> str:
    """Acquire the single-sweep lock; reclaim it when a previous sweep is provably wedged.

    Returns a non-empty owner token on success. A wedged sweep (still holding the lock
    long past its monotonic budget) must never stop self-healing silently, so the lock is
    reclaimed once it exceeds ``stale_after_s``; the stale holder's later release is a
    no-op because it no longer matches the recorded owner.
    """
    global _SWEEP_LOCK_OWNER, _SWEEP_LOCK_TS
    tok = str(token or f"{os.getpid()}:{threading.get_ident()}:{int(time.monotonic() * 1000)}")
    if _SWEEP_LOCK.acquire(blocking=False):
        with _STATE_LOCK:
            _SWEEP_LOCK_OWNER = tok
            _SWEEP_LOCK_TS = time.monotonic()
        return tok
    limit = float(stale_after_s or 0.0)
    with _STATE_LOCK:
        held_s = (time.monotonic() - _SWEEP_LOCK_TS) if _SWEEP_LOCK_TS > 0.0 else 0.0
        holder = _SWEEP_LOCK_OWNER
    if limit <= 0.0 or held_s <= limit or not holder or holder == tok:
        return ""
    with _STATE_LOCK:
        _SWEEP_LOCK_OWNER = ""
        _SWEEP_LOCK_TS = 0.0
        _STATS["stale_lock_reclaims"] = int(_STATS.get("stale_lock_reclaims") or 0) + 1
    with contextlib.suppress(RuntimeError):
        _SWEEP_LOCK.release()
    _log.warning("watchdog reclaimed a stale sweep lock held %.1fs by %s", held_s, holder)
    if not _SWEEP_LOCK.acquire(blocking=False):
        return ""
    with _STATE_LOCK:
        _SWEEP_LOCK_OWNER = tok
        _SWEEP_LOCK_TS = time.monotonic()
    return tok


def sweep_lock_release(token: str) -> None:
    """Release the sweep lock only if ``token`` still owns it (see ``sweep_lock_acquire``)."""
    global _SWEEP_LOCK_OWNER, _SWEEP_LOCK_TS
    with _STATE_LOCK:
        if not token or _SWEEP_LOCK_OWNER != token:
            return
        _SWEEP_LOCK_OWNER = ""
        _SWEEP_LOCK_TS = 0.0
    with contextlib.suppress(RuntimeError):
        _SWEEP_LOCK.release()


def loop_note_iteration() -> None:
    """Record loop progress for the watchdog-of-the-watchdog staleness check."""
    with _STATE_LOCK:
        _STATS["last_iter_mono"] = time.monotonic()
        _STATS["iterations"] = int(_STATS.get("iterations") or 0) + 1


def loop_note_error(exc: BaseException) -> int:
    """Record one loop failure and return the consecutive-error count."""
    with _STATE_LOCK:
        _STATS["error_count"] = int(_STATS.get("error_count") or 0) + 1
        _STATS["consecutive_errors"] = int(_STATS.get("consecutive_errors") or 0) + 1
        _STATS["last_error"] = f"{type(exc).__name__}: {exc}"[:400]
        return int(_STATS["consecutive_errors"])


def loop_note_recovered() -> None:
    with _STATE_LOCK:
        _STATS["consecutive_errors"] = 0


def sweep_cursor_get(db_key: str = "") -> tuple[float, float, str] | None:
    with _STATE_LOCK:
        return _SWEEP_CURSORS.get(str(db_key or ""))


def sweep_cursor_set(db_key: str, key: tuple[float, float, str] | None) -> None:
    with _STATE_LOCK:
        if key is None:
            _SWEEP_CURSORS.pop(str(db_key or ""), None)
            return
        if len(_SWEEP_CURSORS) > 256:
            _SWEEP_CURSORS.clear()
        _SWEEP_CURSORS[str(db_key or "")] = key


def stall_age_s(
    scope_id: str,
    member_id: str,
    now_ts: float,
    wall_ts: Any,
    *,
    allow_mono: bool = True,
    future_eps_s: float = FUTURE_SKEW_EPS_S,
    future_is_fresh: bool = False,
) -> float:
    """Seconds since a member's last observed heartbeat, robust to wall-clock steps.

    ``allow_mono`` (the live daemon path) anchors the age to a monotonic observation:
    ``age = age_at_observation + monotonic_since_observation``, re-anchored whenever the
    stored wall stamp changes. A forward wall step therefore cannot make a *live* member
    look stale -- which would recover it as a zombie and release its live path leases --
    and a backward step cannot make a *hung* member look fresh -- which would silence S1.

    Without ``allow_mono`` (an explicitly injected clock: tests, replay) the wall
    arithmetic is used verbatim, except that a stamp dated more than ``future_eps_s`` in
    the future is reported as stale: a timestamp from an epoch ahead of ours cannot prove
    liveness, and before the fix a +600s stamp silenced zombie recovery for 600s.

    ``future_is_fresh`` flips that rule for *activity* stamps (scope/message/artifact
    timestamps), where a future value must never be read as "abandoned": it means recent.
    """
    try:
        wt = float(wall_ts or 0.0)
    except (TypeError, ValueError):
        return float("inf")
    if wt <= 0.0:
        return float("inf")
    now_wall = float(now_ts)
    eps = max(0.0, float(future_eps_s))
    if not allow_mono:
        age = now_wall - wt
        if age < -eps:
            return 0.0 if future_is_fresh else float("inf")
        return max(0.0, age)
    mono = time.monotonic()
    key = (str(scope_id or ""), str(member_id or ""))
    with _HEARTBEAT_LOCK:
        rec = _HEARTBEAT_ANCHORS.get(key)
        if rec is not None and abs(rec[2] - wt) <= 1e-9:
            _HEARTBEAT_ANCHORS.move_to_end(key)
            return max(0.0, rec[0] + (mono - rec[1]))
        base = now_wall - wt
        if base < -eps:
            _HEARTBEAT_ANCHORS.pop(key, None)
            return 0.0 if future_is_fresh else float("inf")
        _HEARTBEAT_ANCHORS[key] = (max(0.0, base), mono, wt)
        _HEARTBEAT_ANCHORS.move_to_end(key)
        while len(_HEARTBEAT_ANCHORS) > _ANCHOR_MAX:
            _HEARTBEAT_ANCHORS.popitem(last=False)
        return max(0.0, base)


def reset_heartbeat_anchors() -> None:
    """Drop monotonic heartbeat anchors (tests only)."""
    with _HEARTBEAT_LOCK:
        _HEARTBEAT_ANCHORS.clear()


def sweep_budget_s(ctx: Any = None) -> float:
    """Resolve the global per-pass sweep time budget (must fit inside one poll interval)."""
    return max(0.25, float(_stall_threshold("sweep_budget_s", "SWEEP_BUDGET_S", ctx)))


def sweep_deadline(ctx: Any = None, budget_s: float | None = None) -> float:
    """Monotonic deadline for one bounded sweep pass."""
    return time.monotonic() + float(budget_s if budget_s is not None else sweep_budget_s(ctx))


def sweep_budget_exhausted(deadline: float) -> bool:
    return bool(deadline > 0.0 and time.monotonic() >= deadline)


def sweep_note(truncated: bool, cursor: tuple[float, float, str] | None, scopes: int) -> None:
    with _STATE_LOCK:
        _STATS["sweep_truncated"] = bool(truncated)
        _STATS["sweep_cursor"] = cursor
        _STATS["sweep_scopes"] = int(scopes)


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
            # Preserve unrelated watchdog markers (root_ever_seen_ts, workspace_missing,
            # frozen_notified, campaign_epoch, boot_recovery_prompt, paused_msg_id) across rollover.
            st["epoch"] = tok
            st["targets"] = {}
            st["muted"] = bool(st.get("muted"))
        targets = dict(st.get("targets") or {})
        targets[str(target)] = dict(data)
        st["targets"] = targets
        wd_set(conn, scope_id, st)
    except Exception as exc:
        _log.debug("watchdog state persist skipped (%s): %s", scope_id, exc)


def merge_sync_wait_lease(scopes: list[dict[str, Any]], active: bool, reason: str) -> tuple[bool, list[str], str]:
    """Wave 30.1A: a synchronous ``hive_scope(wait=True)`` launch also holds the advisory lease active."""
    mod = next(
        (
            m
            for m in list(sys.modules.values())
            if str(getattr(m, "__name__", "")).endswith("_runner.sync_baton")
        ),
        None,
    )
    fn = getattr(mod, "active_sync_waits", None) if mod is not None else None
    waits: list[str] = []
    if callable(fn):
        with contextlib.suppress(Exception):
            waits = [str(x) for x in (fn() or [])]
    if waits:
        active = True
        reason = (reason + "; " if reason else "") + f"sync wait=True in flight ({len(waits)})"
    return active, waits, reason
