"""Swarm bus v8 storage: thread-local SQLite WAL pool, scopes, steps, gates, claims, history, and inbox."""
from __future__ import annotations

import collections, ctypes, fnmatch, hashlib, importlib.util, json, logging, math, mimetypes, os, random, re, shutil, sqlite3, stat, subprocess, sys, tempfile, threading, time, uuid
from pathlib import Path
from typing import Any

_log = logging.getLogger("hermes_swarm.bus")

try:
    from . import path_utils as _path_utils
except ImportError:
    _path_utils = None

def _load_sibling(mod_suffix: str, filename: str):
    existing = sys.modules.get(mod_suffix) or sys.modules.get(f"hermes_swarm_{mod_suffix}")
    if existing is not None:
        return existing
    _fp = Path(__file__).resolve().parent / filename
    _modname = f"hermes_swarm_{mod_suffix}"
    _sp = importlib.util.spec_from_file_location(_modname, _fp)
    assert _sp is not None and _sp.loader is not None
    _mod = importlib.util.module_from_spec(_sp)
    sys.modules[_modname] = _mod
    _sp.loader.exec_module(_mod)
    return _mod

try:
    from . import store_schema as _schema
except ImportError:
    _schema = _load_sibling("store_schema", "store_schema.py")

try:
    from . import policies as _policies
except ImportError:
    _policies = _load_sibling("policies", "policies.py")

try:
    from . import event_hub as _hub
except ImportError:
    _hub = _load_sibling("event_hub", "event_hub.py")

EVENT_HUB = _hub.EVENT_HUB
resolve_role_profile = _policies.resolve_role_profile


def _read_manifest_version(fallback: str = "23.0.0") -> str:
    try:
        raw = (Path(__file__).resolve().parent / "plugin.yaml").read_text(encoding="utf-8", errors="replace")
        m = re.search(r"^\s*version\s*:\s*['\"]?([0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9._-]+)?)['\"]?", raw, re.MULTILINE)
        if m:
            return m.group(1).strip()
    except OSError:
        pass
    return fallback


version = VERSION = _read_manifest_version("23.0.0")
BOOT_EPOCH_ID = uuid.uuid4().hex[:16]
ensure_v7_columns, ensure_v10_columns, ensure_v11_columns, ensure_v12_schema, ensure_v18_schema, ensure_v19_schema, ensure_v20_schema, ensure_v8_schema, ensure_lineage_schema = (
    _schema.ensure_v7_columns, _schema.ensure_v10_columns, _schema.ensure_v11_columns,
    _schema.ensure_v12_schema, _schema.ensure_v18_schema, _schema.ensure_v19_schema, _schema.ensure_v20_schema, _schema.ensure_v8_schema, _schema.ensure_lineage_schema,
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
_POOL, _POOL_MAX_PER_THREAD, _INIT_LOCK, _INITIALIZED, _INIT_ATTEMPTS, _TX_ATTEMPTS = threading.local(), 2, threading.Lock(), set(), 6, 16
_LINEAGE_LOCK = threading.Lock()
_TX_LOCK, _TX_DEPTH, _TX_CONN_LOCKS = threading.Lock(), {}, {}
_GIT_SHA_TTL, _GIT_SHA_LOCK, _GIT_SHA_CACHE = 2.0, threading.Lock(), {}

def _now() -> float:
    return time.time()


def boot_epoch_id() -> str:
    """Return the process-start boot epoch identifier."""
    return BOOT_EPOCH_ID


def owner_pid() -> int:
    """Return the current process PID for orphan/liveness tracking."""
    return os.getpid()


def _backoff_sleep(attempt: int, base_s: float = 0.01, cap_s: float = 0.5) -> None:
    delay = min(cap_s, base_s * (2 ** min(max(0, int(attempt)), 6)))
    time.sleep(delay * (0.75 + 0.5 * random.random()))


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
_PLACEHOLDER_OWNERS = frozenset({"owner", "user", "human"})


def owner_partition_key(root_owner_session: str) -> str:
    """Return Windows MAX_PATH-safe deterministic partition directory key '<slug>_<sha12>'."""
    canon = str(root_owner_session or "").strip()
    if not canon:
        raise ValueError("root_owner_session is required")
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", canon).strip("._-")[:20] or "sess"
    digest = hashlib.sha256(canon.encode("utf-8", errors="replace")).hexdigest()[:12]
    return f"{slug}_{digest}"


def swarm_bus_root(base_db_path: str | os.PathLike[str] | None = None) -> Path:
    """Return canonical plugin-data/swarm-bus directory given base DB path, partition DB path, dir path, or None."""
    raw = base_db_path if base_db_path is not None else db_path()
    p = Path(os.fspath(raw)).resolve()
    if p.is_dir():
        return p
    if p.name == "swarm.db" and p.parent.parent.name == "sessions":
        return p.parent.parent.parent
    if p.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
        return p.parent
    return p


def lineage_db_path(base_db_path: str | os.PathLike[str] | None = None) -> Path:
    """Return path to zero-payload session_lineage.db inside swarm-bus root."""
    return swarm_bus_root(base_db_path) / "session_lineage.db"


def session_dir_for_owner(root_owner_session: str, base_db_path: str | os.PathLike[str] | None = None) -> Path:
    """Return confined per-root-owner directory '<swarm-bus>/sessions/<owner_key>'."""
    bus_root = swarm_bus_root(base_db_path).resolve()
    sessions_root = (bus_root / "sessions").resolve()
    part = (sessions_root / owner_partition_key(root_owner_session)).resolve()
    if not part.is_relative_to(sessions_root):
        raise ValueError("invalid session partition path")
    return part


def db_path_for_owner(root_owner_session: str, base_db_path: str | os.PathLike[str] | None = None) -> Path:
    """Return '<swarm-bus>/sessions/<owner_key>/swarm.db'."""
    return session_dir_for_owner(root_owner_session, base_db_path) / "swarm.db"


def blob_root_for_owner(
    root_owner_session: str,
    scope_or_root_id: str,
    base_db_path: str | os.PathLike[str] | None = None,
) -> Path:
    """Return confined CAS blob directory for owner partition (or legacy root when owner is empty)."""
    own = str(root_owner_session or "").strip()
    if own:
        blobs_root = (session_dir_for_owner(own, base_db_path) / "blobs").resolve()
    else:
        blobs_root = (swarm_bus_root(base_db_path) / "blobs").resolve()
    vault = (blobs_root / _safe_blob_root(scope_or_root_id)).resolve()
    if not vault.is_relative_to(blobs_root):
        raise ValueError("invalid blob vault path")
    return vault


def scratch_root_for_owner(
    root_owner_session: str,
    scope_id: str,
    lane_key: str = "",
    base_db_path: str | os.PathLike[str] | None = None,
) -> Path:
    """Return confined per-owner/per-scope (and optional lane) scratch directory."""
    bus_root = swarm_bus_root(base_db_path).resolve()
    own = str(root_owner_session or "").strip()
    if own:
        root_dir = session_dir_for_owner(own, base_db_path) / "scratch"
    else:
        root_dir = bus_root / "cache" / "scratch"
    root_dir = root_dir.resolve()
    cand = (root_dir / _safe_blob_root(scope_id)).resolve()
    if str(lane_key or "").strip():
        cand = (cand / _safe_blob_root(lane_key)).resolve()
    if not cand.is_relative_to(root_dir):
        raise ValueError("invalid scratch path")
    return cand


def _resolve_lineage_relpath(bus_root: Path, raw_rel: str) -> Path:
    rel = str(raw_rel or "").strip()
    p = Path(rel)
    if p.is_absolute():
        return p.resolve()
    resolved = (bus_root / p).resolve()
    if not resolved.is_relative_to(bus_root.resolve()):
        raise ValueError("lineage path escapes swarm-bus root")
    return resolved


def _open_lineage_conn(lpath: Path, *, readonly: bool) -> sqlite3.Connection:
    if readonly:
        uri = lpath.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("PRAGMA query_only=ON")
        return conn
    lpath.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(lpath), timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute(f"PRAGMA journal_size_limit={JOURNAL_SIZE_LIMIT}")
    return conn


def lineage_register(
    session_id: str,
    root_owner_session: str,
    root_swarm_id: str,
    scope_id: str,
    *,
    tip_session_id: str = "",
    state: str = "open",
    db_path: str | os.PathLike[str] | None = None,
    base_db_path: str | os.PathLike[str] | None = None,
) -> Path:
    """Atomically register/update session, scope, and root-owner routing in session_lineage.db (zero payload)."""
    own = str(root_owner_session or "").strip()
    root_id = str(root_swarm_id or scope_id or "").strip()
    sc_id = str(scope_id or root_id).strip()
    eff_sid = str(session_id or own).strip()
    tip = str(tip_session_id or "").strip()
    st = (state or "open").strip().lower() or "open"
    if not (own and root_id and sc_id and eff_sid):
        raise ValueError("session_id, root_owner_session, root_swarm_id, and scope_id are required")
    bus_root = swarm_bus_root(base_db_path if base_db_path is not None else db_path).resolve()
    target_db = Path(os.fspath(db_path)).resolve() if db_path is not None else db_path_for_owner(own, bus_root)
    try:
        db_rel = target_db.relative_to(bus_root).as_posix()
    except ValueError:
        db_rel = str(target_db)
    lpath = lineage_db_path(bus_root)
    now = _now()
    with _LINEAGE_LOCK:
        conn = _open_lineage_conn(lpath, readonly=False)
        try:
            _schema.ensure_lineage_schema(conn)
            _schema._begin_immediate(conn)
            try:
                conn.execute(
                    "INSERT INTO session_routes(session_id, tip_session_id, root_owner_session, root_swarm_id, scope_id, db_relpath, updated_ts)"
                    " VALUES(?, ?, ?, ?, ?, ?, ?) ON CONFLICT(session_id) DO UPDATE SET"
                    " tip_session_id=CASE WHEN excluded.tip_session_id!='' THEN excluded.tip_session_id ELSE session_routes.tip_session_id END,"
                    " root_owner_session=excluded.root_owner_session, root_swarm_id=excluded.root_swarm_id,"
                    " scope_id=excluded.scope_id, db_relpath=excluded.db_relpath, updated_ts=excluded.updated_ts",
                    (eff_sid, tip, own, root_id, sc_id, db_rel, now),
                )
                if tip and tip != eff_sid:
                    conn.execute(
                        "INSERT INTO session_routes(session_id, tip_session_id, root_owner_session, root_swarm_id, scope_id, db_relpath, updated_ts)"
                        " VALUES(?, ?, ?, ?, ?, ?, ?) ON CONFLICT(session_id) DO UPDATE SET"
                        " tip_session_id=excluded.tip_session_id, root_owner_session=excluded.root_owner_session,"
                        " root_swarm_id=excluded.root_swarm_id, scope_id=excluded.scope_id,"
                        " db_relpath=excluded.db_relpath, updated_ts=excluded.updated_ts",
                        (tip, tip, own, root_id, sc_id, db_rel, now),
                    )
                conn.execute(
                    "INSERT INTO scope_routes(scope_id, root_owner_session, root_swarm_id, db_relpath, updated_ts)"
                    " VALUES(?, ?, ?, ?, ?) ON CONFLICT(scope_id) DO UPDATE SET"
                    " root_owner_session=excluded.root_owner_session, root_swarm_id=excluded.root_swarm_id,"
                    " db_relpath=excluded.db_relpath, updated_ts=excluded.updated_ts",
                    (sc_id, own, root_id, db_rel, now),
                )
                if root_id != sc_id:
                    conn.execute(
                        "INSERT OR IGNORE INTO scope_routes(scope_id, root_owner_session, root_swarm_id, db_relpath, updated_ts)"
                        " VALUES(?, ?, ?, ?, ?)",
                        (root_id, own, root_id, db_rel, now),
                    )
                conn.execute(
                    "INSERT INTO active_roots(root_owner_session, root_swarm_id, db_relpath, state, updated_ts)"
                    " VALUES(?, ?, ?, ?, ?) ON CONFLICT(root_owner_session) DO UPDATE SET"
                    " root_swarm_id=excluded.root_swarm_id, db_relpath=excluded.db_relpath,"
                    " state=excluded.state, updated_ts=excluded.updated_ts",
                    (own, root_id, db_rel, st, now),
                )
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
        finally:
            conn.close()
    return target_db


def lineage_resolve(
    session_id: str = "",
    *,
    scope_id: str = "",
    base_db_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:
    """Strictly read-only lookup in session_lineage.db; never creates files if lineage DB is absent."""
    sid = str(session_id or "").strip()
    sc_id = str(scope_id or "").strip()
    if not sid and not sc_id:
        return None
    bus_root = swarm_bus_root(base_db_path).resolve()
    lpath = lineage_db_path(bus_root)
    if not lpath.is_file():
        return None
    conn: sqlite3.Connection | None = None
    try:
        conn = _open_lineage_conn(lpath, readonly=True)
        row_s = None
        if sid:
            row_s = conn.execute(
                "SELECT root_owner_session, root_swarm_id, scope_id, db_relpath"
                " FROM session_routes WHERE session_id=? OR (tip_session_id!='' AND tip_session_id=?)"
                " ORDER BY updated_ts DESC LIMIT 1",
                (sid, sid),
            ).fetchone()
            if row_s is None:
                row_a = conn.execute(
                    "SELECT root_owner_session, root_swarm_id, root_swarm_id AS scope_id, db_relpath"
                    " FROM active_roots WHERE root_owner_session=? LIMIT 1",
                    (sid,),
                ).fetchone()
                row_s = row_a
        row_sc = None
        if sc_id:
            row_sc = conn.execute(
                "SELECT root_owner_session, root_swarm_id, scope_id, db_relpath FROM scope_routes WHERE scope_id=? LIMIT 1",
                (sc_id,),
            ).fetchone()
            if row_sc is None:
                row_sc = conn.execute(
                    "SELECT root_owner_session, root_swarm_id, root_swarm_id AS scope_id, db_relpath"
                    " FROM active_roots WHERE root_swarm_id=? ORDER BY updated_ts DESC LIMIT 1",
                    (sc_id,),
                ).fetchone()
        if sid and sc_id:
            if row_s is None or row_sc is None:
                return None
            if str(row_s["root_owner_session"]) != str(row_sc["root_owner_session"]):
                return None
            chosen = row_sc
        else:
            chosen = row_s if sid else row_sc
        if chosen is None:
            return None
        rel = str(chosen["db_relpath"])
        return {
            "root_owner_session": str(chosen["root_owner_session"]),
            "root_swarm_id": str(chosen["root_swarm_id"]),
            "scope_id": str(chosen["scope_id"]),
            "db_path": _resolve_lineage_relpath(bus_root, rel),
            "db_relpath": rel,
        }
    except (sqlite3.Error, OSError, ValueError):
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def lineage_mark_state(
    root_owner_session: str,
    state: str,
    *,
    root_swarm_id: str = "",
    base_db_path: str | os.PathLike[str] | None = None,
) -> None:
    """Update active_roots state cleanly if session_lineage.db exists; never creates files."""
    own = str(root_owner_session or "").strip()
    st = (state or "closed").strip().lower() or "closed"
    root_id = str(root_swarm_id or "").strip()
    if not own:
        return
    lpath = lineage_db_path(base_db_path)
    if not lpath.is_file():
        return
    now = _now()
    with _LINEAGE_LOCK:
        conn = _open_lineage_conn(lpath, readonly=False)
        try:
            _schema.ensure_lineage_schema(conn)
            _schema._begin_immediate(conn)
            try:
                if root_id:
                    conn.execute(
                        "UPDATE active_roots SET state=?, updated_ts=? WHERE root_owner_session=? AND root_swarm_id=?",
                        (st, now, own, root_id),
                    )
                else:
                    conn.execute(
                        "UPDATE active_roots SET state=?, updated_ts=? WHERE root_owner_session=?",
                        (st, now, own),
                    )
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
        finally:
            conn.close()


def lineage_update_root_state(
    scope_id: str,
    state: str,
    *,
    root_owner_session: str = "",
    base_db_path: str | os.PathLike[str] | None = None,
) -> None:
    """Update active_roots.state cleanly by root_swarm_id (and optional owner) if session_lineage.db exists."""
    sc_id = str(scope_id or "").strip()
    own = str(root_owner_session or "").strip()
    st = (state or "open").strip().lower() or "open"
    if not (sc_id or own):
        return
    lpath = lineage_db_path(base_db_path)
    if not lpath.is_file():
        return
    now = _now()
    with _LINEAGE_LOCK:
        conn = _open_lineage_conn(lpath, readonly=False)
        try:
            _schema.ensure_lineage_schema(conn)
            _schema._begin_immediate(conn)
            try:
                if own and sc_id:
                    conn.execute(
                        "UPDATE active_roots SET state=?, updated_ts=? WHERE root_owner_session=? AND root_swarm_id=?",
                        (st, now, own, sc_id),
                    )
                elif sc_id:
                    conn.execute(
                        "UPDATE active_roots SET state=?, updated_ts=? WHERE root_swarm_id=?",
                        (st, now, sc_id),
                    )
                else:
                    conn.execute(
                        "UPDATE active_roots SET state=?, updated_ts=? WHERE root_owner_session=?",
                        (st, now, own),
                    )
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
        finally:
            conn.close()


def lineage_active_roots(
    *,
    state: str = "open",
    base_db_path: str | os.PathLike[str] | None = None,
) -> list[dict[str, Any]]:
    """Read-only listing of root owner partitions matching state (default 'open'); never creates files."""
    bus_root = swarm_bus_root(base_db_path).resolve()
    lpath = lineage_db_path(bus_root)
    if not lpath.is_file():
        return []
    st = str(state or "").strip().lower()
    conn: sqlite3.Connection | None = None
    try:
        conn = _open_lineage_conn(lpath, readonly=True)
        rows = (
            conn.execute(
                "SELECT root_owner_session, root_swarm_id, db_relpath, state, updated_ts"
                " FROM active_roots WHERE state=? ORDER BY updated_ts DESC",
                (st,),
            ).fetchall()
            if st
            else conn.execute(
                "SELECT root_owner_session, root_swarm_id, db_relpath, state, updated_ts"
                " FROM active_roots ORDER BY updated_ts DESC"
            ).fetchall()
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            rel = str(r["db_relpath"])
            try:
                resolved = _resolve_lineage_relpath(bus_root, rel)
            except ValueError:
                continue
            out.append({
                "root_owner_session": str(r["root_owner_session"]),
                "root_swarm_id": str(r["root_swarm_id"]),
                "db_relpath": rel,
                "db_path": resolved,
                "state": str(r["state"]),
                "updated_ts": float(r["updated_ts"] or 0.0),
            })
        return out
    except (sqlite3.Error, OSError):
        return []
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def db_path_for_session(
    session_id: str,
    *,
    create_for_owner: bool = False,
    base_db_path: str | os.PathLike[str] | None = None,
    explicit_override: str | os.PathLike[str] | None = None,
) -> Path | None:
    """Resolve partitioned DB path for session_id (never creates files on cold read-only queries)."""
    if explicit_override is not None and str(os.fspath(explicit_override)).strip():
        return Path(os.fspath(explicit_override))
    sid = str(session_id or "").strip()
    if not sid:
        return None
    route = lineage_resolve(sid, base_db_path=base_db_path)
    if route is not None:
        return Path(route["db_path"])
    if create_for_owner:
        return db_path_for_owner(sid, base_db_path=base_db_path)
    return None


def _partition_context_for_conn(conn: sqlite3.Connection) -> tuple[Path, Path] | None:
    raw = _conn_db_path(conn)
    if not raw or raw in (":memory:", "file::memory:") or raw.startswith("file:"):
        return None
    try:
        p = Path(raw).resolve()
    except OSError:
        return None
    if p.name == "swarm.db" and p.parent.parent.name == "sessions":
        return p, p.parent.parent.parent / "swarm_bus.db"
    return None


def is_explicit_swarm_scope_row(scope_id: str, loop_spec_json: Any = "", root_swarm_id: str = "") -> bool:
    """Return True iff scope belongs to an explicit opt-in swarm (sw-/sw_ prefix or loop_spec opt_in=True)."""
    sc_id = str(scope_id or "").strip().lower()
    rt_id = str(root_swarm_id or "").strip().lower()
    if sc_id.startswith(("sw-", "sw_")) or rt_id.startswith(("sw-", "sw_")):
        return True
    if isinstance(loop_spec_json, dict):
        spec = loop_spec_json
    else:
        try:
            spec = json.loads(loop_spec_json) if isinstance(loop_spec_json, str) and loop_spec_json.strip() else {}
        except Exception:
            spec = {}
    return bool(isinstance(spec, dict) and spec.get("opt_in"))


def has_open_scopes(db_path: str | os.PathLike[str] | None = None, *, max_idle_s: float = 86400.0) -> bool:
    """Zero-write read-only check for active explicit opt-in open scopes; never creates DB files."""
    target = str(db_path or "").strip() or _default_db_path()
    if not target or target in (":memory:", "file::memory:") or not os.path.isfile(target):
        return False
    conn: sqlite3.Connection | None = None
    try:
        uri = Path(target).resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=2.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        rows = conn.execute(
            "SELECT scope_id, root_swarm_id, loop_spec_json, created_ts FROM scopes WHERE state='open' AND closed_ts IS NULL"
        ).fetchall()
        if not rows:
            return False
        now = _now()
        for r in rows:
            sc_id = str(r["scope_id"] or "")
            if not is_explicit_swarm_scope_row(sc_id, r["loop_spec_json"], str(r["root_swarm_id"] or "")):
                continue
            pw = conn.execute(
                "SELECT 1 FROM roster WHERE scope_id=? AND state!='retired' AND COALESCE(pending_wake, 0)=1 LIMIT 1",
                (sc_id,),
            ).fetchone()
            if pw is not None:
                return True
            if max_idle_s <= 0:
                return True
            last_act = float(r["created_ts"] or 0.0)
            for sql in (
                "SELECT COALESCE(MAX(ts), 0.0) AS t FROM messages WHERE scope_id=?",
                "SELECT COALESCE(MAX(MAX(COALESCE(last_seen_ts, 0.0), COALESCE(last_turn_end_ts, 0.0), COALESCE(started_ts, 0.0))), 0.0) AS t FROM roster WHERE scope_id=?",
                "SELECT COALESCE(MAX(MAX(COALESCE(started_ts, 0.0), COALESCE(ended_ts, 0.0))), 0.0) AS t FROM steps WHERE scope_id=?",
            ):
                row_t = conn.execute(sql, (sc_id,)).fetchone()
                if row_t is not None and row_t["t"] is not None:
                    last_act = max(last_act, float(row_t["t"]))
            if last_act >= now - float(max_idle_s):
                return True
        return False
    except (sqlite3.Error, OSError):
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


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
        conn = sqlite3.connect(ro_target, check_same_thread=False, timeout=15.0, uri=True)
        _configure_conn(conn, readonly=True)
        return conn
    if not target or target in (":memory:", "file::memory:") or ":memory:" in target:
        conn = sqlite3.connect(target, check_same_thread=False, timeout=15.0, uri=is_uri)
        _configure_conn(conn)
        migrate_v6_to_v7(conn)
        return conn
    key, pool = _pool_key(target), _pool_map()
    if pooled and (cached := pool.get(key)) is not None:
        try:
            _release_idle_snapshot(cached)
            cached.execute("PRAGMA busy_timeout=15000")
            cached.execute("SELECT 1 FROM scopes LIMIT 1").fetchone()
            pool.move_to_end(key)
            return cached
        except (sqlite3.ProgrammingError, sqlite3.OperationalError):
            pool.pop(key, None)
            try:
                cached.close()
            except Exception:
                pass
    if not is_uri:
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, check_same_thread=False, timeout=15.0, uri=is_uri)
    try:
        _configure_conn(conn)
        if key not in _INITIALIZED:
            with _INIT_LOCK:
                if key not in _INITIALIZED:
                    _initialize_db(conn)
                    _INITIALIZED.add(key)
        else:
            try:
                tbl_set = {str(r[0]) for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                    " AND name IN ('scopes', 'swarms', 'facts', 'artifact_annotations', 'reviews', 'campaigns', 'epochs', 'backlog_items', 'events', 'merge_queue', 'pending_external_actions', 'audit_chain', 'claim_history', 'worktrees')"
                ).fetchall()}
                if ("scopes" not in tbl_set or "swarms" in tbl_set
                    or "facts" not in tbl_set or "artifact_annotations" not in tbl_set or "reviews" not in tbl_set
                    or "campaigns" not in tbl_set or "epochs" not in tbl_set or "backlog_items" not in tbl_set or "events" not in tbl_set
                    or "merge_queue" not in tbl_set or "pending_external_actions" not in tbl_set or "audit_chain" not in tbl_set
                    or "claim_history" not in tbl_set or "worktrees" not in tbl_set
                    or int(conn.execute("PRAGMA user_version").fetchone()[0]) != _schema.SCHEMA_VERSION
                    or "owner_pid" not in _schema._cols(conn, "roster")
                    or "boot_epoch_id" not in _schema._cols(conn, "roster")
                    or "orphaned" not in _schema._cols(conn, "roster")
                    or "board_seq" not in _schema._cols(conn, "messages")
                    or "attachments_json" not in _schema._cols(conn, "messages")
                    or "wake_exempt" not in _schema._cols(conn, "messages")
                    or "version" not in _schema._cols(conn, "artifacts")
                    or "race_group" not in _schema._cols(conn, "steps")
                    or "edges_json" not in _schema._cols(conn, "steps")
                    or "subscribe_facts_json" not in _schema._cols(conn, "steps")
                    or "author_model_family" not in _schema._cols(conn, "steps")
                    or "orphaned" not in _schema._cols(conn, "steps")
                    or "wave_num" not in _schema._cols(conn, "steps")
                    or "watchdog_state_json" not in _schema._cols(conn, "scopes")
                    or "watchdog_muted" not in _schema._cols(conn, "scopes")
                    or "domain_profile" not in _schema._cols(conn, "scopes")
                    or "budget_json" not in _schema._cols(conn, "scopes")
                    or "domain_pack" not in _schema._cols(conn, "scopes")
                    or "oracle_manifest_json" not in _schema._cols(conn, "scopes")
                    or "paused_pods_json" not in _schema._cols(conn, "scopes")):
                    raise sqlite3.OperationalError("re-migrate needed")
            except sqlite3.OperationalError:
                with _INIT_LOCK:
                    _initialize_db(conn)
                    _INITIALIZED.add(key)
    except Exception:
        conn.close()
        raise
    if pooled:
        pool[key] = conn
        pool.move_to_end(key)
        while len(pool) > _POOL_MAX_PER_THREAD:
            _evk, evict_conn = pool.popitem(last=False)
            try:
                evict_conn.close()
            except Exception:
                pass
    return conn

def close_pooled(path: str | os.PathLike[str] | None = None) -> None:
    """Close thread-local pooled connection(s)."""
    pool = _pool_map()
    for key in (list(pool.keys()) if path is None else [_pool_key(path)]):
        conn = pool.pop(key, None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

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

def _run_immediate(conn: sqlite3.Connection, fn: Any, attempts: int = _TX_ATTEMPTS) -> Any:
    cid = id(conn)
    tx_key = (cid, threading.get_ident())
    with _TX_LOCK:
        conn_lock = _TX_CONN_LOCKS.get(cid)
        if conn_lock is None:
            if len(_TX_CONN_LOCKS) > 512:
                _TX_CONN_LOCKS.clear()
            conn_lock = threading.RLock()
            _TX_CONN_LOCKS[cid] = conn_lock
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
                        if ("locked" in msg or "busy" in msg) and try_i + 1 < max_tries:
                            last_exc = exc
                            _backoff_sleep(try_i, base_s=0.01, cap_s=0.5)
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
    return {
        "children_max": CHILDREN_MAX,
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
    return _RETENTION_DAYS if _RETENTION_DAYS is not None else 30

# ── Scopes ───────────────────────────────────────────────────────────────────
def scope_get(conn: sqlite3.Connection, scope_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
    return dict(row) if row else None

def _norm_domain_profile(raw: Any) -> str:
    txt = str(raw or "auto").strip().lower()
    return txt if txt in _DOMAIN_PROFILES else "auto"

def _scope_root_owner(conn: sqlite3.Connection, scope_id: str, fallback: str = "") -> str:
    sc = scope_get(conn, scope_id) if scope_id else None
    if sc is None:
        return str(fallback or "").strip()
    root_id = str(sc.get("root_swarm_id") or scope_id).strip()
    if root_id and root_id != scope_id:
        root_sc = scope_get(conn, root_id)
        if root_sc is not None and str(root_sc.get("owner_session") or "").strip():
            return str(root_sc["owner_session"]).strip()
    return str(sc.get("owner_session") or fallback or "").strip()

def _publish_scope_event(
    conn: sqlite3.Connection,
    event_type: str,
    *,
    scope_id: str,
    root_swarm_id: str = "",
    session_id: str = "",
    payload: dict[str, Any] | None = None,
    root_owner_session: str = "",
) -> None:
    try:
        r_id = str(root_swarm_id or scope_id or "")
        own = str(root_owner_session or "").strip() or _scope_root_owner(conn, scope_id) or _scope_root_owner(conn, r_id)
        data = dict(payload or {})
        data.setdefault("root_owner_session", own)
        EVENT_HUB.publish(
            event_type,
            root_swarm_id=r_id,
            scope_id=scope_id,
            session_id=session_id,
            payload=data,
        )
    except Exception:
        pass

def _partition_sync_scope(conn: sqlite3.Connection, scope: dict[str, Any], *, state: str = "open") -> None:
    pctx = _partition_context_for_conn(conn)
    if pctx is None:
        return
    part_db, base_db = pctx
    sc_id = str(scope.get("scope_id") or "").strip()
    root_id = str(scope.get("root_swarm_id") or sc_id).strip()
    own = str(scope.get("owner_session") or "").strip()
    root_own = _scope_root_owner(conn, sc_id, own)
    if not (root_own and root_id and sc_id):
        return
    try:
        lineage_register(root_own, root_own, root_id, root_id, state=state, db_path=part_db, base_db_path=base_db)
        if sc_id != root_id or (own and own != root_own):
            lineage_register(own or root_own, root_own, root_id, sc_id, state=state, db_path=part_db, base_db_path=base_db)
    except Exception:
        pass

def _partition_sync_member(conn: sqlite3.Connection, scope_id: str, member: dict[str, Any] | None) -> None:
    if not member:
        return
    pctx = _partition_context_for_conn(conn)
    if pctx is None:
        return
    part_db, base_db = pctx
    sc = scope_get(conn, scope_id)
    if sc is None:
        return
    root_id = str(sc.get("root_swarm_id") or scope_id).strip()
    root_own = _scope_root_owner(conn, scope_id)
    if not (root_own and root_id):
        return
    cs = str(member.get("child_session") or "").strip()
    tip = str(member.get("tip_session_id") or "").strip()
    sub_id = str(member.get("subagent_id") or "").strip()
    try:
        if cs:
            lineage_register(cs, root_own, root_id, scope_id, tip_session_id=tip, state="open", db_path=part_db, base_db_path=base_db)
        if sub_id and sub_id not in (cs, tip):
            lineage_register(sub_id, root_own, root_id, scope_id, tip_session_id=tip, state="open", db_path=part_db, base_db_path=base_db)
    except Exception:
        pass

def _partition_sync_close(conn: sqlite3.Connection, scope_id: str, root_swarm_id: str, root_owner: str) -> None:
    pctx = _partition_context_for_conn(conn)
    if pctx is None:
        return
    _, base_db = pctx
    own = (root_owner or "").strip() or _scope_root_owner(conn, scope_id)
    if not own:
        return
    has_open = conn.execute(
        "SELECT 1 FROM scopes WHERE depth=0 AND parent_scope_id IS NULL AND state='open' AND closed_ts IS NULL LIMIT 1"
    ).fetchone() is not None
    if not has_open:
        try:
            lineage_mark_state(own, "closed", root_swarm_id=root_swarm_id, base_db_path=base_db)
        except Exception:
            pass

def scope_open(conn: sqlite3.Connection, *, root_swarm_id: str, parent_scope_id: str | None = None,
               parent_step_id: int | None = None, owner_session: str = "", tier: str = "B",
               vision_anchor: Any = None, plan_json: Any = None, loop_spec: Any = None,
               max_members: int = 0, scope_id: str = "", scope_path: str = "",
               domain_profile: str = "auto") -> dict[str, Any]:
    root_id = (root_swarm_id or scope_id or "").strip()
    if not root_id:
        raise ValueError("root_swarm_id is required")
    clean_owner = (owner_session or "").strip()
    if not clean_owner or clean_owner.lower() in _PLACEHOLDER_OWNERS:
        raise ValueError("owner_session is required")
    parent_id = (parent_scope_id or "").strip() or None
    dom = _norm_domain_profile(domain_profile)
    def _op() -> dict[str, Any]:
        if parent_id:
            parent = scope_get(conn, parent_id)
            if parent is None:
                raise ValueError(f"parent scope {parent_id!r} does not exist")
            sid = (scope_id or "").strip() or f"{root_id}:{uuid.uuid4().hex[:8]}"
            # Ancestor DAG cycle detection (always active even when DEPTH_LIMIT == 0 / unlimited)
            visited: set[str] = {sid}
            walk_pid: str | None = parent_id
            while walk_pid:
                if walk_pid in visited:
                    raise ValueError(f"scope ancestor cycle detected involving {walk_pid!r}")
                visited.add(walk_pid)
                anc = scope_get(conn, walk_pid)
                if anc is None:
                    break
                walk_pid = (str(anc.get("parent_scope_id") or "").strip()) or None
            depth = int(parent["depth"] or 0) + 1
            if DEPTH_LIMIT > 0 and depth >= DEPTH_LIMIT:
                raise ValueError(f"scope depth {depth} reaches DEPTH_LIMIT={DEPTH_LIMIT}")
            spath = scope_path or f"{str(parent['scope_path']).rstrip('/')}/{sid}"
        else:
            sid, depth, spath = (scope_id or "").strip() or root_id, 0, scope_path or "/"
        conn.execute(
            "INSERT OR IGNORE INTO scopes(scope_id, root_swarm_id, parent_scope_id, parent_step_id, scope_path, depth, owner_session,"
            " tier, vision_anchor_json, plan_json, loop_spec_json, max_members, state, created_ts, domain_profile) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)",
            (sid, root_id, parent_id, int(parent_step_id) if parent_step_id is not None else None, spath, depth,
             clean_owner, (tier or "B").strip().upper()[:4], _to_json(vision_anchor, "{}"),
             _to_json(plan_json, "{}"), _to_json(loop_spec, "{}"), max(0, int(max_members or 0)), _now(), dom),
        )
        conn.execute("INSERT OR IGNORE INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, ?, '*', 0)", (sid, clean_owner))
        out = scope_get(conn, sid)
        assert out is not None
        return out
    res = _run_immediate(conn, _op)
    if not res.get("ok", True):
        return res
    _partition_sync_scope(conn, res, state="open")
    root_own = _scope_root_owner(conn, str(res["scope_id"]), clean_owner)
    _publish_scope_event(
        conn,
        "scope.opened",
        root_swarm_id=str(res.get("root_swarm_id") or res["scope_id"]),
        scope_id=str(res["scope_id"]),
        root_owner_session=root_own,
        payload={
            "scope_id": str(res["scope_id"]),
            "depth": int(res.get("depth") or 0),
            "owner_session": str(res.get("owner_session") or clean_owner),
            "root_owner_session": root_own,
        },
    )
    return res

def scope_get_or_open_root(
    conn: sqlite3.Connection,
    *,
    owner_session: str,
    root_swarm_id: str = "",
    tier: str = "B",
    vision_anchor: Any = None,
    plan_json: Any = None,
    loop_spec: Any = None,
    max_members: int = 0,
    domain_profile: str = "auto",
) -> tuple[dict[str, Any], bool]:
    """Atomically reuse an open explicit depth=0 root scope for owner_session or open one under BEGIN IMMEDIATE."""
    own = (owner_session or "").strip()
    if not own or own.lower() in _PLACEHOLDER_OWNERS:
        raise ValueError("owner_session is required")
    dom = _norm_domain_profile(domain_profile)

    def _op() -> tuple[dict[str, Any], bool]:
        rows = conn.execute(
            "SELECT * FROM scopes WHERE depth=0 AND parent_scope_id IS NULL AND state='open'"
            " AND closed_ts IS NULL AND owner_session=? ORDER BY created_ts DESC",
            (own,),
        ).fetchall()
        for r in rows:
            if is_explicit_swarm_scope_row(str(r["scope_id"]), str(r["loop_spec_json"] or ""), str(r["root_swarm_id"] or "")):
                return dict(r), False
        rid = (root_swarm_id or "").strip() or f"sw-{uuid.uuid4().hex[:10]}"
        conn.execute(
            "INSERT OR IGNORE INTO scopes(scope_id, root_swarm_id, parent_scope_id, parent_step_id, scope_path, depth, owner_session,"
            " tier, vision_anchor_json, plan_json, loop_spec_json, max_members, state, created_ts, domain_profile) VALUES(?, ?, NULL, NULL, '/', 0, ?, ?, ?, ?, ?, ?, 'open', ?, ?)",
            (rid, rid, own, (tier or "B").strip().upper()[:4], _to_json(vision_anchor, "{}"),
             _to_json(plan_json, "{}"), _to_json(loop_spec, "{}"), max(0, int(max_members or 0)), _now(), dom),
        )
        conn.execute("INSERT OR IGNORE INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, ?, '*', 0)", (rid, own))
        out = scope_get(conn, rid)
        assert out is not None
        return out, True

    res, created = _run_immediate(conn, _op)
    _partition_sync_scope(conn, res, state="open")
    if created:
        _publish_scope_event(
            conn,
            "scope.opened",
            root_swarm_id=str(res.get("root_swarm_id") or res["scope_id"]),
            scope_id=str(res["scope_id"]),
            root_owner_session=own,
            payload={
                "scope_id": str(res["scope_id"]),
                "depth": 0,
                "owner_session": own,
                "root_owner_session": own,
            },
        )
    return res, created

def scope_watchdog_state_get(conn: sqlite3.Connection, scope_id: str) -> dict[str, Any]:
    """Return persistent watchdog state JSON dict for scope_id (plus muted flag when set)."""
    if not scope_id:
        return {}
    row = conn.execute("SELECT watchdog_state_json, watchdog_muted FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
    if row is None:
        return {}
    state = _parse_meta(row["watchdog_state_json"])
    if int(row["watchdog_muted"] or 0):
        state.setdefault("muted", True)
    return state

def scope_watchdog_state_set(conn: sqlite3.Connection, scope_id: str, state: dict[str, Any]) -> None:
    """Persist watchdog state JSON dict atomically under BEGIN IMMEDIATE."""
    if not scope_id:
        return
    payload = json.dumps(state if isinstance(state, dict) else {}, ensure_ascii=False)
    _run_immediate(conn, lambda: conn.execute("UPDATE scopes SET watchdog_state_json=? WHERE scope_id=?", (payload, scope_id)))

def scope_set_watchdog_muted(conn: sqlite3.Connection, scope_id: str, muted: bool = True) -> None:
    """Persistently mute/unmute watchdog nudges for scope_id and resolve pending [Watchdog Pause] rows when muted."""
    if not scope_id:
        return
    flag = 1 if muted else 0
    def _op() -> None:
        conn.execute("UPDATE scopes SET watchdog_muted=? WHERE scope_id=?", (flag, scope_id))
        if muted:
            conn.execute(
                "UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN 'watchdog_muted' ELSE resolved_by END"
                " WHERE scope_id=? AND kind='need_decision' AND resolved_ts IS NULL AND body LIKE '[Watchdog Pause]%'",
                (_now(), scope_id),
            )
    _run_immediate(conn, _op)

def scope_of_session(conn: sqlite3.Connection, session_id: str, include_idle: bool = True, *, prefer_owned: bool = False) -> str | None:
    if not session_id:
        return None
    states = tuple(LIVE_STATES) if include_idle else (STATE_ACTIVE,)
    def _owned() -> str | None:
        r = conn.execute(
            "SELECT scope_id FROM scopes WHERE owner_session=? AND state='open' AND closed_ts IS NULL"
            " ORDER BY depth DESC, created_ts DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        return str(r["scope_id"]) if r else None
    def _member() -> str | None:
        r = conn.execute(
            f"SELECT r.scope_id FROM roster r JOIN scopes s ON r.scope_id=s.scope_id"
            f" WHERE (r.child_session=? OR (r.tip_session_id!='' AND r.tip_session_id=?))"
            f" AND r.state IN ({','.join('?' * len(states))})"
            f" AND s.state='open' AND s.closed_ts IS NULL ORDER BY r.started_ts DESC LIMIT 1",
            (session_id, session_id, *states),
        ).fetchone()
        return str(r["scope_id"]) if r else None
    return (_owned() or _member()) if prefer_owned else (_member() or _owned())


def is_session_authorized_for_scope(conn: sqlite3.Connection, scope_id: str, session_id: str) -> bool:
    """Canonical auth check: owner, active/dormant/historical member, or ancestor/root supervisor for scope_id."""
    sess = str(session_id or "").strip()
    sc_id = str(scope_id or "").strip()
    if not sess or not sc_id or conn is None:
        return False
    sc = scope_get(conn, sc_id)
    if sc is None:
        return False
    aliases: set[str] = {sess}

    def _collect_aliases(scope_ids: tuple[str, ...]) -> None:
        clean_sids = tuple(x for x in scope_ids if x)
        if not clean_sids:
            return
        ph = ",".join("?" * len(clean_sids))
        for r in conn.execute(
            f"SELECT child_session, tip_session_id, subagent_id FROM roster"
            f" WHERE scope_id IN ({ph}) AND (child_session=? OR tip_session_id=? OR COALESCE(subagent_id, '')=?)",
            (*clean_sids, sess, sess, sess),
        ).fetchall():
            for col in ("child_session", "tip_session_id", "subagent_id"):
                val = str(r[col] or "").strip()
                if val:
                    aliases.add(val)

    root_id = str(sc.get("root_swarm_id") or "").strip()
    _collect_aliases((sc_id, root_id) if root_id and root_id != sc_id else (sc_id,))

    # Include compacted tip->root alias from partition/central lineage when DB is file-backed.
    try:
        db_row = conn.execute("PRAGMA database_list").fetchone()
        db_file = str(db_row[2] if db_row is not None and len(db_row) > 2 else "").strip()
        if db_file:
            route = lineage_resolve(session_id=sess, scope_id=sc_id)
            if isinstance(route, dict):
                for key in ("child_session", "tip_session_id", "session_id"):
                    val = str(route.get(key) or "").strip()
                    if val:
                        aliases.add(val)
                if root_id and str(route.get("root_swarm_id") or "").strip() == root_id:
                    r_own = str(route.get("root_owner_session") or "").strip()
                    if r_own and r_own in aliases:
                        return True
                    if str(route.get("scope_id") or "").strip() == sc_id:
                        return True
    except Exception:
        pass

    def _scope_meta_matches(check_sc: dict[str, Any]) -> bool:
        own = str(check_sc.get("owner_session") or "").strip()
        if own and own in aliases:
            return True
        lp = _parse_meta(check_sc.get("loop_spec_json"))
        for key in ("parent_session", "root_parent_session_id"):
            val = str(lp.get(key) or "").strip()
            if val and val in aliases:
                return True
        return False

    def _roster_matches(check_sc: dict[str, Any], *, ancestor_only_supervisor: bool) -> bool:
        cid = str(check_sc.get("scope_id") or "").strip()
        if not cid:
            return False
        own = str(check_sc.get("owner_session") or "").strip()
        al_tuple = tuple(aliases)
        ph = ",".join("?" * len(al_tuple))
        if not ancestor_only_supervisor:
            return (
                conn.execute(
                    f"SELECT 1 FROM roster WHERE scope_id=? AND ("
                    f"child_session IN ({ph}) OR tip_session_id IN ({ph}) OR COALESCE(subagent_id, '') IN ({ph})"
                    f" OR parent_session IN ({ph}) OR root_parent_session_id IN ({ph})) LIMIT 1",
                    (cid, *al_tuple, *al_tuple, *al_tuple, *al_tuple, *al_tuple),
                ).fetchone()
                is not None
            )
        if (
            conn.execute(
                f"SELECT 1 FROM roster WHERE scope_id=? AND (parent_session IN ({ph}) OR root_parent_session_id IN ({ph})) LIMIT 1",
                (cid, *al_tuple, *al_tuple),
            ).fetchone()
            is not None
        ):
            return True
        rows = conn.execute(
            f"SELECT child_session, role_profile, state FROM roster WHERE scope_id=? AND state!=?"
            f" AND (child_session IN ({ph}) OR tip_session_id IN ({ph}) OR COALESCE(subagent_id, '') IN ({ph}))",
            (cid, STATE_RETIRED, *al_tuple, *al_tuple, *al_tuple),
        ).fetchall()
        for r in rows:
            if own and str(r["child_session"] or "").strip() == own:
                return True
            rp = str(r["role_profile"] or "").strip().lower()
            if rp and _policies.resolve_role_profile(rp).can_manage:
                return True
        return False

    if _scope_meta_matches(sc) or _roster_matches(sc, ancestor_only_supervisor=False):
        return True

    seen = {sc_id}
    p_id = str(sc.get("parent_scope_id") or "").strip()
    while p_id and p_id not in seen and len(seen) <= 32:
        seen.add(p_id)
        anc = scope_get(conn, p_id)
        if anc is None:
            break
        if _scope_meta_matches(anc) or _roster_matches(anc, ancestor_only_supervisor=True):
            return True
        p_id = str(anc.get("parent_scope_id") or "").strip()

    if root_id and root_id not in seen:
        root_sc = scope_get(conn, root_id)
        if root_sc is not None and (_scope_meta_matches(root_sc) or _roster_matches(root_sc, ancestor_only_supervisor=True)):
            return True
    return False

def _compile_scope_digest(scope: dict[str, Any], steps: list[dict[str, Any]], summary: str, verified: bool) -> str:
    work_steps = [
        s for s in steps
        if str(s.get("role_profile") or "").strip().lower() != "coordinator"
        and str(s.get("name") or "").strip().lower() != "coordinator"
    ] or list(steps)
    done_n = sum(1 for s in work_steps if s["status"] == "done")
    fail_n = sum(1 for s in work_steps if s["status"] in ("failed", "blocked"))
    skip_n = sum(1 for s in work_steps if s["status"] == "skipped")
    denom = max(done_n, len(work_steps) - skip_n) if skip_n < len(work_steps) else len(work_steps)
    head = f"Completed {done_n}/{denom} tasks ({'verified' if verified else 'unverified'})"
    head += (f", {fail_n} incomplete" if fail_n else "") + (f", {skip_n} skipped" if skip_n else "")
    parts = [head] + ([summary.strip()] if summary.strip() else [])
    for s in work_steps:
        if len("\n".join(parts)) >= SCOPE_DIGEST_MAX_CHARS:
            break
        parts.append(f"- {s.get('name') or s['step_id']} ({s['status']})")
    text = "\n".join(parts)
    return text if len(text) <= SCOPE_DIGEST_MAX_CHARS else (text[: SCOPE_DIGEST_MAX_CHARS - 3].rstrip() + "...")

def _scope_descendants_bottom_up(conn: sqlite3.Connection, scope_id: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen = {scope_id}
    def _walk(pid: str) -> None:
        children = conn.execute(
            "SELECT * FROM scopes WHERE parent_scope_id=? ORDER BY created_ts ASC",
            (pid,),
        ).fetchall()
        for ch in children:
            cid = str(ch["scope_id"])
            if cid in seen:
                continue
            seen.add(cid)
            _walk(cid)
            out.append(dict(ch))
    _walk(scope_id)
    return out


_ACTIVE_CLOSING_LOCK = threading.Lock()
_ACTIVE_CLOSING_MARKS: dict[tuple[str, str], float] = {}
_ACTIVE_CLOSING_TTL_S = 15.0

def _closing_mark_key(conn: sqlite3.Connection, scope_id: str) -> tuple[str, str]:
    db_id = f"mem:{id(conn)}"
    try:
        for _seq, name, filename in conn.execute("PRAGMA database_list").fetchall():
            if str(name) == "main":
                fpath = str(filename or "").strip()
                db_id = os.path.normcase(os.path.abspath(fpath)) if fpath else db_id
                break
    except Exception:
        pass
    return (db_id, str(scope_id))

def _is_closing_mark_active(conn: sqlite3.Connection, scope_id: str) -> bool:
    key = _closing_mark_key(conn, scope_id)
    now_m = time.monotonic()
    with _ACTIVE_CLOSING_LOCK:
        for stale_k in [k for k, ts in _ACTIVE_CLOSING_MARKS.items() if (now_m - ts) >= _ACTIVE_CLOSING_TTL_S]:
            _ACTIVE_CLOSING_MARKS.pop(stale_k, None)
        ts = _ACTIVE_CLOSING_MARKS.get(key)
        return ts is not None and (now_m - ts) < _ACTIVE_CLOSING_TTL_S

def _set_closing_mark(conn: sqlite3.Connection, scope_id: str, active: bool) -> None:
    key = _closing_mark_key(conn, scope_id)
    with _ACTIVE_CLOSING_LOCK:
        if active:
            if len(_ACTIVE_CLOSING_MARKS) > 512:
                now_m = time.monotonic()
                for stale_k in [k for k, ts in _ACTIVE_CLOSING_MARKS.items() if (now_m - ts) >= _ACTIVE_CLOSING_TTL_S]:
                    _ACTIVE_CLOSING_MARKS.pop(stale_k, None)
            _ACTIVE_CLOSING_MARKS[key] = time.monotonic()
        else:
            _ACTIVE_CLOSING_MARKS.pop(key, None)


def scope_mark_closing(conn: sqlite3.Connection, scope_id: str, *, force: bool = False) -> dict[str, Any]:
    """Phase 1 of two-phase close: evaluate readiness and CAS state='open' -> 'closing'."""
    marked: list[str] = []
    def _op() -> dict[str, Any]:
        scope = scope_get(conn, scope_id)
        if scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        if scope.get("closed_ts") or scope.get("state") == "closed":
            return {"ok": True, "already": True, "closed": True, "closing": False, "scope_id": scope_id, "descendants": []}
        cur_state = str(scope.get("state") or "open")
        if cur_state == "closing" and _is_closing_mark_active(conn, scope_id):
            return {"ok": False, "already": False, "closed": False, "closing": False, "scope_id": scope_id, "error": "scope is already closing"}
        descendants = _scope_descendants_bottom_up(conn, scope_id)
        open_desc = [d for d in descendants if d.get("state") != "closed" and not d.get("closed_ts")]
        direct_open = [str(d["scope_id"]) for d in open_desc if str(d.get("parent_scope_id") or "") == scope_id]
        steps = step_list(conn, scope_id)
        open_steps, unverified = [], []
        for st in steps:
            status = st["status"] or "pending"
            if status == "skipped":
                continue
            ev = gate_eval(conn, scope_id, int(st["step_id"]))
            if status in STEP_OPEN or status in ("failed", "blocked"):
                open_steps.append({"step_id": int(st["step_id"]), "name": st["name"], "status": status, "gate_ok": ev["ok"], "reason": ev.get("reason", "")})
            elif status == "done" and not ev["ok"]:
                unverified.append({"step_id": int(st["step_id"]), "name": st["name"], "reason": ev.get("reason", "")})
        if cur_state == "closing" and not force:
            has_live_workers = conn.execute(
                "SELECT 1 FROM roster WHERE scope_id=? AND state IN ('active', 'spawning') LIMIT 1",
                (scope_id,),
            ).fetchone() is not None
            if has_live_workers:
                return {"ok": False, "already": False, "closed": False, "closing": False, "scope_id": scope_id, "error": "scope is already closing"}
        if not force and (direct_open or open_steps or unverified):
            return {
                "ok": False, "closed": False, "closing": False, "scope_id": scope_id,
                "open_children": direct_open, "open": open_steps, "unverified": unverified,
                "error": "scope has open child scopes" if direct_open else "scope has non-terminal or unverified steps",
            }
        pre_verified = (not open_desc and not open_steps and not unverified)
        if cur_state == "open":
            if conn.execute("UPDATE scopes SET state='closing' WHERE scope_id=? AND state='open'", (scope_id,)).rowcount != 1:
                return {"ok": False, "already": False, "closed": False, "closing": False, "scope_id": scope_id, "error": "scope is already closing"}
        elif cur_state != "closing":
            return {"ok": False, "already": False, "closed": False, "closing": False, "scope_id": scope_id, "error": "scope is already closing"}
        for d in open_desc:
            conn.execute("UPDATE scopes SET state='closing' WHERE scope_id=? AND state='open'", (str(d["scope_id"]),))
        _set_closing_mark(conn, scope_id, True)
        marked.append(scope_id)
        return {
            "ok": True, "already": False, "closed": False, "closing": True, "scope_id": scope_id,
            "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
            "pre_force_verified": pre_verified, "descendants": [str(d["scope_id"]) for d in open_desc],
        }
    try:
        res = _run_immediate(conn, _op)
    except Exception:
        for mid in marked:
            _set_closing_mark(conn, mid, False)
        raise
    if res.get("closing"):
        _publish_scope_event(
            conn,
            "scope.closing",
            root_swarm_id=str(res.get("root_swarm_id") or scope_id),
            scope_id=scope_id,
            payload={"scope_id": scope_id, "descendants": res.get("descendants") or []},
        )
    return res


def scope_reopen_from_closing(conn: sqlite3.Connection, scope_id: str, *, descendants: list[str] | None = None) -> bool:
    """Roll back state='closing' scopes back to 'open' if a two-phase close aborts."""
    if not scope_id:
        return False
    cleared_ids: list[str] = []
    def _op() -> bool:
        desc_ids = [str(d["scope_id"]) for d in _scope_descendants_bottom_up(conn, scope_id)]
        targets = list(dict.fromkeys([scope_id, *(descendants or ()), *desc_ids]))
        cleared_ids.extend(targets)
        reopened = 0
        for tid in targets:
            reopened += int(conn.execute("UPDATE scopes SET state='open' WHERE scope_id=? AND state='closing' AND closed_ts IS NULL", (tid,)).rowcount or 0)
        return reopened > 0
    ok = bool(_run_immediate(conn, _op))
    for tid in cleared_ids:
        _set_closing_mark(conn, tid, False)
    if ok:
        sc = scope_get(conn, scope_id)
        _publish_scope_event(
            conn,
            "scope.reopened",
            root_swarm_id=str(sc.get("root_swarm_id") or scope_id) if sc else scope_id,
            scope_id=scope_id,
            payload={"scope_id": scope_id},
        )
    return ok


def _scope_member_sessions(conn: sqlite3.Connection, scope_ids: list[str]) -> list[str]:
    if not scope_ids:
        return []
    ph = ",".join("?" * len(scope_ids))
    out: list[str] = []
    seen: set[str] = set()
    for r in conn.execute(f"SELECT child_session, tip_session_id FROM roster WHERE scope_id IN ({ph})", tuple(scope_ids)).fetchall():
        for val in (r["child_session"], r["tip_session_id"]):
            s = str(val or "").strip()
            if s and s not in seen:
                seen.add(s)
                out.append(s)
    return out


def scope_close(
    conn: sqlite3.Connection,
    scope_id: str,
    closed_by: str = "",
    *,
    summary: str = "",
    force: bool = False,
    digest_summary: str = "",
    pre_force_verified: bool | None = None,
) -> dict[str, Any]:
    """Finalize scope close (open/closing -> closed): check gates, skip forced non-done steps, retire roster, clear claims, mute watchdog, resolve escalations."""
    def _op() -> dict[str, Any]:
        scope = scope_get(conn, scope_id)
        if scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        if scope["closed_ts"] or scope.get("state") == "closed":
            local_sess = _scope_member_sessions(conn, [scope_id])
            conn.execute("UPDATE scopes SET watchdog_muted=1 WHERE scope_id=? AND COALESCE(watchdog_muted, 0)=0", (scope_id,))
            return {"ok": True, "closed": True, "already": True, "scope_id": scope_id,
                    "scope_ids": [scope_id], "session_ids": local_sess,
                    "closed_ts": float(scope["closed_ts"] or 0.0), "closed_by": scope["closed_by"] or "", "summary": scope["summary"] or ""}
        child_scope_ids: list[str] = []
        child_session_ids: list[str] = []
        open_children = [str(r["scope_id"]) for r in conn.execute(
            "SELECT scope_id FROM scopes WHERE parent_scope_id=? AND state!='closed' AND closed_ts IS NULL ORDER BY created_ts ASC", (scope_id,),
        ).fetchall()]
        if open_children:
            if not force:
                return {"ok": False, "closed": False, "scope_id": scope_id, "open_children": open_children, "error": "scope has open child scopes"}
            for cid in open_children:
                cres = scope_close(conn, cid, closed_by, force=True)
                child_scope_ids.extend(cres.get("scope_ids") or [cid])
                child_session_ids.extend(cres.get("session_ids") or [])
        steps = step_list(conn, scope_id)
        open_steps, unverified = [], []
        for st in steps:
            status = st["status"] or "pending"
            if status == "skipped":
                continue
            ev = gate_eval(conn, scope_id, int(st["step_id"]))
            if status in STEP_OPEN or status in ("failed", "blocked"):
                open_steps.append({"step_id": int(st["step_id"]), "name": st["name"], "status": status, "gate_ok": ev["ok"], "reason": ev.get("reason", "")})
            elif status == "done" and not ev["ok"]:
                unverified.append({"step_id": int(st["step_id"]), "name": st["name"], "reason": ev.get("reason", "")})
        if not force and (open_steps or unverified):
            return {"ok": False, "closed": False, "scope_id": scope_id, "open": open_steps, "unverified": unverified, "error": "scope has non-terminal or unverified steps"}
        verified = bool(pre_force_verified) if pre_force_verified is not None else (not open_steps and not unverified)
        eff_closed_by = closed_by or ""
        if force and not scope.get("parent_scope_id"):
            vsum = scope_verification_summary(conn, scope_id)
            qa_missing = bool(vsum.get("has_writer_steps")) and not (
                vsum.get("has_judge_pass") or vsum.get("has_converged_review")
            )
            if qa_missing or bool(unverified):
                verified = False
                if eff_closed_by.strip().lower() != "cancelled":
                    eff_closed_by = "forced"
        now, resolver = _now(), (eff_closed_by or "scope_closed")
        if force:
            conn.execute("UPDATE steps SET status='skipped', ended_ts=COALESCE(ended_ts, ?) WHERE scope_id=? AND status IN ('pending', 'waiting', 'active', 'failed', 'blocked')", (now, scope_id))
            steps = step_list(conn, scope_id)
        sum_arg = (summary or digest_summary or "").strip()
        digest = _compile_scope_digest(scope, steps, sum_arg or scope.get("summary") or "", verified)
        final_summary = sum_arg or digest
        for st in steps:
            if st.get("escalation_json"):
                esc = _parse_meta(st["escalation_json"])
                if esc.get("state") == "open" and (force or str(esc.get("audience") or "").lower() != "human"):
                    esc.update({"state": "resolved", "resolved_by": resolver, "resolved_ts": now, "updated_ts": now})
                    conn.execute("UPDATE steps SET escalation_json=? WHERE scope_id=? AND step_id=?", (json.dumps(esc, ensure_ascii=False), scope_id, int(st["step_id"])))
        if force:
            conn.execute("UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN 'scope_closed' ELSE resolved_by END"
                         " WHERE scope_id=? AND kind='need_decision' AND resolved_ts IS NULL", (now, scope_id))
        else:
            conn.execute("UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN 'scope_closed' ELSE resolved_by END"
                         " WHERE scope_id=? AND kind='need_decision' AND resolved_ts IS NULL AND (COALESCE(lower(audience), '')!='human' OR body LIKE '[Watchdog Pause]%')", (now, scope_id))
        local_sess = _scope_member_sessions(conn, [scope_id])
        close_roster_state = STATE_RETIRED if eff_closed_by.strip().lower() == "cancelled" else STATE_DORMANT
        conn.execute(
            "UPDATE roster SET state=?, pending_wake=0, stopped_ts=?, last_seen_ts=? WHERE scope_id=? AND state!='retired'",
            (close_roster_state, now, now, scope_id),
        )
        rel_rows = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=?", (scope_id,)).fetchall()
        conn.execute("DELETE FROM claims WHERE scope_id=?", (scope_id,))
        for rr in rel_rows:
            _log_claim_history(conn, scope_id, str(rr["item"]), holder_session=str(rr["holder_session"] or ""), action="release", actor_session="scope_closed", lease_gen=int(rr["lease_gen"] or 1), ts=now, expires_ts=float(rr["expires_ts"] or 0.0))
        conn.execute("UPDATE scopes SET state='closed', closed_ts=?, closed_by=?, summary=?, watchdog_muted=1 WHERE scope_id=?", (now, eff_closed_by, final_summary, scope_id))
        parent_scope_id, digest_id = scope.get("parent_scope_id"), 0
        if parent_scope_id:
            art = artifact_add(conn, parent_scope_id, eff_closed_by or scope.get("owner_session") or "scope", f"scope_digest:{scope_id}",
                               type_value="scope_digest", body=digest, meta={"child_scope_id": scope_id, "verified": verified, "forced": bool(force)},
                               step_id=int(scope.get("parent_step_id") or 0), attempt=1)
            digest_id = int(art["id"])
        all_scopes = list(dict.fromkeys([*child_scope_ids, scope_id]))
        all_sessions = list(dict.fromkeys([*child_session_ids, *local_sess]))
        return {"ok": True, "closed": True, "already": False, "scope_id": scope_id, "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
                "scope_ids": all_scopes, "session_ids": all_sessions,
                "closed_ts": now, "closed_by": eff_closed_by, "summary": final_summary, "digest": digest,
                "digest_id": digest_id, "parent_scope_id": parent_scope_id, "verified": verified}
    res = _run_immediate(conn, _op)
    if res.get("closed"):
        for sid in (res.get("scope_ids") or [scope_id]):
            _set_closing_mark(conn, sid, False)
    if res.get("closed") and not res.get("already"):
        r_id = str(res.get("root_swarm_id") or scope_id)
        root_own = _scope_root_owner(conn, scope_id)
        _partition_sync_close(conn, scope_id, r_id, root_own)
        _publish_scope_event(
            conn,
            "scope.closed",
            root_swarm_id=r_id,
            scope_id=scope_id,
            root_owner_session=root_own,
            payload={"scope_id": scope_id, "closed_by": str(res.get("closed_by") or ""), "verified": bool(res.get("verified"))},
        )
        if not conn.in_transaction:
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                pass
    return res

def scope_cancel(conn: sqlite3.Connection, scope_id: str, *, reason: str = "cancelled") -> dict[str, Any]:
    """Atomically cancel and close scope + descendants, skip non-done steps, resolve all escalations, retire roster, clear claims, mute watchdog."""
    clean_reason = (reason or "cancelled").strip()[:1000]
    def _op() -> dict[str, Any]:
        scope = scope_get(conn, scope_id)
        if scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        desc = _scope_descendants_bottom_up(conn, scope_id)
        target_scopes = list(dict.fromkeys([*[str(d["scope_id"]) for d in desc], scope_id]))
        session_ids = _scope_member_sessions(conn, target_scopes)
        now = _now()
        ph = ",".join("?" * len(target_scopes))
        skipped_steps = 0
        for st in conn.execute(
            f"SELECT scope_id, step_id, status, work_packet_json, escalation_json FROM steps"
            f" WHERE scope_id IN ({ph}) AND status IN ('pending', 'active', 'waiting', 'failed', 'blocked')",
            tuple(target_scopes),
        ).fetchall():
            pkt = _parse_meta(st["work_packet_json"])
            pkt["cancelled"] = True
            pkt["cancel_reason"] = clean_reason
            esc_raw = st["escalation_json"]
            if esc_raw:
                esc = _parse_meta(esc_raw)
                if esc.get("state") == "open":
                    esc.update({"state": "resolved", "resolved_by": "scope_cancelled", "resolved_ts": now, "updated_ts": now})
                    esc_raw = json.dumps(esc, ensure_ascii=False)
            skipped_steps += int(conn.execute(
                "UPDATE steps SET status='skipped', ended_ts=COALESCE(ended_ts, ?), work_packet_json=?, escalation_json=?"
                " WHERE scope_id=? AND step_id=?",
                (now, json.dumps(pkt, ensure_ascii=False), esc_raw, str(st["scope_id"]), int(st["step_id"])),
            ).rowcount or 0)
        resolved_esc = int(conn.execute(
            f"UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN 'scope_cancelled' ELSE resolved_by END"
            f" WHERE scope_id IN ({ph}) AND kind='need_decision' AND resolved_ts IS NULL",
            (now, *target_scopes),
        ).rowcount or 0)
        retired_members = int(conn.execute(
            f"UPDATE roster SET state='retired', pending_wake=0, stopped_ts=COALESCE(stopped_ts, ?), last_seen_ts=?"
            f" WHERE scope_id IN ({ph}) AND state!='retired'",
            (now, now, *target_scopes),
        ).rowcount or 0)
        rel_rows = conn.execute(f"SELECT scope_id, item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id IN ({ph})", tuple(target_scopes)).fetchall()
        conn.execute(f"DELETE FROM claims WHERE scope_id IN ({ph})", tuple(target_scopes))
        for rr in rel_rows:
            _log_claim_history(conn, str(rr["scope_id"]), str(rr["item"]), holder_session=str(rr["holder_session"] or ""), action="release", actor_session="scope_cancelled", lease_gen=int(rr["lease_gen"] or 1), ts=now, expires_ts=float(rr["expires_ts"] or 0.0))
        conn.execute(
            f"UPDATE scopes SET state='closed', closed_ts=COALESCE(closed_ts, ?),"
            f" closed_by=CASE WHEN COALESCE(closed_by, '')='' THEN 'cancelled' ELSE closed_by END,"
            f" watchdog_muted=1, summary=CASE WHEN summary='' THEN ? ELSE summary END"
            f" WHERE scope_id IN ({ph})",
            (now, clean_reason, *target_scopes),
        )
        return {
            "ok": True, "cancelled": True, "closed": True, "scope_id": scope_id,
            "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
            "reason": clean_reason, "scope_ids": target_scopes, "session_ids": session_ids,
            "skipped_steps": skipped_steps, "resolved_escalations": resolved_esc, "retired_members": retired_members,
        }
    res = _run_immediate(conn, _op)
    for sid in (res.get("scope_ids") or [scope_id]):
        _set_closing_mark(conn, sid, False)
    r_id = str(res.get("root_swarm_id") or scope_id)
    root_own = _scope_root_owner(conn, scope_id)
    _partition_sync_close(conn, scope_id, r_id, root_own)
    _publish_scope_event(
        conn,
        "scope.closed",
        root_swarm_id=r_id,
        scope_id=scope_id,
        root_owner_session=root_own,
        payload={"scope_id": scope_id, "closed_by": "cancelled", "cancelled": True, "reason": clean_reason},
    )
    if not conn.in_transaction:
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
    return res

_NON_WRITER_VERIF_ROLES = frozenset({
    "coordinator", "lead", "planner", "secretary", "researcher", "librarian",
    "briefer", "analyst", "strategist", "synthesizer", "verifier", "auditor",
    "breaker", "critic", "security",
})


def _collect_verification_tree_scopes(conn: sqlite3.Connection, scope_id: str) -> list[dict[str, Any]]:
    root = scope_get(conn, scope_id)
    if root is None:
        return []
    scopes_out: list[dict[str, Any]] = [root]
    seen = {scope_id}
    for d in _scope_descendants_bottom_up(conn, scope_id):
        sid = str(d.get("scope_id") or "").strip()
        if sid and sid not in seen:
            seen.add(sid)
            scopes_out.append(d)
    if not str(root.get("parent_scope_id") or "").strip():
        r_id = str(root.get("root_swarm_id") or scope_id).strip()
        for r in conn.execute("SELECT * FROM scopes WHERE root_swarm_id=? ORDER BY depth ASC, created_ts ASC", (r_id,)).fetchall():
            sid = str(r["scope_id"] or "").strip()
            if sid and sid not in seen:
                seen.add(sid)
                scopes_out.append(dict(r))
    return scopes_out


def scope_verification_summary(conn: sqlite3.Connection, scope_id: str) -> dict[str, Any]:
    """Summarize deliverable writer steps, passed independent judge steps, and judge-backed converged reviews across scope tree."""
    empty = {
        "has_writer_steps": False,
        "has_judge_pass": False,
        "has_converged_review": False,
        "writer_steps": [],
        "judge_pass_steps": [],
        "converged_review_ids": [],
    }
    if not scope_id:
        return empty
    tree_scopes = _collect_verification_tree_scopes(conn, scope_id)
    if not tree_scopes:
        return empty
    target_scope_ids = [str(s["scope_id"]) for s in tree_scopes]
    ph = ",".join("?" * len(target_scope_ids))

    alias_cache: dict[str, set[str]] = {}
    def _aliases(sess: str) -> set[str]:
        clean = str(sess or "").strip()
        if not clean:
            return set()
        cached = alias_cache.get(clean)
        if cached is not None:
            return cached
        acc = {clean}
        for tid in target_scope_ids:
            acc.update(_review_viewer_aliases(conn, tid, clean))
        alias_cache[clean] = acc
        return acc

    def _find_member(sid_hint: str, sess: str) -> dict[str, Any] | None:
        clean = str(sess or "").strip()
        if not clean:
            return None
        ordered = [sid_hint, *(tid for tid in target_scope_ids if tid != sid_hint)] if sid_hint else target_scope_ids
        for tid in ordered:
            m = member_row(conn, tid, clean)
            if m is not None:
                return m
        return None

    owner_aliases: set[str] = set()
    root_swarm_id = str(tree_scopes[0].get("root_swarm_id") or scope_id).strip()
    root_sc = scope_get(conn, root_swarm_id) if root_swarm_id else None
    for sc in (*tree_scopes, *( [root_sc] if root_sc is not None else [] )):
        own = str(sc.get("owner_session") or "").strip()
        if own:
            owner_aliases.update(_aliases(own))

    steps = [dict(r) for r in conn.execute(f"SELECT * FROM steps WHERE scope_id IN ({ph}) ORDER BY step_id ASC", tuple(target_scope_ids)).fetchall()]
    verdict_rows = conn.execute(
        f"SELECT scope_id, step_id, producer_session, meta_json, body FROM artifacts"
        f" WHERE scope_id IN ({ph}) AND type='verdict' ORDER BY attempt DESC, version DESC, id DESC",
        tuple(target_scope_ids),
    ).fetchall()
    latest_verdict_by_step: dict[tuple[str, int], tuple[str, str]] = {}
    for vr in verdict_rows:
        v_sid = str(vr["scope_id"] or "")
        t_sid = int(vr["step_id"] or 0)
        key = (v_sid, t_sid)
        if key in latest_verdict_by_step:
            continue
        meta = _parse_meta(vr["meta_json"])
        vword = str(meta.get("verdict") or "").strip().upper()
        if not vword:
            bup = str(vr["body"] or "").strip().upper()
            if bup.startswith("PASS"):
                vword = "PASS"
            elif bup.startswith("FAIL"):
                vword = "FAIL"
        latest_verdict_by_step[key] = (vword, str(vr["producer_session"] or "").strip())

    writer_steps: list[str] = []
    judge_pass_steps: list[str] = []
    for st in steps:
        status = str(st.get("status") or "pending").strip().lower()
        if status in ("skipped", "cancelled", "canceled"):
            continue
        pkt = _parse_meta(st.get("work_packet_json"))
        if pkt.get("cancelled"):
            continue
        st_scope = str(st.get("scope_id") or scope_id)
        sid_i = int(st["step_id"])
        st_name = str(st.get("name") or st.get("lane_key") or f"step-{sid_i}")
        role_raw = str(st.get("role_profile") or "coder").strip().lower()
        prof = _policies.resolve_role_profile(role_raw)
        if prof.can_judge:
            if status != "done":
                continue
            cs = str(st.get("child_session") or "").strip()
            cs_aliases = _aliases(cs) if cs else set()
            self_lv = latest_verdict_by_step.get((st_scope, sid_i))
            has_self_pass = bool(self_lv and self_lv[0] == "PASS" and self_lv[1] and not (_aliases(self_lv[1]) & owner_aliases))
            has_target_pass = bool(
                cs_aliases and any(
                    v == "PASS" and prod and bool(_aliases(prod) & cs_aliases) and not (_aliases(prod) & owner_aliases)
                    for v, prod in latest_verdict_by_step.values()
                )
            )
            has_unresolved_fail = bool(
                (self_lv and self_lv[0] == "FAIL")
                or (cs_aliases and any(v == "FAIL" and prod and bool(_aliases(prod) & cs_aliases) for v, prod in latest_verdict_by_step.values()))
            )
            if (has_self_pass or has_target_pass) and not has_unresolved_fail:
                judge_pass_steps.append(st_name)
        elif not (
            prof.name in _NON_WRITER_VERIF_ROLES
            or _policies.is_coordinator_role(prof.name)
            or not prof.allow_write_by_default
        ):
            writer_steps.append(st_name)
            lv = latest_verdict_by_step.get((st_scope, sid_i))
            cs_author = str(st.get("child_session") or "").strip()
            author_aliases = _aliases(cs_author) if cs_author else set()
            if lv and lv[0] == "PASS" and lv[1]:
                prod_aliases = _aliases(lv[1])
                if not (prod_aliases & owner_aliases) and not (prod_aliases & author_aliases):
                    jm = _find_member(st_scope, lv[1])
                    j_prof = _policies.resolve_role_profile(str(jm.get("role_profile") or "")) if jm else None
                    if j_prof is None or j_prof.can_judge:
                        judge_pass_steps.append(f"{st_name}:verdict")

    rev_rows = conn.execute(
        f"SELECT id, scope_id, state, round, author_session, votes_json FROM reviews WHERE scope_id IN ({ph}) ORDER BY id ASC",
        tuple(target_scope_ids),
    ).fetchall()
    converged_ids: list[int] = []
    for r in rev_rows:
        if str(r["state"] or "").strip().lower() != "converged":
            continue
        rev_sid = str(r["scope_id"] or scope_id)
        rev_round = int(r["round"] or 1)
        rev_author = str(r["author_session"] or "").strip()
        author_aliases = _aliases(rev_author) if rev_author else set()
        votes = _decode_json_val(r["votes_json"])
        if not isinstance(votes, list):
            continue
        has_judge_approval = False
        for v in votes:
            if not isinstance(v, dict):
                continue
            if str(v.get("decision") or "").strip().lower() != "approve":
                continue
            if int(v.get("round") or rev_round) != rev_round:
                continue
            vsess = str(v.get("reviewer_session") or "").strip()
            if not vsess:
                continue
            v_aliases = _aliases(vsess)
            if (v_aliases & author_aliases) or (v_aliases & owner_aliases):
                continue
            jm = _find_member(rev_sid, vsess)
            if jm is None:
                continue
            j_prof = _policies.resolve_role_profile(str(jm.get("role_profile") or ""))
            if j_prof.can_judge:
                has_judge_approval = True
                break
        if has_judge_approval:
            converged_ids.append(int(r["id"]))

    return {
        "has_writer_steps": bool(writer_steps),
        "has_judge_pass": bool(judge_pass_steps),
        "has_converged_review": bool(converged_ids),
        "writer_steps": writer_steps,
        "judge_pass_steps": judge_pass_steps,
        "converged_review_ids": converged_ids,
    }


def scope_reopen(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    reopened_by: str = "",
    reason: str = "",
) -> dict[str, Any]:
    """Atomically reopen a non-cancelled closed scope, reactivate its latest coordinator/lead, and sync lineage."""
    if not scope_id:
        return {"ok": False, "error": "scope_not_found"}

    def _latest_coord_row() -> dict[str, Any] | None:
        rows = conn.execute(
            "SELECT * FROM roster WHERE scope_id=? ORDER BY (state!='retired') DESC, started_ts DESC, rowid DESC",
            (scope_id,),
        ).fetchall()
        coord_best: dict[str, Any] | None = None
        lead_best: dict[str, Any] | None = None
        for r in rows:
            rp = _policies.resolve_role_profile(str(r["role_profile"] or "")).name
            if rp == "coordinator" and coord_best is None:
                coord_best = dict(r)
                break
            if rp == "lead" and lead_best is None:
                lead_best = dict(r)
        return coord_best or lead_best

    def _op() -> dict[str, Any]:
        scope = scope_get(conn, scope_id)
        if scope is None:
            return {"ok": False, "error": "scope_not_found"}
        coord = _latest_coord_row()
        coord_name = str(coord.get("role_name") or "") if coord else ""
        coord_sess = str(coord.get("child_session") or "") if coord else ""
        st = str(scope.get("state") or "open").strip().lower()
        closed_by = str(scope.get("closed_by") or "").strip()
        if st == "open" and not scope.get("closed_ts"):
            return {
                "ok": True,
                "already_open": True,
                "scope_id": scope_id,
                "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
                "coordinator_name": coord_name,
                "coordinator_session": coord_sess,
            }
        if st != "closed" or closed_by.lower() == "cancelled":
            return {
                "ok": False,
                "error": "cannot_reopen_cancelled_or_invalid",
                "state": scope.get("state"),
                "closed_by": closed_by,
            }
        now = _now()
        conn.execute(
            "UPDATE scopes SET state='open', closed_ts=NULL, closed_by='', summary='', watchdog_muted=0 WHERE scope_id=?",
            (scope_id,),
        )
        if coord is not None and coord_sess:
            conn.execute(
                "UPDATE roster SET state='waiting', pending_wake=0, stopped_ts=NULL, last_seen_ts=? WHERE scope_id=? AND child_session=?",
                (now, scope_id, coord_sess),
            )
            st_row = conn.execute(
                "SELECT step_id FROM steps WHERE scope_id=? AND (child_session=? OR (?!='' AND lower(name)=lower(?))) ORDER BY step_id DESC LIMIT 1",
                (scope_id, coord_sess, coord_name, coord_name),
            ).fetchone()
            if st_row is not None:
                conn.execute(
                    "UPDATE steps SET status='active', ended_ts=NULL WHERE scope_id=? AND step_id=?",
                    (scope_id, int(st_row["step_id"])),
                )
        return {
            "ok": True,
            "reopened": True,
            "scope_id": scope_id,
            "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
            "coordinator_name": coord_name,
            "coordinator_session": coord_sess,
        }

    res = _run_immediate(conn, _op)
    if res.get("reopened"):
        _set_closing_mark(conn, scope_id, False)
        r_id = str(res.get("root_swarm_id") or scope_id)
        updated_sc = scope_get(conn, scope_id)
        if updated_sc is not None:
            _partition_sync_scope(conn, updated_sc, state="open")
        coord_sess = str(res.get("coordinator_session") or "").strip()
        if coord_sess:
            _partition_sync_member(conn, scope_id, member_row(conn, scope_id, coord_sess))
        pctx = _partition_context_for_conn(conn)
        base_db = pctx[1] if pctx is not None else None
        root_own = _scope_root_owner(conn, scope_id)
        lineage_update_root_state(r_id, "open", root_owner_session=root_own, base_db_path=base_db)
        _publish_scope_event(
            conn,
            "scope.reopened",
            root_swarm_id=r_id,
            scope_id=scope_id,
            root_owner_session=root_own,
            payload={
                "scope_id": scope_id,
                "reopened_by": str(reopened_by or "")[:128],
                "reason": str(reason or "")[:400],
                "coordinator": str(res.get("coordinator_name") or ""),
            },
        )
    return res


def scope_active_unsubmitted_with_work(conn: sqlite3.Connection, scope_id: str) -> list[dict[str, Any]]:
    """Return non-coordinator active steps whose step_id produced non-evidence deliverables/artifacts not yet submitted."""
    if not scope_id or conn is None:
        return []
    active_steps = conn.execute(
        "SELECT * FROM steps WHERE scope_id=? AND status='active' ORDER BY step_id ASC",
        (scope_id,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in active_steps:
        st = dict(r)
        if str(st.get("status") or "").lower() in ("skipped", "cancelled"):
            continue
        rp = str(st.get("role_profile") or "coder").strip().lower()
        if _policies.is_coordinator_role(rp) or _policies.resolve_role_profile(rp).can_manage:
            continue
        step_id = int(st["step_id"])
        cs = str(st.get("child_session") or "").strip()
        m = member_row(conn, scope_id, cs) if cs else None
        art_rows = conn.execute(
            "SELECT id, name, type, step_id, created_ts FROM artifacts"
            " WHERE scope_id=? AND step_id=? AND type NOT IN ('evidence', 'scope_digest')"
            " ORDER BY id DESC LIMIT 20",
            (scope_id, step_id),
        ).fetchall()
        if not art_rows:
            continue
        out.append({
            "step_id": step_id,
            "name": str(st.get("name") or ""),
            "lane_key": str(st.get("lane_key") or ""),
            "role_profile": rp,
            "child_session": cs,
            "member_name": str((m or {}).get("role_name") or st.get("lane_key") or st.get("name") or ""),
            "artifact_count": len(art_rows),
            "artifacts": [
                {"id": int(a["id"]), "name": str(a["name"] or ""), "type": str(a["type"] or ""), "step_id": int(a["step_id"] or 0)}
                for a in art_rows[:10]
            ],
        })
    return out


def scope_claim_refinery(conn: sqlite3.Connection, scope_id: str, *, work_packet: Any = None,
                         depends_on: list[int] | None = None, require_multi_mutator: bool = True) -> int | None:
    """Atomically claim and create the single refinery-integrate step under BEGIN IMMEDIATE."""
    def _op() -> int | None:
        scope = scope_get(conn, scope_id)
        if scope is None or scope.get("state") != "open":
            return None
        steps = step_list(conn, scope_id)
        if (any(s["status"] in ("pending", "active", "waiting", "failed", "blocked") for s in steps)
            or any(str(s.get("role_profile") or "").lower() == "refinery" for s in steps)
            or any(not gate_eval(conn, scope_id, int(s["step_id"]))["ok"] for s in steps)):
            return None
        mut_rows = conn.execute(
            "SELECT DISTINCT a.step_id, s.role_profile FROM artifacts a JOIN steps s ON a.scope_id=s.scope_id AND a.step_id=s.step_id"
            " WHERE a.scope_id=? AND a.type='delta'", (scope_id,),
        ).fetchall()
        mut_cnt = sum(1 for r in mut_rows if _policies.resolve_role_profile(str(r["role_profile"] or "")).needs_refinery)
        if mut_cnt == 0 or (require_multi_mutator and mut_cnt < 2 and not conn.execute(
                "SELECT 1 FROM roster WHERE scope_id=? AND trim(worktree_path)!='' LIMIT 1", (scope_id,)).fetchone()):
            return None
        cur = conn.execute(
            "INSERT INTO steps(scope_id, name, role_profile, kind, status, attempt, max_attempts, depends_on_json,"
            " work_packet_json, requires_verdict, evidence_cmd, git_base_sha, lane_key) VALUES(?, 'refinery-integrate', 'refinery', 'lane', 'pending', 1, 2, ?, ?, 0, '', '', 'refinery')",
            (scope_id, json.dumps([int(x) for x in (depends_on or [])]), _to_json(work_packet, "{}")))
        return int(cur.lastrowid or 0)
    return _run_immediate(conn, _op)

def scope_claim_digest(conn: sqlite3.Connection, scope_id: str) -> bool:
    """Atomically claim digest readiness once per terminal wave under BEGIN IMMEDIATE without altering scopes.state."""
    def _op() -> bool:
        scope = scope_get(conn, scope_id)
        if scope is None or scope.get("state") != "open" or scope.get("closed_ts"):
            return False
        steps = step_list(conn, scope_id)
        if any(s["status"] in ("pending", "active", "waiting", "failed", "blocked") for s in steps) or any(
                s["status"] != "skipped" and not gate_eval(conn, scope_id, int(s["step_id"]))["ok"] for s in steps):
            return False
        wave_sig = [[int(s["step_id"]), str(s.get("status") or ""), int(s.get("attempt") or 1)] for s in steps]
        fp = hashlib.sha256(json.dumps(wave_sig, separators=(",", ":")).encode("utf-8")).hexdigest()
        target_scope = str(scope.get("parent_scope_id") or scope_id)
        dig_name = f"scope_digest:{scope_id}"
        dig_producer = str(scope.get("owner_session") or scope_id)
        now = _now()
        row = conn.execute(
            "SELECT id, meta_json FROM artifacts"
            " WHERE scope_id=? AND step_id=0 AND attempt=1 AND name=? AND type='scope_digest'"
            " ORDER BY version DESC, id DESC LIMIT 1",
            (target_scope, dig_name),
        ).fetchone()
        if row is not None:
            meta = _parse_meta(row["meta_json"])
            if str(meta.get("wave_fingerprint") or "") == fp:
                return False
            meta["wave_fingerprint"] = fp
            meta["wave_steps"] = wave_sig
            meta["claimed_ts"] = now
            conn.execute(
                "UPDATE artifacts SET meta_json=?, created_ts=? WHERE id=?",
                (json.dumps(meta, ensure_ascii=False), now, int(row["id"])),
            )
            return True
        digest_preview = _compile_scope_digest(scope, steps, str(scope.get("summary") or ""), True)
        meta_s = json.dumps({"wave_fingerprint": fp, "wave_steps": wave_sig, "claimed_ts": now}, ensure_ascii=False)
        conflict = conn.execute(
            "SELECT id FROM artifacts WHERE scope_id=? AND producer_session=? AND step_id=0 AND name=? AND attempt=1 LIMIT 1",
            (target_scope, dig_producer, dig_name),
        ).fetchone()
        if conflict is not None:
            conn.execute(
                "UPDATE artifacts SET type='scope_digest', body=?, meta_json=?, created_ts=? WHERE id=?",
                (digest_preview, meta_s, now, int(conflict["id"])),
            )
        else:
            conn.execute(
                "INSERT INTO artifacts(scope_id, step_id, attempt, name, type, body, meta_json, git_tree_sha, producer_session, created_ts)"
                " VALUES(?, 0, 1, ?, 'scope_digest', ?, ?, '', ?, ?)",
                (target_scope, dig_name, digest_preview, meta_s, dig_producer, now),
            )
        return True
    return bool(_run_immediate(conn, _op))


# ── Steps & Dynamic DAG Predicates ───────────────────────────────────────────
def _normalize_depends_on(depends_on: Any) -> Any:
    """Normalize depends_on into compact JSON-serializable int list or predicate dict."""
    if depends_on is None or depends_on == "":
        return []
    if isinstance(depends_on, str):
        raw_s = depends_on.strip()
        if not raw_s:
            return []
        try:
            depends_on = json.loads(raw_s)
        except Exception:
            return []
    if isinstance(depends_on, (list, tuple, set)):
        out: list[Any] = []
        for x in depends_on:
            if isinstance(x, (dict, list, tuple)):
                out.append(_normalize_depends_on(x))
            else:
                try:
                    out.append(int(x))
                except (TypeError, ValueError):
                    pass
        return out
    if isinstance(depends_on, dict):
        norm: dict[str, Any] = {}
        for k in ("all", "any", "on_fail"):
            if k in depends_on:
                val = depends_on[k]
                norm[k] = _normalize_depends_on(val if isinstance(val, (list, tuple, set)) else [val])
        if "quorum" in depends_on and isinstance(depends_on["quorum"], dict):
            q = depends_on["quorum"]
            try:
                req_k = max(0, int(q.get("k", 1)))
            except (TypeError, ValueError):
                req_k = 1
            of_raw = q.get("of", [])
            norm["quorum"] = {"k": req_k, "of": _normalize_depends_on(of_raw if isinstance(of_raw, (list, tuple, set)) else [of_raw])}
        return norm
    try:
        return [int(depends_on)]
    except (TypeError, ValueError):
        return []

def step_create(conn: sqlite3.Connection, scope_id: str, name: str = "", *, role_profile: str = "coder",
                kind: str = "lane", max_attempts: int | None = None, depends_on: list[int] | dict[str, Any] | None = None,
                work_packet: Any = None, requires_verdict: bool | int = 0, evidence_cmd: str = "",
                git_base_sha: str = "", lane_key: str | None = None, race_group: str = "",
                edges: Any = None, subscribe_facts: Any = None, backlog_item_id: int | None = None) -> int:
    resolved_max = (
        max(1, int(max_attempts))
        if max_attempts is not None
        else max(1, int(_policies.resolve_role_profile(role_profile).max_attempts))
    )
    deps_json = json.dumps(_normalize_depends_on(depends_on), ensure_ascii=False)
    edges_json = _to_json(list(edges) if isinstance(edges, (list, tuple)) else (edges or []), "[]")
    subs_list = [str(x).strip().lower() for x in (subscribe_facts or []) if str(x or "").strip()] if isinstance(subscribe_facts, (list, tuple, set)) else []
    subs_json = json.dumps(list(dict.fromkeys(subs_list)), ensure_ascii=False)
    eff_wp = dict(work_packet) if isinstance(work_packet, dict) else (_parse_meta(work_packet) if isinstance(work_packet, str) and work_packet.strip().startswith("{") else {})
    if backlog_item_id is not None and int(backlog_item_id) > 0:
        eff_wp["backlog_item_id"] = int(backlog_item_id)
    elif work_packet is None:
        eff_wp = None
    wp_json = _to_json(eff_wp if eff_wp is not None else work_packet, "{}")
    def _op() -> int:
        if scope_get(conn, scope_id) is None:
            raise ValueError(f"no such scope {scope_id!r}")
        cur = conn.execute(
            "INSERT INTO steps(scope_id, name, role_profile, kind, status, attempt, max_attempts, depends_on_json,"
            " work_packet_json, requires_verdict, evidence_cmd, git_base_sha, lane_key, race_group, edges_json, subscribe_facts_json)"
            " VALUES(?, ?, ?, ?, 'pending', 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (scope_id, (name or "").strip()[:128], (role_profile or "coder").strip().lower(), (kind or "lane").strip().lower(),
             resolved_max, deps_json, wp_json, 1 if requires_verdict else 0,
             (evidence_cmd or "").strip(), (git_base_sha or "").strip(), lane_key, (race_group or "").strip()[:128],
             edges_json, subs_json))
        return int(cur.lastrowid or 0)
    return int(_run_immediate(conn, _op))

def step_get(conn: sqlite3.Connection, scope_id: str, step_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM steps WHERE scope_id=? AND step_id=?", (scope_id, int(step_id))).fetchone()
    return dict(row) if row else None

def step_list(conn: sqlite3.Connection, scope_id: str, *, status: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM steps WHERE scope_id=?" + (" AND status=?" if status else "") + " ORDER BY step_id ASC"
    return [dict(r) for r in conn.execute(sql, [scope_id, status] if status else [scope_id]).fetchall()]

def step_for_session(conn: sqlite3.Connection, scope_id: str, child_session: str) -> dict[str, Any] | None:
    m = member_row(conn, scope_id, child_session)
    canon = m["child_session"] if m else child_session
    row = conn.execute(
        "SELECT * FROM steps WHERE scope_id=? AND child_session IN (?, ?) ORDER BY (status='active') DESC, (status='waiting') DESC, step_id DESC LIMIT 1",
        (scope_id, canon, child_session),
    ).fetchone()
    return dict(row) if row else None

def resolve_step_id_by_name(conn: sqlite3.Connection, scope_id: str, name: Any) -> int | None:
    """Resolve @name, step name, lane_key, or numeric step ID within scope_id to its active/latest step_id."""
    if not scope_id or name is None or isinstance(name, bool):
        return None
    if isinstance(name, int):
        row = step_get(conn, scope_id, int(name))
        return int(row["step_id"]) if row is not None else None
    clean = str(name).strip().lstrip("@").strip()
    if not clean:
        return None
    if clean.isdigit():
        by_id = step_get(conn, scope_id, int(clean))
        if by_id is not None:
            return int(by_id["step_id"])
    low = clean.lower()
    prio = (
        "ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'waiting' THEN 1 WHEN 'pending' THEN 2"
        " WHEN 'done' THEN 3 WHEN 'blocked' THEN 4 WHEN 'failed' THEN 5 ELSE 6 END, step_id DESC LIMIT 1"
    )
    row = conn.execute(
        f"SELECT step_id FROM steps WHERE scope_id=? AND (lower(trim(COALESCE(lane_key, '')))=? OR lower(trim(COALESCE(name, '')))=?) {prio}",
        (scope_id, low, low),
    ).fetchone()
    if row is not None:
        return int(row["step_id"])
    member = resolve_member(conn, scope_id, clean)
    if member is not None:
        m_row = conn.execute(
            f"SELECT step_id FROM steps WHERE scope_id=? AND child_session=? {prio}",
            (scope_id, str(member["child_session"])),
        ).fetchone()
        if m_row is not None:
            return int(m_row["step_id"])
    return None


def find_existing_open_step_for_lane(conn: sqlite3.Connection, scope_id: str, member_name: str) -> dict[str, Any] | None:
    """Return any non-terminal ('pending', 'active', 'waiting') step owned by member_name in scope_id."""
    clean = str(member_name or "").strip().lstrip("@").strip().lower()
    if not scope_id or not clean:
        return None
    prio = "ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'waiting' THEN 1 ELSE 2 END, step_id DESC LIMIT 1"
    row = conn.execute(
        f"SELECT * FROM steps WHERE scope_id=? AND status IN ('pending', 'active', 'waiting')"
        f" AND (lower(trim(COALESCE(lane_key, '')))=? OR lower(trim(COALESCE(name, '')))=?) {prio}",
        (scope_id, clean, clean),
    ).fetchone()
    if row is not None:
        return dict(row)
    member = resolve_member(conn, scope_id, clean)
    if member is not None and str(member.get("state") or "") != STATE_RETIRED:
        cs = str(member.get("child_session") or "").strip()
        if cs:
            m_row = conn.execute(
                f"SELECT * FROM steps WHERE scope_id=? AND status IN ('pending', 'active', 'waiting') AND child_session=? {prio}",
                (scope_id, cs),
            ).fetchone()
            if m_row is not None:
                return dict(m_row)
    return None


def _eval_dep_expr(expr: Any, smap: dict[int, str]) -> bool:
    if isinstance(expr, bool):
        return bool(expr)
    if isinstance(expr, (int, str)):
        try:
            return smap.get(int(expr)) in ("done", "skipped")
        except (TypeError, ValueError):
            return False
    if isinstance(expr, list):
        return all(_eval_dep_expr(d, smap) for d in expr)
    if isinstance(expr, dict):
        if "all" in expr:
            items = expr["all"] if isinstance(expr["all"], list) else [expr["all"]]
            if not all(_eval_dep_expr(d, smap) for d in items):
                return False
        if "any" in expr:
            items = expr["any"] if isinstance(expr["any"], list) else [expr["any"]]
            if items and not any(_eval_dep_expr(d, smap) for d in items):
                return False
        if "quorum" in expr:
            q = expr["quorum"] if isinstance(expr["quorum"], dict) else {}
            try:
                req_k = max(0, int(q.get("k", 1)))
            except (TypeError, ValueError):
                req_k = 1
            of_items = q.get("of", [])
            if not isinstance(of_items, list):
                of_items = [of_items]
            if req_k > 0 and sum(1 for d in of_items if _eval_dep_expr(d, smap)) < req_k:
                return False
        if "on_fail" in expr:
            fail_items = expr["on_fail"] if isinstance(expr["on_fail"], list) else [expr["on_fail"]]
            if fail_items:
                hit_fail = False
                for d in fail_items:
                    try:
                        if smap.get(int(d)) in ("failed", "blocked"):
                            hit_fail = True
                            break
                    except (TypeError, ValueError):
                        continue
                if not hit_fail:
                    return False
        return True
    return False

def _deps_satisfied(row: sqlite3.Row | dict[str, Any], smap: dict[int, str]) -> bool:
    try:
        deps = json.loads(row["depends_on_json"] or "[]")
    except Exception:
        deps = []
    return _eval_dep_expr(deps, smap)

def step_siblings_in_race_group(conn: sqlite3.Connection, scope_id: str, race_group: str, *, exclude_step_id: int = 0) -> list[dict[str, Any]]:
    """Return all steps in scope_id sharing race_group (optionally excluding exclude_step_id)."""
    rg = (race_group or "").strip()
    if not scope_id or not rg:
        return []
    sql = "SELECT * FROM steps WHERE scope_id=? AND race_group=?"
    params: list[Any] = [scope_id, rg]
    if int(exclude_step_id or 0) > 0:
        sql += " AND step_id!=?"
        params.append(int(exclude_step_id))
    return [dict(r) for r in conn.execute(sql + " ORDER BY step_id ASC", params).fetchall()]

def scope_rollup_to_parent(conn: sqlite3.Connection, child_scope_id: str, *, summary: str = "", verified: bool = True) -> dict[str, Any]:
    """Roll up child scope completion/summary into parent scope's step & newly ready downstream DAG steps."""
    if not child_scope_id:
        return {"rolled_up": False, "parent_scope_id": None, "parent_step_id": 0, "newly_ready_steps": []}
    def _op() -> dict[str, Any]:
        child = scope_get(conn, child_scope_id)
        if child is None or not child.get("parent_scope_id"):
            return {
                "rolled_up": False,
                "parent_scope_id": None,
                "parent_step_id": int(child.get("parent_step_id") or 0) if child else 0,
                "newly_ready_steps": [],
            }
        parent_scope_id = str(child["parent_scope_id"])
        parent_step_id = int(child.get("parent_step_id") or 0)
        parent = scope_get(conn, parent_scope_id)
        if parent is None:
            return {"rolled_up": False, "parent_scope_id": parent_scope_id, "parent_step_id": parent_step_id, "newly_ready_steps": []}
        before_steps = step_list(conn, parent_scope_id)
        before_map = {int(s["step_id"]): str(s["status"]) for s in before_steps}
        ready_before = {int(s["step_id"]) for s in before_steps if s["status"] == "pending" and _deps_satisfied(s, before_map)}
        child_steps = step_list(conn, child_scope_id)
        sum_txt = (summary or "").strip() or str(child.get("summary") or "").strip()
        digest = _compile_scope_digest(child, child_steps, sum_txt, bool(verified))
        producer = str(child.get("owner_session") or child_scope_id)
        dig_name = f"scope_digest:{child_scope_id}"
        dig_meta: dict[str, Any] = {"child_scope_id": child_scope_id, "verified": bool(verified), "rolled_up": True}
        prev_dig = conn.execute(
            "SELECT meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND attempt=1 AND name=? AND type='scope_digest'"
            " ORDER BY COALESCE(version, 1) DESC, id DESC LIMIT 1",
            (parent_scope_id, parent_step_id, dig_name),
        ).fetchone()
        if prev_dig is not None:
            prev_meta = _parse_meta(prev_dig["meta_json"])
            for k in ("wave_fingerprint", "wave_steps", "claimed_ts"):
                if k in prev_meta:
                    dig_meta[k] = prev_meta[k]
        artifact_add(
            conn,
            parent_scope_id,
            producer,
            dig_name,
            type_value="scope_digest",
            body=digest,
            meta=dig_meta,
            step_id=parent_step_id,
            attempt=1,
        )
        if parent_step_id > 0:
            pstep = step_get(conn, parent_scope_id, parent_step_id)
            if pstep is not None and pstep["status"] in ("pending", "active", "waiting"):
                p_att = max(1, int(pstep.get("attempt") or 1))
                now = _now()
                if verified:
                    d_prod = str(pstep.get("child_session") or producer or "rollup")
                    artifact_add(
                        conn,
                        parent_scope_id,
                        d_prod,
                        f"rollup:{child_scope_id}",
                        type_value="delta",
                        body=digest[:MAX_ARTIFACT_BODY],
                        meta={"status": "done", "child_scope_id": child_scope_id, "verified": True},
                        step_id=parent_step_id,
                        attempt=p_att,
                    )
                    need_v = bool(int(pstep.get("requires_verdict") or 0))
                    new_st = "waiting" if (need_v and not _has_valid_verdict(conn, parent_scope_id, pstep, p_att)) else "done"
                    if new_st == "done":
                        conn.execute("UPDATE steps SET status='done', ended_ts=COALESCE(ended_ts, ?) WHERE scope_id=? AND step_id=?", (now, parent_scope_id, parent_step_id))
                    else:
                        conn.execute("UPDATE steps SET status='waiting' WHERE scope_id=? AND step_id=?", (parent_scope_id, parent_step_id))
                else:
                    conn.execute("UPDATE steps SET status='failed', ended_ts=COALESCE(ended_ts, ?) WHERE scope_id=? AND step_id=?", (now, parent_scope_id, parent_step_id))
        after_steps = step_list(conn, parent_scope_id)
        after_map = {int(s["step_id"]): str(s["status"]) for s in after_steps}
        newly_ready = [int(s["step_id"]) for s in after_steps if s["status"] == "pending" and int(s["step_id"]) not in ready_before and _deps_satisfied(s, after_map)]
        return {
            "rolled_up": True,
            "parent_scope_id": parent_scope_id,
            "parent_step_id": parent_step_id,
            "newly_ready_steps": newly_ready,
            "root_swarm_id": str(parent.get("root_swarm_id") or parent_scope_id),
        }
    res = _run_immediate(conn, _op)
    if res.get("rolled_up"):
        _publish_scope_event(
            conn,
            "scope.rollup",
            root_swarm_id=str(res.get("root_swarm_id") or res.get("parent_scope_id") or child_scope_id),
            scope_id=str(res.get("parent_scope_id") or child_scope_id),
            payload={"child_scope_id": child_scope_id, "parent_step_id": res["parent_step_id"], "newly_ready_count": len(res["newly_ready_steps"])},
        )
    res.pop("root_swarm_id", None)
    return res

def step_ready(conn: sqlite3.Connection, scope_id: str) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM steps WHERE scope_id=? ORDER BY step_id ASC", (scope_id,)).fetchall()
    smap = {int(r["step_id"]): str(r["status"]) for r in rows}
    return [dict(r) for r in rows if r["status"] == "pending" and _deps_satisfied(r, smap)]

def step_claim_cas(conn: sqlite3.Connection, scope_id: str, child_session: str, role_name: str = "",
                   *, subagent_id: str | None = None, lane_key: str | None = None, step_id: int | None = None) -> dict[str, Any] | None:
    """Atomically claim a ready pending step under BEGIN IMMEDIATE."""
    if not child_session:
        raise ValueError("child_session is required")
    wanted, target_step = (role_name or "").strip().lower(), int(step_id) if (step_id is not None and int(step_id) > 0) else 0
    def _op() -> dict[str, Any] | None:
        rows = conn.execute("SELECT * FROM steps WHERE scope_id=? ORDER BY step_id ASC", (scope_id,)).fetchall()
        smap = {int(r["step_id"]): str(r["status"]) for r in rows}
        ready = [r for r in rows if r["status"] == "pending" and _deps_satisfied(r, smap)]
        if not ready:
            return None
        if target_step:
            chosen = next((r for r in ready if int(r["step_id"]) == target_step), None)
            if chosen is None:
                return None
        else:
            has_pinned_subagent = bool(subagent_id and any((r["subagent_id"] or "") == subagent_id for r in rows if r["status"] == "pending"))
            chosen = next((r for r in ready if subagent_id and (r["subagent_id"] or "") == subagent_id), None)
            if chosen is None and has_pinned_subagent:
                return None
            if chosen is None and lane_key:
                chosen = next((r for r in ready if (r["lane_key"] or "") == lane_key), None)
                if chosen is None:
                    return None
            if chosen is None and wanted:
                chosen = next((r for r in ready if str(r["name"] or "").strip().lower() == wanted), None) or next((r for r in ready if str(r["role_profile"] or "").strip().lower() == wanted), None)
            chosen = chosen or ready[0]
        cur = conn.execute("UPDATE steps SET status='active', child_session=?, subagent_id=?, started_ts=COALESCE(started_ts, ?) WHERE scope_id=? AND step_id=? AND status='pending'",
                           (child_session, subagent_id, _now(), scope_id, int(chosen["step_id"])))
        return step_get(conn, scope_id, int(chosen["step_id"])) if cur.rowcount == 1 else None
    return _run_immediate(conn, _op)


def step_reassign_warm(
    conn: sqlite3.Connection,
    scope_id: str,
    member_name: str,
    brief: str = "",
    *,
    paths: list[str] | None = None,
    workstream: str = "",
    depends_on: list[int] | dict[str, Any] | None = None,
    created_by: str = "",
    role_profile: str = "",
    requires_verdict: bool | int | None = None,
    git_base_sha: str = "",
) -> dict[str, Any]:
    """Create a fresh active follow-up step for an existing finished/dormant teammate reusing its warm child_session."""
    raw_ref = str(member_name or "").strip()
    clean_ref = raw_ref.lstrip("@").strip()
    if not (scope_id and clean_ref):
        return {"ok": False, "error": "scope_id and member_name are required"}
    clean_paths = [str(p).strip() for p in (paths or []) if str(p).strip()]

    def _op() -> dict[str, Any]:
        scope = scope_get(conn, scope_id)
        if scope is None or scope.get("state") != "open" or scope.get("closed_ts"):
            return {"ok": False, "error": f"scope {scope_id!r} is missing or closed"}
        m = resolve_member(conn, scope_id, clean_ref) or member_row(conn, scope_id, raw_ref)
        if m is None:
            return {"ok": False, "error": f"member {raw_ref!r} not found in scope {scope_id!r}"}
        if str(m.get("state") or "") == STATE_RETIRED:
            return {"ok": False, "error": f"member {m.get('role_name') or raw_ref!r} is retired", "retired": True}
        cs = str(m.get("child_session") or "").strip()
        if not cs or cs.startswith("spawning:"):
            return {"ok": False, "error": f"member {m.get('role_name') or raw_ref!r} has no warm session"}
        lane_name = str(m.get("role_name") or clean_ref).strip()[:128]
        open_st = conn.execute(
            "SELECT step_id, status FROM steps WHERE scope_id=? AND status IN ('pending', 'active', 'waiting')"
            " AND (child_session=? OR lower(trim(COALESCE(lane_key, '')))=lower(?) OR lower(trim(COALESCE(name, '')))=lower(?))"
            " ORDER BY step_id DESC LIMIT 1",
            (scope_id, cs, lane_name, lane_name),
        ).fetchone()
        if open_st is not None:
            return {
                "ok": False,
                "error": f"member @{lane_name} already has open step #{int(open_st['step_id'])} ({open_st['status']})",
                "step_id": int(open_st["step_id"]),
                "status": str(open_st["status"]),
            }
        wave_row = conn.execute(
            "SELECT COALESCE(MAX(wave_num), 0) AS mw FROM steps WHERE scope_id=?"
            " AND (child_session=? OR lower(trim(COALESCE(lane_key, '')))=lower(?) OR lower(trim(COALESCE(name, '')))=lower(?))",
            (scope_id, cs, lane_name, lane_name),
        ).fetchone()
        prev_wave = int(wave_row["mw"] or 0) if wave_row is not None else 0
        next_wave = max(1, prev_wave + 1)
        eff_role = (role_profile or str(m.get("role_profile") or "coder")).strip().lower()
        prof = _policies.resolve_role_profile(eff_role)
        max_att = max(1, int(prof.max_attempts))
        next_attempt = 1
        try:
            cur_paths = json.loads(m.get("allowed_paths_json") or "[]")
            if not isinstance(cur_paths, list):
                cur_paths = []
        except Exception:
            cur_paths = []
        merged_paths = _merge_allowed_path_list(cur_paths, clean_paths) if clean_paths else [str(p) for p in cur_paths if str(p).strip()]
        pkt: dict[str, Any] = {
            "objective": (brief or "").strip(),
            "reassigned_from_wave": prev_wave,
        }
        if workstream:
            pkt["workstream"] = str(workstream).strip()[:128]
        if created_by:
            pkt["created_by"] = str(created_by).strip()[:128]
        if merged_paths:
            pkt["allowed_paths"] = merged_paths
        deps_json = json.dumps(_normalize_depends_on(depends_on), ensure_ascii=False)
        req_v = 1 if (requires_verdict if requires_verdict is not None else 0) else 0
        now = _now()
        cur = conn.execute(
            "INSERT INTO steps(scope_id, name, role_profile, kind, status, attempt, max_attempts, wave_num, depends_on_json,"
            " work_packet_json, requires_verdict, evidence_cmd, git_base_sha, child_session, subagent_id, lane_key, race_group, started_ts)"
            " VALUES(?, ?, ?, 'lane', 'active', ?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?, '', ?)",
            (
                scope_id, lane_name, eff_role, next_attempt, max_att, next_wave, deps_json,
                json.dumps(pkt, ensure_ascii=False), req_v, (git_base_sha or "").strip(),
                cs, m.get("subagent_id"), lane_name, now,
            ),
        )
        new_step_id = int(cur.lastrowid or 0)
        conn.execute(
            "UPDATE roster SET state=?, stopped_ts=NULL, pending_wake=0, last_seen_ts=?, owner_pid=?, boot_epoch_id=?, orphaned=0, allowed_paths_json=?"
            " WHERE scope_id=? AND child_session=? AND state!='retired'",
            (STATE_ACTIVE, now, os.getpid(), BOOT_EPOCH_ID, json.dumps(merged_paths, ensure_ascii=False), scope_id, cs),
        )
        updated_m = member_row(conn, scope_id, cs)
        return {
            "ok": True,
            "reassigned": True,
            "scope_id": scope_id,
            "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
            "step_id": new_step_id,
            "attempt": next_attempt,
            "max_attempts": max_att,
            "wave_num": next_wave,
            "child_session": cs,
            "tip_session_id": str((updated_m or {}).get("tip_session_id") or cs),
            "member_name": lane_name,
            "role_name": lane_name,
            "role_profile": eff_role,
            "allowed_paths": merged_paths,
            "roster": updated_m,
        }

    res = _run_immediate(conn, _op)
    if res.get("ok") and res.get("roster") is not None:
        _partition_sync_member(conn, scope_id, res.get("roster"))
    return res

def step_mark_done(conn: sqlite3.Connection, scope_id: str, step_id: int, status: str = "done") -> dict[str, Any] | None:
    """Mark a non-coder step (e.g., verifier) terminal without creating a delta artifact."""
    st = (status or "done").strip().lower()
    if st not in ("done", "failed", "skipped"):
        raise ValueError(f"invalid terminal status {status!r}")
    def _op() -> dict[str, Any] | None:
        conn.execute("UPDATE steps SET status=?, ended_ts=? WHERE scope_id=? AND step_id=?", (st, _now(), scope_id, int(step_id)))
        return step_get(conn, scope_id, int(step_id))
    return _run_immediate(conn, _op)

def step_mark_failed_if_active(conn: sqlite3.Connection, scope_id: str, step_id: int, reason: str = "") -> bool:
    """Atomically flip an active step to 'failed' (e.g. premature exit without hive_submit)."""
    def _op() -> bool:
        step = step_get(conn, scope_id, step_id)
        if step is None or step.get("status") != "active":
            return False
        pkt = _parse_meta(step.get("work_packet_json"))
        if reason:
            pkt["last_failure"] = reason[:4000]
        return conn.execute("UPDATE steps SET status='failed', ended_ts=?, work_packet_json=? WHERE scope_id=? AND step_id=? AND status='active'",
                            (_now(), json.dumps(pkt, ensure_ascii=False), scope_id, int(step_id))).rowcount == 1
    return bool(_run_immediate(conn, _op))

def step_supersede_lane_failures(
    conn: sqlite3.Connection,
    scope_id: str,
    lane_key: str,
    new_step_id: int,
    *,
    child_session: str = "",
) -> int:
    """Mark prior failed/blocked steps on the same lane_key or child_session as superseded skipped."""
    lk = (lane_key or "").strip().lower()
    cs = (child_session or "").strip()
    nid = int(new_step_id or 0)
    if not scope_id or (not lk and not cs):
        return 0
    def _op() -> int:
        sess_ids: set[str] = set()
        if cs:
            m = member_row(conn, scope_id, cs)
            sess_ids.add(cs)
            if m is not None:
                sess_ids.add(str(m["child_session"]))
                if m.get("tip_session_id"):
                    sess_ids.add(str(m["tip_session_id"]))
        rows = conn.execute(
            "SELECT step_id, status, name, role_profile, lane_key, child_session, work_packet_json, escalation_json"
            " FROM steps WHERE scope_id=? AND step_id!=? AND status IN ('failed', 'blocked', 'waiting')",
            (scope_id, nid),
        ).fetchall()
        now, count = _now(), 0
        for r in rows:
            if _policies.is_coordinator_role(str(r["role_profile"] or "")):
                continue
            row_lk = str(r["lane_key"] or "").strip().lower()
            row_name = str(r["name"] or "").strip().lower()
            row_cs = str(r["child_session"] or "").strip()
            match_lane = bool(lk and (row_lk == lk or row_name == lk))
            match_sess = bool(sess_ids and row_cs in sess_ids)
            if not (match_lane or match_sess):
                continue
            esc_raw = r["escalation_json"]
            esc = _parse_meta(esc_raw) if esc_raw else {}
            if str(r["status"] or "") == "waiting":
                is_frozen = bool(esc.get("frozen") or (esc.get("state") == "open" and "frozen after " in str(esc.get("question") or "").lower()))
                if not is_frozen:
                    continue
            pkt = _parse_meta(r["work_packet_json"])
            pkt["superseded_by"] = nid
            pkt["superseded_ts"] = now
            if esc and esc.get("state") == "open":
                esc.update({"state": "resolved", "resolved_by": "superseded", "resolved_ts": now, "updated_ts": now})
                esc_raw = json.dumps(esc, ensure_ascii=False)
                smid = int(esc.get("msg_id") or 0)
                if smid > 0:
                    conn.execute(
                        "UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN 'superseded' ELSE resolved_by END"
                        " WHERE scope_id=? AND id=? AND kind='need_decision' AND resolved_ts IS NULL AND COALESCE(lower(audience), '')!='human'",
                        (now, scope_id, smid),
                    )
            conn.execute(
                "UPDATE steps SET status='skipped', ended_ts=COALESCE(ended_ts, ?), work_packet_json=?, escalation_json=?"
                " WHERE scope_id=? AND step_id=?",
                (now, json.dumps(pkt, ensure_ascii=False), esc_raw, scope_id, int(r["step_id"])),
            )
            count += 1
        return count
    return int(_run_immediate(conn, _op))

def step_reactivate_blocked_for_member(conn: sqlite3.Connection, scope_id: str, session_id: str) -> int:
    """Reactivate blocked/waiting steps owned by session_id when an authority wakes or unblocks them."""
    if not (scope_id and session_id):
        return 0
    def _op() -> int:
        m = member_row(conn, scope_id, session_id)
        ids = tuple(dict.fromkeys(x for x in (session_id, str(m["child_session"]) if m else "", str(m.get("tip_session_id") or "") if m else "") if x))
        if not ids:
            return 0
        ph = ",".join("?" * len(ids))
        rows = conn.execute(
            f"SELECT step_id, escalation_json FROM steps WHERE scope_id=? AND status IN ('blocked', 'waiting') AND child_session IN ({ph})",
            (scope_id, *ids),
        ).fetchall()
        now, count = _now(), 0
        for r in rows:
            esc_raw = r["escalation_json"]
            if esc_raw:
                esc = _parse_meta(esc_raw)
                if esc.get("state") == "open" and str(esc.get("audience") or "").lower() != "human":
                    esc.update({"state": "resolved", "resolved_by": "reactivated", "resolved_ts": now, "updated_ts": now})
                    esc_raw = json.dumps(esc, ensure_ascii=False)
            cur = conn.execute(
                "UPDATE steps SET status='active', ended_ts=NULL, escalation_json=? WHERE scope_id=? AND step_id=? AND status IN ('blocked', 'waiting')",
                (esc_raw, scope_id, int(r["step_id"])),
            )
            count += int(cur.rowcount or 0)
        _resolve_non_human_escalations_tx(conn, scope_id, target_sessions=ids, by_session="reactivated", now=now, unwait=True)
        return count
    return int(_run_immediate(conn, _op))

def step_clear_assignee(conn: sqlite3.Connection, scope_id: str, step_id: int) -> bool:
    """Atomically clear assigned child_session and subagent_id before clean respawn/retry."""
    if not (scope_id and int(step_id or 0) > 0):
        return False
    return bool(_run_immediate(conn, lambda: conn.execute(
        "UPDATE steps SET child_session=NULL, subagent_id=NULL WHERE scope_id=? AND step_id=?",
        (scope_id, int(step_id)),
    ).rowcount == 1))

def step_submit(conn: sqlite3.Connection, scope_id: str, step_id: int, producer_session: str, status: str = "done",
                summary: str = "", files_changed: list[str] | None = None, evidence_refs: list[str] | None = None,
                git_tree_sha: str = "", *, attempt_override: int | None = None, escalation_reason: str = "") -> dict[str, Any]:
    def _op() -> dict[str, Any]:
        step = step_get(conn, scope_id, step_id)
        if step is None:
            raise ValueError(f"no step {step_id} in scope {scope_id!r}")
        raw = (status or "done").strip().lower()
        is_needs_info = raw in ("needs_info", "need_info", "needs-info")
        norm = "waiting" if is_needs_info else ("done" if raw in DONE_STATUSES else ("failed" if raw in FAILED_STATUSES else (raw if raw in ("waiting", "blocked", "skipped") else "")))
        if not norm:
            raise ValueError(f"invalid submit status {status!r}")
        m = member_row(conn, scope_id, producer_session) if producer_session else None
        canon = str(m["child_session"]) if m else producer_session
        step_att = max(1, int(step["attempt"] or 1))
        max_att = max(step_att, int(step["max_attempts"] or _policies.DEFAULT_MAX_ATTEMPTS))
        step_owner = str(step.get("child_session") or "")
        is_owner_followup = bool(step_owner and canon in (step_owner, producer_session) and step.get("status") == "done")
        if (
            attempt_override is not None
            and norm not in ("blocked",)
            and not is_needs_info
            and int(attempt_override) > step_att
            and (is_owner_followup or step.get("status") in ("active", "waiting"))
        ):
            attempt = min(max_att, int(attempt_override))
        else:
            attempt = step_att
        is_briefer = str(step.get("role_profile") or "").lower() in ("briefer", "librarian", "researcher") and norm == "done"
        art = artifact_add(conn, scope_id, canon, f"brief:{step.get('name') or step_id}" if is_briefer else "submit",
                           type_value="context_pack" if is_briefer else "delta", body=(summary or "")[:MAX_ARTIFACT_BODY],
                           meta={"status": norm, "files_changed": list(files_changed or []), "evidence_refs": list(evidence_refs or [])},
                           step_id=int(step_id), attempt=attempt, git_tree_sha=git_tree_sha or "")
        final_status = "waiting" if (norm == "done" and int(step["requires_verdict"] or 0) and not _has_valid_verdict(conn, scope_id, step, attempt)) else norm
        now = _now()
        if final_status in ("done", "failed", "blocked", "skipped"):
            conn.execute("UPDATE steps SET status=?, attempt=?, ended_ts=? WHERE scope_id=? AND step_id=?", (final_status, attempt, now, scope_id, int(step_id)))
        else:
            conn.execute("UPDATE steps SET status=?, attempt=? WHERE scope_id=? AND step_id=?", (final_status, attempt, scope_id, int(step_id)))
        if norm in ("done", "skipped"):
            sess_ids = tuple(dict.fromkeys(x for x in (canon, producer_session, str(m.get("tip_session_id") or "") if m else "") if x))
            _resolve_non_human_escalations_tx(conn, scope_id, step_id=int(step_id), target_sessions=sess_ids, by_session="submitted", now=now, unwait=False)
        msg_id, bseq = 0, 0
        esc_reason = (escalation_reason or "").strip()
        esc_res: dict[str, Any] | None = None
        if is_needs_info or (norm in ("waiting", "blocked") and esc_reason):
            q_txt = esc_reason or (summary or "").strip() or f"Step #{step_id} needs clarification"
            esc_res = escalation_open(
                conn,
                scope_id,
                step_id=int(step_id),
                asked_by=canon or producer_session,
                question=q_txt,
                tried=(summary or "").strip()[:1000],
            )
            msg_id = int(esc_res.get("message_id") or 0)
            bseq = int(esc_res.get("board_seq") or 0)
        elif summary.strip():
            try:
                mref = post_msg(conn, scope_id, canon, step.get("name") or _resolve_sender_name(conn, scope_id, canon, member=m), "info",
                                f"step #{step_id} ({final_status}): {summary.strip()}"[:MAX_BODY], to_session=None, parse_mentions=False)
                msg_id, bseq = int(mref), mref.board_seq
            except Exception:
                pass
        scope = scope_get(conn, scope_id)
        out: dict[str, Any] = {"ok": True, "scope_id": scope_id, "root_swarm_id": str(scope.get("root_swarm_id") or scope_id) if scope else scope_id,
                               "step_id": int(step_id), "attempt": attempt,
                               "status": final_status, "artifact_id": int(art["id"]), "gate": gate_eval(conn, scope_id, int(step_id))}
        if esc_res is not None:
            out["escalation"] = esc_res
            out["escalation_open"] = True
        if msg_id:
            out.update({"message_id": msg_id, "board_seq": bseq})
        return out
    res = _run_immediate(conn, _op)
    if not res.get("ok", True):
        return res
    _publish_scope_event(
        conn,
        "step.submitted",
        root_swarm_id=str(res.get("root_swarm_id") or scope_id),
        scope_id=scope_id,
        session_id=producer_session or "",
        payload={"step_id": int(step_id), "status": res.get("status"), "attempt": res.get("attempt")},
    )
    return res

def _has_coordinator_ancestor(conn: sqlite3.Connection, scope_id: str, scope: dict[str, Any]) -> bool:
    walk_pid = scope.get("parent_scope_id")
    seen_p: set[str] = {scope_id}
    while walk_pid and str(walk_pid) not in seen_p:
        seen_p.add(str(walk_pid))
        psc = scope_get(conn, str(walk_pid))
        if psc is None:
            break
        if int(psc.get("depth") or 0) > 0:
            return True
        if conn.execute(
            "SELECT 1 FROM roster WHERE scope_id=? AND state!='retired' AND lower(role_profile) IN ('coordinator','lead') LIMIT 1",
            (str(walk_pid),),
        ).fetchone() is not None:
            return True
        walk_pid = psc.get("parent_scope_id")
    return False


def step_retry_or_freeze(conn: sqlite3.Connection, scope_id: str, step_id: int, reason: str = "") -> dict[str, Any]:
    """Retry if attempt < max_attempts; otherwise 2-Fail Freeze (waiting + internal escalation)."""
    scope = scope_get(conn, scope_id)
    if scope is None:
        raise ValueError(f"no such scope {scope_id!r}")
    def _op() -> dict[str, Any]:
        step = step_get(conn, scope_id, step_id)
        if step is None:
            raise ValueError(f"no step {step_id} in scope {scope_id!r}")
        attempt, max_att = int(step["attempt"] or 1), int(step["max_attempts"] or 2)
        if str(step.get("status") or "") in ("blocked", "waiting"):
            return {"ok": True, "action": "hold", "scope_id": scope_id, "step_id": int(step_id), "attempt": attempt, "max_attempts": max_att, "status": str(step.get("status") or "waiting"), "reason": reason}
        if attempt < max_att:
            nxt = attempt + 1
            pkt = _parse_meta(step["work_packet_json"])
            if reason:
                pkt["last_failure"] = reason[:4000]
            conn.execute("UPDATE steps SET status='pending', attempt=?, child_session=NULL, subagent_id=NULL, started_ts=NULL, ended_ts=NULL, work_packet_json=? WHERE scope_id=? AND step_id=?",
                         (nxt, json.dumps(pkt, ensure_ascii=False), scope_id, int(step_id)))
            return {"ok": True, "action": "retry", "scope_id": scope_id, "step_id": int(step_id), "attempt": nxt, "max_attempts": max_att, "status": "pending", "reason": reason}
        root = scope_get(conn, str(scope["root_swarm_id"])) or scope
        root_owner = str(root.get("owner_session") or "")
        holder = scope.get("owner_session") or OWNER
        if scope.get("parent_scope_id"):
            parent = scope_get(conn, str(scope["parent_scope_id"]))
            if parent and parent.get("owner_session"):
                holder = str(parent["owner_session"])
        has_coord_anc = _has_coordinator_ancestor(conn, scope_id, scope)
        if scope.get("parent_scope_id") or (int(scope.get("depth") or 0) >= 2 and (has_coord_anc or (holder and holder not in (OWNER, root_owner)))):
            aud = "coordinator"
        elif holder in (OWNER, root_owner):
            aud = "primary"
        else:
            aud = "coordinator"
        now = _now()
        msg_id, bseq = 0, 0
        try:
            mref = post_msg(
                conn,
                scope_id,
                scope.get("owner_session") or "system",
                "loop-driver",
                "need_decision",
                f"Step #{step_id} frozen ({attempt}/{max_att}): {reason}"[:MAX_BODY],
                to_session=holder if holder != OWNER else None,
                audience=aud,
            )
            msg_id, bseq = int(mref), mref.board_seq
        except Exception as exc:
            _log.debug("step_retry_or_freeze post_msg skipped: %s", exc)
        esc: dict[str, Any] = {
            "state": "open", "frozen": True, "holder": holder, "audience": aud,
            "asked_by": step.get("child_session") or scope.get("owner_session") or "",
            "question": f"Step {step.get('name') or step_id} frozen after {attempt}/{max_att} attempts: {reason}"[:4000],
            "tried": reason[:4000], "created_ts": now, "updated_ts": now,
        }
        if msg_id > 0:
            esc.update({"msg_id": msg_id, "board_seq": bseq})
        conn.execute("UPDATE steps SET status='waiting', escalation_json=? WHERE scope_id=? AND step_id=?", (json.dumps(esc, ensure_ascii=False), scope_id, int(step_id)))
        out = {"ok": True, "action": "freeze", "scope_id": scope_id, "step_id": int(step_id), "attempt": attempt, "max_attempts": max_att, "status": "waiting", "holder": holder, "audience": aud, "reason": reason, "escalated": True}
        if msg_id > 0:
            out.update({"message_id": msg_id, "board_seq": bseq})
        return out
    return _run_immediate(conn, _op)

# ── Evidence, Verdicts & Gates ───────────────────────────────────────────────
def evidence_record(conn: sqlite3.Connection, scope_id: str, step_id: int, attempt: int,
                    session_id: str, command: str, returncode: int, git_tree_sha: str = "") -> dict[str, Any]:
    sid_int = int(step_id or 0)
    if sid_int == 0 and not (session_id or "").strip():
        raise ValueError("session_id is required when step_id == 0")
    m = member_row(conn, scope_id, session_id) if session_id else None
    canon = str(m["child_session"]) if m else session_id
    slug = "evidence:" + hashlib.sha1((command or "").encode("utf-8")).hexdigest()[:8]
    return artifact_add(conn, scope_id, canon, slug, type_value="evidence", body=f"$ {command}\nexit={int(returncode)}"[:MAX_ARTIFACT_BODY],
                        meta={"command": command, "returncode": int(returncode), "valid": True},
                        step_id=sid_int, attempt=max(1, int(attempt or 1)), git_tree_sha=(git_tree_sha or "").strip())

def evidence_invalidate(conn: sqlite3.Connection, scope_id: str, step_id: int, attempt: int,
                        new_tree_sha: str = "", *, force: bool = False, session_id: str = "", producer_session: str = "") -> int:
    """Invalidate prior attempt evidence when files are mutated after a test run; step_id==0 requires producer match."""
    sid_int = int(step_id or 0)
    prod = (producer_session or session_id or "").strip()
    if sid_int == 0 and not prod:
        return 0
    def _op() -> int:
        sql = "SELECT id, git_tree_sha, meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND attempt=? AND type='evidence'"
        params: list[Any] = [scope_id, sid_int, max(1, int(attempt or 1))]
        if prod:
            m = member_row(conn, scope_id, prod)
            canon = str(m["child_session"]) if m else prod
            sql += " AND producer_session IN (?, ?)"
            params.extend([canon, prod])
        rows = conn.execute(sql, params).fetchall()
        now, count = _now(), 0
        for r in rows:
            if not force and new_tree_sha and (r["git_tree_sha"] or "") == new_tree_sha:
                continue
            meta = _parse_meta(r["meta_json"])
            if meta.get("valid") is False:
                continue
            meta.update({"valid": False, "stale": True, "invalidated_by_tree": new_tree_sha, "invalidated_ts": now})
            conn.execute("UPDATE artifacts SET meta_json=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), int(r["id"])))
            count += 1
        return count
    return int(_run_immediate(conn, _op))

def verdict_record(conn: sqlite3.Connection, scope_id: str, step_id: int, attempt: int,
                   judge_session: str, verdict: str, body: str = "", evidence_refs: list[str] | None = None, *, standalone: bool = False) -> dict[str, Any]:
    """Record PASS/FAIL verdict; allows can_judge roles (verifier/auditor) while enforcing anti-self-judge."""
    word = str(verdict or "").strip().upper()
    if word not in ("PASS", "FAIL") or not judge_session:
        raise ValueError("verdict (PASS|FAIL) and judge_session are required")
    def _op() -> dict[str, Any]:
        scope, step = scope_get(conn, scope_id), step_get(conn, scope_id, step_id)
        if scope is None or step is None:
            raise ValueError(f"missing scope or step {step_id}")
        jm = member_row(conn, scope_id, judge_session)
        canon = str(jm["child_session"]) if jm else judge_session
        step_role = str(step.get("role_profile") or "").lower()
        step_can_judge = bool(step_role in ("verifier", "auditor", "breaker") or (step_role in _policies.ROLE_PROFILES and _policies.resolve_role_profile(step_role).can_judge))
        is_standalone_verifier = bool(standalone and step_can_judge)
        if canon == (scope.get("owner_session") or "") or (not is_standalone_verifier and canon == (step.get("child_session") or "")):
            raise ValueError("judge cannot be step author or scope owner_session")
        j_role = str(jm.get("role_profile") or "").lower() if jm else ""
        if j_role and j_role in _policies.ROLE_PROFILES and not _policies.resolve_role_profile(j_role).can_judge:
            raise ValueError(f"{j_role} cannot judge verdicts")
        bad_delta = conn.execute(
            "SELECT 1 FROM artifacts a LEFT JOIN steps s ON a.scope_id=s.scope_id AND a.step_id=s.step_id"
            " WHERE a.scope_id=? AND a.producer_session IN (?, ?) AND a.type='delta'"
            " AND a.name NOT LIKE 'report:%'"
            " AND ((?=0 AND a.step_id=?) OR COALESCE(lower(s.role_profile), 'coder') NOT IN ('verifier', 'auditor', 'breaker'))"
            " LIMIT 1",
            (scope_id, canon, judge_session, 1 if is_standalone_verifier else 0, int(step_id)),
        ).fetchone()
        if bad_delta is not None:
            raise ValueError("judge produced a write delta artifact in this scope")
        att = max(1, int(attempt or step["attempt"] or 1))
        art = artifact_add(conn, scope_id, canon, "verdict", type_value="verdict", body=(body or word)[:MAX_ARTIFACT_BODY],
                           meta={"verdict": word, "evidence_refs": list(evidence_refs or [])}, step_id=int(step_id), attempt=att)
        msg_ref = post_msg(conn, scope_id, canon, _resolve_sender_name(conn, scope_id, canon, scope=scope, member=jm), "verdict",
                           f"{word}: {(body or '').strip()}"[:MAX_BODY], verdict_of_step=int(step_id), verdict_of_attempt=att)
        now = _now()
        if word == "PASS" and step["status"] in ("active", "waiting"):
            conn.execute("UPDATE steps SET status='done', ended_ts=? WHERE scope_id=? AND step_id=?", (now, scope_id, int(step_id)))
        elif word == "FAIL" and step["status"] in ("done", "waiting"):
            conn.execute("UPDATE steps SET status='failed', ended_ts=? WHERE scope_id=? AND step_id=?", (now, scope_id, int(step_id)))
        return {"ok": True, "scope_id": scope_id, "step_id": int(step_id), "attempt": att,
                "verdict": word, "judge_session": canon, "artifact_id": int(art["id"]),
                "message_id": int(msg_ref), "board_seq": msg_ref.board_seq}
    return _run_immediate(conn, _op)


def _has_valid_verdict(conn: sqlite3.Connection, scope_id: str, step: dict[str, Any], attempt: int) -> bool:
    scope = scope_get(conn, scope_id)
    owner, author = (scope.get("owner_session") or "") if scope else "", step.get("child_session") or ""
    step_role = str(step.get("role_profile") or "").lower()
    step_can_judge = bool(
        step_role in ("verifier", "auditor", "breaker")
        or (step_role in _policies.ROLE_PROFILES and _policies.resolve_role_profile(step_role).can_judge)
    )
    for r in conn.execute(
        "SELECT producer_session, meta_json, body FROM artifacts WHERE scope_id=? AND step_id=? AND attempt>=? AND type='verdict' ORDER BY attempt DESC, version DESC, id DESC",
        (scope_id, int(step["step_id"]), attempt),
    ).fetchall():
        prod = str(r["producer_session"] or "")
        if not prod or prod == owner or (not step_can_judge and prod == author):
            continue
        v = str(_parse_meta(r["meta_json"]).get("verdict") or "").upper()
        if not v and (r["body"] or "").strip().upper().startswith("PASS"):
            v = "PASS"
        return v == "PASS"
    return False

_CD_PREFIX_RE = re.compile(r"^\s*(?:cd(?:\s+/d)?|pushd|Set-Location)\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+))\s*(?:&&|;)\s*", re.IGNORECASE)
_TAIL_PIPE_RE = re.compile(r"\s*\|\s*(?:tail|head|Select-Object)\b.*$", re.IGNORECASE)
_NODE_TEST_DIR_RE = re.compile(r"\b(node\s+--test)\s+(?:\./)?tests/?(?=\s|$)", re.IGNORECASE)

def _norm_cmd(text: Any) -> str:
    return " ".join(re.sub(r"""["'`]""", "", str(text or "")).split())

def _extract_cd_dir_and_clean(text: Any) -> tuple[str, str]:
    s = str(text or "").strip()
    cd_dir = ""
    while True:
        m = _CD_PREFIX_RE.match(s)
        if not m:
            break
        raw_d = next((g for g in m.groups() if g), "")
        if raw_d:
            cd_dir = raw_d.replace("\\", "/").rstrip("/")
        s = s[m.end():].strip()
    for _ in range(3):
        s2 = _TAIL_PIPE_RE.sub("", s).strip()
        s2 = re.sub(r"\s+2>&1\b", "", s2).strip()
        if s2 == s:
            break
        s = s2
    return cd_dir, _norm_cmd(s)

def _strip_cd_base(cmd_text: str, base_dir: str) -> str:
    norm = cmd_text.replace("\\", "/")
    if base_dir:
        pref = re.escape(base_dir.rstrip("/") + "/")
        norm = re.sub(rf"(^|\s)(?:\./)?{pref}", r"\1", norm, flags=re.IGNORECASE if os.name == "nt" else 0)
    return re.sub(r"(^|\s)\./", r"\1", norm)

def _cmd_satisfies(need_cmd: str, ran_cmd: str) -> bool:
    """Match expected acceptance_cmd against executed command, stripping cd/tail/head/2>&1 and resolving cd base paths."""
    need_raw = _norm_cmd(need_cmd)
    if not need_raw:
        return True
    ran_raw = _norm_cmd(ran_cmd)
    if not ran_raw:
        return False
    if need_raw in ran_raw:
        return True
    need_dir, need = _extract_cd_dir_and_clean(need_cmd)
    ran_dir, ran = _extract_cd_dir_and_clean(ran_cmd)
    if not need:
        return True
    if need in ran:
        return True
    need_slash, ran_slash = need.replace("\\", "/"), ran.replace("\\", "/")
    if need_slash in ran_slash:
        return True
    if ran_dir or need_dir:
        base_dir = ran_dir or need_dir
        n_rel = _strip_cd_base(need_slash, base_dir)
        r_rel = _strip_cd_base(ran_slash, base_dir)
        cmp_n, cmp_r = (n_rel.lower(), r_rel.lower()) if os.name == "nt" else (n_rel, r_rel)
        if cmp_n in cmp_r:
            return True
    need_nt = _NODE_TEST_DIR_RE.sub(r"\1", need)
    return bool(need_nt != need and need_nt in ran)

def gate_eval(conn: sqlite3.Connection, scope_id: str, step_id: int) -> dict[str, Any]:
    """Evaluate step gate allowing >= step.attempt evidence/verdicts while enforcing tree SHA and invalidation."""
    step = step_get(conn, scope_id, step_id)
    if step is None:
        return {"ok": False, "step_id": int(step_id), "reason": "step not found"}
    attempt = int(step["attempt"] or 1)
    if step["status"] in ("skipped", "failed", "blocked"):
        return {"ok": step["status"] == "skipped", "step_id": int(step_id), "attempt": attempt, "reason": step["status"]}
    delta = conn.execute(
        "SELECT git_tree_sha FROM artifacts WHERE scope_id=? AND step_id=? AND attempt>=? AND type='delta'"
        " ORDER BY attempt DESC, version DESC, id DESC LIMIT 1",
        (scope_id, int(step_id), attempt),
    ).fetchone()
    expected_sha = (delta["git_tree_sha"] if delta else "") or ""
    ev_rows = conn.execute(
        "SELECT attempt, producer_session, name, git_tree_sha, meta_json FROM artifacts"
        " WHERE scope_id=? AND step_id=? AND attempt>=? AND type='evidence'"
        " ORDER BY attempt DESC, version DESC, id DESC",
        (scope_id, int(step_id), attempt),
    ).fetchall()
    need_raw, evidence_ok, ev_reason = (step.get("evidence_cmd") or "").strip(), True, ""
    step_prof = _policies.resolve_role_profile(str(step.get("role_profile") or ""))
    is_ro_no_cmd = (not step_prof.allow_write_by_default) and (not need_raw)
    if need_raw or (ev_rows and not is_ro_no_cmd):
        evidence_ok = False
        latest_by_cmd: dict[tuple[str, str], sqlite3.Row] = {}
        for r in ev_rows:
            key = (str(r["producer_session"] or ""), str(r["name"] or ""))
            if key not in latest_by_cmd:
                latest_by_cmd[key] = r
        for r in latest_by_cmd.values():
            meta = _parse_meta(r["meta_json"])
            if meta.get("valid") is False or int(meta.get("returncode", -1)) != 0:
                continue
            if need_raw and not _cmd_satisfies(need_raw, meta.get("command") or ""):
                continue
            if expected_sha and (r["git_tree_sha"] or "").strip() != expected_sha:
                continue
            evidence_ok = True
            break
        if not evidence_ok:
            ev_reason = f"missing valid exit=0 evidence for attempt {attempt}" + (f" matching tree {expected_sha[:8]}" if expected_sha else "")
    verdict_ok = _has_valid_verdict(conn, scope_id, step, attempt) if int(step["requires_verdict"] or 0) else True
    verdict_reason = "" if verdict_ok else f"missing PASS verdict for attempt {attempt}"
    reasons = [x for x in (ev_reason, verdict_reason) if x]
    return {"ok": evidence_ok and verdict_ok, "step_id": int(step_id), "attempt": attempt, "status": step["status"],
            "evidence_ok": evidence_ok, "verdict_ok": verdict_ok, "expected_tree_sha": expected_sha,
            "reason": "; ".join(reasons) if reasons else "verified"}

# ── Messages, Mentions & Bounded Inbox ───────────────────────────────────────
def _roster_names(conn: sqlite3.Connection, scope_id: str) -> dict[str, str]:
    names = {str(r["role_name"] or "").strip().lower(): str(r["child_session"])
             for r in conn.execute("SELECT role_name, child_session FROM roster WHERE scope_id=? AND state!='retired'", (scope_id,))
             if (r["role_name"] or "").strip()}
    scope = scope_get(conn, scope_id)
    if scope:
        if scope.get("owner_session"):
            if int(scope.get("depth") or 0) > 0:
                names.setdefault("coordinator", str(scope["owner_session"]))
                names.setdefault("lead", str(scope["owner_session"]))
            else:
                names.setdefault("primary", str(scope["owner_session"]))
                names.setdefault("owner", str(scope["owner_session"]))
        root = scope_get(conn, str(scope["root_swarm_id"]))
        if root and root.get("owner_session"):
            names.setdefault("primary", str(root["owner_session"]))
            names.setdefault("owner", str(root["owner_session"]))
    return names

def _parse_mentions(text: str, names: dict[str, str]) -> tuple[list[str], bool, str]:
    """Extract (sessions, broadcast, channel) from @name, @group, @all, @#channel."""
    found, broadcast, channel, body = [], False, "", text or ""
    for i, ch in enumerate(body):
        if ch != "@" or (i and (body[i - 1].isalnum() or body[i - 1] in "_-")):
            continue
        rest = body[i + 1 :]
        token = "#" if rest.startswith("#") else ""
        for nxt in (rest[1:] if token else rest):
            if not (nxt.isalnum() or nxt in "_-"):
                break
            token += nxt
        token = token.lower()
        if token.startswith("#") and token[1:] and not channel:
            channel = token[1:]
        elif token == "all":
            broadcast = True
        elif token in names:
            found.append(names[token])
        elif token:
            found.extend(sid for n, sid in names.items() if n.startswith(token + "-") and n[len(token) + 1 :].isdigit())
    return list(dict.fromkeys(found)), broadcast, channel


parse_mentions = _parse_mentions


def _resolve_sender_name(
    conn: sqlite3.Connection,
    scope_id: str,
    session_id: str,
    *,
    scope: dict[str, Any] | None = None,
    member: dict[str, Any] | None = None,
) -> str:
    """Resolve human-readable sender label from roster or scope owner before [-8:] fallback."""
    sid = (session_id or "").strip()
    if not sid:
        return "system"
    m = member if member is not None else member_row(conn, scope_id, sid)
    if m and (m.get("role_name") or "").strip():
        return str(m["role_name"]).strip()
    sc = scope if scope is not None else scope_get(conn, scope_id)
    if sc:
        if sid == str(sc.get("owner_session") or ""):
            return "coordinator" if int(sc.get("depth") or 0) > 0 else "primary"
        root_id = str(sc.get("root_swarm_id") or "")
        if root_id and root_id != scope_id:
            root = scope_get(conn, root_id)
            if root and sid == str(root.get("owner_session") or ""):
                return "primary"
        if sc.get("parent_scope_id"):
            parent = scope_get(conn, str(sc["parent_scope_id"]))
            if parent and sid == str(parent.get("owner_session") or ""):
                return "coordinator" if int(parent.get("depth") or 0) > 0 else "primary"
        if root_id:
            tm = roster_find_in_tree(conn, root_id, sid)
            if tm and (tm.get("role_name") or "").strip():
                return str(tm["role_name"]).strip()
    return sid[-8:]


class MsgRef(int):
    """int subclass holding internal message id while exposing per-root board_seq and dict access."""
    board_seq: int

    def __new__(cls, msg_id: int, board_seq: int = 0) -> "MsgRef":
        obj = super().__new__(cls, int(msg_id))
        obj.board_seq = int(board_seq or msg_id)
        return obj

    @property
    def id(self) -> int:
        return int(self)

    def __getitem__(self, key: str) -> int:
        if key == "id":
            return int(self)
        if key == "board_seq":
            return self.board_seq
        raise KeyError(key)

    def get(self, key: str, default: Any = None) -> Any:
        if key == "id":
            return int(self)
        if key == "board_seq":
            return self.board_seq
        return default

    def __contains__(self, key: object) -> bool:
        return key in ("id", "board_seq")


def board_seq_for_msg(conn: sqlite3.Connection, msg_id: int) -> int:
    """Return per-root board_seq for an internal message id."""
    if int(msg_id or 0) <= 0:
        return 0
    row = conn.execute("SELECT board_seq FROM messages WHERE id=?", (int(msg_id),)).fetchone()
    return int(row["board_seq"] or msg_id) if row else 0


def board_head_seq(conn: sqlite3.Connection, scope_id: str) -> int:
    """Return highest per-root board_seq (1..N) across a swarm tree."""
    sc = scope_get(conn, scope_id)
    root_id = str(sc.get("root_swarm_id") or scope_id) if sc else scope_id
    row = conn.execute(
        "SELECT COALESCE(MAX(CASE WHEN m.board_seq>0 THEN m.board_seq ELSE m.id END), 0) AS n"
        " FROM messages m LEFT JOIN scopes s ON m.scope_id=s.scope_id"
        " WHERE COALESCE(NULLIF(s.root_swarm_id, ''), m.scope_id)=?",
        (root_id,),
    ).fetchone()
    return int(row["n"]) if row else 0


# ── CAS Multi-Modal Blob Vault ───────────────────────────────────────────────
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_EXT_RE = re.compile(r"^\.[a-z0-9]{1,10}$")

def _safe_blob_root(scope_or_root_id: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", str(scope_or_root_id or "").strip()).replace("..", "_").strip("._-")
    return (clean[:96] or "default")

def _conn_db_path(conn: sqlite3.Connection) -> str | None:
    try:
        for _seq, name, filename in conn.execute("PRAGMA database_list").fetchall():
            if str(name) == "main":
                fpath = str(filename or "").strip()
                if fpath:
                    return fpath
                return str(Path(tempfile.gettempdir()) / "hermes-swarm-mem-blobs" / "swarm_bus.db")
    except Exception:
        pass
    return None

def blob_vault_dir(scope_or_root_id: str, db_path: str | os.PathLike[str] | None = None, *, owner_session: str = "") -> Path:
    """Return confined CAS blob vault directory (per-owner partition when owner_session is supplied, else <db_dir>/blobs/<safe_root>)."""
    own = str(owner_session or "").strip()
    if own:
        return blob_root_for_owner(own, scope_or_root_id, db_path)
    base_p = Path(os.fspath(db_path)).resolve() if db_path is not None else Path(_default_db_path()).resolve()
    db_dir = base_p if base_p.is_dir() else base_p.parent
    blobs_root = (db_dir / "blobs").resolve()
    vault = (blobs_root / _safe_blob_root(scope_or_root_id)).resolve()
    if not vault.is_relative_to(blobs_root):
        raise ValueError("invalid blob vault path")
    return vault

def _safe_blob_ext(raw_ext: str, default: str = ".bin") -> str:
    cleaned = "." + re.sub(r"[^a-z0-9]", "", str(raw_ext or "").strip().lower().lstrip("."))[:10]
    return cleaned if _SAFE_EXT_RE.match(cleaned) else default

def _is_utf8_text(sample: bytes) -> bool:
    if not sample or b"\x00" in sample:
        return False
    try:
        sample.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False

def _detect_blob_mime_ext(data: bytes, *, filename: str = "", default_ext: str = ".txt", default_mime: str = "text/plain") -> tuple[str, str]:
    head = data[:64]
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", ".gif"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp", ".webp"
    if head.startswith(b"%PDF-"):
        return "application/pdf", ".pdf"
    src_ext = _safe_blob_ext(Path(filename).suffix, "") if filename else _safe_blob_ext(default_ext, "")
    if src_ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico"):
        return ("text/plain", ".txt") if _is_utf8_text(data[:4096]) else ("application/octet-stream", ".bin")
    if src_ext == ".svg":
        return "image/svg+xml", ".svg"
    if src_ext in (".diff", ".patch"):
        return "text/x-diff", src_ext
    if src_ext in (".md", ".markdown"):
        return "text/markdown", src_ext
    if src_ext == ".json":
        return "application/json", ".json"
    if src_ext in (".log", ".txt", ".csv", ".py", ".js", ".mjs", ".ts", ".css", ".html", ".xml", ".yaml", ".yml", ".toml", ".ini"):
        guessed, _ = mimetypes.guess_type("x" + src_ext)
        return guessed or "text/plain", src_ext
    if _is_utf8_text(data[:4096]):
        return (default_mime or "text/plain"), (src_ext or _safe_blob_ext(default_ext, ".txt"))
    return (default_mime or "application/octet-stream"), (src_ext or _safe_blob_ext(default_ext, ".bin"))

def _infer_blob_kind(explicit_kind: str, mime: str, safe_ext: str, name: str) -> str:
    k = (explicit_kind or "").strip().lower()
    if k in ARTIFACT_TYPES:
        return k
    if mime in ("image/png", "image/jpeg", "image/gif", "image/webp", "image/svg+xml"):
        return "screenshot" if any(tok in (name or "").lower() for tok in ("shot", "screen", "preview")) else "image"
    if safe_ext in (".diff", ".patch"):
        return "diff"
    if safe_ext == ".log":
        return "log"
    if safe_ext in (".md", ".markdown"):
        return "report"
    return "file"

def blob_resolve(scope_or_root_id: str, sha256: str, *, db_path: str | os.PathLike[str] | None = None, owner_session: str = "") -> Path | None:
    """Resolve a CAS sha256 inside the confined blob vault, returning None on traversal or missing blob."""
    clean_sha = str(sha256 or "").strip().lower()
    if not _HEX64_RE.match(clean_sha):
        return None
    vault = blob_vault_dir(scope_or_root_id, db_path=db_path, owner_session=owner_session)
    if not vault.is_dir():
        return None
    vault_res = vault.resolve()
    for cand in sorted(vault_res.glob(f"{clean_sha}*")):
        if cand.name != clean_sha and not cand.name.startswith(clean_sha + "."):
            continue
        if cand.is_symlink():
            continue
        try:
            rp = cand.resolve(strict=True)
        except OSError:
            continue
        if rp.is_file() and rp.is_relative_to(vault_res):
            return rp
    return None

def blob_path_for_uri(uri: str, *, db_path: str | os.PathLike[str] | None = None, owner_session: str = "") -> Path | None:
    """Resolve a swarm-blob://<root_or_scope>/<sha256> URI cleanly inside the confined blob vault."""
    raw = str(uri or "").strip()
    if not raw.startswith("swarm-blob://"):
        return None
    rest = raw[len("swarm-blob://"):]
    if not rest or "\\" in rest or "?" in rest or "#" in rest:
        return None
    parts = rest.split("/")
    if len(parts) != 2:
        return None
    root_part, sha_tail = parts[0].strip(), parts[1].strip()
    if not root_part or root_part in (".", "..") or not sha_tail:
        return None
    clean_sha = sha_tail.split(".", 1)[0].strip().lower()
    if not _HEX64_RE.match(clean_sha):
        return None
    return blob_resolve(root_part, clean_sha, db_path=db_path, owner_session=owner_session)

def _write_cas_blob(raw_bytes: bytes, scope_or_root_id: str, *, mime: str, safe_ext: str, kind: str, name: str, caption: str, db_path: str | os.PathLike[str] | None = None, owner_session: str = "") -> dict[str, Any]:
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    safe_root = _safe_blob_root(scope_or_root_id)
    vault = blob_vault_dir(scope_or_root_id, db_path=db_path, owner_session=owner_session)
    vault.mkdir(parents=True, exist_ok=True)
    vault_res = vault.resolve()
    existing = blob_resolve(scope_or_root_id, sha256, db_path=db_path, owner_session=owner_session)
    if existing is not None:
        dest = existing
    else:
        dest = (vault_res / f"{sha256}{safe_ext}").resolve()
        if not dest.is_relative_to(vault_res):
            raise ValueError("invalid CAS target path")
        tmp = vault_res / f".tmp-{uuid.uuid4().hex}"
        try:
            with open(tmp, "wb") as fh:
                fh.write(raw_bytes)
            os.replace(tmp, dest)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    clean_name = Path(name or f"{sha256[:12]}{safe_ext}").name[:128] or f"{sha256[:12]}{safe_ext}"
    return {
        "sha256": sha256,
        "kind": _infer_blob_kind(kind, mime, safe_ext, clean_name),
        "name": clean_name,
        "mime": mime,
        "bytes": len(raw_bytes),
        "path": str(dest),
        "uri": f"swarm-blob://{safe_root}/{sha256}",
        "caption": (caption or "")[:500],
    }

def blob_store_bytes(
    data: bytes,
    scope_or_root_id: str,
    *,
    ext: str = ".txt",
    kind: str = "report",
    name: str = "",
    mime: str = "text/plain",
    caption: str = "",
    db_path: str | os.PathLike[str] | None = None,
    owner_session: str = "",
) -> dict[str, Any]:
    """Store raw bytes in CAS blob vault with magic-byte verification."""
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError("data must be bytes")
    raw = bytes(data)
    if len(raw) > _BLOB_MAX_BYTES:
        raise ValueError(f"blob exceeds max size {_BLOB_MAX_BYTES} bytes")
    det_mime, det_ext = _detect_blob_mime_ext(raw, filename=name or f"blob{ext}", default_ext=ext or ".txt", default_mime=mime or "text/plain")
    return _write_cas_blob(
        raw,
        scope_or_root_id,
        mime=det_mime,
        safe_ext=det_ext,
        kind=kind,
        name=name,
        caption=caption,
        db_path=db_path,
        owner_session=owner_session,
    )

def blob_store_file(
    src_path: str | os.PathLike[str],
    scope_or_root_id: str,
    *,
    kind: str = "",
    name: str = "",
    caption: str = "",
    db_path: str | os.PathLike[str] | None = None,
    owner_session: str = "",
) -> dict[str, Any]:
    """Safely store a regular non-symlink file in the CAS blob vault with magic-byte image detection."""
    raw_p = Path(os.fspath(src_path))
    if raw_p.is_symlink():
        raise ValueError(f"refusing symlink source for blob_store_file: {src_path!r}")
    resolved = raw_p.resolve(strict=True)
    st = resolved.stat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"blob source is not a regular file: {src_path!r}")
    if st.st_size > _BLOB_MAX_BYTES:
        raise ValueError(f"blob exceeds max size {_BLOB_MAX_BYTES} bytes")
    raw = resolved.read_bytes()
    det_mime, det_ext = _detect_blob_mime_ext(raw, filename=resolved.name, default_ext=resolved.suffix or ".bin", default_mime="application/octet-stream")
    return _write_cas_blob(
        raw,
        scope_or_root_id,
        mime=det_mime,
        safe_ext=det_ext,
        kind=kind,
        name=name or resolved.name,
        caption=caption,
        db_path=db_path,
        owner_session=owner_session,
    )


def _normalize_attachments(raw: Any) -> list[dict[str, Any]]:
    if not raw or not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        desc: dict[str, Any] = {}
        for k in ("artifact_id", "sha256", "kind", "name", "mime", "bytes", "path", "uri", "caption"):
            if k in item and item[k] not in (None, ""):
                desc[k] = int(item[k]) if k in ("artifact_id", "bytes") else str(item[k])
        if desc:
            out.append(desc)
    return out


def post_msg(conn: sqlite3.Connection, scope_id: str, sender_session: str, sender_name: str, kind: str, body: str,
             *, to_session: str | None = None, channel: str = DEFAULT_CHANNEL, verdict_of_step: int = 0,
             verdict_of_attempt: int = 0, audience: str = "", parse_mentions: bool = True,
             attachments: list[dict[str, Any]] | None = None, reply_to: int = 0, thread_id: str = "",
             urgency: str = "normal", pin: bool = False, wake_target: bool = True) -> MsgRef:
    if kind not in MESSAGE_KINDS:
        raise ValueError(f"kind must be one of {', '.join(MESSAGE_KINDS)}")
    att_list = _normalize_attachments(attachments)
    raw_body = (body or "").strip()
    if not raw_body and not att_list:
        raise ValueError("body is required when no attachments are provided")
    if not raw_body and att_list:
        names = ", ".join(str(a.get("name") or a.get("kind") or "attachment") for a in att_list[:4])
        raw_body = f"Attached {len(att_list)} item(s): {names}"
    aud = (audience or "").strip().lower()
    if aud not in AUDIENCES:
        raise ValueError(f"invalid audience {audience!r}")
    urg = (urgency or "normal").strip().lower()
    if urg not in URGENCIES:
        raise ValueError(f"invalid urgency {urgency!r}")
    reply_id = max(0, int(reply_to or 0))
    req_thread = (thread_id or "").strip()[:128]
    pinned_int = 1 if pin else 0
    wake_exempt_int = 0 if wake_target else 1
    def _op() -> tuple[MsgRef, str, str | None, list[dict[str, Any]]]:
        scope = scope_get(conn, scope_id)
        if scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        root_id = str(scope.get("root_swarm_id") or scope_id)
        stored_body = raw_body
        local_atts = [dict(a) for a in att_list]
        if len(raw_body) > MAX_BODY:
            spill_desc = blob_store_bytes(
                raw_body.encode("utf-8", errors="replace"),
                root_id,
                ext=".md",
                kind="report",
                name="message_full.md",
                mime="text/markdown",
                caption=f"Full message body ({len(raw_body)} chars)",
                db_path=_conn_db_path(conn),
            )
            local_atts.append(spill_desc)
            keep_n = max(64, MAX_BODY - 180)
            stored_body = raw_body[:keep_n].rstrip() + f"\n\n[Body truncated at {keep_n} chars; full {len(raw_body)} chars stored in CAS {spill_desc['sha256'][:12]}]"
        chan = normalise_channel(channel)
        sm = member_row(conn, scope_id, sender_session) if sender_session else None
        sender_ids = {x for x in (sender_session, str(sm["child_session"]) if sm else "") if x}
        if parse_mentions:
            named, _b, named_chan = _parse_mentions(stored_body, _roster_names(conn, scope_id))
            named = [x for x in named if x not in sender_ids]
        else:
            named, named_chan = [], ""
        if named_chan and chan == DEFAULT_CHANNEL:
            chan = normalise_channel(named_chan)
        target = to_session or (named[0] if named else None)
        if target:
            tm = member_row(conn, scope_id, target)
            if tm is not None:
                if tm.get("state") == STATE_RETIRED:
                    raise ValueError(f"addressee {target!r} is retired in scope {scope_id!r}")
                target = str(tm["child_session"])
            else:
                root = scope_get(conn, str(scope["root_swarm_id"]))
                parent = scope_get(conn, str(scope["parent_scope_id"])) if scope.get("parent_scope_id") else None
                owners = {x for x in (scope.get("owner_session"), root.get("owner_session") if root else None, parent.get("owner_session") if parent else None) if x}
                if target not in owners:
                    raise ValueError(f"addressee {target!r} is not a live member of scope {scope_id!r}")
        eff_thread = req_thread
        if reply_id > 0 and not eff_thread:
            prow = conn.execute(
                "SELECT id, board_seq, thread_id FROM messages WHERE scope_id=? AND (id=? OR board_seq=?) ORDER BY (id=?) DESC LIMIT 1",
                (scope_id, reply_id, reply_id, reply_id),
            ).fetchone()
            if prow is not None:
                eff_thread = str(prow["thread_id"] or "").strip()[:128] or f"thread-{int(prow['board_seq'] or prow['id'])}"
            else:
                eff_thread = f"thread-{reply_id}"
        now = _now()
        bseq_row = conn.execute(
            "SELECT COALESCE(MAX(m.board_seq), 0) AS n FROM messages m LEFT JOIN scopes s ON m.scope_id=s.scope_id"
            " WHERE COALESCE(NULLIF(s.root_swarm_id, ''), m.scope_id)=?",
            (root_id,),
        ).fetchone()
        bseq = int(bseq_row["n"] if bseq_row else 0) + 1
        msg_id = int(conn.execute(
            "INSERT INTO messages(scope_id, sender_session, sender_name, kind, body, to_session, channel, verdict_of_step, verdict_of_attempt, ts, audience, board_seq, attachments_json, reply_to, thread_id, urgency, pinned, wake_exempt)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (scope_id, sender_session or "", (sender_name or "")[:128], kind, stored_body, target, chan,
             int(verdict_of_step or 0), int(verdict_of_attempt or 0), now, aud, bseq,
             json.dumps(local_atts, ensure_ascii=False), reply_id, eff_thread, urg, pinned_int, wake_exempt_int),
        ).lastrowid or 0)
        art_producer = sender_session or str(scope.get("owner_session") or "") or "system"
        atts_changed = False
        for idx, desc in enumerate(local_atts):
            if "artifact_id" not in desc and any(desc.get(k) for k in ("sha256", "path", "uri", "name")):
                akind = str(desc.get("kind") or "file").strip().lower()
                if akind not in ARTIFACT_TYPES:
                    akind = "file"
                aname = str(desc.get("name") or f"attachment-{msg_id}-{idx}")[:128]
                art = artifact_add(
                    conn,
                    scope_id,
                    art_producer,
                    aname,
                    type_value=akind,
                    body=str(desc.get("caption") or "")[:MAX_ARTIFACT_BODY],
                    meta={"source": "message", "message_id": msg_id, "path": str(desc.get("path") or ""), "caption": str(desc.get("caption") or "")},
                    step_id=0,
                    attempt=1,
                    mime_type=str(desc.get("mime") or ""),
                    byte_size=int(desc.get("bytes") or 0),
                    sha256=str(desc.get("sha256") or ""),
                    uri=str(desc.get("uri") or ""),
                    message_id=msg_id,
                )
                desc["artifact_id"] = int(art["id"])
                if art.get("name"):
                    desc["name"] = str(art["name"])
                atts_changed = True
        if atts_changed:
            conn.execute("UPDATE messages SET attachments_json=? WHERE id=?", (json.dumps(local_atts, ensure_ascii=False), msg_id))
        if str(scope.get("state") or "open") != "open":
            conn.execute(
                "DELETE FROM messages WHERE scope_id=? AND NOT (kind='need_decision' AND resolved_ts IS NULL)"
                " AND id NOT IN (SELECT id FROM messages WHERE scope_id=? ORDER BY id DESC LIMIT ?)",
                (scope_id, scope_id, RETAIN_MESSAGES),
            )
        if sender_session:
            conn.execute("UPDATE roster SET last_seen_ts=? WHERE scope_id=? AND (child_session=? OR (tip_session_id!='' AND tip_session_id=?))",
                         (now, scope_id, sender_session, sender_session))
        return MsgRef(msg_id, bseq), root_id, target, local_atts
    ref, root_id, target, final_atts = _run_immediate(conn, _op)
    _publish_scope_event(
        conn,
        "board.post",
        root_swarm_id=root_id,
        scope_id=scope_id,
        session_id=sender_session or "",
        payload={
            "scope_id": scope_id,
            "message_id": int(ref),
            "board_seq": ref.board_seq,
            "kind": kind,
            "sender_name": (sender_name or "")[:128],
            "to_session": target,
            "audience": aud,
            "urgency": urg,
            "pinned": bool(pinned_int),
            "wake_exempt": bool(wake_exempt_int),
            "reply_to": reply_id,
            "attachments": final_atts,
        },
    )
    return ref

def mark_steer_delivered(conn: sqlite3.Connection, scope_id: str, msg_ids: list[int]) -> int:
    if not msg_ids:
        return 0
    return int(_run_immediate(conn, lambda: int(conn.execute(
        f"UPDATE messages SET steer_delivered_ts=COALESCE(steer_delivered_ts, ?) WHERE scope_id=? AND kind='steer' AND id IN ({','.join('?' * len(msg_ids))})",
        (_now(), scope_id, *[int(x) for x in msg_ids]),
    ).rowcount or 0)))

def unread_mentions_for(conn: sqlite3.Connection, scope_id: str, session_id: str, *, after_seq: int = 0, include_broadcast: bool = False) -> list[dict[str, Any]]:
    """Return unread direct/@mention messages for session_id (excludes @all unless include_broadcast=True)."""
    if not (scope_id and session_id):
        return []
    m = member_row(conn, scope_id, session_id)
    canon = str(m["child_session"]) if m else session_id
    tip = str(m.get("tip_session_id") or "") if m else ""
    ids = tuple(dict.fromkeys(x for x in (canon, session_id, tip) if x))
    ph = ",".join("?" * len(ids))
    cur_row = conn.execute(f"SELECT COALESCE(MAX(last_read), 0) AS n FROM cursors WHERE scope_id=? AND child_session IN ({ph})", (scope_id, *ids)).fetchone()
    floor = max(int(after_seq or 0), int(cur_row["n"]) if cur_row else 0, int(m.get("last_wake_seq") or 0) if m else 0)
    rows = conn.execute(f"SELECT * FROM messages WHERE scope_id=? AND id>? AND COALESCE(wake_exempt, 0)=0 AND sender_session NOT IN ({ph}) ORDER BY id ASC",
                        (scope_id, floor, *ids)).fetchall()
    names = _roster_names(conn, scope_id)
    out: list[dict[str, Any]] = []
    for r in rows:
        to_s = str(r["to_session"] or "")
        if to_s:
            hit = to_s in ids
        else:
            targets, bcast, _ = parse_mentions(str(r["body"] or ""), names)
            hit = any(x in targets for x in ids) or (include_broadcast and bcast)
        if hit:
            d = dict(r)
            d["board_seq"] = int(d.get("board_seq") or 0) or int(d.get("id") or 0)
            out.append(d)
    return out

_UNREAD_FILTER = (
    "m.scope_id=? AND m.sender_session!=? AND (m.to_session IS NULL OR m.to_session='' OR m.to_session=?) "
    "AND ((m.kind='steer' AND m.steer_delivered_ts IS NULL) OR (m.kind!='steer' AND m.id > COALESCE(("
    "SELECT MAX(c.last_read) FROM cursors c WHERE c.scope_id=m.scope_id AND c.child_session=? AND (c.channel='*' OR c.channel=m.channel)), 0)))"
)

def head_seq(conn: sqlite3.Connection, scope_id: str) -> int:
    row = conn.execute("SELECT COALESCE(MAX(id), 0) AS n FROM messages WHERE scope_id=?", (scope_id,)).fetchone()
    return int(row["n"]) if row else 0

def inbox_bounded(
    conn: sqlite3.Connection,
    scope_id: str,
    session_id: str,
    *,
    since_seq: int | None = None,
    before_seq: int | None = None,
    channel: str = DEFAULT_CHANNEL,
    limit: int = 40,
    advance: bool = True,
    preview_chars: int = PREVIEW_BODY_CHARS,
    max_chars: int = 0,
    compact: bool = False,
    thread_id: str | None = None,
    pinned_only: bool = False,
    min_urgency: str | None = None,
    kinds: list[str] | tuple[str, ...] | None = None,
    from_member: str | None = None,
) -> dict[str, Any]:
    """Bounded inbox read: defaults limit=40 (max 200), cursor/kinds/from_member/before_seq/max_chars/compact."""
    lim = max(1, min(int(limit or 40), 200))
    raw_ch = (channel or "").strip()
    chan = "" if raw_ch in ("", CURSOR_ALL) else normalise_channel(raw_ch)
    m = member_row(conn, scope_id, session_id) if session_id else None
    canon = str(m["child_session"]) if m else session_id
    extra_clauses, extra_params = "", []
    if thread_id:
        extra_clauses += " AND m.thread_id=?"
        extra_params.append(str(thread_id).strip()[:128])
    if pinned_only:
        extra_clauses += " AND COALESCE(m.pinned, 0)=1"
    if min_urgency:
        min_rank = _URGENCY_RANK.get(str(min_urgency).strip().lower(), 1)
        allowed_u = [u for u, r in _URGENCY_RANK.items() if r >= min_rank]
        extra_clauses += f" AND COALESCE(NULLIF(lower(m.urgency), ''), 'normal') IN ({','.join('?' * len(allowed_u))})"
        extra_params.extend(allowed_u)
    if kinds:
        clean_kinds = [str(k or "").strip().lower() for k in kinds if str(k or "").strip()]
        if clean_kinds:
            extra_clauses += f" AND lower(m.kind) IN ({','.join('?' * len(clean_kinds))})"
            extra_params.extend(clean_kinds)
    if from_member:
        fm_raw = str(from_member).strip()
        fm_clean = fm_raw.lstrip("@").strip()
        fm_m = member_row(conn, scope_id, fm_raw) or resolve_member(conn, scope_id, fm_clean)
        fm_ids = tuple(dict.fromkeys(x for x in (
            fm_raw, fm_clean,
            str(fm_m.get("child_session") or "") if fm_m else "",
            str(fm_m.get("tip_session_id") or "") if fm_m else "",
            str(fm_m.get("role_name") or "") if fm_m else "",
        ) if x))
        if fm_ids:
            ph_fm = ",".join("?" * len(fm_ids))
            extra_clauses += f" AND (m.sender_session IN ({ph_fm}) OR lower(m.sender_name)=lower(?))"
            extra_params.extend([*fm_ids, fm_clean])
    if before_seq is not None and int(before_seq) > 0:
        extra_clauses += " AND COALESCE(NULLIF(m.board_seq, 0), m.id) < ?"
        extra_params.append(int(before_seq))
    if since_seq is not None:
        seq_floor = max(0, int(since_seq))
        sql = (
            "SELECT * FROM messages m WHERE m.scope_id=? AND m.sender_session!=?"
            " AND (m.to_session IS NULL OR m.to_session='' OR m.to_session=?)"
            " AND COALESCE(NULLIF(m.board_seq, 0), m.id) > ?"
            + (" AND m.channel=?" if chan else "")
            + extra_clauses
        )
        params: list[Any] = [scope_id, canon, canon, seq_floor] + ([chan] if chan else []) + extra_params
        order_by = " ORDER BY COALESCE(NULLIF(m.board_seq, 0), m.id) ASC, m.id ASC LIMIT ?"
    else:
        sql = "SELECT * FROM messages m WHERE " + _UNREAD_FILTER + (" AND m.channel=?" if chan else "") + extra_clauses
        params = [scope_id, canon, canon, canon] + ([chan] if chan else []) + extra_params
        order_by = " ORDER BY m.id ASC LIMIT ?"
    rows = conn.execute(sql + order_by, (*params, lim + 1)).fetchall()
    has_more, msgs, steer_ids, max_non_steer = len(rows) > lim, [], [], 0
    truncated_ids: list[int] = []
    budget_chars = max(0, int(max_chars or 0))
    used_chars = 0
    for r in rows[:lim]:
        d = dict(r)
        msg_id_int = int(d.get("id") or 0)
        bseq = int(d.get("board_seq") or 0) or msg_id_int
        d["board_seq"] = bseq
        raw_body = str(d.get("body") or "")
        compact_ws = " ".join(raw_body.split())
        d["truncated"] = len(compact_ws) > preview_chars
        d["preview"] = (compact_ws[: max(1, preview_chars - 3)].rstrip() + "...") if d["truncated"] else compact_ws
        try:
            atts = json.loads(d.get("attachments_json") or "[]")
            d["attachments"] = atts if isinstance(atts, list) else []
        except Exception:
            d["attachments"] = []
        art_ptr = 0
        cas_ptr = ""
        for att in d["attachments"]:
            if isinstance(att, dict):
                if not art_ptr and att.get("artifact_id"):
                    try:
                        art_ptr = int(att["artifact_id"])
                    except Exception:
                        pass
                if not cas_ptr and (att.get("cas_sha256") or att.get("sha256")):
                    cas_ptr = str(att.get("cas_sha256") or att.get("sha256") or "")
        d["pointer"] = {"seq": bseq, "id": msg_id_int, "artifact_id": art_ptr, "cas": cas_ptr}
        d["reply_to"] = int(d.get("reply_to") or 0)
        d["thread_id"] = str(d.get("thread_id") or "")
        d["urgency"] = str(d.get("urgency") or "normal")
        d["pinned"] = bool(int(d.get("pinned") or 0))
        if compact:
            d["body"] = ""
            d["body_omitted"] = True
            d["truncated"] = True
            truncated_ids.append(msg_id_int)
        elif budget_chars > 0:
            rem = budget_chars - used_chars
            if rem <= 0:
                d["body"] = ""
                d["body_omitted"] = True
                d["truncated"] = True
                truncated_ids.append(msg_id_int)
            elif len(raw_body) > rem:
                d["body"] = raw_body[: max(0, rem - 3)].rstrip() + ("..." if rem > 3 else "")
                d["body_omitted"] = True
                d["truncated"] = True
                truncated_ids.append(msg_id_int)
                used_chars = budget_chars
            else:
                d["body_omitted"] = False
                used_chars += len(raw_body)
        else:
            d["body_omitted"] = False
        msgs.append(d)
        if d["kind"] == "steer":
            steer_ids.append(msg_id_int)
        else:
            max_non_steer = max(max_non_steer, msg_id_int)
    if advance and msgs:
        def _ack() -> None:
            if max_non_steer:
                conn.execute("INSERT INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, ?, ?, ?) ON CONFLICT(scope_id, child_session, channel) DO UPDATE SET last_read=MAX(cursors.last_read, excluded.last_read)",
                             (scope_id, canon, chan or CURSOR_ALL, max_non_steer))
            if steer_ids:
                conn.execute(f"UPDATE messages SET steer_delivered_ts=COALESCE(steer_delivered_ts, ?) WHERE scope_id=? AND id IN ({','.join('?' * len(steer_ids))})",
                             (_now(), scope_id, *steer_ids))
        _run_immediate(conn, _ack)
    b_head = board_head_seq(conn, scope_id)
    next_since = int(msgs[-1]["board_seq"]) if msgs else (max(0, int(since_seq)) if since_seq is not None else b_head)
    return {
        "messages": msgs,
        "count": len(msgs),
        "has_more": has_more,
        "channel": chan or CURSOR_ALL,
        "head_seq": head_seq(conn, scope_id),
        "board_head_seq": b_head,
        "next_since_seq": next_since,
        "truncated_ids": truncated_ids,
    }


# ── Claims (Normalized + Glob Overlap + Lease Gen + Audit History) ──────────
def _single_seg_globs_overlap(a: str, b: str) -> bool:
    if a == "*" or b == "*" or a == b:
        return True
    if "[" in a or "[" in b:
        if any(ch in a for ch in "*?") or any(ch in b for ch in "*?"):
            return True
        return fnmatch.fnmatchcase(a, b) or fnmatch.fnmatchcase(b, a)
    la, lb = len(a), len(b)
    memo: dict[tuple[int, int], bool] = {}

    def _dp(i: int, j: int) -> bool:
        key = (i, j)
        if key in memo:
            return memo[key]
        if i == la and j == lb:
            res = True
        elif i < la and a[i] == "*":
            res = _dp(i + 1, j) or (j < lb and _dp(i, j + 1))
        elif j < lb and b[j] == "*":
            res = _dp(i, j + 1) or (i < la and _dp(i + 1, j))
        elif i == la or j == lb:
            res = False
        elif a[i] == "?" or b[j] == "?" or a[i] == b[j]:
            res = _dp(i + 1, j + 1)
        else:
            res = False
        memo[key] = res
        return res

    return _dp(0, 0)


def _claim_glob_segments_overlap(segs_a: list[str], segs_b: list[str]) -> bool:
    la, lb = len(segs_a), len(segs_b)
    memo: dict[tuple[int, int], bool] = {}

    def _dp(i: int, j: int) -> bool:
        key = (i, j)
        if key in memo:
            return memo[key]
        if i == la and j == lb:
            res = True
        elif i < la and segs_a[i] == "**":
            res = _dp(i + 1, j) or (j < lb and _dp(i, j + 1))
        elif j < lb and segs_b[j] == "**":
            res = _dp(i, j + 1) or (i < la and _dp(i + 1, j))
        elif i == la or j == lb:
            res = False
        else:
            res = _single_seg_globs_overlap(segs_a[i], segs_b[j]) and _dp(i + 1, j + 1)
        memo[key] = res
        return res

    return _dp(0, 0)


def _looks_like_concrete_file(norm_path: str) -> bool:
    base = norm_path.rsplit("/", 1)[-1].lower()
    if not base or base in (".", "..") or any(ch in base for ch in "*?["):
        return False
    return "." in base and not base.startswith(".")


def _paths_overlap(a: str, b: str) -> bool:
    na = normalize_claim_item(a)
    nb = normalize_claim_item(b)
    if not na or not nb:
        return False
    na = na.replace("\\", "/")
    nb = nb.replace("\\", "/")
    if os.name == "nt":
        na, nb = na.lower(), nb.lower()
    na_trim = "/" if na == "/" else na.rstrip("/")
    nb_trim = "/" if nb == "/" else nb.rstrip("/")
    if not na_trim or not nb_trim:
        return False
    if na_trim in (".", "*", "**") or nb_trim in (".", "*", "**"):
        return True
    has_glob_a = any(ch in na_trim for ch in "*?[")
    has_glob_b = any(ch in nb_trim for ch in "*?[")
    if not has_glob_a and not has_glob_b:
        pref_a = "/" if na_trim == "/" else (na_trim + "/")
        pref_b = "/" if nb_trim == "/" else (nb_trim + "/")
        return na_trim == nb_trim or na_trim.startswith(pref_b) or nb_trim.startswith(pref_a)
    segs_a = [s for s in na_trim.split("/") if s]
    segs_b = [s for s in nb_trim.split("/") if s]
    # A concrete non-glob directory prefix owns its entire subtree ('**').
    eff_a = segs_a if (has_glob_a or _looks_like_concrete_file(na_trim)) else [*segs_a, "**"]
    eff_b = segs_b if (has_glob_b or _looks_like_concrete_file(nb_trim)) else [*segs_b, "**"]
    if _claim_glob_segments_overlap(eff_a, eff_b):
        return True
    if _claim_glob_segments_overlap(segs_a, segs_b):
        return True
    return False


def _log_claim_history(
    conn: sqlite3.Connection,
    scope_id: str,
    item: str,
    *,
    holder_session: str = "",
    holder_name: str = "",
    action: str,
    actor_session: str = "",
    lease_gen: int = 1,
    ts: float | None = None,
    expires_ts: float = 0.0,
    meta: dict[str, Any] | None = None,
) -> None:
    if not (scope_id and item and action):
        return
    resolved_name = holder_name
    if not resolved_name and holder_session:
        m = member_row(conn, scope_id, holder_session)
        if m is not None:
            resolved_name = str(m.get("role_name") or "")
    try:
        conn.execute(
            "INSERT INTO claim_history(scope_id, item, holder_session, holder_name, action, actor_session, lease_gen, ts, expires_ts, meta_json)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                scope_id,
                str(item),
                str(holder_session or ""),
                str(resolved_name or ""),
                str(action),
                str(actor_session or holder_session or ""),
                int(lease_gen or 1),
                float(_now() if ts is None else ts),
                float(expires_ts or 0.0),
                _to_json(meta, "{}"),
            ),
        )
    except sqlite3.OperationalError:
        pass


def claim_history_list(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    item: str = "",
    holder_session: str = "",
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Return claim lease audit history entries for scope_id (newest first)."""
    if not scope_id:
        return []
    lim = max(1, min(int(limit or 100), 1000))
    clauses = ["scope_id=?"]
    params: list[Any] = [scope_id]
    if item:
        norm_i = normalize_claim_item(item)
        clauses.append("(item=? OR item=?)")
        params.extend([item, norm_i or item])
    if holder_session:
        clauses.append("(holder_session=? OR actor_session=?)")
        params.extend([holder_session, holder_session])
    try:
        rows = conn.execute(
            f"SELECT * FROM claim_history WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?",
            (*params, lim),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["meta"] = _parse_meta(d.get("meta_json"))
        out.append(d)
    return out


def _sweep_expired_claims(conn: sqlite3.Connection, scope_id: str | None = None, now: float | None = None) -> int:
    ts = _now() if now is None else float(now)
    if scope_id:
        exp_rows = conn.execute(
            "SELECT scope_id, item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts<=? AND holder_session!=''",
            (scope_id, ts),
        ).fetchall()
        cnt = int(conn.execute("UPDATE claims SET holder_session='', lease_gen=lease_gen+1 WHERE scope_id=? AND expires_ts<=? AND holder_session!=''", (scope_id, ts)).rowcount or 0)
    else:
        exp_rows = conn.execute(
            "SELECT scope_id, item, holder_session, lease_gen, expires_ts FROM claims WHERE expires_ts<=? AND holder_session!=''",
            (ts,),
        ).fetchall()
        cnt = int(conn.execute("UPDATE claims SET holder_session='', lease_gen=lease_gen+1 WHERE expires_ts<=? AND holder_session!=''", (ts,)).rowcount or 0)
    for r in exp_rows:
        _log_claim_history(
            conn,
            str(r["scope_id"]),
            str(r["item"]),
            holder_session=str(r["holder_session"] or ""),
            action="expire",
            actor_session="ttl_sweep",
            lease_gen=int(r["lease_gen"] or 1) + 1,
            ts=ts,
            expires_ts=float(r["expires_ts"] or 0.0),
        )
    return cnt

def sweep_expired_claims(conn: sqlite3.Connection, scope_id: str | None = None, now: float | None = None) -> int:
    """Atomically release expired claim leases and bump lease_gen under BEGIN IMMEDIATE."""
    return int(_run_immediate(conn, lambda: _sweep_expired_claims(conn, scope_id, now)))

def _session_race_ro_map(conn: sqlite3.Connection, scope_id: str) -> dict[str, tuple[str, bool]]:
    out: dict[str, tuple[str, bool]] = {}
    ro_by_sess: dict[str, bool] = {}
    for m in roster_list(conn, scope_id):
        rp = str(m.get("role_profile") or "")
        is_ro = not _policies.resolve_role_profile(rp).allow_write_by_default
        for key in (m.get("child_session"), m.get("tip_session_id")):
            if key:
                ro_by_sess[str(key)] = is_ro
    for st in step_list(conn, scope_id):
        rg = str(st.get("race_group") or "").strip()
        if not rg:
            continue
        rp = str(st.get("role_profile") or "")
        pkt = _parse_meta(st.get("work_packet_json"))
        is_ro = bool(pkt.get("read_only")) or (not _policies.resolve_role_profile(rp).allow_write_by_default)
        for key in (st.get("child_session"), f"step:{int(st['step_id'])}"):
            if key:
                sk = str(key)
                out[sk] = (rg, is_ro or ro_by_sess.get(sk, False))
    return out

def claim_conflicts_prefix(conn: sqlite3.Connection, scope_id: str, session_id: str, paths: list[str]) -> list[dict[str, Any]]:
    """Read-only prefix/containment conflict check across active claims (zero WAL write locks)."""
    wanted = [normalize_claim_item(p) for p in (paths or []) if normalize_claim_item(p)]
    if not wanted or not session_id:
        return []
    now = _now()
    rows = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session!='' AND holder_session!=?", (scope_id, now, session_id)).fetchall()
    if not rows:
        return []
    labels = {m["child_session"]: (m.get("role_name") or m["child_session"][-8:]) for m in roster_list(conn, scope_id)}
    rg_map = _session_race_ro_map(conn, scope_id)
    caller_rg, caller_ro = rg_map.get(session_id, ("", False))
    conflicts, seen = [], set()
    for r in rows:
        holder_sess = str(r["holder_session"])
        if caller_rg:
            holder_rg, holder_ro = rg_map.get(holder_sess, ("", False))
            if holder_rg == caller_rg and (caller_ro or holder_ro):
                continue
        held = normalize_claim_item(str(r["item"]))
        for req in wanted:
            if _paths_overlap(req, held) and (held, holder_sess) not in seen:
                seen.add((held, holder_sess))
                conflicts.append({"item": r["item"], "requested": req, "holder": holder_sess, "holder_session": holder_sess,
                                  "holder_label": labels.get(holder_sess, ""), "lease_gen": int(r["lease_gen"] or 1), "expires_in": max(0, int(float(r["expires_ts"]) - now))})
    return conflicts

def claim_normalize_path(path: str, project_root: str = "") -> str:
    """Normalize Windows/POSIX claim paths, strip trailing /* or /**, and relativize inside project_root."""
    import posixpath

    raw = str(path or "").strip()
    if not raw:
        return ""
    root_raw = str(project_root or "").strip()
    if root_raw:
        is_abs_raw = os.path.isabs(raw) or bool(re.match(r"^[A-Za-z]:[\\/]", raw))
        if is_abs_raw:
            try:
                root_norm = os.path.realpath(root_raw) if os.path.exists(root_raw) else os.path.abspath(root_raw)
                path_norm = os.path.realpath(raw) if os.path.exists(raw) else os.path.abspath(raw)
                cmp_root = os.path.normcase(root_norm)
                cmp_path = os.path.normcase(path_norm)
                sep_root = cmp_root if cmp_root.endswith(os.sep) else (cmp_root + os.sep)
                if cmp_path == cmp_root:
                    return "."
                if cmp_path.startswith(sep_root):
                    rel = os.path.relpath(path_norm, root_norm).replace("\\", "/")
                    return normalize_claim_item(rel) or "."
            except (OSError, ValueError):
                pass
    fwd = raw.replace("\\", "/")
    if re.match(r"^[A-Za-z]:/", fwd):
        drive, rest = fwd[:2], fwd[2:]
        if os.name == "nt":
            drive = drive.lower()
        norm_rest = posixpath.normpath(rest)
        if not norm_rest.startswith("/"):
            norm_rest = "/" + norm_rest
        cand = drive + ("/" if norm_rest == "/" else norm_rest.rstrip("/"))
        return _schema._strip_claim_trailing_wildcards(cand)
    if fwd.startswith("//"):
        norm_u = posixpath.normpath(fwd)
        cand = "/" if norm_u == "/" else norm_u.rstrip("/")
        return _schema._strip_claim_trailing_wildcards(cand)
    norm = posixpath.normpath(fwd)
    cand = "/" if norm == "/" else norm.rstrip("/")
    return _schema._strip_claim_trailing_wildcards(cand)


def _claim_match_key(item: str, project_root: str = "") -> str:
    norm = claim_normalize_path(item, project_root)
    if not norm:
        return ""
    return norm.lower() if os.name == "nt" else norm


def _claim_holder_ids(conn: sqlite3.Connection, scope_id: str, holder_session: str) -> tuple[str, ...]:
    clean = str(holder_session or "").strip()
    if not clean:
        return ()
    m = member_row(conn, scope_id, clean) if scope_id else None
    return tuple(dict.fromkeys(x for x in (clean, str(m["child_session"]) if m else "", str(m.get("tip_session_id") or "") if m else "") if x))


def _claim_held_items_for_holder(
    conn: sqlite3.Connection,
    scope_id: str,
    holder_session: str,
    *,
    project_root: str = "",
    now: float | None = None,
) -> list[str]:
    h_ids = _claim_holder_ids(conn, scope_id, holder_session)
    if not (scope_id and h_ids):
        return []
    ts = _now() if now is None else float(now)
    ph = ",".join("?" * len(h_ids))
    rows = conn.execute(
        f"SELECT item FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session IN ({ph}) ORDER BY ts ASC",
        (scope_id, ts, *h_ids),
    ).fetchall()
    return [claim_normalize_path(str(r["item"]), project_root) or str(r["item"]) for r in rows]


def claim_list(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    holder_session: str = "",
    project_root: str = "",
    sweep: bool = False,
) -> list[dict[str, Any]]:
    """Return active claims in scope_id (optionally filtered to holder_session) with claim_normalize_path normalization."""
    if not scope_id:
        return []
    items = open_claims(conn, scope_id, sweep=sweep)
    h_ids = set(_claim_holder_ids(conn, scope_id, holder_session)) if holder_session else set()
    out: list[dict[str, Any]] = []
    for entry in items:
        if h_ids and str(entry.get("holder_session") or "") not in h_ids:
            continue
        rec = dict(entry)
        raw_item = str(rec.get("item") or "")
        rec["raw_item"] = raw_item
        rec["item"] = claim_normalize_path(raw_item, project_root) or raw_item
        out.append(rec)
    return out


def claim_upsert(conn: sqlite3.Connection, scope_id: str, item: str, holder_session: str, ttl: int = DEFAULT_CLAIM_TTL, *, project_root: str = "") -> dict[str, Any]:
    norm_item = claim_normalize_path(item, project_root) if project_root else normalize_claim_item(item)
    cmp_key = _claim_match_key(item, project_root)
    if not norm_item or not holder_session:
        raise ValueError("item and holder_session are required")
    ttl_clamped = max(1, min(int(ttl), MAX_CLAIM_TTL))
    def _op() -> dict[str, Any]:
        now = _now()
        expires = now + ttl_clamped
        _sweep_expired_claims(conn, scope_id, now)
        h_ids = set(_claim_holder_ids(conn, scope_id, holder_session))
        for r in conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session!=''", (scope_id, now)).fetchall():
            if str(r["holder_session"]) in h_ids:
                continue
            held_cmp = _claim_match_key(str(r["item"]), project_root)
            if _paths_overlap(norm_item, str(r["item"])) or (cmp_key and held_cmp and _paths_overlap(cmp_key, held_cmp)):
                return {"ok": False, "item": norm_item, "held_by": r["holder_session"], "conflict_item": r["item"],
                        "lease_gen": int(r["lease_gen"] or 1), "expires_in": max(0, int(float(r["expires_ts"]) - now))}
        existing = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND item=?", (scope_id, norm_item)).fetchone()
        if existing is None and cmp_key:
            for cand in conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=?", (scope_id,)).fetchall():
                if _claim_match_key(str(cand["item"]), project_root) == cmp_key:
                    existing = cand
                    break
        if existing is None:
            conn.execute("INSERT INTO claims(scope_id, item, holder_session, lease_gen, expires_ts, heartbeat_ts, ts) VALUES(?, ?, ?, 1, ?, ?, ?)", (scope_id, norm_item, holder_session, expires, now, now))
            _log_claim_history(conn, scope_id, norm_item, holder_session=holder_session, action="acquire", actor_session=holder_session, lease_gen=1, ts=now, expires_ts=expires)
            return {"ok": True, "item": norm_item, "holder": holder_session, "lease_gen": 1, "expires_in": ttl_clamped}
        old_item = str(existing["item"])
        cur_gen = int(existing["lease_gen"] or 1)
        same_holder = str(existing["holder_session"]) in h_ids and float(existing["expires_ts"]) > now
        new_gen = (cur_gen + 1 if float(existing["expires_ts"]) <= now else cur_gen) if str(existing["holder_session"]) in h_ids else (cur_gen if existing["holder_session"] == "" else cur_gen + 1)
        conn.execute("UPDATE claims SET item=?, holder_session=?, lease_gen=?, expires_ts=?, heartbeat_ts=?, ts=? WHERE scope_id=? AND item=?", (norm_item, holder_session, new_gen, expires, now, now, scope_id, old_item))
        _log_claim_history(conn, scope_id, norm_item, holder_session=holder_session, action="renew" if same_holder else "acquire", actor_session=holder_session, lease_gen=new_gen, ts=now, expires_ts=expires)
        return {"ok": True, "item": norm_item, "holder": holder_session, "lease_gen": new_gen, "expires_in": ttl_clamped}
    return _run_immediate(conn, _op)


def claim_acquire(conn: sqlite3.Connection, scope_id: str, item: str, holder_session: str, ttl: int = DEFAULT_CLAIM_TTL, *, project_root: str = "") -> dict[str, Any]:
    """Acquire or refresh a path lease with optional project_root-relative normalization."""
    return claim_upsert(conn, scope_id, item, holder_session, ttl=ttl, project_root=project_root)


def claim_renew(conn: sqlite3.Connection, scope_id: str, item: str, holder_session: str, ttl: int = DEFAULT_CLAIM_TTL, *, project_root: str = "") -> dict[str, Any]:
    """Renew an active lease already held by holder_session; fails with held_claims when not held."""
    disp_item = claim_normalize_path(item, project_root) if (project_root or item) else ""
    cmp_key = _claim_match_key(item, project_root)
    if not cmp_key or not holder_session:
        raise ValueError("item and holder_session are required")
    ttl_clamped = max(1, min(int(ttl), MAX_CLAIM_TTL))
    def _op() -> dict[str, Any]:
        now = _now()
        expires = now + ttl_clamped
        _sweep_expired_claims(conn, scope_id, now)
        h_ids = _claim_holder_ids(conn, scope_id, holder_session)
        matched = None
        if h_ids:
            ph = ",".join("?" * len(h_ids))
            rows = conn.execute(
                f"SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session IN ({ph})",
                (scope_id, now, *h_ids),
            ).fetchall()
            for r in rows:
                if str(r["item"]) == disp_item or _claim_match_key(str(r["item"]), project_root) == cmp_key:
                    matched = r
                    break
        if matched is None:
            held = _claim_held_items_for_holder(conn, scope_id, holder_session, project_root=project_root, now=now)
            return {
                "ok": False,
                "error": f"{(disp_item or item)!r} is not held by you",
                "error_code": "not_held",
                "item": disp_item or item,
                "held_claims": held,
            }
        old_item = str(matched["item"])
        cur_gen = int(matched["lease_gen"] or 1)
        conn.execute(
            "UPDATE claims SET expires_ts=?, heartbeat_ts=?, ts=? WHERE scope_id=? AND item=?",
            (expires, now, now, scope_id, old_item),
        )
        _log_claim_history(conn, scope_id, old_item, holder_session=str(matched["holder_session"]), action="renew", actor_session=holder_session, lease_gen=cur_gen, ts=now, expires_ts=expires)
        return {
            "ok": True,
            "item": claim_normalize_path(old_item, project_root) if project_root else old_item,
            "holder": str(matched["holder_session"]),
            "lease_gen": cur_gen,
            "expires_in": ttl_clamped,
        }
    return _run_immediate(conn, _op)


def claim_release(conn: sqlite3.Connection, scope_id: str, item: str, holder_session: str, *, project_root: str = "") -> dict[str, Any]:
    disp_item = claim_normalize_path(item, project_root)
    cmp_key = _claim_match_key(item, project_root)
    raw_norm = normalize_claim_item(item)
    def _op() -> dict[str, Any]:
        h_ids = _claim_holder_ids(conn, scope_id, holder_session)
        if not (scope_id and h_ids and (cmp_key or raw_norm)):
            return {"ok": False, "error": f"{(disp_item or item)!r} is not held by you", "error_code": "not_held", "held_claims": []}
        ph = ",".join("?" * len(h_ids))
        rows = conn.execute(
            f"SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session IN ({ph})",
            (scope_id, *h_ids),
        ).fetchall()
        matched_rows = [
            r for r in rows
            if str(r["item"]) == raw_norm or (cmp_key and _claim_match_key(str(r["item"]), project_root) == cmp_key)
        ]
        if matched_rows:
            matched_items = [str(r["item"]) for r in matched_rows]
            m_ph = ",".join("?" * len(matched_items))
            conn.execute(
                f"DELETE FROM claims WHERE scope_id=? AND holder_session IN ({ph}) AND item IN ({m_ph})",
                (scope_id, *h_ids, *matched_items),
            )
            now = _now()
            for mr in matched_rows:
                _log_claim_history(conn, scope_id, str(mr["item"]), holder_session=str(mr["holder_session"] or holder_session), action="release", actor_session=holder_session, lease_gen=int(mr["lease_gen"] or 1), ts=now, expires_ts=float(mr["expires_ts"] or 0.0))
            ret_item = claim_normalize_path(matched_items[0], project_root) if project_root else matched_items[0]
            return {"ok": True, "item": ret_item}
        held = _claim_held_items_for_holder(conn, scope_id, holder_session, project_root=project_root)
        return {
            "ok": False,
            "error": f"{(disp_item or item)!r} is not held by you",
            "error_code": "not_held",
            "held_claims": held,
        }
    return _run_immediate(conn, _op)

def claim_release_all(conn: sqlite3.Connection, scope_id: str, holder_session: str) -> int:
    """Atomically release (delete) all claims held by holder_session in scope_id."""
    if not (scope_id and holder_session):
        return 0
    def _op() -> int:
        m = member_row(conn, scope_id, holder_session)
        rel_ids = tuple(dict.fromkeys(x for x in (holder_session, str(m["child_session"]) if m else "", str(m.get("tip_session_id") or "") if m else "") if x))
        ph = ",".join("?" * len(rel_ids))
        rel_rows = conn.execute(f"SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session IN ({ph})", (scope_id, *rel_ids)).fetchall()
        cnt = int(conn.execute(f"DELETE FROM claims WHERE scope_id=? AND holder_session IN ({ph})", (scope_id, *rel_ids)).rowcount or 0)
        now = _now()
        for rr in rel_rows:
            _log_claim_history(conn, scope_id, str(rr["item"]), holder_session=str(rr["holder_session"] or holder_session), action="release", actor_session=holder_session, lease_gen=int(rr["lease_gen"] or 1), ts=now, expires_ts=float(rr["expires_ts"] or 0.0))
        return cnt
    return int(_run_immediate(conn, _op))

claim_release_all_for_session = claim_release_all


def claim_release_for_member(conn: sqlite3.Connection, scope_id: str, member_name: str, *, session_id: str = "") -> int:
    """Atomically release all active write claims held by member_name / session_id in scope_id."""
    clean_name = str(member_name or "").strip().lstrip("@").strip()
    sess = str(session_id or "").strip()
    if not scope_id or not (clean_name or sess):
        return 0

    def _op() -> int:
        cand: list[str] = []
        if sess:
            cand.append(sess)
            ms = member_row(conn, scope_id, sess)
            if ms is not None:
                cand.extend([str(ms.get("child_session") or ""), str(ms.get("tip_session_id") or ""), str(ms.get("subagent_id") or "")])
        if clean_name:
            mm = member_row(conn, scope_id, clean_name) or resolve_member(conn, scope_id, clean_name)
            if mm is not None:
                cand.extend([str(mm.get("child_session") or ""), str(mm.get("tip_session_id") or ""), str(mm.get("subagent_id") or "")])
            cand.append(clean_name)
        rel_ids = tuple(dict.fromkeys(x for x in cand if x))
        if not rel_ids:
            return 0
        ph = ",".join("?" * len(rel_ids))
        rel_rows = conn.execute(f"SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session IN ({ph})", (scope_id, *rel_ids)).fetchall()
        cnt = int(conn.execute(f"DELETE FROM claims WHERE scope_id=? AND holder_session IN ({ph})", (scope_id, *rel_ids)).rowcount or 0)
        now = _now()
        for rr in rel_rows:
            _log_claim_history(conn, scope_id, str(rr["item"]), holder_session=str(rr["holder_session"] or ""), holder_name=clean_name, action="release", actor_session=sess or clean_name, lease_gen=int(rr["lease_gen"] or 1), ts=now, expires_ts=float(rr["expires_ts"] or 0.0))
        return cnt

    return int(_run_immediate(conn, _op))


def claim_transfer(
    conn: sqlite3.Connection,
    scope_id: str,
    old_holder: Any = "",
    new_holder: Any = "",
    paths: Any = None,
    *,
    items: list[str] | tuple[str, ...] | None = None,
    from_sessions: list[str] | tuple[str, ...] | str | None = None,
    ttl_s: int = DEFAULT_CLAIM_TTL,
    from_session: str = "",
    to_session: str = "",
    actor_session: str = "",
) -> int | dict[str, Any]:
    """Transfer claims between holders: supports whole-holder (returns int) or item-scoped multi-sender transfer (returns dict)."""
    pos_items_mode = isinstance(old_holder, (list, tuple, set))
    if items is not None or pos_items_mode:
        eff_paths_raw = list(items if items is not None else old_holder)
        raw_from_list: list[str] = []
        if from_sessions is not None:
            raw_from_list.extend([from_sessions] if isinstance(from_sessions, str) else list(from_sessions))
        elif pos_items_mode and new_holder:
            raw_from_list.extend([new_holder] if isinstance(new_holder, str) else list(new_holder))
        if from_session:
            raw_from_list.append(from_session)
        eff_to = (to_session or (paths if (pos_items_mode and isinstance(paths, str)) else "") or "").strip()
        eff_from = raw_from_list[0].strip() if raw_from_list else ""
    else:
        eff_paths_raw = list(paths) if paths is not None else None
        raw_from_list = [x for x in (from_session, str(old_holder or "").strip()) if x]
        eff_from = (from_session or str(old_holder or "")).strip()
        eff_to = (to_session or str(new_holder or "")).strip()

    if eff_paths_raw is None:
        if not (scope_id and eff_from and eff_to) or eff_from == eff_to:
            return 0
        def _whole_op() -> int:
            now = _now()
            rows = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session=?", (scope_id, eff_from)).fetchall()
            cnt = int(conn.execute("UPDATE claims SET holder_session=?, lease_gen=lease_gen+1, heartbeat_ts=? WHERE scope_id=? AND holder_session=?", (eff_to, now, scope_id, eff_from)).rowcount or 0)
            for rr in rows:
                _log_claim_history(conn, scope_id, str(rr["item"]), holder_session=eff_to, action="transfer", actor_session=actor_session or eff_from, lease_gen=int(rr["lease_gen"] or 1) + 1, ts=now, expires_ts=float(rr["expires_ts"] or 0.0), meta={"from": eff_from, "to": eff_to})
            return cnt
        return int(_run_immediate(conn, _whole_op))

    ttl_clamped = max(1, min(int(ttl_s or DEFAULT_CLAIM_TTL), MAX_CLAIM_TTL))
    clean_from_list = [str(s or "").strip() for s in raw_from_list if str(s or "").strip()]
    if not (scope_id and clean_from_list and eff_to):
        return {"ok": False, "error": "scope_id, from_session(s), and to_session are required.", "transferred": [], "conflicts": [], "from": eff_from, "to": eff_to, "ttl": ttl_clamped}
    wanted = list(dict.fromkeys(normalize_claim_item(p) for p in eff_paths_raw if normalize_claim_item(p)))
    if not wanted:
        return {"ok": False, "error": "items/paths is required for claim_transfer", "transferred": [], "conflicts": [], "from": eff_from, "to": eff_to, "ttl": ttl_clamped}

    def _op() -> dict[str, Any]:
        from_ids: set[str] = set()
        from_canons: list[str] = []
        for fs in clean_from_list:
            mf = member_row(conn, scope_id, fs)
            fc = str(mf["child_session"]) if mf else fs
            from_canons.append(fc)
            from_ids.update(x for x in (fs, fc, str(mf.get("tip_session_id") or "") if mf else "") if x)
        mt = member_row(conn, scope_id, eff_to)
        to_canon = str(mt["child_session"]) if mt else eff_to
        to_ids = {x for x in (eff_to, to_canon, str(mt.get("tip_session_id") or "") if mt else "") if x}
        if bool(from_ids & to_ids):
            return {"ok": False, "error": "Cannot transfer lease to the same holder.", "transferred": [], "conflicts": [], "from": from_canons[0], "to": to_canon, "ttl": ttl_clamped}
        now = _now()
        expires = now + ttl_clamped
        _sweep_expired_claims(conn, scope_id, now)
        transferred: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        active_rows = conn.execute(
            "SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session!=''",
            (scope_id, now),
        ).fetchall()
        for norm_item in wanted:
            existing = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND item=?", (scope_id, norm_item)).fetchone()
            holder_now = str(existing["holder_session"] or "") if existing is not None else ""
            is_active = bool(existing is not None and holder_now and float(existing["expires_ts"] or 0.0) > now)
            if not is_active or holder_now not in from_ids:
                if is_active and holder_now not in from_ids:
                    conflicts.append({
                        "item": norm_item, "held_by": holder_now, "conflict_item": str(existing["item"]),
                        "lease_gen": int(existing["lease_gen"] or 1), "expires_in": max(0, int(float(existing["expires_ts"]) - now)),
                        "reason": "held_by_other",
                    })
                    continue
                # Also check if a sender holds a covering parent/glob claim that encloses norm_item
                covering_sender = next(
                    (r for r in active_rows if str(r["holder_session"]) in from_ids and _paths_overlap(normalize_claim_item(str(r["item"])), norm_item)),
                    None,
                )
                overlap_other = next(
                    (r for r in active_rows if _paths_overlap(norm_item, normalize_claim_item(str(r["item"]))) and str(r["holder_session"]) not in from_ids and str(r["holder_session"]) not in to_ids),
                    None,
                )
                if overlap_other is not None:
                    conflicts.append({
                        "item": norm_item, "held_by": overlap_other["holder_session"], "conflict_item": overlap_other["item"],
                        "lease_gen": int(overlap_other["lease_gen"] or 1), "expires_in": max(0, int(float(overlap_other["expires_ts"]) - now)),
                        "reason": "held_by_other",
                    })
                    continue
                if covering_sender is not None:
                    # Carve/grant child lease directly while recording transfer from covering_sender
                    nxt_gen = 1 if existing is None else int(existing["lease_gen"] or 1) + 1
                    conn.execute(
                        "INSERT INTO claims(scope_id, item, holder_session, lease_gen, expires_ts, heartbeat_ts, ts)"
                        " VALUES(?, ?, ?, ?, ?, ?, ?) ON CONFLICT(scope_id, item) DO UPDATE SET"
                        " holder_session=excluded.holder_session, lease_gen=excluded.lease_gen, expires_ts=excluded.expires_ts, heartbeat_ts=excluded.heartbeat_ts, ts=excluded.ts",
                        (scope_id, norm_item, to_canon, nxt_gen, expires, now, now),
                    )
                    _log_claim_history(conn, scope_id, norm_item, holder_session=to_canon, action="transfer", actor_session=actor_session or str(covering_sender["holder_session"]), lease_gen=nxt_gen, ts=now, expires_ts=expires, meta={"from": str(covering_sender["holder_session"]), "to": to_canon, "carved_from": str(covering_sender["item"])})
                    transferred.append({"item": norm_item, "holder": to_canon, "lease_gen": nxt_gen, "expires_in": ttl_clamped})
                    continue
                conflicts.append({
                    "item": norm_item, "held_by": "", "conflict_item": "",
                    "lease_gen": 0, "expires_in": 0, "reason": "not_held_by_sender",
                })
                continue
            blockers = [
                r for r in active_rows
                if _paths_overlap(norm_item, normalize_claim_item(str(r["item"])))
                and str(r["holder_session"]) not in from_ids
                and str(r["holder_session"]) not in to_ids
            ]
            if blockers:
                b0 = blockers[0]
                conflicts.append({
                    "item": norm_item, "held_by": b0["holder_session"], "conflict_item": b0["item"],
                    "lease_gen": int(b0["lease_gen"] or 1), "expires_in": max(0, int(float(b0["expires_ts"]) - now)),
                    "reason": "overlap_conflict",
                })
                continue
            nxt_gen = int(existing["lease_gen"] or 1) + 1
            conn.execute(
                "UPDATE claims SET holder_session=?, lease_gen=?, expires_ts=?, heartbeat_ts=?, ts=? WHERE scope_id=? AND item=?",
                (to_canon, nxt_gen, expires, now, now, scope_id, norm_item),
            )
            _log_claim_history(conn, scope_id, norm_item, holder_session=to_canon, action="transfer", actor_session=actor_session or holder_now, lease_gen=nxt_gen, ts=now, expires_ts=expires, meta={"from": holder_now, "to": to_canon})
            transferred.append({"item": norm_item, "holder": to_canon, "lease_gen": nxt_gen, "expires_in": ttl_clamped})
        ok = len(transferred) > 0 and len(conflicts) == 0
        out: dict[str, Any] = {"ok": ok, "transferred": transferred, "conflicts": conflicts, "from": from_canons[0], "to": to_canon, "ttl": ttl_clamped}
        if not ok:
            out["error"] = (
                f"Cannot transfer claims not actively held by {', '.join(from_canons)}."
                if not transferred
                else f"Lease transfer encountered {len(conflicts)} conflict(s)."
            )
        return out
    return _run_immediate(conn, _op)

def open_claims(conn: sqlite3.Connection, scope_id: str, *, sweep: bool = False) -> list[dict[str, Any]]:
    now = _now()
    if sweep:
        try:
            _run_immediate(conn, lambda: _sweep_expired_claims(conn, scope_id, now))
        except sqlite3.OperationalError as exc:
            _log.debug("open_claims sweep skipped: %s", exc)
    rows = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session!='' ORDER BY ts ASC", (scope_id, now)).fetchall()
    labels = {m["child_session"]: (m.get("role_name") or m["child_session"][-8:]) for m in roster_list(conn, scope_id)}
    return [{"item": r["item"], "holder": r["holder_session"], "holder_session": r["holder_session"], "holder_label": labels.get(r["holder_session"], ""), "lease_gen": int(r["lease_gen"] or 1), "expires_in": max(0, int(float(r["expires_ts"]) - now))} for r in rows]

# ── Budget & Escalations ─────────────────────────────────────────────────────
def _budget_snapshot(conn: sqlite3.Connection, root_swarm_id: str, scope_id: str, max_members_override: int | None = None) -> dict[str, Any]:
    root, scope = scope_get(conn, root_swarm_id), scope_get(conn, scope_id)
    tree_live = int(conn.execute("SELECT COUNT(*) AS n FROM roster r JOIN scopes s ON r.scope_id=s.scope_id WHERE s.root_swarm_id=? AND r.state NOT IN ('retired', 'dormant')", (root_swarm_id,)).fetchone()["n"])
    scope_live = int(conn.execute("SELECT COUNT(*) AS n FROM roster WHERE scope_id=? AND state NOT IN ('retired', 'dormant')", (scope_id,)).fetchone()["n"])
    pending = int(conn.execute("SELECT COUNT(*) AS n FROM steps WHERE scope_id=? AND status='pending'", (scope_id,)).fetchone()["n"])
    is_tier_c = bool(root and (str(root.get("tier") or "").upper() == "C"
                               or conn.execute("SELECT 1 FROM scopes WHERE root_swarm_id=? AND parent_scope_id IS NOT NULL LIMIT 1", (root_swarm_id,)).fetchone()))
    if max_members_override is not None:
        ov = int(max_members_override)
        default_cap = 0 if ov <= 0 else max(4, ov)
    elif _TREE_CAP_CONFIGURED:
        default_cap = TREE_CAP
    elif SWARM_MAX_MEMBERS <= 0:
        default_cap = 0
    else:
        default_cap = max(SWARM_MAX_MEMBERS, 32) if (is_tier_c and SWARM_MAX_MEMBERS >= 8) else SWARM_MAX_MEMBERS
    tree_cap = int(root["max_members"] or 0) if (root and int(root["max_members"] or 0) > 0) else default_cap
    scope_cap = int(scope["max_members"] or 0) if (scope and int(scope["max_members"] or 0) > 0) else tree_cap
    ok = (tree_cap <= 0 or tree_live < tree_cap) and (scope_cap <= 0 or scope_live < scope_cap)
    free = 999999 if tree_cap <= 0 else max(0, tree_cap - tree_live)
    return {
        "ok": ok, "allowed": ok, "root_swarm_id": root_swarm_id, "scope_id": scope_id,
        "tree_live": tree_live, "tree_cap": tree_cap,
        "scope_live": scope_live, "scope_cap": scope_cap, "pending": pending,
        "free": free, "unlimited": tree_cap <= 0,
        "children_max": CHILDREN_MAX, "spawn_depth": DEPTH_LIMIT,
    }

def budget_check(conn: sqlite3.Connection, root_swarm_id: str, scope_id: str) -> dict[str, Any]:
    """Atomic tree-wide and scope-local live member cap check under BEGIN IMMEDIATE."""
    return _run_immediate(conn, lambda: _budget_snapshot(conn, root_swarm_id, scope_id))

def _resolve_non_human_escalations_tx(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    step_id: int = 0,
    target_sessions: tuple[str, ...] = (),
    msg_id: int = 0,
    by_session: str = "resolved",
    now: float = 0.0,
    unwait: bool = True,
    only_seen_or_escalations: bool = False,
    seen_floor: int = 0,
) -> int:
    """Atomically resolve open non-human need_decision rows AND matching step escalations inside an active transaction."""
    ts = now or _now()
    res_by = (by_session or "resolved")[:120]
    ids = tuple(dict.fromkeys(str(x).strip() for x in (target_sessions or ()) if str(x or "").strip()))
    resolved = 0
    step_rows = conn.execute("SELECT step_id, status, child_session, escalation_json FROM steps WHERE scope_id=? AND escalation_json IS NOT NULL", (scope_id,)).fetchall()
    linked_mids: list[int] = []
    for st in step_rows:
        esc = _parse_meta(st["escalation_json"])
        if esc.get("state") == "open" and str(esc.get("audience") or "").lower() != "human":
            smid = int(esc.get("msg_id") or 0)
            if smid > 0:
                linked_mids.append(smid)
    if int(msg_id or 0) > 0:
        resolved += int(conn.execute(
            "UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN ? ELSE resolved_by END"
            " WHERE scope_id=? AND id=? AND kind='need_decision' AND resolved_ts IS NULL AND COALESCE(lower(audience), '')!='human'",
            (ts, res_by, scope_id, int(msg_id)),
        ).rowcount or 0)
    elif ids:
        ph = ",".join("?" * len(ids))
        sql = (
            "UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN ? ELSE resolved_by END"
            f" WHERE scope_id=? AND kind='need_decision' AND sender_session IN ({ph}) AND resolved_ts IS NULL AND COALESCE(lower(audience), '')!='human'"
        )
        args: list[Any] = [ts, res_by, scope_id, *ids]
        if only_seen_or_escalations:
            preds = [
                "lower(COALESCE(audience, '')) IN ('coordinator', 'lead', 'primary')",
                "body LIKE '[Escalation%'",
                "body LIKE '[Wake Breaker]%'",
            ]
            if linked_mids:
                preds.append(f"id IN ({','.join('?' * len(linked_mids))})")
                args.extend(linked_mids)
            if int(seen_floor or 0) > 0:
                preds.append("id <= ?")
                args.append(int(seen_floor))
            sql += " AND (" + " OR ".join(preds) + ")"
        resolved += int(conn.execute(sql, tuple(args)).rowcount or 0)
    for st in step_rows:
        esc = _parse_meta(st["escalation_json"])
        if esc.get("state") != "open" or str(esc.get("audience") or "").lower() == "human":
            continue
        match = (
            (int(step_id or 0) > 0 and int(st["step_id"]) == int(step_id))
            or (int(msg_id or 0) > 0 and int(esc.get("msg_id") or 0) == int(msg_id))
            or (ids and ((st["child_session"] or "") in ids or (esc.get("asked_by") or "") in ids))
        )
        if not match:
            continue
        esc.update({"state": "resolved", "resolved_by": res_by, "resolved_ts": ts, "updated_ts": ts})
        new_esc = json.dumps(esc, ensure_ascii=False)
        if unwait and st["status"] in ("waiting", "blocked"):
            conn.execute("UPDATE steps SET escalation_json=?, status='active', ended_ts=NULL WHERE scope_id=? AND step_id=?", (new_esc, scope_id, int(st["step_id"])))
        else:
            conn.execute("UPDATE steps SET escalation_json=? WHERE scope_id=? AND step_id=?", (new_esc, scope_id, int(st["step_id"])))
        step_mid = int(esc.get("msg_id") or 0)
        if step_mid > 0 and step_mid != int(msg_id or 0):
            conn.execute(
                "UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN ? ELSE resolved_by END"
                " WHERE scope_id=? AND id=? AND kind='need_decision' AND resolved_ts IS NULL AND COALESCE(lower(audience), '')!='human'",
                (ts, res_by, scope_id, step_mid),
            )
        resolved += 1
    return resolved


def escalation_target(conn: sqlite3.Connection, scope_id: str, session_id: str) -> str:
    scope = scope_get(conn, scope_id)
    if scope is None:
        return OWNER
    root = scope_get(conn, str(scope["root_swarm_id"]))
    root_owner = (root.get("owner_session") or "") if root else (scope.get("owner_session") or "")
    if not session_id or session_id == root_owner:
        return OWNER
    if session_id == (scope.get("owner_session") or ""):
        parent = scope_get(conn, str(scope["parent_scope_id"])) if scope.get("parent_scope_id") else None
        if parent is not None:
            p_owner = str(parent.get("owner_session") or "")
            if int(parent.get("depth") or 0) > 0 and p_owner:
                return p_owner
            p_coord = conn.execute(
                "SELECT child_session FROM roster WHERE scope_id=? AND state!='retired' AND lower(role_profile) IN ('coordinator','lead') ORDER BY started_ts ASC LIMIT 1",
                (str(parent["scope_id"]),),
            ).fetchone()
            if p_coord and p_coord["child_session"] and str(p_coord["child_session"]) != session_id:
                return str(p_coord["child_session"])
            return p_owner or (root_owner or OWNER)
        return root_owner or OWNER
    row = member_row(conn, scope_id, session_id)
    if row is not None and str(row.get("role_profile") or "").lower() not in ("coordinator", "lead"):
        coord = conn.execute(
            "SELECT child_session FROM roster WHERE scope_id=? AND state!='retired' AND lower(role_profile) IN ('coordinator','lead') ORDER BY started_ts ASC LIMIT 1",
            (scope_id,),
        ).fetchone()
        if coord and coord["child_session"] and str(coord["child_session"]) != str(row["child_session"]):
            return str(coord["child_session"])
        if int(scope.get("depth") or 0) > 0 and scope.get("owner_session"):
            return str(scope["owner_session"])
    return (row.get("parent_session") if row else "") or scope.get("owner_session") or root_owner or OWNER

def escalation_open(conn: sqlite3.Connection, scope_id: str, *, step_id: int = 0,
                    asked_by: str = "", question: str, tried: str = "", to: str = "",
                    audience: str = "", to_session: str | None = None) -> dict[str, Any]:
    question = (question or "").strip()
    if not question:
        raise ValueError("question is required")
    def _op() -> dict[str, Any]:
        scope = scope_get(conn, scope_id)
        if scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        root = scope_get(conn, str(scope["root_swarm_id"])) or scope
        root_owner, scope_owner = str(root.get("owner_session") or ""), str(scope.get("owner_session") or "")
        am = member_row(conn, scope_id, asked_by) if asked_by else None
        canon_asked = str(am["child_session"]) if am else asked_by
        req_to = (to_session or to or "").strip()
        req_to_was_human = req_to.lower().lstrip("@") == "human"
        req_aud = (audience or "").strip().lower()
        is_root_caller = (not canon_asked) or (canon_asked == root_owner)
        if not is_root_caller and req_to_was_human:
            req_to = ""
        if req_to:
            clean_to = req_to.lstrip("@").strip()
            low_to = clean_to.lower()
            if low_to in (OWNER, "human"):
                req_to = OWNER
            else:
                rnames = _roster_names(conn, scope_id)
                if low_to in rnames:
                    req_to = rnames[low_to]
                elif low_to in ("coordinator", "lead"):
                    crow = conn.execute(
                        "SELECT child_session FROM roster WHERE scope_id=? AND state!='retired' AND lower(role_profile) IN ('coordinator','lead') ORDER BY started_ts ASC LIMIT 1",
                        (scope_id,),
                    ).fetchone()
                    if crow and crow["child_session"]:
                        req_to = str(crow["child_session"])
                else:
                    rm = resolve_member(conn, scope_id, clean_to)
                    if rm is not None and rm.get("state") != STATE_RETIRED:
                        req_to = str(rm["child_session"])
        holder = req_to or escalation_target(conn, scope_id, canon_asked)
        holder = OWNER if holder.lower() in (OWNER, "human") else holder
        has_coord_ancestor = _has_coordinator_ancestor(conn, scope_id, scope)
        if is_root_caller and (req_aud == "human" or req_to_was_human):
            aud = "human"
        elif is_root_caller:
            aud = req_aud if req_aud in ("primary", "coordinator", "lead") else "primary"
        elif holder in (OWNER, root_owner):
            aud = req_aud if req_aud in ("primary", "lead", "coordinator") else "primary"
        elif canon_asked == scope_owner:
            if req_aud in ("primary", "lead", "coordinator"):
                aud = req_aud
            else:
                aud = "coordinator" if (int(scope.get("depth") or 0) >= 1 and has_coord_ancestor) else "primary"
        else:
            aud = req_aud if req_aud in ("coordinator", "lead", "primary") else ("coordinator" if (has_coord_ancestor or holder != root_owner) else "primary")
        now, sid = _now(), int(step_id or 0)
        if sid <= 0 and canon_asked:
            found = step_for_session(conn, scope_id, canon_asked)
            sid = int(found["step_id"]) if found else 0
        msg_to = None if (holder == OWNER or aud == "human") else holder
        msg_ref = post_msg(conn, scope_id, canon_asked, _resolve_sender_name(conn, scope_id, canon_asked, scope=scope, member=am), "need_decision",
                           question[:MAX_BODY], to_session=msg_to, audience=aud)
        msg_id = int(msg_ref)
        esc = {"state": "open", "holder": holder, "audience": aud, "asked_by": canon_asked, "question": question[:4000],
               "tried": (tried or "")[:4000], "msg_id": msg_id, "board_seq": msg_ref.board_seq, "created_ts": now, "updated_ts": now}
        if sid > 0:
            conn.execute("UPDATE steps SET escalation_json=?, status=CASE WHEN status='active' THEN 'waiting' ELSE status END WHERE scope_id=? AND step_id=?",
                         (json.dumps(esc, ensure_ascii=False), scope_id, sid))
        return {"ok": True, "scope_id": scope_id, "step_id": sid, "holder": holder, "audience": aud,
                "state": "open", "message_id": msg_id, "board_seq": msg_ref.board_seq}
    return _run_immediate(conn, _op)

def escalation_resolve(conn: sqlite3.Connection, scope_id: str, step_id: int, by_session: str, answer: str) -> dict[str, Any]:
    """Resolve step escalation; if holder is 'owner', ONLY root_scope.owner_session may resolve."""
    ans = (answer or "").strip()
    if not ans:
        raise ValueError("answer is required")
    def _op() -> dict[str, Any]:
        scope, step = scope_get(conn, scope_id), step_get(conn, scope_id, step_id)
        if scope is None or step is None:
            raise ValueError(f"missing scope or step {step_id}")
        esc = _parse_meta(step.get("escalation_json"))
        if esc.get("state") != "open":
            raise ValueError(f"no open escalation on step {step_id}")
        root = scope_get(conn, str(scope["root_swarm_id"])) or scope
        root_owner, holder = str(root.get("owner_session") or ""), str(esc.get("holder") or "")
        if holder == OWNER:
            if not by_session or by_session != root_owner:
                raise PermissionError("escalation is held by owner: only root_scope.owner_session may resolve it")
        elif not by_session or by_session not in {x for x in (holder, str(scope.get("owner_session") or ""), root_owner) if x}:
            raise PermissionError(f"escalation on step {step_id} is held by {holder!r}")
        now = _now()
        esc.update({"state": "resolved", "answer": ans[:8000], "resolved_by": by_session, "resolved_ts": now, "updated_ts": now})
        conn.execute("UPDATE steps SET escalation_json=?, status=CASE WHEN status IN ('waiting', 'blocked') THEN 'active' ELSE status END, ended_ts=CASE WHEN status IN ('waiting', 'blocked') THEN NULL ELSE ended_ts END WHERE scope_id=? AND step_id=?",
                     (json.dumps(esc, ensure_ascii=False), scope_id, int(step_id)))
        mid = int(esc.get("msg_id") or 0)
        if mid > 0:
            conn.execute("UPDATE messages SET resolved_ts=?, resolved_by=? WHERE scope_id=? AND id=? AND resolved_ts IS NULL", (now, by_session, scope_id, mid))
        else:
            asked = str(esc.get("asked_by") or step.get("child_session") or "")
            if asked:
                conn.execute("UPDATE messages SET resolved_ts=?, resolved_by=? WHERE scope_id=? AND kind='need_decision' AND sender_session=? AND resolved_ts IS NULL",
                             (now, by_session, scope_id, asked))
        try:
            post_msg(conn, scope_id, by_session, _resolve_sender_name(conn, scope_id, by_session, scope=scope), "info", f"escalation resolved (step #{step_id}): {ans}"[:MAX_BODY],
                     to_session=str(esc.get("asked_by") or step.get("child_session") or "") or None)
        except Exception:
            pass
        return {"ok": True, "scope_id": scope_id, "step_id": int(step_id), "state": "resolved", "answer": ans[:8000], "resolved_by": by_session}
    return _run_immediate(conn, _op)

def escalation_resolve_msg(conn: sqlite3.Connection, scope_id: str, msg_id: int, by_session: str, answer: str = "") -> dict[str, Any]:
    """Resolve a specific need_decision message (enforcing root owner on audience='human')."""
    def _op() -> dict[str, Any]:
        scope = scope_get(conn, scope_id)
        if scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        row = conn.execute("SELECT * FROM messages WHERE scope_id=? AND id=? AND kind='need_decision'", (scope_id, int(msg_id))).fetchone()
        if row is None:
            raise ValueError(f"no need_decision message #{msg_id} in scope {scope_id!r}")
        root = scope_get(conn, str(scope["root_swarm_id"])) or scope
        root_owner, aud = str(root.get("owner_session") or ""), str(row["audience"] or "").lower()
        holder = str(row["to_session"] or "")
        if aud == "human":
            if not by_session or by_session != root_owner:
                raise PermissionError("human-audience escalation may only be resolved by root_scope.owner_session")
        elif not by_session or by_session not in {x for x in (holder, str(scope.get("owner_session") or ""), root_owner) if x}:
            raise PermissionError(f"escalation #{msg_id} cannot be resolved by {by_session!r}")
        now = _now()
        conn.execute("UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN ? ELSE resolved_by END WHERE scope_id=? AND id=?",
                     (now, by_session, scope_id, int(msg_id)))
        if aud != "human":
            _resolve_non_human_escalations_tx(conn, scope_id, msg_id=int(msg_id), target_sessions=(str(row["sender_session"] or ""),), by_session=by_session, now=now, unwait=True)
        ans = (answer or "").strip()
        if ans and str(row["sender_session"] or ""):
            try:
                post_msg(conn, scope_id, by_session, _resolve_sender_name(conn, scope_id, by_session, scope=scope), "info", f"reply (#{msg_id}): {ans}"[:MAX_BODY], to_session=str(row["sender_session"]))
            except Exception:
                pass
        return {"ok": True, "scope_id": scope_id, "message_id": int(msg_id), "resolved_by": by_session, "resolved_ts": now}
    return _run_immediate(conn, _op)

def scope_has_open_human_escalation(conn: sqlite3.Connection, scope_id: str) -> bool:
    """Return True if scope_id has any unresolved human-audience escalation message or step escalation."""
    if not scope_id:
        return False
    row = conn.execute(
        "SELECT 1 FROM messages WHERE scope_id=? AND kind='need_decision' AND resolved_ts IS NULL AND lower(COALESCE(audience, ''))='human' LIMIT 1",
        (scope_id,),
    ).fetchone()
    if row is not None:
        return True
    for st in conn.execute("SELECT escalation_json FROM steps WHERE scope_id=? AND escalation_json IS NOT NULL", (scope_id,)).fetchall():
        esc = _parse_meta(st["escalation_json"])
        if esc.get("state") == "open" and str(esc.get("audience") or "").lower() == "human":
            return True
    return False


def resolve_watchdog_pause(conn: sqlite3.Connection, scope_id: str, resolver_session: str) -> int:
    """Resolve open [Watchdog Pause] human escalations on scope_id when owner/primary resumes control."""
    if not scope_id:
        return 0
    res_by = (resolver_session or "owner")[:120]
    def _op() -> int:
        now = _now()
        return int(conn.execute(
            "UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN ? ELSE resolved_by END"
            " WHERE scope_id=? AND kind='need_decision' AND resolved_ts IS NULL"
            " AND lower(COALESCE(audience, ''))='human' AND body LIKE '[Watchdog Pause]%'",
            (now, res_by, scope_id),
        ).rowcount or 0)
    return int(_run_immediate(conn, _op))

def escalation_resolve_for_session(conn: sqlite3.Connection, scope_id: str, target_session: str, by_session: str) -> int:
    """Resolve open step/audience escalations (or already-read reports) raised by target_session without wiping unread hive_post reports."""
    if not (scope_id and target_session):
        return 0
    def _op() -> int:
        m = member_row(conn, scope_id, target_session)
        canon = str(m["child_session"]) if m else target_session
        tip = str(m.get("tip_session_id") or "") if m else ""
        sess_ids = tuple(dict.fromkeys(x for x in (canon, target_session, tip) if x))
        by_m = member_row(conn, scope_id, by_session) if by_session else None
        by_ids = tuple(dict.fromkeys(x for x in (by_session, str(by_m["child_session"]) if by_m else "", str(by_m.get("tip_session_id") or "") if by_m else "") if x))
        seen_floor = 0
        if by_ids:
            ph = ",".join("?" * len(by_ids))
            cur_row = conn.execute(f"SELECT COALESCE(MAX(last_read), 0) AS n FROM cursors WHERE scope_id=? AND child_session IN ({ph})", (scope_id, *by_ids)).fetchone()
            seen_floor = max(int(cur_row["n"]) if cur_row else 0, int(by_m.get("last_wake_seq") or 0) if by_m else 0)
        return _resolve_non_human_escalations_tx(
            conn, scope_id, target_sessions=sess_ids, by_session=by_session or "coordinator",
            now=_now(), unwait=True, only_seen_or_escalations=True, seen_floor=seen_floor,
        )
    return int(_run_immediate(conn, _op))


# ── Roster & Artifacts ───────────────────────────────────────────────────────
def member_row(conn: sqlite3.Connection, scope_id: str, session_id: str) -> dict[str, Any] | None:
    if not (scope_id and session_id):
        return None
    row = conn.execute(
        "SELECT * FROM roster WHERE scope_id=? AND (child_session=? OR (tip_session_id!='' AND tip_session_id=?)) LIMIT 1",
        (scope_id, session_id, session_id),
    ).fetchone()
    return dict(row) if row else None

roster_row = member_row
roster_find_by_session = member_row

def roster_find_in_tree(conn: sqlite3.Connection, root_swarm_id: str, session_id: str) -> dict[str, Any] | None:
    if not (root_swarm_id and session_id):
        return None
    row = conn.execute(
        "SELECT r.* FROM roster r JOIN scopes s ON r.scope_id=s.scope_id"
        " WHERE s.root_swarm_id=? AND (r.child_session=? OR (r.tip_session_id!='' AND r.tip_session_id=?))"
        " ORDER BY (r.state!='retired') DESC, r.started_ts DESC LIMIT 1",
        (root_swarm_id, session_id, session_id),
    ).fetchone()
    return dict(row) if row else None

def roster_update_tip(conn: sqlite3.Connection, session_id: str, new_tip: str, *, bump_compaction: bool = False) -> int:
    if not (session_id and new_tip):
        return 0
    sql = ("UPDATE roster SET tip_session_id=?" + (", compaction_count=compaction_count+1" if bump_compaction else "")
           + ", last_seen_ts=? WHERE child_session=? OR (tip_session_id!='' AND tip_session_id=?)")
    n = int(_run_immediate(conn, lambda: int(conn.execute(sql, (new_tip, _now(), session_id, session_id)).rowcount or 0)))
    if n > 0 and _partition_context_for_conn(conn) is not None:
        r = conn.execute("SELECT scope_id, child_session FROM roster WHERE tip_session_id=? ORDER BY last_seen_ts DESC LIMIT 1", (new_tip,)).fetchone()
        if r is not None:
            m = member_row(conn, str(r["scope_id"]), str(r["child_session"]))
            _partition_sync_member(conn, str(r["scope_id"]), m)
    return n

def roster_list(conn: sqlite3.Connection, scope_id: str) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM roster WHERE scope_id=? ORDER BY started_ts ASC", (scope_id,)).fetchall()]

roster = roster_list

def roster_try_reserve_spawn(
    conn: sqlite3.Connection, scope_id: str, role_name: str, role_profile: str, placeholder_session: str,
    *, parent_session: str = "", ephemeral: bool | int = False, allowed_paths: Any = None, max_members: int | None = None,
) -> tuple[bool, dict[str, Any] | None, str]:
    """Atomically check open scope, active role_name uniqueness, and budget, reserving a spawning slot."""
    if not placeholder_session:
        raise ValueError("placeholder_session is required")
    clean_name = (role_name or "").strip()[:128]
    prof = (role_profile or "coder").strip().lower()
    paths_s = _to_json(list(allowed_paths) if isinstance(allowed_paths, (list, tuple, set)) else (allowed_paths or []), "[]")
    def _op() -> tuple[bool, dict[str, Any] | None, str]:
        scope = scope_get(conn, scope_id)
        if scope is None or scope.get("state") != "open" or scope.get("closed_ts"):
            return False, None, f"scope {scope_id!r} is not open"
        if clean_name:
            existing = conn.execute("SELECT * FROM roster WHERE scope_id=? AND lower(role_name)=lower(?) AND state!='retired' LIMIT 1", (scope_id, clean_name)).fetchone()
            if existing is not None:
                return False, dict(existing), "exists"
        bud = _budget_snapshot(conn, str(scope["root_swarm_id"]), scope_id, max_members_override=max_members)
        if not bud["ok"]:
            return False, None, f"member budget reached ({bud['tree_live']}/{bud['tree_cap']})"
        now, pid = _now(), os.getpid()
        conn.execute(
            "INSERT INTO roster(scope_id, child_session, role_name, role_profile, parent_session, ephemeral, state,"
            " channels, started_ts, last_seen_ts, tip_session_id, allowed_paths_json, owner_pid, boot_epoch_id, orphaned)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, '*', ?, ?, ?, ?, ?, ?, 0)",
            (scope_id, placeholder_session, clean_name, prof, parent_session or "", 1 if ephemeral else 0, STATE_SPAWNING, now, now, placeholder_session, paths_s, pid, BOOT_EPOCH_ID),
        )
        conn.execute("INSERT OR IGNORE INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, ?, '*', COALESCE((SELECT MAX(id) FROM messages WHERE scope_id=?), 0))",
                     (scope_id, placeholder_session, scope_id))
        return True, member_row(conn, scope_id, placeholder_session), "reserved"
    return _run_immediate(conn, _op)

def roster_promote_spawn(
    conn: sqlite3.Connection, scope_id: str, placeholder_session: str, child_session: str, *, subagent_id: str = "",
    goal: str = "", context: str = "", toolsets: Any = None, model: str = "", provider: str = "", endpoint: str = "",
    root_parent_session_id: str = "", allowed_paths: Any = None,
) -> dict[str, Any] | None:
    """Atomically promote a reserved spawning placeholder to a live child_session with immutable Turn-1 resume metadata."""
    if not (scope_id and child_session):
        return None
    ts_json = _to_json(list(toolsets) if isinstance(toolsets, (list, tuple, set)) else (toolsets if toolsets is not None else []), "[]")
    ap_json = _to_json(list(allowed_paths) if isinstance(allowed_paths, (list, tuple, set)) else (allowed_paths if allowed_paths is not None else []), "[]")
    def _op() -> dict[str, Any] | None:
        now, pid = _now(), os.getpid()
        ph = conn.execute("SELECT * FROM roster WHERE scope_id=? AND child_session=?", (scope_id, placeholder_session)).fetchone() if placeholder_session else None
        ex = conn.execute("SELECT * FROM roster WHERE scope_id=? AND child_session=?", (scope_id, child_session)).fetchone()
        if placeholder_session and placeholder_session != child_session:
            conn.execute("UPDATE steps SET child_session=? WHERE scope_id=? AND child_session=?", (child_session, scope_id, placeholder_session))
            conn.execute("UPDATE claims SET holder_session=?, heartbeat_ts=? WHERE scope_id=? AND holder_session=?", (child_session, now, scope_id, placeholder_session))
            conn.execute("UPDATE messages SET to_session=? WHERE scope_id=? AND to_session=?", (child_session, scope_id, placeholder_session))
            for cur_r in conn.execute("SELECT channel, last_read FROM cursors WHERE scope_id=? AND child_session=?", (scope_id, placeholder_session)).fetchall():
                conn.execute("INSERT INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, ?, ?, ?) ON CONFLICT(scope_id, child_session, channel) DO UPDATE SET last_read=MAX(cursors.last_read, excluded.last_read)",
                             (scope_id, child_session, cur_r["channel"], int(cur_r["last_read"] or 0)))
            conn.execute("DELETE FROM cursors WHERE scope_id=? AND child_session=?", (scope_id, placeholder_session))
        if ph is not None and ex is None and placeholder_session != child_session:
            conn.execute(
                "UPDATE roster SET child_session=?, tip_session_id=?, subagent_id=COALESCE(NULLIF(?, ''), subagent_id),"
                " goal=CASE WHEN goal='' THEN ? ELSE goal END, context=CASE WHEN context='' THEN ? ELSE context END,"
                " toolsets_json=CASE WHEN toolsets_json IN ('','[]') THEN ? ELSE toolsets_json END,"
                " model=CASE WHEN ?='' THEN model ELSE ? END, provider=CASE WHEN ?='' THEN provider ELSE ? END,"
                " endpoint=CASE WHEN ?='' THEN endpoint ELSE ? END,"
                " root_parent_session_id=CASE WHEN root_parent_session_id='' THEN ? ELSE root_parent_session_id END,"
                " allowed_paths_json=CASE WHEN ? IN ('','[]') THEN allowed_paths_json ELSE ? END,"
                " state='active', stopped_ts=NULL, last_seen_ts=?, owner_pid=?, boot_epoch_id=?, orphaned=0 WHERE scope_id=? AND child_session=?",
                (child_session, child_session, subagent_id or "", goal or "", context or "", ts_json,
                 model or "", model or "", provider or "", provider or "", endpoint or "", endpoint or "",
                 root_parent_session_id or "", ap_json, ap_json, now, pid, BOOT_EPOCH_ID, scope_id, placeholder_session),
            )
        elif ex is not None:
            if ph is not None and placeholder_session != child_session:
                conn.execute("DELETE FROM roster WHERE scope_id=? AND child_session=?", (scope_id, placeholder_session))
            conn.execute(
                "UPDATE roster SET tip_session_id=CASE WHEN tip_session_id='' THEN ? ELSE tip_session_id END,"
                " subagent_id=COALESCE(NULLIF(?, ''), subagent_id),"
                " goal=CASE WHEN goal='' THEN ? ELSE goal END, context=CASE WHEN context='' THEN ? ELSE context END,"
                " toolsets_json=CASE WHEN toolsets_json IN ('','[]') THEN ? ELSE toolsets_json END,"
                " model=CASE WHEN ?='' THEN model ELSE ? END, provider=CASE WHEN ?='' THEN provider ELSE ? END,"
                " endpoint=CASE WHEN ?='' THEN endpoint ELSE ? END,"
                " root_parent_session_id=CASE WHEN root_parent_session_id='' THEN ? ELSE root_parent_session_id END,"
                " allowed_paths_json=CASE WHEN ? IN ('','[]') THEN allowed_paths_json ELSE ? END,"
                " state='active', stopped_ts=NULL, last_seen_ts=?, owner_pid=?, boot_epoch_id=?, orphaned=0 WHERE scope_id=? AND child_session=?",
                (child_session, subagent_id or "", goal or "", context or "", ts_json,
                 model or "", model or "", provider or "", provider or "", endpoint or "", endpoint or "",
                 root_parent_session_id or "", ap_json, ap_json, now, pid, BOOT_EPOCH_ID, scope_id, child_session),
            )
        else:
            return roster_upsert(conn, scope_id, child_session, subagent_id=subagent_id or None, model=model, provider=provider,
                                 goal=goal, context=context, toolsets=toolsets, endpoint=endpoint, tip_session_id=child_session,
                                 allowed_paths=allowed_paths, root_parent_session_id=root_parent_session_id, state=STATE_ACTIVE)
        return member_row(conn, scope_id, child_session)
    out = _run_immediate(conn, _op)
    _partition_sync_member(conn, scope_id, out)
    return out

def roster_upsert(
    conn: sqlite3.Connection, scope_id: str, child_session: str, *, subagent_id: str | None = None,
    role_name: str = "", role_profile: str = "coder", parent_session: str = "", model: str = "",
    provider: str = "", worktree_path: str = "", ephemeral: bool | int = 0, state: str = STATE_ACTIVE, channels: Any = "*",
    goal: str = "", context: str = "", toolsets: Any = None, endpoint: str = "", tip_session_id: str = "",
    allowed_paths: Any = None, root_parent_session_id: str = "",
) -> dict[str, Any]:
    if not child_session:
        raise ValueError("child_session is required")
    st = state if state in STATES else STATE_ACTIVE
    raw_ch = [c for c in re.split(r"[,\s]+", channels) if c] if isinstance(channels, str) else (channels or [])
    vals = [normalise_channel(c) for c in raw_ch if c != "*"]
    stored_ch = "*" if (not raw_ch or "*" in raw_ch or not vals) else ",".join(dict.fromkeys(vals))
    ts_json = _to_json(list(toolsets) if isinstance(toolsets, (list, tuple, set)) else (toolsets if toolsets is not None else []), "[]")
    ap_json = _to_json(list(allowed_paths) if isinstance(allowed_paths, (list, tuple, set)) else (allowed_paths if allowed_paths is not None else []), "[]")
    def _op() -> dict[str, Any]:
        ex = member_row(conn, scope_id, child_session)
        canon = str(ex["child_session"]) if ex else child_session
        tip = tip_session_id or (child_session if ex and canon != child_session else "") or canon
        now, pid = _now(), os.getpid()
        conn.execute(
            "INSERT INTO roster(scope_id, child_session, subagent_id, role_name, role_profile, parent_session,"
            " model, provider, worktree_path, ephemeral, state, channels, started_ts, last_seen_ts,"
            " goal, context, toolsets_json, endpoint, tip_session_id, allowed_paths_json, root_parent_session_id, owner_pid, boot_epoch_id, orphaned)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0) ON CONFLICT(scope_id, child_session) DO UPDATE SET"
            " subagent_id=COALESCE(excluded.subagent_id, roster.subagent_id),"
            " role_name=CASE WHEN excluded.role_name!='' THEN excluded.role_name ELSE roster.role_name END,"
            " role_profile=excluded.role_profile, parent_session=CASE WHEN excluded.parent_session!='' THEN excluded.parent_session ELSE roster.parent_session END,"
            " model=CASE WHEN excluded.model!='' THEN excluded.model ELSE roster.model END,"
            " provider=CASE WHEN excluded.provider!='' THEN excluded.provider ELSE roster.provider END,"
            " worktree_path=CASE WHEN excluded.worktree_path!='' THEN excluded.worktree_path ELSE roster.worktree_path END,"
            " ephemeral=excluded.ephemeral, state=excluded.state, channels=excluded.channels, stopped_ts=NULL, last_seen_ts=excluded.last_seen_ts, owner_pid=excluded.owner_pid, boot_epoch_id=excluded.boot_epoch_id, orphaned=0,"
            " goal=CASE WHEN roster.goal='' THEN excluded.goal ELSE roster.goal END,"
            " context=CASE WHEN roster.context='' THEN excluded.context ELSE roster.context END,"
            " toolsets_json=CASE WHEN roster.toolsets_json IN ('','[]') THEN excluded.toolsets_json ELSE roster.toolsets_json END,"
            " endpoint=CASE WHEN roster.endpoint='' THEN excluded.endpoint ELSE roster.endpoint END,"
            " tip_session_id=CASE WHEN ?='' THEN roster.tip_session_id ELSE excluded.tip_session_id END,"
            " allowed_paths_json=CASE WHEN excluded.allowed_paths_json IN ('','[]') THEN roster.allowed_paths_json ELSE excluded.allowed_paths_json END,"
            " root_parent_session_id=CASE WHEN roster.root_parent_session_id='' THEN excluded.root_parent_session_id ELSE roster.root_parent_session_id END",
            (scope_id, canon, subagent_id, (role_name or "").strip()[:128], (role_profile or "coder").strip().lower(),
             parent_session or "", model or "", provider or "", worktree_path or "", 1 if ephemeral else 0, st, stored_ch, now, now,
             goal or "", context or "", ts_json, endpoint or "", tip, ap_json, root_parent_session_id or "", pid, BOOT_EPOCH_ID, tip_session_id or ""),
        )
        conn.execute("INSERT OR IGNORE INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, ?, '*', COALESCE((SELECT MAX(id) FROM messages WHERE scope_id=?), 0))",
                     (scope_id, canon, scope_id))
        out = member_row(conn, scope_id, canon)
        assert out is not None
        return out
    out = _run_immediate(conn, _op)
    _partition_sync_member(conn, scope_id, out)
    return out

def roster_try_wake(
    conn: sqlite3.Connection, scope_id: str, child_session: str, *,
    expected_states: tuple[str, ...] = (STATE_WAITING, STATE_IDLE, STATE_SLEEPING, STATE_DORMANT, STATE_ERROR),
    target_state: str = STATE_ACTIVE, min_cooldown_s: float = 0.0,
) -> dict[str, Any] | None:
    """Atomically claim a parked/errored teammate for wakeup under BEGIN IMMEDIATE."""
    if not (scope_id and child_session) or not expected_states:
        return None
    def _op() -> dict[str, Any] | None:
        scope = scope_get(conn, scope_id)
        if scope is None or scope.get("state") != "open" or scope.get("closed_ts"):
            return None
        m = member_row(conn, scope_id, child_session)
        if m is None or m.get("state") == STATE_RETIRED or m.get("state") not in expected_states:
            return None
        now = _now()
        if min_cooldown_s > 0 and m.get("last_turn_end_ts") and (now - float(m["last_turn_end_ts"])) < float(min_cooldown_s):
            return None
        cs = str(m["child_session"])
        cur = conn.execute(
            f"UPDATE roster SET state=?, wake_count=wake_count+1, stopped_ts=NULL, pending_wake=0, last_seen_ts=?, owner_pid=?, boot_epoch_id=?, orphaned=0 WHERE scope_id=? AND child_session=? AND state IN ({','.join('?' * len(expected_states))})",
            (target_state, now, os.getpid(), BOOT_EPOCH_ID, scope_id, cs, *expected_states),
        )
        return member_row(conn, scope_id, cs) if cur.rowcount == 1 else None
    return _run_immediate(conn, _op)

def roster_rollback_wake(
    conn: sqlite3.Connection, scope_id: str, child_session: str, *, next_state: str = STATE_ERROR, summary: str = "",
) -> dict[str, Any] | None:
    """Roll back wake_count increment when wake dispatch fails before _run_child_lifecycle."""
    if not (scope_id and child_session):
        return None
    st = next_state if next_state in (STATE_WAITING, STATE_IDLE, STATE_SLEEPING, STATE_DORMANT, STATE_ERROR) else STATE_ERROR
    def _op() -> dict[str, Any] | None:
        m = member_row(conn, scope_id, child_session)
        if m is None or m.get("state") == STATE_RETIRED:
            return m
        cs, now = str(m["child_session"]), _now()
        conn.execute(
            "UPDATE roster SET state=?, wake_count=MAX(0, wake_count-1), stopped_ts=?, last_seen_ts=? WHERE scope_id=? AND child_session=? AND state!='retired'",
            (st, now, now, scope_id, cs),
        )
        return member_row(conn, scope_id, cs)
    return _run_immediate(conn, _op)

def roster_touch(conn: sqlite3.Connection, scope_id: str, session_id: str) -> bool:
    """Heartbeat active roster row with current timestamp and owner_pid."""
    if not (scope_id and session_id):
        return False
    return bool(_run_immediate(conn, lambda: bool(conn.execute(
        "UPDATE roster SET last_seen_ts=?, owner_pid=? WHERE scope_id=? AND (child_session=? OR (tip_session_id!='' AND tip_session_id=?)) AND state!='retired'",
        (_now(), os.getpid(), scope_id, session_id, session_id),
    ).rowcount)))


def _merge_allowed_path_list(existing: Any, additions: list[str]) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    seq = list(existing) if isinstance(existing, list) else []
    for raw in (*seq, *(additions or [])):
        txt = str(raw or "").strip()
        if not txt:
            continue
        k = txt.replace("\\", "/").rstrip("/")
        if os.name == "nt":
            k = k.lower()
        if k not in seen:
            seen.add(k)
            merged.append(txt)
    return merged


_NON_WRITABLE_GRANT_ROLES = frozenset({"researcher", "briefer", "verifier", "auditor", "architect"})
_SYS_GRANT_PREFIXES = ("/etc/", "/usr/", "/bin/", "/sbin/", "/var/", "/proc/", "/sys/", "/system/", "c:/windows/", "c:/program files/", "c:/program files (x86)/")


def _extract_workspace_root(scope: dict[str, Any], member: dict[str, Any], step_rows: list[Any]) -> str:
    cands: list[str] = []
    for sr in step_rows:
        pkt = _parse_meta(sr["work_packet_json"])
        for k in ("workspace_root", "cwd", "work_dir"):
            if pkt.get(k):
                cands.append(str(pkt[k]))
    if member.get("worktree_path"):
        cands.append(str(member["worktree_path"]))
    for raw_json in (scope.get("loop_spec_json"), scope.get("vision_anchor_json")):
        obj = _parse_meta(raw_json)
        for k in ("workspace_root", "cwd", "work_dir"):
            if obj.get(k):
                cands.append(str(obj[k]))
    sp = str(scope.get("scope_path") or "").strip()
    if sp and sp != "/" and re.match(r"^(?:[A-Za-z]:[/\\]|/(?!sw-|sp-|scope))", sp):
        cands.append(sp)
    for c in cands:
        txt = c.strip()
        if txt and txt not in ("/", "\\"):
            return txt
    return ""


def _validate_grant_paths(clean_add: list[str], ws_root: str) -> str:
    if not clean_add:
        return "add_paths must be a non-empty list of concrete paths"
    abs_root: Path | None = Path(ws_root).resolve() if ws_root else None
    for raw in clean_add:
        if "\x00" in raw or "\n" in raw or "\r" in raw:
            return f"invalid characters in path {raw!r}"
        if "*" in raw or "?" in raw:
            return f"wildcards are not allowed in grant_paths ({raw!r}); specify concrete file or subdirectory paths"
        norm_slash = raw.replace("\\", "/").strip()
        if norm_slash in ("", ".", "./", "/", "//") or norm_slash.startswith("//") or re.match(r"^[A-Za-z]:/?$", norm_slash):
            return f"bare drive or root paths cannot be granted ({raw!r})"
        parts = [pt for pt in norm_slash.split("/") if pt and pt != "."]
        if any(pt == ".." for pt in parts) or re.search(r"(?:^|[\\/])\.\.(?:[\\/]|$)", raw):
            return f"path traversal ('..') is not allowed in grant_paths ({raw!r})"
        low_slash = norm_slash.lower().rstrip("/") + "/"
        if any(low_slash.startswith(sp) for sp in _SYS_GRANT_PREFIXES):
            return f"system path cannot be granted ({raw!r})"
        if abs_root is not None:
            is_abs = Path(raw).is_absolute() or bool(re.match(r"^[A-Za-z]:[/\\]", raw))
            try:
                resolved = Path(raw).resolve() if is_abs else (abs_root / raw).resolve()
            except Exception:
                return f"unresolvable path {raw!r}"
            if resolved == abs_root or abs_root not in resolved.parents:
                return f"path {raw!r} is outside scope workspace_root ({ws_root!r})"
    return ""


def grant_member_paths(conn: sqlite3.Connection, scope_id: str, session_id: str, add_paths: list[str]) -> dict[str, Any]:
    """Atomically validate and merge add_paths into roster.allowed_paths_json and active steps.work_packet_json."""
    if not isinstance(add_paths, (list, tuple, set)):
        return {"ok": False, "error": "add_paths must be a non-empty list of paths", "allowed_paths": []}
    clean_add = [str(p or "").strip() for p in add_paths if str(p or "").strip()]
    if not clean_add or len(clean_add) != len(list(add_paths)):
        return {"ok": False, "error": "add_paths cannot be empty or contain blank entries", "allowed_paths": []}
    def _op() -> dict[str, Any]:
        scope = scope_get(conn, scope_id)
        if scope is None or scope.get("state") == "closed" or scope.get("closed_ts"):
            return {"ok": False, "error": f"scope {scope_id!r} is missing or closed", "allowed_paths": []}
        m = member_row(conn, scope_id, session_id) or resolve_member(conn, scope_id, session_id)
        if m is None:
            return {"ok": False, "error": f"member {session_id!r} not found in scope {scope_id!r}", "allowed_paths": []}
        if m.get("state") == STATE_RETIRED:
            return {"ok": False, "error": f"member {m.get('role_name') or session_id!r} is retired", "allowed_paths": []}
        canon = str(m["child_session"])
        tip = str(m.get("tip_session_id") or "")
        rel_ids = tuple(dict.fromkeys(x for x in (canon, session_id, tip) if x))
        ph = ",".join("?" * len(rel_ids))
        step_rows = conn.execute(
            f"SELECT step_id, role_profile, work_packet_json FROM steps WHERE scope_id=? AND child_session IN ({ph}) AND status IN ('pending', 'active', 'waiting')",
            (scope_id, *rel_ids),
        ).fetchall()
        raw_role = str(m.get("role_profile") or "").strip().lower()
        prof = _policies.resolve_role_profile(raw_role or "coder")
        if prof.name in _NON_WRITABLE_GRANT_ROLES or not prof.allow_write_by_default:
            return {
                "ok": False,
                "error": f"Cannot grant writable paths to read-only role {prof.name!r}; spawn or promote to a writable role instead",
                "allowed_paths": [],
            }
        for sr in step_rows:
            s_prof = _policies.resolve_role_profile(str(sr["role_profile"] or prof.name))
            pkt = _parse_meta(sr["work_packet_json"])
            if pkt.get("read_only") is True or s_prof.name in _NON_WRITABLE_GRANT_ROLES or not s_prof.allow_write_by_default:
                return {
                    "ok": False,
                    "error": f"Cannot grant writable paths to read-only role {s_prof.name!r}; spawn or promote to a writable role instead",
                    "allowed_paths": [],
                }
        ws_root = _extract_workspace_root(scope, m, step_rows)
        val_err = _validate_grant_paths(clean_add, ws_root)
        if val_err:
            return {"ok": False, "error": val_err, "allowed_paths": []}
        conflicts = [c for c in claim_conflicts_prefix(conn, scope_id, canon, clean_add) if c.get("holder_session") not in rel_ids]
        if conflicts:
            holder_lbl = conflicts[0].get("holder_label") or conflicts[0].get("holder_session") or "another teammate"
            return {
                "ok": False,
                "error": f"claim conflict granting {clean_add!r}: already held by {holder_lbl}",
                "conflicts": conflicts,
                "allowed_paths": [],
            }
        try:
            cur_paths = json.loads(m.get("allowed_paths_json") or "[]")
            if not isinstance(cur_paths, list):
                cur_paths = []
        except Exception:
            cur_paths = []
        unbounded_writer = bool(prof.allow_write_by_default and tuple(prof.default_path_globs) == ("**",) and not cur_paths)
        if unbounded_writer:
            merged = []
        else:
            merged = _merge_allowed_path_list(cur_paths, clean_add)
            conn.execute(
                "UPDATE roster SET allowed_paths_json=? WHERE scope_id=? AND child_session=?",
                (json.dumps(merged, ensure_ascii=False), scope_id, canon),
            )
        updated_steps: list[int] = []
        for sr in step_rows:
            pkt = _parse_meta(sr["work_packet_json"])
            s_cur = pkt.get("allowed_paths")
            if unbounded_writer and not s_cur:
                continue
            pkt["allowed_paths"] = _merge_allowed_path_list(s_cur, clean_add)
            conn.execute(
                "UPDATE steps SET work_packet_json=? WHERE scope_id=? AND step_id=?",
                (json.dumps(pkt, ensure_ascii=False), scope_id, int(sr["step_id"])),
            )
            updated_steps.append(int(sr["step_id"]))
        return {
            "ok": True,
            "scope_id": scope_id,
            "session_id": canon,
            "role_name": m.get("role_name") or "",
            "already_unbounded": unbounded_writer,
            "allowed_paths": merged,
            "updated_steps": updated_steps,
        }
    return _run_immediate(conn, _op)

def roster_advance_wake_seq(
    conn: sqlite3.Connection,
    scope_id: str,
    child_session: str,
    wake_seq: int,
    steer_ids: list[int] | None = None,
) -> int:
    """Advance roster.last_wake_seq and ack injected steer IDs on wake dispatch."""
    if not (scope_id and child_session):
        return 0
    wseq = max(0, int(wake_seq or 0))
    clean_steers = [int(x) for x in (steer_ids or []) if int(x or 0) > 0]
    def _op() -> int:
        now = _now()
        if wseq > 0:
            conn.execute(
                "UPDATE roster SET last_wake_seq=MAX(COALESCE(last_wake_seq, 0), ?) WHERE scope_id=? AND (child_session=? OR (tip_session_id!='' AND tip_session_id=?))",
                (wseq, scope_id, child_session, child_session),
            )
        if clean_steers:
            conn.execute(
                f"UPDATE messages SET steer_delivered_ts=COALESCE(steer_delivered_ts, ?) WHERE scope_id=? AND id IN ({','.join('?' * len(clean_steers))})",
                (now, scope_id, *clean_steers),
            )
        row = conn.execute(
            "SELECT COALESCE(last_wake_seq, 0) AS n FROM roster WHERE scope_id=? AND (child_session=? OR (tip_session_id!='' AND tip_session_id=?)) LIMIT 1",
            (scope_id, child_session, child_session),
        ).fetchone()
        return int(row["n"]) if row else 0
    return int(_run_immediate(conn, _op))


def roster_park(
    conn: sqlite3.Connection, scope_id: str, child_session: str, *, tip_session_id: str = "",
    release_claims: bool = True, next_state: str = STATE_WAITING, last_wake_seq: int = 0, summary: str = "",
) -> dict[str, Any]:
    """Atomically park a teammate in waiting/error, release claims, and return tail unread mentions."""
    def _op() -> dict[str, Any]:
        m = member_row(conn, scope_id, child_session)
        if m is None:
            return {"parked": False, "roster": None, "unread_mentions": []}
        cs = str(m["child_session"])
        if m.get("state") == STATE_RETIRED:
            return {"parked": False, "roster": m, "unread_mentions": []}
        now = _now()
        st = next_state if next_state in (STATE_WAITING, STATE_IDLE, STATE_SLEEPING, STATE_ERROR) else STATE_WAITING
        cur_row = conn.execute(
            "SELECT COALESCE(MAX(last_read), 0) AS n FROM cursors WHERE scope_id=? AND child_session IN (?, ?)",
            (scope_id, cs, child_session),
        ).fetchone()
        new_wake_seq = max(int(m.get("last_wake_seq") or 0), int(last_wake_seq or 0), int(cur_row["n"]) if cur_row else 0)
        conn.execute(
            "UPDATE roster SET state=?, tip_session_id=CASE WHEN ?!='' THEN ? ELSE tip_session_id END,"
            " stopped_ts=?, last_seen_ts=?, last_turn_end_ts=?, last_wake_seq=? WHERE scope_id=? AND child_session=? AND state!='retired'",
            (st, tip_session_id or "", tip_session_id or "", now, now, now, new_wake_seq, scope_id, cs),
        )
        if release_claims:
            rel_ids = tuple(dict.fromkeys(x for x in (cs, child_session, tip_session_id or str(m.get("tip_session_id") or "")) if x))
            ph_rel = ",".join("?" * len(rel_ids))
            rel_rows = conn.execute(f"SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session IN ({ph_rel})", (scope_id, *rel_ids)).fetchall()
            conn.execute(f"DELETE FROM claims WHERE scope_id=? AND holder_session IN ({ph_rel})", (scope_id, *rel_ids))
            for rr in rel_rows:
                _log_claim_history(conn, scope_id, str(rr["item"]), holder_session=str(rr["holder_session"] or cs), action="release", actor_session="roster_park", lease_gen=int(rr["lease_gen"] or 1), ts=now, expires_ts=float(rr["expires_ts"] or 0.0))
        unread = unread_mentions_for(conn, scope_id, cs, after_seq=new_wake_seq, include_broadcast=False)
        return {"parked": True, "roster": member_row(conn, scope_id, cs), "unread_mentions": unread}
    return _run_immediate(conn, _op)

def reconcile_stale_active_on_boot(conn: sqlite3.Connection, boot_ts: float, *, active_sessions: Any = None) -> int:
    """Reconcile prior-epoch / dead-PID / owner_pid=0 stale spawning/active/waiting rows, mark orphaned=1, set pending_wake=1, never burn max_attempts."""
    live_set = {str(x) for x in (active_sessions or ()) if x}
    cur_pid = os.getpid()
    def _op() -> int:
        rows = conn.execute(
            "SELECT r.scope_id, r.child_session, r.tip_session_id, r.state, r.started_ts, r.last_seen_ts, r.owner_pid, r.boot_epoch_id, s.state AS scope_state"
            " FROM roster r LEFT JOIN scopes s ON r.scope_id=s.scope_id WHERE r.state IN ('spawning', 'active', 'waiting')"
        ).fetchall()
        if not rows:
            return 0
        now, reconciled = _now(), 0
        for r in rows:
            sid, cs, tip = str(r["scope_id"]), str(r["child_session"]), str(r["tip_session_id"] or "")
            if cs in live_set or (tip and tip in live_set):
                continue
            pid = int(r["owner_pid"] or 0)
            row_epoch = str(r["boot_epoch_id"] or "").strip()
            is_prior_epoch = bool(row_epoch and row_epoch != BOOT_EPOCH_ID)
            is_dead_other_pid = bool(pid > 0 and pid != cur_pid)
            if is_dead_other_pid:
                if _pid_is_alive(pid):
                    continue
            else:
                seen = float(r["last_seen_ts"] if r["last_seen_ts"] is not None else (r["started_ts"] or 0.0))
                if not is_prior_epoch and seen >= float(boot_ts):
                    continue
            # Do not mark already-parked waiting rows as freshly reconciled unless they are prior-epoch/dead-PID with open work
            if r["state"] == "waiting" and not (is_prior_epoch or is_dead_other_pid or pid == 0):
                continue
            has_active_step = False
            if str(r["scope_state"] or "") == "open":
                has_active_step = conn.execute(
                    "SELECT 1 FROM steps WHERE scope_id=? AND status='active' AND child_session IN (?, ?) LIMIT 1",
                    (sid, cs, tip or cs),
                ).fetchone() is not None
            if r["state"] == "waiting" and not has_active_step:
                continue
            is_unborn_spawning = bool(r["state"] == "spawning" and (has_active_step or cs.startswith("spawning:")))
            if is_unborn_spawning:
                conn.execute(
                    "UPDATE roster SET state='retired', pending_wake=0, orphaned=1, stopped_ts=COALESCE(stopped_ts, ?), last_seen_ts=?"
                    " WHERE scope_id=? AND child_session=? AND state='spawning'",
                    (now, now, sid, cs),
                )
            else:
                pw = 1 if (has_active_step and (is_dead_other_pid or is_prior_epoch or pid == 0)) else 0
                conn.execute(
                    "UPDATE roster SET state='waiting', pending_wake=MAX(COALESCE(pending_wake, 0), ?), orphaned=1, stopped_ts=COALESCE(stopped_ts, ?), last_seen_ts=?"
                    " WHERE scope_id=? AND child_session=? AND state IN ('spawning','active','waiting')",
                    (pw, now, now, sid, cs),
                )
            rel_ids = tuple(dict.fromkeys(x for x in (cs, tip) if x))
            ph_rel = ",".join("?" * len(rel_ids))
            rel_claims = conn.execute(
                f"SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session IN ({ph_rel})",
                (sid, *rel_ids),
            ).fetchall()
            conn.execute(f"DELETE FROM claims WHERE scope_id=? AND holder_session IN ({ph_rel})", (sid, *rel_ids))
            for rc in rel_claims:
                _log_claim_history(conn, sid, str(rc["item"]), holder_session=str(rc["holder_session"] or cs), action="release", actor_session="boot_reconcile", lease_gen=int(rc["lease_gen"] or 1), ts=now, expires_ts=float(rc["expires_ts"] or 0.0))
            if is_unborn_spawning and has_active_step:
                conn.execute(
                    "UPDATE steps SET status='pending', orphaned=1, child_session=NULL, subagent_id=NULL WHERE scope_id=? AND status='active' AND child_session IN (?, ?)",
                    (sid, cs, tip or cs),
                )
            elif has_active_step:
                # Mark active step orphaned=1 without consuming attempt/max_attempts
                conn.execute(
                    "UPDATE steps SET orphaned=1 WHERE scope_id=? AND status='active' AND child_session IN (?, ?)",
                    (sid, cs, tip or cs),
                )
            reconciled += 1
        return reconciled
    return int(_run_immediate(conn, _op))

def roster_reactivate_dormant(
    conn: sqlite3.Connection,
    scope_id: str,
    member_name: str,
    *,
    state: str = STATE_WAITING,
) -> dict[str, Any]:
    """Reactivate a dormant teammate in an open scope while keeping its warm child_session intact."""
    raw_ref = str(member_name or "").strip()
    clean_ref = raw_ref.lstrip("@").strip()
    if not (scope_id and clean_ref):
        return {"ok": False, "reactivated": False, "error": "scope_id and member_name are required"}
    target_st = state if state in (STATE_WAITING, STATE_ACTIVE, STATE_IDLE) else STATE_WAITING

    def _op() -> dict[str, Any]:
        scope = scope_get(conn, scope_id)
        if scope is None or scope.get("state") != "open" or scope.get("closed_ts"):
            return {"ok": False, "reactivated": False, "error": f"scope {scope_id!r} is not open"}
        m = member_row(conn, scope_id, raw_ref) or resolve_member(conn, scope_id, clean_ref)
        if m is None:
            return {"ok": False, "reactivated": False, "error": f"member {raw_ref!r} not found in scope {scope_id!r}"}
        cur_state = str(m.get("state") or "")
        if cur_state == STATE_RETIRED:
            return {"ok": False, "reactivated": False, "retired": True, "error": f"member {m.get('role_name') or raw_ref!r} is retired"}
        cs = str(m["child_session"])
        was_dormant = cur_state == STATE_DORMANT
        if was_dormant or target_st != cur_state:
            now = _now()
            conn.execute(
                "UPDATE roster SET state=?, stopped_ts=NULL, last_seen_ts=?, owner_pid=? WHERE scope_id=? AND child_session=? AND state!='retired'",
                (target_st, now, os.getpid(), scope_id, cs),
            )
        updated = member_row(conn, scope_id, cs)
        return {
            "ok": True,
            "reactivated": was_dormant,
            "already_live": not was_dormant,
            "scope_id": scope_id,
            "member_name": str((updated or m).get("role_name") or clean_ref),
            "child_session": cs,
            "state": str((updated or {}).get("state") or target_st),
            "roster": updated,
        }

    res = _run_immediate(conn, _op)
    if res.get("ok") and res.get("roster") is not None:
        _partition_sync_member(conn, scope_id, res.get("roster"))
    return res


def roster_depart(conn: sqlite3.Connection, scope_id: str, child_session: str, status: str = "done", summary: str = "") -> bool:
    def _op() -> bool:
        m = member_row(conn, scope_id, child_session)
        cs = str(m["child_session"]) if m else child_session
        now = _now()
        return bool(conn.execute("UPDATE roster SET state=CASE WHEN state IN ('retired', 'dormant') THEN state ELSE 'idle' END, stopped_ts=?, last_seen_ts=? WHERE scope_id=? AND child_session=?",
                                 (now, now, scope_id, cs)).rowcount)
    return bool(_run_immediate(conn, _op))

def roster_retire(conn: sqlite3.Connection, scope_id: str, child_session: str, summary: str = "", *, fail_waiting: bool = True) -> bool:
    def _op() -> bool:
        m = member_row(conn, scope_id, child_session)
        if m is None:
            return False
        cs, tip, now = str(m["child_session"]), str(m.get("tip_session_id") or ""), _now()
        rel_ids = tuple(dict.fromkeys(x for x in (cs, child_session, tip) if x))
        ph = ",".join("?" * len(rel_ids))
        conn.execute("UPDATE roster SET state='retired', pending_wake=0, stopped_ts=?, last_seen_ts=? WHERE scope_id=? AND child_session=?", (now, now, scope_id, cs))
        conn.execute(f"DELETE FROM claims WHERE scope_id=? AND holder_session IN ({ph})", (scope_id, *rel_ids))
        step_cond = "status IN ('active', 'waiting')" if fail_waiting else "status='active'"
        conn.execute(f"UPDATE steps SET status='failed', ended_ts=? WHERE scope_id=? AND child_session IN ({ph}) AND {step_cond}", (now, scope_id, *rel_ids))
        _resolve_non_human_escalations_tx(conn, scope_id, target_sessions=rel_ids, by_session="retired", now=now, unwait=False)
        scope = scope_get(conn, scope_id)
        new_holder = (scope.get("owner_session") or OWNER) if scope else OWNER
        for st in conn.execute("SELECT step_id, escalation_json FROM steps WHERE scope_id=? AND escalation_json IS NOT NULL", (scope_id,)).fetchall():
            esc = _parse_meta(st["escalation_json"])
            if esc.get("state") == "open" and esc.get("holder") in rel_ids:
                esc.update({"holder": new_holder, "updated_ts": now})
                conn.execute("UPDATE steps SET escalation_json=? WHERE scope_id=? AND step_id=?", (json.dumps(esc, ensure_ascii=False), scope_id, int(st["step_id"])))
        return True
    ok = bool(_run_immediate(conn, _op))
    if ok:
        sc = scope_get(conn, scope_id)
        _publish_scope_event(
            conn,
            "lifecycle.retired",
            root_swarm_id=str(sc.get("root_swarm_id") or scope_id) if sc else scope_id,
            scope_id=scope_id,
            session_id=child_session,
            payload={"scope_id": scope_id, "session_id": child_session},
        )
    return ok

def resolve_member(conn: sqlite3.Connection, scope_id: str, ref: str) -> dict[str, Any] | None:
    target = (ref or "").strip()
    if not target:
        return None
    members = roster_list(conn, scope_id)
    for pool in ([m for m in members if m.get("state") != STATE_RETIRED], members):
        for m in pool:
            if target in (m.get("child_session"), m.get("tip_session_id"), m.get("subagent_id")) or (m.get("role_name") or "").strip().lower() == target.lower():
                return m
    return None

_SHA_SUFFIX_RE = re.compile(r"#[0-9a-f]{6,16}$", re.IGNORECASE)

def _clean_artifact_name(raw_name: str) -> str:
    clean = _SHA_SUFFIX_RE.sub("", (raw_name or "").strip()).strip()[:128]
    return clean

def _artifact_stem(raw_name: str) -> str:
    clean = _clean_artifact_name(raw_name).lower()
    if not clean:
        return ""
    p = Path(clean)
    if p.suffix and p.stem:
        return p.stem.lower()
    return clean

def _evidence_cmd_key(raw_body: str, raw_meta: dict[str, Any]) -> str:
    cmd = str(raw_meta.get("command") or "").strip()
    if not cmd:
        lines = (raw_body or "").splitlines()
        first = lines[0].strip() if lines else ""
        cmd = first[2:].strip() if first.startswith("$ ") else first
    return _norm_cmd(cmd) if cmd else ""

def artifact_add(
    conn: sqlite3.Connection,
    scope_id: str,
    producer_session: str,
    name: str,
    type_value: str = "delta",
    body: str = "",
    meta: Any = None,
    step_id: int = 0,
    attempt: int = 1,
    git_tree_sha: str = "",
    *,
    mime_type: str = "",
    byte_size: int = 0,
    sha256: str = "",
    uri: str = "",
    message_id: int = 0,
) -> dict[str, Any]:
    clean_name, tv = _clean_artifact_name(name), (type_value or "delta").strip().lower()
    if not producer_session or not clean_name or tv not in ARTIFACT_TYPES or len(body or "") > MAX_ARTIFACT_BODY:
        raise ValueError("invalid artifact parameters")
    att, sid, meta_s = max(1, int(attempt or 1)), int(step_id or 0), _to_json(meta, "{}")
    mime_s = (mime_type or "").strip()[:128]
    sha_s = (sha256 or "").strip().lower()[:128]
    uri_s = (uri or "").strip()[:512]
    bsize = max(0, int(byte_size or 0)) or len((body or "").encode("utf-8", errors="replace"))
    msg_int = max(0, int(message_id or 0))
    tree_s = (git_tree_sha or "").strip()
    stem = _artifact_stem(clean_name)
    new_meta = _parse_meta(meta_s)
    new_cmd_key = _evidence_cmd_key(body or "", new_meta) if (tv == "evidence" and not sha_s) else ""
    new_body_norm = (body or "").strip()
    def _op() -> dict[str, Any]:
        now = _now()
        if sha_s and stem:
            same_sha_rows = conn.execute(
                "SELECT * FROM artifacts WHERE scope_id=? AND lower(COALESCE(sha256, ''))=? ORDER BY id DESC",
                (scope_id, sha_s),
            ).fetchall()
            dup = next((r for r in same_sha_rows if _artifact_stem(str(r["name"] or "")) == stem), None)
            if dup is not None:
                dup_id = int(dup["id"])
                dup_name = _clean_artifact_name(str(dup["name"] or "")) or clean_name
                final_name = clean_name if (Path(clean_name).suffix and not Path(dup_name).suffix) else dup_name
                old_tv = str(dup["type"] or "file").strip().lower()
                final_tv = tv if (old_tv == "file" and tv != "file") else old_tv
                merged_meta = _parse_meta(dup["meta_json"])
                merged_meta.update({k: v for k, v in new_meta.items() if v not in ("", None)})
                final_meta_s = json.dumps(merged_meta, ensure_ascii=False)
                final_body = (body or "") or str(dup["body"] or "")
                final_mime = mime_s or str(dup["mime_type"] or "")
                final_bsize = bsize or int(dup["byte_size"] or 0)
                final_uri = uri_s or str(dup["uri"] or "")
                final_msg = int(dup["message_id"] or 0) or msg_int
                final_ver = int(dup["version"] or 1)
                try:
                    conn.execute(
                        "UPDATE artifacts SET name=?, type=?, body=?, meta_json=?, git_tree_sha=COALESCE(NULLIF(git_tree_sha, ''), ?),"
                        " created_ts=?, mime_type=?, byte_size=?, uri=?, message_id=? WHERE id=?",
                        (final_name, final_tv, final_body, final_meta_s, tree_s, now, final_mime, final_bsize, final_uri, final_msg, dup_id),
                    )
                except sqlite3.IntegrityError:
                    final_name = dup_name
                    conn.execute(
                        "UPDATE artifacts SET type=?, body=?, meta_json=?, created_ts=?, mime_type=?, byte_size=?, uri=?, message_id=? WHERE id=?",
                        (final_tv, final_body, final_meta_s, now, final_mime, final_bsize, final_uri, final_msg, dup_id),
                    )
                return {
                    "id": dup_id, "name": final_name, "type": final_tv, "step_id": int(dup["step_id"] or sid),
                    "attempt": int(dup["attempt"] or att), "version": final_ver, "replaced": True, "deduplicated": True,
                    "mime_type": final_mime, "byte_size": final_bsize, "sha256": sha_s, "uri": final_uri, "message_id": final_msg,
                }
        elif not sha_s:
            if sid > 0:
                cand_rows = conn.execute(
                    "SELECT * FROM artifacts WHERE scope_id=? AND lower(COALESCE(sha256, ''))='' AND type=?"
                    " AND step_id=? AND attempt=? AND producer_session=? ORDER BY id DESC",
                    (scope_id, tv, sid, att, producer_session),
                ).fetchall()
            else:
                cand_rows = conn.execute(
                    "SELECT * FROM artifacts WHERE scope_id=? AND lower(COALESCE(sha256, ''))='' AND type=?"
                    " AND step_id=0 ORDER BY id DESC",
                    (scope_id, tv),
                ).fetchall()
            dup = None
            for r in cand_rows:
                r_name = _clean_artifact_name(str(r["name"] or ""))
                r_body_norm = str(r["body"] or "").strip()
                if tv == "evidence":
                    r_cmd_key = _evidence_cmd_key(str(r["body"] or ""), _parse_meta(r["meta_json"]))
                    if (
                        (r_name == clean_name and (r_body_norm == new_body_norm or sid > 0 or str(r["producer_session"] or "") == producer_session))
                        or (new_cmd_key and r_cmd_key == new_cmd_key)
                    ):
                        dup = r
                        break
                elif r_name == clean_name and r_body_norm == new_body_norm:
                    dup = r
                    break
            if dup is not None:
                dup_id = int(dup["id"])
                dup_name = _clean_artifact_name(str(dup["name"] or "")) or clean_name
                merged_meta = _parse_meta(dup["meta_json"])
                merged_meta.update({k: v for k, v in new_meta.items() if v not in ("", None)})
                if tv == "evidence" and new_meta.get("valid") is True and new_meta.get("stale") is not True:
                    merged_meta.pop("stale", None)
                    merged_meta.pop("invalidated_by_tree", None)
                    merged_meta.pop("invalidated_ts", None)
                final_meta_s = json.dumps(merged_meta, ensure_ascii=False)
                final_body = (body or "") if (body or tv == "evidence") else str(dup["body"] or "")
                final_tree = tree_s if tv == "evidence" else (tree_s or str(dup["git_tree_sha"] or ""))
                final_mime = mime_s or str(dup["mime_type"] or "")
                final_bsize = bsize or int(dup["byte_size"] or 0)
                final_uri = uri_s or str(dup["uri"] or "")
                final_msg = int(dup["message_id"] or 0) or msg_int
                final_ver = int(dup["version"] or 1)
                conn.execute(
                    "UPDATE artifacts SET body=?, meta_json=?, git_tree_sha=?, created_ts=?,"
                    " mime_type=?, byte_size=?, uri=?, message_id=? WHERE id=?",
                    (final_body, final_meta_s, final_tree, now, final_mime, final_bsize, final_uri, final_msg, dup_id),
                )
                return {
                    "id": dup_id, "name": dup_name, "type": tv, "step_id": int(dup["step_id"] or sid),
                    "attempt": int(dup["attempt"] or att), "version": final_ver, "replaced": True, "deduplicated": True,
                    "mime_type": final_mime, "byte_size": final_bsize, "sha256": sha_s, "uri": final_uri, "message_id": final_msg,
                }
        row = conn.execute(
            "SELECT id, COALESCE(version, 1) AS version FROM artifacts"
            " WHERE scope_id=? AND producer_session=? AND step_id=? AND name=? AND attempt=?"
            " ORDER BY COALESCE(version, 1) DESC, id DESC LIMIT 1",
            (scope_id, producer_session, sid, clean_name, att),
        ).fetchone()
        next_ver = (int(row["version"] or 1) + 1) if row is not None else 1
        replaced = False
        try:
            art_id = int(conn.execute(
                "INSERT INTO artifacts(scope_id, step_id, attempt, name, type, body, meta_json, git_tree_sha, producer_session, created_ts,"
                " mime_type, byte_size, sha256, uri, message_id, version)"
                " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (scope_id, sid, att, clean_name, tv, body or "", meta_s, tree_s, producer_session, now,
                 mime_s, bsize, sha_s, uri_s, msg_int, next_ver),
            ).lastrowid or 0)
        except sqlite3.IntegrityError:
            if row is None:
                raise
            art_id = int(row["id"])
            replaced = True
            conn.execute(
                "UPDATE artifacts SET type=?, body=?, meta_json=?, git_tree_sha=?, created_ts=?,"
                " mime_type=?, byte_size=?, sha256=?, uri=?, message_id=?, version=? WHERE id=?",
                (tv, body or "", meta_s, tree_s, now, mime_s, bsize, sha_s, uri_s, msg_int, next_ver, art_id),
            )
        return {
            "id": art_id, "name": clean_name, "type": tv, "step_id": sid, "attempt": att,
            "version": next_ver, "replaced": replaced, "mime_type": mime_s, "byte_size": bsize,
            "sha256": sha_s, "uri": uri_s, "message_id": msg_int,
        }
    return _run_immediate(conn, _op)

def artifact_list(conn: sqlite3.Connection, scope_id: str, *, step_id: int | None = None,
                  attempt: int | None = None, type_value: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    sql, params = "SELECT * FROM artifacts WHERE scope_id=?", [scope_id]
    for col, val in (("step_id", int(step_id) if step_id is not None else None), ("attempt", int(attempt) if attempt is not None else None), ("type", type_value)):
        if val is not None and val != "":
            sql, params = sql + f" AND {col}=?", [*params, val]
    return [dict(r) for r in conn.execute(sql + " ORDER BY id DESC LIMIT ?", (*params, max(1, int(limit or 200)))).fetchall()]

def artifact_get(conn: sqlite3.Connection, scope_id: str, name: str, step_id: int = 0, attempt: int | None = None) -> dict[str, Any] | None:
    sql = "SELECT * FROM artifacts WHERE scope_id=? AND step_id=? AND name=?" + (" AND attempt=?" if attempt is not None else "")
    params: list[Any] = [scope_id, int(step_id or 0), (name or "").strip()] + ([int(attempt)] if attempt is not None else [])
    row = conn.execute(sql + " ORDER BY COALESCE(version, 1) DESC, id DESC LIMIT 1", params).fetchone()
    return dict(row) if row else None


# ── Artifact Annotations (v12 ADE) ───────────────────────────────────────────
_ANNOTATION_SEVERITIES = frozenset({"info", "nit", "suggestion", "minor", "major", "blocker"})

def _norm_ann_severity(raw: Any) -> str:
    s = str(raw or "nit").strip().lower()
    if s in ("critical", "error", "blocking"):
        return "blocker"
    return s if s in _ANNOTATION_SEVERITIES else "nit"

def _format_annotation(r: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(r)
    return {
        "id": int(d["id"]),
        "scope_id": str(d["scope_id"]),
        "artifact_id": int(d["artifact_id"]),
        "author_session": str(d.get("author_session") or ""),
        "author_name": str(d.get("author_name") or ""),
        "severity": str(d.get("severity") or "nit"),
        "anchor": _parse_meta(d.get("anchor_json")),
        "body": str(d.get("body") or ""),
        "resolved": bool(int(d.get("resolved") or 0)),
        "created_ts": float(d.get("created_ts") or 0.0),
    }

def artifact_annotate(
    conn: sqlite3.Connection,
    scope_id: str,
    artifact_id: int,
    *,
    body: str,
    severity: str = "nit",
    anchor: Any = None,
    author_session: str = "",
    author_name: str = "",
) -> dict[str, Any]:
    """Attach a structured inline/visual annotation to an existing artifact."""
    txt = (body or "").strip()
    if not scope_id or int(artifact_id or 0) <= 0 or not txt:
        raise ValueError("scope_id, artifact_id, and non-empty body are required")
    sev = _norm_ann_severity(severity)
    anchor_s = _to_json(anchor, "{}")
    def _op() -> dict[str, Any]:
        art = conn.execute("SELECT id FROM artifacts WHERE scope_id=? AND id=?", (scope_id, int(artifact_id))).fetchone()
        if art is None:
            raise ValueError(f"artifact #{artifact_id} not found in scope {scope_id!r}")
        m = member_row(conn, scope_id, author_session) if author_session else None
        canon = str(m["child_session"]) if m else str(author_session or "")
        aname = (author_name or (str(m.get("role_name") or "") if m else "")).strip()[:128]
        now = _now()
        ann_id = int(conn.execute(
            "INSERT INTO artifact_annotations(scope_id, artifact_id, author_session, author_name, severity, anchor_json, body, resolved, created_ts)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, 0, ?)",
            (scope_id, int(artifact_id), canon, aname, sev, anchor_s, txt[:16_000], now),
        ).lastrowid or 0)
        row = conn.execute("SELECT * FROM artifact_annotations WHERE id=?", (ann_id,)).fetchone()
        assert row is not None
        out = _format_annotation(row)
        out["ok"] = True
        return out
    return _run_immediate(conn, _op)

def artifact_annotations_list(conn: sqlite3.Connection, scope_id: str, artifact_id: int) -> list[dict[str, Any]]:
    """List annotations for artifact_id inside scope_id in chronological order."""
    if not scope_id or int(artifact_id or 0) <= 0:
        return []
    rows = conn.execute(
        "SELECT * FROM artifact_annotations WHERE scope_id=? AND artifact_id=? ORDER BY id ASC",
        (scope_id, int(artifact_id)),
    ).fetchall()
    return [_format_annotation(r) for r in rows]


# ── Shared Workspace Memory / Facts (v12 ADE) ────────────────────────────────
def _decode_json_val(raw: str | None) -> Any:
    try:
        return json.loads(raw if raw is not None else "{}")
    except Exception:
        return raw or ""

def _format_fact(r: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(r)
    return {
        "id": int(d["id"]),
        "scope_id": str(d["scope_id"]),
        "project_key": str(d.get("project_key") or ""),
        "namespace": str(d.get("namespace") or "workspace"),
        "key": str(d.get("key") or ""),
        "value": _decode_json_val(d.get("value_json")),
        "kind": str(d.get("kind") or "env"),
        "confidence": float(d.get("confidence") if d.get("confidence") is not None else 0.8),
        "status": str(d.get("status") or "active"),
        "author_session": str(d.get("author_session") or ""),
        "author_name": str(d.get("author_name") or ""),
        "evidence_ref": str(d.get("evidence_ref") or ""),
        "supersedes_id": int(d.get("supersedes_id") or 0),
        "created_ts": float(d.get("created_ts") or 0.0),
    }

FACT_KINDS = frozenset({"env", "port", "schema", "contract", "cmd", "decision", "artifact", "convention"})

def fact_put(
    conn: sqlite3.Connection,
    scope_id: str,
    key: str,
    value: Any,
    *,
    kind: str = "env",
    namespace: str = "workspace",
    confidence: Any = 0.8,
    author_session: str = "",
    author_name: str = "",
    evidence_ref: str = "",
    project_key: str = "",
    supersedes_id: int = 0,
) -> dict[str, Any]:
    """Record a typed workspace/project fact atomically, superseding prior active entries for (scope_id, namespace, key)."""
    clean_key = (key or "").strip()[:160]
    if not scope_id or not clean_key:
        raise ValueError("scope_id and key are required")
    ns = (namespace or "workspace").strip().lower()[:64] or "workspace"
    if kind is None:
        kd = "env"
    elif not isinstance(kind, str):
        return {"ok": False, "error": f"invalid fact kind {kind!r}; expected one of: {', '.join(sorted(FACT_KINDS))}"}
    else:
        kd = kind.strip().lower() or "env"
    if kd not in FACT_KINDS:
        return {"ok": False, "error": f"invalid fact kind {kind!r}; expected one of: {', '.join(sorted(FACT_KINDS))}"}
    if confidence is None:
        conf = 0.8
    elif isinstance(confidence, bool):
        return {"ok": False, "error": "confidence must be a finite number between 0.0 and 1.0"}
    else:
        try:
            conf = float(confidence)
        except (TypeError, ValueError):
            return {"ok": False, "error": "confidence must be a finite number between 0.0 and 1.0"}
        if math.isnan(conf) or math.isinf(conf) or conf < 0.0 or conf > 1.0:
            return {"ok": False, "error": "confidence must be a finite number between 0.0 and 1.0"}
    pk = (project_key or "").strip()[:160]
    val_json = json.dumps(value, ensure_ascii=False)
    def _op() -> dict[str, Any]:
        scope = scope_get(conn, scope_id)
        if scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        m = member_row(conn, scope_id, author_session) if author_session else None
        canon = str(m["child_session"]) if m else str(author_session or "")
        aname = (author_name or (str(m.get("role_name") or "") if m else "")).strip()[:128]
        prev_rows = conn.execute(
            "SELECT id FROM facts WHERE scope_id=? AND lower(trim(key))=lower(?) AND status IN ('active', 'verified') ORDER BY id DESC",
            (scope_id, clean_key),
        ).fetchall()
        sup_id = int(supersedes_id or 0) or (int(prev_rows[0]["id"]) if prev_rows else 0)
        if prev_rows:
            conn.execute(
                "UPDATE facts SET status='superseded' WHERE scope_id=? AND lower(trim(key))=lower(?) AND status IN ('active', 'verified')",
                (scope_id, clean_key),
            )
        if int(supersedes_id or 0) > 0:
            conn.execute("UPDATE facts SET status='superseded' WHERE id=? AND scope_id=?", (int(supersedes_id), scope_id))
        now = _now()
        fid = int(conn.execute(
            "INSERT INTO facts(scope_id, project_key, namespace, key, value_json, kind, confidence, status, author_session, author_name, evidence_ref, supersedes_id, created_ts)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?)",
            (scope_id, pk, ns, clean_key, val_json, kd, conf, canon, aname, (evidence_ref or "").strip()[:512], sup_id, now),
        ).lastrowid or 0)
        for pr in prev_rows:
            _fts_delete_fact(conn, int(pr["id"]))
        _fts_sync_fact(conn, fid, scope_id, ns, clean_key, val_json, kd)
        row = conn.execute("SELECT * FROM facts WHERE id=?", (fid,)).fetchone()
        assert row is not None
        out = _format_fact(row)
        out["ok"] = True
        return out
    res = _run_immediate(conn, _op)
    if not res.get("ok", True):
        return res
    _publish_scope_event(
        conn,
        "fact.put",
        root_swarm_id=str((scope_get(conn, scope_id) or {}).get("root_swarm_id") or scope_id),
        scope_id=scope_id,
        payload={"fact_id": res["id"], "namespace": ns, "key": clean_key, "kind": kd},
    )
    return res

def fact_query(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    namespace: str | None = None,
    kind: str | None = None,
    since_id: int = 0,
    min_confidence: float = 0.0,
    include_project_key: str = "",
    limit: int = 50,
) -> dict[str, Any]:
    """Query active/verified facts monotonically, strictly bounded to scope_id or same root/owner partition."""
    sc_id = str(scope_id or "").strip()
    floor = max(0, int(since_id or 0))
    if not sc_id:
        return {"ok": False, "error": "scope_id is required for fact_query", "facts": [], "count": 0, "has_more": False, "last_id": floor}
    lim = max(1, min(int(limit or 50), 200))
    pk = (include_project_key or "").strip()[:160]
    min_c = max(0.0, float(min_confidence or 0.0))
    scope_row = scope_get(conn, sc_id)
    if pk and scope_row is not None:
        root_id = str(scope_row.get("root_swarm_id") or sc_id).strip()
        root_owner = _scope_root_owner(conn, sc_id)
        sql = (
            "SELECT f.* FROM facts f"
            " LEFT JOIN scopes fs ON f.scope_id=fs.scope_id"
            " LEFT JOIN scopes fr ON COALESCE(NULLIF(fs.root_swarm_id, ''), f.scope_id)=fr.scope_id"
            " WHERE (f.scope_id=? OR (f.project_key=? AND f.project_key!=''"
            " AND (COALESCE(NULLIF(fs.root_swarm_id, ''), f.scope_id)=?"
            " OR (? != '' AND COALESCE(NULLIF(fr.owner_session, ''), fs.owner_session, '')=?))))"
            " AND f.status IN ('active', 'verified') AND f.confidence>=? AND f.id>?"
        )
        params: list[Any] = [sc_id, pk, root_id, root_owner, root_owner, min_c, floor]
    else:
        sql = "SELECT f.* FROM facts f WHERE f.scope_id=? AND f.status IN ('active', 'verified') AND f.confidence>=? AND f.id>?"
        params = [sc_id, min_c, floor]
    if namespace:
        sql += " AND f.namespace=?"
        params.append(str(namespace).strip().lower()[:64])
    if kind:
        sql += " AND f.kind=?"
        params.append(str(kind).strip().lower()[:48])
    rows = conn.execute(sql + " ORDER BY f.id ASC", tuple(params)).fetchall()
    if pk and rows and scope_row is not None:
        # Prefer scope-local rows or newest same-owner row per (namespace, key) while preserving ascending ID order.
        by_key: dict[tuple[str, str], dict[str, Any]] = {}
        for r in rows:
            d = dict(r)
            k_pair = (str(d["namespace"]), str(d["key"]))
            cur = by_key.get(k_pair)
            if cur is None or (d["scope_id"] == sc_id and cur["scope_id"] != sc_id) or (d["scope_id"] == cur["scope_id"] and int(d["id"]) > int(cur["id"])):
                by_key[k_pair] = d
        deduped = sorted(by_key.values(), key=lambda x: int(x["id"]))
    else:
        deduped = [dict(r) for r in rows]
    has_more = len(deduped) > lim
    items = [_format_fact(r) for r in deduped[:lim]]
    last_id = int(items[-1]["id"]) if items else floor
    return {"ok": True, "scope_id": sc_id, "facts": items, "count": len(items), "has_more": has_more, "last_id": last_id}

def fact_verify(
    conn: sqlite3.Connection,
    scope_id: str,
    fact_id: int,
    *,
    verdict: str = "confirmed",
    evidence_ref: str = "",
    author_session: str = "",
    author_name: str = "",
) -> dict[str, Any]:
    """Confirm or dispute a stored fact and adjust confidence atomically."""
    if not scope_id or int(fact_id or 0) <= 0:
        raise ValueError("scope_id and fact_id are required")
    v_low = (verdict or "confirmed").strip().lower()
    is_confirm = v_low in ("confirmed", "verified", "confirm", "pass", "ok", "true")
    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT * FROM facts WHERE scope_id=? AND id=?", (scope_id, int(fact_id))).fetchone()
        if row is None:
            raise ValueError(f"fact #{fact_id} not found in scope {scope_id!r}")
        cur_conf = float(row["confidence"] if row["confidence"] is not None else 0.8)
        if is_confirm:
            new_status = "verified"
            new_conf = min(1.0, max(cur_conf, 0.95))
        else:
            new_status = "retracted" if v_low == "retracted" else "disputed"
            new_conf = max(0.0, min(cur_conf, 0.25))
        new_ev = (evidence_ref or "").strip()[:512] or str(row["evidence_ref"] or "")
        conn.execute(
            "UPDATE facts SET status=?, confidence=?, evidence_ref=? WHERE id=? AND scope_id=?",
            (new_status, new_conf, new_ev, int(fact_id), scope_id),
        )
        updated = conn.execute("SELECT * FROM facts WHERE id=?", (int(fact_id),)).fetchone()
        assert updated is not None
        out = _format_fact(updated)
        out["ok"] = True
        return out
    return _run_immediate(conn, _op)

def fact_retract(conn: sqlite3.Connection, scope_id: str, fact_id: int, *, reason: str = "", author_session: str = "") -> dict[str, Any]:
    """Retract a stale or incorrect fact so subsequent queries stop surfacing it."""
    if not scope_id or int(fact_id or 0) <= 0:
        raise ValueError("scope_id and fact_id are required")
    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT * FROM facts WHERE scope_id=? AND id=?", (scope_id, int(fact_id))).fetchone()
        if row is None:
            raise ValueError(f"fact #{fact_id} not found in scope {scope_id!r}")
        new_ev = (reason or "").strip()[:512] or str(row["evidence_ref"] or "")
        conn.execute("UPDATE facts SET status='retracted', evidence_ref=? WHERE id=? AND scope_id=?", (new_ev, int(fact_id), scope_id))
        updated = conn.execute("SELECT * FROM facts WHERE id=?", (int(fact_id),)).fetchone()
        assert updated is not None
        out = _format_fact(updated)
        out["ok"] = True
        return out
    return _run_immediate(conn, _op)


# ── Autonomous Task Self-Claiming & Splitting (v12 ADE) ──────────────────────
def step_claim_ready(conn: sqlite3.Connection, scope_id: str, session_id: str, *, step_id: int = 0, role_profile: str = "") -> dict[str, Any]:
    """Atomically claim an unassigned ready pending step under BEGIN IMMEDIATE."""
    if not scope_id or not (session_id or "").strip():
        raise ValueError("scope_id and session_id are required")
    req_sid = max(0, int(step_id or 0))
    req_role = _policies.resolve_role_profile(role_profile).name if (role_profile or "").strip() else ""
    def _op() -> dict[str, Any]:
        m = member_row(conn, scope_id, session_id)
        canon = str(m["child_session"]) if m else str(session_id).strip()
        rows = conn.execute("SELECT * FROM steps WHERE scope_id=? ORDER BY step_id ASC", (scope_id,)).fetchall()
        smap = {int(r["step_id"]): str(r["status"]) for r in rows}
        unassigned_ready = [
            r for r in rows
            if r["status"] == "pending"
            and not str(r["child_session"] or "").strip()
            and _deps_satisfied(r, smap)
        ]
        if req_sid > 0:
            chosen = next((r for r in unassigned_ready if int(r["step_id"]) == req_sid), None)
        elif req_role:
            chosen = next(
                (r for r in unassigned_ready if _policies.resolve_role_profile(str(r["role_profile"] or "")).name == req_role),
                None,
            )
        else:
            chosen = unassigned_ready[0] if unassigned_ready else None
        if chosen is None:
            return {"ok": False, "claimed": False, "step_id": 0, "step": None, "error": "no matching unassigned ready step"}
        sid_chosen = int(chosen["step_id"])
        cur = conn.execute(
            "UPDATE steps SET status='active', child_session=?, started_ts=COALESCE(started_ts, ?)"
            " WHERE scope_id=? AND step_id=? AND status='pending' AND COALESCE(child_session, '')=''",
            (canon, _now(), scope_id, sid_chosen),
        )
        if cur.rowcount != 1:
            return {"ok": False, "claimed": False, "step_id": 0, "step": None, "error": "step claimed concurrently"}
        claimed = step_get(conn, scope_id, sid_chosen)
        return {"ok": True, "claimed": True, "step_id": sid_chosen, "step": claimed}
    return _run_immediate(conn, _op)

def _rewire_dep_expr(expr: Any, old_id: int, new_ids: list[int]) -> Any:
    if isinstance(expr, bool):
        return expr
    if isinstance(expr, (int, str)):
        try:
            if int(expr) == old_id:
                return list(new_ids)
            return int(expr)
        except (TypeError, ValueError):
            return expr
    if isinstance(expr, list):
        out: list[Any] = []
        for item in expr:
            rep = _rewire_dep_expr(item, old_id, new_ids)
            if isinstance(rep, list) and not isinstance(item, list):
                out.extend(rep)
            else:
                out.append(rep)
        return out
    if isinstance(expr, dict):
        nd: dict[str, Any] = {}
        for k, v in expr.items():
            if k in ("all", "any", "on_fail") and isinstance(v, list):
                nd[k] = _rewire_dep_expr(v, old_id, new_ids)
            elif k == "quorum" and isinstance(v, dict):
                q = dict(v)
                if isinstance(q.get("of"), list):
                    q["of"] = _rewire_dep_expr(q["of"], old_id, new_ids)
                nd[k] = q
            else:
                nd[k] = _rewire_dep_expr(v, old_id, new_ids)
        return nd
    return expr

def _extract_dep_ids(expr: Any) -> set[int]:
    out: set[int] = set()
    if isinstance(expr, bool):
        return out
    if isinstance(expr, (int, str)):
        try:
            v = int(expr)
            if v > 0:
                out.add(v)
        except (TypeError, ValueError):
            pass
        return out
    if isinstance(expr, (list, tuple, set)):
        for x in expr:
            out |= _extract_dep_ids(x)
        return out
    if isinstance(expr, dict):
        for k in ("all", "any", "on_fail"):
            if k in expr:
                out |= _extract_dep_ids(expr[k])
        if isinstance(expr.get("quorum"), dict):
            out |= _extract_dep_ids(expr["quorum"].get("of"))
    return out

def _sync_member_roster_after_step_stop_tx(conn: sqlite3.Connection, scope_id: str, child_session: str, now: float) -> None:
    """Atomically park a non-coordinator active roster member to waiting if no open steps remain for it."""
    cs = str(child_session or "").strip()
    if not (scope_id and cs):
        return
    m = member_row(conn, scope_id, cs)
    if m is None:
        return
    if _policies.is_coordinator_role(str(m.get("role_profile") or "")) or str(m.get("state") or "") != STATE_ACTIVE:
        return
    canon = str(m["child_session"])
    tip = str(m.get("tip_session_id") or "")
    rel_ids = tuple(dict.fromkeys(x for x in (canon, cs, tip) if x))
    ph = ",".join("?" * len(rel_ids))
    still_open = conn.execute(
        f"SELECT 1 FROM steps WHERE scope_id=? AND child_session IN ({ph}) AND status IN ('pending', 'active', 'waiting') LIMIT 1",
        (scope_id, *rel_ids),
    ).fetchone()
    if still_open is None:
        conn.execute(
            "UPDATE roster SET state='waiting', pending_wake=0, stopped_ts=COALESCE(stopped_ts, ?), last_seen_ts=?"
            " WHERE scope_id=? AND child_session=? AND state='active'",
            (now, now, scope_id, canon),
        )


def _insert_subtasks_dag_tx(
    conn: sqlite3.Connection,
    scope_id: str,
    subtasks: list[dict[str, Any]],
    *,
    default_role: str = "coder",
    default_kind: str = "lane",
    default_deps: Any = None,
    default_requires_verdict: Any = 0,
    default_git_base_sha: str = "",
    default_race_group: str = "",
    name_prefix: str = "step",
    split_from_step: int | None = None,
    wave_num: int = 1,
) -> tuple[list[int], str | None]:
    """Validate and insert a batch of DAG subtasks atomically inside an active transaction."""
    safe_default_role = str(default_role or "coder").strip().lower()
    if not safe_default_role or _policies.is_coordinator_role(safe_default_role):
        safe_default_role = "coder"
    eff_wave = max(1, int(wave_num or 1))
    created_ids: list[int] = []
    for idx, raw_sub in enumerate(subtasks):
        sub = raw_sub if isinstance(raw_sub, dict) else {"name": str(raw_sub)}
        sname = str(sub.get("name") or sub.get("lane_key") or f"{name_prefix}-{idx + 1}").strip()[:128]
        raw_role = str(sub.get("role_profile") or sub.get("role") or "").strip().lower()
        srole = raw_role if raw_role else safe_default_role
        skind = str(sub.get("kind") or default_kind or "lane").strip().lower()
        raw_pkt = sub.get("work_packet")
        pkt: dict[str, Any] = dict(raw_pkt) if isinstance(raw_pkt, dict) else {}
        if sub.get("objective") and "objective" not in pkt:
            pkt["objective"] = str(sub["objective"])
        if sub.get("allowed_paths") and "allowed_paths" not in pkt:
            ap = sub["allowed_paths"]
            pkt["allowed_paths"] = list(ap) if isinstance(ap, (list, tuple, set)) else [str(ap)]
        if split_from_step:
            pkt["split_from_step"] = int(split_from_step)
        raw_deps = sub.get("depends_on")
        idx_deps = sub.get("depends_on_indices")
        resolved_idx = (
            [created_ids[int(i)] for i in idx_deps if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < idx]
            if isinstance(idx_deps, list)
            else []
        )
        if isinstance(idx_deps, list) or raw_deps is not None:
            if raw_deps is None:
                eff_deps: Any = list(dict.fromkeys(resolved_idx))
            elif not resolved_idx:
                eff_deps = _normalize_depends_on(raw_deps)
            else:
                ext_norm = _normalize_depends_on(raw_deps)
                if isinstance(ext_norm, dict):
                    merged = dict(ext_norm)
                    raw_all = merged.get("all")
                    cur_all = raw_all if isinstance(raw_all, list) else []
                    merged["all"] = list(dict.fromkeys([*resolved_idx, *cur_all]))
                    eff_deps = merged
                elif isinstance(ext_norm, list):
                    eff_deps = list(dict.fromkeys([*resolved_idx, *ext_norm]))
                else:
                    eff_deps = list(dict.fromkeys([*resolved_idx, ext_norm]))
        else:
            eff_deps = default_deps if default_deps is not None else []
        req_v = 1 if sub.get("requires_verdict", default_requires_verdict) else 0
        ev_cmd = str(sub.get("evidence_cmd") or "").strip()
        lk = str(sub.get("lane_key") or sname).strip()[:128]
        rg = str(sub.get("race_group") or default_race_group or "").strip()[:128]
        max_att = max(1, int(sub.get("max_attempts") or _policies.resolve_role_profile(srole).max_attempts))
        step_wave = max(1, int(sub.get("wave_num") or eff_wave))
        new_id = int(conn.execute(
            "INSERT INTO steps(scope_id, name, role_profile, kind, status, attempt, max_attempts, wave_num, depends_on_json,"
            " work_packet_json, requires_verdict, evidence_cmd, git_base_sha, lane_key, race_group)"
            " VALUES(?, ?, ?, ?, 'pending', 1, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (scope_id, sname, srole, skind, max_att, step_wave, json.dumps(_normalize_depends_on(eff_deps), ensure_ascii=False),
             json.dumps(pkt, ensure_ascii=False), req_v, ev_cmd, default_git_base_sha, lk, rg),
        ).lastrowid or 0)
        created_ids.append(new_id)
    return created_ids, None


def plan_steps(
    conn: sqlite3.Connection,
    scope_id: str,
    subtasks: list[dict[str, Any]],
    *,
    actor_session: str = "",
    default_role: str = "coder",
    kind: str = "lane",
    git_base_sha: str = "",
    wave_num: int = 1,
) -> dict[str, Any]:
    """Atomically plan ready/pending DAG steps inside scope_id without modifying or skipping any coordinator anchor step."""
    if not scope_id:
        raise ValueError("scope_id is required")
    if not isinstance(subtasks, list) or not subtasks:
        raise ValueError("subtasks must be a non-empty list")

    def _op() -> dict[str, Any]:
        scope = scope_get(conn, scope_id)
        if scope is None or scope.get("state") != "open" or scope.get("closed_ts"):
            return {"ok": False, "error": f"scope {scope_id!r} is missing or closed"}
        existing_ids = {
            int(r["step_id"])
            for r in conn.execute("SELECT step_id FROM steps WHERE scope_id=?", (scope_id,)).fetchall()
        }
        for idx, raw_sub in enumerate(subtasks):
            sub = raw_sub if isinstance(raw_sub, dict) else {"name": str(raw_sub)}
            idx_deps = sub.get("depends_on_indices")
            if isinstance(idx_deps, list):
                for i in idx_deps:
                    if isinstance(i, bool) or not isinstance(i, int) or i < 0 or i >= idx:
                        return {"ok": False, "error": "Cycle detected: planned step depends_on_indices must reference earlier subtasks only."}
            ext_check = _extract_dep_ids(_normalize_depends_on(sub.get("depends_on")))
            missing = ext_check - existing_ids
            if missing:
                return {"ok": False, "error": f"Unknown depends_on step_id(s): {sorted(missing)}"}
        created_ids, err = _insert_subtasks_dag_tx(
            conn,
            scope_id,
            subtasks,
            default_role=default_role,
            default_kind=kind,
            default_git_base_sha=str(git_base_sha or ""),
            name_prefix="step",
            wave_num=wave_num,
        )
        if err:
            return {"ok": False, "error": err}
        created_rows = [step_get(conn, scope_id, cid) for cid in created_ids]
        return {
            "ok": True,
            "scope_id": scope_id,
            "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
            "created_step_ids": created_ids,
            "steps": [r for r in created_rows if r is not None],
            "actor_session": actor_session,
        }

    res = _run_immediate(conn, _op)
    if not res.get("ok", True):
        return res
    _publish_scope_event(
        conn,
        "steps.planned",
        root_swarm_id=str(res.get("root_swarm_id") or scope_id),
        scope_id=scope_id,
        payload={"created_step_ids": res["created_step_ids"]},
    )
    return res


def step_skip(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    *,
    reason: str = "skipped",
    actor_session: str = "",
    force: bool = False,
) -> dict[str, Any]:
    """Atomically skip a non-coordinator step (or forced step), release step claims, and sync roster."""
    if not scope_id or int(step_id or 0) <= 0:
        raise ValueError("scope_id and valid step_id are required")
    sid_i = int(step_id)
    clean_reason = str(reason or "skipped").strip()[:1000]

    def _op() -> dict[str, Any]:
        st = step_get(conn, scope_id, sid_i)
        if st is None:
            return {"ok": False, "error": f"step #{sid_i} not found in scope {scope_id!r}"}
        rp = str(st.get("role_profile") or "").strip().lower()
        if not force and _policies.is_coordinator_role(rp):
            return {
                "ok": False,
                "error": f"Refused: cannot skip coordinator/lead orchestration step #{sid_i} ({rp}) without force=True.",
                "step_id": sid_i,
                "status": str(st.get("status") or ""),
            }
        if str(st.get("status") or "") in ("done", "skipped"):
            return {"ok": True, "already": True, "scope_id": scope_id, "step_id": sid_i, "status": str(st.get("status") or "")}
        now = _now()
        pkt = _parse_meta(st.get("work_packet_json"))
        pkt["skip_reason"] = clean_reason
        if actor_session:
            pkt["skipped_by"] = actor_session
        esc_raw = st.get("escalation_json")
        if esc_raw:
            esc = _parse_meta(esc_raw)
            if esc.get("state") == "open" and str(esc.get("audience") or "").lower() != "human":
                esc.update({"state": "resolved", "resolved_by": "step_skipped", "resolved_ts": now, "updated_ts": now})
                esc_raw = json.dumps(esc, ensure_ascii=False)
        conn.execute(
            "UPDATE steps SET status='skipped', ended_ts=COALESCE(ended_ts, ?), work_packet_json=?, escalation_json=? WHERE scope_id=? AND step_id=?",
            (now, json.dumps(pkt, ensure_ascii=False), esc_raw, scope_id, sid_i),
        )
        rel_rows = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session=?", (scope_id, f"step:{sid_i}")).fetchall()
        conn.execute("DELETE FROM claims WHERE scope_id=? AND holder_session=?", (scope_id, f"step:{sid_i}"))
        for rr in rel_rows:
            _log_claim_history(conn, scope_id, str(rr["item"]), holder_session=f"step:{sid_i}", action="release", actor_session=actor_session or "step_skip", lease_gen=int(rr["lease_gen"] or 1), ts=now, expires_ts=float(rr["expires_ts"] or 0.0))
        _sync_member_roster_after_step_stop_tx(conn, scope_id, str(st.get("child_session") or ""), now)
        return {"ok": True, "already": False, "scope_id": scope_id, "step_id": sid_i, "status": "skipped", "step": step_get(conn, scope_id, sid_i)}

    return _run_immediate(conn, _op)


def step_cancel(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    *,
    reason: str = "cancelled",
    actor_session: str = "",
    force: bool = False,
) -> dict[str, Any]:
    """Atomically cancel/retire a step, mark work_packet cancelled=True, release step claims, and sync roster."""
    if not scope_id or int(step_id or 0) <= 0:
        raise ValueError("scope_id and valid step_id are required")
    sid_i = int(step_id)
    clean_reason = str(reason or "cancelled").strip()[:1000]

    def _op() -> dict[str, Any]:
        st = step_get(conn, scope_id, sid_i)
        if st is None:
            return {"ok": False, "error": f"step #{sid_i} not found in scope {scope_id!r}"}
        rp = str(st.get("role_profile") or "").strip().lower()
        if not force and _policies.is_coordinator_role(rp):
            return {
                "ok": False,
                "error": f"Refused: cannot cancel coordinator/lead orchestration step #{sid_i} ({rp}) without force=True.",
                "step_id": sid_i,
                "status": str(st.get("status") or ""),
            }
        now = _now()
        pkt = _parse_meta(st.get("work_packet_json"))
        pkt["cancelled"] = True
        pkt["cancel_reason"] = clean_reason
        if actor_session:
            pkt["cancelled_by"] = actor_session
        esc_raw = st.get("escalation_json")
        if esc_raw:
            esc = _parse_meta(esc_raw)
            if esc.get("state") == "open":
                esc.update({"state": "resolved", "resolved_by": "step_cancelled", "resolved_ts": now, "updated_ts": now})
                esc_raw = json.dumps(esc, ensure_ascii=False)
        conn.execute(
            "UPDATE steps SET status='skipped', ended_ts=COALESCE(ended_ts, ?), work_packet_json=?, escalation_json=? WHERE scope_id=? AND step_id=?",
            (now, json.dumps(pkt, ensure_ascii=False), esc_raw, scope_id, sid_i),
        )
        rel_rows = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session=?", (scope_id, f"step:{sid_i}")).fetchall()
        conn.execute("DELETE FROM claims WHERE scope_id=? AND holder_session=?", (scope_id, f"step:{sid_i}"))
        for rr in rel_rows:
            _log_claim_history(conn, scope_id, str(rr["item"]), holder_session=f"step:{sid_i}", action="release", actor_session=actor_session or "step_cancel", lease_gen=int(rr["lease_gen"] or 1), ts=now, expires_ts=float(rr["expires_ts"] or 0.0))
        _sync_member_roster_after_step_stop_tx(conn, scope_id, str(st.get("child_session") or ""), now)
        return {"ok": True, "cancelled": True, "scope_id": scope_id, "step_id": sid_i, "status": "skipped", "step": step_get(conn, scope_id, sid_i)}

    return _run_immediate(conn, _op)


def step_reparent(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    *,
    depends_on: Any = None,
    child_session: str | None = None,
    lane_key: str | None = None,
    actor_session: str = "",
) -> dict[str, Any]:
    """Atomically rewire step dependencies (cycle-checked) and/or reassign child_session/lane_key."""
    if not scope_id or int(step_id or 0) <= 0:
        raise ValueError("scope_id and valid step_id are required")
    sid_i = int(step_id)

    def _op() -> dict[str, Any]:
        st = step_get(conn, scope_id, sid_i)
        if st is None:
            return {"ok": False, "error": f"step #{sid_i} not found in scope {scope_id!r}"}
        updates: list[str] = []
        params: list[Any] = []
        if depends_on is not None:
            norm_deps = _normalize_depends_on(depends_on)
            new_dep_ids = _extract_dep_ids(norm_deps)
            all_steps = conn.execute("SELECT step_id, depends_on_json FROM steps WHERE scope_id=?", (scope_id,)).fetchall()
            existing_ids = {int(r["step_id"]) for r in all_steps}
            missing = new_dep_ids - existing_ids
            if missing:
                return {"ok": False, "error": f"Unknown depends_on step_id(s): {sorted(missing)}"}
            # Ensure sid_i cannot depend on itself or any step that transitively depends on sid_i
            dependents: dict[int, set[int]] = {}
            for r in all_steps:
                rid = int(r["step_id"])
                for d in _extract_dep_ids(_decode_json_val(r["depends_on_json"])):
                    dependents.setdefault(d, set()).add(rid)
            closure: set[int] = {sid_i}
            queue = [sid_i]
            while queue:
                cur_id = queue.pop()
                for nxt in dependents.get(cur_id, ()):
                    if nxt not in closure:
                        closure.add(nxt)
                        queue.append(nxt)
            if new_dep_ids & closure:
                return {"ok": False, "error": f"Cycle detected: step #{sid_i} cannot depend on itself or downstream step(s) {sorted(new_dep_ids & closure)}."}
            updates.append("depends_on_json=?")
            params.append(json.dumps(norm_deps, ensure_ascii=False))
        if child_session is not None:
            updates.append("child_session=?")
            params.append(str(child_session or "").strip() or None)
        if lane_key is not None:
            updates.append("lane_key=?")
            params.append(str(lane_key or "").strip()[:128])
        if updates:
            pkt = _parse_meta(st.get("work_packet_json"))
            if actor_session:
                pkt["reparented_by"] = actor_session
            updates.append("work_packet_json=?")
            params.append(json.dumps(pkt, ensure_ascii=False))
            conn.execute(f"UPDATE steps SET {', '.join(updates)} WHERE scope_id=? AND step_id=?", (*params, scope_id, sid_i))
        return {"ok": True, "scope_id": scope_id, "step_id": sid_i, "step": step_get(conn, scope_id, sid_i)}

    return _run_immediate(conn, _op)


def worktree_register(
    conn: sqlite3.Connection,
    scope_id: str,
    wt_path: str,
    *,
    step_id: int | None = None,
    lane_key: str = "",
    branch_name: str = "",
    base_sha: str = "",
    status: str = "active",
) -> dict[str, Any]:
    """Register or update a worktree lifecycle row in the worktrees tracking table."""
    if not (scope_id and wt_path):
        raise ValueError("scope_id and wt_path are required")
    def _op() -> dict[str, Any]:
        now = _now()
        cur = conn.execute(
            "INSERT INTO worktrees(scope_id, step_id, lane_key, wt_path, branch_name, base_sha, status, created_ts)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
            (scope_id, int(step_id) if step_id else None, str(lane_key or "")[:128], str(wt_path), str(branch_name or "")[:200], str(base_sha or "")[:128], str(status or "active")[:32], now),
        )
        row = conn.execute("SELECT * FROM worktrees WHERE id=?", (int(cur.lastrowid or 0),)).fetchone()
        return dict(row) if row else {}
    return _run_immediate(conn, _op)


def worktree_mark_cleaned(conn: sqlite3.Connection, scope_id: str, wt_path: str = "", *, wt_id: int = 0, status: str = "cleaned") -> int:
    """Mark tracked worktree row(s) as cleaned/removed."""
    if not scope_id:
        return 0
    def _op() -> int:
        now = _now()
        if wt_id > 0:
            return int(conn.execute("UPDATE worktrees SET status=?, cleaned_ts=? WHERE scope_id=? AND id=?", (status, now, scope_id, int(wt_id))).rowcount or 0)
        if wt_path:
            return int(conn.execute("UPDATE worktrees SET status=?, cleaned_ts=? WHERE scope_id=? AND wt_path=?", (status, now, scope_id, str(wt_path))).rowcount or 0)
        return int(conn.execute("UPDATE worktrees SET status=?, cleaned_ts=? WHERE scope_id=? AND cleaned_ts IS NULL", (status, now, scope_id)).rowcount or 0)
    return int(_run_immediate(conn, _op))


def worktree_list(conn: sqlite3.Connection, scope_id: str, *, status: str = "") -> list[dict[str, Any]]:
    """List worktree tracking rows for scope_id."""
    if not scope_id:
        return []
    if status:
        rows = conn.execute("SELECT * FROM worktrees WHERE scope_id=? AND status=? ORDER BY id ASC", (scope_id, status)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM worktrees WHERE scope_id=? ORDER BY id ASC", (scope_id,)).fetchall()
    return [dict(r) for r in rows]


def step_split(conn: sqlite3.Connection, scope_id: str, parent_step_id: int, subtasks: list[dict[str, Any]], *, actor_session: str = "") -> dict[str, Any]:
    """Atomically split a non-coordinator parent_step_id into ordered/DAG subtasks and rewire downstream depends_on references."""
    if not scope_id or int(parent_step_id or 0) <= 0:
        raise ValueError("scope_id and valid parent_step_id are required")
    if not isinstance(subtasks, list) or not subtasks:
        raise ValueError("subtasks must be a non-empty list")
    pid = int(parent_step_id)
    def _op() -> dict[str, Any]:
        pstep = step_get(conn, scope_id, pid)
        if pstep is None:
            raise ValueError(f"step #{pid} not found in scope {scope_id!r}")
        pstep_role = str(pstep.get("role_profile") or "").strip().lower()
        if _policies.is_coordinator_role(pstep_role):
            return {
                "ok": False,
                "error": f"Refused: cannot split or skip coordinator/lead anchor step #{pid} ({pstep_role}); use plan_steps(...) instead.",
                "parent_step_id": pid,
            }
        if pstep.get("status") in ("done", "skipped"):
            raise ValueError(f"cannot split terminal step #{pid} ({pstep.get('status')})")
        try:
            orig_deps = json.loads(pstep.get("depends_on_json") or "[]")
        except Exception:
            orig_deps = []
        # Pre-compute transitive downstream closure of pid and validate all subtasks atomically before writes.
        dependents: dict[int, set[int]] = {}
        for row_s in conn.execute("SELECT step_id, depends_on_json FROM steps WHERE scope_id=?", (scope_id,)).fetchall():
            sid_s = int(row_s["step_id"])
            for dep_id in _extract_dep_ids(_decode_json_val(row_s["depends_on_json"])):
                dependents.setdefault(dep_id, set()).add(sid_s)
        downstream_closure: set[int] = {pid}
        queue = [pid]
        while queue:
            cur_id = queue.pop()
            for nxt_id in dependents.get(cur_id, ()):
                if nxt_id not in downstream_closure:
                    downstream_closure.add(nxt_id)
                    queue.append(nxt_id)
        for idx, raw_sub in enumerate(subtasks):
            sub = raw_sub if isinstance(raw_sub, dict) else {"name": str(raw_sub)}
            idx_deps = sub.get("depends_on_indices")
            if isinstance(idx_deps, list):
                for i in idx_deps:
                    if isinstance(i, bool) or not isinstance(i, int) or i < 0 or i >= idx:
                        return {"ok": False, "error": "Cycle detected: split child depends_on_indices must reference earlier subtasks only."}
            ext_check = _extract_dep_ids(_normalize_depends_on(sub.get("depends_on")))
            if ext_check & downstream_closure:
                return {"ok": False, "error": "Cycle detected: split child cannot depend on the parent step or any of its downstream dependents."}
        default_child_role = pstep_role if (pstep_role and not _policies.is_coordinator_role(pstep_role)) else "coder"
        created_ids, _ = _insert_subtasks_dag_tx(
            conn,
            scope_id,
            subtasks,
            default_role=default_child_role,
            default_kind=str(pstep.get("kind") or "lane").strip().lower(),
            default_deps=orig_deps,
            default_requires_verdict=pstep.get("requires_verdict"),
            default_git_base_sha=str(pstep.get("git_base_sha") or ""),
            default_race_group=str(pstep.get("race_group") or ""),
            name_prefix=str(pstep.get("name") or pid),
            split_from_step=pid,
            wave_num=int(pstep.get("wave_num") or 1),
        )
        rewired: list[int] = []
        for other in conn.execute("SELECT step_id, depends_on_json FROM steps WHERE scope_id=? AND step_id!=? AND status IN ('pending', 'active', 'waiting')", (scope_id, pid)).fetchall():
            oid = int(other["step_id"])
            if oid in created_ids:
                continue
            try:
                cur_expr = json.loads(other["depends_on_json"] or "[]")
            except Exception:
                continue
            nxt_expr = _rewire_dep_expr(cur_expr, pid, created_ids)
            if nxt_expr != cur_expr:
                conn.execute("UPDATE steps SET depends_on_json=? WHERE scope_id=? AND step_id=?", (json.dumps(nxt_expr, ensure_ascii=False), scope_id, oid))
                rewired.append(oid)
        now = _now()
        ppkt = _parse_meta(pstep.get("work_packet_json"))
        ppkt["split_into"] = created_ids
        if actor_session:
            ppkt["split_by"] = actor_session
        conn.execute(
            "UPDATE steps SET status='skipped', ended_ts=COALESCE(ended_ts, ?), work_packet_json=? WHERE scope_id=? AND step_id=?",
            (now, json.dumps(ppkt, ensure_ascii=False), scope_id, pid),
        )
        rel_rows = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session=?", (scope_id, f"step:{pid}")).fetchall()
        conn.execute("DELETE FROM claims WHERE scope_id=? AND holder_session=?", (scope_id, f"step:{pid}"))
        for rr in rel_rows:
            _log_claim_history(conn, scope_id, str(rr["item"]), holder_session=f"step:{pid}", action="release", actor_session=actor_session or "step_split", lease_gen=int(rr["lease_gen"] or 1), ts=now, expires_ts=float(rr["expires_ts"] or 0.0))
        _sync_member_roster_after_step_stop_tx(conn, scope_id, str(pstep.get("child_session") or ""), now)
        created_rows = [step_get(conn, scope_id, cid) for cid in created_ids]
        return {
            "ok": True, "scope_id": scope_id, "parent_step_id": pid,
            "created_step_ids": created_ids, "steps": [r for r in created_rows if r is not None], "rewired_steps": rewired,
        }
    res = _run_immediate(conn, _op)
    if not res.get("ok", True):
        return res
    _publish_scope_event(
        conn,
        "step.split",
        root_swarm_id=str((scope_get(conn, scope_id) or {}).get("root_swarm_id") or scope_id),
        scope_id=scope_id,
        payload={"parent_step_id": pid, "created_step_ids": res["created_step_ids"], "rewired_steps": res["rewired_steps"]},
    )
    return res


# ── Sealed-Bid Blind Peer Reviews & Consensus (v12 ADE) ──────────────────────
def _review_viewer_aliases(conn: sqlite3.Connection, scope_id: str, session_id: str) -> set[str]:
    clean = (session_id or "").strip()
    if not clean:
        return set()
    aliases = {clean}
    m = member_row(conn, scope_id, clean)
    if m is not None:
        for k in ("child_session", "tip_session_id"):
            if m.get(k):
                aliases.add(str(m[k]))
    return aliases

def _scrub_sealed_reviewer_text(text: str, handles: set[str], session_ids: set[str]) -> str:
    """Scrub blinded reviewer @handles, raw names, and session/tip IDs from sealed CR text."""
    s = str(text or "")
    if not s:
        return s
    for raw_h in sorted((h.strip().lstrip("@") for h in handles if h and h.strip().lstrip("@")), key=len, reverse=True):
        s = re.sub(rf"@{re.escape(raw_h)}(?![A-Za-z0-9_.-])", "[blinded]", s, flags=re.IGNORECASE)
        if len(raw_h) >= 3:
            s = re.sub(rf"(?<![A-Za-z0-9_.-]){re.escape(raw_h)}(?![A-Za-z0-9_.-])", "[blinded]", s, flags=re.IGNORECASE)
    for raw_sid in sorted((sid.strip() for sid in session_ids if sid and len(sid.strip()) >= 3), key=len, reverse=True):
        s = re.sub(rf"(?<![A-Za-z0-9_.-]){re.escape(raw_sid)}(?![A-Za-z0-9_.-])", "[blinded]", s)
    return s

def _redact_sealed_cr_entry(
    conn: sqlite3.Connection,
    scope_id: str,
    entry: dict[str, Any],
    *,
    viewer_ids: set[str],
    review_author_ids: set[str],
) -> dict[str, Any]:
    cc = dict(entry)
    cr_sess = str(cc.get("reviewer_session") or "").strip()
    cr_aliases = _review_viewer_aliases(conn, scope_id, cr_sess) if cr_sess else set()
    if cr_sess and (cr_sess in viewer_ids or bool(cr_aliases & viewer_ids)):
        return cc
    raw_name = str(cc.get("reviewer_name") or "").strip()
    handles: set[str] = {raw_name} if raw_name else set()
    sessions: set[str] = set(cr_aliases)
    if cr_sess:
        sessions.add(cr_sess)
        rm = member_row(conn, scope_id, cr_sess)
        if rm is not None:
            for k in ("child_session", "tip_session_id", "subagent_id"):
                if rm.get(k):
                    sessions.add(str(rm[k]))
            if rm.get("role_name"):
                handles.add(str(rm["role_name"]))
    for nk in ("reviewer_label", "reviewer", "author_name", "author_label", "by"):
        if cc.get(nk):
            handles.add(str(cc[nk]))
    for sk in ("author_session",):
        if cc.get(sk):
            sessions.add(str(cc[sk]))
    cc["reviewer_session"] = ""
    cc["reviewer_name"] = "blinded"
    if "author_session" in cc:
        cc["author_session"] = ""
    for nk in ("reviewer_label", "reviewer", "author_name", "author_label", "by"):
        if nk in cc:
            cc[nk] = "blinded"
    if "resolved_by" in cc:
        rb = str(cc.get("resolved_by") or "").strip()
        cc["resolved_by"] = rb if (rb and rb in review_author_ids and rb not in sessions) else ""
    for tf in ("summary", "resolution"):
        if tf in cc and isinstance(cc[tf], str):
            cc[tf] = _scrub_sealed_reviewer_text(cc[tf], handles, sessions)
    if isinstance(cc.get("anchor"), dict):
        cc["anchor"] = {
            ak: (_scrub_sealed_reviewer_text(av, handles, sessions) if isinstance(av, str) else av)
            for ak, av in cc["anchor"].items()
        }
    raw_findings = cc.get("findings")
    if isinstance(raw_findings, list):
        clean_findings: list[Any] = []
        for f in raw_findings:
            if isinstance(f, str):
                clean_findings.append(_scrub_sealed_reviewer_text(f, handles, sessions))
            elif isinstance(f, dict):
                fd = dict(f)
                fd_sess = str(fd.get("reviewer_session") or "").strip()
                if "reviewer_session" in fd and (not fd_sess or fd_sess not in viewer_ids):
                    fd["reviewer_session"] = ""
                    if "reviewer_name" in fd:
                        fd["reviewer_name"] = "blinded"
                for nk in ("author", "author_name", "reviewer_label", "reviewer"):
                    if nk in fd:
                        fd[nk] = "blinded"
                for tf in ("summary", "text", "note", "body", "message", "target", "resolution"):
                    if tf in fd and isinstance(fd[tf], str):
                        fd[tf] = _scrub_sealed_reviewer_text(fd[tf], handles, sessions)
                clean_findings.append(fd)
            else:
                clean_findings.append(f)
        cc["findings"] = clean_findings
    return cc

def _format_review(conn: sqlite3.Connection, r: sqlite3.Row | dict[str, Any], *, viewer_session: str = "") -> dict[str, Any]:
    d = dict(r)
    scope_id = str(d["scope_id"])
    state = str(d.get("state") or "open")
    blind = bool(int(d.get("blind") if d.get("blind") is not None else 1))
    cur_round = int(d.get("round") or 1)
    max_rounds = int(d.get("max_rounds") or 2)
    rubric = _decode_json_val(d.get("rubric_json"))
    if not isinstance(rubric, list):
        rubric = []
    reviewers = _decode_json_val(d.get("reviewers_json"))
    if not isinstance(reviewers, list):
        reviewers = []
    quorum = _parse_meta(d.get("quorum_json"))
    all_votes = _decode_json_val(d.get("votes_json"))
    if not isinstance(all_votes, list):
        all_votes = []
    all_crs = _decode_json_val(d.get("crs_json"))
    if not isinstance(all_crs, list):
        all_crs = []
    sealed = blind and state == "open"
    viewer_ids = _review_viewer_aliases(conn, scope_id, viewer_session)
    author_ids = _review_viewer_aliases(conn, scope_id, str(d.get("author_session") or ""))
    cur_round_votes = [v for v in all_votes if isinstance(v, dict) and int(v.get("round") or 1) == cur_round]
    if sealed:
        visible_votes = [v for v in all_votes if isinstance(v, dict) and str(v.get("reviewer_session") or "") in viewer_ids]
        visible_crs = [
            _redact_sealed_cr_entry(conn, scope_id, c, viewer_ids=viewer_ids, review_author_ids=author_ids)
            for c in all_crs
            if isinstance(c, dict)
        ]
    else:
        visible_votes = all_votes
        visible_crs = all_crs
    need_approvals = max(1, int(quorum.get("approve") or quorum.get("k") or (len(reviewers) if reviewers else 1)))
    expected_n = max(need_approvals, int(quorum.get("of") or len(reviewers) or need_approvals))
    return {
        "ok": True,
        "id": int(d["id"]),
        "review_id": int(d["id"]),
        "scope_id": scope_id,
        "artifact_ref": str(d.get("artifact_ref") or ""),
        "author_session": str(d.get("author_session") or ""),
        "author_name": str(d.get("author_name") or ""),
        "rubric": rubric,
        "reviewers": reviewers,
        "quorum": {"approve": need_approvals, "of": expected_n},
        "blind": blind,
        "sealed": sealed,
        "round": cur_round,
        "max_rounds": max_rounds,
        "state": state,
        "votes": visible_votes,
        "votes_cast_count": len(cur_round_votes),
        "votes_expected": expected_n,
        "change_requests": visible_crs,
        "created_ts": float(d.get("created_ts") or 0.0),
        "updated_ts": float(d.get("updated_ts") or 0.0),
    }

def review_open(
    conn: sqlite3.Connection,
    scope_id: str,
    artifact_ref: str,
    *,
    author_session: str = "",
    author_name: str = "",
    rubric: list[str] | None = None,
    reviewers: list[str] | None = None,
    quorum: dict[str, Any] | None = None,
    blind: bool = True,
    max_rounds: int = 2,
) -> dict[str, Any]:
    """Open a blinded or transparent structured peer review with quorum convergence tracking."""
    ref_clean = (artifact_ref or "").strip()[:256]
    if not scope_id or not ref_clean:
        raise ValueError("scope_id and artifact_ref are required")
    def _op() -> dict[str, Any]:
        if scope_get(conn, scope_id) is None:
            raise ValueError(f"no such scope {scope_id!r}")
        am = member_row(conn, scope_id, author_session) if author_session else None
        a_canon = str(am["child_session"]) if am else str(author_session or "")
        a_name = (author_name or (str(am.get("role_name") or "") if am else "")).strip()[:128]
        rev_list: list[str] = []
        for r in (reviewers or []):
            rtok = str(r or "").strip()
            if not rtok:
                continue
            rm = resolve_member(conn, scope_id, rtok.lstrip("@"))
            rev_list.append(str(rm["child_session"]) if rm else rtok)
        rev_list = list(dict.fromkeys(rev_list))
        q_raw = dict(quorum or {})
        need_app = max(1, int(q_raw.get("approve") or q_raw.get("k") or (min(len(rev_list), 2) if len(rev_list) >= 2 else (len(rev_list) or 1))))
        of_n = max(need_app, int(q_raw.get("of") or len(rev_list) or need_app))
        q_obj = {"approve": need_app, "of": of_n}
        now = _now()
        rid = int(conn.execute(
            "INSERT INTO reviews(scope_id, artifact_ref, author_session, author_name, rubric_json, reviewers_json, quorum_json, blind, round, max_rounds, state, votes_json, crs_json, created_ts, updated_ts)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, 1, ?, 'open', '[]', '[]', ?, ?)",
            (scope_id, ref_clean, a_canon, a_name, json.dumps([str(x) for x in (rubric or [])], ensure_ascii=False),
             json.dumps(rev_list, ensure_ascii=False), json.dumps(q_obj, ensure_ascii=False),
             1 if blind else 0, max(1, int(max_rounds or 2)), now, now),
        ).lastrowid or 0)
        row = conn.execute("SELECT * FROM reviews WHERE id=?", (rid,)).fetchone()
        assert row is not None
        return _format_review(conn, row, viewer_session=a_canon)
    return _run_immediate(conn, _op)

def _review_listed_aliases(conn: sqlite3.Connection, scope_id: str, raw_reviewers: Any) -> tuple[list[str], set[str]]:
    rev_list = _decode_json_val(raw_reviewers) if isinstance(raw_reviewers, str) else raw_reviewers
    if not isinstance(rev_list, list):
        return [], set()
    clean_list = [str(r).strip() for r in rev_list if str(r or "").strip()]
    aliases: set[str] = set()
    for r in clean_list:
        aliases |= _review_viewer_aliases(conn, scope_id, r)
        if r.startswith("@") or r not in aliases:
            rm = resolve_member(conn, scope_id, r.lstrip("@"))
            if rm is not None:
                for k in ("child_session", "tip_session_id"):
                    if rm.get(k):
                        aliases.add(str(rm[k]))
    return clean_list, aliases

def review_critique(
    conn: sqlite3.Connection,
    scope_id: str,
    review_id: int,
    *,
    reviewer_session: str,
    reviewer_name: str = "",
    summary: str = "",
    findings: list[dict[str, Any]] | None = None,
    severity: str = "minor",
    anchor: Any = None,
) -> dict[str, Any]:
    """Attach a structured rubric critique / change-request to an active review."""
    if not scope_id or int(review_id or 0) <= 0 or not (reviewer_session or "").strip():
        raise ValueError("scope_id, review_id, and reviewer_session are required")
    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT * FROM reviews WHERE scope_id=? AND id=?", (scope_id, int(review_id))).fetchone()
        if row is None:
            raise ValueError(f"review #{review_id} not found in scope {scope_id!r}")
        if str(row["state"]) not in ("open", "changes_requested"):
            raise ValueError(f"review #{review_id} is {row['state']}")
        rm = member_row(conn, scope_id, reviewer_session)
        canon = str(rm["child_session"]) if rm else str(reviewer_session).strip()
        caller_ids = _review_viewer_aliases(conn, scope_id, canon) | _review_viewer_aliases(conn, scope_id, reviewer_session)
        if str(row["author_session"] or "") and (caller_ids & _review_viewer_aliases(conn, scope_id, str(row["author_session"]))):
            return {"ok": False, "error": "Author cannot critique own review."}
        rev_clean, rev_aliases = _review_listed_aliases(conn, scope_id, row["reviewers_json"])
        if rev_clean and not (caller_ids & rev_aliases):
            return {"ok": False, "error": "Only listed reviewers may critique this review."}
        rname = (reviewer_name or (str(rm.get("role_name") or "") if rm else "")).strip()[:128]
        crs = _decode_json_val(row["crs_json"])
        if not isinstance(crs, list):
            crs = []
        now = _now()
        crs.append({
            "id": len(crs) + 1,
            "round": int(row["round"] or 1),
            "reviewer_session": canon,
            "reviewer_name": rname,
            "summary": (summary or "").strip()[:4000],
            "findings": list(findings or []),
            "severity": _norm_ann_severity(severity),
            "anchor": _parse_meta(_to_json(anchor, "{}")),
            "resolved": False,
            "ts": now,
        })
        conn.execute("UPDATE reviews SET crs_json=?, updated_ts=? WHERE id=?", (json.dumps(crs, ensure_ascii=False), now, int(review_id)))
        updated = conn.execute("SELECT * FROM reviews WHERE id=?", (int(review_id),)).fetchone()
        assert updated is not None
        return _format_review(conn, updated, viewer_session=canon)
    return _run_immediate(conn, _op)

def review_vote(
    conn: sqlite3.Connection,
    scope_id: str,
    review_id: int,
    *,
    reviewer_session: str,
    reviewer_name: str = "",
    decision: str,
    rationale: str = "",
) -> dict[str, Any]:
    """Cast a sealed-bid blinded vote and automatically evaluate quorum convergence."""
    if not scope_id or int(review_id or 0) <= 0 or not (reviewer_session or "").strip():
        raise ValueError("scope_id, review_id, and reviewer_session are required")
    d_low = (decision or "").strip().lower()
    if d_low in ("approve", "approved", "pass", "ok", "accept"):
        norm_dec = "approve"
    elif d_low in ("request_changes", "changes_requested", "reject", "fail", "block", "revise"):
        norm_dec = "request_changes"
    elif d_low == "abstain":
        norm_dec = "abstain"
    else:
        raise ValueError(f"invalid review decision {decision!r}")
    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT * FROM reviews WHERE scope_id=? AND id=?", (scope_id, int(review_id))).fetchone()
        if row is None:
            raise ValueError(f"review #{review_id} not found in scope {scope_id!r}")
        if str(row["state"]) != "open":
            raise ValueError(f"review #{review_id} is {row['state']} (resolve first for next round)" if row["state"] == "changes_requested" else f"review #{review_id} already {row['state']}")
        rm = member_row(conn, scope_id, reviewer_session)
        canon = str(rm["child_session"]) if rm else str(reviewer_session).strip()
        caller_ids = _review_viewer_aliases(conn, scope_id, canon) | _review_viewer_aliases(conn, scope_id, reviewer_session)
        if str(row["author_session"] or "") and (caller_ids & _review_viewer_aliases(conn, scope_id, str(row["author_session"]))):
            return {"ok": False, "error": "Author cannot vote on own review."}
        rev_clean, rev_aliases = _review_listed_aliases(conn, scope_id, row["reviewers_json"])
        if rev_clean and not (caller_ids & rev_aliases):
            return {"ok": False, "error": "Only listed reviewers may vote on this review."}
        rname = (reviewer_name or (str(rm.get("role_name") or "") if rm else "")).strip()[:128]
        cur_round = int(row["round"] or 1)
        max_rounds = int(row["max_rounds"] or 2)
        votes = _decode_json_val(row["votes_json"])
        if not isinstance(votes, list):
            votes = []
        votes = [v for v in votes if isinstance(v, dict) and not (int(v.get("round") or 1) == cur_round and str(v.get("reviewer_session") or "") == canon)]
        now = _now()
        votes.append({
            "round": cur_round,
            "reviewer_session": canon,
            "reviewer_name": rname,
            "decision": norm_dec,
            "rationale": (rationale or "").strip()[:4000],
            "ts": now,
        })
        quorum_d = _parse_meta(row["quorum_json"])
        rev_list = _decode_json_val(row["reviewers_json"])
        if not isinstance(rev_list, list):
            rev_list = []
        need_app = max(1, int(quorum_d.get("approve") or quorum_d.get("k") or (len(rev_list) if rev_list else 1)))
        expected_n = max(need_app, int(quorum_d.get("of") or len(rev_list) or len(votes) or need_app))
        cur_votes = [v for v in votes if int(v.get("round") or 1) == cur_round]
        approvals = sum(1 for v in cur_votes if v.get("decision") == "approve")
        changes = sum(1 for v in cur_votes if v.get("decision") == "request_changes")
        new_state = "open"
        if approvals >= need_app:
            new_state = "converged"
        elif changes > (expected_n - need_app) or len(cur_votes) >= expected_n:
            new_state = "escalated" if cur_round >= max_rounds else "changes_requested"
        conn.execute(
            "UPDATE reviews SET votes_json=?, state=?, updated_ts=? WHERE id=?",
            (json.dumps(votes, ensure_ascii=False), new_state, now, int(review_id)),
        )
        updated = conn.execute("SELECT * FROM reviews WHERE id=?", (int(review_id),)).fetchone()
        assert updated is not None
        return _format_review(conn, updated, viewer_session=canon)
    return _run_immediate(conn, _op)

def _review_can_resolve(conn: sqlite3.Connection, scope_id: str, row: sqlite3.Row, actor_session: str) -> bool:
    clean_actor = (actor_session or "").strip()
    if not clean_actor:
        return False
    caller_ids = _review_viewer_aliases(conn, scope_id, clean_actor)
    if str(row["author_session"] or "").strip():
        if caller_ids & _review_viewer_aliases(conn, scope_id, str(row["author_session"])):
            return True
    _, rev_aliases = _review_listed_aliases(conn, scope_id, row["reviewers_json"])
    if caller_ids & rev_aliases:
        return True
    seen: set[str] = set()
    cur_sid: str | None = scope_id
    for _ in range(16):
        if not cur_sid or cur_sid in seen:
            break
        seen.add(cur_sid)
        sc = scope_get(conn, cur_sid)
        if sc is None:
            break
        owner = str(sc.get("owner_session") or "").strip()
        cur_ids = caller_ids | _review_viewer_aliases(conn, cur_sid, clean_actor)
        if owner and (cur_ids & _review_viewer_aliases(conn, cur_sid, owner)):
            return True
        am = member_row(conn, cur_sid, clean_actor)
        if am is not None:
            rp = str(am.get("role_profile") or "")
            if _policies.is_coordinator_role(rp) or _policies.resolve_role_profile(rp).can_manage:
                return True
        cur_sid = str(sc.get("parent_scope_id") or "").strip() or None
    return False

def review_resolve(
    conn: sqlite3.Connection,
    scope_id: str,
    review_id: int,
    *,
    actor_session: str = "",
    resolution: str = "",
    next_round: bool = True,
) -> dict[str, Any]:
    """Mark open review change-requests resolved and optionally open the next review round."""
    if not scope_id or int(review_id or 0) <= 0:
        raise ValueError("scope_id and review_id are required")
    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT * FROM reviews WHERE scope_id=? AND id=?", (scope_id, int(review_id))).fetchone()
        if row is None:
            raise ValueError(f"review #{review_id} not found in scope {scope_id!r}")
        if not _review_can_resolve(conn, scope_id, row, actor_session):
            return {"ok": False, "error": "Only the review author, a listed reviewer, or a coordinator may resolve this review."}
        cur_round = int(row["round"] or 1)
        max_rounds = int(row["max_rounds"] or 2)
        now = _now()
        crs = _decode_json_val(row["crs_json"])
        if not isinstance(crs, list):
            crs = []
        for c in crs:
            if isinstance(c, dict) and not c.get("resolved"):
                c["resolved"] = True
                c["resolved_by"] = (actor_session or "").strip()
                if resolution:
                    c["resolution"] = resolution.strip()[:2000]
                c["resolved_ts"] = now
        if next_round and cur_round < max_rounds and str(row["state"]) in ("changes_requested", "open"):
            new_round = cur_round + 1
            new_state = "open"
        elif not next_round and str(row["state"]) == "changes_requested":
            new_round = cur_round
            new_state = "escalated"
        else:
            new_round = cur_round
            new_state = str(row["state"])
        conn.execute(
            "UPDATE reviews SET crs_json=?, round=?, state=?, updated_ts=? WHERE id=?",
            (json.dumps(crs, ensure_ascii=False), new_round, new_state, now, int(review_id)),
        )
        updated = conn.execute("SELECT * FROM reviews WHERE id=?", (int(review_id),)).fetchone()
        assert updated is not None
        return _format_review(conn, updated, viewer_session=actor_session)
    return _run_immediate(conn, _op)

def review_status(
    conn: sqlite3.Connection,
    scope_id: str,
    review_id: int = 0,
    *,
    artifact_ref: str = "",
    viewer_session: str = "",
) -> dict[str, Any]:
    """Return sealed-bid aware status for a specific review or all reviews in scope_id."""
    if not scope_id:
        raise ValueError("scope_id is required")
    if int(review_id or 0) > 0:
        row = conn.execute("SELECT * FROM reviews WHERE scope_id=? AND id=?", (scope_id, int(review_id))).fetchone()
        if row is None:
            return {"ok": False, "error": f"review #{review_id} not found"}
        return _format_review(conn, row, viewer_session=viewer_session)
    ref_clean = (artifact_ref or "").strip()
    if ref_clean:
        row = conn.execute("SELECT * FROM reviews WHERE scope_id=? AND artifact_ref=? ORDER BY id DESC LIMIT 1", (scope_id, ref_clean)).fetchone()
        if row is None:
            return {"ok": False, "error": f"no review for {ref_clean!r}"}
        return _format_review(conn, row, viewer_session=viewer_session)
    rows = conn.execute("SELECT * FROM reviews WHERE scope_id=? ORDER BY id DESC LIMIT 50", (scope_id,)).fetchall()
    items = [_format_review(conn, r, viewer_session=viewer_session) for r in rows]
    return {"ok": True, "scope_id": scope_id, "reviews": items, "count": len(items)}


def review_list(conn: sqlite3.Connection, scope_id: str, *, viewer_session: str = "") -> list[dict[str, Any]]:
    """Return all peer reviews in scope_id (respecting sealed-bid visibility for viewer_session)."""
    return list(review_status(conn, scope_id, viewer_session=viewer_session).get("reviews") or [])


# ── v18.0.0 FTS5 Memory, Fact Subscriptions, Cyclic Graph, Epochs, Budgets & Events ──
def _fts_delete_fact(conn: sqlite3.Connection, fact_id: int) -> None:
    try:
        conn.execute("DELETE FROM facts_fts WHERE fact_id=?", (int(fact_id),))
    except sqlite3.OperationalError:
        pass


def _fts_sync_fact(conn: sqlite3.Connection, fact_id: int, scope_id: str, namespace: str, key: str, value_json: str, kind: str) -> None:
    try:
        conn.execute("DELETE FROM facts_fts WHERE fact_id=?", (int(fact_id),))
        val_txt = str(_decode_json_val(value_json) or "")[:8000]
        conn.execute(
            "INSERT INTO facts_fts(fact_id, scope_id, namespace, key, value_text, kind) VALUES(?, ?, ?, ?, ?, ?)",
            (int(fact_id), str(scope_id), str(namespace), str(key), val_txt, str(kind)),
        )
    except sqlite3.OperationalError:
        pass


def _backfill_facts_fts(conn: sqlite3.Connection, scope_id: str) -> bool:
    """Ensure active/verified facts for scope_id are indexed in facts_fts; return False if FTS5 unavailable."""
    try:
        conn.execute("SELECT 1 FROM facts_fts LIMIT 1").fetchone()
    except sqlite3.OperationalError:
        return False
    missing = conn.execute(
        "SELECT f.id, f.scope_id, f.namespace, f.key, f.value_json, f.kind FROM facts f"
        " WHERE f.scope_id=? AND f.status IN ('active', 'verified')"
        " AND NOT EXISTS (SELECT 1 FROM facts_fts ff WHERE ff.fact_id=f.id)",
        (scope_id,),
    ).fetchall()
    for r in missing:
        _fts_sync_fact(conn, int(r["id"]), str(r["scope_id"]), str(r["namespace"]), str(r["key"]), str(r["value_json"]), str(r["kind"]))
    return True


def fact_search(
    conn: sqlite3.Connection,
    scope_id: str,
    query: str = "",
    *,
    max_tokens: int = 1500,
    namespace: str | None = None,
    kind: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Relevance-ranked, token-budgeted fact search via FTS5 with graceful LIKE fallback."""
    sc_id = str(scope_id or "").strip()
    if not sc_id:
        return {"ok": False, "error": "scope_id is required", "facts": [], "count": 0, "total_matches": 0, "tokens_est": 0, "used_fts5": False}
    q_raw = str(query or "").strip()
    lim = max(1, min(int(limit or 50), 200))
    tok_budget = max(64, int(max_tokens or 1500))
    ns = str(namespace).strip().lower() if namespace else ""
    kd = str(kind).strip().lower() if kind else ""
    terms = [t for t in re.findall(r"[A-Za-z0-9_.-]+", q_raw) if t]
    rows: list[sqlite3.Row] = []
    used_fts5 = False

    if terms and _backfill_facts_fts(conn, sc_id):
        fts_q = " OR ".join(f'"{t.replace(chr(34), "")}"*' for t in terms[:12])
        sql = (
            "SELECT f.*, bm25(facts_fts) AS rank FROM facts_fts"
            " JOIN facts f ON f.id = facts_fts.fact_id"
            " WHERE facts_fts MATCH ? AND f.scope_id=? AND f.status IN ('active', 'verified')"
        )
        params: list[Any] = [fts_q, sc_id]
        if ns:
            sql += " AND f.namespace=?"
            params.append(ns)
        if kd:
            sql += " AND f.kind=?"
            params.append(kd)
        sql += " ORDER BY rank ASC, f.confidence DESC, f.id DESC LIMIT ?"
        params.append(lim)
        try:
            rows = conn.execute(sql, params).fetchall()
            used_fts5 = True
        except sqlite3.OperationalError:
            rows = []

    if not rows:
        sql = "SELECT * FROM facts WHERE scope_id=? AND status IN ('active', 'verified')"
        params = [sc_id]
        if ns:
            sql += " AND namespace=?"
            params.append(ns)
        if kd:
            sql += " AND kind=?"
            params.append(kd)
        if terms:
            conds = []
            for t in terms[:8]:
                pat = f"%{t}%"
                conds.append("(lower(key) LIKE lower(?) OR lower(value_json) LIKE lower(?) OR lower(namespace) LIKE lower(?) OR lower(kind) LIKE lower(?))")
                params.extend([pat, pat, pat, pat])
            sql += " AND (" + " OR ".join(conds) + ")"
        sql += " ORDER BY confidence DESC, id DESC LIMIT ?"
        params.append(lim)
        rows = conn.execute(sql, params).fetchall()

    packed: list[dict[str, Any]] = []
    tokens_used = 0
    for r in rows:
        item = _format_fact(r)
        est = max(8, (len(item["key"]) + len(str(item["value"])) + 24) // 4)
        if packed and tokens_used + est > tok_budget:
            break
        packed.append(item)
        tokens_used += est
    return {"ok": True, "facts": packed, "count": len(packed), "total_matches": len(rows), "tokens_est": tokens_used, "used_fts5": used_fts5}


def matching_fact_subscribers(conn: sqlite3.Connection, scope_id: str, fact_key: str) -> list[dict[str, Any]]:
    """Return dormant/waiting/pending/blocked steps in scope_id whose subscribe_facts_json matches fact_key."""
    fk = str(fact_key or "").strip().lower()
    if not (scope_id and fk):
        return []
    rows = conn.execute(
        "SELECT s.*, r.state AS roster_state, r.role_name AS roster_role_name"
        " FROM steps s LEFT JOIN roster r ON s.scope_id=r.scope_id AND s.child_session=r.child_session"
        " WHERE s.scope_id=? AND COALESCE(s.subscribe_facts_json, '[]') NOT IN ('', '[]')"
        " AND (s.status IN ('pending', 'waiting', 'blocked') OR r.state IN ('waiting', 'dormant', 'idle', 'sleeping'))"
        " ORDER BY s.step_id ASC",
        (scope_id,),
    ).fetchall()
    matches: list[dict[str, Any]] = []
    for r in rows:
        subs = _decode_json_val(r["subscribe_facts_json"])
        if not isinstance(subs, list):
            continue
        matched = False
        for pat_raw in subs:
            pat = str(pat_raw or "").strip().lower()
            if not pat:
                continue
            if pat == "*" or pat == fk or (pat.endswith("*") and fk.startswith(pat[:-1])):
                matched = True
                break
        if matched:
            d = dict(r)
            d["subscribed_facts"] = subs
            matches.append(d)
    return matches


def _eval_edge_condition(cond_raw: Any, outcome: str, metric_value: float | None) -> bool:
    cond = str(cond_raw or "").strip()
    if not cond or cond in ("*", "always", "true", "True"):
        return True
    low_out = str(outcome or "").strip().lower()
    low_c = cond.lower()
    if low_c in ("pass", "fail", "done", "failed", "blocked", "needs_info"):
        return low_out == low_c
    m_eq = re.match(r"^(?:verdict|outcome)\s*(==|!=)\s*['\"]?([a-z0-9_-]+)['\"]?$", low_c)
    if m_eq:
        op, rhs = m_eq.group(1), m_eq.group(2)
        return (low_out == rhs) if op == "==" else (low_out != rhs)
    m_cmp = re.match(r"^metric\s*(<=|>=|==|!=|<|>)\s*([-+]?\d+(?:\.\d+)?)$", low_c)
    if m_cmp and metric_value is not None:
        op, rhs = m_cmp.group(1), float(m_cmp.group(2))
        mv = float(metric_value)
        return {
            "<": mv < rhs, "<=": mv <= rhs, ">": mv > rhs,
            ">=": mv >= rhs, "==": mv == rhs, "!=": mv != rhs,
        }[op]
    return False


def evaluate_step_edges(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    outcome: str,
    metric_value: float | None = None,
) -> dict[str, Any]:
    """Deterministically evaluate declarative cyclic edges_json on a step without coordinator LLM tokens."""
    def _op() -> dict[str, Any]:
        st = step_get(conn, scope_id, int(step_id))
        if st is None:
            return {"matched": False, "action": "none", "reason": "step_not_found"}
        edges = _decode_json_val(st.get("edges_json"))
        if not isinstance(edges, list) or not edges:
            return {"matched": False, "action": "none", "reason": "no_edges"}
        pkt = _parse_meta(st.get("work_packet_json"))
        loop_counts = pkt.get("edge_loops") if isinstance(pkt.get("edge_loops"), dict) else {}
        for idx, edge in enumerate(edges):
            if not isinstance(edge, dict):
                continue
            cond = edge.get("condition") if "condition" in edge else edge.get("when", "")
            if not _eval_edge_condition(cond, outcome, metric_value):
                continue
            max_loops = max(1, int(edge.get("max_loops") or 3))
            used = int(loop_counts.get(str(idx), 0) or 0)
            esc_target = str(edge.get("escalate_on_exhaust") or "coordinator").strip() or "coordinator"
            if used >= max_loops:
                return {
                    "matched": True,
                    "action": "escalate_coordinator",
                    "reason": "max_loops_exhausted",
                    "target": esc_target,
                    "loops_used": used,
                    "max_loops": max_loops,
                    "edge_index": idx,
                }
            loop_counts[str(idx)] = used + 1
            pkt["edge_loops"] = loop_counts
            conn.execute(
                "UPDATE steps SET work_packet_json=? WHERE scope_id=? AND step_id=?",
                (json.dumps(pkt, ensure_ascii=False), scope_id, int(step_id)),
            )
            act = str(edge.get("action") or "warm_reassign").strip().lower()
            if act not in ("warm_reassign", "trigger_step", "escalate_coordinator"):
                act = "warm_reassign"
            return {
                "matched": True,
                "action": act,
                "target": str(edge.get("to_step") or edge.get("target") or "").strip(),
                "brief": str(edge.get("brief") or "").strip(),
                "loops_used": used + 1,
                "max_loops": max_loops,
                "edge_index": idx,
            }
        return {"matched": False, "action": "none", "reason": "no_matching_edge"}
    return _run_immediate(conn, _op)


# ── Loops-Within-Loops: Campaigns, Epochs & Backlog ──────────────────────────
def _format_campaign(r: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(r)
    d["target_metric"] = _parse_meta(d.get("target_metric_json"))
    inv = _decode_json_val(d.get("invariants_json"))
    d["invariants"] = inv if isinstance(inv, list) else []
    return d


def _format_epoch(r: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(r)
    fc = _decode_json_val(d.get("files_changed_json"))
    ls = _decode_json_val(d.get("lessons_json"))
    d["files_changed"] = fc if isinstance(fc, list) else []
    d["lessons"] = ls if isinstance(ls, list) else []
    return d


def _format_backlog_item(r: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(r)
    fh = _decode_json_val(d.get("files_hint_json"))
    d["files_hint"] = fh if isinstance(fh, list) else []
    d["meta"] = _parse_meta(d.get("meta_json"))
    return d


def campaign_open(
    conn: sqlite3.Connection,
    *,
    campaign_id: str = "",
    scope_id: str = "",
    root_swarm_id: str = "",
    owner_session: str = "",
    goal: str = "",
    mode: str = "bounded",
    target_metric: Any = None,
    max_epochs: int = 10,
    max_wall_seconds: float = 0.0,
    max_cost_usd: float = 0.0,
    base_branch: str = "",
    campaign_branch: str = "",
    invariants: list[str] | None = None,
) -> dict[str, Any]:
    cid = (campaign_id or f"camp-{uuid.uuid4().hex[:10]}").strip()[:96]
    eff_mode = str(mode or "bounded").strip().lower()
    if eff_mode not in ("bounded", "metric", "overnight"):
        eff_mode = "bounded"
    clean_goal = str(goal or "").strip()
    inv_list = [str(x).strip() for x in (invariants or []) if str(x or "").strip()]
    sig = hashlib.sha256(f"{cid}|{clean_goal}|{'|'.join(inv_list)}".encode("utf-8")).hexdigest()[:16]
    tm_json = _to_json(target_metric if isinstance(target_metric, dict) else ({"expr": str(target_metric)} if target_metric else {}), "{}")
    c_branch = (campaign_branch or f"swarm/{cid}").strip()[:128]
    now = _now()

    def _op() -> dict[str, Any]:
        conn.execute(
            "INSERT INTO campaigns(campaign_id, scope_id, root_swarm_id, owner_session, goal, mode, target_metric_json,"
            " max_epochs, max_wall_seconds, max_cost_usd, base_branch, campaign_branch, state, invariants_json,"
            " signature_hash, current_epoch, total_cost_usd, created_ts, updated_ts)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, 0, 0.0, ?, ?)"
            " ON CONFLICT(campaign_id) DO UPDATE SET updated_ts=excluded.updated_ts",
            (cid, str(scope_id or ""), str(root_swarm_id or scope_id or ""), str(owner_session or ""), clean_goal, eff_mode,
             tm_json, max(1, int(max_epochs or 10)), max(0.0, float(max_wall_seconds or 0.0)), max(0.0, float(max_cost_usd or 0.0)),
             str(base_branch or ""), c_branch, json.dumps(inv_list, ensure_ascii=False), sig, now, now),
        )
        row = conn.execute("SELECT * FROM campaigns WHERE campaign_id=?", (cid,)).fetchone()
        assert row is not None
        out = _format_campaign(row)
        out["ok"] = True
        return out

    return _run_immediate(conn, _op)


def campaign_get(conn: sqlite3.Connection, campaign_id: str) -> dict[str, Any] | None:
    if not campaign_id:
        return None
    row = conn.execute("SELECT * FROM campaigns WHERE campaign_id=?", (campaign_id,)).fetchone()
    return _format_campaign(row) if row is not None else None


def campaign_for_scope(conn: sqlite3.Connection, scope_id: str) -> dict[str, Any] | None:
    if not scope_id:
        return None
    row = conn.execute(
        "SELECT * FROM campaigns WHERE scope_id=? OR root_swarm_id=? ORDER BY updated_ts DESC, created_ts DESC LIMIT 1",
        (scope_id, scope_id),
    ).fetchone()
    return _format_campaign(row) if row is not None else None


def campaign_pending_summary(conn: sqlite3.Connection, scope_id: str) -> dict[str, Any]:
    """Return {campaign_id, current_epoch, pending_backlog_count, next_action} for scope_id."""
    camp = campaign_for_scope(conn, scope_id)
    if camp is None:
        return {"campaign_id": "", "current_epoch": 0, "pending_backlog_count": 0, "next_action": ""}
    cid = str(camp["campaign_id"])
    cur_ep = int(camp.get("current_epoch") or 0)
    max_ep = int(camp.get("max_epochs") or 0)
    cnt_row = conn.execute(
        "SELECT COUNT(*) AS n FROM backlog_items WHERE campaign_id=? AND status='pending'",
        (cid,),
    ).fetchone()
    pending_cnt = int(cnt_row["n"] or 0) if cnt_row is not None else 0
    can_advance = str(camp.get("state") or "") == "active" and (max_ep <= 0 or cur_ep < max_ep)
    next_act = "hive_scope(action='campaign_next_epoch')" if (pending_cnt > 0 and can_advance) else ""
    return {
        "campaign_id": cid,
        "current_epoch": cur_ep,
        "pending_backlog_count": pending_cnt,
        "next_action": next_act,
    }


def campaign_list(conn: sqlite3.Connection, *, scope_id: str = "", state: str = "", limit: int = 50) -> list[dict[str, Any]]:
    sql = "SELECT * FROM campaigns WHERE 1=1"
    params: list[Any] = []
    if scope_id:
        sql += " AND (scope_id=? OR root_swarm_id=?)"
        params.extend([scope_id, scope_id])
    if state:
        sql += " AND state=?"
        params.append(state.strip().lower())
    sql += " ORDER BY updated_ts DESC LIMIT ?"
    params.append(max(1, min(int(limit or 50), 200)))
    return [_format_campaign(r) for r in conn.execute(sql, params).fetchall()]


def campaign_update(conn: sqlite3.Connection, campaign_id: str, **fields: Any) -> dict[str, Any]:
    allowed = {
        "scope_id", "root_swarm_id", "owner_session", "goal", "mode", "state",
        "max_epochs", "max_wall_seconds", "max_cost_usd", "base_branch", "campaign_branch",
        "current_epoch", "total_cost_usd", "capsule_text", "morning_digest", "ended_ts",
    }
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not campaign_id:
        return {"ok": False, "error": "campaign_id is required"}

    def _op() -> dict[str, Any]:
        if campaign_get(conn, campaign_id) is None:
            return {"ok": False, "error": f"campaign {campaign_id!r} not found"}
        updates["updated_ts"] = _now()
        if updates.get("state") in ("completed", "converged", "cancelled") and "ended_ts" not in updates:
            updates["ended_ts"] = _now()
        cols = ", ".join(f"{k}=?" for k in updates)
        conn.execute(f"UPDATE campaigns SET {cols} WHERE campaign_id=?", (*updates.values(), campaign_id))
        out = campaign_get(conn, campaign_id)
        assert out is not None
        out["ok"] = True
        return out

    return _run_immediate(conn, _op)


def epoch_start(
    conn: sqlite3.Connection,
    campaign_id: str,
    *,
    scope_id: str = "",
    coordinator_session: str = "",
    branch_name: str = "",
    base_sha: str = "",
) -> dict[str, Any]:
    def _op() -> dict[str, Any]:
        camp = campaign_get(conn, campaign_id)
        if camp is None:
            return {"ok": False, "error": f"campaign {campaign_id!r} not found"}
        mx = conn.execute("SELECT COALESCE(MAX(epoch_num), 0) AS n FROM epochs WHERE campaign_id=?", (campaign_id,)).fetchone()
        ep_num = max(int(camp.get("current_epoch") or 0), int(mx["n"] or 0) if mx else 0) + 1
        now = _now()
        eff_scope = str(scope_id or camp.get("scope_id") or "")
        conn.execute(
            "INSERT INTO epochs(campaign_id, epoch_num, scope_id, coordinator_session, branch_name, base_sha, state, started_ts)"
            " VALUES(?, ?, ?, ?, ?, ?, 'active', ?)",
            (campaign_id, ep_num, eff_scope, str(coordinator_session or ""), str(branch_name or camp.get("campaign_branch") or ""), str(base_sha or ""), now),
        )
        conn.execute(
            "UPDATE campaigns SET current_epoch=?, scope_id=CASE WHEN ?='' THEN scope_id ELSE ? END, state='active', updated_ts=? WHERE campaign_id=?",
            (ep_num, eff_scope, eff_scope, now, campaign_id),
        )
        ep_row = conn.execute("SELECT * FROM epochs WHERE campaign_id=? AND epoch_num=?", (campaign_id, ep_num)).fetchone()
        assert ep_row is not None
        return {"ok": True, "campaign_id": campaign_id, "epoch_num": ep_num, "epoch": _format_epoch(ep_row)}

    return _run_immediate(conn, _op)


def epoch_close(
    conn: sqlite3.Connection,
    campaign_id: str,
    epoch_num: int = 0,
    *,
    state: str = "passed",
    outcome: str = "",
    metric_value: float | None = None,
    cost_usd: float = 0.0,
    wall_seconds: float = 0.0,
    files_changed: list[str] | None = None,
    error_signature: str = "",
    lessons: list[str] | None = None,
    summary: str = "",
    end_sha: str = "",
) -> dict[str, Any]:
    def _op() -> dict[str, Any]:
        camp = campaign_get(conn, campaign_id)
        if camp is None:
            return {"ok": False, "error": f"campaign {campaign_id!r} not found"}
        ep_n = int(epoch_num or camp.get("current_epoch") or 0)
        if ep_n <= 0:
            r = conn.execute("SELECT epoch_num FROM epochs WHERE campaign_id=? ORDER BY epoch_num DESC LIMIT 1", (campaign_id,)).fetchone()
            ep_n = int(r["epoch_num"]) if r else 0
        ep_row = conn.execute("SELECT * FROM epochs WHERE campaign_id=? AND epoch_num=?", (campaign_id, ep_n)).fetchone()
        if ep_row is None:
            return {"ok": False, "error": f"epoch {ep_n} not found in {campaign_id!r}"}
        prev_m = conn.execute(
            "SELECT metric_value FROM epochs WHERE campaign_id=? AND epoch_num<? AND metric_value IS NOT NULL ORDER BY epoch_num DESC LIMIT 1",
            (campaign_id, ep_n),
        ).fetchone()
        m_val = float(metric_value) if metric_value is not None else None
        m_delta = (m_val - float(prev_m["metric_value"])) if (m_val is not None and prev_m is not None and prev_m["metric_value"] is not None) else None
        now = _now()
        ep_cost = max(0.0, float(cost_usd or 0.0))
        wall = max(0.0, float(wall_seconds or (now - float(ep_row["started_ts"] or now))))
        fc_list = sorted(dict.fromkeys(str(x).strip() for x in (files_changed or []) if str(x or "").strip()))
        ls_list = [str(x).strip()[:240] for x in (lessons or []) if str(x or "").strip()]
        conn.execute(
            "UPDATE epochs SET state=?, outcome=?, metric_value=?, metric_delta=?, cost_usd=?, wall_seconds=?,"
            " files_changed_json=?, error_signature=?, lessons_json=?, summary=?, end_sha=?, ended_ts=?"
            " WHERE campaign_id=? AND epoch_num=?",
            (
                str(state or "passed").strip().lower(), str(outcome or state or "passed").strip()[:128],
                m_val, m_delta, ep_cost, wall, json.dumps(fc_list, ensure_ascii=False),
                str(error_signature or "").strip()[:240], json.dumps(ls_list, ensure_ascii=False),
                str(summary or "").strip()[:2000], str(end_sha or "").strip()[:64], now, campaign_id, ep_n,
            ),
        )
        new_total = float(camp.get("total_cost_usd") or 0.0) + ep_cost
        conn.execute("UPDATE campaigns SET total_cost_usd=?, updated_ts=? WHERE campaign_id=?", (new_total, now, campaign_id))
        updated_ep = conn.execute("SELECT * FROM epochs WHERE campaign_id=? AND epoch_num=?", (campaign_id, ep_n)).fetchone()
        assert updated_ep is not None
        capsule = build_epoch_capsule(conn, campaign_id)
        conn.execute("UPDATE campaigns SET capsule_text=?, updated_ts=? WHERE campaign_id=?", (capsule, now, campaign_id))
        breakers = check_epoch_breakers(conn, campaign_id)
        return {"ok": True, "epoch": _format_epoch(updated_ep), "capsule": capsule, "breakers": breakers}

    return _run_immediate(conn, _op)


def backlog_add(
    conn: sqlite3.Connection,
    campaign_id: str,
    title: str,
    *,
    description: str = "",
    priority: int = 50,
    source: str = "initial",
    epoch_num: int = 0,
    files_hint: list[str] | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    clean_title = str(title or "").strip()[:240]
    if not (campaign_id and clean_title):
        return {"ok": False, "error": "campaign_id and title are required"}
    sig = hashlib.sha256(clean_title.lower().encode("utf-8")).hexdigest()[:16]
    fh_json = json.dumps([str(x).strip() for x in (files_hint or []) if str(x or "").strip()], ensure_ascii=False)
    m_json = _to_json(meta or {}, "{}")
    now = _now()

    def _op() -> dict[str, Any]:
        dup = conn.execute(
            "SELECT * FROM backlog_items WHERE campaign_id=? AND signature_hash=? AND status IN ('pending', 'active', 'done', 'rejected', 'wontfix') LIMIT 1",
            (campaign_id, sig),
        ).fetchone()
        if dup is not None:
            return {"ok": True, "deduplicated": True, "item": _format_backlog_item(dup)}
        bid = int(conn.execute(
            "INSERT INTO backlog_items(campaign_id, title, description, priority, status, source, epoch_num, files_hint_json, signature_hash, meta_json, created_ts, updated_ts)"
            " VALUES(?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?)",
            (campaign_id, clean_title, str(description or "").strip()[:2000], int(priority or 50), str(source or "initial"),
             int(epoch_num or 0), fh_json, sig, m_json, now, now),
        ).lastrowid or 0)
        row = conn.execute("SELECT * FROM backlog_items WHERE id=?", (bid,)).fetchone()
        assert row is not None
        return {"ok": True, "deduplicated": False, "item": _format_backlog_item(row)}

    return _run_immediate(conn, _op)


def backlog_list(conn: sqlite3.Connection, campaign_id: str, *, status: str = "", limit: int = 100) -> list[dict[str, Any]]:
    if not campaign_id:
        return []
    sql = "SELECT * FROM backlog_items WHERE campaign_id=?"
    params: list[Any] = [campaign_id]
    if status:
        sql += " AND status=?"
        params.append(status.strip().lower())
    sql += " ORDER BY priority ASC, id ASC LIMIT ?"
    params.append(max(1, min(int(limit or 100), 300)))
    return [_format_backlog_item(r) for r in conn.execute(sql, params).fetchall()]


def backlog_update(
    conn: sqlite3.Connection,
    item_id: int = 0,
    *,
    backlog_item_id: int | None = None,
    status: str = "",
    priority: int | None = None,
    epoch_num: int | None = None,
    meta_patch: dict[str, Any] | None = None,
) -> dict[str, Any]:
    target_id = int(backlog_item_id if backlog_item_id is not None else item_id)
    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT * FROM backlog_items WHERE id=?", (target_id,)).fetchone()
        if row is None:
            return {"ok": False, "error": f"backlog item #{target_id} not found"}
        st = (status or str(row["status"])).strip().lower()
        prio = int(priority) if priority is not None else int(row["priority"])
        ep = int(epoch_num) if epoch_num is not None else int(row["epoch_num"] or 0)
        meta = _parse_meta(row["meta_json"])
        if isinstance(meta_patch, dict):
            meta.update(meta_patch)
        conn.execute(
            "UPDATE backlog_items SET status=?, priority=?, epoch_num=?, meta_json=?, updated_ts=? WHERE id=?",
            (st, prio, ep, json.dumps(meta, ensure_ascii=False), _now(), target_id),
        )
        out = conn.execute("SELECT * FROM backlog_items WHERE id=?", (target_id,)).fetchone()
        assert out is not None
        return {"ok": True, "item": _format_backlog_item(out)}

    return _run_immediate(conn, _op)


def build_epoch_capsule(conn: sqlite3.Connection, campaign_id: str, *, max_bytes: int = 6144) -> str:
    """Compile <=6 KB Institutional Memory Capsule for fresh epoch coordinator rotation."""
    camp = campaign_get(conn, campaign_id)
    if camp is None:
        return ""
    lines: list[str] = [
        f"# Campaign `{campaign_id}` ({camp['mode']} · Epoch {int(camp.get('current_epoch') or 0)}/{int(camp.get('max_epochs') or 0)})",
        f"**Goal:** {camp['goal'][:400]}",
    ]
    if camp.get("invariants"):
        lines.append("**Non-Negotiables:** " + "; ".join(str(x)[:120] for x in camp["invariants"][:6]))
    epochs = [
        _format_epoch(r)
        for r in conn.execute("SELECT * FROM epochs WHERE campaign_id=? ORDER BY epoch_num DESC LIMIT 6", (campaign_id,)).fetchall()
    ]
    if epochs:
        lines.append("\n## Recent Epochs")
        for ep in reversed(epochs):
            mv = f"{ep['metric_value']:.4g}" if ep["metric_value"] is not None else "-"
            md = f"{ep['metric_delta']:+.4g}" if ep["metric_delta"] is not None else "-"
            lines.append(f"- E{ep['epoch_num']} [{ep['state']}] metric={mv} (Δ{md}) cost=${ep['cost_usd']:.2f}: {ep['summary'][:140]}")
        lessons = []
        for ep in epochs:
            for l in ep["lessons"]:
                if l not in lessons:
                    lessons.append(l)
        if lessons:
            lines.append("\n## Verified Invariants & Lessons")
            lines.extend(f"- {l[:160]}" for l in lessons[:8])
    pending = backlog_list(conn, campaign_id, status="pending", limit=8)
    if pending:
        lines.append("\n## Next Backlog Slices")
        for b in pending:
            lines.append(f"- #{b['id']} (p={b['priority']}): {b['title'][:120]}")
    text = "\n".join(lines)
    raw = text.encode("utf-8")
    if len(raw) > max_bytes:
        text = raw[: max(64, max_bytes - 4)].decode("utf-8", errors="ignore").rstrip() + "\n..."
    return text


def check_epoch_breakers(conn: sqlite3.Connection, campaign_id: str, *, epsilon: float = 0.005) -> dict[str, Any]:
    """Evaluate 4 deterministic overnight circuit breakers: oscillation, diminishing returns, 2x failure streak, and caps."""
    camp = campaign_get(conn, campaign_id)
    if camp is None:
        return {"tripped": False, "breakers": [], "reason": "campaign_not_found", "recommended_state": "active", "campaign_id": campaign_id}
    closed = [
        _format_epoch(r)
        for r in conn.execute(
            "SELECT * FROM epochs WHERE campaign_id=? AND state!='active' ORDER BY epoch_num ASC",
            (campaign_id,),
        ).fetchall()
    ]
    breakers: list[str] = []
    rec_state = "active"

    # 1. Oscillation / ping-pong A -> B -> A
    if len(closed) >= 3:
        e_prev2, e_prev1, e_cur = closed[-3], closed[-2], closed[-1]
        sig2 = (tuple(e_prev2["files_changed"]), e_prev2.get("error_signature") or "")
        sig1 = (tuple(e_prev1["files_changed"]), e_prev1.get("error_signature") or "")
        sig0 = (tuple(e_cur["files_changed"]), e_cur.get("error_signature") or "")
        non_empty = bool(sig0[0] or sig0[1])
        if non_empty and sig0 == sig2 and sig0 != sig1:
            breakers.append("oscillation")
            rec_state = "paused"
        elif e_cur["metric_value"] is not None and e_prev1["metric_value"] is not None and e_prev2["metric_value"] is not None:
            d1 = float(e_prev1["metric_value"]) - float(e_prev2["metric_value"])
            d0 = float(e_cur["metric_value"]) - float(e_prev1["metric_value"])
            if d1 * d0 < 0 and abs(float(e_cur["metric_value"]) - float(e_prev2["metric_value"])) < epsilon and sig0[0] and sig0[0] == sig2[0]:
                breakers.append("oscillation")
                rec_state = "paused"

    # 2. Diminishing returns (< epsilon over 3 consecutive closed epochs)
    if len(closed) >= 3:
        tail3 = closed[-3:]
        if all(ep["metric_delta"] is not None and abs(float(ep["metric_delta"])) < float(epsilon) for ep in tail3):
            breakers.append("diminishing_returns")
            if rec_state == "active":
                rec_state = "converged"

    # 3. 2 consecutive failed epochs
    if len(closed) >= 2 and all(ep["state"] in ("failed", "error") for ep in closed[-2:]):
        breakers.append("consecutive_failures")
        rec_state = "paused"

    # 4. Budget / Epoch / Wall cap
    max_cost = float(camp.get("max_cost_usd") or 0.0)
    if max_cost > 0 and float(camp.get("total_cost_usd") or 0.0) >= max_cost:
        breakers.append("cost_cap")
        rec_state = "paused"
    max_ep = int(camp.get("max_epochs") or 0)
    if max_ep > 0 and int(camp.get("current_epoch") or 0) >= max_ep:
        breakers.append("epoch_cap")
        if rec_state == "active":
            rec_state = "completed"
    max_wall = float(camp.get("max_wall_seconds") or 0.0)
    if max_wall > 0 and (_now() - float(camp.get("created_ts") or _now())) >= max_wall:
        breakers.append("wall_cap")
        if rec_state == "active":
            rec_state = "paused"

    return {
        "tripped": bool(breakers),
        "breakers": breakers,
        "reason": ", ".join(breakers) if breakers else "",
        "recommended_state": rec_state,
        "campaign_id": campaign_id,
    }


def record_usage_and_check_budget(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    cost_usd: float = 0.0,
    uncached_tokens: int = 0,
    wall_seconds: float = 0.0,
    files_changed: int = 0,
    loc_churn: int = 0,
    tool_errors: int = 0,
    limits: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Accumulate 5D blast-radius budget usage on scope_id and return ok | warn_80 | freeze_100."""
    if not scope_id:
        return {"ok": False, "status": "ok", "error": "scope_id is required"}

    def _op() -> dict[str, Any]:
        sc = scope_get(conn, scope_id)
        if sc is None:
            return {"ok": False, "status": "ok", "error": f"no such scope {scope_id!r}"}
        bud = _parse_meta(sc.get("budget_json"))
        usage = bud.get("usage") if isinstance(bud.get("usage"), dict) else {}
        eff_lim = bud.get("limits") if isinstance(bud.get("limits"), dict) else {}
        if isinstance(limits, dict):
            for k, v in limits.items():
                if v is not None:
                    eff_lim[str(k)] = float(v)
        usage["cost_usd"] = float(usage.get("cost_usd") or 0.0) + max(0.0, float(cost_usd or 0.0))
        usage["uncached_tokens"] = int(usage.get("uncached_tokens") or 0) + max(0, int(uncached_tokens or 0))
        usage["wall_seconds"] = float(usage.get("wall_seconds") or 0.0) + max(0.0, float(wall_seconds or 0.0))
        usage["files_changed"] = int(usage.get("files_changed") or 0) + max(0, int(files_changed or 0))
        usage["loc_churn"] = int(usage.get("loc_churn") or 0) + max(0, int(loc_churn or 0))
        usage["tool_errors"] = int(usage.get("tool_errors") or 0) + max(0, int(tool_errors or 0))

        warned: list[str] = []
        exceeded: list[str] = []
        dim_map = {
            "cost_usd": "max_cost_usd",
            "uncached_tokens": "max_uncached_tokens",
            "wall_seconds": "max_wall_seconds",
            "files_changed": "max_files_changed",
            "loc_churn": "max_loc_churn",
            "tool_errors": "max_tool_errors",
        }
        for ukey, lkey in dim_map.items():
            lim_val = float(eff_lim.get(lkey) or eff_lim.get(ukey) or 0.0)
            if lim_val <= 0:
                continue
            cur_val = float(usage.get(ukey) or 0.0)
            if cur_val >= lim_val:
                exceeded.append(ukey)
            elif cur_val >= 0.8 * lim_val:
                warned.append(ukey)

        status = "freeze_100" if exceeded else ("warn_80" if warned else "ok")
        new_bud = {"usage": usage, "limits": eff_lim, "status": status, "updated_ts": _now()}
        conn.execute("UPDATE scopes SET budget_json=? WHERE scope_id=?", (json.dumps(new_bud, ensure_ascii=False), scope_id))
        return {"ok": True, "scope_id": scope_id, "status": status, "usage": usage, "limits": eff_lim, "warned": warned, "exceeded": exceeded}

    return _run_immediate(conn, _op)


def event_append(
    conn: sqlite3.Connection,
    scope_id: str,
    event_type: str,
    *,
    epoch_num: int = 0,
    actor: str = "",
    payload: Any = None,
    ts: float | None = None,
) -> int:
    """Append an immutable event row to the events ledger and return its monotonic seq."""
    if not event_type:
        raise ValueError("event_type is required")
    eff_ts = float(ts) if ts is not None else _now()
    p_json = _to_json(payload if payload is not None else {}, "{}")
    return int(_run_immediate(conn, lambda: int(
        conn.execute(
            "INSERT INTO events(ts, scope_id, epoch_num, event_type, actor, payload_json) VALUES(?, ?, ?, ?, ?, ?)",
            (eff_ts, str(scope_id or ""), int(epoch_num or 0), str(event_type)[:128], str(actor or "")[:128], p_json),
        ).lastrowid or 0
    )))


def events_since(
    conn: sqlite3.Connection,
    scope_id: str = "",
    since_seq: int = 0,
    *,
    event_type: str = "",
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Read immutable events monotonically after since_seq."""
    sql = "SELECT * FROM events WHERE seq>?"
    params: list[Any] = [max(0, int(since_seq or 0))]
    if scope_id:
        sql += " AND scope_id=?"
        params.append(scope_id)
    if event_type:
        sql += " AND event_type=?"
        params.append(event_type)
    sql += " ORDER BY seq ASC LIMIT ?"
    params.append(max(1, min(int(limit or 200), 1000)))
    out: list[dict[str, Any]] = []
    for r in conn.execute(sql, params).fetchall():
        d = dict(r)
        d["payload"] = _parse_meta(d.get("payload_json"))
        out.append(d)
    return out


# ── v19.0.0 Merge Queue, Morning Approval Queue & SHA-256 Audit Chain ────────
def _format_merge_queue_row(r: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(r)
    cf = _decode_json_val(d.get("conflict_files_json"))
    d["conflict_files"] = cf if isinstance(cf, list) else []
    return d


def merge_queue_enqueue(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    lane_name: str,
    branch_name: str,
    base_sha: str = "",
    *,
    state: str = "queued",
    conflict_files: list[str] | None = None,
) -> dict[str, Any]:
    now = _now()
    cf_json = json.dumps([str(x).strip() for x in (conflict_files or []) if str(x or "").strip()], ensure_ascii=False)

    def _op() -> dict[str, Any]:
        qid = int(conn.execute(
            "INSERT INTO merge_queue(scope_id, step_id, lane_name, branch_name, base_sha, state, conflict_files_json, created_ts, updated_ts)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (str(scope_id or ""), int(step_id or 0), str(lane_name or "").strip()[:128], str(branch_name or "").strip()[:160],
             str(base_sha or "").strip()[:64], str(state or "queued").strip().lower(), cf_json, now, now),
        ).lastrowid or 0)
        row = conn.execute("SELECT * FROM merge_queue WHERE id=?", (qid,)).fetchone()
        assert row is not None
        out = _format_merge_queue_row(row)
        out["ok"] = True
        return out

    return _run_immediate(conn, _op)


def merge_queue_list(conn: sqlite3.Connection, scope_id: str, *, state: str = "", limit: int = 100) -> list[dict[str, Any]]:
    sql = "SELECT * FROM merge_queue WHERE scope_id=?"
    params: list[Any] = [str(scope_id or "")]
    if state:
        sql += " AND state=?"
        params.append(str(state).strip().lower())
    sql += " ORDER BY id ASC LIMIT ?"
    params.append(max(1, min(int(limit or 100), 300)))
    return [_format_merge_queue_row(r) for r in conn.execute(sql, params).fetchall()]


def merge_queue_update(
    conn: sqlite3.Connection,
    queue_id: int,
    *,
    state: str = "",
    conflict_files: list[str] | None = None,
    resolution_summary: str = "",
) -> dict[str, Any]:
    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT * FROM merge_queue WHERE id=?", (int(queue_id),)).fetchone()
        if row is None:
            return {"ok": False, "error": f"merge_queue #{queue_id} not found"}
        st = (state or str(row["state"])).strip().lower()
        cf_json = json.dumps([str(x).strip() for x in conflict_files if str(x or "").strip()], ensure_ascii=False) if conflict_files is not None else str(row["conflict_files_json"] or "[]")
        res_s = str(resolution_summary or row["resolution_summary"] or "").strip()[:2000]
        conn.execute(
            "UPDATE merge_queue SET state=?, conflict_files_json=?, resolution_summary=?, updated_ts=? WHERE id=?",
            (st, cf_json, res_s, _now(), int(queue_id)),
        )
        updated = conn.execute("SELECT * FROM merge_queue WHERE id=?", (int(queue_id),)).fetchone()
        assert updated is not None
        out = _format_merge_queue_row(updated)
        out["ok"] = True
        return out

    return _run_immediate(conn, _op)


def pending_action_enqueue(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    epoch_num: int = 0,
    actor_session: str = "",
    tool_name: str = "",
    args_json: str = "{}",
    args_sha256: str = "",
    tier: int = 3,
    reason: str = "",
) -> dict[str, Any]:
    raw_args = args_json if isinstance(args_json, str) else _to_json(args_json, "{}")
    sha = (args_sha256 or hashlib.sha256(raw_args.encode("utf-8")).hexdigest()).strip()[:64]
    now = _now()

    def _op() -> dict[str, Any]:
        aid = int(conn.execute(
            "INSERT INTO pending_external_actions(scope_id, epoch_num, actor_session, tool_name, args_json, args_sha256, tier, reason, status, created_ts)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
            (str(scope_id or ""), int(epoch_num or 0), str(actor_session or ""), str(tool_name or ""),
             raw_args[:16000], sha, int(tier or 3), str(reason or "").strip()[:1000], now),
        ).lastrowid or 0)
        row = conn.execute("SELECT * FROM pending_external_actions WHERE id=?", (aid,)).fetchone()
        assert row is not None
        out = dict(row)
        out["ok"] = True
        return out

    return _run_immediate(conn, _op)


def pending_action_list(conn: sqlite3.Connection, scope_id: str = "", *, status: str = "", limit: int = 100) -> list[dict[str, Any]]:
    sql = "SELECT * FROM pending_external_actions WHERE 1=1"
    params: list[Any] = []
    if scope_id:
        sql += " AND scope_id=?"
        params.append(str(scope_id))
    if status:
        sql += " AND status=?"
        params.append(str(status).strip().lower())
    sql += " ORDER BY id ASC LIMIT ?"
    params.append(max(1, min(int(limit or 100), 300)))
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def pending_action_resolve(
    conn: sqlite3.Connection,
    action_id: int,
    *,
    status: str = "approved",
    actor_session: str = "",
    reason: str = "",
) -> dict[str, Any]:
    norm = str(status or "approved").strip().lower()
    if norm in ("approve", "approved"):
        norm = "approved"
    elif norm in ("reject", "rejected", "deny", "denied"):
        norm = "rejected"

    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT * FROM pending_external_actions WHERE id=?", (int(action_id),)).fetchone()
        if row is None:
            return {"ok": False, "error": f"pending_action #{action_id} not found"}
        now = _now()
        conn.execute(
            "UPDATE pending_external_actions SET status=?, resolved_ts=? WHERE id=?",
            (norm, now, int(action_id)),
        )
        updated = conn.execute("SELECT * FROM pending_external_actions WHERE id=?", (int(action_id),)).fetchone()
        assert updated is not None
        out = dict(updated)
        out["ok"] = True
        return out

    res = _run_immediate(conn, _op)
    if res.get("ok"):
        audit_append(
            conn,
            scope_id=str(res.get("scope_id") or ""),
            epoch_num=int(res.get("epoch_num") or 0),
            actor_session=actor_session or "owner",
            role="owner",
            event_type="approval.resolve",
            tool_name=str(res.get("tool_name") or ""),
            args_sha256=str(res.get("args_sha256") or ""),
            decision=norm,
            reason=reason or f"action #{action_id} {norm}",
        )
    return res


def _compute_audit_hash(
    prev_hash: str,
    ts: float,
    scope_id: str,
    epoch_num: int,
    actor_session: str,
    role: str,
    event_type: str,
    tool_name: str,
    args_sha256: str,
    decision: str,
    reason: str,
    cost_usd: float,
) -> str:
    payload = (
        f"{prev_hash}|{ts:.6f}|{scope_id}|{epoch_num}|{actor_session}|{role}|"
        f"{event_type}|{tool_name}|{args_sha256}|{decision}|{reason}|{cost_usd:.6f}"
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def write_epoch_receipt(receipt_path: str | os.PathLike[str], payload: dict[str, Any]) -> str:
    """Append a tamper-evident JSONL receipt entry and return its payload SHA-256."""
    p = Path(receipt_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    record = dict(payload or {})
    record.setdefault("ts", _now())
    raw = json.dumps(record, sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    record["payload_sha256"] = digest
    line = json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n"
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(line)
    return digest


def audit_append(
    conn: sqlite3.Connection,
    scope_id: str = "",
    *,
    epoch_num: int = 0,
    actor_session: str = "",
    role: str = "",
    event_type: str = "",
    tool_name: str = "",
    args_sha256: str = "",
    decision: str = "allow",
    reason: str = "",
    cost_usd: float = 0.0,
    ts: float | None = None,
    receipt_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Append a SHA-256 hash-chained audit entry under BEGIN IMMEDIATE with denial-spike detection."""
    eff_ts = float(ts) if ts is not None else _now()
    sc = str(scope_id or "")
    ep = int(epoch_num or 0)
    actor = str(actor_session or "")[:128]
    rl = str(role or "")[:64]
    ev_t = str(event_type or "")[:128]
    tname = str(tool_name or "")[:128]
    asha = str(args_sha256 or "")[:64]
    dec = str(decision or "allow").strip().lower()[:32]
    rsn = str(reason or "")[:1000]
    cost = float(cost_usd or 0.0)

    def _op() -> dict[str, Any]:
        last = conn.execute("SELECT entry_hash FROM audit_chain ORDER BY seq DESC LIMIT 1").fetchone()
        prev_h = str(last["entry_hash"]) if last is not None else ("0" * 64)
        entry_h = _compute_audit_hash(prev_h, eff_ts, sc, ep, actor, rl, ev_t, tname, asha, dec, rsn, cost)
        seq = int(conn.execute(
            "INSERT INTO audit_chain(ts, scope_id, epoch_num, actor_session, role, event_type, tool_name, args_sha256, decision, reason, cost_usd, prev_hash, entry_hash)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (eff_ts, sc, ep, actor, rl, ev_t, tname, asha, dec, rsn, cost, prev_h, entry_h),
        ).lastrowid or 0)
        denial_spike = False
        if dec in ("block", "blocked", "deny", "denied") and actor:
            cnt = int(conn.execute(
                "SELECT COUNT(*) AS n FROM audit_chain WHERE actor_session=? AND decision IN ('block', 'blocked', 'deny', 'denied') AND ts>=?",
                (actor, eff_ts - 60.0),
            ).fetchone()["n"])
            denial_spike = cnt >= 5
        row = conn.execute("SELECT * FROM audit_chain WHERE seq=?", (seq,)).fetchone()
        assert row is not None
        out = dict(row)
        out["ok"] = True
        out["denial_spike"] = denial_spike
        return out

    res = _run_immediate(conn, _op)
    if receipt_path is not None and res.get("ok"):
        try:
            write_epoch_receipt(receipt_path, {
                "seq": res["seq"],
                "scope_id": sc,
                "event_type": ev_t,
                "decision": dec,
                "entry_hash": res["entry_hash"],
                "prev_hash": res["prev_hash"],
            })
        except Exception:
            pass
    return res


def audit_verify(
    conn: sqlite3.Connection,
    scope_id: str | None = None,
    receipt_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Verify full SHA-256 audit_chain integrity, optional external JSONL receipt anchor, and denial spikes."""
    rows = conn.execute("SELECT * FROM audit_chain ORDER BY seq ASC").fetchall()
    expected_prev = "0" * 64
    anomalies: list[str] = []
    broken_seq: int | None = None
    verified = True
    denials_by_actor: dict[str, list[float]] = {}
    scope_entries = 0
    chain_hashes: dict[int, str] = {}

    for r in rows:
        seq = int(r["seq"])
        prev_h = str(r["prev_hash"] or "")
        entry_h = str(r["entry_hash"] or "")
        chain_hashes[seq] = entry_h
        recomputed = _compute_audit_hash(
            prev_h,
            float(r["ts"] or 0.0),
            str(r["scope_id"] or ""),
            int(r["epoch_num"] or 0),
            str(r["actor_session"] or ""),
            str(r["role"] or ""),
            str(r["event_type"] or ""),
            str(r["tool_name"] or ""),
            str(r["args_sha256"] or ""),
            str(r["decision"] or ""),
            str(r["reason"] or ""),
            float(r["cost_usd"] or 0.0),
        )
        if prev_h != expected_prev or entry_h != recomputed:
            if verified:
                verified = False
                broken_seq = seq
                anomalies.append(f"hash_mismatch_seq_{seq}")
        expected_prev = entry_h
        if scope_id is None or str(r["scope_id"] or "") == str(scope_id):
            scope_entries += 1
            dec = str(r["decision"] or "").lower()
            act = str(r["actor_session"] or "")
            if dec in ("block", "blocked", "deny", "denied") and act:
                ts_list = denials_by_actor.setdefault(act, [])
                cur_ts = float(r["ts"] or 0.0)
                ts_list.append(cur_ts)
                recent = [t for t in ts_list if cur_ts - t <= 60.0]
                denials_by_actor[act] = recent
                if len(recent) >= 5 and "possible_prompt_injection" not in anomalies:
                    anomalies.append("possible_prompt_injection")

    if receipt_path is not None and Path(receipt_path).is_file():
        try:
            for line in Path(receipt_path).read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                rec = json.loads(line)
                r_seq = int(rec.get("seq") or 0)
                r_hash = str(rec.get("entry_hash") or "")
                if r_seq > 0 and r_hash and chain_hashes.get(r_seq) != r_hash:
                    verified = False
                    anomalies.append(f"receipt_mismatch_seq_{r_seq}")
        except Exception as exc:
            verified = False
            anomalies.append(f"receipt_parse_error:{exc}")

    return {
        "verified": verified,
        "entries": scope_entries if scope_id is not None else len(rows),
        "total_chain_entries": len(rows),
        "broken_seq": broken_seq,
        "anomalies": anomalies,
    }


# ── v20.0.0 Time-Travel Replay, Counterfactual Fork, Pod Steering & Contract-Net Affinity ──
def replay_state_at_seq(conn: sqlite3.Connection, scope_id: str, at_seq: int) -> dict[str, Any]:
    """Reconstruct messages, steps, facts, events, and git_tree_sha up to seq <= at_seq."""
    sc = scope_get(conn, scope_id)
    if sc is None:
        return {"ok": False, "error": f"no such scope {scope_id!r}"}
    seq_cap = max(0, int(at_seq or 0))
    ev_rows = [
        {**dict(r), "payload": _parse_meta(r["payload_json"])}
        for r in conn.execute("SELECT * FROM events WHERE scope_id=? AND seq<=? ORDER BY seq ASC", (scope_id, seq_cap)).fetchall()
    ]
    msg_rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM messages WHERE scope_id=? AND COALESCE(NULLIF(board_seq, 0), id)<=? ORDER BY id ASC",
            (scope_id, seq_cap),
        ).fetchall()
    ]
    ts_candidates = [float(r["ts"] or 0.0) for r in ev_rows if r.get("ts")] + [float(r["ts"] or 0.0) for r in msg_rows if r.get("ts")]
    cutoff_ts = max(ts_candidates) if ts_candidates else float(sc.get("created_ts") or _now())

    step_rows: list[dict[str, Any]] = []
    for r in conn.execute("SELECT * FROM steps WHERE scope_id=? ORDER BY step_id ASC", (scope_id,)).fetchall():
        d = dict(r)
        st_ts = float(d.get("started_ts") or 0.0)
        if st_ts and st_ts > cutoff_ts:
            continue
        if d.get("ended_ts") and float(d["ended_ts"]) > cutoff_ts:
            d["status"] = "active"
            d["ended_ts"] = None
        step_rows.append(d)

    fact_rows: list[dict[str, Any]] = []
    seen_fkeys: set[str] = set()
    for r in conn.execute(
        "SELECT * FROM facts WHERE scope_id=? AND created_ts<=? AND status IN ('active', 'verified', 'superseded') ORDER BY id DESC",
        (scope_id, cutoff_ts),
    ).fetchall():
        fk = str(r["key"] or "").strip().lower()
        if fk in seen_fkeys:
            continue
        seen_fkeys.add(fk)
        fact_rows.append(_format_fact(r))
    fact_rows.reverse()

    art_row = conn.execute(
        "SELECT git_tree_sha FROM artifacts WHERE scope_id=? AND created_ts<=? AND git_tree_sha!='' ORDER BY id DESC LIMIT 1",
        (scope_id, cutoff_ts),
    ).fetchone()
    git_sha = str(art_row["git_tree_sha"]) if art_row is not None else ""
    if not git_sha:
        for s in reversed(step_rows):
            if str(s.get("git_base_sha") or "").strip():
                git_sha = str(s["git_base_sha"]).strip()
                break

    return {
        "ok": True,
        "scope_id": scope_id,
        "at_seq": seq_cap,
        "cutoff_ts": cutoff_ts,
        "git_tree_sha": git_sha,
        "messages": msg_rows,
        "steps": step_rows,
        "facts": fact_rows,
        "events": ev_rows,
    }


def fork_scope_from_seq(
    conn: sqlite3.Connection,
    source_scope_id: str,
    at_seq: int,
    override_goal: str | None = None,
    steer_note: str | None = None,
    *,
    new_scope_id: str = "",
    owner_session: str = "",
) -> dict[str, Any]:
    """Create a counterfactual scope seeded with historical facts & git_base_sha up to at_seq + optional steer."""
    src = scope_get(conn, source_scope_id)
    if src is None:
        return {"ok": False, "error": f"no such scope {source_scope_id!r}"}
    snap = replay_state_at_seq(conn, source_scope_id, at_seq)
    if not snap.get("ok"):
        return snap
    fork_id = (new_scope_id or f"sw-{uuid.uuid4().hex[:10]}").strip()[:64]
    src_va = _parse_meta(src.get("vision_anchor_json"))
    src_lp = _parse_meta(src.get("loop_spec_json"))
    eff_goal = (override_goal or "").strip() or str(src_va.get("goal") or "")
    new_va = dict(src_va)
    new_va["goal"] = eff_goal
    new_va["forked_from"] = {"scope_id": source_scope_id, "at_seq": int(at_seq), "git_base_sha": snap.get("git_tree_sha") or ""}
    new_lp = dict(src_lp)
    new_lp["forked_from_scope"] = source_scope_id
    new_lp["forked_at_seq"] = int(at_seq)
    if snap.get("git_tree_sha"):
        new_lp["git_base_sha"] = snap["git_tree_sha"]
    eff_owner = str(owner_session or src.get("owner_session") or "")
    created = scope_open(
        conn,
        scope_id=fork_id,
        root_swarm_id=fork_id,
        owner_session=eff_owner,
        tier=str(src.get("tier") or "B"),
        vision_anchor=new_va,
        loop_spec=new_lp,
        max_members=int(src.get("max_members") or 0),
        domain_profile=str(src.get("domain_profile") or "auto"),
    )
    copied_facts = 0
    for f in snap.get("facts") or []:
        try:
            fact_put(
                conn,
                fork_id,
                str(f["key"]),
                f["value"],
                kind=str(f.get("kind") or "env"),
                namespace=str(f.get("namespace") or "workspace"),
                confidence=float(f.get("confidence") or 0.8),
                author_session=eff_owner,
                evidence_ref=f"fork:{source_scope_id}@{at_seq}",
            )
            copied_facts += 1
        except Exception:
            pass
    if steer_note and str(steer_note).strip():
        post_msg(conn, fork_id, eff_owner or "owner", "owner", "steer", str(steer_note).strip(), parse_mentions=False)
    event_append(conn, fork_id, "scope.forked", actor=eff_owner, payload={"source_scope_id": source_scope_id, "at_seq": int(at_seq), "git_base_sha": snap.get("git_tree_sha") or ""})
    return {
        "ok": True,
        "scope_id": fork_id,
        "source_scope_id": source_scope_id,
        "at_seq": int(at_seq),
        "git_base_sha": snap.get("git_tree_sha") or "",
        "copied_facts": copied_facts,
        "scope": created,
    }


def pod_list_paused(conn: sqlite3.Connection, scope_id: str) -> list[str]:
    sc = scope_get(conn, scope_id)
    if sc is None:
        return []
    raw = _decode_json_val(sc.get("paused_pods_json"))
    if not isinstance(raw, list):
        return []
    return [str(x).strip() for x in raw if str(x or "").strip()]


def pod_is_paused(conn: sqlite3.Connection, scope_id: str, pod_label: str) -> bool:
    lbl = str(pod_label or "").strip().lower()
    if not lbl:
        return False
    return any(p.lower() == lbl for p in pod_list_paused(conn, scope_id))


def pod_set_paused(conn: sqlite3.Connection, scope_id: str, pod_label: str, paused: bool = True) -> dict[str, Any]:
    lbl = str(pod_label or "").strip()[:128]
    if not (scope_id and lbl):
        return {"ok": False, "error": "scope_id and pod_label are required"}

    def _op() -> dict[str, Any]:
        if scope_get(conn, scope_id) is None:
            return {"ok": False, "error": f"no such scope {scope_id!r}"}
        cur = pod_list_paused(conn, scope_id)
        low = lbl.lower()
        filtered = [p for p in cur if p.lower() != low]
        if paused:
            filtered.append(lbl)
        conn.execute("UPDATE scopes SET paused_pods_json=? WHERE scope_id=?", (json.dumps(filtered, ensure_ascii=False), scope_id))
        return {"ok": True, "scope_id": scope_id, "pod_label": lbl, "paused": bool(paused), "paused_pods": filtered}

    res = _run_immediate(conn, _op)
    if res.get("ok"):
        event_append(conn, scope_id, "pod.paused" if paused else "pod.resumed", payload={"pod_label": lbl, "paused": bool(paused)})
    return res


def score_warm_affinity(
    conn: sqlite3.Connection,
    scope_id: str,
    required_paths: list[str] | None = None,
    required_role: str | None = None,
) -> list[dict[str, Any]]:
    """Contract-Net affinity scorer ranking warm non-retired teammates by role match & path overlap."""
    req_role = _policies.resolve_role_profile(str(required_role)).name if required_role else ""
    req_paths = [normalize_claim_item(p) for p in (required_paths or []) if normalize_claim_item(p)]
    members = roster_list(conn, scope_id)
    steps = step_list(conn, scope_id)
    active_sessions = {str(s.get("child_session") or "") for s in steps if s.get("status") == "active"}
    done_counts: dict[str, int] = {}
    for s in steps:
        if s.get("status") == "done" and s.get("child_session"):
            cs = str(s["child_session"])
            done_counts[cs] = done_counts.get(cs, 0) + 1

    ranked: list[dict[str, Any]] = []
    for m in members:
        st = str(m.get("state") or "")
        if st == STATE_RETIRED:
            continue
        cs = str(m.get("child_session") or "")
        if not cs or cs.startswith("spawning:"):
            continue
        rp = _policies.resolve_role_profile(str(m.get("role_profile") or "coder")).name
        score = 0
        if req_role and rp == req_role:
            score += 40
        if st in (STATE_WAITING, STATE_IDLE, STATE_DORMANT):
            score += 15
        if cs in active_sessions:
            score -= 50
        score += min(30, done_counts.get(cs, 0) * 10)
        try:
            ap = [normalize_claim_item(p) for p in json.loads(m.get("allowed_paths_json") or "[]") if normalize_claim_item(p)]
        except Exception:
            ap = []
        overlap = 0
        for rp_item in req_paths:
            if any(rp_item == a or rp_item.startswith(a.rstrip("\\/") + os.sep) or a.startswith(rp_item.rstrip("\\/") + os.sep) for a in ap):
                overlap += 1
        score += overlap * 20
        ranked.append({
            "child_session": cs,
            "role_name": str(m.get("role_name") or ""),
            "role_profile": rp,
            "state": st,
            "score": score,
            "path_overlap": overlap,
            "done_steps": done_counts.get(cs, 0),
        })
    ranked.sort(key=lambda x: (x["score"], x["path_overlap"], x["done_steps"]), reverse=True)
    return ranked
