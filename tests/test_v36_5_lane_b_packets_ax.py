"""v0.36.5 Lane B — Zero-ambush Turn-1 packets & unified mental model (hermetic)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from _kit import load

bus = load("bus")
load("loop_driver")
hooks_state = load("_hooks.state")
radix = load("_runner.packets.radix")
primary_pkt = load("_runner.packets.primary")
coord_pkt = load("_runner.packets.coordinator")
worker_pkt = load("_runner.packets.worker")
judge_pkt = load("_runner.packets.judge")
helper_pkt = load("_runner.packets.helper")
work_packet = load("_runner.work_packet")


# ── 1. radix.py — park/wake + clamped-lane shell rules ────────────────────────


def test_radix_base_system_block_park_and_clamped_shell_rules() -> None:
    block = radix.BASE_SYSTEM_BLOCK
    low = block.lower()
    assert 2000 <= len(block) <= 5200, f"BASE_SYSTEM_BLOCK len={len(block)} outside [2000, 5200]"

    # Park & automatic wake rule.
    assert "end your turn cleanly to park" in low
    assert "wake automatically" in low
    assert "@mention" in block and "submit" in low and "verdict" in low

    # Clamped-lane shell rule (without violating existing worktree / 'node -e' bans).
    assert "clamped lanes" in low
    assert "if" in low and "for" in low and "subshell" in low
    assert "eval" in low and "source" in low
    assert "script" in low and "scratch_dir" in block
    assert "project_root" in block and "terminal" in block

    # Keep existing safety bans intact.
    assert "worktree" not in low
    assert "node -e" not in block


# ── 2. primary.py — concise opt-in, concrete facts, read_only: false ──────────


def test_primary_packets_facts_read_only_roles_and_turn1_cleanup() -> None:
    t1 = primary_pkt.primary_turn1_launch_instructions(composer_paste=False)
    assert "needs_coordinator=True" in t1
    assert "coordinator_opt_in=True" not in t1
    assert "facts=[{key,value,kind}]" in t1
    assert "depends_on" in t1 and "subscribe_facts" in t1
    assert "read_only: false" in t1
    assert "researcher" in t1 and "analyst" in t1 and "briefer" in t1
    assert "review_paths" in t1

    t1_paste = primary_pkt.primary_turn1_launch_instructions(composer_paste=True)
    assert "coordinator_opt_in=True" not in t1_paste
    assert "facts=[{key,value,kind}]" in t1_paste

    g = primary_pkt.guidance({})
    assert len(g) <= 1500, f"primary.guidance len={len(g)} > 1500"
    assert "needs_coordinator=True" in g
    assert "facts=[{key,value,kind}]" in g
    assert "read_only: false" in g


# ── 3. coordinator.py — no hive_inbox contradiction, retire & grant_paths ─────


def test_coordinator_no_inbox_contradiction_retire_and_grant_paths() -> None:
    for ctx, label in (({}, "root"), ({"is_child_lead": True}, "child_lead")):
        g = coord_pkt.guidance(ctx)
        assert "Read recent messages with hive_inbox()." not in g, f"{label} still has unconditional hive_inbox()"
        assert "peer/group_chat" in g, f"{label} missing peer/group_chat qualifier"
        assert "skip polling" in g.lower(), f"{label} missing skip polling guidance"
        assert "target='all_settled'" in g, f"{label} missing target='all_settled'"
        assert "'@name'" in g, f"{label} missing single '@name' retire form"
        assert "hive_post(to='@name', kind='steer', grant_paths=[...])" in g, f"{label} missing grant_paths guidance"


# ── 4. worker.py — preserve user spec lines + facts shape + submit contract ───


def test_worker_strip_code_jargon_preserves_user_spec_lines() -> None:
    obj = "Audit git workflow, diff quality, repo hygiene, and CI status."
    constraints = "Do not modify the repository or pull request templates."
    acceptance = "Report every branch and commit anomaly found."
    pkt = worker_pkt.compose(
        {
            "is_non_code": True,
            "lane_key": "r1",
            "role": "researcher",
            "goal": "Prepare a git and CI governance brief for leadership.",
            "objective": obj,
            "constraints": constraints,
            "acceptance": acceptance,
            "acceptance_cmd": "pytest tests/test_draft.py -q",
        }
    )
    assert obj in pkt, "user Assignment line with git/diff/repo/CI was stripped!"
    assert constraints in pkt, "user Constraints line was stripped!"
    assert acceptance in pkt, "user Acceptance line was stripped!"
    assert "git and CI governance brief" in pkt, "user Goal line was stripped!"
    # Plugin-generated Checks boilerplate must still strip pytest jargon.
    assert "pytest" not in pkt.lower()

    # Multi-paragraph Assignment preserved while plugin boilerplate after it is still stripped.
    raw = (
        "Assignment:\nCheck the repo CI pipeline.\n\n"
        "Also verify branch protection rules.\n\n"
        "Checks: pytest tests/test_foo.py -q\n\n"
        "Hygiene: run git status before finishing."
    )
    cleaned = worker_pkt.strip_code_jargon(raw)
    assert "Check the repo CI pipeline." in cleaned
    assert "Also verify branch protection rules." in cleaned
    assert "pytest" not in cleaned.lower()
    assert "git status" not in cleaned.lower()


def test_worker_facts_shape_and_dynamic_submit_requirements(tmp_path: Path) -> None:
    # Default worker guidance shows concrete facts shape + slug rule, no spurious submit block.
    g_plain = worker_pkt.guidance({"can_write": True, "scratch_dir": "/tmp/s"})
    assert len(g_plain) <= 1000, f"worker.guidance len={len(g_plain)} > 1000"
    assert "facts=[{key, value, kind?}]" in g_plain
    assert "letters/digits/_.:/-" in g_plain
    assert "Submit requirements:" not in g_plain

    g_push = worker_pkt.guidance({"push_only": True, "can_write": True})
    assert len(g_push) <= 1000, f"worker.guidance(push) len={len(g_push)} > 1000"

    # Active contract / required_fields / citations / CHECKLIST.json emit compact 1-line block.
    lease_dir = tmp_path / "lease"
    lease_dir.mkdir()
    (lease_dir / "CHECKLIST.json").write_text(
        json.dumps([
            {"item": "Add API route", "done": False},
            {"item": "Verify error envelope", "done": True},
        ]),
        encoding="utf-8",
    )
    g_req = worker_pkt.guidance(
        {
            "can_write": True,
            "scratch_dir": "/tmp/s",
            "required_fields": ["summary", "metrics"],
            "contract_schema": {"required": ["status"], "properties": {"score": {"type": "number"}}},
            "oracle_type": "citations",
            "lease_dir": str(lease_dir),
        }
    )
    assert "Submit requirements:" in g_req
    req_line = next(ln for ln in g_req.splitlines() if ln.startswith("Submit requirements:"))
    for token in ("summary", "metrics", "status", "score", "claims=[{text, source}]", "Add API route"):
        assert token in req_line, f"missing {token!r} in {req_line!r}"
    # Already-done checklist item should not bloat the pending list.
    assert "Verify error envelope" not in req_line


def test_work_packet_forwards_worker_submit_contract_and_judge_falsifiers(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hh"))
    monkeypatch.setenv("HERMES_SWARM_DATA_DIR", str(tmp_path / "pdata"))
    db = bus.db_path()
    conn = bus.connect(db)
    try:
        proj = tmp_path / "proj"
        proj.mkdir()
        (proj / "report.md").write_text("# Report\n", encoding="utf-8")
        sid = "sw-v365b-wp"
        bus.scope_open(
            conn,
            root_swarm_id=sid,
            scope_id=sid,
            owner_session="sess-owner",
            tier="B",
            vision_anchor={"goal": "Verify submit and falsifier forwarding"},
            loop_spec={"domain_profile": "software", "project_root": str(proj)},
        )
        conn.execute(
            "UPDATE scopes SET oracle_manifest_json = ? WHERE scope_id = ?",
            (json.dumps({"oracle_type": "citations"}), sid),
        )
        conn.commit()
        lease_dir = tmp_path / "lease-w1"
        lease_dir.mkdir()
        (lease_dir / "CHECKLIST.json").write_text(
            json.dumps([{"item": "Cite primary doc", "done": False}]),
            encoding="utf-8",
        )
        w_id = bus.step_create(
            conn,
            sid,
            name="writer",
            role_profile="coder",
            lane_key="writer",
            work_packet={
                "objective": "Write report.md",
                "allowed_paths": ["report.md"],
                "project_root": str(proj),
                "required_fields": ["citations_count"],
                "contract_schema": {"properties": {"confidence": {"type": "number"}}},
                "lease_dir": str(lease_dir),
            },
        )
        w_pkt = work_packet.compile_work_packet(conn, sid, w_id)
        assert "Submit requirements:" in w_pkt
        assert "citations_count" in w_pkt
        assert "confidence" in w_pkt
        assert "claims=[{text, source}]" in w_pkt
        assert "Cite primary doc" in w_pkt

        # Judge packet forwards exact unresolved falsifier / finding IDs.
        j_id = bus.step_create(
            conn,
            sid,
            name="ver",
            role_profile="verifier",
            lane_key="ver-1",
            work_packet={
                "objective": "Verify report.md",
                "review_paths": ["report.md"],
                "project_root": str(proj),
                "scratch_dir": str(tmp_path / "j-scratch"),
                "unresolved_falsifiers": ["F-101", "F-202"],
                "obligation_findings": [{"id": "OB-7", "file": "report.md", "line": 4, "detail": "Missing citation"}],
            },
        )
        j_pkt = work_packet.compile_work_packet(conn, sid, j_id)
        assert "F-101" in j_pkt and "F-202" in j_pkt and "OB-7" in j_pkt
        assert "resolved_falsifiers=[...]" in j_pkt or "resolved_falsifiers=[" in j_pkt

        # Coordinator packet uses action='put' and real depends_on / plan_steps (no phantom edges_json / action='set').
        c_id = bus.step_create(
            conn,
            sid,
            name="coord",
            role_profile="coordinator",
            lane_key="coordinator",
            work_packet={"objective": "Coordinate run", "project_root": str(proj)},
        )
        c_pkt = work_packet.compile_work_packet(conn, sid, c_id)
        assert "hive_memory(action='put'" in c_pkt
        assert "hive_memory(action='set'" not in c_pkt
        assert "edges_json" not in c_pkt
        assert "depends_on" in c_pkt
        assert "hive_task(action='plan_steps'" in c_pkt
    finally:
        bus.close_pooled(db)


# ── 5. judge.py — concrete evidence + resolved_falsifiers IDs ─────────────────


def test_judge_evidence_and_resolved_falsifier_ids() -> None:
    g = judge_pkt.guidance({"role": "verifier", "scratch_dir": "/tmp/js"})
    assert len(g) <= 1000, f"judge.guidance len={len(g)} > 1000"
    assert "cmd/path/exit=0" in g or "exit=0" in g
    assert '"ok"' in g or "'ok'" in g
    assert '"verified"' in g or "'verified'" in g
    assert "hive_artifact" in g and "/tmp/js" in g

    g_ro = judge_pkt.guidance({"can_write": False})
    assert len(g_ro) <= 1000, f"judge.guidance(ro) len={len(g_ro)} > 1000"

    secs = "\n\n".join(
        judge_pkt.review_sections(
            {
                "role": "verifier",
                "unresolved_falsifiers": ["F-1", "F-2"],
                "obligation_findings": [
                    {"id": "OB-3", "file": "app.py", "line": 42, "detail": "Wrong exit code"},
                    "F-9: missing header",
                ],
            }
        )
    )
    assert "F-1" in secs and "F-2" in secs and "OB-3" in secs and "F-9" in secs
    assert "resolved_falsifiers=[" in secs


# ── 6. helper.py — exact facts & artifacts shape ──────────────────────────────


def test_helper_facts_and_artifacts_shape() -> None:
    for can_write in (False, True):
        g = helper_pkt.guidance({"can_write": can_write, "role": "briefer"})
        assert "facts=[{key, value, kind?}]" in g
        assert "artifacts=[{name, kind, text}]" in g
        assert "existing file path" in g.lower() or "file path" in g.lower()
        pkt = helper_pkt.compose({"can_write": can_write, "role": "briefer", "objective": "Summarize status"})
        assert helper_pkt.estimate_tokens(pkt) <= helper_pkt.MAX_HELPER_PACKET_TOKENS


# ── 7. _hooks/state.py — _DYNAMIC_SWARM_REMINDER includes pin_sources & steps ─


def test_hooks_state_reminder_includes_pin_sources_and_steps() -> None:
    rem = hooks_state._DYNAMIC_SWARM_REMINDER
    assert "pin_sources=[...]" in rem
    assert "steps=[...]" in rem
    assert "goal=<1-3 sentence goal, <=1 KB>" in rem
    assert "Primary (orchestrator)" in rem
    # Keep reminder compact.
    assert re.search(r"hive_scope\(action='launch'[^)]*pin_sources=\[\.\.\.\][^)]*steps=\[\.\.\.\]", rem)
