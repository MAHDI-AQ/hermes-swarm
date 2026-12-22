"""Swarm bus submodule: lineage.

Owns three additive layers over ``session_lineage.db``:

* v1 routing (``session_routes`` / ``active_roots`` / ``scope_routes``) — zero payload, address-only.
* v2 cross-session ``swarm_catalog`` — one row per root swarm (goal, repo, verdict, cost, SHAs).
* v2 ``workspace_locks`` — one row per real repository path, so two chat tabs never clobber one repo.
"""
from __future__ import annotations

import collections, contextlib, hashlib, json, os, re, sqlite3, tempfile, threading, time, weakref
from pathlib import Path
from typing import Any

from ._ref import bus_ref as _b

_LINEAGE_LOCK = threading.Lock()
_LINEAGE_WRITER_CONN: sqlite3.Connection | None = None
_LINEAGE_WRITER_PATH: str = ""
_LINEAGE_WRITER_SIG: tuple[int, int] | None = None

_PLACEHOLDER_OWNERS = frozenset({"owner", "user", "human"})

def owner_partition_key(root_owner_session: str) -> str:
    """Return Windows MAX_PATH-safe deterministic partition directory key '<slug>_<sha12>'."""
    canon = str(root_owner_session or "").strip()
    if not canon:
        raise ValueError("root_owner_session is required")
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", canon).strip("._-")[:20] or "sess"
    digest = hashlib.sha256(canon.encode("utf-8", errors="replace")).hexdigest()[:12]
    return f"{slug}_{digest}"

def swarm_bus_root(
    base_db_path: str | os.PathLike[str] | None = None,
    *,
    home: str | os.PathLike[str] | None = None,
) -> Path:
    """Return canonical ``plugin-data/swarm-bus`` directory.

    Accepts either a DB/partition/dir path (``base_db_path``) or an explicit Hermes
    home directory (``home=...``), matching ``path_utils.swarm_bus_root(home=...)``.
    """
    if home is not None and base_db_path is None:
        return Path(home).expanduser().resolve() / "plugin-data" / "swarm-bus"
    raw = base_db_path if base_db_path is not None else _b.db_path()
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
    vault = (blobs_root / _b._safe_blob_root(scope_or_root_id)).resolve()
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
    cand = (root_dir / _b._safe_blob_root(scope_id)).resolve()
    if str(lane_key or "").strip():
        cand = (cand / _b._safe_blob_root(lane_key)).resolve()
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
    conn.execute(f"PRAGMA journal_size_limit={_b.JOURNAL_SIZE_LIMIT}")
    return conn

def _invalidate_lineage_writer_locked() -> None:
    global _LINEAGE_WRITER_CONN, _LINEAGE_WRITER_PATH, _LINEAGE_WRITER_SIG
    conn = _LINEAGE_WRITER_CONN
    _LINEAGE_WRITER_CONN = None
    _LINEAGE_WRITER_PATH = ""
    _LINEAGE_WRITER_SIG = None
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


def close_lineage_writer() -> None:
    """Close the pooled session_lineage.db writer connection cleanly."""
    with _LINEAGE_LOCK:
        _invalidate_lineage_writer_locked()


def _get_lineage_writer_locked(lpath: Path) -> sqlite3.Connection:
    global _LINEAGE_WRITER_CONN, _LINEAGE_WRITER_PATH, _LINEAGE_WRITER_SIG
    norm_path = str(lpath.resolve())
    sig = _b._db_file_sig(norm_path)
    conn = _LINEAGE_WRITER_CONN
    if conn is not None and _LINEAGE_WRITER_PATH == norm_path and (sig is None or _LINEAGE_WRITER_SIG == sig):
        try:
            conn.execute("SELECT 1").fetchone()
            return conn
        except Exception:
            _invalidate_lineage_writer_locked()
    elif conn is not None:
        _invalidate_lineage_writer_locked()
    conn = _open_lineage_conn(lpath, readonly=False)
    try:
        _b._schema.ensure_lineage_schema(conn)
        # Wave 2.1: every writer connection carries the v2 catalog/lock tables, so a v1 database
        # upgrades in place on first open and the stamped ``user_version`` is 2, not 1.
        ensure_lineage_v2(conn)
    except Exception:
        try:
            conn.close()
        except Exception:
            pass
        raise
    _LINEAGE_WRITER_CONN = conn
    _LINEAGE_WRITER_PATH = norm_path
    _LINEAGE_WRITER_SIG = _b._db_file_sig(norm_path)
    return conn


def _lineage_prune_partition(
    owner_key_or_rel: str,
    *,
    base_db_path: str | os.PathLike[str] | None = None,
) -> int:
    """Delete all lineage routing rows referencing a pruned session partition directory."""
    tok = str(owner_key_or_rel or "").strip().replace("\\", "/").strip("/")
    if not tok:
        return 0
    lpath = lineage_db_path(base_db_path)
    if not lpath.is_file():
        return 0
    like_pat = f"sessions/{tok}/%" if not tok.startswith("sessions/") else f"{tok}%"
    with _LINEAGE_LOCK:
        conn = _get_lineage_writer_locked(lpath)
        _b._schema._begin_immediate(conn)
        try:
            total = 0
            for tbl in ("session_routes", "scope_routes", "active_roots"):
                cur = conn.execute(f"DELETE FROM {tbl} WHERE db_relpath LIKE ? OR db_relpath = ?", (like_pat, tok))
                total += int(cur.rowcount or 0)
            conn.commit()
            return total
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise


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
    now = _b._now()
    with _LINEAGE_LOCK:
        conn = _get_lineage_writer_locked(lpath)
        _b._schema._begin_immediate(conn)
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
    now = _b._now()
    with _LINEAGE_LOCK:
        conn = _get_lineage_writer_locked(lpath)
        _b._schema._begin_immediate(conn)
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
    now = _b._now()
    with _LINEAGE_LOCK:
        conn = _get_lineage_writer_locked(lpath)
        _b._schema._begin_immediate(conn)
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
    raw = _b._conn_db_path(conn)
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
    target = str(db_path or "").strip() or _b._default_db_path()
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
        now = _b._now()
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

def _partition_sync_scope(conn: sqlite3.Connection, scope: dict[str, Any], *, state: str = "open") -> None:
    # Wave 2.1: the catalog is written for every root scope regardless of storage layout, so a
    # later session (or an override/legacy DB) can still browse this swarm after it closes.
    with contextlib.suppress(Exception):
        catalog_sync_scope(conn, str(scope.get("scope_id") or ""), state=state)
    pctx = _partition_context_for_conn(conn)
    if pctx is None:
        return
    part_db, base_db = pctx
    sc_id = str(scope.get("scope_id") or "").strip()
    root_id = str(scope.get("root_swarm_id") or sc_id).strip()
    own = str(scope.get("owner_session") or "").strip()
    root_own = _b._scope_root_owner(conn, sc_id, own)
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
    sc = _b.scope_get(conn, scope_id)
    if sc is None:
        return
    root_id = str(sc.get("root_swarm_id") or scope_id).strip()
    root_own = _b._scope_root_owner(conn, scope_id)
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

def _partition_sync_close(conn: sqlite3.Connection, scope_id: str, root_swarm_id: str, root_owner: str, *, state: str = "closed") -> None:
    # Wave 2.1: close-time catalog row (state, verdict, cost, SHAs, capsule linkage) and lock
    # release run before the routing early-returns below so every storage layout records them.
    eff_state = str(state or "closed").strip().lower() or "closed"
    with contextlib.suppress(Exception):
        catalog_sync_scope(conn, scope_id, state=eff_state)
    with contextlib.suppress(Exception):
        # Only the root's own close releases the repository lock: closing a child lane while the
        # swarm is still running must never hand the repo to another session.
        if str(scope_id or "").strip() == str(root_swarm_id or scope_id or "").strip():
            workspace_lock_release(root_swarm_id or scope_id, base_db_path=_catalog_base(conn=conn))
    pctx = _partition_context_for_conn(conn)
    if pctx is None:
        return
    _, base_db = pctx
    own = (root_owner or "").strip() or _b._scope_root_owner(conn, scope_id)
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


def runtime_kv_get(
    conn: sqlite3.Connection,
    scope_id: str,
    key: str,
    *,
    default: Any = None,
) -> Any:
    """Read a JSON-encoded runtime_kv entry, returning ``default`` if absent or unreadable."""
    sc = str(scope_id or "global").strip() or "global"
    k = str(key or "").strip()
    if not k:
        return default
    try:
        row = conn.execute("SELECT value_json FROM runtime_kv WHERE scope_id=? AND key=?", (sc, k)).fetchone()
    except sqlite3.Error:
        return default
    if row is None:
        return default
    try:
        return json.loads(str(row["value_json"]))
    except Exception:
        return default


def runtime_kv_set(
    conn: sqlite3.Connection,
    scope_id: str,
    key: str,
    value: Any,
) -> None:
    """Atomically upsert a JSON-encoded value into runtime_kv."""
    sc = str(scope_id or "global").strip() or "global"
    k = str(key or "").strip()
    if not k:
        raise ValueError("runtime_kv key is required")
    val_json = json.dumps(value, ensure_ascii=False)
    now = _b._now()

    def _op() -> None:
        conn.execute(
            "INSERT INTO runtime_kv(scope_id, key, value_json, updated_ts) VALUES(?, ?, ?, ?)"
            " ON CONFLICT(scope_id, key) DO UPDATE SET value_json=excluded.value_json, updated_ts=excluded.updated_ts",
            (sc, k, val_json, now),
        )

    _b._run_immediate(conn, _op)


def runtime_kv_delete(conn: sqlite3.Connection, scope_id: str, key: str) -> int:
    """Atomically delete a runtime_kv entry and return deleted rowcount."""
    sc = str(scope_id or "global").strip() or "global"
    k = str(key or "").strip()
    if not k:
        return 0

    def _op() -> int:
        cur = conn.execute("DELETE FROM runtime_kv WHERE scope_id=? AND key=?", (sc, k))
        return int(cur.rowcount or 0)

    return int(_b._run_immediate(conn, _op))


# --------------------------------------------------------------------------- #
# Wave 2.1 (v25.2): cross-session swarm catalog + same-repo workspace locks
# --------------------------------------------------------------------------- #
#
# Both tables are additive (``CREATE TABLE IF NOT EXISTS``) on top of the v1 routing schema, so a
# v1 ``session_lineage.db`` upgrades in place on first open and re-running the migration twice is a
# no-op. The catalog is *metadata only* (no prompt text, no payloads): enough for a later session or
# the cockpit to name a swarm, show its repo, verdict, step counts, cost and landing SHAs, and to
# open the archived board. ``workspace_locks`` is the same-repo collision guard: one row per real
# repository path, held by the root swarm that is currently mutating it.

#: Additive lineage schema revision owned by this module. v1 = routing only; v2 adds the two tables
#: below. ``store_schema.LINEAGE_SCHEMA_VERSION`` is kept in lockstep (2) and points here for the DDL;
#: every writer connection upgrades on open, so the on-disk ``user_version`` is 2 after any write.
LINEAGE_SCHEMA_VERSION = 2
LINEAGE_SCHEMA_VERSION_V1 = 1
LINEAGE_V2_TABLES = ("swarm_catalog", "workspace_locks")
LINEAGE_CATALOG_FIELDS: tuple[str, ...] = (
    "root_swarm_id",
    "owner_session",
    "project_root_realpath",
    "repo_label",
    "goal_title",
    "profile",
    "state",
    "verified",
    "steps_done",
    "steps_total",
    "cost_usd",
    "total_tokens",
    "git_base_sha",
    "git_landed_sha",
    "integrate_branch",
    "pinned",
    "summary_digest",
    "created_ts",
    "closed_ts",
    "db_relpath",
)
_CATALOG_INT_FIELDS = frozenset({"steps_done", "steps_total", "total_tokens", "pinned"})
_CATALOG_BOOL_FIELDS = frozenset({"verified"})
_CATALOG_REAL_FIELDS = frozenset({"cost_usd", "created_ts", "closed_ts"})
_LINEAGE_V2_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS swarm_catalog (
        root_swarm_id TEXT PRIMARY KEY,
        owner_session TEXT NOT NULL DEFAULT '',
        project_root_realpath TEXT NOT NULL DEFAULT '',
        repo_label TEXT NOT NULL DEFAULT '',
        goal_title TEXT NOT NULL DEFAULT '',
        profile TEXT NOT NULL DEFAULT '',
        state TEXT NOT NULL DEFAULT 'open',
        verified INTEGER NOT NULL DEFAULT 0,
        steps_done INTEGER NOT NULL DEFAULT 0,
        steps_total INTEGER NOT NULL DEFAULT 0,
        cost_usd REAL NOT NULL DEFAULT 0.0,
        total_tokens INTEGER NOT NULL DEFAULT 0,
        git_base_sha TEXT NOT NULL DEFAULT '',
        git_landed_sha TEXT NOT NULL DEFAULT '',
        integrate_branch TEXT NOT NULL DEFAULT '',
        pinned INTEGER NOT NULL DEFAULT 0,
        summary_digest TEXT NOT NULL DEFAULT '',
        created_ts REAL NOT NULL DEFAULT 0.0,
        closed_ts REAL,
        db_relpath TEXT NOT NULL DEFAULT ''
    )""",
    "CREATE INDEX IF NOT EXISTS idx_catalog_owner ON swarm_catalog(owner_session, created_ts DESC)",
    "CREATE INDEX IF NOT EXISTS idx_catalog_repo ON swarm_catalog(project_root_realpath, closed_ts DESC)",
    "CREATE INDEX IF NOT EXISTS idx_catalog_state ON swarm_catalog(state, closed_ts DESC)",
    """CREATE TABLE IF NOT EXISTS workspace_locks (
        project_root_realpath TEXT PRIMARY KEY,
        active_root_swarm_id TEXT NOT NULL,
        owner_session TEXT NOT NULL,
        acquired_ts REAL NOT NULL,
        state TEXT NOT NULL DEFAULT 'open',
        owner_pid INTEGER NOT NULL DEFAULT 0,
        boot_epoch_id TEXT NOT NULL DEFAULT ''
    )""",
    "CREATE INDEX IF NOT EXISTS idx_workspace_locks_owner ON workspace_locks(owner_session, acquired_ts DESC)",
    # Wave 28.3: conversation_id -> Topic/Named Space binding (folderless chats never collide).
    """CREATE TABLE IF NOT EXISTS space_bindings (
        conversation_id TEXT PRIMARY KEY,
        space_path TEXT NOT NULL,
        space_name TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL DEFAULT 'topic',
        pinned INTEGER NOT NULL DEFAULT 0,
        created_ts REAL NOT NULL DEFAULT 0.0,
        updated_ts REAL NOT NULL DEFAULT 0.0
    )""",
    "CREATE INDEX IF NOT EXISTS idx_space_bindings_path ON space_bindings(space_path)",
)

#: A crash that never released its lock must not wedge a repository forever; the row is still
#: reclaimable by a later open, but only after this much wall-clock time has passed.
_LOCK_MAX_AGE_S = 30 * 86400.0

#: LIFE2-02 grace: a lock whose catalog/routing row has not been written yet (the catalog sync is
#: best-effort) is still treated as live for this long when its owner process is alive.
_LOCK_ORPHAN_GRACE_S = 6 * 3600.0

#: Bounded internal-warning ring (SILENT-01). Bus-layer counterpart of ``_hooks.config``'s
#: recorder: lineage/fork/lock failures used to be swallowed by ``except: pass``.
_INTERNAL_WARNINGS_MAX = 200
_INTERNAL_WARNING_RECENT: collections.deque[dict[str, Any]] = collections.deque(maxlen=_INTERNAL_WARNINGS_MAX)
_INTERNAL_WARNING_COUNTS: dict[str, int] = {}


def record_internal_warning(area: str, code: str, detail: str = "") -> dict[str, Any]:
    """Record a non-fatal bus-layer error for ``/state`` and the support bundle (SILENT-01)."""
    rec = {
        "area": str(area or "bus")[:48],
        "code": str(code or "unknown")[:64],
        "detail": str(detail or "")[:400],
        "ts": _b._now(),
        "count": 0,
    }
    key = f"{rec['area']}:{rec['code']}"
    try:
        _INTERNAL_WARNING_COUNTS[key] = int(_INTERNAL_WARNING_COUNTS.get(key, 0)) + 1
        rec["count"] = _INTERNAL_WARNING_COUNTS[key]
        _INTERNAL_WARNING_RECENT.append(rec)
    except Exception:
        pass
    return rec


def internal_warnings() -> dict[str, Any]:
    """Snapshot of bus-layer internal warnings (counts + newest 20 entries)."""
    counts = dict(_INTERNAL_WARNING_COUNTS)
    return {
        "count": int(sum(counts.values())),
        "by_area": counts,
        "recent": [dict(x) for x in list(_INTERNAL_WARNING_RECENT)[-20:]],
    }


def reset_internal_warnings() -> None:
    """Test hook: clear the bus-layer warning ring."""
    _INTERNAL_WARNING_COUNTS.clear()
    _INTERNAL_WARNING_RECENT.clear()


#: The typed answer to "this repository is already being mutated": never a silent double-open.
REPO_COLLISION_CHOICES: tuple[dict[str, str], ...] = (
    {
        "id": "attach",
        "label": "Share this repository with the live swarm (shared claims, one lander).",
        "how": "hive_scope(action='open', repo_mode='attach')",
    },
    {
        "id": "queue",
        "label": "Wait for the live swarm to close, then open (nothing is mutated now).",
        "how": "hive_scope(action='open', repo_mode='queue')",
    },
    {
        "id": "isolated_branch",
        "label": "Open now on an isolated branch of the same repository.",
        "how": "hive_scope(action='open', repo_mode='isolated_branch')",
    },
)


def _ensure_workspace_lock_columns(conn: sqlite3.Connection) -> None:
    """Add the self-contained lock columns to an existing v2 database (LIFE2-02).

    ``CREATE TABLE IF NOT EXISTS`` never adds columns, so an install created before this
    revision would keep a lock row that only catalog/routing rows can prove live — exactly the
    silent double-open this fixes. ALTER TABLE is additive and idempotent.
    """
    try:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(workspace_locks)").fetchall()}
    except sqlite3.Error:
        return
    for name, decl in (
        ("state", "TEXT NOT NULL DEFAULT 'open'"),
        ("owner_pid", "INTEGER NOT NULL DEFAULT 0"),
        ("boot_epoch_id", "TEXT NOT NULL DEFAULT ''"),
    ):
        if name in cols:
            continue
        try:
            conn.execute(f"ALTER TABLE workspace_locks ADD COLUMN {name} {decl}")
        except sqlite3.Error as exc:
            record_internal_warning("lineage", "lock_column_add_failed", f"{name}: {type(exc).__name__}")


def ensure_lineage_v2(conn: sqlite3.Connection) -> None:
    """Idempotently add the v2 catalog/lock tables and stamp ``PRAGMA user_version = 2``."""
    need_tx = not conn.in_transaction
    if need_tx:
        _b._schema._begin_immediate(conn)
    try:
        for stmt in _LINEAGE_V2_STATEMENTS:
            conn.execute(stmt)
        _ensure_workspace_lock_columns(conn)
        try:
            cur = conn.execute("PRAGMA user_version").fetchone()
            have = int(cur[0] if cur else 0)
        except (sqlite3.Error, TypeError, ValueError):
            have = 0
        # Never downgrade a database stamped by a newer store_schema revision.
        try:
            peer = int(getattr(_b._schema, "LINEAGE_SCHEMA_VERSION", 0) or 0)
        except (TypeError, ValueError):
            peer = 0
        conn.execute(f"PRAGMA user_version = {max(have, LINEAGE_SCHEMA_VERSION, peer)}")
        if need_tx:
            conn.commit()
    except Exception:
        if need_tx and conn.in_transaction:
            conn.rollback()
        raise


def lineage_v2_ready(conn: sqlite3.Connection) -> bool:
    """Return True iff both v2 tables exist on *conn* (cheap ``sqlite_master`` probe)."""
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('swarm_catalog', 'workspace_locks')"
        ).fetchall()
    except sqlite3.Error:
        return False
    return {str(r[0]) for r in rows} == set(LINEAGE_V2_TABLES)


@contextlib.contextmanager
def _lineage_write(lpath: Path):
    """Serialize one lineage write transaction on the pooled writer connection."""
    with _LINEAGE_LOCK:
        conn = _get_lineage_writer_locked(lpath)
        _b._schema._begin_immediate(conn)
        try:
            yield conn
            conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise


def _catalog_base(
    conn: sqlite3.Connection | None = None,
    base_db_path: str | os.PathLike[str] | None = None,
) -> Path:
    """Return the swarm-bus root that owns ``session_lineage.db`` for this conn/caller."""
    if base_db_path is not None and str(os.fspath(base_db_path)).strip():
        return swarm_bus_root(base_db_path)
    if conn is not None:
        pctx = _partition_context_for_conn(conn)
        if pctx is not None:
            return swarm_bus_root(pctx[1])
        raw = _b._conn_db_path(conn)
        if raw and raw not in (":memory:", "file::memory:") and not str(raw).startswith("file:"):
            return swarm_bus_root(raw)
    return swarm_bus_root(_b.db_path())


def workspace_repo_key(project_root: str | os.PathLike[str] | None) -> str:
    """Return the comparison/lock key for a repository path (realpath, case-folded on Windows)."""
    raw = str(project_root or "").strip()
    if not raw:
        return ""
    try:
        return os.path.normcase(os.path.realpath(raw))
    except OSError:
        return os.path.normcase(os.path.abspath(raw))


def _branch_slug(value: str, fallback: str = "scope") -> str:
    """Mirror ``_runner.worktrees_git._safe_wt_slug`` without importing the runner."""
    cleaned = "".join(ch if (ch.isalnum() or ch in "-_") else "_" for ch in str(value or "").strip())
    return cleaned.strip("_-") or fallback


def _current_profile_label() -> str:
    """Best-effort current profile token (``P5``) from the bus profiles module."""
    for attr in ("current_profile", "resolve_profile"):
        fn = getattr(_b, attr, None)
        if callable(fn):
            try:
                preset = fn()
                name = str(getattr(preset, "name", "") or getattr(preset, "slug", "") or "").strip()
                if name:
                    return name.upper() if name.lower().startswith("p") and len(name) <= 3 else name
            except Exception:
                continue
    return ""


def _coerce_catalog_value(field: str, value: Any) -> Any:
    if field in _CATALOG_BOOL_FIELDS:
        return 1 if value else 0
    if field in _CATALOG_INT_FIELDS:
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return 0
    if field in _CATALOG_REAL_FIELDS:
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0
    return str(value)[:4000]


def _catalog_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out: dict[str, Any] = {k: row[k] for k in row.keys()}
    out["verified"] = bool(out.get("verified"))
    out["pinned"] = bool(out.get("pinned"))
    try:
        out["steps_done"] = int(out.get("steps_done") or 0)
        out["steps_total"] = int(out.get("steps_total") or 0)
        out["total_tokens"] = int(out.get("total_tokens") or 0)
        out["cost_usd"] = round(float(out.get("cost_usd") or 0.0), 6)
        out["created_ts"] = float(out.get("created_ts") or 0.0)
        closed = out.get("closed_ts")
        out["closed_ts"] = float(closed) if closed not in (None, "") else None
    except (TypeError, ValueError):
        pass
    return out


def catalog_upsert(
    root_swarm_id: str,
    *,
    base_db_path: str | os.PathLike[str] | None = None,
    **fields: Any,
) -> dict[str, Any] | None:
    """Insert or update one catalog row; ``None`` values leave the stored column untouched."""
    rid = str(root_swarm_id or "").strip()
    if not rid:
        return None
    provided = {k: v for k, v in fields.items() if k in LINEAGE_CATALOG_FIELDS and v is not None}
    lpath = lineage_db_path(_catalog_base(base_db_path=base_db_path))
    cols = ["root_swarm_id", *provided.keys()]
    vals: list[Any] = [rid, *(_coerce_catalog_value(k, v) for k, v in provided.items())]
    sql = f"INSERT INTO swarm_catalog({', '.join(cols)}) VALUES({', '.join('?' for _ in cols)})"
    updates = ", ".join(f"{c}=excluded.{c}" for c in provided)
    sql += f" ON CONFLICT(root_swarm_id) DO UPDATE SET {updates}" if updates else " ON CONFLICT(root_swarm_id) DO NOTHING"
    with _lineage_write(lpath) as conn:
        ensure_lineage_v2(conn)
        conn.execute(sql, tuple(vals))
        return _catalog_row(conn.execute("SELECT * FROM swarm_catalog WHERE root_swarm_id=?", (rid,)).fetchone())


def catalog_get(
    root_swarm_id: str,
    *,
    base_db_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:
    """Read one catalog row (never creates a file, never raises)."""
    rid = str(root_swarm_id or "").strip()
    if not rid:
        return None
    lpath = lineage_db_path(_catalog_base(base_db_path=base_db_path))
    if not lpath.is_file():
        return None
    conn: sqlite3.Connection | None = None
    try:
        conn = _open_lineage_conn(lpath, readonly=True)
        return _catalog_row(conn.execute("SELECT * FROM swarm_catalog WHERE root_swarm_id=?", (rid,)).fetchone())
    except sqlite3.Error:
        return None
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def catalog_list(
    *,
    repo_root: str = "",
    owner_session: str = "",
    query: str = "",
    state: str = "",
    pinned: bool | None = None,
    limit: int = 20,
    base_db_path: str | os.PathLike[str] | None = None,
) -> list[dict[str, Any]]:
    """Read catalog rows newest-first (pinned first); ``repo_root`` filters to one real path."""
    lpath = lineage_db_path(_catalog_base(base_db_path=base_db_path))
    if not lpath.is_file():
        return []
    where: list[str] = []
    params: list[Any] = []
    key = workspace_repo_key(repo_root)
    if key:
        where.append("project_root_realpath=?")
        params.append(key)
    if str(owner_session or "").strip():
        where.append("owner_session=?")
        params.append(str(owner_session).strip())
    if str(state or "").strip():
        where.append("state=?")
        params.append(str(state).strip().lower())
    if pinned is not None:
        where.append("pinned=?")
        params.append(1 if pinned else 0)
    needle = str(query or "").strip()
    if needle:
        where.append("(goal_title LIKE ? OR repo_label LIKE ? OR root_swarm_id LIKE ? OR owner_session LIKE ?)")
        params.extend([f"%{needle}%"] * 4)
    try:
        lim = max(1, min(int(limit or 20), 200))
    except (TypeError, ValueError):
        lim = 20
    sql = "SELECT * FROM swarm_catalog"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY pinned DESC, COALESCE(closed_ts, created_ts) DESC LIMIT ?"
    params.append(lim)
    conn: sqlite3.Connection | None = None
    try:
        conn = _open_lineage_conn(lpath, readonly=True)
        return [r for r in (_catalog_row(row) for row in conn.execute(sql, tuple(params)).fetchall()) if r]
    except sqlite3.Error:
        return []
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def catalog_mark_open(
    root_swarm_id: str,
    *,
    base_db_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:
    """Flip a reopened swarm back to ``open`` and clear ``closed_ts`` (history shows it live again)."""
    rid = str(root_swarm_id or "").strip()
    if not rid:
        return None
    lpath = lineage_db_path(_catalog_base(base_db_path=base_db_path))
    with _lineage_write(lpath) as conn:
        ensure_lineage_v2(conn)
        conn.execute("UPDATE swarm_catalog SET state='open', closed_ts=NULL WHERE root_swarm_id=?", (rid,))
        return _catalog_row(conn.execute("SELECT * FROM swarm_catalog WHERE root_swarm_id=?", (rid,)).fetchone())


def catalog_set_pinned(
    root_swarm_id: str,
    pinned: bool,
    *,
    base_db_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:
    """Pin/unpin an archived swarm so retention never purges it."""
    return catalog_upsert(root_swarm_id, base_db_path=base_db_path, pinned=bool(pinned))


def catalog_delete(
    root_swarm_id: str,
    *,
    base_db_path: str | os.PathLike[str] | None = None,
) -> int:
    """Delete one catalog row (used by the privacy tombstone sweep); returns rows removed."""
    rid = str(root_swarm_id or "").strip()
    if not rid:
        return 0
    lpath = lineage_db_path(_catalog_base(base_db_path=base_db_path))
    if not lpath.is_file():
        return 0
    with _lineage_write(lpath) as conn:
        cur = conn.execute("DELETE FROM swarm_catalog WHERE root_swarm_id=?", (rid,))
        return int(cur.rowcount or 0)


# --------------------------------------------------------------------------- #
# Wave 28.3 (v28.3): conversation_id -> Topic/Named Space bindings
# --------------------------------------------------------------------------- #
_SPACE_BINDING_FIELDS = (
    "conversation_id",
    "space_path",
    "space_name",
    "kind",
    "pinned",
    "created_ts",
    "updated_ts",
)


def _space_binding_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out: dict[str, Any] = {k: row[k] for k in row.keys() if k in _SPACE_BINDING_FIELDS}
    out["pinned"] = bool(out.get("pinned"))
    for key in ("created_ts", "updated_ts"):
        try:
            out[key] = float(out.get(key) or 0.0)
        except (TypeError, ValueError):
            out[key] = 0.0
    return out


def space_binding_set(
    conversation_id: str,
    space_path: str,
    *,
    space_name: str = "",
    kind: str = "topic",
    pinned: bool = False,
    base_db_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:
    """Upsert the ``conversation_id -> space_path`` binding in ``session_lineage.db``."""
    cid = str(conversation_id or "").strip()
    sp = str(space_path or "").strip()
    if not cid or not sp:
        return None
    lpath = lineage_db_path(_catalog_base(base_db_path=base_db_path))
    now = float(_b._now()) if callable(getattr(_b, "_now", None)) else float(__import__("time").time())
    with _lineage_write(lpath) as conn:
        ensure_lineage_v2(conn)
        existing = conn.execute(
            "SELECT created_ts FROM space_bindings WHERE conversation_id=?", (cid,)
        ).fetchone()
        try:
            created = float(existing[0]) if existing is not None and existing[0] else now
        except (TypeError, ValueError):
            created = now
        conn.execute(
            "INSERT INTO space_bindings(conversation_id, space_path, space_name, kind, pinned, created_ts, updated_ts) "
            "VALUES(?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(conversation_id) DO UPDATE SET "
            "space_path=excluded.space_path, space_name=excluded.space_name, kind=excluded.kind, "
            "pinned=excluded.pinned, updated_ts=excluded.updated_ts",
            (
                cid,
                sp,
                str(space_name or "").strip()[:128],
                str(kind or "topic").strip().lower()[:32] or "topic",
                1 if pinned else 0,
                created,
                now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM space_bindings WHERE conversation_id=?", (cid,)
        ).fetchone()
        return _space_binding_row(row)


def space_binding_get(
    conversation_id: str,
    *,
    base_db_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:
    """Read-only lookup of one conversation's bound space; never creates the DB."""
    cid = str(conversation_id or "").strip()
    if not cid:
        return None
    lpath = lineage_db_path(_catalog_base(base_db_path=base_db_path))
    if not lpath.is_file():
        return None
    try:
        conn = _open_lineage_conn(lpath, readonly=True)
    except Exception:
        return None
    try:
        row = conn.execute(
            "SELECT * FROM space_bindings WHERE conversation_id=?", (cid,)
        ).fetchone()
        return _space_binding_row(row)
    except sqlite3.Error:
        return None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def space_binding_delete(
    conversation_id: str,
    *,
    base_db_path: str | os.PathLike[str] | None = None,
) -> bool:
    """Delete one conversation's binding (used by detach / session-delete purge)."""
    cid = str(conversation_id or "").strip()
    if not cid:
        return False
    lpath = lineage_db_path(_catalog_base(base_db_path=base_db_path))
    if not lpath.is_file():
        return False
    try:
        with _lineage_write(lpath) as conn:
            ensure_lineage_v2(conn)
            cur = conn.execute(
                "DELETE FROM space_bindings WHERE conversation_id=?", (cid,)
            )
            return int(cur.rowcount or 0) > 0
    except Exception:
        return False


def space_binding_list(
    *,
    base_db_path: str | os.PathLike[str] | None = None,
) -> list[dict[str, Any]]:
    """All space bindings, newest first; read-only and empty when absent."""
    lpath = lineage_db_path(_catalog_base(base_db_path=base_db_path))
    if not lpath.is_file():
        return []
    try:
        conn = _open_lineage_conn(lpath, readonly=True)
    except Exception:
        return []
    try:
        rows = conn.execute(
            "SELECT * FROM space_bindings ORDER BY updated_ts DESC, conversation_id ASC"
        ).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        try:
            conn.close()
        except Exception:
            pass
    out: list[dict[str, Any]] = []
    for row in rows:
        item = _space_binding_row(row)
        if item is not None:
            out.append(item)
    return out


def lineage_db_for_relpath(
    db_relpath: str,
    *,
    base_db_path: str | os.PathLike[str] | None = None,
) -> Path | None:
    """Resolve a catalog ``db_relpath`` to an absolute path inside the swarm-bus root."""
    rel = str(db_relpath or "").strip()
    if not rel:
        return None
    try:
        return _resolve_lineage_relpath(_catalog_base(base_db_path=base_db_path), rel)
    except ValueError:
        return None


def _capsule_totals_with_status(conn: sqlite3.Connection, scope_id: str) -> tuple[float, int, str]:
    """Read cost, token totals, and honest ``cost_status`` from close capsule + FinOps forensics."""
    cost = 0.0
    cost_status = "unknown"
    tokens = 0
    cap: dict[str, Any] = {}
    try:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(scopes)").fetchall()}
    except sqlite3.Error:
        cols = set()
    if "close_capsule_json" in cols:
        try:
            row = conn.execute("SELECT close_capsule_json FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
            raw = str((row[0] if row is not None else "") or "").strip()
            if raw:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    cap = parsed
        except Exception:
            cap = {}
    if cap:
        totals = cap.get("totals") if isinstance(cap.get("totals"), dict) else cap
        raw_cs = str(totals.get("cost_status") or "").strip().lower()
        with contextlib.suppress(TypeError, ValueError):
            cost = float(totals.get("cost_usd") or 0.0)
        if cost > 0.0:
            cost_status = "estimated" if raw_cs in ("estimated", "api_equiv_estimated") else "priced"
        else:
            rep = 0.0
            est = 0.0
            with contextlib.suppress(TypeError, ValueError):
                rep = float(totals.get("reported_cost_usd") or 0.0)
            with contextlib.suppress(TypeError, ValueError):
                est = float(totals.get("estimated_api_equiv_usd") or 0.0)
            if rep > 0.0:
                cost, cost_status = rep, "priced"
            elif est > 0.0:
                cost, cost_status = est, "estimated"
        with contextlib.suppress(TypeError, ValueError):
            tokens = int(totals.get("total_tokens") or 0)
        if not tokens:
            members = cap.get("members")
            if isinstance(members, list):
                for m in members:
                    if not isinstance(m, dict):
                        continue
                    mt = 0
                    with contextlib.suppress(TypeError, ValueError):
                        mt = int(m.get("total_tokens") or 0)
                    if not mt:
                        with contextlib.suppress(TypeError, ValueError):
                            mt = (
                                int(m.get("input_tokens") or 0)
                                + int(m.get("cached_tokens") or 0)
                                + int(m.get("cache_write_tokens") or 0)
                                + int(m.get("output_tokens") or 0)
                            )
                    tokens += max(0, mt)
    # Fall back to persisted FinOps forensics (scope_metrics.forensics) when capsule has zeros.
    if cost <= 0.0 or tokens <= 0:
        try:
            fx_fn = getattr(_b, "finops_scope_report", None)
            fx_rep = dict(fx_fn(conn, scope_id) or {}) if callable(fx_fn) else {}
            fx_tot = fx_rep.get("totals") if isinstance(fx_rep.get("totals"), dict) else {}
            if cost <= 0.0 and fx_tot:
                fx_rep_c = float(fx_tot.get("reported_cost_usd") or 0.0)
                fx_est_c = float(fx_tot.get("estimated_api_equiv_usd") or 0.0)
                if fx_rep_c > 0.0:
                    cost, cost_status = fx_rep_c, "priced"
                elif fx_est_c > 0.0:
                    cost, cost_status = fx_est_c, "estimated"
            if tokens <= 0 and fx_tot:
                tokens = (
                    int(fx_tot.get("tokens_in") or 0)
                    + int(fx_tot.get("tokens_out") or 0)
                    + int(fx_tot.get("cache_read") or 0)
                    + int(fx_tot.get("cache_write") or 0)
                )
        except Exception:
            pass
    return max(0.0, cost), max(0, tokens), (cost_status if cost > 0.0 else "unknown")


def _capsule_totals(conn: sqlite3.Connection, scope_id: str) -> tuple[float, int]:
    """Read cost/token totals out of a close capsule (with forensics fallback)."""
    cost, tokens, _status = _capsule_totals_with_status(conn, scope_id)
    return cost, tokens


def _landed_sha(conn: sqlite3.Connection, root_swarm_id: str) -> str:
    for key in ("landed_sha", "git_landed_sha", "integrate_head"):
        val = runtime_kv_get(conn, root_swarm_id, key, default="")
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def catalog_sync_scope(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    state: str = "",
    base_db_path: str | os.PathLike[str] | None = None,
    project_root: str = "",
    profile: str = "",
) -> dict[str, Any] | None:
    """Write/refresh the catalog row for a *root* scope from the live swarm database.

    Runs at open and at close (via ``_partition_sync_scope`` / ``_partition_sync_close`` and the
    ``hive_scope`` open/close actions). Non-root scopes are ignored: one row per root swarm. Every
    field is best-effort — a missing table or an unreadable capsule degrades to a zero/empty value
    instead of blocking an open or a close.
    """
    sid = str(scope_id or "").strip()
    if not sid:
        return None
    try:
        sc = _b.scope_get(conn, sid)
    except Exception:
        return None
    if not isinstance(sc, dict):
        return None
    root_id = str(sc.get("root_swarm_id") or "").strip()
    if not root_id or root_id != sid:
        return None
    lp: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        raw_lp = _b._parse_meta(sc.get("loop_spec_json"))
        lp = raw_lp if isinstance(raw_lp, dict) else {}
    va: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        raw_va = _b._parse_meta(sc.get("vision_anchor_json"))
        va = raw_va if isinstance(raw_va, dict) else {}
    raw_root = str(project_root or lp.get("project_root") or lp.get("cwd") or "").strip()
    repo_key = workspace_repo_key(raw_root)
    repo_label = ""
    if raw_root:
        with contextlib.suppress(Exception):
            repo_label = Path(raw_root.rstrip("\\/")).name
    goal_title = " ".join(str(va.get("goal") or "").split())[:200]
    cur_state = str(state or sc.get("state") or "open").strip().lower() or "open"
    owner = ""
    with contextlib.suppress(Exception):
        owner = str(_b._scope_root_owner(conn, sid) or sc.get("owner_session") or "").strip()
    steps_done = steps_total = 0
    with contextlib.suppress(sqlite3.Error):
        for row in conn.execute(
            "SELECT s.status AS status, COUNT(*) AS n FROM steps s"
            " JOIN scopes c ON c.scope_id = s.scope_id WHERE c.root_swarm_id=? GROUP BY s.status",
            (root_id,),
        ).fetchall():
            n = int(row["n"] or 0)
            steps_total += n
            if str(row["status"] or "") in ("done", "verified"):
                steps_done += n
    verified = False
    cur_cb = str(sc.get("closed_by") or "").strip().lower()
    is_cancelled = cur_state in ("cancelled", "canceled") or cur_cb in _b.CANCELLED_CLOSED_BY
    if cur_state == "closed" and not is_cancelled:
        cap_verified = None
        with contextlib.suppress(Exception):
            cap = _b.scope_close_capsule(conn, sid)
            if isinstance(cap, dict) and cap.get("verified") is not None:
                cap_verified = bool(cap.get("verified"))
        if cap_verified is not None:
            verified = cap_verified
        else:
            with contextlib.suppress(Exception):
                vsum = _b.scope_verification_summary(conn, sid) or {}
                if vsum.get("has_judge_pass") or vsum.get("has_converged_review"):
                    verified = True
                elif (
                    cur_cb != "forced"
                    and not vsum.get("has_writer_steps")
                    and not vsum.get("skipped_writer_steps")
                ):
                    qa_ok = True
                    qa_fn = getattr(_b, "scope_qa_gate", None)
                    if callable(qa_fn):
                        with contextlib.suppress(Exception):
                            qa_res = qa_fn(conn, sid, include_descendants=True) or {}
                            if isinstance(qa_res, dict) and qa_res.get("ok") is False:
                                qa_ok = False
                    verified = qa_ok
    base_sha = str(lp.get("base_sha") or lp.get("git_base_sha") or "").strip()
    if not base_sha:
        with contextlib.suppress(sqlite3.Error):
            row = conn.execute(
                "SELECT git_base_sha FROM steps WHERE scope_id IN"
                " (SELECT scope_id FROM scopes WHERE root_swarm_id=?) AND COALESCE(git_base_sha, '')!=''"
                " ORDER BY step_id ASC LIMIT 1",
                (root_id,),
            ).fetchone()
            base_sha = str((row[0] if row is not None else "") or "").strip()
    cap_cost, cap_tokens = _capsule_totals(conn, sid)
    summary = str(sc.get("summary") or "").strip()
    db_rel = ""
    with contextlib.suppress(Exception):
        raw_db = _b._conn_db_path(conn)
        if raw_db and not str(raw_db).startswith("file:"):
            db_rel = Path(raw_db).resolve().relative_to(_catalog_base(conn=conn).resolve()).as_posix()
    fields: dict[str, Any] = {
        "owner_session": owner,
        "project_root_realpath": repo_key,
        "repo_label": repo_label,
        "goal_title": goal_title,
        "profile": str(profile or _current_profile_label()),
        "state": cur_state,
        "verified": verified,
        "steps_done": steps_done,
        "steps_total": steps_total,
        "cost_usd": cap_cost,
        "total_tokens": cap_tokens,
        "git_base_sha": base_sha,
        "git_landed_sha": _landed_sha(conn, root_id),
        "integrate_branch": f"swarm/{_branch_slug(root_id)}/integrate",
        "created_ts": float(sc.get("created_ts") or 0.0),
        "db_relpath": db_rel,
    }
    if summary:
        fields["summary_digest"] = hashlib.sha256(summary.encode("utf-8", errors="replace")).hexdigest()
    closed_ts = sc.get("closed_ts")
    if cur_state in ("closed", "cancelled") and closed_ts not in (None, ""):
        with contextlib.suppress(TypeError, ValueError):
            fields["closed_ts"] = float(closed_ts)
    return catalog_upsert(root_id, base_db_path=_catalog_base(conn=conn), **fields)


def _root_states(conn: sqlite3.Connection) -> tuple[set[str], set[str]]:
    """Return ``(live, closed)`` root ids from routing *and* the catalog.

    Routing (``active_roots``) only exists for partitioned installs; the catalog row is written for
    every storage layout, so a lock held by an override/legacy database is still recognised as live.
    A root that has a *closed* catalog/routing row is an authoritative "not live" (crash cleanup).
    """
    live: set[str] = set()
    closed: set[str] = set()
    for sql in (
        "SELECT root_swarm_id, state FROM active_roots",
        "SELECT root_swarm_id, state FROM swarm_catalog",
    ):
        try:
            rows = conn.execute(sql).fetchall()
        except sqlite3.Error:
            continue
        for r in rows:
            rid = str(r[0] or "").strip()
            if not rid:
                continue
            if str(r[1] or "").strip().lower() == "open":
                live.add(rid)
            else:
                closed.add(rid)
    return live, closed - live


def _live_root_ids(conn: sqlite3.Connection) -> set[str]:
    """Root swarms that are still open (thin wrapper over :func:`_root_states`)."""
    return _root_states(conn)[0]


def _boot_epoch() -> str:
    """Current process boot epoch, best effort (empty when the bus facade cannot answer)."""
    for name in ("boot_epoch_id", "BOOT_EPOCH_ID"):
        val = getattr(_b, name, None)
        try:
            val = val() if callable(val) else val
        except Exception:
            val = ""
        if str(val or "").strip():
            return str(val).strip()
    return ""


def _current_pid() -> int:
    """Current process id (recorded on the lock row so liveness survives a failed catalog sync)."""
    try:
        return int(os.getpid())
    except Exception:
        return 0


def _pid_alive(pid: int) -> bool:
    """True when *pid* is a live process on this host (delegates to lock-guarded ``path_utils.pid_is_alive``)."""
    try:
        p = int(pid)
    except (TypeError, ValueError):
        return False
    if p <= 0:
        return False
    try:
        import path_utils as _pu  # noqa: PLC0415

        fn = getattr(_pu, "pid_is_alive", None)
        if callable(fn):
            return bool(fn(p))
    except Exception:
        pass
    if p == os.getpid():
        return True
    if os.name == "nt":
        # Never call os.kill(p, 0) on Windows: signal 0 is CTRL_C_EVENT.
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


def _lock_holder(row: sqlite3.Row | dict[str, Any], now: float) -> dict[str, Any]:
    acquired = float(row["acquired_ts"] or 0.0)
    try:
        owner_pid = int(row["owner_pid"] or 0)
    except (KeyError, IndexError, TypeError, ValueError):
        owner_pid = 0
    try:
        state = str(row["state"] or "open")
    except (KeyError, IndexError):
        state = "open"
    try:
        boot = str(row["boot_epoch_id"] or "")
    except (KeyError, IndexError):
        boot = ""
    return {
        "root_swarm_id": str(row["active_root_swarm_id"] or ""),
        "owner_session": str(row["owner_session"] or ""),
        "owner_tag": str(row["owner_session"] or "")[-8:],
        "project_root_realpath": str(row["project_root_realpath"] or ""),
        "acquired_ts": acquired,
        "age_s": max(0, int(now - acquired)) if acquired else 0,
        "state": state,
        "owner_pid": owner_pid,
        "boot_epoch_id": boot,
    }


def _lock_is_live(
    row: sqlite3.Row | dict[str, Any],
    live_ids: set[str],
    now: float,
    closed_ids: set[str] | frozenset[str] = frozenset(),
) -> bool:
    """Is this repository lock still held by a running swarm? (LIFE2-02)

    Three independent pieces of evidence, in order:

    1. a *closed* catalog/routing row is authoritative — the lock is dead;
    2. an *open* catalog/routing row is authoritative — the lock is live;
    3. otherwise the row is self-contained: ``state='open'``, ``owner_pid`` still alive on this boot
       epoch, or at least younger than the orphan grace. This is what makes the guard survive a
       best-effort catalog sync that never landed — the old behaviour reclaimed such a lock and let
       a second chat tab silently double-open the repository.
    """
    rid = str(row["active_root_swarm_id"] or "").strip()
    try:
        state = str(row["state"] or "open").strip().lower()
    except (KeyError, IndexError):
        state = "open"
    if state not in ("", "open"):
        return False
    if rid and rid in closed_ids:
        return False
    acquired = float(row["acquired_ts"] or 0.0)
    if acquired <= 0.0:
        return False
    age = now - acquired
    if age >= _LOCK_MAX_AGE_S:
        return False
    if rid and rid in live_ids:
        return True
    try:
        owner_pid = int(row["owner_pid"] or 0)
    except (KeyError, IndexError, TypeError, ValueError):
        owner_pid = 0
    try:
        row_epoch = str(row["boot_epoch_id"] or "").strip()
    except (KeyError, IndexError):
        row_epoch = ""
    if owner_pid and _pid_alive(owner_pid):
        cur_epoch = _boot_epoch()
        if not (row_epoch and cur_epoch and row_epoch != cur_epoch):
            return True
    # Unknown holder (legacy row, or a process on another host): honour it inside the grace window
    # instead of silently handing the same repository to a second tab.
    return age < _LOCK_ORPHAN_GRACE_S



def workspace_lock_get(
    project_root: str | os.PathLike[str],
    *,
    base_db_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:
    """Return the current lock row for a repository path, or ``None`` (never creates a file)."""
    key = workspace_repo_key(project_root)
    if not key:
        return None
    lpath = lineage_db_path(_catalog_base(base_db_path=base_db_path))
    if not lpath.is_file():
        return None
    conn: sqlite3.Connection | None = None
    try:
        conn = _open_lineage_conn(lpath, readonly=True)
        row = conn.execute("SELECT * FROM workspace_locks WHERE project_root_realpath=?", (key,)).fetchone()
        return _lock_holder(row, _b._now()) if row is not None else None
    except sqlite3.Error:
        return None
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def workspace_lock_probe(
    project_root: str | os.PathLike[str],
    *,
    base_db_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Read-only collision probe: ``{"held": bool, "live": bool, "holder": {...}|None}``."""
    key = workspace_repo_key(project_root)
    if not key:
        return {"held": False, "live": False, "holder": None, "project_root_realpath": ""}
    lpath = lineage_db_path(_catalog_base(base_db_path=base_db_path))
    if not lpath.is_file():
        return {"held": False, "live": False, "holder": None, "project_root_realpath": key}
    conn: sqlite3.Connection | None = None
    now = _b._now()
    try:
        conn = _open_lineage_conn(lpath, readonly=True)
        row = conn.execute("SELECT * FROM workspace_locks WHERE project_root_realpath=?", (key,)).fetchone()
        if row is None:
            return {"held": False, "live": False, "holder": None, "project_root_realpath": key}
        live_ids, closed_ids = _root_states(conn)
        return {
            "held": True,
            "live": _lock_is_live(row, live_ids, now, closed_ids),
            "holder": _lock_holder(row, now),
            "project_root_realpath": key,
        }
    except sqlite3.Error:
        return {"held": False, "live": False, "holder": None, "project_root_realpath": key}
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def workspace_lock_acquire(
    project_root: str | os.PathLike[str],
    root_swarm_id: str,
    owner_session: str,
    *,
    base_db_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Take the repository lock for a root swarm, or return the typed collision choice.

    Returns ``{"ok": True, "acquired": True, ...}`` when this root now holds the repository, and
    ``{"ok": False, "acquired": False, "collision": {...}, "choices": [...]}`` when another *live*
    root in another session holds it. A lock whose root is no longer ``open`` is reclaimed.
    """
    key = workspace_repo_key(project_root)
    rid = str(root_swarm_id or "").strip()
    own = str(owner_session or "").strip()
    if not key:
        return {"ok": True, "acquired": False, "reason": "no_project_root"}
    if not rid or not own:
        return {"ok": True, "acquired": False, "reason": "no_root_swarm"}
    lpath = lineage_db_path(_catalog_base(base_db_path=base_db_path))
    now = _b._now()
    with _lineage_write(lpath) as conn:
        ensure_lineage_v2(conn)
        row = conn.execute("SELECT * FROM workspace_locks WHERE project_root_realpath=?", (key,)).fetchone()
        live_ids, closed_ids = _root_states(conn)
        if row is not None and _lock_is_live(row, live_ids, now, closed_ids):
            holder = _lock_holder(row, now)
            if holder["root_swarm_id"] == rid or holder["owner_session"] == own:
                conn.execute(
                    "UPDATE workspace_locks SET active_root_swarm_id=?, owner_session=?, acquired_ts=?,"
                    " state='open', owner_pid=?, boot_epoch_id=?"
                    " WHERE project_root_realpath=?",
                    (rid, own, now, _current_pid(), _boot_epoch(), key),
                )
                return {"ok": True, "acquired": True, "adopted": True, "holder": holder}
            return {
                "ok": False,
                "acquired": False,
                "collision": True,
                "error_code": "repo_collision",
                "holder": holder,
                "choices": [dict(c) for c in REPO_COLLISION_CHOICES],
            }
        reclaimed = row is not None
        conn.execute(
            "INSERT INTO workspace_locks(project_root_realpath, active_root_swarm_id, owner_session,"
            " acquired_ts, state, owner_pid, boot_epoch_id)"
            " VALUES(?, ?, ?, ?, 'open', ?, ?) ON CONFLICT(project_root_realpath) DO UPDATE SET"
            " active_root_swarm_id=excluded.active_root_swarm_id, owner_session=excluded.owner_session,"
            " acquired_ts=excluded.acquired_ts, state='open', owner_pid=excluded.owner_pid,"
            " boot_epoch_id=excluded.boot_epoch_id",
            (key, rid, own, now, _current_pid(), _boot_epoch()),
        )
        return {
            "ok": True,
            "acquired": True,
            "reclaimed": reclaimed,
            "holder": {"root_swarm_id": rid, "owner_session": own, "project_root_realpath": key, "acquired_ts": now, "age_s": 0},
        }


def workspace_lock_release(
    root_swarm_id: str = "",
    *,
    project_root: str | os.PathLike[str] | None = None,
    owner_session: str = "",
    base_db_path: str | os.PathLike[str] | None = None,
) -> int:
    """Release the repository lock held by ``root_swarm_id`` (or by path/owner); 0 when unheld."""
    rid = str(root_swarm_id or "").strip()
    key = workspace_repo_key(project_root)
    own = str(owner_session or "").strip()
    if not (rid or key or own):
        return 0
    lpath = lineage_db_path(_catalog_base(base_db_path=base_db_path))
    if not lpath.is_file():
        return 0
    clauses: list[str] = []
    params: list[Any] = []
    if rid:
        clauses.append("active_root_swarm_id=?")
        params.append(rid)
    if key:
        clauses.append("project_root_realpath=?")
        params.append(key)
    if own and not (rid or key):
        clauses.append("owner_session=?")
        params.append(own)
    sql = "DELETE FROM workspace_locks WHERE " + " OR ".join(clauses)
    with _lineage_write(lpath) as conn:
        cur = conn.execute(sql, tuple(params))
        return int(cur.rowcount or 0)


def workspace_lock_sweep(*, base_db_path: str | os.PathLike[str] | None = None) -> int:
    """Drop locks whose root swarm is no longer open (crash cleanup); returns rows removed."""
    lpath = lineage_db_path(_catalog_base(base_db_path=base_db_path))
    if not lpath.is_file():
        return 0
    now = _b._now()
    with _lineage_write(lpath) as conn:
        live_ids, closed_ids = _root_states(conn)
        rows = conn.execute("SELECT * FROM workspace_locks").fetchall()
        drop = [str(r["project_root_realpath"]) for r in rows if not _lock_is_live(r, live_ids, now, closed_ids)]
        for key in drop:
            conn.execute("DELETE FROM workspace_locks WHERE project_root_realpath=?", (key,))
        return len(drop)


def lineage_session_role(
    session_id: str,
    *,
    session_key: str = "",
    base_db_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Classify a caller from lineage routing: ``owner`` (Primary) / ``worker`` / ``unknown``.

    A session that owns a root swarm (``root_owner_session == session``), or that matches the
    partition's root-scope ``owner_session``, or that matches the stable ``owner_route_key`` of that
    root is the Primary. Any other routed member (child, coordinator, leaf) is a ``worker`` and is
    fenced out of the owner-only history surface. No routing rows at all ⇒ ``unknown`` — a fresh
    Primary session with nothing archived yet.
    """
    sid = str(session_id or "").strip()
    out: dict[str, Any] = {
        "session_id": sid,
        "role": "unknown",
        "root_owner_session": "",
        "root_swarm_id": "",
        "db_relpath": "",
        "db_path": None,
    }
    if not sid:
        return out
    lpath = lineage_db_path(_catalog_base(base_db_path=base_db_path))
    if not lpath.is_file():
        return out
    conn: sqlite3.Connection | None = None
    try:
        conn = _open_lineage_conn(lpath, readonly=True)
        row = conn.execute(
            "SELECT root_owner_session, root_swarm_id, db_relpath FROM session_routes"
            " WHERE session_id=? OR (tip_session_id!='' AND tip_session_id=?)"
            " ORDER BY updated_ts DESC LIMIT 1",
            (sid, sid),
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT root_owner_session, root_swarm_id, db_relpath FROM active_roots"
                " WHERE root_owner_session=? LIMIT 1",
                (sid,),
            ).fetchone()
    except (sqlite3.Error, OSError):
        return out
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()
    if row is None:
        return out
    owner = str(row["root_owner_session"] or "").strip()
    root_id = str(row["root_swarm_id"] or "").strip()
    out.update({"root_owner_session": owner, "root_swarm_id": root_id, "db_relpath": str(row["db_relpath"] or "")})
    with contextlib.suppress(ValueError):
        out["db_path"] = _resolve_lineage_relpath(swarm_bus_root(_catalog_base(base_db_path=base_db_path)), out["db_relpath"])
    if owner and owner == sid:
        out["role"] = "owner"
        return out
    # A compacted Primary keeps its identity on the partition's root scope row.
    db_path = out["db_path"]
    if db_path is not None and Path(db_path).is_file():
        pconn: sqlite3.Connection | None = None
        try:
            pconn = _open_lineage_conn(Path(db_path), readonly=True)
            sc = pconn.execute(
                "SELECT owner_session, loop_spec_json FROM scopes WHERE scope_id=? OR root_swarm_id=?"
                " ORDER BY depth ASC LIMIT 1",
                (root_id, root_id),
            ).fetchone()
            if sc is not None:
                part_owner = str(sc["owner_session"] or "").strip()
                if part_owner and part_owner == sid:
                    out["role"] = "owner"
                    return out
                route_key = ""
                with contextlib.suppress(Exception):
                    lp = json.loads(str(sc["loop_spec_json"] or "{}"))
                    route_key = str(lp.get("owner_route_key") or "").strip() if isinstance(lp, dict) else ""
                if route_key and session_key and route_key == str(session_key).strip():
                    out["role"] = "owner"
                    return out
        except sqlite3.Error:
            pass
        finally:
            if pconn is not None:
                with contextlib.suppress(Exception):
                    pconn.close()
    out["role"] = "worker"
    return out


# --------------------------------------------------------------------------- #
# Wave 28.21A: cross-profile (``hermes -p``) repository mutual exclusion
# --------------------------------------------------------------------------- #
# Two Hermes profiles (e.g. ``-p work`` and ``-p bot``) can point at the same git checkout.
# The per-DB ``workspace_locks`` row only guards one profile's bus, so this layer adds a
# host-wide advisory lock: a metadata lockfile inside the repo's git common dir
# (``.git/hermes-swarm.lock``) plus a mirror under
# ``$TMPDIR/hermes-swarm-locks/<sha256>.lock`` for trees where the git dir is read-only.
# The root config is read through the published ``load_root_config()`` seam (never a profile's
# private home), and the holder identity records the active profile + pid.

CROSS_PROFILE_LOCK_NAME = "hermes-swarm.lock"
CROSS_PROFILE_LOCK_DIRNAME = "hermes-swarm-locks"
_CROSS_PROFILE_LOCK_STALE_S = 60.0
_CROSS_PROFILE_RLOCKS_GUARD = threading.Lock()
_CROSS_PROFILE_RLOCKS: weakref.WeakValueDictionary[str, threading.RLock] = weakref.WeakValueDictionary()
_CROSS_PROFILE_DEPTH: dict[str, int] = {}


class CrossProfileRepoLockError(TimeoutError):
    """Raised when another live profile/process already holds the repository lock."""

    def __init__(self, message: str, *, holder: dict[str, Any] | None = None, paths: dict[str, Any] | None = None):
        super().__init__(message)
        self.holder = holder or {}
        self.paths = paths or {}


def load_root_config() -> dict[str, Any]:
    """Root ``config.yaml`` through the host's published ``load_root_config``; ``{}`` when absent."""
    try:
        from hermes_cli.config_effective import load_root_config as _load  # type: ignore
    except Exception:
        return {}
    try:
        data = _load()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _cross_profile_name(profile: str = "", root_config: dict[str, Any] | None = None) -> str:
    raw = str(profile or "").strip()
    if not raw:
        cfg = root_config if isinstance(root_config, dict) else {}
        raw = str(cfg.get("profile") or "").strip()
    if not raw:
        raw = str(os.environ.get("HERMES_PROFILE") or "").strip()
    return raw or "default"


def _git_common_dir_for_lock(project_root: str | os.PathLike[str]) -> Path | None:
    """Locate the git common dir without spawning git; ``None`` when not inside a repo."""
    start = Path(os.path.realpath(os.path.abspath(str(project_root or "."))))
    for cand in (start, *start.parents):
        dot_git = cand / ".git"
        if dot_git.is_dir():
            return dot_git
        if dot_git.is_file():
            try:
                first = dot_git.read_text(encoding="utf-8", errors="replace").splitlines()[0]
            except Exception:
                return None
            if not first.lower().startswith("gitdir:"):
                return None
            gitdir = Path(first.split(":", 1)[1].strip())
            if not gitdir.is_absolute():
                gitdir = (cand / gitdir).resolve()
            commondir_file = gitdir / "commondir"
            if commondir_file.is_file():
                try:
                    rel = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
                    common = Path(rel)
                    if not common.is_absolute():
                        common = gitdir / common
                    return common.resolve()
                except Exception:
                    return gitdir
            return gitdir
    return None


def cross_profile_lock_paths(project_root: str | os.PathLike[str]) -> dict[str, Any]:
    """Lockfile paths for *project_root*: repo ``.git/hermes-swarm.lock`` + temp mirror."""
    resolved = Path(os.path.realpath(os.path.abspath(str(project_root or "."))))
    common = _git_common_dir_for_lock(resolved)
    key_src = str(common or resolved)
    key = hashlib.sha256(key_src.encode("utf-8", errors="replace")).hexdigest()[:24]
    tmp_root = (
        os.environ.get("TMPDIR")
        or os.environ.get("TEMP")
        or os.environ.get("TMP")
        or tempfile.gettempdir()
        or "/tmp"
    )
    return {
        "key": key,
        "project_root": resolved,
        "git_common_dir": common,
        "git_lock": (common / CROSS_PROFILE_LOCK_NAME) if common is not None else None,
        "temp_lock": Path(tmp_root) / CROSS_PROFILE_LOCK_DIRNAME / f"{key}.lock",
    }


def _read_lock_meta(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _lock_meta_live(meta: dict[str, Any], *, stale_s: float, now: float | None = None) -> bool:
    if not meta:
        return False
    ts_now = time.time() if now is None else float(now)
    try:
        pid = int(meta.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0
    if pid and _pid_alive(pid):
        return True
    try:
        ts = float(meta.get("ts") or 0.0)
    except (TypeError, ValueError):
        ts = 0.0
    return bool(ts and (ts_now - ts) < max(1.0, float(stale_s)) and pid <= 0)


def cross_profile_lock_status(project_root: str | os.PathLike[str]) -> dict[str, Any]:
    """Inspect the repo + temp locks: holder metadata and whether a live holder exists."""
    paths = cross_profile_lock_paths(project_root)
    git_meta = _read_lock_meta(paths.get("git_lock"))
    temp_meta = _read_lock_meta(paths.get("temp_lock"))
    holder = git_meta or temp_meta
    live = _lock_meta_live(git_meta or temp_meta, stale_s=_CROSS_PROFILE_LOCK_STALE_S)
    if not live:
        alt = temp_meta if holder is git_meta else git_meta
        if alt and _lock_meta_live(alt, stale_s=_CROSS_PROFILE_LOCK_STALE_S):
            holder, live = alt, True
    return {
        "held": bool(git_meta or temp_meta),
        "live": bool(live),
        "holder": holder or None,
        "paths": paths,
    }


def _try_create_lock(path: Path, meta: dict[str, Any], *, stale_s: float) -> tuple[bool, dict[str, Any]]:
    """Atomically create *path*; reap dead/stale holders. Returns ``(acquired, holder)``."""
    payload = json.dumps(meta, ensure_ascii=False, sort_keys=True)
    for _attempt in range(3):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                os.write(fd, payload.encode("utf-8"))
            finally:
                os.close(fd)
            return True, meta
        except FileExistsError:
            existing = _read_lock_meta(path)
            if not _lock_meta_live(existing, stale_s=stale_s):
                with contextlib.suppress(OSError):
                    os.unlink(str(path))
                continue
            return False, existing
        except OSError:
            return False, _read_lock_meta(path)
    return False, _read_lock_meta(path)


@contextlib.contextmanager
def cross_profile_repo_lock(
    project_root: str | os.PathLike[str],
    *,
    profile: str = "",
    owner: str = "",
    timeout_s: float = 5.0,
    stale_s: float = _CROSS_PROFILE_LOCK_STALE_S,
    root_config: dict[str, Any] | None = None,
):
    """Advisory cross-profile repo lock (``.git/hermes-swarm.lock`` + temp mirror).

    Yields a status dict. Raises :class:`CrossProfileRepoLockError` when another live
    profile/process holds the repo; re-entrant for the same pid + profile within a process.
    """
    paths = cross_profile_lock_paths(project_root)
    cfg = root_config if isinstance(root_config, dict) else load_root_config()
    prof = _cross_profile_name(profile, cfg)
    pid = _current_pid()
    key = f"{paths['key']}|{prof}"
    with _CROSS_PROFILE_RLOCKS_GUARD:
        rlock = _CROSS_PROFILE_RLOCKS.get(key)
        if rlock is None:
            rlock = threading.RLock()
            _CROSS_PROFILE_RLOCKS[key] = rlock
    deadline = time.monotonic() + max(0.05, float(timeout_s or 0.0))
    if not rlock.acquire(timeout=max(0.05, float(timeout_s or 0.0))):
        status = cross_profile_lock_status(project_root)
        raise CrossProfileRepoLockError(
            f"cross-profile repo lock busy for {paths['project_root']}",
            holder=status.get("holder") or {},
            paths=paths,
        )
    try:
        if _CROSS_PROFILE_DEPTH.get(key, 0) > 0:
            _CROSS_PROFILE_DEPTH[key] += 1
            try:
                yield {"acquired": True, "reentrant": True, "profile": prof, "holder": {"pid": pid, "profile": prof}, "paths": paths}
            finally:
                _CROSS_PROFILE_DEPTH[key] -= 1
            return
        meta = {
            "pid": pid,
            "profile": prof,
            "owner": str(owner or ""),
            "ts": time.time(),
            "project_root": str(paths["project_root"]),
            "config_profile": _cross_profile_name("", cfg),
        }
        targets = [p for p in (paths.get("git_lock"), paths.get("temp_lock")) if p is not None]
        acquired_paths: list[Path] = []
        holder: dict[str, Any] | None = None
        _CROSS_PROFILE_DEPTH[key] = 1
        try:
            for target in targets:
                while True:
                    ok, existing = _try_create_lock(target, meta, stale_s=stale_s)
                    if ok:
                        acquired_paths.append(target)
                        break
                    holder = existing
                    if time.monotonic() >= deadline:
                        same_profile = str(existing.get("profile") or "") == prof
                        raise CrossProfileRepoLockError(
                            (
                                f"repository {paths['project_root']} is locked by profile "
                                f"{existing.get('profile') or 'unknown'} (pid {existing.get('pid') or '?'})"
                            ),
                            holder=existing,
                            paths={**paths, "same_profile": same_profile},
                        )
                    time.sleep(0.05)
            yield {
                "acquired": True,
                "reentrant": False,
                "profile": prof,
                "holder": meta,
                "paths": paths,
            }
        finally:
            for target in reversed(acquired_paths):
                with contextlib.suppress(OSError):
                    if _read_lock_meta(target).get("pid") == pid:
                        os.unlink(str(target))
            _CROSS_PROFILE_DEPTH.pop(key, None)
    finally:
        with contextlib.suppress(Exception):
            rlock.release()

