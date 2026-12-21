"""Swarm bus submodule: first-class workstreams (Wave 28.8 Orchestration 2.0).

Workstreams are real execution/branch/harvest containers:

* bound to a desk directory ``missions/<scope_id>/workstreams/<slug>/``;
* bound to a scoped board channel ``#ws:<slug>``;
* bound to a staging branch ``swarm/<scope>/ws/<slug>``;
* carrying owned globs, contract ids, state, verified flag and health JSON;
* gated by zero-token ``approved`` reactions on ``kind='contract'`` artifacts/messages
  before shared-interface edits or a partial landing unlock;
* landable one workstream at a time via :func:`workstream_land` (partial harvest).
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import time
from typing import Any

from ._ref import bus_ref as _b

WORKSTREAM_STATES: tuple[str, ...] = (
    "planned",
    "contract_pending",
    "active",
    "blocked",
    "verified",
    "landed",
    "cancelled",
)

_WORKSTREAM_DDL = (
    """CREATE TABLE IF NOT EXISTS workstreams (
        ws_id TEXT PRIMARY KEY,
        scope_id TEXT,
        slug TEXT,
        title TEXT,
        lead_session TEXT,
        owned_globs_json TEXT,
        integrate_branch TEXT,
        contract_ids_json TEXT,
        state TEXT,
        verified INTEGER DEFAULT 0,
        health_json TEXT,
        created_ts REAL,
        updated_ts REAL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_workstreams_scope ON workstreams(scope_id, state)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_workstreams_slug ON workstreams(scope_id, slug)",
)


def _ensure_table(conn: Any) -> None:
    with contextlib.suppress(Exception):
        for stmt in _WORKSTREAM_DDL:
            conn.execute(stmt)


def _now() -> float:
    try:
        return float(_b._now())
    except Exception:
        return time.time()


def workstream_slug(raw: Any, fallback: str = "ws") -> str:
    """Canonical channel/branch-safe slug for a workstream title or id."""
    text = str(raw or "").strip().lower()
    text = re.sub(r"[^a-z0-9._-]+", "-", text).strip("-._")
    text = re.sub(r"-{2,}", "-", text)
    return (text or fallback)[:48]


def _scope_token(scope_id: Any) -> str:
    token = re.sub(r"[^A-Za-z0-9._-]+", "-", str(scope_id or "").strip()).strip("-._")
    return token[:64] or "scope"


def workstream_channel(slug: Any) -> str:
    """Scoped board channel for one workstream (``#ws:<slug>``)."""
    return f"ws:{workstream_slug(slug)}"


def workstream_staging_branch(scope_id: Any, slug: Any, *, root_swarm_id: Any = "") -> str:
    """Default staging branch for one workstream: ``swarm/<scope>/ws/<slug>``."""
    return f"swarm/{_scope_token(root_swarm_id or scope_id)}/ws/{workstream_slug(slug)}"


def workstream_desk_dir(scope_id: Any, slug: Any, *, bus_root: str = "", home: str = "") -> str:
    """Desk directory bound to a workstream: ``missions/<scope_id>/workstreams/<slug>/``."""
    base = str(bus_root or "").strip()
    if not base:
        root = str(home or os.environ.get("HERMES_HOME") or "").strip()
        if not root and os.name == "nt":
            local_app = str(os.environ.get("LOCALAPPDATA") or "").strip()
            if local_app:
                root = os.path.join(local_app, "hermes")
        base = os.path.join(root, "plugin-data", "hermes-swarm") if root else os.path.join("plugin-data", "hermes-swarm")
    base = os.path.join(base, "missions", str(scope_id or ""), "workstreams", workstream_slug(slug))
    return base.replace("\\", "/").rstrip("/") + "/"


def _json_list(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return list(raw)
    if isinstance(raw, tuple):
        return list(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            val = json.loads(raw)
            return val if isinstance(val, list) else []
        except Exception:
            return []
    return []


def _json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            val = json.loads(raw)
            return val if isinstance(val, dict) else {}
        except Exception:
            return {}
    return {}


def _norm_globs(raw: Any) -> list[str]:
    vals = raw if isinstance(raw, (list, tuple, set)) else ([raw] if raw else [])
    out: list[str] = []
    for item in vals:
        text = str(item or "").strip().replace("\\", "/")
        if text and text not in out:
            out.append(text)
    return out


def _row_to_record(conn: Any, row: Any, *, refresh: bool = True) -> dict[str, Any]:
    d = dict(row)
    ws_id = str(d.get("ws_id") or "")
    scope_id = str(d.get("scope_id") or "")
    slug = str(d.get("slug") or workstream_slug(ws_id))
    out: dict[str, Any] = {
        "ws_id": ws_id,
        "scope_id": scope_id,
        "slug": slug,
        "title": str(d.get("title") or slug),
        "lead_session": str(d.get("lead_session") or ""),
        "owned_globs": _json_list(d.get("owned_globs_json")),
        "owned_globs_json": str(d.get("owned_globs_json") or "[]"),
        "integrate_branch": str(d.get("integrate_branch") or workstream_staging_branch(scope_id, slug)),
        "contract_ids": _json_list(d.get("contract_ids_json")),
        "contract_ids_json": str(d.get("contract_ids_json") or "[]"),
        "state": str(d.get("state") or "planned"),
        "verified": bool(int(d.get("verified") or 0)),
        "health": _json_dict(d.get("health_json")),
        "health_json": str(d.get("health_json") or "{}"),
        "created_ts": float(d.get("created_ts") or 0.0),
        "updated_ts": float(d.get("updated_ts") or 0.0),
        "channel": workstream_channel(slug),
        "channel_handle": f"#ws:{slug}",
        "mission_dir": workstream_desk_dir(scope_id, slug),
        "desk_dir": workstream_desk_dir(scope_id, slug),
        "staging_branch": str(d.get("integrate_branch") or workstream_staging_branch(scope_id, slug)),
    }
    if refresh:
        with contextlib.suppress(Exception):
            gate = workstream_contract_gate(conn, scope_id, ws_id)
            out["contract_gate"] = gate
            out["contracts_unlocked"] = bool(gate.get("unlocked"))
            out["contracts_pending"] = int(gate.get("pending_count") or 0)
            if _auto_state_change_allowed(out["state"]):
                has_land_conflict = bool(int(((out.get("health") or {}).get("last_land") or {}).get("conflicts") or 0) > 0)
                if not (out["state"] == "blocked" and has_land_conflict):
                    new_state = _state_from_gate(out["state"], gate)
                    if new_state != out["state"]:
                        _set_state_only(conn, ws_id, new_state)
                        out["state"] = new_state
    return out


def _auto_state_change_allowed(state: str) -> bool:
    return str(state or "").lower() in ("planned", "contract_pending", "active", "blocked", "")


def _state_from_gate(current: str, gate: dict[str, Any]) -> str:
    cur = str(current or "").lower()
    if gate.get("unlocked"):
        return "active" if cur in ("contract_pending", "planned", "blocked", "") else cur
    return "contract_pending" if cur in ("planned", "active", "contract_pending", "") else cur


def _set_state_only(conn: Any, ws_id: str, state: str) -> None:
    def _op() -> None:
        conn.execute(
            "UPDATE workstreams SET state=?, updated_ts=? WHERE ws_id=?",
            (state, _now(), ws_id),
        )

    with contextlib.suppress(Exception):
        _b._run_immediate(conn, _op)


def _contract_ref_id(ref: Any) -> tuple[int, int]:
    """Return ``(message_id, artifact_id)`` for a contract reference.

    Accepts an int message id, ``"msg:12"``, ``"artifact:7"``, a dict, or a bare string.
    """
    if isinstance(ref, dict):
        try:
            return int(ref.get("message_id") or 0), int(ref.get("artifact_id") or ref.get("id") or 0)
        except Exception:
            return 0, 0
    if isinstance(ref, bool):
        return 0, 0
    if isinstance(ref, int):
        return max(0, int(ref)), 0
    text = str(ref or "").strip().lower()
    if not text:
        return 0, 0
    if text.startswith("artifact:"):
        with contextlib.suppress(Exception):
            return 0, max(0, int(text.split(":", 1)[1]))
        return 0, 0
    if text.startswith("msg:"):
        text = text.split(":", 1)[1]
    with contextlib.suppress(Exception):
        return max(0, int(text)), 0
    return 0, 0


def _resolve_contract_message_id(conn: Any, scope_id: str, ref: Any) -> int:
    mid, aid = _contract_ref_id(ref)
    if mid:
        row = conn.execute("SELECT id FROM messages WHERE scope_id=? AND id=?", (scope_id, mid)).fetchone()
        if row is not None:
            return int(row[0] or 0)
    if aid:
        row = conn.execute("SELECT message_id, meta_json FROM artifacts WHERE scope_id=? AND id=?", (scope_id, aid)).fetchone()
        if row is not None:
            with contextlib.suppress(Exception):
                linked = int(row[0] or 0)
                if linked:
                    return linked
            meta = _json_dict(row[1])
            with contextlib.suppress(Exception):
                linked = int(meta.get("message_id") or 0)
                if linked:
                    return linked
    return 0


def _message_contract_satisfied(conn: Any, scope_id: str, msg_id: int, *, required: int = 1) -> dict[str, Any]:
    """Evaluate approved reactions on one contract message (sender approval never counts)."""
    row = conn.execute("SELECT id, sender_session, kind, channel FROM messages WHERE scope_id=? AND id=?", (scope_id, int(msg_id))).fetchone()
    if row is None:
        return {"message_id": int(msg_id), "exists": False, "required": required, "approved": [], "vetoed": [], "satisfied": False}
    sender = str(row["sender_session"] or "")
    approved: list[str] = []
    vetoed: list[str] = []
    try:
        rows = conn.execute(
            "SELECT reaction, actor_session FROM message_reactions WHERE scope_id=? AND message_id=? ORDER BY id ASC",
            (scope_id, int(msg_id)),
        ).fetchall()
    except Exception:
        rows = []
    for r in rows:
        actor = str(r["actor_session"] or "")
        react = str(r["reaction"] or "")
        if not actor or actor == sender:
            continue
        if react == "approved" and actor not in approved:
            approved.append(actor)
        elif react == "veto" and actor not in vetoed:
            vetoed.append(actor)
    return {
        "message_id": int(row["id"]),
        "exists": True,
        "sender": sender,
        "kind": str(row["kind"] or ""),
        "channel": str(row["channel"] or ""),
        "required": max(1, int(required or 1)),
        "approved": approved,
        "approved_count": len(approved),
        "vetoed": vetoed,
        "satisfied": len(approved) >= max(1, int(required or 1)) and not vetoed,
    }


def _effective_contract_refs(conn: Any, scope_id: str, record: dict[str, Any]) -> list[Any]:
    refs = list(record.get("contract_ids") or [])
    slug = str(record.get("slug") or "")
    if slug and conn is not None:
        # Any kind='contract' board message posted in #ws:<slug> joins the gate automatically.
        with contextlib.suppress(Exception):
            for r in conn.execute(
                "SELECT id FROM messages WHERE scope_id=? AND kind='contract' AND channel=? ORDER BY id ASC",
                (scope_id, workstream_channel(slug)),
            ).fetchall():
                mid = int(r[0] or 0)
                if mid and mid not in refs:
                    refs.append(mid)
    return refs


def workstream_contract_gate(conn: Any, scope_id: str, ref: Any) -> dict[str, Any]:
    """Gate shared-interface edits on approved reactions for every contract of one workstream.

    A workstream with no contracts is unlocked. Every linked ``kind='contract'`` message (explicit
    ``contract_ids`` plus any contract posted in ``#ws:<slug>``) must carry at least one
    ``approved`` reaction from a session other than the contract author, with no ``veto``.
    """
    record = _raw_record(conn, scope_id, ref)
    if record is None:
        return {"ok": False, "error": "workstream_not_found", "unlocked": False, "contracts": [], "pending_count": 0}
    refs = _effective_contract_refs(conn, scope_id, record)
    contracts: list[dict[str, Any]] = []
    pending: list[int] = []
    for ref_item in refs:
        mid = _resolve_contract_message_id(conn, scope_id, ref_item)
        if mid:
            st = _message_contract_satisfied(conn, scope_id, mid)
        else:
            st = {"message_id": 0, "exists": False, "required": 1, "approved": [], "vetoed": [], "satisfied": False}
        entry = {"ref": ref_item, **st}
        contracts.append(entry)
        if not st.get("satisfied"):
            pending.append(int(str(st.get("message_id") or 0)))
    unlocked = not pending
    return {
        "ok": True,
        "ws_id": record["ws_id"],
        "scope_id": scope_id,
        "slug": record["slug"],
        "unlocked": unlocked,
        "contracts": contracts,
        "contract_ids": refs,
        "required": len(contracts),
        "approved_count": sum(1 for c in contracts if c.get("satisfied")),
        "pending_count": len(pending),
        "pending_message_ids": pending,
    }


def _raw_record(conn: Any, scope_id: str, ref: Any) -> dict[str, Any] | None:
    if not str(scope_id or "").strip() or not str(ref or "").strip():
        return None
    _ensure_table(conn)
    try:
        row = conn.execute(
            "SELECT * FROM workstreams WHERE scope_id=? AND (ws_id=? OR slug=?) LIMIT 1",
            (scope_id, str(ref), str(ref)),
        ).fetchone()
    except Exception:
        return None
    if row is None:
        # slugified lookup (so '#ws:UI' or 'UI & Design' resolves a canonical slug)
        with contextlib.suppress(Exception):
            row = conn.execute(
                "SELECT * FROM workstreams WHERE scope_id=? AND slug=? LIMIT 1",
                (scope_id, workstream_slug(ref)),
            ).fetchone()
    if row is None:
        return None
    d = dict(row)
    d["slug"] = str(d.get("slug") or workstream_slug(d.get("ws_id")))
    d["owned_globs"] = _json_list(d.get("owned_globs_json"))
    d["contract_ids"] = _json_list(d.get("contract_ids_json"))
    d["health"] = _json_dict(d.get("health_json"))
    return d


def workstream_create(
    conn: Any,
    scope_id: str,
    slug: str = "",
    *,
    ws_id: str = "",
    title: str = "",
    lead_session: str = "",
    owned_globs: Any = None,
    integrate_branch: str = "",
    contract_ids: Any = None,
    state: str = "",
    verified: bool = False,
    health: Any = None,
) -> dict[str, Any]:
    """Create (or update in place) one first-class workstream and return its record."""
    sid = str(scope_id or "").strip()
    if not sid:
        return {"ok": False, "error": "scope_id is required"}
    canon = workstream_slug(slug or title or ws_id)
    wid = str(ws_id or f"{sid}:{canon}").strip()
    globs = _norm_globs(owned_globs)
    contracts = contract_ids if isinstance(contract_ids, list) else _json_list(contract_ids)
    health_d = _json_dict(health)
    branch = str(integrate_branch or "").strip() or workstream_staging_branch(sid, canon)
    now = _now()
    init_state = str(state or "").strip().lower()
    if init_state and init_state not in WORKSTREAM_STATES:
        return {"ok": False, "error": f"state must be one of: {', '.join(WORKSTREAM_STATES)}"}

    def _op() -> dict[str, Any]:
        _ensure_table(conn)
        existing = conn.execute("SELECT * FROM workstreams WHERE ws_id=?", (wid,)).fetchone()
        if existing is None:
            existing = conn.execute("SELECT * FROM workstreams WHERE scope_id=? AND slug=?", (sid, canon)).fetchone()
        if existing is not None:
            wid_eff = str(existing["ws_id"])
            merged_globs = globs or _json_list(existing["owned_globs_json"])
            merged_contracts = contracts if contract_ids is not None else _json_list(existing["contract_ids_json"])
            chain_v = str(existing["integrate_branch"] or branch) if not integrate_branch else branch
            conn.execute(
                "UPDATE workstreams SET title=?, lead_session=?, owned_globs_json=?, integrate_branch=?,"
                " contract_ids_json=?, state=?, verified=?, health_json=?, updated_ts=? WHERE ws_id=?",
                (
                    str(title or existing["title"] or canon),
                    str(lead_session or existing["lead_session"] or ""),
                    json.dumps(merged_globs, ensure_ascii=False),
                    chain_v,
                    json.dumps(merged_contracts, ensure_ascii=False),
                    init_state or str(existing["state"] or "planned"),
                    int(bool(verified)) if verified else int(existing["verified"] or 0),
                    json.dumps({**_json_dict(existing["health_json"]), **health_d}, ensure_ascii=False),
                    now,
                    wid_eff,
                ),
            )
            row = conn.execute("SELECT * FROM workstreams WHERE ws_id=?", (wid_eff,)).fetchone()
        else:
            conn.execute(
                "INSERT INTO workstreams(ws_id, scope_id, slug, title, lead_session, owned_globs_json,"
                " integrate_branch, contract_ids_json, state, verified, health_json, created_ts, updated_ts)"
                " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    wid,
                    sid,
                    canon,
                    str(title or canon),
                    str(lead_session or ""),
                    json.dumps(globs, ensure_ascii=False),
                    branch,
                    json.dumps(contracts, ensure_ascii=False),
                    init_state or ("contract_pending" if contracts else "planned"),
                    int(bool(verified)),
                    json.dumps(health_d, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM workstreams WHERE ws_id=?", (wid,)).fetchone()
        assert row is not None
        return dict(row)

    raw = _b._run_immediate(conn, _op)
    rec = _row_to_record(conn, raw, refresh=True)
    with contextlib.suppress(Exception):
        os.makedirs(rec["mission_dir"], exist_ok=True)
    with contextlib.suppress(Exception):
        _b._publish_scope_event(
            conn,
            "workstream.updated",
            scope_id=sid,
            payload={"scope_id": sid, "slug": rec["slug"], "ws_id": rec["ws_id"], "state": rec["state"]},
        )
    return {"ok": True, **rec}


def workstream_get(conn: Any, scope_id: str, ref: Any, *, refresh: bool = True) -> dict[str, Any] | None:
    """Resolve one workstream by ws_id or slug, enriched with gate/desk/channel bindings."""
    if not str(scope_id or "").strip() or not str(ref or "").strip():
        return None
    _ensure_table(conn)
    try:
        row = conn.execute(
            "SELECT * FROM workstreams WHERE scope_id=? AND (ws_id=? OR slug=?) LIMIT 1",
            (scope_id, str(ref), str(ref)),
        ).fetchone()
    except Exception:
        row = None
    if row is None:
        with contextlib.suppress(Exception):
            row = conn.execute(
                "SELECT * FROM workstreams WHERE scope_id=? AND slug=? LIMIT 1",
                (scope_id, workstream_slug(ref)),
            ).fetchone()
    if row is None:
        return None
    return _row_to_record(conn, row, refresh=refresh)


def workstream_list(conn: Any, scope_id: str, *, state: str = "", refresh: bool = True) -> list[dict[str, Any]]:
    """All registered workstreams for a scope, deterministic order (created_ts, insertion order)."""
    if not str(scope_id or "").strip():
        return []
    _ensure_table(conn)
    try:
        if state:
            rows = conn.execute(
                "SELECT * FROM workstreams WHERE scope_id=? AND state=? ORDER BY created_ts ASC, rowid ASC",
                (scope_id, str(state)),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM workstreams WHERE scope_id=? ORDER BY created_ts ASC, rowid ASC",
                (scope_id,),
            ).fetchall()
    except Exception:
        return []
    return [_row_to_record(conn, r, refresh=refresh) for r in rows]


def workstream_update(conn: Any, scope_id: str, ref: Any, **fields: Any) -> dict[str, Any]:
    """Update mutable workstream fields; unknown keys are ignored; never raises."""
    raw = _raw_record(conn, scope_id, ref)
    if raw is None:
        return {"ok": False, "error": "workstream_not_found"}
    allowed = {
        "title",
        "lead_session",
        "owned_globs",
        "integrate_branch",
        "contract_ids",
        "state",
        "verified",
        "health",
    }
    patch = {k: v for k, v in fields.items() if k in allowed}
    if "state" in patch and str(patch["state"]).lower() not in WORKSTREAM_STATES:
        return {"ok": False, "error": f"state must be one of: {', '.join(WORKSTREAM_STATES)}"}
    title = str(patch.get("title", raw.get("title") or raw["slug"]))
    lead = str(patch.get("lead_session", raw.get("lead_session") or ""))
    globs = _norm_globs(patch.get("owned_globs", raw.get("owned_globs")))
    branch = str(patch.get("integrate_branch", raw.get("integrate_branch") or ""))
    contracts = patch.get("contract_ids", raw.get("contract_ids"))
    contracts = list(contracts) if isinstance(contracts, (list, tuple)) else _json_list(contracts)
    state = str(patch.get("state", raw.get("state") or "planned")).lower()
    verified = bool(patch.get("verified", bool(int(raw.get("verified") or 0))))
    health = {**_json_dict(raw.get("health_json")), **(_json_dict(patch.get("health")) if "health" in patch else {})}
    now = _now()

    def _op() -> None:
        conn.execute(
            "UPDATE workstreams SET title=?, lead_session=?, owned_globs_json=?, integrate_branch=?,"
            " contract_ids_json=?, state=?, verified=?, health_json=?, updated_ts=? WHERE ws_id=?",
            (
                title,
                lead,
                json.dumps(globs, ensure_ascii=False),
                branch,
                json.dumps(contracts, ensure_ascii=False),
                state,
                int(verified),
                json.dumps(health, ensure_ascii=False),
                now,
                raw["ws_id"],
            ),
        )

    _b._run_immediate(conn, _op)
    rec = workstream_get(conn, scope_id, raw["ws_id"], refresh=False)
    if rec is None:
        return {"ok": False, "error": "workstream_not_found"}
    return {"ok": True, **rec}


def workstream_set_state(conn: Any, scope_id: str, ref: Any, state: str) -> dict[str, Any]:
    """Explicitly set a workstream state (validated)."""
    return workstream_update(conn, scope_id, ref, state=state)


def workstream_attach_contract(conn: Any, scope_id: str, ref: Any, contract_ref: Any) -> dict[str, Any]:
    """Attach one contract message/artifact reference to a workstream and refresh its gate."""
    raw = _raw_record(conn, scope_id, ref)
    if raw is None:
        return {"ok": False, "error": "workstream_not_found"}
    ids = list(raw.get("contract_ids") or [])
    mid = _resolve_contract_message_id(conn, scope_id, contract_ref)
    item: Any = mid if mid else contract_ref
    if item and item not in ids:
        ids.append(item)
    res = workstream_update(conn, scope_id, raw["ws_id"], contract_ids=ids)
    with contextlib.suppress(Exception):
        workstream_refresh_after_reaction(conn, scope_id, int(mid or 0))
    return res


def workstream_refresh_after_reaction(conn: Any, scope_id: str, message_id: int = 0) -> list[dict[str, Any]]:
    """Recompute contract gates after an ``approved``/``veto`` reaction and unlock states."""
    out: list[dict[str, Any]] = []
    for rec in workstream_list(conn, scope_id, refresh=False):
        gate = workstream_contract_gate(conn, scope_id, rec["ws_id"])
        cur = str(rec.get("state") or "").lower()
        if _auto_state_change_allowed(cur):
            new_state = _state_from_gate(cur, gate)
            if new_state != cur:
                _set_state_only(conn, rec["ws_id"], new_state)
                cur = new_state
        updated = workstream_get(conn, scope_id, rec["ws_id"], refresh=False) or {**rec, "state": cur}
        updated["contract_gate"] = gate
        updated["contracts_unlocked"] = bool(gate.get("unlocked"))
        out.append(updated)
    with contextlib.suppress(Exception):
        _b._publish_scope_event(
            conn,
            "workstream.contract_gate",
            scope_id=scope_id,
            payload={"scope_id": scope_id, "message_id": int(message_id or 0)},
        )
    return out


def _path_matches_glob(path: str, pattern: str) -> bool:
    p = str(path or "").strip().replace("\\", "/").lstrip("./")
    g = str(pattern or "").strip().replace("\\", "/").lstrip("./")
    if not p or not g:
        return False
    import fnmatch

    if fnmatch.fnmatch(p, g):
        return True
    if g.endswith("/**"):
        return p.startswith(g[:-3].rstrip("/") + "/") or p == g[:-3].rstrip("/")
    if g.endswith("/*"):
        return p.startswith(g[:-2].rstrip("/") + "/")
    return p == g


def _shared_interface_globs(conn: Any, scope_id: str, record: dict[str, Any]) -> list[str]:
    health = _json_dict(record.get("health"))
    shared = _norm_globs(health.get("shared_interfaces") or health.get("shared_globs"))
    # Without explicit declaration, a path owned by two or more workstreams is a shared interface.
    own = _norm_globs(record.get("owned_globs"))
    if own:
        for other in workstream_list(conn, scope_id, refresh=False):
            if other["ws_id"] == record["ws_id"]:
                continue
            for g in _norm_globs(other.get("owned_globs")):
                if g == own[0] or any(_path_matches_glob(g.replace("*", "x"), o) for o in own):
                    if g not in shared:
                        shared.append(g)
    return shared


def workstream_check_edit(conn: Any, scope_id: str, ref: Any, path: str = "") -> dict[str, Any]:
    """May a teammate edit ``path`` inside/for this workstream right now?

    Shared-interface paths stay locked while any linked ``kind='contract'`` message lacks an
    ``approved`` reaction. Non-shared owned paths are allowed; unowned paths are reported.
    """
    rec = workstream_get(conn, scope_id, ref, refresh=True)
    if rec is None:
        return {"ok": False, "allowed": False, "error": "workstream_not_found"}
    gate = rec.get("contract_gate") or workstream_contract_gate(conn, scope_id, rec["ws_id"])
    shared = _shared_interface_globs(conn, scope_id, rec)
    shared_hit = any(_path_matches_glob(path, g) for g in shared) if path else bool(shared and not gate.get("unlocked"))
    if gate.get("unlocked"):
        return {"ok": True, "allowed": True, "workstream": rec["slug"], "path": path, "gate": gate, "reason": "contracts approved"}
    if shared_hit:
        return {
            "ok": True,
            "allowed": False,
            "workstream": rec["slug"],
            "path": path,
            "gate": gate,
            "error_code": "contract_gate_locked",
            "reason": "shared-interface edit locked until every kind='contract' artifact has an approved reaction",
        }
    return {"ok": True, "allowed": True, "workstream": rec["slug"], "path": path, "gate": gate, "reason": "not a shared interface"}


# ── partial harvest / land one workstream ───────────────────────────────────


import threading as _ws_threading

_WS_REPO_LOCKS_GUARD = _ws_threading.Lock()
_WS_REPO_LOCKS: dict[str, _ws_threading.RLock] = {}


def _ws_repo_lock(project_root: str) -> _ws_threading.RLock:
    key = os.path.normcase(os.path.abspath(str(project_root or "")))
    with _WS_REPO_LOCKS_GUARD:
        lk = _WS_REPO_LOCKS.get(key)
        if lk is None:
            if len(_WS_REPO_LOCKS) >= 128:
                _WS_REPO_LOCKS.pop(next(iter(_WS_REPO_LOCKS)), None)
            lk = _ws_threading.RLock()
            _WS_REPO_LOCKS[key] = lk
        return lk


def _git_exec_mod() -> Any:
    try:
        from .._runner import git_exec as mod

        return mod
    except Exception:
        pass
    try:
        import importlib

        return importlib.import_module("_runner.git_exec")
    except Exception:
        return None


def _git_env_clean() -> dict[str, str]:
    gex = _git_exec_mod()
    if gex is not None:
        return gex.scrubbed_git_env()
    drop = {
        "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY", "GIT_PREFIX", "GIT_SUPER_PREFIX",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CEILING_DIRECTORIES",
        "GIT_CONFIG", "GIT_EXEC_PATH", "GIT_NAMESPACE",
    }
    env = {k: v for k, v in os.environ.items() if k.upper() not in drop}
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _git(args: list[str], cwd: str, *, timeout: int = 30, readonly: bool = False) -> subprocess.CompletedProcess:
    gex = _git_exec_mod()
    if gex is not None:
        return gex.run_git(args, cwd=cwd, timeout=timeout, readonly=readonly)
    cmd = ["git", *(["--no-optional-locks"] if readonly else []), "-c", "core.quotepath=false"]
    if os.name == "nt":
        cmd.extend(["-c", "core.longpaths=true"])
    cmd.extend(args)
    cflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0) if os.name == "nt" else 0
    return subprocess.run(
        cmd,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=_git_env_clean(),
        creationflags=cflags,
    )


def _git_identity_args(cwd: str) -> list[str]:
    gex = _git_exec_mod()
    if gex is not None:
        return gex.identity_fallback_args(cwd, fallback_name="hermes-swarm", fallback_email="hermes-swarm@localhost")
    extra: list[str] = []
    if _git(["config", "--get", "user.name"], cwd, timeout=10, readonly=True).returncode != 0:
        extra.extend(["-c", "user.name=hermes-swarm"])
    if _git(["config", "--get", "user.email"], cwd, timeout=10, readonly=True).returncode != 0:
        extra.extend(["-c", "user.email=hermes-swarm@localhost"])
    return extra


def _git_rev(project_root: str, ref: str) -> str:
    try:
        res = _git(["rev-parse", "--verify", "--quiet", ref], project_root, timeout=15)
    except Exception:
        return ""
    return (res.stdout or "").strip() if int(res.returncode or 0) == 0 else ""


def _git_ancestor(project_root: str, older: str, newer: str) -> bool:
    try:
        res = _git(["merge-base", "--is-ancestor", older, newer], project_root, timeout=15)
    except Exception:
        return False
    return int(res.returncode or 0) == 0


def _resolve_project_root(conn: Any, scope_id: str, override: str = "") -> str:
    if str(override or "").strip():
        return str(override).strip()
    with contextlib.suppress(Exception):
        scope = _b.scope_get(conn, scope_id) or {}
        ls = _json_dict(scope.get("loop_spec_json"))
        for key in ("project_root", "cwd", "workspace_root"):
            val = str(ls.get(key) or "").strip()
            if val:
                return val
    return ""


def _workstream_lane_branches(conn: Any, scope_id: str, slug: str) -> list[str]:
    """Lane branches for eligible (non-cancelled, non-failed) steps belonging to this workstream."""
    out: list[str] = []
    with contextlib.suppress(Exception):
        for row in conn.execute("SELECT step_id, work_packet_json, lane_key, status FROM steps WHERE scope_id=?", (scope_id,)).fetchall():
            pkt = _json_dict(row["work_packet_json"])
            if str(pkt.get("workstream") or "").strip() != slug:
                continue
            st_low = str(row["status"] or "").strip().lower()
            if st_low in ("failed", "blocked", "cancelled", "canceled", "paused") or pkt.get("cancelled"):
                continue
            if st_low != "done":
                continue
            step_id = int(row["step_id"] or 0)
            with contextlib.suppress(Exception):
                mq = conn.execute(
                    "SELECT branch_name, state FROM merge_queue WHERE scope_id=? AND step_id=? ORDER BY id DESC LIMIT 1",
                    (scope_id, step_id),
                ).fetchone()
                if mq is None:
                    continue
                mq_st = str(mq["state"] or "").strip().lower()
                if mq_st in ("cancelled", "canceled", "conflict", "failed", "aborted", "rejected"):
                    continue
                if str(mq["branch_name"] or "").strip():
                    br = str(mq["branch_name"]).strip()
                    if br not in out:
                        out.append(br)
    return out


def workstream_land(
    conn: Any,
    scope_id: str,
    ref: Any,
    *,
    project_root: str = "",
    branch: str = "",
    reason: str = "",
    record: bool = True,
    actor_session: str = "",
) -> dict[str, Any]:
    """`[Land Workstream Now]` partial harvest: merge ONE workstream's branch, never the scope.

    Refuses to land while the workstream's contract gate is locked. Lands only the workstream's
    staging branch (``integrate_branch``/``swarm/<scope>/ws/<slug>``) or, when that branch does
    not exist, its verified lane branches. Other workstreams stay untouched and the scope stays
    open for further work.
    """
    rec = workstream_get(conn, scope_id, ref, refresh=True)
    if rec is None:
        return {"ok": False, "error": f"workstream {ref!r} not found", "error_code": "not_found"}
    gate = rec.get("contract_gate") or workstream_contract_gate(conn, scope_id, rec["ws_id"])
    if not gate.get("unlocked"):
        return {
            "ok": False,
            "error": "contract gate locked: approve every kind='contract' artifact with an approved reaction first",
            "error_code": "contract_gate_locked",
            "workstream": rec["slug"],
            "contract_gate": gate,
        }
    proj = _resolve_project_root(conn, scope_id, project_root)
    if not proj or not os.path.isdir(os.path.join(proj, ".git")):
        # allow a bare git dir too (worktree edge case)
        if not proj or not os.path.isdir(proj) or _git_rev(proj, "HEAD") == "":
            return {"ok": False, "error": "project root is not a git repository", "error_code": "not_a_repo"}
    slug = rec["slug"]
    id_args = _git_identity_args(proj)
    with _ws_repo_lock(proj):
        head_before = _git_rev(proj, "HEAD")
        # Check for uncommitted dirty edits (tracked + untracked) using -z and quotepath=false.
        st_chk = _git(["status", "--porcelain=v1", "-z", "--untracked-files=all"], proj, timeout=15, readonly=True)
        dirty_paths: set[str] = set()
        if int(st_chk.returncode or 0) == 0:
            entries = (st_chk.stdout or "").split("\0")
            i = 0
            while i < len(entries):
                rec_ln = entries[i]
                i += 1
                if len(rec_ln) >= 4:
                    xy = rec_ln[:2]
                    raw_p = rec_ln[3:]
                    dirty_paths.add(os.path.normcase(raw_p.replace("\\", "/").lstrip("./")))
                    if ("R" in xy or "C" in xy) and i < len(entries):
                        old_p = entries[i]
                        i += 1
                        if old_p:
                            dirty_paths.add(os.path.normcase(old_p.replace("\\", "/").lstrip("./")))
        ls_hd = _git(["ls-tree", "-r", "--name-only", "-z", "HEAD"], proj, timeout=15, readonly=True)
        tracked_head: set[str] = {
            os.path.normcase(p.replace("\\", "/").lstrip("./"))
            for p in str(ls_hd.stdout or "").split("\0")
            if p.strip()
        } if int(ls_hd.returncode or 0) == 0 else set()
        candidates: list[str] = []
        requested = str(branch or "").strip()
        if requested:
            candidates.append(requested)
        staging = str(rec.get("integrate_branch") or "").strip()
        if staging and staging not in candidates:
            candidates.append(staging)
        if not requested and staging and not _git_rev(proj, staging):
            # staging branch not created yet: fall back to this workstream's verified lane branches
            for lb in _workstream_lane_branches(conn, scope_id, slug):
                if lb not in candidates and _git_rev(proj, lb):
                    candidates.append(lb)
        landed: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        seen: set[str] = set()
        any_merged_this_run = False
        rolled_back = False
        # Pre-load active claims outside this workstream's own done steps so we never merge over a live lease.
        foreign_claims: list[tuple[str, str]] = []
        with contextlib.suppress(Exception):
            ws_holders: set[str] = set()
            for srow in conn.execute(
                "SELECT step_id, child_session, work_packet_json FROM steps WHERE scope_id=?",
                (scope_id,),
            ).fetchall():
                spkt = _json_dict(srow["work_packet_json"])
                if str(spkt.get("workstream") or "").strip() == slug:
                    ws_holders.add(f"step:{int(srow['step_id'] or 0)}")
                    if str(srow["child_session"] or "").strip():
                        ws_holders.add(str(srow["child_session"]).strip())
            now_cl = _now()
            for crow in conn.execute(
                "SELECT item, holder_session FROM claims WHERE scope_id=? AND expires_ts>? AND holder_session!=''",
                (scope_id, now_cl),
            ).fetchall():
                hs = str(crow["holder_session"] or "").strip()
                if hs and hs not in ws_holders:
                    foreign_claims.append((str(crow["item"] or ""), hs))
        for cand in candidates:
            if not cand or cand in seen:
                continue
            seen.add(cand)
            if not _git_rev(proj, cand):
                continue
            # Refuse landing a branch explicitly marked cancelled/failed/conflict in merge_queue.
            mq_chk = None
            with contextlib.suppress(Exception):
                mq_chk = conn.execute(
                    "SELECT state, step_id FROM merge_queue WHERE scope_id=? AND branch_name=? ORDER BY id DESC LIMIT 1",
                    (scope_id, cand),
                ).fetchone()
            if mq_chk is not None:
                mq_st = str(mq_chk["state"] or "").strip().lower()
                if mq_st in ("cancelled", "canceled", "conflict", "failed", "aborted", "rejected"):
                    conflicts.append({"branch": cand, "reason": f"merge_queue state={mq_st}", "conflict_files": []})
                    continue
                mq_sid = int(mq_chk["step_id"] or 0)
                if mq_sid > 0:
                    st_row = conn.execute(
                        "SELECT status, work_packet_json FROM steps WHERE scope_id=? AND step_id=?",
                        (scope_id, mq_sid),
                    ).fetchone()
                    if st_row is not None:
                        st_l = str(st_row["status"] or "").strip().lower()
                        st_pkt = _json_dict(st_row["work_packet_json"])
                        if st_l in ("cancelled", "canceled", "failed", "blocked", "paused") or st_pkt.get("cancelled"):
                            conflicts.append({"branch": cand, "reason": f"step status={st_l}", "conflict_files": []})
                            continue
            if _git_ancestor(proj, cand, "HEAD"):
                landed.append({"branch": cand, "commit": _git_rev(proj, cand), "already_landed": True})
                continue
            diff_chk = _git(["diff", "--name-only", "-z", f"HEAD...{cand}"], proj, timeout=15, readonly=True)
            cand_files = [
                ln.replace("\\", "/").lstrip("./")
                for ln in (diff_chk.stdout or "").split("\0")
                if ln
            ]
            overlap_set: set[str] = set()
            if dirty_paths:
                cand_norm = {os.path.normcase(p) for p in cand_files}
                overlap_set.update(dirty_paths & cand_norm)
            for cf_rel in cand_files:
                cf_key = os.path.normcase(cf_rel)
                if cf_key not in tracked_head and os.path.lexists(os.path.join(proj, cf_rel)):
                    overlap_set.add(cf_key)
            if overlap_set:
                conflicts.append({"branch": cand, "reason": "dirty_overlap", "conflict_files": sorted(overlap_set)})
                continue
            if foreign_claims and cand_files:
                claim_hits: list[str] = []
                overlap_fn = getattr(_b, "_paths_overlap", None)
                for cf_path in cand_files:
                    for cl_item, _cl_holder in foreign_claims:
                        hit = bool(overlap_fn(cf_path, cl_item)) if callable(overlap_fn) else (os.path.normcase(cf_path) == os.path.normcase(cl_item.replace("\\", "/")))
                        if hit and cf_path not in claim_hits:
                            claim_hits.append(cf_path)
                            break
                if claim_hits:
                    conflicts.append({"branch": cand, "reason": "claim_conflict", "conflict_files": sorted(claim_hits)})
                    continue
            res = _git([*id_args, "merge", "--no-ff", "--no-edit", cand], proj, timeout=60)
            if int(res.returncode or 0) == 0:
                any_merged_this_run = True
                landed.append({"branch": cand, "commit": _git_rev(proj, "HEAD"), "already_landed": False})
                continue
            cf = _git(["diff", "--name-only", "--diff-filter=U"], proj, timeout=15)
            cfiles = [ln.strip() for ln in (cf.stdout or "").splitlines() if ln.strip()]
            _git(["merge", "--abort"], proj, timeout=15)
            conflicts.append({"branch": cand, "reason": "merge conflict", "conflict_files": cfiles})
        # CI5-05: multi-branch harvest must be atomic — roll back any earlier merges in this run
        # if a later branch conflicted, preserving unrelated dirty edits via `reset --merge`.
        if conflicts and any_merged_this_run and head_before:
            rb_res = _git(["reset", "--merge", head_before], proj, timeout=30)
            if int(rb_res.returncode or 0) == 0:
                rolled_back = True
                landed = []
        if not landed and not conflicts:
            return {
                "ok": False,
                "error": f"no landable branch for workstream {slug!r} (looked for {', '.join(candidates) or staging})",
                "error_code": "no_branch",
                "workstream": slug,
                "candidates": candidates,
            }
        head_after = _git_rev(proj, "HEAD")
    manifest = {
        "v": 1,
        "kind": "workstream_partial_harvest",
        "scope_id": scope_id,
        "workstream": slug,
        "branch_candidates": candidates,
        "integrate_branch": staging,
        "project_root": proj,
        "head_before": head_before,
        "head_after": head_after,
        "landed": landed,
        "landed_count": len(landed),
        "conflicts": conflicts,
        "rolled_back": rolled_back,
        "reason": str(reason or "partial harvest from /swarm land --workstream")[:500],
        "ts": _now(),
    }
    artifact_id = 0
    if record:
        add_fn = getattr(_b, "artifact_add", None)
        if callable(add_fn):
            with contextlib.suppress(Exception):
                art = add_fn(
                    conn,
                    scope_id,
                    actor_session or "swarm-land",
                    f"workstream_land:{slug}",
                    "report",
                    json.dumps(manifest, ensure_ascii=False),
                    meta={"kind": "workstream_land", "workstream": slug, "landed": len(landed)},
                )
                artifact_id = int((art or {}).get("id") or 0)
    if landed or (conflicts and rolled_back):
        is_clean_land = bool(landed) and len(conflicts) == 0
        health_patch = {
            "landed_sha": head_after,
            "last_land": {
                "head_before": head_before,
                "head_after": head_after,
                "landed_count": len(landed),
                "conflicts": len(conflicts),
                "rolled_back": rolled_back,
                "artifact_id": artifact_id,
            },
        }
        workstream_update(
            conn,
            scope_id,
            rec["ws_id"],
            state="landed" if is_clean_land else "blocked",
            verified=is_clean_land,
            health=health_patch,
        )
    # A landed workstream still leaves the scope open for the other workstreams.
    with contextlib.suppress(Exception):
        _b._publish_scope_event(
            conn,
            "workstream.landed",
            scope_id=scope_id,
            payload={"scope_id": scope_id, "workstream": slug, "landed_count": len(landed), "head_after": head_after},
        )
    return {
        "ok": bool(landed) and len(conflicts) == 0,
        "scope_id": scope_id,
        "workstream": slug,
        "landed": landed,
        "landed_count": len(landed),
        "conflicts": conflicts,
        "conflict_count": len(conflicts),
        "rolled_back": rolled_back,
        "head_before": head_before,
        "head_after": head_after,
        "manifest": manifest,
        "manifest_artifact_id": artifact_id,
        "state": "landed" if landed else rec.get("state"),
        "scope_stays_open": True,
    }


__all__ = [
    "WORKSTREAM_STATES",
    "workstream_attach_contract",
    "workstream_channel",
    "workstream_check_edit",
    "workstream_contract_gate",
    "workstream_create",
    "workstream_desk_dir",
    "workstream_get",
    "workstream_land",
    "workstream_list",
    "workstream_refresh_after_reaction",
    "workstream_set_state",
    "workstream_slug",
    "workstream_staging_branch",
    "workstream_update",
]
