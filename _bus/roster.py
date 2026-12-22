"""Swarm bus submodule: roster."""
from __future__ import annotations

import json, os, re, sqlite3
from pathlib import Path
from typing import Any

from ._ref import bus_ref as _b
from .pool import STATE_ACTIVE, STATE_DORMANT, STATE_ERROR, STATE_IDLE, STATE_SLEEPING, STATE_WAITING

def member_row(conn: sqlite3.Connection, scope_id: str, session_id: str) -> dict[str, Any] | None:
    if not (scope_id and session_id):
        return None
    row = conn.execute(
        "SELECT * FROM roster WHERE scope_id=? AND (child_session=? OR (tip_session_id!='' AND tip_session_id=?)) LIMIT 1",
        (scope_id, session_id, session_id),
    ).fetchone()
    return dict(row) if row else None

roster_row = member_row

roster_find_by_session = member_row

def roster_find_in_tree(conn: sqlite3.Connection, root_swarm_id: str, session_id: str) -> dict[str, Any] | None:
    if not (root_swarm_id and session_id):
        return None
    row = conn.execute(
        "SELECT r.* FROM roster r JOIN scopes s ON r.scope_id=s.scope_id"
        " WHERE s.root_swarm_id=? AND (r.child_session=? OR (r.tip_session_id!='' AND r.tip_session_id=?))"
        " ORDER BY (r.state!='retired') DESC, r.started_ts DESC LIMIT 1",
        (root_swarm_id, session_id, session_id),
    ).fetchone()
    return dict(row) if row else None

def roster_update_tip(conn: sqlite3.Connection, session_id: str, new_tip: str, *, bump_compaction: bool = False) -> int:
    if not (session_id and new_tip):
        return 0
    sql = ("UPDATE roster SET tip_session_id=?" + (", compaction_count=compaction_count+1" if bump_compaction else "")
           + ", last_seen_ts=? WHERE child_session=? OR (tip_session_id!='' AND tip_session_id=?)")
    n = int(_b._run_immediate(conn, lambda: int(conn.execute(sql, (new_tip, _b._now(), session_id, session_id)).rowcount or 0)))
    if n > 0 and _b._partition_context_for_conn(conn) is not None:
        r = conn.execute("SELECT scope_id, child_session FROM roster WHERE tip_session_id=? ORDER BY last_seen_ts DESC LIMIT 1", (new_tip,)).fetchone()
        if r is not None:
            m = member_row(conn, str(r["scope_id"]), str(r["child_session"]))
            _b._partition_sync_member(conn, str(r["scope_id"]), m)
    return n

def roster_list(conn: sqlite3.Connection, scope_id: str) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM roster WHERE scope_id=? ORDER BY started_ts ASC", (scope_id,)).fetchall()]

roster = roster_list

def roster_try_reserve_spawn(
    conn: sqlite3.Connection, scope_id: str, role_name: str, role_profile: str, placeholder_session: str,
    *, parent_session: str = "", ephemeral: bool | int = False, allowed_paths: Any = None, max_members: int | None = None,
) -> tuple[bool, dict[str, Any] | None, str]:
    """Atomically check open scope, active role_name uniqueness, and budget, reserving a spawning slot."""
    if not placeholder_session:
        raise ValueError("placeholder_session is required")
    clean_name = (role_name or "").strip()[:128]
    prof = (role_profile or "coder").strip().lower()
    paths_s = _b._to_json(list(allowed_paths) if isinstance(allowed_paths, (list, tuple, set)) else (allowed_paths or []), "[]")
    def _op() -> tuple[bool, dict[str, Any] | None, str]:
        scope = _b.scope_get(conn, scope_id)
        if scope is None or scope.get("state") != "open" or scope.get("closed_ts"):
            return False, None, f"scope {scope_id!r} is not open"
        if clean_name:
            existing = conn.execute("SELECT * FROM roster WHERE scope_id=? AND lower(role_name)=lower(?) AND state!='retired' LIMIT 1", (scope_id, clean_name)).fetchone()
            if existing is not None:
                return False, dict(existing), "exists"
        bud = _b._budget_snapshot(conn, str(scope["root_swarm_id"]), scope_id, max_members_override=max_members)
        if not bud["ok"]:
            return False, None, f"member budget reached ({bud['tree_live']}/{bud['tree_cap']})"
        now, pid = _b._now(), os.getpid()
        conn.execute(
            "INSERT INTO roster(scope_id, child_session, role_name, role_profile, parent_session, ephemeral, state,"
            " channels, started_ts, last_seen_ts, tip_session_id, allowed_paths_json, owner_pid, boot_epoch_id, orphaned)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, '*', ?, ?, ?, ?, ?, ?, 0)",
            (scope_id, placeholder_session, clean_name, prof, parent_session or "", 1 if ephemeral else 0, _b.STATE_SPAWNING, now, now, placeholder_session, paths_s, pid, _b.BOOT_EPOCH_ID),
        )
        conn.execute("INSERT OR IGNORE INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, ?, '*', COALESCE((SELECT MAX(id) FROM messages WHERE scope_id=?), 0))",
                     (scope_id, placeholder_session, scope_id))
        return True, member_row(conn, scope_id, placeholder_session), "reserved"
    return _b._run_immediate(conn, _op)

def _write_revive_audit(
    conn: sqlite3.Connection,
    scope_id: str,
    member: dict[str, Any] | None,
    *,
    tool_name: str,
    decision: str,
    new_state: str,
    reason: str = "",
) -> None:
    """Record a roster revival (allow) or a refused un-retire (deny) in audit_chain + the events ledger."""
    m = member or {}
    cs = str(m.get("child_session") or "")
    role = str(m.get("role_profile") or "")
    allow = str(decision).lower() == "allow"
    ev_type = "roster_revived" if allow else "roster_revive_refused"
    payload = {
        "child_session": cs,
        "role_name": str(m.get("role_name") or ""),
        "from_state": str(m.get("state") or ""),
        "to_state": str(new_state or ""),
        "tool": str(tool_name or ""),
        "reason": str(reason or "")[:300],
    }
    try:
        _b.audit_append(
            conn,
            scope_id,
            actor_session=cs,
            role=role,
            event_type=ev_type,
            tool_name=str(tool_name or "roster_guard"),
            decision=("allow" if allow else "deny"),
            reason=str(reason or ev_type)[:300],
        )
    except Exception:
        pass
    try:
        _b.event_append(conn, scope_id, ev_type, actor=cs, payload=payload)
    except Exception:
        pass


def roster_promote_spawn(
    conn: sqlite3.Connection, scope_id: str, placeholder_session: str, child_session: str, *, subagent_id: str = "",
    goal: str = "", context: str = "", toolsets: Any = None, model: str = "", provider: str = "", endpoint: str = "",
    root_parent_session_id: str = "", allowed_paths: Any = None, allow_revive: bool = False,
) -> dict[str, Any] | None:
    """Atomically promote a reserved spawning placeholder to a live child_session with immutable Turn-1 resume metadata."""
    if not (scope_id and child_session):
        return None
    ts_json = _b._to_json(list(toolsets) if isinstance(toolsets, (list, tuple, set)) else (toolsets if toolsets is not None else []), "[]")
    ap_json = _b._to_json(list(allowed_paths) if isinstance(allowed_paths, (list, tuple, set)) else (allowed_paths if allowed_paths is not None else []), "[]")
    def _op() -> dict[str, Any] | None:
        now, pid = _b._now(), os.getpid()
        ph = conn.execute("SELECT * FROM roster WHERE scope_id=? AND child_session=?", (scope_id, placeholder_session)).fetchone() if placeholder_session else None
        ex = conn.execute("SELECT * FROM roster WHERE scope_id=? AND child_session=?", (scope_id, child_session)).fetchone()
        if ex is not None and str(ex["state"] or "") == _b.STATE_RETIRED:
            if not allow_revive:
                _write_revive_audit(
                    conn, scope_id, dict(ex), tool_name="roster_promote_spawn", decision="deny",
                    new_state=_b.STATE_ACTIVE,
                    reason="refused retired->active promote; revival requires roster_revive or allow_revive=True",
                )
                return {
                    **dict(ex),
                    "ok": False,
                    "revive_refused": True,
                    "error": f"member {child_session!r} is retired; call roster_revive before promoting its spawn",
                }
            _write_revive_audit(
                conn, scope_id, dict(ex), tool_name="roster_promote_spawn", decision="allow",
                new_state=_b.STATE_ACTIVE, reason="explicit allow_revive promote",
            )
        if placeholder_session and placeholder_session != child_session:
            conn.execute("UPDATE steps SET child_session=? WHERE scope_id=? AND child_session=?", (child_session, scope_id, placeholder_session))
            conn.execute("UPDATE claims SET holder_session=?, heartbeat_ts=? WHERE scope_id=? AND holder_session=?", (child_session, now, scope_id, placeholder_session))
            conn.execute("UPDATE messages SET to_session=? WHERE scope_id=? AND to_session=?", (child_session, scope_id, placeholder_session))
            for cur_r in conn.execute("SELECT channel, last_read FROM cursors WHERE scope_id=? AND child_session=?", (scope_id, placeholder_session)).fetchall():
                conn.execute("INSERT INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, ?, ?, ?) ON CONFLICT(scope_id, child_session, channel) DO UPDATE SET last_read=MAX(cursors.last_read, excluded.last_read)",
                             (scope_id, child_session, cur_r["channel"], int(cur_r["last_read"] or 0)))
            conn.execute("DELETE FROM cursors WHERE scope_id=? AND child_session=?", (scope_id, placeholder_session))
        if ph is not None and ex is None and placeholder_session != child_session:
            conn.execute(
                "UPDATE roster SET child_session=?, tip_session_id=?, subagent_id=COALESCE(NULLIF(?, ''), subagent_id),"
                " goal=CASE WHEN goal='' THEN ? ELSE goal END, context=CASE WHEN context='' THEN ? ELSE context END,"
                " toolsets_json=CASE WHEN toolsets_json IN ('','[]') THEN ? ELSE toolsets_json END,"
                " model=CASE WHEN ?='' THEN model ELSE ? END, provider=CASE WHEN ?='' THEN provider ELSE ? END,"
                " endpoint=CASE WHEN ?='' THEN endpoint ELSE ? END,"
                " root_parent_session_id=CASE WHEN root_parent_session_id='' THEN ? ELSE root_parent_session_id END,"
                " allowed_paths_json=CASE WHEN ? IN ('','[]') THEN allowed_paths_json ELSE ? END,"
                " state='active', stopped_ts=NULL, last_seen_ts=?, owner_pid=?, boot_epoch_id=?, orphaned=0 WHERE scope_id=? AND child_session=?",
                (child_session, child_session, subagent_id or "", goal or "", context or "", ts_json,
                 model or "", model or "", provider or "", provider or "", endpoint or "", endpoint or "",
                 root_parent_session_id or "", ap_json, ap_json, now, pid, _b.BOOT_EPOCH_ID, scope_id, placeholder_session),
            )
        elif ex is not None:
            if ph is not None and placeholder_session != child_session:
                conn.execute("DELETE FROM roster WHERE scope_id=? AND child_session=?", (scope_id, placeholder_session))
            conn.execute(
                "UPDATE roster SET tip_session_id=CASE WHEN tip_session_id='' THEN ? ELSE tip_session_id END,"
                " subagent_id=COALESCE(NULLIF(?, ''), subagent_id),"
                " goal=CASE WHEN goal='' THEN ? ELSE goal END, context=CASE WHEN context='' THEN ? ELSE context END,"
                " toolsets_json=CASE WHEN toolsets_json IN ('','[]') THEN ? ELSE toolsets_json END,"
                " model=CASE WHEN ?='' THEN model ELSE ? END, provider=CASE WHEN ?='' THEN provider ELSE ? END,"
                " endpoint=CASE WHEN ?='' THEN endpoint ELSE ? END,"
                " root_parent_session_id=CASE WHEN root_parent_session_id='' THEN ? ELSE root_parent_session_id END,"
                " allowed_paths_json=CASE WHEN ? IN ('','[]') THEN allowed_paths_json ELSE ? END,"
                " state='active', stopped_ts=NULL, last_seen_ts=?, owner_pid=?, boot_epoch_id=?, orphaned=0 WHERE scope_id=? AND child_session=?",
                (child_session, subagent_id or "", goal or "", context or "", ts_json,
                 model or "", model or "", provider or "", provider or "", endpoint or "", endpoint or "",
                 root_parent_session_id or "", ap_json, ap_json, now, pid, _b.BOOT_EPOCH_ID, scope_id, child_session),
            )
        else:
            return roster_upsert(conn, scope_id, child_session, subagent_id=subagent_id or None, model=model, provider=provider,
                                 goal=goal, context=context, toolsets=toolsets, endpoint=endpoint, tip_session_id=child_session,
                                 allowed_paths=allowed_paths, root_parent_session_id=root_parent_session_id, state=_b.STATE_ACTIVE)
        return member_row(conn, scope_id, child_session)
    out = _b._run_immediate(conn, _op)
    _b._partition_sync_member(conn, scope_id, out)
    return out

def roster_bind_session(
    conn: sqlite3.Connection,
    scope_id: str,
    child_session: str,
    *,
    placeholder_session: str = "",
    subagent_id: str = "",
    goal: str = "",
    context: str = "",
    toolsets: Any = None,
    model: str = "",
    provider: str = "",
    endpoint: str = "",
    root_parent_session_id: str = "",
    allowed_paths: Any = None,
    role_name: str = "",
    role_profile: str = "",
) -> dict[str, Any] | None:
    """Bind a live seat session id to its roster row, promoting a launch placeholder if present.

    The host can run a spawned seat under a session id that differs from the roster's canonical
    ``child_session``: a spawn placeholder (``spawning:...`` / ``pending-...``), a cold relaunch,
    or a compacted tip. This resolves the row by placeholder, exact child session, or subagent id;
    promotes a placeholder to the live session (moving steps/claims/messages/cursors), or records
    the live id as ``tip_session_id`` and re-activates the row so tool resolution finds the scope.
    """
    cs = str(child_session or "").strip()
    sc_id = str(scope_id or "").strip()
    if not cs or not sc_id:
        return None
    ph = str(placeholder_session or "").strip()
    sub_id = str(subagent_id or "").strip()

    def _lookup() -> dict[str, Any] | None:
        if ph:
            row = conn.execute("SELECT * FROM roster WHERE scope_id=? AND child_session=?", (sc_id, ph)).fetchone()
            if row is not None:
                return dict(row)
        row = conn.execute(
            "SELECT * FROM roster WHERE scope_id=? AND (child_session=? OR (tip_session_id!='' AND tip_session_id=?))"
            " ORDER BY (state!='retired') DESC, started_ts DESC LIMIT 1",
            (sc_id, cs, cs),
        ).fetchone()
        if row is not None:
            return dict(row)
        if sub_id:
            row = conn.execute(
                "SELECT * FROM roster WHERE scope_id=? AND subagent_id=? AND state!='retired'"
                " ORDER BY started_ts DESC LIMIT 1",
                (sc_id, sub_id),
            ).fetchone()
            if row is not None:
                return dict(row)
        return None

    row = _lookup()
    if row is None:
        return None
    canon = str(row.get("child_session") or "").strip()
    is_placeholder_canon = bool(canon and (canon.startswith("spawning:") or canon.startswith("pending-")))
    if canon and canon != cs and (is_placeholder_canon or (ph and canon == ph)):
        if ph and ph != canon:
            # explicit placeholder was not the row's session (stale handle); still promote canon
            pass
        promoted = roster_promote_spawn(
            conn,
            sc_id,
            canon,
            cs,
            subagent_id=sub_id or str(row.get("subagent_id") or ""),
            goal=goal,
            context=context,
            toolsets=toolsets,
            model=model,
            provider=provider,
            endpoint=endpoint,
            root_parent_session_id=root_parent_session_id,
            allowed_paths=allowed_paths,
        )
        if promoted is not None:
            return promoted
        return member_row(conn, sc_id, cs)

    def _rebind() -> dict[str, Any] | None:
        now, pid = _b._now(), os.getpid()
        sets = ["tip_session_id=?", "last_seen_ts=?", "owner_pid=?", "boot_epoch_id=?", "orphaned=0"]
        vals: list[Any] = [cs, now, pid, _b.BOOT_EPOCH_ID]
        sets.append("subagent_id=COALESCE(NULLIF(?, ''), subagent_id)")
        vals.append(sub_id)
        sets.append("state=CASE WHEN state IN ('spawning','waiting','idle','sleeping','error','dormant') THEN 'active' ELSE state END")
        sets.append("stopped_ts=NULL")
        if role_name and not str(row.get("role_name") or "").strip():
            sets.append("role_name=?")
            vals.append(role_name.strip()[:128])
        if role_profile and not str(row.get("role_profile") or "").strip():
            sets.append("role_profile=?")
            vals.append(role_profile.strip().lower())
        vals.extend([sc_id, canon])
        conn.execute(
            f"UPDATE roster SET {', '.join(sets)} WHERE scope_id=? AND child_session=? AND state!='retired'",
            tuple(vals),
        )
        return member_row(conn, sc_id, canon)

    out = _b._run_immediate(conn, _rebind)
    _b._partition_sync_member(conn, sc_id, out)
    return out


def roster_upsert(
    conn: sqlite3.Connection, scope_id: str, child_session: str, *, subagent_id: str | None = None,
    role_name: str = "", role_profile: str = "coder", parent_session: str = "", model: str = "",
    provider: str = "", worktree_path: str = "", ephemeral: bool | int = 0, state: str = STATE_ACTIVE, channels: Any = "*",
    goal: str = "", context: str = "", toolsets: Any = None, endpoint: str = "", tip_session_id: str = "",
    allowed_paths: Any = None, root_parent_session_id: str = "", allow_revive: bool = False,
) -> dict[str, Any]:
    if not child_session:
        raise ValueError("child_session is required")
    st = state if state in _b.STATES else _b.STATE_ACTIVE
    raw_ch = [c for c in re.split(r"[,\s]+", channels) if c] if isinstance(channels, str) else (channels or [])
    vals = [_b.normalise_channel(c) for c in raw_ch if c != "*"]
    stored_ch = "*" if (not raw_ch or "*" in raw_ch or not vals) else ",".join(dict.fromkeys(vals))
    ts_json = _b._to_json(list(toolsets) if isinstance(toolsets, (list, tuple, set)) else (toolsets if toolsets is not None else []), "[]")
    ap_json = _b._to_json(list(allowed_paths) if isinstance(allowed_paths, (list, tuple, set)) else (allowed_paths if allowed_paths is not None else []), "[]")
    def _op() -> dict[str, Any]:
        ex = member_row(conn, scope_id, child_session)
        if ex is not None and str(ex.get("state") or "") == _b.STATE_RETIRED and st != _b.STATE_RETIRED:
            if not allow_revive:
                _write_revive_audit(
                    conn, scope_id, ex, tool_name="roster_upsert", decision="deny", new_state=st,
                    reason=f"refused retired->{st} upsert; revival requires roster_revive or allow_revive=True",
                )
                return {
                    **ex,
                    "ok": False,
                    "revive_refused": True,
                    "error": f"member {child_session!r} is retired; call roster_revive (or pass allow_revive=True) to revive",
                }
            _write_revive_audit(
                conn, scope_id, ex, tool_name="roster_upsert", decision="allow", new_state=st,
                reason="explicit allow_revive upsert",
            )
        canon = str(ex["child_session"]) if ex else child_session
        tip = tip_session_id or (child_session if ex and canon != child_session else "") or canon
        now, pid = _b._now(), os.getpid()
        conn.execute(
            "INSERT INTO roster(scope_id, child_session, subagent_id, role_name, role_profile, parent_session,"
            " model, provider, worktree_path, ephemeral, state, channels, started_ts, last_seen_ts,"
            " goal, context, toolsets_json, endpoint, tip_session_id, allowed_paths_json, root_parent_session_id, owner_pid, boot_epoch_id, orphaned)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0) ON CONFLICT(scope_id, child_session) DO UPDATE SET"
            " subagent_id=COALESCE(excluded.subagent_id, roster.subagent_id),"
            " role_name=CASE WHEN excluded.role_name!='' THEN excluded.role_name ELSE roster.role_name END,"
            " role_profile=excluded.role_profile, parent_session=CASE WHEN excluded.parent_session!='' THEN excluded.parent_session ELSE roster.parent_session END,"
            " model=CASE WHEN excluded.model!='' THEN excluded.model ELSE roster.model END,"
            " provider=CASE WHEN excluded.provider!='' THEN excluded.provider ELSE roster.provider END,"
            " worktree_path=CASE WHEN excluded.worktree_path!='' THEN excluded.worktree_path ELSE roster.worktree_path END,"
            " ephemeral=excluded.ephemeral, state=excluded.state, channels=excluded.channels, stopped_ts=NULL, last_seen_ts=excluded.last_seen_ts, owner_pid=excluded.owner_pid, boot_epoch_id=excluded.boot_epoch_id, orphaned=0,"
            " goal=CASE WHEN roster.goal='' THEN excluded.goal ELSE roster.goal END,"
            " context=CASE WHEN roster.context='' THEN excluded.context ELSE roster.context END,"
            " toolsets_json=CASE WHEN roster.toolsets_json IN ('','[]') THEN excluded.toolsets_json ELSE roster.toolsets_json END,"
            " endpoint=CASE WHEN roster.endpoint='' THEN excluded.endpoint ELSE roster.endpoint END,"
            " tip_session_id=CASE WHEN ?='' THEN roster.tip_session_id ELSE excluded.tip_session_id END,"
            " allowed_paths_json=CASE WHEN excluded.allowed_paths_json IN ('','[]') THEN roster.allowed_paths_json ELSE excluded.allowed_paths_json END,"
            " root_parent_session_id=CASE WHEN roster.root_parent_session_id='' THEN excluded.root_parent_session_id ELSE roster.root_parent_session_id END",
            (scope_id, canon, subagent_id, (role_name or "").strip()[:128], (role_profile or "coder").strip().lower(),
             parent_session or "", model or "", provider or "", worktree_path or "", 1 if ephemeral else 0, st, stored_ch, now, now,
             goal or "", context or "", ts_json, endpoint or "", tip, ap_json, root_parent_session_id or "", pid, _b.BOOT_EPOCH_ID, tip_session_id or ""),
        )
        conn.execute("INSERT OR IGNORE INTO cursors(scope_id, child_session, channel, last_read) VALUES(?, ?, '*', COALESCE((SELECT MAX(id) FROM messages WHERE scope_id=?), 0))",
                     (scope_id, canon, scope_id))
        out = member_row(conn, scope_id, canon)
        assert out is not None
        return out
    out = _b._run_immediate(conn, _op)
    _b._partition_sync_member(conn, scope_id, out)
    return out

def roster_try_wake(
    conn: sqlite3.Connection, scope_id: str, child_session: str, *,
    expected_states: tuple[str, ...] = (STATE_WAITING, STATE_IDLE, STATE_SLEEPING, STATE_DORMANT, STATE_ERROR),
    target_state: str = STATE_ACTIVE, min_cooldown_s: float = 0.0,
) -> dict[str, Any] | None:
    """Atomically claim a parked/errored teammate for wakeup under BEGIN IMMEDIATE."""
    if not (scope_id and child_session) or not expected_states:
        return None
    def _op() -> dict[str, Any] | None:
        scope = _b.scope_get(conn, scope_id)
        if scope is None or scope.get("state") != "open" or scope.get("closed_ts"):
            return None
        m = member_row(conn, scope_id, child_session)
        if m is None or m.get("state") == _b.STATE_RETIRED or m.get("state") not in expected_states:
            return None
        now = _b._now()
        if min_cooldown_s > 0 and m.get("last_turn_end_ts") and (now - float(m["last_turn_end_ts"])) < float(min_cooldown_s):
            return None
        cs = str(m["child_session"])
        cur = conn.execute(
            f"UPDATE roster SET state=?, wake_count=wake_count+1, stopped_ts=NULL, pending_wake=0, last_seen_ts=?, owner_pid=?, boot_epoch_id=?, orphaned=0 WHERE scope_id=? AND child_session=? AND state IN ({','.join('?' * len(expected_states))})",
            (target_state, now, os.getpid(), _b.BOOT_EPOCH_ID, scope_id, cs, *expected_states),
        )
        return member_row(conn, scope_id, cs) if cur.rowcount == 1 else None
    return _b._run_immediate(conn, _op)

def roster_rollback_wake(
    conn: sqlite3.Connection, scope_id: str, child_session: str, *, next_state: str = STATE_ERROR, summary: str = "",
) -> dict[str, Any] | None:
    """Roll back wake_count increment when wake dispatch fails before _run_child_lifecycle.

    A rollback says "this dispatched turn never ran", not "the teammate is gone". Only a
    hard error/dormant rollback is a stop and stamps ``stopped_ts``; a live park
    (waiting/idle/sleeping) clears it, exactly like ``roster_park``. The failure that
    matters here runs on a worker thread *after* a reopen+wake committed, so
    unconditionally stamping re-marked a live, just-woken member as stopped.
    """
    if not (scope_id and child_session):
        return None
    st = next_state if next_state in (_b.STATE_WAITING, _b.STATE_IDLE, _b.STATE_SLEEPING, _b.STATE_DORMANT, _b.STATE_ERROR) else _b.STATE_ERROR
    def _op() -> dict[str, Any] | None:
        m = member_row(conn, scope_id, child_session)
        if m is None or m.get("state") == _b.STATE_RETIRED:
            return m
        cs, now = str(m["child_session"]), _b._now()
        stop_ts = now if st in (_b.STATE_ERROR, _b.STATE_DORMANT) else None
        conn.execute(
            "UPDATE roster SET state=?, wake_count=MAX(0, wake_count-1), stopped_ts=?, last_seen_ts=? WHERE scope_id=? AND child_session=? AND state!='retired'",
            (st, stop_ts, now, scope_id, cs),
        )
        return member_row(conn, scope_id, cs)
    return _b._run_immediate(conn, _op)

def roster_touch(conn: sqlite3.Connection, scope_id: str, session_id: str) -> bool:
    """Heartbeat active roster row with current timestamp and owner_pid."""
    if not (scope_id and session_id):
        return False
    return bool(_b._run_immediate(conn, lambda: bool(conn.execute(
        "UPDATE roster SET last_seen_ts=?, owner_pid=? WHERE scope_id=? AND (child_session=? OR (tip_session_id!='' AND tip_session_id=?)) AND state!='retired'",
        (_b._now(), os.getpid(), scope_id, session_id, session_id),
    ).rowcount)))

def _merge_allowed_path_list(existing: Any, additions: list[str]) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    seq = list(existing) if isinstance(existing, list) else []
    for raw in (*seq, *(additions or [])):
        txt = str(raw or "").strip()
        if not txt:
            continue
        k = txt.replace("\\", "/").rstrip("/")
        if os.name == "nt":
            k = k.lower()
        if k not in seen:
            seen.add(k)
            merged.append(txt)
    return merged

_NON_WRITABLE_GRANT_ROLES = frozenset({"researcher", "briefer", "verifier", "auditor", "architect"})

_SYS_GRANT_PREFIXES = ("/etc/", "/usr/", "/bin/", "/sbin/", "/var/", "/proc/", "/sys/", "/system/", "c:/windows/", "c:/program files/", "c:/program files (x86)/")

def _extract_workspace_root(scope: dict[str, Any], member: dict[str, Any], step_rows: list[Any]) -> str:
    cands: list[str] = []
    for sr in step_rows:
        pkt = _b._parse_meta(sr["work_packet_json"])
        for k in ("workspace_root", "cwd", "work_dir"):
            if pkt.get(k):
                cands.append(str(pkt[k]))
    if member.get("worktree_path"):
        cands.append(str(member["worktree_path"]))
    for raw_json in (scope.get("loop_spec_json"), scope.get("vision_anchor_json")):
        obj = _b._parse_meta(raw_json)
        for k in ("workspace_root", "cwd", "work_dir"):
            if obj.get(k):
                cands.append(str(obj[k]))
    sp = str(scope.get("scope_path") or "").strip()
    if sp and sp != "/" and re.match(r"^(?:[A-Za-z]:[/\\]|/(?!sw-|sp-|scope))", sp):
        cands.append(sp)
    for c in cands:
        txt = c.strip()
        if txt and txt not in ("/", "\\"):
            return txt
    return ""

_GRANT_PATHS_REQUIRED: dict[str, Any] = {
    "kind": "steer",
    "single_live_teammate": True,
    "authority_sender": True,
    "disallow_with": ["decision", "resolves", "cross_scope_parent"],
    "writable_role": True,
    "within_workspace_root": True,
    "no_claim_conflicts": True,
}


def _collect_grant_path_errors(clean_add: list[str], ws_root: str) -> list[str]:
    if not clean_add:
        return ["add_paths must be a non-empty list of concrete paths"]
    errs: list[str] = []
    abs_root: Path | None = Path(ws_root).resolve() if ws_root else None
    for raw in clean_add:
        if "\x00" in raw or "\n" in raw or "\r" in raw:
            errs.append(f"invalid characters in path {raw!r}")
            continue
        if "*" in raw or "?" in raw:
            errs.append(f"wildcards are not allowed in grant_paths ({raw!r}); specify concrete file or subdirectory paths")
            continue
        norm_slash = raw.replace("\\", "/").strip()
        if norm_slash in ("", ".", "./", "/", "//") or norm_slash.startswith("//") or re.match(r"^[A-Za-z]:/?$", norm_slash):
            errs.append(f"bare drive or root paths cannot be granted ({raw!r})")
            continue
        parts = [pt for pt in norm_slash.split("/") if pt and pt != "."]
        if any(pt == ".." for pt in parts) or re.search(r"(?:^|[\\/])\.\.(?:[\\/]|$)", raw):
            errs.append(f"path traversal ('..') is not allowed in grant_paths ({raw!r})")
            continue
        low_slash = norm_slash.lower().rstrip("/") + "/"
        if any(low_slash.startswith(sp) for sp in _SYS_GRANT_PREFIXES):
            errs.append(f"system path cannot be granted ({raw!r})")
            continue
        if abs_root is not None:
            is_abs = Path(raw).is_absolute() or bool(re.match(r"^[A-Za-z]:[/\\]", raw))
            try:
                resolved = Path(raw).resolve() if is_abs else (abs_root / raw).resolve()
            except Exception:
                errs.append(f"unresolvable path {raw!r}")
                continue
            if resolved == abs_root or abs_root not in resolved.parents:
                errs.append(f"path {raw!r} is outside scope workspace_root ({ws_root!r})")
    return errs


def _validate_grant_paths(clean_add: list[str], ws_root: str) -> str:
    errs = _collect_grant_path_errors(clean_add, ws_root)
    return errs[0] if errs else ""


def _grant_role_writable(prof: Any) -> bool:
    if prof is None or prof.name in _NON_WRITABLE_GRANT_ROLES:
        return False
    if prof.allow_write_by_default:
        return True
    # v0.36.1 (Bug #2): analyst stays read-only by default but may receive scoped deliverable paths.
    return bool(prof.name == "analyst" and prof.allow_scoped_write)


def _grant_error_payload(errors: list[str], *, conflicts: list[Any] | None = None) -> dict[str, Any]:
    deduped = list(dict.fromkeys(str(e).strip() for e in errors if str(e).strip()))
    payload: dict[str, Any] = {
        "ok": False,
        "error_code": "grant_paths_invalid",
        "error": "; ".join(deduped),
        "errors": deduped,
        "required": dict(_GRANT_PATHS_REQUIRED),
        "allowed_paths": [],
    }
    if conflicts:
        payload["conflicts"] = conflicts
    return payload


def grant_member_paths(conn: sqlite3.Connection, scope_id: str, session_id: str, add_paths: list[str]) -> dict[str, Any]:
    """Atomically validate and merge add_paths into roster.allowed_paths_json and active steps.work_packet_json."""
    if not isinstance(add_paths, (list, tuple, set)):
        return _grant_error_payload(["add_paths must be a non-empty list of paths"])
    raw_add_list = list(add_paths)
    clean_add = [str(p or "").strip() for p in raw_add_list if str(p or "").strip()]
    if not clean_add or len(clean_add) != len(raw_add_list):
        return _grant_error_payload(["add_paths cannot be empty or contain blank entries"])

    def _op() -> dict[str, Any]:
        errors: list[str] = []
        conflicts: list[Any] = []
        scope = _b.scope_get(conn, scope_id)
        if scope is None or scope.get("state") == "closed" or scope.get("closed_ts"):
            errors.append(f"scope {scope_id!r} is missing or closed")
            return _grant_error_payload(errors)
        m = member_row(conn, scope_id, session_id) or resolve_member(conn, scope_id, session_id)
        if m is None:
            errors.append(f"member {session_id!r} not found in scope {scope_id!r}")
            return _grant_error_payload(errors)
        if m.get("state") == _b.STATE_RETIRED:
            errors.append(f"member {m.get('role_name') or session_id!r} is retired")
        canon = str(m["child_session"])
        tip = str(m.get("tip_session_id") or "")
        rel_ids = tuple(dict.fromkeys(x for x in (canon, session_id, tip) if x))
        ph = ",".join("?" * len(rel_ids))
        step_rows = conn.execute(
            f"SELECT step_id, role_profile, work_packet_json FROM steps WHERE scope_id=? AND child_session IN ({ph}) AND status IN ('pending', 'active', 'waiting')",
            (scope_id, *rel_ids),
        ).fetchall()
        raw_role = str(m.get("role_profile") or "").strip().lower()
        prof = _b._policies.resolve_role_profile(raw_role or "coder")
        if not _grant_role_writable(prof):
            errors.append(
                f"Cannot grant writable paths to read-only role {prof.name!r}; spawn or promote to a writable role instead"
            )
        for sr in step_rows:
            s_prof = _b._policies.resolve_role_profile(str(sr["role_profile"] or prof.name))
            pkt = _b._parse_meta(sr["work_packet_json"])
            if pkt.get("read_only") is True or not _grant_role_writable(s_prof):
                errors.append(
                    f"Cannot grant writable paths to read-only role {s_prof.name!r}; spawn or promote to a writable role instead"
                )
        ws_root = _extract_workspace_root(scope, m, step_rows)
        val_errs = _collect_grant_path_errors(clean_add, ws_root)
        if val_errs:
            errors.extend(val_errs)
        try:
            conflicts = [c for c in _b.claim_conflicts_prefix(conn, scope_id, canon, clean_add) if c.get("holder_session") not in rel_ids]
        except Exception:
            conflicts = []
        if conflicts:
            holder_lbl = conflicts[0].get("holder_label") or conflicts[0].get("holder_session") or "another teammate"
            errors.append(f"claim conflict granting {clean_add!r}: already held by {holder_lbl}")
        if errors:
            return _grant_error_payload(errors, conflicts=conflicts or None)
        try:
            cur_paths = json.loads(m.get("allowed_paths_json") or "[]")
            if not isinstance(cur_paths, list):
                cur_paths = []
        except Exception:
            cur_paths = []
        unbounded_writer = bool(prof.allow_write_by_default and tuple(prof.default_path_globs) == ("**",) and not cur_paths)
        if unbounded_writer:
            merged = []
        else:
            merged = _merge_allowed_path_list(cur_paths, clean_add)
            conn.execute(
                "UPDATE roster SET allowed_paths_json=? WHERE scope_id=? AND child_session=?",
                (json.dumps(merged, ensure_ascii=False), scope_id, canon),
            )
        updated_steps: list[int] = []
        for sr in step_rows:
            pkt = _b._parse_meta(sr["work_packet_json"])
            s_cur = pkt.get("allowed_paths")
            if unbounded_writer and not s_cur:
                continue
            pkt["allowed_paths"] = _merge_allowed_path_list(s_cur, clean_add)
            conn.execute(
                "UPDATE steps SET work_packet_json=? WHERE scope_id=? AND step_id=?",
                (json.dumps(pkt, ensure_ascii=False), scope_id, int(sr["step_id"])),
            )
            updated_steps.append(int(sr["step_id"]))
        return {
            "ok": True,
            "scope_id": scope_id,
            "session_id": canon,
            "role_name": m.get("role_name") or "",
            "already_unbounded": unbounded_writer,
            "allowed_paths": merged,
            "updated_steps": updated_steps,
        }
    return _b._run_immediate(conn, _op)

def roster_advance_wake_seq(
    conn: sqlite3.Connection,
    scope_id: str,
    child_session: str,
    wake_seq: int,
    steer_ids: list[int] | None = None,
) -> int:
    """Advance roster.last_wake_seq and ack injected steer IDs on wake dispatch."""
    if not (scope_id and child_session):
        return 0
    wseq = max(0, int(wake_seq or 0))
    clean_steers = [int(x) for x in (steer_ids or []) if int(x or 0) > 0]
    def _op() -> int:
        now = _b._now()
        if wseq > 0:
            conn.execute(
                "UPDATE roster SET last_wake_seq=MAX(COALESCE(last_wake_seq, 0), ?) WHERE scope_id=? AND (child_session=? OR (tip_session_id!='' AND tip_session_id=?))",
                (wseq, scope_id, child_session, child_session),
            )
        if clean_steers:
            conn.execute(
                f"UPDATE messages SET steer_delivered_ts=COALESCE(steer_delivered_ts, ?) WHERE scope_id=? AND id IN ({','.join('?' * len(clean_steers))})",
                (now, scope_id, *clean_steers),
            )
        row = conn.execute(
            "SELECT COALESCE(last_wake_seq, 0) AS n FROM roster WHERE scope_id=? AND (child_session=? OR (tip_session_id!='' AND tip_session_id=?)) LIMIT 1",
            (scope_id, child_session, child_session),
        ).fetchone()
        return int(row["n"]) if row else 0
    return int(_b._run_immediate(conn, _op))

def roster_park(
    conn: sqlite3.Connection, scope_id: str, child_session: str, *, tip_session_id: str = "",
    release_claims: bool = True, next_state: str = STATE_WAITING, last_wake_seq: int = 0, summary: str = "",
) -> dict[str, Any]:
    """Atomically park a teammate in waiting/error, release claims, and return tail unread mentions."""
    def _op() -> dict[str, Any]:
        scope = _b.scope_get(conn, scope_id)
        if scope is None or str(scope.get("state") or "").strip().lower() != "open" or scope.get("closed_ts"):
            return {"parked": False, "roster": None, "unread_mentions": []}
        m = member_row(conn, scope_id, child_session)
        if m is None:
            return {"parked": False, "roster": None, "unread_mentions": []}
        cs = str(m["child_session"])
        if m.get("state") in (_b.STATE_RETIRED, _b.STATE_DORMANT):
            return {"parked": False, "roster": m, "unread_mentions": []}
        now = _b._now()
        st = next_state if next_state in (_b.STATE_WAITING, _b.STATE_IDLE, _b.STATE_SLEEPING, _b.STATE_ERROR) else _b.STATE_WAITING
        # A clean turn end parks a *live* teammate: waiting/idle/sleeping marks a turn
        # boundary, not a stop. stopped_ts means "no longer live" (retired/dormant/error)
        # and must stay NULL here, so a park that lands after a concurrent wake or reopen
        # can never resurrect a stale stopped_ts on a live member; the turn-end stamp
        # lives in last_turn_end_ts instead.
        stop_ts = now if st == _b.STATE_ERROR else None
        cur_row = conn.execute(
            "SELECT COALESCE(MAX(last_read), 0) AS n FROM cursors WHERE scope_id=? AND child_session IN (?, ?)",
            (scope_id, cs, child_session),
        ).fetchone()
        new_wake_seq = max(int(m.get("last_wake_seq") or 0), int(last_wake_seq or 0), int(cur_row["n"]) if cur_row else 0)
        conn.execute(
            "UPDATE roster SET state=?, tip_session_id=CASE WHEN ?!='' THEN ? ELSE tip_session_id END,"
            " stopped_ts=?, last_seen_ts=?, last_turn_end_ts=?, last_wake_seq=? WHERE scope_id=? AND child_session=? AND state!='retired'",
            (st, tip_session_id or "", tip_session_id or "", stop_ts, now, now, new_wake_seq, scope_id, cs),
        )
        if release_claims:
            rel_ids = tuple(dict.fromkeys(x for x in (cs, child_session, tip_session_id or str(m.get("tip_session_id") or "")) if x))
            ph_rel = ",".join("?" * len(rel_ids))
            rel_rows = conn.execute(f"SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session IN ({ph_rel})", (scope_id, *rel_ids)).fetchall()
            conn.execute(f"DELETE FROM claims WHERE scope_id=? AND holder_session IN ({ph_rel})", (scope_id, *rel_ids))
            for rr in rel_rows:
                _b._log_claim_history(conn, scope_id, str(rr["item"]), holder_session=str(rr["holder_session"] or cs), action="release", actor_session="roster_park", lease_gen=int(rr["lease_gen"] or 1), ts=now, expires_ts=float(rr["expires_ts"] or 0.0))
        unread = _b.unread_mentions_for(conn, scope_id, cs, after_seq=new_wake_seq, include_broadcast=False)
        return {"parked": True, "roster": member_row(conn, scope_id, cs), "unread_mentions": unread}
    return _b._run_immediate(conn, _op)

def roster_apply_stale_recovery(
    conn: sqlite3.Connection,
    scope_id: str,
    child_session: str,
    *,
    observed_last_seen_ts: Any,
    from_states: tuple[str, ...] = ("active", "spawning"),
    target_state: str = STATE_WAITING,
    pending_wake: int | None = 0,
    stamp_stopped: bool = True,
    orphaned: int | None = None,
    now: float | None = None,
) -> bool:
    """Requeue a member a sweep observed as stale, fenced on that observation.

    The watchdog reads roster rows at the start of a pass and only takes its recovery
    transaction later (after claim release and step retries), so a wake or reopen can
    commit in between. Guarding the UPDATE on the observed ``last_seen_ts`` makes this a
    compare-and-swap: when the row was heartbeated or woken since the snapshot the update
    matches nothing and the live member is left alone. Without that fence a stale decision
    could park a live member again and resurrect a stale ``stopped_ts``.

    ``stamp_stopped`` keeps orphan semantics for a genuinely dead owner; ``orphaned=None``
    leaves the column untouched.
    """
    if not (scope_id and child_session and from_states):
        return False
    ts = float(now if now is not None else _b._now())
    ph = ",".join("?" * len(from_states))
    sets: list[str] = ["state=?", "pending_wake=COALESCE(?, pending_wake)"]
    args: list[Any] = [target_state, pending_wake]
    if orphaned is not None:
        sets.append("orphaned=?")
        args.append(int(1 if orphaned else 0))
    if stamp_stopped:
        sets.append("stopped_ts=COALESCE(stopped_ts, ?)")
        args.append(ts)
    else:
        sets.append("stopped_ts=NULL")
    sets.append("last_seen_ts=?")
    args.append(ts)
    sql = (
        "UPDATE roster SET " + ", ".join(sets)
        + f" WHERE scope_id=? AND child_session=? AND state IN ({ph}) AND last_seen_ts IS ?"
    )
    def _op() -> bool:
        cur = conn.execute(sql, (*args, scope_id, child_session, *from_states, observed_last_seen_ts))
        return bool(cur.rowcount)
    return bool(_b._run_immediate(conn, _op))


def reconcile_stale_active_on_boot(conn: sqlite3.Connection, boot_ts: float, *, active_sessions: Any = None) -> int:
    """Reconcile prior-epoch / dead-PID / owner_pid=0 stale spawning/active/waiting rows, mark orphaned=1, set pending_wake=1, never burn max_attempts."""
    live_set = {str(x) for x in (active_sessions or ()) if x}
    cur_pid = os.getpid()
    def _op() -> int:
        rows = conn.execute(
            "SELECT r.scope_id, r.child_session, r.tip_session_id, r.state, r.started_ts, r.last_seen_ts, r.owner_pid, r.boot_epoch_id, s.state AS scope_state"
            " FROM roster r LEFT JOIN scopes s ON r.scope_id=s.scope_id WHERE r.state IN ('spawning', 'active', 'waiting')"
        ).fetchall()
        if not rows:
            return 0
        now, reconciled = _b._now(), 0
        for r in rows:
            sid, cs, tip = str(r["scope_id"]), str(r["child_session"]), str(r["tip_session_id"] or "")
            if cs in live_set or (tip and tip in live_set):
                continue
            pid = int(r["owner_pid"] or 0)
            row_epoch = str(r["boot_epoch_id"] or "").strip()
            is_prior_epoch = bool(row_epoch and row_epoch != _b.BOOT_EPOCH_ID)
            is_dead_other_pid = bool(pid > 0 and pid != cur_pid)
            if is_dead_other_pid:
                if _b._pid_is_alive(pid):
                    continue
            else:
                seen = float(r["last_seen_ts"] if r["last_seen_ts"] is not None else (r["started_ts"] or 0.0))
                if not is_prior_epoch and seen >= float(boot_ts):
                    continue
            # Do not mark already-parked waiting rows as freshly reconciled unless they are prior-epoch/dead-PID with open work
            if r["state"] == "waiting" and not (is_prior_epoch or is_dead_other_pid or pid == 0):
                continue
            has_active_step = False
            sc_state_boot = str(r["scope_state"] or "").strip().lower()
            if sc_state_boot == "open":
                has_active_step = conn.execute(
                    "SELECT 1 FROM steps WHERE scope_id=? AND status='active' AND child_session IN (?, ?) LIMIT 1",
                    (sid, cs, tip or cs),
                ).fetchone() is not None
            if r["state"] == "waiting" and not has_active_step:
                continue
            is_unborn_spawning = bool(r["state"] == "spawning" and (has_active_step or cs.startswith("spawning:")))
            if sc_state_boot and sc_state_boot != "open":
                sc_row_boot = _b.scope_get(conn, sid) or {}
                cb_boot = str(sc_row_boot.get("closed_by") or "").strip().lower()
                closed_target = _b.STATE_RETIRED if (sc_state_boot in ("cancelled", "canceled") or cb_boot in _b.CANCELLED_CLOSED_BY) else _b.STATE_DORMANT
                conn.execute(
                    "UPDATE roster SET state=?, pending_wake=0, orphaned=0, stopped_ts=COALESCE(stopped_ts, ?), last_seen_ts=?"
                    " WHERE scope_id=? AND child_session=? AND state IN ('spawning','active','waiting')",
                    (closed_target, now, now, sid, cs),
                )
            elif is_unborn_spawning:
                conn.execute(
                    "UPDATE roster SET state='retired', pending_wake=0, orphaned=1, stopped_ts=COALESCE(stopped_ts, ?), last_seen_ts=?"
                    " WHERE scope_id=? AND child_session=? AND state='spawning'",
                    (now, now, sid, cs),
                )
            else:
                pw = 1 if (has_active_step and (is_dead_other_pid or is_prior_epoch or pid == 0)) else 0
                conn.execute(
                    "UPDATE roster SET state='waiting', pending_wake=MAX(COALESCE(pending_wake, 0), ?), orphaned=1, stopped_ts=COALESCE(stopped_ts, ?), last_seen_ts=?"
                    " WHERE scope_id=? AND child_session=? AND state IN ('spawning','active','waiting')",
                    (pw, now, now, sid, cs),
                )
            rel_ids = tuple(dict.fromkeys(x for x in (cs, tip) if x))
            ph_rel = ",".join("?" * len(rel_ids))
            rel_claims = conn.execute(
                f"SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session IN ({ph_rel})",
                (sid, *rel_ids),
            ).fetchall()
            conn.execute(f"DELETE FROM claims WHERE scope_id=? AND holder_session IN ({ph_rel})", (sid, *rel_ids))
            for rc in rel_claims:
                _b._log_claim_history(conn, sid, str(rc["item"]), holder_session=str(rc["holder_session"] or cs), action="release", actor_session="boot_reconcile", lease_gen=int(rc["lease_gen"] or 1), ts=now, expires_ts=float(rc["expires_ts"] or 0.0))
            if is_unborn_spawning and has_active_step:
                conn.execute(
                    "UPDATE steps SET status='pending', orphaned=1, child_session=NULL, subagent_id=NULL WHERE scope_id=? AND status='active' AND child_session IN (?, ?)",
                    (sid, cs, tip or cs),
                )
            elif has_active_step:
                # Mark active step orphaned=1 without consuming attempt/max_attempts
                conn.execute(
                    "UPDATE steps SET orphaned=1 WHERE scope_id=? AND status='active' AND child_session IN (?, ?)",
                    (sid, cs, tip or cs),
                )
            reconciled += 1
        return reconciled
    return int(_b._run_immediate(conn, _op))

def roster_reactivate_dormant(
    conn: sqlite3.Connection,
    scope_id: str,
    member_name: str,
    *,
    state: str = STATE_WAITING,
) -> dict[str, Any]:
    """Reactivate a dormant teammate in an open scope while keeping its warm child_session intact."""
    raw_ref = str(member_name or "").strip()
    clean_ref = raw_ref.lstrip("@").strip()
    if not (scope_id and clean_ref):
        return {"ok": False, "reactivated": False, "error": "scope_id and member_name are required"}
    target_st = state if state in (_b.STATE_WAITING, _b.STATE_ACTIVE, _b.STATE_IDLE) else _b.STATE_WAITING

    def _op() -> dict[str, Any]:
        scope = _b.scope_get(conn, scope_id)
        if scope is None or scope.get("state") != "open" or scope.get("closed_ts"):
            return {"ok": False, "reactivated": False, "error": f"scope {scope_id!r} is not open"}
        m = member_row(conn, scope_id, raw_ref) or resolve_member(conn, scope_id, clean_ref)
        if m is None:
            return {"ok": False, "reactivated": False, "error": f"member {raw_ref!r} not found in scope {scope_id!r}"}
        cur_state = str(m.get("state") or "")
        if cur_state == _b.STATE_RETIRED:
            return {"ok": False, "reactivated": False, "retired": True, "error": f"member {m.get('role_name') or raw_ref!r} is retired"}
        cs = str(m["child_session"])
        was_dormant = cur_state == _b.STATE_DORMANT
        if was_dormant or target_st != cur_state:
            now = _b._now()
            conn.execute(
                "UPDATE roster SET state=?, stopped_ts=NULL, last_seen_ts=?, owner_pid=? WHERE scope_id=? AND child_session=? AND state!='retired'",
                (target_st, now, os.getpid(), scope_id, cs),
            )
        updated = member_row(conn, scope_id, cs)
        return {
            "ok": True,
            "reactivated": was_dormant,
            "already_live": not was_dormant,
            "scope_id": scope_id,
            "member_name": str((updated or m).get("role_name") or clean_ref),
            "child_session": cs,
            "state": str((updated or {}).get("state") or target_st),
            "roster": updated,
        }

    res = _b._run_immediate(conn, _op)
    if res.get("ok") and res.get("roster") is not None:
        _b._partition_sync_member(conn, scope_id, res.get("roster"))
    return res

def roster_depart(conn: sqlite3.Connection, scope_id: str, child_session: str, status: str = "done", summary: str = "") -> bool:
    def _op() -> bool:
        m = member_row(conn, scope_id, child_session)
        cs = str(m["child_session"]) if m else child_session
        now = _b._now()
        return bool(conn.execute("UPDATE roster SET state=CASE WHEN state IN ('retired', 'dormant') THEN state ELSE 'idle' END, stopped_ts=?, last_seen_ts=? WHERE scope_id=? AND child_session=?",
                                 (now, now, scope_id, cs)).rowcount)
    return bool(_b._run_immediate(conn, _op))

def is_scope_manager(
    conn: sqlite3.Connection,
    scope_id: str,
    session_id: str,
    *,
    canon_caller: str = "",
    scope_row: dict[str, Any] | None = None,
) -> bool:
    """Single bus SSOT: True iff caller is Primary (root owner), direct scope owner, or an active coordinator/lead for scope_id."""
    sess = str(session_id or "").strip()
    canon = str(canon_caller or "").strip()
    if not canon and sess:
        _m_self = member_row(conn, scope_id, sess)
        canon = str((_m_self or {}).get("child_session") or sess).strip()
    if not (sess or canon):
        return False
    sc = scope_row if isinstance(scope_row, dict) and scope_row else (_b.scope_get(conn, scope_id) or {})
    if not sc:
        return False
    root_id = str(sc.get("root_swarm_id") or scope_id).strip()
    root_sc = (_b.scope_get(conn, root_id) or sc) if root_id and root_id != scope_id else sc
    owners = {
        str(sc.get("owner_session") or "").strip(),
        str((root_sc or {}).get("owner_session") or "").strip(),
    } - {""}
    if canon in owners or sess in owners:
        return True
    _is_coord_fn = getattr(_b._policies, "is_coordinator_role", None)
    def _is_coord(rp: str) -> bool:
        if callable(_is_coord_fn):
            return bool(_is_coord_fn(rp))
        return str(rp or "").strip().lower() in ("coordinator", "lead")
    for sid_cand in dict.fromkeys(x for x in (canon, sess) if x):
        m = member_row(conn, scope_id, sid_cand)
        if m is not None and str(m.get("state") or "").strip().lower() != _b.STATE_RETIRED and _is_coord(str(m.get("role_profile") or "")):
            return True
    parent_sid = str(sc.get("parent_scope_id") or "").strip()
    if parent_sid:
        for anc_sid in dict.fromkeys(x for x in (parent_sid, root_id) if x and x != scope_id):
            for sid_cand in dict.fromkeys(x for x in (canon, sess) if x):
                am = member_row(conn, anc_sid, sid_cand)
                if am is not None and str(am.get("state") or "").strip().lower() != _b.STATE_RETIRED and _is_coord(str(am.get("role_profile") or "")):
                    return True
    return False


def _step_is_frozen_waiting(step: dict[str, Any] | sqlite3.Row) -> bool:
    """True when a step is parked in waiting due to an open freeze escalation."""
    status = str(step["status"] or "").strip().lower()
    if status != "waiting":
        return False
    esc_raw = step["escalation_json"]
    if not esc_raw:
        return False
    esc = _b._parse_meta(esc_raw)
    if not isinstance(esc, dict):
        return False
    return bool(
        esc.get("frozen")
        or (esc.get("state") == "open" and "frozen after " in str(esc.get("question") or "").lower())
    )


def _step_is_verdict_waiting_only(conn: sqlite3.Connection, scope_id: str, step: dict[str, Any] | sqlite3.Row) -> bool:
    """True when a waiting step has already submitted a delta and is solely awaiting an independent verdict."""
    status = str(step["status"] or "").strip().lower()
    if status != "waiting":
        return False
    if int(step["requires_verdict"] or 0) != 1:
        return False
    esc_raw = step["escalation_json"]
    if esc_raw:
        esc = _b._parse_meta(esc_raw)
        if isinstance(esc, dict) and (esc.get("frozen") or esc.get("state") == "open"):
            return False
    sid_i = int(step["step_id"] or 0)
    att_i = max(1, int(step["attempt"] or 1))
    hit = conn.execute(
        "SELECT 1 FROM artifacts WHERE scope_id=? AND step_id=? AND attempt>=? AND type='delta' LIMIT 1",
        (scope_id, sid_i, att_i),
    ).fetchone()
    return hit is not None


def _resolve_step_esc_and_claims_tx(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    esc_raw: Any,
    *,
    resolved_by: str,
    actor_session: str,
    now: float,
) -> str:
    """Inside a write transaction, resolve a non-human step escalation + linked message and release step claims."""
    new_esc_raw = str(esc_raw or "")
    if esc_raw:
        esc = _b._parse_meta(esc_raw)
        if isinstance(esc, dict) and esc.get("state") == "open" and str(esc.get("audience") or "").lower() != "human":
            esc.update({"state": "resolved", "resolved_by": resolved_by, "resolved_ts": now, "updated_ts": now})
            new_esc_raw = json.dumps(esc, ensure_ascii=False)
            smid = int(esc.get("msg_id") or 0)
            if smid > 0:
                conn.execute(
                    "UPDATE messages SET resolved_ts=COALESCE(resolved_ts, ?),"
                    " resolved_by=CASE WHEN resolved_by='' THEN ? ELSE resolved_by END"
                    " WHERE scope_id=? AND id=? AND kind='need_decision' AND resolved_ts IS NULL"
                    " AND COALESCE(lower(audience), '')!='human'",
                    (now, resolved_by, scope_id, smid),
                )
    step_holder = f"step:{int(step_id)}"
    rel_rows = conn.execute(
        "SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session=?",
        (scope_id, step_holder),
    ).fetchall()
    if rel_rows:
        conn.execute("DELETE FROM claims WHERE scope_id=? AND holder_session=?", (scope_id, step_holder))
        for rr in rel_rows:
            _b._log_claim_history(
                conn,
                scope_id,
                str(rr["item"]),
                holder_session=step_holder,
                action="release",
                actor_session=actor_session,
                lease_gen=int(rr["lease_gen"] or 1),
                ts=now,
                expires_ts=float(rr["expires_ts"] or 0.0),
            )
    return new_esc_raw


def member_open_steps(conn: sqlite3.Connection, scope_id: str, child_session: str) -> list[dict[str, Any]]:
    """Return non-terminal / frozen steps owned by *child_session* (excluding pure verdict-awaiting submissions)."""
    if not (scope_id and child_session):
        return []
    m = member_row(conn, scope_id, child_session) or resolve_member(conn, scope_id, child_session)
    if m is None:
        return []
    cs = str(m.get("child_session") or "").strip()
    tip = str(m.get("tip_session_id") or "").strip()
    rel_ids = tuple(dict.fromkeys(x for x in (cs, child_session, tip) if x))
    if not rel_ids:
        return []
    ph = ",".join("?" * len(rel_ids))
    rows = conn.execute(
        f"SELECT step_id, name, role_profile, status, attempt, requires_verdict, escalation_json"
        f" FROM steps WHERE scope_id=? AND child_session IN ({ph})"
        f" AND status IN ('pending', 'active', 'waiting', 'paused', 'blocked', 'failed')"
        f" ORDER BY step_id ASC",
        (scope_id, *rel_ids),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        if _step_is_verdict_waiting_only(conn, scope_id, r):
            continue
        esc = _b._parse_meta(r["escalation_json"]) if r["escalation_json"] else {}
        is_frozen = _step_is_frozen_waiting(r)
        has_open_esc = bool(isinstance(esc, dict) and esc.get("state") == "open")
        out.append(
            {
                "step_id": int(r["step_id"]),
                "name": str(r["name"] or f"step-{int(r['step_id'])}"),
                "role_profile": str(r["role_profile"] or ""),
                "status": str(r["status"] or ""),
                "attempt": int(r["attempt"] or 1),
                "frozen": is_frozen,
                "has_open_escalation": has_open_esc,
            }
        )
    return out


def roster_retire(
    conn: sqlite3.Connection,
    scope_id: str,
    child_session: str,
    summary: str = "",
    *,
    fail_waiting: bool = True,
    step_disposition: str | None = None,
) -> bool:
    disp = str(step_disposition or "").strip().lower()
    if disp not in ("", "skip", "cancel", "requeue"):
        raise ValueError(f"invalid step_disposition {step_disposition!r}")
    retire_reason = str(summary or "member retired").strip()[:500]

    def _op() -> bool:
        m = member_row(conn, scope_id, child_session)
        if m is None:
            return False
        cs, tip, now = str(m["child_session"]), str(m.get("tip_session_id") or ""), _b._now()
        role_nm = str(m.get("role_name") or "").strip()
        rel_ids = tuple(dict.fromkeys(x for x in (cs, child_session, tip) if x))
        ph = ",".join("?" * len(rel_ids))
        conn.execute("UPDATE roster SET state='retired', pending_wake=0, stopped_ts=?, last_seen_ts=? WHERE scope_id=? AND child_session=?", (now, now, scope_id, cs))
        rel_claims = conn.execute(
            f"SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session IN ({ph})",
            (scope_id, *rel_ids),
        ).fetchall()
        if rel_claims:
            conn.execute(f"DELETE FROM claims WHERE scope_id=? AND holder_session IN ({ph})", (scope_id, *rel_ids))
            for rr in rel_claims:
                _b._log_claim_history(
                    conn,
                    scope_id,
                    str(rr["item"]),
                    holder_session=str(rr["holder_session"] or cs),
                    action="release",
                    actor_session="roster_retire",
                    lease_gen=int(rr["lease_gen"] or 1),
                    ts=now,
                    expires_ts=float(rr["expires_ts"] or 0.0),
                )

        if disp in ("skip", "cancel", "requeue"):
            owned_rows = conn.execute(
                f"SELECT step_id, status, attempt, requires_verdict, work_packet_json, escalation_json"
                f" FROM steps WHERE scope_id=? AND child_session IN ({ph})"
                f" AND status IN ('pending', 'active', 'waiting', 'paused', 'blocked', 'failed')",
                (scope_id, *rel_ids),
            ).fetchall()
            for sr in owned_rows:
                if _step_is_verdict_waiting_only(conn, scope_id, sr):
                    continue
                sid_i = int(sr["step_id"])
                cur_st = str(sr["status"] or "").strip().lower()
                pkt = _b._parse_meta(sr["work_packet_json"])
                if not isinstance(pkt, dict):
                    pkt = {}
                pkt.update(
                    {
                        "retired_member_cleanup": True,
                        "retired_member": role_nm or cs,
                        "retired_from_status": cur_st,
                        "retired_reason": retire_reason,
                        "retired_ts": now,
                    }
                )
                new_esc = _resolve_step_esc_and_claims_tx(
                    conn,
                    scope_id,
                    sid_i,
                    sr["escalation_json"],
                    resolved_by="member_retired",
                    actor_session="roster_retire",
                    now=now,
                )
                if disp == "skip":
                    pkt["skip_reason"] = f"owner retired: {retire_reason}"
                    conn.execute(
                        "UPDATE steps SET status='skipped', ended_ts=COALESCE(ended_ts, ?),"
                        " work_packet_json=?, escalation_json=? WHERE scope_id=? AND step_id=?",
                        (now, json.dumps(pkt, ensure_ascii=False), new_esc, scope_id, sid_i),
                    )
                elif disp == "cancel":
                    pkt["cancelled"] = True
                    pkt["cancel_reason"] = f"owner retired: {retire_reason}"
                    conn.execute(
                        "UPDATE steps SET status='cancelled', ended_ts=COALESCE(ended_ts, ?),"
                        " work_packet_json=?, escalation_json=? WHERE scope_id=? AND step_id=?",
                        (now, json.dumps(pkt, ensure_ascii=False), new_esc, scope_id, sid_i),
                    )
                else:  # requeue
                    pkt.pop("pause", None)
                    conn.execute(
                        "UPDATE steps SET status='pending', child_session=NULL, subagent_id=NULL,"
                        " ended_ts=NULL, escalation_json='', work_packet_json=? WHERE scope_id=? AND step_id=?",
                        (json.dumps(pkt, ensure_ascii=False), scope_id, sid_i),
                    )
        else:
            owned_rows = conn.execute(
                f"SELECT step_id, status, attempt, requires_verdict, work_packet_json, escalation_json"
                f" FROM steps WHERE scope_id=? AND child_session IN ({ph}) AND status IN ('active', 'waiting', 'paused')",
                (scope_id, *rel_ids),
            ).fetchall()
            for sr in owned_rows:
                sid_i = int(sr["step_id"])
                cur_st = str(sr["status"] or "").strip().lower()
                if not fail_waiting and cur_st == "waiting":
                    # Preserve non-frozen waiting steps (e.g. awaiting verdict), but NEVER leave a
                    # frozen waiting step orphaned in limbo when its seat is retired.
                    if not _step_is_frozen_waiting(sr):
                        continue
                    pkt = _b._parse_meta(sr["work_packet_json"])
                    if not isinstance(pkt, dict):
                        pkt = {}
                    pkt.update(
                        {
                            "retired_member_cleanup": True,
                            "retired_member": role_nm or cs,
                            "retired_from_status": cur_st,
                            "retired_reason": retire_reason,
                            "retired_ts": now,
                        }
                    )
                    new_esc = _resolve_step_esc_and_claims_tx(
                        conn,
                        scope_id,
                        sid_i,
                        sr["escalation_json"],
                        resolved_by="member_retired",
                        actor_session="roster_retire",
                        now=now,
                    )
                    conn.execute(
                        "UPDATE steps SET status='skipped', ended_ts=COALESCE(ended_ts, ?),"
                        " work_packet_json=?, escalation_json=? WHERE scope_id=? AND step_id=?",
                        (now, json.dumps(pkt, ensure_ascii=False), new_esc, scope_id, sid_i),
                    )
                    continue
                new_esc = _resolve_step_esc_and_claims_tx(
                    conn,
                    scope_id,
                    sid_i,
                    sr["escalation_json"],
                    resolved_by="member_retired",
                    actor_session="roster_retire",
                    now=now,
                )
                conn.execute(
                    "UPDATE steps SET status='failed', ended_ts=?, escalation_json=? WHERE scope_id=? AND step_id=?",
                    (now, new_esc, scope_id, sid_i),
                )

        _b._resolve_non_human_escalations_tx(conn, scope_id, target_sessions=rel_ids, by_session="retired", now=now, unwait=False)
        scope = _b.scope_get(conn, scope_id)
        new_holder = (scope.get("owner_session") or _b.OWNER) if scope else _b.OWNER
        for st in conn.execute("SELECT step_id, escalation_json FROM steps WHERE scope_id=? AND escalation_json IS NOT NULL", (scope_id,)).fetchall():
            esc = _b._parse_meta(st["escalation_json"])
            if esc.get("state") == "open" and esc.get("holder") in rel_ids:
                esc.update({"holder": new_holder, "updated_ts": now})
                conn.execute("UPDATE steps SET escalation_json=? WHERE scope_id=? AND step_id=?", (json.dumps(esc, ensure_ascii=False), scope_id, int(st["step_id"])))
        # Escalate open reviews whose quorum becomes unreachable after retiring a required reviewer.
        try:
            open_revs = conn.execute(
                "SELECT id, reviewers_json, quorum_json, votes_json, round FROM reviews WHERE scope_id=? AND state='open'",
                (scope_id,),
            ).fetchall()
        except sqlite3.OperationalError:
            open_revs = []
        rel_set = {x.lower() for x in rel_ids if x}
        role_nm_low = str(m.get("role_name") or "").strip().lower()
        if role_nm_low:
            rel_set.add(role_nm_low)
        for rv in open_revs:
            try:
                rev_list = json.loads(rv["reviewers_json"] or "[]")
            except Exception:
                rev_list = []
            if not isinstance(rev_list, list) or not rev_list:
                continue
            try:
                qd = json.loads(rv["quorum_json"] or "{}")
            except Exception:
                qd = {}
            need_app = max(1, int((qd if isinstance(qd, dict) else {}).get("approve") or (qd if isinstance(qd, dict) else {}).get("k") or len(rev_list)))
            alive_revs = 0
            touches_retired = False
            for entry in rev_list:
                ek = str(entry or "").strip().lstrip("@").strip()
                if not ek:
                    continue
                em = _b.resolve_member(conn, scope_id, ek) or member_row(conn, scope_id, ek)
                if ek.lower() in rel_set or (em is not None and str(em.get("child_session") or "") in rel_ids):
                    touches_retired = True
                    continue
                if em is None or str(em.get("state") or "").strip().lower() != _b.STATE_RETIRED:
                    alive_revs += 1
            if touches_retired and alive_revs < need_app:
                conn.execute(
                    "UPDATE reviews SET state='escalated', updated_ts=? WHERE id=? AND state='open'",
                    (now, int(rv["id"])),
                )
        return True
    ok = bool(_b._run_immediate(conn, _op))
    if ok:
        sc = _b.scope_get(conn, scope_id)
        _b._publish_scope_event(
            conn,
            "lifecycle.retired",
            root_swarm_id=str(sc.get("root_swarm_id") or scope_id) if sc else scope_id,
            scope_id=scope_id,
            session_id=child_session,
            payload={"scope_id": scope_id, "session_id": child_session},
        )
    return ok


def roster_revive(
    conn: sqlite3.Connection,
    scope_id: str,
    child_session: str,
    *,
    reset_worktree: bool = False,
    reason: str = "",
    by_session: str = "",
) -> dict[str, Any]:
    """Atomically revive an explicitly retired member back to STATE_WAITING with audit & event entries."""
    sid = str(scope_id or "").strip()
    cs_in = str(child_session or "").strip()
    if not sid or not cs_in:
        return {"ok": False, "error": "scope_id and child_session are required"}

    def _op() -> dict[str, Any]:
        scope = _b.scope_get(conn, sid)
        if scope is None or str(scope.get("state") or "").strip().lower() != "open" or scope.get("closed_ts"):
            return {"ok": False, "error_code": "scope_not_open", "error": f"scope {sid!r} is closed or cancelled; cannot revive member"}
        m = member_row(conn, sid, cs_in)
        if m is None:
            return {"ok": False, "error": f"member {cs_in!r} not found in scope {sid!r}"}
        cur_state = str(m.get("state") or "").strip().lower()
        if cur_state != _b.STATE_RETIRED:
            return {"ok": False, "error": f"member {cs_in!r} is not retired (state={cur_state!r})"}
        cs = str(m["child_session"])
        now = _b._now()
        new_wt = "" if reset_worktree else str(m.get("worktree_path") or "")
        if reset_worktree:
            conn.execute(
                "UPDATE roster SET state=?, stopped_ts=NULL, pending_wake=0, worktree_path='', last_seen_ts=? WHERE scope_id=? AND child_session=?",
                (_b.STATE_WAITING, now, sid, cs),
            )
        else:
            conn.execute(
                "UPDATE roster SET state=?, stopped_ts=NULL, pending_wake=0, last_seen_ts=? WHERE scope_id=? AND child_session=?",
                (_b.STATE_WAITING, now, sid, cs),
            )
        _b.event_append(
            conn,
            sid,
            "roster_revived",
            actor=cs,
            payload={
                "child_session": cs,
                "role_name": str(m.get("role_name") or ""),
                "reset_worktree": bool(reset_worktree),
                "reason": str(reason or "")[:300],
                "by_session": str(by_session or "")[:128],
            },
        )
        _b.audit_append(
            conn,
            sid,
            actor_session=cs,
            role=str(m.get("role_profile") or ""),
            event_type="roster_revived",
            tool_name="roster_revive",
            decision="allow",
            reason=str(reason or "warm_revive")[:300],
        )
        updated = member_row(conn, sid, cs) or dict(m)
        return {
            "ok": True,
            "scope_id": sid,
            "child_session": cs,
            "state": str(updated.get("state") or _b.STATE_WAITING),
            "stopped_ts": updated.get("stopped_ts"),
            "worktree_path": new_wt,
            "member": updated,
        }

    res = _b._run_immediate(conn, _op)
    if res.get("ok"):
        _b._partition_sync_member(conn, sid, res.get("member"))
        sc = _b.scope_get(conn, sid)
        _b._publish_scope_event(
            conn,
            "lifecycle.revived",
            root_swarm_id=str(sc.get("root_swarm_id") or sid) if sc else sid,
            scope_id=sid,
            session_id=str(res.get("child_session") or cs_in),
            payload={"scope_id": sid, "session_id": str(res.get("child_session") or cs_in)},
        )
    return res

def roster_mark_active(
    conn: sqlite3.Connection,
    scope_id: str,
    child_session: str,
    *,
    revive: bool = False,
    now: float | None = None,
) -> int:
    """Atomically transition a roster member to ``active`` inside ``BEGIN IMMEDIATE``.

    When ``revive=True`` and the member is currently ``retired``, requires an open scope and
    records a revival audit/event entry instead of silently un-retiring via raw SQL.
    """
    sid = str(scope_id or "").strip()
    cs = str(child_session or "").strip()
    if not sid or not cs or conn is None:
        return 0
    ts = float(now) if now is not None else _b._now()

    def _op() -> int:
        if revive:
            m = member_row(conn, sid, cs)
            if m is None:
                return 0
            canon_cs = str(m["child_session"])
            if str(m.get("state") or "").strip().lower() == _b.STATE_RETIRED:
                scope = _b.scope_get(conn, sid)
                if scope is None or str(scope.get("state") or "").strip().lower() != "open" or scope.get("closed_ts"):
                    _write_revive_audit(
                        conn, sid, m, tool_name="roster_mark_active", decision="deny",
                        new_state=_b.STATE_ACTIVE, reason="scope_not_open",
                    )
                    return 0
                _write_revive_audit(
                    conn, sid, m, tool_name="roster_mark_active", decision="allow",
                    new_state=_b.STATE_ACTIVE, reason="explicit revive=True",
                )
            return int(
                conn.execute(
                    "UPDATE roster SET state='active', stopped_ts=NULL, last_seen_ts=? WHERE scope_id=? AND child_session=?",
                    (ts, sid, canon_cs),
                ).rowcount
                or 0
            )
        return int(
            conn.execute(
                "UPDATE roster SET state='active', last_seen_ts=? WHERE scope_id=? AND child_session=? AND state!='retired'",
                (ts, sid, cs),
            ).rowcount
            or 0
        )

    n = int(_b._run_immediate(conn, _op))
    if n > 0:
        _b._partition_sync_member(conn, sid, member_row(conn, sid, cs))
    return n


def roster_mark_cancelled(
    conn: sqlite3.Connection,
    scope_id: str,
    child_session: str,
    *,
    now: float | None = None,
) -> int:
    """Atomically mark a non-retired roster member ``cancelled`` inside ``BEGIN IMMEDIATE``."""
    sid = str(scope_id or "").strip()
    cs = str(child_session or "").strip()
    if not sid or not cs or conn is None:
        return 0
    ts = float(now) if now is not None else _b._now()

    def _op() -> int:
        return int(
            conn.execute(
                "UPDATE roster SET state='cancelled', pending_wake=0, stopped_ts=? "
                "WHERE scope_id=? AND child_session=? AND state!='retired'",
                (ts, sid, cs),
            ).rowcount
            or 0
        )

    n = int(_b._run_immediate(conn, _op))
    if n > 0:
        _b._partition_sync_member(conn, sid, member_row(conn, sid, cs))
    return n


def roster_mark_paused(
    conn: sqlite3.Connection,
    scope_id: str,
    child_session: str,
    *,
    now: float | None = None,
) -> int:
    """Atomically mark a non-retired roster member ``paused`` inside ``BEGIN IMMEDIATE``."""
    sid = str(scope_id or "").strip()
    cs = str(child_session or "").strip()
    if not sid or not cs or conn is None:
        return 0
    ts = float(now) if now is not None else _b._now()

    def _op() -> int:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(roster)").fetchall()}
        pw_set = ", pending_wake=0" if "pending_wake" in cols else ""
        return int(
            conn.execute(
                f"UPDATE roster SET state='paused', last_seen_ts=?{pw_set} "
                "WHERE scope_id=? AND child_session=? AND state!='retired'",
                (ts, sid, cs),
            ).rowcount
            or 0
        )

    n = int(_b._run_immediate(conn, _op))
    if n > 0:
        _b._partition_sync_member(conn, sid, member_row(conn, sid, cs))
    return n


def roster_resume_paused(
    conn: sqlite3.Connection,
    scope_id: str,
    child_session: str,
    *,
    now: float | None = None,
) -> int:
    """Atomically transition a ``paused`` roster member back to ``active`` inside ``BEGIN IMMEDIATE``."""
    sid = str(scope_id or "").strip()
    cs = str(child_session or "").strip()
    if not sid or not cs or conn is None:
        return 0
    ts = float(now) if now is not None else _b._now()

    def _op() -> int:
        return int(
            conn.execute(
                "UPDATE roster SET state='active', last_seen_ts=? "
                "WHERE scope_id=? AND child_session=? AND state='paused'",
                (ts, sid, cs),
            ).rowcount
            or 0
        )

    n = int(_b._run_immediate(conn, _op))
    if n > 0:
        _b._partition_sync_member(conn, sid, member_row(conn, sid, cs))
    return n


def resolve_member(conn: sqlite3.Connection, scope_id: str, ref: str) -> dict[str, Any] | None:
    target = (ref or "").strip()
    if not target:
        return None
    members = roster_list(conn, scope_id)
    for pool in ([m for m in members if m.get("state") != _b.STATE_RETIRED], members):
        for m in pool:
            if target in (m.get("child_session"), m.get("tip_session_id"), m.get("subagent_id")) or (m.get("role_name") or "").strip().lower() == target.lower():
                return m
    return None

def score_warm_affinity(
    conn: sqlite3.Connection,
    scope_id: str,
    required_paths: list[str] | None = None,
    required_role: str | None = None,
) -> list[dict[str, Any]]:
    """Contract-Net affinity scorer ranking warm non-retired teammates by role match & path overlap."""
    req_role = _b._policies.resolve_role_profile(str(required_role)).name if required_role else ""
    req_paths = [_b.normalize_claim_item(p) for p in (required_paths or []) if _b.normalize_claim_item(p)]
    members = roster_list(conn, scope_id)
    steps = _b.step_list(conn, scope_id)
    active_sessions = {str(s.get("child_session") or "") for s in steps if s.get("status") == "active"}
    done_counts: dict[str, int] = {}
    for s in steps:
        if s.get("status") == "done" and s.get("child_session"):
            cs = str(s["child_session"])
            done_counts[cs] = done_counts.get(cs, 0) + 1

    ranked: list[dict[str, Any]] = []
    for m in members:
        st = str(m.get("state") or "")
        if st == _b.STATE_RETIRED:
            continue
        cs = str(m.get("child_session") or "")
        if not cs or cs.startswith("spawning:"):
            continue
        rp = _b._policies.resolve_role_profile(str(m.get("role_profile") or "coder")).name
        score = 0
        if req_role and rp == req_role:
            score += 40
        if st in (_b.STATE_WAITING, _b.STATE_IDLE, _b.STATE_DORMANT):
            score += 15
        if cs in active_sessions:
            score -= 50
        score += min(30, done_counts.get(cs, 0) * 10)
        try:
            ap = [_b.normalize_claim_item(p) for p in json.loads(m.get("allowed_paths_json") or "[]") if _b.normalize_claim_item(p)]
        except Exception:
            ap = []
        overlap = 0
        for rp_item in req_paths:
            if any(rp_item == a or rp_item.startswith(a.rstrip("\\/") + os.sep) or a.startswith(rp_item.rstrip("\\/") + os.sep) for a in ap):
                overlap += 1
        score += overlap * 20
        ranked.append({
            "child_session": cs,
            "role_name": str(m.get("role_name") or ""),
            "role_profile": rp,
            "state": st,
            "score": score,
            "path_overlap": overlap,
            "done_steps": done_counts.get(cs, 0),
        })
    ranked.sort(key=lambda x: (x["score"], x["path_overlap"], x["done_steps"]), reverse=True)
    return ranked
