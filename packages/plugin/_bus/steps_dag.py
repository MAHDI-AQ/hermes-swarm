"""Swarm bus submodule: steps_dag."""
from __future__ import annotations

import json, os, re, sqlite3
from typing import Any

from ._ref import bus_ref as _b

def step_claim_ready(conn: sqlite3.Connection, scope_id: str, session_id: str, *, step_id: int = 0, role_profile: str = "") -> dict[str, Any]:
    """Atomically claim an unassigned ready pending step under BEGIN IMMEDIATE."""
    if not scope_id or not (session_id or "").strip():
        raise ValueError("scope_id and session_id are required")
    req_sid = max(0, int(step_id or 0))
    req_role = _b._policies.resolve_role_profile(role_profile).name if (role_profile or "").strip() else ""
    def _op() -> dict[str, Any]:
        m = _b.member_row(conn, scope_id, session_id)
        canon = str(m["child_session"]) if m else str(session_id).strip()
        rows = conn.execute("SELECT * FROM steps WHERE scope_id=? ORDER BY step_id ASC", (scope_id,)).fetchall()
        smap = {int(r["step_id"]): str(r["status"]) for r in rows}
        unassigned_ready = [
            r for r in rows
            if r["status"] == "pending"
            and not str(r["child_session"] or "").strip()
            and _b._deps_satisfied(r, smap)
        ]
        if req_sid > 0:
            chosen = next((r for r in unassigned_ready if int(r["step_id"]) == req_sid), None)
        elif req_role:
            chosen = next(
                (r for r in unassigned_ready if _b._policies.resolve_role_profile(str(r["role_profile"] or "")).name == req_role),
                None,
            )
        else:
            chosen = unassigned_ready[0] if unassigned_ready else None
        if chosen is None:
            return {"ok": False, "claimed": False, "step_id": 0, "step": None, "error": "no matching unassigned ready step"}
        sid_chosen = int(chosen["step_id"])
        cur = conn.execute(
            "UPDATE steps SET status='active', child_session=?, started_ts=COALESCE(started_ts, ?)"
            " WHERE scope_id=? AND step_id=? AND status='pending' AND COALESCE(child_session, '')=''",
            (canon, _b._now(), scope_id, sid_chosen),
        )
        if cur.rowcount != 1:
            return {"ok": False, "claimed": False, "step_id": 0, "step": None, "error": "step claimed concurrently"}
        claimed = _b.step_get(conn, scope_id, sid_chosen)
        return {"ok": True, "claimed": True, "step_id": sid_chosen, "step": claimed}
    return _b._run_immediate(conn, _op)

def _rewire_dep_expr(expr: Any, old_id: int, new_ids: list[int]) -> Any:
    if isinstance(expr, bool):
        return expr
    if isinstance(expr, (int, str)):
        try:
            if int(expr) == old_id:
                return list(new_ids)
            return int(expr)
        except (TypeError, ValueError):
            return expr
    if isinstance(expr, list):
        out: list[Any] = []
        for item in expr:
            rep = _rewire_dep_expr(item, old_id, new_ids)
            if isinstance(rep, list) and not isinstance(item, list):
                out.extend(rep)
            else:
                out.append(rep)
        return out
    if isinstance(expr, dict):
        nd: dict[str, Any] = {}
        for k, v in expr.items():
            if k in ("all", "any", "on_fail") and isinstance(v, list):
                nd[k] = _rewire_dep_expr(v, old_id, new_ids)
            elif k == "quorum" and isinstance(v, dict):
                q = dict(v)
                if isinstance(q.get("of"), list):
                    q["of"] = _rewire_dep_expr(q["of"], old_id, new_ids)
                nd[k] = q
            else:
                nd[k] = _rewire_dep_expr(v, old_id, new_ids)
        return nd
    return expr

def _extract_dep_ids(expr: Any) -> set[int]:
    out: set[int] = set()
    if isinstance(expr, bool):
        return out
    if isinstance(expr, (int, str)):
        try:
            v = int(expr)
            if v > 0:
                out.add(v)
        except (TypeError, ValueError):
            pass
        return out
    if isinstance(expr, (list, tuple, set)):
        for x in expr:
            out |= _extract_dep_ids(x)
        return out
    if isinstance(expr, dict):
        for k in ("all", "any", "on_fail"):
            if k in expr:
                out |= _extract_dep_ids(expr[k])
        if isinstance(expr.get("quorum"), dict):
            out |= _extract_dep_ids(expr["quorum"].get("of"))
    return out

def _sync_member_roster_after_step_stop_tx(conn: sqlite3.Connection, scope_id: str, child_session: str, now: float) -> None:
    """Atomically park a non-coordinator active roster member to waiting if no open steps remain for it."""
    cs = str(child_session or "").strip()
    if not (scope_id and cs):
        return
    m = _b.member_row(conn, scope_id, cs)
    if m is None:
        return
    if _b._policies.is_coordinator_role(str(m.get("role_profile") or "")) or str(m.get("state") or "") != _b.STATE_ACTIVE:
        return
    canon = str(m["child_session"])
    tip = str(m.get("tip_session_id") or "")
    rel_ids = tuple(dict.fromkeys(x for x in (canon, cs, tip) if x))
    ph = ",".join("?" * len(rel_ids))
    still_open = conn.execute(
        f"SELECT 1 FROM steps WHERE scope_id=? AND child_session IN ({ph}) AND status IN ('pending', 'active', 'waiting') LIMIT 1",
        (scope_id, *rel_ids),
    ).fetchone()
    if still_open is None:
        conn.execute(
            "UPDATE roster SET state='waiting', pending_wake=0, stopped_ts=COALESCE(stopped_ts, ?), last_seen_ts=?"
            " WHERE scope_id=? AND child_session=? AND state='active'",
            (now, now, scope_id, canon),
        )

def _insert_subtasks_dag_tx(
    conn: sqlite3.Connection,
    scope_id: str,
    subtasks: list[dict[str, Any]],
    *,
    default_role: str = "coder",
    default_kind: str = "lane",
    default_deps: Any = None,
    default_requires_verdict: Any = 0,
    default_git_base_sha: str = "",
    default_race_group: str = "",
    name_prefix: str = "step",
    split_from_step: int | None = None,
    wave_num: int = 1,
) -> tuple[list[int], str | None]:
    """Validate and insert a batch of DAG subtasks atomically inside an active transaction."""
    safe_default_role = str(default_role or "coder").strip().lower()
    if not safe_default_role or _b._policies.is_coordinator_role(safe_default_role):
        safe_default_role = "coder"
    eff_wave = max(1, int(wave_num or 1))
    created_ids: list[int] = []
    for idx, raw_sub in enumerate(subtasks):
        sub = raw_sub if isinstance(raw_sub, dict) else {"name": str(raw_sub)}
        sname = str(sub.get("name") or sub.get("lane_key") or f"{name_prefix}-{idx + 1}").strip()[:128]
        raw_role = str(sub.get("role_profile") or sub.get("role") or "").strip().lower()
        srole = raw_role if raw_role else safe_default_role
        skind = str(sub.get("kind") or default_kind or "lane").strip().lower()
        raw_pkt = sub.get("work_packet")
        pkt: dict[str, Any] = dict(raw_pkt) if isinstance(raw_pkt, dict) else {}
        if sub.get("objective") and "objective" not in pkt:
            pkt["objective"] = str(sub["objective"])
        if sub.get("allowed_paths") and "allowed_paths" not in pkt:
            ap = sub["allowed_paths"]
            pkt["allowed_paths"] = list(ap) if isinstance(ap, (list, tuple, set)) else [str(ap)]
        if split_from_step:
            pkt["split_from_step"] = int(split_from_step)
        raw_deps = sub.get("depends_on")
        idx_deps = sub.get("depends_on_indices")
        resolved_idx = (
            [created_ids[int(i)] for i in idx_deps if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < idx]
            if isinstance(idx_deps, list)
            else []
        )
        if isinstance(idx_deps, list) or raw_deps is not None:
            if raw_deps is None:
                eff_deps: Any = list(dict.fromkeys(resolved_idx))
            elif not resolved_idx:
                eff_deps = _b._normalize_depends_on(raw_deps)
            else:
                ext_norm = _b._normalize_depends_on(raw_deps)
                if isinstance(ext_norm, dict):
                    merged = dict(ext_norm)
                    raw_all = merged.get("all")
                    cur_all = raw_all if isinstance(raw_all, list) else []
                    merged["all"] = list(dict.fromkeys([*resolved_idx, *cur_all]))
                    eff_deps = merged
                elif isinstance(ext_norm, list):
                    eff_deps = list(dict.fromkeys([*resolved_idx, *ext_norm]))
                else:
                    eff_deps = list(dict.fromkeys([*resolved_idx, ext_norm]))
        else:
            eff_deps = default_deps if default_deps is not None else []
        req_v = 1 if sub.get("requires_verdict", default_requires_verdict) else 0
        ev_cmd = str(sub.get("evidence_cmd") or "").strip()
        lk = str(sub.get("lane_key") or sname).strip()[:128]
        rg = str(sub.get("race_group") or default_race_group or "").strip()[:128]
        max_att = max(1, int(sub.get("max_attempts") or _b._policies.resolve_role_profile(srole).max_attempts))
        step_wave = max(1, int(sub.get("wave_num") or eff_wave))
        new_id = int(conn.execute(
            "INSERT INTO steps(scope_id, name, role_profile, kind, status, attempt, max_attempts, wave_num, depends_on_json,"
            " work_packet_json, requires_verdict, evidence_cmd, git_base_sha, lane_key, race_group)"
            " VALUES(?, ?, ?, ?, 'pending', 1, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (scope_id, sname, srole, skind, max_att, step_wave, json.dumps(_b._normalize_depends_on(eff_deps), ensure_ascii=False),
             json.dumps(pkt, ensure_ascii=False), req_v, ev_cmd, default_git_base_sha, lk, rg),
        ).lastrowid or 0)
        created_ids.append(new_id)
    return created_ids, None

def plan_steps(
    conn: sqlite3.Connection,
    scope_id: str,
    subtasks: list[dict[str, Any]],
    *,
    actor_session: str = "",
    default_role: str = "coder",
    kind: str = "lane",
    git_base_sha: str = "",
    wave_num: int = 1,
) -> dict[str, Any]:
    """Atomically plan ready/pending DAG steps inside scope_id without modifying or skipping any coordinator anchor step."""
    if not scope_id:
        raise ValueError("scope_id is required")
    if not isinstance(subtasks, list) or not subtasks:
        raise ValueError("subtasks must be a non-empty list")

    def _op() -> dict[str, Any]:
        scope = _b.scope_get(conn, scope_id)
        if scope is None or scope.get("state") != "open" or scope.get("closed_ts"):
            return {"ok": False, "error": f"scope {scope_id!r} is missing or closed"}
        existing_ids = {
            int(r["step_id"])
            for r in conn.execute("SELECT step_id FROM steps WHERE scope_id=?", (scope_id,)).fetchall()
        }
        for idx, raw_sub in enumerate(subtasks):
            sub = raw_sub if isinstance(raw_sub, dict) else {"name": str(raw_sub)}
            idx_deps = sub.get("depends_on_indices")
            if isinstance(idx_deps, list):
                for i in idx_deps:
                    if isinstance(i, bool) or not isinstance(i, int) or i < 0 or i >= idx:
                        return {"ok": False, "error": "Cycle detected: planned step depends_on_indices must reference earlier subtasks only."}
            ext_check = _extract_dep_ids(_b._normalize_depends_on(sub.get("depends_on")))
            missing = ext_check - existing_ids
            if missing:
                return {"ok": False, "error": f"Unknown depends_on step_id(s): {sorted(missing)}"}
        created_ids, err = _insert_subtasks_dag_tx(
            conn,
            scope_id,
            subtasks,
            default_role=default_role,
            default_kind=kind,
            default_git_base_sha=str(git_base_sha or ""),
            name_prefix="step",
            wave_num=wave_num,
        )
        if err:
            return {"ok": False, "error": err}
        created_rows = [_b.step_get(conn, scope_id, cid) for cid in created_ids]
        return {
            "ok": True,
            "scope_id": scope_id,
            "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
            "created_step_ids": created_ids,
            "steps": [r for r in created_rows if r is not None],
            "actor_session": actor_session,
        }

    res = _b._run_immediate(conn, _op)
    if not res.get("ok", True):
        return res
    _b._publish_scope_event(
        conn,
        "steps.planned",
        root_swarm_id=str(res.get("root_swarm_id") or scope_id),
        scope_id=scope_id,
        payload={"created_step_ids": res["created_step_ids"]},
    )
    return res

def step_skip(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    *,
    reason: str = "skipped",
    actor_session: str = "",
    force: bool = False,
) -> dict[str, Any]:
    """Atomically skip a non-coordinator step (or forced step), release step claims, and sync roster."""
    if not scope_id or int(step_id or 0) <= 0:
        raise ValueError("scope_id and valid step_id are required")
    sid_i = int(step_id)
    clean_reason = str(reason or "skipped").strip()[:1000]

    def _op() -> dict[str, Any]:
        st = _b.step_get(conn, scope_id, sid_i)
        if st is None:
            return {"ok": False, "error": f"step #{sid_i} not found in scope {scope_id!r}"}
        rp = str(st.get("role_profile") or "").strip().lower()
        if not force and _b._policies.is_coordinator_role(rp):
            return {
                "ok": False,
                "error": f"Refused: cannot skip coordinator/lead orchestration step #{sid_i} ({rp}) without force=True.",
                "step_id": sid_i,
                "status": str(st.get("status") or ""),
            }
        if str(st.get("status") or "") in ("done", "skipped"):
            return {"ok": True, "already": True, "scope_id": scope_id, "step_id": sid_i, "status": str(st.get("status") or "")}
        now = _b._now()
        pkt = _b._parse_meta(st.get("work_packet_json"))
        pkt["skip_reason"] = clean_reason
        if actor_session:
            pkt["skipped_by"] = actor_session
        esc_raw = st.get("escalation_json")
        if esc_raw:
            esc = _b._parse_meta(esc_raw)
            if esc.get("state") == "open" and str(esc.get("audience") or "").lower() != "human":
                esc.update({"state": "resolved", "resolved_by": "step_skipped", "resolved_ts": now, "updated_ts": now})
                esc_raw = json.dumps(esc, ensure_ascii=False)
        conn.execute(
            "UPDATE steps SET status='skipped', ended_ts=COALESCE(ended_ts, ?), work_packet_json=?, escalation_json=? WHERE scope_id=? AND step_id=?",
            (now, json.dumps(pkt, ensure_ascii=False), esc_raw, scope_id, sid_i),
        )
        rel_rows = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session=?", (scope_id, f"step:{sid_i}")).fetchall()
        conn.execute("DELETE FROM claims WHERE scope_id=? AND holder_session=?", (scope_id, f"step:{sid_i}"))
        for rr in rel_rows:
            _b._log_claim_history(conn, scope_id, str(rr["item"]), holder_session=f"step:{sid_i}", action="release", actor_session=actor_session or "step_skip", lease_gen=int(rr["lease_gen"] or 1), ts=now, expires_ts=float(rr["expires_ts"] or 0.0))
        _sync_member_roster_after_step_stop_tx(conn, scope_id, str(st.get("child_session") or ""), now)
        return {"ok": True, "already": False, "scope_id": scope_id, "step_id": sid_i, "status": "skipped", "step": _b.step_get(conn, scope_id, sid_i)}

    return _b._run_immediate(conn, _op)

def step_cancel(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    *,
    reason: str = "cancelled",
    actor_session: str = "",
    force: bool = False,
) -> dict[str, Any]:
    """Atomically cancel/retire a step, mark work_packet cancelled=True, release step claims, and sync roster."""
    if not scope_id or int(step_id or 0) <= 0:
        raise ValueError("scope_id and valid step_id are required")
    sid_i = int(step_id)
    clean_reason = str(reason or "cancelled").strip()[:1000]

    def _op() -> dict[str, Any]:
        st = _b.step_get(conn, scope_id, sid_i)
        if st is None:
            return {"ok": False, "error": f"step #{sid_i} not found in scope {scope_id!r}"}
        rp = str(st.get("role_profile") or "").strip().lower()
        if not force and _b._policies.is_coordinator_role(rp):
            return {
                "ok": False,
                "error": f"Refused: cannot cancel coordinator/lead orchestration step #{sid_i} ({rp}) without force=True.",
                "step_id": sid_i,
                "status": str(st.get("status") or ""),
            }
        now = _b._now()
        pkt = _b._parse_meta(st.get("work_packet_json"))
        pkt["cancelled"] = True
        pkt["cancel_reason"] = clean_reason
        if actor_session:
            pkt["cancelled_by"] = actor_session
        esc_raw = st.get("escalation_json")
        if esc_raw:
            esc = _b._parse_meta(esc_raw)
            if esc.get("state") == "open":
                esc.update({"state": "resolved", "resolved_by": "step_cancelled", "resolved_ts": now, "updated_ts": now})
                esc_raw = json.dumps(esc, ensure_ascii=False)
        conn.execute(
            "UPDATE steps SET status='skipped', ended_ts=COALESCE(ended_ts, ?), work_packet_json=?, escalation_json=? WHERE scope_id=? AND step_id=?",
            (now, json.dumps(pkt, ensure_ascii=False), esc_raw, scope_id, sid_i),
        )
        rel_rows = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session=?", (scope_id, f"step:{sid_i}")).fetchall()
        conn.execute("DELETE FROM claims WHERE scope_id=? AND holder_session=?", (scope_id, f"step:{sid_i}"))
        for rr in rel_rows:
            _b._log_claim_history(conn, scope_id, str(rr["item"]), holder_session=f"step:{sid_i}", action="release", actor_session=actor_session or "step_cancel", lease_gen=int(rr["lease_gen"] or 1), ts=now, expires_ts=float(rr["expires_ts"] or 0.0))
        _sync_member_roster_after_step_stop_tx(conn, scope_id, str(st.get("child_session") or ""), now)
        return {"ok": True, "cancelled": True, "scope_id": scope_id, "step_id": sid_i, "status": "skipped", "step": _b.step_get(conn, scope_id, sid_i)}

    return _b._run_immediate(conn, _op)

def step_reparent(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    *,
    depends_on: Any = None,
    child_session: str | None = None,
    lane_key: str | None = None,
    actor_session: str = "",
) -> dict[str, Any]:
    """Atomically rewire step dependencies (cycle-checked) and/or reassign child_session/lane_key."""
    if not scope_id or int(step_id or 0) <= 0:
        raise ValueError("scope_id and valid step_id are required")
    sid_i = int(step_id)

    def _op() -> dict[str, Any]:
        st = _b.step_get(conn, scope_id, sid_i)
        if st is None:
            return {"ok": False, "error": f"step #{sid_i} not found in scope {scope_id!r}"}
        updates: list[str] = []
        params: list[Any] = []
        if depends_on is not None:
            norm_deps = _b._normalize_depends_on(depends_on)
            new_dep_ids = _extract_dep_ids(norm_deps)
            all_steps = conn.execute("SELECT step_id, depends_on_json FROM steps WHERE scope_id=?", (scope_id,)).fetchall()
            existing_ids = {int(r["step_id"]) for r in all_steps}
            missing = new_dep_ids - existing_ids
            if missing:
                return {"ok": False, "error": f"Unknown depends_on step_id(s): {sorted(missing)}"}
            # Ensure sid_i cannot depend on itself or any step that transitively depends on sid_i
            dependents: dict[int, set[int]] = {}
            for r in all_steps:
                rid = int(r["step_id"])
                for d in _extract_dep_ids(_b._decode_json_val(r["depends_on_json"])):
                    dependents.setdefault(d, set()).add(rid)
            closure: set[int] = {sid_i}
            queue = [sid_i]
            while queue:
                cur_id = queue.pop()
                for nxt in dependents.get(cur_id, ()):
                    if nxt not in closure:
                        closure.add(nxt)
                        queue.append(nxt)
            if new_dep_ids & closure:
                return {"ok": False, "error": f"Cycle detected: step #{sid_i} cannot depend on itself or downstream step(s) {sorted(new_dep_ids & closure)}."}
            updates.append("depends_on_json=?")
            params.append(json.dumps(norm_deps, ensure_ascii=False))
        if child_session is not None:
            updates.append("child_session=?")
            params.append(str(child_session or "").strip() or None)
        if lane_key is not None:
            updates.append("lane_key=?")
            params.append(str(lane_key or "").strip()[:128])
        if updates:
            pkt = _b._parse_meta(st.get("work_packet_json"))
            if actor_session:
                pkt["reparented_by"] = actor_session
            updates.append("work_packet_json=?")
            params.append(json.dumps(pkt, ensure_ascii=False))
            conn.execute(f"UPDATE steps SET {', '.join(updates)} WHERE scope_id=? AND step_id=?", (*params, scope_id, sid_i))
        return {"ok": True, "scope_id": scope_id, "step_id": sid_i, "step": _b.step_get(conn, scope_id, sid_i)}

    return _b._run_immediate(conn, _op)

def step_split(conn: sqlite3.Connection, scope_id: str, parent_step_id: int, subtasks: list[dict[str, Any]], *, actor_session: str = "") -> dict[str, Any]:
    """Atomically split a non-coordinator parent_step_id into ordered/DAG subtasks and rewire downstream depends_on references."""
    if not scope_id or int(parent_step_id or 0) <= 0:
        raise ValueError("scope_id and valid parent_step_id are required")
    if not isinstance(subtasks, list) or not subtasks:
        raise ValueError("subtasks must be a non-empty list")
    pid = int(parent_step_id)
    def _op() -> dict[str, Any]:
        pstep = _b.step_get(conn, scope_id, pid)
        if pstep is None:
            raise ValueError(f"step #{pid} not found in scope {scope_id!r}")
        pstep_role = str(pstep.get("role_profile") or "").strip().lower()
        if _b._policies.is_coordinator_role(pstep_role):
            return {
                "ok": False,
                "error": f"Refused: cannot split or skip coordinator/lead anchor step #{pid} ({pstep_role}); use plan_steps(...) instead.",
                "parent_step_id": pid,
            }
        if pstep.get("status") in ("done", "skipped"):
            raise ValueError(f"cannot split terminal step #{pid} ({pstep.get('status')})")
        try:
            orig_deps = json.loads(pstep.get("depends_on_json") or "[]")
        except Exception:
            orig_deps = []
        # Pre-compute transitive downstream closure of pid and validate all subtasks atomically before writes.
        dependents: dict[int, set[int]] = {}
        for row_s in conn.execute("SELECT step_id, depends_on_json FROM steps WHERE scope_id=?", (scope_id,)).fetchall():
            sid_s = int(row_s["step_id"])
            for dep_id in _extract_dep_ids(_b._decode_json_val(row_s["depends_on_json"])):
                dependents.setdefault(dep_id, set()).add(sid_s)
        downstream_closure: set[int] = {pid}
        queue = [pid]
        while queue:
            cur_id = queue.pop()
            for nxt_id in dependents.get(cur_id, ()):
                if nxt_id not in downstream_closure:
                    downstream_closure.add(nxt_id)
                    queue.append(nxt_id)
        for idx, raw_sub in enumerate(subtasks):
            sub = raw_sub if isinstance(raw_sub, dict) else {"name": str(raw_sub)}
            idx_deps = sub.get("depends_on_indices")
            if isinstance(idx_deps, list):
                for i in idx_deps:
                    if isinstance(i, bool) or not isinstance(i, int) or i < 0 or i >= idx:
                        return {"ok": False, "error": "Cycle detected: split child depends_on_indices must reference earlier subtasks only."}
            ext_check = _extract_dep_ids(_b._normalize_depends_on(sub.get("depends_on")))
            if ext_check & downstream_closure:
                return {"ok": False, "error": "Cycle detected: split child cannot depend on the parent step or any of its downstream dependents."}
        default_child_role = pstep_role if (pstep_role and not _b._policies.is_coordinator_role(pstep_role)) else "coder"
        created_ids, _ = _insert_subtasks_dag_tx(
            conn,
            scope_id,
            subtasks,
            default_role=default_child_role,
            default_kind=str(pstep.get("kind") or "lane").strip().lower(),
            default_deps=orig_deps,
            default_requires_verdict=pstep.get("requires_verdict"),
            default_git_base_sha=str(pstep.get("git_base_sha") or ""),
            default_race_group=str(pstep.get("race_group") or ""),
            name_prefix=str(pstep.get("name") or pid),
            split_from_step=pid,
            wave_num=int(pstep.get("wave_num") or 1),
        )
        rewired: list[int] = []
        for other in conn.execute("SELECT step_id, depends_on_json FROM steps WHERE scope_id=? AND step_id!=? AND status IN ('pending', 'active', 'waiting')", (scope_id, pid)).fetchall():
            oid = int(other["step_id"])
            if oid in created_ids:
                continue
            try:
                cur_expr = json.loads(other["depends_on_json"] or "[]")
            except Exception:
                continue
            nxt_expr = _rewire_dep_expr(cur_expr, pid, created_ids)
            if nxt_expr != cur_expr:
                conn.execute("UPDATE steps SET depends_on_json=? WHERE scope_id=? AND step_id=?", (json.dumps(nxt_expr, ensure_ascii=False), scope_id, oid))
                rewired.append(oid)
        now = _b._now()
        ppkt = _b._parse_meta(pstep.get("work_packet_json"))
        ppkt["split_into"] = created_ids
        if actor_session:
            ppkt["split_by"] = actor_session
        conn.execute(
            "UPDATE steps SET status='skipped', ended_ts=COALESCE(ended_ts, ?), work_packet_json=? WHERE scope_id=? AND step_id=?",
            (now, json.dumps(ppkt, ensure_ascii=False), scope_id, pid),
        )
        rel_rows = conn.execute("SELECT item, holder_session, lease_gen, expires_ts FROM claims WHERE scope_id=? AND holder_session=?", (scope_id, f"step:{pid}")).fetchall()
        conn.execute("DELETE FROM claims WHERE scope_id=? AND holder_session=?", (scope_id, f"step:{pid}"))
        for rr in rel_rows:
            _b._log_claim_history(conn, scope_id, str(rr["item"]), holder_session=f"step:{pid}", action="release", actor_session=actor_session or "step_split", lease_gen=int(rr["lease_gen"] or 1), ts=now, expires_ts=float(rr["expires_ts"] or 0.0))
        _sync_member_roster_after_step_stop_tx(conn, scope_id, str(pstep.get("child_session") or ""), now)
        created_rows = [_b.step_get(conn, scope_id, cid) for cid in created_ids]
        return {
            "ok": True, "scope_id": scope_id, "parent_step_id": pid,
            "created_step_ids": created_ids, "steps": [r for r in created_rows if r is not None], "rewired_steps": rewired,
        }
    res = _b._run_immediate(conn, _op)
    if not res.get("ok", True):
        return res
    _b._publish_scope_event(
        conn,
        "step.split",
        root_swarm_id=str((_b.scope_get(conn, scope_id) or {}).get("root_swarm_id") or scope_id),
        scope_id=scope_id,
        payload={"parent_step_id": pid, "created_step_ids": res["created_step_ids"], "rewired_steps": res["rewired_steps"]},
    )
    return res

def _eval_edge_condition(cond_raw: Any, outcome: str, metric_value: float | None) -> bool:
    cond = str(cond_raw or "").strip()
    if not cond or cond in ("*", "always", "true", "True"):
        return True
    low_out = str(outcome or "").strip().lower()
    low_c = cond.lower()
    if low_c in ("pass", "fail", "done", "failed", "blocked", "needs_info"):
        return low_out == low_c
    m_eq = re.match(r"^(?:verdict|outcome)\s*(==|!=)\s*['\"]?([a-z0-9_-]+)['\"]?$", low_c)
    if m_eq:
        op, rhs = m_eq.group(1), m_eq.group(2)
        return (low_out == rhs) if op == "==" else (low_out != rhs)
    m_cmp = re.match(r"^metric\s*(<=|>=|==|!=|<|>)\s*([-+]?\d+(?:\.\d+)?)$", low_c)
    if m_cmp and metric_value is not None:
        op, rhs = m_cmp.group(1), float(m_cmp.group(2))
        mv = float(metric_value)
        return {
            "<": mv < rhs, "<=": mv <= rhs, ">": mv > rhs,
            ">=": mv >= rhs, "==": mv == rhs, "!=": mv != rhs,
        }[op]
    return False

def evaluate_step_edges(
    conn: sqlite3.Connection,
    scope_id: str,
    step_id: int,
    outcome: str,
    metric_value: float | None = None,
) -> dict[str, Any]:
    """Deterministically evaluate declarative cyclic edges_json on a step without coordinator LLM tokens."""
    def _resolve_target_member(raw_target: str, st: dict[str, Any]) -> str:
        t = str(raw_target or "").strip()
        if not t or t.lower() == "self":
            cs = str(st.get("child_session") or "").strip()
            m = _b.member_row(conn, scope_id, cs) if cs else None
            return str((m or {}).get("role_name") or st.get("lane_key") or st.get("name") or "").strip().lstrip("@")
        return t.lstrip("@").strip()

    def _resolve_target_step_id(raw_target: str) -> int:
        t = str(raw_target or "").strip()
        if not t:
            return 0
        if t.isdigit():
            return int(t)
        found = _b.resolve_step_id_by_name(conn, scope_id, t)
        return int(found or 0)

    def _op() -> dict[str, Any]:
        st = _b.step_get(conn, scope_id, int(step_id))
        if st is None:
            return {"matched": False, "action": "none", "reason": "step_not_found"}
        edges = _b._decode_json_val(st.get("edges_json"))
        if not isinstance(edges, list) or not edges:
            return {"matched": False, "action": "none", "reason": "no_edges"}
        pkt = _b._parse_meta(st.get("work_packet_json"))
        loop_counts = pkt.get("edge_loops") if isinstance(pkt.get("edge_loops"), dict) else {}
        for idx, edge in enumerate(edges):
            if not isinstance(edge, dict):
                continue
            cond = edge.get("condition") if "condition" in edge else edge.get("when", "")
            if not _eval_edge_condition(cond, outcome, metric_value):
                continue
            max_loops = max(1, int(edge.get("max_loops") or 3))
            used = int(loop_counts.get(str(idx), 0) or 0)
            esc_target = str(edge.get("escalate_on_exhaust") or "coordinator").strip() or "coordinator"
            if used >= max_loops:
                return {
                    "matched": True,
                    "action": "escalate_coordinator",
                    "reason": "max_loops_exhausted",
                    "target": esc_target,
                    "target_member": esc_target.lstrip("@").strip() or "coordinator",
                    "target_step_id": 0,
                    "loops_used": used,
                    "max_loops": max_loops,
                    "edge_index": idx,
                }
            loop_counts[str(idx)] = used + 1
            pkt["edge_loops"] = loop_counts
            conn.execute(
                "UPDATE steps SET work_packet_json=? WHERE scope_id=? AND step_id=?",
                (json.dumps(pkt, ensure_ascii=False), scope_id, int(step_id)),
            )
            act = str(edge.get("action") or "warm_reassign").strip().lower()
            if act not in ("warm_reassign", "trigger_step", "escalate_coordinator"):
                act = "warm_reassign"
            raw_tgt = str(edge.get("to_step") or edge.get("target") or edge.get("target_member") or "").strip()
            if act == "trigger_step":
                t_step_id = _resolve_target_step_id(raw_tgt)
                t_member = ""
            elif act == "escalate_coordinator":
                t_step_id = 0
                t_member = (raw_tgt or "coordinator").lstrip("@").strip() or "coordinator"
            else:
                t_step_id = 0
                t_member = _resolve_target_member(raw_tgt, st)
            return {
                "matched": True,
                "action": act,
                "target": raw_tgt,
                "target_member": t_member,
                "target_step_id": t_step_id,
                "brief": str(edge.get("brief") or "").strip(),
                "loops_used": used + 1,
                "max_loops": max_loops,
                "edge_index": idx,
            }
        return {"matched": False, "action": "none", "reason": "no_matching_edge"}
    return _b._run_immediate(conn, _op)
