"""Vertical Slice 1: Multi-Wave Step DAG, campaign ledger, deterministic binding, spin/recitation, and write fence."""

from __future__ import annotations

from pathlib import Path

from hermes_sdk import ToolError
from hermes_sdk.hooks import subagent, tool, turn
from hermes_sdk.testing import FakeServices, TestHost

from hermes_swarm import plugin, swarm_dag, swarm_prefix, swarm_store


def _make_git_or_dir(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir(parents=True, exist_ok=True)
    (tmp_path / "src" / "core.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "src" / "other.py").write_text("OTHER = 2\n", encoding="utf-8")
    return tmp_path


def test_dag_validation_cycles_missing_deps_and_patterns(tmp_path: Path) -> None:
    root = _make_git_or_dir(tmp_path)
    services = FakeServices(session_id="sess-dag-err", cwd=root)
    with TestHost(plugin, services=services) as host:
        cyc = host.call_tool(
            "swarm_plan",
            {
                "goal": "Cycle test",
                "workspace_root": str(root),
                "packets": [
                    {"worker_id": "a", "goal": "A", "depends_on": ["b"]},
                    {"worker_id": "b", "goal": "B", "depends_on": ["a"]},
                ],
            },
        )
        assert isinstance(cyc, ToolError)
        assert cyc.details["code"] == "invalid_dag"

        missing = host.call_tool(
            "swarm_plan",
            {
                "goal": "Missing dep test",
                "workspace_root": str(root),
                "packets": [{"worker_id": "a", "goal": "A", "depends_on": ["ghost"]}],
            },
        )
        assert isinstance(missing, ToolError)
        assert missing.details["code"] == "invalid_dag"

        pipe = swarm_dag.expand_pattern(
            [
                {"worker_id": "s1", "goal": "Step 1"},
                {"worker_id": "s2", "goal": "Step 2"},
                {"worker_id": "s3", "goal": "Step 3"},
            ],
            pattern="pipeline",
        )
        assert pipe[0]["depends_on"] == []
        assert pipe[1]["depends_on"] == ["s1"]
        assert pipe[2]["depends_on"] == ["s2"]

        gc = swarm_dag.expand_pattern(
            [{"worker_id": "b1", "goal": "Build feature", "owned_paths": ["src/core.py"]}],
            pattern="generator_critic",
        )
        assert len(gc) == 2
        assert gc[1]["worker_id"] == "verify-b1"
        assert gc[1]["role"] == "verifier"
        assert gc[1]["packet_kind"] == "verifier"
        assert gc[1]["depends_on"] == ["b1"]
        assert gc[1]["owned_paths"] == []
        assert gc[1]["read_only_paths"] == ["src/core.py"]


def test_sequential_same_file_allowed_concurrent_blocked_and_ready_frontier(tmp_path: Path) -> None:
    root = _make_git_or_dir(tmp_path)
    services = FakeServices(session_id="sess-dag-wave", cwd=root)
    with TestHost(plugin, services=services) as host:
        # Concurrent peers editing the same file must still report a conflict.
        conc = host.call_tool(
            "swarm_plan",
            {
                "goal": "Concurrent overlap",
                "workspace_root": str(root),
                "packets": [
                    {"worker_id": "p1", "goal": "Edit core", "owned_paths": ["src/core.py"]},
                    {"worker_id": "p2", "goal": "Also edit core", "owned_paths": ["src/core.py"]},
                ],
            },
        )
        assert isinstance(conc, dict)
        assert conc["scope_healthy"] is False
        assert len(conc["conflicts"]) == 1

        # Sequential 3-wave DAG editing the same file across waves is LEGAL.
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Three-wave DAG",
                "workspace_root": str(root),
                "packets": [
                    {"worker_id": "w0", "goal": "Define schema", "owned_paths": ["src/core.py"]},
                    {
                        "worker_id": "w1",
                        "goal": "Implement core",
                        "owned_paths": ["src/core.py"],
                        "depends_on": ["w0"],
                    },
                    {
                        "worker_id": "w2",
                        "goal": "Polish core",
                        "owned_paths": ["src/core.py"],
                        "depends_on": ["w1"],
                    },
                ],
            },
        )
        assert isinstance(plan, dict) and plan["ok"] is True
        assert plan["scope_healthy"] is True
        assert plan["conflicts"] == []
        assert plan["waves"] == 3
        rid = plan["run_id"]

        # Wave 0 dispatches ONLY w0.
        d0 = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": False})
        assert isinstance(d0, dict)
        assert len(d0["dispatched_packet_ids"]) == 1
        assert d0["dispatched_packet_ids"][0].endswith("-p1")
        assert f"[pkt:{d0['dispatched_packet_ids'][0]}]" in d0["delegate_task_payload"]["tasks"][0]["goal"]

        # Attempting another frontier dispatch while w0 is still running reports dag_blocked.
        blocked = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": False})
        assert isinstance(blocked, ToolError)
        assert blocked.details["code"] == "dag_blocked"

        # Submit w0 -> unlocks w1 and forwards upstream digest.
        sub0 = host.call_tool(
            "swarm_submit",
            {
                "run_id": rid,
                "worker_id": "w0",
                "status": "completed",
                "summary": "Frozen schema v2 ready",
                "changed_files": ["src/core.py"],
                "verification": {"passed": True, "commands": ["pytest"]},
            },
        )
        assert isinstance(sub0, dict) and sub0["ok"] is True

        d1 = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": False})
        assert isinstance(d1, dict)
        assert d1["dispatched_packet_ids"] == [f"{rid}-p2"]
        task_ctx = d1["delegate_task_payload"]["tasks"][0]["context"]
        assert "Upstream Dependencies:" in task_ctx
        assert "Frozen schema v2 ready" in task_ctx


def test_campaign_lineage_inherits_unfinished_requirements_and_dead_ends(tmp_path: Path) -> None:
    root = _make_git_or_dir(tmp_path)
    services = FakeServices(session_id="sess-ledger", cwd=root)
    with TestHost(plugin, services=services) as host:
        p1 = host.call_tool(
            "swarm_plan",
            {
                "goal": "Round 1",
                "workspace_root": str(root),
                "requirements": ["Add parser", "Add CLI flag"],
                "packets": [{"worker_id": "w1", "goal": "Try approach A", "owned_paths": ["src/core.py"]}],
            },
        )
        assert isinstance(p1, dict)
        rid1 = p1["run_id"]
        store = swarm_store.get_store(services)
        store.update_requirements(rid1, fulfilled=["R1"], worker_id="w1")

        # Blocked submit records dead_end and projects read-only HANDOVER.md.
        sub = host.call_tool(
            "swarm_submit",
            {
                "run_id": rid1,
                "worker_id": "w1",
                "status": "blocked",
                "summary": "Approach A hit lock issue",
                "risks_or_blockers": ["File lock denied"],
            },
        )
        assert isinstance(sub, dict) and sub["ok"] is True
        handover = root / ".swarm" / "artifacts" / rid1 / "HANDOVER.md"
        assert handover.is_file()
        ho_text = handover.read_text(encoding="utf-8")
        assert "Add CLI flag" in ho_text
        assert "File lock denied" in ho_text

        # Round 2 linked via parent_run_id inherits ONLY unfinished R2 + dead_end.
        p2 = host.call_tool(
            "swarm_plan",
            {
                "goal": "Round 2",
                "workspace_root": str(root),
                "parent_run_id": rid1,
                "requirements": ["Add tests"],
                "packets": [{"worker_id": "w2", "goal": "Try approach B"}],
            },
        )
        assert isinstance(p2, dict)
        ledger2 = store.get_run_ledger(p2["run_id"])
        assert ledger2["parent_run_id"] == rid1
        req_texts = [r["text"] for r in ledger2["requirements"]]
        assert "Add parser" not in req_texts
        assert "Add CLI flag" in req_texts
        assert "Add tests" in req_texts
        assert len(ledger2["dead_ends"]) == 1
        assert "File lock denied" in ledger2["dead_ends"][0]["reason"]


def test_deterministic_binding_spin_detector_recitation_and_prefix_invariance(tmp_path: Path) -> None:
    root = _make_git_or_dir(tmp_path)
    services = FakeServices(session_id="sess-spin", cwd=root)
    with TestHost(plugin, services=services) as host:
        # Two workers with IDENTICAL goals must bind deterministically via [pkt:<id>].
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Parallel identical goals",
                "workspace_root": str(root),
                "packets": [
                    {"worker_id": "w1", "goal": "Implement module", "owned_paths": ["src/core.py"]},
                    {"worker_id": "w2", "goal": "Implement module", "owned_paths": ["src/other.py"]},
                ],
            },
        )
        assert isinstance(plan, dict)
        rid = plan["run_id"]
        baseline_sha = plan["prefix_sha256"]
        disp = host.call_tool("swarm_dispatch", {"run_id": rid, "provision_workspaces": False})
        assert isinstance(disp, dict)
        pid_w1, pid_w2 = disp["dispatched_packet_ids"]

        # Bind child-2 to w2 FIRST (reverse order) via [pkt:<pid_w2>] tag.
        host.fire_hook(
            subagent.started,
            {
                "parent_session_id": "sess-spin",
                "child_session_id": "child-2",
                "child_subagent_id": "sa-2",
                "child_role": "worker",
                "child_goal": f"[pkt:{pid_w2}] Implement module",
            },
        )
        host.fire_hook(
            subagent.started,
            {
                "parent_session_id": "sess-spin",
                "child_session_id": "child-1",
                "child_subagent_id": "sa-1",
                "child_role": "worker",
                "child_goal": f"[pkt:{pid_w1}] Implement module",
            },
        )
        store = swarm_store.get_store(services)
        assert store.get_child_session("child-2")["packet_id"] == pid_w2
        assert store.get_child_session("child-2")["worker_id"] == "w2"
        assert store.get_child_session("child-1")["packet_id"] == pid_w1
        assert store.get_child_session("child-1")["worker_id"] == "w1"

        # 5 DISTINCT failing calls must NOT trigger spin nudge or block.
        for idx in range(5):
            host.fire_hook(
                tool.finished,
                {
                    "session_id": "child-1",
                    "tool_name": "terminal",
                    "args": {"command": f"pytest tests/test_mod_{idx}.py"},
                    "result": {"returncode": 1, "stderr": f"AssertionError unique failure {idx}"},
                },
            )
        c1 = store.get_child_session("child-1")
        assert c1["repeat_fp_count"] == 1
        assert c1["distinct_steps"] == 5

        # Goal Recitation fires every 4 distinct steps at user tail.
        for _ in range(3):
            host.fire_hook(
                tool.finished,
                {
                    "session_id": "child-1",
                    "tool_name": "read_file",
                    "args": {"path": "src/core.py"},
                    "result": {"ok": True},
                },
            )
        c1_step8 = store.get_child_session("child-1")
        assert c1_step8["distinct_steps"] == 8
        rec = host.fire_hook(
            turn.before_start,
            {
                "session_id": "child-1",
                "user_message": "Continue",
                "conversation_history": [{"role": "assistant", "content": "<think>plan</think>", "reasoning_content": "plan"}],
                "is_first_turn": False,
            },
        )
        assert len(rec) == 1 and isinstance(rec[0], dict)
        assert "Swarm Goal Recitation" in rec[0]["context"]

        # 3 identical failures -> user-tail spin nudge.
        for pid_i in range(3):
            host.fire_hook(
                tool.finished,
                {
                    "session_id": "child-2",
                    "tool_name": "terminal",
                    "args": {"command": "pytest tests/test_broken.py"},
                    "result": {"returncode": 1, "stderr": f"pid {1000 + pid_i} at 0xDEAD{pid_i}: boom"},
                },
            )
        nudge = host.fire_hook(
            turn.before_start,
            {
                "session_id": "child-2",
                "user_message": "Retry",
                "conversation_history": [],
                "is_first_turn": False,
            },
        )
        assert len(nudge) == 1 and isinstance(nudge[0], dict)
        assert "Swarm Spin Guard" in nudge[0]["context"]

        # 5 identical failures -> ToolBlock on non-submit calls, swarm_submit stays allowed.
        for pid_i in range(3, 5):
            host.fire_hook(
                tool.finished,
                {
                    "session_id": "child-2",
                    "tool_name": "terminal",
                    "args": {"command": "pytest tests/test_broken.py"},
                    "result": {"returncode": 1, "stderr": f"pid {1000 + pid_i} at 0xDEAD{pid_i}: boom"},
                },
            )
        blocked_res = host.fire_hook(
            tool.before_call,
            {"session_id": "child-2", "tool_name": "terminal", "args": {"command": "ls"}},
        )
        assert any(isinstance(item, dict) and item.get("action") == "block" for item in blocked_res)
        submit_res = host.fire_hook(
            tool.before_call,
            {"session_id": "child-2", "tool_name": "swarm_submit", "args": {}},
        )
        assert all(item is None for item in submit_res)

        # Static prefix SHA-256 stayed 100% invariant and reasoning untouched.
        rechecked = swarm_prefix.assemble_static_prefix(
            swarm_prefix.STATIC_SWARM_SYSTEM_SECTION,
            [{"name": t.name, "schema": t.schema} for t in plugin.tools],
        )
        assert swarm_prefix.verify_prefix_invariance(baseline_sha, rechecked)[0] is True
        msgs = [{"role": "assistant", "content": "<think>ok</think>", "reasoning_content": "ok"}]
        assert swarm_prefix.assert_reasoning_untouched(msgs, msgs) is True


def test_hardened_write_scope_fence_unified_diff_and_terminal_escape(tmp_path: Path) -> None:
    root = _make_git_or_dir(tmp_path)
    wt = root / ".swarm" / "worktrees" / "run-x" / "w1"
    (wt / "src").mkdir(parents=True, exist_ok=True)
    (wt / "src" / "core.py").write_text("VALUE = 1\n", encoding="utf-8")

    services = FakeServices(session_id="sess-fence", cwd=root)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Fence test",
                "workspace_root": str(root),
                "packets": [{"worker_id": "w1", "goal": "Edit core only", "owned_paths": ["src/core.py"]}],
            },
        )
        assert isinstance(plan, dict)
        rid = plan["run_id"]
        pid = plan["packet_ids"][0]
        store = swarm_store.get_store(services)
        store.update_packet(pid, status="running", workspace_path=str(wt))
        store.record_child_started(
            child_session_id="child-fence",
            parent_session_id="sess-fence",
            child_subagent_id="sa-f",
            role="worker",
            run_id=rid,
            worker_id="w1",
            packet_id=pid,
        )

        # Unified diff touching unowned src/other.py must be blocked.
        diff_block = host.fire_hook(
            tool.before_call,
            {
                "session_id": "child-fence",
                "tool_name": "apply_patch",
                "args": {"diff": "--- a/src/other.py\n+++ b/src/other.py\n@@ -1 +1 @@\n-2\n+9\n"},
            },
        )
        assert any(isinstance(item, dict) and item.get("action") == "block" for item in diff_block)

        # Terminal workdir escaping worktree into project root must be blocked.
        wd_block = host.fire_hook(
            tool.before_call,
            {
                "session_id": "child-fence",
                "tool_name": "terminal",
                "args": {"command": "pytest", "workdir": str(root)},
            },
        )
        assert any(isinstance(item, dict) and item.get("action") == "block" for item in wd_block)

        # Forbidden git push must be blocked.
        push_block = host.fire_hook(
            tool.before_call,
            {
                "session_id": "child-fence",
                "tool_name": "terminal",
                "args": {"command": "git push origin main", "workdir": str(wt)},
            },
        )
        assert any(isinstance(item, dict) and item.get("action") == "block" for item in push_block)

        # Relative parent escape ../.. inside isolated worktree must be blocked.
        esc_block = host.fire_hook(
            tool.before_call,
            {
                "session_id": "child-fence",
                "tool_name": "terminal",
                "args": {"command": "type ..\\..\\..\\src\\other.py", "workdir": str(wt)},
            },
        )
        assert any(isinstance(item, dict) and item.get("action") == "block" for item in esc_block)

        # Safe command inside assigned worktree is allowed.
        ok_res = host.fire_hook(
            tool.before_call,
            {
                "session_id": "child-fence",
                "tool_name": "terminal",
                "args": {"command": "pytest -q", "workdir": str(wt)},
            },
        )
        assert all(item is None for item in ok_res)

        # Unified diff deletion targeting unowned file must be blocked.
        del_block = host.fire_hook(
            tool.before_call,
            {
                "session_id": "child-fence",
                "tool_name": "apply_patch",
                "args": {"diff": "--- a/src/other.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-OTHER = 2\n"},
            },
        )
        assert any(isinstance(item, dict) and item.get("action") == "block" for item in del_block)

        # Flagged git push (git -C . push) must also be blocked.
        flagged_push = host.fire_hook(
            tool.before_call,
            {
                "session_id": "child-fence",
                "tool_name": "terminal",
                "args": {"command": "git -C . push origin main", "workdir": str(wt)},
            },
        )
        assert any(isinstance(item, dict) and item.get("action") == "block" for item in flagged_push)


def test_json_string_spin_detector_non_colliding_lineage_and_exit_status_integrity(tmp_path: Path) -> None:
    root = _make_git_or_dir(tmp_path)
    services = FakeServices(session_id="sess-spin-json", cwd=root)
    with TestHost(plugin, services=services) as host:
        p1 = host.call_tool(
            "swarm_plan",
            {
                "goal": "Lineage parent",
                "workspace_root": str(root),
                "requirements": ["Req one", "Req two"],
                "packets": [
                    {"worker_id": "w_blk", "goal": "Blocked task", "owned_paths": ["src/core.py"]},
                    {"worker_id": "w_nosub", "goal": "Forgot submit", "owned_paths": ["src/other.py"]},
                ],
            },
        )
        rid1 = p1["run_id"]
        store = swarm_store.get_store(services)
        store.update_requirements(rid1, fulfilled=["R1"], worker_id="w_blk")
        p2 = host.call_tool(
            "swarm_plan",
            {
                "goal": "Lineage child",
                "workspace_root": str(root),
                "parent_run_id": rid1,
                "requirements": ["Req three"],
                "packets": [{"worker_id": "w_next", "goal": "Next step"}],
            },
        )
        req_ids = [r["id"] for r in store.get_run_ledger(p2["run_id"])["requirements"]]
        assert req_ids == ["R2", "R3"]

        disp = host.call_tool("swarm_dispatch", {"run_id": rid1, "provision_workspaces": False})
        pid_blk, pid_nosub = disp["dispatched_packet_ids"]
        host.fire_hook(
            subagent.started,
            {"parent_session_id": "sess-spin-json", "child_session_id": "c-blk", "child_subagent_id": "s1", "child_role": "worker", "child_goal": f"[pkt:{pid_blk}] Blocked task"},
        )
        host.fire_hook(
            subagent.started,
            {"parent_session_id": "sess-spin-json", "child_session_id": "c-nosub", "child_subagent_id": "s2", "child_role": "worker", "child_goal": f"[pkt:{pid_nosub}] Forgot submit"},
        )
        # JSON-string tool failures must trigger the Spin Detector.
        for _ in range(3):
            host.fire_hook(
                tool.finished,
                {
                    "session_id": "c-blk",
                    "tool_name": "terminal",
                    "args": {"command": "pytest"},
                    "result": '{"exit_code": 1, "stderr": "boom"}',
                },
            )
        assert store.get_child_session("c-blk")["repeat_fp_count"] == 3

        # Worker submits 'blocked' -> subagent.stopped MUST NOT overwrite it to 'completed'.
        host.call_tool("swarm_submit", {"run_id": rid1, "worker_id": "w_blk", "status": "blocked", "summary": "Stuck"})
        host.fire_hook(
            subagent.stopped,
            {"parent_session_id": "sess-spin-json", "child_session_id": "c-blk", "child_role": "worker", "child_status": "completed", "tool_call_history": [], "duration_ms": 1200},
        )
        assert store.get_packet(rid1, "w_blk")["status"] == "blocked"
        # swarm_submit already recorded wall-clock duration_ms (> 0); subagent.stopped preserves it.
        assert store.get_packet(rid1, "w_blk")["duration_ms"] > 0

        # Worker exits cleanly WITHOUT calling swarm_submit -> MUST become 'failed' and backfill duration_ms.
        host.fire_hook(
            subagent.stopped,
            {"parent_session_id": "sess-spin-json", "child_session_id": "c-nosub", "child_role": "worker", "child_status": "completed", "tool_call_history": [], "duration_ms": 800},
        )
        assert store.get_packet(rid1, "w_nosub")["status"] == "failed"
        assert store.get_packet(rid1, "w_nosub")["duration_ms"] == 800
