"""Per-writer ``live_state`` shards plus the legacy ``live_state.json`` compat mirror.

Multi-writer contract
---------------------
Every process publishes **its own shard**::

    <bus_dir>/live_state.<pid>.<boot_epoch>.json

* ``<pid>``        — decimal writer PID (the writer identity taken from the payload).
* ``<boot_epoch>`` — decimal Unix epoch seconds of that process' start, so a
  recycled PID from an earlier boot never inherits the previous run's shard.

The shard is replaced atomically (``<shard>.tmp`` -> ``os.replace``). No process
ever writes another process' shard, so two processes attached to the same bus
directory can no longer erase each other's live turns.

``<bus_dir>/live_state.json`` is still written as a best-effort, last-writer
compat mirror: older readers, and the SSE/WS/projection change *signals* that
only ``stat`` it, keep working. It is no longer the source of truth — readers
union every **fresh** shard.

Freshness fence (applied per shard by readers)
----------------------------------------------
A shard is merged only when **both** hold:

1. ``updated_ts`` (payload, falling back to the file mtime) is within
   ``max_age_s`` (default ``_SIDECAR_MAX_AGE_S`` = 15s), and
2. the writer PID named in the filename is still alive (Windows
   ``OpenProcess``/``GetExitCodeProcess``; POSIX ``os.kill(pid, 0)``).

Merging is per session key, newest ``updated_ts`` wins; a ``root_swarm_id``
filter drops sessions that belong to another room.
"""
from __future__ import annotations

import collections
import ctypes
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

_logger = logging.getLogger("hermes_swarm.sidecar")

_SIDECAR_FILENAME = "live_state.json"
_SIDECAR_SHARD_PREFIX = "live_state."
_SIDECAR_SHARD_SUFFIX = ".json"
_SIDECAR_SHARD_GLOB = "live_state.*.*.json"
_SIDECAR_MAX_SHARDS = 64
_SIDECAR_MIN_INTERVAL_S = 0.50
_SIDECAR_MAX_AGE_S = 15.0
_SIDECAR_PREVIEW_CHARS = 512
_SIDECAR_UNION_VERSION = 2

_SIDECAR_LOCK = threading.RLock()
_SIDECAR_LAST_WRITE: collections.OrderedDict[str, float] = collections.OrderedDict()
_SIDECAR_LAST_WRITE_CAP = 512
_SIDECAR_DEFAULT_DIR: str = ""
_SIDECAR_BOUND_DIRS: collections.OrderedDict[str, str] = collections.OrderedDict()
_SIDECAR_BOUND_DIRS_CAP = 256


def _canonical_dir_key(bus_dir: str | os.PathLike[str] | None) -> str:
    if not bus_dir:
        return ""
    try:
        return str(Path(bus_dir).resolve())
    except Exception:
        return str(bus_dir)


# ---------------------------------------------------------------------------
# Writer identity: pid + boot epoch
# ---------------------------------------------------------------------------


def _windows_process_start_ts() -> float:
    """Creation time of this process (Unix epoch seconds) via ``GetProcessTimes``."""
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        k32.GetProcessTimes.argtypes = (
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_ulonglong),
            ctypes.POINTER(ctypes.c_ulonglong),
            ctypes.POINTER(ctypes.c_ulonglong),
            ctypes.POINTER(ctypes.c_ulonglong),
        )
        k32.GetProcessTimes.restype = ctypes.c_int
        creation = ctypes.c_ulonglong(0)
        exited = ctypes.c_ulonglong(0)
        kernel_t = ctypes.c_ulonglong(0)
        user_t = ctypes.c_ulonglong(0)
        ok = k32.GetProcessTimes(
            k32.GetCurrentProcess(),
            ctypes.byref(creation),
            ctypes.byref(exited),
            ctypes.byref(kernel_t),
            ctypes.byref(user_t),
        )
        if not ok:
            return 0.0
        # FILETIME is 100ns ticks since 1601-01-01T00:00:00Z.
        return float(creation.value) / 1e7 - 11644473600.0
    except Exception:
        return 0.0


def _posix_process_start_ts() -> float:
    """Creation time of this process (Unix epoch seconds) from ``/proc``."""
    try:
        raw = Path("/proc/self/stat").read_text(encoding="utf-8", errors="replace")
        end = raw.rfind(")")
        if end < 0:
            return 0.0
        fields = raw[end + 2:].split()
        ticks = float(fields[19])  # overall field 22 == starttime
        sysconf = getattr(os, "sysconf", None)
        hz = float(sysconf("SC_CLK_TCK") or 100) if callable(sysconf) else 100.0
        btime = 0.0
        for line in Path("/proc/stat").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("btime "):
                btime = float(line.split()[1])
                break
        if btime <= 0.0:
            return 0.0
        return btime + (ticks / hz)
    except Exception:
        return 0.0


def _process_start_ts() -> float:
    ts = _windows_process_start_ts() if os.name == "nt" else _posix_process_start_ts()
    return ts if ts > 0.0 else time.time()


def _pid_is_alive(pid: int) -> bool:
    """Return True when OS process ``pid`` is running (never signals the process)."""
    try:
        p = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if p <= 0:
        return False
    if p == os.getpid():
        return True
    if os.name == "nt":
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = ctypes.c_void_p
            handle = k32.OpenProcess(0x1000, False, p)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                # Access denied still proves the process exists.
                return ctypes.get_last_error() == 5
            try:
                code = ctypes.c_ulong(0)
                if k32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)):
                    return int(code.value) == 259  # STILL_ACTIVE
                return True
            finally:
                try:
                    k32.CloseHandle(ctypes.c_void_p(handle))
                except Exception:
                    pass
        except Exception:
            # Never fall through to os.kill(p, 0) on Windows (CTRL_C_EVENT kills the console group).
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


_BOOT_EPOCH = str(int(_process_start_ts()))


def _safe_epoch(epoch: Any) -> str:
    out = "".join(ch for ch in str(epoch or "") if ch.isalnum() or ch in "-_")
    return out[:32]


def shard_filename(pid: int, boot_epoch: str = "") -> str:
    """Return ``live_state.<pid>.<boot_epoch>.json`` for one writer."""
    return f"{_SIDECAR_SHARD_PREFIX}{int(pid)}.{_safe_epoch(boot_epoch) or '0'}{_SIDECAR_SHARD_SUFFIX}"


def shard_path(bus_dir: str | os.PathLike[str], *, pid: int | None = None, boot_epoch: str = "") -> Path:
    """Path of one writer's shard inside ``bus_dir``."""
    return Path(bus_dir) / shard_filename(int(pid or os.getpid()), boot_epoch)


def parse_shard_name(name: str) -> tuple[int, str] | None:
    """Split a shard filename into ``(pid, boot_epoch)``; ``None`` when it is not a shard."""
    if not name.startswith(_SIDECAR_SHARD_PREFIX) or not name.endswith(_SIDECAR_SHARD_SUFFIX):
        return None
    middle = name[len(_SIDECAR_SHARD_PREFIX): -len(_SIDECAR_SHARD_SUFFIX)]
    pid_s, sep, epoch = middle.partition(".")
    if not sep or not epoch or "." in epoch:
        return None
    try:
        pid = int(pid_s)
    except ValueError:
        return None
    if pid <= 0:
        return None
    return pid, epoch


# ---------------------------------------------------------------------------
# Write
# ---------------------------------------------------------------------------


def _declared_pid(payload: dict[str, Any] | None) -> int:
    try:
        pid = int((payload or {}).get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0
    return pid if pid > 0 else os.getpid()


def _read_json(path: Path, *, attempts: int = 3, delay_s: float = 0.002) -> dict[str, Any] | None:
    """Parse a JSON object, retrying the open: on Windows a concurrent ``os.replace``
    can briefly make the target unopenable (ERROR_SHARING_VIOLATION)."""
    tries = max(1, int(attempts))
    for attempt in range(tries):
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            if attempt + 1 < tries:
                time.sleep(delay_s)
                continue
            return None
        except Exception:
            return None
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except Exception:
            return None
        return data if isinstance(data, dict) else None
    return None


def _atomic_replace(target: Path, raw: str, tmp: Path, *, attempts: int = 4, delay_s: float = 0.002) -> bool:
    """Write ``raw`` to ``tmp`` then ``os.replace`` it onto ``target``.

    The replace is retried briefly: on Windows a reader holding ``target`` open makes
    ``os.replace`` fail with ERROR_SHARING_VIOLATION, which must not drop a publish.
    """
    tries = max(1, int(attempts))
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    for attempt in range(tries):
        try:
            tmp.write_text(raw, encoding="utf-8")
            os.replace(tmp, target)
            return True
        except OSError:
            if attempt + 1 < tries:
                time.sleep(delay_s)
                continue
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            return False
    return False


def _legacy_removable(path: Path, pid: int) -> bool:
    """Delete the legacy mirror only when we own it, nobody owns it, or its owner is dead."""
    if not path.exists():
        return False
    data = _read_json(path)
    if data is None:
        return True
    try:
        owner = int(data.get("pid") or 0)
    except (TypeError, ValueError):
        owner = 0
    if owner <= 0 or owner == int(pid):
        return True
    return not _pid_is_alive(owner)


def _prune_recycled_pid_shards(bus_dir: Path, pid: int, boot_epoch: str) -> None:
    """Drop shards that share our PID but came from a previous run of that PID."""
    try:
        for p in bus_dir.glob(_SIDECAR_SHARD_GLOB):
            parts = parse_shard_name(p.name)
            if parts is None or parts[0] != int(pid) or parts[1] == boot_epoch:
                continue
            try:
                p.unlink()
            except OSError:
                pass
    except OSError:
        pass


def _remove_writer_files(bus_dir: Path, pid: int) -> bool:
    removed = False
    try:
        for p in bus_dir.glob(_SIDECAR_SHARD_GLOB):
            parts = parse_shard_name(p.name)
            if parts is None or parts[0] != int(pid):
                continue
            try:
                p.unlink()
                removed = True
            except OSError:
                pass
    except OSError:
        pass
    legacy = bus_dir / _SIDECAR_FILENAME
    if _legacy_removable(legacy, pid):
        try:
            legacy.unlink()
            removed = True
        except OSError:
            pass
    try:
        tmp = bus_dir / f"{_SIDECAR_FILENAME}.{os.getpid()}.tmp"
        if tmp.exists():
            tmp.unlink()
    except OSError:
        pass
    return removed


def write_live_state_sidecar(
    bus_dir: str | os.PathLike[str],
    payload: dict[str, Any] | None,
    *,
    min_interval_s: float = _SIDECAR_MIN_INTERVAL_S,
    force: bool = False,
) -> bool:
    """Atomically write this writer's ``live_state.<pid>.<boot_epoch>.json`` shard
    (throttled >= 500ms), mirror it into ``live_state.json`` for compatibility, or
    remove only *our* rows when idle. Never touches another writer's files."""
    if not bus_dir:
        return False
    d = Path(bus_dir)
    dkey = _canonical_dir_key(d)

    is_idle = payload is None or (
        not payload.get("active_turns")
        and not payload.get("streams")
        and not payload.get("activity")
    )
    with _SIDECAR_LOCK:
        if is_idle:
            _SIDECAR_LAST_WRITE.pop(dkey, None)
            return _remove_writer_files(d, _declared_pid(payload))

        now_m = time.monotonic()
        if not force and min_interval_s > 0.0:
            last_m = _SIDECAR_LAST_WRITE.get(dkey, 0.0)
            if last_m > 0.0 and (now_m - last_m) < float(min_interval_s):
                return False

        writer_pid = _declared_pid(payload)
        epoch = _safe_epoch((payload or {}).get("boot_epoch"))
        if not epoch:
            epoch = _BOOT_EPOCH if writer_pid == os.getpid() else "0"
        out = dict(payload)
        out["pid"] = writer_pid
        out.setdefault("updated_ts", time.time())
        out["boot_epoch"] = epoch
        try:
            raw = json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str)
        except (TypeError, ValueError):
            return False

        shard = d / shard_filename(writer_pid, epoch)
        wrote_shard = _atomic_replace(shard, raw, shard.with_name(shard.name + ".tmp"))
        # Best-effort last-writer compat mirror: older readers and the `stat`-based
        # SSE/WS/projection change signals keep working. Never a source of truth.
        wrote_legacy = _atomic_replace(
            d / _SIDECAR_FILENAME, raw, d / f"{_SIDECAR_FILENAME}.{os.getpid()}.tmp"
        )
        if wrote_shard or wrote_legacy:
            _SIDECAR_LAST_WRITE[dkey] = now_m
            _SIDECAR_LAST_WRITE.move_to_end(dkey)
            while len(_SIDECAR_LAST_WRITE) > _SIDECAR_LAST_WRITE_CAP:
                _SIDECAR_LAST_WRITE.popitem(last=False)
            _prune_recycled_pid_shards(d, writer_pid, epoch)
        return wrote_shard or wrote_legacy


def read_live_state_sidecar(
    bus_dir: str | os.PathLike[str],
    *,
    max_age_s: float = _SIDECAR_MAX_AGE_S,
    exclude_pid: int = 0,
    root_swarm_id: str = "",
    require_alive: bool = False,
) -> dict[str, Any] | None:
    """Read the legacy single-file ``live_state.json`` if present and fresh.

    Kept for compatibility with older installs and for callers that only need the
    last writer's mirror. Multi-writer consumers must use
    :func:`read_live_state_union`.

    ``exclude_pid`` / ``require_alive`` / ``root_swarm_id`` apply the same fences as the
    sharded reader (DATA-06): a mirror written by the caller itself, by a dead writer, or
    for another room is refused (or room-filtered) instead of being returned raw.
    """
    if not bus_dir:
        return None
    target = Path(bus_dir) / _SIDECAR_FILENAME
    try:
        st = target.stat()
    except OSError:
        return None
    data = _read_json(target)
    if data is None:
        return None
    now = time.time()
    try:
        updated_ts = float(data.get("updated_ts") or st.st_mtime or 0.0)
    except (TypeError, ValueError):
        updated_ts = float(st.st_mtime or 0.0)
    if max_age_s > 0.0 and updated_ts > 0.0 and (now - updated_ts) > float(max_age_s):
        return None
    try:
        payload_pid = int(data.get("pid") or 0)
    except (TypeError, ValueError):
        payload_pid = 0
    if exclude_pid and payload_pid == int(exclude_pid):
        return None
    if require_alive and not _pid_is_alive(payload_pid):
        return None
    room = str(root_swarm_id or "").strip()
    if room:
        declared = str(data.get("root_swarm_id") or "").strip()
        if declared and declared != room:
            return None
        data = _filter_legacy_payload(data, room, updated_ts)
    return data


def _filter_legacy_payload(data: dict[str, Any], room: str, src_ts: float) -> dict[str, Any]:
    """Room-filter every section of a legacy ``live_state.json`` payload (DATA-06).

    Sessions first (so ``activity`` and session telemetry can be mapped to the room), then
    activity and telemetry through the same ``_merge_session_map``/``_merge_telemetry``
    filters the shard union uses. The result is a payload that only contains this room.
    """
    out: dict[str, Any] = dict(data)
    session_roots: dict[str, str] = {}
    for section in ("active_turns", "streams"):
        merged: dict[str, dict[str, Any]] = {}
        _merge_session_map(merged, data.get(section), room, session_roots)
        out[section] = merged
    activity: dict[str, dict[str, Any]] = {}
    _merge_session_map(activity, data.get("activity"), room, session_roots)
    out["activity"] = activity
    telemetry: dict[str, dict[str, dict[str, Any]]] = {"scopes": {}, "sessions": {}}
    _merge_telemetry(
        telemetry,
        data.get("telemetry"),
        float(src_ts or 0.0),
        {},
        room=room,
        session_roots=session_roots,
    )
    out["telemetry"] = telemetry
    out["legacy_pid"] = int(out.get("pid") or 0)
    return out


def fresh_live_state_shards(
    bus_dir: str | os.PathLike[str],
    *,
    max_age_s: float = _SIDECAR_MAX_AGE_S,
    exclude_pid: int = 0,
) -> list[dict[str, Any]]:
    """Return every *fresh* writer shard, oldest first.

    Each item is ``{"pid", "boot_epoch", "shard", "updated_ts", "payload"}``. Fenced
    per shard on writer-PID liveness and ``updated_ts``/mtime age.
    """
    if not bus_dir:
        return []
    d = Path(bus_dir)
    try:
        paths = list(d.glob(_SIDECAR_SHARD_GLOB))
    except OSError:
        return []
    now = time.time()
    skip_pid = int(exclude_pid or 0)
    fresh: list[dict[str, Any]] = []
    for path in paths:
        parts = parse_shard_name(path.name)
        if parts is None:
            continue
        pid, epoch = parts
        if skip_pid and pid == skip_pid:
            continue
        payload = _read_json(path)
        if payload is None:
            continue
        try:
            st = path.stat()
        except OSError:
            st = None
        try:
            payload_pid = int(payload.get("pid") or pid)
        except (TypeError, ValueError):
            payload_pid = pid
        if payload_pid != pid:
            # The filename is the identity contract; a mismatch is a torn/foreign file.
            continue
        try:
            updated_ts = float(payload.get("updated_ts") or (st.st_mtime if st is not None else 0.0) or 0.0)
        except (TypeError, ValueError):
            updated_ts = float(st.st_mtime or 0.0) if st is not None else 0.0
        if max_age_s > 0.0 and updated_ts > 0.0 and (now - updated_ts) > float(max_age_s):
            continue
        if not _pid_is_alive(pid):
            continue
        payload.setdefault("boot_epoch", epoch)
        fresh.append(
            {
                "pid": pid,
                "boot_epoch": epoch,
                "shard": path.name,
                "updated_ts": updated_ts,
                "payload": payload,
            }
        )
    fresh.sort(key=lambda item: (float(item["updated_ts"]), str(item["shard"])))
    if len(fresh) > _SIDECAR_MAX_SHARDS:
        _logger.warning(
            "sidecar shard count %d exceeds _SIDECAR_MAX_SHARDS=%d; keeping newest shards",
            len(fresh),
            _SIDECAR_MAX_SHARDS,
        )
        fresh = fresh[-_SIDECAR_MAX_SHARDS:]
    return fresh


def _entry_ts(value: Any) -> float:
    if not isinstance(value, dict):
        return 0.0
    for key in ("updated_ts", "turn_started_ts"):
        try:
            ts = float(value.get(key) or 0.0)
        except (TypeError, ValueError):
            ts = 0.0
        if ts > 0.0:
            return ts
    return 0.0


def _merge_session_map(
    dst: dict[str, dict[str, Any]],
    src: Any,
    room: str,
    session_roots: dict[str, str] | None = None,
) -> None:
    """Union one ``{session_id: entry}`` section, newest entry wins, room-filtered.

    ``session_roots`` records each session's ``root_swarm_id`` so sections that carry
    no root of their own (``activity``) can still be scoped to the right room.
    """
    if not isinstance(src, dict):
        return
    for key, value in src.items():
        if not isinstance(value, dict):
            continue
        sid = str(key)
        entry_root = str(value.get("root_swarm_id") or "").strip()
        if session_roots is not None and entry_root:
            session_roots[sid] = entry_root
        effective_root = entry_root or (
            str(session_roots.get(sid) or "") if session_roots is not None else ""
        )
        # RACE-04: when scoped to a room, drop unlabelled entries instead of leaking into sibling rooms.
        if room and (not effective_root or effective_root != room):
            continue
        cur = dst.get(sid)
        if cur is None or _entry_ts(value) >= _entry_ts(cur):
            dst[sid] = dict(value)


def _merge_telemetry(
    dst: dict[str, dict[str, dict[str, Any]]],
    src: Any,
    shard_ts: float,
    seen_ts: dict[tuple[str, str], float],
    *,
    room: str = "",
    session_roots: dict[str, str] | None = None,
) -> None:
    """Union telemetry ``scopes``/``sessions`` groups, newest reporter wins per key.

    ``room`` scopes the union exactly like :func:`_merge_session_map`: a bucket is merged
    only when it positively belongs to the room (its own ``root_swarm_id``/``scope_id``, its
    key, or a session already mapped to the room by ``active_turns``/``streams``).  An
    unlabelled bucket is dropped when a room filter is requested, because it cannot be
    proven to belong to the caller's room - this is the DATA-06 cross-room leak.
    """
    if not isinstance(src, dict):
        return
    for group, aliases in (("scopes", ("scopes", "by_scope")), ("sessions", ("sessions", "by_session"))):
        for alias in aliases:
            raw = src.get(alias)
            if not isinstance(raw, dict):
                continue
            bucket = dst.setdefault(group, {})
            for key, value in raw.items():
                if not isinstance(value, dict):
                    continue
                k = str(key)
                if not _telemetry_entry_in_room(value, k, room, session_roots):
                    continue
                prev_ts = seen_ts.get((group, k))
                if prev_ts is not None and shard_ts < prev_ts:
                    continue
                merged = dict(bucket.get(k) or {})
                for field, fval in value.items():
                    if isinstance(fval, bool) or not isinstance(fval, (int, float)):
                        merged[field] = fval
                        continue
                    if field in merged:
                        try:
                            merged[field] = max(float(merged[field] or 0.0), float(fval))
                        except (TypeError, ValueError):
                            merged[field] = fval
                    else:
                        merged[field] = fval
                bucket[k] = merged
                seen_ts[(group, k)] = max(shard_ts, _entry_ts(value))


def _telemetry_entry_in_room(
    entry: dict[str, Any],
    key: str,
    room: str,
    session_roots: dict[str, str] | None,
) -> bool:
    """True when one telemetry bucket provably belongs to ``room`` (see ``_merge_telemetry``)."""
    if not room:
        return True
    entry_root = str(entry.get("root_swarm_id") or entry.get("room") or "").strip()
    if entry_root:
        return entry_root == room
    if str(key) == room:
        return True
    entry_scope = str(entry.get("scope_id") or "").strip()
    if entry_scope and entry_scope == room:
        return True
    sid = str(entry.get("session_id") or key or "").strip()
    if sid and session_roots is not None:
        mapped = str(session_roots.get(sid) or "").strip()
        if mapped:
            return mapped == room
    return False


def read_live_state_union(
    bus_dir: str | os.PathLike[str],
    *,
    max_age_s: float = _SIDECAR_MAX_AGE_S,
    exclude_pid: int = 0,
    root_swarm_id: str = "",
) -> dict[str, Any] | None:
    """Union every fresh writer shard with the legacy mirror into one live state.

    ``exclude_pid`` skips one writer (usually the caller's own PID, whose state is
    already merged in-process). ``root_swarm_id`` keeps only sessions that belong
    to that room, so a shard from another room is never merged in.
    Returns ``None`` when no writer contributed anything.
    """
    if not bus_dir:
        return None
    d = Path(bus_dir)
    room = str(root_swarm_id or "").strip()
    skip_pid = int(exclude_pid or 0)
    now = time.time()

    active_turns: dict[str, dict[str, Any]] = {}
    streams: dict[str, dict[str, Any]] = {}
    activity: dict[str, dict[str, Any]] = {}
    telemetry: dict[str, dict[str, dict[str, Any]]] = {"scopes": {}, "sessions": {}}
    seen_tele: dict[tuple[str, str], float] = {}
    writers: list[dict[str, Any]] = []
    sources: list[tuple[dict[str, Any], float]] = []
    live_rev = 0
    newest_ts = 0.0
    legacy_pid = 0
    legacy_ts = 0.0
    legacy_status = "absent"

    # 1. Legacy mirror first, so newer shards win on ties. The mirror carries no boot
    #    epoch, so it gets the same writer-PID liveness fence as a shard (DATA-06): a dead
    #    writer's last-writer file must never be merged, and its pid must not be reported.
    try:
        legacy_st = (d / _SIDECAR_FILENAME).stat()
    except OSError:
        legacy_st = None
    if legacy_st is not None:
        legacy = _read_json(d / _SIDECAR_FILENAME)
        if legacy is None:
            legacy_status = "unreadable"
        else:
            try:
                legacy_pid = int(legacy.get("pid") or 0)
            except (TypeError, ValueError):
                legacy_pid = 0
            try:
                legacy_ts = float(legacy.get("updated_ts") or legacy_st.st_mtime or 0.0)
            except (TypeError, ValueError):
                legacy_ts = float(legacy_st.st_mtime or 0.0)
            age_ok = not (
                max_age_s > 0.0 and legacy_ts > 0.0 and (now - legacy_ts) > float(max_age_s)
            )
            if not age_ok:
                legacy_status = "stale"
            elif skip_pid and legacy_pid == skip_pid:
                legacy_status = "own_pid"
            elif legacy_pid <= 0:
                legacy_status = "no_pid"
            elif not _pid_is_alive(legacy_pid):
                legacy_status = "dead_pid"
            else:
                legacy_status = "merged"
                sources.append((legacy, legacy_ts))
    if legacy_status != "merged":
        legacy_pid = 0

    # 2. Fresh shards, oldest first.
    for item in fresh_live_state_shards(d, max_age_s=max_age_s, exclude_pid=skip_pid):
        sources.append((item["payload"], float(item["updated_ts"])))
        writers.append(
            {
                "pid": int(item["pid"]),
                "boot_epoch": str(item["boot_epoch"]),
                "shard": str(item["shard"]),
                "updated_ts": float(item["updated_ts"]),
            }
        )

    if not sources:
        return None

    # 3. Session sections first so ``session -> room`` is known before ``activity``
    #    (activity entries carry no root_swarm_id of their own).
    session_roots: dict[str, str] = {}
    for payload, src_ts in sources:
        _merge_session_map(active_turns, payload.get("active_turns"), room, session_roots)
        _merge_session_map(streams, payload.get("streams"), room, session_roots)
        _merge_telemetry(
            telemetry,
            payload.get("telemetry"),
            src_ts,
            seen_tele,
            room=room,
            session_roots=session_roots,
        )
        try:
            live_rev = max(live_rev, int(payload.get("live_rev") or 0))
        except (TypeError, ValueError):
            pass
        newest_ts = max(newest_ts, src_ts)

    # 4. Activity is scoped through the session/room map from step 3.
    for payload, _src_ts in sources:
        _merge_session_map(activity, payload.get("activity"), room, session_roots)
    return {
        "version": _SIDECAR_UNION_VERSION,
        "pid": int(writers[-1]["pid"]) if writers else legacy_pid,
        "pids": [int(w["pid"]) for w in writers],
        "boot_epochs": [str(w["boot_epoch"]) for w in writers],
        "writers": writers,
        "shard_count": len(writers),
        "legacy_pid": legacy_pid,
        "legacy_ts": legacy_ts,
        "legacy_status": legacy_status,
        "legacy_fenced": legacy_status not in ("absent", "merged"),
        "updated_ts": newest_ts,
        "live_rev": live_rev,
        "active_turns": active_turns,
        "streams": streams,
        "activity": activity,
        "telemetry": telemetry,
    }
