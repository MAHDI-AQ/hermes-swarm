"""Watchdog service: daemon thread lifecycle, supervisor, status reporting, and test reset."""
from __future__ import annotations

import contextlib
import json
import os
import sys
import threading
import time
from typing import Any

from . import discovery as _discovery
from . import state as _state
from . import sweep as _sweep

#: Health thresholds, in multiples of one poll interval (defaults: 3x / 6x poll).
STALL_POLL_MULTIPLE = 3.0
WEDGE_RESTART_POLL_MULTIPLE = 6.0

#: A tick gap above this is a laptop sleep/hibernate, not a slow sweep.
SLEEP_GAP_S = 60.0
#: Slack added on top of the observed gap so woken agents are not instantly stale.
SLEEP_GRACE_EXTRA_S = 120.0

#: Stall thresholds shifted by a sleep gap so waking a laptop never false-stalls agents.
_SLEEP_SHIFTED_THRESHOLDS: tuple[str, ...] = (
    "SCOPE_GRACE_S",
    "MEMBER_START_GRACE_S",
    "ZOMBIE_ACTIVE_STALE_S",
    "FOREIGN_ZOMBIE_STALE_S",
    "ALL_PARKED_STALE_S",
    "PARKED_ACTIVE_STEP_STALE_S",
    "UNREAD_MENTION_STALE_S",
    "PENDING_WAKE_STALE_S",
    "STALE_ESC_S",
)
_SLEEP_GRACE_LOCK = threading.RLock()
_SLEEP_GRACE: dict[str, Any] = {"shift": 0.0, "until": 0.0, "gap": 0.0, "saved": {}, "ts": 0.0}

#: Watchdog-state key recording the one-time boot recovery prompt per scope.
BOOT_PROMPT_KEY = "boot_recovery_prompt"


def sleep_grace_shift_s(now_mono: float | None = None) -> float:
    """Active sleep-grace shift in seconds (0.0 when none, auto-expiring)."""
    mono = float(now_mono if now_mono is not None else time.monotonic())
    with _SLEEP_GRACE_LOCK:
        if not _SLEEP_GRACE.get("shift"):
            return 0.0
        if mono >= float(_SLEEP_GRACE.get("until") or 0.0):
            _restore_sleep_grace_locked()
            return 0.0
        return float(_SLEEP_GRACE["shift"])


def _restore_sleep_grace_locked() -> None:
    saved = dict(_SLEEP_GRACE.get("saved") or {})
    for name, value in saved.items():
        with contextlib.suppress(Exception):
            setattr(_state, name, value)
    _SLEEP_GRACE.update({"shift": 0.0, "until": 0.0, "saved": {}, "gap": 0.0})


def clear_sleep_grace() -> None:
    """Drop any sleep-grace shift and restore the shipped stall thresholds."""
    with _SLEEP_GRACE_LOCK:
        _restore_sleep_grace_locked()


def note_tick_gap(gap_s: float, *, now_mono: float | None = None) -> float:
    """Extend stall deadlines after a sleep/hibernate gap; returns the applied shift.

    ``gap_s`` is the wall/monotonic delta between two watchdog ticks. A gap above
    ``SLEEP_GAP_S`` means the machine was suspended: every stall age computed by the
    next sweep includes that gap, so without a shift a laptop wake reports every live
    agent as stale — exactly the false-stall storm the grace exists to prevent. The
    shift is ``gap + 120 s`` and expires on its own, restoring the shipped thresholds.
    """
    mono = float(now_mono if now_mono is not None else time.monotonic())
    try:
        gap = float(gap_s or 0.0)
    except (TypeError, ValueError):
        gap = 0.0
    if gap <= SLEEP_GAP_S:
        return sleep_grace_shift_s(mono)
    shift = gap + SLEEP_GRACE_EXTRA_S
    with _SLEEP_GRACE_LOCK:
        if not _SLEEP_GRACE.get("saved"):
            _SLEEP_GRACE["saved"] = {
                name: float(getattr(_state, name, 0.0) or 0.0) for name in _SLEEP_SHIFTED_THRESHOLDS
            }
        saved = dict(_SLEEP_GRACE["saved"])
        for name, base in saved.items():
            with contextlib.suppress(Exception):
                setattr(_state, name, float(base) + shift)
        _SLEEP_GRACE.update({"shift": shift, "gap": gap, "until": mono + shift, "ts": mono})
    _state._log.warning(
        "watchdog paused %.1fs (laptop sleep/hibernate); extending stall deadlines by %.1fs", gap, shift
    )
    return shift


def _open_scope_rows(conn: Any) -> list[dict[str, Any]]:
    with contextlib.suppress(Exception):
        return [
            dict(r)
            for r in conn.execute(
                "SELECT scope_id, root_swarm_id, owner_session, created_ts FROM scopes "
                "WHERE state='open' AND closed_ts IS NULL"
            ).fetchall()
        ]
    return []


def _scope_orphans(conn: Any, scope_id: str) -> list[str]:
    """Sessions with live-looking work that no live roster member can own any more."""
    orphans: set[str] = set()
    with contextlib.suppress(Exception):
        steps = conn.execute(
            "SELECT child_session, status FROM steps WHERE scope_id=? AND status IN ('active','waiting')",
            (scope_id,),
        ).fetchall()
        members = {
            str(r["child_session"]): dict(r)
            for r in conn.execute(
                "SELECT child_session, state, stopped_ts FROM roster WHERE scope_id=?", (scope_id,)
            ).fetchall()
        }
        for row in steps:
            cs = str(row["child_session"] or "")
            if not cs:
                continue
            member = members.get(cs)
            if member is None or str(member.get("state") or "") in ("error", "retired"):
                orphans.add(cs)
        for cs, member in members.items():
            if str(member.get("state") or "") == "error" and cs:
                orphans.add(cs)
    return sorted(orphans)


def boot_recovery_prompt(conn: Any, *, scope_ids: list[str] | None = None) -> dict[str, Any]:
    """Keep orphaned steps parked and post ONE ``[Resume] [Keep Parked] [Cancel]`` prompt.

    After an unclean shutdown, steps that were mid-flight have no live owner. Silently
    re-waking them burns credits on work the user never authorized to continue, so the
    default is *keep parked* + one recovery card per scope (per boot), and the choice is
    the user's. An opted-in autonomous campaign keeps running untouched.
    """
    b = _state._bus()
    if b is None or conn is None:
        return {"ok": False, "prompted": [], "skipped": 0}
    st_get = getattr(b, "scope_watchdog_state_get", None)
    st_set = getattr(b, "scope_watchdog_state_set", None)
    esc_fn = getattr(b, "escalation_open", None)
    camp_fn = getattr(b, "campaign_for_scope", None)
    boot_ts = round(float(_state._BOOT_TS), 3)
    prompted: list[dict[str, Any]] = []
    skipped = 0
    for scope in _open_scope_rows(conn):
        sid = str(scope.get("scope_id") or "")
        if scope_ids and sid not in scope_ids:
            continue
        orphans = _scope_orphans(conn, sid)
        if not orphans:
            continue
        state_json: dict[str, Any] = {}
        if callable(st_get):
            with contextlib.suppress(Exception):
                state_json = dict(st_get(conn, sid) or {})
        prev = state_json.get(BOOT_PROMPT_KEY) if isinstance(state_json, dict) else None
        if isinstance(prev, dict) and str(prev.get("boot_ts") or "") == str(boot_ts):
            skipped += 1
            continue
        # A campaign the user opted into is already authorized to continue; never nag it.
        if callable(camp_fn):
            with contextlib.suppress(Exception):
                campaign = camp_fn(conn, sid) or {}
                if isinstance(campaign, dict) and str(campaign.get("mode") or "").lower() in (
                    "overnight",
                    "autonomous",
                ):
                    if str(campaign.get("state") or "").lower() in ("active", "running"):
                        skipped += 1
                        continue
        question = (
            "[Recovery] The swarm stopped uncleanly: "
            f"{len(orphans)} step(s) are parked with no live owner ({', '.join(orphans[:3])}). "
            "Choose [Resume] to re-wake them, [Keep Parked] to inspect first, or [Cancel] to "
            "retire the scope. Nothing was re-woken automatically."
        )
        msg_id = 0
        if callable(esc_fn):
            with contextlib.suppress(Exception):
                esc = esc_fn(
                    conn,
                    sid,
                    step_id=0,
                    asked_by=str(scope.get("owner_session") or ""),
                    question=question,
                    tried="watchdog boot recovery: orphaned steps kept parked",
                    audience="primary",
                )
                msg_id = int((esc or {}).get("msg_id") or 0)
        if callable(st_set):
            with contextlib.suppress(Exception):
                state_json[BOOT_PROMPT_KEY] = {"boot_ts": boot_ts, "msg_id": msg_id, "ts": time.time()}
                st_set(conn, sid, state_json)
        prompted.append({"scope_id": sid, "orphans": len(orphans), "msg_id": msg_id})
    return {"ok": True, "prompted": prompted, "skipped": skipped}


def _shadow_git_module() -> Any:
    """Load ``_runner/shadow_git`` by file (it has no plugin imports, so no package pull)."""
    mod = sys.modules.get("hermes_swarm_shadow_git")
    if mod is not None:
        return mod
    with contextlib.suppress(Exception):
        import importlib.util

        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "_runner", "shadow_git.py")
        spec = importlib.util.spec_from_file_location("hermes_swarm_shadow_git", path)
        if spec is not None and spec.loader is not None:
            loaded = importlib.util.module_from_spec(spec)
            sys.modules["hermes_swarm_shadow_git"] = loaded
            spec.loader.exec_module(loaded)
            return loaded
    with contextlib.suppress(Exception):
        from .._runner import shadow_git as _sg  # type: ignore[import-not-found]

        return _sg
    return None


def ensure_shadow_repos(conn: Any, bus_root: str, *, max_scopes: int = 8) -> dict[str, Any]:
    """Give every open scope on a **non-git** project root an invisible shadow repository.

    ``hive_scope(open|launch)`` is where a shadow repo belongs, but a scope opened before
    this feature existed (or by any caller that skipped it) still needs diff previews and
    an undo point. The watchdog therefore reconciles them lazily at boot: bounded, once per
    scope, and only when the folder genuinely is not a git work tree — nothing is written
    inside the user's folder, only ``<bus>/shadow-git/<scope>``.
    """
    sg = _shadow_git_module()
    if sg is None or conn is None or not str(bus_root or "").strip():
        return {"ok": False, "created": [], "skipped": 0}
    created: list[str] = []
    skipped = 0
    with contextlib.suppress(Exception):
        rows = conn.execute(
            "SELECT scope_id, loop_spec_json FROM scopes "
            "WHERE state='open' AND closed_ts IS NULL"
        ).fetchall()
        for row in rows:
            if len(created) >= max(1, int(max_scopes)):
                break
            scope_id = str(row["scope_id"] or "")
            if not scope_id:
                continue
            spec = {}
            with contextlib.suppress(Exception):
                spec = json.loads(str(row["loop_spec_json"] or "{}")) or {}
            root = str((spec or {}).get("project_root") or (spec or {}).get("cwd") or "").strip()
            if not root or not os.path.isdir(root):
                skipped += 1
                continue
            with contextlib.suppress(Exception):
                if sg.is_git_work_tree(root):
                    skipped += 1
                    continue
            if os.path.isfile(os.path.join(sg.shadow_dir(bus_root, scope_id), "HEAD")):
                skipped += 1
                continue
            res = sg.ensure_shadow_repo(root, bus_root, scope_id)
            if res.get("ok"):
                created.append(scope_id)
            else:
                skipped += 1
    return {"ok": True, "created": created, "skipped": skipped}


def _candidate_db_paths() -> list[str]:
    """Partition DBs that may hold open scopes (env override + open lineage roots)."""
    b = _state._bus()
    if b is None:
        return []
    paths: list[str] = []
    env_override = str(os.environ.get("HERMES_SWARM_DB_PATH") or "").strip()
    if env_override and os.path.isfile(env_override):
        paths.append(env_override)
    lineage_fn = getattr(b, "lineage_active_roots", None)
    if callable(lineage_fn):
        with contextlib.suppress(Exception):
            for entry in lineage_fn(state="open") or []:
                path = str((entry or {}).get("db_path") or "").strip()
                if path and os.path.isfile(path):
                    paths.append(path)
    return list(dict.fromkeys(os.path.normcase(os.path.abspath(p)) for p in paths))


def boot_recovery_prompt_all() -> dict[str, Any]:
    """Run the boot recovery prompt across every partition with open scopes (best effort)."""
    b = _state._bus()
    if b is None:
        return {"ok": False, "prompted": [], "skipped": 0}
    prompted: list[dict[str, Any]] = []
    skipped = 0
    for db_path in _candidate_db_paths():
        conn = None
        try:
            conn = b.connect(db_path, pooled=False)
            res = boot_recovery_prompt(conn)
            prompted.extend(res.get("prompted") or [])
            skipped += int(res.get("skipped") or 0)
            # Same boot pass: non-git project roots get their invisible shadow repo so
            # diff previews, tree-sha evidence and undo exist for them too.
            with contextlib.suppress(Exception):
                ensure_shadow_repos(conn, os.path.dirname(os.path.abspath(db_path)))
        except Exception as exc:
            _state._log.debug("boot recovery prompt skipped (%s): %s", db_path, exc)
        finally:
            if conn is not None:
                with contextlib.suppress(Exception):
                    conn.close()
    return {"ok": True, "prompted": prompted, "skipped": skipped}


def _sweep_age_s() -> float:
    """Seconds since the loop last completed an iteration (0.0 before the first one)."""
    with _state._STATE_LOCK:
        last = float(_state._STATS.get("last_iter_mono") or 0.0)
    if last <= 0.0:
        return 0.0
    return max(0.0, time.monotonic() - last)


def get_status() -> dict[str, Any]:
    with _state._STATE_LOCK:
        th = _state._THREAD
        sup = _state._SUPERVISOR
        alive = bool(th is not None and th.is_alive())
        poll_s = float(_state._POLL_S)
        stats = dict(_state._STATS)
        budgets = len(_state._BUDGETS)
    sweep_age = _sweep_age_s()
    shift = sleep_grace_shift_s()
    stall_after = max(0.5, poll_s * STALL_POLL_MULTIPLE) + shift
    degraded = bool(
        alive
        and not _state._STOP_EVENT.is_set()
        and sweep_age > stall_after
        and int(stats.get("iterations") or 0) > 0
    )
    return {
        "running": alive and not _state._STOP_EVENT.is_set(),
        "thread_alive": alive,
        "supervisor_alive": bool(sup is not None and sup.is_alive()),
        "poll_s": poll_s,
        "sweeps": int(stats.get("sweeps") or 0),
        "actions": int(stats.get("actions") or 0),
        "last_sweep_ts": float(stats.get("last_sweep_ts") or 0.0),
        "last_error": str(stats.get("last_error") or ""),
        "last_actions": list(stats.get("last_actions") or []),
        "budgets_count": budgets,
        # R-06 health surface: a wedged or dead watchdog is visible, not silent.
        "sweep_age_s": round(sweep_age, 3),
        "sweep_stall_after_s": round(stall_after, 3),
        "degraded": degraded,
        "iterations": int(stats.get("iterations") or 0),
        "error_count": int(stats.get("error_count") or 0),
        "consecutive_errors": int(stats.get("consecutive_errors") or 0),
        "restarts": int(stats.get("restarts") or 0),
        "stale_lock_reclaims": int(stats.get("stale_lock_reclaims") or 0),
        "undelivered_nudges": int(stats.get("undelivered_nudges") or 0),
        "sweep_truncated": bool(stats.get("sweep_truncated")),
        "sweep_scopes": int(stats.get("sweep_scopes") or 0),
        # OPS-06: recovery evidence for a two-phase close that died mid-flight.
        "closing_recovered": int(stats.get("closing_recovered") or 0),
        # Wave 2.3: laptop-sleep grace (never a false stall after a wake).
        "sleep_grace_s": round(shift, 3),
        "last_sleep_gap_s": round(float(stats.get("last_sleep_gap_s") or 0.0), 3),
        # v27 Wave 4A observability: the paused-work guards are readable, not silent.
        "workspace_missing_paused": int(stats.get("workspace_missing_paused") or 0),
        "paused_pod_scopes": int(stats.get("paused_pod_scopes") or 0),
        "last_paused_pod": dict(stats.get("last_paused_pod") or {}),
        "campaign_epoch_advanced": int(stats.get("campaign_epoch_advanced") or 0),
        "branch_gc": dict(stats.get("branch_gc") or {}),
    }


def health() -> dict[str, Any]:
    """One-call health verdict for the cockpit / status consumers."""
    st = get_status()
    healthy = bool(st["running"] and not st["degraded"])
    if healthy:
        reason = ""
    elif not st["thread_alive"]:
        reason = "thread_dead"
    elif not st["running"]:
        reason = "stopping"
    else:
        reason = "sweep_stalled"
    return {**st, "healthy": healthy, "reason": reason}


def _watchdog_loop(local_stop: threading.Event) -> None:
    boot_reconcile_pending = True
    prev_tick_mono = time.monotonic()
    while not local_stop.is_set() and not _state._STOP_EVENT.is_set():
        with _state._STATE_LOCK:
            wait_s = max(0.05, float(_state._POLL_S or _state.POLL_DEFAULT_S))
        _state.loop_note_iteration()
        # R-06: an unexpected exception (or BaseException) must never kill the daemon
        # silently. Record it, back off, and keep self-healing on the next tick.
        try:
            if boot_reconcile_pending:
                boot_reconcile_pending = False
                # Boot: a partition whose only work is a two-phase close that died between
                # phase 1 and phase 2 has no open scope, so the normal open-scope discovery
                # never selects it. Sweep those rows before the first wait so recovery is
                # immediate at startup instead of waiting for a close retry by hand.
                _sweep.reconcile_stuck_closing_partitions(reason="watchdog boot reconcile")
                # Wave 2.3: an unclean shutdown leaves orphaned steps. Keep them parked and
                # surface ONE recovery prompt instead of silently burning credits.
                with contextlib.suppress(Exception):
                    boot_recovery_prompt_all()
            with _state._COND:
                _state._COND.wait_for(
                    lambda: local_stop.is_set() or _state._STOP_EVENT.is_set() or _state._WAKE_PENDING,
                    timeout=wait_s,
                )
                _state._WAKE_PENDING = False
            if local_stop.is_set() or _state._STOP_EVENT.is_set():
                break
            # Wave 2.3: a tick gap above 60s is a suspended laptop, not a slow sweep. Shift
            # the stall thresholds by gap+120s so waking never false-stalls active agents.
            tick_mono = time.monotonic()
            gap_s = tick_mono - prev_tick_mono
            prev_tick_mono = tick_mono
            if gap_s > SLEEP_GAP_S:
                shift = note_tick_gap(gap_s, now_mono=tick_mono)
                with _state._STATE_LOCK:
                    _state._STATS["last_sleep_gap_s"] = float(gap_s)
                    _state._STATS["sleep_grace_s"] = float(shift)
            _discovery._sweep_once_from_disk(local_stop)
            # Periodic: the same closing-only partitions are still invisible to the open-scope
            # sweep above, so reconcile them on every tick as well.
            _sweep.reconcile_stuck_closing_partitions(reason="watchdog periodic reconcile")
            _state.loop_note_recovered()
        except BaseException as exc:  # noqa: BLE001 - the daemon must survive anything
            if local_stop.is_set() or _state._STOP_EVENT.is_set():
                break
            n = _state.loop_note_error(exc)
            _state._log.warning("watchdog sweep iteration failed (%d consecutive): %r", n, exc)
            backoff = min(wait_s, 0.25 * (2 ** min(n, 4)))
            with _state._COND:
                _state._COND.wait_for(
                    lambda: local_stop.is_set() or _state._STOP_EVENT.is_set(),
                    timeout=max(0.05, backoff),
                )
            # Progress is recorded so the supervisor does not mistake a backoff for a wedge.
            _state.loop_note_iteration()


#: Sentinel: the caller has no expectation about which loop thread is current.
_ANY_THREAD = object()


def _spawn_loop_thread(
    *, restart: bool = False, expected: Any = _ANY_THREAD
) -> tuple[threading.Thread | None, bool]:
    """Start a fresh loop thread and publish it only once it is actually running.

    Returns ``(loop_thread, spawned)``. ``spawned`` is False when the spawn was skipped
    (shutdown in progress) or when a peer already replaced ``expected``.

    R-06: ``_THREAD`` used to be assigned *before* ``Thread.start()``, so a concurrent
    ``stop()``/supervisor could join a thread whose ``ident`` was still ``None`` and raise
    ``RuntimeError: cannot join thread before it is started``. Build, start and publish now
    happen atomically under the state lock, and the caller's observed thread is re-checked
    under that same lock so two racing supervisors can never spawn duplicate loops.
    """
    if _is_loop_shutting_down():
        return None, False
    with _state._STATE_LOCK:
        if _state._STOP_EVENT.is_set():
            return None, False
        if expected is not _ANY_THREAD and _state._THREAD is not expected:
            # A peer already replaced the loop we decided to restart: never duplicate it.
            return _state._THREAD, False
        prev_stop = _state._THREAD_STOP
        local_stop = threading.Event()
        th = threading.Thread(
            target=_watchdog_loop,
            args=(local_stop,),
            name="hermes-swarm-watchdog",
            daemon=True,
        )
        with _state._COND:
            _state._WAKE_PENDING = False
        _state._STATS["last_iter_mono"] = time.monotonic()
        if restart:
            _state._STATS["restarts"] = int(_state._STATS.get("restarts") or 0) + 1
        # Start first, publish second: `_THREAD` never references an unstarted thread.
        th.start()
        _state._THREAD = th
        _state._THREAD_STOP = local_stop
    if prev_stop is not None and prev_stop is not local_stop:
        # Ask an abandoned (dead or wedged) loop to exit if it ever wakes up.
        prev_stop.set()
    return th, True


def _supervise_once(*, restart_after_s: float | None = None) -> dict[str, Any]:
    """Watchdog-of-the-watchdog: restart a dead loop, report/restart a wedged one."""
    if _is_loop_shutting_down() or _state._STOP_EVENT.is_set():
        return {"action": "none", "reason": "shutting_down"}
    with _state._STATE_LOCK:
        poll_s = float(_state._POLL_S or _state.POLL_DEFAULT_S)
        th = _state._THREAD
    alive = bool(th is not None and th.is_alive())
    age = _sweep_age_s()
    shift = sleep_grace_shift_s()
    stall_after = max(0.5, poll_s * STALL_POLL_MULTIPLE) + shift
    limit = float(
        restart_after_s
        if restart_after_s is not None
        else max(1.0, poll_s * WEDGE_RESTART_POLL_MULTIPLE)
    ) + shift
    if th is None or not alive:
        new_th, spawned = _spawn_loop_thread(restart=True, expected=th)
        if new_th is None:
            return {"action": "none", "reason": "shutting_down"}
        if not spawned:
            # Another supervisor already replaced the loop we observed as dead.
            return {"action": "none", "reason": "peer_restarted"}
        _state._log.warning("watchdog supervisor restarted a dead loop thread")
        return {"action": "restarted", "reason": "thread_dead"}
    if age > limit:
        # The loop is provably wedged past its own sweep budget; abandon it (its sweep-lock
        # release is token-fenced) and start a fresh loop so self-healing resumes.
        new_th, spawned = _spawn_loop_thread(restart=True, expected=th)
        if new_th is None:
            return {"action": "none", "reason": "shutting_down"}
        if not spawned:
            return {"action": "none", "reason": "peer_restarted"}
        _state._log.warning(
            "watchdog supervisor replaced a wedged loop thread (no progress %.1fs)", age
        )
        return {"action": "restarted", "reason": "thread_wedged", "sweep_age_s": round(age, 3)}
    return {
        "action": "none",
        "reason": "degraded" if age > stall_after else "ok",
        "sweep_age_s": round(age, 3),
    }


def _supervisor_loop(local_stop: threading.Event) -> None:
    while not local_stop.is_set() and not _state._STOP_EVENT.is_set():
        with _state._STATE_LOCK:
            wait_s = max(0.05, float(_state._POLL_S or _state.POLL_DEFAULT_S))
        if local_stop.wait(wait_s):
            break
        if _state._STOP_EVENT.is_set() or _is_loop_shutting_down():
            break
        try:
            _supervise_once()
        except BaseException as exc:  # noqa: BLE001 - the supervisor itself must survive
            _state._log.warning("watchdog supervisor iteration failed: %r", exc)


def _start_supervisor() -> None:
    if _is_loop_shutting_down():
        return
    with _state._STATE_LOCK:
        if _state._STOP_EVENT.is_set():
            return
        cur = _state._SUPERVISOR
        if cur is not None and cur.is_alive():
            return
        local_stop = threading.Event()
        sup = threading.Thread(
            target=_supervisor_loop,
            args=(local_stop,),
            name="hermes-swarm-watchdog-supervisor",
            daemon=True,
        )
        # R-06: start before publishing, so a concurrent stop() can never join (or a
        # racing ensure_started() can never mistake) a not-yet-started supervisor.
        sup.start()
        _state._SUPERVISOR = sup
        _state._SUPERVISOR_STOP = local_stop


def _is_loop_shutting_down() -> bool:
    ld = _state._loop_driver()
    return bool(ld is not None and getattr(ld, "_SHUTTING_DOWN", False))


def start(ctx: Any = None, *, poll_s: float = _state.POLL_DEFAULT_S) -> bool:
    """Start the single background daemon watchdog thread (idempotent if already running)."""
    if _is_loop_shutting_down():
        return False
    with _state._STATE_LOCK:
        if _is_loop_shutting_down():
            return False
        if ctx is not None:
            _state.set_plugin_ctx(ctx)
        _state._POLL_S = max(0.05, float(poll_s or _state.POLL_DEFAULT_S))
        if _state._THREAD is not None and _state._THREAD.is_alive() and not _state._STOP_EVENT.is_set():
            return False
        if _state._STOP_EVENT.is_set():
            _state._STOP_EVENT.clear()
        _state._BOOT_TS = time.time()
        _state._STATS["last_iter_mono"] = time.monotonic()
        observed = _state._THREAD
        respawn = bool(observed is not None and not observed.is_alive())
    th, _spawned = _spawn_loop_thread(restart=respawn, expected=observed)
    if th is None:
        # A concurrent stop() won the race; do not claim a running daemon.
        return False
    _start_supervisor()
    return True


def ensure_started(ctx: Any = None, *, poll_s: float = _state.POLL_DEFAULT_S) -> bool:
    """Ensure the background watchdog daemon thread is running; returns True while active."""
    if _is_loop_shutting_down():
        return False
    with _state._STATE_LOCK:
        if _is_loop_shutting_down():
            return False
        if ctx is not None:
            _state.set_plugin_ctx(ctx)
        running = bool(
            _state._THREAD is not None
            and _state._THREAD.is_alive()
            and not _state._STOP_EVENT.is_set()
        )
    if running:
        # A live-but-wedged loop is not self-healing: let the supervisor replace it.
        with contextlib.suppress(Exception):
            _supervise_once()
        _start_supervisor()
        return True
    return start(ctx, poll_s=poll_s)


def stop(timeout_s: float = 2.0) -> None:
    """Stop the background watchdog daemon thread cleanly."""
    with _state._STATE_LOCK:
        _state._STOP_EVENT.set()
        if _state._THREAD_STOP is not None:
            _state._THREAD_STOP.set()
        if _state._SUPERVISOR_STOP is not None:
            _state._SUPERVISOR_STOP.set()
        th = _state._THREAD
        sup = _state._SUPERVISOR
    with _state._COND:
        _state._WAKE_PENDING = True
        _state._COND.notify_all()
    for t in (th, sup):
        # R-06: `ident is None` means the thread was never started; joining it raises
        # RuntimeError("cannot join thread before it is started"). Publishing is
        # start-then-publish now, so this guard is belt and braces for any future path.
        if (
            t is not None
            and t is not threading.current_thread()
            and t.ident is not None
        ):
            t.join(timeout=max(0.05, float(timeout_s or 2.0)))
    with _state._STATE_LOCK:
        if _state._THREAD is th and (th is None or not th.is_alive()):
            _state._THREAD = None
            _state._THREAD_STOP = None
        if _state._SUPERVISOR is sup and (sup is None or not sup.is_alive()):
            _state._SUPERVISOR = None
            _state._SUPERVISOR_STOP = None


def reset_state_for_tests() -> None:
    """Stop worker thread and clear all watchdog budgets/stats between tests."""
    stop(timeout_s=2.0)
    clear_sleep_grace()
    with _state._STATE_LOCK:
        _state._STOP_EVENT.clear()
        _state._THREAD_STOP = None
        _state._SUPERVISOR = None
        _state._SUPERVISOR_STOP = None
        _state._BOOT_TS = time.time()
        with _state._COND:
            _state._WAKE_PENDING = False
        _state._CTX = None
        _state._POLL_S = _state.POLL_DEFAULT_S
        _state._BUDGETS.clear()
        _state._FROZEN_NOTIFIED.clear()
        _state._LAST_WAL_CHECK_TS.clear()
        for key in (
            "sweeps", "actions", "iterations", "error_count", "consecutive_errors",
            "restarts", "stale_lock_reclaims", "undelivered_nudges", "sweep_scopes",
            "closing_recovered", "workspace_missing_paused", "paused_pod_scopes",
            "campaign_epoch_advanced",
        ):
            _state._STATS[key] = 0
        for key in ("last_sweep_ts", "last_iter_mono", "last_sleep_gap_s", "sleep_grace_s"):
            _state._STATS[key] = 0.0
        _state._STATS["last_error"] = ""
        _state._STATS["last_actions"] = []
        _state._STATS["last_paused_pod"] = {}
        _state._STATS["branch_gc"] = {}
        _state._STATS["degraded"] = False
        _state._STATS["sweep_truncated"] = False
        _state._STATS["sweep_cursor"] = None
        _state._SWEEP_LOCK_OWNER = ""
        _state._SWEEP_LOCK_TS = 0.0
    _state.reset_cross_process_cache()
    _state.reset_heartbeat_anchors()
    try:
        from . import retention as _retention_mod  # local: service must stay import-light

        _retention_mod._reset_branch_gc_throttle()
    except Exception:  # noqa: BLE001 - a test reset must never raise
        pass
