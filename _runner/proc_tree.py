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
* ``sweep_lane_processes`` - the PPID/killpg escape hatch. A headless browser may double-fork /
  ``setsid`` away from its launcher, so a tree kill can no longer find it. Every lane spawn is
  therefore stamped with ``HERMES_SWARM_LANE_ID=<scope_id>:<session_id>`` (and the lane scratch
  dir), and a stop/retire/cancel sweeps processes of our own uid whose environment or cmdline
  carries that lane id - read from ``/proc/<pid>/environ`` on Linux and, on macOS/BSD (which
  have no procfs), from a *single* whole-table ``ps`` read that prints every process's
  environment, matched in Python. One fork per sweep, never one per process. On Windows the same
  containment is a per-lane Job Object with
  ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``, with a tracked-pid tree kill as the documented fallback
  when a process cannot be assigned (it is already inside a job that forbids breakaway).

Nothing here raises: every failure is reported in the returned dict.
"""
from __future__ import annotations

import contextlib
import contextvars
import itertools
import os
import re
import signal
import subprocess
import threading
import time
from typing import Any

_LOCK = threading.RLock()
#: (scope_id, session_id) -> {pid: {"label": str, "registered_ts": float}}
_LANE_PROCESSES: dict[tuple[str, str], dict[int, dict[str, Any]]] = {}
MAX_REGISTERED_PIDS_PER_LANE = 64
#: Orphan adoption window: a registered parent that dies within this window may still own
#: a detached child (``cmd /c start``), whose parent id remains the dead launcher on Windows.
_ORPHAN_ADOPT_WINDOW_S = 900.0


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
            k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
            k32.OpenProcess.restype = ctypes.c_void_p
            handle = k32.OpenProcess(0x1000, False, p)
            if not handle:
                return ctypes.get_last_error() == 5
            k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
            k32.GetExitCodeProcess.restype = ctypes.c_int
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            k32.CloseHandle.restype = ctypes.c_int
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
    """Single-letter process state (``Z`` for a zombie) from ``/proc`` or ``ps``; "" when unknown."""
    try:
        with open(f"/proc/{int(pid)}/stat", "rb") as fh:
            raw = fh.read()
    except OSError:
        raw = b""
    if raw:
        try:
            return raw[raw.rindex(b")") + 2 :].split()[0].decode("ascii", "ignore")
        except (ValueError, IndexError):
            return ""
    # macOS has no /proc; `ps -o stat=` is the portable state probe.
    try:
        proc = subprocess.run(
            ["ps", "-o", "stat=", "-p", str(int(pid))],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    state = (proc.stdout or "").strip()
    return state[:1] if state else ""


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


def child_pids(parent_pid: int) -> list[int]:
    """Live direct children of ``parent_pid`` (works while the parent is already dead).

    On Windows the parent id recorded in the snapshot survives the parent's exit, which is
    what makes a ``cmd /c start``-detached child findable after its launcher is gone.
    """
    try:
        p = int(parent_pid or 0)
    except (TypeError, ValueError):
        return []
    if p <= 0:
        return []
    return _children_map().get(p, [])


def _children_map() -> dict[int, list[int]]:
    """Parent pid -> child pids in one process-table snapshot."""
    rows = _win_process_rows() if os.name == "nt" else _posix_process_rows()
    out: dict[int, list[int]] = {}
    for pid, ppid in rows:
        if pid and ppid:
            out.setdefault(int(ppid), []).append(int(pid))
    return out


def _win_process_rows() -> list[tuple[int, int]]:
    try:
        import ctypes
        from ctypes import wintypes

        class _PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_void_p),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        k32 = _win_kernel32()
        snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        inv_handle = ctypes.c_void_p(-1).value
        if not snap or int(snap) == int(inv_handle):
            return []
        rows: list[tuple[int, int]] = []
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = k32.Process32FirstW(ctypes.c_void_p(int(snap)), ctypes.byref(entry))
            while ok:
                rows.append((int(entry.th32ProcessID), int(entry.th32ParentProcessID)))
                ok = k32.Process32NextW(ctypes.c_void_p(int(snap)), ctypes.byref(entry))
        finally:
            k32.CloseHandle(ctypes.c_void_p(int(snap)))
        return rows
    except Exception:
        return []


def _posix_process_rows() -> list[tuple[int, int]]:
    rows: list[tuple[int, int]] = []
    if os.path.isdir("/proc"):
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
                rows.append((int(name), ppid))
        except OSError:
            rows = []
        if rows:
            return rows
    # macOS has no /proc; `ps -axo pid=,ppid=` is the portable process-table source.
    try:
        proc = subprocess.run(
            ["ps", "-axo", "pid=,ppid="],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return rows
    for line in (proc.stdout or "").splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        try:
            rows.append((int(parts[0]), int(parts[1])))
        except ValueError:
            continue
    return rows


def descendant_pids(
    root_pid: int,
    *,
    max_depth: int = 4,
    max_nodes: int = 64,
    children_map: dict[int, list[int]] | None = None,
) -> list[int]:
    """Every descendant of ``root_pid`` (breadth-first, bounded) — the tree-kill unit."""
    try:
        root = int(root_pid or 0)
    except (TypeError, ValueError):
        return []
    if root <= 0:
        return []
    cmap = children_map if children_map is not None else _children_map()
    out: list[int] = []
    seen: set[int] = {root}
    frontier = [root]
    for _ in range(max(1, int(max_depth or 1))):
        nxt: list[int] = []
        for pid in frontier:
            for child in cmap.get(pid, ()):
                if child in seen:
                    continue
                seen.add(child)
                out.append(child)
                nxt.append(child)
                if len(out) >= max_nodes:
                    return out
        if not nxt:
            break
        frontier = nxt
    return out


def _adopt_detached_children(
    key: tuple[str, str],
    dead_pid: int,
    meta: dict[str, Any],
    children_map: dict[int, list[int]] | None = None,
) -> None:
    """Keep a detached child registered after the launcher it was started from exits.

    ``cmd /c start '' /b python child.py`` returns at once and exits while the child lives on;
    the child still reports a chain of now-dead parents, so its descendants are discoverable
    here and must stay attributed to the lane (the finding's "detached children survive" case).
    """
    try:
        registered_ts = float((meta or {}).get("registered_ts") or 0.0)
    except (TypeError, ValueError):
        return
    if registered_ts and (time.time() - registered_ts) > _ORPHAN_ADOPT_WINDOW_S:
        return
    protected = _protected_pids()
    for child in descendant_pids(dead_pid, children_map=children_map):
        if child in protected or not pid_alive(child):
            continue
        with _LOCK:
            bucket = _LANE_PROCESSES.setdefault(key, {})
            bucket.setdefault(
                child,
                {
                    "label": str(((meta or {}).get("label") or ""))[:120],
                    "registered_ts": time.time(),
                    "detached_from": int(dead_pid),
                },
            )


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
            live = [p for p in list(bucket) if pid_alive(p)]
            dead = [p for p in list(bucket) if p not in live]
            if dead:
                # One process-table snapshot for the whole bucket, not one per dead pid.
                cmap = _children_map()
                for pid in list(dead):
                    meta = dict(bucket.pop(pid, {}) or {})
                    _adopt_detached_children((sc, cs), pid, meta, children_map=cmap)
                live = [p for p in list(bucket) if pid_alive(p)]
            if live:
                out[(sc, cs)] = sorted(live)
    return out


def lane_processes_alive(scope_id: str, sessions: Any = ()) -> bool:
    return bool(lane_process_pids(scope_id, sessions))


def _posix_descendants(root_pid: int) -> list[int]:
    """Descendants of ``root_pid`` from the portable process table (best effort)."""
    children: dict[int, list[int]] = {}
    for pid, ppid in _posix_process_rows():
        children.setdefault(ppid, []).append(pid)
    return descendant_pids(root_pid, max_depth=8, max_nodes=256, children_map=children)


_killpg = getattr(os, "killpg", None)
_getpgid = getattr(os, "getpgid", None)


def _signal_group(pid: int, sig: int) -> None:
    """Signal the process group (POSIX) so a shell's children die with it.

    Never signal our own group: a lane child started without its own session shares
    the gateway/test-runner group, and ``killpg`` there would take the host down with
    it. In that case the caller still kills the individual pid and descendants.
    """
    if callable(_killpg) and callable(_getpgid):
        try:
            target_pgid = _getpgid(pid)
            own_pgid = _getpgid(0)
        except (OSError, ProcessLookupError, PermissionError):
            return
        if target_pgid == own_pgid:
            return
        with contextlib.suppress(OSError, ProcessLookupError, PermissionError):
            _killpg(target_pgid, sig)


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
        with _capture_suppressed():
            proc = subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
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
    sweep: bool = True,
) -> dict[str, Any]:
    """Kill every registered lane process for a scope (and sweep what escaped the tree)."""
    keep_set = {int(x) for x in (keep or ()) if str(x).strip().isdigit()}
    # v28 Wave 28.1B: nothing registers a spawn any more, so the kill is where attribution is
    # *collected* — one marker scan (bounded, selection-cached) turns the lane env the host
    # injected into registered pids, which then get the exact tree kill and, on Windows, the
    # lane's Job Object. The sweep below still runs for anything that escaped the tree.
    if str(scope_id or "").strip():
        # Never raises; a failure here is reported in the returned kill report's sweep half.
        adopt_lane_processes(scope_id, sessions)
    targets = lane_process_pids(scope_id, sessions)
    killed: list[dict[str, Any]] = []
    attempted_pids: set[int] = set()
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
            attempted_pids.add(int(pid))
            if res.get("ok"):
                unregister_lane_process(sc, cs, pid)
    # OS-05b: a detached (setsid / double-fork) grandchild is no longer reachable through its
    # launcher's PPID or process group. Sweep it by the lane marker it inherited instead.
    sweep_report: dict[str, Any] = {}
    if sweep:
        sweep_report = sweep_lane_processes(
            scope_id,
            sessions,
            reason=reason,
            grace_s=grace_s,
            keep=keep_set | attempted_pids,
        )
    details = [*killed, *(sweep_report.get("details") or [])]
    survivors = [
        {"pid": int(r["pid"]), "scope_id": r.get("scope_id"), "session_id": r.get("session_id")}
        for r in details
        if r.get("survivors")
    ]
    return {
        "attempted": len(details),
        "killed": sum(1 for r in details if r.get("ok")),
        "survivors": survivors,
        "details": details,
        "swept": int(sweep_report.get("killed") or 0),
        "sweep": sweep_report,
        "sessions_with_live_processes": sorted({str(k[1]) for k in lane_process_pids(scope_id, sessions)}),
    }


# ---------------------------------------------------------------------------
# Lane run binding & env-marker attribution (OS-05, v28 Wave 28.1B)
# ---------------------------------------------------------------------------
# ``register_lane_process`` needs a caller. A lane's shell/browser is spawned by the host's own
# tool backends, so a plugin cannot wrap the tool entry point without touching core — and the
# previous answer, a process-wide ``subprocess.Popen.__init__`` patch, is a core override
# (Catalog Rule 9): it ran inside *every* subprocess the host created, needed a re-arm dance
# across plugin package aliases, and could not be proven live.
#
# v28 Wave 28.1B therefore attributes by the child **environment**, which the host itself
# propagates: ``ctx.register_session_env`` makes Hermes resolve ``SWARM_LANE_ID`` (plus the
# lane's workspace root, dev ports, lease dir and ssh options) for every ``terminal``,
# background and ``execute_code`` child of that session, and the marker is then read back
# from ``/proc/<pid>/environ`` (POSIX) or the target's PEB (Windows) at sweep time. Nothing is
# patched, nothing is guessed: a process without the marker is not a lane process.
#
# TOOL-07 still holds: attribution is *evidence only*, in order: the lease bound to this
# thread, the lane ContextVar (inherited by asyncio tasks and executor hops), and the env
# marker. "This process has exactly one active lane, so a spawn must be its" stays gone.
_CAPTURE_LOCK = threading.RLock()
_LANE_BINDING = threading.local()  # .leases: list[str], .cv_tokens: list[contextvars.Token]
_ACTIVE_LANES: dict[str, dict[str, Any]] = {}
_LEASE_SEQ = itertools.count(1)


def _lane_context() -> contextvars.ContextVar[tuple[tuple[str, str], ...]]:
    """The lane ContextVar (created once per module, tolerant of a reloaded module)."""
    global _LANE_CONTEXT
    if _LANE_CONTEXT is None:
        _LANE_CONTEXT = contextvars.ContextVar("hermes_swarm_lane_context", default=())
    return _LANE_CONTEXT


_LANE_CONTEXT: contextvars.ContextVar[tuple[tuple[str, str], ...]] | None = None
#: Upper bound on how long one lane lease may stay open (a turn that never reached its finally).
MAX_LANE_LEASE_S = 6 * 3600.0


@contextlib.contextmanager
def _capture_suppressed():
    """Legacy no-op seam: nothing is captured process-wide since v28 Wave 28.1B.

    ``_taskkill``/``_run_probe`` still wrap their own helper spawns in it, so the intent
    ("this child is the plugin's own bookkeeping, never lane work") stays explicit and a
    future capture seam cannot silently start registering kill helpers.
    """
    yield


def _spawn_label(args: Any, kwargs: Any = None) -> str:
    """Short human label for a spawned command (executable + first argument)."""
    try:
        cmd = args[0] if args else (kwargs or {}).get("args")
        if isinstance(cmd, (list, tuple)):
            parts = [str(p).strip() for p in cmd[:2] if str(p or "").strip()]
            if parts:
                parts[0] = os.path.basename(parts[0]) or parts[0]
            label = " ".join(parts)
        else:
            label = (str(cmd or "").strip().splitlines() or [""])[0]
        return label[:60]
    except Exception:
        return ""


def _context_lane() -> tuple[str, str] | None:
    """The lane carried by the current context / task (set by ``begin_lane_run``)."""
    try:
        stack = _lane_context().get()
    except Exception:
        return None
    if not stack:
        return None
    scope_id, session_id = stack[-1]
    scope_id, session_id = str(scope_id or ""), str(session_id or "")
    if not scope_id:
        return None
    return scope_id, session_id


def _env_lane() -> tuple[str, str] | None:
    """The lane this *process* was started for (``SWARM_LANE_ID`` / legacy marker)."""
    raw = ""
    try:
        for name in LANE_MARKER_NAMES:
            raw = str(os.environ.get(name, "") or "").strip()
            if raw:
                break
    except Exception:
        return None
    if not raw:
        return None
    scope_id, _, session_id = raw.partition(":")
    scope_id = scope_id.strip()
    if not scope_id:
        return None
    return scope_id, session_id.strip()


def _bound_lane() -> tuple[str, str] | None:
    """The lane this thread's spawns belong to, or None when it cannot be attributed.

    TOOL-07: only positive evidence attributes a process. ``len(_ACTIVE_LANES) == 1`` is *not*
    evidence — it is a guess that turns any unrelated subprocess in the host process into lane
    work the moment a single lane is running.
    """
    stack = list(getattr(_LANE_BINDING, "leases", []) or [])
    with _CAPTURE_LOCK:
        for lease in reversed(stack):
            rec = _ACTIVE_LANES.get(lease)
            if rec:
                return str(rec.get("scope_id") or ""), str(rec.get("session_id") or "")
    ctx = _context_lane()
    if ctx is not None:
        return ctx
    return _env_lane()


# ---------------------------------------------------------------------------
# Lane environment registry + ``ctx.register_session_env`` resolver
# ---------------------------------------------------------------------------
# The seven names the plugin declares to the host. Never a reserved ``HERMES_*`` name:
# ``register_session_env`` refuses that (those belong to core), so the lane marker it exports is
# ``SWARM_LANE_ID``; ``HERMES_SWARM_LANE_ID`` stays the *legacy/inherited* marker that a lane's
# own child process still carries, and the sweeps accept either.
LANE_ENV_NAMES: tuple[str, ...] = (
    "SWARM_LANE_ID",
    "SWARM_WORKSPACE_ROOT",
    "SWARM_PORT",
    "SWARM_PORT_EXTRA",
    "SWARM_DEV_URL",
    "SWARM_LEASE_DIR",
    "SWARM_SSH_OPTS",
)
#: The lane marker core injects into every tool child of a session (``_env_key`` upper-cases on
#: Windows, so matching stays case-insensitive there).
SWARM_LANE_ID_ENV = "SWARM_LANE_ID"
_LANE_ENV_LOCK = threading.RLock()
#: session_id -> {name: value} (frozen dicts: readers never need the lock)
_LANE_ENV: dict[str, dict[str, str]] = {}
#: conversation_id -> {name: value}: a compaction-rotated session keeps its lane identity
_LANE_ENV_BY_CONVERSATION: dict[str, dict[str, str]] = {}
#: session_id -> conversation_id (the compression-lineage root the host reports)
_CONVERSATION_OF_SESSION: dict[str, str] = {}
MAX_LANE_ENV_ENTRIES = 8192


def _clean_lane_env(env: Any) -> dict[str, str]:
    """Only the declared ``SWARM_*`` names, values coerced to ``str`` (``""`` means unset)."""
    out: dict[str, str] = {}
    if not isinstance(env, dict):
        return out
    for name in LANE_ENV_NAMES:
        val = env.get(name)
        if val is None:
            continue
        text = str(val).strip()
        if text:
            out[name] = text
    return out


def own_process_lane_env() -> dict[str, str]:
    """The lane vars this *process* was started with (the lane's own child agent case)."""
    out: dict[str, str] = {}
    try:
        raw = {str(k): str(v) for k, v in os.environ.items()}
    except Exception:
        return out
    for name in LANE_ENV_NAMES:
        val = raw.get(name)
        if val is None and os.name == "nt":
            val = raw.get(name.upper())
        if val is not None and str(val).strip():
            out[name] = str(val).strip()
    return out


def _publish_conversation_room(session_id: str, conversation_id: str, *, forget: bool = False) -> None:
    """Mirror the conversation binding into the session-map room registry.

    The lane env lives here (the sweep reads it) and room routing lives in
    ``_hooks/session_maps``; publishing keeps the two from disagreeing after a compaction
    rotation. Loaded lazily through the facade so ``_runner`` never imports ``_hooks``.
    """
    if not session_id or not conversation_id:
        return
    try:
        from .state import _load_plugin_sibling

        rs = _load_plugin_sibling("runtime_state", required=False)
        if rs is None:
            return
        if forget:
            forget_fn = getattr(rs, "_forget_conversation_rooms", None)
            if callable(forget_fn):
                forget_fn(session_id, conversation_id=conversation_id)
            return
        bind_fn = getattr(rs, "_bind_conversation_room", None)
        if callable(bind_fn):
            bind_fn(session_id, conversation_id)
    except Exception:
        return


def register_lane_env(
    scope_id: str,
    session_id: str,
    env: Any = None,
    *,
    conversation_id: str = "",
) -> dict[str, str]:
    """Bind a lane's ``SWARM_*`` values to ``session_id`` (and its conversation root).

    Seeded from this process's own lane env so a lane's child agent keeps the workspace/ports it
    was launched with, then overlaid with ``env``. ``SWARM_LANE_ID`` is always derived from
    ``(scope_id, session_id)`` so a caller cannot drift from the sweep's marker. Empty values are
    dropped, never injected as empty strings (a ``""`` would look like a valid lane id downstream).
    """
    sid = str(session_id or "").strip()
    sc = str(scope_id or "").strip()
    if not sid or not sc:
        return {}
    values = own_process_lane_env()
    values.update(_clean_lane_env(env))
    marker = lane_id(sc, sid)
    if marker:
        values[SWARM_LANE_ID_ENV] = marker
    conv = str(conversation_id or "").strip()
    frozen = {k: str(v) for k, v in values.items() if str(v or "").strip()}
    with _LANE_ENV_LOCK:
        _LANE_ENV[sid] = frozen
        if conv:
            _CONVERSATION_OF_SESSION[sid] = conv
            _LANE_ENV_BY_CONVERSATION[conv] = frozen
        while len(_LANE_ENV) > MAX_LANE_ENV_ENTRIES:
            _LANE_ENV.pop(next(iter(_LANE_ENV)), None)
        while len(_LANE_ENV_BY_CONVERSATION) > MAX_LANE_ENV_ENTRIES:
            _LANE_ENV_BY_CONVERSATION.pop(next(iter(_LANE_ENV_BY_CONVERSATION)), None)
        while len(_CONVERSATION_OF_SESSION) > MAX_LANE_ENV_ENTRIES:
            _CONVERSATION_OF_SESSION.pop(next(iter(_CONVERSATION_OF_SESSION)), None)
    if conv:
        _publish_conversation_room(sid, conv)
    return dict(frozen)


def clear_lane_env(session_id: str = "", *, conversation_id: str = "") -> int:
    """Drop a session's (or a conversation's) lane env; returns how many bindings were removed."""
    sid = str(session_id or "").strip()
    conv = str(conversation_id or "").strip()
    removed = 0
    with _LANE_ENV_LOCK:
        if sid:
            if _LANE_ENV.pop(sid, None) is not None:
                removed += 1
            conv = conv or str(_CONVERSATION_OF_SESSION.pop(sid, "") or "")
            _LANE_ENV_BY_CONVERSATION.pop(sid, None)
        if conv:
            for key in [k for k, v in _CONVERSATION_OF_SESSION.items() if v == conv]:
                _CONVERSATION_OF_SESSION.pop(key, None)
                if _LANE_ENV.pop(key, None) is not None:
                    removed += 1
            if _LANE_ENV_BY_CONVERSATION.pop(conv, None) is not None:
                removed += 1
    if removed and conv and sid:
        _publish_conversation_room(sid, conv, forget=True)
    return removed


def conversation_of_session(session_id: str) -> str:
    """The conversation root recorded for ``session_id`` (``""`` when none was ever seen)."""
    sid = str(session_id or "").strip()
    if not sid:
        return ""
    return str(_CONVERSATION_OF_SESSION.get(sid) or "")


def session_lane_env(session_id: str) -> dict[str, str]:
    """``session_id`` -> its lane's ``SWARM_*`` values. Pure dict reads: well under 0.1 ms.

    Resolution order, each a single dict lookup:

    1. the session itself (bound at spawn/lease open),
    2. the session's conversation root (a compaction-rotated id keeps the lane),
    3. this process's own lane env, when the question is about *this* session.

    ``{}`` means "this session is not a lane" — the host then injects nothing at all.
    """
    sid = str(session_id or "").strip()
    if not sid:
        return {}
    found = _LANE_ENV.get(sid)
    if found is not None:
        return dict(found)
    conv = _CONVERSATION_OF_SESSION.get(sid)
    if conv:
        shared = _LANE_ENV_BY_CONVERSATION.get(conv)
        if shared is not None:
            return dict(shared)
    own = own_process_lane_env()
    if not own.get(SWARM_LANE_ID_ENV):
        return {}
    try:
        process_sid = str(os.environ.get("HERMES_SESSION_ID") or "").strip()
    except Exception:
        process_sid = ""
    # Only answer for the session this process IS; a child must never relabel a sibling's tools.
    if process_sid and process_sid != sid:
        return {}
    return own


def lane_env_resolver(session_id: str) -> dict[str, str] | None:
    """``ctx.register_session_env`` resolver: the lane values for one session, or ``None``."""
    try:
        values = session_lane_env(session_id)
    except Exception:
        return None
    return values or None


def lane_env_snapshot() -> dict[str, dict[str, str]]:
    """Diagnostic copy of the lane env bindings (tests, ``/swarm doctor``)."""
    with _LANE_ENV_LOCK:
        return {k: dict(v) for k, v in _LANE_ENV.items()}


def spawn_capture_active() -> bool:
    """Always ``False``: since v28 Wave 28.1B no process-wide ``Popen`` patch exists.

    Kept as an explicit answer (instead of deleting the name) so a caller that probed the old
    seam reads "not patched" rather than tripping over a missing attribute.
    """
    return False


#: The stock ``subprocess.Popen.__init__`` this module imported at load: identity is the proof
#: that nothing (this plugin included) patched it process-wide.
_STOCK_POPEN_INIT = subprocess.Popen.__init__


def popen_patch_installed() -> bool:
    """True when *anything* replaced the stock ``subprocess.Popen.__init__`` (Catalog Rule 9)."""
    try:
        return subprocess.Popen.__init__ is not _STOCK_POPEN_INIT
    except Exception:
        return False


def adopt_lane_processes(
    scope_id: str,
    sessions: Any = (),
    *,
    assign_job: bool = True,
) -> dict[str, Any]:
    """Find lane processes by their env marker and take ownership of them for clean cleanup.

    The replacement for the removed spawn-time patch, using no third-party dependency:

    * POSIX — one ``/proc`` directory listing plus an ``environ`` read per own-uid pid (or a
      single whole-table ``ps -axeww`` on macOS/BSD), matching ``SWARM_LANE_ID`` /
      ``HERMES_SWARM_LANE_ID``; every match is registered against its lane so a later
      cancel/close kills the exact tree it belongs to.
    * Windows — the same marker is read from each candidate's PEB, and each match is assigned to
      the lane's Job Object (``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``) so closing the job kills the
      whole helper subtree, including a detached grandchild.

    Never raises: every failure is reported in the returned dict.
    """
    sid = str(scope_id or "").strip()
    out: dict[str, Any] = {
        "scope_id": sid,
        "adopted": [],
        "method": "",
        "job_assigned": 0,
        "error": "",
    }
    if not sid:
        out["error"] = "no scope_id"
        return out
    lane_ids, prefix = _sweep_selection(sid, sessions)
    if not lane_ids and not prefix:
        out["error"] = "no lane selected"
        return out
    try:
        if os.name == "nt":
            out["method"] = "job_object+env"
            found: list[tuple[str, int]] = []
            with _SWEEP_LOCK:
                tracked = [
                    (lid, int(pid))
                    for lid, pids in _WIN_LANE_PIDS.items()
                    if lid in lane_ids or (prefix and lid.startswith(prefix))
                    for pid in pids
                ]
            found.extend(tracked)
            for pid in _win_lane_pids(lane_ids, prefix, fresh=True):
                lid = _win_marker_lane(pid, lane_ids, prefix) or next(iter(lane_ids), prefix.rstrip(":"))
                found.append((lid, pid))
            for lid, pid in found:
                lscope, _, lsession = lid.partition(":")
                if not register_lane_process(lscope or sid, lsession, pid, label="lane-adopted"):
                    continue
                if assign_job and _win_assign_lane_job((lscope or sid, lsession), pid):
                    out["job_assigned"] += 1
                out["adopted"].append({"pid": int(pid), "lane_id": lid})
            return out
        out["method"] = "proc_environ" if _proc_available() else "ps_environ"
        scratch = _sweep_scratch(sid, sessions)
        for pid in _posix_lane_pids(lane_ids, prefix, scratch, max_age_s=0.0):
            lid = _posix_marker_lane(pid, lane_ids, prefix)
            lscope, _, lsession = lid.partition(":") if lid else (sid, "", "")
            if not register_lane_process(lscope or sid, lsession, pid, label="lane-adopted"):
                continue
            out["adopted"].append({"pid": int(pid), "lane_id": lid})
    except Exception as exc:  # never break a stop/close on an adoption sweep
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def begin_lane_run(
    scope_id: str,
    session_id: str,
    *,
    run_token: int = 0,
    label: str = "",
    env: Any = None,
    conversation_id: str = "",
) -> str:
    """Open the OS process lease for one lane turn and return its lease id.

    The lease is the *attribution* half (which lane a diagnostic belongs to); the **cleanup**
    half is the lane env this call binds for ``session_id``, which the host injects into every
    tool child of the session, so a cancel/close can find the lane's processes without any
    process-wide ``Popen`` patch (v28 Wave 28.1B).
    """
    try:
        tok = int(run_token or 0)
    except (TypeError, ValueError):
        tok = 0
    lease = f"lease-{os.getpid()}-{next(_LEASE_SEQ)}"
    rec = {
        "scope_id": str(scope_id or ""),
        "session_id": str(session_id or ""),
        "run_token": tok,
        "label": str(label or "")[:80],
        "ts": time.time(),
        "thread": threading.get_ident(),
    }
    with _CAPTURE_LOCK:
        # A lease that outlived its turn (process killed mid-`run`, no finally) must not stay
        # authoritative forever; anything older than the cap is abandoned, not trusted.
        cutoff = time.time() - MAX_LANE_LEASE_S
        for stale in [k for k, v in _ACTIVE_LANES.items() if float(v.get("ts") or 0.0) < cutoff]:
            _ACTIVE_LANES.pop(stale, None)
        _ACTIVE_LANES[lease] = rec
    stack = getattr(_LANE_BINDING, "leases", None)
    if not isinstance(stack, list):
        stack = []
        _LANE_BINDING.leases = stack
    stack.append(lease)
    # TOOL-07: carry the same identity in a ContextVar, so an asyncio task or an executor hop
    # spawned from this turn still attributes its subprocesses to this lane.
    toks = getattr(_LANE_BINDING, "cv_tokens", None)
    if not isinstance(toks, list):
        toks = []
        _LANE_BINDING.cv_tokens = toks
    with contextlib.suppress(Exception):
        toks.append(_lane_context().set((*_lane_context().get(), (rec["scope_id"], rec["session_id"]))))
    # The cleanup half: bind this lane's SWARM_* env for the session so the host injects the
    # marker into every tool child. Attribution (above) is evidence; this is what a sweep finds.
    with contextlib.suppress(Exception):
        register_lane_env(rec["scope_id"], rec["session_id"], env, conversation_id=conversation_id)
    return lease


def _drop_lane_state_locked(lid: str, sid: str = "", cs: str = "") -> int:
    """Atomically drop per-lane Win32 tracking dicts and return any Job handle to close."""
    if sid and cs:
        with _LOCK:
            _LANE_PROCESSES.pop((sid, cs), None)
    with _SWEEP_LOCK:
        _WIN_LANE_PIDS.pop(lid, None)
        return int(_WIN_JOBS.pop(lid, 0) or 0)


def end_lane_run(scope_id: str, session_id: str, *, lease: str = "") -> dict[str, Any]:
    """Close the lane's process lease: unbind the thread and prune what already exited.

    Live processes stay registered on purpose — a background server a lane left running still
    writes into that lane's paths, so scope close/cancel must be able to kill it.
    """
    sid = str(scope_id or "")
    cs = str(session_id or "")
    removed: dict[str, Any] = {}
    with _CAPTURE_LOCK:
        key = str(lease or "")
        if key not in _ACTIVE_LANES:
            candidates = [k for k, v in _ACTIVE_LANES.items() if v.get("scope_id") == sid and v.get("session_id") == cs]
            key = candidates[-1] if candidates else ""
        if key:
            removed = dict(_ACTIVE_LANES.pop(key, {}) or {})
        stack = getattr(_LANE_BINDING, "leases", None)
        if isinstance(stack, list) and key in stack:
            stack.remove(key)
    toks = getattr(_LANE_BINDING, "cv_tokens", None)
    if isinstance(toks, list) and toks:
        with contextlib.suppress(Exception):
            _lane_context().reset(toks.pop())
    pruned = 0
    with _LOCK:
        bucket = _LANE_PROCESSES.get((sid, cs)) or {}
        for pid in list(bucket):
            if not pid_alive(pid):
                meta = dict(bucket.pop(pid, {}) or {})
                _adopt_detached_children((sid, cs), pid, meta)
                pruned += 1
        has_live = bool(bucket)
        if not has_live:
            _LANE_PROCESSES.pop((sid, cs), None)
    if not has_live and os.name == "nt":
        lid = lane_id(sid, cs)
        job_to_close = 0
        with _SWEEP_LOCK:
            tracked_pids = list(_WIN_LANE_PIDS.get(lid) or ())
            still_alive = any(pid_alive(p) for p in tracked_pids)
        if not still_alive:
            job_to_close = _drop_lane_state_locked(lid, sid, cs)
        if job_to_close:
            _win_close_job(job_to_close)
    if not has_live:
        forget_lane_scratch(sid, cs)
    return {
        "lease": key,
        "scope_id": sid,
        "session_id": cs,
        "run_token": int(removed.get("run_token") or 0),
        "pruned": pruned,
        "closed": bool(key),
    }


def active_lane_runs() -> dict[str, dict[str, Any]]:
    """Snapshot of open lane process leases (diagnostics/tests)."""
    with _CAPTURE_LOCK:
        return {k: dict(v) for k, v in _ACTIVE_LANES.items()}


def reset_process_registry_for_tests() -> None:
    with _CAPTURE_LOCK:
        _ACTIVE_LANES.clear()
        _LANE_BINDING.leases = []
        with contextlib.suppress(Exception):
            _LANE_BINDING.cv_tokens = []
            _lane_context().set(())
    with _LANE_ENV_LOCK:
        _LANE_ENV.clear()
        _LANE_ENV_BY_CONVERSATION.clear()
        _CONVERSATION_OF_SESSION.clear()
    with _LOCK:
        _LANE_PROCESSES.clear()
    with _SWEEP_LOCK:
        _LANE_SCRATCH.clear()
        _SCOPE_SCRATCH.clear()
        _WIN_LANE_PIDS.clear()
        _SELECTION_CACHE.clear()
        _WIN_SELECTION_CACHE.clear()
        for handle in list(_WIN_JOBS.values()):
            with contextlib.suppress(Exception):
                _win_close_job(handle)
        _WIN_JOBS.clear()


# ---------------------------------------------------------------------------
# Lane identity: env marker, scratch dirs, and the detached-process sweep (OS-05b)
# ---------------------------------------------------------------------------
# The confirmed gap: a lane-started headless Chrome survives ``/swarm stop``. Chrome can
# double-fork/``setsid``, so neither the recorded PPID chain (``child_pids``) nor ``killpg`` on
# the launcher's group reaches it once it has escaped. Process *ownership* therefore travels in
# the environment: every lane spawn carries
#
#     HERMES_SWARM_LANE_ID=<scope_id>:<session_id>
#     HERMES_SWARM_LANE_SCRATCH=<lane scratch dir>   (when the lane has one)
#
# which every ``exec`` in the chain inherits. A stop/retire/cancel then scans processes of our
# own uid for that marker (``/proc/<pid>/environ`` on Linux; a *single* whole-table
# ``ps axeww -o pid=,uid=,stat=,command=`` read on macOS/BSD, which prints every process's
# environment and is matched in Python, never one ``ps`` fork per process) or for the lane
# scratch dir in the process's command line / cwd, and kills them. Only the lane's own marker
# matches, so an ordinary process started by the same user, or another lane in the same scope,
# is untouched. A pid whose environment cannot be read yields no evidence and is never killed.
# Windows has no ``/proc``: the same marker is read out of the target's PEB (see
# ``_win_lane_env_blocks``), and a per-lane Job Object with KILL_ON_JOB_CLOSE is the fast path
# that also contains anything a POSIX-looking tree kill would miss.
_SWEEP_LOCK = threading.RLock()
LANE_ID_ENV = "HERMES_SWARM_LANE_ID"
LANE_SCRATCH_ENV = "HERMES_SWARM_LANE_SCRATCH"
#: (scope, session) -> scratch dirs that lane's commands run in.
_LANE_SCRATCH: dict[tuple[str, str], set[str]] = {}
#: scope -> scratch dirs (used for a scope-wide sweep when the session is not known).
_SCOPE_SCRATCH: dict[str, set[str]] = {}
#: lane id -> PIDs spawned for that lane on Windows (job-assigned or tracked for the fallback).
_WIN_LANE_PIDS: dict[str, set[int]] = {}
#: lane id -> Job Object handle (Windows containment; killed/closed on stop and at shutdown).
_WIN_JOBS: dict[str, int] = {}
#: Shortest scratch path we will trust as a cmdline/cwd match (never match a bare ``/tmp``).
_MIN_SCRATCH_MATCH_LEN = 12
_ENVIRON_READ_LIMIT = 256 * 1024
#: Upper bound on one PEB environment read on Windows. The read stops at the environment's own
#: allocation boundary, so this is a ceiling, not a per-process cost.
_WIN_ENVIRON_READ_CAP = 128 * 1024
_MAX_SWEEP_PIDS = 512
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
#: Deliberately NOT ``SILENT_BREAKAWAY_OK``: that flag makes a job member's children
#: *not* join the job, which is exactly how a detached grandchild escaped the kill in the
#: lab. Inheriting the job is what makes a stop reach a setsid/detached descendant; a child
#: that explicitly asks to break away instead fails to start, and lanes whose spawn cannot
#: be assigned a job at all fall back to the tracked-pid taskkill /T sweep.
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9


def lane_id(scope_id: str, session_id: str = "") -> str:
    """Canonical lane marker value ``<scope_id>:<session_id>`` (``""`` without a scope)."""
    sid = str(scope_id or "").strip()
    if not sid:
        return ""
    return f"{sid}:{str(session_id or '').strip()}"


def _lane_scope_prefix(scope_id: str) -> str:
    sid = str(scope_id or "").strip()
    return f"{sid}:" if sid else ""


_LANE_SCRATCH_MAX = 4096
_SCOPE_SCRATCH_MAX = 1024


def register_lane_scratch(scope_id: str, session_id: str, path: str) -> bool:
    """Remember a lane scratch dir so a sweep can match a process by where it works."""
    sid = str(scope_id or "").strip()
    clean = str(path or "").strip().rstrip("/\\")
    if not sid or len(clean) < _MIN_SCRATCH_MATCH_LEN:
        return False
    cs = str(session_id or "").strip()
    with _SWEEP_LOCK:
        if cs:
            if (sid, cs) not in _LANE_SCRATCH and len(_LANE_SCRATCH) >= _LANE_SCRATCH_MAX:
                _LANE_SCRATCH.pop(next(iter(_LANE_SCRATCH)), None)
            _LANE_SCRATCH.setdefault((sid, cs), set()).add(clean)
        if sid not in _SCOPE_SCRATCH and len(_SCOPE_SCRATCH) >= _SCOPE_SCRATCH_MAX:
            _SCOPE_SCRATCH.pop(next(iter(_SCOPE_SCRATCH)), None)
        _SCOPE_SCRATCH.setdefault(sid, set()).add(clean)
    return True


def forget_lane_scratch(scope_id: str, session_id: str) -> int:
    """Drop cached scratch directories for a finished lane (and scope once last lane exits)."""
    sid = str(scope_id or "").strip()
    cs = str(session_id or "").strip()
    if not (sid and cs):
        return 0
    with _SWEEP_LOCK:
        removed = _LANE_SCRATCH.pop((sid, cs), None)
        if not any(k[0] == sid for k in _LANE_SCRATCH):
            _SCOPE_SCRATCH.pop(sid, None)
        return len(removed) if removed else 0


def forget_scope_scratch(scope_id: str) -> int:
    """Drop all cached scratch directories for a closed/cancelled scope (LEAK-06)."""
    sid = str(scope_id or "").strip()
    if not sid:
        return 0
    with _SWEEP_LOCK:
        n = len(_SCOPE_SCRATCH.pop(sid, None) or ())
        for k in [k for k in _LANE_SCRATCH if k[0] == sid]:
            n += len(_LANE_SCRATCH.pop(k, None) or ())
        return n


def lane_scratch_dirs(scope_id: str, session_id: str = "") -> list[str]:
    sid = str(scope_id or "").strip()
    cs = str(session_id or "").strip()
    with _SWEEP_LOCK:
        if cs:
            return sorted(_LANE_SCRATCH.get((sid, cs), set()))
        return sorted(_SCOPE_SCRATCH.get(sid, set()))


_WIN_KERNEL32_CACHE: Any = None
_WIN_NTDLL_CACHE: Any = None


def _configure_win_kernel32(k32: Any) -> Any:
    import ctypes
    from ctypes import wintypes

    for name, argtypes, restype in (
        ("CreateToolhelp32Snapshot", [wintypes.DWORD, wintypes.DWORD], ctypes.c_void_p),
        ("Process32FirstW", [ctypes.c_void_p, ctypes.c_void_p], wintypes.BOOL),
        ("Process32NextW", [ctypes.c_void_p, ctypes.c_void_p], wintypes.BOOL),
        ("CreateJobObjectW", [ctypes.c_void_p, wintypes.LPCWSTR], ctypes.c_void_p),
        ("SetInformationJobObject", [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL),
        ("AssignProcessToJobObject", [ctypes.c_void_p, ctypes.c_void_p], wintypes.BOOL),
        ("TerminateJobObject", [ctypes.c_void_p, wintypes.UINT], wintypes.BOOL),
        ("OpenProcess", [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], ctypes.c_void_p),
        ("GetExitCodeProcess", [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL),
        ("CloseHandle", [ctypes.c_void_p], wintypes.BOOL),
    ):
        with contextlib.suppress(AttributeError, TypeError):
            fn = getattr(k32, name)
            fn.argtypes = argtypes
            fn.restype = restype
    return k32


def _win_kernel32() -> Any:
    global _WIN_KERNEL32_CACHE
    if _WIN_KERNEL32_CACHE is not None:
        return _WIN_KERNEL32_CACHE
    import ctypes

    k32 = _configure_win_kernel32(ctypes.WinDLL("kernel32", use_last_error=True))
    _WIN_KERNEL32_CACHE = k32
    return k32


def _win_ntdll() -> Any:
    global _WIN_NTDLL_CACHE
    if _WIN_NTDLL_CACHE is not None:
        return _WIN_NTDLL_CACHE
    import ctypes
    from ctypes import wintypes

    ntdll = ctypes.WinDLL("ntdll")
    with contextlib.suppress(AttributeError, TypeError):
        fn = ntdll.NtQueryInformationProcess
        fn.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.ULONG,
            ctypes.POINTER(wintypes.ULONG),
        ]
        fn.restype = ctypes.c_long
    _WIN_NTDLL_CACHE = ntdll
    return ntdll


def _win_job_for_lane(lid: str) -> int:
    """Create (once) the lane's Job Object with KILL_ON_JOB_CLOSE and return its handle."""
    with _SWEEP_LOCK:
        handle = _WIN_JOBS.get(lid, 0)
        if handle:
            return handle
    import ctypes
    from ctypes import wintypes

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class _BASIC_LIMIT(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _EXTENDED_LIMIT(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BASIC_LIMIT),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    with _SWEEP_LOCK:
        existing = _WIN_JOBS.get(lid, 0)
        if existing:
            return existing
    k32 = _win_kernel32()
    handle = int(k32.CreateJobObjectW(None, None) or 0)
    if not handle:
        return 0
    info = _EXTENDED_LIMIT()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = bool(
        k32.SetInformationJobObject(
            ctypes.c_void_p(handle),
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(_EXTENDED_LIMIT),
        )
    )
    if not ok:
        with contextlib.suppress(Exception):
            k32.CloseHandle(ctypes.c_void_p(handle))
        return 0
    duplicate_handle = 0
    warn_count = 0
    with _SWEEP_LOCK:
        existing = _WIN_JOBS.get(lid, 0)
        if existing:
            duplicate_handle = handle
            handle = existing
        else:
            _WIN_JOBS[lid] = handle
            if len(_WIN_JOBS) > 256:
                warn_count = len(_WIN_JOBS)
    if duplicate_handle:
        _win_close_job(duplicate_handle)
    if warn_count:
        import logging as _logging

        _logging.getLogger("hermes_swarm.proc_tree").warning(
            "proc_tree: _WIN_JOBS reached %d handles (expected <=256)", warn_count
        )
    return handle


def _win_assign_lane_job(lane: tuple[str, str], pid: int) -> bool:
    """Track a freshly spawned lane process and put it in its lane Job Object (best effort)."""
    if os.name != "nt":
        return False
    lid = lane_id(lane[0], lane[1])
    if not lid or int(pid or 0) <= 0 or int(pid) in _protected_pids():
        return False
    # Track the pid even when assignment is refused: the taskkill /T sweep needs it then.
    with _SWEEP_LOCK:
        _WIN_LANE_PIDS.setdefault(lid, set()).add(int(pid))
    try:
        import ctypes

        handle = _win_job_for_lane(lid)
        if not handle:
            return False
        k32 = _win_kernel32()
        k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        k32.OpenProcess.restype = ctypes.c_void_p
        proc_handle = k32.OpenProcess(0x0100 | 0x0001, False, int(pid))  # SET_QUOTA | TERMINATE
        if not proc_handle:
            return False
        try:
            return bool(k32.AssignProcessToJobObject(ctypes.c_void_p(handle), ctypes.c_void_p(proc_handle)))
        finally:
            with contextlib.suppress(Exception):
                k32.CloseHandle(ctypes.c_void_p(proc_handle))
    except Exception:
        return False


def _win_close_job(handle: int) -> None:
    if os.name != "nt" or not handle:
        return
    import ctypes

    with contextlib.suppress(Exception):
        _win_kernel32().CloseHandle(ctypes.c_void_p(int(handle)))


def _win_terminate_job(handle: int) -> bool:
    """Terminate every process in a lane Job Object, then close the handle."""
    if os.name != "nt" or not handle:
        return False
    import ctypes

    ok = False
    try:
        ok = bool(_win_kernel32().TerminateJobObject(ctypes.c_void_p(int(handle)), 1))
    except Exception:
        ok = False
    _win_close_job(handle)
    return ok


def _win_read_process_memory(handle: int, address: int, size: int) -> bytes:
    """Read ``size`` bytes of another process's address space (b"" when refused)."""
    import ctypes

    k32 = _win_kernel32()
    k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    k32.OpenProcess.restype = ctypes.c_void_p
    try:
        rpm = k32.ReadProcessMemory
        rpm.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        rpm.restype = ctypes.c_bool
    except Exception:
        return b""
    buf = ctypes.create_string_buffer(max(1, int(size)))
    read = ctypes.c_size_t(0)
    ok = rpm(
        ctypes.c_void_p(int(handle)),
        ctypes.c_void_p(int(address)),
        ctypes.cast(buf, ctypes.c_void_p),
        ctypes.c_size_t(int(size)),
        ctypes.byref(read),
    )
    if not ok or not read.value:
        return b""
    return buf.raw[: int(read.value)]


def _looks_like_utf16_env_block(block: bytes) -> bool:
    """True when *block* begins with a plausible UTF-16LE ``NAME=value`` environment entry."""
    if len(block) < 8:
        return False
    if not (0x20 <= block[0] < 0x7F and block[1] == 0x00):
        return False
    first_nul = -1
    for i in range(0, min(len(block) - 1, 1024), 2):
        if block[i] == 0 and block[i + 1] == 0:
            first_nul = i
            break
    head = block[:first_nul] if first_nul > 0 else block[: min(len(block), 1024)]
    return b"=\x00" in head


def _win_read_pages(handle: int, address: int, size: int, *, stop_at_env_end: bool = False) -> bytes:
    """Read ``size`` bytes from another process without crossing a page boundary in one call.

    ``ReadProcessMemory`` fails (or short-reads) when a request straddles an unmapped page, and
    ``RTL_USER_PROCESS_PARAMETERS`` routinely ends exactly on one: a 0x100-byte struct read came
    back 0x88 bytes long, which zeroed the ``Environment`` pointer and made every lane marker
    invisible. Reading page by page keeps each call inside one mapped page. When
    ``stop_at_env_end=True``, stop immediately after a UTF-16LE ``\\x00\\x00\\x00\\x00``
    environment-block terminator (handles terminators split across page boundaries).
    """
    out = b""
    addr = int(address or 0)
    remaining = max(0, int(size or 0))
    if not addr or not remaining:
        return b""
    while remaining > 0:
        chunk = min(remaining, 0x1000 - (addr & 0xFFF))
        part = _win_read_process_memory(handle, addr, chunk)
        if not part:
            break
        prev_len = len(out)
        out += part
        if stop_at_env_end:
            search_from = max(0, (prev_len - 4) & ~1)
            pos = out.find(b"\x00\x00\x00\x00", search_from)
            while pos >= 0:
                if (pos & 1) == 0:
                    return out[: pos + 4]
                pos = out.find(b"\x00\x00\x00\x00", pos + 1)
        addr += len(part)
        remaining -= len(part)
        if len(part) < chunk:
            break
    return out


def _win_lane_env_blocks(pid: int) -> list[bytes]:
    """Environment blocks of another process (UTF-16LE), read out of its PEB.

    Windows has no ``/proc``: the block lives in ``RTL_USER_PROCESS_PARAMETERS``, reached
    through ``NtQueryInformationProcess`` + ``ReadProcessMemory``. Only same-user, non-protected
    processes are readable, which is exactly the set a lane may own. The field offset moves
    between Windows builds (and between 32/64-bit processes), so candidate fields are scanned
    and a block is accepted only when it looks like ``NAME=value\0...``: a wrong guess simply
    yields no marker match, never a kill.
    """
    if os.name != "nt" or int(pid or 0) <= 0:
        return []
    import ctypes

    class _PROCESS_BASIC_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("ExitStatus", ctypes.c_long),
            ("PebBaseAddress", ctypes.c_void_p),
            ("AffinityMask", ctypes.c_void_p),
            ("BasePriority", ctypes.c_long),
            ("UniqueProcessId", ctypes.c_void_p),
            ("InheritedFromUniqueProcessId", ctypes.c_void_p),
        ]

    k32 = _win_kernel32()
    k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    k32.OpenProcess.restype = ctypes.c_void_p
    try:
        ntdll = _win_ntdll()
    except Exception:
        return []
    handle = k32.OpenProcess(0x0400 | 0x0010, False, int(pid))  # QUERY_INFORMATION | VM_READ
    if not handle:
        return []
    try:
        pbi = _PROCESS_BASIC_INFORMATION()
        ret = ctypes.c_ulong(0)
        try:
            status = ntdll.NtQueryInformationProcess(
                ctypes.c_void_p(int(handle)),
                0,  # ProcessBasicInformation
                ctypes.byref(pbi),
                ctypes.sizeof(pbi),
                ctypes.byref(ret),
            )
        except Exception:
            return []
        if int(status) != 0 or not pbi.PebBaseAddress:
            return []
        peb = int(pbi.PebBaseAddress)
        params = 0
        # PEB->ProcessParameters: 0x20 on 64-bit PEBs, 0x10 on 32-bit (WOW64) PEBs.
        for params_off in (0x20, 0x10):
            blob = _win_read_process_memory(handle, peb + params_off, 8)
            if len(blob) < 8:
                continue
            candidate = int.from_bytes(blob[:8], "little")
            head = _win_read_process_memory(handle, candidate, 0x60) if candidate else b""
            if len(head) >= 0x60:
                params = candidate
                break
        if not params:
            return []
        fields = _win_read_pages(handle, params, 0x180)
        # ``RTL_USER_PROCESS_PARAMETERS::Environment`` appears in two layouts: a ``UNICODE_STRING``
        # (length, maximum, pointer at +8) and, on some builds, the raw buffer pointer. The
        # declared length is *not* trustworthy — a 33 KiB Hermes environment declared 10 KiB and
        # truncated every ``SWARM_*`` marker past the cut. So read from the documented pointer
        # slots as raw pointers and let the byte-level marker search decide.
        blocks: list[bytes] = []
        seen: set[int] = set()
        for off in (0x80, 0x78, 0x88, 0x90):
            if off + 8 > len(fields):
                continue
            ptr = int.from_bytes(fields[off : off + 8], "little")
            if ptr < 0x10000 or ptr in seen:
                continue
            seen.add(ptr)
            block = _win_read_pages(handle, ptr, _WIN_ENVIRON_READ_CAP, stop_at_env_end=True)
            if len(block) < 16:
                continue
            blocks.append(block)
            if any(_win_marker_bytes(name) in block for name in LANE_MARKER_NAMES):
                break
            # Fast path: on 64-bit Windows, 0x80 holds the real Environment block; once a valid
            # UTF-16LE NAME=VALUE block is read, never scan bogus fallback pointer slots.
            if off == 0x80 and _looks_like_utf16_env_block(block):
                break
            if len(blocks) >= 2:
                break
        return blocks
    finally:
        with contextlib.suppress(Exception):
            k32.CloseHandle(ctypes.c_void_p(int(handle)))


def _win_marker_bytes(name: str) -> bytes:
    """``NAME=`` as UTF-16LE — the byte form an environment block stores it in."""
    return (name + "=").encode("utf-16-le")


def _win_block_lane(block: bytes, lane_ids: set[str], prefix: str) -> str:
    """The lane id a raw PEB environment block names, or ``""``.

    A byte search, not a decode: a scan reads hundreds of environments, and decoding each one
    (33 KiB of UTF-16) cost more than every other part of the sweep combined.
    """
    for name in LANE_MARKER_NAMES:
        needle = _win_marker_bytes(name)
        start = block.find(needle)
        while start >= 0:
            pos = start + len(needle)
            end = pos
            while end + 1 < len(block) and block[end : end + 2] != b"\x00\x00":
                end += 2
            value = block[pos:end].decode("utf-16-le", "ignore").strip()
            if value and (value in lane_ids or (prefix and value.startswith(prefix))):
                return value
            start = block.find(needle, start + 1)
    return ""


def _win_pid_matches_lane(pid: int, lane_ids: set[str], prefix: str) -> bool:
    """True when a Windows process's environment names one of the swept lanes."""
    return bool(_win_marker_lane(pid, lane_ids, prefix))


def _win_marker_lane(pid: int, lane_ids: set[str], prefix: str) -> str:
    """The lane id in a Windows process's PEB that this sweep selected (``""`` when none)."""
    for block in _win_lane_env_blocks(pid):
        value = _win_block_lane(block, lane_ids, prefix)
        if value:
            return value
    return ""


def _win_lane_pids(lane_ids: set[str], prefix: str, *, fresh: bool = False) -> list[int]:
    """Windows processes whose inherited lane marker matches the sweep (bounded, 1 s cached).

    One scan reads every candidate's PEB environment, so a status poll loop must not repeat it:
    the same 1 s window the POSIX selection cache uses applies here. ``fresh=True`` is for the
    kill/close paths, where a process started a moment ago must not be hidden by that window.
    """
    if os.name != "nt":
        return []
    key = (frozenset(lane_ids), str(prefix or ""))
    now = time.monotonic()
    if not fresh:
        with _SWEEP_LOCK:
            hit = _WIN_SELECTION_CACHE.get(key)
            if hit is not None and (now - float(hit.get("ts") or 0.0)) < _PS_SELECTION_CACHE_TTL_S:
                return [int(p) for p in (hit.get("pids") or [])]
    protected = _protected_pids()
    out: list[int] = []
    for pid, _ppid in _win_process_rows():
        if pid <= 0 or pid in protected:
            continue
        if len(out) >= _MAX_SWEEP_PIDS:
            break
        if _win_pid_matches_lane(pid, lane_ids, prefix):
            out.append(pid)
    with _SWEEP_LOCK:
        _WIN_SELECTION_CACHE[key] = {"ts": now, "pids": list(out)}
        while len(_WIN_SELECTION_CACHE) > _MAX_SELECTION_CACHE:
            _WIN_SELECTION_CACHE.pop(next(iter(_WIN_SELECTION_CACHE)), None)
    return out


def _sweep_selection(scope_id: str, sessions: Any) -> tuple[set[str], str]:
    """(exact lane ids, scope prefix) selected by a sweep call."""
    sid = str(scope_id or "").strip()
    if not sid:
        return set(), ""
    ids = {lane_id(sid, s) for s in (sessions or ()) if str(s or "").strip()}
    if ids:
        return ids, ""
    return set(), _lane_scope_prefix(sid)


def _sweep_scratch(scope_id: str, sessions: Any) -> set[str]:
    sid = str(scope_id or "").strip()
    wanted = [str(s or "").strip() for s in (sessions or ())]
    out: set[str] = set()
    with _SWEEP_LOCK:
        for cs in wanted:
            if cs:
                out |= _LANE_SCRATCH.get((sid, cs), set())
        if not any(wanted):
            out |= _SCOPE_SCRATCH.get(sid, set())
    return {p for p in out if len(p) >= _MIN_SCRATCH_MATCH_LEN}


def _proc_available() -> bool:
    """True when this host exposes Linux ``/proc`` - the fast path for every marker read."""
    try:
        return os.path.isdir("/proc")
    except OSError:
        return False


def _run_probe(argv: list[str]) -> str:
    """Run one ``ps``/``lsof`` probe and return its stdout (``""`` on any failure).

    Probes are wrapped in ``_capture_suppressed`` so they are never registered as lane spawns,
    and a refused probe (permission denied, no such process, missing binary) yields no stdout:
    no evidence means no kill.
    """
    try:
        with _capture_suppressed():
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_PROBE_TIMEOUT_S,
                check=False,
                creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0),
            )
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    return (proc.stdout or "") if proc.returncode == 0 else ""


#: ``ps`` forms that print a single process's command line *and* its environment. BSD/macOS
#: spells the environment flag ``-e``; GNU ``ps`` reads ``-e`` as "select every process" and
#: only takes the bare ``e`` switch, so both words are tried. A GNU answer to the first form is
#: every process's command line (one line per process), which is rejected as "not this pid".
_PS_ENV_FORMS: tuple[tuple[str, ...], ...] = (
    ("-eww", "-p", "{pid}", "-o", "command="),
    ("eww", "-p", "{pid}", "-o", "command="),
    # Last resort: the stock column layout, where the environment is always appended.
    ("eww", "-p", "{pid}"),
)
#: Whole-table forms: **one** ``ps`` fork yields every process's pid, owner, state and
#: command-plus-environment, which is everything a no-``/proc`` marker sweep needs. The BSD
#: spelling (``axeww``) comes first because it is also the only one GNU ``ps`` honours - GNU
#: reads ``-e`` as "select every process" and appends no environment to an explicit
#: ``-o command=`` list. A form whose rows carry no ``NAME=value`` token is a last resort: the
#: command line still lets a lane scratch dir match, and the marker simply yields no evidence
#: (no evidence means no kill).
_PS_BULK_FORMS: tuple[tuple[str, ...], ...] = (
    ("axeww", "-o", "pid=,uid=,stat=,command="),
    ("-A", "-eww", "-o", "pid=,uid=,stat=,command="),
    ("-A", "-ww", "-o", "pid=,uid=,stat=,command="),
)
#: ``NAME=value`` at a token boundary - proof that this ``ps`` printed environments.
_PS_ENV_TOKEN_RE = re.compile(r"(?:^|[\s\0])[A-Za-z_][A-Za-z0-9_]{2,}=")
_PROBE_TIMEOUT_S = 5.0
#: The marker names a lane child can carry: ``SWARM_LANE_ID`` is the host-injected name
#: (``ctx.register_session_env``, v28) and ``HERMES_SWARM_LANE_ID`` the legacy marker a lane's
#: own child process inherits. A sweep accepts either, on both platforms.
LANE_MARKER_NAMES: tuple[str, ...] = (SWARM_LANE_ID_ENV, LANE_ID_ENV)
_LANE_MARKER_BYTES = (LANE_ID_ENV + "=").encode()
_LANE_MARKER_PREFIXES: tuple[bytes, ...] = tuple((name + "=").encode() for name in LANE_MARKER_NAMES)
#: A repeated stop/poll call inside this window reuses one selection instead of rescanning the
#: table (a ``lane_cancel_status`` poll loop otherwise pays a process-table read per poll).
_PS_SELECTION_CACHE_TTL_S = 1.0
_MAX_SELECTION_CACHE = 32
#: (exact lane ids, scope prefix, scratch dirs) -> (monotonic ts, selected pids)
_SELECTION_CACHE: dict[tuple[frozenset[str], str, frozenset[str]], tuple[float, list[int]]] = {}
#: Windows marker-selection cache, same TTL: one PEB scan per lane selection per second.
_WIN_SELECTION_CACHE: dict[tuple[frozenset[str], str], dict[str, Any]] = {}


def _ps_env_text(pid: int) -> str:
    """``ps`` command+environment record for one ``pid`` (``""`` when unreadable).

    A form that answers with the whole process table (GNU ``ps`` reads ``-e`` as "select every
    process") is not this pid's record and is skipped; a stock-layout answer carries a column
    header above the row, so only the last line is kept.
    """
    for form in _PS_ENV_FORMS:
        argv = ["ps", *(part.format(pid=int(pid)) for part in form)]
        lines = [line.strip() for line in _run_probe(argv).splitlines() if line.strip()]
        if not lines or len(lines) > 2:
            continue
        return lines[-1]
    return ""


def _env_from_ps_text(text: str) -> bytes:
    """NUL-separated ``NAME=value`` bytes out of a ``ps`` command-plus-environment line.

    ``ps`` appends the environment to the command line as plain ``NAME=value`` words. A value
    holding whitespace survives only to its first space, which is harmless here: the lane
    marker is ``<scope>:<session>`` and never contains one.
    """
    out = bytearray()
    for token in (text or "").split():
        if "=" not in token:
            continue
        out.extend(token.encode("utf-8", "replace"))
        out.append(0)
        if len(out) >= _ENVIRON_READ_LIMIT:
            break
    return bytes(out)


def _ps_environ_bytes(pid: int) -> bytes:
    """Environment of ``pid`` from ``ps``, re-encoded as NUL-separated ``NAME=value``."""
    return _env_from_ps_text(_ps_env_text(pid))


def _posix_environ_bytes(pid: int) -> bytes:
    """Environment of one process: ``/proc`` fast path, ``ps`` fallback on macOS/BSD."""
    if _proc_available():
        try:
            with open(f"/proc/{int(pid)}/environ", "rb") as fh:
                raw = fh.read(_ENVIRON_READ_LIMIT)
        except OSError:
            raw = b""
        if raw:
            return raw
    return _ps_environ_bytes(pid)


def _ps_cwd(pid: int) -> str:
    """Working directory of ``pid`` via ``lsof`` (there is no ``/proc/<pid>/cwd`` off Linux)."""
    for line in _run_probe(["lsof", "-a", "-p", str(int(pid)), "-d", "cwd", "-Fn"]).splitlines():
        if line.startswith("n") and len(line) > 1:
            return line[1:].strip()
    return ""


def _posix_cmdline_text(pid: int) -> str:
    """Command line (plus cwd where it can be read) used for lane-scratch matching."""
    if _proc_available():
        text = ""
        try:
            with open(f"/proc/{int(pid)}/cmdline", "rb") as fh:
                text = fh.read(65536).replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            text = ""
        try:
            text = f"{text} {os.readlink(f'/proc/{int(pid)}/cwd')}"
        except OSError:
            pass
        if text.strip():
            return text
    # No procfs: the command line comes from `ps`, the cwd from `lsof` (absent -> no cwd).
    cmd = _run_probe(["ps", "-ww", "-p", str(int(pid)), "-o", "command="])
    return f"{cmd} {_ps_cwd(int(pid))}"


def _lanes_in_marker_text(environ: bytes, lane_ids: set[str], prefix: str) -> str:
    """The lane id this NUL-separated environment selects, under either marker name."""
    for chunk in environ.split(b"\0"):
        for marker in _LANE_MARKER_PREFIXES:
            if not chunk.startswith(marker):
                continue
            value = chunk[len(marker) :].decode("utf-8", "replace").strip()
            if not value:
                continue
            if value in lane_ids or (prefix and value.startswith(prefix)):
                return value
    return ""


def _lane_marker_match(environ: bytes, lane_ids: set[str], prefix: str) -> bool:
    """True when a NUL-separated environment carries a lane id this sweep selected."""
    return bool(_lanes_in_marker_text(environ, lane_ids, prefix))


def _posix_marker_lane(pid: int, lane_ids: set[str], prefix: str) -> str:
    """The lane id in ``pid``'s environment that this sweep selected (``""`` when none)."""
    return _lanes_in_marker_text(_posix_environ_bytes(pid), lane_ids, prefix)


def _posix_pid_matches_lane(pid: int, lane_ids: set[str], prefix: str, scratch: set[str]) -> bool:
    """True when ``pid``'s environment or command line names one of the swept lanes."""
    if _lane_marker_match(_posix_environ_bytes(pid), lane_ids, prefix):
        return True
    if not scratch:
        return False
    text = _posix_cmdline_text(pid)
    return any(d in text for d in scratch)


def _ps_uid_pids(uid: int) -> list[int]:
    """Pids owned by ``uid`` from ``ps`` (a host without ``/proc``)."""
    want_user = ""
    if uid >= 0:
        with contextlib.suppress(Exception):
            import pwd

            want_user = pwd.getpwuid(uid).pw_name
    out: list[int] = []
    for line in _run_probe(["ps", "-A", "-o", "pid=,uid="]).splitlines():
        parts = line.split()
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        who = parts[1]
        if who.isdigit():
            if uid >= 0 and int(who) != uid:
                continue
        elif not (want_user and who == want_user):
            # An owner this probe cannot parse is not provably ours, so it is never a target.
            continue
        out.append(int(parts[0]))
    return out


def _posix_uid_pids() -> list[int]:
    """Pids of our effective uid: the ``/proc`` listing when present, ``ps`` otherwise."""
    try:
        uid = os.geteuid()
    except Exception:
        try:
            uid = os.getuid()
        except Exception:
            uid = -1
    if _proc_available():
        out: list[int] = []
        with contextlib.suppress(OSError):
            for name in os.listdir("/proc"):
                if not name.isdigit():
                    continue
                pid = int(name)
                try:
                    if uid >= 0 and os.stat(f"/proc/{pid}").st_uid != uid:
                        continue
                except OSError:
                    continue
                out.append(pid)
        if out:
            return out
    return _ps_uid_pids(uid)


def _posix_effective_uid() -> int:
    """This process's effective uid (``-1`` when the host cannot report one)."""
    for attr in ("geteuid", "getuid"):
        getter = getattr(os, attr, None)
        if callable(getter):
            try:
                return int(getter())
            except Exception:
                continue
    return -1


def _parse_ps_bulk(text: str) -> list[tuple[int, int, str, str]]:
    """``(pid, uid, state, command+environment)`` rows out of one bulk ``ps`` answer.

    The format is ``pid=,uid=,stat=,command=``: three single-token columns then one free-text
    column, so ``split(None, 3)`` is exact and a row whose pid/uid does not parse is dropped
    (an unparsed row is never a target).
    """
    rows: list[tuple[int, int, str, str]] = []
    for line in (text or "").splitlines():
        parts = line.split(None, 3)
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
            uid = int(parts[1])
        except ValueError:
            continue
        if pid <= 0:
            continue
        rows.append((pid, uid, parts[2], parts[3] if len(parts) > 3 else ""))
    return rows


def _ps_rows_carry_env(rows: list[tuple[int, int, str, str]]) -> bool:
    """True when ``ps`` printed environments (``NAME=value`` tokens) beside the commands."""
    return any(_PS_ENV_TOKEN_RE.search(text or "") for _pid, _uid, _state, text in rows)


def _ps_bulk_table() -> list[tuple[int, int, str, str]]:
    """The whole process table - pid, owner, state, command+environment - from ONE ``ps``.

    This is the no-``/proc`` (macOS/BSD) substitute for reading ``/proc``: one fork per sweep
    instead of up to three per process. A form whose answer does not contain our own pid is not
    this host's process table (a refused probe prints nothing; a rejected option prints a
    header), so it is skipped; when no form answers the result is empty, and an empty table is
    "no evidence" - never "no processes to protect".
    """
    me = os.getpid()
    fallback: list[tuple[int, int, str, str]] = []
    for form in _PS_BULK_FORMS:
        rows = _parse_ps_bulk(_run_probe(["ps", *form]))
        if not any(pid == me for pid, _uid, _state, _text in rows):
            continue
        if _ps_rows_carry_env(rows):
            return rows
        # A table without environments is still useful for scratch/cmdline evidence, but only
        # when nothing better parses: it can never produce a lane-marker match.
        fallback = fallback or rows
    return fallback


def _ps_text_matches_lane(
    text: str, lane_ids: set[str], prefix: str, scratch: set[str]
) -> bool:
    """Marker/scratch match against one bulk ``ps`` row (``ps`` space-joins the environment)."""
    if not text:
        return False
    if any(name in text for name in LANE_MARKER_NAMES) and _lane_marker_match(
        _env_from_ps_text(text), lane_ids, prefix
    ):
        return True
    return bool(scratch) and any(d in text for d in scratch)


def _select_from_ps_bulk(
    lane_ids: set[str], prefix: str, scratch: set[str], protected: set[int]
) -> list[int]:
    """Selection over one bulk ``ps`` snapshot, matched in Python (no per-pid probes)."""
    uid = _posix_effective_uid()
    if uid < 0:
        # Without a readable uid no row is provably ours, so nothing is selected.
        return []
    out: list[int] = []
    for pid, row_uid, state, text in _ps_bulk_table():
        if pid <= 0 or pid in protected:
            continue
        if len(out) >= _MAX_SWEEP_PIDS:
            break
        if int(row_uid) != uid:
            continue
        # The state column is free here, and a zombie has already exited: it holds no files.
        if (state or "")[:1] == "Z":
            continue
        if not _ps_text_matches_lane(text, lane_ids, prefix, scratch):
            continue
        out.append(pid)
    return out


def _select_from_proc(
    lane_ids: set[str], prefix: str, scratch: set[str], protected: set[int]
) -> list[int]:
    """``/proc`` fast path: a directory listing plus one ``environ`` read per pid."""
    out: list[int] = []
    for pid in _posix_uid_pids():
        if pid <= 0 or pid in protected:
            continue
        if len(out) >= _MAX_SWEEP_PIDS:
            break
        if not _posix_pid_matches_lane(pid, lane_ids, prefix, scratch):
            continue
        # Only a matched pid is worth the extra probe, and a zombie holds nothing to kill.
        if is_zombie(pid):
            continue
        out.append(pid)
    return out


def clear_selection_cache() -> None:
    """Drop cached sweep selections (tests, and callers that just changed what a lane owns)."""
    with _SWEEP_LOCK:
        _SELECTION_CACHE.clear()
        _WIN_SELECTION_CACHE.clear()


def _posix_select_lane_pids(
    lane_ids: set[str],
    prefix: str,
    scratch: set[str],
    *,
    max_age_s: float | None = None,
) -> list[int]:
    """Pids of our uid carrying a swept lane marker (or working inside its scratch dir).

    Two data paths, both one-directional:

    * ``/proc`` (Linux): a directory listing plus one ``environ`` read per pid - already cheap.
    * no ``/proc`` (macOS/BSD): **one** whole-table ``ps`` read (``_PS_BULK_FORMS``) yields
      every process's pid, owner, state and command-plus-environment, and matching happens in
      Python. The per-pid ``ps`` probe this replaces forked up to three times per process plus
      ``lsof``, which cost ~12s per sweep on a busy host and made a suite with many lifecycle
      stops never finish on macOS.

    A pid whose environment cannot be read (permission denied, a racing exit, a ``ps`` that
    omits the environment, a refused or unparseable answer) produces no evidence and is left
    alone: the sweep kills only on a positive marker (or lane-scratch) match. A selection is
    cached for ``_PS_SELECTION_CACHE_TTL_S`` so a repeated stop, or a ``lane_cancel_status``
    poll loop, does not rescan; ``max_age_s=0.0`` forces a fresh read.
    """
    ids = {str(x) for x in (lane_ids or ()) if str(x or "")}
    pfx = str(prefix or "")
    dirs = {str(d) for d in (scratch or ()) if str(d or "")}
    if not ids and not pfx:
        return []
    ttl = _PS_SELECTION_CACHE_TTL_S if max_age_s is None else max(0.0, float(max_age_s))
    key = (frozenset(ids), pfx, frozenset(dirs))
    if ttl > 0.0:
        with _SWEEP_LOCK:
            hit = _SELECTION_CACHE.get(key)
        if hit is not None and (time.monotonic() - hit[0]) <= ttl:
            return list(hit[1])
    protected = _protected_pids()
    if _proc_available():
        out = _select_from_proc(ids, pfx, dirs, protected)
    else:
        out = _select_from_ps_bulk(ids, pfx, dirs, protected)
    if ttl > 0.0:
        with _SWEEP_LOCK:
            _SELECTION_CACHE[key] = (time.monotonic(), list(out))
            while len(_SELECTION_CACHE) > _MAX_SELECTION_CACHE:
                oldest = min(_SELECTION_CACHE, key=lambda k: _SELECTION_CACHE[k][0])
                _SELECTION_CACHE.pop(oldest, None)
    return out


def _posix_lane_pids(
    lane_ids: set[str],
    prefix: str,
    scratch: set[str],
    *,
    max_age_s: float | None = None,
) -> list[int]:
    """Processes of our uid carrying a swept lane marker (or working inside its scratch dir)."""
    if os.name == "nt":
        return []
    return _posix_select_lane_pids(lane_ids, prefix, scratch, max_age_s=max_age_s)


def lane_known_scopes() -> list[str]:
    """Scopes that have (or had) lane processes tracked - the shutdown sweep's work list."""
    scopes: set[str] = set()
    with _LOCK:
        scopes |= {str(sc) for (sc, _cs) in _LANE_PROCESSES}
    with _SWEEP_LOCK:
        scopes |= set(_SCOPE_SCRATCH)
        scopes |= {sc for (sc, _cs) in _LANE_SCRATCH}
        scopes |= {lid.split(":", 1)[0] for lid in _WIN_JOBS}
        scopes |= {lid.split(":", 1)[0] for lid in _WIN_LANE_PIDS}
    return sorted(s for s in scopes if s)


def lane_orphan_pids(scope_id: str, sessions: Any = ()) -> list[int]:
    """Live processes owned by the lane(s) that the PID registry does not account for."""
    sid = str(scope_id or "").strip()
    if not sid:
        return []
    lane_ids, prefix = _sweep_selection(sid, sessions)
    registered = {int(p) for pids in lane_process_pids(sid, sessions).values() for p in pids}
    if os.name == "nt":
        with _SWEEP_LOCK:
            tracked = {
                int(p)
                for lid, pids in _WIN_LANE_PIDS.items()
                if lid in lane_ids or (prefix and lid.startswith(prefix))
                for p in pids
            }
        candidates = tracked | set(_win_lane_pids(lane_ids, prefix, fresh=True))
        return sorted(p for p in candidates if pid_alive(p) and p not in registered)
    scratch = _sweep_scratch(sid, sessions)
    # Freshness matters most here: this scan decides ``safe_to_delete`` for a worktree, so it
    # never reuses a cached selection (a process that detached a moment ago must be seen).
    return [
        p
        for p in _posix_lane_pids(lane_ids, prefix, scratch, max_age_s=0.0)
        if p not in registered
    ]


def sweep_lane_processes(
    scope_id: str,
    sessions: Any = (),
    *,
    reason: str = "lane_stopped",
    grace_s: float = 0.0,
    keep: Any = (),
) -> dict[str, Any]:
    """Kill processes that carry this lane's marker but escaped the registered process tree.

    ``sessions`` empty means "every lane in this scope" (scope close / shutdown); a specific
    session list narrows the sweep to exactly those lane ids so a sibling lane is never touched.
    """
    sid = str(scope_id or "").strip()
    out: dict[str, Any] = {
        "scope_id": sid,
        "lane_ids": [],
        "attempted": 0,
        "killed": 0,
        "survivors": [],
        "details": [],
        "method": "",
        "error": "",
    }
    if not sid:
        out["error"] = "no scope_id"
        return out
    lane_ids, prefix = _sweep_selection(sid, sessions)
    out["lane_ids"] = sorted(lane_ids) or [f"{prefix}*" if prefix else ""]
    try:
        keep_set = {int(x) for x in (keep or ()) if str(x).strip().isdigit()}
    except Exception:
        keep_set = set()
    protected = _protected_pids()
    details: list[dict[str, Any]] = []

    if os.name == "nt":
        # Job Objects are the containment primitive: terminating the lane's job kills every
        # process in it, including a detached grandchild Windows still tracks by job. A process
        # whose assignment was refused (already in a job that forbids breakaway) is tracked by
        # pid instead and gets the taskkill /T tree kill below.
        with _SWEEP_LOCK:
            matched = [
                lid
                for lid in (set(_WIN_JOBS) | set(_WIN_LANE_PIDS))
                if lid in lane_ids or (prefix and lid.startswith(prefix))
            ]
            lane_state = [
                (lid, _WIN_JOBS.pop(lid, 0), sorted(_WIN_LANE_PIDS.pop(lid, set())))
                for lid in matched
            ]
        out["method"] = "job_object"
        for lid, handle, pids in lane_state:
            job_ok = _win_terminate_job(handle) if handle else False
            for pid in pids:
                if pid in keep_set or pid in protected:
                    continue
                if job_ok or not pid_alive(pid):
                    details.append(
                        {
                            "pid": int(pid),
                            "ok": True,
                            "method": "job_object" if handle else "gone",
                            "reason": str(reason or "")[:120],
                            "label": f"lane:{lid}"[:120],
                            "escalated": False,
                            "survivors": [],
                            "error": "",
                            "source": "lane_job_sweep",
                        }
                    )
                    continue
                res = kill_process_tree(pid, grace_s=grace_s, reason=reason, label=f"lane:{lid}")
                res["source"] = "lane_pid_sweep"
                details.append(res)
        if not lane_state and not details:
            out["method"] = "none"
        # Environment scan: a lane child that detached through a short-lived intermediate (a
        # shim/launcher process, a browser re-exec) is in no job of ours and its parent chain is
        # already gone - the inherited lane marker is the only handle left.
        seen = {int(d["pid"]) for d in details}
        env_hits = 0
        for pid_env in _win_lane_pids(lane_ids, prefix, fresh=True):
            if pid_env in keep_set or pid_env in protected or pid_env in seen:
                continue
            res_env = kill_process_tree(
                pid_env, grace_s=grace_s, reason=reason, label="detached-lane-proc"
            )
            res_env["source"] = "lane_env_sweep"
            details.append(res_env)
            env_hits += 1
        if env_hits:
            out["method"] = "job_object+env" if lane_state else "env_sweep"
    else:
        scratch = _sweep_scratch(sid, sessions)
        # Two passes: killing a launcher can leave a grandchild that only now became reachable.
        # The first pass may reuse a fresh cached selection (repeated stop calls); the second
        # always re-reads the table so a newly reachable grandchild is not missed.
        for pass_no in range(2):
            candidates = [
                p
                for p in _posix_lane_pids(
                    lane_ids, prefix, scratch, max_age_s=None if pass_no == 0 else 0.0
                )
                if p not in keep_set and p not in protected and p not in {int(d["pid"]) for d in details}
            ]
            if not candidates:
                break
            for pid in candidates:
                res = kill_process_tree(pid, grace_s=grace_s, reason=reason, label="detached-lane-proc")
                res["source"] = "lane_env_sweep"
                details.append(res)
        out["method"] = "lane_env_sweep"

    out["details"] = details
    out["attempted"] = len(details)
    out["killed"] = sum(1 for d in details if d.get("ok"))
    out["survivors"] = [int(d["pid"]) for d in details if d.get("survivors")]
    return out
