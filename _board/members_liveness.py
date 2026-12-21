"""Runtime liveness, stall detection, mascot activity canonicalization, badges, and member cards slice."""

from __future__ import annotations

import os
import sys
from typing import Any

from .room_auth import (
    STALL_AFTER_SECONDS,
    STALL_LONG_TOOL_SECONDS,
    _LONG_RUNNING_TOOLS,
    _json_load,
    _short,
)
from .labels import (
    _clean_objective,
    _clean_preview,
    _friendly_role_label,
    _is_coordinator_role,
    _normalize_avatar_role,
)
from .telemetry_shared import _live_telemetry_payloads
from .steps_overview import (
    _is_scope_cancelled,
    _step_counts_honest,
    _step_is_superseded,
)

def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if int(pid) == os.getpid():
        return True
    if os.name == "nt":
        # Never fall through to os.kill(pid, 0) on Windows (CTRL_C_EVENT kills the console group).
        try:
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.restype = ctypes.c_void_p
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                return ctypes.get_last_error() == 5
            try:
                code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)):
                    return int(code.value) == STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(ctypes.c_void_p(handle))
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _runtime_liveness_snapshot() -> dict[str, Any]:
    """Return live runner/session snapshot from ``loop_driver.py`` if loaded in this process."""
    for key in ("loop_driver", "packages.plugin.loop_driver", "hermes_swarm_loop_driver", "hermes_swarm_loop_driver_for_api"):
        mod = sys.modules.get(key)
        if mod is not None:
            fn = getattr(mod, "get_runtime_liveness_snapshot", None)
            if callable(fn):
                try:
                    snap = fn()
                    if isinstance(snap, dict):
                        return snap
                except Exception:
                    pass
    return {}


def _stall_threshold_for_member(
    mem_live_act: dict[str, Any] | None,
    mem_live_stream: dict[str, Any] | None,
) -> float:
    """Sync stall threshold with ``watchdog.py`` long-tool/thinking heartbeats."""
    default_s = float(STALL_AFTER_SECONDS)
    long_s = float(STALL_LONG_TOOL_SECONDS)
    long_tools = _LONG_RUNNING_TOOLS
    for key in ("watchdog", "packages.plugin.watchdog", "hermes_swarm_watchdog"):
        wd = sys.modules.get(key)
        if wd is not None:
            try:
                default_s = float(getattr(wd, "HEARTBEAT_DEFAULT_S", default_s) or default_s)
                long_s = float(getattr(wd, "HEARTBEAT_LONG_TOOL_S", long_s) or long_s)
                lt = getattr(wd, "_LONG_RUNNING_TOOLS", None)
                if isinstance(lt, (set, frozenset, tuple, list)) and lt:
                    long_tools = frozenset(str(x).lower() for x in lt)
                break
            except Exception:
                pass
    tool_act = str((mem_live_act or {}).get("tool") or "").strip().lower()
    tool_stream = str((mem_live_stream or {}).get("active_tool_name") or "").strip().lower()
    stream_phase = str((mem_live_stream or {}).get("phase") or "").strip().lower()
    stream_unsettled = bool(mem_live_stream is not None and stream_phase not in ("", "settled", "idle"))
    if tool_act in long_tools or tool_stream in long_tools:
        return long_s
    if stream_unsettled and stream_phase in ("tool_running", "thinking"):
        return long_s
    if mem_live_act and str(mem_live_act.get("kind") or "").lower() in ("thinking", "running", "terminal", "browser_exec", "execute_code"):
        return long_s
    return default_s


_CANONICAL_ACTIVITY_KINDS = frozenset({
    "thinking",
    "writing",
    "reading",
    "searching",
    "running",
    "waiting_tool",
    "coordinating",
    "reviewing",
    "standby",
    "done",
    "cancelled",
    "blocked",
})

_RAW_ACTIVITY_KIND_MAP: dict[str, str] = {
    "thinking": "thinking",
    "think": "thinking",
    "reasoning": "thinking",
    "analyzing": "thinking",
    "planning": "thinking",
    "writing": "writing",
    "write": "writing",
    "edit": "writing",
    "editing": "writing",
    "patch": "writing",
    "patching": "writing",
    "streaming": "writing",
    "reading": "reading",
    "read": "reading",
    "view": "reading",
    "viewing": "reading",
    "inspect": "reading",
    "searching": "searching",
    "search": "searching",
    "grep": "searching",
    "glob": "searching",
    "find": "searching",
    "web_search": "searching",
    "running": "running",
    "run": "running",
    "shell": "running",
    "exec": "running",
    "execute": "running",
    "terminal": "running",
    "bash": "running",
    "command": "running",
    "browser": "running",
    "waiting_tool": "waiting_tool",
    "awaiting_tool": "waiting_tool",
    "waiting": "waiting_tool",
    "coordinating": "coordinating",
    "coordinate": "coordinating",
    "coord": "coordinating",
    "swarm": "coordinating",
    "delegate": "coordinating",
    "delegating": "coordinating",
    "reviewing": "reviewing",
    "review": "reviewing",
    "audit": "reviewing",
    "auditing": "reviewing",
    "verify": "reviewing",
    "verifying": "reviewing",
    "verdict": "reviewing",
    "standby": "standby",
    "idle": "standby",
    "sleeping": "standby",
    "parked": "standby",
    "done": "done",
    "completed": "done",
    "finished": "done",
    "retired": "done",
    "cancelled": "cancelled",
    "canceled": "cancelled",
    "blocked": "blocked",
    "block": "blocked",
    "error": "blocked",
    "failed": "blocked",
    "stalled": "blocked",
    "escalation": "blocked",
}

_TOOL_PREFIX_KIND_TABLE: tuple[tuple[tuple[str, ...], str], ...] = (
    (("swarm_wait",), "waiting_tool"),
    (("swarm_review", "review_", "verdict"), "reviewing"),
    (("swarm_", "delegate", "send_message", "hive_"), "coordinating"),
    (("write", "edit", "patch", "apply_patch", "replace_file", "create_file"), "writing"),
    (("read", "view_file", "list_dir"), "reading"),
    (("search", "grep", "find_", "glob", "web_extract", "web_search", "ripgrep"), "searching"),
    (("terminal", "run_command", "execute", "bash", "shell", "browser_"), "running"),
)


def _canonicalize_activity_kind(raw_kind: str = "", tool_name: str = "") -> str:
    """Normalize hook/stream/legacy activity strings and tool names to the 11-state mascot contract."""
    rk = str(raw_kind or "").strip().lower().replace("-", "_")
    if rk in _RAW_ACTIVITY_KIND_MAP:
        return _RAW_ACTIVITY_KIND_MAP[rk]
    tn = str(tool_name or "").strip().lower()
    if tn:
        for tokens, target_kind in _TOOL_PREFIX_KIND_TABLE:
            if any(tok in tn for tok in tokens):
                return target_kind
        if rk in ("working", "tool", "tool_running"):
            return "running"
    return rk if rk in _CANONICAL_ACTIVITY_KINDS else ""


def _live_tool_stats_map(
    sessions: set[str],
    tip_to_canonical: dict[str, str] | None,
    root_swarm_id: str,
    raw_live_activity: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Collect optional ``tool_errors`` and ``tools_by_kind`` counters per canonical session."""
    tip_map = tip_to_canonical or {}
    out: dict[str, dict[str, Any]] = {}

    def _entry(canon: str) -> dict[str, Any]:
        return out.setdefault(canon, {"tool_errors": 0, "tools_by_kind": {}})

    for live in _live_telemetry_payloads(root_swarm_id):
        sess_live = live.get("sessions") or live.get("by_session")
        if not isinstance(sess_live, dict):
            continue
        for sid, entry in sess_live.items():
            if not isinstance(entry, dict):
                continue
            canon = tip_map.get(str(sid), str(sid))
            if canon not in sessions and str(sid) not in sessions:
                continue
            dst = _entry(canon)
            dst["tool_errors"] = max(dst["tool_errors"], int(entry.get("tool_errors") or 0))
            tbk = entry.get("tools_by_kind")
            if isinstance(tbk, dict):
                for k, v in tbk.items():
                    ck = _canonicalize_activity_kind(str(k or "")) or str(k or "").strip().lower()
                    if ck:
                        dst["tools_by_kind"][ck] = max(int(dst["tools_by_kind"].get(ck) or 0), int(v or 0))

    for sid, act in raw_live_activity.items():
        if not isinstance(act, dict):
            continue
        canon = tip_map.get(str(sid), str(sid))
        if canon not in sessions and str(sid) not in sessions:
            continue
        dst = _entry(canon)
        dst["tool_errors"] = max(dst["tool_errors"], int(act.get("tool_errors") or 0))
        tbk = act.get("tools_by_kind")
        if isinstance(tbk, dict):
            for k, v in tbk.items():
                ck = _canonicalize_activity_kind(str(k or "")) or str(k or "").strip().lower()
                if ck:
                    dst["tools_by_kind"][ck] = max(int(dst["tools_by_kind"].get(ck) or 0), int(v or 0))
    return out


def _resolve_active_member_activity(
    mem: dict[str, Any],
    now: float,
) -> tuple[str, str, str, float | None]:
    """Resolve ``(activity_kind, activity_detail, tool_name, thinking_since_ts)`` for an active member."""
    ls = mem.get("live_stream") if isinstance(mem.get("live_stream"), dict) else None
    la = mem.get("live_activity") if isinstance(mem.get("live_activity"), dict) else None
    ls_phase = str((ls or {}).get("phase") or "")
    ls_active = bool(ls is not None and ls_phase != "settled")

    if ls is not None and (ls_phase == "tool_running" or int(ls.get("active_tool_count") or 0) > 0):
        t_name = str(ls.get("active_tool_name") or (la or {}).get("tool") or "")
        a_kind = _canonicalize_activity_kind(
            str(ls.get("active_tool_kind") or ls.get("activity_kind") or (la or {}).get("activity_kind") or (la or {}).get("kind") or ""),
            t_name,
        ) or "running"
        a_detail = str(ls.get("activity_detail") or ls.get("active_tool_label") or (la or {}).get("activity_detail") or (la or {}).get("detail") or (la or {}).get("label") or t_name or "Running tool")
        return a_kind, a_detail, t_name, None

    if ls_active and ls_phase == "streaming" and (ls.get("active_tool_name") or ls.get("active_tool_kind")):
        la_ts = float((la or {}).get("updated_ts") or (la or {}).get("since_ts") or 0.0)
        ls_ts = float(ls.get("updated_ts") or 0.0)
        if not la or ls_ts >= la_ts - 1.0:
            t_name = str(ls.get("active_tool_name") or "")
            a_kind = _canonicalize_activity_kind(str(ls.get("active_tool_kind") or ls.get("activity_kind") or ""), t_name) or "writing"
            a_detail = str(ls.get("activity_detail") or t_name or "Generating tool call")
            return a_kind, a_detail, t_name, None

    if la is not None:
        la_ts = float(la.get("updated_ts") or la.get("since_ts") or 0.0)
        ls_ts = float(ls.get("updated_ts") or 0.0) if ls_active else 0.0
        if not ls_active or la_ts >= ls_ts - 0.5:
            t_name = str(la.get("tool") or (ls.get("active_tool_name") if ls_active else "") or "")
            a_kind = _canonicalize_activity_kind(str(la.get("activity_kind") or la.get("kind") or ""), t_name)
            if not a_kind and ls_active:
                a_kind = _canonicalize_activity_kind(ls_phase, t_name) or ("thinking" if ls_phase in ("thinking", "awaiting_tool") else "writing")
            if a_kind:
                a_detail = str(la.get("activity_detail") or la.get("detail") or la.get("label") or t_name or "")
                t_since = (
                    float((ls or {}).get("thinking_started_ts") or la.get("since_ts") or mem.get("since_ts") or now)
                    if a_kind == "thinking"
                    else None
                )
                return a_kind, a_detail, t_name, t_since

    if ls_active and ls is not None:
        if ls_phase == "thinking":
            t_since = float(ls.get("thinking_started_ts") or ls.get("turn_started_ts") or mem.get("since_ts") or now)
            return "thinking", "Reasoning through next step", "", t_since
        if ls_phase == "streaming":
            t_name = str(ls.get("active_tool_name") or "")
            a_kind = _canonicalize_activity_kind(str(ls.get("activity_kind") or ""), t_name) or "writing"
            a_detail = str(ls.get("activity_detail") or "Writing response")
            return a_kind, a_detail, t_name, None
        if ls_phase == "awaiting_tool":
            t_since = float(ls.get("updated_ts") or mem.get("since_ts") or now)
            return "thinking", "Processing tool output", "", t_since

    role_av = str(mem.get("avatar_role") or "")
    role_prof = str(mem.get("role_profile") or "")
    obj = str(mem.get("objective") or "")
    if role_av in ("coordinator", "lead") or _is_coordinator_role(role_prof):
        return "coordinating", obj or "Coordinating swarm", "", None
    if role_av in ("verifier", "auditor", "critic", "breaker"):
        return "reviewing", obj or "Reviewing deliverables", "", None
    t_since = float(mem.get("since_ts") or mem.get("started_ts") or now)
    return "thinking", obj or "Working on assigned task", "", t_since


def _compute_member_badges(
    mem: dict[str, Any],
    *,
    non_sup_steps: list[dict[str, Any]],
    tool_stats: dict[str, Any],
    checks_stats: dict[str, int],
    deliverables_cnt: int,
    research_notes_cnt: int = 0,
    verdict_passed_cnt: int,
    verdict_failed_cnt: int,
    review_crs_cnt: int,
    contract_cnt: int,
    team_steps_total: int,
    run_done_or_shipped: bool,
    step_verified_by_judge: bool = False,
    independently_verified: bool = False,
    is_forced_close: bool = False,
) -> list[dict[str, str]]:
    """Compute strictly SQLite/telemetry-proven member badges (zero invented numbers)."""
    badges: list[dict[str, str]] = []
    tasks_done = int(mem.get("tasks_done") or 0)
    tasks_total = int(mem.get("tasks_total") or 0)
    tele = mem.get("telemetry") or {}
    tool_calls = int(tele.get("tool_calls") or 0)
    tool_errors = int(tool_stats.get("tool_errors") or 0)
    tbk = tool_stats.get("tools_by_kind") or {}
    read_search_cnt = int(tbk.get("reading") or 0) + int(tbk.get("searching") or 0)
    chk_passed = int(checks_stats.get("passed") or 0)
    chk_failed = int(checks_stats.get("failed") or 0)
    av_role = str(mem.get("avatar_role") or "")
    prof = str(mem.get("role_profile") or "")

    has_retry_or_fail = any(
        int(st.get("attempt") or 1) > 1 or str(st.get("status") or "").lower() in ("failed", "blocked")
        for st in non_sup_steps
    )
    if tasks_total >= 1 and tasks_done >= tasks_total and not has_retry_or_fail:
        badges.append({
            "id": "clean_sweep",
            "label": "Clean Sweep",
            "tone": "emerald",
            "proof": f"{tasks_done}/{tasks_total} steps 1st pass",
        })

    mem_is_cancelled = str(mem.get("final_step_state") or "").lower() in ("cancelled", "canceled") or str(mem.get("activity_kind") or "").lower() == "cancelled"
    if tasks_done >= 1 and not mem_is_cancelled and tool_calls >= 1 and tool_errors == 0 and mem.get("state") != "error" and not has_retry_or_fail and chk_failed == 0:
        badges.append({
            "id": "zero_error",
            "label": "Zero Error",
            "tone": "cyan",
            "proof": f"{tool_calls} tools, 0 errors",
        })

    is_qa = av_role in ("verifier", "auditor", "critic", "breaker")
    caught_cnt = (chk_failed if is_qa else 0) + verdict_failed_cnt + review_crs_cnt
    if caught_cnt >= 1:
        badges.append({
            "id": "bug_hunter",
            "label": "Bug Hunter",
            "tone": "amber",
            "proof": f"{caught_cnt} issue(s) flagged",
        })

    durs = [
        max(0.0, float(st["ended_ts"]) - float(st["started_ts"]))
        for st in non_sup_steps
        if str(st.get("status") or "").lower() == "done"
        and st.get("started_ts")
        and st.get("ended_ts")
        and float(st["ended_ts"]) >= float(st["started_ts"])
    ]
    if tasks_done >= 1 and durs:
        avg_s = sum(durs) / len(durs)
        if avg_s <= 180.0:
            badges.append({
                "id": "fast_responder",
                "label": "Fast Responder",
                "tone": "cyan",
                "proof": f"Avg {int(round(avg_s))}s/step",
            })

    if (av_role in ("coordinator", "lead", "architect", "strategist", "planner") or _is_coordinator_role(prof)) and (
        not mem_is_cancelled and tasks_done >= 1 and (team_steps_total >= 2 or contract_cnt >= 1)
    ):
        badges.append({
            "id": "architect",
            "label": "Architect",
            "tone": "violet",
            "proof": f"{team_steps_total} steps planned" if team_steps_total >= 2 else f"{contract_cnt} contract(s)",
        })

    is_research_role = av_role in ("researcher", "briefer", "librarian", "analyst", "synthesizer")
    if not mem_is_cancelled and (
        (is_research_role and (tasks_done >= 1 or research_notes_cnt >= 1))
        or (research_notes_cnt >= 2 and tasks_done >= 1)
    ):
        proof_dr = (
            f"{read_search_cnt} reads/searches"
            if read_search_cnt >= 10
            else (
                f"{research_notes_cnt} research note(s)"
                if research_notes_cnt >= 2
                else (f"{read_search_cnt} reads/searches" if read_search_cnt >= 3 else "Research role deliverables")
            )
        )
        badges.append({
            "id": "deep_researcher",
            "label": "Deep Researcher",
            "tone": "violet",
            "proof": proof_dr,
        })

    if not is_forced_close and (
        (is_qa and verdict_passed_cnt >= 1 and tasks_done >= 1)
        or (
            tasks_done >= 1
            and (step_verified_by_judge or (run_done_or_shipped and independently_verified))
        )
    ):
        proof_vs = (
            f"{verdict_passed_cnt} verdict PASS(es)"
            if (is_qa and verdict_passed_cnt >= 1)
            else "Verified by independent QA"
        )
        badges.append({
            "id": "verified_ship",
            "label": "Verified Ship",
            "tone": "emerald",
            "proof": proof_vs,
        })
    return badges


def _compute_swarm_badges(
    *,
    run_status: str,
    scope_cancelled: bool,
    steps_done: int,
    steps_total: int,
    non_sup_steps: list[dict[str, Any]],
    members: list[dict[str, Any]],
    live_tool_stats: dict[str, dict[str, Any]],
    bb_checks: dict[str, Any],
    bb_reviews: list[dict[str, Any]],
    bb_contracts: list[dict[str, Any]],
    bb_facts: list[dict[str, Any]],
    deliverables: list[dict[str, Any]],
    workstreams: list[dict[str, Any]],
    failed_verdicts_total: int,
    reviews_passed: int,
    total_research_notes: int = 0,
    independently_verified: bool = False,
    judge_pass_steps: list[str] | tuple[str, ...] = (),
    converged_review_ids: list[int] | tuple[int, ...] = (),
) -> list[dict[str, str]]:
    """Compute strictly SQLite/telemetry-proven swarm-level badges."""
    badges: list[dict[str, str]] = []
    chk_sum = bb_checks.get("summary") or {}
    chk_passed = int(chk_sum.get("passed") or 0)
    chk_failed = int(chk_sum.get("failed") or 0)

    any_retry_or_fail = any(
        int(s.get("attempt") or 1) > 1 or str(s.get("status") or "").lower() in ("failed", "blocked")
        for s in non_sup_steps
    )
    if steps_total >= 2 and steps_done >= steps_total and not scope_cancelled and not any_retry_or_fail:
        badges.append({
            "id": "clean_sweep",
            "label": "Clean Sweep",
            "tone": "emerald",
            "proof": f"{steps_done}/{steps_total} steps 1st pass",
        })

    tot_tools = sum(int((m.get("telemetry") or {}).get("tool_calls") or 0) for m in members)
    tot_errors = sum(int((v or {}).get("tool_errors") or 0) for v in live_tool_stats.values())
    if not scope_cancelled and steps_done >= 1 and tot_tools >= 3 and tot_errors == 0 and chk_failed == 0 and not any(m.get("state") == "error" for m in members):
        badges.append({
            "id": "zero_error",
            "label": "Zero Error",
            "tone": "cyan",
            "proof": f"{tot_tools} tools, 0 errors",
        })

    total_crs = sum(len(r.get("change_requests") or ()) for r in bb_reviews if not r.get("sealed"))
    defect_signals = chk_failed + failed_verdicts_total + total_crs
    if defect_signals >= 1:
        badges.append({
            "id": "bug_hunter",
            "label": "Bug Hunter",
            "tone": "amber",
            "proof": f"{defect_signals} defect(s) caught in QA",
        })

    step_durs = [
        max(0.0, float(s["ended_ts"]) - float(s["started_ts"]))
        for s in non_sup_steps
        if str(s.get("status") or "").lower() == "done"
        and s.get("started_ts")
        and s.get("ended_ts")
        and float(s["ended_ts"]) >= float(s["started_ts"])
    ]
    if len(step_durs) >= 2:
        avg_s = sum(step_durs) / len(step_durs)
        if avg_s <= 180.0:
            badges.append({
                "id": "fast_responder",
                "label": "Fast Responder",
                "tone": "cyan",
                "proof": f"Avg {int(round(avg_s))}s/step",
            })

    if not scope_cancelled and steps_done >= 1 and (len(workstreams) >= 2 or len(bb_contracts) >= 1):
        badges.append({
            "id": "architect",
            "label": "Architect",
            "tone": "violet",
            "proof": f"{len(workstreams)} workstreams" if len(workstreams) >= 2 else f"{len(bb_contracts)} contract(s)",
        })

    tot_rs = sum(
        int(((v or {}).get("tools_by_kind") or {}).get("reading") or 0)
        + int(((v or {}).get("tools_by_kind") or {}).get("searching") or 0)
        for v in live_tool_stats.values()
    )
    has_active_researcher = any(
        str(m.get("avatar_role") or "") in ("researcher", "briefer", "librarian", "analyst", "synthesizer")
        and int(m.get("tasks_done") or 0) >= 1
        for m in members
    )
    if tot_rs >= 10 or total_research_notes >= 2 or len(bb_facts) >= 2 or has_active_researcher:
        proof_txt = (
            f"{tot_rs} reads/searches"
            if tot_rs >= 10
            else (
                f"{total_research_notes} research note(s)"
                if total_research_notes >= 2
                else (f"{len(bb_facts)} facts recorded" if len(bb_facts) >= 2 else "Research role verified")
            )
        )
        badges.append({
            "id": "deep_researcher",
            "label": "Deep Researcher",
            "tone": "violet",
            "proof": proof_txt,
        })

    if run_status in ("done", "closed") and not scope_cancelled and independently_verified:
        jp_cnt = len(judge_pass_steps)
        cr_cnt = len(converged_review_ids)
        badges.append({
            "id": "verified_ship",
            "label": "Verified Ship",
            "tone": "emerald",
            "proof": f"{jp_cnt} judge pass(es)" if jp_cnt >= 1 else f"{cr_cnt} converged review(s)",
        })
    return badges


def _build_members_slice(
    conn: Any,
    *,
    now: float,
    cur_pid: int,
    wm: dict[str, Any],
    sc_cache: dict[str, Any] | None,
    existing_tables: set[str],
    is_all_scopes: bool,
    active_scope_id: str,
    target_scope_ids: list[str],
    target_marks: str,
    scope_map: dict[str, dict[str, Any]],
    root_scope: dict[str, Any],
    roster_rows: list[dict[str, Any]],
    all_steps_dicts: list[dict[str, Any]],
    steps_by_scope: dict[str, list[dict[str, Any]]],
    tip_to_canonical: dict[str, str],
    resolve_identity: Any,
    session_models: dict[str, str],
    live_streams: dict[str, dict[str, Any]],
    raw_live_activity: dict[str, dict[str, Any]],
    session_tele: dict[str, dict[str, Any]],
    last_msg_by_sender: dict[str, tuple[int | None, str]],
    cursor_max_by_session: dict[str, int],
    unread_by_session: dict[str, int],
    rt_liveness: dict[str, Any],
) -> dict[str, Any]:
    """Build active claims lookup, artifact annotation counts, and member cards with runtime liveness."""
    # 4. Claims slice (keyed by (wm["scopes"], wm["roster"], wm["claims"]))
    claims_wm_key = (wm["scopes"], wm["roster"], wm["claims"])
    claims_slot = sc_cache.get("claims_slot") if sc_cache is not None else None
    if claims_slot is not None and claims_slot[0] == claims_wm_key:
        raw_active_claims, claims_by_holder, lock_holder_by_path, lock_holder_by_base = claims_slot[1]
    else:
        claims_by_holder = {}
        lock_holder_by_path = {}
        lock_holder_by_base = {}
        raw_active_claims = [
            dict(r)
            for r in conn.execute(
                f"SELECT scope_id, item, holder_session, lease_gen, expires_ts, heartbeat_ts, ts "
                f"FROM claims WHERE scope_id IN ({target_marks}) AND expires_ts>? ORDER BY ts ASC",
                (*target_scope_ids, now),
            ).fetchall()
        ]
        for cl_r in raw_active_claims:
            chs, holder_lbl = resolve_identity(str(cl_r["holder_session"] or ""))
            item_str = str(cl_r["item"])
            if chs:
                claims_by_holder.setdefault(chs, []).append(item_str)
            norm_item = item_str.replace("\\", "/").strip().lower().lstrip("./")
            if norm_item and holder_lbl:
                lock_holder_by_path[norm_item] = holder_lbl
                base_item = os.path.basename(norm_item)
                if base_item:
                    if base_item not in lock_holder_by_base:
                        lock_holder_by_base[base_item] = holder_lbl
                    elif lock_holder_by_base[base_item] != holder_lbl:
                        lock_holder_by_base[base_item] = None
        if sc_cache is not None:
            sc_cache["claims_slot"] = (
                claims_wm_key,
                (raw_active_claims, claims_by_holder, lock_holder_by_path, lock_holder_by_base),
            )

    def _lookup_lock_holder(path_str: str = "", uri_str: str = "", name_str: str = "") -> str:
        for cand in (path_str, uri_str, name_str):
            raw_c = str(cand or "").replace("\\", "/").strip().lower()
            if not raw_c or raw_c.startswith(("http://", "https://", "swarm://")):
                continue
            norm_c = raw_c.lstrip("./")
            if norm_c in lock_holder_by_path:
                return lock_holder_by_path[norm_c]
            for lp, hl in lock_holder_by_path.items():
                if lp.endswith("/" + norm_c) or norm_c.endswith("/" + lp):
                    return hl
            base_c = os.path.basename(norm_c)
            if base_c and lock_holder_by_base.get(base_c):
                return str(lock_holder_by_base[base_c])
        return ""

    ann_wm_key = (wm["scopes"], wm["artifacts"])
    ann_slot = sc_cache.get("ann_slot") if sc_cache is not None else None
    if ann_slot is not None and ann_slot[0] == ann_wm_key:
        ann_counts_by_art = ann_slot[1]
    else:
        ann_counts_by_art = {}
        if "artifact_annotations" in existing_tables:
            for ar_cnt in conn.execute(
                f"SELECT artifact_id, COUNT(*) FROM artifact_annotations WHERE scope_id IN ({target_marks}) GROUP BY artifact_id",
                target_scope_ids,
            ):
                ann_counts_by_art[int(ar_cnt[0] or 0)] = int(ar_cnt[1] or 0)
        if sc_cache is not None:
            sc_cache["ann_slot"] = (ann_wm_key, ann_counts_by_art)

    active_steps_raw = (
        list(all_steps_dicts)
        if is_all_scopes
        else steps_by_scope.get(active_scope_id, [])
    )
    step_goal_by_child: dict[str, str] = {}
    step_state_by_child: dict[str, str] = {}
    step_ended_by_child: dict[str, float | None] = {}
    member_steps_map: dict[str, list[dict[str, Any]]] = {}
    for st in active_steps_raw:
        raw_cs = str(st.get("child_session") or "")
        cs = tip_to_canonical.get(raw_cs, raw_cs)
        if cs:
            member_steps_map.setdefault(cs, []).append(st)

    def _member_step_rank(s: dict[str, Any]) -> tuple[int, int]:
        st_raw = str(s.get("status") or "").lower()
        if st_raw == "active":
            tier = 0
        elif st_raw == "waiting":
            tier = 1
        elif _step_is_superseded(s) or st_raw == "skipped":
            tier = 4
        elif st_raw == "pending":
            tier = 3
        else:
            # Compare done vs non-superseded failed/blocked strictly by newest step_id
            tier = 2
        return (tier, -int(s.get("step_id") or 0))

    for cs, m_steps in member_steps_map.items():
        # Prioritize active > waiting > newest non-superseded done/failed > pending > skipped/superseded
        ranked = sorted(m_steps, key=_member_step_rank)
        top_st = ranked[0]
        wp = _json_load(top_st.get("work_packet_json"), {})
        if isinstance(wp, dict):
            step_goal_by_child[cs] = str(wp.get("objective") or wp.get("brief") or "")
        step_state_by_child[cs] = str(top_st.get("status") or "")
        step_ended_by_child[cs] = top_st.get("ended_ts")

    rt_active_sessions = {str(x) for x in (rt_liveness.get("active_sessions") or ()) if x}
    rt_sub_reg = {str(x) for x in (rt_liveness.get("subagent_registry_active") or ()) if x}
    rt_active_runners = rt_liveness.get("active_runners") or ()
    rt_boot_epoch = str(rt_liveness.get("boot_epoch_id") or "")

    members: list[dict[str, Any]] = []
    for r in roster_rows:
        d = dict(r)
        row_scope_id = str(d["scope_id"])
        row_scope = scope_map.get(row_scope_id) or root_scope
        row_scope_closed = bool(row_scope.get("state") == "closed" or row_scope.get("closed_ts") is not None)
        sid = str(d["child_session"])
        tip_sid = str(d.get("tip_session_id") or "")
        role_name = str(d.get("role_name") or _short(sid))
        profile = str(d.get("role_profile") or "")
        raw_state = str(d.get("state") or "active").lower()
        if raw_state == "retired" or (row_scope_closed and raw_state in ("idle", "sleeping", "waiting", "spawning")):
            eff_state = "retired"
            coarse_status = "departed"
            m_group = "retired"
            disp_state = "retired"
        elif raw_state == "dormant":
            eff_state = "dormant"
            coarse_status = "done"
            m_group = "settled"
            disp_state = "done"
        elif raw_state in ("active", "spawning"):
            eff_state = "active"
            coarse_status = "active"
            m_group = "team"
            disp_state = "working"
        elif raw_state == "error":
            eff_state = "error"
            coarse_status = "error"
            m_group = "team"
            disp_state = "error"
        elif raw_state == "paused":
            # Explicitly paused teammate: surface display_state='paused' while keeping waiting bucket.
            eff_state = "waiting"
            coarse_status = "waiting"
            m_group = "team"
            disp_state = "paused"
        else:
            # Persistent parked teammate ('waiting', legacy 'idle'/'sleeping')
            eff_state = "waiting"
            coarse_status = "waiting"
            m_group = "team"
            disp_state = "waiting"

        last_seen_ts = d.get("last_seen_ts")
        mem_live_stream: dict[str, Any] | None = None
        if eff_state not in ("retired", "dormant"):
            raw_ls = live_streams.get(sid) or (live_streams.get(tip_sid) if tip_sid else None)
            if isinstance(raw_ls, dict):
                active_tools = raw_ls.get("active_tools") if isinstance(raw_ls.get("active_tools"), dict) else {}
                first_tool = next(iter(active_tools.values()), None)
                active_tool_label = ""
                first_tool_name = ""
                first_tool_kind = ""
                if isinstance(first_tool, dict):
                    active_tool_label = str(first_tool.get("label") or first_tool.get("tool_name") or "")
                    first_tool_name = str(first_tool.get("tool_name") or "")
                    first_tool_kind = str(first_tool.get("activity_kind") or "")
                mem_live_stream = {
                    "session_id": str(raw_ls.get("session_id") or sid),
                    "phase": str(raw_ls.get("phase") or "idle"),
                    "active_tool_count": len(active_tools),
                    "active_tool_label": active_tool_label,
                    "active_tool_name": str(raw_ls.get("active_tool_name") or first_tool_name or ""),
                    "active_tool_kind": str(raw_ls.get("active_tool_kind") or first_tool_kind or ""),
                    "activity_kind": str(raw_ls.get("activity_kind") or ""),
                    "activity_detail": str(raw_ls.get("activity_detail") or ""),
                    "stream_gen": int(raw_ls.get("stream_gen") or 0),
                    "settled_ts": float(raw_ls.get("settled_ts") or 0.0),
                    "thinking_started_ts": float(raw_ls.get("thinking_started_ts") or 0.0),
                    "turn_started_ts": float(raw_ls.get("turn_started_ts") or 0.0),
                    "updated_ts": float(raw_ls.get("updated_ts") or 0.0),
                }
        mem_live_act: dict[str, Any] | None = None
        if eff_state in ("active", "spawning"):
            act_raw = raw_live_activity.get(sid) or (raw_live_activity.get(tip_sid) if tip_sid else None)
            if isinstance(act_raw, dict):
                act_updated_ts = float(act_raw.get("updated_ts") or act_raw.get("since_ts") or now)
                stream_unsettled = bool(mem_live_stream is not None and mem_live_stream.get("phase") != "settled")
                if (now - act_updated_ts) <= 300.0 or stream_unsettled:
                    mem_live_act = {
                        "kind": str(act_raw.get("kind") or "working"),
                        "activity_kind": str(act_raw.get("activity_kind") or ""),
                        "label": str(act_raw.get("label") or "Working"),
                        "detail": str(act_raw.get("detail") or ""),
                        "activity_detail": str(act_raw.get("activity_detail") or act_raw.get("detail") or ""),
                        "tool": str(act_raw.get("tool") or ""),
                        "since_ts": float(act_raw.get("since_ts") or act_updated_ts),
                        "updated_ts": act_updated_ts,
                    }

        live_ts_candidates = [
            float(last_seen_ts) if last_seen_ts else 0.0,
            float(mem_live_act["updated_ts"]) if mem_live_act else 0.0,
            float(mem_live_stream["updated_ts"]) if (mem_live_stream and mem_live_stream.get("phase") != "settled") else 0.0,
        ]
        eff_last_seen_ts = max(live_ts_candidates)
        quiet_s = max(0, int(now - eff_last_seen_ts)) if eff_last_seen_ts > 0.0 else None
        eff_stall_threshold = _stall_threshold_for_member(mem_live_act, mem_live_stream)
        stalled = bool(eff_state == "active" and quiet_s is not None and quiet_s >= eff_stall_threshold)

        row_owner_pid = int(d.get("owner_pid") or 0)
        row_boot_epoch = str(d.get("boot_epoch_id") or "").strip()
        row_sub_id = str(d.get("subagent_id") or "").strip()
        cands_rt = {x for x in (sid, tip_sid, row_sub_id) if x}
        is_rt_live = bool(
            (cands_rt & rt_active_sessions)
            or (cands_rt & rt_sub_reg)
            or any((row_scope_id, c) in rt_active_runners or c in rt_active_runners for c in cands_rt)
            or mem_live_act is not None
            or (mem_live_stream is not None and mem_live_stream.get("phase") != "settled")
        )
        db_orphaned = bool(int(d.get("orphaned") or 0))
        orphan_reason = ""
        is_orphaned = False
        if not row_scope_closed and eff_state not in ("retired", "dormant"):
            if db_orphaned:
                is_orphaned = True
                orphan_reason = "boot_reconcile"
            elif eff_state in ("active", "spawning") and not is_rt_live:
                if row_owner_pid > 0 and row_owner_pid != cur_pid and not _pid_is_alive(row_owner_pid):
                    is_orphaned = True
                    orphan_reason = "dead_owner_pid"
                elif rt_boot_epoch and row_boot_epoch and row_boot_epoch != rt_boot_epoch:
                    is_orphaned = True
                    orphan_reason = "stale_boot_epoch"
        runtime_liveness = {
            "live": bool(is_rt_live),
            "orphaned": is_orphaned,
            "orphan_reason": orphan_reason,
            "owner_pid": row_owner_pid,
            "boot_epoch_id": row_boot_epoch,
            "quiet_s": quiet_s,
            "stalled": stalled,
        }
        last_read = cursor_max_by_session.get(sid, 0)
        unread_cnt = int(unread_by_session.get(sid, 0))
        m_steps = member_steps_map.get(sid, [])
        tasks_done, _, tasks_total = _step_counts_honest(m_steps)
        wake_count = int(d.get("wake_count") or 0)
        turns_count = max(wake_count + (1 if d.get("started_ts") else 0), tasks_done)
        task_history = [
            {
                "step_id": int(x["step_id"]),
                "name": str(x.get("name") or ""),
                "status": str(x.get("status") or "pending"),
                "attempt": int(x.get("attempt") or 1),
            }
            for x in sorted(m_steps, key=lambda s: int(s.get("step_id") or 0), reverse=True)[:8]
        ]
        active_task: dict[str, Any] | None = None
        for x in sorted(m_steps, key=_member_step_rank):
            if _step_is_superseded(x):
                continue
            st_x = str(x.get("status") or "").lower()
            if st_x == "done":
                break
            if st_x in ("active", "waiting", "failed", "blocked"):
                x_wp = _json_load(x.get("work_packet_json"), {})
                x_obj = str(x_wp.get("objective") or x_wp.get("brief") or "") if isinstance(x_wp, dict) else ""
                active_task = {
                    "step_id": int(x["step_id"]),
                    "name": str(x.get("name") or ""),
                    "status": str(x.get("status") or "pending"),
                    "attempt": int(x.get("attempt") or 1),
                    "objective": _clean_objective(x_obj, fallback=str(x.get("name") or profile or role_name)),
                }
                break

        raw_goal = step_goal_by_child.get(sid, "")
        lm_seq, lm_preview = last_msg_by_sender.get(sid, (None, ""))
        mem_since_ts: float | None = None
        if eff_state in ("active", "spawning"):
            mem_since_ts = (
                (mem_live_act or {}).get("since_ts")
                or ((mem_live_stream or {}).get("thinking_started_ts") or None)
                or ((mem_live_stream or {}).get("turn_started_ts") or None)
                or last_seen_ts
                or d.get("started_ts")
            )
        elif eff_state in ("retired", "dormant"):
            mem_since_ts = d.get("stopped_ts") or d.get("last_turn_end_ts") or last_seen_ts or d.get("started_ts")
        else:
            mem_since_ts = d.get("last_turn_end_ts") or last_seen_ts or d.get("started_ts")
        mem_tele = session_tele.get(sid) or {"calls": 0, "tool_calls": 0, "tokens": 0, "cost_usd": 0.0}
        raw_top_step = str(step_state_by_child.get(sid) or "").strip().lower()
        if raw_top_step in ("skipped", "cancelled", "canceled"):
            member_final_step_state = "cancelled"
        elif raw_top_step:
            member_final_step_state = raw_top_step
        elif row_scope_closed and _is_scope_cancelled(row_scope):
            member_final_step_state = "cancelled"
        else:
            member_final_step_state = eff_state
        av_role = _normalize_avatar_role(profile, role_name)
        row_depth = int(row_scope.get("depth") or 0)
        is_lead_member = bool(
            av_role in ("coordinator", "lead")
            or _is_coordinator_role(profile)
            or (row_depth > 0 and sid == str(row_scope.get("owner_session") or ""))
        )
        members.append(
            {
                "scope_id": row_scope_id,
                "parent_scope_id": str(row_scope.get("parent_scope_id") or ""),
                "scope_label": row_scope["label"],
                "scope_depth": row_depth,
                "workstream_id": "",
                "is_lead": is_lead_member,
                "pod_label": "",
                "session": sid,
                "child": _short(sid),
                "tip_session_id": tip_sid,
                "subagent_id": d.get("subagent_id") or "",
                "role": role_name,
                "name": role_name,
                "kind": profile,
                "role_profile": profile,
                "avatar_role": av_role,
                "friendly_role": _friendly_role_label(profile, av_role),
                "group": m_group,
                "status": coarse_status,
                "status_raw": raw_state,
                "state": eff_state,
                "display_state": disp_state,
                "final_step_state": member_final_step_state,
                "waiting_on": "",
                "waiting_on_workers": [],
                "activity_kind": "",
                "activity_detail": "",
                "tool_name": "",
                "thinking_since_ts": None,
                "live_activity": mem_live_act,
                "live_stream": mem_live_stream,
                "since_ts": mem_since_ts,
                "telemetry": dict(mem_tele),
                "badges": [],
                "parent_session": d.get("parent_session") or "",
                "model": str(d.get("model") or (session_models.get(tip_sid) if tip_sid else "") or session_models.get(sid) or ""),
                "provider": d.get("provider") or "",
                "worktree_path": d.get("worktree_path") or "",
                "ephemeral": bool(d.get("ephemeral")),
                "wake_count": wake_count,
                "turns_count": turns_count,
                "tasks_done": tasks_done,
                "tasks_total": tasks_total,
                "active_task": active_task,
                "task_history": task_history,
                "goal": _clean_preview(raw_goal, 400),
                "objective": _clean_objective(raw_goal, fallback=profile or role_name),
                "last_seq": lm_seq,
                "last_message_preview": lm_preview,
                "active_claims": claims_by_holder.get(sid, []),
                "unread": unread_cnt,
                "last_read": last_read,
                "last_seen_s": quiet_s,
                "last_seen_ts": last_seen_ts,
                "last_turn_end_ts": d.get("last_turn_end_ts"),
                "started_ts": d.get("started_ts"),
                "stopped_ts": d.get("stopped_ts"),
                "quiet_s": quiet_s,
                "stalled": stalled,
                "orphaned": is_orphaned,
                "orphan_reason": orphan_reason,
                "runtime_liveness": runtime_liveness,
                "channels": d.get("channels") or "main",
            }
        )
    if is_all_scopes:
        members.sort(
            key=lambda m: (
                0 if m["state"] == "active" else (1 if m["state"] == "error" else (2 if m["state"] == "waiting" else 3)),
                int(m.get("scope_depth") or 0),
                float(m.get("started_ts") or 0),
            )
        )
    return {
        "claims_wm_key": claims_wm_key,
        "raw_active_claims": raw_active_claims,
        "claims_by_holder": claims_by_holder,
        "lookup_lock_holder": _lookup_lock_holder,
        "ann_counts_by_art": ann_counts_by_art,
        "active_steps_raw": active_steps_raw,
        "step_state_by_child": step_state_by_child,
        "member_steps_map": member_steps_map,
        "rt_boot_epoch": rt_boot_epoch,
        "members": members,
    }
