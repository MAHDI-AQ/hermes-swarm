"""Swarm bus submodule: pool."""
from __future__ import annotations

import importlib, importlib.util
import collections, ctypes, hashlib, json, logging, os, random, re, sqlite3, subprocess, sys, threading, time, uuid, weakref
from pathlib import Path
from typing import Any

from ._ref import bus_ref as _b

_log = logging.getLogger("hermes_swarm.bus")

def _load_sibling(mod_suffix: str, filename: str):
    existing = sys.modules.get(mod_suffix) or sys.modules.get(f"hermes_swarm_{mod_suffix}")
    if existing is not None:
        return existing
    _fp = Path(__file__).resolve().parent.parent / filename
    _modname = f"hermes_swarm_{mod_suffix}"
    _sp = importlib.util.spec_from_file_location(_modname, _fp)
    assert _sp is not None and _sp.loader is not None
    _mod = importlib.util.module_from_spec(_sp)
    sys.modules[_modname] = _mod
    _sp.loader.exec_module(_mod)
    return _mod

def _import_parent_sibling(mod_suffix: str, filename: str):
    parent_pkg = (__package__ or "").rpartition(".")[0]
    if parent_pkg:
        try:
            return importlib.import_module(f".{mod_suffix}", package=parent_pkg)
        except ImportError:
            pass
    return _load_sibling(mod_suffix, filename)

_path_utils = _import_parent_sibling("path_utils", "path_utils.py")
_schema = _import_parent_sibling("store_schema", "store_schema.py")
_policies = _import_parent_sibling("policies", "policies.py")
_hub = _import_parent_sibling("event_hub", "event_hub.py")

EVENT_HUB = _hub.EVENT_HUB

resolve_role_profile = _policies.resolve_role_profile

def _read_manifest_version(fallback: str = "24.0.0") -> str:
    """Read the plugin version through the single ``_policies`` manifest parser."""
    return _policies.read_manifest_version(Path(__file__).resolve().parent.parent / "plugin.yaml", fallback)

version = VERSION = _read_manifest_version("24.0.0")

BOOT_EPOCH_ID = uuid.uuid4().hex[:16]

ensure_v7_columns, ensure_v10_columns, ensure_v11_columns, ensure_v12_schema, ensure_v18_schema, ensure_v19_schema, ensure_v20_schema, ensure_v8_schema, ensure_v24_schema, ensure_lineage_schema = (
    _schema.ensure_v7_columns, _schema.ensure_v10_columns, _schema.ensure_v11_columns,
    _schema.ensure_v12_schema, _schema.ensure_v18_schema, _schema.ensure_v19_schema, _schema.ensure_v20_schema, _schema.ensure_v8_schema, _schema.ensure_v24_schema, _schema.ensure_lineage_schema,
)

SCHEMA_V7, SCHEMA_V8, migrate_v6_to_v7, normalize_claim_item = _schema.SCHEMA_V7, _schema.SCHEMA_V8, _schema.migrate_v6_to_v7, _schema.normalize_claim_item

ROLE_PRIMARY, ROLE_COORDINATOR, ROLE_SPECIALIST, ROLE_LEAF, ROLE_ENGINEER = "primary", "coordinator", "specialist", "leaf", "engineer"

ROLES = (ROLE_PRIMARY, ROLE_COORDINATOR, ROLE_SPECIALIST, ROLE_LEAF, ROLE_ENGINEER)

_ROLE_MAP = {
    "primary": ROLE_PRIMARY,
    "parent": ROLE_PRIMARY,
    **{k: (ROLE_COORDINATOR if prof.can_manage else ROLE_LEAF) for k, prof in _policies.ROLE_PROFILES.items()},
    **{
        alias: (ROLE_COORDINATOR if _policies.resolve_role_profile(alias).can_manage else ROLE_LEAF)
        for alias in _policies.ROLE_ALIASES
    },
    "specialist": ROLE_SPECIALIST,
    "engineer": ROLE_ENGINEER,
}

ROLE_ALIASES = _ROLE_MAP

STATE_SPAWNING, STATE_ACTIVE, STATE_WAITING, STATE_IDLE, STATE_SLEEPING, STATE_DORMANT, STATE_ERROR, STATE_RETIRED = (
    "spawning", "active", "waiting", "idle", "sleeping", "dormant", "error", "retired"
)

STATES = (STATE_SPAWNING, STATE_ACTIVE, STATE_WAITING, STATE_IDLE, STATE_SLEEPING, STATE_DORMANT, STATE_ERROR, STATE_RETIRED)

LIVE_STATES = frozenset({STATE_SPAWNING, STATE_ACTIVE, STATE_WAITING, STATE_IDLE, STATE_SLEEPING, STATE_ERROR})

AUDIENCES = frozenset({"", "coordinator", "lead", "primary", "human"})

STEP_OPEN, STEP_STATES = ("pending", "active", "waiting"), ("pending", "active", "waiting", "done", "failed", "blocked", "skipped")

DONE_STATUSES = frozenset({"done", "completed", "complete", "ok", "success", "passed"})

FAILED_STATUSES = frozenset({"failed", "error", "errored", "timeout", "timed_out", "cancelled", "canceled", "killed", "interrupted"})

MESSAGE_KINDS = ("info", "need_decision", "verdict", "steer")

ARTIFACT_TYPES = frozenset({
    "context_pack", "hypothesis", "delta", "verdict", "evidence", "scope_digest",
    "image", "screenshot", "visual_diff", "file", "diff", "log", "report", "url", "data", "note",
})

URGENCIES = frozenset({"low", "normal", "high", "urgent", "blocking"})

_URGENCY_ORDER = ("low", "normal", "high", "urgent", "blocking")

_URGENCY_RANK = {u: idx for idx, u in enumerate(_URGENCY_ORDER)}

_DOMAIN_PROFILES = frozenset({"auto", "software", "research", "planning", "design", "writing", "ops"})

DEFAULT_CHANNEL, CURSOR_ALL, OWNER, CHANNEL_RE = "main", "*", "owner", re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")

JOURNAL_SIZE_LIMIT, MAX_BODY, MAX_CLAIM_TTL, DEFAULT_CLAIM_TTL, RETAIN_MESSAGES = 32 * 1024 * 1024, 64_000, 14_400, 1_800, 5_000

MAX_ARTIFACT_BODY, SCOPE_DIGEST_MAX_CHARS, PREVIEW_BODY_CHARS = 512_000, 8_000, 1_200

_BLOB_MAX_BYTES = 25 * 1024 * 1024

DEPTH_LIMIT, CHILDREN_MAX, WORKERS_MAX, TREE_CAP, LIMITS_SOURCE = 6, 24, 24, 0, "fallback"

_TREE_CAP_CONFIGURED = False

SWARM_MAX_MEMBERS, MEMBER_CAP_FLOOR, MEMBER_CAP_CEILING = 16, 2, 0

CLAIM_ENFORCEMENT, CLAIM_MODES, _RETENTION_DAYS = "warn", ("off", "warn", "refuse"), None

class _SwarmConnection(sqlite3.Connection):
    """Weakref-capable sqlite3.Connection subclass for GC-safe per-connection transaction locks."""


_SQLITE_HAS_RETURNING = sqlite3.sqlite_version_info >= (3, 35, 0)
_POOL, _POOL_MAX_PER_THREAD, _INIT_LOCK, _INIT_ATTEMPTS, _TX_ATTEMPTS = threading.local(), 2, threading.Lock(), 6, 16
_INITIALIZED: dict[str, tuple[int, ...]] = {}
_GLOBAL_POOL_LOCK = threading.Lock()
_GLOBAL_POOL_REGISTRY: dict[str, weakref.WeakSet[Any]] = {}
_TX_LOCK, _TX_DEPTH = threading.Lock(), {}
_TX_CONN_LOCKS_GUARD = threading.Lock()
_TX_CONN_LOCKS: weakref.WeakKeyDictionary[Any, threading.RLock] = weakref.WeakKeyDictionary()
_TX_RAW_CONN_LOCKS: dict[int, threading.RLock] = {}
_TX_RAW_CONN_REFS: dict[int, int] = {}

_GIT_SHA_TTL, _GIT_SHA_LOCK, _GIT_SHA_CACHE = 2.0, threading.Lock(), {}

# SCALE-01: fair write admission.
# SQLite allows exactly one writer per database file. Without an in-process gate every
# contending thread hits BEGIN IMMEDIATE at once and SQLite's busy handler decides the
# winner, so a herd of N writers starves arbitrary threads for seconds (measured 200-member
# p95 5.7s with 0.7s of actual work). One re-entrant admission lock per database file turns
# that lottery into FIFO queueing: only the head of the queue touches the write lock, and the
# tail latency becomes queue depth x service time. It is not a worker cap -- every caller
# still runs, just in arrival order.
_ADMIT_GUARD, _ADMIT_LOCKS = threading.Lock(), weakref.WeakValueDictionary()
_CONN_KEYS: "weakref.WeakKeyDictionary[Any, str]" = weakref.WeakKeyDictionary()

_BACKOFF_BASE_S, _BACKOFF_CAP_S = 0.002, 0.25
_TX_RETRY_BUDGET_S = 8.0


def _now() -> float:
    return time.time()


def boot_epoch_id() -> str:
    """Return the process-start boot epoch identifier."""
    return BOOT_EPOCH_ID

def owner_pid() -> int:
    """Return the current process PID for orphan/liveness tracking."""
    return os.getpid()

def _backoff_sleep(attempt: int, base_s: float = _BACKOFF_BASE_S, cap_s: float | None = None, *, remaining_s: float | None = None) -> float:
    """Full-jitter exponential backoff; returns the seconds actually slept.

    Uniform jitter in ``[0, ceiling]`` (AWS "full jitter") instead of a narrow band around
    the ceiling: with a herd of retrying writers a narrow band makes every loser wake in the
    same window and collide again, which is what produced the multi-second tail. ``remaining_s``
    bounds the sleep by the caller's retry budget so retries can never add unbounded latency.
    """
    ceiling = float(base_s) * (2.0 ** min(max(0, int(attempt)), 10))
    ceiling = min(ceiling, _BACKOFF_CAP_S if cap_s is None else float(cap_s))
    if remaining_s is not None:
        ceiling = min(ceiling, max(0.0, float(remaining_s)))
    delay = random.uniform(0.0, ceiling) if ceiling > 0.0 else 0.0
    if delay > 0.0:
        time.sleep(delay)
    return delay


def _conn_db_key(conn: sqlite3.Connection) -> str:
    """Return a stable per-database-file key for write admission (never per connection)."""
    key = getattr(conn, "_hsw_db_key", "")
    if key:
        return str(key)
    key = ""
    try:
        with _ADMIT_GUARD:
            key = _CONN_KEYS.get(conn, "")
    except TypeError:
        key = ""  # plain sqlite3.Connection: not weakref-able
    if not key:
        path = ""
        try:
            row = conn.execute("PRAGMA database_list").fetchone()
            if row is not None:
                path = str(row[2] or "")
        except sqlite3.Error:
            path = ""
        key = os.path.normcase(os.path.abspath(path)) if path else f"conn:{id(conn)}"
    _tag_conn_key(conn, key)
    return key


def _tag_conn_key(conn: sqlite3.Connection, key: str) -> None:
    try:
        conn._hsw_db_key = key
        return
    except Exception:
        pass
    try:
        with _ADMIT_GUARD:
            _CONN_KEYS[conn] = key
    except TypeError:
        pass  # plain sqlite3.Connection: fall back to per-call PRAGMA lookups
    except Exception:
        pass


def _admit_lock(key: str) -> threading.RLock:
    """Return the process-wide FIFO-ish write admission lock for database `key`."""
    with _ADMIT_GUARD:
        lock = _ADMIT_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _ADMIT_LOCKS[key] = lock
        return lock

def _pid_is_alive(pid: int) -> bool:
    """Return True if OS process `pid` is currently alive."""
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

def _default_db_path() -> str:
    """Resolve swarm_bus.db: HERMES_HOME -> %LOCALAPPDATA%\\hermes (Windows) -> ~/.hermes."""
    env_home = os.environ.get("HERMES_HOME", "").strip()
    if env_home:
        home = Path(env_home)
    elif os.name == "nt":
        la = os.environ.get("LOCALAPPDATA", "").strip()
        cand = Path(la) / "hermes" if la else None
        home = cand if (cand is not None and cand.exists()) else (Path.home() / ".hermes")
    else:
        home = Path.home() / ".hermes"
    return str(home / "plugin-data" / "swarm-bus" / "swarm_bus.db")

db_path = _default_db_path

def invalidate_git_sha_cache(cwd: str = "") -> None:
    """Invalidate canonical git tree SHA cache for cwd (or all entries if empty)."""
    with _GIT_SHA_LOCK:
        if cwd:
            _GIT_SHA_CACHE.pop(cwd, None)
            _GIT_SHA_CACHE.pop(os.path.normcase(os.path.abspath(cwd)), None)
        else:
            _GIT_SHA_CACHE.clear()

def compute_git_tree_sha(cwd: str = "") -> str:
    """Canonical repo state hash (HEAD + porcelain + diff HEAD + stat mtime/size); '' if not a git repo."""
    work, now, index_mtime = cwd or os.getcwd(), time.monotonic(), 0.0
    key = os.path.normcase(os.path.abspath(work))
    try:
        git_idx = Path(work) / ".git" / "index"
        index_mtime = git_idx.stat().st_mtime if git_idx.exists() else 0.0
    except Exception:
        pass
    with _GIT_SHA_LOCK:
        cached = _GIT_SHA_CACHE.get(key)
        if cached and (now - cached[0]) < _GIT_SHA_TTL and cached[1] == index_mtime:
            return cached[2]
    kw: dict[str, Any] = {"cwd": work, "capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace",
                          "timeout": 2.0, "env": {**os.environ, "GIT_TERMINAL_PROMPT": "0"}}
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW
    base, digest = ["git", "--no-optional-locks", "-c", "core.hooksPath=", "-C", work], ""
    try:
        head_res = subprocess.run([*base, "rev-parse", "HEAD"], **kw)
        if head_res.returncode == 0:
            status_res = subprocess.run([*base, "status", "--porcelain"], **kw)
            diff_res = subprocess.run([*base, "diff", "HEAD"], **kw)
            stat_lines: list[str] = []
            for raw_line in (status_res.stdout or "").splitlines():
                rel = raw_line[3:].strip() if len(raw_line) > 3 else ""
                rel = rel.split(" -> ", 1)[1].strip() if " -> " in rel else rel
                if rel:
                    try:
                        st = (Path(work) / rel).stat()
                        stat_lines.append(f"{rel}:{st.st_mtime_ns}:{st.st_size}")
                    except OSError:
                        stat_lines.append(f"{rel}:missing")
            payload = f"{head_res.stdout.strip()}\n{status_res.stdout}\n{diff_res.stdout}\n" + "\n".join(stat_lines)
            digest = hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()[:16]
    except Exception:
        digest = ""
    with _GIT_SHA_LOCK:
        if len(_GIT_SHA_CACHE) >= 64:
            _GIT_SHA_CACHE.clear()
        _GIT_SHA_CACHE[key] = (now, index_mtime, digest)
    return digest

def _pool_map() -> collections.OrderedDict[str, sqlite3.Connection]:
    conns = getattr(_POOL, "conns", None)
    if conns is None or not isinstance(conns, collections.OrderedDict):
        conns = collections.OrderedDict()
        _POOL.conns = conns
    return conns

def _pool_key(path: str | os.PathLike[str]) -> str:
    p = os.fspath(path)
    if p.startswith("file:"):
        return p
    try:
        return str(Path(p).resolve())
    except Exception:
        return p

def _db_file_sig(path: str | os.PathLike[str] | None) -> tuple[int, int] | None:
    if path is None:
        return None
    raw = os.fspath(path)
    if not raw or raw in (":memory:", "file::memory:") or raw.startswith("file:"):
        return None
    try:
        st = os.stat(raw)
        return (int(getattr(st, "st_ino", 0) or 0), int(getattr(st, "st_ctime_ns", 0) or 0))
    except OSError:
        return None


def _db_schema_sig(conn: sqlite3.Connection, path: str | os.PathLike[str] | None) -> tuple[int, ...]:
    fsig = _db_file_sig(path)
    try:
        sver_row = conn.execute("PRAGMA schema_version").fetchone()
        sver = int(sver_row[0]) if sver_row is not None else 0
    except sqlite3.Error:
        sver = 0
    return (fsig[0], fsig[1], sver) if fsig is not None else (0, 0, sver)


def _configure_conn(conn: sqlite3.Connection, *, readonly: bool = False) -> None:
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA foreign_keys=ON")
    if readonly:
        conn.execute("PRAGMA query_only=ON")
    else:
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute(f"PRAGMA journal_size_limit={JOURNAL_SIZE_LIMIT}")

def _initialize_db(conn: sqlite3.Connection) -> None:
    last: Exception | None = None
    for attempt in range(_INIT_ATTEMPTS):
        try:
            conn.execute("PRAGMA busy_timeout=15000")
            conn.execute("PRAGMA journal_mode=WAL")
            migrate_v6_to_v7(conn)
            return
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if "locked" not in msg and "busy" not in msg:
                raise
            last = exc
            _backoff_sleep(attempt, base_s=0.015, cap_s=0.5)
    raise last if last else sqlite3.OperationalError("bus initialization failed")

def _release_idle_snapshot(conn: sqlite3.Connection) -> None:
    """Ensure pooled connections outside active _run_immediate scopes do not pin open WAL snapshots."""
    cid = id(conn)
    tx_key = (cid, threading.get_ident())
    with _TX_LOCK:
        depth = _TX_DEPTH.get(tx_key, 0)
    if depth == 0 and getattr(conn, "in_transaction", False):
        try:
            conn.commit()
        except sqlite3.Error:
            pass

def connect(path: str | os.PathLike[str] | None = None, *, read_only: bool = False, pooled: bool = True) -> sqlite3.Connection:
    """Open or return thread-local pooled SQLite connection (bypasses :memory:, read_only, or pooled=False)."""
    target = os.fspath(path) if path is not None else db_path()
    is_uri = target.startswith("file:")
    if read_only or (is_uri and "mode=ro" in target):
        ro_target = target if (is_uri and "mode=ro" in target) else ((target + ("&mode=ro" if "?" in target else "?mode=ro")) if is_uri else f"file:{Path(target).as_posix()}?mode=ro")
        conn = sqlite3.connect(ro_target, check_same_thread=False, timeout=15.0, uri=True, factory=_SwarmConnection)
        _configure_conn(conn, readonly=True)
        return conn
    if not target or target in (":memory:", "file::memory:") or ":memory:" in target:
        conn = sqlite3.connect(target, check_same_thread=False, timeout=15.0, uri=is_uri, factory=_SwarmConnection)
        _configure_conn(conn)
        migrate_v6_to_v7(conn)
        _tag_conn_key(conn, f"mem:{id(conn)}")
        return conn
    key, pool = _pool_key(target), _pool_map()
    if pooled and (cached := pool.get(key)) is not None:
        cached_sig = _INITIALIZED.get(key)
        try:
            cur_sig = _db_schema_sig(cached, target) if not is_uri else None
        except Exception:
            cur_sig = (-1,)
        if cur_sig is None or cached_sig == cur_sig:
            try:
                _release_idle_snapshot(cached)
                cached.execute("PRAGMA busy_timeout=15000")
                cached.execute("SELECT 1 FROM scopes LIMIT 1").fetchone()
                pool.move_to_end(key)
                _tag_conn_key(cached, key)
                return cached
            except (sqlite3.ProgrammingError, sqlite3.OperationalError):
                pass
        pool.pop(key, None)
        # Do not close the evicted connection: another caller may still hold it.
        # Dropping the pool reference is enough; GC closes it when the last user releases it.
    if not is_uri:
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, check_same_thread=False, timeout=15.0, uri=is_uri, factory=_SwarmConnection)
    _tag_conn_key(conn, key)
    try:
        _configure_conn(conn)
        cur_sig = _db_schema_sig(conn, target) if not is_uri else None
        cached_sig = _INITIALIZED.get(key)
        need_init = (cached_sig is None) or (cur_sig is not None and cached_sig != cur_sig)
        if need_init:
            with _INIT_LOCK:
                cur_sig = _db_schema_sig(conn, target) if not is_uri else None
                cached_sig = _INITIALIZED.get(key)
                if cached_sig is None or (cur_sig is not None and cached_sig != cur_sig):
                    _initialize_db(conn)
                    _INITIALIZED[key] = _db_schema_sig(conn, target) if not is_uri else (0, 0, 0)
    except Exception:
        conn.close()
        raise
    if pooled:
        pool[key] = conn
        pool.move_to_end(key)
        with _GLOBAL_POOL_LOCK:
            reg = _GLOBAL_POOL_REGISTRY.setdefault(key, weakref.WeakSet())
            reg.add(conn)
        while len(pool) > _POOL_MAX_PER_THREAD:
            _evk, evict_conn = pool.popitem(last=False)
            try:
                evict_conn.close()
            except Exception:
                pass
    return conn

def close_pooled(path: str | os.PathLike[str] | None = None, *, exclude: Any = None) -> None:
    """Close thread-local pooled connection(s), optionally leaving one active connection open."""
    pool = _pool_map()
    keys = list(pool.keys()) if path is None else [_pool_key(path)]
    for key in keys:
        conn = pool.get(key)
        if conn is None or conn is exclude:
            continue
        pool.pop(key, None)
        try:
            conn.close()
        except Exception:
            pass


def _close_pooled_everywhere(
    path: str | os.PathLike[str] | None = None,
    *,
    exclude: Any = None,
    include_current_thread: bool = False,
) -> None:
    """Close pooled connections across threads for path, leaving the caller's thread and one active conn alone."""
    current_ids = {id(c) for c in _pool_map().values()}
    if include_current_thread:
        close_pooled(path, exclude=exclude)
    with _GLOBAL_POOL_LOCK:
        if path is None:
            targets = list(_GLOBAL_POOL_REGISTRY.items())
            _GLOBAL_POOL_REGISTRY.clear()
        else:
            key = _pool_key(path)
            ws = _GLOBAL_POOL_REGISTRY.pop(key, None)
            targets = [(key, ws)] if ws is not None else []
    for _k, ws in targets:
        if ws is None:
            continue
        for c in list(ws):
            if c is exclude or id(c) in current_ids:
                continue
            try:
                c.close()
            except Exception:
                pass


def close_all() -> None:
    """Close all pooled DB connections across threads and the pooled session_lineage writer."""
    _close_pooled_everywhere(None, include_current_thread=True)
    _b.close_lineage_writer()


shutdown = close_all

def _checkpoint_wal_file(db_file: str | os.PathLike[str] | None) -> None:
    if db_file is None:
        return
    raw = os.fspath(db_file)
    if not raw or raw in (":memory:", "file::memory:") or raw.startswith("file:"):
        return
    if not os.path.isfile(raw):
        return
    c: sqlite3.Connection | None = None
    try:
        c = sqlite3.connect(raw, timeout=2.0, check_same_thread=False)
        c.execute("PRAGMA busy_timeout=2000")
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except (sqlite3.Error, OSError):
        pass
    finally:
        if c is not None:
            try:
                c.close()
            except Exception:
                pass

def close_and_checkpoint(path: str | os.PathLike[str] | None = None) -> None:
    """Close pooled connection(s) for path (or all) and run best-effort PRAGMA wal_checkpoint(TRUNCATE)."""
    targets = list(_pool_map().keys()) if path is None else [_pool_key(path)]
    close_pooled(path)
    for t in targets:
        _checkpoint_wal_file(t)

def _acquire_tx_conn_lock(conn: sqlite3.Connection) -> tuple[threading.RLock, int | None]:
    with _TX_CONN_LOCKS_GUARD:
        try:
            lock = _TX_CONN_LOCKS.get(conn)
            if lock is None:
                lock = threading.RLock()
                _TX_CONN_LOCKS[conn] = lock
            return lock, None
        except TypeError:
            cid = id(conn)
            lock = _TX_RAW_CONN_LOCKS.get(cid)
            if lock is None:
                lock = threading.RLock()
                _TX_RAW_CONN_LOCKS[cid] = lock
            _TX_RAW_CONN_REFS[cid] = _TX_RAW_CONN_REFS.get(cid, 0) + 1
            return lock, cid


def _release_tx_conn_lock_ref(raw_cid: int | None) -> None:
    if raw_cid is None:
        return
    with _TX_CONN_LOCKS_GUARD:
        rem = _TX_RAW_CONN_REFS.get(raw_cid, 1) - 1
        if rem <= 0:
            _TX_RAW_CONN_REFS.pop(raw_cid, None)
            _TX_RAW_CONN_LOCKS.pop(raw_cid, None)
        else:
            _TX_RAW_CONN_REFS[raw_cid] = rem


def _run_immediate(conn: sqlite3.Connection, fn: Any, attempts: int = _TX_ATTEMPTS) -> Any:
    # SCALE-01: queue writers per database file instead of letting SQLite's busy handler
    # pick a random winner. The lock is re-entrant, so nested cross-connection writes to the
    # same file from the same thread still work; different database files never share a lock.
    with _admit_lock(_conn_db_key(conn)):
        return _run_immediate_locked(conn, fn, attempts)


def _run_immediate_locked(conn: sqlite3.Connection, fn: Any, attempts: int = _TX_ATTEMPTS) -> Any:
    cid = id(conn)
    tx_key = (cid, threading.get_ident())
    conn_lock, raw_cid = _acquire_tx_conn_lock(conn)
    try:
        with conn_lock:
            with _TX_LOCK:
                depth = _TX_DEPTH.get(tx_key, 0)
                _TX_DEPTH[tx_key] = depth + 1
            try:
                if depth == 0:
                    try:
                        conn.execute("PRAGMA busy_timeout=15000")
                    except sqlite3.Error:
                        pass
                    last_exc: Exception | None = None
                    max_tries = max(1, int(attempts or 1))
                    deadline = time.monotonic() + _TX_RETRY_BUDGET_S
                    for try_i in range(max_tries):
                        _schema._begin_immediate(conn, attempts=max_tries)
                        try:
                            res = fn()
                            conn.commit()
                            return res
                        except sqlite3.OperationalError as exc:
                            if conn.in_transaction:
                                try:
                                    conn.rollback()
                                except sqlite3.Error:
                                    pass
                            msg = str(exc).lower()
                            remain = deadline - time.monotonic()
                            if ("locked" in msg or "busy" in msg) and try_i + 1 < max_tries and remain > 0.0:
                                last_exc = exc
                                _backoff_sleep(try_i, remaining_s=remain)
                                continue
                            raise
                        except Exception:
                            if conn.in_transaction:
                                conn.rollback()
                            raise
                    raise last_exc if last_exc is not None else sqlite3.OperationalError("_run_immediate failed")
                sp = f"_hsw_sp_{depth}"
                conn.execute(f"SAVEPOINT {sp}")
                try:
                    res = fn()
                    conn.execute(f"RELEASE SAVEPOINT {sp}")
                    return res
                except Exception:
                    try:
                        conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                        conn.execute(f"RELEASE SAVEPOINT {sp}")
                    except Exception:
                        pass
                    raise
            finally:
                with _TX_LOCK:
                    cur = _TX_DEPTH.get(tx_key, 1) - 1
                    if cur <= 0:
                        _TX_DEPTH.pop(tx_key, None)
                    else:
                        _TX_DEPTH[tx_key] = cur
    finally:
        _release_tx_conn_lock_ref(raw_cid)

def _to_json(val: Any, default: str = "{}") -> str:
    return default if val is None else ((val.strip() or default) if isinstance(val, str) else json.dumps(val, ensure_ascii=False))

def _parse_meta(raw: str | None) -> dict[str, Any]:
    try:
        obj = json.loads(raw or "{}")
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}

def role_kind(raw: str) -> str:
    return _ROLE_MAP.get((raw or "").strip().lower(), "")

def normalise_channel(raw: Any) -> str:
    text = str(raw or "").strip().lower().lstrip("#")
    return text if CHANNEL_RE.match(text) else DEFAULT_CHANNEL

def set_member_cap(value: Any) -> int:
    global SWARM_MAX_MEMBERS
    try:
        v = int(value)
        SWARM_MAX_MEMBERS = 0 if v <= 0 else max(MEMBER_CAP_FLOOR, v)
    except (TypeError, ValueError):
        pass
    return SWARM_MAX_MEMBERS

def set_limits(
    children_max: int | None = None,
    spawn_depth: int | None = None,
    workers_max: int | None = None,
    tree_cap: int | None = None,
    member_cap: int | None = None,
    source: str = "config",
) -> dict[str, Any]:
    global CHILDREN_MAX, WORKERS_MAX, DEPTH_LIMIT, TREE_CAP, _TREE_CAP_CONFIGURED, LIMITS_SOURCE
    if children_max is not None:
        cm = int(children_max)
        CHILDREN_MAX = 0 if cm <= 0 else cm
    if workers_max is not None:
        wm = int(workers_max)
        WORKERS_MAX = 0 if wm <= 0 else wm
    elif children_max is not None:
        WORKERS_MAX = 0 if CHILDREN_MAX == 0 else max(0, CHILDREN_MAX - 1)
    if spawn_depth is not None:
        sd = int(spawn_depth)
        DEPTH_LIMIT = 0 if sd <= 0 else sd
    if tree_cap is not None:
        tc = int(tree_cap)
        TREE_CAP = 0 if tc <= 0 else tc
        _TREE_CAP_CONFIGURED = True
    if member_cap is not None:
        set_member_cap(member_cap)
    LIMITS_SOURCE = source or "config"
    return limits()

def limits() -> dict[str, Any]:
    """Advertised runtime limits.

    ``children_max`` mirrors the host delegation knob (``delegation.max_concurrent_children``
    / ``max_concurrent_children``). It is enforced as a cap on *concurrent child turns*
    (``_effective_leaf_concurrency_cap``), never as a per-parent sibling count: a coordinator
    may own more teammates than ``children_max`` (fan-out is bounded only by ``spawn_depth``,
    ``tree_cap`` and ``member_cap``). The semantics are advertised explicitly so a UI or agent
    cannot read ``children_max`` as an enforced child-count ceiling.
    """
    return {
        "children_max": CHILDREN_MAX,
        "children_concurrency_max": CHILDREN_MAX,
        "children_max_semantics": "concurrent_child_turns",
        "children_count_cap": 0,
        "workers_max": WORKERS_MAX,
        "spawn_depth": DEPTH_LIMIT,
        "tree_cap": TREE_CAP,
        "member_cap": SWARM_MAX_MEMBERS,
        "source": LIMITS_SOURCE,
    }

def set_claim_enforcement(mode: Any) -> str:
    global CLAIM_ENFORCEMENT
    text = str(mode or "").strip().lower()
    CLAIM_ENFORCEMENT = text if text in CLAIM_MODES else "warn"
    return CLAIM_ENFORCEMENT

def set_retention_days(days: Any) -> int:
    global _RETENTION_DAYS
    try:
        _RETENTION_DAYS = max(0, int(days)) if days is not None else None
    except (TypeError, ValueError):
        _RETENTION_DAYS = None
    default_days = int(_policies.CONFIG_DEFAULTS.get("retention_days", 14))
    return _RETENTION_DAYS if _RETENTION_DAYS is not None else default_days
