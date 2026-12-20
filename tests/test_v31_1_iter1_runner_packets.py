"""Iteration 1D Lane 3 regression tests (`_runner/*` and `_runner/packets/*`)."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import _runner.packets as packets  # noqa: E402
from _runner import (  # noqa: E402
    cancel_steer,
    hermes_bridge,
    outer_loop,
    parallel_verify,
    proc_tree,
    sync_baton,
    work_packet,
    worktrees_git,
)
from _runner.packets import coordinator, judge, primary, radix  # noqa: E402


# ── 1. Byte-identical slim Stratum 0 across ALL seats + Windows hints ─────────


def test_stratum0_byte_identical_across_all_seats_and_slim():
    assert len(radix.BASE_SYSTEM_BLOCK) <= 8400
    assert "forward slashes" in radix.BASE_SYSTEM_BLOCK
    assert "background=true" in radix.BASE_SYSTEM_BLOCK
    assert "scratch_dir" in radix.BASE_SYSTEM_BLOCK

    coord_kw = hermes_bridge._build_child_kwargs(
        goal="coordinate",
        context="Coordinate Wave 1.",
        toolsets=["swarm-leaf", "swarm-collab", "swarm-manage"],
        model=None,
        parent_agent=None,
        role="coordinator",
    )
    coder_kw = hermes_bridge._build_child_kwargs(
        goal="code",
        context="Implement core module.",
        toolsets=["swarm-leaf", "file", "terminal"],
        model=None,
        parent_agent=None,
        role="coder",
    )
    judge_kw = hermes_bridge._build_child_kwargs(
        goal="verify",
        context="Verify core module.",
        toolsets=["swarm-leaf", "file"],
        model=None,
        parent_agent=None,
        role="verifier",
    )
    s0 = radix.stratum0_block(include_schemas=False)
    for kw in (coord_kw, coder_kw, judge_kw):
        assert kw["context"].startswith(s0)
        assert "Canonical hive_* tool schemas" not in kw["context"]


# ── 2. Packet prompt alignments (judge, coordinator, primary, capsule) ────────


def test_judge_guidance_respects_allow_scratch_write_and_blocked():
    allowed = judge.guidance(
        {"can_write": False, "allow_scratch_write": True, "scratch_dir": "/tmp/sc-judge"}
    )
    assert "/tmp/sc-judge" in allowed
    assert "strictly read-only" in allowed
    assert "'blocked'" in allowed

    denied = judge.guidance(
        {"can_write": False, "allow_scratch_write": False, "scratch_dir": "/tmp/sc-judge"}
    )
    assert "do NOT edit files" in denied
    assert "/tmp/sc-judge" not in denied


def test_coordinator_and_primary_guidance_prevent_batch_traps():
    coord_txt = coordinator.guidance({})
    assert "depends_on" in coord_txt
    assert "2.5 KB" in coord_txt

    prim_txt = primary.guidance({})
    assert "never batch hive_scope(action='status')" in prim_txt


def test_compile_active_seat_capsule_honors_include_goal_trimming():
    long_goal = "G" * 200
    long_obj = "O" * 500
    capsule = packets.compile_active_seat_capsule(
        lane="core",
        role="coder",
        scope_id="sw-test",
        goal=long_goal,
        objective=long_obj,
        allowed_paths=["a.py", "b.py", "c.py"],
        max_tokens=120,
    )
    # Goal must be dropped or capped strictly under tight budget (previously ignored include_goal flag).
    assert len(capsule) <= 120 * 4 + 80, f"capsule exceeded budget: {len(capsule)}"
    assert "G" * 180 not in capsule, "full untrimmed goal leaked into tight-budget capsule"


# ── 3. Greenfield subfolder does not climb into parent git repo ───────────────


def test_is_git_work_tree_rejects_greenfield_subfolder_in_parent_repo(tmp_path):
    parent = tmp_path / "parent-repo"
    parent.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=parent, check=True)
    sub = parent / "ricochet-core"
    sub.mkdir()
    assert work_packet._is_git_work_tree(str(parent)) is True
    assert work_packet._is_git_work_tree(str(sub)) is False


def test_seat_has_vision_tool_conditional():
    prof_no = SimpleNamespace(allowed_toolsets=("file", "terminal"))
    prof_yes = SimpleNamespace(allowed_toolsets=("file", "vision"))
    assert work_packet._seat_has_vision_tool(prof_no, {}) is False
    assert work_packet._seat_has_vision_tool(prof_yes, {}) is True
    assert work_packet._seat_has_vision_tool(prof_no, {"has_vision": True}) is True


# ── 4. Cancel / stop hygiene (no double-release, no closed lie, terminal guard)


def test_detach_stuck_runner_does_not_release_unheld_leaf_sem():
    key = ("sw-stuck", "child-stuck")
    blocker = threading.Event()

    def _hold():
        blocker.wait(timeout=5.0)

    t = threading.Thread(target=_hold, daemon=True)
    t.start()
    try:
        rec = {
            "scope_id": key[0],
            "child_session": key[1],
            "thread_ident": t.ident,
            "thread_name": t.name,
            "run_token": 1,
            "cancel_event": threading.Event(),
            "cancel_requested_ts": time.monotonic() - 20.0,
            "leaf_sem_held": False,
        }
        with cancel_steer._RUNNERS_LOCK:
            cancel_steer._ACTIVE_RUNNERS[key] = rec
        with (
            patch.object(cancel_steer._LEAF_CONCURRENCY_SEM, "release") as mock_rel,
            patch.object(cancel_steer, "_release_abandoned_roster", return_value=True),
        ):
            out = cancel_steer.detach_stuck_runner_threads(key[0], stuck_s=1.0, release_slot=True)
        assert out["count"] == 1
        assert out["detached"][0]["slot_released"] is False
        mock_rel.assert_not_called()
    finally:
        blocker.set()
        t.join(timeout=2.0)
        with cancel_steer._RUNNERS_LOCK:
            cancel_steer._ACTIVE_RUNNERS.pop(key, None)
            cancel_steer._ABANDONED_THREADS.pop(key, None)


def test_sync_baton_does_not_report_cancelled_scope_as_closed():
    fake_scope = {"scope_id": "sw-can", "state": "cancelled", "closed_ts": None, "loop_spec_json": "{}"}
    with (
        patch.object(sync_baton, "_scope_get", return_value=fake_scope),
        patch.object(sync_baton, "outer_step_active", return_value=False),
        patch.object(sync_baton, "_stopped_payload", return_value={"ok": False, "status": "stopped"}) as mock_stop,
        patch.object(sync_baton, "_closed_payload") as mock_closed,
    ):
        res = sync_baton._evaluate(None, None, "sw-can", None, {}, 0, allow_drive=False)
    assert res["status"] == "stopped"
    mock_stop.assert_called_once()
    mock_closed.assert_not_called()


def test_outer_loop_exits_early_on_cancelled_scope():
    fake_scope = {"scope_id": "sw-can2", "state": "cancelled", "closed_ts": None}
    with patch.object(outer_loop._bus, "scope_get", return_value=fake_scope):
        res = outer_loop._on_step_completed_impl(None, None, "sw-can2", 1)
    assert res == {"ok": True, "action": "noop", "reason": "scope_cancelled"}


# ── 5. Windows quoting, OpenProcess, and readonly rmtree ──────────────────────


def test_parallel_verify_quote_exe_platform_safe():
    sample = r"C:\Program Files\Python\python.exe" if os.name == "nt" else "/usr/bin/python3"
    quoted = parallel_verify._quote_exe(sample)
    if os.name == "nt":
        assert quoted.startswith('"') and quoted.endswith('"')
        assert "'" not in quoted
    else:
        assert "python3" in quoted


def test_parallel_verify_spec_test_author_brief_is_scratch_write_only():
    brief = parallel_verify._spec_test_author_brief(
        scope={"goal": "Verify app"},
        steps=[],
        spec_sources=[],
        scratch_dir="/tmp/sc",
        probe_path="/tmp/sc/obligation_probe.py",
    )
    assert "Scratch-write-only" in brief
    assert "Read-only @spec_test_author" not in brief


def test_worktrees_git_rmtree_clears_readonly_bits(tmp_path):
    target = tmp_path / "wt-ro"
    target.mkdir()
    ro_file = target / "locked.txt"
    ro_file.write_text("hi", encoding="utf-8")
    os.chmod(ro_file, stat.S_IREAD)
    worktrees_git._rmtree_clear_readonly(str(target))
    assert not target.exists()


def test_shared_contract_pinned_once_and_never_clips_stratum2(tmp_path):
    import bus

    db = tmp_path / "swarm.db"
    conn = bus.connect(db, pooled=False)
    try:
        proj = tmp_path / "proj"
        proj.mkdir()
        (proj / "app.py").write_text("print('ok')\n", encoding="utf-8")
        sid = "sw-contract-once"
        bus.scope_open(
            conn,
            root_swarm_id=sid,
            scope_id=sid,
            owner_session="primary-1",
            tier="B",
            vision_anchor={"goal": "Build app"},
            loop_spec={"project_root": str(proj), "topology": "parallel"},
        )
        big_contract = "# Shared API Contract\n" + ("CLAUSE_LINE_UNIQUE_XYZ\n" * 900)
        assert len(big_contract) > 18_000
        (proj / "CONTRACT.md").write_text(big_contract, encoding="utf-8")
        step_id = bus.step_create(
            conn,
            sid,
            name="core",
            role_profile="coder",
            lane_key="core",
            work_packet={
                "objective": "TAIL_SENTINEL_KEEP_INTACT: implement app.py per contract.",
                "allowed_paths": ["app.py"],
                "project_root": str(proj),
            },
        )
        pkt_txt = work_packet.compile_work_packet(conn, sid, step_id)
        assert pkt_txt.count("## Shared Contract (Stratum 1") == 1
        assert "[CONTRACT truncated]" in pkt_txt
        assert "TAIL_SENTINEL_KEEP_INTACT" in pkt_txt
        # Live child launch bridge always strips duplicate JSON schemas for every seat.
        kw = hermes_bridge._build_child_kwargs(
            goal="build",
            context=pkt_txt,
            toolsets=["swarm-leaf", "file"],
            model=None,
            parent_agent=None,
            role="coder",
        )
        assert "Canonical hive_* tool schemas" not in kw["context"]
        assert kw["context"].count("## Shared Contract (Stratum 1") == 1
    finally:
        conn.close()
