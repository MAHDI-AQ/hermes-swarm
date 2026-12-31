"""Standalone pure-REST JSON dashboard backend for hermes-swarm.

Mounted at /api/plugins/hermes-swarm with buffered JSON endpoints (/state, /runs, /control)
for full plugins.isolation: host compatibility.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import time
import unicodedata
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query
from hermes_sdk.services import DashboardServices, configure_sqlite

API_VERSION = 1
BOARD_API_VERSION = 3
DEFAULT_MAX_CONCURRENT_CHILDREN = 10
_FALLBACK_VERSION = "0.0.0-unknown"
_YAML_VERSION_RE = re.compile(r'^\s*version:\s*["\']?([^"\'\r\n#]+)["\']?', re.MULTILINE)
_VALID_CONTROL_ACTIONS: frozenset[str] = frozenset(
    {"pause", "resume", "stop", "reset_breaker", "undo", "approve_outbox", "dismiss_outbox"}
)
_MAX_ARTIFACT_BYTES = 65_536
_MAX_MANIFEST_BYTES = 262_144
_MAX_ITEM_IDS = 200
_MAX_NOTE_CHARS = 500
# Upper bound for the recursive parent_run_id walk used by the outbox decision
# scope. Mirrors swarm_store._OUTBOX_SCOPE_MAX_DEPTH (standalone: no plugin
# imports). Cycle-safe (UNION ALL + depth cap + dedupe) so malformed chains
# cannot loop forever; generous relative to max_swarm_depth so real pyramids
# are never truncated.
_OUTBOX_SCOPE_MAX_DEPTH = 64
_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_GIT_HEX_REF_RE = re.compile(r"[0-9a-fA-F]{7,64}")
_BUSY_TIMEOUT_MS = 10_000

_DEVICE_PREFIXES = ("\\\\?\\", "\\\\.\\", "//?/", "//./")

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]{0,32}PRIVATE KEY-----[\s\S]{0,8192}?-----END [A-Z0-9 ]{0,32}PRIVATE KEY-----"
        ),
        "<redacted>",
    ),
    (re.compile(r"(?<![A-Za-z0-9-])sk-(?:ant|proj|live|test|svcacct)?-?[A-Za-z0-9_-]{16,}\b"), "<redacted>"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{16,}\b"), "<redacted>"),
    (re.compile(r"\b(?:npm|pypi|hf)_[A-Za-z0-9_-]{16,}\b"), "<redacted>"),
    (re.compile(r"\bpypi-[A-Za-z0-9_-]{16,}\b"), "<redacted>"),
    (re.compile(r"\bglpat-[A-Za-z0-9_-]{16,}\b"), "<redacted>"),
    (re.compile(r"\bdop_v1_[A-Za-z0-9]{16,}\b"), "<redacted>"),
    (re.compile(r"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}\b"), "<redacted>"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "<redacted>"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{24,}\b"), "<redacted>"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{16,}\b"), "<redacted>"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "<redacted>"),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]{1,15}://[^/\s:@]{1,128}:)[^/\s@]{1,256}(@)"), r"\1<redacted>\2"),
    (re.compile(r"(?i)\b((?:bearer|basic)\s+)[A-Za-z0-9._\-+/=]{8,}"), r"\1<redacted>"),
    (
        re.compile(
            r"(?i)(['\"]?[A-Za-z0-9_]*(?:api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|"
            r"auth[_-]?token|bearer[_-]?token|client[_-]?secret|token|secret|password|passwd)['\"]?)"
            r"(\s*[:=]\s*['\"]?)([^'\"\r\n\s,&;}\]]{4,256})"
        ),
        r"\1\2<redacted>",
    ),
)


def _redact_text(text: str, *, limit: int = 240) -> str:
    out = str(text or "")
    if not out:
        return ""
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    if limit > 0 and len(out) > limit:
        return out[:limit]
    return out


def _safe_slug(raw: str, fallback: str = "") -> str:
    cleaned = _SAFE_SLUG_RE.sub("-", (raw or "").strip()).strip(".-")
    return cleaned[:64] or fallback


def _is_lock_error(exc: sqlite3.Error) -> bool:
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def _safe_rollback(conn: sqlite3.Connection) -> None:
    """Roll back only when a SQLite transaction is actually active."""
    if getattr(conn, "in_transaction", False):
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass


def _clean_git_env() -> dict[str, str]:
    """Scrub GIT_DIR / GIT_WORK_TREE so nested git calls target the intended repo only."""
    env = dict(os.environ)
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX"):
        env.pop(key, None)
    return env


def _win32_subprocess_kwargs() -> dict[str, Any]:
    """Return safe cross-platform subprocess kwargs (CREATE_NO_WINDOW on Windows)."""
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        if os.name == "nt":
            st = os.lstat(path)
            attrs = getattr(st, "st_file_attributes", 0)
            reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            if attrs & reparse_flag:
                return True
    except OSError:
        return False
    return False


def _normalize_rel_path(raw_path: str) -> str:
    """Validate and normalize a relative path, rejecting traversal, device prefixes, ADS, and trailing dot/space."""
    raw_nfc = unicodedata.normalize("NFC", raw_path or "")
    if not raw_nfc or "\x00" in raw_nfc:
        raise ValueError("Empty or NUL-containing path is not permitted")
    # Reject trailing whitespace/dot BEFORE stripping so Windows NTFS aliasing cannot bypass checks.
    if raw_nfc.endswith((" ", "\t")):
        raise ValueError(f"Trailing whitespace in path segment is forbidden: {raw_path}")
    text = raw_nfc.strip()
    if not text:
        raise ValueError("Empty or NUL-containing path is not permitted")
    # Reject extended/device prefixes BEFORE calling is_absolute() or stripping.
    if text.startswith(_DEVICE_PREFIXES):
        raise ValueError(f"Device/extended path prefix is forbidden: {raw_path}")
    lowered_prefix = text.replace("\\", "/").lower()
    if lowered_prefix.startswith("//?/unc/") or lowered_prefix.startswith("//./unc/"):
        raise ValueError(f"UNC device path is forbidden: {raw_path}")
    if text.startswith(("/", "\\")):
        raise ValueError(f"Rooted path is forbidden: {raw_path}")
    if Path(text).drive:
        raise ValueError(f"Drive-relative path is forbidden: {raw_path}")
    posix = text.replace("\\", "/")
    while posix.startswith("./"):
        posix = posix[2:]
    if not posix or posix == ".":
        raise ValueError(f"Relative path must name a file: {raw_path}")
    if posix.startswith("/"):
        raise ValueError(f"Rooted path is forbidden: {raw_path}")
    raw_parts = posix.split("/")
    parts: list[str] = []
    for part in raw_parts:
        if not part or part == ".":
            continue
        if part == "..":
            raise ValueError(f"Path traversal '..' is forbidden: {raw_path}")
        if ":" in part:
            raise ValueError(f"NTFS alternate data stream ':' is forbidden: {raw_path}")
        if part.endswith(".") or part.endswith(" "):
            raise ValueError(f"Trailing dot or space in path segment is forbidden: {raw_path}")
        parts.append(part)
    if not parts:
        raise ValueError(f"Relative path must name a file: {raw_path}")
    return "/".join(parts)


def _assert_safe_contained_path(root: Path, rel_path: str) -> tuple[Path, Path]:
    """Ensure neither root nor any segment of rel_path is a symlink/reparse point, and target stays inside root."""
    norm = _normalize_rel_path(rel_path)
    if _is_reparse_or_symlink(root):
        raise ValueError("Base directory is a symlink")
    resolved_root = root.resolve()
    cur = root
    for seg in norm.split("/"):
        cur = cur / seg
        if _is_reparse_or_symlink(cur):
            raise ValueError(f"Symlink segment rejected: {norm}")
    resolved_target = cur.resolve()
    if not resolved_target.is_relative_to(resolved_root):
        raise ValueError(f"Path escapes base root: {norm}")
    return cur, resolved_target


def _sha256_file_bounded(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65_536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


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


def _v3_empty_fields() -> dict[str, Any]:
    """Board API v3 keys for a state with no matching run (all containers present, never missing)."""
    return {
        "v": BOARD_API_VERSION,
        "room": None,
        "status": {
            "members_active": 0,
            "members_total": 0,
            "members_pending": 0,
            "run_status": "",
            "head_seq": 0,
            "board_head_seq": 0,
            "message_count": 0,
            "budget_frozen": False,
            "suspended": False,
            "closed": False,
        },
        "root_swarm_id": "",
        "scope_id": "",
        "scopes": [],
        "counts": {"messages": 0, "members": 0, "active": 0, "pending": 0, "steps": 0, "artifacts": 0, "outbox_pending": 0},
        "tree_counts": {"scopes": 0, "members": 0, "active": 0, "pending": 0, "messages": 0, "artifacts": 0},
        "overview": {},
        "steps": [],
        "members": [],
        "board": [],
        "messages": [],
        "board_has_older": False,
        "board_oldest_id": 0,
        "board_total": 0,
        "head_seq": 0,
        "workstreams": [],
        "graph": {"nodes": [], "edges": [], "dep_edges": [], "mode": "idle", "center_id": ""},
        "reversibility": {"undo_status": "none", "can_undo": False, "pre_integrate_ref": "", "post_integrate_ref": ""},
        "approvals": {"pending": [], "resolved": [], "pending_count": 0},
        "outbox": {"pending": [], "recent": [], "pending_count": 0, "approved_count": 0},
        "campaign": {},
        "capacity": {},
        "artifacts": [],
        "budget": {},
        "finops": {},
        "resilience": {},
        "audit": {"verified": True, "entries": 0, "anomalies": 0},
    }


def _empty_state() -> dict[str, Any]:
    return {
        **_v3_empty_fields(),
        "outbox_pending": [],
        "outbox_recent": [],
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
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
        return conn
    conn = sqlite3.connect(str(db_path), timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        configure_sqlite(conn, label="swarm.db")
    except (ImportError, ModuleNotFoundError, RuntimeError, sqlite3.OperationalError):
        pass
    conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
    return conn


def _session_id_candidates(*raw_values: str | None) -> list[str]:
    """Expand session identifiers, stripping gateway composite prefixes (e.g. agent:main:local:dm:<sid>)."""
    out: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        cleaned = val.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)

    for raw in raw_values:
        if not isinstance(raw, str):
            continue
        s = raw.strip()
        if not s:
            continue
        _add(s)
        lower = s.lower()
        dm_idx = lower.rfind(":dm:")
        if dm_idx != -1:
            _add(s[dm_idx + 4 :])
            continue
        if ":" in s:
            parts = s.split(":")
            tail = parts[-1].strip()
            if len(parts) >= 3 and tail:
                _add(tail)
    return out


_ACTIVE_RUN_ORDER_SQL = (
    "ORDER BY CASE WHEN LOWER(COALESCE(status, '')) IN ('running', 'planned', 'paused', 'integrating') "
    "THEN 0 ELSE 1 END ASC, updated_at DESC LIMIT 1"
)


def _resolve_run_row(
    conn: sqlite3.Connection,
    *,
    run_id: str | None = None,
    session_id: str | None = None,
    viewer: str | None = None,
    stored_session_id: str | None = None,
    scope_id: str | None = None,
) -> sqlite3.Row | None:
    """Lookup priority: run_id -> session -> scope_id as run -> stored/viewer session -> latest (legacy, no params)."""
    if run_id:
        return conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
    if session_id:
        sess_cands = _session_id_candidates(session_id)
        if sess_cands:
            ph = ",".join("?" for _ in sess_cands)
            return conn.execute(
                f"SELECT * FROM runs WHERE session_id IN ({ph}) {_ACTIVE_RUN_ORDER_SQL}",
                tuple(sess_cands),
            ).fetchone()
    scope = (scope_id or "").strip()
    if scope == "all":
        scope = ""
    if scope:
        row = conn.execute("SELECT * FROM runs WHERE run_id=?", (scope,)).fetchone()
        if row is not None:
            return row
    cands = _session_id_candidates(stored_session_id, viewer)
    if cands:
        ph = ",".join("?" for _ in cands)
        return conn.execute(
            f"SELECT * FROM runs WHERE session_id IN ({ph}) {_ACTIVE_RUN_ORDER_SQL}",
            tuple(cands),
        ).fetchone()
    if scope:
        return None
    return conn.execute("SELECT * FROM runs ORDER BY updated_at DESC LIMIT 1").fetchone()


def _outbox_scope_run_ids(conn: sqlite3.Connection, run_id: str) -> list[str]:
    """run_id plus every descendant run reachable through runs.parent_run_id.

    Standalone mirror of SwarmStore._outbox_scope_run_ids (no plugin imports):
    nested pyramid workers stage outbox items under their SUB-run, so ancestor
    runs aggregate decisions over this scope. The recursive walk is cycle-safe
    and bounded by _OUTBOX_SCOPE_MAX_DEPTH; the requested run_id is always
    included even when absent from runs (legacy/orphan item compatibility).
    """
    clean = str(run_id or "").strip()
    if not clean:
        return []
    rows = conn.execute(
        """
        WITH RECURSIVE scope(run_id, depth) AS (
            SELECT run_id, 0 FROM runs WHERE run_id = ?
            UNION ALL
            SELECT r.run_id, scope.depth + 1
            FROM runs r JOIN scope ON r.parent_run_id = scope.run_id
            WHERE scope.depth < ?
        )
        SELECT run_id FROM scope
        """,
        (clean, _OUTBOX_SCOPE_MAX_DEPTH),
    ).fetchall()
    ordered: list[str] = [clean]
    seen: set[str] = {clean}
    for row in rows:
        rid = str(row[0])
        if rid not in seen:
            seen.add(rid)
            ordered.append(rid)
    return ordered


def _read_state_from_db(
    db_path: Path,
    *,
    run_id: str | None = None,
    session_id: str | None = None,
    viewer: str | None = None,
    stored_session_id: str | None = None,
    scope_id: str | None = None,
    board_limit: int = 100,
    board_before: int = 0,
) -> dict[str, Any]:
    try:
        conn = _open_db(db_path, read_only=True)
    except sqlite3.OperationalError as exc:
        if _is_lock_error(exc):
            raise HTTPException(
                status_code=503,
                detail="Swarm database is temporarily locked; retry shortly.",
                headers={"Retry-After": "1"},
            ) from exc
        raise HTTPException(status_code=500, detail="Internal database error") from exc
    if conn is None:
        return _empty_state()
    child_rows: list[sqlite3.Row] = []
    try:
        run_row: sqlite3.Row | None = _resolve_run_row(
            conn,
            run_id=run_id,
            session_id=session_id,
            viewer=viewer,
            stored_session_id=stored_session_id,
            scope_id=scope_id,
        )
        if run_row is None:
            return _empty_state()

        rid = str(run_row["run_id"])
        pkt_cols = {
            str(c["name"])
            for c in conn.execute("PRAGMA table_info(packets)").fetchall()
        }
        extra_pkt_cols = [
            col
            for col in (
                "wave", "depends_on_json", "packet_kind", "started_at", "finished_at", "result_json",
                "goal", "verify_verdict_json", "error", "created_at", "updated_at",
            )
            if col in pkt_cols
        ]
        sel_cols = (
            "packet_id, worker_id, role, status, "
            "route_label, route_backend, model, provider, "
            "fallback_activated, refused, tokens_saved, "
            "duration_ms, branch_name"
            + ((", " + ", ".join(extra_pkt_cols)) if extra_pkt_cols else "")
        )
        packet_rows = conn.execute(
            f"SELECT {sel_cols} FROM packets WHERE run_id=? ORDER BY created_at ASC, packet_id ASC",
            (rid,),
        ).fetchall()
        outbox_rows: list[sqlite3.Row] = []
        try:
            # Aggregate over the run + descendant runs (parent_run_id chain) so
            # nested pyramid workers' outbox actions surface at the parent,
            # mirroring SwarmStore.build_state_payload (items keep their
            # originating run_id).
            scope_ids = _outbox_scope_run_ids(conn, rid)
            scope_ph = ",".join("?" for _ in scope_ids)
            outbox_rows = conn.execute(
                "SELECT item_id, run_id, worker_id, action_type, summary, payload_json, "
                "status, decision_note, created_at, updated_at "
                f"FROM outbox_items WHERE run_id IN ({scope_ph}) ORDER BY created_at ASC",
                tuple(scope_ids),
            ).fetchall()
        except sqlite3.OperationalError as exc:
            if _is_lock_error(exc):
                raise
            outbox_rows = []
        child_all: list[sqlite3.Row] = []
        try:
            child_all = conn.execute(
                "SELECT * FROM child_sessions WHERE run_id=? ORDER BY started_at ASC", (rid,)
            ).fetchall()
        except sqlite3.OperationalError as exc:
            if _is_lock_error(exc):
                raise
            child_all = []
        board_rows = _fetch_board_rows(conn, rid)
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
            if not packet_rows:
                child_rows = conn.execute(
                    "SELECT * FROM child_sessions WHERE run_id=? ORDER BY started_at ASC",
                    (rid,),
                ).fetchall()
        except sqlite3.OperationalError as exc:
            if _is_lock_error(exc):
                raise
            worker_tele_by_id = {}
    except sqlite3.OperationalError as exc:
        if _is_lock_error(exc):
            raise HTTPException(
                status_code=503,
                detail="Swarm database is temporarily locked; retry shortly.",
                headers={"Retry-After": "1"},
            ) from exc
        if "no such table" in str(exc).lower():
            return _empty_state()
        raise HTTPException(status_code=500, detail="Internal database error") from exc
    except sqlite3.Error as exc:
        raise HTTPException(status_code=500, detail="Internal database error") from exc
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
        pkt_keys = set(pkt.keys())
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
                "wave": int(pkt["wave"] or 0) if "wave" in pkt_keys else 0,
                "depends_on": _json_loads(str(pkt["depends_on_json"] or "[]"), []) if "depends_on_json" in pkt_keys else [],
                "packet_kind": str(pkt["packet_kind"] or "work") if "packet_kind" in pkt_keys else "work",
                "started_at": float(pkt["started_at"] or 0.0) if "started_at" in pkt_keys else 0.0,
                "finished_at": float(pkt["finished_at"] or 0.0) if "finished_at" in pkt_keys else 0.0,
                "has_report": bool(pkt["result_json"] and str(pkt["result_json"]).strip() not in {"", "{}"}) if "result_json" in pkt_keys else False,
            }
        )

    # Mirror SwarmStore.build_state_payload fallback when no packets exist yet.
    if not workers and child_rows:
        for row in child_rows:
            st = str(row["status"] or "running")
            if st == "running":
                active_workers += 1
            row_keys = set(row.keys())
            route_label = str(row["route_label"] or "")
            model_val = str(row["model"] or "")
            provider_val = str(row["provider"] or "")
            c_prompt = int(row["prompt_tokens"] or 0) if "prompt_tokens" in row_keys else 0
            c_cached = int(row["cached_tokens"] or 0) if "cached_tokens" in row_keys else 0
            c_completion = int(row["completion_tokens"] or 0) if "completion_tokens" in row_keys else 0
            c_cache_pct = round((c_cached / c_prompt) * 100.0, 2) if c_prompt > 0 else 0.0
            workers.append(
                {
                    "id": str(row["worker_id"] or row["child_subagent_id"] or row["child_session_id"]),
                    "packet_id": str(row["packet_id"] or "") if "packet_id" in row_keys else "",
                    "role": str(row["role"] or "worker"),
                    "status": st,
                    "route": {
                        "name": route_label,
                        "label": route_label,
                        "backend": "",
                        "model": model_val,
                        "provider": provider_val,
                        "fallback_activated": False,
                        "refused": False,
                    },
                    "route_label": route_label,
                    "backend": "",
                    "model": model_val,
                    "provider": provider_val,
                    "fallback_activated": False,
                    "refused": False,
                    "tokens_saved": 0,
                    "steps": int(row["distinct_steps"] or 0) if "distinct_steps" in row_keys else 0,
                    "prompt_tokens": c_prompt,
                    "cached_tokens": c_cached,
                    "completion_tokens": c_completion,
                    "cache_hit_pct": c_cache_pct,
                    "duration_ms": int(row["duration_ms"] or 0),
                    "branch": "",
                    "wave": 0,
                    "depends_on": [],
                    "packet_kind": "work",
                    "started_at": float(row["started_at"] or 0.0) if "started_at" in row_keys else 0.0,
                    "finished_at": float(row["stopped_at"] or 0.0) if "stopped_at" in row_keys else 0.0,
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
    cb_reason = _redact_text(str(cb_row["reason"] or ""), limit=2000) if cb_row else ""
    cb_retry_after_s = float(cb_row["retry_after_s"] or 0.0) if cb_row else 0.0
    cb_keys = set(cb_row.keys()) if cb_row else set()
    cb_retry_until = (
        float(cb_row["retry_after_until"] or 0.0)
        if cb_row and "retry_after_until" in cb_keys
        else 0.0
    )
    cb_updated_at = (
        float(cb_row["updated_at"] or 0.0)
        if cb_row and "updated_at" in cb_keys
        else 0.0
    )
    if cb_tripped and cb_category == "transient_capacity":
        now_ts = time.time()
        expiry = cb_retry_until if cb_retry_until > 0 else (
            cb_updated_at + cb_retry_after_s if cb_retry_after_s > 0 and cb_updated_at > 0 else 0.0
        )
        if expiry > 0:
            remaining = expiry - now_ts
            if remaining <= 0:
                cb_tripped = False
                cb_retry_after_s = 0.0
            else:
                cb_retry_after_s = round(remaining, 3)

    if cb_row is not None and cb_row["adaptive_concurrency"] is not None:
        cb_adaptive = int(cb_row["adaptive_concurrency"])
    else:
        cb_adaptive = int(run_row["max_concurrent_children"])

    run_keys = set(run_row.keys())
    outbox_pending: list[dict[str, Any]] = []
    outbox_recent: list[dict[str, Any]] = []
    outbox_approved_count = 0
    for ob in outbox_rows:
        item = dict(ob)
        item["payload"] = _json_loads(item.pop("payload_json", "{}"), {})
        item["summary"] = _redact_text(str(item.get("summary") or ""), limit=0)
        item["decision_note"] = _redact_text(str(item.get("decision_note") or ""), limit=0)
        try:
            item["payload"] = json.loads(_redact_text(json.dumps(item["payload"], default=str), limit=0))
        except ValueError:
            item["payload"] = {}
        st_ob = str(item.get("status") or "pending")
        if st_ob == "pending":
            outbox_pending.append(item)
        else:
            outbox_recent.append(item)
            if st_ob == "approved":
                outbox_approved_count += 1
    outbox_recent = outbox_recent[-20:]

    payload: dict[str, Any] = {
        "ok": True,
        "api_version": API_VERSION,
        "plugin_version": _read_plugin_version(),
        "run": {
            "id": rid,
            "run_id": rid,
            "session_id": str(run_row["session_id"]),
            "goal": _redact_text(str(run_row["goal"]), limit=0),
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
            "posture": str(run_row["posture"] or "standard") if "posture" in run_keys else "standard",
            "undo_status": str(run_row["undo_status"] or "none") if "undo_status" in run_keys else "none",
            "outbox_pending_count": len(outbox_pending),
            "outbox_approved_count": outbox_approved_count,
        },
        "outbox_pending": outbox_pending,
        "outbox_recent": outbox_recent,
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
    if "refusal_resolution_json" in run_keys:
        refusal_resolution = _json_loads(str(run_row["refusal_resolution_json"] or "{}"), {})
        if isinstance(refusal_resolution, dict) and refusal_resolution.get("action") in {
            "retry_default_route",
            "error",
        }:
            payload["refusal_resolution"] = refusal_resolution
    payload.update(
        _build_v3_projection(
            payload,
            run_row=run_row,
            packet_rows=packet_rows,
            child_all=child_all,
            board_rows=board_rows,
            outbox_rows=outbox_rows,
            worker_tele_by_id=worker_tele_by_id,
            conflicts=conflicts if isinstance(conflicts, list) else [],
            viewer=viewer or stored_session_id or session_id or "",
            board_limit=board_limit,
            board_before=board_before,
        )
    )
    return payload


def _list_runs_from_db(
    db_path: Path,
    *,
    limit: int = 25,
    session_id: str | None = None,
) -> dict[str, Any]:
    try:
        conn = _open_db(db_path, read_only=True)
    except sqlite3.OperationalError as exc:
        if _is_lock_error(exc):
            raise HTTPException(
                status_code=503,
                detail="Swarm database is temporarily locked; retry shortly.",
                headers={"Retry-After": "1"},
            ) from exc
        raise HTTPException(status_code=500, detail="Internal database error") from exc
    if conn is None:
        return {"ok": True, "api_version": API_VERSION, "runs": [], "count": 0}
    cap = max(1, min(100, int(limit)))
    try:
        if session_id:
            sess_cands = _session_id_candidates(session_id)
            if not sess_cands:
                return {"ok": True, "api_version": API_VERSION, "runs": [], "count": 0}
            ph = ",".join("?" for _ in sess_cands)
            rows = conn.execute(
                "SELECT run_id, session_id, goal, status, scaling_mode, workspace_mode, "
                "max_concurrent_children, created_at, updated_at "
                f"FROM runs WHERE session_id IN ({ph}) ORDER BY updated_at DESC LIMIT ?",
                (*sess_cands, cap),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT run_id, session_id, goal, status, scaling_mode, workspace_mode, "
                "max_concurrent_children, created_at, updated_at "
                "FROM runs ORDER BY updated_at DESC LIMIT ?",
                (cap,),
            ).fetchall()
        # Additive nested-outbox projection: per-run pending counts aggregate
        # over the run + descendant runs (parent_run_id chain), mirroring the
        # store's build_state_payload outbox scope. Missing outbox_items table
        # degrades to 0; lock errors propagate to the outer 503 handler.
        runs_out: list[dict[str, Any]] = []
        try:
            for r in rows:
                d = dict(r)
                scope_ids = _outbox_scope_run_ids(conn, str(r["run_id"]))
                scope_ph = ",".join("?" for _ in scope_ids)
                cnt_row = conn.execute(
                    "SELECT COUNT(*) FROM outbox_items WHERE run_id IN ("
                    f"{scope_ph}) AND status='pending'",
                    tuple(scope_ids),
                ).fetchone()
                d["outbox_pending_count"] = int(cnt_row[0]) if cnt_row is not None else 0
                runs_out.append(d)
        except sqlite3.OperationalError as exc:
            if _is_lock_error(exc):
                raise
            runs_out = [{**dict(r), "outbox_pending_count": 0} for r in rows]
        except sqlite3.Error:
            runs_out = [{**dict(r), "outbox_pending_count": 0} for r in rows]
    except sqlite3.OperationalError as exc:
        if _is_lock_error(exc):
            raise HTTPException(
                status_code=503,
                detail="Swarm database is temporarily locked; retry shortly.",
                headers={"Retry-After": "1"},
            ) from exc
        if "no such table" in str(exc).lower():
            return {"ok": True, "api_version": API_VERSION, "runs": [], "count": 0}
        raise HTTPException(status_code=500, detail="Internal database error") from exc
    except sqlite3.Error as exc:
        raise HTTPException(status_code=500, detail="Internal database error") from exc
    finally:
        conn.close()

    runs = runs_out
    return {"ok": True, "api_version": API_VERSION, "runs": runs, "count": len(runs)}


def _standalone_undo(
    row: sqlite3.Row,
    rid: str,
    *,
    post_manifests: dict[str, str] | None = None,
) -> tuple[bool, str]:
    """Perform standalone Git reset --keep or Non-Git backup restore without importing swarm_*."""
    keys = set(row.keys())
    raw_root = str(row["project_root"] or "").strip()
    if not raw_root:
        return False, "Project root missing for undo."
    project_root_raw = Path(raw_root)
    if _is_reparse_or_symlink(project_root_raw):
        return False, "Project root must not be a symlink."
    project_root = project_root_raw.resolve()
    eff_mode = str(row["effective_workspace_mode"] or "")
    if eff_mode == "git_worktree":
        pre_ref = str(row["pre_integrate_ref"] or "").strip() if "pre_integrate_ref" in keys else ""
        post_ref = str(row["post_integrate_ref"] or "").strip() if "post_integrate_ref" in keys else ""
        if not pre_ref or pre_ref.startswith("-") or not _GIT_HEX_REF_RE.fullmatch(pre_ref):
            return False, "Invalid pre_integrate_ref for undo."
        if post_ref and (post_ref.startswith("-") or not _GIT_HEX_REF_RE.fullmatch(post_ref)):
            return False, "Invalid post_integrate_ref for undo."
        git_env = _clean_git_env()
        win_kw = _win32_subprocess_kwargs()
        st = subprocess.run(
            ["git", "status", "--porcelain", "--", ".", ":(exclude).swarm"],
            cwd=str(project_root),
            env=git_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            **win_kw,
        )
        if st.returncode != 0 or st.stdout.strip():
            return False, "Working tree has uncommitted edits; refusing to undo integration."
        cur = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(project_root),
            env=git_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            **win_kw,
        )
        if cur.returncode != 0:
            return False, _redact_text(cur.stderr.strip()) or "git rev-parse HEAD failed"
        if post_ref and cur.stdout.strip() != post_ref:
            return False, "HEAD has moved past post_integrate_ref; refusing to reset."
        rst = subprocess.run(
            ["git", "reset", "--keep", pre_ref],
            cwd=str(project_root),
            env=git_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            **win_kw,
        )
        if rst.returncode != 0:
            return False, _redact_text(rst.stderr.strip()) or "git reset --keep failed"
        return True, f"reset --keep {pre_ref[:10]}"

    safe_run = _safe_slug(rid, "")
    if not safe_run:
        return False, "Invalid run identifier for backup restore."
    try:
        backup_root, resolved_backup_root = _assert_safe_contained_path(
            project_root, f".swarm/backups/{safe_run}"
        )
        manifest_path, resolved_manifest = _assert_safe_contained_path(
            resolved_backup_root, "_backup_manifest.json"
        )
    except ValueError as exc:
        return False, f"Invalid backup location: {_redact_text(str(exc))}"
    if not manifest_path.is_file() or not resolved_manifest.is_file():
        return False, f"No Non-Git backup found for run {rid}"
    try:
        with open(resolved_manifest, "rb") as fh:
            raw_manifest = fh.read(_MAX_MANIFEST_BYTES + 1)
        if len(raw_manifest) > _MAX_MANIFEST_BYTES:
            return False, "Backup manifest exceeds maximum allowed size."
        data = json.loads(raw_manifest.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
        return False, f"Failed to read backup manifest: {_redact_text(str(exc))}"
    if not isinstance(data, dict):
        return False, "Backup manifest has invalid structure."

    saved_list = data.get("saved") or []
    created_list = data.get("created") or []
    if not isinstance(saved_list, list) or not isinstance(created_list, list):
        return False, "Backup manifest entries must be lists."

    # Expected post-integrate SHA-256 map for drift protection.
    expected_hashes: dict[str, str] = {}
    if isinstance(post_manifests, dict):
        for k, v in post_manifests.items():
            if isinstance(k, str) and isinstance(v, str) and v:
                expected_hashes[k] = v
    for hash_key in ("hashes", "saved_hashes", "post_hashes"):
        raw_map = data.get(hash_key)
        if isinstance(raw_map, dict):
            for k, v in raw_map.items():
                if isinstance(k, str) and isinstance(v, str) and v:
                    expected_hashes[k] = v

    # Phase 1: validate ALL paths, symlink safety, and SHA-256 drift BEFORE mutating any file.
    validated_saved: list[tuple[Path, Path]] = []
    for raw_rel in saved_list:
        if not isinstance(raw_rel, str):
            return False, "Invalid backup manifest entry."
        try:
            norm = _normalize_rel_path(raw_rel)
            _src_l, src = _assert_safe_contained_path(resolved_backup_root, norm)
            _dst_l, dst = _assert_safe_contained_path(project_root, norm)
        except ValueError as exc:
            return False, f"Refusing unsafe backup restore path: {_redact_text(str(exc))}"
        exp_sha = expected_hashes.get(norm)
        if exp_sha and dst.is_file():
            try:
                cur_sha = _sha256_file_bounded(dst)
            except OSError as exc:
                return False, f"Failed to hash '{norm}' before undo: {_redact_text(str(exc))}"
            if cur_sha != exp_sha:
                return (
                    False,
                    f"File '{norm}' was modified after integration; refusing to overwrite user edits.",
                )
        if src.is_file():
            validated_saved.append((src, dst))

    validated_created: list[Path] = []
    for raw_rel in created_list:
        if not isinstance(raw_rel, str):
            return False, "Invalid backup manifest entry."
        try:
            norm = _normalize_rel_path(raw_rel)
            _dst_l, dst = _assert_safe_contained_path(project_root, norm)
        except ValueError as exc:
            return False, f"Refusing unsafe backup delete path: {_redact_text(str(exc))}"
        exp_sha = expected_hashes.get(norm)
        if exp_sha and dst.is_file():
            try:
                cur_sha = _sha256_file_bounded(dst)
            except OSError as exc:
                return False, f"Failed to hash '{norm}' before undo: {_redact_text(str(exc))}"
            if cur_sha != exp_sha:
                return (
                    False,
                    f"Created file '{norm}' was modified after integration; refusing to delete user edits.",
                )
        if dst.is_file():
            validated_created.append(dst)

    # Phase 2: apply validated restore / unlink.
    restored = 0
    for src, dst in validated_saved:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        restored += 1
    for dst in validated_created:
        dst.unlink()
        restored += 1
    return True, f"Restored {restored} file(s) from Non-Git backup"


def _apply_control_action(
    db_path: Path,
    *,
    action: str,
    run_id: str | None = None,
    session_id: str | None = None,
    item_ids: list[str] | None = None,
    note: str = "",
) -> dict[str, Any]:
    if action not in _VALID_CONTROL_ACTIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported action '{action}'. Allowed: {sorted(_VALID_CONTROL_ACTIONS)}",
        )
    if item_ids is not None and len(item_ids) > _MAX_ITEM_IDS:
        raise HTTPException(
            status_code=400,
            detail=f"item_ids exceeds maximum allowed count ({_MAX_ITEM_IDS})",
        )
    if len(note) > _MAX_NOTE_CHARS:
        raise HTTPException(
            status_code=400,
            detail=f"note exceeds maximum allowed length ({_MAX_NOTE_CHARS} characters)",
        )
    try:
        conn = _open_db(db_path, read_only=False)
    except sqlite3.OperationalError as exc:
        if _is_lock_error(exc):
            raise HTTPException(
                status_code=503,
                detail="Swarm database is temporarily locked; retry shortly.",
                headers={"Retry-After": "1"},
            ) from exc
        raise HTTPException(status_code=500, detail="Internal database error") from exc
    if conn is None:
        raise HTTPException(status_code=404, detail="Swarm database has not been initialized yet")

    now = time.time()
    rid = ""
    claimed_undo = False
    undo_applied = False
    undo_row: sqlite3.Row | None = None
    post_manifests: dict[str, str] = {}
    try:
        conn.execute("BEGIN IMMEDIATE")
        if run_id:
            row = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        elif session_id:
            sess_cands = _session_id_candidates(session_id)
            if sess_cands:
                ph = ",".join("?" for _ in sess_cands)
                row = conn.execute(
                    f"SELECT * FROM runs WHERE session_id IN ({ph}) {_ACTIVE_RUN_ORDER_SQL}",
                    tuple(sess_cands),
                ).fetchone()
            else:
                row = None
        else:
            row = conn.execute("SELECT * FROM runs ORDER BY updated_at DESC LIMIT 1").fetchone()
        if row is None:
            _safe_rollback(conn)
            raise HTTPException(status_code=404, detail="Target swarm run not found")

        rid = str(row["run_id"])
        row_keys = set(row.keys())
        if action == "pause":
            conn.execute("UPDATE runs SET status='paused', updated_at=? WHERE run_id=?", (now, rid))
        elif action == "resume":
            cb = conn.execute("SELECT tripped, category FROM circuit_breaker WHERE run_id=?", (rid,)).fetchone()
            if cb and cb["tripped"] and cb["category"] == "billing_or_auth":
                _safe_rollback(conn)
                raise HTTPException(
                    status_code=409,
                    detail="Cannot resume while billing/auth circuit breaker is OPEN; reset_breaker first.",
                )
            if row["status"] == "stopped":
                _safe_rollback(conn)
                raise HTTPException(status_code=409, detail="Stopped runs cannot be resumed.")
            conn.execute("UPDATE runs SET status='running', updated_at=? WHERE run_id=?", (now, rid))
        elif action == "stop":
            conn.execute("UPDATE runs SET status='stopped', updated_at=? WHERE run_id=?", (now, rid))
            row_session_id = str(row["session_id"] or "") if "session_id" in row_keys else ""
            if row_session_id:
                try:
                    conn.execute("DELETE FROM armed_sessions WHERE session_id=?", (row_session_id,))
                except sqlite3.OperationalError as exc:
                    if _is_lock_error(exc):
                        raise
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
        elif action == "undo":
            cur_undo_status = str(row["undo_status"] or "none") if "undo_status" in row_keys else "none"
            if cur_undo_status != "available":
                _safe_rollback(conn)
                raise HTTPException(status_code=409, detail=f"Undo is not available for run {rid}.")
            claim = conn.execute(
                "UPDATE runs SET undo_status='undoing', updated_at=? WHERE run_id=? AND undo_status='available'",
                (now, rid),
            )
            if claim.rowcount != 1:
                _safe_rollback(conn)
                raise HTTPException(status_code=409, detail=f"Undo is already in progress or unavailable for run {rid}.")
            pkt_cols = {
                str(c["name"])
                for c in conn.execute("PRAGMA table_info(packets)").fetchall()
            }
            if "post_manifest_json" in pkt_cols:
                pm_rows = conn.execute(
                    "SELECT post_manifest_json FROM packets WHERE run_id=? AND status='integrated'",
                    (rid,),
                ).fetchall()
                for pmr in pm_rows:
                    parsed = _json_loads(str(pmr["post_manifest_json"] or "{}"), {})
                    if isinstance(parsed, dict):
                        for k, v in parsed.items():
                            if isinstance(k, str) and isinstance(v, str) and v:
                                post_manifests[k] = v
            undo_row = row
            claimed_undo = True
        elif action in {"approve_outbox", "dismiss_outbox"}:
            decision = "approved" if action == "approve_outbox" else "dismissed"
            safe_note = _redact_text(note, limit=_MAX_NOTE_CHARS)
            clean_ids = [str(x).strip() for x in (item_ids or []) if str(x).strip()]
            # Scope read stays inside the same BEGIN IMMEDIATE transaction (RMW
            # invariant), mirroring SwarmStore.decide_outbox_items: decisions
            # cover this run plus descendant runs (nested workers surface here).
            scope_ids = _outbox_scope_run_ids(conn, rid)
            scope_ph = ",".join("?" for _ in scope_ids)
            if clean_ids:
                placeholders = ",".join("?" for _ in clean_ids)
                conn.execute(
                    f"UPDATE outbox_items SET status=?, decision_note=?, updated_at=? "
                    f"WHERE run_id IN ({scope_ph}) AND item_id IN ({placeholders})",
                    (decision, safe_note, now, *scope_ids, *clean_ids),
                )
            else:
                conn.execute(
                    f"UPDATE outbox_items SET status=?, decision_note=?, updated_at=? "
                    f"WHERE run_id IN ({scope_ph}) AND status='pending'",
                    (decision, safe_note, now, *scope_ids),
                )
        conn.execute("COMMIT")

        if claimed_undo and undo_row is not None:
            try:
                ok_undo, msg_undo = _standalone_undo(undo_row, rid, post_manifests=post_manifests)
            except Exception as exc:
                ok_undo, msg_undo = False, _redact_text(str(exc)) or "Undo failed"
            done_ts = time.time()
            if not ok_undo:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "UPDATE runs SET undo_status='available', updated_at=? WHERE run_id=? AND undo_status='undoing'",
                    (done_ts, rid),
                )
                conn.execute("COMMIT")
                raise HTTPException(status_code=409, detail=_redact_text(msg_undo))
            undo_applied = True
            # Match swarm_tools.py parity: mark integrated Git packets whose branch was deleted as 'reverted'.
            reverted_deleted_ids: list[str] = []
            undo_keys = set(undo_row.keys())
            eff_mode = str(undo_row["effective_workspace_mode"] or "") if "effective_workspace_mode" in undo_keys else ""
            raw_root = str(undo_row["project_root"] or "") if "project_root" in undo_keys else ""
            if eff_mode == "git_worktree" and raw_root:
                git_env = _clean_git_env()
                win_kw = _win32_subprocess_kwargs()
                pkt_rows = conn.execute(
                    "SELECT packet_id, branch_name FROM packets WHERE run_id=? AND status='integrated'",
                    (rid,),
                ).fetchall()
                for pr in pkt_rows:
                    bname = str(pr["branch_name"] or "").strip()
                    if not bname or bname.startswith("-") or ".." in bname:
                        continue
                    try:
                        proc = subprocess.run(
                            ["git", "show-ref", "--verify", "--quiet", f"refs/heads/{bname}"],
                            cwd=raw_root,
                            env=git_env,
                            stdin=subprocess.DEVNULL,
                            capture_output=True,
                            timeout=10,
                            **win_kw,
                        )
                        if proc.returncode == 1:
                            reverted_deleted_ids.append(str(pr["packet_id"]))
                    except (OSError, subprocess.SubprocessError):
                        pass
            conn.execute("BEGIN IMMEDIATE")
            # Match swarm_tools.py undo semantics: undo rolls back the integration, so
            # the run returns to 'running' and the coordinator can continue without a
            # forced resume. 'paused' is reserved for deliberate operator pauses and
            # breaker trips; a deliberately 'stopped' run is terminal (resume refuses
            # it), so preserve it rather than resurrect.
            pre_undo_status = str(undo_row["status"] or "") if "status" in row_keys else ""
            post_undo_status = "stopped" if pre_undo_status == "stopped" else "running"
            conn.execute(
                "UPDATE runs SET status=?, undo_status='undone', updated_at=? WHERE run_id=?",
                (post_undo_status, done_ts, rid),
            )
            conn.execute(
                "UPDATE packets SET status='completed', updated_at=? WHERE run_id=? AND status='integrated'",
                (done_ts, rid),
            )
            if reverted_deleted_ids:
                placeholders = ",".join("?" for _ in reverted_deleted_ids)
                conn.execute(
                    f"UPDATE packets SET status='reverted', updated_at=? WHERE packet_id IN ({placeholders})",
                    (done_ts, *reverted_deleted_ids),
                )
            conn.execute("COMMIT")
    except HTTPException:
        raise
    except sqlite3.OperationalError as exc:
        _safe_rollback(conn)
        if claimed_undo and not undo_applied and rid:
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "UPDATE runs SET undo_status='available', updated_at=? WHERE run_id=? AND undo_status='undoing'",
                    (time.time(), rid),
                )
                conn.execute("COMMIT")
            except sqlite3.Error:
                _safe_rollback(conn)
        if _is_lock_error(exc):
            raise HTTPException(
                status_code=503,
                detail="Swarm database is temporarily locked; retry shortly.",
                headers={"Retry-After": "1"},
            ) from exc
        raise HTTPException(status_code=500, detail="Internal database error") from exc
    except sqlite3.Error as exc:
        _safe_rollback(conn)
        if claimed_undo and not undo_applied and rid:
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "UPDATE runs SET undo_status='available', updated_at=? WHERE run_id=? AND undo_status='undoing'",
                    (time.time(), rid),
                )
                conn.execute("COMMIT")
            except sqlite3.Error:
                _safe_rollback(conn)
        raise HTTPException(status_code=500, detail="Internal database error") from exc
    finally:
        conn.close()

    return _read_state_from_db(db_path, run_id=rid)


def _read_artifact_from_db(
    db_path: Path,
    *,
    run_id: str,
    kind: str = "handover",
    worker_id: str = "",
) -> dict[str, Any]:
    try:
        conn = _open_db(db_path, read_only=True)
    except sqlite3.OperationalError as exc:
        if _is_lock_error(exc):
            raise HTTPException(
                status_code=503,
                detail="Swarm database is temporarily locked; retry shortly.",
                headers={"Retry-After": "1"},
            ) from exc
        raise HTTPException(status_code=500, detail="Internal database error") from exc
    if conn is None:
        raise HTTPException(status_code=404, detail="Swarm database has not been initialized yet")
    try:
        row = conn.execute(
            "SELECT project_root, effective_workspace_mode FROM runs WHERE run_id=?", (run_id,)
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if _is_lock_error(exc):
            raise HTTPException(
                status_code=503,
                detail="Swarm database is temporarily locked; retry shortly.",
                headers={"Retry-After": "1"},
            ) from exc
        raise HTTPException(status_code=500, detail="Internal database error") from exc
    except sqlite3.Error as exc:
        raise HTTPException(status_code=500, detail="Internal database error") from exc
    finally:
        conn.close()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Run '{run_id}' not found")
    safe_run = _safe_slug(run_id, "")
    eff_mode = str(row["effective_workspace_mode"] or "")
    if eff_mode == "remote_scoped":
        artifact_base = db_path.parent / "remote_artifacts"
    else:
        raw_root = str(row["project_root"] or "").strip()
        if not raw_root:
            raise HTTPException(status_code=404, detail="Project artifact directory unavailable")
        artifact_base = Path(raw_root)
    if not safe_run or _is_reparse_or_symlink(artifact_base):
        raise HTTPException(status_code=404, detail="Project artifact directory unavailable")
    if eff_mode != "remote_scoped" and not artifact_base.is_dir():
        raise HTTPException(status_code=404, detail="Project artifact directory unavailable")

    kind_norm = (kind or "handover").strip().lower()
    if kind_norm == "handover":
        rel_artifact_name = "HANDOVER.md"
    elif kind_norm == "proof":
        rel_artifact_name = "proof_capsule.json"
    elif kind_norm == "report":
        safe_worker = _safe_slug(worker_id, "")
        if not safe_worker:
            raise HTTPException(status_code=400, detail="worker_id is required for kind=report")
        rel_artifact_name = f"{safe_worker}.md"
    elif kind_norm == "conflict":
        safe_worker = _safe_slug(worker_id, "")
        if not safe_worker:
            raise HTTPException(status_code=400, detail="worker_id is required for kind=conflict")
        rel_artifact_name = f"conflict-{safe_worker}.patch"
    else:
        raise HTTPException(status_code=400, detail=f"Unsupported artifact kind '{kind}'")

    resolved_target: Path | None = None
    try:
        _art_dir_l, artifacts_root = _assert_safe_contained_path(
            artifact_base, f".swarm/artifacts/{safe_run}"
        )
        _target_l, cand_target = _assert_safe_contained_path(artifacts_root, rel_artifact_name)
        if cand_target.is_relative_to(artifacts_root) and cand_target.is_file():
            resolved_target = cand_target
    except ValueError:
        resolved_target = None

    if resolved_target is None:
        # Compact yields (<=600 tok) are stored in SQLite without spilling a .md file.
        if kind_norm == "report" and worker_id and _safe_slug(worker_id, "") == worker_id.strip():
            try:
                conn_rep = _open_db(db_path, read_only=True)
            except sqlite3.OperationalError:
                conn_rep = None
            if conn_rep is not None:
                try:
                    pkt_row = conn_rep.execute(
                        "SELECT worker_id, role, status, result_json, verify_verdict_json "
                        "FROM packets WHERE run_id=? AND (worker_id=? OR packet_id=?) LIMIT 1",
                        (run_id, worker_id, worker_id),
                    ).fetchone()
                except sqlite3.Error:
                    pkt_row = None
                finally:
                    conn_rep.close()
                if pkt_row is not None:
                    res_obj = _json_loads(str(pkt_row["result_json"] or "{}"), {})
                    ver_obj = _json_loads(str(pkt_row["verify_verdict_json"] or "{}"), {})
                    lines = [
                        f"# Work Packet Report: {pkt_row['worker_id']}",
                        f"Status: `{pkt_row['status']}` | Role: `{pkt_row['role']}`",
                        "",
                        "## Summary",
                        str(res_obj.get("summary") or "(no summary recorded)"),
                    ]
                    chg = res_obj.get("changed_files") or []
                    if chg:
                        lines.extend(["", "## Changed Files", *(f"- `{p}`" for p in chg)])
                    if isinstance(ver_obj, dict) and ver_obj:
                        lines.extend(["", "## Verification Gate", f"- ok: `{ver_obj.get('ok')}`"])
                    return {
                        "ok": True,
                        "api_version": API_VERSION,
                        "run_id": run_id,
                        "kind": kind_norm,
                        "worker_id": worker_id,
                        "name": f"{pkt_row['worker_id']}.md",
                        "truncated": False,
                        "content": "\n".join(lines) + "\n",
                    }
        raise HTTPException(status_code=404, detail=f"Artifact '{rel_artifact_name}' not found")

    try:
        with open(resolved_target, "rb") as fh:
            raw = fh.read(_MAX_ARTIFACT_BYTES + 1)
    except OSError as exc:
        raise HTTPException(status_code=404, detail=f"Artifact '{rel_artifact_name}' unavailable") from exc
    truncated = len(raw) > _MAX_ARTIFACT_BYTES
    content = raw[:_MAX_ARTIFACT_BYTES].decode("utf-8", errors="replace")
    return {
        "ok": True,
        "api_version": API_VERSION,
        "run_id": run_id,
        "kind": kind_norm,
        "worker_id": worker_id,
        "name": resolved_target.name,
        "truncated": truncated,
        "content": content,
    }


# ---------------------------------------------------------------------------
# Board API v3 projection (read-only, derived from swarm.db) + additive routes
# ---------------------------------------------------------------------------

_MAX_BOARD_LIMIT = 500
_MAX_TRANSCRIPT_LIMIT = 500
_MAX_TRANSCRIPT_BYTES = 512_000
_MAX_BODY_BYTES = 65_536
_MAX_COMMENTS = 50
_MAX_EDIT_CHARS = 4_000
_ITEM_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_STATUS_MAP: dict[str, str] = {
    "running": "working",
    "dispatched": "working",
    "queued": "waiting",
    "planned": "waiting",
    "completed": "done",
    "integrated": "done",
    "reverted": "done",
    "stopped": "done",
    "failed": "error",
    "refused": "error",
    "blocked": "blocked",
}
_STATE_MAP: dict[str, str] = {"working": "active", "waiting": "waiting", "done": "done", "error": "error", "blocked": "error"}
_DONE_RAW = frozenset({"completed", "integrated", "reverted"})
_PLUGIN_CONFIG_DEFAULTS: dict[str, str] = {
    "placement": "auto",
    "locale": "auto",
    "fx_mode": "auto",
    "display_mode": "Full",
}
_DISPLAY_MODES = frozenset({"Full", "Compact", "Minimal"})
_AT_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@([A-Za-z0-9][A-Za-z0-9._-]{0,63})")
_CONFIG_VALUE_RE = re.compile(r"[A-Za-z0-9_. -]{1,32}")
# The seven plugin.yaml runtime settings (host-owned at runtime). The standalone dashboard
# cannot write host plugin settings; it persists validated dashboard-side overrides in
# dashboard_kv (setting:<key>) and mirrors them on the run/plan surface (/state). The
# monotonic `settings_revision` counter is the REST-visible settings.changed signal
# (no event surface exists standalone); desktop/REST clients poll /state and compare.
_RUN_SETTING_DEFAULTS: dict[str, str] = {
    "workspace_mode": "auto",
    "role_routes": "{}",
    "fallback_to_default_route": "true",
    "max_swarm_depth": "2",
    "max_total_packets_per_run": "64",
    "packet_timeout_s": "600",
    "max_stored_runs": "25",
}
_RUN_WORKSPACE_MODES = frozenset({"auto", "git_worktree", "shared_scoped", "isolated_copy", "remote_scoped"})
_RUN_SETTING_MIN: dict[str, int] = {
    "max_swarm_depth": 1,
    "max_total_packets_per_run": 1,
    "packet_timeout_s": 10,
    "max_stored_runs": 1,
}
_AUX_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS board_messages ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL DEFAULT '', "
    "sender TEXT NOT NULL DEFAULT 'user', kind TEXT NOT NULL DEFAULT 'note', "
    "to_member TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '', "
    "meta_json TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_board_messages_run ON board_messages(run_id, id)",
    "CREATE TABLE IF NOT EXISTS dashboard_kv ("
    "k TEXT PRIMARY KEY, v TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL DEFAULT 0.0)",
)


def _db_http_error(exc: sqlite3.Error) -> HTTPException:
    if isinstance(exc, sqlite3.OperationalError) and _is_lock_error(exc):
        return HTTPException(
            status_code=503,
            detail="Swarm database is temporarily locked; retry shortly.",
            headers={"Retry-After": "1"},
        )
    return HTTPException(status_code=500, detail="Internal database error")


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
    return row is not None


def _fetch_board_rows(conn: sqlite3.Connection, rid: str) -> list[sqlite3.Row]:
    """Persisted board notes; a missing lazy table on a read-only DB is simply an empty board."""
    try:
        if not _table_exists(conn, "board_messages"):
            return []
        return conn.execute(
            "SELECT id, run_id, sender, kind, to_member, body, meta_json, created_at "
            "FROM board_messages WHERE run_id=? ORDER BY id ASC LIMIT 2000",
            (rid,),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if _is_lock_error(exc):
            raise
        return []


def _ro_query(db_path: Path, fn: Any, default: Any) -> Any:
    """Run fn(conn) on a read-only connection; lock -> HTTP 503, missing DB/table -> default."""
    try:
        conn = _open_db(db_path, read_only=True)
    except sqlite3.OperationalError as exc:
        raise _db_http_error(exc) from exc
    if conn is None:
        return default
    try:
        return fn(conn)
    except sqlite3.OperationalError as exc:
        if _is_lock_error(exc):
            raise _db_http_error(exc) from exc
        if "no such table" in str(exc).lower():
            return default
        raise HTTPException(status_code=500, detail="Internal database error") from exc
    except sqlite3.Error as exc:
        raise HTTPException(status_code=500, detail="Internal database error") from exc
    finally:
        conn.close()


@contextlib.contextmanager
def _write_tx(db_path: Path, *, aux_tables: bool = False):
    """Single BEGIN IMMEDIATE write transaction; every failure path goes through _safe_rollback."""
    try:
        conn = _open_db(db_path, read_only=False)
    except sqlite3.OperationalError as exc:
        raise _db_http_error(exc) from exc
    if conn is None:
        raise HTTPException(status_code=404, detail="Swarm database has not been initialized yet")
    try:
        conn.execute("BEGIN IMMEDIATE")
        if aux_tables:
            for ddl in _AUX_DDL:
                conn.execute(ddl)
        yield conn
        conn.execute("COMMIT")
    except HTTPException:
        _safe_rollback(conn)
        raise
    except sqlite3.Error as exc:
        _safe_rollback(conn)
        raise _db_http_error(exc) from exc
    finally:
        conn.close()


def _cap_body(body: dict[str, Any]) -> None:
    try:
        size = len(json.dumps(body, default=str))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Request body is not serializable JSON") from exc
    if size > _MAX_BODY_BYTES:
        raise HTTPException(status_code=400, detail=f"Request body exceeds {_MAX_BODY_BYTES} bytes")


def _s(value: Any, limit: int = 240) -> str:
    """Redact-before-clamp text projection."""
    return _redact_text(str(value if value is not None else ""), limit=limit)


def _first_text(*vals: Any) -> str | None:
    for v in vals:
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _wave_of(w: dict[str, Any]) -> int:
    try:
        return int(w.get("wave") or 0)
    except (TypeError, ValueError):
        return 0


def _build_members(
    workers: list[dict[str, Any]],
    extras: dict[str, dict[str, Any]],
    rid: str,
    id_alias: dict[str, str],
    done_ids: set[str],
) -> list[dict[str, Any]]:
    members: list[dict[str, Any]] = []
    for w in workers:
        wid = str(w["id"])
        ex = extras.get(wid, {})
        raw = str(w.get("status") or "")
        status = _STATUS_MAP.get(raw, "waiting")
        prompt = int(w.get("prompt_tokens") or 0)
        completion = int(w.get("completion_tokens") or 0)
        cached = int(w.get("cached_tokens") or 0)
        sess = str(ex.get("session_id") or wid)
        deps = [id_alias.get(str(d), str(d)) for d in (w.get("depends_on") or [])]
        waiting_on = [d for d in deps if d not in done_ids]
        summary = str(ex.get("summary") or "")
        error = str(ex.get("error") or "")
        goal = str(ex.get("goal") or "")
        if status == "working":
            activity = _s(f"Working on: {goal}", 160) if goal else "Working"
        elif status == "waiting":
            activity = "Queued" if not waiting_on else _s("Waiting on " + ", ".join(waiting_on[:3]), 160)
        elif status == "done":
            activity = summary[:160] or "Done"
        else:
            activity = error[:160] or status.title()
        cost = round(float(ex.get("cost_usd") or 0.0), 6)
        started = float(w.get("started_at") or ex.get("started_at") or 0.0)
        finished = float(w.get("finished_at") or ex.get("finished_at") or 0.0)
        members.append(
            {
                "id": wid,
                "member_id": wid,
                "name": str(w.get("role") or wid),
                "worker_id": wid,
                "packet_id": str(w.get("packet_id") or ""),
                "session": sess,
                "session_id": sess,
                "child": sess[:12],
                "scope_id": rid,
                "role": str(w.get("role") or "worker"),
                "kind": str(w.get("role") or "worker"),
                "role_profile": str(w.get("role") or "worker"),
                "avatar_role": str(w.get("role") or "worker"),
                "is_lead": False,
                "status": status,
                "status_raw": raw,
                "state": _STATE_MAP.get(status, "waiting"),
                "display_state": status,
                "model": str(w.get("model") or ""),
                "provider": str(w.get("provider") or ""),
                "route": w.get("route") if isinstance(w.get("route"), dict) else {},
                "route_label": str(w.get("route_label") or ""),
                "steps": int(w.get("steps") or 0),
                "prompt_tokens": prompt,
                "cached_tokens": cached,
                "completion_tokens": completion,
                "tokens": prompt + completion,
                "cost_usd": cost,
                "cache_hit_pct": float(w.get("cache_hit_pct") or 0.0),
                "wave": _wave_of(w),
                "depends_on": deps,
                "branch": str(w.get("branch") or ""),
                "duration_ms": int(w.get("duration_ms") or 0),
                "activity": activity,
                "activity_kind": {"working": "tool", "waiting": "standby", "done": "done", "error": "error", "blocked": "blocked"}.get(status, "standby"),
                "activity_detail": activity,
                "summary": summary,
                "goal": goal,
                "objective": goal[:160],
                "error": error,
                "verify": ex.get("verdict") if isinstance(ex.get("verdict"), dict) else {},
                "packet_kind": str(w.get("packet_kind") or "work"),
                "started_ts": started or None,
                "stopped_ts": finished or None,
                "since_ts": started or float(ex.get("created_at") or 0.0) or None,
                "waiting_on": waiting_on[0] if waiting_on else "",
                "waiting_on_workers": waiting_on,
                "tasks_done": 1 if status == "done" else 0,
                "tasks_total": 1,
                "telemetry": {
                    "prompt_tokens": prompt,
                    "cached_tokens": cached,
                    "completion_tokens": completion,
                    "tokens": prompt + completion,
                    "cost_usd": cost,
                    "steps": int(w.get("steps") or 0),
                },
                "badges": [],
                "stalled": False,
                "orphaned": False,
                "unread": 0,
                "live_activity": None,
                "live_stream": None,
                "has_report": bool(w.get("has_report")),
            }
        )
    return members


def _build_board_events(
    *,
    run_row: sqlite3.Row,
    rid: str,
    members: list[dict[str, Any]],
    outbox_rows: list[sqlite3.Row],
    board_rows: list[sqlite3.Row],
    conflicts: list[Any],
) -> list[dict[str, Any]]:
    """Chronological board synthesized from persisted notes plus run/packet/verify/conflict/outbox events."""
    events: list[dict[str, Any]] = []

    def add(ts: float, kind: str, sender: str, role: str, body: str, to: str = "", **meta: Any) -> None:
        events.append(
            {
                "ts": float(ts or 0.0),
                "kind": kind,
                "sender": sender,
                "sender_session": sender,
                "sender_label": sender,
                "sender_role": role,
                "body": _s(body, 600),
                "to": to,
                "to_label": to,
                "channel": "main",
                "scope_id": rid,
                "scope_label": _s(run_row["goal"], 60),
                **meta,
            }
        )

    add(float(run_row["created_at"]), "system", "swarm", "coordinator", f"Swarm started: {_s(run_row['goal'], 200)}")
    for m in members:
        wid = m["id"]
        role = m["role"]
        created = float((m.get("since_ts") or 0.0) or float(run_row["created_at"]))
        add(created, "dispatch", "swarm", "coordinator", f"Packet {wid} ({role}) queued", wid, worker_id=wid)
        if m.get("started_ts"):
            add(float(m["started_ts"]), "dispatch", wid, role, f"{wid} started: {m.get('goal', '')}", worker_id=wid)
        verdict = m.get("verify") or {}
        end_ts = float(m.get("stopped_ts") or 0.0)
        if m["status"] == "done":
            add(end_ts or created, "result", wid, role, f"{wid} finished: {m.get('summary') or 'done'}", worker_id=wid)
        elif m["status"] in {"error", "blocked"}:
            add(end_ts or created, "error", wid, role, f"{wid} {m['status_raw'] or 'failed'}: {m.get('error') or ''}", worker_id=wid)
        if isinstance(verdict, dict) and verdict:
            ok = verdict.get("ok")
            add(
                (end_ts or created) + 0.001,
                "verdict",
                "verifier",
                "verifier",
                f"Verification for {wid}: {'passed' if ok else 'failed' if ok is False else 'recorded'}",
                wid,
                worker_id=wid,
                ok=ok,
            )
    for c in conflicts[:20]:
        text = c if isinstance(c, str) else json.dumps(c, default=str)
        add(float(run_row["updated_at"]), "conflict", "swarm", "integrator", f"Integration conflict: {text}")
    for ob in outbox_rows:
        add(
            float(ob["created_at"]),
            "approval",
            str(ob["worker_id"] or "swarm"),
            "worker",
            f"Outbox {ob['status']}: {ob['summary']}",
            item_id=str(ob["item_id"]),
        )
    for br in board_rows:
        meta = _json_loads(str(br["meta_json"] or "{}"), {})
        add(
            float(br["created_at"]),
            str(br["kind"] or "note"),
            str(br["sender"] or "user"),
            "human" if str(br["sender"] or "user") in {"user", "you"} else "worker",
            str(br["body"] or ""),
            str(br["to_member"] or ""),
            db_id=int(br["id"]),
            meta=meta if isinstance(meta, dict) else {},
        )
    events.sort(key=lambda e: e["ts"])
    for idx, ev in enumerate(events, start=1):
        ev["id"] = idx
        ev["seq"] = idx
        ev["board_seq"] = idx
    return events


def _build_graph(rid: str, run_row: sqlite3.Row, members: list[dict[str, Any]]) -> dict[str, Any]:
    run_state = _STATE_MAP.get(_STATUS_MAP.get(str(run_row["status"]), "waiting"), "waiting")
    nodes: list[dict[str, Any]] = [
        {
            "id": rid,
            "session": str(run_row["session_id"] or rid),
            "label": _s(run_row["goal"], 60) or "swarm",
            "kind": "root",
            "role_profile": "coordinator",
            "avatar_role": "coordinator",
            "cluster_id": "root",
            "state": "active" if str(run_row["status"]) == "running" else run_state,
            "display_state": str(run_row["status"]),
            "badges": [],
            "retired": str(run_row["status"]) in {"completed", "stopped"},
        }
    ]
    edges: list[dict[str, Any]] = []
    by_id = {m["id"]: m for m in members}
    for m in members:
        nodes.append(
            {
                "id": m["id"],
                "session": m["session"],
                "label": m["name"],
                "kind": "worker",
                "role_profile": m["role_profile"],
                "avatar_role": m["avatar_role"],
                "cluster_id": f"wave-{m['wave']}",
                "wave": m["wave"],
                "state": m["state"],
                "display_state": m["display_state"],
                "final_step_state": m["state"],
                "activity_kind": m["activity_kind"],
                "activity_detail": m["activity_detail"],
                "waiting_on_workers": m["waiting_on_workers"],
                "badges": [],
                "retired": m["status"] == "done",
                "tokens": m["tokens"],
            }
        )
        deps = [d for d in m["depends_on"] if d in by_id]
        if not deps:
            edges.append({"from_id": rid, "to_id": m["id"], "kind": "hierarchy", "state": m["state"], "count": 1})
        for d in deps:
            edges.append(
                {
                    "from_id": d,
                    "to_id": m["id"],
                    "kind": "dependency",
                    "state": "done" if by_id[d]["status"] == "done" else "pending",
                    "count": 1,
                }
            )
    dep_edges = [e for e in edges if e["kind"] == "dependency"]
    return {
        "nodes": nodes,
        "edges": edges,
        "dep_edges": dep_edges,
        "mode": "swarm" if members else "idle",
        "center_id": rid,
        "total_steps": len(members),
    }


def _build_workstreams(members: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for m in members:
        groups.setdefault(m["role"] or "general", []).append(m)
    out: list[dict[str, Any]] = []
    for role, items in groups.items():
        done = sum(1 for i in items if i["status"] == "done")
        errs = sum(1 for i in items if i["status"] in {"error", "blocked"})
        active = sum(1 for i in items if i["status"] == "working")
        state = "error" if errs else "done" if done == len(items) else "active" if active else "waiting"
        waves = sorted({i["wave"] for i in items})
        out.append(
            {
                "id": f"ws-{_safe_slug(role, 'general')}",
                "workstream_id": f"ws-{_safe_slug(role, 'general')}",
                "label": role.title(),
                "role": role,
                "state": state,
                "waves": waves,
                "wave": waves[0] if waves else 0,
                "member_ids": [i["id"] for i in items],
                "member_count": len(items),
                "done": done,
                "total": len(items),
                "errors": errs,
                "progress_pct": round(done * 100.0 / len(items), 1) if items else 0.0,
                "tokens": sum(i["tokens"] for i in items),
                "cost_usd": round(sum(i["cost_usd"] for i in items), 6),
            }
        )
    out.sort(key=lambda g: (g["wave"], g["label"]))
    return out


def _build_v3_projection(
    payload: dict[str, Any],
    *,
    run_row: sqlite3.Row,
    packet_rows: list[sqlite3.Row],
    child_all: list[sqlite3.Row],
    board_rows: list[sqlite3.Row],
    outbox_rows: list[sqlite3.Row],
    worker_tele_by_id: dict[str, dict[str, Any]],
    conflicts: list[Any],
    viewer: str,
    board_limit: int,
    board_before: int,
) -> dict[str, Any]:
    rid = str(run_row["run_id"])
    run_keys = set(run_row.keys())
    workers: list[dict[str, Any]] = payload["workers"]
    child_by_worker: dict[str, sqlite3.Row] = {}
    for crow in child_all:
        for key in (str(crow["worker_id"] or ""), str(crow["packet_id"] or "")):
            if key and key not in child_by_worker:
                child_by_worker[key] = crow
    extras: dict[str, dict[str, Any]] = {}
    id_alias: dict[str, str] = {}
    for pkt in packet_rows:
        keys = set(pkt.keys())
        wid = str(pkt["worker_id"])
        id_alias[str(pkt["packet_id"])] = wid
        res = _json_loads(str(pkt["result_json"] or "{}"), {}) if "result_json" in keys else {}
        verdict = _json_loads(str(pkt["verify_verdict_json"] or "{}"), {}) if "verify_verdict_json" in keys else {}
        crow = child_by_worker.get(wid) or child_by_worker.get(str(pkt["packet_id"]))
        extras[wid] = {
            "goal": _s(pkt["goal"], 400) if "goal" in keys else "",
            "summary": _s(res.get("summary"), 400) if isinstance(res, dict) else "",
            "error": _s(pkt["error"], 400) if "error" in keys else "",
            "verdict": verdict if isinstance(verdict, dict) else {},
            "session_id": str(crow["child_session_id"]) if crow is not None else "",
            "cost_usd": float((worker_tele_by_id.get(wid) or {}).get("cost_usd") or 0.0),
            "created_at": float(pkt["created_at"] or 0.0) if "created_at" in keys else 0.0,
        }
    for crow in child_all:
        wid = str(crow["worker_id"] or crow["child_subagent_id"] or crow["child_session_id"])
        if wid not in extras:
            extras[wid] = {
                "session_id": str(crow["child_session_id"]),
                "cost_usd": float(crow["cost_usd"] or 0.0),
                "goal": "",
                "summary": "",
                "error": "",
                "verdict": {},
                "created_at": float(crow["started_at"] or 0.0),
            }
            if str(crow["packet_id"] or ""):
                id_alias[str(crow["packet_id"])] = wid
    done_ids = {str(w["id"]) for w in workers if str(w.get("status")) in _DONE_RAW}
    members = _build_members(workers, extras, rid, id_alias, done_ids)

    active = sum(1 for m in members if m["status"] == "working")
    pending = sum(1 for m in members if m["status"] == "waiting")
    done = sum(1 for m in members if m["status"] == "done")
    errors = sum(1 for m in members if m["status"] in {"error", "blocked"})
    total = len(members)

    # --- board ---------------------------------------------------------------
    events = _build_board_events(
        run_row=run_row, rid=rid, members=members, outbox_rows=outbox_rows, board_rows=board_rows, conflicts=conflicts
    )
    total_events = len(events)
    head = events[-1]["id"] if events else 0
    cap = max(1, min(_MAX_BOARD_LIMIT, int(board_limit or 100)))
    window = [e for e in events if e["id"] < board_before] if board_before and board_before > 0 else events
    has_older = len(window) > cap
    window = window[-cap:]

    # --- outbox / approvals -----------------------------------------------------
    pending_items = payload["outbox_pending"]
    recent_items = payload["outbox_recent"]
    approved_count = int(payload["run"]["outbox_approved_count"])
    outbox = {
        "pending": pending_items,
        "recent": recent_items,
        "pending_count": len(pending_items),
        "approved_count": approved_count,
        "total": len(pending_items) + len(recent_items),
    }
    approvals = {
        "pending": [
            {"id": i["item_id"], "item_id": i["item_id"], "kind": i.get("action_type"), "summary": _s(i.get("summary"), 200), "worker_id": i.get("worker_id"), "status": i.get("status")}
            for i in pending_items
        ],
        "resolved": [
            {"id": i["item_id"], "item_id": i["item_id"], "status": i.get("status"), "decision_note": i.get("decision_note")}
            for i in recent_items
        ],
        "pending_count": len(pending_items),
    }

    # --- scaling / capacity / breaker ---------------------------------------------
    scaling = payload["scaling"]
    cb = payload["circuit_breaker"]
    max_conc = int(scaling["max_concurrent_children"])
    effective = max(0, min(max_conc, int(cb["adaptive_concurrency"])))
    capacity = {
        "max_concurrent_children": max_conc,
        "adaptive_concurrency": int(cb["adaptive_concurrency"]),
        "effective_concurrency": effective,
        "active_workers": active,
        "queued": pending,
        "available_slots": max(0, effective - active),
        "mode": scaling["mode"],
        "tier_count": scaling["tier_count"],
        "leads": scaling["leads"],
        "workers_per_lead": scaling["workers_per_lead"],
        "source": scaling["source"],
        "breaker_tripped": bool(cb["tripped"]),
        "throttled": bool(cb["tripped"]) or effective < max_conc,
    }

    # --- telemetry-derived ------------------------------------------------------------
    tele = payload["telemetry"]
    breaker_frozen = bool(cb["tripped"]) and str(cb["category"]) == "billing_or_auth"
    budget = {
        "state": "freeze_100" if breaker_frozen else "ok",
        "pct": "",
        "budget_frozen": breaker_frozen,
        "freeze_reason": _s(cb["reason"], 200) if breaker_frozen else "",
        "directive": _s(payload["run"]["budget_directive"], 200),
        "total_cost_usd": tele["total_cost_usd"],
        "total_tokens": tele["prompt_tokens"] + tele["completion_tokens"],
    }
    finops = {
        "total_cost_usd": tele["total_cost_usd"],
        "prompt_tokens": tele["prompt_tokens"],
        "cached_tokens": tele["cached_tokens"],
        "completion_tokens": tele["completion_tokens"],
        "cache_hit_pct": tele["cache_hit_pct"],
        "yield_tokens_saved": tele["yield_tokens_saved"],
        "api_calls": tele["api_calls"],
        "by_member": [
            {"id": m["id"], "role": m["role"], "tokens": m["tokens"], "cost_usd": m["cost_usd"], "steps": m["steps"]}
            for m in members
        ],
    }
    resilience = {
        "status": "tripped" if cb["tripped"] else "ok",
        "breaker": dict(cb),
        "tripped": cb["tripped"],
        "category": cb["category"],
        "reason": cb["reason"],
        "retry_after_s": cb["retry_after_s"],
        "adaptive_concurrency": cb["adaptive_concurrency"],
        "fallback_workers": sum(1 for w in workers if w.get("fallback_activated")),
        "refused_workers": sum(1 for w in workers if w.get("refused")),
        "refusal_resolution": payload.get("refusal_resolution") or {},
    }

    # --- verification / audit ------------------------------------------------------------
    anomalies: list[dict[str, Any]] = []
    entries = 0
    for m in members:
        v = m.get("verify") or {}
        if v:
            entries += 1
            if v.get("ok") is False:
                anomalies.append({"worker_id": m["id"], "kind": "verification_failed", "detail": _s(v.get("reason") or v.get("summary") or "", 200)})
    for c in conflicts[:20]:
        anomalies.append({"worker_id": "", "kind": "conflict", "detail": _s(c if isinstance(c, str) else json.dumps(c, default=str), 200)})
    audit = {"verified": not anomalies, "entries": entries, "anomalies": len(anomalies), "anomaly_items": anomalies}

    # --- reversibility / artifacts / campaign ----------------------------------------------
    undo_status = str(run_row["undo_status"] or "none") if "undo_status" in run_keys else "none"
    reversibility = {
        "undo_status": undo_status,
        "can_undo": undo_status == "available",
        "pre_integrate_ref": str(run_row["pre_integrate_ref"] or "") if "pre_integrate_ref" in run_keys else "",
        "post_integrate_ref": str(run_row["post_integrate_ref"] or "") if "post_integrate_ref" in run_keys else "",
        "workspace_mode": str(run_row["workspace_mode"]),
        "effective_workspace_mode": str(run_row["effective_workspace_mode"]),
        "integrated_count": sum(1 for w in workers if str(w.get("status")) == "integrated"),
    }
    artifacts = [
        {
            "id": f"{rid}:{m['id']}",
            "type": "report",
            "kind": "report",
            "worker_id": m["id"],
            "name": f"{m['id']}.md",
            "path": f".swarm/artifacts/{_safe_slug(rid, '')}/{_safe_slug(m['id'], '')}.md",
            "scope_id": rid,
        }
        for m in members
        if m["has_report"]
    ]
    waves = sorted({m["wave"] for m in members})
    epochs = []
    for wv in waves:
        wm = [m for m in members if m["wave"] == wv]
        st = "done" if all(m["status"] == "done" for m in wm) else "active" if any(m["status"] == "working" for m in wm) else "pending"
        epochs.append({"num": wv, "status": st, "state": st, "members": len(wm)})
    run_status = str(run_row["status"])
    campaign = {
        "id": rid,
        "campaign_id": rid,
        "state": run_status,
        "paused": run_status == "paused",
        "converged": run_status == "completed",
        "epoch": next((e["num"] for e in epochs if e["status"] != "done"), waves[-1] if waves else 0),
        "max_epochs": len(waves),
        "epochs": epochs,
        "morning_digest_preview": "",
    }
    pct = round(done * 100.0 / total, 1) if total else 0.0
    overview = {
        "state": run_status,
        "goal": _s(run_row["goal"], 400),
        "progress": {"done": done, "total": total, "pct": pct},
        "steps": [
            {"id": m["id"], "name": m["name"], "state": m["status"], "role": m["role"], "wave": m["wave"], "depends_on": m["depends_on"]}
            for m in members
        ],
        "threads": [],
        "needs_you": len(pending_items),
    }
    scope_label = _s(run_row["goal"], 60)
    scope = {
        "scope_id": rid,
        "id": rid,
        "label": scope_label,
        "goal": _s(run_row["goal"], 400),
        "state": run_status,
        "depth": 0,
        "parent_scope_id": str(run_row["parent_run_id"] or "") if "parent_run_id" in run_keys else "",
        "owner_session": str(run_row["session_id"] or ""),
        "member_count": total,
        "outbox_pending_count": len(pending_items),
    }
    room = {
        "id": rid,
        "room_id": rid,
        "root_swarm_id": rid,
        "session_id": str(run_row["session_id"] or ""),
        "goal": _s(run_row["goal"], 400),
        "status": run_status,
        "created_at": float(run_row["created_at"]),
        "updated_at": float(run_row["updated_at"]),
    }
    return {
        "v": BOARD_API_VERSION,
        "room": room,
        "root_swarm_id": rid,
        "root_swarm": scope,
        "swarm": scope,
        "active_scope": scope,
        "scope_id": rid,
        "scopes": [scope],
        "scopes_tree": [scope],
        "status": {
            "members_active": active,
            "members_total": total,
            "members_pending": pending,
            "members_done": done,
            "members_error": errors,
            "run_status": run_status,
            "head_seq": head,
            "board_head_seq": head,
            "raw_head_seq": head,
            "message_count": total_events,
            "budget_frozen": breaker_frozen,
            "freeze_reason": budget["freeze_reason"],
            "suspended": run_status in {"paused", "stopped"},
            "closed": run_status in {"completed", "stopped"},
            "pause_reason": "paused by operator" if run_status == "paused" else "",
        },
        "viewer": {"session": viewer or str(run_row["session_id"] or ""), "role": "primary", "is_primary": True},
        "counts": {
            "messages": total_events,
            "members": total,
            "active": active,
            "pending": pending,
            "steps": total,
            "claims": 0,
            "verdicts": entries,
            "artifacts": len(artifacts),
            "artifacts_total": len(artifacts),
            "threads": 0,
            "outbox_pending": len(pending_items),
        },
        "tree_counts": {
            "scopes": 1,
            "members": total,
            "active": active,
            "pending": pending,
            "done": done,
            "error": errors,
            "messages": total_events,
            "artifacts": len(artifacts),
        },
        "overview": overview,
        "steps": overview["steps"],
        "members": members,
        "board": window,
        "messages": window,
        "board_has_older": has_older,
        "board_oldest_id": window[0]["id"] if window else 0,
        "board_total": total_events,
        "head_seq": head,
        "board_head_seq": head,
        "workstreams": _build_workstreams(members),
        "graph": _build_graph(rid, run_row, members),
        "reversibility": reversibility,
        "approvals": approvals,
        "pending_approvals": approvals["pending"],
        "outbox": outbox,
        "outbox_pending_count": len(pending_items),
        "campaign": campaign,
        "capacity": capacity,
        "artifacts": artifacts,
        "budget": budget,
        "finops": finops,
        "resilience": resilience,
        "audit": audit,
    }


def _state_params(
    run_id: str | None,
    session_id: str | None,
    session: str | None,
    viewer: str | None,
    stored_session_id: str | None,
    stored_session: str | None,
    scope_id: str | None,
) -> dict[str, Any]:
    return {
        "run_id": _first_text(run_id),
        "session_id": _first_text(session_id, session),
        "viewer": _first_text(viewer),
        "stored_session_id": _first_text(stored_session_id, stored_session),
        "scope_id": _first_text(scope_id),
    }


def _resolve_run_id(db_path: Path, p: dict[str, Any]) -> str | None:
    def _q(conn: sqlite3.Connection) -> str | None:
        row = _resolve_run_row(conn, **p)
        return str(row["run_id"]) if row is not None else None

    return _ro_query(db_path, _q, None)


def _require_run_id(db_path: Path, p: dict[str, Any]) -> str:
    rid = _resolve_run_id(db_path, p)
    if rid is None:
        raise HTTPException(status_code=404, detail="Target swarm run not found")
    return rid


# --- telemetry -----------------------------------------------------------------------------

def _telemetry_view(state: dict[str, Any]) -> dict[str, Any]:
    members = state.get("members", [])
    tele = state.get("telemetry", {})
    return {
        "ok": True,
        "v": BOARD_API_VERSION,
        "api_version": API_VERSION,
        "run_id": (state.get("run") or {}).get("run_id", ""),
        "aggregate": {
            "prompt_tokens": tele.get("prompt_tokens", 0),
            "cached_tokens": tele.get("cached_tokens", 0),
            "completion_tokens": tele.get("completion_tokens", 0),
            "total_tokens": tele.get("prompt_tokens", 0) + tele.get("completion_tokens", 0),
            "cache_hit_pct": tele.get("cache_hit_pct", 0.0),
            "total_cost_usd": tele.get("total_cost_usd", 0.0),
            "api_calls": tele.get("api_calls", 0),
            "steps": sum(int(m["steps"]) for m in members),
            "yield_tokens_saved": tele.get("yield_tokens_saved", 0),
        },
        "totals": dict(tele),
        "members": [
            {
                "id": m["id"],
                "session": m["session"],
                "role": m["role"],
                "status": m["status"],
                "steps": m["steps"],
                "prompt_tokens": m["prompt_tokens"],
                "cached_tokens": m["cached_tokens"],
                "completion_tokens": m["completion_tokens"],
                "tokens": m["tokens"],
                "cost_usd": m["cost_usd"],
                "cache_hit_pct": m["cache_hit_pct"],
                "model": m["model"],
                "provider": m["provider"],
            }
            for m in members
        ],
    }


# --- transcript ----------------------------------------------------------------------------

def _read_spilled_report(project_root: str, eff_mode: str, db_path: Path, rid: str, worker_id: str) -> str:
    """Bounded, symlink-safe read of .swarm/artifacts/<run>/<worker>.md; empty string when unavailable."""
    safe_run = _safe_slug(rid, "")
    safe_worker = _safe_slug(worker_id, "")
    if not safe_run or not safe_worker:
        return ""
    base = db_path.parent / "remote_artifacts" if eff_mode == "remote_scoped" else Path(project_root or "")
    if not str(base) or str(base) == "." or not base.is_dir() or _is_reparse_or_symlink(base):
        return ""
    try:
        _l, resolved = _assert_safe_contained_path(base, f".swarm/artifacts/{safe_run}/{safe_worker}.md")
        if not resolved.is_file():
            return ""
        with open(resolved, "rb") as fh:
            raw = fh.read(_MAX_ARTIFACT_BYTES + 1)
    except (ValueError, OSError):
        return ""
    return _s(raw[:_MAX_ARTIFACT_BYTES].decode("utf-8", errors="replace"), _MAX_ARTIFACT_BYTES)


def _read_transcript(
    db_path: Path,
    p: dict[str, Any],
    *,
    member: str,
    limit: int,
    after: int,
    before: int,
    include_tools: bool,
) -> dict[str, Any]:
    def _q(conn: sqlite3.Connection) -> dict[str, Any] | None:
        run = _resolve_run_row(conn, **p)
        if run is None:
            return None
        rid = str(run["run_id"])
        member_key = member.strip()
        pkt = conn.execute(
            "SELECT * FROM packets WHERE run_id=? AND (worker_id=? OR packet_id=?) LIMIT 1",
            (rid, member_key, member_key),
        ).fetchone()
        child = conn.execute(
            "SELECT * FROM child_sessions WHERE run_id=? AND (child_session_id=? OR worker_id=? OR packet_id=?) "
            "ORDER BY started_at ASC LIMIT 1",
            (rid, member_key, member_key, member_key),
        ).fetchone()
        if pkt is None and child is not None and str(child["packet_id"] or ""):
            pkt = conn.execute(
                "SELECT * FROM packets WHERE run_id=? AND packet_id=? LIMIT 1", (rid, str(child["packet_id"]))
            ).fetchone()
        tele_rows: list[sqlite3.Row] = []
        sess = str(child["child_session_id"]) if child is not None else ""
        if include_tools and sess:
            tele_rows = conn.execute(
                "SELECT * FROM telemetry WHERE run_id=? AND session_id=? ORDER BY id ASC LIMIT 500", (rid, sess)
            ).fetchall()
        board = _fetch_board_rows(conn, rid)
        return {"run": run, "pkt": pkt, "child": child, "tele": tele_rows, "board": board}

    data = _ro_query(db_path, _q, None)
    if data is None:
        raise HTTPException(status_code=404, detail="Target swarm run not found")
    run, pkt, child = data["run"], data["pkt"], data["child"]
    if pkt is None and child is None:
        raise HTTPException(status_code=404, detail=f"Member '{_s(member, 64)}' not found")
    rid = str(run["run_id"])
    wid = str(pkt["worker_id"]) if pkt is not None else str(child["worker_id"] or member)
    raw_items: list[dict[str, Any]] = []
    t0 = float(run["created_at"])
    if pkt is not None:
        pkeys = set(pkt.keys())
        goal = _s(pkt["goal"], 2000)
        raw_items.append({"ts": float(pkt["created_at"] or t0), "role": "user", "kind": "goal", "source": "packet", "content": goal, "text": goal})
        if include_tools:
            for tr in data["tele"]:
                raw_items.append(
                    {
                        "ts": float(tr["created_at"] or 0.0),
                        "role": "tool",
                        "kind": "api_call",
                        "source": "telemetry",
                        "tool_name": "api_call",
                        "content": _s(f"{tr['model']} prompt={tr['prompt_tokens']} cached={tr['cached_tokens']} completion={tr['completion_tokens']} cost=${float(tr['cost_usd']):.6f}", 300),
                        "ok": True,
                    }
                )
        res = _json_loads(str(pkt["result_json"] or "{}"), {}) if "result_json" in pkeys else {}
        end_ts = float(pkt["finished_at"] or pkt["updated_at"] or 0.0)
        if isinstance(res, dict) and res.get("summary"):
            raw_items.append(
                {
                    "ts": end_ts,
                    "role": "assistant",
                    "kind": "result",
                    "source": "packet",
                    "content": _s(res.get("summary"), 2000),
                    "text": _s(res.get("summary"), 2000),
                    "changed_files": [_s(f, 200) for f in (res.get("changed_files") or [])[:50]],
                }
            )
        report = _read_spilled_report(str(run["project_root"] or ""), str(run["effective_workspace_mode"] or ""), db_path, rid, wid)
        if report:
            raw_items.append({"ts": end_ts, "role": "assistant", "kind": "report", "source": "packet", "content": report, "text": report})
        verdict = _json_loads(str(pkt["verify_verdict_json"] or "{}"), {}) if "verify_verdict_json" in pkeys else {}
        if isinstance(verdict, dict) and verdict:
            raw_items.append(
                {
                    "ts": end_ts + 0.001,
                    "role": "tool",
                    "kind": "verification",
                    "source": "packet",
                    "tool_name": "verify",
                    "ok": verdict.get("ok") is not False,
                    "content": _s(json.dumps(verdict, default=str), 800),
                }
            )
        if str(pkt["error"] or ""):
            raw_items.append({"ts": end_ts, "role": "assistant", "kind": "error", "source": "packet", "error": True, "content": _s(pkt["error"], 800)})
    if include_tools and child is not None:
        fps_rows = _json_loads(str(child["recent_fps_json"] or "[]"), [])
        if isinstance(fps_rows, list):
            child_ts = float(child["started_at"] or t0)
            for entry in fps_rows[:50]:
                if not isinstance(entry, dict):
                    continue
                tokens = entry.get("tokens")
                token_count = len(tokens) if isinstance(tokens, list) else 0
                raw_items.append(
                    {
                        "ts": child_ts,
                        "role": "tool",
                        "kind": "tool_stream",
                        "source": "child_session",
                        "tool_name": "tool_fp",
                        "ok": True,
                        "content": _s(f"tool fingerprint {_s(entry.get('fp'), 32)} tokens={token_count}", 200),
                    }
                )
    for br in data["board"]:
        if str(br["to_member"] or "") in {wid, member} or str(br["sender"] or "") in {wid, member}:
            raw_items.append(
                {"ts": float(br["created_at"]), "role": "user" if str(br["sender"]) in {"user", "you"} else "assistant", "kind": str(br["kind"]), "source": "board", "content": _s(br["body"], 600)}
            )
    raw_items.sort(key=lambda i: i["ts"])
    for idx, it in enumerate(raw_items, start=1):
        it["id"] = idx
    head = raw_items[-1]["id"] if raw_items else 0
    window = raw_items
    if after > 0:
        window = [i for i in window if i["id"] > after]
    if before > 0:
        window = [i for i in window if i["id"] < before]
    cap = max(1, min(_MAX_TRANSCRIPT_LIMIT, limit))
    has_older = len(window) > cap and after <= 0
    window = window[-cap:]
    used = 0
    budget_items: list[dict[str, Any]] = []
    truncated_by = ""
    for it in window:
        size = len(str(it.get("content", "")).encode("utf-8")) + len(str(it.get("text", "")).encode("utf-8"))
        if budget_items and used + size > _MAX_TRANSCRIPT_BYTES:
            truncated_by = "max_bytes"
            break
        used += size
        budget_items.append(it)
    model = str(child["model"] or "") if child is not None else (str(pkt["model"] or "") if pkt is not None else "")
    state = str(child["status"] or "") if child is not None else (str(pkt["status"] or "") if pkt is not None else "")
    goal_field = _s(pkt["goal"], 500) if pkt is not None else ""
    return {
        "ok": True,
        "v": BOARD_API_VERSION,
        "api_version": API_VERSION,
        "run_id": rid,
        "member": member,
        "session": str(child["child_session_id"]) if child is not None else wid,
        "items": budget_items,
        "count": len(budget_items),
        "head": head,
        "oldest_id": budget_items[0]["id"] if budget_items else 0,
        "has_more_older": has_older,
        "total_count": len(raw_items),
        "bytes": used,
        "max_bytes": _MAX_TRANSCRIPT_BYTES,
        "include_tools": include_tools,
        "truncated": bool(truncated_by),
        "truncated_by": truncated_by,
        "live_stream": None,
        "model": model,
        "state": state,
        "goal": goal_field,
        "name": str(child["role"] or wid) if child is not None else wid,
        "kind": "worker",
        "swarm_id": rid,
        "scope_id": rid,
    }


# --- past swarms -----------------------------------------------------------------------------

def _read_pins(conn: sqlite3.Connection) -> set[str]:
    if not _table_exists(conn, "dashboard_kv"):
        return set()
    rows = conn.execute("SELECT k, v FROM dashboard_kv WHERE k LIKE 'pin:%' AND v='1'").fetchall()
    return {str(r["k"])[4:] for r in rows}


def _swarm_row(r: sqlite3.Row, pins: set[str], mine: set[str]) -> dict[str, Any]:
    status = str(r["status"])
    root = str(r["project_root"] or "")
    rid = str(r["run_id"])
    total = int(r["steps_total"] or 0)
    done = int(r["steps_done"] or 0)
    return {
        "swarm_id": rid,
        "id": rid,
        "root_swarm_id": rid,
        "scope_id": rid,
        "session_id": str(r["session_id"] or ""),
        "goal": _s(r["goal"], 400),
        "state": status,
        "status": status,
        "repo_label": Path(root.replace("\\", "/")).name if root else "",
        "project_root": "",
        "created_at": float(r["created_at"]),
        "updated_at": float(r["updated_at"]),
        "closed_at": float(r["updated_at"]) if status in {"completed", "stopped"} else None,
        "head_seq": 0,
        "integrate_branch": "",
        "cost_usd": round(float(r["cost_usd"] or 0.0), 6),
        "mine": str(r["session_id"] or "") in mine,
        "steps_total": total,
        "steps_done": done,
        "git_base_sha": str(r["pre_integrate_ref"] or ""),
        "git_landed_sha": str(r["post_integrate_ref"] or ""),
        "undo_status": str(r["undo_status"] or "none"),
        "verified": status == "completed" and total > 0 and done == total,
        "pinned": rid in pins,
        "available": True,
    }


_SWARM_SELECT = (
    "SELECT r.run_id, r.session_id, r.goal, r.status, r.project_root, r.created_at, r.updated_at, "
    "r.undo_status, r.pre_integrate_ref, r.post_integrate_ref, "
    "(SELECT COUNT(*) FROM packets p WHERE p.run_id=r.run_id) AS steps_total, "
    "(SELECT COUNT(*) FROM packets p WHERE p.run_id=r.run_id AND p.status IN ('completed','integrated')) AS steps_done, "
    "(SELECT COALESCE(SUM(t.cost_usd),0.0) FROM telemetry t WHERE t.run_id=r.run_id) AS cost_usd "
    "FROM runs r"
)


def _list_swarms(
    db_path: Path, p: dict[str, Any], *, limit: int, q: str, mine: bool, pinned: bool, repo: str
) -> dict[str, Any]:
    mine_ids = set(_session_id_candidates(p.get("viewer"), p.get("stored_session_id")))
    cap = max(1, min(100, limit))

    def _q(conn: sqlite3.Connection) -> dict[str, Any]:
        where: list[str] = []
        args: list[Any] = []
        if q:
            esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where.append("r.goal LIKE ? ESCAPE '\\'")
            args.append(f"%{esc}%")
        if repo != "all":
            cur = _resolve_run_row(conn, **{**p, "run_id": None}) if mine_ids else conn.execute(
                "SELECT * FROM runs ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
            if cur is not None and str(cur["project_root"] or ""):
                where.append("r.project_root=?")
                args.append(str(cur["project_root"]))
        if mine and mine_ids:
            where.append("r.session_id IN (" + ",".join("?" for _ in mine_ids) + ")")
            args.extend(sorted(mine_ids))
        sql = _SWARM_SELECT + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY r.updated_at DESC LIMIT ?"
        rows = conn.execute(sql, (*args, 100 if pinned else cap)).fetchall()
        pins = _read_pins(conn)
        out = [_swarm_row(r, pins, mine_ids) for r in rows]
        if pinned:
            out = [r for r in out if r["pinned"]][:cap]
        return {"ok": True, "v": BOARD_API_VERSION, "api_version": API_VERSION, "refused": False, "swarms": out, "items": out, "count": len(out), "repo": repo}

    return _ro_query(
        db_path,
        _q,
        {"ok": True, "v": BOARD_API_VERSION, "api_version": API_VERSION, "refused": False, "swarms": [], "items": [], "count": 0, "repo": repo},
    )


def _swarm_detail(db_path: Path, swarm_id: str, p: dict[str, Any]) -> dict[str, Any]:
    rid = _safe_slug(swarm_id, "")
    if not rid or rid != swarm_id.strip():
        raise HTTPException(status_code=400, detail="Invalid swarm_id")

    def _q(conn: sqlite3.Connection) -> dict[str, Any] | None:
        r = conn.execute(_SWARM_SELECT + " WHERE r.run_id=?", (rid,)).fetchone()
        if r is None:
            return None
        return _swarm_row(r, _read_pins(conn), {c for c in (p.get("viewer"), p.get("stored_session_id")) if c})

    row = _ro_query(db_path, _q, None)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Swarm '{rid}' not found")
    state = _read_state_from_db(db_path, run_id=rid)
    members = state.get("members", [])
    verdicts = [
        {"worker_id": m["id"], "ok": (m.get("verify") or {}).get("ok"), "verdict": m.get("verify")}
        for m in members
        if m.get("verify")
    ]
    return {
        "ok": True,
        "v": BOARD_API_VERSION,
        "api_version": API_VERSION,
        "available": True,
        "swarm": row,
        "goal": row["goal"],
        "head_seq": state.get("head_seq", 0),
        "git_base_sha": row["git_base_sha"],
        "git_landed_sha": row["git_landed_sha"],
        "integrate_branch": "",
        "steps": {"total": row["steps_total"], "done": row["steps_done"]},
        "verdicts": verdicts,
        "artifacts": state.get("artifacts", []),
        "scopes": state.get("scopes", []),
        "members": members,
        "state": state,
    }


def _set_pin(db_path: Path, swarm_id: str, pinned: bool | None) -> dict[str, Any]:
    rid = _safe_slug(swarm_id, "")
    if not rid or rid != swarm_id.strip():
        raise HTTPException(status_code=400, detail="Invalid swarm_id")
    with _write_tx(db_path, aux_tables=True) as conn:
        if conn.execute("SELECT 1 FROM runs WHERE run_id=?", (rid,)).fetchone() is None:
            raise HTTPException(status_code=404, detail=f"Swarm '{rid}' not found")
        cur = conn.execute("SELECT v FROM dashboard_kv WHERE k=?", (f"pin:{rid}",)).fetchone()
        new_val = (not (cur is not None and str(cur["v"]) == "1")) if pinned is None else bool(pinned)
        conn.execute(
            "INSERT INTO dashboard_kv(k, v, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(k) DO UPDATE SET v=excluded.v, updated_at=excluded.updated_at",
            (f"pin:{rid}", "1" if new_val else "0", time.time()),
        )
    return {"ok": True, "swarm_id": rid, "pinned": new_val}


# --- outbox / say / config ---------------------------------------------------------------------------

def _outbox_view(db_path: Path, p: dict[str, Any]) -> dict[str, Any]:
    def _q(conn: sqlite3.Connection) -> dict[str, Any]:
        run = _resolve_run_row(conn, **p)
        empty = {"ok": True, "v": BOARD_API_VERSION, "api_version": API_VERSION, "run_id": "", "cards": [], "pending": [], "resolved": [], "pending_count": 0}
        if run is None:
            return empty
        rid = str(run["run_id"])
        # Scope-aware listing mirroring SwarmStore.list_outbox_items_in_scope:
        # nested pyramid workers' items surface at ancestor runs and keep their
        # originating run_id (identical to rid for non-nested runs).
        scope_ids = _outbox_scope_run_ids(conn, rid)
        scope_ph = ",".join("?" for _ in scope_ids)
        rows = conn.execute(
            "SELECT item_id, run_id, worker_id, action_type, summary, payload_json, status, decision_note, created_at, updated_at "
            f"FROM outbox_items WHERE run_id IN ({scope_ph}) ORDER BY created_at ASC LIMIT 500",
            tuple(scope_ids),
        ).fetchall()
        pending: list[dict[str, Any]] = []
        resolved: list[dict[str, Any]] = []
        for r in rows:
            card = {
                "id": str(r["item_id"]),
                "card_id": str(r["item_id"]),
                "item_id": str(r["item_id"]),
                "run_id": str(r["run_id"]),
                "worker_id": str(r["worker_id"]),
                "action_type": str(r["action_type"]),
                "kind": str(r["action_type"]),
                "summary": _s(r["summary"], 400),
                "payload": _json_loads(str(r["payload_json"] or "{}"), {}),
                "status": str(r["status"]),
                "decision_note": _s(r["decision_note"], _MAX_NOTE_CHARS),
                "created_at": float(r["created_at"]),
                "updated_at": float(r["updated_at"]),
            }
            (pending if card["status"] == "pending" else resolved).append(card)
        return {**empty, "run_id": rid, "cards": pending, "pending": pending, "resolved": resolved[-50:], "pending_count": len(pending)}

    return _ro_query(
        db_path,
        _q,
        {"ok": True, "v": BOARD_API_VERSION, "api_version": API_VERSION, "run_id": "", "cards": [], "pending": [], "resolved": [], "pending_count": 0},
    )


def _persist_say(db_path: Path, p: dict[str, Any], *, kind: str, sender: str, to: str, text: str, meta: dict[str, Any]) -> dict[str, Any]:
    clean = _redact_text(text, limit=_MAX_NOTE_CHARS)
    meta_json = json.dumps(meta, default=str) if meta else "{}"
    with _write_tx(db_path, aux_tables=True) as conn:
        run = _resolve_run_row(conn, **p)
        if run is None:
            raise HTTPException(status_code=404, detail="Target swarm run not found")
        rid = str(run["run_id"])
        cur = conn.execute(
            "INSERT INTO board_messages(run_id, sender, kind, to_member, body, meta_json, created_at) VALUES(?,?,?,?,?,?,?)",
            (rid, sender, kind, to, clean, meta_json, time.time()),
        )
        msg_id = int(cur.lastrowid or 0)
    return {
        "ok": True,
        "v": BOARD_API_VERSION,
        "id": msg_id,
        "seq": msg_id,
        "run_id": rid,
        "kind": kind,
        "to": to,
        "body": clean,
        "label": f"[{kind}]",
    }


def _kv_read_config(db_path: Path) -> dict[str, str]:
    def _q(conn: sqlite3.Connection) -> dict[str, str]:
        if not _table_exists(conn, "dashboard_kv"):
            return {}
        rows = conn.execute("SELECT k, v FROM dashboard_kv WHERE k LIKE 'cfg:%'").fetchall()
        return {str(r["k"])[4:]: str(r["v"]) for r in rows}

    return _ro_query(db_path, _q, {})


def _settings_view(db_path: Path) -> dict[str, Any]:
    """Run/plan-surface view of the seven runtime settings: dashboard_kv overrides + defaults + revision.

    The monotonic revision is the REST-visible settings.changed signal for standalone clients.
    """

    def _q(conn: sqlite3.Connection) -> dict[str, str] | None:
        if not _table_exists(conn, "dashboard_kv"):
            return None
        rows = conn.execute(
            "SELECT k, v FROM dashboard_kv WHERE k LIKE 'setting:%' OR k='settings_revision'"
        ).fetchall()
        return {str(r["k"]): str(r["v"]) for r in rows}

    kv = _ro_query(db_path, _q, None) or {}
    values = {k: kv.get(f"setting:{k}", d) for k, d in _RUN_SETTING_DEFAULTS.items()}
    sources = {k: ("override" if f"setting:{k}" in kv else "default") for k in _RUN_SETTING_DEFAULTS}
    try:
        revision = int(kv.get("settings_revision") or 0)
    except ValueError:
        revision = 0
    return {"values": values, "sources": sources, "revision": revision}


def _config_response(db_path: Path) -> dict[str, Any]:
    overrides = _kv_read_config(db_path)
    values = {k: overrides.get(k, d) for k, d in _PLUGIN_CONFIG_DEFAULTS.items()}
    sources = {k: ("override" if k in overrides else "default") for k in _PLUGIN_CONFIG_DEFAULTS}
    settings_view = _settings_view(db_path)
    manifest = Path(__file__).resolve().parents[1] / "plugin.yaml"
    schema_keys: list[str] = []
    try:
        with open(manifest, "rb") as fh:
            text = fh.read(_MAX_MANIFEST_BYTES + 1)[:_MAX_MANIFEST_BYTES].decode("utf-8", errors="replace")
        block = text.split("config_schema:", 1)[1] if "config_schema:" in text else ""
        schema_keys = [m.group(1) for m in re.finditer(r"^  ([A-Za-z0-9_]{1,64}):\s*$", block, re.MULTILINE)]
    except OSError:
        schema_keys = []
    return {
        "ok": True,
        "v": BOARD_API_VERSION,
        "api_version": API_VERSION,
        "values": values,
        "sources": sources,
        "plugin": {"name": "hermes-swarm", "version": _read_plugin_version(), "read_only_settings": schema_keys},
        "settings_schema": schema_keys,
        "runtime_settings": {"values": settings_view["values"], "sources": settings_view["sources"]},
        "settings_revision": settings_view["revision"],
    }


def _validate_config_value(key: str, value: Any) -> str:
    text = str(value if value is not None else "").strip()
    if key == "display_mode":
        if text not in _DISPLAY_MODES:
            raise HTTPException(status_code=400, detail=f"display_mode must be one of {sorted(_DISPLAY_MODES)}")
    elif not _CONFIG_VALUE_RE.fullmatch(text):
        raise HTTPException(status_code=400, detail=f"Invalid value for '{key}'")
    return text


def _validate_run_setting(key: str, value: Any) -> str:
    """Validate a plugin.yaml runtime-setting value; mirrors plugin.yaml config_schema rules."""
    if key == "role_routes" and isinstance(value, dict):
        value = json.dumps(value, sort_keys=True)
    text = str(value if value is not None else "").strip()
    if key == "workspace_mode":
        if text.lower() not in _RUN_WORKSPACE_MODES:
            raise HTTPException(status_code=400, detail=f"workspace_mode must be one of {sorted(_RUN_WORKSPACE_MODES)}")
        return text.lower()
    if key == "role_routes":
        if len(text) > 4096:
            raise HTTPException(status_code=400, detail="role_routes exceeds 4096 characters")
        try:
            parsed = json.loads(text)
        except ValueError:
            raise HTTPException(status_code=400, detail="role_routes must be a JSON object")
        if not isinstance(parsed, dict):
            raise HTTPException(status_code=400, detail="role_routes must be a JSON object")
        return json.dumps(parsed, sort_keys=True)
    if key == "fallback_to_default_route":
        low = text.lower()
        if low in {"true", "1", "yes"}:
            return "true"
        if low in {"false", "0", "no"}:
            return "false"
        raise HTTPException(status_code=400, detail="fallback_to_default_route must be a boolean")
    if not text.isdigit():
        raise HTTPException(status_code=400, detail=f"{key} must be an integer >= {_RUN_SETTING_MIN[key]}")
    number = int(text)
    if number < _RUN_SETTING_MIN[key]:
        raise HTTPException(status_code=400, detail=f"{key} must be >= {_RUN_SETTING_MIN[key]}")
    return str(number)


def _apply_config_change(db_path: Path, body: dict[str, Any]) -> dict[str, Any]:
    _cap_body(body)
    op = str(body.get("op") or "set").strip().lower()
    if op not in {"set", "reset"}:
        raise HTTPException(status_code=400, detail="op must be 'set' or 'reset'")
    pairs: list[tuple[str, Any]] = []
    raw_values = body.get("values")
    if isinstance(raw_values, dict):
        pairs = [(str(k), v) for k, v in raw_values.items()]
    else:
        key = str(body.get("key") or "").strip()
        if not key:
            raise HTTPException(status_code=400, detail="key is required")
        pairs = [(key, body.get("value"))]
    changes: dict[str, str | None] = {}
    for k, v in pairs:
        if k in _PLUGIN_CONFIG_DEFAULTS:
            changes[k] = None if op == "reset" else _validate_config_value(k, v)
        elif k in _RUN_SETTING_DEFAULTS:
            changes[k] = None if op == "reset" else _validate_run_setting(k, v)
        else:
            raise HTTPException(status_code=400, detail=f"Unknown config key '{_s(k, 64)}'")
    with _write_tx(db_path, aux_tables=True) as conn:
        now = time.time()
        for k, v in changes.items():
            namespace = "cfg" if k in _PLUGIN_CONFIG_DEFAULTS else "setting"
            if v is None:
                conn.execute("DELETE FROM dashboard_kv WHERE k=?", (f"{namespace}:{k}",))
            else:
                conn.execute(
                    "INSERT INTO dashboard_kv(k, v, updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(k) DO UPDATE SET v=excluded.v, updated_at=excluded.updated_at",
                    (f"{namespace}:{k}", v, now),
                )
        rev_row = conn.execute("SELECT v FROM dashboard_kv WHERE k='settings_revision'").fetchone()
        try:
            revision = int(rev_row["v"]) if rev_row is not None else 0
        except (sqlite3.Error, ValueError):
            revision = 0
        revision += 1
        conn.execute(
            "INSERT INTO dashboard_kv(k, v, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(k) DO UPDATE SET v=excluded.v, updated_at=excluded.updated_at",
            ("settings_revision", str(revision), now),
        )
    return {**_config_response(db_path), "settings_changed": sorted(changes)}


# --- fork / artifact inline-edit (v040 route semantics on the standalone schema) ----------------


def _inline_edit_structured(status: int, error_code: str, detail: str, **extra: Any) -> dict[str, Any]:
    """Structured domain error (desktop reads error_code/http_status from the body, not the HTTP layer)."""
    return {
        "ok": False,
        "v": BOARD_API_VERSION,
        "api_version": API_VERSION,
        "error_code": error_code,
        "http_status": status,
        "detail": _s(detail, 240),
        **extra,
    }


def _apply_fork(db_path: Path, p: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Counterfactual fork: a new planned run linked to the source via runs.parent_run_id (v040 fork semantics)."""
    override_goal = body.get("override_goal")
    goal_override = _s(override_goal, _MAX_NOTE_CHARS) if isinstance(override_goal, str) and override_goal.strip() else ""
    steer_note = _s(body.get("steer_note"), _MAX_NOTE_CHARS) if body.get("steer_note") is not None else ""
    raw_seq = body.get("at_seq")
    if raw_seq is None or not str(raw_seq).strip():
        at_seq = 0
    else:
        try:
            at_seq = int(str(raw_seq).strip())
        except ValueError:
            raise HTTPException(status_code=400, detail="at_seq must be a non-negative integer")
        if at_seq < 0:
            at_seq = 0
    with _write_tx(db_path, aux_tables=True) as conn:
        src = _resolve_run_row(conn, **p)
        if src is None:
            raise HTTPException(status_code=404, detail="Target swarm run not found")
        src_rid = str(src["run_id"])
        new_rid = f"run-{uuid4().hex[:10]}"
        now = time.time()
        conn.execute(
            "INSERT INTO runs (run_id, session_id, goal, status, workspace_mode, effective_workspace_mode,"
            " configured_workspace_mode, project_root, is_git_repo, max_concurrent_children, concurrency_source,"
            " scaling_mode, tier_count, lead_count, workers_per_lead, depth, max_swarm_depth, max_total_packets,"
            " packet_timeout_s, prefix_sha256, budget_directive, posture, parent_run_id, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                new_rid, "", goal_override or str(src["goal"] or ""), "planned",
                str(src["workspace_mode"] or ""), str(src["effective_workspace_mode"] or ""),
                str(src["configured_workspace_mode"] or ""), str(src["project_root"] or ""),
                int(src["is_git_repo"] or 0), int(src["max_concurrent_children"] or 0),
                str(src["concurrency_source"] or ""), str(src["scaling_mode"] or ""),
                int(src["tier_count"] or 0), int(src["lead_count"] or 0), int(src["workers_per_lead"] or 0),
                int(src["depth"] or 0), int(src["max_swarm_depth"] or 0), int(src["max_total_packets"] or 0),
                int(src["packet_timeout_s"] or 0), str(src["prefix_sha256"] or ""),
                str(src["budget_directive"] or ""), str(src["posture"] or "standard"), src_rid, now, now,
            ),
        )
        meta = {
            "source_run_id": src_rid,
            "at_seq": at_seq,
            "steer_note": steer_note,
            "override_goal_applied": bool(goal_override),
            "created_at": now,
        }
        conn.execute(
            "INSERT INTO dashboard_kv(k, v, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(k) DO UPDATE SET v=excluded.v, updated_at=excluded.updated_at",
            (f"fork_meta:{new_rid}", json.dumps(meta), now),
        )
    return {
        "ok": True,
        "v": BOARD_API_VERSION,
        "api_version": API_VERSION,
        "source_run_id": src_rid,
        "at_seq": at_seq,
        "forked_scope_id": new_rid,
        "scope_id": new_rid,
        "run_id": new_rid,
        "steer_note_applied": bool(steer_note),
    }


def _apply_inline_edit(db_path: Path, p: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Apply a bounded line/text edit to a run-rooted artifact file (v040 inline-edit semantics).

    Target base mirrors _read_artifact_from_db (remote_artifacts for remote_scoped, else project_root).
    Path safety: _normalize_rel_path (device/UNC/ADS/trailing-dot-space/traversal) + .git segment ban,
    then symlink-before-I/O containment via _assert_safe_contained_path. Atomic temp+os.replace write.
    """
    raw_path = body.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return _inline_edit_structured(400, "bad_path", "path is required")
    try:
        norm = _normalize_rel_path(raw_path)
    except ValueError as exc:
        return _inline_edit_structured(400, "bad_path", str(exc))
    if any(seg == ".git" for seg in norm.split("/")):
        return _inline_edit_structured(403, "forbidden", "editing .git paths is forbidden")

    def _q(conn: sqlite3.Connection) -> dict[str, Any] | None:
        row = _resolve_run_row(conn, **p)
        if row is None:
            return None
        return {
            "run_id": str(row["run_id"]),
            "project_root": str(row["project_root"] or ""),
            "eff_mode": str(row["effective_workspace_mode"] or ""),
        }

    info = _ro_query(db_path, _q, None)
    if info is None:
        return _inline_edit_structured(404, "not_found", "Target swarm run not found")
    if info["eff_mode"] == "remote_scoped":
        base = db_path.parent / "remote_artifacts"
    else:
        base = Path(info["project_root"])
    if not base.is_dir():
        return _inline_edit_structured(404, "not_found", "Artifact base directory unavailable")
    try:
        cur, _resolved_target = _assert_safe_contained_path(base, norm)
    except ValueError as exc:
        return _inline_edit_structured(403, "forbidden", str(exc))
    if not cur.exists():
        return _inline_edit_structured(404, "not_found", f"Artifact '{norm}' not found")
    try:
        with open(cur, "rb") as fh:
            raw = fh.read(_MAX_ARTIFACT_BYTES + 1)
    except OSError:
        return _inline_edit_structured(404, "not_found", f"Artifact '{norm}' unavailable")
    if len(raw) > _MAX_ARTIFACT_BYTES:
        return _inline_edit_structured(413, "too_large", "Artifact exceeds the inline-edit size cap")
    text = raw.decode("utf-8", errors="replace")
    new_text = body.get("new_text")
    old_text = body.get("old_text")
    line_no = body.get("line")
    applied = 0
    if isinstance(new_text, str) and isinstance(line_no, int) and not isinstance(line_no, bool):
        lines = text.splitlines(keepends=True)
        if line_no < 1 or line_no > len(lines):
            return _inline_edit_structured(409, "edit_conflict", "line is outside the file")
        ending_match = re.search(r"\r\n|\n|\r", lines[line_no - 1])
        ending = ending_match.group(0) if ending_match else "\n"
        lines[line_no - 1] = new_text + ending
        text = "".join(lines)
        applied = 1
    elif isinstance(old_text, str) and isinstance(new_text, str) and old_text:
        if old_text not in text:
            return _inline_edit_structured(409, "edit_conflict", "old_text not found; the file changed")
        text = text.replace(old_text, new_text, 1)
        applied = 1
    elif isinstance(body.get("content"), str):
        content = body["content"]
        if len(content) > _MAX_EDIT_CHARS:
            return _inline_edit_structured(400, "bad_request", f"content exceeds {_MAX_EDIT_CHARS} characters")
        text = content
        applied = 1
    else:
        return _inline_edit_structured(400, "bad_request", "provide line+new_text, old_text+new_text, or content")
    new_bytes = text.encode("utf-8")
    if len(new_bytes) > _MAX_ARTIFACT_BYTES:
        return _inline_edit_structured(413, "too_large", "Edited artifact exceeds the size cap")
    tmp = cur.with_name(f".{cur.name}.inline-{uuid4().hex[:8]}")
    try:
        tmp.write_bytes(new_bytes)
        os.replace(tmp, cur)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        return _inline_edit_structured(500, "write_failed", "Atomic write failed")
    return {
        "ok": True,
        "v": BOARD_API_VERSION,
        "api_version": API_VERSION,
        "action": "artifact_inline_edit",
        "run_id": info["run_id"],
        "path": norm,
        "line": line_no if isinstance(line_no, int) and not isinstance(line_no, bool) else 0,
        "applied": applied,
        "landed": True,
        "file_written": True,
        "sha256": hashlib.sha256(new_bytes).hexdigest(),
        "bytes": len(new_bytes),
        "artifact_id": 0,
        "previous_artifact_id": 0,
    }


# --- brief / audit / replay / flamegraph ---------------------------------------------------------------

def _try_artifact(db_path: Path, rid: str, kind: str) -> dict[str, Any] | None:
    try:
        art = _read_artifact_from_db(db_path, run_id=rid, kind=kind)
    except HTTPException as exc:
        if exc.status_code == 404:
            return None
        raise
    return {**art, "content": _s(art["content"], _MAX_ARTIFACT_BYTES)}


def _brief_view(db_path: Path, p: dict[str, Any]) -> dict[str, Any]:
    state = _read_state_from_db(db_path, **p)
    run = state.get("run")
    if not run:
        return {"ok": True, "v": BOARD_API_VERSION, "run_id": "", "brief": None, "handover": {"available": False, "content": "", "truncated": False}, "summary": "", "workstreams": []}
    rid = run["run_id"]
    handover = _try_artifact(db_path, rid, "handover")
    extra = _ro_query(
        db_path,
        lambda c: c.execute("SELECT requirements_json, dead_ends_json FROM runs WHERE run_id=?", (rid,)).fetchone(),
        None,
    )
    reqs = _json_loads(str(extra["requirements_json"] or "[]"), []) if extra is not None else []
    dead = _json_loads(str(extra["dead_ends_json"] or "[]"), []) if extra is not None else []
    prog = state["overview"]["progress"]
    summary = f"{_s(run['goal'], 160)} - {prog['done']}/{prog['total']} packets done ({run['status']})"
    return {
        "ok": True,
        "v": BOARD_API_VERSION,
        "api_version": API_VERSION,
        "run_id": rid,
        "brief": {
            "goal": _s(run["goal"], 400),
            "status": run["status"],
            "posture": run["posture"],
            "budget_directive": run["budget_directive"],
            "requirements": [_s(x, 200) for x in reqs[:50]] if isinstance(reqs, list) else [],
            "dead_ends": [_s(x, 200) for x in dead[:50]] if isinstance(dead, list) else [],
        },
        "summary": summary,
        "digest": summary,
        "morning_digest": summary,
        "handover": {
            "available": handover is not None,
            "content": handover["content"] if handover else "",
            "truncated": bool(handover and handover.get("truncated")),
        },
        "progress": prog,
        "workstreams": state["workstreams"],
        "packets": {"total": prog["total"], "done": prog["done"], "active": state["status"]["members_active"], "pending": state["status"]["members_pending"]},
    }


def _audit_view(db_path: Path, p: dict[str, Any]) -> dict[str, Any]:
    state = _read_state_from_db(db_path, **p)
    run = state.get("run")
    if not run:
        return {"ok": True, "v": BOARD_API_VERSION, "run_id": "", "verified": True, "valid": True, "entries": 0, "count": 0, "anomalies": [], "scope_healthy": True, "proof_capsule": {"available": False}}
    rid = run["run_id"]
    anomalies = list(state["audit"]["anomaly_items"])
    proof = _try_artifact(db_path, rid, "proof")
    proof_info: dict[str, Any] = {"available": proof is not None}
    if proof is not None:
        raw = _redact_text(proof["content"], limit=0)
        proof_info["sha256"] = hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()
        proof_info["truncated"] = bool(proof.get("truncated"))
        if not proof.get("truncated") and not isinstance(_json_loads(proof["content"], None), dict):
            anomalies.append({"worker_id": "", "kind": "proof_capsule_invalid", "detail": "proof_capsule.json is not a JSON object"})
    scope_healthy = bool(state["workspace"]["scope_healthy"])
    if not scope_healthy:
        anomalies.append({"worker_id": "", "kind": "scope_unhealthy", "detail": "workspace scope is not healthy"})
    return {
        "ok": True,
        "v": BOARD_API_VERSION,
        "api_version": API_VERSION,
        "run_id": rid,
        "verified": not anomalies,
        "valid": not anomalies,
        "entries": state["audit"]["entries"],
        "count": state["audit"]["entries"],
        "anomalies": anomalies,
        "scope_healthy": scope_healthy,
        "proof_capsule": proof_info,
    }


def _timeline_events(state: dict[str, Any]) -> list[dict[str, Any]]:
    run = state["run"]
    t0 = float(run["created_at"])
    evs: list[dict[str, Any]] = [{"ts": t0, "kind": "run_started", "member": "", "state": run["status"]}]
    for m in state["members"]:
        evs.append({"ts": float(m["since_ts"] or t0), "kind": "queued", "member": m["id"], "state": "waiting"})
        if m["started_ts"]:
            evs.append({"ts": float(m["started_ts"]), "kind": "started", "member": m["id"], "state": "working"})
        if m["stopped_ts"]:
            evs.append({"ts": float(m["stopped_ts"]), "kind": "finished", "member": m["id"], "state": m["status"]})
    for e in evs:
        e["ts"] = max(t0, float(e["ts"]))
    evs.sort(key=lambda e: e["ts"])
    for i, e in enumerate(evs, start=1):
        e["seq"] = i
        e["id"] = i
        e["ts_rel_ms"] = int(max(0.0, e["ts"] - t0) * 1000)
    return evs


def _replay_view(db_path: Path, p: dict[str, Any], seq: int) -> dict[str, Any]:
    state = _read_state_from_db(db_path, **p)
    if not state.get("run"):
        return {"ok": True, "v": BOARD_API_VERSION, "run_id": "", "seq": 0, "head_seq": 0, "events": [], "members": []}
    events = _timeline_events(state)
    head = events[-1]["seq"] if events else 0
    at = head if seq <= 0 else min(seq, head)
    upto = events[:at]
    member_state: dict[str, str] = {m["id"]: "pending" for m in state["members"]}
    for e in upto:
        if e["member"]:
            member_state[e["member"]] = e["state"]
    return {
        "ok": True,
        "v": BOARD_API_VERSION,
        "api_version": API_VERSION,
        "run_id": state["run"]["run_id"],
        "seq": at,
        "head_seq": head,
        "events": events,
        "members": [{"id": k, "state": v} for k, v in member_state.items()],
        "counts": {"events": len(upto), "done": sum(1 for v in member_state.values() if v == "done")},
    }


def _flame_view(db_path: Path, p: dict[str, Any]) -> dict[str, Any]:
    state = _read_state_from_db(db_path, **p)
    if not state.get("run"):
        return {"ok": True, "v": BOARD_API_VERSION, "run_id": "", "spans": [], "total_ms": 0}
    run = state["run"]
    t0 = float(run["created_at"])
    by_id = {m["id"]: m for m in state["members"]}
    depth_cache: dict[str, int] = {}

    def depth(mid: str, seen: frozenset[str] = frozenset()) -> int:
        if mid in depth_cache:
            return depth_cache[mid]
        if mid in seen or mid not in by_id:
            return 0
        deps = [d for d in by_id[mid]["depends_on"] if d in by_id]
        val = 1 + max((depth(d, seen | {mid}) for d in deps), default=0)
        depth_cache[mid] = val
        return val

    spans: list[dict[str, Any]] = []
    end_ms = 0
    for m in state["members"]:
        start = m["started_ts"] or m["since_ts"] or t0
        start_ms = int(max(0.0, float(start) - t0) * 1000)
        dur = int(m["duration_ms"] or 0)
        if not dur and m["started_ts"] and m["stopped_ts"]:
            dur = int(max(0.0, float(m["stopped_ts"]) - float(m["started_ts"])) * 1000)
        end_ms = max(end_ms, start_ms + dur)
        spans.append(
            {
                "id": m["id"],
                "spanId": m["id"],
                "key": m["id"],
                "label": m["name"],
                "title": m["name"],
                "session": m["session"],
                "role": m["role"],
                "wave": m["wave"],
                "parent": (m["depends_on"] or [run["run_id"]])[0],
                "depth": depth(m["id"]),
                "startMs": start_ms,
                "durMs": dur,
                "tokens": m["tokens"],
                "costUsd": m["cost_usd"],
                "state": m["status"],
                "critical": False,
            }
        )
    if spans:
        crit = max(spans, key=lambda s: s["startMs"] + s["durMs"])
        cur: str | None = crit["id"]
        guard = 0
        while cur in by_id and guard < 1000:
            guard += 1
            for s in spans:
                if s["id"] == cur:
                    s["critical"] = True
            deps = [d for d in by_id[cur]["depends_on"] if d in by_id]
            cur = max(deps, key=lambda d: next(s["startMs"] + s["durMs"] for s in spans if s["id"] == d)) if deps else None
    return {
        "ok": True,
        "v": BOARD_API_VERSION,
        "api_version": API_VERSION,
        "run_id": run["run_id"],
        "root": {"id": run["run_id"], "label": _s(run["goal"], 60)},
        "spans": spans,
        "total_ms": end_ms,
    }


# --- attachments / unsupported surfaces -----------------------------------------------------------------

def _unsupported(feature: str, detail: str) -> dict[str, Any]:
    return {
        "ok": False,
        "v": BOARD_API_VERSION,
        "supported": False,
        "error_code": "unsupported_in_standalone",
        "http_status": 501,
        "feature": feature,
        "error": detail,
    }


def _read_attachment(db_path: Path, p: dict[str, Any], item_id: str) -> dict[str, Any]:
    if not _ITEM_ID_RE.fullmatch(item_id) or ".." in item_id:
        raise HTTPException(status_code=400, detail="Invalid attachment id")
    rid = _require_run_id(db_path, p)
    run = _ro_query(db_path, lambda c: c.execute("SELECT project_root, effective_workspace_mode FROM runs WHERE run_id=?", (rid,)).fetchone(), None)
    if run is None or str(run["effective_workspace_mode"] or "") == "remote_scoped":
        raise HTTPException(status_code=404, detail="Attachment unavailable")
    root = Path(str(run["project_root"] or ""))
    safe_run = _safe_slug(rid, "")
    if not safe_run or not root.is_dir() or _is_reparse_or_symlink(root):
        raise HTTPException(status_code=404, detail="Attachment unavailable")
    try:
        _l, target = _assert_safe_contained_path(root, f".swarm/attachments/{safe_run}/{item_id}")
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Attachment not found")
        with open(target, "rb") as fh:
            raw = fh.read(_MAX_ARTIFACT_BYTES + 1)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Attachment unavailable") from exc
    except OSError as exc:
        raise HTTPException(status_code=404, detail="Attachment unavailable") from exc
    truncated = len(raw) > _MAX_ARTIFACT_BYTES
    data = raw[:_MAX_ARTIFACT_BYTES]
    return {
        "ok": True,
        "v": BOARD_API_VERSION,
        "item_id": item_id,
        "run_id": rid,
        "name": item_id,
        "size": len(data),
        "truncated": truncated,
        "sha256": hashlib.sha256(data).hexdigest(),
        "content_base64": base64.b64encode(data).decode("ascii"),
    }


_CONTROL_ALIASES = {
    "approve": "approve_outbox",
    "approved": "approve_outbox",
    "accept": "approve_outbox",
    "reject": "dismiss_outbox",
    "rejected": "dismiss_outbox",
    "deny": "dismiss_outbox",
    "dismiss": "dismiss_outbox",
    "reset": "reset_breaker",
    "halt": "stop",
    "undo_scope": "undo",
}


def _canon_action(raw: Any) -> str:
    a = str(raw or "").strip().lower()
    return _CONTROL_ALIASES.get(a, a)


def _say_dispatch(db_path: Path, body: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    _cap_body(body)
    action = _canon_action(body.get("action"))
    run_id, session_id = p.get("run_id"), p.get("session_id")
    if action in {"pause", "resume", "stop", "reset_breaker", "undo"}:
        rid = _require_run_id(db_path, p)
        return _apply_control_action(db_path, action=action, run_id=rid)
    if action == "outbox_list":
        return _outbox_view(db_path, p)
    if action in {"outbox_batch_approve", "outbox_batch_reject"}:
        ids = body.get("card_ids")
        if not isinstance(ids, list):
            raise HTTPException(status_code=400, detail="card_ids must be a list")
        if len(ids) > _MAX_ITEM_IDS:
            raise HTTPException(status_code=400, detail=f"card_ids exceeds maximum allowed count ({_MAX_ITEM_IDS})")
        clean = [str(x).strip() for x in ids if str(x).strip()]
        if not clean:
            raise HTTPException(status_code=400, detail="card_ids must not be empty")
        note = str(body.get("reason") or body.get("note") or "")
        rid = _require_run_id(db_path, p)
        _apply_control_action(db_path, action="approve_outbox" if action.endswith("approve") else "dismiss_outbox", run_id=rid, item_ids=clean, note=note)
        key = "approved" if action.endswith("approve") else "rejected"
        return {"ok": True, "v": BOARD_API_VERSION, "count": len(clean), key: clean, "dry_run": False, "run_id": rid}
    if action == "request_changes":
        comments = body.get("comments")
        if not isinstance(comments, list):
            raise HTTPException(status_code=400, detail="comments must be a list")
        if len(comments) > _MAX_COMMENTS:
            raise HTTPException(status_code=400, detail=f"comments exceeds maximum allowed count ({_MAX_COMMENTS})")
        lines = []
        for c in comments:
            if isinstance(c, dict):
                lines.append(f"{_s(c.get('path'), 80)}:{int(c.get('line') or 0)} {_s(c.get('body'), 120)}")
        text = f"Request changes ({len(lines)} comments) " + " | ".join(lines)
        out = _persist_say(db_path, p, kind="request_changes", sender=_safe_slug(str(body.get("viewer") or "user"), "user"), to="", text=text, meta={"path": _s(body.get("path"), 200), "artifact_id": int(body.get("artifact_id") or 0)})
        out["label"] = f"[Request Changes ({len(lines)} comments)]"
        return out
    if action in {"", "say", "note", "post", "mention", "message"}:
        text = _first_text(body.get("text"), body.get("body"), body.get("message"), body.get("note"), body.get("content")) or ""
        if not text:
            raise HTTPException(status_code=400, detail="text is required")
        if len(text) > _MAX_NOTE_CHARS:
            raise HTTPException(status_code=400, detail=f"text exceeds maximum allowed length ({_MAX_NOTE_CHARS} characters)")
        to = _safe_slug(str(body.get("to") or body.get("member") or ""), "")
        mentions = body.get("mentions")
        if isinstance(mentions, list) and len(mentions) > _MAX_ITEM_IDS:
            raise HTTPException(status_code=400, detail=f"mentions exceeds maximum allowed count ({_MAX_ITEM_IDS})")
        if not to and isinstance(mentions, list) and mentions:
            to = _safe_slug(str(mentions[0]), "")
        if not to:
            at = _AT_MENTION_RE.search(text)
            to = _safe_slug(at.group(1), "") if at else ""
        kind = "mention" if to or "@" in text else "note"
        return _persist_say(db_path, p, kind=kind, sender=_safe_slug(str(body.get("viewer") or "user"), "user"), to=to, text=text, meta={"run": bool(run_id or session_id)})
    return _unsupported(action, f"Board action '{_s(action, 64)}' is not available in standalone REST mode")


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
            viewer: str | None = Query(default=None),
            stored_session_id: str | None = Query(default=None),
            stored_session: str | None = Query(default=None),
            scope_id: str | None = Query(default=None),
            board_limit: int = Query(default=100, ge=1, le=_MAX_BOARD_LIMIT),
            board_before: int = Query(default=0, ge=0),
        ) -> dict[str, Any]:
            p = _state_params(run_id, session_id, session, viewer, stored_session_id, stored_session, scope_id)
            db_path = self._resolve_db_path(services)
            state = _read_state_from_db(db_path, **p, board_limit=board_limit, board_before=board_before)
            state["settings"] = _settings_view(db_path)
            return state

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

        @router.api_route("/artifact", methods=["GET", "HEAD"])
        def get_artifact(
            run_id: str = Query(...),
            kind: str = Query(default="handover"),
            worker_id: str = Query(default=""),
        ) -> dict[str, Any]:
            db_path = self._resolve_db_path(services)
            return _read_artifact_from_db(
                db_path, run_id=run_id, kind=kind, worker_id=worker_id
            )

        @router.post("/control")
        def post_control(body: dict[str, Any]) -> dict[str, Any]:
            action = str(body.get("action") or "").strip().lower()
            run_id = str(body.get("run_id") or "").strip() or None
            session_id = (
                str(body.get("session_id") or body.get("session") or "").strip() or None
            )
            raw_ids = body.get("item_ids")
            if raw_ids is not None and not isinstance(raw_ids, list):
                raise HTTPException(status_code=400, detail="item_ids must be a list")
            item_ids = [str(x) for x in raw_ids] if isinstance(raw_ids, list) else None
            note = str(body.get("note") or body.get("reason") or "")
            db_path = self._resolve_db_path(services)
            return _apply_control_action(
                db_path,
                action=action,
                run_id=run_id,
                session_id=session_id,
                item_ids=item_ids,
                note=note,
            )

        def _body_params(body: dict[str, Any]) -> dict[str, Any]:
            def g(*keys: str) -> str | None:
                return _first_text(*(body.get(k) if isinstance(body.get(k), str) else None for k in keys))

            return _state_params(
                g("run_id"), g("session_id"), g("session"), g("viewer"),
                g("stored_session_id"), g("stored_session"), g("scope_id", "swarm"),
            )

        @router.api_route("/telemetry", methods=["GET", "HEAD"])
        def get_telemetry(
            run_id: str | None = Query(default=None),
            session_id: str | None = Query(default=None),
            session: str | None = Query(default=None),
            viewer: str | None = Query(default=None),
            stored_session_id: str | None = Query(default=None),
            stored_session: str | None = Query(default=None),
            scope_id: str | None = Query(default=None),
        ) -> dict[str, Any]:
            p = _state_params(run_id, session_id, session, viewer, stored_session_id, stored_session, scope_id)
            return _telemetry_view(_read_state_from_db(self._resolve_db_path(services), **p))

        @router.api_route("/transcript", methods=["GET", "HEAD"])
        def get_transcript(
            member: str = Query(..., min_length=1, max_length=256),
            run_id: str | None = Query(default=None),
            session_id: str | None = Query(default=None),
            session: str | None = Query(default=None),
            viewer: str | None = Query(default=None),
            stored_session_id: str | None = Query(default=None),
            stored_session: str | None = Query(default=None),
            scope_id: str | None = Query(default=None),
            limit: int = Query(default=100, ge=1, le=_MAX_TRANSCRIPT_LIMIT),
            after: int = Query(default=0, ge=0),
            before: int = Query(default=0, ge=0),
            include_tools: bool = Query(default=False),
        ) -> dict[str, Any]:
            p = _state_params(run_id, session_id, session, viewer, stored_session_id, stored_session, scope_id)
            return _read_transcript(
                self._resolve_db_path(services), p,
                member=member, limit=limit, after=after, before=before, include_tools=include_tools,
            )

        @router.api_route("/swarms", methods=["GET", "HEAD"])
        def get_swarms(
            viewer: str | None = Query(default=None),
            stored_session_id: str | None = Query(default=None),
            stored_session: str | None = Query(default=None),
            repo: str = Query(default="current"),
            limit: int = Query(default=50, ge=1, le=100),
            q: str = Query(default="", max_length=200),
            mine: bool = Query(default=False),
            pinned: bool = Query(default=False),
        ) -> dict[str, Any]:
            p = _state_params(None, None, None, viewer, stored_session_id, stored_session, None)
            return _list_swarms(
                self._resolve_db_path(services), p,
                limit=limit, q=q.strip(), mine=mine, pinned=pinned, repo="all" if repo == "all" else "current",
            )

        @router.api_route("/swarms/detail", methods=["GET", "HEAD"])
        def get_swarm_detail(
            swarm_id: str | None = Query(default=None),
            run_id: str | None = Query(default=None),
            swarm: str | None = Query(default=None),
            viewer: str | None = Query(default=None),
            stored_session_id: str | None = Query(default=None),
            stored_session: str | None = Query(default=None),
        ) -> dict[str, Any]:
            sid = _first_text(swarm_id, run_id, swarm)
            if not sid:
                raise HTTPException(status_code=400, detail="swarm_id is required")
            p = _state_params(None, None, None, viewer, stored_session_id, stored_session, None)
            return _swarm_detail(self._resolve_db_path(services), sid, p)

        @router.post("/swarms/pin")
        def post_swarm_pin(body: dict[str, Any]) -> dict[str, Any]:
            _cap_body(body)
            sid = _first_text(body.get("swarm_id") if isinstance(body.get("swarm_id"), str) else None,
                              body.get("run_id") if isinstance(body.get("run_id"), str) else None)
            if not sid:
                raise HTTPException(status_code=400, detail="swarm_id is required")
            pinned = body.get("pinned")
            if pinned is not None and not isinstance(pinned, bool):
                raise HTTPException(status_code=400, detail="pinned must be a boolean")
            return _set_pin(self._resolve_db_path(services), sid, pinned)

        @router.api_route("/outbox", methods=["GET", "HEAD"])
        def get_outbox(
            run_id: str | None = Query(default=None),
            session_id: str | None = Query(default=None),
            session: str | None = Query(default=None),
            viewer: str | None = Query(default=None),
            stored_session_id: str | None = Query(default=None),
            stored_session: str | None = Query(default=None),
            scope_id: str | None = Query(default=None),
        ) -> dict[str, Any]:
            p = _state_params(run_id, session_id, session, viewer, stored_session_id, stored_session, scope_id)
            return _outbox_view(self._resolve_db_path(services), p)

        @router.post("/approvals/resolve")
        def post_approvals_resolve(body: dict[str, Any]) -> dict[str, Any]:
            _cap_body(body)
            action = _canon_action(body.get("action"))
            if action not in {"approve_outbox", "dismiss_outbox"}:
                raise HTTPException(status_code=400, detail="action must be approve or reject")
            raw_ids = body.get("item_ids")
            if raw_ids is None and body.get("id") is not None:
                raw_ids = [body.get("id")]
            if not isinstance(raw_ids, list) or not raw_ids:
                raise HTTPException(status_code=400, detail="id or item_ids is required")
            if len(raw_ids) > _MAX_ITEM_IDS:
                raise HTTPException(status_code=400, detail=f"item_ids exceeds maximum allowed count ({_MAX_ITEM_IDS})")
            db_path = self._resolve_db_path(services)
            rid = _require_run_id(db_path, _body_params(body))
            ids = [str(x) for x in raw_ids]
            state = _apply_control_action(
                db_path, action=action, run_id=rid, item_ids=ids, note=str(body.get("note") or body.get("reason") or "")
            )
            return {**state, "resolved_ids": ids, "decision": "approved" if action == "approve_outbox" else "dismissed"}

        @router.post("/campaign/control")
        def post_campaign_control(body: dict[str, Any]) -> dict[str, Any]:
            _cap_body(body)
            action = _canon_action(body.get("action"))
            if action not in {"pause", "resume", "stop", "reset_breaker", "undo"}:
                raise HTTPException(status_code=400, detail="Unsupported campaign action")
            db_path = self._resolve_db_path(services)
            rid = _require_run_id(db_path, _body_params(body))
            return _apply_control_action(db_path, action=action, run_id=rid, note=str(body.get("note") or body.get("reason") or ""))

        @router.post("/say")
        def post_say(body: dict[str, Any]) -> dict[str, Any]:
            return _say_dispatch(self._resolve_db_path(services), body, _body_params(body))

        @router.api_route("/brief", methods=["GET", "HEAD"])
        def get_brief(
            run_id: str | None = Query(default=None),
            session_id: str | None = Query(default=None),
            session: str | None = Query(default=None),
            viewer: str | None = Query(default=None),
            stored_session_id: str | None = Query(default=None),
            stored_session: str | None = Query(default=None),
            scope_id: str | None = Query(default=None),
            campaign_id: str | None = Query(default=None),
        ) -> dict[str, Any]:
            p = _state_params(run_id, session_id, session, viewer, stored_session_id, stored_session, scope_id)
            return _brief_view(self._resolve_db_path(services), p)

        @router.api_route("/audit/verify", methods=["GET", "HEAD"])
        def get_audit_verify(
            run_id: str | None = Query(default=None),
            session_id: str | None = Query(default=None),
            session: str | None = Query(default=None),
            viewer: str | None = Query(default=None),
            stored_session_id: str | None = Query(default=None),
            stored_session: str | None = Query(default=None),
            scope_id: str | None = Query(default=None),
        ) -> dict[str, Any]:
            p = _state_params(run_id, session_id, session, viewer, stored_session_id, stored_session, scope_id)
            return _audit_view(self._resolve_db_path(services), p)

        @router.api_route("/replay", methods=["GET", "HEAD"])
        def get_replay(
            run_id: str | None = Query(default=None),
            session_id: str | None = Query(default=None),
            session: str | None = Query(default=None),
            viewer: str | None = Query(default=None),
            stored_session_id: str | None = Query(default=None),
            stored_session: str | None = Query(default=None),
            scope_id: str | None = Query(default=None),
            seq: int = Query(default=0, ge=0),
        ) -> dict[str, Any]:
            p = _state_params(run_id, session_id, session, viewer, stored_session_id, stored_session, scope_id)
            return _replay_view(self._resolve_db_path(services), p, seq)

        @router.api_route("/flamegraph", methods=["GET", "HEAD"])
        def get_flamegraph(
            run_id: str | None = Query(default=None),
            session_id: str | None = Query(default=None),
            session: str | None = Query(default=None),
            viewer: str | None = Query(default=None),
            stored_session_id: str | None = Query(default=None),
            stored_session: str | None = Query(default=None),
            scope_id: str | None = Query(default=None),
        ) -> dict[str, Any]:
            p = _state_params(run_id, session_id, session, viewer, stored_session_id, stored_session, scope_id)
            return _flame_view(self._resolve_db_path(services), p)

        @router.api_route("/plugin-config", methods=["GET", "HEAD"])
        def get_plugin_config() -> dict[str, Any]:
            return _config_response(self._resolve_db_path(services))

        @router.post("/plugin-config")
        def post_plugin_config(body: dict[str, Any]) -> dict[str, Any]:
            return _apply_config_change(self._resolve_db_path(services), body)

        @router.post("/fork")
        def post_fork(body: dict[str, Any]) -> dict[str, Any]:
            _cap_body(body)
            goal = body.get("override_goal")
            if isinstance(goal, str) and len(goal) > _MAX_NOTE_CHARS:
                raise HTTPException(status_code=400, detail=f"override_goal exceeds maximum allowed length ({_MAX_NOTE_CHARS} characters)")
            return _apply_fork(self._resolve_db_path(services), _body_params(body), body)

        @router.post("/artifact/inline-edit")
        def post_inline_edit(body: dict[str, Any]) -> dict[str, Any]:
            _cap_body(body)
            try:
                _normalize_rel_path(str(body.get("path") or ""))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=_redact_text(str(exc))) from exc
            new_text = body.get("new_text")
            if new_text is not None and (not isinstance(new_text, str) or len(new_text) > _MAX_EDIT_CHARS):
                raise HTTPException(status_code=400, detail=f"new_text must be a string up to {_MAX_EDIT_CHARS} characters")
            return _apply_inline_edit(self._resolve_db_path(services), _body_params(body), body)

        @router.api_route("/attachment/{item_id}", methods=["GET", "HEAD"])
        def get_attachment(
            item_id: str,
            run_id: str | None = Query(default=None),
            session_id: str | None = Query(default=None),
            session: str | None = Query(default=None),
            viewer: str | None = Query(default=None),
            stored_session_id: str | None = Query(default=None),
            stored_session: str | None = Query(default=None),
            scope_id: str | None = Query(default=None),
        ) -> dict[str, Any]:
            p = _state_params(run_id, session_id, session, viewer, stored_session_id, stored_session, scope_id)
            return _read_attachment(self._resolve_db_path(services), p, item_id)

        return router


dashboard_backend = SwarmDashboardBackend()
