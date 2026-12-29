"""Standalone pure-REST JSON dashboard backend for hermes-swarm.

Mounted at /api/plugins/hermes-swarm with buffered JSON endpoints (/state, /runs, /control)
for full plugins.isolation: host compatibility.
"""

from __future__ import annotations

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

from fastapi import APIRouter, HTTPException, Query
from hermes_sdk.services import DashboardServices, configure_sqlite

API_VERSION = 1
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


def _read_state_from_db(
    db_path: Path,
    *,
    run_id: str | None = None,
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
        return _empty_state()
    child_rows: list[sqlite3.Row] = []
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
        pkt_cols = {
            str(c["name"])
            for c in conn.execute("PRAGMA table_info(packets)").fetchall()
        }
        extra_pkt_cols = [
            col
            for col in ("wave", "depends_on_json", "packet_kind", "started_at", "finished_at", "result_json")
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
            outbox_rows = conn.execute(
                "SELECT item_id, run_id, worker_id, action_type, summary, payload_json, "
                "status, decision_note, created_at, updated_at "
                "FROM outbox_items WHERE run_id=? ORDER BY created_at ASC",
                (rid,),
            ).fetchall()
        except sqlite3.OperationalError as exc:
            if _is_lock_error(exc):
                raise
            outbox_rows = []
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
    cb_reason = str(cb_row["reason"] or "") if cb_row else ""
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

    runs = [dict(r) for r in rows]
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
            row = conn.execute(
                "SELECT * FROM runs WHERE session_id=? ORDER BY updated_at DESC LIMIT 1",
                (session_id,),
            ).fetchone()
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
            if clean_ids:
                placeholders = ",".join("?" for _ in clean_ids)
                conn.execute(
                    f"UPDATE outbox_items SET status=?, decision_note=?, updated_at=? "
                    f"WHERE run_id=? AND item_id IN ({placeholders})",
                    (decision, safe_note, now, rid, *clean_ids),
                )
            else:
                conn.execute(
                    "UPDATE outbox_items SET status=?, decision_note=?, updated_at=? "
                    "WHERE run_id=? AND status='pending'",
                    (decision, safe_note, now, rid),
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
            conn.execute(
                "UPDATE runs SET status='paused', undo_status='undone', updated_at=? WHERE run_id=?",
                (done_ts, rid),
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

        return router


dashboard_backend = SwarmDashboardBackend()
