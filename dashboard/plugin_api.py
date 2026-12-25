"""Standalone pure-REST JSON dashboard backend for hermes-swarm.

Mounted at /api/plugins/hermes-swarm with buffered JSON endpoints (/state, /runs, /control)
for full plugins.isolation: host compatibility.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from hermes_sdk.services import DashboardServices, configure_sqlite

API_VERSION = 1
DEFAULT_MAX_CONCURRENT_CHILDREN = 10
_FALLBACK_VERSION = "0.0.0-unknown"
_YAML_VERSION_RE = re.compile(r'^\s*version:\s*["\']?([^"\'\r\n#]+)["\']?', re.MULTILINE)
_VALID_CONTROL_ACTIONS: frozenset[str] = frozenset({"pause", "resume", "stop", "reset_breaker"})


def _read_plugin_version() -> str:
    manifest = Path(__file__).resolve().parents[1] / "plugin.yaml"
    try:
        text = manifest.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return _FALLBACK_VERSION
    match = _YAML_VERSION_RE.search(text)
    return match.group(1).strip() if match and match.group(1).strip() else _FALLBACK_VERSION


def _json_loads(text: str | None, default: Any) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return default


def _empty_state() -> dict[str, Any]:
    return {
        "ok": True,
        "api_version": API_VERSION,
        "plugin_version": _read_plugin_version(),
        "run": None,
        "scaling": {
            "active_workers": 0,
            "max_concurrent_children": DEFAULT_MAX_CONCURRENT_CHILDREN,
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
            "adaptive_concurrency": DEFAULT_MAX_CONCURRENT_CHILDREN,
        },
    }


def _open_db(db_path: Path, *, read_only: bool = True) -> sqlite3.Connection | None:
    if not db_path.is_file():
        return None
    if read_only:
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        return conn
    conn = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        configure_sqlite(conn, label="swarm.db")
    except (ImportError, ModuleNotFoundError, RuntimeError, sqlite3.OperationalError):
        pass
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _read_state_from_db(
    db_path: Path,
    *,
    run_id: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    conn = _open_db(db_path, read_only=True)
    if conn is None:
        return _empty_state()
    try:
        run_row: sqlite3.Row | None = None
        if run_id:
            run_row = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        elif session_id:
            run_row = conn.execute(
                "SELECT * FROM runs WHERE session_id=? ORDER BY updated_at DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        else:
            run_row = conn.execute("SELECT * FROM runs ORDER BY updated_at DESC LIMIT 1").fetchone()
        if run_row is None:
            return _empty_state()

        rid = str(run_row["run_id"])
        packet_rows = conn.execute(
            """
            SELECT
                packet_id, worker_id, role, status,
                route_label, route_backend, model, provider,
                fallback_activated, refused, tokens_saved,
                duration_ms, branch_name
            FROM packets
            WHERE run_id=?
            ORDER BY created_at ASC, packet_id ASC
            """,
            (rid,),
        ).fetchall()
        cb_row = conn.execute("SELECT * FROM circuit_breaker WHERE run_id=?", (rid,)).fetchone()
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
        worker_tele_by_id: dict[str, dict[str, Any]] = {}
        try:
            wt_rows = conn.execute(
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
            worker_tele_by_id = {str(r["worker_id"]): dict(r) for r in wt_rows}
        except sqlite3.Error:
            worker_tele_by_id = {}
    except sqlite3.Error:
        return _empty_state()
    finally:
        conn.close()

    workers: list[dict[str, Any]] = []
    active_workers = 0
    completed_packets = 0
    failed_packets = 0
    yield_tokens_saved = 0

    for pkt in packet_rows:
        st = str(pkt["status"])
        if st in {"running", "dispatched"}:
            active_workers += 1
        elif st in {"completed", "integrated"}:
            completed_packets += 1
        elif st in {"failed", "refused", "blocked"}:
            failed_packets += 1
        saved = int(pkt["tokens_saved"] or 0)
        yield_tokens_saved += saved
        route_label = str(pkt["route_label"] or "")
        route_backend = str(pkt["route_backend"] or "")
        model_val = str(pkt["model"] or "")
        provider_val = str(pkt["provider"] or "")
        fallback_val = bool(pkt["fallback_activated"])
        refused_val = bool(pkt["refused"])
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
                "route": {
                    "name": route_label,
                    "label": route_label,
                    "backend": route_backend,
                    "model": model_val,
                    "provider": provider_val,
                    "fallback_activated": fallback_val,
                    "refused": refused_val,
                },
                "route_label": route_label,
                "backend": route_backend,
                "model": model_val,
                "provider": provider_val,
                "fallback_activated": fallback_val,
                "refused": refused_val,
                "tokens_saved": saved,
                "steps": w_steps,
                "prompt_tokens": w_prompt,
                "cached_tokens": w_cached,
                "completion_tokens": w_completion,
                "cache_hit_pct": w_cache_pct,
                "duration_ms": int(pkt["duration_ms"] or 0),
                "branch": str(pkt["branch_name"] or ""),
            }
        )

    api_calls = int(tele_row["api_calls"]) if tele_row else 0
    prompt_tok = int(tele_row["prompt_tokens"]) if tele_row else 0
    cached_tok = int(tele_row["cached_tokens"]) if tele_row else 0
    completion_tok = int(tele_row["completion_tokens"]) if tele_row else 0
    total_cost = round(float(tele_row["total_cost_usd"]), 6) if tele_row else 0.0
    cache_hit_pct = round((cached_tok / prompt_tok) * 100.0, 2) if prompt_tok > 0 else 0.0
    conflicts = _json_loads(str(run_row["conflicts_json"] or "[]"), [])
    conflict_count = len(conflicts) if isinstance(conflicts, list) else int(conflicts or 0)

    cb_tripped = bool(cb_row["tripped"]) if cb_row else False
    cb_category = str(cb_row["category"] or "") if cb_row else ""
    cb_reason = str(cb_row["reason"] or "") if cb_row else ""
    cb_retry_after_s = float(cb_row["retry_after_s"] or 0.0) if cb_row else 0.0
    cb_keys = set(cb_row.keys()) if cb_row else set()
    cb_retry_until = (
        float(cb_row["retry_after_until"] or 0.0)
        if cb_row and "retry_after_until" in cb_keys
        else 0.0
    )
    if cb_tripped and cb_category == "transient_capacity" and cb_retry_until > 0:
        remaining = cb_retry_until - time.time()
        if remaining <= 0:
            cb_tripped = False
            cb_retry_after_s = 0.0
        else:
            cb_retry_after_s = round(remaining, 3)

    if cb_row is not None and cb_row["adaptive_concurrency"] is not None:
        cb_adaptive = int(cb_row["adaptive_concurrency"])
    else:
        cb_adaptive = int(run_row["max_concurrent_children"])

    return {
        "ok": True,
        "api_version": API_VERSION,
        "plugin_version": _read_plugin_version(),
        "run": {
            "id": rid,
            "run_id": rid,
            "session_id": str(run_row["session_id"]),
            "goal": str(run_row["goal"]),
            "status": str(run_row["status"]),
            "created_at": float(run_row["created_at"]),
            "updated_at": float(run_row["updated_at"]),
            "total_packets": len(packet_rows),
            "packet_count": len(packet_rows),
            "completed_packets": completed_packets,
            "failed_packets": failed_packets,
            "depth": int(run_row["depth"]),
            "max_swarm_depth": int(run_row["max_swarm_depth"]),
            "max_total_packets": int(run_row["max_total_packets"]),
            "packet_timeout_s": int(run_row["packet_timeout_s"]),
            "budget_directive": str(run_row["budget_directive"] or ""),
        },
        "scaling": {
            "active_workers": active_workers,
            "max_concurrent_children": int(run_row["max_concurrent_children"]),
            "mode": str(run_row["scaling_mode"]),
            "tier_count": int(run_row["tier_count"]),
            "leads": int(run_row["lead_count"]),
            "workers_per_lead": int(run_row["workers_per_lead"]),
            "source": str(run_row["concurrency_source"]),
        },
        "workspace": {
            "mode": str(run_row["workspace_mode"]),
            "effective_mode": str(run_row["effective_workspace_mode"]),
            "configured_mode": str(run_row["configured_workspace_mode"]),
            "root": str(run_row["project_root"]),
            "is_git_repo": bool(run_row["is_git_repo"]),
            "conflicts": conflicts,
            "conflict_count": conflict_count,
            "scope_healthy": bool(run_row["scope_healthy"]) and not bool(conflicts),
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
            "prefix_sha256": str(run_row["prefix_sha256"] or ""),
            "prefix_invariant": bool(run_row["prefix_invariant"]),
        },
        "circuit_breaker": {
            "tripped": cb_tripped,
            "category": cb_category,
            "reason": cb_reason,
            "retry_after_s": cb_retry_after_s,
            "retry_after_until": cb_retry_until,
            "adaptive_concurrency": cb_adaptive,
        },
    }


def _list_runs_from_db(
    db_path: Path,
    *,
    limit: int = 25,
    session_id: str | None = None,
) -> dict[str, Any]:
    conn = _open_db(db_path, read_only=True)
    if conn is None:
        return {"ok": True, "api_version": API_VERSION, "runs": [], "count": 0}
    cap = max(1, min(100, int(limit)))
    try:
        if session_id:
            rows = conn.execute(
                "SELECT run_id, session_id, goal, status, scaling_mode, workspace_mode, "
                "max_concurrent_children, created_at, updated_at "
                "FROM runs WHERE session_id=? ORDER BY updated_at DESC LIMIT ?",
                (session_id, cap),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT run_id, session_id, goal, status, scaling_mode, workspace_mode, "
                "max_concurrent_children, created_at, updated_at "
                "FROM runs ORDER BY updated_at DESC LIMIT ?",
                (cap,),
            ).fetchall()
    except sqlite3.Error:
        return {"ok": True, "api_version": API_VERSION, "runs": [], "count": 0}
    finally:
        conn.close()

    runs = [dict(r) for r in rows]
    return {"ok": True, "api_version": API_VERSION, "runs": runs, "count": len(runs)}


def _apply_control_action(
    db_path: Path,
    *,
    action: str,
    run_id: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    if action not in _VALID_CONTROL_ACTIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported action '{action}'. Allowed: {sorted(_VALID_CONTROL_ACTIONS)}",
        )
    conn = _open_db(db_path, read_only=False)
    if conn is None:
        raise HTTPException(status_code=404, detail="Swarm database has not been initialized yet")

    now = time.time()
    try:
        if run_id:
            row = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        elif session_id:
            row = conn.execute(
                "SELECT * FROM runs WHERE session_id=? ORDER BY updated_at DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        else:
            row = conn.execute("SELECT * FROM runs ORDER BY updated_at DESC LIMIT 1").fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Target swarm run not found")

        rid = str(row["run_id"])
        conn.execute("BEGIN IMMEDIATE")
        if action == "pause":
            conn.execute("UPDATE runs SET status='paused', updated_at=? WHERE run_id=?", (now, rid))
        elif action == "resume":
            cb = conn.execute("SELECT tripped, category FROM circuit_breaker WHERE run_id=?", (rid,)).fetchone()
            if cb and cb["tripped"] and cb["category"] == "billing_or_auth":
                conn.execute("ROLLBACK")
                raise HTTPException(
                    status_code=409,
                    detail="Cannot resume while billing/auth circuit breaker is OPEN; reset_breaker first.",
                )
            if row["status"] == "stopped":
                conn.execute("ROLLBACK")
                raise HTTPException(status_code=409, detail="Stopped runs cannot be resumed.")
            conn.execute("UPDATE runs SET status='running', updated_at=? WHERE run_id=?", (now, rid))
        elif action == "stop":
            conn.execute("UPDATE runs SET status='stopped', updated_at=? WHERE run_id=?", (now, rid))
        elif action == "reset_breaker":
            max_conc = int(row["max_concurrent_children"] or DEFAULT_MAX_CONCURRENT_CHILDREN)
            cb_cols = {
                str(c["name"])
                for c in conn.execute("PRAGMA table_info(circuit_breaker)").fetchall()
            }
            if "retry_after_until" in cb_cols:
                conn.execute(
                    "UPDATE circuit_breaker SET tripped=0, category='', reason='', retry_after_s=0.0, "
                    "retry_after_until=0.0, adaptive_concurrency=?, consecutive_failures=0, "
                    "consecutive_successes=0, updated_at=? WHERE run_id=?",
                    (max_conc, now, rid),
                )
            else:
                conn.execute(
                    "UPDATE circuit_breaker SET tripped=0, category='', reason='', retry_after_s=0.0, "
                    "adaptive_concurrency=?, consecutive_failures=0, consecutive_successes=0, updated_at=? "
                    "WHERE run_id=?",
                    (max_conc, now, rid),
                )
        conn.execute("COMMIT")
    except HTTPException:
        raise
    except sqlite3.Error as exc:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise HTTPException(status_code=500, detail=f"Database error: {exc}") from exc
    finally:
        conn.close()

    return _read_state_from_db(db_path, run_id=rid)


class SwarmDashboardBackend:
    """Official DashboardBackend implementation serving buffered REST JSON routes."""

    def __init__(self, *, db_path: Path | None = None) -> None:
        self._explicit_db_path = db_path

    def _resolve_db_path(self, services: DashboardServices) -> Path:
        if self._explicit_db_path is not None:
            return self._explicit_db_path
        return services.services.data_dir / "swarm.db"

    def build_router(self, services: DashboardServices) -> APIRouter:
        router = APIRouter()

        @router.api_route("/state", methods=["GET", "HEAD"])
        def get_state(
            run_id: str | None = Query(default=None),
            session_id: str | None = Query(default=None),
            session: str | None = Query(default=None),
        ) -> dict[str, Any]:
            effective_session = (
                session_id.strip()
                if isinstance(session_id, str) and session_id.strip()
                else (session.strip() if isinstance(session, str) and session.strip() else None)
            )
            db_path = self._resolve_db_path(services)
            return _read_state_from_db(db_path, run_id=run_id, session_id=effective_session)

        @router.api_route("/runs", methods=["GET", "HEAD"])
        def get_runs(
            limit: int = Query(default=25, ge=1, le=100),
            session_id: str | None = Query(default=None),
            session: str | None = Query(default=None),
        ) -> dict[str, Any]:
            effective_session = (
                session_id.strip()
                if isinstance(session_id, str) and session_id.strip()
                else (session.strip() if isinstance(session, str) and session.strip() else None)
            )
            db_path = self._resolve_db_path(services)
            return _list_runs_from_db(db_path, limit=limit, session_id=effective_session)

        @router.post("/control")
        def post_control(body: dict[str, Any]) -> dict[str, Any]:
            action = str(body.get("action") or "").strip().lower()
            run_id = str(body.get("run_id") or "").strip() or None
            session_id = (
                str(body.get("session_id") or body.get("session") or "").strip() or None
            )
            db_path = self._resolve_db_path(services)
            return _apply_control_action(
                db_path, action=action, run_id=run_id, session_id=session_id
            )

        return router


dashboard_backend = SwarmDashboardBackend()
