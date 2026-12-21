"""v0.31 Cut 3 tests: hard pre_tool seat budgets, read-only verifier block, 360s continue_wait baton,
Primary polling lock, Tier-1 retry cap, and finops_forensics deduplicated span math.
"""

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

from _kit import load

bus = load("bus")
init = load("__init__")
pre_tool = load("_hooks.pre_tool")
rs = load("runtime_state")
sync_baton = load("_runner.sync_baton")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_SWARM_DB_PATH", raising=False)
    db = bus.db_path()
    monkeypatch.setenv("HERMES_SWARM_DB_PATH", db)
    conn = bus.connect(db)
    pre_tool.reset_seat_budgets_for_tests()
    sync_baton.reset_for_tests()
    bus.reset_finops_state_for_tests()
    yield SimpleNamespace(tmp=tmp_path, home=home, db=db, conn=conn)
    pre_tool.reset_seat_budgets_for_tests()
    sync_baton.reset_for_tests()
    bus.reset_finops_state_for_tests()
    try:
        bus.close_lineage_writer()
        bus.close_pooled(db)
    except Exception:
        pass


def _open_scope(conn, sid: str, owner: str = "sess-primary", *, tier: str = "B", loop_spec: dict | None = None) -> str:
    bus.scope_open(
        conn,
        root_swarm_id=sid,
        scope_id=sid,
        owner_session=owner,
        tier=tier,
        vision_anchor={"goal": "cut3 test"},
        loop_spec=loop_spec or {},
    )
    rs._session_coords_set(owner, sid, sid)
    return sid


def _bind_seat(
    conn,
    sid: str,
    session_id: str,
    *,
    role_name: str,
    role_profile: str,
    lane_key: str | None = None,
    packet: dict | None = None,
) -> int:
    bus.roster_upsert(
        conn,
        sid,
        session_id,
        role_name=role_name,
        role_profile=role_profile,
        parent_session="sess-primary",
    )
    step_id = int(bus.step_create(
        conn,
        sid,
        lane_key or role_name,
        role_profile=role_profile,
        work_packet=packet or {},
    ))
    conn.execute(
        "UPDATE steps SET child_session = ?, status = 'active' WHERE scope_id = ? AND step_id = ?",
        (session_id, sid, step_id),
    )
    conn.commit()
    rs._session_coords_set(session_id, sid, sid)
    rs._record_session_role_profile(session_id, role_profile)
    return step_id


def _call_pre_tool(session_id: str, tool_name: str, args: dict | None = None, tcid: str = ""):
    return pre_tool._on_pre_tool_call(
        tool_name=tool_name,
        args=args or {},
        session_id=session_id,
        tool_call_id=tcid,
    )


def _set_cfg(monkeypatch, overrides: dict):
    base = dict(rs.get_runtime_config())
    base.update(overrides)
    monkeypatch.setattr(rs, "get_runtime_config", lambda refresh=False: dict(base))


# ── 1. Verifier & spec_test_author READ-ONLY write block ──────────────────────


@pytest.mark.parametrize(
    "tool_name",
    ["write_file", "patch", "edit_file", "create_file", "delete_file"],
)
def test_verifier_readonly_blocks_all_mutating_file_tools(env, tool_name):
    sid = _open_scope(env.conn, "sw-c3-ro-ver")
    _bind_seat(
        env.conn,
        sid,
        "sess-ver-1",
        role_name="verifier-1",
        role_profile="verifier",
        packet={"precomputed_verify_bundle": {"builder_test_rc": 0}},
    )
    res = _call_pre_tool("sess-ver-1", tool_name, {"path": "foo.py", "content": "x"})
    assert isinstance(res, dict) and res.get("action") == "block", res
    msg = str(res.get("message") or "").lower()
    assert "read-only" in msg and "hive_submit" in msg


def test_spec_test_author_readonly_blocks_write_and_honors_packet_cap(env):
    sid = _open_scope(env.conn, "sw-c3-spec")
    _bind_seat(
        env.conn,
        sid,
        "sess-spec-1",
        role_name="spec_test_author",
        role_profile="researcher",
        lane_key="spec_test_author",
        packet={"spec_test_author": True, "max_tool_calls": 6},
    )
    # Write tools blocked even though role_profile is 'researcher'.
    wres = _call_pre_tool("sess-spec-1", "write_file", {"path": "test_x.py", "content": "pass"})
    assert isinstance(wres, dict) and wres.get("action") == "block", wres
    assert "spec_test_author" in str(wres.get("message") or "")

    # 6 non-exempt domain probes allowed, 7th blocked with exact message.
    for i in range(6):
        assert _call_pre_tool("sess-spec-1", "terminal", {"command": f"echo p{i}"}, tcid=f"tc-s-{i}") is None
    blocked = _call_pre_tool("sess-spec-1", "terminal", {"command": "echo p6"}, tcid="tc-s-6")
    assert isinstance(blocked, dict) and blocked.get("action") == "block", blocked
    assert "Verification probe budget reached" in str(blocked.get("message") or "")
    assert "hive_submit" in str(blocked.get("message") or "")
    # hive_submit and hive_post remain allowed.
    assert _call_pre_tool("sess-spec-1", "hive_submit", {"outcome": "done"}, tcid="tc-s-sub") is None
    assert _call_pre_tool("sess-spec-1", "hive_post", {"to": "coordinator", "message": "done"}, tcid="tc-s-post") is None


# ── 2. Verifier hard probe cap (3 green / 6 red / 0 unlimited) ───────────────


def test_verifier_green_bundle_capped_at_3_and_submit_allowed(env, monkeypatch):
    _set_cfg(monkeypatch, {"verifier_green_max_tool_calls": 3})
    sid = _open_scope(env.conn, "sw-c3-ver-green")
    _bind_seat(
        env.conn,
        sid,
        "sess-ver-g",
        role_name="verifier-1",
        role_profile="verifier",
        packet={"precomputed_verify_bundle": {"builder_test_rc": 0, "builder_test_cmd": "pytest"}},
    )
    for i in range(3):
        assert _call_pre_tool("sess-ver-g", "terminal", {"command": f"echo g{i}"}, tcid=f"vg-{i}") is None
    blocked = _call_pre_tool("sess-ver-g", "terminal", {"command": "pytest -q"}, tcid="vg-3")
    assert isinstance(blocked, dict) and blocked.get("action") == "block", blocked
    bmsg = str(blocked.get("message") or "")
    assert "Verification probe budget reached" in bmsg and "verifier_green_max_tool_calls" in bmsg
    # hive_submit and hive_post always exit cleanly.
    assert _call_pre_tool("sess-ver-g", "hive_submit", {"outcome": "pass"}, tcid="vg-sub") is None
    assert _call_pre_tool("sess-ver-g", "hive_post", {"to": "lead", "message": "verdict"}, tcid="vg-post") is None


def test_verifier_red_or_absent_bundle_capped_at_6(env, monkeypatch):
    _set_cfg(monkeypatch, {"verifier_red_max_tool_calls": 6})
    sid = _open_scope(env.conn, "sw-c3-ver-red")
    _bind_seat(
        env.conn,
        sid,
        "sess-ver-r",
        role_name="verifier-1",
        role_profile="verifier",
        packet={"precomputed_verify_bundle": {"builder_test_rc": 1, "builder_test_cmd": "pytest"}},
    )
    for i in range(6):
        assert _call_pre_tool("sess-ver-r", "terminal", {"command": f"echo r{i}"}, tcid=f"vr-{i}") is None
    blocked = _call_pre_tool("sess-ver-r", "terminal", {"command": "echo extra"}, tcid="vr-6")
    assert isinstance(blocked, dict) and blocked.get("action") == "block", blocked
    bmsg = str(blocked.get("message") or "")
    assert "Verification probe budget reached" in bmsg and "verifier_red_max_tool_calls" in bmsg


def test_verifier_zero_means_unlimited(env, monkeypatch):
    _set_cfg(monkeypatch, {"verifier_green_max_tool_calls": 0})
    sid = _open_scope(env.conn, "sw-c3-ver-unlim")
    _bind_seat(
        env.conn,
        sid,
        "sess-ver-u",
        role_name="verifier-1",
        role_profile="verifier",
        packet={"precomputed_verify_bundle": {"builder_test_rc": 0}},
    )
    for i in range(10):
        assert _call_pre_tool("sess-ver-u", "read_file", {"path": f"u{i}.py"}, tcid=f"vu-{i}") is None


# ── 3. Tier-1 @maker anti-churn guard (25 reminder / 45 hard gate / 0 unlim) ─


def test_tier1_maker_25_reminder_and_45_hard_gate(env, monkeypatch):
    _set_cfg(monkeypatch, {"maker_soft_tool_call_reminder": 25, "maker_hard_max_tool_calls": 45})
    reminders: list[tuple[str, str]] = []
    monkeypatch.setattr(rs, "_role_hint_put", lambda sess, msg: reminders.append((sess, msg)))
    sid = _open_scope(env.conn, "sw-c3-maker", tier="B", loop_spec={"topology": "pipeline"})
    _bind_seat(env.conn, sid, "sess-maker-1", role_name="coder-1", role_profile="coder")

    for i in range(24):
        assert _call_pre_tool("sess-maker-1", "terminal", {"command": f"echo m{i}"}, tcid=f"mk-{i}") is None
    assert reminders == [], f"Unexpected early reminder: {reminders}"

    # 25th call is allowed and triggers exactly one soft wrap reminder.
    assert _call_pre_tool("sess-maker-1", "terminal", {"command": "echo m24"}, tcid="mk-24") is None
    assert len(reminders) == 1
    assert "25" in reminders[0][1] and "hive_submit" in reminders[0][1]

    for i in range(25, 45):
        assert _call_pre_tool("sess-maker-1", "terminal", {"command": f"echo m{i}"}, tcid=f"mk-{i}") is None
    assert len(reminders) == 1  # fired once only

    # 46th domain call is hard-blocked; hive_submit and hive_post remain allowed.
    blocked = _call_pre_tool("sess-maker-1", "terminal", {"command": "echo m45"}, tcid="mk-45")
    assert isinstance(blocked, dict) and blocked.get("action") == "block", blocked
    assert "hive_submit" in str(blocked.get("message") or "")
    assert _call_pre_tool("sess-maker-1", "hive_submit", {"outcome": "done"}, tcid="mk-sub") is None
    assert _call_pre_tool("sess-maker-1", "hive_post", {"to": "lead", "message": "ok"}, tcid="mk-post") is None


def test_tier1_maker_zero_means_unlimited(env, monkeypatch):
    _set_cfg(monkeypatch, {"maker_soft_tool_call_reminder": 0, "maker_hard_max_tool_calls": 0})
    sid = _open_scope(env.conn, "sw-c3-maker-unlim", tier="B")
    _bind_seat(env.conn, sid, "sess-maker-u", role_name="coder-1", role_profile="coder")
    for i in range(50):
        assert _call_pre_tool("sess-maker-u", "read_file", {"path": f"u{i}.py"}, tcid=f"mku-{i}") is None


# ── 4. Primary polling lock during active wait=True baton ─────────────────────


def test_primary_polling_lock_blocks_while_active_and_unlocks_when_awaiting_human(env):
    sid = _open_scope(env.conn, "sw-c3-polllock", owner="sess-primary")
    bus.roster_upsert(env.conn, sid, "sess-worker-1", role_name="coder-1", role_profile="coder", parent_session="sess-primary")
    with sync_baton._REG_LOCK:
        sync_baton._ACTIVE_WAITS[sid] = 1
    try:
        assert sync_baton.sync_wait_active(sid) is True
        for tool_name, args in [
            ("hive_scope", {"action": "status", "scope_id": sid}),
            ("hive_scope", {"action": "list"}),
            ("hive_inbox", {"scope_id": sid}),
            ("hive_post", {"scope_id": sid, "to": "coder-1", "message": "status?"}),
            ("hive_task", {"action": "list", "scope_id": sid}),
        ]:
            res = _call_pre_tool("sess-primary", tool_name, args)
            assert isinstance(res, dict) and res.get("action") == "block", (tool_name, args, res)
            assert f"hive_scope(action='resume', scope_id='{sid}', wait=True)" in str(res.get("message") or "")

        # Resume itself stays allowed, and non-Primary worker hive_post stays allowed.
        assert _call_pre_tool("sess-primary", "hive_scope", {"action": "resume", "scope_id": sid, "wait": True}) is None
        rs._session_coords_set("sess-worker-1", sid, sid)
        rs._record_session_role_profile("sess-worker-1", "coder")
        assert _call_pre_tool("sess-worker-1", "hive_post", {"scope_id": sid, "to": "primary", "message": "progress"}) is None

        # When scope is awaiting_human, Primary is unlocked.
        env.conn.execute(
            "INSERT INTO messages(scope_id, sender_session, sender_name, kind, body, audience, board_seq, ts) "
            "VALUES (?, 'sess-worker-1', 'coder-1', 'need_decision', 'Approve?', 'human', 1, ?)",
            (sid, time.time()),
        )
        env.conn.commit()
        assert _call_pre_tool("sess-primary", "hive_scope", {"action": "status", "scope_id": sid}) is None
        assert _call_pre_tool("sess-primary", "hive_inbox", {"scope_id": sid}) is None
    finally:
        sync_baton.reset_for_tests()
    assert sync_baton.sync_wait_active(sid) is False


# ── 5. 360s slice -> continue_wait vs explicit short timeout -> timeout ───────


def test_sync_baton_default_slice_is_360_and_returns_continue_wait(env, monkeypatch):
    assert sync_baton._SYNC_WAIT_SLICE_S == 360.0
    sid = _open_scope(env.conn, "sw-c3-cw")
    bus.roster_upsert(env.conn, sid, "sess-active-cw", role_name="coder-1", role_profile="coder", parent_session="sess-primary")
    env.conn.execute("UPDATE roster SET state = 'active' WHERE scope_id = ?", (sid,))
    env.conn.commit()

    monkeypatch.setattr(sync_baton, "_SYNC_WAIT_SLICE_S", 0.15)
    t0 = time.monotonic()
    res = sync_baton.run_scope_until_settled_or_blocked(
        None, env.conn, sid, options=sync_baton.SyncLaunchOptions(wait=True, timeout_s=0.0)
    )
    elapsed = time.monotonic() - t0
    assert res.get("ok") is True and res.get("status") == "continue_wait", res
    assert "timeout" not in json.dumps(res).lower(), res
    assert f"hive_scope(action='resume', scope_id='{sid}', wait=True)" in str(res.get("next") or "")
    assert 0.1 <= elapsed < 1.5

    # Explicit short caller timeout_s < slice preserves status='timeout'.
    res_to = sync_baton.run_scope_until_settled_or_blocked(
        None, env.conn, sid, options=sync_baton.SyncLaunchOptions(wait=True, timeout_s=0.08)
    )
    assert res_to.get("ok") is True and res_to.get("status") == "timeout", res_to


def test_sync_baton_tier1_retry_cap_surfaces_failing_evidence(env):
    sid = _open_scope(env.conn, "sw-c3-retrycap", tier="B", loop_spec={"topology": "pipeline"})
    step_id = int(bus.step_create(env.conn, sid, "coder-1", role_profile="coder", work_packet={}))
    env.conn.execute("UPDATE steps SET attempt = 3, status = 'pending' WHERE scope_id = ? AND step_id = ?", (sid, step_id))
    env.conn.execute(
        "INSERT INTO artifacts(scope_id, step_id, attempt, name, type, body, meta_json, producer_session, created_ts) "
        "VALUES (?, ?, 2, 'pytest.log', 'evidence', 'AssertionError: expected 2 got 1', ?, 'sess-coder', ?)",
        (sid, step_id, json.dumps({"returncode": 1, "command": "pytest"}), time.time()),
    )
    env.conn.commit()
    res = sync_baton.run_scope_until_settled_or_blocked(
        None, env.conn, sid, options=sync_baton.SyncLaunchOptions(wait=True, timeout_s=1.0)
    )
    assert res.get("reason") == "retry_cap_reached", res
    assert res.get("max_retries") == 1
    assert "AssertionError" in str(res.get("failing_evidence") or "")

    # Explicitly setting max_retries=0 means unlimited.
    assert sync_baton.effective_tier1_max_retries({"tier": "B", "loop_spec_json": json.dumps({"max_retries": 0})}) == 0


# ── 6. finops_forensics deduplicated Primary & span math ─────────────────────


def test_finops_deduplicates_primary_rows_and_excludes_wait_slices(env):
    conn = env.conn
    sid = _open_scope(conn, "sw-c3-fx")
    # Active Primary row with tokens and gap=0.
    bus.finops_record_usage(
        conn, sid, "sess-primary",
        tokens_in=500, tokens_out=100, wall_active_s=12.0,
        role="primary", role_profile="primary",
    )
    # Phantom zero-active Primary row holding a stale 628.7s wait-slice gap.
    bus.finops_record_resumption_idle_gap(
        conn, sid, idle_gap_s=628.7,
        session_id="Primary", role="primary", role_profile="primary",
    )
    rep = bus.finops_scope_report(conn, sid)
    primary_rows = [r for r in rep["seats"] if "primary" in str(r.get("role_profile") or "").lower()]
    assert len(primary_rows) == 1, rep["seats"]
    assert primary_rows[0]["total_tokens"] == 600
    assert primary_rows[0]["wall_active_s"] == pytest.approx(12.0)

    # While a subagent is actively executing (started_ts <= now, not stopped/finished),
    # resumption_idle_gap_s must be 0.0 (covers thinking/decoding before first tool call).
    bus.roster_upsert(conn, sid, "sess-w1", role_name="coder-1", role_profile="coder", parent_session="sess-primary")
    conn.execute(
        "UPDATE roster SET started_ts = ?, last_turn_end_ts = NULL, stopped_ts = NULL, state = 'active' "
        "WHERE scope_id = ? AND child_session = 'sess-w1'",
        (1000.0, sid),
    )
    conn.execute("UPDATE scopes SET created_ts = 1000.0, closed_ts = 1320.0 WHERE scope_id = ?", (sid,))
    conn.commit()
    assert bus.finops_compute_resumption_idle_gap(conn, sid, now=1300.0) == 0.0

    # Active wait=True baton slice also yields 0.0 gap.
    with sync_baton._REG_LOCK:
        sync_baton._ACTIVE_WAITS[sid] = 1
    try:
        assert bus.finops_compute_resumption_idle_gap(conn, sid, now=1500.0) == 0.0
    finally:
        sync_baton.reset_for_tests()

    # Full lifecycle span [started_ts -> stopped_ts] is included in active disjoint union,
    # clamping the stale 628.7s Primary gap down to the true bounded gap (20.0s).
    conn.execute(
        "UPDATE roster SET stopped_ts = 1300.0, state = 'retired' WHERE scope_id = ? AND child_session = 'sess-w1'",
        (sid,),
    )
    conn.commit()
    rec = bus.finops_record_active_spans(conn, sid, now=1320.0)
    assert rec["ok"] is True
    rep2 = bus.finops_scope_report(conn, sid)
    assert rep2["span_diagnostics"]["scope_wall_s"] == pytest.approx(320.0)
    assert rep2["span_diagnostics"]["active_union_s"] == pytest.approx(300.0)
    assert rep2["span_diagnostics"]["resumption_idle_gap_s"] == pytest.approx(20.0)
    assert rep2["totals"]["resumption_idle_gap_s"] == pytest.approx(20.0)
    p2 = [r for r in rep2["seats"] if "primary" in str(r.get("role_profile") or "").lower()]
    assert len(p2) == 1
    assert p2[0]["resumption_idle_gap_s"] <= 20.0


def test_tier1_maker_direct_ssh_invariant_exempt(env):
    sid = _open_scope(env.conn, "sw-c3-ssh", tier="B")
    _bind_seat(env.conn, sid, "sess-ssh-1", role_name="coder-1", role_profile="coder")
    for i in range(60):
        assert _call_pre_tool("sess-ssh-1", "terminal", {"command": f"ssh devbox 'uptime {i}'"}, tcid=f"ssh-{i}") is None
