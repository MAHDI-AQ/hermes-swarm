"""Hive graph, mention arcs, timeline scrubber, critical path, and v19/v20 governance metadata."""

from __future__ import annotations

import re
from typing import Any

from .room_auth import (
    _hermes_home,
    _json_load,
    _load_sibling_mod,
    _plugin_modules,
)
from .labels import (
    _MENTION_RE,
    _clean_preview,
)
from .watermarks import _audit_verify_incremental
from .steps_overview import (
    _build_campaign_summary,
    _step_is_frozen,
)


def _topologies_module() -> Any:
    """Load ``_protocols.topologies`` (Wave 28.9A) in package or flat layout."""
    try:
        from .._protocols import topologies as _topo  # type: ignore[import-not-found]
        return _topo
    except Exception:
        pass
    try:
        from _protocols import topologies as _topo  # type: ignore[no-redef]
        return _topo
    except Exception:
        pass
    try:
        import importlib.util
        from pathlib import Path

        path = Path(__file__).resolve().parent.parent / "_protocols" / "topologies.py"
        spec = importlib.util.spec_from_file_location("_hermes_swarm_topologies_board", path)
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None


def _critical_step_weight(step: dict[str, Any]) -> float:
    """Agent-step weight for one DAG node (explicit field if present, else 1)."""
    for key in ("step_count", "agent_steps", "steps_count", "turns", "tool_calls"):
        try:
            val = float(step.get(key) or 0.0)
        except (TypeError, ValueError):
            val = 0.0
        if val > 0:
            return val
    return 1.0


def _scope_topology_mode(active_row: dict[str, Any], root_scope: dict[str, Any]) -> str:
    for row in (active_row, root_scope):
        lp = _json_load((row or {}).get("loop_spec_json"), {})
        if isinstance(lp, dict):
            for key in ("selected_topology", "topology", "orchestration_mode"):
                val = str(lp.get(key) or "").strip()
                if val and val != "auto":
                    return val
    return "auto"


def _critical_steps_telemetry(
    dag_steps: list[dict[str, Any]],
    dag_preds: dict[int, list[int]],
    mode: str,
) -> dict[str, Any]:
    """Compute CriticalSteps telemetry (critical_steps/total_steps/parallel_speedup_factor)."""
    nodes = [
        {
            "id": str(int(s["id"])),
            "role": str(s.get("role_profile") or s.get("role") or ""),
            "depends_on": [str(p) for p in dag_preds.get(int(s["id"]), [])],
        }
        for s in dag_steps
    ]
    counts = {str(int(s["id"])): _critical_step_weight(s) for s in dag_steps}
    topo = _topologies_module()
    if topo is not None:
        try:
            tele = dict(topo.compute_critical_telemetry({"nodes": nodes, "mode": mode}, step_counts=counts) or {})
            return {
                "mode": str(tele.get("mode") or mode),
                "critical_steps": float(tele.get("critical_steps") or 0.0),
                "total_steps": float(tele.get("total_steps") or 0.0),
                "parallel_speedup_factor": float(tele.get("parallel_speedup_factor") or 0.0),
                "critical_path": [str(x) for x in (tele.get("critical_path") or [])],
                "node_steps": dict(tele.get("node_steps") or {}),
            }
        except Exception:
            pass
    # Fail-safe fallback: unweighted longest path over the DAG.
    total = float(sum(counts.values()))
    order: list[int] = []
    indeg = {int(s["id"]): len(dag_preds.get(int(s["id"]), [])) for s in dag_steps}
    succ: dict[int, list[int]] = {int(s["id"]): [] for s in dag_steps}
    for sid, preds in dag_preds.items():
        for p in preds:
            if p in succ:
                succ[p].append(sid)
    queue = sorted([sid for sid, d in indeg.items() if d == 0])
    while queue:
        cur = queue.pop(0)
        order.append(cur)
        for nxt in succ.get(cur, []):
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                queue.append(nxt)
    dist: dict[int, float] = {}
    prev: dict[int, int | None] = {}
    for sid in order or [int(s["id"]) for s in dag_steps]:
        w = counts.get(str(sid), 1.0)
        best = 0.0
        best_p: int | None = None
        for p in dag_preds.get(sid, []):
            if dist.get(p, 0.0) > best:
                best = dist[p]
                best_p = p
        dist[sid] = best + w
        prev[sid] = best_p
    critical = max(dist.values()) if dist else 0.0
    path: list[str] = []
    if dist:
        cur_node: int | None = max(dist, key=lambda k: (dist[k], -k))
        seen: set[int] = set()
        while cur_node is not None and cur_node not in seen:
            seen.add(cur_node)
            path.append(str(cur_node))
            cur_node = prev.get(cur_node)
        path.reverse()
    speedup = (total / critical) if critical > 1e-9 else 0.0
    return {
        "mode": mode,
        "critical_steps": round(critical, 4),
        "total_steps": round(total, 4),
        "parallel_speedup_factor": round(speedup, 4),
        "critical_path": path,
        "node_steps": {k: round(v, 4) for k, v in counts.items()},
    }


def _build_v19_metadata(
    conn: Any,
    *,
    existing_tables: set[str],
    target_scope_ids: list[str],
    root_swarm_id: str,
    active_row: dict[str, Any],
    root_scope: dict[str, Any],
    goal_text: str,
    steps: list[dict[str, Any]],
    db_key: str | None = None,
    db_ino: int | None = None,
    pending_approvals_pre: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return lightweight v19 metadata (domain_pack, audit_chain_status, pending_approvals, merge_queue, race_groups)."""
    # 1. DomainPack
    raw_pack_id = str(active_row.get("domain_pack") or root_scope.get("domain_pack") or "").strip()
    dp_mod = _load_sibling_mod("domain_packs")
    pack_obj: dict[str, Any] = {}
    if dp_mod is not None:
        try:
            if raw_pack_id and hasattr(dp_mod, "get_domain_pack"):
                pack_obj = dp_mod.get_domain_pack(raw_pack_id) or {}
            if not pack_obj and hasattr(dp_mod, "auto_detect_domain_pack"):
                pack_obj = dp_mod.auto_detect_domain_pack(goal_text, domain_hint=raw_pack_id or None) or {}
        except Exception:
            pack_obj = {}
    if isinstance(pack_obj, dict) and pack_obj:
        raw_vocab = pack_obj.get("ui_vocabulary")
        vocab = (
            {str(k)[:48]: str(v)[:80] for k, v in list(raw_vocab.items())[:24]}
            if isinstance(raw_vocab, dict)
            else {}
        )
        domain_pack = {
            "id": str(pack_obj.get("id") or raw_pack_id or "software"),
            "label": str(pack_obj.get("label") or raw_pack_id or "Software Engineering"),
            "ui_vocabulary": vocab,
        }
    else:
        pid = raw_pack_id or "software"
        domain_pack = {
            "id": pid,
            "label": "Software Engineering" if pid == "software" else pid.replace(".", " ").title(),
            "ui_vocabulary": {},
        }

    # 2. Audit chain status (O(1) / O(delta) incremental verification on /state & /ws)
    audit_chain_status: dict[str, Any] = {"verified": True, "entries": 0, "anomalies": []}
    if "audit_chain" in existing_tables:
        try:
            audit_chain_status = _audit_verify_incremental(conn, db_key=db_key, db_ino=db_ino)
        except Exception:
            audit_chain_status = {"verified": False, "entries": 0, "anomalies": ["audit_verify_error"]}

    # 3. Pending approvals (Morning Approval Queue)
    scope_cands = list(dict.fromkeys(s for s in (*target_scope_ids, root_swarm_id) if s))
    marks = ",".join("?" * len(scope_cands)) if scope_cands else "?"
    pending_approvals: list[dict[str, Any]] = []
    if pending_approvals_pre is not None:
        pending_approvals = list(pending_approvals_pre)
    elif "pending_external_actions" in existing_tables and scope_cands:
        try:
            for pr in conn.execute(
                f"SELECT id, scope_id, epoch_num, actor_session, tool_name, args_sha256, tier, reason, status, created_ts "
                f"FROM pending_external_actions WHERE scope_id IN ({marks}) AND status='pending' "
                f"ORDER BY created_ts DESC, id DESC LIMIT 25",
                tuple(scope_cands),
            ).fetchall():
                pending_approvals.append(
                    {
                        "id": int(pr[0]),
                        "scope_id": str(pr[1] or ""),
                        "epoch_num": int(pr[2] or 0),
                        "actor_session": str(pr[3] or ""),
                        "tool_name": str(pr[4] or ""),
                        "args_sha256": str(pr[5] or ""),
                        "tier": int(pr[6] or 3),
                        "reason": _clean_preview(str(pr[7] or ""), 180),
                        "status": str(pr[8] or "pending"),
                        "created_ts": pr[9],
                    }
                )
        except Exception:
            pending_approvals = []

    # 4. Merge queue summary
    merge_queue: list[dict[str, Any]] = []
    if "merge_queue" in existing_tables and scope_cands:
        try:
            for mr in conn.execute(
                f"SELECT id, scope_id, step_id, lane_name, branch_name, base_sha, state, "
                f"conflict_files_json, resolution_summary, created_ts, updated_ts "
                f"FROM merge_queue WHERE scope_id IN ({marks}) ORDER BY id DESC LIMIT 25",
                tuple(scope_cands),
            ).fetchall():
                cfiles_raw = _json_load(mr[7], [])
                cfiles = [str(f)[:140] for f in cfiles_raw[:10]] if isinstance(cfiles_raw, list) else []
                merge_queue.append(
                    {
                        "id": int(mr[0]),
                        "scope_id": str(mr[1] or ""),
                        "step_id": int(mr[2] or 0),
                        "lane_name": str(mr[3] or ""),
                        "branch_name": str(mr[4] or ""),
                        "base_sha": str(mr[5] or ""),
                        "state": str(mr[6] or "queued"),
                        "conflict_files": cfiles,
                        "resolution_summary": _clean_preview(str(mr[8] or ""), 160),
                        "created_ts": mr[9],
                        "updated_ts": mr[10],
                    }
                )
        except Exception:
            merge_queue = []

    # 5. Race groups summary (derived from steps)
    rg_map: dict[str, dict[str, Any]] = {}
    for st in steps:
        rg = str(st.get("race_group") or "").strip()
        if not rg:
            continue
        grp = rg_map.get(rg)
        if grp is None:
            if len(rg_map) >= 20:
                continue
            grp = {
                "race_group": rg,
                "scope_id": str(st.get("scope_id") or ""),
                "candidates": [],
                "winner_step_id": None,
                "state": "pending",
            }
            rg_map[rg] = grp
        cand_state = str(st.get("state") or st.get("status") or "pending")
        sid_val = int(st.get("step_id") or 0)
        grp["candidates"].append(
            {
                "step_id": sid_val,
                "title": _clean_preview(str(st.get("title") or ""), 80),
                "state": cand_state,
                "child_session": str(st.get("child_session") or ""),
            }
        )
        if cand_state == "done" and grp["winner_step_id"] is None:
            grp["winner_step_id"] = sid_val
            grp["state"] = "decided"
        elif grp["state"] != "decided" and cand_state in ("running", "queued", "active", "review"):
            grp["state"] = "running"

    return {
        "domain_pack": domain_pack,
        "audit_chain_status": audit_chain_status,
        "pending_approvals": pending_approvals,
        "merge_queue": merge_queue,
        "race_groups": list(rg_map.values()),
    }


def _build_v20_metadata(
    conn: Any,
    *,
    active_scope_id: str,
    active_row: dict[str, Any],
    root_scope: dict[str, Any],
) -> dict[str, Any]:
    """Return lightweight v20 metadata (paused_pods[], playbook_stats) keeping overview < 70 KB."""
    bus_mod = _load_sibling_mod("bus")
    paused_pods: list[str] = []
    list_paused_fn = getattr(bus_mod, "pod_list_paused", None) if bus_mod is not None else None
    if callable(list_paused_fn):
        try:
            raw_p = list_paused_fn(conn, active_scope_id)
            if isinstance(raw_p, (list, tuple)):
                paused_pods = [str(p).strip()[:120] for p in raw_p if str(p).strip()][:50]
        except Exception:
            paused_pods = []
    else:
        raw_json = active_row.get("paused_pods_json") or root_scope.get("paused_pods_json") or "[]"
        parsed = _json_load(raw_json, [])
        if isinstance(parsed, list):
            paused_pods = [str(p).strip()[:120] for p in parsed if str(p).strip()][:50]

    # Filter out paused_pods belonging to terminal scopes/workstreams (TP8-04).
    _term_states = frozenset({"closed", "closing", "cancelled", "canceled"})
    if str(active_row.get("state") or "").lower() in _term_states or str(root_scope.get("state") or "").lower() in _term_states:
        paused_pods = []

    opt_in = False
    for plug_mod in _plugin_modules():
        try:
            cfg_fn = getattr(plug_mod, "get_runtime_config", None)
            if callable(cfg_fn):
                cfg = cfg_fn()
                if isinstance(cfg, dict) and "playbooks_opt_in" in cfg:
                    opt_in = bool(cfg.get("playbooks_opt_in", False))
                    break
            ctx = getattr(plug_mod, "_PLUGIN_CTX", None)
            if ctx is not None and hasattr(ctx, "get_config"):
                opt_in = bool(ctx.get_config("playbooks_opt_in", False))
                break
        except Exception:
            continue

    playbook_stats: dict[str, Any] = {
        "opt_in": opt_in,
        "active_rules": 0,
        "quarantined_rules": 0,
    }
    pb_mod = _load_sibling_mod("playbooks")
    if pb_mod is not None and hasattr(pb_mod, "playbook_stats"):
        try:
            pb_path = None
            resolver_fn = getattr(pb_mod, "resolve_playbooks_db_path", None)
            if callable(resolver_fn):
                pb_path = resolver_fn()
            if pb_path is None:
                pb_path = _hermes_home() / "plugin-data" / "swarm-bus" / "playbooks.db"
            if pb_path is not None and pb_path.is_file():
                st = pb_mod.playbook_stats(pb_path)
                if isinstance(st, dict):
                    playbook_stats["active_rules"] = int(st.get("active_rules") or 0)
                    playbook_stats["quarantined_rules"] = int(st.get("quarantined_rules") or 0)
        except Exception:
            pass

    return {
        "paused_pods": paused_pods,
        "playbook_stats": playbook_stats,
    }


def _build_graph_timeline_slice(
    *,
    now: float,
    closed: bool,
    root_closed: bool,
    scope_cancelled: bool,
    root_cancelled: bool,
    root_owner: str,
    root_label: str,
    root_scope: dict[str, Any],
    active_row: dict[str, Any],
    coord_member: dict[str, Any] | None,
    workstreams: list[dict[str, Any]],
    members: list[dict[str, Any]],
    steps: list[dict[str, Any]],
    overview_tasks: list[dict[str, Any]],
    summary_progress: dict[str, Any],
    cancelled_cnt: int,
    needs_you: bool,
    last_msg_by_sender: dict[str, tuple[int | None, str]],
    session_tele: dict[str, dict[str, Any]],
    tip_to_canonical: dict[str, str],
    step_names_by_id: dict[int, str],
    timeline_messages: list[dict[str, Any]],
    resolve_label: Any,
) -> dict[str, Any]:
    """Build Hive graph clusters/nodes/edges, mention arcs, timeline scrubber, and critical path."""
    # Graph payload (Hive clusters + Mentions arcs + Timeline scrubber)
    if coord_member:
        center_id = coord_member["session"]
        center_session = coord_member["session"]
        center_label = coord_member["name"]
        center_avatar = "coordinator"
        center_state = "cancelled" if (closed and scope_cancelled) else coord_member["state"]
    else:
        center_id = root_owner or "primary"
        center_session = root_owner
        center_label = root_label
        center_avatar = "primary"
        center_state = "cancelled" if (closed and scope_cancelled) else ("done" if closed else "active")

    graph_clusters = [
        {
            "id": w["id"],
            "title": w["title"],
            "state": w["state"],
            "done": w["done"],
            "cancelled": int(w.get("cancelled") or 0),
            "total": w["total"],
            "scope_cancelled": bool(w.get("scope_cancelled")),
            "scope_id": w["scope_id"],
            "member_ids": [ms for ms in w["member_sessions"] if ms != center_id],
            "step_ids": list(w["step_ids"]),
        }
        for w in workstreams
        if w.get("is_child_scope") or any(ms != center_id for ms in w["member_sessions"])
    ]

    cluster_for_member: dict[str, str] = {}
    for w in workstreams:
        for ms in w["member_sessions"]:
            cluster_for_member.setdefault(ms, w["id"])
    default_cluster_id = graph_clusters[0]["id"] if graph_clusters else "general"

    graph_nodes: list[dict[str, Any]] = []
    known_node_ids: set[str] = {center_id}
    if root_owner and root_owner != center_id:
        known_node_ids.add(root_owner)
        graph_nodes.append(
            {
                "id": root_owner,
                "session": root_owner,
                "label": root_label,
                "role_profile": "primary",
                "avatar_role": "primary",
                "cluster_id": "__authority__",
                "state": "retired" if root_closed else "active",
                "display_state": "retired" if root_closed else "working",
                "final_step_state": ("cancelled" if (root_closed and root_cancelled) else ("done" if root_closed else "active")),
                "activity_kind": ("done" if root_closed else ("blocked" if needs_you else "coordinating")),
                "activity_detail": ("Cancelled" if (root_closed and root_cancelled) else ("Completed" if root_closed else ("Needs human decision" if needs_you else "Directing swarm"))),
                "tool_name": "",
                "thinking_since_ts": None,
                "waiting_on_workers": [],
                "live_activity": None,
                "live_stream": None,
                "badges": [],
                "retired": root_closed,
                "retired_ts": root_scope.get("closed_ts"),
                "wake_count": 0,
                "waiting_on": "",
                "is_authority": True,
                "started_ts": root_scope.get("created_ts"),
                "ended_ts": root_scope.get("closed_ts") if root_closed else None,
                "last_seq": last_msg_by_sender.get(root_owner, (None, ""))[0],
                "telemetry": dict(session_tele.get(root_owner) or {"calls": 0, "tool_calls": 0, "tokens": 0, "cost_usd": 0.0}),
            }
        )
    elif root_owner:
        known_node_ids.add(root_owner)

    member_by_lower_name = {m["name"].lower(): m["session"] for m in members if m.get("name")}
    for m in members:
        if m["session"] == center_id:
            continue
        known_node_ids.add(m["session"])
        is_ret = m["group"] == "retired"
        is_settled = m["group"] in ("retired", "settled")
        ret_ts = m["stopped_ts"] if is_settled else None
        top_mem_step_id = int(
            (m.get("active_task") or {}).get("step_id")
            or ((m.get("task_history") or [{}])[0].get("step_id") or 0)
        )
        graph_nodes.append(
            {
                "id": m["session"],
                "session": m["session"],
                "label": m["name"],
                "role_profile": m["role_profile"],
                "avatar_role": m["avatar_role"],
                "cluster_id": cluster_for_member.get(m["session"], default_cluster_id),
                "state": m["state"],
                "display_state": m["display_state"],
                "triage_tier": m.get("triage_tier") or "standby",
                "dormant": m["state"] == "dormant",
                "final_step_state": m.get("final_step_state") or m["state"],
                "activity_kind": m.get("activity_kind") or "standby",
                "activity_detail": m.get("activity_detail") or "",
                "tool_name": m.get("tool_name") or "",
                "thinking_since_ts": m.get("thinking_since_ts"),
                "waiting_on_workers": list(m.get("waiting_on_workers") or ()),
                "live_activity": m.get("live_activity"),
                "live_stream": m.get("live_stream"),
                "badges": list(m.get("badges") or ()),
                "retired": is_ret,
                "retired_ts": ret_ts,
                "wake_count": m["wake_count"],
                "waiting_on": m["waiting_on"],
                "is_authority": False,
                "started_ts": m["started_ts"],
                "ended_ts": ret_ts,
                "last_seq": m["last_seq"],
                "step_id": top_mem_step_id,
                "telemetry": dict(m["telemetry"]),
            }
        )

    step_assignee_by_id = {
        s["id"]: tip_to_canonical.get(str(s["assignee"]), str(s["assignee"]))
        for s in steps
        if s.get("assignee")
    }
    step_map_by_id = {int(s["id"]): s for s in steps}
    dep_edges: list[dict[str, Any]] = []
    seen_dep_edges: set[tuple[str, str, int, int, str]] = set()
    for s in steps:
        to_sid_int = int(s["id"])
        to_sess = step_assignee_by_id.get(to_sid_int, "")
        for dep_sid_int, dep_kind in s.pop("_dep_edge_refs", ()):
            from_sess = step_assignee_by_id.get(dep_sid_int, "")
            dep_step = step_map_by_id.get(dep_sid_int)
            dep_status = str((dep_step or {}).get("status") or "").lower()
            dep_state = (
                "satisfied" if dep_status in ("done", "skipped") else (
                    "blocked" if dep_status in ("failed", "blocked") else "pending"
                )
            )
            dk = (from_sess, to_sess, dep_sid_int, to_sid_int, dep_kind)
            if dk in seen_dep_edges:
                continue
            seen_dep_edges.add(dk)
            dep_edges.append(
                {
                    "from_id": from_sess,
                    "to_id": to_sess,
                    "from_step_id": dep_sid_int,
                    "to_step_id": to_sid_int,
                    "from_label": step_names_by_id.get(dep_sid_int, f"step-{dep_sid_int}"),
                    "to_label": str(s.get("name") or f"step-{to_sid_int}"),
                    "kind": dep_kind,
                    "state": dep_state,
                }
            )
    timeline_events: list[dict[str, Any]] = []
    edge_agg: dict[tuple[str, str, str], dict[str, Any]] = {}
    for m in timeline_messages:
        from_id = m.get("sender_canonical") or m.get("sender_session") or center_id
        if from_id == "primary" and root_owner:
            from_id = root_owner
        from_label = m["sender_label"]
        raw_kind = str(m.get("kind") or "info")
        if raw_kind == "verdict":
            meta_v = m.get("verdict") or (m.get("meta") or {}).get("verdict") if isinstance(m.get("meta"), dict) else m.get("verdict")
            v_enum = str(meta_v or "").strip().upper()
            if v_enum:
                ev_kind = "verdict_pass" if v_enum == "PASS" else "verdict_fail"
            else:
                body_up = str(m.get("body") or "").strip().upper()
                first_line_up = body_up.splitlines()[0].strip() if body_up else ""
                m_vrd = re.match(r"^(?:VERDICT\s*:\s*)?(PASS|FAIL)(?:\s|$|[:.,;—–-])", first_line_up)
                ev_kind = (
                    "verdict_pass"
                    if (m_vrd and m_vrd.group(1) == "PASS" and not re.search(r"\bFAIL(?:ED|S|URE)?\b", first_line_up))
                    else "verdict_fail"
                )
        else:
            ev_kind = raw_kind

        step_target = int(m.get("verdict_of_step") or 0)
        to_ids: list[str] = []
        if step_target > 0 and step_target in step_assignee_by_id:
            to_ids.append(step_assignee_by_id[step_target])
        else:
            if m.get("to_canonical"):
                to_ids.append(str(m["to_canonical"]))
            if raw_kind == "need_decision" and not to_ids:
                to_ids.append(root_owner if (from_id == center_id and root_owner) else center_id)
            else:
                for mention in _MENTION_RE.findall(str(m.get("body") or "")):
                    ml = mention.lower()
                    if ml in member_by_lower_name:
                        to_ids.append(member_by_lower_name[ml])
                    elif ml in ("primary", "owner") and root_owner:
                        to_ids.append(root_owner)
                    elif ml == "coordinator":
                        to_ids.append(center_id)
        to_ids = list(dict.fromkeys(tid for tid in to_ids if tid))
        if not to_ids:
            to_ids = [center_id]
        to_labels = [resolve_label(tid) for tid in to_ids]
        to_id = to_ids[0]
        to_label = to_labels[0]

        timeline_events.append(
            {
                "seq": m["seq"],
                "ts": m["ts"],
                "from_id": from_id,
                "from_label": from_label,
                "to_id": to_id,
                "to_label": to_label,
                "to_ids": to_ids,
                "to_labels": to_labels,
                "kind": ev_kind,
                "audience": m.get("audience") or "",
                "step_id": step_target,
                "attachment_count": len(m.get("attachments") or ()),
                "summary": _clean_preview(m["body"], 120),
            }
        )
        for tid in to_ids:
            ek = (from_id, tid, ev_kind)
            if ek not in edge_agg:
                edge_agg[ek] = {"from_id": from_id, "to_id": tid, "kind": ev_kind, "count": 0, "last_seq": m["seq"]}
            edge_agg[ek]["count"] += 1
            edge_agg[ek]["last_seq"] = max(edge_agg[ek]["last_seq"], m["seq"])

    ev_timestamps = [float(ev["ts"]) for ev in timeline_events if ev.get("ts")]
    base_start_ts = min(ev_timestamps) if ev_timestamps else float(root_scope.get("created_ts") or 0.0)
    base_end_ts = max(ev_timestamps) if ev_timestamps else float(root_scope.get("closed_ts") or base_start_ts)
    if closed or root_closed:
        tl_end_ts = float(active_row.get("closed_ts") or root_scope.get("closed_ts") or base_end_ts or now)
    elif any(m["state"] == "active" for m in members) or any(s["status"] == "active" for s in steps):
        tl_end_ts = max(base_end_ts, now)
    else:
        max_m_end = max(
            (float(m.get("last_turn_end_ts") or m.get("stopped_ts") or m.get("last_seen_ts") or 0.0) for m in members),
            default=0.0,
        )
        tl_end_ts = max(base_end_ts, max_m_end)

    ev_by_step_last: dict[int, int] = {}
    ev_by_sender_ts: dict[str, list[tuple[float, int]]] = {}
    for ev in timeline_events:
        ev_seq = int(ev.get("seq") or 0)
        ev_st = int(ev.get("step_id") or 0)
        if ev_st > 0:
            ev_by_step_last[ev_st] = max(ev_by_step_last.get(ev_st, 0), ev_seq)
        ev_from = str(ev.get("from_id") or "")
        if ev_from and ev.get("ts") is not None:
            ev_by_sender_ts.setdefault(ev_from, []).append((float(ev["ts"]), ev_seq))

    steps_by_member_tl: dict[str, list[dict[str, Any]]] = {}
    for st in steps:
        if st.get("superseded"):
            continue
        asg_c = step_assignee_by_id.get(int(st["id"]), "")
        if asg_c:
            steps_by_member_tl.setdefault(asg_c, []).append(st)

    timeline_lanes: list[dict[str, Any]] = []
    span_timestamps: list[float] = []
    for m in members:
        m_sess = m["session"]
        m_steps_tl = sorted(
            [s for s in steps_by_member_tl.get(m_sess, ()) if s.get("started_ts") is not None],
            key=lambda s: (float(s["started_ts"]), int(s["id"])),
        )
        spans: list[dict[str, Any]] = []
        prev_end: float | None = None
        for s in m_steps_tl:
            s_start = float(s["started_ts"])
            raw_end = s.get("ended_ts")
            s_end = float(raw_end) if raw_end is not None else float(m.get("stopped_ts") if m["group"] == "retired" else tl_end_ts)
            if s_end < s_start:
                s_end = s_start
            if prev_end is not None and s_start - prev_end > 1.0:
                spans.append(
                    {
                        "kind": "waiting",
                        "start_ts": prev_end,
                        "end_ts": s_start,
                        "step_id": int(s["id"]),
                        "label": "Standby",
                        "handoff_seq": None,
                    }
                )
            st_raw = str(s.get("status") or "pending").lower()
            sp_kind = "blocked" if (st_raw in ("failed", "blocked") or _step_is_frozen(s)) else ("waiting" if st_raw == "waiting" else "active")
            h_seq: int | None = ev_by_step_last.get(int(s["id"]))
            if not h_seq:
                for ev_t, ev_q in ev_by_sender_ts.get(m_sess, ()):
                    if s_start - 2.0 <= ev_t <= s_end + 5.0:
                        h_seq = ev_q
            if not h_seq and s.get("ended_ts") is not None:
                h_seq = m.get("last_seq")
            spans.append(
                {
                    "kind": sp_kind,
                    "start_ts": s_start,
                    "end_ts": s_end,
                    "step_id": int(s["id"]),
                    "label": str(s.get("name") or s.get("goal") or s.get("friendly_role") or f"Task #{s['id']}")[:48],
                    "handoff_seq": h_seq,
                }
            )
            span_timestamps.extend((s_start, s_end))
            prev_end = max(prev_end or s_start, s_end)

        if not spans and m.get("started_ts") is not None:
            m_start = float(m["started_ts"])
            m_end = float(
                m.get("stopped_ts")
                or (m.get("last_turn_end_ts") if m["group"] != "team" or m["state"] == "waiting" else tl_end_ts)
                or tl_end_ts
                or m_start
            )
            if m_end < m_start:
                m_end = m_start
            m_kind = "blocked" if m["state"] == "error" else ("waiting" if m["state"] == "waiting" else "active")
            spans.append(
                {
                    "kind": m_kind,
                    "start_ts": m_start,
                    "end_ts": m_end,
                    "step_id": int((m.get("active_task") or {}).get("step_id") or 0),
                    "label": m.get("objective") or m["name"],
                    "handoff_seq": m.get("last_seq"),
                }
            )
            span_timestamps.extend((m_start, m_end))
        elif spans and m["state"] == "waiting" and m["group"] != "retired" and prev_end is not None and not (closed or root_closed):
            w_end = max(prev_end, tl_end_ts)
            if w_end - prev_end > 1.0:
                spans.append(
                    {
                        "kind": "waiting",
                        "start_ts": prev_end,
                        "end_ts": w_end,
                        "step_id": int((m.get("active_task") or {}).get("step_id") or 0),
                        "label": f"Waiting ({m['waiting_on']})" if m.get("waiting_on") else "Standby",
                        "handoff_seq": m.get("last_seq"),
                    }
                )
                span_timestamps.append(w_end)

        active_s = round(sum(max(0.0, float(sp["end_ts"]) - float(sp["start_ts"])) for sp in spans if sp["kind"] == "active"), 1)
        wait_s = round(sum(max(0.0, float(sp["end_ts"]) - float(sp["start_ts"])) for sp in spans if sp["kind"] in ("waiting", "blocked")), 1)
        timeline_lanes.append(
            {
                "session": m_sess,
                "label": m["name"],
                "avatar_role": m["avatar_role"],
                "role_profile": m["role_profile"],
                "state": m["state"],
                "display_state": m["display_state"],
                "spans": spans,
                "active_s": active_s,
                "wait_s": wait_s,
            }
        )

    # Critical path across non-superseded DAG steps (longest weighted duration path)
    dag_steps = [s for s in steps if not s.get("superseded")]
    dag_ids = {int(s["id"]) for s in dag_steps}
    step_weight: dict[int, float] = {}
    dag_preds: dict[int, list[int]] = {}
    dag_succs: dict[int, list[int]] = {sid_d: [] for sid_d in dag_ids}
    in_deg: dict[int, int] = {sid_d: 0 for sid_d in dag_ids}
    for s in dag_steps:
        sid_d = int(s["id"])
        if s.get("started_ts") is not None:
            e_t = float(s.get("ended_ts") or tl_end_ts or s["started_ts"])
            step_weight[sid_d] = max(1.0, e_t - float(s["started_ts"]))
        else:
            step_weight[sid_d] = 1.0
        valid_p = [int(p_id) for p_id in (s.get("depends_on") or ()) if int(p_id) in dag_ids and int(p_id) != sid_d]
        dag_preds[sid_d] = list(dict.fromkeys(valid_p))
        for p_id in dag_preds[sid_d]:
            dag_succs[p_id].append(sid_d)
            in_deg[sid_d] += 1

    q_cp = [sid_d for sid_d, deg in in_deg.items() if deg == 0]
    topo: list[int] = []
    while q_cp:
        cur_id = q_cp.pop(0)
        topo.append(cur_id)
        for nxt_id in dag_succs.get(cur_id, ()):
            in_deg[nxt_id] -= 1
            if in_deg[nxt_id] == 0:
                q_cp.append(nxt_id)
    if len(topo) < len(dag_ids):
        for sid_d in sorted(dag_ids):
            if sid_d not in topo:
                topo.append(sid_d)

    cp_dist: dict[int, float] = {}
    cp_prev: dict[int, int | None] = {}
    for sid_d in topo:
        best_p: int | None = None
        best_d = 0.0
        for p_id in dag_preds.get(sid_d, ()):
            if cp_dist.get(p_id, 0.0) > best_d:
                best_d = cp_dist[p_id]
                best_p = p_id
        cp_dist[sid_d] = best_d + step_weight[sid_d]
        cp_prev[sid_d] = best_p

    critical_path_steps: list[int] = []
    if cp_dist:
        tail_id = max(cp_dist, key=lambda k: (cp_dist[k], -k))
        seen_cp: set[int] = set()
        cur_cp: int | None = tail_id
        while cur_cp is not None and cur_cp not in seen_cp:
            seen_cp.add(cur_cp)
            critical_path_steps.append(cur_cp)
            cur_cp = cp_prev.get(cur_cp)
        critical_path_steps.reverse()

    # Wave 28.9B: CriticalSteps efficiency telemetry over the same step DAG.
    critical_steps_telemetry = _critical_steps_telemetry(
        dag_steps, dag_preds, _scope_topology_mode(active_row, root_scope)
    )
    critical_steps_val = float(critical_steps_telemetry.get("critical_steps") or 0.0)
    total_steps_val = float(critical_steps_telemetry.get("total_steps") or 0.0)
    parallel_speedup_factor = float(critical_steps_telemetry.get("parallel_speedup_factor") or 0.0)

    all_tl_ts = [*ev_timestamps, *span_timestamps]
    start_ts = min(all_tl_ts) if all_tl_ts else base_start_ts
    end_ts = max(all_tl_ts) if all_tl_ts else base_end_ts
    worker_tasks = [
        t for t in overview_tasks
        if not t.get("superseded") and not (coord_member and str(t.get("role_profile") or "").lower() == "coordinator")
    ]
    center_done = sum(1 for t in worker_tasks if t["state"] == "done") if worker_tasks else summary_progress["done"]
    center_cancelled = sum(1 for t in worker_tasks if t["state"] == "cancelled") if worker_tasks else cancelled_cnt
    center_total = len(worker_tasks) if worker_tasks else summary_progress["total"]
    center_tele = (
        dict(coord_member["telemetry"])
        if coord_member
        else dict(session_tele.get(root_owner) or {"calls": 0, "tool_calls": 0, "tokens": 0, "cost_usd": 0.0})
    )
    graph_payload = {
        "scope_cancelled": scope_cancelled,
        "summary": {
            "done": center_done,
            "cancelled": center_cancelled,
            "total": center_total,
            "scope_cancelled": scope_cancelled,
        },
        "center": {
            "id": center_id,
            "session": center_session,
            "label": center_label,
            "avatar_role": center_avatar,
            "done": center_done,
            "cancelled": center_cancelled,
            "total": center_total,
            "scope_cancelled": scope_cancelled,
            "state": center_state,
            "telemetry": center_tele,
        },
        "clusters": graph_clusters,
        "nodes": graph_nodes,
        "edges": list(edge_agg.values()),
        "dep_edges": dep_edges,
        "critical_steps": critical_steps_val,
        "total_steps": total_steps_val,
        "parallel_speedup_factor": parallel_speedup_factor,
        "critical_telemetry": critical_steps_telemetry,
        "timeline": {
            "total_posts": len(timeline_events),
            "start_ts": start_ts,
            "end_ts": end_ts,
            "span_seconds": max(0, int(float(end_ts or 0) - float(start_ts or 0))),
            "events": timeline_events,
            "lanes": timeline_lanes,
            "critical_path_steps": critical_path_steps,
            "critical_steps": critical_steps_val,
            "total_steps": total_steps_val,
            "parallel_speedup_factor": parallel_speedup_factor,
            "critical_telemetry": critical_steps_telemetry,
        },
    }
    return {
        "graph_payload": graph_payload,
        "dep_edges": dep_edges,
        "timeline_lanes": timeline_lanes,
        "critical_path_steps": critical_path_steps,
        "critical_telemetry": critical_steps_telemetry,
        "critical_steps": critical_steps_val,
        "total_steps": total_steps_val,
        "parallel_speedup_factor": parallel_speedup_factor,
    }


def _build_governance_and_races_slice(
    conn: Any,
    *,
    wm: dict[str, Any],
    sc_cache: dict[str, Any] | None,
    existing_tables: set[str],
    scope_cols: set[str],
    target_scope_ids: list[str],
    root_scope: dict[str, Any],
    active_scope_id: str,
    active_row: dict[str, Any],
    artifacts: list[dict[str, Any]],
    goal_text: str,
    db_key: str,
    db_ino: int,
    pending_approvals_all: list[dict[str, Any]],
    steps: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Build cached governance metadata (campaign, v19, v20) and live in-RAM race_groups."""
    # Governance slice (cached by (scopes, governance, artifacts); race_groups derived in-RAM from steps)
    gov_wm_key = (wm["scopes"], wm["governance"], wm["artifacts"], goal_text)
    gov_slot = sc_cache.get("governance_slot") if sc_cache is not None else None
    if gov_slot is not None and gov_slot[0] == gov_wm_key:
        campaign_summary, v19_core, v20_meta = gov_slot[1]
    else:
        campaign_summary = _build_campaign_summary(
            conn,
            existing_tables=existing_tables,
            scope_cols=scope_cols,
            target_scope_ids=target_scope_ids,
            root_swarm_id=str(root_scope["root_swarm_id"]),
            active_scope_id=active_scope_id,
            active_row=active_row,
            root_scope=root_scope,
            artifacts=artifacts,
        )
        v19_core = _build_v19_metadata(
            conn,
            existing_tables=existing_tables,
            target_scope_ids=target_scope_ids,
            root_swarm_id=str(root_scope["root_swarm_id"]),
            active_row=active_row,
            root_scope=root_scope,
            goal_text=goal_text,
            steps=[],
            db_key=db_key,
            db_ino=db_ino,
            pending_approvals_pre=pending_approvals_all,
        )
        v20_meta = _build_v20_metadata(
            conn,
            active_scope_id=active_scope_id,
            active_row=active_row,
            root_scope=root_scope,
        )
        if sc_cache is not None:
            sc_cache["governance_slot"] = (gov_wm_key, (campaign_summary, v19_core, v20_meta))

    # Derive race_groups cleanly in-RAM from current steps (0 SQL)
    rg_map_live: dict[str, dict[str, Any]] = {}
    for st in steps:
        rg = str(st.get("race_group") or "").strip()
        if not rg:
            continue
        grp = rg_map_live.get(rg)
        if grp is None:
            if len(rg_map_live) >= 20:
                continue
            grp = {
                "race_group": rg,
                "scope_id": str(st.get("scope_id") or ""),
                "candidates": [],
                "winner_step_id": None,
                "state": "pending",
            }
            rg_map_live[rg] = grp
        cand_state = str(st.get("state") or st.get("status") or "pending")
        sid_val = int(st.get("step_id") or 0)
        grp["candidates"].append(
            {
                "step_id": sid_val,
                "title": _clean_preview(str(st.get("title") or st.get("name") or ""), 80),
                "state": cand_state,
                "child_session": str(st.get("child_session") or st.get("assignee") or ""),
            }
        )
        if cand_state == "done" and grp["winner_step_id"] is None:
            grp["winner_step_id"] = sid_val
            grp["state"] = "decided"
        elif grp["state"] != "decided" and cand_state in ("running", "queued", "active", "review"):
            grp["state"] = "running"
    v19_meta = {**v19_core, "race_groups": list(rg_map_live.values())}
    return campaign_summary, v19_meta, v20_meta
