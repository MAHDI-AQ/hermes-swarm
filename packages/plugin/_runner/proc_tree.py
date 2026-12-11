"""OS-level cancellation boundary for swarm lanes (R-07).

Cooperative interrupts (``cancel_event``, ``request_hard_interrupt``, ``interrupt_subagent``)
cannot stop a child that is inside a long ``terminal``/``browser_exec`` call, and they cannot
stop the OS processes such a tool started. This module supplies the enforcing half:

* ``register_lane_process`` - a lane (or a tool wrapper) registers every OS process it starts;
  the registry is the only set of PIDs cancel is allowed to touch, so a lane can never be used
  to signal the gateway's own process tree.
* ``kill_process_tree`` - platform termination: ``taskkill /T /F`` on Windows, process group
  plus a bottom-up descendant sweep on POSIX, with SIGTERM -> wait -> SIGKILL escalation.
* ``kill_lane_processes`` - terminate everything registered for a scope/session set and report
  what died, what survived, and why (a survivor is what forces the caller to *retain* the
  worktree instead of deleting it under a running child).

Nothing here raises: every failure is reported in the returned dict.
"""
from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import threading
import time
from typing import Any

_LOCK = threading.RLock()
#: (scope_id, session_id) -> {pid: {"label": str, "registered_ts": float}}
_LANE_PROCESSES: dict[tuple[str, str], dict[int, dict[str, Any]]] = {}
MAX_REGISTERED_PIDS_PER_LANE = 64


def pid_alive(pid: int) -> bool:
    """True when ``pid`` is a live process (defers to the bus's cross-platform probe)."""
    try:
        p = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if p <= 0:
        return False
    if p == os.getpid():
        return True
    if is_zombie(p):
        return False
    try:
        from . import state as _st

        fn = getattr(_st._bus, "_pid_is_alive", None)
        if callable(fn):
            return bool(fn(p))
    except Exception:
        pass
    if os.name == "nt":
        try:
            import ctypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = k32.OpenProcess(0x1000, False, p)
            if not handle:
                return ctypes.get_last_error() == 5
            try:
                code = ctypes.c_ulong(0)
                return bool(k32.GetExitCodeProcess(handle, ctypes.byref(code)) and int(code.value) == 259)
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(p, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _posix_state(pid: int) -> str:
    """Single-letter process state (``Z`` for a zombie) from ``/proc``; "" when unknown."""
    try:
        with open(f"/proc/{int(pid)}/stat", "rb") as fh:
            raw = fh.read()
    except OSError:
        return ""
    try:
        return raw[raw.rindex(b")") + 2 :].split()[0].decode("ascii", "ignore")
    except (ValueError, IndexError):
        return ""


def is_zombie(pid: int) -> bool:
    """A zombie has already exited; it holds no files and must not count as a survivor."""
    if os.name == "nt":
        return False
    return _posix_state(pid) == "Z"


def _protected_pids() -> set[int]:
    """Our own process and its immediate parent are never kill targets."""
    out = {os.getpid()}
    with contextlib.suppress(Exception):
        ppid = os.getppid()
        if ppid > 0:
            out.add(int(ppid))
    return out


def register_lane_process(
    scope_id: str,
    session_id: str,
    pid: int,
    *,
    label: str = "",
) -> bool:
    """Record an OS process owned by one lane so cancel/close can enforce a kill boundary."""
    try:
        p = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if p <= 0 or p in _protected_pids():
        return False
    key = (str(scope_id or ""), str(session_id or ""))
    with _LOCK:
        bucket = _LANE_PROCESSES.setdefault(key, {})
        bucket[p] = {"label": str(label or "")[:120], "registered_ts": time.time()}
        while len(bucket) > MAX_REGISTERED_PIDS_PER_LANE:
            bucket.pop(next(iter(bucket)), None)
    return True


def unregister_lane_process(scope_id: str, session_id: str, pid: int) -> None:
    key = (str(scope_id or ""), str(session_id or ""))
    with _LOCK:
        bucket = _LANE_PROCESSES.get(key)
        if not bucket:
            return
        bucket.pop(int(pid or 0), None)
        if not bucket:
            _LANE_PROCESSES.pop(key, None)


def lane_process_pids(
    scope_id: str = "",
    sessions: Any = (),
) -> dict[tuple[str, str], list[int]]:
    """Registered live PIDs per (scope, session) for ``scope_id`` (and the given sessions)."""
    want_scope = str(scope_id or "")
    want_sessions = {str(s or "") for s in (sessions or ()) if str(s or "")}
    out: dict[tuple[str, str], list[int]] = {}
    with _LOCK:
        for (sc, cs), bucket in list(_LANE_PROCESSES.items()):
            if want_scope and sc != want_scope:
                continue
            if want_sessions and cs not in want_sessions:
                continue
            live = [p for p in bucket if pid_alive(p)]
            for dead in [p for p in bucket if p not in live]:
                bucket.pop(dead, None)
            if live:
                out[(sc, cs)] = sorted(live)
    return out


def lane_processes_alive(scope_id: str, sessions: Any = ()) -> bool:
    return bool(lane_process_pids(scope_id, sessions))


def _posix_descendants(root_pid: int) -> list[int]:
    """Descendants of ``root_pid`` from ``/proc`` (best effort, no external process)."""
    children: dict[int, list[int]] = {}
    try:
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                with open(f"/proc/{name}/stat", "rb") as fh:
                    raw = fh.read()
            except OSError:
                continue
            try:
                tail = raw[raw.rindex(b")") + 2 :].split()
                ppid = int(tail[1])
            except (ValueError, IndexError):
                continue
            children.setdefault(ppid, []).append(int(name))
    except OSError:
        return []
    out: list[int] = []
    stack = [int(root_pid)]
    seen: set[int] = set()
    while stack:
        cur = stack.pop()
        for child in children.get(cur, ()):
            if child in seen:
                continue
            seen.add(child)
            out.append(child)
            stack.append(child)
    return out


_killpg = getattr(os, "killpg", None)
_getpgid = getattr(os, "getpgid", None)


def _signal_group(pid: int, sig: int) -> None:
    """Signal the process group (POSIX) so a shell's children die with it."""
    if callable(_killpg) and callable(_getpgid):
        with contextlib.suppress(OSError, ProcessLookupError, PermissionError):
            _killpg(_getpgid(pid), sig)


def _signal_posix(pid: int, sig: int) -> None:
    _signal_group(pid, sig)
    with contextlib.suppress(OSError, ProcessLookupError, PermissionError):
        os.kill(pid, sig)


def _taskkill(pid: int, *, force: bool) -> tuple[bool, str]:
    args = ["taskkill", "/T", "/PID", str(int(pid))]
    if force:
        args.insert(1, "/F")
    creationflags = 0
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=creationflags,
        )
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"
    if proc.returncode == 0:
        return True, ""
    detail = (proc.stderr or proc.stdout or "").strip().splitlines()
    return False, (detail[0] if detail else f"taskkill exit {proc.returncode}")


def kill_process_tree(
    pid: int,
    *,
    grace_s: float = 0.0,
    reason: str = "",
    label: str = "",
) -> dict[str, Any]:
    """Terminate one OS process tree. Never signals our own process or its parent."""
    try:
        p = int(pid or 0)
    except (TypeError, ValueError):
        return {"pid": 0, "ok": False, "error": "invalid pid", "label": label}
    out: dict[str, Any] = {
        "pid": p,
        "label": str(label or "")[:120],
        "reason": str(reason or "")[:120],
        "ok": False,
        "method": "",
        "escalated": False,
        "survivors": [],
        "error": "",
    }
    if p <= 0:
        out["error"] = "invalid pid"
        return out
    if p in _protected_pids():
        out["error"] = "refused: protected pid"
        return out
    if not pid_alive(p):
        out.update({"ok": True, "method": "already_dead"})
        return out

    grace = max(0.0, float(grace_s or 0.0))
    if os.name == "nt":
        if grace > 0.0:
            ok, err = _taskkill(p, force=False)
            if not ok and err:
                out["error"] = err
            deadline = time.monotonic() + grace
            while time.monotonic() < deadline and pid_alive(p):
                time.sleep(0.05)
            out["escalated"] = True
        out["method"] = "taskkill"
        ok, err = _taskkill(p, force=True)
        if err:
            out["error"] = err
        out["ok"] = bool(ok) or not pid_alive(p)
        if pid_alive(p):
            out["survivors"] = [p]
        return out

    descendants = _posix_descendants(p)
    sig = getattr(signal, "SIGTERM", 15)
    if grace > 0.0:
        _signal_posix(p, sig)
        for child in descendants:
            with contextlib.suppress(OSError, ProcessLookupError, PermissionError):
                os.kill(child, sig)
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline and pid_alive(p):
            time.sleep(0.05)
    out["escalated"] = bool(grace > 0.0 and pid_alive(p))
    sigkill = getattr(signal, "SIGKILL", 9)
    # Bottom-up so a parent cannot re-spawn a killed child before it dies itself.
    for child in reversed(descendants):
        with contextlib.suppress(OSError, ProcessLookupError, PermissionError):
            os.kill(child, sigkill)
    _signal_group(p, sigkill)
    with contextlib.suppress(OSError, ProcessLookupError, PermissionError):
        os.kill(p, sigkill)
    out["method"] = "killpg+sigkill"
    deadline = time.monotonic() + max(0.5, grace)
    while time.monotonic() < deadline and pid_alive(p):
        time.sleep(0.02)
    # A zombie has exited (no handles open); reaping stays with whoever spawned it, but it
    # must never be reported as a live survivor that blocks worktree cleanup.
    survivors = [p] if pid_alive(p) else []
    out["survivors"] = survivors
    out["ok"] = not survivors
    if survivors:
        out["error"] = out["error"] or "process survived SIGKILL"
    return out


def kill_lane_processes(
    scope_id: str,
    sessions: Any = (),
    *,
    grace_s: float = 1.0,
    reason: str = "cancelled",
    keep: Any = (),
) -> dict[str, Any]:
    """Kill every registered lane process for a scope and report what survived."""
    keep_set = {int(x) for x in (keep or ()) if str(x).strip().isdigit()}
    targets = lane_process_pids(scope_id, sessions)
    killed: list[dict[str, Any]] = []
    for (sc, cs), pids in targets.items():
        for pid in pids:
            if pid in keep_set:
                continue
            with _LOCK:
                label = str((_LANE_PROCESSES.get((sc, cs), {}).get(pid) or {}).get("label") or "")
            res = kill_process_tree(pid, grace_s=grace_s, reason=reason, label=label)
            res["scope_id"] = sc
            res["session_id"] = cs
            killed.append(res)
            if res.get("ok"):
                unregister_lane_process(sc, cs, pid)
    survivors = [
        {"pid": int(r["pid"]), "scope_id": r.get("scope_id"), "session_id": r.get("session_id")}
        for r in killed
        if r.get("survivors")
    ]
    return {
        "attempted": len(killed),
        "killed": sum(1 for r in killed if r.get("ok")),
        "survivors": survivors,
        "details": killed,
        "sessions_with_live_processes": sorted({str(k[1]) for k in lane_process_pids(scope_id, sessions)}),
    }


def reset_process_registry_for_tests() -> None:
    with _LOCK:
        _LANE_PROCESSES.clear()
