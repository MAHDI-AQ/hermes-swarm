"""Swarm bus v7.0 storage: thread-local SQLite WAL pool, scopes, steps, gates, claims, and inbox."""
from __future__ import annotations

import hashlib, importlib.util, json, os, re, sqlite3, subprocess, threading, time, uuid
from pathlib import Path
from typing import Any

try:
    from . import store_schema as _schema
except ImportError:
    _sp = Path(__file__).resolve().parent / "store_schema.py"
    _spec = importlib.util.spec_from_file_location("hermes_swarm_store_schema", _sp)
    assert _spec is not None and _spec.loader is not None
    _schema = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_schema)

version = VERSION = "7.0.0"
SCHEMA_V7, migrate_v6_to_v7, normalize_claim_item = _schema.SCHEMA_V7, _schema.migrate_v6_to_v7, _schema.normalize_claim_item
ROLE_PRIMARY, ROLE_COORDINATOR, ROLE_SPECIALIST, ROLE_LEAF, ROLE_ENGINEER = "primary", "coordinator", "specialist", "leaf", "engineer"
ROLES = (ROLE_PRIMARY, ROLE_COORDINATOR, ROLE_SPECIALIST, ROLE_LEAF, ROLE_ENGINEER)
_ROLE_MAP = {
    "primary": ROLE_PRIMARY, "parent": ROLE_PRIMARY, "coordinator": ROLE_COORDINATOR, "lead": ROLE_COORDINATOR,
    "orchestrator": ROLE_COORDINATOR, "sub-coordinator": ROLE_COORDINATOR, "supervisor": ROLE_COORDINATOR,
    "cto": ROLE_COORDINATOR, "manager": ROLE_COORDINATOR, "specialist": ROLE_SPECIALIST,
    "briefer": ROLE_LEAF, "researcher": ROLE_LEAF, "architect": ROLE_LEAF, "strategist": ROLE_LEAF, "analyst": ROLE_LEAF,
    "planner": ROLE_LEAF, "scout": ROLE_LEAF, "explorer": ROLE_LEAF, "librarian": ROLE_LEAF, "reader": ROLE_LEAF,
    "coder": ROLE_LEAF, "documenter": ROLE_LEAF, "verifier": ROLE_LEAF, "refinery": ROLE_LEAF, "leaf": ROLE_LEAF,
    "worker": ROLE_LEAF, "helper": ROLE_LEAF, "engineer": ROLE_LEAF, "developer": ROLE_LEAF, "builder": ROLE_LEAF,
    "implementer": ROLE_LEAF, "writer": ROLE_LEAF, "docs": ROLE_LEAF, "technical-writer": ROLE_LEAF, "tester": ROLE_LEAF,
    "reviewer": ROLE_LEAF, "auditor": ROLE_LEAF, "judge": ROLE_LEAF, "qa": ROLE_LEAF, "integrator": ROLE_LEAF, "merger": ROLE_LEAF,
}
ROLE_ALIASES = _ROLE_MAP
STATE_ACTIVE, STATE_IDLE, STATE_SLEEPING, STATE_RETIRED = "active", "idle", "sleeping", "retired"
STATES = (STATE_ACTIVE, STATE_IDLE, STATE_SLEEPING, STATE_RETIRED)
LIVE_STATES = frozenset({STATE_ACTIVE, STATE_IDLE, STATE_SLEEPING})
STEP_OPEN, STEP_STATES = ("pending", "active", "waiting"), ("pending", "active", "waiting", "done", "failed", "skipped")
DONE_STATUSES = frozenset({"done", "completed", "complete", "ok", "success", "passed"})
FAILED_STATUSES = frozenset({"failed", "error", "errored", "timeout", "timed_out", "cancelled", "canceled", "killed", "interrupted"})
MESSAGE_KINDS = ("info", "need_decision", "verdict", "steer")
ARTIFACT_TYPES = frozenset({"context_pack", "hypothesis", "delta", "verdict", "evidence", "scope_digest"})
DEFAULT_CHANNEL, CURSOR_ALL, OWNER, CHANNEL_RE = "main", "*", "owner", re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
JOURNAL_SIZE_LIMIT, MAX_BODY, MAX_CLAIM_TTL, DEFAULT_CLAIM_TTL, RETAIN_MESSAGES = 8 * 1024 * 1024, 2000, 3600, 600, 500
MAX_ARTIFACT_BODY, SCOPE_DIGEST_MAX_CHARS, PREVIEW_BODY_CHARS = 8000, 600, 240
DEPTH_LIMIT, CHILDREN_MAX, WORKERS_MAX, LIMITS_SOURCE = 4, 6, 5, "fallback"
SWARM_MAX_MEMBERS, MEMBER_CAP_FLOOR, MEMBER_CAP_CEILING = 8, 2, 24
CLAIM_ENFORCEMENT, CLAIM_MODES, _RETENTION_DAYS = "warn", ("off", "warn", "refuse"), None
_POOL, _INIT_LOCK, _INITIALIZED, _INIT_ATTEMPTS = threading.local(), threading.Lock(), set(), 6
_GIT_SHA_TTL, _GIT_SHA_LOCK, _GIT_SHA_CACHE = 2.0, threading.Lock(), {}

def _now() -> float:
    return time.time()


def db_path() -> str:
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


def _pool_map() -> dict[str, sqlite3.Connection]:
    conns = getattr(_POOL, "conns", None)
    if conns is None:
        conns = {}
        _POOL.conns = conns
    return conns

def _pool_key(path: str) -> str:
    if path.startswith("file:"):
        return path
    try:
        return str(Path(path).resolve())
    except Exception:
        return path

def _configure_conn(conn: sqlite3.Connection, *, readonly: bool = False) -> None:
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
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
            conn.execute("PRAGMA journal_mode=WAL")
            migrate_v6_to_v7(conn)
            return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                raise
            last = exc
            time.sleep(0.02 * (attempt + 1))
    raise last if last else sqlite3.OperationalError("bus initialization failed")

def connect(path: str | None = None, *, read_only: bool = False, pooled: bool = True) -> sqlite3.Connection:
    """Open or return thread-local pooled SQLite connection (bypasses :memory:, read_only, or pooled=False)."""
    target = path if path is not None else db_path()
    is_uri = target.startswith("file:")
    if read_only or (is_uri and "mode=ro" in target):
        ro_target = target if (is_uri and "mode=ro" in target) else ((target + ("&mode=ro" if "?" in target else "?mode=ro")) if is_uri else f"file:{Path(target).as_posix()}?mode=ro")
        conn = sqlite3.connect(ro_target, check_same_thread=False, timeout=10.0, uri=True)
        _configure_conn(conn, readonly=True)
        return conn
    if not target or target in (":memory:", "file::memory:") or ":memory:" in target:
        conn = sqlite3.connect(target, check_same_thread=False, timeout=10.0, uri=is_uri)
        _configure_conn(conn)
        migrate_v6_to_v7(conn)
        return conn
    key, pool = _pool_key(target), _pool_map()
    if pooled and (cached := pool.get(key)) is not None:
        try:
            cached.execute("SELECT 1 FROM scopes LIMIT 1").fetchone()
            return cached
        except (sqlite3.ProgrammingError, sqlite3.OperationalError):
            pool.pop(key, None)
            try:
                cached.close()
            except Exception:
                pass
    if not is_uri:
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, check_same_thread=False, timeout=10.0, uri=is_uri)
    _configure_conn(conn)
    if key not in _INITIALIZED:
        with _INIT_LOCK:
            if key not in _INITIALIZED:
                _initialize_db(conn)
                _INITIALIZED.add(key)
    else:
        try:
            if (conn.execute("SELECT 1 FROM scopes LIMIT 1").fetchone() is None
                or int(conn.execute("PRAGMA user_version").fetchone()[0]) != _schema.SCHEMA_VERSION
                or conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='swarms'").fetchone() is not None):
                raise sqlite3.OperationalError("re-migrate needed")
        except sqlite3.OperationalError:
            with _INIT_LOCK:
                _initialize_db(conn)
                _INITIALIZED.add(key)
    if pooled:
        pool[key] = conn
    return conn

def close_pooled(path: str | None = None) -> None:
    """Close thread-local pooled connection(s)."""
    pool = _pool_map()
    for key in (list(pool.keys()) if path is None else [_pool_key(path)]):
        conn = pool.pop(key, None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

def _run_immediate(conn: sqlite3.Connection, fn: Any, attempts: int = 8) -> Any:
    _schema._begin_immediate(conn, attempts=attempts)
    try:
        res = fn()
        conn.commit()
        return res
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise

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

def kind_of_member(role: str, stored: str | None = None) -> str:
    return role_kind(stored or "") or role_kind(role) or ROLE_SPECIALIST

def normalise_channel(raw: Any) -> str:
    text = str(raw or "").strip().lower().lstrip("#")
    return text if CHANNEL_RE.match(text) else DEFAULT_CHANNEL

def set_member_cap(value: Any) -> int:
    global SWARM_MAX_MEMBERS
    try:
        SWARM_MAX_MEMBERS = max(MEMBER_CAP_FLOOR, min(MEMBER_CAP_CEILING, int(value)))
    except (TypeError, ValueError):
        pass
    return SWARM_MAX_MEMBERS

def set_limits(children_max: int | None = None, spawn_depth: int | None = None, workers_max: int | None = None, source: str = "config") -> dict[str, Any]:
    global CHILDREN_MAX, WORKERS_MAX, DEPTH_LIMIT, LIMITS_SOURCE
    CHILDREN_MAX = max(1, int(children_max)) if children_max and int(children_max) > 0 else 6
    WORKERS_MAX = max(0, int(workers_max)) if (workers_max and int(workers_max) > 0) else max(0, CHILDREN_MAX - 1)
    DEPTH_LIMIT = max(1, int(spawn_depth)) if spawn_depth and int(spawn_depth) > 0 else 4
    LIMITS_SOURCE = source or "config"
    return limits()

def limits() -> dict[str, Any]:
    return {"children_max": CHILDREN_MAX, "workers_max": WORKERS_MAX, "spawn_depth": DEPTH_LIMIT, "source": LIMITS_SOURCE}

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

def scope_tree(conn: sqlite3.Connection, root_swarm_id: str) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM scopes WHERE root_swarm_id=? ORDER BY depth ASC, created_ts ASC", (root_swarm_id,)).fetchall()]

def scope_open(conn: sqlite3.Connection, *, root_swarm_id: str, parent_scope_id: str | None = None,
               parent_step_id: int | None = None, owner_session: str = "", tier: str = "B",
               vision_anchor: Any = None, plan_json: Any = None, loop_spec: Any = None,
               max_members: int = 0, scope_id: str = "", scope_path: str = "") -> dict[str, Any]:
    root_id = (root_swarm_id or scope_id or "").strip()
    if not root_id:
        raise ValueError("root_swarm_id is required")
    parent_id = (parent_scope_id or "").strip() or None
    if parent_id:
        parent = scope_get(conn, parent_id)
        if parent is None:
            raise ValueError(f"parent scope {parent_id!r} does not exist")
        sid = (scope_id or "").strip() or f"{root_id}:{uuid.uuid4().hex[:8]}"
        depth, spath = int(parent["depth"] or 0) + 1, scope_path or f"{str(parent['scope_path']).rstrip('/')}/{sid}"
    else:
        sid, depth, spath = (scope_id or "").strip() or root_id, 0, scope_path or "/"
    conn.execute(
        "INSERT OR IGNORE INTO scopes(scope_id, root_swarm_id, parent_scope_id, parent_step_id, scope_path, depth, owner_session,"
        " tier, vision_anchor_json, plan_json, loop_spec_json, max_members, state, created_ts) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)",
        (sid, root_id, parent_id, int(parent_step_id) if parent_step_id is not None else None, spath, depth,
         (owner_session or "").strip(), (tier or "B").strip().upper()[:4], _to_json(vision_anchor, "{}"),
         _to_json(plan_json, "{}"), _to_json(loop_spec, "{}"), max(0, int(max_members or 0)), _now()),
    )
    if owner_session:
        conn.execute("INSERT OR IGNORE INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, ?, '*', 0)", (sid, owner_session))
    conn.commit()
    out = scope_get(conn, sid)
    assert out is not None
    return out

def scope_of_session(conn: sqlite3.Connection, session_id: str, include_idle: bool = True, *, prefer_owned: bool = False) -> str | None:
    if not session_id:
        return None
    states = tuple(LIVE_STATES) if include_idle else (STATE_ACTIVE,)
    def _owned() -> str | None:
        r = conn.execute("SELECT scope_id FROM scopes WHERE owner_session=? ORDER BY (state='open') DESC, depth DESC, created_ts DESC LIMIT 1", (session_id,)).fetchone()
        return str(r["scope_id"]) if r else None
    def _member() -> str | None:
        r = conn.execute(f"SELECT scope_id FROM roster WHERE child_session=? AND state IN ({','.join('?' * len(states))}) ORDER BY started_ts DESC LIMIT 1", (session_id, *states)).fetchone()
        return str(r["scope_id"]) if r else None
    return (_owned() or _member()) if prefer_owned else (_member() or _owned())

def _compile_scope_digest(scope: dict[str, Any], steps: list[dict[str, Any]], summary: str, verified: bool) -> str:
    done_n, fail_n, skip_n = sum(1 for s in steps if s["status"] == "done"), sum(1 for s in steps if s["status"] == "failed"), sum(1 for s in steps if s["status"] == "skipped")
    head = f"Scope {scope['scope_id']} ({scope.get('tier', 'B')}, {'verified' if verified else 'unverified'}): {done_n}/{len(steps)} done"
    head += (f", {fail_n} failed" if fail_n else "") + (f", {skip_n} skipped" if skip_n else "")
    parts = [head] + ([summary.strip()] if summary.strip() else [])
    for s in steps:
        if len("\n".join(parts)) >= SCOPE_DIGEST_MAX_CHARS:
            break
        parts.append(f"- {s.get('name') or s['step_id']} [{s['status']}]")
    text = "\n".join(parts)
    return text if len(text) <= SCOPE_DIGEST_MAX_CHARS else (text[: SCOPE_DIGEST_MAX_CHARS - 3].rstrip() + "...")

def scope_close(conn: sqlite3.Connection, scope_id: str, closed_by: str, *, summary: str = "", force: bool = False) -> dict[str, Any]:
    """Evaluate gate_eval on all steps BEFORE committing closed_ts; compile <=600-char ScopeDigest into parent."""
    scope = scope_get(conn, scope_id)
    if scope is None:
        raise ValueError(f"no such scope {scope_id!r}")
    if scope["closed_ts"] or scope.get("state") == "closed":
        return {"ok": True, "closed": True, "already": True, "scope_id": scope_id,
                "closed_ts": float(scope["closed_ts"] or 0.0), "closed_by": scope["closed_by"] or "", "summary": scope["summary"] or ""}
    steps = step_list(conn, scope_id)
    open_steps, unverified = [], []
    for st in steps:
        status = st["status"] or "pending"
        if status == "skipped":
            continue
        ev = gate_eval(conn, scope_id, int(st["step_id"]))
        if status in STEP_OPEN or status == "failed":
            open_steps.append({"step_id": int(st["step_id"]), "name": st["name"], "status": status, "gate_ok": ev["ok"], "reason": ev.get("reason", "")})
        elif status == "done" and not ev["ok"]:
            unverified.append({"step_id": int(st["step_id"]), "name": st["name"], "reason": ev.get("reason", "")})
    if not force and (open_steps or unverified):
        return {"ok": False, "closed": False, "scope_id": scope_id, "open": open_steps, "unverified": unverified,
                "error": "scope has non-terminal or unverified steps"}
    verified = not open_steps and not unverified
    digest = _compile_scope_digest(scope, steps, summary or scope.get("summary") or "", verified)
    final_summary, now = (summary or "").strip() or digest, _now()
    conn.execute("UPDATE scopes SET state='closed', closed_ts=?, closed_by=?, summary=? WHERE scope_id=?", (now, closed_by or "", final_summary, scope_id))
    conn.execute("DELETE FROM claims WHERE scope_id = ?", (scope_id,))
    parent_scope_id, digest_id = scope.get("parent_scope_id"), 0
    if parent_scope_id:
        art = artifact_add(conn, parent_scope_id, closed_by or scope.get("owner_session") or "scope", f"scope_digest:{scope_id}",
                           type_value="scope_digest", body=digest, meta={"child_scope_id": scope_id, "verified": verified, "forced": bool(force)},
                           step_id=int(scope.get("parent_step_id") or 0), attempt=1)
        digest_id = int(art["id"])
    else:
        conn.commit()
    return {"ok": True, "closed": True, "already": False, "scope_id": scope_id, "closed_ts": now,
            "closed_by": closed_by or "", "summary": final_summary, "digest": digest,
            "digest_id": digest_id, "parent_scope_id": parent_scope_id, "verified": verified}

def scope_claim_refinery(conn: sqlite3.Connection, scope_id: str, *, work_packet: Any = None,
                         depends_on: list[int] | None = None, require_multi_mutator: bool = True) -> int | None:
    """Atomically claim and create the single refinery-integrate step under BEGIN IMMEDIATE."""
    def _op() -> int | None:
        scope = scope_get(conn, scope_id)
        if scope is None or scope.get("state") != "open":
            return None
        steps = step_list(conn, scope_id)
        if (any(s["status"] in ("pending", "active", "waiting", "failed") for s in steps)
            or any(str(s.get("role_profile") or "").lower() == "refinery" for s in steps)
            or any(not gate_eval(conn, scope_id, int(s["step_id"]))["ok"] for s in steps)):
            return None
        mut_cnt = int(conn.execute(
            "SELECT COUNT(DISTINCT a.step_id) AS n FROM artifacts a JOIN steps s ON a.scope_id=s.scope_id AND a.step_id=s.step_id"
            " WHERE a.scope_id=? AND a.type='delta' AND lower(s.role_profile) IN ('coder','documenter')", (scope_id,)).fetchone()["n"])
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
    """Atomically flip an eligible scope from 'open' to 'closing' to prevent double-digest/double-wake."""
    def _op() -> bool:
        scope = scope_get(conn, scope_id)
        if scope is None or scope.get("state") != "open" or scope.get("closed_ts"):
            return False
        steps = step_list(conn, scope_id)
        if any(s["status"] in ("pending", "active", "waiting", "failed") for s in steps) or any(
                s["status"] != "skipped" and not gate_eval(conn, scope_id, int(s["step_id"]))["ok"] for s in steps):
            return False
        return conn.execute("UPDATE scopes SET state='closing' WHERE scope_id=? AND state='open'", (scope_id,)).rowcount == 1
    return bool(_run_immediate(conn, _op))


# ── Steps ────────────────────────────────────────────────────────────────────
def step_create(conn: sqlite3.Connection, scope_id: str, name: str = "", *, role_profile: str = "coder",
                kind: str = "lane", max_attempts: int = 2, depends_on: list[int] | None = None, work_packet: Any = None,
                requires_verdict: bool | int = 0, evidence_cmd: str = "", git_base_sha: str = "", lane_key: str | None = None) -> int:
    if scope_get(conn, scope_id) is None:
        raise ValueError(f"no such scope {scope_id!r}")
    cur = conn.execute(
        "INSERT INTO steps(scope_id, name, role_profile, kind, status, attempt, max_attempts, depends_on_json,"
        " work_packet_json, requires_verdict, evidence_cmd, git_base_sha, lane_key) VALUES(?, ?, ?, ?, 'pending', 1, ?, ?, ?, ?, ?, ?, ?)",
        (scope_id, (name or "").strip()[:80], (role_profile or "coder").strip().lower(), (kind or "lane").strip().lower(),
         max(1, int(max_attempts or 2)), json.dumps([int(x) for x in (depends_on or [])]), _to_json(work_packet, "{}"),
         1 if requires_verdict else 0, (evidence_cmd or "").strip(), (git_base_sha or "").strip(), lane_key),
    )
    conn.commit()
    return int(cur.lastrowid or 0)

def step_get(conn: sqlite3.Connection, scope_id: str, step_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM steps WHERE scope_id=? AND step_id=?", (scope_id, int(step_id))).fetchone()
    return dict(row) if row else None

def step_list(conn: sqlite3.Connection, scope_id: str, *, status: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM steps WHERE scope_id=?" + (" AND status=?" if status else "") + " ORDER BY step_id ASC"
    return [dict(r) for r in conn.execute(sql, [scope_id, status] if status else [scope_id]).fetchall()]

def step_for_session(conn: sqlite3.Connection, scope_id: str, child_session: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM steps WHERE scope_id=? AND child_session=? ORDER BY step_id DESC LIMIT 1", (scope_id, child_session)).fetchone()
    return dict(row) if row else None

def _deps_satisfied(row: sqlite3.Row | dict[str, Any], smap: dict[int, str]) -> bool:
    try:
        deps = json.loads(row["depends_on_json"] or "[]")
    except Exception:
        deps = []
    return all(smap.get(int(d)) in ("done", "skipped") for d in deps)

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

def step_mark_done(conn: sqlite3.Connection, scope_id: str, step_id: int, status: str = "done") -> dict[str, Any] | None:
    """Mark a non-coder step (e.g., verifier) terminal without creating a delta artifact."""
    st = (status or "done").strip().lower()
    if st not in ("done", "failed", "skipped"):
        raise ValueError(f"invalid terminal status {status!r}")
    conn.execute("UPDATE steps SET status=?, ended_ts=? WHERE scope_id=? AND step_id=?", (st, _now(), scope_id, int(step_id)))
    conn.commit()
    return step_get(conn, scope_id, int(step_id))

def step_mark_failed_if_active(conn: sqlite3.Connection, scope_id: str, step_id: int, reason: str = "") -> bool:
    """Atomically flip an active step to 'failed' (e.g. premature exit without hive_submit)."""
    def _op() -> bool:
        step = step_get(conn, scope_id, step_id)
        if step is None or step.get("status") != "active":
            return False
        pkt = _parse_meta(step.get("work_packet_json"))
        if reason:
            pkt["last_failure"] = reason[:500]
        return conn.execute("UPDATE steps SET status='failed', ended_ts=?, work_packet_json=? WHERE scope_id=? AND step_id=? AND status='active'",
                            (_now(), json.dumps(pkt, ensure_ascii=False), scope_id, int(step_id))).rowcount == 1
    return bool(_run_immediate(conn, _op))

def step_submit(conn: sqlite3.Connection, scope_id: str, step_id: int, producer_session: str, status: str,
                summary: str = "", files_changed: list[str] | None = None, evidence_refs: list[str] | None = None, git_tree_sha: str = "") -> dict[str, Any]:
    step = step_get(conn, scope_id, step_id)
    if step is None:
        raise ValueError(f"no step {step_id} in scope {scope_id!r}")
    raw = (status or "done").strip().lower()
    norm = "done" if raw in DONE_STATUSES else ("failed" if raw in FAILED_STATUSES else (raw if raw in ("waiting", "skipped") else ""))
    if not norm:
        raise ValueError(f"invalid submit status {status!r}")
    attempt = int(step["attempt"] or 1)
    is_briefer = str(step.get("role_profile") or "").lower() in ("briefer", "librarian") and norm == "done"
    art = artifact_add(conn, scope_id, producer_session, f"brief:{step.get('name') or step_id}" if is_briefer else "submit",
                       type_value="context_pack" if is_briefer else "delta", body=(summary or "")[:MAX_ARTIFACT_BODY],
                       meta={"status": norm, "files_changed": list(files_changed or []), "evidence_refs": list(evidence_refs or [])},
                       step_id=int(step_id), attempt=attempt, git_tree_sha=git_tree_sha or "")
    final_status = "waiting" if (norm == "done" and int(step["requires_verdict"] or 0) and not _has_valid_verdict(conn, scope_id, step, attempt)) else norm
    if final_status in ("done", "failed", "skipped"):
        conn.execute("UPDATE steps SET status=?, ended_ts=? WHERE scope_id=? AND step_id=?", (final_status, _now(), scope_id, int(step_id)))
    else:
        conn.execute("UPDATE steps SET status=? WHERE scope_id=? AND step_id=?", (final_status, scope_id, int(step_id)))
    conn.commit()
    if summary.strip():
        try:
            post_msg(conn, scope_id, producer_session, step.get("name") or producer_session[-8:], "info", f"step #{step_id} ({final_status}): {summary.strip()}"[:MAX_BODY])
        except Exception:
            pass
    return {"ok": True, "scope_id": scope_id, "step_id": int(step_id), "attempt": attempt,
            "status": final_status, "artifact_id": int(art["id"]), "gate": gate_eval(conn, scope_id, int(step_id))}

def step_retry_or_freeze(conn: sqlite3.Connection, scope_id: str, step_id: int, reason: str = "") -> dict[str, Any]:
    """Retry if attempt < max_attempts; otherwise 2-Fail Freeze (waiting + escalation)."""
    scope = scope_get(conn, scope_id)
    if scope is None:
        raise ValueError(f"no such scope {scope_id!r}")
    def _op() -> dict[str, Any]:
        step = step_get(conn, scope_id, step_id)
        if step is None:
            raise ValueError(f"no step {step_id} in scope {scope_id!r}")
        attempt, max_att = int(step["attempt"] or 1), int(step["max_attempts"] or 2)
        if attempt < max_att:
            nxt = attempt + 1
            pkt = _parse_meta(step["work_packet_json"])
            if reason:
                pkt["last_failure"] = reason[:500]
            conn.execute("UPDATE steps SET status='pending', attempt=?, child_session=NULL, subagent_id=NULL, started_ts=NULL, ended_ts=NULL, work_packet_json=? WHERE scope_id=? AND step_id=?",
                         (nxt, json.dumps(pkt, ensure_ascii=False), scope_id, int(step_id)))
            return {"ok": True, "action": "retry", "scope_id": scope_id, "step_id": int(step_id), "attempt": nxt, "max_attempts": max_att, "status": "pending", "reason": reason}
        holder = scope.get("owner_session") or OWNER
        if scope.get("parent_scope_id"):
            parent = scope_get(conn, str(scope["parent_scope_id"]))
            if parent and parent.get("owner_session"):
                holder = str(parent["owner_session"])
        now = _now()
        esc = {"state": "open", "holder": holder, "asked_by": step.get("child_session") or scope.get("owner_session") or "",
               "question": f"Step {step.get('name') or step_id} frozen after {attempt}/{max_att} attempts: {reason}", "tried": reason[:1000], "created_ts": now, "updated_ts": now}
        conn.execute("UPDATE steps SET status='waiting', escalation_json=? WHERE scope_id=? AND step_id=?", (json.dumps(esc, ensure_ascii=False), scope_id, int(step_id)))
        return {"ok": True, "action": "freeze", "scope_id": scope_id, "step_id": int(step_id), "attempt": attempt, "max_attempts": max_att, "status": "waiting", "holder": holder, "reason": reason, "escalated": True}
    res = _run_immediate(conn, _op)
    if res.get("action") == "freeze":
        try:
            post_msg(conn, scope_id, scope.get("owner_session") or "system", "loop-driver", "need_decision",
                     f"Step #{step_id} frozen ({res['attempt']}/{res['max_attempts']}): {reason}"[:MAX_BODY], to_session=res["holder"] if res["holder"] != OWNER else None)
        except Exception:
            pass
    return res

# ── Evidence, Verdicts & Gates ───────────────────────────────────────────────
def evidence_record(conn: sqlite3.Connection, scope_id: str, step_id: int, attempt: int,
                    session_id: str, command: str, returncode: int, git_tree_sha: str = "") -> dict[str, Any]:
    slug = "evidence:" + hashlib.sha1((command or "").encode("utf-8")).hexdigest()[:8]
    return artifact_add(conn, scope_id, session_id, slug, type_value="evidence", body=f"$ {command}\nexit={int(returncode)}"[:MAX_ARTIFACT_BODY],
                        meta={"command": command, "returncode": int(returncode), "valid": True},
                        step_id=int(step_id), attempt=max(1, int(attempt or 1)), git_tree_sha=(git_tree_sha or "").strip())

def evidence_invalidate(conn: sqlite3.Connection, scope_id: str, step_id: int, attempt: int,
                        new_tree_sha: str = "", *, force: bool = False) -> int:
    """Invalidate prior attempt evidence when files are mutated after a test run."""
    rows = conn.execute("SELECT id, git_tree_sha, meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND attempt=? AND type='evidence'",
                        (scope_id, int(step_id), max(1, int(attempt or 1)))).fetchall()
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
    if count:
        conn.commit()
    return count

def verdict_record(conn: sqlite3.Connection, scope_id: str, step_id: int, attempt: int,
                   judge_session: str, verdict: str, body: str = "", evidence_refs: list[str] | None = None, *, standalone: bool = False) -> dict[str, Any]:
    """Record PASS/FAIL verdict; rejects author (unless standalone verifier), scope owner, or delta producer."""
    word = str(verdict or "").strip().upper()
    if word not in ("PASS", "FAIL") or not judge_session:
        raise ValueError("verdict (PASS|FAIL) and judge_session are required")
    scope, step = scope_get(conn, scope_id), step_get(conn, scope_id, step_id)
    if scope is None or step is None:
        raise ValueError(f"missing scope or step {step_id}")
    is_standalone_verifier = bool(standalone and str(step.get("role_profile") or "").lower() == "verifier")
    if judge_session == (scope.get("owner_session") or "") or (not is_standalone_verifier and judge_session == (step.get("child_session") or "")):
        raise ValueError("judge cannot be step author or scope owner_session")
    if conn.execute("SELECT 1 FROM artifacts WHERE scope_id=? AND producer_session=? AND type='delta' LIMIT 1", (scope_id, judge_session)).fetchone() is not None:
        raise ValueError("judge produced a write delta artifact in this scope")
    att = max(1, int(attempt or step["attempt"] or 1))
    art = artifact_add(conn, scope_id, judge_session, "verdict", type_value="verdict", body=(body or word)[:MAX_ARTIFACT_BODY],
                       meta={"verdict": word, "evidence_refs": list(evidence_refs or [])}, step_id=int(step_id), attempt=att)
    msg_id = post_msg(conn, scope_id, judge_session, judge_session[-8:], "verdict",
                      f"{word}: {(body or '').strip()}"[:MAX_BODY], verdict_of_step=int(step_id), verdict_of_attempt=att)
    if word == "PASS" and step["status"] in ("active", "waiting"):
        conn.execute("UPDATE steps SET status='done', ended_ts=? WHERE scope_id=? AND step_id=?", (_now(), scope_id, int(step_id)))
        conn.commit()
    return {"ok": True, "scope_id": scope_id, "step_id": int(step_id), "attempt": att,
            "verdict": word, "judge_session": judge_session, "artifact_id": int(art["id"]), "message_id": msg_id}


def _has_valid_verdict(conn: sqlite3.Connection, scope_id: str, step: dict[str, Any], attempt: int) -> bool:
    scope = scope_get(conn, scope_id)
    owner, author = (scope.get("owner_session") or "") if scope else "", step.get("child_session") or ""
    for r in conn.execute("SELECT producer_session, meta_json, body FROM artifacts WHERE scope_id=? AND step_id=? AND attempt=? AND type='verdict' ORDER BY id DESC",
                          (scope_id, int(step["step_id"]), attempt)).fetchall():
        if (r["producer_session"] or "") in (author, owner):
            continue
        v = str(_parse_meta(r["meta_json"]).get("verdict") or "").upper()
        if not v and (r["body"] or "").strip().upper().startswith("PASS"):
            v = "PASS"
        return v == "PASS"
    return False

def _norm_cmd(text: Any) -> str:
    return " ".join(re.sub(r"""["'`]""", "", str(text or "")).split())

def gate_eval(conn: sqlite3.Connection, scope_id: str, step_id: int) -> dict[str, Any]:
    """Evaluate step gate strictly scoped to current attempt and git_tree_sha."""
    step = step_get(conn, scope_id, step_id)
    if step is None:
        return {"ok": False, "step_id": int(step_id), "reason": "step not found"}
    attempt = int(step["attempt"] or 1)
    if step["status"] in ("skipped", "failed"):
        return {"ok": step["status"] == "skipped", "step_id": int(step_id), "attempt": attempt, "reason": step["status"]}
    delta = conn.execute("SELECT git_tree_sha FROM artifacts WHERE scope_id=? AND step_id=? AND attempt=? AND type='delta' ORDER BY id DESC LIMIT 1",
                         (scope_id, int(step_id), attempt)).fetchone()
    expected_sha = (delta["git_tree_sha"] if delta else "") or ""
    ev_rows = conn.execute("SELECT git_tree_sha, meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND attempt=? AND type='evidence' ORDER BY id DESC",
                           (scope_id, int(step_id), attempt)).fetchall()
    need_norm, evidence_ok, ev_reason = _norm_cmd((step.get("evidence_cmd") or "").strip()), True, ""
    if need_norm or ev_rows:
        evidence_ok = False
        for r in ev_rows:
            meta = _parse_meta(r["meta_json"])
            if meta.get("valid") is False or int(meta.get("returncode", -1)) != 0:
                continue
            if need_norm and need_norm not in _norm_cmd(meta.get("command") or ""):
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
    return {str(r["role_name"] or "").strip().lower(): str(r["child_session"])
            for r in conn.execute("SELECT role_name, child_session FROM roster WHERE scope_id=? AND state!='retired'", (scope_id,))
            if (r["role_name"] or "").strip()}

def parse_mentions(text: str, names: dict[str, str]) -> tuple[list[str], bool, str]:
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

def post_msg(conn: sqlite3.Connection, scope_id: str, sender_session: str, sender_name: str, kind: str, body: str,
             *, to_session: str | None = None, channel: str = DEFAULT_CHANNEL, verdict_of_step: int = 0, verdict_of_attempt: int = 0) -> int:
    if kind not in MESSAGE_KINDS:
        raise ValueError(f"kind must be one of {', '.join(MESSAGE_KINDS)}")
    body = (body or "").strip()
    if not body or len(body) > MAX_BODY:
        raise ValueError("body is required and must be <= 2000 chars")
    scope = scope_get(conn, scope_id)
    if scope is None:
        raise ValueError(f"no such scope {scope_id!r}")
    chan = normalise_channel(channel)
    named, _b, named_chan = parse_mentions(body, _roster_names(conn, scope_id))
    if named_chan and chan == DEFAULT_CHANNEL:
        chan = normalise_channel(named_chan)
    target = to_session or (named[0] if named else None)
    if target:
        root = scope_get(conn, str(scope["root_swarm_id"]))
        owners = {scope.get("owner_session") or "", (root.get("owner_session") or "") if root else ""}
        if target not in owners and conn.execute("SELECT 1 FROM roster WHERE scope_id=? AND child_session=? AND state!='retired'", (scope_id, target)).fetchone() is None:
            raise ValueError(f"addressee {target!r} is not a live member of scope {scope_id!r}")
    now = _now()
    msg_id = int(conn.execute(
        "INSERT INTO messages(scope_id, sender_session, sender_name, kind, body, to_session, channel, verdict_of_step, verdict_of_attempt, ts)"
        " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (scope_id, sender_session or "", (sender_name or "")[:80], kind, body, target, chan, int(verdict_of_step or 0), int(verdict_of_attempt or 0), now),
    ).lastrowid or 0)
    conn.execute("DELETE FROM messages WHERE scope_id=? AND id NOT IN (SELECT id FROM messages WHERE scope_id=? ORDER BY id DESC LIMIT ?)", (scope_id, scope_id, RETAIN_MESSAGES))
    if sender_session:
        conn.execute("UPDATE roster SET last_seen_ts=? WHERE scope_id=? AND child_session=?", (now, scope_id, sender_session))
    conn.commit()
    return msg_id

def mark_steer_delivered(conn: sqlite3.Connection, scope_id: str, msg_ids: list[int]) -> int:
    if not msg_ids:
        return 0
    cur = conn.execute(f"UPDATE messages SET steer_delivered_ts=COALESCE(steer_delivered_ts, ?) WHERE scope_id=? AND kind='steer' AND id IN ({','.join('?' * len(msg_ids))})",
                       (_now(), scope_id, *[int(x) for x in msg_ids]))
    conn.commit()
    return int(cur.rowcount or 0)

_UNREAD_FILTER = (
    "m.scope_id=? AND m.sender_session!=? AND (m.to_session IS NULL OR m.to_session='' OR m.to_session=?) "
    "AND ((m.kind='steer' AND m.steer_delivered_ts IS NULL) OR (m.kind!='steer' AND m.id > COALESCE(("
    "SELECT MAX(c.last_read) FROM cursors c WHERE c.scope_id=m.scope_id AND c.child_session=? AND (c.channel='*' OR c.channel=m.channel)), 0)))"
)

def head_seq(conn: sqlite3.Connection, scope_id: str) -> int:
    row = conn.execute("SELECT COALESCE(MAX(id), 0) AS n FROM messages WHERE scope_id=?", (scope_id,)).fetchone()
    return int(row["n"]) if row else 0

def inbox_bounded(conn: sqlite3.Connection, scope_id: str, session_id: str, *, since_seq: int = 0,
                  channel: str = DEFAULT_CHANNEL, limit: int = 10, advance: bool = True, preview_chars: int = PREVIEW_BODY_CHARS) -> dict[str, Any]:
    """Bounded inbox read: defaults limit=10, per-channel cursor, steer_delivered_ts isolation."""
    lim = max(1, min(int(limit or 10), 50))
    raw_ch = (channel or "").strip()
    chan = "" if raw_ch in ("", CURSOR_ALL) else normalise_channel(raw_ch)
    sql = "SELECT * FROM messages m WHERE " + _UNREAD_FILTER + (" AND m.id>?" if since_seq and int(since_seq) > 0 else "") + (" AND m.channel=?" if chan else "")
    params: list[Any] = [scope_id, session_id, session_id, session_id] + ([int(since_seq)] if since_seq and int(since_seq) > 0 else []) + ([chan] if chan else [])
    rows = conn.execute(sql + " ORDER BY m.id ASC LIMIT ?", (*params, lim + 1)).fetchall()
    has_more, msgs, steer_ids, max_non_steer = len(rows) > lim, [], [], 0
    for r in rows[:lim]:
        d = dict(r)
        compact = " ".join(str(d.get("body") or "").split())
        d["truncated"] = len(compact) > preview_chars
        d["preview"] = (compact[: max(1, preview_chars - 3)].rstrip() + "...") if d["truncated"] else compact
        msgs.append(d)
        if d["kind"] == "steer":
            steer_ids.append(int(d["id"]))
        else:
            max_non_steer = max(max_non_steer, int(d["id"]))
    if advance and msgs:
        if max_non_steer:
            conn.execute("INSERT INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, ?, ?, ?) ON CONFLICT(scope_id, child_session, channel) DO UPDATE SET last_read=MAX(cursors.last_read, excluded.last_read)",
                         (scope_id, session_id, chan or CURSOR_ALL, max_non_steer))
        if steer_ids:
            conn.execute(f"UPDATE messages SET steer_delivered_ts=COALESCE(steer_delivered_ts, ?) WHERE scope_id=? AND id IN ({','.join('?' * len(steer_ids))})",
                         (_now(), scope_id, *steer_ids))
        conn.commit()
    return {"messages": msgs, "count": len(msgs), "has_more": has_more, "channel": chan or CURSOR_ALL, "head_seq": head_seq(conn, scope_id)}


# ── Claims (Normalized + Prefix Containment + Lease Gen) ──────────────────────
def _paths_overlap(a: str, b: str) -> bool:
    if not a or not b:
        return False
    sep = os.sep
    return a == b or a.startswith(b.rstrip(sep) + sep) or b.startswith(a.rstrip(sep) + sep)

def _sweep_expired_claims(conn: sqlite3.Connection, scope_id: str, now: float) -> int:
    return int(conn.execute("UPDATE claims SET holder_session='', lease_gen=lease_gen+1 WHERE scope_id=? AND expires_ts<=? AND holder_session!=''", (scope_id, now)).rowcount or 0)

def claim_conflicts_prefix(conn: sqlite3.Connection, scope_id: str, session_id: str, paths: list[str]) -> list[dict[str, Any]]:
    """Detect conflicts across normalized paths and directory containment; bumps lease_gen on sweep."""
    wanted = [normalize_claim_item(p) for p in (paths or []) if normalize_claim_item(p)]
    if not wanted or not session_id:
        return []
    now = _now()
    try:
        if _sweep_expired_claims(conn, scope_id, now):
            conn.commit()
    except sqlite3.OperationalError:
        pass
    rows = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session!='' AND holder_session!=?", (scope_id, now, session_id)).fetchall()
    labels = {m["child_session"]: (m.get("role_name") or m["child_session"][-8:]) for m in roster_list(conn, scope_id)}
    conflicts, seen = [], set()
    for r in rows:
        held = normalize_claim_item(str(r["item"]))
        for req in wanted:
            if _paths_overlap(req, held) and (held, str(r["holder_session"])) not in seen:
                seen.add((held, str(r["holder_session"])))
                conflicts.append({"item": r["item"], "requested": req, "holder": r["holder_session"], "holder_session": r["holder_session"],
                                  "holder_label": labels.get(r["holder_session"], ""), "lease_gen": int(r["lease_gen"] or 1), "expires_in": max(0, int(float(r["expires_ts"]) - now))})
    return conflicts

def claim_upsert(conn: sqlite3.Connection, scope_id: str, item: str, holder_session: str, ttl: int = DEFAULT_CLAIM_TTL) -> dict[str, Any]:
    norm_item = normalize_claim_item(item)
    if not norm_item or not holder_session:
        raise ValueError("item and holder_session are required")
    ttl_clamped = max(1, min(int(ttl), MAX_CLAIM_TTL))
    def _op() -> dict[str, Any]:
        now = _now()
        expires = now + ttl_clamped
        _sweep_expired_claims(conn, scope_id, now)
        for r in conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session!='' AND holder_session!=?", (scope_id, now, holder_session)).fetchall():
            if _paths_overlap(norm_item, normalize_claim_item(str(r["item"]))):
                return {"ok": False, "item": norm_item, "held_by": r["holder_session"], "conflict_item": r["item"],
                        "lease_gen": int(r["lease_gen"] or 1), "expires_in": max(0, int(float(r["expires_ts"]) - now))}
        existing = conn.execute("SELECT holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND item=?", (scope_id, norm_item)).fetchone()
        if existing is None:
            conn.execute("INSERT INTO claims(scope_id, item, holder_session, lease_gen, expires_ts, heartbeat_ts, ts) VALUES(?, ?, ?, 1, ?, ?, ?)", (scope_id, norm_item, holder_session, expires, now, now))
            return {"ok": True, "item": norm_item, "holder": holder_session, "lease_gen": 1, "expires_in": ttl_clamped}
        cur_gen = int(existing["lease_gen"] or 1)
        new_gen = (cur_gen + 1 if float(existing["expires_ts"]) <= now else cur_gen) if existing["holder_session"] == holder_session else (cur_gen if existing["holder_session"] == "" else cur_gen + 1)
        conn.execute("UPDATE claims SET holder_session=?, lease_gen=?, expires_ts=?, heartbeat_ts=?, ts=? WHERE scope_id=? AND item=?", (holder_session, new_gen, expires, now, now, scope_id, norm_item))
        return {"ok": True, "item": norm_item, "holder": holder_session, "lease_gen": new_gen, "expires_in": ttl_clamped}
    return _run_immediate(conn, _op)

def claim_release(conn: sqlite3.Connection, scope_id: str, item: str, holder_session: str) -> dict[str, Any]:
    norm_item = normalize_claim_item(item)
    cur = conn.execute("DELETE FROM claims WHERE scope_id=? AND item=? AND holder_session=?", (scope_id, norm_item, holder_session))
    conn.commit()
    return {"ok": True, "item": norm_item} if cur.rowcount else {"ok": False, "error": f"{item!r} is not held by you"}

def claim_release_all(conn: sqlite3.Connection, scope_id: str, holder_session: str) -> int:
    """Atomically release all claims held by holder_session in scope_id."""
    if not (scope_id and holder_session):
        return 0
    return int(_run_immediate(conn, lambda: int(conn.execute("DELETE FROM claims WHERE scope_id=? AND holder_session=?", (scope_id, holder_session)).rowcount or 0)))

def claim_transfer(conn: sqlite3.Connection, scope_id: str, old_holder: str, new_holder: str) -> int:
    """Atomically transfer pre-bound claims (e.g. step:<id>) to a live child_session."""
    if not (scope_id and old_holder and new_holder) or old_holder == new_holder:
        return 0
    return int(_run_immediate(conn, lambda: int(conn.execute("UPDATE claims SET holder_session=?, heartbeat_ts=? WHERE scope_id=? AND holder_session=?", (new_holder, _now(), scope_id, old_holder)).rowcount or 0)))

def open_claims(conn: sqlite3.Connection, scope_id: str, *, sweep: bool = False) -> list[dict[str, Any]]:
    now = _now()
    if sweep:
        _sweep_expired_claims(conn, scope_id, now)
        conn.commit()
    rows = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session!='' ORDER BY ts ASC", (scope_id, now)).fetchall()
    labels = {m["child_session"]: (m.get("role_name") or m["child_session"][-8:]) for m in roster_list(conn, scope_id)}
    return [{"item": r["item"], "holder": r["holder_session"], "holder_session": r["holder_session"], "holder_label": labels.get(r["holder_session"], ""), "lease_gen": int(r["lease_gen"] or 1), "expires_in": max(0, int(float(r["expires_ts"]) - now))} for r in rows]

# ── Budget & Escalations ─────────────────────────────────────────────────────
def budget_check(conn: sqlite3.Connection, root_swarm_id: str, scope_id: str) -> dict[str, Any]:
    """Atomic tree-wide and scope-local live member cap check under BEGIN IMMEDIATE."""
    def _op() -> dict[str, Any]:
        root, scope = scope_get(conn, root_swarm_id), scope_get(conn, scope_id)
        tree_live = int(conn.execute("SELECT COUNT(*) AS n FROM roster r JOIN scopes s ON r.scope_id=s.scope_id WHERE s.root_swarm_id=? AND r.state!='retired'", (root_swarm_id,)).fetchone()["n"])
        scope_live = int(conn.execute("SELECT COUNT(*) AS n FROM roster WHERE scope_id=? AND state!='retired'", (scope_id,)).fetchone()["n"])
        pending = int(conn.execute("SELECT COUNT(*) AS n FROM steps WHERE scope_id=? AND status='pending'", (scope_id,)).fetchone()["n"])
        tree_cap = int(root["max_members"] or 0) if (root and int(root["max_members"] or 0) > 0) else SWARM_MAX_MEMBERS
        scope_cap = int(scope["max_members"] or 0) if (scope and int(scope["max_members"] or 0) > 0) else tree_cap
        ok = tree_live < tree_cap and scope_live < scope_cap
        return {"ok": ok, "allowed": ok, "root_swarm_id": root_swarm_id, "scope_id": scope_id, "tree_live": tree_live, "tree_cap": tree_cap,
                "scope_live": scope_live, "scope_cap": scope_cap, "pending": pending, "free": max(0, tree_cap - tree_live), "children_max": CHILDREN_MAX, "spawn_depth": DEPTH_LIMIT}
    return _run_immediate(conn, _op)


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
        return str(parent["owner_session"]) if (parent and parent.get("owner_session")) else (root_owner or OWNER)
    row = member_row(conn, scope_id, session_id)
    return (row.get("parent_session") if row else "") or scope.get("owner_session") or root_owner or OWNER

def escalation_open(conn: sqlite3.Connection, scope_id: str, *, step_id: int = 0,
                    asked_by: str, question: str, tried: str = "", to: str = "") -> dict[str, Any]:
    question = (question or "").strip()
    if not question:
        raise ValueError("question is required")
    holder = (to or "").strip() or escalation_target(conn, scope_id, asked_by)
    holder = OWNER if holder.lower() == OWNER else holder
    now, sid = _now(), int(step_id or 0)
    if sid <= 0 and asked_by:
        found = step_for_session(conn, scope_id, asked_by)
        sid = int(found["step_id"]) if found else 0
    esc = {"state": "open", "holder": holder, "asked_by": asked_by, "question": question[:1000],
           "tried": (tried or "")[:1000], "created_ts": now, "updated_ts": now}
    if sid > 0:
        conn.execute("UPDATE steps SET escalation_json=?, status=CASE WHEN status='active' THEN 'waiting' ELSE status END WHERE scope_id=? AND step_id=?",
                     (json.dumps(esc, ensure_ascii=False), scope_id, sid))
        conn.commit()
    msg_id = post_msg(conn, scope_id, asked_by, asked_by[-8:], "need_decision", question[:MAX_BODY], to_session=holder if holder != OWNER else None)
    return {"ok": True, "scope_id": scope_id, "step_id": sid, "holder": holder, "state": "open", "message_id": msg_id}

def escalation_resolve(conn: sqlite3.Connection, scope_id: str, step_id: int, by_session: str, answer: str) -> dict[str, Any]:
    """Resolve step escalation; if holder is 'owner', ONLY root_scope.owner_session may resolve."""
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
    ans = (answer or "").strip()
    if not ans:
        raise ValueError("answer is required")
    now = _now()
    esc.update({"state": "resolved", "answer": ans[:2000], "resolved_by": by_session, "resolved_ts": now, "updated_ts": now})
    conn.execute("UPDATE steps SET escalation_json=?, status=CASE WHEN status='waiting' THEN 'active' ELSE status END WHERE scope_id=? AND step_id=?",
                 (json.dumps(esc, ensure_ascii=False), scope_id, int(step_id)))
    conn.commit()
    try:
        post_msg(conn, scope_id, by_session, by_session[-8:], "info", f"escalation resolved (step #{step_id}): {ans}"[:MAX_BODY],
                 to_session=str(esc.get("asked_by") or step.get("child_session") or "") or None)
    except Exception:
        pass
    return {"ok": True, "scope_id": scope_id, "step_id": int(step_id), "state": "resolved", "answer": ans[:2000], "resolved_by": by_session}


# ── Roster & Artifacts ───────────────────────────────────────────────────────
def member_row(conn: sqlite3.Connection, scope_id: str, session_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM roster WHERE scope_id=? AND child_session=?", (scope_id, session_id)).fetchone()
    return dict(row) if row else None

def roster_list(conn: sqlite3.Connection, scope_id: str) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM roster WHERE scope_id=? ORDER BY started_ts ASC", (scope_id,)).fetchall()]

roster = roster_list

def roster_upsert(
    conn: sqlite3.Connection, scope_id: str, child_session: str, *, subagent_id: str | None = None,
    role_name: str = "", role_profile: str = "coder", parent_session: str = "", model: str = "",
    provider: str = "", worktree_path: str = "", ephemeral: bool | int = 0, state: str = STATE_ACTIVE, channels: Any = "*",
) -> dict[str, Any]:
    if not child_session:
        raise ValueError("child_session is required")
    st = state if state in STATES else STATE_ACTIVE
    raw_ch = [c for c in re.split(r"[,\s]+", channels) if c] if isinstance(channels, str) else (channels or [])
    vals = [normalise_channel(c) for c in raw_ch if c != "*"]
    stored_ch = "*" if (not raw_ch or "*" in raw_ch or not vals) else ",".join(dict.fromkeys(vals))
    now = _now()
    conn.execute(
        "INSERT INTO roster(scope_id, child_session, subagent_id, role_name, role_profile, parent_session,"
        " model, provider, worktree_path, ephemeral, state, channels, started_ts, last_seen_ts)"
        " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(scope_id, child_session) DO UPDATE SET"
        " subagent_id=COALESCE(excluded.subagent_id, roster.subagent_id),"
        " role_name=CASE WHEN excluded.role_name!='' THEN excluded.role_name ELSE roster.role_name END,"
        " role_profile=excluded.role_profile, parent_session=excluded.parent_session,"
        " model=CASE WHEN excluded.model!='' THEN excluded.model ELSE roster.model END,"
        " provider=CASE WHEN excluded.provider!='' THEN excluded.provider ELSE roster.provider END,"
        " worktree_path=CASE WHEN excluded.worktree_path!='' THEN excluded.worktree_path ELSE roster.worktree_path END,"
        " ephemeral=excluded.ephemeral, state=excluded.state, channels=excluded.channels, stopped_ts=NULL, last_seen_ts=excluded.last_seen_ts",
        (scope_id, child_session, subagent_id, (role_name or "").strip()[:80], (role_profile or "coder").strip().lower(),
         parent_session or "", model or "", provider or "", worktree_path or "", 1 if ephemeral else 0, st, stored_ch, now, now),
    )
    conn.execute("INSERT OR IGNORE INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, ?, '*', COALESCE((SELECT MAX(id) FROM messages WHERE scope_id=?), 0))", (scope_id, child_session, scope_id))
    conn.commit()
    out = member_row(conn, scope_id, child_session)
    assert out is not None
    return out

def roster_depart(conn: sqlite3.Connection, scope_id: str, child_session: str, status: str = "done", summary: str = "") -> bool:
    now = _now()
    cur = conn.execute("UPDATE roster SET state=CASE WHEN state='retired' THEN 'retired' ELSE 'idle' END, stopped_ts=?, last_seen_ts=? WHERE scope_id=? AND child_session=?", (now, now, scope_id, child_session))
    conn.commit()
    return bool(cur.rowcount)

def roster_retire(conn: sqlite3.Connection, scope_id: str, child_session: str, summary: str = "", *, fail_waiting: bool = True) -> bool:
    if member_row(conn, scope_id, child_session) is None:
        return False
    now = _now()
    conn.execute("UPDATE roster SET state='retired', stopped_ts=?, last_seen_ts=? WHERE scope_id=? AND child_session=?", (now, now, scope_id, child_session))
    conn.execute("DELETE FROM claims WHERE scope_id=? AND holder_session=?", (scope_id, child_session))
    step_cond = "status IN ('active', 'waiting')" if fail_waiting else "status='active'"
    conn.execute(f"UPDATE steps SET status='failed', ended_ts=? WHERE scope_id=? AND child_session=? AND {step_cond}", (now, scope_id, child_session))
    scope = scope_get(conn, scope_id)
    new_holder = (scope.get("owner_session") or OWNER) if scope else OWNER
    for st in conn.execute("SELECT step_id, escalation_json FROM steps WHERE scope_id=? AND escalation_json IS NOT NULL", (scope_id,)).fetchall():
        esc = _parse_meta(st["escalation_json"])
        if esc.get("state") == "open" and esc.get("holder") == child_session:
            esc.update({"holder": new_holder, "updated_ts": now})
            conn.execute("UPDATE steps SET escalation_json=? WHERE scope_id=? AND step_id=?", (json.dumps(esc, ensure_ascii=False), scope_id, int(st["step_id"])))
    conn.commit()
    return True

def resolve_member(conn: sqlite3.Connection, scope_id: str, ref: str) -> dict[str, Any] | None:
    target = (ref or "").strip()
    if not target:
        return None
    members = roster_list(conn, scope_id)
    for pool in ([m for m in members if m.get("state") != STATE_RETIRED], members):
        for m in pool:
            if target in (m.get("child_session"), m.get("subagent_id")) or (m.get("role_name") or "").strip().lower() == target.lower():
                return m
        hits = [m for m in pool if str(m.get("child_session") or "").endswith(target)]
        if len(hits) == 1:
            return hits[0]
    return None

def artifact_add(conn: sqlite3.Connection, scope_id: str, producer_session: str, name: str, type_value: str = "delta",
                 body: str = "", meta: Any = None, step_id: int = 0, attempt: int = 1, git_tree_sha: str = "") -> dict[str, Any]:
    clean_name, tv = (name or "").strip()[:80], (type_value or "delta").strip().lower()
    if not producer_session or not clean_name or tv not in ARTIFACT_TYPES or len(body or "") > MAX_ARTIFACT_BODY:
        raise ValueError("invalid artifact parameters")
    att, sid, now, meta_s = max(1, int(attempt or 1)), int(step_id or 0), _now(), _to_json(meta, "{}")
    row = conn.execute("SELECT id FROM artifacts WHERE scope_id=? AND producer_session=? AND step_id=? AND name=? AND attempt=?", (scope_id, producer_session, sid, clean_name, att)).fetchone()
    replaced = row is not None
    if row is not None:
        art_id = int(row["id"])
        conn.execute("UPDATE artifacts SET type=?, body=?, meta_json=?, git_tree_sha=?, created_ts=? WHERE id=?", (tv, body or "", meta_s, (git_tree_sha or "").strip(), now, art_id))
    else:
        art_id = int(conn.execute("INSERT INTO artifacts(scope_id, step_id, attempt, name, type, body, meta_json, git_tree_sha, producer_session, created_ts) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                  (scope_id, sid, att, clean_name, tv, body or "", meta_s, (git_tree_sha or "").strip(), producer_session, now)).lastrowid or 0)
    conn.commit()
    return {"id": art_id, "name": clean_name, "type": tv, "step_id": sid, "attempt": att, "replaced": replaced}

def artifact_list(conn: sqlite3.Connection, scope_id: str, *, step_id: int | None = None,
                  attempt: int | None = None, type_value: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    sql, params = "SELECT * FROM artifacts WHERE scope_id=?", [scope_id]
    for col, val in (("step_id", int(step_id) if step_id is not None else None), ("attempt", int(attempt) if attempt is not None else None), ("type", type_value)):
        if val is not None and val != "":
            sql, params = sql + f" AND {col}=?", [*params, val]
    return [dict(r) for r in conn.execute(sql + " ORDER BY id DESC LIMIT ?", (*params, max(1, int(limit)))).fetchall()]

def artifact_get(conn: sqlite3.Connection, scope_id: str, name: str, step_id: int = 0, attempt: int | None = None) -> dict[str, Any] | None:
    sql = "SELECT * FROM artifacts WHERE scope_id=? AND step_id=? AND name=?" + (" AND attempt=?" if attempt is not None else "")
    params: list[Any] = [scope_id, int(step_id or 0), (name or "").strip()] + ([int(attempt)] if attempt is not None else [])
    row = conn.execute(sql + " ORDER BY id DESC LIMIT 1", params).fetchone()
    return dict(row) if row else None
