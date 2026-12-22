"""Step classification, dependency parsing, campaign summary, mission phase HUD, and steps slice builder."""

from __future__ import annotations

import re
import time
from typing import Any

from .room_auth import (
    _gate_label,
    _json_load,
    _table_columns,
    load_bus,
)
from .labels import (
    _clean_preview,
    _friendly_role_label,
    _is_coordinator_role,
    _normalize_avatar_role,
)

_TERMINAL_SCOPE_STATES = frozenset({"closed", "closing", "cancelled", "canceled"})
_TERMINAL_STEP_STATES = frozenset({"done", "skipped", "cancelled", "canceled"})
_TRANSIENT_INTERRUPT_REASONS = frozenset(
    {
        "interrupted_during_api_call",
        "api_error",
        "timeout",
        "timed_out",
        "rate_limit",
        "connection_error",
        "stream_drop",
        "network_error",
        "overloaded",
    }
)


def _is_transient_interrupt_reason(reason: Any) -> bool:
    """Delegate to ``bus.is_transient_interrupt_reason`` (SSOT in ``_bus/scope_ops.py``)."""
    try:
        bus_mod = load_bus()
        fn = getattr(bus_mod, "is_transient_interrupt_reason", None) if bus_mod is not None else None
        if callable(fn):
            return bool(fn(reason))
    except Exception:
        pass
    low = str(reason or "").strip().lower()
    if not low:
        return False
    return low in _TRANSIENT_INTERRUPT_REASONS or low.startswith("interrupted_during_")


def _is_user_owned_pause(scope_or_lp: Any) -> bool:
    """Delegate to ``bus.is_user_owned_pause`` (SSOT in ``_bus/scope_ops.py``)."""
    try:
        bus_mod = load_bus()
        fn = getattr(bus_mod, "is_user_owned_pause", None) if bus_mod is not None else None
        if callable(fn):
            return bool(fn(scope_or_lp))
    except Exception:
        pass
    if isinstance(scope_or_lp, dict):
        return bool(scope_or_lp.get("user_stopped") or scope_or_lp.get("user_owned"))
    return False


def _is_auto_placeholder_step(step_row: Any) -> bool:
    """True for untouched/superseded auto-placeholder steps (e.g. coder-1/coder-2/verifier-1)."""
    if not isinstance(step_row, dict):
        return False
    if step_row.get("auto_placeholder") or step_row.get("superseded_by_step_id"):
        return True
    wp = step_row.get("work_packet")
    if not isinstance(wp, dict) and step_row.get("work_packet_json"):
        wp = _json_load(step_row.get("work_packet_json"), {})
    if isinstance(wp, dict):
        if wp.get("superseded_by_step_id") or wp.get("superseded_by"):
            return True
        if wp.get("auto_placeholder") and not str(step_row.get("child_session") or step_row.get("assignee") or "").strip():
            return True
    return False


def _is_ignored_stopped_step(step_row: Any, scope_cancelled: bool = False) -> bool:
    """Unified exclusion predicate shared by Tasks bar and PausedScopeCard."""
    if not isinstance(step_row, dict):
        return True
    return bool(
        _step_is_superseded(step_row)
        or _is_auto_placeholder_step(step_row)
        or _is_orch_skipped_step(step_row, scope_cancelled)
    )


def _extract_oracle_project_root(scope_row: Any) -> str:
    """Return persisted ``oracle_manifest_json.toolchain.project_root`` if present."""
    if not isinstance(scope_row, dict):
        return ""
    raw = scope_row.get("oracle_manifest_json")
    manifest = _json_load(raw, {}) if isinstance(raw, str) else (raw if isinstance(raw, dict) else {})
    if not isinstance(manifest, dict):
        return ""
    tc = manifest.get("toolchain") if isinstance(manifest.get("toolchain"), dict) else {}
    return str(tc.get("project_root") or manifest.get("project_root") or "").strip()


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val) if val is not None and val != "" else default
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(float(val)) if val is not None and val != "" else default
    except (TypeError, ValueError):
        return default


def _build_budget_summary(
    scope_row: Any,
    *,
    conn: Any = None,
    cost_usd: float | None = None,
    token_summary: dict[str, Any] | None = None,
    wall_seconds: float | None = None,
    files_changed: int | None = None,
    raw_budget_override: Any = None,
    max_cost_override: float | None = None,
    freeze_action_default: str = "pause_workers",
) -> dict[str, Any]:
    """Build canonical ``budget_summary`` delegating to ``bus.build_budget_summary`` (SB-02)."""
    srow = scope_row if isinstance(scope_row, dict) else {}
    sid = str(srow.get("scope_id") or "").strip()
    delegated: dict[str, Any] | None = None
    if raw_budget_override is None and max_cost_override is None:
        try:
            bus_mod = load_bus()
            fn = getattr(bus_mod, "build_budget_summary", None) if bus_mod is not None else None
            if callable(fn) and srow:
                res = None
                if conn is not None and sid:
                    try:
                        res = fn(conn, sid, token_summary=token_summary)
                    except TypeError:
                        res = None
                if res is None:
                    res = fn(srow)
                if isinstance(res, dict):
                    delegated = res
        except Exception:
            delegated = None

    raw_b = raw_budget_override if raw_budget_override is not None else srow.get("budget_json")
    b_dict = _json_load(raw_b, {}) if isinstance(raw_b, str) else (raw_b if isinstance(raw_b, dict) else {})
    if not isinstance(b_dict, dict):
        b_dict = {}
    b_limits = b_dict.get("limits") if isinstance(b_dict.get("limits"), dict) else {}
    b_usage = b_dict.get("usage") if isinstance(b_dict.get("usage"), dict) else {}
    d_limits = delegated.get("limits") if isinstance(delegated, dict) and isinstance(delegated.get("limits"), dict) else {}
    d_usage = delegated.get("usage") if isinstance(delegated, dict) and isinstance(delegated.get("usage"), dict) else {}

    max_tokens = _safe_int(
        d_limits.get("max_tokens")
        if "max_tokens" in d_limits
        else b_limits.get("max_tokens", b_dict.get("max_tokens"))
    )
    max_uncached = _safe_int(
        d_limits.get("max_uncached_tokens")
        if "max_uncached_tokens" in d_limits
        else b_limits.get("max_uncached_tokens", b_dict.get("max_uncached_tokens"))
    )
    raw_mc = (
        max_cost_override
        if max_cost_override is not None
        else (
            d_limits.get("max_cost_usd")
            if "max_cost_usd" in d_limits
            else b_limits.get("max_cost_usd", b_dict.get("max_cost_usd"))
        )
    )
    max_cost = _safe_float(raw_mc)
    max_wall = _safe_int(
        d_limits.get("max_wall_seconds")
        if "max_wall_seconds" in d_limits
        else b_limits.get("max_wall_seconds", b_dict.get("max_wall_seconds"))
    )
    max_files = _safe_int(
        d_limits.get("max_files_changed")
        if "max_files_changed" in d_limits
        else b_limits.get("max_files_changed", b_dict.get("max_files_changed"))
    )

    ts = token_summary if isinstance(token_summary, dict) else {}
    ts_in = _safe_int(ts.get("input_tokens"))
    ts_out = _safe_int(ts.get("output_tokens"))
    ts_cr = _safe_int(ts.get("cache_read_tokens"))
    ts_cw = _safe_int(ts.get("cache_write_tokens"))
    ts_rs = _safe_int(ts.get("reasoning_tokens"))
    has_ts_tokens = (ts_in + ts_out + ts_cr + ts_cw) > 0
    if has_ts_tokens:
        # Authoritative live/DB token_summary matches Desktop footer byte-for-byte (never blend stale budget_json).
        in_tok = ts_in
        out_tok = ts_out
        cr_tok = ts_cr
        cw_tok = ts_cw
        rs_tok = ts_rs or _safe_int(d_usage.get("reasoning_tokens") or b_usage.get("reasoning_tokens"))
        uncached = in_tok + out_tok
        total_tokens = uncached + cr_tok + cw_tok
    else:
        in_tok = _safe_int(d_usage.get("input_tokens") or b_usage.get("input_tokens"))
        out_tok = _safe_int(d_usage.get("output_tokens") or b_usage.get("output_tokens"))
        cr_tok = _safe_int(d_usage.get("cache_read_tokens") or b_usage.get("cache_read_tokens"))
        cw_tok = _safe_int(d_usage.get("cache_write_tokens") or b_usage.get("cache_write_tokens"))
        rs_tok = _safe_int(d_usage.get("reasoning_tokens") or b_usage.get("reasoning_tokens"))
        b_uncached = _safe_int(d_usage.get("uncached_tokens") or b_usage.get("uncached_tokens"))
        uncached = max(b_uncached, in_tok + out_tok)
        b_total_tok = _safe_int(d_usage.get("tokens") or b_usage.get("tokens"))
        total_tokens = max(b_total_tok, uncached + cr_tok + cw_tok)

    eff_cost = (
        float(cost_usd)
        if cost_usd is not None
        else _safe_float(d_usage.get("cost_usd", b_usage.get("cost_usd", b_dict.get("cost_usd"))))
    )
    eff_cost = round(max(0.0, eff_cost), 4)
    in_cost_status = str(
        ts.get("cost_status")
        or d_usage.get("cost_status")
        or b_usage.get("cost_status")
        or ""
    ).strip().lower()
    if eff_cost <= 0.0:
        raw_cost_status = "unknown"
    elif in_cost_status == "estimated":
        raw_cost_status = "estimated"
    else:
        raw_cost_status = "priced"

    eff_wall = round(
        max(0.0, float(wall_seconds) if wall_seconds is not None else _safe_float(d_usage.get("wall_seconds", b_usage.get("wall_seconds")))),
        1,
    )
    eff_files = max(
        0,
        int(files_changed) if files_changed is not None else _safe_int(d_usage.get("files_changed", b_usage.get("files_changed"))),
    )

    ratios: list[tuple[str, float]] = []
    if max_tokens > 0:
        ratios.append(("max_tokens", (total_tokens / max_tokens) * 100.0))
    if max_uncached > 0:
        ratios.append(("max_uncached_tokens", (uncached / max_uncached) * 100.0))
    if max_cost > 0.0:
        ratios.append(("max_cost_usd", (eff_cost / max_cost) * 100.0))
    if max_wall > 0:
        ratios.append(("max_wall_seconds", (eff_wall / max_wall) * 100.0))
    if max_files > 0:
        ratios.append(("max_files_changed", (eff_files / max_files) * 100.0))

    unlimited = len(ratios) == 0
    if unlimited:
        pct_used: float | None = None
        binding_limit = ""
    else:
        binding_limit, max_pct = max(ratios, key=lambda pair: pair[1])
        pct_used = round(max_pct, 1)

    explicit_status = str((delegated or {}).get("status") or b_dict.get("status") or "").strip().lower()
    reserve_locked = bool((delegated or {}).get("reserve_locked") or b_dict.get("reserve_locked"))
    freeze_reason = str((delegated or {}).get("freeze_reason") or b_dict.get("freeze_reason") or "").strip()
    is_frozen = bool(
        (delegated or {}).get("frozen")
        or b_dict.get("frozen")
        or explicit_status == "freeze_100"
        or (not unlimited and pct_used is not None and pct_used >= 100.0)
    )
    if is_frozen:
        status = "freeze_100"
    elif reserve_locked or explicit_status == "reserve_locked":
        status = "reserve_locked"
    elif explicit_status in ("warn_80", "warn") or (not unlimited and pct_used is not None and pct_used >= 80.0):
        status = "warn_80"
    else:
        status = "ok"

    source = str((delegated or {}).get("source") or b_dict.get("source") or ("none" if unlimited else "explicit")).strip()
    if source == "none" and not unlimited:
        source = "explicit"
    freeze_action = str(
        (delegated or {}).get("freeze_action")
        or b_dict.get("freeze_action")
        or freeze_action_default
        or "pause_workers"
    ).strip().lower()
    if freeze_action not in ("warn", "pause_workers", "pause_all"):
        freeze_action = "pause_workers"

    return {
        "unlimited": unlimited,
        "status": status,
        "phase": status,
        "frozen": is_frozen,
        "budget_frozen": is_frozen,
        "limits": {
            "max_tokens": max_tokens,
            "max_uncached_tokens": max_uncached,
            "max_cost_usd": round(max_cost, 4),
            "max_wall_seconds": max_wall,
            "max_files_changed": max_files,
        },
        "usage": {
            "tokens": total_tokens,
            "uncached_tokens": uncached,
            "cache_read_tokens": cr_tok,
            "cache_write_tokens": cw_tok,
            "reasoning_tokens": rs_tok,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "cost_usd": eff_cost,
            "cost_status": raw_cost_status,
            "wall_seconds": eff_wall,
            "files_changed": eff_files,
        },
        "cost_status": raw_cost_status,
        "pct_used": pct_used,
        "binding_limit": binding_limit,
        "binding_dim": binding_limit,
        "source": source,
        "reserve_locked": reserve_locked,
        "freeze_reason": freeze_reason if is_frozen else "",
        "freeze_action": freeze_action,
    }

def _build_campaign_summary(
    conn: Any,
    *,
    existing_tables: set[str],
    scope_cols: set[str],
    target_scope_ids: list[str],
    root_swarm_id: str,
    active_scope_id: str,
    active_row: dict[str, Any],
    root_scope: dict[str, Any],
    artifacts: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Return lightweight v18 ``campaign`` summary for active/root scope, or ``None``."""
    if "campaigns" not in existing_tables:
        return None
    try:
        camp_cols = _table_columns(conn, "campaigns")
        if not camp_cols:
            return None
        scope_cands = list(dict.fromkeys(s for s in (active_scope_id, root_swarm_id, *target_scope_ids) if s))
        if not scope_cands:
            return None
        marks = ",".join("?" * len(scope_cands))
        where_parts = [f"scope_id IN ({marks})"] if "scope_id" in camp_cols else []
        params: list[Any] = list(scope_cands) if "scope_id" in camp_cols else []
        if "root_swarm_id" in camp_cols and root_swarm_id:
            where_parts.append("root_swarm_id=?")
            params.append(root_swarm_id)
        if not where_parts:
            return None
        order_col = "updated_ts" if "updated_ts" in camp_cols else ("created_ts" if "created_ts" in camp_cols else "rowid")
        crow = conn.execute(
            f"SELECT * FROM campaigns WHERE ({' OR '.join(where_parts)}) ORDER BY {order_col} DESC LIMIT 1",
            tuple(params),
        ).fetchone()
    except Exception:
        return None
    if crow is None:
        return None

    cd = dict(crow)
    cid = str(cd.get("campaign_id") or cd.get("id") or "")
    if not cid:
        return None

    epochs_out: list[dict[str, Any]] = []
    if "epochs" in existing_tables:
        try:
            ep_cols = _table_columns(conn, "epochs")
            ep_order = "epoch_num ASC" if "epoch_num" in ep_cols else "id ASC"
            for er in conn.execute(
                f"SELECT * FROM epochs WHERE campaign_id=? ORDER BY {ep_order} LIMIT 24",
                (cid,),
            ).fetchall():
                ed = dict(er)
                epochs_out.append(
                    {
                        "epoch_num": int(ed.get("epoch_num") or len(epochs_out) + 1),
                        "state": str(ed.get("state") or "pending"),
                        "outcome": str(ed.get("outcome") or ""),
                        "summary": _clean_preview(str(ed.get("summary") or ed.get("capsule_summary") or ""), 140),
                        "cost_usd": round(float(ed.get("cost_usd") or 0.0), 4),
                        "verified": bool(
                            ed.get("verified")
                            or str(ed.get("outcome") or "").strip().lower() in ("pass", "passed", "verified")
                            or str(ed.get("state") or "").strip().lower() == "verified"
                        ),
                        "started_ts": ed.get("started_ts"),
                        "ended_ts": ed.get("ended_ts"),
                    }
                )
        except Exception:
            epochs_out = []

    backlog_counts = {"pending": 0, "active": 0, "done": 0, "failed": 0, "rejected": 0, "total": 0}
    if "backlog_items" in existing_tables:
        try:
            for st_val, cnt_val in conn.execute(
                "SELECT COALESCE(status, 'pending'), COUNT(*) FROM backlog_items WHERE campaign_id=? GROUP BY status",
                (cid,),
            ).fetchall():
                st_k = str(st_val or "pending").strip().lower()
                cnt_i = int(cnt_val or 0)
                backlog_counts["total"] += cnt_i
                if st_k in backlog_counts:
                    backlog_counts[st_k] += cnt_i
                else:
                    backlog_counts[st_k] = cnt_i
        except Exception:
            pass

    raw_budget = _json_load(cd.get("budget_json"), {}) if cd.get("budget_json") else {}
    if (not raw_budget) and "budget_json" in scope_cols:
        try:
            brow = conn.execute(
                "SELECT budget_json FROM scopes WHERE scope_id=? LIMIT 1",
                (str(cd.get("scope_id") or active_scope_id),),
            ).fetchone()
            if brow is not None and brow[0]:
                raw_budget = _json_load(brow[0], {})
        except Exception:
            raw_budget = {}
    b_dict = raw_budget if isinstance(raw_budget, dict) else {}
    max_cost = float(cd.get("max_cost_usd") or b_dict.get("max_cost_usd") or 0.0)
    spent_cost = float(
        cd.get("total_cost_usd")
        if cd.get("total_cost_usd") is not None
        else (b_dict.get("cost_usd") or sum(float(e.get("cost_usd") or 0.0) for e in epochs_out))
    )
    bs = _build_budget_summary(
        active_row,
        cost_usd=spent_cost,
        raw_budget_override=b_dict,
        max_cost_override=max_cost,
    )
    budget_status = {
        **bs,
        "cost_usd": bs["usage"]["cost_usd"],
        "max_cost_usd": bs["limits"]["max_cost_usd"],
    }

    digest_preview = _clean_preview(str(cd.get("morning_digest") or ""), 280)
    if not digest_preview:
        for a in artifacts:
            if str(a.get("name") or "").strip().lower() == "morning_digest.md":
                digest_preview = _clean_preview(str(a.get("body") or ""), 280)
                break
    if not digest_preview:
        try:
            drow = conn.execute(
                f"SELECT body FROM artifacts WHERE scope_id IN ({marks}) AND lower(name)='morning_digest.md' ORDER BY id DESC LIMIT 1",
                tuple(scope_cands),
            ).fetchone()
            if drow is not None and drow[0]:
                digest_preview = _clean_preview(str(drow[0]), 280)
        except Exception:
            pass

    return {
        "campaign_id": cid,
        "scope_id": str(cd.get("scope_id") or active_scope_id),
        "mode": str(cd.get("mode") or "bounded"),
        "state": str(cd.get("state") or "active"),
        "goal": _clean_preview(str(cd.get("goal") or ""), 200),
        "current_epoch": int(cd.get("current_epoch") or (epochs_out[-1]["epoch_num"] if epochs_out else 1)),
        "max_epochs": int(cd.get("max_epochs") or 10),
        "epochs": epochs_out,
        "backlog_counts": backlog_counts,
        "budget_status": budget_status,
        "morning_digest_preview": digest_preview,
    }


def _compute_mission_phase(
    *,
    now: float,
    run_status: str,
    scope_cancelled: bool,
    steps: list[dict[str, Any]],
    steps_done: int,
    steps_total: int,
    bb_checks: dict[str, Any],
    bb_reviews: list[dict[str, Any]],
    members: list[dict[str, Any]],
    summary_progress: dict[str, Any],
    active_row: dict[str, Any],
    goal: str,
    verif_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute SQLite-derived mission phase HUD telemetry with zero invented metrics."""
    chk_sum = bb_checks.get("summary") or {}
    checks_passed = int(chk_sum.get("passed") or 0)
    checks_failed = int(chk_sum.get("failed") or 0)
    checks_pending = int(chk_sum.get("pending") or 0)
    raw_checks_total = chk_sum.get("total")
    try:
        checks_total = int(raw_checks_total) if raw_checks_total is not None else (checks_passed + checks_failed + checks_pending)
    except (TypeError, ValueError):
        checks_total = checks_passed + checks_failed + checks_pending
    checks_total = max(checks_total, checks_passed + checks_failed + checks_pending)
    vs = verif_summary if isinstance(verif_summary, dict) else {}
    has_writer_steps = bool(vs.get("has_writer_steps"))
    has_judge_pass = bool(vs.get("has_judge_pass"))
    has_converged_review = bool(vs.get("has_converged_review"))
    judge_pass_steps = list(vs.get("judge_pass_steps") or ())
    converged_review_ids = list(vs.get("converged_review_ids") or ())
    closed_by_val = str(active_row.get("closed_by") or "").strip().lower()
    is_forced_close = closed_by_val == "forced"
    independently_verified = bool((has_judge_pass or has_converged_review) and not is_forced_close)
    reviews_passed = len(judge_pass_steps) + len(converged_review_ids)
    open_reviews = sum(1 for r in bb_reviews if str(r.get("state") or "").lower() == "open")
    awaiting_qa = max(int(summary_progress.get("review") or 0), open_reviews)
    active_workers = sum(
        1 for m in members
        if m.get("state") == "active"
        and m.get("group") != "retired"
        and str(m.get("avatar_role") or "") not in ("coordinator", "lead", "primary")
        and not _is_coordinator_role(str(m.get("role_profile") or ""))
    )

    non_sup_steps = [s for s in steps if not s.get("superseded")]
    has_non_verifier_active = any(
        str(s.get("status") or "").lower() == "active"
        and not bool(s.get("requires_verdict"))
        and _normalize_avatar_role(str(s.get("role_profile") or ""), str(s.get("name") or ""))
        not in ("verifier", "auditor", "critic", "breaker", "coordinator", "lead")
        for s in non_sup_steps
    )
    has_reopened_signal = any(
        int(s.get("attempt") or 1) > 1
        and str(s.get("status") or "").lower() in ("active", "pending", "waiting", "failed", "blocked")
        for s in non_sup_steps
    ) or any(
        int(r.get("round") or 1) > 1 and str(r.get("state") or "").lower() == "open"
        for r in bb_reviews
    ) or (
        run_status == "running" and checks_failed > 0 and has_non_verifier_active and steps_done > 0
    )

    is_cancelled = bool(scope_cancelled or run_status == "cancelled")
    has_active_step = any(str(s.get("status") or "").lower() == "active" for s in non_sup_steps)
    if is_cancelled:
        current = "cancelled"
        completed: list[str] = []
        if members or steps:
            completed.append("launch")
        if steps:
            completed.append("plan")
        if steps_done > 0:
            completed.append("build")
    elif run_status in ("closed", "done"):
        current = "shipped"
        if independently_verified:
            completed = ["launch", "plan", "build", "verify", "shipped"]
        else:
            completed = ["launch", "plan"]
            if steps_done > 0 or has_writer_steps:
                completed.append("build")
            completed.append("shipped")
    elif has_reopened_signal:
        current = "reopened"
        completed = ["launch", "plan", "build"]
    elif (
        awaiting_qa > 0
        or (
            (checks_passed + checks_failed > 0 or bb_reviews)
            and steps_total > 0
            and steps_done >= max(1, steps_total - 1)
        )
    ):
        current = "verify"
        completed = ["launch", "plan", "build"]
    elif steps_done > 0 or has_active_step or active_workers > 0:
        current = "build"
        completed = ["launch", "plan"]
    elif len(steps) > 0 or bool(goal) or len(members) > 0:
        current = "plan"
        completed = ["launch"]
    else:
        current = "launch"
        completed = []

    step_end_times = [
        float(s["ended_ts"])
        for s in non_sup_steps
        if str(s.get("status") or "").lower() == "done" and s.get("ended_ts")
    ]
    if step_end_times:
        last_progress_ts: float | None = max(step_end_times)
    else:
        seen_vals = [float(m["last_seen_ts"]) for m in members if m.get("last_seen_ts")]
        last_progress_ts = max(seen_vals) if seen_vals else None

    start_candidates = [float(s["started_ts"]) for s in non_sup_steps if s.get("started_ts")]
    start_ref = min(start_candidates) if start_candidates else float(active_row.get("created_ts") or 0.0)
    if steps_done > 0 and start_ref > 0.0:
        end_ref = (
            float(active_row.get("closed_ts") or last_progress_ts or now)
            if run_status in ("closed", "done", "cancelled")
            else now
        )
        elapsed_mins = max(0.25, (end_ref - start_ref) / 60.0)
        velocity_ppm = round(steps_done / elapsed_mins, 2)
    else:
        velocity_ppm = 0.0

    labels = {
        "launch": "Launch",
        "plan": "Plan",
        "build": "Build",
        "verify": "Verify",
        "reopened": "Reopened",
        "shipped": "Shipped",
        "cancelled": "Cancelled",
    }
    return {
        "current": current,
        "phase": current,
        "label": labels.get(current, current.title()),
        "completed": completed,
        "steps_done": int(steps_done),
        "steps_total": int(steps_total),
        "checks_passed": checks_passed,
        "checks_failed": checks_failed,
        "checks_pending": checks_pending,
        "checks_total": checks_total,
        "reviews_passed": reviews_passed,
        "active_workers": active_workers,
        "awaiting_qa": awaiting_qa,
        "velocity_ppm": velocity_ppm,
        "last_progress_ts": last_progress_ts,
        "verified": independently_verified,
        "cancelled": is_cancelled,
    }


def _extract_dep_edges(raw_deps: Any) -> tuple[list[int], list[tuple[int, str]]]:
    """Parse list, scalar, or dict ``depends_on_json`` into flat ids and ``(dep_step_id, edge_kind)``."""
    flat: list[int] = []
    edges: list[tuple[int, str]] = []
    seen_flat: set[int] = set()
    seen_edges: set[tuple[int, str]] = set()

    def _add(val: Any, kind: str) -> None:
        if isinstance(val, bool) or val is None:
            return
        if isinstance(val, dict):
            handled = False
            for direct_k in ("step_id", "id", "target", "target_step_id"):
                if direct_k in val and val[direct_k] is not None:
                    _add(val[direct_k], str(val.get("kind") or kind or "all"))
                    handled = True
            for key in ("all", "any", "on_fail"):
                if key in val:
                    _add(val[key], key)
                    handled = True
            quorum = val.get("quorum")
            if isinstance(quorum, dict) and "of" in quorum:
                _add(quorum["of"], "quorum")
                handled = True
            if handled:
                return
            return
        if isinstance(val, (list, tuple, set)):
            for item in val:
                _add(item, kind)
            return
        try:
            s_val = str(val).strip()
            if s_val.startswith(("step:", "step-")):
                s_val = s_val[5:].strip()
            sid = int(s_val)
        except (TypeError, ValueError):
            return
        if sid <= 0:
            return
        if sid not in seen_flat:
            seen_flat.add(sid)
            flat.append(sid)
        ek = (sid, kind)
        if ek not in seen_edges:
            seen_edges.add(ek)
            edges.append(ek)

    _add(raw_deps, "all")
    return flat, edges


def parse_dep_step_ids(raw_deps: Any) -> list[int]:
    """Return deduplicated dependency step IDs from any ``depends_on_json`` shape."""
    parsed = _json_load(raw_deps, []) if isinstance(raw_deps, str) else raw_deps
    flat, _ = _extract_dep_edges(parsed)
    return flat


def _step_is_superseded(step: dict[str, Any]) -> bool:
    if step.get("superseded"):
        return True
    wp = step.get("work_packet")
    if not isinstance(wp, dict):
        raw_wp = step.get("work_packet_json")
        wp = _json_load(raw_wp, {}) if raw_wp else {}
    return bool(isinstance(wp, dict) and wp.get("superseded_by"))


_SCOPE_CANCEL_SUMMARY_RE = re.compile(
    r"\b(?:cancel(?:led|ed)?|halted|aborted|user halted|stopped by user|killed)\b",
    re.IGNORECASE,
)
_EVIDENCE_SLUG_RE = re.compile(r"^(?:evidence|check|verdict|auto)[-_:/][0-9a-f]{4,}$", re.IGNORECASE)
_SHELL_CD_PREFIX_RE = re.compile(
    r"^(?:(?:cd|set-location|pushd)\s+(?:\"[^\"]+\"|'[^']+'|[^&;\n]+?)\s*(?:&&|;)\s*)+",
    re.IGNORECASE,
)


_CANCELLED_CLOSED_BY = frozenset({"cancelled", "canceled", "user_stop", "user_cancel", "aborted"})


def _is_scope_cancelled(scope_row: dict[str, Any] | None) -> bool:
    """Return True strictly when a scope's canonical state/closed_by marks it cancelled.

    Never regex-scan deliverable `summary` prose: summaries routinely mention domain words
    like "cancel" (e.g. "cancel orders", "build queue + cancel") on completed, verified swarms.
    """
    if not isinstance(scope_row, dict):
        return False
    st = str(scope_row.get("state") or "").strip().lower()
    if st in ("cancelled", "canceled"):
        return True
    cb = str(scope_row.get("closed_by") or "").strip().lower()
    if cb in _CANCELLED_CLOSED_BY:
        return True
    return False


_ORCH_ROLE_PROFILES = frozenset({"coordinator", "lead"})


def _is_orch_skipped_step(step_row: dict[str, Any], scope_cancelled: bool) -> bool:
    """True for retired coordinator/lead orchestration steps inside non-cancelled scopes."""
    if scope_cancelled:
        return False
    rp = str(step_row.get("role_profile") or "").strip().lower()
    st = str(step_row.get("status") or step_row.get("raw_status") or "").strip().lower()
    return rp in _ORCH_ROLE_PROFILES and st in ("skipped", "cancelled", "canceled")


def _step_counts_honest(
    step_rows: list[dict[str, Any]],
    *,
    scope_cancelled: bool = False,
) -> tuple[int, int, int]:
    """Return ``(done_count, cancelled_count, total_count)`` counting only true ``done`` steps."""
    done_n = sum(1 for x in step_rows if str(x.get("status") or "").lower() == "done")
    cancelled_n = sum(
        1
        for x in step_rows
        if str(x.get("status") or "").lower() in ("skipped", "cancelled", "canceled")
        and not _is_ignored_stopped_step(x, scope_cancelled)
    )
    live_n = sum(
        1
        for x in step_rows
        if not _is_ignored_stopped_step(x, scope_cancelled)
    )
    return done_n, cancelled_n, (live_n if live_n > 0 else len(step_rows))


def _extract_check_command(meta_dict: dict[str, Any], body_prefix: str) -> str:
    """Extract clean shell command from check metadata or ``$ <cmd>`` body header."""
    cmd = str(meta_dict.get("cmd") or meta_dict.get("command") or "").strip()
    if cmd:
        return re.sub(r"\s+", " ", cmd)[:400]
    for ln in str(body_prefix or "").splitlines():
        s = ln.strip()
        if not s:
            continue
        if s.startswith("$ "):
            return re.sub(r"\s+", " ", s[2:].strip())[:400]
        break
    return ""


def _humanize_check_name(art_name: str, cmd: str, stype: str) -> str:
    """Replace raw ``evidence:<hex>`` machine slugs with a clean human-readable command label."""
    raw = str(art_name or "").strip()
    is_slug = not raw or raw.lower().startswith("evidence:") or bool(_EVIDENCE_SLUG_RE.match(raw))
    if not is_slug:
        return raw
    c = str(cmd or "").strip()
    if c:
        stripped = _SHELL_CD_PREFIX_RE.sub("", c).strip() or c
        return _clean_preview(stripped, 88)
    return "Verdict" if stype == "verdict" else "Verification check"


def _extract_step_stop_reason(step: Any, esc: Any = None, wp: Any = None) -> str:
    """Return normalized human-readable stop/block/skip reason for one step."""
    st = step if isinstance(step, dict) else {}
    e = esc if isinstance(esc, dict) else (_json_load(st.get("escalation_json"), {}) if st.get("escalation_json") else {})
    w = wp if isinstance(wp, dict) else (_json_load(st.get("work_packet_json"), {}) if st.get("work_packet_json") else {})
    if isinstance(e, dict):
        for k in ("reason", "summary", "message", "detail", "cause", "error"):
            v = str(e.get(k) or "").strip()
            if v:
                return _clean_preview(v, 220)
    if isinstance(w, dict):
        for k in ("stop_reason", "exit_reason", "last_error", "error", "blocked_reason"):
            v = str(w.get(k) or "").strip()
            if v:
                return _clean_preview(v, 220)
    for k in ("stop_reason", "exit_reason", "last_error"):
        v = str(st.get(k) or "").strip()
        if v:
            return _clean_preview(v, 220)
    return ""


def _compute_pause_summary(
    conn: Any,
    scope_id: str,
    *,
    active_row: dict[str, Any],
    root_scope: dict[str, Any],
    steps: list[dict[str, Any]],
    budget_summary: dict[str, Any],
    waiting_reason: dict[str, Any] | None,
    closed: bool,
    cancelled: bool,
    last_progress_ts: float | None = None,
    now: float | None = None,
    sc_cache: dict[str, Any] | None = None,
    cache_key: Any = None,
) -> dict[str, Any]:
    """Canonical ``pause_summary`` matching Iter 8 Contract 1 across /state, status, inspect & WS."""
    eff_now = float(now if now is not None else time.time())
    scope_ls = active_row.get("loop_spec") if isinstance(active_row.get("loop_spec"), dict) else {}
    raw_wd = active_row.get("watchdog_state_json") or root_scope.get("watchdog_state_json")
    wd_obj = _json_load(raw_wd, {}) if isinstance(raw_wd, str) else (raw_wd if isinstance(raw_wd, dict) else {})
    if not isinstance(wd_obj, dict):
        wd_obj = {}
    ps_wd = wd_obj.get("pause_state") if isinstance(wd_obj.get("pause_state"), dict) else {}

    is_budget_frozen = bool(budget_summary.get("budget_frozen"))
    is_suspended = bool(active_row.get("suspended") or scope_ls.get("suspended"))
    is_ws_missing = bool(
        wd_obj.get("workspace_missing")
        or str(wd_obj.get("status") or "").strip().lower() == "workspace_missing"
        or str(wd_obj.get("reason") or "").strip().lower() == "workspace_missing"
        or str(ps_wd.get("reason_code") or "").strip().lower() == "workspace_missing"
        or str(ps_wd.get("kind") or "").strip().lower() == "workspace_missing"
        or str(ps_wd.get("state") or "").strip().lower() == "workspace_missing"
    )
    wr_code = str((waiting_reason or {}).get("code") or "")
    is_paused = (not closed and not cancelled) and bool(
        is_budget_frozen
        or is_suspended
        or is_ws_missing
        or bool(ps_wd.get("state"))
        or wr_code in ("budget_frozen", "workspace_missing", "scope_suspended", "pod_paused")
    )

    delegated: dict[str, Any] | None = None
    if is_paused and conn is not None and scope_id:
        full_ck = (cache_key, is_budget_frozen, wr_code) if cache_key is not None else None
        cached_slot = sc_cache.get("pause_stop_slot") if (sc_cache is not None and full_ck is not None) else None
        if cached_slot is not None and cached_slot[0] == full_ck:
            delegated = cached_slot[1]
        else:
            try:
                bus_mod = load_bus()
                fn = getattr(bus_mod, "compute_scope_stop_summary", None) if bus_mod is not None else None
                if callable(fn):
                    res = fn(conn, scope_id)
                    if isinstance(res, dict):
                        delegated = res
            except Exception:
                delegated = None
            if sc_cache is not None and full_ck is not None:
                sc_cache["pause_stop_slot"] = (full_ck, delegated)

    step_by_id_ps: dict[int, dict[str, Any]] = {}
    step_reason_by_id: dict[int, str] = {}
    for st in steps:
        sid_s = int(st.get("step_id") or st.get("id") or 0)
        if sid_s > 0:
            step_by_id_ps[sid_s] = st
            step_reason_by_id[sid_s] = str(st.get("stop_reason") or _extract_step_stop_reason(st) or "")

    stopped_steps: list[dict[str, Any]] = []
    if isinstance(delegated, dict) and isinstance(delegated.get("stopped_steps"), list) and delegated["stopped_steps"]:
        for item in delegated["stopped_steps"][:12]:
            if isinstance(item, dict):
                st_id_i = int(item.get("step_id") or 0)
                st_ref = step_by_id_ps.get(st_id_i)
                if st_ref is not None and _is_ignored_stopped_step(st_ref, cancelled):
                    continue
                if st_ref is None and _is_auto_placeholder_step(item):
                    continue
                st_stat = str(item.get("status") or "")
                raw_r = str(item.get("reason") or "").strip()
                if (not raw_r or raw_r.lower() == st_stat.lower()) and step_reason_by_id.get(st_id_i):
                    raw_r = step_reason_by_id[st_id_i]
                stopped_steps.append(
                    {
                        "step_id": st_id_i,
                        "name": str(item.get("name") or ""),
                        "role": str(item.get("role") or item.get("role_profile") or ""),
                        "status": st_stat,
                        "reason": _clean_preview(raw_r, 200),
                    }
                )
    else:
        for st in steps:
            if _is_ignored_stopped_step(st, cancelled):
                continue
            rst = str(st.get("status") or "").lower()
            if rst in ("failed", "blocked", "skipped", "cancelled", "canceled", "paused"):
                sid_s = int(st.get("step_id") or st.get("id") or 0)
                stopped_steps.append(
                    {
                        "step_id": sid_s,
                        "name": str(st.get("name") or ""),
                        "role": str(st.get("role_profile") or ""),
                        "status": rst,
                        "reason": step_reason_by_id.get(sid_s, ""),
                    }
                )
        stopped_steps = stopped_steps[:12]

    _raw_susp_reason = str(
        scope_ls.get("user_stopped_reason")
        or scope_ls.get("suspend_reason")
        or active_row.get("suspend_reason")
        or ps_wd.get("reason_code")
        or ps_wd.get("reason")
        or ""
    ).strip()
    _is_transient_pause = _is_transient_interrupt_reason(_raw_susp_reason) or _is_transient_interrupt_reason(
        (delegated or {}).get("reason")
    ) or _is_transient_interrupt_reason((delegated or {}).get("reason_code"))

    if isinstance(delegated, dict) and delegated.get("kind") and delegated.get("reason") and not (
        _is_transient_pause and bool(delegated.get("user_owned"))
    ):
        kind = str(delegated.get("kind") or "")
        reason_code = str(delegated.get("reason_code") or kind)
        reason = str(delegated.get("reason") or "")
        actor = str(delegated.get("actor") or "")
        since_ts = _safe_float(delegated.get("since_ts") or scope_ls.get("suspended_ts") or ps_wd.get("paused_ts"))
        triggered_by_rule = str(delegated.get("triggered_by_rule") or ps_wd.get("triggered_by_rule") or "")
        primary_notified = bool(delegated.get("primary_notified", ps_wd.get("primary_notified", False)))
        user_owned = bool(delegated.get("user_owned", ps_wd.get("user_owned", False)))
        resume_hint = str(delegated.get("resume_hint") or "")
    elif is_budget_frozen:
        kind = "budget_freeze"
        reason_code = "budget_frozen"
        b_key = str(budget_summary.get("binding_limit") or "budget")
        reason = str(budget_summary.get("freeze_reason") or f"{b_key} limit reached").strip()
        actor = "budget"
        since_ts = _safe_float(scope_ls.get("suspended_ts") or ps_wd.get("paused_ts") or last_progress_ts)
        triggered_by_rule = b_key
        primary_notified = True
        user_owned = False
        resume_hint = f"hive_scope(action='unfreeze', scope_id='{scope_id}', clear_limits=true)"
    elif is_ws_missing:
        kind = "workspace_missing"
        reason_code = "workspace_missing"
        reason = str((waiting_reason or {}).get("label") or "Project folder is missing")
        actor = "watchdog"
        since_ts = _safe_float(ps_wd.get("paused_ts") or last_progress_ts)
        triggered_by_rule = "workspace_missing"
        primary_notified = bool(ps_wd.get("primary_notified", False))
        user_owned = False
        resume_hint = "Restore project folder or resume with a valid project_root"
    elif is_suspended or ps_wd.get("state"):
        s_reason = str(
            scope_ls.get("suspend_reason")
            or scope_ls.get("user_stopped_reason")
            or active_row.get("suspend_reason")
            or ps_wd.get("summary")
            or ps_wd.get("reason")
            or ""
        ).strip()
        s_by = str(scope_ls.get("suspended_by") or active_row.get("suspended_by") or ps_wd.get("actor") or "").strip()
        if _is_transient_pause:
            user_owned = False
            kind = "paused_provider"
            reason_code = "transient_interrupt"
            actor = "system"
            reason = s_reason or _raw_susp_reason or "Transient API/runtime interrupt"
        else:
            user_owned = bool(
                ps_wd.get("user_owned")
                or _is_user_owned_pause(scope_ls)
                or (s_by and s_by not in ("watchdog", "budget", "system"))
            )
            kind = "user_suspend" if user_owned else "watchdog_pause"
            reason_code = str(ps_wd.get("reason_code") or ("user_suspended" if user_owned else "watchdog_paused"))
            if s_reason:
                reason = s_reason
            elif stopped_steps:
                first_st = stopped_steps[0]
                r_snip = f": {first_st['reason']}" if first_st.get("reason") else ""
                reason = f"{len(stopped_steps)} step(s) stopped ({first_st['name']} {first_st['status']}{r_snip})"
            else:
                reason = str((waiting_reason or {}).get("label") or "Swarm is paused")
            actor = s_by or ("watchdog" if not user_owned else "primary")
        since_ts = _safe_float(scope_ls.get("suspended_ts") or ps_wd.get("paused_ts") or last_progress_ts)
        triggered_by_rule = str(ps_wd.get("triggered_by_rule") or "")
        primary_notified = bool(ps_wd.get("primary_notified", user_owned))
        resume_hint = f"hive_scope(action='resume', scope_id='{scope_id}')"
    else:
        kind = "none"
        reason_code = ""
        reason = ""
        actor = ""
        since_ts = 0.0
        triggered_by_rule = ""
        primary_notified = False
        user_owned = False
        resume_hint = ""

    lp_ts = _safe_float(last_progress_ts or (delegated or {}).get("last_progress_ts") or active_row.get("created_ts"))
    idle_s = max(0, int(round(eff_now - lp_ts))) if (lp_ts > 0 and not closed and not cancelled) else 0
    age_s = max(0, int(round(eff_now - since_ts))) if (is_paused and since_ts > 0) else (idle_s if is_paused else 0)
    primary_unlocked = bool(
        active_row.get("primary_unlocked")
        or scope_ls.get("primary_unlocked")
        or (delegated or {}).get("primary_unlocked")
        or (str(budget_summary.get("freeze_action") or "pause_workers") != "pause_all")
    )

    return {
        "paused": is_paused,
        "kind": kind,
        "reason_code": reason_code,
        "reason": reason,
        "actor": actor,
        "since_ts": since_ts if since_ts > 0 else None,
        "age_s": age_s,
        "primary_unlocked": primary_unlocked,
        "triggered_by_rule": triggered_by_rule,
        "primary_notified": primary_notified,
        "user_owned": user_owned,
        "stopped_steps": stopped_steps,
        "resume_hint": resume_hint,
        "last_progress_ts": lp_ts if lp_ts > 0 else None,
        "idle_seconds": idle_s,
    }


def _step_is_frozen(step: dict[str, Any]) -> bool:
    if _step_is_superseded(step):
        return False
    esc = step.get("escalation")
    if esc is None and step.get("escalation_json"):
        esc = _json_load(step.get("escalation_json"), None)
    if isinstance(esc, dict) and esc.get("frozen") and str(step.get("status") or "").lower() not in _TERMINAL_STEP_STATES:
        return True
    sub = step.get("sub_progress")
    if isinstance(sub, dict) and sub.get("frozen"):
        return True
    return False


def _step_to_overview_state(step: dict[str, Any], has_evidence: bool = False) -> str:
    if _step_is_superseded(step):
        return "done"
    raw = str(step.get("status") or "pending").lower()
    if raw == "done":
        return "done"
    if raw in ("skipped", "cancelled", "canceled"):
        return "cancelled"
    if raw == "blocked" or _step_is_frozen(step):
        return "blocked"
    if raw == "failed":
        att = int(step.get("attempt") or 1)
        max_att = int(step.get("max_attempts") or 2)
        if att >= max_att:
            return "blocked"
        esc = step.get("escalation")
        if esc is None and step.get("escalation_json"):
            esc = _json_load(step.get("escalation_json"), None)
        if isinstance(esc, dict) and str(esc.get("state") or "").lower() == "open" and str(esc.get("audience") or "").lower() == "human":
            return "blocked"
        return "waiting"
    if raw == "waiting":
        esc = step.get("escalation")
        if esc is None and step.get("escalation_json"):
            esc = _json_load(step.get("escalation_json"), None)
        has_open_esc = isinstance(esc, dict) and str(esc.get("state") or "").lower() == "open"
        if step.get("requires_verdict") and not has_open_esc:
            return "review"
        return "waiting"
    if raw == "active":
        profile = str(step.get("role_profile") or "").lower()
        if profile == "verifier" or (step.get("requires_verdict") and has_evidence):
            return "review"
        return "active"
    return "queued"


def _build_steps_slice(
    *,
    now: float,
    is_all_scopes: bool,
    active_steps_raw: list[dict[str, Any]],
    scope_map: dict[str, dict[str, Any]],
    root_scope: dict[str, Any],
    child_scope_by_parent_step: dict[int, dict[str, Any]],
    steps_by_scope: dict[str, list[dict[str, Any]]],
    subtree_cost: Any,
    role_label_by_session: dict[str, str],
    latest_verdict_by_step: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build hydrated steps slice with child_scope_id and sub_progress."""
    # Steps for target_scope_ids (with child_scope_id & sub_progress)
    steps: list[dict[str, Any]] = []
    for st in active_steps_raw:
        sid_int = int(st["step_id"])
        st_scope_id = str(st["scope_id"])
        st_scope = scope_map.get(st_scope_id) or root_scope
        wp = _json_load(st.get("work_packet_json"), {})
        if not isinstance(wp, dict):
            wp = {}
        raw_deps = _json_load(st.get("depends_on_json"), [])
        deps, dep_edge_refs = _extract_dep_edges(raw_deps)
        deps_spec = raw_deps if isinstance(raw_deps, dict) else None
        esc = _json_load(st.get("escalation_json"), None)
        started = st.get("started_ts")
        ended = st.get("ended_ts")
        age_s = max(0, int((ended or now) - float(started))) if started else None

        child_sc = child_scope_by_parent_step.get(sid_int)
        child_scope_id: str | None = str(child_sc["scope_id"]) if child_sc else None
        sub_progress: dict[str, Any] | None = None
        sub_steps: list[dict[str, Any]] = []
        if child_sc is not None:
            cs_id = str(child_sc["scope_id"])
            cs_steps = steps_by_scope.get(cs_id, [])
            cs_done, cs_cancelled, cs_total = _step_counts_honest(cs_steps, scope_cancelled=_is_scope_cancelled(child_sc))
            cs_attempt = int(st.get("attempt") or 1)
            cs_max = int(st.get("max_attempts") or 2)
            parent_closed = bool(str(st_scope.get("state") or "").lower() in _TERMINAL_SCOPE_STATES or st_scope.get("closed_ts") is not None)
            child_closed = bool(str(child_sc.get("state") or "").lower() in _TERMINAL_SCOPE_STATES or child_sc.get("closed_ts") is not None)
            step_terminal = str(st.get("status") or "").lower() in _TERMINAL_STEP_STATES or bool(st.get("superseded"))
            cs_frozen = False if (parent_closed or child_closed or step_terminal) else bool(
                (st["status"] in ("waiting", "failed", "blocked") and cs_attempt >= cs_max)
                or any(
                    x["status"] in ("waiting", "failed", "blocked") and not x.get("superseded") and int(x.get("attempt") or 1) >= int(x.get("max_attempts") or 2)
                    for x in cs_steps
                )
                or (isinstance(esc, dict) and esc.get("frozen"))
            )
            sub_progress = {
                "done": cs_done,
                "cancelled": cs_cancelled,
                "total": cs_total,
                "attempt": cs_attempt,
                "max_attempts": cs_max,
                "frozen": cs_frozen,
                "scope_cancelled": _is_scope_cancelled(child_sc),
                "cost_usd": subtree_cost(cs_id),
            }
            for x in cs_steps:
                x_wp = x.get("work_packet") if isinstance(x.get("work_packet"), dict) else _json_load(x.get("work_packet_json"), {})
                sub_steps.append(
                    {
                        "id": int(x["step_id"]),
                        "name": str(x.get("name") or ""),
                        "role_profile": str(x.get("role_profile") or ""),
                        "status": str(x.get("status") or "pending"),
                        "superseded": bool(x.get("superseded")),
                        "superseded_by": x.get("superseded_by"),
                        "attempt": int(x.get("attempt") or 1),
                        "max_attempts": int(x.get("max_attempts") or 2),
                        "goal": str(x_wp.get("objective") or x_wp.get("brief") or "") if isinstance(x_wp, dict) else "",
                    }
                )

        steps.append(
            {
                "id": sid_int,
                "step_id": sid_int,
                "scope_id": st_scope_id,
                "scope_label": st_scope["label"],
                "scope_depth": int(st_scope.get("depth") or 0),
                "name": str(st.get("name") or ""),
                "role": str(st.get("name") or ""),
                "role_profile": str(st.get("role_profile") or ""),
                "friendly_role": _friendly_role_label(str(st.get("role_profile") or "")),
                "kind": str(st.get("kind") or "lane"),
                "status": str(st.get("status") or "pending"),
                "state": str(st.get("status") or "pending"),
                "superseded": bool(st.get("superseded")),
                "superseded_by": st.get("superseded_by"),
                "attempt": int(st.get("attempt") or 1),
                "max_attempts": int(st.get("max_attempts") or 2),
                "depends_on": deps,
                "depends_on_spec": deps_spec,
                "_dep_edge_refs": dep_edge_refs,
                "race_group": str(st.get("race_group") or ""),
                "workstream": str(st.get("workstream") or wp.get("workstream") or wp.get("domain") or st.get("group") or wp.get("group") or ""),
                "goal": _clean_preview(str(wp.get("objective") or wp.get("brief") or ""), 400),
                "requires_verdict": bool(st.get("requires_verdict")),
                "evidence_cmd": str(st.get("evidence_cmd") or ""),
                "gate": _gate_label(st.get("requires_verdict"), st.get("evidence_cmd")),
                "assignee": str(st.get("child_session") or ""),
                "assignee_label": role_label_by_session.get(str(st.get("child_session") or ""), ""),
                "subagent_id": str(st.get("subagent_id") or ""),
                "lane_key": str(st.get("lane_key") or ""),
                "started_ts": started,
                "ended_ts": ended,
                "age_s": age_s,
                "escalation": esc,
                "stop_reason": _extract_step_stop_reason(st, esc, wp),
                "latest_verdict": latest_verdict_by_step.get(sid_int),
                "child_scope_id": child_scope_id,
                "sub_progress": sub_progress,
                "sub_steps": sub_steps,
                "auto_placeholder": _is_auto_placeholder_step(st),
            }
        )

    if is_all_scopes:
        steps.sort(
            key=lambda s: (
                0 if s["status"] == "active" else (
                    1 if (s["status"] == "waiting" or (s["status"] in ("failed", "blocked") and not s.get("superseded"))) else (
                        2 if s["status"] == "pending" else 3
                    )
                ),
                int(s.get("scope_depth") or 0),
                int(s["step_id"]),
            )
        )
    return steps
