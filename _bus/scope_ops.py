"""Swarm bus submodule: scope_ops."""
from __future__ import annotations

import hashlib, json, os, sqlite3, uuid
from typing import Any

from ._ref import bus_ref as _b

def _compile_scope_digest(scope: dict[str, Any], steps: list[dict[str, Any]], summary: str, verified: bool) -> str:
    work_steps = [
        s for s in steps
        if str(s.get("role_profile") or "").strip().lower() != "coordinator"
        and str(s.get("name") or "").strip().lower() != "coordinator"
    ] or list(steps)
    done_n = sum(1 for s in work_steps if s["status"] == "done")
    fail_n = sum(1 for s in work_steps if s["status"] in ("failed", "blocked"))
    skip_n = sum(1 for s in work_steps if s["status"] == "skipped")
    denom = max(done_n, len(work_steps) - skip_n) if skip_n < len(work_steps) else len(work_steps)
    head = f"Completed {done_n}/{denom} tasks ({'verified' if verified else 'unverified'})"
    head += (f", {fail_n} incomplete" if fail_n else "") + (f", {skip_n} skipped" if skip_n else "")
    parts = [head] + ([summary.strip()] if summary.strip() else [])
    for s in work_steps:
        if len("\n".join(parts)) >= _b.SCOPE_DIGEST_MAX_CHARS:
            break
        parts.append(f"- {s.get('name') or s['step_id']} ({s['status']})")
    text = "\n".join(parts)
    return text if len(text) <= _b.SCOPE_DIGEST_MAX_CHARS else (text[: _b.SCOPE_DIGEST_MAX_CHARS - 3].rstrip() + "...")

def _scope_descendants_bottom_up(conn: sqlite3.Connection, scope_id: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen = {scope_id}
    def _walk(pid: str) -> None:
        children = conn.execute(
            "SELECT * FROM scopes WHERE parent_scope_id=? ORDER BY created_ts ASC",
            (pid,),
        ).fetchall()
        for ch in children:
            cid = str(ch["scope_id"])
            if cid in seen:
                continue
            seen.add(cid)
            _walk(cid)
            out.append(dict(ch))
    _walk(scope_id)
    return out

def scope_reopen(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    reopened_by: str = "",
    reason: str = "",
    include_children: bool = False,
) -> dict[str, Any]:
    """Atomically reopen a non-cancelled closed scope, reactivate dormant members (preserving retired), and sync lineage."""
    if not scope_id:
        return {"ok": False, "error": "scope_not_found"}

    def _latest_coord_row(target_sid: str) -> dict[str, Any] | None:
        rows = conn.execute(
            "SELECT * FROM roster WHERE scope_id=? AND state != 'retired' ORDER BY (state IN ('active','waiting','dormant')) DESC, started_ts DESC, rowid DESC",
            (target_sid,),
        ).fetchall()
        coord_best: dict[str, Any] | None = None
        lead_best: dict[str, Any] | None = None
        for r in rows:
            rp = _b._policies.resolve_role_profile(str(r["role_profile"] or "")).name
            if rp == "coordinator" and coord_best is None:
                coord_best = dict(r)
                break
            if rp == "lead" and lead_best is None:
                lead_best = dict(r)
        return coord_best or lead_best

    def _op() -> dict[str, Any]:
        scope = _b.scope_get(conn, scope_id)
        if scope is None:
            return {"ok": False, "error": "scope_not_found"}
        coord = _latest_coord_row(scope_id)
        coord_name = str(coord.get("role_name") or "") if coord else ""
        coord_sess = str(coord.get("child_session") or "") if coord else ""
        st = str(scope.get("state") or "open").strip().lower()
        closed_by = str(scope.get("closed_by") or "").strip()
        if st == "open" and not scope.get("closed_ts"):
            return {
                "ok": True,
                "already_open": True,
                "scope_id": scope_id,
                "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
                "coordinator_name": coord_name,
                "coordinator_session": coord_sess,
                "reopened_children": [],
            }
        if st != "closed" or closed_by.lower() in _b.CANCELLED_CLOSED_BY:
            return {
                "ok": False,
                "error": "cannot_reopen_cancelled_or_invalid",
                "state": scope.get("state"),
                "closed_by": closed_by,
            }
        now = _b._now()
        conn.execute(
            "UPDATE scopes SET state='open', closed_ts=NULL, closed_by='', summary='', watchdog_muted=0, watchdog_state_json='{}' WHERE scope_id=?",
            (scope_id,),
        )
        _b.scope_patch_loop_spec(
            conn,
            scope_id,
            {"suspended": False, "user_stopped": False, "resumed_ts": now},
            delete_keys=("user_stopped_reason", "user_stopped_ts", "suspend_reason", "suspended_by", "suspended_ts"),
        )
        # Transition dormant members -> waiting while strictly preserving explicitly retired members!
        conn.execute(
            "UPDATE roster SET state='waiting', pending_wake=0, stopped_ts=NULL, last_seen_ts=? WHERE scope_id=? AND state='dormant'",
            (now, scope_id),
        )
        if coord is not None and coord_sess and str(coord.get("state") or "") != "retired":
            conn.execute(
                "UPDATE roster SET state='waiting', pending_wake=0, stopped_ts=NULL, last_seen_ts=? WHERE scope_id=? AND child_session=? AND state!='retired'",
                (now, scope_id, coord_sess),
            )
            st_row = conn.execute(
                "SELECT step_id, status, work_packet_json FROM steps WHERE scope_id=? AND (child_session=? OR (?!='' AND lower(name)=lower(?))) ORDER BY step_id DESC LIMIT 1",
                (scope_id, coord_sess, coord_name, coord_name),
            ).fetchone()
            if st_row is not None:
                st_cur = str(st_row["status"] or "").strip().lower()
                st_pkt = _b._parse_meta(st_row["work_packet_json"])
                if st_cur not in ("paused", "cancelled", "canceled") and not st_pkt.get("cancelled"):
                    conn.execute(
                        "UPDATE steps SET status='active', ended_ts=NULL WHERE scope_id=? AND step_id=?",
                        (scope_id, int(st_row["step_id"])),
                    )
        reopened_children: list[str] = []
        if include_children:
            for desc in _scope_descendants_bottom_up(conn, scope_id):
                d_sid = str(desc.get("scope_id") or "").strip()
                d_st = str(desc.get("state") or "").strip().lower()
                d_cb = str(desc.get("closed_by") or "").strip().lower()
                if not d_sid or d_sid == scope_id or d_st != "closed" or d_cb in _b.CANCELLED_CLOSED_BY:
                    continue
                conn.execute(
                    "UPDATE scopes SET state='open', closed_ts=NULL, closed_by='', summary='', watchdog_muted=0, watchdog_state_json='{}' WHERE scope_id=?",
                    (d_sid,),
                )
                _b.scope_patch_loop_spec(
                    conn,
                    d_sid,
                    {"suspended": False, "user_stopped": False, "resumed_ts": now},
                    delete_keys=("user_stopped_reason", "user_stopped_ts", "suspend_reason", "suspended_by", "suspended_ts"),
                )
                conn.execute(
                    "UPDATE roster SET state='waiting', pending_wake=0, stopped_ts=NULL, last_seen_ts=? WHERE scope_id=? AND state='dormant'",
                    (now, d_sid),
                )
                d_coord = _latest_coord_row(d_sid)
                if d_coord and d_coord.get("child_session") and str(d_coord.get("state") or "") != "retired":
                    conn.execute(
                        "UPDATE roster SET state='waiting', pending_wake=0, stopped_ts=NULL, last_seen_ts=? WHERE scope_id=? AND child_session=? AND state!='retired'",
                        (now, d_sid, str(d_coord["child_session"])),
                    )
                reopened_children.append(d_sid)
        return {
            "ok": True,
            "reopened": True,
            "scope_id": scope_id,
            "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
            "coordinator_name": coord_name,
            "coordinator_session": coord_sess,
            "reopened_children": reopened_children,
        }

    res = _b._run_immediate(conn, _op)
    if res.get("reopened"):
        _b._set_closing_mark(conn, scope_id, False)
        r_id = str(res.get("root_swarm_id") or scope_id)
        updated_sc = _b.scope_get(conn, scope_id)
        if updated_sc is not None:
            _b._partition_sync_scope(conn, updated_sc, state="open")
        coord_sess = str(res.get("coordinator_session") or "").strip()
        if coord_sess:
            _b._partition_sync_member(conn, scope_id, _b.member_row(conn, scope_id, coord_sess))
        pctx = _b._partition_context_for_conn(conn)
        base_db = pctx[1] if pctx is not None else None
        root_own = _b._scope_root_owner(conn, scope_id)
        _b.lineage_update_root_state(r_id, "open", root_owner_session=root_own, base_db_path=base_db)
        _b._publish_scope_event(
            conn,
            "scope.reopened",
            root_swarm_id=r_id,
            scope_id=scope_id,
            root_owner_session=root_own,
            payload={
                "scope_id": scope_id,
                "reopened_by": str(reopened_by or "")[:128],
                "reason": str(reason or "")[:400],
                "coordinator": str(res.get("coordinator_name") or ""),
            },
        )
        _fire = getattr(_b, "_fire_scope_hooks", None)
        if callable(_fire):
            _fire("post_reopen", conn, scope_id=scope_id, result=res)
        # LIFE2-03/LIFE2-08: a reopen resumes warm worktrees whose base branch may have moved while
        # the scope was closed. Clean lanes are rebased immediately; dirty/conflicting lanes are
        # reported and left untouched so no work is destroyed.
        try:
            _pctx = _b._partition_context_for_conn(conn)
            _bus_root = str(_pctx[1]) if _pctx is not None else ""
            res["worktree_rebase"] = rebase_drifted_worktrees(conn, scope_id, bus_root=_bus_root)
        except Exception as _exc:
            res["worktree_rebase"] = {"ok": False, "error": f"rebase_failed: {type(_exc).__name__}"}
    return res

def scope_active_unsubmitted_with_work(conn: sqlite3.Connection, scope_id: str) -> list[dict[str, Any]]:
    """Return non-coordinator active steps whose step_id produced non-evidence deliverables/artifacts not yet submitted."""
    if not scope_id or conn is None:
        return []
    active_steps = conn.execute(
        "SELECT * FROM steps WHERE scope_id=? AND status='active' ORDER BY step_id ASC",
        (scope_id,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in active_steps:
        st = dict(r)
        if str(st.get("status") or "").lower() in ("skipped", "cancelled"):
            continue
        rp = str(st.get("role_profile") or "coder").strip().lower()
        if _b._policies.is_coordinator_role(rp) or _b._policies.resolve_role_profile(rp).can_manage:
            continue
        step_id = int(st["step_id"])
        cs = str(st.get("child_session") or "").strip()
        m = _b.member_row(conn, scope_id, cs) if cs else None
        art_rows = conn.execute(
            "SELECT id, name, type, step_id, created_ts FROM artifacts"
            " WHERE scope_id=? AND step_id=? AND type NOT IN ('evidence', 'scope_digest')"
            " ORDER BY id DESC LIMIT 20",
            (scope_id, step_id),
        ).fetchall()
        if not art_rows:
            continue
        out.append({
            "step_id": step_id,
            "name": str(st.get("name") or ""),
            "lane_key": str(st.get("lane_key") or ""),
            "role_profile": rp,
            "child_session": cs,
            "member_name": str((m or {}).get("role_name") or st.get("lane_key") or st.get("name") or ""),
            "artifact_count": len(art_rows),
            "artifacts": [
                {"id": int(a["id"]), "name": str(a["name"] or ""), "type": str(a["type"] or ""), "step_id": int(a["step_id"] or 0)}
                for a in art_rows[:10]
            ],
        })
    return out

def scope_claim_refinery(conn: sqlite3.Connection, scope_id: str, *, work_packet: Any = None,
                         depends_on: list[int] | None = None, require_multi_mutator: bool = True) -> int | None:
    """Atomically claim and create the single refinery-integrate step under BEGIN IMMEDIATE."""
    def _op() -> int | None:
        scope = _b.scope_get(conn, scope_id)
        if scope is None or scope.get("state") != "open":
            return None
        steps = _b.step_list(conn, scope_id)
        if (any(s["status"] in _b.STEP_NON_TERMINAL for s in steps)
            or any(str(s.get("role_profile") or "").lower() == "refinery" for s in steps)
            or any(s["status"] not in ("skipped", "cancelled", "canceled") and not _b.gate_eval(conn, scope_id, int(s["step_id"]))["ok"] for s in steps)):
            return None
        mut_rows = conn.execute(
            "SELECT DISTINCT a.step_id, s.role_profile FROM artifacts a JOIN steps s ON a.scope_id=s.scope_id AND a.step_id=s.step_id"
            " WHERE a.scope_id=? AND a.type='delta'", (scope_id,),
        ).fetchall()
        mut_cnt = sum(1 for r in mut_rows if _b._policies.resolve_role_profile(str(r["role_profile"] or "")).needs_refinery)
        wt_rows = conn.execute(
            "SELECT DISTINCT role_profile, trim(worktree_path) AS wt FROM roster"
            " WHERE scope_id=? AND trim(worktree_path)!=''",
            (scope_id,),
        ).fetchall()
        wt_cnt = len({
            os.path.normcase(os.path.normpath(str(r["wt"])))
            for r in wt_rows
            if _b._policies.resolve_role_profile(str(r["role_profile"] or "")).needs_refinery
        })
        if mut_cnt == 0 or (require_multi_mutator and mut_cnt < 2 and wt_cnt < 2):
            return None
        cur = conn.execute(
            "INSERT INTO steps(scope_id, name, role_profile, kind, status, attempt, max_attempts, depends_on_json,"
            " work_packet_json, requires_verdict, evidence_cmd, git_base_sha, lane_key) VALUES(?, 'refinery-integrate', 'refinery', 'lane', 'pending', 1, 2, ?, ?, 0, '', '', 'refinery')",
            (scope_id, json.dumps([int(x) for x in (depends_on or [])]), _b._to_json(work_packet, "{}")))
        return int(cur.lastrowid or 0)
    return _b._run_immediate(conn, _op)

def scope_claim_digest(conn: sqlite3.Connection, scope_id: str) -> bool:
    """Atomically claim digest readiness once per terminal wave under BEGIN IMMEDIATE without altering scopes.state."""
    def _op() -> bool:
        scope = _b.scope_get(conn, scope_id)
        if scope is None or scope.get("state") != "open" or scope.get("closed_ts"):
            return False
        steps = _b.step_list(conn, scope_id)
        # TOPO-07: a paused step is deliberately non-terminal — a digest must not be claimed over
        # work the coordinator postponed.
        if any(s["status"] in ("pending", "active", "waiting", "paused", "failed", "blocked") for s in steps) or any(
                s["status"] != "skipped" and not _b.gate_eval(conn, scope_id, int(s["step_id"]))["ok"] for s in steps):
            return False
        wave_sig = [[int(s["step_id"]), str(s.get("status") or ""), int(s.get("attempt") or 1)] for s in steps]
        fp = hashlib.sha256(json.dumps(wave_sig, separators=(",", ":")).encode("utf-8")).hexdigest()
        target_scope = str(scope.get("parent_scope_id") or scope_id)
        dig_name = f"scope_digest:{scope_id}"
        dig_producer = str(scope.get("owner_session") or scope_id)
        now = _b._now()
        row = conn.execute(
            "SELECT id, meta_json FROM artifacts"
            " WHERE scope_id=? AND step_id=0 AND attempt=1 AND name=? AND type='scope_digest'"
            " ORDER BY version DESC, id DESC LIMIT 1",
            (target_scope, dig_name),
        ).fetchone()
        if row is not None:
            meta = _b._parse_meta(row["meta_json"])
            if str(meta.get("wave_fingerprint") or "") == fp:
                return False
            meta["wave_fingerprint"] = fp
            meta["wave_steps"] = wave_sig
            meta["claimed_ts"] = now
            conn.execute(
                "UPDATE artifacts SET meta_json=?, created_ts=? WHERE id=?",
                (json.dumps(meta, ensure_ascii=False), now, int(row["id"])),
            )
            return True
        digest_preview = _compile_scope_digest(scope, steps, str(scope.get("summary") or ""), True)
        meta_s = json.dumps({"wave_fingerprint": fp, "wave_steps": wave_sig, "claimed_ts": now}, ensure_ascii=False)
        conflict = conn.execute(
            "SELECT id FROM artifacts WHERE scope_id=? AND producer_session=? AND step_id=0 AND name=? AND attempt=1 LIMIT 1",
            (target_scope, dig_producer, dig_name),
        ).fetchone()
        if conflict is not None:
            conn.execute(
                "UPDATE artifacts SET type='scope_digest', body=?, meta_json=?, created_ts=? WHERE id=?",
                (digest_preview, meta_s, now, int(conflict["id"])),
            )
        else:
            conn.execute(
                "INSERT INTO artifacts(scope_id, step_id, attempt, name, type, body, meta_json, git_tree_sha, producer_session, created_ts)"
                " VALUES(?, 0, 1, ?, 'scope_digest', ?, ?, '', ?, ?)",
                (target_scope, dig_name, digest_preview, meta_s, dig_producer, now),
            )
        return True
    return bool(_b._run_immediate(conn, _op))

def scope_rollup_to_parent(conn: sqlite3.Connection, child_scope_id: str, *, summary: str = "", verified: bool = True) -> dict[str, Any]:
    """Roll up child scope completion/summary into parent scope's step & newly ready downstream DAG steps."""
    if not child_scope_id:
        return {"rolled_up": False, "parent_scope_id": None, "parent_step_id": 0, "newly_ready_steps": []}
    def _op() -> dict[str, Any]:
        child = _b.scope_get(conn, child_scope_id)
        if child is None or not child.get("parent_scope_id"):
            return {
                "rolled_up": False,
                "parent_scope_id": None,
                "parent_step_id": int(child.get("parent_step_id") or 0) if child else 0,
                "newly_ready_steps": [],
            }
        parent_scope_id = str(child["parent_scope_id"])
        parent_step_id = int(child.get("parent_step_id") or 0)
        parent = _b.scope_get(conn, parent_scope_id)
        if parent is None:
            return {"rolled_up": False, "parent_scope_id": parent_scope_id, "parent_step_id": parent_step_id, "newly_ready_steps": []}
        before_steps = _b.step_list(conn, parent_scope_id)
        before_map = {int(s["step_id"]): str(s["status"]) for s in before_steps}
        ready_before = {int(s["step_id"]) for s in before_steps if s["status"] == "pending" and _b._deps_satisfied(s, before_map)}
        child_steps = _b.step_list(conn, child_scope_id)
        sum_txt = (summary or "").strip() or str(child.get("summary") or "").strip()
        digest = _compile_scope_digest(child, child_steps, sum_txt, bool(verified))
        producer = str(child.get("owner_session") or child_scope_id)
        dig_name = f"scope_digest:{child_scope_id}"
        dig_meta: dict[str, Any] = {"child_scope_id": child_scope_id, "verified": bool(verified), "rolled_up": True}
        prev_dig = conn.execute(
            "SELECT meta_json FROM artifacts WHERE scope_id=? AND step_id=? AND attempt=1 AND name=? AND type='scope_digest'"
            " ORDER BY COALESCE(version, 1) DESC, id DESC LIMIT 1",
            (parent_scope_id, parent_step_id, dig_name),
        ).fetchone()
        if prev_dig is not None:
            prev_meta = _b._parse_meta(prev_dig["meta_json"])
            for k in ("wave_fingerprint", "wave_steps", "claimed_ts"):
                if k in prev_meta:
                    dig_meta[k] = prev_meta[k]
        _b.artifact_add(
            conn,
            parent_scope_id,
            producer,
            dig_name,
            type_value="scope_digest",
            body=digest,
            meta=dig_meta,
            step_id=parent_step_id,
            attempt=1,
        )
        if parent_step_id > 0:
            pstep = _b.step_get(conn, parent_scope_id, parent_step_id)
            if pstep is not None and pstep["status"] in ("pending", "active", "waiting"):
                p_att = max(1, int(pstep.get("attempt") or 1))
                now = _b._now()
                if verified:
                    d_prod = str(pstep.get("child_session") or producer or "rollup")
                    _b.artifact_add(
                        conn,
                        parent_scope_id,
                        d_prod,
                        f"rollup:{child_scope_id}",
                        type_value="delta",
                        body=digest[:_b.MAX_ARTIFACT_BODY],
                        meta={"status": "done", "child_scope_id": child_scope_id, "verified": True},
                        step_id=parent_step_id,
                        attempt=p_att,
                    )
                    need_v = bool(int(pstep.get("requires_verdict") or 0))
                    new_st = "waiting" if (need_v and not _b._has_valid_verdict(conn, parent_scope_id, pstep, p_att)) else "done"
                    if new_st == "done":
                        conn.execute("UPDATE steps SET status='done', ended_ts=COALESCE(ended_ts, ?) WHERE scope_id=? AND step_id=?", (now, parent_scope_id, parent_step_id))
                    else:
                        conn.execute("UPDATE steps SET status='waiting' WHERE scope_id=? AND step_id=?", (parent_scope_id, parent_step_id))
                else:
                    conn.execute("UPDATE steps SET status='failed', ended_ts=COALESCE(ended_ts, ?) WHERE scope_id=? AND step_id=?", (now, parent_scope_id, parent_step_id))
        after_steps = _b.step_list(conn, parent_scope_id)
        after_map = {int(s["step_id"]): str(s["status"]) for s in after_steps}
        newly_ready = [int(s["step_id"]) for s in after_steps if s["status"] == "pending" and int(s["step_id"]) not in ready_before and _b._deps_satisfied(s, after_map)]
        return {
            "rolled_up": True,
            "parent_scope_id": parent_scope_id,
            "parent_step_id": parent_step_id,
            "newly_ready_steps": newly_ready,
            "root_swarm_id": str(parent.get("root_swarm_id") or parent_scope_id),
        }
    res = _b._run_immediate(conn, _op)
    if res.get("rolled_up"):
        _b._publish_scope_event(
            conn,
            "scope.rollup",
            root_swarm_id=str(res.get("root_swarm_id") or res.get("parent_scope_id") or child_scope_id),
            scope_id=str(res.get("parent_scope_id") or child_scope_id),
            payload={"child_scope_id": child_scope_id, "parent_step_id": res["parent_step_id"], "newly_ready_count": len(res["newly_ready_steps"])},
        )
    res.pop("root_swarm_id", None)
    return res

def replay_state_at_seq(conn: sqlite3.Connection, scope_id: str, at_seq: int) -> dict[str, Any]:
    """Reconstruct the room at ``at_seq`` on one clock (see ``_bus/replay.py``, API-08)."""
    from .replay import replay_state_at_seq as _replay_room

    return _replay_room(conn, scope_id, at_seq)

def fork_scope_from_seq(
    conn: sqlite3.Connection,
    source_scope_id: str,
    at_seq: int,
    override_goal: str | None = None,
    steer_note: str | None = None,
    *,
    new_scope_id: str = "",
    owner_session: str = "",
) -> dict[str, Any]:
    """Create a counterfactual scope seeded with historical facts & git_base_sha up to at_seq + optional steer."""
    src = _b.scope_get(conn, source_scope_id)
    if src is None:
        return {"ok": False, "error": f"no such scope {source_scope_id!r}"}
    snap = replay_state_at_seq(conn, source_scope_id, at_seq)
    if not snap.get("ok"):
        return snap
    fork_id = (new_scope_id or f"sw-{uuid.uuid4().hex[:10]}").strip()[:64]
    src_va = _b._parse_meta(src.get("vision_anchor_json"))
    src_lp = _b._parse_meta(src.get("loop_spec_json"))
    eff_goal = (override_goal or "").strip() or str(src_va.get("goal") or "")
    # SILENT-06: a counterfactual must branch from a real 40-hex commit, not from the 16-hex dirty
    # tree fingerprint. ``resolve_git_base_sha`` prefers recorded history, then the commit that was
    # HEAD at the cut, and only then current HEAD (an honest ``source`` is reported either way).
    cutoff = 0.0
    try:
        cutoff = float(snap.get("cutoff_ts") or 0.0)
    except (TypeError, ValueError):
        cutoff = 0.0
    base_res = resolve_git_base_sha(conn, source_scope_id, cutoff_ts=cutoff or None)
    commit_sha = str(base_res.get("commit_sha") or "").strip().lower()
    tree_fp = str(base_res.get("tree_fingerprint") or snap.get("git_tree_sha") or "").strip()
    if not commit_sha:
        try:
            from .lineage import record_internal_warning as _record_bus_warning

            _record_bus_warning(
                "fork",
                "git_base_sha_unresolved",
                f"scope={source_scope_id} project_root={base_res.get('project_root') or ''}",
            )
        except Exception:
            pass
    new_va = dict(src_va)
    new_va["goal"] = eff_goal
    new_va["forked_from"] = {
        "scope_id": source_scope_id,
        "at_seq": int(at_seq),
        "git_base_sha": commit_sha or tree_fp,
        "git_commit_sha": commit_sha,
        "tree_fingerprint": tree_fp,
        "base_source": str(base_res.get("source") or ""),
    }
    new_lp = dict(src_lp)
    new_lp["forked_from_scope"] = source_scope_id
    new_lp["forked_at_seq"] = int(at_seq)
    if commit_sha:
        new_lp["git_base_sha"] = commit_sha
        new_lp["git_base_source"] = str(base_res.get("source") or "")
    elif tree_fp:
        new_lp["git_base_sha"] = tree_fp
    if tree_fp:
        new_lp["git_base_tree_fingerprint"] = tree_fp
    eff_owner = str(owner_session or src.get("owner_session") or "")
    created = _b.scope_open(
        conn,
        scope_id=fork_id,
        root_swarm_id=fork_id,
        owner_session=eff_owner,
        tier=str(src.get("tier") or "B"),
        vision_anchor=new_va,
        loop_spec=new_lp,
        max_members=int(src.get("max_members") or 0),
        domain_profile=str(src.get("domain_profile") or "auto"),
    )
    copied_facts = 0
    for f in snap.get("facts") or []:
        try:
            _b.fact_put(
                conn,
                fork_id,
                str(f["key"]),
                f["value"],
                kind=str(f.get("kind") or "env"),
                namespace=str(f.get("namespace") or "workspace"),
                confidence=float(f.get("confidence") or 0.8),
                author_session=eff_owner,
                evidence_ref=f"fork:{source_scope_id}@{at_seq}",
            )
            copied_facts += 1
        except Exception:
            pass
    if steer_note and str(steer_note).strip():
        _b.post_msg(conn, fork_id, eff_owner or "owner", "owner", "steer", str(steer_note).strip(), parse_mentions=False)
    _b.event_append(conn, fork_id, "scope.forked", actor=eff_owner, payload={
        "source_scope_id": source_scope_id,
        "at_seq": int(at_seq),
        "git_base_sha": commit_sha or tree_fp,
        "git_commit_sha": commit_sha,
        "tree_fingerprint": tree_fp,
        "base_source": str(base_res.get("source") or ""),
    })
    return {
        "ok": True,
        "scope_id": fork_id,
        "source_scope_id": source_scope_id,
        "at_seq": int(at_seq),
        "git_base_sha": commit_sha or tree_fp,
        "git_commit_sha": commit_sha,
        "tree_fingerprint": tree_fp,
        "base_source": str(base_res.get("source") or ""),
        "copied_facts": copied_facts,
        "scope": created,
    }

def pod_list_paused(conn: sqlite3.Connection, scope_id: str) -> list[str]:
    sc = _b.scope_get(conn, scope_id)
    if sc is None:
        return []
    raw = _b._decode_json_val(sc.get("paused_pods_json"))
    if not isinstance(raw, list):
        return []
    return [str(x).strip() for x in raw if str(x or "").strip()]

def pod_is_paused(conn: sqlite3.Connection, scope_id: str, pod_label: str) -> bool:
    lbl = str(pod_label or "").strip().lower()
    if not lbl:
        return False
    return any(p.lower() == lbl for p in pod_list_paused(conn, scope_id))

def pod_set_paused(conn: sqlite3.Connection, scope_id: str, pod_label: str, paused: bool = True) -> dict[str, Any]:
    lbl = str(pod_label or "").strip()[:128]
    if not (scope_id and lbl):
        return {"ok": False, "error": "scope_id and pod_label are required"}

    def _op() -> dict[str, Any]:
        if _b.scope_get(conn, scope_id) is None:
            return {"ok": False, "error": f"no such scope {scope_id!r}"}
        cur = pod_list_paused(conn, scope_id)
        low = lbl.lower()
        filtered = [p for p in cur if p.lower() != low]
        if paused:
            filtered.append(lbl)
        conn.execute("UPDATE scopes SET paused_pods_json=? WHERE scope_id=?", (json.dumps(filtered, ensure_ascii=False), scope_id))
        return {"ok": True, "scope_id": scope_id, "pod_label": lbl, "paused": bool(paused), "paused_pods": filtered}

    res = _b._run_immediate(conn, _op)
    if res.get("ok"):
        _b.event_append(conn, scope_id, "pod.paused" if paused else "pod.resumed", payload={"pod_label": lbl, "paused": bool(paused)})
    return res

def scope_is_paused(conn: sqlite3.Connection, scope_id: str) -> bool:
    """True when the scope itself is suspended (TOPO-07), read from SQLite only.

    The suspension lives in ``scopes.loop_spec_json["suspended"]`` — the field
    ``_hooks.session_maps.is_scope_suspended`` already consults — so a paused swarm survives a
    restart instead of relying on the in-process ``_SUSPENDED_SCOPES`` map.
    """
    if not scope_id:
        return False
    scope = _b.scope_get(conn, scope_id)
    if scope is None:
        return False
    if str(scope.get("state") or "").strip().lower() == "suspended":
        return True
    spec = _b._parse_meta(scope.get("loop_spec_json"))
    return bool(spec.get("suspended")) if isinstance(spec, dict) else False


def scope_pause(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    reason: str = "",
    actor_session: str = "",
    pause_open_steps: bool = True,
    mark_spec: bool = True,
) -> dict[str, Any]:
    """Suspend a scope and park its open steps in one SQLite transaction (TOPO-07).

    * every ``pending``/``active``/``waiting`` step is parked through
      ``_bus.steps._pause_step_tx`` and tagged ``scope_wide=True``, so :func:`scope_resume`
      can restore exactly the steps this pause took and nothing the coordinator parked itself;
    * the suspension flag goes into ``loop_spec_json`` so hooks, the runner and the watchdog read
      it back from the database rather than from process memory.
    """
    if not scope_id:
        return {"ok": False, "error": "scope_id is required"}
    pause_step_fn = getattr(_b, "_pause_step_tx", None)
    now = _b._now()
    paused_ids: list[int] = []

    def _op() -> dict[str, Any]:
        scope = _b.scope_get(conn, scope_id)
        if scope is None:
            return {"ok": False, "error": f"no such scope {scope_id!r}"}
        cur_state_p = str(scope.get("state") or "").strip().lower()
        if cur_state_p != "open" or scope.get("closed_ts"):
            return {
                "ok": False,
                "error_code": "cannot_pause_closed_or_cancelled",
                "error": f"scope {scope_id!r} is {cur_state_p or 'closed'}; cannot pause",
                "state": scope.get("state"),
                "closed_by": str(scope.get("closed_by") or ""),
            }
        # TOPO-07 precedence: the suspension flag is written here unconditionally. A caller that
        # already persisted its own ``loop_spec_json`` (``mark_spec=False``, e.g. the
        # ``hive_scope(action='suspend')`` path) only loses the extra reason/actor fields — it can
        # never leave steps parked while ``scope_is_paused`` still reads False, which would let a
        # step-level pause win the runner's precedence check.
        spec_patch: dict[str, Any] = {"suspended": True, "suspended_ts": now}
        if mark_spec:
            if reason:
                spec_patch["suspend_reason"] = str(reason).strip()[:900]
            if actor_session:
                spec_patch["suspended_by"] = str(actor_session)[:128]
        _b.scope_patch_loop_spec(conn, scope_id, spec_patch)
        if pause_open_steps and callable(pause_step_fn):
            rows = conn.execute(
                "SELECT * FROM steps WHERE scope_id=? AND status IN ('pending', 'active', 'waiting') ORDER BY step_id ASC",
                (scope_id,),
            ).fetchall()
            for row in rows:
                res = pause_step_fn(
                    conn, scope_id, dict(row), reason=reason, actor_session=actor_session,
                    scope_wide=True, now=now,
                )
                if res.get("ok") and not res.get("already"):
                    paused_ids.append(int(res.get("step_id") or 0))
        return {
            "ok": True,
            "scope_id": scope_id,
            "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
            "paused": True,
            "paused_step_ids": paused_ids,
        }

    res = _b._run_immediate(conn, _op)
    if res.get("ok"):
        _b._publish_scope_event(
            conn,
            "scope.paused",
            root_swarm_id=str(res.get("root_swarm_id") or scope_id),
            scope_id=scope_id,
            session_id=str(actor_session or ""),
            payload={"paused_step_ids": paused_ids, "reason": str(reason or "")[:200]},
        )
    res.pop("root_swarm_id", None)
    return res


def scope_resume(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    reason: str = "",
    actor_session: str = "",
    resume_paused_steps: bool = True,
    mark_spec: bool = True,
) -> dict[str, Any]:
    """Clear a scope suspension and restore every step this pause parked (TOPO-07)."""
    if not scope_id:
        return {"ok": False, "error": "scope_id is required"}
    resume_step_fn = getattr(_b, "_resume_step_tx", None)
    now = _b._now()
    resumed: list[dict[str, Any]] = []

    def _op() -> dict[str, Any]:
        scope = _b.scope_get(conn, scope_id)
        if scope is None:
            return {"ok": False, "error": f"no such scope {scope_id!r}"}
        cur_state_r = str(scope.get("state") or "").strip().lower()
        if cur_state_r != "open" or scope.get("closed_ts"):
            return {
                "ok": False,
                "error_code": "cannot_resume_closed_or_cancelled",
                "error": f"scope {scope_id!r} is {cur_state_r or 'closed'}; cannot resume",
                "state": scope.get("state"),
                "closed_by": str(scope.get("closed_by") or ""),
            }
        # TOPO-07 precedence: clearing the flag is unconditional for the same reason the pause
        # writes it unconditionally — a resumed scope must never keep reading as suspended, and a
        # caller that wrote its own loop_spec first must not be able to desynchronise the two.
        # GBA-04: Clear BOTH suspended and user_stopped AND watchdog mute/pause_state atomically
        # inside scope_resume() (zero reliance on external monkey-patch wrappers!).
        spec_patch: dict[str, Any] = {"suspended": False, "user_stopped": False, "resumed_ts": now}
        if mark_spec and reason:
            spec_patch["resume_reason"] = str(reason).strip()[:900]
        _b.scope_patch_loop_spec(
            conn,
            scope_id,
            spec_patch,
            delete_keys=("user_stopped_reason", "user_stopped_ts", "suspend_reason", "suspended_by", "suspended_ts"),
        )
        wd_cur = _b._parse_meta(scope.get("watchdog_state_json")) if "watchdog_state_json" in scope else {}
        if isinstance(wd_cur, dict) and (wd_cur.get("muted") or wd_cur.get("pause_state") or wd_cur.get("paused_msg_id")):
            wd_cur["muted"] = False
            wd_cur["pause_state"] = {}
            wd_cur.pop("paused_msg_id", None)
            conn.execute(
                "UPDATE scopes SET watchdog_muted = 0, watchdog_state_json = ? WHERE scope_id = ?",
                (json.dumps(wd_cur, ensure_ascii=False), scope_id),
            )
        else:
            conn.execute("UPDATE scopes SET watchdog_muted = 0 WHERE scope_id = ?", (scope_id,))
        if resume_paused_steps and callable(resume_step_fn):
            rows = conn.execute(
                "SELECT * FROM steps WHERE scope_id=? AND status=? ORDER BY step_id ASC",
                (scope_id, _b.STEP_PAUSED),
            ).fetchall()
            for row in rows:
                st = dict(row)
                rec = _b._step_pause_record(st)
                if not rec.get("scope_wide"):
                    # A lane the coordinator parked by hand stays parked: resume only what
                    # this scope pause took, so an operator's sequencing survives the resume.
                    continue
                res = resume_step_fn(conn, scope_id, st, actor_session=actor_session, now=now)
                if res.get("resumed"):
                    resumed.append({"step_id": int(res.get("step_id") or 0), "status": str(res.get("status") or "")})
        return {
            "ok": True,
            "scope_id": scope_id,
            "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
            "suspended": False,
            "resumed_steps": resumed,
        }

    res = _b._run_immediate(conn, _op)
    if res.get("ok"):
        _b._publish_scope_event(
            conn,
            "scope.resumed",
            root_swarm_id=str(res.get("root_swarm_id") or scope_id),
            scope_id=scope_id,
            session_id=str(actor_session or ""),
            payload={"resumed_steps": resumed},
        )
        _fire = getattr(_b, "_fire_scope_hooks", None)
        if callable(_fire):
            _fire("post_resume", conn, scope_id=scope_id, result=res)
    res.pop("root_swarm_id", None)
    return res


def scope_integrate_plan(conn: sqlite3.Connection, scope_id: str) -> dict[str, Any]:
    """Where a scope's lane branches must land (TOPO-06).

    A child scope never integrates into ``project_root``: its lanes merge onto the *parent*
    scope's integrate branch, because ``project_root`` is the parent's own integration target
    and a child writing there would mutate the tree underneath sibling parent lanes that are
    still running. Only a root scope owns the final ``project_root`` merge, and only once its
    child scopes are closed (``blocked_by_open_children``).

    The bus answers the topology question (which scope id owns the integrate branch, whether
    ``project_root`` may be touched); naming the branch/worktree stays in
    ``_runner/worktrees_git.py`` so one slug function produces every branch name.
    """
    scope = _b.scope_get(conn, scope_id)
    if scope is None:
        return {"ok": False, "error": "scope_not_found", "scope_id": scope_id}
    parent_id = str(scope.get("parent_scope_id") or "").strip()
    open_children = [
        str(r["scope_id"])
        for r in conn.execute(
            "SELECT scope_id FROM scopes WHERE parent_scope_id=? AND state!='closed' AND closed_ts IS NULL ORDER BY created_ts ASC",
            (scope_id,),
        ).fetchall()
    ]
    if parent_id:
        parent = _b.scope_get(conn, parent_id) or {}
        live_lanes = conn.execute(
            "SELECT COUNT(*) AS n FROM steps WHERE scope_id=? AND status IN ('pending', 'active', 'waiting', 'paused')",
            (parent_id,),
        ).fetchone()
        return {
            "ok": True,
            "scope_id": scope_id,
            "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
            "depth": int(scope.get("depth") or 0),
            "parent_scope_id": parent_id,
            "parent_step_id": int(scope.get("parent_step_id") or 0),
            "integrate_scope_id": parent_id,
            "target": "parent_integrate",
            "mutates_project_root": False,
            "parent_live_lanes": int((live_lanes or {})["n"] if live_lanes is not None else 0),
            "parent_state": str(parent.get("state") or ""),
            "siblings": [
                str(r["scope_id"])
                for r in conn.execute(
                    "SELECT scope_id FROM scopes WHERE parent_scope_id=? AND scope_id!=? AND state!='closed' AND closed_ts IS NULL ORDER BY created_ts ASC",
                    (parent_id, scope_id),
                ).fetchall()
            ],
            "reason": (
                "child scope: lanes merge onto the parent integrate branch; project_root is the "
                "parent's integration target and must not be mutated underneath sibling lanes"
            ),
        }
    return {
        "ok": True,
        "scope_id": scope_id,
        "root_swarm_id": str(scope.get("root_swarm_id") or scope_id),
        "depth": int(scope.get("depth") or 0),
        "parent_scope_id": "",
        "parent_step_id": 0,
        "integrate_scope_id": scope_id,
        "target": "own_integrate",
        "mutates_project_root": True,
        "parent_live_lanes": 0,
        "open_children": open_children,
        "blocked_by_open_children": bool(open_children),
        "reason": (
            "root scope: lanes merge onto this scope's integrate branch and the verified combined tree "
            "is the only thing allowed to land on project_root"
            + (" (waiting for child scopes to close first)" if open_children else "")
        ),
    }


# ── v27 Wave 4A: git truth, worktree lifecycle, drift rebase, scope metrics ──────────────────
#
# Backend half of SILENT-02/06, LIFE2-03/08/10 and OBS-09. These live in the bus layer (no _runner
# imports) so the runner, the watchdog and the board all read one truth: a worktree row, a real
# 40-hex commit, and one metric dict per scope.

def _is_hex40(value: Any) -> bool:
    """True when *value* is a real git object name (40 lowercase hex chars)."""
    txt = str(value or "").strip().lower()
    return len(txt) == 40 and all(c in "0123456789abcdef" for c in txt)


def _git_out(cwd: str, *args: str, timeout: float = 8.0) -> tuple[int, str]:
    """Run one git command in *cwd*; returns (returncode, stdout). Never raises."""
    import subprocess

    if not str(cwd or "").strip():
        return (-1, "")
    try:
        git_env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_PREFIX", "GIT_ALTERNATE_OBJECT_DIRECTORIES")}
        git_env["GIT_TERMINAL_PROMPT"] = "0"
        cflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0) if os.name == "nt" else 0
        res = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(cwd), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, check=False, env=git_env, creationflags=cflags,
        )
        return (int(res.returncode), str(res.stdout or "").strip())
    except Exception:
        return (-1, "")


def scope_project_root(conn: sqlite3.Connection, scope_id: str) -> str:
    """Resolve a scope's ``project_root`` from its loop spec, then its vision anchor."""
    scope = _b.scope_get(conn, scope_id)
    if scope is None:
        return ""
    for raw in (scope.get("loop_spec_json"), scope.get("vision_anchor_json")):
        meta = _b._parse_meta(raw) if isinstance(raw, str) else (raw if isinstance(raw, dict) else {})
        if not isinstance(meta, dict):
            continue
        for key in ("project_root", "repo_root", "workspace", "cwd", "root_dir"):
            val = str(meta.get(key) or "").strip()
            if val:
                return val
    return ""


def resolve_git_base_sha(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    project_root: str = "",
    cutoff_ts: float | None = None,
) -> dict[str, Any]:
    """Resolve the best available *commit* base for a scope (SILENT-06).

    Evidence, strongest first: a 40-hex ``git_base_sha`` already on a step; a 40-hex
    ``git_commit_sha`` recorded on a historical artifact/event payload; ``git rev-parse HEAD`` of
    the scope's project root (current truth, never historical). The 16-hex tree fingerprint is
    carried separately and is never used as a commit.
    """
    root = str(project_root or "").strip() or scope_project_root(conn, scope_id)
    out = {"commit_sha": "", "tree_fingerprint": "", "source": "", "project_root": root}
    try:
        row = conn.execute(
            "SELECT git_base_sha FROM steps WHERE scope_id=? AND git_base_sha!='' ORDER BY step_id DESC LIMIT 1",
            (scope_id,),
        ).fetchone()
        if row is not None and _is_hex40(row["git_base_sha"]):
            out.update(commit_sha=str(row["git_base_sha"]).strip().lower(), source="step")
            return out
    except sqlite3.Error:
        pass
    art_cut = " AND created_ts<=?" if cutoff_ts is not None else ""
    ev_cut = " AND ts<=?" if cutoff_ts is not None else ""
    params: tuple[Any, ...] = (scope_id,) if cutoff_ts is None else (scope_id, float(cutoff_ts))
    for sql in (
        "SELECT meta_json FROM artifacts WHERE scope_id=? AND meta_json LIKE '%git_commit_sha%'"
        + art_cut + " ORDER BY id DESC LIMIT 5",
        "SELECT payload_json FROM events WHERE scope_id=? AND payload_json LIKE '%git_commit_sha%'"
        + ev_cut + " ORDER BY seq DESC LIMIT 5",
    ):
        try:
            for r in conn.execute(sql, params).fetchall():
                blob = _b._parse_meta(r[0]) if not isinstance(r[0], dict) else dict(r[0])
                cand = str((blob or {}).get("git_commit_sha") or "").strip().lower()
                if _is_hex40(cand):
                    out.update(commit_sha=cand, source="history")
                    return out
                tree = str((blob or {}).get("tree_fingerprint") or (blob or {}).get("git_tree_sha") or "").strip()
                if tree and not out["tree_fingerprint"]:
                    out["tree_fingerprint"] = tree[:64]
        except sqlite3.Error:
            continue
    if root:
        commit = ""
        fn = getattr(_b, "compute_git_commit_sha", None)
        if callable(fn):
            try:
                commit = str(fn(root) or "").strip().lower()
            except Exception:
                commit = ""
        if not _is_hex40(commit):
            code, stdout = _git_out(root, "rev-parse", "--verify", "HEAD")
            commit = stdout.splitlines()[0].strip().lower() if code == 0 and stdout else ""
        if cutoff_ts:
            # A counterfactual fork must branch from the code as it was at the cut, not from HEAD.
            # ``rev-list --before`` gives the commit that was HEAD at that instant.
            code_t, stdout_t = _git_out(root, "rev-list", "-1", f"--before=@{float(cutoff_ts):.0f}", "HEAD")
            historical = stdout_t.splitlines()[0].strip().lower() if code_t == 0 and stdout_t else ""
            if _is_hex40(historical):
                out.update(commit_sha=historical, source="history-git-time")
                tree_fn_t = getattr(_b, "compute_git_tree_sha", None)
                if callable(tree_fn_t) and not out["tree_fingerprint"]:
                    try:
                        out["tree_fingerprint"] = str(tree_fn_t(root) or "")[:64]
                    except Exception:
                        pass
                return out
        if _is_hex40(commit):
            out.update(commit_sha=commit, source="head")
        tree_fn = getattr(_b, "compute_git_tree_sha", None)
        if callable(tree_fn) and not out["tree_fingerprint"]:
            try:
                out["tree_fingerprint"] = str(tree_fn(root) or "")[:64]
            except Exception:
                pass
    return out


def bus_relative_path(bus_root: str, path: str) -> str:
    """Store a worktree path relative to the bus root when it lives inside it (LIFE2-10)."""
    raw = str(path or "").strip()
    root = str(bus_root or "").strip()
    if not raw or not root:
        return raw
    try:
        rel = os.path.relpath(os.path.abspath(raw), os.path.abspath(root))
    except (OSError, ValueError):
        return raw
    if rel == "." or rel.startswith("..") or os.path.isabs(rel):
        return raw
    return rel.replace(os.sep, "/")


def resolve_bus_path(bus_root: str, stored: str) -> str:
    """Undo :func:`bus_relative_path` for a stored worktree path."""
    raw = str(stored or "").strip()
    root = str(bus_root or "").strip()
    if not raw or not root or os.path.isabs(raw):
        return raw
    return os.path.normpath(os.path.join(root, raw))


def worktree_register(
    conn: sqlite3.Connection,
    scope_id: str,
    wt_path: str = "",
    *,
    step_id: int = 0,
    lane_key: str = "",
    branch_name: str = "",
    base_sha: str = "",
    bus_root: str = "",
    status: str = "active",
) -> dict[str, Any]:
    """Insert/refresh one ``worktrees`` row for a provisioned lane (SILENT-02 + LIFE2-10).

    Public ``bus`` facade API (``_bus.PUBLIC_COMPAT_API``): external consumers call it
    positionally as ``worktree_register(conn, scope_id, wt_path)``, so ``wt_path`` stays the
    third positional parameter while every richer field is keyword-only. The returned dict is
    the stored row (``id``, ``step_id``, ``wt_path``, ``branch_name``, ``base_sha``, ``status``,
    ``cleaned_ts``, …) plus ``ok``/``updated``/``wt_abs``.

    Paths are stored *bus-relative* when they live inside ``bus_root`` (LIFE2-10), so a
    ``$HERMES_HOME`` move keeps the row usable; ``wt_abs``/``resolve_bus_path`` undo it.
    """
    sid = str(scope_id or "").strip()
    if not sid:
        return {"ok": False, "error": "scope_id is required"}
    branch = str(branch_name or "").strip()
    lane = str(lane_key or "").strip()[:128]
    stored = bus_relative_path(bus_root, wt_path)
    if not stored:
        return {"ok": False, "error": "wt_path is required"}
    now = _b._now()
    state = str(status or "active").strip()[:32] or "active"

    def _op() -> dict[str, Any]:
        row = conn.execute(
            "SELECT id FROM worktrees WHERE scope_id=? AND ((branch_name=? AND branch_name!='')"
            " OR (wt_path=? AND wt_path!='')) ORDER BY id DESC LIMIT 1",
            (sid, branch, stored),
        ).fetchone()
        if row is not None:
            wid = int(row["id"])
            conn.execute(
                "UPDATE worktrees SET step_id=?, lane_key=?, wt_path=?, branch_name=?, base_sha=?,"
                " status=?, cleaned_ts=NULL WHERE id=?",
                (int(step_id or 0), lane, stored, branch, str(base_sha or "")[:64], state, wid),
            )
            stored_row = conn.execute("SELECT * FROM worktrees WHERE id=?", (wid,)).fetchone()
            return {
                **(dict(stored_row) if stored_row is not None else {}),
                "id": wid, "worktree_id": wid, "ok": True, "updated": True,
                "wt_path": stored, "wt_abs": resolve_bus_path(bus_root, stored),
            }
        cur = conn.execute(
            "INSERT INTO worktrees(scope_id, step_id, lane_key, wt_path, branch_name, base_sha, status, created_ts)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
            (sid, int(step_id or 0), lane, stored, branch, str(base_sha or "")[:64], state, now),
        )
        wid = int(cur.lastrowid or 0)
        stored_row = conn.execute("SELECT * FROM worktrees WHERE id=?", (wid,)).fetchone() if wid else None
        return {
            **(dict(stored_row) if stored_row is not None else {}),
            "id": wid, "worktree_id": wid, "ok": True, "updated": False,
            "wt_path": stored, "wt_abs": resolve_bus_path(bus_root, stored),
        }

    res = _b._run_immediate(conn, _op)
    if res.get("ok"):
        _b._publish_scope_event(
            conn,
            "worktree.updated" if res.get("updated") else "worktree.provisioned",
            scope_id=sid,
            payload={
                "worktree_id": int(res.get("worktree_id") or 0),
                "step_id": int(step_id or 0),
                "lane_key": lane,
                "branch_name": branch,
                "base_sha": str(base_sha or "")[:64],
                "status": state,
            },
        )
    return res


def worktree_mark_cleaned(
    conn: sqlite3.Connection,
    scope_id: str,
    wt_path: str = "",
    *,
    step_id: int | None = None,
    branch_name: str = "",
    status: str = "cleaned",
    bus_root: str = "",
    wt_id: int = 0,
) -> int:
    """Close out ``worktrees`` rows when a lane worktree is removed (SILENT-02).

    Public ``bus`` facade API (``_bus.PUBLIC_COMPAT_API``): ``wt_path`` is the third positional
    parameter (``worktree_mark_cleaned(conn, scope_id, wt_path)``); ``wt_id`` targets one row, and
    with no selector every still-open row of the scope is closed.
    """
    sid = str(scope_id or "").strip()
    if not sid:
        return 0
    now = _b._now()
    state = str(status or "cleaned").strip()[:32] or "cleaned"
    stored = bus_relative_path(bus_root, wt_path) if wt_path else ""
    clauses = ["scope_id=?"]
    params: list[Any] = [sid]
    if int(wt_id or 0) > 0:
        clauses.append("id=?")
        params.append(int(wt_id))
    if step_id is not None:
        clauses.append("step_id=?")
        params.append(int(step_id))
    if stored:
        clauses.append("wt_path=?")
        params.append(stored)
    if str(branch_name or "").strip():
        clauses.append("branch_name=?")
        params.append(str(branch_name).strip())
    if len(clauses) == 1:
        clauses.append("cleaned_ts IS NULL")
    sql = "UPDATE worktrees SET status=?, cleaned_ts=COALESCE(cleaned_ts, ?) WHERE " + " AND ".join(clauses)

    def _op() -> int:
        return int(conn.execute(sql, (state, now, *params)).rowcount or 0)

    n = int(_b._run_immediate(conn, _op) or 0)
    if n:
        _b._publish_scope_event(
            conn,
            "worktree.cleaned",
            scope_id=sid,
            payload={"rows": n, "status": state, "step_id": int(step_id or 0), "wt_path": stored},
        )
    return n


def worktree_rows(conn: sqlite3.Connection, scope_id: str, *, status: str = "") -> list[dict[str, Any]]:
    """List ``worktrees`` rows for a scope, newest first (empty list on schema drift)."""
    sid = str(scope_id or "").strip()
    if not sid:
        return []
    sql = "SELECT * FROM worktrees WHERE scope_id=?"
    params: list[Any] = [sid]
    if str(status or "").strip():
        sql += " AND status=?"
        params.append(str(status).strip())
    sql += " ORDER BY id DESC"
    try:
        return [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]
    except sqlite3.Error:
        return []


def worktree_list(conn: sqlite3.Connection, scope_id: str, *, status: str = "") -> list[dict[str, Any]]:
    """List ``worktrees`` rows for ``scope_id`` oldest-first (SILENT-02).

    Public ``bus`` facade API (``_bus.PUBLIC_COMPAT_API``): the historical read side of
    :func:`worktree_register` / :func:`worktree_mark_cleaned`, kept for external consumers and
    ordered ``id ASC`` so a lifecycle round trip reads in creation order.
    """
    sid = str(scope_id or "").strip()
    if not sid:
        return []
    sql = "SELECT * FROM worktrees WHERE scope_id=?"
    params: list[Any] = [sid]
    if str(status or "").strip():
        sql += " AND status=?"
        params.append(str(status).strip())
    sql += " ORDER BY id ASC"
    try:
        return [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]
    except sqlite3.Error:
        return []


def worktree_reconcile(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    bus_root: str = "",
    status: str = "missing",
) -> dict[str, Any]:
    """Reconcile ``worktrees`` rows against the filesystem (SILENT-02)."""
    rows = worktree_rows(conn, scope_id)
    vanished: list[int] = []
    restored: list[int] = []
    for row in rows:
        if str(row.get("status") or "") in ("cleaned", "removed"):
            continue
        abs_path = resolve_bus_path(bus_root, str(row.get("wt_path") or ""))
        alive = bool(abs_path) and os.path.isdir(abs_path) and os.path.exists(os.path.join(abs_path, ".git"))
        cur = str(row.get("status") or "")
        if not alive and cur != status:
            vanished.append(int(row.get("id") or 0))
        elif alive and cur in ("missing", "stale"):
            restored.append(int(row.get("id") or 0))
    if vanished or restored:
        def _op() -> int:
            n = 0
            for wid in vanished:
                n += int(conn.execute(
                    "UPDATE worktrees SET status=? WHERE scope_id=? AND id=?", (status, str(scope_id), wid)
                ).rowcount or 0)
            for wid in restored:
                n += int(conn.execute(
                    "UPDATE worktrees SET status='active', cleaned_ts=NULL WHERE scope_id=? AND id=?",
                    (str(scope_id), wid),
                ).rowcount or 0)
            return n

        _b._run_immediate(conn, _op)
    return {"ok": True, "scope_id": str(scope_id), "checked": len(rows), "vanished": vanished, "restored": restored}


def rebase_drifted_worktrees(
    conn: sqlite3.Connection,
    scope_id: str,
    *,
    bus_root: str = "",
    base_ref: str = "",
    only_clean: bool = True,
    limit: int = 8,
) -> dict[str, Any]:
    """Rebase clean warm worktrees onto a moved base (LIFE2-03 / LIFE2-08).

    On resume/reopen: a clean worktree whose branch does not contain *base_ref* is rebased at once;
    a dirty worktree is reported and left alone; a conflict aborts the rebase and is reported.
    Never raises.
    """
    sid = str(scope_id or "").strip()
    out: dict[str, Any] = {
        "ok": True, "scope_id": sid, "checked": 0, "rebased": [], "dirty": [], "conflicts": [], "errors": [],
    }
    if not sid:
        return out
    ref = str(base_ref or "").strip()
    rows = [r for r in worktree_rows(conn, sid) if str(r.get("status") or "active") in ("active", "stale", "missing")]
    for row in rows[: max(1, int(limit))]:
        abs_path = resolve_bus_path(bus_root, str(row.get("wt_path") or ""))
        if not abs_path or not os.path.isdir(abs_path):
            continue
        out["checked"] += 1
        target = ref
        if not target:
            base_sha = str(row.get("base_sha") or "").strip()
            target = base_sha if _is_hex40(base_sha) else ""
        if not target:
            continue
        code_status, status_txt = _git_out(abs_path, "status", "--porcelain")
        if code_status != 0:
            out["errors"].append({"worktree_id": row.get("id"), "error": "status_failed"})
            continue
        if status_txt.strip() and only_clean:
            out["dirty"].append({"worktree_id": row.get("id"), "branch": row.get("branch_name")})
            continue
        code_anc, _ = _git_out(abs_path, "merge-base", "--is-ancestor", target, "HEAD")
        if code_anc == 0:
            continue  # already contains the base commit
        code_rb, msg = _git_out(abs_path, "rebase", target, timeout=20.0)
        if code_rb != 0:
            _git_out(abs_path, "rebase", "--abort")
            out["conflicts"].append(
                {"worktree_id": row.get("id"), "branch": row.get("branch_name"), "detail": msg[-300:]}
            )
            continue
        out["rebased"].append(
            {"worktree_id": row.get("id"), "branch": row.get("branch_name"), "onto": target[:12]}
        )
    if out["rebased"] or out["conflicts"]:
        _b._publish_scope_event(
            conn,
            "worktree.rebased",
            scope_id=sid,
            payload={
                "rebased": len(out["rebased"]),
                "dirty_skipped": len(out["dirty"]),
                "conflicts": len(out["conflicts"]),
            },
        )
    if out["conflicts"]:
        # OBS-09: a resume/reopen conflict is exactly the kind of repeated friction the board's
        # perf row is for, so it is counted where it happens.
        record_scope_metric(conn, sid, "worktree_conflicts", inc=float(len(out["conflicts"])))
    return out


#: OBS-09 metrics recorded per scope (stored in ``runtime_kv`` under ``scope_metrics``).
SCOPE_METRIC_KEYS: tuple[str, ...] = (
    "time_to_first_edit_ms",
    "gate_blocks",
    "submit_rejections",
    "worktree_conflicts",
    "steers_delivered",
    "wasted_turn_ratio",
    # OBS-09: a PASS allowed to stand in for exit=0 evidence (independent judge verdict) is
    # counted by ``_bus.verification.step_qa_gate``; it lives in this tuple so the row is
    # readable from the Board/HUD like every other metric.
    "evidence_substituted_by_verdict",
)


def record_scope_metric(
    conn: sqlite3.Connection,
    scope_id: str,
    key: str,
    *,
    inc: float = 1.0,
    value: float | None = None,
) -> dict[str, Any]:
    """Accumulate one OBS-09 metric for a scope (atomic read-modify-write in ``runtime_kv``)."""
    sid = str(scope_id or "").strip()
    name = str(key or "").strip()
    if not sid or name not in SCOPE_METRIC_KEYS:
        return {"ok": False, "error": "unknown_metric", "key": name}

    def _op() -> dict[str, Any]:
        cur = _b.runtime_kv_get(conn, sid, "scope_metrics", default={}) or {}
        if not isinstance(cur, dict):
            cur = {}
        if value is not None:
            cur[name] = round(float(value), 3)
        else:
            cur[name] = round(float(cur.get(name) or 0.0) + float(inc), 3)
        cur["updated_ts"] = _b._now()
        _b.runtime_kv_set(conn, sid, "scope_metrics", cur)
        return {"ok": True, "key": name, "value": cur[name], "metrics": dict(cur)}

    try:
        return _b._run_immediate(conn, _op)
    except Exception as exc:  # never raise out of a metrics counter
        return {"ok": False, "error": f"metrics_write_failed: {type(exc).__name__}"}


def scope_metrics(conn: sqlite3.Connection, scope_id: str, *, derive: bool = True) -> dict[str, Any]:
    """OBS-09 metric bundle for one scope: recorded counters merged with derived truth.

    Recorded counters are bumped by call sites that own the event (gate blocks, rejected submits,
    worktree conflicts, delivered steers). With ``derive=True`` everything not recorded is derived
    from the room's own messages/events — callers on a hot read path (the Board projection's slice
    builders) pass ``derive=False`` and read only the recorded row, so a rebuild never scans tables
    outside its own slice.
    """
    sid = str(scope_id or "").strip()
    out: dict[str, Any] = {k: 0 for k in SCOPE_METRIC_KEYS}
    out["source"] = "derived"
    out["forensics"] = {}
    if not sid:
        return out
    try:
        stored = _b.runtime_kv_get(conn, sid, "scope_metrics", default={}) or {}
    except Exception:
        stored = {}
    recorded = False
    if isinstance(stored, dict):
        for k in SCOPE_METRIC_KEYS:
            if stored.get(k) is not None:
                try:
                    out[k] = round(float(stored[k]), 3)
                    recorded = True
                except (TypeError, ValueError):
                    pass
        # Wave 29.0: per-seat FinOps forensics ride inside the same scope_metrics KV blob.
        if isinstance(stored.get("forensics"), dict):
            out["forensics"] = dict(stored["forensics"])

    def _count(sql: str, params: tuple[Any, ...]) -> int:
        try:
            row = conn.execute(sql, params).fetchone()
            return int(row[0] or 0) if row is not None else 0
        except sqlite3.Error:
            return 0

    if not derive:
        out["source"] = "recorded" if recorded else "none"
        return out

    if not out.get("steers_delivered"):
        out["steers_delivered"] = _count(
            "SELECT COUNT(*) FROM messages WHERE scope_id=? AND (kind='steer' OR channel='steer')", (sid,)
        )
    if not out.get("submit_rejections"):
        out["submit_rejections"] = _count(
            "SELECT COUNT(*) FROM events WHERE scope_id=? AND event_type IN"
            " ('submit.rejected','hive_submit.rejected','step.rejected')",
            (sid,),
        )
    if not out.get("gate_blocks"):
        out["gate_blocks"] = _count(
            "SELECT COUNT(*) FROM events WHERE scope_id=? AND event_type IN"
            " ('gate.blocked','verify.blocked','step.gate_blocked')",
            (sid,),
        )
    if not out.get("worktree_conflicts"):
        out["worktree_conflicts"] = _count(
            "SELECT COUNT(*) FROM events WHERE scope_id=? AND event_type IN"
            " ('worktree.conflict','repo_collision','worktree.collision')",
            (sid,),
        )
    if not out.get("time_to_first_edit_ms"):
        scope = _b.scope_get(conn, sid) or {}
        try:
            created = float(scope.get("created_ts") or 0.0)
        except (TypeError, ValueError):
            created = 0.0
        first_ts = 0.0
        try:
            row = conn.execute(
                "SELECT MIN(ts) FROM events WHERE scope_id=? AND event_type IN"
                " ('tool.patch','edit.applied','file.changed','artifact.created','step.edit')",
                (sid,),
            ).fetchone()
            first_ts = float(row[0] or 0.0) if row is not None else 0.0
        except (sqlite3.Error, TypeError, ValueError):
            first_ts = 0.0
        if created and first_ts and first_ts >= created:
            out["time_to_first_edit_ms"] = int(round((first_ts - created) * 1000.0))
    if not out.get("wasted_turn_ratio"):
        total = _count("SELECT COUNT(*) FROM events WHERE scope_id=? AND event_type LIKE 'tool.%'", (sid,))
        failed = _count(
            "SELECT COUNT(*) FROM events WHERE scope_id=? AND event_type LIKE 'tool.%'"
            " AND (event_type LIKE '%.failed' OR event_type LIKE '%.error' OR payload_json LIKE '%\"error\":%')",
            (sid,),
        )
        out["wasted_turn_ratio"] = round((failed / total), 3) if total else 0.0
    out["source"] = "recorded+derived" if recorded else "derived"
    return out


_TRANSIENT_INTERRUPT_REASONS = frozenset({
    "interrupted_during_api_call",
    "api_error",
    "timeout",
    "timed_out",
    "rate_limit",
    "connection_error",
    "stream_drop",
    "network_error",
    "overloaded",
})
_ORCH_ROLE_PROFILES = frozenset({"coordinator", "lead"})


_NON_USER_PAUSE_ACTORS = frozenset({"system", "watchdog", "provider", "budget"})


def is_transient_interrupt_reason(reason: Any) -> bool:
    """Canonical classifier shared across bus, tools, hooks, and board (v0.33.1)."""
    low = str(reason or "").strip().lower()
    if not low:
        return False
    return low in _TRANSIENT_INTERRUPT_REASONS or low.startswith("interrupted_during_")


def is_user_owned_pause(scope_or_lp: Any) -> bool:
    """Canonical SSOT: True ONLY when a pause/stop is genuinely owned by the user (EL-22).

    Accepts either a scope row dict (with ``loop_spec_json``) or a parsed ``loop_spec`` dict.
    System/watchdog/provider/budget pauses and transient API interrupts ALWAYS return ``False``
    so Watchdog and wake paths never silently mute recoverable system pauses.
    """
    if not isinstance(scope_or_lp, dict):
        return False
    spec = (
        _b._parse_meta(scope_or_lp.get("loop_spec_json"))
        if "loop_spec_json" in scope_or_lp
        else scope_or_lp
    )
    if not isinstance(spec, dict):
        return False
    user_stopped = bool(spec.get("user_stopped"))
    suspended = bool(spec.get("suspended"))
    if not user_stopped and not suspended:
        return False
    reason = str(spec.get("suspend_reason") or spec.get("user_stopped_reason") or "").strip()
    if is_transient_interrupt_reason(reason):
        return False
    if "workspace_missing" in reason.lower():
        return False
    actor = str(spec.get("suspended_by") or "").strip().lower()
    if actor in _NON_USER_PAUSE_ACTORS:
        return False
    return True


def compute_scope_stop_summary(conn: sqlite3.Connection, scope_id: str, *, now: float | None = None) -> dict[str, Any]:
    """Canonical stop/pause summary shared by watchdog, hive_scope(status|inspect), /state & UI (EL-22).

    Returns exact keys:
    ``{kind, reason_code, reason, actor, since_ts, age_s, primary_unlocked, triggered_by_rule,
       primary_notified, user_owned, stopped_steps, resume_hint, last_progress_ts, idle_seconds}``.
    """
    now_ts = float(now) if now is not None else float(_b._now())
    sid = str(scope_id or "").strip()
    empty: dict[str, Any] = {
        "kind": "running",
        "reason_code": "",
        "reason": "",
        "actor": "",
        "since_ts": 0.0,
        "age_s": 0.0,
        "primary_unlocked": False,
        "triggered_by_rule": "",
        "primary_notified": True,
        "user_owned": False,
        "stopped_steps": [],
        "resume_hint": "",
        "last_progress_ts": 0.0,
        "idle_seconds": 0.0,
    }
    if not sid or conn is None:
        return empty
    scope = _b.scope_get(conn, sid)
    if not isinstance(scope, dict):
        return empty

    spec = _b._parse_meta(scope.get("loop_spec_json"))
    wd_state = _b._parse_meta(scope.get("watchdog_state_json")) if "watchdog_state_json" in scope else {}
    bud = _b._parse_meta(scope.get("budget_json")) if "budget_json" in scope else {}
    ps = wd_state.get("pause_state") if isinstance(wd_state.get("pause_state"), dict) else {}

    # Compute last_progress_ts across steps/artifacts/messages/roster.
    last_ts = float(scope.get("created_ts") or 0.0)
    for sql in (
        "SELECT COALESCE(MAX(ts), 0.0) FROM messages WHERE scope_id=?",
        "SELECT COALESCE(MAX(MAX(COALESCE(last_seen_ts, 0.0), COALESCE(last_turn_end_ts, 0.0), COALESCE(stopped_ts, 0.0), COALESCE(started_ts, 0.0))), 0.0) FROM roster WHERE scope_id=?",
        "SELECT COALESCE(MAX(MAX(COALESCE(started_ts, 0.0), COALESCE(ended_ts, 0.0))), 0.0) FROM steps WHERE scope_id=?",
        "SELECT COALESCE(MAX(created_ts), 0.0) FROM artifacts WHERE scope_id=?",
    ):
        try:
            r = conn.execute(sql, (sid,)).fetchone()
            if r and r[0] is not None:
                last_ts = max(last_ts, float(r[0]))
        except sqlite3.Error:
            pass
    idle_s = round(max(0.0, now_ts - last_ts), 1) if last_ts > 0 else 0.0

    sc_state = str(scope.get("state") or "open").strip().lower()
    closed_by = str(scope.get("closed_by") or "").strip().lower()
    sc_cancelled = sc_state in ("cancelled", "canceled") or closed_by in _b.CANCELLED_CLOSED_BY

    # Collect non-superseded stopped/failed/blocked/frozen steps with human-readable reasons.
    stopped_steps: list[dict[str, Any]] = []
    try:
        step_rows = _b.step_list(conn, sid)
    except Exception:
        step_rows = []
    for st in step_rows:
        st_status = str(st.get("status") or "").strip().lower()
        st_role = str(st.get("role_profile") or "").strip().lower()
        pkt = _b._parse_meta(st.get("work_packet_json"))
        esc = _b._parse_meta(st.get("escalation_json"))
        if pkt.get("superseded_by") or pkt.get("superseded_by_step_id"):
            continue
        if pkt.get("auto_placeholder") and (
            st_status in ("skipped", "cancelled", "canceled") or not str(st.get("child_session") or "").strip()
        ):
            continue
        if not sc_cancelled and st_role in _ORCH_ROLE_PROFILES and st_status in ("skipped", "cancelled", "canceled"):
            continue
        is_frozen_wait = st_status == "waiting" and bool(esc.get("frozen"))
        if st_status not in ("failed", "blocked", "paused") and not is_frozen_wait and not (st_status == "skipped" and pkt.get("cancelled")):
            continue
        s_reason = str(
            pkt.get("stop_reason")
            or pkt.get("exit_reason")
            or pkt.get("blocked_reason")
            or pkt.get("last_failure")
            or pkt.get("last_error")
            or pkt.get("cancel_reason")
            or pkt.get("pause_reason")
            or esc.get("reason")
            or esc.get("summary")
            or esc.get("message")
            or esc.get("detail")
            or esc.get("question")
            or ""
        ).strip()
        s_reason = " ".join(s_reason.split())[:200]
        if not s_reason:
            s_reason = "frozen awaiting retry/review" if is_frozen_wait else st_status
        stopped_steps.append({
            "step_id": int(st.get("step_id") or 0),
            "name": str(st.get("name") or st.get("lane_key") or f"step-{st.get('step_id')}"),
            "role": str(st.get("role_profile") or ""),
            "status": "frozen" if is_frozen_wait else st_status,
            "reason": s_reason,
        })

    suspended = bool(spec.get("suspended"))
    user_stopped = bool(spec.get("user_stopped"))
    budget_frozen = str(bud.get("status") or "").strip().lower() == "freeze_100" or bool(bud.get("frozen"))
    prov_pause = wd_state.get("provider_pause") if isinstance(wd_state.get("provider_pause"), dict) else {}
    wd_muted = bool(wd_state.get("muted")) or int(scope.get("watchdog_muted") or 0) == 1

    kind = "running"
    reason_code = ""
    reason = ""
    actor = ""
    since_ts = 0.0
    triggered_by_rule = str(ps.get("triggered_by_rule") or "")
    primary_notified = bool(ps.get("primary_notified", True))
    user_owned = False
    resume_hint = ""

    if sc_state in ("cancelled", "canceled") or closed_by in _b.CANCELLED_CLOSED_BY:
        kind = "cancelled"
        reason_code = "cancelled"
        reason = str(spec.get("user_stopped_reason") or scope.get("summary") or "Swarm cancelled")[:300]
        actor = str(closed_by or "user")
        since_ts = float(scope.get("closed_ts") or spec.get("suspended_ts") or 0.0)
        user_owned = True
    elif sc_state == "closed":
        kind = "closed"
        reason_code = "closed"
        reason = str(scope.get("summary") or closed_by or "Swarm closed")[:300]
        actor = str(closed_by or "scope_closed")
        since_ts = float(scope.get("closed_ts") or 0.0)
    elif budget_frozen:
        kind = "paused_budget"
        reason_code = "budget_freeze"
        reason = str(bud.get("freeze_reason") or "Scope budget limit reached (100%)")[:300]
        actor = "budget"
        since_ts = float(bud.get("updated_ts") or ps.get("paused_ts") or 0.0)
        resume_hint = f"hive_scope(action='unfreeze', scope_id='{sid}', clear_limits=true)"
    elif prov_pause:
        kind = "paused_provider"
        reason_code = "provider_outage"
        reason = str(prov_pause.get("reason") or prov_pause.get("kind") or "Provider outage")[:300]
        actor = "provider"
        since_ts = float(prov_pause.get("ts") or 0.0)
        resume_hint = f"hive_scope(action='resume', scope_id='{sid}')"
    elif (
        ps.get("state")
        and str(ps.get("state")) != "running"
        and not (str(ps.get("state")) == "paused_stalled" and not stopped_steps and not wd_muted and not suspended)
    ):
        kind = str(ps.get("state"))
        reason_code = str(ps.get("reason_code") or "stalled")
        reason = str(ps.get("summary") or "")[:300]
        actor = str(ps.get("actor") or "watchdog")
        since_ts = float(ps.get("paused_ts") or 0.0)
        user_owned = bool(ps.get("user_owned"))
        resume_hint = f"hive_scope(action='inspect', scope_id='{sid}')"
    elif suspended or user_stopped:
        susp_by = str(spec.get("suspended_by") or "").strip()
        susp_reason = str(spec.get("suspend_reason") or spec.get("user_stopped_reason") or "").strip()
        if is_transient_interrupt_reason(susp_reason):
            kind = "paused_provider"
            reason_code = "transient_interrupt"
            actor = "system"
            user_owned = False
        elif "workspace_missing" in susp_reason.lower():
            kind = "paused_workspace_missing"
            reason_code = "workspace_missing"
            actor = susp_by or "watchdog"
            user_owned = False
        elif susp_by in ("watchdog", "system"):
            kind = "paused_stalled"
            reason_code = "watchdog_pause" if susp_by == "watchdog" else "system_pause"
            actor = susp_by
            user_owned = False
        else:
            kind = "paused_user"
            reason_code = "user_pause" if suspended else "user_stop"
            actor = susp_by or "user"
            user_owned = True
        reason = susp_reason[:300] if susp_reason else ("Paused by user" if user_owned else "Swarm paused")
        since_ts = float(spec.get("suspended_ts") or spec.get("user_stopped_ts") or 0.0)
        resume_hint = f"hive_scope(action='resume', scope_id='{sid}')"
    elif wd_muted:
        kind = "paused_stalled"
        reason_code = "nudge_exhausted"
        actor = "watchdog"
        user_owned = False
        since_ts = float(ps.get("paused_ts") or last_ts or 0.0)
        primary_notified = bool(ps.get("primary_notified", False))
        if stopped_steps:
            top = ", ".join(f"@{s['name']} ({s['status']}: {s['reason'][:60]})" for s in stopped_steps[:3])
            more = f" +{len(stopped_steps) - 3} more" if len(stopped_steps) > 3 else ""
            reason = f"{len(stopped_steps)} stopped step(s): {top}{more}"[:300]
        else:
            reason = "Team stopped making progress; watchdog paused waiting for guidance."
        resume_hint = f"hive_scope(action='inspect', scope_id='{sid}')"

    if kind.startswith("paused") and not reason and stopped_steps:
        top = ", ".join(f"@{s['name']} ({s['status']})" for s in stopped_steps[:3])
        reason = f"{len(stopped_steps)} stopped step(s): {top}"[:300]

    age_s = round(max(0.0, now_ts - since_ts), 1) if (since_ts > 0 and kind != "running") else 0.0
    primary_unlocked = bool(
        kind in ("paused_user", "paused_budget", "paused_stalled", "paused_provider", "paused_workspace_missing", "cancelled", "closed")
        or spec.get("primary_unlocked")
    )
    return {
        "kind": kind,
        "reason_code": reason_code,
        "reason": reason,
        "actor": actor,
        "since_ts": since_ts,
        "age_s": age_s,
        "primary_unlocked": primary_unlocked,
        "triggered_by_rule": triggered_by_rule,
        "primary_notified": primary_notified,
        "user_owned": user_owned,
        "stopped_steps": stopped_steps,
        "resume_hint": resume_hint,
        "last_progress_ts": last_ts,
        "idle_seconds": idle_s,
    }

