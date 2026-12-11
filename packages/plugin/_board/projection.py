"""Top-level Board API v3 projection orchestrators: state_payload, stream_payload, and payload_for."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from .room_auth import (
    API_VERSION,
    BOARD_PAGE_LIMIT,
    _conn_db_identity,
    _file_stat_sig,
    _get_schema_info,
    _resolve_plugin_version,
    _resolve_ui_prefs,
    _short,
    _slice_hash,
    _state_db_path,
    _stored_session_relation,
    _table_columns,
    board_head_seq_for_root,
    no_room,
    normalize_viewer_aliases,
    now_iso,
    refused,
    resolve_room,
)
from .telemetry_shared import (
    _event_hub_rev,
    _live_activity_snapshot,
    _live_stream_snapshots,
    _live_telemetry_payloads,
    get_live_rev,
)
from .watermarks import (
    _fetch_room_watermarks,
    _get_slice_cache_entry,
)
from .steps_overview import _build_steps_slice
from .workstreams import (
    _build_overview_tasks_and_threads,
    _build_workstreams_slice,
    _resolve_active_domain_pack,
)
from .members_liveness import (
    _build_members_slice,
    _runtime_liveness_snapshot,
)
from .artifacts_board import (
    _build_artifacts_slice,
    _build_claims_and_history_slice,
    _build_messages_slice,
    _build_unified_files_slice,
    _trim_artifacts_for_payload,
)
from .blackboard import _build_blackboard_slice
from .graph_timeline import (
    _build_governance_and_races_slice,
    _build_graph_timeline_slice,
)
from .escalations import (
    _apply_escalations_cadence_and_mascot,
    _build_team_preview,
    _build_viewer_and_badges,
)
from .base_slices import (
    _build_capacity_slice,
    _compute_slice_revs,
    _load_base_room_slices,
)

def state_payload(
    conn: Any,
    root_swarm_id: str,
    viewer: str = "",
    scope_id: str = "",
    feed_limit: int = BOARD_PAGE_LIMIT,
    board_before: int = 0,
    board_limit: int = 0,
    viewer_aliases: tuple[str, ...] | list[str] | set[str] | None = None,
) -> dict:
    """Everything the v7.0 board renders for ``root_swarm_id`` and ``active_scope``."""
    now = time.time()
    cur_pid = os.getpid()
    req_scope = (scope_id or "").strip()
    req_scope_key = req_scope or root_swarm_id
    eff_board_before = max(0, int(board_before or 0))
    eff_board_limit = max(1, min(int(board_limit or feed_limit or BOARD_PAGE_LIMIT), 500))

    db_key, db_ino = _conn_db_identity(conn)
    schema_info = _get_schema_info(conn, db_key, db_ino)
    existing_tables, cols_map = schema_info
    scope_cols = cols_map.get("scopes") or _table_columns(conn, "scopes")
    step_cols = cols_map.get("steps") or _table_columns(conn, "steps")
    roster_cols = cols_map.get("roster") or _table_columns(conn, "roster")
    msg_cols = cols_map.get("messages") or _table_columns(conn, "messages")
    art_cols = cols_map.get("artifacts") or _table_columns(conn, "artifacts")

    # Single-roundtrip read-only watermark query across all room tables
    wm = _fetch_room_watermarks(conn, root_swarm_id, None, now=now, schema_info=schema_info)
    if wm["scopes"][0].startswith("0|") or not wm["scopes"][0]:
        return no_room(viewer)

    all_wm_tuple = (
        wm["scopes"],
        wm["steps"],
        wm["roster"],
        wm["messages"],
        wm["claims"],
        wm["artifacts"],
        wm["facts_reviews"],
        wm["governance"],
    )
    sc_cache = _get_slice_cache_entry(db_key, db_ino, root_swarm_id, req_scope_key)

    live_rev, raw_live_activity = _live_activity_snapshot()
    hub_rev = _event_hub_rev(root_swarm_id)
    rt_liveness = _runtime_liveness_snapshot()
    ui_prefs = _resolve_ui_prefs()
    state_db_sig = _file_stat_sig(_state_db_path())
    sidecar_path = (Path(db_key).parent / "live_state.json") if (db_key and db_key != ":memory:") else None
    sidecar_sig = _file_stat_sig(sidecar_path)
    viewer_key = (str(viewer or "").strip(), tuple(normalize_viewer_aliases(*(viewer_aliases or ()))))

    # Fast-path full payload cache hit (0 rebuild SQL queries when watermarks & live state unchanged!)
    if sc_cache is not None:
        cached_full = sc_cache.get("full_payload_slot")
        if cached_full is not None:
            c_wm, c_ctx_key, c_sids, c_has_active, c_payload = cached_full
            if c_wm == all_wm_tuple:
                c_streams = _live_stream_snapshots(c_sids)
                c_streams_sig = tuple(
                    (
                        k,
                        v.get("phase"),
                        v.get("active_tool_name"),
                        v.get("active_tool_kind"),
                        len(v.get("active_tools") or {}),
                        v.get("stream_gen"),
                        v.get("seq"),
                        v.get("iter_seq"),
                    )
                    for k, v in sorted(c_streams.items())
                )
                c_live_tele_sig = _slice_hash(_live_telemetry_payloads(root_swarm_id))
                c_rt_sig = (
                    str(rt_liveness.get("boot_epoch_id") or ""),
                    tuple(sorted(str(x) for x in (rt_liveness.get("active_sessions") or ()) if x)),
                    tuple(sorted(str(x) for x in (rt_liveness.get("subagent_registry_active") or ()) if x)),
                )
                cur_ctx_key = (
                    viewer_key,
                    eff_board_before,
                    eff_board_limit,
                    live_rev,
                    hub_rev,
                    _slice_hash(raw_live_activity),
                    c_streams_sig,
                    c_live_tele_sig,
                    state_db_sig,
                    sidecar_sig,
                    c_rt_sig,
                    _slice_hash(ui_prefs),
                )
                if cur_ctx_key == c_ctx_key and (not c_has_active or (now - float(sc_cache.get("_full_ts") or 0.0)) < 1.0):
                    return {**c_payload, "generated_at": now_iso()}


    base = _load_base_room_slices(
        conn,
        now=now,
        cur_pid=cur_pid,
        db_key=db_key,
        wm=wm,
        sc_cache=sc_cache,
        scope_cols=scope_cols,
        step_cols=step_cols,
        roster_cols=roster_cols,
        msg_cols=msg_cols,
        root_swarm_id=root_swarm_id,
        req_scope=req_scope,
        live_rev=live_rev,
        raw_live_activity=raw_live_activity,
    )
    if base is None:
        return no_room(viewer)

    all_scope_ids = base["all_scope_ids"]
    raw_scopes = base["raw_scopes"]
    scope_map = base["scope_map"]
    root_scope = base["root_scope"]
    all_steps_dicts = base["all_steps_dicts"]
    steps_by_scope = base["steps_by_scope"]
    step_by_id = base["step_by_id"]
    step_names_by_id = base["step_names_by_id"]
    all_roster_rows = base["all_roster_rows"]
    live_rev = base["live_rev"]
    root_owner = base["root_owner"]
    root_owner_aliases = base["root_owner_aliases"]
    children_by_parent = base["children_by_parent"]
    child_scope_by_parent_step = base["child_scope_by_parent_step"]
    subtree_cost = base["subtree_cost"]
    scopes_tree = base["scopes_tree"]
    tree_counts = base["tree_counts"]
    is_all_scopes = base["is_all_scopes"]
    active_row = base["active_row"]
    active_scope_id = base["active_scope_id"]
    target_scope_ids = base["target_scope_ids"]
    target_marks = base["target_marks"]
    root_cancelled = base["root_cancelled"]
    scope_cancelled = base["scope_cancelled"]
    active_scope = base["active_scope"]
    identity = base["identity"]
    has_distinct_coord = identity["has_distinct_coord"]
    root_label = identity["root_label"]
    role_label_by_session = identity["role_label_by_session"]
    role_profile_by_session = identity["role_profile_by_session"]
    tip_to_canonical = identity["tip_to_canonical"]
    resolve_identity = identity["resolve_identity"]
    resolve_label = identity["resolve_label"]
    roster_rows = base["roster_rows"]
    model_query_sessions = base["model_query_sessions"]
    any_roster_active = base["any_roster_active"]
    bin_start_ts = base["bin_start_ts"]
    bin_end_ts = base["bin_end_ts"]
    session_models = base["session_models"]
    state_msg_ts = base["state_msg_ts"]
    live_streams = base["live_streams"]
    session_tele = base["session_tele"]
    cache_efficiency = base["cache_efficiency"]
    live_tool_stats = base["live_tool_stats"]
    bseq_by_id = base["bseq_by_id"]
    board_head_seq = base["board_head_seq"]
    last_msg_by_sender = base["last_msg_by_sender"]
    cursor_max_by_session = base["cursor_max_by_session"]
    unread_by_session = base["unread_by_session"]

    mem_res = _build_members_slice(
        conn,
        now=now,
        cur_pid=cur_pid,
        wm=wm,
        sc_cache=sc_cache,
        existing_tables=existing_tables,
        is_all_scopes=is_all_scopes,
        active_scope_id=active_scope_id,
        target_scope_ids=target_scope_ids,
        target_marks=target_marks,
        scope_map=scope_map,
        root_scope=root_scope,
        roster_rows=roster_rows,
        all_steps_dicts=all_steps_dicts,
        steps_by_scope=steps_by_scope,
        tip_to_canonical=tip_to_canonical,
        resolve_identity=resolve_identity,
        session_models=session_models,
        live_streams=live_streams,
        raw_live_activity=raw_live_activity,
        session_tele=session_tele,
        last_msg_by_sender=last_msg_by_sender,
        cursor_max_by_session=cursor_max_by_session,
        unread_by_session=unread_by_session,
        rt_liveness=rt_liveness,
    )
    claims_wm_key = mem_res["claims_wm_key"]
    raw_active_claims = mem_res["raw_active_claims"]
    lookup_lock_holder = mem_res["lookup_lock_holder"]
    ann_counts_by_art = mem_res["ann_counts_by_art"]
    active_steps_raw = mem_res["active_steps_raw"]
    step_state_by_child = mem_res["step_state_by_child"]
    member_steps_map = mem_res["member_steps_map"]
    rt_boot_epoch = mem_res["rt_boot_epoch"]
    members = mem_res["members"]

    art_res = _build_artifacts_slice(
        conn,
        wm=wm,
        sc_cache=sc_cache,
        art_cols=art_cols,
        target_scope_ids=target_scope_ids,
        target_marks=target_marks,
        scope_map=scope_map,
        root_scope=root_scope,
        role_label_by_session=role_label_by_session,
        tip_to_canonical=tip_to_canonical,
        lookup_lock_holder=lookup_lock_holder,
        ann_counts_by_art=ann_counts_by_art,
    )
    artifacts = art_res["artifacts"]
    artifacts_by_message_id = art_res["artifacts_by_message_id"]
    evidence_steps = art_res["evidence_steps"]
    verdict_steps = art_res["verdict_steps"]
    check_items_raw = art_res["check_items_raw"]
    checks_by_producer = art_res["checks_by_producer"]
    deliverables_by_producer = art_res["deliverables_by_producer"]
    research_notes_by_producer = art_res["research_notes_by_producer"]
    total_research_notes = art_res["total_research_notes"]
    verdict_outcomes_by_producer = art_res["verdict_outcomes_by_producer"]
    verdicts_list = art_res["verdicts_list"]
    latest_verdict_by_step = art_res["latest_verdict_by_step"]
    files_prose_map = art_res["files_prose_map"]
    failed_verdicts_total = art_res["failed_verdicts_total"]
    deliverable_cnt_by_step = art_res["deliverable_cnt_by_step"]
    raw_ev_cnt_by_step = art_res["raw_ev_cnt_by_step"]
    total_raw_evidence = art_res["total_raw_evidence"]

    steps = _build_steps_slice(
        now=now,
        is_all_scopes=is_all_scopes,
        active_steps_raw=active_steps_raw,
        scope_map=scope_map,
        root_scope=root_scope,
        child_scope_by_parent_step=child_scope_by_parent_step,
        steps_by_scope=steps_by_scope,
        subtree_cost=subtree_cost,
        role_label_by_session=role_label_by_session,
        latest_verdict_by_step=latest_verdict_by_step,
    )

    msg_res = _build_messages_slice(
        conn,
        wm=wm,
        sc_cache=sc_cache,
        msg_cols=msg_cols,
        target_scope_ids=target_scope_ids,
        target_marks=target_marks,
        scope_map=scope_map,
        root_scope=root_scope,
        bseq_by_id=bseq_by_id,
        resolve_identity=resolve_identity,
        artifacts_by_message_id=artifacts_by_message_id,
        eff_board_before=eff_board_before,
        eff_board_limit=eff_board_limit,
    )
    total_messages = msg_res["total_messages"]
    scope_msg_max = msg_res["scope_msg_max"]
    scope_bseq_max = msg_res["scope_bseq_max"]
    board_has_older = msg_res["board_has_older"]
    board_oldest_id = msg_res["board_oldest_id"]
    messages = msg_res["messages"]
    timeline_messages = msg_res["timeline_messages"]
    esc_messages = msg_res["esc_messages"]
    ctx_msg_count = msg_res["ctx_msg_count"]
    extra_pins_cached = msg_res["extra_pins_cached"]

    claims, claim_history = _build_claims_and_history_slice(
        conn,
        now=now,
        sc_cache=sc_cache,
        claims_wm_key=claims_wm_key,
        existing_tables=existing_tables,
        cols_map=cols_map,
        target_scope_ids=target_scope_ids,
        target_marks=target_marks,
        scope_map=scope_map,
        root_scope=root_scope,
        raw_active_claims=raw_active_claims,
        resolve_label=resolve_label,
    )

    ov_res = _build_overview_tasks_and_threads(
        active_row=active_row,
        root_scope=root_scope,
        active_scope_id=active_scope_id,
        is_all_scopes=is_all_scopes,
        all_scope_ids=all_scope_ids,
        children_by_parent=children_by_parent,
        scope_map=scope_map,
        steps_by_scope=steps_by_scope,
        steps=steps,
        members=members,
        evidence_steps=evidence_steps,
    )
    va = ov_res["va"]
    root_va = ov_res["root_va"]
    goal = ov_res["goal"]
    overview_tasks = ov_res["overview_tasks"]
    overview_threads = ov_res["overview_threads"]

    esc_res = _apply_escalations_cadence_and_mascot(
        conn,
        now=now,
        wm=wm,
        sc_cache=sc_cache,
        existing_tables=existing_tables,
        msg_cols=msg_cols,
        active_row=active_row,
        root_scope=root_scope,
        root_label=root_label,
        root_owner_aliases=root_owner_aliases,
        has_distinct_coord=has_distinct_coord,
        role_profile_by_session=role_profile_by_session,
        scope_map=scope_map,
        scope_cancelled=scope_cancelled,
        target_scope_ids=target_scope_ids,
        target_marks=target_marks,
        tip_to_canonical=tip_to_canonical,
        resolve_identity=resolve_identity,
        members=members,
        steps=steps,
        member_steps_map=member_steps_map,
        step_state_by_child=step_state_by_child,
        esc_messages=esc_messages,
        timeline_messages=timeline_messages,
        ctx_msg_count=ctx_msg_count,
        state_msg_ts=state_msg_ts,
        bin_start_ts=bin_start_ts,
        bin_end_ts=bin_end_ts,
        goal=goal,
        overview_tasks=overview_tasks,
    )
    closed = esc_res["closed"]
    root_closed = esc_res["root_closed"]
    human_escalations = esc_res["human_escalations"]
    internal_escalations = esc_res["internal_escalations"]
    escalations_resolved = esc_res["escalations_resolved"]
    pending_approvals_all = esc_res["pending_approvals_all"]
    pending_approvals_early = esc_res["pending_approvals_early"]
    needs_you = esc_res["needs_you"]
    goal_title = esc_res["goal_title"]
    goal_subtitle = esc_res["goal_subtitle"]
    cancelled_cnt = esc_res["cancelled_cnt"]
    summary_progress = esc_res["summary_progress"]

    active_domain_pack = _resolve_active_domain_pack(active_row, root_scope, goal)
    workstreams, coord_member, member_by_session = _build_workstreams_slice(
        members=members,
        steps=steps,
        messages=messages,
        raw_scopes=raw_scopes,
        scope_map=scope_map,
        root_scope=root_scope,
        active_row=active_row,
        active_scope_id=active_scope_id,
        is_all_scopes=is_all_scopes,
        scope_cancelled=scope_cancelled,
        root_owner=root_owner,
        steps_by_scope=steps_by_scope,
        step_by_id=step_by_id,
        active_domain_pack=active_domain_pack,
        deliverable_cnt_by_step=deliverable_cnt_by_step,
        raw_ev_cnt_by_step=raw_ev_cnt_by_step,
    )
    team_preview = _build_team_preview(members)
    deliverables, claims_summary, files_payload = _build_unified_files_slice(
        claims=claims,
        artifacts=artifacts,
        claim_history=claim_history,
        total_raw_evidence=total_raw_evidence,
        files_prose_map=files_prose_map,
        timeline_messages=timeline_messages,
        lookup_lock_holder=lookup_lock_holder,
        ann_counts_by_art=ann_counts_by_art,
    )
    bb_res = _build_blackboard_slice(
        conn,
        wm=wm,
        sc_cache=sc_cache,
        existing_tables=existing_tables,
        roster_cols=roster_cols,
        viewer=viewer,
        viewer_aliases=viewer_aliases,
        root_owner=root_owner,
        root_label=root_label,
        active_scope_id=active_scope_id,
        active_row=active_row,
        va=va,
        root_va=root_va,
        target_scope_ids=target_scope_ids,
        target_marks=target_marks,
        all_roster_rows=all_roster_rows,
        tip_to_canonical=tip_to_canonical,
        resolve_label=resolve_label,
        timeline_messages=timeline_messages,
        extra_pins_cached=extra_pins_cached,
        check_items_raw=check_items_raw,
        steps=steps,
        human_escalations=human_escalations,
        internal_escalations=internal_escalations,
        escalations_resolved=escalations_resolved,
    )
    bb_facts = bb_res["bb_facts"]
    bb_reviews = bb_res["bb_reviews"]
    bb_contracts = bb_res["bb_contracts"]
    bb_checks = bb_res["bb_checks"]
    blackboard_payload = bb_res["blackboard_payload"]

    overview = {
        "goal": goal,
        "goal_title": goal_title,
        "goal_subtitle": goal_subtitle,
        "vision_anchor": va or root_va,
        "scope_cancelled": scope_cancelled,
        "summary_progress": summary_progress,
        "workstreams": workstreams,
        "team_preview": team_preview,
        "claims_summary": claims_summary,
        "cache_hit_pct": cache_efficiency["cache_hit_pct"],
        "telemetry_summary": cache_efficiency,
        "tasks": overview_tasks,
        "threads": overview_threads,
        "needs_you": needs_you,
    }

    vb_res = _build_viewer_and_badges(
        conn,
        now=now,
        wm=wm,
        sc_cache=sc_cache,
        viewer=viewer,
        viewer_aliases=viewer_aliases,
        root_owner=root_owner,
        root_owner_aliases=root_owner_aliases,
        active_row=active_row,
        root_scope=root_scope,
        active_scope_id=active_scope_id,
        is_all_scopes=is_all_scopes,
        closed=closed,
        scope_cancelled=scope_cancelled,
        target_scope_ids=target_scope_ids,
        target_marks=target_marks,
        cursor_max_by_session=cursor_max_by_session,
        members=members,
        member_by_session=member_by_session,
        team_preview=team_preview,
        workstreams=workstreams,
        steps=steps,
        member_steps_map=member_steps_map,
        tip_to_canonical=tip_to_canonical,
        bb_reviews=bb_reviews,
        bb_contracts=bb_contracts,
        bb_facts=bb_facts,
        bb_checks=bb_checks,
        live_tool_stats=live_tool_stats,
        checks_by_producer=checks_by_producer,
        deliverables_by_producer=deliverables_by_producer,
        research_notes_by_producer=research_notes_by_producer,
        total_research_notes=total_research_notes,
        verdict_outcomes_by_producer=verdict_outcomes_by_producer,
        verdict_steps=verdict_steps,
        failed_verdicts_total=failed_verdicts_total,
        deliverables=deliverables,
        human_escalations=human_escalations,
        internal_escalations=internal_escalations,
        summary_progress=summary_progress,
        goal=goal,
        cache_efficiency=cache_efficiency,
    )
    eff_viewer = vb_res["eff_viewer"]
    is_primary = vb_res["is_primary"]
    viewer_role = vb_res["viewer_role"]
    viewer_unread = vb_res["viewer_unread"]
    viewer_last_read = vb_res["viewer_last_read"]
    members_active = vb_res["members_active"]
    members_pending = vb_res["members_pending"]
    run_status = vb_res["run_status"]
    overview["mission_phase"] = vb_res["mission_phase"]
    overview["swarm_badges"] = vb_res["swarm_badges"]
    waiting_steps = vb_res["waiting_steps"]
    need_decisions = vb_res["need_decisions"]
    metrics = vb_res["metrics"]

    graph_res = _build_graph_timeline_slice(
        now=now,
        closed=closed,
        root_closed=root_closed,
        scope_cancelled=scope_cancelled,
        root_cancelled=root_cancelled,
        root_owner=root_owner,
        root_label=root_label,
        root_scope=root_scope,
        active_row=active_row,
        coord_member=coord_member,
        workstreams=workstreams,
        members=members,
        steps=steps,
        overview_tasks=overview_tasks,
        summary_progress=summary_progress,
        cancelled_cnt=cancelled_cnt,
        needs_you=needs_you,
        last_msg_by_sender=last_msg_by_sender,
        session_tele=session_tele,
        tip_to_canonical=tip_to_canonical,
        step_names_by_id=step_names_by_id,
        timeline_messages=timeline_messages,
        resolve_label=resolve_label,
    )
    graph_payload = graph_res["graph_payload"]
    dep_edges = graph_res["dep_edges"]
    timeline_lanes = graph_res["timeline_lanes"]
    critical_path_steps = graph_res["critical_path_steps"]

    root_swarm_info = {
        "id": str(root_scope["root_swarm_id"]),
        "short": _short(str(root_scope["root_swarm_id"])),
        "owner": root_owner,
        "owner_short": _short(root_owner),
        "parent": root_owner,
        "parent_short": _short(root_owner),
    }

    campaign_summary, v19_meta, v20_meta = _build_governance_and_races_slice(
        conn,
        wm=wm,
        sc_cache=sc_cache,
        existing_tables=existing_tables,
        scope_cols=scope_cols,
        target_scope_ids=target_scope_ids,
        root_scope=root_scope,
        active_scope_id=active_scope_id,
        active_row=active_row,
        artifacts=artifacts,
        goal_text=str(overview.get("goal") or ""),
        db_key=db_key,
        db_ino=db_ino,
        pending_approvals_all=pending_approvals_all,
        steps=steps,
    )

    trimmed_artifacts = _trim_artifacts_for_payload(artifacts, max_evidence=30)
    plugin_ver = _resolve_plugin_version()
    orphaned_sessions = [m["session"] for m in members if m.get("orphaned")]
    stalled_sessions = [m["session"] for m in members if m.get("stalled")]
    eff_pending_approvals = pending_approvals_early if not (closed or root_closed) else list(v19_meta.get("pending_approvals") or [])

    watermark, eff_live_rev, slice_revs, rev = _compute_slice_revs(
        wm=wm,
        all_wm_tuple=all_wm_tuple,
        scope_msg_max=scope_msg_max,
        board_head_seq=board_head_seq,
        live_rev=live_rev,
        hub_rev=hub_rev,
        eff_board_before=eff_board_before,
        total_messages=total_messages,
        messages=messages,
        members=members,
        steps=steps,
        scopes_tree=scopes_tree,
        active_scope=active_scope,
        tree_counts=tree_counts,
        overview=overview,
        claims_summary=claims_summary,
        claim_history=claim_history,
        team_preview=team_preview,
        workstreams=workstreams,
        needs_you=needs_you,
        human_escalations=human_escalations,
        internal_escalations=internal_escalations,
        ui_prefs=ui_prefs,
        graph_payload=graph_payload,
        dep_edges=dep_edges,
        timeline_lanes=timeline_lanes,
        critical_path_steps=critical_path_steps,
        files_payload=files_payload,
        blackboard_payload=blackboard_payload,
        raw_live_activity=raw_live_activity,
        cache_efficiency=cache_efficiency,
        trimmed_artifacts=trimmed_artifacts,
        verdicts_list=verdicts_list,
        campaign_summary=campaign_summary,
        v19_meta=v19_meta,
        v20_meta=v20_meta,
        eff_pending_approvals=eff_pending_approvals,
    )

    # V25.8: logical capacity is process state, not a SQLite slice — the rev
    # hash keeps the panel in sync when only admission state changed.
    capacity_payload = _build_capacity_slice(root_swarm_id)
    slice_revs["capacity"] = _slice_hash(capacity_payload)

    payload_out = {
        "ok": True,
        "v": API_VERSION,
        "plugin_version": plugin_ver,
        "generated_at": now_iso(),
        "rev": rev,
        "live_rev": eff_live_rev,
        "slice_revs": slice_revs,
        "capacity": capacity_payload,
        "ui_prefs": ui_prefs,
        "campaign": campaign_summary,
        "domain_pack": v19_meta["domain_pack"],
        "audit_chain_status": v19_meta["audit_chain_status"],
        "pending_approvals": v19_meta["pending_approvals"],
        "merge_queue": v19_meta["merge_queue"],
        "race_groups": v19_meta["race_groups"],
        "paused_pods": v20_meta["paused_pods"],
        "playbook_stats": v20_meta["playbook_stats"],
        "root_swarm": root_swarm_info,
        "swarm": root_swarm_info,
        "active_scope": active_scope,
        "scopes_tree": scopes_tree,
        "overview": overview,
        "viewer": {
            "session": eff_viewer,
            "child": _short(eff_viewer),
            "role": viewer_role,
            "is_primary": is_primary,
            "is_coordinator": (not is_primary) and role_profile_by_session.get(eff_viewer, "").lower() in ("coordinator", "lead"),
            "unread": viewer_unread,
            "last_read": viewer_last_read,
        },
        "status": {
            "members_active": members_active,
            "members_total": len(members),
            "members_pending": members_pending,
            "head_seq": scope_bseq_max,
            "raw_head_seq": scope_msg_max,
            "board_head_seq": board_head_seq,
            "message_count": total_messages,
            "run_status": run_status,
            "closed": closed,
            "scope_cancelled": scope_cancelled,
            "closed_at": active_row.get("closed_ts"),
            "closed_by": active_row.get("closed_by"),
            "stalled": stalled_sessions,
            "orphaned": orphaned_sessions,
            "threads": {"total": len(overview_threads), "items": overview_threads},
        },
        "runtime_liveness": {
            "boot_epoch_id": rt_boot_epoch,
            "orphaned_count": len(orphaned_sessions),
            "orphaned_sessions": orphaned_sessions,
            "stalled_count": len(stalled_sessions),
            "stalled_sessions": stalled_sessions,
        },
        "counts": {
            "messages": total_messages,
            "members": len(members),
            "active": members_active,
            "pending": members_pending,
            "steps": len(steps),
            "claims": len(claims),
            "claim_history": len(claim_history),
            "verdicts": len(verdicts_list),
            "artifacts": len(trimmed_artifacts),
            "artifacts_total": len(artifacts),
            "threads": len(overview_threads),
        },
        "tree_counts": tree_counts,
        "members": members,
        "steps": steps,
        "messages": messages,
        "board_has_older": board_has_older,
        "board_oldest_id": board_oldest_id,
        "board_total": total_messages,
        "claims": claims,
        "claim_history": claim_history,
        "verdicts": verdicts_list,
        "artifacts": trimmed_artifacts,
        "files": files_payload,
        "blackboard": blackboard_payload,
        "awaiting": {
            "steps": waiting_steps,
            "escalations": need_decisions,
            "human_escalations": human_escalations,
            "internal_escalations": internal_escalations,
            "escalations_resolved": escalations_resolved,
            "pending_approvals": eff_pending_approvals,
            "needs_you": needs_you,
            "watchdog_muted": bool(active_row.get("watchdog_muted")),
            "total": 0 if (closed or root_closed) else (len(human_escalations) + len(eff_pending_approvals)),
        },
        "graph": graph_payload,
        "metrics": metrics,
        "head_seq": scope_bseq_max,
        "board_head_seq": board_head_seq,
        "raw_head_seq": scope_msg_max,
        "watermark": watermark,
    }

    if sc_cache is not None:
        streams_sig_store = tuple(
            (
                k,
                v.get("phase"),
                v.get("active_tool_name"),
                v.get("active_tool_kind"),
                len(v.get("active_tools") or {}),
                v.get("stream_gen"),
                v.get("seq"),
                v.get("iter_seq"),
            )
            for k, v in sorted(live_streams.items())
        )
        rt_sig_store = (
            str(rt_liveness.get("boot_epoch_id") or ""),
            tuple(sorted(str(x) for x in (rt_liveness.get("active_sessions") or ()) if x)),
            tuple(sorted(str(x) for x in (rt_liveness.get("subagent_registry_active") or ()) if x)),
        )
        ctx_key_store = (
            viewer_key,
            eff_board_before,
            eff_board_limit,
            live_rev,
            hub_rev,
            _slice_hash(raw_live_activity),
            streams_sig_store,
            _slice_hash(_live_telemetry_payloads(root_swarm_id)),
            state_db_sig,
            sidecar_sig,
            rt_sig_store,
            _slice_hash(ui_prefs),
        )
        sc_cache["_full_ts"] = now
        sc_cache["full_payload_slot"] = (
            all_wm_tuple,
            ctx_key_store,
            set(model_query_sessions),
            bool(any_roster_active or claims),
            payload_out,
        )

    return payload_out


def stream_payload(conn: Any, room: str, head: int | str) -> dict:
    """Counts for one SSE/WS frame — strictly read-only across the root swarm tree."""
    now = time.time()
    live_rev = get_live_rev()
    scope_rows = conn.execute(
        "SELECT scope_id FROM scopes WHERE root_swarm_id=?",
        (room,),
    ).fetchall()
    scope_ids = [str(r[0]) for r in scope_rows]
    if not scope_ids:
        counts = {"messages": 0, "members": 0, "active": 0, "claims": 0, "steps": 0, "artifacts": 0}
        return {
            "ok": True,
            "v": API_VERSION,
            "generated_at": now_iso(),
            "swarm": {"id": room, "short": _short(room)},
            "head": head,
            "head_seq": 0,
            "live_rev": live_rev,
            "rev": f"0:{live_rev}:{head}",
            "active": 0,
            "members": 0,
            "counts": counts,
        }
    marks = ",".join("?" * len(scope_ids))
    msg_cnt = int(conn.execute(f"SELECT COUNT(*) FROM messages WHERE scope_id IN ({marks})", scope_ids).fetchone()[0])
    total_members = int(conn.execute(f"SELECT COUNT(*) FROM roster WHERE scope_id IN ({marks})", scope_ids).fetchone()[0])
    active_members = int(
        conn.execute(f"SELECT COUNT(*) FROM roster WHERE scope_id IN ({marks}) AND state IN ('active','spawning')", scope_ids).fetchone()[0]
    )
    claims_cnt = int(
        conn.execute(f"SELECT COUNT(*) FROM claims WHERE scope_id IN ({marks}) AND expires_ts>?", (*scope_ids, now)).fetchone()[0]
    )
    steps_cnt = int(conn.execute(f"SELECT COUNT(*) FROM steps WHERE scope_id IN ({marks})", scope_ids).fetchone()[0])
    artifacts_cnt = int(conn.execute(f"SELECT COUNT(*) FROM artifacts WHERE scope_id IN ({marks})", scope_ids).fetchone()[0])
    bseq_head = board_head_seq_for_root(conn, room)
    counts = {
        "messages": msg_cnt,
        "members": total_members,
        "active": active_members,
        "claims": claims_cnt,
        "steps": steps_cnt,
        "artifacts": artifacts_cnt,
    }
    return {
        "ok": True,
        "v": API_VERSION,
        "plugin_version": _resolve_plugin_version(),
        "generated_at": now_iso(),
        "swarm": {"id": room, "short": _short(room)},
        "head": head,
        "head_seq": bseq_head,
        "live_rev": live_rev,
        "rev": f"{bseq_head}:{live_rev}:{head}",
        "active": active_members,
        "members": total_members,
        "counts": counts,
    }


def payload_for(
    conn: Any,
    swarm_ref: str = "",
    viewer: str = "",
    scope_id: str = "",
    owner: bool = False,
    board_before: int = 0,
    board_limit: int = BOARD_PAGE_LIMIT,
    stored_session: str = "",
    viewer_aliases: tuple[str, ...] | list[str] | set[str] | None = None,
) -> tuple[dict, bool]:
    """``(payload, refused)`` for one read — strictly scoped to ``viewer``."""
    del owner  # ownership/membership is enforced directly by resolve_room
    base_aliases = normalize_viewer_aliases(viewer, *(viewer_aliases or ()))
    if not base_aliases:
        return no_room(""), False
    who = base_aliases[0]
    verified_stored: list[str] = []
    for st_cand in normalize_viewer_aliases(stored_session):
        if st_cand in base_aliases:
            continue
        verified, conflict = _stored_session_relation(conn, who, st_cand)
        if conflict and not verified:
            return refused("stored_session belongs to another session"), True
        if verified:
            verified_stored.append(st_cand)
    aliases = normalize_viewer_aliases(*base_aliases, *verified_stored)
    room = resolve_room(conn, swarm_ref=swarm_ref, viewer=who, viewer_aliases=aliases)
    if not room:
        return no_room(who), False
    return state_payload(
        conn,
        room,
        viewer=who,
        scope_id=(scope_id or "").strip(),
        board_before=int(board_before or 0),
        board_limit=int(board_limit or BOARD_PAGE_LIMIT),
        viewer_aliases=aliases,
    ), False
