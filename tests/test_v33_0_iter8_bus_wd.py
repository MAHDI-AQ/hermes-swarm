"""Iteration 8 Lane 8B-A tests: Zero Silent Death (EL-22), token split & verifier redesign."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bus  # noqa: E402
from _bus import verification as _ver  # noqa: E402
from _watchdog import nudges as _nudges  # noqa: E402
from _watchdog import service as _wd_service  # noqa: E402
from _watchdog import sweep as _sweep  # noqa: E402

_CONTRACT1_KEYS = {
    "kind",
    "reason_code",
    "reason",
    "actor",
    "since_ts",
    "age_s",
    "primary_unlocked",
    "triggered_by_rule",
    "primary_notified",
    "user_owned",
    "stopped_steps",
    "resume_hint",
    "last_progress_ts",
    "idle_seconds",
}


def _fresh_conn(tmp_path: Path):
    return bus.connect(str(tmp_path / "swarm_bus.db"), pooled=False)


def test_compute_scope_stop_summary_contract_and_stopped_steps(tmp_path: Path):
    conn = _fresh_conn(tmp_path)
    try:
        bus.scope_open(conn, root_swarm_id="sw-stop", owner_session="owner-1")
        s0 = bus.compute_scope_stop_summary(conn, "sw-stop")
        assert _CONTRACT1_KEYS.issubset(s0.keys())
        assert s0["kind"] == "running"
        assert s0["stopped_steps"] == []

        sid = bus.step_create(
            conn,
            "sw-stop",
            "qa-verify",
            role_profile="verifier",
            work_packet={"last_failure": "probe budget exhausted"},
        )
        conn.execute("UPDATE steps SET status='blocked' WHERE scope_id='sw-stop' AND step_id=?", (sid,))
        conn.commit()
        bus.scope_watchdog_state_set(
            conn,
            "sw-stop",
            {"muted": True, "pause_state": {"paused_ts": time.time() - 120.0, "primary_notified": False}},
        )
        conn.commit()
        s_wd = bus.compute_scope_stop_summary(conn, "sw-stop")
        assert s_wd["kind"] == "paused_stalled"
        assert s_wd["primary_notified"] is False
        assert s_wd["user_owned"] is False
        assert len(s_wd["stopped_steps"]) == 1
        assert s_wd["stopped_steps"][0]["name"] == "qa-verify"
        assert "probe budget exhausted" in s_wd["reason"]
        assert s_wd["age_s"] >= 100.0

        # Escalation reason field (no work_packet.last_failure) must also surface cleanly.
        sid2 = bus.step_create(conn, "sw-stop", "qa-esc", role_profile="verifier")
        conn.execute(
            "UPDATE steps SET status='blocked', escalation_json=? WHERE scope_id='sw-stop' AND step_id=?",
            (json.dumps({"reason": "verifier_red_max_tool_calls (6/6) exhausted"}), sid2),
        )
        conn.commit()
        s_esc = bus.compute_scope_stop_summary(conn, "sw-stop")
        qa_esc = next(x for x in s_esc["stopped_steps"] if x["name"] == "qa-esc")
        assert "verifier_red_max_tool_calls" in qa_esc["reason"]

        # User cancel reports cancelled kind and user_owned=True.
        bus.scope_cancel(conn, "sw-stop", reason="done testing")
        s_c = bus.compute_scope_stop_summary(conn, "sw-stop")
        assert s_c["kind"] == "cancelled"
        assert s_c["user_owned"] is True
    finally:
        conn.close()


def test_sd01_human_pause_wakes_primary_with_details_and_retries_on_failure(tmp_path: Path, monkeypatch):
    _wd_service.reset_state_for_tests()
    conn = _fresh_conn(tmp_path)
    try:
        bus.scope_open(conn, root_swarm_id="sw-sd01", owner_session="primary-1")
        sid = bus.step_create(
            conn,
            "sw-sd01",
            "qa-verify",
            role_profile="verifier",
            work_packet={"last_failure": "probe budget exhausted"},
        )
        conn.execute("UPDATE steps SET status='blocked' WHERE scope_id='sw-sd01' AND step_id=?", (sid,))
        conn.commit()
        scope = bus.scope_get(conn, "sw-sd01")
        calls: list[dict] = []

        # First attempt: delivery fails -> MUST NOT mute, primary_notified=False, sets backoff.
        monkeypatch.setattr(
            _nudges,
            "_send_nudge_action",
            lambda *a, **kw: (calls.append(kw), {"ok": False, "error": "host offline"})[1],
        )
        act1, _ = _nudges._dispatch_with_ladder(
            conn, scope, scope, (1, ()),
            initial_target="", initial_scope_id="sw-sd01", initial_tier="human",
            rule="all_parked_stranded_steps", message="fallback", now_ts=1000.0,
        )
        assert act1 is not None
        assert act1["primary_notified"] is False
        assert len(calls) == 1
        assert "qa-verify" in calls[0]["message"]
        assert "probe budget exhausted" in calls[0]["message"]
        wd1 = bus.scope_watchdog_state_get(conn, "sw-sd01")
        assert wd1["muted"] is False
        assert wd1["pause_state"]["primary_notified"] is False
        assert wd1["pause_state"]["next_reminder_ts"] == 1030.0

        # Second attempt before backoff (1010s) -> does not spam.
        monkeypatch.setattr(
            _nudges,
            "_send_nudge_action",
            lambda *a, **kw: (calls.append(kw), {"ok": True, "woke": True, "method": "wake"})[1],
        )
        _nudges._dispatch_with_ladder(
            conn, scope, scope, (1, ()),
            initial_target="", initial_scope_id="sw-sd01", initial_tier="human",
            rule="all_parked_stranded_steps", message="fallback", now_ts=1010.0,
        )
        assert len(calls) == 1

        # Third attempt after backoff (1035s) -> succeeds -> primary_notified=True and muted=True.
        act3, _ = _nudges._dispatch_with_ladder(
            conn, scope, scope, (1, ()),
            initial_target="", initial_scope_id="sw-sd01", initial_tier="human",
            rule="all_parked_stranded_steps", message="fallback", now_ts=1035.0,
        )
        assert len(calls) == 2
        assert act3 is not None and act3["primary_notified"] is True
        wd3 = bus.scope_watchdog_state_get(conn, "sw-sd01")
        assert wd3["muted"] is True
        assert wd3["pause_state"]["primary_notified"] is True
    finally:
        conn.close()
        _wd_service.reset_state_for_tests()


def test_sd02_primary_parked_async_does_not_suppress_s2(tmp_path: Path, monkeypatch):
    _wd_service.reset_state_for_tests()
    conn = _fresh_conn(tmp_path)
    try:
        old_ts = time.time() - 600.0
        bus.scope_open(
            conn,
            root_swarm_id="sw-sd02",
            owner_session="primary-1",
            loop_spec={"primary_parked_async": True, "explicit_swarm": True},
        )
        conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id='sw-sd02'", (old_ts,))
        conn.commit()
        sid = bus.step_create(conn, "sw-sd02", "core-engine", role_profile="coder")
        conn.execute("UPDATE steps SET status='failed' WHERE scope_id='sw-sd02' AND step_id=?", (sid,))
        conn.commit()
        sent: list[dict] = []
        monkeypatch.setattr(
            _nudges,
            "_send_nudge_action",
            lambda *a, **kw: (sent.append(kw), {"ok": True, "woke": True, "method": "wake"})[1],
        )
        monkeypatch.setattr(_sweep._discovery, "_sync_wait_active", lambda _sid: False)
        acts = _sweep.run_once(conn, now=time.time(), runtime_snapshot={"active_sessions": []}, live_activity={})
        assert any(a.get("rule") == "all_parked_stranded_steps" for a in acts), f"acts={acts!r} sent={sent!r}"
        assert len(sent) >= 1
        assert sent[0]["target_session"] == "primary-1"
    finally:
        conn.close()
        _wd_service.reset_state_for_tests()


def test_tp8_01_05_token_split_kwargs_and_unified_cost_status(tmp_path: Path):
    conn = _fresh_conn(tmp_path)
    try:
        bus.scope_open(conn, root_swarm_id="sw-tok", owner_session="owner-1")
        r = bus.record_usage_and_check_budget(
            conn,
            "sw-tok",
            uncached_tokens=100_000,
            cache_read_tokens=2_000_000,
            cache_write_tokens=50_000,
            reasoning_tokens=12_000,
            total_tokens=2_100_000,
            cost_usd=0.0,
        )
        assert r["ok"] is True
        summary = bus.build_budget_summary(bus.scope_get(conn, "sw-tok"))
        assert summary["usage"]["uncached_tokens"] == 100_000
        assert summary["usage"]["cache_read_tokens"] == 2_000_000
        assert summary["usage"]["cache_write_tokens"] == 50_000
        assert summary["usage"]["reasoning_tokens"] == 12_000
        assert summary["usage"]["tokens"] == 2_100_000
        assert summary["cost_status"] == "unknown"

        # Legacy "reported" normalizes to canonical "priced".
        bud = json.loads(bus.scope_get(conn, "sw-tok")["budget_json"])
        bud["usage"]["cost_status"] = "reported"
        conn.execute("UPDATE scopes SET budget_json=? WHERE scope_id='sw-tok'", (json.dumps(bud),))
        conn.commit()
        s2 = bus.build_budget_summary(bus.scope_get(conn, "sw-tok"))
        assert s2["cost_status"] == "priced"
    finally:
        conn.close()


def test_ver_redesign_04_symmetric_evidence_analyzer():
    # Setup prefixes MUST NOT disqualify real runners.
    for good in (
        "rm -rf tmp && node --test",
        "mkdir -p qa && npx playwright test",
        "cd orbital-drift && rm -rf dist && pytest -q",
        "node --test tests/*.test.mjs",
        "python -m pytest -v",
        "go test -v ./...",
        "cargo test -v",
    ):
        info = _ver.analyze_evidence_command(good)
        assert info["ok"] is True, (good, info)
        assert _ver.is_non_evidence_cmd(good) is False, good
        assert _ver.is_verification_runner_cmd(good) is True, good

    # Standalone shell/probe/version/trivial inline MUST still be rejected.
    for bad in (
        "rm -rf tmp",
        "ls -la",
        "git status",
        "pytest --collect-only",
        "node -v",
        "python -v",
        'python -c "print(1)"',
    ):
        assert _ver.is_non_evidence_cmd(bad) is True, bad
        assert _ver.is_verification_runner_cmd(bad) is False, bad


def test_ver_redesign_07_obligation_falsification_gate_echo_and_resolved_escape():
    vd = {
        "obligation_findings": [
            {"id": "f1", "file": "app.js", "line": 42, "detail": "missing restart button"},
            {"id": "f2", "file": "hud.js", "line": 12, "detail": "score resets to 1"},
        ]
    }
    res = _ver.obligation_falsification_gate(vd)
    assert res["ok"] is False
    assert "missing restart button" in res["reason"]
    assert len(res["unresolved_falsifiers"]) == 2

    # Resolving both via resolved_falsifiers clears the gate cleanly.
    vd2 = dict(vd, resolved_falsifiers=["f1", "f2"])
    res2 = _ver.obligation_falsification_gate(vd2)
    assert res2["ok"] is True
    assert res2["unresolved_falsifiers"] == []
