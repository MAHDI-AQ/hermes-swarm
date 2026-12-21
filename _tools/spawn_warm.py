"""Swarm tools submodule: spawn_warm."""
from __future__ import annotations

import contextlib, json, os, subprocess, time
from typing import Any

from ._ref import tools_ref as _t

def _batch_primary_gate(args: dict[str, Any], session_id: str, profiles: list[Any]) -> tuple[str, str]:
    """Validate batch caller authority BEFORE opening/spawning. Returns (err_msg, error_code)."""
    all_coord = all(_t._driver.is_coordinator_role(p.name) for p in profiles)
    has_parent_arg = bool(_t._text(args.get("parent_scope_id"), "parent_scope_id").strip())
    with _t._open_tool_ctx(args, session_id, create_for_owner=False, require_scope=False, allow_missing_conn=True) as tctx:
        if tctx.error:
            if all_coord:
                return "", ""
            return (
                "Unable to verify coordinator authority for specialist spawn; ensure @coordinator is active.",
                "coordinator_required",
            )
        conn = tctx.conn
        try:
            if conn is None:
                if all_coord or has_parent_arg:
                    return "", ""
                return _t._COORDINATOR_FIRST_MSG, "coordinator_required"
            sid = _t._resolve_scope_id(conn, args, session_id, prefer_owned=True)
            if not sid:
                if all_coord or has_parent_arg:
                    return "", ""
                return _t._COORDINATOR_FIRST_MSG, "coordinator_required"
            sc = _t._bus.scope_get(conn, sid) or {}
            root_id = str(sc.get("root_swarm_id") or sid)
            root_sc = _t._bus.scope_get(conn, root_id) if root_id != sid else sc
            root_owner = str((root_sc or sc).get("owner_session") or "")
            scope_owner = str(sc.get("owner_session") or "")
            canon = _t._canonical_session(conn, sid, session_id) if session_id else ""
            if not canon:
                return (
                    "Caller session_id is required to spawn teammates.",
                    "unauthorized",
                )
            if canon not in {root_owner, scope_owner}:
                caller_m = _t._bus.member_row(conn, sid, canon) or _t._bus.roster_find_in_tree(conn, root_id, canon)
                if caller_m is None:
                    return (
                        "Caller is not authorized to spawn teammates in this scope.",
                        "unauthorized",
                    )
                c_role = str(caller_m.get("role_profile") or "").strip().lower()
                if not _t._driver.is_coordinator_role(c_role):
                    return (
                        f"Only @coordinator or @lead may spawn teammates (your role is {c_role or 'worker'!r}). "
                        "Post spawn requests to @coordinator via hive_post.",
                        "unauthorized",
                    )
            if all_coord or has_parent_arg or sc.get("parent_scope_id"):
                return "", ""
            if not (canon and root_owner and canon == root_owner):
                return "", ""
            coord_row = _t._latest_scope_coordinator(conn, sid, exclude_session=root_owner)
            if coord_row is None:
                return _t._COORDINATOR_FIRST_MSG, "coordinator_required"
            cname = str(coord_row["role_name"] or "coordinator")
            return (
                f"@{cname} is leading this swarm. Primary stays Vision-Only — route tasks to @{cname} "
                f"via hive_post(to='@{cname}', message=...) instead of batch-spawning specialists.",
                "coordinator_required",
            )
        except Exception as exc:
            if all_coord:
                return "", ""
            _t.logger.debug("_batch_primary_gate failed closed: %s", exc)
            return (
                "Unable to verify coordinator authority for specialist spawn; ensure @coordinator is active.",
                "coordinator_required",
            )

def _order_batch_by_deps(
    entries: list[tuple[int, dict[str, Any], Any]],
) -> tuple[list[tuple[int, dict[str, Any], Any]], list[str]]:
    """Topologically order in-batch depends_on; return (ordered_entries, cycle_names)."""
    by_name: dict[str, int] = {}
    for pos, (_, item, _) in enumerate(entries):
        nm = str(item.get("name") or "").strip().lstrip("@").lower()
        if nm and nm not in by_name:
            by_name[nm] = pos
    deps: dict[int, set[int]] = {}
    for pos, (_, item, _) in enumerate(entries):
        raw = item.get("depends_on")
        refs = raw if isinstance(raw, (list, tuple)) else ([x.strip() for x in str(raw).split(",")] if raw else [])
        deps[pos] = {
            by_name[str(r).strip().lstrip("@").lower()]
            for r in refs
            if str(r).strip().lstrip("@").lower() in by_name
        }
    ordered: list[int] = []
    placed: set[int] = set()
    while len(ordered) < len(entries):
        progressed = False
        for pos in range(len(entries)):
            if pos not in placed and deps[pos] <= placed:
                ordered.append(pos)
                placed.add(pos)
                progressed = True
        if not progressed:
            cycle_names = [
                str(entries[p][1].get("name") or entries[p][2].name)
                for p in range(len(entries))
                if p not in placed
            ]
            return [], cycle_names
    return [entries[p] for p in ordered], []

def _launch_warm_reassignment(
    conn: Any,
    *,
    scope_id: str,
    root_id: str,
    lane_name: str,
    profile: Any,
    objective: str,
    spawn_allowed_paths: list[str],
    eff: Any,
    scratch_dir: str,
    lp_proj: str,
    lp_cwd: str,
    acceptance_cmd: str,
    model_tier: str,
    ephemeral: bool,
    read_only: bool | None,
    workstream: str,
    review_paths: list[str],
    depends_on: list[int],
    caller_session: str,
    ctx: Any,
    auto_opened_scope: bool = False,
    revived: bool = False,
    isolation_mode: str = "",
) -> str:
    """Create a fresh follow-up step for a warm done/dormant teammate and wake her session."""
    reassign_fn = getattr(_t._bus, "step_reassign_warm", None)
    if not callable(reassign_fn):
        return _t._fail("warm reassignment unavailable")
    ws_root = lp_proj or lp_cwd or _t._scope_project_root(conn, scope_id)
    r_res = reassign_fn(
        conn,
        scope_id,
        lane_name,
        objective,
        paths=spawn_allowed_paths or None,
        workstream=workstream,
        depends_on=depends_on,
        created_by=caller_session,
        role_profile=profile.name,
        requires_verdict=False,
        git_base_sha=_t._git_tree_sha(ws_root),
    )
    if not (isinstance(r_res, dict) and r_res.get("ok")):
        return _t._fail(str((r_res or {}).get("error") or f"could not reassign @{lane_name}"))
    new_step_id = int(r_res["step_id"])
    cs = str(r_res["child_session"])

    # Preserve live (worktree_path, branch_name, base_sha) from member/prior step or re-provision if deleted on disk
    roster_meta = r_res.get("roster") if isinstance(r_res.get("roster"), dict) else (_t._bus.member_row(conn, scope_id, cs) or {})
    prev_step = conn.execute(
        "SELECT work_packet_json FROM steps WHERE scope_id = ? AND step_id != ? "
        "AND (child_session = ? OR LOWER(COALESCE(lane_key, '')) = LOWER(?)) "
        "ORDER BY step_id DESC LIMIT 1",
        (scope_id, new_step_id, cs, lane_name),
    ).fetchone()
    prev_pkt = _t._driver._json_loads(prev_step["work_packet_json"], {}) if prev_step is not None else {}
    if not isinstance(prev_pkt, dict):
        prev_pkt = {}
    wt_path = str((roster_meta or {}).get("worktree_path") or prev_pkt.get("worktree_path") or "").strip()
    wt_branch = str(prev_pkt.get("branch_name") or "").strip()
    wt_base_sha = str(prev_pkt.get("base_sha") or "").strip()
    wt_alive = bool(wt_path and os.path.isdir(wt_path))
    if wt_alive and not wt_branch:
        with contextlib.suppress(Exception):
            _br_kw: dict[str, Any] = {
                "capture_output": True,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "timeout": 3.0,
                "env": _t._clean_git_env(),
            }
            if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
                _br_kw["creationflags"] = subprocess.CREATE_NO_WINDOW
            br_proc = subprocess.run(
                ["git", "-C", wt_path, "rev-parse", "--abbrev-ref", "HEAD"],
                **_br_kw,
            )
            if br_proc.returncode == 0 and br_proc.stdout.strip() and br_proc.stdout.strip() != "HEAD":
                wt_branch = br_proc.stdout.strip()
    if (not wt_alive) and eff.can_write and not _t._driver.is_coordinator_role(profile.name):
        iso_eff = str(isolation_mode or "").strip().lower()
        if not iso_eff and profile.name in ("ops", "devops", "verifier", "auditor"):
            iso_eff = "shared_claims"
        if not iso_eff:
            iso_eff = _t._read_isolation_mode()
        reprovisioned = False
        if iso_eff in ("worktree", "auto") and ws_root and hasattr(_t._driver, "provision_worker_worktree"):
            with contextlib.suppress(Exception):
                # SILENT-06: re-provisioning a deleted lane tree starts from the base that lane
                # recorded (fork/resume/retry), not from today's HEAD.
                base_fn = getattr(_t._driver, "worktree_base_sha", None)
                warm_base = ""
                if callable(base_fn):
                    with contextlib.suppress(Exception):
                        warm_base = str(base_fn(ws_root, wt_base_sha, prev_pkt.get("base_sha")) or "")
                warm_kw: dict[str, Any] = {"conn": conn}
                if warm_base:
                    warm_kw["base_sha"] = warm_base
                cand_wt = _t._driver.provision_worker_worktree(
                    ws_root, _t._bus_root_for_conn(conn), scope_id, lane_name, **warm_kw
                )
                if isinstance(cand_wt, dict) and cand_wt.get("mode") == "worktree" and cand_wt.get("worktree_path"):
                    wt_path = str(cand_wt["worktree_path"]).strip()
                    wt_branch = str(cand_wt.get("branch_name") or "").strip()
                    wt_base_sha = str(cand_wt.get("base_sha") or "").strip()
                    reprovisioned = True
        if not reprovisioned:
            wt_path = ""
            wt_branch = ""
            wt_base_sha = ""
    if wt_path:
        with contextlib.suppress(Exception):
            _t._driver._db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE roster SET worktree_path = ? WHERE scope_id = ? AND child_session = ?",
                    (wt_path, scope_id, cs),
                ),
            )
    elif (roster_meta or {}).get("worktree_path"):
        with contextlib.suppress(Exception):
            _t._driver._db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE roster SET worktree_path = '' WHERE scope_id = ? AND child_session = ?",
                    (scope_id, cs),
                ),
            )

    pkt_extra: dict[str, Any] = {
        "model_tier": model_tier,
        "ephemeral": ephemeral,
        "scratch_dir": scratch_dir,
        "lane_key": lane_name,
    }
    if lp_proj:
        pkt_extra["project_root"] = lp_proj
    if lp_cwd:
        pkt_extra["cwd"] = lp_cwd
    if read_only is not None:
        pkt_extra["read_only"] = read_only
    if review_paths:
        pkt_extra["review_paths"] = review_paths
    if acceptance_cmd:
        pkt_extra["acceptance_cmd"] = acceptance_cmd
    if wt_path:
        pkt_extra["worktree_path"] = wt_path
        if wt_branch:
            pkt_extra["branch_name"] = wt_branch
        if wt_base_sha:
            pkt_extra["base_sha"] = wt_base_sha
    with contextlib.suppress(Exception):
        _t._driver._update_step_packet(conn, scope_id, new_step_id, pkt_extra)
    if acceptance_cmd:
        with contextlib.suppress(Exception):
            _t._driver._db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE steps SET evidence_cmd = ? WHERE scope_id = ? AND step_id = ?",
                    (acceptance_cmd, scope_id, new_step_id),
                ),
            )
    if eff.can_write and not _t._driver.is_coordinator_role(profile.name) and spawn_allowed_paths:
        _auto_transfer_caller_claims(
            conn,
            scope_id,
            [caller_session, f"step:{new_step_id}"],
            cs,
            spawn_allowed_paths,
            scratch_dir=scratch_dir,
            project_root=ws_root,
        )
        with contextlib.suppress(Exception):
            _t._driver._prebind_member_claims(conn, scope_id, cs, spawn_allowed_paths)
    unmet = [
        d
        for d in depends_on
        if str((_t._driver._step_fetch(conn, scope_id, d) or {}).get("status") or "").lower() not in ("done", "skipped")
    ]
    if unmet:
        with contextlib.suppress(Exception):
            _t._driver._db_write(
                conn,
                lambda: (
                    conn.execute(
                        "UPDATE steps SET status = 'pending', started_ts = NULL WHERE scope_id = ? AND step_id = ?",
                        (scope_id, new_step_id),
                    ),
                    conn.execute(
                        "UPDATE roster SET state = 'waiting' WHERE scope_id = ? AND child_session = ? AND state != 'retired'",
                        (scope_id, cs),
                    ),
                ),
            )
        _t._driver.signal_board_event()
        out_q: dict[str, Any] = {
            "ok": True,
            "scope_id": scope_id,
            "step_id": new_step_id,
            "name": lane_name,
            "role": profile.name,
            "status": "queued",
            "queued": True,
            "launched": False,
            "reused": True,
            "warm_reassigned": True,
            "attempt": int(r_res.get("attempt") or 1),
            "wave_num": int(r_res.get("wave_num") or 1),
            "waiting_on": unmet,
            "next": "End your turn cleanly; this warm teammate will wake automatically once dependencies finish.",
        }
        if auto_opened_scope:
            out_q["auto_opened_scope"] = True
            out_q["orchestration_guidance"] = _t._DYNAMIC_ORCHESTRATION_GUIDANCE
        if revived:
            out_q["revived"] = True
        if wt_path:
            out_q["worktree_path"] = wt_path
            if wt_branch:
                out_q["branch_name"] = wt_branch
        return json.dumps(out_q)

    sub_id = str((r_res.get("roster") or {}).get("subagent_id") or "")
    is_live, _ = _t._driver._is_live_in_runtime(scope_id, cs, sub_id)
    if not is_live and not _t._driver._is_runner_exiting(scope_id, cs):
        with contextlib.suppress(Exception):
            _t._driver._db_write(
                conn,
                lambda: conn.execute(
                    "UPDATE roster SET state = 'waiting' WHERE scope_id = ? AND child_session = ? AND state = 'active'",
                    (scope_id, cs),
                ),
            )
    scope_note = (
        f"Editable paths: {', '.join(str(p) for p in spawn_allowed_paths[:16])}"
        if (eff.can_write and spawn_allowed_paths)
        else ("Write permissions: read-only (do not modify files)" if not eff.can_write else "Editable paths: workspace defaults")
    )
    ws_note = f" | workstream: {workstream}" if workstream else ""
    wake_prompt = (
        f"Follow-up task #{new_step_id} (@{lane_name}, {profile.name}{ws_note}):\n"
        f"{objective}\n"
        f"{scope_note}"
        + (f"\nScratch directory: {scratch_dir}" if scratch_dir else "")
        + (f"\nChecks: {acceptance_cmd}" if acceptance_cmd else "")
    )
    wres = _t._driver.wake_teammate(
        root_id,
        scope_id,
        cs,
        wake_prompt,
        ctx=ctx,
        conn=conn,
        by_session=caller_session,
        reason="reassigned",
        step_id=new_step_id,
        bypass_breaker=True,
    )
    _t._driver.signal_board_event()
    out: dict[str, Any] = {
        "ok": bool(wres.get("ok", True)),
        "scope_id": scope_id,
        "step_id": new_step_id,
        "name": lane_name,
        "role": profile.name,
        "status": "reused",
        "launched": bool(wres.get("woke") or wres.get("steered") or wres.get("queued")),
        "reused": True,
        "warm_reassigned": True,
        "attempt": int(r_res.get("attempt") or 1),
        "wave_num": int(r_res.get("wave_num") or 1),
        "next": "End your turn cleanly to let teammates work; you will wake when updates arrive.",
    }
    if auto_opened_scope:
        out["auto_opened_scope"] = True
        out["orchestration_guidance"] = _t._DYNAMIC_ORCHESTRATION_GUIDANCE
    if revived:
        out["revived"] = True
    if wt_path:
        out["worktree_path"] = wt_path
        if wt_branch:
            out["branch_name"] = wt_branch
    return json.dumps(out)

def _auto_transfer_caller_claims(
    conn: Any,
    scope_id: str,
    from_sessions: list[str],
    to_holder: str,
    target_paths: list[str],
    *,
    scratch_dir: str = "",
    project_root: str = "",
) -> list[str]:
    """Transfer matching active claims held by spawning coordinator/owner to the spawned worker/step."""
    if not (conn is not None and scope_id and to_holder and target_paths):
        return []
    transfer_fn = getattr(_t._bus, "claim_transfer", None)
    if not callable(transfer_fn):
        return []
    scratch_norm = _t._normalize_task_path(scratch_dir, project_root).lower() if scratch_dir else ""
    req_norms = [
        _t._normalize_task_path(p, project_root)
        for p in target_paths
        if p and (not scratch_norm or _t._normalize_task_path(p, project_root).lower() != scratch_norm)
    ]
    req_norms = [r for r in req_norms if r]
    if not req_norms:
        return []
    now = time.time()
    transferred_all: list[str] = []
    seen_from: set[str] = set()
    for fs in from_sessions:
        fs_clean = str(fs or "").strip()
        if not fs_clean or fs_clean == to_holder or fs_clean in seen_from:
            continue
        seen_from.add(fs_clean)
        rows = conn.execute(
            "SELECT item FROM claims WHERE scope_id = ? AND holder_session = ? AND expires_ts > ?",
            (scope_id, fs_clean, now),
        ).fetchall()
        matched_items: list[str] = []
        for r in rows:
            item_s = str(r["item"] or "").strip()
            if not item_s:
                continue
            item_norm = _t._normalize_task_path(item_s, project_root)
            if _t._task_paths_within_globs([item_norm], req_norms, project_root) or _t._task_paths_within_globs(
                req_norms, [item_norm], project_root
            ):
                matched_items.append(item_s)
        if not matched_items:
            continue
        with contextlib.suppress(Exception):
            t_res = transfer_fn(
                conn,
                scope_id,
                fs_clean,
                to_holder,
                matched_items,
                ttl_s=600,
                from_session=fs_clean,
                to_session=to_holder,
            )
            if isinstance(t_res, dict):
                transferred_all.extend(str(x) for x in (t_res.get("transferred") or []) if x)
            elif isinstance(t_res, list):
                transferred_all.extend(str(x) for x in t_res if x)
    return transferred_all

def _find_adoptable_pending_step(
    conn: Any,
    scope_id: str,
    lane_name: str,
    allowed_paths: list[str],
    role_profile: str,
    *,
    project_root: str = "",
) -> dict[str, Any] | None:
    """Find an unassigned pending planned/split step that matches lane_name or unique overlapping paths."""
    rows = conn.execute(
        "SELECT * FROM steps WHERE scope_id = ? AND status = 'pending' "
        "AND COALESCE(TRIM(child_session), '') = '' ORDER BY step_id ASC",
        (scope_id,),
    ).fetchall()
    if not rows:
        return None
    target_prof = _t._driver.resolve_role_profile(role_profile)
    lane_low = lane_name.strip().lstrip("@").lower()
    norm_req = [
        _t._normalize_task_path(p, project_root)
        for p in allowed_paths
        if p
    ]
    norm_req = [p for p in norm_req if p]

    def _compat(st_dict: dict[str, Any]) -> bool:
        st_role = str(st_dict.get("role_profile") or "").strip().lower()
        if not st_role:
            return True
        if _t._driver.is_coordinator_role(st_role) != _t._driver.is_coordinator_role(target_prof.name):
            return False
        return _t._driver.resolve_role_profile(st_role).can_judge == target_prof.can_judge

    for r in rows:
        d = dict(r)
        pkt = _t._driver._json_loads(d.get("work_packet_json"), {})
        if isinstance(pkt, dict) and pkt.get("auto_spawn_on_ready"):
            continue
        lk = str(d.get("lane_key") or d.get("name") or "").strip().lstrip("@").lower()
        nm = str(d.get("name") or "").strip().lstrip("@").lower()
        if lane_low and lane_low in (lk, nm) and _compat(d):
            return d

    if norm_req:
        path_matches: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            pkt = _t._driver._json_loads(d.get("work_packet_json"), {})
            if isinstance(pkt, dict) and pkt.get("auto_spawn_on_ready"):
                continue
            if not _compat(d):
                continue
            st_paths = [
                _t._normalize_task_path(p, project_root)
                for p in (pkt.get("allowed_paths") or [])
                if isinstance(pkt, dict) and p
            ]
            st_paths = [p for p in st_paths if p]
            if st_paths and (
                _t._task_paths_within_globs(norm_req, st_paths, project_root)
                or _t._task_paths_within_globs(st_paths, norm_req, project_root)
            ):
                path_matches.append(d)
        if len(path_matches) == 1:
            return path_matches[0]
    return None
