"""Owner-scoped cross-session history reads over the swarm-bus catalog.

The catalog (``session_lineage.db`` -> ``swarm_catalog``, written by ``_bus.lineage``) is metadata
only: one row per root swarm, no prompts, no payloads. This module turns that metadata into the two
owner-facing surfaces of Wave 2.1:

* :func:`archive_history` — "Past Swarms" for this repo (or all repos), newest first, pinned first.
* :func:`archive_inspect` — open one archived swarm read-only: summary, step counts, independent
  verdicts, cost, landing SHAs and whether its database is still on disk.

Access is fenced at the door: :func:`archive_owner_check` classifies the caller from lineage routing
and refuses anyone who is a routed *member* (leaf worker, child, coordinator) of a swarm they do not
own. A fresh Primary session — no routing rows yet — is allowed, which is what makes history survive
across sessions. Reads never create a file and never raise: a missing database is a typed tombstone,
not a 500.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from ._ref import bus_ref as _b

#: Default page size for the history drawer; the tool and the route clamp to the same window.
HISTORY_DEFAULT_LIMIT = 20
HISTORY_MAX_LIMIT = 100
#: Upper bound on archived rows read out of one swarm database.
_ARCHIVE_ROW_LIMIT = 200


def _now_iso(ts: float | None) -> str:
    """ISO-8601 UTC for a stored epoch timestamp (``""`` when absent)."""
    if not ts:
        return ""
    try:
        from datetime import datetime, timezone

        return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError, OSError):
        return ""


def _repo_label(repo_root: str) -> str:
    raw = str(repo_root or "").strip()
    if not raw:
        return ""
    with contextlib.suppress(Exception):
        return Path(raw.rstrip("\\/")).name
    return ""


def _open_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA query_only=ON")
    return conn


def _roster_member_elsewhere(conn: sqlite3.Connection, session_id: str) -> bool:
    """True when *session_id* is a roster member of a scope it does not own (a worker/child)."""
    sid = str(session_id or "").strip()
    if not sid:
        return False
    try:
        row = conn.execute(
            "SELECT 1 FROM roster r JOIN scopes s ON s.scope_id = r.scope_id"
            " WHERE (r.child_session=? OR r.tip_session_id=?"
            "        OR COALESCE(r.subagent_id, '')=?)"
            "   AND COALESCE(s.owner_session, '')<>? LIMIT 1",
            (sid, sid, sid, sid),
        ).fetchone()
    except sqlite3.Error:
        return False
    return row is not None


def archive_identity_conn(
    session_id: str,
    *,
    base_db_path: str | os.PathLike[str] | None = None,
) -> sqlite3.Connection | None:
    """Open the caller's *own* swarm database read-only for the owner gate.

    Used by ``hive_scope(action='history'|'inspect_archive')``: the gate needs the caller's roster to
    fence workers, and a read that creates a partition database would be a write. Returns ``None``
    when the caller has no store yet — a fresh Primary session — which the gate treats as allowed.
    """
    sid = str(session_id or "").strip()
    if not sid:
        return None
    base = base_db_path if base_db_path is not None else _b.db_path()
    path: Path | None = None
    fn = getattr(_b, "db_path_for_session", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            resolved = fn(sid, create_for_owner=False, base_db_path=base)
            path = Path(resolved) if resolved is not None else None
    if path is None or not path.is_file():
        # Shared/override layout: the configured base database *is* the caller's store.
        cand = Path(os.fspath(base))
        path = cand if cand.is_file() else None
    if path is None:
        return None
    try:
        return _open_ro(path)
    except (sqlite3.Error, OSError):
        return None


def archive_owner_check(
    session_id: str,
    *,
    session_key: str = "",
    conn: sqlite3.Connection | None = None,
    base_db_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Return ``{"allowed": bool, "role": "owner"|"worker"|"unknown", "reason": str}``.

    Owner-only by construction: ``hive_scope(action='history'|'inspect_archive')`` and ``GET /swarms``
    are Primary surfaces, so a worker's prompt-injected text can never make it read another swarm's
    archived board, verdicts or diffs. Routing rows are authoritative; when a caller's own swarm
    database is reachable (*conn*) its roster is the second opinion, so the fence also holds on
    shared/override databases that never wrote routing rows.
    """
    sid = str(session_id or "").strip()
    if not sid:
        return {"allowed": False, "role": "unknown", "reason": "Not authorized: no session for cross-session history."}
    role_fn = getattr(_b, "lineage_session_role", None)
    info: dict[str, Any] = {"role": "unknown", "root_swarm_id": "", "root_owner_session": ""}
    if callable(role_fn):
        with contextlib.suppress(Exception):
            info = dict(role_fn(sid, session_key=session_key, base_db_path=base_db_path) or info)
    role = str(info.get("role") or "unknown")
    if role != "owner" and conn is not None and _roster_member_elsewhere(conn, sid):
        role = "worker"
    if role == "worker":
        return {
            "allowed": False,
            "role": role,
            "root_swarm_id": str(info.get("root_swarm_id") or ""),
            "root_owner_session": str(info.get("root_owner_session") or ""),
            "reason": (
                "Cross-session history is owner-only; a swarm worker cannot read archived swarms. "
                "Ask the Primary (the session that opened the swarm) for the record you need."
            ),
            "error_code": "unauthorized",
        }
    return {
        "allowed": True,
        "role": role,
        "root_swarm_id": str(info.get("root_swarm_id") or ""),
        "root_owner_session": str(info.get("root_owner_session") or ""),
        "reason": "",
    }


def archive_current_repo(
    session_id: str = "",
    *,
    fallback: str = "",
    base_db_path: str | os.PathLike[str] | None = None,
) -> str:
    """Resolve the repository the caller is (or was last) swarming, else cwd/fallback.

    ``repo='current'`` for history means "the repo this Primary is working in". The caller's own
    lineage route names their latest root partition; its root scope carries ``loop_spec.project_root``.
    With no route (a fresh session) the process working directory is the honest answer.
    """
    sid = str(session_id or "").strip()
    key_fn = getattr(_b, "workspace_repo_key", None)
    role_fn = getattr(_b, "lineage_session_role", None)
    if sid and callable(role_fn) and callable(key_fn):
        root: dict[str, Any] = {}
        with contextlib.suppress(Exception):
            root = dict(role_fn(sid, base_db_path=base_db_path) or {})
        db_path = root.get("db_path")
        root_id = str(root.get("root_swarm_id") or "")
        if db_path is not None and root_id and Path(db_path).is_file():
            conn: sqlite3.Connection | None = None
            try:
                conn = _open_ro(Path(db_path))
                row = conn.execute(
                    "SELECT loop_spec_json FROM scopes WHERE scope_id=? OR root_swarm_id=?"
                    " ORDER BY depth ASC LIMIT 1",
                    (root_id, root_id),
                ).fetchone()
                if row is not None:
                    lp = json.loads(str(row["loop_spec_json"] or "{}"))
                    if isinstance(lp, dict):
                        for k in ("project_root", "cwd", "repo_root", "workspace_root"):
                            val = str(lp.get(k) or "").strip()
                            if val and os.path.isdir(val):
                                return str(key_fn(val))
            except (sqlite3.Error, OSError, ValueError):
                pass
            finally:
                if conn is not None:
                    with contextlib.suppress(Exception):
                        conn.close()
    raw = str(fallback or "").strip() or os.getcwd()
    if callable(key_fn):
        with contextlib.suppress(Exception):
            return str(key_fn(raw))
    return raw


def _row_for_history(row: dict[str, Any], *, owner_session: str, repo_root: str) -> dict[str, Any]:
    """Project one catalog row into the drawer's row shape (additive, no absolute paths)."""
    owner = str(row.get("owner_session") or "")
    resolved = ""
    rel_fn = getattr(_b, "lineage_db_for_relpath", None)
    if callable(rel_fn) and str(row.get("db_relpath") or "").strip():
        with contextlib.suppress(Exception):
            got = rel_fn(str(row["db_relpath"]))
            resolved = str(got) if got is not None else ""
    cost_usd_init = round(float(row.get("cost_usd") or 0.0), 6)
    out = {
        "swarm_id": str(row.get("root_swarm_id") or ""),
        "root_swarm_id": str(row.get("root_swarm_id") or ""),
        "goal": str(row.get("goal_title") or ""),
        "repo_label": str(row.get("repo_label") or ""),
        "project_root_realpath": str(row.get("project_root_realpath") or ""),
        "profile": str(row.get("profile") or ""),
        "state": str(row.get("state") or ""),
        "verified": bool(row.get("verified")),
        "steps_done": int(row.get("steps_done") or 0),
        "steps_total": int(row.get("steps_total") or 0),
        "cost_usd": cost_usd_init,
        "cost_status": str(row.get("cost_status") or ("priced" if cost_usd_init > 0.0 else "unknown")),
        "total_tokens": int(row.get("total_tokens") or 0),
        "git_base_sha": str(row.get("git_base_sha") or ""),
        "git_landed_sha": str(row.get("git_landed_sha") or ""),
        "integrate_branch": str(row.get("integrate_branch") or ""),
        "pinned": bool(row.get("pinned")),
        "summary_digest": str(row.get("summary_digest") or ""),
        "created_ts": float(row.get("created_ts") or 0.0),
        "closed_ts": row.get("closed_ts"),
        "created_at": _now_iso(row.get("created_ts")),
        "closed_at": _now_iso(row.get("closed_ts")),
        "mine": bool(owner and owner_session and owner == str(owner_session)),
        "owner_tag": owner[-8:] if owner else "",
        "available": bool(resolved and Path(resolved).is_file()),
        "repo_match": bool(repo_root and str(row.get("project_root_realpath") or "") == repo_root),
    }
    if out["available"]:
        live = _live_board_projection(Path(resolved), out["root_swarm_id"])
        if live:
            # Catalog rows are a snapshot written at open/close; an open swarm's steps are
            # created after open (and on a crash may never close), so the live board is the
            # honest count for history visibility.
            if live.get("state"):
                out["state"] = str(live["state"])
            if live.get("goal") and not out["goal"]:
                out["goal"] = str(live["goal"])
            if "steps_total" in live:
                out["steps_total"] = int(live["steps_total"])
                out["steps_done"] = int(live["steps_done"])
            live_cost = float(live.get("cost_usd") or 0.0)
            if out["cost_usd"] <= 0.0 and live_cost > 0.0:
                out["cost_usd"] = round(live_cost, 6)
                out["cost_status"] = str(live.get("cost_status") or "estimated")
            elif live.get("cost_status") in ("priced", "estimated") and out["cost_usd"] > 0.0 and not row.get("cost_status"):
                out["cost_status"] = str(live["cost_status"])
            live_tokens = int(live.get("total_tokens") or 0)
            if out["total_tokens"] <= 0 and live_tokens > 0:
                out["total_tokens"] = live_tokens
    return out


def _live_board_projection(db_path: Path, root_swarm_id: str) -> dict[str, Any]:
    """Read-only overlay of live scope state, step counts, and honest cost/token fallback.

    Never writes or creates files; a missing/pruned/unreadable database returns ``{}`` so the
    catalog's snapshot values remain authoritative for tombstones.
    """
    rid = str(root_swarm_id or "").strip()
    if not rid:
        return {}
    conn: sqlite3.Connection | None = None
    try:
        conn = _open_ro(db_path)
        sc_cols: set[str] = set()
        with contextlib.suppress(sqlite3.Error):
            sc_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(scopes)").fetchall()}
        extra_cols: list[str] = []
        for col in ("close_capsule_json", "budget_json"):
            extra_cols.append(col if col in sc_cols else f"'' AS {col}")
        row = conn.execute(
            f"SELECT scope_id, state, vision_anchor_json, {', '.join(extra_cols)} FROM scopes"
            " WHERE scope_id=? OR root_swarm_id=? ORDER BY depth ASC LIMIT 1",
            (rid, rid),
        ).fetchone()
        if row is None:
            return {}
        out: dict[str, Any] = {}
        root_scope_id = str(row["scope_id"] or rid)
        state = str(row["state"] or "").strip().lower()
        if state:
            out["state"] = state
        with contextlib.suppress(Exception):
            va = json.loads(str(row["vision_anchor_json"] or "{}"))
            if isinstance(va, dict):
                goal = " ".join(str(va.get("goal") or "").split())[:200]
                if goal:
                    out["goal"] = goal
        try:
            counts: dict[str, int] = {}
            for r in conn.execute(
                "SELECT s.status AS status, COUNT(*) AS n FROM steps s"
                " JOIN scopes c ON c.scope_id = s.scope_id WHERE c.root_swarm_id=?"
                " GROUP BY s.status",
                (rid,),
            ).fetchall():
                counts[str(r["status"] or "unknown").lower()] = int(r["n"] or 0)
            out["steps_total"] = sum(counts.values())
            out["steps_done"] = int(counts.get("done", 0) + counts.get("verified", 0))
        except sqlite3.Error:
            pass
        # Cost/token fallback: capsule -> runtime_kv scope_metrics.forensics -> budget_json.usage
        proj_cost = 0.0
        proj_cs = "unknown"
        proj_tokens = 0
        raw_cap = str(row["close_capsule_json"] or "").strip()
        if raw_cap:
            with contextlib.suppress(Exception):
                cap = json.loads(raw_cap)
                if isinstance(cap, dict):
                    t_map = cap.get("totals") if isinstance(cap.get("totals"), dict) else cap
                    c_val = float(t_map.get("cost_usd") or 0.0)
                    c_st = str(t_map.get("cost_status") or "").strip().lower()
                    if c_val > 0.0:
                        proj_cost = c_val
                        proj_cs = "estimated" if c_st in ("estimated", "api_equiv_estimated") else "priced"
                    else:
                        rep_v = float(t_map.get("reported_cost_usd") or 0.0)
                        est_v = float(t_map.get("estimated_api_equiv_usd") or 0.0)
                        if rep_v > 0.0:
                            proj_cost, proj_cs = rep_v, "priced"
                        elif est_v > 0.0:
                            proj_cost, proj_cs = est_v, "estimated"
                    proj_tokens = int(t_map.get("total_tokens") or 0)
                    if proj_tokens <= 0 and isinstance(cap.get("members"), list):
                        for m in cap["members"]:
                            if isinstance(m, dict):
                                mt = int(m.get("total_tokens") or 0)
                                if mt <= 0:
                                    mt = (
                                        int(m.get("input_tokens") or 0)
                                        + int(m.get("cached_tokens") or 0)
                                        + int(m.get("cache_write_tokens") or 0)
                                        + int(m.get("output_tokens") or 0)
                                    )
                                proj_tokens += max(0, mt)
        if proj_cost <= 0.0 or proj_tokens <= 0:
            with contextlib.suppress(Exception):
                kv_row = conn.execute(
                    "SELECT value_json FROM runtime_kv WHERE scope_id=? AND key='scope_metrics' LIMIT 1",
                    (root_scope_id,),
                ).fetchone()
                if kv_row is not None:
                    kv_val = json.loads(str(kv_row[0] or "{}"))
                    fx = kv_val.get("forensics") if isinstance(kv_val, dict) else None
                    fx_tot = fx.get("totals") if isinstance(fx, dict) and isinstance(fx.get("totals"), dict) else {}
                    if not fx_tot and isinstance(fx, dict) and isinstance(fx.get("by_session"), dict):
                        fx_tot = {
                            "reported_cost_usd": sum(float((s or {}).get("reported_cost_usd") or 0.0) for s in fx["by_session"].values() if isinstance(s, dict)),
                            "estimated_api_equiv_usd": sum(float((s or {}).get("estimated_api_equiv_usd") or 0.0) for s in fx["by_session"].values() if isinstance(s, dict)),
                            "tokens_in": sum(int((s or {}).get("tokens_in") or 0) for s in fx["by_session"].values() if isinstance(s, dict)),
                            "tokens_out": sum(int((s or {}).get("tokens_out") or 0) for s in fx["by_session"].values() if isinstance(s, dict)),
                            "cache_read": sum(int((s or {}).get("cache_read") or 0) for s in fx["by_session"].values() if isinstance(s, dict)),
                            "cache_write": sum(int((s or {}).get("cache_write") or 0) for s in fx["by_session"].values() if isinstance(s, dict)),
                        }
                    if proj_cost <= 0.0 and fx_tot:
                        rep_f = float(fx_tot.get("reported_cost_usd") or 0.0)
                        est_f = float(fx_tot.get("estimated_api_equiv_usd") or 0.0)
                        if rep_f > 0.0:
                            proj_cost, proj_cs = rep_f, "priced"
                        elif est_f > 0.0:
                            proj_cost, proj_cs = est_f, "estimated"
                    if proj_tokens <= 0 and fx_tot:
                        proj_tokens = (
                            int(fx_tot.get("tokens_in") or 0)
                            + int(fx_tot.get("tokens_out") or 0)
                            + int(fx_tot.get("cache_read") or 0)
                            + int(fx_tot.get("cache_write") or 0)
                        )
        if proj_cost <= 0.0 or proj_tokens <= 0:
            raw_bud = str(row["budget_json"] or "").strip()
            if raw_bud:
                with contextlib.suppress(Exception):
                    bud = json.loads(raw_bud)
                    bu = bud.get("usage") if isinstance(bud, dict) and isinstance(bud.get("usage"), dict) else {}
                    if proj_cost <= 0.0:
                        bc = float(bu.get("cost_usd") or 0.0)
                        if bc > 0.0:
                            bcs = str(bu.get("cost_status") or "").strip().lower()
                            proj_cost = bc
                            proj_cs = "estimated" if bcs in ("estimated", "api_equiv_estimated") else "priced"
                    if proj_tokens <= 0:
                        bt = int(bu.get("tokens") or 0) or (
                            int(bu.get("uncached_tokens") or 0)
                            + int(bu.get("cache_read_tokens") or 0)
                            + int(bu.get("cache_write_tokens") or 0)
                        )
                        if bt > 0:
                            proj_tokens = bt
        if proj_cost > 0.0:
            out["cost_usd"] = round(proj_cost, 6)
            out["cost_status"] = proj_cs
        if proj_tokens > 0:
            out["total_tokens"] = int(proj_tokens)
        return out
    except (sqlite3.Error, OSError, ValueError):
        return {}
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def archive_history(
    *,
    repo: str = "current",
    project_root: str = "",
    query: str = "",
    limit: int = HISTORY_DEFAULT_LIMIT,
    owner_session: str = "",
    mine_only: bool = False,
    state: str = "",
    include_open: bool = True,
    pinned: bool | None = None,
    base_db_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """List archived root swarms for this repo (``repo='current'``) or every repo (``'all'``).

    Returns ``{"ok": True, "repo": ..., "repo_label": ..., "count": n, "swarms": [...], "truncated": b}``.
    Never raises and never creates a file: no catalog yet is an empty list, not an error.
    """
    mode = str(repo or "current").strip().lower() or "current"
    if mode not in ("current", "all"):
        return {
            "ok": False,
            "error": "repo must be 'current' or 'all'",
            "error_code": "invalid_param",
            "repo": mode,
            "swarms": [],
            "count": 0,
        }
    key_fn = getattr(_b, "workspace_repo_key", None)
    repo_root = ""
    if mode == "current":
        raw = str(project_root or "").strip() or archive_current_repo(owner_session, base_db_path=base_db_path)
        repo_root = str(key_fn(raw)) if callable(key_fn) and raw else raw
    try:
        lim = max(1, min(int(limit or HISTORY_DEFAULT_LIMIT), HISTORY_MAX_LIMIT))
    except (TypeError, ValueError):
        lim = HISTORY_DEFAULT_LIMIT
    list_fn = getattr(_b, "catalog_list", None)
    rows: list[dict[str, Any]] = []
    if callable(list_fn):
        with contextlib.suppress(Exception):
            rows = list(
                list_fn(
                    repo_root=repo_root,
                    owner_session=str(owner_session or "") if mine_only else "",
                    query=str(query or ""),
                    state=str(state or ""),
                    pinned=pinned,
                    limit=lim + 1,
                    base_db_path=base_db_path,
                )
                or []
            )
    if not include_open:
        rows = [r for r in rows if str(r.get("state") or "").lower() != "open"]
    truncated = len(rows) > lim
    rows = rows[:lim]
    swarms = [_row_for_history(r, owner_session=owner_session, repo_root=repo_root) for r in rows]
    return {
        "ok": True,
        "repo": mode,
        "repo_root": repo_root,
        "repo_label": _repo_label(repo_root) if repo_root else "",
        "count": len(swarms),
        "truncated": truncated,
        "swarms": swarms,
    }


def _verdict_rows(conn: sqlite3.Connection, root_id: str, limit: int) -> list[dict[str, Any]]:
    try:
        rows = conn.execute(
            "SELECT a.id, a.step_id, a.producer_session, a.meta_json, a.created_ts FROM artifacts a"
            " JOIN scopes s ON s.scope_id = a.scope_id"
            " WHERE s.root_swarm_id=? AND a.type='verdict' ORDER BY a.id DESC LIMIT ?",
            (root_id, limit),
        ).fetchall()
    except sqlite3.Error:
        return []
    out: list[dict[str, Any]] = []
    for r in rows:
        meta: dict[str, Any] = {}
        with contextlib.suppress(Exception):
            parsed = json.loads(str(r["meta_json"] or "{}"))
            meta = parsed if isinstance(parsed, dict) else {}
        prod = str(r["producer_session"] or "")
        entry: dict[str, Any] = {
            "artifact_id": int(r["id"]),
            "step_id": int(r["step_id"] or 0),
            "judge": prod[-8:] if prod else "",
            "verdict": str(meta.get("verdict") or ""),
        }
        for extra in ("checks", "verdict_data"):
            if meta.get(extra):
                entry[extra] = meta[extra]
        out.append(entry)
    return out


def _artifacts(conn: sqlite3.Connection, root_id: str, limit: int) -> list[dict[str, Any]]:
    try:
        rows = conn.execute(
            "SELECT a.id, a.name, a.type, a.scope_id FROM artifacts a"
            " JOIN scopes s ON s.scope_id = a.scope_id"
            " WHERE s.root_swarm_id=? ORDER BY a.id DESC LIMIT ?",
            (root_id, limit),
        ).fetchall()
    except sqlite3.Error:
        return []
    return [
        {
            "artifact_id": int(r["id"]),
            "name": str(r["name"] or ""),
            "type": str(r["type"] or ""),
            "scope_id": str(r["scope_id"] or ""),
        }
        for r in rows
    ]


def _step_counts(conn: sqlite3.Connection, root_id: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    try:
        rows = conn.execute(
            "SELECT s.status AS status, COUNT(*) AS n FROM steps s"
            " JOIN scopes c ON c.scope_id = s.scope_id WHERE c.root_swarm_id=? GROUP BY s.status",
            (root_id,),
        ).fetchall()
    except sqlite3.Error:
        return counts
    for r in rows:
        counts[str(r["status"] or "unknown")] = int(r["n"] or 0)
    return counts


def _capsule_link(conn: sqlite3.Connection, root_id: str) -> dict[str, Any]:
    """Describe the close capsule the v8→v9 migration will add, when this database already has one.

    Wave 2.1 links to it (presence + digest + totals) without depending on it: a v8 database answers
    ``{"present": False}`` and nothing else changes.
    """
    try:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(scopes)").fetchall()}
    except sqlite3.Error:
        return {"present": False}
    if "close_capsule_json" not in cols:
        return {"present": False}
    try:
        row = conn.execute("SELECT close_capsule_json FROM scopes WHERE scope_id=?", (root_id,)).fetchone()
    except sqlite3.Error:
        return {"present": False}
    raw = str((row[0] if row is not None else "") or "").strip()
    if not raw:
        return {"present": False}
    out: dict[str, Any] = {
        "present": True,
        "bytes": len(raw),
        "digest": hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest(),
    }
    try:
        cap = json.loads(raw)
    except Exception:
        return out
    if isinstance(cap, dict):
        totals = cap.get("totals") if isinstance(cap.get("totals"), dict) else cap
        for key in ("cost_usd", "total_tokens", "calls", "members"):
            if isinstance(totals, dict) and totals.get(key) is not None:
                out[key] = totals.get(key)
        if isinstance(cap.get("members"), list):
            out["member_count"] = len(cap["members"])
    return out


def archive_inspect(
    target_swarm_id: str,
    *,
    owner_session: str = "",
    limit: int = HISTORY_DEFAULT_LIMIT,
    base_db_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Open one archived root swarm read-only and return its record.

    A pruned or externally deleted swarm database answers a typed tombstone
    (``available: False, archive_missing: True``) with the catalog row intact — the summary digest,
    verdict count, cost and SHAs survive even when the board rows are gone.
    """
    target = str(target_swarm_id or "").strip()
    if not target:
        return {"ok": False, "error": "target_swarm_id is required for action='inspect_archive'", "error_code": "missing_param"}
    get_fn = getattr(_b, "catalog_get", None)
    row: dict[str, Any] | None = None
    if callable(get_fn):
        with contextlib.suppress(Exception):
            row = get_fn(target, base_db_path=base_db_path)
    if not isinstance(row, dict):
        return {
            "ok": False,
            "error": f"no archived swarm {target!r} in this profile's catalog",
            "error_code": "not_found",
            "target_swarm_id": target,
        }
    try:
        lim = max(1, min(int(limit or HISTORY_DEFAULT_LIMIT), HISTORY_MAX_LIMIT))
    except (TypeError, ValueError):
        lim = HISTORY_DEFAULT_LIMIT
    swarm = _row_for_history(row, owner_session=owner_session, repo_root="")
    out: dict[str, Any] = {
        "ok": True,
        "target_swarm_id": target,
        "swarm": swarm,
        "summary_digest": str(row.get("summary_digest") or ""),
        "goal": str(row.get("goal_title") or ""),
        "verified": bool(row.get("verified")),
        "state": str(row.get("state") or ""),
        "cost_usd": round(float(row.get("cost_usd") or 0.0), 6),
        "total_tokens": int(row.get("total_tokens") or 0),
        "git_base_sha": str(row.get("git_base_sha") or ""),
        "git_landed_sha": str(row.get("git_landed_sha") or ""),
        "integrate_branch": str(row.get("integrate_branch") or ""),
        "forkable": True,
    }
    rel_fn = getattr(_b, "lineage_db_for_relpath", None)
    db_path: Path | None = None
    if callable(rel_fn) and str(row.get("db_relpath") or "").strip():
        with contextlib.suppress(Exception):
            db_path = rel_fn(str(row["db_relpath"]), base_db_path=base_db_path)
    if db_path is None or not Path(db_path).is_file():
        out.update(
            {
                "available": False,
                "archive_missing": True,
                "reason": "database_missing",
                "summary": "",
                "verdicts": [],
                "artifacts": [],
                "steps": {},
                "scopes": [],
                "capsule": {"present": False},
            }
        )
        return out
    out["swarm"] = _row_for_history(row, owner_session=owner_session, repo_root="")
    conn: sqlite3.Connection | None = None
    try:
        conn = _open_ro(Path(db_path))
        root_row = conn.execute(
            "SELECT scope_id, state, closed_by, summary, created_ts, closed_ts FROM scopes"
            " WHERE scope_id=? OR root_swarm_id=? ORDER BY depth ASC LIMIT 1",
            (target, target),
        ).fetchone()
        scope_rows = conn.execute(
            "SELECT scope_id, parent_scope_id, depth, state FROM scopes WHERE root_swarm_id=? ORDER BY depth ASC, created_ts ASC",
            (target,),
        ).fetchall()
        member_count = 0
        with contextlib.suppress(sqlite3.Error):
            member_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM roster r JOIN scopes s ON s.scope_id = r.scope_id WHERE s.root_swarm_id=?",
                    (target,),
                ).fetchone()[0]
                or 0
            )
        counts = _step_counts(conn, target)
        out.update(
            {
                "available": True,
                "archive_missing": False,
                "reason": "",
                "summary": str((root_row["summary"] if root_row is not None else "") or ""),
                "closed_by": str((root_row["closed_by"] if root_row is not None else "") or ""),
                "scopes": [
                    {
                        "scope_id": str(r["scope_id"] or ""),
                        "parent_scope_id": str(r["parent_scope_id"] or ""),
                        "depth": int(r["depth"] or 0),
                        "state": str(r["state"] or ""),
                    }
                    for r in scope_rows[:lim]
                ],
                "members": member_count,
                "steps": counts,
                "steps_total": sum(counts.values()),
                "steps_done": int(counts.get("done", 0) + counts.get("verified", 0)),
                "verdicts": _verdict_rows(conn, target, lim),
                "artifacts": _artifacts(conn, target, min(lim, _ARCHIVE_ROW_LIMIT)),
                "capsule": _capsule_link(conn, target),
            }
        )
        return out
    except (sqlite3.Error, OSError) as exc:
        out.update(
            {
                "available": False,
                "archive_missing": True,
                "reason": "database_unreadable",
                "summary": "",
                "verdicts": [],
                "artifacts": [],
                "steps": {},
                "scopes": [],
                "read_error": str(exc)[:200],
                "capsule": {"present": False},
            }
        )
        return out
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def archive_route_payload(
    *,
    repo: str = "current",
    project_root: str = "",
    query: str = "",
    limit: int = HISTORY_DEFAULT_LIMIT,
    viewer: str = "",
    mine_only: bool = False,
    state: str = "",
    pinned: bool | None = None,
    conn: sqlite3.Connection | None = None,
    base_db_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """``GET /swarms`` body: history rows plus the authenticated viewer's access verdict."""
    gate = archive_owner_check(viewer, conn=conn, base_db_path=base_db_path)
    if not gate.get("allowed"):
        return {
            "ok": False,
            "refused": True,
            "error": str(gate.get("reason") or "history is owner-only"),
            "error_code": "forbidden",
            "swarms": [],
            "count": 0,
        }
    body = archive_history(
        repo=repo,
        project_root=project_root,
        query=query,
        limit=limit,
        owner_session=viewer,
        mine_only=mine_only,
        state=state,
        pinned=pinned,
        base_db_path=base_db_path,
    )
    body["role"] = str(gate.get("role") or "unknown")
    return body
