"""Base room slice loader (scopes, steps, roster, telemetry, msg meta) and decoupled slice_revs hashing."""

from __future__ import annotations

from bisect import bisect_right
from typing import Any

from .room_auth import (
    _OWNER_SESSION_ALIASES,
    _board_seq_map_for_root,
    _json_load,
    _route_key_session,
    _slice_hash,
)
from .labels import (
    _build_identity_resolver,
    _clean_preview,
    _scope_label,
)
from .telemetry_shared import (
    _build_cache_efficiency_summary,
    _live_stream_snapshots,
    _read_cross_process_sidecar,
    _session_models_and_activity_from_state_db,
    collect_room_telemetry,
)
from .steps_overview import (
    _is_scope_cancelled,
    _step_counts_honest,
)
from .members_liveness import _live_tool_stats_map

def _load_base_room_slices(
    conn: Any,
    *,
    now: float,
    cur_pid: int,
    db_key: str,
    wm: dict[str, Any],
    sc_cache: dict[str, Any] | None,
    scope_cols: set[str],
    step_cols: set[str],
    roster_cols: set[str],
    msg_cols: set[str],
    root_swarm_id: str,
    req_scope: str,
    live_rev: int,
    raw_live_activity: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """Load cached scopes, steps, roster, telemetry, tree counts, breadcrumbs, identity, and message metadata."""
    # 1. Scopes slice (keyed by wm["scopes"])
    scopes_slot = sc_cache.get("scopes_slot") if sc_cache is not None else None
    if scopes_slot is not None and scopes_slot[0] == wm["scopes"]:
        scope_sql_dicts, all_scope_ids = scopes_slot[1]
    else:
        wd_muted_col = "watchdog_muted" if "watchdog_muted" in scope_cols else "0 AS watchdog_muted"
        dom_prof_col = "domain_profile" if "domain_profile" in scope_cols else "'auto' AS domain_profile"
        dom_pack_col = "domain_pack" if "domain_pack" in scope_cols else "'' AS domain_pack"
        budget_col = "budget_json" if "budget_json" in scope_cols else "'' AS budget_json"
        wd_state_col = "watchdog_state_json" if "watchdog_state_json" in scope_cols else "'' AS watchdog_state_json"
        oracle_col = "oracle_manifest_json" if "oracle_manifest_json" in scope_cols else "'' AS oracle_manifest_json"
        scope_sql_rows = conn.execute(
            f"SELECT scope_id, root_swarm_id, parent_scope_id, parent_step_id, scope_path, "
            f"depth, owner_session, tier, vision_anchor_json, plan_json, loop_spec_json, "
            f"max_members, state, created_ts, closed_ts, closed_by, summary, "
            f"{wd_muted_col}, {dom_prof_col}, {dom_pack_col}, {budget_col}, {wd_state_col}, {oracle_col} "
            f"FROM scopes WHERE root_swarm_id=? ORDER BY depth ASC, created_ts ASC, scope_id ASC",
            (root_swarm_id,),
        ).fetchall()
        if not scope_sql_rows:
            return None
        scope_sql_dicts = [dict(r) for r in scope_sql_rows]
        all_scope_ids = [str(r["scope_id"]) for r in scope_sql_dicts]
        if sc_cache is not None:
            sc_cache["scopes_slot"] = (wm["scopes"], (scope_sql_dicts, all_scope_ids))

    marks = ",".join("?" * len(all_scope_ids))

    # 2. Steps slice (keyed by (wm["scopes"], wm["steps"]))
    steps_wm_key = (wm["scopes"], wm["steps"])
    steps_slot = sc_cache.get("steps_slot") if sc_cache is not None else None
    if steps_slot is not None and steps_slot[0] == steps_wm_key:
        all_steps_dicts, steps_by_scope, step_by_id, step_names_by_id = steps_slot[1]
        all_steps_rows = all_steps_dicts
    else:
        rg_col = "race_group" if "race_group" in step_cols else "'' AS race_group"
        raw_steps_rows = conn.execute(
            f"SELECT step_id, scope_id, name, role_profile, kind, status, attempt, max_attempts, "
            f"depends_on_json, work_packet_json, requires_verdict, evidence_cmd, git_base_sha, "
            f"child_session, subagent_id, lane_key, started_ts, ended_ts, escalation_json, {rg_col} "
            f"FROM steps WHERE scope_id IN ({marks}) ORDER BY step_id ASC",
            all_scope_ids,
        ).fetchall()

        steps_by_scope = {sid: [] for sid in all_scope_ids}
        step_by_id = {}
        step_names_by_id = {}
        all_steps_dicts = []
        for sr in raw_steps_rows:
            d = dict(sr)
            wp = _json_load(d.get("work_packet_json"), {})
            d["work_packet"] = wp if isinstance(wp, dict) else {}
            all_steps_dicts.append(d)
            steps_by_scope.setdefault(str(d["scope_id"]), []).append(d)
            sid_int = int(d["step_id"])
            step_by_id[sid_int] = d
            step_names_by_id[sid_int] = str(d.get("name") or f"step-{sid_int}")

        # Resolve explicit + pre-v11 historical lane supersession & won race-group losers
        non_failed_by_scope: dict[str, list[dict[str, Any]]] = {}
        won_race_by_scope: dict[tuple[str, str], int] = {}
        for d in all_steps_dicts:
            st_l = str(d.get("status") or "").lower()
            if st_l in ("pending", "active", "waiting", "done"):
                non_failed_by_scope.setdefault(str(d["scope_id"]), []).append(d)
            rg_k = str(d.get("race_group") or "").strip().lower()
            if rg_k and st_l == "done":
                won_race_by_scope.setdefault((str(d["scope_id"]), rg_k), int(d["step_id"]))
        for d in all_steps_dicts:
            sup_id = int(d["work_packet"].get("superseded_by") or 0)
            d_st_l = str(d.get("status") or "").lower()
            if not sup_id and d_st_l == "skipped":
                rg_k = str(d.get("race_group") or "").strip().lower()
                if rg_k:
                    win_id = won_race_by_scope.get((str(d["scope_id"]), rg_k), 0)
                    if win_id and win_id != int(d["step_id"]):
                        sup_id = win_id
            if not sup_id and d_st_l in ("failed", "blocked"):
                sid_int = int(d["step_id"])
                sc_id = str(d["scope_id"])
                d_lk = str(d.get("lane_key") or "").strip().lower()
                d_cs = str(d.get("child_session") or "").strip()
                d_nm = str(d.get("name") or "").strip().lower()
                d_rp = str(d.get("role_profile") or "").strip().lower()
                for cand in non_failed_by_scope.get(sc_id, ()):
                    c_id = int(cand["step_id"])
                    if c_id <= sid_int:
                        continue
                    c_lk = str(cand.get("lane_key") or "").strip().lower()
                    c_cs = str(cand.get("child_session") or "").strip()
                    c_nm = str(cand.get("name") or "").strip().lower()
                    c_rp = str(cand.get("role_profile") or "").strip().lower()
                    if (d_lk and c_lk == d_lk) or (d_cs and c_cs == d_cs and d_nm == c_nm) or (d_nm and c_nm == d_nm and d_rp == c_rp):
                        sup_id = c_id
                        break
            d["superseded"] = sup_id > 0
            d["superseded_by"] = sup_id if sup_id > 0 else None
        all_steps_rows = all_steps_dicts
        if sc_cache is not None:
            sc_cache["steps_slot"] = (steps_wm_key, (all_steps_dicts, steps_by_scope, step_by_id, step_names_by_id))

    raw_scopes: list[dict[str, Any]] = []
    scope_map: dict[str, dict[str, Any]] = {}
    root_scope: dict[str, Any] | None = None
    for r in scope_sql_dicts:
        d = dict(r)
        d["vision_anchor"] = _json_load(d.get("vision_anchor_json"), {})
        d["plan"] = _json_load(d.get("plan_json"), {})
        d["loop_spec"] = _json_load(d.get("loop_spec_json"), {})
        d["label"] = _scope_label(d, step_names_by_id)
        raw_scopes.append(d)
        scope_map[str(d["scope_id"])] = d
        if root_scope is None or int(d.get("depth") or 0) == 0 or str(d["scope_id"]) == root_swarm_id:
            if int(d.get("depth") or 0) == 0 or root_scope is None:
                root_scope = d
    assert root_scope is not None

    # 3. Roster slice (keyed by (wm["scopes"], wm["roster"])) — fetched once for counts, labels, costs, and members
    roster_wm_key = (wm["scopes"], wm["roster"])
    roster_slot = sc_cache.get("roster_slot") if sc_cache is not None else None
    if roster_slot is not None and roster_slot[0] == roster_wm_key:
        all_roster_rows, roster_counts_by_scope = roster_slot[1]
    else:
        tip_col = "tip_session_id" if "tip_session_id" in roster_cols else "'' AS tip_session_id"
        wake_col = "wake_count" if "wake_count" in roster_cols else "0 AS wake_count"
        turn_end_col = "last_turn_end_ts" if "last_turn_end_ts" in roster_cols else "NULL AS last_turn_end_ts"
        root_par_col = "root_parent_session_id" if "root_parent_session_id" in roster_cols else "'' AS root_parent_session_id"
        owner_pid_col = "owner_pid" if "owner_pid" in roster_cols else "0 AS owner_pid"
        boot_epoch_col = "boot_epoch_id" if "boot_epoch_id" in roster_cols else "'' AS boot_epoch_id"
        orphaned_col = "orphaned" if "orphaned" in roster_cols else "0 AS orphaned"
        all_roster_rows = [
            dict(r)
            for r in conn.execute(
                f"SELECT scope_id, child_session, subagent_id, role_name, role_profile, parent_session, "
                f"model, provider, worktree_path, ephemeral, state, channels, started_ts, last_seen_ts, stopped_ts, "
                f"{tip_col}, {wake_col}, {turn_end_col}, {root_par_col}, {owner_pid_col}, {boot_epoch_col}, {orphaned_col} "
                f"FROM roster WHERE scope_id IN ({marks}) ORDER BY started_ts ASC",
                all_scope_ids,
            ).fetchall()
        ]
        roster_counts_by_scope = {}
        for rr in all_roster_rows:
            sc_k = str(rr["scope_id"])
            tot_c, act_c = roster_counts_by_scope.get(sc_k, (0, 0))
            is_act_r = 1 if str(rr.get("state") or "").lower() in ("active", "spawning") else 0
            roster_counts_by_scope[sc_k] = (tot_c + 1, act_c + is_act_r)
        if sc_cache is not None:
            sc_cache["roster_slot"] = (roster_wm_key, (all_roster_rows, roster_counts_by_scope))

    # Cross-process live_state.json sidecar fallback when roster has an active foreign owner_pid != cur_pid
    has_foreign_active_pid = any(
        int(rr.get("owner_pid") or 0) > 0
        and int(rr.get("owner_pid") or 0) != cur_pid
        and str(rr.get("state") or "").lower() in ("active", "spawning", "waiting")
        for rr in all_roster_rows
    )
    sidecar_data = (
        _read_cross_process_sidecar(db_key, cur_pid, root_swarm_id=root_swarm_id)
        if has_foreign_active_pid
        else None
    )
    extra_live_tele: list[dict[str, Any]] = []
    if isinstance(sidecar_data, dict):
        live_rev = max(live_rev, int(sidecar_data.get("live_rev") or 0))
        sc_act = sidecar_data.get("activity")
        if isinstance(sc_act, dict):
            for sid_a, act_v in sc_act.items():
                if not isinstance(act_v, dict):
                    continue
                cur_a = raw_live_activity.get(str(sid_a))
                if cur_a is None or float(act_v.get("updated_ts") or 0.0) > float(cur_a.get("updated_ts") or 0.0):
                    raw_live_activity[str(sid_a)] = dict(act_v)
        sc_tele = sidecar_data.get("telemetry")
        if isinstance(sc_tele, dict):
            extra_live_tele.append(sc_tele)

    # Resolve root_owner early so telemetry rollup covers root_owner + all roster child/tip sessions in ONE pass
    raw_root_owner = str(root_scope.get("owner_session") or "").strip()
    root_owner = raw_root_owner
    if not root_owner or root_owner.lower() in _OWNER_SESSION_ALIASES:
        healed_owner = ""
        for rr in all_roster_rows:
            rps = str(rr["root_parent_session_id"] or "").strip()
            if rps and rps.lower() not in _OWNER_SESSION_ALIASES:
                healed_owner = rps
                break
        if not healed_owner:
            healed_owner = _route_key_session(root_scope.get("loop_spec"))
        if healed_owner:
            root_owner = healed_owner
    root_owner_aliases = {x for x in (raw_root_owner, root_owner) if x}

    # Single unified telemetry rollup for scope costs, member telemetry, and cache efficiency
    room_tele = collect_room_telemetry(
        conn,
        None,
        root_swarm_id,
        all_scope_ids,
        roster_rows=all_roster_rows,
        extra_sessions={root_owner} if root_owner else None,
        extra_live_payloads=extra_live_tele or None,
    )
    scope_costs = room_tele["scope_costs"]

    # Recursive cost helper per scope subtree
    children_by_parent: dict[str, list[str]] = {}
    child_scope_by_parent_step: dict[int, dict[str, Any]] = {}
    for sc in raw_scopes:
        psid = sc.get("parent_scope_id")
        if psid:
            children_by_parent.setdefault(str(psid), []).append(str(sc["scope_id"]))
        pstep = sc.get("parent_step_id")
        if pstep is not None:
            child_scope_by_parent_step[int(pstep)] = sc

    def _subtree_cost(sid: str) -> float:
        total = float(scope_costs.get(sid, 0.0))
        for cid in children_by_parent.get(sid, []):
            total += _subtree_cost(cid)
        return round(total, 4)

    # Cached per-scope counts across the whole root tree for scopes_tree & tree_counts
    # Wave 28.7B Board 2.0 base metadata: per-scope channels, semantic kinds, side huddles,
    # and zero-token reactions. Everything is derived from existing columns/tables discovered
    # via msg_cols / sqlite_master — no schema DDL is duplicated here. Cached on the message
    # watermark so step/claim-only edits stay query-free (test_v24_wave2_board_perf).
    msg_cnt_key = (wm["scopes"], wm["messages"])
    msg_cnt_slot = sc_cache.get("msg_cnt_slot") if sc_cache is not None else None
    if msg_cnt_slot is not None and msg_cnt_slot[0] == msg_cnt_key:
        msg_counts_by_scope = msg_cnt_slot[1]
    else:
        msg_counts_by_scope = {}
        for mc_row in conn.execute(
            f"SELECT scope_id, COUNT(*) FROM messages WHERE scope_id IN ({marks}) GROUP BY scope_id",
            all_scope_ids,
        ):
            msg_counts_by_scope[str(mc_row[0])] = int(mc_row[1] or 0)
        if sc_cache is not None:
            sc_cache["msg_cnt_slot"] = (msg_cnt_key, msg_counts_by_scope)

    board_v2_slot = sc_cache.get("board_v2_slot") if sc_cache is not None else None
    if board_v2_slot is not None and board_v2_slot[0] == msg_cnt_key:
        (
            channel_counts_by_scope,
            kind_counts_by_scope,
            huddle_counts_by_scope,
            reaction_counts_by_scope,
            reaction_kinds_by_scope,
        ) = board_v2_slot[1]
    else:
        chan_expr = "COALESCE(NULLIF(channel,''),'main')" if "channel" in msg_cols else "'main'"
        channel_counts_by_scope = {}
        for c_row in conn.execute(
            f"SELECT scope_id, {chan_expr} AS ch, COUNT(*) FROM messages "
            f"WHERE scope_id IN ({marks}) GROUP BY scope_id, {chan_expr}",
            all_scope_ids,
        ):
            _c_sk = str(c_row[0])
            _c_ch = str(c_row[1] or "main")
            channel_counts_by_scope.setdefault(_c_sk, {})[_c_ch] = int(c_row[2] or 0)
        kind_col_expr = "COALESCE(NULLIF(kind,''),'info')" if "kind" in msg_cols else "'info'"
        kind_counts_by_scope = {}
        for k_row in conn.execute(
            f"SELECT scope_id, {kind_col_expr} AS kd, COUNT(*) FROM messages "
            f"WHERE scope_id IN ({marks}) GROUP BY scope_id, {kind_col_expr}",
            all_scope_ids,
        ):
            _k_sk = str(k_row[0])
            _k_kd = str(k_row[1] or "info")
            kind_counts_by_scope.setdefault(_k_sk, {})[_k_kd] = int(k_row[2] or 0)
        huddle_counts_by_scope = {sid: 0 for sid in all_scope_ids}
        if "thread_kind" in msg_cols and "thread_id" in msg_cols:
            for h_row in conn.execute(
                f"SELECT scope_id, COUNT(DISTINCT thread_id) FROM messages "
                f"WHERE scope_id IN ({marks}) AND LOWER(COALESCE(thread_kind,''))='huddle' "
                f"AND COALESCE(thread_id,'')!='' GROUP BY scope_id",
                all_scope_ids,
            ):
                huddle_counts_by_scope[str(h_row[0])] = int(h_row[1] or 0)
        reaction_counts_by_scope = {sid: 0 for sid in all_scope_ids}
        reaction_kinds_by_scope = {sid: {} for sid in all_scope_ids}
        has_reactions_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_reactions' LIMIT 1"
        ).fetchone() is not None
        if has_reactions_tbl:
            for r_row in conn.execute(
                f"SELECT scope_id, reaction, COUNT(*) FROM message_reactions "
                f"WHERE scope_id IN ({marks}) GROUP BY scope_id, reaction",
                all_scope_ids,
            ):
                _r_sk = str(r_row[0])
                _r_kind = str(r_row[1] or "")
                _r_n = int(r_row[2] or 0)
                reaction_counts_by_scope[_r_sk] = reaction_counts_by_scope.get(_r_sk, 0) + _r_n
                if _r_kind:
                    reaction_kinds_by_scope.setdefault(_r_sk, {})[_r_kind] = _r_n
        if sc_cache is not None:
            sc_cache["board_v2_slot"] = (
                msg_cnt_key,
                (
                    channel_counts_by_scope,
                    kind_counts_by_scope,
                    huddle_counts_by_scope,
                    reaction_counts_by_scope,
                    reaction_kinds_by_scope,
                ),
            )

    claim_cnt_key = (wm["scopes"], wm["claims"])
    claim_cnt_slot = sc_cache.get("claim_cnt_slot") if sc_cache is not None else None
    if claim_cnt_slot is not None and claim_cnt_slot[0] == claim_cnt_key:
        claim_counts_by_scope = claim_cnt_slot[1]
    else:
        claim_counts_by_scope = {}
        for cc_row in conn.execute(
            f"SELECT scope_id, COUNT(*) FROM claims WHERE scope_id IN ({marks}) AND expires_ts>? GROUP BY scope_id",
            (*all_scope_ids, now),
        ):
            claim_counts_by_scope[str(cc_row[0])] = int(cc_row[1] or 0)
        if sc_cache is not None:
            sc_cache["claim_cnt_slot"] = (claim_cnt_key, claim_counts_by_scope)

    art_cnt_key = (wm["scopes"], wm["artifacts"])
    art_cnt_slot = sc_cache.get("art_cnt_slot") if sc_cache is not None else None
    if art_cnt_slot is not None and art_cnt_slot[0] == art_cnt_key:
        artifact_counts_by_scope = art_cnt_slot[1]
    else:
        artifact_counts_by_scope = {}
        for ac_row in conn.execute(
            f"SELECT scope_id, COUNT(*) FROM artifacts WHERE scope_id IN ({marks}) GROUP BY scope_id",
            all_scope_ids,
        ):
            artifact_counts_by_scope[str(ac_row[0])] = int(ac_row[1] or 0)
        if sc_cache is not None:
            sc_cache["art_cnt_slot"] = (art_cnt_key, artifact_counts_by_scope)

    def _ordered_board_channels(counts: dict[str, int]) -> list[str]:
        _pref = {"main": 0, "general": 0, "announcements": 1, "contracts": 2, "chore": 3}
        return sorted(counts.keys(), key=lambda ch: (_pref.get(ch, 4), ch))

    def _kind_total(scope_ids: list[str], kind: str) -> int:
        return sum(int((kind_counts_by_scope.get(sid) or {}).get(kind, 0)) for sid in scope_ids)

    scopes_tree: list[dict[str, Any]] = []
    for sc in raw_scopes:
        sid = str(sc["scope_id"])
        sc_steps = steps_by_scope.get(sid, [])
        pstep = sc.get("parent_step_id")
        parent_step = step_by_id.get(int(pstep)) if pstep is not None else None
        m_cnt, a_cnt = roster_counts_by_scope.get(sid, (0, 0))
        scopes_tree.append(
            {
                "scope_id": sid,
                "root_swarm_id": str(sc["root_swarm_id"]),
                "parent_scope_id": sc.get("parent_scope_id"),
                "parent_step_id": sc.get("parent_step_id"),
                "scope_path": sc.get("scope_path") or "",
                "label": sc["label"],
                "depth": int(sc.get("depth") or 0),
                "owner_session": sc.get("owner_session") or "",
                "tier": sc.get("tier") or "B",
                "state": sc.get("state") or "open",
                "max_members": int(sc.get("max_members") or 0),
                "created_ts": sc.get("created_ts"),
                "closed_ts": sc.get("closed_ts"),
                "closed_by": sc.get("closed_by"),
                "summary": sc.get("summary") or "",
                "watchdog_muted": bool(sc.get("watchdog_muted")),
                "domain_profile": str(sc.get("domain_profile") or "auto"),
                "attempt": int(parent_step["attempt"]) if parent_step else 1,
                "max_attempts": int(parent_step["max_attempts"]) if parent_step else int((sc["loop_spec"] or {}).get("max_attempts") or 1),
                "cost_usd": _subtree_cost(sid),
                "children": children_by_parent.get(sid, []),
                "member_count": m_cnt,
                "active_count": a_cnt,
                "step_count": len(sc_steps),
                "message_count": msg_counts_by_scope.get(sid, 0),
                "channels": _ordered_board_channels(channel_counts_by_scope.get(sid, {})),
                "channel_counts": dict(channel_counts_by_scope.get(sid, {})),
                "discovery_alerts": int((kind_counts_by_scope.get(sid) or {}).get("discovery_alert", 0)),
                "huddles": int(huddle_counts_by_scope.get(sid, 0)),
                "reactions": int(reaction_counts_by_scope.get(sid, 0)),
                "claim_count": claim_counts_by_scope.get(sid, 0),
                "artifact_count": artifact_counts_by_scope.get(sid, 0),
                "step_counts": {
                    "total": _step_counts_honest(sc_steps, scope_cancelled=_is_scope_cancelled(sc))[2],
                    "done": _step_counts_honest(sc_steps, scope_cancelled=_is_scope_cancelled(sc))[0],
                    "cancelled": _step_counts_honest(sc_steps, scope_cancelled=_is_scope_cancelled(sc))[1],
                    "active": sum(1 for x in sc_steps if x["status"] == "active"),
                    "waiting": sum(1 for x in sc_steps if x["status"] == "waiting"),
                    "failed": sum(1 for x in sc_steps if x["status"] in ("failed", "blocked") and not x.get("superseded")),
                },
                "scope_cancelled": _is_scope_cancelled(sc),
            }
        )

    tree_counts = {
        "scopes": len(scopes_tree),
        "members": sum(s["member_count"] for s in scopes_tree),
        "active": sum(s["active_count"] for s in scopes_tree),
        "pending": sum(1 for x in all_steps_rows if x["status"] == "pending"),
        "steps": len(all_steps_rows),
        "messages": sum(s["message_count"] for s in scopes_tree),
        "claims": sum(s["claim_count"] for s in scopes_tree),
        "artifacts": sum(s["artifact_count"] for s in scopes_tree),
        "channels": len({ch for _c in channel_counts_by_scope.values() for ch in _c}),
        "discovery_alerts": _kind_total(all_scope_ids, "discovery_alert"),
        "huddles": sum(huddle_counts_by_scope.values()),
        "reactions": sum(reaction_counts_by_scope.values()),
        "handoffs": _kind_total(all_scope_ids, "handoff"),
        "contracts": _kind_total(all_scope_ids, "contract"),
    }

    is_all_scopes = req_scope.lower() == "all"
    active_row = scope_map.get(req_scope) if (not is_all_scopes and req_scope and req_scope in scope_map) else root_scope
    active_scope_id = "all" if is_all_scopes else str(active_row["scope_id"])
    target_scope_ids = list(all_scope_ids) if is_all_scopes else [active_scope_id]
    target_marks = ",".join("?" * len(target_scope_ids))

    target_channel_counts: dict[str, int] = {}
    for _t_sid in target_scope_ids:
        for _ch, _n in (channel_counts_by_scope.get(_t_sid) or {}).items():
            target_channel_counts[_ch] = target_channel_counts.get(_ch, 0) + int(_n or 0)
    target_channels = _ordered_board_channels(target_channel_counts)
    target_kind_counts: dict[str, int] = {}
    for _t_sid in target_scope_ids:
        for _kd, _n in (kind_counts_by_scope.get(_t_sid) or {}).items():
            target_kind_counts[_kd] = target_kind_counts.get(_kd, 0) + int(_n or 0)
    base_reaction_kinds: dict[str, int] = {}
    for _t_sid in target_scope_ids:
        for _rk, _n in (reaction_kinds_by_scope.get(_t_sid) or {}).items():
            base_reaction_kinds[_rk] = base_reaction_kinds.get(_rk, 0) + int(_n or 0)

    # Build breadcrumbs from root down to active_row
    breadcrumbs: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = active_row
    seen_crumbs: set[str] = set()
    while cur is not None and str(cur["scope_id"]) not in seen_crumbs:
        seen_crumbs.add(str(cur["scope_id"]))
        pstep = cur.get("parent_step_id")
        parent_step = step_by_id.get(int(pstep)) if pstep is not None else None
        breadcrumbs.append(
            {
                "scope_id": str(cur["scope_id"]),
                "label": cur["label"],
                "depth": int(cur.get("depth") or 0),
                "tier": cur.get("tier") or "B",
                "state": cur.get("state") or "open",
                "attempt": int(parent_step["attempt"]) if parent_step else 1,
                "max_attempts": int(parent_step["max_attempts"]) if parent_step else int((cur["loop_spec"] or {}).get("max_attempts") or 1),
            }
        )
        psid = cur.get("parent_scope_id")
        cur = scope_map.get(str(psid)) if psid else None
    breadcrumbs.reverse()

    root_cancelled = _is_scope_cancelled(root_scope)
    scope_cancelled = _is_scope_cancelled(active_row) or (is_all_scopes and root_cancelled)

    active_ls = active_row["loop_spec"] if isinstance(active_row.get("loop_spec"), dict) else {}
    active_scope = {
        "scope_id": active_scope_id,
        "root_swarm_id": str(active_row["root_swarm_id"]),
        "parent_scope_id": None if is_all_scopes else active_row.get("parent_scope_id"),
        "parent_step_id": None if is_all_scopes else active_row.get("parent_step_id"),
        "scope_path": "/" if is_all_scopes else (active_row.get("scope_path") or ""),
        "label": "All Scopes" if is_all_scopes else active_row["label"],
        "depth": 0 if is_all_scopes else int(active_row.get("depth") or 0),
        "owner_session": active_row.get("owner_session") or "",
        "tier": active_row.get("tier") or "B",
        "state": active_row.get("state") or "open",
        "suspended": bool(active_ls.get("suspended")),
        "suspended_ts": active_ls.get("suspended_ts"),
        "suspend_reason": str(active_ls.get("suspend_reason") or ""),
        "suspended_by": str(active_ls.get("suspended_by") or ""),
        "primary_unlocked": bool(active_ls.get("primary_unlocked")),
        "user_stopped": bool(active_ls.get("user_stopped")),
        "scope_cancelled": scope_cancelled,
        "vision_anchor": active_row["vision_anchor"],
        "plan": active_row["plan"],
        "loop_spec": active_row["loop_spec"],
        "max_members": int(active_row.get("max_members") or 0),
        "created_ts": active_row.get("created_ts"),
        "closed_ts": active_row.get("closed_ts"),
        "closed_by": active_row.get("closed_by"),
        "summary": active_row.get("summary") or "",
        "watchdog_muted": bool(active_row.get("watchdog_muted")),
        "domain_profile": str(active_row.get("domain_profile") or "auto"),
        "domain_pack": str(active_row.get("domain_pack") or ""),
        "cost_usd": _subtree_cost(str(root_scope["scope_id"]) if is_all_scopes else active_scope_id),
        "channels": target_channels,
        "breadcrumbs": breadcrumbs,
        "git_landed_sha": "",
    }

    identity = _build_identity_resolver(
        raw_scopes,
        all_roster_rows,
        all_steps_rows,
        root_owner,
        root_owner_aliases,
    )
    tip_to_canonical = identity["tip_to_canonical"]
    _resolve_identity = identity["resolve_identity"]

    target_scope_set = set(target_scope_ids)
    roster_rows = [rr for rr in all_roster_rows if str(rr["scope_id"]) in target_scope_set]
    model_query_sessions = {str(rr["child_session"]) for rr in roster_rows if rr["child_session"]} | {
        str(rr["tip_session_id"]) for rr in roster_rows if rr["tip_session_id"]
    }
    _term_sc = frozenset({"closed", "closing", "cancelled", "canceled"})
    any_scope_closed = bool(
        str(active_row.get("state") or "").lower() in _term_sc
        or active_row.get("closed_ts") is not None
        or str(root_scope.get("state") or "").lower() in _term_sc
        or root_scope.get("closed_ts") is not None
    )
    any_roster_active = any(str(rr["state"] or "").lower() in ("active", "spawning") for rr in roster_rows)
    if any_scope_closed:
        bin_end_ts = float(active_row.get("closed_ts") or root_scope.get("closed_ts") or now)
    elif any_roster_active:
        bin_end_ts = now
    else:
        bin_end_ts = max(
            (float(rr["last_seen_ts"] or rr["started_ts"] or 0.0) for rr in roster_rows),
            default=now,
        ) or now
    bin_start_ts = bin_end_ts - 180.0
    session_models, state_msg_ts = _session_models_and_activity_from_state_db(
        model_query_sessions, model_query_sessions, bin_start_ts, bin_end_ts
    )

    live_streams = _live_stream_snapshots(model_query_sessions)
    if isinstance(sidecar_data, dict):
        sc_streams = sidecar_data.get("streams")
        if isinstance(sc_streams, dict):
            for sid_s, st_v in sc_streams.items():
                if not isinstance(st_v, dict):
                    continue
                if sid_s not in model_query_sessions:
                    continue
                cur_s = live_streams.get(str(sid_s))
                if cur_s is None or float(st_v.get("updated_ts") or 0.0) > float(cur_s.get("updated_ts") or 0.0):
                    live_streams[str(sid_s)] = dict(st_v)

    tele_query_sessions = model_query_sessions | ({root_owner} if root_owner else set())
    session_tele = room_tele["simple_by_session"]
    session_tok_parts = room_tele["token_parts"]
    cache_efficiency = _build_cache_efficiency_summary(
        session_tok_parts,
        session_tele=session_tele,
    )
    live_tool_stats = _live_tool_stats_map(
        tele_query_sessions,
        tip_to_canonical,
        root_swarm_id,
        raw_live_activity,
    )

    # Cached board_seq map + last_msg_by_sender (keyed by (wm["scopes"], wm["roster"], wm["messages"]))
    msg_meta_key = (wm["scopes"], wm["roster"], wm["messages"])
    msg_meta_slot = sc_cache.get("msg_meta_slot") if sc_cache is not None else None
    if msg_meta_slot is not None and msg_meta_slot[0] == msg_meta_key:
        bseq_by_id, board_head_seq, last_msg_by_sender, cursor_max_by_session, unread_by_session = msg_meta_slot[1]
    else:
        bseq_by_id, board_head_seq = _board_seq_map_for_root(conn, all_scope_ids, msg_cols)
        last_msg_by_sender = {}
        for lm_row in conn.execute(
            f"SELECT id, sender_session, sender_name, body FROM messages WHERE scope_id IN ({target_marks}) ORDER BY id DESC LIMIT 2000",
            target_scope_ids,
        ):
            canon_sid, _ = _resolve_identity(str(lm_row["sender_session"] or ""), str(lm_row["sender_name"] or ""))
            if canon_sid and canon_sid not in last_msg_by_sender:
                lm_bseq = bseq_by_id.get(int(lm_row["id"]), int(lm_row["id"]))
                last_msg_by_sender[canon_sid] = (lm_bseq, _clean_preview(str(lm_row["body"] or ""), 140))

        cursor_max_by_session = {}
        for crow in conn.execute(
            f"SELECT child_session, COALESCE(MAX(last_read), 0) FROM cursors "
            f"WHERE scope_id IN ({target_marks}) GROUP BY child_session",
            target_scope_ids,
        ):
            cursor_max_by_session[str(crow[0])] = int(crow[1] or 0)

        unread_by_session = {}
        roster_sids_u = [str(rr["child_session"]) for rr in roster_rows if rr["child_session"]]
        if roster_sids_u and target_scope_ids:
            roster_sid_set = set(roster_sids_u)
            min_last_read = min((cursor_max_by_session.get(s, 0) for s in roster_sids_u), default=0)
            broadcast_ids: list[int] = []
            broadcast_by_sender: dict[str, list[int]] = {}
            direct_by_target: dict[str, list[int]] = {}
            for m_id, m_sender, m_to in conn.execute(
                f"SELECT id, sender_session, COALESCE(to_session, '') FROM messages "
                f"WHERE scope_id IN ({target_marks}) AND id>? AND sender_session IS NOT NULL "
                f"ORDER BY id DESC LIMIT 5000",
                (*target_scope_ids, min_last_read),
            ):
                mid_i = int(m_id)
                ss = str(m_sender)
                ts = str(m_to or "")
                if not ts:
                    broadcast_ids.append(mid_i)
                    if ss in roster_sid_set:
                        broadcast_by_sender.setdefault(ss, []).append(mid_i)
                elif ts in roster_sid_set and ss != ts:
                    direct_by_target.setdefault(ts, []).append(mid_i)
            n_bcast = len(broadcast_ids)
            for s in roster_sids_u:
                lr = cursor_max_by_session.get(s, 0)
                b_total = n_bcast - bisect_right(broadcast_ids, lr)
                own_lst = broadcast_by_sender.get(s)
                b_own = (len(own_lst) - bisect_right(own_lst, lr)) if own_lst else 0
                dir_lst = direct_by_target.get(s)
                d_cnt = (len(dir_lst) - bisect_right(dir_lst, lr)) if dir_lst else 0
                unread_by_session[s] = max(0, b_total - b_own) + d_cnt
        if sc_cache is not None:
            sc_cache["msg_meta_slot"] = (
                msg_meta_key,
                (bseq_by_id, board_head_seq, last_msg_by_sender, cursor_max_by_session, unread_by_session),
            )
    return {
        "all_scope_ids": all_scope_ids,
        "raw_scopes": raw_scopes,
        "scope_map": scope_map,
        "root_scope": root_scope,
        "all_steps_dicts": all_steps_dicts,
        "steps_by_scope": steps_by_scope,
        "step_by_id": step_by_id,
        "step_names_by_id": step_names_by_id,
        "all_roster_rows": all_roster_rows,
        "live_rev": live_rev,
        "root_owner": root_owner,
        "root_owner_aliases": root_owner_aliases,
        "children_by_parent": children_by_parent,
        "child_scope_by_parent_step": child_scope_by_parent_step,
        "subtree_cost": _subtree_cost,
        "scopes_tree": scopes_tree,
        "tree_counts": tree_counts,
        "is_all_scopes": is_all_scopes,
        "active_row": active_row,
        "active_scope_id": active_scope_id,
        "target_scope_ids": target_scope_ids,
        "target_marks": target_marks,
        "root_cancelled": root_cancelled,
        "scope_cancelled": scope_cancelled,
        "active_scope": active_scope,
        "identity": identity,
        "roster_rows": roster_rows,
        "model_query_sessions": model_query_sessions,
        "any_roster_active": any_roster_active,
        "bin_start_ts": bin_start_ts,
        "bin_end_ts": bin_end_ts,
        "session_models": session_models,
        "state_msg_ts": state_msg_ts,
        "live_streams": live_streams,
        "session_tele": session_tele,
        "cache_efficiency": cache_efficiency,
        "live_tool_stats": live_tool_stats,
        "bseq_by_id": bseq_by_id,
        "board_head_seq": board_head_seq,
        "last_msg_by_sender": last_msg_by_sender,
        "cursor_max_by_session": cursor_max_by_session,
        "unread_by_session": unread_by_session,
        "board_channels": target_channels,
        "board_channel_counts": target_channel_counts,
        "channel_counts_by_scope": channel_counts_by_scope,
        "kind_counts_by_scope": kind_counts_by_scope,
        "huddle_counts_by_scope": huddle_counts_by_scope,
        "reaction_counts_by_scope": reaction_counts_by_scope,
        "board_kind_counts": target_kind_counts,
        "board_reaction_kinds": base_reaction_kinds,
    }


_CAPACITY_SLICE_DEFAULTS: dict[str, Any] = {
    "profile": "",
    "configured": False,
    "active": 0,
    "active_sessions": 0,
    "decode_slots": 0,
    "context_limit": 0,
    "tps_class": "",
    "parked": 0,
    "queued": 0,
    "queued_by_context": {"<=limit": 0, ">limit": 0, "unspecified": 0},
    "latency_class": "nominal",
    "used_by_class": {"control": 0, "verify": 0, "lead": 0, "worker": 0, "helper": 0},
    "preemptions": 0,
    "wait_p95": 0.0,
}


def _capacity_governor_module() -> Any:
    """Import ``_bus/capacity.py`` from a ``_board`` module (package or bare)."""
    try:
        from importlib import import_module

        if __package__:
            parent = __package__.rsplit(".", 1)[0]
            return import_module(f"{parent}._bus.capacity")
        return import_module("_bus.capacity")
    except Exception:
        return None


def _build_capacity_slice(root_swarm_id: str) -> dict[str, Any]:
    """Board ``capacity`` object for one root swarm (plan V25.8).

    Engine-owned fields (decode slots, context limit, tps class, restore
    latency) are read from the host profile; the plugin contributes only the
    logical active/parked/queued sessions and the wait-for statistics.
    """
    room = str(root_swarm_id or "")
    module = _capacity_governor_module()
    if module is None or not room:
        return {key: (dict(value) if isinstance(value, dict) else value) for key, value in _CAPACITY_SLICE_DEFAULTS.items()}
    try:
        payload = dict(module.board_capacity(room))
    except Exception:
        return {key: (dict(value) if isinstance(value, dict) else value) for key, value in _CAPACITY_SLICE_DEFAULTS.items()}
    for key, value in _CAPACITY_SLICE_DEFAULTS.items():
        payload.setdefault(key, dict(value) if isinstance(value, dict) else value)
    return payload


def _compute_slice_revs(
    *,
    wm: dict[str, Any],
    all_wm_tuple: tuple[Any, ...],
    scope_msg_max: int,
    board_head_seq: int,
    live_rev: int,
    hub_rev: int,
    eff_board_before: int,
    total_messages: int,
    messages: list[dict[str, Any]],
    members: list[dict[str, Any]],
    steps: list[dict[str, Any]],
    scopes_tree: list[dict[str, Any]],
    active_scope: dict[str, Any],
    tree_counts: dict[str, Any],
    overview: dict[str, Any],
    claims_summary: dict[str, Any],
    claim_history: list[dict[str, Any]],
    team_preview: list[dict[str, Any]],
    workstreams: list[dict[str, Any]],
    needs_you: bool,
    human_escalations: list[dict[str, Any]],
    internal_escalations: list[dict[str, Any]],
    ui_prefs: dict[str, Any],
    graph_payload: dict[str, Any],
    dep_edges: list[dict[str, Any]],
    timeline_lanes: list[dict[str, Any]],
    critical_path_steps: list[int],
    files_payload: dict[str, Any],
    blackboard_payload: dict[str, Any],
    raw_live_activity: dict[str, dict[str, Any]],
    cache_efficiency: dict[str, Any],
    trimmed_artifacts: list[dict[str, Any]],
    verdicts_list: list[dict[str, Any]],
    campaign_summary: dict[str, Any] | None,
    v19_meta: dict[str, Any],
    v20_meta: dict[str, Any],
    eff_pending_approvals: list[dict[str, Any]],
) -> tuple[str, int, dict[str, str], str]:
    """Compute decoupled per-slice revision hashes, watermark string, eff_live_rev, and rev."""
    try:
        wm_msg_parts = wm["messages"][0].split("|")
        root_msg_max_wm = int(wm_msg_parts[1]) if len(wm_msg_parts) > 1 else scope_msg_max
    except Exception:
        root_msg_max_wm = scope_msg_max
    watermark = f"{root_msg_max_wm}:{_slice_hash(all_wm_tuple)}"
    eff_live_rev = max(live_rev, hub_rev)
    clusters_digest = [
        (
            c.get("id"),
            c.get("title"),
            c.get("state"),
            c.get("done"),
            c.get("cancelled"),
            c.get("total"),
            tuple(c.get("member_ids") or ()),
            tuple(c.get("step_ids") or ()),
        )
        for c in graph_payload["clusters"]
    ]
    nodes_digest = [
        (
            n.get("id"),
            n.get("label"),
            n.get("avatar_role"),
            n.get("cluster_id"),
            n.get("state"),
            n.get("display_state"),
            n.get("triage_tier"),
            bool(n.get("dormant")),
            n.get("activity_kind"),
            n.get("activity_detail"),
            n.get("tool_name"),
            tuple((w.get("session") if isinstance(w, dict) else w) for w in (n.get("waiting_on_workers") or ())),
            tuple(b.get("id") for b in (n.get("badges") or ())),
            bool(n.get("retired")),
            n.get("waiting_on") or "",
            int(n.get("wake_count") or 0),
            n.get("last_seq"),
        )
        for n in graph_payload["nodes"]
    ]
    edges_digest = sorted(
        (
            e.get("from_id"),
            e.get("to_id"),
            e.get("kind"),
            int(e.get("count") or 0),
            int(e.get("last_seq") or 0),
        )
        for e in graph_payload["edges"]
    )
    dep_edges_digest = [
        (
            d.get("from_id"),
            d.get("to_id"),
            int(d.get("from_step_id") or 0),
            int(d.get("to_step_id") or 0),
            d.get("kind"),
            d.get("state"),
        )
        for d in dep_edges
    ]
    tl_events = graph_payload["timeline"]["events"]
    last_ev_seq = int(tl_events[-1]["seq"]) if tl_events else 0
    overview_claims_stable = [
        {k: v for k, v in c.items() if k != "expires_in"}
        for c in (claims_summary.get("active") or [])
    ]
    overview_for_hash = {
        k: v
        for k, v in overview.items()
        if k not in ("cache_hit_pct", "telemetry_summary", "claims_summary", "team_preview", "workstreams")
    }
    overview_for_hash["claims_summary"] = {
        **claims_summary,
        "active": overview_claims_stable,
    }
    overview_for_hash["team_preview"] = [
        {
            **{k: v for k, v in tp.items() if k not in ("telemetry", "badges")},
            "badge_ids": [b.get("id") for b in (tp.get("badges") or ()) if isinstance(b, dict)],
        }
        for tp in team_preview
    ]
    overview_for_hash["workstreams"] = [
        {k: v for k, v in ws.items() if k != "telemetry"} for ws in workstreams
    ]
    _ov_badges = overview_for_hash.get("badges")
    if isinstance(_ov_badges, list):
        overview_for_hash["badges"] = [
            b.get("id") for b in _ov_badges if isinstance(b, dict)
        ]


    # Unsettled live stream metadata for decoupled activity slice (ZERO eff_live_rev coupling!)
    unsettled_streams_meta = sorted(
        (
            str(m["session"]),
            str((m.get("live_stream") or {}).get("phase") or ""),
            str((m.get("live_stream") or {}).get("active_tool_name") or ""),
            str((m.get("live_stream") or {}).get("active_tool_kind") or ""),
            int((m.get("live_stream") or {}).get("active_tool_count") or 0),
            str((m.get("live_stream") or {}).get("activity_kind") or ""),
            str((m.get("live_stream") or {}).get("activity_detail") or ""),
            int((m.get("live_stream") or {}).get("stream_gen") or 0),
        )
        for m in members
        if isinstance(m.get("live_stream"), dict)
        and str((m.get("live_stream") or {}).get("phase") or "") not in ("", "settled", "idle")
    )
    graph_center_no_tele = {k: v for k, v in graph_payload["center"].items() if k != "telemetry"}

    slice_revs = {
        "overview": _slice_hash((overview_for_hash, needs_you, human_escalations, internal_escalations, ui_prefs)),
        "board": f"{board_head_seq}:{len(messages)}:{total_messages}:{eff_board_before}:{_slice_hash(wm['messages'])}",
        "members": _slice_hash([
            (
                m["session"],
                m["state"],
                m["display_state"],
                m.get("final_step_state"),
                m.get("activity_kind"),
                m.get("activity_detail"),
                m.get("tool_name"),
                m.get("thinking_since_ts"),
                m.get("waiting_on_workers"),
                tuple(b.get("id") for b in (m.get("badges") or ()) if isinstance(b, dict)),
                m["triage_tier"],
                m.get("parent_scope_id"),
                m.get("workstream_id"),
                bool(m.get("is_lead")),
                m.get("pod_label"),
                m["wake_count"],
                m["last_seq"],
                m["tasks_done"],
                m["live_activity"],
                bool(m.get("live_stream")),
                (m.get("live_stream") or {}).get("phase"),
                (m.get("live_stream") or {}).get("active_tool_name"),
                (m.get("live_stream") or {}).get("active_tool_kind"),
                int((m.get("live_stream") or {}).get("active_tool_count") or 0),
            )
            for m in members
        ]),
        "graph": _slice_hash(
            (
                graph_center_no_tele,
                clusters_digest,
                nodes_digest,
                edges_digest,
                dep_edges_digest,
                len(tl_events),
                last_ev_seq,
                timeline_lanes,
                critical_path_steps,
            )
        ),
        "files": _slice_hash(files_payload),
        "blackboard": _slice_hash(blackboard_payload),
        "activity": _slice_hash((raw_live_activity, unsettled_streams_meta)),
        "telemetry": _slice_hash((
            cache_efficiency,
            [(m["session"], m["telemetry"]) for m in members],
            [(sc["scope_id"], sc["cost_usd"]) for sc in scopes_tree],
        )),
        "steps": _slice_hash([
            (
                s["id"],
                s["status"],
                s["attempt"],
                bool(s.get("superseded")),
                s["assignee"],
                s.get("escalation"),
                s.get("latest_verdict"),
                s.get("sub_progress"),
                s.get("race_group"),
                s.get("depends_on"),
            )
            for s in steps
        ]),
        "claims": _slice_hash((overview_claims_stable, claim_history)),
        "artifacts": _slice_hash((
            [(a["id"], a["version"], a["annotations_count"], a["lock_holder"], a["type"]) for a in trimmed_artifacts],
            verdicts_list,
        )),
        "governance": _slice_hash((campaign_summary, v19_meta, v20_meta, eff_pending_approvals)),
        "scopes": _slice_hash((
            [
                (
                    sc["scope_id"],
                    sc["state"],
                    sc["label"],
                    sc["member_count"],
                    sc["active_count"],
                    sc["step_count"],
                    sc["message_count"],
                    sc["claim_count"],
                    sc["artifact_count"],
                    sc["watchdog_muted"],
                )
                for sc in scopes_tree
            ],
            {k: v for k, v in active_scope.items() if k != "cost_usd"},
            tree_counts,
        )),
    }
    rev = f"{board_head_seq}:{eff_live_rev}:{watermark}"
    return watermark, eff_live_rev, slice_revs, rev
