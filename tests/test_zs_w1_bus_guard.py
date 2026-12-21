"""Wave ZS-W1 Lane W1-A tests: canonical bus SSOTs, step_control, pause/cancel/resume, exact verdicts & error logging."""
from __future__ import annotations

import json
import logging
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bus  # noqa: E402
from _bus import autonomic as _auto  # noqa: E402
from _bus import messaging as _msg  # noqa: E402
from _bus import pool as _pool  # noqa: E402
from _watchdog import nudges as _nudges  # noqa: E402
from _watchdog import service as _wd_service  # noqa: E402
from _watchdog import sweep as _sweep  # noqa: E402


def _conn(tmp_path: Path):
    return bus.connect(str(tmp_path / "swarm_bus.db"), pooled=False)


def test_step_control_all_8_ops_and_scope_isolation(tmp_path: Path):
    conn = _conn(tmp_path)
    try:
        bus.scope_open(conn, root_swarm_id="sw-sc1", owner_session="owner-1")
        bus.scope_open(conn, root_swarm_id="sw-sc2", owner_session="owner-2")
        sid = bus.step_create(conn, "sw-sc1", "impl", role_profile="coder")

        # Cross-scope isolation: wrong scope_id MUST return not_found and leave sw-sc1 untouched.
        bad = bus.step_control(conn, "sw-sc2", sid, "cancel", reason="wrong scope")
        assert bad["ok"] is False and bad["error_code"] == "not_found"
        assert bus.step_get(conn, "sw-sc1", sid)["status"] == "pending"

        # Pause from active -> resume restores active!
        conn.execute(
            "UPDATE steps SET status='active', child_session='w1', escalation_json=? WHERE scope_id='sw-sc1' AND step_id=?",
            (json.dumps({"state": "open", "question": "stuck"}), sid),
        )
        conn.commit()
        r_p = bus.step_control(conn, "sw-sc1", sid, "pause", reason="hold", actor="owner-1")
        assert r_p["ok"] is True and r_p["status"] == "paused"
        r_res = bus.step_control(conn, "sw-sc1", sid, "resume", actor="owner-1")
        assert r_res["ok"] is True and r_res["status"] == "active"

        # Unblock clears escalation_json and sets pending.
        r_un = bus.step_control(conn, "sw-sc1", sid, "unblock")
        assert r_un["ok"] is True and r_un["status"] == "pending"
        assert not (bus.step_get(conn, "sw-sc1", sid).get("escalation_json") or "").strip()

        # Retry increments attempt cleanly.
        att0 = int(bus.step_get(conn, "sw-sc1", sid)["attempt"] or 0)
        r_ret = bus.step_control(conn, "sw-sc1", sid, "retry")
        assert r_ret["ok"] is True and r_ret["status"] == "pending" and r_ret["attempt"] == att0 + 1

        # Reset attempts zeroes attempt; reset zeroes attempt & clears owner.
        r_ra = bus.step_control(conn, "sw-sc1", sid, "reset_attempts")
        assert r_ra["ok"] is True and r_ra["attempt"] == 0
        conn.execute("UPDATE steps SET attempt=3, child_session='w1', status='failed' WHERE scope_id='sw-sc1' AND step_id=?", (sid,))
        conn.commit()
        r_rst = bus.step_control(conn, "sw-sc1", sid, "reset")
        assert r_rst["ok"] is True and r_rst["status"] == "pending" and r_rst["attempt"] == 0
        assert bus.step_get(conn, "sw-sc1", sid).get("child_session") is None

        # Skip -> skipped; Cancel -> cancelled + resolves open escalation.
        r_sk = bus.step_control(conn, "sw-sc1", sid, "skip", reason="unneeded")
        assert r_sk["ok"] is True and r_sk["status"] == "skipped"
        conn.execute(
            "UPDATE steps SET status='active', escalation_json=? WHERE scope_id='sw-sc1' AND step_id=?",
            (json.dumps({"state": "open", "question": "q"}), sid),
        )
        conn.commit()
        r_can = bus.step_control(conn, "sw-sc1", sid, "cancel", reason="abort")
        assert r_can["ok"] is True and r_can["status"] == "cancelled"
        esc_after = json.loads(bus.step_get(conn, "sw-sc1", sid)["escalation_json"])
        assert esc_after["state"] == "resolved"
    finally:
        conn.close()


def test_is_user_owned_pause_ssot_and_watchdog_sweep(tmp_path: Path, monkeypatch):
    assert bus.is_user_owned_pause({"user_stopped": True, "suspended": True, "suspended_by": "user"}) is True
    assert bus.is_user_owned_pause({"user_stopped": False, "suspended": True, "suspended_by": "system"}) is False
    assert bus.is_user_owned_pause({"user_stopped": True, "user_stopped_reason": "interrupted_during_api_call"}) is False
    assert bus.is_user_owned_pause({"suspended": True, "suspend_reason": "workspace_missing", "suspended_by": "watchdog"}) is False
    assert bus.is_user_owned_pause({"suspended": True, "suspended_by": "budget"}) is False

    _wd_service.reset_state_for_tests()
    conn = _conn(tmp_path)
    try:
        old_ts = time.time() - 600.0
        bus.scope_open(
            conn,
            root_swarm_id="sw-sys-p",
            owner_session="primary-sys",
            loop_spec={"suspended": True, "user_stopped": False, "suspended_by": "system", "suspend_reason": "timeout", "explicit_swarm": True},
        )
        conn.execute("UPDATE scopes SET created_ts=? WHERE scope_id='sw-sys-p'", (old_ts,))
        conn.commit()
        sid = bus.step_create(conn, "sw-sys-p", "worker-1", role_profile="coder")
        conn.execute("UPDATE steps SET status='failed' WHERE scope_id='sw-sys-p' AND step_id=?", (sid,))
        conn.commit()
        sent: list[dict] = []
        monkeypatch.setattr(_nudges, "_send_nudge_action", lambda *a, **kw: (sent.append(kw), {"ok": True, "woke": True, "method": "wake"})[1])
        monkeypatch.setattr(_sweep._discovery, "_sync_wait_active", lambda _sid: False)
        acts = _sweep.run_once(conn, now=time.time(), runtime_snapshot={"active_sessions": []}, live_activity={})
        assert any(a.get("rule") == "all_parked_stranded_steps" for a in acts), f"acts={acts!r}"
        assert sent and sent[0]["target_session"] == "primary-sys"
    finally:
        conn.close()
        _wd_service.reset_state_for_tests()


def test_scope_resume_and_reopen_clear_user_stopped_and_watchdog_mute(tmp_path: Path):
    conn = _conn(tmp_path)
    try:
        bus.scope_open(
            conn,
            root_swarm_id="sw-res",
            owner_session="owner-1",
            loop_spec={"suspended": True, "user_stopped": True, "user_stopped_reason": "/stop", "suspended_by": "user"},
        )
        bus.scope_watchdog_state_set(conn, "sw-res", {"muted": True, "pause_state": {"state": "paused_stalled"}, "paused_msg_id": 7})
        conn.execute("UPDATE scopes SET watchdog_muted=1 WHERE scope_id='sw-res'")
        conn.commit()

        r = bus.scope_resume(conn, "sw-res", reason="continue")
        assert r["ok"] is True
        sc = bus.scope_get(conn, "sw-res")
        lp = json.loads(sc["loop_spec_json"])
        assert lp["suspended"] is False and lp["user_stopped"] is False
        assert "user_stopped_reason" not in lp
        assert int(sc["watchdog_muted"] or 0) == 0
        wd = bus.scope_watchdog_state_get(conn, "sw-res")
        assert wd["muted"] is False and wd["pause_state"] == {} and "paused_msg_id" not in wd

        # Reopen also clears watchdog_state_json.muted.
        conn.execute("UPDATE scopes SET state='closed', closed_ts=?, closed_by='done', watchdog_muted=1 WHERE scope_id='sw-res'", (time.time(),))
        conn.commit()
        bus.scope_watchdog_state_set(conn, "sw-res", {"muted": True, "pause_state": {"state": "paused_stalled"}})
        conn.commit()
        rr = bus.scope_reopen(conn, "sw-res")
        assert rr["ok"] is True and rr["reopened"] is True
        assert bus.scope_watchdog_state_get(conn, "sw-res") == {}
    finally:
        conn.close()


def test_scope_cancel_refuses_overwriting_verified_closed_even_with_force(tmp_path: Path):
    conn = _conn(tmp_path)
    try:
        bus.scope_open(conn, root_swarm_id="sw-imm", owner_session="owner-1")
        conn.execute("UPDATE scopes SET state='closed', closed_ts=?, closed_by='verified' WHERE scope_id='sw-imm'", (time.time(),))
        conn.commit()
        res = bus.scope_cancel(conn, "sw-imm", reason="oops", force=True)
        assert res["ok"] is False and res["error_code"] == "already_closed"
        assert bus.scope_get(conn, "sw-imm")["state"] == "closed"
        assert bus.scope_get(conn, "sw-imm")["closed_by"] == "verified"
    finally:
        conn.close()


def test_scope_pause_closed_returns_cannot_pause_error_code(tmp_path: Path):
    conn = _conn(tmp_path)
    try:
        bus.scope_open(conn, root_swarm_id="sw-pcls", owner_session="owner-1")
        conn.execute("UPDATE scopes SET state='closed', closed_ts=?, closed_by='done' WHERE scope_id='sw-pcls'", (time.time(),))
        conn.commit()
        res = bus.scope_pause(conn, "sw-pcls", reason="late")
        assert res["ok"] is False and res["error_code"] == "cannot_pause_closed_or_cancelled"
        assert "cannot pause" in res["error"]
    finally:
        conn.close()


def test_autonomic_verdict_exact_fail_enum(tmp_path: Path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        bus.scope_open(conn, root_swarm_id="sw-ver", owner_session="owner-1")
        monkeypatch.setattr(_auto, "conflict_queue_rows", lambda _c, _s: [{"id": 1}])
        monkeypatch.setattr(_auto, "promote_chained_verifier", lambda _c, _s: False)
        monkeypatch.setattr(_auto, "ensure_conflict_refinery", lambda _c, _s, **_kw: {"ok": True, "created": True})

        # Substring "PARTIAL_FAILURE" must NOT be treated as exact FAIL.
        monkeypatch.setattr(_auto, "_conflict_chain_verdict", lambda _c, _s: (1, "PARTIAL_FAILURE", []))
        r_sub = _auto.reconcile_conflict_chain(conn, "sw-ver")
        assert r_sub.get("failed") is not True and r_sub.get("created") is True

        # Exact "FAIL" IS treated as failed.
        monkeypatch.setattr(_auto, "_conflict_chain_verdict", lambda _c, _s: (1, "FAIL", []))
        r_exact = _auto.reconcile_conflict_chain(conn, "sw-ver")
        assert r_exact.get("failed") is True and r_exact.get("reason") == "verification_failed"
    finally:
        conn.close()


def test_build_budget_summary_accepts_conn_scope_id_and_authoritative_token_summary(tmp_path: Path):
    conn = _conn(tmp_path)
    try:
        bus.scope_open(conn, root_swarm_id="sw-bs", owner_session="owner-1")
        bud = {"usage": {"tokens": 9_999_999, "uncached_tokens": 999_999, "cost_status": "reported"}}
        conn.execute("UPDATE scopes SET budget_json=? WHERE scope_id='sw-bs'", (json.dumps(bud),))
        conn.commit()
        ts = {
            "input_tokens": 1000,
            "output_tokens": 500,
            "cache_read_tokens": 2000,
            "cache_write_tokens": 300,
            "reasoning_tokens": 200,
            "estimated_cost_usd": 0.0,
            "cost_status": "unknown",
        }
        s = bus.build_budget_summary(conn, "sw-bs", token_summary=ts)
        assert s["usage"]["uncached_tokens"] == 1500
        assert s["usage"]["cache_read_tokens"] == 2000
        assert s["usage"]["cache_write_tokens"] == 300
        assert s["usage"]["reasoning_tokens"] == 200
        assert s["usage"]["tokens"] == 3800
        assert s["cost_status"] == "unknown"
        assert "budget_frozen" in s and s["budget_frozen"] is False
    finally:
        conn.close()


def test_pool_savepoint_and_huddle_meta_do_not_swallow_silently(tmp_path: Path, caplog):
    conn = _conn(tmp_path)
    try:
        bus.scope_open(conn, root_swarm_id="sw-err", owner_session="owner-1")
        # Huddle meta write error MUST log warning and raise.
        conn.execute("DROP TABLE runtime_kv")
        conn.commit()
        with caplog.at_level(logging.WARNING, logger="hermes_swarm.bus.messaging"):
            with pytest.raises(Exception):
                _msg._set_huddle_meta(conn, "sw-err", "th-1", 5)
        assert any("_set_huddle_meta failed" in r.message for r in caplog.records)
        # Pool helper keeps _log bound cleanly.
        assert _pool._log.name == "hermes_swarm.bus"
    finally:
        conn.close()
