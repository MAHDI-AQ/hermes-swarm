"""SQLite coordination store (swarm.db) using hermes_sdk.services.configure_sqlite."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from hermes_sdk import Services
from hermes_sdk.services import configure_sqlite

from . import swarm_config, swarm_finops, swarm_resilience

API_VERSION = 1
SCHEMA_VERSION = 4

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL DEFAULT '',
    goal TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'planned',
    workspace_mode TEXT NOT NULL DEFAULT 'non_git_workspace',
    effective_workspace_mode TEXT NOT NULL DEFAULT 'shared_scoped',
    configured_workspace_mode TEXT NOT NULL DEFAULT 'auto',
    project_root TEXT NOT NULL DEFAULT '',
    is_git_repo INTEGER NOT NULL DEFAULT 0,
    max_concurrent_children INTEGER NOT NULL DEFAULT 10,
    concurrency_source TEXT NOT NULL DEFAULT 'hermes_default',
    scaling_mode TEXT NOT NULL DEFAULT 'flat',
    tier_count INTEGER NOT NULL DEFAULT 1,
    lead_count INTEGER NOT NULL DEFAULT 0,
    workers_per_lead INTEGER NOT NULL DEFAULT 0,
    depth INTEGER NOT NULL DEFAULT 0,
    max_swarm_depth INTEGER NOT NULL DEFAULT 2,
    max_total_packets INTEGER NOT NULL DEFAULT 64,
    packet_timeout_s INTEGER NOT NULL DEFAULT 600,
    prefix_sha256 TEXT NOT NULL DEFAULT '',
    prefix_invariant INTEGER NOT NULL DEFAULT 1,
    budget_directive TEXT NOT NULL DEFAULT '',
    conflicts_json TEXT NOT NULL DEFAULT '[]',
    scope_healthy INTEGER NOT NULL DEFAULT 1,
    refusal_resolution_json TEXT NOT NULL DEFAULT '{}',
    parent_run_id TEXT NOT NULL DEFAULT '',
    requirements_json TEXT NOT NULL DEFAULT '[]',
    dead_ends_json TEXT NOT NULL DEFAULT '[]',
    posture TEXT NOT NULL DEFAULT 'standard',
    detected_checks_json TEXT NOT NULL DEFAULT '[]',
    pre_integrate_ref TEXT NOT NULL DEFAULT '',
    post_integrate_ref TEXT NOT NULL DEFAULT '',
    undo_status TEXT NOT NULL DEFAULT 'none',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_runs_session_updated ON runs(session_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_updated ON runs(updated_at DESC);

CREATE TABLE IF NOT EXISTS packets (
    packet_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    worker_id TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'worker',
    goal TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued',
    owned_paths_json TEXT NOT NULL DEFAULT '[]',
    read_only_paths_json TEXT NOT NULL DEFAULT '[]',
    depends_on_json TEXT NOT NULL DEFAULT '[]',
    wave INTEGER NOT NULL DEFAULT 0,
    packet_kind TEXT NOT NULL DEFAULT 'work',
    rubric_json TEXT NOT NULL DEFAULT '{}',
    verify_verdict_json TEXT NOT NULL DEFAULT '{}',
    retry_count INTEGER NOT NULL DEFAULT 0,
    workspace_path TEXT NOT NULL DEFAULT '',
    branch_name TEXT NOT NULL DEFAULT '',
    route_backend TEXT NOT NULL DEFAULT '',
    route_label TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    fallback_activated INTEGER NOT NULL DEFAULT 0,
    refused INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    result_json TEXT NOT NULL DEFAULT '{}',
    pre_manifest_json TEXT NOT NULL DEFAULT '{}',
    post_manifest_json TEXT NOT NULL DEFAULT '{}',
    tokens_saved INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    started_at REAL NOT NULL DEFAULT 0.0,
    finished_at REAL NOT NULL DEFAULT 0.0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    FOREIGN KEY(run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_packets_run ON packets(run_id, created_at ASC);
CREATE INDEX IF NOT EXISTS idx_packets_run_worker ON packets(run_id, worker_id);

CREATE TABLE IF NOT EXISTS child_sessions (
    child_session_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL DEFAULT '',
    parent_session_id TEXT NOT NULL DEFAULT '',
    worker_id TEXT NOT NULL DEFAULT '',
    packet_id TEXT NOT NULL DEFAULT '',
    child_subagent_id TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'running',
    model TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    route_label TEXT NOT NULL DEFAULT '',
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    distinct_steps INTEGER NOT NULL DEFAULT 0,
    last_tool_fp TEXT NOT NULL DEFAULT '',
    repeat_fp_count INTEGER NOT NULL DEFAULT 0,
    recent_fps_json TEXT NOT NULL DEFAULT '[]',
    stagnation_steps INTEGER NOT NULL DEFAULT 0,
    spin_kind TEXT NOT NULL DEFAULT '',
    started_at REAL NOT NULL,
    stopped_at REAL NOT NULL DEFAULT 0.0
);

CREATE INDEX IF NOT EXISTS idx_child_parent ON child_sessions(parent_session_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_child_run ON child_sessions(run_id, started_at ASC);

CREATE TABLE IF NOT EXISTS telemetry (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_telemetry_run ON telemetry(run_id);

CREATE TABLE IF NOT EXISTS circuit_breaker (
    run_id TEXT PRIMARY KEY,
    tripped INTEGER NOT NULL DEFAULT 0,
    category TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    retry_after_s REAL NOT NULL DEFAULT 0.0,
    retry_after_until REAL NOT NULL DEFAULT 0.0,
    adaptive_concurrency INTEGER NOT NULL DEFAULT 10,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    consecutive_successes INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS armed_sessions (
    session_id TEXT PRIMARY KEY,
    goal TEXT NOT NULL DEFAULT '',
    armed_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS outbox_items (
    item_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    worker_id TEXT NOT NULL,
    action_type TEXT NOT NULL,
    summary TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending',
    decision_note TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_outbox_run ON outbox_items(run_id, status);
"""


def _configure_conn(conn: sqlite3.Connection) -> None:
    try:
        configure_sqlite(conn, label="swarm.db")
    except (ImportError, ModuleNotFoundError, RuntimeError, sqlite3.OperationalError):
        # Fallback when invoked in minimal unit tests without Hermes sqlite_support on sys.path
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError:
            conn.execute("PRAGMA journal_mode=DELETE")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")


def _safe_rollback(conn: sqlite3.Connection) -> None:
    if conn.in_transaction:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.OperationalError:
            pass


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _json_loads(text: str, default: Any) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return default


class SwarmStore:
    """Thread-safe SQLite store backing swarm tools, hooks, commands, and dashboard API."""

    def __init__(self, db_path: Path, *, services: Services | None = None) -> None:
        self.db_path = Path(db_path)
        self._services = services
        self._lock = threading.RLock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        _configure_conn(conn)
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(_SCHEMA_SQL)
                try:
                    conn.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError:
                    pass
                self._ensure_columns(
                    conn,
                    "circuit_breaker",
                    [("retry_after_until", "REAL NOT NULL DEFAULT 0.0")],
                )
                self._ensure_columns(
                    conn,
                    "runs",
                    [
                        ("refusal_resolution_json", "TEXT NOT NULL DEFAULT '{}'"),
                        ("parent_run_id", "TEXT NOT NULL DEFAULT ''"),
                        ("requirements_json", "TEXT NOT NULL DEFAULT '[]'"),
                        ("dead_ends_json", "TEXT NOT NULL DEFAULT '[]'"),
                        ("posture", "TEXT NOT NULL DEFAULT 'standard'"),
                        ("detected_checks_json", "TEXT NOT NULL DEFAULT '[]'"),
                        ("pre_integrate_ref", "TEXT NOT NULL DEFAULT ''"),
                        ("post_integrate_ref", "TEXT NOT NULL DEFAULT ''"),
                        ("undo_status", "TEXT NOT NULL DEFAULT 'none'"),
                    ],
                )
                self._ensure_columns(
                    conn,
                    "packets",
                    [
                        ("depends_on_json", "TEXT NOT NULL DEFAULT '[]'"),
                        ("wave", "INTEGER NOT NULL DEFAULT 0"),
                        ("packet_kind", "TEXT NOT NULL DEFAULT 'work'"),
                        ("rubric_json", "TEXT NOT NULL DEFAULT '{}'"),
                        ("verify_verdict_json", "TEXT NOT NULL DEFAULT '{}'"),
                        ("retry_count", "INTEGER NOT NULL DEFAULT 0"),
                        ("started_at", "REAL NOT NULL DEFAULT 0.0"),
                        ("finished_at", "REAL NOT NULL DEFAULT 0.0"),
                    ],
                )
                self._ensure_columns(
                    conn,
                    "child_sessions",
                    [
                        ("packet_id", "TEXT NOT NULL DEFAULT ''"),
                        ("distinct_steps", "INTEGER NOT NULL DEFAULT 0"),
                        ("last_tool_fp", "TEXT NOT NULL DEFAULT ''"),
                        ("repeat_fp_count", "INTEGER NOT NULL DEFAULT 0"),
                        ("recent_fps_json", "TEXT NOT NULL DEFAULT '[]'"),
                        ("stagnation_steps", "INTEGER NOT NULL DEFAULT 0"),
                        ("spin_kind", "TEXT NOT NULL DEFAULT ''"),
                    ],
                )
                conn.execute(f"PRAGMA user_version = {int(SCHEMA_VERSION)}")
                if conn.in_transaction:
                    conn.execute("COMMIT")
            except Exception:
                _safe_rollback(conn)
                raise
            finally:
                conn.close()

    @staticmethod
    def _ensure_columns(
        conn: sqlite3.Connection,
        table: str,
        columns: Sequence[tuple[str, str]],
    ) -> None:
        existing = {
            str(row["name"])
            for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        for col_name, col_def in columns:
            if col_name not in existing:
                try:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")
                except sqlite3.OperationalError as exc:
                    if "duplicate column" not in str(exc).lower():
                        raise

    def close(self) -> None:
        """No-op hook for orderly activation cleanup (connections are short-lived)."""
        return None

    # --- Armed session pointers (from /swarm slash command) ---

    def arm_session(self, session_id: str, goal: str) -> None:
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT INTO armed_sessions(session_id, goal, armed_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(session_id) DO UPDATE SET goal=excluded.goal, armed_at=excluded.armed_at",
                    (session_id, goal, now),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def get_armed_goal(self, session_id: str) -> str | None:
        if not session_id:
            return None
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT goal FROM armed_sessions WHERE session_id=?", (session_id,)
            ).fetchone()
            return str(row["goal"]) if row is not None else None
        finally:
            conn.close()

    def clear_armed_session(self, session_id: str) -> None:
        if not session_id:
            return
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM armed_sessions WHERE session_id=?", (session_id,))
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    # --- Runs ---

    def create_run(
        self,
        *,
        session_id: str,
        goal: str,
        workspace_mode: str,
        effective_workspace_mode: str,
        configured_workspace_mode: str,
        project_root: str,
        is_git_repo: bool,
        max_concurrent_children: int,
        concurrency_source: str,
        scaling_mode: str,
        tier_count: int,
        lead_count: int,
        workers_per_lead: int,
        depth: int,
        max_swarm_depth: int,
        max_total_packets: int,
        packet_timeout_s: int,
        prefix_sha256: str,
        budget_directive: str,
        conflicts: Sequence[Mapping[str, Any]] = (),
        run_id: str | None = None,
        parent_run_id: str = "",
        requirements: Sequence[str] | None = None,
        posture: str = "standard",
        detected_checks: Sequence[str] = (),
    ) -> str:
        rid = run_id or f"run-{uuid.uuid4().hex[:10]}"
        now = time.time()
        scope_healthy = 0 if conflicts else 1
        clean_parent = (parent_run_id or "").strip()
        inherited_reqs: list[dict[str, Any]] = []
        inherited_dead_ends: list[dict[str, Any]] = []
        if clean_parent:
            parent = self.get_run(clean_parent)
            if parent is not None:
                raw_parent_reqs = _json_loads(str(parent.get("requirements_json") or "[]"), [])
                if isinstance(raw_parent_reqs, list):
                    for item in raw_parent_reqs:
                        if isinstance(item, Mapping) and str(item.get("status") or "") != "done":
                            inherited_reqs.append(dict(item))
                raw_parent_dead = _json_loads(str(parent.get("dead_ends_json") or "[]"), [])
                if isinstance(raw_parent_dead, list):
                    inherited_dead_ends = [dict(x) for x in raw_parent_dead if isinstance(x, Mapping)]

        req_items = list(inherited_reqs)
        existing_texts = {str(item.get("text") or "").strip().lower() for item in req_items}
        max_req_num = 0
        for item in req_items:
            raw_id = str(item.get("id") or "")
            if raw_id.upper().startswith("R") and raw_id[1:].isdigit():
                max_req_num = max(max_req_num, int(raw_id[1:]))
        for text in requirements or ():
            clean_text = str(text or "").strip()
            if not clean_text or clean_text.lower() in existing_texts:
                continue
            existing_texts.add(clean_text.lower())
            max_req_num += 1
            req_items.append(
                {
                    "id": f"R{max_req_num}",
                    "text": clean_text,
                    "status": "open",
                    "worker_id": "",
                    "note": "",
                }
            )

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    INSERT INTO runs(
                        run_id, session_id, goal, status, workspace_mode,
                        effective_workspace_mode, configured_workspace_mode,
                        project_root, is_git_repo, max_concurrent_children,
                        concurrency_source, scaling_mode, tier_count, lead_count,
                        workers_per_lead, depth, max_swarm_depth, max_total_packets,
                        packet_timeout_s, prefix_sha256, prefix_invariant,
                        budget_directive, conflicts_json, scope_healthy,
                        parent_run_id, requirements_json, dead_ends_json,
                        posture, detected_checks_json,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, 'planned', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rid,
                        session_id,
                        goal,
                        workspace_mode,
                        effective_workspace_mode,
                        configured_workspace_mode,
                        project_root,
                        1 if is_git_repo else 0,
                        int(max_concurrent_children),
                        concurrency_source,
                        scaling_mode,
                        int(tier_count),
                        int(lead_count),
                        int(workers_per_lead),
                        int(depth),
                        int(max_swarm_depth),
                        int(max_total_packets),
                        int(packet_timeout_s),
                        prefix_sha256,
                        budget_directive,
                        _json_dumps(list(conflicts)),
                        scope_healthy,
                        clean_parent,
                        _json_dumps(req_items),
                        _json_dumps(inherited_dead_ends),
                        str(posture or "standard"),
                        _json_dumps(list(detected_checks or ())),
                        now,
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO circuit_breaker(
                        run_id, tripped, category, reason, retry_after_s, retry_after_until,
                        adaptive_concurrency, consecutive_failures, consecutive_successes, updated_at
                    ) VALUES (?, 0, '', '', 0.0, 0.0, ?, 0, 0, ?)
                    """,
                    (rid, int(max_concurrent_children), now),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
        return rid

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            return dict(row) if row is not None else None
        finally:
            conn.close()

    def get_latest_run(self, session_id: str | None = None) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            if session_id:
                row = conn.execute(
                    "SELECT * FROM runs WHERE session_id=? ORDER BY updated_at DESC LIMIT 1",
                    (session_id,),
                ).fetchone()
                return dict(row) if row is not None else None
            row = conn.execute("SELECT * FROM runs ORDER BY updated_at DESC LIMIT 1").fetchone()
            return dict(row) if row is not None else None
        finally:
            conn.close()

    def list_runs(self, *, limit: int = 25, session_id: str | None = None) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            cap = max(1, min(200, int(limit)))
            if session_id:
                rows = conn.execute(
                    "SELECT * FROM runs WHERE session_id=? ORDER BY updated_at DESC LIMIT ?",
                    (session_id, cap),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM runs ORDER BY updated_at DESC LIMIT ?",
                    (cap,),
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def update_run_status(
        self,
        run_id: str,
        status: str,
        *,
        conflicts: Sequence[Mapping[str, Any]] | None = None,
        scope_healthy: bool | None = None,
        prefix_invariant: bool | None = None,
    ) -> bool:
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                clauses = ["status=?", "updated_at=?"]
                params: list[Any] = [status, now]
                if conflicts is not None:
                    clauses.append("conflicts_json=?")
                    params.append(_json_dumps(list(conflicts)))
                if scope_healthy is not None:
                    clauses.append("scope_healthy=?")
                    params.append(1 if scope_healthy else 0)
                if prefix_invariant is not None:
                    clauses.append("prefix_invariant=?")
                    params.append(1 if prefix_invariant else 0)
                params.append(run_id)
                cur = conn.execute(
                    f"UPDATE runs SET {', '.join(clauses)} WHERE run_id=?",
                    tuple(params),
                )
                conn.execute("COMMIT")
                return cur.rowcount > 0
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def save_refusal_resolution(
        self, run_id: str, resolution: Mapping[str, Any] | None
    ) -> bool:
        now = time.time()
        payload = _json_dumps(dict(resolution)) if resolution else "{}"
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    "UPDATE runs SET refusal_resolution_json=?, updated_at=? WHERE run_id=?",
                    (payload, now, run_id),
                )
                conn.execute("COMMIT")
                return cur.rowcount > 0
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def get_refusal_resolution(self, run_id: str) -> dict[str, Any]:
        run = self.get_run(run_id)
        if run is None:
            return {}
        raw = _json_loads(str(run.get("refusal_resolution_json") or "{}"), {})
        return raw if isinstance(raw, dict) else {}

    def prune_old_runs(self, max_stored_runs: int) -> list[str]:
        """Keep at most max_stored_runs terminal/historical runs in swarm.db."""
        cap = max(1, int(max_stored_runs))
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT run_id, status FROM runs ORDER BY updated_at DESC"
                ).fetchall()
                if len(rows) <= cap:
                    return []
                victims: list[str] = []
                for row in rows[cap:]:
                    if row["status"] not in {"running", "planned"}:
                        victims.append(str(row["run_id"]))
                if not victims:
                    return []
                conn.execute("BEGIN IMMEDIATE")
                placeholders = ",".join("?" for _ in victims)
                conn.execute(f"DELETE FROM circuit_breaker WHERE run_id IN ({placeholders})", victims)
                conn.execute(f"DELETE FROM outbox_items WHERE run_id IN ({placeholders})", victims)
                conn.execute(f"DELETE FROM telemetry WHERE run_id IN ({placeholders})", victims)
                conn.execute(f"DELETE FROM child_sessions WHERE run_id IN ({placeholders})", victims)
                conn.execute(f"DELETE FROM packets WHERE run_id IN ({placeholders})", victims)
                conn.execute(f"DELETE FROM runs WHERE run_id IN ({placeholders})", victims)
                conn.execute("COMMIT")
                return victims
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def mark_sessions_deleted(self, session_ids: Sequence[str]) -> int:
        ids = [sid for sid in session_ids if isinstance(sid, str) and sid.strip()]
        if not ids:
            return 0
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                placeholders = ",".join("?" for _ in ids)
                conn.execute(f"DELETE FROM armed_sessions WHERE session_id IN ({placeholders})", ids)
                cur = conn.execute(
                    f"UPDATE runs SET status='archived', updated_at=? "
                    f"WHERE session_id IN ({placeholders}) AND status IN ('planned', 'running', 'paused')",
                    (now, *ids),
                )
                conn.execute("COMMIT")
                return cur.rowcount
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def get_run_ledger(self, run_id: str) -> dict[str, Any]:
        """Return deserialized requirements and dead_ends for a run."""
        run = self.get_run(run_id)
        if run is None:
            return {"parent_run_id": "", "requirements": [], "dead_ends": []}
        reqs = _json_loads(str(run.get("requirements_json") or "[]"), [])
        dead = _json_loads(str(run.get("dead_ends_json") or "[]"), [])
        return {
            "parent_run_id": str(run.get("parent_run_id") or ""),
            "requirements": reqs if isinstance(reqs, list) else [],
            "dead_ends": dead if isinstance(dead, list) else [],
        }

    def record_dead_end(
        self,
        run_id: str,
        worker_id: str,
        approach: str,
        reason: str,
        *,
        max_entries: int = 40,
    ) -> None:
        """Append a failed/blocked approach to runs.dead_ends_json (bounded FIFO)."""
        clean_reason = " ".join(str(reason or "").split())[:240]
        clean_approach = " ".join(str(approach or "").split())[:180]
        if not clean_reason and not clean_approach:
            return
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT dead_ends_json FROM runs WHERE run_id=?", (run_id,)
                ).fetchone()
                if row is None:
                    conn.execute("COMMIT")
                    return
                items = _json_loads(str(row["dead_ends_json"] or "[]"), [])
                if not isinstance(items, list):
                    items = []
                items.append(
                    {
                        "worker_id": str(worker_id or ""),
                        "approach": clean_approach,
                        "reason": clean_reason,
                        "ts": now,
                    }
                )
                if len(items) > max_entries:
                    items = items[-max_entries:]
                conn.execute(
                    "UPDATE runs SET dead_ends_json=?, updated_at=? WHERE run_id=?",
                    (_json_dumps(items), now, run_id),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def update_requirements(
        self,
        run_id: str,
        *,
        fulfilled: Sequence[str] = (),
        failed: Sequence[str] = (),
        worker_id: str = "",
    ) -> None:
        """Update requirement statuses inside runs.requirements_json by id or text."""
        done_keys = {str(k).strip().lower() for k in fulfilled if str(k).strip()}
        fail_keys = {str(k).strip().lower() for k in failed if str(k).strip()}
        if not done_keys and not fail_keys:
            return
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT requirements_json FROM runs WHERE run_id=?", (run_id,)
                ).fetchone()
                if row is None:
                    conn.execute("COMMIT")
                    return
                items = _json_loads(str(row["requirements_json"] or "[]"), [])
                if not isinstance(items, list):
                    items = []
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    rid_key = str(item.get("id") or "").strip().lower()
                    txt_key = str(item.get("text") or "").strip().lower()
                    if rid_key in done_keys or txt_key in done_keys:
                        item["status"] = "done"
                        if worker_id:
                            item["worker_id"] = worker_id
                    elif rid_key in fail_keys or txt_key in fail_keys:
                        item["status"] = "failed"
                        if worker_id:
                            item["worker_id"] = worker_id
                conn.execute(
                    "UPDATE runs SET requirements_json=?, updated_at=? WHERE run_id=?",
                    (_json_dumps(items), now, run_id),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def write_handover_markdown(self, run_id: str) -> Path | None:
        """Render a read-only .swarm/artifacts/<run_id>/HANDOVER.md projection from swarm.db."""
        run = self.get_run(run_id)
        if run is None:
            return None
        if str(run.get("effective_workspace_mode") or "") == "remote_scoped":
            artifact_base = self.db_path.parent / "remote_artifacts"
        else:
            project_root = Path(str(run.get("project_root") or ""))
            if not project_root.is_dir():
                return None
            artifact_base = project_root
        packets = self.list_packets(run_id, include_manifests=False)
        ledger = self.get_run_ledger(run_id)

        lines = [
            f"# Swarm Handover: {run_id}",
            f"- Status: `{run['status']}`",
            f"- Goal: {run['goal']}",
        ]
        if ledger["parent_run_id"]:
            lines.append(f"- Parent Run: `{ledger['parent_run_id']}`")
        lines.extend(["", "## Packets"])
        for pkt in packets:
            wave = int(pkt.get("wave") or 0)
            deps = list(pkt.get("depends_on") or ())
            dep_note = f" depends_on={','.join(deps)}" if deps else ""
            lines.append(
                f"- `[W{wave}]` `{pkt['worker_id']}` ({pkt['role']}/{pkt.get('packet_kind') or 'work'}) "
                f"status=`{pkt['status']}`{dep_note}"
            )
        lines.extend(["", "## Requirements Ledger"])
        if ledger["requirements"]:
            for req in ledger["requirements"]:
                lines.append(
                    f"- `[{req.get('status') or 'open'}]` **{req.get('id')}**: {req.get('text')}"
                )
        else:
            lines.append("- (none recorded)")
        lines.extend(["", "## Dead Ends (Do Not Retry Unchanged)"])
        if ledger["dead_ends"]:
            for entry in ledger["dead_ends"]:
                lines.append(
                    f"- `{entry.get('worker_id') or 'worker'}`: {entry.get('approach')} — {entry.get('reason')}"
                )
        else:
            lines.append("- (none)")

        safe_run = "".join(
            ch if (ch.isalnum() or ch in "._-") else "-" for ch in run_id
        ).strip(".-")[:64] or "run"
        target = artifact_base / ".swarm" / "artifacts" / safe_run / "HANDOVER.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".HANDOVER.{time.time_ns()}.tmp")
        tmp.write_text(
            swarm_resilience.redact_secrets("\n".join(lines) + "\n", services=self._services),
            encoding="utf-8",
        )
        tmp.replace(target)
        return target

    def update_run_integration(
        self,
        run_id: str,
        *,
        pre_integrate_ref: str | None = None,
        post_integrate_ref: str | None = None,
        undo_status: str | None = None,
    ) -> bool:
        now = time.time()
        clauses = ["updated_at=?"]
        params: list[Any] = [now]
        if pre_integrate_ref is not None:
            clauses.append("pre_integrate_ref=?")
            params.append(pre_integrate_ref)
        if post_integrate_ref is not None:
            clauses.append("post_integrate_ref=?")
            params.append(post_integrate_ref)
        if undo_status is not None:
            clauses.append("undo_status=?")
            params.append(undo_status)
        params.append(run_id)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    f"UPDATE runs SET {', '.join(clauses)} WHERE run_id=?",
                    tuple(params),
                )
                conn.execute("COMMIT")
                return cur.rowcount > 0
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    # --- Action Outbox ---

    def add_outbox_items(self, items: Sequence[Mapping[str, Any]]) -> list[str]:
        if not items:
            return []
        now = time.time()
        created: list[str] = []
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                for item in items:
                    iid = str(item["item_id"])
                    conn.execute(
                        """
                        INSERT INTO outbox_items(
                            item_id, run_id, worker_id, action_type, summary,
                            payload_json, status, decision_note, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, 'pending', '', ?, ?)
                        ON CONFLICT(item_id) DO UPDATE SET
                            action_type=excluded.action_type,
                            summary=excluded.summary,
                            payload_json=excluded.payload_json,
                            updated_at=excluded.updated_at
                        """,
                        (
                            iid,
                            str(item["run_id"]),
                            str(item["worker_id"]),
                            str(item["action_type"]),
                            str(item["summary"]),
                            _json_dumps(item.get("payload") or {}),
                            now,
                            now,
                        ),
                    )
                    created.append(iid)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
        return created

    def list_outbox_items(
        self,
        run_id: str,
        *,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            if status:
                rows = conn.execute(
                    "SELECT * FROM outbox_items WHERE run_id=? AND status=? ORDER BY created_at ASC",
                    (run_id, status),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM outbox_items WHERE run_id=? ORDER BY created_at ASC",
                    (run_id,),
                ).fetchall()
            out: list[dict[str, Any]] = []
            for row in rows:
                item = dict(row)
                item["payload"] = _json_loads(item.pop("payload_json", "{}"), {})
                out.append(item)
            return out
        finally:
            conn.close()

    def decide_outbox_items(
        self,
        run_id: str,
        decision: str,
        *,
        item_ids: Sequence[str] | None = None,
        note: str = "",
    ) -> int:
        if decision not in {"approved", "dismissed"}:
            return 0
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                if item_ids:
                    placeholders = ",".join("?" for _ in item_ids)
                    cur = conn.execute(
                        f"UPDATE outbox_items SET status=?, decision_note=?, updated_at=? "
                        f"WHERE run_id=? AND item_id IN ({placeholders})",
                        (decision, note, now, run_id, *item_ids),
                    )
                else:
                    cur = conn.execute(
                        "UPDATE outbox_items SET status=?, decision_note=?, updated_at=? "
                        "WHERE run_id=? AND status='pending'",
                        (decision, note, now, run_id),
                    )
                conn.execute("COMMIT")
                return cur.rowcount
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def revert_integrated_packets(self, run_id: str) -> int:
        """Move integrated packets back to completed when an integration is undone."""
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    "UPDATE packets SET status='completed', updated_at=? WHERE run_id=? AND status='integrated'",
                    (now, run_id),
                )
                conn.execute("COMMIT")
                return cur.rowcount
            except Exception:
                _safe_rollback(conn)
                raise
            finally:
                conn.close()

    def get_historical_cost_per_packet(self) -> float:
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT
                    (SELECT COALESCE(SUM(cost_usd), 0.0)
                     FROM telemetry
                     WHERE run_id IN (
                         SELECT DISTINCT run_id FROM packets WHERE status IN ('completed', 'integrated')
                     )) AS total_cost,
                    (SELECT COUNT(*) FROM packets WHERE status IN ('completed', 'integrated')) AS done_packets
                """
            ).fetchone()
            if row is None or int(row["done_packets"] or 0) <= 0:
                return 0.0
            return float(row["total_cost"] or 0.0) / float(row["done_packets"])
        finally:
            conn.close()

    def build_finops_payload(self, run_id: str) -> dict[str, Any]:
        packets = self.list_packets(run_id, include_manifests=False)
        conn = self._connect()
        try:
            child_rows = conn.execute(
                "SELECT * FROM child_sessions WHERE run_id=? ORDER BY started_at ASC",
                (run_id,),
            ).fetchall()
            tele_rows = conn.execute(
                """
                SELECT t.*, COALESCE(NULLIF(cs.role, ''), 'coordinator') AS role
                FROM telemetry t
                LEFT JOIN child_sessions cs ON cs.child_session_id = t.session_id
                WHERE t.run_id=?
                ORDER BY t.created_at ASC
                """,
                (run_id,),
            ).fetchall()
        finally:
            conn.close()
        return swarm_finops.compute_finops_summary(
            packets,
            [dict(r) for r in child_rows],
            historical_cost_per_packet=self.get_historical_cost_per_packet(),
            telemetry_rows=[dict(r) for r in tele_rows],
        )

    # --- Packets ---

    def add_packets(self, run_id: str, packets: Sequence[Mapping[str, Any]]) -> list[str]:
        now = time.time()
        created_ids: list[str] = []
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                for idx, pkt in enumerate(packets):
                    pid = str(pkt.get("packet_id") or f"{run_id}-p{idx + 1}")
                    wid = str(pkt.get("worker_id") or f"w{idx + 1}")
                    conn.execute(
                        """
                        INSERT INTO packets(
                            packet_id, run_id, worker_id, role, goal, status,
                            owned_paths_json, read_only_paths_json,
                            depends_on_json, wave, packet_kind,
                            rubric_json, retry_count,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            pid,
                            run_id,
                            wid,
                            str(pkt.get("role") or "worker"),
                            str(pkt.get("goal") or ""),
                            _json_dumps(list(pkt.get("owned_paths") or ())),
                            _json_dumps(list(pkt.get("read_only_paths") or ())),
                            _json_dumps(list(pkt.get("depends_on") or ())),
                            int(pkt.get("wave") or 0),
                            str(pkt.get("packet_kind") or "work"),
                            _json_dumps(pkt.get("rubric") or {}),
                            int(pkt.get("retry_count") or 0),
                            now,
                            now,
                        ),
                    )
                    created_ids.append(pid)
                conn.execute("UPDATE runs SET updated_at=? WHERE run_id=?", (now, run_id))
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
        return created_ids

    _PACKET_SUMMARY_COLS = (
        "packet_id, run_id, worker_id, role, goal, status, "
        "owned_paths_json, read_only_paths_json, depends_on_json, wave, packet_kind, "
        "rubric_json, verify_verdict_json, retry_count, "
        "workspace_path, branch_name, "
        "route_backend, route_label, model, provider, fallback_activated, "
        "refused, error, tokens_saved, duration_ms, started_at, finished_at, created_at, updated_at"
    )

    @staticmethod
    def _hydrate_packet_row(row: sqlite3.Row, *, include_manifests: bool = True) -> dict[str, Any]:
        item = dict(row)
        item["owned_paths"] = _json_loads(item.pop("owned_paths_json", "[]"), [])
        item["read_only_paths"] = _json_loads(item.pop("read_only_paths_json", "[]"), [])
        item["depends_on"] = _json_loads(item.pop("depends_on_json", "[]"), [])
        item["rubric"] = _json_loads(item.pop("rubric_json", "{}"), {})
        item["verify_verdict"] = _json_loads(item.pop("verify_verdict_json", "{}"), {})
        item["retry_count"] = int(item.get("retry_count") or 0)
        item["wave"] = int(item.get("wave") or 0)
        item["packet_kind"] = str(item.get("packet_kind") or "work")
        item["started_at"] = float(item.get("started_at") or 0.0)
        item["finished_at"] = float(item.get("finished_at") or 0.0)
        if include_manifests:
            item["result"] = _json_loads(item.pop("result_json", "{}"), {})
            item["pre_manifest"] = _json_loads(item.pop("pre_manifest_json", "{}"), {})
            item["post_manifest"] = _json_loads(item.pop("post_manifest_json", "{}"), {})
        else:
            item.pop("result_json", None)
            item.pop("pre_manifest_json", None)
            item.pop("post_manifest_json", None)
            item["result"] = {}
            item["pre_manifest"] = {}
            item["post_manifest"] = {}
        item["fallback_activated"] = bool(item.get("fallback_activated"))
        item["refused"] = bool(item.get("refused"))
        return item

    def list_packets(self, run_id: str, *, include_manifests: bool = True) -> list[dict[str, Any]]:
        cols = "*" if include_manifests else self._PACKET_SUMMARY_COLS
        conn = self._connect()
        try:
            rows = conn.execute(
                f"SELECT {cols} FROM packets WHERE run_id=? ORDER BY created_at ASC, packet_id ASC",
                (run_id,),
            ).fetchall()
            return [self._hydrate_packet_row(row, include_manifests=include_manifests) for row in rows]
        finally:
            conn.close()

    def get_packet(
        self,
        run_id: str,
        packet_or_worker_id: str,
        *,
        include_manifests: bool = True,
    ) -> dict[str, Any] | None:
        cols = "*" if include_manifests else self._PACKET_SUMMARY_COLS
        conn = self._connect()
        try:
            row = conn.execute(
                f"SELECT {cols} FROM packets WHERE run_id=? AND (packet_id=? OR worker_id=?) "
                "ORDER BY created_at ASC, packet_id ASC LIMIT 1",
                (run_id, packet_or_worker_id, packet_or_worker_id),
            ).fetchone()
            if row is None:
                return None
            return self._hydrate_packet_row(row, include_manifests=include_manifests)
        finally:
            conn.close()

    def update_packet(self, packet_id: str, **fields: Any) -> bool:
        now = time.time()
        column_map: dict[str, str] = {
            "status": "status",
            "workspace_path": "workspace_path",
            "branch_name": "branch_name",
            "route_backend": "route_backend",
            "route_label": "route_label",
            "model": "model",
            "provider": "provider",
            "fallback_activated": "fallback_activated",
            "refused": "refused",
            "error": "error",
            "tokens_saved": "tokens_saved",
            "duration_ms": "duration_ms",
            "started_at": "started_at",
            "finished_at": "finished_at",
            "wave": "wave",
            "packet_kind": "packet_kind",
            "depends_on": "depends_on_json",
            "rubric": "rubric_json",
            "verify_verdict": "verify_verdict_json",
            "retry_count": "retry_count",
            "result": "result_json",
            "pre_manifest": "pre_manifest_json",
            "post_manifest": "post_manifest_json",
        }
        clauses = ["updated_at=?"]
        params: list[Any] = [now]
        for key, value in fields.items():
            col = column_map.get(key)
            if col is None:
                continue
            if col.endswith("_json"):
                params.append(_json_dumps(value))
            elif col in {"fallback_activated", "refused"}:
                params.append(1 if value else 0)
            else:
                params.append(value)
            clauses.append(f"{col}=?")
        params.append(packet_id)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    f"UPDATE packets SET {', '.join(clauses)} WHERE packet_id=?",
                    tuple(params),
                )
                conn.execute("COMMIT")
                return cur.rowcount > 0
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    # --- Child Sessions & Telemetry ---

    def record_child_started(
        self,
        *,
        child_session_id: str,
        parent_session_id: str,
        child_subagent_id: str,
        role: str,
        run_id: str = "",
        worker_id: str = "",
        packet_id: str = "",
    ) -> None:
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    INSERT INTO child_sessions(
                        child_session_id, run_id, parent_session_id, worker_id, packet_id,
                        child_subagent_id, role, status, started_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?)
                    ON CONFLICT(child_session_id) DO UPDATE SET
                        run_id=CASE WHEN excluded.run_id != '' THEN excluded.run_id ELSE child_sessions.run_id END,
                        worker_id=CASE WHEN excluded.worker_id != '' THEN excluded.worker_id ELSE child_sessions.worker_id END,
                        packet_id=CASE WHEN excluded.packet_id != '' THEN excluded.packet_id ELSE child_sessions.packet_id END,
                        child_subagent_id=excluded.child_subagent_id,
                        status='running'
                    """,
                    (
                        child_session_id,
                        run_id,
                        parent_session_id,
                        worker_id,
                        packet_id,
                        child_subagent_id,
                        role,
                        now,
                    ),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def update_child_spin(
        self,
        child_session_id: str,
        *,
        distinct_steps: int,
        last_tool_fp: str,
        repeat_fp_count: int,
        recent_fps_json: str | None = None,
        stagnation_steps: int | None = None,
        spin_kind: str | None = None,
    ) -> None:
        """Persist zero-progress spin detector and step-recitation counters on child_sessions."""
        if not child_session_id:
            return
        sets = ["distinct_steps=?", "last_tool_fp=?", "repeat_fp_count=?"]
        params: list[Any] = [
            max(0, int(distinct_steps)),
            str(last_tool_fp or ""),
            max(0, int(repeat_fp_count)),
        ]
        if recent_fps_json is not None:
            sets.append("recent_fps_json=?")
            params.append(str(recent_fps_json))
        if stagnation_steps is not None:
            sets.append("stagnation_steps=?")
            params.append(max(0, int(stagnation_steps)))
        if spin_kind is not None:
            sets.append("spin_kind=?")
            params.append(str(spin_kind))
        params.append(child_session_id)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    f"UPDATE child_sessions SET {', '.join(sets)} WHERE child_session_id=?",
                    tuple(params),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def record_child_stopped(
        self,
        *,
        child_session_id: str,
        status: str,
        duration_ms: int,
    ) -> None:
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "UPDATE child_sessions SET status=?, duration_ms=?, stopped_at=? WHERE child_session_id=?",
                    (status or "completed", max(0, int(duration_ms)), now, child_session_id),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def get_child_session(self, child_session_id: str) -> dict[str, Any] | None:
        if not child_session_id:
            return None
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM child_sessions WHERE child_session_id=?", (child_session_id,)
            ).fetchone()
            return dict(row) if row is not None else None
        finally:
            conn.close()

    def record_api_telemetry(
        self,
        *,
        run_id: str,
        session_id: str,
        model: str,
        provider: str,
        prompt_tokens: int,
        cached_tokens: int,
        completion_tokens: int,
        cost_usd: float,
    ) -> None:
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    INSERT INTO telemetry(
                        run_id, session_id, model, provider,
                        prompt_tokens, cached_tokens, completion_tokens, cost_usd, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        session_id,
                        model,
                        provider,
                        max(0, int(prompt_tokens)),
                        max(0, int(cached_tokens)),
                        max(0, int(completion_tokens)),
                        float(cost_usd),
                        now,
                    ),
                )
                conn.execute(
                    """
                    UPDATE child_sessions
                    SET model=CASE WHEN ?!='' THEN ? ELSE model END,
                        provider=CASE WHEN ?!='' THEN ? ELSE provider END,
                        prompt_tokens=prompt_tokens+?,
                        cached_tokens=cached_tokens+?,
                        completion_tokens=completion_tokens+?,
                        cost_usd=cost_usd+?
                    WHERE child_session_id=?
                    """,
                    (
                        model,
                        model,
                        provider,
                        provider,
                        max(0, int(prompt_tokens)),
                        max(0, int(cached_tokens)),
                        max(0, int(completion_tokens)),
                        float(cost_usd),
                        session_id,
                    ),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    # --- Circuit Breaker ---

    def get_circuit_breaker(self, run_id: str) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM circuit_breaker WHERE run_id=?", (run_id,)
            ).fetchone()
            if row is None:
                return {
                    "tripped": False,
                    "category": "",
                    "reason": "",
                    "retry_after_s": 0.0,
                    "retry_after_until": 0.0,
                    "adaptive_concurrency": swarm_config.DEFAULT_MAX_CONCURRENT_CHILDREN,
                    "consecutive_failures": 0,
                    "consecutive_successes": 0,
                }
            keys = set(row.keys())
            raw_adaptive = row["adaptive_concurrency"]
            raw_until = row["retry_after_until"] if "retry_after_until" in keys else 0.0
            return {
                "tripped": bool(row["tripped"]),
                "category": str(row["category"] or ""),
                "reason": str(row["reason"] or ""),
                "retry_after_s": float(row["retry_after_s"] or 0.0),
                "retry_after_until": float(raw_until) if raw_until is not None else 0.0,
                "adaptive_concurrency": int(raw_adaptive) if raw_adaptive is not None else 1,
                "consecutive_failures": int(row["consecutive_failures"] or 0),
                "consecutive_successes": int(row["consecutive_successes"] or 0),
            }
        finally:
            conn.close()

    def save_circuit_breaker(self, run_id: str, state: Mapping[str, Any]) -> None:
        now = time.time()
        raw_adaptive = state.get("adaptive_concurrency")
        adaptive_val = int(raw_adaptive) if raw_adaptive is not None else 1
        raw_until = state.get("retry_after_until")
        until_val = float(raw_until) if raw_until is not None else 0.0
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    INSERT INTO circuit_breaker(
                        run_id, tripped, category, reason, retry_after_s, retry_after_until,
                        adaptive_concurrency, consecutive_failures, consecutive_successes, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(run_id) DO UPDATE SET
                        tripped=excluded.tripped,
                        category=excluded.category,
                        reason=excluded.reason,
                        retry_after_s=excluded.retry_after_s,
                        retry_after_until=excluded.retry_after_until,
                        adaptive_concurrency=excluded.adaptive_concurrency,
                        consecutive_failures=excluded.consecutive_failures,
                        consecutive_successes=excluded.consecutive_successes,
                        updated_at=excluded.updated_at
                    """,
                    (
                        run_id,
                        1 if state.get("tripped") else 0,
                        str(state.get("category") or ""),
                        str(state.get("reason") or ""),
                        float(state.get("retry_after_s") or 0.0),
                        until_val,
                        adaptive_val,
                        int(state.get("consecutive_failures") or 0),
                        int(state.get("consecutive_successes") or 0),
                        now,
                    ),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    # --- Dashboard REST JSON State Snapshot ---

    def build_state_payload(
        self,
        *,
        run_id: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Build the canonical v1.0.0 REST /state JSON contract shared with Desktop UI."""
        run = self.get_run(run_id) if run_id else self.get_latest_run(session_id)
        plugin_version = swarm_config.read_plugin_version()
        if run is None:
            return {
                "ok": True,
                "api_version": API_VERSION,
                "plugin_version": plugin_version,
                "run": None,
                "scaling": {
                    "active_workers": 0,
                    "max_concurrent_children": swarm_config.DEFAULT_MAX_CONCURRENT_CHILDREN,
                    "mode": "flat",
                    "tier_count": 1,
                    "leads": 0,
                    "workers_per_lead": 0,
                    "source": "hermes_default",
                },
                "workspace": {
                    "mode": "non_git_workspace",
                    "configured_mode": "auto",
                    "root": "",
                    "is_git_repo": False,
                    "conflicts": [],
                    "conflict_count": 0,
                    "scope_healthy": True,
                },
                "workers": [],
                "telemetry": {
                    "cache_hit_pct": 0.0,
                    "yield_tokens_saved": 0,
                    "api_calls": 0,
                    "prompt_tokens": 0,
                    "cached_tokens": 0,
                    "completion_tokens": 0,
                    "total_cost_usd": 0.0,
                    "prefix_sha256": "",
                    "prefix_invariant": True,
                },
                "circuit_breaker": {
                    "tripped": False,
                    "category": "",
                    "reason": "",
                    "retry_after_s": 0.0,
                    "retry_after_until": 0.0,
                    "adaptive_concurrency": swarm_config.DEFAULT_MAX_CONCURRENT_CHILDREN,
                },
            }

        rid = str(run["run_id"])
        packets = self.list_packets(rid, include_manifests=False)
        cb = self.get_circuit_breaker(rid)

        conn = self._connect()
        try:
            tele_row = conn.execute(
                """
                SELECT
                    COUNT(*) AS api_calls,
                    COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                    COALESCE(SUM(cached_tokens), 0) AS cached_tokens,
                    COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                    COALESCE(SUM(cost_usd), 0.0) AS total_cost_usd
                FROM telemetry WHERE run_id=?
                """,
                (rid,),
            ).fetchone()
            worker_tele_rows = conn.execute(
                """
                SELECT
                    cs.worker_id AS worker_id,
                    COALESCE(SUM(cs.prompt_tokens), 0) AS prompt_tokens,
                    COALESCE(SUM(cs.cached_tokens), 0) AS cached_tokens,
                    COALESCE(SUM(cs.completion_tokens), 0) AS completion_tokens,
                    COALESCE(SUM(cs.cost_usd), 0.0) AS cost_usd,
                    COALESCE(SUM(t.step_count), 0) AS steps
                FROM child_sessions cs
                LEFT JOIN (
                    SELECT session_id, COUNT(*) AS step_count
                    FROM telemetry
                    WHERE run_id=?
                    GROUP BY session_id
                ) t ON t.session_id = cs.child_session_id
                WHERE cs.run_id=? AND cs.worker_id != ''
                GROUP BY cs.worker_id
                """,
                (rid, rid),
            ).fetchall()
            child_rows = (
                conn.execute(
                    "SELECT * FROM child_sessions WHERE run_id=? ORDER BY started_at ASC",
                    (rid,),
                ).fetchall()
                if not packets
                else []
            )
        finally:
            conn.close()

        worker_tele_by_id = {str(r["worker_id"]): dict(r) for r in worker_tele_rows}
        api_calls = int(tele_row["api_calls"]) if tele_row else 0
        prompt_tok = int(tele_row["prompt_tokens"]) if tele_row else 0
        cached_tok = int(tele_row["cached_tokens"]) if tele_row else 0
        completion_tok = int(tele_row["completion_tokens"]) if tele_row else 0
        total_cost = round(float(tele_row["total_cost_usd"]), 6) if tele_row else 0.0
        cache_hit_pct = round((cached_tok / prompt_tok) * 100.0, 2) if prompt_tok > 0 else 0.0

        workers: list[dict[str, Any]] = []
        active_workers = 0
        completed_packets = 0
        failed_packets = 0
        yield_tokens_saved = 0

        for pkt in packets:
            st = str(pkt["status"])
            if st in {"running", "dispatched"}:
                active_workers += 1
            elif st in {"completed", "integrated"}:
                completed_packets += 1
            elif st in {"failed", "refused", "blocked"}:
                failed_packets += 1
            saved = int(pkt.get("tokens_saved") or 0)
            yield_tokens_saved += saved
            wid = str(pkt["worker_id"])
            wt = worker_tele_by_id.get(wid)
            w_prompt = int(wt["prompt_tokens"]) if wt else 0
            w_cached = int(wt["cached_tokens"]) if wt else 0
            w_completion = int(wt["completion_tokens"]) if wt else 0
            w_steps = int(wt["steps"]) if wt else 0
            w_cache_pct = round((w_cached / w_prompt) * 100.0, 2) if w_prompt > 0 else 0.0
            workers.append(
                {
                    "id": wid,
                    "packet_id": str(pkt["packet_id"]),
                    "role": str(pkt["role"]),
                    "status": st,
                    "route": str(pkt.get("route_label") or ""),
                    "backend": str(pkt.get("route_backend") or ""),
                    "model": str(pkt.get("model") or ""),
                    "provider": str(pkt.get("provider") or ""),
                    "fallback_activated": bool(pkt.get("fallback_activated")),
                    "refused": bool(pkt.get("refused")),
                    "tokens_saved": saved,
                    "steps": w_steps,
                    "prompt_tokens": w_prompt,
                    "cached_tokens": w_cached,
                    "completion_tokens": w_completion,
                    "cache_hit_pct": w_cache_pct,
                    "duration_ms": int(pkt.get("duration_ms") or 0),
                    "branch": str(pkt.get("branch_name") or ""),
                    "wave": int(pkt.get("wave") or 0),
                    "depends_on": list(pkt.get("depends_on") or ()),
                    "packet_kind": str(pkt.get("packet_kind") or "work"),
                    "started_at": float(pkt.get("started_at") or 0.0),
                    "finished_at": float(pkt.get("finished_at") or 0.0),
                }
            )

        # Include live child sessions if no packets exist yet
        if not workers and child_rows:
            for row in child_rows:
                st = str(row["status"] or "running")
                if st == "running":
                    active_workers += 1
                workers.append(
                    {
                        "id": str(row["worker_id"] or row["child_subagent_id"] or row["child_session_id"]),
                        "packet_id": "",
                        "role": str(row["role"] or "worker"),
                        "status": st,
                        "route": str(row["route_label"] or ""),
                        "backend": "",
                        "model": str(row["model"] or ""),
                        "provider": str(row["provider"] or ""),
                        "fallback_activated": False,
                        "refused": False,
                        "tokens_saved": 0,
                        "duration_ms": int(row["duration_ms"] or 0),
                        "branch": "",
                    }
                )

        conflicts = _json_loads(str(run.get("conflicts_json") or "[]"), [])
        conflict_count = len(conflicts) if isinstance(conflicts, list) else int(conflicts or 0)
        refusal_resolution = _json_loads(str(run.get("refusal_resolution_json") or "{}"), {})
        outbox_pending = self.list_outbox_items(rid, status="pending")
        outbox_all = self.list_outbox_items(rid)
        outbox_recent = [x for x in outbox_all if x.get("status") != "pending"][-20:]
        outbox_approved_count = sum(1 for x in outbox_all if x.get("status") == "approved")
        payload: dict[str, Any] = {
            "ok": True,
            "api_version": API_VERSION,
            "plugin_version": plugin_version,
            "run": {
                "id": rid,
                "run_id": rid,
                "session_id": str(run["session_id"]),
                "goal": str(run["goal"]),
                "status": str(run["status"]),
                "created_at": float(run["created_at"]),
                "updated_at": float(run["updated_at"]),
                "total_packets": len(packets),
                "packet_count": len(packets),
                "completed_packets": completed_packets,
                "failed_packets": failed_packets,
                "depth": int(run["depth"]),
                "max_swarm_depth": int(run["max_swarm_depth"]),
                "max_total_packets": int(run["max_total_packets"]),
                "packet_timeout_s": int(run["packet_timeout_s"]),
                "budget_directive": str(run.get("budget_directive") or ""),
                "posture": str(run.get("posture") or "standard"),
                "undo_status": str(run.get("undo_status") or "none"),
                "outbox_pending_count": len(outbox_pending),
                "outbox_approved_count": outbox_approved_count,
            },
            "outbox_pending": outbox_pending,
            "outbox_recent": outbox_recent,
            "scaling": {
                "active_workers": active_workers,
                "max_concurrent_children": int(run["max_concurrent_children"]),
                "mode": str(run["scaling_mode"]),
                "tier_count": int(run["tier_count"]),
                "leads": int(run["lead_count"]),
                "workers_per_lead": int(run["workers_per_lead"]),
                "source": str(run["concurrency_source"]),
            },
            "workspace": {
                "mode": str(run["workspace_mode"]),
                "effective_mode": str(run["effective_workspace_mode"]),
                "configured_mode": str(run["configured_workspace_mode"]),
                "root": str(run["project_root"]),
                "is_git_repo": bool(run["is_git_repo"]),
                "conflicts": conflicts,
                "conflict_count": conflict_count,
                "scope_healthy": bool(run["scope_healthy"]) and not bool(conflicts),
            },
            "workers": workers,
            "telemetry": {
                "cache_hit_pct": cache_hit_pct,
                "yield_tokens_saved": yield_tokens_saved,
                "api_calls": api_calls,
                "prompt_tokens": prompt_tok,
                "cached_tokens": cached_tok,
                "completion_tokens": completion_tok,
                "total_cost_usd": total_cost,
                "prefix_sha256": str(run.get("prefix_sha256") or ""),
                "prefix_invariant": bool(run.get("prefix_invariant", 1)),
            },
            "circuit_breaker": {
                "tripped": bool(cb["tripped"]),
                "category": str(cb["category"]),
                "reason": str(cb["reason"]),
                "retry_after_s": float(cb["retry_after_s"]),
                "retry_after_until": float(cb.get("retry_after_until") or 0.0),
                "adaptive_concurrency": int(cb["adaptive_concurrency"]),
            },
        }
        if isinstance(refusal_resolution, dict) and refusal_resolution.get("action") in {
            "retry_default_route",
            "error",
        }:
            payload["refusal_resolution"] = refusal_resolution
        return payload


_MAX_CACHED_STORES = 16
_STORE_CACHE_LOCK = threading.Lock()
_STORE_CACHE: OrderedDict[Path, SwarmStore] = OrderedDict()


def get_store(services: Services) -> SwarmStore:
    """Return the profile-scoped SwarmStore under services.data_dir/swarm.db."""
    key = services.data_dir.resolve()
    with _STORE_CACHE_LOCK:
        existing = _STORE_CACHE.get(key)
        if existing is not None:
            _STORE_CACHE.move_to_end(key)
            existing._services = services
            return existing
        store = SwarmStore(key / "swarm.db", services=services)
        _STORE_CACHE[key] = store
        while len(_STORE_CACHE) > _MAX_CACHED_STORES:
            _evicted_key, evicted = _STORE_CACHE.popitem(last=False)
            evicted.close()
        return store


def release_store(data_dir: Path) -> None:
    """Evict and close a profile's cached SwarmStore on plugin unload."""
    key = data_dir.resolve()
    with _STORE_CACHE_LOCK:
        store = _STORE_CACHE.pop(key, None)
        if store is not None:
            store.close()

