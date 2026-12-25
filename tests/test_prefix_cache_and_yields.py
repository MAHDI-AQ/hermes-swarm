"""Track M3: Byte-identical static prefix, user-tail AddContext, reasoning safety, and <=600-token yields."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from hermes_sdk import ToolError
from hermes_sdk.hooks import turn
from hermes_sdk.testing import FakeServices, TestHost

from hermes_swarm import plugin, swarm_prefix


def test_static_prefix_is_byte_identical_and_detects_drift() -> None:
    tools_a = [
        {"name": "swarm_submit", "parameters": {"b": 2, "a": 1}},
        {"name": "swarm_plan", "parameters": {"z": 9, "y": 8}},
    ]
    tools_b = [
        {"name": "swarm_plan", "parameters": {"y": 8, "z": 9}},
        {"name": "swarm_submit", "parameters": {"a": 1, "b": 2}},
    ]
    prefix_1 = swarm_prefix.assemble_static_prefix(swarm_prefix.STATIC_SWARM_SYSTEM_SECTION, tools_a)
    prefix_2 = swarm_prefix.assemble_static_prefix(swarm_prefix.STATIC_SWARM_SYSTEM_SECTION, tools_b)
    assert prefix_1.combined_bytes == prefix_2.combined_bytes
    assert prefix_1.sha256 == prefix_2.sha256
    assert swarm_prefix.verify_prefix_invariance(prefix_1.sha256, prefix_2)[0] is True

    drifted = swarm_prefix.assemble_static_prefix(
        swarm_prefix.STATIC_SWARM_SYSTEM_SECTION + " timestamp=123", tools_a
    )
    ok, msg = swarm_prefix.verify_prefix_invariance(prefix_1.sha256, drifted)
    assert ok is False
    assert "drift" in msg


def test_turn_before_start_injects_only_at_user_tail_and_stays_silent_when_idle(tmp_path: Path) -> None:
    services = FakeServices(session_id="sess-prefix", cwd=tmp_path)
    with TestHost(plugin, services=services) as host:
        # Normal non-swarm chat: hook returns None (zero injection, zero cache disturbance).
        idle_results = host.fire_hook(
            turn.before_start,
            {
                "session_id": "sess-prefix",
                "user_message": "Hello world",
                "conversation_history": [],
                "is_first_turn": True,
            },
        )
        assert idle_results == [None]

        # Plan a swarm run -> turn.before_start injects compact AddContext at user tail.
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Refactor parser",
                "workspace_root": str(tmp_path),
                "packets": [{"worker_id": "w1", "role": "coder", "goal": "Update lexer"}],
            },
        )
        assert isinstance(plan, dict) and plan["ok"] is True

        active_results = host.fire_hook(
            turn.before_start,
            {
                "session_id": "sess-prefix",
                "user_message": "Proceed",
                "conversation_history": [],
                "is_first_turn": False,
            },
        )
        assert len(active_results) == 1
        assert isinstance(active_results[0], dict)
        assert "context" in active_results[0]
        assert plan["run_id"] in active_results[0]["context"]
        # Static system prompt section remained untouched byte-for-byte.
        assert plan["run_id"] not in swarm_prefix.STATIC_SWARM_SYSTEM_SECTION

        # Unrelated session B receives zero cross-session bleed.
        other_session = host.fire_hook(
            turn.before_start,
            {
                "session_id": "sess-unrelated-blank",
                "user_message": "Just a quick question",
                "conversation_history": [],
                "is_first_turn": True,
            },
        )
        assert other_session == [None]


def test_reasoning_content_and_think_tags_never_mutated() -> None:
    before = [
        {"role": "assistant", "content": "<think>internal chain</think>Done.", "reasoning_content": "step 1 -> 2"}
    ]
    after_ok = [
        {"role": "assistant", "content": "<think>internal chain</think>Done.", "reasoning_content": "step 1 -> 2"},
        {"role": "user", "content": "Next turn\n[Swarm Runtime State]"},
    ]
    after_mutated_rc = [
        {"role": "assistant", "content": "<think>internal chain</think>Done.", "reasoning_content": "altered"}
    ]
    after_mutated_think = [
        {"role": "assistant", "content": "Done.", "reasoning_content": "step 1 -> 2"}
    ]
    assert swarm_prefix.assert_reasoning_untouched(before, after_ok) is True
    assert swarm_prefix.assert_reasoning_untouched(before, after_mutated_rc) is False
    assert swarm_prefix.assert_reasoning_untouched(before, after_mutated_think) is False


def test_work_packet_result_validation_and_compaction_spill(tmp_path: Path) -> None:
    # Reject invalid status and path traversal in artifact_report_path.
    with pytest.raises(ValueError):
        swarm_prefix.validate_work_packet_result({"status": "bogus", "summary": "x"})
    with pytest.raises(ValueError):
        swarm_prefix.validate_work_packet_result(
            {"status": "completed", "summary": "ok", "artifact_report_path": "../escape.md"}
        )

    services = FakeServices(
        session_id="sess-yield",
        cwd=tmp_path,
        settings={"max_stored_runs": 3},
    )
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Large report test",
                "workspace_root": str(tmp_path),
                "packets": [{"worker_id": "w1", "role": "analyst", "goal": "Analyze logs"}],
            },
        )
        assert isinstance(plan, dict)
        rid = plan["run_id"]

        huge_summary = "Detailed finding sentence. " * 220
        huge_report = "Log line detail " * 900
        res = host.call_tool(
            "swarm_submit",
            {
                "run_id": rid,
                "worker_id": "w1",
                "status": "completed",
                "summary": huge_summary,
                "changed_files": [f"src/mod_{i}.py" for i in range(25)],
                "produced_artifacts": [f"reports/r_{i}.json" for i in range(12)],
                "verification": {"passed": True, "commands": ["pytest -q"], "notes": "All checks passed." * 40},
                "risks_or_blockers": ["Minor deprecation notice."],
                "detailed_report": huge_report,
            },
        )
        assert isinstance(res, dict) and res["ok"] is True
        assert res["parent_yield_tokens"] <= swarm_prefix.TARGET_PARENT_YIELD_MAX_TOKENS
        assert res["tokens_saved"] > 1000
        rel_report = res["result"]["artifact_report_path"]
        assert rel_report == f".swarm/artifacts/{rid}/w1.md"
        spilled_file = tmp_path / rel_report
        assert spilled_file.is_file()
        spilled_text = spilled_file.read_text(encoding="utf-8")
        assert "Log line detail" in spilled_text


def test_bounded_artifact_gc_respects_max_stored_runs_and_active_keep(tmp_path: Path) -> None:
    artifacts_root = tmp_path / ".swarm" / "artifacts"
    for idx in range(6):
        run_dir = artifacts_root / f"run-{idx}"
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "w1.md").write_text(f"report {idx}", encoding="utf-8")
        ts = time.time() - (600 - idx * 60)
        os.utime(run_dir, (ts, ts))

    removed = swarm_prefix.gc_stored_run_artifacts(
        tmp_path, max_stored_runs=3, keep_run_ids=("run-0",)
    )
    # run-0 is protected even though it is oldest; 3 oldest removable dirs (run-1, run-2, run-3) are GC'd.
    assert "run-0" not in removed
    assert len(removed) == 3
    remaining = sorted(p.name for p in artifacts_root.iterdir() if p.is_dir())
    assert len(remaining) == 3
    assert "run-0" in remaining


def test_compact_and_spill_yield_enforces_hard_token_cap_on_long_paths_and_strings(
    tmp_path: Path,
) -> None:
    # 5 very long paths + single 3000-char path + huge commands/risks must NEVER exceed 600 tokens.
    long_paths = [f"src/{'deep_nested_dir/' * 20}module_{i}.py" for i in range(5)]
    single_huge_path = "a/" * 1500 + "file.py"
    raw = swarm_prefix.validate_work_packet_result(
        {
            "status": "completed",
            "summary": "Summary with details " * 50,
            "changed_files": [single_huge_path, *long_paths],
            "produced_artifacts": [f"artifacts/{'seg/' * 80}out_{i}.json" for i in range(4)],
            "verification": {
                "passed": True,
                "commands": ["pytest " + ("--arg=value " * 150)],
                "notes": "Verified everything " * 80,
            },
            "risks_or_blockers": ["Risk explanation " * 120 for _ in range(3)],
        }
    )
    compact, tokens_saved = swarm_prefix.compact_and_spill_yield(
        raw,
        workspace_root=tmp_path,
        run_id="run-hardcap",
        worker_id="w1",
        max_parent_tokens=swarm_prefix.TARGET_PARENT_YIELD_MAX_TOKENS,
    )
    assert compact.serialized_tokens() <= swarm_prefix.TARGET_PARENT_YIELD_MAX_TOKENS
    assert compact.artifact_report_path == ".swarm/artifacts/run-hardcap/w1.md"
    assert tokens_saved > 0
    spilled = (tmp_path / compact.artifact_report_path).read_text(encoding="utf-8")
    assert single_huge_path in spilled


def test_verify_prefix_invariance_wired_on_dispatch(tmp_path: Path) -> None:
    from hermes_swarm import swarm_store

    services = FakeServices(session_id="sess-inv", cwd=tmp_path)
    with TestHost(plugin, services=services) as host:
        plan = host.call_tool(
            "swarm_plan",
            {
                "goal": "Check prefix invariance",
                "workspace_root": str(tmp_path),
                "packets": [
                    {"worker_id": "w1", "goal": "Wave 1"},
                    {"worker_id": "w2", "goal": "Wave 2"},
                ],
            },
        )
        rid = plan["run_id"]
        disp1 = host.call_tool(
            "swarm_dispatch",
            {"run_id": rid, "packet_ids": ["w1"], "provision_workspaces": False},
        )
        assert disp1["prefix_invariant"] is True
        assert host.call_tool("swarm_status", {"run_id": rid})["telemetry"]["prefix_invariant"] is True

        # Simulate prefix baseline drift in SQLite and verify next dispatch detects it.
        store = swarm_store.get_store(services.to_services())
        conn = store._connect()
        try:
            conn.execute("UPDATE runs SET prefix_sha256=? WHERE run_id=?", ("deadbeef" * 8, rid))
        finally:
            conn.close()

        disp2 = host.call_tool(
            "swarm_dispatch",
            {"run_id": rid, "packet_ids": ["w2"], "provision_workspaces": False},
        )
        assert disp2["prefix_invariant"] is False
        assert "drift" in disp2["prefix_check"]
        assert host.call_tool("swarm_status", {"run_id": rid})["telemetry"]["prefix_invariant"] is False
