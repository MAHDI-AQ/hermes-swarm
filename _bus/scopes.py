"""Swarm bus submodule: scopes."""
from __future__ import annotations

import hashlib, json, logging, os, sqlite3, threading, time, uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ._ref import bus_ref as _b

_scopes_log = logging.getLogger("hermes_swarm.bus.scopes")

_SCOPE_HOOK_EVENTS: tuple[str, ...] = ("post_open", "post_close", "post_cancel", "post_resume", "post_reopen")
_SCOPE_HOOKS_LOCK = threading.Lock()
_SCOPE_HOOKS: dict[str, list[tuple[str, Any]]] = {ev: [] for ev in _SCOPE_HOOK_EVENTS}


def register_scope_hook(event: str, fn: Any, *, name: str = "") -> str:
    """Register a named, idempotent lifecycle hook for ``post_open`` / ``post_close`` / ``post_cancel``.

    Re-registering the same ``(event, name)`` replaces the previous callback in place instead of
    stacking duplicate wrappers or monkey-patching module attributes.
    """
    ev = str(event or "").strip().lower()
    if ev not in _SCOPE_HOOKS:
        raise ValueError(f"unknown scope hook event {event!r}; expected one of {_SCOPE_HOOK_EVENTS}")
    if not callable(fn):
        raise TypeError("scope hook callback must be callable")
    hook_name = str(
        name or getattr(fn, "__qualname__", None) or getattr(fn, "__name__", None) or f"hook_{id(fn)}"
    ).strip()
    with _SCOPE_HOOKS_LOCK:
        bucket = _SCOPE_HOOKS[ev]
        for idx, (existing_name, _existing_fn) in enumerate(bucket):
            if existing_name == hook_name:
                bucket[idx] = (hook_name, fn)
                return hook_name
        bucket.append((hook_name, fn))
    return hook_name


def unregister_scope_hook(event: str, name: str) -> bool:
    """Remove a previously registered scope lifecycle hook by ``(event, name)``."""
    ev = str(event or "").strip().lower()
    if ev not in _SCOPE_HOOKS:
        return False
    hook_name = str(name or "").strip()
    if not hook_name:
        return False
    with _SCOPE_HOOKS_LOCK:
        bucket = _SCOPE_HOOKS[ev]
        before = len(bucket)
        bucket[:] = [(n, f) for n, f in bucket if n != hook_name]
        return len(bucket) < before


def clear_scope_hooks(event: str | None = None) -> int:
    """Clear registered scope lifecycle hooks for ``event`` (or all events when ``None``)."""
    with _SCOPE_HOOKS_LOCK:
        if event is None:
            removed = sum(len(b) for b in _SCOPE_HOOKS.values())
            for b in _SCOPE_HOOKS.values():
                b.clear()
            return removed
        ev = str(event or "").strip().lower()
        bucket = _SCOPE_HOOKS.get(ev)
        if bucket is None:
            return 0
        removed = len(bucket)
        bucket.clear()
        return removed


def _fire_scope_hooks(event: str, conn: sqlite3.Connection, **payload: Any) -> list[dict[str, Any]]:
    """Run registered hooks for ``event`` outside the registry lock, logging warnings on failure."""
    ev = str(event or "").strip().lower()
    with _SCOPE_HOOKS_LOCK:
        callbacks = list(_SCOPE_HOOKS.get(ev) or ())
    results: list[dict[str, Any]] = []
    for hook_name, fn in callbacks:
        try:
            out = fn(conn, **payload)
            if isinstance(out, dict):
                results.append(out)
        except Exception as exc:
            _scopes_log.warning("scope hook %s/%s failed: %s", ev, hook_name, exc)
    return results

def scope_get(conn: sqlite3.Connection, scope_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
    return dict(row) if row else None


def scope_patch_loop_spec(
    conn: sqlite3.Connection,
    scope_id: str,
    patch: Mapping[str, Any],
    *,
    delete_keys: Sequence[str] = (),
) -> dict[str, Any]:
    """Atomically read-modify-write ``scopes.loop_spec_json`` inside ``BEGIN IMMEDIATE``."""
    sid = str(scope_id or "").strip()
    if not sid or conn is None:
        return {}
    patch_d = dict(patch) if isinstance(patch, Mapping) else {}
    del_keys = tuple(str(k) for k in (delete_keys or ()) if k is not None)

    def _op() -> dict[str, Any]:
        row = conn.execute("SELECT loop_spec_json FROM scopes WHERE scope_id=?", (sid,)).fetchone()
        if row is None:
            return {}
        raw_val = row["loop_spec_json"] if hasattr(row, "keys") else row[0]
        spec = _b._parse_meta(raw_val)
        if not isinstance(spec, dict):
            spec = {}
        if patch_d:
            spec.update(patch_d)
        for key in del_keys:
            spec.pop(key, None)
        conn.execute(
            "UPDATE scopes SET loop_spec_json=? WHERE scope_id=?",
            (json.dumps(spec, ensure_ascii=False), sid),
        )
        return spec

    return _b._run_immediate(conn, _op)

def scope_set_budget_json(conn: sqlite3.Connection, scope_id: str, budget: Mapping[str, Any] | str) -> bool:
    """Atomically persist ``scopes.budget_json`` inside ``BEGIN IMMEDIATE``."""
    sid = str(scope_id or "").strip()
    if not sid or conn is None:
        return False
    payload = budget if isinstance(budget, str) else json.dumps(dict(budget) if isinstance(budget, Mapping) else {}, ensure_ascii=False)

    def _op() -> bool:
        rc = int(conn.execute("UPDATE scopes SET budget_json=? WHERE scope_id=?", (payload, sid)).rowcount or 0)
        return rc > 0

    return bool(_b._run_immediate(conn, _op))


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
    _fire_scope_hooks("post_open", conn, scope=res, scope_id=str(res["scope_id"]), result=res, created=True)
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
    _fire_scope_hooks("post_open", conn, scope=res, scope_id=str(res["scope_id"]), result=res, created=created)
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

def _sync_watchdog_muted_json(conn: sqlite3.Connection, scope_id: str, muted: bool) -> None:
    """Keep scopes.watchdog_state_json['muted'] aligned with scopes.watchdog_muted column."""
    row = conn.execute("SELECT watchdog_state_json FROM scopes WHERE scope_id=?", (scope_id,)).fetchone()
    if row is None:
        return
    state = _b._parse_meta(row["watchdog_state_json"])
    if not isinstance(state, dict):
        state = {}
    state["muted"] = bool(muted)
    conn.execute(
        "UPDATE scopes SET watchdog_state_json=? WHERE scope_id=?",
        (json.dumps(state, ensure_ascii=False), scope_id),
    )


def scope_set_watchdog_muted(conn: sqlite3.Connection, scope_id: str, muted: bool = True) -> None:
    """Persistently mute/unmute watchdog nudges for scope_id and resolve pending [Watchdog Pause] rows when muted."""
    if not scope_id:
        return
    flag = 1 if muted else 0
    def _op() -> None:
        conn.execute("UPDATE scopes SET watchdog_muted=? WHERE scope_id=?", (flag, scope_id))
        _sync_watchdog_muted_json(conn, scope_id, bool(muted))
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
        cur_state = str(scope.get("state") or "open").strip().lower()
        cur_cb = str(scope.get("closed_by") or "").strip().lower()
        is_cancelled_sc = cur_state in ("cancelled", "canceled") or cur_cb in _b.CANCELLED_CLOSED_BY
        if is_cancelled_sc:
            return {
                "ok": True,
                "already": True,
                "closed": True,
                "cancelled": True,
                "closing": False,
                "scope_id": scope_id,
                "closed_by": str(scope.get("closed_by") or "cancelled"),
                "descendants": [],
            }
        if scope.get("closed_ts") or cur_state == "closed":
            return {"ok": True, "already": True, "closed": True, "closing": False, "scope_id": scope_id, "descendants": []}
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
            return {
                "ok": False,
                "already": False,
                "closed": False,
                "closing": False,
                "scope_id": scope_id,
                "state": cur_state,
                "error": f"scope cannot transition to closing from state {cur_state!r}",
            }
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


# ── v9.0 dual-database lifecycle sync: close capsule + member snapshots ──────
# A swarm outlives the host's session store: Hermes prunes ``state.db`` rows (context
# compaction, "Delete chat", retention), and the bus must not go amnesiac with it. At close we
# freeze the final numbers we would otherwise have to re-derive from ``state.db``, into:
#   * ``member_snapshots`` — one row per roster member (final token/cost split, model, turns and
#     deliverables), and
#   * ``scopes.close_capsule_json`` — a compact per-swarm capsule (totals, member rollup, step and
#     verdict counts, git anchors, summary digest).
# ``/telemetry`` and ``/transcript`` fall back to these rows when the host rows are gone. The
# capsule is additive: a v8 reader never selects the column and keeps working.
CAPSULE_VERSION = 1
CAPSULE_SUMMARY_MAX_CHARS = 2_000
CAPSULE_TURNS_MAX = 12
CAPSULE_TURN_CHARS = 280
CAPSULE_POSTS_MAX = 8
CAPSULE_DELIVERABLES_MAX = 16
CAPSULE_MEMBERS_MAX = 64
CAPSULE_MAX_BYTES = 64_000
_STATE_DB_TIMEOUT_S = 0.75


def _main_db_path(conn: sqlite3.Connection | None) -> str:
    """Return the connection's main database file (empty for an in-memory store)."""
    if conn is None:
        return ""
    try:
        for _seq, name, filename in conn.execute("PRAGMA database_list").fetchall():
            if str(name) == "main":
                fpath = str(filename or "").strip()
                return "" if fpath in ("", ":memory:", "file::memory:") or fpath.startswith("file:") else fpath
    except sqlite3.Error:
        return ""
    return ""


def host_state_db_path(conn: sqlite3.Connection | None = None) -> str:
    """Locate the host ``state.db`` beside ``conn``'s bus root (empty when no readable store).

    Checks ``conn``'s own directory tree first (walking up to ``plugin-data``'s parent for both
    canonical ``plugin-data/hermes-swarm/state/...`` and legacy ``plugin-data/swarm-bus/...``
    layouts) before falling back to ``$HERMES_HOME/state.db``.
    """
    candidates: list[Path] = []
    db_file = _main_db_path(conn)
    if db_file:
        try:
            p = Path(db_file).resolve()
            for anc in (p, *p.parents):
                if anc.name == "plugin-data":
                    candidates.append(anc.parent / "state.db")
                    break
        except OSError:
            pass
        try:
            bus_root = Path(_b.swarm_bus_root(db_file)).resolve()
            candidates.extend((
                bus_root.parent.parent.parent / "state.db",
                bus_root.parent.parent / "state.db",
                bus_root / "state.db",
            ))
        except Exception:
            pass
        try:
            p = Path(db_file).resolve()
            candidates.extend((p.parent / "state.db", p.parent.parent / "state.db", p.parent.parent.parent / "state.db"))
        except OSError:
            pass
    env_home = os.environ.get("HERMES_HOME", "").strip()
    if env_home:
        candidates.append(Path(env_home) / "state.db")
    seen: set[str] = set()
    for cand in candidates:
        key = str(cand)
        if key in seen:
            continue
        seen.add(key)
        try:
            if cand.is_file():
                return key
        except OSError:
            continue
    return ""


def _host_columns(host: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {str(r[1]) for r in host.execute(f'PRAGMA table_info("{table}")').fetchall()}
    except sqlite3.Error:
        return set()


def _read_host_member_usage(
    sessions: list[str] | tuple[str, ...],
    *,
    state_db: str = "",
    conn: sqlite3.Connection | None = None,
) -> dict[str, dict[str, Any]]:
    """Read per-session usage + a short turn tail from the host store (best-effort, read-only).

    Returns ``{}`` when the host store is absent, unreadable or has no such rows — the caller then
    records roster-only facts instead of failing a close.
    """
    sids = [str(s).strip() for s in (sessions or ()) if str(s or "").strip()]
    sids = list(dict.fromkeys(sids))[:256]
    if not sids:
        return {}
    db = str(state_db or "").strip() or host_state_db_path(conn)
    if not db:
        return {}
    host: sqlite3.Connection | None = None
    out: dict[str, dict[str, Any]] = {}
    try:
        host = sqlite3.connect(f"{Path(db).resolve().as_uri()}?mode=ro", uri=True, timeout=_STATE_DB_TIMEOUT_S)
        host.execute("PRAGMA busy_timeout=2000")
        marks = ",".join("?" * len(sids))
        smu_cols = _host_columns(host, "session_model_usage")
        if "session_id" in smu_cols:
            picks = [c for c in (
                "input_tokens", "cache_read_tokens", "cache_write_tokens",
                "output_tokens", "reasoning_tokens", "api_call_count", "estimated_cost_usd",
            ) if c in smu_cols]
            if picks:
                sel = ", ".join(f"COALESCE(SUM({c}),0)" for c in picks)
                for row in host.execute(
                    f"SELECT session_id, {sel} FROM session_model_usage"
                    f" WHERE session_id IN ({marks}) GROUP BY session_id",
                    sids,
                ).fetchall():
                    entry = out.setdefault(str(row[0]), {})
                    for idx, col in enumerate(picks, start=1):
                        entry[col] = float(row[idx] or 0.0) if col == "estimated_cost_usd" else int(row[idx] or 0)
        sess_cols = _host_columns(host, "sessions")
        if "id" in sess_cols:
            wanted = [c for c in (
                "model", "tool_call_count", "estimated_cost_usd", "input_tokens", "cache_read_tokens",
                "cache_write_tokens", "output_tokens", "reasoning_tokens",
            ) if c in sess_cols]
            if wanted:
                for row in host.execute(
                    f"SELECT id, {', '.join(wanted)} FROM sessions WHERE id IN ({marks})",
                    sids,
                ).fetchall():
                    sd = dict(zip(wanted, row[1:]))
                    entry = out.setdefault(str(row[0]), {})
                    model_v = str(sd.get("model") or "").strip()
                    if model_v and not str(entry.get("model") or "").strip():
                        entry["model"] = model_v
                    for col in ("tool_call_count", "input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens", "reasoning_tokens"):
                        if col in sd:
                            entry[col] = max(int(entry.get(col) or 0), int(sd.get(col) or 0))
                    if "estimated_cost_usd" in sd:
                        entry["estimated_cost_usd"] = max(
                            float(entry.get("estimated_cost_usd") or 0.0), float(sd.get("estimated_cost_usd") or 0.0)
                        )
        msg_cols = _host_columns(host, "messages")
        if "session_id" in msg_cols and "role" in msg_cols:
            has_ts = "timestamp" in msg_cols
            sel = "session_id, role, content" + (", timestamp" if has_ts else ", 0")
            if "tool_name" in msg_cols:
                sel += ", tool_name"
            else:
                sel += ", ''"
            per_session: dict[str, list[dict[str, Any]]] = {}
            for row in host.execute(
                f"SELECT {sel} FROM messages WHERE session_id IN ({marks}) ORDER BY id DESC LIMIT ?",
                (*sids, max(64, len(sids) * 24)),
            ).fetchall():
                sid = str(row[0])
                bucket = per_session.setdefault(sid, [])
                if len(bucket) >= CAPSULE_TURNS_MAX:
                    continue
                text = " ".join(str(row[2] or "").split())[:CAPSULE_TURN_CHARS]
                bucket.append({
                    "role": str(row[1] or ""),
                    "text": text,
                    "ts": float(row[3] or 0.0),
                    "tool": str(row[4] or ""),
                })
            for sid, turns in per_session.items():
                entry = out.setdefault(sid, {})
                entry["turns"] = list(reversed(turns))
                entry["turns_total"] = len(turns)
    except Exception:
        return {}
    finally:
        if host is not None:
            try:
                host.close()
            except Exception:
                pass
    return out


def _session_usage_value(entry: dict[str, Any], host_key: str, alias: str = "") -> float:
    val = entry.get(host_key)
    if val is None and alias:
        val = entry.get(alias)
    try:
        return float(val or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _member_deliverables(conn: sqlite3.Connection, scope_id: str, child_session: str) -> list[dict[str, Any]]:
    """Artifacts this member produced, newest first, capped — the deliverables half of the digest."""
    if not (scope_id and child_session):
        return []
    out: list[dict[str, Any]] = []
    try:
        rows = conn.execute(
            "SELECT id, name, type, step_id, sha256, git_tree_sha FROM artifacts"
            " WHERE scope_id=? AND producer_session=? ORDER BY id DESC LIMIT ?",
            (scope_id, child_session, CAPSULE_DELIVERABLES_MAX),
        ).fetchall()
    except sqlite3.Error:
        return []
    for r in rows:
        out.append({
            "artifact_id": int(r["id"] or 0),
            "name": str(r["name"] or "")[:160],
            "type": str(r["type"] or "")[:40],
            "step_id": int(r["step_id"] or 0),
            "sha256": str(r["sha256"] or "")[:64],
            "git_tree_sha": str(r["git_tree_sha"] or "")[:64],
        })
    return out


def _member_posts(conn: sqlite3.Connection, scope_id: str, child_session: str) -> list[dict[str, Any]]:
    """The member's most recent bus posts — the text half of the digest when the host has none."""
    if not (scope_id and child_session):
        return []
    try:
        rows = conn.execute(
            "SELECT kind, body, ts FROM messages WHERE scope_id=? AND sender_session=? ORDER BY id DESC LIMIT ?",
            (scope_id, child_session, CAPSULE_POSTS_MAX),
        ).fetchall()
    except sqlite3.Error:
        return []
    out: list[dict[str, Any]] = []
    for r in reversed(rows):
        out.append({
            "kind": str(r["kind"] or "info")[:32],
            "text": " ".join(str(r["body"] or "").split())[:CAPSULE_TURN_CHARS],
            "ts": float(r["ts"] or 0.0),
        })
    return out


def _member_step_rows(conn: sqlite3.Connection, scope_id: str, child_session: str) -> list[dict[str, Any]]:
    try:
        rows = conn.execute(
            "SELECT step_id, name, status FROM steps WHERE scope_id=? AND child_session=? ORDER BY step_id ASC LIMIT 32",
            (scope_id, child_session),
        ).fetchall()
    except sqlite3.Error:
        return []
    return [
        {"step_id": int(r["step_id"] or 0), "name": str(r["name"] or "")[:120], "status": str(r["status"] or "")}
        for r in rows
    ]


def _capsule_json(capsule: dict[str, Any]) -> str:
    """Serialize a capsule within ``CAPSULE_MAX_BYTES``, shedding previews before facts."""
    def _dump(obj: dict[str, Any]) -> str:
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)

    text = _dump(capsule)
    if len(text.encode("utf-8")) <= CAPSULE_MAX_BYTES:
        return text
    trimmed = dict(capsule)
    trimmed["members"] = [
        {k: v for k, v in m.items() if k not in ("deliverables", "steps")}
        for m in (capsule.get("members") or [])
        if isinstance(m, dict)
    ]
    trimmed["truncated"] = True
    text = _dump(trimmed)
    if len(text.encode("utf-8")) <= CAPSULE_MAX_BYTES:
        return text
    return _dump({"v": CAPSULE_VERSION, "scope_id": capsule.get("scope_id"), "truncated": True})


def build_close_capsules(
    conn: sqlite3.Connection,
    scopes: list[dict[str, Any]],
    *,
    verified_by_scope: dict[str, bool] | None = None,
    summary_by_scope: dict[str, str] | None = None,
    closed_by: str = "",
    captured_ts: float | None = None,
    state_db: str = "",
) -> dict[str, dict[str, Any]]:
    """Snapshot final per-member telemetry and a compact digest for every scope in ``scopes``.

    One host-store read serves every member of every scope, so cancelling a deep tree is still one
    bounded read. Never raises: a scope with no roster still gets a capsule (totals of zero), and an
    unreadable host store degrades each member to roster-only facts with ``source='roster'``.
    """
    now = float(captured_ts or _b._now())
    targets: list[dict[str, Any]] = [s for s in (scopes or []) if isinstance(s, dict) and str(s.get("scope_id") or "").strip()]
    if not targets:
        return {}
    roster: dict[str, list[Any]] = {}
    sessions: list[str] = []
    for sc in targets:
        sid = str(sc["scope_id"])
        try:
            rows = list(
                conn.execute(
                    "SELECT child_session, tip_session_id, role_name, role_profile, model, state,"
                    " started_ts, stopped_ts, last_seen_ts, subagent_id FROM roster WHERE scope_id=? ORDER BY started_ts ASC LIMIT ?",
                    (sid, CAPSULE_MEMBERS_MAX),
                ).fetchall()
            )
        except sqlite3.Error:
            rows = []
        roster[sid] = rows
        for r in rows:
            for val in (r["child_session"], r["tip_session_id"]):
                clean = str(val or "").strip()
                if clean and clean not in sessions:
                    sessions.append(clean)
        owner = str(sc.get("owner_session") or "").strip()
        if owner and owner not in sessions:
            sessions.append(owner)
    usage = _read_host_member_usage(sessions, state_db=state_db, conn=conn)
    out: dict[str, dict[str, Any]] = {}
    for sc in targets:
        sid = str(sc["scope_id"])
        root_id = str(sc.get("root_swarm_id") or sid)
        try:
            out[sid] = _build_one_capsule(
                conn,
                sc,
                root_id=root_id,
                roster_rows=roster.get(sid) or [],
                usage=usage,
                verified=bool((verified_by_scope or {}).get(sid, False)),
                summary=str((summary_by_scope or {}).get(sid) or sc.get("summary") or ""),
                closed_by=str(closed_by or sc.get("closed_by") or ""),
                captured_ts=now,
            )
        except Exception:
            out[sid] = {
                "v": CAPSULE_VERSION,
                "scope_id": sid,
                "root_swarm_id": root_id,
                "captured_ts": now,
                "totals": {"cost_usd": 0.0, "total_tokens": 0, "members": 0, "calls": 0},
                "members": [],
            }
    return out


def _build_one_capsule(
    conn: sqlite3.Connection,
    scope: dict[str, Any],
    *,
    root_id: str,
    roster_rows: list[Any],
    usage: dict[str, dict[str, Any]],
    verified: bool,
    summary: str,
    closed_by: str,
    captured_ts: float,
) -> dict[str, Any]:
    sid = str(scope.get("scope_id") or "")
    totals = {
        "input_tokens": 0,
        "cached_tokens": 0,
        "cache_write_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "total_tokens": 0,
        "calls": 0,
        "tool_calls": 0,
        "turns": 0,
        "cost_usd": 0.0,
        "cost_status": "unknown",
        "members": 0,
    }
    members: list[dict[str, Any]] = []
    member_digest: dict[str, dict[str, Any]] = {}
    # Wave 29.0: per-seat FinOps forensics already persisted in runtime_kv scope_metrics.
    forensics: dict[str, Any] = {}
    try:
        fx_fn = getattr(_b, "finops_scope_report", None)
        if callable(fx_fn):
            forensics = dict(fx_fn(conn, sid) or {})
    except Exception:
        forensics = {}
    fx_seats = forensics.get("by_session") if isinstance(forensics.get("by_session"), Mapping) else {}
    for r in roster_rows:
        cs = str(r["child_session"] or "").strip()
        tip = str(r["tip_session_id"] or "").strip()
        if not cs:
            continue
        u = usage.get(cs) or (usage.get(tip) if tip else None) or {}
        fx_m = fx_seats.get(cs) if isinstance(fx_seats, Mapping) else {}
        fx_m = fx_m if isinstance(fx_m, Mapping) else {}
        deliverables = _member_deliverables(conn, sid, cs)
        posts = _member_posts(conn, sid, cs)
        step_rows = _member_step_rows(conn, sid, cs)
        turns = list(u.get("turns") or [])
        input_tokens = int(_session_usage_value(u, "input_tokens")) or int(fx_m.get("tokens_in") or 0)
        cached_tokens = int(_session_usage_value(u, "cache_read_tokens", "cached_tokens")) or int(fx_m.get("cache_read") or 0)
        cache_write_tokens = int(_session_usage_value(u, "cache_write_tokens")) or int(fx_m.get("cache_write") or 0)
        output_tokens = int(_session_usage_value(u, "output_tokens")) or int(fx_m.get("tokens_out") or 0)
        reasoning_tokens = int(_session_usage_value(u, "reasoning_tokens")) or int(fx_m.get("reasoning_tokens") or 0)
        calls = int(_session_usage_value(u, "api_call_count", "calls"))
        tool_calls = int(_session_usage_value(u, "tool_call_count", "tool_calls"))
        cost_usd = round(_session_usage_value(u, "estimated_cost_usd", "cost_usd"), 6)
        m_cost_status = "priced" if cost_usd > 0.0 else "unknown"
        if cost_usd <= 0.0 and fx_m:
            fx_rep = float(fx_m.get("reported_cost_usd") or 0.0)
            fx_est = float(fx_m.get("estimated_api_equiv_usd") or 0.0)
            if fx_rep > 0.0:
                cost_usd = round(fx_rep, 6)
                m_cost_status = "priced"
            elif fx_est > 0.0:
                cost_usd = round(fx_est, 6)
                m_cost_status = "estimated"
        turns_total = int(u.get("turns_total") or len(turns) or len(posts))
        model = str(u.get("model") or r["model"] or "").strip()[:120]
        total_tokens = input_tokens + cached_tokens + cache_write_tokens + output_tokens
        member_digest[cs] = {
            "turns": turns,
            "posts": posts,
            "steps": step_rows,
            "turns_total": turns_total,
            "deliverables": deliverables,
            "verdicts": {"pass": 0, "fail": 0},
            "captured_ts": captured_ts,
        }
        members.append({
            "session": cs,
            "tip_session_id": tip,
            "role": str(r["role_name"] or "agent")[:80],
            "role_profile": str(r["role_profile"] or "")[:40],
            "model": model,
            "state": str(r["state"] or ""),
            "started_ts": float(r["started_ts"] or 0.0),
            "stopped_ts": float(r["stopped_ts"]) if r["stopped_ts"] else None,
            "input_tokens": input_tokens,
            "cached_tokens": cached_tokens,
            "cache_write_tokens": cache_write_tokens,
            "output_tokens": output_tokens,
            "reasoning_tokens": reasoning_tokens,
            "total_tokens": total_tokens,
            "calls": calls,
            "tool_calls": tool_calls,
            "turns": turns_total,
            "cost_usd": cost_usd,
            "cost_status": m_cost_status,
            "forensics": dict(fx_m),
            "source": "state_db" if u else ("forensics" if fx_m else "roster"),
            "deliverables": [
                {"name": d["name"], "type": d["type"], "step_id": d["step_id"], "sha256": d["sha256"]}
                for d in deliverables[:8]
            ],
            "steps": [{"step_id": s["step_id"], "status": s["status"]} for s in step_rows[:12]],
        })
        totals["input_tokens"] += input_tokens
        totals["cached_tokens"] += cached_tokens
        totals["cache_write_tokens"] += cache_write_tokens
        totals["output_tokens"] += output_tokens
        totals["reasoning_tokens"] += reasoning_tokens
        totals["total_tokens"] += total_tokens
        totals["calls"] += calls
        totals["tool_calls"] += tool_calls
        totals["turns"] += turns_total
        totals["cost_usd"] = round(float(totals["cost_usd"]) + cost_usd, 6)
        if m_cost_status == "priced":
            totals["cost_status"] = "priced"
        elif m_cost_status == "estimated" and totals["cost_status"] != "priced":
            totals["cost_status"] = "estimated"
    totals["members"] = len(members)
    fx_tot: Mapping[str, Any] = forensics.get("totals") if isinstance(forensics.get("totals"), Mapping) else {}
    totals["reported_cost_usd"] = round(float(fx_tot.get("reported_cost_usd") or 0.0), 6)
    totals["estimated_api_equiv_usd"] = round(float(fx_tot.get("estimated_api_equiv_usd") or 0.0), 6)
    if float(totals["cost_usd"] or 0.0) <= 0.0:
        if totals["reported_cost_usd"] > 0.0:
            totals["cost_usd"] = totals["reported_cost_usd"]
            totals["cost_status"] = "priced"
        elif totals["estimated_api_equiv_usd"] > 0.0:
            totals["cost_usd"] = totals["estimated_api_equiv_usd"]
            totals["cost_status"] = "estimated"
    totals["domain_tool_calls"] = int(fx_tot.get("domain_tool_calls") or 0)
    totals["protocol_tool_calls"] = int(fx_tot.get("protocol_tool_calls") or 0)
    totals["protocol_rejections_count"] = int(fx_tot.get("protocol_rejections_count") or 0)
    totals["wall_active_s"] = round(float(fx_tot.get("wall_active_s") or 0.0), 3)
    totals["resumption_idle_gap_s"] = round(float(fx_tot.get("resumption_idle_gap_s") or 0.0), 3)
    totals["orchestration_overhead_ratio"] = round(float(fx_tot.get("orchestration_overhead_ratio") or 0.0), 6)

    step_counts: dict[str, int] = {}
    try:
        for row in conn.execute(
            "SELECT status, COUNT(*) AS n FROM steps WHERE scope_id=? GROUP BY status", (sid,)
        ).fetchall():
            step_counts[str(row["status"] or "unknown")] = int(row["n"] or 0)
    except sqlite3.Error:
        step_counts = {}
    verdicts = {"pass": 0, "fail": 0, "converged_reviews": 0}
    try:
        vsum = _b.scope_verification_summary(conn, sid)
        verdicts["pass"] = len(vsum.get("judge_pass_steps") or [])
        verdicts["converged_reviews"] = len(vsum.get("converged_review_ids") or [])
        verdicts["fail"] = len(vsum.get("skipped_writer_steps") or [])
    except Exception:
        pass
    artifact_count = 0
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM artifacts WHERE scope_id IN (SELECT scope_id FROM scopes WHERE root_swarm_id=?)",
            (root_id,),
        ).fetchone()
        artifact_count = int((row[0] if row is not None else 0) or 0)
    except sqlite3.Error:
        artifact_count = 0
    git_base = ""
    try:
        row = conn.execute(
            "SELECT git_base_sha FROM steps WHERE scope_id IN (SELECT scope_id FROM scopes WHERE root_swarm_id=?)"
            " AND COALESCE(git_base_sha, '')!='' ORDER BY step_id ASC LIMIT 1",
            (root_id,),
        ).fetchone()
        git_base = str((row[0] if row is not None else "") or "")
    except sqlite3.Error:
        git_base = ""
    flat_summary = " ".join(str(summary or "").split())
    return {
        "v": CAPSULE_VERSION,
        "schema": 9,
        "scope_id": sid,
        "root_swarm_id": root_id,
        "owner_session": str(scope.get("owner_session") or ""),
        "state": str(scope.get("state") or "closed"),
        "closed_by": str(closed_by or ""),
        "closed_ts": captured_ts,
        "verified": bool(verified),
        "summary": flat_summary[:CAPSULE_SUMMARY_MAX_CHARS],
        "summary_digest": hashlib.sha256(flat_summary.encode("utf-8", errors="replace")).hexdigest() if flat_summary else "",
        "totals": totals,
        "members": members,
        "steps": step_counts,
        "verdicts": verdicts,
        "artifacts": artifact_count,
        "forensics": forensics,
        "git": {
            "base_sha": git_base,
            "integrate_branch": f"swarm/{sid}/integrate",
        },
        "captured_ts": captured_ts,
        "member_digest": member_digest,
    }


def write_close_capsule(conn: sqlite3.Connection, capsule: dict[str, Any], *, capture_digest: bool = True) -> int:
    """Persist one capsule: ``member_snapshots`` rows plus ``scopes.close_capsule_json``.

    Must be called inside the caller's transaction (close/cancel), so the capsule and the closed
    state land atomically. Returns the number of snapshot rows written.
    """
    if not isinstance(capsule, dict):
        return 0
    sid = str(capsule.get("scope_id") or "").strip()
    if not sid:
        return 0
    root_id = str(capsule.get("root_swarm_id") or sid)
    captured = float(capsule.get("captured_ts") or _b._now())
    wrote = 0
    digests_raw = capsule.get("member_digest")
    digests: dict[str, Any] = digests_raw if isinstance(digests_raw, dict) else {}
    for m in capsule.get("members") or []:
        if not isinstance(m, dict):
            continue
        cs = str(m.get("session") or "").strip()
        if not cs:
            continue
        raw_digest = digests.get(cs)
        digest = dict(raw_digest) if isinstance(raw_digest, dict) else {}
        if not capture_digest:
            digest = {}
        try:
            conn.execute(
                "INSERT OR REPLACE INTO member_snapshots(scope_id, child_session, root_swarm_id, tip_session_id,"
                " role_name, role_profile, model, input_tokens, cached_tokens, cache_write_tokens, output_tokens,"
                " reasoning_tokens, calls, tool_calls, cost_usd, turns, deliverables_json, digest_json, source,"
                " started_ts, stopped_ts, captured_ts)"
                " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    sid, cs, root_id, str(m.get("tip_session_id") or ""),
                    str(m.get("role") or "")[:80], str(m.get("role_profile") or "")[:40], str(m.get("model") or "")[:120],
                    int(m.get("input_tokens") or 0), int(m.get("cached_tokens") or 0), int(m.get("cache_write_tokens") or 0),
                    int(m.get("output_tokens") or 0), int(m.get("reasoning_tokens") or 0),
                    int(m.get("calls") or 0), int(m.get("tool_calls") or 0), float(m.get("cost_usd") or 0.0),
                    int(m.get("turns") or 0),
                    json.dumps(m.get("deliverables") or [], ensure_ascii=False, default=str),
                    json.dumps(digest, ensure_ascii=False, default=str),
                    str(m.get("source") or ""),
                    float(m.get("started_ts") or captured),
                    float(m["stopped_ts"]) if m.get("stopped_ts") is not None else captured,
                    captured,
                ),
            )
            wrote += 1
        except sqlite3.Error as exc:
            _scopes_log.warning("write_close_capsule member_snapshots insert failed (scope=%s session=%s): %s", sid, cs, exc)
            continue
    payload = {k: v for k, v in capsule.items() if k != "member_digest"}
    try:
        conn.execute("UPDATE scopes SET close_capsule_json=? WHERE scope_id=?", (_capsule_json(payload), sid))
    except sqlite3.Error as exc:
        _scopes_log.warning("write_close_capsule scopes update failed (scope=%s): %s", sid, exc)
    return wrote


def scope_close_capsule(conn: sqlite3.Connection, scope_id: str) -> dict[str, Any]:
    """Read one scope's close capsule (empty dict when the scope never closed or has none)."""
    sid = str(scope_id or "").strip()
    if not sid:
        return {}
    try:
        row = conn.execute("SELECT close_capsule_json FROM scopes WHERE scope_id=?", (sid,)).fetchone()
    except sqlite3.Error:
        return {}
    raw = str((row[0] if row is not None else "") or "").strip()
    if not raw or raw == "{}":
        return {}
    try:
        cap = json.loads(raw)
    except Exception:
        return {}
    return cap if isinstance(cap, dict) else {}


def capsule_member_snapshots(conn: sqlite3.Connection, root_id: str) -> list[dict[str, Any]]:
    """Return every ``member_snapshots`` row for a room (all scopes of ``root_id``)."""
    rid = str(root_id or "").strip()
    if not rid:
        return []
    try:
        rows = conn.execute(
            "SELECT * FROM member_snapshots WHERE root_swarm_id=? OR scope_id IN"
            " (SELECT scope_id FROM scopes WHERE root_swarm_id=?) ORDER BY captured_ts DESC",
            (rid, rid),
        ).fetchall()
    except sqlite3.Error:
        return []
    return [dict(r) for r in rows]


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


def _is_non_deliverable_step_for_close(step: Mapping[str, Any]) -> bool:
    """True for coordinator/lead bookkeeping or read-only judge/critic lanes (not deliverable work)."""
    role_raw = str(step.get("role_profile") or "coder").strip().lower()
    try:
        if _b._policies.is_coordinator_role(role_raw):
            return True
        prof = _b._policies.resolve_role_profile(role_raw)
        return bool(prof.can_judge and not prof.allow_write_by_default)
    except Exception:
        return False


def _compute_close_verified(
    conn: sqlite3.Connection,
    scope_id: str,
    scope: Mapping[str, Any],
    steps: list[dict[str, Any]],
    *,
    open_steps: list[dict[str, Any]],
    unverified_done: list[dict[str, Any]],
    skipped_writers: list[dict[str, Any]],
    eff_closed_by: str,
    child_unverified: bool = False,
    pre_force_verified: bool | None = None,
) -> bool:
    """Compute truthful close verification from active deliverable steps and fresh independent verdicts.

    Never blanks ``verified`` to ``False`` merely because ``force=True`` was passed or superseded
    judge/bookkeeping steps were skipped/cancelled/frozen — while staying strictly fail-closed
    whenever any deliverable step is unfinished/failed, skipped with an unverified delta, has a
    FAIL verdict, or lacks required independent verification.
    """
    if eff_closed_by.strip().lower() in _b.CANCELLED_CLOSED_BY:
        return False
    if pre_force_verified is False:
        return False
    if skipped_writers or child_unverified:
        return False

    by_id = {int(st["step_id"]): st for st in steps if st.get("step_id") is not None}
    for ost in open_steps:
        st_row = by_id.get(int(ost.get("step_id") or 0))
        if st_row is None or not _is_non_deliverable_step_for_close(st_row):
            return False

    qa_fn = getattr(_b, "scope_qa_gate", None)
    if callable(qa_fn):
        try:
            qa_res = qa_fn(conn, scope_id, include_descendants=True) or {}
            if isinstance(qa_res, dict) and qa_res.get("ok") is False:
                return False
        except Exception:
            return False

    is_root = not scope.get("parent_scope_id")
    if is_root:
        vsum_fn = getattr(_b, "scope_verification_summary", None)
        if callable(vsum_fn):
            try:
                vsum = vsum_fn(conn, scope_id, include_descendants=True) or {}
            except Exception:
                return False
            if (
                isinstance(vsum, dict)
                and vsum.get("has_writer_steps")
                and not (vsum.get("has_judge_pass") or vsum.get("has_converged_review"))
            ):
                return False

    step_qa_fn = getattr(_b, "step_qa_gate", None)
    for u in unverified_done:
        st_row = by_id.get(int(u.get("step_id") or 0))
        if st_row is None:
            return False
        if _is_non_deliverable_step_for_close(st_row):
            continue
        # Allow a done writer whose gate_eval failed on evidence_cmd ONLY when step_qa_gate
        # explicitly confirmed a fresh independent PASS verdict for its current attempt.
        if callable(step_qa_fn):
            try:
                sq = step_qa_fn(conn, scope_id, st_row) or {}
            except Exception:
                return False
            if sq.get("applicable") and sq.get("ok") is True and sq.get("verdict_ok") is True:
                continue
        return False

    return True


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
        cur_state_c = str(scope.get("state") or "open").strip().lower()
        cur_cb_c = str(scope.get("closed_by") or "").strip().lower()
        if scope["closed_ts"] or cur_state_c in ("closed", "cancelled", "canceled"):
            is_canc = cur_state_c in ("cancelled", "canceled") or cur_cb_c in _b.CANCELLED_CLOSED_BY
            local_sess = _scope_member_sessions(conn, [scope_id])
            conn.execute("UPDATE scopes SET watchdog_muted=1 WHERE scope_id=? AND COALESCE(watchdog_muted, 0)=0", (scope_id,))
            return {"ok": True, "closed": True, "already": True, "cancelled": is_canc, "scope_id": scope_id,
                    "scope_ids": [scope_id], "session_ids": local_sess,
                    "closed_ts": float(scope["closed_ts"] or 0.0), "closed_by": scope["closed_by"] or "", "summary": scope["summary"] or ""}
        child_scope_ids: list[str] = []
        child_session_ids: list[str] = []
        child_unverified = False
        open_children = [str(r["scope_id"]) for r in conn.execute(
            "SELECT scope_id FROM scopes WHERE parent_scope_id=? AND state NOT IN ('closed', 'cancelled', 'canceled') AND closed_ts IS NULL ORDER BY created_ts ASC", (scope_id,),
        ).fetchall()]
        if open_children:
            if not force:
                return {"ok": False, "closed": False, "scope_id": scope_id, "open_children": open_children, "error": "scope has open child scopes"}
            for cid in open_children:
                cres = scope_close(conn, cid, closed_by, force=True)
                child_scope_ids.extend(cres.get("scope_ids") or [cid])
                child_session_ids.extend(cres.get("session_ids") or [])
                if not cres.get("verified"):
                    child_unverified = True
        steps = _b.step_list(conn, scope_id)
        open_steps, unverified_done, auto_placeholders = [], [], []
        for st in steps:
            status = st["status"] or "pending"
            if status in ("skipped", "cancelled", "canceled"):
                continue
            if status == "pending" and not str(st.get("child_session") or "").strip() and int(st.get("attempt") or 0) <= 1 and not st.get("started_ts"):
                st_pkt = _b._parse_meta(st.get("work_packet_json"))
                if st_pkt.get("auto_placeholder"):
                    auto_placeholders.append(int(st["step_id"]))
                    continue
            ev = _b.gate_eval(conn, scope_id, int(st["step_id"]))
            if status in _b.STEP_OPEN or status in ("failed", "blocked"):
                open_steps.append({"step_id": int(st["step_id"]), "name": st["name"], "status": status, "gate_ok": ev["ok"], "reason": ev.get("reason", "")})
            elif status == "done" and not ev["ok"]:
                unverified_done.append({"step_id": int(st["step_id"]), "name": st["name"], "reason": ev.get("reason", "")})
        skipped_writers = _skipped_writer_blocks(conn, scope_id, steps)
        unverified = [*unverified_done, *skipped_writers]
        if not force and (open_steps or unverified):
            return {"ok": False, "closed": False, "scope_id": scope_id, "open": open_steps, "unverified": unverified,
                    "skipped_writers": skipped_writers, "error": "scope has non-terminal or unverified steps"}
        eff_closed_by = closed_by or ""
        verified = _compute_close_verified(
            conn,
            scope_id,
            scope,
            steps,
            open_steps=open_steps,
            unverified_done=unverified_done,
            skipped_writers=skipped_writers,
            eff_closed_by=eff_closed_by,
            child_unverified=child_unverified,
            pre_force_verified=pre_force_verified,
        )
        if force and not scope.get("parent_scope_id") and not verified:
            if eff_closed_by.strip().lower() not in _b.CANCELLED_CLOSED_BY:
                eff_closed_by = "forced"
        now, resolver = _b._now(), (eff_closed_by or "scope_closed")
        if force:
            ph_nt = ",".join("?" * len(_b.STEP_NON_TERMINAL))
            conn.execute(
                f"UPDATE steps SET status='skipped', ended_ts=COALESCE(ended_ts, ?) WHERE scope_id=? AND status IN ({ph_nt})",
                (now, scope_id, *_b.STEP_NON_TERMINAL),
            )
            steps = _b.step_list(conn, scope_id)
        elif auto_placeholders:
            ph_ap = ",".join("?" * len(auto_placeholders))
            for ap_row in conn.execute(
                f"SELECT step_id, work_packet_json FROM steps WHERE scope_id=? AND step_id IN ({ph_ap})",
                (scope_id, *auto_placeholders),
            ).fetchall():
                ap_pkt = _b._parse_meta(ap_row["work_packet_json"])
                ap_pkt["auto_superseded"] = True
                conn.execute(
                    "UPDATE steps SET status='skipped', ended_ts=COALESCE(ended_ts, ?), work_packet_json=? WHERE scope_id=? AND step_id=?",
                    (now, json.dumps(ap_pkt, ensure_ascii=False), scope_id, int(ap_row["step_id"])),
                )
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
        # v9: freeze the final per-member telemetry and digest into the swarm DB *before* the
        # roster is retired, so the capsule describes the members as they finished. Best-effort:
        # a capsule failure must never block a close, and the host read is bounded and read-only.
        capsules: dict[str, dict[str, Any]] = {}
        try:
            capsules = build_close_capsules(
                conn,
                [{**scope, "state": "closed"}],
                verified_by_scope={scope_id: verified},
                summary_by_scope={scope_id: final_summary},
                closed_by=eff_closed_by,
                captured_ts=now,
            )
            for cap in capsules.values():
                write_close_capsule(conn, cap)
        except Exception:
            capsules = {}
        close_roster_state = _b.STATE_RETIRED if eff_closed_by.strip().lower() in _b.CANCELLED_CLOSED_BY else _b.STATE_DORMANT
        conn.execute(
            "UPDATE roster SET state=?, pending_wake=0, stopped_ts=?, last_seen_ts=? WHERE scope_id=? AND state!='retired'",
            (close_roster_state, now, now, scope_id),
        )
        rel_rows = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=?", (scope_id,)).fetchall()
        conn.execute("DELETE FROM claims WHERE scope_id=?", (scope_id,))
        for rr in rel_rows:
            _b._log_claim_history(conn, scope_id, str(rr["item"]), holder_session=str(rr["holder_session"] or ""), action="release", actor_session="scope_closed", lease_gen=int(rr["lease_gen"] or 1), ts=now, expires_ts=float(rr["expires_ts"] or 0.0))
        conn.execute("UPDATE scopes SET state='closed', closed_ts=?, closed_by=?, summary=?, watchdog_muted=1 WHERE scope_id=?", (now, eff_closed_by, final_summary, scope_id))
        _sync_watchdog_muted_json(conn, scope_id, True)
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
                "capsule_members": len((capsules.get(scope_id) or {}).get("members") or []) if capsules else 0,
                "capsule_ts": (capsules.get(scope_id) or {}).get("captured_ts") if capsules else None,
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
        _fire_scope_hooks("post_close", conn, scope_id=scope_id, result=res, cancelled=False)
    return res

def scope_cancel(conn: sqlite3.Connection, scope_id: str, *, reason: str = "cancelled", force: bool = False) -> dict[str, Any]:
    """Atomically cancel and close scope + descendants, skip non-done steps, resolve all escalations, retire roster, clear claims, mute watchdog."""
    clean_reason = (reason or "cancelled").strip()[:1000]
    def _op() -> dict[str, Any]:
        scope = scope_get(conn, scope_id)
        if scope is None:
            raise ValueError(f"no such scope {scope_id!r}")
        cur_sc_st = str(scope.get("state") or "open").strip().lower()
        cur_sc_cb = str(scope.get("closed_by") or "").strip().lower()
        if cur_sc_st == "closed" and cur_sc_cb not in _b.CANCELLED_CLOSED_BY:
            # GBA-05: Never overwrite an already-verified closed scope with cancelled, even when force=True.
            return {
                "ok": False, "already_closed": True, "cancelled": False, "closed": True,
                "error_code": "already_closed",
                "error": f"scope {scope_id!r} is already closed (closed_by={scope.get('closed_by') or ''!r}); refusing to overwrite with cancel",
                "scope_id": scope_id,
                "closed_by": str(scope.get("closed_by") or ""),
            }
        if (cur_sc_st in ("cancelled", "canceled") or scope.get("closed_ts")) and not force:
            if cur_sc_st in ("cancelled", "canceled") or cur_sc_cb in _b.CANCELLED_CLOSED_BY:
                return {
                    "ok": True, "already": True, "cancelled": True, "closed": True, "scope_id": scope_id,
                    "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
                    "reason": clean_reason, "scope_ids": [scope_id], "session_ids": _scope_member_sessions(conn, [scope_id]),
                    "skipped_steps": 0, "resolved_escalations": 0, "retired_members": 0,
                    "capsule_scopes": 0, "capsule_members": 0,
                }
            return {
                "ok": False, "already_closed": True, "cancelled": False, "closed": True,
                "error_code": "already_closed",
                "error": f"scope {scope_id!r} is already closed (closed_by={scope.get('closed_by') or ''!r}); refusing to overwrite with cancel",
                "scope_id": scope_id,
                "closed_by": str(scope.get("closed_by") or ""),
            }
        desc = _b._scope_descendants_bottom_up(conn, scope_id)
        target_scopes = list(dict.fromkeys([*[str(d["scope_id"]) for d in desc], scope_id]))
        session_ids = _scope_member_sessions(conn, target_scopes)
        now = _b._now()
        # v9: a cancel is a close for archiving purposes — freeze per-member telemetry + digest for
        # every scope in the tree before the roster is retired, in one bounded host read.
        capsules: dict[str, dict[str, Any]] = {}
        try:
            scope_rows = [scope_get(conn, tid) or {"scope_id": tid, "root_swarm_id": scope.get("root_swarm_id")} for tid in target_scopes]
            capsules = build_close_capsules(
                conn,
                scope_rows,
                verified_by_scope={tid: False for tid in target_scopes},
                summary_by_scope={tid: clean_reason for tid in target_scopes},
                closed_by="cancelled",
                captured_ts=now,
            )
            for cap in capsules.values():
                write_close_capsule(conn, cap)
        except Exception:
            capsules = {}
        ph = ",".join("?" * len(target_scopes))
        ph_nt = ",".join("?" * len(_b.STEP_NON_TERMINAL))
        skipped_steps = 0
        for st in conn.execute(
            f"SELECT scope_id, step_id, status, work_packet_json, escalation_json FROM steps"
            f" WHERE scope_id IN ({ph}) AND status IN ({ph_nt})",
            (*target_scopes, *_b.STEP_NON_TERMINAL),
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
            f"UPDATE scopes SET state='cancelled', closed_ts=COALESCE(closed_ts, ?),"
            f" closed_by='cancelled',"
            f" watchdog_muted=1, summary=CASE WHEN summary='' THEN ? ELSE summary END"
            f" WHERE scope_id IN ({ph})",
            (now, clean_reason, *target_scopes),
        )
        for tid in target_scopes:
            _sync_watchdog_muted_json(conn, tid, True)
            scope_patch_loop_spec(
                conn,
                tid,
                {"user_stopped": True, "user_stopped_reason": clean_reason, "suspended": True, "suspended_ts": now},
            )
        return {
            "ok": True, "cancelled": True, "closed": True, "scope_id": scope_id,
            "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
            "reason": clean_reason, "scope_ids": target_scopes, "session_ids": session_ids,
            "skipped_steps": skipped_steps, "resolved_escalations": resolved_esc, "retired_members": retired_members,
            "capsule_scopes": len(capsules),
            "capsule_members": sum(len((c or {}).get("members") or []) for c in capsules.values()),
        }
    res = _b._run_immediate(conn, _op)
    if not res.get("ok", True) or res.get("already"):
        return res
    for sid in (res.get("scope_ids") or [scope_id]):
        _set_closing_mark(conn, sid, False)
    r_id = str(res.get("root_swarm_id") or scope_id)
    root_own = _scope_root_owner(conn, scope_id)
    _b._partition_sync_close(conn, scope_id, r_id, root_own, state="cancelled")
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
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        except Exception:
            pass
    _fire_scope_hooks("post_cancel", conn, scope_id=scope_id, result=res, cancelled=True)
    return res
