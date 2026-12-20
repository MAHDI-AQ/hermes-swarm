"""v7.0 gates, security boundaries, and all v6 regression protections:
- OWNER escalation auth fix (root_scope.owner_session only)
- claims_enforce='refuse' (write + mutating shell blocked, read-only allowed, Windows path normalization, claim_transfer)
- lease_gen increment on TTL sweep
- Verifier WRITE_TOOLS + mutating shell block (pytest 2>&1 allowed), non-author/non-coordinator/non-delta verdict
- attempt-scoped gate_eval + git_tree_sha evidence recording + write invalidation + spoof rejection
- pre_verify edit-turn Stop gate
- pre_llm_call KV-cache safety (0 DB writes) & no transform_tool_result
- loop-entropy circuit breaker (>= 3 identical failing repeats)
- unified @mention parsing & channel-isolated steer_delivered_ts
- budget ceiling enforcement & block message keys
"""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import subprocess
import time
from types import SimpleNamespace

import pytest
from _kit import load

bus = load("bus")
tools = load("tools")
loop_driver = load("loop_driver")
init = load("__init__")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = bus.db_path()
    monkeypatch.setattr(tools, "_db_path", lambda: db)
    conn = bus.connect(db)
    yield db, conn
    bus.close_pooled(db)


def test_escalation_resolve_strict_owner_only(env):
    _, conn = env
    root = "sw_auth_01"
    bus.scope_open(conn, root_swarm_id=root, owner_session="human_owner", tier="B", vision_anchor="Auth", scope_id=root)
    bus.scope_open(
        conn, root_swarm_id=root, parent_scope_id=root, owner_session="sub_mgr", tier="B", vision_anchor="Sub", scope_id="sc_sub"
    )
    bus.roster_upsert(conn, "sc_sub", "coder_1", role_name="coder-1", role_profile="coder", parent_session="sub_mgr")
    st = bus.step_create(conn, "sc_sub", name="hard-step", role_profile="coder")

    # A worker's to=OWNER ask is clamped to its coordinator (level 2): the main chat is never woken,
    # and the worker cannot resolve its own escalation.
    esc = bus.escalation_open(conn, "sc_sub", step_id=st, asked_by="coder_1", question="Proceed with migration?", to="OWNER")
    assert esc["level"] == 2 and esc["audience"] == "coordinator" and esc["holder"] == "sub_mgr"
    with pytest.raises(PermissionError):
        bus.escalation_resolve(conn, "sc_sub", st, "coder_1", "Approved")
    assert bus.escalation_resolve(conn, "sc_sub", st, "sub_mgr", "Yes")["ok"] is True

    # Level 3 (coordinator → Primary) is held by the root owner and only they may resolve it.
    st2 = bus.step_create(conn, "sc_sub", name="escalated-step", role_profile="coder")
    esc2 = bus.escalation_open(conn, "sc_sub", step_id=st2, asked_by="sub_mgr", question="Ship it?", to="human")
    assert esc2["level"] == 3 and esc2["audience"] == "primary" and esc2["holder"] == "owner"
    with pytest.raises(PermissionError):
        bus.escalation_resolve(conn, "sc_sub", st2, "sub_mgr", "Approved")
    assert bus.escalation_resolve(conn, "sc_sub", st2, "human_owner", "Yes, migrate.")["ok"] is True


def test_claims_enforce_refuse_windows_paths_read_allowed_and_claim_transfer(env, tmp_path):
    _, conn = env
    root = "sw_claims_01"
    bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="B", vision_anchor="Claims", scope_id=root)
    bus.roster_upsert(conn, root, "coder_a", role_name="coder-a", role_profile="coder", parent_session="coord")
    bus.roster_upsert(conn, root, "coder_b", role_name="coder-b", role_profile="coder", parent_session="coord")

    target_dir = tmp_path / "repo" / "src"
    target_dir.mkdir(parents=True)
    target_file = target_dir / "auth.py"
    target_file.write_text("x = 1\n", encoding="utf-8")

    # coder_a claims directory prefix with mixed Windows slashes/case
    bus.claim_upsert(conn, root, str(target_dir).replace("/", "\\") + "/", "coder_a", ttl=600)

    # coder_b blocked on write tool (mixed case & slashes)
    blk_write = init._on_pre_tool_call(
        tool_name="write_file",
        args={"path": str(target_dir / "AUTH.PY").replace("\\", "/")},
        session_id="coder_b",
    )
    assert blk_write is not None and blk_write.get("action") == "block"

    # coder_b blocked on mutating terminal command targeting claimed path
    blk_sh = init._on_pre_tool_call(
        tool_name="terminal",
        args={"command": f"echo hack >> {target_file}"},
        session_id="coder_b",
    )
    assert blk_sh is not None and blk_sh.get("action") == "block"

    # coder_b is NEVER blocked on read-only inspection tools
    assert init._on_pre_tool_call(tool_name="read_file", args={"path": str(target_file)}, session_id="coder_b") is None
    assert init._on_pre_tool_call(tool_name="search_files", args={"path": str(target_dir)}, session_id="coder_b") is None

    # Pre-bound step:<id> claim transfers cleanly to child_session in _on_subagent_start (#47 item 1)
    st = bus.step_create(conn, root, name="owned-lane", role_profile="coder", lane_key="owned-lane")
    new_file = tmp_path / "repo" / "owned.py"
    bus.claim_upsert(conn, root, str(new_file), f"step:{st}", ttl=600)
    bus.roster_upsert(
        conn, root, "coder_c", subagent_id="sub_owned", role_name="owned-lane", role_profile="coder", parent_session="coord"
    )
    init._on_subagent_start(
        parent_session_id="coord",
        child_session_id="coder_c",
        child_subagent_id="sub_owned",
        child_role="owned-lane",
        child_goal="Edit owned.py",
    )
    # coder_c now owns the transferred claim -> write allowed
    assert init._on_pre_tool_call(tool_name="write_file", args={"path": str(new_file)}, session_id="coder_c") is None


def test_lease_gen_bumps_on_ttl_sweep(env):
    _, conn = env
    root = "sw_lease_01"
    bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="B", vision_anchor="Lease", scope_id=root)
    c1 = bus.claim_upsert(conn, root, "src/a.py", "w1", ttl=1)
    gen1 = c1["lease_gen"]
    # Expire it in SQL and sweep
    conn.execute("UPDATE claims SET expires_ts = ? WHERE scope_id=? AND item=?", (time.time() - 10, root, bus.normalize_claim_item("src/a.py")))
    conn.commit()
    bus.open_claims(conn, root, sweep=True)
    # Re-acquire by w2 -> lease_gen strictly bumped
    c2 = bus.claim_upsert(conn, root, "src/a.py", "w2", ttl=600)
    assert c2["lease_gen"] > gen1


def test_verifier_write_block_safe_shell_and_independent_verdict(env):
    _, conn = env
    root = "sw_ver_sec"
    bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="B", vision_anchor="Verify", scope_id=root)
    bus.roster_upsert(conn, root, "coord", role_name="coordinator", role_profile="coordinator", parent_session="coord")
    bus.roster_upsert(conn, root, "coder_1", role_name="coder-1", role_profile="coder", parent_session="coord")
    bus.roster_upsert(conn, root, "ver_1", role_name="verifier-1", role_profile="verifier", parent_session="coord")

    # Verifier blocked on WRITE_TOOLS & mutating shell redirects
    blk1 = init._on_pre_tool_call(tool_name="write_file", args={"path": "foo.py", "content": "x"}, session_id="ver_1")
    assert blk1 is not None and blk1.get("action") == "block"
    blk2 = init._on_pre_tool_call(tool_name="terminal", args={"command": "echo hi > evil.txt"}, session_id="ver_1")
    assert blk2 is not None and blk2.get("action") == "block"

    # Verifier ALLOWED to run read/test shell commands including `2>&1`
    assert init._on_pre_tool_call(tool_name="terminal", args={"command": "pytest -q 2>&1"}, session_id="ver_1") is None

    st = bus.step_create(conn, root, name="feat", role_profile="coder", requires_verdict=1)
    bus.step_claim_cas(conn, root, "coder_1", role_name="coder-1")
    bus.evidence_record(conn, root, st, 1, "coder_1", "pytest", 0, git_tree_sha="sha1")

    bus.step_submit(conn, root, st, "coder_1", "done", summary="done", files_changed=["foo.py"], git_tree_sha="sha1")

    # Author self-verdict rejected
    with pytest.raises(ValueError, match="author|owner"):
        bus.verdict_record(conn, root, st, 1, "coder_1", "PASS", "self pass")

    # Coordinator verdict rejected
    with pytest.raises(ValueError, match="cannot judge|coordinator|owner_session"):
        bus.verdict_record(conn, root, st, 1, "coord", "PASS", "coord pass")

    # Independent verifier passes
    v = bus.verdict_record(conn, root, st, 1, "ver_1", "PASS", "verified")
    assert v["verdict"] == "PASS"


def test_evidence_spoof_rejection_write_invalidation_and_pre_verify(env):
    _, conn = env
    root = "sw_ev_01"
    bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="B", vision_anchor="Ev", scope_id=root)
    bus.roster_upsert(conn, root, "coder_1", role_name="coder-1", role_profile="coder", parent_session="coord")
    st = bus.step_create(
        conn, root, name="feat", role_profile="coder", requires_verdict=1, evidence_cmd="pytest -q"
    )
    bus.step_claim_cas(conn, root, "coder_1", role_name="coder-1")

    # Spoof commands must NOT produce passing test evidence when processed via hooks
    for spoof in ("echo pytest -q", "pytest -q || true", "pytest --collect-only"):
        init._on_transform_terminal_output(command=spoof, output="0 failed", returncode=0, tool_call_id="tc_spoof")
        init._on_post_tool_call(
            tool_name="terminal", args={"command": spoof}, result="0 failed", session_id="coder_1", tool_call_id="tc_spoof", status="ok"
        )
    gate0 = bus.gate_eval(conn, root, st)
    assert gate0["evidence_ok"] is False

    # pre_verify blocks coding exit without fresh passing evidence
    stop_blk = init._on_pre_verify(session_id="coder_1", coding=True, final_response="All done", changed_paths=["a.py"])
    assert stop_blk is not None and stop_blk.get("action") == "continue"

    # Real passing test command records evidence for current attempt
    init._on_transform_terminal_output(command="pytest -q", output="3 passed", returncode=0, tool_call_id="tc_real")
    init._on_post_tool_call(
        tool_name="terminal", args={"command": "pytest -q"}, result="3 passed", session_id="coder_1", tool_call_id="tc_real", status="ok"
    )
    assert bus.gate_eval(conn, root, st)["evidence_ok"] is True

    # Subsequent write invalidates stale evidence!
    init._on_post_tool_call(
        tool_name="write_file", args={"path": "a.py"}, result="written", session_id="coder_1", tool_call_id="tc_w", status="ok"
    )
    assert bus.gate_eval(conn, root, st)["evidence_ok"] is False

    # Re-run real pytest -> evidence_ok True again; pre_verify passes on coder exit WITHOUT verdict_ok (#47 item 5)
    init._on_transform_terminal_output(command="pytest -q", output="3 passed", returncode=0, tool_call_id="tc_real2")
    init._on_post_tool_call(
        tool_name="terminal", args={"command": "pytest -q"}, result="3 passed", session_id="coder_1", tool_call_id="tc_real2", status="ok"
    )
    bus.step_submit(conn, root, st, "coder_1", "done", summary="submitted", files_changed=["a.py"])
    assert init._on_pre_verify(session_id="coder_1", coding=True, final_response="Submitted", changed_paths=["a.py"]) is None


def test_piped_evidence_cannot_mask_a_failing_producer(env):
    """`pytest -q | tail` exits 0 even when pytest failed; it must not satisfy evidence."""
    _, conn = env
    root = "sw_ev_pipe"
    bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="B", vision_anchor="pipe", scope_id=root)
    bus.roster_upsert(conn, root, "coder_pipe", role_name="coder-pipe", role_profile="coder", parent_session="coord")
    st = bus.step_create(conn, root, name="feat", role_profile="coder", requires_verdict=1, evidence_cmd="pytest -q")
    bus.step_claim_cas(conn, root, "coder_pipe", role_name="coder-pipe")

    init._on_transform_terminal_output(
        command="pytest -q | tail -n 5", output="1 failed", returncode=0, tool_call_id="tc_pipe"
    )
    init._on_post_tool_call(
        tool_name="terminal",
        args={"command": "pytest -q | tail -n 5"},
        result="1 failed",
        session_id="coder_pipe",
        tool_call_id="tc_pipe",
        status="ok",
    )
    assert bus.gate_eval(conn, root, st)["evidence_ok"] is False

    # The same producer with an explicit pipefail is accepted only when it exits 0.
    init._on_transform_terminal_output(
        command="set -o pipefail; pytest -q | tail -n 5", output="3 passed", returncode=0, tool_call_id="tc_pipe_ok"
    )
    init._on_post_tool_call(
        tool_name="terminal",
        args={"command": "set -o pipefail; pytest -q | tail -n 5"},
        result="3 passed",
        session_id="coder_pipe",
        tool_call_id="tc_pipe_ok",
        status="ok",
    )
    assert bus.gate_eval(conn, root, st)["evidence_ok"] is True


def test_pre_llm_call_kv_cache_safety_no_db_write_and_no_transform_tool_result(env):
    db, conn = env
    assert not hasattr(init, "_on_transform_tool_result")
    root = "sw_kv_01"
    bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="A", vision_anchor="KV", scope_id=root)
    bus.roster_upsert(conn, root, "w1", role_name="w1", role_profile="coder", parent_session="coord")
    bus.post_msg(conn, root, "coord", "coordinator", "steer", "Hello worker", to_session="w1", channel="main")
    bus.close_pooled(db)

    # Open read-only connection or compare DB data_version / cursors before & after _on_pre_llm_call
    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    dv_before = ro.execute("PRAGMA data_version").fetchone()[0]
    cursors_before = ro.execute("SELECT channel, last_read FROM cursors WHERE scope_id=? AND child_session='w1'", (root,)).fetchall()
    roster_before = ro.execute("SELECT state, last_seen_ts FROM roster WHERE scope_id=? AND child_session='w1'", (root,)).fetchall()

    ret = init._on_pre_llm_call(session_id="w1")
    dv_after = ro.execute("PRAGMA data_version").fetchone()[0]
    cursors_after = ro.execute("SELECT channel, last_read FROM cursors WHERE scope_id=? AND child_session='w1'", (root,)).fetchall()
    roster_after = ro.execute("SELECT state, last_seen_ts FROM roster WHERE scope_id=? AND child_session='w1'", (root,)).fetchall()
    ro.close()

    assert dv_before == dv_after, "_on_pre_llm_call must perform ZERO DB writes (KV-cache safety)"
    assert cursors_before == cursors_after
    assert roster_before == roster_after
    assert ret is None or isinstance(ret, dict)


def test_loop_entropy_circuit_breaker(env):
    _, conn = env
    root = "sw_ent_01"
    bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="A", vision_anchor="Loop", scope_id=root)
    bus.roster_upsert(conn, root, "w_loop", role_name="w-loop", role_profile="coder", parent_session="coord")
    st = bus.step_create(conn, root, name="fix", role_profile="coder")
    bus.step_claim_cas(conn, root, "w_loop", role_name="w-loop")

    for i in range(3):
        init._on_transform_terminal_output(command="pytest -q", output="FAILED test_x", returncode=1, tool_call_id=f"tc_fail_{i}")
        init._on_post_tool_call(
            tool_name="terminal", args={"command": "pytest -q"}, result="FAILED test_x", session_id="w_loop", tool_call_id=f"tc_fail_{i}", status="error"
        )
    blk = init._on_pre_tool_call(tool_name="terminal", args={"command": "pytest -q"}, session_id="w_loop")
    assert blk is not None and blk.get("action") == "block"


def test_unified_mention_parsing_and_channel_isolated_steer(env):
    _, conn = env
    known = {"alice": "s_alice", "alice-1": "s_alice1", "alice-2": "s_alice2", "bob": "s_bob"}
    targets, is_all, chan = bus.parse_mentions(
        "@alice please check @#backend and ignore foo@example.com or @dataclass @all", known
    )
    assert "s_alice" in targets
    assert chan == "backend"
    assert is_all is True
    assert not any("example" in t or "dataclass" in t for t in targets)

    root = "sw_chan_01"
    bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="A", vision_anchor="Ch", scope_id=root)
    bus.roster_upsert(conn, root, "w1", role_name="w1", role_profile="coder", parent_session="coord", channels=["main", "sec"])
    m_main = bus.post_msg(conn, root, "coord", "coordinator", "info", "main msg", channel="main")
    m_sec = bus.post_msg(conn, root, "coord", "coordinator", "info", "sec msg", channel="sec")

    bus.mark_steer_delivered(conn, root, [m_main])
    in_sec = bus.inbox_bounded(conn, root, "w1", channel="sec")
    assert any(m["id"] == m_sec for m in in_sec["messages"])


def test_budget_ceiling_and_block_message_keys(env):
    _, conn = env
    root = "sw_bud_01"
    bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="B", vision_anchor="Cap", max_members=1, scope_id=root)
    bus.roster_upsert(conn, root, "coord", role_name="coordinator", role_profile="coordinator", parent_session="coord")
    bus.roster_upsert(conn, root, "w1", role_name="w1", role_profile="coder", parent_session="coord")

    b = bus.budget_check(conn, root, root)
    assert b["allowed"] is False

    blk = init._on_pre_tool_call(tool_name="delegate_task", args={"goal": "overflow"}, session_id="coord")
    assert blk is not None and blk.get("action") == "block"
    assert "?/?" not in blk["message"], f"Budget block printed unparsed '?/?': {blk['message']}"


def test_p0_1_p1_4_cross_task_id_correlation_no_leak_and_python_c_precision(env):
    _, conn = env
    init._TERMINAL_OUTPUTS.clear()
    root = "sw_py_c"
    bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="B", vision_anchor="PyC", scope_id=root)
    bus.roster_upsert(conn, root, "coder_1", role_name="coder-1", role_profile="coder", parent_session="coord")
    bus.roster_upsert(conn, root, "ver_1", role_name="ver-1", role_profile="verifier", parent_session="coord")
    st = bus.step_create(conn, root, name="feat", role_profile="coder", requires_verdict=1)
    bus.step_claim_cas(conn, root, "coder_1", role_name="coder-1")

    # P1-4: read-only python -c with '>=' comparison allowed for verifier, mutating python -c blocked
    ro_cmd = 'python -c "assert 2 >= 1"'
    mut_cmd = "python -c \"open('x.txt','w').write('y')\""
    assert init._on_pre_tool_call(tool_name="terminal", args={"command": ro_cmd}, session_id="ver_1") is None
    blk_mut = init._on_pre_tool_call(tool_name="terminal", args={"command": mut_cmd}, session_id="ver_1")
    assert blk_mut is not None and blk_mut.get("action") == "block"

    # P0-1 + P1-4: transform_terminal_output(task_id='default') correlates with post_tool_call(task_id='t1') via tool_call_id
    # and records read-only python -c as valid evidence with 0 _TERMINAL_OUTPUTS leak!
    init._on_transform_terminal_output(command=ro_cmd, output="ok", returncode=0, task_id="default", tool_call_id="cid_cross_1")
    init._on_post_tool_call(
        tool_name="terminal",
        args={"command": ro_cmd},
        result='{"output": "ok"}',
        task_id="t1",
        session_id="coder_1",
        tool_call_id="cid_cross_1",
        status="ok",
    )
    assert len(init._TERMINAL_OUTPUTS) == 0
    assert bus.gate_eval(conn, root, st)["evidence_ok"] is True


def test_wave2_unified_git_tree_sha_dirty_repo_parity(env, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    f = repo / "mod.py"
    f.write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "mod.py"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

    # Make tracked file dirty and check tools vs __init__ vs bus parity
    f.write_text("x = 2\n", encoding="utf-8")
    bus.invalidate_git_sha_cache(str(repo))
    s_bus = bus.compute_git_tree_sha(str(repo))
    s_tools = tools._git_tree_sha(str(repo))
    s_init = init._compute_git_tree_sha(str(repo))
    assert s_bus and len(s_bus) == 16
    assert s_tools == s_init == s_bus

    # Re-editing the already-dirty tracked file invalidates cache and changes SHA in lockstep
    f.write_text("x = 300\n", encoding="utf-8")
    init._invalidate_git_sha_cache(str(repo))
    s2_tools = tools._git_tree_sha(str(repo))
    s2_init = init._compute_git_tree_sha(str(repo))
    assert s2_tools == s2_init != s_bus

    # ctx.session_cwd() resolves identical working dir on both hooks and tools
    prev_init_ctx = init._PLUGIN_CTX
    prev_tools_ctx = tools.get_ctx()
    try:
        fake_ctx = SimpleNamespace(session_cwd=lambda: str(repo))
        init._PLUGIN_CTX = fake_ctx
        tools.set_ctx(fake_ctx)
        assert init._cwd_for_args({}) == str(repo)
    finally:
        init._PLUGIN_CTX = prev_init_ctx
        tools.set_ctx(prev_tools_ctx)


def test_wave2_redirect_target_false_positive_arrow_inside_python_c(env, tmp_path):
    _, conn = env
    root = "sw_redir_fp"
    bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="B", vision_anchor="Redir", scope_id=root)
    bus.roster_upsert(conn, root, "coder_1", role_name="coder-1", role_profile="coder", parent_session="coord")
    bus.roster_upsert(conn, root, "coder_2", role_name="coder-2", role_profile="coder", parent_session="coord")
    other_file = tmp_path / "outside.txt"
    bus.claim_upsert(conn, root, str(other_file), "coder_2", ttl=600)

    # '-> not a repo' inside python -c must NOT extract 'not' as a shell redirect target
    cmd_ok = 'python -c "import os; print(os.getcwd(), \'-> not a repo\')"'
    assert init._terminal_target_paths({"command": cmd_ok}) == []
    assert init._on_pre_tool_call(tool_name="terminal", args={"command": cmd_ok}, session_id="coder_1") is None

    # Trailing real redirect outside claimed path MUST still be extracted and blocked
    cmd_bad = f'python -c "print(123)" > "{other_file}"'
    blk = init._on_pre_tool_call(tool_name="terminal", args={"command": cmd_bad}, session_id="coder_1")
    assert blk is not None and blk.get("action") == "block"


def test_wave2_leaf_bus_tamper_blocked_while_ro_select_allowed(env):
    _, conn = env
    root = "sw_tamper"
    bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="B", vision_anchor="Tamper", scope_id=root)
    bus.roster_upsert(conn, root, "coder_1", role_name="coder-1", role_profile="coder", parent_session="coord")
    bus.roster_upsert(conn, root, "ver_1", role_name="ver-1", role_profile="verifier", parent_session="coord")

    tamper_cmds = [
        ("terminal", 'python -c "import bus; bus.evidence_record(None, \'sw\', 1, 1, \'coder_1\', \'pytest\', 0)"'),
        ("bash", 'python -c "import bus; bus.verdict_record(None, \'sw\', 1, 1, \'ver_1\', \'PASS\')"'),
        ("execute_code", 'import sqlite3; c=sqlite3.connect("swarm_bus.db"); c.execute("INSERT INTO artifacts VALUES (1)")'),
        ("terminal", 'sqlite3 swarm_bus.db "UPDATE steps SET status=\'done\'"'),
    ]
    for sess in ("coder_1", "ver_1"):
        for tname, cmd in tamper_cmds:
            blk = init._on_pre_tool_call(tool_name=tname, args={"command": cmd}, session_id=sess)
            assert blk is not None and blk.get("action") == "block"
            assert "Direct mutation of swarm_bus.db" in blk["message"]

    # v13: Raw ?mode=ro sqlite3 inspection of swarm_bus.db is blocked across ALL sessions, while normal workspace .db remains allowed
    ro_cmd = 'python -c "import sqlite3; c=sqlite3.connect(\'file:swarm_bus.db?mode=ro\', uri=True); print(c.execute(\'SELECT COUNT(*) FROM steps\').fetchone())"'
    blk_ro = init._on_pre_tool_call(tool_name="terminal", args={"command": ro_cmd}, session_id="coder_1")
    assert blk_ro is not None and blk_ro.get("action") == "block"
    assert "swarm_bus.db" in blk_ro["message"]

    ws_dir = Path(env[0]).parent.parent.parent / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    app_db = ws_dir / "app.db"
    sqlite3.connect(str(app_db)).close()
    ws_ro_cmd = f'python -c "import sqlite3; c=sqlite3.connect(\'file:{app_db.as_posix()}?mode=ro\', uri=True); print(c.execute(\'SELECT 1\').fetchone())"'
    assert init._on_pre_tool_call(tool_name="terminal", args={"command": ws_ro_cmd}, session_id="coder_1") is None


def test_wave3_norm_cmd_quote_insensitive_gate_eval(env):
    _, conn = env
    root = "sw_norm_cmd"
    bus.scope_open(conn, root_swarm_id=root, owner_session="coord", tier="A", vision_anchor="Norm", scope_id=root)
    bus.roster_upsert(conn, root, "c1", role_name="c1", role_profile="coder", parent_session="coord")

    # Quoted vs unquoted whitespace-normalized match
    st1 = bus.step_create(conn, root, name="quoted-pass", role_profile="coder", evidence_cmd='python -m unittest discover -p "test_*.py"')
    bus.step_claim_cas(conn, root, "c1", role_name="c1")
    bus.evidence_record(conn, root, st1, 1, "c1", "python  -m   unittest discover -p test_*.py", 0, git_tree_sha="s1")
    assert bus.gate_eval(conn, root, st1)["evidence_ok"] is True

    # Non-zero exit code fails
    st2 = bus.step_create(conn, root, name="nonzero-fail", role_profile="coder", evidence_cmd='python -m unittest discover -p "test_*.py"')
    bus.evidence_record(conn, root, st2, 1, "c1", "python -m unittest discover -p test_*.py", 1, git_tree_sha="s2")
    assert bus.gate_eval(conn, root, st2)["evidence_ok"] is False

    # Wrong command fails
    st3 = bus.step_create(conn, root, name="wrong-cmd", role_profile="coder", evidence_cmd="pytest -q")
    bus.evidence_record(conn, root, st3, 1, "c1", "python -m unittest discover", 0, git_tree_sha="s3")
    assert bus.gate_eval(conn, root, st3)["evidence_ok"] is False


def test_standalone_verifier_verdicts_and_readonly_python_c_shell(env):
    _, conn = env
    root = "sw_standalone_v"
    bus.scope_open(conn, root_swarm_id=root, owner_session="owner_coord", tier="B", vision_anchor="Verify", scope_id=root)
    bus.roster_upsert(conn, root, "owner_coord", role_name="coordinator", role_profile="coordinator", parent_session="owner_coord")
    bus.roster_upsert(conn, root, "c1", role_name="coder-1", role_profile="coder", parent_session="owner_coord")
    bus.roster_upsert(conn, root, "v_pass", role_name="final-verifier", role_profile="verifier", parent_session="owner_coord")
    bus.roster_upsert(conn, root, "v_fail", role_name="release-verifier", role_profile="verifier", parent_session="owner_coord")

    # Standalone verifier steps have NO verify_of_step in work_packet_json
    vp_step = bus.step_create(conn, root, name="final-verifier", role_profile="verifier")
    bus.step_claim_cas(conn, root, "v_pass", role_name="final-verifier", step_id=vp_step)
    res_p = json.loads(
        tools.hive_submit({"scope_id": root, "step_id": vp_step, "status": "done", "evidence": "pytest passed", "summary": "All green", "verdict": "PASS"}, session_id="v_pass")
    )
    assert res_p["ok"] is True
    assert conn.execute("SELECT status FROM steps WHERE step_id=?", (vp_step,)).fetchone()["status"] == "done"

    vf_step = bus.step_create(conn, root, name="release-verifier", role_profile="verifier")
    bus.step_claim_cas(conn, root, "v_fail", role_name="release-verifier", step_id=vf_step)
    res_f = json.loads(
        tools.hive_submit({"scope_id": root, "step_id": vf_step, "status": "done", "summary": "Missing check", "verdict": "FAIL"}, session_id="v_fail")
    )
    assert res_f["ok"] is True
    assert conn.execute("SELECT status FROM steps WHERE step_id=?", (vf_step,)).fetchone()["status"] == "done"

    # Coder self-verdict, scope owner verdict, and delta-producer verdict MUST remain rejected
    c_step = bus.step_create(conn, root, name="coder-1", role_profile="coder")
    bus.step_claim_cas(conn, root, "c1", role_name="coder-1", step_id=c_step)
    res_c_self = json.loads(
        tools.hive_submit({"scope_id": root, "step_id": c_step, "status": "done", "summary": "Self pass", "verdict": "PASS"}, session_id="c1")
    )
    assert res_c_self["ok"] is False

    # Write-delta producer judging another verifier step is also rejected
    bus.step_submit(conn, root, c_step, "c1", "done", summary="wrote a.py", files_changed=["a.py"])
    with pytest.raises(ValueError):
        bus.verdict_record(conn, root, vp_step, 1, "c1", "PASS", "delta producer judge", standalone=True)
    with pytest.raises(ValueError):
        bus.verdict_record(conn, root, vp_step, 1, "owner_coord", "PASS", "owner judge", standalone=True)

    # Read-only python -c inspection commands allowed for verifiers; mutating open / redirects / DB tamper blocked
    for ro_cmd in (
        "python -c \"print(open('README.md').read())\"",
        "python -c \"import os,sys; sys.exit(0 if os.path.getsize('README.md')>1500 else 1)\"",
        'python -c "assert 5 > 2"',
    ):
        assert init._on_pre_tool_call(tool_name="terminal", args={"command": ro_cmd}, session_id="v_pass") is None

    for bad_cmd in (
        "python -c \"open('x.txt', 'w').write('z')\"",
        "python -c \"open('x.txt', mode='a').write('z')\"",
        "echo hi > x.txt",
        "python -c \"import sqlite3; sqlite3.connect('swarm_bus.db').execute('DELETE FROM steps')\"",
    ):
        blk = init._on_pre_tool_call(tool_name="terminal", args={"command": bad_cmd}, session_id="v_pass")
        assert blk is not None and blk.get("action") == "block"
