"""Execution engine, PersistentRunner & outer loop driver for hermes-swarm v7.1."""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import inspect
import itertools
import json
import logging
import os
import sys
import threading
import time
import traceback
import uuid
import weakref
from typing import Any

from . import bus as _bus

logger = logging.getLogger(__name__)

WORK_PACKET_MAX_CHARS = 4400  # <= 1,100 tokens (under 1,200-token hard cap)
SCOPE_DIGEST_MAX_CHARS = 600
MIN_WAKE_COOLDOWN_S = 1.0
MAX_PAIR_BOUNCES = 4
MAX_WAKES_PER_MEMBER = 20
MAX_ACTIVE_WORKERS = min(int(getattr(_bus, "CHILDREN_MAX", 6) or 6), 5)
MAX_TREE_ACTIVE_WORKERS = 6

try:
    from agent.subagent_lifecycle import (
        SubagentLaunchRequest,
        SubagentLifecycleError,
        bind_subagent_parent as _bind_subagent_parent,
        get_active_subagent_parent as _get_active_subagent_parent,
    )
except ImportError:  # pragma: no cover - standalone test environments
    SubagentLaunchRequest = None  # type: ignore[assignment]
    SubagentLifecycleError = RuntimeError  # type: ignore[assignment,misc]
    _get_active_subagent_parent = None  # type: ignore[assignment]

    @contextlib.contextmanager
    def _bind_subagent_parent(_parent: Any):
        yield

try:
    from tools.calls import suppress_post_tool_call_hook as _suppress_post_tool_call_hook
except ImportError:  # pragma: no cover - standalone test environments
    @contextlib.contextmanager
    def _suppress_post_tool_call_hook(_suppress: bool = True):
        yield

# Heavy Hermes runtime imports (run_agent, persistence_assembly, agent.subagents.*)
# MUST stay lazy inside helpers so importing loop_driver.py never triggers circular
# plugin loading or >10s startup timeouts.
_PoolCls: Any = None
_OWNER_NOTICE_LOCK = threading.Lock()
_RECENT_OWNER_NOTICES: dict[tuple[str, int], float] = {}
_WAIT_TIMEOUT_LOCK = threading.Lock()
_CONSECUTIVE_WAIT_TIMEOUTS: dict[tuple[str, str], int] = {}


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
_QUEUED_WAKES: dict[tuple[str, str], int] = {}
_INTENTIONAL_CANCELS: dict[tuple[str, str], str] = {}
_WAKE_TOKEN_SEQ = itertools.count(1)
_GLOBAL_CONCURRENCY_SEM = threading.Semaphore(MAX_TREE_ACTIVE_WORKERS)
_SCOPE_SEMAPHORES_LOCK = threading.Lock()
_SCOPE_SEMAPHORES: dict[str, threading.Semaphore] = {}

_PAIR_BOUNCE_LOCK = threading.Lock()
_PAIR_BOUNCES: dict[tuple[str, frozenset[str]], dict[str, Any]] = {}
_BOARD_EVENT_COND = threading.Condition()


def signal_board_event() -> None:
    """Wake any hive_wake(action='wait') callers immediately."""
    with _BOARD_EVENT_COND:
        _BOARD_EVENT_COND.notify_all()


def _scope_semaphore(scope_id: str) -> threading.Semaphore:
    with _SCOPE_SEMAPHORES_LOCK:
        sem = _SCOPE_SEMAPHORES.get(scope_id)
        if sem is None:
            sem = threading.Semaphore(MAX_ACTIVE_WORKERS)
            _SCOPE_SEMAPHORES[scope_id] = sem
        return sem


def _get_executor() -> Any:
    global _PLUGIN_EXECUTOR
    with _EXECUTOR_LOCK:
        if _SHUTTING_DOWN:
            return None
        if _PLUGIN_EXECUTOR is None:
            pool_cls = _get_pool_cls()
            try:
                _PLUGIN_EXECUTOR = pool_cls(max_workers=8, thread_name_prefix="hermes-swarm")
            except TypeError:
                _PLUGIN_EXECUTOR = pool_cls(max_workers=8)
        return _PLUGIN_EXECUTOR


def reset_runtime_for_start() -> None:
    """Clear teardown flag when plugin registers or reloads."""
    global _SHUTTING_DOWN
    with _EXECUTOR_LOCK:
        _SHUTTING_DOWN = False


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


def steer_or_wake_active_runner(
    scope_id: str,
    child_session: str,
    text: str,
    *,
    ticket: int = 0,
    subagent_id: str = "",
) -> bool:
    """Deliver an in-turn steer to a live runner using ticketed child.steer when available."""
    key = (str(scope_id), str(child_session))
    with _RUNNERS_LOCK:
        rec = _ACTIVE_RUNNERS.get(key)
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
        ok = False
        try:
            ok = bool(child.steer(text, ticket=tkt)) if tkt > 0 else bool(child.steer(text))
        except TypeError:
            with contextlib.suppress(Exception):
                ok = bool(child.steer(text))
        except Exception:
            ok = False
        if ok and tkt > 0:
            with _RUNNERS_LOCK:
                _IN_FLIGHT_STEERS.setdefault(key, set()).add(tkt)
        return ok
    if sid_ref:
        steer_fn = _lazy_hermes_attr("agent.subagents.registry", "steer_subagent")
        if callable(steer_fn):
            with contextlib.suppress(Exception):
                return bool(steer_fn(sid_ref, text, owner_session_id=None))
    return False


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
    """Withdraw pending steer tickets on turn end -> (consumed_ids, missed_ids)."""
    key = (str(scope_id), str(child_session))
    with _RUNNERS_LOCK:
        tickets = sorted(_IN_FLIGHT_STEERS.pop(key, set()))
        rec = _ACTIVE_RUNNERS.get(key)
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
    return consumed, missed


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
    """Cancel any queued wake or running child agent for (scope_id, child_session)."""
    key = (str(scope_id), str(child_session))
    signalled = False
    with _RUNNERS_LOCK:
        if key in _QUEUED_WAKES:
            _QUEUED_WAKES.pop(key, None)
            signalled = True
        rec = _ACTIVE_RUNNERS.get(key)
    if rec:
        signalled = True
        _interrupt_live_runner(rec, reason)
    return signalled


def cancel_scope_runners(scope_id: str, reason: str = "scope_closed") -> int:
    """Cancel all queued/active runners belonging to scope_id."""
    with _RUNNERS_LOCK:
        keys = {k for k in _ACTIVE_RUNNERS if k[0] == scope_id} | {k for k in _QUEUED_WAKES if k[0] == scope_id}
    count = 0
    for sc, cs in keys:
        if cancel_active_runner(sc, cs, reason=reason):
            count += 1
    return count


def shutdown_runtime() -> None:
    """Idempotent teardown: abort queued wakes, interrupt active runners, shutdown pool."""
    global _SHUTTING_DOWN, _PLUGIN_EXECUTOR
    with _EXECUTOR_LOCK:
        _SHUTTING_DOWN = True
        executor = _PLUGIN_EXECUTOR
        _PLUGIN_EXECUTOR = None
    with _RUNNERS_LOCK:
        _QUEUED_WAKES.clear()
        active_items = list(_ACTIVE_RUNNERS.items())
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


@dataclasses.dataclass(frozen=True)
class RoleProfile:
    """Capability & policy profile for a swarm role."""

    name: str
    allowed_toolsets: tuple[str, ...]
    allow_write: bool
    allow_mutating_shell: bool
    allowed_path_globs: tuple[str, ...]
    default_model_tier: str
    max_attempts: int
    ephemeral: bool
    hermes_role: str = "leaf"


ROLE_PROFILES: dict[str, RoleProfile] = {
    "coordinator": RoleProfile(
        name="coordinator",
        allowed_toolsets=("swarm-leaf", "swarm-collab", "swarm-manage", "file", "terminal"),
        allow_write=False,
        allow_mutating_shell=False,
        allowed_path_globs=(),
        default_model_tier="reasoning",
        max_attempts=2,
        ephemeral=False,
        hermes_role="orchestrator",
    ),
    "lead": RoleProfile(
        name="lead",
        allowed_toolsets=("swarm-leaf", "swarm-collab", "swarm-manage", "file", "terminal"),
        allow_write=False,
        allow_mutating_shell=False,
        allowed_path_globs=(),
        default_model_tier="reasoning",
        max_attempts=2,
        ephemeral=False,
        hermes_role="orchestrator",
    ),
    "briefer": RoleProfile(
        name="briefer",
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal"),
        allow_write=False,
        allow_mutating_shell=False,
        allowed_path_globs=(),
        default_model_tier="fast",
        max_attempts=2,
        ephemeral=False,
        hermes_role="leaf",
    ),
    "coder": RoleProfile(
        name="coder",
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal"),
        allow_write=True,
        allow_mutating_shell=True,
        allowed_path_globs=("**",),
        default_model_tier="coding",
        max_attempts=2,
        ephemeral=False,
        hermes_role="leaf",
    ),
    "documenter": RoleProfile(
        name="documenter",
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal"),
        allow_write=True,
        allow_mutating_shell=True,
        allowed_path_globs=("docs/**", "*.md", "**/*.md"),
        default_model_tier="fast",
        max_attempts=2,
        ephemeral=False,
        hermes_role="leaf",
    ),
    "verifier": RoleProfile(
        name="verifier",
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal"),
        allow_write=False,
        allow_mutating_shell=False,
        allowed_path_globs=(),
        default_model_tier="coding",
        max_attempts=1,
        ephemeral=False,
        hermes_role="leaf",
    ),
    "refinery": RoleProfile(
        name="refinery",
        allowed_toolsets=("swarm-leaf", "swarm-collab", "file", "terminal"),
        allow_write=True,
        allow_mutating_shell=True,
        allowed_path_globs=("**",),
        default_model_tier="coding",
        max_attempts=2,
        ephemeral=False,
        hermes_role="leaf",
    ),
}

ROLE_ALIASES: dict[str, str] = {
    # Orchestration
    "orchestrator": "coordinator",
    "sub-coordinator": "lead",
    "manager": "lead",
    "supervisor": "lead",
    "cto": "coordinator",
    # Read-only research / briefing / design
    "librarian": "briefer",
    "researcher": "briefer",
    "architect": "briefer",
    "strategist": "briefer",
    "analyst": "briefer",
    "planner": "briefer",
    "scout": "briefer",
    "explorer": "briefer",
    "reader": "briefer",
    # Implementation
    "engineer": "coder",
    "developer": "coder",
    "builder": "coder",
    "implementer": "coder",
    "specialist": "coder",
    "worker": "coder",
    "leaf": "coder",
    # Docs
    "docs": "documenter",
    "writer": "documenter",
    "technical-writer": "documenter",
    # Verification
    "judge": "verifier",
    "reviewer": "verifier",
    "auditor": "verifier",
    "tester": "verifier",
    "qa": "verifier",
    # Integration
    "integrator": "refinery",
    "merger": "refinery",
}


def get_role_profile(role_name: str, *, strict: bool = False) -> RoleProfile:
    """Resolve a canonical or aliased role name to its RoleProfile."""
    key = (role_name or "").strip().lower()
    canonical = ROLE_ALIASES.get(key, key)
    if canonical in ROLE_PROFILES:
        return ROLE_PROFILES[canonical]
    if strict:
        valid = ", ".join(sorted(ROLE_PROFILES))
        raise ValueError(f"unknown role_profile {role_name!r} (expected one of: {valid})")
    return ROLE_PROFILES["coder"]


def intersect_toolsets(
    requested: tuple[str, ...] | list[str],
    parent_enabled: tuple[str, ...] | list[str] | set[str] | frozenset[str] | None,
) -> tuple[str, ...]:
    """Intersect requested toolsets with parent.enabled_toolsets when non-None.

    Prevents ``SubagentLifecycleError("Requested toolsets would broaden parent permissions.")``
    when the parent session restricted its toolsets.
    """
    req = tuple(str(t) for t in requested if t)
    if parent_enabled is None:
        return req
    allowed = {str(t) for t in parent_enabled}
    return tuple(t for t in req if t in allowed)


def _json_loads(raw: Any, default: Any) -> Any:
    if isinstance(raw, type(default)):
        return raw
    if not raw or not isinstance(raw, str):
        return default
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, type(default)) else default
    except Exception:
        return default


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
    conn.execute(
        "UPDATE scopes SET state = 'open' WHERE scope_id = ? AND state = 'closing' AND closed_ts IS NULL",
        (scope_id,),
    )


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
    depends_on: list[int] | tuple[int, ...] = (),
    requires_verdict: bool = False,
    max_attempts: int | None = None,
    lane_key: str = "",
    extra_packet: dict[str, Any] | None = None,
) -> int:
    """Create a step via ``bus.step_create`` (signature-adapted) or direct SQL fallback."""
    _reopen_closing_scope(conn, scope_id)
    profile = get_role_profile(role_profile)
    attempts = int(max_attempts if max_attempts is not None else profile.max_attempts)
    lane = (lane_key or name or profile.name).strip()
    packet = {
        "objective": objective.strip(),
        "allowed_paths": [str(p) for p in allowed_paths if p],
        "out_of_scope": out_of_scope.strip(),
        "acceptance_cmd": acceptance_cmd.strip(),
        "lane_key": lane,
    }
    if extra_packet:
        packet.update(extra_packet)
    deps = [int(d) for d in depends_on if d is not None]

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
    conn.commit()
    return int(cur.lastrowid)


def _update_step_packet(conn: Any, scope_id: str, step_id: int, patch: dict[str, Any]) -> None:
    row = _step_fetch(conn, scope_id, step_id)
    if not row:
        return
    packet = _json_loads(row.get("work_packet_json"), {})
    packet.update(patch)
    conn.execute(
        "UPDATE steps SET work_packet_json = ? WHERE scope_id = ? AND step_id = ?",
        (json.dumps(packet), scope_id, int(step_id)),
    )
    conn.commit()


def _clip(text: str, limit: int) -> str:
    s = (text or "").strip()
    if len(s) <= limit:
        return s
    return s[: max(0, limit - 3)].rstrip() + "..."


def compile_work_packet(conn: Any, scope_id: str, step: dict | int) -> str:
    """Compile a self-contained <=1,200-token work packet for a step.

    Never instructs leaves to call ``hive_status()``, ``hive_scope()``, or ``hive_spawn()``.
    """
    step_dict = _step_fetch(conn, scope_id, step) if isinstance(step, int) else dict(step)
    if step_dict is None:
        raise ValueError(f"step {step} not found in scope {scope_id}")

    scope = _bus.scope_get(conn, scope_id) or {}
    vision = _json_loads(scope.get("vision_anchor_json"), {})
    packet = _json_loads(step_dict.get("work_packet_json"), {})

    step_id = int(step_dict.get("step_id") or 0)
    role_profile = str(step_dict.get("role_profile") or "coder")
    profile = get_role_profile(role_profile)
    attempt = max(1, int(step_dict.get("attempt") or 1))
    lane_key = str(step_dict.get("lane_key") or packet.get("lane_key") or step_dict.get("name") or profile.name)

    objective = str(packet.get("objective") or step_dict.get("name") or "")
    if profile.allow_write:
        allowed_paths = packet.get("allowed_paths") or list(profile.allowed_path_globs) or ["(any workspace path)"]
        review_paths: list[Any] = list(packet.get("review_paths") or [])
    else:
        review_paths = list(packet.get("review_paths") or packet.get("allowed_paths") or [])
        allowed_paths = ["(read-only)"]
    out_of_scope = str(packet.get("out_of_scope") or vision.get("constraints") or "Do not edit outside allowed_paths.")
    acceptance_cmd = str(step_dict.get("evidence_cmd") or packet.get("acceptance_cmd") or vision.get("acceptance") or "")
    failure_delta = str(packet.get("failure_delta") or packet.get("last_failure") or "")

    # Briefer context_pack pointers in this scope (latest 3), plus parent scope inheritance
    ctx_rows = list(
        conn.execute(
            "SELECT name, body, meta_json FROM artifacts "
            "WHERE scope_id = ? AND type = 'context_pack' ORDER BY id DESC LIMIT 3",
            (scope_id,),
        ).fetchall()
    )
    parent_scope_id = str(scope.get("parent_scope_id") or "").strip()
    if parent_scope_id and len(ctx_rows) < 3:
        need = 3 - len(ctx_rows)
        ctx_rows.extend(
            conn.execute(
                "SELECT name, body, meta_json FROM artifacts "
                "WHERE scope_id = ? AND type = 'context_pack' ORDER BY id DESC LIMIT ?",
                (parent_scope_id, need),
            ).fetchall()
        )
    context_ptrs: list[str] = []
    for r in ctx_rows:
        rd = dict(r)
        meta = _json_loads(rd.get("meta_json"), {})
        paths = meta.get("paths") or meta.get("files") or ""
        snippet = _clip(str(rd.get("body") or ""), 460)
        ptr = f"{rd.get('name', 'context_pack')}" + (f" [{paths}]" if paths else "") + (f": {snippet}" if snippet else "")
        context_ptrs.append(ptr)

    if profile.name == "verifier":
        output_schema = (
            f"Run verification checks, then post '@<coder> [FAIL] <reason>' via hive_post (wakes coder in-place) "
            f"or submit final verdict via hive_submit(status='done', verdict='PASS'|'FAIL', "
            f"step_id={step_id}, scope_id='{scope_id}', summary='...', evidence_refs=['<cmd>']) to park in waiting. "
            f"NEVER run sleep/while polling loops in terminal — end your turn cleanly to park ($0 tokens) and auto-wake on @verifier."
        )
    elif profile.name in ("coordinator", "lead"):
        output_schema = (
            f"Assemble persistent @name teammates via hive_spawn, collaborate via hive_post('@name ...'), "
            f"retire finished teammates via hive_wake(action='retire'), close ONLY child scopes you own (depth >= 1) "
            f"via hive_scope(action='close') — NEVER close @primary's root scope — then call "
            f"hive_submit(status='done', step_id={step_id}, scope_id='{scope_id}', summary='...') and post '@primary [done] ...'."
        )
    elif profile.name == "briefer":
        output_schema = (
            f"hive_submit(status='done', step_id={step_id}, scope_id='{scope_id}', "
            f"summary='<compact brief: layout, key files/symbols, constraints & acceptance cmds>')"
        )
    else:
        output_schema = (
            f"Run acceptance_cmd AFTER all edits, then call hive_submit(status='done'|'fail'|'blocked', "
            f"step_id={step_id}, scope_id='{scope_id}', summary='...', files_changed=[...], evidence_refs=['<cmd>']) "
            f"(parks you cleanly in waiting for follow-up @mentions)."
        )

    if profile.name in ("coordinator", "lead"):
        lead_playbook = (
            "COORDINATOR PLAYBOOK: You own architecture, contracts (docs/CONTRACT.md), scaffolding, "
            "workstream delegation, and QA (@verifier/smoke) end-to-end — NEVER rely on @primary for "
            "technical design, files, or testing. Discover tools via tool_describe(['hive_scope','hive_spawn',"
            "'hive_wake','hive_submit','hive_escalate','hive_inbox','hive_post','hive_claim']). "
            "(a) Land shared contracts (docs/CONTRACT.md) BEFORE spawning dependent coders; "
            "(b) Assemble 3-5 persistent domain teammates ONCE via hive_spawn(name='storage', role_profile='coder', "
            "allowed_paths=[...], acceptance_cmd='<lane-local check>') — NEVER spawn *-patcher clones, and NEVER pass "
            "writable allowed_paths to read-only @verifier/@briefer; "
            "(c) @mention wakes teammates automatically via hive_post('@name ...') (@all queues unread without waking); "
            "after spawning or steering a wave, END YOUR TURN cleanly to park in waiting ($0 tokens) and auto-wake on "
            "teammate submissions/@mentions — NEVER poll in sleep loops or repeated hive_wake(wait); "
            "(d) Let persistent @verifier check milestones via @mention; solve worker escalations yourself "
            "(never forward technical bugs to the human — only @primary asks vision/approval via to='human'); "
            "(e) Cancel obsolete pending steps with hive_wake(target='<step_id>', action='cancel'), retire finished "
            "teammates with hive_wake(action='retire'), close child scopes (depth >= 1), then hive_submit(status='done', ...)."
        )
        recovery_rules = (
            f"{lead_playbook} "
            f"If blocked by scope/vision constraints, call hive_escalate(action='open', step_id={step_id}, "
            f"scope_id='{scope_id}', question='...', tried='...'). Check mail via hive_inbox(scope_id='{scope_id}')."
        )
    elif profile.name == "briefer":
        recovery_rules = (
            "BRIEFER PLAYBOOK: Explore the repo layout, key symbols, tests, and constraints read-only; "
            "call hive_submit(status='done', ...) with a compact structured brief (stored as context_pack and "
            "auto-injected downstream) and park in waiting for follow-up @mentions. "
            f"If blocked, hive_escalate(action='open', step_id={step_id}, scope_id='{scope_id}', question='...', tried='...')."
        )
    else:
        recovery_rules = (
            f"Golden Loop: edit only allowed_paths -> run lane acceptance_cmd -> hive_submit(status='done', ...) "
            f"(or hive_post('@verifier ...') to request peer check); you stay parked in waiting ($0 tokens) and "
            f"wake with full memory if @mentioned. "
            f"If blocked, call hive_escalate(action='open', step_id={step_id}, scope_id='{scope_id}', "
            f"question='...', tried='...') (wakes @coordinator, not the human). "
            f"Check mail via hive_inbox(scope_id='{scope_id}'). Do NOT spawn children or close scopes."
        )

    lines = [
        f"[WORK PACKET] scope_id={scope_id} | step_id={step_id} | role={profile.name} | lane={lane_key} | attempt={attempt}",
        f"vision_anchor.goal: {_clip(str(vision.get('goal') or ''), 320)}",
        f"vision_anchor.constraints: {_clip(str(vision.get('constraints') or 'none'), 240)}",
        f"objective: {_clip(objective, 1100)}",
        f"allowed_paths: {', '.join(str(p) for p in allowed_paths[:12])}",
        *(
            [f"review_paths: {', '.join(str(p) for p in review_paths[:12])}"]
            if review_paths
            else []
        ),
        f"out_of_scope: {_clip(out_of_scope, 300)}",
        f"acceptance_cmd: {_clip(acceptance_cmd or 'none specified', 260)}",
        f"output_schema: {output_schema}",
        f"recovery: {recovery_rules}",
    ]
    if context_ptrs:
        lines.insert(6, "context_pack: " + _clip(" | ".join(context_ptrs), 1100))
    if failure_delta:
        lines.insert(6, "prior_failure_delta: " + _clip(failure_delta, 700))

    text = "\n".join(lines)
    return _clip(text, WORK_PACKET_MAX_CHARS)


def _resolve_model_tier(ctx: Any, tier_name: str) -> tuple[str | None, str | None]:
    if ctx is None or not hasattr(ctx, "get_config"):
        return None, None
    try:
        tiers = ctx.get_config("swarm_model_tiers", {}) or {}
    except Exception:
        return None, None
    if not isinstance(tiers, dict):
        return None, None
    entry = tiers.get(tier_name)
    if isinstance(entry, dict):
        model = str(entry.get("model") or "").strip() or None
        provider = str(entry.get("provider") or "").strip() or None
        return model, provider
    if isinstance(entry, str) and entry.strip():
        raw = entry.strip()
        if "/" in raw and ":" not in raw:
            prov, mod = raw.split("/", 1)
            return mod.strip() or None, prov.strip() or None
        return raw, None
    return None, None


def _parent_enabled_toolsets(ctx: Any, overrides: dict[str, Any]) -> Any:
    if "parent_enabled_toolsets" in overrides:
        return overrides["parent_enabled_toolsets"]
    if ctx is None:
        return None
    cli_ref = getattr(getattr(ctx, "_manager", None), "_cli_ref", None)
    agent = getattr(cli_ref, "agent", None) if cli_ref is not None else None
    if agent is not None:
        return getattr(agent, "enabled_toolsets", None)
    return None


def _resolve_parent_session(ctx: Any, scope: dict) -> str | None:
    if ctx is not None:
        cli_ref = getattr(getattr(ctx, "_manager", None), "_cli_ref", None)
        agent = getattr(cli_ref, "agent", None) if cli_ref is not None else None
        sid = getattr(agent, "session_id", None)
        if sid:
            return str(sid)
    return str(scope.get("owner_session") or "") or None


def _bridge_kanban(
    *,
    scope_id: str,
    step_id: int,
    title: str,
    body: str,
    model: str | None,
    provider: str | None,
    owner_session: str | None,
) -> dict[str, Any]:
    """Optional bridge into hermes_cli.kanban_db when durable=True."""
    try:
        from hermes_cli import kanban_db
        from hermes_cli import kanban_db_connect
    except Exception as exc:
        return {"ok": False, "error": f"kanban_db unavailable: {exc}"}

    try:
        db_file = kanban_db.kanban_db_path()
        db_file.parent.mkdir(parents=True, exist_ok=True)
        conn_fn = getattr(kanban_db, "connect", None) or kanban_db_connect.connect
        with contextlib.closing(conn_fn(db_file)) as kconn:
            task_id = kanban_db.create_task(
                kconn,
                title=title[:200],
                body=body,
                idempotency_key=f"hive:{scope_id}:{step_id}",
                model_override=model,
                provider_override=provider,
                session_id=owner_session,
            )
        return {"ok": True, "kanban_task_id": task_id}
    except Exception as exc:
        logger.debug("kanban bridge skipped: %s", exc)
        return {"ok": False, "error": str(exc)}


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
    cur = conn.execute(
        "DELETE FROM claims WHERE scope_id = ? AND holder_session = ?",
        (scope_id, holder),
    )
    conn.commit()
    return int(cur.rowcount or 0)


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


def _build_child_kwargs(
    *,
    goal: str,
    context: str | None,
    toolsets: list[str] | None,
    model: str | None,
    parent_agent: Any,
    override_provider: str | None = None,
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


def _prebind_member_claims(conn: Any, scope_id: str, holder: str, allowed_paths: list[str]) -> tuple[list[str], list[str]]:
    """Best-effort bind non-overlapping concrete path prefixes; return (bound, conflict_notes)."""
    concrete = list(dict.fromkeys(p for p in (_claim_prefix_for(str(x)) for x in allowed_paths) if p))
    if not concrete:
        return [], []
    conflicts = _bus.claim_conflicts_prefix(conn, scope_id, holder, concrete)
    if conflicts:
        notes = [f"{c.get('item')} (held by {c.get('holder_session')})" for c in conflicts[:4]]
        return [], notes
    bound: list[str] = []
    for item in concrete:
        res = _bus.claim_upsert(conn, scope_id, item, holder, ttl=600)
        if res.get("ok", True):
            bound.append(item)
        else:
            notes = [f"{item} (held by {res.get('held_by') or res.get('holder_session')})"]
            return bound, notes
    return bound, []


def _record_and_check_breaker(
    scope_id: str,
    by_session: str,
    target_session: str,
    member: dict,
    scope: dict,
    *,
    bypass_breaker: bool = False,
) -> tuple[bool, str]:
    """Return (allowed, reason). Enforces MAX_WAKES_PER_MEMBER and MAX_PAIR_BOUNCES."""
    if bypass_breaker:
        if by_session and target_session:
            with _PAIR_BOUNCE_LOCK:
                _PAIR_BOUNCES.pop((scope_id, frozenset({by_session, target_session})), None)
        return True, ""
    wake_count = int(member.get("wake_count") or 0)
    if wake_count >= MAX_WAKES_PER_MEMBER:
        return False, f"wake cap reached ({wake_count}/{MAX_WAKES_PER_MEMBER})"
    owner = str(scope.get("owner_session") or "")
    if not by_session or by_session in (owner, "coordinator", "lead", "primary", "owner", "ui", "system"):
        if by_session and target_session:
            with _PAIR_BOUNCE_LOCK:
                _PAIR_BOUNCES.pop((scope_id, frozenset({by_session, target_session})), None)
        return True, ""
    pair_key = (scope_id, frozenset({by_session, target_session}))
    now = time.monotonic()
    with _PAIR_BOUNCE_LOCK:
        st = _PAIR_BOUNCES.get(pair_key)
        if st is None or (now - float(st.get("last_ts") or 0.0)) > 1800.0:
            st = {"count": 1, "last_ts": now}
        else:
            st = {"count": int(st["count"]) + 1, "last_ts": now}
        _PAIR_BOUNCES[pair_key] = st
        if st["count"] > MAX_PAIR_BOUNCES:
            return False, f"peer ping-pong breaker tripped ({st['count']}/{MAX_PAIR_BOUNCES} bounces)"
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
) -> dict[str, Any]:
    """Dispatch initial or resumed child execution onto _PLUGIN_EXECUTOR."""
    executor = _get_executor()
    if executor is None:
        return {"ok": False, "error": "swarm runtime is shutting down"}
    wake_token = next(_WAKE_TOKEN_SEQ)
    key = (str(scope_id), str(canon_sid))
    with _RUNNERS_LOCK:
        _QUEUED_WAKES[key] = wake_token

    def _run_worker() -> None:
        sem_scope = _scope_semaphore(scope_id)
        stand_in_parent = None
        stand_in_store = None
        active_child = child
        run_token = wake_token
        _GLOBAL_CONCURRENCY_SEM.acquire()
        sem_scope.acquire()
        lifecycle_started = False
        m_now: dict[str, Any] | None = None
        sc_now: dict[str, Any] | None = None
        try:
            with _RUNNERS_LOCK:
                if _SHUTTING_DOWN or _QUEUED_WAKES.get(key) != wake_token:
                    return
                _QUEUED_WAKES.pop(key, None)

            conn = _bus.connect(_bus.db_path())
            sc_now = _bus.scope_get(conn, scope_id)
            m_now = _bus.member_row(conn, scope_id, canon_sid)
            if not sc_now or sc_now.get("state") != "open" or sc_now.get("closed_ts"):
                return
            if not m_now or m_now.get("state") != "active":
                return

            p_agent = parent_agent if _is_real_ai_agent(parent_agent) else _resolve_live_parent_agent(None, root_swarm_id)
            if p_agent is None and allow_stand_in:
                stand_in_parent, stand_in_store = _build_stand_in_parent(m_now, sc_now)
                p_agent = stand_in_parent
            if p_agent is None:
                conn.execute(
                    "UPDATE roster SET state='waiting', pending_wake=1 WHERE scope_id=? AND child_session=? AND state='active'",
                    (scope_id, canon_sid),
                )
                conn.commit()
                return

            if active_child is None:
                open_pers = _lazy_hermes_attr("persistence_assembly", "open_persistence")
                prof_scope = _lazy_hermes_attr("persistence_assembly", "profile_scope")
                conv_req_cls = _lazy_hermes_attr("persistence.conversation.messages", "ConversationRequest")
                stored_fn = _lazy_hermes_attr("agent.subagents.sessions", "stored_child_session")
                build_fn = _lazy_hermes_attr("agent.subagents.results", "_build_child_preserving_parent_tools")
                if not (callable(open_pers) and callable(prof_scope) and conv_req_cls is not None and callable(build_fn)):
                    return
                saved_sid = str(m_now.get("subagent_id") or subagent_id or "")
                root_parent_sid = str(m_now.get("root_parent_session_id") or sc_now.get("owner_session") or "")
                saved_tip = str(m_now.get("tip_session_id") or canon_sid)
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
                    if not history:
                        rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                        if callable(rollback_fn):
                            rollback_fn(conn, scope_id, canon_sid, next_state="error", summary="empty conversation history on resume")
                        else:
                            _bus.roster_park(conn, scope_id, canon_sid, release_claims=True, next_state="error", summary="empty conversation history on resume")
                        _escalate_runner_failure(conn, root_swarm_id, scope_id, canon_sid, m_now, sc_now, "empty conversation history on resume", ctx=ctx)
                        return
                    store.sessions.reopen(tip_sid)
                if tip_sid != str(m_now.get("tip_session_id") or ""):
                    _bus.roster_update_tip(conn, canon_sid, tip_sid, bump_compaction=False)
                orig_goal = str(m_now.get("goal") or m_now.get("role_name") or canon_sid)
                orig_ctx = str(m_now.get("context") or "") or None
                orig_toolsets = _json_loads(m_now.get("toolsets_json"), []) or None
                orig_model = str(m_now.get("model") or "").strip() or None
                orig_provider = str(m_now.get("provider") or "").strip() or None
                orig_endpoint = _parse_endpoint_tuple(m_now.get("endpoint"))
                orig_role = get_role_profile(str(m_now.get("role_profile") or "coder")).hermes_role
                with bind_scope_owner(root_swarm_id), _suppress_post_tool_call_hook(False):
                    active_child = build_fn(
                        **_build_child_kwargs(
                            goal=orig_goal,
                            context=orig_ctx,
                            toolsets=list(orig_toolsets) if orig_toolsets else None,
                            model=orig_model,
                            parent_agent=p_agent,
                            override_provider=orig_provider,
                            role=orig_role,
                            subagent_id=saved_sid or None,
                            session_id=tip_sid,
                            expect_endpoint=orig_endpoint,
                        )
                    )
                    active_child._delegate_continue_history = history
                    active_child._delegate_run_origin = "continue"
                run_token = register_active_child(
                    scope_id, canon_sid, active_child, subagent_id=saved_sid, run_token=wake_token
                )
            else:
                run_token = register_active_child(
                    scope_id, canon_sid, active_child, subagent_id=subagent_id, run_token=wake_token
                )

            run_fn = _lazy_hermes_attr("agent.subagents.results", "_run_child_lifecycle")
            if callable(run_fn):
                lifecycle_started = True
                with bind_scope_owner(root_swarm_id), _suppress_post_tool_call_hook(False):
                    run_fn(0, wakeup_text, active_child, p_agent)
        except Exception as exc:
            tb_tail = traceback.format_exc()
            logger.warning("PersistentRunner worker failed (%s / %s): %s\n%s", scope_id, canon_sid, exc, tb_tail[-1200:])
            with contextlib.suppress(Exception):
                err_conn = _bus.connect(_bus.db_path())
                rollback_fn = getattr(_bus, "roster_rollback_wake", None)
                if not lifecycle_started and callable(rollback_fn):
                    rollback_fn(err_conn, scope_id, canon_sid, next_state="error", summary=str(exc)[:300])
                else:
                    _bus.roster_park(err_conn, scope_id, canon_sid, release_claims=True, next_state="error", summary=str(exc)[:300])
                _escalate_runner_failure(err_conn, root_swarm_id, scope_id, canon_sid, m_now, sc_now, exc, tb_tail, ctx=ctx)
        finally:
            unregister_active_child(scope_id, canon_sid, run_token=run_token)
            if stand_in_parent is not None:
                with contextlib.suppress(Exception):
                    stand_in_parent.release_clients()
            if stand_in_store is not None:
                with contextlib.suppress(Exception):
                    stand_in_store.close()
            sem_scope.release()
            _GLOBAL_CONCURRENCY_SEM.release()
            signal_board_event()

    executor.submit(contextvars.copy_context().run, _run_worker)
    return {"ok": True, "queued": True, "wake_token": wake_token}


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
) -> dict[str, Any]:
    """Wake a parked/errored teammate via atomic CAS + PersistentRunner, or steer if active."""
    c = conn if conn is not None else _bus.connect(_bus.db_path())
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
        c.commit()

    sub_id_ref = str(member.get("subagent_id") or "")
    is_live, _live_ag = _is_live_in_runtime(m_scope_id, canon_sid, sub_id_ref)
    if state in ("active", "spawning") or is_live:
        steered = steer_or_wake_active_runner(
            m_scope_id,
            canon_sid,
            wakeup_text,
            ticket=int(ticket or 0),
            subagent_id=sub_id_ref,
        )
        if not steered and ctx is not None and getattr(ctx, "subagent_lifecycle", None) is not None and step_id:
            st_row = _step_fetch(c, m_scope_id, step_id)
            pkt = _json_loads((st_row or {}).get("work_packet_json"), {})
            if pkt.get("_handle"):
                with contextlib.suppress(Exception):
                    steered = bool(ctx.subagent_lifecycle.steer(pkt["_handle"], wakeup_text))
        if is_live and state not in ("active", "spawning", "retired"):
            with contextlib.suppress(Exception):
                c.execute(
                    "UPDATE roster SET state='active', stopped_ts=NULL, last_seen_ts=? "
                    "WHERE scope_id=? AND child_session=? AND state!='retired'",
                    (time.time(), m_scope_id, canon_sid),
                )
                c.commit()
        signal_board_event()
        return {
            "ok": True,
            "woke": False,
            "steered": steered,
            "queued": not steered,
            "live_registry_guard": bool(is_live and state not in ("active", "spawning")),
            "state": "active" if is_live else state,
            "scope_id": m_scope_id,
            "child_session": canon_sid,
        }

    allowed, trip_reason = _record_and_check_breaker(
        m_scope_id, by_session, canon_sid, member, scope, bypass_breaker=bypass_breaker
    )
    if not allowed:
        with contextlib.suppress(Exception):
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
            if holder and holder != "owner":
                notify_owner_or_wake(
                    c,
                    root_id,
                    m_scope_id,
                    holder,
                    f"[Wake Breaker in {m_scope_id}] @{role_name}: {trip_reason}",
                    ctx=ctx,
                    audience="coordinator",
                    by_session=canon_sid,
                )
        return {"ok": False, "woke": False, "breaker_tripped": True, "error": trip_reason}

    use_cooldown = (
        MIN_WAKE_COOLDOWN_S
        if (not bypass_breaker and reason not in ("tail_drain", "reassigned", "retry") and int(member.get("wake_count") or 0) >= 2)
        else 0.0
    )
    claimed = _bus.roster_try_wake(
        c,
        m_scope_id,
        canon_sid,
        expected_states=("waiting", "idle", "sleeping", "error"),
        target_state="active",
        min_cooldown_s=use_cooldown,
    )
    if claimed is None:
        refreshed = _bus.member_row(c, m_scope_id, canon_sid)
        if refreshed and str(refreshed.get("state") or "") in ("waiting", "idle", "sleeping", "error") and use_cooldown > 0:
            def _delayed_wake() -> None:
                if not _SHUTTING_DOWN:
                    with contextlib.suppress(Exception):
                        wake_teammate(
                            root_id,
                            m_scope_id,
                            canon_sid,
                            wakeup_text,
                            ctx=ctx,
                            by_session=by_session,
                            reason=reason or "cooldown_retry",
                            step_id=step_id,
                            ticket=ticket,
                            allow_stand_in=allow_stand_in,
                            bypass_breaker=True,
                        )

            t = threading.Timer(MIN_WAKE_COOLDOWN_S, _delayed_wake)
            t.daemon = True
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
        is_coord_on_leaf = member_role in ("coordinator", "lead") and st_role not in ("coordinator", "lead")
        is_different_owner = bool(existing_child and existing_child != canon_sid)
        if reassign_step and not is_different_owner and not is_coord_on_leaf:
            can_bind_step = True

    if can_bind_step:
        c.execute(
            "UPDATE steps SET child_session = ?, subagent_id = COALESCE(NULLIF(?, ''), subagent_id), "
            "status = CASE WHEN status IN ('pending', 'waiting', 'failed') THEN 'active' ELSE status END, "
            "started_ts = COALESCE(started_ts, ?), "
            "attempt = CASE WHEN status IN ('waiting', 'failed') THEN attempt + 1 ELSE attempt END "
            "WHERE scope_id = ? AND step_id = ?",
            (canon_sid, str(claimed.get("subagent_id") or ""), time.time(), m_scope_id, int(step_id)),
        )
        c.commit()

    allowed_paths = _json_loads(claimed.get("allowed_paths_json"), [])
    profile = get_role_profile(str(claimed.get("role_profile") or "coder"))
    claim_notes: list[str] = []
    if profile.allow_write and allowed_paths:
        _, claim_notes = _prebind_member_claims(c, m_scope_id, canon_sid, allowed_paths)

    unread = _bus.unread_mentions_for(c, m_scope_id, canon_sid, include_broadcast=False)
    injected_steer_ids = [
        int(m["id"])
        for m in unread
        if str(m.get("kind") or "").lower() == "steer" and m.get("id")
    ]
    max_injected_seq = max(
        [int(ticket or 0), *(int(m.get("id") or 0) for m in unread if m.get("id"))]
    )
    lines = [f"[WAKEUP] scope_id={m_scope_id} | teammate=@{role_name} | wave={int(claimed.get('wake_count') or 1)}"]
    if can_bind_step:
        st_obj = _step_fetch(c, m_scope_id, int(step_id))
        if st_obj:
            lines.append(f"assigned_step=#{step_id} ({st_obj.get('name') or ''}): {compile_work_packet(c, m_scope_id, st_obj)}")
    if claim_notes:
        lines.append("[CLAIM NOTE] Active sibling claims: " + "; ".join(claim_notes))
    if wakeup_text:
        lines.append(wakeup_text)
    if unread:
        extra = [f"#{m['id']} @{m.get('sender_name') or m.get('sender_session')}: {_clip(str(m.get('body') or ''), 240)}" for m in unread[-6:]]
        lines.append("Unread mentions:\n" + "\n".join(extra))
    full_wake_msg = "\n".join(lines)

    p_agent = _resolve_live_parent_agent(ctx, root_id)
    if _can_persistent_resume(p_agent, claimed, allow_stand_in):
        dispatch = _submit_persistent_child_turn(
            root_swarm_id=root_id,
            scope_id=m_scope_id,
            canon_sid=canon_sid,
            subagent_id=str(claimed.get("subagent_id") or ""),
            wakeup_text=full_wake_msg,
            parent_agent=p_agent,
            allow_stand_in=allow_stand_in,
            ctx=ctx,
        )
        if dispatch.get("ok") and (max_injected_seq > 0 or injected_steer_ids):
            adv_fn = getattr(_bus, "roster_advance_wake_seq", None)
            if callable(adv_fn):
                with contextlib.suppress(Exception):
                    adv_fn(
                        c,
                        m_scope_id,
                        canon_sid,
                        max_injected_seq,
                        steer_ids=injected_steer_ids or None,
                    )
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
        with contextlib.suppress(Exception):
            with _suppress_post_tool_call_hook(False):
                ctx.dispatch_tool("delegate_task", {"action": "continue", "subagent_id": subagent_id, "message": full_wake_msg})
            signal_board_event()
            return {
                "ok": True,
                "woke": True,
                "mode": "delegate_task.continue",
                "scope_id": m_scope_id,
                "child_session": canon_sid,
                "wake_count": int(claimed.get("wake_count") or 1),
            }

    signal_board_event()
    return {
        "ok": True,
        "woke": True,
        "mode": "cas_only",
        "scope_id": m_scope_id,
        "child_session": canon_sid,
        "wake_count": int(claimed.get("wake_count") or 1),
    }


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
    if ticket_int > 0:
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
    notice_tag = f"[swarm-notice scope={scope_id} bseq={bseq} msg_id={ticket_int} step={int(step_id or 0)}]"
    notice_body = message if message.startswith("[swarm-notice ") else f"{notice_tag} {message}".strip()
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
        conn.commit()

    step = _step_fetch(conn, scope_id, step_id)
    if not step:
        return {"ok": False, "error": f"step {step_id} not found in scope {scope_id!r}"}

    # Dependency check
    deps = _json_loads(step.get("depends_on_json"), [])
    if deps:
        placeholders = ",".join("?" for _ in deps)
        dep_rows = conn.execute(
            f"SELECT step_id, status FROM steps WHERE scope_id = ? AND step_id IN ({placeholders})",
            (scope_id, *[int(d) for d in deps]),
        ).fetchall()
        by_id = {int(r["step_id"]): r["status"] for r in dep_rows}
        unmet = [int(d) for d in deps if by_id.get(int(d)) not in ("done", "skipped")]
        if unmet:
            return {"ok": False, "error": f"unmet step dependencies: {unmet}", "unmet_dependencies": unmet}

    role_name = str(overrides.get("role_profile") or step.get("role_profile") or "coder")
    profile = get_role_profile(role_name)
    packet = _json_loads(step.get("work_packet_json"), {})
    lane_key = str(overrides.get("lane_key") or step.get("lane_key") or packet.get("lane_key") or step.get("name") or profile.name)
    caller_session = str(overrides.get("caller_session") or scope.get("owner_session") or "")

    # Strip writable allowed_paths from read-only roles (moving to review_paths)
    raw_allowed = list(overrides.get("allowed_paths") or packet.get("allowed_paths") or [])
    if not profile.allow_write:
        if raw_allowed and not packet.get("review_paths"):
            _update_step_packet(conn, scope_id, step_id, {"review_paths": raw_allowed, "allowed_paths": []})
            packet["review_paths"] = raw_allowed
            packet["allowed_paths"] = []
        allowed_paths: list[str] = []
    else:
        allowed_paths = raw_allowed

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

    if existing_member is None:
        budget = _bus.budget_check(conn, scope.get("root_swarm_id") or scope_id, scope_id)
        if not budget.get("ok", True):
            return {
                "ok": False,
                "error": budget.get("reason") or budget.get("error") or "member budget exhausted",
                "budget": budget,
            }

    # Pre-bind exclusive claims for concrete paths or glob prefixes when role writes
    pre_holder = str(
        step.get("child_session")
        or (existing_member.get("child_session") if existing_member else "")
        or f"step:{step_id}"
    )
    bound_claims: list[str] = []
    if profile.allow_write and allowed_paths:
        concrete = list(dict.fromkeys(p for p in (_claim_prefix_for(str(x)) for x in allowed_paths) if p))
        if concrete:
            conflicts = _bus.claim_conflicts_prefix(conn, scope_id, pre_holder, concrete)
            if conflicts:
                return {
                    "ok": False,
                    "error": f"claim conflict on {conflicts[0].get('item')} (held by {conflicts[0].get('holder_session')})",
                    "conflicts": conflicts,
                }
            if existing_member is None:
                for item in concrete:
                    res = _bus.claim_upsert(conn, scope_id, item, pre_holder, ttl=600)
                    if not res.get("ok", True):
                        return {
                            "ok": False,
                            "error": f"claim failed for {item}: held by {res.get('held_by') or res.get('holder_session')}",
                            "claim": res,
                        }
                    bound_claims.append(item)

    tier_name = str(overrides.get("model_tier") or packet.get("model_tier") or profile.default_model_tier)
    model, provider = _resolve_model_tier(ctx, tier_name)
    if overrides.get("model"):
        model = str(overrides["model"])
    if overrides.get("provider"):
        provider = str(overrides["provider"])

    parent_enabled = _parent_enabled_toolsets(ctx, overrides)
    toolsets = intersect_toolsets(profile.allowed_toolsets, parent_enabled)

    work_packet = compile_work_packet(conn, scope_id, step)
    goal_text = str(packet.get("objective") or step.get("name") or f"Execute step {step_id}")
    tag_prefix = f"[{scope_id}#{step_id}]"
    tagged_goal = goal_text if goal_text.startswith(tag_prefix) else f"{tag_prefix} {goal_text}"
    next_attempt = max(1, int(step.get("attempt") or 1))

    durable_info: dict[str, Any] | None = None
    if overrides.get("durable") or packet.get("durable"):
        durable_info = _bridge_kanban(
            scope_id=scope_id,
            step_id=step_id,
            title=f"[{scope_id}] {lane_key}: {goal_text}",
            body=work_packet,
            model=model,
            provider=provider,
            owner_session=scope.get("owner_session"),
        )

    launch_spec = {
        "goal": tagged_goal,
        "context": work_packet,
        "role": profile.hermes_role,
        "role_profile": profile.name,
        "model": model,
        "provider": provider,
        "allowed_toolsets": list(toolsets),
        "lane_key": lane_key,
        "scope_id": scope_id,
        "step_id": step_id,
        "attempt": next_attempt,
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
            **({"kanban": durable_info} if durable_info else {}),
        }

    launch_errors: list[str] = []
    root_swarm_id = str(scope.get("root_swarm_id") or scope_id)

    # Find-or-Spawn reservation when step is unassigned
    def _reuse_existing_member(res_row: dict[str, Any]) -> dict[str, Any]:
        _release_prebound_claims(conn, scope_id, pre_holder, bound_claims)
        existing_cs = str(res_row["child_session"])
        if profile.allow_write and allowed_paths:
            prev_paths = _json_loads(res_row.get("allowed_paths_json"), [])
            merged_paths = list(dict.fromkeys([*(str(x) for x in prev_paths if x), *(str(x) for x in allowed_paths if x)]))
            if merged_paths != prev_paths:
                conn.execute(
                    "UPDATE roster SET allowed_paths_json = ? WHERE scope_id = ? AND child_session = ?",
                    (json.dumps(merged_paths), scope_id, existing_cs),
                )
                conn.commit()
        wres = wake_teammate(
            root_swarm_id,
            scope_id,
            existing_cs,
            goal_text,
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
            **({"kanban": durable_info} if durable_info else {}),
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

    def _cleanup_placeholder() -> None:
        if placeholder_session:
            with contextlib.suppress(Exception):
                conn.execute(
                    "DELETE FROM roster WHERE scope_id = ? AND child_session = ? AND state = 'spawning'",
                    (scope_id, placeholder_session),
                )
                conn.execute(
                    "DELETE FROM cursors WHERE scope_id = ? AND child_session = ?",
                    (scope_id, placeholder_session),
                )
                conn.commit()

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
            try:
                with bind_scope_owner(root_swarm_id), _suppress_post_tool_call_hook(False):
                    child = build_fn(
                        **_build_child_kwargs(
                            goal=tagged_goal,
                            context=work_packet,
                            toolsets=list(toolsets),
                            model=model,
                            parent_agent=live_parent,
                            override_provider=provider,
                            role=profile.hermes_role,
                        )
                    )
                child_sid = str(getattr(child, "session_id", "") or "")
                subagent_id = str(getattr(child, "_subagent_id", "") or "")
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
                if bound_claims and pre_holder.startswith("step:") and child_sid:
                    with contextlib.suppress(Exception):
                        _bus.claim_transfer(conn, scope_id, pre_holder, child_sid)
                conn.execute(
                    "UPDATE steps SET child_session = COALESCE(NULLIF(?, ''), child_session), "
                    "subagent_id = ?, lane_key = ?, status = 'active', started_ts = COALESCE(started_ts, ?) "
                    "WHERE scope_id = ? AND step_id = ?",
                    (child_sid, subagent_id, lane_key, time.time(), scope_id, int(step_id)),
                )
                _update_step_packet(conn, scope_id, step_id, {"lane_key": lane_key})
                dispatch = _submit_persistent_child_turn(
                    root_swarm_id=root_swarm_id,
                    scope_id=scope_id,
                    canon_sid=child_sid or placeholder_session,
                    subagent_id=subagent_id,
                    wakeup_text=tagged_goal,
                    child=child,
                    parent_agent=live_parent,
                    ctx=ctx,
                )
                if dispatch.get("ok"):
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
                        **({"kanban": durable_info} if durable_info else {}),
                    }
                launch_errors.append(f"persistent_runner: {dispatch.get('error') or 'failed'}")
            except Exception as exc:
                logger.warning("PersistentRunner initial launch error (%s): %s", scope_id, exc)
                launch_errors.append(f"persistent_runner: {exc}")

    # Path B: ctx.subagent_lifecycle (test / legacy fallback)
    lifecycle = getattr(ctx, "subagent_lifecycle", None)
    if lifecycle is not None and SubagentLaunchRequest is not None:
        corr_id = f"hive:{scope_id}:{step_id}:a{next_attempt}:{int(time.time() * 1000)}"
        req = SubagentLaunchRequest(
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
                            f"[Step Ready] scope={scope_id} step={step_id} ({lane_key}) awaits parent spawn.",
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
                            **({"kanban": durable_info} if durable_info else {}),
                        }
                    handle = _do_launch()
            else:
                handle = _do_launch()

            handle_dict = handle.to_dict() if hasattr(handle, "to_dict") else dict(handle)
            subagent_id = str(handle_dict.get("subagent_id") or "")
            if placeholder_session and subagent_id:
                with contextlib.suppress(Exception):
                    conn.execute(
                        "UPDATE roster SET subagent_id = ?, goal = ?, context = ?, toolsets_json = ? "
                        "WHERE scope_id = ? AND child_session = ?",
                        (subagent_id, tagged_goal, work_packet, json.dumps(list(toolsets)), scope_id, placeholder_session),
                    )
            conn.execute(
                "UPDATE steps SET subagent_id = ?, lane_key = ? WHERE scope_id = ? AND step_id = ?",
                (subagent_id, lane_key, scope_id, int(step_id)),
            )
            _update_step_packet(conn, scope_id, step_id, {"_handle": handle_dict, "lane_key": lane_key})
            signal_board_event()
            return {
                "ok": True,
                "launched": True,
                "mode": "subagent_lifecycle",
                "scope_id": scope_id,
                "step_id": step_id,
                "subagent_id": subagent_id,
                "role_profile": profile.name,
                "lane_key": lane_key,
                "allowed_toolsets": list(toolsets),
                "bound_claims": bound_claims,
                **({"kanban": durable_info} if durable_info else {}),
            }
        except SubagentLifecycleError as exc:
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
                        conn.execute(
                            "UPDATE roster SET subagent_id = ?, goal = ?, context = ?, toolsets_json = ? "
                            "WHERE scope_id = ? AND child_session = ?",
                            (subagent_id, tagged_goal, work_packet, json.dumps(list(toolsets)), scope_id, placeholder_session),
                        )
                if subagent_id:
                    conn.execute(
                        "UPDATE steps SET subagent_id = ?, lane_key = ? WHERE scope_id = ? AND step_id = ?",
                        (subagent_id, lane_key, scope_id, int(step_id)),
                    )
                    conn.commit()
                signal_board_event()
                return {
                    "ok": True,
                    "launched": True,
                    "mode": "delegate_task",
                    "scope_id": scope_id,
                    "step_id": step_id,
                    "subagent_id": subagent_id or None,
                    "role_profile": profile.name,
                    "lane_key": lane_key,
                    "allowed_toolsets": list(toolsets),
                    "bound_claims": bound_claims,
                    "delegate_result": parsed or raw,
                    **({"kanban": durable_info} if durable_info else {}),
                }
        except Exception as exc:
            launch_errors.append(f"delegate_task: {exc}")
    else:
        launch_errors.append("delegate_task unavailable")

    _cleanup_placeholder()
    _release_prebound_claims(conn, scope_id, pre_holder, bound_claims)
    return {
        "ok": False,
        "launched": False,
        "error": "; ".join(launch_errors) or "no live launch path available",
        "scope_id": scope_id,
        "step_id": step_id,
        "role_profile": profile.name,
        "lane_key": lane_key,
        "launch_spec": launch_spec,
        **({"kanban": durable_info} if durable_info else {}),
    }


def _resolve_target(conn: Any, scope_id: str, target: str) -> dict[str, Any]:
    """Resolve target (step_id, child_session, role_name, lane_key) in a scope."""
    ref = (target or "").strip()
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
        if timed_out and consec_timeouts >= 2:
            out["consecutive_timeouts"] = consec_timeouts
            out["hint"] = (
                "Stop polling hive_wake(wait); end your turn cleanly at $0 tokens and you will auto-wake "
                "on teammate submissions/@mentions."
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

    if act == "steer":
        if not (message or "").strip():
            return {"ok": False, "error": "message is required for action='steer'"}
        if not child_session and not subagent_id:
            return {"ok": False, "error": f"target {target!r} has no active session or subagent_id to steer"}
        if child_session and hasattr(_bus, "escalation_resolve_for_session"):
            with contextlib.suppress(Exception):
                _bus.escalation_resolve_for_session(
                    conn, scope_id, child_session, str(scope_row.get("owner_session") or "coordinator")
                )
        msg_id = 0
        if child_session:
            msg_res = _bus.post_msg(
                conn,
                scope_id,
                sender_session=str(scope_row.get("owner_session") or "coordinator"),
                sender_name="coordinator",
                kind="steer",
                body=message.strip(),
                to_session=child_session,
            )
            msg_id, _ = _unpack_msg_ref(msg_res)
        steered = False
        method = "bus_steer"
        if child_session:
            steered = steer_or_wake_active_runner(
                scope_id, child_session, message.strip(), ticket=msg_id, subagent_id=subagent_id
            )
            if steered:
                method = "child.steer"
        if not steered and lifecycle is not None and handle:
            with contextlib.suppress(Exception):
                steered = bool(_run_bound(lambda: lifecycle.steer(handle, message.strip())))
                if steered:
                    method = "subagent_lifecycle.steer"
        if not steered and ctx is not None and hasattr(ctx, "dispatch_tool") and subagent_id:
            with contextlib.suppress(Exception):
                _run_bound(
                    lambda: ctx.dispatch_tool(
                        "delegate_task",
                        {"action": "steer", "subagent_id": subagent_id, "message": message.strip()},
                    )
                )
                steered = True
                method = "delegate_task.steer"
        # If parked/waiting and not actively running, wake via PersistentRunner when live parent exists
        if not steered and child_session:
            m_row = _bus.member_row(conn, scope_id, child_session)
            if m_row and str(m_row.get("state") or "") in ("waiting", "idle", "sleeping", "error"):
                p_ag = _resolve_live_parent_agent(ctx, root_swarm_id)
                if _can_persistent_resume(p_ag, m_row, allow_stand_in=True):
                    wres = wake_teammate(
                        root_swarm_id,
                        scope_id,
                        child_session,
                        message.strip(),
                        ctx=ctx,
                        conn=conn,
                        reason="steer_wake",
                        ticket=msg_id,
                        bypass_breaker=True,
                    )
                    steered = bool(wres.get("woke"))
                    method = wres.get("mode") or "wake_teammate"
        signal_board_event()
        return {
            "ok": True,
            "action": "steer",
            "scope_id": scope_id,
            "target": info["role_name"] or child_session or target,
            "delivered": steered,
            "method": method,
            "message_id": msg_id,
        }

    if act in ("wake", "continue"):
        if child_session and hasattr(_bus, "escalation_resolve_for_session"):
            with contextlib.suppress(Exception):
                _bus.escalation_resolve_for_session(
                    conn, scope_id, child_session, str(scope_row.get("owner_session") or "coordinator")
                )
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
                conn.execute(
                    "UPDATE roster SET state = 'active', last_seen_ts = ? WHERE scope_id = ? AND child_session = ?",
                    (time.time(), scope_id, child_session),
                )
                conn.commit()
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
            conn.execute(
                "UPDATE roster SET state = 'waiting', pending_wake = 0, stopped_ts = ? "
                "WHERE scope_id = ? AND child_session = ? AND state != 'retired'",
                (time.time(), scope_id, canon_child),
            )
            _release_holder_claims(conn, scope_id, canon_child)
            conn.commit()
        target_step_id = int(info.get("step_id") or 0)
        if target_step_id:
            st_row = _step_fetch(conn, scope_id, target_step_id)
            if st_row and str(st_row.get("status") or "") in ("pending", "active", "waiting"):
                _mark_step_terminal(conn, scope_id, target_step_id, "skipped")
                _release_holder_claims(conn, scope_id, f"step:{target_step_id}")
                if not cancelled:
                    cancelled = True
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

    # retire
    if canon_child or tip_sid:
        mark_intentional_cancel(scope_id, canon_child, "retire", tip_session_id=tip_sid)
    if canon_child:
        cancel_active_runner(scope_id, canon_child, reason=message or "retired")
    if lifecycle is not None and handle:
        with contextlib.suppress(Exception):
            _run_bound(lambda: lifecycle.cancel(handle, reason=message or "retired"))
    elif ctx is not None and hasattr(ctx, "dispatch_tool") and subagent_id:
        with contextlib.suppress(Exception):
            _run_bound(lambda: ctx.dispatch_tool("delegate_task", {"action": "stop", "subagent_id": subagent_id}))

    if canon_child:
        _release_holder_claims(conn, scope_id, canon_child)
        open_bound = conn.execute(
            "SELECT step_id FROM steps WHERE scope_id = ? AND child_session = ? AND status IN ('pending', 'active', 'waiting')",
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
    conn.execute(
        "UPDATE roster SET state = 'retired', stopped_ts = COALESCE(stopped_ts, ?) WHERE scope_id = ? AND child_session = ?",
        (now, scope_id, child_session),
    )
    conn.execute(
        "DELETE FROM claims WHERE scope_id = ? AND holder_session = ?",
        (scope_id, child_session),
    )
    conn.commit()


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
    done = sum(1 for s in steps if s.get("status") == "done")
    total = len(steps)
    failed = [s.get("name") or s.get("step_id") for s in steps if s.get("status") in ("failed", "waiting")]
    goal = _clip(str(_json_loads(scope.get("vision_anchor_json"), {}).get("goal") or ""), 180)
    parts = [f"Scope {scope['scope_id']} (tier {scope.get('tier','B')}): {done}/{total} steps done."]
    if goal:
        parts.append(f"Goal: {goal}")
    if failed:
        parts.append(f"Attention: {', '.join(str(x) for x in failed[:4])}")
    return _clip(" ".join(parts), SCOPE_DIGEST_MAX_CHARS)


def _notify_parent(ctx: Any, scope: dict, text: str) -> None:
    route_key = str(_json_loads(scope.get("loop_spec_json"), {}).get("owner_route_key") or "").strip()
    target_key = route_key or str(scope.get("owner_session") or "")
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
    conn.execute(
        "UPDATE steps SET status = ?, ended_ts = COALESCE(ended_ts, ?) WHERE scope_id = ? AND step_id = ?",
        (status, time.time(), scope_id, int(step_id)),
    )
    conn.commit()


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
    freeze_msg = (
        f"[2-Fail Freeze] scope={scope_id} step={step_id} froze after {attempt}/{max_attempts} "
        f"attempts: {_clip(reason, 250)}"
    )
    if parent_scope_id:
        _bus.post_msg(
            conn,
            str(parent_scope_id),
            sender_session=scope.get("owner_session") or scope_id,
            sender_name=scope_id,
            kind="need_decision",
            body=freeze_msg,
            audience="primary",
        )
        parent_scope = _bus.scope_get(conn, str(parent_scope_id))
        if parent_scope and parent_scope.get("owner_session"):
            notify_owner_or_wake(
                conn,
                root_swarm_id,
                str(parent_scope_id),
                str(parent_scope["owner_session"]),
                freeze_msg,
                ctx=ctx,
                audience="primary",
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
    conn.execute(
        "UPDATE roster SET state = 'retired', stopped_ts = COALESCE(stopped_ts, ?), last_seen_ts = ? "
        "WHERE scope_id = ? AND child_session = ? AND state != 'retired'",
        (now, now, scope_id, child_session),
    )
    conn.execute(
        "DELETE FROM claims WHERE scope_id = ? AND holder_session = ?",
        (scope_id, child_session),
    )
    conn.commit()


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
        "SELECT a.step_id, a.meta_json FROM artifacts a JOIN steps s "
        "ON a.scope_id = s.scope_id AND a.step_id = s.step_id "
        "WHERE a.scope_id = ? AND a.type = 'delta' AND lower(s.role_profile) IN ('coder', 'documenter')",
        (scope_id,),
    ).fetchall()
    seen_files: dict[str, int] = {}
    for r in rows:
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
        conn.execute(
            "UPDATE steps SET child_session = NULL, subagent_id = NULL WHERE scope_id = ? AND step_id = ?",
            (scope_id, int(target_step_id)),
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

    # 1a. Crashed coder/documenter/refinery -> retry in-place or 2-Fail Freeze
    if role in ("coder", "documenter", "refinery") and status == "failed":
        crash_reason = "refinery_crashed" if role == "refinery" else "worker_crashed"
        return _retry_or_freeze_coder(
            ctx,
            conn,
            scope,
            int(step_id),
            crash_reason,
            failure_delta=f"Previous {role} crashed or exited with failure without submitting ({crash_reason}).",
            attempt_hint=attempt,
        )

    # 1b. Opt-in requires_verdict=1 coder/documenter -> reuse persistent @verifier or spawn once
    if (
        role in ("coder", "documenter")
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

    # 2. Verifier completed or crashed -> handle crash replacement, PASS, or FAIL (retry / 2-Fail Freeze)
    if role == "verifier":
        target_step_id = int(packet.get("verify_of_step") or packet.get("target_step_id") or 0)
        target_attempt = int(packet.get("verify_of_attempt") or 1)
        if status == "failed":
            _mark_step_terminal(conn, scope_id, int(step_id), "skipped")
            if target_step_id:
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

    # 3. Check if all steps in scope are terminal (done/skipped) using atomic CAS helpers
    steps = _steps_in_scope(conn, scope_id)
    open_steps = [s for s in steps if s.get("status") not in ("done", "skipped")]
    if open_steps and steps and scope.get("state") == "open" and not scope.get("closed_ts"):
        worker_steps = [
            s for s in steps if str(s.get("role_profile") or "").strip().lower() not in ("coordinator", "lead")
        ]
        if worker_steps and all(
            str(s.get("status") or "").lower() in ("done", "skipped", "failed") for s in worker_steps
        ):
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
                    notify_owner_or_wake(
                        conn,
                        str(scope.get("root_swarm_id") or scope_id),
                        scope_id,
                        coord_cs,
                        f"@{cname} All worker steps are now terminal; please verify, retire finished teammates, and submit final [done] to @primary.",
                        ctx=ctx,
                        audience="coordinator",
                        by_session=str(step.get("child_session") or ""),
                    )
    if not open_steps and steps:
        if tier in ("B", "C") and _scope_needs_refinery(conn, scope_id):
            claim_ref_fn = getattr(_bus, "scope_claim_refinery", None)
            if callable(claim_ref_fn):
                coder_cmds = [
                    str(s.get("evidence_cmd") or "").strip()
                    for s in steps
                    if s.get("role_profile") in ("coder", "documenter") and str(s.get("evidence_cmd") or "").strip()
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
                    conn.execute(
                        "UPDATE steps SET evidence_cmd = ? WHERE scope_id = ? AND step_id = ?",
                        (ref_cmd, scope_id, int(ref_id)),
                    )
                    conn.commit()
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
        with contextlib.suppress(Exception):
            conn.execute(
                """
                INSERT OR REPLACE INTO artifacts
                    (scope_id, step_id, attempt, name, type, body, meta_json, git_tree_sha, producer_session, created_ts)
                VALUES (?, 0, 1, ?, 'scope_digest', ?, '{}', '', ?, ?)
                """,
                (target_scope, f"scope_digest:{scope_id}", digest, scope.get("owner_session") or scope_id, time.time()),
            )
            conn.commit()
        notify_owner_or_wake(
            conn,
            str(scope.get("root_swarm_id") or scope_id),
            str(target_scope),
            str(scope.get("owner_session") or ""),
            f"[swarm-notice scope={scope_id} kind=scope_ready] [Scope Ready] {digest}",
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
