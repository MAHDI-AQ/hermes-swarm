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
        smap = _b._step_dep_status_map(rows)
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
                    # Preserve quorum slot weight: splitting one prerequisite into [c1, c2]
                    # replaces that single slot with {"all": [c1, c2]} rather than flattening
                    # into two sibling slots that could satisfy k without the other branches.
                    new_of: list[Any] = []
                    for item in q["of"]:
                        if isinstance(item, (int, str)) and not isinstance(item, bool):
                            try:
                                if int(item) == old_id:
                                    new_of.append({"all": list(new_ids)} if len(new_ids) > 1 else (new_ids[0] if new_ids else old_id))
                                    continue
                            except (TypeError, ValueError):
                                pass
                        new_of.append(_rewire_dep_expr(item, old_id, new_ids))
                    q["of"] = new_of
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
        st_cur_c = str(st.get("status") or "").strip().lower()
        pkt = _b._parse_meta(st.get("work_packet_json"))
        if st_cur_c == "done" and not force:
            return {
                "ok": False,
                "error_code": "cannot_cancel_done_step",
                "error": f"Refused: step #{sid_i} is already done; cannot overwrite with cancel without force=True.",
                "step_id": sid_i,
                "status": "done",
            }
        if st_cur_c in ("skipped", "cancelled", "canceled") and pkt.get("cancelled"):
            return {"ok": True, "already": True, "cancelled": True, "scope_id": scope_id, "step_id": sid_i, "status": st_cur_c, "step": st}
        now = _b._now()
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
        st_cur_c = str(st.get("status") or "").strip().lower()
        pkt = _b._parse_meta(st.get("work_packet_json"))
        if st_cur_c == "done" and not force:
            return {
                "ok": False,
                "error_code": "cannot_cancel_done_step",
                "error": f"Refused: step #{sid_i} is already done; cannot overwrite with cancel without force=True.",
                "step_id": sid_i,
                "status": "done",
            }
        if st_cur_c in ("skipped", "cancelled", "canceled") and pkt.get("cancelled"):
            return {"ok": True, "already": True, "cancelled": True, "scope_id": scope_id, "step_id": sid_i, "status": st_cur_c, "step": st}
        now = _b._now()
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
        scope = _b.scope_get(conn, scope_id)
        if scope is None or str(scope.get("state") or "").strip().lower() != "open" or scope.get("closed_ts"):
            return {"ok": False, "error_code": "scope_not_open", "error": f"scope {scope_id!r} is missing or closed"}
        st = _b.step_get(conn, scope_id, sid_i)
        if st is None:
            return {"ok": False, "error": f"step #{sid_i} not found in scope {scope_id!r}"}
        if str(st.get("status") or "").strip().lower() in ("done", "skipped", "cancelled", "canceled"):
            return {"ok": False, "error_code": "step_terminal", "error": f"cannot reparent terminal step #{sid_i} ({st.get('status')})"}
        old_child_session = str(st.get("child_session") or "").strip()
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
        new_child_clean: str | None = None
        if child_session is not None:
            new_child_clean = str(child_session or "").strip()
            if new_child_clean:
                target_m = _b.member_row(conn, scope_id, new_child_clean)
                if target_m is None:
                    return {"ok": False, "error_code": "member_not_found", "error": f"member {new_child_clean!r} not found in scope {scope_id!r}"}
                if str(target_m.get("state") or "").strip().lower() == _b.STATE_RETIRED:
                    return {"ok": False, "error_code": "member_retired", "error": f"cannot reparent step #{sid_i} to retired member {new_child_clean!r}"}
                new_child_clean = str(target_m["child_session"])
            updates.append("child_session=?")
            params.append(new_child_clean or None)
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
            if new_child_clean is not None and old_child_session and old_child_session != new_child_clean:
                _sync_member_roster_after_step_stop_tx(conn, scope_id, old_child_session, _b._now())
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
        scope = _b.scope_get(conn, scope_id)
        if scope is None or str(scope.get("state") or "").strip().lower() != "open" or scope.get("closed_ts"):
            return {"ok": False, "error_code": "scope_not_open", "error": f"scope {scope_id!r} is missing or closed"}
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
        all_step_rows = conn.execute("SELECT step_id, depends_on_json FROM steps WHERE scope_id=?", (scope_id,)).fetchall()
        existing_ids = {int(row_s["step_id"]) for row_s in all_step_rows}
        for row_s in all_step_rows:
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
            missing_deps = ext_check - existing_ids
            if missing_deps:
                return {"ok": False, "error": f"Unknown depends_on step_id(s): {sorted(missing_deps)}"}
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
        ph_rw = ",".join("?" * len(_b.STEP_NON_TERMINAL))
        for other in conn.execute(
            f"SELECT step_id, depends_on_json FROM steps WHERE scope_id=? AND step_id!=? AND status IN ({ph_rw})",
            (scope_id, pid, *_b.STEP_NON_TERMINAL),
        ).fetchall():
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

# --------------------------------------------------------------------------- #
# TOPO-10 — declarative workflow templates
# --------------------------------------------------------------------------- #
#
# A workflow is a *reusable DAG shape*, not a team size: it says which lanes exist, what each
# one is for and which lane has to finish before the next may start. ``hive_scope(action=
# 'launch', workflow=<name>)`` plans it in one call, and a repository can override or extend the
# built-ins by dropping ``.swarm/workflows/<name>.yaml`` next to the code.
#
# Template keys (all optional except ``steps`` unless a primitive below generates them):
#   name · title · summary · topology · first_turn · topology_mode · steps[]
#   blind_round · cast[] · map_shards · race_group · fork_universes · breakpoints ·
#   verification_posture
#   step keys: name · role · objective (``{goal}`` is substituted) · depends_on (names of
#              earlier steps) or depends_on_indices (0-based) · paths · kind · race_group ·
#              requires_verdict · evidence_cmd · persona · skeleton · blind_round ·
#              breakpoint · verification_posture · fork_universe · fork_group
#
# Wave 28.10 extends the v27 loader in place (never a second loader): a workflow YAML may
# compose any of the 12 canonical v28 topologies and the reusable primitives ``map_shards``,
# ``race_group``, ``blind_round``, ``fork_universes``, ``breakpoints`` and
# ``verification_posture``. Primitives expand into ordinary steps at normalize time, so
# ``plan_steps``/``workflow_subtasks`` stay one DAG compiler.

#: The 12 canonical v28 orchestration topologies a workflow may compose.
WORKFLOW_TOPOLOGIES: tuple[str, ...] = (
    "solo",
    "sequential",
    "parallel",
    "router",
    "hierarchical",
    "generator_critic",
    "iterative_refinement",
    "handoff",
    "group_chat",
    "magentic",
    "blackboard",
    "hitl",
)

#: Legacy v27/v28.9 topology spellings kept valid so existing templates keep their shape.
WORKFLOW_LEGACY_TOPOLOGIES: tuple[str, ...] = ("flat", "fan_in", "race")

#: Alias spellings normalised to a canonical v28 topology.
WORKFLOW_TOPOLOGY_ALIASES: dict[str, str] = {
    "fanout_gather": "parallel",
    "dispatcher": "router",
    "pyramid": "hierarchical",
    "maker_critic": "generator_critic",
    "generator-critic": "generator_critic",
    "refinement": "iterative_refinement",
    "iterative-refinement": "iterative_refinement",
    "baton": "handoff",
    "baton_pass": "handoff",
    "chat": "group_chat",
    "group-chat": "group_chat",
    "magentic_dual_ledger": "magentic",
    "human_in_the_loop": "hitl",
    "human-in-the-loop": "hitl",
}

#: Accepted verification postures; a workflow may leave the posture unset.
WORKFLOW_VERIFICATION_POSTURES: tuple[str, ...] = (
    "flow_off",
    "fact_source_check",
    "dynamic_rubric",
    "executable_oracle",
)

#: The 5 immutable security skeletons a cast persona binds to (casting.py is authoritative).
WORKFLOW_CAST_SKELETONS: tuple[str, ...] = (
    "orchestrator",
    "readonly_researcher",
    "scoped_creator",
    "blinded_judge",
    "synthesizer",
)

#: Actions a human breakpoint port can request.
WORKFLOW_BREAKPOINT_ACTIONS: tuple[str, ...] = ("approve", "pause", "steer")


def _wf_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on", "y"):
        return True
    if text in ("0", "false", "no", "off", "n", ""):
        return False
    return default


def _wf_slug(value: Any, fallback: str = "item") -> str:
    clean = re.sub(r"[^a-z0-9._-]+", "-", str(value or "").strip().lower()).strip("-._")
    return (clean or fallback)[:64]


def _normalize_topology(raw: Any) -> str | None:
    """Return the canonical/legacy topology for *raw* or ``None`` when it is unknown."""
    text = str(raw or "").strip().lower().replace(" ", "_")
    if not text:
        return "sequential"
    text = WORKFLOW_TOPOLOGY_ALIASES.get(text, text)
    if text in WORKFLOW_TOPOLOGIES or text in WORKFLOW_LEGACY_TOPOLOGIES:
        return text
    return None


def _normalize_verification_posture(raw: Any) -> dict[str, Any] | None:
    """Normalize ``verification_posture`` (string or mapping); ``None`` for an invalid value."""
    if isinstance(raw, str):
        spec: dict[str, Any] = {"posture": raw}
    elif isinstance(raw, dict):
        spec = dict(raw)
    else:
        return None
    posture = str(spec.get("posture") or spec.get("name") or spec.get("mode") or "").strip().lower()
    if posture in ("none", "off", "disabled"):
        posture = "flow_off"
    if posture not in WORKFLOW_VERIFICATION_POSTURES:
        return None
    out: dict[str, Any] = {"posture": posture}
    if spec.get("max_polish_rounds") is not None:
        try:
            out["max_polish_rounds"] = max(0, int(spec.get("max_polish_rounds")))
        except (TypeError, ValueError):
            return None
    for key in ("rubric", "rubrics"):
        raw_rubric = spec.get(key)
        if isinstance(raw_rubric, (list, tuple)):
            clean = [str(item).strip() for item in raw_rubric if str(item or "").strip()]
            if clean:
                out["rubric"] = clean
        elif isinstance(raw_rubric, str) and raw_rubric.strip():
            out["rubric"] = [raw_rubric.strip()]
    raw_falsifiers = spec.get("falsifiers")
    if isinstance(raw_falsifiers, (list, tuple)):
        clean_f = [str(item).strip() for item in raw_falsifiers if str(item or "").strip()]
        if clean_f:
            out["falsifiers"] = clean_f
    if spec.get("source"):
        out["source"] = str(spec.get("source")).strip()[:200]
    return out


def _wf_step_from_spec(spec: Any, defaults: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Build one raw workflow step mapping from a string/mapping candidate spec."""
    base = dict(defaults or {})
    if isinstance(spec, str):
        text = spec.strip()
        if not text:
            return None
        row = dict(base)
        row.setdefault("objective", text)
        if not row.get("name"):
            row["name"] = _wf_slug(text, "step")
        return row
    if not isinstance(spec, dict):
        return None
    row = dict(base)
    row.update(spec)
    return row


def _wf_objective(raw: Any, default: str, tokens: dict[str, Any] | None = None) -> str:
    text = str(raw or "").strip() or default
    for key, value in (tokens or {}).items():
        text = text.replace("{" + key + "}", str(value))
    return text[:4000]


def _wf_unique_name(candidate: str, taken: set[str]) -> str:
    base = _wf_slug(candidate, "step")
    name = base
    n = 2
    while name.lower() in taken:
        name = f"{base}-{n}"
        n += 1
    taken.add(name.lower())
    return name


def _expand_map_shards(spec: Any, workflow_name: str) -> dict[str, Any] | None:
    """Expand ``map_shards`` into shard steps (+ optional gather step)."""
    if spec is None or spec is False:
        return {"steps": [], "meta": {}}
    meta_src = spec if isinstance(spec, dict) else {}
    explicit_specs: list[Any] = []
    count = 0
    names: list[str] = []
    if isinstance(spec, bool):
        return None
    if isinstance(spec, int):
        count = spec
    elif isinstance(spec, (list, tuple)):
        explicit_specs = list(spec)
        count = len(explicit_specs)
    elif isinstance(spec, dict):
        raw_names = meta_src.get("names")
        if isinstance(raw_names, (list, tuple)):
            names = [str(n).strip() for n in raw_names if str(n or "").strip()]
        try:
            raw_count = meta_src.get("count") or meta_src.get("shards") or len(names) or 0
            if isinstance(raw_count, (list, tuple, dict)) or raw_count is None:
                count = len(names)
            else:
                count = int(raw_count)
        except (TypeError, ValueError):
            return None
        if explicit_specs:
            count = len(explicit_specs)
    else:
        return None
    if count <= 0 or count > 128:
        return None
    default_role = str(meta_src.get("role") or "researcher").strip().lower() or "researcher"
    default_objective = str(meta_src.get("objective") or "Map shard {shard}/{count}: {goal}")
    default_paths = meta_src.get("paths")
    default_deps = meta_src.get("depends_on")
    default_blind = meta_src.get("blind_round")
    default_race = meta_src.get("race_group")
    if names and len(names) != count:
        count = len(names)
    if not names and not explicit_specs:
        names = [f"shard-{i}" for i in range(1, count + 1)]
    steps: list[dict[str, Any]] = []
    shard_names: list[str] = []
    for i in range(1, count + 1):
        spec_item = explicit_specs[i - 1] if explicit_specs else (names[i - 1] if names else f"shard-{i}")
        defaults = {
            "role": default_role,
            "objective": _wf_objective(default_objective, default_objective, {"shard": i, "index": i, "count": count}),
        }
        if default_paths is not None:
            defaults["paths"] = default_paths
        if default_deps is not None:
            defaults["depends_on"] = default_deps
        if default_blind is not None:
            defaults["blind_round"] = default_blind
        if default_race:
            defaults["race_group"] = default_race
        row = _wf_step_from_spec(spec_item, defaults)
        if row is None:
            return None
        row["name"] = str(row.get("name") or (names[i - 1] if names else f"shard-{i}"))
        row["objective"] = _wf_objective(row.get("objective"), default_objective, {"shard": i, "index": i, "count": count})
        if "role" not in row or not str(row.get("role") or "").strip():
            row["role"] = default_role
        steps.append(row)
        shard_names.append(str(row["name"]))
    taken = {n.lower() for n in shard_names}
    gather_name = ""
    gather_raw = meta_src.get("gather") or meta_src.get("reduce") if isinstance(meta_src, dict) else None
    if gather_raw:
        if isinstance(gather_raw, bool):
            gather_raw = {}
        if isinstance(gather_raw, str):
            gather_raw = {"objective": gather_raw}
        if not isinstance(gather_raw, dict):
            return None
        gather_name = _wf_unique_name(str(gather_raw.get("name") or "reduce"), taken)
        gather_row: dict[str, Any] = {
            "name": gather_name,
            "role": str(gather_raw.get("role") or "synthesizer").strip().lower() or "synthesizer",
            "objective": _wf_objective(
                gather_raw.get("objective"),
                "Synthesize all {count} shards into one coherent result: {goal}",
                {"count": count},
            ),
            "depends_on": list(shard_names),
        }
        if gather_raw.get("paths") is not None:
            gather_row["paths"] = gather_raw.get("paths")
        if gather_raw.get("requires_verdict"):
            gather_row["requires_verdict"] = True
        if gather_raw.get("blind_round") is not None:
            gather_row["blind_round"] = gather_raw.get("blind_round")
        if gather_raw.get("persona"):
            gather_row["persona"] = gather_raw.get("persona")
        if gather_raw.get("skeleton"):
            gather_row["skeleton"] = gather_raw.get("skeleton")
        steps.append(gather_row)
    return {
        "steps": steps,
        "meta": {
            "count": count,
            "names": shard_names,
            "role": default_role,
            "gather": gather_name,
        },
    }


def _expand_race_group(spec: Any, workflow_name: str) -> dict[str, Any] | None:
    """Expand a top-level ``race_group`` primitive into candidate steps (+ optional judge)."""
    if spec is None or spec is False:
        return {"steps": [], "meta": None}
    if not isinstance(spec, dict):
        if isinstance(spec, (list, tuple)):
            spec = {"candidates": list(spec)}
        else:
            return None
    group = str(spec.get("name") or spec.get("group") or f"{workflow_name}:race").strip()[:128]
    if not group:
        group = f"{workflow_name}:race"
    raw_candidates = spec.get("candidates")
    if raw_candidates is None:
        raw_candidates = spec.get("steps")
    if isinstance(raw_candidates, bool):
        return None
    if isinstance(raw_candidates, int):
        count = int(raw_candidates)
        raw_candidates = None
    elif isinstance(raw_candidates, (list, tuple)) and raw_candidates:
        count = len(raw_candidates)
    else:
        raw_candidates = None
        try:
            raw_count = spec.get("count") or 0
            count = int(raw_count) if not isinstance(raw_count, (list, tuple, dict)) else 0
        except (TypeError, ValueError):
            return None
    if count <= 0 or count > 64:
        return None
    default_role = str(spec.get("role") or "coder").strip().lower() or "coder"
    default_objective = str(spec.get("objective") or "Independent candidate {candidate}/{count}; do not read the other candidates: {goal}")
    candidates: list[dict[str, Any]] = []
    taken: set[str] = set()
    cand_names: list[str] = []
    for i in range(1, count + 1):
        raw_item = raw_candidates[i - 1] if raw_candidates else f"candidate-{i}"
        defaults = {
            "role": default_role,
            "objective": _wf_objective(default_objective, default_objective, {"candidate": i, "index": i, "count": count}),
            "race_group": group,
        }
        row = _wf_step_from_spec(raw_item, defaults)
        if row is None:
            return None
        row["race_group"] = group
        row["name"] = _wf_unique_name(str(row.get("name") or f"candidate-{i}"), taken)
        row["objective"] = _wf_objective(row.get("objective"), default_objective, {"candidate": i, "index": i, "count": count})
        if not str(row.get("role") or "").strip():
            row["role"] = default_role
        candidates.append(row)
        cand_names.append(str(row["name"]))
    judge_name = ""
    judge_raw = spec.get("judge")
    if judge_raw:
        if isinstance(judge_raw, bool):
            judge_raw = {}
        if isinstance(judge_raw, str):
            judge_raw = {"objective": judge_raw}
        if not isinstance(judge_raw, dict):
            return None
        judge_name = _wf_unique_name(str(judge_raw.get("name") or "judge"), taken)
        judge_row: dict[str, Any] = {
            "name": judge_name,
            "role": str(judge_raw.get("role") or "critic").strip().lower() or "critic",
            "objective": _wf_objective(
                judge_raw.get("objective"),
                "Compare the candidates anonymously by evidence and pick exactly one winner: {goal}",
                {},
            ),
            "depends_on": list(cand_names),
            "requires_verdict": True if judge_raw.get("requires_verdict") is None else bool(judge_raw.get("requires_verdict")),
        }
        if judge_raw.get("paths") is not None:
            judge_row["paths"] = judge_raw.get("paths")
        if judge_raw.get("persona"):
            judge_row["persona"] = judge_raw.get("persona")
        if judge_raw.get("skeleton"):
            judge_row["skeleton"] = judge_raw.get("skeleton")
        candidates.append(judge_row)
    return {
        "steps": candidates,
        "meta": {"name": group, "candidates": cand_names, "judge": judge_name},
    }


def _expand_fork_universes(spec: Any, workflow_name: str) -> dict[str, Any] | None:
    """Expand ``fork_universes`` (multiverse matrix) into independent universe steps + compare."""
    if spec is None or spec is False:
        return {"steps": [], "meta": {}}
    if isinstance(spec, bool):
        return None
    meta_src = spec if isinstance(spec, dict) else {}
    group = str(meta_src.get("group") or meta_src.get("name") or f"{workflow_name}:universes").strip()[:128]
    raw_universes = spec.get("universes") if isinstance(spec, dict) else spec
    if raw_universes is None and isinstance(spec, dict):
        raw_universes = spec.get("count") or spec.get("matrix")
    if isinstance(raw_universes, bool):
        return None
    if isinstance(raw_universes, int):
        raw_universes = [f"universe-{i}" for i in range(1, int(raw_universes) + 1)]
    if isinstance(raw_universes, str):
        raw_universes = [raw_universes]
    if not isinstance(raw_universes, (list, tuple)) or not raw_universes or len(raw_universes) > 64:
        return None
    steps: list[dict[str, Any]] = []
    taken: set[str] = set()
    universe_meta: list[dict[str, Any]] = []
    universe_names: list[str] = []
    for i, item in enumerate(raw_universes, 1):
        if isinstance(item, str):
            item = {"name": _wf_slug(item, f"universe-{i}"), "hypothesis": item.strip()}
        if not isinstance(item, dict):
            return None
        hypothesis = str(item.get("hypothesis") or item.get("assumption") or item.get("premise") or item.get("name") or f"universe-{i}").strip()
        name = _wf_unique_name(str(item.get("name") or f"universe-{i}"), taken)
        role = str(item.get("role") or "researcher").strip().lower() or "researcher"
        objective = _wf_objective(
            item.get("objective"),
            "Fork universe {universe}: assume '{hypothesis}' and gather concrete evidence for and against it: {goal}",
            {"universe": name, "hypothesis": hypothesis, "index": i},
        )
        row: dict[str, Any] = {
            "name": name,
            "role": role,
            "objective": objective,
            "fork_universe": name,
            "fork_group": group,
        }
        if item.get("paths") is not None:
            row["paths"] = item.get("paths")
        if item.get("persona"):
            row["persona"] = item.get("persona")
        if item.get("skeleton"):
            row["skeleton"] = item.get("skeleton")
        if item.get("blind_round") is not None:
            row["blind_round"] = item.get("blind_round")
        if item.get("depends_on") is not None:
            row["depends_on"] = item.get("depends_on")
        steps.append(row)
        universe_names.append(name)
        universe_meta.append({"name": name, "hypothesis": hypothesis, "role": role, "step": name})
    compare_name = ""
    compare_raw = meta_src.get("compare") if isinstance(meta_src, dict) else None
    if compare_raw:
        if isinstance(compare_raw, bool):
            compare_raw = {}
        if isinstance(compare_raw, str):
            compare_raw = {"objective": compare_raw}
        if not isinstance(compare_raw, dict):
            return None
        compare_name = _wf_unique_name(str(compare_raw.get("name") or "compare-universes"), taken)
        compare_row: dict[str, Any] = {
            "name": compare_name,
            "role": str(compare_raw.get("role") or "synthesizer").strip().lower() or "synthesizer",
            "objective": _wf_objective(
                compare_raw.get("objective"),
                "Compare the forked universes, keep the strongest evidence-backed path and name the discarded ones: {goal}",
                {},
            ),
            "depends_on": list(universe_names),
        }
        if compare_raw.get("requires_verdict"):
            compare_row["requires_verdict"] = True
        if compare_raw.get("paths") is not None:
            compare_row["paths"] = compare_raw.get("paths")
        if compare_raw.get("persona"):
            compare_row["persona"] = compare_raw.get("persona")
        if compare_raw.get("skeleton"):
            compare_row["skeleton"] = compare_raw.get("skeleton")
        steps.append(compare_row)
    return {
        "steps": steps,
        "meta": {
            "group": group,
            "universes": universe_meta,
            "compare": compare_name,
        },
    }


def _normalize_breakpoints(raw: Any, step_names: set[str]) -> list[dict[str, Any]] | None:
    """Validate top-level/step-level breakpoints against the planned step names."""
    if raw is None or raw is False:
        return []
    if isinstance(raw, (str, dict)):
        entries: list[Any] = [raw]
    elif isinstance(raw, (list, tuple)):
        entries = list(raw)
    else:
        return None
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, entry in enumerate(entries, 1):
        if isinstance(entry, str):
            entry = {"after": entry}
        if not isinstance(entry, dict):
            return None
        if "after" not in entry and any(k in entry for k in ("step", "at", "after_step", "next")):
            entry = {**entry, "after": entry.get("after") or entry.get("step") or entry.get("at") or entry.get("after_step") or entry.get("next")}
        action = str(entry.get("action") or entry.get("kind") or "approve").strip().lower()
        if action not in WORKFLOW_BREAKPOINT_ACTIONS:
            return None
        after_raw = entry.get("after")
        if isinstance(after_raw, (list, tuple)):
            after_names = [str(n).strip() for n in after_raw if str(n or "").strip()]
        else:
            after_names = [str(after_raw or "").strip()] if str(after_raw or "").strip() else []
        if not after_names:
            return None
        for after in after_names:
            if after.lower() not in step_names:
                return None
            bp_id = str(entry.get("id") or f"bp-{after}-{idx}").strip()[:128]
            while bp_id in seen_ids:
                bp_id = f"{bp_id}-{idx}"
            seen_ids.add(bp_id)
            row: dict[str, Any] = {
                "id": bp_id,
                "after": after,
                "action": action,
                "prompt": str(entry.get("prompt") or entry.get("message") or entry.get("reason") or "").strip()[:500],
            }
            if entry.get("condition") is not None:
                row["condition"] = str(entry.get("condition")).strip()[:500]
            out.append(row)
    return out


_WORKFLOW_BUILTINS: dict[str, dict[str, Any]] = {
    "tdd": {
        "title": "Test-first change",
        "summary": "Write the failing test, make it pass, then clean up — one verifier closes it.",
        "topology": "flat",
        "steps": [
            {
                "name": "red",
                "role": "coder",
                "objective": "Write the smallest failing test that expresses this goal, run it, and record the red output: {goal}",
                "evidence_cmd": "pytest -q",
            },
            {
                "name": "green",
                "role": "coder",
                "objective": "Make the failing test pass with the minimum coherent production change: {goal}",
                "depends_on": ["red"],
                "evidence_cmd": "pytest -q",
            },
            {
                "name": "refactor",
                "role": "coder",
                "objective": "Refactor the change without altering behaviour and re-run the tests you just added: {goal}",
                "depends_on": ["green"],
                "evidence_cmd": "pytest -q",
            },
            {
                "name": "verify",
                "role": "verifier",
                "objective": "Independently run the new test and the surrounding suite, read the diff, and submit PASS or FAIL: {goal}",
                "depends_on": ["green", "refactor"],
                "requires_verdict": True,
            },
        ],
    },
    "bugfix-fast": {
        "title": "Bugfix, reproduce first",
        "summary": "A failing reproduction, one fix, one independent check — no exploration phase.",
        "topology": "flat",
        "steps": [
            {
                "name": "reproduce",
                "role": "breaker",
                "objective": "Reproduce the bug with a deterministic failing command or test and quote its output: {goal}",
            },
            {
                "name": "fix",
                "role": "coder",
                "objective": "Fix the reproduced bug at its root cause, leaving the reproduction green: {goal}",
                "depends_on": ["reproduce"],
            },
            {
                "name": "verify",
                "role": "verifier",
                "objective": "Run the reproduction and the surrounding tests yourself, read the diff, and submit PASS or FAIL: {goal}",
                "depends_on": ["fix"],
                "requires_verdict": True,
            },
        ],
    },
    "security-audit": {
        "title": "Threat model, scan, patch, audit",
        "summary": "One model pass, one scan, a bounded patch, then an independent audit of the result.",
        "topology": "flat",
        "steps": [
            {
                "name": "threat-model",
                "role": "security",
                "objective": "Name the trust boundaries, data flows and concrete attack surfaces relevant to: {goal}",
            },
            {
                "name": "scan",
                "role": "security",
                "objective": "Probe the identified surfaces for real exploitable issues and cite file:line evidence: {goal}",
                "depends_on": ["threat-model"],
            },
            {
                "name": "patch",
                "role": "coder",
                "objective": "Fix the confirmed findings with the smallest safe change and keep existing tests green: {goal}",
                "depends_on": ["scan"],
            },
            {
                "name": "audit",
                "role": "auditor",
                "objective": "Re-check every patched finding and any regression the patch introduced; submit PASS or FAIL: {goal}",
                "depends_on": ["patch"],
                "requires_verdict": True,
            },
        ],
    },
    "map-reduce": {
        "title": "Parallel shards, one synthesis",
        "summary": "Three disjoint shards fan out, one synthesizer reduces them, one verifier checks the result.",
        "topology": "fan_in",
        "steps": [
            {
                "name": "shard-1",
                "role": "coder",
                "objective": "First disjoint shard of the work; stay inside your allowed paths: {goal}",
            },
            {
                "name": "shard-2",
                "role": "coder",
                "objective": "Second disjoint shard of the work; stay inside your allowed paths: {goal}",
            },
            {
                "name": "shard-3",
                "role": "coder",
                "objective": "Third disjoint shard of the work; stay inside your allowed paths: {goal}",
            },
            {
                "name": "reduce",
                "role": "synthesizer",
                "objective": "Reconcile the three shard deliverables into one coherent result, naming any conflict: {goal}",
                "depends_on": ["shard-1", "shard-2", "shard-3"],
            },
            {
                "name": "verify",
                "role": "verifier",
                "objective": "Verify the reduced result end to end and submit PASS or FAIL: {goal}",
                "depends_on": ["reduce"],
                "requires_verdict": True,
            },
        ],
    },
    "race-best-of-3": {
        "title": "Best-of-three race",
        "summary": "Three independent candidates on the same task, one blinded critic picks the winner.",
        "topology": "race",
        "steps": [
            {
                "name": "candidate-a",
                "role": "coder",
                "objective": "Implement the task independently; do not read the other candidates: {goal}",
                "race_group": "best-of-3",
            },
            {
                "name": "candidate-b",
                "role": "coder",
                "objective": "Implement the task independently; do not read the other candidates: {goal}",
                "race_group": "best-of-3",
            },
            {
                "name": "candidate-c",
                "role": "coder",
                "objective": "Implement the task independently; do not read the other candidates: {goal}",
                "race_group": "best-of-3",
            },
            {
                "name": "judge",
                "role": "critic",
                "objective": "Compare the candidates anonymously by diff and test result, then adopt exactly one winner: {goal}",
                "depends_on": ["candidate-a", "candidate-b", "candidate-c"],
                "requires_verdict": True,
            },
        ],
    },
    "research-brief": {
        "title": "Research then brief",
        "summary": "Gather sources, analyse them, then write the brief someone can act on.",
        "topology": "flat",
        "steps": [
            {
                "name": "gather",
                "role": "librarian",
                "objective": "Collect the primary sources and record what each one actually says: {goal}",
            },
            {
                "name": "analyse",
                "role": "researcher",
                "objective": "Cross-check the sources, resolve contradictions and state the findings with evidence: {goal}",
                "depends_on": ["gather"],
            },
            {
                "name": "brief",
                "role": "briefer",
                "objective": "Write the decision-ready brief: recommendation first, evidence second, open questions last: {goal}",
                "depends_on": ["analyse"],
            },
        ],
    },
}

#: Names of the built-in templates, in the order the catalog renders them.
WORKFLOW_NAMES: tuple[str, ...] = tuple(_WORKFLOW_BUILTINS)


def _bundled_workflows_dir() -> str:
    """Read-only path to shipped ``skills/swarm/workflows`` recipes (lowest priority)."""
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "skills",
        "swarm",
        "workflows",
    )


def _workflow_dirs(project_root: str = "", bus_root: str = "") -> list[str]:
    """Directories a workflow file may live in, most specific first.

    Search order:
      1. ``<project_root>/.swarm/workflows`` (repo overrides win)
      2. ``<bus_root>/.swarm/workflows`` (bus/space overrides)
      3. ``<plugin_root>/skills/swarm/workflows`` (shipped read-only YAML recipes)
    """
    out: list[str] = []
    for base in (project_root, bus_root):
        clean = str(base or "").strip()
        if not clean:
            continue
        path = os.path.join(clean, ".swarm", "workflows")
        if path not in out:
            out.append(path)
    bundled = _bundled_workflows_dir()
    if os.path.isdir(bundled) and bundled not in out:
        out.append(bundled)
    return out


def _read_workflow_file(path: str) -> Any:
    """Parse a workflow file (YAML when PyYAML is importable, JSON always)."""
    raw = ""
    with open(path, encoding="utf-8", errors="replace") as fh:
        raw = fh.read()
    if not raw.strip():
        return None
    try:
        import yaml  # noqa: PLC0415 - optional dependency, host ships it

        return yaml.safe_load(raw)
    except Exception:
        pass
    try:
        return json.loads(raw)
    except Exception:
        return None


def _normalize_workflow(raw: Any, *, name: str = "", source: str = "builtin") -> dict[str, Any] | None:
    """Validate a workflow definition and compile ``depends_on`` names into earlier indices.

    Returns ``None`` for anything unusable (missing/empty steps, a dependency on a later or
    unknown step, a non-mapping step row, an unknown topology/posture/skeleton, an invalid
    breakpoint): a launch must refuse an ambiguous shape instead of planning a DAG that can
    never become ready. Wave 28.10 extends this same normalizer with the reusable workflow
    primitives (``map_shards``, ``race_group``, ``blind_round``, ``fork_universes``,
    ``breakpoints``, ``verification_posture``) so there is still exactly one loader.
    """
    if not isinstance(raw, dict):
        return None
    explicit_steps_raw = raw.get("steps")
    if explicit_steps_raw is None:
        explicit_steps_raw = []
    if not isinstance(explicit_steps_raw, list):
        return None
    resolved_name = str(raw.get("name") or name or "").strip().lower()
    if not resolved_name:
        return None
    topology = _normalize_topology(raw.get("topology"))
    if topology is None:
        return None
    map_exp = _expand_map_shards(raw.get("map_shards"), resolved_name)
    if map_exp is None:
        return None
    race_exp = _expand_race_group(raw.get("race_group"), resolved_name)
    if race_exp is None:
        return None
    fork_exp = _expand_fork_universes(raw.get("fork_universes"), resolved_name)
    if fork_exp is None:
        return None
    steps_raw: list[Any] = [*map_exp["steps"], *race_exp["steps"], *fork_exp["steps"], *explicit_steps_raw]
    if not steps_raw:
        return None
    posture_raw = raw.get("verification_posture")
    posture: dict[str, Any] | None = None
    if posture_raw is not None and posture_raw is not False:
        posture = _normalize_verification_posture(posture_raw)
        if posture is None:
            return None
    blind_round_default = _wf_bool(raw.get("blind_round"))
    cast_specs: list[dict[str, Any]] = []
    raw_cast = raw.get("cast")
    if raw_cast is not None:
        if isinstance(raw_cast, (str, dict)):
            raw_cast = [raw_cast]
        if not isinstance(raw_cast, (list, tuple)):
            return None
        for entry in raw_cast:
            if isinstance(entry, str):
                entry = {"name": entry}
            if not isinstance(entry, dict):
                return None
            p_name = str(entry.get("name") or entry.get("persona") or "").strip().lstrip("@")[:64]
            if not p_name:
                return None
            p_skeleton = str(entry.get("skeleton") or "").strip().lower()
            if p_skeleton and p_skeleton not in WORKFLOW_CAST_SKELETONS:
                return None
            cast_row: dict[str, Any] = {"name": p_name, "skeleton": p_skeleton}
            for key in ("display_name", "domain", "tagline"):
                if entry.get(key):
                    cast_row[key] = str(entry.get(key)).strip()[:200]
            mascot = entry.get("mascot") if entry.get("mascot") is not None else entry.get("badge")
            if isinstance(mascot, dict):
                m_row = {k: str(v).strip()[:64] for k, v in mascot.items() if k in ("emoji", "label", "color", "badge") and str(v or "").strip()}
                if m_row:
                    cast_row["mascot"] = m_row
            elif mascot:
                cast_row["mascot"] = {"label": str(mascot).strip()[:64]}
            cast_specs.append(cast_row)
    steps: list[dict[str, Any]] = []
    by_name: dict[str, int] = {}
    step_breakpoints: list[dict[str, Any]] = []
    for idx, item in enumerate(steps_raw):
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict):
            return None
        sname = str(item.get("name") or item.get("lane_key") or f"step-{idx + 1}").strip()[:128]
        if not sname or sname.lower() in by_name:
            return None
        role_raw = str(item.get("role") or item.get("role_profile") or "coder").strip().lower()
        role = _b._policies.resolve_role_profile(role_raw).name
        deps_idx = item.get("depends_on_indices")
        resolved: list[int] = []
        if isinstance(deps_idx, list):
            for v in deps_idx:
                if isinstance(v, bool) or not isinstance(v, int):
                    return None
                if v < 0 or v >= idx:
                    return None
                resolved.append(int(v))
        deps_by_name = item.get("depends_on")
        if isinstance(deps_by_name, (str, list, tuple)):
            names = [deps_by_name] if isinstance(deps_by_name, str) else list(deps_by_name)
            for dn in names:
                key = str(dn or "").strip().lower()
                if not key:
                    continue
                if key not in by_name or by_name[key] >= idx:
                    return None
                resolved.append(int(by_name[key]))
        row: dict[str, Any] = {
            "name": sname,
            "role": role,
            "objective": str(item.get("objective") or item.get("brief") or "").strip()[:4000],
        }
        if resolved:
            row["depends_on_indices"] = list(dict.fromkeys(resolved))
        kind = str(item.get("kind") or "").strip().lower()
        if kind:
            row["kind"] = kind
        race_group = str(item.get("race_group") or "").strip()[:128]
        if race_group:
            row["race_group"] = race_group
        if item.get("requires_verdict"):
            row["requires_verdict"] = True
        ev = str(item.get("evidence_cmd") or item.get("acceptance_cmd") or "").strip()
        if ev:
            row["evidence_cmd"] = ev
        paths_raw = item.get("paths") if item.get("paths") is not None else item.get("allowed_paths")
        if isinstance(paths_raw, (str, list, tuple)):
            paths_list = [paths_raw] if isinstance(paths_raw, str) else list(paths_raw)
            clean_paths = [str(p).strip() for p in paths_list if str(p or "").strip()]
            if clean_paths:
                row["paths"] = clean_paths
        persona = str(item.get("persona") or item.get("cast") or "").strip().lstrip("@")
        if persona:
            row["persona"] = persona[:64]
        skeleton = str(item.get("skeleton") or "").strip().lower()
        if skeleton:
            if skeleton not in WORKFLOW_CAST_SKELETONS:
                return None
            row["skeleton"] = skeleton
        if "blind_round" in item and item.get("blind_round") is not None:
            row["blind_round"] = _wf_bool(item.get("blind_round"))
        if item.get("fork_universe"):
            row["fork_universe"] = str(item.get("fork_universe")).strip()[:128]
        if item.get("fork_group"):
            row["fork_group"] = str(item.get("fork_group")).strip()[:128]
        step_posture_raw = item.get("verification_posture")
        if step_posture_raw is not None and step_posture_raw is not False:
            step_posture = _normalize_verification_posture(step_posture_raw)
            if step_posture is None:
                return None
            row["verification_posture"] = step_posture
        if item.get("breakpoint"):
            bp_item = item.get("breakpoint")
            if bp_item is True:
                step_breakpoints.append({"after": sname})
            elif isinstance(bp_item, dict):
                step_breakpoints.append({"after": sname, **bp_item})
            else:
                return None
        by_name[sname.lower()] = idx
        steps.append(row)
    raw_bps = raw.get("breakpoints")
    if isinstance(raw_bps, dict) and "after" not in raw_bps and not any(
        k in raw_bps for k in ("step", "at", "after_step", "next", "action", "kind")
    ):
        mapped_bps: list[Any] = []
        for step_key, bp_val in raw_bps.items():
            if bp_val is True:
                mapped_bps.append({"after": step_key})
            elif isinstance(bp_val, dict):
                mapped_bps.append({"after": step_key, **bp_val})
            elif isinstance(bp_val, str):
                mapped_bps.append({"after": step_key, "action": bp_val})
            else:
                return None
        raw_bps = mapped_bps
    bps = _normalize_breakpoints(raw_bps, set(by_name))
    if bps is None:
        return None
    step_bps = _normalize_breakpoints(step_breakpoints, set(by_name))
    if step_bps is None:
        return None
    for bp in step_bps:
        if not any(b["after"].lower() == bp["after"].lower() and b["action"] == bp["action"] for b in bps):
            if not any(b["id"] == bp["id"] for b in bps):
                bps.append(bp)
    first = next((s for s in steps if not s.get("depends_on_indices")), steps[0])
    return {
        "name": resolved_name,
        "title": str(raw.get("title") or resolved_name).strip()[:200],
        "summary": str(raw.get("summary") or "").strip()[:600],
        "topology": topology,
        "first_turn": str(raw.get("first_turn") or first["name"]).strip()[:128],
        "steps": steps,
        "source": source,
        "blind_round": blind_round_default,
        "map_shards": map_exp["meta"],
        "race_groups": [race_exp["meta"]] if race_exp["meta"] else [],
        "fork_universes": fork_exp["meta"],
        "breakpoints": bps,
        "verification_posture": posture,
        "cast": cast_specs,
    }


def workflow_template(name: str) -> dict[str, Any] | None:
    """A built-in or bundled workflow template by name (``None`` when unknown)."""
    key = str(name or "").strip().lower()
    raw = _WORKFLOW_BUILTINS.get(key)
    if raw is not None:
        return _normalize_workflow({**raw, "name": key}, name=key, source="builtin")
    bdir = _bundled_workflows_dir()
    if bdir:
        for wf_name, path in _user_workflow_files([bdir]):
            if wf_name == key:
                parsed = _read_workflow_file(path)
                if parsed is not None:
                    return _normalize_workflow(parsed, name=wf_name, source=path)
    return None


def _user_workflow_files(dirs: list[str]) -> list[tuple[str, str]]:
    """``[(name, path)]`` for every workflow file in *dirs* (nearest directory wins)."""
    found: dict[str, str] = {}
    for directory in dirs:
        try:
            entries = sorted(os.listdir(directory))
        except OSError:
            continue
        for entry in entries:
            low = entry.lower()
            for ext in (".yaml", ".yml", ".json"):
                if low.endswith(ext):
                    stem = entry[: -len(ext)].strip().lower()
                    if stem and stem not in found:
                        found[stem] = os.path.join(directory, entry)
                    break
    return sorted(found.items())


def load_workflow(name: str, *, project_root: str = "", bus_root: str = "") -> dict[str, Any] | None:
    """Resolve a workflow by name: ``.swarm/workflows/<name>.yaml`` first, built-ins second.

    A repository file overrides a built-in of the same name, so a team can specialize ``tdd``
    without renaming it. An explicit path (``--workflow path/to/file.yaml``) is also accepted.
    ``None`` means "unknown workflow" and the caller must refuse the launch.
    """
    raw_name = str(name or "").strip()
    if raw_name:
        low_raw = raw_name.lower()
        if low_raw.endswith((".yaml", ".yml", ".json")):
            candidates = [raw_name]
            if not os.path.isabs(raw_name):
                if project_root:
                    candidates.insert(0, os.path.join(str(project_root), raw_name))
                if bus_root:
                    candidates.insert(0, os.path.join(str(bus_root), raw_name))
            for cand in candidates:
                if os.path.isfile(cand):
                    raw = _read_workflow_file(cand)
                    stem = os.path.splitext(os.path.basename(cand))[0].strip().lower() or "workflow"
                    tpl = _normalize_workflow(raw, name=stem, source=os.path.abspath(cand).replace("\\", "/"))
                    return tpl
    key = raw_name.lower()
    if not key:
        return None
    safe = "".join(ch for ch in key if ch.isalnum() or ch in "-_.")
    if safe and safe == key:
        for _, path in _user_workflow_files(_workflow_dirs(project_root, bus_root)):
            if os.path.splitext(os.path.basename(path))[0].strip().lower() == key:
                raw = _read_workflow_file(path)
                tpl = _normalize_workflow(raw, name=key, source=path.replace("\\", "/"))
                # A repository file of the same name *owns* the workflow: an invalid override
                # is refused (None) rather than silently falling back to the built-in.
                return tpl
    return workflow_template(key)


def workflow_catalog(*, project_root: str = "", bus_root: str = "") -> list[dict[str, Any]]:
    """Every selectable workflow: built-ins plus the repo's own files (with their source)."""
    out: dict[str, dict[str, Any]] = {}
    for key in WORKFLOW_NAMES:
        tpl = workflow_template(key)
        if tpl is not None:
            out[key] = {
                "name": tpl["name"],
                "title": tpl["title"],
                "summary": tpl["summary"],
                "topology": tpl["topology"],
                "steps": [s["name"] for s in tpl["steps"]],
                "source": "builtin",
                "blind_round": bool(tpl.get("blind_round")),
                "breakpoints": len(tpl.get("breakpoints") or []),
                "fork_universes": len((tpl.get("fork_universes") or {}).get("universes") or []),
                "verification_posture": str((tpl.get("verification_posture") or {}).get("posture") or ""),
            }
    for stem, path in _user_workflow_files(_workflow_dirs(project_root, bus_root)):
        tpl = _normalize_workflow(_read_workflow_file(path), name=stem, source=path.replace("\\", "/"))
        if tpl is None:
            continue
        out[stem] = {
            "name": tpl["name"],
            "title": tpl["title"],
            "summary": tpl["summary"],
            "topology": tpl["topology"],
            "steps": [s["name"] for s in tpl["steps"]],
            "source": tpl["source"],
            "blind_round": bool(tpl.get("blind_round")),
            "breakpoints": len(tpl.get("breakpoints") or []),
            "fork_universes": len((tpl.get("fork_universes") or {}).get("universes") or []),
            "verification_posture": str((tpl.get("verification_posture") or {}).get("posture") or ""),
        }
    return [out[k] for k in sorted(out)]


def _workflow_can_write(role: str) -> bool:
    """True when *role* may write code (used to scope a launch's ``paths`` onto lanes)."""
    try:
        prof = _b._policies.resolve_role_profile(role)
    except Exception:
        return True
    return not bool(getattr(prof, "can_judge", False))


def workflow_subtasks(
    template: dict[str, Any] | None,
    *,
    goal: str = "",
    paths: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Compile a workflow template into the ``hive_task(action='plan_steps')`` subtask list."""
    if not isinstance(template, dict):
        return []
    clean_goal = str(goal or "").strip()
    clean_paths = [str(p).strip() for p in (paths or []) if str(p or "").strip()]
    template_posture = template.get("verification_posture")
    template_blind = bool(template.get("blind_round"))
    breakpoints_by_step: dict[str, list[dict[str, Any]]] = {}
    for bp in template.get("breakpoints") or []:
        if isinstance(bp, dict) and bp.get("after"):
            breakpoints_by_step.setdefault(str(bp["after"]).lower(), []).append(dict(bp))
    out: list[dict[str, Any]] = []
    for step in template.get("steps") or []:
        if not isinstance(step, dict):
            continue
        objective = str(step.get("objective") or "")
        if clean_goal and "{goal}" in objective:
            objective = objective.replace("{goal}", clean_goal)
        elif clean_goal and not objective:
            objective = clean_goal
        sub: dict[str, Any] = {
            "name": step["name"],
            "role": step["role"],
            "kind": step.get("kind") or "lane",
            "lane_key": step["name"],
            "objective": objective,
        }
        if step.get("depends_on_indices"):
            sub["depends_on_indices"] = list(step["depends_on_indices"])
        if step.get("requires_verdict"):
            sub["requires_verdict"] = True
        if step.get("race_group"):
            sub["race_group"] = step["race_group"]
        if step.get("evidence_cmd"):
            sub["evidence_cmd"] = step["evidence_cmd"]
        lane_paths = [str(p) for p in (step.get("paths") or []) if str(p or "").strip()]
        if not lane_paths and clean_paths and _workflow_can_write(step["role"]):
            lane_paths = list(clean_paths)
        if lane_paths:
            sub["allowed_paths"] = lane_paths
        # Wave 28.10 primitives carried onto the planned lane so the runner/board can act on them.
        pkt_meta: dict[str, Any] = {}
        eff_blind = bool(step.get("blind_round", template_blind))
        if eff_blind:
            sub["blind_round"] = True
            pkt_meta["blind_round"] = True
        if step.get("persona"):
            sub["persona"] = step["persona"]
            pkt_meta["persona"] = step["persona"]
        if step.get("skeleton"):
            sub["skeleton"] = step["skeleton"]
            pkt_meta["skeleton"] = step["skeleton"]
        if step.get("fork_universe"):
            sub["fork_universe"] = step["fork_universe"]
            pkt_meta["fork_universe"] = step["fork_universe"]
        if step.get("fork_group"):
            sub["fork_group"] = step["fork_group"]
            pkt_meta["fork_group"] = step["fork_group"]
        eff_posture = step.get("verification_posture") or template_posture
        if isinstance(eff_posture, dict) and eff_posture.get("posture"):
            sub["verification_posture"] = dict(eff_posture)
            pkt_meta["verification_posture"] = dict(eff_posture)
        step_bps = breakpoints_by_step.get(str(step["name"]).lower()) or []
        if step_bps:
            sub["breakpoints_after"] = [dict(b) for b in step_bps]
            pkt_meta["breakpoints_after"] = [dict(b) for b in step_bps]
        if pkt_meta:
            sub["work_packet"] = pkt_meta
        out.append(sub)
    return out


def workflow_first_turn(template: dict[str, Any] | None) -> dict[str, Any]:
    """The single lane a fused launch dispatches in turn 1 for *template*."""
    if not isinstance(template, dict) or not template.get("steps"):
        return {}
    steps = [s for s in template["steps"] if isinstance(s, dict)]
    if not steps:
        return {}
    wanted = str(template.get("first_turn") or "").strip().lower()
    chosen = next((s for s in steps if str(s.get("name") or "").lower() == wanted), None)
    if chosen is None:
        chosen = next((s for s in steps if not s.get("depends_on_indices")), steps[0])
    return {"name": chosen["name"], "role": chosen["role"], "reason": f"workflow {template.get('name')} first lane"}

