"""Swarm bus submodule: scopes."""
from __future__ import annotations

import json, os, sqlite3, threading, time, uuid
from typing import Any

from ._ref import bus_ref as _b

def scope_get(conn: sqlite3.Connection, scope_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
    return dict(row) if row else None

def _norm_domain_profile(raw: Any) -> str:
    txt = str(raw or "auto").strip().lower()
    return txt if txt in _b._DOMAIN_PROFILES else "auto"

def _scope_root_owner(conn: sqlite3.Connection, scope_id: str, fallback: str = "") -> str:
    sc = scope_get(conn, scope_id) if scope_id else None
    if sc is None:
        return str(fallback or "").strip()
    root_id = str(sc.get("root_swarm_id") or scope_id).strip()
    if root_id and root_id != scope_id:
        root_sc = scope_get(conn, root_id)
        if root_sc is not None and str(root_sc.get("owner_session") or "").strip():
            return str(root_sc["owner_session"]).strip()
    return str(sc.get("owner_session") or fallback or "").strip()

def _publish_scope_event(
    conn: sqlite3.Connection,
    event_type: str,
    *,
    scope_id: str,
    root_swarm_id: str = "",
    session_id: str = "",
    payload: dict[str, Any] | None = None,
    root_owner_session: str = "",
) -> None:
    try:
        r_id = str(root_swarm_id or scope_id or "")
        own = str(root_owner_session or "").strip() or _scope_root_owner(conn, scope_id) or _scope_root_owner(conn, r_id)
        data = dict(payload or {})
        data.setdefault("root_owner_session", own)
        _b.EVENT_HUB.publish(
            event_type,
            root_swarm_id=r_id,
            scope_id=scope_id,
            session_id=session_id,
            payload=data,
        )
    except Exception:
        pass

def scope_open(conn: sqlite3.Connection, *, root_swarm_id: str, parent_scope_id: str | None = None,
               parent_step_id: int | None = None, owner_session: str = "", tier: str = "B",
               vision_anchor: Any = None, plan_json: Any = None, loop_spec: Any = None,
               max_members: int = 0, scope_id: str = "", scope_path: str = "",
               domain_profile: str = "auto") -> dict[str, Any]:
    root_id = (root_swarm_id or scope_id or "").strip()
    if not root_id:
        raise ValueError("root_swarm_id is required")
    clean_owner = (owner_session or "").strip()
    if not clean_owner or clean_owner.lower() in _b._PLACEHOLDER_OWNERS:
        raise ValueError("owner_session is required")
    parent_id = (parent_scope_id or "").strip() or None
    dom = _norm_domain_profile(domain_profile)
    def _op() -> dict[str, Any]:
        if parent_id:
            parent = scope_get(conn, parent_id)
            if parent is None:
                raise ValueError(f"parent scope {parent_id!r} does not exist")
            sid = (scope_id or "").strip() or f"{root_id}:{uuid.uuid4().hex[:8]}"
            # Ancestor DAG cycle detection (always active even when DEPTH_LIMIT == 0 / unlimited)
            visited: set[str] = {sid}
            walk_pid: str | None = parent_id
            while walk_pid:
                if walk_pid in visited:
                    raise ValueError(f"scope ancestor cycle detected involving {walk_pid!r}")
                visited.add(walk_pid)
                anc = scope_get(conn, walk_pid)
                if anc is None:
                    break
                walk_pid = (str(anc.get("parent_scope_id") or "").strip()) or None
            depth = int(parent["depth"] or 0) + 1
            # max_spawn_depth is "maximum nested sub-swarm depth": a limit of N allows a depth-N
            # sub-swarm and refuses depth N+1 (0 = unlimited).
            if _b.DEPTH_LIMIT > 0 and depth > _b.DEPTH_LIMIT:
                raise ValueError(f"scope depth {depth} exceeds max_spawn_depth={_b.DEPTH_LIMIT}")
            spath = scope_path or f"{str(parent['scope_path']).rstrip('/')}/{sid}"
        else:
            sid, depth, spath = (scope_id or "").strip() or root_id, 0, scope_path or "/"
        conn.execute(
            "INSERT OR IGNORE INTO scopes(scope_id, root_swarm_id, parent_scope_id, parent_step_id, scope_path, depth, owner_session,"
            " tier, vision_anchor_json, plan_json, loop_spec_json, max_members, state, created_ts, domain_profile) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)",
            (sid, root_id, parent_id, int(parent_step_id) if parent_step_id is not None else None, spath, depth,
             clean_owner, (tier or "B").strip().upper()[:4], _b._to_json(vision_anchor, "{}"),
             _b._to_json(plan_json, "{}"), _b._to_json(loop_spec, "{}"), max(0, int(max_members or 0)), _b._now(), dom),
        )
        conn.execute("INSERT OR IGNORE INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, ?, '*', 0)", (sid, clean_owner))
        out = scope_get(conn, sid)
        assert out is not None
        return out
    res = _b._run_immediate(conn, _op)
    if not res.get("ok", True):
        return res
    _b._partition_sync_scope(conn, res, state="open")
    root_own = _scope_root_owner(conn, str(res["scope_id"]), clean_owner)
    _publish_scope_event(
        conn,
        "scope.opened",
        root_swarm_id=str(res.get("root_swarm_id") or res["scope_id"]),
        scope_id=str(res["scope_id"]),
        root_owner_session=root_own,
        payload={
            "scope_id": str(res["scope_id"]),
            "depth": int(res.get("depth") or 0),
            "owner_session": str(res.get("owner_session") or clean_owner),
            "root_owner_session": root_own,
        },
    )
    return res

def scope_get_or_open_root(
    conn: sqlite3.Connection,
    *,
    owner_session: str,
    root_swarm_id: str = "",
    tier: str = "B",
    vision_anchor: Any = None,
    plan_json: Any = None,
    loop_spec: Any = None,
    max_members: int = 0,
    domain_profile: str = "auto",
) -> tuple[dict[str, Any], bool]:
    """Atomically reuse an open explicit depth=0 root scope for owner_session or open one under BEGIN IMMEDIATE."""
    own = (owner_session or "").strip()
    if not own or own.lower() in _b._PLACEHOLDER_OWNERS:
        raise ValueError("owner_session is required")
    dom = _norm_domain_profile(domain_profile)

    def _op() -> tuple[dict[str, Any], bool]:
        rows = conn.execute(
            "SELECT * FROM scopes WHERE depth=0 AND parent_scope_id IS NULL AND state='open'"
            " AND closed_ts IS NULL AND owner_session=? ORDER BY created_ts DESC",
            (own,),
        ).fetchall()
        for r in rows:
            if _b.is_explicit_swarm_scope_row(str(r["scope_id"]), str(r["loop_spec_json"] or ""), str(r["root_swarm_id"] or "")):
                return dict(r), False
        rid = (root_swarm_id or "").strip() or f"sw-{uuid.uuid4().hex[:10]}"
        conn.execute(
            "INSERT OR IGNORE INTO scopes(scope_id, root_swarm_id, parent_scope_id, parent_step_id, scope_path, depth, owner_session,"
            " tier, vision_anchor_json, plan_json, loop_spec_json, max_members, state, created_ts, domain_profile) VALUES(?, ?, NULL, NULL, '/', 0, ?, ?, ?, ?, ?, ?, 'open', ?, ?)",
            (rid, rid, own, (tier or "B").strip().upper()[:4], _b._to_json(vision_anchor, "{}"),
             _b._to_json(plan_json, "{}"), _b._to_json(loop_spec, "{}"), max(0, int(max_members or 0)), _b._now(), dom),
        )
        conn.execute("INSERT OR IGNORE INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, ?, '*', 0)", (rid, own))
        out = scope_get(conn, rid)
        assert out is not None
        return out, True

    res, created = _b._run_immediate(conn, _op)
    _b._partition_sync_scope(conn, res, state="open")
    if created:
        _publish_scope_event(
            conn,
            "scope.opened",
            root_swarm_id=str(res.get("root_swarm_id") or res["scope_id"]),
            scope_id=str(res["scope_id"]),
            root_owner_session=own,
            payload={
                "scope_id": str(res["scope_id"]),
                "depth": 0,
                "owner_session": own,
                "root_owner_session": own,
            },
        )
    return res, created

def scope_watchdog_state_get(conn: sqlite3.Connection, scope_id: str) -> dict[str, Any]:
    """Return persistent watchdog state JSON dict for scope_id (plus muted flag when set)."""
    if not scope_id:
        return {}
    row = conn.execute("SELECT watchdog_state_json, watchdog_muted FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
    if row is None:
        return {}
    state = _b._parse_meta(row["watchdog_state_json"])
    if int(row["watchdog_muted"] or 0):
        state.setdefault("muted", True)
    return state

def scope_watchdog_state_set(conn: sqlite3.Connection, scope_id: str, state: dict[str, Any]) -> None:
    """Persist watchdog state JSON dict atomically under BEGIN IMMEDIATE."""
    if not scope_id:
        return
    payload = json.dumps(state if isinstance(state, dict) else {}, ensure_ascii=False)
    _b._run_immediate(conn, lambda: conn.execute("UPDATE scopes SET watchdog_state_json=? WHERE scope_id=?", (payload, scope_id)))

def scope_set_watchdog_muted(conn: sqlite3.Connection, scope_id: str, muted: bool = True) -> None:
    """Persistently mute/unmute watchdog nudges for scope_id and resolve pending [Watchdog Pause] rows when muted."""
    if not scope_id:
        return
    flag = 1 if muted else 0
    def _op() -> None:
        conn.execute("UPDATE scopes SET watchdog_muted=? WHERE scope_id=?", (flag, scope_id))
        if muted:
            conn.execute(
                "UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN 'watchdog_muted' ELSE resolved_by END"
                " WHERE scope_id=? AND kind='need_decision' AND resolved_ts IS NULL AND body LIKE '[Watchdog Pause]%'",
                (_b._now(), scope_id),
            )
    _b._run_immediate(conn, _op)

def scope_of_session(conn: sqlite3.Connection, session_id: str, include_idle: bool = True, *, prefer_owned: bool = False) -> str | None:
    if not session_id:
        return None
    states = tuple(_b.LIVE_STATES) if include_idle else (_b.STATE_ACTIVE,)
    def _owned() -> str | None:
        r = conn.execute(
            "SELECT scope_id FROM scopes WHERE owner_session=? AND state='open' AND closed_ts IS NULL"
            " ORDER BY depth DESC, created_ts DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        return str(r["scope_id"]) if r else None
    def _member() -> str | None:
        r = conn.execute(
            f"SELECT r.scope_id FROM roster r JOIN scopes s ON r.scope_id=s.scope_id"
            f" WHERE (r.child_session=? OR (r.tip_session_id!='' AND r.tip_session_id=?))"
            f" AND r.state IN ({','.join('?' * len(states))})"
            f" AND s.state='open' AND s.closed_ts IS NULL ORDER BY r.started_ts DESC LIMIT 1",
            (session_id, session_id, *states),
        ).fetchone()
        return str(r["scope_id"]) if r else None
    return (_owned() or _member()) if prefer_owned else (_member() or _owned())

def is_session_authorized_for_scope(conn: sqlite3.Connection, scope_id: str, session_id: str) -> bool:
    """Canonical auth check: owner, active/dormant/historical member, or ancestor/root supervisor for scope_id."""
    sess = str(session_id or "").strip()
    sc_id = str(scope_id or "").strip()
    if not sess or not sc_id or conn is None:
        return False
    sc = scope_get(conn, sc_id)
    if sc is None:
        return False
    aliases: set[str] = {sess}

    def _collect_aliases(scope_ids: tuple[str, ...]) -> None:
        clean_sids = tuple(x for x in scope_ids if x)
        if not clean_sids:
            return
        ph = ",".join("?" * len(clean_sids))
        for r in conn.execute(
            f"SELECT child_session, tip_session_id, subagent_id FROM roster"
            f" WHERE scope_id IN ({ph}) AND (child_session=? OR tip_session_id=? OR COALESCE(subagent_id, '')=?)",
            (*clean_sids, sess, sess, sess),
        ).fetchall():
            for col in ("child_session", "tip_session_id", "subagent_id"):
                val = str(r[col] or "").strip()
                if val:
                    aliases.add(val)

    root_id = str(sc.get("root_swarm_id") or "").strip()
    _collect_aliases((sc_id, root_id) if root_id and root_id != sc_id else (sc_id,))

    # Include compacted tip->root alias from partition/central lineage when DB is file-backed.
    try:
        db_row = conn.execute("PRAGMA database_list").fetchone()
        db_file = str(db_row[2] if db_row is not None and len(db_row) > 2 else "").strip()
        if db_file:
            route = _b.lineage_resolve(session_id=sess, scope_id=sc_id)
            if isinstance(route, dict):
                for key in ("child_session", "tip_session_id", "session_id"):
                    val = str(route.get(key) or "").strip()
                    if val:
                        aliases.add(val)
                if root_id and str(route.get("root_swarm_id") or "").strip() == root_id:
                    r_own = str(route.get("root_owner_session") or "").strip()
                    if r_own and r_own in aliases:
                        return True
                    if str(route.get("scope_id") or "").strip() == sc_id:
                        return True
    except Exception:
        pass

    def _scope_meta_matches(check_sc: dict[str, Any]) -> bool:
        own = str(check_sc.get("owner_session") or "").strip()
        if own and own in aliases:
            return True
        lp = _b._parse_meta(check_sc.get("loop_spec_json"))
        for key in ("parent_session", "root_parent_session_id"):
            val = str(lp.get(key) or "").strip()
            if val and val in aliases:
                return True
        return False

    def _roster_matches(check_sc: dict[str, Any], *, ancestor_only_supervisor: bool) -> bool:
        cid = str(check_sc.get("scope_id") or "").strip()
        if not cid:
            return False
        own = str(check_sc.get("owner_session") or "").strip()
        al_tuple = tuple(aliases)
        ph = ",".join("?" * len(al_tuple))
        if not ancestor_only_supervisor:
            return (
                conn.execute(
                    f"SELECT 1 FROM roster WHERE scope_id=? AND ("
                    f"child_session IN ({ph}) OR tip_session_id IN ({ph}) OR COALESCE(subagent_id, '') IN ({ph})"
                    f" OR parent_session IN ({ph}) OR root_parent_session_id IN ({ph})) LIMIT 1",
                    (cid, *al_tuple, *al_tuple, *al_tuple, *al_tuple, *al_tuple),
                ).fetchone()
                is not None
            )
        if (
            conn.execute(
                f"SELECT 1 FROM roster WHERE scope_id=? AND (parent_session IN ({ph}) OR root_parent_session_id IN ({ph})) LIMIT 1",
                (cid, *al_tuple, *al_tuple),
            ).fetchone()
            is not None
        ):
            return True
        rows = conn.execute(
            f"SELECT child_session, role_profile, state FROM roster WHERE scope_id=? AND state!=?"
            f" AND (child_session IN ({ph}) OR tip_session_id IN ({ph}) OR COALESCE(subagent_id, '') IN ({ph}))",
            (cid, _b.STATE_RETIRED, *al_tuple, *al_tuple, *al_tuple),
        ).fetchall()
        for r in rows:
            if own and str(r["child_session"] or "").strip() == own:
                return True
            rp = str(r["role_profile"] or "").strip().lower()
            if rp and _b._policies.resolve_role_profile(rp).can_manage:
                return True
        return False

    if _scope_meta_matches(sc) or _roster_matches(sc, ancestor_only_supervisor=False):
        return True

    seen = {sc_id}
    p_id = str(sc.get("parent_scope_id") or "").strip()
    while p_id and p_id not in seen and len(seen) <= 32:
        seen.add(p_id)
        anc = scope_get(conn, p_id)
        if anc is None:
            break
        if _scope_meta_matches(anc) or _roster_matches(anc, ancestor_only_supervisor=True):
            return True
        p_id = str(anc.get("parent_scope_id") or "").strip()

    if root_id and root_id not in seen:
        root_sc = scope_get(conn, root_id)
        if root_sc is not None and (_scope_meta_matches(root_sc) or _roster_matches(root_sc, ancestor_only_supervisor=True)):
            return True
    return False

_ACTIVE_CLOSING_LOCK = threading.Lock()
_ACTIVE_CLOSING_MARKS: dict[tuple[str, str], float] = {}

_ACTIVE_CLOSING_TTL_S = 15.0

def _closing_mark_key(conn: sqlite3.Connection, scope_id: str) -> tuple[str, str]:
    db_id = f"mem:{id(conn)}"
    try:
        for _seq, name, filename in conn.execute("PRAGMA database_list").fetchall():
            if str(name) == "main":
                fpath = str(filename or "").strip()
                db_id = os.path.normcase(os.path.abspath(fpath)) if fpath else db_id
                break
    except Exception:
        pass
    return (db_id, str(scope_id))

def _is_closing_mark_active(conn: sqlite3.Connection, scope_id: str) -> bool:
    key = _closing_mark_key(conn, scope_id)
    now_m = time.monotonic()
    with _ACTIVE_CLOSING_LOCK:
        for stale_k in [k for k, ts in _b._ACTIVE_CLOSING_MARKS.items() if (now_m - ts) >= _ACTIVE_CLOSING_TTL_S]:
            _b._ACTIVE_CLOSING_MARKS.pop(stale_k, None)
        ts = _b._ACTIVE_CLOSING_MARKS.get(key)
        return ts is not None and (now_m - ts) < _ACTIVE_CLOSING_TTL_S

def _set_closing_mark(conn: sqlite3.Connection, scope_id: str, active: bool) -> None:
    key = _closing_mark_key(conn, scope_id)
    with _ACTIVE_CLOSING_LOCK:
        if active:
            if len(_b._ACTIVE_CLOSING_MARKS) > 512:
                now_m = time.monotonic()
                for stale_k in [k for k, ts in _b._ACTIVE_CLOSING_MARKS.items() if (now_m - ts) >= _ACTIVE_CLOSING_TTL_S]:
                    _b._ACTIVE_CLOSING_MARKS.pop(stale_k, None)
            _b._ACTIVE_CLOSING_MARKS[key] = time.monotonic()
        else:
            _b._ACTIVE_CLOSING_MARKS.pop(key, None)

_CLOSING_IN_FLIGHT = {
    "ok": False,
    "already": False,
    "closed": False,
    "closing": False,
    "error": "scope is already closing",
    "error_code": "scope_close_in_progress",
    "operator_action": (
        "A two-phase close is running in this process. Wait for hive_scope(action='close') to finish; "
        "if the caller died, retry the close after the in-flight mark expires, or abandon with "
        "hive_scope(action='cancel')."
    ),
}

def _reopen_orphaned_closing_tx(conn: sqlite3.Connection, scope_ids: list[str]) -> list[str]:
    """CAS state 'closing' -> 'open' for scopes whose phase-1 close died (no live in-process mark).

    Must run inside a transaction. Returns the reopened scope ids. Step rows, artifacts,
    verdicts and evidence are never touched: recovery can only restore the open state, so a
    retried close still has to pass every verification gate from scratch.
    """
    reopened: list[str] = []
    for tid in scope_ids:
        if not tid or _is_closing_mark_active(conn, tid):
            continue
        rows = conn.execute(
            "UPDATE scopes SET state='open' WHERE scope_id=? AND state='closing' AND closed_ts IS NULL",
            (tid,),
        ).rowcount
        if rows:
            reopened.append(tid)
    for tid in reopened:
        _set_closing_mark(conn, tid, False)
    return reopened

def scope_reconcile_stuck_closing(
    conn: sqlite3.Connection,
    scope_id: str = "",
    *,
    include_descendants: bool = True,
    reason: str = "stale two-phase close recovered",
) -> dict[str, Any]:
    """Recover scopes wedged in state='closing' by a crash between mark_closing and scope_close.

    A close is genuinely in flight only while this process holds a live closing mark
    (``_ACTIVE_CLOSING_MARKS``, TTL ``_ACTIVE_CLOSING_TTL_S``). A 'closing' row without a live
    mark is an orphaned phase-1 record: the finalize never ran (or the process died mid-close),
    so the scope is reopened and close may be retried. Pass ``scope_id=""`` to sweep every
    orphaned closing scope in the database (boot/operator entry point). Scopes with a live mark
    are reported in ``skipped`` with a typed ``operator_action`` instead of being touched.
    """
    sid = str(scope_id or "").strip()
    if sid:
        row = scope_get(conn, sid)
        if row is None:
            return {"ok": False, "error_code": "not_found", "error": f"no such scope {sid!r}", "scope_id": sid, "recovered": [], "skipped": []}
        targets = [sid]
        if include_descendants:
            targets.extend(str(d["scope_id"]) for d in _b._scope_descendants_bottom_up(conn, sid))
    else:
        targets = [
            str(r["scope_id"])
            for r in conn.execute(
                "SELECT scope_id FROM scopes WHERE state='closing' AND closed_ts IS NULL ORDER BY created_ts ASC"
            ).fetchall()
        ]
    targets = list(dict.fromkeys(t for t in targets if t))
    recovered: list[str] = []
    skipped: list[dict[str, Any]] = []
    def _op() -> None:
        for tid in targets:
            if _is_closing_mark_active(conn, tid):
                skipped.append({
                    "scope_id": tid,
                    "reason": "close in progress in this process",
                    "operator_action": "wait_for_inflight_close",
                })
                continue
            if conn.execute(
                "UPDATE scopes SET state='open' WHERE scope_id=? AND state='closing' AND closed_ts IS NULL",
                (tid,),
            ).rowcount:
                recovered.append(tid)
    _b._run_immediate(conn, _op)
    for tid in recovered:
        _set_closing_mark(conn, tid, False)
    if recovered:
        for tid in recovered:
            sc = scope_get(conn, tid) or {}
            _publish_scope_event(
                conn,
                "scope.closing_recovered",
                root_swarm_id=str(sc.get("root_swarm_id") or tid),
                scope_id=tid,
                payload={"scope_id": tid, "reason": str(reason or "")[:240], "state": "open"},
            )
    return {
        "ok": True,
        "scope_id": sid,
        "recovered": recovered,
        "count": len(recovered),
        "skipped": skipped,
        "reason": reason,
    }

def scope_mark_closing(conn: sqlite3.Connection, scope_id: str, *, force: bool = False) -> dict[str, Any]:
    """Phase 1 of two-phase close: evaluate readiness and CAS state='open' -> 'closing'."""
    marked: list[str] = []
    def _op() -> dict[str, Any]:
        scope = scope_get(conn, scope_id)
        if scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        if scope.get("closed_ts") or scope.get("state") == "closed":
            return {"ok": True, "already": True, "closed": True, "closing": False, "scope_id": scope_id, "descendants": []}
        cur_state = str(scope.get("state") or "open")
        recovered_stuck: list[str] = []
        if cur_state == "closing":
            if _is_closing_mark_active(conn, scope_id):
                return {**_CLOSING_IN_FLIGHT, "scope_id": scope_id}
            # A crash between this phase-1 CAS and scope_close leaves a 'closing' row with no
            # live mark. Recover it (and any descendants it stranded) instead of wedging the
            # scope in 'closing' forever, then re-evaluate readiness from scratch.
            stuck_targets = [scope_id, *[str(d["scope_id"]) for d in _b._scope_descendants_bottom_up(conn, scope_id)]]
            recovered_stuck = _reopen_orphaned_closing_tx(conn, stuck_targets)
            scope = scope_get(conn, scope_id) or scope
            cur_state = str(scope.get("state") or "open")
            if cur_state == "closing":
                return {**_CLOSING_IN_FLIGHT, "scope_id": scope_id, "recovered_stuck_closing": recovered_stuck}
        descendants = _b._scope_descendants_bottom_up(conn, scope_id)
        open_desc = [d for d in descendants if d.get("state") != "closed" and not d.get("closed_ts")]
        direct_open = [str(d["scope_id"]) for d in open_desc if str(d.get("parent_scope_id") or "") == scope_id]
        steps = _b.step_list(conn, scope_id)
        open_steps, unverified = [], []
        for st in steps:
            status = st["status"] or "pending"
            if status in ("skipped", "cancelled", "canceled"):
                continue
            ev = _b.gate_eval(conn, scope_id, int(st["step_id"]))
            if status in _b.STEP_OPEN or status in ("failed", "blocked"):
                open_steps.append({"step_id": int(st["step_id"]), "name": st["name"], "status": status, "gate_ok": ev["ok"], "reason": ev.get("reason", "")})
            elif status == "done" and not ev["ok"]:
                unverified.append({"step_id": int(st["step_id"]), "name": st["name"], "reason": ev.get("reason", "")})
        skipped_writers = _skipped_writer_blocks(conn, scope_id, steps)
        unverified.extend(skipped_writers)
        if cur_state == "closing" and not force:
            has_live_workers = conn.execute(
                "SELECT 1 FROM roster WHERE scope_id=? AND state IN ('active', 'spawning') LIMIT 1",
                (scope_id,),
            ).fetchone() is not None
            if has_live_workers:
                return {**_CLOSING_IN_FLIGHT, "scope_id": scope_id}
        if not force and (direct_open or open_steps or unverified):
            return {
                "ok": False, "closed": False, "closing": False, "scope_id": scope_id,
                "open_children": direct_open, "open": open_steps, "unverified": unverified,
                "skipped_writers": skipped_writers,
                "error": "scope has open child scopes" if direct_open else "scope has non-terminal or unverified steps",
            }
        pre_verified = (not open_desc and not open_steps and not unverified)
        if cur_state == "open":
            if conn.execute("UPDATE scopes SET state='closing' WHERE scope_id=? AND state='open'", (scope_id,)).rowcount != 1:
                return {"ok": False, "already": False, "closed": False, "closing": False, "scope_id": scope_id, "error": "scope is already closing"}
        elif cur_state != "closing":
            return {"ok": False, "already": False, "closed": False, "closing": False, "scope_id": scope_id, "error": "scope is already closing"}
        for d in open_desc:
            conn.execute("UPDATE scopes SET state='closing' WHERE scope_id=? AND state='open'", (str(d["scope_id"]),))
        _set_closing_mark(conn, scope_id, True)
        marked.append(scope_id)
        return {
            "ok": True, "already": False, "closed": False, "closing": True, "scope_id": scope_id,
            "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
            "pre_force_verified": pre_verified, "descendants": [str(d["scope_id"]) for d in open_desc],
            "recovered_from_closing": recovered_stuck,
        }
    try:
        res = _b._run_immediate(conn, _op)
    except Exception:
        for mid in marked:
            _set_closing_mark(conn, mid, False)
        raise
    if res.get("closing"):
        _publish_scope_event(
            conn,
            "scope.closing",
            root_swarm_id=str(res.get("root_swarm_id") or scope_id),
            scope_id=scope_id,
            payload={"scope_id": scope_id, "descendants": res.get("descendants") or []},
        )
    return res

def scope_reopen_from_closing(conn: sqlite3.Connection, scope_id: str, *, descendants: list[str] | None = None) -> bool:
    """Roll back state='closing' scopes back to 'open' if a two-phase close aborts."""
    if not scope_id:
        return False
    cleared_ids: list[str] = []
    def _op() -> bool:
        desc_ids = [str(d["scope_id"]) for d in _b._scope_descendants_bottom_up(conn, scope_id)]
        targets = list(dict.fromkeys([scope_id, *(descendants or ()), *desc_ids]))
        cleared_ids.extend(targets)
        reopened = 0
        for tid in targets:
            reopened += int(conn.execute("UPDATE scopes SET state='open' WHERE scope_id=? AND state='closing' AND closed_ts IS NULL", (tid,)).rowcount or 0)
        return reopened > 0
    ok = bool(_b._run_immediate(conn, _op))
    for tid in cleared_ids:
        _set_closing_mark(conn, tid, False)
    if ok:
        sc = scope_get(conn, scope_id)
        _publish_scope_event(
            conn,
            "scope.reopened",
            root_swarm_id=str(sc.get("root_swarm_id") or scope_id) if sc else scope_id,
            scope_id=scope_id,
            payload={"scope_id": scope_id},
        )
    return ok

def _scope_member_sessions(conn: sqlite3.Connection, scope_ids: list[str]) -> list[str]:
    if not scope_ids:
        return []
    ph = ",".join("?" * len(scope_ids))
    out: list[str] = []
    seen: set[str] = set()
    for r in conn.execute(f"SELECT child_session, tip_session_id FROM roster WHERE scope_id IN ({ph})", tuple(scope_ids)).fetchall():
        for val in (r["child_session"], r["tip_session_id"]):
            s = str(val or "").strip()
            if s and s not in seen:
                seen.add(s)
                out.append(s)
    return out

def _skipped_writer_blocks(conn: sqlite3.Connection, scope_id: str, steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Skipped/cancelled writer steps that produced a delta and lack an independent PASS verdict.

    Skipping a writer is not a verification: the work happened and nobody reviewed it, so the
    close gate must treat it exactly like an unverified done step until a judge PASS lands.
    """
    out: list[dict[str, Any]] = []
    gate = getattr(_b, "step_skip_gate", None)
    if not callable(gate):
        return out
    for st in steps:
        try:
            res = gate(conn, scope_id, st)
        except Exception:
            continue
        if res.get("applicable") and not res.get("ok"):
            out.append({
                "step_id": int(st["step_id"]),
                "name": str(st.get("name") or st.get("lane_key") or f"step-{st['step_id']}"),
                "reason": "; ".join(res.get("reasons") or []) or "skipped writer step is unverified",
                "skipped": True,
            })
    return out


def scope_close(
    conn: sqlite3.Connection,
    scope_id: str,
    closed_by: str = "",
    *,
    summary: str = "",
    force: bool = False,
    digest_summary: str = "",
    pre_force_verified: bool | None = None,
) -> dict[str, Any]:
    """Finalize scope close (open/closing -> closed): check gates, skip forced non-done steps, retire roster, clear claims, mute watchdog, resolve escalations."""
    def _op() -> dict[str, Any]:
        scope = scope_get(conn, scope_id)
        if scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        if scope["closed_ts"] or scope.get("state") == "closed":
            local_sess = _scope_member_sessions(conn, [scope_id])
            conn.execute("UPDATE scopes SET watchdog_muted=1 WHERE scope_id=? AND COALESCE(watchdog_muted, 0)=0", (scope_id,))
            return {"ok": True, "closed": True, "already": True, "scope_id": scope_id,
                    "scope_ids": [scope_id], "session_ids": local_sess,
                    "closed_ts": float(scope["closed_ts"] or 0.0), "closed_by": scope["closed_by"] or "", "summary": scope["summary"] or ""}
        child_scope_ids: list[str] = []
        child_session_ids: list[str] = []
        open_children = [str(r["scope_id"]) for r in conn.execute(
            "SELECT scope_id FROM scopes WHERE parent_scope_id=? AND state!='closed' AND closed_ts IS NULL ORDER BY created_ts ASC", (scope_id,),
        ).fetchall()]
        if open_children:
            if not force:
                return {"ok": False, "closed": False, "scope_id": scope_id, "open_children": open_children, "error": "scope has open child scopes"}
            for cid in open_children:
                cres = scope_close(conn, cid, closed_by, force=True)
                child_scope_ids.extend(cres.get("scope_ids") or [cid])
                child_session_ids.extend(cres.get("session_ids") or [])
        steps = _b.step_list(conn, scope_id)
        open_steps, unverified = [], []
        for st in steps:
            status = st["status"] or "pending"
            if status in ("skipped", "cancelled", "canceled"):
                continue
            ev = _b.gate_eval(conn, scope_id, int(st["step_id"]))
            if status in _b.STEP_OPEN or status in ("failed", "blocked"):
                open_steps.append({"step_id": int(st["step_id"]), "name": st["name"], "status": status, "gate_ok": ev["ok"], "reason": ev.get("reason", "")})
            elif status == "done" and not ev["ok"]:
                unverified.append({"step_id": int(st["step_id"]), "name": st["name"], "reason": ev.get("reason", "")})
        skipped_writers = _skipped_writer_blocks(conn, scope_id, steps)
        unverified.extend(skipped_writers)
        if not force and (open_steps or unverified):
            return {"ok": False, "closed": False, "scope_id": scope_id, "open": open_steps, "unverified": unverified,
                    "skipped_writers": skipped_writers, "error": "scope has non-terminal or unverified steps"}
        verified = bool(pre_force_verified) if pre_force_verified is not None else (not open_steps and not unverified)
        if skipped_writers:
            # A skip that hides a delta is never a verified close, even when forced.
            verified = False
        eff_closed_by = closed_by or ""
        if force and not scope.get("parent_scope_id"):
            vsum = _b.scope_verification_summary(conn, scope_id)
            qa_missing = bool(vsum.get("has_writer_steps")) and not (
                vsum.get("has_judge_pass") or vsum.get("has_converged_review")
            )
            if qa_missing or bool(unverified):
                verified = False
                if eff_closed_by.strip().lower() != "cancelled":
                    eff_closed_by = "forced"
        now, resolver = _b._now(), (eff_closed_by or "scope_closed")
        if force:
            conn.execute("UPDATE steps SET status='skipped', ended_ts=COALESCE(ended_ts, ?) WHERE scope_id=? AND status IN ('pending', 'waiting', 'active', 'failed', 'blocked')", (now, scope_id))
            steps = _b.step_list(conn, scope_id)
        sum_arg = (summary or digest_summary or "").strip()
        digest = _b._compile_scope_digest(scope, steps, sum_arg or scope.get("summary") or "", verified)
        final_summary = sum_arg or digest
        for st in steps:
            if st.get("escalation_json"):
                esc = _b._parse_meta(st["escalation_json"])
                if esc.get("state") == "open" and (force or str(esc.get("audience") or "").lower() != "human"):
                    esc.update({"state": "resolved", "resolved_by": resolver, "resolved_ts": now, "updated_ts": now})
                    conn.execute("UPDATE steps SET escalation_json=? WHERE scope_id=? AND step_id=?", (json.dumps(esc, ensure_ascii=False), scope_id, int(st["step_id"])))
        if force:
            conn.execute("UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN 'scope_closed' ELSE resolved_by END"
                         " WHERE scope_id=? AND kind='need_decision' AND resolved_ts IS NULL", (now, scope_id))
        else:
            conn.execute("UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN 'scope_closed' ELSE resolved_by END"
                         " WHERE scope_id=? AND kind='need_decision' AND resolved_ts IS NULL AND (COALESCE(lower(audience), '')!='human' OR body LIKE '[Watchdog Pause]%')", (now, scope_id))
        local_sess = _scope_member_sessions(conn, [scope_id])
        close_roster_state = _b.STATE_RETIRED if eff_closed_by.strip().lower() == "cancelled" else _b.STATE_DORMANT
        conn.execute(
            "UPDATE roster SET state=?, pending_wake=0, stopped_ts=?, last_seen_ts=? WHERE scope_id=? AND state!='retired'",
            (close_roster_state, now, now, scope_id),
        )
        rel_rows = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=?", (scope_id,)).fetchall()
        conn.execute("DELETE FROM claims WHERE scope_id=?", (scope_id,))
        for rr in rel_rows:
            _b._log_claim_history(conn, scope_id, str(rr["item"]), holder_session=str(rr["holder_session"] or ""), action="release", actor_session="scope_closed", lease_gen=int(rr["lease_gen"] or 1), ts=now, expires_ts=float(rr["expires_ts"] or 0.0))
        conn.execute("UPDATE scopes SET state='closed', closed_ts=?, closed_by=?, summary=?, watchdog_muted=1 WHERE scope_id=?", (now, eff_closed_by, final_summary, scope_id))
        parent_scope_id, digest_id = scope.get("parent_scope_id"), 0
        if parent_scope_id:
            art = _b.artifact_add(conn, parent_scope_id, eff_closed_by or scope.get("owner_session") or "scope", f"scope_digest:{scope_id}",
                               type_value="scope_digest", body=digest, meta={"child_scope_id": scope_id, "verified": verified, "forced": bool(force)},
                               step_id=int(scope.get("parent_step_id") or 0), attempt=1)
            digest_id = int(art["id"])
        all_scopes = list(dict.fromkeys([*child_scope_ids, scope_id]))
        all_sessions = list(dict.fromkeys([*child_session_ids, *local_sess]))
        return {"ok": True, "closed": True, "already": False, "scope_id": scope_id, "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
                "scope_ids": all_scopes, "session_ids": all_sessions,
                "closed_ts": now, "closed_by": eff_closed_by, "summary": final_summary, "digest": digest,
                "digest_id": digest_id, "parent_scope_id": parent_scope_id, "verified": verified,
                "skipped_writers": skipped_writers}
    res = _b._run_immediate(conn, _op)
    if res.get("closed"):
        for sid in (res.get("scope_ids") or [scope_id]):
            _set_closing_mark(conn, sid, False)
    if res.get("closed") and not res.get("already"):
        r_id = str(res.get("root_swarm_id") or scope_id)
        root_own = _scope_root_owner(conn, scope_id)
        _b._partition_sync_close(conn, scope_id, r_id, root_own)
        _publish_scope_event(
            conn,
            "scope.closed",
            root_swarm_id=r_id,
            scope_id=scope_id,
            root_owner_session=root_own,
            payload={"scope_id": scope_id, "closed_by": str(res.get("closed_by") or ""), "verified": bool(res.get("verified"))},
        )
        if not conn.in_transaction:
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                pass
    return res

def scope_cancel(conn: sqlite3.Connection, scope_id: str, *, reason: str = "cancelled") -> dict[str, Any]:
    """Atomically cancel and close scope + descendants, skip non-done steps, resolve all escalations, retire roster, clear claims, mute watchdog."""
    clean_reason = (reason or "cancelled").strip()[:1000]
    def _op() -> dict[str, Any]:
        scope = scope_get(conn, scope_id)
        if scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        desc = _b._scope_descendants_bottom_up(conn, scope_id)
        target_scopes = list(dict.fromkeys([*[str(d["scope_id"]) for d in desc], scope_id]))
        session_ids = _scope_member_sessions(conn, target_scopes)
        now = _b._now()
        ph = ",".join("?" * len(target_scopes))
        skipped_steps = 0
        for st in conn.execute(
            f"SELECT scope_id, step_id, status, work_packet_json, escalation_json FROM steps"
            f" WHERE scope_id IN ({ph}) AND status IN ('pending', 'active', 'waiting', 'failed', 'blocked')",
            tuple(target_scopes),
        ).fetchall():
            pkt = _b._parse_meta(st["work_packet_json"])
            pkt["cancelled"] = True
            pkt["cancel_reason"] = clean_reason
            esc_raw = st["escalation_json"]
            if esc_raw:
                esc = _b._parse_meta(esc_raw)
                if esc.get("state") == "open":
                    esc.update({"state": "resolved", "resolved_by": "scope_cancelled", "resolved_ts": now, "updated_ts": now})
                    esc_raw = json.dumps(esc, ensure_ascii=False)
            skipped_steps += int(conn.execute(
                "UPDATE steps SET status='skipped', ended_ts=COALESCE(ended_ts, ?), work_packet_json=?, escalation_json=?"
                " WHERE scope_id=? AND step_id=?",
                (now, json.dumps(pkt, ensure_ascii=False), esc_raw, str(st["scope_id"]), int(st["step_id"])),
            ).rowcount or 0)
        resolved_esc = int(conn.execute(
            f"UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?), resolved_by=CASE WHEN resolved_by='' THEN 'scope_cancelled' ELSE resolved_by END"
            f" WHERE scope_id IN ({ph}) AND kind='need_decision' AND resolved_ts IS NULL",
            (now, *target_scopes),
        ).rowcount or 0)
        retired_members = int(conn.execute(
            f"UPDATE roster SET state='retired', pending_wake=0, stopped_ts=COALESCE(stopped_ts, ?), last_seen_ts=?"
            f" WHERE scope_id IN ({ph}) AND state!='retired'",
            (now, now, *target_scopes),
        ).rowcount or 0)
        rel_rows = conn.execute(f"SELECT scope_id, item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id IN ({ph})", tuple(target_scopes)).fetchall()
        conn.execute(f"DELETE FROM claims WHERE scope_id IN ({ph})", tuple(target_scopes))
        for rr in rel_rows:
            _b._log_claim_history(conn, str(rr["scope_id"]), str(rr["item"]), holder_session=str(rr["holder_session"] or ""), action="release", actor_session="scope_cancelled", lease_gen=int(rr["lease_gen"] or 1), ts=now, expires_ts=float(rr["expires_ts"] or 0.0))
        conn.execute(
            f"UPDATE scopes SET state='closed', closed_ts=COALESCE(closed_ts, ?),"
            f" closed_by=CASE WHEN COALESCE(closed_by, '')='' THEN 'cancelled' ELSE closed_by END,"
            f" watchdog_muted=1, summary=CASE WHEN summary='' THEN ? ELSE summary END"
            f" WHERE scope_id IN ({ph})",
            (now, clean_reason, *target_scopes),
        )
        return {
            "ok": True, "cancelled": True, "closed": True, "scope_id": scope_id,
            "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
            "reason": clean_reason, "scope_ids": target_scopes, "session_ids": session_ids,
            "skipped_steps": skipped_steps, "resolved_escalations": resolved_esc, "retired_members": retired_members,
        }
    res = _b._run_immediate(conn, _op)
    for sid in (res.get("scope_ids") or [scope_id]):
        _set_closing_mark(conn, sid, False)
    r_id = str(res.get("root_swarm_id") or scope_id)
    root_own = _scope_root_owner(conn, scope_id)
    _b._partition_sync_close(conn, scope_id, r_id, root_own)
    _publish_scope_event(
        conn,
        "scope.closed",
        root_swarm_id=r_id,
        scope_id=scope_id,
        root_owner_session=root_own,
        payload={"scope_id": scope_id, "closed_by": "cancelled", "cancelled": True, "reason": clean_reason},
    )
    if not conn.in_transaction:
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
    return res
