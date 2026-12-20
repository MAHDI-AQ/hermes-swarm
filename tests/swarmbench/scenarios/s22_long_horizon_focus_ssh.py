"""Row 22 — Long-horizon focus and SSH freedom: 60 unblocked ssh commands, focus pulse, spin pivot, checklist gate, handover."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from _kit import load

from ..harness import bus, git, write_text
from .base import Case, Scenario, as_json

brain = load("_brain.__init__")
layout = load("_brain.layout")
ledger = load("_brain.ledger")
lease_desk = load("_brain.lease_desk")
recitation = load("_brain.recitation")
spin_detector = load("_brain.spin_detector")
shift_ritual = load("_brain.shift_ritual")

NUMBER = 22
TITLE = "Long-horizon focus and SSH freedom: 60 ssh commands unblocked, focus pulses, spin pivot, checklist lock and handover"
ROW = "Wave 28.5 long-horizon focus and SSH freedom: 60 ssh commands unblocked + focus pulse + spin prompt + checklist lock + handover"
KIND = "git"
PROFILE = "P5"

SSH_FAIL_EVERY = 10
DEAD_ONE = "Do not use legacy port 22 for the devbox"
DEAD_TWO = "Do not regenerate the JWT signing secret per request"
DEAD_THREE = "Do not store refresh tokens in localStorage"


def _worker_step(room) -> dict:
    return next((s for s in room.step_rows() if str(s.get("name")) == "coder-1"), {})


def _run(room, case: Case) -> None:
    write_text(room.project, "src/auth.py", "def rotate():\n    return 'v1'\n")
    write_text(room.project, "tests/test_auth.py", "def test_base():\n    assert True\n")
    git(room.project, "add", "-A")
    git(room.project, "commit", "-q", "-m", "base")

    payload = room.launch("Rotate refresh tokens safely", paths=["src/auth.py"], profile="P5")
    case.profile = str((payload.get("profile") or {}).get("profile") or "P5")

    spawned = room.spawn("coder-1", role="coder", paths=["src/auth.py"], brief="rotate refresh tokens safely")
    case.check("worker_spawn_ok", bool(spawned.get("ok")), as_json(spawned)[:300])
    worker = room.lane("coder-1", role="coder", paths=["src/auth.py"])
    step = _worker_step(room)
    packet = json.loads(str(step.get("work_packet_json") or "{}"))
    lease_dir = str(packet.get("brain_lease_dir") or "")
    case.check(
        "worker_brain_lease_provisioned",
        bool(lease_dir) and Path(lease_dir).is_dir() and (Path(lease_dir) / "COMPASS.md").is_file(),
        lease_dir,
    )

    # The worker's own desk files: a ruled-out dead end in NOTES.md and a half-done CHECKLIST.json.
    write_text(Path(lease_dir), "NOTES.md", f"# Worker Notes\n\n## Ruled-Out Dead Ends\n- {DEAD_ONE}\n")
    lease_desk.write_checklist(
        lease_dir,
        [
            {"item": "Implement rotation endpoint", "done": False, "proof": ""},
            {"item": "Add regression test", "done": True, "proof": "pytest tests/auth -q"},
        ],
    )

    # ── 60 consecutive distinct ssh devbox commands: 0 blocks, 0 rabbit-hole warnings ──
    history = [{"role": "user", "content": "work the auth rotation"}]
    history_before = copy.deepcopy(history)
    injected_before = len(room.ctx.injected)
    contexts: list[tuple[int, str, tuple[str, ...]]] = []
    results: list[tuple[str, dict]] = []
    blocked: list[tuple[int, dict]] = []
    for i in range(60):
        pre = room.ctx.hooks["pre_llm_call"](
            session_id=worker,
            platform="subagent",
            user_message="continue",
            conversation_history=history,
        )
        if isinstance(pre, dict) and pre.get("context"):
            contexts.append((i, str(pre["context"]), tuple(sorted(pre.keys()))))
        failed = (i % SSH_FAIL_EVERY) == (SSH_FAIL_EVERY - 1)
        cmd = f"ssh devbox 'uptime --probe {i}'"
        if failed:
            def _op(_args, probe=i):
                return {"ok": False, "exit_code": 1, "error": "ssh: connection reset by peer"}
        else:
            def _op(_args, probe=i):
                return {"ok": True, "exit_code": 0, "output": f"up {probe} minutes"}
        res = room.act("coder-1", "terminal", {"command": cmd}, op=_op)
        results.append((cmd, res))
        if res.get("blocked") or (room.turns and room.turns[-1].decision == "block"):
            blocked.append((i, res))
    tail = room.ctx.hooks["pre_llm_call"](session_id=worker, platform="subagent", user_message="continue")
    if isinstance(tail, dict) and tail.get("context"):
        contexts.append((60, str(tail["context"]), tuple(sorted(tail.keys()))))

    pulses = [text for _i, text, _keys in contexts if "[COMPASS & FOCUS PULSE]" in text]
    joined = "\n".join(text for _i, text, _keys in contexts)
    terminal_turns = [t for t in room.turns if t.tool == "terminal"]
    failures = sum(1 for _cmd, res in results if res.get("exit_code") == 1)
    case.extras["ssh_free"] = {
        "turns": len(terminal_turns),
        "failures": failures,
        "blocks": len(blocked),
        "pulses": len(pulses),
    }
    case.check(
        "sixty_distinct_ssh_commands_ran",
        len(results) == 60
        and len(terminal_turns) == 60
        and failures == 6
        and all("blocked" not in res for _cmd, res in results),
        as_json({"results": len(results), "terminal_turns": len(terminal_turns), "failures": failures})[:300],
    )
    case.check(
        "ssh_commands_had_zero_blocks",
        not blocked and room.counters()["gate_blocks"] == 0,
        as_json({"blocked": blocked[:2], **room.counters()})[:300],
    )
    case.check(
        "no_rabbit_hole_or_spin_warning_on_distinct_ssh",
        "rabbit" not in joined.lower()
        and "SPIN DETECTED" not in joined
        and "ORCHESTRATOR FOCUS REMINDER" not in joined,
        joined[:400] if ("rabbit" in joined.lower() or "SPIN DETECTED" in joined) else f"pulses={len(pulses)}",
    )

    last_pulse = pulses[-1] if pulses else ""
    case.extras["focus_pulse"] = {"count": len(pulses), "sample": last_pulse[:600]}
    case.check(
        "compass_focus_pulse_recites_objective_and_checklist",
        len(pulses) >= 12
        and "[COMPASS & FOCUS PULSE] Worker" in last_pulse
        and "rotate refresh tokens safely" in last_pulse
        and "Checklist: 1/2 done" in last_pulse
        and "Implement rotation endpoint" in last_pulse,
        f"pulses={len(pulses)} sample={last_pulse[:300]}",
    )
    case.check(
        "compass_focus_pulse_recites_ruled_out_dead_ends",
        "Ruled-Out Dead Ends" in last_pulse and "legacy port 22" in last_pulse,
        last_pulse[:300],
    )
    case.check(
        "focus_pulse_is_compact_and_kv_cache_safe",
        bool(last_pulse)
        and recitation.estimate_tokens(last_pulse) <= 160
        and len(last_pulse) < 2000
        and all(keys == ("context",) for _i, _text, keys in contexts)
        and history == history_before
        and len(room.ctx.injected) == injected_before,
        as_json(
            {
                "tokens": recitation.estimate_tokens(last_pulse),
                "keys": sorted({k for _i, _t, keys in contexts for k in keys}),
                "history_unchanged": history == history_before,
                "injected": len(room.ctx.injected) - injected_before,
            }
        )[:300],
    )

    # ── 4-repeat identical-error spin detector: prompt, block next identical, pivot ──
    spin_cmd = "pytest tests/auth -q"
    spin_result = {"exit_code": 1, "error": "E   AssertionError: refresh token did not rotate"}
    for i in range(4):
        room.ctx.hooks["post_tool_call"](
            tool_name="terminal",
            args={"command": spin_cmd},
            result=dict(spin_result),
            session_id=worker,
            tool_call_id=f"tc-spin-{i}",
            status="error",
        )
    spin_ctx = room.ctx.hooks["pre_llm_call"](session_id=worker, platform="subagent")
    spin_text = str((spin_ctx or {}).get("context") or "")
    case.extras["spin"] = {"prompt": spin_text[:500]}
    case.check(
        "four_identical_failures_trigger_spin_pivot_prompt",
        "SPIN DETECTED" in spin_text
        and "PIVOT" in spin_text
        and "NOTES.md" in spin_text
        and "Ruled-Out Dead Ends" in spin_text
        and "hive_post" in spin_text
        and "blocker" in spin_text,
        spin_text[:400],
    )
    spin_block = room.ctx.hooks["pre_tool_call"](
        tool_name="terminal",
        args={"command": spin_cmd},
        session_id=worker,
        tool_call_id="",
    )
    case.check(
        "next_identical_call_is_blocked_with_pivot_guidance",
        isinstance(spin_block, dict)
        and spin_block.get("action") == "block"
        and "pivot" in str(spin_block.get("message") or "").lower()
        and "NOTES.md" in str(spin_block.get("message") or ""),
        as_json(spin_block)[:300],
    )
    other = room.ctx.hooks["pre_tool_call"](
        tool_name="terminal",
        args={"command": "ssh devbox 'docker ps'"},
        session_id=worker,
        tool_call_id="",
    )
    case.check(
        "distinct_command_is_not_blocked_by_spin",
        other is None or other.get("action") != "block",
        as_json(other)[:200],
    )
    write_text(
        Path(lease_dir),
        "NOTES.md",
        f"# Worker Notes\n\n## Ruled-Out Dead Ends\n- {DEAD_ONE}\n- {DEAD_THREE}\n",
    )
    room.ctx.hooks["post_tool_call"](
        tool_name="write_file",
        args={"path": str(Path(lease_dir) / "NOTES.md"), "content": "- dead end logged"},
        result={"ok": True, "output": ""},
        session_id=worker,
        tool_call_id="tc-notes-progress",
        status="ok",
    )
    cleared = room.ctx.hooks["pre_tool_call"](
        tool_name="terminal",
        args={"command": spin_cmd},
        session_id=worker,
        tool_call_id="",
    )
    case.check(
        "notes_dead_end_progress_clears_spin_lock",
        cleared is None or cleared.get("action") != "block",
        as_json(cleared)[:200],
    )

    # ── CHECKLIST.json early-victory gate ──
    premature = room.submit("coder-1", summary="Implemented everything, done.")
    case.check(
        "premature_done_is_rejected_by_checklist_gate",
        premature.get("ok") is False and str(premature.get("error_code") or "") == "checklist_incomplete",
        as_json(premature)[:350],
    )
    case.check(
        "checklist_rejection_names_item_and_fix_example",
        "Implement rotation endpoint" in str(premature.get("error") or "")
        and "Implement rotation endpoint" in list(premature.get("unfinished") or [])
        and "Implement rotation endpoint" in str(premature.get("fix_example") or "")
        and "CHECKLIST.json" in str(premature.get("reminder") or ""),
        as_json(premature)[:450],
    )
    case.check(
        "premature_submit_leaves_worker_step_active",
        str(_worker_step(room).get("status") or "") == "active",
        str(_worker_step(room).get("status") or ""),
    )

    # ── HANDOVER.md + ledger.json multi-session continuity ──
    brain_dir = room.project / ".swarm" / "brain"
    write_text(
        brain_dir,
        "NORTH_STAR.md",
        "# North Star\n\n## Vision\nShip a trustworthy auth core\n\n"
        "## Current Milestone Horizon\n- Token rotation v2\n",
    )
    ledger.upsert_ledger_items(
        room.project,
        [
            {
                "id": "M-285-1",
                "domain": "auth",
                "requirement": "Refresh tokens rotate on use",
                "acceptance_check": "pytest tests/auth -q",
            },
            {
                "id": "M-285-2",
                "domain": "auth",
                "requirement": "Revoked refresh token is rejected",
                "acceptance_check": "pytest tests/auth -q",
            },
        ],
    )
    ledger.flip_ledger_item(
        room.project,
        "M-285-1",
        verified_by="verifier-1",
        evidence_ref="pytest tests/auth -q",
    )
    first = shift_ritual.write_handover_entry(
        project_root=room.project,
        event="pause",
        scope_id=room.scope_id,
        summary="Paused after landing rotation scaffolding",
        completed=["M-285-1 implemented"],
        state="local repo clean; no remote SSH lease",
        dead_ends=[DEAD_TWO, DEAD_THREE],
        next_priority="Wire refresh rotation tests and reject revoked tokens",
    )
    second = shift_ritual.write_handover_entry(
        project_root=room.project,
        event="post_compaction",
        scope_id=room.scope_id,
        summary="Compacted while wiring revocation tests",
        state="mid-edit",
        dead_ends=[],
        next_priority="Finish revocation test",
    )
    handover_path = brain_dir / "HANDOVER.md"
    handover_text = handover_path.read_text(encoding="utf-8") if handover_path.is_file() else ""
    summary = ledger.ledger_summary(room.project)
    items = ledger.read_ledger(room.project)
    case.check(
        "handover_and_ledger_files_persisted",
        bool(first.get("ok"))
        and bool(second.get("ok"))
        and (brain_dir / "ledger.json").is_file()
        and "Paused after landing rotation scaffolding" in handover_text
        and DEAD_TWO in handover_text
        and DEAD_THREE in handover_text,
        as_json({"handover": str(handover_path), "entries": len(handover_text.split("## Handover")) - 1})[:300],
    )
    case.check(
        "ledger_json_keeps_verified_and_pending_items",
        len(items) == 2
        and int(summary.get("passes") or 0) == 1
        and "M-285-1" in list(summary.get("passed_ids") or [])
        and "M-285-2" in list(summary.get("pending_ids") or [])
        and any(it.get("passes") and it.get("verified_by") == "verifier-1" for it in items),
        as_json(summary)[:300],
    )

    ctx_c = room.ctx.hooks["pre_llm_call"](
        session_id="bench-session-C",
        platform="gateway",
        user_message="continue the task",
        cwd=str(room.project),
    )
    text_c = str((ctx_c or {}).get("context") or "")
    case.extras["shift_start"] = text_c[:700]
    case.check(
        "new_session_receives_shift_start_orientation",
        "[SHIFT-START ORIENTATION" in text_c
        and "Token rotation v2" in text_c
        and "M-285-2" in text_c
        and "Revoked refresh token is rejected" in text_c
        and "Compacted while wiring revocation tests" in text_c,
        text_c[:450],
    )
    case.check(
        "shift_start_preserves_dead_ends_across_sessions",
        DEAD_TWO in text_c and DEAD_THREE in text_c,
        text_c[:450],
    )
    again_c = room.ctx.hooks["pre_llm_call"](
        session_id="bench-session-C",
        platform="gateway",
        user_message="continue again",
        cwd=str(room.project),
    )
    text_c_again = str((again_c or {}).get("context") or "")
    ctx_d = room.ctx.hooks["pre_llm_call"](
        session_id="bench-session-D",
        platform="gateway",
        user_message="resume work",
        cwd=str(room.project),
    )
    text_d = str((ctx_d or {}).get("context") or "")
    case.check(
        "shift_start_packet_is_once_per_session",
        "[SHIFT-START ORIENTATION" not in text_c_again
        and "[SHIFT-START ORIENTATION" in text_d
        and DEAD_TWO in text_d,
        as_json({"again_has_packet": "[SHIFT-START ORIENTATION" in text_c_again, "d_has_packet": "[SHIFT-START ORIENTATION" in text_d})[:200],
    )

    # ── release the gate once every checklist item is done with proof, then close clean ──
    lease_desk.write_checklist(
        lease_dir,
        [
            {"item": "Implement rotation endpoint", "done": True, "proof": "pytest tests/auth -q"},
            {"item": "Add regression test", "done": True, "proof": "pytest tests/auth -q"},
        ],
    )
    room.write("coder-1", "src/auth.py", "def rotate():\n    return 'rotated'\n")
    done = room.submit(
        "coder-1",
        summary="Implemented rotation endpoint and tests; checklist complete",
        files=["src/auth.py"],
    )
    case.check("checklist_complete_releases_early_victory_gate", bool(done.get("ok")), as_json(done)[:350])

    room.lane("coder-2", role="coder", paths=["src/session.py"])
    room.write("coder-2", "src/session.py", "def session():\n    return 'current'\n")
    sibling = room.submit("coder-2", summary="session helper returns current", files=["src/session.py"])
    case.check("sibling_lane_submit_ok", bool(sibling.get("ok")), as_json(sibling)[:300])

    verdict = room.lane("verifier-1", role="verifier")
    case.check("verifier_lane_present", bool(verdict), str(verdict))
    passed = room.act(
        "verifier-1",
        "hive_submit",
        {
            "outcome": "done",
            "verdict": "PASS",
            "target": "coder-1",
            "summary": "rotation endpoint verified; checklist, dead ends and handover respected",
            "evidence": ["src/auth.py", "tests/test_auth.py"],
        },
    )
    case.check(
        "independent_verdict_recorded",
        bool(passed.get("ok")) and str(passed.get("verdict") or "") == "PASS",
        as_json(passed)[:300],
    )
    counters = room.counters()
    case.extras["counters"] = counters
    case.check("no_gate_blocks_in_room_turns", counters["gate_blocks"] == 0, as_json(counters))
    # The scenario deliberately submits one premature done to prove the checklist gate; the
    # wasted-retry ratio is asserted directly instead of being gated on the injected refusal.
    case.skipped_metrics = ("wasted_retry",)
    case.note(
        "wasted-retry metric is exempt on this row by design: one premature hive_submit is injected "
        "to prove the CHECKLIST.json early-victory lock, and the 60 ssh calls had 0 blocks"
    )


def run(room, case: Case) -> None:
    recitation.reset_state()
    spin_detector.reset_session()
    shift_ritual.reset_state()
    try:
        _run(room, case)
    finally:
        recitation.reset_state()
        spin_detector.reset_session()
        shift_ritual.reset_state()


SCENARIO = Scenario(number=NUMBER, title=TITLE, row=ROW, kind=KIND, run=run, profile=PROFILE)
