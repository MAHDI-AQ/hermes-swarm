"""Iteration 7B regression tests for Lane 7B-B (_runner/*.py)."""

from __future__ import annotations

import json
import logging
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from _kit import load

bus = load("bus")
cancel_steer = load("_runner.cancel_steer")
child_turn = load("_runner.child_turn")
outer_loop = load("_runner.outer_loop")
parallel_verify = load("_runner.parallel_verify")
runtime_kv = load("_runner.runtime_kv")
state = load("_runner.state")
topology_gate = load("_runner.topology_gate")
wake_steer = load("_runner.wake_steer")
worktrees_git = load("_runner.worktrees_git")
worktrees_handback = load("_runner.worktrees_handback")


# ── [A-10] Unified state.py defaults (16 children, 0 = unlimited workers) ──


def _fake_ctx(cfg: dict):
    return SimpleNamespace(config=cfg, get_config=lambda key, default=None: cfg.get(key, default))


def test_state_defaults_unified_with_plugin_yaml():
    assert state._max_concurrent_children_cap(None) == 16
    assert state.MAX_ACTIVE_WORKERS == 0
    assert state.MAX_TREE_ACTIVE_WORKERS == 0
    assert state._max_step_attempts_cap(None) == 0
    assert state._max_step_attempts_cap(_fake_ctx({"max_attempts": 5})) == 5
    assert state._max_step_attempts_cap(_fake_ctx({"max_attempts": 0})) == 0


# ── [R-A8] Ephemeral in-RAM AIMD (no persistent global:aimd throttle) ──


def test_aimd_is_ephemeral_and_recovers_after_two_successes(tmp_path):
    db_path = tmp_path / "aimd.db"
    conn = bus.connect(str(db_path))
    try:
        runtime_kv.reset_aimd_state()
        snap = runtime_kv.note_rate_limit_backoff(None, retry_after_s=1.0, conn=conn)
        assert snap["limit"] > 0
        # Must NOT persist global:aimd into SQLite runtime_kv.
        assert runtime_kv._kv_get(conn, "global", "aimd") is None

        # Even if a stale legacy global:aimd row exists in SQLite, hydrate must ignore it.
        runtime_kv._kv_set(
            conn,
            "global",
            "aimd",
            {
                "limit": 2,
                "cooldown_until_wall_ts": time.time() + 60.0,
                "consecutive_429": 5,
                "consecutive_ok": 0,
            },
        )
        runtime_kv.reset_aimd_state()
        hydrated = runtime_kv.hydrate_aimd_state(conn, force=True)
        assert hydrated["limit"] == 0
        assert hydrated["consecutive_429"] == 0
        assert runtime_kv._aimd_cooldown_remaining_s() == 0.0

        # Fast recovery: 2 clean successes clear the in-RAM throttle completely.
        runtime_kv.note_rate_limit_backoff(None, retry_after_s=0.5, conn=conn)
        mid = runtime_kv.note_request_success(None, conn=conn)
        assert mid["limit"] > 0
        cleared = runtime_kv.note_request_success(None, conn=conn)
        assert cleared["limit"] == 0
        assert cleared["cooldown_until"] == 0.0
    finally:
        runtime_kv.reset_aimd_state()
        conn.close()


# ── [0.0s-DRAIN] cancel_scope_runners quiets zero-drain logs ──


def test_cancel_scope_runners_zero_drain_does_not_warn(caplog):
    sid = "sw-iter7-drain"
    cs = "worker-drain-1"
    tok = cancel_steer.register_active_child(sid, cs, None, run_token=7701)
    try:
        with caplog.at_level(logging.DEBUG, logger="hermes_swarm.loop_driver"):
            with patch.object(cancel_steer, "detach_stuck_runner_threads", return_value={"detached": []}):
                with patch.object(cancel_steer, "reap_scope_dev_servers", return_value={}):
                    cancel_steer.cancel_scope_runners(
                        sid,
                        reason="interrupted_during_api_call",
                        drain_s=0.0,
                        kill_tree=False,
                        release_claims=False,
                    )
        zero_warns = [r for r in caplog.records if r.levelno >= logging.WARNING and "after 0.0s drain" in r.getMessage()]
        assert zero_warns == []

        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="hermes_swarm.loop_driver"):
            with patch.object(cancel_steer, "detach_stuck_runner_threads", return_value={"detached": []}):
                with patch.object(cancel_steer, "reap_scope_dev_servers", return_value={}):
                    cancel_steer.cancel_scope_runners(
                        sid,
                        reason="scope_closed",
                        drain_s=0.1,
                        kill_tree=False,
                        release_claims=False,
                    )
        real_warns = [r for r in caplog.records if r.levelno >= logging.WARNING and "still registered" in r.getMessage()]
        assert len(real_warns) == 1
        assert "0.1s drain" in real_warns[0].getMessage()
    finally:
        with cancel_steer._RUNNERS_LOCK:
            rec = cancel_steer._ACTIVE_RUNNERS.get((sid, cs))
            if rec and rec.get("run_token") == tok:
                cancel_steer._ACTIVE_RUNNERS.pop((sid, cs), None)


# ── [FX-DUP] replay_pending_wakes skips terminal steps with no unread msgs ──


def test_replay_pending_wakes_suppresses_stale_done_step_assignment(tmp_path):
    db_path = tmp_path / "wake.db"
    conn = bus.connect(str(db_path))
    try:
        sc = bus.scope_open(conn, owner_session="owner-1", root_swarm_id="root-1", vision_anchor="test fx dup")
        sid = sc["scope_id"]
        cs = "child-fx-1"
        bus.roster_upsert(conn, sid, cs, role_name="fx-dev", role_profile="coder", state="waiting")
        st_id = bus.step_create(conn, sid, name="fx-step", role_profile="coder", work_packet={"objective": "build fx"})
        conn.execute(
            "UPDATE steps SET child_session=?, status='done' WHERE scope_id=? AND step_id=?",
            (cs, sid, st_id),
        )
        conn.execute("UPDATE roster SET pending_wake=1 WHERE scope_id=? AND child_session=?", (sid, cs))
        conn.commit()
        runtime_kv._persist_pending_wake_payload(
            conn,
            sid,
            cs,
            wakeup_text="Original assignment brief for fx-dev",
            kind="exit_race",
            step_id=st_id,
        )

        wakes_called = []
        with patch.object(wake_steer, "wake_teammate", side_effect=lambda *a, **kw: wakes_called.append((a, kw)) or {"ok": True}):
            res = wake_steer.replay_pending_wakes(conn, "root-1")
        assert res == []
        assert wakes_called == []
        row = conn.execute("SELECT pending_wake FROM roster WHERE scope_id=? AND child_session=?", (sid, cs)).fetchone()
        assert int(row["pending_wake"] or 0) == 0
        assert runtime_kv._kv_get(conn, sid, f"pending_wake:{cs}") is None

        # Control: if a real unread @mention arrived after done, replay MUST still wake the member.
        conn.execute("UPDATE roster SET pending_wake=1 WHERE scope_id=? AND child_session=?", (sid, cs))
        conn.commit()
        runtime_kv._persist_pending_wake_payload(
            conn,
            sid,
            cs,
            wakeup_text="Follow-up message",
            kind="exit_race",
            step_id=st_id,
        )
        bus.post_msg(conn, sid, sender_session="owner-1", sender_name="primary", kind="info", body="@fx-dev please tweak color", to_session=cs)
        conn.commit()
        with patch.object(wake_steer, "wake_teammate", side_effect=lambda *a, **kw: wakes_called.append((a, kw)) or {"ok": True}):
            res2 = wake_steer.replay_pending_wakes(conn, "root-1")
        assert len(res2) == 1
        assert len(wakes_called) == 1
    finally:
        conn.close()


# ── [R-A6] Actionable wake-cap and pair-bounce messages ──


def test_breaker_messages_include_unlimited_override_hint():
    ctx_wake = _fake_ctx({"max_wakes_per_member": 2})
    ok, msg = child_turn._record_and_check_breaker(
        "sw-br-1",
        "owner-1",
        "w1",
        {"wake_count": 2},
        {"owner_session": "owner-1"},
        ctx=ctx_wake,
    )
    assert ok is False
    assert "set_limits" in msg and "max_wakes_per_member=0" in msg

    ctx_pair = _fake_ctx({"max_wakes_per_member": 0, "max_pair_bounces": 1})
    with child_turn._PAIR_BOUNCE_LOCK:
        child_turn._PAIR_BOUNCES.clear()
    ok1, _ = child_turn._record_and_check_breaker(
        "sw-br-2", "a", "b", {"wake_count": 0}, {"owner_session": "owner-1"}, ctx=ctx_pair
    )
    ok2, msg2 = child_turn._record_and_check_breaker(
        "sw-br-2", "a", "b", {"wake_count": 0}, {"owner_session": "owner-1"}, ctx=ctx_pair
    )
    assert ok1 is True and ok2 is False
    assert "max_pair_bounces=0" in msg2


# ── [R-A5] topology_gate honors max_tier2_workers=0 (unlimited) ──


def test_topology_gate_unlimited_tier2_workers(tmp_path):
    steps = [
        {"name": f"b{i}", "role_profile": "coder", "paths": [f"mod{i}/"]}
        for i in range(6)
    ]
    adm = topology_gate.admit_topology(
        project_root=tmp_path,
        args={"goal": "build 6 modules"},
        steps=steps,
        prefs={"max_tier2_workers": 0},
    )
    assert adm.tier == "tier_2"
    assert adm.max_workers == 6


# ── [R-B4] parallel_verify configurable timeouts ──


def test_parallel_verify_timeout_resolution():
    ctx = SimpleNamespace(config={"verifier_cmd_timeout_s": 75.0, "verifier_probe_timeout_s": 0})
    sc = {"loop_spec_json": json.dumps({"verifier_probe_timeout_s": 40.0, "verifier_git_timeout_s": -5})}
    assert parallel_verify._resolve_verify_timeout(ctx, sc, "verifier_cmd_timeout_s", 25.0) == 75.0
    assert parallel_verify._resolve_verify_timeout(ctx, sc, "verifier_probe_timeout_s", 20.0) == 20.0
    assert parallel_verify._resolve_verify_timeout(None, sc, "verifier_probe_timeout_s", 20.0) == 40.0
    assert parallel_verify._resolve_verify_timeout(None, sc, "verifier_git_timeout_s", 20.0) == 20.0


# ── [GP7-03/04] worktrees_git defaults to 0 (unlimited / never wipe .ipynb) ──


def test_worktrees_git_zero_unlimited_and_notebook_preserve(tmp_path):
    assert worktrees_git.MAX_SINGLE_FILE_COMMIT_BYTES == 0
    assert worktrees_git.NOTEBOOK_OUTPUT_STRIP_BYTES == 0

    nb_path = tmp_path / "demo.ipynb"
    nb_data = {
        "cells": [
            {
                "cell_type": "code",
                "source": ["print(1)"],
                "outputs": [{"output_type": "stream", "text": ["A" * 500]}],
            }
        ],
        "metadata": {},
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    nb_path.write_text(json.dumps(nb_data), encoding="utf-8")

    # Default max_bytes=0 MUST leave notebook outputs untouched.
    note0 = worktrees_git._strip_oversized_notebook_outputs(str(tmp_path), "demo.ipynb")
    assert note0 == ""
    reloaded0 = json.loads(nb_path.read_text(encoding="utf-8"))
    assert len(reloaded0["cells"][0]["outputs"]) == 1

    # Explicit positive cap still strips when operator opts in.
    note1 = worktrees_git._strip_oversized_notebook_outputs(str(tmp_path), "demo.ipynb", max_bytes=10)
    assert note1 != ""
    reloaded1 = json.loads(nb_path.read_text(encoding="utf-8"))
    assert reloaded1["cells"][0]["outputs"] == []


# ── [GP7-02/07] worktrees_handback never swallows verify_integrate_tree crash ──


def test_integrate_scope_fails_closed_on_verify_crash_and_raises_queue_limit(tmp_path):
    proj = tmp_path / "repo"
    proj.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=proj, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=proj, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=proj, check=True, capture_output=True)
    (proj / "app.txt").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.txt"], cwd=proj, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=proj, check=True, capture_output=True)

    # Create a lane branch with a clean commit.
    subprocess.run(["git", "checkout", "-b", "lane-1"], cwd=proj, check=True, capture_output=True)
    (proj / "app.txt").write_text("lane-1\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-am", "lane 1"], cwd=proj, check=True, capture_output=True)
    lane_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=proj, check=True, capture_output=True, text=True).stdout.strip()
    subprocess.run(["git", "checkout", "main"], cwd=proj, check=True, capture_output=True)

    bus_root = tmp_path / "bus"
    bus_root.mkdir()
    db_path = bus_root / "swarm.db"
    conn = bus.connect(str(db_path))
    try:
        sc = bus.scope_open(conn, owner_session="owner-1", root_swarm_id="root-1", vision_anchor="handback test")
        sid = sc["scope_id"]
        st_id = bus.step_create(conn, sid, name="s1", role_profile="coder", work_packet={"objective": "edit app"})
        conn.execute("UPDATE steps SET status='done' WHERE scope_id=? AND step_id=?", (sid, st_id))
        bus.merge_queue_enqueue(
            conn,
            sid,
            step_id=st_id,
            lane_name="lane-1",
            branch_name="lane-1",
            base_sha=lane_sha,
        )
        conn.commit()

        seen_limits = []
        real_mq_list = bus.merge_queue_list

        def _spy_mq_list(c, sc_id, **kw):
            seen_limits.append(kw.get("limit"))
            return real_mq_list(c, sc_id, **kw)

        with patch.object(worktrees_handback, "verify_integrate_tree", side_effect=RuntimeError("verifier boom")):
            with patch.object(bus, "merge_queue_list", side_effect=_spy_mq_list):
                out = worktrees_handback.integrate_scope_worktrees(
                    conn,
                    sid,
                    project_root=str(proj),
                    bus_root=str(bus_root),
                )
        assert seen_limits and max(int(x or 0) for x in seen_limits) >= 1000
        assert out.get("applied") is False
        assert out.get("integration_failed") is True
        comb = out.get("integration_test") or {}
        assert comb.get("ok") is False
        assert comb.get("reason") == "verify_integrate_tree_error"
    finally:
        conn.close()
        # Clean up any created integrate worktree gracefully.
        subprocess.run(["git", "worktree", "prune"], cwd=proj, capture_output=True)


# ── Actionable _escalate_freeze message ──


def test_escalate_freeze_includes_primary_override_hint(tmp_path):
    db_path = tmp_path / "freeze.db"
    conn = bus.connect(str(db_path))
    try:
        sc = bus.scope_open(conn, owner_session="owner-1", root_swarm_id="root-1", vision_anchor="freeze test")
        sid = sc["scope_id"]
        st_id = bus.step_create(conn, sid, name="coder-1", role_profile="coder", work_packet={"objective": "work"})
        captured = []
        with patch.object(outer_loop, "notify_owner_or_wake", side_effect=lambda *a, **kw: captured.append(a[4] if len(a) > 4 else "")):
            outer_loop._escalate_freeze(None, conn, sc, st_id, 2, 2, "tests failed", {})
        joined = "\n".join(str(x or "") for x in captured)
        assert "step_control" in joined and "max_attempts=0" in joined
    finally:
        conn.close()
