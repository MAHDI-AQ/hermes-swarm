"""v0.36.2 Lane A tests: Runtime, Baton & Guards (failing-first)."""
from __future__ import annotations

import importlib
import json
import sqlite3
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]

from _kit import load  # noqa: E402

bus = load("bus")
tools = load("tools")
init = load("__init__")
primary_gates = load("_guard.primary_gates")
shell_lex = load("_guard.shell_lex")
live_wiring = load("_hooks.live_wiring")
pre_tool = load("_hooks.pre_tool")
outer_loop = load("_runner.outer_loop")
sync_baton = load("_runner.sync_baton")
wake_steer = load("_runner.wake_steer")
scope_tool = load("_tools.scope")


def _make_conn(tmp_path: Path, name: str = "bus.db") -> tuple[Path, sqlite3.Connection]:
    db_path = tmp_path / name
    conn = bus.connect(db_path)
    return db_path, conn


def _open_root_scope(
    conn: sqlite3.Connection,
    scope_id: str,
    owner: str = "owner-1",
    *,
    tier: str = "B",
    max_members: int = 0,
    loop_spec: dict | None = None,
    goal: str = "Deliver a verified plan and summary.",
) -> dict:
    bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session=owner,
        tier=tier,
        vision_anchor={"goal": goal},
        loop_spec=loop_spec or {},
        max_members=max_members,
        scope_id=scope_id,
    )
    return bus.scope_get(conn, scope_id)


# ── Task 1: 0 = unlimited for spawn_envelope, copy to opt-in gate, inspect scope_profile ──


def test_t1_spawn_envelope_zero_unlimited_never_mutates_max_members():
    live_wiring.reset_launch_envelopes_for_tests()
    env = live_wiring.estimate_launch_envelope(
        {"goal": "Build a multi-module research pack", "profile": "P5", "owner_session": "s-u"},
        runtime_cfg={"launch_seat_ceiling": 0, "launch_tokens_per_seat": 0},
    )
    assert env["spawn_envelope"] == 0
    assert env["token_envelope"] == 0

    caller_args = {"action": "launch", "goal": "Build a pack", "profile": "P5"}
    with patch.object(live_wiring, "_runtime_cfg", return_value={"launch_seat_ceiling": 0, "launch_tokens_per_seat": 0}):
        with patch.object(live_wiring._tb, "preflight_spend_shield", return_value={"allowed": True, "action": "allow", "reason": "ok"}):
            res = live_wiring.launch_spend_shield("s-u", caller_args)
    assert res["allowed"] is True
    assert "max_members" not in caller_args
    assert res["envelope"]["spawn_envelope"] == 0


def test_t1_spawn_envelope_positive_ceiling_caps_and_applies():
    live_wiring.reset_launch_envelopes_for_tests()
    env = live_wiring.estimate_launch_envelope(
        {"goal": "Build a pack", "profile": "P5", "owner_session": "s-c"},
        runtime_cfg={"launch_seat_ceiling": 3, "launch_tokens_per_seat": 10000, "launch_min_token_envelope": 20000},
    )
    assert env["spawn_envelope"] == 3
    assert env["token_envelope"] >= 30000

    caller_args = {"action": "launch", "goal": "Build a pack", "profile": "P5"}
    with patch.object(live_wiring, "_runtime_cfg", return_value={"launch_seat_ceiling": 3, "launch_tokens_per_seat": 0}):
        with patch.object(live_wiring._tb, "preflight_spend_shield", return_value={"allowed": True, "action": "allow", "reason": "ok"}):
            res = live_wiring.launch_spend_shield("s-c", caller_args)
    assert res["allowed"] is True
    assert caller_args["max_members"] == 3


def test_t1_scope_open_passes_copy_to_opt_in_gate(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "t1_copy.db")
    seen_ids: list[int] = []

    def _mutating_gate(sess: str, payload: dict) -> tuple[bool, str]:
        seen_ids.append(id(payload))
        payload["max_members"] = 2
        payload["injected"] = True
        return True, ""

    fake_pkg = types.SimpleNamespace(is_swarm_opt_in_allowed=_mutating_gate)
    args = {"action": "open", "goal": "Write report", "tier": "B"}
    try:
        with patch.object(tools, "_plugin_module", return_value=fake_pkg):
            with patch.object(tools, "_is_explicit_db_override", return_value=(True, db_path)):
                with patch.object(tools, "_db_path", return_value=db_path):
                    raw = scope_tool.hive_scope(args, session_id="owner-copy")
        out = json.loads(raw)
        assert out["ok"] is True, out
        assert "max_members" not in args
        assert "injected" not in args
        assert seen_ids and seen_ids[0] != id(args)
    finally:
        bus.close_pooled(db_path)


def test_t1_inspect_exposes_scope_profile(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "t1_prof.db")
    try:
        _open_root_scope(
            conn,
            "sw-prof",
            owner="owner-prof",
            loop_spec={"profile": "P3", "profile_source": "auto"},
        )
        with patch.object(tools, "_is_explicit_db_override", return_value=(True, db_path)):
            with patch.object(tools, "_db_path", return_value=db_path):
                raw = scope_tool.hive_scope({"action": "inspect", "scope_id": "sw-prof"}, session_id="owner-prof")
        out = json.loads(raw)
        assert out["ok"] is True, out
        assert out.get("scope_profile") == "P3"
        assert isinstance(out.get("profile"), dict) and out["profile"].get("profile") == "P3"
    finally:
        bus.close_pooled(db_path)


# ── Task 2: Auto-retire waiting seats, last_spawn_error, member_budget, CAS reserve, op=dispatch, wording ──


def test_t2_auto_retire_settled_waiting_seats_only_retires_safe_seats(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "t2_retire.db")
    try:
        _open_root_scope(conn, "sw-ar", owner="owner-ar", max_members=2)
        # Settled waiting coder: terminal step done, no pending wake, no open escalation.
        bus.roster_upsert(conn, "sw-ar", "cs-settled", role_name="lane-a", role_profile="coder", state="waiting")
        sid1 = bus.step_create(conn, "sw-ar", name="lane-a", role_profile="coder")
        conn.execute("UPDATE steps SET status='done', child_session='cs-settled' WHERE scope_id='sw-ar' AND step_id=?", (sid1,))
        conn.commit()
        # Coordinator waiting: MUST NOT be retired.
        bus.roster_upsert(conn, "sw-ar", "cs-coord", role_name="coordinator", role_profile="coordinator", state="waiting")
        # Waiting worker with pending_wake=1: MUST NOT be retired.
        bus.roster_upsert(conn, "sw-ar", "cs-woken", role_name="lane-b", role_profile="coder", state="waiting")
        conn.execute("UPDATE roster SET pending_wake=1 WHERE scope_id='sw-ar' AND child_session='cs-woken'")
        conn.commit()
        sid2 = bus.step_create(conn, "sw-ar", name="lane-b", role_profile="coder")
        conn.execute("UPDATE steps SET status='done', child_session='cs-woken' WHERE scope_id='sw-ar' AND step_id=?", (sid2,))
        conn.commit()
        # Waiting worker with open step: MUST NOT be retired.
        bus.roster_upsert(conn, "sw-ar", "cs-open", role_name="lane-c", role_profile="coder", state="waiting")
        sid3 = bus.step_create(conn, "sw-ar", name="lane-c", role_profile="coder")
        conn.execute("UPDATE steps SET status='waiting', child_session='cs-open' WHERE scope_id='sw-ar' AND step_id=?", (sid3,))
        conn.commit()

        retired = outer_loop._auto_retire_settled_waiting_seats(conn, "sw-ar")
        assert retired == ["cs-settled"]
        assert bus.member_row(conn, "sw-ar", "cs-settled")["state"] == "retired"
        assert bus.member_row(conn, "sw-ar", "cs-coord")["state"] == "waiting"
        assert bus.member_row(conn, "sw-ar", "cs-woken")["state"] == "waiting"
        assert bus.member_row(conn, "sw-ar", "cs-open")["state"] == "waiting"
    finally:
        bus.close_pooled(db_path)


def test_t2_baton_dispatch_retries_after_auto_retire_and_persists_last_spawn_error(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "t2_spawn_err.db")
    try:
        _open_root_scope(conn, "sw-sp", owner="owner-sp", max_members=1)
        bus.roster_upsert(conn, "sw-sp", "cs-done", role_name="step-a", role_profile="coder", state="waiting")
        s1 = bus.step_create(conn, "sw-sp", name="step-a", role_profile="coder")
        conn.execute("UPDATE steps SET status='done', child_session='cs-done' WHERE scope_id='sw-sp' AND step_id=?", (s1,))
        conn.commit()
        s2 = bus.step_create(conn, "sw-sp", name="step-b", role_profile="coder", depends_on=[s1])
        conn.commit()

        calls: list[int] = []

        def _fake_spawn(ctx, c, sid, step_id, **kw):
            calls.append(step_id)
            if len(calls) == 1:
                return {"ok": False, "error": "member budget reached (1/1)", "budget": {"ok": False, "tree_live": 1, "tree_cap": 1}}
            return {"ok": False, "error": "still blocked by host", "budget": {"ok": True}}

        fake_ctx = types.SimpleNamespace(get_config=lambda k, d=None: d)
        with patch.object(outer_loop, "spawn_step", side_effect=_fake_spawn):
            outer_loop.on_step_completed(fake_ctx, conn, "sw-sp", s1)

        assert calls == [s2, s2], f"expected auto-retire + single retry, got {calls}"
        assert bus.member_row(conn, "sw-sp", "cs-done")["state"] == "retired"
        s2_row = bus.step_get(conn, "sw-sp", s2)
        s2_pkt = json.loads(s2_row["work_packet_json"] or "{}")
        assert "still blocked by host" in s2_pkt.get("last_spawn_error", "")
        sc_lp = json.loads(bus.scope_get(conn, "sw-sp")["loop_spec_json"] or "{}")
        assert "still blocked by host" in sc_lp.get("last_spawn_error", "")

        # inspect and dag surface member_budget, last_spawn_error, ready_but_blocked_by
        with patch.object(tools, "_is_explicit_db_override", return_value=(True, db_path)):
            with patch.object(tools, "_db_path", return_value=db_path):
                insp = json.loads(scope_tool.hive_scope({"action": "inspect", "scope_id": "sw-sp"}, session_id="owner-sp"))
                dag = json.loads(tools.hive_task({"action": "dag", "scope_id": "sw-sp"}, session_id="owner-sp"))
        assert insp["ok"] is True and isinstance(insp.get("member_budget"), dict)
        assert "still blocked by host" in insp.get("last_spawn_error", "")
        assert any("still blocked by host" in str(x) for x in (insp.get("ready_but_blocked_by") or {}).get(str(s2), []))
        assert dag["ok"] is True and isinstance(dag.get("member_budget"), dict)
        n2 = next(n for n in dag["nodes"] if n["step_id"] == s2)
        assert "still blocked by host" in n2.get("last_spawn_error", "")
        assert n2.get("ready_but_blocked_by")
    finally:
        bus.close_pooled(db_path)


def test_t2_step_reserve_spawn_cas_and_op_dispatch(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "t2_cas.db")
    try:
        _open_root_scope(conn, "sw-cas", owner="owner-cas")
        sid = bus.step_create(conn, "sw-cas", name="writer", role_profile="coder")

        r1 = bus.step_reserve_spawn_cas(conn, "sw-cas", sid, placeholder_session="spawning:sw-cas:1")
        assert r1["ok"] is True and r1["status"] == "spawning"
        assert r1["child_session"] == "spawning:sw-cas:1"

        r2 = bus.step_reserve_spawn_cas(conn, "sw-cas", sid, placeholder_session="spawning:sw-cas:2")
        assert r2["ok"] is False

        rel = bus.step_release_spawn_cas(conn, "sw-cas", sid, placeholder_session="spawning:sw-cas:1")
        assert rel["ok"] is True and rel["status"] == "pending"
        assert not (bus.step_get(conn, "sw-cas", sid).get("child_session") or "")

        # op='dispatch' clears stale freeze/spawn error and requests dispatch
        conn.execute(
            "UPDATE steps SET status='failed', escalation_json=?, work_packet_json=? WHERE scope_id='sw-cas' AND step_id=?",
            (json.dumps({"state": "open", "frozen": True, "reason": "stuck"}), json.dumps({"last_spawn_error": "boom"}), sid),
        )
        conn.commit()
        dres = bus.step_control(conn, "sw-cas", sid, "dispatch", actor="owner-cas")
        assert dres["ok"] is True and dres["status"] == "pending" and dres["dispatch_requested"] is True
        st_after = bus.step_get(conn, "sw-cas", sid)
        assert not json.loads(st_after["work_packet_json"] or "{}").get("last_spawn_error")
        assert not json.loads(st_after["escalation_json"] or "{}").get("frozen")

        # Cannot dispatch a done step
        conn.execute("UPDATE steps SET status='done' WHERE scope_id='sw-cas' AND step_id=?", (sid,))
        conn.commit()
        d_bad = bus.step_control(conn, "sw-cas", sid, "dispatch", actor="owner-cas")
        assert d_bad["ok"] is False
    finally:
        bus.close_pooled(db_path)


def test_t2_wake_steer_coordinator_wording_is_crisp_and_domain_neutral():
    src = (ROOT / "_runner" / "wake_steer.py").read_text(encoding="utf-8")
    assert "keep the swarm moving" not in src
    assert "acceptance criteria" in src
    assert "failure/blocker evidence" in src


# ── Task 3: reset_attempts freeze clear & live stopped_steps ──


def test_t3_reset_attempts_clears_frozen_and_resolves_need_decision(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "t3_ra.db")
    try:
        _open_root_scope(conn, "sw-ra", owner="owner-ra")
        sid = bus.step_create(conn, "sw-ra", name="builder", role_profile="coder")
        mref = bus.post_msg(
            conn, "sw-ra", sender_session="cs-b", sender_name="builder",
            kind="need_decision", body="Frozen after retries", audience="coordinator",
        )
        mid = int(mref[0] if isinstance(mref, tuple) else mref)
        conn.execute(
            "UPDATE steps SET status='waiting', attempt=3, escalation_json=?, work_packet_json=? WHERE scope_id='sw-ra' AND step_id=?",
            (
                json.dumps({"state": "open", "frozen": True, "freeze_reason": "max_attempts", "msg_id": mid}),
                json.dumps({"frozen": True, "freeze_reason": "max_attempts"}),
                sid,
            ),
        )
        conn.commit()

        res = bus.step_control(conn, "sw-ra", sid, "reset_attempts", actor="owner-ra")
        assert res["ok"] is True and res["attempt"] == 0
        st = bus.step_get(conn, "sw-ra", sid)
        esc = json.loads(st["escalation_json"] or "{}")
        pkt = json.loads(st["work_packet_json"] or "{}")
        assert not esc.get("frozen")
        assert not esc.get("freeze_reason")
        assert esc.get("state") == "resolved"
        assert not pkt.get("frozen")
        msg_row = conn.execute("SELECT resolved_ts, resolved_by FROM messages WHERE id=?", (mid,)).fetchone()
        assert msg_row["resolved_ts"] is not None
        assert "reset_attempts" in str(msg_row["resolved_by"] or "")
    finally:
        bus.close_pooled(db_path)


def test_t3_compute_scope_stop_summary_derives_stopped_steps_live(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "t3_stop.db")
    try:
        _open_root_scope(conn, "sw-st", owner="owner-st")
        sid = bus.step_create(conn, "sw-st", name="worker-1", role_profile="coder")
        # Stale watchdog_state_json claims paused_stalled with stale stopped_steps, but step is pending.
        bus.scope_watchdog_state_set(
            conn,
            "sw-st",
            {
                "muted": False,
                "pause_state": {
                    "state": "paused_stalled",
                    "reason_code": "stale",
                    "summary": "old stall",
                    "stopped_steps": [{"step_id": sid, "name": "worker-1", "status": "failed"}],
                },
            },
        )
        s_live = bus.compute_scope_stop_summary(conn, "sw-st")
        assert s_live["stopped_steps"] == []
        assert s_live["kind"] == "running"

        # Now freeze step in waiting state; both compute_scope_stop_summary and _compute_scope_pause_summary surface it live.
        conn.execute(
            "UPDATE steps SET status='waiting', escalation_json=? WHERE scope_id='sw-st' AND step_id=?",
            (json.dumps({"state": "open", "frozen": True, "reason": "attempt limit hit"}), sid),
        )
        conn.commit()
        s_frozen = bus.compute_scope_stop_summary(conn, "sw-st")
        assert len(s_frozen["stopped_steps"]) == 1
        assert s_frozen["stopped_steps"][0]["status"] == "frozen"
        assert "attempt limit hit" in s_frozen["stopped_steps"][0]["reason"]

        ps = scope_tool._compute_scope_pause_summary(conn, "sw-st", bus.scope_get(conn, "sw-st"))
        assert len(ps["stopped_steps"]) == 1
        assert ps["stopped_steps"][0]["status"] == "frozen"
        assert "attempt limit hit" in ps["stopped_steps"][0]["reason"]
    finally:
        bus.close_pooled(db_path)


# ── Task 4: Baton verifier reuse, domain-neutral objective, _baton_verified_close ──


def test_t4_baton_reuses_any_can_judge_seat_and_uses_domain_neutral_objective(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "t4_judge.db")
    try:
        sc = _open_root_scope(conn, "sw-j", owner="owner-j", tier="B", goal="Draft policy memo")
        b1 = bus.step_create(conn, "sw-j", name="draft-a", role_profile="documenter")
        b2 = bus.step_create(conn, "sw-j", name="draft-b", role_profile="documenter")
        conn.execute("UPDATE steps SET status='done', child_session='cs-a', attempt=1 WHERE scope_id='sw-j' AND step_id=?", (b1,))
        conn.execute("UPDATE steps SET status='done', child_session='cs-b', attempt=1 WHERE scope_id='sw-j' AND step_id=?", (b2,))
        # Non-'verifier' judge role ('critic') should be reused!
        bus.roster_upsert(conn, "sw-j", "cs-critic", role_name="memo-critic", role_profile="critic", state="waiting")
        conn.commit()

        steps = outer_loop._steps_in_scope(conn, "sw-j")
        builders = outer_loop._baton_builders(steps)
        with patch.object(outer_loop, "spawn_step", return_value={"ok": True, "launched": True}):
            res = outer_loop._baton_dispatch_verifier(None, conn, sc, "sw-j", steps, builders)
        assert res is not None and res["ok"] is True
        v_step = bus.step_get(conn, "sw-j", res["verifier_step_id"])
        assert v_step["lane_key"] == "memo-critic"
        vpkt = json.loads(v_step["work_packet_json"] or "{}")
        obj = str(vpkt.get("objective") or "")
        assert "adversarial probes" not in obj.lower()
        assert f"#{b1}" in obj and f"#{b2}" in obj
    finally:
        bus.close_pooled(db_path)


def test_t4_baton_verified_close_mints_real_ticket_full_range_and_paths(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "t4_close.db")
    space_dir = tmp_path / "space-out"
    space_dir.mkdir()
    try:
        sc = _open_root_scope(
            conn,
            "sw-bc",
            owner="owner-bc",
            tier="B",
            loop_spec={"project_root": str(space_dir), "space_path": str(space_dir)},
            goal="Produce executive brief",
        )
        b1 = bus.step_create(conn, "sw-bc", name="sec-1", role_profile="documenter")
        b2 = bus.step_create(conn, "sw-bc", name="sec-2", role_profile="documenter")
        v1 = bus.step_create(conn, "sw-bc", name="memo-critic", role_profile="critic")
        conn.execute(
            "UPDATE steps SET status='done', child_session='cs-1', work_packet_json=? WHERE scope_id='sw-bc' AND step_id=?",
            (json.dumps({"allowed_paths": ["brief/part1.md"]}), b1),
        )
        conn.execute(
            "UPDATE steps SET status='done', child_session='cs-2', work_packet_json=? WHERE scope_id='sw-bc' AND step_id=?",
            (json.dumps({"allowed_paths": ["brief/part2.md"]}), b2),
        )
        conn.execute(
            "UPDATE steps SET status='done', child_session='cs-v', work_packet_json=? WHERE scope_id='sw-bc' AND step_id=?",
            (json.dumps({"verify_of_step": b1, "verify_all_builders": [b1, b2]}), v1),
        )
        conn.commit()

        captured: dict = {}

        def _fake_notify(*args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            return {"ok": True, "woke": True}

        with patch.object(outer_loop, "_baton_integrate_scope_worktrees", return_value={"ok": True, "changed_files": ["brief/part1.md", "brief/part2.md"]}):
            with patch.object(outer_loop, "notify_owner_or_wake", side_effect=_fake_notify):
                with patch.object(outer_loop, "_sync_wait_active", return_value=False):
                    res = outer_loop._baton_verified_close(
                        None,
                        conn,
                        sc,
                        verified_step_id=b1,
                        verdict_text="All sections accurate and complete.",
                        verdict_art={"step_id": v1},
                    )
        assert res is not None and res["closed"] is True
        assert int(res.get("msg_id") or 0) > 0
        kw = captured["kwargs"]
        assert int(kw.get("ticket") or 0) == int(res["msg_id"]) > 0
        msg_text = str(captured["args"][4])
        assert f"msg_id={res['msg_id']}" in msg_text
        assert f"#{b1}" in msg_text and f"#{b2}" in msg_text
        assert f"#{v1}" in msg_text
        assert str(space_dir) in msg_text
        assert "brief/part1.md" in msg_text and "brief/part2.md" in msg_text
        receipt = res["completion_receipt"]
        assert receipt["space_path"] == str(space_dir)
        assert receipt["project_root"] == str(space_dir)
        assert "brief/part1.md" in receipt["deliverables"]
        assert "brief/part2.md" in receipt["deliverables"]
    finally:
        bus.close_pooled(db_path)


def test_t4_baton_verified_close_does_not_swallow_post_msg_failure(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "t4_failmsg.db")
    try:
        sc = _open_root_scope(conn, "sw-fm", owner="owner-fm", tier="B", loop_spec={"project_root": str(tmp_path)})
        b1 = bus.step_create(conn, "sw-fm", name="work", role_profile="coder")
        conn.execute("UPDATE steps SET status='done', child_session='cs-w' WHERE scope_id='sw-fm' AND step_id=?", (b1,))
        conn.commit()
        with patch.object(outer_loop, "_baton_integrate_scope_worktrees", return_value={"ok": True}):
            with patch.object(bus, "post_msg", side_effect=RuntimeError("db write boom")):
                with patch.object(outer_loop, "_sync_wait_active", return_value=False):
                    with pytest.raises(RuntimeError, match="db write boom"):
                        outer_loop._baton_verified_close(None, conn, sc, verified_step_id=b1, verdict_text="ok")
    finally:
        bus.close_pooled(db_path)


# ── Task 5: Shared awk helper & read-only non-judge script_dispatch block ──


@pytest.mark.parametrize(
    "cmd",
    [
        "awk '{if ($1 >= 5) print}' data.txt",
        "awk '{if ($1 <= 5) print}' data.txt",
        "awk '{if ($1 != 5) print}' data.txt",
        "awk '/->/ {print}' notes.md",
        "awk '{print \"a > b => c\"}' notes.md",
        "awk '$0 ~ /x>=y/ {print $2}' notes.md",
    ],
)
def test_t5_awk_readonly_comparisons_and_arrows_not_flagged(cmd: str):
    assert shell_lex._is_mutating_terminal_text(cmd) is False
    assert primary_gates._is_measurement_shell(cmd) is True


@pytest.mark.parametrize(
    "cmd",
    [
        "awk '{print $1 > \"out.txt\"}' data.txt",
        "awk '{print $1 >> \"out.txt\"}' data.txt",
        "awk 'BEGIN{system(\"touch pwn\")}' data.txt",
        "awk '{getline line; print line}' data.txt",
        "awk '{print $1 |& \"cat\"}' data.txt",
        "awk '{if ($1 >= 5) print $1 > \"out.txt\"}' data.txt",
    ],
)
def test_t5_awk_real_mutations_still_flagged(cmd: str):
    assert shell_lex._is_mutating_terminal_text(cmd) is True
    assert primary_gates._is_measurement_shell(cmd) is False


def test_t5_awk_helper_is_shared_between_shell_lex_and_primary_gates():
    assert callable(shell_lex._awk_program_has_mutation)
    assert primary_gates._awk_program_has_mutation is shell_lex._awk_program_has_mutation


def test_t5_readonly_non_judge_roles_blocked_from_script_dispatch_but_judges_allowed(tmp_path: Path):
    db_path, conn = _make_conn(tmp_path, "t5_sd.db")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "run.py").write_text("print('hi')\n", encoding="utf-8")
    try:
        _open_root_scope(conn, "sw-sd", owner="owner-sd", loop_spec={"project_root": str(repo)})
        roles = [
            ("cs-briefer", "briefer", "briefer", True),
            ("cs-researcher", "researcher", "researcher", True),
            ("cs-analyst", "analyst", "analyst", True),
            ("cs-kaizen", "kaizen", "kaizen", True),
            ("cs-verifier", "verifier", "verifier", False),
        ]
        for cs, nm, rp, _should_block in roles:
            bus.roster_upsert(conn, "sw-sd", cs, role_name=nm, role_profile=rp, state="active")
            pre_tool._rs._session_coords_set(cs, "sw-sd", "sw-sd")
        conn.commit()
        with patch.object(pre_tool._rs, "_open_hook_conn", side_effect=lambda *a, **kw: (conn, False)):
            with patch.object(pre_tool._rs, "_close_conn", lambda *a, **kw: None):
                for cs, nm, rp, should_block in roles:
                    for cmd in ("pytest -q", f"python {repo / 'run.py'}"):
                        res = pre_tool._on_pre_tool_call(
                            tool_name="terminal",
                            args={"command": cmd, "cwd": str(repo)},
                            session_id=cs,
                            tool_call_id=f"tc-{rp}-{cmd[:4]}",
                        )
                        if should_block:
                            assert res is not None, f"expected {rp} to be blocked on {cmd!r}"
                            assert "script" in str(res.get("error") or res).lower() or "read-only" in str(res.get("error") or res).lower()
                        else:
                            assert res is None, f"expected judge {rp} to be allowed on {cmd!r}, got {res}"
    finally:
        for cs in ("cs-briefer", "cs-researcher", "cs-analyst", "cs-kaizen", "cs-verifier"):
            pre_tool._rs._session_coords_pop(cs)
        bus.close_pooled(db_path)
