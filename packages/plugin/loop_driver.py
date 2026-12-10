"""Execution engine, PersistentRunner & outer loop driver for hermes-swarm v12.0."""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import hashlib
import importlib
import inspect
import itertools
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
import weakref
from typing import Any

from . import bus as _bus
from . import event_hub as _event_hub
from . import path_utils as _path_utils
from . import policies as _policies
try:
    from . import playbooks as _playbooks
except ImportError:  # pragma: no cover
    _playbooks = None  # type: ignore[assignment]
from .policies import (
    CANONICAL_ROLES,
    ROLE_ALIASES,
    ROLE_PROFILES,
    EffectiveWritePolicy,
    RoleProfile,
    disallowed_parent_mcp_toolsets,
    get_role_profile,
    intersect_toolsets,
    is_coordinator_role,
    is_leaf_role,
    normalize_avatar_role,
    resolve_child_toolsets,
    resolve_effective_write_policy,
    resolve_role_profile,
)

logger = logging.getLogger(__name__)

WORK_PACKET_MAX_CHARS = 131072  # preserve huge full-repo specs without truncation
SCOPE_DIGEST_MAX_CHARS = 8000
MIN_WAKE_COOLDOWN_S = 1.0
MAX_PAIR_BOUNCES = 6
MAX_WAKES_PER_MEMBER = 80
MAX_ACTIVE_WORKERS = 16
MAX_TREE_ACTIVE_WORKERS = 24

SubagentLaunchRequest: Any = None
SubagentLifecycleError: Any = RuntimeError


def _resolve_dynamic_attr(module_path: str, attr: str) -> Any:
    """Resolve an attribute from sys.modules or importlib without caching ImportError."""
    mod = sys.modules.get(module_path)
    if mod is None:
        try:
            mod = importlib.import_module(module_path)
        except Exception:
            return None
    return getattr(mod, attr, None)


def _subagent_lifecycle_attr(name: str) -> Any:
    return _resolve_dynamic_attr("agent.subagent_lifecycle", name)


def _get_active_subagent_parent() -> Any:
    fn = _subagent_lifecycle_attr("get_active_subagent_parent")
    if callable(fn):
        return fn()
    return None


@contextlib.contextmanager
def _bind_subagent_parent(parent: Any):
    fn = _subagent_lifecycle_attr("bind_subagent_parent")
    if callable(fn):
        with fn(parent):
            yield
        return
    yield


@contextlib.contextmanager
def _suppress_post_tool_call_hook(suppress: bool = True):
    fn = _resolve_dynamic_attr("tools.calls", "suppress_post_tool_call_hook")
    if callable(fn):
        with fn(suppress):
            yield
        return
    yield

# Heavy Hermes runtime imports (run_agent, persistence_assembly, agent.subagents.*)
# MUST stay lazy inside helpers so importing loop_driver.py never triggers circular
# plugin loading or >10s startup timeouts.
_PoolCls: Any = None
_OWNER_NOTICE_LOCK = threading.Lock()
_RECENT_OWNER_NOTICES: dict[tuple[str, int], float] = {}
_WAIT_TIMEOUT_LOCK = threading.Lock()
_CONSECUTIVE_WAIT_TIMEOUTS: dict[tuple[str, str], int] = {}
_CHILD_BUILD_LOCK = threading.Lock()
_RETIRE_TIMERS_LOCK = threading.Lock()
_RETIRE_TIMERS: dict[tuple[str, str], tuple[int, threading.Timer]] = {}
_SCOPE_DB_PATHS_LOCK = threading.Lock()
_SCOPE_DB_PATHS: dict[str, str] = {}


def _remember_scope_db_path(scope_id: str, db_path: str, *, root_swarm_id: str = "") -> None:
    path_s = str(db_path or "").strip()
    if not path_s or path_s in (":memory:", "file::memory:") or path_s.startswith("file:"):
        return
    with _SCOPE_DB_PATHS_LOCK:
        for key in (scope_id, root_swarm_id):
            k = str(key or "").strip()
            if k:
                _SCOPE_DB_PATHS[k] = path_s
        while len(_SCOPE_DB_PATHS) > 512:
            oldest = next(iter(_SCOPE_DB_PATHS))
            _SCOPE_DB_PATHS.pop(oldest, None)


def _db_for_scope_or_conn(
    conn: Any = None,
    *,
    scope_id: str = "",
    root_swarm_id: str = "",
    session_id: str = "",
) -> str:
    """Resolve the active DB file path for a conn, scope_id, root_swarm_id, or session_id."""
    if conn is not None:
        conn_path_fn = getattr(_bus, "_conn_db_path", None)
        if callable(conn_path_fn):
            with contextlib.suppress(Exception):
                raw_p = str(conn_path_fn(conn) or "").strip()
                if raw_p and raw_p not in (":memory:", "file::memory:") and not raw_p.startswith("file:"):
                    _remember_scope_db_path(scope_id, raw_p, root_swarm_id=root_swarm_id)
                    return raw_p
    with _SCOPE_DB_PATHS_LOCK:
        for key in (scope_id, root_swarm_id):
            k = str(key or "").strip()
            if k and k in _SCOPE_DB_PATHS:
                return _SCOPE_DB_PATHS[k]
    lineage_fn = getattr(_bus, "lineage_resolve", None)
    if callable(lineage_fn) and (session_id or scope_id or root_swarm_id):
        with contextlib.suppress(Exception):
            route = lineage_fn(session_id=str(session_id or ""), scope_id=str(scope_id or root_swarm_id or ""))
            if isinstance(route, dict) and route.get("db_path"):
                rp = str(route["db_path"])
                _remember_scope_db_path(scope_id, rp, root_swarm_id=root_swarm_id)
                return rp
    return str(_bus.db_path())


def _is_partition_db_path(db_file: str) -> bool:
    s = str(db_file or "").strip().replace("\\", "/")
    return bool(s and s.endswith("/swarm.db") and "/sessions/" in s)


def _connect_for_scope(db_file: str) -> tuple[Any, bool]:
    """Open connection to db_file; partitioned DBs use pooled=False and return (conn, True)."""
    unpooled = _is_partition_db_path(db_file)
    if unpooled:
        try:
            if "pooled" in inspect.signature(_bus.connect).parameters:
                return _bus.connect(db_file, pooled=False), True
        except Exception:
            pass
    return _bus.connect(db_file), False


def _partition_owner_for_conn(conn: Any, scope: dict[str, Any] | None = None, scope_id: str = "") -> str:
    """Return root_owner_session ONLY when conn lives in a per-owner partition DB, else ''."""
    if conn is None:
        return ""
    part_fn = getattr(_bus, "_partition_context_for_conn", None)
    if not callable(part_fn) or part_fn(conn) is None:
        return ""
    sc = dict(scope or {})
    root_id = str(sc.get("root_swarm_id") or scope_id or sc.get("scope_id") or "").strip()
    if root_id:
        root_sc = _bus.scope_get(conn, root_id)
        if isinstance(root_sc, dict) and root_sc.get("owner_session"):
            return str(root_sc["owner_session"]).strip()
    own = str(sc.get("owner_session") or "").strip()
    if own and not sc.get("parent_scope_id"):
        return own
    lineage_fn = getattr(_bus, "lineage_resolve", None)
    if callable(lineage_fn) and (root_id or scope_id):
        with contextlib.suppress(Exception):
            route = lineage_fn(scope_id=root_id or scope_id)
            if isinstance(route, dict) and route.get("root_owner_session"):
                return str(route["root_owner_session"]).strip()
    return own


def _event_owner_for_scope(conn: Any, scope: dict[str, Any] | None = None, scope_id: str = "") -> str:
    """Best-effort root owner session for EventHub metadata across partitioned and single-DB modes."""
    part_own = _partition_owner_for_conn(conn, scope, scope_id)
    if part_own:
        return part_own
    sc = dict(scope or {})
    root_id = str(sc.get("root_swarm_id") or scope_id or sc.get("scope_id") or "").strip()
    if conn is not None and root_id:
        with contextlib.suppress(Exception):
            root_sc = _bus.scope_get(conn, root_id)
            if isinstance(root_sc, dict) and root_sc.get("owner_session"):
                return str(root_sc["owner_session"]).strip()
    return str(sc.get("owner_session") or "").strip()


def _unpack_msg_ref(res: Any) -> tuple[int, int]:
    """Normalize a bus.post_msg return value (int, MsgRef, or dict) into (db_id, board_seq)."""
    if isinstance(res, dict):
        mid = int(res.get("id") or res.get("message_id") or 0)
        bseq = int(res.get("board_seq") or mid)
        return mid, bseq
    mid = int(res or 0)
    bseq = int(getattr(res, "board_seq", 0) or mid)
    return mid, bseq


def _board_seq_for(conn: Any, msg_id: int) -> int:
    if not msg_id:
        return 0
    fn = getattr(_bus, "board_seq_for_msg", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            val = int(fn(conn, int(msg_id)) or 0)
            if val > 0:
                return val
    try:
        row = conn.execute(
            "SELECT COALESCE(NULLIF(board_seq, 0), id) AS bseq FROM messages WHERE id = ?",
            (int(msg_id),),
        ).fetchone()
        if row is not None:
            return int(row["bseq"] or msg_id)
    except Exception:
        pass
    return int(msg_id)


def _root_board_head(conn: Any, root_swarm_id: str, scope_id: str, raw_fallback: int = 0) -> int:
    fn = getattr(_bus, "board_head_seq", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            val = int(fn(conn, root_swarm_id or scope_id) or 0)
            if val > 0:
                return val
    try:
        row = conn.execute(
            "SELECT COALESCE(MAX(NULLIF(board_seq, 0)), 0) AS bhead FROM messages WHERE root_swarm_id = ?",
            (root_swarm_id or scope_id,),
        ).fetchone()
        if row is not None and int(row["bhead"] or 0) > 0:
            return int(row["bhead"])
    except Exception:
        pass
    return int(raw_fallback)


def _get_pool_cls() -> Any:
    global _PoolCls
    if _PoolCls is None:
        try:
            from agent.daemon_pool import DaemonThreadPoolExecutor
            _PoolCls = DaemonThreadPoolExecutor
        except ImportError:  # pragma: no cover
            from concurrent.futures import ThreadPoolExecutor
            _PoolCls = ThreadPoolExecutor
    return _PoolCls


def _lazy_hermes_attr(module_path: str, attr: str) -> Any:
    try:
        mod = __import__(module_path, fromlist=[attr])
        return getattr(mod, attr, None)
    except Exception:
        return None

_ROOT_OWNERS_LOCK = threading.Lock()
_ROOT_OWNERS: dict[str, Any] = {}

_EXECUTOR_LOCK = threading.Lock()
_PLUGIN_EXECUTOR: Any = None
_SHUTTING_DOWN = False

_RUNNERS_LOCK = threading.Lock()
_ACTIVE_RUNNERS: dict[tuple[str, str], dict[str, Any]] = {}
_IN_FLIGHT_STEERS: dict[tuple[str, str], set[int]] = {}
# Steer text per ticket so a steer accepted right before turn end can be redelivered after park.
_IN_FLIGHT_STEER_TEXTS: dict[tuple[str, str], dict[int, str]] = {}
# (root_swarm_id, ctx) remembered per live runner key for missed-steer redelivery wakes.
_STEER_REDELIVERY_CTX: dict[tuple[str, str], tuple[str, Any]] = {}
_REDELIVERY_TIMERS: dict[tuple[str, str], threading.Timer] = {}
# Synthetic wake tickets are negative so they never advance message-id based wake cursors.
_SYN_TICKET_SEQ = itertools.count(1)
MISSED_STEER_REDELIVERY_DELAY_S = 1.2
EXIT_RACE_RETRY_DELAY_S = 1.5
_QUEUED_WAKES: dict[tuple[str, str], int] = {}
_QUEUED_WAKE_TEXTS: dict[tuple[str, str], list[str]] = {}
_INTENTIONAL_CANCELS: dict[tuple[str, str], str] = {}
_WAKE_TOKEN_SEQ = itertools.count(1)
WAKE_COALESCE_WINDOW_S = 3.0
_RECENT_WAKE_DISPATCH: dict[tuple[str, str], dict[str, Any]] = {}
_GENERIC_RESUME_TEXTS = {
    "",
    "continue",
    "continue your work.",
    "continue your step.",
    "resume",
    "resuming pending task after gateway restart.",
}
_PLUGIN_EXECUTOR_CAP = 32


class _DynamicSemaphore:
    """Thread-safe semaphore whose concurrency cap can adjust dynamically (0 = unlimited)."""

    def __init__(self, default_cap: int = 8) -> None:
        self._cond = threading.Condition()
        self._in_use = 0
        self._default_cap = max(0, int(default_cap))

    def active_count(self) -> int:
        with self._cond:
            return self._in_use

    def acquire(self, cap: int | None = None) -> None:
        raw_cap = self._default_cap if cap is None else int(cap)
        limit = max(0, raw_cap)
        with self._cond:
            if limit > 0:
                while self._in_use >= limit:
                    self._cond.wait(timeout=0.5)
                    if _SHUTTING_DOWN:
                        break
            self._in_use += 1

    def release(self) -> None:
        with self._cond:
            if self._in_use > 0:
                self._in_use -= 1
            self._cond.notify_all()


def _read_config_value(ctx: Any, *keys: str, default: Any = None) -> Any:
    for key in keys:
        if ctx is not None and hasattr(ctx, "get_config"):
            with contextlib.suppress(Exception):
                val = ctx.get_config(key, None)
                if val is not None:
                    return val
    with contextlib.suppress(Exception):
        pkg = sys.modules.get(__package__) if __package__ else None
        if pkg is None:
            pkg = sys.modules.get("hermes_swarm") or sys.modules.get("packages.plugin")
        cfg_fn = getattr(pkg, "get_runtime_config", None) if pkg is not None else None
        if callable(cfg_fn):
            rcfg = cfg_fn() or {}
            if isinstance(rcfg, dict):
                for key in keys:
                    if key in rcfg and rcfg[key] is not None:
                        return rcfg[key]
    return default


def _max_concurrent_children_cap(ctx: Any = None) -> int:
    raw = _read_config_value(ctx, "max_concurrent_children", default=None)
    return _path_utils.clamp_nonneg_int(raw, 8, allow_zero_unlimited=True)


def _max_tree_active_workers_cap(ctx: Any = None) -> int:
    raw = _read_config_value(ctx, "max_tree_active_workers", "tree_cap", default=None)
    return _path_utils.clamp_nonneg_int(raw, 0, allow_zero_unlimited=True)


def _max_scope_active_workers_cap(ctx: Any = None) -> int:
    raw = _read_config_value(ctx, "max_scope_active_workers", "max_active_workers", default=None)
    return _path_utils.clamp_nonneg_int(raw, 0, allow_zero_unlimited=True)


def _max_wakes_per_member_cap(ctx: Any = None) -> int:
    raw = _read_config_value(ctx, "max_wakes_per_member", default=None)
    if raw is not None:
        return _path_utils.clamp_nonneg_int(raw, 0, allow_zero_unlimited=True)
    return _path_utils.clamp_nonneg_int(MAX_WAKES_PER_MEMBER, 0, allow_zero_unlimited=True)


def _max_pair_bounces_cap(ctx: Any = None) -> int:
    raw = _read_config_value(ctx, "max_pair_bounces", default=None)
    if raw is not None:
        return _path_utils.clamp_nonneg_int(raw, 0, allow_zero_unlimited=True)
    return _path_utils.clamp_nonneg_int(MAX_PAIR_BOUNCES, 0, allow_zero_unlimited=True)


def set_wake_limits(
    *,
    max_wakes_per_member: int | None = None,
    max_pair_bounces: int | None = None,
) -> None:
    """Update runtime wake & bounce limits from plugin config (0 = unlimited)."""
    global MAX_WAKES_PER_MEMBER, MAX_PAIR_BOUNCES
    if max_wakes_per_member is not None:
        MAX_WAKES_PER_MEMBER = _path_utils.clamp_nonneg_int(
            max_wakes_per_member, MAX_WAKES_PER_MEMBER, allow_zero_unlimited=True
        )
    if max_pair_bounces is not None:
        MAX_PAIR_BOUNCES = _path_utils.clamp_nonneg_int(
            max_pair_bounces, MAX_PAIR_BOUNCES, allow_zero_unlimited=True
        )


_AIMD_LOCK = threading.Lock()
_AIMD_STATE: dict[str, Any] = {
    "limit": 0,
    "cooldown_until": 0.0,
    "consecutive_429": 0,
    "consecutive_ok": 0,
}


def note_rate_limit_backoff(ctx: Any = None, *, retry_after_s: float = 0.0) -> dict[str, Any]:
    """Apply multiplicative AIMD decrease & brief cooldown on 429/quota rate-limit errors."""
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
            delay = min(30.0, 1.0 * (2 ** min(4, c429 - 1)))
        _AIMD_STATE["limit"] = new_lim
        _AIMD_STATE["consecutive_429"] = c429
        _AIMD_STATE["consecutive_ok"] = 0
        _AIMD_STATE["cooldown_until"] = max(
            float(_AIMD_STATE["cooldown_until"] or 0.0),
            time.monotonic() + max(0.25, delay),
        )
        return dict(_AIMD_STATE)


def note_request_success(ctx: Any = None) -> dict[str, Any]:
    """Apply additive AIMD recovery after clean worker completions."""
    base_cap = _max_concurrent_children_cap(ctx)
    with _AIMD_LOCK:
        _AIMD_STATE["consecutive_429"] = 0
        cur_lim = int(_AIMD_STATE["limit"] or 0)
        if cur_lim <= 0:
            return dict(_AIMD_STATE)
        ok_n = int(_AIMD_STATE["consecutive_ok"] or 0) + 1
        if ok_n >= 2:
            ok_n = 0
            cur_lim += 1
            if base_cap > 0 and cur_lim >= base_cap:
                cur_lim = 0
            elif base_cap == 0 and cur_lim >= 64:
                cur_lim = 0
        _AIMD_STATE["limit"] = cur_lim
        _AIMD_STATE["consecutive_ok"] = ok_n
        if cur_lim == 0:
            _AIMD_STATE["cooldown_until"] = 0.0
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


_LEAF_CONCURRENCY_SEM = _DynamicSemaphore(8)
_GLOBAL_CONCURRENCY_SEM = _DynamicSemaphore(0)
_SCOPE_SEMAPHORES_LOCK = threading.Lock()
_SCOPE_SEMAPHORES: dict[str, _DynamicSemaphore] = {}

_PAIR_BOUNCE_LOCK = threading.Lock()
_PAIR_BOUNCES: dict[tuple[str, frozenset[str]], dict[str, Any]] = {}
_COORD_WAKE_LOCK = threading.Lock()
_RECENT_COORD_WAKES: dict[tuple[str, str, str], dict[str, Any]] = {}
COORD_WAKE_COALESCE_WINDOW_S = 30.0
_BOARD_EVENT_COND = threading.Condition()
_COOLDOWN_LOCK = threading.Lock()
_COOLDOWN_TIMERS: dict[tuple[str, str], threading.Timer] = {}


def _cancel_cooldown_timer(scope_id: str, child_session: str) -> None:
    key = (str(scope_id or ""), str(child_session or ""))
    with _COOLDOWN_LOCK:
        tm = _COOLDOWN_TIMERS.pop(key, None)
    if tm is not None:
        with contextlib.suppress(Exception):
            tm.cancel()


def _cancel_scope_cooldown_timers(scope_id: str) -> None:
    sid = str(scope_id or "")
    with _COOLDOWN_LOCK:
        keys = [k for k in _COOLDOWN_TIMERS if k[0] == sid]
        timers = [_COOLDOWN_TIMERS.pop(k, None) for k in keys]
    for tm in timers:
        if tm is not None:
            with contextlib.suppress(Exception):
                tm.cancel()


def _cancel_all_cooldown_timers() -> None:
    with _COOLDOWN_LOCK:
        timers = list(_COOLDOWN_TIMERS.values())
        _COOLDOWN_TIMERS.clear()
    for tm in timers:
        if tm is not None:
            with contextlib.suppress(Exception):
                tm.cancel()


def _cancel_retire_timer(scope_id: str, child_session: str) -> None:
    key = (str(scope_id or ""), str(child_session or ""))
    with _RETIRE_TIMERS_LOCK:
        pair = _RETIRE_TIMERS.pop(key, None)
    if pair is not None and pair[1] is not None:
        with contextlib.suppress(Exception):
            pair[1].cancel()


def _cancel_scope_retire_timers(scope_id: str) -> None:
    sid = str(scope_id or "")
    with _RETIRE_TIMERS_LOCK:
        keys = [k for k in _RETIRE_TIMERS if k[0] == sid]
        pairs = [_RETIRE_TIMERS.pop(k, None) for k in keys]
    for pair in pairs:
        if pair is not None and pair[1] is not None:
            with contextlib.suppress(Exception):
                pair[1].cancel()


def _cancel_all_retire_timers() -> None:
    with _RETIRE_TIMERS_LOCK:
        pairs = list(_RETIRE_TIMERS.values())
        _RETIRE_TIMERS.clear()
    for pair in pairs:
        if pair is not None and pair[1] is not None:
            with contextlib.suppress(Exception):
                pair[1].cancel()


def _schedule_retire_grace_cancel(scope_id: str, child_session: str, reason: str = "retired", delay_s: float = 3.0) -> None:
    """Allow a post-submit closing turn to drain cleanly before falling back to hard interrupt."""
    key = (str(scope_id or ""), str(child_session or ""))
    with _RUNNERS_LOCK:
        rec = _ACTIVE_RUNNERS.get(key)
        tok = int(rec.get("run_token") or 0) if rec else 0
    if not tok:
        return
    _cancel_retire_timer(scope_id, child_session)

    def _fire() -> None:
        with _RETIRE_TIMERS_LOCK:
            cur_pair = _RETIRE_TIMERS.get(key)
            if cur_pair and cur_pair[0] == tok:
                _RETIRE_TIMERS.pop(key, None)
        if _SHUTTING_DOWN:
            return
        with _RUNNERS_LOCK:
            cur_rec = _ACTIVE_RUNNERS.get(key)
            still_same = bool(cur_rec and cur_rec.get("run_token") == tok and not cur_rec.get("exiting"))
        if still_same:
            cancel_active_runner(scope_id, child_session, reason=reason)

    tm = threading.Timer(max(0.1, float(delay_s or 3.0)), _fire)
    tm.daemon = True
    with _RETIRE_TIMERS_LOCK:
        _RETIRE_TIMERS[key] = (tok, tm)
    tm.start()


def _db_write(conn: Any, op: Any) -> Any:
    """Execute a SQLite write through bus._run_immediate when available."""
    runner = getattr(_bus, "_run_immediate", None)
    if callable(runner):
        return runner(conn, op)
    res = op()
    conn.commit()
    return res


def _publish_lifecycle_event(
    event_type: str,
    root_swarm_id: str,
    scope_id: str,
    session_id: str = "",
    payload: dict[str, Any] | None = None,
    *,
    root_owner_session: str = "",
) -> None:
    with contextlib.suppress(Exception):
        pub_kw: dict[str, Any] = {
            "root_swarm_id": str(root_swarm_id or scope_id or ""),
            "scope_id": str(scope_id or ""),
            "session_id": str(session_id or ""),
            "payload": payload or {},
        }
        if root_owner_session:
            with contextlib.suppress(Exception):
                if "root_owner_session" in inspect.signature(_event_hub.EVENT_HUB.publish).parameters:
                    pub_kw["root_owner_session"] = str(root_owner_session)
        _event_hub.EVENT_HUB.publish(event_type, **pub_kw)


def _tool_verb(tool_name: str) -> str:
    """Return a clean short verb category for UI tool cards."""
    low = (tool_name or "").strip().lower()
    if low in ("terminal", "shell", "bash", "exec", "run_command", "process", "process_manage"):
        return "Terminal"
    if low in ("read_file", "view_file", "cat", "head"):
        return "Read"
    if low in ("patch", "edit_file", "replace_file_content", "multi_replace_file_content"):
        return "Patch"
    if low in ("write_file", "create_file"):
        return "Write"
    if low in ("search_files", "find_by_name", "grep_search", "grep", "glob", "web_search", "search_web", "web_extract"):
        return "Search"
    if low.startswith("browser") or "playwright" in low:
        return "Browser"
    if low.startswith("vision") or "image" in low:
        return "Vision"
    if low.startswith("hive_"):
        return "Hive"
    if low in ("execute_code", "python"):
        return "Python"
    if low in ("skill_view", "skills_list", "skill_manage"):
        return "Skill"
    if low == "delegate_task":
        return "Delegate"
    return (tool_name or "").strip() or "Tool"


def _tool_preview_str(tool_name: str, preview: Any, args: Any) -> str:
    if preview:
        return str(preview)[:512]
    if isinstance(args, dict):
        for k in ("path", "file_path", "target_file", "Path", "TargetFile", "command", "CommandLine", "query", "pattern", "to", "name"):
            v = args.get(k)
            if v:
                return str(v)[:512]
    return ""


def _tool_emoji(tool_name: str) -> str:
    try:
        from agent.display import get_tool_emoji

        em = str(get_tool_emoji(tool_name or "") or "").strip()
        if em:
            return em
    except Exception:
        pass
    low = (tool_name or "").lower()
    if any(k in low for k in ("read", "view", "search", "grep", "find")):
        return "🔍"
    if any(k in low for k in ("write", "edit", "patch", "replace")):
        return "✏️"
    if any(k in low for k in ("term", "exec", "shell", "cmd")):
        return "⚡"
    if low.startswith("hive_"):
        return "🐝"
    return "🔧"


_LIVE_TOUCH_MIN_INTERVAL_S = 1.5
_GEN_WRITE_TOOLS = frozenset(
    {"write_file", "edit_file", "multi_edit", "apply_patch", "patch", "str_replace", "create_file", "notebook_edit"}
)
_GEN_RUN_TOOLS = frozenset({"terminal", "bash", "execute_code", "process", "process_manage", "run_command"})


def _plugin_pkg_attr(name: str) -> Any:
    """Resolve an attribute from the loaded plugin package (__init__) without importing it."""
    for mod_name in (__package__ or "", "hermes_swarm", "packages.plugin", "plugin"):
        if not mod_name:
            continue
        pkg = sys.modules.get(mod_name)
        fn = getattr(pkg, name, None) if pkg is not None else None
        if fn is not None:
            return fn
    return None


def _classify_generating_tool(tool_name: str) -> tuple[str, str, str]:
    """Map a tool whose arguments are still streaming to (activity_kind, label, detail)."""
    t_name = str(tool_name or "").strip()
    classify = _plugin_pkg_attr("classify_tool_activity")
    if callable(classify) and t_name != "tool_call":
        with contextlib.suppress(Exception):
            res = classify(t_name, None)
            if isinstance(res, (tuple, list)) and len(res) >= 3 and res[0]:
                kind = str(res[0])
                if kind in ("reading", "searching", "running", "waiting_tool"):
                    # Arguments are still being drafted; the tool itself has not started yet.
                    return kind, f"Preparing {t_name}", str(res[2] or "")
                return kind, str(res[1] or f"Drafting {t_name}"), str(res[2] or "")
    low = t_name.lower()
    if low == "tool_call":
        return "thinking", "Preparing tool call", ""
    if low.startswith("hive_"):
        return "coordinating", f"Drafting {t_name}", ""
    if low in _GEN_WRITE_TOOLS:
        return "writing", f"Drafting {t_name}", ""
    if low in _GEN_RUN_TOOLS or low.startswith("browser"):
        return "running", f"Preparing {t_name}", ""
    return "thinking", f"Preparing {t_name}" if t_name else "Preparing tool call", ""


def _touch_member_live_activity(
    canon_sid: str,
    *,
    scope_id: str = "",
    activity_kind: str,
    label: str = "",
    detail: str = "",
    tool: str = "",
    throttle: dict[str, float] | None = None,
) -> None:
    """Best-effort live activity heartbeat via the plugin hook layer (throttled for chunk streams)."""
    if not canon_sid:
        return
    if throttle is not None:
        now_m = time.monotonic()
        if now_m - float(throttle.get("ts") or 0.0) < _LIVE_TOUCH_MIN_INTERVAL_S:
            return
        throttle["ts"] = now_m
    touch = _plugin_pkg_attr("touch_live_activity")
    if not callable(touch):
        return
    with contextlib.suppress(Exception):
        touch(
            canon_sid,
            activity_kind=activity_kind,
            label=label,
            detail=detail,
            tool=tool,
            scope_id=scope_id,
        )


def _attach_child_stream_callbacks(
    child: Any,
    root_swarm_id: str,
    scope_id: str,
    canon_sid: str,
) -> None:
    """Wrap ONLY this swarm child's live streaming/reasoning/tool callbacks for LIVE_MEMBER_STREAM & EVENT_HUB."""
    if child is None or not canon_sid or getattr(child, "_hsw_stream_wrapped", False):
        return
    try:
        setattr(child, "_hsw_stream_wrapped", True)
    except Exception:
        return

    tid_lock = threading.Lock()
    active_tids: dict[str, list[str]] = {}
    pending_syn_tids: dict[str, list[str]] = {}
    comp_tids: dict[str, list[str]] = {}
    tid_seq = itertools.count(1)
    streamed_reasoning = {"seen": False}
    live_touch = {"ts": 0.0}

    orig_stream = getattr(child, "stream_delta_callback", None)
    orig_reason = getattr(child, "reasoning_callback", None)
    orig_tgen = getattr(child, "tool_gen_callback", None)
    orig_tprog = getattr(child, "tool_progress_callback", None)
    orig_tstart = getattr(child, "tool_start_callback", None)
    orig_tcomp = getattr(child, "tool_complete_callback", None)

    def _unwrap_tc_name_args(raw_fn: Any, raw_args: Any) -> tuple[str, Any]:
        fn_s = str(raw_fn or "")
        inner_fn = fn_s
        inner_args = raw_args
        if fn_s == "tool_call" and isinstance(raw_args, dict):
            calls = raw_args.get("calls")
            if isinstance(calls, list) and calls and isinstance(calls[0], dict) and calls[0].get("name"):
                inner_fn = str(calls[0]["name"])
                inner_args = calls[0].get("arguments")
        return inner_fn, inner_args

    def _wrapped_stream(text: Any) -> Any:
        chunk = str(text or "")
        if chunk:
            with contextlib.suppress(Exception):
                _event_hub.stream_set_text(
                    canon_sid, chunk, root_swarm_id=root_swarm_id, scope_id=scope_id, append=True
                )
        if callable(orig_stream):
            return orig_stream(text)
        return None

    def _wrapped_reason(text: Any) -> Any:
        chunk = str(text or "")
        if chunk:
            streamed_reasoning["seen"] = True
            with contextlib.suppress(Exception):
                _event_hub.stream_set_thinking(
                    canon_sid, chunk, root_swarm_id=root_swarm_id, scope_id=scope_id, append=True
                )
            _touch_member_live_activity(
                canon_sid,
                scope_id=scope_id,
                activity_kind="thinking",
                label="Reasoning…",
                throttle=live_touch,
            )
        if callable(orig_reason):
            return orig_reason(text)
        return None

    def _wrapped_tgen(tool_name: Any) -> Any:
        t_name = str(tool_name or "")
        with contextlib.suppress(Exception):
            _event_hub.EVENT_HUB.publish(
                "tool.generating",
                root_swarm_id=root_swarm_id,
                scope_id=scope_id,
                session_id=canon_sid,
                payload={"tool_name": t_name},
            )
        if t_name:
            g_kind, g_label, g_detail = _classify_generating_tool(t_name)
            store = getattr(_event_hub, "LIVE_MEMBER_STREAM", None)
            set_gen = getattr(store, "set_generating", None) if store is not None else None
            if callable(set_gen):
                with contextlib.suppress(Exception):
                    set_gen(canon_sid, t_name, g_kind, g_detail, root_swarm_id=root_swarm_id, scope_id=scope_id)
            _touch_member_live_activity(
                canon_sid,
                scope_id=scope_id,
                activity_kind=g_kind,
                label=g_label,
                detail=g_detail,
                tool=t_name,
                throttle=None,
            )
        if callable(orig_tgen):
            return orig_tgen(tool_name)
        return None

    def _wrapped_tprog(event_type: Any, tool_name: Any = None, preview: Any = None, args: Any = None, **kw: Any) -> Any:
        ev = str(event_type or "").strip().lower()
        fn = str(tool_name or "")
        if ev in ("tool.started", "tool_start", "start"):
            inner_fn, inner_args = _unwrap_tc_name_args(fn, args)
            explicit_tid = str(kw.get("tool_call_id") or "").strip()
            tid = explicit_tid or f"{inner_fn or 'tool'}:{next(tid_seq)}"
            if not explicit_tid:
                tid_key = fn or inner_fn or "tool"
                with tid_lock:
                    active_tids.setdefault(tid_key, []).append(tid)
                    pending_syn_tids.setdefault(tid_key, []).append(tid)
            with contextlib.suppress(Exception):
                _event_hub.stream_tool_start(
                    canon_sid,
                    tid,
                    inner_fn or "tool",
                    emoji=_tool_emoji(inner_fn),
                    label=_tool_verb(inner_fn),
                    args_preview=_tool_preview_str(inner_fn, preview, inner_args),
                    root_swarm_id=root_swarm_id,
                    scope_id=scope_id,
                )
        elif ev in ("tool.completed", "tool_complete", "complete", "tool_end", "end", "tool.ended", "tool.error", "error"):
            tid = str(kw.get("tool_call_id") or "").strip()
            if not tid:
                tid_key = fn or "tool"
                with tid_lock:
                    cq = comp_tids.get(tid_key)
                    if cq:
                        tid = cq.pop(0)
                        if not cq:
                            comp_tids.pop(tid_key, None)
                        aq = active_tids.get(tid_key)
                        if aq and tid in aq:
                            aq.remove(tid)
                            if not aq:
                                active_tids.pop(tid_key, None)
                    else:
                        q = active_tids.get(tid_key)
                        if q:
                            tid = q.pop(0)
                            if not q:
                                active_tids.pop(tid_key, None)
                    sq = pending_syn_tids.get(tid_key)
                    if sq and tid in sq:
                        sq.remove(tid)
                        if not sq:
                            pending_syn_tids.pop(tid_key, None)
            is_err = bool(kw.get("is_error")) or ("error" in ev)
            with contextlib.suppress(Exception):
                _event_hub.stream_tool_end(
                    canon_sid,
                    tid,
                    ok=not is_err,
                    duration_s=float(kw.get("duration") or kw.get("duration_s") or 0.0),
                    root_swarm_id=root_swarm_id,
                    scope_id=scope_id,
                )
        elif ev in ("_thinking", "thinking"):
            txt = str(tool_name if preview is None else preview or "")
            if txt:
                with contextlib.suppress(Exception):
                    _event_hub.stream_set_thinking(
                        canon_sid, txt, root_swarm_id=root_swarm_id, scope_id=scope_id, append=True
                    )
        elif ev == "reasoning.available" and not streamed_reasoning["seen"]:
            txt = str(preview or "")
            if txt:
                with contextlib.suppress(Exception):
                    _event_hub.stream_set_thinking(
                        canon_sid, txt, root_swarm_id=root_swarm_id, scope_id=scope_id, append=False
                    )
        if callable(orig_tprog):
            return orig_tprog(event_type, tool_name, preview, args, **kw)
        return None

    def _wrapped_tstart(tool_call_id: Any, tool_name: Any = None, display_args: Any = None, **kw: Any) -> Any:
        real_tid = str(tool_call_id or "").strip()
        fn = str(tool_name or "")
        inner_fn, inner_args = _unwrap_tc_name_args(fn, display_args)
        tid_key = fn or inner_fn or "tool"
        if real_tid:
            rekeyed = False
            with tid_lock:
                sq = pending_syn_tids.get(tid_key)
                if sq:
                    syn_tid = sq.pop(0)
                    if not sq:
                        pending_syn_tids.pop(tid_key, None)
                    aq = active_tids.get(tid_key) or []
                    if syn_tid in aq:
                        aq[aq.index(syn_tid)] = real_tid
                    else:
                        active_tids.setdefault(tid_key, []).append(real_tid)
                    rekeyed = True
                else:
                    aq = active_tids.setdefault(tid_key, [])
                    if real_tid not in aq:
                        aq.append(real_tid)
            if rekeyed:
                with contextlib.suppress(Exception):
                    _event_hub.stream_rekey_tool(canon_sid, syn_tid, real_tid)
            else:
                with contextlib.suppress(Exception):
                    _event_hub.stream_tool_start(
                        canon_sid,
                        real_tid,
                        inner_fn or "tool",
                        emoji=_tool_emoji(inner_fn),
                        label=_tool_verb(inner_fn),
                        args_preview=_tool_preview_str(inner_fn, None, inner_args),
                        root_swarm_id=root_swarm_id,
                        scope_id=scope_id,
                    )
        if callable(orig_tstart):
            return orig_tstart(tool_call_id, tool_name, display_args, **kw)
        return None

    def _wrapped_tcomp(tool_call_id: Any, tool_name: Any = None, display_args: Any = None, result: Any = None, **kw: Any) -> Any:
        real_tid = str(tool_call_id or "").strip()
        fn = str(tool_name or "")
        if real_tid:
            tid_key = fn or _unwrap_tc_name_args(fn, display_args)[0] or "tool"
            with tid_lock:
                cq = comp_tids.setdefault(tid_key, [])
                if real_tid not in cq:
                    cq.append(real_tid)
        if callable(orig_tcomp):
            return orig_tcomp(tool_call_id, tool_name, display_args, result, **kw)
        return None

    try:
        if callable(orig_tprog):
            orig_flush = getattr(orig_tprog, "_flush", None)
            if callable(orig_flush):
                _wrapped_tprog._flush = orig_flush
        child.stream_delta_callback = _wrapped_stream
        child.reasoning_callback = _wrapped_reason
        child.tool_gen_callback = _wrapped_tgen
        child.tool_progress_callback = _wrapped_tprog
        child.tool_start_callback = _wrapped_tstart
        child.tool_complete_callback = _wrapped_tcomp
    except Exception as exc:
        logger.debug("attach child stream callbacks skipped (%s): %s", canon_sid, exc)


def signal_board_event() -> None:
    """Wake any hive_wake(action='wait') callers immediately."""
    with _BOARD_EVENT_COND:
        _BOARD_EVENT_COND.notify_all()


def _scope_semaphore(scope_id: str) -> _DynamicSemaphore:
    with _SCOPE_SEMAPHORES_LOCK:
        sem = _SCOPE_SEMAPHORES.get(scope_id)
        if sem is None:
            sem = _DynamicSemaphore(0)
            _SCOPE_SEMAPHORES[scope_id] = sem
        return sem


def _get_executor(ctx: Any = None) -> Any:
    global _PLUGIN_EXECUTOR, _PLUGIN_EXECUTOR_CAP
    cap = _max_concurrent_children_cap(ctx)
    with _RUNNERS_LOCK:
        queued_n = len(_QUEUED_WAKES) + len(_ACTIVE_RUNNERS)
    if cap == 0:
        want_workers = min(512, max(64, _LEAF_CONCURRENCY_SEM.active_count() + queued_n + 24))
    else:
        want_workers = max(32, cap + 16, min(512, queued_n + 16))
    with _EXECUTOR_LOCK:
        if _SHUTTING_DOWN:
            return None
        if _PLUGIN_EXECUTOR is None:
            pool_cls = _get_pool_cls()
            _PLUGIN_EXECUTOR_CAP = want_workers
            try:
                _PLUGIN_EXECUTOR = pool_cls(max_workers=want_workers, thread_name_prefix="hermes-swarm")
            except TypeError:
                _PLUGIN_EXECUTOR = pool_cls(max_workers=want_workers)
        else:
            cur_max = int(getattr(_PLUGIN_EXECUTOR, "_max_workers", _PLUGIN_EXECUTOR_CAP) or 0)
            if want_workers > cur_max:
                with contextlib.suppress(Exception):
                    _PLUGIN_EXECUTOR._max_workers = want_workers
                    _PLUGIN_EXECUTOR_CAP = want_workers
        return _PLUGIN_EXECUTOR


def reset_runtime_for_start() -> None:
    """Clear teardown flag when plugin registers or reloads."""
    global _SHUTTING_DOWN
    with _EXECUTOR_LOCK:
        _SHUTTING_DOWN = False
    with _SCOPE_DB_PATHS_LOCK:
        _SCOPE_DB_PATHS.clear()


def mark_intentional_cancel(
    scope_id: str,
    child_session: str,
    action: str = "cancel",
    *,
    tip_session_id: str = "",
) -> None:
    """Record an intentional cancel/retire before stopping a runner so subagent_stop skips crash retry."""
    act = "retire" if str(action or "").strip().lower() == "retire" else "cancel"
    if not scope_id:
        return
    with _RUNNERS_LOCK:
        if child_session:
            _INTENTIONAL_CANCELS[(str(scope_id), str(child_session))] = act
        if tip_session_id and tip_session_id != child_session:
            _INTENTIONAL_CANCELS[(str(scope_id), str(tip_session_id))] = act


def consume_intentional_cancel(
    scope_id: str,
    child_session: str,
) -> str | None:
    """Pop and return intentional cancel/retire reason ('cancel' | 'retire' | None)."""
    if not (scope_id and child_session):
        return None
    with _RUNNERS_LOCK:
        return _INTENTIONAL_CANCELS.pop((str(scope_id), str(child_session)), None)


def clear_intentional_cancel(
    child_session: str,
    *,
    scope_id: str = "",
) -> None:
    """Clear any intentional cancel/retire marker and retire timer so a reopened member can wake cleanly."""
    cs = str(child_session or "").strip()
    if not cs:
        return
    sid = str(scope_id or "").strip()
    with _RUNNERS_LOCK:
        if sid:
            _INTENTIONAL_CANCELS.pop((sid, cs), None)
            _QUEUED_WAKES.pop((sid, cs), None)
            _QUEUED_WAKE_TEXTS.pop((sid, cs), None)
        else:
            for k in [k for k in _INTENTIONAL_CANCELS if k[1] == cs]:
                _INTENTIONAL_CANCELS.pop(k, None)
            for k in [k for k in _QUEUED_WAKES if k[1] == cs]:
                _QUEUED_WAKES.pop(k, None)
                _QUEUED_WAKE_TEXTS.pop(k, None)
    with _RETIRE_TIMERS_LOCK:
        for k in [k for k in _RETIRE_TIMERS if (not sid or k[0] == sid) and k[1] == cs]:
            pair = _RETIRE_TIMERS.pop(k, None)
            if pair is not None and pair[1] is not None:
                with contextlib.suppress(Exception):
                    pair[1].cancel()


def register_active_child(
    scope_id: str,
    child_session: str,
    child_agent: Any,
    subagent_id: str = "",
    run_token: int | None = None,
) -> int:
    """Register a live running child AIAgent for ticketed steer and hard interrupt."""
    tok = int(run_token) if run_token is not None else next(_WAKE_TOKEN_SEQ)
    key = (str(scope_id), str(child_session))
    with _RUNNERS_LOCK:
        _INTENTIONAL_CANCELS.pop(key, None)
        _ACTIVE_RUNNERS[key] = {
            "agent": child_agent,
            "subagent_id": str(subagent_id or ""),
            "cancel_event": threading.Event(),
            "run_token": tok,
            "exiting": False,
        }
        _IN_FLIGHT_STEERS.setdefault(key, set())
    return tok


def unregister_active_child(
    scope_id: str,
    child_session: str,
    *,
    run_token: int | None = None,
) -> None:
    """Remove active child entry only if run_token matches (prevents ABA overwrite)."""
    key = (str(scope_id), str(child_session))
    with _RUNNERS_LOCK:
        cur = _ACTIVE_RUNNERS.get(key)
        if cur is None:
            return
        if run_token is not None and cur.get("run_token") != run_token:
            return
        _ACTIVE_RUNNERS.pop(key, None)


def allocate_wake_ticket() -> int:
    """Return a fresh synthetic (negative) steer ticket for wakes not backed by a board message id.

    Negative tickets let ``child.steer``/``withdraw_steer`` settle a wake exactly while never
    advancing message-id based ``last_wake_seq`` cursors.
    """
    return -int(next(_SYN_TICKET_SEQ))


def steer_or_wake_active_runner(
    scope_id: str,
    child_session: str,
    text: str,
    *,
    ticket: int = 0,
    subagent_id: str = "",
) -> bool:
    """Deliver an in-turn steer to a live runner using ticketed child.steer when available.

    Every steer is ticketed (a synthetic negative ticket when the caller has no message id) so a
    steer accepted right as the turn ends is withdrawn on drain and redelivered instead of lost.
    """
    key = (str(scope_id), str(child_session))
    with _RUNNERS_LOCK:
        rec = _ACTIVE_RUNNERS.get(key)
        if rec is not None and rec.get("exiting"):
            return False
    child = rec.get("agent") if rec else None
    sid_ref = str((rec or {}).get("subagent_id") or subagent_id or "")
    if child is None and sid_ref:
        active_map = _lazy_hermes_attr("agent.subagents.registry", "_active_subagents")
        active_lock = _lazy_hermes_attr("agent.subagents.registry", "_active_subagents_lock")
        if isinstance(active_map, dict):
            if active_lock is not None:
                with active_lock:
                    reg_rec = active_map.get(sid_ref)
                    child = reg_rec.get("agent") if isinstance(reg_rec, dict) else None
            else:
                reg_rec = active_map.get(sid_ref)
                child = reg_rec.get("agent") if isinstance(reg_rec, dict) else None
    tkt = int(ticket or 0)
    if child is not None and hasattr(child, "steer"):
        if tkt == 0:
            tkt = allocate_wake_ticket()
        ok = False
        ticketed = False
        try:
            ok = bool(child.steer(text, ticket=tkt))
            ticketed = True
        except TypeError:
            with contextlib.suppress(Exception):
                ok = bool(child.steer(text))
        except Exception:
            ok = False
        if ok and ticketed:
            with _RUNNERS_LOCK:
                _IN_FLIGHT_STEERS.setdefault(key, set()).add(tkt)
                txt_map = _IN_FLIGHT_STEER_TEXTS.setdefault(key, {})
                txt_map[tkt] = str(text or "")
                while len(txt_map) > 64:
                    txt_map.pop(next(iter(txt_map)), None)
        return ok
    if sid_ref:
        steer_fn = _lazy_hermes_attr("agent.subagents.registry", "steer_subagent")
        if callable(steer_fn):
            with contextlib.suppress(Exception):
                return bool(steer_fn(sid_ref, text, owner_session_id=None))
    return False


def _is_runner_exiting(scope_id: str, canon_sid: str) -> bool:
    key = (str(scope_id), str(canon_sid))
    with _RUNNERS_LOCK:
        rec = _ACTIVE_RUNNERS.get(key)
        return bool(rec is not None and rec.get("exiting"))


def _is_live_in_runtime(
    scope_id: str,
    canon_sid: str,
    subagent_id: str = "",
) -> tuple[bool, Any]:
    """Check _ACTIVE_RUNNERS, _QUEUED_WAKES, and Hermes _active_subagents before spawning/waking."""
    key = (str(scope_id), str(canon_sid))
    with _RUNNERS_LOCK:
        rec = _ACTIVE_RUNNERS.get(key)
        if rec is not None:
            if rec.get("exiting"):
                return False, None
            return True, rec.get("agent")
        if key in _QUEUED_WAKES:
            return True, None
    if subagent_id:
        active_map = _lazy_hermes_attr("agent.subagents.registry", "_active_subagents")
        active_lock = _lazy_hermes_attr("agent.subagents.registry", "_active_subagents_lock")
        if isinstance(active_map, dict):
            if active_lock is not None:
                with active_lock:
                    reg_rec = active_map.get(subagent_id)
                    if isinstance(reg_rec, dict):
                        return True, reg_rec.get("agent")
            else:
                reg_rec = active_map.get(subagent_id)
                if isinstance(reg_rec, dict):
                    return True, reg_rec.get("agent")
    return False, None


def drain_steer_tickets_for_session(
    scope_id: str,
    child_session: str,
) -> tuple[list[int], list[int]]:
    """Withdraw pending steer tickets on turn end and mark runner exiting -> (consumed_ids, missed_ids).

    Only positive (board message id) tickets are returned so callers can advance message cursors
    safely. Missed synthetic tickets are redelivered here via a short-delay wake after park.
    """
    key = (str(scope_id), str(child_session))
    _cancel_retire_timer(scope_id, child_session)
    with _RUNNERS_LOCK:
        tickets = sorted(_IN_FLIGHT_STEERS.pop(key, set()))
        steer_texts = _IN_FLIGHT_STEER_TEXTS.pop(key, {})
        redeliver_ctx = _STEER_REDELIVERY_CTX.get(key)
        rec = _ACTIVE_RUNNERS.get(key)
        if rec is not None:
            rec["exiting"] = True
    if not tickets:
        return [], []
    child = rec.get("agent") if rec else None
    consumed: list[int] = []
    missed: list[int] = []
    for t in tickets:
        if child is not None and hasattr(child, "withdraw_steer"):
            try:
                was_missed = bool(child.withdraw_steer(t))
            except Exception:
                was_missed = True
            (missed if was_missed else consumed).append(t)
        else:
            missed.append(t)
    missed_syn_texts = [steer_texts[t] for t in missed if t < 0 and str(steer_texts.get(t) or "").strip()]
    if missed_syn_texts:
        _schedule_missed_steer_redelivery(scope_id, child_session, missed_syn_texts, redeliver_ctx)
    return [t for t in consumed if t > 0], [t for t in missed if t > 0]


def _schedule_missed_steer_redelivery(
    scope_id: str,
    child_session: str,
    texts: list[str],
    redeliver_ctx: tuple[str, Any] | None,
) -> None:
    """Redeliver synthetic-ticket steers that the runner never consumed before its turn ended."""
    key = (str(scope_id), str(child_session))
    root_hint, ctx_ref = redeliver_ctx if redeliver_ctx else ("", None)
    merged: list[str] = []
    for t_txt in texts:
        clean_t = str(t_txt or "").strip()
        if clean_t and clean_t not in merged:
            merged.append(clean_t)
    if not merged:
        return
    body = "\n\n".join(merged[-8:])

    def _redeliver() -> None:
        with _RUNNERS_LOCK:
            _REDELIVERY_TIMERS.pop(key, None)
        if _SHUTTING_DOWN:
            return
        r_conn = None
        r_close = False
        try:
            db_r = _db_for_scope_or_conn(None, scope_id=scope_id, root_swarm_id=root_hint, session_id=child_session)
            r_conn, r_close = _connect_for_scope(db_r)
            sc_r = _bus.scope_get(r_conn, scope_id) or {}
            if sc_r.get("state") != "open" or sc_r.get("closed_ts"):
                return
            root_r = str(root_hint or sc_r.get("root_swarm_id") or scope_id)
            wake_teammate(
                root_r,
                scope_id,
                child_session,
                body,
                ctx=ctx_ref,
                conn=r_conn,
                reason="missed_steer_redelivery",
                bypass_breaker=True,
                reassign_step=False,
                _exit_race_retry=True,
            )
        except Exception as exc:
            logger.debug("missed steer redelivery failed (%s / %s): %s", scope_id, child_session, exc)
        finally:
            if r_close and r_conn is not None:
                with contextlib.suppress(Exception):
                    r_conn.close()

    tm = threading.Timer(MISSED_STEER_REDELIVERY_DELAY_S, _redeliver)
    tm.daemon = True
    with _RUNNERS_LOCK:
        if _SHUTTING_DOWN:
            return
        prev = _REDELIVERY_TIMERS.pop(key, None)
        _REDELIVERY_TIMERS[key] = tm
    if prev is not None:
        with contextlib.suppress(Exception):
            prev.cancel()
    tm.start()


def _interrupt_live_runner(rec: dict[str, Any], reason: str) -> None:
    ev = rec.get("cancel_event")
    if ev is not None:
        ev.set()
    agent = rec.get("agent")
    sub_id = str(rec.get("subagent_id") or "")
    if agent is not None:
        hard_int = _lazy_hermes_attr("agent.interrupt_control", "request_hard_interrupt")
        if callable(hard_int):
            with contextlib.suppress(Exception):
                hard_int(agent, reason, tool_reason=reason)
    if sub_id:
        int_sub = _lazy_hermes_attr("agent.subagents.registry", "interrupt_subagent")
        if callable(int_sub):
            with contextlib.suppress(Exception):
                int_sub(sub_id)


def cancel_active_runner(
    scope_id: str,
    child_session: str,
    reason: str = "cancelled",
) -> bool:
    """Cancel any queued wake, cooldown timer, or running child agent for (scope_id, child_session)."""
    key = (str(scope_id), str(child_session))
    signalled = False
    _cancel_cooldown_timer(scope_id, child_session)
    with _RUNNERS_LOCK:
        if key in _QUEUED_WAKES:
            _QUEUED_WAKES.pop(key, None)
            _QUEUED_WAKE_TEXTS.pop(key, None)
            signalled = True
        rec = _ACTIVE_RUNNERS.get(key)
    if rec:
        signalled = True
        _interrupt_live_runner(rec, reason)
    return signalled


def cancel_scope_runners(
    scope_id: str,
    reason: str = "scope_closed",
    *,
    mark_intentional: str = "",
    drain_s: float = 0.0,
    exclude_session: str = "",
    exclude_sessions: list[str] | tuple[str, ...] | set[str] = (),
) -> int:
    """Cancel all queued/cooldown/active runners belonging to scope_id, excluding optional caller sessions."""
    _cancel_scope_cooldown_timers(scope_id)
    _cancel_scope_retire_timers(scope_id)
    excluded: set[str] = {str(x).strip() for x in (exclude_session, *exclude_sessions) if str(x or "").strip()}
    with _RUNNERS_LOCK:
        for rk in [k for k in _RECENT_WAKE_DISPATCH if k[0] == scope_id]:
            _RECENT_WAKE_DISPATCH.pop(rk, None)
        raw_keys = {k for k in _ACTIVE_RUNNERS if k[0] == scope_id} | {k for k in _QUEUED_WAKES if k[0] == scope_id}
        keys: set[tuple[str, str]] = set()
        for sc, cs in raw_keys:
            rec = _ACTIVE_RUNNERS.get((sc, cs)) or {}
            ag = rec.get("agent")
            tip = str(getattr(ag, "session_id", "") or "") if ag is not None else ""
            if cs in excluded or (tip and tip in excluded):
                continue
            keys.add((sc, cs))
            if mark_intentional:
                _INTENTIONAL_CANCELS[(str(sc), str(cs))] = (
                    "retire" if str(mark_intentional).strip().lower() == "retire" else "cancel"
                )
                if tip and tip != cs:
                    _INTENTIONAL_CANCELS[(str(sc), tip)] = (
                        "retire" if str(mark_intentional).strip().lower() == "retire" else "cancel"
                    )
    if mark_intentional:
        sc_conn = None
        sc_close = False
        try:
            sc_conn, sc_close = _connect_for_scope(_db_for_scope_or_conn(scope_id=scope_id))
            for r in _bus.roster_list(sc_conn, scope_id):
                rcs = str(r.get("child_session") or "")
                rtip = str(r.get("tip_session_id") or "")
                if rcs in excluded or (rtip and rtip in excluded):
                    continue
                if str(r.get("state") or "") != "retired":
                    mark_intentional_cancel(
                        scope_id,
                        rcs,
                        mark_intentional,
                        tip_session_id=rtip,
                    )
        except Exception as exc:
            logger.debug("mark_intentional_cancel failed for scope %s: %s", scope_id, exc)
        finally:
            if sc_close and sc_conn is not None:
                with contextlib.suppress(Exception):
                    sc_conn.close()
    count = 0
    for sc, cs in keys:
        if cancel_active_runner(sc, cs, reason=reason):
            count += 1
    if drain_s > 0 and keys:
        deadline = time.monotonic() + min(float(drain_s), 2.0)
        while time.monotonic() < deadline:
            with _RUNNERS_LOCK:
                still_running = any(k in _ACTIVE_RUNNERS for k in keys)
            if not still_running:
                break
            time.sleep(0.05)
    return count


def _silence_scope_runtime(
    scope_id: str,
    *,
    conn: Any = None,
    session_ids: list[str] | tuple[str, ...] = (),
    scope_ids: list[str] | tuple[str, ...] = (),
    exclude_session: str = "",
    exclude_sessions: list[str] | tuple[str, ...] | set[str] = (),
) -> dict[str, int]:
    """Silence all runtime runners, timers, deferred wakes, and RAM budgets for a closed/cancelled scope."""
    sid = str(scope_id or "").strip()
    if not sid:
        return {"runners_cancelled": 0, "timers_cancelled": 0, "budgets_purged": 0}
    excluded: set[str] = {str(x).strip() for x in (exclude_session, *exclude_sessions) if str(x or "").strip()}
    target_scopes: list[str] = list(dict.fromkeys([sid, *(str(s).strip() for s in scope_ids if str(s or "").strip())]))
    all_sids: set[str] = {str(s).strip() for s in session_ids if str(s or "").strip()} - excluded
    c = conn
    close_local_c = False
    if c is None:
        with contextlib.suppress(Exception):
            c, close_local_c = _connect_for_scope(_db_for_scope_or_conn(scope_id=sid))
    try:
        if c is not None:
            with contextlib.suppress(Exception):
                desc = c.execute(
                    "SELECT scope_id FROM scopes WHERE parent_scope_id = ? OR root_swarm_id = ?",
                    (sid, sid),
                ).fetchall()
                for row in desc:
                    dsid = str(row["scope_id"] or "").strip()
                    if dsid and dsid not in target_scopes:
                        target_scopes.append(dsid)
            for sc_i in target_scopes:
                with contextlib.suppress(Exception):
                    for m in _bus.roster_list(c, sc_i):
                        m_ids = {str(m.get(k) or "").strip() for k in ("child_session", "tip_session_id") if str(m.get(k) or "").strip()}
                        if m_ids & excluded:
                            continue
                        all_sids.update(m_ids)
    finally:
        if close_local_c and c is not None:
            with contextlib.suppress(Exception):
                c.close()
    runners_cancelled = 0
    for sc_i in target_scopes:
        runners_cancelled += cancel_scope_runners(
            sc_i,
            reason="scope_silenced",
            mark_intentional="cancel",
            exclude_session=exclude_session,
            exclude_sessions=excluded,
        )
        _cancel_scope_cooldown_timers(sc_i)
        _cancel_scope_retire_timers(sc_i)

    with _RUNNERS_LOCK:
        for sc_i in target_scopes:
            for k in [k for k in _QUEUED_WAKES if k[0] == sc_i and k[1] not in excluded]:
                _QUEUED_WAKES.pop(k, None)
                _QUEUED_WAKE_TEXTS.pop(k, None)
            for k in [k for k in _IN_FLIGHT_STEERS if k[0] == sc_i and k[1] not in excluded]:
                _IN_FLIGHT_STEERS.pop(k, None)
            for k in [k for k in _IN_FLIGHT_STEER_TEXTS if k[0] == sc_i and k[1] not in excluded]:
                _IN_FLIGHT_STEER_TEXTS.pop(k, None)
                _STEER_REDELIVERY_CTX.pop(k, None)
            for k in [k for k in _REDELIVERY_TIMERS if k[0] == sc_i and k[1] not in excluded]:
                tm_r = _REDELIVERY_TIMERS.pop(k, None)
                if tm_r is not None:
                    with contextlib.suppress(Exception):
                        tm_r.cancel()
    with _OWNER_NOTICE_LOCK:
        for sc_i in target_scopes:
            for k in [k for k in _RECENT_OWNER_NOTICES if k[0] == sc_i]:
                _RECENT_OWNER_NOTICES.pop(k, None)

    timers_cancelled = 0
    if all_sids:
        for mod_name in (__package__ or "", "hermes_swarm", "packages.plugin", "plugin"):
            if not mod_name:
                continue
            pkg = sys.modules.get(mod_name)
            fn = getattr(pkg, "cancel_settled_timers_for_sessions", None) if pkg is not None else None
            if callable(fn):
                with contextlib.suppress(Exception):
                    timers_cancelled = int(fn(all_sids) or 0)
                break
        for mem_sid in all_sids:
            with contextlib.suppress(Exception):
                _event_hub.stream_settle(mem_sid, reason="scope_silenced")

    budgets_purged = 0
    for sc_i in target_scopes:
        for mod_name in (f"{__package__}.watchdog" if __package__ else "", "watchdog", "packages.plugin.watchdog", "plugin.watchdog"):
            if not mod_name:
                continue
            wd_mod = sys.modules.get(mod_name)
            p_fn = getattr(wd_mod, "purge_scope_budgets", None) if wd_mod is not None else None
            if callable(p_fn):
                with contextlib.suppress(Exception):
                    budgets_purged += int(p_fn(sc_i) or 0)
                break
    return {
        "runners_cancelled": runners_cancelled,
        "timers_cancelled": timers_cancelled,
        "budgets_purged": budgets_purged,
    }


def _ensure_watchdog_started(ctx: Any) -> None:
    if ctx is None or _SHUTTING_DOWN:
        return
    try:
        from . import watchdog as _watchdog
        fn = getattr(_watchdog, "ensure_started", None)
        if callable(fn):
            fn(ctx)
    except Exception as exc:
        logger.debug("watchdog.ensure_started skipped: %s", exc)


def _stop_watchdog(timeout_s: float = 2.0) -> None:
    try:
        from . import watchdog as _watchdog
        fn = getattr(_watchdog, "stop", None)
        if callable(fn):
            fn(timeout_s=timeout_s)
    except Exception as exc:
        logger.debug("watchdog.stop skipped: %s", exc)


def get_runtime_liveness_snapshot() -> dict[str, set[Any]]:
    """Return thread-safe copies of live runner/wake/cooldown/registry sets for watchdog."""
    with _RUNNERS_LOCK:
        active_runners = set(_ACTIVE_RUNNERS.keys())
        queued_wakes = set(_QUEUED_WAKES.keys())
        active_sessions: set[str] = set()
        for (_sc, cs), rec in _ACTIVE_RUNNERS.items():
            if cs:
                active_sessions.add(str(cs))
            ag = rec.get("agent") if isinstance(rec, dict) else None
            ag_sid = str(getattr(ag, "session_id", "") or "") if ag is not None else ""
            if ag_sid:
                active_sessions.add(ag_sid)
    with _COOLDOWN_LOCK:
        cooldown_timers = set(_COOLDOWN_TIMERS.keys())

    subagent_registry_active: set[str] = set()
    active_map = _lazy_hermes_attr("agent.subagents.registry", "_active_subagents")
    active_lock = _lazy_hermes_attr("agent.subagents.registry", "_active_subagents_lock")
    if isinstance(active_map, dict):
        try:
            if active_lock is not None:
                with active_lock:
                    subagent_registry_active = {str(k) for k in active_map.keys() if k}
            else:
                subagent_registry_active = {str(k) for k in active_map.keys() if k}
        except Exception:
            subagent_registry_active = set()

    return {
        "active_runners": active_runners,
        "active_sessions": active_sessions,
        "queued_wakes": queued_wakes,
        "cooldown_timers": cooldown_timers,
        "subagent_registry_active": subagent_registry_active,
    }


def shutdown_runtime() -> None:
    """Idempotent teardown: stop watchdog, cancel timers, abort wakes, interrupt runners, shutdown pool."""
    global _SHUTTING_DOWN, _PLUGIN_EXECUTOR
    _stop_watchdog(timeout_s=2.0)
    _cancel_all_cooldown_timers()
    _cancel_all_retire_timers()
    with contextlib.suppress(Exception):
        _event_hub.EVENT_HUB.shutdown()
    with _EXECUTOR_LOCK:
        _SHUTTING_DOWN = True
        executor = _PLUGIN_EXECUTOR
        _PLUGIN_EXECUTOR = None
    with _RUNNERS_LOCK:
        _QUEUED_WAKES.clear()
        _QUEUED_WAKE_TEXTS.clear()
        _IN_FLIGHT_STEER_TEXTS.clear()
        _STEER_REDELIVERY_CTX.clear()
        redelivery_timers = list(_REDELIVERY_TIMERS.values())
        _REDELIVERY_TIMERS.clear()
        active_items = list(_ACTIVE_RUNNERS.items())
    for tm_rd in redelivery_timers:
        with contextlib.suppress(Exception):
            tm_rd.cancel()
    for (_sc, _cs), rec in active_items:
        _interrupt_live_runner(rec, "shutdown")
    if executor is not None:
        with contextlib.suppress(Exception):
            executor.shutdown(wait=False, cancel_futures=True)
    signal_board_event()


def remember_scope_owner(root_swarm_id: str) -> bool:
    """Capture a weakref to the root (depth 0) AIAgent for safe async wave advancement."""
    if not root_swarm_id or not callable(_get_active_subagent_parent):
        return False
    parent = _get_active_subagent_parent()
    if parent is None or int(getattr(parent, "_delegate_depth", 0) or 0) != 0:
        return False
    try:
        ref: Any = weakref.ref(parent)
    except TypeError:
        ref = lambda p=parent: p
    with _ROOT_OWNERS_LOCK:
        _ROOT_OWNERS[str(root_swarm_id)] = ref
    return True


@contextlib.contextmanager
def bind_scope_owner(root_swarm_id: str):
    """Temporarily bind the remembered root AIAgent if it is still open and alive."""
    with _ROOT_OWNERS_LOCK:
        ref = _ROOT_OWNERS.get(str(root_swarm_id or ""))
    root = ref() if callable(ref) else None
    if root is not None and getattr(root, "persistence", None) is not None:
        with _bind_subagent_parent(root):
            yield root
        return
    yield None


def _json_loads(raw: Any, default: Any) -> Any:
    return _path_utils.json_loads_safe(raw, default)


def _norm_path(path: str) -> str:
    return os.path.normcase(os.path.normpath(path.strip()))


def _step_fetch(conn: Any, scope_id: str, step_id: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM steps WHERE scope_id = ? AND step_id = ?",
        (scope_id, int(step_id)),
    ).fetchone()
    return dict(row) if row is not None else None


def _steps_in_scope(conn: Any, scope_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM steps WHERE scope_id = ? ORDER BY step_id ASC",
        (scope_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _reopen_closing_scope(conn: Any, scope_id: str) -> None:
    """Reopen a 'closing' (not permanently closed) scope for Wave 2+ steps."""
    _db_write(
        conn,
        lambda: conn.execute(
            "UPDATE scopes SET state = 'open' WHERE scope_id = ? AND state = 'closing' AND closed_ts IS NULL",
            (scope_id,),
        ),
    )


def _normalize_depends_on_compat(depends_on: Any) -> Any:
    """Normalize depends_on into a list of ints or dynamic DAG predicate dict."""
    fn = getattr(_bus, "_normalize_depends_on", None)
    if callable(fn):
        try:
            return fn(depends_on)
        except Exception:
            pass
    if not depends_on:
        return []
    if isinstance(depends_on, (list, tuple)):
        return [int(d) for d in depends_on if d is not None]
    if isinstance(depends_on, dict):
        return dict(depends_on)
    return []


def _dep_step_ids(expr: Any) -> list[int]:
    """Extract unique referenced step IDs from either list or dynamic DAG predicate expressions."""
    seen: list[int] = []
    seen_set: set[int] = set()

    def _walk(node: Any) -> None:
        if isinstance(node, bool) or node is None:
            return
        if isinstance(node, (int, str)):
            try:
                val = int(node)
            except (TypeError, ValueError):
                return
            if val not in seen_set:
                seen_set.add(val)
                seen.append(val)
        elif isinstance(node, (list, tuple, set)):
            for item in node:
                _walk(item)
        elif isinstance(node, dict):
            for k in ("all", "any", "on_fail"):
                if k in node:
                    _walk(node[k])
            if isinstance(node.get("quorum"), dict):
                _walk(node["quorum"].get("of"))

    _walk(expr)
    return seen


def _load_depends_on_expr(raw: Any) -> Any:
    """Decode depends_on_json cleanly whether encoded as list, dynamic DAG predicate dict, or scalar."""
    if isinstance(raw, (dict, list)):
        return raw
    if not raw or not isinstance(raw, str):
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, (dict, list, int)) else []
    except Exception:
        return []


def _deps_satisfied_compat(step_or_expr: Any, smap: dict[int, str]) -> bool:
    """Evaluate list or dynamic DAG predicate dependency satisfaction against step statuses."""
    deps_fn = getattr(_bus, "_deps_satisfied", None)
    if isinstance(step_or_expr, dict) and "depends_on_json" in step_or_expr and callable(deps_fn):
        try:
            return bool(deps_fn(step_or_expr, smap))
        except Exception:
            pass
    expr = (
        _load_depends_on_expr(step_or_expr.get("depends_on_json"))
        if isinstance(step_or_expr, dict) and "depends_on_json" in step_or_expr
        else step_or_expr
    )
    eval_fn = getattr(_bus, "_eval_dep_expr", None)
    if callable(eval_fn):
        try:
            return bool(eval_fn(expr, smap))
        except Exception:
            pass
    if isinstance(expr, (int, str)) and not isinstance(expr, bool):
        try:
            return smap.get(int(expr)) in ("done", "skipped")
        except (TypeError, ValueError):
            return False
    if isinstance(expr, list):
        return all(_deps_satisfied_compat(item, smap) for item in expr)
    if isinstance(expr, dict):
        if "all" in expr:
            items = expr["all"] if isinstance(expr["all"], list) else [expr["all"]]
            if not all(_deps_satisfied_compat(item, smap) for item in items):
                return False
        if "any" in expr:
            items = expr["any"] if isinstance(expr["any"], list) else [expr["any"]]
            if items and not any(_deps_satisfied_compat(item, smap) for item in items):
                return False
        if "quorum" in expr:
            q = expr["quorum"] if isinstance(expr["quorum"], dict) else {}
            req_k = max(0, int(q.get("k", 1)))
            of_items = q.get("of", [])
            if not isinstance(of_items, list):
                of_items = [of_items]
            if req_k > 0 and sum(1 for item in of_items if _deps_satisfied_compat(item, smap)) < req_k:
                return False
        if "on_fail" in expr:
            fail_items = expr["on_fail"] if isinstance(expr["on_fail"], list) else [expr["on_fail"]]
            if fail_items and not any(
                smap.get(d) in ("failed", "blocked") for d in _dep_step_ids(fail_items)
            ):
                return False
        return True
    return False


def _create_step(
    conn: Any,
    scope_id: str,
    *,
    name: str,
    role_profile: str,
    objective: str,
    allowed_paths: list[str] | tuple[str, ...] = (),
    out_of_scope: str = "",
    acceptance_cmd: str = "",
    depends_on: Any = (),
    requires_verdict: bool = False,
    max_attempts: int | None = None,
    lane_key: str = "",
    race_group: str = "",
    extra_packet: dict[str, Any] | None = None,
) -> int:
    """Create a step via ``bus.step_create`` (signature-adapted) or direct SQL fallback."""
    _reopen_closing_scope(conn, scope_id)
    profile = get_role_profile(role_profile)
    attempts = int(max_attempts if max_attempts is not None else profile.max_attempts)
    lane = (lane_key or name or profile.name).strip()
    rg = (race_group or "").strip()
    packet = {
        "objective": objective.strip(),
        "allowed_paths": [str(p) for p in allowed_paths if p],
        "out_of_scope": out_of_scope.strip(),
        "acceptance_cmd": acceptance_cmd.strip(),
        "lane_key": lane,
    }
    if rg:
        packet["race_group"] = rg
    if extra_packet:
        packet.update(extra_packet)
    deps = _normalize_depends_on_compat(depends_on)

    fn = getattr(_bus, "step_create", None)
    if callable(fn):
        try:
            sig = inspect.signature(fn)
            params = sig.parameters
            has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            candidates = {
                "name": name or lane,
                "role_profile": profile.name,
                "kind": profile.name,
                "max_attempts": attempts,
                "depends_on": deps,
                "depends_on_json": json.dumps(deps),
                "work_packet": packet,
                "work_packet_json": json.dumps(packet),
                "requires_verdict": 1 if requires_verdict else 0,
                "evidence_cmd": acceptance_cmd.strip(),
                "lane_key": lane,
                **({"race_group": rg} if rg else {}),
            }
            kwargs = {k: v for k, v in candidates.items() if has_varkw or k in params}
            # Avoid passing both depends_on and depends_on_json unless accepted
            if "depends_on" in kwargs and "depends_on_json" in kwargs and not has_varkw:
                kwargs.pop("depends_on_json", None)
            if "work_packet" in kwargs and "work_packet_json" in kwargs and not has_varkw:
                kwargs.pop("work_packet_json", None)
            res = fn(conn, scope_id, **kwargs)
            if isinstance(res, int):
                return res
            if isinstance(res, dict) and "step_id" in res:
                return int(res["step_id"])
        except Exception as exc:
            logger.debug("bus.step_create adapter fallback: %s", exc)

    def _insert_fallback() -> int:
        cur = conn.execute(
            """
            INSERT INTO steps (
                scope_id, name, role_profile, kind, status, attempt, max_attempts,
                depends_on_json, work_packet_json, requires_verdict, evidence_cmd, lane_key
            ) VALUES (?, ?, ?, ?, 'pending', 1, ?, ?, ?, ?, ?, ?)
            """,
            (
                scope_id,
                name or lane,
                profile.name,
                profile.name,
                attempts,
                json.dumps(deps),
                json.dumps(packet),
                1 if requires_verdict else 0,
                acceptance_cmd.strip(),
                lane,
            ),
        )
        return int(cur.lastrowid)

    return int(_db_write(conn, _insert_fallback))


def _update_step_packet(conn: Any, scope_id: str, step_id: int, patch: dict[str, Any]) -> None:
    def _op() -> None:
        row = _step_fetch(conn, scope_id, step_id)
        if not row:
            return
        packet = _json_loads(row.get("work_packet_json"), {})
        packet.update(patch)
        conn.execute(
            "UPDATE steps SET work_packet_json = ? WHERE scope_id = ? AND step_id = ?",
            (json.dumps(packet), scope_id, int(step_id)),
        )

    _db_write(conn, _op)


def _clip(text: str, limit: int) -> str:
    s = (text or "").strip()
    if len(s) <= limit:
        return s
    return s[: max(0, limit - 3)].rstrip() + "..."


def _hermes_home_root() -> str:
    env_home = str(os.environ.get("HERMES_HOME") or "").strip()
    if env_home:
        return env_home
    try:
        from hermes_constants import get_hermes_home

        hh = str(get_hermes_home() or "").strip()
        if hh:
            return hh
    except Exception:
        pass
    return str(_path_utils.hermes_home())


def _lane_scratch_dir(
    scope_id: str,
    lane_key: str,
    *,
    root_owner_session: str = "",
    db_path: str | None = None,
) -> str:
    """Return an isolated per-lane scratch directory (per-owner partitioned when owner is known)."""
    own = str(root_owner_session or "").strip()
    if own:
        scratch_fn = getattr(_bus, "scratch_root_for_owner", None)
        if callable(scratch_fn):
            with contextlib.suppress(Exception):
                return str(scratch_fn(own, scope_id, lane_key, base_db_path=db_path)).replace("\\", "/")

    def _slug(val: str, fallback: str) -> str:
        cleaned = "".join(ch if (ch.isalnum() or ch in "-_") else "_" for ch in (val or "").strip())
        return cleaned.strip("_-") or fallback

    sc_slug = _slug(scope_id, "scope")
    ln_slug = _slug(lane_key, "lane")
    return os.path.join(_hermes_home_root(), "cache", "scratch", sc_slug, ln_slug).replace("\\", "/")


def _compact_packet_facts(conn: Any, scope_id: str, *, limit: int = 12) -> list[str]:
    """Return up to `limit` newest distinct active hive_memory facts as compact strings."""
    if conn is None or not scope_id:
        return []
    out: list[str] = []
    seen_keys: set[tuple[str, str]] = set()
    try:
        rows = conn.execute(
            "SELECT namespace, key, value_json FROM facts "
            "WHERE scope_id = ? AND status IN ('active', 'verified') ORDER BY id DESC LIMIT ?",
            (scope_id, max(limit * 3, 24)),
        ).fetchall()
    except Exception:
        return []
    for r in rows:
        ns = str(r["namespace"] or "workspace").strip() or "workspace"
        k = str(r["key"] or "").strip()
        if not k:
            continue
        dedup_k = (ns.lower(), k.lower())
        if dedup_k in seen_keys:
            continue
        seen_keys.add(dedup_k)
        raw_vj = r["value_json"]
        parsed: Any = None
        if isinstance(raw_vj, str):
            with contextlib.suppress(Exception):
                parsed = json.loads(raw_vj)
        else:
            parsed = raw_vj
        if isinstance(parsed, str):
            val_txt = parsed
        elif parsed is not None:
            val_txt = json.dumps(parsed, ensure_ascii=False)
        else:
            val_txt = str(raw_vj or "")
        val_txt = " ".join(val_txt.split())
        if len(val_txt) > 140:
            val_txt = val_txt[:137] + "..."
        out.append(f"- [{ns}] {k}: {val_txt}" if val_txt else f"- [{ns}] {k}")
        if len(out) >= limit:
            break
    return out


_SKIP_TREE_DIRS = frozenset({
    ".git",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    "venv",
    "dist",
    "build",
})


def _infer_packet_workspace_root(
    scope: dict[str, Any],
    packet: dict[str, Any],
    allowed_paths: list[Any],
    review_paths: list[Any],
) -> str:
    """Best-effort safe workspace root directory for a compact boot file index."""
    lp = _json_loads(scope.get("loop_spec_json"), {})
    if not isinstance(lp, dict):
        lp = {}
    candidates: list[str] = []
    for src in (packet, lp):
        if isinstance(src, dict):
            for key in ("worktree_path", "project_root", "cwd", "workspace_root", "repo_root"):
                val = str(src.get(key) or "").strip()
                if val:
                    candidates.append(val)
    for raw_p in (*(allowed_paths or ()), *(review_paths or ())):
        p_str = str(raw_p or "").strip()
        if not p_str or any(ch in p_str for ch in "*?[]"):
            continue
        if p_str.startswith("(workspace"):
            continue
        candidates.append(p_str if os.path.isdir(p_str) else os.path.dirname(p_str))

    blocked_roots = {
        os.path.normcase(os.path.realpath(os.path.expanduser("~"))),
        os.path.normcase(os.path.realpath(_hermes_home_root())),
        os.path.normcase(os.path.realpath(os.path.sep)),
    }
    hermes_norm = os.path.normcase(os.path.realpath(_hermes_home_root()))
    for raw_dir in candidates:
        if not raw_dir:
            continue
        try:
            res = os.path.realpath(os.path.abspath(os.path.expanduser(raw_dir)))
        except Exception:
            continue
        if not os.path.isdir(res):
            continue
        res_norm = os.path.normcase(res)
        if res_norm in blocked_roots or res_norm.startswith(hermes_norm + os.sep):
            continue
        if len(res.strip("\\/").split(os.sep)) < 2:
            continue
        return res
    return ""


def _compact_workspace_tree(
    scope: dict[str, Any],
    packet: dict[str, Any],
    allowed_paths: list[Any],
    review_paths: list[Any],
    *,
    is_blinded: bool = False,
    limit: int = 12,
    max_depth: int = 2,
) -> list[str]:
    """Return up to `limit` compact workspace-relative files (skipped when is_blinded=True)."""
    if is_blinded or limit <= 0:
        return []
    ws_root = _infer_packet_workspace_root(scope, packet, allowed_paths, review_paths)
    if not ws_root:
        return []
    entries: list[str] = []
    try:
        base_depth = ws_root.rstrip("\\/").count(os.sep)
        for root, dirs, files in os.walk(ws_root):
            dirs[:] = sorted(
                d for d in dirs
                if d not in _SKIP_TREE_DIRS and not d.startswith(".git") and not d.endswith(".egg-info")
            )
            cur_depth = root.rstrip("\\/").count(os.sep) - base_depth
            if cur_depth >= max_depth:
                dirs[:] = []
            rel_dir = os.path.relpath(root, ws_root)
            for fname in sorted(files):
                if fname.endswith((".pyc", ".pyo")):
                    continue
                rel = fname if rel_dir == "." else os.path.join(rel_dir, fname)
                entries.append(rel.replace("\\", "/"))
                if len(entries) >= limit:
                    return entries
    except Exception:
        return entries
    return entries


def compile_work_packet(conn: Any, scope_id: str, step: dict | int) -> str:
    """Compile a self-contained, calm opening context for a coordinator or specialist."""
    step_dict = _step_fetch(conn, scope_id, step) if isinstance(step, int) else dict(step)
    if step_dict is None:
        raise ValueError(f"step {step} not found in scope {scope_id}")

    scope = _bus.scope_get(conn, scope_id) or {}
    vision = _json_loads(scope.get("vision_anchor_json"), {})
    packet = _json_loads(step_dict.get("work_packet_json"), {})

    step_id = int(step_dict.get("step_id") or 0)
    role_profile = str(step_dict.get("role_profile") or "coder")
    profile = get_role_profile(role_profile)
    lane_key = str(step_dict.get("lane_key") or packet.get("lane_key") or step_dict.get("name") or profile.name)
    workstream = str(packet.get("workstream") or "").strip()

    goal = str(vision.get("goal") or "").strip()
    constraints = str(vision.get("constraints") or "").strip()
    acceptance = str(vision.get("acceptance") or "").strip()
    objective = str(packet.get("objective") or packet.get("brief") or step_dict.get("name") or "").strip()
    part_owner = _partition_owner_for_conn(conn, scope, scope_id)
    cur_db_file = _db_for_scope_or_conn(conn, scope_id=scope_id, root_swarm_id=str(scope.get("root_swarm_id") or scope_id))
    scratch_dir = str(
        packet.get("scratch_dir")
        or _lane_scratch_dir(scope_id, lane_key, root_owner_session=part_owner, db_path=cur_db_file)
    ).strip()

    eff = resolve_effective_write_policy(
        profile,
        allowed_paths=packet.get("allowed_paths"),
        read_only=packet.get("read_only"),
    )
    if eff.can_write:
        allowed_paths = list(eff.write_paths) or ["(workspace files)"]
        review_paths: list[Any] = list(packet.get("review_paths") or [])
    else:
        review_paths = list(packet.get("review_paths") or eff.review_paths)
        allowed_paths = []
    is_blinded = bool(getattr(profile, "blinded_review", False) or profile.name == "breaker" or packet.get("is_blinded"))
    out_of_scope = str(packet.get("out_of_scope") or "").strip()
    acceptance_cmd = str(step_dict.get("evidence_cmd") or packet.get("acceptance_cmd") or "").strip()
    failure_delta = "" if is_blinded else str(packet.get("failure_delta") or packet.get("last_failure") or "").strip()

    if is_blinded and objective:
        # Strip persuasive maker commentary so blinded breakers verify purely from spec, diff, and checks
        objective_lines = []
        for ln in objective.splitlines():
            low_ln = ln.strip().lower()
            if low_ln.startswith(("maker summary:", "builder claims:", "author rationale:", "why it works:")):
                break
            objective_lines.append(ln)
        objective = "\n".join(objective_lines).strip()

    # Context pointers from prior explorers in this scope (latest 10, chronological ASC), skipped for blinded review
    context_ptrs: list[str] = []
    if not is_blinded:
        ctx_rows = list(
            conn.execute(
                "SELECT name, body, meta_json FROM artifacts "
                "WHERE scope_id = ? AND type = 'context_pack' ORDER BY id DESC LIMIT 10",
                (scope_id,),
            ).fetchall()
        )
        parent_scope_id = str(scope.get("parent_scope_id") or "").strip()
        if parent_scope_id and len(ctx_rows) < 10:
            need = 10 - len(ctx_rows)
            ctx_rows.extend(
                conn.execute(
                    "SELECT name, body, meta_json FROM artifacts "
                    "WHERE scope_id = ? AND type = 'context_pack' ORDER BY id DESC LIMIT ?",
                    (parent_scope_id, need),
                ).fetchall()
            )
        for r in reversed(ctx_rows):
            rd = dict(r)
            meta = _json_loads(rd.get("meta_json"), {})
            paths = meta.get("paths") or meta.get("files") or ""
            snippet = _clip(str(rd.get("body") or ""), 4000)
            ptr = f"{rd.get('name', 'notes')}" + (f" [{paths}]" if paths else "") + (f": {snippet}" if snippet else "")
            context_ptrs.append(ptr)

    is_non_code = str(
        scope.get("domain_profile")
        or packet.get("domain_profile")
        or _json_loads(scope.get("loop_spec_json"), {}).get("domain_profile")
        or ""
    ).strip().lower() in ("research", "planning", "design", "writing", "ops")
    ro_shell_line = (
        "- Read-only assignment: do NOT write or modify files, redirect shell output, or launch background '&' commands.\n"
        if not eff.can_write
        else ""
    )

    worker_comm_tip = (
        "- Prefer patch for targeted edits to existing files; post blockers via hive_post if anything stalls.\n"
        if eff.can_write
        else "- Post blockers via hive_post if anything stalls.\n"
    )

    is_child_lead = is_coordinator_role(profile.name) and bool(scope.get("parent_scope_id"))
    if is_child_lead:
        header = (
            f"You are @{lane_key} ({profile.name}) coordinating this sub-swarm. "
            "Report ONLY to your parent @coordinator (never to Primary or the user directly); "
            "specialists collaborate with you on this sub-swarm's board."
        )
        impl_noun = "work files" if is_non_code else "application implementation files"
        guidance = (
            "How your sub-swarm works:\n"
            "- Split domain work across focused specialists via hive_spawn(name, role, brief, paths, workstream) "
            "with disjoint paths (or hive_task for structured sub-tasks) so two writers never edit the same file.\n"
            "- Launch several specialists at once with ONE hive_spawn(workers=[{name, role, brief, paths}, ...]) call "
            "(one hive_spawn per tool call; avoid batching multiple entries inside a single tool_call).\n"
            f"- Keep your focus on domain integration, contracts, and unblocking specialists — leave {impl_noun} to specialists.\n"
            "- Mentioning @name in hive_post wakes parked teammates or steers active ones; attach screenshots, logs, or diffs via attachments=[...].\n"
            "- Ending your turn cleanly parks your session automatically; you will wake whenever a specialist posts or submits.\n"
            "- Have a separate verifier, breaker, or hive_review inspect completed work (PASS) before wrapping up; "
            "record shared contracts in hive_memory and deliverables in hive_artifact.\n"
            "- Shut down any temporary background servers or browsers, retire finished specialists via hive_scope(action='retire', target='@name'), "
            "and call hive_scope(action='close', summary=..., attachments=[...]) to roll verified proof up to parent @coordinator.\n"
            "- Read recent messages with hive_inbox(). If blocked on cross-domain scope or trade-offs, escalate to parent via hive_post(to='coordinator', decision=True, message=...)."
        )
    elif is_coordinator_role(profile.name):
        header = (
            f"You are @{lane_key} ({profile.name}) coordinating this team. "
            "Primary handles vision and alignment with the user; specialists and helpers collaborate with you on the shared board."
        )
        impl_noun = "work files" if is_non_code else "application implementation files"
        guidance = (
            "How your team works:\n"
            "- Split independent work across focused single-role specialists via hive_spawn(name, role, brief, paths, workstream) "
            "with disjoint paths (or hive_task for dependencies) so two writers never edit the same file. Pass complete, self-contained briefs.\n"
            "- Launch fast: keep any initial contract or spec concise (about 4 KB at most; delegate deep architecture to an "
            "`architect` or `planner`) and start the whole first wave in ONE hive_spawn(workers=[{name, role, brief, paths}, ...]) call "
            "(one hive_spawn per tool call; avoid batching multiple entries inside a single tool_call).\n"
            "- On large or multi-domain builds, delegate with Coordinator Helpers to keep context crisp: launch `planner` for specs/DAGs, "
            "`secretary` for board/artifact digests, or nested domain `lead` sub-swarms via hive_scope(action='open', parent_scope_id=..., parent_step_id=...) -> hive_spawn(scope_id=child_id, role='lead', ...).\n"
            f"- Keep your focus on shared specs, contracts, unblocking teammates, and integration — leave {impl_noun} to specialists.\n"
            "- Mentioning @name in hive_post wakes parked teammates or steers active ones; attach screenshots, logs, or diffs via attachments=[...].\n"
            "- Ending your turn cleanly parks your session automatically; you will wake whenever a teammate posts to you "
            "or submits finished work.\n"
            "- Independent QA is required before closing writer deliverables: have a separate verifier/breaker/critic record PASS (or converge a hive_review), "
            "store verified contracts in hive_memory and deliverables in hive_artifact.\n"
            "- Shut down any temporary background servers or browsers started for checks, retire finished teammates via hive_scope(action='retire', target='@name'), "
            "and close via hive_scope(action='close', summary=..., attachments=[...]) with complete proof. If Primary pushes back gaps via hive_post, the scope reopens and wakes you cleanly.\n"
            "- Read recent messages with hive_inbox(). If blocked on a product trade-off, escalate via hive_post(to='primary', decision=True, message=...)."
        )
    elif profile.can_judge:
        target_hint = str(packet.get("verify_of_lane") or packet.get("target") or "").strip().lstrip("@")
        target_part = f", target='@{target_hint}'" if target_hint else ""
        header = f"You are @{lane_key} ({profile.name})."
        blind_note = (
            "- Blinded review: rely strictly on the specification, deliverables/diff, and live checks (run adversarial edge cases yourself without trusting peer summaries).\n"
            if is_blinded
            else "- Inspect the deliverables independently without editing owned work files and run relevant verification checks.\n"
        )
        scratch_line = (
            ro_shell_line
            if not eff.can_write
            else f"- Use {scratch_dir} for any temporary scripts or screenshots, "
        )
        guidance = (
            "How to finish:\n"
            + blind_note
            + scratch_line
            + ("submit your findings via " if not eff.can_write else "and submit your findings via ")
            + f"hive_submit(outcome='pass'|'fail'|'needs_info'{target_part}, summary=..., evidence=[...], attachments=[...]).\n"
            "- If you hit a blocker or need missing context, ask via hive_post(to='coordinator', decision=True, message=...).\n"
            "- Ending your turn waits for updates until someone addresses you."
        )
    elif profile.name in ("briefer", "researcher", "librarian", "analyst", "synthesizer", "strategist", "planner"):
        header = f"You are @{lane_key} ({profile.name})."
        files_part = ", files=[...]" if eff.can_write else ""
        guidance = (
            "How to finish:\n"
            + ("- Write findings or notes only inside your owned paths.\n" if eff.can_write else ro_shell_line)
            + f"- Check hive_memory(action='query') first, record verified facts with hive_memory(action='put', key=..., value=...), and submit a concise summary{(' and modified file paths' if eff.can_write else '')} via hive_submit(outcome='done', summary=...{files_part}).\n"
            + worker_comm_tip
            + "- If you need a decision, ask via hive_post(to='coordinator', decision=True, message=...).\n"
            "- Ending your turn pauses your session until needed."
        )
    else:
        header = f"You are @{lane_key} ({profile.name})."
        ev_part = ", evidence=[...]" if (acceptance_cmd or profile.requires_evidence_by_default) else ""
        check_step = "run verification checks after your edits, " if (acceptance_cmd or profile.requires_evidence_by_default) else ""
        temp_noun = "notes or assets" if is_non_code else "logs or test scripts"
        guidance = (
            "How to finish:\n"
            + (
                f"- Stay inside your owned paths (use {scratch_dir} for any temporary {temp_noun}), "
                if eff.can_write
                else ro_shell_line
            )
            + f"{check_step}and call hive_submit(outcome='done'|'fail'|'blocked', summary=..., files=[...]{ev_part}).\n"
            + worker_comm_tip
            + "- Read shared commands/contracts with hive_memory(action='query'), message teammates with hive_post(to='@name', message=...), or set decision=True if blocked.\n"
            "- Ending your turn pauses your session until someone addresses you."
        )

    lines: list[str] = [header]
    if workstream:
        lines.append(f"Workstream: {workstream}")
    if goal and goal != objective:
        lines.append(f"Goal:\n{goal}")
    if objective:
        lines.append(f"Assignment:\n{objective}")
    if constraints:
        lines.append(f"Constraints:\n{constraints}")
    if acceptance:
        lines.append(f"Acceptance:\n{acceptance}")
    if eff.can_write:
        lines.append(f"Editable paths: {', '.join(str(p) for p in allowed_paths[:16])}")
    else:
        if review_paths:
            lines.append(f"Review scope (read-only): {', '.join(str(p) for p in review_paths[:16])}")
        else:
            lines.append("Write permissions: read-only (do not modify files)")
    if scratch_dir:
        lines.append(f"Scratch directory: {scratch_dir}")
    if out_of_scope:
        lines.append(f"Out of scope: {out_of_scope}")
    if acceptance_cmd:
        lines.append(f"Checks: {acceptance_cmd}")
    if failure_delta:
        lines.append(f"Prior feedback:\n{failure_delta}")
    if context_ptrs:
        lines.append("Shared notes:\n" + "\n".join(f"- {ptr}" for ptr in context_ptrs))
    fact_lines = _compact_packet_facts(conn, scope_id, limit=12)
    if fact_lines:
        lines.append("Active hive_memory facts:\n" + "\n".join(fact_lines))
    if not is_blinded and _runtime_cfg_flag(None, "playbooks_opt_in", False) and _playbooks is not None:
        with contextlib.suppress(Exception):
            pb_db = os.path.join(os.path.dirname(str(cur_db_file)), "playbooks.db") if cur_db_file else ""
            if not pb_db and callable(getattr(_playbooks, "default_playbooks_db_path", None)):
                pb_db = str(_playbooks.default_playbooks_db_path())
            dom_pb = str(scope.get("domain_pack") or scope.get("domain_profile") or "general").strip()
            sel_fn = getattr(_playbooks, "select_active_rules", None)
            san_fn = getattr(_playbooks, "sanitize_playbook_guidance", None)
            if pb_db and callable(sel_fn):
                rules = list(sel_fn(pb_db, dom_pb, stack_tags=None, max_rules=3, max_tokens=120) or [])
                pb_bullets: list[str] = []
                for r_pb in rules[:3]:
                    g_txt = str((r_pb.get("guidance") if isinstance(r_pb, dict) else r_pb) or "").strip()
                    if callable(san_fn):
                        g_txt = str(san_fn(g_txt) or "").strip()
                    if g_txt:
                        pb_bullets.append(f"- {g_txt[:150]}")
                if pb_bullets:
                    lines.append("Opt-in playbook tips:\n" + "\n".join(pb_bullets))
    # v21.0.0 role-specific speed & ergonomics guidance
    wt_pkt = str(packet.get("worktree_path") or "").strip()
    if eff.can_write and wt_pkt:
        lines.append("- Worktree writer: hive_submit auto-commits & enqueues your worktree branch cleanly (no manual git commit ceremony required).")
    if profile.name in ("verifier", "critic", "auditor"):
        lines.append(f"- QA runtime: Run project .venv python/pytest with PYTHONDONTWRITEBYTECODE=1 -p no:cacheprovider -o cache_dir={scratch_dir or '<own_scratch>'}.")
    if profile.name in ("auditor", "researcher"):
        lines.append("- Read-only project tree: write reports/CSVs/scripts to your Scratch directory and publish via hive_artifact(action='publish', path=...) or hive_submit(attachments=[...]).")
    if profile.name in ("synthesizer", "briefer", "documenter"):
        lines.append("- Editing docs: Use patch (not write_file) on existing files unless read in full.")
    tree_entries = _compact_workspace_tree(
        scope, packet, allowed_paths, review_paths, is_blinded=is_blinded, limit=12, max_depth=2
    )
    if tree_entries:
        lines.append("Workspace files:\n" + ", ".join(tree_entries))
    lines.append(
        "Tool hygiene: Do NOT call tool_search or tool_describe for hive_* unless a call fails; "
        "use patch on existing files unless read in full, and stop background processes with process_manage(action='kill')."
    )
    lines.append(guidance)
    if is_coordinator_role(profile.name) and not bool(scope.get("parent_scope_id")):
        lines.append(
            "Coordinator scaling & lifecycle rules:\n"
            "- Use 3-Tier QA (Tier 1 targeted author check -> hive_scope(action='integrate') -> Tier 2 single integrated verifier/critic gate), pre-wire edges_json for QA->Fix cycles, and advance epochs via campaign_next_epoch.\n"
            "- On Wave 1, record host runtime paths (Python/Node/Playwright) via hive_memory(action='set', key='env_runtime', ...) so QA never wastes turns creating venvs.\n"
            "- For complex topologies, non-SWE domains, or 10+ agent @lead pods, load on demand via skill_view('swarm', file_path='references/topologies.md' | 'references/domain-playbooks.md' | 'references/qa-and-verification.md').\n"
            "- If >= 6 lanes, >= 2 distinct domains, or reopened feedback arises, consider Coordinator Helpers "
            "(@planner / @lead via parent_scope_id / @secretary) rather than serializing all rounds alone.\n"
            "- Reuse warm teammates on follow-up rounds with hive_spawn(name='existing', role=..., brief=...) "
            "instead of spawning throwaway clones.\n"
            "- Retire finished teammates in one batch via hive_scope(action='retire', target='all_settled') (or targets=[...])."
        )
    elif profile.can_judge or profile.name in ("verifier", "critic", "breaker", "auditor"):
        lines.append(
            "Verification & inspection discipline:\n"
            "- Cross-implementation & non-preset checks: test fresh user-constructed edge cases and cross-module parity directly instead of trusting preset fixtures alone.\n"
            "- Whenever screenshot or image artifacts exist (type='screenshot' or image/*), inspect them with vision_analyze before judging; never submit a blind PASS without visual inspection."
        )

    text = "\n\n".join(lines)
    return text if len(text) <= WORK_PACKET_MAX_CHARS else _clip(text, WORK_PACKET_MAX_CHARS)


_SECRET_INCLUDE_RE = re.compile(r"(?:^|[\\/])(?:\.env(?:\.|$)|\.git(?:[\\/]|$)|.*(?:secret|credential|private_key).*|\S+\.(?:pem|key|pfx|p12)$)", re.IGNORECASE)


def _safe_wt_slug(val: str, fallback: str = "lane") -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in "-_") else "_" for ch in str(val or "").strip())
    return cleaned.strip("_-") or fallback


def _run_git(cwd: str | os.PathLike[str], args: list[str], *, timeout: int = 20) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _worktree_dir_for_lane(
    bus_root: str | os.PathLike[str],
    scope_id: str,
    lane_name: str,
    *,
    allow_existing_legacy: bool = True,
) -> tuple[str, bool]:
    """Return ``(wt_dir, is_hashed)``, hashing long paths under ``<bus_root>/wt/<hash>`` for Windows MAX_PATH."""
    b_abs = str(_path_utils.norm_abs_path(bus_root))
    sc_slug = _safe_wt_slug(scope_id, "scope")
    ln_slug = _safe_wt_slug(lane_name, "lane")
    legacy_dir = os.path.join(b_abs, "worktrees", sc_slug, ln_slug)
    if allow_existing_legacy and (
        os.path.isdir(os.path.join(legacy_dir, ".git"))
        or os.path.isfile(os.path.join(legacy_dir, ".git"))
        or os.path.isdir(legacy_dir)
    ):
        return legacy_dir, False
    digest = hashlib.sha256(f"{scope_id}\0{lane_name}".encode("utf-8")).hexdigest()[:12]
    short_dir = os.path.join(b_abs, "wt", digest)
    if os.path.isdir(os.path.join(short_dir, ".git")) or os.path.isfile(os.path.join(short_dir, ".git")):
        return short_dir, True
    if (
        (os.name == "nt" and len(legacy_dir) > 140)
        or len(legacy_dir) > 180
        or len(sc_slug) > 48
        or len(ln_slug) > 48
    ):
        return short_dir, True
    return legacy_dir, False


def _write_wt_sidecar(wt_dir: str, scope_id: str, lane_name: str, branch_name: str) -> None:
    with contextlib.suppress(Exception):
        meta_path = f"{os.path.abspath(wt_dir)}.meta.json"
        with open(meta_path, "w", encoding="utf-8") as fh:
            json.dump({"scope_id": str(scope_id), "lane_name": str(lane_name), "branch_name": str(branch_name)}, fh)


def provision_worker_worktree(
    project_root: str | os.PathLike[str],
    bus_root: str | os.PathLike[str],
    scope_id: str,
    lane_name: str,
    base_sha: str = "",
) -> dict[str, Any]:
    """Provision an isolated git worktree under `<bus_root>/worktrees/<scope>/<lane>` or `<bus_root>/wt/<hash>`."""
    proj = str(_path_utils.norm_abs_path(project_root)) if str(project_root or "").strip() else ""
    if not proj or not os.path.isdir(proj):
        return {"ok": False, "fallback": "shared_claims", "reason": "project_root directory missing"}
    try:
        chk = _run_git(proj, ["rev-parse", "--is-inside-work-tree"])
    except Exception as exc:
        return {"ok": False, "fallback": "shared_claims", "reason": f"git unavailable: {exc}"}
    if chk.returncode != 0 or chk.stdout.strip().lower() != "true":
        return {"ok": False, "fallback": "shared_claims", "reason": "not a git repository"}

    head_proc = _run_git(proj, ["rev-parse", base_sha or "HEAD"])
    if head_proc.returncode != 0 or not head_proc.stdout.strip():
        return {"ok": False, "fallback": "shared_claims", "reason": "no valid base commit (empty repo)"}
    resolved_base = head_proc.stdout.strip()

    sc_slug = _safe_wt_slug(scope_id, "scope")
    ln_slug = _safe_wt_slug(lane_name, "lane")
    branch_name = f"swarm/{sc_slug}/{ln_slug}"
    wt_dir, is_hashed = _worktree_dir_for_lane(bus_root, scope_id, lane_name)
    os.makedirs(os.path.dirname(wt_dir), exist_ok=True)

    if os.path.isdir(os.path.join(wt_dir, ".git")) or os.path.isfile(os.path.join(wt_dir, ".git")):
        if is_hashed:
            _write_wt_sidecar(wt_dir, scope_id, lane_name, branch_name)
        return {
            "ok": True,
            "mode": "worktree",
            "worktree_path": wt_dir.replace("\\", "/"),
            "branch_name": branch_name,
            "base_sha": resolved_base,
            "reused": True,
        }

    add_proc = _run_git(proj, ["worktree", "add", "-B", branch_name, wt_dir, resolved_base])
    if add_proc.returncode != 0:
        return {
            "ok": False,
            "fallback": "shared_claims",
            "reason": (add_proc.stderr or add_proc.stdout or "git worktree add failed").strip()[:300],
        }
    if is_hashed:
        _write_wt_sidecar(wt_dir, scope_id, lane_name, branch_name)

    # Hydrate heavy deps via safe junction/symlink + .worktreeinclude (never copying secrets).
    for dep_name in ("node_modules", ".venv"):
        src_dep = str(_path_utils.norm_abs_path(os.path.join(proj, dep_name)))
        dst_dep = str(_path_utils.norm_abs_path(os.path.join(wt_dir, dep_name)))
        if (
            os.path.isdir(src_dep)
            and not os.path.exists(dst_dep)
            and not _path_utils.has_reparse_or_symlink_ancestor(src_dep)
        ):
            with contextlib.suppress(Exception):
                if os.name == "nt":
                    subprocess.run(["cmd", "/c", "mklink", "/J", dst_dep, src_dep], capture_output=True, check=False)
                else:
                    os.symlink(src_dep, dst_dep)
    inc_file = os.path.join(proj, ".worktreeinclude")
    if os.path.isfile(inc_file):
        with contextlib.suppress(Exception):
            for raw_ln in open(inc_file, encoding="utf-8", errors="ignore"):
                rel = raw_ln.strip()
                if not rel or rel.startswith("#") or ".." in rel.replace("\\", "/").split("/"):
                    continue
                if _SECRET_INCLUDE_RE.search(rel) or _path_utils.has_ntfs_ads_or_trailing_junk(rel):
                    continue
                src_p = os.path.join(proj, rel)
                dst_p = os.path.join(wt_dir, rel)
                if os.path.isfile(src_p) and not os.path.exists(dst_p):
                    os.makedirs(os.path.dirname(dst_p), exist_ok=True)
                    shutil.copy2(src_p, dst_p)

    return {
        "ok": True,
        "mode": "worktree",
        "worktree_path": wt_dir.replace("\\", "/"),
        "branch_name": branch_name,
        "base_sha": resolved_base,
        "reused": False,
    }


def enqueue_and_rebase_worktree(
    conn: Any,
    scope_id: str,
    step_id: int,
    lane_name: str,
    branch_name: str,
    worktree_path: str,
    project_root: str,
    bus_root: str,
    base_sha: str = "",
) -> dict[str, Any]:
    """Enqueue completed worker branch and attempt fast-path integration onto swarm/<scope>/integrate."""
    enq_fn = getattr(_bus, "merge_queue_enqueue", None)
    upd_fn = getattr(_bus, "merge_queue_update", None)
    q_row = enq_fn(conn, scope_id, int(step_id), lane_name, branch_name, base_sha, state="queued") if callable(enq_fn) else {"id": 0}
    qid = int((q_row or {}).get("id") or 0)
    proj = str(_path_utils.norm_abs_path(project_root)) if str(project_root or "").strip() else ""
    if not (proj and os.path.isdir(proj) and branch_name):
        return {"ok": False, "state": "queued", "queue_id": qid}

    sc_slug = _safe_wt_slug(scope_id, "scope")
    int_branch = f"swarm/{sc_slug}/integrate"
    int_wt, int_hashed = _worktree_dir_for_lane(bus_root, scope_id, "_integrate")
    os.makedirs(os.path.dirname(int_wt), exist_ok=True)

    if not os.path.isdir(int_wt):
        chk_int = _run_git(proj, ["rev-parse", "--verify", int_branch])
        if chk_int.returncode != 0:
            _run_git(proj, ["branch", int_branch, base_sha or "HEAD"])
        _run_git(proj, ["worktree", "add", int_wt, int_branch])
    if int_hashed:
        _write_wt_sidecar(int_wt, scope_id, "_integrate", int_branch)

    # Commit any dirty tracked/untracked changes inside worker worktree first if needed
    if worktree_path and os.path.isdir(worktree_path):
        st = _run_git(worktree_path, ["status", "--porcelain"])
        if st.returncode == 0 and st.stdout.strip():
            _run_git(worktree_path, ["add", "-A"])
            _run_git(worktree_path, ["commit", "-m", f"swarm({lane_name}): submit step #{step_id}"])

    m_proc = _run_git(int_wt, ["merge", "--no-edit", branch_name])
    if m_proc.returncode == 0:
        if qid and callable(upd_fn):
            upd_fn(conn, qid, state="merged", resolution_summary=f"Fast-path integrated {branch_name} onto {int_branch}")
        return {"ok": True, "state": "merged", "queue_id": qid, "integrate_branch": int_branch}

    cf_proc = _run_git(int_wt, ["diff", "--name-only", "--diff-filter=U"])
    conflict_files = [ln.strip() for ln in (cf_proc.stdout or "").splitlines() if ln.strip()]
    _run_git(int_wt, ["merge", "--abort"])
    if qid and callable(upd_fn):
        upd_fn(
            conn,
            qid,
            state="conflict",
            conflict_files=conflict_files,
            resolution_summary=f"Conflict integrating {branch_name} onto {int_branch}; refinery required",
        )
    return {
        "ok": False,
        "state": "conflict",
        "queue_id": qid,
        "branch_name": branch_name,
        "integrate_branch": int_branch,
        "conflict_files": conflict_files,
        "refinery_packet": {
            "lane_name": lane_name,
            "branch_name": branch_name,
            "integrate_branch": int_branch,
            "conflict_files": conflict_files,
            "queue_id": qid,
        },
    }


def _remove_single_worktree(project_root: str, wt_dir: str, branch_name: str = "") -> None:
    if not wt_dir:
        return
    if project_root and os.path.isdir(project_root):
        _run_git(project_root, ["worktree", "remove", "--force", wt_dir])
    shutil.rmtree(wt_dir, ignore_errors=True)
    sidecar = f"{os.path.abspath(wt_dir)}.meta.json"
    if os.path.isfile(sidecar):
        with contextlib.suppress(OSError):
            os.remove(sidecar)
    if branch_name and project_root and os.path.isdir(project_root):
        _run_git(project_root, ["branch", "-D", branch_name])


def cleanup_scope_worktrees(
    project_root: str | os.PathLike[str],
    bus_root: str | os.PathLike[str],
    scope_id: str,
    *,
    conn: Any = None,
) -> dict[str, Any]:
    """Collect any pending worktree handbacks (when conn given) and remove all worktrees for scope_id."""
    proj = str(_path_utils.norm_abs_path(project_root)) if str(project_root or "").strip() else ""
    b_abs = str(_path_utils.norm_abs_path(bus_root))
    sc_slug = _safe_wt_slug(scope_id, "scope")
    wt_root = os.path.join(b_abs, "worktrees", sc_slug)
    hashed_root = os.path.join(b_abs, "wt")
    removed: list[str] = []

    if conn is not None:
        with contextlib.suppress(Exception):
            _collect_scope_worktree_handbacks(conn, scope_id, project_root=proj)

    if os.path.isdir(wt_root):
        for entry in os.listdir(wt_root):
            sub = os.path.join(wt_root, entry)
            _remove_single_worktree(proj, sub)
            removed.append(sub.replace("\\", "/"))
        shutil.rmtree(wt_root, ignore_errors=True)

    if os.path.isdir(hashed_root):
        branch_prefix = f"swarm/{sc_slug}/"
        for entry in os.listdir(hashed_root):
            if entry.endswith(".meta.json"):
                continue
            sub = os.path.join(hashed_root, entry)
            if not os.path.isdir(sub):
                continue
            matches_scope = False
            meta_p = f"{sub}.meta.json"
            if os.path.isfile(meta_p):
                meta = _json_loads(open(meta_p, encoding="utf-8", errors="ignore").read(), {})
                if str(meta.get("scope_id") or "") == str(scope_id):
                    matches_scope = True
            if not matches_scope:
                br_proc = _run_git(sub, ["rev-parse", "--abbrev-ref", "HEAD"])
                if br_proc.returncode == 0 and br_proc.stdout.strip().startswith(branch_prefix):
                    matches_scope = True
            if matches_scope:
                _remove_single_worktree(proj, sub)
                removed.append(sub.replace("\\", "/"))

    if proj and os.path.isdir(proj):
        _run_git(proj, ["worktree", "prune"])
    return {"ok": True, "removed": removed, "count": len(removed)}


_HANDBACK_EXTS = frozenset({".png", ".jpg", ".jpeg", ".svg", ".pdf", ".html", ".json", ".log", ".md", ".csv"})
_HANDBACK_SKIP_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache"})
_HANDBACK_DEFAULT_MAX_BYTES = 20 * 1024 * 1024


def _classify_handback_kind(ext: str) -> str:
    low = (ext or "").lower()
    if low in (".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif"):
        return "screenshot"
    if low in (".patch", ".diff"):
        return "diff"
    if low == ".log":
        return "log"
    if low in (".md", ".html", ".pdf", ".csv", ".json", ".txt", ".rst"):
        return "report"
    return "file"


def _handback_skip_rel(rel: str) -> bool:
    clean = str(rel or "").strip().replace("\\", "/").lstrip("./")
    if not clean or clean in (".", ".."):
        return True
    parts = [p for p in clean.split("/") if p]
    if not parts or any(p in _HANDBACK_SKIP_DIRS for p in parts) or ".." in parts:
        return True
    if _SECRET_INCLUDE_RE.search(clean) or _path_utils.has_ntfs_ads_or_trailing_junk(clean):
        return True
    return False


def _git_changed_rel_paths(wt_abs: str, base_sha: str = "") -> tuple[bool, list[str]]:
    """Collect modified/untracked/ignored deliverable paths via git status + git diff."""
    chk = _run_git(wt_abs, ["rev-parse", "--is-inside-work-tree"])
    if chk.returncode != 0 or chk.stdout.strip().lower() != "true":
        return False, []

    rel_paths: list[str] = []
    seen: set[str] = set()

    def _add_rel(candidate: str) -> None:
        c = str(candidate or "").strip().replace("\\", "/").lstrip("./")
        if not c or _handback_skip_rel(c):
            return
        if c not in seen:
            seen.add(c)
            rel_paths.append(c)

    st_proc = subprocess.run(
        ["git", "-C", wt_abs, "status", "--porcelain=v1", "-z", "-uall", "--ignored"],
        capture_output=True,
        timeout=20,
        check=False,
    )
    if st_proc.returncode == 0 and st_proc.stdout:
        tokens = st_proc.stdout.decode("utf-8", errors="replace").split("\x00")
        idx = 0
        while idx < len(tokens):
            tok = tokens[idx]
            idx += 1
            if len(tok) < 4:
                continue
            xy = tok[:2]
            raw_rel = tok[3:]
            if "R" in xy or "C" in xy:
                # Rename/copy emits the source path as the next NUL token
                idx += 1
            if "D" in xy and xy.strip() in ("D", "DD", "AD", "MD", "RD"):
                continue
            norm_rel = raw_rel.replace("\\", "/")
            if norm_rel.endswith("/"):
                dir_clean = norm_rel.rstrip("/")
                if not _handback_skip_rel(dir_clean):
                    sub_abs = os.path.join(wt_abs, dir_clean)
                    if os.path.isdir(sub_abs) and not _path_utils.is_symlink_or_reparse(sub_abs):
                        for r_root, r_dirs, r_files in os.walk(sub_abs):
                            r_dirs[:] = [
                                d for d in r_dirs
                                if d not in _HANDBACK_SKIP_DIRS
                                and not _path_utils.is_symlink_or_reparse(os.path.join(r_root, d))
                            ]
                            for fn in sorted(r_files):
                                fp = os.path.join(r_root, fn)
                                _add_rel(os.path.relpath(fp, wt_abs))
            else:
                _add_rel(norm_rel)

    if base_sha:
        diff_proc = subprocess.run(
            ["git", "-C", wt_abs, "diff", "--name-only", "-z", "--diff-filter=ACMR", f"{base_sha}..HEAD"],
            capture_output=True,
            timeout=20,
            check=False,
        )
        if diff_proc.returncode == 0 and diff_proc.stdout:
            for raw_rel in diff_proc.stdout.decode("utf-8", errors="replace").split("\x00"):
                if raw_rel:
                    _add_rel(raw_rel)

    return True, rel_paths


def collect_worktree_handback_files(
    conn: Any,
    scope_id: str,
    step_id: int,
    lane_name: str,
    wt_path: str,
    started_ts: float = 0.0,
    *,
    project_root: str = "",
    base_sha: str = "",
    max_file_bytes: int | None = None,
) -> list[dict[str, Any]]:
    """Collect changed/created worktree deliverable files via git status/diff, publish to CAS, and mirror."""
    if not wt_path or not os.path.isdir(wt_path):
        return []
    wt_abs = str(_path_utils.norm_abs_path(wt_path))
    step_row = _step_fetch(conn, scope_id, int(step_id)) if (conn is not None and step_id) else None
    step_pkt = _json_loads((step_row or {}).get("work_packet_json"), {})
    resolved_base = str(base_sha or step_pkt.get("base_sha") or "").strip()
    if not resolved_base and conn is not None:
        sc_row = _bus.scope_get(conn, scope_id) or {}
        resolved_base = str(_json_loads(sc_row.get("loop_spec_json"), {}).get("base_sha") or "").strip()

    if max_file_bytes is None:
        cfg_max = _read_config_value(None, "worktree_handback_max_file_bytes", default=None)
        eff_max_bytes = _path_utils.clamp_nonneg_int(cfg_max, _HANDBACK_DEFAULT_MAX_BYTES, allow_zero_unlimited=True)
    else:
        eff_max_bytes = _path_utils.clamp_nonneg_int(max_file_bytes, _HANDBACK_DEFAULT_MAX_BYTES, allow_zero_unlimited=True)

    is_git, git_rels = _git_changed_rel_paths(wt_abs, base_sha=resolved_base)
    if not is_git:
        git_rels = []
        for root, dirs, files in os.walk(wt_abs):
            dirs[:] = [
                d for d in sorted(dirs)
                if d not in _HANDBACK_SKIP_DIRS and not _path_utils.is_symlink_or_reparse(os.path.join(root, d))
            ]
            for fname in sorted(files):
                rel_cand = os.path.relpath(os.path.join(root, fname), wt_abs).replace("\\", "/")
                if not _handback_skip_rel(rel_cand):
                    git_rels.append(rel_cand)

    prev_entries: dict[str, dict[str, Any]] = {}
    for prev in (step_pkt.get("handback_files") or []):
        if isinstance(prev, dict) and prev.get("rel_path"):
            prev_entries[str(prev["rel_path"])] = dict(prev)

    collected: list[dict[str, Any]] = []
    art_fn = getattr(_bus, "artifact_add", None)
    proj_abs = str(_path_utils.norm_abs_path(project_root)) if (project_root and os.path.isdir(project_root)) else ""

    for rel in git_rels:
        if _handback_skip_rel(rel):
            continue
        fpath = os.path.join(wt_abs, rel)
        if not os.path.isfile(fpath):
            continue
        if _path_utils.is_symlink_or_reparse(fpath) or not _path_utils.is_within_root(fpath, wt_abs, resolve_symlinks=True):
            continue
        try:
            st = os.stat(fpath)
            if eff_max_bytes > 0 and st.st_size > eff_max_bytes:
                continue
        except OSError:
            continue

        ext = os.path.splitext(fpath)[1].lower()
        prev_rec = prev_entries.get(rel)
        if (
            prev_rec is not None
            and int(prev_rec.get("size") or -1) == int(st.st_size)
            and abs(float(prev_rec.get("mtime") or 0.0) - float(st.st_mtime)) < 0.01
            and int(prev_rec.get("artifact_id") or 0) > 0
        ):
            art_id = int(prev_rec["artifact_id"])
        else:
            art_id = 0
            if callable(art_fn) and conn is not None:
                with contextlib.suppress(Exception):
                    kind = _classify_handback_kind(ext)
                    a_res = art_fn(
                        conn,
                        scope_id,
                        lane_name,
                        rel,
                        type_value=kind,
                        meta={"path": fpath.replace("\\", "/"), "rel_path": rel, "worktree_handback": True},
                        step_id=int(step_id),
                    )
                    art_id = int((a_res or {}).get("id") or 0)
        mirrored = ""
        if proj_abs:
            dest = os.path.join(proj_abs, rel)
            if (
                _path_utils.norm_case_key(dest) != _path_utils.norm_case_key(fpath)
                and _path_utils.is_within_root(dest, proj_abs)
                and not _path_utils.has_reparse_or_symlink_ancestor(os.path.dirname(dest))
            ):
                with contextlib.suppress(Exception):
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    shutil.copy2(fpath, dest)
                    mirrored = dest.replace("\\", "/")
        collected.append(
            {
                "rel_path": rel,
                "src": fpath.replace("\\", "/"),
                "artifact_id": art_id,
                "mirrored": mirrored,
                "size": int(st.st_size),
                "mtime": float(st.st_mtime),
            }
        )

    if collected and conn is not None and step_id:
        merged_map = dict(prev_entries)
        for item in collected:
            merged_map[item["rel_path"]] = item
        with contextlib.suppress(Exception):
            _update_step_packet(conn, scope_id, int(step_id), {"handback_files": list(merged_map.values())})
    return collected


def _collect_scope_worktree_handbacks(conn: Any, scope_id: str, *, project_root: str = "") -> list[dict[str, Any]]:
    """Harvest deliverables from all active/submitted/stopped worktrees in scope_id before cleanup."""
    if conn is None or not scope_id:
        return []
    seen_wts: set[str] = set()
    harvested: list[dict[str, Any]] = []
    steps = _steps_in_scope(conn, scope_id)
    roster = _bus.roster_list(conn, scope_id) if hasattr(_bus, "roster_list") else []
    roster_wt = {
        str(r.get("child_session") or ""): str(r.get("worktree_path") or "").strip()
        for r in roster
        if str(r.get("worktree_path") or "").strip()
    }
    for st in steps:
        pkt = _json_loads(st.get("work_packet_json"), {})
        cs = str(st.get("child_session") or "")
        wt_p = str(pkt.get("worktree_path") or roster_wt.get(cs) or "").strip()
        if not wt_p or not os.path.isdir(wt_p):
            continue
        wt_k = _path_utils.norm_case_key(wt_p)
        if wt_k in seen_wts:
            continue
        seen_wts.add(wt_k)
        lane = str(st.get("lane_key") or st.get("name") or cs or f"step-{st.get('step_id')}")
        harvested.extend(
            collect_worktree_handback_files(
                conn,
                scope_id,
                int(st.get("step_id") or 0),
                lane,
                wt_p,
                float(st.get("started_ts") or 0.0),
                project_root=project_root,
                base_sha=str(pkt.get("base_sha") or ""),
            )
        )
    for r in roster:
        wt_p = str(r.get("worktree_path") or "").strip()
        if not wt_p or not os.path.isdir(wt_p):
            continue
        wt_k = _path_utils.norm_case_key(wt_p)
        if wt_k in seen_wts:
            continue
        seen_wts.add(wt_k)
        lane = str(r.get("role_name") or r.get("child_session") or "lane")
        harvested.extend(
            collect_worktree_handback_files(
                conn,
                scope_id,
                0,
                lane,
                wt_p,
                float(r.get("started_ts") or 0.0),
                project_root=project_root,
            )
        )
    return harvested


def integrate_scope_worktrees(
    store: Any,
    scope_id: str,
    *,
    bus_root: str = "",
    project_root: str = "",
) -> dict[str, Any]:
    """Collect pre-cleanup worktree handbacks, drain merge_queue onto integrate branch, and mirror files."""
    c = getattr(store, "conn", None) or (store if hasattr(store, "execute") else None)
    close_c = False
    if c is None and isinstance(store, (str, os.PathLike)):
        c = _bus.connect(str(store))
        close_c = True
    if c is None:
        return {"ok": False, "error": "no store connection for integrate_scope_worktrees"}
    try:
        proj = str(_path_utils.norm_abs_path(project_root)) if project_root else ""
        if not proj:
            sc_row = _bus.scope_get(c, scope_id) or {}
            lp = _json_loads(sc_row.get("loop_spec_json"), {})
            raw_proj = str((lp.get("project_root") or lp.get("cwd") or "") if isinstance(lp, dict) else "").strip()
            proj = str(_path_utils.norm_abs_path(raw_proj)) if raw_proj else ""

        _collect_scope_worktree_handbacks(c, scope_id, project_root=proj)

        mq_list = getattr(_bus, "merge_queue_list", None)
        mq_upd = getattr(_bus, "merge_queue_update", None)
        if not callable(mq_list):
            return {"ok": True, "scope_id": scope_id, "merged": [], "conflicts": [], "note": "merge_queue unavailable"}
        rows = list(mq_list(c, scope_id, limit=200) or [])
        queued = [r for r in rows if str(r.get("state") or "").lower() in ("queued", "pending")]
        existing_conflicts = [r for r in rows if str(r.get("state") or "").lower() == "conflict"]
        sc_slug = _safe_wt_slug(scope_id, "scope")
        int_branch = f"swarm/{sc_slug}/integrate"
        b_root = str(_path_utils.norm_abs_path(bus_root)) if bus_root else ""
        if not b_root:
            with contextlib.suppress(Exception):
                db_p = str(c.execute("PRAGMA database_list").fetchone()[2] or "")
                if db_p and db_p != ":memory:":
                    b_root = str(os.path.dirname(os.path.abspath(db_p)))
        int_wt, int_hashed = _worktree_dir_for_lane(b_root, scope_id, "_integrate") if b_root else ("", False)
        merged: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = list(existing_conflicts)
        if queued and proj and os.path.isdir(proj) and int_wt:
            os.makedirs(os.path.dirname(int_wt), exist_ok=True)
            if not os.path.isdir(int_wt):
                chk = _run_git(proj, ["rev-parse", "--verify", int_branch])
                if chk.returncode != 0:
                    _run_git(proj, ["branch", int_branch, "HEAD"])
                _run_git(proj, ["worktree", "add", int_wt, int_branch])
            if int_hashed:
                _write_wt_sidecar(int_wt, scope_id, "_integrate", int_branch)
            for qr in queued:
                qid = int(qr.get("id") or 0)
                br = str(qr.get("branch_name") or "").strip()
                if not br:
                    continue
                mp = _run_git(int_wt, ["merge", "--no-edit", br])
                if mp.returncode == 0:
                    if qid and callable(mq_upd):
                        mq_upd(c, qid, state="merged", resolution_summary=f"Auto-integrated {br} onto {int_branch}")
                    merged.append({"queue_id": qid, "branch_name": br, "lane_name": qr.get("lane_name")})
                else:
                    cf = _run_git(int_wt, ["diff", "--name-only", "--diff-filter=U"])
                    cfiles = [ln.strip() for ln in (cf.stdout or "").splitlines() if ln.strip()]
                    _run_git(int_wt, ["merge", "--abort"])
                    if qid and callable(mq_upd):
                        mq_upd(c, qid, state="conflict", conflict_files=cfiles, resolution_summary=f"Conflict integrating {br}")
                    conflicts.append({"queue_id": qid, "branch_name": br, "lane_name": qr.get("lane_name"), "conflict_files": cfiles})
        # Also mirror any recorded handback_files from steps back to project_root
        mirrored_count = 0
        if proj and os.path.isdir(proj):
            for st in _steps_in_scope(c, scope_id):
                pkt = _json_loads(st.get("work_packet_json"), {})
                for hb in (pkt.get("handback_files") or []):
                    if isinstance(hb, dict) and hb.get("src") and hb.get("rel_path") and os.path.isfile(hb["src"]):
                        dest = os.path.join(proj, hb["rel_path"])
                        if (
                            _path_utils.norm_case_key(dest) != _path_utils.norm_case_key(hb["src"])
                            and _path_utils.is_within_root(dest, proj)
                        ):
                            with contextlib.suppress(Exception):
                                os.makedirs(os.path.dirname(dest), exist_ok=True)
                                shutil.copy2(hb["src"], dest)
                                mirrored_count += 1
        return {
            "ok": len(conflicts) == 0,
            "scope_id": scope_id,
            "integrate_branch": int_branch,
            "merged": merged,
            "conflicts": conflicts,
            "mirrored_handback_count": mirrored_count,
            "needs_refinery": len(conflicts) > 0,
        }
    finally:
        if close_c and c is not None:
            with contextlib.suppress(Exception):
                c.close()


def _runtime_cfg_flag(ctx: Any, key: str, default: bool = False) -> bool:
    """Read a boolean plugin setting from ctx or package get_runtime_config()."""
    if ctx is not None and hasattr(ctx, "get_config"):
        for k in (key, f"swarm_{key}"):
            with contextlib.suppress(Exception):
                val = ctx.get_config(k)
                if val is not None:
                    return bool(val)
    pkg = sys.modules.get(__package__ or "")
    fn = getattr(pkg, "get_runtime_config", None) if pkg is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            cfg = fn() or {}
            if key in cfg and cfg[key] is not None:
                return bool(cfg[key])
    return bool(default)


def should_morph_step_to_subgraph(
    conn: Any,
    scope_id: str,
    step_id: int,
    *,
    ctx: Any = None,
) -> dict[str, Any]:
    """Recommend topology morph when a step fails >=2 verifications or exceeds 70% budget."""
    if not _runtime_cfg_flag(ctx, "dynamic_topology_morph", True):
        return {"morph": False, "reason": "disabled"}
    step = _step_fetch(conn, scope_id, int(step_id))
    if not step:
        return {"morph": False, "reason": "step_not_found"}
    scope = _bus.scope_get(conn, scope_id) or {}
    root_id = str(scope.get("root_swarm_id") or scope_id)
    lane_key = str(step.get("lane_key") or step.get("name") or f"step-{step_id}")

    fail_verdicts = conn.execute(
        "SELECT COUNT(*) FROM artifacts WHERE scope_id = ? AND step_id = ? AND type = 'verdict' AND UPPER(meta_json) LIKE '%FAIL%'",
        (scope_id, int(step_id)),
    ).fetchone()[0]
    fail_count = max(int(fail_verdicts or 0), max(0, int(step.get("attempt") or 1) - 1))

    budget_ratio = 0.0
    with contextlib.suppress(Exception):
        b = _bus.budget_check(conn, root_id, scope_id) or {}
        cap = float(b.get("max_cost_usd") or b.get("cap_usd") or b.get("token_cap") or 0.0)
        spent = float(b.get("cost_usd") or b.get("spent_usd") or b.get("tokens_used") or 0.0)
        if cap > 0:
            budget_ratio = spent / cap

    if fail_count >= 2 or budget_ratio >= 0.70:
        reason = "repeated_verification_failures" if fail_count >= 2 else "budget_threshold_70pct"
        payload = {
            "step_id": int(step_id),
            "lane_key": lane_key,
            "reason": reason,
            "fail_count": fail_count,
            "budget_ratio": round(budget_ratio, 3),
            "recommendation": "[scout -> 2x race_group -> critic] or @lead pod promotion",
        }
        with contextlib.suppress(Exception):
            _publish_lifecycle_event("topology.morph_recommended", root_id, scope_id, lane_key, payload)
        return {"morph": True, **payload}
    return {"morph": False, "fail_count": fail_count, "budget_ratio": round(budget_ratio, 3)}


def _resolve_model_tier_spec(ctx: Any, tier_name: str) -> dict[str, Any]:
    """Resolve model, provider, reasoning_effort, and service_tier from swarm_model_tiers and plugin config."""
    out: dict[str, Any] = {"model": None, "provider": None, "reasoning_effort": None, "service_tier": None}
    norm_tier = str(tier_name or "").strip().lower()

    def _apply_entry(entry: Any) -> bool:
        if isinstance(entry, dict):
            out["model"] = str(entry.get("model") or "").strip() or None
            out["provider"] = str(entry.get("provider") or "").strip() or None
            effort = str(entry.get("reasoning_effort") or "").strip().lower() or None
            out["reasoning_effort"] = effort
            st = str(entry.get("service_tier") or "").strip() or None
            out["service_tier"] = st
            return bool(out["model"] or out["provider"] or out["reasoning_effort"] or out["service_tier"])
        if isinstance(entry, str) and entry.strip():
            raw = entry.strip()
            if "/" in raw and ":" not in raw:
                prov, mod = raw.split("/", 1)
                out["model"] = mod.strip() or None
                out["provider"] = prov.strip() or None
                return True
            out["model"] = raw
            return True
        return False

    if ctx is not None and hasattr(ctx, "get_config"):
        with contextlib.suppress(Exception):
            tiers = ctx.get_config("swarm_model_tiers", {}) or {}
            if isinstance(tiers, dict) and norm_tier in tiers and _apply_entry(tiers.get(norm_tier)):
                return out
            if norm_tier:
                direct = ctx.get_config(f"model_tier_{norm_tier}", None)
                if direct and _apply_entry(direct):
                    return out
    with contextlib.suppress(Exception):
        pkg = sys.modules.get(__package__) if __package__ else None
        if pkg is None:
            pkg = sys.modules.get("hermes_swarm") or sys.modules.get("packages.plugin")
        cfg_fn = getattr(pkg, "get_runtime_config", None) if pkg is not None else None
        if callable(cfg_fn):
            rcfg = cfg_fn() or {}
            if isinstance(rcfg, dict) and norm_tier:
                val = rcfg.get(f"model_tier_{norm_tier}")
                if val and _apply_entry(val):
                    return out
    return out


def _is_quota_or_rate_error(exc: Any) -> bool:
    low = str(exc or "").lower()
    return any(tok in low for tok in ("429", "quota", "rate_limit", "rate limit", "insufficient_quota", "capacity"))


def _resolve_model_tier(ctx: Any, tier_name: str) -> tuple[str | None, str | None]:
    spec = _resolve_model_tier_spec(ctx, tier_name)
    return spec["model"], spec["provider"]


def _resolve_reasoning_effort(
    ctx: Any,
    profile: RoleProfile,
    tier_spec: dict[str, Any] | None = None,
    *,
    overrides: dict[str, Any] | None = None,
    packet: dict[str, Any] | None = None,
) -> str | None:
    ov = overrides or {}
    pkt = packet or {}
    explicit = str(ov.get("reasoning_effort") or pkt.get("reasoning_effort") or "").strip().lower()
    if explicit:
        return explicit
    if ctx is not None and hasattr(ctx, "get_config"):
        with contextlib.suppress(Exception):
            re_cfg = ctx.get_config("swarm_reasoning_effort", {}) or {}
            if isinstance(re_cfg, dict):
                val = re_cfg.get(profile.name) or re_cfg.get(profile.default_model_tier)
                if isinstance(val, str) and val.strip():
                    return val.strip().lower()
    ts_effort = str((tier_spec or {}).get("reasoning_effort") or "").strip().lower()
    if ts_effort:
        return ts_effort
    prof_effort = str(getattr(profile, "default_reasoning_effort", "") or "").strip().lower()
    return prof_effort or None


def _parent_enabled_toolsets(ctx: Any, overrides: dict[str, Any], root_swarm_id: str = "") -> Any:
    if "parent_enabled_toolsets" in overrides:
        return overrides["parent_enabled_toolsets"]
    # Root/host owner capabilities come BEFORE active subagent parent (@coordinator strips vision/browser/web).
    if root_swarm_id:
        with _ROOT_OWNERS_LOCK:
            ref = _ROOT_OWNERS.get(str(root_swarm_id))
        root = ref() if callable(ref) else None
        if root is not None:
            ts = getattr(root, "enabled_toolsets", None)
            if ts is not None:
                return ts
    active_sub = _get_active_subagent_parent() if callable(_get_active_subagent_parent) else None
    if active_sub is not None and int(getattr(active_sub, "_delegate_depth", 0) or 0) == 0:
        ts = getattr(active_sub, "enabled_toolsets", None)
        if ts is not None:
            return ts
    if ctx is not None:
        cli_ref = getattr(getattr(ctx, "_manager", None), "_cli_ref", None)
        agent = getattr(cli_ref, "agent", None) if cli_ref is not None else None
        if agent is not None:
            ts = getattr(agent, "enabled_toolsets", None)
            if ts is not None:
                return ts
        direct_ag = getattr(ctx, "agent", None)
        if direct_ag is not None:
            ts = getattr(direct_ag, "enabled_toolsets", None)
            if ts is not None:
                return ts
        ctx_ts = getattr(ctx, "parent_enabled_toolsets", None)
        if ctx_ts is not None:
            return ctx_ts
    if active_sub is not None:
        ts = getattr(active_sub, "enabled_toolsets", None)
        if ts is not None:
            return ts
    return None


def _claim_prefix_for(pattern: str) -> str:
    """Extract the concrete normalized path prefix before the first wildcard.

    Returns '' when the pattern has no concrete prefix (e.g. '*.py', '**', '.').
    """
    raw = (pattern or "").strip()
    if not raw:
        return ""
    cut = len(raw)
    for ch in "*?[":
        idx = raw.find(ch)
        if idx != -1 and idx < cut:
            cut = idx
    prefix = raw[:cut]
    if cut < len(raw):
        # Trim partial filename segment before wildcard if slash exists, else no prefix
        last_sep = max(prefix.rfind("/"), prefix.rfind("\\"))
        if last_sep == -1:
            return ""
        prefix = prefix[:last_sep]
    prefix = prefix.rstrip("/\\")
    if not prefix or prefix in (".", ".."):
        return ""
    # Guard Windows bare drive letter like "C:"
    if len(prefix) == 2 and prefix[1] == ":":
        return ""
    return _norm_path(prefix)


def _release_holder_claims(conn: Any, scope_id: str, holder: str) -> int:
    """Release all claims held by a session or step pre-holder via bus.claim_release_all."""
    if not holder:
        return 0
    fn = getattr(_bus, "claim_release_all", None)
    if callable(fn):
        try:
            return int(fn(conn, scope_id, holder))
        except Exception as exc:
            logger.debug("bus.claim_release_all fallback: %s", exc)
    return int(
        _db_write(
            conn,
            lambda: int(
                conn.execute(
                    "DELETE FROM claims WHERE scope_id = ? AND holder_session = ?",
                    (scope_id, holder),
                ).rowcount
                or 0
            ),
        )
        or 0
    )


def _is_real_ai_agent(obj: Any) -> bool:
    if obj is None:
        return False
    mod = sys.modules.get("run_agent")
    cls = getattr(mod, "AIAgent", None) if mod is not None else None
    if cls is None:
        return False
    try:
        return isinstance(obj, cls)
    except Exception:
        return False


def _resolve_live_parent_agent(ctx: Any, root_swarm_id: str) -> Any:
    if callable(_get_active_subagent_parent):
        cur = _get_active_subagent_parent()
        if _is_real_ai_agent(cur) and int(getattr(cur, "_delegate_depth", 0) or 0) == 0:
            return cur
    with _ROOT_OWNERS_LOCK:
        ref = _ROOT_OWNERS.get(str(root_swarm_id or ""))
    root = ref() if callable(ref) else None
    if _is_real_ai_agent(root) and getattr(root, "persistence", None) is not None:
        return root
    if ctx is not None:
        cli_ref = getattr(getattr(ctx, "_manager", None), "_cli_ref", None)
        ag = getattr(cli_ref, "agent", None) if cli_ref is not None else None
        if _is_real_ai_agent(ag):
            return ag
    return None


def _build_stand_in_parent(member: dict, scope: dict) -> tuple[Any, Any]:
    """Construct a headless stand-in AIAgent + Persistence store for cold-restart wake."""
    ai_cls = _lazy_hermes_attr("run_agent", "AIAgent")
    open_pers = _lazy_hermes_attr("persistence_assembly", "open_persistence")
    prof_scope = _lazy_hermes_attr("persistence_assembly", "profile_scope")
    if ai_cls is None or not (callable(open_pers) and callable(prof_scope)):
        return None, None
    store = None
    try:
        store = open_pers(prof_scope())
        toolsets = _json_loads(member.get("toolsets_json"), [])
        model = str(member.get("model") or "").strip() or None
        provider = str(member.get("provider") or "").strip() or None
        parent_sid = str(member.get("root_parent_session_id") or scope.get("owner_session") or "primary")
        route_key = str(_json_loads(scope.get("loop_spec_json"), {}).get("owner_route_key") or "").strip() or None
        kw: dict[str, Any] = {
            "quiet_mode": True,
            "verbose_logging": False,
            "session_id": parent_sid,
            "platform": "gateway",
            "gateway_session_key": route_key,
            "skip_memory": True,
            "skip_context_files": True,
            "session_db": store,
            "enabled_toolsets": list(toolsets) if toolsets else None,
        }
        if model:
            kw["model"] = model
        if provider:
            kw["provider"] = provider
        parent = ai_cls(**kw)
        parent._end_session_on_close = False
        parent._oneshot_session = False
        return parent, store
    except Exception as exc:
        logger.debug("_build_stand_in_parent failed: %s", exc)
        if store is not None:
            with contextlib.suppress(Exception):
                store.close()
        return None, None


class _ActivityIsolatedParentProxy:
    """Isolate child _Heartbeat activity updates from mutating Primary's _last_activity_* / ROOT_SID."""

    __slots__ = (
        "_parent",
        "_child_activity_lock",
        "_last_activity_ts",
        "_last_activity_desc",
        "_last_activity_provenance",
        "_turn_liveness_activity_generation",
        "__weakref__",
    )

    def __init__(self, parent: Any) -> None:
        object.__setattr__(self, "_parent", parent)
        object.__setattr__(self, "_child_activity_lock", threading.Lock())
        object.__setattr__(self, "_last_activity_ts", 0.0)
        object.__setattr__(self, "_last_activity_desc", "")
        object.__setattr__(self, "_last_activity_provenance", None)
        object.__setattr__(self, "_turn_liveness_activity_generation", 0)

    def _touch_activity(self, desc: str, *, provenance: Any = None, force_persist: bool = False) -> None:
        lock = object.__getattribute__(self, "_child_activity_lock")
        with lock:
            gen = int(object.__getattribute__(self, "_turn_liveness_activity_generation")) + 1
            object.__setattr__(self, "_turn_liveness_activity_generation", gen)
            object.__setattr__(self, "_last_activity_ts", time.time())
            object.__setattr__(self, "_last_activity_desc", str(desc or "")[:240])
            object.__setattr__(self, "_last_activity_provenance", provenance)

    def _persist_session_activity_if_due(self, *args: Any, **kwargs: Any) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        parent = object.__getattribute__(self, "_parent")
        return getattr(parent, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in (
            "_last_activity_ts",
            "_last_activity_desc",
            "_last_activity_provenance",
            "_turn_liveness_activity_generation",
        ):
            object.__setattr__(self, name, value)
            return
        if name == "_turn_liveness_abort_claim":
            return
        parent = object.__getattribute__(self, "_parent")
        setattr(parent, name, value)


def _can_persistent_resume(parent_agent: Any, member: dict | None, allow_stand_in: bool) -> bool:
    if _is_real_ai_agent(parent_agent):
        return callable(_lazy_hermes_attr("agent.subagents.results", "_build_child_preserving_parent_tools"))
    if not allow_stand_in or member is None:
        return False
    # Only engage cold stand-in when the member carries persisted Hermes Turn-1 resume metadata
    if not (member.get("goal") or member.get("endpoint")):
        return False
    return bool(member.get("tip_session_id") or member.get("child_session"))


def _parse_endpoint_tuple(raw: Any) -> tuple[str, str] | None:
    if isinstance(raw, (list, tuple)) and len(raw) == 2 and (raw[0] or raw[1]):
        return (str(raw[0]), str(raw[1]))
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list) and len(parsed) == 2 and (parsed[0] or parsed[1]):
                return (str(parsed[0]), str(parsed[1]))
        except Exception:
            pass
    return None


def _resolve_child_max_iterations(parent_agent: Any) -> int:
    cfg_val: Any = None
    load_cfg = _lazy_hermes_attr("agent.subagents.config", "_load_config")
    if callable(load_cfg):
        with contextlib.suppress(Exception):
            cfg = load_cfg()
            if isinstance(cfg, dict):
                cfg_val = cfg.get("max_iterations")
    parent_val = getattr(parent_agent, "max_iterations", None)
    try:
        chosen = int(cfg_val or parent_val or 250)
    except (TypeError, ValueError):
        chosen = 250
    return max(250, chosen)


@contextlib.contextmanager
def _with_parent_disabled_toolsets(parent_agent: Any, extra_disabled: tuple[str, ...] | list[str]):
    """Temporarily append disallowed MCP toolsets onto parent_agent.disabled_toolsets during child build."""
    extra = [str(t).strip() for t in (extra_disabled or ()) if str(t).strip()]
    with _CHILD_BUILD_LOCK:
        if parent_agent is None or not extra:
            yield
            return
        had_attr = hasattr(parent_agent, "disabled_toolsets")
        orig_val = getattr(parent_agent, "disabled_toolsets", None)
        orig_list = [str(x) for x in orig_val] if isinstance(orig_val, (list, tuple, set)) else []
        try:
            parent_agent.disabled_toolsets = list(dict.fromkeys([*orig_list, *extra]))
            yield
        finally:
            try:
                if had_attr:
                    parent_agent.disabled_toolsets = orig_val
                elif hasattr(parent_agent, "disabled_toolsets"):
                    delattr(parent_agent, "disabled_toolsets")
            except Exception:
                pass


def _build_child_kwargs(
    *,
    goal: str,
    context: str | None,
    toolsets: list[str] | None,
    model: str | None,
    parent_agent: Any,
    override_provider: str | None = None,
    override_reasoning_effort: Any = None,
    override_service_tier: str | None = None,
    disabled_toolsets: list[str] | tuple[str, ...] | None = None,
    role: str = "leaf",
    subagent_id: str | None = None,
    session_id: str | None = None,
    expect_endpoint: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """Keyword-only argument dict matching agent.subagents.results._build_child_preserving_parent_tools."""
    kw: dict[str, Any] = {
        "task_index": 0,
        "goal": goal,
        "context": context,
        "toolsets": list(toolsets) if toolsets else None,
        "model": model,
        "max_iterations": _resolve_child_max_iterations(parent_agent),
        "task_count": 1,
        "parent_agent": parent_agent,
        "role": role or "leaf",
    }
    if override_provider:
        kw["override_provider"] = override_provider
    if override_reasoning_effort:
        kw["override_reasoning_effort"] = override_reasoning_effort
    if override_service_tier:
        kw["override_service_tier"] = override_service_tier
    if disabled_toolsets:
        kw["disabled_toolsets"] = list(disabled_toolsets)
    if subagent_id:
        kw["subagent_id"] = subagent_id
    if session_id:
        kw["session_id"] = session_id
    if expect_endpoint is not None:
        kw["expect_endpoint"] = expect_endpoint
    builder_impl = _lazy_hermes_attr("agent.subagents.spawn", "_build_child_agent")
    if callable(builder_impl):
        with contextlib.suppress(Exception):
            params = inspect.signature(builder_impl).parameters
            if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
                kw = {k: v for k, v in kw.items() if k in params}
    return kw


def _escalate_runner_failure(
    conn: Any,
    root_swarm_id: str,
    scope_id: str,
    canon_sid: str,
    member: dict | None,
    scope: dict | None,
    exc: Exception | str,
    tb_tail: str = "",
    *,
    ctx: Any = None,
) -> None:
    """Open an escalation and notify coordinator/primary so PersistentRunner failures never sit silent."""
    if conn is None or not scope_id or not canon_sid:
        return
    m = member or _bus.member_row(conn, scope_id, canon_sid) or {}
    sc = scope or _bus.scope_get(conn, scope_id) or {}
    role_prof = str(m.get("role_profile") or "").strip().lower()
    is_coord_or_lead = role_prof in ("coordinator", "lead") or canon_sid == str(sc.get("owner_session") or "")
    esc_aud = "primary" if is_coord_or_lead else "coordinator"
    who = str(m.get("role_name") or canon_sid)
    err_txt = str(exc or "worker failed")
    question = f"Teammate '@{who}' wake/run failed: {_clip(err_txt, 260)}"
    step_row = None
    with contextlib.suppress(Exception):
        step_row = conn.execute(
            "SELECT step_id FROM steps WHERE scope_id = ? AND child_session = ? "
            "ORDER BY (status = 'active') DESC, step_id DESC LIMIT 1",
            (scope_id, canon_sid),
        ).fetchone()
    sid_int = int(step_row["step_id"]) if step_row is not None else 0
    holder = str(sc.get("owner_session") or "")
    msg_id = 0
    esc_fn = getattr(_bus, "escalation_open", None)
    if callable(esc_fn):
        with contextlib.suppress(Exception):
            esc = esc_fn(
                conn,
                scope_id,
                step_id=sid_int,
                asked_by=canon_sid,
                question=question,
                tried=(tb_tail or err_txt)[-500:],
                audience=esc_aud,
            )
            holder = str((esc or {}).get("holder") or holder)
            msg_id = int((esc or {}).get("message_id") or 0)
    if holder and holder not in ("owner", canon_sid):
        with contextlib.suppress(Exception):
            notify_owner_or_wake(
                conn,
                root_swarm_id,
                scope_id,
                holder,
                question,
                ctx=ctx,
                audience=esc_aud,
                ticket=msg_id,
                by_session=canon_sid,
            )


def _prebind_member_claims(
    conn: Any,
    scope_id: str,
    holder: str,
    allowed_paths: list[str],
    *,
    caller_session: str = "",
    owner_session: str = "",
) -> tuple[list[str], list[str]]:
    """Bind non-overlapping path prefixes; atomically transfer caller/owner pre-held claims."""
    concrete = list(dict.fromkeys(p for p in (_claim_prefix_for(str(x)) for x in allowed_paths) if p))
    if not concrete:
        return [], []
    transfer_holders = {str(x).strip() for x in (caller_session, owner_session) if str(x or "").strip()} - {str(holder or "").strip()}
    if not transfer_holders and conn is not None:
        with contextlib.suppress(Exception):
            sc = _bus.scope_get(conn, scope_id) or {}
            sc_own = str(sc.get("owner_session") or "").strip()
            if sc_own and sc_own != str(holder or "").strip():
                transfer_holders.add(sc_own)

    conflicts = _bus.claim_conflicts_prefix(conn, scope_id, holder, concrete)
    bound: list[str] = []
    if conflicts:
        real_conflicts = [c for c in conflicts if str(c.get("holder_session") or "") not in transfer_holders]
        if real_conflicts:
            notes = [f"{c.get('item')} (held by {c.get('holder_session')})" for c in real_conflicts[:4]]
            return [], notes
        by_src: dict[str, list[str]] = {}
        for c in conflicts:
            src_h = str(c.get("holder_session") or "").strip()
            c_item = str(c.get("item") or "").strip()
            if src_h and c_item:
                by_src.setdefault(src_h, []).append(c_item)
        xfer_fn = getattr(_bus, "claim_transfer", None)
        for src_h, items in by_src.items():
            uniq_items = list(dict.fromkeys(items))
            transferred_ok = False
            if callable(xfer_fn):
                with contextlib.suppress(Exception):
                    xres = xfer_fn(conn, scope_id, src_h, holder, paths=uniq_items)
                    if isinstance(xres, dict):
                        transferred_ok = bool(xres.get("ok"))
                        for t_rec in xres.get("transferred") or []:
                            t_it = str((t_rec.get("item") if isinstance(t_rec, dict) else t_rec) or "")
                            if t_it:
                                bound.append(t_it)
                    elif isinstance(xres, int) and xres > 0:
                        transferred_ok = True
                        bound.extend(uniq_items)
            if not transferred_ok:
                now_ts = time.time()
                def _xfer_sql(_src: str = src_h, _items: list[str] = uniq_items) -> None:
                    for it in _items:
                        conn.execute(
                            "UPDATE claims SET holder_session = ?, heartbeat_ts = ?, ts = ? "
                            "WHERE scope_id = ? AND holder_session = ? AND item = ?",
                            (holder, now_ts, now_ts, scope_id, _src, it),
                        )
                with contextlib.suppress(Exception):
                    _db_write(conn, _xfer_sql)
                    bound.extend(uniq_items)
        rem_conflicts = _bus.claim_conflicts_prefix(conn, scope_id, holder, concrete)
        if rem_conflicts:
            notes = [f"{c.get('item')} (held by {c.get('holder_session')})" for c in rem_conflicts[:4]]
            return bound, notes

    for item in concrete:
        res = _bus.claim_upsert(conn, scope_id, item, holder, ttl=600)
        if res.get("ok", True):
            if item not in bound:
                bound.append(item)
        else:
            notes = [f"{item} (held by {res.get('held_by') or res.get('holder_session')})"]
            return bound, notes
    return bound, []


def _scope_progress_fingerprint(conn: Any, scope_id: str) -> tuple[int, int, str] | None:
    """Return lightweight (max_artifact_id, done_steps, latest_git_sha) progress signature."""
    if conn is None or not scope_id:
        return None
    try:
        max_art = int(
            conn.execute("SELECT COALESCE(MAX(id), 0) FROM artifacts WHERE scope_id = ?", (scope_id,)).fetchone()[0] or 0
        )
        done_steps = int(
            conn.execute(
                "SELECT COUNT(*) FROM steps WHERE scope_id = ? AND status = 'done'", (scope_id,)
            ).fetchone()[0]
            or 0
        )
        sha_row = conn.execute(
            "SELECT git_tree_sha FROM artifacts WHERE scope_id = ? AND trim(COALESCE(git_tree_sha, '')) != '' "
            "ORDER BY id DESC LIMIT 1",
            (scope_id,),
        ).fetchone()
        latest_sha = str(sha_row["git_tree_sha"] or "") if sha_row is not None else ""
        return (max_art, done_steps, latest_sha)
    except Exception:
        return None


def _record_and_check_breaker(
    scope_id: str,
    by_session: str,
    target_session: str,
    member: dict,
    scope: dict,
    *,
    bypass_breaker: bool = False,
    count_bounce: bool = True,
    conn: Any = None,
    ctx: Any = None,
) -> tuple[bool, str]:
    """Return (allowed, reason) with configurable caps (0=unlimited) and progress-aware loop breaker."""
    if bypass_breaker:
        if by_session and target_session:
            with _PAIR_BOUNCE_LOCK:
                _PAIR_BOUNCES.pop((scope_id, frozenset({by_session, target_session})), None)
        return True, ""
    wake_count = int(member.get("wake_count") or 0)
    wake_cap = _max_wakes_per_member_cap(ctx)
    if wake_cap > 0 and wake_count >= wake_cap:
        return False, f"wake cap reached ({wake_count}/{wake_cap})"
    owner = str(scope.get("owner_session") or "")
    if not by_session or by_session in (owner, "coordinator", "lead", "primary", "owner", "ui", "system"):
        if by_session and target_session:
            with _PAIR_BOUNCE_LOCK:
                _PAIR_BOUNCES.pop((scope_id, frozenset({by_session, target_session})), None)
        return True, ""
    pair_cap = _max_pair_bounces_cap(ctx)
    if pair_cap == 0:
        return True, ""
    pair_key = (scope_id, frozenset({by_session, target_session}))
    now = time.monotonic()
    progress_fp = _scope_progress_fingerprint(conn, scope_id)
    window_s = 1800.0
    with _PAIR_BOUNCE_LOCK:
        st = _PAIR_BOUNCES.get(pair_key)
        timestamps = [
            float(t) for t in (st.get("timestamps") or []) if (now - float(t)) <= window_s
        ] if st is not None else []
        prev_fp = st.get("progress") if st is not None else None
        if progress_fp is not None and prev_fp is not None and progress_fp != prev_fp:
            timestamps = []
        if not count_bounce:
            if len(timestamps) > pair_cap:
                return False, f"peer ping-pong breaker tripped ({len(timestamps)}/{pair_cap} bounces)"
            return True, ""
        timestamps.append(now)
        _PAIR_BOUNCES[pair_key] = {
            "timestamps": timestamps,
            "count": len(timestamps),
            "last_ts": now,
            "progress": progress_fp if progress_fp is not None else prev_fp,
        }
        if len(timestamps) > pair_cap:
            return False, f"peer ping-pong breaker tripped ({len(timestamps)}/{pair_cap} bounces)"
    return True, ""


def _submit_persistent_child_turn(
    *,
    root_swarm_id: str,
    scope_id: str,
    canon_sid: str,
    subagent_id: str,
    wakeup_text: str,
    child: Any = None,
    parent_agent: Any = None,
    allow_stand_in: bool = True,
    ctx: Any = None,
    db_path: str = "",
    root_owner_session: str = "",
) -> dict[str, Any]:
    """Dispatch initial or resumed child execution onto _PLUGIN_EXECUTOR."""
    executor = _get_executor(ctx)
    if executor is None:
        return {"ok": False, "error": "swarm runtime is shutting down"}
    worker_db = str(
        db_path
        or _db_for_scope_or_conn(scope_id=scope_id, root_swarm_id=root_swarm_id, session_id=canon_sid)
    )
    wake_token = next(_WAKE_TOKEN_SEQ)
    key = (str(scope_id), str(canon_sid))
    with _RUNNERS_LOCK:
        _QUEUED_WAKES[key] = wake_token
        _QUEUED_WAKE_TEXTS.pop(key, None)

    def _run_worker() -> None:
        sem_scope = _scope_semaphore(scope_id)
        stand_in_parent = None
        stand_in_store = None
        active_child = child
        run_token = wake_token
        global_acq = False
        leaf_acq = False
        scope_acq = False
        lifecycle_started = False
        m_now: dict[str, Any] | None = None
        sc_now: dict[str, Any] | None = None
        worker_conn: Any = None
        worker_close = False
        effective_wake_text = wakeup_text
        try:
            if _SHUTTING_DOWN:
                with _RUNNERS_LOCK:
                    if _QUEUED_WAKES.get(key) == wake_token:
                        _QUEUED_WAKES.pop(key, None)
                    _QUEUED_WAKE_TEXTS.pop(key, None)
                rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                if callable(rollback_fn):
                    sc_conn = None
                    sc_close = False
                    try:
                        sc_conn, sc_close = _connect_for_scope(worker_db)
                        rollback_fn(sc_conn, scope_id, canon_sid, next_state="waiting", summary="runtime shutting down")
                    except Exception as exc:
                        logger.debug("roster_rollback_wake failed on pre-sem shutdown (%s): %s", canon_sid, exc)
                    finally:
                        if sc_close and sc_conn is not None:
                            with contextlib.suppress(Exception):
                                sc_conn.close()
                return

            worker_conn, worker_close = _connect_for_scope(worker_db)
            conn = worker_conn
            sc_now = _bus.scope_get(conn, scope_id)
            m_now = _bus.member_row(conn, scope_id, canon_sid)
            is_coord_worker = is_coordinator_role(str((m_now or {}).get("role_profile") or ""))
            is_unblocker = False
            if not is_coord_worker:
                with contextlib.suppress(Exception):
                    st_chk = conn.execute(
                        "SELECT work_packet_json, escalation_json FROM steps "
                        "WHERE scope_id = ? AND child_session = ? ORDER BY (status = 'active') DESC, step_id DESC LIMIT 1",
                        (scope_id, canon_sid),
                    ).fetchone()
                    if st_chk is not None:
                        st_pkt = _json_loads(st_chk["work_packet_json"], {})
                        st_esc = _json_loads(st_chk["escalation_json"], {})
                        if (
                            st_pkt.get("unblocker")
                            or str(st_pkt.get("priority") or "").strip().lower() in ("unblocker", "critical", "urgent")
                            or (isinstance(st_esc, dict) and st_esc.get("state") == "open")
                        ):
                            is_unblocker = True
            if not (is_coord_worker or is_unblocker):
                cd_rem = _aimd_cooldown_remaining_s()
                if cd_rem > 0.0:
                    time.sleep(min(cd_rem, 5.0))
                _GLOBAL_CONCURRENCY_SEM.acquire(_max_tree_active_workers_cap(ctx))
                global_acq = True
                _LEAF_CONCURRENCY_SEM.acquire(_effective_leaf_concurrency_cap(ctx))
                leaf_acq = True
            sem_scope.acquire(0 if (is_coord_worker or is_unblocker) else _max_scope_active_workers_cap(ctx))
            scope_acq = True

            extra_queued_texts: list[str] = []
            with _RUNNERS_LOCK:
                if _SHUTTING_DOWN or _QUEUED_WAKES.get(key) != wake_token:
                    should_rollback = _SHUTTING_DOWN or (key not in _QUEUED_WAKES)
                    if _SHUTTING_DOWN and _QUEUED_WAKES.get(key) == wake_token:
                        _QUEUED_WAKES.pop(key, None)
                    if should_rollback:
                        _QUEUED_WAKE_TEXTS.pop(key, None)
                        rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                        if callable(rollback_fn):
                            sc_conn = None
                            sc_close = False
                            try:
                                sc_conn, sc_close = _connect_for_scope(worker_db)
                                rollback_fn(
                                    sc_conn,
                                    scope_id,
                                    canon_sid,
                                    next_state="waiting",
                                    summary="runtime shutting down" if _SHUTTING_DOWN else "queued wake cancelled",
                                )
                            except Exception as exc:
                                logger.debug("roster_rollback_wake failed (%s): %s", canon_sid, exc)
                            finally:
                                if sc_close and sc_conn is not None:
                                    with contextlib.suppress(Exception):
                                        sc_conn.close()
                    return
                _QUEUED_WAKES.pop(key, None)
                extra_queued_texts = _QUEUED_WAKE_TEXTS.pop(key, [])

            if extra_queued_texts:
                parts = [effective_wake_text] if effective_wake_text else []
                parts.extend(t for t in extra_queued_texts if t and t != effective_wake_text)
                effective_wake_text = "\n\n".join(parts)

            worker_conn = worker_conn if worker_conn is not None else _connect_for_scope(worker_db)[0]
            if conn is None:
                conn = worker_conn
            sc_now = sc_now or _bus.scope_get(conn, scope_id)
            m_now = m_now or _bus.member_row(conn, scope_id, canon_sid)
            if not sc_now or sc_now.get("state") != "open" or sc_now.get("closed_ts"):
                rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                if callable(rollback_fn) and m_now and m_now.get("state") == "active":
                    with contextlib.suppress(Exception):
                        rollback_fn(conn, scope_id, canon_sid, next_state="waiting", summary="scope closed/closing before start")
                return
            if not m_now or m_now.get("state") != "active":
                return

            p_agent = parent_agent if _is_real_ai_agent(parent_agent) else _resolve_live_parent_agent(None, root_swarm_id)
            if p_agent is None and allow_stand_in:
                stand_in_parent, stand_in_store = _build_stand_in_parent(m_now, sc_now)
                p_agent = stand_in_parent
            if p_agent is None:
                rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                if callable(rollback_fn):
                    with contextlib.suppress(Exception):
                        rollback_fn(conn, scope_id, canon_sid, next_state="waiting", summary="no live parent on wake")
                _db_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE roster SET state='waiting', pending_wake=1 WHERE scope_id=? AND child_session=? AND state IN ('active', 'waiting')",
                        (scope_id, canon_sid),
                    ),
                )
                return

            if active_child is None:
                open_pers = _lazy_hermes_attr("persistence_assembly", "open_persistence")
                prof_scope = _lazy_hermes_attr("persistence_assembly", "profile_scope")
                conv_req_cls = _lazy_hermes_attr("persistence.conversation.messages", "ConversationRequest")
                stored_fn = _lazy_hermes_attr("agent.subagents.sessions", "stored_child_session")
                build_fn = _lazy_hermes_attr("agent.subagents.results", "_build_child_preserving_parent_tools")
                if not (callable(open_pers) and callable(prof_scope) and conv_req_cls is not None and callable(build_fn)):
                    rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                    if callable(rollback_fn):
                        rollback_fn(conn, scope_id, canon_sid, next_state="error", summary="persistent runner unavailable")
                    return
                saved_sid = str(m_now.get("subagent_id") or subagent_id or "")
                root_parent_sid = str(m_now.get("root_parent_session_id") or sc_now.get("owner_session") or "")
                saved_tip = str(m_now.get("tip_session_id") or canon_sid)
                history: list[Any] = []
                with open_pers(prof_scope()) as store:
                    if callable(stored_fn) and saved_sid:
                        tip_sid = stored_fn(store, saved_sid, [root_parent_sid, canon_sid]) or saved_tip
                    else:
                        tip_sid = saved_tip
                    raw_msgs = store.messages.read_conversation(
                        tip_sid, conv_req_cls(repair_alternation=True)
                    )
                    history = [
                        m.as_openai_message() if hasattr(m, "as_openai_message") else m
                        for m in (raw_msgs or [])
                    ]
                    if history:
                        store.sessions.reopen(tip_sid)
                if tip_sid != str(m_now.get("tip_session_id") or ""):
                    _bus.roster_update_tip(conn, canon_sid, tip_sid, bump_compaction=False)
                orig_goal = str(m_now.get("goal") or m_now.get("role_name") or canon_sid)
                orig_ctx = str(m_now.get("context") or "") or None
                cold_relaunch = False
                if not history:
                    cold_relaunch = True
                    st_rec = conn.execute(
                        "SELECT * FROM steps WHERE scope_id = ? AND child_session = ? "
                        "ORDER BY (status IN ('active', 'waiting', 'pending')) DESC, step_id DESC LIMIT 1",
                        (scope_id, canon_sid),
                    ).fetchone()
                    rebuilt_pkt = ""
                    if st_rec is not None:
                        with contextlib.suppress(Exception):
                            rebuilt_pkt = compile_work_packet(conn, scope_id, dict(st_rec))
                    scope_dig = ""
                    with contextlib.suppress(Exception):
                        scope_dig = _compile_scope_digest(conn, sc_now, _steps_in_scope(conn, scope_id))
                    recovery_parts = [p for p in (rebuilt_pkt or orig_ctx or "", f"Scope digest:\n{scope_dig}" if scope_dig else "") if p]
                    orig_ctx = "\n\n".join(recovery_parts) or None
                    if not orig_goal and not orig_ctx:
                        rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                        if callable(rollback_fn):
                            rollback_fn(conn, scope_id, canon_sid, next_state="error", summary="empty conversation history on resume")
                        else:
                            _bus.roster_park(conn, scope_id, canon_sid, release_claims=True, next_state="error", summary="empty conversation history on resume")
                        _escalate_runner_failure(conn, root_swarm_id, scope_id, canon_sid, m_now, sc_now, "empty conversation history on resume", ctx=ctx)
                        return
                orig_toolsets = _json_loads(m_now.get("toolsets_json"), []) or None
                orig_model = str(m_now.get("model") or "").strip() or None
                orig_provider = str(m_now.get("provider") or "").strip() or None
                orig_endpoint = _parse_endpoint_tuple(m_now.get("endpoint"))
                orig_prof = get_role_profile(str(m_now.get("role_profile") or "coder"))
                orig_role = orig_prof.hermes_role
                res_tier_spec = _resolve_model_tier_spec(ctx, orig_prof.default_model_tier)
                res_effort = _resolve_reasoning_effort(ctx, orig_prof, res_tier_spec)
                res_svc_tier = str(res_tier_spec.get("service_tier") or "").strip() or None
                p_enabled_res = getattr(p_agent, "enabled_toolsets", None)
                disallowed_res = disallowed_parent_mcp_toolsets(p_enabled_res, orig_prof, explicit_toolsets=orig_toolsets)
                run_subagent_id = f"sa-0-{uuid.uuid4().hex[:8]}"
                with bind_scope_owner(root_swarm_id), _suppress_post_tool_call_hook(False), _with_parent_disabled_toolsets(p_agent, disallowed_res):
                    active_child = build_fn(
                        **_build_child_kwargs(
                            goal=orig_goal,
                            context=orig_ctx,
                            toolsets=list(orig_toolsets) if orig_toolsets else None,
                            model=orig_model,
                            parent_agent=p_agent,
                            override_provider=orig_provider,
                            override_reasoning_effort=res_effort,
                            override_service_tier=res_svc_tier,
                            disabled_toolsets=disallowed_res or None,
                            role=orig_role,
                            subagent_id=run_subagent_id,
                            session_id=None if cold_relaunch else tip_sid,
                            expect_endpoint=None if cold_relaunch else orig_endpoint,
                        )
                    )
                    if not cold_relaunch:
                        active_child._delegate_continue_history = history
                        active_child._delegate_run_origin = "continue"
                _attach_child_stream_callbacks(active_child, root_swarm_id, scope_id, canon_sid)
                run_token = register_active_child(
                    scope_id, canon_sid, active_child, subagent_id=run_subagent_id, run_token=wake_token
                )
            else:
                _attach_child_stream_callbacks(active_child, root_swarm_id, scope_id, canon_sid)
                run_token = register_active_child(
                    scope_id, canon_sid, active_child, subagent_id=subagent_id, run_token=wake_token
                )

            run_fn = _lazy_hermes_attr("agent.subagents.results", "_run_child_lifecycle")
            if callable(run_fn):
                lifecycle_started = True
                iso_parent = (
                    p_agent
                    if (p_agent is None or isinstance(p_agent, _ActivityIsolatedParentProxy))
                    else _ActivityIsolatedParentProxy(p_agent)
                )
                with bind_scope_owner(root_swarm_id), _suppress_post_tool_call_hook(False):
                    run_fn(0, effective_wake_text, active_child, iso_parent)
                note_request_success(ctx)
            else:
                rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                if callable(rollback_fn):
                    rollback_fn(conn, scope_id, canon_sid, next_state="error", summary="_run_child_lifecycle unavailable")
        except Exception as exc:
            if _is_quota_or_rate_error(exc):
                note_rate_limit_backoff(ctx)
            tb_tail = traceback.format_exc()
            logger.warning("PersistentRunner worker failed (%s / %s): %s\n%s", scope_id, canon_sid, exc, tb_tail[-1200:])
            _publish_lifecycle_event(
                "lifecycle.error",
                root_swarm_id,
                scope_id,
                canon_sid,
                {"error": str(exc)[:300]},
                root_owner_session=root_owner_session,
            )
            err_conn = None
            err_close = False
            try:
                err_conn, err_close = _connect_for_scope(worker_db)
                if _is_quota_or_rate_error(exc) and m_now is not None and not bool(_json_loads(m_now.get("allowed_paths_json"), None) and False):
                    cur_mod = str(m_now.get("model") or "").strip()
                    fb_spec = _resolve_model_tier_spec(ctx, "fast")
                    fb_mod = str(fb_spec.get("model") or "").strip() if fb_spec.get("model") != cur_mod else ""
                    fb_prov = str(fb_spec.get("provider") or "").strip() if fb_mod else ""
                    if cur_mod and not _RECENT_WAKE_DISPATCH.get((scope_id, canon_sid), {}).get("quota_retried"):
                        with _RUNNERS_LOCK:
                            _RECENT_WAKE_DISPATCH[(scope_id, canon_sid)] = {
                                "ts": time.monotonic(),
                                "ticket": 0,
                                "norm": "",
                                "reason": "quota_fallback",
                                "quota_retried": True,
                            }
                        _db_write(
                            err_conn,
                            lambda: err_conn.execute(
                                "UPDATE roster SET model = ?, provider = ?, state = 'waiting', stopped_ts = NULL "
                                "WHERE scope_id = ? AND child_session = ? AND state != 'retired'",
                                (fb_mod, fb_prov, scope_id, canon_sid),
                            ),
                        )
                        wake_teammate(
                            root_swarm_id,
                            scope_id,
                            canon_sid,
                            "Model hit rate/quota limit; switched to fallback model — continue your task.",
                            ctx=ctx,
                            conn=err_conn,
                            by_session="system",
                            reason="quota_fallback",
                            bypass_breaker=True,
                        )
                        return
                rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                if not lifecycle_started and callable(rollback_fn):
                    rollback_fn(err_conn, scope_id, canon_sid, next_state="error", summary=str(exc)[:300])
                else:
                    _bus.roster_park(err_conn, scope_id, canon_sid, release_claims=True, next_state="error", summary=str(exc)[:300])
                _escalate_runner_failure(err_conn, root_swarm_id, scope_id, canon_sid, m_now, sc_now, exc, tb_tail, ctx=ctx)
            except Exception as err_exc:
                logger.warning("PersistentRunner error handler failed (%s / %s): %s", scope_id, canon_sid, err_exc)
            finally:
                if err_close and err_conn is not None:
                    with contextlib.suppress(Exception):
                        err_conn.close()
        finally:
            if worker_close and worker_conn is not None:
                with contextlib.suppress(Exception):
                    worker_conn.close()
            unregister_active_child(scope_id, canon_sid, run_token=run_token)
            with contextlib.suppress(Exception):
                _event_hub.stream_clear(canon_sid, root_swarm_id=root_swarm_id, scope_id=scope_id, reason="worker_exit")
            if stand_in_parent is not None:
                with contextlib.suppress(Exception):
                    stand_in_parent.release_clients()
            if stand_in_store is not None:
                with contextlib.suppress(Exception):
                    stand_in_store.close()
            if scope_acq:
                sem_scope.release()
            if leaf_acq:
                _LEAF_CONCURRENCY_SEM.release()
            if global_acq:
                _GLOBAL_CONCURRENCY_SEM.release()
            signal_board_event()

    executor.submit(contextvars.copy_context().run, _run_worker)
    return {"ok": True, "queued": True, "wake_token": wake_token}


def _norm_wake_dedup(text: str) -> str:
    return " ".join(str(text or "").split()).strip().lower()


def _record_recent_wake(
    scope_id: str,
    child_session: str,
    *,
    ticket: int = 0,
    wakeup_text: str = "",
    reason: str = "",
) -> None:
    key = (str(scope_id), str(child_session))
    now = time.monotonic()
    with _RUNNERS_LOCK:
        if len(_RECENT_WAKE_DISPATCH) > 512:
            cutoff = now - max(WAKE_COALESCE_WINDOW_S * 4.0, 30.0)
            for k in [kk for kk, rec in _RECENT_WAKE_DISPATCH.items() if float(rec.get("ts") or 0.0) < cutoff]:
                _RECENT_WAKE_DISPATCH.pop(k, None)
        _RECENT_WAKE_DISPATCH[key] = {
            "ts": now,
            "ticket": int(ticket or 0),
            "norm": _norm_wake_dedup(wakeup_text),
            "reason": str(reason or "").strip().lower(),
        }


def _should_coalesce_recent_wake(
    conn: Any,
    scope_id: str,
    child_session: str,
    *,
    ticket: int = 0,
    wakeup_text: str = "",
    reason: str = "",
    state: str = "",
    is_live: bool = False,
) -> bool:
    key = (str(scope_id), str(child_session))
    now = time.monotonic()
    with _RUNNERS_LOCK:
        prev = _RECENT_WAKE_DISPATCH.get(key)
        is_queued = key in _QUEUED_WAKES
    if not prev or (now - float(prev.get("ts") or 0.0)) >= WAKE_COALESCE_WINDOW_S:
        return False
    tkt = int(ticket or 0)
    prev_tkt = int(prev.get("ticket") or 0)
    norm_msg = _norm_wake_dedup(wakeup_text)
    rsn = str(reason or "").strip().lower()
    if tkt > 0 and tkt == prev_tkt:
        return True
    reactivation_reasons = {
        "reactivated",
        "exit_race_retry",
        "missed_steer_redelivery",
        "gateway_restart_replay",
        "escalation_resolved",
        "mention",
        "wake",
        "continue",
        "notify",
    }
    has_newer_unread = False
    if conn is not None:
        with contextlib.suppress(Exception):
            unread = _bus.unread_mentions_for(conn, scope_id, child_session, include_broadcast=False) or []
            max_u = max([int(m.get("id") or 0) for m in unread], default=0)
            has_newer_unread = max_u > max(tkt, prev_tkt, 0)
    if not has_newer_unread and rsn in reactivation_reasons and (
        not norm_msg or norm_msg in _GENERIC_RESUME_TEXTS or norm_msg == prev.get("norm")
    ):
        return True
    if (state in ("active", "spawning") or is_live or is_queued) and (
        norm_msg == prev.get("norm") or norm_msg in _GENERIC_RESUME_TEXTS
    ):
        return True
    return False


def wake_teammate(
    root_swarm_id: str,
    scope_id: str,
    target_session: str,
    wakeup_text: str,
    *,
    ctx: Any = None,
    conn: Any = None,
    by_session: str = "",
    reason: str = "",
    step_id: int = 0,
    ticket: int = 0,
    allow_stand_in: bool = True,
    bypass_breaker: bool = False,
    reassign_step: bool = True,
    _cooldown_retry: bool = False,
    _exit_race_retry: bool = False,
) -> dict[str, Any]:
    """Wake a parked/errored teammate via atomic CAS + PersistentRunner, or steer if active."""
    wake_db = _db_for_scope_or_conn(conn, scope_id=scope_id, root_swarm_id=root_swarm_id, session_id=target_session)
    if conn is not None:
        c = conn
    else:
        c, _ = _connect_for_scope(wake_db)
    root_id = str(root_swarm_id or "").strip()
    if not root_id and scope_id:
        sc0 = _bus.scope_get(c, scope_id)
        root_id = str((sc0 or {}).get("root_swarm_id") or scope_id)

    member = (
        _bus.roster_find_in_tree(c, root_id, target_session)
        if root_id
        else _bus.roster_find_by_session(c, scope_id, target_session)
    )
    if member is None and scope_id:
        member = _bus.resolve_member(c, scope_id, target_session)
    if member is None:
        return {"ok": False, "woke": False, "error": f"member {target_session!r} not found"}

    m_scope_id = str(member["scope_id"])
    canon_sid = str(member["child_session"])
    role_name = str(member.get("role_name") or canon_sid)
    state = str(member.get("state") or "").lower()
    if state == "retired":
        return {"ok": False, "woke": False, "retired": True, "error": f"teammate {role_name!r} is retired"}
    tip_sid = str(member.get("tip_session_id") or "")
    if by_session and by_session in {canon_sid, tip_sid, str(target_session)}:
        return {"ok": False, "woke": False, "self_wake_blocked": True, "error": f"teammate @{role_name} cannot wake self"}

    scope = _bus.scope_get(c, m_scope_id)
    if not scope or scope.get("state") == "closed" or scope.get("closed_ts"):
        return {"ok": False, "woke": False, "error": f"scope {m_scope_id!r} is closed"}
    if scope.get("state") == "closing":
        _reopen_closing_scope(c, m_scope_id)

    sub_id_ref = str(member.get("subagent_id") or "")
    runner_exiting = _is_runner_exiting(m_scope_id, canon_sid)
    is_live, _live_ag = (False, None) if runner_exiting else _is_live_in_runtime(m_scope_id, canon_sid, sub_id_ref)
    if not _cooldown_retry and _should_coalesce_recent_wake(
        c,
        m_scope_id,
        canon_sid,
        ticket=int(ticket or 0),
        wakeup_text=wakeup_text,
        reason=reason,
        state=state,
        is_live=is_live,
    ):
        return {
            "ok": True,
            "woke": False,
            "coalesced": True,
            "reason": "coalesced_duplicate_wake",
            "scope_id": m_scope_id,
            "child_session": canon_sid,
        }
    is_warm_parked_reassignment = (
        reason == "reassigned" and state == "active" and not is_live and not runner_exiting
    )
    if not runner_exiting and not is_warm_parked_reassignment and (state in ("active", "spawning") or is_live):
        with _RUNNERS_LOCK:
            _STEER_REDELIVERY_CTX[(m_scope_id, canon_sid)] = (root_id, ctx)
        steered = steer_or_wake_active_runner(
            m_scope_id,
            canon_sid,
            wakeup_text,
            ticket=int(ticket or 0),
            subagent_id=sub_id_ref,
        )
        queued_stashed = False
        if not steered and (wakeup_text or "").strip():
            q_key = (m_scope_id, canon_sid)
            with _RUNNERS_LOCK:
                if q_key in _QUEUED_WAKES:
                    _QUEUED_WAKE_TEXTS.setdefault(q_key, []).append(wakeup_text.strip())
                    queued_stashed = True
            if not queued_stashed:
                steered = steer_or_wake_active_runner(
                    m_scope_id,
                    canon_sid,
                    wakeup_text,
                    ticket=int(ticket or 0),
                    subagent_id=sub_id_ref,
                )
        if not steered and not queued_stashed and ctx is not None and getattr(ctx, "subagent_lifecycle", None) is not None and step_id:
            st_row = _step_fetch(c, m_scope_id, step_id)
            pkt = _json_loads((st_row or {}).get("work_packet_json"), {})
            if pkt.get("_handle"):
                try:
                    steered = bool(ctx.subagent_lifecycle.steer(pkt["_handle"], wakeup_text))
                except Exception as exc:
                    logger.debug("subagent_lifecycle.steer fallback failed (%s): %s", canon_sid, exc)
        durable_pending = False
        retry_scheduled = False
        if not steered and not queued_stashed and (wakeup_text or "").strip():
            # Steer raced the runner's turn end (or no steer channel): never report a phantom queue.
            # Persist pending_wake so the watchdog replays it, and retry once after the runner parks.
            try:
                _db_write(
                    c,
                    lambda: c.execute(
                        "UPDATE roster SET pending_wake = 1 WHERE scope_id = ? AND child_session = ? AND state != 'retired'",
                        (m_scope_id, canon_sid),
                    ),
                )
                durable_pending = True
            except Exception as exc:
                logger.debug("pending_wake persist on steer miss failed (%s / %s): %s", m_scope_id, canon_sid, exc)
            if not _exit_race_retry and not _SHUTTING_DOWN:
                retry_db = wake_db
                retry_key = (m_scope_id, canon_sid)

                def _exit_race_rewake() -> None:
                    with _RUNNERS_LOCK:
                        _REDELIVERY_TIMERS.pop(retry_key, None)
                    if _SHUTTING_DOWN:
                        return
                    rc = None
                    rc_close = False
                    try:
                        rc, rc_close = _connect_for_scope(retry_db)
                        sc_rc = _bus.scope_get(rc, m_scope_id) or {}
                        if sc_rc.get("state") != "open" or sc_rc.get("closed_ts"):
                            return
                        wake_teammate(
                            root_id,
                            m_scope_id,
                            canon_sid,
                            wakeup_text,
                            ctx=ctx,
                            conn=rc,
                            by_session=by_session,
                            reason=reason or "exit_race_retry",
                            step_id=step_id,
                            ticket=ticket,
                            allow_stand_in=allow_stand_in,
                            bypass_breaker=True,
                            reassign_step=reassign_step,
                            _exit_race_retry=True,
                        )
                    except Exception as exc:
                        logger.debug("exit-race rewake failed (%s / %s): %s", m_scope_id, canon_sid, exc)
                    finally:
                        if rc_close and rc is not None:
                            with contextlib.suppress(Exception):
                                rc.close()

                rt = threading.Timer(EXIT_RACE_RETRY_DELAY_S, _exit_race_rewake)
                rt.daemon = True
                with _RUNNERS_LOCK:
                    prev_rt = _REDELIVERY_TIMERS.pop(retry_key, None)
                    _REDELIVERY_TIMERS[retry_key] = rt
                if prev_rt is not None:
                    with contextlib.suppress(Exception):
                        prev_rt.cancel()
                rt.start()
                retry_scheduled = True
        if steered or queued_stashed:
            _record_recent_wake(
                m_scope_id, canon_sid, ticket=int(ticket or 0), wakeup_text=wakeup_text, reason=reason
            )
        if (steered or queued_stashed) and is_live and not _is_runner_exiting(m_scope_id, canon_sid) and state not in ("active", "spawning", "retired"):
            try:
                _db_write(
                    c,
                    lambda: c.execute(
                        "UPDATE roster SET state='active', stopped_ts=NULL, last_seen_ts=? "
                        "WHERE scope_id=? AND child_session=? AND state!='retired'",
                        (time.time(), m_scope_id, canon_sid),
                    ),
                )
            except Exception as exc:
                logger.debug("roster active state sync failed (%s): %s", canon_sid, exc)
        signal_board_event()
        return {
            "ok": True,
            "woke": False,
            "steered": steered,
            "queued": (not steered) and (queued_stashed or durable_pending or retry_scheduled),
            "queued_stashed": queued_stashed,
            "queued_durable": durable_pending,
            "retry_scheduled": retry_scheduled,
            "live_registry_guard": bool(is_live and state not in ("active", "spawning")),
            "state": "active" if (is_live and (steered or queued_stashed)) else state,
            "scope_id": m_scope_id,
            "child_session": canon_sid,
        }

    allowed, trip_reason = _record_and_check_breaker(
        m_scope_id,
        by_session,
        canon_sid,
        member,
        scope,
        bypass_breaker=bypass_breaker,
        count_bounce=not _cooldown_retry,
        conn=c,
        ctx=ctx,
    )
    if not allowed:
        try:
            esc = _bus.escalation_open(
                c,
                m_scope_id,
                step_id=int(step_id or 0),
                asked_by=canon_sid,
                question=f"[Wake Breaker] @{role_name}: {trip_reason}",
                tried=wakeup_text[:300],
                audience="coordinator",
            )
            holder = str(esc.get("holder") or scope.get("owner_session") or "")
            if holder.strip().lower() in ("owner", "primary", ""):
                root_sc = _bus.scope_get(c, root_id) if (root_id and root_id != m_scope_id) else scope
                holder = str(scope.get("owner_session") or (root_sc or {}).get("owner_session") or "")
            if holder:
                notify_owner_or_wake(
                    c,
                    root_id,
                    m_scope_id,
                    holder,
                    f"[Wake Breaker in {m_scope_id}] @{role_name}: {trip_reason}",
                    ctx=ctx,
                    audience=(
                        "primary"
                        if holder == str(scope.get("owner_session") or "") and not scope.get("parent_scope_id")
                        else "coordinator"
                    ),
                    by_session=canon_sid,
                )
        except Exception as exc:
            logger.warning("wake breaker escalation open failed (%s / %s): %s", m_scope_id, canon_sid, exc)
        return {"ok": False, "woke": False, "breaker_tripped": True, "error": trip_reason}

    use_cooldown = (
        MIN_WAKE_COOLDOWN_S
        if (not bypass_breaker and reason not in ("tail_drain", "reassigned", "retry") and int(member.get("wake_count") or 0) >= 2)
        else 0.0
    )
    expected_wake_states: tuple[str, ...] = (
        ("waiting", "idle", "sleeping", "dormant", "error", "active")
        if is_warm_parked_reassignment
        else ("waiting", "idle", "sleeping", "dormant", "error")
    )
    if state == "dormant":
        react_dorm_fn = getattr(_bus, "roster_reactivate_dormant", None)
        if callable(react_dorm_fn):
            with contextlib.suppress(Exception):
                react_dorm_fn(c, m_scope_id, canon_sid)
    claimed = _bus.roster_try_wake(
        c,
        m_scope_id,
        canon_sid,
        expected_states=expected_wake_states,
        target_state="active",
        min_cooldown_s=use_cooldown,
    )
    if claimed is None:
        refreshed = _bus.member_row(c, m_scope_id, canon_sid)
        if refreshed and str(refreshed.get("state") or "") in ("waiting", "idle", "sleeping", "dormant", "error") and use_cooldown > 0:
            timer_key = (m_scope_id, canon_sid)

            def _delayed_wake() -> None:
                with _COOLDOWN_LOCK:
                    _COOLDOWN_TIMERS.pop(timer_key, None)
                if _SHUTTING_DOWN:
                    return
                chk_conn = None
                chk_close = False
                try:
                    chk_conn, chk_close = _connect_for_scope(wake_db)
                    sc_chk = _bus.scope_get(chk_conn, m_scope_id) or {}
                    root_chk = _bus.scope_get(chk_conn, root_id) if root_id and root_id != m_scope_id else sc_chk
                    if (
                        sc_chk.get("state") != "open"
                        or sc_chk.get("closed_ts")
                        or (root_chk and (root_chk.get("state") != "open" or root_chk.get("closed_ts")))
                    ):
                        return
                    wake_teammate(
                        root_id,
                        m_scope_id,
                        canon_sid,
                        wakeup_text,
                        ctx=ctx,
                        conn=chk_conn,
                        by_session=by_session,
                        reason=reason or "cooldown_retry",
                        step_id=step_id,
                        ticket=ticket,
                        allow_stand_in=allow_stand_in,
                        bypass_breaker=bypass_breaker,
                        _cooldown_retry=True,
                    )
                except Exception as exc:
                    logger.warning("delayed cooldown wake failed (%s / %s): %s", m_scope_id, canon_sid, exc)
                finally:
                    if chk_close and chk_conn is not None:
                        with contextlib.suppress(Exception):
                            chk_conn.close()

            _cancel_cooldown_timer(m_scope_id, canon_sid)
            try:
                _db_write(
                    c,
                    lambda: c.execute(
                        "UPDATE roster SET pending_wake = 1 WHERE scope_id = ? AND child_session = ? AND state != 'retired'",
                        (m_scope_id, canon_sid),
                    ),
                )
            except Exception as exc:
                logger.debug("pending_wake persist on cooldown defer failed (%s / %s): %s", m_scope_id, canon_sid, exc)
            t = threading.Timer(MIN_WAKE_COOLDOWN_S, _delayed_wake)
            t.daemon = True
            with _COOLDOWN_LOCK:
                if _SHUTTING_DOWN:
                    return {"ok": False, "woke": False, "error": "swarm runtime is shutting down"}
                _COOLDOWN_TIMERS[timer_key] = t
            t.start()
            return {"ok": True, "woke": False, "deferred_cooldown": True, "scope_id": m_scope_id, "child_session": canon_sid}
        if refreshed and str(refreshed.get("state") or "") == "active":
            steered = steer_or_wake_active_runner(
                m_scope_id, canon_sid, wakeup_text, ticket=int(ticket or 0), subagent_id=str(refreshed.get("subagent_id") or "")
            )
            return {"ok": True, "woke": False, "steered": steered, "race_loser": True, "scope_id": m_scope_id, "child_session": canon_sid}
        return {"ok": False, "woke": False, "error": "wake CAS failed (retired or scope closed)"}

    st_pre = _step_fetch(c, m_scope_id, int(step_id)) if step_id else None
    can_bind_step = False
    if step_id and st_pre is not None:
        existing_child = str(st_pre.get("child_session") or "")
        st_role = str(st_pre.get("role_profile") or "").strip().lower()
        member_role = str(claimed.get("role_profile") or "").strip().lower()
        is_coord_on_leaf = is_coordinator_role(member_role) and not is_coordinator_role(st_role)
        is_different_owner = bool(existing_child and existing_child != canon_sid)
        if reassign_step and not is_different_owner and not is_coord_on_leaf:
            can_bind_step = True

    if can_bind_step:
        _db_write(
            c,
            lambda: c.execute(
                "UPDATE steps SET child_session = ?, subagent_id = COALESCE(NULLIF(?, ''), subagent_id), "
                "status = CASE WHEN status IN ('pending', 'waiting', 'failed', 'blocked') THEN 'active' ELSE status END, "
                "started_ts = COALESCE(started_ts, ?), "
                # A retry consumes an attempt only for a real failure (crash or stall). Waiting/blocked
                # states must NEVER increment attempt, and no step may exceed its own max_attempts.
                "attempt = CASE "
                "WHEN status = 'failed' THEN MIN(attempt + 1, COALESCE(max_attempts, attempt + 1)) "
                "ELSE attempt END "
                "WHERE scope_id = ? AND step_id = ?",
                (canon_sid, str(claimed.get("subagent_id") or ""), time.time(), m_scope_id, int(step_id)),
            ),
        )

    allowed_paths = _json_loads(claimed.get("allowed_paths_json"), [])
    profile = get_role_profile(str(claimed.get("role_profile") or "coder"))
    eff_wake = resolve_effective_write_policy(profile, allowed_paths=allowed_paths)
    claim_notes: list[str] = []
    if eff_wake.can_write and not is_coordinator_role(profile.name) and allowed_paths:
        _, claim_notes = _prebind_member_claims(
            c,
            m_scope_id,
            canon_sid,
            allowed_paths,
            caller_session=by_session,
            owner_session=str(scope.get("owner_session") or ""),
        )

    unread = _bus.unread_mentions_for(c, m_scope_id, canon_sid, include_broadcast=False)
    injected_steer_ids = [
        int(m["id"])
        for m in unread
        if str(m.get("kind") or "").lower() == "steer" and m.get("id")
    ]
    max_injected_seq = max(
        [int(ticket or 0), *(int(m.get("id") or 0) for m in unread if m.get("id"))]
    )
    session_has_history = bool(
        claimed.get("tip_session_id")
        or claimed.get("endpoint")
        or claimed.get("stopped_ts")
        or int(claimed.get("wake_count") or 0) > 1
        or (st_pre is not None and str(st_pre.get("child_session") or "") == canon_sid)
    )
    lines = [f"Resuming @{role_name}:"]
    if can_bind_step:
        st_obj = _step_fetch(c, m_scope_id, int(step_id))
        if st_obj:
            if session_has_history:
                pkt_obj = _json_loads(st_obj.get("work_packet_json"), {})
                if reason != "reassigned":
                    obj_txt = str(pkt_obj.get("objective") or pkt_obj.get("brief") or st_obj.get("name") or "").strip()
                    lane_lbl = str(st_obj.get("lane_key") or st_obj.get("name") or step_id)
                    if obj_txt and obj_txt not in (wakeup_text or ""):
                        lines.append(f"Task #{step_id} (@{lane_lbl}): {_clip(obj_txt, 1200)}")
                f_delta = str(pkt_obj.get("failure_delta") or pkt_obj.get("last_failure") or "").strip()
                if f_delta and f_delta not in (wakeup_text or ""):
                    lines.append(f"Prior feedback:\n{f_delta}")
            else:
                lines.append(compile_work_packet(c, m_scope_id, st_obj))
    if claim_notes:
        lines.append("Paths currently held by other teammates: " + "; ".join(claim_notes))
    if wakeup_text:
        lines.append(wakeup_text)
    if unread:
        extra: list[str] = []
        tkt_int = int(ticket or 0)
        has_wake_body = bool((wakeup_text or "").strip())
        for m in unread[-20:]:
            if tkt_int > 0 and has_wake_body and int(m.get("id") or 0) == tkt_int:
                continue
            sender = m.get("sender_name") or m.get("sender_session")
            snippet = _clip(str(m.get("body") or ""), 2000)
            att_notes: list[str] = []
            atts = m.get("attachments")
            if isinstance(atts, list):
                for att in atts:
                    if not isinstance(att, dict):
                        continue
                    akind = str(att.get("kind") or "file").lower()
                    apath = str(att.get("path") or "")
                    aname = str(att.get("name") or apath or "attachment")
                    hint = "inspect with vision_analyze" if akind in ("image", "screenshot", "visual_diff") else "inspect with read_file"
                    att_notes.append(f"[{akind}: {aname} ({apath}) — {hint}]" if apath else f"[{akind}: {aname}]")
            att_suffix = (" " + " ".join(att_notes)) if att_notes else ""
            extra.append(f"@{sender}: {snippet}{att_suffix}")
        lines.append("Unread messages:\n" + "\n".join(extra))
    full_wake_msg = "\n\n".join(lines)

    p_agent = _resolve_live_parent_agent(ctx, root_id)
    if _can_persistent_resume(p_agent, claimed, allow_stand_in):
        ev_owner = _event_owner_for_scope(c, scope, m_scope_id)
        dispatch = _submit_persistent_child_turn(
            root_swarm_id=root_id,
            scope_id=m_scope_id,
            canon_sid=canon_sid,
            subagent_id=str(claimed.get("subagent_id") or ""),
            wakeup_text=full_wake_msg,
            parent_agent=p_agent,
            allow_stand_in=allow_stand_in,
            ctx=ctx,
            db_path=wake_db,
            root_owner_session=ev_owner,
        )
        if dispatch.get("ok"):
            _record_recent_wake(
                m_scope_id, canon_sid, ticket=int(ticket or 0), wakeup_text=wakeup_text, reason=reason
            )
            _publish_lifecycle_event(
                "lifecycle.wake",
                root_id,
                m_scope_id,
                canon_sid,
                {"role_name": role_name, "wake_count": int(claimed.get("wake_count") or 1), "reason": reason or "wake"},
                root_owner_session=ev_owner,
            )
            if max_injected_seq > 0 or injected_steer_ids:
                adv_fn = getattr(_bus, "roster_advance_wake_seq", None)
                if callable(adv_fn):
                    try:
                        adv_fn(
                            c,
                            m_scope_id,
                            canon_sid,
                            max_injected_seq,
                            steer_ids=injected_steer_ids or None,
                        )
                    except Exception as exc:
                        logger.debug("roster_advance_wake_seq failed (%s / %s): %s", m_scope_id, canon_sid, exc)
        signal_board_event()
        return {
            "ok": bool(dispatch.get("ok")),
            "woke": bool(dispatch.get("ok")),
            "mode": "persistent_runner",
            "scope_id": m_scope_id,
            "child_session": canon_sid,
            "wake_count": int(claimed.get("wake_count") or 1),
            **dispatch,
        }

    subagent_id = str(claimed.get("subagent_id") or "")
    if ctx is not None and hasattr(ctx, "dispatch_tool") and subagent_id:
        try:
            with _suppress_post_tool_call_hook(False):
                ctx.dispatch_tool("delegate_task", {"action": "continue", "subagent_id": subagent_id, "message": full_wake_msg})
            _record_recent_wake(
                m_scope_id, canon_sid, ticket=int(ticket or 0), wakeup_text=wakeup_text, reason=reason
            )
            _publish_lifecycle_event(
                "lifecycle.wake",
                root_id,
                m_scope_id,
                canon_sid,
                {"role_name": role_name, "wake_count": int(claimed.get("wake_count") or 1), "reason": reason or "wake"},
            )
            signal_board_event()
            return {
                "ok": True,
                "woke": True,
                "mode": "delegate_task.continue",
                "scope_id": m_scope_id,
                "child_session": canon_sid,
                "wake_count": int(claimed.get("wake_count") or 1),
            }
        except Exception as exc:
            logger.debug("delegate_task.continue wake failed (%s / %s): %s", m_scope_id, canon_sid, exc)

    _record_recent_wake(
        m_scope_id, canon_sid, ticket=int(ticket or 0), wakeup_text=wakeup_text, reason=reason
    )
    signal_board_event()
    return {
        "ok": True,
        "woke": True,
        "mode": "cas_only",
        "scope_id": m_scope_id,
        "child_session": canon_sid,
        "wake_count": int(claimed.get("wake_count") or 1),
    }


def replay_pending_wakes(conn: Any, root_swarm_id: str, *, ctx: Any = None) -> list[dict[str, Any]]:
    """Replay durable pending_wake=1 flags on waiting members after gateway restart."""
    if _SHUTTING_DOWN or not root_swarm_id:
        return []
    rows = conn.execute(
        "SELECT r.scope_id, r.child_session, r.role_name "
        "FROM roster r JOIN scopes s ON r.scope_id = s.scope_id "
        "WHERE s.root_swarm_id = ? AND s.state = 'open' AND s.closed_ts IS NULL "
        "AND r.state IN ('waiting', 'idle', 'sleeping') "
        "AND COALESCE(r.pending_wake, 0) = 1 "
        "ORDER BY r.last_seen_ts ASC",
        (str(root_swarm_id),),
    ).fetchall()
    results: list[dict[str, Any]] = []
    for r in rows:
        sid = str(r["scope_id"])
        cs = str(r["child_session"])
        st_row = conn.execute(
            "SELECT step_id, name FROM steps WHERE scope_id = ? AND child_session = ? "
            "AND status IN ('pending', 'active', 'waiting') ORDER BY step_id DESC LIMIT 1",
            (sid, cs),
        ).fetchone()
        unread = _bus.unread_mentions_for(conn, sid, cs, include_broadcast=False)
        st_id = int(st_row["step_id"]) if st_row is not None else 0
        if not st_id and not unread:
            with contextlib.suppress(Exception):
                _db_write(
                    conn,
                    lambda _sid=sid, _cs=cs: conn.execute(
                        "UPDATE roster SET pending_wake = 0 WHERE scope_id = ? AND child_session = ?",
                        (_sid, _cs),
                    ),
                )
            continue
        parts = ["Resuming pending task after gateway restart."]
        if st_row is not None:
            parts.append(f"Task: {st_row['name'] or ''}")
        wres = wake_teammate(
            str(root_swarm_id),
            sid,
            cs,
            " ".join(parts),
            ctx=ctx,
            conn=conn,
            reason="gateway_restart_replay",
            step_id=st_id,
            allow_stand_in=True,
            bypass_breaker=True,
        )
        results.append({"scope_id": sid, "child_session": cs, "step_id": st_id, "wake": wres})
    return results


def notify_owner_or_wake(
    conn: Any,
    root_swarm_id: str,
    scope_id: str,
    target_session: str,
    message: str,
    *,
    ctx: Any = None,
    audience: str = "",
    ticket: int = 0,
    board_seq: int = 0,
    step_id: int = 0,
    by_session: str = "",
    allow_closed: bool = False,
    bypass_dedup: bool = False,
) -> dict[str, Any]:
    """Wake target across the root_swarm_id tree (never silently dropping child-coord inject_message)."""
    scope = (_bus.scope_get(conn, scope_id) or {}) if scope_id else {}
    root_id = str(root_swarm_id or scope.get("root_swarm_id") or scope_id).strip()
    root_scope = _bus.scope_get(conn, root_id) if root_id and root_id != scope_id else scope
    if not allow_closed and (
        scope.get("state") == "closed"
        or scope.get("closed_ts")
        or (root_scope and (root_scope.get("state") == "closed" or root_scope.get("closed_ts")))
    ):
        return {"ok": False, "woke": False, "skipped": "scope_closed"}

    if audience == "human" or target_session == "human":
        signal_board_event()
        return {"ok": True, "woke": False, "audience": "human"}

    ticket_int = int(ticket or 0)
    bseq = int(board_seq or 0) or (_board_seq_for(conn, ticket_int) if ticket_int > 0 else 0)
    if ticket_int > 0 and not bypass_dedup:
        dedup_key = (root_id or scope_id, ticket_int)
        now_ts = time.monotonic()
        with _OWNER_NOTICE_LOCK:
            if len(_RECENT_OWNER_NOTICES) > 512:
                stale = [k for k, ts in _RECENT_OWNER_NOTICES.items() if now_ts - ts > 300.0]
                for k in stale:
                    _RECENT_OWNER_NOTICES.pop(k, None)
            prev_ts = _RECENT_OWNER_NOTICES.get(dedup_key)
            if prev_ts is not None and (now_ts - prev_ts) < 300.0:
                return {"ok": True, "woke": False, "deduped": True, "ticket": ticket_int, "board_seq": bseq}
            _RECENT_OWNER_NOTICES[dedup_key] = now_ts

    resolved_target = str(target_session or "").strip()
    if resolved_target.lstrip("@").lower() in ("owner", "primary"):
        resolved_target = str((root_scope or {}).get("owner_session") or "")

    # Unified coordinator/owner wake coalescing across hive_submit + subagent_stop
    if not bypass_dedup and resolved_target and by_session and ticket_int <= 0 and conn is not None:
        sender_step_sig: tuple[int, str, int] = (0, "", 0)
        with contextlib.suppress(Exception):
            s_row = conn.execute(
                "SELECT step_id, status, attempt FROM steps WHERE scope_id = ? AND child_session = ? "
                "ORDER BY (status = 'active') DESC, step_id DESC LIMIT 1",
                (scope_id, by_session),
            ).fetchone()
            if s_row is not None:
                sender_step_sig = (int(s_row["step_id"] or 0), str(s_row["status"] or ""), int(s_row["attempt"] or 1))
        if sender_step_sig != (0, "", 0):
            c_key = (scope_id, resolved_target, by_session)
            now_m = time.monotonic()
            with _COORD_WAKE_LOCK:
                if len(_RECENT_COORD_WAKES) > 512:
                    for k_old in [
                        k for k, v in _RECENT_COORD_WAKES.items()
                        if now_m - float(v.get("ts") or 0.0) > COORD_WAKE_COALESCE_WINDOW_S * 4
                    ]:
                        _RECENT_COORD_WAKES.pop(k_old, None)
                prev_cw = _RECENT_COORD_WAKES.get(c_key)
                if (
                    prev_cw is not None
                    and (now_m - float(prev_cw.get("ts") or 0.0)) < COORD_WAKE_COALESCE_WINDOW_S
                    and prev_cw.get("step_sig") == sender_step_sig
                ):
                    return {
                        "ok": True,
                        "woke": False,
                        "coalesced": True,
                        "reason": "coalesced_coordinator_wake",
                        "scope_id": scope_id,
                        "target": resolved_target,
                        "board_seq": bseq,
                    }
                _RECENT_COORD_WAKES[c_key] = {"ts": now_m, "step_sig": sender_step_sig}

    member = (
        _bus.roster_find_in_tree(conn, root_id, resolved_target)
        if root_id and resolved_target
        else _bus.roster_find_by_session(conn, scope_id, resolved_target)
    )
    if member is not None:
        return wake_teammate(
            root_id,
            str(member["scope_id"]),
            str(member["child_session"]),
            message,
            ctx=ctx,
            conn=conn,
            by_session=by_session,
            reason=audience or "notify",
            ticket=ticket_int,
            step_id=int(step_id or 0),
            bypass_breaker=True,
            reassign_step=False,
        )

    route_key = (
        str(_json_loads((scope or {}).get("loop_spec_json"), {}).get("owner_route_key") or "").strip()
        or str(_json_loads((root_scope or {}).get("loop_spec_json"), {}).get("owner_route_key") or "").strip()
    )
    root_owner = str((root_scope or {}).get("owner_session") or "")
    dest = route_key or resolved_target or root_owner
    if dest.lstrip("@").lower() in ("owner", "primary"):
        dest = route_key or root_owner
    is_final_closed = bool(
        allow_closed
        and (
            scope.get("state") == "closed"
            or scope.get("closed_ts")
            or (root_scope and (root_scope.get("state") == "closed" or root_scope.get("closed_ts")))
        )
    )
    if message.startswith(("[System note: swarm", "[swarm-notice ", "<!-- swarm ")):
        notice_body = message
        if is_final_closed and notice_body.startswith("[System note: swarm"):
            hdr_end = notice_body.find("]")
            if hdr_end != -1:
                hdr = notice_body[:hdr_end]
                extra_toks: list[str] = []
                if ticket_int > 0 and "msg_id=" not in hdr and "id=" not in hdr:
                    extra_toks.append(f"msg_id={ticket_int}")
                if "final=" not in hdr:
                    extra_toks.append("final=1")
                if extra_toks:
                    notice_body = hdr + " " + " ".join(extra_toks) + notice_body[hdr_end:]
    else:
        meta_parts = [f"scope={scope_id}"]
        if ticket_int > 0:
            meta_parts.append(f"msg_id={ticket_int}")
        if is_final_closed:
            meta_parts.append("final=1")
        notice_body = f"[System note: swarm {' '.join(meta_parts)}]\n{message}".strip()
    injected = False
    if ctx is not None and hasattr(ctx, "inject_message") and dest:
        with contextlib.suppress(Exception):
            res_inj = ctx.inject_message(notice_body, session_key=dest)
            injected = True if res_inj is None else bool(res_inj)
    signal_board_event()
    return {"ok": True, "woke": injected, "mode": "inject_message", "target": dest, "board_seq": bseq}


def _release_prebound_claims(conn: Any, scope_id: str, pre_holder: str, bound_claims: list[str]) -> int:
    """Release temporary step:<id> claims if a launch failed before child_session bound."""
    if not bound_claims or not pre_holder.startswith("step:"):
        return 0
    return _release_holder_claims(conn, scope_id, pre_holder)


def spawn_step(ctx: Any, conn: Any, scope_id: str, step_id: int, **overrides: Any) -> dict:
    """Validate budget & dependencies, pre-bind claims, compile packet, and launch step."""
    scope = _bus.scope_get(conn, scope_id)
    if not scope:
        return {"ok": False, "error": f"scope {scope_id!r} not found"}
    if scope.get("state") == "closed" or scope.get("closed_ts"):
        return {"ok": False, "error": f"scope {scope_id!r} is closed"}
    if scope.get("state") == "closing":
        _reopen_closing_scope(conn, scope_id)

    step = _step_fetch(conn, scope_id, step_id)
    if not step:
        return {"ok": False, "error": f"step {step_id} not found in scope {scope_id!r}"}

    packet_pre = _json_loads(step.get("work_packet_json"), {})
    orig_step_role = str(step.get("role_profile") or "").strip().lower()
    req_role_name = str(overrides.get("role_profile") or step.get("role_profile") or "coder")
    profile = get_role_profile(req_role_name)
    req_lane_key = str(
        overrides.get("lane_key")
        or step.get("lane_key")
        or packet_pre.get("lane_key")
        or step.get("name")
        or profile.name
    )

    prev_cs = str(step.get("child_session") or "").strip()
    prev_m = _bus.member_row(conn, scope_id, prev_cs) if prev_cs else None
    st_status = str(step.get("status") or "").strip().lower()

    if st_status in ("done", "skipped"):
        return {
            "ok": False,
            "error": f"Task @{req_lane_key} has already finished ({st_status}); pick a distinct name for follow-up work.",
        }
    if (
        st_status == "active"
        and (
            overrides.get("explicit_step_id")
            or (prev_cs and prev_m is not None and str(prev_m.get("state") or "") != "retired")
        )
    ):
        holder_lbl = (prev_m.get("role_name") or prev_cs) if prev_m else (prev_cs or "active teammate")
        return {
            "ok": False,
            "error": (
                f"@{req_lane_key} is already active (assigned to @{holder_lbl}); "
                "message them via hive_post or pick a distinct name."
            ),
        }
    if orig_step_role and is_coordinator_role(orig_step_role) != is_coordinator_role(profile.name):
        return {
            "ok": False,
            "error": (
                f"@{req_lane_key} already exists with role {orig_step_role!r}, incompatible with {profile.name!r}; "
                "choose a distinct name."
            ),
        }
    if st_status == "waiting" and overrides.get("explicit_step_id") and orig_step_role and orig_step_role != profile.name.lower():
        return {
            "ok": False,
            "error": (
                f"@{req_lane_key} is paused with role {orig_step_role!r}, incompatible with {profile.name!r}; "
                "choose a distinct name."
            ),
        }
    active_lane_conflict = conn.execute(
        "SELECT step_id, child_session FROM steps "
        "WHERE scope_id = ? AND step_id != ? AND LOWER(lane_key) = LOWER(?) AND status = 'active' "
        "LIMIT 1",
        (scope_id, int(step_id), req_lane_key),
    ).fetchone()
    if active_lane_conflict is not None:
        return {
            "ok": False,
            "error": f"@{req_lane_key} is already active in this team; message them via hive_post or choose a distinct name.",
        }
    if (
        overrides.get("explicit_step_id")
        and prev_cs
        and prev_m is not None
        and str(prev_m.get("state") or "") != "retired"
        and (
            str(prev_m.get("role_name") or "").strip().lower() not in ("", req_lane_key.lower())
            or str(prev_m.get("role_profile") or orig_step_role or "").strip().lower() not in ("", profile.name.lower())
        )
    ):
        return {
            "ok": False,
            "error": (
                f"@{req_lane_key} is already assigned to @{prev_m.get('role_name') or prev_cs}; "
                "choose a distinct name."
            ),
        }

    # Clear stale prior assignee before Find-or-Spawn/claim binding (fixes retired/pending/failed step respawn)
    if prev_cs:
        if prev_m is None or str(prev_m.get("state") or "") == "retired" or st_status in ("pending", "failed", "blocked"):
            clear_fn = getattr(_bus, "step_clear_assignee", None)
            if callable(clear_fn):
                clear_fn(conn, scope_id, int(step_id))
            else:
                _db_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE steps SET child_session = NULL, subagent_id = NULL WHERE scope_id = ? AND step_id = ?",
                        (scope_id, int(step_id)),
                    ),
                )
            step = _step_fetch(conn, scope_id, step_id) or step
            prev_cs = ""
            prev_m = None

    # Dependency check (list[int] or v10 dynamic DAG predicates via bus._deps_satisfied)
    deps = _load_depends_on_expr(step.get("depends_on_json"))
    dep_ids = _dep_step_ids(deps)
    if dep_ids:
        placeholders = ",".join("?" for _ in dep_ids)
        dep_rows = conn.execute(
            f"SELECT step_id, name, lane_key, status FROM steps WHERE scope_id = ? AND step_id IN ({placeholders})",
            (scope_id, *dep_ids),
        ).fetchall()
        by_id = {int(r["step_id"]): str(r["status"] or "").lower() for r in dep_rows}
        name_by_id = {
            int(r["step_id"]): str(r["lane_key"] or r["name"] or r["step_id"])
            for r in dep_rows
        }
        if not _deps_satisfied_compat(step, by_id):
            unmet = [d for d in dep_ids if by_id.get(d) not in ("done", "skipped")] or dep_ids
            waiting_on = [f"@{name_by_id[d]}" if d in name_by_id else str(d) for d in unmet]
            if overrides.get("queue_if_unmet"):
                pkt_q = _json_loads(step.get("work_packet_json"), {})
                q_updates: dict[str, Any] = {}
                if not pkt_q.get("auto_spawn_on_ready"):
                    q_updates["auto_spawn_on_ready"] = True
                raw_q_paths = overrides.get("allowed_paths") if overrides.get("allowed_paths") is not None else pkt_q.get("allowed_paths")
                if raw_q_paths and pkt_q.get("allowed_paths") != raw_q_paths:
                    q_updates["allowed_paths"] = raw_q_paths
                if overrides.get("model_tier") and pkt_q.get("model_tier") != overrides["model_tier"]:
                    q_updates["model_tier"] = overrides["model_tier"]
                if overrides.get("read_only") is not None and pkt_q.get("read_only") != bool(overrides["read_only"]):
                    q_updates["read_only"] = bool(overrides["read_only"])
                if overrides.get("workstream") and pkt_q.get("workstream") != overrides["workstream"]:
                    q_updates["workstream"] = overrides["workstream"]
                part_owner_q = _partition_owner_for_conn(conn, scope, scope_id)
                cur_db_q = _db_for_scope_or_conn(conn, scope_id=scope_id, root_swarm_id=str(scope.get("root_swarm_id") or scope_id))
                scratch_q = str(
                    pkt_q.get("scratch_dir")
                    or _lane_scratch_dir(scope_id, req_lane_key, root_owner_session=part_owner_q, db_path=cur_db_q)
                ).strip()
                if scratch_q and pkt_q.get("scratch_dir") != scratch_q:
                    q_updates["scratch_dir"] = scratch_q
                if q_updates:
                    _update_step_packet(conn, scope_id, int(step_id), q_updates)
                return {
                    "ok": True,
                    "queued": True,
                    "launched": False,
                    "mode": "queued",
                    "scope_id": scope_id,
                    "step_id": int(step_id),
                    "role_profile": profile.name,
                    "lane_key": req_lane_key,
                    "waiting_on": waiting_on,
                    "unmet_dependencies": unmet,
                }
            return {
                "ok": False,
                "error": f"waiting on prerequisites: {', '.join(waiting_on)}",
                "unmet_dependencies": unmet,
            }

    packet = _json_loads(step.get("work_packet_json"), {})
    lane_key = req_lane_key
    if str(step.get("role_profile") or "").strip().lower() != profile.name or str(step.get("lane_key") or "") != lane_key:
        _db_write(
            conn,
            lambda: conn.execute(
                "UPDATE steps SET role_profile = ?, lane_key = ? WHERE scope_id = ? AND step_id = ?",
                (profile.name, lane_key, scope_id, int(step_id)),
            ),
        )
        step = dict(step)
        step["role_profile"] = profile.name
        step["lane_key"] = lane_key
    caller_session = str(overrides.get("caller_session") or scope.get("owner_session") or "")
    read_only_raw = overrides["read_only"] if ("read_only" in overrides and overrides["read_only"] is not None) else packet.get("read_only")
    read_only: bool | None = bool(read_only_raw) if read_only_raw is not None else None
    workstream_src = overrides["workstream"] if ("workstream" in overrides and overrides["workstream"] is not None) else packet.get("workstream")
    workstream = str(workstream_src or "").strip()
    if workstream and callable(getattr(_bus, "pod_is_paused", None)):
        try:
            if _bus.pod_is_paused(conn, scope_id, workstream):
                return {
                    "ok": False,
                    "launched": False,
                    "paused": True,
                    "pod": workstream,
                    "scope_id": scope_id,
                    "step_id": int(step_id),
                    "error": f"Pod '{workstream}' is paused; resume it before launching new steps.",
                }
        except Exception:
            pass

    # Resolve write/read_only policy dynamically and provision per-lane scratch directory
    raw_allowed_src = overrides["allowed_paths"] if ("allowed_paths" in overrides and overrides["allowed_paths"] is not None) else packet.get("allowed_paths")
    raw_allowed = [str(x) for x in (raw_allowed_src or []) if str(x).strip()]
    part_owner_sp = _partition_owner_for_conn(conn, scope, scope_id)
    cur_db_sp = _db_for_scope_or_conn(conn, scope_id=scope_id, root_swarm_id=str(scope.get("root_swarm_id") or scope_id))
    scratch_dir = str(
        packet.get("scratch_dir")
        or _lane_scratch_dir(scope_id, lane_key, root_owner_session=part_owner_sp, db_path=cur_db_sp)
    ).strip()
    eff = resolve_effective_write_policy(profile, allowed_paths=raw_allowed, read_only=read_only)
    pkt_updates: dict[str, Any] = {}
    if scratch_dir and packet.get("scratch_dir") != scratch_dir:
        pkt_updates["scratch_dir"] = scratch_dir
        packet["scratch_dir"] = scratch_dir
    if ctx is not None and scratch_dir:
        with contextlib.suppress(Exception):
            os.makedirs(scratch_dir, exist_ok=True)
    if lane_key and packet.get("lane_key") != lane_key:
        pkt_updates["lane_key"] = lane_key
        packet["lane_key"] = lane_key
    if read_only is not None and packet.get("read_only") != read_only:
        pkt_updates["read_only"] = read_only
        packet["read_only"] = read_only
    if workstream and packet.get("workstream") != workstream:
        pkt_updates["workstream"] = workstream
        packet["workstream"] = workstream
    workspace_claims: list[str] = list(raw_allowed) if eff.can_write else []
    if not eff.can_write:
        if raw_allowed and not packet.get("review_paths"):
            pkt_updates["review_paths"] = raw_allowed
            pkt_updates["allowed_paths"] = []
            packet["review_paths"] = raw_allowed
            packet["allowed_paths"] = []
        allowed_paths: list[str] = []
    else:
        effective_allowed = list(raw_allowed)
        if (effective_allowed or is_coordinator_role(profile.name)) and scratch_dir and scratch_dir not in effective_allowed:
            effective_allowed.append(scratch_dir)
        if effective_allowed and packet.get("allowed_paths") != effective_allowed:
            pkt_updates["allowed_paths"] = effective_allowed
            packet["allowed_paths"] = effective_allowed
        allowed_paths = effective_allowed
    # Provision worktree if isolation='worktree' requested without pre-provisioned worktree_path
    wt_proj_sp = str(
        overrides.get("project_root")
        or packet.get("project_root")
        or _json_loads(scope.get("loop_spec_json"), {}).get("project_root")
        or ""
    ).strip()
    wt_path_sp = str(overrides.get("worktree_path") or packet.get("worktree_path") or "").strip()
    wt_branch_sp = str(overrides.get("branch_name") or packet.get("branch_name") or "").strip()
    wt_provisioned_here = bool(overrides.get("worktree_provisioned_here") or packet.get("worktree_provisioned_here"))
    if (
        not wt_path_sp
        and str(overrides.get("isolation") or packet.get("isolation") or "").strip().lower() == "worktree"
        and wt_proj_sp
    ):
        bus_root_sp = os.path.dirname(os.path.abspath(cur_db_sp)) if cur_db_sp else str(_path_utils.swarm_bus_root())
        wt_res = provision_worker_worktree(wt_proj_sp, bus_root_sp, scope_id, lane_key)
        if wt_res.get("ok") and wt_res.get("worktree_path"):
            wt_path_sp = str(wt_res["worktree_path"])
            wt_branch_sp = str(wt_res.get("branch_name") or "")
            wt_provisioned_here = not bool(wt_res.get("reused"))
            pkt_updates["worktree_path"] = wt_path_sp
            packet["worktree_path"] = wt_path_sp
            if wt_branch_sp:
                pkt_updates["branch_name"] = wt_branch_sp
                packet["branch_name"] = wt_branch_sp
            if wt_res.get("base_sha"):
                pkt_updates["base_sha"] = str(wt_res["base_sha"])
                packet["base_sha"] = str(wt_res["base_sha"])

    def _rollback_worktree() -> None:
        if not (wt_provisioned_here and wt_path_sp):
            return
        with contextlib.suppress(Exception):
            other_use = conn.execute(
                "SELECT 1 FROM roster WHERE scope_id = ? AND worktree_path = ? AND state != 'retired' LIMIT 1",
                (scope_id, wt_path_sp),
            ).fetchone()
            if other_use is not None:
                return
            _remove_single_worktree(wt_proj_sp, wt_path_sp, wt_branch_sp)
            _update_step_packet(conn, scope_id, int(step_id), {"worktree_path": "", "branch_name": ""})

    if pkt_updates:
        _update_step_packet(conn, scope_id, step_id, pkt_updates)
        step = _step_fetch(conn, scope_id, step_id) or step

    # Find-or-Spawn check BEFORE budget_check so reusing an existing teammate works at member cap
    existing_member: dict[str, Any] | None = None
    if not step.get("child_session"):
        erow = conn.execute(
            "SELECT * FROM roster WHERE scope_id = ? AND LOWER(role_name) = LOWER(?) AND state != 'retired' "
            "ORDER BY started_ts DESC LIMIT 1",
            (scope_id, lane_key),
        ).fetchone()
        if erow is not None:
            existing_member = dict(erow)
    elif prev_m is not None and str(prev_m.get("state") or "") != "retired":
        existing_member = prev_m

    if existing_member is None:
        budget = _bus.budget_check(conn, scope.get("root_swarm_id") or scope_id, scope_id)
        if not budget.get("ok", True):
            _rollback_worktree()
            return {
                "ok": False,
                "error": budget.get("reason") or budget.get("error") or "member budget exhausted",
                "budget": budget,
            }

    # Pre-bind exclusive claims (transferring coordinator/owner pre-held claims atomically)
    pre_holder = str(
        step.get("child_session")
        or (existing_member.get("child_session") if existing_member else "")
        or f"step:{step_id}"
    )
    bound_claims: list[str] = []
    if eff.can_write and not is_coordinator_role(profile.name) and workspace_claims:
        bound_claims, claim_conflict_notes = _prebind_member_claims(
            conn,
            scope_id,
            pre_holder,
            workspace_claims,
            caller_session=caller_session,
            owner_session=str(scope.get("owner_session") or ""),
        )
        if claim_conflict_notes:
            _release_prebound_claims(conn, scope_id, pre_holder, bound_claims)
            _rollback_worktree()
            return {
                "ok": False,
                "error": f"claim conflict on {claim_conflict_notes[0]}",
                "conflicts": claim_conflict_notes,
            }

    tier_name = str(overrides.get("model_tier") or packet.get("model_tier") or profile.default_model_tier)
    tier_spec = _resolve_model_tier_spec(ctx, tier_name)
    model = tier_spec["model"]
    provider = tier_spec["provider"]
    if overrides.get("model"):
        model = str(overrides["model"])
    if overrides.get("provider"):
        provider = str(overrides["provider"])
    if profile.can_judge and not overrides.get("model"):
        cf_sel = getattr(_policies, "select_cross_family_judge_model", None)
        cf_inf = getattr(_policies, "infer_model_family", None)
        if callable(cf_sel) and callable(cf_inf):
            author_fam = ""
            tgt_sid = int(packet.get("verify_of_step") or packet.get("target_step_id") or 0)
            if tgt_sid > 0:
                t_st = _step_fetch(conn, scope_id, tgt_sid)
                author_fam = str((t_st or {}).get("author_model_family") or "").strip()
            if not author_fam:
                with contextlib.suppress(Exception):
                    r_af = conn.execute(
                        "SELECT author_model_family FROM steps WHERE scope_id = ? AND trim(COALESCE(author_model_family, '')) != '' ORDER BY step_id DESC LIMIT 1",
                        (scope_id,),
                    ).fetchone()
                    if r_af is not None:
                        author_fam = str(r_af["author_model_family"] or "")
            cands: list[str] = list(overrides.get("candidate_models") or ())
            for t_k in ("reasoning", "coding", "vision", "fast"):
                sp_c = _resolve_model_tier_spec(ctx, t_k)
                if sp_c.get("model"):
                    m_full = f"{sp_c['provider']}/{sp_c['model']}" if sp_c.get("provider") else str(sp_c["model"])
                    if m_full not in cands:
                        cands.append(m_full)
            if author_fam and cands:
                picked = cf_sel(author_fam, cands)
                if picked and cf_inf(picked) != author_fam:
                    if "/" in picked and ":" not in picked:
                        provider, model = picked.split("/", 1)
                    else:
                        model = picked
    with contextlib.suppress(Exception):
        cf_inf = getattr(_policies, "infer_model_family", None)
        if callable(cf_inf) and model:
            fam = cf_inf(model)
            cols_st = {r[1] for r in conn.execute("PRAGMA table_info(steps)").fetchall()}
            if "author_model_family" in cols_st:
                _db_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE steps SET author_model_family = ? WHERE scope_id = ? AND step_id = ?",
                        (fam, scope_id, int(step_id)),
                    ),
                )
    reasoning_effort = _resolve_reasoning_effort(ctx, profile, tier_spec, overrides=overrides, packet=packet)
    service_tier = str(overrides.get("service_tier") or packet.get("service_tier") or tier_spec.get("service_tier") or "").strip() or None

    parent_enabled = _parent_enabled_toolsets(
        ctx,
        overrides,
        root_swarm_id=str(scope.get("root_swarm_id") or scope_id),
    )
    explicit_ts = overrides["toolsets"] if ("toolsets" in overrides and overrides["toolsets"] is not None) else packet.get("toolsets")
    toolsets = resolve_child_toolsets(profile, parent_enabled, explicit_toolsets=explicit_ts)
    disallowed_mcp = disallowed_parent_mcp_toolsets(parent_enabled, profile, explicit_toolsets=explicit_ts)

    work_packet = compile_work_packet(conn, scope_id, step)
    goal_text = str(packet.get("objective") or step.get("name") or f"Execute step {step_id}")
    tag_prefix = f"[{scope_id}#{step_id}]"
    tagged_goal = goal_text if goal_text.startswith(tag_prefix) else f"{tag_prefix} {goal_text}"
    next_attempt = max(1, int(step.get("attempt") or 1))

    launch_spec = {
        "goal": tagged_goal,
        "context": work_packet,
        "role": profile.hermes_role,
        "role_profile": profile.name,
        "model": model,
        "provider": provider,
        **({"reasoning_effort": reasoning_effort} if reasoning_effort else {}),
        "allowed_toolsets": list(toolsets),
        **({"disabled_toolsets": list(disallowed_mcp)} if disallowed_mcp else {}),
        "lane_key": lane_key,
        "scope_id": scope_id,
        "step_id": step_id,
        "attempt": next_attempt,
        "read_only": not eff.can_write,
        **({"workstream": workstream} if workstream else {}),
    }

    if ctx is None:
        return {
            "ok": True,
            "launched": False,
            "mode": "spec_only",
            "scope_id": scope_id,
            "step_id": step_id,
            "role_profile": profile.name,
            "lane_key": lane_key,
            "allowed_toolsets": list(toolsets),
            "bound_claims": bound_claims,
            "launch_spec": launch_spec,
        }

    launch_errors: list[str] = []
    _ensure_watchdog_started(ctx)
    root_swarm_id = str(scope.get("root_swarm_id") or scope_id)

    # Find-or-Spawn reservation when step is unassigned
    def _reuse_existing_member(res_row: dict[str, Any]) -> dict[str, Any]:
        _release_prebound_claims(conn, scope_id, pre_holder, bound_claims)
        existing_cs = str(res_row["child_session"])
        prev_role = str(res_row.get("role_profile") or "").strip().lower()
        new_role = str(profile.name).strip().lower()
        update_cols: list[str] = []
        update_vals: list[Any] = []
        if new_role and prev_role != new_role:
            update_cols.append("role_profile = ?")
            update_vals.append(new_role)
        if eff.can_write and allowed_paths:
            prev_paths = _json_loads(res_row.get("allowed_paths_json"), [])
            merged_paths = list(dict.fromkeys([*(str(x) for x in prev_paths if x), *(str(x) for x in allowed_paths if x)]))
            if merged_paths != prev_paths:
                update_cols.append("allowed_paths_json = ?")
                update_vals.append(json.dumps(merged_paths))
        elif read_only is True:
            prev_paths = _json_loads(res_row.get("allowed_paths_json"), [])
            if prev_paths:
                update_cols.append("allowed_paths_json = ?")
                update_vals.append("[]")
        if list(toolsets):
            prev_ts = _json_loads(res_row.get("toolsets_json"), [])
            if list(toolsets) != prev_ts:
                update_cols.append("toolsets_json = ?")
                update_vals.append(json.dumps(list(toolsets)))
        if update_cols:
            _db_write(
                conn,
                lambda: conn.execute(
                    f"UPDATE roster SET {', '.join(update_cols)} WHERE scope_id = ? AND child_session = ?",
                    (*update_vals, scope_id, existing_cs),
                ),
            )
        scope_note = (
            f"Editable paths: {', '.join(str(p) for p in allowed_paths[:16])}"
            if (eff.can_write and allowed_paths)
            else ("Write permissions: read-only (do not modify files)" if not eff.can_write else "Editable paths: workspace defaults")
        )
        cmd_hdr = str(packet.get("acceptance_cmd") or step.get("evidence_cmd") or "").strip()
        ws_note = f" | workstream: {workstream}" if workstream else ""
        wake_prompt = (
            f"Updated assignment (@{lane_key}, {profile.name}{ws_note}):\n"
            f"{goal_text}\n"
            f"{scope_note}"
            + (f"\nScratch directory: {scratch_dir}" if scratch_dir else "")
            + (f"\nChecks: {cmd_hdr}" if cmd_hdr else "")
        )
        wres = wake_teammate(
            root_swarm_id,
            scope_id,
            existing_cs,
            wake_prompt,
            ctx=ctx,
            conn=conn,
            by_session=caller_session,
            reason="reassigned",
            step_id=step_id,
            bypass_breaker=True,
        )
        return {
            "ok": bool(wres.get("ok")),
            "launched": bool(wres.get("woke") or wres.get("steered") or wres.get("queued")),
            "reused": True,
            "mode": wres.get("mode", "wake_teammate"),
            "scope_id": scope_id,
            "step_id": step_id,
            "child_session": existing_cs,
            "role_profile": profile.name,
            "lane_key": lane_key,
            "wake": wres,
        }

    if existing_member is not None:
        return _reuse_existing_member(existing_member)

    placeholder_session = ""
    if not step.get("child_session"):
        ephemeral_flag = bool(overrides.get("ephemeral")) if "ephemeral" in overrides else bool(profile.ephemeral)
        placeholder_session = f"spawning:{scope_id}:{step_id}:{uuid.uuid4().hex[:8]}"
        reserved, res_row, res_reason = _bus.roster_try_reserve_spawn(
            conn,
            scope_id,
            lane_key,
            profile.name,
            placeholder_session,
            parent_session=caller_session,
            ephemeral=ephemeral_flag,
            allowed_paths=allowed_paths,
        )
        if res_reason == "exists" and res_row is not None:
            return _reuse_existing_member(res_row)
        if not reserved:
            _release_prebound_claims(conn, scope_id, pre_holder, bound_claims)
            _rollback_worktree()
            return {
                "ok": False,
                "launched": False,
                "error": res_reason or "spawn reservation failed",
                "scope_id": scope_id,
                "step_id": step_id,
                "role_profile": profile.name,
                "lane_key": lane_key,
                "launch_spec": launch_spec,
            }
        if wt_path_sp:
            _db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE roster SET worktree_path = ? WHERE scope_id = ? AND child_session = ?",
                    (wt_path_sp, scope_id, placeholder_session),
                ),
            )

    def _cleanup_placeholder() -> None:
        if placeholder_session:
            with contextlib.suppress(Exception):
                def _del() -> None:
                    conn.execute(
                        "DELETE FROM roster WHERE scope_id = ? AND child_session = ? AND state = 'spawning'",
                        (scope_id, placeholder_session),
                    )
                    conn.execute(
                        "DELETE FROM cursors WHERE scope_id = ? AND child_session = ?",
                        (scope_id, placeholder_session),
                    )

                _db_write(conn, _del)

    # Path A: Plugin-native PersistentRunner when real Hermes AIAgent parent is live
    cur_parent = _get_active_subagent_parent() if callable(_get_active_subagent_parent) else None
    cur_depth = int(getattr(cur_parent, "_delegate_depth", 0) or 0) if cur_parent is not None else 0
    if cur_parent is not None and cur_depth == 0:
        remember_scope_owner(root_swarm_id)
    live_parent = _resolve_live_parent_agent(ctx, root_swarm_id)
    if _is_real_ai_agent(live_parent):
        build_fn = _lazy_hermes_attr("agent.subagents.results", "_build_child_preserving_parent_tools")
        run_fn = _lazy_hermes_attr("agent.subagents.results", "_run_child_lifecycle")
        if callable(build_fn) and callable(run_fn):
            promoted_child_sid = ""

            def _rollback_path_a() -> None:
                if not promoted_child_sid:
                    return

                def _rb() -> None:
                    conn.execute(
                        "UPDATE steps SET child_session = NULL, subagent_id = NULL, "
                        "status = CASE WHEN status = 'active' THEN 'pending' ELSE status END "
                        "WHERE scope_id = ? AND step_id = ? AND child_session = ?",
                        (scope_id, int(step_id), promoted_child_sid),
                    )
                    if bound_claims and pre_holder.startswith("step:"):
                        conn.execute(
                            "UPDATE claims SET holder_session = ? WHERE scope_id = ? AND holder_session = ?",
                            (pre_holder, scope_id, promoted_child_sid),
                        )
                    else:
                        conn.execute(
                            "DELETE FROM claims WHERE scope_id = ? AND holder_session = ?",
                            (scope_id, promoted_child_sid),
                        )
                    if placeholder_session:
                        ex_ph = conn.execute(
                            "SELECT 1 FROM roster WHERE scope_id = ? AND child_session = ?",
                            (scope_id, placeholder_session),
                        ).fetchone()
                        if ex_ph is None:
                            conn.execute(
                                "UPDATE roster SET child_session = ?, tip_session_id = '', subagent_id = '', state = 'spawning' "
                                "WHERE scope_id = ? AND child_session = ?",
                                (placeholder_session, scope_id, promoted_child_sid),
                            )
                        else:
                            conn.execute(
                                "DELETE FROM roster WHERE scope_id = ? AND child_session = ?",
                                (scope_id, promoted_child_sid),
                            )
                    else:
                        conn.execute(
                            "DELETE FROM roster WHERE scope_id = ? AND child_session = ?",
                            (scope_id, promoted_child_sid),
                        )
                    conn.execute(
                        "DELETE FROM cursors WHERE scope_id = ? AND child_session = ?",
                        (scope_id, promoted_child_sid),
                    )

                try:
                    _db_write(conn, _rb)
                except Exception as rb_exc:
                    logger.warning("Path A rollback failed (%s / %s): %s", scope_id, promoted_child_sid, rb_exc)

            try:
                if lane_key and str(step.get("lane_key") or "") != lane_key:
                    _db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE steps SET lane_key = ? WHERE scope_id = ? AND step_id = ?",
                            (lane_key, scope_id, int(step_id)),
                        ),
                    )
                with bind_scope_owner(root_swarm_id), _suppress_post_tool_call_hook(False), _with_parent_disabled_toolsets(live_parent, disallowed_mcp):
                    child = build_fn(
                        **_build_child_kwargs(
                            goal=tagged_goal,
                            context=work_packet,
                            toolsets=list(toolsets),
                            model=model,
                            parent_agent=live_parent,
                            override_provider=provider,
                            override_reasoning_effort=reasoning_effort,
                            override_service_tier=service_tier,
                            disabled_toolsets=disallowed_mcp or None,
                            role=profile.hermes_role,
                        )
                    )
                child_sid = str(getattr(child, "session_id", "") or "")
                subagent_id = str(getattr(child, "_subagent_id", "") or "")
                if child_sid:
                    _attach_child_stream_callbacks(child, root_swarm_id, scope_id, child_sid)
                resume_meta = getattr(child, "_delegate_resume", {}) or {}
                ep_json = json.dumps(list(resume_meta.get("endpoint") or ()))
                root_parent_sid = str(getattr(live_parent, "session_id", "") or "")
                if placeholder_session and child_sid:
                    _bus.roster_promote_spawn(
                        conn,
                        scope_id,
                        placeholder_session,
                        child_sid,
                        subagent_id=subagent_id,
                        goal=tagged_goal,
                        context=work_packet,
                        toolsets=list(toolsets),
                        model=model or "",
                        provider=provider or "",
                        endpoint=ep_json,
                        root_parent_session_id=root_parent_sid,
                        allowed_paths=allowed_paths,
                    )
                    promoted_child_sid = child_sid
                    if lane_key or work_packet:
                        try:
                            _db_write(
                                conn,
                                lambda: conn.execute(
                                    "UPDATE roster SET role_name = ?, role_profile = ?, context = ? "
                                    "WHERE scope_id = ? AND child_session = ?",
                                    (lane_key, profile.name, work_packet, scope_id, child_sid),
                                ),
                            )
                        except Exception as exc:
                            logger.debug("roster lane_key sync failed (%s / %s): %s", scope_id, child_sid, exc)
                if bound_claims and pre_holder.startswith("step:") and child_sid:
                    try:
                        _bus.claim_transfer(conn, scope_id, pre_holder, child_sid)
                    except Exception as exc:
                        logger.debug("claim_transfer failed (%s / %s): %s", pre_holder, child_sid, exc)
                _db_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE steps SET child_session = COALESCE(NULLIF(?, ''), child_session), "
                        "subagent_id = ?, lane_key = ?, status = 'active', started_ts = COALESCE(started_ts, ?) "
                        "WHERE scope_id = ? AND step_id = ?",
                        (child_sid, subagent_id, lane_key, time.time(), scope_id, int(step_id)),
                    ),
                )
                _update_step_packet(conn, scope_id, step_id, {"lane_key": lane_key})
                ev_owner_sp = _event_owner_for_scope(conn, scope, scope_id)
                dispatch = _submit_persistent_child_turn(
                    root_swarm_id=root_swarm_id,
                    scope_id=scope_id,
                    canon_sid=child_sid or placeholder_session,
                    subagent_id=subagent_id,
                    wakeup_text=tagged_goal,
                    child=child,
                    parent_agent=live_parent,
                    ctx=ctx,
                    db_path=cur_db_sp,
                    root_owner_session=ev_owner_sp,
                )
                if dispatch.get("ok"):
                    _publish_lifecycle_event(
                        "lifecycle.spawn",
                        root_swarm_id,
                        scope_id,
                        child_sid or placeholder_session,
                        {"role_name": lane_key, "role_profile": profile.name, "step_id": step_id, "workstream": workstream},
                        root_owner_session=ev_owner_sp,
                    )
                    signal_board_event()
                    return {
                        "ok": True,
                        "launched": True,
                        "mode": "persistent_runner",
                        "scope_id": scope_id,
                        "step_id": step_id,
                        "child_session": child_sid or None,
                        "subagent_id": subagent_id,
                        "role_profile": profile.name,
                        "lane_key": lane_key,
                        "allowed_toolsets": list(toolsets),
                        "bound_claims": bound_claims,
                    }
                _rollback_path_a()
                launch_errors.append(f"persistent_runner: {dispatch.get('error') or 'failed'}")
            except Exception as exc:
                _rollback_path_a()
                logger.warning("PersistentRunner initial launch error (%s): %s", scope_id, exc)
                launch_errors.append(f"persistent_runner: {exc}")

    # Path B: ctx.subagent_lifecycle (test / legacy fallback)
    lifecycle = getattr(ctx, "subagent_lifecycle", None)
    launch_req_cls = _subagent_lifecycle_attr("SubagentLaunchRequest") or SubagentLaunchRequest
    lifecycle_err_cls = _subagent_lifecycle_attr("SubagentLifecycleError") or SubagentLifecycleError or RuntimeError
    if lifecycle is not None and launch_req_cls is not None:
        corr_id = f"hive:{scope_id}:{step_id}:a{next_attempt}:{int(time.time() * 1000)}"
        req = launch_req_cls(
            goal=tagged_goal,
            context=work_packet,
            role=profile.hermes_role,
            model=model,
            provider=provider,
            allowed_toolsets=toolsets,
            parent_session_id=None,
            correlation_id=corr_id,
            metadata={
                "scope_id": scope_id,
                "step_id": step_id,
                "role_profile": profile.name,
                "lane_key": lane_key,
                "attempt": next_attempt,
            },
        )

        def _do_launch() -> Any:
            with _suppress_post_tool_call_hook(False):
                return lifecycle.launch(req)

        try:
            if cur_parent is None or cur_depth > 0:
                with _ROOT_OWNERS_LOCK:
                    has_remembered = root_swarm_id in _ROOT_OWNERS
                with bind_scope_owner(root_swarm_id) as bound_root:
                    if bound_root is None and (cur_depth > 0 or has_remembered):
                        _cleanup_placeholder()
                        _release_prebound_claims(conn, scope_id, pre_holder, bound_claims)
                        _notify_parent(
                            ctx,
                            scope,
                            f"[System note: swarm scope={scope_id} step_ready={step_id}]\nTask @{lane_key} awaits parent launch.",
                        )
                        return {
                            "ok": False,
                            "launched": False,
                            "deferred_to_parent": True,
                            "error": "root parent agent unavailable/closed; notified owner via inject_message",
                            "scope_id": scope_id,
                            "step_id": step_id,
                            "role_profile": profile.name,
                            "lane_key": lane_key,
                            "launch_spec": launch_spec,
                        }
                    handle = _do_launch()
            else:
                handle = _do_launch()

            handle_dict = handle.to_dict() if hasattr(handle, "to_dict") else dict(handle)
            subagent_id = str(handle_dict.get("subagent_id") or "")
            if placeholder_session and subagent_id:
                with contextlib.suppress(Exception):
                    _db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE roster SET subagent_id = ?, goal = ?, context = ?, toolsets_json = ? "
                            "WHERE scope_id = ? AND child_session = ?",
                            (subagent_id, tagged_goal, work_packet, json.dumps(list(toolsets)), scope_id, placeholder_session),
                        ),
                    )
            _db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE steps SET subagent_id = ?, lane_key = ?, "
                    "child_session = COALESCE(NULLIF(child_session, ''), ?) "
                    "WHERE scope_id = ? AND step_id = ?",
                    (subagent_id, lane_key, placeholder_session or "", scope_id, int(step_id)),
                ),
            )
            _update_step_packet(conn, scope_id, step_id, {"_handle": handle_dict, "lane_key": lane_key})
            _publish_lifecycle_event(
                "lifecycle.spawn",
                root_swarm_id,
                scope_id,
                placeholder_session or subagent_id,
                {"role_name": lane_key, "role_profile": profile.name, "step_id": step_id, "workstream": workstream},
            )
            signal_board_event()
            return {
                "ok": True,
                "launched": True,
                "mode": "subagent_lifecycle",
                "scope_id": scope_id,
                "step_id": step_id,
                "child_session": placeholder_session or None,
                "subagent_id": subagent_id,
                "role_profile": profile.name,
                "lane_key": lane_key,
                "allowed_toolsets": list(toolsets),
                "bound_claims": bound_claims,
            }
        except lifecycle_err_cls as exc:
            logger.debug("subagent_lifecycle.launch fallback (%s): %s", scope_id, exc)
            launch_errors.append(f"subagent_lifecycle: {exc}")
        except Exception as exc:
            logger.warning("subagent_lifecycle.launch error (%s): %s", scope_id, exc)
            launch_errors.append(f"subagent_lifecycle: {exc}")
    else:
        launch_errors.append("subagent_lifecycle unavailable")

    dispatch_fn = getattr(ctx, "dispatch_tool", None)
    if callable(dispatch_fn):
        try:
            raw = dispatch_fn(
                "delegate_task",
                {"tasks": [{"goal": tagged_goal, "context": work_packet}]},
            )
            parsed = _json_loads(raw, {})
            if isinstance(parsed, dict) and parsed.get("ok") is False:
                launch_errors.append(f"delegate_task: {parsed.get('error') or 'failed'}")
            else:
                subagent_id = str(parsed.get("subagent_id") or "")
                if not subagent_id and isinstance(parsed.get("tasks"), list) and parsed["tasks"]:
                    subagent_id = str(parsed["tasks"][0].get("subagent_id") or "")
                if placeholder_session and subagent_id:
                    with contextlib.suppress(Exception):
                        _db_write(
                            conn,
                            lambda: conn.execute(
                                "UPDATE roster SET subagent_id = ?, goal = ?, context = ?, toolsets_json = ? "
                                "WHERE scope_id = ? AND child_session = ?",
                                (subagent_id, tagged_goal, work_packet, json.dumps(list(toolsets)), scope_id, placeholder_session),
                            ),
                        )
                if subagent_id or placeholder_session:
                    _db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE steps SET subagent_id = COALESCE(NULLIF(?, ''), subagent_id), "
                            "lane_key = ?, child_session = COALESCE(NULLIF(child_session, ''), ?) "
                            "WHERE scope_id = ? AND step_id = ?",
                            (subagent_id, lane_key, placeholder_session or "", scope_id, int(step_id)),
                        ),
                    )
                _publish_lifecycle_event(
                    "lifecycle.spawn",
                    root_swarm_id,
                    scope_id,
                    placeholder_session or subagent_id,
                    {"role_name": lane_key, "role_profile": profile.name, "step_id": step_id, "workstream": workstream},
                )
                signal_board_event()
                return {
                    "ok": True,
                    "launched": True,
                    "mode": "delegate_task",
                    "scope_id": scope_id,
                    "step_id": step_id,
                    "child_session": placeholder_session or None,
                    "subagent_id": subagent_id or None,
                    "role_profile": profile.name,
                    "lane_key": lane_key,
                    "allowed_toolsets": list(toolsets),
                    "bound_claims": bound_claims,
                    "delegate_result": parsed or raw,
                }
        except Exception as exc:
            launch_errors.append(f"delegate_task: {exc}")
    else:
        launch_errors.append("delegate_task unavailable")

    _cleanup_placeholder()
    _release_prebound_claims(conn, scope_id, pre_holder, bound_claims)
    _rollback_worktree()
    return {
        "ok": False,
        "launched": False,
        "error": "; ".join(launch_errors) or "no live launch path available",
        "scope_id": scope_id,
        "step_id": step_id,
        "role_profile": profile.name,
        "lane_key": lane_key,
        "launch_spec": launch_spec,
    }


def _resolve_target(conn: Any, scope_id: str, target: str) -> dict[str, Any]:
    """Resolve target (step_id, child_session, role_name, lane_key) in a scope."""
    ref = (target or "").strip().lstrip("@").strip()
    if not ref:
        raise ValueError("target is required")

    if ref.isdigit():
        step = _step_fetch(conn, scope_id, int(ref))
        if step:
            packet = _json_loads(step.get("work_packet_json"), {})
            return {
                "step_id": int(step["step_id"]),
                "child_session": step.get("child_session") or "",
                "subagent_id": step.get("subagent_id") or "",
                "role_name": step.get("lane_key") or step.get("name") or "",
                "handle": packet.get("_handle"),
            }

    # Try bus.resolve_member first if present
    resolver = getattr(_bus, "resolve_member", None)
    if callable(resolver):
        with contextlib.suppress(Exception):
            member = resolver(conn, scope_id, ref)
            if isinstance(member, dict):
                cs = str(member.get("child_session") or "")
                step_row = conn.execute(
                    "SELECT * FROM steps WHERE scope_id = ? AND child_session = ? ORDER BY step_id DESC LIMIT 1",
                    (scope_id, cs),
                ).fetchone()
                packet = _json_loads(step_row["work_packet_json"], {}) if step_row else {}
                return {
                    "step_id": int(step_row["step_id"]) if step_row else 0,
                    "child_session": cs,
                    "subagent_id": str(member.get("subagent_id") or (step_row["subagent_id"] if step_row else "") or ""),
                    "role_name": str(member.get("role_name") or ""),
                    "handle": packet.get("_handle"),
                }

    rows = conn.execute("SELECT * FROM roster WHERE scope_id = ?", (scope_id,)).fetchall()
    low = ref.lower()
    for r in rows:
        rd = dict(r)
        cs = str(rd.get("child_session") or "")
        rn = str(rd.get("role_name") or "").lower()
        if cs == ref or cs.endswith(ref) or rn == low or str(rd.get("subagent_id") or "") == ref:
            step_row = conn.execute(
                "SELECT * FROM steps WHERE scope_id = ? AND child_session = ? ORDER BY step_id DESC LIMIT 1",
                (scope_id, cs),
            ).fetchone()
            packet = _json_loads(step_row["work_packet_json"], {}) if step_row else {}
            return {
                "step_id": int(step_row["step_id"]) if step_row else 0,
                "child_session": cs,
                "subagent_id": str(rd.get("subagent_id") or (step_row["subagent_id"] if step_row else "") or ""),
                "role_name": str(rd.get("role_name") or ""),
                "handle": packet.get("_handle"),
            }

    step_row = conn.execute(
        "SELECT * FROM steps WHERE scope_id = ? AND (LOWER(lane_key) = ? OR LOWER(name) = ?) ORDER BY step_id DESC LIMIT 1",
        (scope_id, low, low),
    ).fetchone()
    if step_row:
        sd = dict(step_row)
        packet = _json_loads(sd.get("work_packet_json"), {})
        return {
            "step_id": int(sd["step_id"]),
            "child_session": str(sd.get("child_session") or ""),
            "subagent_id": str(sd.get("subagent_id") or ""),
            "role_name": str(sd.get("lane_key") or sd.get("name") or ""),
            "handle": packet.get("_handle"),
        }

    raise ValueError(f"no member or step matching {target!r} in scope {scope_id!r}")


def _scope_session_labels(conn: Any, scope_id: str, scope: dict | None = None) -> dict[str, str]:
    labels: dict[str, str] = {}
    sc = scope or _bus.scope_get(conn, scope_id) or {}
    root_id = str(sc.get("root_swarm_id") or scope_id)
    root_sc = _bus.scope_get(conn, root_id) if root_id != scope_id else sc
    root_owner = str((root_sc or sc).get("owner_session") or "")
    scope_owner = str(sc.get("owner_session") or "")
    if root_owner:
        labels[root_owner] = "primary"
    if scope_owner and scope_owner != root_owner:
        labels[scope_owner] = "coordinator"
    for r in _bus.roster_list(conn, scope_id):
        rn = str(r.get("role_name") or "").strip()
        if not rn:
            continue
        cs = str(r.get("child_session") or "")
        tip = str(r.get("tip_session_id") or "")
        if cs:
            labels[cs] = rn
        if tip:
            labels[tip] = rn
    return labels


def _resolve_wait_sender(sess: str, raw_name: str, labels: dict[str, str]) -> str:
    if sess and sess in labels:
        return labels[sess]
    rn = (raw_name or "").strip()
    if rn and (not sess or rn != sess[-8:]):
        return rn
    return sess[-8:] if sess else rn


def wake_member(
    ctx: Any,
    conn: Any,
    scope_id: str,
    target: str,
    action: str,
    message: str = "",
    *,
    timeout_s: int = 30,
    by_session: str = "",
    grant_paths: list[str] | None = None,
) -> dict:
    """Execute wait, wake/continue, steer, cancel, or retire without 2-step JSON copy-paste."""
    act = (action or "").strip().lower()
    if act not in ("steer", "wake", "continue", "cancel", "retire", "wait"):
        return {"ok": False, "error": "action must be one of: wait, wake, continue, steer, cancel, retire"}

    if act == "wait":
        timeout = max(1, min(int(timeout_s or 30), 60))
        ref = (target or "").strip() or "*"
        wild = ref in ("*", "all", "any")
        target_step_id = 0
        target_child = ""
        if not wild:
            try:
                t_info = _resolve_target(conn, scope_id, ref)
                target_step_id = int(t_info.get("step_id") or 0)
                target_child = str(t_info.get("child_session") or "")
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}

        deadline = time.monotonic() + timeout
        steps_init = _steps_in_scope(conn, scope_id)
        init_snap = tuple(
            (int(s["step_id"]), str(s.get("status") or ""), int(s.get("attempt") or 1))
            for s in steps_init
        )
        init_head = _bus.head_seq(conn, scope_id) if hasattr(_bus, "head_seq") else 0
        init_roster = tuple(
            (str(r.get("child_session") or ""), str(r.get("state") or ""), int(r.get("wake_count") or 0))
            for r in _bus.roster_list(conn, scope_id)
        )
        init_roster_states = {cs: st for cs, st, _ in init_roster}
        init_target_state: tuple[str, int] | None = None
        init_target_member_state = ""
        if not wild and target_step_id:
            st0 = _step_fetch(conn, scope_id, target_step_id)
            if st0 is not None:
                init_target_state = (str(st0.get("status") or ""), int(st0.get("attempt") or 1))
                if not target_child:
                    target_child = str(st0.get("child_session") or "")
        if not wild and target_child:
            r0 = _bus.roster_find_by_session(conn, scope_id, target_child)
            if r0 is not None:
                init_target_member_state = str(r0.get("state") or "")
        timed_out = False
        change_reason = "timeout"

        while True:
            scope_now = _bus.scope_get(conn, scope_id) or {}
            scope_state = str(scope_now.get("state") or "open")
            steps_now = _steps_in_scope(conn, scope_id)
            if scope_state in ("closed", "closing") or scope_now.get("closed_ts"):
                change_reason = "scope_closed"
                break
            cur_head = _bus.head_seq(conn, scope_id) if hasattr(_bus, "head_seq") else init_head
            roster_now = _bus.roster_list(conn, scope_id)
            cur_roster = tuple(
                (str(r.get("child_session") or ""), str(r.get("state") or ""), int(r.get("wake_count") or 0))
                for r in roster_now
            )
            if wild:
                non_terminal = any(
                    str(s.get("status") or "") in ("pending", "active", "waiting")
                    for s in steps_now
                )
                any_active_member = any(str(r.get("state") or "") in ("active", "spawning") for r in roster_now)
                if (not steps_now or not non_terminal) and not any_active_member:
                    change_reason = "all_settled"
                    break
                cur_snap = tuple(
                    (int(s["step_id"]), str(s.get("status") or ""), int(s.get("attempt") or 1))
                    for s in steps_now
                )
                if cur_snap != init_snap:
                    change_reason = "step_changed"
                    break
                if cur_head > init_head:
                    change_reason = "new_messages"
                    break
                if cur_roster != init_roster:
                    entered_error = any(
                        st == "error" and init_roster_states.get(cs) != "error"
                        for cs, st, _ in cur_roster
                    )
                    change_reason = "member_error" if entered_error else "member_state_changed"
                    break
            elif target_step_id:
                st = _step_fetch(conn, scope_id, target_step_id)
                if st is None:
                    change_reason = "step_changed"
                    break
                cur_state = (str(st.get("status") or ""), int(st.get("attempt") or 1))
                if cur_state[0] in ("done", "skipped", "failed") or (
                    init_target_state is not None and cur_state != init_target_state
                ):
                    change_reason = "step_changed"
                    break
                step_child = str(st.get("child_session") or target_child or "")
                if step_child:
                    rrow = _bus.roster_find_by_session(conn, scope_id, step_child)
                    if rrow is not None:
                        mst = str(rrow.get("state") or "")
                        if mst == "error":
                            change_reason = "member_error"
                            break
                        if mst == "retired" or (init_target_member_state and mst != init_target_member_state):
                            change_reason = "member_state_changed"
                            break
                    if cur_head > init_head:
                        rel_msg = conn.execute(
                            "SELECT 1 FROM messages WHERE scope_id = ? AND id > ? "
                            "AND (sender_session = ? OR to_session = ?) LIMIT 1",
                            (scope_id, init_head, step_child, step_child),
                        ).fetchone()
                        if rel_msg is not None:
                            change_reason = "new_messages"
                            break
            elif target_child:
                rrow = _bus.roster_find_by_session(conn, scope_id, target_child)
                if rrow is None:
                    change_reason = "member_state_changed"
                    break
                mst = str(rrow.get("state") or "")
                if mst != "active":
                    change_reason = "member_error" if mst == "error" else "member_state_changed"
                    break
                if cur_head > init_head:
                    rel_msg = conn.execute(
                        "SELECT 1 FROM messages WHERE scope_id = ? AND id > ? "
                        "AND (sender_session = ? OR to_session = ?) LIMIT 1",
                        (scope_id, init_head, target_child, target_child),
                    ).fetchone()
                    if rel_msg is not None:
                        change_reason = "new_messages"
                        break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                change_reason = "timeout"
                break
            with _BOARD_EVENT_COND:
                _BOARD_EVENT_COND.wait(timeout=min(0.35, remaining))

        scope_now = _bus.scope_get(conn, scope_id) or {}
        steps_now = _steps_in_scope(conn, scope_id)
        roster_now = _bus.roster_list(conn, scope_id)
        raw_final_head = _bus.head_seq(conn, scope_id) if hasattr(_bus, "head_seq") else init_head
        final_board_head = _root_board_head(
            conn, str(scope_now.get("root_swarm_id") or scope_id), scope_id, raw_final_head
        )
        labels = _scope_session_labels(conn, scope_id, scope_now)
        try:
            msg_rows = conn.execute(
                "SELECT id, COALESCE(NULLIF(board_seq, 0), id) AS bseq, "
                "sender_session, sender_name, to_session, kind, body FROM messages "
                "WHERE scope_id = ? AND id > ? ORDER BY id ASC LIMIT 8",
                (scope_id, init_head),
            ).fetchall()
        except Exception:
            msg_rows = conn.execute(
                "SELECT id, id AS bseq, sender_session, sender_name, to_session, kind, body FROM messages "
                "WHERE scope_id = ? AND id > ? ORDER BY id ASC LIMIT 8",
                (scope_id, init_head),
            ).fetchall()
        new_messages = [
            {
                "id": int(mr["bseq"]),
                "db_id": int(mr["id"]),
                "board_seq": int(mr["bseq"]),
                "from": _resolve_wait_sender(str(mr["sender_session"] or ""), str(mr["sender_name"] or ""), labels),
                **({"to": _resolve_wait_sender(str(mr["to_session"] or ""), "", labels)} if mr["to_session"] else {}),
                "kind": str(mr["kind"] or "info"),
                "preview": _clip(str(mr["body"] or ""), 160),
            }
            for mr in msg_rows
        ]
        members = [
            {
                "name": str(r.get("role_name") or ""),
                "role_profile": str(r.get("role_profile") or ""),
                "state": str(r.get("state") or ""),
                "wake_count": int(r.get("wake_count") or 0),
            }
            for r in roster_now[:25]
        ]
        wait_key = (scope_id, ref)
        with _WAIT_TIMEOUT_LOCK:
            if timed_out:
                consec_timeouts = _CONSECUTIVE_WAIT_TIMEOUTS.get(wait_key, 0) + 1
                _CONSECUTIVE_WAIT_TIMEOUTS[wait_key] = consec_timeouts
            else:
                _CONSECUTIVE_WAIT_TIMEOUTS.pop(wait_key, None)
                consec_timeouts = 0
        out: dict[str, Any] = {
            "ok": True,
            "action": "wait",
            "scope_id": scope_id,
            "target": ref,
            "timed_out": timed_out,
            "change_reason": change_reason,
            "head_seq": int(final_board_head),
            "raw_head_seq": int(raw_final_head),
            "scope_state": str(scope_now.get("state") or "open"),
            "members": members,
            "new_messages": new_messages,
            "steps": [
                {
                    "step_id": int(s["step_id"]),
                    "name": s.get("name") or "",
                    "role_profile": s.get("role_profile") or "",
                    "status": s.get("status") or "",
                    "attempt": int(s.get("attempt") or 1),
                }
                for s in steps_now[:25]
            ],
        }
        if timed_out and consec_timeouts >= 1:
            out["consecutive_timeouts"] = consec_timeouts
            out["hint"] = (
                "End your turn cleanly to wait for teammates; you will automatically wake when updates arrive."
            )
        return out

    try:
        info = _resolve_target(conn, scope_id, target)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    child_session = info["child_session"]
    subagent_id = info["subagent_id"]
    handle = info["handle"]
    lifecycle = getattr(ctx, "subagent_lifecycle", None) if ctx is not None else None
    scope_row = _bus.scope_get(conn, scope_id) or {}
    root_swarm_id = str(scope_row.get("root_swarm_id") or scope_id)

    def _run_bound(fn: Any) -> Any:
        cur_parent = _get_active_subagent_parent() if callable(_get_active_subagent_parent) else None
        cur_depth = int(getattr(cur_parent, "_delegate_depth", 0) or 0) if cur_parent is not None else 0
        if cur_parent is None or cur_depth > 0:
            with bind_scope_owner(root_swarm_id):
                return fn()
        return fn()

    actor_sid = str(by_session or scope_row.get("owner_session") or "coordinator")
    actor_row = _bus.member_row(conn, scope_id, actor_sid) if actor_sid else None
    actor_name = str(
        (actor_row or {}).get("role_name")
        or ("primary" if actor_sid == scope_row.get("owner_session") and not scope_row.get("parent_scope_id") else "coordinator")
    )

    clean_grant_paths = [str(p).strip() for p in (grant_paths or []) if str(p).strip()]
    if clean_grant_paths and act != "steer":
        return {"ok": False, "error": "grant_paths is only allowed with action='steer'"}
    if act == "steer":
        if not (message or "").strip():
            return {"ok": False, "error": "message is required for action='steer'"}
        if not child_session and not subagent_id:
            return {"ok": False, "error": f"target {target!r} has no active session or subagent_id to steer"}
        granted_paths: list[str] = []
        if clean_grant_paths:
            caller_raw = str(by_session or "").strip()
            if not caller_raw:
                return {"ok": False, "error": "authenticated by_session is required when passing grant_paths"}
            caller_row = _bus.member_row(conn, scope_id, caller_raw)
            caller_role = str((caller_row or {}).get("role_profile") or "").strip().lower()
            root_scope_row = _bus.scope_get(conn, root_swarm_id) if root_swarm_id != scope_id else scope_row
            is_authority_actor = bool(
                caller_raw in {
                    str(scope_row.get("owner_session") or ""),
                    str((root_scope_row or {}).get("owner_session") or ""),
                }
                or is_coordinator_role(caller_role)
            )
            if not is_authority_actor:
                return {"ok": False, "error": "only scope owner or coordinator may pass grant_paths"}
            if not child_session:
                return {"ok": False, "error": f"target {target!r} has no child_session to grant paths"}
            grant_fn = getattr(_bus, "grant_member_paths", None)
            if callable(grant_fn):
                gres = grant_fn(conn, scope_id, child_session, clean_grant_paths)
                if isinstance(gres, dict) and gres.get("ok") is False:
                    return {**gres, "ok": False}
                granted_paths = list(gres.get("allowed_paths") or clean_grant_paths) if isinstance(gres, dict) else list(clean_grant_paths)
            else:
                mrow = _bus.member_row(conn, scope_id, child_session) or {}
                prev_p = _json_loads(mrow.get("allowed_paths_json"), [])
                merged_p = list(dict.fromkeys([*(str(x) for x in prev_p if x), *clean_grant_paths]))
                _db_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE roster SET allowed_paths_json = ? WHERE scope_id = ? AND child_session = ?",
                        (json.dumps(merged_p), scope_id, child_session),
                    ),
                )
                granted_paths = merged_p
        steer_text = message.strip()
        if granted_paths and clean_grant_paths:
            steer_text = f"{steer_text}\n[GRANTED writable paths: {', '.join(clean_grant_paths)}]"
        if child_session and hasattr(_bus, "escalation_resolve_for_session"):
            with contextlib.suppress(Exception):
                _bus.escalation_resolve_for_session(conn, scope_id, child_session, actor_sid)
        msg_id = 0
        if child_session:
            msg_res = _bus.post_msg(
                conn,
                scope_id,
                sender_session=actor_sid,
                sender_name=actor_name,
                kind="steer",
                body=steer_text,
                to_session=child_session,
            )
            msg_id, _ = _unpack_msg_ref(msg_res)
        steered = False
        method = "bus_steer"
        if child_session:
            steered = steer_or_wake_active_runner(
                scope_id, child_session, steer_text, ticket=msg_id, subagent_id=subagent_id
            )
            if steered:
                method = "child.steer"
        if not steered and lifecycle is not None and handle:
            with contextlib.suppress(Exception):
                steered = bool(_run_bound(lambda: lifecycle.steer(handle, steer_text)))
                if steered:
                    method = "subagent_lifecycle.steer"
        if not steered and ctx is not None and hasattr(ctx, "dispatch_tool") and subagent_id:
            with contextlib.suppress(Exception):
                _run_bound(
                    lambda: ctx.dispatch_tool(
                        "delegate_task",
                        {"action": "steer", "subagent_id": subagent_id, "message": steer_text},
                    )
                )
                steered = True
                method = "delegate_task.steer"
        # If parked/waiting and not actively running, wake via PersistentRunner when live parent exists
        if not steered and child_session:
            m_row = _bus.member_row(conn, scope_id, child_session)
            if m_row and str(m_row.get("state") or "") in ("waiting", "idle", "sleeping", "dormant", "error"):
                p_ag = _resolve_live_parent_agent(ctx, root_swarm_id)
                if _can_persistent_resume(p_ag, m_row, allow_stand_in=True):
                    wres = wake_teammate(
                        root_swarm_id,
                        scope_id,
                        child_session,
                        steer_text,
                        ctx=ctx,
                        conn=conn,
                        by_session=actor_sid,
                        reason="steer_wake",
                        ticket=msg_id,
                        bypass_breaker=True,
                    )
                    steered = bool(wres.get("woke"))
                    method = wres.get("mode") or "wake_teammate"
        signal_board_event()
        out = {
            "ok": True,
            "action": "steer",
            "scope_id": scope_id,
            "target": info["role_name"] or child_session or target,
            "delivered": steered,
            "method": method,
            "message_id": msg_id,
        }
        if granted_paths:
            out["granted_paths"] = granted_paths
        return out

    if act in ("wake", "continue"):
        if child_session and hasattr(_bus, "escalation_resolve_for_session"):
            with contextlib.suppress(Exception):
                _bus.escalation_resolve_for_session(conn, scope_id, child_session, actor_sid)
        m_row = _bus.member_row(conn, scope_id, child_session) if child_session else None
        p_ag = _resolve_live_parent_agent(ctx, root_swarm_id)
        if m_row is not None and (_can_persistent_resume(p_ag, m_row, allow_stand_in=True) or not (ctx is not None and hasattr(ctx, "dispatch_tool"))):
            wres = wake_teammate(
                root_swarm_id,
                scope_id,
                child_session,
                message or "Continue your work.",
                ctx=ctx,
                conn=conn,
                by_session=actor_sid,
                reason=act,
                step_id=int(info.get("step_id") or 0),
                bypass_breaker=True,
            )
            wres["action"] = act
            return wres
        if not subagent_id:
            return {"ok": False, "error": f"target {target!r} has no recorded subagent_id to {act}"}
        if ctx is not None and hasattr(ctx, "dispatch_tool"):
            def _do_continue() -> Any:
                with _suppress_post_tool_call_hook(False):
                    return ctx.dispatch_tool(
                        "delegate_task",
                        {"action": "continue", "subagent_id": subagent_id, "message": message or "Continue your step."},
                    )

            try:
                raw = _run_bound(_do_continue)
            except Exception as exc:
                return {
                    "ok": False,
                    "action": act,
                    "scope_id": scope_id,
                    "subagent_id": subagent_id,
                    "error": f"delegate_task continue failed: {exc}",
                }

            parsed = _json_loads(raw, {})
            if isinstance(parsed, dict) and (parsed.get("ok") is False or parsed.get("error")):
                return {
                    "ok": False,
                    "action": act,
                    "scope_id": scope_id,
                    "subagent_id": subagent_id,
                    "error": str(parsed.get("error") or "delegate_task continue failed"),
                    "result": parsed,
                }
            if child_session:
                _db_write(
                    conn,
                    lambda: conn.execute(
                        "UPDATE roster SET state = 'active', last_seen_ts = ? WHERE scope_id = ? AND child_session = ?",
                        (time.time(), scope_id, child_session),
                    ),
                )
            signal_board_event()
            return {
                "ok": True,
                "action": act,
                "scope_id": scope_id,
                "subagent_id": subagent_id,
                "woke": True,
                "result": parsed or raw,
            }
        return {"ok": False, "error": f"ctx.dispatch_tool unavailable for {act}"}

    member_for_cancel = _bus.roster_find_by_session(conn, scope_id, child_session) if child_session else None
    canon_child = str((member_for_cancel or {}).get("child_session") or child_session or "")
    tip_sid = str((member_for_cancel or {}).get("tip_session_id") or "")

    if act == "cancel":
        if canon_child or tip_sid:
            mark_intentional_cancel(scope_id, canon_child, "cancel", tip_session_id=tip_sid)
        cancelled = False
        method = "none"
        if canon_child and cancel_active_runner(scope_id, canon_child, reason=message or "cancelled"):
            cancelled = True
            method = "persistent_runner.cancel"
        if not cancelled and lifecycle is not None and handle:
            with contextlib.suppress(Exception):
                res = _run_bound(lambda: lifecycle.cancel(handle, reason=message or "cancelled by scope lead"))
                cancelled = bool(getattr(res, "accepted", False))
                method = "subagent_lifecycle.cancel"
        if not cancelled and ctx is not None and hasattr(ctx, "dispatch_tool") and subagent_id:
            with contextlib.suppress(Exception):
                _run_bound(lambda: ctx.dispatch_tool("delegate_task", {"action": "stop", "subagent_id": subagent_id}))
                cancelled = True
                method = "delegate_task.stop"
        if canon_child:
            _cancel_cooldown_timer(scope_id, canon_child)
            _db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE roster SET state = 'waiting', pending_wake = 0, stopped_ts = ? "
                    "WHERE scope_id = ? AND child_session = ? AND state != 'retired'",
                    (time.time(), scope_id, canon_child),
                ),
            )
            _release_holder_claims(conn, scope_id, canon_child)
        target_step_id = int(info.get("step_id") or 0)
        if target_step_id:
            st_row = _step_fetch(conn, scope_id, target_step_id)
            if st_row and str(st_row.get("status") or "") in ("pending", "active", "waiting", "failed", "blocked"):
                _mark_step_terminal(conn, scope_id, target_step_id, "skipped")
                _release_holder_claims(conn, scope_id, f"step:{target_step_id}")
                if not cancelled:
                    cancelled = True
                    method = "step_skipped"
        clean_lbl = (target or "").lstrip("@").strip()
        if clean_lbl:
            stale_lane_rows = conn.execute(
                "SELECT step_id FROM steps WHERE scope_id = ? AND (LOWER(lane_key) = LOWER(?) OR LOWER(name) = LOWER(?)) "
                "AND status IN ('pending', 'active', 'waiting', 'failed', 'blocked')",
                (scope_id, clean_lbl, clean_lbl),
            ).fetchall()
            for slr in stale_lane_rows:
                sl_id = int(slr["step_id"])
                _mark_step_terminal(conn, scope_id, sl_id, "skipped")
                _release_holder_claims(conn, scope_id, f"step:{sl_id}")
                cancelled = True
                if method == "none":
                    method = "step_skipped"
        signal_board_event()
        return {
            "ok": True,
            "action": "cancel",
            "scope_id": scope_id,
            "subagent_id": subagent_id or None,
            "cancelled": cancelled,
            "method": method,
        }

    # retire (cooperative drain when post-submit closing turn is still finishing)
    post_submit_draining = False
    if canon_child:
        child_steps = conn.execute(
            "SELECT step_id, status FROM steps WHERE scope_id = ? AND child_session = ?",
            (scope_id, canon_child),
        ).fetchall()
        has_active_step = any(str(r["status"] or "").lower() in ("active", "pending") for r in child_steps)
        has_finished_step = any(str(r["status"] or "").lower() in ("done", "waiting") for r in child_steps)
        is_live_rt, _ = _is_live_in_runtime(scope_id, canon_child, subagent_id)
        post_submit_draining = bool(is_live_rt and has_finished_step and not has_active_step)

    if canon_child or tip_sid:
        mark_intentional_cancel(scope_id, canon_child, "retire", tip_session_id=tip_sid)
    if canon_child:
        _cancel_cooldown_timer(scope_id, canon_child)
        if post_submit_draining:
            with _RUNNERS_LOCK:
                _QUEUED_WAKES.pop((scope_id, canon_child), None)
                _QUEUED_WAKE_TEXTS.pop((scope_id, canon_child), None)
            _schedule_retire_grace_cancel(scope_id, canon_child, reason=message or "retired", delay_s=3.0)
        else:
            cancel_active_runner(scope_id, canon_child, reason=message or "retired")
    if not post_submit_draining:
        if lifecycle is not None and handle:
            with contextlib.suppress(Exception):
                _run_bound(lambda: lifecycle.cancel(handle, reason=message or "retired"))
        elif ctx is not None and hasattr(ctx, "dispatch_tool") and subagent_id:
            with contextlib.suppress(Exception):
                _run_bound(lambda: ctx.dispatch_tool("delegate_task", {"action": "stop", "subagent_id": subagent_id}))

    if canon_child:
        _release_holder_claims(conn, scope_id, canon_child)
        open_bound = conn.execute(
            "SELECT step_id FROM steps WHERE scope_id = ? AND child_session = ? AND status IN ('pending', 'active', 'waiting', 'failed', 'blocked')",
            (scope_id, canon_child),
        ).fetchall()
        for obr in open_bound:
            _mark_step_terminal(conn, scope_id, int(obr["step_id"]), "skipped")
            _release_holder_claims(conn, scope_id, f"step:{int(obr['step_id'])}")

    retire_fn = getattr(_bus, "roster_retire", None)
    if callable(retire_fn) and canon_child:
        try:
            sig = inspect.signature(retire_fn)
            kw: dict[str, Any] = {}
            if "fail_waiting" in sig.parameters:
                kw["fail_waiting"] = False
            if "reason" in sig.parameters:
                kw["reason"] = message or "retired"
            elif "summary" in sig.parameters:
                kw["summary"] = message or "retired"
            retire_fn(conn, scope_id, canon_child, **kw)
        except Exception:
            _retire_sql(conn, scope_id, canon_child)
    elif canon_child:
        _retire_sql(conn, scope_id, canon_child)
    if canon_child or subagent_id:
        _publish_lifecycle_event(
            "lifecycle.retire",
            root_swarm_id,
            scope_id,
            canon_child or subagent_id,
            {"role_name": info["role_name"] or target, "reason": message or "retired"},
        )
    signal_board_event()

    return {
        "ok": True,
        "action": "retire",
        "scope_id": scope_id,
        "target": info["role_name"] or child_session or target,
        "retired": True,
    }


def _retire_sql(conn: Any, scope_id: str, child_session: str) -> None:
    now = time.time()
    def _do() -> None:
        conn.execute(
            "UPDATE roster SET state = 'retired', stopped_ts = COALESCE(stopped_ts, ?) WHERE scope_id = ? AND child_session = ?",
            (now, scope_id, child_session),
        )
        conn.execute(
            "DELETE FROM claims WHERE scope_id = ? AND holder_session = ?",
            (scope_id, child_session),
        )
    _db_write(conn, _do)


def _has_verifier_for(conn: Any, scope_id: str, step_id: int, attempt: int) -> bool:
    rows = conn.execute(
        "SELECT step_id, work_packet_json FROM steps WHERE scope_id = ? AND role_profile = 'verifier'",
        (scope_id,),
    ).fetchall()
    for r in rows:
        pkt = _json_loads(r["work_packet_json"], {})
        if int(pkt.get("verify_of_step") or 0) == int(step_id) and int(pkt.get("verify_of_attempt") or 0) == int(attempt):
            return True
    return False


def _latest_verdict_for(conn: Any, scope_id: str, step_id: int, attempt: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM artifacts WHERE scope_id = ? AND step_id = ? AND attempt = ? AND type = 'verdict' ORDER BY id DESC LIMIT 1",
        (scope_id, int(step_id), int(attempt)),
    ).fetchone()
    return dict(row) if row is not None else None


def _compile_scope_digest(conn: Any, scope: dict, steps: list[dict]) -> str:
    deliverables = [s for s in steps if not is_coordinator_role(str(s.get("role_profile") or ""))]
    pool = deliverables if deliverables else steps
    done = sum(1 for s in pool if s.get("status") == "done")
    skipped = [s.get("name") or s.get("step_id") for s in pool if s.get("status") == "skipped"]
    total = len(pool)
    failed = [s.get("name") or s.get("step_id") for s in pool if s.get("status") in ("failed", "blocked", "waiting")]
    goal = _clip(str(_json_loads(scope.get("vision_anchor_json"), {}).get("goal") or ""), 600)
    parts = [f"Completed {done}/{total} tasks" + (f" ({len(skipped)} skipped)." if skipped else ".")]
    if goal:
        parts.append(f"Goal: {goal}")
    if failed:
        parts.append(f"Needs attention: {', '.join(str(x) for x in failed[:12])}")
    scope_id = str(scope.get("scope_id") or "")
    if scope_id:
        try:
            verdict_rows = conn.execute(
                "SELECT name, meta_json, body FROM artifacts WHERE scope_id = ? AND type = 'verdict' ORDER BY id DESC LIMIT 12",
                (scope_id,),
            ).fetchall()
            if verdict_rows:
                pass_n = sum(1 for r in verdict_rows if "PASS" in str(_json_loads(r["meta_json"], {}).get("verdict") or "").upper())
                parts.append(f"Verifications recorded: {pass_n}/{len(verdict_rows)} passed.")
            att_rows = conn.execute(
                "SELECT name, type, uri, sha256 FROM artifacts WHERE scope_id = ? "
                "AND type IN ('image', 'screenshot', 'visual_diff', 'file', 'diff', 'report', 'log') "
                "ORDER BY id DESC LIMIT 24",
                (scope_id,),
            ).fetchall()
            if att_rows:
                seen_keys: set[str] = set()
                labels: list[str] = []
                for r in att_rows:
                    raw_n = str(r["name"] or r["uri"] or r["type"] or "")
                    clean_n = raw_n.split("#", 1)[0].strip() if "#" in raw_n else raw_n.strip()
                    sha = str(r["sha256"] or "").strip().lower()
                    stem = os.path.splitext(os.path.basename(clean_n))[0].lower()
                    dedup_key = f"sha:{sha}:{stem}" if (sha and stem) else (f"name:{clean_n.lower()}" if clean_n else "")
                    if dedup_key and dedup_key in seen_keys:
                        continue
                    if dedup_key:
                        seen_keys.add(dedup_key)
                    if clean_n:
                        labels.append(clean_n)
                    if len(labels) >= 12:
                        break
                if labels:
                    parts.append("Shared deliverables: " + ", ".join(labels))
        except Exception:
            pass
    return _clip(" ".join(parts), SCOPE_DIGEST_MAX_CHARS)


def _notify_parent(ctx: Any, scope: dict, text: str) -> None:
    route_key = str(_json_loads(scope.get("loop_spec_json"), {}).get("owner_route_key") or "").strip()
    target_key = route_key or str(scope.get("owner_session") or "")
    if not text.startswith(("[System note:", "[swarm-notice ", "<!-- swarm ")):
        scope_id = str(scope.get("scope_id") or "")
        text = f"[System note: swarm scope={scope_id}]\n{text}".strip()
    if ctx is not None and hasattr(ctx, "inject_message") and target_key:
        with contextlib.suppress(Exception):
            ctx.inject_message(text, session_key=target_key)


def _has_delta_for(conn: Any, scope_id: str, step_id: int, attempt: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM artifacts WHERE scope_id = ? AND step_id = ? AND attempt = ? AND type = 'delta' LIMIT 1",
        (scope_id, int(step_id), int(attempt)),
    ).fetchone()
    return row is not None


def _has_open_escalation(step: dict) -> bool:
    esc = _json_loads(step.get("escalation_json"), {})
    return isinstance(esc, dict) and esc.get("state") == "open"


def _mark_step_terminal(conn: Any, scope_id: str, step_id: int, status: str) -> None:
    fn = getattr(_bus, "step_mark_done", None)
    if callable(fn):
        try:
            fn(conn, scope_id, step_id, status=status)
            return
        except TypeError:
            fn(conn, scope_id, step_id)
            return
        except Exception as exc:
            logger.debug("bus.step_mark_done fallback: %s", exc)
    _db_write(
        conn,
        lambda: conn.execute(
            "UPDATE steps SET status = ?, ended_ts = COALESCE(ended_ts, ?) WHERE scope_id = ? AND step_id = ?",
            (status, time.time(), scope_id, int(step_id)),
        ),
    )


def _crashed_verifier_count(conn: Any, scope_id: str, target_step_id: int, target_attempt: int) -> int:
    rows = conn.execute(
        "SELECT work_packet_json FROM steps WHERE scope_id = ? AND role_profile = 'verifier' AND status = 'skipped'",
        (scope_id,),
    ).fetchall()
    count = 0
    for r in rows:
        pkt = _json_loads(r["work_packet_json"], {})
        tid = int(pkt.get("verify_of_step") or pkt.get("target_step_id") or 0)
        tatt = int(pkt.get("verify_of_attempt") or 1)
        if tid == int(target_step_id) and tatt == int(target_attempt):
            count += 1
    return count


def _escalate_freeze(
    ctx: Any,
    conn: Any,
    scope: dict,
    step_id: int,
    attempt: int,
    max_attempts: int,
    reason: str,
    retry_res: dict,
) -> dict:
    scope_id = str(scope["scope_id"])
    root_swarm_id = str(scope.get("root_swarm_id") or scope_id)
    parent_scope_id = scope.get("parent_scope_id")
    st_row = _step_fetch(conn, scope_id, step_id) or {}
    step_label = str(st_row.get("lane_key") or st_row.get("name") or f"task-{step_id}")
    freeze_msg = (
        f"@{step_label} froze after {attempt}/{max_attempts} attempts: {_clip(reason, 1000)}"
    )
    if parent_scope_id:
        p_sid = str(parent_scope_id)
        parent_scope = _bus.scope_get(conn, p_sid)
        coord_parent = conn.execute(
            "SELECT child_session FROM roster WHERE scope_id = ? "
            "AND LOWER(role_profile) IN ('coordinator', 'lead') AND state != 'retired' "
            "ORDER BY started_ts ASC LIMIT 1",
            (p_sid,),
        ).fetchone()
        parent_target = str(coord_parent["child_session"]) if coord_parent is not None else str((parent_scope or {}).get("owner_session") or "")
        _bus.post_msg(
            conn,
            p_sid,
            sender_session=scope.get("owner_session") or scope_id,
            sender_name=scope_id,
            kind="need_decision",
            body=freeze_msg,
            to_session=parent_target or None,
            audience="coordinator",
        )
        if parent_target:
            notify_owner_or_wake(
                conn,
                root_swarm_id,
                p_sid,
                parent_target,
                freeze_msg,
                ctx=ctx,
                audience="coordinator",
                by_session=str(scope.get("owner_session") or scope_id),
            )
    owner_sid = str(scope.get("owner_session") or "")
    aud = "primary" if not parent_scope_id else "coordinator"
    notify_owner_or_wake(
        conn,
        root_swarm_id,
        scope_id,
        owner_sid,
        freeze_msg,
        ctx=ctx,
        audience=aud,
        by_session=f"step:{step_id}",
    )
    return {
        "ok": True,
        "action": "frozen_escalated",
        "scope_id": scope_id,
        "step_id": int(step_id),
        "retry": retry_res,
    }


def _retire_member_preserving_waiting(conn: Any, scope_id: str, child_session: str, summary: str = "") -> None:
    """Retire a prior attempt's member without marking waiting steps as failed."""
    if not child_session:
        return
    retire_fn = getattr(_bus, "roster_retire", None)
    if callable(retire_fn):
        try:
            sig = inspect.signature(retire_fn)
            kw: dict[str, Any] = {}
            if "fail_waiting" in sig.parameters:
                kw["fail_waiting"] = False
            if "summary" in sig.parameters:
                kw["summary"] = summary
            elif "reason" in sig.parameters:
                kw["reason"] = summary
            retire_fn(conn, scope_id, child_session, **kw)
            return
        except Exception as exc:
            logger.debug("bus.roster_retire fallback: %s", exc)
    now = time.time()
    def _do_retire_fb() -> None:
        conn.execute(
            "UPDATE roster SET state = 'retired', stopped_ts = COALESCE(stopped_ts, ?), last_seen_ts = ? "
            "WHERE scope_id = ? AND child_session = ? AND state != 'retired'",
            (now, now, scope_id, child_session),
        )
        conn.execute(
            "DELETE FROM claims WHERE scope_id = ? AND holder_session = ?",
            (scope_id, child_session),
        )
    _db_write(conn, _do_retire_fb)


def _scope_needs_refinery(conn: Any, scope_id: str) -> bool:
    """Only run refinery if >=2 mutators used worktrees or edited overlapping files."""
    if (
        conn.execute(
            "SELECT 1 FROM roster WHERE scope_id = ? AND trim(worktree_path) != '' LIMIT 1",
            (scope_id,),
        ).fetchone()
        is not None
    ):
        return True
    rows = conn.execute(
        "SELECT a.step_id, a.meta_json, s.role_profile FROM artifacts a JOIN steps s "
        "ON a.scope_id = s.scope_id AND a.step_id = s.step_id "
        "WHERE a.scope_id = ? AND a.type = 'delta'",
        (scope_id,),
    ).fetchall()
    seen_files: dict[str, int] = {}
    for r in rows:
        prof = resolve_role_profile(str(r["role_profile"] or ""))
        if not prof.needs_refinery:
            continue
        sid = int(r["step_id"] or 0)
        meta = _json_loads(r["meta_json"], {})
        for fp in meta.get("files_changed") or []:
            norm = _norm_path(str(fp))
            if not norm:
                continue
            prev = seen_files.get(norm)
            if prev is not None and prev != sid:
                return True
            seen_files[norm] = sid
    return False


def _retry_or_freeze_coder(
    ctx: Any,
    conn: Any,
    scope: dict,
    target_step_id: int,
    reason: str,
    *,
    failure_delta: str,
    attempt_hint: int = 1,
) -> dict:
    scope_id = str(scope["scope_id"])
    root_swarm_id = str(scope.get("root_swarm_id") or scope_id)
    cur_step = _step_fetch(conn, scope_id, target_step_id)
    prev_holder = str((cur_step or {}).get("child_session") or "").strip()
    prev_member = _bus.member_row(conn, scope_id, prev_holder) if prev_holder else None
    retry_res = _bus.step_retry_or_freeze(conn, scope_id, target_step_id, reason)
    frozen = bool(
        retry_res.get("action") == "freeze"
        or retry_res.get("frozen")
        or retry_res.get("escalated")
        or retry_res.get("status") == "waiting"
    )
    if not frozen:
        _release_holder_claims(conn, scope_id, f"step:{int(target_step_id)}")
        _update_step_packet(conn, scope_id, int(target_step_id), {"failure_delta": failure_delta})
        # Prefer waking the SAME persistent teammate in-place with failure_delta when resumable
        is_resumable = bool(
            prev_member is not None
            and str(prev_member.get("state") or "") != "retired"
            and int(prev_member.get("ephemeral") or 0) == 0
            and (prev_member.get("subagent_id") or prev_member.get("goal") or prev_member.get("endpoint"))
        )
        if is_resumable:
            wres = wake_teammate(
                root_swarm_id,
                scope_id,
                prev_holder,
                f"[Retry Attempt {int(retry_res.get('attempt') or 2)}] {failure_delta}",
                ctx=ctx,
                conn=conn,
                by_session=str(scope.get("owner_session") or ""),
                reason="retry",
                step_id=int(target_step_id),
                bypass_breaker=True,
            )
            if wres.get("ok"):
                return {
                    "ok": True,
                    "action": "retried_coder",
                    "scope_id": scope_id,
                    "step_id": int(target_step_id),
                    "retry": retry_res,
                    "wake": wres,
                }
        if prev_holder:
            _release_holder_claims(conn, scope_id, prev_holder)
            if prev_member and str(prev_member.get("state") or "") != "retired":
                _retire_member_preserving_waiting(conn, scope_id, prev_holder, summary="retired before retry")
        clear_fn = getattr(_bus, "step_clear_assignee", None)
        if callable(clear_fn):
            clear_fn(conn, scope_id, int(target_step_id))
        else:
            _db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE steps SET child_session = NULL, subagent_id = NULL WHERE scope_id = ? AND step_id = ?",
                    (scope_id, int(target_step_id)),
                ),
            )
        spawn_res = spawn_step(ctx, conn, scope_id, int(target_step_id))
        return {
            "ok": True,
            "action": "retried_coder",
            "scope_id": scope_id,
            "step_id": int(target_step_id),
            "retry": retry_res,
            "spawn": spawn_res,
        }
    max_attempts = int(retry_res.get("max_attempts") or 2)
    att = int(retry_res.get("attempt") or attempt_hint)
    return _escalate_freeze(ctx, conn, scope, target_step_id, att, max_attempts, reason, retry_res)


def wake_fact_subscribers(
    ctx: Any,
    conn: Any,
    scope_id: str,
    fact_key: str,
    fact_value: Any = None,
) -> list[int]:
    """Auto-wake dormant/waiting steps subscribed to `fact_key` via bus.matching_fact_subscribers."""
    sub_fn = getattr(_bus, "matching_fact_subscribers", None)
    if not callable(sub_fn) or conn is None or not scope_id or not fact_key:
        return []
    try:
        matches = sub_fn(conn, scope_id, fact_key) or []
    except Exception as exc:
        logger.debug("matching_fact_subscribers failed (%s / %s): %s", scope_id, fact_key, exc)
        return []
    if not matches:
        return []
    sc = _bus.scope_get(conn, scope_id) or {}
    root_id = str(sc.get("root_swarm_id") or scope_id)
    woken_ids: list[int] = []
    val_preview = _clip(
        fact_value if isinstance(fact_value, str) else json.dumps(fact_value, ensure_ascii=False),
        240,
    )
    for st in matches:
        st_id = int(st.get("step_id") or 0)
        if st_id <= 0:
            continue
        cs = str(st.get("child_session") or "").strip()
        if cs:
            wres = wake_teammate(
                root_id,
                scope_id,
                cs,
                f"Subscribed fact updated: {fact_key} = {val_preview}",
                ctx=ctx,
                conn=conn,
                by_session="fact_trigger",
                reason="fact_triggered",
                step_id=st_id,
                bypass_breaker=True,
            )
            if isinstance(wres, dict) and wres.get("ok"):
                woken_ids.append(st_id)
        else:
            sp_res = spawn_step(ctx, conn, scope_id, st_id)
            if isinstance(sp_res, dict) and sp_res.get("ok"):
                woken_ids.append(st_id)
    return woken_ids


def on_step_completed(ctx: Any, conn: Any, scope_id: str, step_id: int) -> dict:
    """Deterministic Python outer loop driven by subagent_stop / hive_submit."""
    scope = _bus.scope_get(conn, scope_id)
    if not scope:
        return {"ok": False, "error": f"scope {scope_id!r} not found"}
    if scope.get("state") in ("closed", "closing") or scope.get("closed_ts"):
        return {"ok": True, "action": "noop", "reason": "scope_closed"}

    step = _step_fetch(conn, scope_id, step_id)
    if not step:
        return {"ok": False, "error": f"step {step_id} not found"}

    tier = str(scope.get("tier") or "B").upper()
    role = str(step.get("role_profile") or "coder")
    status = str(step.get("status") or "")
    attempt = max(1, int(step.get("attempt") or 1))
    packet = _json_loads(step.get("work_packet_json"), {})
    step_prof = resolve_role_profile(role)
    eff_step = resolve_effective_write_policy(
        step_prof,
        allowed_paths=packet.get("allowed_paths"),
        read_only=packet.get("read_only"),
    )

    # Harvest worktree deliverables across ALL outcomes (done, failed, blocked, waiting, skipped, cancelled)
    if status in ("done", "failed", "blocked", "waiting", "skipped", "cancelled"):
        wt_p = str(packet.get("worktree_path") or "").strip()
        if not wt_p and step.get("child_session"):
            m_wt = _bus.member_row(conn, scope_id, str(step["child_session"]))
            wt_p = str((m_wt or {}).get("worktree_path") or "").strip()
        if wt_p and os.path.isdir(wt_p):
            lp_sc = _json_loads(scope.get("loop_spec_json"), {})
            proj_hb = str(
                packet.get("project_root")
                or (lp_sc.get("project_root") or lp_sc.get("cwd") or "" if isinstance(lp_sc, dict) else "")
                or ""
            ).strip()
            lane_hb = str(step.get("lane_key") or step.get("name") or f"step-{step_id}")
            with contextlib.suppress(Exception):
                collect_worktree_handback_files(
                    conn,
                    scope_id,
                    int(step_id),
                    lane_hb,
                    wt_p,
                    float(step.get("started_ts") or 0.0),
                    project_root=proj_hb,
                    base_sha=str(packet.get("base_sha") or ""),
                )

    # 0. Zero-token declarative cyclic edge router
    edge_fn = getattr(_bus, "evaluate_step_edges", None)
    if callable(edge_fn) and status in ("done", "failed", "blocked", "waiting"):
        tr: dict[str, Any] | None = None
        with contextlib.suppress(Exception):
            tr = edge_fn(conn, scope_id, int(step_id), status, metric_value=packet.get("metric_value"))
        if isinstance(tr, dict):
            tr_act = str(tr.get("action") or "").strip().lower()
            if tr_act == "warm_reassign":
                tgt_member = str(tr.get("target_member") or step.get("lane_key") or step.get("name") or "").strip()
                brief_txt = str(tr.get("brief") or packet.get("objective") or f"Cyclic edge transition from step #{step_id}").strip()
                reassign_fn = getattr(_bus, "step_reassign_warm", None)
                if tgt_member and callable(reassign_fn):
                    r_res = reassign_fn(conn, scope_id, tgt_member, brief_txt, role_profile=str(tr.get("role_profile") or ""))
                    if isinstance(r_res, dict) and r_res.get("ok"):
                        new_sid = int(r_res["step_id"])
                        cs = str(r_res["child_session"])
                        _db_write(
                            conn,
                            lambda: conn.execute(
                                "UPDATE roster SET state = 'waiting' WHERE scope_id = ? AND child_session = ? AND state = 'active'",
                                (scope_id, cs),
                            ),
                        )
                        wake_teammate(
                            str(scope.get("root_swarm_id") or scope_id),
                            scope_id,
                            cs,
                            f"Cyclic edge #{step_id} -> #{new_sid}: {brief_txt}",
                            ctx=ctx,
                            conn=conn,
                            by_session="cyclic_edge",
                            reason="reassigned",
                            step_id=new_sid,
                            bypass_breaker=True,
                        )
                        return {
                            "ok": True,
                            "action": "cyclic_edge_reassigned",
                            "scope_id": scope_id,
                            "from_step_id": int(step_id),
                            "step_id": new_sid,
                            "target_member": tgt_member,
                        }
            elif tr_act == "trigger_step":
                tgt_sid = int(tr.get("target_step_id") or 0)
                if tgt_sid > 0:
                    sp_res = spawn_step(ctx, conn, scope_id, tgt_sid)
                    return {
                        "ok": True,
                        "action": "cyclic_edge_triggered",
                        "scope_id": scope_id,
                        "from_step_id": int(step_id),
                        "target_step_id": tgt_sid,
                        "spawn": sp_res,
                    }
            elif tr_act == "escalate_coordinator":
                coord_r = conn.execute(
                    "SELECT child_session FROM roster WHERE scope_id = ? AND LOWER(role_profile) IN ('coordinator', 'lead') AND state != 'retired' ORDER BY started_ts ASC LIMIT 1",
                    (scope_id,),
                ).fetchone()
                esc_tgt = str(coord_r["child_session"]) if coord_r is not None else str(scope.get("owner_session") or "")
                if esc_tgt:
                    notify_owner_or_wake(
                        conn,
                        str(scope.get("root_swarm_id") or scope_id),
                        scope_id,
                        esc_tgt,
                        str(tr.get("reason") or f"Cyclic edge loop limit reached on step #{step_id}"),
                        ctx=ctx,
                        audience="coordinator" if coord_r is not None else "primary",
                        step_id=int(step_id),
                    )
                    return {"ok": True, "action": "cyclic_edge_escalated", "scope_id": scope_id, "step_id": int(step_id)}

    # 1a. Crashed non-coordinator worker (writer or non-writer) -> retry in-place or 2-Fail Freeze
    if not is_coordinator_role(role) and not step_prof.can_judge and status == "failed":
        crash_reason = "refinery_crashed" if step_prof.name == "refinery" else "worker_crashed"
        return _retry_or_freeze_coder(
            ctx,
            conn,
            scope,
            int(step_id),
            crash_reason,
            failure_delta=f"Previous {role} crashed or exited with failure without submitting ({crash_reason}).",
            attempt_hint=attempt,
        )

    # 1b. Opt-in requires_verdict=1 writer -> reuse persistent @verifier or spawn once
    if (
        eff_step.can_write
        and not is_coordinator_role(role)
        and not step_prof.can_judge
        and step_prof.name != "refinery"
        and int(step.get("requires_verdict") or 0) == 1
        and status in ("done", "waiting")
        and tier in ("B", "C")
        and _has_delta_for(conn, scope_id, step_id, attempt)
        and not _has_open_escalation(step)
    ):
        if not _has_verifier_for(conn, scope_id, step_id, attempt):
            coder_sid = str(step.get("child_session") or "")
            existing_v = conn.execute(
                "SELECT child_session, role_name FROM roster WHERE scope_id = ? AND role_profile = 'verifier' "
                "AND state != 'retired' AND child_session != ? AND child_session != ? "
                "ORDER BY started_ts ASC LIMIT 1",
                (scope_id, coder_sid, str(scope.get("owner_session") or "")),
            ).fetchone()
            v_step_id = _create_step(
                conn,
                scope_id,
                name=str(existing_v["role_name"]) if existing_v and existing_v["role_name"] else f"verify-{step.get('lane_key') or step_id}",
                role_profile="verifier",
                objective=(
                    f"Independently verify step {step_id} ({step.get('lane_key') or step.get('name')}) "
                    f"attempt {attempt}. Run acceptance checks and submit PASS or FAIL verdict."
                ),
                acceptance_cmd=str(step.get("evidence_cmd") or packet.get("acceptance_cmd") or ""),
                lane_key=str(existing_v["role_name"]) if existing_v and existing_v["role_name"] else f"verify-{step_id}-a{attempt}",
                extra_packet={
                    "verify_of_step": int(step_id),
                    "target_step_id": int(step_id),
                    "verify_of_attempt": int(attempt),
                    "coder_session": coder_sid,
                },
            )
            spawn_res = spawn_step(ctx, conn, scope_id, v_step_id)
            return {
                "ok": True,
                "action": "spawned_verifier",
                "scope_id": scope_id,
                "verified_step_id": int(step_id),
                "verifier_step_id": v_step_id,
                "spawn": spawn_res,
            }

    # 2. Verifier/auditor completed or crashed -> handle crash replacement, PASS, or FAIL (retry / 2-Fail Freeze)
    if step_prof.can_judge:
        target_step_id = int(packet.get("verify_of_step") or packet.get("target_step_id") or 0)
        target_attempt = int(packet.get("verify_of_attempt") or 1)
        if not target_step_id and status != "failed":
            cs_judge = str(step.get("child_session") or "").strip()
            if cs_judge:
                v_row = conn.execute(
                    "SELECT step_id, attempt FROM artifacts WHERE scope_id = ? AND type = 'verdict' "
                    "AND producer_session = ? AND step_id > 0 AND step_id != ? ORDER BY id DESC LIMIT 1",
                    (scope_id, cs_judge, int(step_id)),
                ).fetchone()
                if v_row is not None:
                    target_step_id = int(v_row["step_id"] or 0)
                    target_attempt = max(1, int(v_row["attempt"] or 1))
        if status == "failed":
            if target_step_id:
                _mark_step_terminal(conn, scope_id, int(step_id), "skipped")
                target_step = _step_fetch(conn, scope_id, target_step_id)
                max_v_attempts = max(1, int((target_step or {}).get("max_attempts") or 2))
                crashed_count = _crashed_verifier_count(conn, scope_id, target_step_id, target_attempt)
                if crashed_count < max_v_attempts:
                    t_pkt = _json_loads((target_step or {}).get("work_packet_json"), {})
                    v_step_id = _create_step(
                        conn,
                        scope_id,
                        name=f"verify-{(target_step or {}).get('lane_key') or target_step_id}",
                        role_profile="verifier",
                        objective=(
                            f"Independently verify step {target_step_id} ({(target_step or {}).get('lane_key') or target_step_id}) "
                            f"attempt {target_attempt} (replacement after verifier crash). Run acceptance checks and submit PASS or FAIL."
                        ),
                        acceptance_cmd=str((target_step or {}).get("evidence_cmd") or t_pkt.get("acceptance_cmd") or ""),
                        lane_key=f"verify-{target_step_id}-a{target_attempt}-r{crashed_count + 1}",
                        extra_packet={
                            "verify_of_step": target_step_id,
                            "target_step_id": target_step_id,
                            "verify_of_attempt": target_attempt,
                            "coder_session": (target_step or {}).get("child_session") or "",
                        },
                    )
                    spawn_res = spawn_step(ctx, conn, scope_id, v_step_id)
                    return {
                        "ok": True,
                        "action": "replaced_crashed_verifier",
                        "scope_id": scope_id,
                        "verified_step_id": target_step_id,
                        "verifier_step_id": v_step_id,
                        "spawn": spawn_res,
                    }
                return _retry_or_freeze_coder(
                    ctx,
                    conn,
                    scope,
                    target_step_id,
                    "verifier_crashed",
                    failure_delta="Verification crashed repeatedly (verifier_crashed); re-verify/re-submit.",
                    attempt_hint=target_attempt,
                )
            return _retry_or_freeze_coder(
                ctx,
                conn,
                scope,
                int(step_id),
                f"{role}_crashed",
                failure_delta=f"Previous {role} crashed or exited with failure without submitting ({role}_crashed).",
                attempt_hint=attempt,
            )
        elif target_step_id:
            verdict_art = _latest_verdict_for(conn, scope_id, target_step_id, target_attempt)
            verdict_val = ""
            reason = ""
            if verdict_art:
                meta = _json_loads(verdict_art.get("meta_json"), {})
                verdict_val = str(meta.get("verdict") or verdict_art.get("name") or "").upper()
                reason = str(verdict_art.get("body") or "")
            if "FAIL" in verdict_val:
                return _retry_or_freeze_coder(
                    ctx,
                    conn,
                    scope,
                    target_step_id,
                    reason or "verifier failed",
                    failure_delta=reason or "Previous verifier attempt failed.",
                    attempt_hint=target_attempt,
                )

    # 2a-race. Read-only race_group winner cancels sibling racers cleanly
    rg_name = str(step.get("race_group") or packet.get("race_group") or "").strip()
    if rg_name and not eff_step.can_write and status in ("done", "skipped"):
        sib_fn = getattr(_bus, "step_siblings_in_race_group", None)
        if callable(sib_fn):
            try:
                siblings = sib_fn(conn, scope_id, rg_name, exclude_step_id=int(step_id))
            except Exception:
                siblings = []
            winner_name = str(step.get("lane_key") or step.get("name") or f"step-{step_id}")
            for sib in siblings:
                st_s = str(sib.get("status") or "").lower()
                if st_s in ("done", "skipped", "failed", "blocked"):
                    continue
                sib_cs = str(sib.get("child_session") or "").strip()
                sib_id = int(sib.get("step_id") or 0)
                if sib_cs:
                    with contextlib.suppress(Exception):
                        wake_member(
                            ctx,
                            conn,
                            scope_id,
                            sib_cs,
                            "cancel",
                            message=f"@{winner_name} finished first for race group '{rg_name}'.",
                            by_session=str(step.get("child_session") or ""),
                        )
                if sib_id:
                    _mark_step_terminal(conn, scope_id, sib_id, "skipped")

    # 2b. Unblock any pending queued steps whose dependencies are now satisfied (including on_fail),
    # and cascade terminal failed/cancelled upstream dependencies so impossible pending steps never strand.
    if status in ("done", "skipped", "failed", "blocked", "cancelled") and scope.get("state") == "open" and not scope.get("closed_ts"):
        pending_steps = conn.execute(
            "SELECT * FROM steps WHERE scope_id = ? AND status = 'pending' "
            "AND (child_session IS NULL OR child_session = '') ORDER BY step_id ASC",
            (scope_id,),
        ).fetchall()
        if pending_steps:
            all_st_rows = conn.execute(
                "SELECT step_id, status FROM steps WHERE scope_id = ?",
                (scope_id,),
            ).fetchall()
            st_by_id = {int(r["step_id"]): str(r["status"] or "").lower() for r in all_st_rows}
            optimistic_nonfailed = {
                k: (v if v in ("failed", "cancelled") else "done")
                for k, v in st_by_id.items()
            }
            failed_ids = {k for k, v in st_by_id.items() if v in ("failed", "cancelled")}
            ready_names: list[str] = []
            for ps_row in pending_steps:
                ps = dict(ps_row)
                ps_deps = _load_depends_on_expr(ps.get("depends_on_json"))
                dep_ids = _dep_step_ids(ps_deps)
                ps_pkt = _json_loads(ps.get("work_packet_json"), {})
                if not dep_ids:
                    if ps_pkt.get("auto_spawn_on_ready") and ctx is not None:
                        sp_res = spawn_step(ctx, conn, scope_id, int(ps["step_id"]))
                        if isinstance(sp_res, dict) and sp_res.get("launched"):
                            continue
                        ps_name = str(ps.get("lane_key") or ps.get("name") or ps["step_id"])
                        ready_names.append(f"@{ps_name}")
                    continue
                if failed_ids and (set(dep_ids) & failed_ids) and not _deps_satisfied_compat(ps, optimistic_nonfailed):
                    _update_step_packet(conn, scope_id, int(ps["step_id"]), {"upstream_failed": int(step_id)})
                    _mark_step_terminal(conn, scope_id, int(ps["step_id"]), "skipped")
                    continue
                if _deps_satisfied_compat(ps, st_by_id):
                    if ps_pkt.get("auto_spawn_on_ready"):
                        if ctx is not None:
                            sp_res = spawn_step(ctx, conn, scope_id, int(ps["step_id"]))
                            if isinstance(sp_res, dict) and sp_res.get("launched"):
                                continue
                        ps_name = str(ps.get("lane_key") or ps.get("name") or ps["step_id"])
                        ready_names.append(f"@{ps_name}")
            if ready_names:
                coord_r = conn.execute(
                    "SELECT role_name, child_session FROM roster "
                    "WHERE scope_id = ? AND LOWER(role_profile) IN ('coordinator', 'lead') AND state != 'retired' "
                    "ORDER BY started_ts ASC LIMIT 1",
                    (scope_id,),
                ).fetchone()
                wake_target = str(coord_r["child_session"]) if coord_r is not None else str(scope.get("owner_session") or "")
                wake_label = str(coord_r["role_name"] or "coordinator") if coord_r is not None else ("coordinator" if scope.get("parent_scope_id") else "primary")
                if wake_target and wake_target != str(step.get("child_session") or ""):
                    notify_owner_or_wake(
                        conn,
                        str(scope.get("root_swarm_id") or scope_id),
                        scope_id,
                        wake_target,
                        f"@{wake_label} Prerequisites completed; {', '.join(ready_names)} is now ready to start.",
                        ctx=ctx,
                        audience="coordinator" if (coord_r is not None or scope.get("parent_scope_id")) else "primary",
                        by_session=str(step.get("child_session") or ""),
                    )

    # 3. Check if all steps in scope are terminal (done/skipped) using atomic CAS helpers
    steps = _steps_in_scope(conn, scope_id)
    open_steps = [s for s in steps if s.get("status") not in ("done", "skipped")]
    if open_steps and steps and scope.get("state") == "open" and not scope.get("closed_ts"):
        worker_steps = [
            s for s in steps if not is_coordinator_role(s.get("role_profile"))
        ]
        st_lookup = {int(s["step_id"]): str(s.get("status") or "").lower() for s in steps}
        optimistic_lookup = {
            k: ("done" if v in ("pending", "active", "waiting") else v)
            for k, v in st_lookup.items()
        }
        no_live_workers = not any(
            str(s.get("status") or "").lower() in ("active", "waiting")
            for s in worker_steps
        )
        all_pending_blocked = all(
            not _deps_satisfied_compat(s, st_lookup)
            and not _deps_satisfied_compat(s, optimistic_lookup)
            for s in worker_steps
            if str(s.get("status") or "").lower() == "pending" and not s.get("child_session")
        )
        if worker_steps and no_live_workers and (
            all(str(s.get("status") or "").lower() in ("done", "skipped", "failed", "blocked") for s in worker_steps)
            or (all_pending_blocked and any(str(s.get("status") or "").lower() in ("failed", "blocked") for s in worker_steps))
        ):
            blockers: list[str] = []
            gate_fn = getattr(_bus, "gate_eval", None)
            for ws_item in worker_steps:
                ws_pkt = _json_loads(ws_item.get("work_packet_json"), {})
                if ws_pkt.get("superseded_by"):
                    continue
                ws_st = str(ws_item.get("status") or "").lower()
                ws_lbl = str(ws_item.get("lane_key") or ws_item.get("name") or ws_item.get("step_id"))
                if ws_st in ("failed", "blocked"):
                    blockers.append(f"{ws_lbl} ({ws_st})")
                elif ws_st == "done" and callable(gate_fn):
                    with contextlib.suppress(Exception):
                        gev = gate_fn(conn, scope_id, int(ws_item["step_id"])) or {}
                        if not gev.get("ok"):
                            blockers.append(f"{ws_lbl} (unverified)")
            coord_row = conn.execute(
                "SELECT role_name, child_session, state FROM roster "
                "WHERE scope_id = ? AND LOWER(role_profile) IN ('coordinator', 'lead') AND state != 'retired' "
                "ORDER BY started_ts ASC LIMIT 1",
                (scope_id,),
            ).fetchone()
            if coord_row is not None and str(coord_row["state"] or "").lower() in ("waiting", "idle", "sleeping"):
                coord_cs = str(coord_row["child_session"] or "")
                if coord_cs and coord_cs != str(step.get("child_session") or ""):
                    cname = str(coord_row["role_name"] or "coordinator")
                    msg_c = (
                        f"@{cname} Teammates paused cleanly, but these tasks block closing: {', '.join(blockers[:8])}. "
                        "Retry/verify them, supersede them, or force shutdown via hive_scope(action='close', force=True) / hive_scope(action='cancel')."
                        if blockers
                        else f"@{cname} All teammate tasks have finished. Review or verify the results, retire finished teammates, and submit your final summary to @primary."
                    )
                    notify_owner_or_wake(
                        conn,
                        str(scope.get("root_swarm_id") or scope_id),
                        scope_id,
                        coord_cs,
                        msg_c,
                        ctx=ctx,
                        audience="coordinator",
                        by_session=str(step.get("child_session") or ""),
                    )
            elif coord_row is None:
                owner_cs = str(scope.get("owner_session") or "")
                if owner_cs and owner_cs != str(step.get("child_session") or ""):
                    is_root = not scope.get("parent_scope_id")
                    olabel = "primary" if is_root else "coordinator"
                    msg_o = (
                        f"@{olabel} Teammates are idle, but these tasks still block clean close: {', '.join(blockers[:8])}. "
                        "Retry them with hive_spawn, close anyway with hive_scope(action='close', force=True, summary=...), or stop via hive_scope(action='cancel')."
                        if blockers
                        else f"@{olabel} All teammate tasks have finished. Review the deliverables and close the swarm when ready."
                    )
                    notify_owner_or_wake(
                        conn,
                        str(scope.get("root_swarm_id") or scope_id),
                        scope_id,
                        owner_cs,
                        msg_o,
                        ctx=ctx,
                        audience=olabel,
                        by_session=str(step.get("child_session") or ""),
                    )
    if not open_steps and steps:
        if tier in ("B", "C") and _scope_needs_refinery(conn, scope_id):
            claim_ref_fn = getattr(_bus, "scope_claim_refinery", None)
            if callable(claim_ref_fn):
                coder_cmds = [
                    str(s.get("evidence_cmd") or "").strip()
                    for s in steps
                    if resolve_role_profile(str(s.get("role_profile") or "")).needs_refinery
                    and str(s.get("evidence_cmd") or "").strip()
                ]
                ref_cmd = " && ".join(dict.fromkeys(coder_cmds)) if coder_cmds else ""
                ref_kwargs: dict[str, Any] = {
                    "work_packet": {
                        "objective": f"Integrate verified changes for scope {scope_id} and run final suite.",
                        "acceptance_cmd": ref_cmd,
                        "lane_key": "refinery",
                    },
                }
                sig = inspect.signature(claim_ref_fn)
                if "require_multi_mutator" in sig.parameters:
                    ref_kwargs["require_multi_mutator"] = True
                ref_id = claim_ref_fn(conn, scope_id, **ref_kwargs)
                if ref_id and ref_cmd:
                    _db_write(
                        conn,
                        lambda: conn.execute(
                            "UPDATE steps SET evidence_cmd = ? WHERE scope_id = ? AND step_id = ?",
                            (ref_cmd, scope_id, int(ref_id)),
                        ),
                    )
            else:
                ref_id = None
            if ref_id:
                spawn_res = spawn_step(ctx, conn, scope_id, int(ref_id))
                return {
                    "ok": True,
                    "action": "spawned_refinery",
                    "scope_id": scope_id,
                    "refinery_step_id": int(ref_id),
                    "spawn": spawn_res,
                }

        claim_dig_fn = getattr(_bus, "scope_claim_digest", None)
        claimed_digest = bool(claim_dig_fn(conn, scope_id)) if callable(claim_dig_fn) else True
        if not claimed_digest:
            return {
                "ok": True,
                "action": "noop",
                "reason": "digest_or_refinery_already_claimed",
                "scope_id": scope_id,
            }

        digest = _compile_scope_digest(conn, scope, steps)
        target_scope = scope.get("parent_scope_id") or scope_id
        now_dig = time.time()
        dig_producer = scope.get("owner_session") or scope_id
        dig_name = f"scope_digest:{scope_id}"

        def _upsert_digest_artifact() -> None:
            # Preserve any wave fingerprint stored in artifacts.meta_json by bus.scope_claim_digest.
            cur = conn.execute(
                """
                UPDATE artifacts
                   SET body = ?, producer_session = ?, created_ts = ?
                 WHERE scope_id = ? AND step_id = 0 AND attempt = 1 AND name = ? AND type = 'scope_digest'
                """,
                (digest, dig_producer, now_dig, target_scope, dig_name),
            )
            if not cur.rowcount:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO artifacts
                        (scope_id, step_id, attempt, name, type, body, meta_json, git_tree_sha, producer_session, created_ts)
                    VALUES (?, 0, 1, ?, 'scope_digest', ?, '{}', '', ?, ?)
                    """,
                    (target_scope, dig_name, digest, dig_producer, now_dig),
                )

        with contextlib.suppress(Exception):
            _db_write(conn, _upsert_digest_artifact)
        notify_owner_or_wake(
            conn,
            str(scope.get("root_swarm_id") or scope_id),
            str(target_scope),
            str(scope.get("owner_session") or ""),
            f"[System note: swarm scope={scope_id} kind=scope_ready]\nTeam update: {digest}",
            ctx=ctx,
            audience="primary" if not scope.get("parent_scope_id") else "coordinator",
        )
        return {
            "ok": True,
            "action": "scope_digest_ready",
            "scope_id": scope_id,
            "digest": digest,
        }

    ready = _bus.step_ready(conn, scope_id) if hasattr(_bus, "step_ready") else []
    signal_board_event()
    return {
        "ok": True,
        "action": "step_completed",
        "scope_id": scope_id,
        "step_id": int(step_id),
        "ready_step_ids": [int(s["step_id"]) for s in ready if isinstance(s, dict) and "step_id" in s],
    }
