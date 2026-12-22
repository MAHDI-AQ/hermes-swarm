"""Swarm bus submodule: steps."""
from __future__ import annotations

import json, logging, os, sqlite3
from collections.abc import Mapping
from typing import Any

from ._ref import bus_ref as _b

_log = logging.getLogger(__name__)


def step_is_cancelled(step: Mapping[str, Any] | sqlite3.Row | None) -> bool:
    """True when a step row represents an explicit cancellation (not a normal skip)."""
    if step is None:
        return False
    st = str(step["status"] if "status" in step.keys() else "" if hasattr(step, "keys") else "").strip().lower() if hasattr(step, "keys") else str((step or {}).get("status") or "").strip().lower()
    if st in ("cancelled", "canceled"):
        return True
    raw_pkt = step["work_packet_json"] if hasattr(step, "keys") and "work_packet_json" in step.keys() else (step.get("work_packet_json") if isinstance(step, Mapping) else None)
    if raw_pkt:
        pkt = _b._parse_meta(raw_pkt)
        if isinstance(pkt, dict) and pkt.get("cancelled"):
            return True
    return False


def _step_dep_status_map(rows: list[Any]) -> dict[int, str]:
    """Build step_id -> dependency status map, distinguishing cancelled from normal skip."""
    smap: dict[int, str] = {}
    for r in rows:
        sid_i = int(r["step_id"])
        smap[sid_i] = "cancelled" if step_is_cancelled(r) else str(r["status"] or "")
    return smap

def _normalize_depends_on(depends_on: Any) -> Any:
    """Normalize depends_on into compact JSON-serializable int list or predicate dict."""
    if depends_on is None or depends_on == "":
        return []
    if isinstance(depends_on, str):
        raw_s = depends_on.strip()
        if not raw_s:
            return []
        try:
            depends_on = json.loads(raw_s)
        except Exception:
            return []
    if isinstance(depends_on, (list, tuple, set)):
        out: list[Any] = []
        for x in depends_on:
            if isinstance(x, (dict, list, tuple)):
                out.append(_normalize_depends_on(x))
            else:
                try:
                    out.append(int(x))
                except (TypeError, ValueError):
                    pass
        return out
    if isinstance(depends_on, dict):
        norm: dict[str, Any] = {}
        for k in ("all", "any", "on_fail"):
            if k in depends_on:
                val = depends_on[k]
                norm[k] = _normalize_depends_on(val if isinstance(val, (list, tuple, set)) else [val])
        if "quorum" in depends_on and isinstance(depends_on["quorum"], dict):
            q = depends_on["quorum"]
            try:
                req_k = max(0, int(q.get("k", 1)))
            except (TypeError, ValueError):
                req_k = 1
            of_raw = q.get("of", [])
            norm["quorum"] = {"k": req_k, "of": _normalize_depends_on(of_raw if isinstance(of_raw, (list, tuple, set)) else [of_raw])}
        return norm
    try:
        return [int(depends_on)]
    except (TypeError, ValueError):
        return []

def step_create(conn: sqlite3.Connection, scope_id: str, name: str = "", *, role_profile: str = "coder",
                kind: str = "lane", max_attempts: int | None = None, depends_on: list[int] | dict[str, Any] | None = None,
                work_packet: Any = None, requires_verdict: bool | int = 0, evidence_cmd: str = "",
                git_base_sha: str = "", lane_key: str | None = None, race_group: str = "",
                edges: Any = None, subscribe_facts: Any = None, backlog_item_id: int | None = None) -> int:
    resolved_max = (
        max(1, int(max_attempts))
        if max_attempts is not None
        else max(1, int(_b._policies.resolve_role_profile(role_profile).max_attempts))
    )
    deps_json = json.dumps(_normalize_depends_on(depends_on), ensure_ascii=False)
    edges_json = _b._to_json(list(edges) if isinstance(edges, (list, tuple)) else (edges or []), "[]")
    subs_list = [str(x).strip().lower() for x in (subscribe_facts or []) if str(x or "").strip()] if isinstance(subscribe_facts, (list, tuple, set)) else []
    subs_json = json.dumps(list(dict.fromkeys(subs_list)), ensure_ascii=False)
    eff_wp = dict(work_packet) if isinstance(work_packet, dict) else (_b._parse_meta(work_packet) if isinstance(work_packet, str) and work_packet.strip().startswith("{") else {})
    if backlog_item_id is not None and int(backlog_item_id) > 0:
        eff_wp["backlog_item_id"] = int(backlog_item_id)
    elif work_packet is None:
        eff_wp = None
    wp_json = _b._to_json(eff_wp if eff_wp is not None else work_packet, "{}")
    def _op() -> int:
        if _b.scope_get(conn, scope_id) is None:
            raise ValueError(f"no such scope {scope_id!r}")
        cur = conn.execute(
            "INSERT INTO steps(scope_id, name, role_profile, kind, status, attempt, max_attempts, depends_on_json,"
            " work_packet_json, requires_verdict, evidence_cmd, git_base_sha, lane_key, race_group, edges_json, subscribe_facts_json)"
            " VALUES(?, ?, ?, ?, 'pending', 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (scope_id, (name or "").strip()[:128], (role_profile or "coder").strip().lower(), (kind or "lane").strip().lower(),
             resolved_max, deps_json, wp_json, 1 if requires_verdict else 0,
             (evidence_cmd or "").strip(), (git_base_sha or "").strip(), lane_key, (race_group or "").strip()[:128],
             edges_json, subs_json))
        return int(cur.lastrowid or 0)
    return int(_b._run_immediate(conn, _op))

def step_get(conn: sqlite3.Connection, scope_id: str, step_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM steps WHERE scope_id=? AND step_id=?", (scope_id, int(step_id))).fetchone()
    return dict(row) if row else None


def step_patch_packet(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    patch: Mapping[str, Any],
) -> dict[str, Any]:
    """Atomically read-modify-write ``steps.work_packet_json`` inside ``BEGIN IMMEDIATE``."""
    sid = str(scope_id or "").strip()
    try:
        step_i = int(step_id or 0)
    except (TypeError, ValueError):
        step_i = 0
    if not sid or step_i <= 0 or conn is None:
        return {}
    patch_d = dict(patch) if isinstance(patch, Mapping) else {}

    def _op() -> dict[str, Any]:
        row = conn.execute(
            "SELECT work_packet_json FROM steps WHERE scope_id=? AND step_id=?",
            (sid, step_i),
        ).fetchone()
        if row is None:
            return {}
        raw_val = row["work_packet_json"] if hasattr(row, "keys") else row[0]
        pkt = _b._parse_meta(raw_val)
        if not isinstance(pkt, dict):
            pkt = {}
        if patch_d:
            pkt.update(patch_d)
        conn.execute(
            "UPDATE steps SET work_packet_json=? WHERE scope_id=? AND step_id=?",
            (json.dumps(pkt, ensure_ascii=False), sid, step_i),
        )
        return pkt

    return _b._run_immediate(conn, _op)

def step_list(conn: sqlite3.Connection, scope_id: str, *, status: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM steps WHERE scope_id=?" + (" AND status=?" if status else "") + " ORDER BY step_id ASC"
    return [dict(r) for r in conn.execute(sql, [scope_id, status] if status else [scope_id]).fetchall()]


#: TOPO-07: a step the coordinator has parked. It is deliberately *not* terminal (so the scope
#: cannot close or digest past it) and it is invisible to readiness/claims until resumed. The
#: status it had when it was parked lives in ``work_packet_json["pause"]["from_status"]``, so a
#: pause -> insert prerequisite -> resume round trip restores the lane losslessly.
STEP_PAUSED = "paused"

#: Statuses a paused step may be restored to. Anything else (a corrupted packet) falls back to
#: ``pending`` — the safe restart point, never a silently ``done`` step.
_STEP_RESUMABLE_STATUSES = ("pending", "active", "waiting", "blocked")


def _step_pause_record(step: dict[str, Any] | None) -> dict[str, Any]:
    """The persisted pause record for a step row (``{}`` when it was never paused)."""
    pkt = _b._parse_meta((step or {}).get("work_packet_json"))
    raw = pkt.get("pause") if isinstance(pkt, dict) else None
    return raw if isinstance(raw, dict) else {}


def step_is_paused(step: dict[str, Any] | None) -> bool:
    """True when *step* is parked (status ``paused`` or an active pause record).

    Consulted by ``_runner/outer_loop.py`` before it auto-chains, retries or closes, by
    ``_bus.steps_dag.step_claim_ready``/``_bus.steps.step_ready`` (a paused step is never
    ready) and by the watchdog's stranded-step set, which only revives ``pending``/
    ``active``/``waiting`` lanes.
    """
    if not isinstance(step, dict):
        return False
    if str(step.get("status") or "").strip().lower() == STEP_PAUSED:
        return True
    return bool(_step_pause_record(step).get("active"))


def paused_step_ids(conn: sqlite3.Connection, scope_id: str) -> list[int]:
    """Step ids parked in *scope_id* (SQLite is the only source of truth for a pause)."""
    if not scope_id:
        return []
    rows = conn.execute(
        "SELECT step_id, status, work_packet_json FROM steps WHERE scope_id=? AND status=? ORDER BY step_id ASC",
        (scope_id, STEP_PAUSED),
    ).fetchall()
    return [int(r["step_id"]) for r in rows]


def _pause_step_tx(
    conn: sqlite3.Connection,
    scope_id: str,
    step: dict[str, Any],
    *,
    reason: str = "",
    actor_session: str = "",
    scope_wide: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    """Park one step inside an open transaction: record its prior status, release its claims.

    Shared by :func:`step_pause` and ``scope_ops.scope_pause`` so a scope-wide pause and a
    single ``hive_task(action='pause_step')`` persist the exact same record.
    """
    st = str(step.get("status") or "").strip().lower()
    sid_i = int(step.get("step_id") or 0)
    pause = _step_pause_record(step)
    if pause.get("active") or st == STEP_PAUSED:
        return {"ok": True, "already": True, "step_id": sid_i, "status": STEP_PAUSED, "from_status": str(pause.get("from_status") or "pending")}
    if st in ("done", "skipped"):
        return {"ok": False, "error": f"step #{sid_i} is already terminal ({st}); nothing to pause", "step_id": sid_i, "status": st}
    ts = float(now if now is not None else _b._now())
    pkt = _b._parse_meta(step.get("work_packet_json"))
    if not isinstance(pkt, dict):
        pkt = {}
    history = pkt.get("pause_history")
    hist = list(history) if isinstance(history, list) else []
    record = {
        "active": True,
        "from_status": st if st in _STEP_RESUMABLE_STATUSES else "pending",
        "paused_ts": ts,
        "paused_by": str(actor_session or "")[:128],
        "reason": str(reason or "").strip()[:900],
        "scope_wide": bool(scope_wide),
    }
    pkt["pause"] = record
    pkt["pause_history"] = (hist + [dict(record)])[-20:]
    conn.execute(
        "UPDATE steps SET status=?, work_packet_json=? WHERE scope_id=? AND step_id=?",
        (STEP_PAUSED, json.dumps(pkt, ensure_ascii=False), scope_id, sid_i),
    )
    # A parked lane must not keep the paths it was writing: the prerequisite the coordinator
    # inserts next (see ``step_reparent``) has to be able to claim them.
    rel_rows = conn.execute(
        "SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session=?",
        (scope_id, f"step:{sid_i}"),
    ).fetchall()
    if rel_rows:
        conn.execute("DELETE FROM claims WHERE scope_id=? AND holder_session=?", (scope_id, f"step:{sid_i}"))
        for rr in rel_rows:
            _b._log_claim_history(
                conn, scope_id, str(rr["item"]), holder_session=f"step:{sid_i}", action="release",
                actor_session=actor_session or "step_pause", lease_gen=int(rr["lease_gen"] or 1), ts=ts,
                expires_ts=float(rr["expires_ts"] or 0.0),
            )
    _sync_fn = getattr(_b, "_sync_member_roster_after_step_stop_tx", None)
    if callable(_sync_fn):
        _sync_fn(conn, scope_id, str(step.get("child_session") or ""), ts)
    return {
        "ok": True,
        "already": False,
        "step_id": sid_i,
        "status": STEP_PAUSED,
        "from_status": record["from_status"],
        "paused_ts": ts,
        "released_claims": len(rel_rows),
    }


def _resume_step_tx(
    conn: sqlite3.Connection,
    scope_id: str,
    step: dict[str, Any],
    *,
    actor_session: str = "",
    now: float | None = None,
) -> dict[str, Any]:
    """Restore one parked step to the status it had before it was paused (open transaction)."""
    sid_i = int(step.get("step_id") or 0)
    st = str(step.get("status") or "").strip().lower()
    pause = _step_pause_record(step)
    if st != STEP_PAUSED and not pause.get("active"):
        return {"ok": True, "already": True, "step_id": sid_i, "status": st, "resumed": False}
    restore = str(pause.get("from_status") or "pending").strip().lower()
    if restore not in _STEP_RESUMABLE_STATUSES:
        restore = "pending"
    if restore == "active" and not str(step.get("child_session") or "").strip():
        restore = "pending"
    cs = str(step.get("child_session") or "").strip()
    clear_retired_cs = False
    if restore == "active" and cs:
        m_chk = conn.execute(
            "SELECT state FROM roster WHERE scope_id=? AND child_session=? LIMIT 1",
            (scope_id, cs),
        ).fetchone()
        if m_chk is not None and str(m_chk["state"] or "").strip().lower() == _b.STATE_RETIRED:
            restore = "pending"
            clear_retired_cs = True
            cs = ""
    ts = float(now if now is not None else _b._now())
    pkt = _b._parse_meta(step.get("work_packet_json"))
    if not isinstance(pkt, dict):
        pkt = {}
    record = dict(pause) if pause else {"from_status": restore}
    record.update({"active": False, "resumed_ts": ts, "resumed_by": str(actor_session or "")[:128], "restored_status": restore})
    pkt["pause"] = record
    # ``ended_ts`` stays untouched: a resumed step that was active (or a retry) must not look
    # terminal, and a resumed pending step was never terminal in the first place.
    if clear_retired_cs:
        conn.execute(
            "UPDATE steps SET status=?, work_packet_json=?, ended_ts=NULL, child_session=NULL, subagent_id=NULL WHERE scope_id=? AND step_id=?",
            (restore, json.dumps(pkt, ensure_ascii=False), scope_id, sid_i),
        )
    else:
        conn.execute(
            "UPDATE steps SET status=?, work_packet_json=?, ended_ts=NULL WHERE scope_id=? AND step_id=?",
            (restore, json.dumps(pkt, ensure_ascii=False), scope_id, sid_i),
        )
    if cs and restore in ("active", "pending", "waiting"):
        # Re-arm the same persistent teammate instead of spawning a replacement: a pause is a
        # sequencing change, not a lost lane.
        conn.execute(
            "UPDATE roster SET state=?, pending_wake=1, stopped_ts=NULL, last_seen_ts=? WHERE scope_id=? AND child_session=? AND state!='retired'",
            (_b.STATE_WAITING, ts, scope_id, cs),
        )
    return {"ok": True, "already": False, "step_id": sid_i, "status": restore, "from_status": record.get("from_status"), "resumed": True, "child_session": cs}


def step_pause(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    *,
    reason: str = "",
    actor_session: str = "",
) -> dict[str, Any]:
    """Park one step in SQLite (``hive_task(action='pause_step')``, TOPO-07).

    The step keeps its row, its attempt and its ``child_session``; only its status changes
    (``paused``) plus a ``pause`` record in the work packet. Because paused is non-terminal, a
    scope cannot close or digest over it, and because it is not ``pending`` no claim or spawn
    path will pick it up. ``step_resume`` puts the exact prior status back.
    """
    if not scope_id or int(step_id or 0) <= 0:
        return {"ok": False, "error": "scope_id and valid step_id are required"}
    sid_i = int(step_id)

    def _op() -> dict[str, Any]:
        st = step_get(conn, scope_id, sid_i)
        if st is None:
            return {"ok": False, "error": f"step #{sid_i} not found in scope {scope_id!r}"}
        res = _pause_step_tx(conn, scope_id, st, reason=reason, actor_session=actor_session)
        if res.get("ok"):
            res["step"] = step_get(conn, scope_id, sid_i)
        return res

    res = _b._run_immediate(conn, _op)
    if res.get("ok") and not res.get("already"):
        scope = _b.scope_get(conn, scope_id) or {}
        _b._publish_scope_event(
            conn,
            "step.paused",
            root_swarm_id=str(scope.get("root_swarm_id") or scope_id),
            scope_id=scope_id,
            session_id=str(actor_session or ""),
            payload={"step_id": sid_i, "from_status": res.get("from_status"), "reason": str(reason or "")[:200]},
        )
    return res


def step_resume(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    *,
    reason: str = "",
    actor_session: str = "",
) -> dict[str, Any]:
    """Un-park a step and restore its prior status (``hive_task(action='resume_step')``, TOPO-07)."""
    if not scope_id or int(step_id or 0) <= 0:
        return {"ok": False, "error": "scope_id and valid step_id are required"}
    sid_i = int(step_id)

    def _op() -> dict[str, Any]:
        st = step_get(conn, scope_id, sid_i)
        if st is None:
            return {"ok": False, "error": f"step #{sid_i} not found in scope {scope_id!r}"}
        res = _resume_step_tx(conn, scope_id, st, actor_session=actor_session)
        if res.get("ok"):
            res["step"] = step_get(conn, scope_id, sid_i)
            if reason:
                res["reason"] = str(reason)[:400]
        return res

    res = _b._run_immediate(conn, _op)
    if res.get("ok") and res.get("resumed"):
        scope = _b.scope_get(conn, scope_id) or {}
        _b._publish_scope_event(
            conn,
            "step.resumed",
            root_swarm_id=str(scope.get("root_swarm_id") or scope_id),
            scope_id=scope_id,
            session_id=str(actor_session or ""),
            payload={"step_id": sid_i, "status": res.get("status")},
        )
    return res

def step_for_session(conn: sqlite3.Connection, scope_id: str, child_session: str) -> dict[str, Any] | None:
    m = _b.member_row(conn, scope_id, child_session)
    canon = m["child_session"] if m else child_session
    row = conn.execute(
        "SELECT * FROM steps WHERE scope_id=? AND child_session IN (?, ?) ORDER BY (status='active') DESC, (status='waiting') DESC, step_id DESC LIMIT 1",
        (scope_id, canon, child_session),
    ).fetchone()
    return dict(row) if row else None

def resolve_step_id_by_name(conn: sqlite3.Connection, scope_id: str, name: Any) -> int | None:
    """Resolve @name, step name, lane_key, or numeric step ID within scope_id to its active/latest step_id."""
    if not scope_id or name is None or isinstance(name, bool):
        return None
    if isinstance(name, int):
        row = step_get(conn, scope_id, int(name))
        return int(row["step_id"]) if row is not None else None
    clean = str(name).strip().lstrip("@").strip()
    if not clean:
        return None
    if clean.isdigit():
        by_id = step_get(conn, scope_id, int(clean))
        if by_id is not None:
            return int(by_id["step_id"])
    low = clean.lower()
    prio = (
        "ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'waiting' THEN 1 WHEN 'pending' THEN 2"
        " WHEN 'done' THEN 3 WHEN 'blocked' THEN 4 WHEN 'failed' THEN 5 ELSE 6 END, step_id DESC LIMIT 1"
    )
    row = conn.execute(
        f"SELECT step_id FROM steps WHERE scope_id=? AND (lower(trim(COALESCE(lane_key, '')))=? OR lower(trim(COALESCE(name, '')))=?) {prio}",
        (scope_id, low, low),
    ).fetchone()
    if row is not None:
        return int(row["step_id"])
    member = _b.resolve_member(conn, scope_id, clean)
    if member is not None:
        m_row = conn.execute(
            f"SELECT step_id FROM steps WHERE scope_id=? AND child_session=? {prio}",
            (scope_id, str(member["child_session"])),
        ).fetchone()
        if m_row is not None:
            return int(m_row["step_id"])
    return None

def find_existing_open_step_for_lane(conn: sqlite3.Connection, scope_id: str, member_name: str) -> dict[str, Any] | None:
    """Return any non-terminal ('pending', 'active', 'waiting') step owned by member_name in scope_id."""
    clean = str(member_name or "").strip().lstrip("@").strip().lower()
    if not scope_id or not clean:
        return None
    prio = "ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'waiting' THEN 1 ELSE 2 END, step_id DESC LIMIT 1"
    row = conn.execute(
        f"SELECT * FROM steps WHERE scope_id=? AND status IN ('pending', 'active', 'waiting')"
        f" AND (lower(trim(COALESCE(lane_key, '')))=? OR lower(trim(COALESCE(name, '')))=?) {prio}",
        (scope_id, clean, clean),
    ).fetchone()
    if row is not None:
        return dict(row)
    member = _b.resolve_member(conn, scope_id, clean)
    if member is not None and str(member.get("state") or "") != _b.STATE_RETIRED:
        cs = str(member.get("child_session") or "").strip()
        if cs:
            m_row = conn.execute(
                f"SELECT * FROM steps WHERE scope_id=? AND status IN ('pending', 'active', 'waiting') AND child_session=? {prio}",
                (scope_id, cs),
            ).fetchone()
            if m_row is not None:
                return dict(m_row)
    return None

def _eval_dep_expr(expr: Any, smap: dict[int, str]) -> bool:
    if isinstance(expr, bool):
        return bool(expr)
    if isinstance(expr, (int, str)):
        try:
            return smap.get(int(expr)) in ("done", "skipped")
        except (TypeError, ValueError):
            return False
    if isinstance(expr, list):
        return all(_eval_dep_expr(d, smap) for d in expr)
    if isinstance(expr, dict):
        if "all" in expr:
            items = expr["all"] if isinstance(expr["all"], list) else [expr["all"]]
            if not all(_eval_dep_expr(d, smap) for d in items):
                return False
        if "any" in expr:
            items = expr["any"] if isinstance(expr["any"], list) else [expr["any"]]
            if items and not any(_eval_dep_expr(d, smap) for d in items):
                return False
        if "quorum" in expr:
            q = expr["quorum"] if isinstance(expr["quorum"], dict) else {}
            try:
                req_k = max(0, int(q.get("k", 1)))
            except (TypeError, ValueError):
                req_k = 1
            of_items = q.get("of", [])
            if not isinstance(of_items, list):
                of_items = [of_items]
            if req_k > 0 and sum(1 for d in of_items if _eval_dep_expr(d, smap)) < req_k:
                return False
        if "on_fail" in expr:
            fail_items = expr["on_fail"] if isinstance(expr["on_fail"], list) else [expr["on_fail"]]
            if fail_items:
                hit_fail = False
                for d in fail_items:
                    try:
                        if smap.get(int(d)) in ("failed", "blocked"):
                            hit_fail = True
                            break
                    except (TypeError, ValueError):
                        continue
                if not hit_fail:
                    return False
        return True
    return False

def _deps_satisfied(row: sqlite3.Row | dict[str, Any], smap: dict[int, str]) -> bool:
    try:
        deps = json.loads(row["depends_on_json"] or "[]")
    except Exception:
        deps = []
    return _eval_dep_expr(deps, smap)

def step_siblings_in_race_group(conn: sqlite3.Connection, scope_id: str, race_group: str, *, exclude_step_id: int = 0) -> list[dict[str, Any]]:
    """Return all steps in scope_id sharing race_group (optionally excluding exclude_step_id)."""
    rg = (race_group or "").strip()
    if not scope_id or not rg:
        return []
    sql = "SELECT * FROM steps WHERE scope_id=? AND race_group=?"
    params: list[Any] = [scope_id, rg]
    if int(exclude_step_id or 0) > 0:
        sql += " AND step_id!=?"
        params.append(int(exclude_step_id))
    return [dict(r) for r in conn.execute(sql + " ORDER BY step_id ASC", params).fetchall()]

def step_ready(conn: sqlite3.Connection, scope_id: str) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM steps WHERE scope_id=? ORDER BY step_id ASC", (scope_id,)).fetchall()
    smap = _step_dep_status_map(rows)
    return [dict(r) for r in rows if r["status"] == "pending" and _deps_satisfied(r, smap)]

def step_claim_cas(conn: sqlite3.Connection, scope_id: str, child_session: str, role_name: str = "",
                   *, subagent_id: str | None = None, lane_key: str | None = None, step_id: int | None = None) -> dict[str, Any] | None:
    """Atomically claim a ready pending step under BEGIN IMMEDIATE."""
    if not child_session:
        raise ValueError("child_session is required")
    wanted, target_step = (role_name or "").strip().lower(), int(step_id) if (step_id is not None and int(step_id) > 0) else 0
    def _op() -> dict[str, Any] | None:
        rows = conn.execute("SELECT * FROM steps WHERE scope_id=? ORDER BY step_id ASC", (scope_id,)).fetchall()
        smap = _step_dep_status_map(rows)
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
                           (child_session, subagent_id, _b._now(), scope_id, int(chosen["step_id"])))
        return step_get(conn, scope_id, int(chosen["step_id"])) if cur.rowcount == 1 else None
    return _b._run_immediate(conn, _op)


def step_reserve_spawn_cas(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    *,
    placeholder_session: str = "",
) -> dict[str, Any]:
    """Atomically reserve a pending step (``pending -> spawning``) so retire cannot race spawn."""
    sid = str(scope_id or "").strip()
    st_id = int(step_id or 0)
    if not sid or st_id <= 0:
        return {"ok": False, "error_code": "invalid_param", "error": "scope_id and step_id (>0) are required"}
    holder = str(placeholder_session or f"spawning:{sid}:{st_id}").strip()[:128]

    def _op() -> dict[str, Any]:
        scope = _b.scope_get(conn, sid)
        if scope is None or str(scope.get("state") or "") != "open" or scope.get("closed_ts"):
            return {"ok": False, "error_code": "scope_closed", "error": f"scope {sid!r} is not open"}
        row = conn.execute(
            "SELECT step_id, status, child_session, escalation_json, work_packet_json FROM steps WHERE scope_id=? AND step_id=?",
            (sid, st_id),
        ).fetchone()
        if row is None:
            return {"ok": False, "error_code": "not_found", "error": f"step #{st_id} not found"}
        if step_is_cancelled(row):
            return {"ok": False, "error_code": "cancelled", "error": f"step #{st_id} is cancelled"}
        cur_st = str(row["status"] or "").strip().lower()
        cur_cs = str(row["child_session"] or "").strip()
        esc = _b._parse_meta(row["escalation_json"])
        if isinstance(esc, dict) and (esc.get("frozen") or esc.get("state") == "open"):
            return {"ok": False, "error_code": "frozen", "error": f"step #{st_id} has an open escalation or freeze"}
        if cur_st != "pending" or (cur_cs and cur_cs != holder):
            return {
                "ok": False,
                "error_code": "conflict",
                "error": f"step #{st_id} is not reservable (status={cur_st}, child_session={cur_cs!r})",
                "status": cur_st,
                "child_session": cur_cs,
            }
        cur = conn.execute(
            "UPDATE steps SET status='spawning', child_session=? "
            "WHERE scope_id=? AND step_id=? AND status='pending' AND (COALESCE(child_session, '')='' OR child_session=?)",
            (holder, sid, st_id, holder),
        )
        if cur.rowcount != 1:
            return {"ok": False, "error_code": "conflict", "error": f"step #{st_id} reservation lost CAS race"}
        return {"ok": True, "scope_id": sid, "step_id": st_id, "status": "spawning", "child_session": holder}

    return _b._run_immediate(conn, _op)


def step_release_spawn_cas(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    *,
    placeholder_session: str = "",
) -> dict[str, Any]:
    """Roll back an unfulfilled ``spawning`` reservation back to ``pending``."""
    sid = str(scope_id or "").strip()
    st_id = int(step_id or 0)
    holder = str(placeholder_session or f"spawning:{sid}:{st_id}").strip()[:128]
    if not sid or st_id <= 0:
        return {"ok": False, "error_code": "invalid_param", "error": "scope_id and step_id (>0) are required"}

    def _op() -> dict[str, Any]:
        cur = conn.execute(
            "UPDATE steps SET status='pending', child_session=NULL "
            "WHERE scope_id=? AND step_id=? AND status='spawning' AND child_session=?",
            (sid, st_id, holder),
        )
        if cur.rowcount != 1:
            return {"ok": False, "error_code": "conflict", "error": f"step #{st_id} is not held by {holder!r}"}
        return {"ok": True, "scope_id": sid, "step_id": st_id, "status": "pending", "child_session": ""}

    return _b._run_immediate(conn, _op)

def step_reassign_warm(
    conn: sqlite3.Connection,
    scope_id: str,
    member_name: str,
    brief: str = "",
    *,
    paths: list[str] | None = None,
    workstream: str = "",
    depends_on: list[int] | dict[str, Any] | None = None,
    created_by: str = "",
    role_profile: str = "",
    requires_verdict: bool | int | None = None,
    git_base_sha: str = "",
) -> dict[str, Any]:
    """Create a fresh active follow-up step for an existing finished/dormant teammate reusing its warm child_session."""
    raw_ref = str(member_name or "").strip()
    clean_ref = raw_ref.lstrip("@").strip()
    if not (scope_id and clean_ref):
        return {"ok": False, "error": "scope_id and member_name are required"}
    clean_paths = [str(p).strip() for p in (paths or []) if str(p).strip()]

    def _op() -> dict[str, Any]:
        scope = _b.scope_get(conn, scope_id)
        if scope is None or scope.get("state") != "open" or scope.get("closed_ts"):
            return {"ok": False, "error": f"scope {scope_id!r} is missing or closed"}
        m = _b.resolve_member(conn, scope_id, clean_ref) or _b.member_row(conn, scope_id, raw_ref)
        if m is None:
            return {"ok": False, "error": f"member {raw_ref!r} not found in scope {scope_id!r}"}
        if str(m.get("state") or "") == _b.STATE_RETIRED:
            return {"ok": False, "error": f"member {m.get('role_name') or raw_ref!r} is retired", "retired": True}
        cs = str(m.get("child_session") or "").strip()
        if not cs or cs.startswith("spawning:"):
            return {"ok": False, "error": f"member {m.get('role_name') or raw_ref!r} has no warm session"}
        lane_name = str(m.get("role_name") or clean_ref).strip()[:128]
        open_st = conn.execute(
            "SELECT step_id, status FROM steps WHERE scope_id=? AND status IN ('pending', 'active', 'waiting', 'paused')"
            " AND (child_session=? OR lower(trim(COALESCE(lane_key, '')))=lower(?) OR lower(trim(COALESCE(name, '')))=lower(?))"
            " ORDER BY step_id DESC LIMIT 1",
            (scope_id, cs, lane_name, lane_name),
        ).fetchone()
        if open_st is not None:
            return {
                "ok": False,
                "error": f"member @{lane_name} already has open step #{int(open_st['step_id'])} ({open_st['status']})",
                "step_id": int(open_st["step_id"]),
                "status": str(open_st["status"]),
            }
        wave_row = conn.execute(
            "SELECT COALESCE(MAX(wave_num), 0) AS mw FROM steps WHERE scope_id=?"
            " AND (child_session=? OR lower(trim(COALESCE(lane_key, '')))=lower(?) OR lower(trim(COALESCE(name, '')))=lower(?))",
            (scope_id, cs, lane_name, lane_name),
        ).fetchone()
        prev_wave = int(wave_row["mw"] or 0) if wave_row is not None else 0
        next_wave = max(1, prev_wave + 1)
        # NC-22: Carry forward edges_json and edge_loops from the most recent prior step on this lane
        prev_step_row = conn.execute(
            "SELECT edges_json, work_packet_json FROM steps WHERE scope_id=?"
            " AND (child_session=? OR lower(trim(COALESCE(lane_key, '')))=lower(?) OR lower(trim(COALESCE(name, '')))=lower(?))"
            " ORDER BY step_id DESC LIMIT 1",
            (scope_id, cs, lane_name, lane_name),
        ).fetchone()
        prev_edges_json = str(prev_step_row["edges_json"] or "[]") if prev_step_row is not None else "[]"
        prev_pkt = _b._parse_meta(prev_step_row["work_packet_json"]) if prev_step_row is not None else {}
        prev_edge_loops = prev_pkt.get("edge_loops") if isinstance(prev_pkt.get("edge_loops"), dict) else None

        eff_role = (role_profile or str(m.get("role_profile") or "coder")).strip().lower()
        prof = _b._policies.resolve_role_profile(eff_role)
        max_att = max(1, int(prof.max_attempts))
        next_attempt = 1
        try:
            cur_paths = json.loads(m.get("allowed_paths_json") or "[]")
            if not isinstance(cur_paths, list):
                cur_paths = []
        except Exception:
            cur_paths = []
        merged_paths = _b._merge_allowed_path_list(cur_paths, clean_paths) if clean_paths else [str(p) for p in cur_paths if str(p).strip()]
        pkt: dict[str, Any] = {
            "objective": (brief or "").strip(),
            "reassigned_from_wave": prev_wave,
        }
        if prev_edge_loops:
            pkt["edge_loops"] = dict(prev_edge_loops)
        if workstream:
            pkt["workstream"] = str(workstream).strip()[:128]
        if created_by:
            pkt["created_by"] = str(created_by).strip()[:128]
        if merged_paths:
            pkt["allowed_paths"] = merged_paths
        deps_json = json.dumps(_normalize_depends_on(depends_on), ensure_ascii=False)
        req_v = 1 if (requires_verdict if requires_verdict is not None else 0) else 0
        now = _b._now()
        cur = conn.execute(
            "INSERT INTO steps(scope_id, name, role_profile, kind, status, attempt, max_attempts, wave_num, depends_on_json,"
            " work_packet_json, edges_json, requires_verdict, evidence_cmd, git_base_sha, child_session, subagent_id, lane_key, race_group, started_ts)"
            " VALUES(?, ?, ?, 'lane', 'active', ?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?, '', ?)",
            (
                scope_id, lane_name, eff_role, next_attempt, max_att, next_wave, deps_json,
                json.dumps(pkt, ensure_ascii=False), prev_edges_json, req_v, (git_base_sha or "").strip(),
                cs, m.get("subagent_id"), lane_name, now,
            ),
        )
        new_step_id = int(cur.lastrowid or 0)
        # NC-19: Leave roster.state='waiting' so roster_try_wake performs the single atomic waiting -> active CAS!
        conn.execute(
            "UPDATE roster SET state=?, stopped_ts=NULL, pending_wake=0, last_seen_ts=?, owner_pid=?, boot_epoch_id=?, orphaned=0, allowed_paths_json=?"
            " WHERE scope_id=? AND child_session=? AND state!='retired'",
            (_b.STATE_WAITING, now, os.getpid(), _b.BOOT_EPOCH_ID, json.dumps(merged_paths, ensure_ascii=False), scope_id, cs),
        )
        updated_m = _b.member_row(conn, scope_id, cs)
        return {
            "ok": True,
            "reassigned": True,
            "scope_id": scope_id,
            "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
            "step_id": new_step_id,
            "attempt": next_attempt,
            "max_attempts": max_att,
            "wave_num": next_wave,
            "child_session": cs,
            "tip_session_id": str((updated_m or {}).get("tip_session_id") or cs),
            "member_name": lane_name,
            "role_name": lane_name,
            "role_profile": eff_role,
            "allowed_paths": merged_paths,
            "roster": updated_m,
        }

    res = _b._run_immediate(conn, _op)
    if res.get("ok") and res.get("roster") is not None:
        _b._partition_sync_member(conn, scope_id, res.get("roster"))
    return res

def step_mark_done(conn: sqlite3.Connection, scope_id: str, step_id: int, status: str = "done") -> dict[str, Any] | None:
    """Mark a non-coder step (e.g., verifier) terminal without creating a delta artifact."""
    st = (status or "done").strip().lower()
    if st not in ("done", "failed", "skipped"):
        raise ValueError(f"invalid terminal status {status!r}")
    def _op() -> dict[str, Any] | None:
        conn.execute("UPDATE steps SET status=?, ended_ts=? WHERE scope_id=? AND step_id=?", (st, _b._now(), scope_id, int(step_id)))
        return step_get(conn, scope_id, int(step_id))
    return _b._run_immediate(conn, _op)

def step_mark_failed_if_active(conn: sqlite3.Connection, scope_id: str, step_id: int, reason: str = "") -> bool:
    """Atomically flip an active step to 'failed' (e.g. premature exit without hive_submit)."""
    def _op() -> bool:
        step = step_get(conn, scope_id, step_id)
        if step is None or step.get("status") != "active":
            return False
        pkt = _b._parse_meta(step.get("work_packet_json"))
        if reason:
            pkt["last_failure"] = reason[:4000]
        return conn.execute("UPDATE steps SET status='failed', ended_ts=?, work_packet_json=? WHERE scope_id=? AND step_id=? AND status='active'",
                            (_b._now(), json.dumps(pkt, ensure_ascii=False), scope_id, int(step_id))).rowcount == 1
    return bool(_b._run_immediate(conn, _op))

def step_supersede_lane_failures(
    conn: sqlite3.Connection,
    scope_id: str,
    lane_key: str,
    new_step_id: int,
    *,
    child_session: str = "",
) -> int:
    """Mark prior failed/blocked steps on the same lane_key or child_session as superseded skipped."""
    lk = (lane_key or "").strip().lower()
    cs = (child_session or "").strip()
    nid = int(new_step_id or 0)
    if not scope_id or (not lk and not cs):
        return 0
    def _op() -> int:
        sess_ids: set[str] = set()
        if cs:
            m = _b.member_row(conn, scope_id, cs)
            sess_ids.add(cs)
            if m is not None:
                sess_ids.add(str(m["child_session"]))
                if m.get("tip_session_id"):
                    sess_ids.add(str(m["tip_session_id"]))
        rows = conn.execute(
            "SELECT step_id, status, name, role_profile, lane_key, child_session, work_packet_json, escalation_json"
            " FROM steps WHERE scope_id=? AND step_id!=? AND status IN ('failed', 'blocked', 'waiting')",
            (scope_id, nid),
        ).fetchall()
        now, count = _b._now(), 0
        for r in rows:
            if _b._policies.is_coordinator_role(str(r["role_profile"] or "")):
                continue
            row_lk = str(r["lane_key"] or "").strip().lower()
            row_name = str(r["name"] or "").strip().lower()
            row_cs = str(r["child_session"] or "").strip()
            match_lane = bool(lk and (row_lk == lk or row_name == lk))
            match_sess = bool(sess_ids and row_cs in sess_ids)
            if not (match_lane or match_sess):
                continue
            esc_raw = r["escalation_json"]
            esc = _b._parse_meta(esc_raw) if esc_raw else {}
            if str(r["status"] or "") == "waiting":
                is_frozen = bool(esc.get("frozen") or (esc.get("state") == "open" and "frozen after " in str(esc.get("question") or "").lower()))
                if not is_frozen:
                    continue
            pkt = _b._parse_meta(r["work_packet_json"])
            pkt["superseded_by"] = nid
            pkt["superseded_ts"] = now
            if esc and esc.get("state") == "open":
                esc.update({"state": "resolved", "resolved_by": "superseded", "resolved_ts": now, "updated_ts": now})
                esc_raw = json.dumps(esc, ensure_ascii=False)
                smid = int(esc.get("msg_id") or 0)
                if smid > 0:
                    conn.execute(
                        "UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN 'superseded' ELSE resolved_by END"
                        " WHERE scope_id=? AND id=? AND kind='need_decision' AND resolved_ts IS NULL AND COALESCE(lower(audience), '')!='human'",
                        (now, scope_id, smid),
                    )
            conn.execute(
                "UPDATE steps SET status='skipped', ended_ts=COALESCE(ended_ts, ?), work_packet_json=?, escalation_json=?"
                " WHERE scope_id=? AND step_id=?",
                (now, json.dumps(pkt, ensure_ascii=False), esc_raw, scope_id, int(r["step_id"])),
            )
            count += 1
        return count
    return int(_b._run_immediate(conn, _op))

def step_reactivate_blocked_for_member(conn: sqlite3.Connection, scope_id: str, session_id: str) -> int:
    """Reactivate blocked/waiting steps owned by session_id when an authority wakes or unblocks them."""
    if not (scope_id and session_id):
        return 0
    def _op() -> int:
        scope = _b.scope_get(conn, scope_id)
        if scope is None or str(scope.get("state") or "").strip().lower() != "open" or scope.get("closed_ts"):
            return 0
        lp = _b._parse_meta(scope.get("loop_spec_json"))
        if isinstance(lp, dict) and lp.get("user_stopped"):
            return 0
        m = _b.member_row(conn, scope_id, session_id)
        ids = tuple(dict.fromkeys(x for x in (session_id, str(m["child_session"]) if m else "", str(m.get("tip_session_id") or "") if m else "") if x))
        if not ids:
            return 0
        ph = ",".join("?" * len(ids))
        rows = conn.execute(
            f"SELECT step_id, escalation_json FROM steps WHERE scope_id=? AND status IN ('blocked', 'waiting') AND child_session IN ({ph})",
            (scope_id, *ids),
        ).fetchall()
        now, count = _b._now(), 0
        for r in rows:
            esc_raw = r["escalation_json"]
            if esc_raw:
                esc = _b._parse_meta(esc_raw)
                if esc.get("state") == "open" and str(esc.get("audience") or "").lower() == "human":
                    continue
                if esc.get("state") == "open":
                    esc.update({"state": "resolved", "resolved_by": "reactivated", "resolved_ts": now, "updated_ts": now})
                    esc_raw = json.dumps(esc, ensure_ascii=False)
            cur = conn.execute(
                "UPDATE steps SET status='active', ended_ts=NULL, escalation_json=? WHERE scope_id=? AND step_id=? AND status IN ('blocked', 'waiting')",
                (esc_raw, scope_id, int(r["step_id"])),
            )
            count += int(cur.rowcount or 0)
        _b._resolve_non_human_escalations_tx(conn, scope_id, target_sessions=ids, by_session="reactivated", now=now, unwait=True)
        return count
    return int(_b._run_immediate(conn, _op))

def step_clear_assignee(conn: sqlite3.Connection, scope_id: str, step_id: int) -> bool:
    """Atomically clear assigned child_session and subagent_id before clean respawn/retry."""
    if not (scope_id and int(step_id or 0) > 0):
        return False
    return bool(_b._run_immediate(conn, lambda: conn.execute(
        "UPDATE steps SET child_session=NULL, subagent_id=NULL WHERE scope_id=? AND step_id=?",
        (scope_id, int(step_id)),
    ).rowcount == 1))

def step_submit(conn: sqlite3.Connection, scope_id: str, step_id: int, producer_session: str, status: str = "done",
                summary: str = "", files_changed: list[str] | None = None, evidence_refs: list[str] | None = None,
                git_tree_sha: str = "", *, attempt_override: int | None = None, escalation_reason: str = "",
                enforce_evidence_gate: bool = False) -> dict[str, Any]:
    def _op() -> dict[str, Any]:
        scope_chk = _b.scope_get(conn, scope_id)
        if scope_chk is None or str(scope_chk.get("state") or "").strip().lower() != "open" or scope_chk.get("closed_ts"):
            return {
                "ok": False,
                "scope_id": scope_id,
                "step_id": int(step_id),
                "error_code": "scope_not_open",
                "error": f"scope {scope_id!r} is closed or cancelled; cannot submit step #{step_id}",
            }
        step = step_get(conn, scope_id, step_id)
        if step is None:
            raise ValueError(f"no step {step_id} in scope {scope_id!r}")
        if step_is_paused(step):
            # TOPO-07: a parked lane must be resumed first, or its delta would land under a
            # sequencing the coordinator explicitly postponed.
            raise ValueError(
                f"step #{step_id} is paused; call hive_task(action='resume_step', task='#{step_id}') before submitting"
            )
        raw = (status or "done").strip().lower()
        is_needs_info = raw in ("needs_info", "need_info", "needs-info")
        norm = "waiting" if is_needs_info else ("done" if raw in _b.DONE_STATUSES else ("failed" if raw in _b.FAILED_STATUSES else (raw if raw in ("waiting", "blocked", "skipped") else "")))
        if not norm:
            raise ValueError(f"invalid submit status {status!r}")
        m = _b.member_row(conn, scope_id, producer_session) if producer_session else None
        canon = str(m["child_session"]) if m else producer_session
        step_att = max(1, int(step["attempt"] or 1))
        max_att = max(step_att, int(step["max_attempts"] or _b._policies.DEFAULT_MAX_ATTEMPTS))
        step_owner = str(step.get("child_session") or "")
        is_owner_followup = bool(step_owner and canon in (step_owner, producer_session) and step.get("status") == "done")
        if (
            attempt_override is not None
            and norm not in ("blocked",)
            and not is_needs_info
            and int(attempt_override) > step_att
            and (is_owner_followup or step.get("status") in ("active", "waiting"))
        ):
            attempt = min(max_att, int(attempt_override))
        else:
            attempt = step_att
        if enforce_evidence_gate and norm == "done":
            # Atomic pre-commit gate evaluation (V5): reject failing VER-03 / evidence gates
            # BEFORE writing any delta artifact, updating steps.status='done', or posting messages.
            pre_gate = _b.gate_eval(
                conn,
                scope_id,
                int(step_id),
                expected_tree_sha_override=(git_tree_sha or "").strip() if git_tree_sha else None,
                attempt_override=attempt,
                status_override=norm,
            )
            if (
                isinstance(pre_gate, dict)
                and pre_gate.get("evidence_ok") is False
                and pre_gate.get("evidence_declared", True)
            ):
                runner_miss = bool(pre_gate.get("runner_evidence_required"))
                return {
                    "ok": False,
                    "scope_id": scope_id,
                    "step_id": int(step_id),
                    "attempt": attempt,
                    "status": str(step.get("status") or ""),
                    "error": str(pre_gate.get("reason") or "missing valid exit=0 evidence"),
                    "error_code": "evidence_not_verification" if runner_miss else "evidence_gate_failed",
                    "runner_evidence_required": runner_miss,
                    "gate": pre_gate,
                }
        is_briefer = str(step.get("role_profile") or "").lower() in ("briefer", "librarian", "researcher") and norm == "done"
        art = _b.artifact_add(conn, scope_id, canon, f"brief:{step.get('name') or step_id}" if is_briefer else "submit",
                           type_value="context_pack" if is_briefer else "delta", body=(summary or "")[:_b.MAX_ARTIFACT_BODY],
                           meta={"status": norm, "files_changed": list(files_changed or []), "evidence_refs": list(evidence_refs or [])},
                           step_id=int(step_id), attempt=attempt, git_tree_sha=git_tree_sha or "")
        final_status = "waiting" if (norm == "done" and int(step["requires_verdict"] or 0) and not _b._has_valid_verdict(conn, scope_id, step, attempt)) else norm
        now = _b._now()
        if final_status in ("done", "failed", "blocked", "skipped"):
            conn.execute("UPDATE steps SET status=?, attempt=?, ended_ts=? WHERE scope_id=? AND step_id=?", (final_status, attempt, now, scope_id, int(step_id)))
        else:
            conn.execute("UPDATE steps SET status=?, attempt=? WHERE scope_id=? AND step_id=?", (final_status, attempt, scope_id, int(step_id)))
        if norm in ("done", "skipped"):
            sess_ids = tuple(dict.fromkeys(x for x in (canon, producer_session, str(m.get("tip_session_id") or "") if m else "") if x))
            _b._resolve_non_human_escalations_tx(conn, scope_id, step_id=int(step_id), target_sessions=sess_ids, by_session="submitted", now=now, unwait=False)
        msg_id, bseq = 0, 0
        esc_reason = (escalation_reason or "").strip()
        esc_res: dict[str, Any] | None = None
        if is_needs_info or (norm in ("waiting", "blocked") and esc_reason):
            q_txt = esc_reason or (summary or "").strip() or f"Step #{step_id} needs clarification"
            esc_res = _b.escalation_open(
                conn,
                scope_id,
                step_id=int(step_id),
                asked_by=canon or producer_session,
                question=q_txt,
                tried=(summary or "").strip()[:1000],
            )
            msg_id = int(esc_res.get("message_id") or 0)
            bseq = int(esc_res.get("board_seq") or 0)
        elif summary.strip():
            try:
                mref = _b.post_msg(conn, scope_id, canon, step.get("name") or _b._resolve_sender_name(conn, scope_id, canon, member=m), "info",
                                f"step #{step_id} ({final_status}): {summary.strip()}"[:_b.MAX_BODY], to_session=None, parse_mentions=False)
                msg_id, bseq = int(mref), mref.board_seq
            except Exception:
                pass
        scope = _b.scope_get(conn, scope_id)
        out: dict[str, Any] = {"ok": True, "scope_id": scope_id, "root_swarm_id": str(scope.get("root_swarm_id") or scope_id) if scope else scope_id,
                               "step_id": int(step_id), "attempt": attempt,
                               "status": final_status, "artifact_id": int(art["id"]), "gate": _b.gate_eval(conn, scope_id, int(step_id))}
        if esc_res is not None:
            out["escalation"] = esc_res
            out["escalation_open"] = True
        if msg_id:
            out.update({"message_id": msg_id, "board_seq": bseq})
        return out
    res = _b._run_immediate(conn, _op)
    if not res.get("ok", True):
        return res
    _b._publish_scope_event(
        conn,
        "step.submitted",
        root_swarm_id=str(res.get("root_swarm_id") or scope_id),
        scope_id=scope_id,
        session_id=producer_session or "",
        payload={"step_id": int(step_id), "status": res.get("status"), "attempt": res.get("attempt")},
    )
    return res

def _has_coordinator_ancestor(conn: sqlite3.Connection, scope_id: str, scope: dict[str, Any]) -> bool:
    walk_pid = scope.get("parent_scope_id")
    seen_p: set[str] = {scope_id}
    while walk_pid and str(walk_pid) not in seen_p:
        seen_p.add(str(walk_pid))
        psc = _b.scope_get(conn, str(walk_pid))
        if psc is None:
            break
        if int(psc.get("depth") or 0) > 0:
            return True
        if conn.execute(
            "SELECT 1 FROM roster WHERE scope_id=? AND state!='retired' AND lower(role_profile) IN ('coordinator','lead') LIMIT 1",
            (str(walk_pid),),
        ).fetchone() is not None:
            return True
        walk_pid = psc.get("parent_scope_id")
    return False

def _frozen_step_belongs_to_coordinator(conn: sqlite3.Connection, scope_id: str, child_session: str) -> bool:
    """True when the frozen step is the lead/coordinator's own work (its ask goes to the Primary)."""
    sid = str(child_session or "").strip()
    if not sid:
        return False
    row = conn.execute(
        "SELECT role_profile FROM roster WHERE scope_id=? AND child_session=? AND state!='retired' LIMIT 1",
        (scope_id, sid),
    ).fetchone()
    if row is None:
        return False
    return str(row["role_profile"] or "").strip().lower() in ("coordinator", "lead")


def _live_scope_coordinator(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    exclude: tuple[str, ...] = (),
    owners: tuple[str, ...] = (),
) -> tuple[str, str]:
    """Return ``(session, audience)`` of a live lead/coordinator in ``scope_id``, else ``("", "")``.

    A root scope has no ``parent_scope_id``, so the parent lookup in the freeze path finds
    nobody even though P5 keeps ``@coordinator`` and its workers *in the root scope*. Routing
    such a freeze to the Primary strands it (Primary is asleep and cannot be woken into a
    worker's decision); the coordinator present in the scope is the rank-2 authority that can
    answer, so it must receive the ask.
    """
    if not scope_id:
        return "", ""
    excl = {str(x).strip() for x in exclude if str(x or "").strip()}
    own = {str(x).strip() for x in owners if str(x or "").strip()}
    rows = conn.execute(
        "SELECT child_session, role_profile, state FROM roster "
        "WHERE scope_id=? AND state NOT IN ('retired','dormant') "
        "AND lower(COALESCE(role_profile,'')) IN ('coordinator','lead') "
        "ORDER BY (state IN ('active','waiting')) DESC, "
        "CASE lower(COALESCE(role_profile,'')) WHEN 'coordinator' THEN 0 ELSE 1 END, "
        "started_ts DESC, rowid DESC LIMIT 8",
        (scope_id,),
    ).fetchall()
    for row in rows:
        sid = str(row["child_session"] or "").strip()
        if not sid or sid in excl or sid in own:
            continue
        prof = str(row["role_profile"] or "").strip().lower()
        return sid, ("coordinator" if prof == "coordinator" else "lead")
    return "", ""


def step_retry_or_freeze(conn: sqlite3.Connection, scope_id: str, step_id: int, reason: str = "") -> dict[str, Any]:
    """Retry if attempt < max_attempts; otherwise 2-Fail Freeze (waiting + internal escalation)."""
    scope = _b.scope_get(conn, scope_id)
    if scope is None:
        raise ValueError(f"no such scope {scope_id!r}")
    def _op() -> dict[str, Any]:
        scope_chk = _b.scope_get(conn, scope_id)
        if scope_chk is None or str(scope_chk.get("state") or "").strip().lower() != "open" or scope_chk.get("closed_ts"):
            return {
                "ok": False,
                "scope_id": scope_id,
                "step_id": int(step_id),
                "error_code": "scope_not_open",
                "error": f"scope {scope_id!r} is closed or cancelled; cannot submit step #{step_id}",
            }
        step = step_get(conn, scope_id, step_id)
        if step is None:
            raise ValueError(f"no step {step_id} in scope {scope_id!r}")
        attempt, max_att = int(step["attempt"] or 1), int(step["max_attempts"] or 2)
        st_cur = str(step.get("status") or "").strip().lower()
        if st_cur in ("blocked", "waiting", "paused", "skipped", "cancelled", "canceled"):
            return {"ok": True, "action": "hold", "scope_id": scope_id, "step_id": int(step_id), "attempt": attempt, "max_attempts": max_att, "status": st_cur or "waiting", "reason": reason}
        if str(scope.get("state") or "").strip().lower() != "open" or scope.get("closed_ts"):
            return {"ok": True, "action": "hold", "scope_id": scope_id, "step_id": int(step_id), "attempt": attempt, "max_attempts": max_att, "status": st_cur, "reason": "scope_not_open"}
        if attempt < max_att:
            nxt = attempt + 1
            pkt = _b._parse_meta(step["work_packet_json"])
            if reason:
                pkt["last_failure"] = reason[:4000]
            conn.execute("UPDATE steps SET status='pending', attempt=?, child_session=NULL, subagent_id=NULL, started_ts=NULL, ended_ts=NULL, work_packet_json=? WHERE scope_id=? AND step_id=?",
                         (nxt, json.dumps(pkt, ensure_ascii=False), scope_id, int(step_id)))
            return {"ok": True, "action": "retry", "scope_id": scope_id, "step_id": int(step_id), "attempt": nxt, "max_attempts": max_att, "status": "pending", "reason": reason}
        root = _b.scope_get(conn, str(scope["root_swarm_id"])) or scope
        root_owner = str(root.get("owner_session") or "")
        holder = scope.get("owner_session") or _b.OWNER
        if scope.get("parent_scope_id"):
            parent = _b.scope_get(conn, str(scope["parent_scope_id"]))
            if parent and parent.get("owner_session"):
                holder = str(parent["owner_session"])
        has_coord_anc = _has_coordinator_ancestor(conn, scope_id, scope)
        depth = int(scope.get("depth") or 0)
        frozen_by = str(step.get("child_session") or "")
        if scope.get("parent_scope_id") or (depth >= 2 and (has_coord_anc or (holder and holder not in (_b.OWNER, root_owner)))):
            aud = "coordinator"
        elif holder not in (_b.OWNER, root_owner):
            # A scope-owner coordinator/lead already holds the ask; nothing to reroute.
            aud = "coordinator"
        elif _frozen_step_belongs_to_coordinator(conn, scope_id, frozen_by):
            # The coordinator's own step froze: one rung up is the Primary.
            aud = "primary"
        else:
            coord_sid, coord_aud = _live_scope_coordinator(
                conn,
                scope_id,
                exclude=(frozen_by,),
                owners=(root_owner, str(scope.get("owner_session") or "")),
            )
            if coord_sid:
                # Root-scope P5 shape: @coordinator and its workers share the root, so the
                # freeze belongs to the live coordinator (rank 2). The Primary only receives
                # it when the frozen step *is* the coordinator or no coordinator is left.
                holder, aud = coord_sid, (coord_aud or "coordinator")
            else:
                aud = "primary"
        aud_level = {"lead": 1, "coordinator": 2, "primary": 3, "human": int(getattr(_b, "HUMAN_LEVEL", 4))}.get(aud, 0)
        now = _b._now()
        msg_id, bseq = 0, 0
        try:
            mref = _b.post_msg(
                conn,
                scope_id,
                scope.get("owner_session") or "system",
                "loop-driver",
                "need_decision",
                f"Step #{step_id} frozen ({attempt}/{max_att}): {reason}"[:_b.MAX_BODY],
                to_session=holder if holder != _b.OWNER else None,
                audience=aud,
            )
            msg_id, bseq = int(mref), mref.board_seq
        except Exception as exc:
            _log.debug("step_retry_or_freeze post_msg skipped: %s", exc)
        esc: dict[str, Any] = {
            "state": "open", "frozen": True, "holder": holder, "audience": aud, "level": aud_level,
            "asked_by": step.get("child_session") or scope.get("owner_session") or "",
            "question": f"Step {step.get('name') or step_id} frozen after {attempt}/{max_att} attempts: {reason}"[:4000],
            "tried": reason[:4000], "created_ts": now, "updated_ts": now,
        }
        if msg_id > 0:
            esc.update({"msg_id": msg_id, "board_seq": bseq})
        conn.execute(
            "UPDATE steps SET status='waiting', ended_ts=NULL, escalation_json=? WHERE scope_id=? AND step_id=?",
            (json.dumps(esc, ensure_ascii=False), scope_id, int(step_id)),
        )
        out = {"ok": True, "action": "freeze", "scope_id": scope_id, "step_id": int(step_id), "attempt": attempt, "max_attempts": max_att, "status": "waiting", "holder": holder, "audience": aud, "level": aud_level, "reason": reason, "escalated": True}
        if msg_id > 0:
            out.update({"message_id": msg_id, "board_seq": bseq})
        return out
    return _b._run_immediate(conn, _op)


STEP_CONTROL_OPS = ("skip", "cancel", "reset_attempts", "unblock", "reset", "retry", "pause", "resume", "dispatch")
_STEP_CONTROL_OP_ALIASES: dict[str, str] = {
    "requeue": "reset",
    "unfreeze": "unblock",
}


def step_control(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    op: str,
    *,
    reason: str = "",
    note: str = "",
    actor: str = "owner",
) -> dict[str, Any]:
    """Canonical single-SSOT step control mutation (used by both ``_tools/scope.py`` and ``dashboard/routes_write.py``).

    Strictly ``WHERE scope_id = ? AND step_id = ?`` inside ``_run_immediate``.
    Canonical semantics for all 8 ops (plus aliases ``requeue`` -> ``reset``, ``unfreeze`` -> ``unblock``):
    - ``pause``: ``status='paused'``, records ``pkt['pause']`` (preserving ``prev_status``).
    - ``resume``: clears ``pkt['pause']``, restores ``prev_status`` if ``'active'`` else ``'pending'``.
    - ``skip``: ``status='skipped'``, sets ``ended_ts``, resolves open escalation and releases step claims.
    - ``cancel``: ``status='cancelled'``, sets ``ended_ts``, stamps ``pkt['cancelled']=True``, resolves open escalation.
    - ``unblock`` / ``unfreeze``: clears ``escalation_json``, resolves linked need_decision, sets ``status='pending'``, ``ended_ts=NULL``.
    - ``reset`` / ``requeue``: clears ``escalation_json``, resolves linked need_decision, releases step claims, sets ``status='pending'``, ``attempt=0``, clears owner/timestamps.
    - ``retry``: clears ``escalation_json``, increments ``attempt``, sets ``status='pending'``, ``ended_ts=NULL``.
    - ``reset_attempts``: sets ``attempt=0``, clears ``escalation_json.frozen`` / stale freeze markers, and resolves linked need_decision messages.
    - ``dispatch``: prepares an eligible step for immediate dispatch (clears stale freeze/spawn error markers, sets ``status='pending'``, ``ended_ts=NULL``) and flags ``dispatch_requested=True``.
    """
    sid = str(scope_id or "").strip()
    st_id = int(step_id or 0)
    op_raw = str(op or "").strip().lower()
    op_low = _STEP_CONTROL_OP_ALIASES.get(op_raw, op_raw)
    if not sid or st_id <= 0 or op_low not in STEP_CONTROL_OPS:
        return {
            "ok": False,
            "error_code": "invalid_param",
            "error": f"scope_id, step_id (>0), and op ({'|'.join(STEP_CONTROL_OPS)}|requeue|unfreeze) are required",
        }
    eff_reason = str(reason or note or f"{actor} step_control:{op_low}").strip()[:500]
    eff_actor = str(actor or "owner").strip()[:128] or "owner"
    now = _b._now()

    def _op() -> dict[str, Any]:
        row = conn.execute(
            "SELECT * FROM steps WHERE scope_id = ? AND step_id = ?",
            (sid, st_id),
        ).fetchone()
        if row is None:
            return {
                "ok": False,
                "error_code": "not_found",
                "error": f"step #{st_id} not found in scope {sid!r}",
            }
        st = dict(row)
        cur_status = str(st.get("status") or "pending").strip().lower()
        cur_att = max(0, int(st.get("attempt") or 0))
        pkt = _b._parse_meta(st.get("work_packet_json"))
        if not isinstance(pkt, dict):
            pkt = {}
        esc_raw = st.get("escalation_json")

        def _resolve_linked_esc_msg(raw_val: Any) -> None:
            if not raw_val:
                return
            esc = _b._parse_meta(raw_val)
            if isinstance(esc, dict) and esc.get("state") == "open":
                smid = int(esc.get("msg_id") or 0)
                if smid > 0:
                    conn.execute(
                        "UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?),"
                        " resolved_by=CASE WHEN resolved_by='' THEN ? ELSE resolved_by END"
                        " WHERE scope_id=? AND id=? AND kind='need_decision' AND resolved_ts IS NULL"
                        " AND COALESCE(lower(audience), '')!='human'",
                        (now, f"step_control:{op_low}", sid, smid),
                    )

        def _clear_esc_if_open(raw_val: Any) -> str:
            if not raw_val:
                return ""
            esc = _b._parse_meta(raw_val)
            if isinstance(esc, dict) and esc.get("state") == "open":
                _resolve_linked_esc_msg(raw_val)
                esc.update({"state": "resolved", "resolved_by": f"step_control:{op_low}", "resolved_ts": now, "updated_ts": now})
                return json.dumps(esc, ensure_ascii=False)
            return str(raw_val or "")

        def _release_step_claims() -> None:
            step_holder = f"step:{st_id}"
            rel_rows = conn.execute(
                "SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session=?",
                (sid, step_holder),
            ).fetchall()
            if rel_rows:
                conn.execute("DELETE FROM claims WHERE scope_id=? AND holder_session=?", (sid, step_holder))
                for rr in rel_rows:
                    _b._log_claim_history(
                        conn,
                        sid,
                        str(rr["item"]),
                        holder_session=step_holder,
                        action="release",
                        actor_session=f"step_control:{op_low}",
                        lease_gen=int(rr["lease_gen"] or 1),
                        ts=now,
                        expires_ts=float(rr["expires_ts"] or 0.0),
                    )

        if op_low == "skip":
            new_esc = _clear_esc_if_open(esc_raw)
            _release_step_claims()
            if eff_reason:
                pkt["skip_reason"] = eff_reason
            conn.execute(
                "UPDATE steps SET status = 'skipped', ended_ts = COALESCE(ended_ts, ?),"
                " work_packet_json = ?, escalation_json = ? WHERE scope_id = ? AND step_id = ?",
                (now, json.dumps(pkt, ensure_ascii=False), new_esc, sid, st_id),
            )
        elif op_low == "cancel":
            pkt["cancelled"] = True
            pkt["cancel_reason"] = eff_reason
            new_esc = _clear_esc_if_open(esc_raw)
            _release_step_claims()
            conn.execute(
                "UPDATE steps SET status = 'cancelled', ended_ts = COALESCE(ended_ts, ?),"
                " work_packet_json = ?, escalation_json = ? WHERE scope_id = ? AND step_id = ?",
                (now, json.dumps(pkt, ensure_ascii=False), new_esc, sid, st_id),
            )
        elif op_low == "pause":
            prev_st = cur_status if cur_status != "paused" else str((pkt.get("pause") or {}).get("prev_status") or "pending")
            pkt["pause"] = {
                "prev_status": prev_st,
                "reason": eff_reason,
                "actor": eff_actor,
                "paused_ts": now,
                "scope_wide": False,
            }
            _release_step_claims()
            conn.execute(
                "UPDATE steps SET status = 'paused', work_packet_json = ? WHERE scope_id = ? AND step_id = ?",
                (json.dumps(pkt, ensure_ascii=False), sid, st_id),
            )
        elif op_low == "resume":
            pause_rec = pkt.pop("pause", None)
            prev_st = str((pause_rec or {}).get("prev_status") or "").strip().lower() if isinstance(pause_rec, dict) else ""
            target_st = "active" if prev_st == "active" else "pending"
            conn.execute(
                "UPDATE steps SET status = ?, ended_ts = NULL, work_packet_json = ? WHERE scope_id = ? AND step_id = ?",
                (target_st, json.dumps(pkt, ensure_ascii=False), sid, st_id),
            )
        elif op_low == "unblock":
            _resolve_linked_esc_msg(esc_raw)
            conn.execute(
                "UPDATE steps SET status = 'pending', ended_ts = NULL, escalation_json = '' WHERE scope_id = ? AND step_id = ?",
                (sid, st_id),
            )
        elif op_low == "reset":
            _resolve_linked_esc_msg(esc_raw)
            _release_step_claims()
            pkt.pop("cancelled", None)
            pkt.pop("cancel_reason", None)
            pkt.pop("pause", None)
            conn.execute(
                "UPDATE steps SET status = 'pending', attempt = 0, child_session = NULL, subagent_id = NULL,"
                " started_ts = NULL, ended_ts = NULL, escalation_json = '', work_packet_json = ?"
                " WHERE scope_id = ? AND step_id = ?",
                (json.dumps(pkt, ensure_ascii=False), sid, st_id),
            )
        elif op_low == "retry":
            _resolve_linked_esc_msg(esc_raw)
            next_att = cur_att + 1
            conn.execute(
                "UPDATE steps SET status = 'pending', attempt = ?, ended_ts = NULL, escalation_json = ''"
                " WHERE scope_id = ? AND step_id = ?",
                (next_att, sid, st_id),
            )
        elif op_low == "reset_attempts":
            _resolve_linked_esc_msg(esc_raw)
            new_esc = str(esc_raw or "")
            if esc_raw:
                esc_obj = _b._parse_meta(esc_raw)
                if isinstance(esc_obj, dict) and (
                    esc_obj.get("frozen")
                    or esc_obj.get("freeze_reason")
                    or esc_obj.get("state") == "open"
                ):
                    esc_obj.pop("frozen", None)
                    esc_obj.pop("freeze_reason", None)
                    esc_obj.update({
                        "state": "resolved",
                        "resolved_by": "step_control:reset_attempts",
                        "resolved_ts": now,
                        "updated_ts": now,
                    })
                    new_esc = json.dumps(esc_obj, ensure_ascii=False)
            pkt.pop("frozen", None)
            pkt.pop("freeze_reason", None)
            pkt.pop("last_spawn_error", None)
            conn.execute(
                "UPDATE steps SET attempt = 0, escalation_json = ?, work_packet_json = ? WHERE scope_id = ? AND step_id = ?",
                (new_esc, json.dumps(pkt, ensure_ascii=False), sid, st_id),
            )
        elif op_low == "dispatch":
            if cur_status not in ("pending", "paused", "blocked", "failed", "waiting"):
                return {
                    "ok": False,
                    "error_code": "invalid_state",
                    "error": f"step #{st_id} in state {cur_status!r} cannot be dispatched",
                    "status": cur_status,
                }
            _resolve_linked_esc_msg(esc_raw)
            new_esc = ""
            if esc_raw:
                esc_obj = _b._parse_meta(esc_raw)
                if isinstance(esc_obj, dict):
                    esc_obj.pop("frozen", None)
                    esc_obj.pop("freeze_reason", None)
                    esc_obj.update({
                        "state": "resolved",
                        "resolved_by": "step_control:dispatch",
                        "resolved_ts": now,
                        "updated_ts": now,
                    })
                    new_esc = json.dumps(esc_obj, ensure_ascii=False)
            pkt.pop("pause", None)
            pkt.pop("frozen", None)
            pkt.pop("freeze_reason", None)
            pkt.pop("last_spawn_error", None)
            pkt.pop("last_spawn_error_ts", None)
            cur_cs = str(st.get("child_session") or "").strip()
            clear_cs = (cur_status in ("failed", "blocked") or cur_cs.startswith(("spawning:", "pending-")))
            if clear_cs:
                conn.execute(
                    "UPDATE steps SET status = 'pending', child_session = NULL, ended_ts = NULL,"
                    " escalation_json = ?, work_packet_json = ? WHERE scope_id = ? AND step_id = ?",
                    (new_esc, json.dumps(pkt, ensure_ascii=False), sid, st_id),
                )
            else:
                conn.execute(
                    "UPDATE steps SET status = 'pending', ended_ts = NULL,"
                    " escalation_json = ?, work_packet_json = ? WHERE scope_id = ? AND step_id = ?",
                    (new_esc, json.dumps(pkt, ensure_ascii=False), sid, st_id),
                )

        updated_row = conn.execute(
            "SELECT * FROM steps WHERE scope_id = ? AND step_id = ?",
            (sid, st_id),
        ).fetchone()
        updated = dict(updated_row) if updated_row is not None else {}
        return {
            "ok": True,
            "scope_id": sid,
            "step_id": st_id,
            "op": op_low,
            "status": str(updated.get("status") or ""),
            "attempt": int(updated.get("attempt") or 0),
            **({"dispatch_requested": True} if op_low == "dispatch" else {}),
            "step": updated,
        }

    res = _b._run_immediate(conn, _op)
    if res.get("ok"):
        sc_row = _b.scope_get(conn, sid) or {}
        _b._publish_scope_event(
            conn,
            "step.controlled",
            root_swarm_id=str(sc_row.get("root_swarm_id") or sid),
            scope_id=sid,
            session_id=eff_actor,
            payload={"step_id": st_id, "op": op_low, "status": res.get("status", ""), "attempt": res.get("attempt", 0)},
        )
    return res
