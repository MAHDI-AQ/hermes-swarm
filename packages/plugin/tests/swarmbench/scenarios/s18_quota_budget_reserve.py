"""Row 18 — quota headroom downshift, reset_at+60s wake and the 15% verifier budget reserve."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone

from _kit import load

from ..harness import bus, git, loop_driver, watchdog, write_text
from .base import Case, Scenario, as_json

qb = load("_host.quota_bridge")
bridge = load("_runner.hermes_bridge")
tab = load("_hooks.telemetry_budget")

NUMBER = 18
TITLE = "90% headroom steps the route down, exhausted routes wake at reset_at+60s, and the 15% verifier reserve lands at 85%"
ROW = "Wave 28.2 quota and budget reserve: >=90% route downshift + reset_at+60s wake + 15% verifier reserve"
KIND = "git"
PROFILE = "P5"

HEAVY = "acme-llm"
HEAVY_MODEL = "acme-1"
LIGHT = "backup-llm"
LIGHT_MODEL = "backup-1"


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat()


def _write_quota_cache(room, providers: dict, *, fetched_at: float) -> None:
    path = room.home / "quota_cache.json"
    path.write_text(
        json.dumps({"fetched_at": _iso(fetched_at), "providers": providers}),
        encoding="utf-8",
    )


def _win(label: str, used: float, reset_at: float | None = None) -> dict:
    return {
        "label": label,
        "used_percent": used,
        "reset_at": _iso(reset_at) if reset_at else None,
        "scope": "account",
    }


def _close(a, b, tol: float = 0.05) -> bool:
    try:
        return abs(float(a) - float(b)) <= tol
    except (TypeError, ValueError):
        return False


def run(room, case: Case) -> None:
    write_text(room.project, "app.py", "value = 1\n")
    write_text(room.project, "README.md", "# checkout\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    payload = room.launch(
        "Set app.py value to 2 and document the change",
        paths=["app.py", "README.md"],
        profile="P5",
    )
    case.profile = str((payload.get("profile") or {}).get("profile") or "P5")
    room.ctx.hermes_home = str(room.home)

    now = time.time()
    reset_at = now + 120.0
    room.ctx.config["delegation.backends.model_map.options"] = {
        "backup": {"provider": LIGHT, "model": LIGHT_MODEL},
    }
    room.ctx.config["swarm_model_tiers"] = {
        "reasoning": {"provider": HEAVY, "model": HEAVY_MODEL, "reasoning_effort": "high"},
        "fast": {"provider": LIGHT, "model": LIGHT_MODEL, "reasoning_effort": "low"},
    }

    # ── >=90% headroom: read $HERMES_HOME/quota_cache.json, step the route down ──
    _write_quota_cache(
        room,
        {
            HEAVY: {"label": HEAVY, "windows": [_win("Session", 93.0, reset_at)]},
            LIGHT: {"label": LIGHT, "windows": [_win("Session", 22.0, reset_at)]},
        },
        fetched_at=now,
    )
    qb.reset_for_tests()

    headroom = qb.read_provider_headroom(HEAVY, ctx=room.ctx, now=now, allow_host=False)
    case.check(
        "quota_cache_read_from_hermes_home",
        headroom.get("source") == "cache" and bool(headroom.get("available")),
        as_json({k: headroom.get(k) for k in ("source", "available", "used_percent", "reset_at")}),
    )
    case.check(
        "ninety_percent_marks_provider_exhausted",
        headroom.get("exhausted") is True and _close(headroom.get("used_percent"), 93.0, 0.01),
        as_json({"used_percent": headroom.get("used_percent"), "exhausted": headroom.get("exhausted")}),
    )

    decision = bridge.quota_route_decision(
        room.ctx, provider=HEAVY, model=HEAVY_MODEL, fanout=8, now=now
    )
    case.check(
        "ninety_percent_route_downshift",
        decision.get("action") == "downshift"
        and decision.get("reason") == "quota_90"
        and decision.get("new_provider") == LIGHT
        and decision.get("new_model") == LIGHT_MODEL,
        as_json({k: decision.get(k) for k in ("action", "reason", "provider", "new_provider", "new_model", "used_percent")})[:400],
    )
    considered_providers = {str((c or {}).get("provider") or "") for c in (decision.get("considered") or [])}
    case.check(
        "downshift_considered_only_healthier_routes",
        considered_providers == {LIGHT},
        as_json(sorted(considered_providers))[:200],
    )

    qb.clear_route_downshift()
    spec = bridge._resolve_model_tier_spec(
        room.ctx, "reasoning", role_profile="coder", scope_id=room.scope_id, fanout=8, now=now
    )
    case.check(
        "tier_resolver_applies_quota_downshift",
        spec.get("provider") == LIGHT
        and spec.get("model") == LIGHT_MODEL
        and (spec.get("quota_fallback") or {}).get("action") == "downshift"
        and (spec.get("quota_fallback") or {}).get("from_provider") == HEAVY,
        as_json({"provider": spec.get("provider"), "model": spec.get("model"), "quota_fallback": spec.get("quota_fallback")})[:400],
    )

    # Below 90% the route is kept.
    _write_quota_cache(
        room,
        {HEAVY: {"label": HEAVY, "windows": [_win("Session", 89.0, reset_at)]}},
        fetched_at=now,
    )
    qb.reset_for_tests()
    under = bridge.quota_route_decision(room.ctx, provider=HEAVY, model=HEAVY_MODEL, fanout=8, now=now)
    case.check(
        "below_ninety_percent_keeps_route",
        under.get("action") == "keep" and under.get("reason") == "headroom_ok",
        as_json({k: under.get(k) for k in ("action", "reason", "used_percent")}),
    )

    # ── all routes exhausted -> paused_quota_timer + watchdog wake at reset_at+60s ──
    coder_session = room.lane("coder-1", role="coder")
    case.check("lane_provisioned", bool(coder_session), str(coder_session))
    _write_quota_cache(
        room,
        {
            HEAVY: {"label": HEAVY, "windows": [_win("Session", 96.0, reset_at)]},
            LIGHT: {"label": LIGHT, "windows": [_win("Session", 95.0, reset_at + 30.0)]},
        },
        fetched_at=now,
    )
    qb.reset_for_tests()
    pdec = bridge.quota_429_decision(
        HEAVY,
        model=HEAVY_MODEL,
        ctx=room.ctx,
        scope_id=room.scope_id,
        now=now,
        routes=None,
        allow_host=False,
    )
    case.check(
        "all_routes_exhausted_parks_paused_quota_timer",
        pdec.get("action") == "park"
        and pdec.get("park") == qb.PAUSED_QUOTA_TIMER
        and pdec.get("reason") == "all_routes_exhausted"
        and _close(pdec.get("reset_at"), reset_at, 0.05)
        and _close(pdec.get("wake_at"), reset_at + 60.0, 0.05),
        as_json({k: pdec.get(k) for k in ("action", "park", "reason", "provider", "reset_at", "wake_at")})[:400],
    )
    case.check(
        "wake_target_is_reset_plus_sixty_seconds",
        _close((pdec.get("wake_at") or 0) - (pdec.get("reset_at") or 0), 60.0, 0.001),
        f"reset_at={pdec.get('reset_at')} wake_at={pdec.get('wake_at')}",
    )

    parked = bridge.park_for_quota_timer(
        room.conn,
        room.root_id or room.scope_id,
        room.scope_id,
        pdec,
        lanes=[coder_session],
        ctx=room.ctx,
    )
    state = bus.scope_watchdog_state_get(room.conn, room.scope_id) or {}
    rec = dict((state.get("paused_quota_timer") or {}))
    case.check(
        "paused_quota_timer_record_persisted",
        bool(parked.get("ok"))
        and parked.get("park") == qb.PAUSED_QUOTA_TIMER
        and rec.get("park") == qb.PAUSED_QUOTA_TIMER
        and rec.get("provider") == HEAVY
        and _close(rec.get("used_percent"), 96.0, 0.01)
        and _close(rec.get("reset_at"), reset_at, 0.05)
        and _close(rec.get("wake_at"), reset_at + 60.0, 0.05)
        and rec.get("resume") == "auto_quota_wake",
        as_json({k: rec.get(k) for k in ("park", "provider", "used_percent", "reset_at", "wake_at", "resume")})[:400],
    )
    case.check(
        "parked_lane_listed_on_the_record",
        coder_session in (rec.get("lanes") or []),
        as_json(rec.get("lanes"))[:200],
    )
    placeholders = [str(x) for x in (rec.get("lanes") or []) if str(x).startswith("spawning:")]
    if placeholders:
        case.note(
            "scope_lanes selects every non-retired roster child_session, so the paused_quota_timer "
            f"record also lists the coordinator reservation placeholder(s) {placeholders}; the wake "
            "path tolerates waking them. Observation only, not a failed check"
        )

    roster_row = room.conn.execute(
        "SELECT state, pending_wake FROM roster WHERE scope_id=? AND child_session=?",
        (room.scope_id, coder_session),
    ).fetchone()
    mute_row = room.conn.execute(
        "SELECT watchdog_muted FROM scopes WHERE scope_id=?",
        (room.scope_id,),
    ).fetchone()
    case.check(
        "parked_lane_waits_without_failing",
        bool(roster_row)
        and str(roster_row["state"]) == "waiting"
        and int(roster_row["pending_wake"] or 0) == 1,
        as_json(dict(roster_row) if roster_row else {})[:200],
    )
    case.check(
        "watchdog_muted_while_parked",
        bool(mute_row) and int(mute_row[0] or 0) == 1,
        str(mute_row[0]) if mute_row else "missing",
    )

    # Stub only the host wake hand-off so the watchdog sweep can be driven at a synthetic clock.
    wakes: list[tuple] = []
    orig_wake = getattr(loop_driver, "wake_teammate", None)
    orig_notify = getattr(loop_driver, "notify_owner_or_wake", None)

    def _capture_wake(*args, **kwargs):
        wakes.append((args, kwargs))
        return {"ok": True, "woke": True}

    try:
        if orig_wake is not None:
            loop_driver.wake_teammate = _capture_wake  # type: ignore[assignment]
        if orig_notify is not None:
            loop_driver.notify_owner_or_wake = _capture_wake  # type: ignore[assignment]

        before = watchdog.run_once(
            room.conn,
            ctx=room.ctx,
            now=reset_at + 30.0,
            runtime_snapshot={},
            live_activity={},
            budget_s=5.0,
            use_cursor=False,
        )
        case.check(
            "no_wake_before_reset_plus_sixty",
            not any(a.get("rule") == qb.QUOTA_WAKE_RULE for a in before)
            and bool((bus.scope_watchdog_state_get(room.conn, room.scope_id) or {}).get("paused_quota_timer")),
            as_json([a.get("rule") for a in before])[:300],
        )

        moved_reset = reset_at + 300.0
        _write_quota_cache(
            room,
            {HEAVY: {"label": HEAVY, "windows": [_win("Session", 97.0, moved_reset)]}},
            fetched_at=reset_at + 60.0,
        )
        resched = watchdog.run_once(
            room.conn,
            ctx=room.ctx,
            now=reset_at + 61.0,
            runtime_snapshot={},
            live_activity={},
            budget_s=5.0,
            use_cursor=False,
        )
        resched_acts = [a for a in resched if a.get("rule") == qb.QUOTA_WAKE_RULE]
        case.check(
            "moved_reset_reschedules_instead_of_waking_into_429",
            bool(resched_acts)
            and resched_acts[0].get("status") == "rescheduled"
            and _close(resched_acts[0].get("wake_at"), moved_reset + 60.0, 0.05)
            and not wakes,
            as_json(resched_acts[:1])[:400],
        )

        _write_quota_cache(
            room,
            {HEAVY: {"label": HEAVY, "windows": [_win("Session", 0.0, moved_reset + 3600.0)]}},
            fetched_at=moved_reset + 60.0,
        )
        fired = watchdog.run_once(
            room.conn,
            ctx=room.ctx,
            now=moved_reset + 61.0,
            runtime_snapshot={},
            live_activity={},
            budget_s=5.0,
            use_cursor=False,
        )
        wake_acts = [a for a in fired if a.get("rule") == qb.QUOTA_WAKE_RULE]
        after_state = bus.scope_watchdog_state_get(room.conn, room.scope_id) or {}
        after_mute = room.conn.execute(
            "SELECT watchdog_muted FROM scopes WHERE scope_id=?",
            (room.scope_id,),
        ).fetchone()
        case.check(
            "auto_wake_fires_when_window_reset",
            bool(wake_acts)
            and wake_acts[0].get("status") == "woken"
            and coder_session in (wake_acts[0].get("woken") or []),
            as_json(wake_acts[:1])[:400],
        )
        case.check(
            "wake_clears_pause_unmutes_scope_and_rewakes_lane",
            not after_state.get("paused_quota_timer")
            and bool(after_mute)
            and int(after_mute[0] or 0) == 0
            and any(kw.get("reason") == "quota_resume" for _a, kw in wakes),
            as_json({"pause": bool(after_state.get("paused_quota_timer")), "wakes": [kw.get("reason") for _a, kw in wakes]})[:300],
        )
    finally:
        if orig_wake is not None:
            loop_driver.wake_teammate = orig_wake  # type: ignore[assignment]
        if orig_notify is not None:
            loop_driver.notify_owner_or_wake = orig_notify  # type: ignore[assignment]

    # ── the woken lane resumes and the builders land their edits ──────────────
    resumed_session = room.lane("coder-1", role="coder")
    case.check("woken_lane_resumes_on_its_own_step", resumed_session == coder_session, str(resumed_session))
    wrote = room.write("coder-1", "app.py", "value = 2\n")
    submit_one = room.submit("coder-1", summary="app.py sets value to 2", files=["app.py"])
    case.check(
        "resumed_builder_landed_edit",
        bool(wrote.get("ok")) and bool(submit_one.get("ok")),
        as_json({"write": wrote.get("ok"), "submit": submit_one.get("ok"), "error": submit_one.get("error_code")})[:300],
    )
    room.lane("coder-2", role="coder", paths=["README.md"])
    room.write("coder-2", "README.md", "# checkout\n\nvalue is 2\n")
    submit_two = room.submit("coder-2", summary="documented the value change", files=["README.md"])
    case.check("second_builder_landed_docs", bool(submit_two.get("ok")), as_json(submit_two)[:300])

    # ── 15% @verifier budget reserve when builders hit 85% ────────────────────
    cap = tab.resolve_scope_budget_cap({"max_cost_usd": 10.0}, runtime_cfg={})
    case.check(
        "fifteen_percent_cap_math",
        cap.get("reserve_active") is True
        and _close(cap.get("reserve_fraction"), 0.15, 1e-9)
        and _close(cap.get("cost_reserve_usd"), 1.5, 0.001)
        and _close(cap.get("cost_builder_cap_usd"), 8.5, 0.001),
        as_json({k: cap.get(k) for k in ("cost_reserve_usd", "cost_builder_cap_usd", "reserve_fraction", "reserve_active")}),
    )

    budget_call = bus.record_usage_and_check_budget(
        room.conn, room.scope_id, cost_usd=8.6, limits={"max_cost_usd": 10.0}
    )
    snap = tab.scope_budget_snapshot(room.conn, room.scope_id, ctx=room.ctx)
    phase_rec = tab.record_scope_budget_phase(
        room.conn, room.scope_id, snap, root_id=room.root_id or room.scope_id, ctx=room.ctx
    )
    case.check(
        "scope_at_85_percent_is_wrapup",
        budget_call.get("ok") is True
        and snap.get("phase") == "wrapup"
        and _close(snap.get("builder_cap_usd"), 8.5, 0.001)
        and _close(snap.get("verifier_cap_usd"), 10.0, 0.001)
        and _close(snap.get("reserve_remaining_usd"), 1.4, 0.001),
        as_json({k: snap.get(k) for k in ("phase", "ratio", "builder_cap_usd", "verifier_cap_usd", "reserve_remaining_usd")})[:400],
    )
    wd_state = bus.scope_watchdog_state_get(room.conn, room.scope_id) or {}
    budget_rec = dict(wd_state.get("budget_reserve") or {})
    ev_row = room.conn.execute(
        "SELECT payload_json FROM events WHERE scope_id=? AND event_type='scope.budget_wrapup'",
        (room.scope_id,),
    ).fetchone()
    ev_payload = str(ev_row["payload_json"]) if ev_row is not None else ""
    case.check(
        "wrapup_phase_persisted_with_directive_and_event",
        bool(phase_rec.get("ok"))
        and budget_rec.get("phase") == "wrapup"
        and "15%" in str(budget_rec.get("directive") or "")
        and "@verifier" in str(budget_rec.get("directive") or "")
        and "15%" in ev_payload,
        as_json({"phase": budget_rec.get("phase"), "directive": str(budget_rec.get("directive") or "")[:160], "event": bool(ev_row)})[:400],
    )

    builder_dec = tab.decide_budget_for_role(snap, "coder")
    helper_dec = tab.decide_budget_for_role(snap, "briefer")
    case.check(
        "builders_locked_out_of_the_reserve_at_85_percent",
        builder_dec.get("allowed") is False
        and builder_dec.get("reason") == "reserve_locked"
        and "15%" in str(builder_dec.get("message") or "")
        and helper_dec.get("allowed") is False,
        as_json({k: builder_dec.get(k) for k in ("allowed", "reason", "message")})[:300],
    )
    verifier_dec = tab.decide_budget_for_role(snap, "verifier")
    judge_dec = tab.decide_budget_for_role(snap, "judge")
    synth_dec = tab.decide_budget_for_role(snap, "synthesizer")
    case.check(
        "verifier_judge_and_synthesizer_may_spend_the_reserve",
        verifier_dec.get("allowed") is True
        and verifier_dec.get("reserve_role") is True
        and judge_dec.get("allowed") is True
        and synth_dec.get("allowed") is True,
        as_json({k: {kk: v.get(kk) for kk in ("allowed", "reserve_role")} for k, v in (("verifier", verifier_dec), ("judge", judge_dec), ("synthesizer", synth_dec))}),
    )

    coder_adj = tab.downshift_for_budget(room.scope_id, "coder")
    verifier_adj = tab.downshift_for_budget(room.scope_id, "verifier")
    case.check(
        "builder_route_downshifts_and_effort_clamps_while_verifier_keeps_its_seat",
        coder_adj.get("allowed") is False
        and coder_adj.get("use_fast_route") is True
        and int(coder_adj.get("effort_steps_down") or 0) == 2
        and verifier_adj.get("allowed") is True
        and verifier_adj.get("downshift") is False
        and int(verifier_adj.get("effort_steps_down") or 0) == 0,
        as_json({"coder": {k: coder_adj.get(k) for k in ("allowed", "use_fast_route", "effort_steps_down")}, "verifier": {k: verifier_adj.get(k) for k in ("allowed", "downshift", "effort_steps_down")}})[:400],
    )

    qb.clear_route_downshift()
    qb.reset_for_tests()
    builder_spec = bridge._resolve_model_tier_spec(
        room.ctx, "reasoning", role_profile="coder", scope_id=room.scope_id
    )
    verifier_spec = bridge._resolve_model_tier_spec(
        room.ctx, "reasoning", role_profile="verifier", scope_id=room.scope_id
    )
    case.check(
        "builder_tier_spec_is_locked_to_fast_route",
        builder_spec.get("provider") == LIGHT
        and builder_spec.get("model") == LIGHT_MODEL
        and builder_spec.get("reasoning_effort") == "low"
        and builder_spec.get("budget_locked") is True,
        as_json({k: builder_spec.get(k) for k in ("provider", "model", "reasoning_effort", "budget_locked")})[:300],
    )
    case.check(
        "verifier_tier_spec_keeps_the_reasoning_route",
        verifier_spec.get("provider") == HEAVY
        and verifier_spec.get("model") == HEAVY_MODEL
        and verifier_spec.get("reasoning_effort") == "high"
        and verifier_spec.get("budget_locked") is not True,
        as_json({k: verifier_spec.get(k) for k in ("provider", "model", "reasoning_effort", "budget_locked")})[:300],
    )

    landed = tab.evaluate_scope_budget({"cost_usd": 9.4}, {"max_cost_usd": 10.0}, runtime_cfg={})
    at_cap = tab.evaluate_scope_budget({"cost_usd": 10.0}, {"max_cost_usd": 10.0}, runtime_cfg={})
    case.check(
        "reserve_lands_verified_work_before_the_100_percent_freeze",
        landed.get("phase") == "wrapup"
        and _close(landed.get("reserve_remaining_usd"), 0.6, 0.001)
        and tab.decide_budget_for_role(landed, "verifier").get("allowed") is True
        and tab.decide_budget_for_role(landed, "coder").get("allowed") is False
        and at_cap.get("phase") == "exhausted"
        and tab.decide_budget_for_role(at_cap, "verifier").get("allowed") is False
        and tab.decide_budget_for_role(at_cap, "synthesizer").get("allowed") is False,
        as_json({"landed": {"phase": landed.get("phase"), "remaining": landed.get("reserve_remaining_usd")}, "at_cap": at_cap.get("phase")})[:400],
    )

    # ── the @verifier uses its reserved headroom to record PASS on the landed work ──
    room.lane("verifier-1", role="verifier")
    passed = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "coder-1",
            "summary": "app.py sets value 2 and the docs match; verified inside the reserved 15% band",
            "evidence": ["app.py", "README.md"],
        },
    )
    verdict_rows = room.verdicts()
    summary = room.verification_summary()
    passed_ok = bool(passed.get("ok")) and str(passed.get("verdict") or "").upper() == "PASS"
    case.check(
        "verifier_records_pass_inside_the_reserve",
        passed_ok and bool(summary.get("has_judge_pass") or verdict_rows),
        as_json(
            {
                "ok": passed.get("ok"),
                "verdict": passed.get("verdict"),
                "verdicts": len(verdict_rows),
                "has_judge_pass": summary.get("has_judge_pass"),
            }
        )[:300],
    )
    case.extras["s18"] = {
        "route_downshift": decision.get("new_provider"),
        "wake_at_minus_reset": round(float((pdec.get("wake_at") or 0) - (pdec.get("reset_at") or 0)), 3),
        "budget_phase_at_86pct": snap.get("phase"),
        "builder_cap_usd": snap.get("builder_cap_usd"),
        "verifier_cap_usd": snap.get("verifier_cap_usd"),
        "wakes": [kw.get("reason") for _a, kw in wakes],
    }


SCENARIO = Scenario(number=NUMBER, title=TITLE, row=ROW, kind=KIND, run=run, profile=PROFILE)
