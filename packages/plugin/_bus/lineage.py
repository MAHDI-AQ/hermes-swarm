"""Swarm bus submodule: lineage."""
from __future__ import annotations

import hashlib, json, os, re, sqlite3, threading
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

def swarm_bus_root(base_db_path: str | os.PathLike[str] | None = None) -> Path:
    """Return canonical plugin-data/swarm-bus directory given base DB path, partition DB path, dir path, or None."""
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

def _partition_sync_close(conn: sqlite3.Connection, scope_id: str, root_swarm_id: str, root_owner: str) -> None:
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
