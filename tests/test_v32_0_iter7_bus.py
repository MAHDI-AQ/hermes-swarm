"""Iteration 7 Lane 7B-A tests: Sovereign Primary control plane bus invariants."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bus  # noqa: E402
from _bus import blobs as _blobs  # noqa: E402
from _bus import campaigns_audit as _ca  # noqa: E402


def _fresh_conn(tmp_path: Path):
    conn = bus.connect(str(tmp_path / "swarm_bus.db"), pooled=False)
    return conn


def test_lck04_scope_cancel_writes_cancelled_state(tmp_path: Path):
    conn = _fresh_conn(tmp_path)
    try:
        bus.scope_open(conn, root_swarm_id="sw-canc", owner_session="owner-1")
        res = bus.scope_cancel(conn, "sw-canc", reason="user stopped")
        assert res["ok"] is True
        assert res["cancelled"] is True
        row = bus.scope_get(conn, "sw-canc")
        assert row is not None
        assert row["state"] == "cancelled"
        assert row["closed_by"] == "cancelled"
        # Re-cancelling is idempotent.
        again = bus.scope_cancel(conn, "sw-canc", reason="repeat")
        assert again["ok"] is True and again["already"] is True
    finally:
        conn.close()


def test_a08_campaign_open_preserves_zero_unlimited_epochs(tmp_path: Path):
    conn = _fresh_conn(tmp_path)
    try:
        bus.scope_open(conn, root_swarm_id="sw-ep0", owner_session="owner-1")
        camp = bus.campaign_open(
            conn,
            campaign_id="camp-0",
            scope_id="sw-ep0",
            goal="unlimited run",
            max_epochs=0,
        )
        assert camp["ok"] is True
        assert camp["max_epochs"] == 0
    finally:
        conn.close()


def test_a10_a11_pool_defaults_and_workers_max_parity():
    from _bus import pool as _pool

    old = _pool.limits()
    try:
        # Check live aligned defaults via fresh module constants if untouched, or verify set_limits parity.
        res = _pool.set_limits(children_max=12, spawn_depth=0, tree_cap=0, member_cap=0, source="test")
        assert res["children_max"] == 12
        assert res["workers_max"] == 12
        assert res["spawn_depth"] == 0
        assert res["tree_cap"] == 0
        assert res["member_cap"] == 0
        # Confirm 0 stays 0.
        res0 = _pool.set_limits(children_max=0, source="test")
        assert res0["workers_max"] == 0
    finally:
        _pool.set_limits(
            children_max=old["children_max"],
            workers_max=old["workers_max"],
            spawn_depth=old["spawn_depth"],
            tree_cap=old["tree_cap"],
            member_cap=old["member_cap"],
            source=old["source"],
        )


def test_a12_budget_snapshot_honors_small_override_without_clamping(tmp_path: Path):
    conn = _fresh_conn(tmp_path)
    try:
        bus.scope_open(conn, root_swarm_id="sw-ov", owner_session="owner-1")
        snap = _ca._budget_snapshot(conn, "sw-ov", "sw-ov", max_members_override=2)
        assert snap["tree_cap"] == 2
        snap0 = _ca._budget_snapshot(conn, "sw-ov", "sw-ov", max_members_override=0)
        assert snap0["tree_cap"] == 0
        assert snap0["unlimited"] is True
    finally:
        conn.close()


def test_a16_record_usage_preserves_launch_envelope_metadata(tmp_path: Path):
    conn = _fresh_conn(tmp_path)
    try:
        bus.scope_open(conn, root_swarm_id="sw-env", owner_session="owner-1")
        env = {"profile": "P5", "token_envelope": 600_000, "enforced": False}
        conn.execute(
            "UPDATE scopes SET budget_json=? WHERE scope_id=?",
            (json.dumps({"limits": {}, "usage": {}, "launch_envelope": env}), "sw-env"),
        )
        conn.commit()
        res = bus.record_usage_and_check_budget(conn, "sw-env", uncached_tokens=1500)
        assert res["ok"] is True
        raw = bus.scope_get(conn, "sw-env")["budget_json"]
        bud = json.loads(raw)
        assert bud["launch_envelope"] == env
        assert bud["usage"]["uncached_tokens"] == 1500
    finally:
        conn.close()


def test_build_budget_summary_and_update_limits_contract(tmp_path: Path):
    conn = _fresh_conn(tmp_path)
    try:
        bus.scope_open(conn, root_swarm_id="sw-bud", owner_session="owner-1")
        # Fresh scope: unlimited.
        s0 = bus.build_budget_summary(bus.scope_get(conn, "sw-bud"))
        assert s0["unlimited"] is True
        assert s0["pct_used"] is None
        assert s0["binding_dim"] == ""
        assert s0["status"] == "ok"
        assert s0["frozen"] is False
        assert s0["source"] == "none"

        # Runtime config default applies when scope has no explicit limit.
        s_cfg = bus.build_budget_summary(
            bus.scope_get(conn, "sw-bud"),
            runtime_cfg={"max_scope_tokens_default": 500_000},
        )
        assert s_cfg["unlimited"] is False
        assert s_cfg["limits"]["max_tokens"] == 500_000
        assert s_cfg["source"] == "config"

        # Replay sw-9667757589 overshot freeze (952,590 / 600,000 = 158.77%).
        bud = {
            "limits": {"max_tokens": 600_000, "max_uncached_tokens": 600_000},
            "usage": {"uncached_tokens": 952_590, "cache_read_tokens": 5_880_576, "cost_usd": 0.0},
            "launch_envelope": {"enforced": True, "token_envelope": 600_000},
            "status": "freeze_100",
        }
        conn.execute("UPDATE scopes SET budget_json=? WHERE scope_id=?", (json.dumps(bud), "sw-bud"))
        conn.commit()
        sf = bus.build_budget_summary(bus.scope_get(conn, "sw-bud"))
        assert sf["frozen"] is True
        assert sf["status"] == "freeze_100"
        assert sf["pct_used"] == 158.77 or sf["pct_used"] > 158.0
        assert sf["binding_dim"] in ("max_uncached_tokens", "max_tokens")
        assert sf["source"] == "launch_envelope"

        # 2x raise from overshot base lifts above current usage and unfreezes.
        raised = bus.budget_update_scope_limits(conn, "sw-bud", raise_multiplier=2.0, unfreeze=True)
        assert raised["ok"] is True
        assert raised["limits"]["max_uncached_tokens"] >= 1_905_180
        assert raised["budget_summary"]["frozen"] is False
        assert raised["budget_summary"]["status"] == "ok"

        # Explicit patch with alias max_errors=0 sets unlimited cleanly.
        patched = bus.budget_update_scope_limits(conn, "sw-bud", {"max_errors": 5, "freeze_action": "warn"})
        assert patched["ok"] is True
        assert patched["limits"]["max_tool_errors"] == 5
        assert patched["budget_summary"]["freeze_action"] == "warn"

        # clear_all=True restores unlimited and marks launch_envelope enforced=False.
        cleared = bus.budget_update_scope_limits(conn, "sw-bud", clear_all=True, unfreeze=True)
        assert cleared["ok"] is True
        cs = cleared["budget_summary"]
        assert cs["unlimited"] is True
        assert cs["pct_used"] is None
        assert cs["frozen"] is False
        stored_bud = json.loads(bus.scope_get(conn, "sw-bud")["budget_json"])
        assert stored_bud["launch_envelope"]["enforced"] is False
    finally:
        conn.close()


def test_ora03_untouched_auto_placeholder_does_not_block_close(tmp_path: Path):
    conn = _fresh_conn(tmp_path)
    try:
        bus.scope_open(conn, root_swarm_id="sw-ph", owner_session="owner-1")
        # Seed an untouched auto_placeholder pending step.
        bus.step_create(conn, "sw-ph", "coder-2", work_packet={"auto_placeholder": True})
        res = bus.scope_close(conn, "sw-ph", "owner-1", force=False)
        assert res["ok"] is True and res["closed"] is True
        st_rows = bus.step_list(conn, "sw-ph")
        assert len(st_rows) == 1
        assert st_rows[0]["status"] == "skipped"
        pkt = json.loads(st_rows[0]["work_packet_json"])
        assert pkt.get("auto_superseded") is True

        # A real non-placeholder pending step MUST still block non-forced close.
        bus.scope_open(conn, root_swarm_id="sw-real", owner_session="owner-1")
        bus.step_create(conn, "sw-real", "sim-dev", work_packet={})
        blocked = bus.scope_close(conn, "sw-real", "owner-1", force=False)
        assert blocked["ok"] is False and blocked["closed"] is False
    finally:
        conn.close()


def test_aud7_governance_non_security_spikes_isolated_and_behavioral_alerts_separated(tmp_path: Path):
    conn = _fresh_conn(tmp_path)
    try:
        bus.scope_open(conn, root_swarm_id="sw-a", owner_session="owner-1")
        bus.scope_open(conn, root_swarm_id="sw-b", owner_session="owner-1")
        # 6 budget_freeze blocks must NEVER trigger denial_spike or possible_prompt_injection.
        for i in range(6):
            r = bus.audit_append(
                conn,
                "sw-a",
                actor_session="coder-1",
                event_type="budget_freeze",
                tool_name="terminal",
                decision="block",
                reason="budget cap",
                ts=1000.0 + i,
            )
            assert r["ok"] is True
            assert r["denial_spike"] is False
        ver_bf = bus.audit_verify(conn, "sw-a")
        assert ver_bf["verified"] is True
        assert ver_bf["anomalies"] == []
        assert ver_bf["behavioral_alerts"] == []

        # 3 security denials in sw-a + 3 in sw-b must NOT cross-contaminate.
        for i in range(3):
            assert bus.audit_append(conn, "sw-a", actor_session="actor-x", event_type="policy_deny", tool_name="terminal", decision="block", ts=2000.0 + i)["denial_spike"] is False
            assert bus.audit_append(conn, "sw-b", actor_session="actor-x", event_type="policy_deny", tool_name="terminal", decision="block", ts=2000.0 + i)["denial_spike"] is False

        # 2 more in sw-a reaches 5 -> denial_spike=True and behavioral_alerts ONLY (not crypto anomalies).
        assert bus.audit_append(conn, "sw-a", actor_session="actor-x", event_type="policy_deny", tool_name="terminal", decision="block", ts=2003.0)["denial_spike"] is False
        fifth = bus.audit_append(conn, "sw-a", actor_session="actor-x", event_type="policy_deny", tool_name="terminal", decision="block", ts=2004.0)
        assert fifth["denial_spike"] is True
        ver = bus.audit_verify(conn, "sw-a")
        assert ver["verified"] is True
        assert ver["anomalies"] == []
        assert "possible_prompt_injection" in ver["behavioral_alerts"]
    finally:
        conn.close()


def test_aud7_receipt_torn_eof_tolerated_and_chain_reset_detected(tmp_path: Path):
    conn = _fresh_conn(tmp_path)
    try:
        bus.scope_open(conn, root_swarm_id="sw-r", owner_session="owner-1")
        rpath = tmp_path / "audit_receipts.jsonl"
        bus.audit_append(conn, "sw-r", actor_session="a1", event_type="allow_op", decision="allow", ts=100.0, receipt_path=rpath)
        # Simulate torn crash write at EOF.
        with open(rpath, "a", encoding="utf-8") as fh:
            fh.write('{"seq": 2, "entry_hash": "trunc')
        ver_eof = bus.audit_verify(conn, "sw-r", receipt_path=rpath)
        assert ver_eof["verified"] is True

        # Empty table reset sets chain_reset_detected and increments reset_count.
        conn.execute("DELETE FROM audit_chain")
        conn.commit()
        res = bus.audit_append(conn, "sw-r", actor_session="a1", event_type="restart", decision="allow", ts=200.0, receipt_path=rpath)
        assert res["ok"] is True and res["anchor_reset"] is True
        ver_reset = bus.audit_verify(conn, "sw-r", receipt_path=rpath)
        assert ver_reset["verified"] is True
        assert ver_reset["chain_reset_detected"] is True
        assert ver_reset["reset_count"] >= 1
    finally:
        conn.close()


def test_el13_mem_blobs_dir_outside_repo_root(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-home"))
    p = _blobs._mem_blobs_dir().resolve()
    assert not p.is_relative_to(ROOT)
    assert "plugin-data" in p.parts
