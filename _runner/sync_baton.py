"""Synchronous in-tool baton (v0.30 Wave 30.1A).

``hive_scope(action='launch', wait=True)`` blocks inside the tool call and drives the
scope DAG until it reaches a terminal state (closed / terminal freeze), needs a human
(awaiting_human), is paused/wrapped, times out, or errors.

The wait is **event driven**: every waiter blocks on a per-scope
``threading.Condition``. Owned completion paths (``outer_loop.on_step_completed``,
``wake_steer`` wake/notify paths, ``cancel_steer`` cancel paths, scope suspend/resume
and close actions, plus :func:`notify_scope_state_changed` for out-of-file call sites)
signal the condition, so downstream steps, verifier dispatch/join, retries and the
verified close are advanced in-process with no busy-poll and no 1s idle sleep loop.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("hermes_swarm.sync_baton")

try:  # package relative (the normal plugin + _kit load path)
    from .verify_contracts import PrecomputedVerifyBundle, SyncLaunchOptions
except Exception:  # pragma: no cover - defensive fallback for odd loaders
    try:
        from _runner.verify_contracts import PrecomputedVerifyBundle, SyncLaunchOptions
    except Exception:  # pragma: no cover

        class SyncLaunchOptions:  # type: ignore[no-redef]
            def __init__(self, wait: bool = True, timeout_s: float = 0.0, break_on_human_escalation: bool = True):
                self.wait = wait
                self.timeout_s = timeout_s
                self.break_on_human_escalation = break_on_human_escalation

        class PrecomputedVerifyBundle:  # type: ignore[no-redef]
            pass


__all__ = [
    "SyncLaunchOptions",
    "PrecomputedVerifyBundle",
    "run_scope_until_settled_or_blocked",
    "notify_scope_state_changed",
    "notify_scope_park",
    "request_scope_park",
    "sync_wait_active",
    "active_sync_waits",
    "parallel_verify_state",
    "parallel_verify_spec_step_id",
    "reset_for_tests",
]

#: Lost-signal recovery / liveness tick. Every real state change signals the condition
#: immediately (sub-10ms wake); this timeout only bounds the wait when a completion path
#: outside this plugin's owned files changes state without signalling. It is not a poll
#: loop: the loop sleeps in ``Condition.wait`` and does not touch SQLite unless it wakes.
_SAFETY_WAKE_S = 5.0
#: In-RAM host interrupt check chunk (<= 0.5s) so clicking STOP exits sync_baton promptly
#: without waiting for Hermes's 3s abandon timeout and without polling SQLite.
_INTERRUPT_POLL_S = 0.5
# Wave 30.2 / v0.31 Cut 3: Hermes aborts an in-flight tool call at its host tool timeout (420 s
# observed in the lab TUI). Wait in bounded 360 s slices so we never get killed mid-baton; an
# internal slice cap returns status='continue_wait' (not alarming 'timeout') telling Primary to
# re-enter with hive_scope(action='resume', scope_id=..., wait=True) immediately.
_SYNC_WAIT_SLICE_S = 360.0
#: Default automatic retry cap for Tier-1 scopes (1 retry = 2 total attempts; 0 = unlimited).
TIER1_MAX_RETRIES = 1
_TIER1_NAMES = frozenset({"1", "T1", "TIER1", "A", "B"})
_TIER1_FLAT_TOPOLOGIES = frozenset({"sequential", "pipeline", "builder-verifier", "single"})

_PARK_REASONS = frozenset({"pause", "wrap", "park", "stop", "interrupt", "ctrl_c", "detach"})
_TERMINAL_STEP = frozenset({"done", "skipped", "cancelled", "canceled", "archived"})
_LIVE_MEMBER_STATES = frozenset({"active", "spawning", "starting", "running", "working"})
_NOT_LIVE_MEMBER_STATES = frozenset({"waiting", "retired", "error", "dormant", "idle", "sleeping", "standby"})


class _ScopeSignal:
    __slots__ = ("cond", "rev")

    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.rev = 0


# ── lazy module lookups (no circular imports, tolerate bare/package load modes) ──


def _state_module() -> Any:
    try:
        from . import state as _st

        return _st
    except Exception:
        pass
    target = (Path(__file__).resolve().parent / "state.py").resolve()
    for mod in list(sys.modules.values()):
        if mod is None:
            continue
        mfile = getattr(mod, "__file__", None)
        if not mfile or os.path.basename(str(mfile)) != "state.py":
            continue
        try:
            if Path(mfile).resolve() == target:
                return mod
        except Exception:
            continue
    try:
        return importlib.import_module("_runner.state")
    except Exception:
        return None


_RUNNER_STATE_MOD = _state_module()
_RUNNER_STATE = getattr(_RUNNER_STATE_MOD, "STATE", None) if _RUNNER_STATE_MOD is not None else None
if _RUNNER_STATE is not None:
    _REG_LOCK = _RUNNER_STATE.sync_reg_lock
    _SIGNALS: dict[str, _ScopeSignal] = _RUNNER_STATE.sync_signals
    _PARK_REQUESTS: dict[str, str] = _RUNNER_STATE.sync_park_requests
    _ACTIVE_WAITS: dict[str, int] = _RUNNER_STATE.sync_active_waits
    #: Count of in-flight ``on_step_completed`` calls per scope (guards premature verdicts).
    _OUTER_ACTIVE: dict[str, int] = _RUNNER_STATE.sync_outer_active
    #: Pod B seam state recorded at launch (lazy module; absent during parallel builds).
    _PV_STATE: dict[str, dict[str, Any]] = _RUNNER_STATE.sync_pv_state
else:  # pragma: no cover - defensive fallback if state module absent
    _REG_LOCK = threading.RLock()
    _SIGNALS = {}
    _PARK_REQUESTS = {}
    _ACTIVE_WAITS = {}
    _OUTER_ACTIVE = {}
    _PV_STATE = {}


def _bus_module() -> Any:
    st = _state_module()
    return getattr(st, "_bus", None) if st is not None else None


def _outer_module() -> Any:
    try:
        from . import outer_loop as _ol

        return _ol
    except Exception:
        pass
    try:
        return importlib.import_module("_runner.outer_loop")
    except Exception:
        return None


def _wake_steer_module() -> Any:
    try:
        from . import wake_steer as _ws

        return _ws
    except Exception:
        pass
    try:
        return importlib.import_module("_runner.wake_steer")
    except Exception:
        return None


def _parallel_verify_module() -> Any:
    """Lazy Pod B seam module (``_runner/parallel_verify.py``); ``None`` when absent."""
    if __package__:
        try:
            return importlib.import_module(".parallel_verify", __package__)
        except Exception:
            pass
    try:
        return importlib.import_module("_runner.parallel_verify")
    except Exception:
        return None


def _lifecycle_module() -> Any:
    """Lazy ``_hooks.lifecycle`` lookup for STOP fence coordination (fail-safe)."""
    root = (__package__ or "").rpartition(".")[0]
    for dotted in ([f"{root}._hooks.lifecycle"] if root else []) + ["_hooks.lifecycle"]:
        mod = sys.modules.get(dotted)
        if mod is not None:
            return mod
    for name, loaded in list(sys.modules.items()):
        if name.endswith("._hooks.lifecycle") and loaded is not None:
            return loaded
    for dotted in ([f"{root}._hooks.lifecycle"] if root else []) + ["_hooks.lifecycle"]:
        try:
            return importlib.import_module(dotted)
        except Exception:
            continue
    return None


def _hooks_activity_module() -> Any:
    """Lazy ``_hooks.activity`` lookup for compact live progress telemetry (fail-safe)."""
    root = (__package__ or "").rpartition(".")[0]
    for dotted in ([f"{root}._hooks.activity"] if root else []) + ["_hooks.activity"]:
        mod = sys.modules.get(dotted)
        if mod is not None:
            return mod
    for name, loaded in list(sys.modules.items()):
        if name.endswith("._hooks.activity") and loaded is not None:
            return loaded
    return None


def _hooks_state_module() -> Any:
    """Lazy ``_hooks.state`` lookup for ``LIVE_TELEMETRY`` counters (fail-safe)."""
    root = (__package__ or "").rpartition(".")[0]
    for dotted in ([f"{root}._hooks.state"] if root else []) + ["_hooks.state"]:
        mod = sys.modules.get(dotted)
        if mod is not None:
            return mod
    for name, loaded in list(sys.modules.items()):
        if name.endswith("._hooks.state") and loaded is not None:
            return loaded
    return None


def _is_host_interrupted() -> bool:
    """Poll Hermes host ``tools.context.is_interrupted()`` with fail-safe ``False`` fallback."""
    tc = sys.modules.get("tools.context")
    if tc is None:
        try:
            tc = importlib.import_module("tools.context")
        except Exception:
            tc = None
    fn = getattr(tc, "is_interrupted", None) if tc is not None else None
    if callable(fn):
        try:
            return bool(fn())
        except Exception:
            return False
    return False


def _halt_owner_on_interrupt(
    conn: Any,
    scope: dict[str, Any] | None,
    scope_id: str,
    *,
    reason: str = "explicit_stop",
) -> list[str]:
    """Trigger the clean STOP fence for the scope's owner session (fail-safe)."""
    owner_sid = str((scope or {}).get("owner_session") or "").strip()
    lc = _lifecycle_module()
    halted: list[str] = []
    if lc is not None:
        halt_fn = getattr(lc, "halt_owner_scopes_on_user_stop", None)
        if callable(halt_fn) and owner_sid:
            try:
                res = halt_fn(owner_sid, reason=reason)
                if isinstance(res, list):
                    halted = [str(x) for x in res if x]
            except Exception as exc:
                logger.debug("halt_owner_scopes_on_user_stop skipped (%s): %s", scope_id, exc)
        if scope_id and scope_id not in halted:
            mark_fn = getattr(lc, "mark_scope_user_stopped", None)
            if callable(mark_fn):
                with contextlib.suppress(Exception):
                    mark_fn(scope_id)
    return halted


def _json_loads(raw: Any, default: Any = None) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if raw in (None, ""):
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _clip(text: Any, limit: int = 400) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: max(0, limit - 1)] + "…"


# ── signal registry ─────────────────────────────────────────────────────────


def _signal_for(scope_id: str) -> _ScopeSignal:
    sid = str(scope_id or "").strip()
    with _REG_LOCK:
        sig = _SIGNALS.get(sid)
        if sig is None:
            sig = _ScopeSignal()
            _SIGNALS[sid] = sig
        return sig


def notify_scope_state_changed(scope_id: str = "", *, reason: str = "") -> int:
    """Wake every sync waiter for *scope_id* (or all scopes when empty).

    ``reason`` in the park set (``pause``/``wrap``/``cancel``/``interrupt`` …) also parks
    the scope's active wait so the waiter returns ``status='paused'`` on the next pass.
    Safe to call from any thread; never raises.
    """
    try:
        sid = str(scope_id or "").strip()
        why = str(reason or "").strip().lower()
        with _REG_LOCK:
            if sid and why in _PARK_REASONS:
                _PARK_REQUESTS[sid] = why
            if sid:
                sigs = [_SIGNALS[sid]] if sid in _SIGNALS else []
            else:
                sigs = list(_SIGNALS.values())
        for sig in sigs:
            with sig.cond:
                sig.rev += 1
                sig.cond.notify_all()
        return len(sigs)
    except Exception:
        return 0


def notify_scope_park(scope_id: str, reason: str = "wrap") -> bool:
    """Request a clean pause/wrap for *scope_id* and wake its waiter immediately."""
    sid = str(scope_id or "").strip()
    if not sid:
        return False
    why = str(reason or "wrap").strip().lower() or "wrap"
    if why not in _PARK_REASONS:
        why = "wrap"
    with _REG_LOCK:
        _PARK_REQUESTS[sid] = why
    notify_scope_state_changed(sid, reason=why)
    return True


request_scope_park = notify_scope_park


def _park_request_for(scope_id: str) -> str:
    with _REG_LOCK:
        return str(_PARK_REQUESTS.get(str(scope_id or ""), "") or "")


def _pop_park_request(scope_id: str) -> str:
    with _REG_LOCK:
        return str(_PARK_REQUESTS.pop(str(scope_id or ""), "") or "")


def active_sync_waits() -> list[str]:
    """Scope ids with a synchronous wait=True launch currently blocked in this process."""
    with _REG_LOCK:
        return sorted(sid for sid, n in _ACTIVE_WAITS.items() if int(n or 0) > 0)


def sync_wait_active(scope_id: str = "") -> bool:
    """True when a sync wait is in flight (for *scope_id* or any scope)."""
    sid = str(scope_id or "").strip()
    with _REG_LOCK:
        if sid:
            return int(_ACTIVE_WAITS.get(sid, 0) or 0) > 0
        return any(int(n or 0) > 0 for n in _ACTIVE_WAITS.values())


def begin_outer_step(scope_id: str) -> None:
    """Mark an ``on_step_completed`` transition in flight for *scope_id*."""
    sid = str(scope_id or "").strip()
    if not sid:
        return
    with _REG_LOCK:
        _OUTER_ACTIVE[sid] = int(_OUTER_ACTIVE.get(sid, 0) or 0) + 1


def end_outer_step(scope_id: str) -> None:
    """Mark the transition finished and wake waiters once the last one drains."""
    sid = str(scope_id or "").strip()
    if not sid:
        return
    with _REG_LOCK:
        n = int(_OUTER_ACTIVE.get(sid, 0) or 0) - 1
        if n > 0:
            _OUTER_ACTIVE[sid] = n
        else:
            _OUTER_ACTIVE.pop(sid, None)
    notify_scope_state_changed(sid, reason="step_completed")


def outer_step_active(scope_id: str) -> bool:
    with _REG_LOCK:
        return int(_OUTER_ACTIVE.get(str(scope_id or ""), 0) or 0) > 0


def parallel_verify_state(scope_id: str) -> dict[str, Any]:
    """Snapshot of the Pod B parallel-verify plan recorded for *scope_id*."""
    with _REG_LOCK:
        st = _PV_STATE.get(str(scope_id or ""))
        return dict(st) if isinstance(st, dict) else {}


def parallel_verify_spec_step_id(conn: Any, scope_id: str) -> int:
    """Resolve the ``@spec_test_author`` step id for *scope_id* (0 when absent)."""
    sid = str(scope_id or "").strip()
    st = parallel_verify_state(sid)
    for key in ("spec_step_id", "spec_tester_step_id"):
        with contextlib.suppress(Exception):
            val = int(st.get(key) or 0)
            if val > 0:
                return val
    plan = st.get("plan")
    with contextlib.suppress(Exception):
        val = int(getattr(plan, "spec_tester_step_id", 0) or 0)
        if val > 0:
            return val
    if conn is None or not sid:
        return 0
    try:
        row = conn.execute(
            "SELECT step_id FROM steps WHERE scope_id = ? AND ("
            " LOWER(COALESCE(role_profile, '')) IN ('spec_test_author', 'spec-tester', 'spec_tester')"
            " OR LOWER(COALESCE(lane_key, '')) LIKE '%spec_test%'"
            " OR LOWER(COALESCE(name, '')) LIKE '%spec%test%'"
            ") ORDER BY step_id ASC LIMIT 1",
            (sid,),
        ).fetchone()
        return int(row[0] or 0) if row is not None else 0
    except Exception:
        return 0


def reset_for_tests() -> None:
    """Drop all sync-wait registry state (test isolation helper)."""
    if _RUNNER_STATE is not None and hasattr(_RUNNER_STATE, "reset_sync_state"):
        _RUNNER_STATE.reset_sync_state()
        return
    with _REG_LOCK:
        _SIGNALS.clear()
        _PARK_REQUESTS.clear()
        _ACTIVE_WAITS.clear()
        _OUTER_ACTIVE.clear()
        _PV_STATE.clear()


# ── DB read helpers ─────────────────────────────────────────────────────────


def _scope_get(conn: Any, scope_id: str) -> dict[str, Any] | None:
    bus = _bus_module()
    if bus is not None:
        with contextlib.suppress(Exception):
            row = bus.scope_get(conn, scope_id)
            if isinstance(row, dict):
                return row
    try:
        row = conn.execute("SELECT * FROM scopes WHERE scope_id = ?", (scope_id,)).fetchone()
        return dict(row) if row is not None else None
    except Exception:
        return None


def _steps_for(conn: Any, scope_id: str) -> list[dict[str, Any]]:
    try:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM steps WHERE scope_id = ? ORDER BY step_id ASC", (scope_id,)
            ).fetchall()
        ]
    except Exception:
        return []


def _members_for(conn: Any, scope_id: str) -> list[dict[str, Any]]:
    try:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM roster WHERE scope_id = ? ORDER BY started_ts ASC", (scope_id,)
            ).fetchall()
        ]
    except Exception:
        return []


def _is_suspended(conn: Any, scope: dict[str, Any], scope_id: str) -> bool:
    outer = _outer_module()
    fn = getattr(outer, "_scope_suspended", None) if outer is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            return bool(fn(conn, scope, scope_id))
    if str(scope.get("state") or "").strip().lower() == "suspended":
        return True
    lp = _json_loads(scope.get("loop_spec_json"), {})
    return bool(isinstance(lp, dict) and lp.get("suspended"))


def _paused_step_ids(conn: Any, scope_id: str) -> list[int]:
    bus = _bus_module()
    fn = getattr(bus, "paused_step_ids", None) if bus is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            return [int(x) for x in (fn(conn, scope_id) or [])]
    return []


def _latest_receipt_artifact(conn: Any, scope_id: str) -> dict[str, Any]:
    try:
        row = conn.execute(
            "SELECT id, body, meta_json FROM artifacts WHERE scope_id = ? AND name = 'completion-receipt.json' "
            "ORDER BY id DESC LIMIT 1",
            (scope_id,),
        ).fetchone()
    except Exception:
        row = None
    if row is None:
        return {}
    body = _json_loads(row["body"], {})
    meta = _json_loads(row["meta_json"], {})
    receipt = dict(body) if isinstance(body, dict) else {}
    if isinstance(meta, dict):
        for key in ("verified", "base_sha", "landed_sha"):
            if key in meta and key not in receipt:
                receipt[key] = meta.get(key)
        if "verified" in meta:
            # meta.verified is authoritative when the body predates the field
            if not receipt.get("verified") and meta.get("verified"):
                receipt["verified"] = True
    if receipt:
        with contextlib.suppress(Exception):
            receipt.setdefault("receipt_artifact_id", int(row["id"] or 0))
    return receipt


def _fallback_receipt(conn: Any, scope: dict[str, Any], scope_id: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
    va = _json_loads(scope.get("vision_anchor_json"), {})
    goal = str((va or {}).get("goal") or "") if isinstance(va, dict) else ""
    return {
        "v": 1,
        "scope_id": scope_id,
        "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
        "goal": _clip(goal, 400),
        "state": str(scope.get("state") or "closed"),
        "closed_by": str(scope.get("closed_by") or ""),
        "verified": False,
        "summary": _clip(scope.get("summary") or "", 1200),
        "steps": [
            {
                "step_id": int(s.get("step_id") or 0),
                "name": str(s.get("lane_key") or s.get("name") or ""),
                "role": str(s.get("role_profile") or ""),
                "status": str(s.get("status") or ""),
                "attempt": int(s.get("attempt") or 1),
            }
            for s in steps
        ],
        "integration": {},
        "created_ts": time.time(),
        "baton_engine": True,
    }


def _scope_verified(conn: Any, scope: dict[str, Any], receipt: dict[str, Any], scope_id: str) -> bool:
    if bool((receipt or {}).get("verified")):
        return True
    ver_block = (receipt or {}).get("verification")
    if isinstance(ver_block, dict) and bool(ver_block.get("verified")):
        return True
    bus = _bus_module()
    fn = getattr(bus, "scope_verification_summary", None) if bus is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            vs = fn(conn, scope_id) or {}
            if bool(vs.get("has_judge_pass")) or bool(vs.get("has_converged_review")):
                return True
    if str(scope.get("closed_by") or "").strip().lower() in ("verifier", "verified"):
        return True
    with contextlib.suppress(Exception):
        cap = getattr(bus, "scope_close_capsule", None) if bus is not None else None
        if callable(cap):
            c = cap(conn, scope_id) or {}
            if isinstance(c, dict) and c.get("verified"):
                return True
    return False


def _collect_changed_files(conn: Any, scope_id: str, receipt: dict[str, Any], steps: list[dict[str, Any]]) -> list[str]:
    found: set[str] = set()
    git_info = receipt.get("git") if isinstance(receipt, dict) else None
    files = git_info.get("files") if isinstance(git_info, dict) else None
    for entry in files or []:
        if isinstance(entry, dict):
            p = str(entry.get("path") or entry.get("file") or "").strip()
        else:
            p = str(entry or "").strip()
        if p:
            found.add(p)
    for entry in (receipt.get("changed_files") or []) if isinstance(receipt, dict) else []:
        if isinstance(entry, dict):
            p = str(entry.get("path") or entry.get("file") or "").strip()
        else:
            p = str(entry or "").strip()
        if p:
            found.add(p)
    try:
        for r in conn.execute(
            "SELECT meta_json FROM artifacts WHERE scope_id = ? AND type = 'delta' ORDER BY id ASC", (scope_id,)
        ).fetchall():
            meta = _json_loads(r["meta_json"], {})
            if isinstance(meta, dict):
                for key in ("files_changed", "files", "changed_files"):
                    raw = meta.get(key)
                    if isinstance(raw, list):
                        for item in raw:
                            p = str(item.get("path") if isinstance(item, dict) else item or "").strip()
                            if p:
                                found.add(p)
    except Exception:
        pass
    for st in steps:
        pkt = _json_loads(st.get("work_packet_json"), {})
        if isinstance(pkt, dict):
            for key in ("files_changed", "files", "changed_files"):
                raw = pkt.get(key)
                if isinstance(raw, list):
                    for item in raw:
                        p = str(item.get("path") if isinstance(item, dict) else item or "").strip()
                        if p:
                            found.add(p)
    return sorted(found)


def _check_summary(conn: Any, scope_id: str, receipt: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    try:
        rows = conn.execute(
            "SELECT step_id, attempt, meta_json, body FROM artifacts WHERE scope_id = ? AND type = 'evidence' "
            "ORDER BY id ASC",
            (scope_id,),
        ).fetchall()
    except Exception:
        rows = []
    for r in rows:
        meta = _json_loads(r["meta_json"], {})
        if not isinstance(meta, dict):
            meta = {}
        rc = meta.get("returncode")
        try:
            rc_int = int(rc) if rc is not None else -1
        except Exception:
            rc_int = -1
        checks.append(
            {
                "command": str(meta.get("command") or ""),
                "returncode": rc_int,
                "ok": rc_int == 0,
                "step_id": int(r["step_id"] or 0),
                "attempt": int(r["attempt"] or 1),
            }
        )
    if not checks and isinstance(receipt, dict):
        raw_checks = receipt.get("checks")
        if isinstance(raw_checks, list):
            for c in raw_checks:
                if not isinstance(c, dict):
                    continue
                rc = c.get("returncode", c.get("rc", 0 if c.get("ok") else 1))
                try:
                    rc_int = int(rc)
                except Exception:
                    rc_int = 1 if not c.get("ok") else 0
                checks.append(
                    {
                        "command": str(c.get("command") or c.get("cmd") or ""),
                        "returncode": rc_int,
                        "ok": rc_int == 0,
                    }
                )
    passed = sum(1 for c in checks if c.get("ok"))
    return {
        "total": len(checks),
        "passed": passed,
        "failed": len(checks) - passed,
        "checks": checks[:50],
    }


def _diff_stat(receipt: dict[str, Any]) -> str:
    if not isinstance(receipt, dict):
        return ""
    direct = str(receipt.get("diff_stat") or "").strip()
    if direct:
        return direct
    git_info = receipt.get("git")
    files = git_info.get("files") if isinstance(git_info, dict) else None
    if not isinstance(files, list) or not files:
        return ""
    added = 0
    deleted = 0
    counted = 0
    for f in files:
        if isinstance(f, dict):
            with contextlib.suppress(Exception):
                if "added" in f or "deleted" in f:
                    added += int(f.get("added") or 0)
                    deleted += int(f.get("deleted") or 0)
                    counted += 1
    n = len(files)
    if counted:
        return f"{n} file(s) changed, {added} insertions(+), {deleted} deletions(-)"
    return f"{n} file(s) changed"


def _needs_you_items(conn: Any, scope: dict[str, Any]) -> list[dict[str, Any]]:
    root = str(scope.get("root_swarm_id") or scope.get("scope_id") or "")
    if not root:
        return []
    items: list[dict[str, Any]] = []
    try:
        esc_rows = conn.execute(
            "SELECT m.id, m.board_seq, m.scope_id, m.sender_session, m.body "
            "FROM messages m JOIN scopes s ON s.scope_id = m.scope_id "
            "WHERE s.root_swarm_id = ? AND m.kind = 'need_decision' AND m.resolved_ts IS NULL "
            "  AND lower(COALESCE(m.audience, '')) = 'human' "
            "  AND COALESCE(s.state, 'open') NOT IN ('closed', 'cancelled', 'retired') "
            "ORDER BY m.id DESC LIMIT 10",
            (root,),
        ).fetchall()
    except Exception:
        esc_rows = []
    for r in esc_rows:
        items.append(
            {
                "kind": "escalation",
                "level": 4,
                "audience": "human",
                "id": int(r["board_seq"] or 0) or int(r["id"] or 0),
                "db_id": int(r["id"] or 0),
                "scope_id": str(r["scope_id"] or ""),
                "sender": str(r["sender_session"] or "")[-8:],
                "summary": _clip(r["body"] or "", 400),
            }
        )
    try:
        appr_rows = conn.execute(
            "SELECT a.id, a.scope_id, a.tool_name, a.reason, a.status "
            "FROM pending_external_actions a JOIN scopes s ON s.scope_id = a.scope_id "
            "WHERE s.root_swarm_id = ? AND a.status = 'pending' "
            "  AND COALESCE(s.state, 'open') NOT IN ('closed', 'cancelled', 'retired') "
            "ORDER BY a.id DESC LIMIT 10",
            (root,),
        ).fetchall()
    except Exception:
        appr_rows = []
    for r in appr_rows:
        items.append(
            {
                "kind": "approval",
                "tier": 3,
                "id": int(r["id"] or 0),
                "scope_id": str(r["scope_id"] or ""),
                "tool_name": str(r["tool_name"] or ""),
                "reason": _clip(r["reason"] or "", 200),
                "status": str(r["status"] or "pending"),
            }
        )
    return items


# ── step/DAG evaluation helpers ─────────────────────────────────────────────


def _step_status(step: dict[str, Any]) -> str:
    return str(step.get("status") or "pending").strip().lower()


def _step_open(step: dict[str, Any]) -> bool:
    if _step_status(step) in _TERMINAL_STEP:
        return False
    pkt = _json_loads(step.get("work_packet_json"), {})
    if isinstance(pkt, dict) and pkt.get("superseded_by"):
        return False
    return True


def _step_escalation(step: dict[str, Any]) -> dict[str, Any]:
    esc = _json_loads(step.get("escalation_json"), {})
    return esc if isinstance(esc, dict) else {}


def _step_has_open_escalation(step: dict[str, Any]) -> bool:
    esc = _step_escalation(step)
    return bool(esc) and str(esc.get("state") or "open") == "open"


def _step_frozen(step: dict[str, Any]) -> bool:
    esc = _step_escalation(step)
    return bool(esc) and bool(esc.get("frozen")) and str(esc.get("state") or "open") == "open"


def _step_dep_ids(step: dict[str, Any]) -> list[int]:
    raw = _json_loads(step.get("depends_on_json"), [])
    out: list[int] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, int) and not isinstance(item, bool):
                out.append(item)
            elif isinstance(item, dict):
                v = item.get("step_id") or item.get("id")
                with contextlib.suppress(Exception):
                    if v is not None:
                        out.append(int(v))
            elif str(item).isdigit():
                out.append(int(str(item)))
    elif isinstance(raw, dict):
        for key in ("all", "deps", "step_ids"):
            seq = raw.get(key)
            if isinstance(seq, list):
                for item in seq:
                    with contextlib.suppress(Exception):
                        out.append(int(item))
    return out


def _has_progress_path(
    conn: Any,
    scope_id: str,
    steps: list[dict[str, Any]],
    members: list[dict[str, Any]],
) -> bool:
    """True when at least one lane can still make progress without human input."""
    live_members = False
    member_states: dict[str, str] = {}
    for m in members:
        mst = str(m.get("state") or "").strip().lower()
        for key in ("child_session", "tip_session_id"):
            cs = str(m.get(key) or "").strip()
            if cs:
                member_states[cs] = mst
        if mst in _LIVE_MEMBER_STATES:
            live_members = True
    if live_members:
        return True
    for st in steps:
        status = _step_status(st)
        if status in _TERMINAL_STEP:
            continue
        if _step_frozen(st):
            continue
        if status in ("failed", "blocked"):
            continue
        if status == "waiting" and _step_has_open_escalation(st):
            continue
        cs = str(st.get("child_session") or "").strip()
        if status in ("active", "waiting"):
            if cs:
                mst = member_states.get(cs)
                if mst is None or mst not in _NOT_LIVE_MEMBER_STATES:
                    return True
            elif status == "active":
                return True
    return False


def _prepare_planned_verifier_bundle(
    ctx: Any,
    conn: Any,
    scope: dict[str, Any],
    scope_id: str,
    st: dict[str, Any],
    steps: list[dict[str, Any]],
) -> None:
    """Wave 30.1B/30.1C seam: attach a deterministic PrecomputedVerifyBundle to a planned verifier.

    A verifier step authored by Primary's explicit ``steps=[...]`` carries no
    ``verify_of_step`` metadata and no bundle; without this, its judge packet is blind and
    forces a long discovery loop. Fail-safe: never raises and never blocks dispatch.
    """
    role = str(st.get("role_profile") or "").strip().lower()
    if role not in ("verifier", "auditor", "breaker", "critic"):
        return
    sid_i = int(st.get("step_id") or 0)
    if sid_i <= 0:
        return
    pkt = _json_loads(st.get("work_packet_json"), {})
    if not isinstance(pkt, dict) or pkt.get("precomputed_verify_bundle"):
        return
    pv = _parallel_verify_module()
    if pv is None:
        return
    deps = _step_dep_ids(st)
    target_id = int(pkt.get("verify_of_step") or pkt.get("target_step_id") or 0)
    if target_id <= 0:
        by_id = {int(s.get("step_id") or 0): s for s in steps}
        writers = [
            d for d in deps
            if str((by_id.get(d) or {}).get("role_profile") or "").strip().lower()
            not in ("verifier", "critic", "breaker", "auditor", "coordinator", "lead")
        ]
        target_id = int(writers[0]) if writers else (int(deps[0]) if len(deps) == 1 else 0)
        writer_targets = [int(w) for w in writers] if len(writers) > 1 else []
    else:
        writer_targets = []
    if target_id <= 0:
        return
    target = next((s for s in steps if int(s.get("step_id") or 0) == target_id), None)
    if not target:
        return
    fn = getattr(pv, "precompute_verify_bundle", None)
    to_fields = getattr(pv, "bundle_to_packet_fields", None)
    if not callable(fn) or not callable(to_fields):
        return
    try:
        builder_rows = (
            [s for s in steps if int(s.get("step_id") or 0) in set(writer_targets)]
            if writer_targets
            else None
        )
        bundle = fn(conn, scope, scope_id, target, builders=builder_rows)
        fields = to_fields(bundle)
    except Exception:
        return
    if not isinstance(fields, dict) or not fields:
        return
    packet = _json_loads(target.get("work_packet_json"), {})
    if not isinstance(packet, dict):
        packet = {}
    patch = {
        "verify_of_step": int(target_id),
        "target_step_id": int(target_id),
        "verify_of_attempt": max(1, int(target.get("attempt") or 1)),
        "coder_session": str(target.get("child_session") or ""),
        "precomputed_verify_bundle": fields,
    }
    outer = _outer_module()
    upd = getattr(outer, "_update_step_packet", None) if outer is not None else None
    if callable(upd):
        try:
            upd(conn, scope_id, sid_i, patch)
        except Exception:
            pass


def effective_tier1_max_retries(scope: dict[str, Any] | None, *, configured: int | None = None) -> int:
    """Return the effective retry cap for a Tier-1 scope (default ``1``; ``0`` = unlimited)."""
    if configured is not None:
        with contextlib.suppress(TypeError, ValueError):
            return max(0, int(configured))
    lp = _json_loads((scope or {}).get("loop_spec_json"), {})
    if isinstance(lp, dict) and "max_retries" in lp and lp.get("max_retries") is not None:
        with contextlib.suppress(TypeError, ValueError):
            return max(0, int(lp.get("max_retries")))
    return TIER1_MAX_RETRIES


def _is_tier1_scope(scope: dict[str, Any] | None, members: list[dict[str, Any]] | None = None) -> bool:
    if not isinstance(scope, dict):
        return False
    for m in members or ():
        prof = str(m.get("role_profile") or "").strip().lower()
        mst = str(m.get("state") or "").strip().lower()
        if prof in ("coordinator", "lead") and mst != "retired":
            return False
    lp = _json_loads(scope.get("loop_spec_json"), {})
    if isinstance(lp, dict):
        if lp.get("needs_coordinator"):
            return False
        adm = lp.get("admission")
        if isinstance(adm, dict):
            adm_tier = str(adm.get("tier") or "").strip().lower()
            if adm_tier in ("tier_1", "tier1", "t1", "1"):
                return True
            if adm_tier in ("tier_2", "tier2", "t2", "2", "tier_3", "tier3", "t3", "3"):
                return False
        topo = str(lp.get("topology") or "").strip().lower()
        if topo in _TIER1_FLAT_TOPOLOGIES:
            return True
    tier = str(scope.get("tier") or "B").strip().upper()
    return tier in _TIER1_NAMES


def _concise_failing_evidence(conn: Any, scope_id: str, steps: list[dict[str, Any]]) -> str:
    """Compact failing evidence summary for retry-capped Tier-1 stops."""
    parts: list[str] = []
    if conn is not None and scope_id:
        with contextlib.suppress(Exception):
            rows = conn.execute(
                "SELECT step_id, attempt, type, meta_json, body FROM artifacts "
                "WHERE scope_id = ? AND type IN ('evidence', 'verdict') "
                "ORDER BY id DESC LIMIT 4",
                (scope_id,),
            ).fetchall()
            for r in rows or []:
                meta = _json_loads(r["meta_json"], {})
                if not isinstance(meta, dict):
                    meta = {}
                rc = meta.get("returncode")
                verdict = str(meta.get("verdict") or meta.get("outcome") or "").strip().lower()
                is_fail = False
                if rc is not None:
                    with contextlib.suppress(TypeError, ValueError):
                        is_fail = int(rc) != 0
                if verdict in ("fail", "failed", "reject", "rejected", "blocked", "needs_fix"):
                    is_fail = True
                if is_fail:
                    snippet = _clip(r["body"] or meta.get("reason") or meta.get("command") or "", 200)
                    tag = f"step {int(r['step_id'] or 0)} att {int(r['attempt'] or 1)} {r['type']}"
                    parts.append(f"{tag}: {snippet}" if snippet else tag)
    if not parts:
        for st in steps:
            esc = _step_escalation(st)
            q = _clip(esc.get("question") or esc.get("reason") or "", 200)
            if q:
                parts.append(f"{str(st.get('lane_key') or st.get('name') or 'step')}: {q}")
    return "; ".join(parts[:3])


def _drive_ready_pending(
    ctx: Any,
    conn: Any,
    scope: dict[str, Any],
    scope_id: str,
    steps: list[dict[str, Any]],
    *,
    members: list[dict[str, Any]] | None = None,
) -> list[int]:
    """Spawn pending steps whose dependencies are satisfied (defensive fallback driver)."""
    if str(scope.get("state") or "") != "open" or scope.get("closed_ts"):
        return []
    outer = _outer_module()
    spawn_auto_fn = getattr(outer, "_spawn_step_with_auto_retire", None) if outer is not None else None
    spawn_fn = getattr(outer, "spawn_step", None) if outer is not None else None
    if not (callable(spawn_auto_fn) or callable(spawn_fn)) or ctx is None:
        return []
    tier1 = _is_tier1_scope(scope, members)
    max_retries = effective_tier1_max_retries(scope) if tier1 else 0
    status_by_id = {int(s.get("step_id") or 0): _step_status(s) for s in steps}
    dispatched: list[int] = []
    for st in steps:
        if _step_status(st) != "pending":
            continue
        if tier1 and max_retries > 0 and int(st.get("attempt") or 1) > (max_retries + 1):
            continue
        if str(st.get("child_session") or "").strip():
            continue
        if _step_frozen(st):
            continue
        deps = _step_dep_ids(st)
        if deps and not all(status_by_id.get(int(d)) in ("done", "skipped", "cancelled", "canceled") for d in deps):
            continue
        sid_i = int(st.get("step_id") or 0)
        if sid_i <= 0:
            continue
        _prepare_planned_verifier_bundle(ctx, conn, scope, scope_id, st, steps)
        try:
            if callable(spawn_auto_fn):
                res = spawn_auto_fn(ctx, conn, scope_id, sid_i)
            else:
                res = spawn_fn(ctx, conn, scope_id, sid_i)
        except Exception as exc:
            res = {"ok": False, "error": str(exc)}
        if isinstance(res, dict) and res.get("ok") is not False:
            dispatched.append(sid_i)
    return dispatched


def _maybe_coordinator_replan(
    ctx: Any,
    conn: Any,
    scope: dict[str, Any],
    scope_id: str,
    steps: list[dict[str, Any]],
    members: list[dict[str, Any]],
    state: dict[str, Any],
) -> bool:
    """Bounded @coordinator replan wake for exception-only level-2 blockers/conflicts."""
    coord = None
    for m in members:
        prof = str(m.get("role_profile") or "").strip().lower()
        mst = str(m.get("state") or "").strip().lower()
        if prof in ("coordinator", "lead") and mst != "retired":
            coord = m
            break
    if coord is None:
        return False
    if str(coord.get("state") or "").strip().lower() in _LIVE_MEMBER_STATES:
        return False
    max_replan = 2
    if _is_tier1_scope(scope, members):
        t1_retries = effective_tier1_max_retries(scope)
        if t1_retries > 0:
            max_replan = t1_retries
    if int(state.get("replan_wakes") or 0) >= max_replan:
        return False
    blocker_text = ""
    sig_parts: list[str] = []
    for st in steps:
        if not _step_open(st):
            continue
        esc = _step_escalation(st)
        if esc and str(esc.get("state") or "open") == "open":
            aud = str(esc.get("audience") or "").strip().lower()
            if aud in ("coordinator", "lead", "") and int(esc.get("level") or 0) <= 3:
                blocker_text = str(esc.get("question") or esc.get("reason") or "step frozen")
                sig_parts.append(f"esc:{int(st.get('step_id') or 0)}:{blocker_text}")
    if not blocker_text:
        try:
            rows = conn.execute(
                "SELECT id, kind, audience, body FROM messages WHERE scope_id = ? AND resolved_ts IS NULL "
                "AND kind IN ('blocker', 'need_decision') ORDER BY id DESC LIMIT 5",
                (scope_id,),
            ).fetchall()
        except Exception:
            rows = []
        for r in rows:
            aud = str(r["audience"] or "").strip().lower()
            if aud == "human":
                continue
            blocker_text = str(r["body"] or "")
            sig_parts.append(f"msg:{int(r['id'] or 0)}")
            break
    if not blocker_text:
        return False
    sig = "|".join(sorted(sig_parts))
    last_sig = str(state.get("last_replan_sig") or "")
    last_ts = float(state.get("last_replan_ts") or 0.0)
    if sig == last_sig and (time.monotonic() - last_ts) < 2.0:
        return False
    target = str(coord.get("child_session") or coord.get("tip_session_id") or "").strip()
    if not target:
        return True  # coordinator row exists without a session yet; let the loop wait
    ws = _wake_steer_module()
    wake_fn = getattr(ws, "notify_owner_or_wake", None) if ws is not None else None
    if not callable(wake_fn):
        return False
    state["replan_wakes"] = int(state.get("replan_wakes") or 0) + 1
    state["last_replan_sig"] = sig
    state["last_replan_ts"] = time.monotonic()
    with contextlib.suppress(Exception):
        wake_fn(
            conn,
            str(scope.get("root_swarm_id") or scope_id),
            scope_id,
            target,
            f"[sync_baton replan] Work stalled with no active lanes. Re-plan the remaining DAG "
            f"and continue: {_clip(blocker_text, 800)}",
            ctx=ctx,
            audience="coordinator",
            by_session="sync_baton",
            bypass_dedup=True,
        )
    return True


# ── payload builders ────────────────────────────────────────────────────────


def _sync_meta(state: dict[str, Any], elapsed_s: float) -> dict[str, Any]:
    return {
        "mode": "in_tool",
        "elapsed_s": round(max(0.0, elapsed_s), 3),
        "wake_count": int(state.get("wake_count") or 0),
        "resumption_idle_gap_s": 0.0,
        "drive_dispatches": int(state.get("drive_count") or 0),
    }


def _closed_payload(
    conn: Any,
    scope_id: str,
    scope: dict[str, Any],
    steps: list[dict[str, Any]],
    state: dict[str, Any],
    *,
    frozen: bool = False,
) -> dict[str, Any]:
    receipt = _latest_receipt_artifact(conn, scope_id) or _fallback_receipt(conn, scope, scope_id, steps)
    verified = bool(_scope_verified(conn, scope, receipt, scope_id)) and not frozen
    changed_files = _collect_changed_files(conn, scope_id, receipt, steps)
    check_summary = _check_summary(conn, scope_id, receipt)
    diff_stat = _diff_stat(receipt)
    elapsed = max(0.0, time.monotonic() - float(state.get("started_mono") or time.monotonic()))
    payload: dict[str, Any] = {
        "ok": True,
        "status": "closed",
        "scope_id": scope_id,
        "state": str(scope.get("state") or "closed"),
        "verified": verified,
        "closed_by": str(scope.get("closed_by") or receipt.get("closed_by") or ""),
        "completion_receipt": receipt,
        "changed_files": changed_files,
        "check_summary": check_summary,
        "diff_stat": diff_stat,
        "resumption_idle_gap_s": 0.0,
        "sync_wait": _sync_meta(state, elapsed),
    }
    if frozen:
        payload["frozen"] = True
        payload["reason"] = "terminal_freeze"
        payload["next"] = (
            "Scope ended in a terminal 2-fail freeze; inspect the frozen step escalation and "
            "retry or close with hive_scope(action='close', force=True)."
        )
    else:
        payload["next"] = (
            "Present the verified result to the user; no further hive_scope(status) polling is needed."
            if verified
            else "Scope closed. Present the result to the user."
        )
    return payload


def _awaiting_human_payload(
    conn: Any, scope_id: str, scope: dict[str, Any], items: list[dict[str, Any]], state: dict[str, Any]
) -> dict[str, Any]:
    elapsed = max(0.0, time.monotonic() - float(state.get("started_mono") or time.monotonic()))
    return {
        "ok": True,
        "status": "awaiting_human",
        "scope_id": scope_id,
        "state": str(scope.get("state") or "open"),
        "needs_you": list(items),
        "resumption_idle_gap_s": 0.0,
        "sync_wait": _sync_meta(state, elapsed),
        "next": "Ask the user, then call hive_scope(action='resume', wait=True)",
    }


def _paused_payload(
    conn: Any, scope_id: str, scope: dict[str, Any], *, reason: str, state: dict[str, Any]
) -> dict[str, Any]:
    elapsed = max(0.0, time.monotonic() - float(state.get("started_mono") or time.monotonic()))
    return {
        "ok": True,
        "status": "paused",
        "scope_id": scope_id,
        "state": str(scope.get("state") or "open"),
        "reason": str(reason or "pause"),
        "suspended": reason in ("pause", "park") and _is_suspended(conn, scope, scope_id),
        "paused_step_ids": _paused_step_ids(conn, scope_id),
        "resumption_idle_gap_s": 0.0,
        "sync_wait": _sync_meta(state, elapsed),
        "next": (
            "Relay any wrap-up summary, then call hive_scope(action='resume', wait=True) to continue."
            if reason == "wrap"
            else "Call hive_scope(action='resume', wait=True) (or /swarm resume) to continue."
        ),
    }


def _stopped_payload(
    conn: Any,
    scope_id: str,
    scope: dict[str, Any],
    *,
    reason: str,
    state: dict[str, Any],
    halted_scopes: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    elapsed = max(0.0, time.monotonic() - float(state.get("started_mono") or time.monotonic()))
    return {
        "ok": True,
        "status": "stopped",
        "stopped_by_user": True,
        "scope_id": scope_id,
        "state": str(scope.get("state") or "open"),
        "reason": str(reason or "explicit_stop"),
        "halted_scopes": list(halted_scopes) if halted_scopes else [scope_id],
        "resumption_idle_gap_s": 0.0,
        "sync_wait": _sync_meta(state, elapsed),
        "next": "Swarm stopped by user. Do not poll or resume automatically — wait for the user's next instruction.",
    }


def _live_progress_telemetry(conn: Any, scope_id: str) -> dict[str, Any]:
    """Compact live progress snapshot for ``continue_wait`` payloads (fail-safe)."""
    steps = _steps_for(conn, scope_id) if conn is not None else []
    members = _members_for(conn, scope_id) if conn is not None else []
    active_step: dict[str, Any] | None = None
    for preferred in ("active", "waiting", "pending"):
        for st in steps:
            if _step_status(st) == preferred:
                active_step = {
                    "step_id": int(st.get("step_id") or 0),
                    "name": str(st.get("lane_key") or st.get("name") or ""),
                    "role": str(st.get("role_profile") or ""),
                    "status": preferred,
                    "attempt": max(1, int(st.get("attempt") or 1)),
                }
                break
        if active_step is not None:
            break

    tool_calls = 0
    hs = _hooks_state_module()
    if hs is not None:
        with contextlib.suppress(Exception):
            lock = getattr(hs, "LIVE_TELEMETRY_LOCK", None)
            tmap = getattr(hs, "LIVE_TELEMETRY", None)
            if lock is not None and isinstance(tmap, dict):
                with lock:
                    for key, bucket in tmap.items():
                        if isinstance(key, tuple) and len(key) >= 1 and str(key[0]) == str(scope_id):
                            tool_calls += int((bucket or {}).get("tool_calls") or 0)
    if conn is not None:
        with contextlib.suppress(Exception):
            row = conn.execute(
                "SELECT COALESCE(SUM(tool_calls), 0) FROM member_snapshots WHERE scope_id = ?",
                (scope_id,),
            ).fetchone()
            snap_tc = int((row[0] if row is not None else 0) or 0)
            if snap_tc > tool_calls:
                tool_calls = snap_tc

    files_changed: list[str] = []
    if conn is not None:
        with contextlib.suppress(Exception):
            files_changed = _collect_changed_files(conn, scope_id, {}, steps)[:25]

    last_tool = ""
    best_ts = -1.0
    member_sids: set[str] = set()
    for m in members:
        for k in ("child_session", "tip_session_id"):
            v = str(m.get(k) or "").strip()
            if v:
                member_sids.add(v)
    act_mod = _hooks_activity_module()
    get_act = getattr(act_mod, "get_live_activity_map", None) if act_mod is not None else None
    if callable(get_act) and member_sids:
        with contextlib.suppress(Exception):
            amap = get_act() or {}
            for msid in member_sids:
                ent = amap.get(msid)
                if not isinstance(ent, dict):
                    continue
                tname = str(ent.get("tool") or "").strip()
                ts = float(ent.get("updated_ts") or ent.get("since_ts") or 0.0)
                if tname and ts >= best_ts:
                    best_ts = ts
                    last_tool = tname

    return {
        "active_step": active_step,
        "tool_calls": int(tool_calls),
        "files_changed": files_changed,
        "last_tool": last_tool,
    }


def _continue_wait_payload(
    conn: Any,
    scope_id: str,
    state: dict[str, Any],
    elapsed: float,
    *,
    slice_s: float,
) -> dict[str, Any]:
    progress = _live_progress_telemetry(conn, scope_id)
    return {
        "ok": True,
        "status": "continue_wait",
        "scope_id": scope_id,
        "slice_s": float(slice_s),
        "elapsed_s": round(max(0.0, elapsed), 3),
        "active_step": progress["active_step"],
        "tool_calls": progress["tool_calls"],
        "files_changed": progress["files_changed"],
        "last_tool": progress["last_tool"],
        "resumption_idle_gap_s": 0.0,
        "sync_wait": _sync_meta(state, elapsed),
        "next": f"Call hive_scope(action='resume', scope_id='{scope_id}', wait=True) immediately",
    }


def _timeout_payload(scope_id: str, options: Any, state: dict[str, Any], elapsed: float) -> dict[str, Any]:
    return {
        "ok": True,
        "status": "timeout",
        "scope_id": scope_id,
        "timeout_s": float(getattr(options, "timeout_s", 0.0) or 0.0),
        "elapsed_s": round(max(0.0, elapsed), 3),
        "resumption_idle_gap_s": 0.0,
        "sync_wait": _sync_meta(state, elapsed),
        "next": (
            f"Caller timeout reached while scope is still running. Call hive_scope(action='resume', "
            f"scope_id='{scope_id}', wait=True) to keep waiting — do not poll status."
        ),
    }


def _error_payload(scope_id: str, message: str, state: dict[str, Any]) -> dict[str, Any]:
    elapsed = max(0.0, time.monotonic() - float(state.get("started_mono") or time.monotonic()))
    return {
        "ok": False,
        "status": "error",
        "scope_id": scope_id,
        "error": str(message or "sync wait error"),
        "sync_wait": _sync_meta(state, elapsed),
        "next": "Inspect with hive_scope(action='status') and retry.",
    }


def _stalled_payload(
    conn: Any,
    scope_id: str,
    scope: dict[str, Any],
    open_steps: list[dict[str, Any]],
    state: dict[str, Any],
) -> dict[str, Any]:
    blocked = [
        {
            "step_id": int(s.get("step_id") or 0),
            "name": str(s.get("lane_key") or s.get("name") or ""),
            "status": _step_status(s),
            "reason": _clip(_step_escalation(s).get("question") or "", 240),
        }
        for s in open_steps
    ]
    elapsed = max(0.0, time.monotonic() - float(state.get("started_mono") or time.monotonic()))
    out: dict[str, Any] = {
        "ok": False,
        "status": "error",
        "scope_id": scope_id,
        "error": "scope stalled with no active lane able to progress",
        "blocked_steps": blocked,
        "state": str(scope.get("state") or "open"),
        "sync_wait": _sync_meta(state, elapsed),
        "next": "Inspect with hive_scope(action='status'), resolve the blocker, then call hive_scope(action='launch', wait=True) or hive_scope(action='resume', wait=True).",
    }
    failing_ev = _concise_failing_evidence(conn, scope_id, open_steps)
    if failing_ev:
        out["failing_evidence"] = failing_ev
    return out


# ── Pod B seam (lazy, fail-safe) ────────────────────────────────────────────


def _pod_b_launch_seams(ctx: Any, conn: Any, scope: dict[str, Any], scope_id: str) -> None:
    """Call Pod B's ``plan_parallel_verify`` + ``maybe_dispatch_spec_tester`` at t=0."""
    pv = _parallel_verify_module()
    if pv is None:
        return
    plan_fn = getattr(pv, "plan_parallel_verify", None)
    if not callable(plan_fn):
        return
    outer = _outer_module()
    steps = _steps_for(conn, scope_id)
    builders: list[dict[str, Any]] = []
    builders_fn = getattr(outer, "_baton_builders", None) if outer is not None else None
    if callable(builders_fn):
        with contextlib.suppress(Exception):
            builders = list(builders_fn(steps))
    try:
        plan = plan_fn(conn, scope, steps)
    except Exception as exc:
        logger.warning("plan_parallel_verify failed for scope=%s: %s", scope_id, exc)
        return
    if plan is None:
        return
    spec_step_id = 0
    with contextlib.suppress(Exception):
        spec_step_id = int(getattr(plan, "spec_tester_step_id", 0) or 0)
    try:
        enabled = bool(getattr(plan, "enabled", False))
    except Exception:
        enabled = False
    if enabled and builders is not None:
        maybe_fn = getattr(pv, "maybe_dispatch_spec_tester", None)
        if callable(maybe_fn):
            try:
                res = maybe_fn(ctx, conn, scope, scope_id, builders, plan)
            except Exception as exc:
                logger.warning("maybe_dispatch_spec_tester failed for scope=%s: %s", scope_id, exc)
                res = None
            if isinstance(res, dict):
                for key in ("spec_tester_step_id", "step_id"):
                    with contextlib.suppress(Exception):
                        v = int(res.get(key) or 0)
                        if v > 0 and not spec_step_id:
                            spec_step_id = v
                if not spec_step_id:
                    with contextlib.suppress(Exception):
                        v = int(res.get("spec_step_id") or 0)
                        if v > 0:
                            spec_step_id = v
    with _REG_LOCK:
        _PV_STATE[str(scope_id)] = {
            "plan": plan,
            "enabled": enabled,
            "spec_step_id": spec_step_id,
            "spec_tester_step_id": spec_step_id,
            "builders_count": len(builders or []),
        }


# ── evaluation ──────────────────────────────────────────────────────────────


def _evaluate(
    ctx: Any,
    conn: Any,
    scope_id: str,
    sig: _ScopeSignal,
    state: dict[str, Any],
    rev: int,
    *,
    allow_drive: bool,
) -> dict[str, Any] | None:
    scope = _scope_get(conn, scope_id)
    if not scope:
        return _error_payload(scope_id, f"scope {scope_id!r} not found", state)
    scope_state = str(scope.get("state") or "open").strip().lower()

    # No premature verdict while an on_step_completed transition is mid-flight (a close
    # commits before its completion receipt is written, and a cancel notification can fire
    # before the transaction is visible): wait for the wrapper to drain, then re-evaluate.
    if outer_step_active(scope_id):
        return None

    if scope_state in ("cancelled", "canceled", "retired"):
        return _stopped_payload(conn, scope_id, scope, reason=f"scope_{scope_state}", state=state)
    if scope.get("closed_ts") or scope_state == "closed":
        steps = _steps_for(conn, scope_id)
        return _closed_payload(conn, scope_id, scope, steps, state)

    park_reason = _park_request_for(scope_id)
    if park_reason:
        _pop_park_request(scope_id)
        if park_reason == "stop":
            return _stopped_payload(conn, scope_id, scope, reason="explicit_stop", state=state)
        return _paused_payload(conn, scope_id, scope, reason=park_reason, state=state)

    if _is_suspended(conn, scope, scope_id):
        _pop_park_request(scope_id)
        lp_sc = _json_loads(scope.get("loop_spec_json"), {})
        if isinstance(lp_sc, dict) and lp_sc.get("user_stopped"):
            return _stopped_payload(
                conn,
                scope_id,
                scope,
                reason=str(lp_sc.get("user_stopped_reason") or "explicit_stop"),
                state=state,
            )
        return _paused_payload(conn, scope_id, scope, reason="pause", state=state)

    steps = _steps_for(conn, scope_id)
    members = _members_for(conn, scope_id)

    if allow_drive and state.get("last_drive_rev") != rev:
        dispatched = _drive_ready_pending(ctx, conn, scope, scope_id, steps, members=members)
        state["last_drive_rev"] = rev
        if dispatched:
            state["drive_count"] = int(state.get("drive_count") or 0) + len(dispatched)
            return None

    # Tier-1 retry cap guard: stop automatic retry loops cleanly with concise failing evidence.
    if _is_tier1_scope(scope, members):
        t1_max_retries = effective_tier1_max_retries(scope)
        if t1_max_retries > 0:
            retry_capped = [
                s for s in steps
                if _step_status(s) == "pending" and int(s.get("attempt") or 1) > (t1_max_retries + 1)
            ]
            if retry_capped and not _has_progress_path(conn, scope_id, steps, members):
                payload = _stalled_payload(conn, scope_id, scope, retry_capped, state)
                payload["error"] = (
                    f"Tier-1 retry cap reached (max_retries={t1_max_retries}); "
                    f"Primary can retry/reset via hive_scope(action='step_control', scope_id='{scope_id}', op='reset_attempts') "
                    f"or clear cap with max_retries=0."
                )
                payload["reason"] = "retry_cap_reached"
                payload["max_retries"] = t1_max_retries
                return payload

    needs = _needs_you_items(conn, scope)
    has_progress = _has_progress_path(conn, scope_id, steps, members)
    if needs and not has_progress:
        return _awaiting_human_payload(conn, scope_id, scope, needs, state)

    open_steps = [s for s in steps if _step_open(s)]
    if has_progress:
        return None

    if open_steps:
        if all(_step_frozen(s) for s in open_steps):
            return _closed_payload(conn, scope_id, scope, steps, state, frozen=True)
        if _maybe_coordinator_replan(ctx, conn, scope, scope_id, steps, members, state):
            return None
        if int(state.get("replan_wakes") or 0) > 0 and (
            time.monotonic() - float(state.get("last_replan_ts") or 0.0)
        ) < 30.0:
            return None
        # Nothing active, nothing pending-ready, no human ask: block only if a step is
        # explicitly waiting on an internal escalation/blocker; otherwise surface a stall.
        if all(
            _step_frozen(s)
            or _step_has_open_escalation(s)
            or _step_status(s) in ("failed", "blocked")
            for s in open_steps
        ):
            return _stalled_payload(conn, scope_id, scope, open_steps, state)
        return None

    # All steps are terminal but the scope is still open. Between a worker's step_submit
    # and its subagent_stop -> on_step_completed call there is a short in-process gap; allow
    # one settle tick before concluding the scope is stalled (never short-circuit a close).
    if not steps:
        return _stalled_payload(conn, scope_id, scope, [], state)
    now = time.monotonic()
    since = state.get("empty_open_since")
    if since is None:
        state["empty_open_since"] = now
        return None
    if (now - float(since)) < 1.0:
        return None
    if _maybe_coordinator_replan(ctx, conn, scope, scope_id, steps, members, state):
        return None
    if int(state.get("replan_wakes") or 0) > 0 and (
        time.monotonic() - float(state.get("last_replan_ts") or 0.0)
    ) < 30.0:
        return None
    # All steps are terminal (done/skipped/cancelled) and no coordinator is replanning.
    # Attempt a strict, gate-respecting close (force=False) so a verified scope never
    # reports "scope stalled with no active lane able to progress".
    # Only auto-close when all steps are done/skipped — NEVER convert a cancelled scope into closed!
    if all(_step_status(s) in ("done", "skipped") for s in steps):
        bus_mod = _bus_module()
        close_fn = getattr(bus_mod, "scope_close", None) if bus_mod is not None else None
        if callable(close_fn):
            try:
                cres = close_fn(conn, scope_id, closed_by="baton", force=False)
                if isinstance(cres, dict) and cres.get("closed"):
                    updated = _scope_get(conn, scope_id) or scope
                    _fallback_close_side_effects(
                        ctx,
                        conn,
                        updated,
                        scope_id,
                        verified=bool(cres.get("verified", True)),
                    )
                    return _closed_payload(conn, scope_id, updated, steps, state)
            except Exception as exc:
                logger.warning("sync_baton fallback scope_close failed for scope=%s: %s", scope_id, exc)
    return _stalled_payload(conn, scope_id, scope, steps, state)


def _fallback_close_side_effects(
    ctx: Any,
    conn: Any,
    scope: dict[str, Any],
    scope_id: str,
    *,
    verified: bool = True,
) -> None:
    """Invoke shared verified-close cleanup helpers after a fallback close."""
    outer = _outer_module()
    fin_fn = getattr(outer, "_finalize_verified_close_side_effects", None) if outer is not None else None
    if callable(fin_fn):
        try:
            fin_fn(conn, scope, scope_id, ctx=ctx, verified=bool(verified))
            return
        except Exception as exc:
            logger.warning("fallback close side effects failed for scope=%s: %s", scope_id, exc)
    ws = _wake_steer_module()
    cancel_fn = getattr(ws, "cancel_resumption_retries", None) if ws is not None else None
    if callable(cancel_fn):
        try:
            cancel_fn(scope_id=scope_id, root_swarm_id=str(scope.get("root_swarm_id") or ""))
        except Exception as exc:
            logger.warning("cancel_resumption_retries failed for scope=%s: %s", scope_id, exc)
    notify_scope_state_changed(scope_id, reason="scope_closed")


def _finish_state(state: dict[str, Any], elapsed: float) -> None:
    state["elapsed"] = elapsed


# ── public entry point ──────────────────────────────────────────────────────


def run_scope_until_settled_or_blocked(
    ctx: Any,
    conn: Any,
    scope_id: str,
    *,
    options: SyncLaunchOptions | None = None,
) -> dict:
    """Drive *scope_id* in-tool until it closes, needs a human, pauses, continues wait, times out or errors.

    Contract keys: ``ok``, ``status`` in ``{closed, awaiting_human, paused, continue_wait, timeout, error}``,
    ``scope_id``. ``closed`` adds ``completion_receipt``, ``changed_files``,
    ``check_summary``, ``diff_stat``; ``awaiting_human`` adds ``needs_you`` and ``next``.
    Internal wait-slice caps return ``continue_wait``; ``timeout`` is reserved for explicit short
    caller ``timeout_s < _SYNC_WAIT_SLICE_S``.
    """
    opts = options if options is not None else SyncLaunchOptions()
    sid = str(scope_id or "").strip()
    started = time.monotonic()
    state: dict[str, Any] = {
        "started_mono": started,
        "wake_count": 0,
        "drive_count": 0,
        "replan_wakes": 0,
    }
    try:
        want_wait = bool(getattr(opts, "wait", True))
        timeout_s = float(getattr(opts, "timeout_s", 0.0) or 0.0)
    except Exception:
        want_wait, timeout_s = True, 0.0
    if not want_wait:
        return {
            "ok": True,
            "status": "paused",
            "scope_id": sid,
            "reason": "wait_false",
            "sync_wait": _sync_meta(state, 0.0),
        }
    if conn is None or not sid:
        return _error_payload(sid, "sync wait requires a scope_id and bus connection", state)
    if timeout_s < 0.0:
        timeout_s = 0.0
    is_explicit_timeout = bool(timeout_s > 0.0 and timeout_s < _SYNC_WAIT_SLICE_S)
    wait_slice_s = timeout_s if is_explicit_timeout else _SYNC_WAIT_SLICE_S
    deadline = started + wait_slice_s
    sig = _signal_for(sid)
    with _REG_LOCK:
        _ACTIVE_WAITS[sid] = int(_ACTIVE_WAITS.get(sid, 0) or 0) + 1
    try:
        scope0 = _scope_get(conn, sid)
        if not scope0:
            return _error_payload(sid, f"scope {sid!r} not found", state)
        # Pod B t=0 seam: plan the overlap and dispatch @spec_test_author concurrently.
        try:
            _pod_b_launch_seams(ctx, conn, scope0, sid)
        except Exception as exc:
            logger.warning("_pod_b_launch_seams failed for scope=%s: %s", sid, exc)
        # Make the advisory gateway active-work lease know a sync wait is in flight.
        try:
            _renew_gateway_lease(conn, ctx)
        except Exception as exc:
            logger.warning("_renew_gateway_lease failed for scope=%s: %s", sid, exc)

        first = True
        notified = False
        while True:
            if _is_host_interrupted():
                scope_now = _scope_get(conn, sid) or scope0 or {"scope_id": sid}
                halted = _halt_owner_on_interrupt(conn, scope_now, sid, reason="explicit_stop")
                state["elapsed"] = time.monotonic() - started
                return _stopped_payload(
                    conn,
                    sid,
                    scope_now,
                    reason="explicit_stop",
                    state=state,
                    halted_scopes=halted,
                )
            with sig.cond:
                rev = int(sig.rev)
            outcome = _evaluate(ctx, conn, sid, sig, state, rev, allow_drive=bool(first or not notified))
            if outcome is not None:
                state["elapsed"] = time.monotonic() - started
                return outcome
            if first and int(state.get("drive_count") or 0) == 0:
                with contextlib.suppress(Exception):
                    n_steps = int(
                        conn.execute("SELECT COUNT(*) FROM steps WHERE scope_id = ?", (sid,)).fetchone()[0] or 0
                    )
                    n_live = int(
                        conn.execute(
                            "SELECT COUNT(*) FROM roster WHERE scope_id = ? AND state IN ('active', 'spawning', 'waiting')",
                            (sid,),
                        ).fetchone()[0]
                        or 0
                    )
                    if n_steps == 0 and n_live == 0:
                        state["elapsed"] = time.monotonic() - started
                        return _paused_payload(conn, sid, _scope_get(conn, sid) or scope0 or {"scope_id": sid}, reason="empty_scope", state=state)
            now = time.monotonic()
            if deadline:
                remaining = deadline - now
                if remaining <= 0.0:
                    elapsed = now - started
                    if is_explicit_timeout:
                        return _timeout_payload(sid, opts, state, elapsed)
                    return _continue_wait_payload(conn, sid, state, elapsed, slice_s=wait_slice_s)
                wait_s = min(remaining, _SAFETY_WAKE_S)
            else:
                wait_s = _SAFETY_WAKE_S
            # Sleep in <= 0.5s condition-wait chunks so host STOP interrupts cleanly within 0.5s
            # without touching SQLite on idle ticks.
            wait_until = now + wait_s
            woke_by_signal = False
            interrupted_now = False
            while True:
                if _is_host_interrupted():
                    interrupted_now = True
                    break
                rem_chunk = wait_until - time.monotonic()
                if rem_chunk <= 0.0:
                    break
                chunk_s = min(rem_chunk, _INTERRUPT_POLL_S)
                with sig.cond:
                    if int(sig.rev) != rev:
                        woke_by_signal = True
                        break
                    woke = sig.cond.wait(timeout=chunk_s)
                    if woke or int(sig.rev) != rev:
                        woke_by_signal = True
                        break
            if interrupted_now or _is_host_interrupted():
                scope_now = _scope_get(conn, sid) or scope0 or {"scope_id": sid}
                halted = _halt_owner_on_interrupt(conn, scope_now, sid, reason="explicit_stop")
                state["elapsed"] = time.monotonic() - started
                return _stopped_payload(
                    conn,
                    sid,
                    scope_now,
                    reason="explicit_stop",
                    state=state,
                    halted_scopes=halted,
                )
            state["wake_count"] = int(state.get("wake_count") or 0) + 1
            notified = woke_by_signal
            first = False
    except KeyboardInterrupt:
        elapsed = time.monotonic() - started
        scope_now = _scope_get(conn, sid) or {"scope_id": sid}
        return _paused_payload(conn, sid, scope_now, reason="interrupt", state=state)
    except Exception as exc:  # noqa: BLE001 - the tool handler must never raise
        return _error_payload(sid, f"sync wait failed: {exc}", state)
    finally:
        with _REG_LOCK:
            n = int(_ACTIVE_WAITS.get(sid, 0) or 0) - 1
            if n > 0:
                _ACTIVE_WAITS[sid] = n
            else:
                _ACTIVE_WAITS.pop(sid, None)


def _renew_gateway_lease(conn: Any, ctx: Any) -> None:
    """Stamp the advisory active-work lease as soon as the sync wait starts."""
    mod = None
    root = (__package__ or "").rpartition(".")[0]
    for dotted in ([f"{root}._watchdog.service"] if root else []) + ["_watchdog.service"]:
        try:
            mod = importlib.import_module(dotted)
            break
        except Exception:
            mod = None
    fn = getattr(mod, "renew_gateway_activity_lease", None) if mod is not None else None
    if not callable(fn):
        return
    db_path = ""
    with contextlib.suppress(Exception):
        st = _state_module()
        bus = getattr(st, "_bus", None) if st is not None else None
        if bus is not None and hasattr(bus, "db_path"):
            db_path = str(bus.db_path() or "")
    with contextlib.suppress(Exception):
        fn(db_paths=[db_path] if db_path else None, ctx=ctx)
