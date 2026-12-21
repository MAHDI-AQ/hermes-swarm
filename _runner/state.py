"""Shared RunnerState singleton, constants, locks, DB routing & timer/cancel helpers."""

from __future__ import annotations

import contextlib
import contextvars
import importlib
import importlib.util
import inspect
import itertools
import logging
import os
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any

_PLUGIN_DIR = Path(__file__).resolve().parent.parent
_PLUGIN_PKG = __package__.rsplit(".", 1)[0] if (__package__ and "." in __package__) else ""


def _find_loaded_by_path(target: Path) -> Any:
    target_name = target.name
    for mod in list(sys.modules.values()):
        if mod is None:
            continue
        mfile = getattr(mod, "__file__", None)
        if not mfile or os.path.basename(str(mfile)) != target_name:
            continue
        try:
            if Path(mfile).resolve() == target:
                return mod
        except Exception:
            continue
    return None


def _bootstrap_path_utils() -> Any:
    if _PLUGIN_PKG:
        try:
            return importlib.import_module(".path_utils", package=_PLUGIN_PKG)
        except ImportError:
            pass
    target = (_PLUGIN_DIR / "path_utils.py").resolve()
    cached = _find_loaded_by_path(target)
    if cached is not None:
        return cached
    plugin_dir_s = str(_PLUGIN_DIR)
    if plugin_dir_s not in sys.path:
        sys.path.insert(0, plugin_dir_s)
    return importlib.import_module("path_utils")


_path_utils = _bootstrap_path_utils()


def _load_plugin_sibling(mod_name: str, *, required: bool = True) -> Any:
    """Load a sibling module in packages/plugin/ safely in both package and bare modes."""
    if _PLUGIN_PKG:
        try:
            return importlib.import_module(f".{mod_name}", package=_PLUGIN_PKG)
        except ImportError:
            if not required and not (_PLUGIN_DIR / f"{mod_name}.py").is_file():
                return None
    target = (_PLUGIN_DIR / f"{mod_name}.py").resolve()
    if not target.is_file():
        if required:
            raise ImportError(f"missing plugin sibling {target}")
        return None
    try:
        return _path_utils.load_sibling_module(_PLUGIN_PKG, mod_name, target)
    except Exception:
        if required:
            raise
        return None


_bus = _load_plugin_sibling("bus", required=True)
_event_hub = _load_plugin_sibling("event_hub", required=True)
_policies = _load_plugin_sibling("policies", required=True)
_schemas = _load_plugin_sibling("schemas", required=False)
_playbooks = _load_plugin_sibling("playbooks", required=False)

CANONICAL_ROLES = _policies.CANONICAL_ROLES
ROLE_ALIASES = _policies.ROLE_ALIASES
ROLE_PROFILES = _policies.ROLE_PROFILES
EffectiveWritePolicy = _policies.EffectiveWritePolicy
RoleProfile = _policies.RoleProfile
disallowed_parent_mcp_toolsets = _policies.disallowed_parent_mcp_toolsets
get_role_profile = _policies.get_role_profile
intersect_toolsets = _policies.intersect_toolsets
is_coordinator_role = _policies.is_coordinator_role
is_leaf_role = _policies.is_leaf_role
normalize_avatar_role = _policies.normalize_avatar_role
resolve_child_toolsets = _policies.resolve_child_toolsets
resolve_effective_write_policy = _policies.resolve_effective_write_policy
resolve_role_profile = _policies.resolve_role_profile

logger = logging.getLogger("hermes_swarm.loop_driver")

WORK_PACKET_MAX_CHARS = 48000  # bounded packet ceiling with explicit truncation notice
SCOPE_DIGEST_MAX_CHARS = 8000
MIN_WAKE_COOLDOWN_S = 1.0
MAX_PAIR_BOUNCES = 6
MAX_WAKES_PER_MEMBER = 80
MAX_ACTIVE_WORKERS = 0  # 0 = unlimited (aligned with _max_scope_active_workers_cap)
MAX_TREE_ACTIVE_WORKERS = 0  # 0 = unlimited (aligned with _max_tree_active_workers_cap)

SubagentLaunchRequest: Any = None
SubagentLifecycleError: Any = RuntimeError

MISSED_STEER_REDELIVERY_DELAY_S = 1.2
EXIT_RACE_RETRY_DELAY_S = 1.5
WAKE_COALESCE_WINDOW_S = 3.0
COORD_WAKE_COALESCE_WINDOW_S = 30.0
_WAIT_CROSS_PROC_POLL_S = 2.0
_PLUGIN_EXECUTOR_CAP = 32
_GENERIC_RESUME_TEXTS = {
    "",
    "continue",
    "continue your work.",
    "continue your step.",
    "resume",
    "resuming pending tasks",
    "resuming after restart.",
}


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


class RunnerState:
    """Consolidated mutable runtime state for the swarm loop driver."""

    def __init__(self) -> None:
        self.pool_cls: Any = None
        self.max_wakes_per_member: int = MAX_WAKES_PER_MEMBER
        self.max_pair_bounces: int = MAX_PAIR_BOUNCES
        self.min_wake_cooldown_s: float = MIN_WAKE_COOLDOWN_S

        self.owner_notice_lock = threading.Lock()
        self.recent_owner_notices: dict[tuple[str, int], float] = {}
        self.wait_timeout_lock = threading.Lock()
        self.consecutive_wait_timeouts: dict[tuple[str, str], int] = {}
        self.child_build_lock = threading.Lock()

        self.retire_timers_lock = threading.Lock()
        self.retire_timers: dict[tuple[str, str], tuple[int, threading.Timer]] = {}
        self.scope_db_paths_lock = threading.Lock()
        self.scope_db_paths: dict[str, str] = {}
        self.root_owners_lock = threading.Lock()
        self.root_owners: dict[str, Any] = {}

        self.executor_lock = threading.Lock()
        self.plugin_executor: Any = None
        self.plugin_executor_cap: int = _PLUGIN_EXECUTOR_CAP
        self.shutting_down: bool = False

        self.runners_lock = threading.Lock()
        self.active_runners: dict[tuple[str, str], dict[str, Any]] = {}
        self.in_flight_steers: dict[tuple[str, str], set[int]] = {}
        self.in_flight_steer_texts: dict[tuple[str, str], dict[int, str]] = {}
        self.steer_redelivery_ctx: dict[tuple[str, str], tuple[str, Any]] = {}
        self.redelivery_timers: dict[tuple[str, str], threading.Timer] = {}
        self.syn_ticket_seq = itertools.count(1)
        self.queued_wakes: dict[tuple[str, str], int] = {}
        self.queued_wake_texts: dict[tuple[str, str], list[str]] = {}
        self.intentional_cancels: dict[tuple[str, str], str] = {}
        self.wake_token_seq = itertools.count(1)
        self.recent_wake_dispatch: dict[tuple[str, str], dict[str, Any]] = {}

        self.aimd_lock = threading.Lock()
        self.aimd_state: dict[str, Any] = {
            "limit": 0,
            "cooldown_until": 0.0,
            "consecutive_429": 0,
            "consecutive_ok": 0,
        }
        self.aimd_hydrated_dbs: set[str] = set()
        self.kv_ddl_lock = threading.Lock()
        self.kv_ddl_done_dbs: set[str] = set()

        self.leaf_concurrency_sem = _DynamicSemaphore(8)
        self.global_concurrency_sem = _DynamicSemaphore(0)
        self.scope_semaphores_lock = threading.Lock()
        self.scope_semaphores: dict[str, _DynamicSemaphore] = {}

        self.pair_bounce_lock = threading.Lock()
        self.pair_bounces: dict[tuple[str, frozenset[str]], dict[str, Any]] = {}
        self.pair_bounce_hydrated_scopes: set[tuple[str, str]] = set()
        self.coord_wake_lock = threading.Lock()
        self.recent_coord_wakes: dict[tuple[str, str, str], dict[str, Any]] = {}

        self.board_event_cond = threading.Condition()
        self.board_event_gen: int = 0
        self.cooldown_lock = threading.Lock()
        self.cooldown_timers: dict[tuple[str, str], threading.Timer] = {}

        # R-04 launch window + R-08 run-generation fence bookkeeping.
        self.launching: dict[tuple[str, str], float] = {}
        self.cancel_reports: dict[str, dict[str, Any]] = {}

        # Wave 30.1A / Phase B: sync_baton process-local state unified on RunnerState.
        self.sync_reg_lock = threading.RLock()
        self.sync_signals: dict[str, Any] = {}
        self.sync_park_requests: dict[str, str] = {}
        self.sync_active_waits: dict[str, int] = {}
        self.sync_outer_active: dict[str, int] = {}
        self.sync_pv_state: dict[str, dict[str, Any]] = {}

    def reset_sync_state(self) -> None:
        """Clear all sync_baton registries in place (preserving dict identity across aliases)."""
        with self.sync_reg_lock:
            self.sync_signals.clear()
            self.sync_park_requests.clear()
            self.sync_active_waits.clear()
            self.sync_outer_active.clear()
            self.sync_pv_state.clear()


def _existing_canonical_state() -> RunnerState | None:
    """Reuse an already-loaded ``RunnerState`` for this exact ``state.py`` file (no split-brain)."""
    target = Path(__file__).resolve()
    cur_mod = sys.modules.get(__name__)
    for mod in list(sys.modules.values()):
        if mod is None or mod is cur_mod:
            continue
        mfile = getattr(mod, "__file__", None)
        if not mfile or os.path.basename(str(mfile)) != target.name:
            continue
        try:
            if Path(mfile).resolve() == target:
                existing = getattr(mod, "STATE", None)
                if existing is not None:
                    return existing
        except Exception:
            continue
    return None


STATE = _existing_canonical_state() or RunnerState()

# Backward-compatible module-level aliases sharing exact object identity with STATE.
_PoolCls: Any = STATE.pool_cls
_OWNER_NOTICE_LOCK = STATE.owner_notice_lock
_RECENT_OWNER_NOTICES = STATE.recent_owner_notices
_WAIT_TIMEOUT_LOCK = STATE.wait_timeout_lock
_CONSECUTIVE_WAIT_TIMEOUTS = STATE.consecutive_wait_timeouts
_CHILD_BUILD_LOCK = STATE.child_build_lock
_RETIRE_TIMERS_LOCK = STATE.retire_timers_lock
_RETIRE_TIMERS = STATE.retire_timers
_SCOPE_DB_PATHS_LOCK = STATE.scope_db_paths_lock
_SCOPE_DB_PATHS = STATE.scope_db_paths
_ROOT_OWNERS_LOCK = STATE.root_owners_lock
_ROOT_OWNERS = STATE.root_owners
_EXECUTOR_LOCK = STATE.executor_lock
_PLUGIN_EXECUTOR: Any = STATE.plugin_executor
_SHUTTING_DOWN: bool = STATE.shutting_down
_RUNNERS_LOCK = STATE.runners_lock
_ACTIVE_RUNNERS = STATE.active_runners
_IN_FLIGHT_STEERS = STATE.in_flight_steers
_IN_FLIGHT_STEER_TEXTS = STATE.in_flight_steer_texts
_STEER_REDELIVERY_CTX = STATE.steer_redelivery_ctx
_REDELIVERY_TIMERS = STATE.redelivery_timers
_SYN_TICKET_SEQ = STATE.syn_ticket_seq
_QUEUED_WAKES = STATE.queued_wakes
_QUEUED_WAKE_TEXTS = STATE.queued_wake_texts
_INTENTIONAL_CANCELS = STATE.intentional_cancels
_WAKE_TOKEN_SEQ = STATE.wake_token_seq
_RECENT_WAKE_DISPATCH = STATE.recent_wake_dispatch
_AIMD_LOCK = STATE.aimd_lock
_AIMD_STATE = STATE.aimd_state
_AIMD_HYDRATED_DBS = STATE.aimd_hydrated_dbs
_KV_DDL_LOCK = STATE.kv_ddl_lock
_KV_DDL_DONE_DBS = STATE.kv_ddl_done_dbs
_LEAF_CONCURRENCY_SEM = STATE.leaf_concurrency_sem
_GLOBAL_CONCURRENCY_SEM = STATE.global_concurrency_sem
_SCOPE_SEMAPHORES_LOCK = STATE.scope_semaphores_lock
_SCOPE_SEMAPHORES = STATE.scope_semaphores
_PAIR_BOUNCE_LOCK = STATE.pair_bounce_lock
_PAIR_BOUNCES = STATE.pair_bounces
_PAIR_BOUNCE_HYDRATED_SCOPES = STATE.pair_bounce_hydrated_scopes
_COORD_WAKE_LOCK = STATE.coord_wake_lock
_RECENT_COORD_WAKES = STATE.recent_coord_wakes
_BOARD_EVENT_COND = STATE.board_event_cond
_BOARD_EVENT_GEN: int = STATE.board_event_gen
_COOLDOWN_LOCK = STATE.cooldown_lock
_COOLDOWN_TIMERS = STATE.cooldown_timers
_LAUNCHING = STATE.launching
_CANCEL_REPORTS = STATE.cancel_reports
_SYNC_REG_LOCK = STATE.sync_reg_lock
_SYNC_SIGNALS = STATE.sync_signals
_SYNC_PARK_REQUESTS = STATE.sync_park_requests
_SYNC_ACTIVE_WAITS = STATE.sync_active_waits
_SYNC_OUTER_ACTIVE = STATE.sync_outer_active
_SYNC_PV_STATE = STATE.sync_pv_state

#: Run generation of the child turn executing in this thread (R-08). A submit can only
#: transition a step it still owns; a late runner carries its own (older) token here.
RUN_TOKEN_CTX: contextvars.ContextVar[int] = contextvars.ContextVar("hermes_swarm_run_token", default=0)
#: Per-step generation stamp column inside ``steps.work_packet_json``.
RUN_TOKEN_KEY = "owner_run_token"


_STATE_ATTR_MAP: dict[str, str] = {
    "_PoolCls": "pool_cls",
    "MAX_WAKES_PER_MEMBER": "max_wakes_per_member",
    "MAX_PAIR_BOUNCES": "max_pair_bounces",
    "MIN_WAKE_COOLDOWN_S": "min_wake_cooldown_s",
    "_OWNER_NOTICE_LOCK": "owner_notice_lock",
    "_RECENT_OWNER_NOTICES": "recent_owner_notices",
    "_WAIT_TIMEOUT_LOCK": "wait_timeout_lock",
    "_CONSECUTIVE_WAIT_TIMEOUTS": "consecutive_wait_timeouts",
    "_CHILD_BUILD_LOCK": "child_build_lock",
    "_RETIRE_TIMERS_LOCK": "retire_timers_lock",
    "_RETIRE_TIMERS": "retire_timers",
    "_SCOPE_DB_PATHS_LOCK": "scope_db_paths_lock",
    "_SCOPE_DB_PATHS": "scope_db_paths",
    "_ROOT_OWNERS_LOCK": "root_owners_lock",
    "_ROOT_OWNERS": "root_owners",
    "_EXECUTOR_LOCK": "executor_lock",
    "_PLUGIN_EXECUTOR": "plugin_executor",
    "_PLUGIN_EXECUTOR_CAP": "plugin_executor_cap",
    "_SHUTTING_DOWN": "shutting_down",
    "_RUNNERS_LOCK": "runners_lock",
    "_ACTIVE_RUNNERS": "active_runners",
    "_IN_FLIGHT_STEERS": "in_flight_steers",
    "_IN_FLIGHT_STEER_TEXTS": "in_flight_steer_texts",
    "_STEER_REDELIVERY_CTX": "steer_redelivery_ctx",
    "_REDELIVERY_TIMERS": "redelivery_timers",
    "_SYN_TICKET_SEQ": "syn_ticket_seq",
    "_QUEUED_WAKES": "queued_wakes",
    "_QUEUED_WAKE_TEXTS": "queued_wake_texts",
    "_INTENTIONAL_CANCELS": "intentional_cancels",
    "_WAKE_TOKEN_SEQ": "wake_token_seq",
    "_RECENT_WAKE_DISPATCH": "recent_wake_dispatch",
    "_AIMD_LOCK": "aimd_lock",
    "_AIMD_STATE": "aimd_state",
    "_AIMD_HYDRATED_DBS": "aimd_hydrated_dbs",
    "_KV_DDL_LOCK": "kv_ddl_lock",
    "_KV_DDL_DONE_DBS": "kv_ddl_done_dbs",
    "_LEAF_CONCURRENCY_SEM": "leaf_concurrency_sem",
    "_GLOBAL_CONCURRENCY_SEM": "global_concurrency_sem",
    "_SCOPE_SEMAPHORES_LOCK": "scope_semaphores_lock",
    "_SCOPE_SEMAPHORES": "scope_semaphores",
    "_PAIR_BOUNCE_LOCK": "pair_bounce_lock",
    "_PAIR_BOUNCES": "pair_bounces",
    "_PAIR_BOUNCE_HYDRATED_SCOPES": "pair_bounce_hydrated_scopes",
    "_COORD_WAKE_LOCK": "coord_wake_lock",
    "_RECENT_COORD_WAKES": "recent_coord_wakes",
    "_BOARD_EVENT_COND": "board_event_cond",
    "_BOARD_EVENT_GEN": "board_event_gen",
    "_COOLDOWN_LOCK": "cooldown_lock",
    "_COOLDOWN_TIMERS": "cooldown_timers",
    "_SYNC_REG_LOCK": "sync_reg_lock",
    "_SYNC_SIGNALS": "sync_signals",
    "_SYNC_PARK_REQUESTS": "sync_park_requests",
    "_SYNC_ACTIVE_WAITS": "sync_active_waits",
    "_SYNC_OUTER_ACTIVE": "sync_outer_active",
    "_SYNC_PV_STATE": "sync_pv_state",
}

_FACADE_MODS: list[types.ModuleType] = []
_REGISTERED_SUBMODULES: tuple[types.ModuleType, ...] = ()


def register_submodules(submodules: tuple[types.ModuleType, ...]) -> None:
    """Register all ``_runner`` submodules so ``set_scalar`` keeps every binding live."""
    global _REGISTERED_SUBMODULES
    _REGISTERED_SUBMODULES = tuple(submodules)


def register_facade(facade_mod: types.ModuleType) -> None:
    """Register a ``loop_driver`` facade module for bidirectional scalar synchronization."""
    if facade_mod not in _FACADE_MODS:
        _FACADE_MODS.append(facade_mod)


def sync_facade_setattr(name: str, value: Any) -> None:
    """Mirror facade ``setattr`` updates onto ``STATE``."""
    field = _STATE_ATTR_MAP.get(name)
    if field is not None:
        setattr(STATE, field, value)


def set_scalar(name: str, value: Any) -> None:
    """Mutate a runtime scalar across ``STATE``, ``state.__dict__``, submodules, and facades."""
    field = _STATE_ATTR_MAP.get(name)
    if field is not None:
        setattr(STATE, field, value)
    globals()[name] = value
    for mod in _REGISTERED_SUBMODULES:
        if name in mod.__dict__:
            types.ModuleType.__setattr__(mod, name, value)
    for facade in _FACADE_MODS:
        types.ModuleType.__setattr__(facade, name, value)


def _json_loads(raw: Any, default: Any) -> Any:
    return _path_utils.json_loads_safe(raw, default)


def _norm_path(path: str) -> str:
    return os.path.normcase(os.path.normpath(path.strip()))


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


def _read_config_value(ctx: Any, *keys: str, default: Any = None) -> Any:
    for key in keys:
        if ctx is not None and hasattr(ctx, "get_config"):
            with contextlib.suppress(Exception):
                val = ctx.get_config(key, None)
                if val is not None:
                    return val
    with contextlib.suppress(Exception):
        pkg = sys.modules.get(_PLUGIN_PKG) if _PLUGIN_PKG else None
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


def _runtime_cfg_flag(ctx: Any, key: str, default: bool = False) -> bool:
    """Read a boolean plugin setting from ctx or package get_runtime_config()."""
    if ctx is not None and hasattr(ctx, "get_config"):
        for k in (key, f"swarm_{key}"):
            with contextlib.suppress(Exception):
                val = ctx.get_config(k)
                if val is not None:
                    return bool(val)
    pkg = sys.modules.get(_PLUGIN_PKG or "")
    fn = getattr(pkg, "get_runtime_config", None) if pkg is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            cfg = fn() or {}
            if key in cfg and cfg[key] is not None:
                return bool(cfg[key])
    return bool(default)


def _max_concurrent_children_cap(ctx: Any = None) -> int:
    raw = _read_config_value(ctx, "max_concurrent_children", default=None)
    return _path_utils.clamp_nonneg_int(raw, 16, allow_zero_unlimited=True)


def _max_step_attempts_cap(ctx: Any = None) -> int:
    raw = _read_config_value(ctx, "max_attempts", "max_step_attempts", default=None)
    return _path_utils.clamp_nonneg_int(raw, 0, allow_zero_unlimited=True)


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
    if max_wakes_per_member is not None:
        set_scalar(
            "MAX_WAKES_PER_MEMBER",
            _path_utils.clamp_nonneg_int(
                max_wakes_per_member, MAX_WAKES_PER_MEMBER, allow_zero_unlimited=True
            ),
        )
    if max_pair_bounces is not None:
        set_scalar(
            "MAX_PAIR_BOUNCES",
            _path_utils.clamp_nonneg_int(
                max_pair_bounces, MAX_PAIR_BOUNCES, allow_zero_unlimited=True
            ),
        )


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


_BOARD_EVENT_PUB_LOCK = threading.Lock()
_BOARD_EVENT_PUB_LAST_MONO = 0.0
_BOARD_EVENT_PUB_MIN_INTERVAL_S = 0.1


def signal_board_event() -> None:
    """Wake any hive_wake(action='wait') callers and publish a coalesced ``board.mutated`` event."""
    global _BOARD_EVENT_PUB_LAST_MONO
    with _BOARD_EVENT_COND:
        set_scalar("_BOARD_EVENT_GEN", _BOARD_EVENT_GEN + 1)
        _BOARD_EVENT_COND.notify_all()
    now_mono = time.monotonic()
    should_pub = False
    with _BOARD_EVENT_PUB_LOCK:
        if (now_mono - _BOARD_EVENT_PUB_LAST_MONO) >= _BOARD_EVENT_PUB_MIN_INTERVAL_S:
            _BOARD_EVENT_PUB_LAST_MONO = now_mono
            should_pub = True
    if should_pub and _event_hub is not None:
        with contextlib.suppress(Exception):
            pub = getattr(getattr(_event_hub, "EVENT_HUB", None), "publish", None)
            if callable(pub):
                pub("board.mutated", payload={"gen": int(_BOARD_EVENT_GEN)})


_SCOPE_SEMAPHORES_MAX = 256


def evict_scope_semaphore(scope_id: str) -> None:
    """Release a closed/cancelled scope's semaphore entry if idle."""
    sid = str(scope_id or "").strip()
    if not sid:
        return
    with _SCOPE_SEMAPHORES_LOCK:
        sem = _SCOPE_SEMAPHORES.get(sid)
        if sem is not None and sem.active_count() == 0:
            _SCOPE_SEMAPHORES.pop(sid, None)


def _scope_semaphore(scope_id: str) -> _DynamicSemaphore:
    with _SCOPE_SEMAPHORES_LOCK:
        sem = _SCOPE_SEMAPHORES.get(scope_id)
        if sem is None:
            if len(_SCOPE_SEMAPHORES) >= _SCOPE_SEMAPHORES_MAX:
                for old_k, old_sem in list(_SCOPE_SEMAPHORES.items()):
                    if old_sem.active_count() == 0:
                        _SCOPE_SEMAPHORES.pop(old_k, None)
                        if len(_SCOPE_SEMAPHORES) < _SCOPE_SEMAPHORES_MAX:
                            break
            sem = _DynamicSemaphore(0)
            _SCOPE_SEMAPHORES[scope_id] = sem
        return sem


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


def _normalize_intentional_action(action: Any) -> str:
    low = str(action or "").strip().lower()
    if low == "retire":
        return "retire"
    if low == "park_close":
        return "park_close"
    return "cancel"


def mark_intentional_cancel(
    scope_id: str,
    child_session: str,
    action: str = "cancel",
    *,
    tip_session_id: str = "",
) -> None:
    """Record an explicit cancel/retire/park_close so subagent_stop preserves intended member state."""
    act = _normalize_intentional_action(action)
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
    """Pop and return intentional cancel/retire/park_close reason ('cancel' | 'retire' | 'park_close' | None)."""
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
