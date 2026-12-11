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
import itertools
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

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        if not snap or int(snap) == -1:
            return []
        rows: list[tuple[int, int]] = []
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                rows.append((int(entry.th32ProcessID), int(entry.th32ParentProcessID)))
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snap)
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
            live = [p for p in bucket if pid_alive(p)]
            dead = [p for p in bucket if p not in live]
            if dead:
                # One process-table snapshot for the whole bucket, not one per dead pid.
                cmap = _children_map()
                for pid in dead:
                    meta = dict(bucket.pop(pid, {}) or {})
                    _adopt_detached_children((sc, cs), pid, meta, children_map=cmap)
                live = [p for p in bucket if pid_alive(p)]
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


# ---------------------------------------------------------------------------
# Lane run binding & spawn capture (OS-05 production wiring)
# ---------------------------------------------------------------------------
# ``register_lane_process`` needs a caller. A lane's shell/browser is spawned by the host's
# own tool backends, so a plugin cannot wrap the tool entry point without touching core. The
# plugin-owned seam is process creation itself: while at least one lane turn is running, the
# lane's worker thread is bound to (scope, session) and every ``subprocess.Popen`` created
# from that thread (or from the process at large while exactly one lane runs) is registered.
# The binding ends when the turn ends, which is the unregistration boundary cancel needs.
_CAPTURE_LOCK = threading.RLock()
_CAPTURE_ACTIVE = False
_ORIG_POPEN_INIT: Any = None
_LANE_BINDING = threading.local()  # .leases: list[str]
_CAPTURE_SUSPEND = threading.local()  # .depth: int
_ACTIVE_LANES: dict[str, dict[str, Any]] = {}
_LEASE_SEQ = itertools.count(1)
#: Upper bound on how long one lane lease may stay open (a turn that never reached its finally).
MAX_LANE_LEASE_S = 6 * 3600.0
CAPTURE_ENV_FLAG = "HERMES_SWARM_PROC_CAPTURE"
_CAPTURE_OFF = frozenset({"0", "off", "false", "no"})


def _capture_enabled() -> bool:
    try:
        return str(os.environ.get(CAPTURE_ENV_FLAG, "1")).strip().lower() not in _CAPTURE_OFF
    except Exception:
        return True


@contextlib.contextmanager
def _capture_suppressed():
    """Suspend capture for the current thread (kill helpers must not register their own kills)."""
    depth = int(getattr(_CAPTURE_SUSPEND, "depth", 0) or 0)
    _CAPTURE_SUSPEND.depth = depth + 1
    try:
        yield
    finally:
        _CAPTURE_SUSPEND.depth = max(0, int(getattr(_CAPTURE_SUSPEND, "depth", 1) or 1) - 1)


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


def _bound_lane() -> tuple[str, str] | None:
    """The lane this thread's spawns belong to, or None when it cannot be attributed."""
    stack = list(getattr(_LANE_BINDING, "leases", []) or [])
    with _CAPTURE_LOCK:
        for lease in reversed(stack):
            rec = _ACTIVE_LANES.get(lease)
            if rec:
                return str(rec.get("scope_id") or ""), str(rec.get("session_id") or "")
        # A single lane in this process is unambiguous even off the run thread (tool executors
        # and gateway helpers spawn from their own threads). Two live lanes are never guessed at.
        if len(_ACTIVE_LANES) == 1:
            rec = next(iter(_ACTIVE_LANES.values()))
            return str(rec.get("scope_id") or ""), str(rec.get("session_id") or "")
    return None


def _note_spawn(pid: int, label: str = "") -> None:
    """Register one freshly spawned OS process (and any descendants it already forked)."""
    if int(getattr(_CAPTURE_SUSPEND, "depth", 0) or 0) > 0:
        return
    try:
        p = int(pid or 0)
    except (TypeError, ValueError):
        return
    if p <= 0:
        return
    lane = _bound_lane()
    if lane is None:
        return
    if not register_lane_process(lane[0], lane[1], p, label=label):
        return


def _install_spawn_capture() -> bool:
    """Patch ``subprocess.Popen`` to attribute lane spawns (no-op when disabled or patched)."""
    global _CAPTURE_ACTIVE, _ORIG_POPEN_INIT
    with _CAPTURE_LOCK:
        if _ORIG_POPEN_INIT is not None or not _capture_enabled():
            return False
        orig = subprocess.Popen.__init__

        def _capturing_init(self, *args, **kwargs):
            orig(self, *args, **kwargs)
            try:
                _note_spawn(int(getattr(self, "pid", 0) or 0), _spawn_label(args, kwargs))
            except Exception:
                pass

        _ORIG_POPEN_INIT = orig
        try:
            subprocess.Popen.__init__ = _capturing_init
        except Exception:
            _ORIG_POPEN_INIT = None
            return False
        _CAPTURE_ACTIVE = True
        return True


def _uninstall_spawn_capture() -> None:
    global _CAPTURE_ACTIVE, _ORIG_POPEN_INIT
    with _CAPTURE_LOCK:
        if _ORIG_POPEN_INIT is not None:
            with contextlib.suppress(Exception):
                subprocess.Popen.__init__ = _ORIG_POPEN_INIT
        _ORIG_POPEN_INIT = None
        _CAPTURE_ACTIVE = False


def spawn_capture_active() -> bool:
    with _CAPTURE_LOCK:
        return bool(_CAPTURE_ACTIVE)


def begin_lane_run(
    scope_id: str,
    session_id: str,
    *,
    run_token: int = 0,
    label: str = "",
) -> str:
    """Open the OS process lease for one lane turn and return its lease id.

    Every process the lane spawns while the lease is open is registered against
    ``(scope_id, session_id)`` so cancel/close/shutdown can terminate it.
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
        # A lease that outlived its turn (process killed mid-`run`, no finally) must not keep
        # capture armed forever; anything older than the cap is abandoned, not authoritative.
        cutoff = time.time() - MAX_LANE_LEASE_S
        for stale in [k for k, v in _ACTIVE_LANES.items() if float(v.get("ts") or 0.0) < cutoff]:
            _ACTIVE_LANES.pop(stale, None)
        _ACTIVE_LANES[lease] = rec
    stack = getattr(_LANE_BINDING, "leases", None)
    if not isinstance(stack, list):
        stack = []
        _LANE_BINDING.leases = stack
    stack.append(lease)
    _install_spawn_capture()
    return lease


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
        if not _ACTIVE_LANES:
            _uninstall_spawn_capture()
    pruned = 0
    with _LOCK:
        bucket = _LANE_PROCESSES.get((sid, cs)) or {}
        for pid in list(bucket):
            if not pid_alive(pid):
                meta = dict(bucket.pop(pid, {}) or {})
                _adopt_detached_children((sid, cs), pid, meta)
                pruned += 1
        if not bucket:
            _LANE_PROCESSES.pop((sid, cs), None)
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
        _uninstall_spawn_capture()
    with _LOCK:
        _LANE_PROCESSES.clear()
