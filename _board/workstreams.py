"""Workstream classification, domain pack titles, overview tasks/threads, and workstream clustering."""

from __future__ import annotations

import re
from typing import Any

from .room_auth import _load_sibling_mod
from .labels import (
    _MENTION_RE,
    _clean_preview,
    _friendly_role_label,
    _is_coordinator_role,
    _normalize_thread_state,
)
from .steps_overview import (
    _is_ignored_stopped_step,
    _is_scope_cancelled,
    _step_counts_honest,
    _step_is_frozen,
    _step_is_superseded,
    _step_to_overview_state,
)

_ROLE_TO_WORKSTREAM: dict[str, str] = {
    "verifier": "verification",
    "auditor": "verification",
    "breaker": "verification",
    "security": "verification",
    "critic": "verification",
    "documenter": "docs",
    "librarian": "docs",
    "secretary": "docs",
    "editor": "docs",
    "designer": "ui",
    "briefer": "research",
    "architect": "research",
    "strategist": "research",
    "researcher": "research",
    "planner": "research",
    "analyst": "research",
    "synthesizer": "research",
    "refinery": "integration",
    "chore": "integration",
    "devops": "integration",
    "perf": "integration",
}

_DEFAULT_WORKSTREAM_TITLES: dict[str, str] = {
    "research": "Research & Planning",
    "core": "Core & Logic",
    "ui": "UI & Design",
    "docs": "Docs & Knowledge",
    "verification": "Verification & QA",
    "integration": "Integration & Ops",
    "general": "General",
}

_WORKSTREAM_TAG_ALIASES: dict[str, str] = {
    "research": "research",
    "planning": "research",
    "spec": "research",
    "specs": "research",
    "discovery": "research",
    "architecture": "research",
    "analysis": "research",
    "core": "core",
    "logic": "core",
    "engine": "core",
    "storage": "core",
    "backend": "core",
    "ui": "ui",
    "design": "ui",
    "ux": "ui",
    "frontend": "ui",
    "visual": "ui",
    "visuals": "ui",
    "docs": "docs",
    "documentation": "docs",
    "knowledge": "docs",
    "writing": "docs",
    "verification": "verification",
    "qa": "verification",
    "test": "verification",
    "tests": "verification",
    "audit": "verification",
    "review": "verification",
    "integration": "integration",
    "ops": "integration",
    "devops": "integration",
    "chore": "integration",
    "cli": "integration",
    "api": "integration",
    "general": "general",
}

_NAME_TOKEN_WORKSTREAM: dict[str, str] = {
    "sim": "core",
    "physics": "core",
    "engine": "core",
    "core": "core",
    "logic": "core",
    "storage": "core",
    "store": "core",
    "db": "core",
    "sqlite": "core",
    "schema": "core",
    "backend": "core",
    "render": "ui",
    "renderer": "ui",
    "canvas": "ui",
    "ui": "ui",
    "ux": "ui",
    "frontend": "ui",
    "visual": "ui",
    "visuals": "ui",
    "layout": "ui",
    "theme": "ui",
    "wiring": "integration",
    "glue": "integration",
    "audio": "integration",
    "cli": "integration",
    "api": "integration",
    "hook": "integration",
    "hooks": "integration",
    "bridge": "integration",
    "ops": "integration",
    "deploy": "integration",
    "ci": "integration",
    "doc": "docs",
    "docs": "docs",
    "readme": "docs",
    "guide": "docs",
    "qa": "verification",
    "test": "verification",
    "tests": "verification",
    "verify": "verification",
    "audit": "verification",
    "review": "verification",
    "spec": "research",
    "plan": "research",
    "research": "research",
}


def _resolve_active_domain_pack(
    active_row: dict[str, Any] | None,
    root_scope: dict[str, Any] | None,
    goal_text: str,
) -> dict[str, Any]:
    ar = active_row or {}
    rs = root_scope or {}
    raw_pack_id = str(ar.get("domain_pack") or rs.get("domain_pack") or "").strip()
    dp_mod = _load_sibling_mod("domain_packs")
    if dp_mod is None:
        return {}
    try:
        if raw_pack_id and hasattr(dp_mod, "get_domain_pack"):
            pack = dp_mod.get_domain_pack(raw_pack_id)
            if isinstance(pack, dict) and pack:
                return pack
        if hasattr(dp_mod, "auto_detect_domain_pack"):
            pack = dp_mod.auto_detect_domain_pack(goal_text, domain_hint=raw_pack_id or None)
            if isinstance(pack, dict) and pack:
                return pack
    except Exception:
        pass
    return {}


def _domain_workstream_title(bucket_id: str, domain_pack: dict[str, Any] | None = None) -> str:
    """Resolve workstream bucket title using active ``domain_packs.py`` vocabulary when non-software."""
    if isinstance(domain_pack, dict) and str(domain_pack.get("id") or "software") != "software":
        vocab = domain_pack.get("ui_vocabulary")
        if isinstance(vocab, dict):
            if bucket_id == "verification" and vocab.get("checks"):
                return str(vocab["checks"])[:48]
            if bucket_id == "docs" and vocab.get("deliverables"):
                return str(vocab["deliverables"])[:48]
            if bucket_id == "core" and vocab.get("files"):
                return str(vocab["files"])[:48]
    return _DEFAULT_WORKSTREAM_TITLES.get(bucket_id, bucket_id.replace("-", " ").title())


def _normalize_explicit_workstream(tag: str, domain_pack: dict[str, Any] | None = None) -> tuple[str, str]:
    raw = str(tag or "").strip()
    if not raw:
        return "", ""
    low = raw.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", low).strip("-") or "custom"
    canonical = _WORKSTREAM_TAG_ALIASES.get(low) or _WORKSTREAM_TAG_ALIASES.get(slug)
    if canonical:
        return canonical, _domain_workstream_title(canonical, domain_pack)
    return slug, raw


def _classify_workstream(step: dict[str, Any], domain_pack: dict[str, Any] | None = None) -> tuple[str, str]:
    """Classify a step into a workstream strictly via explicit tag, role profile, or DomainPack vocabulary."""
    wp = step.get("work_packet") if isinstance(step.get("work_packet"), dict) else {}
    for raw_tag in (
        step.get("workstream"),
        step.get("domain"),
        step.get("group"),
        wp.get("workstream"),
        wp.get("domain"),
        wp.get("group"),
    ):
        if raw_tag:
            bid, btitle = _normalize_explicit_workstream(str(raw_tag), domain_pack=domain_pack)
            if bid:
                return bid, btitle

    prof = str(step.get("role_profile") or "").strip().lower()
    if prof in _ROLE_TO_WORKSTREAM:
        bid = _ROLE_TO_WORKSTREAM[prof]
        return bid, _domain_workstream_title(bid, domain_pack)

    name_tokens = [tok for tok in re.split(r"[^a-z0-9]+", str(step.get("name") or "").lower()) if tok]
    for tok in name_tokens:
        if tok in _NAME_TOKEN_WORKSTREAM:
            bid = _NAME_TOKEN_WORKSTREAM[tok]
            return bid, _domain_workstream_title(bid, domain_pack)

    if isinstance(domain_pack, dict):
        recommended = {str(r).strip().lower() for r in (domain_pack.get("recommended_roles") or ())}
        if prof and prof in recommended:
            return "core", _domain_workstream_title("core", domain_pack)

    if prof in ("coder", "debugger"):
        return "core", _domain_workstream_title("core", domain_pack)
    return "general", _domain_workstream_title("general", domain_pack)


_TERMINAL_SCOPE_STATES = frozenset({"closed", "closing", "cancelled", "canceled"})


def _ws_stop_reason(steps_list: list[dict[str, Any]]) -> str:
    for st in steps_list or ():
        if st.get("superseded"):
            continue
        if str(st.get("status") or "").lower() in ("failed", "blocked", "skipped", "cancelled", "canceled"):
            sr = str(st.get("stop_reason") or "").strip()
            if sr:
                return sr
    return ""


def _summarize_ws_state(
    ws_steps: list[dict[str, Any]],
    ws_members: list[dict[str, Any]] | None = None,
    *,
    scope_cancelled: bool = False,
) -> tuple[str, bool, int]:
    """Compute honest live-first ``(state, has_issues, issue_count)`` for one workstream."""
    live_mems = [
        m for m in (ws_members or ())
        if isinstance(m, dict) and str(m.get("group") or "") not in ("retired", "settled")
    ]
    has_active_member = any(str(m.get("state") or "").lower() in ("active", "spawning") for m in live_mems)
    has_waiting_member = any(str(m.get("state") or "").lower() in ("waiting", "idle", "sleeping") for m in live_mems)

    live_steps = [s for s in (ws_steps or ()) if not _is_ignored_stopped_step(s, scope_cancelled)]
    issue_step_assignees: set[str] = set()
    issue_step_cnt = 0
    truly_blocked = False
    for s in live_steps:
        raw_st = str(s.get("status") or "pending").lower()
        is_froz = _step_is_frozen(s)
        if raw_st in ("failed", "blocked") or is_froz:
            issue_step_cnt += 1
            asg = str(s.get("assignee") or s.get("child_session") or "")
            if asg:
                issue_step_assignees.add(asg)
            att = int(s.get("attempt") or 1)
            max_att = int(s.get("max_attempts") or 2)
            if raw_st == "blocked" or is_froz or att >= max_att:
                truly_blocked = True

    extra_err_mems = sum(
        1
        for m in live_mems
        if (str(m.get("state") or "").lower() == "error" or str(m.get("display_state") or "") == "waiting_escalation")
        and str(m.get("session") or "") not in issue_step_assignees
    )
    issue_count = issue_step_cnt + extra_err_mems
    has_issues = issue_count > 0

    if not ws_steps and not live_mems:
        return "queued", False, 0

    mapped = [_step_to_overview_state(s) for s in live_steps]
    any_step_raw_active = any(str(s.get("status") or "").lower() == "active" for s in live_steps)

    # Honest live-first precedence: active > review > blocked > waiting > cancelled > done > queued
    if has_active_member or "active" in mapped or (ws_members is not None and any_step_raw_active):
        return "active", has_issues, issue_count
    if "review" in mapped:
        return "review", has_issues, issue_count
    if truly_blocked or "blocked" in mapped or extra_err_mems > 0:
        return "blocked", has_issues, issue_count
    if "waiting" in mapped or has_waiting_member:
        return "waiting", has_issues, issue_count
    if live_steps and any(st == "cancelled" for st in mapped) and all(st in ("done", "cancelled") for st in mapped):
        has_done = any(st == "done" for st in mapped)
        has_explicit_cancel = any(str(s.get("status") or "").lower() in ("cancelled", "canceled") for s in live_steps)
        if scope_cancelled or not has_done or has_explicit_cancel:
            return "cancelled", has_issues, issue_count
        return "done", has_issues, issue_count
    if not live_steps or all(st == "done" for st in mapped):
        return "done", has_issues, issue_count
    return "queued", has_issues, issue_count


def _aggregate_ws_state(
    ws_steps: list[dict[str, Any]],
    ws_members: list[dict[str, Any]] | None = None,
) -> str:
    return _summarize_ws_state(ws_steps, ws_members)[0]


def _build_overview_tasks_and_threads(
    *,
    active_row: dict[str, Any],
    root_scope: dict[str, Any],
    active_scope_id: str,
    is_all_scopes: bool,
    all_scope_ids: list[str],
    children_by_parent: dict[str, list[str]],
    scope_map: dict[str, dict[str, Any]],
    steps_by_scope: dict[str, list[dict[str, Any]]],
    steps: list[dict[str, Any]],
    members: list[dict[str, Any]],
    evidence_steps: set[int],
) -> dict[str, Any]:
    """Build deterministic overview goal, tasks, planned tasks, and threads."""
    # Deterministic overview (zero LLM calls)
    va = active_row["vision_anchor"] if isinstance(active_row["vision_anchor"], dict) else {}
    root_va = root_scope["vision_anchor"] if isinstance(root_scope["vision_anchor"], dict) else {}
    plan = active_row["plan"] if isinstance(active_row["plan"], dict) else {}
    root_plan = root_scope["plan"] if isinstance(root_scope["plan"], dict) else {}
    goal = str(
        va.get("goal")
        or va.get("objective")
        or plan.get("goal")
        or plan.get("objective")
        or root_va.get("goal")
        or root_va.get("objective")
        or root_plan.get("goal")
        or root_plan.get("objective")
        or active_row.get("summary")
        or ""
    )

    overview_tasks: list[dict[str, Any]] = []
    for st in steps:
        ov_state = _step_to_overview_state(st, has_evidence=(st["id"] in evidence_steps))
        overview_tasks.append(
            {
                "id": st["id"],
                "scope_id": st["scope_id"],
                "scope_label": st["scope_label"],
                "title": st["name"] or st["goal"] or st.get("friendly_role") or f"Task #{st['id']}",
                "goal": _clean_preview(st["goal"], 240),
                "state": ov_state,
                "raw_status": str(st.get("status") or "pending").lower(),
                "superseded": bool(st.get("superseded")),
                "role_profile": st["role_profile"],
                "friendly_role": st.get("friendly_role") or _friendly_role_label(st.get("role_profile")),
                "workstream": str(st.get("workstream") or ""),
                "attempt": st["attempt"],
                "max_attempts": st["max_attempts"],
                "child_scope_id": st["child_scope_id"],
                "sub_progress": st["sub_progress"],
            }
        )

    # Planned tasks in plan_json not yet materialized as steps
    existing_step_names = {str(st["name"]).lower() for st in steps if st.get("name")}
    raw_plan_tasks = plan.get("tasks") or plan.get("steps") or []
    if isinstance(raw_plan_tasks, list):
        for idx, pt in enumerate(raw_plan_tasks):
            if isinstance(pt, dict):
                title = str(pt.get("name") or pt.get("title") or pt.get("role") or f"task-{idx + 1}")
                if title.lower() in existing_step_names:
                    continue
                overview_tasks.append(
                    {
                        "id": pt.get("id") or f"plan-{idx + 1}",
                        "title": title,
                        "goal": str(pt.get("goal") or pt.get("objective") or ""),
                        "state": _normalize_thread_state(str(pt.get("state") or pt.get("status") or "queued")),
                        "role_profile": str(pt.get("role_profile") or ""),
                        "attempt": 1,
                        "max_attempts": int(pt.get("max_attempts") or 2),
                        "child_scope_id": None,
                        "sub_progress": None,
                    }
                )

    overview_threads: list[dict[str, Any]] = []
    raw_threads = plan.get("threads")
    if isinstance(raw_threads, list) and raw_threads:
        for idx, th in enumerate(raw_threads):
            if isinstance(th, dict):
                overview_threads.append(
                    {
                        "id": str(th.get("thread_id") or th.get("id") or f"thread-{idx + 1}"),
                        "title": str(th.get("title") or th.get("name") or th.get("id") or ""),
                        "state": _normalize_thread_state(str(th.get("state") or "queued")),
                        "owner": str(th.get("owner") or ""),
                        "scope_id": str(th.get("scope_id") or active_scope_id),
                    }
                )
    else:
        # Derive threads deterministically from child scopes + steps
        thread_scopes = (
            [cs_id for cs_id in all_scope_ids if cs_id != str(root_scope["scope_id"])]
            if is_all_scopes
            else children_by_parent.get(active_scope_id, [])
        )
        for cs_id in thread_scopes:
            cs = scope_map.get(cs_id)
            if not cs:
                continue
            cs_steps = steps_by_scope.get(cs_id, [])
            cs_mems = [m for m in members if m.get("scope_id") == cs_id]
            cs_is_canc = _is_scope_cancelled(cs)
            cs_done_t, cs_canc_t, cs_tot_t = _step_counts_honest(cs_steps, scope_cancelled=cs_is_canc)
            if str(cs.get("state") or "").lower() in _TERMINAL_SCOPE_STATES:
                t_state = "cancelled" if (cs_is_canc or (cs_canc_t > 0 and cs_done_t < cs_tot_t)) else "done"
            else:
                t_state = _aggregate_ws_state(cs_steps, cs_mems)
            overview_threads.append(
                {
                    "id": cs_id,
                    "title": cs["label"],
                    "state": t_state,
                    "owner": str(cs.get("owner_session") or ""),
                    "scope_id": cs_id,
                    "done": cs_done_t,
                    "cancelled": cs_canc_t,
                    "total": cs_tot_t,
                }
            )
        if not overview_threads or is_all_scopes:
            for st in steps:
                if is_all_scopes and st["child_scope_id"]:
                    continue
                overview_threads.append(
                    {
                        "id": f"step-{st['id']}",
                        "title": st["name"] or st["goal"] or st.get("friendly_role") or f"Task #{st['id']}",
                        "state": _step_to_overview_state(st, has_evidence=(st["id"] in evidence_steps)),
                        "owner": st["assignee_label"] or st["assignee"],
                        "scope_id": st["scope_id"],
                        "scope_label": st["scope_label"],
                    }
                )
    return {
        "va": va,
        "root_va": root_va,
        "plan": plan,
        "root_plan": root_plan,
        "goal": goal,
        "overview_tasks": overview_tasks,
        "overview_threads": overview_threads,
    }


def _build_workstreams_slice(
    *,
    members: list[dict[str, Any]],
    steps: list[dict[str, Any]],
    messages: list[dict[str, Any]],
    raw_scopes: list[dict[str, Any]],
    scope_map: dict[str, dict[str, Any]],
    root_scope: dict[str, Any],
    active_row: dict[str, Any],
    active_scope_id: str,
    is_all_scopes: bool,
    scope_cancelled: bool,
    root_owner: str,
    steps_by_scope: dict[str, list[dict[str, Any]]],
    step_by_id: dict[int, dict[str, Any]],
    active_domain_pack: Any,
    deliverable_cnt_by_step: dict[int, int],
    raw_ev_cnt_by_step: dict[int, int],
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, dict[str, dict[str, Any]]]:
    """Build grouped workstreams, tag members/messages with workstream_ids, and return coordinator ref."""
    # Build grouped workstreams (2-6 clusters); artifact counts per step come from artifacts_slot

    coord_member = next(
        (m for m in members if m["avatar_role"] == "coordinator" and m["group"] != "retired"),
        None,
    ) or next((m for m in members if m["avatar_role"] == "coordinator"), None)
    center_assignee = coord_member["session"] if coord_member else ""
    member_by_session = {m["session"]: m for m in members}
    member_by_lower_name_ws = {m["name"].lower(): m["session"] for m in members if m.get("name")}

    def _enrich_workstream(ws_steps: list[dict[str, Any]], raw_member_sids: list[str]) -> tuple[list[str], list[dict[str, Any]], dict[str, Any], dict[str, Any] | None]:
        resolved_sids = list(raw_member_sids)
        for st_x in ws_steps:
            if not (st_x.get("assignee") or st_x.get("child_session")):
                nm_k = str(st_x.get("name") or "").strip().lower()
                if nm_k and nm_k in member_by_lower_name_ws:
                    resolved_sids.append(member_by_lower_name_ws[nm_k])
        dedup_sids = list(dict.fromkeys(s for s in resolved_sids if s))
        ws_members: list[dict[str, Any]] = []
        tot_calls = 0
        tot_tools = 0
        tot_tok = 0
        tot_cost = 0.0
        best_act: dict[str, Any] | None = None
        for ms in dedup_sids:
            mm = member_by_session.get(ms)
            if not mm:
                continue
            w_lbl = str(mm.get("waiting_on") or "").lstrip("@")
            m_act = mm.get("live_activity")
            ws_members.append(
                {
                    "session": ms,
                    "name": mm["name"],
                    "avatar_role": mm["avatar_role"],
                    "state": mm["state"],
                    "display_state": mm["display_state"],
                    "triage_tier": mm.get("triage_tier") or "standby",
                    "waiting_on_label": w_lbl,
                    "waiting_on_workers": list(mm.get("waiting_on_workers") or ()),
                    "activity_kind": mm.get("activity_kind") or "standby",
                    "activity_detail": mm.get("activity_detail") or "",
                    "tool_name": mm.get("tool_name") or "",
                    "thinking_since_ts": mm.get("thinking_since_ts"),
                    "badges": list(mm.get("badges") or ()),
                    "live_activity": m_act,
                }
            )
            mt = mm.get("telemetry") or {}
            tot_calls += int(mt.get("calls") or 0)
            tot_tools += int(mt.get("tool_calls") or 0)
            tot_tok += int(mt.get("tokens") or 0)
            tot_cost += float(mt.get("cost_usd") or 0.0)
            if m_act is not None:
                if best_act is None or (best_act.get("kind") == "thinking" and m_act.get("kind") != "thinking"):
                    best_act = m_act
        ws_tele = {
            "calls": tot_calls,
            "tool_calls": tot_tools,
            "tokens": tot_tok,
            "cost_usd": round(tot_cost, 4),
        }
        return dedup_sids, ws_members, ws_tele, best_act

    scope_worker_sids: dict[str, list[str]] = {}
    for m in members:
        if not _is_coordinator_role(str(m.get("role_profile") or "")) and m["session"] not in (center_assignee, root_owner):
            scope_worker_sids.setdefault(str(m["scope_id"]), []).append(m["session"])

    child_scopes = [sc for sc in raw_scopes if int(sc.get("depth") or 0) >= 1]
    workstreams: list[dict[str, Any]] = []
    if len(child_scopes) >= 2 and (is_all_scopes or active_scope_id == str(root_scope["scope_id"])):
        for cs in child_scopes:
            cs_id = str(cs["scope_id"])
            cs_steps = [s for s in steps if s["scope_id"] == cs_id] or [
                {
                    "id": int(x["step_id"]),
                    "name": str(x.get("name") or ""),
                    "role_profile": str(x.get("role_profile") or ""),
                    "status": str(x.get("status") or "pending"),
                    "superseded": bool(x.get("superseded")),
                    "work_packet": x.get("work_packet"),
                    "work_packet_json": x.get("work_packet_json"),
                    "escalation_json": x.get("escalation_json"),
                    "attempt": int(x.get("attempt") or 1),
                    "max_attempts": int(x.get("max_attempts") or 2),
                    "assignee": str(x.get("child_session") or ""),
                    "goal": "",
                }
                for x in steps_by_scope.get(cs_id, [])
            ]
            cs_is_cancelled = _is_scope_cancelled(cs)
            done_n, cancelled_n, tot_n = _step_counts_honest(cs_steps, scope_cancelled=cs_is_cancelled)
            s_ids = [int(x["id"]) for x in cs_steps]
            m_sids, ws_members, ws_tele, ws_act = _enrich_workstream(
                cs_steps,
                list(
                    dict.fromkeys(
                        [
                            *[str(x.get("assignee") or "") for x in cs_steps if x.get("assignee")],
                            *scope_worker_sids.get(cs_id, ()),
                        ]
                    )
                ),
            )
            ws_raw_members = [member_by_session[s] for s in m_sids if s in member_by_session]
            if str(cs.get("state") or "").lower() in _TERMINAL_SCOPE_STATES:
                ws_state = "cancelled" if (cs_is_cancelled or (cancelled_n > 0 and done_n < tot_n)) else "done"
                ws_has_issues, ws_issue_cnt = False, 0
            else:
                ws_state, ws_has_issues, ws_issue_cnt = _summarize_ws_state(cs_steps, ws_raw_members)
            workstreams.append(
                {
                    "id": cs_id,
                    "title": cs["label"],
                    "description": _clean_preview(cs.get("summary") or ", ".join(x["name"] for x in cs_steps[:4]), 120),
                    "state": ws_state,
                    "is_terminal": ws_state in ("done", "cancelled"),
                    "stop_reason": _ws_stop_reason(cs_steps),
                    "has_issues": ws_has_issues,
                    "issue_count": ws_issue_cnt,
                    "done": done_n,
                    "cancelled": cancelled_n,
                    "total": tot_n,
                    "scope_cancelled": cs_is_cancelled,
                    "progress": round(done_n / tot_n, 3) if tot_n else 0.0,
                    "scope_id": cs_id,
                    "is_child_scope": True,
                    "member_sessions": m_sids,
                    "members": ws_members,
                    "telemetry": ws_tele,
                    "active_activity": ws_act,
                    "step_ids": s_ids,
                    "deliverables_count": sum(deliverable_cnt_by_step.get(i, 0) for i in s_ids),
                    "raw_evidence_count": sum(raw_ev_cnt_by_step.get(i, 0) for i in s_ids),
                }
            )
    elif len(child_scopes) == 1 and not is_all_scopes and len(steps) == 1 and steps[0].get("child_scope_id"):
        st0 = steps[0]
        cs_id = str(st0["child_scope_id"])
        cs = scope_map.get(cs_id) or root_scope
        sub = st0.get("sub_progress") or {}
        done_n = int(sub.get("done") or 0)
        cancelled_n = int(sub.get("cancelled") or 0)
        tot_n = int(sub.get("total") or 0)
        cs_steps = steps_by_scope.get(cs_id, [])
        s_ids = [int(x["step_id"]) for x in cs_steps]
        m_sids, ws_members, ws_tele, ws_act = _enrich_workstream(
            cs_steps,
            list(
                dict.fromkeys(
                    [
                        *[str(x.get("child_session") or "") for x in cs_steps if x.get("child_session")],
                        *scope_worker_sids.get(cs_id, ()),
                    ]
                )
            ),
        )
        ws_raw_members = [member_by_session[s] for s in m_sids if s in member_by_session]
        cs_is_cancelled = _is_scope_cancelled(cs) or str(st0.get("status") or "").lower() in ("skipped", "cancelled", "canceled")
        if str(st0.get("status") or "").lower() == "done" or st0.get("superseded"):
            ws_state, ws_has_issues, ws_issue_cnt = ("cancelled" if (cs_is_cancelled or (cancelled_n > 0 and done_n < tot_n)) else "done"), False, 0
        elif cs_is_cancelled:
            ws_state, ws_has_issues, ws_issue_cnt = "cancelled", False, 0
        else:
            ws_state, ws_has_issues, ws_issue_cnt = _summarize_ws_state(cs_steps or steps, ws_raw_members)
        workstreams.append(
            {
                "id": cs_id,
                "title": cs["label"],
                "description": _clean_preview(st0.get("goal") or cs.get("summary") or "", 120),
                "state": ws_state,
                "is_terminal": ws_state in ("done", "cancelled"),
                "stop_reason": _ws_stop_reason(cs_steps or steps),
                "has_issues": ws_has_issues,
                "issue_count": ws_issue_cnt,
                "done": done_n,
                "cancelled": cancelled_n,
                "total": tot_n,
                "scope_cancelled": cs_is_cancelled,
                "progress": round(done_n / tot_n, 3) if tot_n else 0.0,
                "scope_id": cs_id,
                "is_child_scope": True,
                "member_sessions": m_sids,
                "members": ws_members,
                "telemetry": ws_tele,
                "active_activity": ws_act,
                "step_ids": s_ids,
                "deliverables_count": sum(deliverable_cnt_by_step.get(i, 0) for i in s_ids),
                "raw_evidence_count": sum(raw_ev_cnt_by_step.get(i, 0) for i in s_ids),
            }
        )
    else:
        # Flat swarm or single-coordinator wrapper: group worker steps into semantic domain buckets
        bucket_steps = [
            s for s in steps
            if not (len(child_scopes) == 1 and s.get("child_scope_id"))
            and not _is_coordinator_role(str(s.get("role_profile") or ""))
            and not (center_assignee and s.get("assignee") == center_assignee)
        ]
        if not bucket_steps and not center_assignee:
            bucket_steps = [s for s in steps if not _is_coordinator_role(str(s.get("role_profile") or ""))]
        buckets: dict[str, dict[str, Any]] = {}
        bucket_order = ["research", "core", "ui", "integration", "docs", "verification", "general"]
        for s in bucket_steps:
            bid, btitle = _classify_workstream(s, domain_pack=active_domain_pack)
            b = buckets.setdefault(bid, {"id": bid, "title": btitle, "steps": []})
            b["steps"].append(s)

        ordered_ids = [b for b in bucket_order if b in buckets] + sorted(
            b for b in buckets if b not in bucket_order
        )
        if len(ordered_ids) > 8:
            keep = ordered_ids[:7]
            overflow = ordered_ids[7:]
            gen_bucket = buckets.setdefault("general", {"id": "general", "title": "General", "steps": []})
            for ob in overflow:
                if ob != "general":
                    gen_bucket["steps"].extend(buckets[ob]["steps"])
                    del buckets[ob]
            ordered_ids = [b for b in keep if b in buckets] + (["general"] if "general" in buckets else [])

        for bid in ordered_ids:
            b = buckets[bid]
            b_steps = b["steps"]
            ws_scope_id = b_steps[0]["scope_id"] if b_steps else active_scope_id
            ws_sc_row = scope_map.get(ws_scope_id) or active_row
            ws_sc_cancelled = _is_scope_cancelled(ws_sc_row) or scope_cancelled
            done_n, cancelled_n, tot_n = _step_counts_honest(b_steps, scope_cancelled=ws_sc_cancelled)
            s_ids = [int(x["id"]) for x in b_steps]
            m_sids, ws_members, ws_tele, ws_act = _enrich_workstream(
                b_steps,
                list(dict.fromkeys(str(x.get("assignee") or "") for x in b_steps if x.get("assignee"))),
            )
            ws_raw_members = [member_by_session[s] for s in m_sids if s in member_by_session]
            ws_state, ws_has_issues, ws_issue_cnt = _summarize_ws_state(
                b_steps, ws_raw_members, scope_cancelled=ws_sc_cancelled
            )
            names_preview = ", ".join(x["name"] for x in b_steps[:4] if x.get("name"))
            workstreams.append(
                {
                    "id": bid,
                    "title": b["title"],
                    "description": _clean_preview(names_preview, 120),
                    "state": ws_state,
                    "is_terminal": ws_state in ("done", "cancelled"),
                    "stop_reason": _ws_stop_reason(b_steps),
                    "has_issues": ws_has_issues,
                    "issue_count": ws_issue_cnt,
                    "done": done_n,
                    "cancelled": cancelled_n,
                    "total": tot_n,
                    "scope_cancelled": ws_sc_cancelled,
                    "progress": round(done_n / tot_n, 3) if tot_n else 0.0,
                    "scope_id": ws_scope_id,
                    "is_child_scope": False,
                    "member_sessions": m_sids,
                    "members": ws_members,
                    "telemetry": ws_tele,
                    "active_activity": ws_act,
                    "step_ids": s_ids,
                    "deliverables_count": sum(deliverable_cnt_by_step.get(i, 0) for i in s_ids),
                    "raw_evidence_count": sum(raw_ev_cnt_by_step.get(i, 0) for i in s_ids),
                }
            )

    # Fallback clustering for active/parked teammates whose steps have not been materialized yet
    covered_ws_sessions: set[str] = set()
    for w in workstreams:
        covered_ws_sessions.update(str(ms) for ms in (w.get("member_sessions") or ()) if ms)
    unassigned_members = [
        m for m in members
        if m["session"] not in covered_ws_sessions
        and m["session"] != center_assignee
        and m["session"] != root_owner
        and not (m["avatar_role"] == "coordinator" and m["group"] in ("retired", "settled"))
        and not (len(child_scopes) >= 2 and _is_coordinator_role(str(m.get("role_profile") or "")))
    ]
    if unassigned_members:
        ws_by_id = {str(w["id"]): w for w in workstreams if not w.get("is_child_scope")}
        fb_order = ["research", "core", "ui", "integration", "docs", "verification", "general"]
        fb_buckets: dict[str, dict[str, Any]] = {}
        for m in unassigned_members:
            bid, btitle = _classify_workstream(
                {
                    "name": m.get("name") or "",
                    "role_profile": m.get("role_profile") or "",
                    "goal": m.get("goal") or m.get("objective") or "",
                    "workstream": "",
                },
                domain_pack=active_domain_pack,
            )
            existing_w = ws_by_id.get(bid)
            if existing_w is not None:
                m_sids, ws_mems, ws_tele, ws_act = _enrich_workstream(
                    [],
                    [*list(existing_w.get("member_sessions") or ()), m["session"]],
                )
                existing_w["member_sessions"] = m_sids
                existing_w["members"] = ws_mems
                existing_w["telemetry"] = ws_tele
                if ws_act is not None:
                    existing_w["active_activity"] = ws_act
                ex_raw_mems = [member_by_session[s] for s in m_sids if s in member_by_session]
                ex_steps = [step_by_id[int(sid_i)] for sid_i in (existing_w.get("step_ids") or ()) if int(sid_i) in step_by_id]
                ex_st, ex_hi, ex_ic = _summarize_ws_state(ex_steps, ex_raw_mems)
                existing_w["state"] = ex_st
                existing_w["has_issues"] = ex_hi
                existing_w["issue_count"] = ex_ic
                continue
            b = fb_buckets.setdefault(bid, {"id": bid, "title": btitle, "members": []})
            b["members"].append(m)

        fb_ids = [b for b in fb_order if b in fb_buckets] + sorted(
            b for b in fb_buckets if b not in fb_order
        )
        for bid in fb_ids:
            b = fb_buckets[bid]
            bmems = b["members"]
            m_sids, ws_mems, ws_tele, ws_act = _enrich_workstream(
                [],
                [m["session"] for m in bmems],
            )
            fb_issues = sum(
                1 for m in bmems
                if m["group"] not in ("retired", "settled") and (m["state"] == "error" or m.get("display_state") == "waiting_escalation")
            )
            if any(m["state"] == "active" for m in bmems):
                fb_state = "active"
            elif fb_issues > 0:
                fb_state = "blocked"
            elif any(m["state"] == "waiting" for m in bmems):
                fb_state = "waiting"
            elif bmems and all(m["group"] in ("retired", "settled") for m in bmems):
                fb_state = "cancelled" if scope_cancelled else "done"
            else:
                fb_state = "queued"
            tot_m = len(bmems)
            done_m = 0 if scope_cancelled else sum(1 for m in bmems if m["group"] in ("retired", "settled"))
            cancelled_m = sum(1 for m in bmems if m["group"] in ("retired", "settled")) if scope_cancelled else 0
            workstreams.append(
                {
                    "id": bid,
                    "title": b["title"],
                    "description": _clean_preview(", ".join(m["name"] for m in bmems[:4] if m.get("name")), 120),
                    "state": fb_state,
                    "has_issues": fb_issues > 0,
                    "issue_count": fb_issues,
                    "done": done_m,
                    "cancelled": cancelled_m,
                    "total": tot_m,
                    "scope_cancelled": scope_cancelled,
                    "progress": round(done_m / tot_m, 3) if tot_m else 0.0,
                    "scope_id": bmems[0].get("scope_id") or active_scope_id,
                    "is_child_scope": False,
                    "member_sessions": m_sids,
                    "members": ws_mems,
                    "telemetry": ws_tele,
                    "active_activity": ws_act,
                    "step_ids": [],
                    "deliverables_count": 0,
                    "raw_evidence_count": 0,
                }
            )

    ws_ids_by_member: dict[str, list[str]] = {}
    ws_id_by_step: dict[int, str] = {}
    child_scope_ws_ids: dict[str, list[str]] = {}
    for w in workstreams:
        wid = str(w["id"])
        for ms in (w.get("member_sessions") or ()):
            if ms:
                ws_ids_by_member.setdefault(str(ms), []).append(wid)
        for sid_w in (w.get("step_ids") or ()):
            ws_id_by_step.setdefault(int(sid_w), wid)
        if w.get("is_child_scope") and w.get("scope_id"):
            child_scope_ws_ids.setdefault(str(w["scope_id"]), []).append(wid)

    ws_title_by_id = {str(w["id"]): str(w.get("title") or "") for w in workstreams}
    for m in members:
        m_ws = list(dict.fromkeys(ws_ids_by_member.get(m["session"], ())))
        if (
            not m_ws
            and m["scope_id"] in child_scope_ws_ids
            and not _is_coordinator_role(str(m.get("role_profile") or ""))
            and m["session"] not in (center_assignee, root_owner)
        ):
            m_ws = list(child_scope_ws_ids[m["scope_id"]])
        m["workstream_ids"] = m_ws
        m["workstream_id"] = m_ws[0] if m_ws else ""
        if m["workstream_id"] and ws_title_by_id.get(m["workstream_id"]):
            pod_lbl = ws_title_by_id[m["workstream_id"]]
        elif int(m.get("scope_depth") or 0) > 0 and m.get("scope_label"):
            pod_lbl = str(m["scope_label"])
        elif m.get("is_lead") or m.get("avatar_role") in ("primary", "coordinator", "lead"):
            pod_lbl = "Command"
        else:
            pod_lbl = "General"
        m["pod_label"] = pod_lbl[:64]

    for msg in messages:
        msg_ws: list[str] = []
        m_sc = str(msg.get("scope_id") or "")
        if m_sc in child_scope_ws_ids:
            msg_ws.extend(child_scope_ws_ids[m_sc])
        sender_c = str(msg.get("sender_canonical") or msg.get("sender_session") or "")
        if sender_c in ws_ids_by_member:
            msg_ws.extend(ws_ids_by_member[sender_c])
        to_c = str(msg.get("to_canonical") or msg.get("to_session") or "")
        if to_c in ws_ids_by_member:
            msg_ws.extend(ws_ids_by_member[to_c])
        v_step = int(msg.get("verdict_of_step") or 0)
        if v_step in ws_id_by_step:
            msg_ws.append(ws_id_by_step[v_step])
        for mention in _MENTION_RE.findall(str(msg.get("body") or "")):
            msess = member_by_lower_name_ws.get(mention.lower())
            if msess and msess in ws_ids_by_member:
                msg_ws.extend(ws_ids_by_member[msess])
        dedup_ws = list(dict.fromkeys(w_id for w_id in msg_ws if w_id))
        msg["workstream_ids"] = dedup_ws
        msg["workstream_id"] = dedup_ws[0] if dedup_ws else ""
    return workstreams, coord_member, member_by_session


# ── Wave 28.8: first-class registered workstreams board slice ───────────────


def _registered_workstreams_mod() -> Any:
    """Resolve the bus workstreams submodule in package, test-kit, or bare load mode."""
    try:
        from .._bus import workstreams as mod  # type: ignore[import-not-found]

        return mod
    except Exception:
        pass
    try:
        from _bus import workstreams as mod  # type: ignore[no-redef]

        return mod
    except Exception:
        return None


def _build_registered_workstreams_slice(
    conn: Any,
    scope_id: str,
    *,
    steps: list[dict[str, Any]] | None = None,
    members: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """First-class workstream containers for the Cockpit (Wave 28.8).

    Reads the additive ``workstreams`` table (when the store has it), refreshes contract gates,
    and attaches everything the UI needs for a ``[Land Workstream Now]`` one-click partial
    harvest: owned globs, staging branch, desk dir, ``#ws:<slug>`` channel, contract gate,
    step progress and a harvest-ready flag.
    """
    mod = _registered_workstreams_mod()
    sid = str(scope_id or "").strip()
    if mod is None or not sid or conn is None:
        return []
    try:
        recs = mod.workstream_list(conn, sid)
    except Exception:
        return []
    if not recs:
        return []
    steps_list = [s for s in (steps or []) if isinstance(s, dict)]
    members_list = [m for m in (members or []) if isinstance(m, dict)]
    out: list[dict[str, Any]] = []
    for rec in recs:
        slug = str(rec.get("slug") or "")
        linked: list[int] = []
        done = active = 0
        for st in steps_list:
            if str(st.get("scope_id") or sid) != sid:
                continue
            wp = st.get("work_packet") if isinstance(st.get("work_packet"), dict) else None
            if wp is None:
                wp_raw = st.get("work_packet_json")
                if isinstance(wp_raw, str) and wp_raw.strip():
                    try:
                        import json as _json

                        wp = _json.loads(wp_raw) if isinstance(_json.loads(wp_raw), dict) else {}
                    except Exception:
                        wp = {}
                elif isinstance(wp_raw, dict):
                    wp = wp_raw
                else:
                    wp = {}
            if str((wp or {}).get("workstream") or "").strip() != slug and str(st.get("workstream") or "").strip() != slug:
                continue
            step_id = int(st.get("step_id") or 0)
            if step_id:
                linked.append(step_id)
            status = str(st.get("status") or "").lower()
            if status in ("done", "verified", "passed"):
                done += 1
            elif status in ("active", "waiting"):
                active += 1
        gate = rec.get("contract_gate") or {}
        state = str(rec.get("state") or "planned")
        verified = bool(rec.get("verified"))
        health = rec.get("health") if isinstance(rec.get("health"), dict) else {}
        harvest_ready = bool(
            state in ("verified", "landed")
            or verified
            or (linked and done >= max(1, len(linked)))
            or health.get("harvest_ready")
        )
        action = {
            "id": "land_workstream",
            "label": "Land Workstream Now",
            "command": f"/swarm land --workstream {slug}",
            "scope_id": sid,
            "workstream": slug,
            "enabled": bool(gate.get("unlocked", True)) and state != "landed",
            "blocked_reason": "" if gate.get("unlocked", True) else "contract_pending",
        }
        out.append(
            {
                **rec,
                "id": rec.get("ws_id") or f"{sid}:{slug}",
                "ws_id": rec.get("ws_id") or f"{sid}:{slug}",
                "scope_id": sid,
                "step_ids": linked,
                "step_counts": {"total": len(linked), "done": done, "active": active},
                "contract_gate": gate,
                "contracts_unlocked": bool(gate.get("unlocked", True)),
                "contracts_pending": int(gate.get("pending_count") or 0),
                "verified": verified,
                "harvest_ready": harvest_ready,
                "actions": [action],
                "land_action": action,
                "lead_label": str((next((m for m in members_list if str(m.get("session") or "") == str(rec.get("lead_session") or "")), {}) or {}).get("name") or rec.get("lead_session") or ""),
                "health": {**health, "progress": round(done / len(linked), 3) if linked else 0.0},
            }
        )
    return out
