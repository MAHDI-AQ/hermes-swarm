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

from . import swarm_config

SCHEMA_VERSION = 1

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

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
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
                cb_cols = {
                    str(row["name"])
                    for row in conn.execute("PRAGMA table_info(circuit_breaker)").fetchall()
                }
                if "retry_after_until" not in cb_cols:
                    conn.execute(
                        "ALTER TABLE circuit_breaker ADD COLUMN retry_after_until REAL NOT NULL DEFAULT 0.0"
                    )
                run_cols = {
                    str(row["name"])
                    for row in conn.execute("PRAGMA table_info(runs)").fetchall()
                }
                if "refusal_resolution_json" not in run_cols:
                    conn.execute(
                        "ALTER TABLE runs ADD COLUMN refusal_resolution_json TEXT NOT NULL DEFAULT '{}'"
                    )
            finally:
                conn.close()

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
    ) -> str:
        rid = run_id or f"run-{uuid.uuid4().hex[:10]}"
        now = time.time()
        scope_healthy = 0 if conflicts else 1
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
                        created_at, updated_at
                    ) VALUES (?, ?, ?, 'planned', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)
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
                conn.execute(f"DELETE FROM telemetry WHERE run_id IN ({placeholders})", victims)
                conn.execute(f"DELETE FROM child_sessions WHERE run_id IN ({placeholders})", victims)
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
                            owned_paths_json, read_only_paths_json, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?)
                        """,
                        (
                            pid,
                            run_id,
                            wid,
                            str(pkt.get("role") or "worker"),
                            str(pkt.get("goal") or ""),
                            _json_dumps(list(pkt.get("owned_paths") or ())),
                            _json_dumps(list(pkt.get("read_only_paths") or ())),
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
        "owned_paths_json, read_only_paths_json, workspace_path, branch_name, "
        "route_backend, route_label, model, provider, fallback_activated, "
        "refused, error, tokens_saved, duration_ms, created_at, updated_at"
    )

    @staticmethod
    def _hydrate_packet_row(row: sqlite3.Row, *, include_manifests: bool = True) -> dict[str, Any]:
        item = dict(row)
        item["owned_paths"] = _json_loads(item.pop("owned_paths_json", "[]"), [])
        item["read_only_paths"] = _json_loads(item.pop("read_only_paths_json", "[]"), [])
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
    ) -> None:
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    INSERT INTO child_sessions(
                        child_session_id, run_id, parent_session_id, worker_id,
                        child_subagent_id, role, status, started_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'running', ?)
                    ON CONFLICT(child_session_id) DO UPDATE SET
                        run_id=CASE WHEN excluded.run_id != '' THEN excluded.run_id ELSE child_sessions.run_id END,
                        child_subagent_id=excluded.child_subagent_id,
                        status='running'
                    """,
                    (child_session_id, run_id, parent_session_id, worker_id, child_subagent_id, role, now),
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
                "api_version": SCHEMA_VERSION,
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
        payload: dict[str, Any] = {
            "ok": True,
            "api_version": SCHEMA_VERSION,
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
            },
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
            return existing
        store = SwarmStore(key / "swarm.db")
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

