"""Wave 28.5 — Long-Horizon Focus & Anti-Drift Engine verification.

Hermetic tests: throwaway ``HERMES_HOME``/SQLite bus, zero LLM/network calls.

| behaviour | test |
|---|---|
| 60 distinct ssh commands: 0 blocks/0 rabbit-hole warnings + helpful pulses | ``test_sixty_distinct_ssh_commands_zero_blocks_with_focus_pulses`` |
| 4 identical failing commands trigger the spin pivot prompt | ``test_four_identical_failing_commands_trigger_spin_pivot`` |
| CHECKLIST.json prevents premature Worker ``hive_submit(done)`` | ``test_checklist_gate_blocks_premature_done_and_names_item`` |
| Multi-session HANDOVER preserves dead ends + shift-start packet | ``test_multi_session_handover_preserves_dead_ends_and_shift_start`` |
| post_compaction writes deterministic HANDOVER + immediate pulse | ``test_post_compaction_handover_and_immediate_pulse`` |
| anti-hero coordinator nudge after 5 solo shell commands | ``test_orchestrator_anti_hero_nudge_is_advisory`` |
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

import pytest

from _kit import load

bus = load("bus")
tools = load("tools")
init = load("__init__")
rs = load("runtime_state")
brain = load("_brain.__init__")
layout = load("_brain.layout")
ledger = load("_brain.ledger")
lease_desk = load("_brain.lease_desk")
recitation = load("_brain.recitation")
spin_detector = load("_brain.spin_detector")
shift_ritual = load("_brain.shift_ritual")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(tmp_path / "plugin-data"))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    recitation.reset_state()
    spin_detector.reset_session()
    shift_ritual.reset_state()
    for name in (
        "recitation_interval_calls",
        "repeat_error_threshold",
        "log_spill_threshold_chars",
        "handover_max_entries",
    ):
        with contextlib.suppress(Exception):
            recitation.set_setting(name, None)
    with contextlib.suppress(Exception):
        with rs._STREAK_LOCK:
            rs._FAILURE_STREAK.clear()
            rs._CONSEC_ERR.clear()
    with contextlib.suppress(Exception):
        with rs._ROLE_HINT_LOCK:
            rs._ROLE_HINT_QUEUE.clear()
    with contextlib.suppress(Exception):
        rs._TERMINAL_OUTPUTS.clear()
    conn = bus.connect(db)
    yield {"db": db, "conn": conn, "tmp": tmp_path}
    recitation.reset_state()
    spin_detector.reset_session()
    shift_ritual.reset_state()
    tools.set_ctx(None)
    init._PLUGIN_CTX = None
    bus.close_pooled(db)


def _setup_worker(
    env,
    *,
    scope_id: str,
    session_id: str,
    checklist=None,
    dead_ends=None,
    phase: str = "worker",
):
    tmp = env["tmp"]
    conn = env["conn"]
    project = tmp / f"proj-{scope_id}"
    project.mkdir(parents=True, exist_ok=True)
    info = brain.ensure_project_brain(project, primary_session="primary", domain="auth")
    assert info["ok"], info
    bdir = project / ".swarm" / "brain"
    north = bdir / "NORTH_STAR.md"
    north.write_text(
        "# North Star\n\n## Vision\nShip a trustworthy auth core\n\n"
        "## Current Milestone Horizon\n- Token rotation v2\n",
        encoding="utf-8",
    )
    ledger.upsert_ledger_items(
        project,
        [
            {
                "id": "M-285-1",
                "domain": "auth",
                "requirement": "Refresh tokens rotate on use",
                "acceptance_check": "pytest tests/auth -q",
            }
        ],
    )
    mission = brain.ensure_mission(None, scope_id, workstreams=["auth"], focus="Ship token rotation v2")
    assert mission["ok"], mission
    scope = bus.scope_open(
        conn,
        root_swarm_id=scope_id,
        owner_session="primary",
        tier="B",
        vision_anchor="Ship token rotation v2",
        scope_id=scope_id,
        loop_spec={"project_root": str(project), "opt_in": True},
    )
    assert scope["scope_id"] == scope_id
    role_profile = "coordinator" if phase == "coordinator" else "coder"
    bus.roster_upsert(
        conn,
        scope_id,
        session_id,
        role_name=session_id,
        role_profile=role_profile,
        parent_session="primary",
    )
    step_id = bus.step_create(
        conn,
        scope_id,
        name=f"{phase}-lane",
        role_profile=role_profile,
        lane_key=f"{phase}-lane",
        work_packet={
            "objective": "Rotate refresh tokens safely",
            "project_root": str(project),
            "workstream": "auth",
        },
    )
    bus.step_claim_cas(conn, scope_id, session_id, role_name=session_id, lane_key=f"{phase}-lane")
    lease = None
    if phase == "worker":
        dead = list(dead_ends or ["Do not regenerate the JWT signing secret per request"])
        lease = brain.create_lease(
            None,
            scope_id,
            step_id,
            "coder",
            ws_slug="auth",
            objective="Rotate refresh tokens safely",
            allowed_paths=["src/auth/**", "tests/auth/**"],
            reporting_line="@lead (auth)",
            dead_ends=dead,
            checklist=checklist
            if checklist is not None
            else [{"item": "Implement rotation", "done": False, "proof": ""}],
        )
        assert lease["ok"], lease
        step_row = bus.step_get(conn, scope_id, step_id) or {}
        pkt = json.loads(step_row.get("work_packet_json") or "{}")
        pkt.update(
            {
                "brain_lease_dir": lease["lease_dir"],
                "brain_project_dir": str(bdir),
                "brain_workstream_dir": str(brain.workstream_dir(None, scope_id, "auth")),
                "brain_seat_tier": "worker",
                "brain_ruled_out_dead_ends": dead,
            }
        )
        conn.execute(
            "UPDATE steps SET work_packet_json=? WHERE scope_id=? AND step_id=?",
            (json.dumps(pkt), scope_id, step_id),
        )
        conn.commit()
    return {
        "project": project,
        "brain_dir": bdir,
        "mission": brain.mission_root(None, scope_id),
        "lease": lease,
        "lease_dir": lease["lease_dir"] if lease else "",
        "step_id": step_id,
        "scope_id": scope_id,
    }


# ── (a) 60 distinct SSH commands: zero blocks + helpful pulses ───────────────
def test_sixty_distinct_ssh_commands_zero_blocks_with_focus_pulses(env):
    setup = _setup_worker(
        env,
        scope_id="sc285-ssh",
        session_id="w-ssh",
        checklist=[
            {"item": "Verify SSH reachability", "done": False, "proof": ""},
            {"item": "Capture benchmark reading", "done": True, "proof": "run 1"},
        ],
        dead_ends=["Do not use legacy port 22 for the devbox"],
    )
    worker = "w-ssh"
    contexts: list[str] = []
    blocks: list[dict] = []
    for i in range(60):
        pre = init._on_pre_llm_call(session_id=worker, platform="subagent")
        if isinstance(pre, dict) and pre.get("context"):
            contexts.append(str(pre["context"]))
        cmd = f"ssh devbox 'uptime --probe {i}'"
        failed = (i % 10) == 9
        result = (
            {"exit_code": 1, "error": "ssh: connection reset by peer"}
            if failed
            else {"exit_code": 0, "output": f"up {i} minutes"}
        )
        pre_tool = init._on_pre_tool_call(
            tool_name="terminal",
            args={"command": cmd},
            session_id=worker,
            tool_call_id=f"tc-ssh-{i}",
        )
        if isinstance(pre_tool, dict) and pre_tool.get("action") == "block":
            blocks.append(pre_tool)
        init._on_post_tool_call(
            tool_name="terminal",
            args={"command": cmd},
            result=result,
            session_id=worker,
            tool_call_id=f"tc-ssh-{i}",
            status="error" if failed else "ok",
        )
    tail = init._on_pre_llm_call(session_id=worker, platform="subagent")
    if isinstance(tail, dict) and tail.get("context"):
        contexts.append(str(tail["context"]))

    assert blocks == [], f"distinct SSH commands must never be blocked: {blocks[:2]}"
    joined = "\n".join(contexts)
    assert "SPIN DETECTED" not in joined
    assert "ORCHESTRATOR FOCUS REMINDER" not in joined
    assert "rabbit" not in joined.lower()
    pulses = [c for c in contexts if "[COMPASS & FOCUS PULSE]" in c]
    assert len(pulses) == 12, f"expected 12 pulses (60 / interval 5), got {len(pulses)}"
    sample = pulses[-1]
    assert "Rotate refresh tokens safely" in sample or "Objective" in sample
    assert "Checklist" in sample and "1/2 done" in sample
    assert "Ruled-Out Dead Ends" in sample and "legacy port 22" in sample
    assert recitation.estimate_tokens(sample) <= 160
    # Every pulse remains a compact one-block context string (never history mutation).
    assert all(len(p) < 2000 for p in pulses)


# ── (b) 4 identical failing commands trigger the spin pivot prompt ───────────
def test_four_identical_failing_commands_trigger_spin_pivot(env):
    _setup_worker(env, scope_id="sc285-spin", session_id="w-spin")
    worker = "w-spin"
    cmd = "pytest tests/auth -q"
    result = {"exit_code": 1, "error": "E   AssertionError: refresh token did not rotate"}
    for i in range(4):
        init._on_post_tool_call(
            tool_name="terminal",
            args={"command": cmd},
            result=result,
            session_id=worker,
            tool_call_id=f"tc-spin-{i}",
            status="error",
        )
    ctx = init._on_pre_llm_call(session_id=worker, platform="subagent")
    text = str((ctx or {}).get("context") or "")
    assert "SPIN DETECTED" in text and "PIVOT" in text
    assert "NOTES.md" in text and "Ruled-Out Dead Ends" in text
    assert "hive_post" in text and "blocker" in text

    blocked = init._on_pre_tool_call(
        tool_name="terminal",
        args={"command": cmd},
        session_id=worker,
        tool_call_id="tc-spin-next",
    )
    assert isinstance(blocked, dict) and blocked.get("action") == "block"
    assert "pivot" in blocked.get("message", "").lower()
    assert "NOTES.md" in blocked.get("message", "")

    # A different (distinct) command is never blocked by the spun tuple.
    other = init._on_pre_tool_call(
        tool_name="terminal",
        args={"command": "ssh devbox 'docker ps'"},
        session_id=worker,
        tool_call_id="tc-spin-other",
    )
    assert other is None

    # Editing NOTES.md / CHECKLIST.json clears the spin state.
    init._on_post_tool_call(
        tool_name="write_file",
        args={"path": str(Path(env["tmp"]) / "proj-sc285-spin" / "NOTES.md"), "content": "- dead end"},
        result="written",
        session_id=worker,
        tool_call_id="tc-notes-edit",
        status="ok",
    )
    cleared = init._on_pre_tool_call(
        tool_name="terminal",
        args={"command": cmd},
        session_id=worker,
        tool_call_id="tc-spin-after-progress",
    )
    assert cleared is None


def test_repeat_error_threshold_zero_disables_spin_intervention(env):
    _setup_worker(env, scope_id="sc285-spin0", session_id="w-spin0")
    recitation.set_setting("repeat_error_threshold", 0)
    worker = "w-spin0"
    cmd = "pytest tests/auth -q"
    result = {"exit_code": 1, "error": "E   AssertionError: still failing"}
    for i in range(6):
        init._on_post_tool_call(
            tool_name="terminal",
            args={"command": cmd},
            result=result,
            session_id=worker,
            tool_call_id=f"tc-zero-{i}",
            status="error",
        )
    ctx = init._on_pre_llm_call(session_id=worker, platform="subagent")
    text = str((ctx or {}).get("context") or "")
    assert "SPIN DETECTED" not in text
    assert init._on_pre_tool_call(
        tool_name="terminal", args={"command": cmd}, session_id=worker, tool_call_id="tc-zero-next"
    ) is None


def test_same_command_with_different_failure_signatures_does_not_spin(env):
    _setup_worker(env, scope_id="sc285-differr", session_id="w-differr")
    worker = "w-differr"
    cmd = "pytest tests/auth -q"
    for i in range(5):
        init._on_post_tool_call(
            tool_name="terminal",
            args={"command": cmd},
            result={"exit_code": 1, "error": f"E   distinct failure variant {i}"},
            session_id=worker,
            tool_call_id=f"tc-diff-{i}",
            status="error",
        )
    ctx = init._on_pre_llm_call(session_id=worker, platform="subagent")
    text = str((ctx or {}).get("context") or "")
    assert "SPIN DETECTED" not in text
    assert init._on_pre_tool_call(
        tool_name="terminal", args={"command": cmd}, session_id=worker, tool_call_id="tc-diff-next"
    ) is None


def test_spill_over_12kb_forces_immediate_pulse(env):
    setup = _setup_worker(env, scope_id="sc285-spill", session_id="w-spill")
    worker = "w-spill"
    big = "x" * 13000
    init._on_transform_terminal_output(
        command="ssh devbox 'cat big.log'",
        output=big,
        returncode=0,
        task_id=worker,
        tool_call_id="tc-spill-1",
    )
    init._on_post_tool_call(
        tool_name="terminal",
        args={"command": "ssh devbox 'cat big.log'"},
        result={"exit_code": 0, "output": "short"},
        session_id=worker,
        tool_call_id="tc-spill-1",
        task_id=worker,
        status="ok",
    )
    ctx = init._on_pre_llm_call(session_id=worker, platform="subagent")
    text = str((ctx or {}).get("context") or "")
    assert "[COMPASS & FOCUS PULSE]" in text
    assert "Rotate refresh tokens safely" in text or "Objective" in text


# ── (c) CHECKLIST.json early-victory gate ────────────────────────────────────
def test_checklist_gate_blocks_premature_done_and_names_item(env):
    setup = _setup_worker(
        env,
        scope_id="sc285-check",
        session_id="w-check",
        checklist=[
            {"item": "Implement token rotation endpoint", "done": False, "proof": ""},
            {"item": "Add regression test", "done": True, "proof": "pytest tests/auth -q"},
        ],
    )
    worker = "w-check"
    raw = tools.hive_submit(
        {
            "scope_id": setup["scope_id"],
            "step_id": setup["step_id"],
            "outcome": "done",
            "summary": "Implemented everything, done.",
        },
        session_id=worker,
    )
    res = json.loads(raw)
    assert res.get("ok") is False
    assert res.get("error_code") == "checklist_incomplete"
    assert "Implement token rotation endpoint" in str(res.get("error") or "")
    assert "fix_example" in res and "Implement token rotation endpoint" in res["fix_example"]
    assert "Implement token rotation endpoint" in (res.get("unfinished") or [])
    assert res.get("reminder") and "CHECKLIST.json" in res["reminder"]

    # An explicit blocker/partial explanation is accepted past the checklist gate.
    raw_partial = tools.hive_submit(
        {
            "scope_id": setup["scope_id"],
            "step_id": setup["step_id"],
            "outcome": "done",
            "summary": "Partial: waiting on upstream identity provider",
            "blocker": "upstream IdP rate limit",
        },
        session_id=worker,
    )
    res_partial = json.loads(raw_partial)
    assert res_partial.get("error_code") != "checklist_incomplete"

    # Once every checklist item is done with proof, the gate no longer fires.
    lease_desk.write_checklist(
        setup["lease_dir"],
        [
            {"item": "Implement token rotation endpoint", "done": True, "proof": "pytest tests/auth -q"},
            {"item": "Add regression test", "done": True, "proof": "pytest tests/auth -q"},
        ],
    )
    raw_done = tools.hive_submit(
        {
            "scope_id": setup["scope_id"],
            "step_id": setup["step_id"],
            "outcome": "done",
            "summary": "Implemented rotation endpoint and tests.",
        },
        session_id=worker,
    )
    assert json.loads(raw_done).get("error_code") != "checklist_incomplete"


# ── (d) multi-session HANDOVER preserves dead ends ───────────────────────────
def test_multi_session_handover_preserves_dead_ends_and_shift_start(env):
    project = env["tmp"] / "proj-285-handover"
    project.mkdir(parents=True, exist_ok=True)
    info = brain.ensure_project_brain(project, primary_session="sess-A", domain="auth")
    assert info["ok"], info
    bdir = project / ".swarm" / "brain"
    (bdir / "NORTH_STAR.md").write_text(
        "# North Star\n\n## Vision\nShip a trustworthy auth core\n\n"
        "## Current Milestone Horizon\n- Token rotation v2\n",
        encoding="utf-8",
    )
    ledger.upsert_ledger_items(
        project,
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
    dead_one = "Do not regenerate the JWT signing secret per request"
    dead_two = "Do not store refresh tokens in localStorage"
    first = shift_ritual.write_handover_entry(
        project_root=project,
        event="pause",
        scope_id="sc285-session-a",
        summary="Paused after landing rotation scaffolding",
        completed=["M-285-1 implemented"],
        state="local repo clean; no remote SSH lease",
        dead_ends=[dead_one, dead_two],
        next_priority="Wire refresh rotation tests and reject revoked tokens",
    )
    assert first.get("ok"), first
    handover_path = bdir / "HANDOVER.md"
    handover_text = handover_path.read_text(encoding="utf-8")
    assert "Paused after landing rotation scaffolding" in handover_text
    assert dead_one in handover_text and dead_two in handover_text

    # A later session writes a new entry that does not repeat the dead ends; they must still survive.
    second = shift_ritual.write_handover_entry(
        project_root=project,
        event="post_compaction",
        scope_id="sc285-session-b",
        summary="Compacted while wiring revocation tests",
        state="mid-edit",
        dead_ends=[],
        next_priority="Finish revocation test",
    )
    assert second.get("ok"), second

    # New session C resumes in Turn 1 and receives the Shift-Start Packet.
    ctx_c = init._on_pre_llm_call(
        session_id="session-C",
        platform="gateway",
        user_message="continue the task",
        cwd=str(project),
    )
    text_c = str((ctx_c or {}).get("context") or "")
    assert "[SHIFT-START ORIENTATION" in text_c
    assert "Token rotation v2" in text_c
    assert "M-285-1" in text_c and "Refresh tokens rotate on use" in text_c
    assert dead_one in text_c and dead_two in text_c
    assert "Paused after landing rotation scaffolding" in text_c or "Compacted while wiring" in text_c

    # The packet is injected once per session, not on every turn.
    again = init._on_pre_llm_call(
        session_id="session-C",
        platform="gateway",
        user_message="continue again",
        cwd=str(project),
    )
    again_text = str((again or {}).get("context") or "")
    assert "[SHIFT-START ORIENTATION" not in again_text

    # A different new session in the same project gets its own Turn-1 packet.
    ctx_d = init._on_pre_llm_call(
        session_id="session-D",
        platform="gateway",
        user_message="resume work",
        cwd=str(project),
    )
    text_d = str((ctx_d or {}).get("context") or "")
    assert "[SHIFT-START ORIENTATION" in text_d
    assert dead_one in text_d and dead_two in text_d


# ── deterministic post_compaction handover + immediate pulse ─────────────────
def test_post_compaction_handover_and_immediate_pulse(env):
    setup = _setup_worker(env, scope_id="sc285-compact", session_id="w-compact")
    worker = "w-compact"
    handover = setup["brain_dir"] / "HANDOVER.md"
    before = handover.read_text(encoding="utf-8") if handover.is_file() else ""
    init._on_post_compaction(
        session_id=worker,
        kind="auto",
        reason="token budget",
        messages_removed=12,
    )
    after = handover.read_text(encoding="utf-8")
    assert "post_compaction" in after
    assert after != before
    # Immediate recitation pulse after compaction even with 0 tool calls in this window.
    ctx = init._on_pre_llm_call(session_id=worker, platform="subagent")
    text = str((ctx or {}).get("context") or "")
    assert "[COMPASS & FOCUS PULSE]" in text
    assert "Rotate refresh tokens safely" in text or "Objective" in text


# ── orchestrator anti-hero advisory nudge ────────────────────────────────────
def test_orchestrator_anti_hero_nudge_is_advisory(env):
    _setup_worker(env, scope_id="sc285-coord", session_id="coord-285", phase="coordinator")
    coord = "coord-285"
    for i in range(5):
        pre = init._on_pre_tool_call(
            tool_name="terminal",
            args={"command": f"ssh devbox 'ps aux | grep worker-{i}'"},
            session_id=coord,
            tool_call_id=f"tc-coord-{i}",
        )
        assert pre is None or pre.get("action") != "block"
        init._on_post_tool_call(
            tool_name="terminal",
            args={"command": f"ssh devbox 'ps aux | grep worker-{i}'"},
            result={"exit_code": 0, "output": "ok"},
            session_id=coord,
            tool_call_id=f"tc-coord-{i}",
            status="ok",
        )
    ctx = init._on_pre_llm_call(session_id=coord, platform="subagent")
    text = str((ctx or {}).get("context") or "")
    assert "[ORCHESTRATOR FOCUS REMINDER]" in text
    assert "delegate" in text.lower()
    # Advisory only: the next shell command still executes.
    assert init._on_pre_tool_call(
        tool_name="terminal",
        args={"command": "ssh devbox 'df -h'"},
        session_id=coord,
        tool_call_id="tc-coord-next",
    ) is None
