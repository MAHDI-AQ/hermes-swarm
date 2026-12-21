"""Wave 28.16 — 3-Run Canary Probation Ledger for the Steward Guild.

Every RSI edit that ``@warden`` allows is written to ``rsi_mutations`` (schema
v12) with ``status='canary'`` and an exact ``before_snapshot`` of the target
file. The edit is applied atomically (temp file + ``os.replace``): the new
content is visible immediately so the next runs can exercise it, while the
ledger keeps the pre-edit bytes.

After each matching run :func:`observe_run` compares the run's metrics with the
baseline:

* any regression (a higher-is-worse metric rose, a higher-is-better metric
  fell, or a ``/swarm undo`` occurred) triggers :func:`auto_revert` — the file
  is restored from ``before_snapshot`` and the row becomes
  ``status='auto_reverted'`` in the same transaction;
* ``required_runs`` (default ``3``) matching runs with improved or steady
  metrics and ``0`` undos promote the row to ``status='promoted'``.

``mode='propose_only'`` records the proposal without touching the target;
``mode='off'`` records nothing. All public functions are fail-safe dict-returning.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import sqlite3
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

DEFAULT_REQUIRED_RUNS = 3

#: Metrics where a larger value is better; every other numeric metric is
#: treated as "lower is better" (retries, wasted turns, cost, conflicts...).
HIGHER_IS_BETTER = frozenset(
    {"pass_rate", "success_rate", "score", "verified_rate", "tests_passed", "accuracy", "quality"}
)
_UNDO_KEYS = frozenset({"undo_count", "undos", "undo"})
_DECLARED_REGRESSION_KEYS = frozenset({"regressed", "regression"})

_FALLBACK_SCHEMA: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS rsi_mutations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        scope_id TEXT NOT NULL DEFAULT '',
        root_swarm_id TEXT NOT NULL DEFAULT '',
        project_root TEXT NOT NULL DEFAULT '',
        steward TEXT NOT NULL DEFAULT '',
        target_path TEXT NOT NULL DEFAULT '',
        proposal_json TEXT NOT NULL DEFAULT '{}',
        before_snapshot TEXT NOT NULL DEFAULT '',
        after_snapshot TEXT NOT NULL DEFAULT '',
        before_existed INTEGER NOT NULL DEFAULT 0,
        before_sha256 TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'proposed',
        rsi_mode TEXT NOT NULL DEFAULT 'canary_auto',
        baseline_metrics_json TEXT NOT NULL DEFAULT '{}',
        observed_metrics_json TEXT NOT NULL DEFAULT '{}',
        required_runs INTEGER NOT NULL DEFAULT 3,
        matching_runs INTEGER NOT NULL DEFAULT 0,
        undo_count INTEGER NOT NULL DEFAULT 0,
        regression_count INTEGER NOT NULL DEFAULT 0,
        signature_hash TEXT NOT NULL DEFAULT '',
        reason TEXT NOT NULL DEFAULT '',
        meta_json TEXT NOT NULL DEFAULT '{}',
        created_ts REAL NOT NULL,
        updated_ts REAL NOT NULL,
        decided_ts REAL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_rsi_mutations_scope ON rsi_mutations(scope_id, status, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_rsi_mutations_steward ON rsi_mutations(steward, status, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_rsi_mutations_signature ON rsi_mutations(signature_hash, status)",
)

_COLUMNS: tuple[str, ...] = (
    "scope_id",
    "root_swarm_id",
    "project_root",
    "steward",
    "target_path",
    "proposal_json",
    "before_snapshot",
    "after_snapshot",
    "before_existed",
    "before_sha256",
    "status",
    "rsi_mode",
    "baseline_metrics_json",
    "observed_metrics_json",
    "required_runs",
    "matching_runs",
    "undo_count",
    "regression_count",
    "signature_hash",
    "reason",
    "meta_json",
    "created_ts",
    "updated_ts",
    "decided_ts",
)


# ── plumbing ─────────────────────────────────────────────────────────────────


def _now(now: Any = None) -> float:
    if now is None:
        return time.time()
    try:
        return float(now)
    except (TypeError, ValueError):
        return time.time()


def _ensure_schema(conn: sqlite3.Connection) -> None:
    try:
        try:
            from ..store_schema import ensure_v12_rsi_schema  # type: ignore
        except Exception:
            from store_schema import ensure_v12_rsi_schema  # type: ignore

        ensure_v12_rsi_schema(conn)
        return
    except Exception:
        pass
    for stmt in _FALLBACK_SCHEMA:
        conn.execute(stmt)


def _open(conn: Any = None) -> tuple[sqlite3.Connection | None, bool]:
    """Return ``(connection, should_close)``; ``None`` when unavailable."""
    if isinstance(conn, sqlite3.Connection):
        try:
            if conn.row_factory is None:
                conn.row_factory = sqlite3.Row
        except Exception:
            pass
        _ensure_schema(conn)
        return conn, False
    if conn is None:
        try:
            from .. import bus  # type: ignore

            c = bus.connect(bus.db_path())
        except Exception:
            return None, False
        _ensure_schema(c)
        return c, False
    path = os.fspath(conn)
    if path in (":memory:",):
        c = sqlite3.connect(path)
    else:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(path, timeout=15.0)
        with contextlib.suppress(Exception):
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA busy_timeout=15000")
            c.execute("PRAGMA foreign_keys=ON")
    c.row_factory = sqlite3.Row
    _ensure_schema(c)
    return c, True


def _begin(conn: sqlite3.Connection) -> str:
    """Start an atomic block without committing a caller's already-open transaction."""
    if conn.in_transaction:
        sp = "rsi_canary_sp"
        conn.execute(f"SAVEPOINT {sp}")
        return sp
    # S4B-02: retry transient SQLITE_BUSY / locked errors with bounded backoff.
    import random as _rand
    import time as _time

    delay = 0.02
    for attempt in range(6):
        try:
            conn.execute("BEGIN IMMEDIATE")
            return ""
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if ("locked" not in msg and "busy" not in msg) or attempt >= 5:
                raise
            _time.sleep(delay * (0.7 + _rand.random() * 0.6))
            delay = min(0.5, delay * 2.0)
    return ""


def _end_commit(conn: sqlite3.Connection, sp: str) -> None:
    if sp:
        conn.execute(f"RELEASE SAVEPOINT {sp}")
    else:
        conn.commit()


def _end_rollback(conn: sqlite3.Connection, sp: str) -> None:
    if sp:
        try:
            conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
        finally:
            conn.execute(f"RELEASE SAVEPOINT {sp}")
    else:
        conn.rollback()


def _json(value: Any, default: Any) -> str:
    try:
        return json.dumps(value if value is not None else default, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return json.dumps(default)


def _loads(raw: Any, default: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return default


def _digest(text: Any) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8", errors="replace")).hexdigest()


def _safe_rel(target_path: Any) -> str:
    rel = str(target_path or "").strip().replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    if not rel or rel.startswith("/") or (len(rel) > 1 and rel[1] == ":"):
        return ""
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return ""
    return "/".join(parts)


def _resolve_swarm_dir(root: Path) -> Path:
    """Resolve the swarm state dir for *root* via ``_brain.layout.resolve_swarm_dir``.

    Preserves ``<root>/.swarm`` when it already exists; on clean repos routes
    to external state under ``$HERMES_HOME/plugin-data/hermes-swarm/state/...`` so
    Steward canary writes never pollute the user's repository.
    """
    try:
        from .._brain import layout as _layout  # type: ignore
    except Exception:
        try:
            from _brain import layout as _layout  # type: ignore
        except Exception:
            _layout = None  # type: ignore[assignment]
    if _layout is not None and callable(getattr(_layout, "resolve_swarm_dir", None)):
        return Path(_layout.resolve_swarm_dir(root)).expanduser().resolve()
    if (root / ".swarm").exists():
        return (root / ".swarm").resolve()
    env_home = str(os.environ.get("HERMES_HOME") or "").strip()
    home = Path(env_home).expanduser() if env_home else Path.home() / ".hermes"
    h12 = hashlib.sha256(os.path.normcase(os.path.realpath(str(root))).encode("utf-8", "replace")).hexdigest()[:12]
    return (home / "plugin-data" / "hermes-swarm" / "state" / "projects" / h12).resolve()


def _target_file(project_root: Any, rel: Any) -> Path | None:
    rel_s = _safe_rel(rel)
    if not rel_s or not project_root:
        return None
    root = Path(os.fspath(project_root)).expanduser().resolve()
    if rel_s == ".swarm" or rel_s.startswith(".swarm/"):
        suffix = rel_s[len(".swarm/") :] if rel_s.startswith(".swarm/") else ""
        if not suffix:
            return None
        base = _resolve_swarm_dir(root)
        target = (base / suffix).resolve()
        try:
            target.relative_to(base)
        except ValueError:
            return None
        return target
    # Defense-in-depth: never resolve bare ``roles/...`` into ``<project_root>/roles/``.
    if rel_s.startswith("roles/"):
        base = _resolve_swarm_dir(root)
        target = (base / rel_s).resolve()
        try:
            target.relative_to(base)
        except ValueError:
            return None
        return target
    target = (root / rel_s).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    return target


def resolve_steward_path(project_root: Any, rel_path: Any) -> Path | None:
    """Single shared path resolver for ALL Steward reads and writes.

    For ``.swarm/**`` targets: uses ``<project_root>/.swarm`` when it already
    exists; otherwise routes to external state under
    ``$HERMES_HOME/plugin-data/hermes-swarm/state/projects/<hash12>/`` so clean
    repositories are never polluted and every Steward reads back its own writes.
    """
    return _target_file(project_root, rel_path)


def read_steward_text(project_root: Any, rel_path: Any) -> str:
    """Read UTF-8 text from :func:`resolve_steward_path`; returns ``""`` when absent."""
    target = resolve_steward_path(project_root, rel_path)
    if target is None or not target.is_file():
        return ""
    try:
        return _read_text(target)
    except (OSError, UnicodeDecodeError):
        return ""


def _norm_project_root(project_root: Any) -> str:
    if not project_root:
        return ""
    try:
        return os.path.normcase(str(Path(os.fspath(project_root)).expanduser().resolve()))
    except (OSError, TypeError, ValueError):
        return os.path.normcase(str(project_root))


def _read_text(path: Path) -> str:
    with open(path, "r", encoding="utf-8", newline="") as fh:
        return fh.read()


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.rsi-{os.getpid()}-{secrets.token_hex(4)}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def snapshot_target(project_root: Any, rel_path: Any) -> dict[str, Any]:
    """Capture the current target's existence and exact text bytes."""
    target = _target_file(project_root, rel_path)
    if target is None:
        return {"ok": False, "existed": False, "content": "", "sha256": "", "error": "invalid_target"}
    try:
        if target.is_file():
            content = _read_text(target)
            return {"ok": True, "existed": True, "content": content, "sha256": _digest(content), "path": str(target)}
        return {"ok": True, "existed": False, "content": "", "sha256": "", "path": str(target)}
    except (OSError, UnicodeDecodeError) as exc:
        return {"ok": False, "existed": False, "content": "", "sha256": "", "error": str(exc)}


# ── metric comparison ────────────────────────────────────────────────────────


def _numeric(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def compare_metrics(baseline: Mapping[str, Any] | None, observed: Mapping[str, Any] | None) -> dict[str, Any]:
    """Compare one run's *observed* metrics with *baseline*.

    Returns ``{"regressions": [...], "improvements": [...], "steady": [...]}``.
    Undo keys are handled by the caller, not here.
    """
    base = baseline if isinstance(baseline, Mapping) else {}
    obs = observed if isinstance(observed, Mapping) else {}
    regressions: list[dict[str, Any]] = []
    improvements: list[dict[str, Any]] = []
    steady: list[str] = []
    for key, raw_base in base.items():
        if key in _UNDO_KEYS or key in _DECLARED_REGRESSION_KEYS:
            continue
        if key not in obs:
            continue
        b = _numeric(raw_base)
        o = _numeric(obs.get(key))
        if b is None or o is None:
            continue
        higher_better = str(key).lower() in HIGHER_IS_BETTER
        if higher_better:
            if o < b - 1e-9:
                regressions.append({"metric": key, "baseline": b, "observed": o, "direction": "higher_is_better"})
            elif o > b + 1e-9:
                improvements.append({"metric": key, "baseline": b, "observed": o, "direction": "higher_is_better"})
            else:
                steady.append(str(key))
        else:
            if o > b + 1e-9:
                regressions.append({"metric": key, "baseline": b, "observed": o, "direction": "lower_is_better"})
            elif o < b - 1e-9:
                improvements.append({"metric": key, "baseline": b, "observed": o, "direction": "lower_is_better"})
            else:
                steady.append(str(key))
    return {"regressions": regressions, "improvements": improvements, "steady": steady}


def _row_dict(row: Any) -> dict[str, Any]:
    if row is None:
        return {}
    try:
        out = dict(row)
    except (TypeError, ValueError):
        return {}
    for key, default in (("proposal_json", {}), ("baseline_metrics_json", {}), ("observed_metrics_json", {}), ("meta_json", {})):
        if key in out:
            out[key.removesuffix("_json")] = _loads(out.get(key), default)
    return out


def _fetch(conn: sqlite3.Connection, mutation_id: Any) -> Any:
    try:
        mid = int(mutation_id)
    except (TypeError, ValueError):
        return None
    return conn.execute("SELECT * FROM rsi_mutations WHERE id = ?", (mid,)).fetchone()


def get_mutation(conn: Any, mutation_id: Any) -> dict[str, Any]:
    """Return one ledger row (JSON fields decoded) or ``{}``."""
    c, close_after = _open(conn)
    if c is None:
        return {}
    try:
        row = _fetch(c, mutation_id)
        return _row_dict(row)
    except sqlite3.Error:
        return {}
    finally:
        if close_after:
            c.close()


def list_mutations(
    conn: Any,
    *,
    scope_id: str | None = None,
    status: str | None = None,
    steward: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """List ledger rows newest-first with optional filters."""
    c, close_after = _open(conn)
    if c is None:
        return []
    try:
        clauses: list[str] = []
        params: list[Any] = []
        if scope_id is not None:
            clauses.append("scope_id = ?")
            params.append(str(scope_id))
        if status is not None:
            clauses.append("status = ?")
            params.append(str(status))
        if steward is not None:
            clauses.append("steward = ?")
            params.append(str(steward).lower().lstrip("@"))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        try:
            lim = max(1, min(1000, int(limit)))
        except (TypeError, ValueError):
            lim = 200
        rows = c.execute(
            f"SELECT * FROM rsi_mutations{where} ORDER BY id DESC LIMIT ?", (*params, lim)
        ).fetchall()
        return [_row_dict(r) for r in rows]
    except sqlite3.Error:
        return []
    finally:
        if close_after:
            c.close()


# ── recording ────────────────────────────────────────────────────────────────


def _insert(
    conn: sqlite3.Connection,
    *,
    values: dict[str, Any],
) -> int:
    row = {col: values.get(col) for col in _COLUMNS}
    row.setdefault("created_ts", _now())
    placeholders = ",".join("?" for _ in _COLUMNS)
    cols = ",".join(_COLUMNS)
    cur = conn.execute(f"INSERT INTO rsi_mutations ({cols}) VALUES ({placeholders})", [row[c] for c in _COLUMNS])
    return int(cur.lastrowid or 0)


def _base_values(
    *,
    project_root: str,
    scope_id: str,
    root_swarm_id: str,
    steward: str,
    target_path: str,
    proposal: Any,
    before: Mapping[str, Any],
    after_snapshot: str,
    status: str,
    mode: str,
    baseline_metrics: Any,
    required_runs: int,
    signature_hash: str,
    reason: str,
    meta: Any,
    now: float,
) -> dict[str, Any]:
    return {
        "scope_id": str(scope_id or ""),
        "root_swarm_id": str(root_swarm_id or ""),
        "project_root": str(project_root or ""),
        "steward": str(steward or "").strip().lower().lstrip("@"),
        "target_path": str(target_path or ""),
        "proposal_json": _json(proposal if isinstance(proposal, Mapping) else {}, {}),
        "before_snapshot": str(before.get("content") or ""),
        "after_snapshot": str(after_snapshot or ""),
        "before_existed": 1 if before.get("existed") else 0,
        "before_sha256": str(before.get("sha256") or ""),
        "status": status,
        "rsi_mode": mode,
        "baseline_metrics_json": _json(baseline_metrics, {}),
        "observed_metrics_json": "{}",
        "required_runs": max(1, int(required_runs or DEFAULT_REQUIRED_RUNS)),
        "matching_runs": 0,
        "undo_count": 0,
        "regression_count": 0,
        "signature_hash": str(signature_hash or ""),
        "reason": str(reason or ""),
        "meta_json": _json(meta, {}),
        "created_ts": now,
        "updated_ts": now,
        "decided_ts": None,
    }


def _split_conn_project(conn: Any, project_root: Any) -> tuple[Any, Any]:
    """Accept either ``(conn, project_root)`` or a file-path-only call."""
    if isinstance(conn, sqlite3.Connection):
        return conn, project_root
    if isinstance(conn, (str, os.PathLike)):
        if project_root is None and str(os.fspath(conn)).lower().endswith((".db", ".sqlite", ".sqlite3")):
            return conn, None
        if project_root is None:
            return None, conn
    return conn, project_root


def begin_canary(
    conn: Any = None,
    project_root: Any = None,
    *,
    scope_id: str = "",
    root_swarm_id: str = "",
    steward: str = "",
    target_path: str = "",
    content: str = "",
    mode: str = "canary_auto",
    baseline_metrics: Mapping[str, Any] | None = None,
    required_runs: int = DEFAULT_REQUIRED_RUNS,
    signature_hash: str = "",
    proposal: Any = None,
    reason: str = "",
    meta: Any = None,
    now: Any = None,
) -> dict[str, Any]:
    """Record a Steward mutation and, in ``canary_auto`` mode, apply it.

    * ``canary_auto`` — snapshot the target, write *content* atomically, insert a
      ``status='canary'`` row. If either step fails, both are rolled back.
    * ``propose_only`` — insert ``status='proposed'`` with the snapshot; the
      target file is untouched.
    * ``off`` — do nothing (no row, no write).

    Fail-safe: returns a dict with ``ok`` false on invalid input, never raises.
    """
    conn, project_root = _split_conn_project(conn, project_root)
    mode_s = str(mode or "canary_auto").strip().lower().replace("-", "_")
    if mode_s in ("disabled", "disable", "none", "false"):
        mode_s = "off"
    elif mode_s in ("shadow", "dry_run", "dryrun", "propose", "staging"):
        mode_s = "propose_only"
    elif mode_s in ("active", "enabled", "enable", "true", "canary", "auto"):
        mode_s = "canary_auto"
    if mode_s not in ("canary_auto", "propose_only", "off"):
        mode_s = "canary_auto"
    rel = _safe_rel(target_path)
    if not isinstance(content, str):
        content = "" if content is None else str(content)
    if not rel:
        return {"ok": False, "applied": False, "error": "invalid_target_path", "status": "rejected"}
    if not project_root:
        return {"ok": False, "applied": False, "error": "project_root_required", "status": "rejected"}
    if not str(steward or "").strip():
        return {"ok": False, "applied": False, "error": "steward_required", "status": "rejected"}
    if mode_s == "off":
        return {"ok": True, "applied": False, "status": "off", "mutation_id": 0, "reason": "rsi_mode_off"}

    c, close_after = _open(conn)
    if c is None:
        return {"ok": False, "applied": False, "error": "store_unavailable", "status": "rejected"}
    ts = _now(now)
    before = snapshot_target(project_root, rel)
    if not before.get("ok"):
        if close_after:
            c.close()
        return {"ok": False, "applied": False, "error": before.get("error", "snapshot_failed"), "status": "rejected"}
    target = _target_file(project_root, rel)
    assert target is not None
    sig = str(signature_hash or "")
    if not sig:
        try:
            from . import warden as _warden  # type: ignore
        except Exception:
            try:
                import warden as _warden  # type: ignore
            except Exception:
                _warden = None  # type: ignore
        if _warden is not None:
            sig = _warden.proposal_signature(steward, rel, content, extra=scope_id)
        else:
            sig = _digest(f"{steward}\x1f{rel}\x1f{content}")

    status = "proposed" if mode_s == "propose_only" else "canary"
    values = _base_values(
        project_root=str(Path(os.fspath(project_root)).expanduser().resolve()),
        scope_id=scope_id,
        root_swarm_id=root_swarm_id,
        steward=steward,
        target_path=rel,
        proposal=proposal if proposal is not None else {"target_path": rel, "content": content, "scope_id": scope_id},
        before=before,
        after_snapshot=content,
        status=status,
        mode=mode_s,
        baseline_metrics=baseline_metrics or {},
        required_runs=required_runs,
        signature_hash=sig,
        reason=reason,
        meta=meta,
        now=ts,
    )
    wrote_file = False
    sp = ""
    try:
        sp = _begin(c)
        mutation_id = _insert(c, values=values)
        if mode_s == "canary_auto":
            try:
                _atomic_write(target, content)
                wrote_file = True
            except OSError as exc:
                _end_rollback(c, sp)
                return {"ok": False, "applied": False, "error": f"write_failed:{exc}", "status": "rejected"}
        _end_commit(c, sp)
        row = _row_dict(_fetch(c, mutation_id))
    except sqlite3.Error as exc:
        try:
            _end_rollback(c, sp)
        except sqlite3.Error:
            pass
        if wrote_file:
            try:
                if before.get("existed"):
                    _atomic_write(target, str(before.get("content") or ""))
                elif target.exists():
                    target.unlink()
            except OSError:
                pass
        return {"ok": False, "applied": False, "error": f"store_error:{exc}", "status": "rejected"}
    finally:
        if close_after:
            c.close()

    return {
        "ok": True,
        "applied": bool(mode_s == "canary_auto"),
        "mutation_id": mutation_id,
        "status": status,
        "mode": mode_s,
        "steward": values["steward"],
        "target_path": rel,
        "before_existed": bool(before.get("existed")),
        "before_snapshot": str(before.get("content") or ""),
        "before_sha256": str(before.get("sha256") or ""),
        "required_runs": values["required_runs"],
        "signature_hash": sig,
        "row": row,
    }


def record_proposal(conn: Any, **kwargs: Any) -> dict[str, Any]:
    """Record a proposal without touching the target (``propose_only``)."""
    kwargs["mode"] = "propose_only"
    return begin_canary(conn, **kwargs)


def record_rejected(
    conn: Any,
    *,
    project_root: Any = None,
    scope_id: str = "",
    root_swarm_id: str = "",
    steward: str = "",
    target_path: str = "",
    proposal: Any = None,
    reason: str = "",
    mode: str = "canary_auto",
    meta: Any = None,
    now: Any = None,
) -> dict[str, Any]:
    """Append a ``status='rejected'`` audit row for a ``@warden``-denied proposal."""
    rel = _safe_rel(target_path)
    c, close_after = _open(conn)
    if c is None:
        return {"ok": False, "mutation_id": 0, "status": "rejected", "error": "store_unavailable"}
    ts = _now(now)
    before = snapshot_target(project_root, rel) if (project_root and rel) else {"ok": True, "existed": False, "content": "", "sha256": ""}
    values = _base_values(
        project_root=str(Path(os.fspath(project_root)).expanduser().resolve()) if project_root else "",
        scope_id=scope_id,
        root_swarm_id=root_swarm_id,
        steward=steward,
        target_path=rel,
        proposal=proposal,
        before=before,
        after_snapshot="",
        status="rejected",
        mode=mode,
        baseline_metrics={},
        required_runs=DEFAULT_REQUIRED_RUNS,
        signature_hash="",
        reason=reason,
        meta=meta,
        now=ts,
    )
    values["decided_ts"] = ts
    sp = ""
    try:
        sp = _begin(c)
        mutation_id = _insert(c, values=values)
        _end_commit(c, sp)
    except sqlite3.Error as exc:
        try:
            _end_rollback(c, sp)
        except sqlite3.Error:
            pass
        return {"ok": False, "mutation_id": 0, "status": "rejected", "error": str(exc)}
    finally:
        if close_after:
            c.close()
    return {"ok": True, "mutation_id": mutation_id, "status": "rejected", "reason": reason}


# ── revert / promote ─────────────────────────────────────────────────────────


def _restore_from_row(row: Any) -> tuple[bool, str]:
    target = _target_file(row["project_root"], row["target_path"])
    if target is None:
        return False, "invalid_target"
    try:
        if int(row["before_existed"] or 0):
            _atomic_write(target, str(row["before_snapshot"] or ""))
        else:
            if target.exists():
                target.unlink()
        return True, ""
    except OSError as exc:
        return False, str(exc)


def _apply_revert(c: sqlite3.Connection, row: Any, *, status: str, reason: str, ts: float, undo_delta: int = 0, observed: Mapping[str, Any] | None = None, declared_regressions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Restore the snapshot and mark the row in one transaction (atomic)."""
    project_root = row["project_root"]
    target = _target_file(project_root, row["target_path"])
    if target is None:
        return {"ok": False, "changed": False, "error": "invalid_target"}
    try:
        after_current = _read_text(target) if target.is_file() else ""
    except (OSError, UnicodeDecodeError):
        after_current = str(row["after_snapshot"] or "")
    restored, err = _restore_from_row(row)
    if not restored:
        return {"ok": False, "changed": False, "error": f"restore_failed:{err}"}
    try:
        c.execute(
            "UPDATE rsi_mutations SET status=?, reason=?, updated_ts=?, decided_ts=?, "
            "undo_count=undo_count+?, regression_count=regression_count+?, "
            "observed_metrics_json=?, meta_json=? WHERE id=?",
            (
                status,
                reason,
                ts,
                ts,
                max(0, int(undo_delta or 0)),
                max(1, len(declared_regressions or [])) if status == "auto_reverted" else 0,
                _json(dict(observed or {}), {}),
                row["meta_json"] if row["meta_json"] else "{}",
                int(row["id"]),
            ),
        )
        c.commit()
    except sqlite3.Error as exc:
        try:
            c.rollback()
        except sqlite3.Error:
            pass
        # Put the canary content back so file and ledger agree after a failed commit.
        try:
            _atomic_write(target, after_current)
        except OSError:
            pass
        return {"ok": False, "changed": False, "error": f"store_error:{exc}"}
    fresh = get_mutation(c, row["id"])
    return {
        "ok": True,
        "changed": True,
        "mutation_id": int(row["id"]),
        "status": status,
        "restored": True,
        "restored_to": str(row["before_snapshot"] or ""),
        "target_path": row["target_path"],
        "reason": reason,
        "row": fresh,
    }


def auto_revert(
    conn: Any,
    mutation_id: Any,
    *,
    reason: str = "canary_regression",
    status: str = "auto_reverted",
    now: Any = None,
) -> dict[str, Any]:
    """Atomically restore ``before_snapshot`` for *mutation_id* and record the outcome."""
    c, close_after = _open(conn)
    if c is None:
        return {"ok": False, "changed": False, "error": "store_unavailable"}
    sp = ""
    try:
        sp = _begin(c)
        row = _fetch(c, mutation_id)
        if row is None:
            _end_rollback(c, sp)
            return {"ok": False, "changed": False, "error": "mutation_not_found"}
        if row["status"] not in ("canary", "proposed"):
            _end_rollback(c, sp)
            return {"ok": True, "changed": False, "status": row["status"], "mutation_id": int(row["id"])}
        result = _apply_revert(c, row, status=status, reason=reason, ts=_now(now))
        if sp:
            try:
                _end_commit(c, sp)
            except sqlite3.Error:
                pass
        return result
    except sqlite3.Error as exc:
        try:
            _end_rollback(c, sp)
        except sqlite3.Error:
            pass
        return {"ok": False, "changed": False, "error": str(exc)}
    finally:
        if close_after:
            c.close()


revert = auto_revert


def promote(conn: Any, mutation_id: Any, *, reason: str = "manual_promotion", now: Any = None) -> dict[str, Any]:
    """Mark a canary/proposed mutation ``promoted`` without changing the file."""
    c, close_after = _open(conn)
    if c is None:
        return {"ok": False, "changed": False, "error": "store_unavailable"}
    ts = _now(now)
    sp = ""
    try:
        sp = _begin(c)
        row = _fetch(c, mutation_id)
        if row is None:
            _end_rollback(c, sp)
            return {"ok": False, "changed": False, "error": "mutation_not_found"}
        if row["status"] not in ("canary", "proposed"):
            _end_rollback(c, sp)
            return {"ok": True, "changed": False, "status": row["status"], "mutation_id": int(row["id"])}
        c.execute(
            "UPDATE rsi_mutations SET status='promoted', reason=?, updated_ts=?, decided_ts=? WHERE id=?",
            (reason, ts, ts, int(row["id"])),
        )
        _end_commit(c, sp)
        fresh = _row_dict(_fetch(c, mutation_id))
    except sqlite3.Error as exc:
        try:
            _end_rollback(c, sp)
        except sqlite3.Error:
            pass
        return {"ok": False, "changed": False, "error": str(exc)}
    finally:
        if close_after:
            c.close()
    return {"ok": True, "changed": True, "mutation_id": int(mutation_id), "status": "promoted", "reason": reason, "row": fresh}


# ── probation: the 3-run observe loop ───────────────────────────────────────


def observe_run(
    conn: Any,
    mutation_id: Any,
    metrics: Mapping[str, Any] | None = None,
    *,
    scope_id: str | None = None,
    undo: bool = False,
    undo_count: Any = None,
    signature: str | None = None,
    project_root: Any = None,
    skip_creating_scope: bool = False,
    now: Any = None,
) -> dict[str, Any]:
    """Record one matching run against a ``canary`` mutation and decide.

    Matches subsequent runs by *project_root* (fixing the old scope-id filter
    that prevented a canary created in scope A from ever being observed by
    scopes B/C/D). When *skip_creating_scope* is True and *undo* is False, the
    scope that originally created the canary is skipped so it cannot count as
    its own probation run. Idempotent per *scope_id* via ``meta.observed_scopes``.

    Regressions (any worse tracked metric, a declared regression, or a
    ``/swarm undo``) atomically restore ``before_snapshot`` and set
    ``status='auto_reverted'``. Three matching steady/improved runs with zero
    undos promote to ``status='promoted'``.
    """
    c, close_after = _open(conn)
    if c is None:
        return {"ok": False, "changed": False, "error": "store_unavailable"}
    obs_in = dict(metrics) if isinstance(metrics, Mapping) else {}
    ts = _now(now)
    sp = ""
    try:
        sp = _begin(c)
        row = _fetch(c, mutation_id)
        if row is None:
            _end_rollback(c, sp)
            return {"ok": False, "changed": False, "error": "mutation_not_found"}
        mid = int(row["id"])
        if row["status"] != "canary":
            _end_rollback(c, sp)
            return {
                "ok": True,
                "changed": False,
                "mutation_id": mid,
                "status": row["status"],
                "reason": "not_in_canary",
                "row": _row_dict(row),
            }
        if project_root and row["project_root"]:
            if _norm_project_root(project_root) != _norm_project_root(row["project_root"]):
                _end_rollback(c, sp)
                return {
                    "ok": True,
                    "changed": False,
                    "mutation_id": mid,
                    "status": "canary",
                    "reason": "project_root_mismatch",
                }
        obs_scope = str(scope_id).strip() if scope_id is not None else ""
        row_meta = _loads(row["meta_json"], {})
        if not isinstance(row_meta, dict):
            row_meta = {}
        observed_scopes = list(row_meta.get("observed_scopes") or [])
        if obs_scope and not undo:
            if skip_creating_scope and row["scope_id"] and obs_scope == str(row["scope_id"]):
                _end_rollback(c, sp)
                return {
                    "ok": True,
                    "changed": False,
                    "mutation_id": mid,
                    "status": "canary",
                    "reason": "creating_scope_skipped",
                }
            if obs_scope in observed_scopes:
                _end_rollback(c, sp)
                return {
                    "ok": True,
                    "changed": False,
                    "mutation_id": mid,
                    "status": "canary",
                    "reason": "scope_already_observed",
                    "matching_runs": int(row["matching_runs"] or 0),
                }
        if signature and row["signature_hash"] and str(signature) != str(row["signature_hash"]):
            _end_rollback(c, sp)
            return {"ok": True, "changed": False, "mutation_id": mid, "status": "canary", "reason": "signature_mismatch"}

        undo_delta = 0
        if undo:
            undo_delta = 1
        if undo_count is not None:
            try:
                undo_delta = max(undo_delta, int(undo_count))
            except (TypeError, ValueError):
                pass
        for key in ("undo_count", "undos", "undo"):
            if key in obs_in:
                val = obs_in.get(key)
                if val is True:
                    undo_delta = max(undo_delta, 1)
                elif val not in (None, False):
                    num = _numeric(val)
                    if num is not None:
                        undo_delta = max(undo_delta, int(num))

        baseline = _loads(row["baseline_metrics_json"], {})
        if not isinstance(baseline, dict):
            baseline = {}
        if not baseline:
            # First observed run becomes the baseline (steady); it still counts as matching.
            baseline = {
                k: v
                for k, v in obs_in.items()
                if k not in _UNDO_KEYS and k not in _DECLARED_REGRESSION_KEYS and _numeric(v) is not None
            }
            c.execute(
                "UPDATE rsi_mutations SET baseline_metrics_json=?, updated_ts=? WHERE id=?",
                (_json(baseline, {}), ts, mid),
            )

        cmp_result = compare_metrics(baseline, obs_in)
        declared = bool(obs_in.get("regressed") is True or obs_in.get("regression") is True)
        regressions = list(cmp_result["regressions"])
        if undo_delta > 0:
            regressions.append({"metric": "undo", "baseline": 0, "observed": undo_delta, "direction": "lower_is_better"})
        if declared:
            regressions.append({"metric": "declared_regression", "baseline": 0, "observed": 1, "direction": "lower_is_better"})

        if regressions:
            reason = (
                "undo_during_canary"
                if undo_delta > 0
                else "declared_regression"
                if declared
                else "metric_regression:" + ",".join(str(r.get("metric")) for r in regressions)
            )
            row_undo = int(row["undo_count"] or 0)
            result = _apply_revert(
                c,
                row,
                status="auto_reverted",
                reason=reason,
                ts=ts,
                undo_delta=max(0, undo_delta),
                observed=obs_in,
                declared_regressions=regressions,
            )
            if result.get("ok"):
                result["regressions"] = regressions
                result["undo_count"] = row_undo + max(0, undo_delta)
            return result

        matching = int(row["matching_runs"] or 0) + 1
        required = max(1, int(row["required_runs"] or DEFAULT_REQUIRED_RUNS))
        if obs_scope and obs_scope not in observed_scopes:
            observed_scopes.append(obs_scope)
            row_meta["observed_scopes"] = observed_scopes[-64:]
        meta_json_new = _json(row_meta, {})
        if matching >= required:
            status = "promoted"
            reason = f"{matching} matching runs improved/steady with 0 undos"
            c.execute(
                "UPDATE rsi_mutations SET status='promoted', matching_runs=?, observed_metrics_json=?, "
                "meta_json=?, reason=?, updated_ts=?, decided_ts=? WHERE id=?",
                (matching, _json(obs_in, {}), meta_json_new, reason, ts, ts, mid),
            )
        else:
            status = "canary"
            reason = f"{matching}/{required} matching runs"
            c.execute(
                "UPDATE rsi_mutations SET matching_runs=?, observed_metrics_json=?, meta_json=?, updated_ts=? WHERE id=?",
                (matching, _json(obs_in, {}), meta_json_new, ts, mid),
            )
        _end_commit(c, sp)
        fresh = _row_dict(_fetch(c, mid))
    except sqlite3.Error as exc:
        try:
            _end_rollback(c, sp)
        except sqlite3.Error:
            pass
        return {"ok": False, "changed": False, "error": str(exc)}
    finally:
        if close_after:
            c.close()

    return {
        "ok": True,
        "changed": True,
        "mutation_id": mid,
        "status": status,
        "matching_runs": matching,
        "required_runs": required,
        "improvements": cmp_result["improvements"],
        "steady": cmp_result["steady"],
        "reason": reason,
        "promoted": status == "promoted",
        "row": fresh,
    }


def observe_run_outcome(
    conn: Any,
    *,
    project_root: Any = None,
    scope_id: str = "",
    metrics: Mapping[str, Any] | None = None,
    undo: bool = False,
    signature: str | None = None,
    now: Any = None,
) -> dict[str, Any]:
    """Idempotently observe a closing scope's outcome against all active project canaries.

    Matches active ``status='canary'`` rows by normalized *project_root* (skipping
    each row's own creating *scope_id* unless *undo* is True, and skipping any
    *scope_id* already recorded in ``meta.observed_scopes``). Safe to call on
    every scope close; returns a structured summary and never raises.
    """
    c, close_after = _open(conn)
    if c is None:
        return {"ok": False, "observed": [], "promoted": [], "reverted": [], "skipped": [], "error": "store_unavailable"}
    try:
        rows = list_mutations(c, status="canary", limit=500)
        norm_root = _norm_project_root(project_root) if project_root else ""
        observed: list[dict[str, Any]] = []
        promoted: list[int] = []
        reverted: list[int] = []
        skipped: list[dict[str, Any]] = []
        for row in rows:
            mid = int(row.get("id") or 0)
            if not mid:
                continue
            if norm_root and row.get("project_root") and _norm_project_root(row["project_root"]) != norm_root:
                continue
            if norm_root and not row.get("project_root"):
                continue
            res = observe_run(
                c,
                mid,
                metrics or {},
                scope_id=scope_id or None,
                undo=undo,
                signature=signature,
                project_root=project_root,
                skip_creating_scope=not undo,
                now=now,
            )
            if res.get("changed"):
                observed.append(res)
                if res.get("status") == "promoted":
                    promoted.append(mid)
                elif res.get("status") == "auto_reverted":
                    reverted.append(mid)
            else:
                skipped.append({"mutation_id": mid, "reason": res.get("reason") or res.get("error") or "unchanged"})
        return {
            "ok": True,
            "scope_id": str(scope_id or ""),
            "observed": observed,
            "promoted": promoted,
            "reverted": reverted,
            "skipped": skipped,
        }
    except Exception as exc:  # pragma: no cover - fail-safe
        return {"ok": False, "observed": [], "promoted": [], "reverted": [], "skipped": [], "error": str(exc)}
    finally:
        if close_after:
            c.close()


def rollback_on_undo(
    conn: Any,
    *,
    project_root: Any = None,
    scope_id: str = "",
    mutation_ids: list[int] | tuple[int, ...] | None = None,
    reason: str = "undo_during_canary",
    now: Any = None,
) -> dict[str, Any]:
    """Idempotently auto-revert active canary mutations on ``/swarm undo``.

    Reverts explicit *mutation_ids* if provided; otherwise reverts every active
    ``status='canary'`` row belonging to *project_root* (or *scope_id* when
    *project_root* is omitted). Safe to call repeatedly — already-reverted rows
    are skipped cleanly.
    """
    c, close_after = _open(conn)
    if c is None:
        return {"ok": False, "reverted": [], "count": 0, "skipped": [], "errors": ["store_unavailable"]}
    try:
        if mutation_ids is not None:
            candidates = [get_mutation(c, mid) for mid in mutation_ids]
            candidates = [r for r in candidates if r and r.get("status") == "canary"]
        else:
            candidates = list_mutations(c, status="canary", limit=500)
            norm_root = _norm_project_root(project_root) if project_root else ""
            filtered: list[dict[str, Any]] = []
            for row in candidates:
                if norm_root:
                    if row.get("project_root") and _norm_project_root(row["project_root"]) == norm_root:
                        filtered.append(row)
                elif scope_id and str(row.get("scope_id") or "") == str(scope_id):
                    filtered.append(row)
                elif not norm_root and not scope_id:
                    filtered.append(row)
            candidates = filtered
        reverted: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        errors: list[str] = []
        for row in candidates:
            mid = int(row.get("id") or 0)
            res = observe_run(
                c,
                mid,
                {"undo": True, "undo_reason": str(reason or "undo_during_canary")},
                scope_id=scope_id or None,
                undo=True,
                project_root=project_root or row.get("project_root") or None,
                skip_creating_scope=False,
                now=now,
            )
            if res.get("ok") and res.get("changed"):
                reverted.append(res)
            elif res.get("ok"):
                skipped.append({"mutation_id": mid, "reason": res.get("reason") or "unchanged"})
            else:
                errors.append(f"{mid}:{res.get('error') or 'revert_failed'}")
        return {
            "ok": not errors,
            "reverted": reverted,
            "count": len(reverted),
            "skipped": skipped,
            "errors": errors,
        }
    except Exception as exc:  # pragma: no cover - fail-safe
        return {"ok": False, "reverted": [], "count": 0, "skipped": [], "errors": [str(exc)]}
    finally:
        if close_after:
            c.close()


# Tolerant aliases.
observe = observe_run
observe_active_canaries = observe_run_outcome
record_mutation = begin_canary
promote_mutation = promote
list_ledger = list_mutations
