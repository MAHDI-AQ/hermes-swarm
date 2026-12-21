"""Escalations, triage/cadence, needs_you, mascot supervision, team preview, and viewer/badge builders."""

from __future__ import annotations

import json
import re
from typing import Any

from . import room_auth
from .room_auth import (
    FEED_LIMIT,
    normalize_viewer_aliases,
)
from .labels import (
    _clean_escalation_summary,
    _clean_preview,
    _friendly_role_label,
    _is_coordinator_role,
    _is_watchdog_escalation,
    _split_goal_headline,
)
from .steps_overview import (
    _compute_mission_phase,
    _is_orch_skipped_step,
    _step_counts_honest,
    _step_is_superseded,
)
from .members_liveness import (
    _CANONICAL_ACTIVITY_KINDS,
    _compute_member_badges,
    _compute_swarm_badges,
    _resolve_active_member_activity,
)

# ── Tier-3 approval disclosure (F5) ─────────────────────────────────────────
#: Credential shapes that must never reach the approval card or an API body.
_ARG_SECRET_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:sk|rk|pk)-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{12,}"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{8,}"),
    re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-]{8,}"),
    re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|token|secret|password|passwd)\b(\s*[:=]\s*)\S+"),
)
_ARG_HOME_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s:'\"<>|]+|/home/[^/\s:'\"<>|]+|/Users/[^/\s:'\"<>|]+)",
    re.IGNORECASE,
)
#: JSON-shaped ``"password": "..."`` pairs (``args_json`` is a JSON document, so the
#: unquoted ``key=value`` pattern below would miss them).
_ARG_JSON_KV_RE = re.compile(
    r'(?i)("(?:api[_-]?key|access[_-]?token|auth[_-]?token|token|secret|password|passwd)"\s*:\s*)"(?:[^"\\]|\\.)*"'
)
_ARG_COMMAND_KEYS = ("command", "cmd", "code", "script", "shell", "input", "query")
_ARG_BRANCH_KEYS = ("branch", "branch_name", "target_branch", "ref", "base")
_ARG_FILE_KEYS = ("files", "paths", "path", "file", "targets", "changed_files")
_GIT_PUSH_RE = re.compile(r"\bgit\s+push\b[^\n;&|]*")


def _scrub_args_text(text: Any, limit: int = 600) -> str:
    """Strip credentials and home-directory prefixes from a Tier-3 argument preview."""
    out = str(text or "")
    if not out:
        return ""
    out = _ARG_HOME_RE.sub("<home>", out)
    out = _ARG_JSON_KV_RE.sub(lambda m: f'{m.group(1)}"<redacted>"', out)
    for pat in _ARG_SECRET_RES:
        if (pat.groups or 0) >= 2:
            out = pat.sub(lambda m: f"{m.group(1)}{m.group(2)}<redacted>", out)
        elif pat.groups:
            out = pat.sub(lambda m: f"{m.group(1)} <redacted>", out)
        else:
            out = pat.sub("<redacted>", out)
    if len(out) > limit:
        out = out[: max(1, limit - 1)].rstrip() + "…"
    return out


def _args_list(value: Any, limit: int = 10) -> list[str]:
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple, set)) else [value]
    out: list[str] = []
    for item in items:
        txt = _scrub_args_text(item, 160)
        if txt:
            out.append(txt)
        if len(out) >= limit:
            break
    return out


def _approval_preview(tool_name: str, args: Any) -> dict[str, Any]:
    """A human-readable, secret-scrubbed view of the action a Tier-3 approval authorizes.

    The card must show the *command*, its branch/file targets and one readable summary —
    approving a 10-character hash trains rubber-stamping (security review F5). The full
    ``args_sha256`` stays the binding value; this is disclosure only.
    """
    data = args if isinstance(args, dict) else {}
    command_parts: list[str] = []
    for key in _ARG_COMMAND_KEYS:
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            command_parts.append(val.strip())
    if not command_parts and isinstance(args, str):
        command_parts.append(args.strip())
    command = _scrub_args_text("\n".join(dict.fromkeys(command_parts)), 600)

    branch = ""
    for key in _ARG_BRANCH_KEYS:
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            branch = _scrub_args_text(val.strip(), 120)
            break
    if not branch and command:
        m = _GIT_PUSH_RE.search(command)
        if m:
            toks = [t for t in m.group(0).split() if t and not t.startswith("-")]
            if len(toks) >= 3:
                branch = _scrub_args_text(toks[-1], 120)

    files: list[str] = []
    for key in _ARG_FILE_KEYS:
        if key in data:
            files = _args_list(data.get(key))
            if files:
                break

    label = str(tool_name or "action").strip() or "action"
    if command:
        first_line = command.splitlines()[0].strip()
        summary = f"{label}: {first_line}"
    else:
        keys = [str(k) for k in list(data.keys())[:6]]
        summary = f"{label}: {', '.join(keys)}" if keys else label
    if branch and branch not in summary:
        summary += f" → {branch}"
    if files:
        summary += f" ({len(files)} file{'s' if len(files) != 1 else ''})"
    return {
        "tool": label,
        "command": command,
        "branch": branch,
        "files": files,
        "summary": _scrub_args_text(summary, 220),
        "truncated": bool(command.endswith("…")),
    }


def _approval_disclosure(tool_name: str, args_json_raw: Any) -> dict[str, Any]:
    """Build the ``args_json`` + ``args_preview`` fields for one pending approval row."""
    raw = "" if args_json_raw is None else str(args_json_raw)
    parsed: Any = {}
    if raw.strip():
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            parsed = raw
    try:
        preview = _approval_preview(tool_name, parsed)
    except Exception:
        preview = {"tool": str(tool_name or "action"), "command": "", "branch": "", "files": [], "summary": "", "truncated": False}
    return {
        "args_json": _scrub_args_text(raw, 4000),
        "args_preview": preview,
    }


def _apply_escalations_cadence_and_mascot(
    conn: Any,
    *,
    now: float,
    wm: dict[str, Any],
    sc_cache: dict[str, Any] | None,
    existing_tables: set[str],
    msg_cols: set[str],
    active_row: dict[str, Any],
    root_scope: dict[str, Any],
    root_label: str,
    root_owner_aliases: set[str],
    has_distinct_coord: bool,
    role_profile_by_session: dict[str, str],
    scope_map: dict[str, dict[str, Any]],
    scope_cancelled: bool,
    target_scope_ids: list[str],
    target_marks: str,
    tip_to_canonical: dict[str, str],
    resolve_identity: Any,
    members: list[dict[str, Any]],
    steps: list[dict[str, Any]],
    member_steps_map: dict[str, list[dict[str, Any]]],
    step_state_by_child: dict[str, str],
    esc_messages: list[dict[str, Any]],
    timeline_messages: list[dict[str, Any]],
    ctx_msg_count: int,
    state_msg_ts: dict[str, list[float]],
    bin_start_ts: float,
    bin_end_ts: float,
    goal: str,
    overview_tasks: list[dict[str, Any]],
) -> dict[str, Any]:
    """Classify 3-tier escalations, cadence bins, needs_you, summary_progress, and canonical 11-state mascot activity."""
    # Strict 3-tier escalation & human-only needs_you (closed/cancelled scopes never alert human)
    _term_sc_states = ("closed", "cancelled", "canceled")
    closed = bool(active_row.get("state") == "closed" or active_row.get("closed_ts") is not None)
    root_closed = bool(root_scope.get("state") == "closed" or root_scope.get("closed_ts") is not None)
    scope_terminal = bool(
        closed
        or root_closed
        or scope_cancelled
        or str(active_row.get("state") or "").strip().lower() in _term_sc_states
        or str(root_scope.get("state") or "").strip().lower() in _term_sc_states
    )
    coord_sessions = {
        sid for sid, prof in role_profile_by_session.items()
        if prof.lower() in ("coordinator", "lead")
    }
    lead_sessions = {
        sid for sid, prof in role_profile_by_session.items()
        if prof.lower() == "lead"
    }
    #: Level is the audience rung: 1 worker→lead, 2 lead→coordinator, 3 coordinator→Primary, 4 Primary→human.
    esc_level = {"human": 4, "primary": 3, "coordinator": 2, "lead": 1}

    def _classify_escalation_audience(msg: dict[str, Any]) -> str:
        raw_aud = str(msg.get("audience") or "").strip().lower()
        ss_c = str(msg.get("sender_canonical") or msg.get("sender_session") or "")
        to_r = str(msg.get("to_session") or "").strip()
        to_c = str(msg.get("to_canonical") or "").strip()
        if raw_aud in ("human", "primary", "coordinator", "lead"):
            if raw_aud == "human" and ss_c and root_owner_aliases and ss_c not in root_owner_aliases:
                # Only the Primary (root owner, same chat) can author a level-4 human need.
                return "primary" if has_distinct_coord else "coordinator"
            return raw_aud
        if ss_c in root_owner_aliases and (not to_r or to_r.lower() == "human"):
            return "human"
        if (to_r in root_owner_aliases or to_c in root_owner_aliases) and ss_c not in root_owner_aliases:
            if has_distinct_coord and ss_c in coord_sessions:
                return "primary"
            return "coordinator"
        if to_c in lead_sessions or to_r in lead_sessions:
            return "lead"
        return "coordinator"

    human_escalations: list[dict[str, Any]] = []
    internal_escalations: list[dict[str, Any]] = []
    escalations_resolved: list[dict[str, Any]] = []
    member_waiting_on: dict[str, str] = {}
    retired_sessions = {m["session"] for m in members if m.get("group") in ("retired", "settled")}
    step_by_id_esc = {int(st["id"]): st for st in steps}

    def _has_later_resolution_reply(msg: dict[str, Any], sender_k: str) -> bool:
        m_seq = int(msg.get("seq") or 0)
        m_scope = str(msg.get("scope_id") or "")
        m_to_c = str(msg.get("to_canonical") or "")
        m_to_raw = str(msg.get("to_session") or "")
        sender_lbl = str(msg.get("sender_label") or "").strip().lower()
        sender_raw = str(msg.get("sender_session") or "").strip()
        for r in esc_messages:
            if int(r.get("seq") or 0) <= m_seq:
                continue
            r_kind = str(r.get("kind") or "info").lower()
            if r_kind not in ("steer", "info", "verdict"):
                continue
            r_sender_c = str(r.get("sender_canonical") or r.get("sender_session") or "")
            if sender_k and r_sender_c == sender_k:
                continue
            r_is_resolver = (
                (m_to_c and r_sender_c == m_to_c)
                or (m_to_raw and str(r.get("sender_session") or "") == m_to_raw)
                or (r_sender_c in coord_sessions)
                or (root_owner_aliases and r_sender_c in root_owner_aliases)
                or (str(r.get("sender_label") or "").strip().lower() in ("coordinator", "lead"))
            )
            if not r_is_resolver:
                continue
            r_to_c = str(r.get("to_canonical") or "")
            r_to_raw = str(r.get("to_session") or "")
            targets_sender = (
                (sender_k and r_to_c == sender_k)
                or (sender_raw and r_to_raw == sender_raw)
                or (sender_lbl and f"@{sender_lbl}" in str(r.get("body") or "").lower())
            )
            if targets_sender:
                return True
            if str(r.get("scope_id") or "") == m_scope and r_kind == "steer" and not r_to_raw:
                return True
        return False

    for m in esc_messages:
        if m["kind"] != "need_decision":
            continue
        aud = _classify_escalation_audience(m)
        m_sc = scope_map.get(m["scope_id"]) or root_scope
        sc_closed = bool(
            scope_terminal
            or str(m_sc.get("state") or "").strip().lower() in _term_sc_states
            or m_sc.get("closed_ts") is not None
        )
        sender_k = str(m.get("sender_canonical") or m.get("sender_session") or "")
        stale_internal = False
        if aud != "human" and not (sc_closed or m.get("resolved_ts") is not None):
            if sender_k and sender_k in retired_sessions:
                stale_internal = True
            elif int(m.get("verdict_of_step") or 0) in step_by_id_esc and str(step_by_id_esc[int(m["verdict_of_step"])].get("status") or "").lower() in ("done", "skipped"):
                stale_internal = True
            elif sender_k:
                m_steps_scope = [
                    s for s in member_steps_map.get(sender_k, [])
                    if str(s.get("scope_id") or "") == str(m["scope_id"])
                ]
                if m_steps_scope and all(str(s.get("status") or "").lower() in ("done", "skipped") for s in m_steps_scope):
                    stale_internal = True
                elif step_state_by_child.get(sender_k) in ("done", "skipped"):
                    stale_internal = True
            if not stale_internal and _has_later_resolution_reply(m, sender_k):
                stale_internal = True
        is_resolved = sc_closed or (m.get("resolved_ts") is not None) or stale_internal
        raw_w_label = str(m["to_label"] or ("human" if aud == "human" else aud)).strip().lstrip("@")
        w_label = raw_w_label or ("human" if aud == "human" else aud)
        is_wd = _is_watchdog_escalation(m["body"])
        summary_txt = _clean_escalation_summary(m["body"], is_watchdog=is_wd, limit=140)
        escalations_resolved.append(
            {
                "seq": m["seq"],
                "db_id": m.get("db_id"),
                "scope_id": m["scope_id"],
                "sender_label": m["sender_label"],
                "to_label": (m["to_label"] or root_label).lstrip("@"),
                "summary": summary_txt,
                "audience": aud,
                "level": esc_level.get(aud, 0),
                "is_watchdog": is_wd,
                "resolved": is_resolved,
                "resolved_by": str(m.get("resolved_by") or ""),
                "resolved_ts": m.get("resolved_ts"),
                "ts": m.get("ts"),
                "waiting_on": aud,
                "waiting_on_label": w_label,
            }
        )
        if not is_resolved:
            if aud == "human":
                human_escalations.append(
                    {
                        "seq": m["seq"],
                        "db_id": m.get("db_id"),
                        "scope_id": m["scope_id"],
                        "sender_label": m["sender_label"],
                        "to_label": "human",
                        "summary": summary_txt,
                        "audience": "human",
                        "level": 4,
                        "is_watchdog": is_wd,
                        "ts": m.get("ts"),
                    }
                )
            else:
                internal_escalations.append(
                    {
                        "seq": m["seq"],
                        "db_id": m.get("db_id"),
                        "scope_id": m["scope_id"],
                        "sender_label": m["sender_label"],
                        "waiting_on": aud,
                        "waiting_on_label": w_label,
                        "summary": summary_txt,
                        "audience": aud,
                        "level": esc_level.get(aud, 0),
                        "is_watchdog": is_wd,
                        "ts": m.get("ts"),
                    }
                )
                if sender_k:
                    member_waiting_on[sender_k] = aud

    open_step_esc_msg_ids = [
        int(st["escalation"]["msg_id"])
        for st in steps
        if isinstance(st.get("escalation"), dict)
        and str(st["escalation"].get("state") or "").lower() == "open"
        and int(st["escalation"].get("msg_id") or 0) > 0
    ]
    resolved_esc_msg_ids = {int(m["db_id"]) for m in esc_messages if m.get("resolved_ts") is not None}
    unresolved_lookup_ids = [mid for mid in open_step_esc_msg_ids if mid not in resolved_esc_msg_ids]
    if unresolved_lookup_ids and "resolved_ts" in msg_cols:
        id_marks = ",".join("?" * len(unresolved_lookup_ids))
        for r_mid in conn.execute(
            f"SELECT id FROM messages WHERE id IN ({id_marks}) AND resolved_ts IS NOT NULL",
            unresolved_lookup_ids,
        ).fetchall():
            resolved_esc_msg_ids.add(int(r_mid[0]))

    for st in steps:
        esc = st.get("escalation")
        if not isinstance(esc, dict) or str(esc.get("state") or "").lower() != "open":
            continue
        if int(esc.get("msg_id") or 0) in resolved_esc_msg_ids:
            continue
        if str(st.get("status") or "").lower() in ("done", "skipped"):
            continue
        st_sc = scope_map.get(st["scope_id"]) or root_scope
        if root_closed or closed or st_sc.get("state") == "closed" or st_sc.get("closed_ts") is not None:
            continue
        assignee_k = tip_to_canonical.get(str(st.get("assignee") or ""), str(st.get("assignee") or ""))
        if assignee_k and assignee_k not in retired_sessions and assignee_k not in member_waiting_on:
            member_waiting_on[assignee_k] = str(
                esc.get("audience") or ("primary" if assignee_k in coord_sessions else "coordinator")
            ).lower()

    # Compute rolling 12 x 15s activity cadence bins + triage_tier after waiting_on is resolved
    member_ev_ts: dict[str, list[float]] = {}
    for raw_sid, ts_list in state_msg_ts.items():
        canon_sid = tip_to_canonical.get(raw_sid, raw_sid)
        member_ev_ts.setdefault(canon_sid, []).extend(ts_list)
    if target_scope_ids and bin_end_ts > bin_start_ts:
        need_sql_ts = bool(ctx_msg_count >= FEED_LIMIT and timeline_messages and float(timeline_messages[0].get("ts") or 0.0) > bin_start_ts)
        if need_sql_ts:
            for b_r in conn.execute(
                f"SELECT sender_session, sender_name, ts FROM messages WHERE scope_id IN ({target_marks}) AND ts>=? AND ts<=?",
                (*target_scope_ids, bin_start_ts, bin_end_ts),
            ):
                cs_b, _ = resolve_identity(str(b_r[0] or ""), str(b_r[1] or ""))
                if cs_b and b_r[2] is not None:
                    member_ev_ts.setdefault(cs_b, []).append(float(b_r[2]))
        else:
            for m in timeline_messages:
                mts = m.get("ts")
                if mts is not None and bin_start_ts <= float(mts) <= bin_end_ts:
                    cs_b = str(m.get("sender_canonical") or m.get("sender_session") or "")
                    if cs_b:
                        member_ev_ts.setdefault(cs_b, []).append(float(mts))

    for mem in members:
        if mem["group"] not in ("retired", "settled") and mem["session"] in member_waiting_on:
            mem["waiting_on"] = member_waiting_on[mem["session"]]
            if mem["state"] == "waiting":
                mem["display_state"] = "waiting_escalation"
        if mem["state"] == "dormant":
            triage_tier = "settled"
        elif mem["group"] == "retired":
            triage_tier = "standby"
        elif (
            mem["stalled"]
            or mem["state"] == "error"
            or mem.get("display_state") == "waiting_escalation"
            or bool(mem.get("waiting_on"))
            or (mem["state"] != "active" and int(mem.get("unread") or 0) > 0)
            or (
                mem["state"] != "active"
                and str((mem.get("active_task") or {}).get("status") or "").lower() in ("failed", "blocked")
            )
        ):
            triage_tier = "attention"
        elif mem["state"] == "active":
            triage_tier = "active"
        else:
            triage_tier = "standby"
        mem["triage_tier"] = triage_tier

        bins = [0] * 12
        for ev_t in member_ev_ts.get(mem["session"], ()):
            if bin_start_ts <= ev_t <= bin_end_ts:
                idx = min(11, max(0, int((ev_t - bin_start_ts) / 15.0)))
                bins[idx] += 1
        mem["activity_bins"] = bins

    # needs_you: strictly explicit unresolved human escalations & pending Tier-3 approvals (cached by governance wm)
    pea_wm_key = (wm["scopes"], wm["governance"][1])
    pea_slot = sc_cache.get("pea_slot") if sc_cache is not None else None
    if pea_slot is not None and pea_slot[0] == pea_wm_key:
        pending_approvals_all = pea_slot[1]
    else:
        pending_approvals_all: list[dict[str, Any]] = []
        if "pending_external_actions" in existing_tables:
            appr_cands = list(dict.fromkeys(s for s in (*target_scope_ids, str(root_scope["root_swarm_id"])) if s))
            if appr_cands:
                appr_marks = ",".join("?" * len(appr_cands))
                try:
                    pea_cols = {str(c[1]) for c in conn.execute("PRAGMA table_info(pending_external_actions)").fetchall()}
                except Exception:
                    pea_cols = set()
                args_sel = "args_json" if "args_json" in pea_cols else "'' AS args_json"
                try:
                    for pr in conn.execute(
                        f"SELECT id, scope_id, epoch_num, actor_session, tool_name, args_sha256, tier, reason, status, created_ts, {args_sel} "
                        f"FROM pending_external_actions WHERE scope_id IN ({appr_marks}) AND status='pending' "
                        f"ORDER BY created_ts DESC, id DESC LIMIT 25",
                        tuple(appr_cands),
                    ).fetchall():
                        tool_name = str(pr[4] or "")
                        disclosure = _approval_disclosure(tool_name, pr[10])
                        pending_approvals_all.append(
                            {
                                "id": int(pr[0]),
                                "scope_id": str(pr[1] or ""),
                                "epoch_num": int(pr[2] or 0),
                                "actor_session": str(pr[3] or ""),
                                "tool_name": tool_name,
                                "args_sha256": str(pr[5] or ""),
                                "tier": int(pr[6] or 3),
                                "reason": _clean_preview(str(pr[7] or ""), 180),
                                "status": str(pr[8] or "pending"),
                                "created_ts": pr[9],
                                **disclosure,
                            }
                        )
                except Exception:
                    pending_approvals_all = []
        if sc_cache is not None:
            sc_cache["pea_slot"] = (pea_wm_key, pending_approvals_all)
    pending_approvals_early = [] if scope_terminal else list(pending_approvals_all)

    if scope_terminal:
        needs_you = False
    else:
        # needs_you is human-only: a level-4 escalation authored by the Primary, or a pending
        # Tier-3 approval. Internal rungs (lead/coordinator/primary) never raise it.
        needs_you = any(int(e.get("level") or 0) >= 4 for e in human_escalations) or bool(pending_approvals_early)

    goal_title, goal_subtitle = _split_goal_headline(goal)
    from .steps_overview import _is_auto_placeholder_step as _es_is_placeholder
    _ignored_step_ids = {
        str(s.get("step_id") or s.get("id") or "")
        for s in steps
        if isinstance(s, dict) and _es_is_placeholder(s)
    }
    done_only_cnt = sum(
        1 for t in overview_tasks
        if (t.get("raw_status") == "done" or (not t.get("raw_status") and t["state"] == "done"))
    )
    cancelled_cnt = sum(
        1 for t in overview_tasks
        if (t.get("raw_status") in ("skipped", "cancelled", "canceled") or t["state"] == "cancelled")
        and not t.get("superseded")
        and str(t.get("id") or "") not in _ignored_step_ids
        and not _is_orch_skipped_step(t, scope_cancelled)
    )
    skipped_cnt = sum(
        1 for t in overview_tasks
        if t.get("raw_status") == "skipped"
        or t.get("superseded")
        or str(t.get("id") or "") in _ignored_step_ids
    )
    failed_cnt = sum(
        1 for t in overview_tasks
        if t.get("raw_status") in ("failed", "blocked")
        and not t.get("superseded")
        and str(t.get("id") or "") not in _ignored_step_ids
    )
    active_total_cnt = max(0, len(overview_tasks) - skipped_cnt)
    summary_progress = {
        "done": done_only_cnt,
        "done_only": done_only_cnt,
        "cancelled": cancelled_cnt,
        "skipped": skipped_cnt,
        "failed": failed_cnt,
        "active_total": active_total_cnt,
        "total": len(overview_tasks),
        "scope_cancelled": scope_cancelled,
        "active": sum(1 for t in overview_tasks if t["state"] == "active"),
        "review": sum(1 for t in overview_tasks if t["state"] == "review"),
        "waiting": sum(1 for t in overview_tasks if t["state"] == "waiting"),
        "blocked": sum(1 for t in overview_tasks if t["state"] == "blocked"),
        "queued": sum(1 for t in overview_tasks if t["state"] == "queued"),
    }

    # Resolve canonical 11-state mascot activity & anti-'Silent Coordinator' supervision
    active_step_sessions = {
        tip_to_canonical.get(str(st.get("assignee") or ""), str(st.get("assignee") or ""))
        for st in steps
        if not st.get("superseded") and str(st.get("status") or "").lower() == "active" and st.get("assignee")
    }
    monitored_worker_refs: list[dict[str, str]] = []
    for w_mem in members:
        wm_prof = str(w_mem.get("role_profile") or "")
        wm_av = str(w_mem.get("avatar_role") or "")
        if w_mem.get("group") in ("retired", "settled") or w_mem.get("state") in ("retired", "dormant") or wm_av in ("coordinator", "lead", "primary") or _is_coordinator_role(wm_prof):
            continue
        if w_mem.get("state") == "active" or w_mem["session"] in active_step_sessions:
            monitored_worker_refs.append({
                "session": w_mem["session"],
                "name": w_mem["name"],
                "role_profile": wm_prof,
                "avatar_role": wm_av,
            })

    for mem in members:
        m_state = mem["state"]
        m_prof = str(mem.get("role_profile") or "")
        m_av = str(mem.get("avatar_role") or "")
        m_is_coord = m_av in ("coordinator", "lead") or _is_coordinator_role(m_prof)
        if m_state == "dormant":
            is_cancelled_m = mem.get("final_step_state") == "cancelled" or scope_cancelled
            mem["activity_kind"] = "cancelled" if is_cancelled_m else "done"
            mem["activity_detail"] = "Cancelled" if is_cancelled_m else "Completed"
            mem["tool_name"] = ""
            mem["thinking_since_ts"] = None
            mem["waiting_on_workers"] = []
        elif mem["group"] == "retired" or m_state == "retired":
            if mem.get("final_step_state") in ("failed", "blocked") or mem.get("status_raw") == "error":
                mem["activity_kind"] = "blocked"
                mem["activity_detail"] = "Stopped with error"
            else:
                is_cancelled_m = mem.get("final_step_state") == "cancelled" or scope_cancelled
                mem["activity_kind"] = "cancelled" if is_cancelled_m else "done"
                mem["activity_detail"] = "Cancelled" if is_cancelled_m else "Completed"
            mem["tool_name"] = ""
            mem["thinking_since_ts"] = None
            mem["waiting_on_workers"] = []
        elif m_state == "error" or mem.get("stalled"):
            mem["activity_kind"] = "blocked"
            mem["activity_detail"] = "Stalled (no live progress)" if mem.get("stalled") else "Error state — needs attention"
            mem["tool_name"] = ""
            mem["thinking_since_ts"] = None
            mem["waiting_on_workers"] = []
        elif mem.get("waiting_on"):
            mem["activity_kind"] = "blocked"
            mem["activity_detail"] = f"Waiting on {str(mem['waiting_on']).lstrip('@')}"
            mem["tool_name"] = ""
            mem["thinking_since_ts"] = None
            mem["waiting_on_workers"] = []
        elif m_state == "waiting":
            if m_is_coord and not closed and monitored_worker_refs:
                names_str = ", ".join(f"@{w['name']}" for w in monitored_worker_refs[:4])
                if len(monitored_worker_refs) > 4:
                    names_str += f" +{len(monitored_worker_refs) - 4}"
                mem["waiting_on_workers"] = list(monitored_worker_refs)
                mem["activity_kind"] = "waiting_tool"
                mem["activity_detail"] = f"Monitoring {len(monitored_worker_refs)} active ({names_str})"
            else:
                mem["waiting_on_workers"] = []
                mem["activity_kind"] = "standby"
                mem["activity_detail"] = "Standing by for next turn"
            mem["tool_name"] = ""
            mem["thinking_since_ts"] = None
        else:
            a_kind, a_detail, t_name, t_since = _resolve_active_member_activity(mem, now)
            mem["activity_kind"] = a_kind if a_kind in _CANONICAL_ACTIVITY_KINDS else "thinking"
            mem["activity_detail"] = a_detail
            mem["tool_name"] = t_name
            mem["thinking_since_ts"] = t_since
            mem["waiting_on_workers"] = []

    return {
        "closed": closed,
        "root_closed": root_closed,
        "human_escalations": human_escalations,
        "internal_escalations": internal_escalations,
        "escalations_resolved": escalations_resolved,
        "pending_approvals_all": pending_approvals_all,
        "pending_approvals_early": pending_approvals_early,
        "needs_you": needs_you,
        "goal_title": goal_title,
        "goal_subtitle": goal_subtitle,
        "cancelled_cnt": cancelled_cnt,
        "summary_progress": summary_progress,
    }


def _build_team_preview(members: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build full prioritized team preview (no silent [:5] truncation; UI paginates with Show more)."""
    team_preview: list[dict[str, Any]] = []
    seen_preview: set[str] = set()
    prioritized_members = sorted(
        members,
        key=lambda m: (
            0 if m["avatar_role"] in ("primary", "coordinator", "lead") else 1,
            0 if m["state"] == "active" else 1,
            -(m["last_seq"] or 0),
        ),
    )
    for m in prioritized_members:
        if m["session"] in seen_preview:
            continue
        seen_preview.add(m["session"])
        team_preview.append(
            {
                "session": m["session"],
                "name": m["name"],
                "role_profile": m["role_profile"],
                "friendly_role": m.get("friendly_role") or _friendly_role_label(m["role_profile"], m["avatar_role"]),
                "avatar_role": m["avatar_role"],
                "state": m["state"],
                "display_state": m["display_state"],
                "triage_tier": m.get("triage_tier") or "standby",
                "activity_kind": m.get("activity_kind") or "standby",
                "activity_detail": m.get("activity_detail") or "",
                "tool_name": m.get("tool_name") or "",
                "thinking_since_ts": m.get("thinking_since_ts"),
                "waiting_on_workers": list(m.get("waiting_on_workers") or ()),
                "badges": list(m.get("badges") or ()),
                "live_activity": m["live_activity"],
                "telemetry": m["telemetry"],
                "last_message_preview": m["last_message_preview"] or m["objective"],
                "last_seq": m["last_seq"],
            }
        )
    return team_preview


def _build_viewer_and_badges(
    conn: Any,
    *,
    now: float,
    wm: dict[str, Any],
    sc_cache: dict[str, Any] | None,
    viewer: str,
    viewer_aliases: tuple[str, ...] | list[str] | set[str] | None,
    root_owner: str,
    root_owner_aliases: set[str],
    active_row: dict[str, Any],
    root_scope: dict[str, Any],
    active_scope_id: str,
    is_all_scopes: bool,
    closed: bool,
    scope_cancelled: bool,
    target_scope_ids: list[str],
    target_marks: str,
    cursor_max_by_session: dict[str, int],
    members: list[dict[str, Any]],
    member_by_session: dict[str, dict[str, Any]],
    team_preview: list[dict[str, Any]],
    workstreams: list[dict[str, Any]],
    steps: list[dict[str, Any]],
    member_steps_map: dict[str, list[dict[str, Any]]],
    tip_to_canonical: dict[str, str],
    bb_reviews: list[dict[str, Any]],
    bb_contracts: list[dict[str, Any]],
    bb_facts: list[dict[str, Any]],
    bb_checks: dict[str, Any],
    live_tool_stats: dict[str, dict[str, Any]],
    checks_by_producer: dict[str, dict[str, int]],
    deliverables_by_producer: dict[str, int],
    research_notes_by_producer: dict[str, int],
    total_research_notes: int,
    verdict_outcomes_by_producer: dict[str, dict[str, int]],
    verdict_steps: set[int],
    failed_verdicts_total: int,
    deliverables: list[dict[str, Any]],
    human_escalations: list[dict[str, Any]],
    internal_escalations: list[dict[str, Any]],
    summary_progress: dict[str, Any],
    goal: str,
    cache_efficiency: dict[str, Any],
) -> dict[str, Any]:
    """Resolve viewer identity/unread, run_status, verified member/swarm badges, mission_phase, and metrics."""
    # Viewer identity & unread
    eff_viewer = (viewer or "").strip() or root_owner
    eff_viewer_aliases = set(normalize_viewer_aliases(eff_viewer, *(viewer_aliases or ())))
    is_primary = bool(eff_viewer_aliases & root_owner_aliases) or (bool(eff_viewer) and eff_viewer in root_owner_aliases)
    viewer_role = "primary" if is_primary else "child"
    for m in members:
        if m["session"] == eff_viewer or m["session"] in eff_viewer_aliases:
            viewer_role = m["role"]
            break
    if viewer_role == "child" and (eff_viewer == active_row.get("owner_session") or active_row.get("owner_session") in eff_viewer_aliases):
        viewer_role = "coordinator" if int(active_row.get("depth") or 0) > 0 else "primary"
    viewer_self_ids = sorted(x for x in ((eff_viewer_aliases | {eff_viewer} | root_owner_aliases) if is_primary else (eff_viewer_aliases | {eff_viewer})) if x) or [""]
    viewer_last_read = max((cursor_max_by_session.get(k, 0) for k in viewer_self_ids), default=0)
    vu_wm_key = (wm["scopes"], wm["messages"], tuple(viewer_self_ids), viewer_last_read)
    vu_slot = sc_cache.get("viewer_unread_slot") if sc_cache is not None else None
    if vu_slot is not None and vu_slot[0] == vu_wm_key:
        viewer_unread = int(vu_slot[1])
    else:
        self_marks = ",".join("?" * len(viewer_self_ids))
        viewer_unread = int(
            conn.execute(
                f"SELECT COUNT(*) FROM messages WHERE scope_id IN ({target_marks}) AND id>? "
                f"AND sender_session NOT IN ({self_marks}) "
                f"AND (to_session IS NULL OR to_session='' OR to_session IN ({self_marks}))",
                (*target_scope_ids, viewer_last_read, *viewer_self_ids, *viewer_self_ids),
            ).fetchone()[0]
        )
        if sc_cache is not None:
            sc_cache["viewer_unread_slot"] = (vu_wm_key, viewer_unread)

    members_active = sum(1 for m in members if m["state"] == "active")
    members_pending = sum(1 for s in steps if s["status"] == "pending")
    steps_done_cnt, steps_cancelled_cnt, steps_live_total = _step_counts_honest(steps, scope_cancelled=scope_cancelled)
    active_ls = active_row.get("loop_spec") if isinstance(active_row.get("loop_spec"), dict) else {}
    is_suspended = bool(active_row.get("suspended") or active_ls.get("suspended"))
    from .steps_overview import _build_budget_summary as _es_build_budget_summary
    _es_bs = _es_build_budget_summary(active_row)
    is_budget_frozen = bool(_es_bs.get("budget_frozen"))
    if closed:
        run_status = "cancelled" if scope_cancelled else "closed"
    elif is_budget_frozen:
        run_status = "paused"
    elif is_suspended and members_active == 0:
        run_status = "paused"
    elif not members and not steps:
        run_status = "empty"
    elif members_active > 0 or any(s["status"] == "active" for s in steps):
        run_status = "running"
    elif (
        steps
        and (scope_cancelled or (steps_cancelled_cnt > 0 and steps_done_cnt == 0))
        and (steps_done_cnt + steps_cancelled_cnt) >= steps_live_total
    ):
        run_status = "cancelled"
    elif steps and steps_done_cnt >= steps_live_total and steps_live_total > 0:
        run_status = "done"
    else:
        run_status = "idle"

    # Compute verified badges & mission phase HUD strictly from SQLite/telemetry
    review_crs_by_author: dict[str, int] = {}
    for rv in bb_reviews:
        if rv.get("sealed"):
            continue
        for cr_item in (rv.get("change_requests") or ()):
            if isinstance(cr_item, dict):
                r_sess = str(cr_item.get("reviewer_session") or cr_item.get("author_session") or "")
                canon_r = tip_to_canonical.get(r_sess, r_sess)
                if canon_r:
                    review_crs_by_author[canon_r] = review_crs_by_author.get(canon_r, 0) + 1
    contracts_by_author: dict[str, int] = {}
    for c_item in bb_contracts:
        a_lbl_c = str(c_item.get("author_label") or "").strip().lower()
        for mem in members:
            if mem["name"].lower() == a_lbl_c:
                contracts_by_author[mem["session"]] = contracts_by_author.get(mem["session"], 0) + 1
    verif_wm_key = (wm["scopes"], wm["steps"], wm["artifacts"], wm["facts_reviews"])
    verif_slot = sc_cache.get("verif_slot") if sc_cache is not None else None
    verif_summary: dict[str, Any]
    if verif_slot is not None and verif_slot[0] == verif_wm_key:
        verif_summary = verif_slot[1]
    else:
        verif_summary = {
            "has_writer_steps": False,
            "has_judge_pass": False,
            "has_converged_review": False,
            "writer_steps": [],
            "judge_pass_steps": [],
            "converged_review_ids": [],
        }
        try:
            bus_mod = room_auth._bus or room_auth.load_bus()
            sv_fn = getattr(bus_mod, "scope_verification_summary", None) if bus_mod is not None else None
            if callable(sv_fn):
                sv_scope = str(root_scope["scope_id"] if is_all_scopes else active_scope_id)
                sv_res = sv_fn(conn, sv_scope)
                if isinstance(sv_res, dict):
                    verif_summary = sv_res
        except Exception:
            pass
        if sc_cache is not None:
            sc_cache["verif_slot"] = (verif_wm_key, verif_summary)
    judge_pass_steps = list(verif_summary.get("judge_pass_steps") or ())
    converged_review_ids = list(verif_summary.get("converged_review_ids") or ())
    judge_pass_set = {str(x) for x in judge_pass_steps}
    closed_by_val = str(active_row.get("closed_by") or root_scope.get("closed_by") or "").strip().lower()
    is_forced_close = closed_by_val == "forced"
    independently_verified = bool(
        (verif_summary.get("has_judge_pass") or verif_summary.get("has_converged_review"))
        and not is_forced_close
    )

    non_sup_steps_all = [s for s in steps if not s.get("superseded")]
    run_done_or_shipped = bool(run_status in ("done", "closed") and not scope_cancelled)
    for mem in members:
        m_sid = mem["session"]
        mem_non_sup = [s for s in member_steps_map.get(m_sid, []) if not _step_is_superseded(s)]
        vo = verdict_outcomes_by_producer.get(m_sid, {})
        mem_step_verified = False
        for s in mem_non_sup:
            s_nm = str(s.get("name") or s.get("lane_key") or f"step-{int(s.get('step_id') or 0)}")
            if s_nm in judge_pass_set or f"{s_nm}:verdict" in judge_pass_set:
                mem_step_verified = True
                break
        mem["badges"] = _compute_member_badges(
            mem,
            non_sup_steps=mem_non_sup,
            tool_stats=live_tool_stats.get(m_sid) or {},
            checks_stats=checks_by_producer.get(m_sid) or {},
            deliverables_cnt=deliverables_by_producer.get(m_sid, 0),
            research_notes_cnt=research_notes_by_producer.get(m_sid, 0),
            verdict_passed_cnt=int(vo.get("passed") or 0),
            verdict_failed_cnt=int(vo.get("failed") or 0),
            review_crs_cnt=review_crs_by_author.get(m_sid, 0),
            contract_cnt=contracts_by_author.get(m_sid, 0),
            team_steps_total=steps_live_total,
            run_done_or_shipped=run_done_or_shipped,
            step_verified_by_judge=mem_step_verified,
            independently_verified=independently_verified,
            is_forced_close=is_forced_close,
        )
    for tp in team_preview:
        mm_tp = member_by_session.get(str(tp.get("session") or ""))
        if mm_tp is not None:
            tp["badges"] = list(mm_tp.get("badges") or ())
    for ws in workstreams:
        for ws_mem in (ws.get("members") or ()):
            mm_ws = member_by_session.get(str(ws_mem.get("session") or ""))
            if mm_ws is not None:
                ws_mem["badges"] = list(mm_ws.get("badges") or ())

    mission_phase = _compute_mission_phase(
        now=now,
        run_status=run_status,
        scope_cancelled=scope_cancelled,
        steps=steps,
        steps_done=steps_done_cnt,
        steps_total=steps_live_total,
        bb_checks=bb_checks,
        bb_reviews=bb_reviews,
        members=members,
        summary_progress=summary_progress,
        active_row=active_row,
        goal=goal,
        verif_summary=verif_summary,
    )
    swarm_badges = _compute_swarm_badges(
        run_status=run_status,
        scope_cancelled=scope_cancelled,
        steps_done=steps_done_cnt,
        steps_total=steps_live_total,
        non_sup_steps=non_sup_steps_all,
        members=members,
        live_tool_stats=live_tool_stats,
        bb_checks=bb_checks,
        bb_reviews=bb_reviews,
        bb_contracts=bb_contracts,
        bb_facts=bb_facts,
        deliverables=deliverables,
        workstreams=workstreams,
        failed_verdicts_total=failed_verdicts_total,
        reviews_passed=int(mission_phase.get("reviews_passed") or 0),
        total_research_notes=total_research_notes,
        independently_verified=independently_verified,
        judge_pass_steps=judge_pass_steps,
        converged_review_ids=converged_review_ids,
    )

    waiting_steps = sum(1 for s in steps if s["status"] == "waiting")
    need_decisions = len(human_escalations) + len(internal_escalations)
    verdict_req_done = [s for s in steps if s["status"] == "done" and s["requires_verdict"]]
    unverified_cnt = sum(1 for s in verdict_req_done if s["id"] not in verdict_steps)
    repeated_cnt = sum(1 for s in steps if s["attempt"] > 1)

    metrics = {
        "steps": {
            "total": len(steps),
            "done": steps_done_cnt,
            "cancelled": steps_cancelled_cnt,
            "active": sum(1 for s in steps if s["status"] == "active"),
            "waiting": waiting_steps,
            "failed": sum(1 for s in steps if s["status"] in ("failed", "blocked") and not s.get("superseded")),
        },
        "unverified_completion_rate": (
            round(unverified_cnt / len(verdict_req_done), 3) if verdict_req_done else None
        ),
        "redundant_work_rate": round(repeated_cnt / len(steps), 3) if steps else None,
        "cache_hit_pct": cache_efficiency["cache_hit_pct"],
        "team_preview_total": len(team_preview),
    }
    return {
        "eff_viewer": eff_viewer,
        "is_primary": is_primary,
        "viewer_role": viewer_role,
        "viewer_unread": viewer_unread,
        "viewer_last_read": viewer_last_read,
        "members_active": members_active,
        "members_pending": members_pending,
        "run_status": run_status,
        "mission_phase": mission_phase,
        "swarm_badges": swarm_badges,
        "waiting_steps": waiting_steps,
        "need_decisions": need_decisions,
        "metrics": metrics,
    }
